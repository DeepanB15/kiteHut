"""Milestone 4: INHERITS, inherited method resolution, super(), cross-module calls."""

from __future__ import annotations

import hashlib

from app.code_graph.models import (
    EdgeKind,
    RelationshipResolution,
    SourceFile,
    SymbolKind,
    compute_symbol_id,
)
from app.code_graph.parsing import ParsingOwner
from app.code_graph.python_extractor import PythonASTExtractor
from app.code_graph.relationships import RelationshipExtractor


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


def _extract(files, repository_id="test-repo"):
    owner = ParsingOwner()
    extractor = PythonASTExtractor()
    declarations = []
    for sf in files:
        declarations.extend(extractor.extract(sf, owner=owner))
    result = RelationshipExtractor().extract(
        source_files=files,
        declarations=declarations,
        repository_id=repository_id,
        owner=owner,
    )
    return declarations, result


def _decl(declarations, name, kind=None, path=None):
    matches = [
        d
        for d in declarations
        if d.name == name and (kind is None or d.kind == kind) and (path is None or d.relative_path == path)
    ]
    assert len(matches) >= 1, f"missing declaration {name}"
    return matches[0]


def _symbol_id(decl, repository_id="test-repo") -> str:
    return compute_symbol_id(
        repository_id,
        decl.relative_path,
        decl.qualified_name,
        decl.kind,
        decl.occurrence_ordinal,
    )


def _observations(result, kind, resolution=None):
    return [
        item
        for item in result.relationships
        if item.kind == kind and (resolution is None or item.resolution == resolution)
    ]


def _calls_from(result, caller):
    source_id = _symbol_id(caller)
    return [
        edge
        for edge in result.edges
        if edge.kind == EdgeKind.CALLS and edge.source_id == source_id
    ]


def _inherits_edges(result):
    return [edge for edge in result.edges if edge.kind == EdgeKind.INHERITS]


# ---------------------------------------------------------------------------
# Inheritance extraction and resolution
# ---------------------------------------------------------------------------


def test_same_file_inheritance_resolves() -> None:
    declarations, result = _extract([
        _sf("pkg/models.py", "class Base:\n    pass\n\nclass Child(Base):\n    pass\n")
    ])
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    base = _decl(declarations, "Base", SymbolKind.CLASS)

    edges = _inherits_edges(result)
    assert [(e.source_id, e.target_id) for e in edges] == [
        (_symbol_id(child), _symbol_id(base))
    ]
    assert edges[0].provenance_kind.value == "inheritance"
    observations = _observations(result, EdgeKind.INHERITS, RelationshipResolution.RESOLVED)
    assert len(observations) == 1
    assert observations[0].target_id == _symbol_id(base)
    assert observations[0].target_expression == "Base"


def test_imported_base_resolves() -> None:
    declarations, result = _extract([
        _sf("pkg/base.py", "class Base:\n    pass\n"),
        _sf("pkg/child.py", "from pkg.base import Base\n\nclass Child(Base):\n    pass\n"),
    ])
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    base = _decl(declarations, "Base", SymbolKind.CLASS)

    edges = _inherits_edges(result)
    assert [(e.source_id, e.target_id) for e in edges] == [
        (_symbol_id(child), _symbol_id(base))
    ]


def test_dotted_module_alias_base_resolves() -> None:
    declarations, result = _extract([
        _sf("package/__init__.py", ""),
        _sf("package/models.py", "class Base:\n    pass\n"),
        _sf(
            "app.py",
            "import package.models as mod\n\nclass Child(mod.Base):\n    pass\n",
        ),
    ])
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    base = _decl(declarations, "Base", SymbolKind.CLASS)

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(base))
    ]


def test_relative_import_base_resolves() -> None:
    declarations, result = _extract([
        _sf("pkg/__init__.py", ""),
        _sf("pkg/base.py", "class Base:\n    pass\n"),
        _sf("pkg/child.py", "from .base import Base\n\nclass Child(Base):\n    pass\n"),
    ])
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    base = _decl(declarations, "Base", SymbolKind.CLASS)

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(base))
    ]


def test_multiple_inheritance_creates_one_edge_per_base() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Mixin:\n    pass\n\nclass Base:\n    pass\n\n"
            "class Child(Base, Mixin):\n    pass\n",
        )
    ])
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    base = _decl(declarations, "Base", SymbolKind.CLASS)
    mixin = _decl(declarations, "Mixin", SymbolKind.CLASS)

    targets = {e.target_id for e in _inherits_edges(result)}
    assert targets == {_symbol_id(base), _symbol_id(mixin)}
    assert len(_observations(result, EdgeKind.INHERITS)) == 2


def test_unknown_base_is_unresolved_without_edge() -> None:
    _, result = _extract([_sf("pkg/models.py", "class Child(Unknown):\n    pass\n")])

    assert _inherits_edges(result) == []
    observations = _observations(result, EdgeKind.INHERITS, RelationshipResolution.UNRESOLVED)
    assert len(observations) == 1
    assert observations[0].reason == "base_unresolved"
    assert observations[0].target_id is None


def test_external_base_is_external_without_edge() -> None:
    _, result = _extract([
        _sf(
            "pkg/models.py",
            "from thirdparty import Mixin\n\nclass Child(Mixin):\n    pass\n",
        )
    ])

    assert _inherits_edges(result) == []
    observations = _observations(result, EdgeKind.INHERITS, RelationshipResolution.EXTERNAL)
    assert len(observations) == 1
    assert observations[0].reason == "external_dependency"


def test_builtin_base_is_external_builtin() -> None:
    _, result = _extract([_sf("pkg/errors.py", "class MyError(Exception):\n    pass\n")])

    assert _inherits_edges(result) == []
    observations = _observations(result, EdgeKind.INHERITS, RelationshipResolution.EXTERNAL)
    assert len(observations) == 1
    assert observations[0].reason == "builtin_base"


