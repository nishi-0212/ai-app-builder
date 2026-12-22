"""Tree-sitter parsers for JavaScript, TypeScript and TSX (JSX is part of the JavaScript grammar)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import PurePosixPath

import tree_sitter
import tree_sitter_javascript
import tree_sitter_typescript

GRAMMAR_FOR_SUFFIX = {
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".tsx": "tsx",
}


@lru_cache(maxsize=None)
def _language(grammar: str) -> tree_sitter.Language:
    if grammar == "javascript":
        return tree_sitter.Language(tree_sitter_javascript.language())
    if grammar == "typescript":
        return tree_sitter.Language(tree_sitter_typescript.language_typescript())
    return tree_sitter.Language(tree_sitter_typescript.language_tsx())


def grammar_for(path: str) -> str | None:
    return GRAMMAR_FOR_SUFFIX.get(PurePosixPath(path).suffix.lower())


def parse(path: str, source: bytes) -> tree_sitter.Tree | None:
    grammar = grammar_for(path)
    if grammar is None:
        return None
    # Parsers are cheap; a fresh one per call keeps this thread-safe.
    return tree_sitter.Parser(_language(grammar)).parse(source)


def first_error(tree: tree_sitter.Tree) -> tuple[int, str] | None:
    """(1-based line, description) of the first syntax error, or None."""
    if not tree.root_node.has_error:
        return None
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.is_error or node.is_missing:
            what = f"missing '{node.type}'" if node.is_missing else "unexpected syntax"
            return node.start_point[0] + 1, what
        if node.has_error:
            stack.extend(reversed(node.children))
    return 1, "syntax error"
