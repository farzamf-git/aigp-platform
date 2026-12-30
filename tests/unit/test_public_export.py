"""The public export: committed tree only, one commit, live-value files out, the scan fails on live values."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "aigp_public_export", Path(__file__).resolve().parents[2] / "tools/public_export.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
LIVE_ACCOUNT = "9876543" + "21098"


def _source(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "source"
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c"]):
        subprocess.run(["git", *args], cwd=root, env=ENV, check=True)
    return root


def test_export_keeps_allowed_committed_files_and_writes_one_commit(tmp_path):
    root = _source(tmp_path, {
        "README.md": "docs, arn:aws:iam::123456789012:role/x\n",
        "apps/console/infra/config/demo.toml": 'account = "' + LIVE_ACCOUNT + '"\n',
        "apps/console/infra/config/example.toml": 'account = "111122223333"\n',
        "CLAUDE.md": "agent notes\n", "secret.pem": "x\n", "notes/private.txt": "x\n",
        "infra/a.guard": "# F7." + "1: tags stay\n# Plan X-" + "4: every repo\n# F1: kept\nrule x {}\n",
    })
    (root / "uncommitted.md").write_text("working tree only\n")
    receipt = tool.export(root, tmp_path / "out")
    repo = tmp_path / "out/public-repository"
    assert sorted(receipt["files"]) == [
        "README.md", "apps/console/infra/config/example.toml", "infra/a.guard"]
    assert (repo / "infra/a.guard").read_text() == "# Tags stay\n# Every repo\n# F1: kept\nrule x {}\n"
    assert (root / "infra/a.guard").read_text().startswith("# F7.")  # the source is never changed
    assert set(receipt["excluded"]) == {
        "apps/console/infra/config/demo.toml", "CLAUDE.md", "secret.pem", "notes/private.txt"}
    assert receipt["scan"]["passed"] and not (repo / "uncommitted.md").exists()
    count = subprocess.run(["git", "rev-list", "--all", "--count"], cwd=repo, env=ENV,
                           capture_output=True, text=True, check=True).stdout.strip()
    author = subprocess.run(["git", "log", "-1", "--format=%an <%ae> %cn <%ce>"], cwd=repo, env=ENV,
                            capture_output=True, text=True, check=True).stdout.strip()
    assert author == f"{tool.AUTHOR_NAME} <{tool.AUTHOR_EMAIL}> {tool.AUTHOR_NAME} <{tool.AUTHOR_EMAIL}>"
    assert count == "1" and json.loads((tmp_path / "out/receipt.json").read_text()) == receipt


def test_scan_fails_on_live_values_and_accepts_placeholders(tmp_path):
    # Each live-looking value is split so that this file passes the scan of the export it is part of.
    root = _source(tmp_path, {"docs/a.md": "\n".join([
        f"arn:aws:iam::{LIVE_ACCOUNT}:role/x", "farzamf" + "+np@example.org", "someone" + "@amazon.com",
        "us-west-2_" + "Ab12Cd34E", "https://d1abcdefgh1234" + ".cloudfront.net",
        "https://w" + ".amazon.com/x",
        "https://docs.aws.amazon.com/ ok 111122223333 000000000001 key/0b3a7c2e-1111-4222-8333-944455556666",
    ])})
    receipt = tool.export(root, tmp_path / "out")
    kinds = sorted(finding["kind"] for finding in receipt["scan"]["findings"])
    assert kinds == ["amazon-email", "aws-account-id", "cloudfront-host", "cognito-pool-id",
                     "internal-host", "owner-email"]
    assert tool.main(["--root", str(root), "--output", str(tmp_path / "again")]) == 1
