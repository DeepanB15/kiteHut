# Feature status (v0.2.0, proposed)

Legend: **IMPLEMENTED** works and is covered by tests · **PARTIALLY IMPLEMENTED** works with stated gaps ·
**EXPERIMENTAL** present but not re-validated in this release · **PLANNED** intended, not built · **NOT IMPLEMENTED**.

## Core (KiteHut)
| Feature | Status | Notes |
|---|---|---|
| Python file/symbol discovery (classes, functions, methods) | IMPLEMENTED | `.py` only |
| Resolved imports (in-repository) | IMPLEMENTED | third-party/unresolved imports are recorded, not treated as broken local imports |
| Resolved calls | IMPLEMENTED (conservative) | same-file, imported functions (incl. `as` aliases and relative imports), `self`/`cls` methods (including inherited methods), zero-argument `super().method()` in instance methods and classmethods, module-qualified (`mod.f()`), same-file `Class.method()` and cross-module imported-class methods (`mod.Class.method()`, `Class.method()`); ambiguous/dynamic calls stay unresolved with diagnostics |
| Class inheritance modelling | IMPLEMENTED (conservative) | `INHERITS` edges connect class symbols only for resolved base classes; every base expression is stored as a certainty-aware observation (`resolved`, `ambiguous`, `unresolved`, `external`). Same-file, imported, relative-imported, dotted module-alias (`mod.Base`), multiple, chained, circular, builtin and external bases are classified; no C3 MRO or runtime type inference |
| Inherited method resolution | IMPLEMENTED (conservative) | `self.method()`/`cls.method()` search the class's own methods first, then resolved base classes; multiple candidates stay ambiguous and an incomplete hierarchy never resolves confidently |
| `super()` resolution | IMPLEMENTED (conservative, zero-argument only) | eligible ordinary instance methods and classmethods; static methods, nested functions, explicit-argument forms, missing parent methods and incomplete hierarchies stay uncertain with documented reasons |
| Relationship certainty model | IMPLEMENTED | every import/call/inheritance observation is stored as a `resolved`, `ambiguous`, `unresolved`, `external` or `dynamic` record with source span, original target expression, candidate targets and a machine-readable reason |
| Deterministic graph JSON + validation | IMPLEMENTED | schema version 2 (adds `INHERITS`); schema-1 artifacts still load; validation checks relationship sources, resolved targets, ambiguous candidates, node types, unique IDs and resolution contracts |
| Graph queries (symbol lookup, callers/callees, imports/dependents) | IMPLEMENTED | |
| Dependency impact analysis (`impacted_files`, `impacted_symbols`) | IMPLEMENTED (library API) | bounded reverse traversal over resolved edges; exposed to users through the separate `kitehut impact` / `kitehut_impact` workflow; the query functions themselves have no dedicated CLI/MCP command |
| Bounded graph traversal (`kitehut traverse`, `kitehut_traverse`) | IMPLEMENTED | direction, depth, edge-kind filter, exclusions, combined `max_results`, paths, provenance; exact truncation semantics and unresolved/ambiguous edge contracts documented in `docs/integrations/MCP.md` |
| Circular dependency detection (`import_cycles`) | IMPLEMENTED (library API) | SCC over resolved IMPORTS edges; members + edge source locations; **no dedicated CLI/MCP command exposes it yet** |
| `.kitehut/` generation, atomic writes, ownership marker | IMPLEMENTED | |
| Markdown knowledge (INDEX, architecture, module and symbol pages) | IMPLEMENTED | page caps on large repos |
| Offline HTML graph | IMPLEMENTED | self-contained output with CSP `default-src 'none'`; covered by generated-file/escaping tests. No automated browser test is present. |
| Freshness / stale detection / refresh | IMPLEMENTED | content-hash based |
| Smart context (ranking, de-dup, token budget, freshness check) | IMPLEMENTED | lexical + graph; token counts are `chars/4` estimates |
| Evidence collection + verification | IMPLEMENTED | reuses existing verification engine; explicit `VERIFIED`/`UNVERIFIED`/`STALE`/`INSUFFICIENT_EVIDENCE`/`NOT_FOUND` verdict alongside the compatible `status` |
| Secret redaction of served snippets | PARTIALLY IMPLEMENTED | heuristic patterns only |
| CLI (`analyze graph knowledge visualize refresh status context evidence traverse impact mcp`) | IMPLEMENTED | `traverse` and `impact` were added after v0.1.0 |
| Benchmark script | IMPLEMENTED | token-savings comparison PENDING |

