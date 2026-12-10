from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from mcp import Client
from mcp.types import BlobResourceContents, EmbeddedResource, TextContent

from paperless_mcp.client import PaperlessClient, filename_from_disposition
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
    "download_document",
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


# --------------------------------------------------------------------------- download_document
PDF = b"%PDF-1.7\n% fake test document\n%%EOF\n"
DISPOSITION = (
    'attachment; filename="2025-01-01 ACME Invoice.pdf"; '
    "filename*=utf-8''2025-01-01%20ACME%20Rechnung%20%C3%BC.pdf"
)


def pdf_response(body: bytes = PDF, disposition: str | None = DISPOSITION) -> httpx.Response:
    headers = {"content-type": "application/pdf"}
    if disposition:
        headers["content-disposition"] = disposition
    return httpx.Response(200, content=body, headers=headers)


async def test_download_archive_version(mcp: Client, fake: FakePaperless) -> None:
    fake.json(
        "GET",
        "/api/documents/42/metadata/",
        {"has_archive_version": True, "archive_size": len(PDF), "original_size": 999},
    )
    fake.add("GET", "/api/documents/42/download/", pdf_response())
    result = await mcp.call_tool("download_document", {"document_id": 42})
    assert not result.is_error, result.content

    assert "original" not in fake.last("GET", "/api/documents/42/download/").url.params
    text, resource = result.content
    assert isinstance(text, TextContent)
    assert isinstance(resource, EmbeddedResource)
    assert isinstance(resource.resource, BlobResourceContents)
    assert base64.b64decode(resource.resource.blob) == PDF
    assert resource.resource.mime_type == "application/pdf"
    assert str(resource.resource.uri) == "paperless://documents/42/archive"

    summary = result.structured_content
    assert summary is not None
    assert json.loads(text.text) == summary
    assert summary["version"] == "archive"
    assert summary["filename"] == "2025-01-01 ACME Rechnung \u00fc.pdf"  # RFC 5987 name wins
    assert summary["size_bytes"] == len(PDF)
    assert summary["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert summary["url"].endswith("/documents/42/details")
    assert "note" not in summary


async def test_download_falls_back_to_original(mcp: Client, fake: FakePaperless) -> None:
    fake.json(
        "GET",
        "/api/documents/42/metadata/",
        {"has_archive_version": False, "original_size": len(PDF), "original_filename": "scan.pdf"},
    )
    fake.add("GET", "/api/documents/42/download/", pdf_response(disposition=None))
    result = await mcp.call_tool("download_document", {"document_id": 42})
    summary = result.structured_content
    assert summary is not None
    assert fake.last("GET", "/api/documents/42/download/").url.params["original"] == "true"
    assert summary["version"] == "original"
    assert summary["filename"] == "scan.pdf"
    assert "No archived version" in summary["note"]


async def test_download_original_on_request(mcp: Client, fake: FakePaperless) -> None:
    fake.json("GET", "/api/documents/42/metadata/", {"has_archive_version": True, "original_size": 5})
    fake.add("GET", "/api/documents/42/download/", pdf_response(b"12345", disposition=None))
    out = await call(mcp, "download_document", {"document_id": 42, "version": "original"})
    assert out["version"] == "original"
    assert out["filename"] == "document-42"
    assert "note" not in out


async def test_download_refused_before_fetching_when_too_large(mcp: Client, fake: FakePaperless) -> None:
    fake.json(
        "GET",
        "/api/documents/42/metadata/",
        {"has_archive_version": True, "archive_size": 6 * 1_048_576},
    )
    message = await call_error(mcp, "download_document", {"document_id": 42})
    assert "above the download limit of 5 MB" in message
    assert "get_document" in message
    assert not any(r.url.path.endswith("/download/") for r in fake.requests)


async def test_download_refused_when_body_exceeds_limit(
    settings: Settings, client_factory: Callable[[Settings], PaperlessClient], fake: FakePaperless
) -> None:
    small = settings.model_copy(update={"paperless_max_download_mb": 1})
    fake.json("GET", "/api/documents/42/metadata/", {"has_archive_version": True})  # size unknown
    fake.add("GET", "/api/documents/42/download/", pdf_response(b"x" * (1_048_576 + 1)))
    async with Client(create_server(small, client_factory(small))) as c:
        message = await call_error(c, "download_document", {"document_id": 42})
    assert "above the download limit of 1 MB" in message


async def test_download_missing_document(mcp: Client, fake: FakePaperless) -> None:
    message = await call_error(mcp, "download_document", {"document_id": 7})
    assert "404" in message


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("inline", None),
        ('attachment; filename="plain.pdf"', "plain.pdf"),
        ('attachment; filename="../../etc/passwd"', "passwd"),
        ('attachment; filename="C:\\\\temp\\\\x.pdf"', "x.pdf"),
        ("attachment; filename*=utf-8''%C3%A4rger.pdf", "\u00e4rger.pdf"),
    ],
)
def test_filename_from_disposition(header: str | None, expected: str | None) -> None:
    assert filename_from_disposition(header) == expected
