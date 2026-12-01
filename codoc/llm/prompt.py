"""Prompt templates in, parsed JSON out: what every LLM pass shares."""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import OrderedDict
from pathlib import Path

from codoc.doclang import DocLanguage, prompt_directive, resolve
from codoc.llm.provider import LLMConfig, complete, get_llm_config


CACHE_BREAK = "<<<CACHE_BREAK>>>"


def load_prompt(name: str, *, doc_language: DocLanguage | None = None,
                for_code_agent: bool = False) -> str:
    """The template with ``{{include:X}}`` and ``{{doclang}}`` expanded. Expanded before
    ``split_prompt``, so the language directive sits in the cached prefix."""
    prompts_dir = Path(__file__).parent.parent / "prompts"
    text = (prompts_dir / f"{name}.txt").read_text(encoding="utf-8")

    def _expand(m: re.Match) -> str:
        inc_name = m.group(1).strip()
        inc_path = prompts_dir / f"{inc_name}.txt"
        try:
            return inc_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return f"[missing include: {inc_name}]"

    text = re.sub(r"\{\{include:(.*?)\}\}", _expand, text)
    return expand_doclang(text, doc_language, for_code_agent=for_code_agent)


def expand_doclang(text: str, doc_language: DocLanguage | None, *,
                   for_code_agent: bool = False) -> str:
    """Replace ``{{doclang}}`` with its directive; for English (empty) the marker and its blank lines collapse."""
    lang = doc_language or resolve(None)
    block = prompt_directive(lang, for_code_agent=for_code_agent)
    if block:
        return text.replace("{{doclang}}", block)
    # A trailing marker leaves the file's single newline; an interior one a blank line.
    text = re.sub(r"\n*[ \t]*\{\{doclang\}\}[ \t]*\n*\Z", "\n", text)
    return re.sub(r"\n*[ \t]*\{\{doclang\}\}[ \t]*\n*", "\n\n", text)


def split_prompt(template: str) -> tuple[list[str], str]:
    """``(prefix_parts, tail)`` split on ``CACHE_BREAK``. Call it before ``format_prompt``: a marker
    inside substituted repo content would otherwise move untrusted text into the system prefix."""
    if CACHE_BREAK not in template:
        return [], template
    segments = [s.strip("\n") for s in template.split(CACHE_BREAK)]
    return [s for s in segments[:-1] if s.strip()], segments[-1].strip("\n")


def titles_outline(all_titles: list[dict]) -> str:
    """Every title as an indented outline in document order: a third of JSON's tokens, and cacheable."""
    children: dict[str | None, list[dict]] = {}
    for t in all_titles:
        children.setdefault(t.get("parent_id"), []).append(t)
    lines: list[str] = []

    def _line(t: dict, depth: int) -> str:
        # A planned node has no bindings, so only this outline tells a reader it exists.
        mark = "  (planned: attach its code, do not add a second node)" if t.get("planned") else ""
        return f"{'  ' * depth}- [{t.get('id')}] {t.get('title', '')}{mark}"

    def _emit(parent: str | None, depth: int, seen: set[str]) -> None:
        for t in children.get(parent, []):
            tid = str(t.get("id"))
            if tid in seen:  # a parent cycle must not hang the render
                continue
            seen.add(tid)
            lines.append(_line(t, depth))
            _emit(tid, depth + 1, seen)

    emitted: set[str] = set()
    _emit(None, 0, emitted)
    # Every title appears (this list is what stops duplicates): unreachable ones are appended flat.
    for t in all_titles:
        if str(t.get("id")) not in emitted:
            lines.append(_line(t, 0))
    return "\n".join(lines) if lines else "(the tree is empty)"


def format_prompt(template: str, **kwargs) -> str:
    """Substitute {variable} placeholders, leaving literal JSON braces intact."""
    result = template
    for key, value in kwargs.items():
        result = result.replace(f"{{{key}}}", str(value))
    return result


