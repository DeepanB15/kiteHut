# Changelog

## 1.0.0 (release candidate; not published)

This hardening branch records candidate changes. Release approval is pending full acceptance
validation in [docs/RELEASE_READINESS.md](docs/RELEASE_READINESS.md).

### Changed
- Updated Python application and package metadata to 1.0.0.
- Raised vulnerable Python dependency floors and selected MCP Python SDK 1.30.0.
- Updated the npm lockfile to patched dependency versions; baseline `npm audit` findings were resolved.
- Replaced the hardcoded-path, module-skipping graph browser tests with generated temporary fixtures and added Chromium installation to CI.
- Added Python and npm advisory scans, Gitleaks secret scanning, and release-branch CI triggers.

### Pending
- Full backend and browser suite, external-repository workflow, real Claude Code and Codex client checks, Linux/Docker installation validation, Python advisory scan, benchmarks, and release artifact validation.

## 0.2.0 (proposed, not yet tagged)

Release identity for the graph-intelligence work committed after 0.1.0. No release date is set.

### Added
- MCP graph traversal hardening: `kitehut_traverse` is covered over real stdio, validates inputs structurally, and shares one traversal contract with the CLI.
- Standardized bounded graph traversal (`kitehut traverse`, `kitehut_traverse`): direction, depth, edge-kind filters, node exclusions, combined `max_results`, optional paths, and explicit truncation semantics.
- Relationship certainty representation: every import, call and inheritance observation is stored as a `resolved`, `ambiguous`, `unresolved`, `external` or `dynamic` record with source span, target expression, candidate targets and reason code.
- Inheritance analysis and conservative semantic method resolution: `INHERITS` edges for uniquely resolved internal base classes, inherited-method lookup through resolved bases, and zero-argument `super().method()` resolution in eligible instance methods and classmethods.
- Graph schema version 2 with `INHERITS` edges, validation updates, and continued readability of schema-1 artifacts.
- Static impact-analysis workflow and entry points: `kitehut impact` CLI command and read-only `kitehut_impact` MCP tool, with change detection for working tree, staged, base comparison and untracked files, ranking, evidence provenance and explicit uncertainty reporting (`graph.unknown_impacts`).
- Evidence and smart-context features present in the tree: source-backed evidence with explicit verdicts (`VERIFIED`, `UNVERIFIED`, `STALE`, `INSUFFICIENT_EVIDENCE`, `NOT_FOUND`) and token-budgeted, freshness-checked context retrieval.

### Changed
- Graph relationships are validated against the certainty contract; only uniquely resolved relationships become edges, while uncertain relationships remain separate observations.
- Traversal is implemented once in `backend/app/code_graph/traversal.py`; CLI and MCP are thin adapters.
- Package version metadata is aligned to `0.2.0` in `backend/pyproject.toml` and `backend/app/__init__.py`.
- Release documentation, README, feature status and schema references are aligned with the implemented graph-intelligence capabilities.

### Fixed
- MCP server version reporting uses KiteHut's package version instead of the MCP SDK version (covered by a stdio regression test).
- Traversal CLI/MCP compatibility details and impact report determinism were corrected in the v0.2.0 development commits.
- Documentation references to schema version 1, unresolved cross-module calls, library-only impact queries, and stale benchmark/test figures were corrected.
- Obsolete RepoLens archives, pre-KiteHut project copies and generated audit notes were removed from the active repository tree (Git history is preserved).

### Known limitations
- Python only; no other languages are analyzed.
- Call, import and inheritance resolution is conservative and static; function-local imports, re-exports, `import *`, arbitrary attribute calls, dynamic dispatch, metaclasses and descriptors stay unresolved.
- Inheritance modeling is not full C3 MRO or runtime typing; incomplete/ambiguous/cyclic hierarchies prevent confident inherited-method or `super()` resolution.
- `import_cycles` and library `impacted_files` / `impacted_symbols` queries are not all exposed as separate CLI/MCP commands; `kitehut impact` and `kitehut traverse` cover the exposed traversal/impact workflows.
- Context retrieval is lexical + graph only (no embeddings); token counts are estimates (`chars/4`).
- Token-savings percentage is not measured and is not claimed.
- Claude Code and Codex integrations are partially implemented; model-driven tool calls were not verified end to end.
- Optional legacy agent/API/dashboard features remain experimental and were not re-validated against live services.
- A lightweight core-only installation is not implemented; the current dependency set is installed by default.

## 0.1.0 — KiteHut first public release
### Added
- `.kitehut/` generation: `graph/repository.json`, `knowledge/` (INDEX, architecture, modules, symbols), offline `visualization/graph.html`, `metadata.json`.
- CLI: `analyze`, `graph`, `knowledge`, `visualize`, `refresh`, `status` (+ `context`, `evidence`, `mcp`).
- Freshness detection by per-file SHA-256; stale-aware context.
- Smart context retrieval (lexical + graph, token-budgeted) and source-backed evidence.
- MCP server with `kitehut_*` tools, read-only by default; `--allow-agent-tools` opt-in.
- Demo project, `scripts/demo.sh`, `scripts/benchmark.py`; 72 new tests.
- Documentation set and status labels.
- Cross-file CALLS resolution for module-level imported functions, `as` aliases and relative imports;
  `self`/`cls` method calls, module-qualified calls (`mod.f()`) and same-file `Class.method()` calls.
  Ambiguous targets produce `call_ambiguous_cross_file` diagnostics instead of an edge.
- `queries.impacted_files`, `queries.impacted_symbols` (bounded reverse traversal with edge provenance)
  and `queries.import_cycles` (deterministic SCC over resolved IMPORTS edges). These are **library
  API only**: no CLI command or MCP tool exposes them yet.
- MIT `LICENSE` (Copyright (c) 2026 Deepan B), shipped inside the wheel and sdist; build metadata
  moved to the PEP 639 SPDX form (`license = "MIT"`, `license-files`).
- Explicit evidence verdicts: `VERIFIED`, `UNVERIFIED`, `STALE`, `INSUFFICIENT_EVIDENCE`, `NOT_FOUND`,
  plus `generated_at` and schema/version provenance on `EvidenceReport`. The existing
  `SUPPORTED`/`UNSUPPORTED`/`INCONCLUSIVE` status is unchanged.
- Ownership preflight: a user-created `.kitehut/metadata.json` or `.kitehut/graph/repository.json`
  now stops generation before any write; nested output directories are created with symlink checks.
### Changed (breaking)
- Product renamed RepoLens → KiteHut; CLI is `kitehut` (`repolens` kept as a deprecated alias). MCP server name is "KiteHut MCP"; the legacy `RepoLensMCPServer` class is kept. Internal logger names and the `repolens-report/v1` format are unchanged for compatibility.
- `mcp` is pinned `>=1.2,<2.0`.
- Serialized graph no longer contains the absolute `root_path`.
### Fixed
- README installation/quick start were corrupted and installed from the wrong directory; OS-specific
  instructions are now separate and the clone URL is correct.
- Documentation provenance no longer cites an unverifiable baseline commit (`85e47c4`).
- Windows test harness: hostile-filename and symlink tests now use platform-legal fixtures and skip
  (with a clear reason) where symlink creation is not permitted.
- MCP `initialize` reported the MCP SDK version (e.g. `1.12.4`) as the server version; it now reports
  KiteHut's own version (`0.1.0`).
### Moved
- Pre-KiteHut root docs → archived; later removed from the active tree in the M0 cleanup (Git history keeps them).
