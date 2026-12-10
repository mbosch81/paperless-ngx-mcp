"""Exception hierarchy for the Paperless-ngx MCP server.

All errors raised towards MCP clients derive from :class:`PaperlessMCPError`.
Messages are deliberately free of credentials and are truncated so that large
upstream error pages never leak into model context.
"""

from __future__ import annotations

_MAX_DETAIL_CHARS = 500


def _truncate(text: str, limit: int = _MAX_DETAIL_CHARS) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


class PaperlessMCPError(Exception):
    """Base class for all errors raised by this package."""


class ConfigurationError(PaperlessMCPError):
    """Raised when the server configuration is invalid or incomplete."""


class WriteDisabledError(PaperlessMCPError):
    """Raised when a mutating operation is attempted in read-only mode."""

    def __init__(self, operation: str) -> None:
        super().__init__(
            f"Operation '{operation}' is not allowed: the server runs in read-only mode. "
            "Set PAPERLESS_ENABLE_WRITE=true to enable write operations."
        )
        self.operation = operation


class UploadDisabledError(PaperlessMCPError):
    """Raised when an upload is attempted while uploads are disabled."""

    def __init__(self) -> None:
        super().__init__(
            "Uploads are disabled. Set PAPERLESS_UPLOAD_DIR and PAPERLESS_ENABLE_UPLOAD=true "
            "(upload only) or PAPERLESS_ENABLE_WRITE=true (all write tools)."
        )


class DownloadTooLargeError(PaperlessMCPError):
    """A document file exceeds ``PAPERLESS_MAX_DOWNLOAD_MB``."""

    def __init__(self, document_id: int, size_bytes: int, limit_mb: int) -> None:
        super().__init__(
            f"Document {document_id} is {size_bytes / 1_048_576:.1f} MB, above the download limit "
            f"of {limit_mb} MB (PAPERLESS_MAX_DOWNLOAD_MB). Use get_document for its OCR text instead."
        )


class PaperlessConnectionError(PaperlessMCPError):
    """Raised when Paperless-ngx cannot be reached (DNS, TCP, TLS, timeout)."""


class PaperlessAPIError(PaperlessMCPError):
    """Raised when Paperless-ngx answers with a non-success HTTP status."""

    def __init__(self, status_code: int, method: str, path: str, detail: str = "") -> None:
        self.status_code = status_code
        self.method = method
        self.path = path
        self.detail = _truncate(detail) if detail else ""
        message = f"Paperless-ngx returned HTTP {status_code} for {method} {path}"
        if self.detail:
            message = f"{message}: {self.detail}"
        super().__init__(message)


class PaperlessAuthError(PaperlessAPIError):
    """HTTP 401/403 - the token is missing, invalid or lacks permissions."""


class PaperlessNotFoundError(PaperlessAPIError):
    """HTTP 404 - the requested object does not exist or is not visible."""


class PaperlessValidationError(PaperlessAPIError):
    """HTTP 400 - Paperless-ngx rejected the request payload."""


def api_error_for(status_code: int, method: str, path: str, detail: str) -> PaperlessAPIError:
    """Map an HTTP status code to the most specific exception type."""
    cls: type[PaperlessAPIError]
    if status_code in (401, 403):
        cls = PaperlessAuthError
    elif status_code == 404:
        cls = PaperlessNotFoundError
    elif status_code == 400:
        cls = PaperlessValidationError
    else:
        cls = PaperlessAPIError
    return cls(status_code, method, path, detail)