def test_ambiguous_base_lists_two_class_candidates_and_no_edge() -> None:
    declarations, result = _extract([
        _sf("pkg/mod.py", "class Base:\n    pass\n"),
        _sf("pkg/mod/__init__.py", "class Base:\n    pass\n"),
        _sf("app.py", "from pkg.mod import Base\n\nclass Child(Base):\n    pass\n"),
    ])

    assert _inherits_edges(result) == []
    observations = _observations(result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS)
    assert len(observations) == 1
    assert len(observations[0].candidate_ids) == 2
    candidate_names = {
        (d.qualified_name, d.relative_path)
        for d in declarations
        if _symbol_id(d) in observations[0].candidate_ids
    }
    assert len(candidate_names) == 2


def test_conflicting_local_and_imported_base_is_ambiguous() -> None:
    declarations, result = _extract([
        _sf("pkg/other.py", "class Base:\n    pass\n"),
        _sf(
            "pkg/models.py",
            "from pkg.other import Base\n\nclass Base:\n    pass\n\n"
            "class Child(Base):\n    pass\n",
        ),
    ])

    local_base = [d for d in declarations if d.name == "Base" and d.relative_path == "pkg/models.py"][0]
    imported_base = [d for d in declarations if d.name == "Base" and d.relative_path == "pkg/other.py"][0]
    assert _inherits_edges(result) == []
    observations = _observations(result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS)
    assert len(observations) == 1
    assert observations[0].reason == "conflicting_binding"
    assert set(observations[0].candidate_ids) == {
        _symbol_id(local_base),
        _symbol_id(imported_base),
    }


def test_single_local_candidate_with_external_import_conflict_is_unresolved() -> None:
    _, result = _extract([
        _sf(
            "pkg/models.py",
            "from thirdparty import Base\n\nclass Base:\n    pass\n\n"
            "class Child(Base):\n    pass\n",
        )
    ])

    assert _inherits_edges(result) == []
    observations = _observations(result, EdgeKind.INHERITS, RelationshipResolution.UNRESOLVED)
    assert len(observations) == 1
    assert observations[0].reason == "conflicting_binding"
    assert observations[0].candidate_ids == []


def test_self_inheritance_is_unresolved_and_no_self_edge() -> None:
    _, result = _extract([_sf("pkg/models.py", "class A(A):\n    pass\n")])

    assert _inherits_edges(result) == []
    observations = _observations(result, EdgeKind.INHERITS, RelationshipResolution.UNRESOLVED)
    assert len(observations) == 1
    assert observations[0].reason == "self_inheritance"


def test_circular_inheritance_resolves_declarations_and_terminates() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class A(B):\n    def run(self):\n        return self.missing()\n\n"
            "class B(A):\n    pass\n",
        )
    ])
    a = _decl(declarations, "A", SymbolKind.CLASS)
    b = _decl(declarations, "B", SymbolKind.CLASS)

    edges = _inherits_edges(result)
    assert {(e.source_id, e.target_id) for e in edges} == {
        (_symbol_id(a), _symbol_id(b)),
        (_symbol_id(b), _symbol_id(a)),
    }
    # Method lookup must terminate on the cycle.
    assert _calls_from(result, _decl(declarations, "run", SymbolKind.METHOD)) == []


# ---------------------------------------------------------------------------
# Inherited method resolution
# ---------------------------------------------------------------------------


def _method_call_result(source: str, files=None):
    files = files or [_sf("pkg/models.py", source)]
    declarations, result = _extract(files)
    run = _decl(declarations, "run", SymbolKind.METHOD)
    return declarations, result, run


def test_inherited_self_method_resolves() -> None:
    declarations, result, run = _method_call_result(
        "class Base:\n    def helper(self):\n        return 1\n\n"
        "class Child(Base):\n    def run(self):\n        return self.helper()\n"
    )
    base_helper = _decl(declarations, "helper", SymbolKind.METHOD, path="pkg/models.py")

    edges = _calls_from(result, run)
    assert [e.target_id for e in edges] == [_symbol_id(base_helper)]
    assert edges[0].metadata["via"] == "inherited_method"
    resolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.RESOLVED)
    assert len(resolved) == 1
    assert resolved[0].target_id == _symbol_id(base_helper)


def test_local_method_overrides_inherited_method() -> None:
    declarations, result, run = _method_call_result(
        "class Base:\n    def helper(self):\n        return 1\n\n"
        "class Child(Base):\n    def helper(self):\n        return 2\n\n"
        "    def run(self):\n        return self.helper()\n"
    )
    helpers = [d for d in declarations if d.name == "helper" and d.kind == SymbolKind.METHOD]
    child_helper = next(d for d in helpers if "Child" in d.qualified_name)

    assert [e.target_id for e in _calls_from(result, run)] == [_symbol_id(child_helper)]


def test_grandparent_method_resolves() -> None:
    declarations, result, run = _method_call_result(
        "class A:\n    def helper(self):\n        return 1\n\n"
        "class B(A):\n    pass\n\n"
        "class C(B):\n    def run(self):\n        return self.helper()\n"
    )
    a_helper = next(
        d for d in declarations if d.name == "helper" and "A.helper" in d.qualified_name
    )
    assert [e.target_id for e in _calls_from(result, run)] == [_symbol_id(a_helper)]


def test_multiple_candidate_methods_remain_ambiguous() -> None:
    declarations, result, run = _method_call_result(
        "class A:\n    def helper(self):\n        return 1\n\n"
        "class B:\n    def helper(self):\n        return 2\n\n"
        "class C(A, B):\n    def run(self):\n        return self.helper()\n"
    )
    helpers = {
        _symbol_id(d)
        for d in declarations
        if d.name == "helper" and d.kind == SymbolKind.METHOD
    }
    assert _calls_from(result, run) == []
    ambiguous = _observations(result, EdgeKind.CALLS, RelationshipResolution.AMBIGUOUS)
    assert len(ambiguous) == 1
    assert set(ambiguous[0].candidate_ids) == helpers
    assert all(cid in helpers for cid in ambiguous[0].candidate_ids)


def test_incomplete_hierarchy_does_not_resolve_confidently() -> None:
    files = [
        _sf("pkg/base.py", "class Base:\n    def helper(self):\n        return 1\n"),
        _sf(
            "pkg/child.py",
            "from thirdparty import Mixin\nfrom pkg.base import Base\n\n"
            "class Child(Base, Mixin):\n"
            "    def run(self):\n"
            "        return self.helper()\n",
        ),
    ]
    declarations, result = _extract(files)
    run = _decl(declarations, "run", SymbolKind.METHOD)

    assert _calls_from(result, run) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "incomplete_hierarchy"


