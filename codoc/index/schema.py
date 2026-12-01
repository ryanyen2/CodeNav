"""The row shape of the LanceDB ``code_chunks`` table."""
from __future__ import annotations

from dataclasses import dataclass

import cocoindex as coco

LANCE_DB = coco.ContextKey["lancedb_module.LanceAsyncConnection"]("codoc_lance_db")
LANCE_TABLE_NAME = "code_chunks"


@dataclass
class CodeChunk:
    """One AST chunk and its identity hashes. ``id`` is ``generate_id(symbol)``: stable while the chunk
    keeps its name; a move is a delete and an insert."""
    id: int
    file: str
    symbol: str
    language: str
    source: str
    fingerprint: str
    types_hash: str
    start_byte: int
    end_byte: int
