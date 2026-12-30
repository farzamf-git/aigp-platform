"""Affected-only gate selection (tools/ci_impact.py) on fake repositories, and the real map."""

from __future__ import annotations

import fcntl
import gzip
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


impact = _load("aigp_ci_impact", ROOT / "tools/ci_impact.py")
ci = _load("aigp_local_ci_for_impact", ROOT / "tools/local_ci.py")

FAKE_MAP = """
schema_version = "1"
full_gate = ["uv.lock", "*conftest.py"]

[docs]
paths = ["*.md"]
exclude = ["apps/web/public/*"]
steps = ["secret-scan"]
tests = ["tests/docs/test_links.py"]

[code]
steps = ["lock", "secret-scan", "lint"]
always = ["checks"]

[modules.checks]
tests = ["tests/test_policy.py"]

[trace.spawned_reads]
"tests/alpha/test_alpha.py" = ["sdk/alpha/alpha/*.txt"]

[modules.base]
imports = ["base"]
paths = ["sdk/base/*"]
tests = ["tests/base"]

[modules.alpha]
imports = ["alpha"]
paths = ["sdk/alpha/*"]
tests = ["tests/alpha"]

[modules.beta]
imports = ["beta"]
paths = ["sdk/beta/*"]
tests = ["tests/beta"]
test_reads = ["screens-shared"]

[modules.gamma]
imports = ["gamma"]
paths = ["sdk/gamma/*"]
tests = ["tests/gamma"]

[modules.web]
paths = ["apps/web/*"]
steps = ["web-build"]

[modules.screens]
paths = ["apps/screens/*"]
steps = ["web-build"]
path_reads = "file"

[modules.screens-shared]
paths = ["apps/screens/src/contract.ts"]
steps = ["web-build"]
"""

FAKE_FILES = {
    "tools/ci-impact.toml": FAKE_MAP,
    "uv.lock": "lock\n",
    "README.md": "# Fake\n",
    "sdk/base/base/__init__.py": "VALUE = 1\n",
    "sdk/alpha/alpha/__init__.py": "from base import VALUE\n",
    # beta uses alpha only through a lazy string import.
    "sdk/beta/beta/__init__.py": 'import importlib\nMOD = importlib.import_module("alpha")\n',
    "sdk/gamma/gamma/__init__.py": "import base\nfrom . import helpers\n",
    "sdk/gamma/gamma/helpers.py": "X = 1\n",
    "apps/web/main.ts": "export {}\n",
    "tests/test_policy.py": "def test_policy():\n    pass\n",
    "tests/docs/test_links.py": "def test_links():\n    pass\n",
    "apps/web/public/logo.md": "served by the web app\n",
    "tests/base/test_base.py": "def test_base():\n    pass\n",
    "tests/alpha/test_alpha.py": "import alpha\n",
    "tests/beta/test_beta.py": "import beta\n",
    # gamma's tests read a file owned by web and name the README.
    "tests/gamma/test_gamma.py": 'import gamma\nTEMPLATE = "apps/web/main.ts"\nDOC = "README.md"\n',
    # screens: one gamma test names its src directory; a gamma helper names its legacy directory.
    "apps/screens/src/page.ts": "export {}\n",
    "apps/screens/src/contract.ts": "export {}\n",
    "apps/screens/e2e/a.spec.ts": "export {}\n",
    "apps/screens/legacy/old.ts": "export {}\n",
    "tests/gamma/test_screens.py": 'SCREENS = "apps/screens/src"\n',
    "tests/gamma/support.py": 'LEGACY = "apps/screens/legacy"\n',
}


def _run(root: Path, *argv: str) -> None:
    subprocess.run(argv, cwd=root, check=True, capture_output=True)


def _commit(root: Path, message: str) -> None:
    _run(root, "git", "add", "-A")
    _run(
        root,
        "git",
        "-c",
        "user.name=Impact Test",
        "-c",
        "user.email=impact@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        message,
    )


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture(scope="module")
def base_repo(tmp_path_factory):
    root = tmp_path_factory.mktemp("impact") / "repo"
    root.mkdir()
    _run(root, "git", "init", "-q", "-b", "main")
    _write(root, FAKE_FILES)
    _commit(root, "base")
    _run(root, "git", "checkout", "-q", "-b", "change")
    return root


@pytest.fixture
def repo(base_repo, tmp_path):
    # One commit per module: commits are slow where system Git hooks scan them.
    return Path(shutil.copytree(base_repo, tmp_path / "repo", symlinks=True))


def _change(root: Path, files: dict[str, str]) -> dict:
    """Uncommitted edits: the selector counts them with the commits since the merge base."""
    _write(root, files)
    return impact.select(root, "main")


def test_a_module_change_runs_its_tests_and_its_reverse_dependencies_only(repo):
    _write(repo, {"sdk/alpha/alpha/__init__.py": "from base import VALUE\nY = 2\n"})
    _commit(repo, "change")
    selection = impact.select(repo, "main")

    assert selection["mode"] == "affected"
    assert selection["modules"] == ["alpha"]
    # beta imports alpha (through a string); base and gamma do not.
    assert set(selection["tests"]) == {"tests/alpha", "tests/beta", "tests/test_policy.py"}
    assert selection["tests"]["tests/beta"] == "tests use changed module(s) alpha"
    assert selection["tests"]["tests/test_policy.py"] == "always runs for a code change"
    assert {"lock", "secret-scan", "lint", "affected-tests"} <= set(selection["steps"])
    assert selection["lint_files"] == ["sdk/alpha/alpha/__init__.py"]


