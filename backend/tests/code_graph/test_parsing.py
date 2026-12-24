"""Shared AST parsing owner: one parse per file, cache reuse, error handling."""

from __future__ import annotations

import ast
import hashlib

import pytest

from app.code_graph.builder import CodeGraphBuilder
from app.code_graph.models import EdgeKind, SourceFile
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


def _extract_with_owner(files, owner):
    extractor = PythonASTExtractor()
    declarations = []
    for sf in files:
        declarations.extend(extractor.extract(sf, owner=owner))
    result = RelationshipExtractor().extract(
        source_files=files,
        declarations=declarations,
        repository_id="test-repo",
        owner=owner,
    )
    return declarations, result


def test_parse_once_per_file_across_extractors() -> None:
    files = [
        _sf(
            "pkg/base.py",
            "class Base:\n    def helper(self):\n        return 1\n",
        ),
        _sf(
            "pkg/child.py",
            "from pkg.base import Base\n\n"
            "class Child(Base):\n"
            "    def run(self):\n"
            "        return self.helper()\n",
        ),
        _sf("pkg/util.py", "def work():\n    return 2\n"),
    ]
    owner = ParsingOwner()

    declarations, result = _extract_with_owner(files, owner)

    assert owner.parse_count == len(files)
    assert declarations
    kinds = {edge.kind for edge in result.edges}
    assert EdgeKind.INHERITS in kinds
    assert EdgeKind.CALLS in kinds


def test_parse_returns_cached_record_for_same_path_and_hash() -> None:
    owner = ParsingOwner()
    sf = _sf("pkg/mod.py", "def work():\n    return 1\n")

    first = owner.parse(sf)
    second = owner.parse(_sf("pkg/mod.py", "def work():\n    return 1\n"))

    assert first is second
    assert owner.parse_count == 1


def test_changed_content_reparses_same_path() -> None:
    owner = ParsingOwner()
    first = owner.parse(_sf("pkg/mod.py", "def work():\n    return 1\n"))
    second = owner.parse(_sf("pkg/mod.py", "def work():\n    return 2\n"))

    assert owner.parse_count == 2
    assert first.content_hash != second.content_hash
    assert owner.get("pkg/mod.py") is second


def test_syntax_error_is_recorded_and_extractor_preserves_behavior() -> None:
    owner = ParsingOwner()
    sf = _sf("pkg/broken.py", "def broken(:\n")

    parsed = owner.parse(sf)

    assert parsed.has_syntax_error
    assert parsed.tree is None
    assert parsed.error_line is not None
    with pytest.raises(SyntaxError) as excinfo:
        PythonASTExtractor().extract(sf, owner=owner)
    assert "Syntax error in pkg/broken.py" in str(excinfo.value)
    assert "line" in str(excinfo.value)
    assert owner.parse_count == 1


def test_extract_batch_reports_syntax_error_without_aborting() -> None:
    files = [
        _sf("pkg/broken.py", "def broken(:\n"),
        _sf("pkg/ok.py", "def work():\n    return 1\n"),
    ]
    batches = PythonASTExtractor.extract_batch(files)

    broken = batches[0]
    assert broken[1] == []
    assert [d.code for d in broken[2]] == ["syntax_error"]
    assert set(batches[1][1][i].name for i in range(len(batches[1][1]))) == {
        "pkg/ok",
        "work",
    }
    assert batches[1][2] == []


def test_relationship_extraction_reuses_syntax_error_from_owner() -> None:
    owner = ParsingOwner()
    files = [_sf("pkg/broken.py", "class Broken(:\n")]
    extractor = PythonASTExtractor()
    declarations = []
    for sf in files:
        try:
            declarations.extend(extractor.extract(sf, owner=owner))
        except SyntaxError:
            pass

    result = RelationshipExtractor().extract(
        source_files=files,
        declarations=declarations,
        repository_id="test-repo",
        owner=owner,
    )

    assert owner.parse_count == 1
    assert any(d.code == "syntax_error" for d in result.diagnostics)


def test_builder_parses_each_python_file_once(tmp_path, monkeypatch) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "base.py").write_text(
        "class Base:\n    def helper(self):\n        return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "child.py").write_text(
        "from pkg.base import Base\n\n"
        "class Child(Base):\n"
        "    def run(self):\n"
        "        return self.helper()\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        "from pkg.child import Child\n\n"
        "def main():\n"
        "    return Child()\n",
        encoding="utf-8",
    )

    calls = {"count": 0}
    original = ast.parse

    def counting_parse(*args, **kwargs):
        calls["count"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr("app.code_graph.parsing.ast.parse", counting_parse)
    result = CodeGraphBuilder(tmp_path).build()

    assert result.graph is not None
    assert calls["count"] == 4  # pkg/__init__.py, pkg/base.py, pkg/child.py, app.py
