"""The hub's realize worker: each queued hand-off with bound files and no PR yet is built by
the sandboxed agent on its own worktree and branch, and the orchestrator, which holds the
token, opens the PR (docs/serve-deployment.md, Building a hand-off).

Nothing is written to the store: the commit's ``Codoc-Handoff`` and ``Codoc-Base`` trailers
settle the hand-off once merged, and ``cache/hub-prs.json`` records which have a PR."""
from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

from codoc.calculus.derive import queued, title
from codoc.daemon import client
from codoc.index.git import BASE_TRAILER, HANDOFF_TRAILER
from codoc.loops.realize import directive, rejected_view
from codoc.serve.realize_agent import make_sandboxed_agent
from codoc.serve.sandbox import out_of_scope_changes
from codoc.workspace import Roles
from codoc.workspace.layout import HUB_PRS, STATUS, atomic_write, read_json

# Ledger value for a branch with the agent's commit and no PR yet (`built:<branch>:<attempts>`):
# the next pass resumes at the push instead of paying for another model session.
BUILT = "built:"
MAX_ATTEMPTS = 5


def branch_name(handoff_id: str) -> str:
    safe = "".join(c if (c.isalnum() or c in "-_") else "-" for c in handoff_id)
    return f"codoc/realize-{safe}"


def pr_create_command(branch: str, title_text: str, body: str, *, base: str) -> list[str]:
    """``gh pr create`` argv: a feature branch against ``base``, never a push to it."""
    return ["gh", "pr", "create", "--base", base, "--head", branch, "--title", title_text, "--body", body]


def read_ledger(codoc_dir: str | Path) -> dict[str, str]:
    """Hand-off to pull-request branch (or why none)."""
    return {str(k): str(v) for k, v in read_json(Path(codoc_dir) / HUB_PRS, {}).items()}


def record_pr(codoc_dir: str | Path, handoff_id: str, branch: str) -> None:
    table = read_ledger(codoc_dir)
    table[handoff_id] = branch
    atomic_write(Path(codoc_dir) / HUB_PRS, json.dumps(table, indent=2, sort_keys=True))


@dataclass
class Request:
    """One queued feature, as the worker sees it."""
    fid: str
    handoff: str
    title: str
    text: str
    scope: list[str] = field(default_factory=list)


def pending(codoc_dir: str | Path, store, done: dict[str, str] | None = None) -> list[Request]:
    """The hand-offs this hub may build: never a feature with no bindings, which would confine the agent to nothing.

    Read from ``rejected_view``, so an open plan's binding neither adds a file to the scope nor removes one."""
    done = read_ledger(codoc_dir) if done is None else done
    if not any(w.queued for w in store.watermarks_by_fid.values()):
        return []                               # nothing queued: skip the view's copy
    store = rejected_view(store)
    roles = Roles.load(codoc_dir)
    out = []
    for fid in queued(store):
        w = store.watermarks(fid)
        hid = w.handoffs[-1] if w.handoffs else ""
        scope = sorted({b.file for b in store.bindings.values() if b.feature == fid})
        answer = done.get(hid, "")
        if not hid or (answer and not answer.startswith(BUILT)) or not scope:
            continue
        out.append(Request(fid, hid, title(store, fid, "rejected") or fid, directive(store, fid, roles), scope))
    return out


@dataclass
class Result:
    ok: bool
    branch: str
    reason: str = ""
    out_of_scope: list[str] = field(default_factory=list)
    transient: bool = False      # git or gh failed: worth another interval, not a verdict on the request
    built: bool = False          # the agent ran and its work is committed: retry from the push, not the model


def realize_one(req: Request, worktree: str, *, run, agent, base: str, root: str | None = None,
                resume: bool = False) -> Result:
    """Worktree, sandboxed agent, scope gate, commit, push, PR, with every git and gh call checked.

    ``resume`` starts at the push: the agent's commit is already on the branch."""
    branch = branch_name(req.handoff)
    if resume:
        if run(["git", "worktree", "add", worktree, branch], cwd=root):
            return Result(False, branch, "git could not re-create the worktree for the built branch",
                          transient=True, built=True)
        return _publish(req, worktree, branch, base, run)
    if run(["git", "worktree", "add", "-b", branch, worktree], cwd=root):
        # A hub killed between the agent's commit and the ledger write left the work on the
        # branch: resume at the push, or `_cleanup` would delete the commit and pay again.
        if run(["git", "rev-parse", "--verify", f"refs/heads/{branch}"], cwd=root) == 0:
            return realize_one(req, worktree, run=run, agent=agent, base=base, root=root, resume=True)
        return Result(False, branch, "git refused to create the worktree or branch", transient=True)
    changed = agent({"text": req.text, "id": req.handoff, "title": req.title}, worktree, scope=req.scope)
    if changed is None:
        # Not a refusal of this request: burying it would refuse every one for ever.
        return Result(False, branch, "the sandbox could not be enforced, so nothing ran", transient=True)
    bad = out_of_scope_changes(changed, req.scope, worktree)
    if bad:
        return Result(False, branch, "the agent wrote outside the feature's bindings", bad)
    if not changed:
        return Result(False, branch, "no changes produced")
    # One paragraph: git reads trailers from the message's last paragraph only.
    trailers = f"{HANDOFF_TRAILER}: {req.handoff}\n{BASE_TRAILER}: {base}"
    if run(["git", "add", "-A"], cwd=worktree) or run(["git", "commit", "-m", f"codoc: {req.title}",
                                                        "-m", trailers], cwd=worktree):
        return Result(False, branch, "git refused to commit the agent's work", transient=True)
    return _publish(req, worktree, branch, base, run)