def test_a_path_string_in_a_test_makes_it_depend_on_the_owning_module(repo):
    selection = _change(repo, {"apps/web/main.ts": "export const x = 1\n"})

    assert selection["modules"] == ["web"]
    assert selection["steps"]["web-build"] == "module web changed"
    assert "tests/gamma" in selection["tests"]
    assert "lint" not in selection["steps"]  # no Python file changed


def test_a_path_read_of_a_file_scoped_module_selects_only_the_test_file_naming_it(repo):
    # PR #957: an e2e-only change ran every console API test because one of them named web/src.
    selection = _change(repo, {"apps/screens/e2e/a.spec.ts": "export const a = 1\n"})
    assert selection["modules"] == ["screens"]
    assert selection["tests"] == {"tests/test_policy.py": "always runs for a code change"}

    selection = _change(repo, {"apps/screens/src/page.ts": "export const p = 1\n"})
    assert selection["tests"] == {
        "tests/test_policy.py": "always runs for a code change",
        "tests/gamma/test_screens.py": "test names changed path(s) apps/screens/src",
    }


@pytest.mark.parametrize(
    ("path", "selected"),
    [
        # Shared code (not file-scoped): every test of the module that declares test_reads and
        # of the module whose test names a directory holding it.
        ("apps/screens/src/contract.ts", {"tests/beta", "tests/gamma"}),
        # A helper (not a test_ file) naming the path: every test of its module may call it.
        ("apps/screens/legacy/old.ts", {"tests/gamma"}),
    ],
)
def test_shared_code_and_helper_reads_still_select_the_whole_module(repo, path, selected):
    selection = _change(repo, {path: "export const changed = 1\n"})

    assert set(selection["tests"]) == {"tests/test_policy.py", *selected}


def test_changed_e2e_specs_run_on_desktop_when_the_profile_skips_the_browser_step(tmp_path):
    web = tmp_path / "apps/console/web/e2e"
    web.mkdir(parents=True)
    (web / "one.spec.ts").write_text("")
    changed = ["apps/console/web/e2e/one.spec.ts", "apps/console/web/e2e/gone.spec.ts"]
    assert impact.changed_specs(tmp_path, changed) == ["e2e/one.spec.ts"]  # deleted specs drop out
    # A shared e2e file (helper, seed, fixture) can change any spec: every spec runs.
    assert impact.changed_specs(tmp_path, [*changed, "apps/console/web/e2e/seed.json"]) == ["e2e/"]
    assert impact.changed_specs(tmp_path, ["apps/console/web/src/App.tsx"]) == []

    selection = {
        "mode": "affected",
        "steps": {"lock": "x", "web-units": "x", "browser-desktop-and-narrow": "x"},
        "tests": {},
        "browser_specs": ["e2e/one.spec.ts"],
    }
    by_name = {step.name: step for step in ci.validation_plan(ROOT, tmp_path, selection)}
    if "browser-desktop-and-narrow" in ci.skipped_gate_steps(ROOT):
        step = by_name[ci.CHANGED_SPECS_STEP]
        assert step.argv == ("npm", "run", "test:e2e", "--", "--project=desktop", "e2e/one.spec.ts")
        assert step.cwd == ROOT / "apps/console/web"
        assert step.requires == ("web-units",)
    else:  # the full browser step already runs every spec
        assert ci.CHANGED_SPECS_STEP not in by_name
    assert ci.CHANGED_SPECS_STEP not in {
        step.name for step in ci.validation_plan(ROOT, tmp_path, {**selection, "mode": "full"})
    }


def test_a_longer_rule_moves_a_test_out_of_an_always_run_glob(repo):
    # test_check_cfn.py: tests/unit/test_*.py always runs, but the template tests run with their module.
    text = FAKE_MAP.replace('tests = ["tests/test_policy.py"]', 'tests = ["tests/test_*.py"]').replace(
        'tests = ["tests/gamma"]', 'tests = ["tests/gamma", "tests/test_late.py"]'
    )
    _run(repo, "git", "checkout", "-q", "main")  # a map change since the base runs the full gate
    _write(repo, {"tools/ci-impact.toml": text, "tests/test_late.py": "import gamma\n"})
    _commit(repo, "late")
    _run(repo, "git", "checkout", "-q", "-B", "change")
    assert set(_change(repo, {"sdk/alpha/alpha/__init__.py": "Y = 3\n"})["tests"]) == {
        "tests/test_policy.py",
        "tests/alpha",
        "tests/beta",
    }
    selection = _change(repo, {"sdk/gamma/gamma/helpers.py": "X = 3\n"})
    assert selection["tests"]["tests/test_late.py"] == "tests use changed module(s) gamma"


def test_relative_imports_stay_inside_their_module(repo):
    selection = _change(repo, {"sdk/gamma/gamma/helpers.py": "X = 2\n"})

    assert set(selection["tests"]) == {"tests/gamma", "tests/test_policy.py"}


def test_documentation_only_runs_secret_scan_and_the_tests_that_read_documentation(repo):
    selection = _change(repo, {"README.md": "# Fake, edited\n"})

    assert selection["mode"] == "affected"
    assert selection["steps"] == {
        "secret-scan": "documentation changed",
        "affected-tests": "selected tests below",
    }
    assert selection["tests"] == {
        "tests/gamma/test_gamma.py": "reads documentation",
        "tests/docs/test_links.py": "documentation check",
    }


