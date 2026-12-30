"""use_case_delete: the Gateway and engine come from the active record, and an emptied rate limit is deleted."""
from __future__ import annotations

import json

from apps.console.infra.tools import use_case_delete
from tests.support.live_values import require_live_files
from tests.support.use_case_delete_fakes import FakeRateLimits, FakeSsm

ARN = "arn:aws:bedrock-agentcore:us-west-2:123456789012"
RECORD = {"version": 1, "gateway_id": "aigp-demo-gw2-abc123defg", "gateway_arn": f"{ARN}:gateway/aigp-demo-gw2-abc123defg",
          "gateway_url": "https://aigp-demo-gw2-abc123defg.gateway.example", "policy_engine_id": "aigp_demo_gw_routes-xyz",
          "policy_engine_arn": f"{ARN}:policy-engine/aigp_demo_gw_routes-xyz", "previous_gateway_id": "aigp-demo-gw-old",
          "updated_at": "2026-12-29T03:00:00Z", "updated_by": "actor:test"}
OLD = {"AIGP_HUB_GATEWAY_ID": "aigp-demo-gw-old", "AIGP_POLICY_ENGINE": f"ENFORCE {ARN}:policy-engine/old-engine"}


def test_the_record_names_the_gateway_and_engine_and_settings_are_read_only_before_it_exists():
    require_live_files()
    record = {"/aigp/demo/gateway/active": json.dumps(RECORD)}
    assert use_case_delete.gateway_and_engine(lambda _: FakeSsm(record), OLD, "demo") == (
        "aigp-demo-gw2-abc123defg", "aigp_demo_gw_routes-xyz")
    assert use_case_delete.gateway_and_engine(lambda _: FakeSsm({}), OLD, "demo") == ("aigp-demo-gw-old", "old-engine")


def test_a_rate_limit_left_without_entries_is_deleted_and_one_with_entries_is_updated():
    mine, other = ({"dimensions": {"$.context.jwt.client_id": client}} for client in ("c1", "c2"))
    control = FakeRateLimits({"rl-tool-calls": [mine], "rl-uc-rpm": [mine, other]})
    for limit in ("rl-tool-calls", "rl-uc-rpm"):
        use_case_delete._rate_delete(lambda _: control, {"id": limit, "parent": "gw", "client": "c1"}, {})
    assert control.limits == {"rl-uc-rpm": [other]}
