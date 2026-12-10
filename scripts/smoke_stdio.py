"""Smoke test: start the server via an arbitrary command over stdio and list its tools.

Usage::

    uv run python scripts/smoke_stdio.py docker run -i --rm \
        -e PAPERLESS_URL=http://paperless.invalid -e PAPERLESS_TOKEN=dummy paperless-ngx-mcp:ci
"""

from __future__ import annotations

import asyncio
import os
import sys

from mcp import Client, StdioServerParameters

EXPECTED = {"search_documents", "get_document", "list_objects", "get_server_info"}
FORBIDDEN = {"update_document", "upload_document"}


async def main(argv: list[str]) -> int:
    if not argv:
        print("usage: smoke_stdio.py <command> [args...]", file=sys.stderr)
        return 2
    # Inherit the full environment (the SDK otherwise passes only a minimal safe set).
    params = StdioServerParameters(command=argv[0], args=argv[1:], env=dict(os.environ))
    async with Client(params, read_timeout_seconds=60) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        print(f"server: {client.server_info.name} {client.server_info.version}")
    print("tools:", ", ".join(sorted(names)))
    missing = EXPECTED - names
    unexpected = FORBIDDEN & names
    if missing or unexpected:
        print(f"FAIL missing={sorted(missing)} unexpected={sorted(unexpected)}", file=sys.stderr)
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
