# NORTHFLINT backend

Python packages on top of the C++ engine in `cpp/`:

| Package | Purpose | Dependencies |
|---|---|---|
| `aether_bench` | Runs the compiled C++ tools as subprocesses and validates their JSON | standard library only |
| `aether_api` | FastAPI HTTP service (`/api/v1/...`) built on `aether_bench`, plus the PostgreSQL connection layer | `requirements.txt` |
| `aether_telemetry` | Live CPU and memory readings for this machine (no API or database code) | `psutil` |

## Setup (from the repository root)

```bash
# 1. Build the C++ engine (Release by default)
cmake -S cpp -B cpp/build
cmake --build cpp/build

# 2. Create the virtual environment from the pinned dependency files
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt   # or requirements.txt for runtime only
```

`requirements.txt` pins every runtime package (direct and transitive) and
`requirements-dev.txt` adds the test tools, so installs are reproducible.

## Run the API

```bash
cd backend && .venv/bin/python -m aether_api.serve        # 127.0.0.1:8000, proxy headers off

curl http://127.0.0.1:8000/api/v1/health
curl http://127.0.0.1:8000/api/v1/system
```

Interactive API docs: http://127.0.0.1:8000/docs (OpenAPI schema at `/openapi.json`).

| Endpoint | Returns |
|---|---|
| `GET /api/v1/health` | `status` (`ok`, or `degraded` if the C++ engine is not built), `service`, `version`, `engine_available`. Never runs the engine. |
| `GET /api/v1/system` | Host hardware and engine build metadata from the C++ collector (`aether_system_info`, no benchmarks). Collected once per process and cached. `null` means the platform could not report a value. |
| `GET /api/v1/telemetry/current` | **Localhost only.** Live CPU utilization, logical CPU count, total/available memory, memory utilization and uptime from `aether_telemetry`, each as `{value, unit, available, error}`, plus `collected_at_utc` and the pseudonymous `device` id. Takes about 0.5 s (CPU sampling window); concurrent requests share one sample. Includes `freshness` (`age_s`, `stale_after_s`, `stale`). Never writes to the database. |
| `POST /api/v1/telemetry/samples` | **Localhost only.** Body `{"count": 1–10, "interval_s": 0–10}` (at most 60 s in total). Takes that many fresh readings, `interval_s` apart, and saves them in one transaction; returns them with their `id` and `recorded_at_utc` (`201`). One recording at a time (`429 telemetry_busy`); at most 1,800 saved readings per device per hour (`429 telemetry_rate_limited`). |
| `GET /api/v1/telemetry/history` | **Localhost only.** Saved readings, newest first, in the same shape as `/current`. Filters: `device_id` (32 hex), `since` (inclusive) and `until` (exclusive), ISO 8601 with a time zone. `limit` 1–500 (default 100), `offset` 0–1,000,000. |
| `GET /api/v1/telemetry/stream` | **Localhost only.** Live readings as Server-Sent Events, one per `AETHER_TELEMETRY_INTERVAL_S` (default 2 s), shared by every client. See [Telemetry stream](#telemetry-stream-sse). Never writes to the database. |
| `GET /api/v1/telemetry/stream/status` | **Localhost only.** `subscribers`, `max_subscribers`, `sampling` (whether the shared sampler runs), `stopped`, `interval_s`, `heartbeat_s`, `max_duration_s`. |
| `POST /api/v1/telemetry/stop` | **Localhost only.** Emergency stop; see [Emergency stop](#emergency-stop). Returns `stopped`, `streams_ended`, `recording_interrupted`. |
| `POST /api/v1/telemetry/resume` | **Localhost only.** Lifts the emergency stop. |

### `POST /api/v1/benchmarks/run` (local development only)

Runs **one predefined workload** in the real C++ engine (`cpp/build/aether_run_benchmark`)
and returns every measured sample, summary statistics, the configuration used, and
the hardware and build metadata of the machine that ran it.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/benchmarks/run \
     -H "X-AETHER-Local-Token: $(cat ~/.aether-x/local-api-token)" \
     -H 'Content-Type: application/json' \
     -d '{"workload": "vector_add_parallel", "size": 1048576, "threads": 4, "warmup_runs": 3, "measured_runs": 15}'
```

| Field | Type | Default | Allowed |
|---|---|---|---|
| `workload` | string | required | `vector_add`, `vector_add_parallel`, `row_sums_row_major`, `row_sums_column_major` |
| `size` | integer | required | vector workloads: elements, 1 – 16,777,216 (2^24); `row_sums_*`: matrix dimension n of n × n, 1 – 4096 |
| `threads` | integer | 1 | `vector_add_parallel`: 1 – logical CPUs of the host; all others: exactly 1 |
| `warmup_runs` | integer | 3 | 0 – 20 (warm-up also always lasts ≥ 100 ms) |
| `measured_runs` | integer | 10 | 1 – 100 |

Response (`200`): `status: "succeeded"`, `run_id`, `generated_at_utc`, `time_unit: "ms"`,
`wall_time_s`, the normalized `request`, `result` (`experiment_id`, `workload`,
`input_size` (elements processed, n·n for matrices), `thread_count` actually used,
`config`, `warmup_runs_executed`, `iterations_per_sample`, `statistics`
{count, min, max, mean, median, stddev, p95}, `samples_ms`), `host` and `engine_build`.

**Behaviour and limitations**

* **Localhost only.** Requests from any non-loopback client get `403 local_only`;
  browser requests with an `Origin` outside `AETHER_CORS_ORIGINS` get
  `403 origin_not_allowed`. Requests that change state (benchmarks, recording,
  emergency stop and resume) are refused from browsers even from an allowed
  origin (`403 browser_write_not_allowed`): a body-less POST needs no CORS
  preflight, so the origin list alone would not stop a page on that origin.
  Use curl or another non-browser client with the local operator token
  (`X-AETHER-Local-Token`, see [Local operator token](#local-operator-token)). `AETHER_ENABLE_BENCHMARKS=0` disables the
  endpoint (`403 benchmarks_disabled`).
* **Strict input.** Unknown fields, strings/floats/booleans where integers are
  expected, and non-JSON bodies are rejected with `422 validation_error`. The
  engine never receives a request value other than these validated fields:
  no commands, scripts or paths.
* **One run at a time.** A request while another benchmark runs gets
  `429 benchmark_busy` with `Retry-After: 5` (concurrent runs would also distort
  each other's timings). Note that `curl --retry` honours this automatically.
* **Timeout.** Runs are killed after `AETHER_BENCHMARK_TIMEOUT_S` (default 60 s;
  the slowest allowed request measured 5.32 s on an Apple M5) → `504 engine_timeout`.
* **Verified results only.** The C++ engine checks every output against an
  independent reference and writes no report if verification fails
  (`502 engine_failed`). A report that is malformed or does not match the request
  is rejected (`502 engine_bad_output`).
* **Not a browser API yet.** CORS allows only `GET`, so web pages cannot call
  this endpoint until authentication is added.
* Timings depend on the machine and its current load; repeat runs and compare
  medians rather than single values.

### Saved experiments

Every engine run through `POST /api/v1/benchmarks/run` is saved in PostgreSQL
before the response is returned, so a `200` means the measurement is stored.

* **One transaction per run:** the environment (reused if identical), the run,
  the experiment and every timing sample are committed together. The deferred
  sample-count trigger checks the experiment at `COMMIT`; any failure rolls
  back everything and the client gets `503 database_unavailable` or
  `500 database_error` instead of an unsaved result.
* **Exact values:** samples and statistics are stored as reported by the
  engine (`double precision`, bit-for-bit). `wall_time_s` is stored exactly and
  rounded to microseconds in responses.
* **Failures are never measurements:** engine failures are stored as
  `failed` / `timed_out` runs with an error code and no experiment (a missing
  engine records nothing, since nothing ran). The read endpoints return only
  experiments of `succeeded` runs.

| Endpoint (localhost only) | Returns |
|---|---|
| `GET /api/v1/benchmarks?limit=20&offset=0` | saved experiments, newest run first, without samples: `items`, `total`, `limit` (1–100), `offset` (0–100,000), `time_unit` |
| `GET /api/v1/benchmarks/{experiment_id}` | one saved experiment in the same shape as the `POST` response, including every sample; `404 not_found` if unknown or not a UUID |
| `GET /api/v1/benchmarks/compare?baseline=…&candidate=…` | a comparison of two saved experiments (below); `404` if either is unknown, `422` if either id is missing or not a UUID |

The read endpoints stay available when `AETHER_ENABLE_BENCHMARKS=0`.

### Comparing experiments (`aether_api/comparison.py`)

Two experiments are compared only when they ran the same workload on the same
input size; otherwise the response has `comparable: false`, the reasons, and
no result. Everything else that differs (threads, calls per sample, run
settings, CPU, OS, compiler, build type, flags) is listed under `differences`,
with notes when it can explain a difference by itself (a non-Release build,
Rosetta, another host, a noisy experiment with a coefficient of variation
above 10 %).

The result separates what was observed from what the samples support:

* **Observed:** median and mean difference (candidate minus baseline, in ms
  and %) and the speedup (baseline median / candidate median), from the
  engine's stored statistics.
* **Supported:** a two-sided Mann-Whitney U test on the timing samples
  (exact for up to 20 distinct samples per side, otherwise the normal
  approximation with tie correction), at α = 0.05. The verdict is `faster`,
  `slower`, `no_significant_difference`, or `insufficient_samples` when a
  side has fewer than 5 samples. `probability_candidate_faster` is the share
  of sample pairs in which the candidate's sample is faster.

The test treats samples as independent, but samples from one run share its
conditions, so the p-value understates the uncertainty: two runs with
identical settings can differ "significantly". A `faster` or `slower`
verdict therefore means these two runs differ, not that a change is reliable
or what caused it. The response's notes say so, and also say when no setting
differs. Repeating both experiments is the way to confirm a change.

Errors always use one shape, with the request id also sent in the `X-Request-ID` header:

```json
{"error": {"code": "engine_not_built", "message": "The C++ engine is not built on this server.", "request_id": "..."}}
```

| Code | HTTP | Cause |
|---|---|---|
| `engine_not_built` | 503 | an engine executable in `cpp/build` is missing |
| `engine_timeout` | 504 | the engine exceeded its timeout |
| `local_only` / `origin_not_allowed` / `browser_write_not_allowed` / `benchmarks_disabled` | 403 | benchmark endpoint access refused |
| `local_token_required` | 403 | a command-line write without the local operator token |
| `benchmark_busy` | 429 | another benchmark is running (`Retry-After: 5`) |
| `engine_failed` / `engine_bad_output` | 502 | non-zero exit / invalid JSON from the engine |
| `not_found` / `method_not_allowed` / `validation_error` | 404 / 405 / 422 | client errors |
| `proxy_headers_not_accepted` | 400 | the request carried `Forwarded`, `X-Forwarded-*` or `X-Real-IP`; NORTHFLINT is never run behind a proxy |
| `telemetry_unavailable` | 503 | the telemetry collector failed as a whole (single unreadable metrics are returned as unavailable instead) |
| `telemetry_busy` | 429 | another telemetry recording is running (`Retry-After: 5`) |
| `device_id_unavailable` | 503 | this machine has no device id, so readings are not saved |
| `telemetry_stopped` | 503 | the emergency stop is in effect (`POST /api/v1/telemetry/resume` lifts it) |
| `telemetry_stream_limit` | 429 | all `AETHER_TELEMETRY_STREAM_MAX_CLIENTS` stream slots are taken (`Retry-After: 5`) |
| `telemetry_stream_closed` | 503 | the server is shutting down and accepts no new streams |
| `telemetry_rate_limited` | 429 | saving would exceed 1,800 readings per device in the last hour (`Retry-After: 60`); nothing was saved |
| `database_unavailable` | 503 | PostgreSQL unreachable, pool exhausted or statement timeout |
| `database_error` | 500 | the database rejected the data (e.g. a constraint); nothing was saved |
| `internal_error` | 500 | anything unexpected (details are logged server-side only) |

### Configuration (environment variables)

| Variable | Default | Notes |
|---|---|---|
| `AETHER_CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | explicit `scheme://host[:port]` list; `*` is rejected |
| `AETHER_ENGINE_TIMEOUT_S` | `10` | must be in (0, 300] |
| `AETHER_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `AETHER_ENABLE_BENCHMARKS` | `1` | `1`/`0`/`true`/`false`; the endpoint is localhost-only either way |
| `AETHER_BENCHMARK_TIMEOUT_S` | `60` | must be in (0, 600] |
| `AETHER_TELEMETRY_INTERVAL_S` | `2` | seconds between streamed telemetry readings, [1, 60]; readings older than twice this are reported as stale |
| `AETHER_TELEMETRY_STREAM_MAX_CLIENTS` | `4` | telemetry streams open at once, [1, 16] |

Invalid values stop the service at startup. CORS allows `GET` and `POST`
with credentials from the listed origins only; browser writes also need the
owner session's CSRF token.

### Local operator token

Loopback alone does not identify the owner: other accounts on this computer
can reach `127.0.0.1` too. So every write from a command-line client
(running a benchmark, recording or resuming telemetry) must send the token
from `~/.aether-x/local-api-token` (`AETHER_LOCAL_TOKEN_FILE`; empty
refuses all such writes) in the `X-AETHER-Local-Token` header. Otherwise it
gets `403 local_token_required`. The server creates the file (0600, in a
0700 folder) at startup and will not start if the file or folder can be
read or changed by other users. Reads need no token. Neither does the
emergency stop, so stopping never depends on credentials.

Logs are JSON lines on stderr (`aether.api.access` has one entry per request
with `request_id`, `method`, `path` (no query string), `status` and
`duration_ms`).

## Accounts, devices and actions

Owner sign-in, device pairing and the authorized action framework are
described, with their threat model and recovery procedures, in
[`SECURITY.md`](SECURITY.md). Create the owner account with
`.venv/bin/python -m aether_api.manage create-owner --username <name>`; there
is no default account.

## Desktop agent (`aether_agent`)

A small program that pairs a computer with this server (with the owner's
approval) and sends authenticated heartbeats with genuine hardware facts and
live load. It runs only when you start it, in the foreground, and stops
completely with Ctrl-C. It installs nothing, starts nothing at login, changes
no system setting and runs no commands it receives (there is no command
channel at all).

```bash
cd backend
# 1. On the dashboard (signed in): Devices -> Pair a device -> note the code.
.venv/bin/python -m aether_agent pair      # enter the code; shows a 6-digit confirmation code
#    Approve on the Devices page with that 6-digit code.
.venv/bin/python -m aether_agent run       # heartbeats every 30 s until Ctrl-C
.venv/bin/python -m aether_agent status    # local pairing state (no secrets)
.venv/bin/python -m aether_agent forget    # delete the local credential (revoke it on the dashboard too)
.venv/bin/python -m aether_agent probe     # print what it reads on this computer; contacts no server
```

Options go before the command: `--server` (default `http://127.0.0.1:8000`;
only loopback addresses are accepted for now), `--interval` (15-300 s,
default 30), `--state-dir`, and `--tls-ca-file` (required for an `https`
server: the CA certificate that signed the server's certificate; it becomes
the only CA the agent trusts, and its fingerprint is saved at pairing).

To try TLS on this machine, make a private CA outside the repository, issue
a certificate for `127.0.0.1`, serve on loopback and pair against it:

```bash
cd backend
.venv/bin/python -m tools.pki create-ca ~/aether-pki          # asks for a CA passphrase (12+ characters)
.venv/bin/python -m tools.pki issue-server ~/aether-pki --ip 127.0.0.1
.venv/bin/python -m aether_api.serve --port 8443 --tls-cert ~/aether-pki/server.crt --tls-key ~/aether-pki/server.key
.venv/bin/python -m aether_agent --server https://127.0.0.1:8443 --tls-ca-file ~/aether-pki/ca.crt pair
```

`python -m aether_api.serve --host <LAN address> … --check` validates a LAN
listener and its certificate but will not start one. See `SECURITY.md`
(Sections 7B and 7C) for the design and what is still required before any
LAN access.

| Part | What it does |
|---|---|
| `config` | validates settings; refuses non-loopback servers, out-of-range intervals |
| `identity` | the device credential: one JSON file, mode `0600`, in a `0700` folder outside any Git repository (`~/Library/Application Support/AETHER X Agent` on macOS, `%LOCALAPPDATA%\AETHER X Agent` on Windows); refuses links, junctions, other owners, loose permissions. On Windows the credential is encrypted with DPAPI for the current user |
| `transport` | standard-library HTTP(S): timeouts, 64 KiB response cap, no redirects, environment proxies ignored; HTTPS only with the context from `tls` |
| `tls` | the agent's TLS client context: one pinned CA (never the system store), host-name and expiry checks, TLS 1.2+; the CA fingerprint bound to the credential |
| `collector` | OS, architecture, CPU model and counts, total memory and, each heartbeat, CPU/memory load and uptime (0.5 s CPU window). No hardware identifiers |
| `gpu` | NVIDIA only: name, total and free VRAM, utilization, temperature and power draw from a read-only `nvidia-smi --query-gpu`, run from the driver's install folder (never from `PATH`) with a 5 s timeout. Readings the driver does not give are left out |
| `windows` | Win32 calls through `ctypes`: DPAPI, and a console handler that sends the goodbye when the window is closed or Windows logs off or shuts down |
| `lifecycle` | pairing (refused if already paired), approval wait, heartbeat loop, backoff (2 s doubling to 5 min, jitter, `Retry-After`), single-instance lock, goodbye on stop |

Protocol (server side, `routes/devices.py`): every heartbeat carries a
sequence number that must exceed the last accepted one and a send time within
2 minutes of the server's clock; heartbeats closer than 10 s apart get `429`;
the reported OS must match the platform chosen at pairing; unknown fields,
capabilities outside the allowlist and oversized bodies (64 KiB) are refused.
Status: **online** (contact within 90 s), **stale** (90 s-10 min),
**offline** (longer, never connected, or the agent said it stopped),
**revoked**. Offline never claims the computer is off.

Run on macOS (Apple Silicon). The Windows code is unit-tested on GitHub's
Windows runners (DPAPI, the lock, the registry CPU name) but has not yet been
run on a real Windows PC, and GPU readings have only been tested against
recorded `nvidia-smi` output. Linux paths have not been run.

### Trying the agent on a Windows PC

The agent only talks to a server on the same computer, so a Windows PC can
pair only with a NORTHFLINT server running on that PC; it cannot reach the
Mac yet. Checking what the agent reads needs no server at all:

```powershell
# Python 3.14 from python.org, then, in the repository:
cd backend
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m aether_agent probe              # CPU, memory, NVIDIA GPU readings as JSON
.venv\Scripts\python -m pytest tests\test_agent_windows.py
```

`probe` should show the CPU's marketing name, `"os_family": "windows"` and,
with an NVIDIA driver installed, one entry per GPU. Compare it with Task
Manager and `nvidia-smi`; a value missing from both is expected to be missing.

The full Section 8A procedure, including a read-only validation tool
(`python -m tools.windows_validation`) that records what it observes on the
PC, is in [`docs/validation/WINDOWS_8A.md`](../docs/validation/WINDOWS_8A.md).

For the full pairing flow, also set up PostgreSQL, the API and the dashboard
on that PC as described above, then use `pair` and `run` as on macOS. Stop it
with Ctrl+C, Ctrl+Break or by closing the window; nothing is installed or
started at login.

## PostgreSQL connection (`aether_api/database.py`)

The API holds one lazily connected SQLAlchemy engine (psycopg 3 driver). It is
created at startup without contacting the server and disposed on shutdown, so
the API and its unit tests run without PostgreSQL. Tables are managed by Alembic (below).

| Variable | Default | Notes |
|---|---|---|
| `AETHER_DB_HOST` | `localhost` | |
| `AETHER_DB_PORT` | `5432` | |
| `AETHER_DB_NAME` | `aether_x_dev` | plain identifier |
| `AETHER_DB_USER` | `aether_x_app` | plain identifier |
| `AETHER_DB_PASSWORD` | unset | when unset, libpq reads `~/.pgpass` (recommended; outside the repo) |
| `AETHER_DB_CONNECT_TIMEOUT_S` | `5` | integer in [2, 60] |
| `AETHER_DB_STATEMENT_TIMEOUT_MS` | `10000` | enforced by the server per statement |
| `AETHER_DB_POOL_TIMEOUT_S` | `5` | wait for a free pooled connection, (0, 60] |

Store the password in `~/.pgpass` (mode `600`), one line per target:

```
localhost:5432:aether_x_dev:aether_x_app:<password>
```

Never commit credentials; `.env` files are git-ignored. The password is
excluded from `repr`, masked as `***` in URLs, and removed from connection
error messages (`DatabaseUnavailableError`).

```python
from aether_api.database import Database

db = Database.from_environment()
db.check_connection()          # SELECT 1 -> round-trip ms, or DatabaseUnavailableError
with db.session() as session:  # commits on success, rolls back on exception
    ...
db.dispose()
```

## Experiment schema and migrations

Tables (models in `aether_api/db_models.py`, migrations in `migrations/`):

| Table | One row per | Key points |
|---|---|---|
| `environments` | distinct host + engine build | deduplicated by a `NULLS NOT DISTINCT` unique constraint over all metadata |
| `benchmark_runs` | engine invocation | `status` (`running`/`succeeded`/`failed`/`timed_out`), the submitted `request` (JSONB), timings, error code; report fields required once succeeded |
| `experiments` | engine result record | the engine's `experiment_id`, workload, configuration, engine statistics (ms) |
| `timing_samples` | measured sample | `(experiment_id, sample_index)` key, `duration_ms` as `double precision` (bit-exact) |

The database enforces integrity itself: CHECK constraints (including NaN and
Infinity rejection), foreign keys (`ON DELETE CASCADE` from runs to samples,
`RESTRICT` on environments) and a deferred constraint trigger that requires
every experiment to have exactly `measured_runs` samples numbered `0..n-1` at
`COMMIT`. `aether_api/persistence.py` (`BenchmarkStore`) is the only writer (see below).

Apply and inspect migrations (from `backend/`; uses the `AETHER_DB_*` settings,
so `alembic.ini` contains no URL or credentials):

```bash
cd backend
.venv/bin/alembic upgrade head          # apply all migrations
.venv/bin/alembic current               # revision the database is at
.venv/bin/alembic history --verbose     # all revisions
.venv/bin/alembic check                 # fails if models and migrations disagree
.venv/bin/alembic upgrade head --sql    # print the SQL without connecting
AETHER_DB_NAME=aether_x_test .venv/bin/alembic upgrade head   # another database
```

Creating a new migration after changing the models: run
`.venv/bin/alembic revision --autogenerate -m "describe change"`, then review
the generated file (autogenerate cannot see triggers or functions).

Inspect the schema with `psql`:

```bash
PSQL="/opt/homebrew/opt/postgresql@18/bin/psql -h localhost -U aether_x_app -d aether_x_dev"
$PSQL -c '\dt'                   # tables
$PSQL -c '\d+ experiments'       # columns, constraints, indexes, triggers
$PSQL -c "SELECT conrelid::regclass, conname FROM pg_constraint WHERE connamespace = 'public'::regnamespace AND contype IN ('c','f','u') ORDER BY 1, 2"
```

## Run the tests

```bash
backend/.venv/bin/pytest backend
```

This runs the `aether_bench` tests (fake executables, synthetic fixtures
labelled `TEST_FIXTURE`), the API tests (FastAPI `TestClient` with a synthetic
metadata provider) and three integration tests against the real C++ binaries.
The integration tests are skipped when the engine is not built; set
`AETHER_REQUIRE_INTEGRATION=1` to make that a failure instead.

`tests/api/test_benchmark_persistence.py` (fake engine, SYNTHETIC reports) and
the real-engine HTTP test commit to the test database described below and
delete its rows first; they never touch `aether_x_dev`.

`tests/test_telemetry.py` uses a fake psutil (synthetic readings) for failure
cases and reads this machine for real, cross-checking memory and CPU count
against the C++ collector.

The database unit tests need no server. `tests/test_database_integration.py`
runs read-only checks against the real local PostgreSQL and is skipped when it
is unreachable; `AETHER_REQUIRE_DATABASE=1` makes that a failure.

`tests/test_db_schema.py` tests the schema, constraints, relationships and
migrations against a separate database (`AETHER_TEST_DB_NAME`, default
`aether_x_test`; the name must end in `_test` because the tests rebuild its
schema). It needs that database to exist with the same grants as
`aether_x_dev` and a matching `~/.pgpass` line.

`.github/scripts/start-test-postgres.sh` creates exactly this setup (role,
both databases, grants) in a new, throwaway cluster; CI uses it so that no
database test is skipped there (`AETHER_REQUIRE_DATABASE=1`).

### Security mutation testing (optional, developer-only)

`tools/mutation.py` breaks one security protection at a time (CSRF, session
expiry, rate-limit locking, loopback-only access, replay checks, credential
storage rules, the agent's network restrictions and more: see
`tools/security_mutants.json`) and checks that the tests meant to guard it
fail. It is not part of CI.

```bash
cd backend
.venv/bin/python -m tools.mutation --list                 # what it would break
.venv/bin/python -m tools.mutation                        # all mutants, a few minutes
.venv/bin/python -m tools.mutation --only csrf-check      # selected mutants
```

Every mutation is applied to a temporary copy of `backend/` outside the
repository and undone before the next; the copy is deleted afterwards and the
real files are hash-checked to prove they never changed. Tests run against the
`*_test` database only. A mutant that survives (its tests still pass with the
protection broken) makes the run exit non-zero. `tests/test_mutation_tool.py`
(part of the normal suite) fails whenever a protection's code moves, so the
manifest cannot silently go stale.

## Hardware telemetry (`aether_telemetry`)

`collect()` returns one `TelemetrySnapshot` of this machine, read through psutil:

| Metric | Unit | Notes |
|---|---|---|
| `cpu_utilization` | percent | all logical CPUs, measured over `cpu_sample_s` (default 0.5 s, allowed 0.1–5 s) |
| `cpu_logical_count` | count | |
| `memory_total` / `memory_available` | bytes | one reading, so they describe the same instant |
| `memory_utilization` | percent | (total − available) / total, i.e. memory that cannot be reclaimed without swapping |
| `uptime` | seconds | wall-clock time since boot, including sleep |

Each snapshot also carries `schema` (`aether.telemetry.v1`), `collected_at`
(UTC) and `device_id`.

* **Real readings only.** A metric that is unsupported, fails, or reads outside
  its possible range (e.g. utilization above 100 %) is returned as
  `{"value": null, "available": false, "error": "..."}`. It is never guessed or
  clamped, and one failing metric does not affect the others.
* **CPU sampling blocks** for the window: utilization is a rate between two
  readings of the CPU time counters, and psutil's non-blocking call returns a
  meaningless `0.0` the first time.
* **Device id:** an HMAC-SHA256 pseudonym of the hardware identifier
  (`IOPlatformUUID` on macOS, `/etc/machine-id` on Linux). It is stable for a
  machine, but the raw identifier is never returned, stored or logged. It is
  `null` with `device_id_error` set if no source is available.

```bash
cd backend
.venv/bin/python -m aether_telemetry                   # readable table
.venv/bin/python -m aether_telemetry --json            # full snapshot
.venv/bin/python -m aether_telemetry --cpu-sample 1.0  # longer CPU window
```

### Saved telemetry (`telemetry_samples`, migration `0002`)

One row per saved reading: `device_id`, `collected_at` (UTC, microseconds),
`recorded_at`, `cpu_sample_s` and one column per measurement with its unit in
the name (`cpu_utilization_percent`, `cpu_logical_count`, `memory_total_bytes`,
`memory_available_bytes`, `memory_utilization_percent`, `uptime_s`).

* **Unavailable is not zero.** An unavailable measurement is `NULL` with its
  reason in `unavailable_reasons` (`{"uptime": "..."}`); a CHECK requires a
  reason for every `NULL` and forbids one for a value, so a measured `0.0` stays
  distinguishable.
* Other CHECKs enforce ranges (percentages 0–100, NaN/Infinity rejected,
  available ≤ total memory) and the device id format. `(device_id,
  collected_at)` is unique and indexed; `collected_at` is indexed on its own.
### Telemetry reliability

* **One hardware sample at a time.** `/current`, recordings and the stream all
  go through one lock, so concurrent callers queue for the 0.5 s CPU window
  instead of running overlapping samplers. A sample costs a few milliseconds of
  CPU: psutil sleeps during the window and compares counters afterwards.
* **Failures.** A metric that cannot be read is data (`value: null` with a
  reason), not an error, and is not retried. A failure of the collector as a
  whole is retried once after 0.25 s, then returned as `503
  telemetry_unavailable`; there are no unbounded retries.
* **Freshness.** Live readings carry `freshness.age_s` (time since
  `collected_at_utc` when sent) and `stale` (older than `stale_after_s`, twice
  the telemetry interval). A reading is never re-dated to look current.
* **Shutdown.** On application shutdown, recording pauses and retry pauses are
  interrupted; an interrupted recording saves nothing.

### Telemetry stream (SSE)

```bash
curl -N http://127.0.0.1:8000/api/v1/telemetry/stream
```

```
retry: 5000

id: 1
event: telemetry
data: {"collected_at_utc":"2026-11-30T02:58:18.215717Z","device":{...},"cpu":{...},"memory":{...},"uptime":{...},"freshness":{"age_s":0.000726,"stale_after_s":4.0,"stale":false}}
```

| Message | Meaning |
|---|---|
| `retry: 5000` | sent first: reconnect after 5 s if the connection drops |
| `event: telemetry` | one reading, same JSON as `/current`; `id` increases by one per event |
| `event: telemetry_error` | `{"code", "message", "at_utc"}`: `telemetry_unavailable` (collector failed, after its one retry) or `telemetry_timeout` (no reading within 10 s). The stream continues. |
| `: heartbeat` | comment sent after 15 s without other output |
| `event: end` | `{"reason"}`: `shutdown`, `emergency_stop`, `max_duration` (streams end after 1 hour), or `subscriber_limit`. The server closes the stream after it. |

* **One shared sampler.** Every stream receives the same readings from a
  single sampler, so ten clients cost the same CPU as one. The sampler only
  runs while at least one stream is open, and stops when the last one closes.
  It goes through the same one-sample-at-a-time lock as `/current` and
  recordings.
* **Off the event loop.** Readings are taken on one dedicated worker thread.
  A reading that hangs is reported as `telemetry_timeout`, and no further
  reading starts until it returns, so threads never pile up.
* **Bounded.** At most `AETHER_TELEMETRY_STREAM_MAX_CLIENTS` streams (default
  4); each buffers at most 4 events. A client that reads too slowly loses its
  oldest events instead of growing memory or slowing the others.
* **Disconnects** end the stream's task and free its slot immediately.
* **No replay.** `Last-Event-ID` is ignored: readings are live and not kept,
  so a reconnecting client gets the most recent reading (with its true age in
  `freshness`) and then new ones.
* **Nothing is saved.** The stream never writes to PostgreSQL; use `POST
  /telemetry/samples` to record readings.
* **Shutdown.** On Ctrl+C or `SIGTERM` open streams get `event: end`
  (`shutdown`) at once, so the server does not wait for clients to leave.

### Emergency stop

```bash
curl -X POST http://127.0.0.1:8000/api/v1/telemetry/stop     # stop all telemetry sampling
curl -X POST http://127.0.0.1:8000/api/v1/telemetry/resume \
     -H "X-AETHER-Local-Token: $(cat ~/.aether-x/local-api-token)"   # allow it again
```

`stop` takes effect immediately and never waits for a reading to finish:

* every open stream receives `event: end` (`emergency_stop`) and is closed,
  and the shared sampler stops;
* a recording in progress is interrupted and **saves nothing** (its request
  gets `503 telemetry_stopped`);
* `/current`, `POST /samples` and `/stream` return `503 telemetry_stopped`
  until `resume`.

It is idempotent and localhost-only (with the same `Origin` check as the other
local endpoints, so a web page cannot trigger or undo it). The state is kept
in memory: restarting the server starts with monitoring allowed. It does not
cancel a C++ benchmark that is already running; benchmarks are bounded by
`AETHER_BENCHMARK_TIMEOUT_S` and can be disabled with `AETHER_ENABLE_BENCHMARKS=0`.

### Hardware safety

Telemetry only **reads** counters the operating system already keeps (through
psutil). It changes no clocks, voltages, power limits, fan curves, firmware or
OS settings, runs no stress load, and never restarts, sleeps or shuts down the
machine.

| Safeguard | Limit |
|---|---|
| Sampling cost | one 0.5 s CPU window per reading; psutil sleeps during it (a test asserts < 0.1 s of CPU for three readings) |
| Concurrency | one hardware sample at a time across `/current`, recordings and streams |
| Stream sampling | one shared sampler, only while a stream is open; interval 1–60 s (default 2 s) |
| Threads | streams: one worker thread in total; a hung reading blocks new ones instead of adding threads |
| Clients and memory | ≤ 16 streams (default 4), 4 queued events each, 1 hour per stream |
| Timeouts | stream reading 10 s; collector failure retried once after 0.25 s |
| Database writes | only explicit `POST /samples`: ≤ 10 readings per request, one recording at a time, ≤ 1,800 rows per device per hour; streams and `/current` never write |
| Shutdown | Ctrl+C/`SIGTERM` ends streams first, then interrupts recordings and retries |

Limitations: a recording (`POST /samples`) has no per-reading timeout, so a
hung OS call would hold that request's worker thread (still one at a time);
the stop state is not persisted (a restarted server starts unstopped). The
stop is deliberately open to every local client; resuming needs the local
operator token or the owner's session.

### Telemetry retention policy

Readings are only saved by an explicit `POST /telemetry/samples`, never by
`/current` or the stream, and at most 1,800 per device per hour. A stored row
measured about 150 bytes plus two index entries, so:

| Saving rate | Rows per day | Approximate size per year |
|---|---|---|
| 1 per 2 s (the limit, sustained) | 43,200 | ~4 GB |
| 1 per minute | 1,440 | ~130 MB |
| 1,000 per day | 1,000 | ~100 MB |

Recommendation: keep full-resolution readings for **30 days** and anything
needed longer as aggregates (planned, not implemented). Nothing is deleted
automatically. To prune by hand:

```sql
DELETE FROM telemetry_samples WHERE collected_at < now() - interval '30 days';
```

## Command-line profiler (no API)

```bash
PYTHONPATH=backend python3 -m aether_bench            # summary table of a real profile run
PYTHONPATH=backend python3 -m aether_bench --json     # full validated report
```

Exit codes: `0` success, `1` benchmark failed or invalid report, `2` not built
or bad arguments, `3` timeout.

## Design notes (`aether_bench`)

* **No caller-chosen executables:** only names in `KNOWN_EXECUTABLES` run,
  resolved inside `cpp/build`.
* **No shell:** argument lists with `shell=False`; no request data is ever
  passed to a process.
* **Isolated child process:** minimal environment (`PATH`, `LC_ALL`), no stdin,
  explicit timeout.
* **Strict validation:** types, ranges, identifier formats, unique ids, and
  every statistic recomputed from the raw samples. Unknown extra fields are
  ignored for forward compatibility.