def test_a_file_the_code_serves_is_not_documentation_even_with_a_documentation_suffix(repo):
    selection = _change(repo, {"apps/web/public/logo.md": "served, edited\n"})

    assert selection["modules"] == ["web"]
    assert selection["steps"]["web-build"] == "module web changed"


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"uv.lock": "lock 2\n"}, "uv.lock: shared input in tools/ci-impact.toml full_gate"),
        ({"tests/conftest.py": "\n"}, "tests/conftest.py: shared input in tools/ci-impact.toml"),
        ({"unknown/thing.txt": "x\n"}, "unknown/thing.txt: no rule in tools/ci-impact.toml"),
        (
            {"sdk/base/base/__init__.py": "VALUE = 2\n"},
            "modules base: every module's tests use them",
        ),
    ],
)
def test_shared_or_unmatched_inputs_escalate_to_the_full_gate(repo, files, reason):
    selection = _change(repo, files)

    assert selection["mode"] == "full"
    assert any(item.startswith(reason) for item in selection["escalations"])


def test_renames_count_both_paths_and_uncommitted_files_are_included(repo):
    (repo / "unknown").mkdir()
    _run(repo, "git", "mv", "sdk/gamma/gamma/helpers.py", "unknown/helpers.py")  # staged
    (repo / "sdk/alpha/alpha/extra.py").write_text("Z = 1\n")  # untracked
    (repo / "tests/base/test_base.py").write_text("def test_base():\n    assert True\n")

    selection = impact.select(repo, "main")

    assert {
        "sdk/gamma/gamma/helpers.py",
        "unknown/helpers.py",
        "sdk/alpha/alpha/extra.py",
        "tests/base/test_base.py",
    } <= set(selection["changed_files"])
    assert selection["mode"] == "full"


def test_no_change_still_runs_lock_and_secret_scan(repo):
    selection = impact.select(repo, "main")

    assert selection["changed_files"] == []
    assert set(selection["steps"]) == {"lock", "secret-scan"}


def test_an_unknown_ref_fails_instead_of_guessing(repo):
    with pytest.raises(subprocess.CalledProcessError):
        impact.select(repo, "no-such-ref")


def test_the_plan_runs_only_selected_steps_and_records_what_did_not_run(tmp_path):
    selection = {
        "mode": "affected",
        "steps": {
            "lock": "always",
            "secret-scan": "always",
            "lint": "always",
            "python-environment": "prerequisite",
            "affected-tests": "selected",
            "browser-desktop-and-narrow": "module console-api changed",
        },
        "tests": {"tests/unit/agentic_memory": "x", "tests/unit/agentic_iam": "y"},
        "lint_files": ["sdk/runtime/src/aigp/execution/memory/x.py"],
    }
    plan = ci.validation_plan(ROOT, tmp_path, selection)
    full = ci.validation_plan(ROOT, tmp_path)
    by_name = {step.name: step for step in plan}

    assert {name.rpartition("-")[0] if name[-1].isdigit() else name for name in by_name} <= set(
        selection["steps"]
    )
    assert by_name["lint"].argv[-1] == selection["lint_files"][0]
    assert "sdk" not in by_name["lint"].argv
    chunks = [step for name, step in by_name.items() if name.startswith("affected-tests-")]
    selected = [path for step in chunks for path in step.argv[step.argv.index("-q") + 1 :]]
    assert 1 < len(chunks) <= ci.TEST_CHUNKS
    # Every selected test file exactly once, whole or as its top-level tests.
    assert len(selected) == len(set(selected))
    assert sorted({path.partition("::")[0] for path in selected}) == sorted(
        impact.test_chunks(ROOT, selection["tests"], 1)[0]
    )
    assert not any(step.allow_public_dependency_bootstrap for step in chunks)
    assert by_name["lint"].requires == ("python-environment",)
    record = ci.record_selection(selection, plan, full)
    assert "sdk-tests" in record["not_run"] and "check-cfn" in record["not_run"]
    skipped = ci.skipped_gate_steps(ROOT)
    assert ("browser-desktop-and-narrow" in record["skipped_by_hardening_profile"]) == (
        "browser-desktop-and-narrow" in skipped
    )
    assert ci.record_selection(None, full, full) == {
        "mode": "full",
        "reason": "default: no --changed-since",
    }


def _timed(root: Path, sizes: dict[str, int], seconds: dict[str, float]) -> None:
    _write(root, {name: "#" * size for name, size in sizes.items()})
    _write(root, {impact.DURATIONS_FILE: json.dumps({"schema_version": "1", "seconds": seconds})})


def test_chunks_balance_recorded_durations_and_start_the_longest_first(tmp_path):
    # Sizes alone would pair the two big files; their recorded durations say otherwise.
    _timed(
        tmp_path,
        {"t/test_slow.py": 10, "t/test_a.py": 100, "t/test_b.py": 100, "t/test_new.py": 50},
        {"t/test_slow.py": 90.0, "t/test_a.py": 20.0, "t/test_b.py": 20.0},
    )

    chunks = impact.test_chunks(tmp_path, ["t"], 2)

    # test_new.py has no record: 50 bytes at the recorded rate (130 s / 210 bytes) is ~31 s.
    assert chunks == [["t/test_slow.py"], ["t/test_a.py", "t/test_b.py", "t/test_new.py"]]
    assert impact.test_chunks(tmp_path, ["t/test_a.py"], 3) == [["t/test_a.py"]]


