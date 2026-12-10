"""Read-only MCP tools. These are always registered."""

# NOTE: no ``from __future__ import annotations`` here - the MCP SDK introspects
# the real annotation objects to build JSON schemas for tool arguments.

import base64
import datetime as dt
import hashlib
import json
import logging
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import (
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    TextContent,
    ToolAnnotations,
)
from pydantic import Field

from . import __version__
from .client import filename_from_disposition
from .context import AppContext
from .errors import DownloadTooLargeError
from .formatting import (
    LIST_FIELDS,
    load_name_maps,
    resolve_suggestions,
    slice_content,
    summarize_document,
    summarize_note,
    summarize_object,
    summarize_task,
)
from .guard import tool_errors

log = logging.getLogger(__name__)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)

Ordering = Literal[
    "relevance",
    "-created",
    "created",
    "-added",
    "added",
    "-modified",
    "modified",
    "title",
    "-title",
    "archive_serial_number",
    "-archive_serial_number",
]
ObjectTypeArg = Literal[
    "tags", "correspondents", "document_types", "storage_paths", "custom_fields", "saved_views"
]
DOC_NAME_TYPES = ("tags", "correspondents", "document_types", "storage_paths", "custom_fields")

PageArg = Annotated[int, Field(ge=1, description="1-based page number")]
PageSizeArg = Annotated[int, Field(ge=1, le=100, description="Results per page (max 100)")]


