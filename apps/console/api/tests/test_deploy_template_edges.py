"""The deploy view's arrows: template_edges reads "needs" from DependsOn, Ref, Fn::GetAtt and Fn::Sub."""
from aigp_console_api.native_deploy import template_edges

TEMPLATE = """
Parameters:
  Env: {Type: String}
Resources:
  Key: {Type: AWS::KMS::Key}
  Table:
    Type: AWS::DynamoDB::Table
    Properties: {SSESpecification: {KMSMasterKeyId: !GetAtt Key.Arn}, TableName: !Sub "${Env}-t"}
  Db:
    Type: AWS::RDS::DBInstance
    DependsOn: Table
    Properties: {KmsKeyId: !Ref Key, DBName: !Sub "${Table.Arn}-x"}
"""


def test_edges_from_template_intrinsics():
    assert template_edges(TEMPLATE) == ("Db Key", "Db Table", "Table Key")


def test_no_template_or_unparsable_gives_no_edges():
    assert template_edges(None) == ()
    assert template_edges("Resources: [unclosed") == ()


def test_ask_starts_the_trace_and_returns_its_id(monkeypatch):
    """The Console sends X-Amzn-Trace-Id and traceparent with one trace ID and returns it, so the answer links its logs."""
    import io
    import json
    import re
    import urllib.request
    from types import SimpleNamespace

    from aigp_console_api.native_deploy import StackDeploy

    class Cognito:
        def describe_user_pool_client(self, **_):
            return {"UserPoolClient": {"ClientSecret": "s", "AllowedOAuthScopes": ["a/b"]}}

        def describe_user_pool(self, **_):
            return {"UserPool": {"Domain": "d"}}

    sent = []

    def urlopen(request, timeout):
        sent.append(request)
        body = {"access_token": "t"} if "oauth2" in request.full_url else {"outcome": "blocked", "policy": "guard_in_prom"}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    deploy = StackDeploy(session=lambda: SimpleNamespace(client=lambda _: Cognito()), values=lambda _: {}, tags={})
    reply = deploy.ask(pool_id="us-west-2_x", client_id="c", gateway_url="https://g/", target="t", question="q")
    trace = reply["trace_id"]
    assert re.fullmatch(r"[0-9a-f]{32}", trace) and reply["outcome"] == "blocked"
    headers = dict(sent[1].header_items())
    assert headers["X-amzn-trace-id"] == f"Root=1-{trace[:8]}-{trace[8:]};Sampled=1"
    assert headers["Traceparent"].split("-")[1] == trace