def _publish(req: Request, worktree: str, branch: str, base: str, run) -> Result:
    """Push, then open the PR: the half retried without the model."""
    # `gh pr create --head` skips pushing, so the branch must be on the remote first.
    if run(["git", "push", "-u", "origin", branch], cwd=worktree):
        return Result(False, branch, "git could not push the branch", transient=True, built=True)
    body = (f"Realizes the hand-off `{req.handoff}` on feature **{req.title}** (`{req.fid}`).\n\n"
            "Opened by the codoc hub from a hand-off in the tree. Review as usual; "
            "the tree marks the request realized once this lands and the daemon indexes it.")
    if run(pr_create_command(branch, f"codoc: {req.title}", body, base=base), cwd=worktree):
        return Result(False, branch, "gh could not open the pull request", transient=True, built=True)
    return Result(True, branch)


def _run(argv, cwd=None) -> int:
    return subprocess.run(argv, cwd=cwd, check=False).returncode


def _published_head(codoc_dir: str) -> int | None:
    """The store position the daemon last published, or None when unreadable."""
    try:
        return int(json.loads((Path(codoc_dir) / STATUS).read_text(encoding="utf-8"))["head"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def process_ready(root_dir: str, codoc_dir: str, *, base: str, run=_run, agent=None,
                  store=None, printer=print, retry: list[str] | None = None) -> list[str]:
    """Realize every ready hand-off once; returns those that got a PR, and appends transient failures to ``retry``."""
    store = store if store is not None else client.read(codoc_dir).store
    ledger = read_ledger(codoc_dir)
    reqs = pending(codoc_dir, store, ledger)
    if not reqs:
        return []
    agent = agent or make_sandboxed_agent()
    done: list[str] = []
    for req in reqs:
        worktree = str(Path(codoc_dir) / "worktrees" / branch_name(req.handoff).replace("/", "-"))
        tried = _attempts(ledger.get(req.handoff, ""))
        try:
            res = realize_one(req, worktree, run=run, agent=agent, base=base, root=root_dir, resume=tried > 0)
        except Exception as exc:  # noqa: BLE001 (one bad request never wedges the loop)
            printer(f"  ⚠ hub realize {req.fid} failed: {exc}")
            _cleanup(worktree, branch_name(req.handoff), run, root_dir)
            continue
        if res.ok:
            record_pr(codoc_dir, req.handoff, res.branch)
            done.append(req.handoff)
            printer(f"  ✓ hub opened a PR on {res.branch} for {req.title!r}")
        elif res.out_of_scope:
            # Not retried: the same directive would do the same again.
            record_pr(codoc_dir, req.handoff, "refused: out of scope")
            printer(f"  ✗ hub realize {req.fid} wrote out of scope ({', '.join(res.out_of_scope)}), so no PR")
        elif res.transient and res.built and tried + 1 >= MAX_ATTEMPTS:
            # Built, but the remote will not take it: stop paying for attempts, keep the branch.
            record_pr(codoc_dir, req.handoff, f"refused after {tried + 1} attempts: {res.reason}")
            printer(f"  ✗ hub realize {req.fid}: {res.reason}. Gave up after {tried + 1}; branch {res.branch} kept")
        elif res.transient:
            # Never answered: the next interval retries, from the push when the work is committed.
            printer(f"  ⚠ hub realize {req.fid}: {res.reason}; will retry")
            if res.built:
                record_pr(codoc_dir, req.handoff, f"{BUILT}{res.branch}:{tried + 1}")
            if retry is not None:
                retry.append(req.handoff)
        else:
            # Producing nothing would produce nothing again; a new hand-off asks anew.
            record_pr(codoc_dir, req.handoff, f"refused: {res.reason}")
            printer(f"  · hub realize {req.fid}: {res.reason}")
        _cleanup(worktree, res.branch, run, root_dir, keep_branch=res.built)
    return done


def _attempts(answer: str) -> int:
    """How many times this hand-off's branch has been built and not published."""
    if not answer.startswith(BUILT):
        return 0
    tail = answer.rpartition(":")[2]
    return int(tail) if tail.isdigit() else 1


def _cleanup(worktree: str, branch: str, run, root: str | None = None, *, keep_branch: bool = False) -> None:
    """Remove the worktree, so the next attempt can reuse its name, and the branch unless it carries built work."""
    argvs = [["git", "worktree", "remove", "--force", worktree]]
    if not keep_branch:
        argvs.append(["git", "branch", "-D", branch])
    for argv in argvs:
        try:
            run(argv, cwd=root)
        except Exception:  # noqa: BLE001 (best effort)
            pass


class Worker:
    """A background thread that calls :func:`process_ready` on an interval."""

    def __init__(self, root_dir: str, codoc_dir: str, *, base: str, interval: float = 15.0, printer=print) -> None:
        self.root_dir, self.codoc_dir, self.base, self.interval, self.printer = root_dir, codoc_dir, base, interval, printer
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._head: int | None = None
        self._unanswered = False

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                # Skip the replay while the published head is still, unless a transient failure left
                # a request unanswered.
                head = _published_head(self.codoc_dir)
                if head != self._head or self._unanswered:
                    self._head = head
                    again: list[str] = []
                    process_ready(self.root_dir, self.codoc_dir, base=self.base, printer=self.printer, retry=again)
                    self._unanswered = bool(again)
            except Exception as exc:  # noqa: BLE001 (the worker thread never dies)
                self.printer(f"  ⚠ hub realize worker: {exc}")
            self._stop.wait(self.interval)

    def start(self) -> "Worker":
        self._thread = threading.Thread(target=self._loop, name="codoc-hub-realize", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
