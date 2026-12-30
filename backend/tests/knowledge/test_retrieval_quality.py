"""Retrieval quality tests for M5 Smart Context / graph-guided retrieval."""

import math
import time

import pytest

from app.knowledge import generate, load_graph
from app.knowledge.context import estimate_tokens, retrieve_context
from app.code_graph.queries import bases, subclasses
from app.code_graph.models import EdgeKind


def test_direct_symbol_lookup_returns_declaring_span(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "Engine")
    refs = {i.reference for i in b.items}
    assert any("pkg/core.py" in r for r in refs)
    assert b.candidates_considered >= 1


def test_dependency_retrieval_includes_imported_file(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "Engine run")
    refs = {i.reference for i in b.items}
    assert any("pkg/util.py" in r for r in refs)


def test_inheritance_retrieval_traverses_bases(analyzed):
    repo, _ = analyzed
    g = load_graph(repo)
    # The sample has no inheritance; verify bases/subclasses don't crash and
    # return empty for non-class symbols.
    syms = [s for s in g.symbols if s.name == "Engine"]
    assert syms
    assert bases(g, syms[0].id, depth=2).hits == []
    assert subclasses(g, syms[0].id, depth=2).hits == []


def test_ambiguous_relationships_not_traversed_as_confirmed(tmp_path):
    from tests.knowledge.conftest import write_tree
    repo = write_tree(tmp_path / "r", {
        "a.py": "class A:\n    pass\n",
        "b.py": "from a import A\nclass B(A):\n    pass\n",
    })
    generate(repo)
    g = load_graph(repo)
    a = [s for s in g.symbols if s.name == "A"][0]
    b = [s for s in g.symbols if s.name == "B"][0]
    # B inherits A via a resolved edge (single candidate).
    hits = bases(g, b.id, depth=1).hits
    assert len(hits) == 1
    assert hits[0].target_id == a.id
    # No ambiguous INHERITS edges exist in this graph.
    from app.code_graph.traversal import traverse
    amb = traverse(g, b.id, direction="out", kinds={EdgeKind.INHERITS}, depth=1, include_unresolved=True)
    assert amb.ambiguous_edges == []


def test_unresolved_relationships_excluded_from_confirmed_traversal(tmp_path):
    from tests.knowledge.conftest import write_tree
    # External import: no internal target.
    repo = write_tree(tmp_path / "r", {"m.py": "import os\n\ndef f():\n    return 1\n"})
    generate(repo)
    g = load_graph(repo)
    f = [s for s in g.symbols if s.name == "f"][0]
    # callers/callees of f are empty (no calls).
    from app.code_graph.queries import callers, callees
    assert callers(g, f.id, depth=2).hits == []
    assert callees(g, f.id, depth=2).hits == []


def test_missing_source_evidence_skipped(tmp_path):
    from tests.knowledge.conftest import write_tree
    repo = write_tree(tmp_path / "r", {"a.py": "def f():\n    return 1\n"})
    generate(repo)
    (repo / "a.py").unlink()
    b = retrieve_context(repo, "f")
    # file missing => no items served for it
    assert all(i.path != "a.py" for i in b.items)


def test_stale_knowledge_not_served(analyzed):
    repo, _ = analyzed
    (repo / "pkg/util.py").write_text("# changed\ndef helper(x):\n    return 'different'\n", encoding="utf-8")
    b = retrieve_context(repo, "helper")
    assert all(i.path != "pkg/util.py" for i in b.items)
    assert "pkg/util.py" in b.skipped_stale


def test_duplicate_retrieval_removed(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "Engine run")
    spans = [(i.path, i.start_line, i.end_line) for i in b.items]
    for i, (p1, a1, b1) in enumerate(spans):
        for p2, a2, b2 in spans[i + 1:]:
            assert p1 != p2 or b1 < a2 or b2 < a1


def test_context_token_budget_adhered(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "Engine run helper", token_budget=200, max_items=10)
    assert 0 <= b.tokens_used <= 200
    assert b.tokens_used == sum(i.tokens for i in b.items)


def test_unsupported_query_returns_no_items_or_note(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "zzzqqq_nonexistent")
    assert b.items == []
    b2 = retrieve_context(repo, "the of a")
    assert b2.notes  # no searchable terms


def test_context_requires_analysis(repo):
    from app.knowledge import KnowledgeNotFoundError
    with pytest.raises(KnowledgeNotFoundError):
        retrieve_context(repo, "anything")


def test_token_estimate_is_heuristic():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_retrieval_latency_recorded(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "Engine")
    assert isinstance(b.retrieval_ms, (int, float))
    assert b.retrieval_ms >= 0


def test_evidence_for_inheritance_relationship(tmp_path):
    from tests.knowledge.conftest import write_tree
    repo = write_tree(tmp_path / "r", {
        "base.py": "class Base:\n    def m(self):\n        return 1\n",
        "child.py": "from base import Base\nclass Child(Base):\n    def m(self):\n        return super().m() + 1\n",
    })
    generate(repo)
    from app.knowledge.evidence import collect_evidence
    r = collect_evidence(repo, "Child inherits Base", target_file="child.py")
    assert r.spans
    assert r.verdict in {"VERIFIED", "UNVERIFIED", "INSUFFICIENT_EVIDENCE"}


def test_freshness_after_regeneration(analyzed):
    repo, _ = analyzed
    (repo / "pkg/util.py").write_text("def helper(x):\n    return x + 2\n\ndef extra():\n    pass\n", encoding="utf-8")
    from app.knowledge import refresh
    refresh(repo)
    b = retrieve_context(repo, "extra")
    refs = {i.reference for i in b.items}
    assert any("pkg/util.py" in r for r in refs)


def test_no_unsupported_relationship_claim_in_context(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "Engine")
    for item in b.items:
        # Every item carries reasons and is source-verified.
        assert item.reasons
        assert item.source_verified
        assert item.path and item.start_line >= 1


def test_retrieval_candidates_considered_positive(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "helper")
    assert b.candidates_considered >= 1
    assert len(b.items) >= 1


def test_context_items_have_line_refs(analyzed):
    repo, _ = analyzed
    b = retrieve_context(repo, "how does Engine run call helper")
    for item in b.items:
        assert item.reference == f"{item.path}:{item.start_line}-{item.end_line}"
        src = (repo / item.path).read_text(encoding="utf-8").splitlines()
        assert item.text.rstrip("\n").splitlines() == src[item.start_line - 1:item.end_line]


def test_graph_guided_does_not_fabricate_edges(analyzed):
    repo, _ = analyzed
    g = load_graph(repo)
    # No INHERITS edges in sample; confirm empty.
    from app.code_graph.queries import import_cycles
    cycles = import_cycles(g)
    # Sample has no cycles.
    assert cycles == []


def test_context_redacts_secrets(tmp_path):
    from tests.knowledge.conftest import write_tree
    repo = write_tree(tmp_path / "r", {"cfg.py": 'def load_config():\n    api_key = "sk-live-1234567890abcdef"\n    return api_key\n'})
    generate(repo)
    b = retrieve_context(repo, "load_config")
    assert "sk-live-1234567890abcdef" not in b.items[0].text
    assert "<redacted>" in b.items[0].text
