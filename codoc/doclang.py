"""The tree's authoring language (not ``codoc/index/lang``, the code's): profiles that tell a model which
language to write, and script helpers that read only the text they are given, since one tree can hold
English and Chinese nodes side by side. The setting is ``doc_language`` in the tracked config.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from codoc.calculus.scripts import HANGUL, LOGOGRAPHIC, SPACED, UNSPACED_ALPHA, ScriptClass, script_of
from codoc.workspace.config import read_config


def script_mix(text: str) -> dict[str, float]:
    """Fraction of the letters in ``text`` in each script class (digits and punctuation are in every script)."""
    counts: dict[str, int] = {}
    total = 0
    for ch in text or "":
        if not ch.isalpha():
            continue
        name = script_of(ch).name
        counts[name] = counts.get(name, 0) + 1
        total += 1
    if not total:
        return {}
    return {k: v / total for k, v in counts.items()}


_BY_NAME = {c.name: c for c in (SPACED, LOGOGRAPHIC, UNSPACED_ALPHA, HANGUL)}


def chars_per_word(text: str) -> float:
    """Mean characters per word, blended across ``text``'s scripts so a threshold built on it moves rather
    than snaps on mixed text (a Chinese description citing ``parse_tree``)."""
    mix = script_mix(text)
    if not mix:
        return SPACED.chars_per_word
    return sum(_BY_NAME[name].chars_per_word * frac for name, frac in mix.items())


def norm_key(text: str | None) -> str:
    """The key two titles a person cannot tell apart share: NFKC (an IME's full-width ``，`` ``ａ``),
    casefold (``ß``, final sigma), collapsed whitespace. Simplified and Traditional Han stay distinct."""
    s = unicodedata.normalize("NFKC", (text or "").strip())
    return re.sub(r"\s+", " ", s).casefold()


def char_budget(base_chars: int, text: str) -> int:
    """A character count written for Latin prose, rescaled for ``text``'s script by word length, which is
    roughly how characters and tokens diverge (two English words are 12 characters, two Chinese words 4)."""
    return round(base_chars * chars_per_word(text) / SPACED.chars_per_word)


@dataclass(frozen=True)
class DocLanguage:
    """How to ask a model to write this language, and what to expect back."""

    code: str            # BCP-47-ish tag as configured: "en", "zh-Hans", "ja"…
    name: str            # what the prompt calls it, endonym included
    script: ScriptClass
    title_rule: str      # the shape of a good title, in this language's units
    prose_rule: str      # register + punctuation notes; "" when nothing to add

    @property
    def is_default(self) -> bool:
        """English, the prompts' own language: its directive is empty."""
        return self.code == "en"


# ``prose_rule`` is ``- `` lines: the directive appends them to its bullets, translate.txt to its Register.
_CJK_PUNCT = (
    "- Use the language's own punctuation (。，；：、「」《》), not ASCII.\n"
    "- Put a space on each side of Latin text inside a sentence: `使用 parse_tree 解析`."
)

# Asked for Chinese documentation, a model writes nominalized, 被-heavy 书面语 in English clause order. Each
# line names one construction it can check a sentence against; a general "write plainly" changes nothing.
_ZH_HANS_REGISTER = (
    "\n- Plain spoken 白话, as an engineer explains their own code to a colleague. Not 书面语, not 翻译腔."
    "\n- Lead with the verb: 「先解析，再判断」, not 「进行解析之后作出判断」."
    "\n- Drop 进行、作出、实现 where a bare verb says it."
    "\n- Use 被 only when the doer is unknown: 「规则会去掉页眉」, not 「页眉会被规则移除」."
    "\n- No English connective frames (「通过…的方式」「在…的情况下」「这就是…的原因」): "
    "「提交前想知道改动的影响，就用它看一眼」, not 「这就是你在提交之前查看规则变更会带来什么影响的方式」."
    "\n- Break a long English sentence at its clauses, with 。 and ，."
)
_ZH_HANT_REGISTER = (
    "\n- Plain spoken 白話, as an engineer explains their own code to a colleague. Not 書面語, not 翻譯腔."
    "\n- Lead with the verb: 「先解析，再判斷」, not 「進行解析之後作出判斷」."
    "\n- Drop 進行、作出、實現 where a bare verb says it."
    "\n- Use 被 only when the doer is unknown: 「程式會略過空行」, not 「空行會被程式略過」."
    "\n- No English connective frames (「透過…的方式」「在…的情況下」「這就是…的原因」)."
    "\n- Break a long English sentence at its clauses, with 。 and ，."
)

# Calques show first in titles: an English modifier stack becomes a noun pile no one would say.
_ZH_TITLE = (
    "a phrase of 4 to 12 characters, verb-object (「读取银行对账单」) or a plain noun phrase "
    "(「脚注识别」), with no trailing punctuation. Not an English-ordered stack of modifiers: "
    "「去重时排除转账」, not 「转账感知去重」"
)
_ZH_HANT_TITLE = (
    "a phrase of 4 to 12 characters, verb-object (「讀取銀行對帳單」) or a plain noun phrase "
    "(「腳註識別」), with no trailing punctuation. Not an English-ordered stack of modifiers: "
    "「去重時排除轉帳」, not 「轉帳感知去重」"
)

_PROFILES: dict[str, DocLanguage] = {
    "en": DocLanguage(
        code="en", name="English", script=SPACED,
        title_rule="a sentence-case noun phrase of 3 to 6 words",
        prose_rule="",
    ),
    "zh-hans": DocLanguage(
        code="zh-Hans", name="Simplified Chinese / 简体中文", script=LOGOGRAPHIC,
        title_rule=_ZH_TITLE,
        prose_rule=_CJK_PUNCT + _ZH_HANS_REGISTER,
    ),
    "zh-hant": DocLanguage(
        code="zh-Hant", name="Traditional Chinese / 繁體中文", script=LOGOGRAPHIC,
        title_rule=_ZH_HANT_TITLE,
        prose_rule=_CJK_PUNCT + _ZH_HANT_REGISTER,
    ),
    "ja": DocLanguage(
        code="ja", name="Japanese / 日本語", script=LOGOGRAPHIC,
        title_rule="a noun phrase of 4 to 16 characters (体言止め), with no trailing punctuation",
        prose_rule=_CJK_PUNCT + "\n- Write である/だ体, not です・ます体.",
    ),
    "ko": DocLanguage(
        code="ko", name="Korean / 한국어", script=HANGUL,
        title_rule="a noun phrase of 2 to 5 words, with no trailing punctuation",
        prose_rule="- Write the plain declarative form (해라체, -다).",
    ),
}

# Names the model recognizes, for tags the generic profile fits.
_GENERIC_NAMES: dict[str, str] = {
    "ar": "Arabic / العربية", "cs": "Czech / Čeština", "de": "German / Deutsch",
    "es": "Spanish / Español", "fi": "Finnish / Suomi", "fr": "French / Français",
    "he": "Hebrew / עברית", "hi": "Hindi / हिन्दी", "id": "Indonesian",
    "it": "Italian / Italiano", "nl": "Dutch / Nederlands", "pl": "Polish / Polski",
    "pt": "Portuguese / Português", "pt-br": "Brazilian Portuguese / Português do Brasil",
    "ru": "Russian / Русский", "sv": "Swedish / Svenska", "th": "Thai / ไทย",
    "tr": "Turkish / Türkçe", "uk": "Ukrainian / Українська", "vi": "Vietnamese / Tiếng Việt",
}

# Overrides the workspace setting for one process.
ENV_VAR = "CODOC_DOC_LANGUAGE"


def _generic(code: str) -> DocLanguage:
    """A profile for any tag without a bespoke one: a model writes Norwegian well from the tag alone."""
    key = code.strip().casefold()
    name = _GENERIC_NAMES.get(key) or _GENERIC_NAMES.get(key.split("-")[0]) or code
    script = UNSPACED_ALPHA if key.split("-")[0] in ("th", "km", "lo", "my") else SPACED
    return DocLanguage(
        code=code, name=name, script=script,
        title_rule=("a noun phrase of 3 to 6 words"
                    if script is SPACED else
                    "a short noun phrase, with no trailing punctuation"),
        prose_rule="",
    )


# A BCP 47 tag. The language is written into a tracked file every clone reads, so the hub takes only a tag.
_TAG = re.compile(r"^[A-Za-z0-9]{1,8}(-[A-Za-z0-9]{1,8}){0,4}$")


def is_language_tag(code: str | None) -> bool:
    return bool(_TAG.match((code or "").strip()))


def resolve(code: str | None) -> DocLanguage:
    """The profile for a language tag, case-insensitive, falling back from ``zh-Hans-CN`` to ``zh-Hans`` to
    ``zh``; blank is English."""
    raw = (code or "").strip()
    if not raw:
        return _PROFILES["en"]
    key = raw.casefold().replace("_", "-")
    if key in _PROFILES:
        return _PROFILES[key]
    parts = key.split("-")
    for n in range(len(parts) - 1, 0, -1):
        if "-".join(parts[:n]) in _PROFILES:
            return _PROFILES["-".join(parts[:n])]
    if parts[0] == "zh":            # a bare "zh" is Simplified, the majority case
        return _PROFILES["zh-hant"] if any(
            p in ("hant", "tw", "hk", "mo") for p in parts) else _PROFILES["zh-hans"]
    return _generic(raw)


def workspace_doc_language(codoc_dir: str | Path | None) -> DocLanguage:
    """The doc language in force: ``CODOC_DOC_LANGUAGE`` > workspace config > English."""
    env = os.environ.get(ENV_VAR, "").strip()
    if env:
        return resolve(env)
    if codoc_dir is None:
        return _PROFILES["en"]
    return resolve(read_config(codoc_dir).get("doc_language"))


# The setting governs prose codoc originates; prose on the page follows the page, detected per text since
# an author may mix languages on purpose. Code spans are stripped first: a well-cited Chinese description
# carries long identifiers against a dozen Han characters and would measure as English.
_CODEISH = re.compile(r"`[^`]*`|\[[^\]]*\]\([^)]*\)|\bcodoc:[^\s)]+|https?://\S+")

# Share of a script's letters needed to call prose "in" that script.
SCRIPT_FLOOR = 0.30
# Much lower for an unspaced script: borrowing runs one way, and a Han word is one or two characters beside
# a ten-letter English term. "使用 tree-sitter 解析 Python 与 TypeScript。" is 16% Han and Chinese.
UNSPACED_FLOOR = 0.10
_MIN_UNSPACED_LETTERS = 2           # one stray Han name does not make English prose Chinese


def strip_code_spans(text: str) -> str:
    """``text`` with the spans that are always code blanked out."""
    return _CODEISH.sub(" ", text or "")


def prose_script(text: str) -> ScriptClass | None:
    """The script ``text``'s prose is written in, or None for no signal (callers keep what they had)."""
    stripped = strip_code_spans(text)
    mix = script_mix(stripped)
    if not mix:
        return None
    letters = sum(1 for ch in stripped if ch.isalpha())
    for name, frac in sorted(mix.items(), key=lambda kv: -kv[1]):
        script = _BY_NAME[name]
        if script is SPACED:
            continue
        if frac >= UNSPACED_FLOOR and frac * letters >= _MIN_UNSPACED_LETTERS:
            return script
    name, frac = max(mix.items(), key=lambda kv: kv[1])
    return _BY_NAME[name] if frac >= SCRIPT_FLOOR else None


# Han is shared by Chinese and Japanese; only kana and Hangul name a language.
_KANA = ((0x3040, 0x30FF), (0x31F0, 0x31FF))


def _decisive_tag(text: str) -> str | None:
    """A language tag the script alone proves, or None (as for bare Han)."""
    for ch in text or "":
        cp = ord(ch)
        if any(lo <= cp <= hi for lo, hi in _KANA):
            return "ja"
        if script_of(ch) is HANGUL:
            return "ko"
    return None


def prose_letters(text: str) -> int:
    """Letters of prose in ``text``, code spans excluded: the evidence a language check needs."""
    return sum(1 for ch in strip_code_spans(text) if ch.isalpha())


def detect_prose_language(text: str, default: DocLanguage) -> DocLanguage:
    """The language ``text`` appears to be in, by script, else ``default``: it tells Chinese from English,
    not French from Spanish, which is the prompt's job."""
    script = prose_script(text)
    if script is None:
        return default
    # Checked even when the script agrees: a Japanese sentence in a Chinese tree is LOGOGRAPHIC too.
    decisive = _decisive_tag(strip_code_spans(text))
    if decisive:
        return _PROFILES[decisive]
    if script is default.script:
        return default
    # A Latin revision inside a Chinese tree is English, not some other spaced language.
    if script is SPACED:
        return _PROFILES["en"]
    for lang in _PROFILES.values():
        if lang.script is script:
            return lang
    return default


def prompt_directive(lang: DocLanguage, *, for_code_agent: bool = False) -> str:
    """The prompt block naming the language to author in; empty for English.

    Never translating code matters most: a translated ``codoc:`` target names a binding that does not exist.
    ``for_code_agent`` is for the realize prompt, whose source code follows the repository's language.
    """
    if lang.is_default:
        return ""
    no_code = ("- Never translate code. Identifiers, symbol paths, file paths, type names, `codoc:` link "
               "targets and anything in backticks stay exactly as in the code. A translated symbol names "
               "a binding that does not exist.")
    if for_code_agent:
        lines = [
            f"The intent below is in {lang.name}. What you write back to the tree (a `codoc_reflect` "
            f"title, description or rationale) is in {lang.name} too.",
            "",
            no_code,
            "- Source code is not translated either. Identifiers, comments and docstrings follow the "
            "language the neighbouring files use.",
        ]
    else:
        lines = [
            f"Write in {lang.name}. This prompt's instructions and examples are in English; do not "
            "copy their language.",
            "",
            no_code,
            f"- New prose is in {lang.name}: a new node's title and description, and a rationale.",
            f"- An amend keeps the language of the text it changes, even when that is not {lang.name}. "
            "Read it from the existing description.",
            "- Technical terms, library and API names stay in the form readers of this code use, usually "
            "English. Do not translate them, and do not switch a sentence to English because it holds one.",
            f"- A new title is {lang.title_rule}.",
            "- JSON field names and enum values stay in English.",
        ]
    if lang.prose_rule:
        lines.append(lang.prose_rule)
    if not for_code_agent:
        lines.append("- No double-quote character (`\"`) in a value. Where the language wants quotation "
                     "marks, use its own (「」, 《》, «», „“).")
    return "\n".join(["## Authoring language", "", *lines])