def test_diamond_inheritance_deduplicates_the_shared_method() -> None:
    declarations, result, run = _method_call_result(
        "class A:\n    def helper(self):\n        return 1\n\n"
        "class B(A):\n    pass\n\n"
        "class C(A):\n    pass\n\n"
        "class D(B, C):\n    def run(self):\n        return self.helper()\n"
    )
    a_helper = next(
        d for d in declarations if d.name == "helper" and "A.helper" in d.qualified_name
    )
    assert [e.target_id for e in _calls_from(result, run)] == [_symbol_id(a_helper)]


def test_classmethod_inherited_method_resolves() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Base:\n"
            "    @classmethod\n"
            "    def make(cls):\n"
            "        return cls\n\n"
            "class Child(Base):\n"
            "    @classmethod\n"
            "    def build(cls):\n"
            "        return cls.make()\n",
        )
    ])
    build = _decl(declarations, "build", SymbolKind.METHOD)
    base_make = next(
        d for d in declarations if d.name == "make" and d.kind == SymbolKind.METHOD
    )

    assert [e.target_id for e in _calls_from(result, build)] == [_symbol_id(base_make)]


def test_unsupported_receiver_scope_is_not_resolved() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Service:\n    def helper(self):\n        return 1\n\n"
            "def outside(self):\n    return self.helper()\n",
        )
    ])
    outside = _decl(declarations, "outside", SymbolKind.FUNCTION)

    assert _calls_from(result, outside) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].target_expression == "self.helper"


# ---------------------------------------------------------------------------
# super() resolution
# ---------------------------------------------------------------------------


def _super_result(source: str):
    files = [_sf("pkg/models.py", source)]
    declarations, result = _extract(files)
    return declarations, result


def test_super_instance_method_resolves() -> None:
    declarations, result = _super_result(
        "class Base:\n    def hello(self):\n        return 'base'\n\n"
        "class Child(Base):\n    def hello(self):\n        return super().hello()\n"
    )
    child_hello = next(
        d for d in declarations if d.name == "hello" and "Child.hello" in d.qualified_name
    )
    base_hello = next(
        d for d in declarations if d.name == "hello" and "Base.hello" in d.qualified_name
    )

    edges = _calls_from(result, child_hello)
    assert [e.target_id for e in edges] == [_symbol_id(base_hello)]
    assert edges[0].metadata["via"] == "super_method"


def test_super_classmethod_resolves() -> None:
    declarations, result = _super_result(
        "class Base:\n"
        "    @classmethod\n"
        "    def build(cls):\n"
        "        return cls\n\n"
        "class Child(Base):\n"
        "    @classmethod\n"
        "    def build(cls):\n"
        "        return super().build()\n"
    )
    child_build = next(
        d for d in declarations if d.name == "build" and "Child.build" in d.qualified_name
    )
    base_build = next(
        d for d in declarations if d.name == "build" and "Base.build" in d.qualified_name
    )

    assert [e.target_id for e in _calls_from(result, child_build)] == [
        _symbol_id(base_build)
    ]


def test_super_in_staticmethod_is_unresolved() -> None:
    declarations, result = _super_result(
        "class Base:\n    @staticmethod\n    def work():\n        return 1\n\n"
        "class Child(Base):\n    @staticmethod\n    def work():\n        return super().work()\n"
    )
    child_work = next(
        d for d in declarations if d.name == "work" and "Child.work" in d.qualified_name
    )

    assert _calls_from(result, child_work) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "super_in_static_method"


def test_super_in_nested_function_is_unresolved() -> None:
    declarations, result = _super_result(
        "class Base:\n    def hello(self):\n        return 1\n\n"
        "class Child(Base):\n"
        "    def hello(self):\n"
        "        def inner():\n"
        "            return super().hello()\n"
        "        return inner()\n"
    )
    inner = _decl(declarations, "inner", SymbolKind.FUNCTION)

    assert _calls_from(result, inner) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    super_observations = [
        item
        for item in unresolved
        if item.reason == "super_in_nested_function"
    ]
    assert len(super_observations) == 1


def test_super_with_explicit_arguments_is_unresolved() -> None:
    declarations, result = _super_result(
        "class Base:\n    def hello(self):\n        return 1\n\n"
        "class Child(Base):\n"
        "    def hello(self):\n"
        "        return super(Child, self).hello()\n"
    )
    child_hello = next(
        d for d in declarations if d.name == "hello" and "Child.hello" in d.qualified_name
    )

    assert _calls_from(result, child_hello) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "super_with_arguments"


def test_super_ambiguous_candidates_are_method_ids_not_base_ids() -> None:
    declarations, result = _super_result(
        "class A:\n    def hello(self):\n        return 1\n\n"
        "class B:\n    def hello(self):\n        return 2\n\n"
        "class Child(A, B):\n    def hello(self):\n        return super().hello()\n"
    )
    child_hello = next(
        d for d in declarations if d.name == "hello" and "Child.hello" in d.qualified_name
    )
    method_ids = {
        _symbol_id(d)
        for d in declarations
        if d.name == "hello" and d.kind == SymbolKind.METHOD
    }
    base_ids = {
        _symbol_id(d)
        for d in declarations
        if d.kind == SymbolKind.CLASS
    }

    assert _calls_from(result, child_hello) == []
    ambiguous = _observations(result, EdgeKind.CALLS, RelationshipResolution.AMBIGUOUS)
    assert len(ambiguous) == 1
    assert set(ambiguous[0].candidate_ids) == method_ids - {_symbol_id(child_hello)}
    assert not (set(ambiguous[0].candidate_ids) & base_ids)


def test_super_missing_parent_implementation_is_unresolved() -> None:
    declarations, result = _super_result(
        "class Base:\n    pass\n\n"
        "class Child(Base):\n    def hello(self):\n        return super().missing()\n"
    )
    child_hello = _decl(declarations, "hello", SymbolKind.METHOD)

    assert _calls_from(result, child_hello) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "parent_method_not_found"


