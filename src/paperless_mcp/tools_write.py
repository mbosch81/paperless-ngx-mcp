"""Mutating MCP tools.

Edit tools are only registered when ``PAPERLESS_ENABLE_WRITE=true``; the upload
tools also with ``PAPERLESS_ENABLE_UPLOAD=true`` (upload-only mode). Every call
re-checks the policy, validates its input and emits an audit log record. There
are intentionally **no delete tools**.
"""

# NOTE: no ``from __future__ import annotations`` - see tools_read.py.

import datetime as dt
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .context import AppContext
from .formatting import load_name_maps, summarize_document, summarize_note, summarize_object
from .guard import require_upload, require_write, tool_errors
from .logging_setup import audit

MAX_BULK_DOCUMENTS = 100
MAX_LISTED_UPLOADS = 500

WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
LIST_UPLOADS = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)
WRITE_NON_IDEMPOTENT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)

DocIdsArg = Annotated[
    list[int],
    Field(min_length=1, max_length=MAX_BULK_DOCUMENTS, description="Document ids (1-100)"),
]
ClearableField = Literal["correspondent", "document_type", "storage_path", "archive_serial_number"]
CreatableType = Literal["tags", "correspondents", "document_types", "storage_paths"]

MATCH_NONE = 0
MATCH_AUTO = 6


def _validate_ids(ids: list[int] | None, what: str) -> list[int]:
    ids = list(dict.fromkeys(ids or []))
    if any(i < 1 for i in ids):
        raise ToolError(f"{what} must be positive integers")
    return ids


