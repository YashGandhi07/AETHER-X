# Accounts, devices and actions: design, threat model and recovery

Section 5 of NORTHFLINT: owner authentication (5.1), device pairing (5.2) and the
authorized action framework (5.3). Everything here runs on `127.0.0.1` only.

## Set up the owner account

There is no default account or password. Create the single owner once, in a
terminal on this machine. The command asks for the password twice without
echo; it refuses to run without a terminal and has no option to pass the
password as an argument or through a pipe:

```bash
cd backend
.venv/bin/alembic upgrade head                                   # tables from migrations 0003 and 0004
.venv/bin/python -m aether_api.manage create-owner --username <name>
.venv/bin/python -m aether_api.manage status
```

Then sign in on the dashboard (`/login`). Passwords need at least 12 characters,
must not contain the username and must not be trivially repetitive.

## Trust boundaries

| Caller | How it is identified | What it may do |
|---|---|---|
| Anything not on this machine | refused (`403 local_only`) | nothing |
| A web page on another origin | refused (`403 origin_not_allowed`) | nothing |
| A browser on the dashboard origin, signed out | `Origin` header, no session | read the existing telemetry, benchmark and system endpoints |
| The signed-in owner (browser) | HttpOnly session cookie + `X-CSRF-Token` on writes | everything below, plus the emergency stop and resume |
| A local command-line client (no `Origin`) | loopback address; writes also need `X-AETHER-Local-Token` (7D) | read the local endpoints and use the emergency stop; with the token, run benchmarks and record or resume telemetry; **not** accounts, devices or actions without a session |
| A paired device's agent | `Authorization: Bearer aetherdev_…` | report in (heartbeat), take approved actions for itself, report their outcome |
| A device that is pending or revoked | credential refused | nothing |

Why local command-line writes need a token but no sign-in: a process running
as the owner can already read the owner-only token file, while other
accounts on the same computer can reach 127.0.0.1 but cannot. The emergency
stop needs neither, so stopping never depends on credentials.

## 5.1 Authentication

* **Password**: Argon2id (`argon2-cffi`, RFC 9106 low-memory profile: 64 MiB,
  t=3, p=4, about 18 ms here). Hashes are upgraded on login if the parameters
  change. Unknown usernames cost the same work, so timing does not reveal them.
* **Sessions**: a 256-bit random token in an `HttpOnly; SameSite=Strict;
  Path=/api/v1/` cookie (add `Secure` with `AETHER_SESSION_COOKIE_SECURE=1`
  whenever the API is served over HTTPS). Only the token's SHA-256 digest is
  stored. A session ends 2 h after its last use (`AETHER_SESSION_IDLE_TIMEOUT_S`),
  12 h after sign-in (`AETHER_SESSION_MAX_AGE_S`), on logout, on "sign out
  everywhere", on a password reset, or when more than 10 are active.
* **CSRF**: every state-changing request with a session needs `X-CSRF-Token`
  (an HMAC of the session token). The token is handed out only in exchange
  for the password: in the sign-in response and by `POST /auth/unlock`. No
  read returns it. The dashboard keeps it in page memory only (never storage),
  so after a reload it can read but asks for the password once before a
  change. A script on the dashboard's own origin (for example another app
  later served on `127.0.0.1:3000` while you are signed in) has the cookie
  but cannot obtain the token, so it cannot change anything. The custom
  header also forces a CORS preflight, and the cookie is `SameSite=Strict`.
  Logout needs no token (it only gives up access) so a reloaded tab can sign
  out; it is still refused from other origins.
* **Brute force**: every password guess (sign-in, unlock, approvals) reserves
  a slot before it is checked: 5 per client and 50 overall per 15 minutes,
  then `429` with `Retry-After`. Pairing codes: 10 per client and 30 overall
  per 10 minutes. Reservations live in PostgreSQL (`rate_limit_attempts`,
  migration 0004) under an advisory lock, so the limits are exact under
  parallel requests, survive restarts and are shared by processes. A
  successful attempt releases its slot; rows older than a day are pruned.
  The table holds only the scope, `client:<address>` or `global`, and a time.
