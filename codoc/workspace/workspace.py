"""``Workspace``: a ``.codoc`` directory opened as the applier (docs/concurrency.md, Sessions and Replay).

Batches are not atomic: a conflicting op is recorded and the rest still applies (a plan whose third
paragraph fails to ingest keeps its first two). A caller that needs all-or-nothing checks first.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field, replace
from pathlib import Path

from codoc.calculus import ops as K
from codoc.calculus.apply import apply, replay_recorded
from codoc.calculus.derive import HELD, block_written_by, phase
from codoc.calculus.doc import is_one_line, is_source_field
from codoc.calculus.ids import MACHINE_KINDS, actor_kind, new_batch_id, new_plan_id, new_session_id, op_id
from codoc.calculus.ingest import Ingest, as_plan_bodies, ingest, resolve_pending_refs, strike_bodies
from codoc.calculus.ops import Op, frontier_union
from codoc.calculus.store import Store
from codoc.calculus.text import SUGGEST_DEL, AnchorError
from codoc.workspace import inbox as I
from codoc.workspace import log as L
from codoc.workspace.clock import Clock
from codoc.workspace.roles import SUGGEST, Roles, deleted_ops, is_comment_op, own_plan_words

# The fraction of a block a machine may delete on the trunk before its write becomes a plan
# (docs/concurrency.md, The machine gate).
GATE_MACHINE = 0.5
GATE_HUMAN = 0.15


class Workspace:
    def __init__(self, codoc_dir: str | Path, *, roles: Roles | None = None,
                 session: str | None = None, readonly: bool = False) -> None:
        self.codoc_dir = Path(codoc_dir)
        self.session = session or new_session_id()
        self.roles = roles or Roles.load(self.codoc_dir)
        # The clock's node is the session id: unique per writer, and it names no machine in a tracked log.
        self.clock = Clock(self.session)
        self.store = Store(policy=self.roles.policy)
        self.problems: list[L.LogProblem] = []
        self.torn: list[L.SessionFile] = []
        # (actor, batch) → the plan this workspace opened for a contributor's edit or a demoted machine write.
        self._opened_plans: dict[tuple[str, str], str] = {}
        self._inbox_offsets: dict[str, int] = I.read_offsets(self.codoc_dir)
        if not readonly:
            I.rotate_acks(self.codoc_dir)
        self._acked: dict[str, dict[str, str]] = I.acked(self.codoc_dir)   # client → cid → op id
        self._logged: dict[str, dict[str, str]] = {}  # client → cid → first op id, as the logs record it
        self._answering: tuple[str, str] | None = None  # (client, cid) of the submission being applied
        self._sent_text: dict[str, str] = {}      # cid → the insert's text as the client counted it
        self.head: tuple[str, str] | None = None        # (sha, branch) this session writes under (follow_disk)
        self._loaded: dict[str, tuple[int, int]] = {}   # the other log files the store was built from
        self.rebuild()
        self.readonly = readonly
        self.seq = 0
        # A read-only open (an MCP read, `codoc status`) writes nothing, and `submit` refuses.
        self.writer = None if readonly else L.SessionWriter(self.codoc_dir, self.session, self.clock.tick())
        if not readonly:
            self._answer_logged()

    def rebuild(self) -> None:
        """Replay every valid log on disk into a fresh store (I6): the snapshot, then every op outside its
        frontier, as recorded."""
        # Taken before the files are read, so a write landing during the read is seen at the next look.
        self._loaded = self._other_logs()
        self.store = Store(policy=self.roles.policy)
        self.problems = []
        self.torn = []
        self._logged = {}
        files = []
        for p in L.list_sessions(self.codoc_dir):
            f = L.read_session(p)
            self.problems.extend(f.problems)
            if f.torn_tail is not None:
                self.torn.append(f)
            if f.valid:
                files.append(f)
                for (client, cid), oid in f.subs.items():
                    self._logged.setdefault(client, {}).setdefault(cid, oid)
        exclude = None
        snaps = [L.read_session(p) for p in L.list_snapshots(self.codoc_dir)]
        for s in snaps:
            self.problems.extend(s.problems)
        valid = [s for s in snaps if s.valid]
        # Of two folds a merge brought, the one covering more is the state (a tie goes to the later name),
        # so every clone that merges the same files picks the same.
        snap = max(valid, key=lambda s: (sum((s.header.get("frontier") or {}).values()), s.path.name), default=None)
        if len(snaps) > 1:
            # The other fold's log is archived; replay it past the chosen frontier rather than lose its work.
            others = ", ".join(s.path.name for s in snaps if s is not snap)
            self.problems.append(L.LogProblem(str(snap.path if snap else snaps[-1].path), 1, (
                f"{len(snaps)} snapshots: {others} was folded by another clone; "
                "replaying its archived log. Re-fold once, on one branch.")))
            for p in L.list_archived(self.codoc_dir):
                f = L.read_session(p)
                if f.valid and not f.header.get("snapshot"):
                    files.append(f)
        if snap is not None:
            exclude = snap.header.get("frontier") or {}
            for op in snap.ops:
                self._replay_one(op)
            # The folded ops are in this state, so the frontier says so, or a later watermark would read
            # settled work as uncovered.
            self.store.frontier = frontier_union(self.store.frontier, exclude)
        for op in L.replay_order(files, exclude):
            self._replay_one(op)

    def _replay_one(self, op: Op) -> None:
        """Replay one recorded op (``apply.replay_recorded``), advancing the clock past it. An op recorded
        as applied that conflicts here (two forks wrote into one plan) is reported in ``problems``."""
        self.clock.observe(op.at)
        got = replay_recorded(self.store, op)
        if op.conflict is None and got.conflict is not None:
            self.problems.append(L.LogProblem(
                op.id, 0, f"{op.kind} by {op.actor} applied when it was written and "
                          f"conflicts on this merge ({got.conflict}); those words are not in this tree"))

    def _mint(self, kind: str, target: dict, payload: dict, *, actor: str, batch: str,
              plan: str | None = None, base: dict | None = None, caused_by: str | None = None) -> Op:
        self.seq += 1
        return Op(id=op_id(self.session, self.seq), at=self.clock.tick(), actor=actor, batch=batch,
                  kind=kind, target=dict(target), payload=dict(payload), base=dict(base or {}),
                  plan=plan, caused_by=caused_by)

    def _apply(self, op: Op, *, answers: bool = True) -> Op:
        """Apply and log one op, naming the submission being applied unless the applier writes it on its
        own account (``answers=False``)."""
        if self.writer is None:
            raise RuntimeError("read-only workspace: submit through daemon.client")
        apply(self.store, op)
        self.writer.append(op, self._answering if answers else None)
        return op

    def submit(self, bodies: list[dict], *, actor: str, batch: str | None = None, plan: str | None = None,
               base: dict | None = None, caused_by: str | None = None) -> list[Op]:
        """Mint, apply and log op bodies ``{kind, target, payload}``. An anchor ``["$ins", i, k]`` names the
        k-th character of the i-th ``text.insert`` in ``bodies``."""
        batch = batch or new_batch_id()
        out: list[Op] = []
        insert_ids: list[str] = []
        for b in bodies:
            payload = dict(b.get("payload", {}))
            resolve_pending_refs(payload, insert_ids)
            op = self._apply(self._mint(b["kind"], b.get("target", {}), payload, actor=actor, batch=batch,
                                        plan=b.get("plan", plan), base=base, caused_by=b.get("caused_by", caused_by)))
            if b["kind"] == K.TEXT_INSERT:
                insert_ids.append(op.id)
            out.append(op)
        self._sync()
        return out

    def open_plan(self, *, actor: str, kind: str = "edit", target: str | None = None, note: str = "",
                  pid: str | None = None) -> str:
        pid = pid or new_plan_id()
        self.submit([{"kind": K.PLAN_OPEN, "target": {"pid": pid},
                      "payload": {"kind": kind, "target": target, "note": note}}], actor=actor, batch=pid)
        return pid

    def plan_ingest(self, bid: str, path: str, *, base_text: str, new_md: str, actor: str,
                    trunk: bool = True, plan: str | None = None) -> Ingest:
        """The boundary diff, not applied. ``trunk``: a machine may not drop a person's mark there.

        A field holding another open plan's inserted words is refused (``open_plan``): the writer was shown
        the text without them, so its diff would delete them.
        """
        block = self.store.blocks.get(bid)
        if block is None:
            return Ingest(refused="no_block")
        if not block.live:
            return Ingest(refused="dead_block")
        if path not in block.layout.text:
            return Ingest(refused="not_text")
        text = block.text(path)
        if any(s.live and s.plan != plan and s.plan in self.store.open_plans for s in text.segs):
            return Ingest(refused="open_plan")
        return ingest(text, bid=bid, path=path, base_text=base_text, new_md=new_md, actor=actor,
                      trunk=trunk, multiline=not is_one_line(block.kind), raw=is_source_field(block.kind, path))

    def commit_ingest(self, res: Ingest, *, actor: str, plan: str | None = None, batch: str | None = None,
                      base: dict | None = None, caused_by: str | None = None) -> list[Op]:
        """Apply a computed ingest as one batch, under ``plan`` if given (deletes become ``suggest_del``),
        with the frontier the diff ran at as ``base``."""
        if res.refused:
            return []
        bodies = as_plan_bodies(res.bodies, plan) if plan else res.bodies
        return self.submit(bodies, actor=actor, plan=plan, batch=batch or plan,
                           base=base if base is not None else dict(self.store.frontier), caused_by=caused_by)

    def ingest(self, bid: str, path: str, *, base_text: str, new_md: str, actor: str, base: dict | None = None,
               plan: str | None = None, caused_by: str | None = None, batch: str | None = None,
               derived: bool = False) -> tuple[Ingest, list[Op]]:
        """``plan_ingest`` then ``commit_ingest``. A machine write the gate refuses (``_must_propose``)
        becomes a plan of that actor's.

        ``derived`` content was read off the code (the lift's diagram) and holds no words anyone meant, so
        it is not gated.
        """
        res = self.plan_ingest(bid, path, base_text=base_text, new_md=new_md, actor=actor, trunk=plan is None,
                               plan=plan)
        opened = None
        if plan is None and not derived and (why := self._must_propose(bid, actor, res)):
            plan = opened = self._plan_for(actor, batch or bid, bid, why)
            if plan is not None:
                batch = batch or plan
                res = self.plan_ingest(bid, path, base_text=base_text, new_md=new_md, actor=actor, trunk=False,
                                       plan=plan)
        if res.refused:
            self._withdraw_if_empty(opened)
            return res, []
        ops = self.commit_ingest(res, actor=actor, plan=plan, batch=batch, base=base, caused_by=caused_by)
        if not ops:
            self._withdraw_if_empty(opened)
        return res, ops

    def amend(self, fid: str, *, rewrites: list[tuple], bodies: list[dict] = (), strikes: list[str] = (),
              actor: str, note: str = "", caused_by: str | None = None, batch: str | None = None,
              structural: bool = False, whole: bool = False, join: str | None = None) -> "Amended":
        """A machine's repair of one feature, decided once: on the trunk only when it is all rewording of
        a feature with no pending intent that passes ``_must_propose``, otherwise one plan.

        ``rewrites`` are ``(bid, path, new_md, base_text | None)`` (None: the current text); ``bodies`` add
        or re-kind blocks; ``strikes`` propose removing blocks. A refused rewrite is reported, and with
        ``whole`` nothing lands. ``join`` is the actor's open plan to use when a plan is needed. Everything
        lands as one batch.
        """
        out = Amended()
        store = self.store
        held = fid in store.blocks and phase(store, fid) in HELD
        need_plan = held or structural or bool(strikes)
        base = dict(store.frontier)
        computed: list[Ingest] = []
        for bid, path, new_md, base_text in rewrites:
            if base_text is None:
                base_text = self._live_text(bid, path)
            ing = self.plan_ingest(bid, path, base_text=base_text, new_md=new_md, actor=actor, trunk=not need_plan)
            if join and ing.refused == "open_plan":
                need_plan = True
                ing = self.plan_ingest(bid, path, base_text=base_text, new_md=new_md, actor=actor, trunk=False, plan=join)
            if self._must_propose(bid, actor, ing):
                need_plan = True
                if ing.refused:
                    ing = self.plan_ingest(bid, path, base_text=base_text, new_md=new_md, actor=actor, trunk=False)
            if ing.refused:
                out.refused.append((bid, ing.refused))
            elif not ing.unchanged:
                computed.append(ing)
        if not (computed or bodies or strikes) or (whole and out.refused):
            return out
        if need_plan and join:
            out.plan = join
        elif need_plan:
            out.plan = batch = self.open_plan(actor=actor, kind="edit", target=fid,
                                              note=note or ("the document has pending intent" if held else "a larger repair"))
            out.ops.append(store.by_id[store.plans[out.plan].opened_by])
        batch = batch or new_batch_id()
        for ing in computed:
            out.ops += self.commit_ingest(ing, actor=actor, plan=out.plan, batch=batch, base=base,
                                          caused_by=caused_by)
        tail = list(bodies) + (strike_bodies(store, list(strikes), out.plan) if out.plan else [])
        if tail:
            out.ops += self.submit(tail, actor=actor, plan=out.plan, batch=batch, caused_by=caused_by)
        return out

    def propose(self, *, actor: str, kind: str, target: str | None, note: str, build: bool = False,
                bodies: list[dict] = (), rewrites: list[tuple] = (), strikes: list[str] = (),
                caused_by: str | None = None, pid: str | None = None) -> "Amended":
        """A machine's plan holding ``bodies``, ``rewrites`` and ``strikes``, taken back when nothing lands
        under it (a delete plan stays: accepting it is the deletion). ``out.plan`` is None when none stands."""
        out = Amended()
        pid = pid or new_plan_id()
        # Fail a malformed submission before anything lands: a half-written plan would stay.
        if any(not isinstance(md, str) or not (base is None or isinstance(base, str)) for _, _, md, base in rewrites):
            raise TypeError("a rewrite's new_md and base_text are strings")
        struck = strike_bodies(self.store, list(strikes), pid) if strikes else []
        opened = self.submit([{"kind": K.PLAN_OPEN, "target": {"pid": pid}, "payload": {
            "kind": kind, "target": target, "note": note, **({"build": True} if build else {})}}],
            actor=actor, batch=pid, caused_by=caused_by)[0]
        if opened.conflict:
            out.refused.append(("", f"plan.open: {opened.conflict}"))
            return out
        out.plan, landed = pid, []
        try:
            if bodies:
                landed += self.submit(list(bodies), actor=actor, plan=pid, batch=pid, caused_by=caused_by)
            for bid, path, new_md, base_text in rewrites:
                if base_text is None:
                    base_text = self._live_text(bid, path)
                res, ops = self.ingest(bid, path, base_text=base_text, new_md=new_md, actor=actor, plan=pid,
                                       batch=pid, caused_by=caused_by)
                if res.refused:
                    out.refused.append((bid, res.refused))
                landed += ops
            if struck:
                landed += self.submit(struck, actor=actor, plan=pid, batch=pid, caused_by=caused_by)
        finally:
            if kind != "delete":
                self._withdraw_if_empty(pid)
        out.refused += [(o.target.get("bid", ""), o.conflict) for o in landed if o.conflict]
        if pid not in self.store.open_plans:
            out.plan = None
        else:
            out.ops = [opened] + [o for o in landed if not o.conflict]
        return out

    def _live_text(self, bid: str, path: str) -> str:
        block = self.store.blocks.get(bid)
        return block.text(path).live_text() if block is not None and path in block.layout.text else ""

    def _must_propose(self, bid: str, actor: str, res: Ingest) -> str | None:
        """Why this machine write may not land on the trunk, or None (docs/concurrency.md, The machine gate)."""
        if actor_kind(actor) not in MACHINE_KINDS:
            return None
        if res.refused:
            return "it would drop a mark the person placed" if res.refused.startswith("would_drop_human_") else None
        if res.unchanged:
            return None
        fid = self.store.feature_of(bid)
        if fid and phase(self.store, fid) in HELD:
            return "the document has pending intent"
        human = block_written_by(self.store, bid) == "human"
        if actor_kind(actor) == "translator":       # replaces every word: whose words they were decides
            return "a translation of a person's words" if human else None
        return "a larger repair" if res.deleted_fraction > (GATE_HUMAN if human else GATE_MACHINE) else None

    def drain_inbox(self, identity=I.actor_for) -> list[Op]:
        """Apply every new submission from every client exactly once, in append order (``at``; every
        client appends on this machine), and ack each. ``identity(client, codoc_dir)`` names the actor; a
        client with none is not read. A submission the logs already record is acked from the log, not
        applied again. A submission that raises is acked with the error, so no line blocks the next.
        """
        queues = []
        offsets = dict(self._inbox_offsets)
        for client in I.clients(self.codoc_dir):
            actor = identity(client, self.codoc_dir)
            if actor is None:
                continue
            lines = I.read_inbox(self.codoc_dir, client, offsets.get(client, 0))
            queues.append([(line.sub.at if line.sub else 0.0, client, actor, line) for line in lines])
            if lines:
                offsets[client] = lines[-1].end
        todo: list[tuple[str, str, I.Submission]] = []
        taken: set[tuple[str, str]] = set()
        for _, client, actor, line in heapq.merge(*queues, key=lambda q: q[0]):
            if line.sub is None:
                I.ack(self.codoc_dir, client, line.cid, error=line.error)
                continue
            cid = line.sub.cid
            if (client, cid) in taken or self._answered(client, cid):
                continue
            taken.add((client, cid))
            todo.append((client, actor, line.sub))
        out: list[Op] = []
        for got in self.apply_submissions(todo, on_applied=lambda client, s, got: I.ack(
                self.codoc_dir, client, s.cid, got.ops[0] if got.ops else None, error=got.conflict,
                status=got.status)):
            out.extend(got.ops)
        if offsets != self._inbox_offsets:
            self._inbox_offsets = offsets
            I.write_offsets(self.codoc_dir, offsets)
        return out

    def _answered(self, client: str, cid: str) -> bool:
        """Whether ``cid`` was acked, or its ops are logged (the applier stopped before the ack), in which
        case it is acked now from the log."""
        acked = self._acked.setdefault(client, {})
        if cid in acked:
            return True
        logged = self._logged.get(client, {}).get(cid)
        if logged is None:
            return False
        I.ack(self.codoc_dir, client, cid, self.store.by_id.get(logged))
        acked[cid] = logged
        return True

    def _answer_logged(self) -> None:
        """Ack every undrained submission the logs already record, before a fold archives that log or a
        drain applies it twice."""
        for client in self._logged:
            for line in I.read_inbox(self.codoc_dir, client, self._inbox_offsets.get(client, 0)):
                if line.sub is not None:
                    self._answered(client, line.sub.cid)

    def apply_submissions(self, subs: list[tuple[str, str, I.Submission]], on_applied=None) -> list["Applied"]:
        """Apply ``(client, actor, submission)`` triples in order, then take back every plan this workspace
        opened for them that nothing landed under. ``on_applied(client, sub, applied)`` runs after each."""
        before = set(self.store.plans)
        out = []
        for client, actor, s in subs:
            out.append(got := self.apply_submission(client, actor, s))
            if on_applied is not None:
                on_applied(client, s, got)
        for pid in (set(self.store.plans) - before) & set(self._opened_plans.values()):
            self._withdraw_if_empty(pid)
        self._sync()
        return out

    def _withdraw_if_empty(self, pid: str | None) -> None:
        """Take back an open plan nothing landed under, so nobody is asked for a verdict on nothing."""
        plan = self.store.open_plans.get(pid or "")
        if plan is None or plan.ops:
            return
        self._apply(self._mint(K.PLAN_REJECT, {"pid": plan.id}, {}, actor=plan.actor, batch=plan.id), answers=False)
        self._opened_plans = {k: v for k, v in self._opened_plans.items() if v != plan.id}

    def _as_strike(self, actor: str, s: I.Submission) -> I.Submission:
        """A suggester's ``text.delete`` as a ``suggest_del`` in their plan, since a plan never kills; not
        for their own plan's words, which are theirs to take back, or inside a comment, which is trunk."""
        if s.kind != K.TEXT_DELETE or s.plan or self.roles.role(actor) != SUGGEST \
                or is_comment_op(self.store, s.kind, s.target, s.payload):
            return s
        if own_plan_words(self.store, actor, deleted_ops(self.store, s.target, s.payload)):
            return s        # their own plan's words: a real delete, not a strike of a strike
        if "segments" in s.payload:
            payload = self._strike_segments(s.target, s.payload["segments"])
        elif "from" in s.payload and "to" in s.payload:
            payload = {"kind": SUGGEST_DEL, "attrs": {}, "start": s.payload["from"], "end": s.payload["to"], "on": True}
        else:
            return s
        if payload is None:
            return s        # names nothing live here: the applier reports why
        return I.Submission(cid=s.cid, kind=K.TEXT_MARK, target=dict(s.target), payload=payload,
                            batch=s.batch, plan=s.plan, base=s.base, caused_by=s.caused_by)

    def _strike_segments(self, target: dict, segments) -> dict | None:
        """A ``suggest_del`` over exactly the live characters ``segments`` names, listed in ``chars`` so a
        word typed between them since is not struck."""
        try:
            chars = [(str(op), int(k0) + i) for op, k0, n in segments for i in range(int(n))]
            block, path = self.store.locate_char(chars[0], (str(target.get("bid") or ""), str(target.get("path") or "text")))
        except (AnchorError, IndexError, TypeError, ValueError):
            return None
        text = block.text(path)
        live = [c for c in chars if text.holds(c) and text.segs[text.locate(c)[0]].live]
        if not live:
            return None
        live.sort(key=text.locate)
        return {"kind": SUGGEST_DEL, "attrs": {"chars": ",".join(f"{op}:{k}" for op, k in live)},
                "start": list(live[0]), "end": list(live[-1]), "on": True}

    def _plan_for(self, actor: str, batch: str, bid: str, note: str) -> str | None:
        """The plan this actor's writes ride in, opened on demand. An open edit plan of theirs on the same
        block is reused: the editor flushes every 350 ms, and a plan per flush is a verdict per flush."""
        key = (actor, batch)
        pid = self._opened_plans.get(key)
        plan = self.store.plans.get(pid or "")
        if plan is not None and plan.status == "open":
            return pid
        if bid:
            # An `edit` plan only: a repair filed under a delete plan would share its verdict.
            for p in reversed(list(self.store.open_plans.values())):
                if p.actor == actor and p.target == bid and p.kind == "edit":
                    self._opened_plans[key] = p.id
                    return p.id
        pid = new_plan_id()
        opened = self._apply(self._mint(K.PLAN_OPEN, {"pid": pid},
                                        {"kind": "edit", "target": bid if bid in self.store.blocks else None,
                                         "note": note}, actor=actor, batch=pid), answers=False)
        if opened.conflict:
            return None
        self._opened_plans[key] = pid
        return pid

    def _suggester_plan(self, actor: str, kind: str, target: dict, payload: dict, batch: str) -> str | None:
        """The plan a suggester's untagged edit rides in, which the browser cannot know it needs. A comment
        needs none; what cannot be planned is left untagged for the policy to refuse."""
        if self.roles.role(actor) != SUGGEST or kind not in K.PLANNABLE:
            return None
        if is_comment_op(self.store, kind, target, payload):
            return None
        return self._plan_for(actor, batch, str(target.get("bid") or target.get("into") or ""), "suggested from the hub")

    def apply_submission(self, client: str, actor: str, s: I.Submission) -> "Applied":
        """Apply one client submission as ``actor``; total, so one that raises is refused with the error.
        Its first op is remembered under the client id, so a later ``["$cid", cid, k]`` anchor resolves."""
        acked = self._acked.setdefault(client, {})
        self._answering = (client, s.cid)
        try:
            got = self._apply_one(actor, s, acked)
        except Exception as e:  # noqa: BLE001 (the applier is total; so is the drain)
            got = Applied(conflict=f"refused: {e!r}")
        finally:
            self._answering = None
        if got.conflict is None and got.ops:
            got.conflict = got.ops[0].conflict
        acked[s.cid] = got.ops[0].id if got.ops else ""
        return got

    def _apply_one(self, actor: str, s: I.Submission, acked: dict[str, str]) -> "Applied":
        first = self.store.batch_first.get(s.batch) if s.batch else None
        if first is not None and self.store.ops[first].actor != actor:
            # An undo of a batch inverts every op in it, so nobody's op joins another actor's batch.
            s = replace(s, batch="")
        batch = s.batch or new_batch_id()
        if s.caused_by and actor_kind(actor) not in MACHINE_KINDS:
            # `settle` reads `caused_by` as "what that hand-off produced"; only a machine may assert it.
            s = replace(s, caused_by=None)
        s = replace(s, payload=I.client_payload(self.store, s.kind, s.payload, actor, s.target))
        if s.kind == "amend":
            p = s.payload
            done = self.amend(str(s.target.get("fid") or ""), actor=actor, note=str(p.get("note") or ""), caused_by=s.caused_by,
                              rewrites=_rewrites(p),
                              bodies=p.get("bodies") or [], strikes=p.get("strikes") or [],
                              structural=bool(p.get("structural")))
            return Applied(done.ops, "; ".join(f"{b}: {why}" for b, why in done.refused) or None,
                           (f"plan:{done.plan}" if done.plan else "trunk") if done.ops else "unchanged")
        if s.kind == "propose":
            p = s.payload
            done = self.propose(actor=actor, kind=str(p.get("kind") or "edit"), target=p.get("target"), pid=s.target.get("pid"),
                                note=str(p.get("note") or ""), build=bool(p.get("build")), caused_by=s.caused_by,
                                bodies=p.get("bodies") or [], strikes=p.get("strikes") or [],
                                rewrites=_rewrites(p))
            return Applied(done.ops, "; ".join(f"{b}: {why}" if b else why for b, why in done.refused) or None,
                           f"plan:{done.plan}" if done.plan else "unchanged")
        if s.kind != "ingest":
            # Resolve first: `_as_strike` asks who minted the range, and a typo corrected within one flush
            # arrives as an insert plus a delete naming it by `$cid`.
            s = replace(s, payload=I.resolve_provisional(s.payload, acked, self._sent_text))
        s = self._as_strike(actor, s)
        plan = s.plan or self._suggester_plan(actor, s.kind if s.kind != "ingest" else K.TEXT_INSERT,
                                              s.target, s.payload, batch)
        if s.kind == "ingest":
            res, ops = self.ingest(s.target["bid"], s.target.get("path", "text"), base_text=s.payload["base_text"],
                                   new_md=s.payload["new_md"], actor=actor, plan=plan, caused_by=s.caused_by,
                                   batch=s.batch or None)
            return Applied(ops, res.refused, None if ops or res.refused else "unchanged")
        op = self._apply(self._mint(s.kind, s.target, s.payload, actor=actor, batch=batch,
                                    plan=plan, base=s.base, caused_by=s.caused_by))
        if s.kind == K.TEXT_INSERT and isinstance(s.payload.get("text"), str):
            self._sent_text[s.cid] = s.payload["text"]
        return Applied([op])

    def _sync(self) -> None:
        if self.writer is not None:
            self.writer.sync()

    def follow_disk(self, sha: str, branch: str) -> bool:
        """Make the store the one the logs on disk describe (I6); whether it rebuilt. When ``HEAD`` moved or
        git took the session file, start a new session: a file a commit may have recorded is never appended
        to again."""
        moved = self.head is not None and self.head != (sha, branch)
        self.head = (sha, branch)
        if moved or (self.writer is not None and not self.writer.intact()):
            self.rotate_session()
            self.rebuild()
            return True
        return self.catch_up()

    def catch_up(self) -> bool:
        """Rebuild when another log file appeared, vanished or changed (another writer, ``git stash pop``)."""
        if self._other_logs() == self._loaded:
            return False
        self.rebuild()
        return True

    def _other_logs(self) -> dict[str, tuple[int, int]]:
        """Every log file but this session's own, by size and mtime."""
        mine = f"{self.session}.jsonl"
        out = {}
        for p in L.log_dir(self.codoc_dir).glob("*.jsonl"):
            try:
                st = p.stat()
            except OSError:
                continue
            if p.name != mine:
                out[p.name] = (st.st_size, st.st_mtime_ns)
        return out

    def rotate_session(self) -> str:
        if self.writer is None:
            return self.session
        self.writer.close()
        self.session = self.clock.node = new_session_id()
        self.seq = 0
        self.writer = L.SessionWriter(self.codoc_dir, self.session, self.clock.tick())
        return self.session

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()


def _rewrites(payload: dict) -> list[tuple]:
    """A submission's ``rewrites`` as ``(bid, path, new_md, base_text | None)``."""
    return [(r["bid"], r.get("path", "text"), r["new_md"], r.get("base_text")) for r in payload.get("rewrites") or []]


@dataclass
class Amended:
    plan: str | None = None                                       # the plan it opened, when it did
    ops: list[Op] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)  # (bid, why)


@dataclass
class Applied:
    """What one submission became, as the ack carries it: its ops, why it was refused in whole or part,
    and an outcome that is not a refusal (``plan:<id>``, ``trunk``, ``unchanged``)."""
    ops: list[Op] = field(default_factory=list)
    conflict: str | None = None
    status: str | None = None

