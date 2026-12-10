from __future__ import annotations

import json
import logging
from typing import Any

import pytest

import paperless_mcp.__main__ as cli
from paperless_mcp.config import Settings
from paperless_mcp.errors import PaperlessConnectionError, PaperlessNotFoundError, api_error_for
from paperless_mcp.logging_setup import JsonFormatter, TextFormatter, audit, configure_logging

pytestmark = pytest.mark.anyio


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERLESS_URL", "https://paperless.test")
    monkeypatch.setenv("PAPERLESS_TOKEN", "tok")


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["--version"])
    assert info.value.code == 0
    assert "paperless-ngx-mcp" in capsys.readouterr().out


def test_config_error_exit_code() -> None:
    assert cli.main([]) == cli.EXIT_CONFIG


def test_check_success(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _env(monkeypatch)

    async def fake_check(settings: Settings) -> dict[str, Any]:
        return {"status": "ok", "paperless_url": settings.paperless_url}

    monkeypatch.setattr(cli, "check_connection", fake_check)
    assert cli.main(["--check"]) == cli.EXIT_OK
    err = capsys.readouterr().err
    assert '"status": "ok"' in err


def test_check_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)

    async def failing(_: Settings) -> dict[str, Any]:
        raise PaperlessConnectionError("down")

    monkeypatch.setattr(cli, "check_connection", failing)
    assert cli.main(["--check"]) == cli.EXIT_UNAVAILABLE


def test_cli_overrides_reach_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    monkeypatch.setenv("MCP_AUTH_TOKEN", "x")
    seen: dict[str, Settings] = {}

    async def fake_serve(settings: Settings) -> None:
        seen["s"] = settings

    import paperless_mcp.server as server_mod

    monkeypatch.setattr(server_mod, "serve", fake_serve)
    assert cli.main(["--transport", "http", "--host", "0.0.0.0", "--port", "9000"]) == 0  # noqa: S104
    s = seen["s"]
    assert (s.mcp_transport, s.mcp_host, s.mcp_port) == ("http", "0.0.0.0", 9000)  # noqa: S104


async def test_check_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from paperless_mcp import client as client_mod

    original = client_mod.PaperlessClient.__init__

    def patched(self: Any, settings: Settings, **kw: Any) -> None:
        kw["transport"] = httpx.MockTransport(lambda r: httpx.Response(200, json={"documents_total": 7}))
        original(self, settings, **kw)

    monkeypatch.setattr(client_mod.PaperlessClient, "__init__", patched)
    _env(monkeypatch)
    from paperless_mcp.config import load_settings

    result = await cli.check_connection(load_settings())
    assert result["documents_total"] == 7


def test_json_formatter_includes_extras() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello %s", ("w",), None)
    record.tool = "search"
    out = json.loads(JsonFormatter().format(record))
    assert out["msg"] == "hello w"
    assert out["tool"] == "search"
    assert out["level"] == "INFO"


def test_json_formatter_exception() -> None:
    try:
        raise ValueError("bad")
    except ValueError:
        import sys

        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "oops", None, sys.exc_info())
    assert "ValueError" in json.loads(JsonFormatter().format(record))["exc"]


def test_text_formatter_and_configure(caplog: pytest.LogCaptureFixture) -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hi", None, None)
    record.foo = 1
    assert "foo=1" in TextFormatter().format(record)
    configure_logging("DEBUG", "text")
    assert logging.getLogger().level == logging.DEBUG
    configure_logging("INFO", "json")
    assert isinstance(logging.getLogger().handlers[0].formatter, JsonFormatter)


def test_audit_record(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="paperless_mcp.audit"):
        audit("document.update", document_id=1, name="clash")
    rec = caplog.records[-1]
    assert rec.audit is True  # type: ignore[attr-defined]
    assert rec.document_id == 1  # type: ignore[attr-defined]
    assert rec.name_ == "clash"  # type: ignore[attr-defined]
    assert rec.name == "paperless_mcp.audit"


def test_error_helpers() -> None:
    err = api_error_for(404, "GET", "/documents/1/", "x" * 2000)
    assert isinstance(err, PaperlessNotFoundError)
    assert len(err.detail) <= 500
    assert str(api_error_for(500, "GET", "/a/", "")).endswith("GET /a/")
