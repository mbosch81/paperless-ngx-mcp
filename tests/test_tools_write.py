from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from mcp import Client

from paperless_mcp.client import PaperlessClient
from paperless_mcp.config import Settings
from paperless_mcp.errors import UploadDisabledError, WriteDisabledError
from paperless_mcp.guard import require_upload, require_write
from paperless_mcp.server import create_server

from .conftest import DOCUMENT, FakePaperless, make_settings
from .test_tools_read import READ_TOOLS, WRITE_TOOLS, call, call_error

pytestmark = pytest.mark.anyio


@pytest.fixture
def upload_dir(tmp_path: Path) -> Path:
    d = tmp_path / "uploads"
    d.mkdir()
    return d


@pytest.fixture
def write_settings(upload_dir: Path) -> Settings:
    return make_settings(paperless_enable_write=True, paperless_upload_dir=upload_dir)


@pytest.fixture
async def mcp(
    write_settings: Settings, client_factory: Callable[[Settings], PaperlessClient]
) -> AsyncIterator[Client]:
    server = create_server(write_settings, client_factory(write_settings))
    async with Client(server) as c:
        yield c


async def test_write_tools_registered_when_enabled(mcp: Client) -> None:
    tools = {t.name: t for t in (await mcp.list_tools()).tools}
    assert set(tools) >= WRITE_TOOLS
    for name in WRITE_TOOLS:
        ann = tools[name].annotations
        assert ann is not None
        assert ann.read_only_hint is False
        assert ann.destructive_hint is False
    assert not any("delete" in name for name in tools)


async def test_upload_tool_hidden_without_upload_dir(
    client_factory: Callable[[Settings], PaperlessClient],
) -> None:
    s = make_settings(paperless_enable_write=True)
    async with Client(create_server(s, client_factory(s))) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert "upload_document" not in names
    assert "update_document" in names


def test_require_write_guard() -> None:
    with pytest.raises(WriteDisabledError, match="read-only"):
        require_write(make_settings(), "x")
    require_write(make_settings(paperless_enable_write=True), "x")


async def test_update_document_sends_only_changes(
    mcp: Client, fake: FakePaperless, caplog: pytest.LogCaptureFixture
) -> None:
    fake.json("PATCH", "/api/documents/42/", {**DOCUMENT, "title": "New"})
    with caplog.at_level(logging.INFO, logger="paperless_mcp.audit"):
        out = await call(
            mcp,
            "update_document",
            {"document_id": 42, "title": "New", "created": "2025-03-01", "clear_fields": ["storage_path"]},
        )
    body = fake.body(fake.last("PATCH", "/api/documents/42/"))
    assert body == {"title": "New", "created": "2025-03-01", "storage_path": None}
    assert out["document"]["title"] == "New"
    audit = [r for r in caplog.records if r.name == "paperless_mcp.audit"]
    assert audit
    assert audit[0].getMessage() == "document.update"


async def test_update_document_requires_changes(mcp: Client) -> None:
    assert "No changes" in await call_error(mcp, "update_document", {"document_id": 42})


async def test_update_document_set_and_clear_conflict(mcp: Client) -> None:
    msg = await call_error(
        mcp,
        "update_document",
        {"document_id": 42, "correspondent_id": 1, "clear_fields": ["correspondent"]},
    )
    assert "set and cleared" in msg


async def test_update_document_replaces_tags(mcp: Client, fake: FakePaperless) -> None:
    fake.json("PATCH", "/api/documents/42/", DOCUMENT)
    await call(mcp, "update_document", {"document_id": 42, "tag_ids": [1, 1, 2]})
    assert fake.body(fake.last("PATCH", "/api/documents/42/")) == {"tags": [1, 2]}


async def test_modify_tags(mcp: Client, fake: FakePaperless) -> None:
    fake.json("POST", "/api/documents/bulk_edit/", {"result": "OK"})
    out = await call(
        mcp, "modify_document_tags", {"document_ids": [1, 2, 2], "add_tag_ids": [5], "remove_tag_ids": [6]}
    )
    body = fake.body(fake.last("POST", "/api/documents/bulk_edit/"))
    assert body == {
        "documents": [1, 2],
        "method": "modify_tags",
        "parameters": {"add_tags": [5], "remove_tags": [6]},
    }
    assert out["document_ids"] == [1, 2]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"document_ids": [1]}, "add_tag_ids and/or remove_tag_ids"),
        ({"document_ids": [1], "add_tag_ids": [1], "remove_tag_ids": [1]}, "added and removed"),
        ({"document_ids": [1], "add_tag_ids": [-1]}, "positive"),
        ({"document_ids": [], "add_tag_ids": [1]}, "document_ids"),
        ({"document_ids": list(range(1, 102)), "add_tag_ids": [1]}, "document_ids"),
    ],
)
async def test_modify_tags_validation(mcp: Client, args: dict[str, object], message: str) -> None:
    assert message in await call_error(mcp, "modify_document_tags", args)


