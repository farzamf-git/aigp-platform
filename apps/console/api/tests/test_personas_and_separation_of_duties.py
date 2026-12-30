"""Plan WP CON-1: five personas in one role table, the recipe on the Console path, separation of duties."""
import json
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException
from starlette.requests import Request

from aigp_console_api.auth import resolve_principal
from apps.console.infra.tools import host as hosting
from tests.support.live_values import require_live_files

ROOT = Path(__file__).resolve().parents[4]
TOOLS = ROOT / "apps/console/infra/tools"
TABLE = json.loads((ROOT / "apps/console/infra/config/roles.json").read_text())
ROLES = TABLE["role_actions"]


def template(name):
    """Load a Console infrastructure template with CloudFormation tags."""
    return yaml.load((ROOT / "apps/console/infra/templates" / name).read_text(), Loader=hosting.CfnLoader)


def test_the_five_personas_are_the_role_table_groups_and_the_live_ones_are_in_the_x11_snapshot():
    require_live_files("apps/console/infra/config/shared-identity-snapshot.json")
    snapshot = json.loads((ROOT / "apps/console/infra/config/shared-identity-snapshot.json").read_text())
    live = {key.removeprefix("group:") for key in snapshot["blocking"] if key.startswith("group:")}
    # Owner decision 12 Dec: Control, Execute, Build, Owner (platform) and the super user; no viewer or observer.
    assert set(ROLES) == {"console-admin", "console-operator", "console-builder", "console-identity-admin",
                          "console-superuser"}
    # console-identity-admin and console-superuser have no group in the snapshot (owner-created in the shared pool).
    assert set(ROLES) - {"console-identity-admin", "console-superuser"} <= live


def test_persona_grants():
    # The Executor holds the former Observer's review and finding actions.
    assert {"hitl:decide", "findings:raise"} <= set(ROLES["console-operator"])
    assert {"execute:resilience", "temporal:read", "onboarding:read"} <= set(ROLES["console-operator"])
    assert not any(action.startswith(("control:", "governance:manage")) for action in ROLES["console-operator"])
    for actions in ROLES.values():
        assert len(actions) == len(set(actions))


def test_the_super_user_reads_everything_and_holds_the_owners_actions():
    reads = {action for actions in ROLES.values() for action in actions if action.endswith(":read")}
    assert reads | {"evidence:query"} | set(ROLES["console-identity-admin"]) == set(ROLES["console-superuser"])
    assert not any(action.endswith((":edit", ":activate", ":approve", ":decide")) for action in ROLES["console-superuser"])
    from aigp_console_api.enterprise import session_visibility
    assert "superuser" in session_visibility(set(ROLES["console-superuser"]))[0]
    for group in ("console-admin", "console-operator", "console-builder", "console-identity-admin"):
        assert "superuser" not in session_visibility(set(ROLES[group]))[0], group


def test_the_console_template_reads_the_role_table_from_its_parameter():
    variables = template("console.yaml")["Resources"]["ConsoleApiFunction"]["Properties"]["Environment"]["Variables"]
    assert variables["AIGP_CONSOLE_ROLE_ACTIONS"]["Fn::If"][2] == {"Ref": "RoleActionMappingsJson"}


def test_demo_identity_reads_the_role_table(monkeypatch):
    require_live_files()
    config = hosting.environment_config("demo")
    assert "RoleActionMappingsJson" not in config["identity"]
    identity = hosting.environment_identity({**config, "identity_from_ssm": {}}, ssm=None, pool_id="us-west-2_x")
    assert json.loads(identity["RoleActionMappingsJson"]) == ROLES


def test_demo_client_carries_the_one_short_token_lifetime_and_no_groups():
    text = (ROOT / "apps/console/infra/templates/shared-identity.yaml").read_text()
    resources = template("shared-identity.yaml")["Resources"]
    client = resources["BrowserClient"]["Properties"]
    assert (client["AccessTokenValidity"], client["IdTokenValidity"], client["RefreshTokenValidity"]) == (20, 20, 1)
    assert client["TokenValidityUnits"] == {"AccessToken": "minutes", "IdToken": "minutes", "RefreshToken": "days"}
    assert client["EnableTokenRevocation"] is True
    # Not tied to the onboarding window, and no persona groups created beside the live console-* groups.
    assert "window" not in text.lower().replace("never derived from the onboarding window", "")
    assert not [name for name, item in resources.items() if item["Type"] == "AWS::Cognito::UserPoolGroup"]


@pytest.mark.asyncio
async def test_incomplete_identity_is_401(monkeypatch):
    for key, value in {"AUTH_MODE": "oidc", "IDENTITY_PROVIDER": "cognito",
                       "PROVIDER_TENANT_MAPPINGS": json.dumps({"cognito:pool": "security-domain:aigp"})}.items():
        monkeypatch.setenv("AIGP_CONSOLE_" + key, value)
    claims = {"iss": "https://cognito-idp.us-west-2.amazonaws.com/us-west-2_x", "token_use": "access",
              "client_id": "browser", "scope": "openid", "cognito:groups": "[console-admin]"}
    request = Request({"type": "http", "headers": [],
                       "aws.event": {"requestContext": {"authorizer": {"jwt": {"claims": claims}}}}})
    with pytest.raises(HTTPException) as denied:
        await resolve_principal(request)
    assert denied.value.status_code == 401


def test_an_unreadable_profile_keeps_separation_of_duties(monkeypatch):
    from aigp_console_api import demo_mode

    def unreadable():
        raise RuntimeError("no hardening.toml")

    monkeypatch.setattr(demo_mode, "hardening_profile", unreadable)
    assert demo_mode.separation_of_duties_off() is None
    with pytest.raises(PermissionError):
        demo_mode.separation_of_duties_waiver(True, PermissionError("same person"))
    monkeypatch.setattr(demo_mode, "hardening_profile", lambda: ("demo", {"separation_of_duties": "false"}))
    assert demo_mode.separation_of_duties_off() is None  # only the TOML boolean false turns it off
    assert demo_mode.separation_of_duties_waiver(False, PermissionError("never raised")) is None


