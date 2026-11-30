"""GET /api/v1/telemetry/stream (Server-Sent Events) and the shared sampler.

Collectors here are TEST DOUBLES returning SYNTHETIC snapshots (TEST FIXTURE
values) unless a test says it reads this machine. Broadcaster tests drive the
event generator directly under asyncio; HTTP tests run a real uvicorn server
on a loopback port, because the stream is infinite and needs a real socket
to test disconnects.
"""

from __future__ import annotations

import asyncio
import json
import signal
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

import httpx2
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aether_api.config import ConfigurationError, Settings
from aether_api.main import _end_streams_on_exit_signal, create_app
from aether_api.system_info import SystemInfoProvider
from aether_api.telemetry import TelemetryService
from aether_api.telemetry_stream import (
    QUEUE_SIZE,
    TelemetryBroadcaster,
    TelemetryStreamClosedError,
    TelemetryStreamLimitError,
)
from aether_telemetry import DEFAULT_CPU_SAMPLE_S, Metric, collect

from .conftest import CountingFetch
from .test_telemetry_reliability import ScriptedCollector

STREAM = "/api/v1/telemetry/stream"
STATUS = "/api/v1/telemetry/stream/status"


# ---------- helpers ----------


def parse_sse(text: str) -> list[dict[str, Any]]:
    """Splits SSE text into events: {"event", "id", "data" (parsed JSON)} or
    {"comment"} / {"retry"} for the other line types."""
    events: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        event: dict[str, Any] = {}
        for line in block.split("\n"):
            if line.startswith(":"):
                event["comment"] = line[1:].strip()
            else:
                field, _, value = line.partition(": ")
                event[field] = json.loads(value) if field == "data" else value
        events.append(event)
    return events


async def take(stream: AsyncIterator[str], count: int, timeout_s: float = 5.0) -> list[dict[str, Any]]:
    """The next ``count`` events (comments and retry lines included) of a stream."""
    async def collect_events() -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        while len(events) < count:
            events += parse_sse(await anext(stream))
        return events
    return await asyncio.wait_for(collect_events(), timeout_s)


def broadcaster(collector: Any, **overrides: Any) -> TelemetryBroadcaster:
    options: dict[str, Any] = dict(interval_s=0.05, max_subscribers=4, heartbeat_s=30.0)
    options.update(overrides)
    return TelemetryBroadcaster(TelemetryService(collector), **options)


# ---------- events ----------


def test_events_carry_ids_units_utc_timestamps_and_freshness() -> None:
    async def scenario() -> list[dict[str, Any]]:
        b = broadcaster(ScriptedCollector())
        stream = b.events()
        try:
            return await take(stream, 4)
        finally:
            await stream.aclose()
            await b.close()

    retry, *readings = asyncio.run(scenario())
    assert retry == {"retry": "5000"}
    assert [e["event"] for e in readings] == ["telemetry"] * 3
    assert [int(e["id"]) for e in readings] == [1, 2, 3]
    data = readings[0]["data"]
    assert data["cpu"]["utilization"] == {"value": 12.5, "unit": "percent", "available": True, "error": None}
    assert data["memory"]["total"]["unit"] == "bytes" and data["uptime"]["unit"] == "seconds"
    assert data["collected_at_utc"].endswith("Z")
    assert data["freshness"]["stale"] is False and data["freshness"]["age_s"] < 1.0
    stamps = [e["data"]["collected_at_utc"] for e in readings]
    assert stamps == sorted(stamps) and len(set(stamps)) == 3  # successive, distinct readings


def test_unavailable_sensor_is_streamed_as_unavailable() -> None:
    reason = "not reported by the operating system"
    collector = ScriptedCollector(memory_available=Metric(None, "bytes", reason))

    async def scenario() -> list[dict[str, Any]]:
        b = broadcaster(collector)
        stream = b.events()
        try:
            return await take(stream, 2)
        finally:
            await stream.aclose()
            await b.close()

    reading = asyncio.run(scenario())[1]["data"]
    assert reading["memory"]["available"] == {"value": None, "unit": "bytes", "available": False,
                                              "error": reason}
    assert reading["memory"]["total"]["available"] is True


def test_heartbeat_when_no_reading_is_due() -> None:
    async def scenario() -> list[dict[str, Any]]:
        b = broadcaster(ScriptedCollector(), interval_s=10.0, heartbeat_s=0.1)
        stream = b.events()
        try:
            return await take(stream, 4)
        finally:
            await stream.aclose()
            await b.close()

    events = asyncio.run(scenario())
    assert events[1]["event"] == "telemetry"
    assert events[2:] == [{"comment": "heartbeat"}, {"comment": "heartbeat"}]


