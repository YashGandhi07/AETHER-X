# NORTHFLINT — Project Handoff

Concise, factual state for the next Claude Code session. Update at major
milestones only. Last updated: 2026-12-02 (Section 8A merged; physical checks pending).

## 1. Git state

- `main` at `2438399` (PR #21, Section 8A), synced with GitHub.
- Repository: https://github.com/YashGandhi07/NORTHFLINT (renamed from
  `YashGandhi07/AETHER-X` on 2026-12-02; GitHub redirects the old URL, so
  never create a new repository named `AETHER-X`). `origin` uses the new URL.
- The local folder stays `~/Documents/aether-x` on purpose.

## 1a. Name and compatibility

The product is NORTHFLINT: a cross-platform computing and GPU performance
platform. What people see uses the new name (dashboard, browser titles, API
title, CLI messages, docs). Internal identifiers keep the old name on
purpose, because stored data, clients and CI depend on them: Python
packages (`aether_api`, `aether_agent`, ...), the C++ namespace and binaries
(`aether::`, `aether_*`), `AETHER_*` environment variables, the
`X-AETHER-Local-Token` header, `~/.aether-x/local-api-token`, the agent's
credential folders (`AETHER X Agent`, `aether-x-agent`), the DPAPI entropy,
the device-id key, the health `service` value `aether-x-api`, the database
names and role (`aether_x_*`), and the default CA subject. Renaming any of
these needs a migration; `backend/tests/test_rebrand_compatibility.py`
pins them.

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
| #16 | Section 7C: LAN readiness, prepared and not enabled (merge `bcab87a`) | 2026-12-01 |
| #17 | Handoff and `.env.example` cleanup after PR #16 (merge `cf1a291`) | 2026-12-01 |
| #18 | Section 7D: network security hardening (merge `635c977`) | 2026-12-01 |
| #19 | Rebrand from AETHER X to NORTHFLINT, branding only (merge `22c82b8`) | 2026-12-02 |
| #20 | Handoff after the rebrand (merge `0406e3b`) | 2026-12-02 |
| #21 | Section 8A: Windows validation prepared, GPU decoding fix (merge `2438399`) | 2026-12-02 |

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

## 5. Sections 7B (merged, PR #13) and 7C (merged, PR #16)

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

Results for the first five 7C commits: locally Python 851 passed,
4 skipped (Win32 only); an earlier count of 850 was off by one. Mutation
41/41 (the 4 new 7C mutants re-run, all killed); C++ 4/4. CI on PR #16
(run 46787561855, commit `1119607`): all four jobs passed. macOS 851
passed, 4 skipped; Linux 850 passed, 5 skipped (the 4 Win32 tests and the
macOS-only IOPlatformUUID test); Windows agent 29 passed; frontend 74 unit
and 25 browser tests. Migrations 0001-0005 applied to an empty database,
and `alembic check` was clean on both.

