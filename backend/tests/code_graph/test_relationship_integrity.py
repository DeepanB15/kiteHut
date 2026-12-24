"""Milestone 4: relationship validation and schema compatibility."""

from __future__ import annotations

import hashlib
import json

from app.code_graph.builder import CodeGraphBuilder
from app.code_graph.models import (
    CODE_GRAPH_SCHEMA_VERSION,
    SUPPORTED_CODE_GRAPH_SCHEMA_VERSIONS,
    EdgeKind,
    GraphEdge,
    ProvenanceKind,
    RelationshipObservation,
    RelationshipResolution,
    SourceFile,
)
from app.code_graph.parsing import ParsingOwner
from app.code_graph.python_extractor import PythonASTExtractor
from app.code_graph.relationships import RelationshipExtractor
from app.code_graph.serialization import (
    deserialize_graph_json,
    serialize_graph_json,
)
from app.code_graph.validation import (
    validate_edge_endpoints,
    validate_graph,
    validate_relationships,
)


def _sf(relative_path: str, content: str) -> SourceFile:
    raw = content.encode("utf-8")
    return SourceFile(
        relative_path=relative_path,
        language="python",
        content=content,
        content_hash=hashlib.sha256(raw).hexdigest(),
        byte_size=len(raw),
        line_count=content.count("\n") + 1 if content else 0,
    )


def _write_repo(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "models.py").write_text(
        "class Base:\n    def helper(self):\n        return 1\n\n"
        "class Child(Base):\n    def run(self):\n        return self.helper()\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        "from pkg.models import Child\n\ndef main():\n    return Child()\n",
        encoding="utf-8",
    )


def _built_graph(tmp_path):
    _write_repo(tmp_path)
    result = CodeGraphBuilder(tmp_path).build()
    assert result.graph is not None, result.errors
    return result.graph


def _node_ids(graph):
    files = {f.relative_path: f.id for f in graph.files}
    symbols = {(s.relative_path, s.qualified_name): s for s in graph.symbols}
    return files, symbols


def _append_invalid_relationship(graph, **overrides):
    """Bypass Pydantic validation to inject one malformed observation."""
    relationship = RelationshipObservation.model_construct(
        id=overrides.pop("id", "relationship:v1:" + "0" * 64),
        repository_id=graph.repository.repository_id,
        kind=overrides.pop("kind", EdgeKind.CALLS),
        resolution=overrides.pop("resolution", RelationshipResolution.RESOLVED),
        discovery_method=overrides.pop("discovery_method", "resolved"),
        source_id=overrides.pop("source_id", "symbol:v1:" + "1" * 64),
        relative_path=overrides.pop("relative_path", "pkg/models.py"),
        target_expression=overrides.pop("target_expression", "missing"),
        target_id=overrides.pop("target_id", None),
        candidate_ids=overrides.pop("candidate_ids", []),
        start_line=overrides.pop("start_line", 1),
        end_line=overrides.pop("end_line", 1),
        start_column=overrides.pop("start_column", 1),
        end_column=overrides.pop("end_column", 2),
        source_hash=overrides.pop("source_hash", "a" * 64),
        reason=overrides.pop("reason", None),
        detail=overrides.pop("detail", None),
        resolution_method=overrides.pop("resolution_method", None),
        metadata=overrides.pop("metadata", {}),
    )
    graph.relationships.append(relationship)
    return relationship


def _codes(result):
    return [diagnostic.code for diagnostic in result.errors]


# ---------------------------------------------------------------------------
# Relationship integrity
# ---------------------------------------------------------------------------


