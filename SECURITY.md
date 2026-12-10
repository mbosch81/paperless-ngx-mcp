# Security Policy

## Reporting a vulnerability

Please **do not** open a public issue. Use GitHub's
[private vulnerability reporting](../../security/advisories/new) for this repository.
You will get an acknowledgement within 5 working days.

## Supported versions

Only the latest minor release receives security fixes.

## Threat model and controls

| Risk | Control |
|---|---|
| Model performs unintended changes | Read-only by default (`PAPERLESS_ENABLE_WRITE=false`); write tools are not even registered. No delete tools exist. Bulk operations capped at 100 documents. Every write is audit-logged (`paperless_mcp.audit`). |
| Over-privileged credentials | Use a dedicated Paperless user with minimal object permissions; Paperless enforces them server-side. |
| Arbitrary file read via upload | Upload disabled unless `PAPERLESS_UPLOAD_DIR` is set (and either `PAPERLESS_ENABLE_UPLOAD` or `PAPERLESS_ENABLE_WRITE`); upload-only mode registers no edit tools; paths are resolved (symlinks included) and must stay inside it; size limit. |
| Unauthenticated network access (HTTP transport) | `MCP_AUTH_TOKEN` mandatory unless explicitly overridden; constant-time comparison; DNS-rebinding protection via `MCP_ALLOWED_HOSTS`; default bind to localhost. |
| Secret leakage | Tokens stored as `SecretStr`, never logged; upstream error bodies truncated and HTML pages suppressed; unexpected exceptions are reported generically to the client. |
| Prompt injection via document content | Document text is returned as data. Clients should keep human confirmation for write tools enabled. |
| Container breakout / tampering | Non-root UID 10001, read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, minimal slim base image, SBOM and build provenance attestations. |
| Vulnerable dependencies | Locked dependencies (`uv.lock`), `pip-audit` in CI, Dependabot, CodeQL. |

## Hardening checklist

- [ ] Dedicated Paperless user + token for the MCP server
- [ ] Keep `PAPERLESS_ENABLE_WRITE=false` unless needed
- [ ] HTTP transport only behind TLS; set `MCP_AUTH_TOKEN` (≥ 32 random bytes) and `MCP_ALLOWED_HOSTS`
- [ ] Ship logs (stderr, JSON) to your log platform and alert on `paperless_mcp.audit`
- [ ] Rotate tokens regularly
