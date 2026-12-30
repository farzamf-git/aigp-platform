"""Records of the rollup: the per-use-case daily records it writes (usage cost by component and Runtime activity).

Prices come from the AWS Price List at run time (``providers/aws/cost_rollup_trigger.py``); nothing is packaged.
``None`` on a usage or USD field means Unknown, never 0.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, Field, NonNegativeInt

from aigp.shared.contracts import ImmutableSchema

USAGE_COST_PARTITION = "usage-cost-daily"  # the Console state table partition (pk) of UsageCostRecord
USAGE_COST_SCHEMA = "aigp.console.usage-cost-daily.v2"  # readers skip rows of any other schema (old v1 rows)
ACTIVITY_PARTITION = "activity-daily"  # the Console state table partition (pk) of ActivityDailyRecord


class CostComponent(StrEnum):
    """One priced part of a use case's (or the AIGP platform line's) daily cost."""
    model = "model"
    runtime = "runtime"
    gateway = "gateway"
    memory = "memory"
    policy = "policy"
    guardrail = "guardrail"
    lambda_ = "lambda"
    logs = "logs"


class UsageCostRecord(ImmutableSchema):
    """One use case's list-price cost for one UTC day, by component; ``use_case_ref`` "aigp" is the AIGP platform
    line (its own stacks and AgentCore spans no use case called).

    Today's row is rewritten every hourly run (``window_end`` is the run time); a row whose ``window_end`` is the next
    day's 00:00 is closed. A component value None is Unknown (no price or no answer) and is listed in ``unknown``;
    ``total_usd`` sums the known components only. A day with no record is Unknown too, never 0."""
    schema_version: Literal["aigp.console.usage-cost-daily.v2"] = USAGE_COST_SCHEMA
    use_case_ref: str = Field(min_length=1, max_length=256)
    spoke_ref: str | None = None
    day: date
    window_start: AwareDatetime
    window_end: AwareDatetime
    components: dict[CostComponent, Decimal | None]
    total_usd: Decimal
    unknown: list[CostComponent]
    computed_at: AwareDatetime

    @property
    def sort_key(self) -> str:
        """The record's sort key in the ``usage-cost-daily`` partition."""
        return f"{self.use_case_ref}#{self.day.isoformat()}"


class ActivityDailyRecord(ImmutableSchema):
    """One use case's Runtime activity for one UTC day (window_start to window_end).

    ``invocations``, ``errors`` and the latency statistics are the Runtime's CloudWatch metrics (AWS/Bedrock-AgentCore,
    Operation InvokeAgentRuntime); ``requests`` counts its ``AgentCore.Runtime.Invoke`` spans in aws/spans. ``None``
    is Unknown (no datapoint or no answer); a day with no record is Unknown too, never 0."""
    schema_version: Literal["aigp.console.activity-daily.v1"] = "aigp.console.activity-daily.v1"
    use_case_ref: str = Field(min_length=1, max_length=256)
    spoke_ref: str | None = None
    day: date
    window_start: AwareDatetime
    window_end: AwareDatetime
    runtime_arn: str | None
    invocations: NonNegativeInt | None
    errors: NonNegativeInt | None
    requests: NonNegativeInt | None
    latency_p50_ms: Decimal | None = Field(ge=0)
    latency_p90_ms: Decimal | None = Field(ge=0)
    latency_avg_ms: Decimal | None = Field(ge=0)
    # Gateway denials a guardrail rule (aigp_usecase_<id>_guard_in_<check>) determined, by check, from aws/spans;
    # size-check 413 refusals of the use case's client, by limit, from the size check's log. None: Unknown.
    guardrail_blocks: dict[str, NonNegativeInt] | None = None
    request_refusals: dict[str, NonNegativeInt] | None = None
    computed_at: AwareDatetime

    @property
    def sort_key(self) -> str:
        """The record's sort key in the ``activity-daily`` partition."""
        return f"{self.use_case_ref}#{self.day.isoformat()}"


__all__ = ["ACTIVITY_PARTITION", "USAGE_COST_PARTITION", "ActivityDailyRecord", "USAGE_COST_SCHEMA", "CostComponent", "UsageCostRecord"]
