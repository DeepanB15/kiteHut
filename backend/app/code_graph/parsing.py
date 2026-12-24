"""Shared AST parsing owner for the Code Graph.

The parser is scoped to one graph build: a fresh :class:`ParsingOwner` is
created per build and caches parsed trees by ``(relative_path, content_hash)``.
Symbol extraction, import extraction, call extraction and inheritance
extraction all reuse the cached tree, so every source file is parsed at most
once per build.  There is no global mutable cache.

Syntax errors are stored on the parsed record instead of being raised from
:meth:`ParsingOwner.parse`; callers that expect a ``SyntaxError`` (the symbol
extractor) re-raise it in the established format, and callers that produce
diagnostics read the stored fields.
"""

from __future__ import annotations

import ast
import hashlib
from typing import Optional, Tuple

from app.code_graph.models import SourceFile


class ParsedSource:
    """A parsed Python source file and its metadata."""

    __slots__ = (
        "relative_path",
        "tree",
        "source",
        "raw_bytes",
        "content_hash",
        "has_syntax_error",
        "error_message",
        "error_line",
        "error_offset",
        "error_text",
        "error_origin",
    )

    def __init__(
        self,
        relative_path: str,
        tree: Optional[ast.AST],
        source: str,
        raw_bytes: bytes,
        content_hash: str,
        has_syntax_error: bool = False,
        error_message: Optional[str] = None,
        error_line: Optional[int] = None,
        error_offset: Optional[int] = None,
        error_text: Optional[str] = None,
        error_origin: Optional[SyntaxError] = None,
    ) -> None:
        self.relative_path = relative_path
        self.tree = tree
        self.source = source
        self.raw_bytes = raw_bytes
        self.content_hash = content_hash
        self.has_syntax_error = has_syntax_error
        self.error_message = error_message
        self.error_line = error_line
        self.error_offset = error_offset
        self.error_text = error_text
        self.error_origin = error_origin

    def syntax_error(self) -> SyntaxError:
        """Return the path-prefixed ``SyntaxError`` for a failed parse.

        The message and ``(filename, lineno, offset, text)`` tuple match the
        format the symbol extractor has always raised, so existing callers and
        diagnostics keep their behaviour.
        """
        message = (
            f"Syntax error in {self.relative_path}: {self.error_message} "
            f"(line {self.error_line}, offset {self.error_offset})"
        )
        return SyntaxError(
            message,
            (
                self.relative_path,
                self.error_line,
                self.error_offset,
                self.error_text,
            ),
        )


class ParsingOwner:
    """Per-build cache of parsed source files."""

    def __init__(self) -> None:
        self._cache: dict[str, Tuple[str, ParsedSource]] = {}
        #: Number of actual ``ast.parse`` calls performed by this owner.
        self.parse_count = 0

    def parse(self, source_file: SourceFile) -> ParsedSource:
        """Parse ``source_file`` once and return the cached record afterwards."""
        if not isinstance(source_file, SourceFile):
            raise TypeError("parse expects a SourceFile instance.")

        text = (
            source_file.content
            if isinstance(source_file.content, str)
            else source_file.content.decode("utf-8")
        )
        raw = text.encode("utf-8")
        content_hash = hashlib.sha256(raw).hexdigest()
        path = str(source_file.relative_path)

        cached = self._cache.get(path)
        if cached is not None and cached[0] == content_hash:
            return cached[1]

        self.parse_count += 1
        tree: Optional[ast.AST] = None
        has_error = False
        error_message = None
        error_line = None
        error_offset = None
        error_text = None
        error_origin = None
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as exc:
            has_error = True
            error_message = exc.msg
            error_line = exc.lineno
            error_offset = exc.offset
            error_text = exc.text
            error_origin = exc
            tree = None

        parsed = ParsedSource(
            relative_path=path,
            tree=tree,
            source=text,
            raw_bytes=raw,
            content_hash=content_hash,
            has_syntax_error=has_error,
            error_message=error_message,
            error_line=error_line,
            error_offset=error_offset,
            error_text=error_text,
            error_origin=error_origin,
        )
        self._cache[path] = (content_hash, parsed)
        return parsed

    def get(self, relative_path: str) -> Optional[ParsedSource]:
        """Return the cached record for ``relative_path``, if parsed already."""
        cached = self._cache.get(relative_path)
        return cached[1] if cached is not None else None


__all__ = ["ParsedSource", "ParsingOwner"]