* **Errors**: wrong username and wrong password give the same response.
  Validation errors never echo input. Passwords, tokens and codes are never
  logged or stored in the audit log (enforced in `audit.record`).

## 5.2 Device identity and pairing

1. The owner creates a pairing on the Devices page. The 12-character code
   (60 bits) is shown once, works once and expires after 10 minutes.
2. The device's agent sends the code to `POST /devices/pair/claim`. The code is
   consumed under a row lock, so a replay (even a concurrent one) fails. The
   device receives its credential and a 6-digit confirmation code to display.
   The credential does not work yet (`pending`).
3. The owner types the code shown on the device. Five wrong entries reject the
   pairing; it must be approved within 10 minutes of the claim. Only then does
   the device become `paired`.

Wrong pairing codes are rate limited (10 per client, 30 overall, per 10
minutes). Device ids are random UUIDs; no hardware identifier is stored.
Credentials are stored as SHA-256 digests and destroyed on rejection, expiry
and revocation, so a revoked credential can never work again.

**Status**: `registration` (pending, paired, revoked) is stored. `status`
`online` means an authenticated contact in the last 90 s; `offline` means
there was none, and says nothing about whether the device is powered on.
What a device reports about itself is shown as reported, with its time, and
never as verified.

The desktop agent (`aether_agent`, see the backend README) is the device
side. Its credential is a `0600` file in a `0700` per-user folder outside any
repository. On Windows, where those permission bits do nothing, the file is
in `%LOCALAPPDATA%` and the credential inside it is encrypted with DPAPI for
the current Windows user, so another account, or a copy of the file on
another computer, cannot use it; an unencrypted credential is refused there.
The agent never prints or logs it, follows no redirects and ignores
proxy settings, so the credential only goes to the configured server, which
must be on this machine for now. Before any request that carries the
credential (heartbeats and the approval wait), the agent checks that the
configured server is exactly the one that issued it (scheme, host spelling
and port), so a mistyped `--server` can never receive it.

**Heartbeat protocol**: each message carries a strictly increasing sequence
number (replays and reordering get `409 message_replayed`) and a send time
within 2 minutes of the server's clock (`400 message_expired`). Heartbeats
are limited to one per 10 s per device; the reported OS must match the
paired platform; request bodies are capped at 64 KiB for the whole API. The
server stores what the agent reports as "reported, not verified" and shows
no capability the agent did not report. GPU readings are accepted only for
NVIDIA, with bounded values, at most 8 GPUs, and only together with the
`telemetry.gpu` capability. The agent reads them with a fixed, read-only
`nvidia-smi` query from the driver's install folder, never from `PATH`.

## 5.3 Authorized actions

* **Allowlist** (`aether_api/actions.py`, also a database CHECK):
  `device.ping`, `telemetry.report` and `monitoring.pause` (sensitive). Each
  has a strict payload and result model. Power, remote desktop and the like
  are listed as unavailable and cannot be requested. Nothing accepts a
  command string.
* **Lifecycle**: requested → approved (not sensitive) or awaiting approval
  (sensitive) → running → succeeded or failed; rejected, cancelled and expired
  where they apply. Every transition goes through one validated table.
* **Approval**: a sensitive action needs the owner to re-enter the password
  in a separate request. Requesting never approves.
* **Idempotency**: `Idempotency-Key` is required. Repeating it returns the
  original action; reusing it for a different request is refused (409). A
  unique constraint enforces this even under concurrency.
* **Exactly-once hand-off**: devices take work with `FOR UPDATE SKIP LOCKED`,
  only their own, and only from `approved`.
* **Cancellation and failure**: actions can be cancelled only before they
  start. Running actions that do not report within 5 minutes fail
  (`timed_out`) and are never retried automatically. Unstarted actions expire
  after 15 minutes. Revoking a device cancels its unstarted actions and fails
  its running one.
* **Bounds**: at most 20 unfinished actions per device, 4 KiB payloads and
  16 KiB results.