def test_a_file_longer_than_a_fair_chunk_is_split_into_its_top_level_tests(tmp_path):
    _timed(tmp_path, {"t/test_b.py": 1}, {"t/test_long.py": 90.0, "t/test_b.py": 30.0})
    _write(tmp_path, {"t/test_long.py": "def test_x():\n    pass\n\n\nclass TestY:\n    pass\n"})

    chunks = impact.test_chunks(tmp_path, ["t"], 2)

    assert sorted(path for chunk in chunks for path in chunk) == [
        "t/test_b.py",
        "t/test_long.py::TestY",
        "t/test_long.py::test_x",
    ]
    assert len(chunks) == 2


def test_refreshed_durations_sum_each_file_and_drop_deleted_tests(tmp_path):
    _timed(tmp_path, {"t/test_a.py": 1, "t/test_b.py": 1}, {"t/test_a.py": 5.0, "t/gone.py": 1.0})
    report = tmp_path / "chunk.junit.xml"
    report.write_text(
        '<testsuites><testsuite><testcase file="t/test_b.py" time="1.25"/>'
        '<testcase file="t/test_b.py" time="0.5"/><testcase classname="no.file" time="9"/>'
        "</testsuite></testsuites>"
    )

    refreshed = impact.refresh_durations(tmp_path, [report])

    assert refreshed == {
        "schema_version": "1",
        "seconds": {"t/test_a.py": 5.0, "t/test_b.py": 1.75},
    }


def test_a_durations_file_with_another_schema_fails_instead_of_guessing(tmp_path):
    _write(tmp_path, {impact.DURATIONS_FILE: json.dumps({"schema_version": "2", "seconds": {}})})

    with pytest.raises(ValueError, match="schema_version"):
        impact.test_chunks(tmp_path, [], 2)


# Narrowing by the trace map (tools/ci_trace.py): drop only tests the change cannot reach.

CALC = "def f():\n    return 1\n\n\ndef g():\n    return 2\n"
F_EDIT = CALC.replace("return 1", "return 3")
MODULE_SELECTION = {"tests/alpha", "tests/beta", "tests/test_policy.py"}
TRACES = {
    "tests/alpha/test_alpha.py": ["sdk/alpha/alpha/calc.py::<module>", "sdk/alpha/alpha/calc.py::f"],
    "tests/alpha/test_alpha_g.py": [
        "sdk/alpha/alpha/calc.py::<module>",
        "sdk/alpha/alpha/calc.py::g",
        "sdk/alpha/alpha/table.txt",
        "sdk/alpha/alpha/",
    ],
    "tests/beta/test_beta.py": ["sdk/alpha/alpha/calc.py::<module>"],
    # The always-run check scans alpha's sources, like the repository-wide architecture tests.
    "tests/test_policy.py": ["sdk/alpha/alpha/calc.py", "sdk/alpha/alpha/"],
}


def _write_trace(root: Path, traces: dict, commit: str | None = None, spawned=()) -> None:
    keys = sorted({key for reached in traces.values() for key in reached})
    head = subprocess.check_output(("git", "rev-parse", "HEAD"), cwd=root, text=True).strip()
    trace = {
        "schema_version": impact.TRACE_SCHEMA,
        "commit": commit or head,
        "keys": keys,
        "tests": {
            path: {"reached": [keys.index(key) for key in reached], "spawned": path in spawned}
            for path, reached in traces.items()
        },
    }
    (root / impact.TRACE_MAP).parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(root / impact.TRACE_MAP, "wt") as stream:
        json.dump(trace, stream)


@pytest.fixture
def traced(repo):
    """The fake repository at a traced commit: alpha's two tests reach f and g respectively."""
    (repo / ".git/info/exclude").write_text("build/\n")
    _write(
        repo,
        {
            "sdk/alpha/alpha/calc.py": CALC,
            "sdk/alpha/alpha/table.txt": "rows\n",
            "tests/alpha/test_alpha_g.py": "import alpha\n",
        },
    )
    _commit(repo, "traced")
    _write_trace(repo, TRACES)
    return repo


def test_a_function_body_change_keeps_only_the_tests_that_started_it(traced):
    selection = _change(traced, {"sdk/alpha/alpha/calc.py": F_EDIT})

    assert set(selection["tests"]) == {"tests/alpha/test_alpha.py", "tests/test_policy.py"}
    assert selection["trace"]["used"] is True
    assert selection["trace"]["dropped"] == [
        "tests/alpha/test_alpha_g.py",
        "tests/beta/test_beta.py",
    ]


def test_an_import_time_change_keeps_every_test_that_imported_the_file(traced):
    selection = _change(traced, {"sdk/alpha/alpha/calc.py": "LIMIT = 2\n" + CALC})

    assert set(selection["tests"]) == MODULE_SELECTION
    assert selection["trace"]["dropped"] == []


def test_a_data_file_change_keeps_the_tests_that_opened_it(traced):
    selection = _change(traced, {"sdk/alpha/alpha/table.txt": "rows 2\n"})

    # The always-run check never opened the data file: the trace drops it too.
    assert set(selection["tests"]) == {"tests/alpha/test_alpha_g.py"}
    assert "tests/test_policy.py" in selection["trace"]["dropped"]


