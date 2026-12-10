from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from mcp import Client

from paperless_mcp.client import PaperlessClient
from paperless_mcp.config import Settings
from paperless_mcp.server import create_server

from .conftest import DOCUMENT, FakePaperless, paginated

READ_TOOLS = {
    "get_server_info",
    "search_documents",
    "get_document",
    "get_document_notes",
    "get_document_metadata",
    "get_document_suggestions",
    "list_objects",
    "get_tasks",
}
WRITE_TOOLS = {
    "update_document",
    "modify_document_tags",
    "bulk_assign",
    "add_document_note",
    "create_object",
    "upload_document",
}

pytestmark = pytest.mark.anyio


@pytest.fixture
async def mcp(
    settings: Settings, client_factory: Callable[[Settings], PaperlessClient]
) -> AsyncIterator[Client]:
    server = create_server(settings, client_factory(settings))
    async with Client(server) as c:
        yield c


async def call(mcp: Client, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await mcp.call_tool(name, args or {})
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def call_error(mcp: Client, name: str, args: dict[str, Any] | None = None) -> str:
    result = await mcp.call_tool(name, args or {})
    assert result.is_error
    return " ".join(getattr(c, "text", "") for c in result.content)


async def test_read_only_mode_exposes_only_read_tools(mcp: Client) -> None:
    tools = {t.name: t for t in (await mcp.list_tools()).tools}
    assert set(tools) == READ_TOOLS
    assert not set(tools) & WRITE_TOOLS
    for tool in tools.values():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.description


async def test_server_info(mcp: Client, fake: FakePaperless) -> None:
    fake.json("GET", "/api/statistics/", {"documents_total": 12, "documents_inbox": 3, "junk": 1})
    info = await call(mcp, "get_server_info")
    assert info["write_enabled"] is False
    assert info["statistics"] == {"documents_total": 12, "documents_inbox": 3}
    assert "test-token" not in str(info)


async def test_search_filters_are_translated(mcp: Client, fake: FakePaperless) -> None:
    fake.json("GET", "/api/documents/", paginated([DOCUMENT]))
    out = await call(
        mcp,
        "search_documents",
        {
            "title_contains": "invoice",
            "tag_ids_all": [1, 2],
            "exclude_tag_ids": [5],
            "correspondent_id": 10,
            "created_from": "2025-01-01",
            "created_to": "2025-12-31",
            "in_inbox": False,
            "page_size": 10,
        },
    )
    params = fake.last("GET", "/api/documents/").url.params
    assert params["title__icontains"] == "invoice"
    assert params["tags__id__all"] == "1,2"
    assert params["tags__id__none"] == "5"
    assert params["correspondent__id"] == "10"
    assert params["created__date__gte"] == "2025-01-01"
    assert params["created__date__lte"] == "2025-12-31"
    assert params["is_in_inbox"] == "false"
    assert params["ordering"] == "-created"
    assert "content" not in params["fields"].split(",")
    assert "query" not in params

    doc = out["results"][0]
    assert out["count"] == 1
    assert out["has_more"] is False
    assert doc["correspondent"] == {"id": 10, "name": "ACME Corp"}
    assert {"id": 2, "name": "Inbox"} in doc["tags"]
    assert doc["custom_fields"] == [{"field_id": 40, "name": "Amount", "value": "EUR123.45"}]
    assert doc["url"] == "https://paperless.test/documents/42/details"
    assert "content" not in doc


async def test_full_text_search_keeps_highlights(mcp: Client, fake: FakePaperless) -> None:
    hit = {**DOCUMENT, "__search_hit__": {"score": 3.2, "rank": 0, "highlights": "<span>acme</span>"}}
    fake.json(
        "GET",
        "/api/documents/",
        {"count": 30, "next": "https://paperless.test/api/documents/?page=2", "results": [hit]},
    )
    out = await call(mcp, "search_documents", {"query": "acme", "ordering": "relevance"})
    params = fake.last("GET", "/api/documents/").url.params
    assert params["query"] == "acme"
    assert "ordering" not in params
    assert "fields" not in params
    assert out["has_more"] is True
    assert out["results"][0]["search_hit"]["score"] == 3.2


async def test_search_explicit_ordering(mcp: Client, fake: FakePaperless) -> None:
    fake.json("GET", "/api/documents/", paginated([]))
    await call(mcp, "search_documents", {"query": "x", "ordering": "-added"})
    assert fake.last("GET", "/api/documents/").url.params["ordering"] == "-added"


async def test_search_validates_arguments(mcp: Client) -> None:
    msg = await call_error(mcp, "search_documents", {"page_size": 1000})
    assert "page_size" in msg
    msg = await call_error(mcp, "search_documents", {"ordering": "drop table"})
    assert "ordering" in msg


async def test_get_document_pages_content(mcp: Client, settings: Settings) -> None:
    out = await call(mcp, "get_document", {"document_id": 42, "max_content_chars": 500})
    assert out["title"] == "Invoice 2025-001"
    assert out["notes_count"] == 1
    assert len(out["content"]) == 500
    assert out["content_truncated"] is True
    assert out["next_content_offset"] == 500
    assert out["content_length"] == len(DOCUMENT["content"])

    rest = await call(
        mcp, "get_document", {"document_id": 42, "content_offset": 1000, "max_content_chars": 5000}
    )
    assert rest["content_truncated"] is False
    assert rest["next_content_offset"] is None
    assert len(rest["content"]) == len(DOCUMENT["content"]) - 1000


async def test_get_document_without_content(mcp: Client) -> None:
    out = await call(mcp, "get_document", {"document_id": 42, "include_content": False})
    assert "content" not in out


async def test_get_document_not_found_is_tool_error(mcp: Client) -> None:
    msg = await call_error(mcp, "get_document", {"document_id": 999})
    assert "404" in msg
    assert "test-token" not in msg


async def test_name_lookup_failure_degrades_gracefully(mcp: Client, fake: FakePaperless) -> None:
    fake.json("GET", "/api/correspondents/", {"detail": "forbidden"}, status=403)
    out = await call(mcp, "get_document", {"document_id": 42, "include_content": False})
    assert out["correspondent"] == {"id": 10, "name": None}
    assert out["tags"][0]["name"] == "Invoice"


async def test_notes(mcp: Client, fake: FakePaperless) -> None:
    fake.json(
        "GET",
        "/api/documents/42/notes/",
        [{"id": 1, "note": "paid", "created": "2025-02-01", "user": {"id": 3, "username": "alice"}}],
    )
    out = await call(mcp, "get_document_notes", {"document_id": 42})
    assert out["notes"] == [{"id": 1, "note": "paid", "created": "2025-02-01", "user": "alice"}]


async def test_metadata(mcp: Client, fake: FakePaperless) -> None:
    fake.json("GET", "/api/documents/42/metadata/", {"original_checksum": "abc", "original_size": 10})
    out = await call(mcp, "get_document_metadata", {"document_id": 42})
    assert out == {"document_id": 42, "original_checksum": "abc", "original_size": 10}


async def test_suggestions_resolve_names(mcp: Client, fake: FakePaperless) -> None:
    fake.json(
        "GET",
        "/api/documents/42/suggestions/",
        {
            "correspondents": [10],
            "tags": [1],
            "document_types": [],
            "storage_paths": [30],
            "dates": ["2025-01-15"],
        },
    )
    out = await call(mcp, "get_document_suggestions", {"document_id": 42})
    assert out["correspondents"] == [{"id": 10, "name": "ACME Corp"}]
    assert out["storage_paths"] == [{"id": 30, "name": "Finance"}]
    assert out["dates"] == ["2025-01-15"]


@pytest.mark.parametrize(
    ("object_type", "extra_key"),
    [
        ("tags", "is_inbox_tag"),
        ("correspondents", "document_count"),
        ("storage_paths", "path"),
        ("custom_fields", "data_type"),
    ],
)
async def test_list_objects(mcp: Client, fake: FakePaperless, object_type: str, extra_key: str) -> None:
    out = await call(mcp, "list_objects", {"object_type": object_type, "name_contains": "a"})
    assert out["object_type"] == object_type
    assert extra_key in out["results"][0]
    params = fake.last("GET", f"/api/{object_type}/").url.params
    assert params["name__icontains"] == "a"


async def test_list_saved_views_filters_locally(mcp: Client, fake: FakePaperless) -> None:
    fake.json(
        "GET",
        "/api/saved_views/",
        paginated([{"id": 1, "name": "Open invoices", "filter_rules": []}, {"id": 2, "name": "Tax"}]),
    )
    out = await call(mcp, "list_objects", {"object_type": "saved_views", "name_contains": "INVOICE"})
    assert [r["id"] for r in out["results"]] == [1]
    assert "name__icontains" not in fake.last("GET", "/api/saved_views/").url.params


async def test_list_objects_rejects_unknown_type(mcp: Client) -> None:
    await call_error(mcp, "list_objects", {"object_type": "users"})


@pytest.mark.parametrize(
    "payload",
    [
        [{"task_id": "abc", "status": "SUCCESS", "related_document": "42", "extra": 1}],
        paginated([{"task_id": "abc", "status": "SUCCESS", "related_document": "42"}]),
    ],
)
async def test_tasks(mcp: Client, fake: FakePaperless, payload: Any) -> None:
    fake.json("GET", "/api/tasks/", payload)
    out = await call(mcp, "get_tasks", {"task_id": "abc"})
    assert out["tasks"] == [{"task_id": "abc", "status": "SUCCESS", "related_document": "42"}]
    assert fake.last("GET", "/api/tasks/").url.params["task_id"] == "abc"


async def test_unexpected_exception_is_masked(
    mcp: Client, fake: FakePaperless, caplog: pytest.LogCaptureFixture
) -> None:
    def explode(_: httpx.Request) -> httpx.Response:
        raise RuntimeError("secret internals")

    fake.add("GET", "/api/statistics/", explode)
    msg = await call_error(mcp, "get_server_info")
    assert "Internal error in get_server_info" in msg
    assert "secret internals" not in msg
