# paperless-ngx-mcp

[![CI](https://github.com/mbosch81/paperless-ngx-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/mbosch81/paperless-ngx-mcp/actions/workflows/ci.yml)
[![CodeQL](https://github.com/mbosch81/paperless-ngx-mcp/actions/workflows/codeql.yml/badge.svg)](https://github.com/mbosch81/paperless-ngx-mcp/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A production-grade [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server for
[Paperless-ngx](https://docs.paperless-ngx.com). It lets AI assistants such as Claude search,
read and (optionally) organise documents in your Paperless-ngx archive.

- **Safe by default** – read-only unless `PAPERLESS_ENABLE_WRITE=true` (or upload-only via
  `PAPERLESS_ENABLE_UPLOAD=true`); no delete operations at all;
  uploads restricted to an allow-listed directory; every write is audit-logged.
- **Two transports** – `stdio` (the MCP client starts the process / `docker run -i`) and
  **Streamable HTTP** (long-running container) with bearer-token auth, DNS-rebinding protection
  and a `/healthz` probe.
- **Resilient** – bounded retries with exponential backoff and jitter, `Retry-After` support,
  timeouts, typed error mapping, credential-free error messages.
- **LLM-friendly output** – ids resolved to names (cached), compact search results, paged OCR text.
- **Operable** – structured JSON logs on stderr, `--check` connectivity probe, non-root,
  read-only-root-filesystem Docker image with healthcheck, multi-arch images with SBOM and provenance.
- **Quality gates** – strict mypy, ruff (incl. bandit rules), ≥85 % coverage enforced (currently ~96 %),
  end-to-end tests over real stdio and HTTP, CodeQL, `pip-audit`, Dependabot.

Built on the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) v2.
Tested against Paperless-ngx with REST API version 9/10.

---

## Tools

| Tool | Mode | Purpose |
|---|---|---|
| `get_server_info` | read | Connection status, enabled capabilities, archive statistics |
| `search_documents` | read | Full-text search (Whoosh syntax) and filters: tags (all/any/none), correspondent, type, storage path, created/added date ranges, ASN, inbox |
| `get_document` | read | Metadata + OCR text, paged via `content_offset` for long documents |
| `download_document` | read | The file itself (archived PDF/A or original) as an embedded resource, size-limited |
| `get_document_notes` | read | Notes on a document |
| `get_document_metadata` | read | Checksums, file sizes, MIME types, embedded metadata |
| `get_document_suggestions` | read | Paperless' own classification suggestions |
| `list_objects` | read | Tags, correspondents, document types, storage paths, custom fields, saved views |
| `get_tasks` | read | Consumption task status (e.g. after an upload) |
| `update_document` | write | Change title, correspondent, type, storage path, date, ASN, tags of one document |
| `modify_document_tags` | write | Add/remove tags on up to 100 documents |
| `bulk_assign` | write | Set correspondent / type / storage path on up to 100 documents |
| `add_document_note` | write | Add a note |
| `create_object` | write | Create tag, correspondent, document type or storage path |
| `list_upload_files` | read | Files waiting in `PAPERLESS_UPLOAD_DIR` (only if uploads are enabled) |
| `upload_document` | write | Upload a file from `PAPERLESS_UPLOAD_DIR` (only if uploads are enabled) |

Write tools are **not registered at all** in read-only mode, so a model cannot even see them.
All tools carry MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`).

## Quick start

### 1. Create an API token

In Paperless-ngx: *Profile → API Auth Token*. Best practice is a dedicated user with only the
permissions the assistant should have (Paperless enforces object permissions server-side).

### 2a. Docker (recommended)

```bash
docker run -i --rm \
  -e PAPERLESS_URL=https://paperless.example.com \
  -e PAPERLESS_TOKEN=your-token \
  ghcr.io/mbosch81/paperless-ngx-mcp:latest
```

Claude Desktop / Claude Code (`claude_desktop_config.json` or `.mcp.json`):

```json
{
  "mcpServers": {
    "paperless": {
      "command": "docker",
      "args": ["run", "-i", "--rm",
               "-e", "PAPERLESS_URL", "-e", "PAPERLESS_TOKEN",
               "ghcr.io/mbosch81/paperless-ngx-mcp:latest"],
      "env": {
        "PAPERLESS_URL": "https://paperless.example.com",
        "PAPERLESS_TOKEN": "your-token"
      }
    }
  }
}
```

### 2b. Long-running HTTP service (Docker Compose)

```bash
cp .env.example .env        # set PAPERLESS_URL, PAPERLESS_TOKEN, MCP_AUTH_TOKEN
docker compose up -d
curl http://127.0.0.1:8000/healthz
```

Clients connect to `http://<host>:8000/mcp` with `Authorization: Bearer <MCP_AUTH_TOKEN>`:

```bash
claude mcp add --transport http paperless http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer $MCP_AUTH_TOKEN"
```

For access beyond localhost, terminate TLS in a reverse proxy (Traefik, Caddy, nginx), set
`MCP_ALLOWED_HOSTS` to the public host name and `MCP_FORWARDED_ALLOW_IPS` to the proxy address.

### 2c. Without Docker (uv)

```bash
uvx --from git+https://github.com/mbosch81/paperless-ngx-mcp paperless-ngx-mcp --check
```

```json
{
  "mcpServers": {
    "paperless": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/mbosch81/paperless-ngx-mcp", "paperless-ngx-mcp"],
      "env": { "PAPERLESS_URL": "https://paperless.example.com", "PAPERLESS_TOKEN": "your-token" }
    }
  }
}
```

## Configuration

All settings are environment variables (a `.env` file in the working directory is also read).
See [`.env.example`](.env.example).

| Variable | Default | Description |
|---|---|---|
| `PAPERLESS_URL` | – (required) | Base URL, e.g. `https://paperless.example.com` |
| `PAPERLESS_TOKEN` | – (required) | API token |
| `PAPERLESS_ENABLE_WRITE` | `false` | Register write tools (edit + upload) |
| `PAPERLESS_ENABLE_UPLOAD` | `false` | Upload-only mode: register just the upload tools, no edit tools |
| `PAPERLESS_UPLOAD_DIR` | – | Required for uploads; only files below this directory can be uploaded |
| `PAPERLESS_MAX_UPLOAD_MB` | `100` | Upload size limit |
| `PAPERLESS_API_VERSION` | `9` | Pinned REST API version (`Accept: application/json; version=N`) |
| `PAPERLESS_TIMEOUT` | `30` | Request timeout (s) |
| `PAPERLESS_MAX_RETRIES` | `3` | Retries for idempotent requests / connection errors |
| `PAPERLESS_CACHE_TTL` | `300` | Cache lifetime for id→name lookups (s), `0` disables |
| `PAPERLESS_MAX_CONTENT_CHARS` | `20000` | Max OCR characters per `get_document` call |
| `PAPERLESS_MAX_DOWNLOAD_MB` | `5` | Largest file `download_document` returns (base64 adds ~33 %; keep <= 7 behind the OpenAI Secure MCP Tunnel) |
| `PAPERLESS_MAX_PAGE_SIZE` | `100` | Upper bound for page sizes |
| `PAPERLESS_VERIFY_TLS` | `true` | TLS certificate verification |
| `PAPERLESS_CA_BUNDLE` | – | Custom CA bundle (corporate PKI) |
| `MCP_TRANSPORT` | `stdio` | `stdio` or `http` |
| `MCP_HOST` / `MCP_PORT` / `MCP_PATH` | `127.0.0.1` / `8000` / `/mcp` | HTTP listener (Docker image: `0.0.0.0`) |
| `MCP_AUTH_TOKEN` | – | Bearer token, **required** for `http` |
| `MCP_ALLOW_UNAUTHENTICATED` | `false` | Allow `http` without token (only behind an authenticating proxy) |
| `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` | – | Comma separated; enables DNS-rebinding protection |
| `MCP_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Trusted proxies for `X-Forwarded-*` |
| `MCP_STATELESS_HTTP` | `false` | Stateless mode for horizontally scaled deployments |
| `LOG_LEVEL` / `LOG_FORMAT` | `INFO` / `json` | Logging (always to stderr) |

CLI: `paperless-ngx-mcp [--transport stdio|http] [--host H] [--port P] [--check] [--version]`.
Exit codes: `0` ok, `2` configuration error, `3` Paperless-ngx unreachable / auth failed (`--check`).

## Architecture

```
MCP client ──stdio / Streamable HTTP──▶ BearerAuth ▶ MCPServer (tools_read, tools_write)
                                                          │  guard: error mapping, write policy, audit
                                                          ▼
                                     PaperlessClient (httpx, retries, TTL name cache)
                                                          │  Token auth, pinned API version
                                                          ▼
                                                   Paperless-ngx REST API
```

| Module | Responsibility |
|---|---|
| `config.py` | Typed, validated settings (pydantic-settings), secrets as `SecretStr` |
| `client.py` | Async REST client: retries/backoff, error mapping, pagination, name cache |
| `tools_read.py` / `tools_write.py` | MCP tool definitions with JSON-schema validated arguments |
| `guard.py` | Error translation, timing logs, write-policy re-check |
| `formatting.py` | Compact, name-resolved output for LLMs |
| `server.py` | Server assembly, HTTP app, auth middleware, transports |
| `logging_setup.py` | JSON/text logging to stderr, audit log |

## Security

See [SECURITY.md](SECURITY.md). In short: least-privilege token, read-only default, no delete tools,
upload path confinement (no traversal / symlink escape), constant-time bearer token comparison,
secrets never logged, non-root container with read-only root filesystem and dropped capabilities.

## Development

```bash
uv sync                      # create venv incl. dev tools
uv run pytest                # unit + e2e tests with coverage gate
uv run ruff check . && uv run ruff format --check . && uv run mypy
docker build -t paperless-ngx-mcp:dev .
```

Read-only live tests against a real instance (never write):

```bash
PAPERLESS_URL=https://paperless.example.com PAPERLESS_TOKEN=... uv run pytest -m integration --no-cov
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Releases: bump `__version__`, update `CHANGELOG.md`, tag `vX.Y.Z` –
the release workflow publishes images to GHCR and a GitHub release.

## License

[MIT](LICENSE)
