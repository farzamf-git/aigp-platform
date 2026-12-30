"""The hourly cost rollup: components per use case and the AIGP line, Unknown on a missing price, Price List reads,
and v1 rows skipped by the state map."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal

from aigp_console_api.cost_rollup.contracts import (
    USAGE_COST_PARTITION,
    CostComponent,
    UsageCostRecord,
)
from aigp_console_api.cost_rollup.rollup import PLATFORM_REF, UseCaseMeter, run
from aigp_console_api.providers.aws.cost_rollup_trigger import PriceList
from aigp_console_api.providers.aws.state import UsageCostMap
from apps.console.api.tests.support.cost_rollup import FakePartitionTable, FakePricing

RUNTIME = "arn:aws:bedrock-agentcore:us-west-2:111122223333:runtime/a-abc123"
NOW = datetime(2026, 12, 30, 5, tzinfo=UTC)
UNITS = {("AmazonBedrockAgentCore", "Policy:Consumption-based:Authorization-API-Invocations"): Decimal("0.001"),
         ("AmazonBedrock", "GuardrailChecks-ContentFilterCheckUnitsConsumed"): Decimal("0.01"),
         ("AWSLambda", "Lambda-GB-Second-ARM"): Decimal("0.5"), ("AWSLambda", "Request-ARM"): Decimal("0.1"),
         ("AmazonCloudWatch", "DataProcessing-Bytes"): Decimal("2")}


class Prices:
    def __init__(self, units, models):
        self._units, self._models = units, models

    def unit(self, service_code, usage_type):
        return self._units.get((service_code, usage_type))

    def model(self, model_id, token_type):
        return self._models.get((model_id, token_type))


def rollup(units=UNITS, models=None):
    meters = [UseCaseMeter(use_case_ref="use-case:a", model_id="m", profile_arn="profile-a", runtime_arn=RUNTIME,
                           functions=("fa",), log_groups=("/aws/lambda/fa",)),
              UseCaseMeter(use_case_ref=PLATFORM_REF, model_id=None, profile_arn=None, runtime_arn=None,
                           functions=("console-api",), log_groups=("/aws/lambda/console-api",))]
    spans = [("AgentCore.Runtime.Usage", f"{RUNTIME}/runtime-endpoint/DEFAULT", "", Decimal("1.25"), 4),
             ("AgentCore.Gateway.InvokeTarget", "gw", RUNTIME, Decimal("0.5"), 10),
             ("AgentCore.Gateway.InvokeTarget", "gw", "", Decimal("0.25"), 3),  # no calling runtime: the AIGP line
             ("AgentCore.Memory.Retrieve", "mem", RUNTIME, Decimal("0.1"), 1)]
    written: list[UsageCostRecord] = []
    report = run(meters, spans=lambda start, end: spans,
                 tokens=lambda start, end: {"profile-a": {"input": 1000, "output": 100}},
                 lambdas=lambda names, start, end: {"Lambda-GB-Second-ARM": Decimal(2), "Request-ARM": Decimal(1)},
                 logs=lambda names, start, end: {"DataProcessing-Bytes": Decimal("0.5")},
                 guards=lambda ref: ("ContentFilter",), closed=lambda ref, days: set(days[1:]), put=written.append,
                 prices=Prices(units, {("m", "input"): Decimal("0.001"), ("m", "output"): Decimal("0.01")}
                               if models is None else models),
                 now=NOW, start=date(2026, 12, 1))
    return report, {record.use_case_ref: record for record in written}


def test_a_use_case_is_priced_by_component_and_an_uncalled_span_lands_on_the_aigp_line():
    report, rows = rollup()
    assert report.failed == []
    use_case, platform = rows["use-case:a"], rows[PLATFORM_REF]
    assert use_case.day == date(2026, 12, 30) and use_case.window_end == NOW  # today: rewritten each hour
    assert use_case.components == {
        CostComponent.runtime: Decimal("1.25"), CostComponent.gateway: Decimal("0.5"),
        CostComponent.memory: Decimal("0.1"), CostComponent.policy: Decimal("0.010"),
        CostComponent.guardrail: Decimal("0.10"), CostComponent.model: Decimal("2.000"),
        CostComponent.lambda_: Decimal("1.1"), CostComponent.logs: Decimal("1.0")}
    assert use_case.total_usd == Decimal("6.06") and use_case.unknown == []
    assert platform.components[CostComponent.gateway] == Decimal("0.25")
    assert platform.components[CostComponent.policy] == Decimal("0.003")
    assert CostComponent.model not in platform.components and CostComponent.guardrail not in platform.components


def test_a_missing_price_makes_that_component_unknown_and_the_total_leaves_it_out():
    _report, rows = rollup(units={key: value for key, value in UNITS.items() if key[0] != "AWSLambda"}, models={})
    record = rows["use-case:a"]
    assert record.components[CostComponent.lambda_] is None and record.components[CostComponent.model] is None
    assert record.unknown == [CostComponent.model, CostComponent.lambda_]
    assert record.total_usd == Decimal("1.25") + Decimal("0.5") + Decimal("0.1") + Decimal("0.010") \
        + Decimal("0.10") + Decimal("1.0")


def test_the_price_list_reads_each_service_once_and_matches_models_by_name():
    pricing = FakePricing([
        ("AWSLambda", "USW2-Lambda-GB-Second-ARM", "GB-Seconds", "0.0000133334", {}),
        ("AmazonBedrockFoundationModels", "USW2-MP:USW2_input_tokens_global_standard-Units", "1M tokens", "5",
         {"model": "Claude Opus 5.5"}),
        ("AmazonBedrockFoundationModels", "USW2-MP:USW2_input_tokens_standard-Units", "1M tokens", "5.5",
         {"model": "Claude Opus 5.5"})])
    prices = PriceList(region="us-west-2", client=pricing)
    assert prices.unit("AWSLambda", "Lambda-GB-Second-ARM") == Decimal("0.0000133334")
    assert prices.unit("AWSLambda", "Request-ARM") is None  # missing row: Unknown, never 0
    assert prices.model("global.anthropic.claude-opus-5-5-v1:0", "input") == Decimal(5) / Decimal(1_000_000)
    assert prices.model("anthropic.claude-opus-5-5-v1:0", "input") == Decimal("5.5") / Decimal(1_000_000)
    assert prices.model("global.anthropic.claude-opus-5-5-v1:0", "output") is None
    assert pricing.calls == ["AWSLambda", "AmazonBedrockFoundationModels"]


def test_the_state_map_skips_old_v1_rows():
    _report, rows = rollup()
    v2 = rows["use-case:a"]
    table = FakePartitionTable([
        {"pk": USAGE_COST_PARTITION, "sk": "use-case:a#2026-12-20",
         "document": json.dumps({"schema_version": "aigp.console.usage-cost-daily.v1", "total_usd": "1"})},
        {"pk": USAGE_COST_PARTITION, "sk": v2.sort_key, "document": v2.model_dump_json()}])
    costs = UsageCostMap(table, kind=USAGE_COST_PARTITION, model=UsageCostRecord)
    assert costs.values() == [v2] and list(costs) == [v2.sort_key]
    assert costs.get("use-case:a#2026-12-20") is None


def test_the_token_query_names_each_token_kind_with_a_tokens_alias():
    from aigp_console_api.providers.aws.cost_rollup_trigger import TOKEN_QUERY, TOKEN_TYPES
    assert all(f" as {kind}_tokens" in TOKEN_QUERY for kind in TOKEN_TYPES)
    assert " as output," not in TOKEN_QUERY  # Logs Insights refuses this alias
