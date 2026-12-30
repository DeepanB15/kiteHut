"""`kitehut export` command.

Exports graph information in safe formats (JSON). Preserves uncertainty
information (resolution, provenance, confidence).

Exit codes: 0 success · 1 failure · 2 usage error.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from app.cli.ui import (
    print_bullet,
    print_error,
    print_header,
    print_success,
)
from app.code_graph import CodeGraphBuilder
from app.code_graph.serialization import serialize_graph_json as serialize_graph
from app.knowledge import KiteHutError, load_graph
from app.knowledge.safe_io import resolve_repository_root


@click.command(name="export", help="Export graph information (json). Preserves uncertainty and provenance.")
@click.argument("path", default=".", type=click.Path())
@click.option("--format", "fmt", type=click.Choice(["json"]), default="json", show_default=True)
@click.option("--output", "-o", "output_path", default=None, help="Write export to a file.")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output (alias).")
@click.option("--path", "path_opt", default=None, type=click.Path(), hidden=True)
def export_command(path, fmt, output_path, as_json, path_opt):
    chosen_path = path_opt if path_opt is not None else path
    try:
        root = resolve_repository_root(chosen_path)
    except (KiteHutError, OSError) as exc:
        print_error(str(exc))
        sys.exit(1)
    try:
        graph = load_graph(root)
    except (KiteHutError, OSError):
        try:
            result = CodeGraphBuilder(str(root)).build()
            graph = result.graph
            if graph is None:
                raise RuntimeError("graph build failed")
        except Exception as exc:
            print_error(str(exc))
            sys.exit(1)

    if fmt == "json":
        text = serialize_graph(graph)
    else:
        text = serialize_graph(graph)

    if output_path:
        try:
            Path(output_path).write_text(text, encoding="utf-8")
            print_success(f"Exported graph to {output_path}")
        except OSError as exc:
            print_error(str(exc))
            sys.exit(1)
        return
    if as_json or True:
        # always print JSON to stdout for export
        click.echo(text)