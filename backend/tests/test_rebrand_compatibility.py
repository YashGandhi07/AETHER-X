"""The NORTHFLINT rename changed what people see, not what stored data and
connected clients depend on. These values predate the rename; changing any of
them would strand credentials, tokens, device ids or clients, so a future
rename must come with a migration rather than an edit here."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography import x509

from aether_agent import windows
from aether_agent.config import default_state_dir
from aether_api import database, local_token
from aether_api.config import DEFAULT_LOCAL_TOKEN_FILE, Settings
from aether_api.main import create_app
from aether_telemetry import device
from tools import pki

from .api.test_lan_readiness import PASSPHRASE


def test_the_api_presents_the_new_name() -> None:
    assert create_app(Settings()).openapi()["info"]["title"] == "NORTHFLINT API"


@pytest.mark.parametrize("value, kept", [
    (windows._ENTROPY, b"AETHER X agent credential v1"),        # DPAPI: stored credentials stay readable
    (device._APP_KEY, b"aether-x/device-id/v1"),                # device ids stay the same
    (DEFAULT_LOCAL_TOKEN_FILE, "~/.aether-x/local-api-token"),  # existing token files keep working
    (local_token.HEADER, "X-AETHER-Local-Token"),               # scripts keep working
    (database.APPLICATION_NAME, "aether-x-api"),                # database monitoring keeps matching
    (pki.PASSPHRASE_ENV, "AETHER_PKI_PASSPHRASE"),
])
def test_identifiers_that_stored_data_depends_on_are_unchanged(value: object, kept: object) -> None:
    assert value == kept


def test_the_agent_still_finds_existing_credentials() -> None:
    assert default_state_dir({"HOME": "/Users/x"}, "darwin").name == "AETHER X Agent"
    assert default_state_dir({"HOME": "C:/u", "LOCALAPPDATA": "C:/u/L"}, "win32").name == "AETHER X Agent"
    assert default_state_dir({"HOME": "/home/x"}, "linux").name == "aether-x-agent"


def test_new_cas_keep_the_subject_owners_already_trust(tmp_path: Path) -> None:
    pki.create_ca(tmp_path / "pki", PASSPHRASE)
    cert = x509.load_pem_x509_certificate((tmp_path / "pki" / "ca.crt").read_bytes())
    assert cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value == "AETHER X private CA"
