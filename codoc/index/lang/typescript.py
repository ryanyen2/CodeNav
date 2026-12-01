"""TypeScript adapter."""
from __future__ import annotations

import tree_sitter as ts

from codoc.index.lang.base import Chunk, SymbolRef, module_chunks_merged, node_text, parser

_DECLARATIONS = {"function_declaration", "class_declaration", "interface_declaration", "type_alias_declaration"}
_VARIABLES = {"lexical_declaration", "variable_declaration"}


def _node_identifier(node: ts.Node) -> str | None:
    """The name of a declaration node; a ``#private`` member's name keeps its ``#``."""
    for child in node.children:
        if child.type in {"identifier", "type_identifier", "property_identifier", "private_property_identifier"}:
            return node_text(child)
    return None


def _is_arrow_function_declarator(decl_node: ts.Node) -> tuple[bool, str | None]:
    """Whether a variable_declarator holds an arrow function, and its name."""
    name: str | None = None
    has_arrow = False
    for child in decl_node.children:
        if child.type == "identifier":
            name = node_text(child)
        elif child.type == "arrow_function":
            has_arrow = True
    return has_arrow, name


def _simple_declarator_name(decl_node: ts.Node) -> str | None:
    """NAME of a public ``const NAME = value`` (no destructuring), else None."""
    for child in decl_node.children:
        if child.type == "identifier":
            name = node_text(child)
            if name and not name.startswith("_"):
                return name
        elif child.type in {"object_pattern", "array_pattern"}:
            return None
    return None


def _unwrap_export(node: ts.Node) -> ts.Node:
    """The declaration an export_statement wraps, else ``node``."""
    if node.type == "export_statement":
        for child in node.children:
            if child.type in _DECLARATIONS | _VARIABLES:
                return child
    return node


def _extract_chunks_recursive(node: ts.Node, source_bytes: bytes, file: str, prefix: str, chunks: list[Chunk],
                              is_module_scope: bool = True) -> None:
    """Chunks for the declarations among ``node``'s children (methods inside a class body); at module scope,
    arrow functions and public consts too, and one ``__module__`` chunk spanning the other statements."""
    module_start: int | None = None
    module_end: int | None = None

    def emit(name: str, start: int, end: int) -> None:
        chunks.append(Chunk(f"{file}::{name}", file, start, end,
                            source_bytes[start:end].decode("utf-8", errors="replace")))

    def qualify(name: str) -> str:
        return f"{prefix}.{name}" if prefix else name

    for child in node.children:
        inner = _unwrap_export(child)
        if inner.type in _DECLARATIONS:
            name = _node_identifier(inner)
            if name is None:
                continue
            emit(qualify(name), child.start_byte, child.end_byte)
            if inner.type == "class_declaration":
                body = next((c for c in inner.children if c.type == "class_body"), None)
                if body is not None:
                    _extract_chunks_recursive(body, source_bytes, file, qualify(name), chunks, is_module_scope=False)
        elif inner.type in _VARIABLES and is_module_scope:
            found_arrow = False
            for decl in inner.children:
                if decl.type == "variable_declarator":
                    is_arrow, name = _is_arrow_function_declarator(decl)
                    if is_arrow and name:
                        found_arrow = True
                        emit(qualify(name), child.start_byte, child.end_byte)
            if not found_arrow:
                named: str | None = None
                for decl in inner.children:
                    if decl.type == "variable_declarator":
                        named = _simple_declarator_name(decl)
                        if named:
                            break
                if named:
                    emit(qualify(named), child.start_byte, child.end_byte)
                elif child.type not in {"comment", ""}:
                    module_start = child.start_byte if module_start is None else module_start
                    module_end = child.end_byte
        elif inner.type == "method_definition" and not is_module_scope:
            name = _node_identifier(inner)
            if name is None:
                continue
            emit(qualify(name), child.start_byte, child.end_byte)
        elif is_module_scope and child.type not in {"comment", ""}:
            module_start = child.start_byte if module_start is None else module_start
            module_end = child.end_byte
    if module_start is not None:
        emit("__module__", module_start, module_end)


