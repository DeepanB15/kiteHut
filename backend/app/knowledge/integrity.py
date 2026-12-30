"""Integrity validation of a committed ``.kitehut/`` artifact set.

Freshness must never be reported just because ``repository.json`` exists.  This
module checks the complete committed generation: metadata, manifest/generation
ID consistency, schema versions, graph deserialization, required Markdown pages,
offline HTML, and the manifest's per-artifact SHA-256 hashes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.code_graph.models import SUPPORTED_CODE_GRAPH_SCHEMA_VERSIONS
from app.code_graph.serialization import deserialize_graph_json
from app.knowledge.constants import (
    GENERATED_MARKER,
    KNOWLEDGE_SCHEMA_VERSION,
    PART_GRAPH,
    PART_KNOWLEDGE,
    PART_VISUALIZATION,
)
from app.knowledge.errors import KnowledgeNotFoundError
from app.knowledge.metadata import KnowledgeMetadata, read_metadata
from app.knowledge.safe_io import OutputLayout, sha256_file

STATE_OK = "ok"
STATE_MISSING = "missing"
STATE_INVALID = "invalid"


@dataclass
class ArtifactCheck:
    state: str = STATE_OK
    missing: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    metadata: Optional[KnowledgeMetadata] = None
    graph_files: int = 0

    @property
    def ok(self) -> bool:
        return self.state == STATE_OK

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "missing": list(self.missing),
            "errors": list(self.errors),
        }


def _safe_rel_parts(rel: str) -> Optional[List[str]]:
    if not isinstance(rel, str) or not rel:
        return None
    normalized = rel.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized.split("/")[0]:
        return None
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return parts


def _check_regular(base: Path, rel: str, check: ArtifactCheck) -> Optional[Path]:
    parts = _safe_rel_parts(rel)
    if parts is None:
        check.errors.append(f"Unsafe artifact path in manifest: {rel!r}")
        check.state = STATE_INVALID
        return None
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            check.errors.append(f"Artifact path contains a symbolic link: {rel}")
            check.state = STATE_INVALID
            return None
    if not current.exists():
        check.missing.append(rel)
        check.state = STATE_MISSING
        return None
    if not current.is_file():
        check.errors.append(f"Artifact is not a regular file: {rel}")
        check.state = STATE_INVALID
        return None
    try:
        base_real = base.resolve()
        target_real = current.resolve()
    except (OSError, RuntimeError) as exc:
        check.errors.append(f"Artifact cannot be resolved: {rel} ({exc})")
        check.state = STATE_INVALID
        return None
    if base_real not in target_real.parents:
        check.errors.append(f"Artifact escapes the committed generation: {rel}")
        check.state = STATE_INVALID
        return None
    return current


def validate_artifacts(
    root: Path,
    layout: OutputLayout,
    manifest: Optional[Dict[str, Any]],
) -> ArtifactCheck:
    """Validate the artifact set located at ``layout.base``.

    ``manifest`` is the parsed ``current.json`` for a committed generation, or
    ``None`` for the legacy top-level layout (no per-file hashes available).
    """
    check = ArtifactCheck()
    base = layout.base

    if not base.is_dir() or base.is_symlink():
        check.missing.append(".kitehut")
        check.state = STATE_MISSING
        return check

    # 1. Metadata -----------------------------------------------------------
    try:
        meta = read_metadata(layout)
        check.metadata = meta
    except KnowledgeNotFoundError as exc:
        if layout.metadata_file.exists() or layout.metadata_file.is_symlink():
            check.errors.append(str(exc))
            check.state = STATE_INVALID
        else:
            check.missing.append("metadata.json")
            check.state = STATE_MISSING
        return check

    # 2. Schema compatibility ----------------------------------------------
    if meta.knowledge_schema_version != KNOWLEDGE_SCHEMA_VERSION:
        check.errors.append(
            f"Unsupported knowledge schema version {meta.knowledge_schema_version} "
            f"(expected {KNOWLEDGE_SCHEMA_VERSION})."
        )
        check.state = STATE_INVALID
    if meta.graph_schema_version not in SUPPORTED_CODE_GRAPH_SCHEMA_VERSIONS:
        check.errors.append(
            f"Unsupported graph schema version {meta.graph_schema_version}."
        )
        check.state = STATE_INVALID

    # 3. Manifest / generation ID consistency ------------------------------
    if manifest is not None:
        gen_id = manifest.get("generation_id")
        if meta.generation_id and meta.generation_id != gen_id:
            check.errors.append(
                "Metadata generation_id does not match the committed manifest."
            )
            check.state = STATE_INVALID
        if manifest.get("knowledge_schema_version", KNOWLEDGE_SCHEMA_VERSION) != meta.knowledge_schema_version:
            check.errors.append("Manifest knowledge schema version does not match metadata.")
            check.state = STATE_INVALID
        if manifest.get("graph_schema_version", meta.graph_schema_version) != meta.graph_schema_version:
            check.errors.append("Manifest graph schema version does not match metadata.")
            check.state = STATE_INVALID
        if manifest.get("source_digest") and manifest["source_digest"] != meta.source_digest:
            check.errors.append("Manifest source fingerprint does not match metadata.")
            check.state = STATE_INVALID
        if manifest.get("generation_status") and manifest["generation_status"] != meta.generation_status:
            check.errors.append("Manifest generation status does not match metadata.")
            check.state = STATE_INVALID

        # Verify every committed artifact hash in the manifest.
        for rel, expected_hash in sorted(manifest.get("artifacts", {}).items()):
            target = _check_regular(base, rel, check)
            if target is None:
                continue
            try:
                actual = sha256_file(target)
            except OSError as exc:
                check.errors.append(f"Artifact could not be read: {rel} ({exc})")
                check.state = STATE_INVALID
                continue
            if actual != expected_hash:
                check.errors.append(
                    f"Artifact content does not match the committed manifest: {rel}"
                )
                check.state = STATE_INVALID

    # 4. Graph artifact -----------------------------------------------------
    graph_target = _check_regular(base, "graph/repository.json", check)
    if graph_target is not None:
        try:
            text = graph_target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            check.errors.append(f"Graph artifact is unreadable: {exc}")
            check.state = STATE_INVALID
        else:
            graph, validation = deserialize_graph_json(text)
            if graph is None:
                detail = "; ".join(d.message for d in validation.errors[:2])
                check.errors.append(f"Graph artifact is invalid: {detail}")
                check.state = STATE_INVALID
            else:
                check.graph_files = len(graph.files)
                if graph.source_digest != meta.source_digest:
                    check.errors.append(
                        "Graph source fingerprint does not match metadata."
                    )
                    check.state = STATE_INVALID
                if len(graph.files) != meta.file_count:
                    check.errors.append(
                        "Graph file count does not match metadata."
                    )
                    check.state = STATE_INVALID
                if graph.schema_version not in SUPPORTED_CODE_GRAPH_SCHEMA_VERSIONS:
                    check.errors.append(
                        f"Graph schema version {graph.schema_version} is not supported."
                    )
                    check.state = STATE_INVALID

    outputs = set(meta.outputs or [PART_GRAPH])
    missing_required = False

    # 5. Markdown pages -----------------------------------------------------
    if PART_KNOWLEDGE in outputs:
        for rel in ("knowledge/INDEX.md", "knowledge/architecture.md"):
            target = _check_regular(base, rel, check)
            if target is None:
                continue
            try:
                text = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                check.errors.append(f"Knowledge page is unreadable: {rel} ({exc})")
                check.state = STATE_INVALID
                continue
            if GENERATED_MARKER not in text:
                check.errors.append(f"Knowledge page is missing the generated marker: {rel}")
                check.state = STATE_INVALID
        # Required page directories must be consistent with the graph.
        modules_dir = base / "knowledge" / "modules"
        symbols_dir = base / "knowledge" / "symbols"
        for directory, label in ((modules_dir, "modules"), (symbols_dir, "symbols")):
            if directory.is_symlink():
                check.errors.append(f"Knowledge {label} directory is a symbolic link.")
                check.state = STATE_INVALID
                continue
            if directory.exists() and not directory.is_dir():
                check.errors.append(f"Knowledge {label} path is not a directory.")
                check.state = STATE_INVALID
        if manifest is None and check.graph_files > 0:
            # Legacy layout has no manifest hashes; check at least one page.
            if not modules_dir.is_dir() or not any(modules_dir.glob("*.md")):
                check.missing.append("knowledge/modules/*.md")
                check.state = STATE_MISSING
                missing_required = True
        if missing_required:
            check.state = STATE_MISSING

    # 6. Offline visualization ---------------------------------------------
    if PART_VISUALIZATION in outputs:
        html_target = _check_regular(base, "visualization/graph.html", check)
        if html_target is not None:
            try:
                html = html_target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                check.errors.append(f"Visualization is unreadable: {exc}")
                check.state = STATE_INVALID
            else:
                if "Content-Security-Policy" not in html or GENERATED_MARKER not in html:
                    check.errors.append(
                        "Offline visualization is missing required safety markers."
                    )
                    check.state = STATE_INVALID

    # Invalid wins over missing; missing wins over "ok".
    if check.state == STATE_INVALID or check.errors:
        check.state = STATE_INVALID
    elif check.missing:
        check.state = STATE_MISSING
    else:
        check.state = STATE_OK
    return check
