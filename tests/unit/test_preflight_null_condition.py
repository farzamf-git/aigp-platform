"""A statement whose condition is still unresolved (a GetAtt of the same stack) is left out of the simulation:
IAM refuses null content ("Policy input list item has invalid content", live 29 Dec)."""
import json

from apps.console.infra.tools import deploy_preflight


def test_statements_with_unresolved_condition_values_are_not_simulated():
    kept = {"Sid": "Read", "Effect": "Allow", "Action": "ssm:GetParameter", "Resource": ["arn:aws:ssm:x"]}
    null = {"Sid": "Kms", "Effect": "Allow", "Action": "kms:Decrypt", "Resource": ["arn:aws:kms:x"],
            "Condition": {"StringEquals": {"kms:EncryptionContext:a": None}}}
    docs = [json.loads(item) for item in deploy_preflight.policy_inputs([[kept, null]])]
    assert [s["Sid"] for d in docs for s in d["Statement"]] == ["Read"]


def test_a_route_without_use_cases_has_no_models_to_check():
    props = {"TargetConfiguration": {"Inference": {"Provider": {"Operations": [{"Path": "/model/{model}/invoke"}]}}}}
    assert deploy_preflight._route_models(props) == []
    props["TargetConfiguration"]["Inference"]["Provider"]["Operations"][0]["Models"] = [{"Model": "arn:aws:bedrock:x"}]
    assert deploy_preflight._route_models(props) == [{"Model": "arn:aws:bedrock:x"}]
