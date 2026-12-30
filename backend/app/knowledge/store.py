"""Read side of ``.kitehut/``: load the graph, check freshness, read pages."""

from __future__ import annotations

import time
from collections import OrderedDict
from pathlib import Path
from typing import List, Optional, Tuple

from app.code_graph.discovery import RepositoryScanner
from app.code_graph.models import CodeGraph, GraphBuildStatus
from app.code_graph.serialization import deserialize_graph_json
from app.knowledge.errors import KiteHutError, KnowledgeNotFoundError
from app.knowledge.integrity import STATE_MISSING, STATE_OK, validate_artifacts
from app.knowledge.metadata import (
    FreshnessReport,
    KnowledgeMetadata,
    diff_file_hashes,
    read_metadata,
)
from app.knowledge.safe_io import (
    OutputLayout,
    committed_base,
    read_manifest,
    resolve_repository_root,
)

MAX_PAGE_BYTES = 200_000


def _read_layout(root: Path) -> Tuple[OutputLayout, Optional[dict], Optional[str]]:
    """Return the layout for committed artifacts, manifest and manifest error."""
    base, manifest, error = committed_base(root)
    return OutputLayout(root, base_dir=base), manifest, error


def current_file_hashes(root: Path, exclude_dirs=(), max_files: int = 10_000):
    """Scan (read-only) and return ``(hashes, source_digest, scan_ms)``."""
    started = time.perf_counter()
    result = RepositoryScanner(root, exclude_dirs=exclude_dirs, max_files=max_files).scan()
    elapsed = (time.perf_counter() - started) * 1000
    if result.status == GraphBuildStatus.FAILED or result.graph is None:
        msgs = "; ".join(e.message for e in result.errors) or "scan failed"
        raise KiteHutError(f"Could not scan repository: {msgs}")
    hashes = {f.relative_path: f.content_hash for f in result.graph.files}
    return hashes, result.graph.source_digest, elapsed


def check_freshness(path) -> FreshnessReport:
    """Compare stored metadata with the current working tree (read-only).

    The complete committed artifact set is validated before freshness is
    reported.  A graph file alone never makes knowledge "fresh".
    """
    root = resolve_repository_root(path)
    manifest_status, _manifest, manifest_error = read_manifest(root)
    if manifest_status == "invalid":
        return FreshnessReport(
            state="invalid",
            message=f"Committed generation manifest is invalid: {manifest_error}",
            integrity_errors=[manifest_error or "invalid manifest"],
        )
    layout, manifest, _ = _read_layout(root)
    top_layout = OutputLayout(root)

    try:
        meta = read_metadata(layout)
    except KnowledgeNotFoundError as exc:
        if manifest_status == "ok":
            state = "missing"
            message = f"Committed generation metadata is missing: {exc}"
        elif top_layout.metadata_file.exists() or top_layout.metadata_file.is_symlink():
            state = "invalid"
            message = str(exc)
        else:
            state = "not_analyzed"
            message = str(exc)
        return FreshnessReport(state=state, message=message)

    # Top-level metadata is the compatibility mirror.  If it exists it must
    # describe the same committed generation (corruption is reported, not
    # hidden behind the generation directory).
    if manifest is not None and top_layout.metadata_file.exists():
        try:
            top_meta = read_metadata(top_layout)
        except KnowledgeNotFoundError as exc:
            return FreshnessReport(
                state="invalid",
                message=f"Top-level .kitehut/metadata.json is invalid: {exc}",
                generated_at=meta.generated_at,
                generation_status=meta.generation_status,
                generation_id=meta.generation_id or None,
                integrity_errors=[str(exc)],
            )
        if top_meta.generation_id != meta.generation_id or top_meta.source_digest != meta.source_digest:
            return FreshnessReport(
                state="invalid",
                message="Top-level .kitehut/metadata.json does not match the committed generation.",
                generated_at=meta.generated_at,
                generation_status=meta.generation_status,
                generation_id=meta.generation_id or None,
                integrity_errors=["top-level metadata generation mismatch"],
            )

    check = validate_artifacts(root, layout, manifest)
    if check.state != STATE_OK:
        if check.state == STATE_MISSING:
            state = "missing"
            detail = "Missing generated artifact(s): " + ", ".join(check.missing[:8])
        else:
            state = "invalid"
            detail = "Generated artifacts failed integrity validation: " + "; ".join(
                check.errors[:4]
            )
        return FreshnessReport(
            state=state,
            message=detail + " Run 'kitehut refresh <path>' to regenerate.",
            generated_at=meta.generated_at,
            generation_status=meta.generation_status,
            generation_id=meta.generation_id or None,
            missing_artifacts=list(check.missing),
            integrity_errors=list(check.errors),
        )

    hashes, digest, _ = current_file_hashes(root, meta.exclude_dirs, meta.max_files)
    added, removed, modified = diff_file_hashes(meta.file_hashes, hashes)
    from app.knowledge.constants import KITEHUT_VERSION

    mismatch = meta.kitehut_version != KITEHUT_VERSION
    if digest == meta.source_digest and not (added or removed or modified):
        return FreshnessReport(
            state="fresh",
            message="Knowledge is up to date with the source tree.",
            generated_at=meta.generated_at,
            generation_status=meta.generation_status,
            generation_id=meta.generation_id or None,
            kitehut_version_mismatch=mismatch,
        )
    return FreshnessReport(
        state="stale",
        message=(
            f"Source changed since generation: {len(added)} added, {len(removed)} removed, "
            f"{len(modified)} modified. Run 'kitehut refresh <path>'."
        ),
        generated_at=meta.generated_at,
        generation_status=meta.generation_status,
        generation_id=meta.generation_id or None,
        added=added,
        removed=removed,
        modified=modified,
        kitehut_version_mismatch=mismatch,
    )


