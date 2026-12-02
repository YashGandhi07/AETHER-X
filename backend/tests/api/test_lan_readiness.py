"""Section 7C: the listener checks, the owner PKI tool and HTTPS-only
browser protections. Nothing here listens beyond 127.0.0.1;
certificates are TEST FIXTURES made in pytest's temporary folders."""

from __future__ import annotations

import datetime as dt
import http.client
import os
import re
import socket
import ssl
import stat
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from aether_agent.tls import ca_fingerprint, client_context
from aether_agent.transport import Transport
from aether_api import listener as listener_module
from aether_api import network
from aether_api.config import Settings
from aether_api.database import Database
from aether_api.listener import ListenerError, check_listener, require_startable, uvicorn_options
from aether_api.main import create_app
from aether_api.serve import main as serve_main
from tools import pki

from ..tls_fixtures import FixtureCA
from .account_support import PASSWORD, make_env

PASSPHRASE = b"TEST_FIXTURE CA passphrase"
LAN_IP = "192.168.77.20"          # a private address used only as certificate data; never bound


@pytest.fixture
def ca_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "pki"
    pki.create_ca(folder, PASSPHRASE, "TEST_FIXTURE private CA")
    return folder


# ---------- the listener ----------


def test_nothing_can_be_switched_on_by_accident() -> None:
    assert listener_module.LAN_LISTENER_AVAILABLE is False and network.REMOTE_AGENTS_AVAILABLE is False


def test_default_listener_is_loopback_without_proxy_trust() -> None:
    listener = check_listener("127.0.0.1", 8000)
    require_startable(listener)
    options = uvicorn_options(listener)
    assert options["host"] == "127.0.0.1" and options["proxy_headers"] is False
    assert options["forwarded_allow_ips"] == "" and options["server_header"] is False


@pytest.mark.parametrize("host, reason", [
    ("0.0.0.0", "every network"), ("::", "every network"), ("8.8.8.8", "not a private"),
    ("169.254.1.1", "not a private"), ("224.0.0.1", "not a private"), ("localhost", "IP address"),
    ("mac.local", "IP address"), (LAN_IP, "requires TLS"),
])
def test_unsafe_listeners_are_refused(host: str, reason: str) -> None:
    with pytest.raises(ListenerError, match=reason):
        check_listener(host, 8443)


def test_a_valid_lan_listener_checks_out_but_cannot_start(ca_folder: Path) -> None:
    pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE)
    listener = check_listener(LAN_IP, 8443, ca_folder / "server.crt", ca_folder / "server.key")
    assert listener.tls and not listener.loopback
    with pytest.raises(ListenerError, match="prepared but not enabled"):
        require_startable(listener)


def test_certificate_problems_are_refused(ca_folder: Path, tmp_path: Path) -> None:
    pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE)
    cert, key = ca_folder / "server.crt", ca_folder / "server.key"
    now = dt.datetime.now(dt.timezone.utc)
    with pytest.raises(ListenerError, match="expires in"):
        check_listener(LAN_IP, 8443, cert, key, now=now + dt.timedelta(days=85))
    with pytest.raises(ListenerError, match="not valid until"):
        check_listener(LAN_IP, 8443, cert, key, now=now - dt.timedelta(days=1))
    with pytest.raises(ListenerError, match="does not name"):
        check_listener("192.168.77.21", 8443, cert, key)
    with pytest.raises(ListenerError, match="CA certificate"):
        check_listener(LAN_IP, 8443, ca_folder / "ca.crt", ca_folder / "ca.key")
    with pytest.raises(ListenerError, match="both"):
        check_listener(LAN_IP, 8443, cert, None)
    other = FixtureCA(tmp_path / "other").server("other", hosts=(LAN_IP,))
    os.chmod(other.key, 0o600)
    with pytest.raises(ListenerError, match="not the key"):
        check_listener(LAN_IP, 8443, cert, other.key)
    if os.name == "posix":
        os.chmod(key, 0o644)
        with pytest.raises(ListenerError, match="readable by other users"):
            check_listener(LAN_IP, 8443, cert, key)


def test_serve_check_reports_and_never_starts_a_lan_listener(ca_folder: Path, monkeypatch: pytest.MonkeyPatch,
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("must not listen"))
    tls = ["--tls-cert", str(ca_folder / "server.crt"), "--tls-key", str(ca_folder / "server.key")]
    assert serve_main(["--host", LAN_IP, "--port", "8443", "--check", *tls]) == 2
    out = capsys.readouterr()
    assert f"OK: https://{LAN_IP}:8443" in out.out and "prepared but not enabled" in out.err
    assert serve_main(["--host", LAN_IP, "--port", "8443", *tls]) == 2
    assert serve_main(["--host", "0.0.0.0"]) == 2
    assert serve_main(["--check"]) == 0


