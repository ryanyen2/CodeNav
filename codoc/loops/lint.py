"""The style guide's rules that can be checked in the words alone (``prompts/style.txt``).

A reason clause (``because``, ``so that``, ``, so``) must come from what states reasons: the
comments of the code shown, the brief, the commits. Code says what happens, not why.

ponytail: word overlap, not entailment; it catches a reason in words the
evidence never uses ("precision" beside code that never says it), not one
reworded from words that are there.
"""
from __future__ import annotations

import json
import re

from codoc.calculus import block_md
from codoc.calculus.doc import PROSE

_OPENING = re.compile(r"(?:this|the) (?:module|file|feature|class|function|code|part)\b|it\b", re.I)
_FILLER = re.compile(r"\b(?:leverag\w*|robust\w*|seamless\w*|ensur\w*|utiliz\w*|comprehensive|crucial|powerful|"
                     r"elegant\w*|simply|essentially|notably|under the hood|at its core|it is worth noting|"
                     r"in order to|presumably|appears to)\b", re.I)
_SOURCE = re.compile(r"\b(?:docstrings?|code comments?|the comment|commit messages?|the brief)\b", re.I)
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_UNNAMED = re.compile(r"\b(?:this|that|the|a) (?:helper|function|method|routine)\b", re.I)
_REASON = re.compile(r"(?:\bbecause\b|\bso that\b|,\s*so\b)\s+([^.;:]+)", re.I)
_WORD = re.compile(r"[a-z]{4,}")
_COMMENT = re.compile(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|#[^\n]*|//[^\n]*|/\*[\s\S]*?\*/')
_COMMON = frozenset("""that this these those with from into than then when what which while where there their
they them have been being will would could should must also only each every other some more most less such
like just does done make makes made used uses using same over under after before about between within without
always never""".split())


def comments(source: str) -> str:
    """The comments and docstrings in a chunk of Python or TypeScript."""
    return "\n".join(_COMMENT.findall(source))


def _unsourced(clause: str, evidence: str) -> bool:
    """Whether a content word of the reason is absent from the evidence (by its five-letter stem)."""
    words = {w for w in _WORD.findall(clause.lower()) if w not in _COMMON}
    return any(w[:5] not in evidence for w in words)


def faults(ops: list[dict], evidence: str | None = None) -> list[str]:
    """One line per fault in the text an answer writes. Reasons are checked only given ``evidence``."""
    out: list[str] = []
    known = evidence.lower() if evidence is not None else None
    for o in ops:
        if not isinstance(o, dict):
            continue
        if o.get("kind") == "add_node":
            texts = [o.get("description") or ""]
        elif o.get("kind") == "amend":
            texts = [e.get("text") or "" for e in o.get("blocks") or [] if isinstance(e, dict) and not e.get("delete")]
        else:
            continue
        for md in texts:
            for i, spec in enumerate(block_md.parse(md, headings=False)):
                if spec.kind not in PROSE:
                    continue
                md_line = spec.text
                plain = " ".join(_LINK.sub(r"\1", md_line).replace("`", "").split())
                at = f"“{plain[:60]}{'…' if len(plain) > 60 else ''}”"
                if "](codoc:" not in md_line:
                    out.append(f"{at} cites no code")
                if i == 0 and o.get("kind") == "add_node" and _OPENING.match(plain):
                    out.append(f"{at} opens with “{_OPENING.match(plain).group(0)}”: start with what happens")
                for m in _FILLER.finditer(plain):
                    out.append(f"{at} uses the filler word “{m.group(0)}”")
                if "—" in plain or "–" in plain:
                    out.append(f"{at} has a dash")
                if m := _SOURCE.search(plain):
                    out.append(f"{at} names where it came from (“{m.group(0)}”)")
                if m := _UNNAMED.search(plain):
                    out.append(f"{at} refers to “{m.group(0)}” without naming it")
                if "**" in md_line:
                    out.append(f"{at} has bold")
                if known is not None:
                    for m in _REASON.finditer(plain):
                        if _unsourced(m.group(1), known):
                            out.append(f"{at} gives a reason nothing you were shown states (“{m.group(0).strip(' ,')}”): "
                                       "cut it, unless a comment, the brief or a commit says it")
    return out


# A reason ending its sentence, after words, with no citation or code inside: what may be cut.
_CUT = re.compile(r"(?:,\s*so|(?<=[\w)`\]])\s+so that|(?<=[\w)`\]])\s+because)\s+([^.;:\n\[\]`]+)(?=[.;:\n]|$)", re.I)


def cut_reasons(ops: list[dict], evidence: str) -> list[dict]:
    """``ops`` with each unsourced reason clause cut from the text they write."""
    known = evidence.lower()
    cut = lambda md: _CUT.sub(lambda m: "" if _unsourced(m.group(1), known) else m.group(0), md)  # noqa: E731
    out = []
    for o in ops:
        if isinstance(o, dict) and o.get("kind") == "add_node" and o.get("description"):
            o = {**o, "description": cut(o["description"])}
        elif isinstance(o, dict) and o.get("kind") == "amend" and o.get("blocks"):
            o = {**o, "blocks": [{**e, "text": cut(e["text"])} if isinstance(e, dict) and e.get("text") else e
                                 for e in o["blocks"]]}
        out.append(o)
    return out


RETRIES = 2


def checked(ask, *args, evidence: str | None = None, **kwargs) -> tuple[list[dict], int]:
    """``ask``, asked again with ``fix`` up to ``RETRIES`` times while faults remain: the answer with
    the fewest faults, its unsourced reasons cut, and the number of extra calls."""
    tidy = (lambda x: cut_reasons(x, evidence)) if evidence is not None else (lambda x: x)  # noqa: E731
    best = ask(*args, **kwargs) or []
    found = faults(best, evidence)
    if not found:
        return best, 0
    asked = 0
    for _ in range(RETRIES):
        asked += 1
        try:
            again = ask(*args, **kwargs, fix=fix_note(found, best)) or []
        except Exception:  # noqa: BLE001 (the best answer so far still stands)
            break
        now = faults(again, evidence)
        if len(now) < len(found):
            best, found = again, now
        if not found:
            break
    return tidy(best), asked


def fix_note(found: list[str], earlier: list[dict]) -> str:
    """The best answer so far and its faults, so the model mends it rather than writes a new one."""
    lines = "\n".join(f"- {f}" for f in found)
    shown = json.dumps({"ops": earlier}, ensure_ascii=False)
    return ("\n\n## Mend this answer\n\nAn earlier answer to this request was:\n\n<solution>\n" + shown
            + "\n</solution>\n\nIt broke the guide in these places:\n\n" + lines
            + "\n\nReturn the same answer with only these places fixed: a statement with no citation gets one, "
              "or goes if no symbol you were shown does it; a reason nothing states is cut. Change nothing else.\n")
