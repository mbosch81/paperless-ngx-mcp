"""Read-only smoke tests against a real Paperless-ngx instance.

These never modify data. Run them explicitly::

    PAPERLESS_URL=https://dms.example.com PAPERLESS_TOKEN=... \
        uv run pytest -m integration --no-cov
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from paperless_mcp.config import load_settings
from paperless_mcp.server import create_server

pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(
        not (os.environ.get("PAPERLESS_TOKEN") or Path(".env").is_file()),
        reason="PAPERLESS_URL / PAPERLESS_TOKEN not set (environment or .env)",
    ),
]


@pytest.fixture
async def live() -> AsyncIterator[Client]:
    # Force read-only regardless of the environment: these tests must never write.
    settings = load_settings(paperless_enable_write=False, paperless_upload_dir=None)
    async with Client(create_server(settings)) as client:
        yield client


async def _ok(client: Client, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await client.call_tool(name, args or {})
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def test_server_info(live: Client) -> None:
    info = await _ok(live, "get_server_info")
    assert info["write_enabled"] is False
    assert isinstance(info["statistics"].get("documents_total"), int)


async def test_no_write_tools(live: Client) -> None:
    names = {t.name for t in (await live.list_tools()).tools}
    assert "update_document" not in names


@pytest.mark.parametrize("object_type", ["tags", "correspondents", "document_types"])
async def test_list_objects(live: Client, object_type: str) -> None:
    out = await _ok(live, "list_objects", {"object_type": object_type, "page_size": 5})
    assert out["count"] >= 0


async def test_search_and_read_first_document(live: Client) -> None:
    found = await _ok(live, "search_documents", {"page_size": 1})
    if not found["results"]:
        pytest.skip("archive is empty")
    doc_id = found["results"][0]["id"]
    doc = await _ok(live, "get_document", {"document_id": doc_id, "max_content_chars": 500})
    assert doc["id"] == doc_id
    assert len(doc.get("content", "")) <= 500
    await _ok(live, "get_document_notes", {"document_id": doc_id})


async def test_full_text_search(live: Client) -> None:
    out = await _ok(live, "search_documents", {"query": "a", "page_size": 3})
    assert "results" in out