* **Audit**: requests, approvals (including denied ones), starts, outcomes,
  expiries, pairings, revocations and sign-ins are written to `audit_events`
  in the same transaction as the change. A trigger rejects UPDATE and DELETE.

The dashboard's Actions page is read-only. Requesting, approving, rejecting
and cancelling are available through the API only.

## 7B Cross-device communication (foundation; not enabled)

Nothing listens beyond 127.0.0.1 yet. This section is the design the
current code prepares for, and what it already enforces.

**Trust boundaries once devices talk across a network**

| Party | Trusts | Is trusted for |
|---|---|---|
| Server (this Mac) | its own TLS key; nothing a client claims about its address | owner sessions, device credentials, pairing decisions |
| Registered computer agent | one CA certificate the owner gave it, pinned at pairing | its own hardware reports; never runs what the server sends |
| Owner's browser / future iPhone client | the server's certificate (system trust or an installed private CA) | nothing beyond its session; every write still needs CSRF |
| The network in between | nothing | nothing; every byte is inside TLS |

**What the agent already enforces (tested on loopback)**

* `https` servers need `--tls-ca-file`. That CA is the only trust anchor:
  the system trust store is never used. The certificate must chain to it,
  be within its validity period and name the host the agent connects to,
  with TLS 1.2 or newer. Any failure ends the handshake before a request,
  so neither a pairing code nor a credential is sent.
* The CA's SHA-256 fingerprint is saved with the credential at pairing. The
  credential is never sent to a server vouched for by another CA, even at
  the same address. The address check (exact scheme, host and port) still
  applies, so switching a paired device from http to https means pairing
  again. That is deliberate: it is a new trust decision.
* Pairing stays owner-approved with a confirmation code. Heartbeats keep
  their sequence numbers, freshness window, rate limit and revocation
  (401 stops the agent). Requests time out, failures back off up to
  `max_backoff_s`, and stopping ends any wait.
* The server refuses `Forwarded`, `X-Forwarded-*` and `X-Real-IP` with
  `400 proxy_headers_not_accepted`. Uvicorn otherwise rewrites the client
  address from `X-Forwarded-For` on loopback connections, which would let
  a request relayed by any local proxy pass the local-only checks.

**Certificate lifecycle (design for the LAN step)**

* *Provisioning:* the owner creates a private CA offline, keeps its key off
  the server, and issues the server a certificate for its LAN name and
  address. Agents receive only the CA certificate, copied by the owner, and
  check its fingerprint at pairing time.
* *Rotation:* server certificates are short-lived (90 days or less) and can
  be replaced at any time by the same CA without touching agents. Replacing
  the CA means re-pairing each device, by design.
* *Expiry and revocation:* an expired or wrongly named certificate is
  refused (tested). A compromised server key is handled by issuing a new
  certificate and, if the CA key is in doubt, a new CA plus re-pairing; no
  CRL/OCSP is planned for a single-owner private CA. A compromised device is
  revoked on the Devices page as today.

## 7C LAN readiness (prepared; not enabled)

**One network policy for the whole app** (`aether_api/network.py`). Every
request from a non-loopback address gets `403 local_only` before any route
runs. Before 7C, `/health`, `/system` (hardware details) and the API docs
had no loopback check of their own and relied only on the server being
bound to 127.0.0.1; an accidental `--host 0.0.0.0` would have exposed them.
The route-level checks stay as a second layer and are tested on their own.

| Endpoints | Policy |
|---|---|
| `POST /devices/pair/claim`, `/devices/self/heartbeat`, `/devices/self/goodbye` | the only ones a later LAN step may open, to agents, over HTTPS only (`REMOTE_AGENT_ENDPOINTS`) |
| everything else: owner and session routes, dashboard data, telemetry, benchmarks, actions (including the device action channel), health, system, docs | loopback only, permanently in this design |

`REMOTE_AGENTS_AVAILABLE` is `False`. Tests show that turning it on would
still refuse plain HTTP, other endpoints and other methods.

