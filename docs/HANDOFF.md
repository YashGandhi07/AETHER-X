# AETHER X — Project Handoff

Concise, factual state for the next Claude Code session. Update at major
milestones only. Last updated: 2026-12-01.

## 1. Git state

- `main` at `4d9b3e0` (merge of PR #13), synced with GitHub. No open PRs.
- This handoff update is on the local branch `docs/handoff-after-pr13`.

## 2. Merged milestones (all into `main`)

| PR | Section | Merged |
|----|---------|--------|
| #1 | C++20 CPU benchmark engine and localhost-only FastAPI backend | 2026-11-11 |
| #3 | Benchmark results in PostgreSQL, history endpoints | 2026-11-13 |
| #4 | Hardware telemetry: live readings, history, SSE, emergency stop | 2026-11-30 |
| #5 | Section 4: web dashboard, browser write protection, full database CI | 2026-11-30 |
| #6 | Section 5: owner sign-in, device pairing, authorized actions | 2026-11-30 |
| #7 | Section 6: desktop agent foundation (pairing, heartbeats, capability reports) | 2026-12-01 |
| #8 | Agent security tests and security mutation testing (merge `a08274c`) | 2026-12-01 |
| #9 | Handoff update after PR #8 (merge `ce959a8`) | 2026-12-01 |
| #11 | Performance Investigator: compare two saved experiments (merge `f940320`) | 2026-12-01 |
| #10 | Section 7A: Windows agent and NVIDIA GPU readings (merge `e280459`) | 2026-12-01 |
| #12 | Handoff update after PR #10 (merge `913e0f2`) | 2026-12-01 |
| #14 | Draft: Linux CI trial, merged into the 7B branch | 2026-12-01 |
| #13 | Section 7B: secure transport foundation, loopback only (merge `4d9b3e0`) | 2026-12-01 |

PR #2 (README environment docs) was closed without merging.

## 3. Section 7A, Windows agent (merged, PR #10; real-PC checks pending)

DPAPI-protected credential, Windows lock and shutdown handling, read-only
NVIDIA readings via `nvidia-smi`, offline `probe`, Windows CI job. Tests
cover refused credential files (plaintext, foreign or tampered ciphertext,
junctions), failing or missing `nvidia-smi` and implausible values, and API
refusal of malformed GPU reports. Not verified: a real Windows PC or GPU
(RTX 4060 Ti probe), console-close/log-off/shutdown, pairing on Windows,
Linux.

## 4. Performance Investigator (merged, PR #11)

`GET /api/v1/benchmarks/compare` and `/benchmarks/compare`: like-for-like
experiments only. The observed change comes from stored statistics, and a
Mann-Whitney U test says whether these two runs differ. The notes say p
understates the uncertainty (samples within a run are not independent).
Real data: identical-settings runs 0.4139 → 0.4028 ms (−2.68 %),
p = 0.010, reported as run-to-run variation.

## 5. Section 7B, secure transport foundation (merged, PR #13)

- `7970867` agent HTTPS with one pinned CA (no system store), host-name,
  expiry and TLS 1.2+ checks, CA fingerprint bound to the credential.
- `0a6a85e` the API refuses `Forwarded`, `X-Forwarded-*` and `X-Real-IP`
  (uvicorn's defaults would let a locally relayed request claim loopback).
- `b6e4b8f`, `fb3a34e`, `665a463` docs: SECURITY.md 7B design, checklist.

Tested on 127.0.0.1 with throwaway certs. Refused before sending: expired,
not-yet-valid, wrongly named, foreign-CA and self-signed certificates;
http/https mismatch; a swapped CA. The server refuses revoked or unknown
credentials, replays, oversized bodies and spoofed `X-Forwarded-For`.
Also tested: 12 concurrent clients, backoff, handshake timeout, no
credential in logs. Local: Python 764 passed, 4 skipped; mutation 37/37;
C++ 4/4; dev database unchanged.

CI: after four macOS capacity cancellations, a `backend-linux` job
(Ubuntu, PostgreSQL 18 from apt, same steps) was added; macOS is unchanged
and still the only coverage of macOS-specific code. Linux exposed two test
issues, both fixed without weakening assertions: a CPU-model check that
assumed macOS (the Linux fallback reports null), and a race in the
oversized-response test server (it closed without reading the request,
so Linux sent a TCP reset). Final CI on `b0b91eb`, all passed: Linux
(PostgreSQL 18.7, C++ 4/4, Python 763 + 5 expected skips), macOS (C++
4/4, Python 764 + 4 Win32-only skips), Windows 29/29, frontend 74 unit
and 25 browser tests.

## 6. Known security and hardware-safety limitations

From `backend/SECURITY.md` ("Remaining threats and limitations"):
- Loopback only, plain HTTP. Not for remote use until TLS, secure cookies,
  real per-client rate-limit keys and a review of the local CLI exemption are in place.
- A script on an allowed dashboard origin (`127.0.0.1:3000`) can read, though
  not change, what the dashboard reads. Sessions work only from `127.0.0.1:3000`.
- The global sign-in limit (50 failures / 15 min) can lock out the owner.
- Local processes running as the user, and the `aether_x_app` DB role, are
  inside the trust boundary.
- No second factor, passkeys or lockout notifications.
- Agent run on macOS only. Windows code passes on GitHub's Windows runner
  but has not run on a real PC. DPAPI does not protect against programs
  running as the same Windows user. GPU readings are NVIDIA only and tested
  against recorded output, not real hardware.
- Everything listens on loopback only. TLS works on loopback (7B); LAN
  access needs the steps in SECURITY.md 7B, none of which exist yet.
- No command channel: approved actions are queued but the agent never runs them.

Standing project rules (from the user):
- No stress tests, firmware or power changes. Loopback only.
- No real account creation. Test fixtures go only in `aether_x_test`.
- Never enable paid APIs or cloud services automatically.
- Ask for approval before any push or merge.

## 7. Next approved engineering step

None approved. Outstanding, none done yet:
1. RTX 4060 Ti `probe` on the real PC, compared with `nvidia-smi`.
2. Windows pairing and console-close/log-off/shutdown testing.
3. Secure LAN connectivity and TLS certificate provisioning (SECURITY.md 7B).
4. Native iPhone application.
5. Remote desktop and authorized file access.
6. Remote wake and power management for supported hardware.
7. Remote game streaming.
8. CUDA/Triton performance optimization.
9. ML-guided optimization and reproducible reports.
10. Final cross-platform testing and security review.

Optional: an Ubuntu CI job for Python/database tests (needs a trial run).
