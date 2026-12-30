"""Deploy-tool speed rules: a web-only change rebuilds the web assets, never the SDK candidate or the
whole bundle; a checkout behind origin/main is refused before any step. Hermetic: git and the builder are faked."""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from apps.console.infra.tools import aigp_deploy, host


def test_a_web_only_change_rebuilds_the_web_assets_not_the_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "code_artifacts", lambda: ("console-lambda", "gateway-interceptors"))
    (tmp_path / "bundle.json").write_text(json.dumps({
        "source_revision": "a" * 40, "artifacts": {"gateway-interceptors": {}}, "templates": {"use-case-binding": {}}}))
    calls = []
    builder = SimpleNamespace(
        TEMPLATE_ARTIFACTS={"use-case-binding": "x"},
        stale_components=lambda manifest, root: {"web": "apps/console/web/src/App.tsx changed"},
        web_only=lambda bundle: calls.append(("web_only", bundle)),
        rebuild=lambda bundle, environment: calls.append(("rebuild", bundle)))

    def git(argv, **_):
        return SimpleNamespace(stdout="b" * 40 if argv[1] == "rev-parse" else "")
    host.rebuild_round(tmp_path, "demo", run=git, builder=builder)
    assert calls == [("web_only", tmp_path)]


def test_a_checkout_behind_origin_main_is_refused_before_any_step(tmp_path):
    seen = []

    def git(argv):
        seen.append(argv[0])
        return subprocess.CompletedProcess(argv, 0, stdout="3\n" if argv[0] == "rev-list" else "", stderr="")
    run = aigp_deploy.Run("demo", {"live_runner": {"receipts_dir": str(tmp_path)}}, git=git,
                          tool=lambda argv, env: pytest.fail("no step may run"),
                          account_of=lambda profile: pytest.fail("no AWS call may run"))
    with pytest.raises(aigp_deploy.Refused, match="3 commits behind origin/main"):
        aigp_deploy.cmd_up(run)
    assert seen == ["fetch", "rev-list"]
