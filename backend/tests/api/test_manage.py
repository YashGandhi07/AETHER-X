"""The owner-account commands (``python -m aether_api.manage``).

Commits to the PostgreSQL TEST database only (rows deleted before each test).
Every username and password here is a SYNTHETIC TEST FIXTURE. The terminal is
replaced by a TEST DOUBLE for ``getpass`` (in-process tests) or, for the
subprocess tests, by a plain pipe, which the commands must refuse.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from aether_api import manage
from aether_api.auth import AuthService
from aether_api.config import Settings
from aether_api.database import Database
from aether_api.db_models import AuditEvent, AuthSession, OwnerAccount
from aether_api.security import verify_password

from ..db_support import TEST_DB_NAME

OWNER = "fixture_owner"
PASSWORD = "TEST_FIXTURE terminal horse 31"
OTHER = "TEST_FIXTURE another horse 47"
BACKEND_DIR = Path(__file__).resolve().parents[2]


class FakeTerminal:
    """TEST DOUBLE for an interactive terminal: answers getpass prompts in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *answers: str | BaseException,
                 interactive: bool = True) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        monkeypatch.setattr(manage, "_interactive", lambda: interactive)
        monkeypatch.setattr(manage.getpass, "getpass", self._getpass)

    def _getpass(self, prompt: str = "Password: ", stream: Any = None) -> str:
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def db(clean_test_db: Database) -> Database:
    return clean_test_db


@pytest.fixture
def output(capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture) -> Iterator[Any]:
    """Everything the command printed or logged, so tests can check no password leaked."""
    caplog.set_level(logging.DEBUG)

    def read() -> str:
        captured = capfd.readouterr()
        return captured.out + captured.err + caplog.text
    yield read


def _owner(db: Database) -> OwnerAccount | None:
    with db.session() as session:
        return session.scalar(select(OwnerAccount))


# ---------- create-owner ----------


def test_create_owner_asks_twice_and_stores_only_a_hash(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                        output: Any) -> None:
    terminal = FakeTerminal(monkeypatch, PASSWORD, PASSWORD)
    assert manage.main(["create-owner", "--username", OWNER], db) == 0
    assert terminal.prompts == ["New password: ", "Repeat password: "]
    owner = _owner(db)
    assert owner is not None and owner.username == OWNER
    assert owner.password_hash.startswith("$argon2id$") and verify_password(owner.password_hash, PASSWORD)
    text = output()
    assert "Owner account created" in text and PASSWORD not in text


def test_mismatched_passwords_change_nothing(db: Database, monkeypatch: pytest.MonkeyPatch, output: Any) -> None:
    FakeTerminal(monkeypatch, PASSWORD, PASSWORD + "x")
    assert manage.main(["create-owner", "--username", OWNER], db) == 2
    assert _owner(db) is None
    text = output()
    assert "do not match" in text and PASSWORD not in text


def test_no_terminal_is_refused_before_any_prompt(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                   output: Any) -> None:
    terminal = FakeTerminal(monkeypatch, PASSWORD, PASSWORD, interactive=False)
    assert manage.main(["create-owner", "--username", OWNER], db) == 4
    assert terminal.prompts == [] and _owner(db) is None
    assert "Run this in a terminal" in output()


@pytest.mark.parametrize("argv", [["create-owner", "--username", OWNER, "--password-stdin"],
                                  ["reset-password", "--password-stdin"],
                                  ["create-owner", "--username", OWNER, "--password", PASSWORD]])
def test_password_options_no_longer_exist(db: Database, monkeypatch: pytest.MonkeyPatch, output: Any,
                                          argv: list[str]) -> None:
    terminal = FakeTerminal(monkeypatch, PASSWORD, PASSWORD)
    with pytest.raises(SystemExit) as exit_info:
        manage.main(argv, db)
    assert exit_info.value.code == 2 and terminal.prompts == [] and _owner(db) is None
    text = output()
    assert "unrecognized arguments" in text
    # argparse echoes the unknown arguments; a password typed as one is the
    # user's own shell history, but the program itself never stored it.
    with db.session() as session:
        assert session.scalars(select(AuditEvent)).all() == []


@pytest.mark.parametrize("password,message", [
    ("short", "at least 12 characters"),
    ("a" * 20, "less repetitive"),
    (f"my {OWNER} password", "must not contain the username"),
    ("x" * 300, "at most 256 characters"),
    ("", "at least 12 characters"),
])
def test_weak_passwords_are_refused_without_repeating_them(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                           output: Any, password: str, message: str) -> None:
    FakeTerminal(monkeypatch, password, password)
    assert manage.main(["create-owner", "--username", OWNER], db) == 2
    assert _owner(db) is None
    text = output()
    assert message in text
    if password:
        assert password not in text


