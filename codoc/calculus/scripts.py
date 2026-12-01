"""Which characters belong to which writing script: the first evidence of a string's
language (``codoc.doclang``), and how ``ingest`` cuts text into tokens.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScriptClass:
    name: str
    # Mean characters per word (with the separator for spaced scripts): ports a
    # character budget across scripts.
    chars_per_word: float


SPACED = ScriptClass("spaced", chars_per_word=6.0)
LOGOGRAPHIC = ScriptClass("logographic", chars_per_word=2.0)          # Han + kana
UNSPACED_ALPHA = ScriptClass("unspaced_alpha", chars_per_word=5.0)    # Thai, Khmer, Lao, Myanmar
HANGUL = ScriptClass("hangul", chars_per_word=3.5)

# Diffed one character at a time. Hangul is spaced, but a syllable block is most of a word.
PER_CHARACTER = frozenset({LOGOGRAPHIC, UNSPACED_ALPHA, HANGUL})

# Disjoint ranges; anything unlisted is SPACED.
_RANGES: tuple[tuple[int, int, ScriptClass], ...] = (
    (0x3040, 0x30FF, LOGOGRAPHIC),    # hiragana + katakana
    (0x31F0, 0x31FF, LOGOGRAPHIC),    # katakana phonetic extensions
    (0x3400, 0x4DBF, LOGOGRAPHIC),    # CJK unified ext A
    (0x4E00, 0x9FFF, LOGOGRAPHIC),    # CJK unified
    (0xF900, 0xFAFF, LOGOGRAPHIC),    # CJK compatibility ideographs
    (0x20000, 0x3134F, LOGOGRAPHIC),  # CJK unified ext B…G
    (0x1100, 0x11FF, HANGUL),         # jamo
    (0x3130, 0x318F, HANGUL),         # compatibility jamo
    (0xA960, 0xA97F, HANGUL),         # jamo extended A
    (0xAC00, 0xD7AF, HANGUL),         # syllables
    (0x0E00, 0x0E7F, UNSPACED_ALPHA),  # thai
    (0x0E80, 0x0EFF, UNSPACED_ALPHA),  # lao
    (0x1000, 0x109F, UNSPACED_ALPHA),  # myanmar
    (0x1780, 0x17FF, UNSPACED_ALPHA),  # khmer
)


def script_of(ch: str) -> ScriptClass:
    cp = ord(ch)
    for lo, hi, cls in _RANGES:
        if lo <= cp <= hi:
            return cls
    return SPACED