# ---------- the owner PKI tool ----------


def test_pki_writes_private_keys_owner_only_and_never_overwrites(ca_folder: Path) -> None:
    if os.name == "posix":
        assert stat.S_IMODE(ca_folder.stat().st_mode) == 0o700
        assert stat.S_IMODE((ca_folder / "ca.key").stat().st_mode) == 0o600
    with pytest.raises(pki.PkiError, match="already holds a CA"):
        pki.create_ca(ca_folder, PASSPHRASE)
    pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE)
    with pytest.raises(pki.PkiError, match="already exists"):
        pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE)
    if os.name == "posix":
        assert stat.S_IMODE((ca_folder / "server.key").stat().st_mode) == 0o600


@pytest.mark.parametrize("ips, days, reason", [
    (["0.0.0.0"], 90, "cannot name"), ([], 90, "at least one"), ([LAN_IP], 398, "1-397"), (["not-ip"], 90, "does not appear to be an IP")])
def test_pki_refuses_bad_server_requests(ca_folder: Path, ips: list[str], days: int, reason: str) -> None:
    with pytest.raises(pki.PkiError, match=reason):
        pki.issue_server(ca_folder, ips, PASSPHRASE, days=days)


def test_pki_refuses_a_folder_inside_a_git_repository(tmp_path: Path) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    with pytest.raises(pki.PkiError, match="Git repository"):
        pki.create_ca(tmp_path / "repo" / "pki", PASSPHRASE)


def test_pki_writes_where_it_checked_when_given_a_tilde_path(tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    # A quoted "~/pki" reaches the tool unexpanded: the keys must go to the
    # folder that passed the Git check, never to a literal "./~/pki".
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(tmp_path)
    assert pki.create_ca(Path("~/pki"), PASSPHRASE) == (home / "pki" / "ca.crt").resolve()
    pki.issue_server(Path("~/pki"), [LAN_IP], PASSPHRASE)
    assert (home / "pki" / "server.key").exists()
    assert not (tmp_path / "~").exists()


needs_symlinks = pytest.mark.skipif(os.name != "posix", reason="symlinks need extra privileges on Windows")


@needs_symlinks
def test_pki_refuses_a_repository_reached_through_a_symlink_or_dot_dot(tmp_path: Path) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "repo")
    for folder in (tmp_path / "link" / "pki", tmp_path / "outside" / ".." / "repo" / "pki"):
        with pytest.raises(pki.PkiError, match="Git repository"):
            pki.create_ca(folder, PASSPHRASE)
    assert not (tmp_path / "repo" / "pki").exists()


def test_pki_relative_folder_resolves_against_the_working_directory(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert pki.create_ca(Path("keys") / ".." / "pki", PASSPHRASE) == (tmp_path / "pki" / "ca.crt").resolve()
    assert (tmp_path / "pki" / "ca.key").exists() and not (tmp_path / "keys").exists()


def test_pki_refuses_a_file_or_an_unwritable_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "plain").write_text("not a folder")
    with pytest.raises(pki.PkiError, match="not a folder"):
        pki.create_ca(tmp_path / "plain", PASSPHRASE)
    if os.name != "posix" or os.geteuid() == 0:
        return                                              # root ignores folder permissions
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        with pytest.raises(pki.PkiError, match="Cannot use"):
            pki.create_ca(locked / "pki", PASSPHRASE)
        monkeypatch.setenv(pki.PASSPHRASE_ENV, PASSPHRASE.decode())
        assert pki.main(["create-ca", str(locked / "pki")]) == 2      # an error message, not a traceback
    finally:
        locked.chmod(0o700)


@needs_symlinks
def test_pki_never_writes_through_a_symlinked_key_file(ca_folder: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.key"
    (ca_folder / "server.key").symlink_to(target)           # dangling: exists() alone would miss it
    with pytest.raises(pki.PkiError, match="already exists"):
        pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE)
    assert not target.exists() and not (ca_folder / "server.crt").exists()
    pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE, replace=True)     # rotation replaces the link itself
    assert not target.exists() and not (ca_folder / "server.key").is_symlink()


def test_pki_checks_both_server_files_before_writing_either(ca_folder: Path) -> None:
    (ca_folder / "server.crt").write_text("an earlier certificate")
    with pytest.raises(pki.PkiError, match="already exists"):
        pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE)
    assert not (ca_folder / "server.key").exists()
    assert (ca_folder / "server.crt").read_text() == "an earlier certificate"