def test_super_with_unknown_parent_is_incomplete_not_confident() -> None:
    declarations, result = _super_result(
        "class Child(UnknownBase):\n    def hello(self):\n        return super().hello()\n"
    )
    child_hello = _decl(declarations, "hello", SymbolKind.METHOD)

    assert _calls_from(result, child_hello) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "incomplete_hierarchy"


# ---------------------------------------------------------------------------
# Cross-module class method resolution
# ---------------------------------------------------------------------------


def test_module_alias_class_method_call_resolves() -> None:
    files = [
        _sf("pkg/__init__.py", ""),
        _sf(
            "pkg/models.py",
            "class User:\n    def save(self):\n        return self\n",
        ),
        _sf(
            "services.py",
            "import pkg.models as models\n\n"
            "def persist(user):\n"
            "    return models.User.save(user)\n",
        ),
    ]
    declarations, result = _extract(files)
    persist = _decl(declarations, "persist", SymbolKind.FUNCTION)
    save = _decl(declarations, "save", SymbolKind.METHOD, path="pkg/models.py")

    edges = _calls_from(result, persist)
    assert [e.target_id for e in edges] == [_symbol_id(save)]
    assert edges[0].metadata["via"] == "module_class_method"


def test_module_alias_constructor_call_behavior_preserved() -> None:
    files = [
        _sf("pkg/__init__.py", ""),
        _sf("pkg/models.py", "class User:\n    pass\n"),
        _sf(
            "services.py",
            "import pkg.models as models\n\ndef build():\n    return models.User()\n",
        ),
    ]
    declarations, result = _extract(files)
    build = _decl(declarations, "build", SymbolKind.FUNCTION)
    user = _decl(declarations, "User", SymbolKind.CLASS)

    edges = _calls_from(result, build)
    assert [e.target_id for e in edges] == [_symbol_id(user)]


def test_imported_class_method_call_resolves() -> None:
    files = [
        _sf("pkg/__init__.py", ""),
        _sf(
            "pkg/models.py",
            "class User:\n    def save(self):\n        return self\n",
        ),
        _sf(
            "services.py",
            "from pkg.models import User\n\n"
            "def persist(user):\n"
            "    return User.save(user)\n",
        ),
    ]
    declarations, result = _extract(files)
    persist = _decl(declarations, "persist", SymbolKind.FUNCTION)
    save = _decl(declarations, "save", SymbolKind.METHOD, path="pkg/models.py")

    edges = _calls_from(result, persist)
    assert [e.target_id for e in edges] == [_symbol_id(save)]
    assert edges[0].metadata["via"] == "imported_class_method"


def test_cross_module_inherited_class_method_resolves() -> None:
    files = [
        _sf("pkg/__init__.py", ""),
        _sf(
            "pkg/models.py",
            "class Base:\n    def save(self):\n        return self\n\n"
            "class User(Base):\n    pass\n",
        ),
        _sf(
            "services.py",
            "import pkg.models as models\n\n"
            "def persist(user):\n"
            "    return models.User.save(user)\n",
        ),
    ]
    declarations, result = _extract(files)
    persist = _decl(declarations, "persist", SymbolKind.FUNCTION)
    save = _decl(
        declarations,
        "save",
        SymbolKind.METHOD,
        path="pkg/models.py",
    )

    edges = _calls_from(result, persist)
    assert [e.target_id for e in edges] == [_symbol_id(save)]
    assert edges[0].metadata["via"] == "inherited_class_method"


# ---------------------------------------------------------------------------
# Multiple and diamond inheritance review coverage
# ---------------------------------------------------------------------------


def test_diamond_keeps_candidates_from_both_branches() -> None:
    declarations, result, run = _method_call_result(
        "class A:\n    def run(self):\n        return 1\n\n"
        "class B(A):\n    pass\n\n"
        "class C(A):\n    def run(self):\n        return 2\n\n"
        "class D(B, C):\n    def go(self):\n        return self.run()\n"
    )
    go = _decl(declarations, "go", SymbolKind.METHOD)
    run_methods = {
        _symbol_id(d)
        for d in declarations
        if d.name == "run" and d.kind == SymbolKind.METHOD
    }

    assert _calls_from(result, go) == []
    ambiguous = _observations(result, EdgeKind.CALLS, RelationshipResolution.AMBIGUOUS)
    assert len(ambiguous) == 1
    assert set(ambiguous[0].candidate_ids) == run_methods
    assert len(run_methods) == 2


def test_multiple_inheritance_both_parents_define_method_is_ambiguous() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class A:\n    def helper(self):\n        return 1\n\n"
            "class B:\n    def helper(self):\n        return 2\n\n"
            "class C(A, B):\n"
            "    def go(self):\n"
            "        return self.helper()\n",
        )
    ])
    go = _decl(declarations, "go", SymbolKind.METHOD)
    helpers = {
        _symbol_id(d)
        for d in declarations
        if d.name == "helper" and d.kind == SymbolKind.METHOD
    }

    assert _calls_from(result, go) == []
    ambiguous = _observations(result, EdgeKind.CALLS, RelationshipResolution.AMBIGUOUS)
    assert len(ambiguous) == 1
    assert set(ambiguous[0].candidate_ids) == helpers


def test_multiple_inheritance_only_one_parent_defines_method() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class A:\n    pass\n\n"
            "class B(A):\n    def helper(self):\n        return 1\n\n"
            "class C(A):\n    pass\n\n"
            "class D(B, C):\n"
            "    def go(self):\n"
            "        return self.helper()\n",
        )
    ])
    go = _decl(declarations, "go", SymbolKind.METHOD)
    helper = _decl(declarations, "helper", SymbolKind.METHOD)

    assert [e.target_id for e in _calls_from(result, go)] == [_symbol_id(helper)]