@pytest.mark.parametrize("value_id", [7, None])
async def test_bulk_assign(mcp: Client, fake: FakePaperless, value_id: int | None) -> None:
    fake.json("POST", "/api/documents/bulk_edit/", {"result": "OK"})
    await call(mcp, "bulk_assign", {"document_ids": [3], "field": "document_type", "value_id": value_id})
    body = fake.body(fake.last("POST", "/api/documents/bulk_edit/"))
    assert body["method"] == "set_document_type"
    assert body["parameters"] == {"document_type": value_id}


async def test_add_note(mcp: Client, fake: FakePaperless) -> None:
    fake.json("POST", "/api/documents/42/notes/", [{"id": 9, "note": "checked", "user": 1}])
    out = await call(mcp, "add_document_note", {"document_id": 42, "note": "checked"})
    assert fake.body(fake.last("POST", "/api/documents/42/notes/")) == {"note": "checked"}
    assert out["notes"][0]["note"] == "checked"


async def test_create_tag(mcp: Client, fake: FakePaperless) -> None:
    fake.json("POST", "/api/tags/", {"id": 77, "name": "Tax 2025", "color": "#112233"}, status=201)
    out = await call(
        mcp,
        "create_object",
        {"object_type": "tags", "name": "Tax 2025", "color": "#112233", "parent_tag_id": 1},
    )
    body = fake.body(fake.last("POST", "/api/tags/"))
    assert body == {"name": "Tax 2025", "matching_algorithm": 0, "color": "#112233", "parent": 1}
    assert out["object"]["id"] == 77


async def test_create_correspondent_auto_match(mcp: Client, fake: FakePaperless) -> None:
    fake.json("POST", "/api/correspondents/", {"id": 5, "name": "X"}, status=201)
    await call(mcp, "create_object", {"object_type": "correspondents", "name": "X", "auto_match": True})
    assert fake.body(fake.last("POST", "/api/correspondents/"))["matching_algorithm"] == 6


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"object_type": "correspondents", "name": "X", "color": "#000000"}, "only valid for tags"),
        ({"object_type": "storage_paths", "name": "X"}, "path is required"),
        ({"object_type": "tags", "name": "X", "path": "a/b"}, "only valid for storage_paths"),
        ({"object_type": "tags", "name": "X", "color": "red"}, "color"),
    ],
)
async def test_create_object_validation(mcp: Client, args: dict[str, object], message: str) -> None:
    assert message in await call_error(mcp, "create_object", args)


async def test_create_storage_path(mcp: Client, fake: FakePaperless) -> None:
    fake.json("POST", "/api/storage_paths/", {"id": 8, "name": "Y", "path": "{{ title }}"}, status=201)
    out = await call(
        mcp, "create_object", {"object_type": "storage_paths", "name": "Y", "path": "{{ title }}"}
    )
    assert out["object"]["path"] == "{{ title }}"


async def test_upload_document(mcp: Client, fake: FakePaperless, upload_dir: Path) -> None:
    (upload_dir / "sub").mkdir()
    (upload_dir / "sub" / "scan.pdf").write_bytes(b"%PDF-1.7 data")
    fake.json("POST", "/api/documents/post_document/", "task-123")
    out = await call(
        mcp,
        "upload_document",
        {"file_path": "sub/scan.pdf", "title": "Scan", "tag_ids": [1], "created": "2025-05-05"},
    )
    assert out == {"queued": True, "task_id": "task-123", "file": "scan.pdf"}
    body = fake.last("POST", "/api/documents/post_document/").content
    assert b"2025-05-05" in body
    assert b'name="tags"' in body


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("../outside.pdf", "outside the configured upload directory"),
        ("missing.pdf", "File not found"),
        ("empty.pdf", "File is empty"),
        (".", "Not a regular file"),
    ],
)
async def test_upload_rejects_bad_paths(mcp: Client, upload_dir: Path, path: str, message: str) -> None:
    (upload_dir.parent / "outside.pdf").write_bytes(b"x")
    (upload_dir / "empty.pdf").write_bytes(b"")
    assert message in await call_error(mcp, "upload_document", {"file_path": path})