def test_pki_file_modes_and_no_temporary_files_left(ca_folder: Path) -> None:
    pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE)
    pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE, replace=True)
    assert sorted(p.name for p in ca_folder.iterdir()) == ["ca.crt", "ca.key", "server.crt", "server.key"]
    if os.name == "posix":
        for key in ("ca.key", "server.key"):
            assert stat.S_IMODE((ca_folder / key).stat().st_mode) == 0o600
        for cert in ("ca.crt", "server.crt"):
            assert stat.S_IMODE((ca_folder / cert).stat().st_mode) & 0o022 == 0     # nobody else may change it


def test_rotation_keeps_the_ca_that_agents_pinned(ca_folder: Path) -> None:
    pinned = ca_fingerprint(ca_folder / "ca.crt")
    first = pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE).read_bytes()
    second = pki.issue_server(ca_folder, [LAN_IP], PASSPHRASE, replace=True).read_bytes()
    assert first != second and ca_fingerprint(ca_folder / "ca.crt") == pinned
    assert pinned in pki.describe(ca_folder / "ca.crt")


# ---------- end to end on loopback: PKI, listener options, HSTS, rotation ----------


@contextmanager
def _serve(app: Any, cert: Path, key: Path) -> Iterator[int]:
    listener = check_listener("127.0.0.1", 8443, cert, key)
    options = {**uvicorn_options(listener), "port": 0, "log_level": "warning"}
    server = uvicorn.Server(uvicorn.Config(app, **options))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline and thread.is_alive(), "server did not start"
        time.sleep(0.01)
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


def test_pki_certificates_serve_https_with_hsts_and_survive_rotation(ca_folder: Path) -> None:
    app = create_app(Settings())
    context = client_context(ca_folder / "ca.crt")
    for replace in (False, True):                      # issue, then rotate
        pki.issue_server(ca_folder, ["127.0.0.1"], PASSPHRASE, replace=replace)
        with _serve(app, ca_folder / "server.crt", ca_folder / "server.key") as port:
            connection = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=5)
            connection.request("GET", "/api/v1/health")
            response = connection.getresponse()
            assert response.status == 200
            assert response.getheader("Strict-Transport-Security") == "max-age=31536000"
            assert response.getheader("Server") is None
            connection.close()
            reply = Transport(f"https://127.0.0.1:{port}", 5, context).post(
                "/devices/self/heartbeat", {}, "aetherdev_" + "R" * 43)
            assert reply.status in (401, 503)               # TLS worked; the credential is unknown


def test_plain_http_responses_carry_no_hsts() -> None:
    client = TestClient(create_app(Settings()), client=("127.0.0.1", 50000))
    assert "strict-transport-security" not in client.get("/api/v1/health").headers


def test_session_cookie_is_secure_over_https(clean_test_db: Database) -> None:
    env = make_env(clean_test_db)
    login = {"username": "fixture_owner", "password": PASSWORD}
    https = TestClient(env.app, base_url="https://127.0.0.1", client=("127.0.0.1", 50000))
    http_client = TestClient(env.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001))
    secure = https.post("/api/v1/auth/login", json=login)
    plain = http_client.post("/api/v1/auth/login", json=login)
    assert secure.status_code == plain.status_code == 200
    assert re.search(r";\s*secure", secure.headers["set-cookie"], re.IGNORECASE)
    assert not re.search(r";\s*secure", plain.headers["set-cookie"], re.IGNORECASE)
    assert "max-age=31536000" in secure.headers["strict-transport-security"]



def test_interrupted_connections_do_not_stop_the_https_server(ca_folder: Path) -> None:
    pki.issue_server(ca_folder, ["127.0.0.1"], PASSPHRASE)
    context = client_context(ca_folder / "ca.crt")
    with _serve(create_app(Settings()), ca_folder / "server.crt", ca_folder / "server.key") as port:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            raw.sendall(b"\x16\x03\x01\x00\xff\x01")            # a ClientHello cut off mid-way
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
            raw.sendall(b"GET / HTTP/1.1\r\n\r\n")             # plain HTTP to the TLS port
        for partial in (b"", b"GET /api/v1/health HTTP/1.1\r\nHost: 127.0.0.1\r\n"):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as raw, \
                    context.wrap_socket(raw, server_hostname="127.0.0.1") as tls:
                tls.sendall(partial)                           # then hang up before the request ends
        with pytest.raises(ssl.SSLError):                       # a client that trusts another CA
            with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
                ssl.create_default_context().wrap_socket(raw, server_hostname="127.0.0.1")
        for _ in range(3):                                      # still serving, after every failure
            connection = http.client.HTTPSConnection("127.0.0.1", port, context=context, timeout=5)
            connection.request("GET", "/api/v1/health")
            assert connection.getresponse().status == 200
            connection.close()
    # _serve asserts that the server thread then stops within its timeout.
