"""How a second process writes and reads: through the daemon's inbox, or as the applier
when no daemon owns the checkout (docs/concurrency.md, 1. Processes).

Two daemonless writers may coexist (the MCP server and `codoc accept`), so every apply
holds the applier lock per call and every read catches up with the other's log."""
from __future__ import annotations

import atexit
import json
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from codoc.calculus import ops as K
from codoc.calculus.ids import new_batch_id
from codoc.calculus.ingest import resolve_pending_refs
from codoc.daemon.pidfile import daemon_running
from codoc.daemon.publish import publish
from codoc.index.git import head
from codoc.loops.realize import settle_if_idle
from codoc.workspace import Workspace
from codoc.workspace import inbox as I
from codoc.workspace.inbox import Submission
from codoc.workspace.layout import APPLIER_LOCK, locked


def _actor(client: str, codoc_dir: Path) -> str:
    """The actor a client writes as, the same on the inbox and the applier path."""
    actor = I.actor_for(client, codoc_dir)
    if actor is None:
        raise ValueError(f"no identity for client {client!r}")
    return actor


# The MCP server applies in worker threads and releases from its signal handler, so a
# stop waits for the batch in flight. Reentrant: `applying` calls `release`.
_LOCK = threading.RLock()
_OWNED: dict[Path, Workspace] = {}


def _applier(codoc_dir: Path) -> Workspace:
    """This process's workspace for a checkout no daemon owns."""
    ws = _OWNED.get(codoc_dir)
    if ws is None:
        ws = _OWNED[codoc_dir] = Workspace(codoc_dir)
    return ws


class DaemonRunning(RuntimeError):
    """A daemon owns the checkout: submit to its inbox."""


@contextmanager
def applying(codoc_dir: Path):
    """The workspace under the applier lock, caught up with disk; apply and publish are one turn.

    Raises ``DaemonRunning`` when a daemon owns the checkout, asked under the lock: one
    that started while this process waited would never read what it applied."""
    with _LOCK, locked(codoc_dir / APPLIER_LOCK):
        if daemon_running(codoc_dir):
            release(codoc_dir)
            raise DaemonRunning(str(codoc_dir))
        ws = _applier(codoc_dir)
        ws.follow_disk(*head(codoc_dir.parent))
        yield ws


def release(codoc_dir: Path | None = None) -> None:
    """Close the workspaces this process holds, after any apply in flight."""
    with _LOCK:
        for key in ([codoc_dir] if codoc_dir is not None else list(_OWNED)):
            ws = _OWNED.pop(Path(key), None)
            if ws is not None:
                ws.close()


atexit.register(release)


def write(codoc_dir: str | Path, *, client: str, bodies: list[dict], root_dir: str | None = None,
          batch: str | None = None, plan: str | None = None, caused_by: str | None = None,
          wait_s: float = 3.0) -> list[dict]:
    """Submit op bodies as ``client`` in one batch; one ``{"cid", "op", "conflict", "status", "ops"}`` per body.

    ``op``/``conflict`` are None when no ack arrived within ``wait_s``."""
    batch = batch or new_batch_id()
    subs: list[Submission] = []
    insert_cids: list[str] = []
    for b in bodies:
        cid = _cid(client)
        payload = dict(b.get("payload", {}))
        # The applier resolves ["$cid", cid, k]; a batch-local ["$ins", i, k] becomes that.
        resolve_pending_refs(payload, insert_cids, as_ref=lambda c, k: ["$cid", c, k])
        if b["kind"] == K.TEXT_INSERT:
            insert_cids.append(cid)
        subs.append(Submission(cid=cid, kind=b["kind"], target=b.get("target", {}), payload=payload,
                               batch=batch, plan=b.get("plan", plan), caused_by=b.get("caused_by", caused_by)))
    return _send(Path(codoc_dir), client, subs, root_dir, wait_s)


def _cid(client: str) -> str:
    return f"{client}-{uuid.uuid4().hex[:12]}"


def _send(codoc_dir: Path, client: str, subs: list[Submission], root_dir: str | None, wait_s: float) -> list[dict]:
    """Apply ``subs`` here when no daemon owns the checkout, else through its inbox.

    Through the inbox ``ops`` holds only the acked first op."""
    actor = _actor(client, codoc_dir)
    try:
        with applying(codoc_dir) as ws:
            got = ws.apply_submissions([(client, actor, s) for s in subs])
            settle_if_idle(ws, sha=ws.head[0])
            publish(codoc_dir, ws.store, root_dir=root_dir or str(codoc_dir.parent))
    except DaemonRunning:
        I.submit(codoc_dir, client, subs)
        return [{**a, "ops": [a["op"]] if a["op"] else []}
                for a in wait_for_acks(codoc_dir, client, [s.cid for s in subs], wait_s)]
    return [{"cid": s.cid, "op": a.ops[0].id if a.ops else None, "conflict": a.conflict, "status": a.status,
             "ops": [o.id for o in a.ops]} for s, a in zip(subs, got)]


