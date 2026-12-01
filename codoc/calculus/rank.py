"""Block order keys: fractional indexing over a base-62 alphabet. Keys never end in the
zero digit, so every value has one spelling.
"""

from __future__ import annotations

# ASCII order, so string comparison is numeric comparison in Python and SQLite alike.
# Do not reorder: every persisted key is read against these indices.
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
BASE = len(ALPHABET)
_INDEX = {c: i for i, c in enumerate(ALPHABET)}

# Mid-alphabet, so the first prepend and the first append are both cheap.
START = ALPHABET[BASE // 2]


class RankError(ValueError):
    """Bounds out of order."""


def valid(key) -> bool:
    """A key this module could have produced."""
    return isinstance(key, str) and bool(key) and all(c in _INDEX for c in key) and key[-1] != ALPHABET[0]


def _digit(key: str, i: int, default: int) -> int:
    return _INDEX[key[i]] if i < len(key) else default


def between(a: str = "", b: str = "") -> str:
    """A key strictly between ``a`` and ``b``; ``""`` is unbounded."""
    if a and b and a >= b:
        raise RankError(f"between() needs a < b, got {a!r} and {b!r}")

    out: list[str] = []
    i = 0
    bounded = bool(b)
    while True:
        lo = _digit(a, i, 0)
        hi = _digit(b, i, BASE) if bounded else BASE
        if hi - lo > 1:
            # Never the zero digit: hi > lo + 1 >= 1.
            out.append(ALPHABET[(lo + hi) // 2])
            return "".join(out)
        # Once hi is one above lo, every deeper digit is below it: b stops constraining.
        out.append(ALPHABET[lo])
        if hi != lo:
            bounded = False
        i += 1


def append_after(last: str = "") -> str:
    """The next key after ``last`` with nothing above it. Steps the last digit, so a
    list built by appending grows keys far slower than ``between(last, "")``."""
    if not last:
        return START
    tail = _INDEX[last[-1]]
    if tail + 1 < BASE:
        return last[:-1] + ALPHABET[tail + 1]
    return last + START
