#!/usr/bin/env bash
# Switch AIGP between the demo and production hardening profiles.
# Usage: production/switch.sh demo|production
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
mode="${1:-}"
case "$mode" in
  demo|production) ;;
  *) echo "usage: $0 demo|production" >&2; exit 2 ;;
esac
python3 - "$mode" <<'PY'
import json, pathlib, re, sys, tomllib
mode, path = sys.argv[1], pathlib.Path("production/hardening.toml")
# The edition switches are hub control-set values; before seed-hub the seed's (control_seed.json) are the bootstrap.
seed = json.loads(pathlib.Path("apps/console/infra/tools/control_seed.json").read_text(encoding="utf-8"))["editions"][mode]
edition = {"".join(part.title() for part in name.removeprefix("deployment.edition.").split("_")): str(value).lower()
           if isinstance(value, bool) else str(value) for name, value in seed.items() if name != "deployment.edition.key_mode"}
text = re.sub(r'(?m)^mode = "[a-z]+"$', f'mode = "{mode}"', path.read_text(encoding="utf-8"), count=1)
profile = tomllib.loads(text)["profiles"][mode]  # fails if the profile is missing
path.write_text(text, encoding="utf-8")
out = pathlib.Path("production/generated")
out.mkdir(exist_ok=True)
lines = [f"AIGP_HARDENING_MODE={edition['HardeningMode']}"]
console = dict(profile["console"])
# The platform factory reads its approved configuration from a versioned S3 object and fails closed
# without it. For a local Console, pass the operator's reference through; with none, leave the hook
# unset locally (onboarding effects answer 503) so the generated env still starts. Hosted stacks are
# unaffected: host.py never passes this hook.
import os
names = ["AIGP_CONSOLE_MANIFEST_BUCKET"] + [f"AIGP_CONSOLE_ONBOARDING_CONFIGURATION_{part}" for part in ("BUCKET", "KEY", "VERSION", "SHA256")]
reference = {name: os.environ.get(name, "") for name in names}
if console["AIGP_CONSOLE_ONBOARDING_FACTORY"].endswith("platform_onboarding:configure"):
    if all(reference.values()):
        console.update(reference)
    else:
        console["AIGP_CONSOLE_ONBOARDING_FACTORY"] = ""
        print("  onboarding factory: unset locally (export " + ", ".join(names) + " to enable it)")
lines += [f"{name}={value}" for name, value in console.items() if value]
(out / "console.env").write_text("\n".join(lines) + "\n", encoding="utf-8")
# One parameter-override file per Console template, for stacks deployed outside host.py.
params = out / "parameters"
params.mkdir(exist_ok=True)
values = edition
for template in sorted(pathlib.Path("apps/console/infra/templates").glob("*.yaml")):
    declared = set(re.findall(r"(?m)^  ([A-Za-z0-9]+):\n", template.read_text(encoding="utf-8").split("\nResources:", 1)[0]))
    pairs = [f"{name}={value}" for name, value in values.items() if name in declared]
    (params / f"{template.stem}.txt").write_text(" ".join(pairs) + "\n", encoding="utf-8")
print(f"Hardening profile: {mode}")
print(f"  tests skipped: {len(profile['skip_tests'])} paths; gate steps skipped: {profile['skip_gate_steps'] or 'none'}")
print(f"  seed edition parameters (bootstrap only): {edition}")
print("  local Console env: production/generated/console.env")
print("  per-template overrides: production/generated/parameters/<template>.txt")
PY
echo "Next: commit production/hardening.toml, then redeploy Console stacks with apps/console/infra/tools/host.py"
echo "      (it passes the hub head's edition, or the seed's before seed-hub); for other templates add"
echo "      --parameter-overrides \$(cat production/generated/parameters/<template>.txt); restart any local Console with the generated env."
