"""Emergency stop and resource-safety regressions for telemetry.

Collectors here are TEST DOUBLES returning SYNTHETIC snapshots (TEST FIXTURE
values); nothing in this file reads real hardware or touches PostgreSQL.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

import aether_api.telemetry as telemetry_module
from aether_api.config import Settings
from aether_api.main import create_app
from aether_api.system_info import SystemInfoProvider
from aether_api.telemetry import TelemetryService, TelemetryStoppedError
from aether_api.telemetry_stream import TelemetryBroadcaster, TelemetryStreamClosedError

from .conftest import CountingFetch
from .local_token_support import operator_client
from .test_telemetry_reliability import ScriptedCollector, _in_thread
from .test_telemetry_stream import (
    STATUS,
    STREAM,
    NoWritesStore,
    broadcaster,
    parse_sse,
    serve,
    stream_app,
    take,
    wait_for_status,
)

STOP = "/api/v1/telemetry/stop"
RESUME = "/api/v1/telemetry/resume"


class CountingStore:
    """TEST DOUBLE for TelemetryStore: counts save() calls, keeps nothing."""

    def __init__(self) -> None:
        self.saves = 0

    def save(self, snapshots: list[Any]) -> list[Any]:
        self.saves += 1
        return []


# ---------- emergency stop: service ----------


def test_stop_interrupts_a_recording_and_returns_nothing() -> None:
    collector = ScriptedCollector()
    service = TelemetryService(collector)
    thread, outcome = _in_thread(lambda: service.record(3, 10.0))  # would take 20 s
    time.sleep(0.2)
    started = time.perf_counter()
    assert service.stop() is True  # a recording was running
    thread.join(timeout=5)
    assert not thread.is_alive() and time.perf_counter() - started < 1.0
    assert isinstance(outcome.get("error"), TelemetryStoppedError) and "result" not in outcome
    assert collector.calls == 1


def test_stop_during_the_last_sample_discards_the_batch() -> None:
    collector = ScriptedCollector(duration_s=0.3)
    service = TelemetryService(collector)
    thread, outcome = _in_thread(lambda: service.record(1, 0.0))
    time.sleep(0.1)  # inside the only sample
    service.stop()
    thread.join(timeout=5)
    assert isinstance(outcome.get("error"), TelemetryStoppedError)


def test_stop_then_quick_resume_still_fails_the_running_recording() -> None:
    service = TelemetryService(ScriptedCollector())
    thread, outcome = _in_thread(lambda: service.record(3, 0.5))
    time.sleep(0.1)
    service.stop()
    service.resume()
    thread.join(timeout=5)
    assert isinstance(outcome.get("error"), TelemetryStoppedError)
    assert len(service.record(2, 0.0)) == 2  # new recordings work again


def test_stopped_service_takes_no_samples_until_resumed() -> None:
    collector = ScriptedCollector()
    service = TelemetryService(collector)
    assert service.stop() is False  # nothing was recording
    for call in (service.sample, service.current, lambda: service.record(1, 0.0)):
        with pytest.raises(TelemetryStoppedError):
            call()
    assert collector.calls == 0 and service.stopped
    service.resume()
    assert not service.stopped and service.sample().cpu_utilization.value == 12.5


def test_stop_interrupts_a_retry_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telemetry_module, "RETRY_PAUSE_S", 10.0)
    collector = ScriptedCollector(errors=[OSError("down")])
    service = TelemetryService(collector)
    thread, outcome = _in_thread(service.sample)
    time.sleep(0.2)  # in the retry pause
    service.stop()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), TelemetryStoppedError) and collector.calls == 1


# ---------- emergency stop: HTTP ----------


def test_stop_over_http_interrupts_recording_and_refuses_sampling(fetch: CountingFetch) -> None:
    collector = ScriptedCollector()
    store = CountingStore()
    app = create_app(Settings(), SystemInfoProvider(fetch), telemetry_service=TelemetryService(collector),
                     telemetry_store=store)  # type: ignore[arg-type]
    with operator_client(app, raise_server_exceptions=False) as client:
        thread, outcome = _in_thread(
            lambda: client.post("/api/v1/telemetry/samples", json={"count": 3, "interval_s": 5}))
        time.sleep(0.3)
        stopped = client.post(STOP)
        thread.join(timeout=5)
        recording = outcome["result"]
        refused = [client.get("/api/v1/telemetry/current"),
                   client.post("/api/v1/telemetry/samples", json={"count": 1}),
                   client.get(STREAM)]
        status = client.get(STATUS).json()
        calls = collector.calls
        assert client.post(STOP).json()["recording_interrupted"] is False  # idempotent
        resumed = client.post(RESUME)
        after = client.get("/api/v1/telemetry/current")

    assert stopped.status_code == 200
    assert stopped.json() == {"stopped": True, "streams_ended": 0, "recording_interrupted": True}
    assert recording.status_code == 503 and recording.json()["error"]["code"] == "telemetry_stopped"
    assert store.saves == 0  # the interrupted recording saved nothing
    assert [r.status_code for r in refused] == [503, 503, 503]
    assert {r.json()["error"]["code"] for r in refused} == {"telemetry_stopped"}
    assert status["stopped"] is True and calls == 1  # only the one sample taken before the stop
    assert resumed.json()["stopped"] is False and after.status_code == 200


def test_stop_ends_open_streams(fetch: CountingFetch) -> None:
    app = stream_app(fetch, ScriptedCollector())
    ends: list[dict[str, Any]] = []

    def listen() -> None:
        with httpx2.Client(timeout=10) as client, client.stream("GET", base + STREAM) as response:
            text = "".join(response.iter_text())  # returns when the server ends the stream
        ends.append(parse_sse(text)[-1])

    with serve(app) as base, httpx2.Client(timeout=10) as client:
        listeners = [threading.Thread(target=listen) for _ in range(2)]
        for listener in listeners:
            listener.start()
        wait_for_status(client, base, subscribers=2)
        stopped = client.post(base + STOP).json()
        for listener in listeners:
            listener.join(timeout=5)
        status = wait_for_status(client, base, sampling=False)
    assert stopped["streams_ended"] == 2
    assert ends == [{"event": "end", "data": {"reason": "emergency_stop"}}] * 2
    assert (status["subscribers"], status["sampling"], status["stopped"]) == (0, False, True)


def test_stop_and_resume_are_localhost_only(fetch: CountingFetch) -> None:
    service = TelemetryService(ScriptedCollector())
    app = create_app(Settings(), SystemInfoProvider(fetch), telemetry_service=service)
    with TestClient(app, raise_server_exceptions=False, client=("10.0.0.7", 50000)) as remote:
        assert remote.post(STOP).json()["error"]["code"] == "local_only"
    with TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 50000)) as local:
        # A web page on another site cannot stop (or resume) monitoring through the browser.
        assert local.post(STOP, headers={"Origin": "https://evil.example"}).status_code == 403
        local.post(STOP)
        assert local.post(RESUME, headers={"Origin": "https://evil.example"}).status_code == 403
    assert service.stopped


@pytest.mark.parametrize("path", [STOP, RESUME, "/api/v1/telemetry/samples"])
@pytest.mark.parametrize("headers", [{"Origin": "http://localhost:3000"},
                                     {"Origin": "http://127.0.0.1:3000"},
                                     {"Sec-Fetch-Site": "same-origin"}])
def test_browsers_cannot_change_monitoring_even_from_the_dashboard(
        fetch: CountingFetch, path: str, headers: dict[str, str]) -> None:
    # A body-less POST is a CORS "simple request": a browser sends it without a
    # preflight, so the origin list alone would let any page on that origin stop
    # or resume monitoring. State changes are refused from browsers entirely.
    collector = ScriptedCollector()
    service = TelemetryService(collector)
    store = CountingStore()
    app = create_app(Settings(), SystemInfoProvider(fetch), telemetry_service=service,
                     telemetry_store=store)  # type: ignore[arg-type]
    with TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 50000)) as local:
        if path == RESUME:
            local.post(STOP)
        response = local.post(path, json={"count": 1} if path.endswith("samples") else None,
                              headers=headers)
        status = local.get(STATUS).json()
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "browser_write_not_allowed"
    assert status["stopped"] is (path == RESUME)  # unchanged
    assert collector.calls == 0 and store.saves == 0


# ---------- resource safety ----------


def test_a_failing_subscriber_does_not_stop_the_others() -> None:
    async def scenario() -> None:
        b = broadcaster(ScriptedCollector())
        broken, healthy = b.events(), b.events()
        await take(broken, 2)
        await take(healthy, 2)
        with pytest.raises(ConnectionResetError):  # what a dead socket raises into the stream
            await broken.athrow(ConnectionResetError("client vanished"))
        events = await take(healthy, 3)
        assert [e["event"] for e in events] == ["telemetry"] * 3
        assert b.subscriber_count == 1 and b.sampling
        await healthy.aclose()
        await b.close()

    asyncio.run(scenario())


def test_repeated_connects_never_grow_threads_or_tasks() -> None:
    async def scenario() -> None:
        b = broadcaster(ScriptedCollector())
        baseline_tasks = len(asyncio.all_tasks())
        for _ in range(25):
            stream = b.events()
            await take(stream, 2)
            await stream.aclose()
        assert len(b._executor._threads) == 1  # the one sampler worker, reused
        await asyncio.sleep(0.05)  # let the last cancelled sampler task finish
        assert len(asyncio.all_tasks()) == baseline_tasks and not b.sampling
        await b.close()

    asyncio.run(scenario())


def test_shutdown_releases_the_sampler_thread(fetch: CountingFetch) -> None:
    service = TelemetryService(ScriptedCollector())
    stream = TelemetryBroadcaster(service, interval_s=0.05, max_subscribers=2)
    app = create_app(Settings(), SystemInfoProvider(fetch), telemetry_service=service,
                     telemetry_store=NoWritesStore(),  # type: ignore[arg-type]
                     telemetry_broadcaster=stream)
    with serve(app) as base, httpx2.Client(timeout=10) as client:
        with client.stream("GET", base + STREAM) as response:
            chunks = response.iter_raw()
            next(chunks)
            next(chunks)
        wait_for_status(client, base, subscribers=0)
    # The server stopped: lifespan shutdown closed the broadcaster and the service.
    workers = list(stream._executor._threads)
    assert len(workers) == 1
    workers[0].join(timeout=5)
    assert not workers[0].is_alive()
    assert stream.status().subscribers == 0 and not stream.sampling
    with pytest.raises(TelemetryStreamClosedError):
        stream.check_available()