## Relationship certainty

Graph edges are facts: they only connect two uniquely identified nodes. Uncertain
relationships are stored separately in `CodeGraph.relationships` as
`RelationshipObservation` records, so they survive graph construction and
serialization without becoming edges.

| State | Meaning |
|---|---|
| `resolved` | Exactly one in-repository target was identified. A graph edge is also created. |
| `ambiguous` | At least two candidate targets exist. The candidates and the source span are preserved; no edge is created. |
| `unresolved` | A relationship was detected but no target could be identified (for example a shadowed callee or a missing name in an existing module). |
| `external` | The target is outside the indexed repository (third-party or standard-library import). This is not a broken local import. |
| `dynamic` | `__import__` / `importlib.import_module` target: static analysis cannot resolve it. |

Records keep the source file, line and column span, source hash, original
target expression, candidate IDs, resolution method and reason code. There are
no numeric confidence scores: the state is the certainty. `kitehut_find_callers`
and `kitehut_find_callees` report confirmed, potential and unresolved references
separately; impact analysis reports uncertain relationships at changed files -
and uncertain relationships in other files whose candidates point at a changed
symbol or file - as `graph.unknown_impacts` and never as confirmed dependency
paths. `external` records are excluded from unknown impacts.

### Inheritance and `super()` certainty

A base expression resolves only when exactly one internal class is proven, using
the same import-binding context as import/call resolution. When local class
declarations and an import binding with the same name conflict, the base is
ambiguous when at least two class candidates exist, otherwise unresolved with
reason `conflicting_binding`. Unknown bases are `unresolved`
(`base_unresolved`); builtin (`builtin_base`) and out-of-repository
(`external_dependency`) bases are `external`. Self-inheritance is unresolved
(`self_inheritance`) and never creates a self-edge; larger cycles resolve their
declared base edges, and method lookup stops on cycles.

`super().method()` resolves only for zero-argument `super()` inside a direct
ordinary instance method or classmethod of a class with a complete, resolved
inheritance hierarchy. It searches the base classes (not the current class),
skips static methods (`super_in_static_method`), nested functions
(`super_in_nested_function`), explicit-argument forms (`super_with_arguments`)
and calls without a statically known class (`unsupported_super_scope`), and
reports `parent_method_not_found` or `incomplete_hierarchy` instead of
guessing. Ambiguous `super()` call candidates are method declaration symbol
IDs, never base-class IDs. This is not full Python MRO or runtime dispatch.

## Integrations
| Feature | Status | Notes |
|---|---|---|
| MCP server (stdio), read-only default | IMPLEMENTED | tested with the official MCP Python client over real stdio |
| Claude Code | PARTIALLY IMPLEMENTED | `claude mcp add` + health check = Connected; no model-driven tool call tested |
| OpenAI Codex | PARTIALLY IMPLEMENTED | manual `config.toml` documented; Codex CLI not available for verification, connection/tool call not tested |
| Mutating agent tools over MCP | IMPLEMENTED (opt-in) | `--allow-agent-tools`; unchanged legacy behavior |

## Not built
| Feature | Status |
|---|---|
| Languages other than Python | NOT IMPLEMENTED |
| Incremental graph updates | PLANNED |
| Embedding-assisted retrieval integration | PLANNED |
| Token-savings benchmark | PLANNED (framework present) |

## Optional legacy features (kept, experimental)
Status: **EXPERIMENTAL** — these older agent, verification, API and dashboard components were not
re-validated end-to-end in this release (no live LLM/Ollama, GitHub or database was used).
Their unit/integration tests pass (see TEST_REPORT.md / CI).

| Feature | Entry point |
|---|---|
| LLM Q&A, review, remediation, findings, reports | `kitehut ask / review / fix / findings / report` |
| Guardian / interactive runtime | `kitehut start` |
| GitHub PR analysis, quality gate | `kitehut github`, `/api/github/*` |
| FastAPI service | `uvicorn app.main:app` (see `docker-compose.yml`) |
| React dashboard | `frontend/` — legacy dashboard; type-checks and builds (`npm ci && npm run build`, exit 0); **not wired to `.kitehut/` knowledge** and not exercised against a running backend in this release |
