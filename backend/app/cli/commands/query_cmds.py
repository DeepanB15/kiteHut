"""`kitehut` query and inspection commands.

Symbol lookup, file lookup, callers/callees, dependencies, inheritance,
relationship traversal, relationship certainty, source locations and
provenance.

Exit codes: 0 success · 1 failure · 2 usage error.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import click

from app.cli.ui import (
    bold,
    print_bullet,
    print_error,
    print_header,
    print_info,
    print_success,
)
from app.code_graph import CodeGraphBuilder, EdgeKind
from app.code_graph.models import ResolutionKind
from app.code_graph.queries import (
    find_symbols,
    callers as q_callers,
    callees as q_callees,
    imports as q_imports,
    dependents as q_dependents,
)
from app.knowledge import KiteHutError, load_graph
from app.knowledge.safe_io import resolve_repository_root


def _load_graph(path: str):
    try:
        root = resolve_repository_root(path)
    except (KiteHutError, OSError) as exc:
        print_error(str(exc))
        sys.exit(1)
    try:
        graph = load_graph(root)
    except (KiteHutError, OSError) as exc:
        # fall back to building from source
        try:
            result = CodeGraphBuilder(str(root)).build()
            graph = result.graph
            if graph is None:
                raise exc
        except Exception as e:
            print_error(str(e))
            sys.exit(1)
    return root, graph


def _sym_dict(sym):
    return {
        "name": sym.name,
        "qualified_name": sym.qualified_name,
        "kind": (sym.kind.value if hasattr(sym.kind, "value") else str(sym.kind)),
        "path": sym.relative_path,
        "start_line": sym.start_line,
        "end_line": sym.end_line,
        "reference": f"{sym.relative_path}:{sym.start_line}-{sym.end_line}",
    }


@click.command(name="search", help="Look up symbols by name or qualified name.")
@click.argument("path", default=".", type=click.Path())
@click.argument("query", required=False, default=None)
@click.option("--query", "q", default=None, help="Symbol name or qualified name to search.")
@click.option("--name", "name_opt", default=None, help="Alias for --query.")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
@click.option("--path", "path_opt", default=None, type=click.Path(), hidden=True)
def search_command(path, query, q, name_opt, as_json, path_opt):
    chosen_path = path_opt if path_opt is not None else path
    needle = q or name_opt or query
    if not needle:
        print_error("A search query is required.")
        sys.exit(2)
    root, graph = _load_graph(chosen_path)
    matches = find_symbols(graph, needle)
    ordered = sorted(matches, key=lambda s: (s.relative_path, s.start_line))
    if as_json:
        click.echo(json.dumps({"query": needle, "total": len(ordered), "symbols": [_sym_dict(s) for s in ordered]}, indent=2))
        return
    print_header(f"Symbol Search: {needle}")
    print_bullet(f"Matches: {len(ordered)}")
    for s in ordered[:50]:
        print_bullet(f"{s.qualified_name} ({s.relative_path}:{s.start_line}-{s.end_line})")


@click.command(name="callers", help="Find symbols that call the given symbol.")
@click.argument("path", default=".", type=click.Path())
@click.argument("symbol", required=False, default=None)
@click.option("--symbol", "sym_opt", default=None, help="Symbol name or qualified name.")
@click.option("--depth", type=click.IntRange(min=0), default=1, show_default=True)
@click.option("--json", "as_json", is_flag=True)
@click.option("--path", "path_opt", default=None, type=click.Path(), hidden=True)
def callers_command(path, symbol, sym_opt, depth, as_json, path_opt):
    chosen_path = path_opt if path_opt is not None else path
    needle = sym_opt or symbol
    if not needle:
        print_error("A symbol is required.")
        sys.exit(2)
    root, graph = _load_graph(chosen_path)
    matches = find_symbols(graph, needle)
    if not matches:
        print_error(f"No symbol matches '{needle}'.")
        sys.exit(1)
    sym = next((m for m in matches if m.qualified_name == needle), matches[0])
    res = q_callers(graph, sym.id, depth=depth)
    hits = res.hits
    # certainty
    potential = []
    unresolved = []
    for rel in getattr(graph, "relationships", []):
        if rel.kind != EdgeKind.CALLS:
            continue
        if rel.resolution == ResolutionKind.AMBIGUOUS and sym.id in getattr(rel, "candidate_ids", []):
            potential.append(rel)
        elif rel.resolution == ResolutionKind.UNRESOLVED and getattr(rel, "target_expression", "").rsplit(".", 1)[-1].strip() == sym.name:
            unresolved.append(rel)
    if as_json:
        payload = {
            "symbol": _sym_dict(sym),
            "callers": [{"source_id": h.source_id, "target_id": h.target_id, "depth": h.depth, "provenance": h.provenance()} for h in hits],
            "total": len(hits),
            "certainty": {"confirmed": len(hits), "potential": len(potential), "unresolved": len(unresolved)},
        }
        click.echo(json.dumps(payload, indent=2))
        return
    print_header(f"Callers of {sym.qualified_name}")
    print_bullet(f"Confirmed: {len(hits)} · Potential: {len(potential)} · Unresolved: {len(unresolved)}")
    for h in hits:
        print_bullet(f"{h.source_id} -> {h.target_id} (depth {h.depth})")


@click.command(name="callees", help="Find symbols called by the given symbol.")
@click.argument("path", default=".", type=click.Path())
@click.argument("symbol", required=False, default=None)
@click.option("--symbol", "sym_opt", default=None)
@click.option("--depth", type=click.IntRange(min=0), default=1, show_default=True)
@click.option("--json", "as_json", is_flag=True)
@click.option("--path", "path_opt", default=None, type=click.Path(), hidden=True)
def callees_command(path, symbol, sym_opt, depth, as_json, path_opt):
    chosen_path = path_opt if path_opt is not None else path
    needle = sym_opt or symbol
    if not needle:
        print_error("A symbol is required.")
        sys.exit(2)
    root, graph = _load_graph(chosen_path)
    matches = find_symbols(graph, needle)
    if not matches:
        print_error(f"No symbol matches '{needle}'.")
        sys.exit(1)
    sym = next((m for m in matches if m.qualified_name == needle), matches[0])
    res = q_callees(graph, sym.id, depth=depth)
    hits = res.hits
    potential = []
    unresolved = []
    for rel in getattr(graph, "relationships", []):
        if rel.kind != EdgeKind.CALLS or getattr(rel, "source_id", None) != sym.id:
            continue
        if rel.resolution == ResolutionKind.AMBIGUOUS:
            potential.append(rel)
        elif rel.resolution == ResolutionKind.UNRESOLVED:
            unresolved.append(rel)
    if as_json:
        payload = {
            "symbol": _sym_dict(sym),
            "callees": [{"source_id": h.source_id, "target_id": h.target_id, "depth": h.depth, "provenance": h.provenance()} for h in hits],
            "total": len(hits),
            "certainty": {"confirmed": len(hits), "potential": len(potential), "unresolved": len(unresolved)},
        }
        click.echo(json.dumps(payload, indent=2))
        return
    print_header(f"Callees of {sym.qualified_name}")
    print_bullet(f"Confirmed: {len(hits)} · Potential: {len(potential)} · Unresolved: {len(unresolved)}")
    for h in hits:
        print_bullet(f"{h.source_id} -> {h.target_id} (depth {h.depth})")


@click.command(name="dependencies", help="Show imports/dependents for a file.")
@click.argument("path", default=".", type=click.Path())
@click.argument("file", required=False, default=None)
@click.option("--file", "file_opt", default=None, help="Repository-relative file path.")
@click.option("--direction", type=click.Choice(["imports", "imported_by", "both"]), default="both", show_default=True)
@click.option("--json", "as_json", is_flag=True)
@click.option("--path", "path_opt", default=None, type=click.Path(), hidden=True)
def dependencies_command(path, file, file_opt, direction, as_json, path_opt):
    chosen_path = path_opt if path_opt is not None else path
    target = file_opt or file
    if not target:
        print_error("A file path is required.")
        sys.exit(2)
    root, graph = _load_graph(chosen_path)
    # find file node
    file_node = None
    for f in graph.files:
        if f.relative_path == target or f.relative_path.endswith(target):
            file_node = f
            break
    if file_node is None:
        print_error(f"File not in graph: {target}.")
        sys.exit(1)
    want_imports = direction in ("imports", "both")
    want_dependents = direction in ("imported_by", "both")
    imports_hits = q_imports(graph, file_node.id, depth=1).hits if want_imports else []
    dependents_hits = q_dependents(graph, file_node.id, depth=1).hits if want_dependents else []
    imports_list = [h.target_id for h in imports_hits]
    dependents_list = [h.source_id for h in dependents_hits]
    if as_json:
        payload = {
            "path": file_node.relative_path,
            "imports": imports_list,
            "imported_by": dependents_list,
        }
        click.echo(json.dumps(payload, indent=2))
        return
    print_header(f"Dependencies: {file_node.relative_path}")
    if want_imports:
        print_bullet(f"Imports: {len(imports_list)}")
        for i in imports_list:
            print_bullet(f"  -> {i}")
    if want_dependents:
        print_bullet(f"Imported by: {len(dependents_list)}")
        for d in dependents_list:
            print_bullet(f"  <- {d}")


@click.command(name="inheritance", help="Show inheritance relationships for a symbol or class.")
@click.argument("path", default=".", type=click.Path())
@click.argument("symbol", required=False, default=None)
@click.option("--symbol", "sym_opt", default=None)
@click.option("--json", "as_json", is_flag=True)
@click.option("--path", "path_opt", default=None, type=click.Path(), hidden=True)
def inheritance_command(path, symbol, sym_opt, as_json, path_opt):
    chosen_path = path_opt if path_opt is not None else path
    needle = sym_opt or symbol
    root, graph = _load_graph(chosen_path)
    # collect INHERITS edges
    inherits_edges = [e for e in graph.edges if e.kind == EdgeKind.INHERITS]
    if needle:
        matches = find_symbols(graph, needle)
        if not matches:
            print_error(f"No symbol matches '{needle}'.")
            sys.exit(1)
        sym = next((m for m in matches if m.qualified_name == needle), matches[0])
        # edges where this symbol is source or target
        related = [e for e in inherits_edges if e.source_id == sym.id or e.target_id == sym.id]
    else:
        related = inherits_edges
    if as_json:
        payload = {
            "symbol": (needle or None),
            "inheritance_edges": [
                {
                    "source_id": e.source_id,
                    "target_id": e.target_id,
                    "source_file": e.source_file,
                    "start_line": e.start_line,
                    "end_line": e.end_line,
                    "resolution": (e.resolution.value if hasattr(e.resolution, "value") else str(e.resolution)),
                    "provenance": (e.provenance_kind.value if hasattr(e.provenance_kind, "value") else str(e.provenance_kind)),
                }
                for e in related
            ],
            "total": len(related),
        }
        click.echo(json.dumps(payload, indent=2))
        return
    print_header(f"Inheritance: {needle or 'all'}")
    print_bullet(f"Edges: {len(related)}")
    for e in related:
        print_bullet(f"{e.source_id} -> {e.target_id} ({e.source_file}:{e.start_line})")


@click.command(name="certainty", help="Summarize relationship certainty for the repository.")
@click.argument("path", default=".", type=click.Path())
@click.option("--json", "as_json", is_flag=True)
@click.option("--path", "path_opt", default=None, type=click.Path(), hidden=True)
def certainty_command(path, as_json, path_opt):
    chosen_path = path_opt if path_opt is not None else path
    root, graph = _load_graph(chosen_path)
    counts = {"resolved": 0, "unresolved": 0, "ambiguous": 0, "external": 0, "dynamic": 0}
    for e in graph.edges:
        r = e.resolution.value if hasattr(e.resolution, "value") else str(e.resolution)
        if r in counts:
            counts[r] += 1
    rels = getattr(graph, "relationships", []) or []
    if as_json:
        click.echo(json.dumps({"certainty": counts, "total_edges": len(graph.edges), "total_relationships": len(rels)}, indent=2))
        return
    print_header("Relationship Certainty")
    for k, v in counts.items():
        print_bullet(f"{k}: {v}")
    print_bullet(f"Total edges: {len(graph.edges)}")

