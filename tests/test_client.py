from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from paperless_mcp.client import PaperlessClient, _clean_params, build_tls_verify
from paperless_mcp.errors import (
    PaperlessAPIError,
    PaperlessAuthError,
    PaperlessConnectionError,
    PaperlessNotFoundError,
    PaperlessValidationError,
)

from .conftest import FakePaperless, SleepRecorder, make_settings, paginated

pytestmark = pytest.mark.anyio


async def test_sends_token_version_and_user_agent(client: PaperlessClient, fake: FakePaperless) -> None:
    await client.get_document(42)
    req = fake.last("GET", "/api/documents/42/")
    assert req.headers["Authorization"] == "Token test-token"
    assert req.headers["Accept"] == "application/json; version=9"
    assert req.headers["User-Agent"].startswith("paperless-ngx-mcp/")


def test_clean_params() -> None:
    assert _clean_params({"a": None, "b": [1, 2], "c": [], "d": True, "e": False, "f": "x", "g": 0}) == {
        "b": "1,2",
        "d": "true",
        "e": "false",
        "f": "x",
        "g": 0,
    }
    assert _clean_params(None) == {}


async def test_retries_idempotent_requests_on_503(
    client: PaperlessClient, fake: FakePaperless, sleeps: SleepRecorder
) -> None:
    fake.add(
        "GET",
        "/api/statistics/",
        httpx.Response(503),
        httpx.Response(200, json={"documents_total": 5}),
    )
    assert (await client.statistics())["documents_total"] == 5
    assert len(sleeps.calls) == 1


async def test_honours_retry_after_on_429(
    client: PaperlessClient, fake: FakePaperless, sleeps: SleepRecorder
) -> None:
    fake.add(
        "POST",
        "/api/documents/bulk_edit/",
        httpx.Response(429, headers={"Retry-After": "2"}),
        httpx.Response(200, json={"result": "OK"}),
    )
    await client.bulk_edit([1], "modify_tags", {"add_tags": [1], "remove_tags": []})
    assert sleeps.calls == [2.0]


async def test_does_not_retry_non_idempotent_on_5xx(
    client: PaperlessClient, fake: FakePaperless, sleeps: SleepRecorder
) -> None:
    fake.add("POST", "/api/documents/42/notes/", httpx.Response(503))
    with pytest.raises(PaperlessAPIError) as info:
        await client.add_note(42, "x")
    assert info.value.status_code == 503
    assert sleeps.calls == []


async def test_gives_up_after_max_retries(
    client: PaperlessClient, fake: FakePaperless, sleeps: SleepRecorder
) -> None:
    fake.add("GET", "/api/statistics/", httpx.Response(502))
    with pytest.raises(PaperlessAPIError, match="HTTP 502"):
        await client.statistics()
    assert len(sleeps.calls) == 2  # max_retries=2 -> 3 attempts


async def test_connection_errors_are_retried_then_raised(sleeps: SleepRecorder) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = PaperlessClient(make_settings(), transport=httpx.MockTransport(boom), sleep=sleeps)
    with pytest.raises(PaperlessConnectionError, match="Cannot connect"):
        await client.statistics()
    assert len(sleeps.calls) == 2
    await client.aclose()


async def test_read_timeout_is_not_retried_for_post(sleeps: SleepRecorder) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = PaperlessClient(make_settings(), transport=httpx.MockTransport(slow), sleep=sleeps)
    with pytest.raises(PaperlessConnectionError, match="Timeout"):
        await client.add_note(1, "x")
    assert sleeps.calls == []
    with pytest.raises(PaperlessConnectionError, match="Timeout"):
        await client.statistics()
    assert len(sleeps.calls) == 2
    await client.aclose()


async def test_other_transport_errors(sleeps: SleepRecorder) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("bad", request=request)

    client = PaperlessClient(make_settings(), transport=httpx.MockTransport(broken), sleep=sleeps)
    with pytest.raises(PaperlessConnectionError, match="Transport error"):
        await client.statistics()
    await client.aclose()


@pytest.mark.parametrize(
    ("status", "exc"),
    [
        (401, PaperlessAuthError),
        (403, PaperlessAuthError),
        (404, PaperlessNotFoundError),
        (400, PaperlessValidationError),
        (500, PaperlessAPIError),
    ],
)
async def test_error_mapping(
    client: PaperlessClient, fake: FakePaperless, status: int, exc: type[Exception]
) -> None:
    fake.json("GET", "/api/documents/7/", {"detail": "nope"}, status=status)
    with pytest.raises(exc, match="nope"):
        await client.get_document(7)