def test_duplicate_base_and_duplicate_paths_deduplicate() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class B:\n"
            "    def run(self):\n"
            "        return 1\n\n"
            "class D(B, B):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        )
    ])
    go = _decl(declarations, "go", SymbolKind.METHOD)
    base = _decl(declarations, "B", SymbolKind.CLASS)
    child = _decl(declarations, "D", SymbolKind.CLASS)
    run = _decl(declarations, "run", SymbolKind.METHOD)

    edges = _inherits_edges(result)
    assert {e.target_id for e in edges} == {_symbol_id(base)}
    assert all(e.source_id == _symbol_id(child) for e in edges)
    assert len(_observations(result, EdgeKind.INHERITS)) == 2
    assert [e.target_id for e in _calls_from(result, go)] == [_symbol_id(run)]


def test_incomplete_hierarchy_does_not_resolve_to_resolved_parent() -> None:
    declarations, result, _ = _method_call_result(
        "class A:\n    def run(self):\n        return 1\n\n"
        "class D(UnknownBase, A):\n"
        "    def go(self):\n"
        "        return self.run()\n"
    )
    go = _decl(declarations, "go", SymbolKind.METHOD)

    assert _calls_from(result, go) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "incomplete_hierarchy"
    inherit_states = {
        o.target_expression: o.resolution
        for o in _observations(result, EdgeKind.INHERITS)
    }
    assert inherit_states["A"] == RelationshipResolution.RESOLVED
    assert inherit_states["UnknownBase"] == RelationshipResolution.UNRESOLVED


def test_external_and_resolved_base_is_incomplete() -> None:
    files = [
        _sf("pkg/base.py", "class Base:\n    def helper(self):\n        return 1\n"),
        _sf(
            "pkg/child.py",
            "from thirdparty import Mixin\n"
            "from pkg.base import Base\n\n"
            "class Child(Base, Mixin):\n"
            "    def go(self):\n"
            "        return self.helper()\n",
        ),
    ]
    declarations, result = _extract(files)
    go = _decl(declarations, "go", SymbolKind.METHOD)

    assert _calls_from(result, go) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "incomplete_hierarchy"


def test_unresolved_base_several_levels_up_is_incomplete() -> None:
    declarations, result, _ = _method_call_result(
        "class A:\n    def run(self):\n        return 1\n\n"
        "class B(A, UnknownBase):\n    pass\n\n"
        "class C(B):\n"
        "    def go(self):\n"
        "        return self.run()\n"
    )
    go = _decl(declarations, "go", SymbolKind.METHOD)

    assert _calls_from(result, go) == []
    unresolved = _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "incomplete_hierarchy"


def test_direct_method_precedes_incomplete_bases() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class D(UnknownBase):\n"
            "    def run(self):\n"
            "        return 1\n\n"
            "    def go(self):\n"
            "        return self.run()\n",
        )
    ])
    go = _decl(declarations, "go", SymbolKind.METHOD)
    run = _decl(declarations, "run", SymbolKind.METHOD)

    assert [e.target_id for e in _calls_from(result, go)] == [_symbol_id(run)]
    assert _observations(result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED) == []


# ---------------------------------------------------------------------------
# Nested class resolution review coverage
# ---------------------------------------------------------------------------


def test_same_scope_nested_base_resolves() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Outer:\n"
            "    class Base:\n"
            "        def run(self):\n"
            "            return 1\n\n"
            "    class Child(Base):\n"
            "        def go(self):\n"
            "            return self.run()\n",
        )
    ])
    outer_base = next(
        d for d in declarations
        if d.kind == SymbolKind.CLASS and d.name == "Base" and "Outer.Base" in d.qualified_name
    )
    child = next(
        d for d in declarations
        if d.kind == SymbolKind.CLASS and d.name == "Child" and "Outer.Child" in d.qualified_name
    )
    go = _decl(declarations, "go", SymbolKind.METHOD)
    run = _decl(declarations, "run", SymbolKind.METHOD)

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(outer_base))
    ]
    assert [e.target_id for e in _calls_from(result, go)] == [_symbol_id(run)]


def test_dotted_nested_same_file_base_resolves() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Outer:\n"
            "    class Base:\n"
            "        def run(self):\n"
            "            return 1\n\n"
            "class Child(Outer.Base):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        )
    ])
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    outer_base = next(
        d for d in declarations
        if d.kind == SymbolKind.CLASS and d.name == "Base" and "Outer.Base" in d.qualified_name
    )
    go = _decl(declarations, "go", SymbolKind.METHOD)
    run = _decl(declarations, "run", SymbolKind.METHOD)

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(outer_base))
    ]
    assert [e.target_id for e in _calls_from(result, go)] == [_symbol_id(run)]


def test_nested_class_is_not_treated_as_module_level() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Outer:\n"
            "    class Base:\n"
            "        def run(self):\n"
            "            return 1\n\n"
            "class Child(Base):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        )
    ])
    go = _decl(declarations, "go", SymbolKind.METHOD)

    assert _inherits_edges(result) == []
    unresolved = _observations(result, EdgeKind.INHERITS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "base_unresolved"
    assert _calls_from(result, go) == []


def test_duplicate_same_scope_nested_bases_are_ambiguous() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Outer:\n"
            "    class Base:\n"
            "        pass\n\n"
            "    class Base:\n"
            "        pass\n\n"
            "    class Child(Base):\n"
            "        pass\n",
        )
    ])
    bases = [
        d for d in declarations
        if d.kind == SymbolKind.CLASS and d.name == "Base" and "Outer.Base" in d.qualified_name
    ]

    assert _inherits_edges(result) == []
    ambiguous = _observations(result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS)
    assert len(ambiguous) == 1
    assert set(ambiguous[0].candidate_ids) == {_symbol_id(d) for d in bases}
    assert len(ambiguous[0].candidate_ids) == 2


def test_duplicate_dotted_nested_bases_are_ambiguous() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Outer:\n"
            "    class Base:\n"
            "        pass\n\n"
            "    class Base:\n"
            "        pass\n\n"
            "class Child(Outer.Base):\n"
            "    pass\n",
        )
    ])
    bases = [
        d for d in declarations
        if d.kind == SymbolKind.CLASS and d.name == "Base" and "Outer.Base" in d.qualified_name
    ]

    assert _inherits_edges(result) == []
    ambiguous = _observations(result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS)
    assert len(ambiguous) == 1
    assert set(ambiguous[0].candidate_ids) == {_symbol_id(d) for d in bases}
    assert len(ambiguous[0].candidate_ids) == 2


