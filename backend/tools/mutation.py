"""Security mutation testing: break one protection at a time and check that
the tests meant to guard it fail. Developer-only and optional.

    cd backend
    .venv/bin/python -m tools.mutation --list          # the mutants
    .venv/bin/python -m tools.mutation                 # run them all (a few minutes)
    .venv/bin/python -m tools.mutation --only csrf-check auth-idle-expiry

Isolation (the working repository is never modified):
* ``backend/`` (tracked and untracked files, nothing Git ignores) is copied to
  a new temporary folder OUTSIDE the repository; every mutation is applied to
  that copy, one at a time, and undone before the next. The copy is deleted at
  the end, and the real files the mutants target are hashed before and after
  to prove they were never touched.
* Tests run against the PostgreSQL TEST database only (``*_test``); the run
  refuses any other name. Nothing touches the development database, real
  devices or the network beyond 127.0.0.1.
* Each mutant's tests run in their own process with a hard timeout, so a
  mutant that makes a test hang counts as detected instead of stalling.

Before any mutant, the selected tests are run unmodified: a mutant only means
something if its tests pass without it. A mutant "survives" when its tests
still pass with the protection broken: that is a gap in the tests, and the run
exits non-zero.

Mutants live in ``tools/security_mutants.json``: an id, what it breaks, the
file, an exact snippet that must occur exactly once, its replacement, and the
pytest arguments that must fail.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
MANIFEST = Path(__file__).with_name("security_mutants.json")
DEFAULT_TIMEOUT_S = 180


class MutationError(Exception):
    pass


@dataclass(frozen=True)
class Mutant:
    id: str
    breaks: str
    file: str
    find: str
    replace: str
    tests: tuple[str, ...]


@dataclass(frozen=True)
class Outcome:
    mutant: Mutant
    status: str            # "killed", "killed (timeout)", "SURVIVED"
    seconds: float


def load_manifest(path: Path = MANIFEST) -> list[Mutant]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    mutants = [Mutant(id=m["id"], breaks=m["breaks"], file=m["file"], find=m["find"], replace=m["replace"],
                      tests=tuple(m["tests"])) for m in raw]
    ids = [m.id for m in mutants]
    if len(ids) != len(set(ids)):
        raise MutationError("duplicate mutant ids in the manifest")
    for mutant in mutants:
        if mutant.find == mutant.replace or not mutant.tests:
            raise MutationError(f"{mutant.id}: a mutant must change something and name its tests")
        if Path(mutant.file).is_absolute() or ".." in Path(mutant.file).parts:
            raise MutationError(f"{mutant.id}: file must be a path inside backend/")
    return mutants


def apply(source: str, mutant: Mutant) -> str:
    """The mutated source; refuses snippets that are missing or ambiguous."""
    count = source.count(mutant.find)
    if count != 1:
        raise MutationError(f"{mutant.id}: snippet found {count} times in {mutant.file} (must be exactly once)")
    return source.replace(mutant.find, mutant.replace, 1)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_backend(source: Path, target: Path) -> None:
    """Copies the files Git would see (tracked + untracked, not ignored)."""
    listing = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=source,
                             capture_output=True, check=True).stdout.decode().split("\0")
    for name in filter(None, listing):
        origin = source / name
        if origin.is_file():
            destination = target / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, destination)


def _run_tests(copy: Path, args: Sequence[str], timeout_s: float, env: dict[str, str]) -> Optional[int]:
    """Exit code of pytest in the copy, or None on timeout (whole process group killed)."""
    process = subprocess.Popen([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *args],
                               cwd=copy, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
    try:
        return process.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return None


def _test_env(copy: Path) -> dict[str, str]:
    test_db = os.environ.get("AETHER_TEST_DB_NAME", "aether_x_test")
    if not test_db.endswith("_test"):
        raise MutationError(f"refusing to run against {test_db!r}: the database name must end in '_test'")
    return {**os.environ, "PYTHONPATH": str(copy), "AETHER_DB_NAME": test_db, "AETHER_TEST_DB_NAME": test_db,
            "AETHER_REQUIRE_DATABASE": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def run(mutants: Sequence[Mutant], *, source: Path = BACKEND, timeout_s: float = DEFAULT_TIMEOUT_S,
        report: Callable[[str], None] = print) -> list[Outcome]:
    targets = {m.file: source / m.file for m in mutants}
    before = {name: _digest(path) for name, path in targets.items()}
    workdir = Path(tempfile.mkdtemp(prefix="aether-mutation-"))
    if source.resolve() in workdir.resolve().parents or workdir.resolve() == source.resolve():
        raise MutationError("the temporary copy must be outside the repository")
    copy = workdir / "backend"
    outcomes: list[Outcome] = []
    try:
        _copy_backend(source, copy)
        # Mark the copy's root as a repository too, like the real one (the agent's
        # "never store credentials inside a Git repository" test relies on it).
        subprocess.run(["git", "init", "-q"], cwd=workdir, check=True)
        env = _test_env(copy)
        for mutant in mutants:                                # snippets must exist before anything runs
            apply((copy / mutant.file).read_text(encoding="utf-8"), mutant)
        baseline = sorted({arg for m in mutants for arg in m.tests if arg.endswith(".py")})
        report(f"baseline: running the selected test files unmodified ({len(baseline)} files)")
        if _run_tests(copy, baseline, timeout_s * 3, env) != 0:
            raise MutationError("the selected tests fail WITHOUT any mutation; fix them first")
        for mutant in mutants:
            path = copy / mutant.file
            original = path.read_text(encoding="utf-8")
            started = time.monotonic()
            try:
                path.write_text(apply(original, mutant), encoding="utf-8")
                code = _run_tests(copy, mutant.tests, timeout_s, env)
            finally:
                path.write_text(original, encoding="utf-8")   # undone before the next mutant
            status = "killed (timeout)" if code is None else "killed" if code != 0 else "SURVIVED"
            outcomes.append(Outcome(mutant, status, time.monotonic() - started))
            report(f"{status:17} {outcomes[-1].seconds:6.1f}s  {mutant.id}: {mutant.breaks}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        after = {name: _digest(path) for name, path in targets.items()}
        if after != before:
            raise MutationError("a real repository file changed during the run; inspect `git diff` now")
    return outcomes


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.mutation", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="list the mutants and exit")
    parser.add_argument("--only", nargs="+", metavar="ID", help="run only these mutants")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="seconds per mutant")
    args = parser.parse_args(argv)
    mutants = load_manifest()
    if args.only:
        unknown = set(args.only) - {m.id for m in mutants}
        if unknown:
            parser.error(f"unknown mutant ids: {', '.join(sorted(unknown))}")
        mutants = [m for m in mutants if m.id in args.only]
    if args.list:
        for mutant in mutants:
            print(f"{mutant.id:28} {mutant.file:34} {mutant.breaks}")
        return 0
    try:
        outcomes = run(mutants, timeout_s=args.timeout)
    except MutationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    survivors = [o for o in outcomes if o.status == "SURVIVED"]
    print(f"\n{len(outcomes) - len(survivors)} of {len(outcomes)} mutants detected; repository files unchanged.")
    for outcome in survivors:
        print(f"  NOT DETECTED: {outcome.mutant.id} ({outcome.mutant.breaks})")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