def test_stream_ends_after_its_maximum_duration() -> None:
    async def scenario() -> list[dict[str, Any]]:
        b = broadcaster(ScriptedCollector(), interval_s=10.0, max_duration_s=0.2)
        events = [e for chunk in [c async for c in b.events()] for e in parse_sse(chunk)]
        assert b.subscriber_count == 0 and not b.sampling
        await b.close()
        return events

    events = asyncio.run(asyncio.wait_for(scenario(), 5))
    assert events[-1] == {"event": "end", "data": {"reason": "max_duration"}}


# ---------- one shared sampler ----------


def test_subscribers_share_one_sampler() -> None:
    collector = ScriptedCollector()

    async def scenario() -> list[list[dict[str, Any]]]:
        b = broadcaster(collector, interval_s=0.1)
        streams = [b.events() for _ in range(3)]
        try:
            return list(await asyncio.gather(*(take(s, 4) for s in streams)))
        finally:
            for s in streams:
                await s.aclose()
            await b.close()

    results = asyncio.run(scenario())
    # Three clients, about three readings: one sample per tick, not one per client.
    assert collector.calls <= 5 and collector.max_running == 1
    ids = [[e["id"] for e in events[1:]] for events in results]
    assert ids[0] == ids[1] == ids[2]  # everyone saw the same readings


def test_sampler_runs_only_while_someone_listens() -> None:
    collector = ScriptedCollector()

    async def scenario() -> None:
        b = broadcaster(collector)
        await asyncio.sleep(0.2)
        assert collector.calls == 0 and not b.sampling  # nobody subscribed yet
        stream = b.events()
        await take(stream, 2)
        assert b.sampling and b.subscriber_count == 1
        await stream.aclose()  # what a disconnect does to the generator
        assert b.subscriber_count == 0 and not b.sampling
        calls = collector.calls
        await asyncio.sleep(0.3)
        assert collector.calls == calls  # no sampling after the last client left
        await b.close()

    asyncio.run(scenario())


def test_cancelled_stream_releases_its_slot() -> None:
    async def scenario() -> None:
        b = broadcaster(ScriptedCollector(), max_subscribers=1)
        stream = b.events()

        async def consume() -> None:
            async for _ in stream:
                pass

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.2)
        assert b.subscriber_count == 1
        task.cancel()  # Starlette cancels the response task when the client disconnects
        await asyncio.gather(task, return_exceptions=True)
        await stream.aclose()
        assert b.subscriber_count == 0 and not b.sampling
        b.check_available()  # the slot is free again
        await b.close()

    asyncio.run(scenario())


# ---------- limits and failures ----------


def test_subscriber_limit() -> None:
    async def scenario() -> None:
        b = broadcaster(ScriptedCollector(), max_subscribers=2)
        streams = [b.events() for _ in range(2)]
        for s in streams:
            await take(s, 1)
            await anext(s)  # subscribed once the first reading arrives
        with pytest.raises(TelemetryStreamLimitError):
            b.check_available()
        # A stream that got past the check but lost the race ends at once.
        late = [e for chunk in [c async for c in b.events()] for e in parse_sse(chunk)]
        assert late[-1] == {"event": "end", "data": {"reason": "subscriber_limit"}}
        for s in streams:
            await s.aclose()
        await b.close()

    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_slow_subscriber_has_a_bounded_queue_and_does_not_hold_back_others() -> None:
    async def scenario() -> None:
        b = broadcaster(ScriptedCollector(), interval_s=0.02)
        slow, fast = b.events(), b.events()
        await take(slow, 2)
        await take(fast, 2)
        await take(fast, 20)  # the fast client keeps receiving while the slow one reads nothing
        slow_subscriber = next(iter(s for s in b._subscribers if s.dropped))
        assert slow_subscriber.queue.qsize() <= QUEUE_SIZE and slow_subscriber.dropped > 0
        latest = await take(slow, 1)  # it resumes with recent readings, not a backlog
        assert int(latest[0]["id"]) > 10
        await slow.aclose()
        await fast.aclose()
        await b.close()

    asyncio.run(asyncio.wait_for(scenario(), 10))


def test_collector_failure_becomes_an_error_event_and_the_stream_recovers() -> None:
    collector = ScriptedCollector(errors=[OSError("down")] * 2)  # both attempts of one sample

    async def scenario() -> list[dict[str, Any]]:
        b = broadcaster(collector)
        stream = b.events()
        try:
            return await take(stream, 3)
        finally:
            await stream.aclose()
            await b.close()

    _, failure, reading = asyncio.run(scenario())
    assert failure["event"] == "telemetry_error"
    assert failure["data"]["code"] == "telemetry_unavailable" and failure["data"]["at_utc"].endswith("Z")
    assert "down" not in json.dumps(failure)  # internal details stay in the log
    assert reading["event"] == "telemetry" and int(reading["id"]) > int(failure["id"])


