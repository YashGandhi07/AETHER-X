# AETHER X — Project Handoff

Concise, factual state for the next Claude Code session. Update at major
milestones only. Last updated: 2026-12-01.

## 1. Git state

- `main` at `ce959a8` (merge of PR #9), synced with GitHub.
- Branch `feature/windows-agent`: 7 local commits on `main`, not pushed, no
  PR yet. Working tree clean.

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

PR #2 (README environment docs) was closed without merging.

## 3. Current task — Section 7A: Windows agent (complete, awaiting review)

Commits on `feature/windows-agent`:
- `851bcbd` feat(agent): Windows support. The credential is encrypted with
  DPAPI for the current user, and unencrypted or undecryptable credentials
  are refused, as are junction state folders. Fixes the Windows instance
  lock. Ctrl+Break, closing the console, log-off and shutdown all stop the
  agent cleanly; the CPU name comes from the registry.
- `9aa54d7` feat(api): heartbeats accept up to 8 NVIDIA GPUs (name, VRAM
  total/free, utilization, temperature, power draw), each optional and
  range-checked, with a matching `telemetry.gpu` capability. No migration.
- `1967002` feat(agent): NVIDIA readings via a fixed, read-only
  `nvidia-smi --query-gpu`, run only from the driver's install folder. Adds
  `python -m aether_agent probe` (prints readings and contacts no server).
- `b7af6a8` feat(frontend): GPU readings on the Devices page.
- `8eed8e7` ci: `windows-latest` job running `tests/test_agent_windows.py`.
- `36e0dd9` docs(agent): README/SECURITY, plus steps for a Windows PC.
- docs: this handoff.

Mutation testing found a real gap: a credential file holding both a valid
encrypted credential and a plaintext copy was not tested. A test for it
was added.

Remaining:
- Push and open a PR (needs approval). The Windows CI job has never run yet.
- Run on the real Windows PC (README, "Trying the agent on a Windows PC").
  Until then, Windows and GPU support are unit-tested only.

## 4. Latest verified test results (2026-12-01, local, macOS)

- Python (full suite, integration and database required): 710 passed,
  4 skipped (Win32-only tests), 0 failed.
- C++: 4/4 passed.
- Frontend: lint, typecheck and build passed; unit 70/70; Playwright 23 passed,
  1 skipped (desktop-only keyboard test).
- Security mutation run: 34/34 detected (32 existing, 2 new), 0 survived.
- `probe` on this Mac: real CPU and memory readings, no GPUs (as expected).
- Development database row counts were unchanged by all runs.
- Not run: the Windows CI job; the Windows PC; `alembic check` (no migrations).

## 5. Pull requests and CI

- No open pull requests. PR #9 CI passed (Python 674, C++ 4/4, frontend
  69 unit and 23 browser tests).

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
- Agent run on macOS only. Windows code is unit-tested; it has not yet run
  on GitHub's Windows runner or on a real PC. DPAPI does not protect against
  programs running as the same Windows user. GPU readings are NVIDIA only
  and tested against recorded output, not real hardware.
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

None approved. Waiting for approval to push `feature/windows-agent` and open
its PR. Sections after 7A have not been started.
