"""The API's network listener, validated before anything binds.

Loopback (127.0.0.1 or ::1) is the default and the only listener that can be
started, with or without TLS. A LAN listener can be described and checked
(``python -m aether_api.serve --check``) so its certificate and address are
known to be right in advance, but starting one is refused in this version:
``LAN_LISTENER_AVAILABLE`` turning on is the LAN step itself.

A LAN listener must be a specific private address (never 0.0.0.0 or ::,
which would listen on every network, never a public or link-local address)
and must use TLS with a certificate that names that address, is not a CA,
matches its key, and has at least MIN_DAYS_LEFT days left.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from cryptography import x509

LAN_LISTENER_AVAILABLE = False
MIN_DAYS_LEFT = 7


class ListenerError(ValueError):
    """The listener configuration is unsafe or invalid (message is safe to show)."""


@dataclass(frozen=True)
class Listener:
    host: str
    port: int
    cert_file: Optional[Path] = None
    key_file: Optional[Path] = None
    cert_expires: Optional[dt.datetime] = None

    @property
    def loopback(self) -> bool:
        return ipaddress.ip_address(self.host).is_loopback

    @property
    def tls(self) -> bool:
        return self.cert_file is not None


def check_listener(host: str, port: int, cert_file: Optional[Path] = None, key_file: Optional[Path] = None,
                   *, now: Optional[dt.datetime] = None) -> Listener:
    try:
        address = ipaddress.ip_address(host)     # IP literals only: a name could resolve anywhere
    except ValueError:
        raise ListenerError(f"Listen on an IP address, not {host!r}.") from None
    if not 1 <= port <= 65535:
        raise ListenerError(f"Port {port} is out of range.")
    if (cert_file is None) != (key_file is None):
        raise ListenerError("TLS needs both a certificate and its key.")
    if not address.is_loopback:
        if address.is_unspecified:
            raise ListenerError(f"{host} would listen on every network; name one private address instead.")
        if not address.is_private or address.is_link_local or address.is_multicast or address.is_reserved:
            raise ListenerError(f"{host} is not a private LAN address.")
        if cert_file is None:
            raise ListenerError("A LAN listener requires TLS (--tls-cert and --tls-key).")
    expires = None
    if cert_file is not None and key_file is not None:
        expires = _check_certificate(cert_file, key_file, address, now or dt.datetime.now(dt.timezone.utc))
    return Listener(str(address), port, cert_file, key_file, expires)


def require_startable(listener: Listener) -> None:
    if not listener.loopback and not LAN_LISTENER_AVAILABLE:
        raise ListenerError("LAN listening is prepared but not enabled in this version; "
                            "see SECURITY.md, Section 7C. Only 127.0.0.1 and ::1 can be started.")


def uvicorn_options(listener: Listener) -> dict[str, Any]:
    """Uvicorn settings that match NORTHFLINT's assumptions: the socket address
    is the client (no proxy headers) and the server does not name itself."""
    options: dict[str, Any] = {"host": listener.host, "port": listener.port, "proxy_headers": False,
                               "forwarded_allow_ips": "", "server_header": False}
    if listener.tls:
        options.update(ssl_certfile=str(listener.cert_file), ssl_keyfile=str(listener.key_file))
    return options


def _check_certificate(cert_file: Path, key_file: Path, address: Any, now: dt.datetime) -> dt.datetime:
    try:
        certificate = x509.load_pem_x509_certificate(cert_file.read_bytes())
    except (OSError, ValueError):
        raise ListenerError(f"Cannot read a PEM certificate from {cert_file}.") from None
    if now < certificate.not_valid_before_utc:
        raise ListenerError(f"{cert_file} is not valid until {certificate.not_valid_before_utc:%Y-%m-%d}.")
    days_left = (certificate.not_valid_after_utc - now).days
    if days_left < MIN_DAYS_LEFT:
        raise ListenerError(f"{cert_file} expires in {max(days_left, 0)} days; issue a new certificate "
                            f"(at least {MIN_DAYS_LEFT} days must remain).")
    try:
        constraints = certificate.extensions.get_extension_for_class(x509.BasicConstraints).value
        is_ca = constraints.ca
    except x509.ExtensionNotFound:
        is_ca = False
    if is_ca:
        raise ListenerError(f"{cert_file} is a CA certificate; the server needs its own certificate.")
    try:
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        addresses = names.get_values_for_type(x509.IPAddress)
    except x509.ExtensionNotFound:
        addresses = []
    if address not in addresses and not (address.is_loopback and "localhost" in _dns_names(certificate)):
        raise ListenerError(f"{cert_file} does not name {address}; agents would refuse it.")
    if os.name == "posix" and key_file.exists() and key_file.stat().st_mode & 0o077:
        raise ListenerError(f"{key_file} is readable by other users; run 'chmod 600' on it.")
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert_file, key_file)
    except (OSError, ssl.SSLError):
        raise ListenerError(f"{key_file} is not the key for {cert_file}.") from None
    return certificate.not_valid_after_utc


def _dns_names(certificate: x509.Certificate) -> list[str]:
    try:
        return certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value \
            .get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        return []
