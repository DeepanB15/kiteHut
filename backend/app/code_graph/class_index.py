"""Class index and conservative inheritance resolution for the Code Graph.

The index is built once per relationship-extraction run from the parsed ASTs
owned by :class:`~app.code_graph.parsing.ParsingOwner`.  It records, for every
class declaration:

- its symbol declaration, relative path and qualified name,
- its base-class expressions (with source spans),
- its direct methods and their decorators (``classmethod`` / ``staticmethod``).

Base expressions are resolved to internal class declarations using the
existing import-binding context and module index.  Resolution follows the
relationship certainty model: a base resolves only when exactly one internal
class target is proven; otherwise it is ``ambiguous`` (at least two real
candidate class IDs), ``external`` (builtin or outside the indexed repository)
or ``unresolved`` with a documented reason.  No target ID is ever invented.

Inherited method lookup is deliberately conservative.  It does not implement
C3 MRO or runtime type inference.  A direct method on the class takes
precedence; otherwise resolved bases are searched breadth-first with a cycle
guard.  Multiple distinct candidate methods stay ambiguous.  An incomplete
hierarchy (unresolved/ambiguous/external base anywhere in the searched chain)
never yields a confident resolution when the candidate comes from a base.
"""

from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from app.code_graph.models import (
    RelationshipResolution,
    SymbolDeclaration,
    SymbolKind,
    validate_source_span,
)

_BUILTIN_TYPES = frozenset(
    name for name in dir(builtins) if isinstance(getattr(builtins, name), type)
)


# ---------------------------------------------------------------------------
# Data records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BaseReference:
    """One base-class expression written in a class definition."""

    expression: str
    kind: str  # "name" | "attribute" | "unsupported"
    root: Optional[str]
    attributes: Tuple[str, ...]
    start_line: int
    end_line: int
    start_column: int
    end_column: int


@dataclass
class ClassRecord:
    """Indexed view of one class declaration."""

    decl: SymbolDeclaration
    relative_path: str
    qualified_name: str
    bases: List[BaseReference] = field(default_factory=list)
    methods: Dict[str, List[SymbolDeclaration]] = field(default_factory=dict)
    decorators: Dict[int, frozenset] = field(default_factory=dict)

    @property
    def decl_id(self) -> int:
        return id(self.decl)


@dataclass(frozen=True)
class BaseResolution:
    """Certainty-aware outcome for one base expression."""

    base: BaseReference
    resolution: RelationshipResolution
    target: Optional[SymbolDeclaration] = None
    candidates: Tuple[SymbolDeclaration, ...] = ()
    reason: Optional[str] = None
    detail: str = ""
    method: str = "inheritance"


@dataclass(frozen=True)
class MethodLookup:
    """Result of a conservative method lookup through a class hierarchy."""

    candidates: Tuple[SymbolDeclaration, ...] = ()
    complete: bool = True
    detail: str = ""
    direct: bool = False


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------


def _byte_offset_to_char_column(raw_offset: int, line_text: str) -> int:
    if raw_offset <= 0:
        return 1
    encoded = line_text.encode("utf-8")
    if raw_offset > len(encoded):
        raw_offset = len(encoded)
    return len(encoded[:raw_offset].decode("utf-8", errors="replace")) + 1


def _node_span(
    node: ast.AST, lines: Sequence[str], fallback: Tuple[int, int, int, int]
) -> Tuple[int, int, int, int]:
    start_line = getattr(node, "lineno", None)
    end_line = getattr(node, "end_lineno", None)
    raw_start = getattr(node, "col_offset", None)
    raw_end = getattr(node, "end_col_offset", None)
    if (
        start_line is None
        or end_line is None
        or raw_start is None
        or raw_end is None
        or start_line < 1
        or end_line < 1
        or start_line > len(lines)
        or end_line > len(lines)
    ):
        return fallback
    start_column = _byte_offset_to_char_column(raw_start, lines[start_line - 1])
    end_column = _byte_offset_to_char_column(raw_end, lines[end_line - 1])
    try:
        validate_source_span(
            start_line,
            end_line,
            start_column,
            end_column,
            require_columns=True,
            required=True,
        )
    except ValueError:
        return fallback
    return start_line, end_line, start_column, end_column


def _dotted_parts(node: ast.AST) -> Optional[Tuple[str, ...]]:
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        prefix = _dotted_parts(node.value)
        if prefix is None:
            return None
        return prefix + (node.attr,)
    return None


def _base_reference(
    node: ast.AST,
    lines: Sequence[str],
    fallback: Tuple[int, int, int, int],
) -> BaseReference:
    parts = _dotted_parts(node)
    try:
        expression = ast.unparse(node)
    except Exception:
        expression = ".".join(parts) if parts else "<base>"
    span = _node_span(node, lines, fallback)
    if parts is None:
        kind = "unsupported"
        root = None
        attributes: Tuple[str, ...] = ()
    elif len(parts) == 1:
        kind = "name"
        root = parts[0]
        attributes = ()
    else:
        kind = "attribute"
        root = parts[0]
        attributes = tuple(parts[1:])
    return BaseReference(
        expression=expression,
        kind=kind,
        root=root,
        attributes=attributes,
        start_line=span[0],
        end_line=span[1],
        start_column=span[2],
        end_column=span[3],
    )