def test_same_scope_nested_base_precedes_module_level_base() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Base:\n"
            "    pass\n\n"
            "class Outer:\n"
            "    class Base:\n"
            "        def run(self):\n"
            "            return 1\n\n"
            "    class Child(Base):\n"
            "        def go(self):\n"
            "            return self.run()\n",
        )
    ])
    nested_base = next(
        d for d in declarations
        if d.kind == SymbolKind.CLASS and d.name == "Base" and "Outer.Base" in d.qualified_name
    )
    child = next(
        d for d in declarations
        if d.kind == SymbolKind.CLASS and d.name == "Child" and "Outer.Child" in d.qualified_name
    )

    edges = _inherits_edges(result)
    assert [(e.source_id, e.target_id) for e in edges] == [
        (_symbol_id(child), _symbol_id(nested_base))
    ]


def test_cross_module_nested_imported_base_resolves() -> None:
    files = [
        _sf("pkg/__init__.py", ""),
        _sf(
            "pkg/outer.py",
            "class Outer:\n"
            "    class Base:\n"
            "        def run(self):\n"
            "            return 1\n",
        ),
        _sf(
            "pkg/child.py",
            "from pkg.outer import Outer\n\n"
            "class Child(Outer.Base):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        ),
    ]
    declarations, result = _extract(files)
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    nested_base = next(
        d for d in declarations
        if d.kind == SymbolKind.CLASS and "Outer.Base" in d.qualified_name
    )
    go = _decl(declarations, "go", SymbolKind.METHOD)
    run = _decl(declarations, "run", SymbolKind.METHOD, path="pkg/outer.py")

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(nested_base))
    ]
    assert [e.target_id for e in _calls_from(result, go)] == [_symbol_id(run)]


def test_module_alias_nested_base_resolves() -> None:
    files = [
        _sf("pkg/__init__.py", ""),
        _sf(
            "pkg/outer.py",
            "class Outer:\n    class Base:\n        pass\n",
        ),
        _sf(
            "pkg/child.py",
            "import pkg.outer as outer\n\n"
            "class Child(outer.Outer.Base):\n"
            "    pass\n",
        ),
    ]
    declarations, result = _extract(files)
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    nested_base = next(
        d for d in declarations
        if d.kind == SymbolKind.CLASS and "Outer.Base" in d.qualified_name
    )

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(nested_base))
    ]


# ---------------------------------------------------------------------------
# Import-binding conflict review coverage
# ---------------------------------------------------------------------------


def test_local_class_and_module_alias_conflict_for_name_base() -> None:
    _, result = _extract([
        _sf("pkg/mod.py", "class Base:\n    pass\n"),
        _sf(
            "pkg/models.py",
            "import pkg.mod as mod\n\n"
            "class mod:\n"
            "    def run(self):\n"
            "        return 1\n\n"
            "class Child(mod):\n"
            "    pass\n",
        ),
    ])

    assert _inherits_edges(result) == []
    unresolved = _observations(result, EdgeKind.INHERITS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "conflicting_binding"
    assert unresolved[0].candidate_ids == []


def test_local_class_and_module_alias_conflict_for_dotted_base() -> None:
    declarations, result = _extract([
        _sf("pkg/mod.py", "class Base:\n    pass\n"),
        _sf(
            "pkg/models.py",
            "import pkg.mod as mod\n\n"
            "class mod:\n"
            "    class Base:\n"
            "        pass\n\n"
            "class Child(mod.Base):\n"
            "    pass\n",
        ),
    ])
    bases = [d for d in declarations if d.kind == SymbolKind.CLASS and d.name == "Base"]

    assert _inherits_edges(result) == []
    ambiguous = _observations(result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS)
    assert len(ambiguous) == 1
    assert ambiguous[0].reason == "conflicting_binding"
    assert set(ambiguous[0].candidate_ids) == {_symbol_id(d) for d in bases}
    assert len(ambiguous[0].candidate_ids) == 2


def test_multiple_imported_modules_with_same_class_name_are_ambiguous() -> None:
    declarations, result = _extract([
        _sf("pkg/__init__.py", ""),
        _sf("pkg/a.py", "class Base:\n    pass\n"),
        _sf("pkg/b.py", "class Base:\n    pass\n"),
        _sf(
            "pkg/models.py",
            "from pkg.a import Base\n"
            "from pkg.b import Base\n\n"
            "class Child(Base):\n"
            "    pass\n",
        ),
    ])
    bases = [
        d for d in declarations
        if d.kind == SymbolKind.CLASS and d.name == "Base" and d.relative_path in ("pkg/a.py", "pkg/b.py")
    ]

    assert _inherits_edges(result) == []
    ambiguous = _observations(result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS)
    assert len(ambiguous) == 1
    assert ambiguous[0].reason == "conflicting_binding"
    assert set(ambiguous[0].candidate_ids) == {_symbol_id(d) for d in bases}
    assert len(ambiguous[0].candidate_ids) == 2


def test_imported_symbol_alias_used_as_base_resolves() -> None:
    declarations, result = _extract([
        _sf("pkg/__init__.py", ""),
        _sf("pkg/base.py", "class Base:\n    pass\n"),
        _sf(
            "pkg/models.py",
            "from pkg.base import Base as Renamed\n\n"
            "class Child(Renamed):\n"
            "    pass\n",
        ),
    ])
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    base = _decl(declarations, "Base", SymbolKind.CLASS, path="pkg/base.py")

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(base))
    ]


