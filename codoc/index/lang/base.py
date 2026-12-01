"""What a language adapter yields, and the shared tree-sitter parser."""
import ctypes
import functools
import pathlib
import warnings
from dataclasses import dataclass
from typing import Protocol

import tree_sitter as ts


@dataclass
class Chunk:
    """A named, addressable unit of code extracted from a file."""
    symbol: str             # the chunk's key, e.g. "pkg/file.py::ClassName.method_name"
    file: str               # repo-relative posix path
    start_byte: int
    end_byte: int
    source: str


@dataclass
class SymbolRef:
    """A reference from one chunk to another symbol."""
    qualified_name: str     # e.g. "pkg.module.ClassName.method_name" or bare "function_name"
    ref_kind: str           # "import" | "call" | "inherit" | "type_ref"


class LanguageAdapter(Protocol):
    def extract_chunks(self, file: str, source: str) -> list[Chunk]:
        """Every function, class and method as a chunk, plus one ``__module__`` chunk for the rest."""
        ...

    @property
    def comment_node_kinds(self) -> set[str]:
        """The node types ``tree_walk`` drops as comments."""
        ...

    def references_in_chunk(self, chunk_source: str) -> list[SymbolRef]:
        """Every symbol the chunk imports, calls, inherits or names as a type."""
        ...

    def parse(self, source: str):
        ...


def node_text(node: ts.Node) -> str:
    return node.text.decode("utf-8", errors="replace")


def module_chunks_merged(chunks: list[Chunk], source_bytes: bytes, file: str) -> list[Chunk]:
    """``chunks`` with every ``__module__`` chunk merged into one spanning them, placed last."""
    module = [c for c in chunks if c.symbol.endswith("::__module__")]
    out = [c for c in chunks if not c.symbol.endswith("::__module__")]
    if module:
        start, end = min(c.start_byte for c in module), max(c.end_byte for c in module)
        out.append(Chunk(f"{file}::__module__", file, start, end,
                         source_bytes[start:end].decode("utf-8", errors="replace")))
    return out


@functools.cache
def parser(name: str) -> ts.Parser:
    """A tree-sitter parser for the grammar ``name``. ``tree_sitter_languages`` ships grammars built for the
    0.20 API; loading its library with ctypes gives the raw ``TSLanguage`` pointer the 0.25 binding takes."""
    import tree_sitter_languages

    lib = ctypes.cdll.LoadLibrary(str(pathlib.Path(tree_sitter_languages.__file__).parent / "languages.so"))
    fn = getattr(lib, f"tree_sitter_{name}")
    fn.restype = ctypes.c_void_p
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return ts.Parser(ts.Language(fn()))
