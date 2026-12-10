# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.0] - 2026-12-10

### Added
- Upload-only mode: `PAPERLESS_ENABLE_UPLOAD=true` (with `PAPERLESS_UPLOAD_DIR`) registers the
  upload tools without any edit tools, so an assistant can add documents but not change existing ones.
- Read tool `list_upload_files`: files waiting in the upload directory (newest first, hidden files
  skipped, oversize files flagged).

## [0.2.0] - 2026-12-10

### Added
- Read tool `download_document`: returns the archived PDF/A (or the original upload) as an MCP
  embedded resource plus file name, MIME type, size and SHA-256. Limited by the new setting
  `PAPERLESS_MAX_DOWNLOAD_MB` (default 5). How a client presents the file is up to the client.

## [0.1.0] - 2026-12-10

### Added
- Read tools: `get_server_info`, `search_documents`, `get_document` (paged OCR text),
  `get_document_notes`, `get_document_metadata`, `get_document_suggestions`, `list_objects`, `get_tasks`.
- Opt-in write tools (`PAPERLESS_ENABLE_WRITE=true`): `update_document`, `modify_document_tags`,
  `bulk_assign`, `add_document_note`, `create_object`, `upload_document` (allow-listed directory).
- stdio and Streamable HTTP transports; bearer-token auth, DNS-rebinding protection, `/healthz`.
- Resilient REST client with retries/backoff, typed errors, TTL name cache, pinned API version.
- Structured JSON logging and audit log; `--check` connectivity probe.
- Hardened multi-stage Docker image, Compose file, GitHub Actions (CI, CodeQL, release to GHCR).
