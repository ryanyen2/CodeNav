"""Who may write what: the roles table and the policy the applier runs (docs/concurrency.md, Roles and
authority). The policy reads only plans and who added a comment block, so ``validate-logs`` can judge a
log without the document it was written against."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from codoc.calculus import ops as K
from codoc.calculus.derive import first_message
from codoc.calculus.ids import LOOP, MACHINE_KINDS, actor_kind
from codoc.calculus.ops import Op
from codoc.calculus.store import Store
from codoc.calculus.text import COMMENT, AnchorError
from codoc.workspace.config import read_config
from codoc.workspace.inbox import hub_actor

OWNER = "owner"
SUGGEST = "suggest"
NONE = "none"                  # recorded on revocation: not a role, the absence of one
# The ops a comment is made of, besides the `block.add` that mints it.
_COMMENT_EDITS = frozenset({K.TEXT_INSERT, K.TEXT_DELETE, K.TEXT_RESTORE, K.TEXT_MARK, K.BLOCK_SET})


def _withdrawing_own_empty_plan(store: Store, op: Op) -> bool:
    """A reject of the actor's own open plan with nothing in it. ``plan.open`` has no inverse and only an
    owner may reject, so without this an empty plan would stand for ever."""
    if op.kind != K.PLAN_REJECT:
        return False
    plan = store.plans.get(str(op.target.get("pid") or ""))
    return plan is not None and plan.actor == op.actor and plan.status == "open" and not plan.ops


def deleted_ops(store: Store, target: dict, payload: dict) -> set[str]:
    """The ops that minted the characters a delete names. The drain uses it to tell a strike from a
    contributor taking back their own words; the policy never does."""
    if "segments" in payload:
        return {str(s[0]) for s in payload["segments"] or ()}
    try:
        start, end = _ref(payload["from"]), _ref(payload["to"])
        block, path = store.locate_char(start, (str(target.get("bid") or ""), str(target.get("path") or "text")))
        return {o for o, _ in block.text(path).live_chars_between(start, end)}
    except (AnchorError, KeyError, IndexError, TypeError, ValueError):
        return set()


def _ref(v) -> tuple[str, int]:
    return (str(v[0]), int(v[1]))


def own_plan_words(store: Store, actor: str, minted_by: set[str]) -> bool:
    """Whether every one of these characters came from an open plan of ``actor``'s."""
    if not minted_by:
        return False
    for oid in minted_by:
        minted = store.by_id.get(oid)
        plan = store.plans.get(minted.plan) if minted is not None and minted.plan else None
        if plan is None or plan.actor != actor or plan.status != "open":
            return False
    return True


def is_comment_op(store: Store, kind: str, target: dict, payload: dict) -> bool:
    """Whether this op writes a comment, which a suggester may do on the trunk: there is nothing to accept."""
    if kind == K.BLOCK_ADD:
        return payload.get("kind") == COMMENT
    if kind not in _COMMENT_EDITS:
        return False
    if kind == K.TEXT_MARK and payload.get("kind") == COMMENT:
        return True            # the anchor mark, which lives on the prose
    b = store.blocks.get(str(target.get("bid") or ""))
    return b is not None and b.kind == COMMENT


def _own_comment(store: Store, op: Op) -> bool:
    """Whether a contributor writing inside a comment is writing their own.

    Adding a comment (a reply) is free, and so is writing into one they added. Resolving a thread is its
    first message's author's (``derive.first_message``), and an anchor mark belongs to the message its
    ``attrs.block`` names: anything else answers for somebody else.
    """
    if op.kind == K.BLOCK_ADD:
        return True
    bid = str(op.target.get("bid") or "")
    if op.kind == K.TEXT_MARK and op.payload.get("kind") == COMMENT:
        attrs = op.payload.get("attrs")
        bid = str(attrs.get("block") or "") if isinstance(attrs, dict) else ""
    b = store.blocks.get(bid)
    if b is None or b.kind != COMMENT:
        return False
    if op.kind == K.BLOCK_SET and op.target.get("path") == "status":
        first = first_message(store, b)
        return first is not None and first.added_by == op.actor
    return b.added_by == op.actor


@dataclass
class Roles:
    """Actor → role, and the policy the applier runs.

    - ``owner`` / ``maintainer``: everything. A git person the table does not name is an owner.
    - ``machine`` (agents, the loop, translators, imports): no verdicts and no hand-offs;
      ``feature.realized`` only from the loop.
    - ``suggest`` (a hub sign-in, an unknown actor): ``plan.open``, ops in a plan of their own (the drain
      opens it and tags their trunk edits), and their own comments. Never ``bind.*``: an attach applies at
      once and widens the files the hub worker's agent may edit before any verdict.
    """
    table: dict[str, str] = field(default_factory=dict)
    default: str = SUGGEST

    @classmethod
    def load(cls, codoc_dir: str | Path) -> "Roles":
        return cls.from_config(read_config(codoc_dir))

    @classmethod
    def from_config(cls, cfg: dict) -> "Roles":
        roles = cfg.get("roles")
        return cls({str(k): str(v) for k, v in roles.items()} if isinstance(roles, dict) else {})

    def role(self, actor: str) -> str:
        if actor in self.table:
            return self.table[actor]
        kind = actor_kind(actor)
        if kind in MACHINE_KINDS:
            return "machine"
        # A git person can push to the repository, which is where trust in a merged log comes from; a hub
        # sign-in cannot.
        if kind == "human" and not actor.startswith(hub_actor("")):
            return OWNER
        return self.default

    def policy(self, store: Store, op: Op) -> str | None:
        role = self.role(op.actor)
        if role == NONE:
            # Removed: an inbox line drained after the revocation, or their pull request's logs, must not
            # fall through to the suggester's rights.
            return f"{op.actor} has no access"
        if role in (OWNER, "maintainer"):
            return None
        if role == "machine":
            if op.kind in K.OWNER_ONLY and not (op.kind == K.FEATURE_REALIZED and op.actor == LOOP) \
                    and not _withdrawing_own_empty_plan(store, op):
                return f"{op.actor} may not write {op.kind}"
            return None
        if op.kind == K.PLAN_OPEN:
            return None
        if op.kind.startswith("bind."):
            return f"{role} may not write {op.kind}"
        if _withdrawing_own_empty_plan(store, op):
            return None
        if is_comment_op(store, op.kind, op.target, op.payload):
            return None if _own_comment(store, op) else f"{role} may not change another person's comment"
        if op.plan:
            # Riding someone else's open plan would land a stranger's words when it is accepted.
            plan = store.plans.get(op.plan)
            if plan is not None and plan.actor == op.actor:
                return None
            return f"{role} may only write to its own plans"
        return f"{role} may only write plans"
