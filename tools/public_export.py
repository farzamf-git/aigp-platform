#!/usr/bin/env python3
"""Build the public export of this repository: same code and docs, no live deployment values.

    uv run python tools/public_export.py --output build/public-export

Reads the committed tree of --ref (default HEAD) with `git archive`, never the working
directory. Keeps only allowlisted roots, drops forbidden roots, suffixes and the known
live-value files, then writes `<output>/public-repository` as a new Git repository with
one commit and no remote, plus `<output>/receipt.json`. Last, it scans the written tree
for live values (account IDs, internal emails and hosts, Cognito pool IDs, CloudFront
hosts) and exits 1 if it finds any. It never pushes: publishing is an owner step.
Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
AUTHOR_NAME = "farzamfan"
AUTHOR_EMAIL = "275447638+farzamf-git@users.noreply.github.com"  # GitHub no-reply address

# Top-level entries that may be exported. Anything else at the root is left out.
ALLOWED_ROOTS = frozenset({
    ".dockerignore", ".github", ".gitignore", ".gitleaks.toml", ".pre-commit-config.yaml",
    ".python-version", "apps", "blueprints", "conftest.py", "CONTRIBUTING.md", "docs", "infra",
    "INSTALLING.md", "LICENSE", "NOTICE", "production", "pyproject.toml", "README.md", "scripts",
    "sdk", "SECURITY.md", "tests", "tools", "uv.lock",
})

# Files that hold the live demo deployment (account, Cognito domain, approver email, usernames,
# assumed-role ARNs). example.toml stays as the documented starting point.
LIVE_VALUE_FILES = {
    "apps/console/infra/config/demo.toml": "live demo environment (account, Cognito domain, emails)",
    "apps/console/infra/config/demo-policy-snapshot.json": "snapshot of live demo policies",
    "apps/console/infra/config/shared-identity-do-not-delete.json": "live shared identity record",
    "apps/console/infra/config/shared-identity-snapshot.json": "snapshot of live shared identity",
    "apps/console/infra/iam-catalog/calibration/companions.json": "live account in assumed-role ARNs",
    "apps/console/infra/iam-catalog/calibration/runtime_roles.json": "live account in assumed-role ARNs",
}

FORBIDDEN_PARTS = frozenset({
    ".local-secrets", "build", "dist", "cdk.out", "node_modules", "__pycache__", ".venv",
    ".pytest_cache", ".ruff_cache", ".aws",
})
FORBIDDEN_NAMES = frozenset({"AGENTS.md", "CLAUDE.md", "SESSION.md", ".env"})
FORBIDDEN_SUFFIXES = (".pem", ".key", ".whl", ".p12", ".pfx", ".tsbuildinfo")
# Public CA bundles that the code pins on purpose (published by AWS for RDS TLS).
PUBLIC_CA_CERTS = frozenset({"apps/console/infra/temporal_production/rds-ca.pem"})

# Documented placeholders that the scan accepts: the AWS documentation examples, any one digit
# repeated (999999999999), zero-padded counters (000000000001) and the synthetic test accounts below.
PLACEHOLDER_ACCOUNTS = frozenset({
    "123456789012", "111122223333", "111111111111", "210987654321", "567812345678",
})
PLACEHOLDER_COGNITO_POOLS = frozenset({"us-west-2_AbCdEfGhI"})
PUBLIC_CLOUDFRONT = frozenset({
    "d111111abcdef8.cloudfront.net",  # AWS documentation example
    "d2hvyiie56hcat.cloudfront.net",  # AWS Signer public Notation root certificate
})
PUBLIC_AMAZON_HOSTS = re.compile(r"^(?:[\w-]+\.)*aws\.amazon\.com$")  # docs, console, signin

SCANS = {
    # Not after "." (decimals) or after "hhhh-" (the last group of a UUID).
    "aws-account-id": re.compile(
        r"(?<![0-9A-Za-z.])(?<![0-9A-Fa-f]{4}-)\d{12}(?![0-9A-Za-z])"),
    "amazon-email": re.compile(r"[\w.+-]+@amazon\.com\b", re.IGNORECASE),
    "owner-email": re.compile(r"[\w.+-]*farzamf[\w.+-]*@[\w-]+(?:\.[\w-]+)+", re.IGNORECASE),
    "cognito-pool-id": re.compile(r"\b[a-z]{2}(?:-[a-z]+)+-\d_[A-Za-z0-9]{9}\b"),
    "cloudfront-host": re.compile(r"\b[a-z0-9][a-z0-9-]*\.cloudfront\.net\b", re.IGNORECASE),
    "internal-host": re.compile(
        r"\b(?:[\w-]+\.)+(?:amazon\.com|a2z\.com|aws\.dev)\b", re.IGNORECASE),
}


# Internal plan IDs at the start of a guard-file comment ("# F7.1: text", "# Plan X-4: text").
GUARD_PLAN_ID = re.compile(r"^# (?:F\d+\.\d+|Plan X-\d+): ?(\w?)", re.MULTILINE)


def public_guard(text: str) -> str:
    """Drop the plan ID from guard comments and capitalise what follows: "# F7.1: text" -> "# Text"."""
    return GUARD_PLAN_ID.sub(lambda match: "# " + match[1].upper(), text)


def _git(root: Path, *args: str, isolated: bool = False) -> bytes:
    # Never inherit GIT_DIR, GIT_INDEX_FILE or author overrides from the caller.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if isolated:
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                          capture_output=True).stdout


def exclusion_reason(name: str) -> str | None:
    """Why `name` stays out of the export, or None when it is exported."""
    path = PurePosixPath(name)
    if path.parts[0] not in ALLOWED_ROOTS:
        return "root not in the export allowlist"
    if name in LIVE_VALUE_FILES:
        return f"live value file: {LIVE_VALUE_FILES[name]}"
    if forbidden := FORBIDDEN_PARTS.intersection(path.parts):
        return f"forbidden directory {sorted(forbidden)[0]}"
    if path.name in FORBIDDEN_NAMES or path.name.startswith(".env."):
        return "agent or environment file"
    if name.endswith(FORBIDDEN_SUFFIXES) and name not in PUBLIC_CA_CERTS:
        return f"forbidden suffix {path.suffix}"
    return None


def read_tree(root: Path, ref: str) -> tuple[str, dict[str, tuple[bytes, int]]]:
    """Return the commit SHA and {path: (bytes, mode)} of the committed tree, from git archive."""
    commit = _git(root, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    files: dict[str, tuple[bytes, int]] = {}
    with tarfile.open(fileobj=io.BytesIO(_git(root, "archive", "--format=tar", commit))) as tar:
        for member in tar.getmembers():
            if member.isdir() or member.name == "pax_global_header":
                continue
            if not member.isfile():
                raise ValueError(f"{member.name}: only regular files can be exported")
            files[member.name] = (tar.extractfile(member).read(), member.mode)
    return commit, files


def _finding_allowed(kind: str, match: str) -> bool:
    if kind == "owner-email":
        return match.lower() == AUTHOR_EMAIL.lower()
    if kind == "aws-account-id":
        return (match in PLACEHOLDER_ACCOUNTS or len(set(match)) == 1
                or match.startswith("0000"))
    if kind == "cognito-pool-id":
        return match in PLACEHOLDER_COGNITO_POOLS or "EXAMPLE" in match.upper()
    if kind == "cloudfront-host":
        return match.lower() in PUBLIC_CLOUDFRONT
    if kind == "internal-host":
        return bool(PUBLIC_AMAZON_HOSTS.match(match.lower()))
    return False


def scan(tree: Path) -> list[dict]:
    """List every live-looking value in the text files under `tree` (the .git folder is skipped)."""
    findings = []
    for path in sorted(tree.rglob("*")):
        if ".git" in path.relative_to(tree).parts or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary (images): nothing text-shaped to leak
        if path.suffix == ".guard":
            for match in re.finditer(r"^# (F\d+\.\d+|Plan X-\d+):", text, re.MULTILINE):
                findings.append({"file": path.relative_to(tree).as_posix(),
                                 "line": text.count("\n", 0, match.start()) + 1,
                                 "kind": "guard-plan-id", "value": match[1]})
        for number, line in enumerate(text.splitlines(), 1):
            for kind, pattern in SCANS.items():
                for match in pattern.findall(line):
                    if not _finding_allowed(kind, match):
                        findings.append({"file": path.relative_to(tree).as_posix(),
                                         "line": number, "kind": kind, "value": match})
    return findings


def export(root: Path, output: Path, ref: str = "HEAD", author_name: str = AUTHOR_NAME,
           author_email: str = AUTHOR_EMAIL) -> dict:
    """Write the public repository and its receipt under `output`; return the receipt."""
    output = output.resolve()
    repo = output / "public-repository"
    if repo.exists():
        raise ValueError(f"{repo} already exists; remove it or choose a new --output")
    commit, files = read_tree(root, ref)
    excluded = {name: reason for name in files if (reason := exclusion_reason(name))}
    kept = {name: blob for name, blob in sorted(files.items()) if name not in excluded}
    rewritten = []
    for name, (data, mode) in kept.items():
        if name.endswith(".guard") and (text := public_guard(data.decode())) != data.decode():
            kept[name] = (text.encode(), mode)
            rewritten.append(name)
    repo.mkdir(parents=True)
    for name, (data, mode) in kept.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o755 if mode & 0o111 else 0o644)
    git = ("-c", f"core.hooksPath={os.devnull}", "-c", "commit.gpgsign=false",
           "-c", f"user.name={author_name}", "-c", f"user.email={author_email}")
    _git(repo, "init", "--quiet", "--template=", "--initial-branch=main", isolated=True)
    _git(repo, "add", "--all", isolated=True)
    _git(repo, *git, "commit", "--quiet", "-m", "AIGP platform public source", isolated=True)
    if _git(repo, "rev-list", "--all", "--count", isolated=True).strip() != b"1":
        raise ValueError("public repository has more than one commit")
    if _git(repo, "remote", isolated=True).strip():
        raise ValueError("public repository has a remote")
    hashes = {name: hashlib.sha256(data).hexdigest() for name, (data, _) in kept.items()}
    listing = "".join(f"{name}\0{digest}\n" for name, digest in hashes.items())
    findings = scan(repo)
    receipt = {
        "schema": "aigp.public-export-receipt.v1",
        "source_commit": commit,
        "public_commit": _git(repo, "rev-parse", "HEAD", isolated=True).decode().strip(),
        "file_count": len(hashes),
        "file_list_sha256": hashlib.sha256(listing.encode()).hexdigest(),
        "files": hashes,
        "excluded": dict(sorted(excluded.items())),
        "rewritten": {"guard plan IDs removed from comments": rewritten},
        "author": f"{author_name} <{author_email}>",
        "scan": {"passed": not findings, "findings": findings},
        "published": False,
    }
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ref", default="HEAD", help="commit to export (default HEAD)")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--author-name", default=AUTHOR_NAME, help="commit author and committer")
    parser.add_argument("--author-email", default=AUTHOR_EMAIL, help="commit author and committer")
    args = parser.parse_args(argv)
    receipt = export(args.root, args.output, args.ref, args.author_name, args.author_email)
    for finding in receipt["scan"]["findings"]:
        print(f"{finding['file']}:{finding['line']}: {finding['kind']}: {finding['value']}",
              file=sys.stderr)
    print(f"source {receipt['source_commit']} -> {args.output / 'public-repository'}: "
          f"{receipt['file_count']} files, {len(receipt['excluded'])} excluded, "
          f"scan {'passed' if receipt['scan']['passed'] else 'FAILED'}")
    return 0 if receipt["scan"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
