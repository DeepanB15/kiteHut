"""Safe filesystem primitives for the ``.kitehut/`` output folder.

Guarantees
----------
* Source files are never written: every write target must resolve *inside*
  ``<repo>/.kitehut``.
* ``.kitehut`` and every directory below it must be a real directory, never a
  symlink, so a hostile checkout cannot redirect output elsewhere.
* Writes are atomic (temporary file in the same directory, fsync, replace).
* An existing file is only overwritten or pruned when it carries the KiteHut
  generated marker; anything else is reported and left untouched.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

from app.knowledge.constants import (
    GENERATED_MARKER,
    MARKER_SCAN_BYTES,
    OUTPUT_DIR_NAME,
)
from app.knowledge.errors import KiteHutError, RepositoryPathError, UnsafeOutputError

PathLike = Union[str, "os.PathLike[str]"]

#: Name of the manifest that marks the committed generation.
MANIFEST_FILE_NAME = "current.json"
GENERATIONS_DIR_NAME = ".generations"
STAGING_DIR_NAME = ".staging"
_GENERATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def resolve_repository_root(path: PathLike) -> Path:
    """Validate ``path`` and return its resolved absolute directory."""
    if path is None or str(path).strip() == "":
        raise RepositoryPathError("Repository path must not be empty.")
    try:
        candidate = Path(path).expanduser()
        if not candidate.exists():
            raise RepositoryPathError(f"Repository path does not exist: {path}")
        if not candidate.is_dir():
            raise RepositoryPathError(f"Repository path is not a directory: {path}")
        return candidate.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise RepositoryPathError(f"Repository path is not usable: {path} ({exc})") from exc


def is_generated_file(path: Path) -> bool:
    """True when ``path`` is a regular file carrying the KiteHut marker."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as handle:
            head = handle.read(MARKER_SCAN_BYTES)
        return GENERATED_MARKER.encode("utf-8") in head
    except OSError:
        return False


