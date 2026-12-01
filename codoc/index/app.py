"""What codoc reads as code: the cocoindex app that indexes a source tree into ``.codoc/lancedb``, and
the same rules applied to one file on disk before the index catches up (``canonical_file``,
``why_not_indexed``, ``code_on_disk``)."""
from __future__ import annotations

import codecs
import json
import os
import pathlib
import re
from typing import AsyncIterator

import cocoindex as coco
from cocoindex.connectors import lancedb, localfs
from cocoindex.resources.file import FileLike, PatternFilePathMatcher
from cocoindex.resources.id import generate_id

from codoc.index.lang import EXTENSIONS, detect_language, get_adapter
from codoc.index.reader import ChunkRow, _lance_path, read_all_chunks
from codoc.index.schema import LANCE_DB, LANCE_TABLE_NAME, CodeChunk
from codoc.index.tree_walk import walk as tree_walk

_INCLUDED_PATTERNS = [f"**/*{ext}" for ext in EXTENSIONS]
_EXCLUDED_PATTERNS = [
    # Never source, at any depth.
    "**/.codoc/**",
    "**/.next/**",
    "**/__pycache__/**",
    "**/.venv/**",
    "**/venv/**",
    "**/virtualenv/**",
    "**/site-packages/**",
    "**/node_modules/**",
    "**/bower_components/**",
    # At the root only: a package may be named `env` or `build`.
    ".*/**",                 # .git, .tox, .mypy_cache, …
    "env/**",
    "build/**",
    "out/**",
    "dist/**",
    "target/**",
    "coverage/**",
    "vendor/**",
    "third_party/**",
    # Generated files.
    "**/*.d.ts",
    "**/*.min.ts",
]

# `index_exclude` when config.json sets none: a tree of what the product does has no feature for tests,
# docs or examples, and every indexed file costs a bootstrap call.
DEFAULT_INDEX_EXCLUDE = ["test/", "tests/", "__tests__/", "*.test.*", "*.spec.*",
                         "test_*.py", "*_test.py", "conftest.py", "docs/", "examples/"]

# Larger files are bundles, generated or vendored, not authored intent, and stall the pass.
_MAX_FILE_BYTES = 1_500_000

_EXCLUDED_BY_CONFIG = "index_exclude in .codoc/config.json, or the root .gitignore, covers it"


def _configured_excludes(sourcedir: pathlib.Path) -> list[str]:
    """The root ``.gitignore`` and ``index_exclude`` (or ``DEFAULT_INDEX_EXCLUDE``) as exclude patterns."""
    try:
        gitignore = (sourcedir / ".gitignore").read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        gitignore = []
    try:
        listed = json.loads((sourcedir / ".codoc" / "config.json").read_text(encoding="utf-8")).get("index_exclude")
    except (OSError, ValueError, AttributeError):
        listed = None
    if not isinstance(listed, list):
        listed = DEFAULT_INDEX_EXCLUDE
    return _ignore_patterns(gitignore + [x for x in listed if isinstance(x, str)])


def _ignore_patterns(lines: list[str]) -> list[str]:
    """.gitignore lines as exclude patterns: names and globs only. Negations, comments, the catch-alls
    ``*``/``**`` (the whole repo) and unanchored nested paths (left to git) are skipped."""
    patterns: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        line = line.rstrip("/")
        if line in ("", "*", "**", ".", "/"):
            continue
        anchored = line.startswith("/")
        body = line.lstrip("/")
        if "/" in body and not anchored:
            continue
        prefix = "" if anchored else "**/"
        patterns.append(f"{prefix}{body}/**")
        patterns.append(f"{prefix}{body}")
    return patterns


def _repo_relative(file_path: pathlib.Path, sourcedir: pathlib.Path) -> str:
    try:
        return file_path.relative_to(sourcedir).as_posix()
    except ValueError:
        return file_path.as_posix()


# Set by `make_app`. cocoindex runs the lifespan once per process, so a process indexes one directory.
_codoc_dir: pathlib.Path | None = None


@coco.lifespan          # registered with cocoindex, which also reads `settings.db_path`
async def _coco_lifespan(
    builder: coco.EnvironmentBuilder,
) -> AsyncIterator[None]:
    builder.settings.db_path = _codoc_dir / "cocoindex.db"
    builder.provide(LANCE_DB, await lancedb.connect_async(str(_lance_path(_codoc_dir))))
    yield