# Parsed graphs, keyed by (path, mtime_ns, size) of the committed repository.json.
# A refresh writes a new generation directory, so the key changes and a cached
# graph is never served after regeneration.  Bounded.
_GRAPH_CACHE: "OrderedDict[tuple, CodeGraph]" = OrderedDict()
_GRAPH_CACHE_MAX = 3


def load_graph(path) -> CodeGraph:
    """Load and validate the committed ``graph/repository.json`` (cached per file version)."""
    root = resolve_repository_root(path)
    layout, _manifest, manifest_error = _read_layout(root)
    if manifest_error:
        raise KnowledgeNotFoundError(
            f"Committed generation manifest is invalid ({manifest_error}). "
            "Run 'kitehut refresh <path>' or 'kitehut analyze <path>' to regenerate it."
        )
    gf = layout.graph_file
    if gf.is_symlink() or not gf.is_file():
        raise KnowledgeNotFoundError(
            "No graph found at .kitehut/graph/repository.json. Run 'kitehut analyze <path>' first."
        )
    try:
        st = gf.stat()
        cache_key = (str(gf), st.st_mtime_ns, st.st_size)
    except OSError:
        cache_key = None
    if cache_key is not None and cache_key in _GRAPH_CACHE:
        _GRAPH_CACHE.move_to_end(cache_key)
        return _GRAPH_CACHE[cache_key]
    try:
        text = gf.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise KnowledgeNotFoundError(f"Graph file is unreadable: {exc}") from exc
    graph, validation = deserialize_graph_json(text)
    if graph is None:
        detail = "; ".join(d.message for d in validation.errors[:2])
        raise KnowledgeNotFoundError(
            f"Stored graph is invalid or from an incompatible version ({detail}). "
            "Run 'kitehut refresh <path>' to regenerate it."
        )
    # root_path is runtime-only (never serialized); re-attach the checkout we loaded from
    # so evidence code can confirm the graph belongs to this repository.
    graph.repository.root_path = str(root)
    if cache_key is not None:
        _GRAPH_CACHE[cache_key] = graph
        while len(_GRAPH_CACHE) > _GRAPH_CACHE_MAX:
            _GRAPH_CACHE.popitem(last=False)
    return graph


def load_metadata(path) -> KnowledgeMetadata:
    root = resolve_repository_root(path)
    layout, _manifest, manifest_error = _read_layout(root)
    if manifest_error:
        raise KnowledgeNotFoundError(f"Committed generation manifest is invalid: {manifest_error}")
    return read_metadata(layout)


def list_knowledge_pages(path) -> List[str]:
    """Relative paths (to ``knowledge/``) of all generated Markdown pages."""
    layout, _manifest, manifest_error = _read_layout(resolve_repository_root(path))
    if manifest_error:
        return []
    base = layout.knowledge_dir
    if base.is_symlink() or not base.is_dir():
        return []
    pages = []
    for p in sorted(base.rglob("*.md")):
        if p.is_symlink() or not p.is_file():
            continue
        pages.append(p.relative_to(base).as_posix())
    return pages


def read_knowledge_page(path, relative: str = "INDEX.md") -> str:
    """Read one generated page, refusing traversal, symlinks and non-Markdown."""
    layout, _manifest, manifest_error = _read_layout(resolve_repository_root(path))
    if manifest_error:
        raise KiteHutError(f"Committed generation manifest is invalid: {manifest_error}")
    rel = (relative or "").replace("\\", "/").strip()
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or rel.startswith("/") or ".." in parts or not parts[-1].endswith(".md"):
        raise KiteHutError("Page must be a relative .md path inside .kitehut/knowledge (no '..').")
    target = layout.knowledge_dir.joinpath(*parts)
    cur = layout.base
    for part in ("knowledge", *parts):
        cur = cur / part
        if cur.is_symlink():
            raise KiteHutError("Refusing to read through a symbolic link.")
    base_real = layout.knowledge_dir.resolve()
    if not target.is_file() or base_real not in target.resolve().parents:
        raise KnowledgeNotFoundError(f"Knowledge page not found: {rel}")
    if target.stat().st_size > MAX_PAGE_BYTES:
        raise KiteHutError(f"Page is larger than {MAX_PAGE_BYTES} bytes; refusing to load it.")
    return target.read_text(encoding="utf-8")
