"""Section 7D: who a guess counts against. The socket address only (never a
forwarding header), with an IPv6 /64 counted as one client so rotating
addresses inside it cannot reset a limit. Clients sharing one address (NAT)
share its limit, and the global limit caps every address together."""

from __future__ import annotations

import pytest

from aether_api.auth import LOGIN_FAILURES_PER_CLIENT, InvalidCredentialsError
from aether_api.database import Database
from aether_api.devices import CLAIM_FAILURES_GLOBAL, CLAIM_FAILURES_PER_CLIENT, PairingCodeInvalidError
from aether_api.network import rate_limit_key
from aether_api.rate_limit import RateLimitedError

from .account_support import OWNER, PASSWORD, Env, make_env

WRONG = "TEST_FIXTURE wrong password"
UNKNOWN_CODE = "QQQQ-QQQQ-QQQQ"


@pytest.fixture
def env(clean_test_db: Database) -> Env:
    return make_env(clean_test_db)


@pytest.mark.parametrize("host, key", [
    ("192.0.2.19", "192.0.2.19"), ("127.0.0.1", "127.0.0.1"),
    ("::ffff:192.0.2.19", "192.0.2.19"),                    # the same IPv4 client, however it is written
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"), ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),
    ("fe80::1", "fe80::/64"), ("::1", "::/64"),
    ("testclient", "testclient"), ("", "unknown"), (None, "unknown")])
def test_rate_limit_key(host: str | None, key: str) -> None:
    assert rate_limit_key(host) == key


def _fail_logins(env: Env, client: str, times: int) -> None:
    for _ in range(times):
        with pytest.raises(InvalidCredentialsError):
            env.auth.login(OWNER, WRONG, client)


def test_rotating_ipv6_addresses_within_a_64_does_not_reset_the_limit(env: Env) -> None:
    for i in range(LOGIN_FAILURES_PER_CLIENT):
        _fail_logins(env, f"2001:db8:0:7::{i + 1:x}", 1)
    with pytest.raises(RateLimitedError):                    # even the right password, from a new address
        env.auth.login(OWNER, PASSWORD, "2001:db8:0:7:dead:beef:0:1")
    _fail_logins(env, "2001:db8:0:8::1", 1)                  # another /64 is another client


def test_clients_sharing_one_address_share_its_limit_but_not_others(env: Env) -> None:
    # Behind NAT every device has the router's address: a guessing device
    # also blocks its neighbours (by design: they cannot be told apart
    # safely), but never a client at another address.
    _fail_logins(env, "192.0.2.19", LOGIN_FAILURES_PER_CLIENT)
    with pytest.raises(RateLimitedError):
        env.auth.login(OWNER, PASSWORD, "192.0.2.19")
    assert env.auth.login(OWNER, PASSWORD, "192.0.2.20").info.username == OWNER


def test_a_success_from_a_shared_address_does_not_lift_the_global_limit(env: Env) -> None:
    for i in range(CLAIM_FAILURES_GLOBAL):                   # many addresses, each under its own limit
        with pytest.raises(PairingCodeInvalidError):
            env.devices.claim(UNKNOWN_CODE, f"192.0.2.{i + 1}")
    with pytest.raises(RateLimitedError):
        env.devices.claim(UNKNOWN_CODE, "198.51.100.7")      # a fresh address is still refused


def test_pairing_claims_are_limited_per_64_too(env: Env) -> None:
    for i in range(CLAIM_FAILURES_PER_CLIENT):
        with pytest.raises(PairingCodeInvalidError):
            env.devices.claim(UNKNOWN_CODE, f"2001:db8:0:9::{i + 1:x}")
    with pytest.raises(RateLimitedError):
        env.devices.claim(UNKNOWN_CODE, "2001:db8:0:9::ffff")


def test_the_grouped_limit_survives_a_restart(env: Env, clean_test_db: Database) -> None:
    _fail_logins(env, "2001:db8:0:a::1", LOGIN_FAILURES_PER_CLIENT)
    restarted = make_env(clean_test_db, create_owner=False)    # fresh services, same database
    restarted.clock.now = env.clock.now
    with pytest.raises(RateLimitedError):
        restarted.auth.login(OWNER, PASSWORD, "2001:db8:0:a::2")
