"""Typed, validated configuration loaded from environment variables / ``.env``."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .errors import ConfigurationError

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Settings(BaseSettings):
    """Runtime configuration.

    Every field maps 1:1 to an upper-case environment variable of the same name,
    e.g. ``paperless_url`` <- ``PAPERLESS_URL``.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Paperless-ngx connection -------------------------------------------------
    paperless_url: str = Field(description="Base URL of Paperless-ngx, e.g. https://dms.example.com")
    paperless_token: SecretStr = Field(description="Paperless-ngx API token")
    paperless_api_version: int = Field(default=9, ge=1, le=99)
    paperless_timeout: float = Field(default=30.0, gt=0, le=600)
    paperless_verify_tls: bool = True
    paperless_ca_bundle: Path | None = None
    paperless_max_retries: int = Field(default=3, ge=0, le=10)
    paperless_cache_ttl: int = Field(
        default=300, ge=0, description="Seconds to cache tag/correspondent names"
    )

    # --- Behaviour / safety -------------------------------------------------------
    paperless_enable_write: bool = Field(
        default=False, description="Register mutating tools. Disabled by default."
    )
    paperless_enable_upload: bool = Field(
        default=False,
        description="Register upload_document WITHOUT the other write tools (needs PAPERLESS_UPLOAD_DIR).",
    )
    paperless_upload_dir: Path | None = Field(
        default=None,
        description="Only files below this directory may be uploaded. Upload tool is disabled if unset.",
    )
    paperless_max_upload_mb: int = Field(default=100, ge=1, le=2048)
    paperless_max_content_chars: int = Field(default=20_000, ge=500, le=1_000_000)
    paperless_max_download_mb: int = Field(
        default=5,
        ge=1,
        le=100,
        description="Largest file download_document returns. Base64 adds ~33 %; the OpenAI "
        "Secure MCP Tunnel caps a response at 10 MiB, so keep it <= 7 for ChatGPT.",
    )
    paperless_max_page_size: int = Field(default=100, ge=1, le=1000)

    # --- MCP transport ------------------------------------------------------------
    mcp_transport: Literal["stdio", "http"] = "stdio"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = Field(default=8000, ge=1, le=65535)
    mcp_path: str = "/mcp"
    mcp_auth_token: SecretStr | None = None
    mcp_allow_unauthenticated: bool = False
    mcp_stateless_http: bool = Field(
        default=False, description="Stateless mode for horizontally scaled deployments"
    )
    mcp_allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Enable DNS-rebinding protection; comma separated Host headers allowed",
    )
    mcp_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    mcp_forwarded_allow_ips: str = Field(
        default="127.0.0.1", description="Trusted reverse proxy IPs for X-Forwarded-* headers"
    )

    # --- Observability ------------------------------------------------------------
    log_level: LogLevel = "INFO"
    log_format: Literal["json", "text"] = "json"

    @field_validator("paperless_url")
    @classmethod
    def _normalise_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value.endswith("/api"):
            value = value[: -len("/api")]
        if not value.startswith(("http://", "https://")):
            raise ValueError("PAPERLESS_URL must start with http:// or https://")
        return value

    @field_validator("paperless_token")
    @classmethod
    def _token_not_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("PAPERLESS_TOKEN must not be empty")
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("mcp_allowed_hosts", "mcp_allowed_origins", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("mcp_path")
    @classmethod
    def _normalise_path(cls, value: str) -> str:
        value = "/" + value.strip().strip("/")
        return value

    @model_validator(mode="after")
    def _check_http_auth(self) -> Settings:
        if (
            self.mcp_transport == "http"
            and self.mcp_auth_token is None
            and not self.mcp_allow_unauthenticated
        ):
            raise ValueError(
                "MCP_TRANSPORT=http requires MCP_AUTH_TOKEN. Set MCP_ALLOW_UNAUTHENTICATED=true "
                "only if the endpoint is protected by other means (e.g. a reverse proxy)."
            )
        if self.paperless_enable_upload and self.paperless_upload_dir is None:
            raise ValueError("PAPERLESS_ENABLE_UPLOAD=true requires PAPERLESS_UPLOAD_DIR.")
        if self.paperless_upload_dir is not None:
            self.paperless_upload_dir = self.paperless_upload_dir.expanduser().resolve()
        return self

    @property
    def api_base(self) -> str:
        return f"{self.paperless_url}/api"

    @property
    def upload_enabled(self) -> bool:
        return (
            self.paperless_enable_write or self.paperless_enable_upload
        ) and self.paperless_upload_dir is not None


def load_settings(**overrides: object) -> Settings:
    """Load settings, converting pydantic errors into a readable ConfigurationError."""
    try:
        return Settings(**overrides)  # type: ignore[arg-type]
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']).upper() or 'CONFIG'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigurationError(f"Invalid configuration - {problems}") from exc
