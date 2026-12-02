"""TLS settings for talking to an NORTHFLINT server over HTTPS.

The agent trusts exactly one certificate authority: the one whose
certificate the owner gives it with ``--tls-ca-file``, normally a private CA
for the owner's own server. The system trust store is never used, so a
certificate any public CA would sign for the same name is still refused.
The server's certificate must chain to that CA, be within its validity
period and name the host the agent connects to; anything else fails the
handshake before a credential is sent.

The CA's fingerprint is saved with the credential at pairing, so the
credential is never sent to a server vouched for by a different CA, even if
the CA file is later replaced.
"""

from __future__ import annotations

import hashlib
import re
import ssl
from pathlib import Path

MAX_CA_FILE_BYTES = 64 * 1024
_PEM_CERT = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL)


class TlsConfigError(ValueError):
    """The CA file is missing or unusable (message is safe to show)."""


def _read_ca_pem(ca_file: Path) -> str:
    try:
        if ca_file.stat().st_size > MAX_CA_FILE_BYTES:
            raise TlsConfigError(f"{ca_file} is too large to be a CA certificate.")
        text = ca_file.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        raise TlsConfigError(f"Cannot read the CA certificate {ca_file}.") from None
    certificates = _PEM_CERT.findall(text)
    if len(certificates) != 1:
        raise TlsConfigError(f"{ca_file} must contain exactly one PEM certificate (found {len(certificates)}).")
    return certificates[0]


def ca_fingerprint(ca_file: Path) -> str:
    """SHA-256 of the CA certificate (DER), as lowercase hex."""
    try:
        der = ssl.PEM_cert_to_DER_cert(_read_ca_pem(ca_file))
    except ValueError:
        raise TlsConfigError(f"{ca_file} is not a valid PEM certificate.") from None
    return hashlib.sha256(der).hexdigest()


def client_context(ca_file: Path) -> ssl.SSLContext:
    """A client context that trusts only ``ca_file`` and checks the host name."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)          # verifies certificates and host names
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_verify_locations(cadata=_read_ca_pem(ca_file))
    except ssl.SSLError:
        raise TlsConfigError(f"{ca_file} is not a usable CA certificate.") from None
    return context