def _decorator_names(node: ast.AST) -> frozenset:
    names: Set[str] = set()
    for decorator in getattr(node, "decorator_list", []) or []:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, ast.Attribute):
            names.add(target.attr)
            dotted = _dotted_parts(target)
            if dotted:
                names.add(".".join(dotted))
    return frozenset(names)


def _definition_start_line(node: ast.AST) -> int:
    decorators = getattr(node, "decorator_list", None)
    if decorators:
        return decorators[0].lineno
    return getattr(node, "lineno", 1)


def _module_qualified_name(relative_path: str) -> str:
    stem = relative_path[:-3] if relative_path.endswith(".py") else relative_path
    if stem.lower().endswith("__init__"):
        stem = stem[: -len("__init__")]
    stem = stem.strip("/")
    return stem or "."


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------


class ClassIndex:
    """Index of class declarations and their resolved base relationships."""

    def __init__(self) -> None:
        self.records: List[ClassRecord] = []
        self._by_decl_id: Dict[int, ClassRecord] = {}
        self._by_path_qn: Dict[Tuple[str, str], List[ClassRecord]] = {}
        self._records_by_path: Dict[str, List[ClassRecord]] = {}
        self._decorators_by_decl_id: Dict[int, frozenset] = {}
        self._module_level_by_path: Dict[str, Dict[str, List[ClassRecord]]] = {}
        self._resolved_bases: Dict[int, List[ClassRecord]] = {}
        self._uncertain_bases: Dict[int, List[BaseResolution]] = {}
        self._resolutions: Dict[int, List[BaseResolution]] = {}

    # -- construction ----------------------------------------------------

    @classmethod
    def build(
        cls,
        source_files: Sequence[Any],
        declarations: Sequence[SymbolDeclaration],
        owner: Any,
        bindings_by_file: Dict[str, Any],
        module_index: Any,
    ) -> "ClassIndex":
        index = cls()
        decls_by_file: Dict[str, List[SymbolDeclaration]] = {}
        for decl in declarations:
            decls_by_file.setdefault(decl.relative_path, []).append(decl)
        source_by_path = {sf.relative_path: sf for sf in source_files}

        for path in sorted(decls_by_file):
            file_decls = decls_by_file[path]
            if not any(d.kind == SymbolKind.CLASS for d in file_decls):
                continue
            source_file = source_by_path.get(path)
            if source_file is None:
                continue
            parsed = owner.parse(source_file)
            if parsed.has_syntax_error or parsed.tree is None:
                continue
            index._populate_file(
                path, parsed.tree, parsed.source.splitlines(), file_decls
            )

        for record in sorted(
            index.records,
            key=lambda item: (
                item.relative_path,
                item.decl.start_line,
                item.decl.start_column or 0,
                item.qualified_name,
                item.decl.occurrence_ordinal,
            ),
        ):
            bindings = bindings_by_file.get(record.relative_path)
            resolutions = [
                index._resolve_base(
                    base,
                    record,
                    bindings,
                    module_index,
                    decls_by_file,
                )
                for base in record.bases
            ]
            index._resolutions[record.decl_id] = resolutions
            resolved: List[ClassRecord] = []
            uncertain: List[BaseResolution] = []
            for resolution in resolutions:
                if (
                    resolution.resolution == RelationshipResolution.RESOLVED
                    and resolution.target is not None
                ):
                    target_record = index._by_decl_id.get(id(resolution.target))
                    if target_record is not None:
                        if target_record not in resolved:
                            resolved.append(target_record)
                        continue
                    # Target declared but not indexed as a class record: treat
                    # the hierarchy as incomplete instead of trusting it.
                    uncertain.append(resolution)
                    continue
                uncertain.append(resolution)
            index._resolved_bases[record.decl_id] = resolved
            index._uncertain_bases[record.decl_id] = uncertain
        return index

    def _populate_file(
        self,
        path: str,
        tree: ast.AST,
        lines: Sequence[str],
        file_decls: Sequence[SymbolDeclaration],
    ) -> None:
        class_decls: Dict[Tuple[str, str], List[SymbolDeclaration]] = {}
        method_decls: Dict[Tuple[str, str], List[SymbolDeclaration]] = {}
        for decl in file_decls:
            if decl.kind == SymbolKind.CLASS:
                class_decls.setdefault(
                    (decl.qualified_name, decl.name), []
                ).append(decl)
            elif decl.kind in (SymbolKind.METHOD, SymbolKind.ASYNC_METHOD):
                method_decls.setdefault(
                    (decl.qualified_name, decl.name), []
                ).append(decl)
        for values in class_decls.values():
            values.sort(key=lambda d: (d.start_line, d.occurrence_ordinal))
        for values in method_decls.values():
            values.sort(key=lambda d: (d.start_line, d.occurrence_ordinal))

        def _take(
            table: Dict[Tuple[str, str], List[SymbolDeclaration]],
            qn: str,
            name: str,
            start_line: int,
        ) -> Optional[SymbolDeclaration]:
            bucket = table.get((qn, name))
            if not bucket:
                return None
            for position, decl in enumerate(bucket):
                if decl.start_line == start_line:
                    return bucket.pop(position)
            return bucket.pop(0)

        module_name = _module_qualified_name(path)

        def visit(node: ast.AST, scope: List[str]) -> None:
            if isinstance(node, ast.ClassDef):
                qn = ".".join([*scope, node.name])
                decl = _take(
                    class_decls, qn, node.name, _definition_start_line(node)
                )
                if decl is not None:
                    fallback = (
                        decl.start_line,
                        decl.end_line,
                        decl.start_column or 1,
                        decl.end_column or 1,
                    )
                    bases = [
                        _base_reference(base, lines, fallback)
                        for base in node.bases
                    ]
                    record = ClassRecord(
                        decl=decl,
                        relative_path=path,
                        qualified_name=qn,
                        bases=bases,
                    )
                    for child in node.body:
                        if isinstance(
                            child, (ast.FunctionDef, ast.AsyncFunctionDef)
                        ):
                            method_qn = f"{qn}.{child.name}"
                            method_decl = _take(
                                method_decls,
                                method_qn,
                                child.name,
                                _definition_start_line(child),
                            )
                            if method_decl is None:
                                continue
                            record.methods.setdefault(
                                child.name, []
                            ).append(method_decl)
                            decorators = _decorator_names(child)
                            record.decorators[id(method_decl)] = decorators
                            self._decorators_by_decl_id[id(method_decl)] = decorators
                    self.records.append(record)
                    self._by_decl_id[id(decl)] = record
                    self._by_path_qn.setdefault((path, qn), []).append(record)
                    self._records_by_path.setdefault(path, []).append(record)
                    if (
                        decl.parent_qualified_name is None
                        or decl.parent_qualified_name == module_name
                    ):
                        self._module_level_by_path.setdefault(path, {}).setdefault(
                            node.name, []
                        ).append(record)
                for child in node.body:
                    visit(child, [*scope, node.name])
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in node.body:
                    visit(child, [*scope, node.name])
                return
            for child in ast.iter_child_nodes(node):
                visit(child, scope)

        # The extractor qualifies declarations under the module name, so the
        # class index uses the same scope shape (e.g. ``pkg/mod.Class``).
        visit(tree, [module_name])

    # -- lookups ---------------------------------------------------------

    def record_for_decl(
        self, decl: Optional[SymbolDeclaration]
    ) -> Optional[ClassRecord]:
        if decl is None:
            return None
        return self._by_decl_id.get(id(decl))

    def record_for(self, path: str, qualified_name: str) -> Optional[ClassRecord]:
        matches = self._by_path_qn.get((path, qualified_name), [])
        return matches[0] if len(matches) == 1 else None

    def module_level_classes(self, path: str, name: str) -> List[ClassRecord]:
        return list(self._module_level_by_path.get(path, {}).get(name, []))

    def enclosing_class(self, caller: SymbolDeclaration) -> Optional[ClassRecord]:
        """The longest class record lexically enclosing ``caller``."""
        best: Optional[ClassRecord] = None
        for record in self._records_by_path.get(caller.relative_path, []):
            if record.decl is caller:
                continue
            if caller.qualified_name.startswith(record.qualified_name + "."):
                if best is None or len(record.qualified_name) > len(
                    best.qualified_name
                ):
                    best = record
        return best

    def is_direct_method(
        self, caller: SymbolDeclaration, record: ClassRecord
    ) -> bool:
        return caller.qualified_name == f"{record.qualified_name}.{caller.name}"

    def method_decorators(self, decl: SymbolDeclaration) -> frozenset:
        return self._decorators_by_decl_id.get(id(decl), frozenset())

    def base_resolutions(self, record: ClassRecord) -> List[BaseResolution]:
        return list(self._resolutions.get(record.decl_id, []))

    # -- method lookup ---------------------------------------------------

    def _collect_methods(
        self,
        record: ClassRecord,
        method_name: str,
        visited: Set[int],
    ) -> MethodLookup:
        if record.decl_id in visited:
            return MethodLookup(candidates=(), complete=True, detail="")
        visited.add(record.decl_id)

        direct = list(record.methods.get(method_name, []))
        if direct:
            return MethodLookup(
                candidates=tuple(direct), complete=True, direct=True
            )

        candidates: List[SymbolDeclaration] = []
        seen: Set[int] = set()
        complete = True
        details: List[str] = []
        for base in self._uncertain_bases.get(record.decl_id, []):
            complete = False
            details.append(
                f"base '{base.base.expression}' is {base.resolution.value}"
                + (f" ({base.reason})" if base.reason else "")
            )
        for base_record in self._resolved_bases.get(record.decl_id, []):
            sub = self._collect_methods(base_record, method_name, visited)
            if not sub.complete:
                complete = False
                if sub.detail:
                    details.append(sub.detail)
            for candidate in sub.candidates:
                if id(candidate) not in seen:
                    seen.add(id(candidate))
                    candidates.append(candidate)
        return MethodLookup(
            candidates=tuple(candidates),
            complete=complete,
            detail="; ".join(details),
        )

    def resolve_method(
        self, record: ClassRecord, method_name: str
    ) -> MethodLookup:
        """Look up ``method_name`` on ``record`` and its resolved bases."""
        return self._collect_methods(record, method_name, set())

    def resolve_super_method(
        self, record: ClassRecord, method_name: str
    ) -> MethodLookup:
        """Look up ``method_name`` in ``record``'s parents (excluding itself)."""
        candidates: List[SymbolDeclaration] = []
        seen: Set[int] = set()
        complete = True
        details: List[str] = []
        for base in self._uncertain_bases.get(record.decl_id, []):
            complete = False
            details.append(
                f"base '{base.base.expression}' is {base.resolution.value}"
                + (f" ({base.reason})" if base.reason else "")
            )
        # The enclosing class is pre-marked visited so a cycle back to it never
        # picks up its own method as a "super" candidate.
        visited: Set[int] = {record.decl_id}
        for base_record in self._resolved_bases.get(record.decl_id, []):
            sub = self._collect_methods(base_record, method_name, visited)
            if not sub.complete:
                complete = False
                if sub.detail:
                    details.append(sub.detail)
            for candidate in sub.candidates:
                if id(candidate) not in seen:
                    seen.add(id(candidate))
                    candidates.append(candidate)
        return MethodLookup(
            candidates=tuple(candidates),
            complete=complete,
            detail="; ".join(details),
        )

    # -- base resolution -------------------------------------------------

    def _module_class_candidates(
        self, path: str, name: str, decls_by_file: Dict[str, List[SymbolDeclaration]]
    ) -> List[SymbolDeclaration]:
        """Class declarations named ``name`` at module level of ``path``."""
        records = self.module_level_classes(path, name)
        if records:
            return [record.decl for record in records]
        # A class declaration may exist without an AST-indexed record only if
        # parsing lost position information; fall back to declarations so
        # ambiguity is still reported with real IDs.
        module_name = _module_qualified_name(path)
        found: List[SymbolDeclaration] = []
        for decl in decls_by_file.get(path, []):
            if decl.kind != SymbolKind.CLASS or decl.name != name:
                continue
            if (
                decl.parent_qualified_name is None
                or decl.parent_qualified_name == module_name
            ):
                found.append(decl)
        return found

    def _class_candidates_at_qn(
        self,
        path: str,
        qualified_name: str,
        decls_by_file: Dict[str, List[SymbolDeclaration]],
    ) -> List[SymbolDeclaration]:
        """Class declarations at one fully qualified class path."""
        records = self._by_path_qn.get((path, qualified_name), [])
        if records:
            return [record.decl for record in records]
        return [
            decl
            for decl in decls_by_file.get(path, [])
            if decl.kind == SymbolKind.CLASS
            and decl.qualified_name == qualified_name
        ]

    def _local_class_candidates(
        self,
        record: ClassRecord,
        name: str,
        decls_by_file: Dict[str, List[SymbolDeclaration]],
    ) -> List[SymbolDeclaration]:
        """Class declarations named ``name`` in the class's nearest scope.

        A nested class first sees classes declared in the same enclosing class
        body (``Outer.Base`` for ``Outer.Child(Base)``), then falls back to
        module-level classes.
        """
        module_name = _module_qualified_name(record.relative_path)
        scope_qn = record.qualified_name.rpartition(".")[0]
        if scope_qn and scope_qn != module_name:
            nested = self._class_candidates_at_qn(
                record.relative_path,
                f"{scope_qn}.{name}",
                decls_by_file,
            )
            if nested:
                return nested
        return self._module_class_candidates(record.relative_path, name, decls_by_file)

    def _class_chain_candidates(
        self,
        path: str,
        parts: Sequence[str],
        decls_by_file: Dict[str, List[SymbolDeclaration]],
    ) -> List[SymbolDeclaration]:
        """Resolve a dotted class chain (``Outer.Inner``) inside ``path``."""
        if not parts:
            return []
        module_name = _module_qualified_name(path)
        qualified_name = ".".join([module_name, *parts])
        return self._class_candidates_at_qn(path, qualified_name, decls_by_file)

    def _nested_class_candidates(
        self,
        path: str,
        root_decls: Sequence[SymbolDeclaration],
        attributes: Sequence[str],
        decls_by_file: Dict[str, List[SymbolDeclaration]],
    ) -> List[SymbolDeclaration]:
        """Nested classes reached by ``attributes`` from each root class."""
        found: List[SymbolDeclaration] = []
        seen: Set[int] = set()
        for root_decl in root_decls:
            root_record = self.record_for_decl(root_decl)
            if root_record is not None:
                base_qn = root_record.qualified_name
            else:
                base_qn = root_decl.qualified_name
            qualified_name = base_qn + "." + ".".join(attributes)
            for item in self._class_candidates_at_qn(
                path, qualified_name, decls_by_file
            ):
                if id(item) not in seen:
                    seen.add(id(item))
                    found.append(item)
        return found

    def _resolve_base(
        self,
        base: BaseReference,
        record: ClassRecord,
        bindings: Any,
        module_index: Any,
        decls_by_file: Dict[str, List[SymbolDeclaration]],
    ) -> BaseResolution:
        def _unresolved(reason: str, detail: str, method: str = "inheritance"):
            return BaseResolution(
                base=base,
                resolution=RelationshipResolution.UNRESOLVED,
                reason=reason,
                detail=detail,
                method=method,
            )

        def _result_from(
            candidates: List[SymbolDeclaration],
            *,
            method: str,
            unresolved_reason: str,
            unresolved_detail: str,
            ambiguous_reason: str,
            ambiguous_detail: str,
        ) -> BaseResolution:
            unique: List[SymbolDeclaration] = []
            seen_ids: Set[int] = set()
            for candidate in candidates:
                if id(candidate) not in seen_ids:
                    seen_ids.add(id(candidate))
                    unique.append(candidate)
            if len(unique) == 1:
                target = unique[0]
                if target is record.decl or (
                    target.relative_path == record.relative_path
                    and target.qualified_name == record.qualified_name
                    and target.start_line == record.decl.start_line
                ):
                    return _unresolved(
                        "self_inheritance",
                        f"class '{record.qualified_name}' lists itself as a base",
                        method,
                    )
                return BaseResolution(
                    base=base,
                    resolution=RelationshipResolution.RESOLVED,
                    target=target,
                    method=method,
                )
            if len(unique) >= 2:
                return BaseResolution(
                    base=base,
                    resolution=RelationshipResolution.AMBIGUOUS,
                    candidates=tuple(unique),
                    reason=ambiguous_reason,
                    detail=ambiguous_detail,
                    method=method,
                )
            return _unresolved(unresolved_reason, unresolved_detail, method)

        def _unique_candidates(
            candidates: Sequence[SymbolDeclaration],
        ) -> List[SymbolDeclaration]:
            unique: List[SymbolDeclaration] = []
            seen: Set[int] = set()
            for candidate in candidates:
                if id(candidate) not in seen:
                    seen.add(id(candidate))
                    unique.append(candidate)
            return unique

        def _symbol_binding_outcome(
            base_module: Optional[str],
            original: str,
            method: str,
        ) -> Tuple[BaseResolution, List[SymbolDeclaration]]:
            paths = (
                module_index.candidates(base_module)
                if module_index is not None and base_module
                else []
            )
            if len(paths) == 1:
                found = self._module_class_candidates(
                    paths[0], original, decls_by_file
                )
                resolution = _result_from(
                    found,
                    method=method,
                    unresolved_reason="imported_symbol_not_found",
                    unresolved_detail=(
                        f"module '{base_module}' does not declare class "
                        f"'{original}'"
                    ),
                    ambiguous_reason="multiple_declarations",
                    ambiguous_detail=(
                        f"module '{base_module}' declares {len(found)} "
                        f"classes named '{original}'"
                    ),
                )
                return resolution, found
            if len(paths) > 1:
                found = []
                for path in paths:
                    found.extend(
                        self._module_class_candidates(
                            path, original, decls_by_file
                        )
                    )
                if len(_unique_candidates(found)) >= 2:
                    resolution = _result_from(
                        found,
                        method=method,
                        unresolved_reason="ambiguous_module",
                        unresolved_detail=(
                            f"imported module '{base_module}' matches "
                            f"{len(paths)} repository files"
                        ),
                        ambiguous_reason="multiple_modules",
                        ambiguous_detail=(
                            f"imported module '{base_module}' matches "
                            f"{len(paths)} repository files"
                        ),
                    )
                else:
                    resolution = _unresolved(
                        "ambiguous_module",
                        f"imported module '{base_module}' matches "
                        f"{len(paths)} repository files",
                        method,
                    )
                return resolution, found
            return (
                BaseResolution(
                    base=base,
                    resolution=RelationshipResolution.EXTERNAL,
                    reason="external_dependency",
                    detail=f"'{base_module}' is outside the indexed repository",
                    method=method,
                ),
                [],
            )

        def _module_alias_dotted_outcome(
            alias: str,
            parts: Sequence[str],
            method: str,
        ) -> Tuple[BaseResolution, List[SymbolDeclaration]]:
            if module_index is None:
                return (
                    _unresolved(
                        "base_unresolved",
                        f"module '{alias}' cannot be resolved without a module index",
                        method,
                    ),
                    [],
                )
            for split in range(len(parts) - 1, -1, -1):
                module_dotted = alias + (
                    "." + ".".join(parts[:split]) if split else ""
                )
                class_parts = parts[split:]
                paths = module_index.candidates(module_dotted)
                if not paths:
                    continue
                found = []
                for path in paths:
                    found.extend(
                        self._class_chain_candidates(
                            path, class_parts, decls_by_file
                        )
                    )
                # The same chain can also be read as an attribute path of a
                # shorter module prefix (``models.Outer.Base`` where
                # ``models.Outer`` is both a submodule and a class attribute).
                # Collect both readings so no single target is picked.
                attribute_found: List[SymbolDeclaration] = []
                for shorter in range(split):
                    shorter_module = alias + (
                        "." + ".".join(parts[:shorter]) if shorter else ""
                    )
                    for path in module_index.candidates(shorter_module):
                        attribute_found.extend(
                            self._class_chain_candidates(
                                path, parts[shorter:], decls_by_file
                            )
                        )
                conflict_detail = (
                    f"'{'.'.join(parts)}' is both a nested module path and "
                    f"an attribute chain of module '{alias}'"
                )
                combined = _unique_candidates([*found, *attribute_found])
                if found and attribute_found and len(combined) >= 2:
                    return (
                        _result_from(
                            combined,
                            method=method,
                            unresolved_reason="conflicting_binding",
                            unresolved_detail=conflict_detail,
                            ambiguous_reason="conflicting_binding",
                            ambiguous_detail=conflict_detail,
                        ),
                        combined,
                    )
                if not found and attribute_found:
                    found = attribute_found
                if len(paths) == 1:
                    resolution = _result_from(
                        found,
                        method=method,
                        unresolved_reason="imported_symbol_not_found",
                        unresolved_detail=(
                            f"module '{module_dotted}' does not declare class "
                            f"'{'.'.join(class_parts)}'"
                        ),
                        ambiguous_reason="multiple_declarations",
                        ambiguous_detail=(
                            f"module '{module_dotted}' declares "
                            f"{len(found)} classes named '{class_parts[-1]}'"
                        ),
                    )
                    return resolution, found
                if len(_unique_candidates(found)) >= 2:
                    resolution = _result_from(
                        found,
                        method=method,
                        unresolved_reason="ambiguous_module",
                        unresolved_detail=(
                            f"module '{module_dotted}' matches {len(paths)} "
                            "repository files"
                        ),
                        ambiguous_reason="multiple_modules",
                        ambiguous_detail=(
                            f"module '{module_dotted}' matches {len(paths)} "
                            "repository files"
                        ),
                    )
                else:
                    resolution = _unresolved(
                        "ambiguous_module",
                        f"module '{module_dotted}' matches {len(paths)} "
                        "repository files",
                        method,
                    )
                return resolution, found
            return (
                BaseResolution(
                    base=base,
                    resolution=RelationshipResolution.EXTERNAL,
                    reason="external_dependency",
                    detail=f"module '{alias}' is outside the indexed repository",
                    method=method,
                ),
                [],
            )

        def _symbol_alias_dotted_outcome(
            binding: Tuple[str, str],
            parts: Sequence[str],
            method: str,
        ) -> Tuple[BaseResolution, List[SymbolDeclaration]]:
            base_module, original = binding
            if module_index is None:
                return (
                    _unresolved(
                        "base_unresolved",
                        f"module '{base_module}' cannot be resolved without a "
                        "module index",
                        method,
                    ),
                    [],
                )
            submodule = f"{base_module}.{original}" if base_module else original
            paths = module_index.candidates(submodule) if submodule else []
            if paths:
                found = []
                for path in paths:
                    found.extend(
                        self._class_chain_candidates(path, parts, decls_by_file)
                    )
                # ``from pkg.mod import Outer`` can bind a class attribute or
                # the submodule ``pkg.mod.Outer``.  When both readings declare
                # a class, no single target is proven.
                attribute_found: List[SymbolDeclaration] = []
                if base_module:
                    for base_path in module_index.candidates(base_module):
                        attribute_found.extend(
                            self._class_chain_candidates(
                                base_path, [original, *parts], decls_by_file
                            )
                        )
                conflict_detail = (
                    f"'{original}' is both an attribute of module "
                    f"'{base_module}' and a submodule of it"
                )
                combined = _unique_candidates([*found, *attribute_found])
                if found and attribute_found and len(combined) >= 2:
                    return (
                        _result_from(
                            combined,
                            method=method,
                            unresolved_reason="conflicting_binding",
                            unresolved_detail=conflict_detail,
                            ambiguous_reason="conflicting_binding",
                            ambiguous_detail=conflict_detail,
                        ),
                        combined,
                    )
                if not found and attribute_found:
                    found = attribute_found
                if len(paths) == 1:
                    resolution = _result_from(
                        found,
                        method=method,
                        unresolved_reason="imported_symbol_not_found",
                        unresolved_detail=(
                            f"module '{submodule}' does not declare class "
                            f"'{'.'.join(parts)}'"
                        ),
                        ambiguous_reason="multiple_declarations",
                        ambiguous_detail=(
                            f"module '{submodule}' declares {len(found)} "
                            f"classes named '{parts[-1]}'"
                        ),
                    )
                    return resolution, found
                if len(_unique_candidates(found)) >= 2:
                    resolution = _result_from(
                        found,
                        method=method,
                        unresolved_reason="ambiguous_module",
                        unresolved_detail=(
                            f"module '{submodule}' matches {len(paths)} "
                            "repository files"
                        ),
                        ambiguous_reason="multiple_modules",
                        ambiguous_detail=(
                            f"module '{submodule}' matches {len(paths)} "
                            "repository files"
                        ),
                    )
                else:
                    resolution = _unresolved(
                        "ambiguous_module",
                        f"module '{submodule}' matches {len(paths)} "
                        "repository files",
                        method,
                    )
                return resolution, found
            if base_module:
                base_paths = module_index.candidates(base_module)
                if len(base_paths) == 1:
                    chain = [original, *parts]
                    found = self._class_chain_candidates(
                        base_paths[0], chain, decls_by_file
                    )
                    resolution = _result_from(
                        found,
                        method=method,
                        unresolved_reason="imported_symbol_not_found",
                        unresolved_detail=(
                            f"module '{base_module}' does not declare class "
                            f"'{'.'.join(chain)}'"
                        ),
                        ambiguous_reason="multiple_declarations",
                        ambiguous_detail=(
                            f"module '{base_module}' declares {len(found)} "
                            f"classes named '{chain[-1]}'"
                        ),
                    )
                    return resolution, found
                if len(base_paths) > 1:
                    chain = [original, *parts]
                    found = []
                    for path in base_paths:
                        found.extend(
                            self._class_chain_candidates(
                                path, chain, decls_by_file
                            )
                        )
                    if len(_unique_candidates(found)) >= 2:
                        resolution = _result_from(
                            found,
                            method=method,
                            unresolved_reason="ambiguous_module",
                            unresolved_detail=(
                                f"module '{base_module}' matches "
                                f"{len(base_paths)} repository files"
                            ),
                            ambiguous_reason="multiple_modules",
                            ambiguous_detail=(
                                f"module '{base_module}' matches "
                                f"{len(base_paths)} repository files"
                            ),
                        )
                    else:
                        resolution = _unresolved(
                            "ambiguous_module",
                            f"module '{base_module}' matches "
                            f"{len(base_paths)} repository files",
                            method,
                        )
                    return resolution, found
                return (
                    BaseResolution(
                        base=base,
                        resolution=RelationshipResolution.EXTERNAL,
                        reason="external_dependency",
                        detail=(
                            f"module '{base_module}' is outside the indexed "
                            "repository"
                        ),
                        method=method,
                    ),
                    [],
                )
            return (
                _unresolved(
                    "imported_symbol_not_found",
                    f"no class named '{original}'",
                    method,
                ),
                [],
            )

        if base.kind == "unsupported" or not base.root:
            return _unresolved(
                "unsupported_base_expression",
                f"base expression '{base.expression}' is not a simple name or dotted name",
            )

        if base.kind == "name":
            name = base.root
            local = self._local_class_candidates(record, name, decls_by_file)
            import_candidates: List[SymbolDeclaration] = []
            import_conflict = False
            import_result: Optional[BaseResolution] = None
            symbol_alias = None
            module_alias = None
            conflicting_names = (
                getattr(bindings, "conflicting_names", frozenset())
                if bindings is not None
                else frozenset()
            )
            conflicting_symbols = (
                getattr(bindings, "conflicting_symbols", {})
                if bindings is not None
                else {}
            )
            if bindings is not None:
                symbol_alias = getattr(bindings, "symbol_aliases", {}).get(name)
                module_alias = getattr(bindings, "module_aliases", {}).get(name)
            if name in conflicting_names:
                import_conflict = True
                tuples = list(conflicting_symbols.get(name, ()))
                if not tuples and symbol_alias is not None:
                    tuples = [symbol_alias]
                for base_module, original in tuples:
                    _, found = _symbol_binding_outcome(
                        base_module, original, "imported_base"
                    )
                    import_candidates.extend(found)
                import_candidates = _unique_candidates(import_candidates)
                if len(import_candidates) >= 2:
                    import_result = BaseResolution(
                        base=base,
                        resolution=RelationshipResolution.AMBIGUOUS,
                        candidates=tuple(import_candidates),
                        reason="conflicting_binding",
                        detail=(
                            f"'{name}' is bound by conflicting import statements"
                        ),
                        method="imported_base",
                    )
                else:
                    import_result = _unresolved(
                        "conflicting_binding",
                        f"'{name}' is bound by conflicting import statements",
                        "imported_base",
                    )
            elif symbol_alias is not None:
                base_module, original = symbol_alias
                import_result, import_candidates = _symbol_binding_outcome(
                    base_module, original, "imported_base"
                )
                if import_result.resolution != RelationshipResolution.RESOLVED:
                    import_conflict = True
            if module_alias is not None and name not in conflicting_names:
                import_conflict = True
                if symbol_alias is not None:
                    import_result = _unresolved(
                        "conflicting_binding",
                        f"'{name}' is bound to both a module and an imported "
                        "symbol",
                        "imported_base",
                    )
                else:
                    # The name is bound to a module, not a class: record the
                    # conflict instead of treating the module as a class target.
                    import_result = _unresolved(
                        "base_is_module_binding",
                        f"'{name}' is bound to module '{module_alias}', not a class",
                    )

            if local:
                if import_conflict or import_result is not None:
                    combined = list(local) + list(import_candidates)
                    if len(_unique_candidates(combined)) >= 2:
                        return _result_from(
                            combined,
                            method="conflict",
                            unresolved_reason="conflicting_binding",
                            unresolved_detail=(
                                f"'{name}' is both declared locally and imported"
                            ),
                            ambiguous_reason="conflicting_binding",
                            ambiguous_detail=(
                                f"'{name}' is both declared locally and imported"
                            ),
                        )
                    return _unresolved(
                        "conflicting_binding",
                        f"'{name}' is declared locally and also bound by an import",
                    )
                return _result_from(
                    local,
                    method="same_file",
                    unresolved_reason="base_unresolved",
                    unresolved_detail=f"no class named '{name}'",
                    ambiguous_reason="multiple_declarations",
                    ambiguous_detail=(
                        f"{len(local)} classes named '{name}' in "
                        f"'{record.relative_path}'"
                    ),
                )

            if import_result is not None:
                return import_result
            if name in _BUILTIN_TYPES:
                return BaseResolution(
                    base=base,
                    resolution=RelationshipResolution.EXTERNAL,
                    reason="builtin_base",
                    detail=f"'{name}' is a Python builtin type",
                    method="builtin",
                )
            return _unresolved(
                "base_unresolved",
                f"no class named '{name}' is declared locally, imported, or builtin",
            )

        # Dotted attribute base: module_alias.Class or module.pkg.Class
        root = base.root
        attributes = base.attributes
        method = "attribute_base"
        symbol_alias = None
        module_alias = None
        conflicting_names = (
            getattr(bindings, "conflicting_names", frozenset())
            if bindings is not None
            else frozenset()
        )
        conflicting_symbols = (
            getattr(bindings, "conflicting_symbols", {})
            if bindings is not None
            else {}
        )
        if bindings is not None:
            symbol_alias = getattr(bindings, "symbol_aliases", {}).get(root)
            module_alias = getattr(bindings, "module_aliases", {}).get(root)

        local_roots = self._local_class_candidates(record, root, decls_by_file)
        local_targets = (
            self._nested_class_candidates(
                record.relative_path, local_roots, attributes, decls_by_file
            )
            if local_roots
            else []
        )
        dotted_name = f"{root}.{'.'.join(attributes)}"

        if root in conflicting_names:
            import_candidates: List[SymbolDeclaration] = []
            tuples = list(conflicting_symbols.get(root, ()))
            if not tuples and symbol_alias is not None:
                tuples = [symbol_alias]
            for binding in tuples:
                _, found = _symbol_alias_dotted_outcome(
                    binding, attributes, "imported_module_base"
                )
                import_candidates.extend(found)
            if module_alias is not None:
                _, found = _module_alias_dotted_outcome(
                    module_alias, attributes, "module_alias_base"
                )
                import_candidates.extend(found)
            combined = _unique_candidates(
                [*local_targets, *import_candidates]
            )
            detail = (
                f"'{root}' is bound by conflicting declarations or imports"
            )
            if len(combined) >= 2:
                return BaseResolution(
                    base=base,
                    resolution=RelationshipResolution.AMBIGUOUS,
                    candidates=tuple(combined),
                    reason="conflicting_binding",
                    detail=detail,
                    method="conflict",
                )
            return _unresolved("conflicting_binding", detail)

        if local_roots:
            if symbol_alias is not None or module_alias is not None:
                # Defensive: a local root plus an import binding for the same
                # name is a conflict even if the import table did not flag it.
                import_candidates = []
                if module_alias is not None:
                    _, found = _module_alias_dotted_outcome(
                        module_alias, attributes, "module_alias_base"
                    )
                    import_candidates.extend(found)
                if symbol_alias is not None:
                    _, found = _symbol_alias_dotted_outcome(
                        symbol_alias, attributes, "imported_module_base"
                    )
                    import_candidates.extend(found)
                combined = _unique_candidates(
                    [*local_targets, *import_candidates]
                )
                detail = (
                    f"'{root}' is both declared locally and bound by an import"
                )
                if len(combined) >= 2:
                    return BaseResolution(
                        base=base,
                        resolution=RelationshipResolution.AMBIGUOUS,
                        candidates=tuple(combined),
                        reason="conflicting_binding",
                        detail=detail,
                        method="conflict",
                    )
                return _unresolved("conflicting_binding", detail)
            if local_targets:
                return _result_from(
                    local_targets,
                    method="same_file_nested",
                    unresolved_reason="base_unresolved",
                    unresolved_detail=f"no nested class '{dotted_name}'",
                    ambiguous_reason="multiple_declarations",
                    ambiguous_detail=(
                        f"{len(local_targets)} classes named '{dotted_name}'"
                    ),
                )
            return _unresolved(
                "base_unresolved",
                f"no nested class '{dotted_name}'",
            )

        if module_alias is not None:
            resolution, _ = _module_alias_dotted_outcome(
                module_alias, attributes, "module_alias_base"
            )
            return resolution
        if symbol_alias is not None:
            resolution, _ = _symbol_alias_dotted_outcome(
                symbol_alias, attributes, "imported_module_base"
            )
            return resolution
        return _unresolved(
            "base_unresolved",
            f"base expression '{base.expression}' does not start with a "
            "known module alias or same-file class",
        )


__all__ = [
    "BaseReference",
    "BaseResolution",
    "ClassIndex",
    "ClassRecord",
    "MethodLookup",
]