class TypeScriptAdapter:
    """TypeScript, with the ``tsx`` grammar for a ``.tsx`` file: the TypeScript grammar reads JSX as syntax
    errors, which can swallow every declaration after it."""

    def __init__(self, grammar: str = "typescript") -> None:
        self.grammar = grammar

    def extract_chunks(self, file: str, source: str) -> list[Chunk]:
        source_bytes = source.encode("utf-8")
        chunks: list[Chunk] = []
        _extract_chunks_recursive(self.parse(source).root_node, source_bytes, file, "", chunks)
        return module_chunks_merged(chunks, source_bytes, file)

    @property
    def comment_node_kinds(self) -> set[str]:  # type: ignore[override]
        return {"comment", "multiline_comment"}

    def references_in_chunk(self, chunk_source: str) -> list[SymbolRef]:
        refs: list[SymbolRef] = []

        def first(node: ts.Node, *types: str):
            return next((c for c in node.children if c.type in types), None)

        def walk(node: ts.Node) -> None:
            if node.type == "import_statement":
                clause = first(node, "import_clause")
                if clause is not None:
                    named = first(clause, "named_imports")              # import { A, B } from "..."
                    if named is not None:
                        for spec in named.children:
                            if spec.type == "import_specifier":
                                id_node = first(spec, "identifier")
                                if id_node:
                                    refs.append(SymbolRef(node_text(id_node), "import"))
                    default_id = first(clause, "identifier")            # import Default from "..."
                    if default_id:
                        refs.append(SymbolRef(node_text(default_id), "import"))
                    ns_import = first(clause, "namespace_import")       # import * as Ns from "..."
                    if ns_import:
                        id_node = first(ns_import, "identifier")
                        if id_node:
                            refs.append(SymbolRef(node_text(id_node), "import"))
                return
            if node.type == "call_expression":
                if node.children:
                    refs.append(SymbolRef(node_text(node.children[0]), "call"))
                for child in node.children[1:]:
                    walk(child)
                return
            if node.type == "new_expression":
                callee = first(node, "identifier", "member_expression")
                if callee is not None:
                    refs.append(SymbolRef(node_text(callee), "call"))
                for child in node.children:
                    walk(child)
                return
            if node.type in {"jsx_opening_element", "jsx_self_closing_element"}:
                # <Counter /> calls the component; a lowercase tag (<main>) is an HTML element.
                tag = node.child_by_field_name("name")
                if tag is not None and not (tag.type == "identifier" and tag.text[:1].islower()):
                    refs.append(SymbolRef(node_text(tag), "call"))
            elif node.type == "class_declaration":
                heritage = first(node, "class_heritage")
                if heritage is not None:
                    extends = first(heritage, "extends_clause")
                    if extends is not None:
                        refs.extend(SymbolRef(node_text(c), "inherit") for c in extends.children
                                    if c.type in {"identifier", "member_expression"})
                    implements = first(heritage, "implements_clause")
                    if implements is not None:
                        refs.extend(SymbolRef(node_text(c), "inherit") for c in implements.children
                                    if c.type == "type_identifier")
            elif node.type == "type_annotation":
                refs.extend(SymbolRef(node_text(c), "type_ref") for c in node.children if c.type == "type_identifier")
            elif node.type == "type_identifier" and node.parent and node.parent.type not in {
                "type_annotation", "class_declaration", "interface_declaration",
                "type_alias_declaration", "extends_clause", "implements_clause",
            }:
                refs.append(SymbolRef(node_text(node), "type_ref"))      # a bare type reference
            for child in node.children:
                walk(child)

        walk(self.parse(chunk_source).root_node)
        return refs

    def parse(self, source: str):
        return parser(self.grammar).parse(source.encode("utf-8"))
