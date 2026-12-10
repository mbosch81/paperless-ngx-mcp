"""End-to-end tests that start the real server process."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
from mcp import Client, StdioServerParameters

from paperless_mcp import healthcheck

from .test_tools_read import READ_TOOLS

pytestmark = pytest.mark.anyio


def _clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PAPERLESS_", "MCP_", "LOG_"))}
    env.update(
        PAPERLESS_URL="http://127.0.0.1:9",  # nothing listens here; listing tools needs no API
        PAPERLESS_TOKEN="e2e-token",
        LOG_LEVEL="WARNING",
        **extra,
    )
    return env


async def test_stdio_transport_lists_tools() -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "paperless_mcp"], env=_clean_env())
    async with Client(params) as client:
        assert client.server_info.name == "paperless-ngx"
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == READ_TOOLS
        result = await client.call_tool("get_server_info", {})
        assert result.is_error
        assert "Cannot connect" in result.content[0].text  # type: ignore[union-attr]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_http_transport_and_healthcheck(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _free_port()
    env = _clean_env(MCP_TRANSPORT="http", MCP_PORT=str(port), MCP_AUTH_TOKEN="e2e")
    proc = subprocess.Popen(
        [sys.executable, "-m", "paperless_mcp"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        url = f"http://127.0.0.1:{port}/healthz"
        deadline = time.monotonic() + 20
        while True:
            try:
                with urllib.request.urlopen(url, timeout=1) as r:
                    assert r.status == 200
                    break
            except OSError:
                if time.monotonic() > deadline or proc.poll() is not None:
                    raise
                time.sleep(0.2)

        monkeypatch.setenv("MCP_TRANSPORT", "http")
        monkeypatch.setenv("MCP_PORT", str(port))
        assert healthcheck.main() == 0
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    assert healthcheck.main() == 1  # server gone


def test_healthcheck_stdio_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_TRANSPORT", raising=False)
    assert healthcheck.main() == 0
