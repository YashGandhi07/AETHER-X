"""Section 7D: command-line writes need the local operator token; reads and
the emergency stop do not; the token file is created safely and an unsafe
one stops the server from starting."""

from __future__ import annotations

import logging
import os
import stat
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aether_api import local_token
from aether_api.benchmarks import BenchmarkService
from aether_api.config import Settings
from aether_api.local_token import LocalTokenError, load_or_create
from aether_api.main import create_app
from aether_api.routes.access import TOKEN_EXEMPT
from aether_api.system_info import SystemInfoProvider

from .conftest import CountingFetch, FakeBenchmarkRun, RecordingStore
from .local_token_support import TOKEN

RUN = "/api/v1/benchmarks/run"
VALID = {"workload": "vector_add_parallel", "size": 1024, "threads": 1, "warmup_runs": 0, "measured_runs": 1}
posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")


def _app(tmp_path: Path, fetch: CountingFetch, fake_run: FakeBenchmarkRun) -> tuple[TestClient, Path]:
    token_file = tmp_path / "state" / "local-api-token"
    app = create_app(Settings(local_token_file=str(token_file)), SystemInfoProvider(fetch),
                     BenchmarkService(fake_run, RecordingStore()))  # type: ignore[arg-type]
    return TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 50000)), token_file


# ---------- the access rule ----------


def test_startup_creates_the_token_and_cli_writes_need_it(tmp_path: Path, fetch: CountingFetch,
                                                         fake_run: FakeBenchmarkRun) -> None:
    client, token_file = _app(tmp_path, fetch, fake_run)
    with client:                                             # runs the lifespan, as the server does
        token = token_file.read_text().strip()
        for headers in ({}, {local_token.HEADER: "wrong"}, {local_token.HEADER: token[:-1]},
                        {local_token.HEADER: ""}, {"Authorization": f"Bearer {token}"}):
            refused = client.post(RUN, json=VALID, headers=headers)
            assert refused.status_code == 403 and refused.json()["error"]["code"] == "local_token_required"
        assert fake_run.specs == []
        assert client.post(RUN, json=VALID, headers={local_token.HEADER: token}).status_code == 200
        assert client.get("/api/v1/benchmarks").status_code == 200          # reads stay open locally
    assert token not in client.get("/openapi.json").text


def test_the_emergency_stop_needs_no_token_but_resume_and_recording_do(tmp_path: Path, fetch: CountingFetch,
                                                                      fake_run: FakeBenchmarkRun) -> None:
    client, token_file = _app(tmp_path, fetch, fake_run)
    with client:
        assert client.post("/api/v1/telemetry/stop").status_code == 200
        for path in ("/api/v1/telemetry/resume", "/api/v1/telemetry/samples"):
            assert client.post(path, json={"count": 1}).json()["error"]["code"] == "local_token_required"
        resumed = client.post("/api/v1/telemetry/resume",
                              headers={local_token.HEADER: token_file.read_text().strip()})
        assert resumed.status_code == 200 and resumed.json()["stopped"] is False


def test_the_exemption_list_is_only_the_emergency_stop_and_it_exists() -> None:
    routes = {(method.upper(), path) for path, ops in create_app(Settings()).openapi()["paths"].items()
              for method in ops}
    assert TOKEN_EXEMPT == {("POST", "/api/v1/telemetry/stop")} and TOKEN_EXEMPT <= routes


def test_without_a_token_file_every_cli_write_is_refused(fetch: CountingFetch, fake_run: FakeBenchmarkRun) -> None:
    app = create_app(Settings(), SystemInfoProvider(fetch), BenchmarkService(fake_run, RecordingStore()))  # type: ignore[arg-type]
    with TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 50000)) as client:
        for token in ("", TOKEN):          # nothing matches when no token is configured
            assert client.post(RUN, json=VALID, headers={local_token.HEADER: token}).status_code == 403
    assert fake_run.specs == []


def test_a_remote_client_with_the_right_token_is_still_refused(tmp_path: Path, fetch: CountingFetch,
                                                               fake_run: FakeBenchmarkRun) -> None:
    client, token_file = _app(tmp_path, fetch, fake_run)
    with client:
        token = token_file.read_text().strip()
    remote = TestClient(client.app, raise_server_exceptions=False, client=("192.0.2.19", 50000))
    refused = remote.post(RUN, json=VALID, headers={local_token.HEADER: token})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "local_only"


# ---------- the token file ----------