# Longest first.
_BOMS = ((codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
         (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"), (codecs.BOM_UTF8, "utf-8-sig"))


def _decode(raw: bytes) -> str:
    """A file's bytes as text: by their byte-order mark, else UTF-8, undecodable bytes replaced."""
    encoding = next((enc for bom, enc in _BOMS if raw.startswith(bom)), "utf-8")
    return raw.decode(encoding, "replace")


def file_chunks(file_str: str, raw: bytes) -> list[tuple]:
    """The chunks the index keeps for one file's bytes, with their ``tree_walk`` hashes: the one way codoc
    reads a source file, for the index and an agent's evidence alike.

    Only the first chunk per symbol is kept: a name defined twice (a property's getter and setter) would
    give two rows one id, and cocoindex drops the whole file for that.
    """
    source = _decode(raw)
    adapter = get_adapter(detect_language(file_str))
    seen: set[str] = set()
    out = []
    for c in adapter.extract_chunks(file_str, source):
        if c.symbol not in seen:
            seen.add(c.symbol)
            out.append((c, tree_walk(c.source, adapter)))
    return out


def canonical_file(sourcedir: str | pathlib.Path, file: str) -> str | None:
    """``file`` as the walk names it: repo-relative POSIX, or None.

    The root is the nearest ancestor that resolves to the repository (a symlinked parent, macOS ``/var``);
    the part below it is kept as written, as the walk names a linked file. With no such ancestor (a link
    from outside, ``/tmp/src -> repo/src``) the real path is used if the walk reads it.
    """
    root = os.path.realpath(sourcedir)
    path = pathlib.PurePath(os.path.normpath(os.path.join(root, file)))
    for base in path.parents:
        if os.path.realpath(base) == root:
            return path.relative_to(base).as_posix()
    try:
        rel = pathlib.PurePath(os.path.realpath(path)).relative_to(root).as_posix()
    except ValueError:
        return None
    return rel if why_not_indexed(root, rel) is None else None


def why_not_indexed(sourcedir: str | pathlib.Path, rel: str, matcher: _SourceMatcher | None = None) -> str | None:
    """Why the index does not read the repo-relative file ``rel``, as a clause following its name; None when
    it does. Each part must be spelled as its directory lists it, as the walk sees it: on a case-insensitive
    filesystem ``SRC/rate.py`` is not ``src/rate.py``. A missing path is judged by its name."""
    root = pathlib.Path(sourcedir)
    matcher = matcher or source_matcher(root)
    path = pathlib.PurePosixPath(rel)
    here = root
    for depth, name in enumerate(path.parts, 1):
        if os.path.lexists(here / name) and name not in os.listdir(here):
            return "is not spelled as its directory lists it (a path names a file case for case)"
        here = here / name
        if depth < len(path.parts) and (why := matcher.dir_refusal(pathlib.PurePosixPath(*path.parts[:depth]))):
            return why
    return matcher.file_refusal(path)


def code_on_disk(sourcedir: str | pathlib.Path, files: set[str]) -> dict[str, tuple[str, str]]:
    """``(fingerprint, types_hash)`` of every chunk the canonical ``files`` hold on disk now, as the index
    would hash them: what a binding may cite before the index catches up."""
    root = pathlib.Path(sourcedir).resolve()
    matcher = source_matcher(root)
    out: dict[str, tuple[str, str]] = {}
    for rel in files:
        if why_not_indexed(root, rel, matcher) is not None:
            continue
        try:
            raw = (root / rel).read_bytes()
        except OSError:
            continue
        out.update({c.symbol: (w.fingerprint, w.types_hash) for c, w in file_chunks(rel, raw)})
    return out


def _hidden_by_a_syntax_error(file_str: str, raw: bytes, found: set[str]) -> list[ChunkRow]:
    """The chunks the index holds for ``file_str`` when a syntax error hid one of them, else none.

    Hidden: the parse has errors, lost a chunk (``found`` is what it kept), and still declares its name or
    holds it in an ERROR node (a half-typed call swallows the next ``def``). Dropped, the chunk would be
    detached mid-edit. A name left only in a call or a comment means the definition was deleted.
    """
    tree = get_adapter(detect_language(file_str)).parse(_decode(raw))
    if not tree.root_node.has_error:
        return []
    held = read_all_chunks(_codoc_dir, files={file_str})
    lost = {r.symbol.split("::", 1)[1].rsplit(".", 1)[-1] for r in held if r.symbol not in found}
    if not lost:
        return []
    declared, errors = set(), []
    nodes = [tree.root_node]
    while nodes:
        n = nodes.pop()
        nodes.extend(n.children)
        if n.type == "ERROR":
            errors.append(n.text.decode("utf-8", "replace"))
        elif n.type.endswith(("_definition", "_declaration", "_declarator")) and n.child_by_field_name("name"):
            declared.add(n.child_by_field_name("name").text.decode("utf-8", "replace"))
    hidden = any(name in declared or any(re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", t) for t in errors)
                 for name in lost)
    return held if hidden else []


@coco.fn(memo=True)
async def _process_file(
    file: FileLike,
    sourcedir: pathlib.Path,
    target: lancedb.TableTarget,
) -> None:
    file_str = _repo_relative(pathlib.Path(file.file_path.path), sourcedir)
    lang = detect_language(file_str)
    raw = await file.read()
    chunks = file_chunks(file_str, raw)
    held = _hidden_by_a_syntax_error(file_str, raw, {c.symbol for c, _ in chunks})
    if held:
        for r in held:
            target.declare_row(row=CodeChunk(**vars(r)))
        return
    for c, walk_result in chunks:
        target.declare_row(
            row=CodeChunk(
                id=await generate_id(c.symbol), file=file_str, symbol=c.symbol, language=lang, source=c.source,
                fingerprint=walk_result.fingerprint, types_hash=walk_result.types_hash,
                start_byte=c.start_byte, end_byte=c.end_byte,
            )
        )


class _SourceMatcher(PatternFilePathMatcher):
    """Which files the walk reads, each refusal saying why (``why_not_indexed``). Symlinked directories are
    not entered: one pointing at an ancestor recurses without bound, one pointing outside leaves the repo."""

    def __init__(self, sourcedir: pathlib.Path, *, included_patterns, excluded_patterns):
        super().__init__(included_patterns=included_patterns, excluded_patterns=excluded_patterns)
        self._sourcedir = pathlib.Path(sourcedir).resolve()

    def dir_refusal(self, path: pathlib.PurePath) -> str | None:
        """Why the walk does not enter ``path``, as a clause following a file's name; None when it does."""
        try:
            linked = (self._sourcedir / path).is_symlink()
        except OSError:
            return f"is under {path}/, a directory the index cannot read"
        if linked:
            return f"is under {path}/, a symlinked directory the index does not enter; name it by its real directory"
        if not super().is_dir_included(path):
            return f"is under {path}/, a directory codoc does not index ({_EXCLUDED_BY_CONFIG})"
        return None

    def file_refusal(self, path: pathlib.PurePath) -> str | None:
        """Why the walk does not read ``path``, as a clause following its name; None when it does."""
        if detect_language(str(path)) is None:
            return "is not in a language codoc indexes"
        if not super().is_file_included(path):
            return f"is a file codoc does not index ({_EXCLUDED_BY_CONFIG})"
        try:
            if (self._sourcedir / path).stat().st_size > _MAX_FILE_BYTES:
                return f"is over {_MAX_FILE_BYTES:,} bytes, larger than codoc indexes"
        except OSError:
            pass
        return None

    def is_dir_included(self, path) -> bool:  # noqa: ANN001 (matches base signature)
        return self.dir_refusal(path) is None

    def is_file_included(self, path) -> bool:  # noqa: ANN001 (matches base signature)
        return self.file_refusal(path) is None


@coco.fn
async def app_main(sourcedir: pathlib.Path) -> None:
    target = await lancedb.mount_table_target(
        LANCE_DB,
        table_name=LANCE_TABLE_NAME,
        table_schema=await lancedb.TableSchema.from_class(CodeChunk, primary_key=["id"]),
    )
    files = localfs.walk_dir(sourcedir, recursive=True, path_matcher=source_matcher(sourcedir))
    await coco.mount_each(_process_file, files.items(), sourcedir, target)


def source_matcher(sourcedir: pathlib.Path) -> _SourceMatcher:
    """The adapters' extensions, minus the built-in excludes, the root ``.gitignore`` and ``index_exclude``."""
    return _SourceMatcher(
        sourcedir,
        included_patterns=_INCLUDED_PATTERNS,
        excluded_patterns=_EXCLUDED_PATTERNS + _configured_excludes(pathlib.Path(sourcedir)),
    )


def make_app(sourcedir: pathlib.Path, codoc_dir: pathlib.Path) -> coco.App:
    """A cocoindex App that indexes ``sourcedir`` into ``codoc_dir``."""
    global _codoc_dir
    _codoc_dir = codoc_dir
    return coco.App(
        coco.AppConfig(name="CodocIndex"),
        app_main,
        sourcedir=pathlib.Path(sourcedir).resolve(),
    )

