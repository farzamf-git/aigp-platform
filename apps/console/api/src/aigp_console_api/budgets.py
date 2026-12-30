"""Five budget levels on the request path (CTL-7, gap 46).

Control's resolved rules (account, LoB, use case, agent, session) become extra
limits of the client's SDK ``BudgetPolicy``. Every level is one counter of the
same SDK reservation, so the ledger takes every level's hold in one
``TransactWriteItems`` or none of them. Money decisions read only that
synchronous ledger (G-10). Each breach action maps to one action:

- refuse: the ledger refuses the hold, 403 ``BUDGET_EXCEEDED`` passes through;
- throttle: the hold is kept and the Gateway ``requests`` rate limit throttles (native);
- warn: the hold is kept and the decision is ``notify`` (a Budgets alert is the native echo).
"""

from __future__ import annotations

from aigp.core.control_bundle import BreachAction, BudgetLevel, BudgetRule
from aigp.governance.finops import BudgetAction, BudgetPolicy, BudgetScope, BudgetWindow

LEVEL_SCOPES = {
    BudgetLevel.ACCOUNT: BudgetScope.ACCOUNT,
    BudgetLevel.LOB: BudgetScope.LOB,
    BudgetLevel.USE_CASE: BudgetScope.USE_CASE,
    BudgetLevel.AGENT: BudgetScope.AGENT,
    BudgetLevel.SESSION: BudgetScope.SESSION,
}
BREACH_DECISIONS = {
    BreachAction.REFUSE: BudgetAction.DENY,
    BreachAction.THROTTLE: BudgetAction.DEGRADE,
    BreachAction.WARN: BudgetAction.NOTIFY,
}
# shortcut: one calendar-month window per level; a per-level window field comes with EXE-7's slices.
WINDOW = BudgetWindow.MONTH


def rule_subject(rule: BudgetRule, subjects: dict[BudgetLevel, str]) -> str:
    """The identity a rule must name; a session rule caps each session of its agent."""

    return subjects[BudgetLevel.AGENT if rule.level is BudgetLevel.SESSION else rule.level]


def five_level_policy(policy: BudgetPolicy, rules: tuple[BudgetRule, ...],
                      subjects: dict[BudgetLevel, str]) -> BudgetPolicy:
    """Add one limit per Control level to the approved policy; a binding limit is never raised."""

    limits = {(limit.scope, limit.window): limit for limit in policy.limits}
    required = list(policy.required_scopes)
    for rule in rules:
        if rule.scope_ref != rule_subject(rule, subjects):
            raise ValueError(f"The {rule.level} budget names another scope than this client")
        scope = LEVEL_SCOPES[rule.level]
        prior = limits.get((scope, WINDOW))
        limits[(scope, WINDOW)] = {
            "scope": scope, "window": WINDOW,
            "amount": min(rule.limit_usd, prior.amount) if prior else rule.limit_usd,
            # The approved binding's own limit always refuses; Control cannot soften it.
            "on_breach": prior.on_breach if prior else BREACH_DECISIONS[rule.breach_action],
        }
        if scope not in required:
            required.append(scope)
    return BudgetPolicy.model_validate({
        **policy.model_dump(), "required_scopes": required,
        "limits": [limit if isinstance(limit, dict) else limit.model_dump() for limit in limits.values()]})

