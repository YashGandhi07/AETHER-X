# AETHER X — Project Handoff

Concise, factual state for the next Claude Code session. Update at major
milestones only. Last updated: 2026-12-01.

## 1. Git state

- `main` at `e280459` (merge of PR #10), synced with GitHub. No open PRs.
- This handoff update is on the local branch `docs/handoff-after-pr10`.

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

PR #2 (README environment docs) was closed without merging.

## 3. Section 7A, Windows agent (merged, PR #10; real-PC checks pending)

Commits: `851bcbd` Windows support with a DPAPI-protected credential,
`9aa54d7` API accepts NVIDIA GPU readings, `1967002` agent GPU readings and
an offline `probe` command, `b7af6a8` GPU readings on the Devices page,
`8eed8e7` Windows CI job, `36e0dd9` docs, and `7795ec1` Windows test fixes
(found by the first Windows CI run). Then a merge of `main`.

Failure scenarios covered by tests:
- Credential: plaintext where encryption is required, or next to a valid
  sealed copy; foreign, damaged or unknown-scheme ciphertext; DPAPI
  tampering (Windows CI); junction or symlinked state folders; a second
  agent instance.
- GPU readings: no driver or a non-standard path; nvidia-smi non-zero exit,
  timeout or missing; `[N/A]`/`[Not Supported]`; implausible, NaN or
  infinite values; malformed rows; more than 8 GPUs.
- API refuses: GPU readings and capability that don't match; more than 8
  GPUs; non-NVIDIA vendor; free above total; out-of-range values; control
  characters; unknown fields.

Not verified: any run on a real Windows PC or NVIDIA GPU (RTX 4060 Ti
probe pending); console-close, log-off and shutdown handling (no automated
test); full pairing on Windows (needs the server on that PC); Linux paths.

## 4. Performance Investigator (merged, PR #11)

- `GET /api/v1/benchmarks/compare` and the `/benchmarks/compare` page.
- Only the same workload and input size are compared.
- Observed change and speedup come from the stored statistics. A two-sided
  Mann-Whitney U test on the samples says whether these two runs differ.
  The notes say that samples within a run are not independent, so p
  understates the uncertainty and a verdict is not a reliable change.
- Real data: two identical-settings `row_sums_row_major` runs, 0.4139 →
  0.4028 ms (−2.68 %), p = 0.010, reported as run-to-run variation.
- Limits: like-for-like only; newest 100 selectable; no sample chart.

## 5. Latest verified results

Local, macOS, merged `feature/windows-agent` + `main`, 2026-12-01:
- Python, full suite with integration and database required: 736 passed,
  4 skipped, 0 failed. The 4 skips are Win32-only tests; they ran and
  passed in Windows CI.
- C++: 4/4 passed.
- Frontend: lint, typecheck and build passed; 74/74 unit tests;
  Playwright 25 passed, 1 skipped (keyboard test, desktop-only by design).
- Dev database unchanged. Mutation run not repeated (no security change).

CI:
- PR #11 passed: Python 700, frontend 73 unit and 25 browser tests.
- PR #10 on `ead018f` (merge of `main`, run 46724247329), all passed:
  Windows 29/29; frontend 74 unit, Playwright 25 passed and 1 skipped;
  macOS migrations check, Python 736 passed and 4 skipped (Win32-only),
  C++ 4/4. Earlier macOS attempts on `7795ec1` were cancelled three times
  before starting, because GitHub had no macOS arm64 runner capacity.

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
- A Windows PC can only pair with a server on that same PC (loopback).
  Cross-device use needs TLS, certificate pinning or a trusted CA, real
  per-client rate-limit keys, and a review of the local-only exemptions.
- No command channel: approved actions are queued but the agent never runs them.

Standing project rules (from the user):
- No stress tests, firmware or power changes. Loopback only.
- No real account creation. Test fixtures go only in `aether_x_test`.
- Never enable paid APIs or cloud services automatically.
- Ask for approval before any push or merge.

## 7. Next approved engineering step

None approved. Pending real-hardware verification (none done yet):
- the RTX 4060 Ti `probe`, compared with `nvidia-smi`;
- Windows pairing on the real PC;
- console-close, log-off and shutdown behaviour on Windows;
- secure MacBook-to-Windows networking (needs TLS first; not built).

Optional: an Ubuntu CI job for Python/database tests (needs a trial run).

Not started: 7B, Windows networking, remote control, GPU stress, iPhone app.
