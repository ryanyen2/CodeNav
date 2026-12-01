"""The SSE channel to a browser: the messages the extension host posts to its webview
(``projection``, ``status``, ``acks``), so one bundle serves both. A snapshot on connect,
then a message whenever a file's bytes changed."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from codoc.workspace import inbox
from codoc.workspace.layout import CONFIG, HISTORY, PROJECTION, STATUS
from codoc.workspace.roles import NONE, OWNER, Roles


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _stamp(path: Path) -> tuple[float, int] | None:
    """mtime and size, so ten viewers do not each read a large projection twice a second."""
    try:
        st = path.stat()
        return (st.st_mtime, st.st_size)
    except OSError:
        return None


def status_message(codoc_dir: Path, actor: str = "") -> dict | None:
    """The status the editor reads, plus what only the host knows: the viewer, their role, and no terminal.

    The role keeps the page from offering a contributor a verdict or a hand-off."""
    st = _read(codoc_dir / STATUS)
    if st is None:
        return None
    try:
        status = json.loads(st)
    except ValueError:
        return None
    role = Roles.load(codoc_dir).role(actor) if actor else OWNER
    return {"kind": "status", "status": {**status, "actor": actor, "role": role, "terminal": False}}


def history_message(codoc_dir: str | Path) -> dict | None:
    raw = _read(Path(codoc_dir) / HISTORY)
    try:
        return {"kind": "history", "history": json.loads(raw)} if raw else None
    except ValueError:
        return None


REPLAY_ACKS = 200


class Feed:
    """Per-connection state: what was last sent, and the offset into the viewer's ack file.

    A new connection replays the last acks: an EventSource reconnects on its own, and an
    ack written in the gap tells the editor its op landed (unknown cids are ignored)."""

    def __init__(self, codoc_dir: str | Path, client: str, replay: int = REPLAY_ACKS) -> None:
        self.dir = Path(codoc_dir)
        self.client = client
        self.actor = inbox.actor_for(client, self.dir) or ""
        self.sent: dict[str, str] = {}
        self.stamps: dict[str, tuple[float, int] | None] = {}
        ack = inbox.inbox_dir(self.dir) / f"{client}.ack.jsonl"
        size = ack.stat().st_size if ack.exists() else 0
        self.ack_offset = size
        if size and replay:
            # Count back from the last complete line: a daemon mid-append leaves a half line, and
            # counting from the file's end would land inside the oldest replayed line.
            data = ack.read_bytes()
            complete = data.split(b"\n")[:-1]
            whole = sum(len(line) + 1 for line in complete)
            self.ack_offset = whole - sum(len(line) + 1 for line in complete[-replay:])

    def pending(self) -> list[dict]:
        # Acks first, the order on disk and the extension host's: a projection ahead of the ack
        # that releases a block is skipped for that block.
        out: list[dict] = []
        acks = self._acks()
        if acks:
            out.append({"kind": "acks", "acks": acks})
        proj = self._if_changed(PROJECTION)
        if proj is not None and proj != self.sent.get(PROJECTION):
            self.sent[PROJECTION] = proj
            try:
                out.append({"kind": "projection", "proj": json.loads(proj)})
            except ValueError:
                pass
        # Twice a second per connection: read status only when one of its files moved.
        if self._moved(STATUS) or self._moved(CONFIG):
            st = status_message(self.dir, self.actor)
            key = json.dumps(st, sort_keys=True) if st else ""
            if st and key != self.sent.get(STATUS):
                self.sent[STATUS] = key
                out.append(st)
        return out

    def _if_changed(self, name: str) -> str | None:
        return None if not self._moved(name) else _read(self.dir / name)

    def _moved(self, name: str) -> bool:
        """Whether the file was written since we last looked; a missing one always counts."""
        stamp = _stamp(self.dir / name)
        if stamp is not None and stamp == self.stamps.get(name):
            return False
        self.stamps[name] = stamp
        return True

    def _acks(self) -> list[dict]:
        path = inbox.inbox_dir(self.dir) / f"{self.client}.ack.jsonl"
        if not path.exists():
            return []
        # Shorter than our offset: `rotate_acks` trimmed it. Replaying from the start is idempotent.
        if path.stat().st_size < self.ack_offset:
            self.ack_offset = 0
        with path.open("rb") as fh:
            fh.seek(self.ack_offset)
            data = fh.read()
        nl = data.rfind(b"\n")
        if nl < 0:
            return []
        self.ack_offset += nl + 1
        out = []
        for line in data[:nl].splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out


async def event_source(codoc_dir: str | Path, client: str, *, is_disconnected=None,
                       still_allowed=None, poll_s: float = 0.5):
    """SSE events from polling a few files (a watch on ``.codoc`` would wake on every index write).

    The door is re-asked every tick, through the roles table (what a revocation writes)
    and ``still_allowed`` (the app's session check): a stream is a long-lived read of the
    whole tree, and a removed collaborator's open tab must stop receiving it."""
    feed = Feed(codoc_dir, client)
    actor = inbox.actor_for(client, codoc_dir)
    while True:
        if still_allowed is not None and not still_allowed():
            return
        if actor and Roles.load(codoc_dir).role(actor) == NONE:
            return
        for m in feed.pending():
            yield {"event": m["kind"], "data": json.dumps(m, ensure_ascii=False)}
        if is_disconnected is not None and await is_disconnected():
            return
        await asyncio.sleep(poll_s)
