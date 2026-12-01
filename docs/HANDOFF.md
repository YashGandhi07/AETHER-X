# AETHER X — Project Handoff

Concise, factual state for the next Claude Code session. Update at major
milestones only. Last updated: 2026-12-01.

## 1. Git state

- `main` at `a08274c` (merge of PR #8), synced with GitHub, working tree clean.
- This handoff update is on the local branch `docs/handoff-after-pr8`
  (not pushed yet).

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

PR #2 (README environment docs) was closed without merging.

## 3. Last completed task — agent security tests (merged in PR #8)

Commits:
- `e9626d1` fix(agent): the agent checks the issuing server (exact scheme,
  host, port) before the approval wait too, not only before heartbeats.
  Adds credential storage/destination tests.
- `6f44c24` test(api): agent endpoints vs remote clients, bad sequence
  numbers and goodbye misuse.
- `8524d02` test(tools): optional security mutation testing
  (`backend/tools/mutation.py`, 32 mutants). Not part of CI.
- `d973e57` docs: this handoff.

Coverage gap fixed: mutant `agent-paired-server` was only detected by a 180 s
timeout (the test hung). The test server double now ends the agent's loop on
any request, so the mutant is detected in 0.3 s.

No unfinished work on this task.

## 4. Latest verified test results (2026-12-01, local)

- Python (`pytest`, with `AETHER_REQUIRE_INTEGRATION=1` and
  `AETHER_REQUIRE_DATABASE=1`): 673 passed, 1 failed, 0 skipped.
  - The one failure, `tests/test_runner.py::test_timeout_kills_the_process`, is
    environmental and older than this branch. macOS takes about 0.5 s on the
    first run of a newly created executable, which is the test's whole
    timeout. It passes in CI, and this branch does not touch that code.
- C++ (`ctest`): 4/4 passed.
- Frontend: lint, typecheck and build passed. Unit tests 69/69 passed.
  Playwright 23 passed, 1 skipped (keyboard test, desktop-only by design).
- Security mutation run: 32/32 detected (31 by failing tests, 1 by timeout
  before the fix, re-verified by a failing test after it). 0 survived,
  0 errored. Repository files unchanged.
- Development database row counts were identical before and after all runs.
- Not run locally: `alembic upgrade/check` (no migration changes; CI runs it).

## 5. Pull requests and CI

- No open pull requests.
- PR #8 CI (run 46705972322) passed. Frontend: lint, types, 69/69 unit,
  build, Playwright 23 passed. macOS backend: migrations apply and match the
  models, Python 674 passed (including `test_timeout_kills_the_process`),
  C++ 4/4. The first macOS attempt was cancelled by GitHub (no runner
  capacity); a re-run of only that job passed.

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
- Agent tested on macOS only. Its credential is stored in a `0600` file,
  not the OS keychain.
- No command channel: approved actions are queued but the agent never runs them.

Standing project rules (from the user):
- No stress tests, firmware or power changes. Loopback only.
- No real account creation. Test fixtures go only in `aether_x_test`.
- Never enable paid APIs or cloud services automatically.
- Ask for approval before any push or merge.

## 7. Next approved engineering step

None approved. Section 7 has not been started and needs the user's approval.