def resolve_upload_path(root: Path, file_path: str, max_bytes: int) -> Path:
    """Resolve ``file_path`` safely inside ``root`` (no traversal, no symlink escape)."""
    candidate = Path(file_path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise ToolError(f"File not found: {file_path}") from exc
    if not resolved.is_relative_to(root):
        raise ToolError("File is outside the configured upload directory")
    if not resolved.is_file():
        raise ToolError(f"Not a regular file: {file_path}")
    size = resolved.stat().st_size
    if size == 0:
        raise ToolError("File is empty")
    if size > max_bytes:
        raise ToolError(f"File exceeds the upload limit of {max_bytes // (1024 * 1024)} MB")
    return resolved


def register_write_tools(server: MCPServer, app: AppContext) -> None:  # noqa: C901 - tool table
    client = app.client
    settings = app.settings
    base_url = settings.paperless_url

    @server.tool(title="Update document metadata", annotations=WRITE)
    @tool_errors
    async def update_document(
        document_id: Annotated[int, Field(ge=1, description="Paperless document id")],
        title: Annotated[str | None, Field(min_length=1, max_length=128)] = None,
        correspondent_id: Annotated[int | None, Field(ge=1)] = None,
        document_type_id: Annotated[int | None, Field(ge=1)] = None,
        storage_path_id: Annotated[int | None, Field(ge=1)] = None,
        created: Annotated[dt.date | None, Field(description="Document date (YYYY-MM-DD)")] = None,
        archive_serial_number: Annotated[int | None, Field(ge=0)] = None,
        tag_ids: Annotated[
            list[int] | None,
            Field(description="REPLACES all tags. Prefer modify_document_tags to add/remove."),
        ] = None,
        clear_fields: Annotated[
            list[ClearableField] | None, Field(description="Fields to unset (set to empty)")
        ] = None,
    ) -> dict[str, Any]:
        """Change metadata of a single document. Only the given fields are modified."""
        require_write(settings, "update_document")
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = title
        if correspondent_id is not None:
            changes["correspondent"] = correspondent_id
        if document_type_id is not None:
            changes["document_type"] = document_type_id
        if storage_path_id is not None:
            changes["storage_path"] = storage_path_id
        if created is not None:
            changes["created"] = created.isoformat()
        if archive_serial_number is not None:
            changes["archive_serial_number"] = archive_serial_number
        if tag_ids is not None:
            changes["tags"] = _validate_ids(tag_ids, "tag_ids")
        for field in clear_fields or []:
            if field in changes:
                raise ToolError(f"'{field}' cannot be set and cleared at the same time")
            changes[field] = None
        if not changes:
            raise ToolError("No changes given")

        updated = await client.update_document(document_id, changes)
        audit("document.update", document_id=document_id, fields=sorted(changes))
        names = await load_name_maps(
            client, ("tags", "correspondents", "document_types", "storage_paths", "custom_fields")
        )
        return {"updated": True, "document": summarize_document(updated, names, base_url)}

    @server.tool(title="Add / remove tags", annotations=WRITE)
    @tool_errors
    async def modify_document_tags(
        document_ids: DocIdsArg,
        add_tag_ids: Annotated[list[int] | None, Field(description="Tag ids to add")] = None,
        remove_tag_ids: Annotated[list[int] | None, Field(description="Tag ids to remove")] = None,
    ) -> dict[str, Any]:
        """Add and/or remove tags on up to 100 documents in one operation."""
        require_write(settings, "modify_document_tags")
        docs = _validate_ids(document_ids, "document_ids")
        add = _validate_ids(add_tag_ids, "add_tag_ids")
        remove = _validate_ids(remove_tag_ids, "remove_tag_ids")
        if not add and not remove:
            raise ToolError("Give add_tag_ids and/or remove_tag_ids")
        if set(add) & set(remove):
            raise ToolError("A tag cannot be added and removed at the same time")
        await client.bulk_edit(docs, "modify_tags", {"add_tags": add, "remove_tags": remove})
        audit("document.modify_tags", document_ids=docs, add=add, remove=remove)
        return {"updated": True, "document_ids": docs, "added": add, "removed": remove}

    @server.tool(title="Bulk assign correspondent / type / path", annotations=WRITE)
    @tool_errors
    async def bulk_assign(
        document_ids: DocIdsArg,
        field: Annotated[
            Literal["correspondent", "document_type", "storage_path"],
            Field(description="Which field to set"),
        ],
        value_id: Annotated[
            int | None, Field(ge=1, description="Object id to assign, or null to clear the field")
        ],
    ) -> dict[str, Any]:
        """Set the correspondent, document type or storage path of up to 100 documents."""
        require_write(settings, "bulk_assign")
        docs = _validate_ids(document_ids, "document_ids")
        await client.bulk_edit(docs, f"set_{field}", {field: value_id})
        audit("document.bulk_assign", document_ids=docs, field=field, value_id=value_id)
        return {"updated": True, "document_ids": docs, "field": field, "value_id": value_id}

    @server.tool(title="Add note", annotations=WRITE_NON_IDEMPOTENT)
    @tool_errors
    async def add_document_note(
        document_id: Annotated[int, Field(ge=1, description="Paperless document id")],
        note: Annotated[str, Field(min_length=1, max_length=10_000, description="Note text")],
    ) -> dict[str, Any]:
        """Attach a note to a document."""
        require_write(settings, "add_document_note")
        notes = await client.add_note(document_id, note)
        audit("document.add_note", document_id=document_id, chars=len(note))
        return {"document_id": document_id, "notes": [summarize_note(n) for n in notes]}

    @server.tool(title="Create tag / correspondent / type / path", annotations=WRITE_NON_IDEMPOTENT)
    @tool_errors
    async def create_object(
        object_type: Annotated[CreatableType, Field(description="Kind of object to create")],
        name: Annotated[str, Field(min_length=1, max_length=128)],
        auto_match: Annotated[
            bool,
            Field(description="Let Paperless auto-assign it to new documents (matching 'Auto')"),
        ] = False,
        color: Annotated[
            str | None,
            Field(pattern=r"^#[0-9a-fA-F]{6}$", description="Tags only: colour as #rrggbb"),
        ] = None,
        parent_tag_id: Annotated[int | None, Field(ge=1, description="Tags only: parent tag")] = None,
        path: Annotated[
            str | None,
            Field(description="Storage paths only (required): template, e.g. {{ created_year }}/{{ title }}"),
        ] = None,
    ) -> dict[str, Any]:
        """Create a new tag, correspondent, document type or storage path."""
        require_write(settings, "create_object")
        payload: dict[str, Any] = {
            "name": name,
            "matching_algorithm": MATCH_AUTO if auto_match else MATCH_NONE,
        }
        if object_type == "tags":
            if color:
                payload["color"] = color
            if parent_tag_id:
                payload["parent"] = parent_tag_id
        elif color or parent_tag_id:
            raise ToolError("color and parent_tag_id are only valid for tags")
        if object_type == "storage_paths":
            if not path:
                raise ToolError("path is required for storage_paths")
            payload["path"] = path
        elif path:
            raise ToolError("path is only valid for storage_paths")

        created = await client.create_object(object_type, payload)
        audit("object.create", object_type=object_type, object_id=created.get("id"), object_name=name)
        return {"created": True, "object_type": object_type, "object": summarize_object(object_type, created)}


def register_upload_tools(server: MCPServer, app: AppContext) -> None:
    """Upload tools: registered with PAPERLESS_ENABLE_UPLOAD or PAPERLESS_ENABLE_WRITE.

    Upload-only mode lets an assistant add new documents without being able to
    change existing ones.
    """
    client = app.client
    settings = app.settings
    upload_root = settings.paperless_upload_dir
    if not settings.upload_enabled or upload_root is None:
        return
    max_bytes = settings.paperless_max_upload_mb * 1024 * 1024

    @server.tool(title="List files in the upload directory", annotations=LIST_UPLOADS)
    @tool_errors
    async def list_upload_files(
        limit: Annotated[int, Field(ge=1, le=MAX_LISTED_UPLOADS, description="Max files to list")] = 100,
    ) -> dict[str, Any]:
        """List files waiting in the upload directory (newest first), for upload_document."""
        require_upload(settings)
        files: list[dict[str, Any]] = []
        total = 0
        for path in upload_root.rglob("*"):
            rel = path.relative_to(upload_root)
            if any(part.startswith(".") for part in rel.parts) or not path.is_file() or path.is_symlink():
                continue
            total += 1
            stat = path.stat()
            files.append(
                {
                    "file_path": rel.as_posix(),
                    "size_bytes": stat.st_size,
                    "modified": dt.datetime.fromtimestamp(stat.st_mtime, tz=dt.UTC).isoformat(),
                    "too_large": stat.st_size > max_bytes,
                }
            )
        files.sort(key=lambda f: f["modified"], reverse=True)
        return {
            "upload_dir": str(upload_root),
            "total": total,
            "max_upload_mb": settings.paperless_max_upload_mb,
            "files": files[:limit],
        }

    @server.tool(title="Upload document", annotations=WRITE_NON_IDEMPOTENT)
    @tool_errors
    async def upload_document(
        file_path: Annotated[
            str,
            Field(description=f"Path of the file, relative to the upload directory ({upload_root})"),
        ],
        title: Annotated[str | None, Field(max_length=128)] = None,
        correspondent_id: Annotated[int | None, Field(ge=1)] = None,
        document_type_id: Annotated[int | None, Field(ge=1)] = None,
        storage_path_id: Annotated[int | None, Field(ge=1)] = None,
        tag_ids: Annotated[list[int] | None, Field(description="Tags to assign")] = None,
        created: Annotated[dt.date | None, Field(description="Document date (YYYY-MM-DD)")] = None,
        archive_serial_number: Annotated[int | None, Field(ge=0)] = None,
    ) -> dict[str, Any]:
        """Upload a file from the upload directory for consumption.

        Processing is asynchronous: poll get_tasks with the returned task_id.
        Confirm with the user before uploading; the file stays in the upload directory.
        """
        require_upload(settings)
        resolved = resolve_upload_path(upload_root, file_path, max_bytes)
        fields: dict[str, Any] = {
            "title": title,
            "correspondent": correspondent_id,
            "document_type": document_type_id,
            "storage_path": storage_path_id,
            "tags": _validate_ids(tag_ids, "tag_ids") or None,
            "created": created.isoformat() if created else None,
            "archive_serial_number": archive_serial_number,
        }
        task_id = await client.upload_document(resolved, fields)
        audit("document.upload", file=resolved.name, size=resolved.stat().st_size, task_id=task_id)
        return {"queued": True, "task_id": task_id, "file": resolved.name}
