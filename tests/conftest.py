from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpx
import pytest

from paperless_mcp.client import PaperlessClient
from paperless_mcp.config import Settings, load_settings

BASE_URL = "https://paperless.test"

Responder = httpx.Response | Callable[[httpx.Request], httpx.Response]


class FakePaperless:
    """Minimal in-memory stand-in for the Paperless-ngx REST API."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], list[Responder]] = {}
        self.requests: list[httpx.Request] = []

    def add(self, method: str, path: str, *responses: Responder) -> None:
        """Register responses for ``method path``; the last one repeats."""
        self.routes[(method.upper(), path)] = list(responses)

    def json(self, method: str, path: str, payload: Any, status: int = 200) -> None:
        self.add(method, path, httpx.Response(status, json=payload))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, request.url.path)
        queue = self.routes.get(key)
        if not queue:
            return httpx.Response(404, json={"detail": "Not found."})
        responder = queue.pop(0) if len(queue) > 1 else queue[0]
        return responder(request) if callable(responder) else responder

    # helpers ---------------------------------------------------------------
    def last(self, method: str | None = None, path: str | None = None) -> httpx.Request:
        for req in reversed(self.requests):
            if (method is None or req.method == method) and (path is None or req.url.path == path):
                return req
        raise AssertionError(f"no request {method} {path}")

    @staticmethod
    def body(request: httpx.Request) -> Any:
        return json.loads(request.content)


def paginated(results: list[dict[str, Any]], next_url: str | None = None) -> dict[str, Any]:
    return {"count": len(results), "next": next_url, "previous": None, "results": results}


TAXONOMY: dict[str, list[dict[str, Any]]] = {
    "tags": [
        {"id": 1, "name": "Invoice", "color": "#ff0000", "is_inbox_tag": False, "document_count": 3},
        {"id": 2, "name": "Inbox", "color": "#00ff00", "is_inbox_tag": True, "document_count": 1},
    ],
    "correspondents": [{"id": 10, "name": "ACME Corp", "document_count": 2}],
    "document_types": [{"id": 20, "name": "Invoice", "document_count": 2}],
    "storage_paths": [{"id": 30, "name": "Finance", "path": "{{ created_year }}/{{ title }}"}],
    "custom_fields": [{"id": 40, "name": "Amount", "data_type": "monetary"}],
}

DOCUMENT: dict[str, Any] = {
    "id": 42,
    "title": "Invoice 2025-001",
    "content": "Lorem ipsum " * 100,
    "created": "2025-01-15",
    "created_date": "2025-01-15",
    "added": "2025-01-16T10:00:00+01:00",
    "modified": "2025-01-16T10:05:00+01:00",
    "correspondent": 10,
    "document_type": 20,
    "storage_path": 30,
    "tags": [1, 2],
    "archive_serial_number": 1001,
    "original_file_name": "scan.pdf",
    "page_count": 2,
    "mime_type": "application/pdf",
    "owner": 3,
    "notes": [{"id": 1}],
    "custom_fields": [{"field": 40, "value": "EUR123.45"}],
}


@pytest.fixture
def anyio_backend() -> str:
    """Async tests run via the anyio plugin (``pytestmark = pytest.mark.anyio``).

    anyio keeps async fixtures and the test in one runner task, which the MCP
    SDK's cancel scopes require.
    """
    return "asyncio"


@pytest.fixture(autouse=True)
def _isolate_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """Never pick up a developer's real environment or .env during unit tests."""
    import os

    if request.node.get_closest_marker("integration"):
        return  # live tests deliberately use the real environment
    for key in list(os.environ):
        if key.startswith(("PAPERLESS_", "MCP_")) or key in {"LOG_LEVEL", "LOG_FORMAT"}:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "paperless_url": BASE_URL,
        "paperless_token": "test-token",
        "paperless_max_retries": 2,
        "log_format": "text",
    }
    values.update(overrides)
    return load_settings(**values)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def fake() -> FakePaperless:
    fp = FakePaperless()
    for object_type, items in TAXONOMY.items():
        fp.json("GET", f"/api/{object_type}/", paginated(items))
    fp.json("GET", "/api/documents/42/", DOCUMENT)
    return fp


class SleepRecorder:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.calls.append(delay)


@pytest.fixture
def sleeps() -> SleepRecorder:
    return SleepRecorder()


@pytest.fixture
def client_factory(
    fake: FakePaperless, sleeps: SleepRecorder
) -> Iterator[Callable[[Settings], PaperlessClient]]:
    created: list[PaperlessClient] = []

    def factory(s: Settings) -> PaperlessClient:
        c = PaperlessClient(s, transport=httpx.MockTransport(fake), sleep=sleeps)
        created.append(c)
        return c

    return factory


@pytest.fixture
async def client(
    settings: Settings, client_factory: Callable[[Settings], PaperlessClient]
) -> AsyncIterator[PaperlessClient]:
    c = client_factory(settings)
    yield c
    await c.aclose()
