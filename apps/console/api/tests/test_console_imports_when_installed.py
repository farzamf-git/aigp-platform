"""The Console API must import and run from an installed layout (Lambda /var/task), not only from the source checkout.

A module that indexes Path(__file__).parents for the repo root crashed every cold start in demo (IndexError).
Runtime reads of production/hardening.toml then failed in demo (AttributeError on MODE_FILE None), so the
bundle ships the file next to demo_mode.py and every reader goes through demo_mode.hardening_profile().
"""

import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

from apps.console.infra.tools import build_bundle as BUILDER

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "apps/console/api/src/aigp_console_api"

# Each profile value the Console reads at runtime, through the code path the routes use. The edition switches come
# from the verified hub head (T10.4, no env copy); hub_pair is replaced as conftest.py does, so no AWS read.
PROBE = """
import json
from fastapi import FastAPI
from fastapi.testclient import TestClient
import aigp_console_api.main
from types import SimpleNamespace
from aigp_console_api import control_bundles, demo_mode
from aigp_console_api.admin_routes import admin_router
from aigp_console_api.build_review import iam_analysis_value

edition = SimpleNamespace(parameters={"IamAnalysis": "report", "OnboardingWindowHours": "8"})
control_bundles.hub_pair = lambda _environ: (SimpleNamespace(edition=edition), None)

class Settings:
    def read(self): return None, 0
    def history(self): return []

app = FastAPI()
app.include_router(admin_router(None, Settings(), lambda name: name))
view = TestClient(app).get("/v1/admin/settings", headers={"X-AIGP-Actions": "settings:read", "X-AIGP-Subject": "actor:a"})
assert view.status_code == 200, view.text
print(json.dumps({"file": str(demo_mode.MODE_FILE), "mode": demo_mode.hardening_mode(), "iam": iam_analysis_value(control_bundles.hub_edition_value("IamAnalysis")), "settings": view.json()["profile"]}))
"""


def _run(task: Path):
    environment = {"PYTHONPATH": str(task), "PATH": "/usr/bin:/bin", "AIGP_HARDENING_MODE": "demo",
                   "AIGP_CONSOLE_AUTH_MODE": "development"}
    return subprocess.run([sys.executable, "-c", PROBE], cwd=task, capture_output=True, text=True, env=environment)


def _lambda_zip(tmp_path: Path) -> Path:
    target = tmp_path / "installation"
    shutil.copytree(SRC, target / "aigp_console_api", ignore=shutil.ignore_patterns("__pycache__"))
    BUILDER.add_create_time_only(target)
    BUILDER.add_hardening_profile(target)
    BUILDER.add_assistant_pack(target)
    archive = tmp_path / "console-lambda.zip"
    BUILDER.write_lambda_archive(target, archive)
    return archive


def test_lambda_zip_ships_hardening_and_agent_config(tmp_path):
    with zipfile.ZipFile(_lambda_zip(tmp_path)) as bundle:
        names = set(bundle.namelist())
        assert bundle.read(str(BUILDER.HARDENING_TARGET)) == BUILDER.HARDENING_SOURCE.read_bytes()
    agents = {f"aigp_console_api/aigp_agents/agents/{path.name}" for path in (SRC / "aigp_agents/agents").glob("*.toml")}
    assert agents and agents <= names
    assert "aigp_console_api/aigp_agents/model_profiles.toml" in names
    assert "aigp_console_api/aigp_agents/assistant-pack.json" in names  # generated docs pack and code map


def test_profile_values_resolve_from_a_shallow_install(tmp_path):
    # /var/task/aigp_console_api has only 4 parents; reproduce that depth under /tmp.
    task = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    try:
        with zipfile.ZipFile(_lambda_zip(tmp_path)) as bundle:
            bundle.extractall(task)
        result = _run(task)
        assert result.returncode == 0, result.stderr[-2000:]
        values = json.loads(result.stdout.strip().splitlines()[-1])
        assert Path(values["file"]) == (task / BUILDER.HARDENING_TARGET).resolve()
        assert values["mode"] == "demo"
        assert values["iam"] == "report"
        assert values["settings"] == {"IamAnalysis": "report", "OnboardingWindowHours": "8"}  # the head's edition
    finally:
        shutil.rmtree(task)


def test_an_install_without_the_profile_fails_closed_with_a_clear_error():
    task = Path(tempfile.mkdtemp(prefix="t", dir="/tmp"))
    try:
        shutil.copytree(SRC, task / "aigp_console_api", ignore=shutil.ignore_patterns("__pycache__", "hardening.toml"))
        BUILDER.add_create_time_only(task)  # the rest of a real install (tag policy, kit guard), so only the profile is missing
        result = _run(task)
        assert result.returncode != 0
        assert "RuntimeError: hardening.toml is in neither the Console package nor a source checkout" in result.stderr
        assert "AttributeError" not in result.stderr
    finally:
        shutil.rmtree(task)


def test_the_build_adds_the_profile_before_it_writes_the_zip():
    source = (ROOT / "apps/console/infra/tools/build_bundle.py").read_text(encoding="utf-8")
    assert source.index("add_hardening_profile(target)") < source.index("write_lambda_archive(target, archive)")
    assert source.index("add_assistant_pack(target)") < source.index("write_lambda_archive(target, archive)")


def test_the_copy_refuses_an_installation_without_the_console_package(tmp_path):
    with pytest.raises(ValueError, match="console package"):
        BUILDER.add_hardening_profile(tmp_path)