**Listener** (`aether_api/listener.py`, `python -m aether_api.serve`):
- Only IP literals are accepted. Loopback can be started, with or without TLS.
- `0.0.0.0` and `::` (every network) are refused, as are public, link-local
  and multicast addresses.
- A private LAN address needs TLS with a certificate that names that
  address, is not a CA, matches its key (key mode 0600), and has at least
  7 days left.
- `--check` validates such a listener, but starting it is refused
  (`LAN_LISTENER_AVAILABLE = False`).
- Uvicorn runs with proxy headers off, no forwarded-IP trust and no
  `Server` header.

**Certificates** (`python -m tools.pki`):
- Creates a private EC P-256 CA, kept outside any Git repository (refused
  otherwise), with keys mode 0600 in a 0700 folder.
- Issues server certificates for named IPs and DNS names: 90 days by
  default, 397 at most, server-auth only.
- `inspect` shows the expiry and the SHA-256 fingerprint the agent pins.
- Rotation is `issue-server --replace`. Agents keep working because they
  trust the CA, which is tested end to end. A replaced CA means re-pairing:
  that is the revocation path for a compromised CA. A compromised device
  is revoked on the Devices page.

**HTTPS-only browser protections:** responses over HTTPS carry
`Strict-Transport-Security: max-age=31536000`, and the session cookie is
`Secure` whenever the request came over HTTPS (or
`AETHER_SESSION_COOKIE_SECURE=1`). CSRF rules are unchanged.

**Rate limits:** stored in PostgreSQL, so they survive restarts (tested).
They are keyed by the socket address, and forwarding headers are refused
with 400, so a limited client cannot reset its identity (tested).

**Still required before any LAN exposure:**
1. Deciding to turn on `LAN_LISTENER_AVAILABLE` and
   `REMOTE_AGENTS_AVAILABLE`, and adjusting the device routes' own
   loopback checks for exactly the three allowlisted endpoints.
2. The agent's config accepting a non-loopback https server with a CA.
   Every non-loopback address is still refused.
3. CORS origins and dashboard access for a real HTTPS host, if the owner
   dashboard is ever served beyond loopback (not planned in 7C).
4. A real test across the LAN with the Windows PC.
5. Any firewall or router change stays the owner's explicit act; NORTHFLINT
   makes none.

## 7D Network hardening (before any LAN step)

**Local operator token** (`aether_api/local_token.py`). Loopback does not
identify the owner, since every account on the computer can reach
127.0.0.1. Command-line writes (benchmark runs, telemetry recording and
resume) therefore need the token from an owner-only file
(`X-AETHER-Local-Token`). The server creates the file at startup and will
not start if the file is readable by others, sits in a folder others can
write to, belongs to another user or is a link. Reads stay open on loopback.
The emergency stop is the only exemption (`TOKEN_EXEMPT`, tested against
the route table), because stopping must never depend on credentials.
Browsers keep using the owner session and CSRF token. Remote clients get
`local_only` whatever token they send.

**Rate-limit identity** (`network.rate_limit_key`). Sign-in, step-up and
pairing limits key on the socket address, never a forwarding header (these
are refused outright). An IPv6 client counts as its /64, because a host can
rotate through its /64 freely. IPv4-mapped addresses count as the IPv4
client. Limits stay in PostgreSQL and survive restarts.

**CA key encryption** (`tools/pki.py`). The CA key is PKCS#8 encrypted with
a passphrase of 12+ characters, asked at the terminal (or
`AETHER_PKI_PASSPHRASE` for scripted use). Issuing refuses a wrong or empty
passphrase, a damaged or unreadable key, an unencrypted pre-7D key and a CA
certificate that does not match the key, all before writing anything.
Rotation with a wrong passphrase leaves the current certificate in place.

Mutation testing covers the token check, its exemption list, the token
file's permission check, the /64 grouping, CA key encryption, the CA
certificate match and the passphrase length.

## Remaining threats and limitations