def test_missing_symbol_in_existing_imported_module_is_unresolved() -> None:
    _, result = _extract([
        _sf("pkg/__init__.py", ""),
        _sf("pkg/base.py", "class Other:\n    pass\n"),
        _sf(
            "pkg/models.py",
            "from pkg.base import Missing\n\n"
            "class Child(Missing):\n"
            "    pass\n",
        ),
    ])

    assert _inherits_edges(result) == []
    unresolved = _observations(result, EdgeKind.INHERITS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "imported_symbol_not_found"


def test_external_nested_import_base_is_external() -> None:
    _, result = _extract([
        _sf(
            "pkg/models.py",
            "from thirdparty import Outer\n\n"
            "class Child(Outer.Base):\n"
            "    pass\n",
        )
    ])

    assert _inherits_edges(result) == []
    external = _observations(result, EdgeKind.INHERITS, RelationshipResolution.EXTERNAL)
    assert len(external) == 1
    assert external[0].reason == "external_dependency"


def test_nested_self_inheritance_is_unresolved() -> None:
    _, result = _extract([
        _sf(
            "pkg/models.py",
            "class Outer:\n"
            "    class A(A):\n"
            "        pass\n",
        )
    ])

    assert _inherits_edges(result) == []
    unresolved = _observations(result, EdgeKind.INHERITS, RelationshipResolution.UNRESOLVED)
    assert len(unresolved) == 1
    assert unresolved[0].reason == "self_inheritance"


# ---------------------------------------------------------------------------
# Critical review coverage: traversal order, incomplete hierarchies, imports
# ---------------------------------------------------------------------------


def test_diamond_base_order_does_not_change_ambiguous_candidates() -> None:
    template = (
        "class A:\n"
        "    def run(self):\n"
        "        return 1\n\n"
        "class B(A):\n"
        "    pass\n\n"
        "class C(A):\n"
        "    def run(self):\n"
        "        return 2\n\n"
        "class D({first}, {second}):\n"
        "    def go(self):\n"
        "        return self.run()\n"
    )
    for first, second in (("B", "C"), ("C", "B")):
        declarations, result = _extract([
            _sf("pkg/models.py", template.format(first=first, second=second))
        ])
        go = _decl(declarations, "go", SymbolKind.METHOD)
        run_ids = {
            _symbol_id(d)
            for d in declarations
            if d.name == "run" and d.kind == SymbolKind.METHOD
        }

        assert _calls_from(result, go) == []
        ambiguous = _observations(
            result, EdgeKind.CALLS, RelationshipResolution.AMBIGUOUS
        )
        assert len(ambiguous) == 1
        assert set(ambiguous[0].candidate_ids) == run_ids
        assert len(ambiguous[0].candidate_ids) == 2


def test_redundant_ancestor_base_keeps_all_candidates() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class A:\n"
            "    def run(self):\n"
            "        return 1\n\n"
            "class B(A):\n"
            "    pass\n\n"
            "class C(B):\n"
            "    def run(self):\n"
            "        return 2\n\n"
            "class D(B, C):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        )
    ])
    go = _decl(declarations, "go", SymbolKind.METHOD)
    run_ids = {
        _symbol_id(d)
        for d in declarations
        if d.name == "run" and d.kind == SymbolKind.METHOD
    }

    assert _calls_from(result, go) == []
    ambiguous = _observations(
        result, EdgeKind.CALLS, RelationshipResolution.AMBIGUOUS
    )
    assert len(ambiguous) == 1
    assert set(ambiguous[0].candidate_ids) == run_ids
    assert len(ambiguous[0].candidate_ids) == 2


def test_duplicate_paths_through_redundant_base_deduplicate() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class A:\n"
            "    def run(self):\n"
            "        return 1\n\n"
            "class X(A):\n"
            "    pass\n\n"
            "class Y(X):\n"
            "    pass\n\n"
            "class Z(X, Y):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        )
    ])
    go = _decl(declarations, "go", SymbolKind.METHOD)
    run = _decl(declarations, "run", SymbolKind.METHOD)

    edges = _calls_from(result, go)
    assert [e.target_id for e in edges] == [_symbol_id(run)]
    assert _observations(
        result, EdgeKind.CALLS, RelationshipResolution.AMBIGUOUS
    ) == []


def test_one_resolved_and_one_ambiguous_base_is_incomplete() -> None:
    files = [
        _sf("pkg/base.py", "class Base:\n    def run(self):\n        return 1\n"),
        _sf("pkg/mod.py", "class M:\n    pass\n"),
        _sf("pkg/mod/__init__.py", "class M:\n    pass\n"),
        _sf(
            "pkg/child.py",
            "from pkg.base import Base\n"
            "from pkg.mod import M\n\n"
            "class Child(Base, M):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        ),
    ]
    declarations, result = _extract(files)
    go = _decl(declarations, "go", SymbolKind.METHOD)

    assert _calls_from(result, go) == []
    unresolved = _observations(
        result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED
    )
    assert len(unresolved) == 1
    assert unresolved[0].reason == "incomplete_hierarchy"
    inherit_states = {
        o.target_expression: o.resolution
        for o in _observations(result, EdgeKind.INHERITS)
    }
    assert inherit_states["Base"] == RelationshipResolution.RESOLVED
    assert inherit_states["M"] == RelationshipResolution.AMBIGUOUS


def test_ambiguous_base_several_levels_up_is_incomplete() -> None:
    files = [
        _sf("pkg/base.py", "class Base:\n    def run(self):\n        return 1\n"),
        _sf("pkg/amb.py", "class M:\n    pass\n"),
        _sf("pkg/amb/__init__.py", "class M:\n    pass\n"),
        _sf(
            "pkg/models.py",
            "from pkg.base import Base\n"
            "from pkg.amb import M\n\n"
            "class B(Base, M):\n"
            "    pass\n\n"
            "class C(B):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        ),
    ]
    declarations, result = _extract(files)
    go = _decl(declarations, "go", SymbolKind.METHOD)

    assert _calls_from(result, go) == []
    unresolved = _observations(
        result, EdgeKind.CALLS, RelationshipResolution.UNRESOLVED
    )
    assert len(unresolved) == 1
    assert unresolved[0].reason == "incomplete_hierarchy"


def test_ambiguous_inheritance_candidates_are_distinct_declarations() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class Base:\n"
            "    pass\n\n"
            "class Base:\n"
            "    pass\n\n"
            "class Child(Base):\n"
            "    pass\n",
        )
    ])
    bases = [
        d for d in declarations if d.kind == SymbolKind.CLASS and d.name == "Base"
    ]
    assert len(bases) == 2

    assert _inherits_edges(result) == []
    ambiguous = _observations(
        result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS
    )
    assert len(ambiguous) == 1
    candidate_ids = ambiguous[0].candidate_ids
    assert len(candidate_ids) == 2
    assert len(set(candidate_ids)) == 2
    assert set(candidate_ids) == {_symbol_id(d) for d in bases}


