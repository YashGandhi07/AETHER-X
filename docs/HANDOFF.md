# AETHER X — Project Handoff

Concise, factual state for the next Claude Code session. Update at major
milestones only. Last updated: 2026-12-01.

## 1. Git state

- `main` at `ce959a8` (merge of PR #9), synced with GitHub.
- `feature/windows-agent` (Section 7A): pushed, PR #10 open, not merged.
- `feature/performance-investigator`: 4 local commits on `main`, not pushed.
  Working tree clean. Its `docs/HANDOFF.md` will conflict with PR #10's;
  resolve by keeping both sections when the second of the two merges.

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

## 3. Work in progress

**Section 7A, Windows agent (PR #10).** The credential is encrypted with
DPAPI, GPU readings come from NVIDIA's `nvidia-smi`, and there is an
offline `probe` command.
- CI on `7795ec1`: Windows job 29/29 passed, frontend job passed. The
  macOS job was cancelled twice by GitHub (no runner capacity); it has
  never run on this commit.
- Not verified on the real Windows PC with the RTX 4060 Ti yet.

**Performance Investigator (`feature/performance-investigator`, local).**
- `010e139` feat(api): `GET /api/v1/benchmarks/compare`
  (`aether_api/comparison.py`).
  - Only the same workload and input size are compared; other differences
    (threads, settings, host, build) are listed with caveats.
  - Observed median/mean change and speedup come from the stored
    statistics. Support comes from a two-sided Mann-Whitney U test on the
    samples (exact up to 20 distinct per side), α = 0.05; fewer than 5
    samples per side gives no verdict.
- `ee32234` feat(frontend): `/benchmarks/compare` page.
- fix(frontend): the selectors made the page scroll sideways (long option
  labels); now covered by a browser test on desktop and iPhone.
- docs: this handoff.

Real data check (dev database, read-only): two saved
`row_sums_row_major` experiments with identical settings (1,048,576
elements, 1 thread, 12 samples each). Medians 0.4139 ms → 0.4028 ms
(−2.68 %, speedup 1.027), exact p = 0.010. With no setting changed, this
is run-to-run variation, not an improvement; and because samples within a
run are not independent, p understates the uncertainty. The response
says both.

Limitations: only the same workload and input size can be compared (no
row-major vs column-major yet); the selectors list the newest 100
experiments; no sample chart; the test treats samples within a run as
independent.

Remaining: push and open a PR (needs approval).

## 4. Latest verified test results (2026-12-01, local, macOS)

Performance Investigator branch:
- Python, full suite with integration and database required: 699 passed,
  0 failed.
- C++: 4/4 passed.
- Frontend: lint, typecheck and build passed; 73/73 unit tests;
  Playwright 25 passed, 1 skipped.
- Development database row counts unchanged.
- Mutation testing not rerun: no security code changed.

## 5. Pull requests and CI

- Open: PR #10 (see section 3). No other open PRs.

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

None approved. Waiting on:
- the PR #10 macOS CI job and the real Windows PC probe;
- approval to push `feature/performance-investigator`.

Not started: Section 7B, Windows networking, remote control, GPU stress
testing, native iPhone app.
