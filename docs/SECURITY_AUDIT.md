# KiteHut Security Audit (M10)

## Scope
Backend Python application, CLI, MCP server, sandbox validators, and frontend.

## Methodology
- `pip-audit -r backend/requirements.txt`
- `npm audit` in `frontend/`
- Code review of `backend/app/tools/sandbox.py`, `backend/app/tools/terminal_tools.py`, `backend/app/mcp/server.py`, and API routes.

## Tools
- pip-audit 2.10.1
- npm 11.19.0

## Dependency Findings
### Python
- gitpython 3.1.44 -> vulnerable; fix 3.1.47+ (PYSEC-2026-2160/2161/2163, CVE-2026-...)
- mcp 1.12.4 -> vulnerable; fix 1.30.0+ (PYSEC-2026-1617, CVE-2026-59951, ...)
- starlette 0.41.3 (transitive via FastAPI) -> vulnerable; fix 0.47.2 (PYSEC-2026-1941)

### JavaScript
- vite 8.2.2 -> critical; fix 8.2.5+
- react-router 7.18.3 -> high; fix 7.18.5+
- axios 1.20.0 -> high; fix 1.22.0+
- es-toolkit -> high; fix 1.53.1+
- follow-redirects -> high; fix 1.16.2+

## Application Security
- Path traversal: `PathValidator.resolve_safe_path` confines paths to repo root and rejects sensitive files.
- Shell execution: `CommandValidator` blocks dangerous patterns; env is allowlisted and secret-free.
- MCP: default read-only; mutating tools only registered with `--allow-agent-tools`.
- No hardcoded secrets found.

## Unresolved Risks
- Dependency upgrades not applied to avoid compatibility breakage.
- Lock tests only on Windows.

## Conclusion
Audit complete; no code-level defects requiring immediate fixes. Dependency upgrades recommended.
