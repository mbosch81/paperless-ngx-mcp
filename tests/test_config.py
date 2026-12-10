from __future__ import annotations

from pathlib import Path

import pytest

from paperless_mcp.config import load_settings
from paperless_mcp.errors import ConfigurationError

from .conftest import make_settings


def test_defaults_are_safe() -> None:
    s = make_settings()
    assert s.paperless_enable_write is False
    assert s.upload_enabled is False
    assert s.mcp_transport == "stdio"
    assert s.mcp_host == "127.0.0.1"
    assert s.paperless_verify_tls is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://dms.example.com", "https://dms.example.com"),
        ("https://dms.example.com/", "https://dms.example.com"),
        ("https://dms.example.com/api/", "https://dms.example.com"),
        (" http://10.0.0.5:8000/paperless/ ", "http://10.0.0.5:8000/paperless"),
    ],
)
def test_url_normalisation(raw: str, expected: str) -> None:
    s = make_settings(paperless_url=raw)
    assert s.paperless_url == expected
    assert s.api_base == f"{expected}/api"


def test_url_requires_scheme() -> None:
    with pytest.raises(ConfigurationError, match="PAPERLESS_URL"):
        make_settings(paperless_url="dms.example.com")


def test_missing_token_is_reported() -> None:
    with pytest.raises(ConfigurationError, match="PAPERLESS_TOKEN"):
        load_settings(paperless_url="https://x.test")


def test_blank_token_rejected() -> None:
    with pytest.raises(ConfigurationError, match="must not be empty"):
        make_settings(paperless_token="   ")


def test_token_is_not_leaked_in_repr() -> None:
    s = make_settings(paperless_token="super-secret")
    assert "super-secret" not in repr(s)
    assert "super-secret" not in str(s.model_dump())


def test_http_transport_requires_auth_token() -> None:
    with pytest.raises(ConfigurationError, match="MCP_AUTH_TOKEN"):
        make_settings(mcp_transport="http")
    assert make_settings(mcp_transport="http", mcp_auth_token="t").mcp_auth_token is not None
    assert make_settings(mcp_transport="http", mcp_allow_unauthenticated=True).mcp_auth_token is None


def test_environment_variables_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERLESS_URL", "https://env.test")
    monkeypatch.setenv("PAPERLESS_TOKEN", "abc")
    monkeypatch.setenv("PAPERLESS_ENABLE_WRITE", "true")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "mcp.example.com, mcp.example.com:443")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    s = load_settings()
    assert s.paperless_url == "https://env.test"
    assert s.paperless_enable_write is True
    assert s.mcp_allowed_hosts == ["mcp.example.com", "mcp.example.com:443"]
    assert s.log_level == "DEBUG"


def test_dotenv_file_is_read(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("PAPERLESS_URL=https://dotenv.test\nPAPERLESS_TOKEN=xyz\n")
    assert load_settings().paperless_url == "https://dotenv.test"


def test_upload_requires_write_and_dir(tmp_path: Path) -> None:
    assert make_settings(paperless_upload_dir=tmp_path).upload_enabled is False
    s = make_settings(paperless_upload_dir=tmp_path, paperless_enable_write=True)
    assert s.upload_enabled is True
    assert s.paperless_upload_dir == tmp_path.resolve()


def test_upload_only_mode(tmp_path: Path) -> None:
    s = make_settings(paperless_upload_dir=tmp_path, paperless_enable_upload=True)
    assert s.upload_enabled is True
    assert s.paperless_enable_write is False


def test_upload_only_requires_dir() -> None:
    with pytest.raises(ConfigurationError, match="PAPERLESS_UPLOAD_DIR"):
        make_settings(paperless_enable_upload=True)


def test_mcp_path_normalised() -> None:
    assert make_settings(mcp_path="mcp/").mcp_path == "/mcp"


def test_out_of_range_values_rejected() -> None:
    with pytest.raises(ConfigurationError, match="PAPERLESS_MAX_RETRIES"):
        make_settings(paperless_max_retries=99)
