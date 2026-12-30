#!/bin/bash
# Land one PR: per-PR lock, refuse a non-main base or a HOLD title, fresh clone from a warm reference clone,
# then, inside the ONE landing queue, rebase on main, gate and merge.
#   bash tools/land.sh <PR> <branch>   land. The gate is local_ci.py --changed-since origin/main --jobs 8: the
#                                      checks the change can affect, chosen from the changed files and narrowed
#                                      by the trace map only when the map was built at an ancestor of HEAD
#                                      (otherwise nothing is narrowed). TESTS="<pytest args>" is optional and
#                                      only adds: those tests run after the gate with AIGP_FULL_TESTS=1 (a
#                                      test the demo profile skips still runs when named), never instead of
#                                      it. A documentation-only PR without TESTS runs the tests ci_impact.py
#                                      selects for it (docs.tests and the tests that read documentation,
#                                      narrowed by the trace map), without the web dependencies (FULL=1: the gate).
#   bash tools/land.sh map             build the ci-impact map at origin/main once (about 8 min);
#                                      every landing copies it, and each merge starts it in the background
# Queue: one landing at a time across all PRs. A landing holds flock(2) on $LAND_HOME/land-queue.lock from
#   the rebase to the merge, so it tests the real head of main and main cannot move under it. A waiting
#   landing prints "QUEUED behind PR <n>" and waits its turn. The kernel drops the lock when the holder exits
#   for any reason (a failure, Ctrl-C, kill -9), so a dead landing never blocks the queue, and the test
#   commands run with the lock's descriptor closed, so a leftover test process cannot hold it. The
#   retest-if-main-moved loop stays only as a safety net for a merge made outside land.sh.
# Tests run once: do not run them yourself before landing; this run is the one run. Its gate report stays in the
#   landing clone; build/gate/land-receipt.json (tree, selected tests, result) is also posted on the merged PR.
# The full gate never runs on its own here: only FULL=1 asks for it (and tools/release.py for a release).
# Paths default under /tmp; LAND_HOME moves them. No GitHub Actions: this runs on the owner's machine.
set -euo pipefail
URL=https://github.com/aigp-foundations/aigp-platform.git
H=${LAND_HOME:-/tmp}; REF=$H/land-cache; MAPD=$H/land-map
SELF=$(cd "$(dirname "$0")" && pwd)/$(basename "$0")
[ $# -ge 1 ] || { echo "usage: land.sh <PR> <branch> | land.sh map"; exit 2; }

lock() {  # one run per name; flock where present (Linux), else a live-pid check (macOS)
  exec 9>"$1"
  if command -v flock >/dev/null; then flock -n 9 || { echo "$2 BUSY another run holds $1"; exit 1; }
  elif [ -e "$1.pid" ] && kill -0 "$(cat "$1.pid")" 2>/dev/null; then echo "$2 BUSY another run holds $1"; exit 1; fi
  echo $$ > "$1.pid"; trap 'rm -f "'"$1"'.pid"' EXIT
}
queue() {  # the one landing queue (see the header): flock(2) on fd 8 through python3, present on macOS and Linux
  exec 8>"$H/land-queue.lock"
  local take='import fcntl, sys; fcntl.flock(8, fcntl.LOCK_EX | (fcntl.LOCK_NB if sys.argv[1] == "try" else 0))'
  if ! python3 -c "$take" try 2>/dev/null; then
    echo "$1 QUEUED behind PR $(cut -d' ' -f1 "$H/land-queue.owner" 2>/dev/null || echo unknown): waiting for it to finish"
    python3 -c "$take" wait || { echo "$1 FAIL cannot take the landing queue lock $H/land-queue.lock"; exit 1; }
  fi
  echo "$1 $$" > "$H/land-queue.owner"  # who holds the queue, for the next waiter's message only
}

if [ "$1" = map ]; then lock "$MAPD.lock" map; else lock "$H/land-$1.lock" "$1"; fi  # before any network
if [ "$1" != map ]; then  # PR #291 merged into an already-landed feature branch, so its fix never reached main
  META=$(gh pr view "$1" --json baseRefName,title -q '.baseRefName + " " + .title') || { echo "$1 REFUSED cannot read the PR base and title"; exit 1; }
  BASE=${META%% *}; TITLE=${META#* }
  [ "$BASE" = main ] || { echo "$1 REFUSED base branch is '$BASE', not main: retarget it with gh pr edit $1 --base main, then land again"; exit 1; }
  if [[ "$TITLE" =~ (^|[^[:alnum:]])HOLD([^[:alnum:]]|$) ]]; then
    echo "$1 REFUSED title has HOLD ('$TITLE'): remove HOLD from the title once the owner lifts it, then land again"; exit 1
  fi
fi
# Warm reference clone: objects only, so a clone takes seconds.
# A cache with no readable HEAD (found with no HEAD or config) is re-cloned, not trusted.
heal() { git --git-dir="$1/.git" rev-parse -q --verify HEAD >/dev/null 2>&1 || { rm -rf "$1"; git clone -q "$2" "$1"; }; }
heal "$REF" "$URL"; git -C "$REF" fetch -q origin

if [ "$1" = map ]; then
  D=$MAPD/aigp-platform; mkdir -p "$MAPD"
  if [ ! -d "$D/.git" ]; then  # a directory left without .git (a stray .venv) made every clone fail
    # The stray .venv is moved aside, not reused: the one found had lost pyvenv.cfg, so pytest did not import.
    rm -rf "$MAPD/.venv-stray"; if [ -d "$D/.venv" ]; then mv "$D/.venv" "$MAPD/.venv-stray"; fi
    rm -rf "$D"; git clone -q --reference "$REF" "$URL" "$D" || { echo "map FAIL cannot clone into $D"; exit 1; }
  fi
  { cd "$D" && git fetch -q origin && git checkout -q --detach origin/main && git clean -qfdx -e .venv -e build; } \
    || { echo "map FAIL cannot check out origin/main in $D"; exit 1; }
  HEAD_SHA=$(git rev-parse HEAD)
  [ "$(python3 -c 'import gzip,json,sys;print(json.load(gzip.open(sys.argv[1]))["commit"])' build/ci-impact-map.json.gz 2>/dev/null)" = "$HEAD_SHA" ] \
    && { echo "map current at ${HEAD_SHA:0:12}"; exit 0; }
  [ ! -d .venv ] || [ -f .venv/pyvenv.cfg ] || rm -rf .venv  # uv sync calls a broken venv "checked"
  uv sync -q --all-packages --all-extras --frozen || { echo "map FAIL uv sync in $D"; exit 1; }
  uv run --no-sync python tools/ci_trace.py build --jobs 8 > "$MAPD/build.log" 2>&1 || { echo "map FAIL"; tail -20 "$MAPD/build.log"; exit 1; }
  # A map that traced nothing narrows nothing: say so instead of reporting a build.
  python3 -c 'import json, sys; sys.exit(json.load(open(sys.argv[1]))["traced"] == 0)' "$MAPD/build.log" \
    || { echo "map FAIL traced no test file (see $MAPD/build.log): the map narrows nothing"; exit 1; }
  echo "map built at ${HEAD_SHA:0:12}"; exit 0
fi

PR=$1; BR=${2:?branch}; P=$H/land-$PR; D=$P/aigp-platform; LOG=$H/gate-$PR.log
rm -rf "$P" && mkdir -p "$P" && git clone -q --reference "$REF" "$URL" "$D" && cd "$D"
git checkout -q "$BR"
queue "$PR"  # held from here (rebase, gate, merge) until this script exits
# ci_impact.py uses the map only when its commit is an ancestor of HEAD, so a lagging map is safe.
[ -f "$MAPD/aigp-platform/build/ci-impact-map.json.gz" ] && mkdir -p build && cp "$MAPD/aigp-platform/build/ci-impact-map.json.gz" build/
# Rebase on the latest main, test, merge. Safety net: retest if main moved anyway (a merge made outside land.sh).
TRIES=3
for TRY in $(seq "$TRIES"); do
git fetch -q origin && TESTED=$(git rev-parse origin/main)
git rebase -q "$TESTED" || { echo "$PR CONFLICT"; git diff --name-only --diff-filter=U; git rebase --abort; exit 1; }
CHANGED=$(git diff --name-only origin/main...HEAD)
: > "$LOG"
# Documentation only (every changed path a ci-impact.toml docs path): the tests ci_impact.py selects for it.
DOCS=$([ -n "${TESTS:-}${FULL:-}" ] || python3 - "$CHANGED" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "tools")
import ci_impact
changed = sys.argv[1].splitlines()
if changed and all(ci_impact.ImpactMap.load(Path(".")).classify(path) == "docs" for path in changed):
    print("\n".join(ci_impact.select(Path("."), "origin/main")["tests"]))
PY
) || { echo "$PR FAIL cannot select the documentation tests"; exit 1; }
if [ -n "$DOCS" ]; then
  uv sync -q --all-packages --all-extras --frozen >> "$LOG" 2>&1 && uv run --no-sync pytest -q $DOCS >> "$LOG" 2>&1 8>&- \
    || { echo "$PR FAIL doc tests"; tail -20 "$LOG"; exit 1; }
else
  uv sync -q --all-packages --all-extras --frozen >> "$LOG" 2>&1
  # Decided once, before the gate: prepare when uv.lock changed or this clone has no web dependencies.
  PREP=""; { echo "$CHANGED" | grep '^uv.lock$' >/dev/null || [ ! -f apps/console/web/node_modules/.bin/playwright ]; } && PREP=--prepare-dependencies
  rm -rf build/gate  # local_ci.py refuses an existing evidence directory; a retest starts a new one
  uv run --no-sync python tools/local_ci.py $PREP --jobs 8 $([ -z "${FULL:-}" ] && echo --changed-since origin/main) --output build/gate >> "$LOG" 2>&1 8>&- \
    || { echo "$PR FAIL gate"; tail -30 "$LOG"; exit 1; }
  if [ -n "${TESTS:-}" ]; then  # the union: the named tests run as well, never instead
    AIGP_FULL_TESTS=1 uv run --no-sync pytest -q $TESTS >> "$LOG" 2>&1 8>&- \
      || { echo "$PR FAIL named tests"; tail -30 "$LOG"; exit 1; }
  fi
  python3 -c 'import json, sys
r = json.load(open(sys.argv[1])); s = r.get("selection", {})
print(json.dumps({"tree": sys.argv[2], "head": r["source_start"]["head"], "mode": s.get("mode"),
  "selected_tests": sorted(s.get("tests", {})), "named_tests": sys.argv[3], "trace": s.get("trace"),
  "passed": r["passed"], "active_seconds": r.get("active_seconds")}, indent=2))' \
    build/gate/report.json "$(git rev-parse 'HEAD^{tree}')" "${TESTS:-}" > build/gate/land-receipt.json 2>/dev/null || true
fi
git fetch -q origin
[ "$(git rev-parse origin/main)" = "$TESTED" ] && break
[ "$TRY" -lt "$TRIES" ] || { echo "$PR FAIL main moved after each of $TRIES test runs: nothing pushed or merged, land again"; exit 1; }
echo "$PR main moved during the test run (a merge outside land.sh): rebasing and testing again ($TRY of $TRIES)"
done
git push -q --force-with-lease origin "$BR" && for i in 1 2 3; do gh pr merge "$PR" --merge >/dev/null 2>&1 && break; sleep 10; done
STATE=$(gh pr view "$PR" --json state -q .state)
echo "$PR $STATE $(gh pr view "$PR" --json title -q .title)"
# Each merged PR carries its gate receipt (tree, selected tests, result; no secrets) as a comment. A failed post is reported, never retried: the merge stands.
if [ "$STATE" = MERGED ] && [ -s build/gate/land-receipt.json ]; then
  { printf 'Land receipt (`tools/land.sh`, `build/gate/land-receipt.json`):\n\n```json\n'; cat build/gate/land-receipt.json
    printf '\n```\n'; } | gh pr comment "$PR" --body-file - >/dev/null || echo "$PR WARN land receipt not posted"
fi
# Main moved: refresh the map off the PR path; a second landing meanwhile reuses the older (still ancestor) map.
nohup bash "$SELF" map 8>&- 9>&- > "$H/land-map.log" 2>&1 &  # the map run holds neither this PR's lock nor the queue