def repair_json(text: str) -> str:
    """Escape a model's unescaped quotes and raw newlines/tabs inside JSON strings. A quote closes
    a string only when the next non-space character can follow one (``,:}]`` or the end)."""
    out: list[str] = []
    in_string = False
    i = 0
    while i < len(text):
        ch = text[i]
        if not in_string:
            out.append(ch)
            if ch == '"':
                in_string = True
            i += 1
            continue
        if ch == "\\":            # already escaped: copy the pair
            out.append(text[i:i + 2])
            i += 2
            continue
        if ch == '"':
            nxt = next((c for c in text[i + 1:] if not c.isspace()), "")
            if nxt in (",", ":", "}", "]", ""):
                in_string = False
                out.append(ch)
            else:
                out.append('\\"')  # a quote the model meant as punctuation
            i += 1
            continue
        if ch == "\n":
            out.append("\\n")
            i += 1
            continue
        if ch == "\t":
            out.append("\\t")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _concatenated(raw: str) -> dict | list | None:
    """Several JSON values back to back, combined (lists concatenate, objects merge their list
    values); None when nothing parses or a value that opens like JSON is broken. Trailing prose is dropped."""
    decoder = json.JSONDecoder()
    values: list[dict | list] = []
    i, n = 0, len(raw)
    while i < n:
        while i < n and raw[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        try:
            value, i = decoder.raw_decode(raw, i)
        except json.JSONDecodeError:
            # A broken value is left to the repair pass; anything else is the model talking after its answer.
            if raw[i] in "[{":
                return None
            break
        values.append(value)
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    if all(isinstance(v, list) for v in values):
        return [item for v in values for item in v]
    if all(isinstance(v, dict) for v in values):
        out: dict = {}
        for v in values:
            for key, val in v.items():
                if isinstance(val, list) and isinstance(out.get(key), list):
                    out[key] = out[key] + val
                else:
                    out.setdefault(key, val)   # a scalar said twice: the first wins
        return out
    return values[0]


def _loads(raw: str) -> dict | list:
    """Strict first, concatenated second, repaired last (repair rewrites the text)."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        if exc.msg == "Extra data":
            merged = _concatenated(raw)
            if merged is not None:
                return merged
        return json.loads(repair_json(raw))


def parse_solution(response: str) -> dict | list:
    match = re.search(r"<solution>(.*?)</solution>", response, re.DOTALL)
    if match:
        return _loads(match.group(1).strip())

    fence = re.search(r"```(?:json)?\s*([\[{].*?)\s*```", response, re.DOTALL)
    if fence:
        return _loads(fence.group(1))

    for start_char, end_char in (("[", "]"), ("{", "}")):
        idx = response.find(start_char)
        if idx != -1:
            depth = 0
            in_string = False
            escape = False
            for i, ch in enumerate(response[idx:], start=idx):
                if escape:
                    escape = False
                    continue
                if ch == "\\" and in_string:
                    escape = True
                    continue
                if ch == '"':
                    in_string = not in_string
                    continue
                if in_string:
                    continue
                if ch == start_char:
                    depth += 1
                elif ch == end_char:
                    depth -= 1
                    if depth == 0:
                        try:
                            return _loads(response[idx : i + 1])
                        except json.JSONDecodeError:
                            break

    raise ValueError(f"No parseable JSON found in LLM response: {response[:300]!r}")


# An LRU of parsed responses: a pass that failed after its call resends the same prompt, billed again otherwise.
_MEMO_MAX = 32
_memo: "OrderedDict[str, str]" = OrderedDict()
_memo_lock = threading.Lock()


def run_agent(
    prompt: str,
    config: LLMConfig | None = None,
    *,
    prefix_parts: list[str] | None = None,
) -> dict | list:
    cfg = config or get_llm_config()
    key = hashlib.sha256(
        "\x1f".join(
            [cfg.provider, cfg.model, str(cfg.temperature), *(prefix_parts or []), prompt]
        ).encode()
    ).hexdigest()
    with _memo_lock:
        cached = _memo.get(key)
        if cached is not None:
            _memo.move_to_end(key)
    if cached is not None:
        return parse_solution(cached)
    response = complete(prompt, cfg, prefix_parts=prefix_parts)
    result = parse_solution(response)  # raises before caching on a bad sample
    with _memo_lock:
        _memo[key] = response
        _memo.move_to_end(key)
        while len(_memo) > _MEMO_MAX:
            _memo.popitem(last=False)
    return result
