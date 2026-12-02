"""Command-line clients in tests: the app gets a fixed TEST FIXTURE token
and the client sends it, as a real CLI client sends the token from its file.
Loading the token file itself is tested in test_local_token.py."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aether_api import local_token

TOKEN = "TEST_FIXTURE-local-operator-token-not-a-secret"
HEADERS = {local_token.HEADER: TOKEN}


def operator_client(app: FastAPI, host: str = "127.0.0.1", **kwargs: Any) -> TestClient:
    app.state.local_token = TOKEN
    return TestClient(app, client=(host, 50000), headers=HEADERS, **kwargs)