* **Not for remote use yet.** Everything listens on loopback only, and the
  app refuses non-loopback clients even if bound elsewhere. TLS works on
  loopback (7B) and a LAN listener can be validated (7C), but the steps
  under "Still required before any LAN exposure" are not done.
* **The PKI tool is a single-owner tool, not production PKI.** Since 7D the
  CA key is encrypted with the owner's passphrase. A weak passphrase plus a
  stolen `ca.key` can still be brute-forced offline. There is no
  hardware-backed key, CRL or OCSP.
  The only revocation is a new CA and pairing every device again. Keep the
  CA folder offline or on removable storage, never on a synced drive.
* **The TLS server key is not encrypted.** `server.key` is stored as plain
  PKCS#8, protected only by file permissions (0600 in a 0700 folder; the
  listener refuses a key others can read). The server must load it
  unattended at startup, and keeping a passphrase next to it would add
  nothing. Anyone who can read files as the owner can copy it and pose as
  the server until the certificate expires (90 days by default) or is
  rotated. Rotate with `issue-server --replace` if in doubt. Agents keep
  working, because they trust the CA.
* **Rate limits under NAT.** Limits key on the socket address (an IPv6
  /64 counts as one client). Devices sharing one address share its limit,
  so one guessing device can also block its neighbours for the window. The
  global limit caps all addresses together and can block legitimate
  pairing or sign-in for its window. Both are tested trade-offs, not
  bypasses.
* **Reads from the dashboard origin.** A script served on an allowed origin
  while you are signed in can still READ what the dashboard reads (device
  and action lists), though it can no longer change anything. Do not run
  other web apps on `127.0.0.1:3000` or `localhost:3000` while signed in.
  Sessions only work from `127.0.0.1:3000`: from `localhost:3000` the API's
  `127.0.0.1` cookie is cross-site and is not sent.
* **A global limit can lock you out**: 50 wrong passwords from anywhere in 15
  minutes also block you for the rest of that window (see Recovery). Since
  sign-in is loopback-only, only processes on this computer can do that.
* **Any local account can trigger the emergency stop.** This is deliberate.
  It can stop telemetry, but not resume it or start work.
* **Local processes and the database are inside the boundary.** Anyone who
  can run commands as you can read the local operator token. Anyone who can
  run commands as you, or connect to PostgreSQL as `aether_x_app`, can
  reset the password (`manage reset-password`) or change rows. The audit
  trigger stops UPDATE/DELETE through normal statements, but the table owner
  could drop it.
* **No second factor**, no passkeys, no account lockout notifications.
* **The agent has run on macOS only.** The Windows code is unit-tested on
  GitHub's Windows runners but has not run on a real Windows PC; Linux is
  untested. DPAPI protects the credential from other Windows users, not from
  programs running as the same user. The macOS credential is a
  permission-protected file, not the Keychain.
* **No command channel**: approved actions are queued by the server, but the
  agent never fetches or runs them (that is future, separately reviewed work).

## Recovery procedures

| Situation | What to do |
|---|---|
| Forgotten password | `.venv/bin/python -m aether_api.manage reset-password` (ends every session) |
| A session may be stolen | Settings → "Sign out everywhere", or `manage revoke-sessions` |
| A device credential may be leaked, or the device is lost | Devices → Revoke. The credential stops working immediately; pair it again if needed |
| Locked out by the sign-in rate limit | Wait 15 minutes. To clear it at once: `psql -d aether_x_dev -c "DELETE FROM rate_limit_attempts"` |
| Changes are locked after a reload | Enter your password in the "Unlock changes" form (reading works without it) |
| An action is stuck as running | It fails automatically 5 minutes after it started; it is never retried |
| Monitoring must stop now | Dashboard → Emergency stop, or `curl -X POST http://127.0.0.1:8000/api/v1/telemetry/stop` |
| Undo the Section 5 schema | `.venv/bin/alembic downgrade 0002` (drops the Section 5 tables and their data, including the audit log) |
| Forgotten username | `.venv/bin/python -m aether_api.manage status` shows whether an owner exists; `psql -d aether_x_dev -c "SELECT username FROM owner_account"` shows the name |
