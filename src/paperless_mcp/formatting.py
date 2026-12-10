"""Pure helpers that turn raw Paperless-ngx payloads into compact, LLM-friendly dicts."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from .client import PaperlessClient
from .errors import PaperlessMCPError

log = logging.getLogger(__name__)

NameMaps = dict[str, dict[int, str]]

# Fields requested from /documents/ for list views (keeps the large `content` out).
LIST_FIELDS: tuple[str, ...] = (
    "id",
    "title",
    "created",
    "created_date",
    "added",
    "modified",
    "correspondent",
    "document_type",
    "storage_path",
    "tags",
    "archive_serial_number",
    "original_file_name",
    "page_count",
    "mime_type",
    "custom_fields",
)


async def load_name_maps(client: PaperlessClient, types: Iterable[str]) -> NameMaps:
    """Fetch id->name maps; failures degrade gracefully to ids only."""
    maps: NameMaps = {}
    for object_type in types:
        try:
            maps[object_type] = await client.name_map(object_type)
        except PaperlessMCPError as exc:
            log.warning("name lookup failed", extra={"object_type": object_type, "error": str(exc)})
            maps[object_type] = {}
    return maps


def _ref(object_id: Any, names: dict[int, str]) -> dict[str, Any] | None:
    if object_id is None:
        return None
    oid = int(object_id)
    return {"id": oid, "name": names.get(oid)}


def document_url(base_url: str, document_id: int) -> str:
    return f"{base_url}/documents/{document_id}/details"


def summarize_document(doc: dict[str, Any], names: NameMaps, base_url: str) -> dict[str, Any]:
    """Compact representation of a document without its full text."""
    doc_id = int(doc["id"])
    summary: dict[str, Any] = {
        "id": doc_id,
        "title": doc.get("title"),
        "created": doc.get("created_date") or doc.get("created"),
        "added": doc.get("added"),
        "correspondent": _ref(doc.get("correspondent"), names.get("correspondents", {})),
        "document_type": _ref(doc.get("document_type"), names.get("document_types", {})),
        "storage_path": _ref(doc.get("storage_path"), names.get("storage_paths", {})),
        "tags": [_ref(t, names.get("tags", {})) for t in doc.get("tags") or []],
        "archive_serial_number": doc.get("archive_serial_number"),
        "original_file_name": doc.get("original_file_name"),
        "page_count": doc.get("page_count"),
        "url": document_url(base_url, doc_id),
    }
    custom = doc.get("custom_fields") or []
    if custom:
        field_names = names.get("custom_fields", {})
        summary["custom_fields"] = [
            {"field_id": cf.get("field"), "name": field_names.get(int(cf["field"])), "value": cf.get("value")}
            for cf in custom
            if cf.get("field") is not None
        ]
    hit = doc.get("__search_hit__")
    if isinstance(hit, dict):
        summary["search_hit"] = {
            "score": hit.get("score"),
            "rank": hit.get("rank"),
            "highlights": hit.get("highlights"),
            "note_highlights": hit.get("note_highlights"),
        }
    return {k: v for k, v in summary.items() if v is not None and v != []}


def slice_content(content: str | None, offset: int, limit: int) -> dict[str, Any]:
    """Return a window of the OCR text so large documents can be paged through."""
    text = content or ""
    total = len(text)
    offset = max(0, min(offset, total))
    end = min(total, offset + limit)
    return {
        "content": text[offset:end],
        "content_offset": offset,
        "content_length": total,
        "content_truncated": end < total,
        "next_content_offset": end if end < total else None,
    }


def summarize_note(note: dict[str, Any]) -> dict[str, Any]:
    user = note.get("user")
    username = user.get("username") if isinstance(user, dict) else user
    return {
        "id": note.get("id"),
        "note": note.get("note"),
        "created": note.get("created"),
        "user": username,
    }


def summarize_object(object_type: str, item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"id": item.get("id"), "name": item.get("name")}
    if "document_count" in item:
        out["document_count"] = item["document_count"]
    if object_type == "tags":
        out.update(
            color=item.get("color"),
            is_inbox_tag=item.get("is_inbox_tag"),
            parent=item.get("parent"),
        )
    elif object_type == "storage_paths":
        out["path"] = item.get("path")
    elif object_type == "custom_fields":
        out["data_type"] = item.get("data_type")
        extra = item.get("extra_data")
        if extra:
            out["extra_data"] = extra
    elif object_type == "saved_views":
        out.update(
            show_on_dashboard=item.get("show_on_dashboard"),
            show_in_sidebar=item.get("show_in_sidebar"),
            filter_rules=item.get("filter_rules"),
        )
    if object_type in {"tags", "correspondents", "document_types", "storage_paths"}:
        out["matching_algorithm"] = item.get("matching_algorithm")
        if item.get("match"):
            out["match"] = item.get("match")
    return {k: v for k, v in out.items() if v is not None}


def summarize_task(task: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id",
        "task_id",
        "task_name",
        "task_file_name",
        "type",
        "status",
        "result",
        "date_created",
        "date_done",
        "acknowledged",
        "related_document",
    )
    return {k: task[k] for k in keys if task.get(k) is not None}


def resolve_suggestions(suggestions: dict[str, Any], names: NameMaps) -> dict[str, Any]:
    mapping = {
        "correspondents": "correspondents",
        "tags": "tags",
        "document_types": "document_types",
        "storage_paths": "storage_paths",
    }
    out: dict[str, Any] = {}
    for key, object_type in mapping.items():
        ids = suggestions.get(key) or []
        out[key] = [_ref(i, names.get(object_type, {})) for i in ids]
    if suggestions.get("dates"):
        out["dates"] = suggestions["dates"]
    return out