async def test_upload_rejects_absolute_path_outside(mcp: Client, tmp_path: Path) -> None:
    other = tmp_path / "elsewhere.pdf"
    other.write_bytes(b"x")
    msg = await call_error(mcp, "upload_document", {"file_path": str(other)})
    assert "outside" in msg


async def test_upload_size_limit(
    client_factory: Callable[[Settings], PaperlessClient], upload_dir: Path
) -> None:
    s = make_settings(paperless_enable_write=True, paperless_upload_dir=upload_dir, paperless_max_upload_mb=1)
    (upload_dir / "big.pdf").write_bytes(b"0" * (1024 * 1024 + 1))
    async with Client(create_server(s, client_factory(s))) as c:
        result = await c.call_tool("upload_document", {"file_path": "big.pdf"})
    assert result.is_error
    assert "upload limit" in result.content[0].text  # type: ignore[union-attr]


# --------------------------------------------------------------------------- upload-only mode
UPLOAD_TOOLS = {"list_upload_files", "upload_document"}


@pytest.fixture
async def upload_only(
    upload_dir: Path, client_factory: Callable[[Settings], PaperlessClient]
) -> AsyncIterator[Client]:
    s = make_settings(paperless_enable_upload=True, paperless_upload_dir=upload_dir)
    async with Client(create_server(s, client_factory(s))) as c:
        yield c


async def test_upload_only_mode_exposes_no_edit_tools(upload_only: Client) -> None:
    tools = {t.name: t for t in (await upload_only.list_tools()).tools}
    assert set(tools) == READ_TOOLS | UPLOAD_TOOLS
    assert tools["list_upload_files"].annotations.read_only_hint is True  # type: ignore[union-attr]
    assert tools["upload_document"].annotations.read_only_hint is False  # type: ignore[union-attr]


async def test_upload_only_mode_uploads(upload_only: Client, fake: FakePaperless, upload_dir: Path) -> None:
    (upload_dir / "scan.pdf").write_bytes(b"%PDF-1.7 data")
    fake.json("POST", "/api/documents/post_document/", "task-9")
    out = await call(upload_only, "upload_document", {"file_path": "scan.pdf", "title": "Scan"})
    assert out == {"queued": True, "task_id": "task-9", "file": "scan.pdf"}
    fake.json("GET", "/api/statistics/", {"documents_total": 1})
    info = await call(upload_only, "get_server_info")
    assert info["write_enabled"] is False
    assert info["upload_enabled"] is True


async def test_list_upload_files(upload_only: Client, upload_dir: Path) -> None:
    (upload_dir / "old.pdf").write_bytes(b"1")
    (upload_dir / "sub").mkdir()
    (upload_dir / "sub" / "new.pdf").write_bytes(b"22")
    (upload_dir / ".hidden.pdf").write_bytes(b"x")
    (upload_dir / ".trash").mkdir()
    (upload_dir / ".trash" / "gone.pdf").write_bytes(b"x")
    os.utime(upload_dir / "old.pdf", (1_700_000_000, 1_700_000_000))
    os.utime(upload_dir / "sub" / "new.pdf", (1_800_000_000, 1_800_000_000))

    out = await call(upload_only, "list_upload_files")
    assert out["total"] == 2
    assert [f["file_path"] for f in out["files"]] == ["sub/new.pdf", "old.pdf"]
    assert out["files"][0]["size_bytes"] == 2
    assert out["files"][0]["too_large"] is False

    limited = await call(upload_only, "list_upload_files", {"limit": 1})
    assert limited["total"] == 2
    assert len(limited["files"]) == 1


async def test_list_upload_files_flags_too_large(
    upload_dir: Path, client_factory: Callable[[Settings], PaperlessClient]
) -> None:
    s = make_settings(
        paperless_enable_upload=True, paperless_upload_dir=upload_dir, paperless_max_upload_mb=1
    )
    (upload_dir / "big.pdf").write_bytes(b"0" * (1024 * 1024 + 1))
    async with Client(create_server(s, client_factory(s))) as c:
        out = await call(c, "list_upload_files")
    assert out["files"][0]["too_large"] is True


def test_require_upload_rejects_when_disabled() -> None:
    with pytest.raises(UploadDisabledError, match="PAPERLESS_ENABLE_UPLOAD"):
        require_upload(make_settings())
