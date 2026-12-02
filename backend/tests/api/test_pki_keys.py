"""Section 7D: the CA key is encrypted with a passphrase, and every way of
failing to use it is refused before anything is written."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tools import pki

from .test_lan_readiness import LAN_IP, PASSPHRASE

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")


@pytest.fixture
def ca(tmp_path: Path) -> Path:
    folder = tmp_path / "pki"
    pki.create_ca(folder, PASSPHRASE, "TEST_FIXTURE private CA")
    return folder


def test_the_ca_key_is_encrypted_at_rest(ca: Path) -> None:
    pem = (ca / "ca.key").read_bytes()
    assert pem.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----")
    with pytest.raises(TypeError):                          # unusable without the passphrase
        serialization.load_pem_private_key(pem, password=None)
    key = serialization.load_pem_private_key(pem, password=PASSPHRASE)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    if os.name == "posix":
        assert stat.S_IMODE((ca / "ca.key").stat().st_mode) == 0o600


@pytest.mark.parametrize("passphrase", [b"", b"short", b"           x"])
def test_weak_passphrases_create_nothing(tmp_path: Path, passphrase: bytes) -> None:
    with pytest.raises(pki.PkiError, match="at least 12"):
        pki.create_ca(tmp_path / "pki", passphrase)
    assert not (tmp_path / "pki").exists()


def test_a_wrong_passphrase_issues_nothing_and_keeps_the_current_certificate(ca: Path) -> None:
    pki.issue_server(ca, [LAN_IP], PASSPHRASE)
    before = {name: (ca / name).read_bytes() for name in ("server.crt", "server.key")}
    for wrong in (b"TEST_FIXTURE wrong passphrase", PASSPHRASE.upper(), b""):
        with pytest.raises(pki.PkiError, match="Wrong CA passphrase"):
            pki.issue_server(ca, [LAN_IP], wrong, replace=True)
    assert {name: (ca / name).read_bytes() for name in before} == before
    pki.issue_server(ca, [LAN_IP], PASSPHRASE, replace=True)        # recovery: the right passphrase rotates
    assert (ca / "server.crt").read_bytes() != before["server.crt"]


def test_an_unencrypted_ca_key_from_before_7d_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "old"
    folder.mkdir()
    pki.create_ca(tmp_path / "new", PASSPHRASE)
    key = ec.generate_private_key(ec.SECP256R1())
    (folder / "ca.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                      serialization.NoEncryption()))
    (folder / "ca.crt").write_bytes((tmp_path / "new" / "ca.crt").read_bytes())
    with pytest.raises(pki.PkiError, match="not encrypted"):
        pki.issue_server(folder, [LAN_IP], PASSPHRASE)
    assert not (folder / "server.key").exists()


@pytest.mark.parametrize("damage", [b"", b"not a key", b"-----BEGIN ENCRYPTED PRIVATE KEY-----\nAAAA\n"])
def test_a_damaged_ca_key_is_refused(ca: Path, damage: bytes) -> None:
    (ca / "ca.key").write_bytes(damage)
    with pytest.raises(pki.PkiError, match="damaged"):
        pki.issue_server(ca, [LAN_IP], PASSPHRASE)


def test_a_missing_ca_or_a_mismatched_ca_certificate_is_refused(ca: Path, tmp_path: Path) -> None:
    with pytest.raises(pki.PkiError, match="run create-ca first"):
        pki.issue_server(tmp_path / "empty", [LAN_IP], PASSPHRASE)
    pki.create_ca(tmp_path / "other", PASSPHRASE)
    (ca / "ca.crt").write_bytes((tmp_path / "other" / "ca.crt").read_bytes())      # swapped certificate
    with pytest.raises(pki.PkiError, match="does not belong"):
        pki.issue_server(ca, [LAN_IP], PASSPHRASE)
    assert not (ca / "server.crt").exists()


@posix_only
def test_an_unreadable_ca_key_is_reported(ca: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads any file")
    (ca / "ca.key").chmod(0o000)
    try:
        with pytest.raises(pki.PkiError, match="Cannot read"):
            pki.issue_server(ca, [LAN_IP], PASSPHRASE)
    finally:
        (ca / "ca.key").chmod(0o600)


def test_cli_reads_the_passphrase_from_the_environment_and_never_prints_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv(pki.PASSPHRASE_ENV, PASSPHRASE.decode())
    folder = str(tmp_path / "pki")
    assert pki.main(["create-ca", folder]) == 0
    assert pki.main(["issue-server", folder, "--ip", LAN_IP]) == 0
    monkeypatch.setenv(pki.PASSPHRASE_ENV, "TEST_FIXTURE wrong passphrase")
    assert pki.main(["issue-server", folder, "--ip", LAN_IP, "--replace"]) == 2
    output = capsys.readouterr()
    assert "Wrong CA passphrase" in output.err
    assert PASSPHRASE.decode() not in output.out + output.err


def test_cli_without_a_terminal_or_passphrase_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv(pki.PASSPHRASE_ENV, raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert pki.main(["create-ca", str(tmp_path / "pki")]) == 2
    assert "AETHER_PKI_PASSPHRASE" in capsys.readouterr().err and not (tmp_path / "pki").exists()


def test_cli_refuses_mismatched_passphrases_at_the_terminal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(pki.PASSPHRASE_ENV, raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["TEST_FIXTURE passphrase one", "TEST_FIXTURE passphrase two"])
    monkeypatch.setattr(pki.getpass, "getpass", lambda prompt: next(answers))
    assert pki.main(["create-ca", str(tmp_path / "pki")]) == 2
    assert not (tmp_path / "pki").exists()