Final review fixes (in PR #16):
- PKI path bug: the tool checked and created `~`-expanded, resolved
  folders, but wrote keys to the path as given. A quoted `~/pki` crashed,
  and a literal `./~` folder inside a repository would have received the
  keys, bypassing the Git check. All writes now go to the checked folder.
  Each file goes to a new exclusive temporary file (`O_NOFOLLOW`) and is
  then renamed into place, so a symlinked key file is never written
  through. Both server files are checked before either is written, and
  permission errors give a message instead of a traceback. Seven
  regression tests cover these; five fail on the old code. No stray
  folders or keys were found on this Mac.
- Test data: this Mac's LAN address in five test files replaced with
  RFC 5737 `192.0.2.19`. Assertions unchanged. The old address remains in
  the history of `main`; history is not rewritten.

Merged with a normal merge commit after CI passed on the final head
`f9bbb27` (run 46790057642): macOS 858 passed, 4 skipped; Linux 857
passed, 5 skipped; Windows agent 29 passed; frontend 74 unit and 25
browser tests. LAN access stays disabled; real RTX 4060 Ti, Windows
pairing and shutdown checks remain pending (section 7, items 1-2).

## 5a. Section 7D, network hardening (merged, PR #18)

- `3582e17` local operator token. Command-line writes (benchmark run,
  telemetry recording and resume) need `X-AETHER-Local-Token` from an
  owner-only file (`~/.aether-x/local-api-token`, created at startup). An
  unsafe file stops startup. Reads stay open on loopback; only the emergency
  stop is exempt. This closes a gap: other accounts on the same computer
  could start benchmarks over loopback.
- `29b4834` rate limits count an IPv6 /64 as one client, so rotating
  addresses no longer resets per-client limits. Still socket address only.
- `7489bce` CA key encrypted with a passphrase (12+ characters, terminal or
  `AETHER_PKI_PASSPHRASE`). Wrong or empty passphrases, damaged, unreadable
  or pre-7D unencrypted keys, and mismatched CA certificates are refused
  before anything is written. Also tests that interrupted and untrusted TLS
  connections leave the HTTPS server serving.
- Docs: SECURITY.md 7D section, trust-boundary table and limitations;
  backend README token usage.
- Final review: `a477566` fixes a regression found in review. The
  dashboard's suggested curl commands for resume and recording lacked the
  token and would have been refused; a frontend test now checks this.
  `5709734` adds tests that loopback spellings, forwarding and browser-like
  headers, and path variants cannot replace the token, and that the token
  never reaches logs or responses. `9545393` states the unencrypted TLS
  server key as its own limitation.
- Local results (macOS, 2026-12-01), before the final review: Python 902
  passed, 4 skipped (Win32 only), 0 failed (858 before 7D, plus 44 new).
  Mutation 48/48 (7 new). C++ 4/4. The review then added 41 backend test
  cases (`test_local_token.py`, 55 passed) and a frontend assertion
  (lint, types, 74/74 unit, build). Tests never wrote a real token file.
- Merged with a normal merge commit after CI passed on the final head
  `dadef13` (run 46795042709): macOS 943 passed, 4 skipped; Linux 942
  passed, 5 skipped; Windows agent 29 passed; frontend 74 unit and 25
  browser tests.

## 5b. NORTHFLINT rebrand (merged, PR #19)

Branding only, no functional change. Visible names (dashboard brand and
titles, OpenAPI title, CLI messages, C++ tool headers, docs) say NORTHFLINT;
the identifiers in section 1a keep the old name. The home page's browser
title now includes the product name (Next.js applies the layout's title
template only to child routes). Merged after CI passed on `a179b41`; the
post-merge run on `22c82b8` (run 46960415584) also passed: macOS 952
passed, 4 skipped; Linux 951 passed, 5 skipped; Windows agent 29 passed;
frontend 75 unit and 25 browser tests. The repository was then renamed, and
its About text and topics were updated: `cuda` was removed because no
CUDA code exists yet.

## 5c. Section 8A, Windows hardware validation (merged, PR #21; physical checks pending)

The Windows PC is not reachable from the development Mac (no remote access
by design), so 8A prepared the physical validation and fixed defects found
in review.

Implemented and verified in CI (on PR head `5fa7c0d`, run 46968722598):
- `df54032`: undecodable bytes in `nvidia-smi` output raised
  `UnicodeDecodeError`, which escaped the heartbeat loop and stopped the
  agent. The output is now decoded as UTF-8 with replacement (regression
  tests, one with a real process).
- `2d46c97`: "an NORTHFLINT" wording left by the rebrand.
- `1b01e59`: `backend/tools/windows_validation.py`, a read-only tool the
  owner runs on the PC. It records observed readings, compares the agent's
  GPU parsing with `nvidia-smi`, and checks DPAPI, the lock and failure
  handling in a temporary folder. Its report holds no user-name path or
  credential.
- `5fa7c0d`: the tool also flags a venv built from the Microsoft Store
  Python (found in the pre-merge audit).
- `c468be2`: `docs/validation/WINDOWS_8A.md`, the procedure.
- CI: macOS 962 passed, 5 skipped; Linux 961 passed, 6 skipped; Windows
  runner 36 passed, 4 skipped (real DPAPI and lock, no GPU); frontend 75
  unit and 25 browser tests; C++ 4/4. Every skip runs on another platform.
  The six agent security mutants were all detected.
- Merged as `2438399` (normal merge, five commits kept). Post-merge CI on
  `2438399` (run 46972135083) passed with the same counts: macOS 962
  passed, 5 skipped; Linux 961 passed, 6 skipped; Windows runner 36 passed,
  4 skipped; frontend 75 unit and 25 browser tests; C++ 4/4.

Not yet done (pending, at the physical PC; nothing has been run there):
- Part A of the procedure: tests on the PC, the validation tool's report,
  `probe`, and comparison with `nvidia-smi` and Task Manager.
- Part B (optional): pairing, console close, Ctrl+C and Ctrl+Break,
  unexpected termination, server offline, revocation, sign-out.
- The results table in `docs/validation/WINDOWS_8A.md` stays "Pending"
  until those steps are run.

Separate maintenance task: issue #22, the deprecated ESLint 9.39.5 (dev
only, `npm audit` clean). Not part of 8A.

## 6. Known security and hardware-safety limitations

From `backend/SECURITY.md` ("Remaining threats and limitations"):
- Loopback only. HTTPS, HSTS and Secure cookies work on a loopback TLS
  listener, but LAN listening is off (steps in SECURITY.md 7C).
- PKI: the CA key is passphrase-encrypted (7D), but there is no hardware key,
  CRL or OCSP. The TLS server key is unencrypted (0600) so the server can
  start unattended; rotate it if in doubt. Revocation means a
  new CA and pairing every device again. A weak passphrase can be brute-forced
  offline if `ca.key` is stolen.
- Rate limits key on the socket address (IPv6 per /64). Devices behind one
  NAT address share a limit, and the global limits can block legitimate
  sign-in or pairing for their window.
- Any local account can trigger the emergency stop (deliberate); everything
  else a command-line client changes needs the local operator token.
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

The owner's physical run of `docs/validation/WINDOWS_8A.md` at the
Windows PC, then a results update. No later section (8B or beyond) is
approved. Outstanding, none done yet:
1. RTX 4060 Ti `probe` on the real Windows PC, compared with `nvidia-smi`.
2. Windows pairing and console-close/log-off/shutdown testing.
3. Secure LAN connectivity and TLS certificate provisioning (SECURITY.md 7B).
4. Native iPhone application.
5. Remote desktop and authorized file access.
6. Remote wake and power management for supported hardware.
7. Remote game streaming.
8. CUDA/Triton performance optimization.
9. ML-guided optimization and reproducible reports.
10. Final cross-platform testing and security review.

