# Implementation report — KiteHut v0.1.0

> **Historical document — v0.1.0.** This is the implementation report for the KiteHut v0.1.0 release. It is not the current project status. The test results, benchmark figures and implementation details below apply to v0.1.0 only. They were not re-measured or re-verified for v0.2.0. For current status, see [FEATURE_STATUS.md](FEATURE_STATUS.md), [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) and [CHANGELOG.md](CHANGELOG.md).

## Approach
Repository modified in place. No external baseline commit is assumed: the checkout's history has a single initial commit, so the older `85e47c4` references in RepoLens-era notes could not be verified and were corrected. The existing Code Graph, retrieval and verification engines were reused; no heavy dependencies added. At v0.1.0, historical RepoLens docs were archived. Obsolete RepoLens archive material was removed from the active tree during the v0.2.0 M0 cleanup; Git history keeps it.

## What was done (v0.1.0)
1. **Baseline & audit (v0.1.0)** — 919 pass / 19 fail on a clean install (v0.1.0 result, not current); audit in `docs/architecture/CONTEXT_AUDIT.md`.
2. **Fixes** — undeclared deps (`click`, `colorama`, `networkx`), stale rename tests, non-portable serialized `root_path`, triplicated syntax-error diagnostics, GitHub status 500 + f-string bug, an offline-test stub, wrong version string, committed `egg-info`, Python 3.11 f-string syntax error.
3. **`.kitehut/` engine** (`backend/app/knowledge/`) — graph JSON, Markdown knowledge, offline HTML graph, metadata (written last), freshness, atomic writes, ownership marker, symlink/traversal guards, redaction.
4. **Engines B & C** — token-budgeted context; evidence with hashes and stale detection.
5. **CLI** — 6 required commands + `context`, `evidence`, `mcp`; defined exit codes.
6. **MCP** — `KiteHutMCPServer`, `kitehut_*` tools, read-only by default, `--allow-agent-tools` opt-in; legacy `RepoLensMCPServer` preserved unchanged.
7. **Performance (v0.1.0 measurement)** — memoized graph index (retrieval 12.5 s → 47–159 ms on 321 files; v0.1.0 measurement, not re-measured for v0.2.0).
8. **Tests (v0.1.0)** — 72 new; 5 legacy files had only rename strings/stub touched, plus two version assertions (see TEST_REPORT.md). These are v0.1.0 test results, not current verification.
9. **Docs, demo, benchmark, CI** updated; ZIP built with no secrets.

## Verification (v0.1.0)
The v0.1.0 verification results are in [TEST_REPORT.md](TEST_REPORT.md) (historical). They were not re-run for this report. Current status: [FEATURE_STATUS.md](FEATURE_STATUS.md). Current gaps: [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md).

## Breaking changes (v0.1.0)
Rename to `kitehut` (alias `repolens` kept); `mcp<2`; no `root_path` in graph JSON; CLI version 0.1.0. See [CHANGELOG.md](CHANGELOG.md).