@dataclass(frozen=True)
class OutputLayout:
    """Well-known locations inside ``<repo>/.kitehut``.

    ``base_dir`` lets callers address a staging directory or a committed
    generation directory with the same safe-write helpers.  When it is omitted
    the legacy top-level ``.kitehut`` directory is used.
    """

    root: Path
    base_dir: Optional[Path] = None

    @property
    def base(self) -> Path:
        return self.base_dir if self.base_dir is not None else self.root / OUTPUT_DIR_NAME

    @property
    def manifest_file(self) -> Path:
        return self.root / OUTPUT_DIR_NAME / MANIFEST_FILE_NAME

    @property
    def generations_dir(self) -> Path:
        return self.root / OUTPUT_DIR_NAME / GENERATIONS_DIR_NAME

    @property
    def staging_dir(self) -> Path:
        return self.root / OUTPUT_DIR_NAME / STAGING_DIR_NAME

    @property
    def graph_dir(self) -> Path:
        return self.base / "graph"

    @property
    def graph_file(self) -> Path:
        return self.graph_dir / "repository.json"

    @property
    def knowledge_dir(self) -> Path:
        return self.base / "knowledge"

    @property
    def index_file(self) -> Path:
        return self.knowledge_dir / "INDEX.md"

    @property
    def architecture_file(self) -> Path:
        return self.knowledge_dir / "architecture.md"

    @property
    def modules_dir(self) -> Path:
        return self.knowledge_dir / "modules"

    @property
    def symbols_dir(self) -> Path:
        return self.knowledge_dir / "symbols"

    @property
    def visualization_dir(self) -> Path:
        return self.base / "visualization"

    @property
    def graph_html(self) -> Path:
        return self.visualization_dir / "graph.html"

    @property
    def metadata_file(self) -> Path:
        return self.base / "metadata.json"

    def prepare(self) -> None:
        """Create ``.kitehut/`` if needed, refusing symlinks and escapes."""
        base = self.base
        if base.is_symlink():
            raise UnsafeOutputError(
                f"Refusing to write: '{OUTPUT_DIR_NAME}' is a symbolic link."
            )
        if base.exists() and not base.is_dir():
            raise UnsafeOutputError(
                f"Refusing to write: '{OUTPUT_DIR_NAME}' exists and is not a directory."
            )
        try:
            base.mkdir(exist_ok=True)
            resolved_base = base.resolve()
            root_real = self.root.resolve()
            if resolved_base != root_real and root_real not in resolved_base.parents:
                raise UnsafeOutputError(
                    f"Refusing to write: '{OUTPUT_DIR_NAME}' resolves outside the repository."
                )
        except OSError as exc:
            raise UnsafeOutputError(
                f"Cannot create '{OUTPUT_DIR_NAME}' in the repository: {exc}"
            ) from exc

    def safe_mkdir(self, directory: Path) -> Path:
        """Create ``directory`` inside ``.kitehut`` one component at a time.

        Every component is checked for symlinks before and after creation, so
        a hostile checkout cannot redirect a nested output directory (e.g.
        ``graph/``) outside the repository.
        """
        try:
            relative = directory.relative_to(self.base)
        except ValueError:
            raise UnsafeOutputError(
                f"Refusing to create a directory outside '{OUTPUT_DIR_NAME}': {directory}"
            ) from None
        if ".." in relative.parts:
            raise UnsafeOutputError(f"Refusing path traversal: {directory}")
        current = self.base
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise UnsafeOutputError(
                    f"Refusing to write through a symbolic link: {current}"
                )
            try:
                current.mkdir(exist_ok=True)
            except OSError as exc:
                raise UnsafeOutputError(
                    f"Cannot create output directory {current}: {exc}"
                ) from exc
            if current.is_symlink():
                raise UnsafeOutputError(
                    f"Refusing to write through a symbolic link: {current}"
                )
        return directory

    def safe_target(self, target: Path) -> Path:
        """Return ``target`` if it is a safe write location, else raise.

        ``target`` must be lexically inside ``.kitehut`` and no existing path
        component between ``.kitehut`` and the file may be a symlink.
        """
        base = self.base
        try:
            relative = target.relative_to(base)
        except ValueError:
            raise UnsafeOutputError(
                f"Refusing to write outside '{OUTPUT_DIR_NAME}': {target}"
            ) from None
        if ".." in relative.parts:
            raise UnsafeOutputError(f"Refusing path traversal: {target}")
        current = base
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise UnsafeOutputError(
                    f"Refusing to write through a symbolic link: {current}"
                )
        if target.exists() and target.is_dir():
            raise UnsafeOutputError(f"Refusing to overwrite a directory: {target}")
        base_real = base.resolve()
        parent_real = target.parent.resolve() if target.parent.exists() else None
        if parent_real is not None and base_real != parent_real and base_real not in parent_real.parents:
            raise UnsafeOutputError(f"Refusing to write outside '{OUTPUT_DIR_NAME}': {target}")
        return target


@dataclass
class WriteOutcome:
    """Result of one guarded write."""

    path: Path
    status: str  # "written" | "unchanged" | "skipped_user_file"
    detail: Optional[str] = None