def test_three_class_inheritance_cycle_terminates_and_resolves_method() -> None:
    declarations, result = _extract([
        _sf(
            "pkg/models.py",
            "class A(B):\n"
            "    def go(self):\n"
            "        return self.run()\n\n"
            "class B(C):\n"
            "    pass\n\n"
            "class C(A):\n"
            "    def run(self):\n"
            "        return 1\n",
        )
    ])
    go = _decl(declarations, "go", SymbolKind.METHOD)
    run = _decl(declarations, "run", SymbolKind.METHOD)

    assert [e.target_id for e in _calls_from(result, go)] == [_symbol_id(run)]


def test_from_import_module_binding_base_resolves() -> None:
    files = [
        _sf("pkg/__init__.py", ""),
        _sf("pkg/mod.py", "class Base:\n    def run(self):\n        return 1\n"),
        _sf(
            "pkg/child.py",
            "from pkg import mod\n\n"
            "class Child(mod.Base):\n"
            "    def go(self):\n"
            "        return self.run()\n",
        ),
    ]
    declarations, result = _extract(files)
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    base = _decl(declarations, "Base", SymbolKind.CLASS, path="pkg/mod.py")

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(base))
    ]


def test_plain_dotted_import_base_resolves() -> None:
    declarations, result = _extract([
        _sf("package/__init__.py", ""),
        _sf("package/models.py", "class Base:\n    pass\n"),
        _sf(
            "app.py",
            "import package.models\n\n"
            "class Child(package.models.Base):\n"
            "    pass\n",
        ),
    ])
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    base = _decl(declarations, "Base", SymbolKind.CLASS, path="package/models.py")

    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(base))
    ]


def test_two_module_aliases_with_same_name_leave_dotted_base_unresolved() -> None:
    declarations, result = _extract([
        _sf("pkg/a.py", "class Base:\n    pass\n"),
        _sf("pkg/b.py", "class Base:\n    pass\n"),
        _sf(
            "pkg/child.py",
            "import pkg.a as m\n"
            "import pkg.b as m\n\n"
            "class Child(m.Base):\n"
            "    pass\n",
        ),
    ])

    assert _inherits_edges(result) == []
    unresolved = _observations(
        result, EdgeKind.INHERITS, RelationshipResolution.UNRESOLVED
    )
    assert len(unresolved) == 1
    assert unresolved[0].reason == "conflicting_binding"
    assert unresolved[0].candidate_ids == []


def test_imported_symbol_and_submodule_with_same_name_are_ambiguous() -> None:
    declarations, result = _extract([
        _sf("pkg/__init__.py", ""),
        _sf(
            "pkg/models/__init__.py",
            "class Outer:\n    class Base:\n        pass\n",
        ),
        _sf("pkg/models/Outer.py", "class Base:\n    pass\n"),
        _sf(
            "pkg/models/child.py",
            "from pkg.models import Outer\n\n"
            "class Child(Outer.Base):\n"
            "    pass\n",
        ),
    ])
    nested_base = next(
        d
        for d in declarations
        if d.kind == SymbolKind.CLASS
        and d.name == "Base"
        and d.relative_path == "pkg/models/__init__.py"
    )
    module_base = _decl(
        declarations, "Base", SymbolKind.CLASS, path="pkg/models/Outer.py"
    )

    assert _inherits_edges(result) == []
    ambiguous = _observations(
        result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS
    )
    assert len(ambiguous) == 1
    assert ambiguous[0].reason == "conflicting_binding"
    assert set(ambiguous[0].candidate_ids) == {
        _symbol_id(nested_base),
        _symbol_id(module_base),
    }


def test_module_alias_attribute_chain_resolves_when_submodule_has_no_class() -> None:
    declarations, result = _extract([
        _sf("pkg/__init__.py", ""),
        _sf(
            "pkg/models/__init__.py",
            "class Outer:\n    class Base:\n        pass\n",
        ),
        _sf("pkg/models/Outer.py", "X = 1\n"),
        _sf(
            "pkg/models/child.py",
            "import pkg.models as models\n\n"
            "class Child(models.Outer.Base):\n"
            "    pass\n",
        ),
    ])
    nested_base = next(
        d
        for d in declarations
        if d.kind == SymbolKind.CLASS
        and d.name == "Base"
        and d.relative_path == "pkg/models/__init__.py"
    )

    ambiguous = _observations(
        result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS
    )
    assert ambiguous == []
    child = _decl(declarations, "Child", SymbolKind.CLASS)
    assert [(e.source_id, e.target_id) for e in _inherits_edges(result)] == [
        (_symbol_id(child), _symbol_id(nested_base))
    ]


def test_module_alias_attribute_and_submodule_chain_are_ambiguous() -> None:
    declarations, result = _extract([
        _sf("pkg/__init__.py", ""),
        _sf(
            "pkg/models/__init__.py",
            "class Outer:\n    class Base:\n        pass\n",
        ),
        _sf("pkg/models/Outer.py", "class Base:\n    pass\n"),
        _sf(
            "pkg/models/child.py",
            "import pkg.models as models\n\n"
            "class Child(models.Outer.Base):\n"
            "    pass\n",
        ),
    ])
    nested_base = next(
        d
        for d in declarations
        if d.kind == SymbolKind.CLASS
        and d.name == "Base"
        and d.relative_path == "pkg/models/__init__.py"
    )
    module_base = _decl(
        declarations, "Base", SymbolKind.CLASS, path="pkg/models/Outer.py"
    )

    assert _inherits_edges(result) == []
    ambiguous = _observations(
        result, EdgeKind.INHERITS, RelationshipResolution.AMBIGUOUS
    )
    assert len(ambiguous) == 1
    assert ambiguous[0].reason == "conflicting_binding"
    assert set(ambiguous[0].candidate_ids) == {
        _symbol_id(nested_base),
        _symbol_id(module_base),
    }