def test_hung_sample_times_out_without_piling_up_threads() -> None:
    release = threading.Event()

    class HangingCollector(ScriptedCollector):
        def __call__(self) -> Any:
            if self.calls == 0:
                release.wait(10)  # the first reading hangs until released
            return super().__call__()

    collector = HangingCollector()

    async def scenario() -> list[dict[str, Any]]:
        b = broadcaster(collector, sample_timeout_s=0.1)
        stream = b.events()
        try:
            events = await take(stream, 4)  # retry + three timeouts while the sample hangs
            assert threading.active_count() < 50
            release.set()
            events += await take(stream, 1)
            return events
        finally:
            release.set()
            await stream.aclose()
            await b.close()

    _, *timeouts, recovered = asyncio.run(scenario())
    assert [e["data"]["code"] for e in timeouts] == ["telemetry_timeout"] * 3
    assert recovered["event"] == "telemetry"
    assert collector.max_running == 1  # never a second sample while one hung


def test_close_ends_streams_and_refuses_new_ones() -> None:
    async def scenario() -> list[dict[str, Any]]:
        b = broadcaster(ScriptedCollector(), interval_s=10.0)
        stream = b.events()
        events = await take(stream, 2)
        await b.close()
        events += await take(stream, 1)
        with pytest.raises(TelemetryStreamClosedError):
            b.check_available()
        assert not b.sampling and b.subscriber_count == 0
        return events

    events = asyncio.run(scenario())
    assert events[-1] == {"event": "end", "data": {"reason": "shutdown"}}


def test_exit_signal_ends_streams_then_runs_the_servers_handler() -> None:
    # uvicorn waits for open connections before its lifespan shutdown; the
    # signal hook ends streams first so a Ctrl+C does not hang on clients.
    server_handler_calls: list[int] = []

    def server_handler(signum: int, frame: Any) -> None:
        server_handler_calls.append(signum)

    original = signal.signal(signal.SIGTERM, server_handler)

    async def scenario() -> list[dict[str, Any]]:
        b = broadcaster(ScriptedCollector(), interval_s=10.0)
        restore = _end_streams_on_exit_signal(b)
        try:
            stream = b.events()
            events = await take(stream, 2)
            signal.raise_signal(signal.SIGTERM)
            events += await take(stream, 1)
            with pytest.raises(TelemetryStreamClosedError):
                b.check_available()
            return events
        finally:
            restore()
            await b.close()

    try:
        events = asyncio.run(scenario())
        assert events[-1] == {"event": "end", "data": {"reason": "shutdown"}}
        assert server_handler_calls == [signal.SIGTERM]  # the previous handler still ran
        assert signal.getsignal(signal.SIGTERM) is server_handler  # restored after shutdown
    finally:
        signal.signal(signal.SIGTERM, original)


# ---------- configuration ----------


@pytest.mark.parametrize("raw", ["0", "17", "-1", "four", "2.5"])
def test_invalid_stream_client_limit_is_rejected(raw: str) -> None:
    with pytest.raises(ConfigurationError, match="(?i)telemetry.stream"):
        Settings.from_environment({"AETHER_TELEMETRY_STREAM_MAX_CLIENTS": raw})


def test_stream_settings_reach_the_broadcaster(fetch: CountingFetch) -> None:
    app = create_app(Settings(telemetry_interval_s=3.0, telemetry_stream_max_clients=7),
                     SystemInfoProvider(fetch))
    status = app.state.telemetry_broadcaster.status()
    assert (status.interval_s, status.max_subscribers) == (3.0, 7)
    assert Settings().telemetry_stream_max_clients == 4


# ---------- over HTTP ----------


class NoWritesStore:
    """TEST DOUBLE for TelemetryStore: fails the test on any use."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the stream used the telemetry store ({name})")


@contextmanager
def serve(app: FastAPI) -> Iterator[str]:
    """Runs ``app`` with uvicorn on a free loopback port; yields its base URL."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        assert not thread.is_alive(), "server did not stop"


def read_events(client: httpx2.Client, url: str, count: int) -> tuple[httpx2.Response, list[dict[str, Any]]]:
    """Opens a stream, reads ``count`` telemetry events, then disconnects."""
    events: list[dict[str, Any]] = []
    with client.stream("GET", url) as response:
        buffer = ""
        for chunk in response.iter_text():
            buffer += chunk
            *complete, buffer = buffer.split("\n\n")
            events += [e for e in parse_sse("\n\n".join(complete)) if e.get("event") == "telemetry"]
            if len(events) >= count:
                break
    return response, events[:count]


