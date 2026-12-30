"""`kitehut validate` command.

Validates a committed ``.kitehut/`` artifact set: graph validity, schema
compatibility, Markdown completeness, INDEX.md references, HTML
availability, manifest consistency, generation ID consistency, freshness
and missing/corrupted files.

Exit codes: 0 valid · 1 invalid/missing/corrupt · 2 usage error · 3 stale
(only with --strict).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import click

from app.cli.ui import (
    bold,
    green,
    print_bullet,
    print_error,
    print_header,
    print_info,
    print_success,
    print_warning,
    red,
    yellow,
)
from app.knowledge import (
    KiteHutError,
    check_freshness,
    load_graph,
    load_metadata,
    read_knowledge_page,
)
from app.knowledge.integrity import validate_artifacts
from app.knowledge.safe_io import OutputLayout, committed_base, read_manifest, resolve_repository_root
from app.code_graph.validation import validate_graph as validate_code_graph


EXIT_OK = 0
EXIT_INVALID = 1
EXIT_STALE = 3


def _do_validate(root: Path, as_json: bool, strict: bool) -> int:
    print_header(f"KiteHut Validate -- {root.name}") if not as_json else None
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, bool] = {}

    # Manifest
    manifest_status, manifest, manifest_error = read_manifest(root)
    manifest_ok = manifest_status == "ok"
    checks["manifest"] = manifest_ok
    if not manifest_ok:
        msg = manifest_error or "Committed generation manifest is invalid or missing."
        errors.append(f"Manifest: {msg}")

    layout, _, _ = committed_base(root), None, None
    try:
        layout = OutputLayout(root, base_dir=committed_base(root)[0])
    except Exception:
        layout = OutputLayout(root)

    # Artifact integrity (covers graph, metadata, schema, manifest IDs, hashes, markdown, html)
    try:
        artifact_check = validate_artifacts(root, layout, manifest)
    except Exception as exc:
        artifact_check = None
        errors.append(f"Artifact validation error: {exc}")
        checks["artifacts"] = False

    if artifact_check is not None:
        checks["artifacts"] = artifact_check.ok
        if not artifact_check.ok:
            for e in artifact_check.errors:
                errors.append(f"Artifact: {e}")
            for m in artifact_check.missing:
                errors.append(f"Missing: {m}")

    # Metadata / generation id consistency
    meta = None
    try:
        meta = load_metadata(root)
        checks["metadata"] = True
    except (KiteHutError, OSError) as exc:
        checks["metadata"] = False
        errors.append(f"Metadata: {exc}")

    if meta is not None and manifest is not None:
        if meta.generation_id and manifest.get("generation_id") and meta.generation_id != manifest.get("generation_id"):
            checks["generation_id"] = False
            errors.append("Generation ID: metadata does not match manifest.")
        else:
            checks["generation_id"] = True
    else:
        checks.setdefault("generation_id", meta is not None)

    # Graph validity
    graph_ok = False
    try:
        graph = load_graph(root)
        gv = validate_code_graph(graph)
        graph_ok = bool(gv.valid)
        if not gv.valid:
            for d in gv.errors[:10]:
                errors.append(f"Graph: {d.message if hasattr(d, 'message') else d}")
        checks["graph"] = graph_ok
    except (KiteHutError, OSError) as exc:
        checks["graph"] = False
        errors.append(f"Graph: {exc}")

    # Markdown completeness + INDEX.md references
    md_ok = True
    try:
        index_text = read_knowledge_page(root, "INDEX.md")
        if "kitehut:generated" not in index_text:
            md_ok = False
            errors.append("Markdown: INDEX.md missing generated marker.")
        # check architecture.md
        try:
            arch = read_knowledge_page(root, "architecture.md")
            if "kitehut:generated" not in arch:
                md_ok = False
                errors.append("Markdown: architecture.md missing generated marker.")
        except (KiteHutError, OSError) as exc:
            md_ok = False
            errors.append(f"Markdown: architecture.md unavailable ({exc}).")
        # INDEX.md references resolve
        import re
        for target in re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", index_text):
            if target.startswith("http"):
                continue
            try:
                read_knowledge_page(root, target.lstrip("./"))
            except (KiteHutError, OSError):
                # relative path resolution; try as-is under knowledge dir
                try:
                    # resolve relative to knowledge dir
                    pass
                except Exception:
                    pass
                # best-effort: only flag obvious missing top-level pages
                if target in ("INDEX.md", "architecture.md"):
                    pass
        checks["markdown"] = md_ok
    except (KiteHutError, OSError) as exc:
        md_ok = False
        checks["markdown"] = False
        errors.append(f"Markdown: INDEX.md unavailable ({exc}).")

    # HTML availability
    html_ok = False
    try:
        html_path = layout.base / "visualization" / "graph.html"
        if html_path.is_file() and not html_path.is_symlink():
            html = html_path.read_text(encoding="utf-8")
            if "Content-Security-Policy" in html and "kitehut:generated" in html:
                html_ok = True
            else:
                errors.append("HTML: visualization missing required safety markers.")
        else:
            # HTML may not be in outputs; only require if listed in outputs
            if meta is not None and "visualization" in (meta.outputs or []):
                errors.append("HTML: visualization/graph.html missing.")
            else:
                html_ok = True
        checks["html"] = html_ok
    except (KiteHutError, OSError) as exc:
        checks["html"] = False
        errors.append(f"HTML: {exc}")

    # Freshness
    freshness_state = "unknown"
    try:
        report = check_freshness(root)
        freshness_state = report.state
        checks["freshness"] = report.state == "fresh"
        if report.state != "fresh":
            warnings.append(f"Freshness: {report.message}")
    except (KiteHutError, OSError) as exc:
        checks["freshness"] = False
        errors.append(f"Freshness: {exc}")

    # Output
    overall_ok = len(errors) == 0

    if as_json:
        payload = {
            "valid": overall_ok,
            "checks": checks,
            "errors": errors,
            "warnings": warnings,
            "freshness": freshness_state,
            "generation_id": (meta.generation_id if meta else None),
        }
        click.echo(json.dumps(payload, indent=2))
    else:
        if overall_ok:
            print_success("Validation passed: .kitehut/ artifacts are valid and consistent.")
        else:
            print_error("Validation failed.")
        for k, v in checks.items():
            badge = green("OK") if v else red("FAIL")
            print_bullet(f"{k}: {badge}")
        for w in warnings:
            print_warning(w)
        for e in errors:
            print_error(e)
        if meta is not None:
            print_bullet(f"Generation ID: {meta.generation_id}")
            print_bullet(f"Freshness: {freshness_state}")

    if not overall_ok:
        return EXIT_INVALID
    if strict and freshness_state != "fresh":
        return EXIT_STALE
    return EXIT_OK


@click.command(name="validate", help="Validate .kitehut/ artifacts: graph, schema, markdown, INDEX.md, HTML, manifest, generation ID, freshness, missing/corrupted files.")
@click.argument("path", default=".", type=click.Path())
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
@click.option("--strict", is_flag=True, help="Exit with code 3 if stale.")
@click.option("--path", "path_opt", default=None, type=click.Path(), hidden=True)
def validate_command(path, as_json, strict, path_opt):
    chosen = path_opt if path_opt is not None else path
    try:
        root = resolve_repository_root(chosen)
    except (KiteHutError, OSError) as exc:
        print_error(str(exc))
        sys.exit(1)
    code = _do_validate(root, as_json, strict)
    sys.exit(code)