async def test_validation_error_detail_is_flattened(client: PaperlessClient, fake: FakePaperless) -> None:
    fake.json("PATCH", "/api/documents/42/", {"title": ["too long"]}, status=400)
    with pytest.raises(PaperlessValidationError, match="title"):
        await client.update_document(42, {"title": "x" * 500})


async def test_html_error_pages_are_not_leaked(client: PaperlessClient, fake: FakePaperless) -> None:
    fake.add("GET", "/api/documents/9/", httpx.Response(500, text="<html><body>Traceback…</body></html>"))
    with pytest.raises(PaperlessAPIError) as info:
        await client.get_document(9)
    assert "<html" not in str(info.value)
    assert "Traceback" not in str(info.value)


async def test_list_all_follows_pagination(client: PaperlessClient, fake: FakePaperless) -> None:
    pages = iter(
        [
            paginated([{"id": 1, "name": "a"}], next_url="https://paperless.test/api/tags/?page=2"),
            paginated([{"id": 2, "name": "b"}]),
        ]
    )
    fake.add("GET", "/api/tags/", lambda _: httpx.Response(200, json=next(pages)))
    items = await client.list_all("/tags/")
    assert [i["id"] for i in items] == [1, 2]


async def test_list_page_rejects_non_paginated(client: PaperlessClient, fake: FakePaperless) -> None:
    fake.json("GET", "/api/weird/", ["x"])
    with pytest.raises(PaperlessAPIError, match="not a paginated"):
        await client.list_page("/weird/")


async def test_list_page_clamps_page_size(client: PaperlessClient, fake: FakePaperless) -> None:
    await client.list_page("/tags/", page=0, page_size=10_000)
    params = fake.last("GET", "/api/tags/").url.params
    assert params["page"] == "1"
    assert params["page_size"] == "100"


async def test_name_map_is_cached_and_invalidated(client: PaperlessClient, fake: FakePaperless) -> None:
    assert (await client.name_map("tags"))[1] == "Invoice"
    await client.name_map("tags")
    assert sum(r.url.path == "/api/tags/" for r in fake.requests) == 1
    fake.json("POST", "/api/tags/", {"id": 3, "name": "New"}, status=201)
    await client.create_object("tags", {"name": "New"})
    await client.name_map("tags")
    assert sum(r.url.path == "/api/tags/" and r.method == "GET" for r in fake.requests) == 2


async def test_name_map_without_cache(fake: FakePaperless, sleeps: SleepRecorder) -> None:
    client = PaperlessClient(
        make_settings(paperless_cache_ttl=0), transport=httpx.MockTransport(fake), sleep=sleeps
    )
    await client.name_map("tags")
    await client.name_map("tags")
    assert sum(r.url.path == "/api/tags/" for r in fake.requests) == 2
    await client.aclose()


async def test_notes_accepts_list_and_paginated(client: PaperlessClient, fake: FakePaperless) -> None:
    fake.json("GET", "/api/documents/42/notes/", [{"id": 1, "note": "a"}])
    assert len(await client.get_notes(42)) == 1
    fake.json("GET", "/api/documents/42/notes/", paginated([{"id": 1}, {"id": 2}]))
    assert len(await client.get_notes(42)) == 2
    fake.json("POST", "/api/documents/42/notes/", paginated([{"id": 3}]))
    assert len(await client.add_note(42, "x")) == 1


async def test_upload_document_multipart(
    client: PaperlessClient, fake: FakePaperless, tmp_path: Path
) -> None:
    f = tmp_path / "scan.pdf"
    f.write_bytes(b"%PDF-1.4 test")
    fake.json("POST", "/api/documents/post_document/", "c0ffee-uuid")
    task = await client.upload_document(f, {"title": "T", "tags": [1, 2], "correspondent": None})
    assert task == "c0ffee-uuid"
    req = fake.last("POST", "/api/documents/post_document/")
    body = req.content
    assert b'name="title"' in body
    assert body.count(b'name="tags"') == 2
    assert b'name="correspondent"' not in body
    assert b'filename="scan.pdf"' in body


def test_tls_verify_options() -> None:
    import ssl

    import certifi

    assert build_tls_verify(make_settings()) is True
    assert build_tls_verify(make_settings(paperless_verify_tls=False)) is False
    ctx = build_tls_verify(make_settings(paperless_ca_bundle=Path(certifi.where())))
    assert isinstance(ctx, ssl.SSLContext)


async def test_context_manager_closes() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(200))
    async with PaperlessClient(make_settings(), transport=transport) as c:
        assert isinstance(c, PaperlessClient)
    assert c._http.is_closed
