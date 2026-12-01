"""Rewrite an existing tree in another authoring language (``codoc translate``; docs/workflows.md,
The authoring language). Each feature's translation is checked, then written whole through
``Workspace.amend``. Features are picked by detected language, so an interrupted run can rerun."""
from __future__ import annotations

from dataclasses import dataclass, field

from codoc.calculus import block_md
from codoc.calculus.derive import open_plans_on, title
from codoc.calculus.doc import PROSE, TABLE, parent_of
from codoc.doclang import DocLanguage, detect_prose_language, norm_key, prose_letters, workspace_doc_language
from codoc.llm.passes import propose_translations
from codoc.loops.context import description_blocks
from codoc.workspace import Workspace

BATCH = 12
PROSE_BLOCKS = PROSE | {TABLE}


@dataclass
class Skipped:
    feature_id: str
    title: str
    reason: str


@dataclass
class TranslateResult:
    already: int = 0
    translated: int = 0
    planned: int = 0
    skipped: list[Skipped] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"{self.translated} translated"]
        if self.planned:
            parts.append(f"{self.planned} proposed (human-written)")
        if self.skipped:
            parts.append(f"{len(self.skipped)} skipped")
        parts.append(f"{self.already} already in the language")
        return ", ".join(parts)


def _item(ws: Workspace, fid: str) -> dict:
    return {"id": fid, "title": title(ws.store, fid, "rejected"),
            "blocks": description_blocks(ws.store, fid, PROSE_BLOCKS)}


def _prose(item: dict) -> str:
    return "\n".join([item["title"], *(b["text"] for b in item["blocks"])])


def translate_tree(ws: Workspace, *, language: DocLanguage | None = None, dry_run: bool = False,
                   limit: int = 0, repo_name: str = "codebase", config=None, propose=propose_translations,
                   printer=None) -> TranslateResult:
    say = printer or (lambda *_a, **_k: None)
    lang = language or workspace_doc_language(ws.codoc_dir)
    actor = f"translator:{lang.code}"
    res = TranslateResult()
    store = ws.store
    heads = store.headings()
    items = {h.id: _item(ws, h.id) for h in heads}
    wanted = [fid for fid, it in items.items() if detect_prose_language(_prose(it), lang).code != lang.code]
    res.already = len(heads) - len(wanted)
    pending = []
    for fid in wanted:
        if open_plans_on(store, fid):  # so a rerun never stacks a second translation
            res.skipped.append(Skipped(fid, items[fid]["title"], "a plan is open on it"))
        else:
            pending.append(fid)
    if limit > 0:
        pending = pending[:limit]
    parent = {h.id: parent_of(heads, i) for i, h in enumerate(heads)}
    taken: dict[str | None, set[str]] = {}
    for h in heads:
        taken.setdefault(parent[h.id], set()).add(norm_key(items[h.id]["title"]))

    for start in range(0, len(pending), BATCH):
        batch = pending[start:start + BATCH]
        try:
            got = propose([items[f] for f in batch], lang, repo_name=repo_name, config=config)
        except Exception as exc:  # noqa: BLE001 (one bad batch must not sink the run)
            got = {}
            for fid in batch:
                res.skipped.append(Skipped(fid, items[fid]["title"], f"batch failed: {exc}"))
        for fid in batch:
            if fid not in got:
                if not any(s.feature_id == fid for s in res.skipped):
                    res.skipped.append(Skipped(fid, items[fid]["title"], "no translation returned"))
                continue
            new_title, new_blocks = got[fid]
            reason = _check(items[fid], new_title, new_blocks, lang, taken.setdefault(parent[fid], set()))
            if reason is None and not dry_run:
                reason = _write(ws, fid, new_title, new_blocks, actor, lang, res)
            if reason:
                res.skipped.append(Skipped(fid, items[fid]["title"], reason))
            else:
                res.translated += 1
        say(f"  · translated {res.translated}/{len(pending)}")
    return res


def _check(item: dict, new_title: str, new_blocks: dict[str, str], lang: DocLanguage, siblings: set[str]) -> str | None:
    """Why this translation cannot be written, or None: a block missing or of another kind, a title
    colliding with a sibling's, prose not in ``lang``. Records the new title among the siblings."""
    if not new_title.strip():
        return "empty title"
    for b in item["blocks"]:
        if not (new_blocks.get(b["id"]) or "").strip():
            return f"block {b['id']} came back empty or missing"
        old, new = block_md.parse(b["text"], headings=False), block_md.parse(new_blocks[b["id"]], headings=False)
        if len(new) != 1 or new[0].kind != old[0].kind:
            return f"block {b['id']} came back as a different kind of block"
    key = norm_key(new_title)
    if key in siblings and key != norm_key(item["title"]):
        return f"the translated title collides with a sibling's ({new_title!r})"
    old_prose = "\n".join(b["text"] for b in item["blocks"])
    new_prose = "\n".join(new_blocks[b["id"]] for b in item["blocks"])
    if prose_letters(old_prose) >= 12 and (got := detect_prose_language(new_prose, lang)).code != lang.code:
        return f"came back in {got.name}, not {lang.name}"
    siblings.add(key)
    return None


def _write(ws: Workspace, fid: str, new_title: str, new_blocks: dict[str, str], actor: str, lang: DocLanguage,
           res: TranslateResult) -> str | None:
    """Write the translation as one amend, all or none (trunk or plan is ``Workspace.amend``'s call);
    why nothing was written, or None."""
    rewrites = [(fid, "text", new_title, None)]
    for bid, md in new_blocks.items():
        block = ws.store.blocks.get(bid)
        if block is not None and block.kind in PROSE_BLOCKS:
            rewrites.append((bid, block.layout.text[0], block_md.parse(md, headings=False)[0].text, None))
    done = ws.amend(fid, rewrites=rewrites, actor=actor, note=f"translation to {lang.name}", whole=True)
    if done.refused:
        bid, why = done.refused[0]
        return why if bid == fid else f"{bid}: {why}"
    if done.plan:
        res.planned += 1
    return None
