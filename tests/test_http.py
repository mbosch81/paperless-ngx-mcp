from __future__ import annotations

from collections.abc import Callable

import pytest
from starlette.testclient import TestClient

from paperless_mcp.client import PaperlessClient
from paperless_mcp.config import Settings
from paperless_mcp.server import create_http_app, create_server

from .conftest import make_settings

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def build(client_factory: Callable[[Settings], PaperlessClient], **overrides: object) -> TestClient:
    values: dict[str, object] = {"mcp_transport": "http", "mcp_auth_token": "s3cret"}
    values.update(overrides)
    s = make_settings(**values)
    app = create_http_app(s, create_server(s, client_factory(s)))
    return TestClient(app, base_url="http://127.0.0.1:8000")


def test_healthz_is_public(client_factory: Callable[[Settings], PaperlessClient]) -> None:
    with build(client_factory) as tc:
        r = tc.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.parametrize(
    "auth",
    [None, "Bearer wrong", "Basic czNjcmV0", "Bearer", "s3cret"],
)
def test_mcp_endpoint_requires_bearer_token(
    client_factory: Callable[[Settings], PaperlessClient], auth: str | None
) -> None:
    headers = dict(HEADERS)
    if auth is not None:
        headers["Authorization"] = auth
    with build(client_factory) as tc:
        r = tc.post("/mcp", json=INIT, headers=headers)
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"].startswith("Bearer")


def test_mcp_endpoint_accepts_valid_token(client_factory: Callable[[Settings], PaperlessClient]) -> None:
    with build(client_factory) as tc:
        r = tc.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": "Bearer s3cret"})
    assert r.status_code == 200
    assert "paperless-ngx" in r.text


def test_unauthenticated_mode(client_factory: Callable[[Settings], PaperlessClient]) -> None:
    with build(client_factory, mcp_auth_token=None, mcp_allow_unauthenticated=True) as tc:
        r = tc.post("/mcp", json=INIT, headers=HEADERS)
    assert r.status_code == 200


def test_dns_rebinding_protection(client_factory: Callable[[Settings], PaperlessClient]) -> None:
    with build(client_factory, mcp_allowed_hosts="mcp.example.com") as tc:
        bad = tc.post(
            "/mcp", json=INIT, headers={**HEADERS, "Authorization": "Bearer s3cret", "Host": "evil.test"}
        )
        good = tc.post(
            "/mcp",
            json=INIT,
            headers={**HEADERS, "Authorization": "Bearer s3cret", "Host": "mcp.example.com"},
        )
    assert bad.status_code in (400, 403, 421)
    assert good.status_code == 200