def test_the_trace_drops_always_run_and_documentation_tests_that_reached_nothing_changed(traced):
    traces = {**TRACES, "tests/gamma/test_gamma.py": ["apps/web/main.ts", "README.md"]}
    _write_trace(traced, traces)
    # A web-only change: the always-run check that scans Python sources does not run.
    web = _change(traced, {"apps/web/main.ts": "export const x = 2\n"})
    # gamma's test names the file (module rule) and opened it; its untraced test_screens.py stays.
    assert set(web["tests"]) == {"tests/gamma"}
    assert "tests/test_policy.py" in web["trace"]["dropped"]
    _run(traced, "git", "checkout", "-q", "--", "apps/web/main.ts")
    # A documentation change keeps the documentation checks and the tests that opened the file.
    _write(traced, {"docs.md": "# Other\n"})
    _commit(traced, "a second document")
    _write_trace(traced, traces)
    other = _change(traced, {"docs.md": "# Other, edited\n"})
    assert other["tests"] == {"tests/docs/test_links.py": "documentation check"}
    readme = _change(traced, {"README.md": "# Fake, edited\n"})
    assert set(readme["tests"]) == {"tests/docs/test_links.py", "tests/gamma/test_gamma.py"}


def test_without_a_trace_always_run_and_documentation_tests_all_stay(repo):
    web = _change(repo, {"apps/web/main.ts": "export const x = 2\n"})
    assert {"tests/test_policy.py", "tests/gamma"} <= set(web["tests"])
    assert web["trace"]["used"] is False


def test_an_added_or_deleted_file_keeps_the_tests_that_listed_or_checked_its_directory(traced):
    added = _change(traced, {"sdk/alpha/alpha/new.py": "X = 1\n"})
    (traced / "sdk/alpha/alpha/new.py").unlink()
    _run(traced, "git", "rm", "-q", "sdk/alpha/alpha/calc.py")
    deleted = impact.select(traced, "main")

    assert set(added["tests"]) == {"tests/alpha/test_alpha_g.py", "tests/test_policy.py"}
    # Its importers (calc.py::<module>) see a deleted file go.
    assert set(deleted["tests"]) == MODULE_SELECTION


def test_a_new_directory_counts_as_a_listing_of_the_deepest_one_that_existed(traced):
    selection = _change(traced, {"sdk/alpha/alpha/sub/new.py": "X = 1\n"})

    assert set(selection["tests"]) == {"tests/alpha/test_alpha_g.py", "tests/test_policy.py"}


def test_untraced_and_process_starting_tests_are_kept(traced):
    partial = {k: v for k, v in TRACES.items() if k != "tests/alpha/test_alpha_g.py"}
    _write_trace(traced, partial, spawned={"tests/beta/test_beta.py"})

    selection = _change(traced, {"sdk/alpha/alpha/calc.py": F_EDIT})

    assert set(selection["tests"]) == MODULE_SELECTION


def test_a_process_starting_test_with_declared_child_reads_is_narrowed_by_them(traced):
    _write_trace(traced, TRACES, spawned={"tests/alpha/test_alpha.py"})

    other = _change(traced, {"sdk/alpha/alpha/calc.py": CALC.replace("return 2", "return 4")})
    _run(traced, "git", "checkout", "-q", "--", "sdk/alpha/alpha/calc.py")
    read = _change(traced, {"sdk/alpha/alpha/table.txt": "rows 2\n"})

    # Its children read only the .txt files: an edit of g it never started drops it.
    assert "tests/alpha/test_alpha.py" in other["trace"]["dropped"]
    assert "tests/alpha" in read["tests"]  # and test_alpha_g.py, which opened the file


def test_changes_since_the_map_commit_count_not_only_the_branch(traced):
    g_edit = CALC.replace("return 2", "return 4")
    _write(traced, {"sdk/alpha/alpha/calc.py": g_edit})
    _commit(traced, "landed on main after the map was built")
    _run(traced, "git", "branch", "-f", "main", "HEAD")

    selection = _change(traced, {"sdk/alpha/alpha/calc.py": g_edit.replace("return 1", "return 3")})

    assert set(selection["tests"]) == {"tests/alpha", "tests/test_policy.py"}  # both alpha tests


def _shared_input_landed(root: Path) -> None:
    _write(root, {"uv.lock": "lock 2\n"})
    _commit(root, "lock")
    _run(root, "git", "branch", "-f", "main", "HEAD")


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        (lambda root: _write_trace(root, TRACES, commit="0" * 40), "is not an ancestor of HEAD"),
        (lambda root: (root / impact.TRACE_MAP).unlink(), "no build/ci-impact-map.json.gz"),
        (_shared_input_landed, "uv.lock changed since the map commit"),
    ],
)
def test_without_a_usable_map_nothing_is_dropped(traced, setup, reason):
    setup(traced)

    selection = _change(traced, {"sdk/alpha/alpha/calc.py": F_EDIT})

    assert set(selection["tests"]) == MODULE_SELECTION
    assert selection["trace"]["used"] is False
    assert reason in selection["trace"]["reason"]


