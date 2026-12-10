"""Decorators that enforce error hygiene and the read-only policy for tools."""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Awaitable, Callable

from mcp.server.mcpserver.exceptions import ToolError

from .config import Settings
from .errors import PaperlessMCPError, UploadDisabledError, WriteDisabledError

log = logging.getLogger(__name__)


def tool_errors[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Translate domain errors into MCP tool errors and log timing.

    Known errors produce a concise, credential-free message for the model.
    Unexpected exceptions are logged with a traceback and surfaced generically.
    """

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        started = time.perf_counter()
        outcome = "ok"
        try:
            return await fn(*args, **kwargs)
        except ToolError:
            outcome = "tool_error"
            raise
        except PaperlessMCPError as exc:
            outcome = type(exc).__name__
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            outcome = "internal_error"
            log.exception("unexpected tool failure", extra={"tool": fn.__name__})
            raise ToolError(f"Internal error in {fn.__name__}; see server logs.") from exc
        finally:
            log.info(
                "tool call",
                extra={
                    "tool": fn.__name__,
                    "outcome": outcome,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )

    return wrapper


def require_write(settings: Settings, operation: str) -> None:
    """Defence in depth: write tools re-check the policy at call time."""
    if not settings.paperless_enable_write:
        raise WriteDisabledError(operation)


def require_upload(settings: Settings) -> None:
    """Defence in depth: the upload tool re-checks its own policy at call time."""
    if not settings.upload_enabled:
        raise UploadDisabledError()
