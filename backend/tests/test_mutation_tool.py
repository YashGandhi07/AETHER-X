"""The developer-only mutation tool (tools/mutation.py): its manifest stays in
step with the code, and a run never touches the real files.

The run tests use a tiny SYNTHETIC project in pytest's temporary folder, not
this repository; nothing here mutates NORTHFLINT code.
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
from pathlib import Path

import pytest

from tools.mutation import BACKEND, Mutant, MutationError, apply, load_manifest, run


def test_every_mutant_still_matches_the_code_exactly_once() -> None:
    mutants = load_manifest()
    assert len(mutants) >= 30
    for mutant in mutants:
        source = (BACKEND / mutant.file).read_text(encoding="utf-8")
        assert source.count(mutant.find) == 1, f"{mutant.id}: the protection moved; update the manifest"
        for path in [arg for arg in mutant.tests if arg.endswith(".py")]:
            assert (BACKEND / path).is_file(), f"{mutant.id}: {path} does not exist"


def test_apply_refuses_missing_or_ambiguous_snippets() -> None:
    mutant = Mutant("x", "y", "f.py", "check()", "pass", ("t.py",))
    assert apply("a\ncheck()\nb", mutant) == "a\npass\nb"
    for source in ("nothing here", "check()\ncheck()"):
        with pytest.raises(MutationError):
            apply(source, mutant)


def test_manifest_rejects_duplicates_and_no_ops(tmp_path: Path) -> None:
    entry = {"id": "a", "breaks": "b", "file": "f.py", "find": "x", "replace": "y", "tests": ["t.py"]}
    cases = [[entry, entry], [{**entry, "replace": "x"}], [{**entry, "tests": []}], [{**entry, "file": "../f.py"}]]
    for case in cases:
        path = tmp_path / "m.json"
        path.write_text(__import__("json").dumps(case))
        with pytest.raises(MutationError):
            load_manifest(path)


def _project(root: Path) -> Path:
    """A tiny SYNTHETIC project: one protection, one test that guards it, one that does not."""
    root.mkdir(parents=True)
    (root / "guard.py").write_text("def allowed(x):\n    if x < 0:\n        return False\n    return True\n")
    (root / "test_guard.py").write_text(
        "from guard import allowed\n\n"
        "def test_negative_refused():\n    assert allowed(-1) is False\n\n"
        "def test_positive_allowed():\n    assert allowed(1) is True\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root


def test_a_run_detects_survivors_and_never_changes_the_source(tmp_path: Path) -> None:
    source = _project(tmp_path / "project")
    before = hashlib.sha256((source / "guard.py").read_bytes()).hexdigest()
    leftovers_before = set(Path(tempfile.gettempdir()).glob("aether-mutation-*"))
    detected = Mutant("guard-removed", "negative check", "guard.py", "    if x < 0:", "    if False:",
                      ("test_guard.py", "-k", "negative"))
    survives = Mutant("guard-removed-weak-test", "negative check", "guard.py", "    if x < 0:", "    if False:",
                      ("test_guard.py", "-k", "positive"))
    outcomes = run([detected, survives], source=source, timeout_s=60, report=lambda line: None)
    assert [o.status for o in outcomes] == ["killed", "SURVIVED"]
    assert hashlib.sha256((source / "guard.py").read_bytes()).hexdigest() == before
    assert set(Path(tempfile.gettempdir()).glob("aether-mutation-*")) == leftovers_before   # copy removed


def test_a_mutant_that_hangs_counts_as_detected(tmp_path: Path) -> None:
    source = _project(tmp_path / "project")
    hang = Mutant("hang", "loop forever", "guard.py", "    if x < 0:", "    while True:\n        pass\n    if x < 0:",
                  ("test_guard.py", "-k", "negative"))
    outcomes = run([hang], source=source, timeout_s=3, report=lambda line: None)
    assert outcomes[0].status == "killed (timeout)"


def test_runs_refuse_a_database_that_is_not_a_test_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AETHER_TEST_DB_NAME", "aether_x_dev")
    source = _project(tmp_path / "project")
    mutant = Mutant("m", "b", "guard.py", "    if x < 0:", "    if False:", ("test_guard.py",))
    with pytest.raises(MutationError, match="must end in '_test'"):
        run([mutant], source=source, timeout_s=10, report=lambda line: None)


def test_tests_that_fail_without_mutation_stop_the_run(tmp_path: Path) -> None:
    source = _project(tmp_path / "project")
    (source / "test_guard.py").write_text("def test_broken():\n    assert False\n")
    mutant = Mutant("m", "b", "guard.py", "    if x < 0:", "    if False:", ("test_guard.py",))
    with pytest.raises(MutationError, match="WITHOUT any mutation"):
        run([mutant], source=source, timeout_s=10, report=lambda line: None)