@pytest.mark.parametrize(
    ("old", "new", "keys"),
    [
        ("def f():\n    return 1\n", "def f():\n    return 2\n", {"f"}),
        # A decorator may read the docstring at import time; an undecorated function's is its own.
        ('def f():\n    """a"""\n', 'def f():\n    """b"""\n', {"f"}),
        ('@a\ndef f():\n    """a"""\n', '@a\ndef f():\n    """b"""\n', {"<module>"}),
        # Decorators and defaults run at import time.
        ("@a\ndef f():\n    pass\n", "@b\ndef f():\n    pass\n", {"<module>"}),
        ("def f(x=1):\n    pass\n", "def f(x=2):\n    pass\n", {"<module>"}),
        ("def f():\n    pass\n", "def f():\n    pass\n\n\ndef g():\n    pass\n", {"<module>"}),
        (
            "class C:\n    def m(self):\n        return 1\n",
            "class C:\n    def m(self):\n        return 2\n",
            {"C.m"},
        ),
        (
            "def f():\n    def g():\n        return 1\n    return g\n",
            "def f():\n    def g():\n        return 2\n    return g\n",
            {"f", "f.<locals>.g"},
        ),
        ("X = 1\n", "X = 1  # a comment\n", set()),
    ],
)
def test_changed_keys_name_what_runs_the_edit(old, new, keys):
    assert impact.changed_keys("m.py", old, new) == {"m.py"} | {f"m.py::{key}" for key in keys}


def test_the_recorder_names_functions_like_changed_keys_and_sees_reads_and_processes(tmp_path):
    helper = (
        "class C:\n    def m(self):\n        return 1\n\n\n"
        "def outer():\n    def inner():\n        return 2\n\n    return inner()\n"
    )
    test = (
        "import pathlib\nimport subprocess\nimport sys\n\nimport helper\n\n\n"
        "def test_it():\n    assert helper.C().m() + helper.outer() == 3\n"
        "    assert pathlib.Path('data.txt').read_text() == 'x'\n"
        "    subprocess.run([sys.executable, '-c', 'pass'], check=True)\n"
    )
    test += "    assert not pathlib.Path('later.txt').exists()\n"
    # pkg is only imported; scanned is a package the test itself lists.
    test += "    import pkg.sub\n    assert sorted(p.name for p in pathlib.Path('scanned').iterdir())\n"
    _write(
        tmp_path,
        {
            "helper.py": helper,
            "data.txt": "x",
            "test_it.py": test,
            "pkg/__init__.py": "",
            "pkg/sub.py": "",
            "scanned/__init__.py": "",
        },
    )
    out = tmp_path / "trace.json"
    record = ("record", str(out), "--", "-q", "-p", "no:cacheprovider", "test_it.py")
    run = subprocess.run(
        (sys.executable, str(ROOT / "tools/ci_trace.py"), *record),
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout[-2000:]
    recorded = json.loads(out.read_text())
    edit = impact.changed_keys("helper.py", helper, helper.replace("return 2", "return 5"))

    assert recorded["exit"] == 0 and recorded["spawned"] is True
    assert {"helper.py::<module>", "helper.py::C.m", "data.txt", "later.txt?", "/"} <= set(
        recorded["reached"]
    )  # "/": the import system listed the root to find helper
    # The import system listing a regular package is not a listing: a file added to it is only
    # seen by importing its new name. A listing by the test's own code is.
    assert "pkg/" not in recorded["reached"] and "scanned/" in recorded["reached"]
    assert edit - {"helper.py"} <= set(recorded["reached"])
    assert "helper.py" not in recorded["reached"]  # imported, never read as text


def test_a_core_change_selects_tests_that_collect_on_their_own():
    # The affected-only chunks run without the rest of tests/unit importing the SDK first.
    tests = impact._expand(ROOT, "tests/unit/aigp")
    chunk = impact.test_chunks(ROOT, tests, 1)[0]
    run = subprocess.run(
        (sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *chunk),
        cwd=ROOT,
        capture_output=True,
        text=True,
    )

    assert run.returncode == 0, run.stdout[-2000:]


def test_a_second_landing_of_the_same_pr_is_refused_before_any_clone(tmp_path):
    lock = tmp_path / "land-7.lock"
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)  # what flock(1) holds on Linux
        (tmp_path / "land-7.lock.pid").write_text(str(os.getpid()))  # what macOS checks
        run = subprocess.run(
            ("bash", str(ROOT / "tools/land.sh"), "7", "branch"),
            env={**os.environ, "LAND_HOME": str(tmp_path)},
            capture_output=True,
            text=True,
        )
    assert run.returncode == 1 and "7 BUSY" in run.stdout
    assert sorted(p.name for p in tmp_path.iterdir()) == ["land-7.lock", "land-7.lock.pid"]


