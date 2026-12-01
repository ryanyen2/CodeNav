"""Identities: an op is ``"<session>:<seq>"``, a character ``(op, k)``; blocks and plans
carry random ids. On the wire a character is ``["<op>", k]`` or ``START`` / ``END``.
"""
from __future__ import annotations

import secrets

OpId = str
BlockId = str
CharRef = tuple[OpId, int]

START = "START"   # before the first character / block
END = "END"       # after the last character


def new_session_id() -> str:
    return "s-" + secrets.token_hex(6)


def new_block_id() -> str:
    return "b-" + secrets.token_hex(6)


def new_plan_id() -> str:
    return "p-" + secrets.token_hex(6)


def new_batch_id() -> str:
    return "t-" + secrets.token_hex(6)


def op_id(session: str, seq: int) -> OpId:
    return f"{session}:{seq}"


def ref_from_json(v) -> CharRef | str:
    """Raises ``ValueError``."""
    if v == START or v == END:
        return v
    if isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[0], str):
        return (v[0], int(v[1]))
    raise ValueError(f"not a character reference: {v!r}")


def ref_to_json(r: CharRef | str):
    return r if isinstance(r, str) else [r[0], r[1]]


# The actor grammar is closed: ``human:<who>``, ``agent:<which>``, ``translator:<lang>``,
# ``loop`` and ``import`` (a snapshot's ops). Everything decides by kind.
LOOP = "loop"
IMPORT = "import"
ACTOR_KINDS = frozenset({"human", "agent", "translator", LOOP, IMPORT})


def actor_kind(actor: str) -> str:
    """``human`` | ``agent`` | ``translator`` | ``loop`` | ``import`` | ``unknown``."""
    kind = actor.partition(":")[0]
    return kind if kind in ACTOR_KINDS else "unknown"


def is_human(actor: str) -> bool:
    return actor_kind(actor) == "human"


# Not a person: trunk and plans, no verdict. REWRITERS rewrite prose on their own, so
# ``ingest`` refuses to let them drop a person's mark; an import has no marks to drop.
MACHINE_KINDS = frozenset({"agent", "translator", LOOP, IMPORT})
REWRITERS = frozenset({"agent", LOOP, "translator"})