def settle_closed_epoch(codoc_dir: str | Path) -> None:
    """Settle what a closed agent epoch held back, when no daemon runs; the Stop hook starts this detached.

    Every MCP write of a turn lands under the open epoch, so none settled."""
    codoc_dir = Path(codoc_dir)
    try:
        with applying(codoc_dir) as ws:
            if settle_if_idle(ws, sha=ws.head[0]):
                publish(codoc_dir, ws.store, root_dir=str(codoc_dir.parent))
    except DaemonRunning:
        pass                     # the daemon's batch that sees the epoch close settles it


def wait_for_acks(codoc_dir: Path, client: str, cids: list[str], wait_s: float) -> list[dict]:
    path = I.inbox_dir(codoc_dir) / f"{client}.ack.jsonl"
    deadline = time.time() + wait_s
    acks: dict[str, dict] = {}
    while time.time() < deadline and len(acks) < len(cids):
        if path.exists():
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if d.get("cid") in cids:
                        acks[d["cid"]] = d
        if len(acks) < len(cids):
            time.sleep(0.1)
    return [{"cid": c, "op": acks.get(c, {}).get("op"), "conflict": acks.get(c, {}).get("conflict"),
             "status": acks.get(c, {}).get("status")} for c in cids]


def read(codoc_dir: str | Path) -> Workspace:
    """This process's own workspace when it is the applier (caught up), else the logs replayed read-only."""
    codoc_dir = Path(codoc_dir)
    held = _OWNED.get(codoc_dir)
    if held is None:
        return Workspace(codoc_dir, readonly=True)
    # No file lock, but a rebuild must not run under an apply in another thread.
    with _LOCK:
        held.catch_up()
    return held


def ingest(codoc_dir: str | Path, *, client: str, bid: str, path: str, base_text: str, new_md: str,
           plan: str | None = None, caused_by: str | None = None, root_dir: str | None = None,
           batch: str | None = None) -> dict:
    """A whole-text write; the boundary diff runs in the applier, so it goes as an ``ingest`` submission."""
    sub = Submission(cid=_cid(client), kind="ingest", target={"bid": bid, "path": path},
                     payload={"base_text": base_text, "new_md": new_md}, plan=plan, caused_by=caused_by,
                     batch=batch or "")
    a = _send(Path(codoc_dir), client, [sub], root_dir, 3.0)[0]
    return {"refused": a["conflict"], "ops": a["ops"], "status": a["status"]}


def _decide(codoc_dir: str | Path, client: str, kind: str, target: dict, payload: dict, caused_by: str | None,
            root_dir: str | None, wait_s: float) -> dict:
    """One submission the applier decides whole; ``status`` is ``plan:<id>``, ``trunk``, ``unchanged`` or None."""
    sub = Submission(cid=_cid(client), kind=kind, target=target, caused_by=caused_by, payload=payload)
    a = _send(Path(codoc_dir), client, [sub], root_dir, wait_s)[0]
    return {"status": a["status"], "refused": [a["conflict"]] if a["conflict"] else [], "ops": a["ops"]}


def propose(codoc_dir: str | Path, *, client: str, pid: str, kind: str, target: str | None, note: str, build: bool,
            bodies: list[dict], rewrites: list[dict], strikes: list[str], caused_by: str | None = None,
            root_dir: str | None = None, wait_s: float = 10.0) -> dict:
    """A machine's plan ``pid``, decided whole by ``Workspace.propose``.

    ``rewrites`` are ``{bid, path, new_md, base_text}``."""
    return _decide(codoc_dir, client, "propose", {"pid": pid}, {
        "kind": kind, "target": target, "note": note, "build": build, "bodies": bodies, "rewrites": rewrites,
        "strikes": strikes}, caused_by, root_dir, wait_s)


def amend(codoc_dir: str | Path, *, client: str, fid: str, rewrites: list[dict], bodies: list[dict] | None = None,
          strikes: list[str] | None = None, structural: bool = False, note: str = "", caused_by: str | None = None,
          root_dir: str | None = None, wait_s: float = 10.0) -> dict:
    """A machine's repair of feature ``fid``, decided by ``Workspace.amend``."""
    return _decide(codoc_dir, client, "amend", {"fid": fid}, {
        "rewrites": rewrites, "bodies": bodies or [], "strikes": strikes or [], "structural": structural,
        "note": note}, caused_by, root_dir, wait_s)


if __name__ == "__main__":
    import sys
    settle_closed_epoch(sys.argv[1])
