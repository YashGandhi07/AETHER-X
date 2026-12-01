# AETHER X

AETHER X is an advanced AI/ML, GPU optimization, and software engineering project. It brings together model development, high-performance GPU and C++ systems work, and a production-style web stack in one repository.

## Goals

- Build and train machine learning models end to end
- Write and tune GPU kernels (CUDA) and measure the speedups carefully
- Engineer performance-critical systems in modern C++
- Serve models and tools through a FastAPI backend and a React/Next.js frontend
- Back every performance claim with reproducible benchmarks and automated tests

## Development environment

- **Primary:** MacBook
- **GPU work:** NVIDIA RTX 4060 Ti PC (CUDA kernels and GPU experiments)

## Repository layout

| Folder        | Purpose                                         |
|---------------|-------------------------------------------------|
| `backend/`    | FastAPI services and REST APIs                  |
| `frontend/`   | Next.js / React / TypeScript web dashboard      |
| `ml/`         | Machine learning models, training, and evaluation |
| `gpu/`        | GPU kernels (CUDA) and GPU optimization work    |
| `cpp/`        | C++ systems and performance engineering         |
| `benchmarks/` | Performance experiments and results             |
| `tests/`      | Automated tests across the project              |
| `docs/`       | Architecture notes and documentation            |
| `infra/`      | Docker, deployment, and environment setup       |

## Building the C++ engine

Requirements: a C++20 compiler (tested with Apple clang 21) and CMake 3.20 or newer.

```bash
cmake -S cpp -B cpp/build      # configure (Release by default)
cmake --build cpp/build        # compile
ctest --test-dir cpp/build     # run the C++ test suites
```

This builds the command-line tools used by the backend (`aether_cpu_profile`,
`aether_system_info`, `aether_run_benchmark`), the standalone benchmarks and
the tests; `aether_engine` is only a build smoke test. Build output in
`cpp/build/` is ignored by Git. See [`backend/README.md`](backend/README.md)
for the Python packages, the API, PostgreSQL setup and the Python tests.

## Status

Implemented:

- [x] **C++20 CPU benchmark engine** (`cpp/`): `vector_add`, `std::thread`
      parallel `vector_add`, and row- vs column-major matrix traversal. Every
      output is checked against a reference; reports contain every sample,
      summary statistics, and hardware and build metadata.
- [x] **Python interface** (`backend/aether_bench`): runs the engine without a
      shell and strictly validates its JSON reports.
- [x] **FastAPI backend** (`backend/aether_api`, localhost only): health, system
      metadata and benchmark execution endpoints.
- [x] **PostgreSQL storage**: experiment schema with Alembic migrations; every
      benchmark run is saved, with history and lookup endpoints.
- [x] **Hardware telemetry** (`backend/aether_telemetry`, localhost only): live
      CPU and memory readings (`/telemetry/current`), explicit recording to
      PostgreSQL with a history endpoint, a Server-Sent Events stream shared by
      all clients (`/telemetry/stream`), and an emergency stop. Read-only:
      nothing changes hardware or OS settings.

- [x] **Web dashboard** (`frontend/`, Next.js + TypeScript, localhost only):
      live telemetry over SSE with a chart, saved telemetry history, benchmark
      experiments with details, this machine's hardware, sign-in, registered
      devices and pairing, a read-only actions view, and settings. See [`frontend/README.md`](frontend/README.md).
- [x] **Owner accounts, device pairing and authorized actions** (Section 5,
      localhost only): one explicitly created owner account with Argon2id
      passwords, HttpOnly session cookies and CSRF tokens; owner-approved,
      single-use, expiring device pairing with revocable credentials; an
      allowlisted, audited action framework (nothing executes on a device
      yet). See [`backend/SECURITY.md`](backend/SECURITY.md).
- [x] **Desktop agent foundation** (Section 6, `backend/aether_agent`):
      pairs a computer with owner approval and sends authenticated heartbeats
      with real OS, CPU and memory information; online, stale, offline and
      revoked states on the Devices page. Foreground only, nothing installed,
      no command execution. Run on macOS.
- [x] **Windows agent and NVIDIA GPU readings** (Section 7A): DPAPI-protected
      credential, Windows-safe locking and shutdown, read-only `nvidia-smi`
      readings and an offline `probe` command. Tested on GitHub's Windows
      runners only; **not yet run on a real Windows PC or GPU.**
- [x] **Performance Investigator**: compares two like-for-like saved
      experiments (`/benchmarks/compare`), keeping observed differences
      apart from what a Mann-Whitney U test on the samples supports.
- [x] **Secure transport foundation** (Section 7B, loopback only): the agent
      can talk HTTPS with a pinned private CA, hostname and expiry checks, and
      the CA bound to its credential; the server refuses proxy forwarding
      headers. Nothing listens beyond 127.0.0.1.
- [x] **LAN readiness, prepared but not enabled** (Section 7C): one app-wide
      policy refusing non-loopback clients (only three agent endpoints may
      later open, over HTTPS); a validated listener launcher that refuses
      0.0.0.0, public addresses and plain-HTTP LAN listeners and will not
      start a LAN listener yet; an owner PKI tool (private CA, 90-day server
      certificates, rotation); HSTS and Secure cookies over HTTPS.
- [x] **CI** (`.github/workflows/ci.yml`): frontend lint, types, unit, build
      and browser tests; C++ build and tests and the full Python suite on macOS,
      including the database tests against a throwaway PostgreSQL 18 cluster;
      the agent's Windows tests on a Windows runner.

Pending:

- [ ] Physical RTX 4060 Ti verification (`probe` compared with `nvidia-smi`).
- [ ] Windows pairing and console-close, log-off and shutdown testing on a
      real PC.
- [ ] Secure LAN connectivity and TLS certificate provisioning (see
      `backend/SECURITY.md`, Section 7B, for what it requires).
- [ ] Native iPhone application.
- [ ] Remote desktop and authorized file access.
- [ ] Remote wake and power management for supported hardware.
- [ ] Remote game streaming.
- [ ] CUDA/Triton performance optimization.
- [ ] ML-guided optimization and reproducible reports.
- [ ] Final cross-platform testing and security review.

Not started yet: `gpu/`, `ml/` and `infra/` are placeholders. `docs/`
holds the project handoff (`docs/HANDOFF.md`).
