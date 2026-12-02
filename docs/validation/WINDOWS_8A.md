# Section 8A: Windows PC and RTX 4060 Ti validation

**Status: physical checks pending.** Nothing below has been run on the real
Windows PC yet. The automated and simulated results in section 5 come from
GitHub's Windows runner (no GPU) and from macOS; they are not physical results.

This procedure checks the NORTHFLINT desktop agent on the owner's Windows PC
with an NVIDIA RTX 4060 Ti. It only reads hardware. The owner runs every
step at the PC; nothing here connects to the PC remotely.

## 1. Safety rules

- Read-only: the agent and the validation tool only run `nvidia-smi
  --query-gpu=...` (a fixed, read-only query), the registry CPU name and
  standard OS counters.
- No GPU stress tests or benchmarks, no overclocking, BIOS, power, voltage or
  clock changes, no driver installs or removals.
- No firewall or network changes. Everything stays on loopback (`127.0.0.1`);
  LAN and internet access stay disabled.
- Log-off and shutdown checks (B11) are optional and done by the owner at a
  convenient time. Nobody triggers them remotely.
- Do not paste credentials, pairing codes or the contents of the agent folder
  into reports, issues or chats.

## 2. Prerequisites

- Windows 11 (record the build), the NVIDIA driver already installed (do not
  update it for this test; record the version the tool reports).
- Python 3.14 from python.org. Do not use the Microsoft Store Python: it
  redirects `%LOCALAPPDATA%`, where the agent stores its credential. The tool
  flags it.
- A copy of the repository at `main` (clone it, or copy it over by USB).

```powershell
cd backend
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

## 3. Part A: checks without a server (about 10 minutes)

| Step | Command or action | Expected |
|---|---|---|
| A1 | `.venv\Scripts\python -m pytest -rs tests\test_agent_windows.py tests\test_windows_validation.py` | All pass; the only skips are the POSIX shell-script tests and the non-Windows labelling test |
| A2 | `.venv\Scripts\python -m tools.windows_validation --out 8a-report.json` | Exit code 0; `source` is "observed on this computer" |
| A3 | `.venv\Scripts\python -m aether_agent probe` | `"os_family": "windows"`, the CPU's marketing name, one GPU entry |
| A4 | `nvidia-smi` (plain, read-only) next to the `probe` output | Same GPU name; total memory 8 GB or 16 GB (both 4060 Ti variants exist) |
| A5 | Task Manager > Performance next to `hardware` and `gpus` in the report | CPU name, cores and logical processors, memory size match; GPU load, temperature and memory use are close (they change second to second) |

The tool checks, on the PC itself:

- `hardware`: Windows, CPU name, counts and memory read through the agent's own code.
- `live_reading`: CPU, memory and uptime read, and how long one reading takes (it must stay under 6.5 s).
- `gpu_query` and `gpu_agent_matches_driver`: the driver answers the read-only query within the 5 s timeout, and the agent's GPU names and total memory match the driver's own output. The driver version is recorded.
- `gpu_missing_driver` and `gpu_failing_driver`: a missing driver executable, and a real process that fails the query, both give "no GPU" without an error.
- `credential_dpapi`: a synthetic credential stored with DPAPI in a temporary folder reads back and is not stored in plain text.
- `instance_lock`: a second agent is refused, and the lock is released on exit.
- `existing_pairing`: whether a credential exists. The file is not read and its path is not recorded.

The report holds no user names, credentials or hardware serial numbers. Still
read it before sharing.

## 4. Part B: pairing and lifecycle on the same PC (optional, about 45 minutes)

The agent talks only to a server on the same computer, so Part B needs
PostgreSQL, the API and the dashboard set up on the Windows PC as described in
`backend/README.md`. Skip Part B if that setup is not wanted yet. Part A
alone covers the hardware readings.

| Step | Action | Expected |
|---|---|---|
| B1 | Create a pairing code on the Devices page; `python -m aether_agent pair`; enter the confirmation code | "Approved"; the device shows as Windows |
| B2 | `python -m aether_agent run` for 2 minutes | Online; CPU, memory and GPU readings on the Devices page match Task Manager |
| B3 | Ctrl+C | "Stopped."; the device shows offline immediately (goodbye sent) |
| B4 | `run`, then Ctrl+Break | Same as B3 |
| B5 | `run`, then close the console window | Offline within a few seconds (goodbye sent during the close grace period) |
| B6 | `run` in a second window while one is running | "Another NORTHFLINT agent is already running for this folder." |
| B7 | `run`, then end `python.exe` in Task Manager (unexpected termination) | No goodbye: stale after 90 s, offline after 10 min. Starting `run` again works (the OS released the lock) |
| B8 | `run`, stop the API for 2 minutes, then start it again | Agent logs retries with growing delays, does not crash, and reports again once the API is back |
| B9 | Revoke the device on the Devices page while `run` is active | Agent stops with "This device was revoked or is unknown to the server" |
| B10 | `python -m aether_agent status`, then `forget` | Status shows no secret; forget deletes the local credential |
| B11 | Optional, owner's choice: `run`, then sign out of Windows (later: shut down) | Offline after the next sign-in; record what the Devices page showed |

## 5. Failure scenarios and where each is covered

"CI" means GitHub's Windows runner or the macOS and Linux jobs. "Simulated"
means a test double or a stand-in process.

| Scenario | Automated or simulated coverage (passing in CI) | Physical check |
|---|---|---|
| NVIDIA driver missing | `test_a_failing_driver_query_reports_no_gpus`; tool check `gpu_missing_driver` (runs a missing path on real Windows) | Not done on purpose: no driver removal |
| No NVIDIA GPU | Windows runner has none: `gpu_driver` and `gpu_none_reported` checks | Not applicable on this PC |
| Driver query fails or times out | `test_a_failing_driver_query_reports_no_gpus` (error exit, `TimeoutExpired`, missing file); `gpu_failing_driver` | A2 records the real query time |
| Undecodable driver output | `test_undecodable_bytes_from_a_real_process_do_not_stop_the_reading` (fixed in 8A) | n/a |
| Implausible readings | `test_implausible_values_are_dropped_not_clamped` | A4, A5 |
| Invalid or foreign credential | `test_a_credential_this_user_cannot_decrypt_is_refused`, `test_a_plain_credential_is_refused_*`, `test_dpapi_round_trip_and_tampering` | A2 (`credential_dpapi`) |
| Revoked pairing | `test_revocation_stops_the_loop_without_retrying` | B9 |
| Server offline | `test_retry_after_and_the_backoff_cap_are_honoured`, `test_transport_reports_an_unreachable_server_without_details` | B8 |
| Unexpected termination, lock cleanup | `test_windows_lock_allows_one_agent_and_is_released` | B6, B7 |
| Console close, log-off, shutdown | handler registration only (CI has no interactive console) | B5, B11 |

## 6. Results

Fill this in at the PC. Leave "Pending" until a step has actually been run.

| Step | Result | Notes (observed values, no secrets) |
|---|---|---|
| Windows build, driver version, Python version | Pending | |
| A1 tests | Pending | |
| A2 validation tool | Pending | attach `8a-report.json` |
| A3 probe | Pending | |
| A4 nvidia-smi comparison | Pending | |
| A5 Task Manager comparison | Pending | |
| B1-B11 | Pending (optional) | |
