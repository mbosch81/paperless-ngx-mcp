"""Command line entry point: ``paperless-ngx-mcp`` / ``python -m paperless_mcp``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence

from . import __version__
from .client import PaperlessClient
from .config import Settings, load_settings
from .errors import ConfigurationError, PaperlessMCPError
from .logging_setup import configure_logging

log = logging.getLogger("paperless_mcp")

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_UNAVAILABLE = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paperless-ngx-mcp",
        description="Model Context Protocol server for Paperless-ngx",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--transport", choices=["stdio", "http"], help="Override MCP_TRANSPORT")
    parser.add_argument("--host", help="Override MCP_HOST (http transport)")
    parser.add_argument("--port", type=int, help="Override MCP_PORT (http transport)")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify configuration and connectivity to Paperless-ngx, then exit",
    )
    return parser


async def check_connection(settings: Settings) -> dict[str, object]:
    async with PaperlessClient(settings) as client:
        stats = await client.statistics()
    return {
        "status": "ok",
        "paperless_url": settings.paperless_url,
        "documents_total": stats.get("documents_total"),
        "write_enabled": settings.paperless_enable_write,
        "upload_enabled": settings.upload_enabled,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    overrides: dict[str, object] = {}
    if args.transport:
        overrides["mcp_transport"] = args.transport
    if args.host:
        overrides["mcp_host"] = args.host
    if args.port:
        overrides["mcp_port"] = args.port

    try:
        settings = load_settings(**overrides)
    except ConfigurationError as exc:
        configure_logging("INFO", "text")
        log.error(str(exc))
        return EXIT_CONFIG

    configure_logging(settings.log_level, settings.log_format)

    if args.check:
        try:
            result = asyncio.run(check_connection(settings))
        except PaperlessMCPError as exc:
            log.error("connectivity check failed", extra={"error": str(exc)})
            return EXIT_UNAVAILABLE
        sys.stderr.write(json.dumps(result) + "\n")
        return EXIT_OK

    from .server import serve

    try:
        asyncio.run(serve(settings))
    except KeyboardInterrupt:
        log.info("shutting down")
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