@posix_only
def test_token_file_is_owner_only_reused_and_unique(tmp_path: Path) -> None:
    first = load_or_create(tmp_path / "a" / "token")
    assert stat.S_IMODE((tmp_path / "a" / "token").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "a").stat().st_mode) == 0o700
    assert load_or_create(tmp_path / "a" / "token") == first          # a restart keeps the token
    assert load_or_create(tmp_path / "b" / "token") != first and len(first) >= 32
    assert [p.name for p in (tmp_path / "a").iterdir()] == ["token"]  # no temporary files left


def test_concurrent_starts_agree_on_one_token(tmp_path: Path) -> None:
    path, results, barrier = tmp_path / "token", [], threading.Barrier(8)

    def start() -> None:
        barrier.wait()
        results.append(load_or_create(path))

    threads = [threading.Thread(target=start) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 8 and len(set(results)) == 1


@posix_only
@pytest.mark.parametrize("problem, message", [
    ("file_mode", "readable by other users"), ("folder_mode", "writable by other users"),
    ("symlink", "not a link"), ("short", "valid token"), ("directory", "regular file")])
def test_unsafe_token_files_stop_the_server_starting(tmp_path: Path, problem: str, message: str) -> None:
    folder = tmp_path / "state"
    folder.mkdir(mode=0o700)
    path = folder / "token"
    if problem == "symlink":
        (tmp_path / "elsewhere").write_text("x" * 43)
        path.symlink_to(tmp_path / "elsewhere")
    elif problem == "directory":
        path.mkdir()
    else:
        path.write_text("short" if problem == "short" else "y" * 43)
        path.chmod(0o644 if problem == "file_mode" else 0o600)
        if problem == "folder_mode":
            folder.chmod(0o777)
    with pytest.raises(LocalTokenError, match=message):
        load_or_create(path)
    app = create_app(Settings(local_token_file=str(path)))
    with pytest.raises(LocalTokenError):
        with TestClient(app):                                # the lifespan fails: the server never serves
            pass


@posix_only
def test_an_unreadable_token_file_is_reported_not_crashed(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads any file")
    path = tmp_path / "token"
    path.write_text("z" * 43)
    path.chmod(0o000)
    try:
        with pytest.raises(LocalTokenError, match="Cannot use"):
            load_or_create(path)
    finally:
        path.chmod(0o600)


def test_matching_is_exact() -> None:
    assert local_token.matches(TOKEN, TOKEN)
    for expected, presented in ((TOKEN, TOKEN + "x"), (TOKEN, TOKEN.upper()), (None, TOKEN), (TOKEN, None),
                                ("", ""), (TOKEN, " " + TOKEN)):
        assert not local_token.matches(expected, presented)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "127.255.255.254", "::1", "::ffff:127.0.0.1"])
@pytest.mark.parametrize("headers", [
    {},                                                         # plain command-line client
    {"X-Forwarded-For": "127.0.0.1"}, {"Forwarded": "for=127.0.0.1"}, {"X-Real-IP": "127.0.0.1"},
    {"Sec-Fetch-Site": "none"}, {"Origin": "http://127.0.0.1:3000"},   # claiming to be a browser
    {"Origin": "null"}, {"Host": "localhost"}])
def test_no_loopback_spelling_or_header_replaces_the_token(tmp_path: Path, fetch: CountingFetch,
                                                           fake_run: FakeBenchmarkRun, host: str,
                                                           headers: dict[str, str]) -> None:
    client, _ = _app(tmp_path, fetch, fake_run)
    with TestClient(client.app, raise_server_exceptions=False, client=(host, 50000)) as local:
        for path in (RUN, "/api/v1/telemetry/resume", "/api/v1/telemetry/samples",
                     "/api/v1/telemetry/resume/", "/api/v1//telemetry/resume", "/api/v1/benchmarks/run/"):
            assert local.post(path, json=VALID, headers=headers).status_code in (400, 403, 404, 405)
    assert fake_run.specs == []


def test_the_token_never_appears_in_logs_or_responses(tmp_path: Path, fetch: CountingFetch,
                                                     fake_run: FakeBenchmarkRun,
                                                     caplog: pytest.LogCaptureFixture) -> None:
    client, token_file = _app(tmp_path, fetch, fake_run)
    logging.getLogger("aether").propagate = True
    try:
        with caplog.at_level(logging.DEBUG, logger="aether"), client:
            token = token_file.read_text().strip()
            responses = [client.post(RUN, json=VALID, headers={local_token.HEADER: token}),
                         client.post(RUN, json=VALID, headers={local_token.HEADER: token + "x"}),
                         client.post(RUN, json={"bad": 1}, headers={local_token.HEADER: token})]
    finally:
        logging.getLogger("aether").propagate = False
    assert [r.status_code for r in responses] == [200, 403, 422]
    assert all(token not in r.text and token not in str(r.headers) for r in responses)
    assert token not in caplog.text and str(token_file) in caplog.text      # the path is logged, never the value
