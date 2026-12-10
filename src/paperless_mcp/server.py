"""MCP server assembly and transports (stdio / Streamable HTTP)."""

from __future__ import annotations

import hmac
import logging
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .client import PaperlessClient
from .config import Settings
from .context import AppContext
from .tools_read import register_read_tools
from .tools_write import register_upload_tools, register_write_tools

log = logging.getLogger(__name__)

SERVER_NAME = "paperless-ngx"

INSTRUCTIONS = """\
Tools for the Paperless-ngx document management system.

Typical workflow:
1. list_objects to translate tag / correspondent / document type names into ids.
2. search_documents with a full-text `query` and/or filters to find documents.
3. get_document to read a document's OCR text (page through long texts with content_offset).
4. download_document only when the file itself matters (layout, stamps, signatures, images).
5. In upload mode: list_upload_files, then upload_document - confirm with the user first.
Call get_server_info to see whether write tools are enabled. Write operations change a
production archive - confirm intent with the user before modifying documents.
"""

UNAUTHENTICATED_PATHS = frozenset({"/healthz"})


def create_server(settings: Settings, client: PaperlessClient | None = None) -> MCPServer:
    """Build a fully configured MCP server. ``client`` can be injected for tests."""
    client = client or PaperlessClient(settings)
    app = AppContext(settings=settings, client=client)
    server = MCPServer(
        name=SERVER_NAME,
        title="Paperless-ngx",
        description="Search, read and organise documents in Paperless-ngx",
        instructions=INSTRUCTIONS,
        version=__version__,
        log_level=settings.log_level,
    )
    register_read_tools(server, app)
    if settings.paperless_enable_write:
        register_write_tools(server, app)
        log.warning("write tools enabled", extra={"upload_enabled": settings.upload_enabled})
    elif settings.upload_enabled:
        log.warning("upload-only mode: upload tools enabled, edit tools are not registered")
    else:
        log.info("read-only mode: write tools are not registered")
    register_upload_tools(server, app)
    return server


class BearerAuthMiddleware:
    """Pure-ASGI static bearer token check (streaming safe, constant-time compare)."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in UNAUTHENTICATED_PATHS:
            await self.app(scope, receive, send)
            return
        header = b""
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                header = value
                break
        scheme, _, supplied = header.partition(b" ")
        if scheme.lower() != b"bearer" or not hmac.compare_digest(supplied.strip(), self._token):
            client = scope.get("client")
            log.warning(
                "rejected unauthenticated request",
                extra={"path": scope.get("path"), "client": client[0] if client else None},
            )
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="paperless-ngx-mcp"'},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_http_app(settings: Settings, server: MCPServer) -> Starlette:
    """Streamable HTTP ASGI app with bearer auth and a /healthz probe."""
    security: TransportSecuritySettings | None = None
    if settings.mcp_allowed_hosts:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.mcp_allowed_hosts,
            allowed_origins=settings.mcp_allowed_origins,
        )
    app = server.streamable_http_app(
        streamable_http_path=settings.mcp_path,
        host=settings.mcp_host,
        transport_security=security,
        stateless_http=settings.mcp_stateless_http,
    )

    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    app.router.routes.insert(0, Route("/healthz", healthz, methods=["GET"]))
    if settings.mcp_auth_token is not None:
        app.add_middleware(BearerAuthMiddleware, token=settings.mcp_auth_token.get_secret_value())
    else:
        log.warning("HTTP transport running WITHOUT authentication (MCP_ALLOW_UNAUTHENTICATED=true)")
    return app


async def serve(settings: Settings) -> None:
    """Run the server with the configured transport until cancelled."""
    async with PaperlessClient(settings) as client:
        server = create_server(settings, client)
        log.info(
            "starting paperless-ngx-mcp",
            extra={
                "version": __version__,
                "transport": settings.mcp_transport,
                "paperless_url": settings.paperless_url,
                "write_enabled": settings.paperless_enable_write,
            },
        )
        if settings.mcp_transport == "stdio":
            await server.run_stdio_async()
            return

        import uvicorn

        app = create_http_app(settings, server)
        config: dict[str, Any] = {
            "host": settings.mcp_host,
            "port": settings.mcp_port,
            "log_config": None,
            "proxy_headers": True,
            "forwarded_allow_ips": settings.mcp_forwarded_allow_ips,
        }
        await uvicorn.Server(uvicorn.Config(app, **config)).serve()
