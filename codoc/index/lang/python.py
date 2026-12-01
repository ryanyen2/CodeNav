"""Python adapter."""
from __future__ import annotations

import tree_sitter as ts

from codoc.index.lang.base import Chunk, SymbolRef, module_chunks_merged, node_text, parser

_DEFINITIONS = {"function_definition", "class_definition", "decorated_definition"}
_NAMED = {"identifier", "dotted_name", "attribute"}


def _node_name(node: ts.Node) -> str | None:
    for child in node.children:
        if child.type == "identifier":
            return node_text(child)
    return None


def _is_overload(decorated: ts.Node) -> bool:
    """An ``@overload`` stub; the implementation that follows under the same name is the chunk."""
    return any(d.type == "decorator" and node_text(d).lstrip("@").strip().rsplit(".", 1)[-1] == "overload"
               for d in decorated.children)


def _module_assignment_name(node: ts.Node) -> str | None:
    """NAME of a public single-identifier ``NAME = value`` statement, else None."""
    if node.type != "expression_statement":
        return None
    for child in node.children:
        if child.type == "assignment":
            targets = [c for c in child.children if c.type not in {"=", "type"}]
            if not targets:
                return None
            lhs = targets[0]
            if lhs.type == "identifier":
                name = node_text(lhs)
                if name and not name.startswith("_"):
                    return name
    return None


def _extract_chunks_recursive(node: ts.Node, source_bytes: bytes, file: str, prefix: str,
                              chunks: list[Chunk]) -> None:
    """Chunks for the definitions among ``node``'s children (methods and nested classes inside a class); at
    module scope, public assignments too, and one ``__module__`` chunk spanning the other statements."""
    at_module = prefix == ""
    module_start: int | None = None
    module_end: int | None = None

    def emit(name: str, start: int, end: int) -> None:
        chunks.append(Chunk(f"{file}::{name}", file, start, end,
                            source_bytes[start:end].decode("utf-8", errors="replace")))

    for child in node.children:
        if child.type in _DEFINITIONS:
            def_node = child
            if child.type == "decorated_definition":
                def_node = next((c for c in child.children if c.type in {"function_definition", "class_definition"}),
                                None)
                if def_node is None or _is_overload(child):
                    continue
            name = _node_name(def_node)
            if name is None:
                continue
            qualified = f"{prefix}.{name}" if prefix else name
            emit(qualified, child.start_byte, child.end_byte)
            if def_node.type == "class_definition":
                body = next((c for c in def_node.children if c.type == "block"), None)
                if body is not None:
                    _extract_chunks_recursive(body, source_bytes, file, qualified, chunks)
        elif at_module and child.type not in {"comment", "newline", ""}:
            # A public assignment is its own chunk, so a feature can bind to it.
            name = _module_assignment_name(child)
            if name:
                emit(name, child.start_byte, child.end_byte)
            else:
                module_start = child.start_byte if module_start is None else module_start
                module_end = child.end_byte
    if module_start is not None:
        emit("__module__", module_start, module_end)


class PythonAdapter:
    def extract_chunks(self, file: str, source: str) -> list[Chunk]:
        source_bytes = source.encode("utf-8")
        chunks: list[Chunk] = []
        _extract_chunks_recursive(self.parse(source).root_node, source_bytes, file, "", chunks)
        return module_chunks_merged(chunks, source_bytes, file)

    @property
    def comment_node_kinds(self) -> set[str]:  # type: ignore[override]
        return {"comment"}

    def references_in_chunk(self, chunk_source: str) -> list[SymbolRef]:
        refs: list[SymbolRef] = []

        def walk(node: ts.Node) -> None:
            if node.type == "import_statement":
                for child in node.children:
                    if child.type == "dotted_name":
                        refs.append(SymbolRef(node_text(child), "import"))
                    elif child.type == "aliased_import":       # import x as y: the original name
                        orig = next((c for c in child.children if c.type == "dotted_name"), None)
                        if orig:
                            refs.append(SymbolRef(node_text(orig), "import"))
                return
            if node.type == "import_from_statement":
                module_node = next((c for c in node.children if c.type in {"dotted_name", "relative_import"}), None)
                module_name = node_text(module_node) if module_node is not None else ""

                def qualified(n: ts.Node) -> str:
                    return f"{module_name}.{node_text(n)}" if module_name.strip(".") else node_text(n)

                for child in node.children:
                    if child.type == "dotted_name" and child is not module_node:
                        refs.append(SymbolRef(qualified(child), "import"))
                    elif child.type == "aliased_import":
                        orig = next((c for c in child.children if c.type == "dotted_name"), None)
                        if orig:
                            refs.append(SymbolRef(qualified(orig), "import"))
                    elif child.type == "wildcard_import":
                        refs.append(SymbolRef(f"{module_name}.*", "import"))
                return
            if node.type == "call":
                if node.children:
                    refs.append(SymbolRef(node_text(node.children[0]), "call"))
                for child in node.children[1:]:
                    walk(child)
                return
            if node.type == "class_definition":
                arg_list = next((c for c in node.children if c.type == "argument_list"), None)
                if arg_list is not None:
                    refs.extend(SymbolRef(node_text(c), "inherit") for c in arg_list.children if c.type in _NAMED)
            elif node.type == "type":
                refs.extend(SymbolRef(node_text(c), "type_ref") for c in node.children if c.type in _NAMED)
                return
            for child in node.children:
                walk(child)

        walk(self.parse(chunk_source).root_node)
        return refs

    def parse(self, source: str):
        return parser("python").parse(source.encode("utf-8"))
