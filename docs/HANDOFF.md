# AETHER X — Project Handoff

Concise, factual state for the next Claude Code session. Update at major
milestones only. Last updated: 2026-12-01.

## 1. Git state

- `main` at `865595f` (merge of PR #15), synced with GitHub. No open PRs.
- `feature/lan-readiness` (Section 7C): local, not pushed.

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
| #15 | Handoff update after PR #13 (merge `865595f`) | 2026-12-01 |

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

## 5. Sections 7B (merged, PR #13) and 7C (local branch)

7B: agent HTTPS with one pinned CA (host name, expiry, TLS 1.2+), the CA
bound to the credential; the API refuses proxy forwarding headers. A Linux
CI job joined macOS after four macOS capacity cancellations; Linux exposed
two test issues (a macOS-only CPU-model assumption, a TCP-reset race),
fixed without weakening assertions.

7C, prepared and NOT enabled:
- `5eb9d0c` one app-wide policy answering 403 to every non-loopback client.
  This fixed a real gap: `/health`, `/system` (hardware details) and the
  docs had no loopback check of their own. Route checks stay as a tested
  second layer. Only pair/claim, heartbeat and goodbye may later open, to
  agents over HTTPS (`REMOTE_AGENTS_AVAILABLE = False`).
- `4dc1e80` `python -m aether_api.serve` validates listeners: refuses
  0.0.0.0, ::, public, link-local and plain-HTTP LAN addresses; checks the
  certificate's names, CA flag, key match, key mode and days left. It will
  not start a LAN listener (`LAN_LISTENER_AVAILABLE = False`).
  `python -m tools.pki` manages a private CA, 90-day server certificates
  and rotation. HTTPS adds HSTS and Secure cookies.
- Tests: forged forwarding headers versus rate limits, unsafe listeners,
  certificate problems, PKI refusals, rotation end to end on loopback.
- Mutation testing caught the route check going untested; test added.

Local results: Python 850 passed, 4 skipped (Win32 only), 0 failed;
mutation 41/41; C++ 4/4; dev database unchanged; frontend code unchanged.
No CI run yet for 7C.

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
- Everything listens on loopback only, and the app refuses non-loopback
  clients even if bound elsewhere. LAN access needs the remaining steps in
  SECURITY.md 7C; nothing is enabled.
- No command channel: approved actions are queued but the agent never runs them.

Standing project rules (from the user):
- No stress tests, firmware or power changes. Loopback only.
- No real account creation. Test fixtures go only in `aether_x_test`.
- Never enable paid APIs or cloud services automatically.
- Ask for approval before any push or merge.

## 7. Next approved engineering step

None approved beyond reviewing 7C. Outstanding, none done yet:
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
