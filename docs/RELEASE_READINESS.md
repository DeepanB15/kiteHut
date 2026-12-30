# Release 1.0 Readiness Audit

Audit branch: `release-hardening-1.0`
Baseline commit: `8453d0f`
Audit date: 2026-12-30

This record distinguishes completed checks from items that could not be run. It does not approve a release.

## Findings

| Severity | Finding | Evidence and disposition |
|---|---|---|
| Critical at baseline | Frontend dependency tree had 7 reported advisories, including 1 critical. | `npm audit fix` updated the lockfile; fresh `npm ci` and `npm audit --audit-level=moderate` completed with 0 findings. |
| High | Browser tests depended on Playwright being available and a developer-specific temp HTML file. | Replaced with generated repository fixtures and actual Chromium interaction checks; full-suite result is being collected. |
| High | Python dependency resolution had no checked-in lock and MCP constraints conflicted with stale framework pins. | Added `uv.lock`, aligned supported constraints, and validated `uv lock --check` and locked environment synchronization. |
| High | Evidence lookup could omit an explicitly requested file when common symbols filled the result limit. | Fixed explicit-target prioritization and added an ambiguity regression test; the focused test passed. |
| Medium | Docker Compose used an unsafe fixed database password. | Compose now requires `POSTGRES_PASSWORD`; `docker compose config -q` passes. Docker daemon is unavailable here, so image build/startup was blocked. |
| Medium | Frontend had lint warnings and a large production JS chunk. | Lint fixes are in progress; production bundle size remains about 802 kB and Vite warns it exceeds 500 kB. No size limit was suppressed. |
| Medium | Python dependency scanner reports Pillow 13.0.0 CVE-2026-137940, and the advisory lists no patched release. | Kept the finding visible and documented; release remains blocked on an upstream fix or a verified safe dependency replacement. |
| Medium | Product documentation implied incremental refresh support. | Docs now describe deterministic rebuild/reuse behavior and do not claim file-level incremental analysis. |
| Medium | Hosted CI and Claude CLI execution could not be validated from this environment. | CI workflow was updated; hosted Actions was not run. Claude invocation failed with `ECONNREFUSED` from the CLI’s network request. |

## Acceptance workflow record

| # | Check | Result | Evidence |
|---:|---|---|---|
| 1 | Fresh clone of KiteHut | Unverified | Work was performed in the supplied existing checkout. |
| 2 | Documented clean installation | Partial | `uv sync --locked --extra dev` and `npm ci` completed in the existing checkout; a fresh clone install was not run. |
| 3 | Configure local environment | Partial | Placeholder env files added; Docker Compose configuration parses when `POSTGRES_PASSWORD` is provided. |
| 4 | Analyze a real external repository | Passed | Fresh shallow clones of `pallets/click` and `pallets/itsdangerous`; strict analysis completed on both. |
| 5 | Generate and persist graph | Passed | Both external repositories produced graph/artifacts; subsequent status checks reported `FRESH / COMPLETE`. |
| 6 | Natural-language retrieval | Passed | Codex MCP context request returned relevant Click source context. |
| 7 | Evidence/source references | Passed | Click evidence command with target and pattern returned `SUPPORTED / VERIFIED` with `src/click/decorators.py` reference. Regression test passed. |
| 8 | Open and interact with visualization | Passed | Three Playwright tests ran in the full suite against a generated graph, empty graph, and malformed graph; all passed. |
| 9 | Connect MCP client | Partial | Codex CLI integration succeeded; Claude CLI attempt was blocked by `ECONNREFUSED`. |
| 10 | Discover and invoke MCP tools | Passed | Real Codex run discovered and called `kitehut_overview` and `kitehut_get_context` over stdio. |
| 11 | Read-only defaults and protected mutation | Partial | MCP and permission regression tests passed in the full suite; a real mutating agent task was not invoked. |
| 12 | Re-run / incremental consistency | Partial | Persisted graphs for both external repositories reported fresh/complete. File-level incremental updates are not implemented; refresh rebuilds deterministically. |
| 13 | Failure handling and recovery | Unverified | Corrupt/stale recovery was not exercised end-to-end on a second real repository. |
| 14 | Full backend and frontend checks | Passed with skips | `uv run --locked pytest -q`: 1,426 passed, 12 skipped, 1 warning in 1,342.55 s. Skips are runtime/platform-dependent (symlink/junction and Ollama availability). After fixing the warning source, focused Python regressions passed (38 passed). Frontend `npm run lint` is clean and `npm run build` passes; there is no frontend component-test script. |
| 15 | Security and dependency checks | Partial / release blocked | npm scan: 0 findings. Python scan reports Pillow 13.0.0 CVE-2026-137940; no patched release is listed. Secret scanning and hosted CI remain unverified. |
| 16 | Build release artifacts | Passed | `uv build` built wheel and sdist. Installed wheel in a fresh Python 3.12 venv, ran `kitehut --version`, and analyzed/status-checked a temporary copy of `examples/demo_project`. |

## Real repository and performance evidence

Machine: Windows environment, Intel Core i5-13420H, 16 GB RAM. External repositories were fresh shallow clones.

- `pallets/click` (`fb0a8e1a6283e5267478120a6cc0a01909fff3b0`), 145 Python files: strict analysis completed in 252,888 ms overall; graph build reported 81,514 ms. It generated 1,650 artifacts, 2,263 symbols, and 5,485 relationships. No module pages were omitted; 618 symbol pages exceeded page limits while graph data remained available. Status was `FRESH / COMPLETE`.
- `pallets/itsdangerous`, 15 files: strict analysis completed in 28,732 ms overall; graph build reported 4,364 ms. It generated 164 artifacts, 159 symbols, and 466 relationships. Status was `FRESH / COMPLETE`.
- A temporary copy of `examples/demo_project`, run from the cleanly installed wheel: 6 files, 17 symbols, 56 relationships; total analysis 3,512 ms and graph build 335 ms. Status was `FRESH / COMPLETE`.
- Codex natural-language context request returned source-verified references. Memory profiles, retrieval latency benchmarks, and incremental-update performance were not measured.

## Validation commands

Results recorded when completed:

- `uv lock --check`
- `uv run --locked pytest -q` ? 1,426 passed, 12 skipped, 1 warning, 1,342.55 s; focused rerun after warning fix: 38 passed in 61.28 s
- `uv run --locked pip-audit -r requirements.txt` (fails on the unresolved Pillow advisory)
- `npm ci`
- `npm run lint` ? clean
- `npm run build` ? passed; Vite reports the 801.97 kB JS chunk warning
- `npm audit --audit-level=moderate` ? 0 vulnerabilities
- `python scripts/check_docs.py`
- `docker compose config -q` (passes; daemon-backed build/start blocked)
- `git diff --check`

## Readiness decision

**Not Release 1.0 ready.** The Python dependency scan still reports the Pillow advisory without a published fixed version, file-level incremental analysis is not implemented, and fresh-clone installation, Docker runtime, failure recovery, full test results, artifact installation, secret scanning, and hosted CI are not yet verified. Do not publish or merge this branch as a release until the release-blocking security issue and required acceptance gaps are resolved.
