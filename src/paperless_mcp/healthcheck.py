"""Container health probe: ``python -m paperless_mcp.healthcheck``.

* HTTP transport: GET ``http://127.0.0.1:$MCP_PORT/healthz`` must return 200.
* stdio transport: the process is supervised by the MCP client, report healthy.
"""

from __future__ import annotations

import os
import sys
import urllib.request


def main() -> int:
    if os.environ.get("MCP_TRANSPORT", "stdio").lower() != "http":
        return 0
    port = int(os.environ.get("MCP_PORT", "8000"))
    url = f"http://127.0.0.1:{port}/healthz"
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return 0 if response.status == 200 else 1
    except OSError:
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
