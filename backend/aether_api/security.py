"""Credential primitives. No custom cryptography: everything here delegates to
maintained implementations.

* Passwords: Argon2id through ``argon2-cffi`` (the reference C library), with
  its RFC 9106 "low memory" profile. Hashes carry their own parameters, so
  ``needs_rehash`` can upgrade old hashes after a successful login.
* Bearer secrets (session tokens, CSRF tokens, device credentials, pairing
  codes): ``secrets`` (the OS CSPRNG). Only their SHA-256 digests are stored;
  a 256-bit random secret does not need a slow hash, and a digest lets the
  database look a token up by an indexed equality match.
* Comparisons of secrets use ``hmac.compare_digest`` (constant time).

Nothing in this module logs or returns a secret except to its creator.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import unicodedata

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.profiles import RFC_9106_LOW_MEMORY

TOKEN_BYTES = 32                      # 256-bit session, CSRF and device secrets
PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 256             # bounds the hashing work an attacker can request
USERNAME_PATTERN = r"^[a-z][a-z0-9_.-]{2,31}$"

# Crockford-style base32 without I, L, O, U: unambiguous when read aloud or typed.
_CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
PAIRING_CODE_LENGTH = 12              # 60 bits; single use, expires in minutes, rate limited
CONFIRMATION_CODE_DIGITS = 6

_hasher = PasswordHasher.from_parameters(RFC_9106_LOW_MEMORY)
# Verified against when the username is wrong or no owner exists, so a failed
# login costs the same time whether or not the account exists.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(TOKEN_BYTES))


class PasswordPolicyError(ValueError):
    """The proposed password does not meet the policy (message is safe to show)."""


def new_token() -> str:
    """A URL-safe random secret with 256 bits of entropy."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def digest(secret: str) -> bytes:
    """SHA-256 of a high-entropy secret, for storage and indexed lookup."""
    return hashlib.sha256(secret.encode("utf-8")).digest()


def digests_match(secret: str, stored: bytes | None) -> bool:
    if stored is None:
        return False
    return hmac.compare_digest(digest(secret), stored)


def new_pairing_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(PAIRING_CODE_LENGTH))


def normalize_pairing_code(code: str) -> str:
    """Accepts the code as people type it: any case, spaces and dashes ignored."""
    return code.replace("-", "").replace(" ", "").upper()


def format_pairing_code(code: str) -> str:
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def new_confirmation_code() -> str:
    return f"{secrets.randbelow(10 ** CONFIRMATION_CODE_DIGITS):0{CONFIRMATION_CODE_DIGITS}d}"


def normalize_password(password: str) -> str:
    # NFC so the same password typed on different keyboards/OSes hashes the same.
    return unicodedata.normalize("NFC", password)


def check_password_policy(password: str, username: str) -> None:
    """Raises PasswordPolicyError with a message that never repeats the password."""
    password = normalize_password(password)
    if len(password) < PASSWORD_MIN_LENGTH:
        raise PasswordPolicyError(f"Use at least {PASSWORD_MIN_LENGTH} characters.")
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordPolicyError(f"Use at most {PASSWORD_MAX_LENGTH} characters.")
    if not password.strip() or len(set(password)) < 4:
        raise PasswordPolicyError("Use a less repetitive password.")
    if username and username.lower() in password.lower():
        raise PasswordPolicyError("The password must not contain the username.")


def hash_password(password: str) -> str:
    return _hasher.hash(normalize_password(password))


def verify_password(stored_hash: str | None, password: str) -> bool:
    """Constant-work check: also hashes when there is no stored hash."""
    candidate = normalize_password(password)
    if len(candidate) > PASSWORD_MAX_LENGTH:
        candidate = candidate[:PASSWORD_MAX_LENGTH]  # still spend the work; cannot match a stored hash
        stored_hash = None
    try:
        return _hasher.verify(stored_hash or _DUMMY_HASH, candidate) and stored_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(stored_hash: str) -> bool:
    return _hasher.check_needs_rehash(stored_hash)
