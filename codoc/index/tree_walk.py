"""The two identity hashes of a chunk, from one tree-sitter walk: ``fingerprint`` (its tokens, whitespace
and comments dropped: its content wherever it sits) and ``types_hash`` (its node types: its shape whatever
its names)."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True)
class WalkResult:
    fingerprint: str   # hex SHA-256
    types_hash: str    # hex SHA-256


_COMMENT_TYPES = frozenset({
    "comment", "block_comment", "line_comment",
    "string_comment", "documentation_comment",
})

_IDENTIFIER_LIKE = frozenset({
    "identifier", "string", "integer", "float", "comment",
    "string_content", "escape_sequence",
    "type_identifier", "field_identifier",
})


def walk(source: str, adapter) -> WalkResult:
    tokens: list[str] = []
    types: list[str] = []
    try:
        tree = adapter.parse(source)
        _walk_tree(tree.root_node, frozenset(adapter.comment_node_kinds) | _COMMENT_TYPES,
                   source.encode("utf-8"), tokens, types)
    except Exception:
        tokens = source.split()
        types = []
    return WalkResult(
        fingerprint=hashlib.sha256(" ".join(tokens).encode()).hexdigest(),
        types_hash=hashlib.sha256(" ".join(types).encode()).hexdigest(),
    )


def _walk_tree(node, comment_kinds: frozenset[str], source_bytes: bytes, tokens: list[str],
               types: list[str]) -> None:
    if node.type in comment_kinds:
        return
    if node.child_count == 0:
        text = source_bytes[node.start_byte:node.end_byte].decode("utf-8", errors="replace").strip()
        if text:
            tokens.append(text)
        types.append(node.type if node.type not in _IDENTIFIER_LIKE else f"<{node.type}>")
    else:
        types.append(f"({node.type}")
        for child in node.children:
            _walk_tree(child, comment_kinds, source_bytes, tokens, types)
        types.append(")")
