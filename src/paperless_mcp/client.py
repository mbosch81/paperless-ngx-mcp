"""Async HTTP client for the Paperless-ngx REST API.

Features:
* token authentication and pinned API version (``Accept: application/json; version=N``)
* bounded retries with exponential backoff + jitter for idempotent requests
  (connection errors, timeouts, HTTP 429/502/503/504, honouring ``Retry-After``)
* typed error mapping (see :mod:`paperless_mcp.errors`)
* pagination helpers and a TTL cache for id -> name lookups
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import ssl
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import unquote

import httpx

from . import __version__
from .config import Settings
from .errors import PaperlessConnectionError, api_error_for

log = logging.getLogger(__name__)

ObjectType = Literal[
    "tags",
    "correspondents",
    "document_types",
    "storage_paths",
    "custom_fields",
    "saved_views",
]
OBJECT_TYPES: Final[tuple[str, ...]] = (
    "tags",
    "correspondents",
    "document_types",
    "storage_paths",
    "custom_fields",
    "saved_views",
)
NAMED_OBJECT_TYPES: Final[tuple[str, ...]] = (
    "tags",
    "correspondents",
    "document_types",
    "storage_paths",
    "custom_fields",
)

RETRYABLE_STATUS: Final[frozenset[int]] = frozenset({429, 502, 503, 504})
IDEMPOTENT_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
_BACKOFF_BASE: Final[float] = 0.5
_BACKOFF_CAP: Final[float] = 10.0

Params = Mapping[str, Any]

# Content-Disposition file names: RFC 5987 ``filename*=charset'lang'value`` beats plain ``filename``.
_FILENAME_EXT: Final = re.compile(r"filename\*\s*=\s*([\w!#$%&+^`{}~-]*)'[^']*'([^;]+)", re.IGNORECASE)
_FILENAME_PLAIN: Final = re.compile(r'filename\s*=\s*(?:"([^"]*)"|([^;]+))', re.IGNORECASE)


def _clean_params(params: Params | None) -> dict[str, Any]:
    """Drop ``None`` values and serialise lists as comma separated strings (Django filter style)."""
    if not params:
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, list | tuple | set):
            if not value:
                continue
            cleaned[key] = ",".join(str(v) for v in value)
        elif isinstance(value, bool):
            cleaned[key] = "true" if value else "false"
        else:
            cleaned[key] = value
    return cleaned


def _error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        text = response.text
        # Avoid dumping whole HTML error pages into the model context.
        return "" if text.lstrip().startswith("<") else text
    if isinstance(body, dict):
        if "detail" in body:
            return str(body["detail"])
        return "; ".join(f"{k}: {v}" for k, v in body.items())
    return str(body)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, min(float(value), _BACKOFF_CAP * 3))
    except ValueError:
        return None


def filename_from_disposition(header: str | None) -> str | None:
    """Extract the file name from a ``Content-Disposition`` header (RFC 6266, ``filename*`` first)."""
    if not header:
        return None
    name: str | None = None
    extended = _FILENAME_EXT.search(header)
    if extended:
        charset = extended.group(1) or "utf-8"
        try:
            name = unquote(extended.group(2).strip(), encoding=charset, errors="replace")
        except LookupError:  # unknown charset label
            name = unquote(extended.group(2).strip(), encoding="utf-8", errors="replace")
    else:
        plain = _FILENAME_PLAIN.search(header)
        if plain:
            name = plain.group(1) if plain.group(1) is not None else plain.group(2).strip()
    if not name:
        return None
    # Never hand a path to a client: keep only the last component.
    name = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or None


def build_tls_verify(settings: Settings) -> bool | ssl.SSLContext:
    """TLS verification: custom CA bundle (corporate PKI), system default, or disabled."""
    if not settings.paperless_verify_tls:
        log.warning("TLS certificate verification is DISABLED for Paperless-ngx")
        return False
    if settings.paperless_ca_bundle is not None:
        return ssl.create_default_context(cafile=str(settings.paperless_ca_bundle))
    return True


class _TTLCache:
    def __init__(self, ttl: float) -> None:
        self._ttl = ttl
        self._data: dict[str, tuple[float, dict[int, str]]] = {}

    def get(self, key: str) -> dict[int, str] | None:
        entry = self._data.get(key)
        if entry is None or self._ttl <= 0:
            return None
        stamp, value = entry
        if time.monotonic() - stamp > self._ttl:
            self._data.pop(key, None)
            return None
        return value

    def put(self, key: str, value: dict[int, str]) -> None:
        self._data[key] = (time.monotonic(), value)

    def invalidate(self, key: str | None = None) -> None:
        if key is None:
            self._data.clear()
        else:
            self._data.pop(key, None)


class PaperlessClient:
    """Thin, resilient wrapper around the Paperless-ngx REST API."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Any = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._sleep = sleep
        verify = build_tls_verify(settings)
        self._http = httpx.AsyncClient(
            base_url=settings.api_base,
            headers={
                "Authorization": f"Token {settings.paperless_token.get_secret_value()}",
                "Accept": f"application/json; version={settings.paperless_api_version}",
                "User-Agent": f"paperless-ngx-mcp/{__version__}",
            },
            timeout=httpx.Timeout(settings.paperless_timeout),
            verify=verify,
            transport=transport,
            follow_redirects=False,
        )
        self._names = _TTLCache(settings.paperless_cache_ttl)
        self._name_locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------ lifecycle
    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> PaperlessClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ low level
    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Params | None = None,
        json: Any = None,
        data: Mapping[str, Any] | None = None,
        files: Any = None,
    ) -> httpx.Response:
        """Send a request with retries and error mapping. ``path`` is relative to ``/api``."""
        method = method.upper()
        url = path if path.startswith("/") else f"/{path}"
        query = _clean_params(params)
        attempts = 1 + self._settings.paperless_max_retries
        idempotent = method in IDEMPOTENT_METHODS

        for attempt in range(1, attempts + 1):
            started = time.perf_counter()
            try:
                response = await self._http.request(
                    method, url, params=query, json=json, data=data, files=files
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # The request never reached the server: safe to retry for every method.
                if attempt < attempts:
                    await self._backoff(attempt, None, method, url, reason=type(exc).__name__)
                    continue
                raise PaperlessConnectionError(
                    f"Cannot connect to Paperless-ngx at {self._settings.paperless_url}: {exc}"
                ) from exc
            except httpx.TimeoutException as exc:
                if idempotent and attempt < attempts:
                    await self._backoff(attempt, None, method, url, reason="timeout")
                    continue
                raise PaperlessConnectionError(
                    f"Timeout after {self._settings.paperless_timeout}s for {method} {url}"
                ) from exc
            except httpx.TransportError as exc:
                if idempotent and attempt < attempts:
                    await self._backoff(attempt, None, method, url, reason=type(exc).__name__)
                    continue
                raise PaperlessConnectionError(f"Transport error for {method} {url}: {exc}") from exc

            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            log.debug(
                "paperless request",
                extra={
                    "method": method,
                    "path": url,
                    "status": response.status_code,
                    "elapsed_ms": elapsed_ms,
                    "attempt": attempt,
                },
            )

            if (
                response.status_code in RETRYABLE_STATUS
                and attempt < attempts
                and (idempotent or response.status_code == 429)
            ):
                await self._backoff(
                    attempt, _retry_after(response), method, url, reason=str(response.status_code)
                )
                continue

            if response.is_success:
                return response
            raise api_error_for(response.status_code, method, url, _error_detail(response))

        raise AssertionError("unreachable")  # pragma: no cover

    async def _backoff(
        self, attempt: int, retry_after: float | None, method: str, path: str, *, reason: str
    ) -> None:
        if retry_after is not None:
            delay = retry_after
        else:
            delay = min(_BACKOFF_CAP, _BACKOFF_BASE * 2 ** (attempt - 1))
            delay *= 0.5 + random.random()  # noqa: S311 - jitter, not cryptography
        log.warning(
            "retrying paperless request",
            extra={
                "method": method,
                "path": path,
                "attempt": attempt,
                "delay_s": round(delay, 2),
                "reason": reason,
            },
        )
        await self._sleep(delay)

    async def get_json(self, path: str, params: Params | None = None) -> Any:
        return (await self.request("GET", path, params=params)).json()

    async def post_json(self, path: str, payload: Any) -> Any:
        response = await self.request("POST", path, json=payload)
        return response.json() if response.content else None

    async def patch_json(self, path: str, payload: Any) -> Any:
        return (await self.request("PATCH", path, json=payload)).json()

    async def list_page(
        self, path: str, params: Params | None = None, *, page: int = 1, page_size: int = 25
    ) -> dict[str, Any]:
        page_size = max(1, min(page_size, self._settings.paperless_max_page_size))
        query = {**(params or {}), "page": max(1, page), "page_size": page_size}
        data = await self.get_json(path, query)
        if not isinstance(data, dict) or "results" not in data:
            raise api_error_for(500, "GET", path, "unexpected response: not a paginated list")
        return data

    async def list_all(
        self, path: str, params: Params | None = None, *, max_items: int = 10_000
    ) -> list[dict[str, Any]]:
        """Follow pagination until exhausted or ``max_items`` is reached."""
        items: list[dict[str, Any]] = []
        page = 1
        while len(items) < max_items:
            data = await self.list_page(
                path, params, page=page, page_size=self._settings.paperless_max_page_size
            )
            items.extend(data["results"])
            if not data.get("next"):
                break
            page += 1
        return items[:max_items]

    # ------------------------------------------------------------------ name cache
    async def name_map(self, object_type: str) -> dict[int, str]:
        """Return ``{id: name}`` for a taxonomy type, cached for ``PAPERLESS_CACHE_TTL``."""
        cached = self._names.get(object_type)
        if cached is not None:
            return cached
        lock = self._name_locks.setdefault(object_type, asyncio.Lock())
        async with lock:
            cached = self._names.get(object_type)
            if cached is not None:
                return cached
            items = await self.list_all(f"/{object_type}/")
            mapping = {int(i["id"]): str(i.get("name", "")) for i in items}
            self._names.put(object_type, mapping)
            return mapping

    def invalidate_names(self, object_type: str | None = None) -> None:
        self._names.invalidate(object_type)

    # ------------------------------------------------------------------ documents
    async def search_documents(self, params: Params, *, page: int, page_size: int) -> dict[str, Any]:
        return await self.list_page("/documents/", params, page=page, page_size=page_size)

    async def get_document(self, document_id: int) -> dict[str, Any]:
        data: dict[str, Any] = await self.get_json(f"/documents/{document_id}/")
        return data

    async def get_document_metadata(self, document_id: int) -> dict[str, Any]:
        data: dict[str, Any] = await self.get_json(f"/documents/{document_id}/metadata/")
        return data

    async def download_document(self, document_id: int, *, original: bool) -> httpx.Response:
        """Fetch the stored file: the archived PDF/A by default, the uploaded file if ``original``."""
        params = {"original": True} if original else None
        return await self.request("GET", f"/documents/{document_id}/download/", params=params)

    async def get_document_suggestions(self, document_id: int) -> dict[str, Any]:
        data: dict[str, Any] = await self.get_json(f"/documents/{document_id}/suggestions/")
        return data

    async def get_notes(self, document_id: int) -> list[dict[str, Any]]:
        data = await self.get_json(f"/documents/{document_id}/notes/")
        if isinstance(data, dict) and "results" in data:
            return list(data["results"])
        return list(data or [])

    async def add_note(self, document_id: int, note: str) -> list[dict[str, Any]]:
        data = await self.post_json(f"/documents/{document_id}/notes/", {"note": note})
        if isinstance(data, dict) and "results" in data:
            return list(data["results"])
        return list(data or [])

    async def update_document(self, document_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any] = await self.patch_json(f"/documents/{document_id}/", changes)
        return data

    async def bulk_edit(self, document_ids: list[int], method: str, parameters: dict[str, Any]) -> Any:
        return await self.post_json(
            "/documents/bulk_edit/",
            {"documents": document_ids, "method": method, "parameters": parameters},
        )

    async def upload_document(self, file_path: Path, fields: dict[str, Any]) -> str:
        """Upload a file for consumption. Returns the Paperless task UUID."""
        form: list[tuple[str, str]] = []
        for key, value in fields.items():
            if value is None:
                continue
            if isinstance(value, list):
                form.extend((key, str(v)) for v in value)
            else:
                form.append((key, str(value)))
        with file_path.open("rb") as handle:
            response = await self.request(
                "POST",
                "/documents/post_document/",
                data=_FormList(form),
                files={"document": (file_path.name, handle)},
            )
        task_id = response.json()
        return str(task_id).strip('"')

    # ------------------------------------------------------------------ misc
    async def get_tasks(self, params: Params | None = None) -> Any:
        return await self.get_json("/tasks/", params)

    async def statistics(self) -> dict[str, Any]:
        data: dict[str, Any] = await self.get_json("/statistics/")
        return data

    async def create_object(self, object_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any] = await self.post_json(f"/{object_type}/", payload)
        self.invalidate_names(object_type)
        return data


class _FormList(dict[str, Any]):
    """httpx accepts ``data`` as a mapping; repeated keys need list values."""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        grouped: dict[str, Any] = {}
        for key, value in pairs:
            if key in grouped:
                existing = grouped[key]
                grouped[key] = [*existing, value] if isinstance(existing, list) else [existing, value]
            else:
                grouped[key] = value
        super().__init__(grouped)
