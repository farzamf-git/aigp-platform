"""A fake SSM client holding the active Gateway record (gateway_binding), and a valid record to start from."""
from __future__ import annotations

import json

ACCOUNT, REGION = "111122223333", "us-west-2"
PARAMETER = "/aigp/demo/gateway/active"


def record(gateway_id: str = "aigp-demo-gw-abc123", engine_id: str = "aigp_demo_gw_routes-_8422z0mq1",
           previous: str = "") -> dict:
    """A record in the shape the deploy tool writes."""
    return {"version": 1, "gateway_id": gateway_id,
            "gateway_arn": f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:gateway/{gateway_id}",
            "gateway_url": f"https://{gateway_id}.gateway.bedrock-agentcore.{REGION}.amazonaws.com/mcp",
            "policy_engine_id": engine_id,
            "policy_engine_arn": f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:policy-engine/{engine_id}",
            "previous_gateway_id": previous, "updated_at": "2026-12-29T03:00:00Z",
            "updated_by": f"arn:aws:sts::{ACCOUNT}:assumed-role/aigp-demo-live-check/test"}


class FakeSsm:
    """``get_parameter`` / ``put_parameter`` on an in-memory map; counts reads so a test can see the cache."""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values, self.reads, self.writes = dict(values or {}), 0, []

    def get_parameter(self, Name):  # noqa: N803 - boto3 shape
        self.reads += 1
        if Name not in self.values:
            raise LookupError(f"ParameterNotFound: {Name}")
        return {"Parameter": {"Name": Name, "Value": self.values[Name]}}

    def put_parameter(self, Name, Value, Type="String", Overwrite=False):  # noqa: N803
        if Name in self.values and not Overwrite:
            raise LookupError(f"ParameterAlreadyExists: {Name}")
        self.values[Name] = Value
        self.writes.append((Name, json.loads(Value)))
        return {"Version": len(self.writes)}
