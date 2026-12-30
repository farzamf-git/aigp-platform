"""FinOps pricing, shared-cost allocation and usage sinks."""

from __future__ import annotations

import json
from decimal import Decimal

from aigp.governance.finops import (
    AllocationContext,
    BudgetLimit,
    BudgetPolicy,
    BudgetWindow,
    CostEstimator,
    EnforcementMode,
    FirehoseUsageSink,
    PricingStatus,
    RateCardLine,
    RateCardSnapshot,
    SharedAllocationRule,
    StaticRateCardProvider,
    UsageKind,
    allocate_shared_cost,
    allocation_from_identity,
    bedrock_request_metadata,
    usage_event,
)
from aigp_testing.aws_shapes import shaped


def _allocation() -> AllocationContext:
    return AllocationContext(
        application="example-agent",
        environment="test",
        use_case="consumer-processing",
        workflow_ref="workflow:test",
    )


def _estimator() -> CostEstimator:
    return CostEstimator(
        StaticRateCardProvider(
            RateCardSnapshot(
                version="test-rates@v1",
                lines=(
                    RateCardLine(
                        service="amazon-bedrock",
                        operation="converse",
                        unit="input_tokens",
                        price_per_unit=Decimal("0.003"),
                        unit_size=Decimal("1000"),
                    ),
                    RateCardLine(
                        service="amazon-bedrock",
                        operation="converse",
                        unit="output_tokens",
                        price_per_unit=Decimal("0.015"),
                        unit_size=Decimal("1000"),
                    ),
                ),
            )
        )
    )


def _policy(
    *,
    mode: EnforcementMode = EnforcementMode.ENFORCE,
    workflow_limit: str = "2",
) -> BudgetPolicy:
    return BudgetPolicy(
        ref="consumer-finops@v1",
        mode=mode,
        single_request_limit=Decimal("10"),
        limits=(
            BudgetLimit(
                window=BudgetWindow.WORKFLOW,
                amount=Decimal(workflow_limit),
            ),
        ),
        unknown_rate_reserve=Decimal("1"),
    )


def test_decimal_pricing_is_exact_and_unknown_units_are_explicit() -> None:
    priced = _estimator().estimate(
        service="amazon-bedrock",
        operation="converse",
        quantities={"input_tokens": 1000, "output_tokens": 200},
    )
    assert priced.amount == Decimal("0.006")
    assert priced.pricing_status is PricingStatus.PRICED

    partial = _estimator().estimate(
        service="amazon-bedrock",
        operation="converse",
        quantities={"input_tokens": 1000, "reasoning_tokens": 500},
    )
    assert partial.amount == Decimal("0.003")
    assert partial.pricing_status is PricingStatus.PARTIAL
    assert partial.unpriced_units == ("reasoning_tokens",)


def test_shared_allocation_conserves_the_source_amount() -> None:
    result = allocate_shared_cost(
        Decimal("10"),
        SharedAllocationRule(
            ref="gateway-requests@v1",
            weights={"agent-a": Decimal("1"), "agent-b": Decimal("2")},
        ),
    )
    assert sum(result.allocations.values(), Decimal("0")) == Decimal("10")
    assert result.remainder_owner == "agent-a"


def test_identity_adapter_pseudonymizes_sensitive_references_and_bounds_metadata() -> None:
    identity = {
        "principal": {"tenant_id": "tenant-a", "subject_key": "user-123"},
        "agent": {"agent_id": "supervisor"},
        "workload": {"workload_id": "runtime-a"},
        "job": {"job_id": "job-123"},
    }
    allocation = allocation_from_identity(
        identity,
        secret=b"s" * 32,
        application="example-agent",
        environment="test",
        use_case="consumer-processing",
        policy_ref="policy@v1",
    )
    assert allocation.principal_ref.startswith("hmac-sha256:")
    assert allocation.workflow_ref.startswith("hmac-sha256:")
    assert "user-123" not in allocation.principal_ref
    assert "job-123" not in allocation.workflow_ref

    metadata = bedrock_request_metadata(allocation, phase="extraction")
    assert len(metadata) <= 5
    assert metadata["application"] == "example-agent"
    assert "principal" not in metadata


def test_firehose_sink_preserves_decimal_as_json_string() -> None:
    @shaped("firehose")
    class Client:
        def __init__(self) -> None:
            self.request = None

        def put_record(self, **kwargs):
            self.request = kwargs

    client = Client()
    sink = FirehoseUsageSink("usage-stream", client=client)
    event = usage_event(
        estimator=_estimator(),
        allocation=_allocation(),
        kind=UsageKind.MODEL,
        service="amazon-bedrock",
        operation="converse",
        quantities={"input_tokens": 1000},
    )
    sink.append(event)

    assert client.request["DeliveryStreamName"] == "usage-stream"
    payload = json.loads(client.request["Record"]["Data"])
    assert payload["estimate"]["amount"] == "0.003"
    assert payload["quantities"]["input_tokens"] == "1000"




def test_cost_explorer_pages_by_hand_when_the_ce_client_cannot_paginate() -> None:
    """boto3's ce client has no get_cost_and_usage paginator; the adapter follows NextPageToken itself."""
    from datetime import date

    from aigp.governance.finops import CostExplorerAdapter, CostQuery

    @shaped("ce")
    class Ce:
        def __init__(self) -> None:
            self.tokens: list[str | None] = []

        def can_paginate(self, name: str) -> bool:
            return False

        def get_paginator(self, name: str):
            raise AssertionError("OperationNotPageableError")

        def get_cost_and_usage(self, **request):
            self.tokens.append(request.get("NextPageToken"))
            return {"ResultsByTime": [], "NextPageToken": None if request.get("NextPageToken") else "p2"}

    ce = Ce()
    CostExplorerAdapter(client=ce).grouped_costs(CostQuery(start=date(2026, 12, 1), end=date(2026, 12, 2)))
    assert ce.tokens == [None, "p2"]