def register_read_tools(server: MCPServer, app: AppContext) -> None:  # noqa: C901 - tool table
    client = app.client
    settings = app.settings
    base_url = settings.paperless_url

    @server.tool(title="Server info", annotations=READ_ONLY)
    @tool_errors
    async def get_server_info() -> dict[str, Any]:
        """Show connection status, enabled capabilities and archive statistics.

        Call this first if unsure whether write operations are available.
        """
        stats = await client.statistics()
        return {
            "server": "paperless-ngx-mcp",
            "server_version": __version__,
            "paperless_url": base_url,
            "api_version": settings.paperless_api_version,
            "write_enabled": settings.paperless_enable_write,
            "upload_enabled": settings.upload_enabled,
            "statistics": {
                k: stats.get(k)
                for k in (
                    "documents_total",
                    "documents_inbox",
                    "inbox_tag",
                    "inbox_tags",
                    "character_count",
                    "tag_count",
                    "correspondent_count",
                    "document_type_count",
                    "storage_path_count",
                    "document_file_type_counts",
                )
                if k in stats
            },
        }

    @server.tool(title="Search documents", annotations=READ_ONLY)
    @tool_errors
    async def search_documents(
        query: Annotated[
            str | None,
            Field(
                description=(
                    'Full-text query (Whoosh syntax). Supports words, "quoted phrases", '
                    "AND/OR/NOT, field queries like tag:invoice, correspondent:acme, "
                    "created:[2024 to 2025]. Leave empty to filter only."
                )
            ),
        ] = None,
        title_contains: Annotated[str | None, Field(description="Case-insensitive title substring")] = None,
        content_contains: Annotated[
            str | None, Field(description="Case-insensitive substring of the OCR text (slower than query)")
        ] = None,
        tag_ids_all: Annotated[
            list[int] | None, Field(description="Documents must have ALL of these tag ids")
        ] = None,
        tag_ids_any: Annotated[
            list[int] | None, Field(description="Documents must have AT LEAST ONE of these tag ids")
        ] = None,
        exclude_tag_ids: Annotated[
            list[int] | None, Field(description="Exclude documents with these tags")
        ] = None,
        correspondent_id: Annotated[int | None, Field(description="Correspondent id")] = None,
        document_type_id: Annotated[int | None, Field(description="Document type id")] = None,
        storage_path_id: Annotated[int | None, Field(description="Storage path id")] = None,
        created_from: Annotated[dt.date | None, Field(description="Created on/after (YYYY-MM-DD)")] = None,
        created_to: Annotated[dt.date | None, Field(description="Created on/before (YYYY-MM-DD)")] = None,
        added_from: Annotated[dt.date | None, Field(description="Added on/after (YYYY-MM-DD)")] = None,
        added_to: Annotated[dt.date | None, Field(description="Added on/before (YYYY-MM-DD)")] = None,
        archive_serial_number: Annotated[int | None, Field(description="Exact archive serial number")] = None,
        in_inbox: Annotated[
            bool | None, Field(description="Only documents with (true) / without (false) an inbox tag")
        ] = None,
        ordering: Annotated[
            Ordering, Field(description="Sort order; 'relevance' only applies with a full-text query")
        ] = "relevance",
        page: PageArg = 1,
        page_size: PageSizeArg = 25,
    ) -> dict[str, Any]:
        """Search and filter documents. Returns compact metadata (no full text).

        Use get_document to read the content of a hit. Use list_objects to look up
        tag / correspondent / document type ids by name.
        """
        params: dict[str, Any] = {
            "query": query or None,
            "title__icontains": title_contains,
            "content__icontains": content_contains,
            "tags__id__all": tag_ids_all,
            "tags__id__in": tag_ids_any,
            "tags__id__none": exclude_tag_ids,
            "correspondent__id": correspondent_id,
            "document_type__id": document_type_id,
            "storage_path__id": storage_path_id,
            "created__date__gte": created_from.isoformat() if created_from else None,
            "created__date__lte": created_to.isoformat() if created_to else None,
            "added__date__gte": added_from.isoformat() if added_from else None,
            "added__date__lte": added_to.isoformat() if added_to else None,
            "archive_serial_number": archive_serial_number,
            "is_in_inbox": in_inbox,
        }
        if ordering != "relevance":
            params["ordering"] = ordering
        elif not query:
            params["ordering"] = "-created"
        if not query:
            # Full-text search results carry highlight data that `fields` would strip.
            params["fields"] = list(LIST_FIELDS)

        data = await client.search_documents(params, page=page, page_size=page_size)
        names = await load_name_maps(client, DOC_NAME_TYPES)
        results = [summarize_document(d, names, base_url) for d in data["results"]]
        return {
            "count": data.get("count", len(results)),
            "page": page,
            "page_size": page_size,
            "has_more": bool(data.get("next")),
            "results": results,
        }

    @server.tool(title="Get document", annotations=READ_ONLY)
    @tool_errors
    async def get_document(
        document_id: Annotated[int, Field(ge=1, description="Paperless document id")],
        include_content: Annotated[bool, Field(description="Include the OCR text")] = True,
        content_offset: Annotated[
            int, Field(ge=0, description="Character offset into the text, for paging through long documents")
        ] = 0,
        max_content_chars: Annotated[
            int | None,
            Field(ge=100, description="Max characters of text to return (server default if omitted)"),
        ] = None,
    ) -> dict[str, Any]:
        """Get one document with metadata, notes count and (paged) OCR text."""
        doc = await client.get_document(document_id)
        names = await load_name_maps(client, DOC_NAME_TYPES)
        result = summarize_document(doc, names, base_url)
        result["modified"] = doc.get("modified")
        result["mime_type"] = doc.get("mime_type")
        result["notes_count"] = len(doc.get("notes") or [])
        if doc.get("owner") is not None:
            result["owner_id"] = doc.get("owner")
        if include_content:
            limit = min(
                max_content_chars or settings.paperless_max_content_chars,
                settings.paperless_max_content_chars,
            )
            result.update(slice_content(doc.get("content"), content_offset, limit))
        return result

    @server.tool(title="Download document file", annotations=READ_ONLY)
    @tool_errors
    async def download_document(
        document_id: Annotated[int, Field(ge=1, description="Paperless document id")],
        version: Annotated[
            Literal["archive", "original"],
            Field(
                description="'archive' = searchable PDF/A made by Paperless (falls back to the "
                "original if there is none), 'original' = the file as uploaded"
            ),
        ] = "archive",
    ) -> CallToolResult:
        """Download the document file itself (usually a PDF) as an embedded resource.

        Use this when layout, stamps, signatures or images matter. For the text alone,
        get_document is cheaper. Files above the server's size limit are refused.
        """
        meta = await client.get_document_metadata(document_id)
        original = version == "original" or not meta.get("has_archive_version")
        expected = meta.get("original_size" if original else "archive_size")
        limit_mb = settings.paperless_max_download_mb
        limit = limit_mb * 1_048_576
        if isinstance(expected, int) and expected > limit:
            raise DownloadTooLargeError(document_id, expected, limit_mb)

        response = await client.download_document(document_id, original=original)
        data = response.content
        if len(data) > limit:
            raise DownloadTooLargeError(document_id, len(data), limit_mb)

        mime_type = (response.headers.get("content-type") or "").split(";")[0].strip() or (
            meta.get("original_mime_type") if original else "application/pdf"
        )
        effective = "original" if original else "archive"
        filename = (
            filename_from_disposition(response.headers.get("content-disposition"))
            or (meta.get("original_filename") if original else None)
            or f"document-{document_id}"
        )
        summary: dict[str, Any] = {
            "document_id": document_id,
            "version": effective,
            "filename": filename,
            "mime_type": mime_type,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "url": f"{base_url}/documents/{document_id}/details",
        }
        if effective != version:
            summary["note"] = "No archived version exists; returned the original file."
        log.info(
            "document downloaded",
            extra={"document_id": document_id, "version": effective, "size_bytes": len(data)},
        )
        return CallToolResult(
            content=[
                TextContent(text=json.dumps(summary, ensure_ascii=False)),
                EmbeddedResource(
                    resource=BlobResourceContents(
                        uri=f"paperless://documents/{document_id}/{effective}",
                        mime_type=mime_type,
                        blob=base64.b64encode(data).decode("ascii"),
                    )
                ),
            ],
            structured_content=summary,
        )

    @server.tool(title="Get document notes", annotations=READ_ONLY)
    @tool_errors
    async def get_document_notes(
        document_id: Annotated[int, Field(ge=1, description="Paperless document id")],
    ) -> dict[str, Any]:
        """List the notes attached to a document."""
        notes = await client.get_notes(document_id)
        return {"document_id": document_id, "notes": [summarize_note(n) for n in notes]}

    @server.tool(title="Get file metadata", annotations=READ_ONLY)
    @tool_errors
    async def get_document_metadata(
        document_id: Annotated[int, Field(ge=1, description="Paperless document id")],
    ) -> dict[str, Any]:
        """Technical file metadata: checksums, sizes, MIME types, embedded PDF/EXIF metadata."""
        meta = await client.get_document_metadata(document_id)
        return {"document_id": document_id, **meta}

    @server.tool(title="Get classification suggestions", annotations=READ_ONLY)
    @tool_errors
    async def get_document_suggestions(
        document_id: Annotated[int, Field(ge=1, description="Paperless document id")],
    ) -> dict[str, Any]:
        """Paperless' own matching suggestions (tags, correspondents, types, dates) for a document."""
        raw = await client.get_document_suggestions(document_id)
        names = await load_name_maps(client, ("tags", "correspondents", "document_types", "storage_paths"))
        return {"document_id": document_id, **resolve_suggestions(raw, names)}

    @server.tool(title="List tags, correspondents, types…", annotations=READ_ONLY)
    @tool_errors
    async def list_objects(
        object_type: Annotated[ObjectTypeArg, Field(description="Which kind of object to list")],
        name_contains: Annotated[str | None, Field(description="Case-insensitive name filter")] = None,
        page: PageArg = 1,
        page_size: PageSizeArg = 100,
    ) -> dict[str, Any]:
        """List tags, correspondents, document types, storage paths, custom fields or saved views.

        Use this to translate names into the ids that search_documents expects.
        """
        params: dict[str, Any] = {"name__icontains": name_contains, "ordering": "name"}
        if object_type == "saved_views":
            params = {"ordering": "name"}
        data = await client.list_page(f"/{object_type}/", params, page=page, page_size=page_size)
        results = [summarize_object(object_type, i) for i in data["results"]]
        if object_type == "saved_views" and name_contains:
            needle = name_contains.lower()
            results = [r for r in results if needle in str(r.get("name", "")).lower()]
        return {
            "object_type": object_type,
            "count": data.get("count", len(results)),
            "page": page,
            "has_more": bool(data.get("next")),
            "results": results,
        }

    @server.tool(title="Get processing tasks", annotations=READ_ONLY)
    @tool_errors
    async def get_tasks(
        task_id: Annotated[
            str | None, Field(description="Task UUID, e.g. returned by upload_document")
        ] = None,
        status: Annotated[
            Literal["PENDING", "STARTED", "SUCCESS", "FAILURE", "RETRY", "REVOKED"] | None,
            Field(description="Filter by task status"),
        ] = None,
        limit: Annotated[int, Field(ge=1, le=100, description="Max tasks to return")] = 25,
    ) -> dict[str, Any]:
        """Show consumption / processing tasks, e.g. to check whether an upload finished."""
        data = await client.get_tasks(
            {"task_id": task_id, "status": status, "ordering": "-date_created", "page_size": limit}
        )
        items = data.get("results", []) if isinstance(data, dict) else list(data or [])
        return {"tasks": [summarize_task(t) for t in items[:limit]]}