def wait_for_status(client: httpx2.Client, base: str, **expected: Any) -> dict[str, Any]:
    deadline = time.monotonic() + 5
    while True:
        status: dict[str, Any] = client.get(base + STATUS).json()
        if all(status[k] == v for k, v in expected.items()) or time.monotonic() > deadline:
            return status
        time.sleep(0.05)


def stream_app(fetch: CountingFetch, collector: Any, **settings: Any) -> FastAPI:
    service = TelemetryService(collector)
    options: dict[str, Any] = dict(interval_s=0.1, max_subscribers=settings.pop("max_clients", 4))
    return create_app(Settings(**settings), SystemInfoProvider(fetch), telemetry_service=service,
                      telemetry_store=NoWritesStore(),  # type: ignore[arg-type]
                      telemetry_broadcaster=TelemetryBroadcaster(service, **options))


def test_concurrent_http_subscribers_and_disconnect_cleanup(fetch: CountingFetch) -> None:
    collector = ScriptedCollector()
    app = stream_app(fetch, collector)
    results: dict[int, list[dict[str, Any]]] = {}

    def subscriber(index: int) -> None:
        with httpx2.Client(timeout=10) as client:
            response, results[index] = read_events(client, base + STREAM, 5)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["cache-control"] == "no-cache"

    with serve(app) as base:
        threads = [threading.Thread(target=subscriber, args=(i,)) for i in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        with httpx2.Client(timeout=10) as client:
            # Every client disconnected: slots are released and sampling stops.
            status = wait_for_status(client, base, subscribers=0, sampling=False)
    assert (status["subscribers"], status["sampling"]) == (0, False)
    assert sorted(results) == [0, 1, 2] and all(len(r) == 5 for r in results.values())
    assert collector.max_running == 1
    assert collector.calls < 3 * 5  # shared: fewer samples than events delivered


def test_stream_limit_over_http(fetch: CountingFetch) -> None:
    app = stream_app(fetch, ScriptedCollector(), max_clients=1)
    with serve(app) as base, httpx2.Client(timeout=10) as client:
        with client.stream("GET", base + STREAM) as first:
            chunks = first.iter_raw()  # keep a reference: a discarded iterator closes the stream
            next(chunks)
            assert wait_for_status(client, base, subscribers=1)["subscribers"] == 1
            with client.stream("GET", base + STREAM) as refused:
                refused.read()
        assert refused.status_code == 429 and refused.headers["Retry-After"] == "5"
        assert refused.json()["error"]["code"] == "telemetry_stream_limit"
        wait_for_status(client, base, subscribers=0)
        _, events = read_events(client, base + STREAM, 1)  # the slot was released
    assert len(events) == 1


def test_stream_is_localhost_only(fetch: CountingFetch) -> None:
    app = create_app(Settings(), SystemInfoProvider(fetch),
                     telemetry_service=TelemetryService(ScriptedCollector()))
    with TestClient(app, raise_server_exceptions=False, client=("192.168.1.20", 50000)) as remote:
        for path in (STREAM, STATUS):
            response = remote.get(path)
            assert response.status_code == 403 and response.json()["error"]["code"] == "local_only"
    with TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 50000)) as local:
        response = local.get(STREAM, headers={"Origin": "https://evil.example"})
        assert response.status_code == 403 and response.json()["error"]["code"] == "origin_not_allowed"
    assert app.state.telemetry_broadcaster.subscriber_count == 0


def test_real_readings_over_http() -> None:
    """Reads THIS MACHINE through the real collector: three successive streamed readings."""
    fetch = CountingFetch()
    service = TelemetryService(lambda: collect(DEFAULT_CPU_SAMPLE_S))
    app = create_app(Settings(), SystemInfoProvider(fetch), telemetry_service=service,
                     telemetry_store=NoWritesStore(),  # type: ignore[arg-type]
                     telemetry_broadcaster=TelemetryBroadcaster(service, interval_s=1.0, max_subscribers=2))
    with serve(app) as base, httpx2.Client(timeout=15) as client:
        _, events = read_events(client, base + STREAM, 3)
    assert [int(e["id"]) for e in events] == [1, 2, 3]
    stamps = [datetime.fromisoformat(e["data"]["collected_at_utc"].replace("Z", "+00:00")) for e in events]
    gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
    assert all(0.8 <= gap <= 1.5 for gap in gaps), gaps  # one reading per 1 s interval
    for event in events:
        data = event["data"]
        assert data["cpu"]["sample_window_s"] == DEFAULT_CPU_SAMPLE_S
        if data["memory"]["total"]["available"]:
            assert data["memory"]["total"]["value"] > 0
        assert data["cpu"]["utilization"]["unit"] == "percent"

