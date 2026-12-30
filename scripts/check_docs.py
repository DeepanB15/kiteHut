#!/usr/bin/env python3
"""Lightweight documentation consistency check (stdlib only, no network).

Checks:
- README clone URL is the canonical KiteHut URL, and no stale clone URL remains in docs.
- Package version agrees between backend/pyproject.toml and backend/app/__init__.py.
- README status and CHANGELOG mention that version.
- CHANGELOG.md exists.
- Relative Markdown links in active documentation resolve to existing files.

Usage: python scripts/check_docs.py
Exit code 0 = all checks passed; 1 = at least one problem.
"""
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
CANONICAL_CLONE = "https://github.com/DeepanB15/kiteHut.git"
STALE_CLONE = "kiteHut-v1.git"
SKIP_DIRS = {".git", ".venv", "node_modules", "dist", "__pycache__", ".pytest_cache"}
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def fail(errors: list[str], message: str) -> None:
    errors.append(message)


def docs_files() -> list[Path]:
    files = []
    for path in ROOT.rglob("*.md"):
        if any(part in SKIP_DIRS or part.startswith(".venv") for part in path.parts):
            continue
        files.append(path)
    return sorted(files)


def check_links(errors: list[str]) -> None:
    for path in docs_files():
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        in_fence = False
        for lineno, line in enumerate(lines, 1):
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for raw in LINK_RE.findall(line):
                target = raw.strip()
                if target.startswith("<") and ">" in target:
                    target = target[1:target.index(">")]
                else:
                    target = target.split()[0] if target.split() else target
                if not target or target.startswith(("#", "http://", "https://", "mailto:", "tel:")):
                    continue
                target = unquote(target.split("#", 1)[0])
                if not target:
                    continue
                resolved = (path.parent / target).resolve()
                if not resolved.exists():
                    rel = path.relative_to(ROOT).as_posix()
                    fail(errors, f"{rel}:{lineno}: broken link -> {raw}")


def main() -> int:
    errors: list[str] = []

    readme = ROOT / "README.md"
    readme_text = readme.read_text(encoding="utf-8", errors="replace") if readme.exists() else ""
    if CANONICAL_CLONE not in readme_text:
        fail(errors, f"README.md: missing canonical clone URL {CANONICAL_CLONE}")

    for path in docs_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        if STALE_CLONE in text and path.name != "CHANGELOG.md":
            fail(errors, f"{path.relative_to(ROOT).as_posix()}: contains stale clone URL {STALE_CLONE}")

    pyproject = ROOT / "backend" / "pyproject.toml"
    if not pyproject.exists():
        fail(errors, "backend/pyproject.toml: missing")
        version = None
    else:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        version = data.get("project", {}).get("version")
        if not version:
            fail(errors, "backend/pyproject.toml: project.version missing")

    init = ROOT / "backend" / "app" / "__init__.py"
    init_version = None
    if init.exists():
        match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', init.read_text(encoding="utf-8"))
        init_version = match.group(1) if match else None
    if init_version is None:
        fail(errors, "backend/app/__init__.py: __version__ missing")
    if version and init_version and version != init_version:
        fail(errors, f"version mismatch: pyproject={version} app={init_version}")

    changelog = ROOT / "CHANGELOG.md"
    if not changelog.exists():
        fail(errors, "CHANGELOG.md: missing")
    elif version:
        text = changelog.read_text(encoding="utf-8", errors="replace")
        if not re.search(rf"^##\s+{re.escape(version)}\b", text, flags=re.MULTILINE):
            fail(errors, f"CHANGELOG.md: no '## {version}' section")
        if f"v{version}" not in readme_text:
            fail(errors, f"README.md: version v{version} not mentioned")

    check_links(errors)

    if errors:
        print("Documentation check FAILED:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(f"Documentation check passed (version {version}, {len(docs_files())} Markdown files scanned).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
