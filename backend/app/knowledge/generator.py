"""Orchestrates generation of the ``.kitehut/`` knowledge folder.

Generation is transactional:

1. Acquire a repository-scoped OS lock (released automatically on process exit).
2. Build and validate the graph in memory (read-only).
3. Write every artifact into an isolated staging directory.
4. Validate the staged artifact set and the top-level compatibility targets.
5. Move staging to ``.kitehut/.generations/<generation_id>``.
6. Mirror the committed generation to the legacy top-level paths.
7. Atomically replace ``.kitehut/current.json``: the commit point.

Readers resolve artifacts through the manifest, so they always see one complete
generation.  A failure before step 7 leaves the previous generation and its
manifest untouched.  Source files are never modified.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import time
import uuid
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from app.code_graph.builder import CodeGraphBuilder
from app.code_graph.discovery import DEFAULT_MAX_FILES, RepositoryScanner
from app.code_graph.models import CodeGraph, GraphBuildStatus
from app.code_graph.serialization import write_graph_file
from app.code_graph.validation import validate_graph
from app.knowledge.constants import (
    ALL_PARTS,
    DEFAULT_MAX_MODULE_PAGES,
    DEFAULT_MAX_SYMBOL_PAGES,
    DEFAULT_MAX_VIZ_NODES,
    GENERATED_MARKER,
    KITEHUT_VERSION,
    KNOWLEDGE_SCHEMA_VERSION,
    OUTPUT_DIR_NAME,
    PART_GRAPH,
    PART_KNOWLEDGE,
    PART_VISUALIZATION,
    STATUS_COMPLETE,
    STATUS_PARTIAL,
)
from app.knowledge.errors import KiteHutError, KnowledgeNotFoundError, UnsafeOutputError
from app.knowledge.integrity import STATE_OK, validate_artifacts
from app.knowledge.lock import DEFAULT_LOCK_TIMEOUT_SECONDS, GenerationLock
from app.knowledge.markdown import MarkdownOptions, generate_knowledge
from app.knowledge.metadata import (
    KnowledgeMetadata,
    metadata_to_json,
    read_metadata,
    utc_now_iso,
)
from app.knowledge.safe_io import (
    GENERATIONS_DIR_NAME,
    MANIFEST_FILE_NAME,
    STAGING_DIR_NAME,
    OutputLayout,
    atomic_write_text,
    committed_base,
    is_generated_file,
    prune_stale_generated,
    read_manifest,
    remove_generated_tree,
    resolve_repository_root,
    sha256_file,
)
from app.knowledge.visualize import VisualizationOptions, render_html

logger = logging.getLogger("kitehut.knowledge")

#: Keep the current generation and a small number of previous generations.
_GENERATION_RETENTION = 3


@dataclass
class GenerationOptions:
    parts: Tuple[str, ...] = ALL_PARTS
    exclude_dirs: Tuple[str, ...] = ()
    max_files: int = DEFAULT_MAX_FILES
    max_module_pages: int = DEFAULT_MAX_MODULE_PAGES
    max_symbol_pages: int = DEFAULT_MAX_SYMBOL_PAGES
    max_viz_nodes: int = DEFAULT_MAX_VIZ_NODES
    lock_timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS
    progress: Optional[Callable[[str], None]] = None


@dataclass
class GenerationResult:
    ok: bool
    status: str  # complete | partial | failed
    root: Path
    output_dir: Path
    metadata: Optional[KnowledgeMetadata] = None
    previous: Optional[KnowledgeMetadata] = None
    graph: Optional[CodeGraph] = None
    generation_id: Optional[str] = None
    written: List[str] = field(default_factory=list)
    unchanged: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    pruned: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    timings_ms: Dict[str, float] = field(default_factory=dict)
    up_to_date: bool = False  # refresh found nothing to do


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 2)


def _new_generation_id() -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return f"{stamp}-{uuid.uuid4().hex[:12]}"


def _nominal(rel: str) -> str:
    return f"{OUTPUT_DIR_NAME}/{rel}"


def _diagnostic_text(d) -> str:
    where = (
        f" ({d.relative_path}" + (f":{d.line}" if getattr(d, "line", None) else "") + ")"
        if getattr(d, "relative_path", None)
        else ""
    )
    return f"{d.code}: {d.message}{where}"


def _read_previous(layout: OutputLayout) -> Optional[KnowledgeMetadata]:
    status, _manifest, _error = read_manifest(layout.root)
    if status == "invalid":
        return None
    base, _manifest, _error = committed_base(layout.root)
    try:
        return read_metadata(OutputLayout(layout.root, base_dir=base))
    except KnowledgeNotFoundError:
        return None


def _ownership_preflight(layout: OutputLayout, previous: Optional[KnowledgeMetadata]) -> Optional[str]:
    """Return an error message when an existing top-level file is not KiteHut's.

    ``metadata.json`` must carry the generated marker.  ``graph/repository.json``
    is a JSON artifact that carries no marker, so it is only overwritten when
    either it carries the marker (future-proofing) or a KiteHut ``metadata.json``
    from a previous run proves the folder is ours.  A valid-looking graph copied
    into a fresh ``.kitehut/`` by a user is therefore left untouched.
    """
    metadata = layout.metadata_file
    if metadata.exists() and not metadata.is_symlink() and not is_generated_file(metadata):
        return (
            "Existing .kitehut/metadata.json was not generated by KiteHut; "
            "refusing to modify .kitehut/."
        )
    graph = layout.graph_file
    if graph.exists() and not graph.is_symlink():
        if not is_generated_file(graph) and previous is None:
            return (
                "Existing .kitehut/graph/repository.json was not generated by KiteHut "
                "(no KiteHut metadata.json found); refusing to overwrite it. "
                "Move or delete that file, or run 'kitehut analyze' in a different folder."
            )
    return None


def _is_windows_junction(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    mount = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0)
    return bool(getattr(info, "st_file_attributes", 0) & reparse) and getattr(
        info, "st_reparse_tag", 0
    ) == mount


def _is_link(path: Path) -> bool:
    return path.is_symlink() or _is_windows_junction(path)


def _cleanup_abandoned_staging(layout: OutputLayout) -> None:
    """Remove abandoned staging directories (called while holding the lock)."""
    staging = layout.staging_dir
    if _is_link(staging):
        raise UnsafeOutputError("Refusing to use a symbolic link as the staging directory.")
    if not staging.exists():
        return
    if not staging.is_dir():
        raise UnsafeOutputError("Staging path exists and is not a directory.")
    for entry in list(staging.iterdir()):
        if _is_link(entry):
            continue
        if entry.is_dir():
            remove_generated_tree(entry, layout.root)
        elif entry.is_file():
            try:
                entry.unlink()
            except OSError:
                pass


def _cleanup_old_generations(layout: OutputLayout, current_id: str) -> None:
    gens = layout.generations_dir
    if _is_link(gens) or not gens.is_dir():
        return
    entries = []
    for entry in gens.iterdir():
        if _is_link(entry) or not entry.is_dir():
            continue
        try:
            mtime = entry.stat().st_mtime_ns
        except OSError:
            mtime = 0
        entries.append((entry.name == current_id, mtime, entry))
    entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for index, (_is_current, _mtime, entry) in enumerate(entries):
        if index >= _GENERATION_RETENTION:
            remove_generated_tree(entry, layout.root)


def _copy_tree(src: Path, dst: Path, root: Path) -> int:
    """Copy generated files from ``src`` into ``dst`` without following links."""
    copied = 0
    if _is_link(src) or not src.is_dir():
        return 0
    for entry in sorted(src.rglob("*")):
        if _is_link(entry) or not entry.is_file():
            continue
        rel = entry.relative_to(src)
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = entry.read_bytes()
        try:
            target.write_bytes(data)
        except OSError:
            continue
        copied += 1
    return copied


def _copy_previous_outputs(
    staging_base: Path,
    previous_base: Path,
    outputs: set,
    parts: Tuple[str, ...],
    root: Path,
) -> set:
    """Carry outputs from the previous generation that this run did not regenerate."""
    carried = set(outputs) - set(parts)
    for part in sorted(carried):
        if part == PART_GRAPH:
            continue
        src = previous_base / part
        if _copy_tree(src, staging_base / part, root) == 0:
            outputs.discard(part)
    return outputs


def _publish_file(layout: OutputLayout, target: Path, data: bytes) -> str:
    """Atomically replace a top-level compatibility file, skipping identical bytes."""
    layout.safe_mkdir(target.parent) if target.parent != layout.base else None
    layout.safe_target(target)
    if target.exists() and not target.is_symlink() and target.is_file():
        try:
            if target.read_bytes() == data:
                return "unchanged"
        except OSError:
            pass
    import tempfile

    tmp_name: Optional[str] = None
    try:
        layout.safe_target(target)
        fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".kh-", suffix=".tmp")
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(target))
        tmp_name = None
        return "written"
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _preflight_compat_targets(
    layout: OutputLayout,
    staging_base: Path,
    result: GenerationResult,
) -> Optional[str]:
    """Check top-level compatibility paths before the commit point.

    * Refuses symlinked output paths (``UnsafeOutputError``).
    * Refuses to overwrite user-authored files that lack the generated marker.
    """
    for entry in sorted(staging_base.rglob("*")):
        if _is_link(entry) or not entry.is_file():
            continue
        rel = entry.relative_to(staging_base).as_posix()
        target = layout.base / rel
        try:
            layout.safe_target(target)
        except UnsafeOutputError as exc:
            if rel == "graph/repository.json":
                result.errors = [str(exc)]
                return str(exc)
            raise
        if not target.exists() or target.is_symlink() or not target.is_file():
            continue
        if rel == "graph/repository.json" or is_generated_file(target):
            continue
        try:
            if target.read_bytes() == entry.read_bytes():
                continue
        except OSError:
            pass
        nominal = _nominal(rel)
        result.skipped.append(nominal)
        result.warnings.append(f"Left existing non-KiteHut file untouched: {nominal}")
        result.errors.append(
            f"Existing file {nominal} was not generated by KiteHut; refusing to overwrite it."
        )
    if result.errors:
        return result.errors[0]
    return None


def _restore_top_level(layout: OutputLayout, previous_base: Path) -> None:
    """Best-effort restore of the top-level compatibility mirror from a prior generation."""
    if previous_base == layout.base or _is_link(previous_base) or not previous_base.is_dir():
        return
    old_rels = set()
    for entry in sorted(previous_base.rglob("*")):
        if _is_link(entry) or not entry.is_file():
            continue
        rel = entry.relative_to(previous_base).as_posix()
        old_rels.add(rel)
        try:
            _publish_file(layout, layout.base / rel, entry.read_bytes())
        except Exception:
            continue
    for sub in ("knowledge/modules", "knowledge/symbols"):
        directory = layout.base / sub
        if _is_link(directory) or not directory.is_dir():
            continue
        for candidate in list(directory.iterdir()):
            rel = candidate.relative_to(layout.base).as_posix()
            if (
                candidate.suffix == ".md"
                and rel not in old_rels
                and candidate.is_file()
                and not candidate.is_symlink()
                and is_generated_file(candidate)
            ):
                try:
                    candidate.unlink()
                except OSError:
                    pass


def _mirror_generation(
    layout: OutputLayout,
    gen_dir: Path,
    result: GenerationResult,
) -> List[Path]:
    """Mirror a committed generation to the legacy top-level paths."""
    pruned: List[Path] = []
    keep: Dict[str, set] = {"modules": set(), "symbols": set()}
    for entry in sorted(gen_dir.rglob("*")):
        if entry.is_symlink() or not entry.is_file():
            continue
        rel = entry.relative_to(gen_dir).as_posix()
        nominal = _nominal(rel)
        data = entry.read_bytes()
        target = layout.base / rel
        outcome = _publish_file(layout, target, data)
        if outcome == "written":
            result.written.append(nominal)
        else:
            result.unchanged.append(nominal)
        prefix, _, name = rel.partition("/")
        if prefix == "knowledge":
            head, _, page = name.partition("/")
            if head in keep and page:
                keep[head].add(page)
    for sub, directory in (("modules", layout.modules_dir), ("symbols", layout.symbols_dir)):
        for gone in prune_stale_generated(layout, directory, keep[sub]):
            pruned.append(gone)
            result.pruned.append(gone.relative_to(layout.root).as_posix())
    return pruned


def _failed(result: GenerationResult, total_start: float, errors: List[str]) -> GenerationResult:
    result.ok = False
    result.status = "failed"
    result.errors = errors
    result.timings_ms.setdefault("total_ms", _ms(total_start))
    return result


def generate(path, options: Optional[GenerationOptions] = None) -> GenerationResult:
    """Generate the requested ``.kitehut/`` parts for the repository at ``path``."""
    opts = options or GenerationOptions()
    say = opts.progress or (lambda _msg: None)
    parts = tuple(dict.fromkeys(opts.parts))
    unknown = [p for p in parts if p not in ALL_PARTS]
    if unknown or PART_GRAPH not in parts:
        raise KiteHutError(f"Invalid output parts {list(parts)}; the graph is always generated.")

    root = resolve_repository_root(path)
    layout = OutputLayout(root)
    result = GenerationResult(ok=False, status="failed", root=root, output_dir=layout.base)
    total_start = time.perf_counter()

    # Prepare the top-level .kitehut directory (refuses symlinks / escapes).
    layout.prepare()

    try:
        with GenerationLock(layout.base, timeout_seconds=opts.lock_timeout_seconds):
            return _generate_locked(root, layout, opts, parts, result, say, total_start)
    except UnsafeOutputError:
        raise
    except KiteHutError as exc:
        return _failed(result, total_start, [str(exc)])
    except OSError as exc:
        return _failed(result, total_start, [f"Filesystem error during generation: {exc}"])
    except Exception as exc:  # never leave a traceback instead of a failed result
        logger.exception("Unexpected generation failure")
        return _failed(result, total_start, [f"Generation failed: {exc.__class__.__name__}: {exc}"])


def _generate_locked(
    root: Path,
    layout: OutputLayout,
    opts: GenerationOptions,
    parts: Tuple[str, ...],
    result: GenerationResult,
    say: Callable[[str], None],
    total_start: float,
) -> GenerationResult:
    _cleanup_abandoned_staging(layout)
    result.previous = _read_previous(layout)

    # 1. Build graph (read-only) -------------------------------------------------
    say("Scanning repository and building code graph")
    t = time.perf_counter()
    scanner = RepositoryScanner(root, exclude_dirs=opts.exclude_dirs, max_files=opts.max_files)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        build = CodeGraphBuilder(root, scanner=scanner).build()
    result.timings_ms["graph_build_ms"] = _ms(t)
    if build.status == GraphBuildStatus.FAILED or build.graph is None:
        result.errors = [_diagnostic_text(d) for d in build.errors] or ["Graph build failed."]
        result.timings_ms["total_ms"] = _ms(total_start)
        return result
    graph = build.graph
    result.graph = graph
    result.warnings = [_diagnostic_text(d) for d in build.warnings[:20]]
    if build.truncated:
        result.warnings.append(f"File limit reached: only the first {opts.max_files} files were analyzed.")
    if not graph.files:
        result.warnings.append(
            "No Python files were discovered; KiteHut only analyzes Python, so coverage is empty."
        )
    partial_errors = [_diagnostic_text(d) for d in build.errors]
    result.warnings += partial_errors[:20]

    validation = validate_graph(graph)
    if not validation.valid:
        result.errors = [d.message for d in validation.errors[:5]] or ["Graph validation failed."]
        result.timings_ms["total_ms"] = _ms(total_start)
        return result

    # 2. Ownership preflight: never touch a top-level file KiteHut cannot prove it owns.
    ownership_error = _ownership_preflight(layout, result.previous)
    if ownership_error is not None:
        result.errors = [ownership_error]
        result.timings_ms["total_ms"] = _ms(total_start)
        return result

    generation_id = _new_generation_id()
    result.generation_id = generation_id
    layout.safe_mkdir(layout.staging_dir)
    staging_base = layout.staging_dir / generation_id
    if staging_base.exists() or staging_base.is_symlink():
        cleanup_path = staging_base
        return _failed(result, total_start, [f"Staging directory already exists: {cleanup_path.name}"])
    staging_base.mkdir()
    staging = OutputLayout(root, base_dir=staging_base)
    committed = False
    gen_dir = layout.generations_dir / generation_id
    previous_base, _prev_manifest, _prev_error = committed_base(root)
    try:
        # 3. Graph JSON (in staging) ---------------------------------------------
        say("Writing graph/repository.json")
        t = time.perf_counter()
        staging.safe_mkdir(staging.graph_dir)
        ok, diags = write_graph_file(graph, staging.graph_file, validate=True)
        result.timings_ms["write_graph_ms"] = _ms(t)
        if not ok:
            return _failed(result, total_start, [_diagnostic_text(d) for d in diags])

        # Empty and non-Python repositories are partial, never complete.
        status = (
            STATUS_COMPLETE
            if build.status == GraphBuildStatus.COMPLETE and not build.truncated and graph.files
            else STATUS_PARTIAL
        )
        md_opts = MarkdownOptions(
            max_module_pages=opts.max_module_pages,
            max_symbol_pages=opts.max_symbol_pages,
            unresolved_import_count=len(build.unresolved_imports),
            unresolved_call_count=len(build.unresolved_calls),
            generation_status=status,
        )

        # 4. Markdown knowledge (in staging) -------------------------------------
        if PART_KNOWLEDGE in parts:
            say("Generating Markdown knowledge")
            t = time.perf_counter()
            docs = generate_knowledge(graph, md_opts)
            for rel, text in docs.pages.items():
                atomic_write_text(staging, staging.knowledge_dir / rel, text)
            if docs.modules_omitted or docs.symbols_omitted:
                result.warnings.append(
                    f"Page limits applied: {docs.modules_omitted} module(s) and {docs.symbols_omitted} "
                    "symbol(s) have no page (all remain in repository.json)."
                )
            result.timings_ms["knowledge_ms"] = _ms(t)

        # 5. HTML visualization (in staging) -------------------------------------
        if PART_VISUALIZATION in parts:
            say("Rendering graph.html")
            t = time.perf_counter()
            html = render_html(graph, VisualizationOptions(max_nodes=opts.max_viz_nodes))
            atomic_write_text(staging, staging.graph_html, html)
            result.timings_ms["visualization_ms"] = _ms(t)

        # 6. Metadata (in staging, last) -----------------------------------------
        outputs = set(parts)
        prev = result.previous
        if prev and prev.source_digest == graph.source_digest and prev.kitehut_version == KITEHUT_VERSION:
            outputs |= set(prev.outputs)  # same snapshot: earlier parts are still valid
        outputs = _copy_previous_outputs(
            staging_base, OutputLayout(root, base_dir=committed_base(root)[0]).base, outputs, parts, root
        )
        meta = KnowledgeMetadata(
            generated_at=utc_now_iso(),
            repository_name=graph.repository.name,
            repository_id=graph.repository.repository_id,
            generation_id=generation_id,
            file_count=len(graph.files),
            symbol_count=len(graph.symbols),
            relationship_count=len(graph.edges),
            unresolved_import_count=len(build.unresolved_imports),
            unresolved_call_count=len(build.unresolved_calls),
            source_digest=graph.source_digest,
            file_hashes={f.relative_path: f.content_hash for f in graph.files},
            generation_status=status,
            truncated=build.truncated,
            diagnostics=partial_errors[:20],
            outputs=sorted(outputs),
            exclude_dirs=sorted(opts.exclude_dirs),
            max_files=opts.max_files,
            timings_ms=dict(result.timings_ms),
        )
        atomic_write_text(staging, staging.metadata_file, metadata_to_json(meta))

        # 7. Validate the complete staged artifact set ---------------------------
        manifest = {
            "generator": GENERATED_MARKER,
            "manifest_version": 1,
            "generation_id": generation_id,
            "generated_at": meta.generated_at,
            "kitehut_version": KITEHUT_VERSION,
            "knowledge_schema_version": KNOWLEDGE_SCHEMA_VERSION,
            "graph_schema_version": meta.graph_schema_version,
            "source_digest": meta.source_digest,
            "generation_status": status,
            "outputs": sorted(outputs),
            "artifacts": {},
        }
        for entry in sorted(staging_base.rglob("*")):
            if entry.is_symlink() or not entry.is_file():
                continue
            manifest["artifacts"][entry.relative_to(staging_base).as_posix()] = sha256_file(entry)
        check = validate_artifacts(root, staging, manifest)
        if check.state != STATE_OK:
            errors = check.errors or [f"Missing staged artifact(s): {', '.join(check.missing)}"]
            return _failed(result, total_start, errors)

        # 8. Preflight top-level compatibility paths before committing ----------
        conflict = _preflight_compat_targets(layout, staging_base, result)
        if conflict is not None:
            result.timings_ms["total_ms"] = _ms(total_start)
            return result

        # 9. Commit: move staging to generations/<id>, mirror, then replace manifest.
        layout.safe_mkdir(layout.generations_dir)
        if gen_dir.exists() or gen_dir.is_symlink():
            return _failed(result, total_start, ["Generation directory already exists."])
        os.replace(str(staging_base), str(gen_dir))

        _mirror_generation(layout, gen_dir, result)

        manifest_text = json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        outcome = atomic_write_text(
            layout, layout.manifest_file, manifest_text, require_marker_to_overwrite=False
        )
        if outcome.status == "skipped_user_file":
            raise KiteHutError("Existing .kitehut/current.json is not a KiteHut manifest.")
        committed = True

        result.metadata = meta
        result.status = status
        result.ok = True
        result.timings_ms["total_ms"] = _ms(total_start)
        _cleanup_old_generations(layout, generation_id)
        return result
    finally:
        if not committed:
            _restore_top_level(layout, previous_base)
            if staging_base.exists() and not staging_base.is_symlink():
                remove_generated_tree(staging_base, root)
            if gen_dir.exists() and not gen_dir.is_symlink():
                remove_generated_tree(gen_dir, root)
            if staging_base.is_symlink():
                try:
                    staging_base.unlink()
                except OSError:
                    pass


def refresh(path, options: Optional[GenerationOptions] = None, *, force: bool = False) -> GenerationResult:
    """Regenerate knowledge after code changes, reusing the previously chosen parts.

    Requires an earlier ``analyze``.  Unless ``force`` is set, nothing is
    rewritten when the source is unchanged *and* the committed artifacts are
    valid.
    """
    from app.knowledge.store import check_freshness

    root = resolve_repository_root(path)
    layout = OutputLayout(root)
    meta = _read_previous(layout)
    if meta is None:
        # Raise the standard, clear "run analyze" error.
        base, _manifest, _error = committed_base(root)
        meta = read_metadata(OutputLayout(root, base_dir=base))
    base_opts = options or GenerationOptions()
    if not base_opts.exclude_dirs and meta.exclude_dirs:
        base_opts.exclude_dirs = tuple(meta.exclude_dirs)
    if base_opts.max_files == DEFAULT_MAX_FILES and meta.max_files != DEFAULT_MAX_FILES:
        base_opts.max_files = meta.max_files
    parts = tuple(p for p in ALL_PARTS if p in meta.outputs) or (PART_GRAPH,)
    base_opts.parts = parts if PART_GRAPH in parts else (PART_GRAPH, *parts)

    if not force:
        report = check_freshness(root)
        if report.is_fresh and not report.kitehut_version_mismatch:
            return GenerationResult(
                ok=True,
                status=meta.generation_status,
                root=root,
                output_dir=layout.base,
                metadata=meta,
                previous=meta,
                generation_id=meta.generation_id or None,
                up_to_date=True,
            )
    return generate(root, base_opts)