@pytest.mark.parametrize(
    ("meta", "reason"),
    [
        ("feature/x Fix the token check", "base branch is 'feature/x', not main"),
        ("main HOLD: merge after X-8", "title has HOLD"),
        ("main Fix the check (HOLD until review)", "title has HOLD"),
    ],
)
def test_a_pr_off_main_or_on_hold_is_refused_before_any_clone(tmp_path, meta, reason):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!/bin/sh\necho '{meta}'\n")
    (bin_dir / "gh").chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    run = subprocess.run(
        ("bash", str(ROOT / "tools/land.sh"), "8", "branch"),
        env={**os.environ, "LAND_HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    assert run.returncode == 1 and "8 REFUSED" in run.stdout and reason in run.stdout
    assert not any(p.is_dir() for p in home.iterdir())  # no clone was made


def test_a_corrupt_cache_is_recloned_and_a_failed_checkout_stops_the_landing(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    (bin_dir / "gh").write_text(f'#!/bin/sh\necho "gh $*" >> {calls}\necho "main Fix the check"\n')
    # Fake git: the cache has no HEAD; clones succeed; checking out the branch fails.
    (bin_dir / "git").write_text(
        f'#!/bin/bash\necho "git $*" >> {calls}\n'
        'case "$*" in *"rev-parse -q"*) exit 1;; *"checkout -q branch"*) exit 1;; esac\n'
        'if [ "$1" = clone ]; then d="${@: -1}"; mkdir -p "$d/.git"; fi\n'
    )
    for tool in ("gh", "git"):
        (bin_dir / tool).chmod(0o755)
    home = tmp_path / "home"
    (home / "land-cache" / ".git").mkdir(parents=True)  # no HEAD, no config
    run = subprocess.run(
        ("bash", str(ROOT / "tools/land.sh"), "9", "branch"),
        env={**os.environ, "LAND_HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}", "TESTS": "x"},
        capture_output=True,
        text=True,
    )
    log = calls.read_text().splitlines()
    assert run.returncode != 0, run.stdout + run.stderr
    assert f"git clone -q https://github.com/aigp-foundations/aigp-platform.git {home}/land-cache" in log
    assert not [c for c in log if "onboarding-agent" in c]  # no kit checkout any more
    assert not [c for c in log if c.startswith(("git push", "gh pr merge"))]


def test_a_landing_rebases_on_main_runs_the_union_and_retests_when_main_moves(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    count = tmp_path / "main-reads"
    (bin_dir / "gh").write_text(f'#!/bin/sh\necho "gh $*" >> {calls}\necho "main Fix the check"\n')
    (bin_dir / "uv").write_text(f'#!/bin/sh\necho "uv $*" >> {calls}\n')
    # Fake git: healthy caches; origin/main is A on the first read and B after, so main moves once mid-test.
    (bin_dir / "git").write_text(
        f'#!/bin/bash\necho "git $*" >> {calls}\n'
        f'if [ "$*" = "rev-parse origin/main" ]; then n=$(($(cat {count} 2>/dev/null || echo 0) + 1)); echo $n > {count}\n'
        '  [ $n = 1 ] && echo A || echo B; exit 0; fi\n'
        'if [ "$1" = clone ]; then d="${@: -1}"; mkdir -p "$d/.git" "$d/apps/console/infra/config" "$d/tools"\n'
        f'  echo \'commit = "{"a" * 40}"\' > "$d/apps/console/infra/config/demo.toml"; cp {SELECTOR} "$d/tools/"; fi\n'
    )
    for tool in ("gh", "uv", "git"):
        (bin_dir / tool).chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    run = subprocess.run(
        ("bash", str(ROOT / "tools/land.sh"), "10", "branch"),
        env={**os.environ, "LAND_HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}", "TESTS": "t.py"},
        capture_output=True,
        text=True,
    )
    log = calls.read_text().splitlines()
    assert run.returncode == 0 and "main moved during the test run" in run.stdout, run.stdout + run.stderr
    assert [c for c in log if c.startswith("git rebase")] == ["git rebase -q A", "git rebase -q B"]
    gate = "uv run --no-sync python tools/local_ci.py --prepare-dependencies --jobs 8 --changed-since origin/main"
    named = "uv run --no-sync pytest -q t.py"
    # The union: the automatic selection, then the named tests, on each try.
    assert [c.removesuffix(" --output build/gate") for c in log if c.startswith("uv run")] == [gate, named] * 2
    after_retest = log[[i for i, c in enumerate(log) if c.startswith("uv run --no-sync pytest")][-1] :]
    assert "git push -q --force-with-lease origin branch" in after_retest
    assert "gh pr merge 10 --merge" in after_retest


SELECTOR = " ".join(shlex.quote(str(ROOT / name)) for name in ("tools/ci_impact.py", "tools/ci-impact.toml"))


def _fake_landing_tools(tmp_path: Path, git_case: str = "") -> tuple[Path, Path]:
    """Fake gh, uv and git that log every call; clones make the files land.sh reads."""
    bin_dir, calls = tmp_path / "bin", tmp_path / "calls"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f'#!/bin/sh\necho "gh $*" >> {calls}\necho "main Fix the check"\n')
    (bin_dir / "uv").write_text(f'#!/bin/sh\necho "uv $*" >> {calls}\n')
    (bin_dir / "git").write_text(
        f'#!/bin/bash\necho "git $*" >> {calls}\n{git_case}'
        'if [ "$1" = clone ]; then d="${@: -1}"; mkdir -p "$d/.git" "$d/apps/console/infra/config" "$d/tools"\n'
        f'  echo \'commit = "{"a" * 40}"\' > "$d/apps/console/infra/config/demo.toml"; cp {SELECTOR} "$d/tools/"; fi\n'
    )
    for tool in ("gh", "uv", "git"):
        (bin_dir / tool).chmod(0o755)
    (tmp_path / "home").mkdir()
    return bin_dir, calls


def _land(tmp_path: Path, bin_dir: Path, *args: str, **env: str) -> subprocess.Popen:
    return subprocess.Popen(
        ("bash", str(ROOT / "tools/land.sh"), *args),
        # Without the caller's own landing settings (land.sh TESTS=... runs this test).
        env={**{k: v for k, v in os.environ.items() if k not in ("TESTS", "FULL", "LAND_HOME")},
             "LAND_HOME": str(tmp_path / "home"), "PATH": f"{bin_dir}:{os.environ['PATH']}", **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_landings_queue_behind_the_one_holding_the_queue_lock(tmp_path):
    bin_dir, calls = _fake_landing_tools(tmp_path)
    home = tmp_path / "home"
    (home / "land-queue.owner").write_text("41 12345\n")
    with (home / "land-queue.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)  # PR 41 is landing
        landing = _land(tmp_path, bin_dir, "42", "branch")
        assert landing.stdout.readline().startswith("42 QUEUED behind PR 41")
        assert not [c for c in calls.read_text().splitlines() if c.startswith("git rebase")]
    out, _ = landing.communicate(timeout=60)  # PR 41 finished: 42 takes the queue and lands
    log = calls.read_text().splitlines()
    assert landing.returncode == 0, out
    assert "git rebase -q " in log and "gh pr merge 42 --merge" in log
    assert (home / "land-queue.owner").read_text().split()[0] == "42"


def test_a_dead_landing_does_not_block_the_queue(tmp_path):
    bin_dir, calls = _fake_landing_tools(tmp_path)
    home = tmp_path / "home"
    holder = subprocess.Popen(
        (sys.executable, "-c", "import fcntl, sys; f = open(sys.argv[1], 'w'); "
         "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); sys.stdin.read()", str(home / "land-queue.lock")),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout.readline() == "held\n"
    (home / "land-queue.owner").write_text(f"41 {holder.pid}\n")
    holder.kill()  # kill -9: no trap ran, the lock file and the owner file stay behind
    holder.wait()
    landing = _land(tmp_path, bin_dir, "43", "branch")
    out, _ = landing.communicate(timeout=60)
    assert landing.returncode == 0 and "QUEUED" not in out, out
    assert "gh pr merge 43 --merge" in calls.read_text().splitlines()


def test_a_landing_without_tests_runs_only_the_automatic_selection(tmp_path):
    bin_dir, calls = _fake_landing_tools(tmp_path, 'case "$*" in "diff --name-only"*) echo sdk/x.py; exit 0;; esac\n')
    out, _ = _land(tmp_path, bin_dir, "44", "branch").communicate(timeout=60)
    runs = [c for c in calls.read_text().splitlines() if c.startswith("uv run")]
    assert runs == [
        "uv run --no-sync python tools/local_ci.py --prepare-dependencies --jobs 8 --changed-since origin/main "
        "--output build/gate"
    ], out


def test_a_documentation_only_landing_runs_the_selected_documentation_tests(tmp_path):
    # Fake git: every diff names one doc and nothing is tracked, so ci_impact.py selects docs.tests.
    bin_dir, calls = _fake_landing_tools(
        tmp_path, 'case "$*" in "diff --name-only"*) echo docs/x.md; exit 0;; esac\n'
    )
    out, _ = _land(tmp_path, bin_dir, "45", "branch").communicate(timeout=60)
    runs = [c for c in calls.read_text().splitlines() if c.startswith("uv run")]
    docs = impact.ImpactMap.load(ROOT).docs_tests
    assert docs and runs == [f"uv run --no-sync pytest -q {' '.join(docs)}"], out
    assert "gh pr merge 45 --merge" in calls.read_text().splitlines()


_TRACE_BUILD = 'case "$*" in *ci_trace.py*) echo \'{"traced": %d}\';; esac\n'
_MAP_HEAD = 'case "$*" in "rev-parse HEAD") echo %s; exit 0;; esac\n' % ("b" * 40)


def test_the_map_build_moves_a_stray_venv_aside_and_clones_into_a_directory_without_git(tmp_path):
    bin_dir, calls = _fake_landing_tools(tmp_path, _MAP_HEAD)
    (bin_dir / "uv").write_text((bin_dir / "uv").read_text() + _TRACE_BUILD % 3)
    stray = tmp_path / "home/land-map/aigp-platform"
    (stray / ".venv").mkdir(parents=True)
    (stray / ".venv/marker").write_text("moved aside")
    (stray / "leftover").write_text("removed")
    landing = _land(tmp_path, bin_dir, "map")
    out, _ = landing.communicate(timeout=60)
    assert landing.returncode == 0 and "map built" in out, out
    assert f"git clone -q --reference {tmp_path}/home/land-cache https://github.com/aigp-foundations/aigp-platform.git {stray}" in calls.read_text().splitlines()
    assert (stray / ".git").is_dir() and not (stray / "leftover").exists() and not (stray / ".venv").exists()
    assert (stray.parent / ".venv-stray/marker").read_text() == "moved aside"


def test_a_map_that_traced_nothing_fails_loudly(tmp_path):
    bin_dir, _ = _fake_landing_tools(tmp_path, _MAP_HEAD)
    (bin_dir / "uv").write_text((bin_dir / "uv").read_text() + _TRACE_BUILD % 0)
    landing = _land(tmp_path, bin_dir, "map")
    out, _ = landing.communicate(timeout=60)
    assert landing.returncode == 1 and "map FAIL traced no test file" in out, out


def test_a_map_build_that_cannot_clone_fails_loudly(tmp_path):
    bin_dir, _ = _fake_landing_tools(tmp_path, 'case "$*" in "clone -q --reference"*) exit 128;; esac\n')
    (tmp_path / "home/land-map/aigp-platform/.venv").mkdir(parents=True)
    landing = _land(tmp_path, bin_dir, "map")
    out, _ = landing.communicate(timeout=60)
    assert landing.returncode == 1 and "map FAIL cannot clone into" in out, out
