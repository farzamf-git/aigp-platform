"""In-memory SSM, CloudFormation and AgentCore control clients for the Gateway record and swap tests."""
from __future__ import annotations

ACCOUNT = "123456789012"
ARN = f"arn:aws:bedrock-agentcore:us-west-2:{ACCOUNT}"


class ParameterNotFound(Exception):
    pass


class FakeSsm:
    """get_parameter / put_parameter on a dict; ``calls`` records every write (and the order log)."""

    class exceptions:  # noqa: N801 - boto3 client shape
        ParameterNotFound = ParameterNotFound

    def __init__(self, log, values=None):
        self.values, self.log = dict(values or {}), log

    def get_parameter(self, Name):
        if Name not in self.values:
            raise ParameterNotFound(Name)
        return {"Parameter": {"Value": self.values[Name]}}

    def put_parameter(self, Name, Value, Overwrite, **_):
        if Name in self.values and not Overwrite:
            raise AssertionError("overwrite without Overwrite=True")
        self.values[Name] = Value
        self.log.append(("record", Name))


class FakeCfn:
    def __init__(self, outputs):
        self.outputs = outputs  # mutable: a step "updates" it

    def describe_stacks(self, StackName):
        return {"Stacks": [{"StackName": StackName, "Outputs": [
            {"OutputKey": key, "OutputValue": value} for key, value in self.outputs.items()]}]}


class FakeControl:
    """AgentCore control reads only; any delete_* call fails the test."""

    def __init__(self, gateway_status="READY", targets=(("route-1", "READY"),), policies=(("p1", "ACTIVE"),)):
        self.gateway_status, self.targets, self.policies = gateway_status, targets, policies

    def get_gateway(self, gatewayIdentifier):
        return {"status": self.gateway_status, "gatewayUrl": f"https://{gatewayIdentifier}.gateway.example"}

    def list_gateway_targets(self, **_):
        return {"items": [{"name": name, "status": status} for name, status in self.targets]}

    def list_policies(self, **_):
        return {"policies": [{"name": name, "status": status} for name, status in self.policies]}

    def __getattr__(self, name):
        if name.startswith("delete"):
            raise AssertionError(f"a swap never deletes ({name})")
        raise AttributeError(name)


def foundation_outputs(gateway_name="aigp-demo-gw", engine_name="aigp_demo_gw_routes"):
    gateway_id, engine_id = f"{gateway_name}-abc123defg", f"{engine_name}-xyz987wvut"
    return {"GatewayId": gateway_id, "GatewayArn": f"{ARN}:gateway/{gateway_id}",
            "GatewayUrl": f"https://{gateway_id}.gateway.example", "PolicyEngineId": engine_id,
            "PolicyEngineArn": f"{ARN}:policy-engine/{engine_id}"}
