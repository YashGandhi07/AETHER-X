"""A private certificate authority for one owner's AETHER X server.

    python -m tools.pki create-ca ~/aether-pki
    python -m tools.pki issue-server ~/aether-pki --ip 192.168.1.20 [--dns mac.local] [--days 90]
    python -m tools.pki issue-server ~/aether-pki --ip 192.168.1.20 --replace     # rotation
    python -m tools.pki inspect ~/aether-pki/server.crt

The CA key signs server certificates and nothing else; keep its folder
offline or at least outside the repository (the tool refuses a folder
inside a Git repository). Agents get only ``ca.crt`` and check its
fingerprint, printed by ``create-ca`` and ``inspect``, when pairing.

Server certificates last at most 397 days (90 by default) and can be
replaced at any time with ``--replace``; agents keep working because they
trust the CA, not the certificate. A new CA means pairing every device
again, which is the revocation path if the CA key is ever in doubt.
Private keys are written with mode 0600 in a 0700 folder.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import ipaddress
import os
import secrets
import sys
from pathlib import Path
from typing import Optional, Sequence

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_DAYS = 3 * 365
DEFAULT_SERVER_DAYS = 90
MAX_SERVER_DAYS = 397                 # the CA/Browser Forum ceiling


class PkiError(Exception):
    """Refused (message is safe to show)."""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _prepare_folder(folder: Path) -> Path:
    """The folder actually used, checked and created owner-only.

    ``~`` is expanded and symlinks and ``..`` resolved first, so the Git check
    sees the real location and every file is written exactly there."""
    resolved = folder.expanduser().resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise PkiError(f"{folder} is inside a Git repository ({parent}); keep keys outside it.")
    if resolved.exists() and not resolved.is_dir():
        raise PkiError(f"{folder} is not a folder.")
    try:
        resolved.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(resolved, 0o700)
    except OSError as exc:
        raise PkiError(f"Cannot use {folder}: {exc.strerror}.") from None
    return resolved


def _refuse_existing(*paths: Path) -> None:
    # lexists: a dangling symlink counts too, so nothing is ever written through one.
    for path in paths:
        if os.path.lexists(path):
            raise PkiError(f"{path} already exists; nothing was overwritten.")


def _write(path: Path, data: bytes, mode: int) -> None:
    """Write via a new temporary file in the same folder, then rename over
    ``path``: never through a symlink, never a partly written file."""
    temp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(temp, flags, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, path)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise PkiError(f"Cannot write {path}: {exc.strerror}.") from None


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def fingerprint(cert: x509.Certificate) -> str:
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def create_ca(folder: Path, name: str = "AETHER X private CA") -> Path:
    folder = _prepare_folder(folder)
    if any(os.path.lexists(folder / name) for name in ("ca.key", "ca.crt")):
        raise PkiError(f"{folder} already holds a CA; nothing was overwritten.")
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(_now() - dt.timedelta(minutes=5))
            .not_valid_after(_now() + dt.timedelta(days=CA_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                         crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
            .sign(key, hashes.SHA256()))
    _write(folder / "ca.key", _key_pem(key), 0o600)
    _write(folder / "ca.crt", cert.public_bytes(serialization.Encoding.PEM), 0o644)
    return folder / "ca.crt"


def issue_server(folder: Path, ips: Sequence[str], dns: Sequence[str] = (), days: int = DEFAULT_SERVER_DAYS,
                 replace: bool = False) -> Path:
    if not 1 <= days <= MAX_SERVER_DAYS:
        raise PkiError(f"A server certificate may last 1-{MAX_SERVER_DAYS} days.")
    if not ips:
        raise PkiError("Name at least one IP address (--ip) the server will listen on.")
    try:
        addresses = [ipaddress.ip_address(ip) for ip in ips]
    except ValueError as exc:
        raise PkiError(str(exc)) from None
    if any(a.is_unspecified or a.is_multicast for a in addresses):
        raise PkiError("0.0.0.0, :: and multicast addresses cannot name a server.")
    folder = _prepare_folder(folder)
    if not replace:
        _refuse_existing(folder / "server.key", folder / "server.crt")    # both checked before either is written
    try:
        ca_key = serialization.load_pem_private_key((folder / "ca.key").read_bytes(), password=None)
        ca_cert = x509.load_pem_x509_certificate((folder / "ca.crt").read_bytes())
    except (OSError, ValueError):
        raise PkiError(f"No usable CA in {folder}; run create-ca first.") from None
    if not isinstance(ca_key, ec.EllipticCurvePrivateKey):
        raise PkiError("The CA key is not an EC key made by this tool.")
    names: list[x509.GeneralName] = [x509.IPAddress(a) for a in addresses] + [x509.DNSName(d) for d in dns]
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(addresses[0]))]))
            .issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_now() - dt.timedelta(minutes=5))
            .not_valid_after(min(_now() + dt.timedelta(days=days), ca_cert.not_valid_after_utc))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName(names), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write(folder / "server.key", _key_pem(key), 0o600)
    _write(folder / "server.crt", cert.public_bytes(serialization.Encoding.PEM), 0o644)
    return folder / "server.crt"


def describe(cert_file: Path) -> str:
    try:
        cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
    except (OSError, ValueError):
        raise PkiError(f"Cannot read a PEM certificate from {cert_file}.") from None
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        listed = [str(n.value) for n in names]
    except x509.ExtensionNotFound:
        listed = []
    days_left = (cert.not_valid_after_utc - _now()).days
    return (f"subject: {cert.subject.rfc4514_string()}\nissuer: {cert.issuer.rfc4514_string()}\n"
            f"names: {', '.join(listed) or 'none'}\n"
            f"valid until: {cert.not_valid_after_utc:%Y-%m-%d} ({days_left} days left)\n"
            f"sha256 fingerprint: {fingerprint(cert)}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.pki", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    ca = commands.add_parser("create-ca")
    ca.add_argument("folder", type=Path)
    server = commands.add_parser("issue-server")
    server.add_argument("folder", type=Path)
    server.add_argument("--ip", action="append", default=[])
    server.add_argument("--dns", action="append", default=[])
    server.add_argument("--days", type=int, default=DEFAULT_SERVER_DAYS)
    server.add_argument("--replace", action="store_true", help="rotate: replace the existing server certificate")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("certificate", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "create-ca":
            print(describe(create_ca(args.folder)))
        elif args.command == "issue-server":
            print(describe(issue_server(args.folder, args.ip, args.dns, args.days, args.replace)))
        else:
            print(describe(args.certificate))
    except PkiError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