@pytest.mark.parametrize("username", ["Bad Name", "ab", "x" * 40, "1starts_with_digit", "root;drop"])
def test_invalid_username_is_refused_before_asking_for_a_password(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                                  username: str) -> None:
    terminal = FakeTerminal(monkeypatch, PASSWORD, PASSWORD)
    assert manage.main(["create-owner", "--username", username], db) == 2
    assert terminal.prompts == [] and _owner(db) is None


def test_second_owner_is_refused_before_asking_for_a_password(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                              output: Any) -> None:
    AuthService(db, Settings()).create_owner(OWNER, PASSWORD)
    terminal = FakeTerminal(monkeypatch, OTHER, OTHER)
    assert manage.main(["create-owner", "--username", "second_owner"], db) == 1
    assert terminal.prompts == []
    assert "already exists" in output()


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), EOFError()])
def test_cancelling_at_the_prompt_changes_nothing(db: Database, monkeypatch: pytest.MonkeyPatch, output: Any,
                                                  interrupt: BaseException) -> None:
    FakeTerminal(monkeypatch, PASSWORD, interrupt)
    assert manage.main(["create-owner", "--username", OWNER], db) == 130
    assert _owner(db) is None
    text = output()
    assert "Cancelled" in text and "Traceback" not in text and PASSWORD not in text


# ---------- reset-password ----------


def test_reset_password_needs_the_terminal_and_ends_sessions(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                             output: Any) -> None:
    auth = AuthService(db, Settings())
    auth.create_owner(OWNER, PASSWORD)
    auth.login(OWNER, PASSWORD, "127.0.0.1")
    FakeTerminal(monkeypatch, OTHER, OTHER)
    assert manage.main(["reset-password"], db) == 0
    owner = _owner(db)
    assert owner is not None and verify_password(owner.password_hash, OTHER)
    assert not verify_password(owner.password_hash, PASSWORD)
    with db.session() as session:
        assert session.scalars(select(AuthSession.revoked_reason)).all() == ["password_reset"]
    text = output()
    assert "1 session(s) ended" in text and OTHER not in text and PASSWORD not in text


def test_reset_password_mismatch_keeps_the_old_password(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    AuthService(db, Settings()).create_owner(OWNER, PASSWORD)
    FakeTerminal(monkeypatch, OTHER, OTHER + "!")
    assert manage.main(["reset-password"], db) == 2
    owner = _owner(db)
    assert owner is not None and verify_password(owner.password_hash, PASSWORD)


def test_reset_without_an_owner_is_refused_before_asking(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    terminal = FakeTerminal(monkeypatch, OTHER, OTHER)
    assert manage.main(["reset-password"], db) == 1
    assert terminal.prompts == []


def test_reset_without_a_terminal_is_refused(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    AuthService(db, Settings()).create_owner(OWNER, PASSWORD)
    terminal = FakeTerminal(monkeypatch, OTHER, OTHER, interactive=False)
    assert manage.main(["reset-password"], db) == 4
    owner = _owner(db)
    assert terminal.prompts == [] and owner is not None and verify_password(owner.password_hash, PASSWORD)


# ---------- the real command in a real process, with a pipe instead of a terminal ----------


def _run(*argv: str, stdin: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "AETHER_DB_NAME": TEST_DB_NAME, "PYTHONPATH": str(BACKEND_DIR)}
    return subprocess.run([sys.executable, "-m", "aether_api.manage", *argv], input=stdin, text=True,
                          capture_output=True, cwd=BACKEND_DIR, env=env, timeout=60)


def test_piped_password_is_refused_by_the_real_command(db: Database) -> None:
    piped = f"{PASSWORD}\n{PASSWORD}\n"
    created = _run("create-owner", "--username", OWNER, stdin=piped)
    assert created.returncode == 4 and "Run this in a terminal" in created.stderr
    old_flag = _run("create-owner", "--username", OWNER, "--password-stdin", stdin=piped)
    assert old_flag.returncode == 2 and "unrecognized arguments: --password-stdin" in old_flag.stderr
    for result in (created, old_flag):
        assert PASSWORD not in result.stdout + result.stderr
    assert _owner(db) is None


def test_commands_only_ever_touch_a_test_database_from_tests() -> None:
    assert TEST_DB_NAME.endswith("_test")