def atomic_write_text(
    layout: OutputLayout,
    target: Path,
    text: str,
    *,
    require_marker_to_overwrite: bool = True,
) -> WriteOutcome:
    """Atomically write ``text`` to ``target`` inside ``.kitehut``.

    * Identical existing content is left alone (``unchanged``) so refreshes
      do not churn mtimes.
    * An existing file without the generated marker is never replaced
      (``skipped_user_file``) unless ``require_marker_to_overwrite`` is False.
    """
    layout.safe_target(target)
    if target.exists():
        try:
            if target.read_text(encoding="utf-8") == text:
                return WriteOutcome(target, "unchanged")
        except (OSError, UnicodeDecodeError):
            pass
        if require_marker_to_overwrite and not is_generated_file(target):
            return WriteOutcome(
                target,
                "skipped_user_file",
                "existing file was not generated by KiteHut; left untouched",
            )

    tmp_name: Optional[str] = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        layout.safe_target(target)  # re-check after creating parents
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=".kh-", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, str(target))
        tmp_name = None
        return WriteOutcome(target, "written")
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def sha256_file(path: Path) -> str:
    """Return the lowercase SHA-256 hex digest of a file's raw bytes."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid_generation_id(value: object) -> bool:
    return isinstance(value, str) and bool(_GENERATION_ID_RE.fullmatch(value))


def read_manifest(root: Path) -> Tuple[str, Optional[dict], Optional[str]]:
    """Read ``.kitehut/current.json``.

    Returns ``(status, manifest, message)`` where status is ``"absent"``
    (legacy layout without a manifest), ``"ok"`` or ``"invalid"``.
    """
    base = Path(root) / OUTPUT_DIR_NAME
    path = base / MANIFEST_FILE_NAME
    if path.is_symlink():
        return "invalid", None, ".kitehut/current.json is a symbolic link."
    if not path.exists():
        return "absent", None, None
    if not path.is_file():
        return "invalid", None, ".kitehut/current.json is not a regular file."
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return "invalid", None, f"Manifest is unreadable or invalid JSON ({exc.__class__.__name__})."
    if not isinstance(data, dict):
        return "invalid", None, "Manifest must be a JSON object."
    generation_id = data.get("generation_id")
    if not valid_generation_id(generation_id):
        return "invalid", None, "Manifest generation_id is missing or invalid."
    artifacts = data.get("artifacts")
    if not isinstance(artifacts, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in artifacts.items()
    ):
        return "invalid", None, "Manifest artifacts map is missing or invalid."
    generation_dir = base / GENERATIONS_DIR_NAME / generation_id
    if generation_dir.is_symlink():
        return "invalid", None, "Committed generation directory is a symbolic link."
    if not generation_dir.is_dir():
        return "invalid", None, "Manifest points to a missing generation directory."
    try:
        base_real = base.resolve()
        gen_real = generation_dir.resolve()
    except (OSError, RuntimeError) as exc:
        return "invalid", None, f"Committed generation directory cannot be resolved ({exc})."
    if base_real not in gen_real.parents:
        return "invalid", None, "Committed generation directory escapes .kitehut."
    return "ok", data, None


def committed_base(root: Path) -> Tuple[Path, Optional[dict], Optional[str]]:
    """Return the directory containing the committed artifact set.

    With a valid manifest this is the committed generation directory; without
    a manifest it falls back to the top-level ``.kitehut`` (legacy layout).
    On an invalid manifest it returns the top-level directory and the error.
    """
    base = Path(root) / OUTPUT_DIR_NAME
    status, manifest, message = read_manifest(root)
    if status == "ok":
        return base / GENERATIONS_DIR_NAME / manifest["generation_id"], manifest, None
    if status == "invalid":
        return base, None, message
    return base, None, None


def remove_generated_tree(path: Path, root: Path) -> None:
    """Delete a generated staging/generation directory, never following links."""
    try:
        path_resolved = path.resolve()
        root_resolved = Path(root).resolve()
    except (OSError, RuntimeError):
        return
    base = (root_resolved / OUTPUT_DIR_NAME).resolve()
    if base not in path_resolved.parents and path_resolved != base:
        return
    if path.is_symlink() or not path.is_dir():
        return
    shutil.rmtree(path, ignore_errors=True)


def prune_stale_generated(
    layout: OutputLayout, directory: Path, keep: set[str]
) -> List[Path]:
    """Delete generated ``*.md`` pages in ``directory`` that are not in ``keep``.

    Only regular files that carry the KiteHut marker are removed; user files
    and symlinks are never deleted.  Returns the removed paths.
    """
    removed: List[Path] = []
    if not directory.is_dir() or directory.is_symlink():
        return removed
    layout.safe_target(directory / "placeholder.md")
    for entry in sorted(directory.iterdir()):
        if entry.name in keep or entry.suffix != ".md":
            continue
        if is_generated_file(entry):
            try:
                entry.unlink()
                removed.append(entry)
            except OSError:
                continue
    return removed
