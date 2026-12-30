# Feature status — v0.2.0 (proposed)

Full table with notes: [docs/FEATURES.md](docs/FEATURES.md).

**IMPLEMENTED:** Python code graph; cross-file call resolution (imported functions, `as` aliases, relative imports, `self`/`cls` methods, inherited methods, zero-argument `super()`, module-qualified calls — ambiguous calls stay unresolved); relationship certainty (`resolved`, `unresolved`, `ambiguous`, `external`, `dynamic`); inheritance analysis (`INHERITS` edges for uniquely resolved internal bases; conservative, not C3 MRO); bounded graph traversal (`kitehut traverse`, `kitehut_traverse`); static impact analysis (`kitehut impact`, `kitehut_impact`); dependency impact and circular-import queries (`impacted_files`, `impacted_symbols`, `import_cycles` are library API); `.kitehut/` graph JSON (schema 2), Markdown knowledge, offline HTML graph, metadata; freshness & refresh; ownership/symlink/traversal safety; CLI (analyze, graph, knowledge, visualize, refresh, status, context, evidence, traverse, impact, mcp); smart context (lexical + graph); evidence verification with explicit verdicts; MCP server (read-only default, verified over real stdio); benchmark script.
**PARTIALLY IMPLEMENTED:** function-local imports are treated as shadowed (conservative); secret redaction (heuristic); Claude Code integration (connects over MCP; no model-driven call tested); Codex integration (config documented; not verified in this environment).
**EXPERIMENTAL:** optional legacy agent/LLM features, GitHub PR analysis, FastAPI service, React dashboard (tests pass; not re-validated live; dashboard not wired to `.kitehut/`).
**PLANNED:** incremental updates; embedding-assisted retrieval; token-savings benchmark; frontend graph explorer.
**NOT IMPLEMENTED:** non-Python languages; separate lightweight core-only install.
**LICENSE:** MIT (`LICENSE`, Copyright (c) 2026 Deepan B), shipped in the wheel and sdist. Covers KiteHut's own code only; third-party dependencies keep their own licenses.