def test_valid_built_graph_passes_relationship_validation(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    valid, diagnostics = validate_relationships(graph)
    assert valid, diagnostics
    assert any(r.kind == EdgeKind.INHERITS for r in graph.relationships)
    result = validate_graph(graph)
    assert result.valid, result.errors


def test_missing_relationship_source_is_reported(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    symbol_id = graph.symbols[0].id
    relationship = _append_invalid_relationship(
        graph,
        source_id="symbol:v1:" + "f" * 64,
        target_id=symbol_id,
    )

    valid, diagnostics = validate_relationships(graph)

    assert not valid
    assert any(
        d.code == "invalid_relationship_source" and d.entity_id == relationship.id
        for d in diagnostics
    )


def test_missing_resolved_target_is_reported(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    symbol_id = graph.symbols[0].id
    relationship = _append_invalid_relationship(
        graph,
        source_id=symbol_id,
        target_id="symbol:v1:" + "e" * 64,
    )

    _, diagnostics = validate_relationships(graph)

    assert any(
        d.code == "invalid_relationship_target" and d.entity_id == relationship.id
        for d in diagnostics
    )


def test_inherits_target_must_be_a_class(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    function_symbol = next(
        symbol for symbol in graph.symbols if symbol.kind.value == "function"
    )
    class_symbol = next(
        symbol for symbol in graph.symbols if symbol.kind.value == "class"
    )
    relationship = _append_invalid_relationship(
        graph,
        kind=EdgeKind.INHERITS,
        source_id=class_symbol.id,
        target_id=function_symbol.id,
    )

    _, diagnostics = validate_relationships(graph)

    assert any(
        d.code == "invalid_relationship_target" and d.entity_id == relationship.id
        for d in diagnostics
    )


def test_calls_target_must_be_callable_or_constructor_symbol(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    module_symbol = next(
        symbol for symbol in graph.symbols if symbol.kind.value == "module"
    )
    function_symbol = next(
        symbol for symbol in graph.symbols if symbol.kind.value == "function"
    )
    source_file = next(
        f for f in graph.files if f.relative_path == module_symbol.relative_path
    )
    edge = GraphEdge(
        repository_id=graph.repository.repository_id,
        source_id=function_symbol.id,
        target_id=module_symbol.id,
        kind=EdgeKind.CALLS,
        provenance_kind=ProvenanceKind.CALL_SITE,
        source_file=module_symbol.relative_path,
        start_line=1,
        end_line=1,
        start_column=1,
        end_column=2,
        source_hash=source_file.content_hash,
    )
    graph.edges.append(edge)

    valid, diagnostics = validate_edge_endpoints(graph)

    assert not valid
    assert any(d.code == "invalid_edge_target" and d.entity_id == edge.id for d in diagnostics)


def test_inherits_edge_endpoints_must_be_classes(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    class_symbol = next(
        symbol for symbol in graph.symbols if symbol.kind.value == "class"
    )
    function_symbol = next(
        symbol for symbol in graph.symbols if symbol.kind.value == "function"
    )
    source_file = next(
        f for f in graph.files if f.relative_path == class_symbol.relative_path
    )
    edge = GraphEdge(
        repository_id=graph.repository.repository_id,
        source_id=class_symbol.id,
        target_id=function_symbol.id,
        kind=EdgeKind.INHERITS,
        provenance_kind=ProvenanceKind.INHERITANCE,
        source_file=class_symbol.relative_path,
        start_line=1,
        end_line=1,
        start_column=1,
        end_column=2,
        source_hash=source_file.content_hash,
    )
    graph.edges.append(edge)

    valid, diagnostics = validate_edge_endpoints(graph)

    assert not valid
    assert any(d.code == "invalid_edge_target" and d.entity_id == edge.id for d in diagnostics)


def test_missing_ambiguous_candidate_is_reported(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    symbol_ids = [symbol.id for symbol in graph.symbols]
    relationship = _append_invalid_relationship(
        graph,
        resolution=RelationshipResolution.AMBIGUOUS,
        source_id=symbol_ids[0],
        target_id=None,
        candidate_ids=[symbol_ids[1], "symbol:v1:" + "d" * 64],
        reason="ambiguous_call",
    )

    _, diagnostics = validate_relationships(graph)

    assert any(
        d.code == "invalid_relationship_candidate"
        and d.entity_id == relationship.id
        for d in diagnostics
    )


def test_duplicate_relationship_id_is_reported(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    symbol_ids = [symbol.id for symbol in graph.symbols]
    first = _append_invalid_relationship(
        graph,
        id="relationship:v1:" + "c" * 64,
        resolution=RelationshipResolution.UNRESOLVED,
        source_id=symbol_ids[0],
        reason="no_visible_target",
    )
    second = _append_invalid_relationship(
        graph,
        id=first.id,
        resolution=RelationshipResolution.UNRESOLVED,
        source_id=symbol_ids[0],
        reason="no_visible_target",
    )

    _, diagnostics = validate_relationships(graph)

    duplicates = [
        d for d in diagnostics if d.code == "duplicate_relationship_id"
    ]
    assert len(duplicates) == 1
    assert duplicates[0].entity_id == second.id


def test_invalid_resolution_contracts_are_reported(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    symbol_ids = [symbol.id for symbol in graph.symbols]

    resolved_with_candidates = _append_invalid_relationship(
        graph,
        resolution=RelationshipResolution.RESOLVED,
        source_id=symbol_ids[0],
        target_id=symbol_ids[1],
        candidate_ids=[symbol_ids[1], symbol_ids[2]],
    )
    ambiguous_with_target = _append_invalid_relationship(
        graph,
        resolution=RelationshipResolution.AMBIGUOUS,
        source_id=symbol_ids[0],
        target_id=symbol_ids[1],
        candidate_ids=[symbol_ids[1], symbol_ids[2]],
        reason="ambiguous_call",
    )
    unresolved_without_reason = _append_invalid_relationship(
        graph,
        resolution=RelationshipResolution.UNRESOLVED,
        source_id=symbol_ids[0],
        reason=None,
    )

    _, diagnostics = validate_relationships(graph)

    contract_ids = {
        d.entity_id for d in diagnostics if d.code == "invalid_relationship_contract"
    }
    assert resolved_with_candidates.id in contract_ids
    assert ambiguous_with_target.id in contract_ids
    assert unresolved_without_reason.id in contract_ids


def test_validate_graph_rejects_invalid_relationship(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    _append_invalid_relationship(
        graph,
        source_id="symbol:v1:" + "f" * 64,
        target_id=graph.symbols[0].id,
    )

    result = validate_graph(graph)

    assert not result.valid
    assert "invalid_relationship_source" in _codes(result)


# ---------------------------------------------------------------------------
# Schema compatibility
# ---------------------------------------------------------------------------


def _source_file_relationships(relative_path, content):
    sf = _sf(relative_path, content)
    owner = ParsingOwner()
    declarations = PythonASTExtractor().extract(sf, owner=owner)
    result = RelationshipExtractor().extract(
        [sf], declarations, "test-repo", owner=owner
    )
    return declarations, result


def test_schema_version_two_and_supported_set() -> None:
    assert CODE_GRAPH_SCHEMA_VERSION == 2
    assert 1 in SUPPORTED_CODE_GRAPH_SCHEMA_VERSIONS
    assert 2 in SUPPORTED_CODE_GRAPH_SCHEMA_VERSIONS


def test_schema_two_round_trip_preserves_inherits_and_is_deterministic(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    assert graph.schema_version == 2
    payload = serialize_graph_json(graph)
    restored, validation = deserialize_graph_json(payload)

    assert validation.valid and restored is not None
    assert restored.schema_version == 2
    assert serialize_graph_json(restored) == payload
    assert any(r.kind == EdgeKind.INHERITS for r in restored.relationships)
    assert any(e.kind == EdgeKind.INHERITS for e in restored.edges)
    assert serialize_graph_json(restored) == serialize_graph_json(restored)


def test_schema_one_artifact_loads_with_backward_compatibility(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    payload = json.loads(serialize_graph_json(graph))
    payload["schema_version"] = 1
    # Schema-1 artifacts predate INHERITS observations; removing the
    # relationships field also proves the default-safe loading path.
    payload.pop("relationships", None)

    restored, validation = deserialize_graph_json(json.dumps(payload))

    assert validation.valid and restored is not None
    assert restored.schema_version == 1
    assert restored.relationships == []


def test_unsupported_schema_version_still_rejected(tmp_path) -> None:
    graph = _built_graph(tmp_path)
    payload = json.loads(serialize_graph_json(graph))
    payload["schema_version"] = 3

    restored, validation = deserialize_graph_json(json.dumps(payload))

    assert restored is None
    assert [d.code for d in validation.errors] == ["graph_schema_incompatible"]
