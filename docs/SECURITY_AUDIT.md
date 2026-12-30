# KiteHut Security Audit

Audit branch: `release-hardening-1.0`
Audit date: 2026-12-30
Scope: Python and JavaScript dependencies, repository path access, generated output, subprocess execution, MCP exposure, and local data handling.

## Dependency review

The baseline frontend scan (`npm audit --json`) reported 7 findings: 1 critical, 5 high, and 1 moderate. `npm audit fix` updated the lockfile, and a subsequent `npm audit --audit-level=moderate` is part of the release validation record. The npm audit report must be refreshed after every dependency change.

Python dependency constraints were updated from GitPython 3.1.44 and MCP SDK 1.x without an effective security floor. GitPython is now constrained to `>=3.1.62,<4`; MCP SDK is pinned to 1.30.0; FastAPI, Uvicorn, and Pydantic constraints were raised to resolve with that SDK. A first fresh scan found Pillow 13.0.0 vulnerable to CVE-2026-137940. The upstream advisory currently lists no patched version, so this moderate finding remains unresolved and blocks a clean Python dependency scan. The cross-platform exact resolution is recorded in `backend/uv.lock`.

Relevant vendor/advisory references:

- [GitPython GHSA-rpm5-65cw-6hj4](https://github.com/advisories/GHSA-rpm5-65cw-6hj4): unsafe Git option handling; GitPython 3.1.47 is listed as patched.
- [MCP Python SDK CVE-2026-59951](https://osv.dev/vulnerability/CVE-2026-59951): unbounded streamable HTTP request memory growth; the advisory states stdio transport is unaffected and lists SDK 1.30.0 as patched.
- [Vite GHSA-p4f5-76q4-ffq7](https://github.com/vitejs/vite/security/advisories/GHSA-p4f5-76q4-ffq7): network-exposed dev server remote code execution, fixed in 8.2.5 for the affected 8.2 line.
- [Pillow GHSA-rr9w-vmjp-9cg9](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9): ImageMath integer division overflow; the upstream advisory lists no patched version.

## Application controls observed

- Repository-scoped file tools resolve paths and reject traversal, symlink escapes, and sensitive paths such as `.git`, `.kitehut`, `.env`, and private-key material.
- Generated knowledge is staged, validated, and published through an atomic manifest; generated ownership markers are used before overwriting or pruning files.
- The MCP server exposes read-only knowledge tools and an allowlisted read-only legacy subset by default. Tools that write files, execute commands, or alter Git state are not advertised unless `--allow-agent-tools` is supplied.
- Child processes receive a reduced environment with credential-looking variables excluded, and timeouts are bounded.
- Automatic test/linter/type-check paths are resolved within the repository and shell-quoted. Explicit command strings remain shell commands when the operator has opted in.
- Graph visualization embeds repository-controlled data as escaped JSON and uses text APIs for display. Browser tests check CSP, script errors, and network requests.

## Limits and remaining risk

The path and command checks are application-level guardrails. They are **not an OS sandbox**. With `--allow-agent-tools`, an explicitly supplied command runs with the current user's operating-system permissions and can access anything that user can access. Do not expose the mutating MCP mode to an untrusted client or repository.

Secret redaction is heuristic, not a guarantee that all source secrets are removed. Core graph generation is local-first and does not require paid API access. Optional legacy agent features may use separate local services and are experimental.

## CI checks

The release branch CI runs `pip-audit -r backend/requirements.txt`, `npm audit --audit-level=moderate`, and Gitleaks. Results from hosted GitHub Actions remain unverified until that workflow executes; local scan results belong in `docs/RELEASE_READINESS.md`.
