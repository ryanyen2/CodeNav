"""What changed in the code: the chunk index before and after an update, by symbol and fingerprint.
Moves and renames are recognised later, by the reflect pass."""
from __future__ import annotations

from dataclasses import dataclass, field

from codoc.index.reader import ChunkRow, has_current_table, read_all_chunks
from codoc.index.runner import update_index


@dataclass
class ChunkRef:
    """A chunk in a change; ``source`` is empty for a removed one."""
    symbol: str
    fingerprint: str = ""
    types_hash: str = ""
    source: str = ""

    @property
    def file(self) -> str:
        return self.symbol.split("::", 1)[0]


@dataclass
class ChangeSet:
    added: list[ChunkRef] = field(default_factory=list)
    removed: list[ChunkRef] = field(default_factory=list)
    modified: list[ChunkRef] = field(default_factory=list)
    rows: list[ChunkRow] = field(default_factory=list)  # post-update index snapshot
    baseline: bool = False                              # no index before: compared with the bindings
    # From a stopped pass (`pending.json`), which may have refreshed their bindings before the model judged.
    unjudged: set[str] = field(default_factory=set)

    def touched_files(self) -> set[str]:
        return {c.file for c in (self.added + self.removed + self.modified)}


def compute_changeset(root_dir: str, codoc_dir: str, *, all_sources: bool = False,
                      bindings: dict | None = None) -> ChangeSet:
    """Diff the index before and after an incremental update. Every file the update indexed is compared,
    or its change would be in no later diff either. Source is read only for the changed files' rows (every
    row with ``all_sources``).

    With no chunk table before (a fresh clone, an older codoc's index) the change set is a baseline against
    ``bindings`` (symbol → ``Binding``), and nothing is added: unbound code cannot be told from code a
    person detached.
    """
    baseline = not has_current_table(codoc_dir)
    old = dict(bindings or {}) if baseline else {r.symbol: r for r in read_all_chunks(codoc_dir, with_source=False)}
    update_index(root_dir, codoc_dir)
    light = read_all_chunks(codoc_dir, with_source=False)
    new = {r.symbol: r for r in light}
    compared = old.keys() if baseline else old.keys() | new.keys()
    changed = {s for s in compared if s not in old or s not in new or old[s].fingerprint != new[s].fingerprint}
    files = {(new.get(s) or old[s]).file for s in changed}
    if all_sources or baseline:
        rows = read_all_chunks(codoc_dir)
    else:
        rows = [r for r in light if r.file not in files] + read_all_chunks(codoc_dir, files=files)
    sourced = {r.symbol: r for r in rows if r.file in files}

    cs = ChangeSet(rows=rows, baseline=baseline)
    for symbol in sorted(changed):
        if symbol not in new:
            o = old[symbol]
            cs.removed.append(ChunkRef(symbol, o.fingerprint, o.types_hash))
            continue
        n = sourced[symbol]
        (cs.modified if symbol in old else cs.added).append(ChunkRef(symbol, n.fingerprint, n.types_hash, n.source))
    return cs
