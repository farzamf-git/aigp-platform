"""Token catalog gate: every token-bearing surface in AIGP traces to one catalog entry.

Phase 1 is report-only for live stacks: it changes no template or runtime code. It fails when a
template or Console source mints, accepts, forwards or stores a token that the catalog does not
list, when a catalogued authorizer's allowed clients or scopes differ from the template, when a
catalog entry points at nothing, or when the open findings differ from findings-baseline.yaml.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from aigp_delivery.iam.manifest.compiler import _load_cloudformation
from apps.console.infra.tools import iam_render

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "apps/console/infra/templates"
SOURCES = ROOT / "apps/console/api/src"
CATALOG = ROOT / "apps/console/infra/token-catalog"
KINDS = ROOT / "blueprints/shared/identity/manifests/token-kinds.yaml"
TOKEN_NAME = re.compile(r"TOKEN|API_?KEY|SECRET|CLIENT_?IDS?$|(?:CURSOR|SIGNING)_KEY|ALLOWED_?CLIENTS?|AUDIENCE|SCOPE", re.IGNORECASE)
# Token Vault and workload-identity calls: whoever holds these grants mints or fetches a credential.
TOKEN_ACTIONS = re.compile(r"bedrock-agentcore:(GetWorkloadAccessToken\w*|GetResourceOauth2Token|GetResourceApiKey)$")
TOKEN_RESOURCES = {
    "AWS::Cognito::UserPoolClient",
    "AWS::SecretsManager::Secret",
    "AWS::BedrockAgentCore::GatewayTarget",
    "AWS::BedrockAgentCore::WorkloadIdentity",
    "AWS::BedrockAgentCore::OAuth2CredentialProvider",
    "AWS::BedrockAgentCore::ApiKeyCredentialProvider",
}
RAW_KEY_ENV = re.compile(r":env\.\w*(?:CURSOR|SIGNING)_KEY$")
ENV_READ = re.compile(r"""(?:environ(?:\.get)?\(?\[?|getenv\()\s*["']([A-Z0-9_]+)["']""")
SOURCE_MARKERS = {
    "forwards-authorization": re.compile(r"""["']Authorization["']\s*:|rpc_metadata"""),
    "reads-authorization": re.compile(r"""get\(\s*["']authorization["']"""),
    "policy-session": re.compile(r"POLICY_SESSION_(?:HEADER|ID)"),
    "gateway-target-credentials": re.compile(r"credentialProviderConfigurations"),
}


def _walk(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield f"{path}.{key}" if path else str(key), key, item
            yield from _walk(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(item, f"{path}[{index}]")


def template_surfaces(template: Path) -> dict[str, object]:
    """Surface id -> the template value that carries the token contract, roles rendered from their catalog grants."""
    document = iam_render.rendered(template, load=_load_cloudformation)
    found: dict[str, object] = {}
    for name in document.get("Parameters") or {}:
        if TOKEN_NAME.search(name):
            found[f"{template.name}#Parameters.{name}"] = None
    for logical_id, resource in (document.get("Resources") or {}).items():
        base = f"{template.name}#{logical_id}"
        if resource.get("Type") in TOKEN_RESOURCES:
            found[base] = resource.get("Type")
        for path, key, item in _walk(resource.get("Properties") or {}):
            if key in {"CustomJWTAuthorizer", "JwtConfiguration", "AuthorizationScopes", "RequestHeaderAllowlist"}:
                found[f"{base}.{path}"] = item
            elif key == "Action":
                for action in [item] if isinstance(item, str) else item if isinstance(item, list) else []:
                    if isinstance(action, str) and TOKEN_ACTIONS.match(action):
                        found[f"{base}.grants.{action.split(':')[1]}"] = None
            elif re.search(r"(?:Environment\.Variables|EnvironmentVariables)\.[A-Z0-9_]+$", path) \
                    and TOKEN_NAME.search(key):
                found[f"{base}.env.{key}"] = None
    return found


def source_surfaces(root: Path = SOURCES) -> set[str]:
    found = set()
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        relative = path.relative_to(ROOT).as_posix()
        found.update(f"{relative}:env.{name}" for name in ENV_READ.findall(text) if TOKEN_NAME.search(name))
        found.update(f"{relative}:{marker}" for marker, pattern in SOURCE_MARKERS.items() if pattern.search(text))
    return found


def surfaces() -> dict[str, object]:
    found: dict[str, object] = {}
    for template in sorted(TEMPLATES.glob("*.yaml")):
        found.update(template_surfaces(template))
    found.update(dict.fromkeys(source_surfaces()))
    return found


def _load(name: str) -> dict:
    return yaml.safe_load((CATALOG / name).read_text(encoding="utf-8"))


def _owners(catalog: dict) -> dict[str, str]:
    owners: dict[str, str] = {}
    for section in ("tokens", "not_tokens"):
        for entry in catalog[section]:
            for surface in entry["surfaces"]:
                assert surface not in owners, f"{surface} is owned twice"
                owners[surface] = entry["id"]
    return owners


def _kinds() -> dict[str, dict]:
    return {kind["id"]: kind for kind in yaml.safe_load(KINDS.read_text(encoding="utf-8"))["kinds"]}


def open_findings(found: dict[str, object], catalog: dict) -> set[str]:
    owners = _owners(catalog)
    kinds = _kinds()
    findings = {f"untracked-surface:{surface}" for surface in found if surface not in owners}
    findings |= {f"unused-catalog-surface:{surface}" for surface in owners if surface not in found}
    findings |= {f"raw-key-in-env:{surface}" for surface in found if RAW_KEY_ENV.search(surface)}
    for entry in catalog["tokens"]:
        if entry["storage"] != kinds[entry["kind"]]["storage"]:
            findings.add(f"storage-drift:{entry['id']}:{entry['storage']}")
        if entry.get("scopes") == []:
            findings.add(f"unchecked-scope:{entry['id']}")
        for surface, expected in (entry.get("authorizers") or {}).items():
            if found.get(surface) != expected:
                findings.add(f"authorizer-drift:{surface}")
    return findings


def test_every_token_entry_uses_a_known_kind_and_the_required_fields():
    kinds = _kinds()
    parts = {"control", "build", "execution", "console", "observability", "live-check"}
    # config/roles.json owns the personas; "workload" is a machine principal, not a Console persona.
    personas = {*json.loads((ROOT / "apps/console/infra/config/roles.json").read_text())["personas"], "workload"}
    for entry in _load("aigp-tokens.yaml")["tokens"]:
        kind = kinds[entry["kind"]]
        assert set(kind["required"]) <= set(entry), (entry["id"], set(kind["required"]) - set(entry))
        assert entry["part"] in parts and set(entry["personas"]) <= personas, entry["id"]
        assert entry["surfaces"], f"{entry['id']} traces to nothing"


def test_open_findings_equal_the_baseline():
    """Ratchet: a new gap fails, and a closed gap fails until it leaves the baseline."""
    baseline = _load("findings-baseline.yaml")
    expected = {item["finding"] for item in baseline["gate"]}
    assert open_findings(surfaces(), _load("aigp-tokens.yaml")) == expected


def test_an_unlisted_token_surface_fails(tmp_path):
    template = tmp_path / "rogue.yaml"
    template.write_text(
        "Resources:\n  Fn:\n    Type: AWS::Lambda::Function\n    Properties:\n"
        "      Environment: {Variables: {DOWNSTREAM_API_KEY: abc}}\n", encoding="utf-8")
    found = template_surfaces(template)
    assert open_findings(found, {"tokens": [], "not_tokens": []}) == {
        "untracked-surface:rogue.yaml#Fn.env.DOWNSTREAM_API_KEY"}
