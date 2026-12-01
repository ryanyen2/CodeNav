"""Dependency edges from indexed chunk rows: ``contain`` (from symbol nesting), ``call``, ``import``,
``inherit``, ``type_ref``. ``internal=1`` when the target resolved to a project symbol; traversal follows
only those."""
from __future__ import annotations

from codoc.index.lang import EXTENSIONS, detect_language, get_adapter
from codoc.index.reader import ChunkRow


def _file_to_module(file: str) -> str:
    """``requests/models.py`` → ``requests.models``"""
    m = file.replace("\\", "/")
    for ext in EXTENSIONS:
        if m.endswith(ext):
            m = m[: -len(ext)]
            break
    return m.replace("/", ".")


def _build_indices(rows: list[ChunkRow]) -> tuple[dict[str, list[ChunkRow]], dict[str, str]]:
    """``{leaf name → rows}`` and ``{file → dotted module}``."""
    by_leaf: dict[str, list[ChunkRow]] = {}
    file_to_module: dict[str, str] = {}

    for r in rows:
        leaf = r.symbol.split("::", 1)[-1].rsplit(".", 1)[-1]
        by_leaf.setdefault(leaf, []).append(r)

        if r.file not in file_to_module:
            file_to_module[r.file] = _file_to_module(r.file)

    return by_leaf, file_to_module


def _resolve(
    qualified_name: str,
    src_file: str,
    by_leaf: dict[str, list[ChunkRow]],
    file_to_module: dict[str, str],
) -> ChunkRow | None:
    """The project row ``qualified_name`` names, or None: by leaf name, preferring the same file, then a
    module-prefix match, then the first candidate."""
    parts = qualified_name.split(".")
    if parts and parts[0] in {"self", "cls", "super"}:
        parts = parts[1:]
    if not parts:
        return None

    leaf = parts[-1]
    if not leaf or leaf.startswith("__") or len(leaf) <= 1 or leaf.isdigit():
        return None

    candidates = by_leaf.get(leaf, [])
    if not candidates:
        return None

    same_file = [c for c in candidates if c.file == src_file]
    if same_file:
        return same_file[0]

    if len(candidates) == 1:
        return candidates[0]

    if len(parts) > 1:
        module_path = ".".join(parts[:-1]).lstrip(".")
        for c in candidates:
            mod = file_to_module.get(c.file, "")
            if mod == module_path or mod.endswith("." + module_path) or mod.endswith(module_path):
                return c

    return candidates[0]


def _contain_edges(rows: list[ChunkRow]) -> list[dict]:
    """``auth.py::MyClass.login`` contained in ``auth.py::MyClass``."""
    edges = []
    for row in rows:
        if "::" not in row.symbol:
            continue
        file, qualified = row.symbol.split("::", 1)
        if "." not in qualified:
            continue
        parent_qualified = qualified.rsplit(".", 1)[0]
        parent_symbol = f"{file}::{parent_qualified}"
        edges.append(
            {
                "src_file": row.file,
                "src_symbol": row.symbol,
                "dst_name": parent_qualified,
                "dst_symbol": parent_symbol,
                "dst_file": row.file,
                "kind": "contain",
                "internal": 1,
            }
        )
    return edges


def _ref_edges_for_rows(
    target_rows: list[ChunkRow],
    by_leaf: dict[str, list[ChunkRow]],
    file_to_module: dict[str, str],
) -> list[dict]:
    edges = []
    for row in target_rows:
        lang = detect_language(row.file)
        if lang is None:
            continue
        try:
            adapter = get_adapter(lang)
            refs = adapter.references_in_chunk(row.source)
        except Exception:
            continue

        seen: set[tuple[str, str, str]] = set()
        for ref in refs:
            key = (row.symbol, ref.qualified_name, ref.ref_kind)
            if key in seen:
                continue
            seen.add(key)

            target = _resolve(ref.qualified_name, row.file, by_leaf, file_to_module)
            internal = 1 if target is not None else 0
            dst_symbol = target.symbol if target else None
            dst_file = target.file if target else None

            if dst_symbol == row.symbol:
                continue

            edges.append(
                {
                    "src_file": row.file,
                    "src_symbol": row.symbol,
                    "dst_name": ref.qualified_name,
                    "dst_symbol": dst_symbol,
                    "dst_file": dst_file,
                    "kind": ref.ref_kind,
                    "internal": internal,
                }
            )
    return edges


def extract_edges(rows: list[ChunkRow]) -> list[dict]:
    return extract_edges_for_changed(rows, rows)


def extract_edges_for_changed(
    changed_rows: list[ChunkRow],
    all_rows: list[ChunkRow],
) -> list[dict]:
    """The edges of ``changed_rows``, resolved against all rows."""
    by_leaf, file_to_module = _build_indices(all_rows)
    edges = _contain_edges(changed_rows)
    edges.extend(_ref_edges_for_rows(changed_rows, by_leaf, file_to_module))
    return edges
