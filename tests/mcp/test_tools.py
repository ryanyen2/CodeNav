"""The agent's write surface (`codoc/mcp/tools.py`): what the tools promise is what the tree does."""
import pytest

from codoc.calculus import ops as K
from codoc.calculus.derive import accept_handoffs, markdown, phase
from codoc.calculus.doc import PARAGRAPH
from codoc.calculus.ids import START
from codoc.calculus.text import BOLD
from codoc.daemon import client, reads
from codoc.daemon.publish import publish
from codoc.mcp import tools
from codoc.workspace import Workspace
from tests.helpers import H, T, handoff, code_holds, refs, seed


def workspace(tmp_path):
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed(ws)
    publish(cd, ws.store, root_dir=str(tmp_path))
    return cd, ws


def test_an_agents_rewrite_of_a_queued_feature_is_a_plan(tmp_path):
    """While a feature is queued the document wins, whatever the size of the repair."""
    cd, ws = workspace(tmp_path)
    handoff(ws, "h1", actor=H, asked="retry twice")
    assert phase(ws.store, "h1") == "queued"
    ws.close()
    r = tools.reflect(str(cd), ops=[{"kind": "amend", "feature_id": "h1",
                                     "blocks": [{"id": "p1", "text": "Completely different words, nothing kept."}]}],
                      rationale="rewrites the retry paragraph", root_dir=str(tmp_path))
    client.release(cd)
    assert r["ok"], r
    st = Workspace(cd, readonly=True).store
    trunk = [s for s in st.blocks["p1"].text().segs if s.live and s.plan is None and s.actor.startswith("agent:")]
    assert not trunk, [s.to_json() for s in st.blocks["p1"].text().segs]
    assert markdown(st.blocks["p1"].text(), "rejected", st) == "Retries once."
    assert [(p.actor, p.note) for p in st.plans.values() if p.status == "open"] == [
        ("agent:claude-code", "rewrites the retry paragraph")]


def test_an_agents_amend_does_not_drop_a_mark_the_person_placed(tmp_path):
    cd, ws = workspace(tmp_path)
    r = refs(ws, "p1")
    ws.submit([{"kind": K.TEXT_MARK, "target": {"bid": "p1", "path": "text"},
                "payload": {"kind": BOLD, "attrs": {}, "start": list(r[0]), "end": list(r[6]), "on": True}}], actor=H)
    ws.close()
    tools.reflect(str(cd), ops=[{"kind": "amend", "feature_id": "h1",
                                 "blocks": [{"id": "p1", "text": "Retries twice."}]}], root_dir=str(tmp_path))
    client.release(cd)
    st = Workspace(cd, readonly=True).store
    assert markdown(st.blocks["p1"].text(), "rejected", st) == "**Retries** once."


def test_a_small_repair_to_the_machines_own_prose_still_lands(tmp_path):
    """The gate is a gate, not a wall."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed(ws, actor="loop")
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    tools.reflect(str(cd), ops=[{"kind": "amend", "feature_id": "h1",
                                 "blocks": [{"id": "p1", "text": "Retries once more."}]}], root_dir=str(tmp_path))
    client.release(cd)
    st = Workspace(cd, readonly=True).store
    assert st.blocks["p1"].text().live_text() == "Retries once more."
    assert not [p for p in st.plans.values() if p.status == "open"]


def test_one_amend_over_two_paragraphs_is_one_proposal(tmp_path):
    """One repair, one verdict: every block it repairs rides under one plan id."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed(ws)
    ws.submit([{"kind": K.BLOCK_ADD, "target": {"bid": "p2"}, "payload": {"kind": PARAGRAPH, "after": "p1"}},
               {"kind": K.TEXT_INSERT, "target": {"bid": "p2", "path": "text"}, "payload": {"after": START, "text": "Backs off."}}], actor=H)
    handoff(ws, "h1", actor=H)                            # queued: the document wins, so both repairs propose
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    try:
        out = tools.reflect(str(cd), ops=[{"kind": "amend", "feature_id": "h1", "blocks": [
            {"id": "p1", "text": "Retries twice."}, {"id": "p2", "text": "Backs off exponentially."}]}],
            root_dir=str(tmp_path))
        assert out["ok"], out
        st = client.read(cd).store
        open_plans = [p for p in st.plans.values() if p.status == "open" and p.actor == "agent:claude-code"]
        assert len(open_plans) == 1, [(p.id, p.target, p.ops) for p in open_plans]
        assert len(open_plans[0].ops) > 1                  # and both repairs are under it
    finally:
        client.release(cd)


def test_a_repair_never_rides_in_the_agents_open_proposal_to_delete(tmp_path):
    """The applier reuses the actor's open `edit` plan, never a `delete` plan."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed(ws)
    handoff(ws, "h1", actor=H)                            # queued, so the repair must propose
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    try:
        assert tools.propose(str(cd), ops=[{"kind": "delete_node", "feature_id": "h1"}], note="dead code",
                             root_dir=str(tmp_path))["ok"]
        tools.reflect(str(cd), ops=[{"kind": "amend", "feature_id": "h1", "title": "Server client"}],
                      root_dir=str(tmp_path))
        st = client.read(cd).store
        riders = {st.plans[o.plan].kind for o in st.ops
                  if o.kind == K.TEXT_INSERT and o.plan and "Server" in o.payload.get("text", "")}
        assert riders and "delete" not in riders, riders
    finally:
        client.release(cd)


def test_the_tools_do_not_offer_a_proposal_nobody_can_answer(tmp_path):
    """A plan on a dead target is not offered, nor counted (`derive.offered_plans`)."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed(ws)
    pid = ws.open_plan(actor="agent:claude-code", kind="edit", target="p1")
    r = refs(ws, "p1")
    ws.submit([{"kind": K.TEXT_INSERT, "target": {"bid": "p1", "path": "text"},
                "payload": {"after": list(r[-1]), "text": " Proposed."}}], actor="agent:claude-code", plan=pid)
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    assert reads.queue_status(str(cd))["plans"] == 1
    assert [p["plan_id"] for p in tools.read_tree(str(cd))["plans"]] == [pid]
    client.release(cd)
    ws = Workspace(cd)
    d = ws.submit([{"kind": K.BLOCK_DELETE, "target": {"bid": "h1"}, "payload": {}}], actor=H)[0]
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    assert reads.queue_status(str(cd))["plans"] == 0
    assert tools.read_tree(str(cd))["plans"] == []
    client.release(cd)
    ws = Workspace(cd)                                   # …and it comes back with the block
    ws.submit([dict(b) for b in d.inverse], actor=H)
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    assert reads.queue_status(str(cd))["plans"] == 1
    client.release(cd)


def test_accepting_a_proposal_builds_but_accepting_a_reflection_does_not(tmp_path):
    """A propose plan precedes the code, so accepting hands off; a reflect plan describes written code."""
    cd, ws = workspace(tmp_path)
    ws.close()
    try:
        refl = tools.reflect(str(cd), ops=[{"kind": "add_node", "title": "Backoff", "description": "Waits."}],
                             root_dir=str(tmp_path))
        prop = tools.propose(str(cd), ops=[{"kind": "add_node", "title": "Jitter", "description": "Spreads."}],
                             root_dir=str(tmp_path))
        st = client.read(cd).store
        assert accept_handoffs(st, st.plans[refl["planned"]["plan_id"]]) == []
        jitter = next(h.id for h in st.headings() if h.text().live_text() == "Jitter")
        assert accept_handoffs(st, st.plans[prop["plan_id"]]) == [jitter]
    finally:
        client.release(cd)


def test_a_proposal_that_writes_nothing_says_so_and_leaves_no_plan(tmp_path):
    """A refused rewording is reported and its empty plan taken back, so nobody is asked to accept nothing."""
    cd, ws = workspace(tmp_path)
    ws.close()
    try:
        def reword(text: str) -> dict:
            return tools.propose(str(cd), ops=[{"kind": "amend", "feature_id": "h1",
                                                "blocks": [{"id": "p1", "text": text}]}], root_dir=str(tmp_path))

        unchanged = reword(T(ws.store, "p1"))
        assert not unchanged["ok"] and "no block would change" in unchanged["error"]
        assert reword("Retries twice.")["ok"]
        second = reword("Retries three times.")
        assert not second["ok"] and "open_plan" in second["error"]
        st = client.read(cd).store
        assert [p for p in st.open_plans.values() if not p.ops] == []
    finally:
        client.release(cd)


def test_a_refused_part_does_not_hide_the_plans_that_were_written(tmp_path):
    cd, ws = workspace(tmp_path)
    ws.submit([{"kind": K.BLOCK_ADD, "target": {"bid": "h2"}, "payload": {"kind": "heading", "level": 1, "after": "p1"}},
               {"kind": K.TEXT_INSERT, "target": {"bid": "h2", "path": "text"}, "payload": {"after": START, "text": "Old"}}],
              actor=H)
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    try:
        reword = {"kind": "amend", "feature_id": "h1", "blocks": [{"id": "p1", "text": "Retries twice."}]}
        assert tools.propose(str(cd), ops=[reword], root_dir=str(tmp_path))["ok"]
        got = tools.propose(str(cd), ops=[reword, {"kind": "delete_node", "feature_id": "h2"}], root_dir=str(tmp_path))
        st = client.read(cd).store
        assert got["ok"] and [st.plans[p].kind for p in got["plan_ids"]] == ["delete"]
        assert any("open_plan" in r for r in got["refused"])
    finally:
        client.release(cd)


def test_a_feature_is_proposed_for_removal_once(tmp_path):
    cd, ws = workspace(tmp_path)
    ws.close()
    try:
        retire = {"kind": "delete_node", "feature_id": "h1"}
        assert tools.propose(str(cd), ops=[retire, retire], root_dir=str(tmp_path))["ok"]
        assert not tools.propose(str(cd), ops=[retire], root_dir=str(tmp_path))["ok"]
        st = client.read(cd).store
        assert [p.target for p in st.plans.values() if p.kind == "delete" and p.status == "open"] == ["h1"]
    finally:
        client.release(cd)


def test_codoc_agent_names_the_actor_and_its_citing_attach_settles_the_handoff(tmp_path, monkeypatch):
    """Cursor or Codex run no Claude Code hooks, so the citing attach settles the hand-off, here with no daemon."""
    from codoc.calculus.derive import queued
    cd, ws = workspace(tmp_path)
    ho = handoff(ws, "h1", actor=H)
    ws.close()
    code_holds(monkeypatch, "c.py::retry")
    monkeypatch.setenv("CODOC_AGENT", "cursor")
    try:
        r = tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": ["c.py::retry"]}],
                          caused_by=ho.id, root_dir=str(tmp_path))
    finally:
        client.release(cd)
    assert r["ok"], r
    st = Workspace(cd, readonly=True).store
    assert st.by_id[r["applied"][0]["op"]].actor == "agent:cursor"
    assert queued(st) == [] and phase(st, "h1") == "synced"
    assert [o.caused_by for o in st.ops if o.kind == K.FEATURE_REALIZED] == [ho.id]


def test_the_queues_d_id_settles_the_handoff(tmp_path, monkeypatch):
    """realize.md shows ⟨d:<op id>⟩; citing `d:<id>` must equal citing the bare id."""
    from codoc.calculus.derive import queued
    cd, ws = workspace(tmp_path)
    ho = handoff(ws, "h1", actor=H)
    ws.close()
    code_holds(monkeypatch, "c.py::retry")
    try:
        r = tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": ["c.py::retry"]}],
                          caused_by=f"d:{ho.id}", root_dir=str(tmp_path))
    finally:
        client.release(cd)
    assert r["ok"], r
    assert queued(Workspace(cd, readonly=True).store) == []


def test_only_a_call_whose_ops_landed_cites_its_handoff(tmp_path, monkeypatch):
    from codoc.workspace.epoch import read_activity, write_activity
    cd, ws = workspace(tmp_path)
    ho = handoff(ws, "h1", actor=H)
    ws.close()
    code_holds(monkeypatch, "c.py::retry", "c.py::x")
    write_activity(str(cd), {"epoch": {"id": "ep", "open": True}, "cited": []})
    cite, root = f"d:{ho.id}", str(tmp_path)
    try:
        assert not tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "nope", "bindings": ["c.py::x"]}],
                                 caused_by=cite, root_dir=root)["ok"]
        assert not tools.propose(str(cd), ops=[], caused_by=cite, root_dir=root)["ok"]
        assert not tools.write_block(str(cd), content={}, kind="nope", feature_id="h1", caused_by=cite, root_dir=root)["ok"]
        assert read_activity(str(cd))["cited"] == []
        assert tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": ["c.py::retry"]}],
                             caused_by=cite, root_dir=root)["ok"]
    finally:
        client.release(cd)
    assert read_activity(str(cd))["cited"] == [ho.id]


def test_status_lists_an_item_reported_this_turn_as_settling_when_the_turn_ends(tmp_path, monkeypatch):
    """Reported until the turn ends; the agent's own progress lease does not read as another pass."""
    from codoc.workspace.epoch import write_activity
    from codoc.daemon.publish import REALIZE_OWNER_ENV
    monkeypatch.setenv(REALIZE_OWNER_ENV, "")
    monkeypatch.delenv(REALIZE_OWNER_ENV)             # an interactive session; restored after the test
    cd, ws = workspace(tmp_path)
    ho = handoff(ws, "h1", actor=H)
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    code_holds(monkeypatch, "c.py::retry")
    write_activity(str(cd), {"epoch": {"id": "ep", "open": True}, "cited": []})
    item = {"feature_id": "h1", "title": "Client", "handoff": f"d:{ho.id}"}
    try:
        tools.realize_progress(str(cd), done=0, total=1, current="Client")
        st = reads.queue_status(str(cd))
        assert (st["state"], st["queued_list"], st["reported_list"]) == ("queued", [item], [])
        assert tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": ["c.py::retry"]}],
                             caused_by=item["handoff"], root_dir=str(tmp_path))["ok"]
        st = reads.queue_status(str(cd))
        assert (st["state"], st["queued"], st["reported_list"]) == ("reported", 0, [item])
        assert tools.realize_progress(str(cd), done=1, total=1)["reported"] == [item["handoff"]]
    finally:
        client.release(cd)


def test_an_attach_settles_a_handoff_only_on_code_the_build_changed(tmp_path, monkeypatch):
    """Read off the code on disk: undefined is refused, unchanged writes nothing, changed writes a settling refresh."""
    from codoc.calculus import ops as K
    from codoc.calculus.derive import queued
    from codoc.index.app import code_on_disk
    monkeypatch.setenv("CODOC_AGENT", "cursor")
    cd, ws = workspace(tmp_path)
    (tmp_path / "c.py").write_text("def send():\n    return 1\n")
    ws.submit([{"kind": K.BIND_REFRESH, "target": {"fid": "h1"},
                "payload": dict(zip(("fingerprint", "types_hash"), code_on_disk(tmp_path, {"c.py"})["c.py::send"]),
                                symbol="c.py::send")}], actor="loop")
    ho = handoff(ws, "h1", actor=H)
    ws.close()
    cite, root = f"d:{ho.id}", str(tmp_path)

    def attach(*symbols):
        try:
            return tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": list(symbols)}],
                                 caused_by=cite, root_dir=root)
        finally:
            client.release(cd)
    r = attach("c.py::send", "nope/ghost.py::does_not_exist")
    assert not r["ok"] and "does not define nope/ghost.py::does_not_exist" in r["error"], r
    assert attach("c.py::send")["applied"] == []                   # the code is as it was
    assert queued(Workspace(cd, readonly=True).store) == ["h1"]

    (tmp_path / "c.py").write_text("def send():\n    return 2\n")  # the build
    w = Workspace(cd)                                              # a reflect pass takes it first
    w.submit([{"kind": K.BIND_REFRESH, "target": {"fid": "h1"},
               "payload": dict(zip(("fingerprint", "types_hash"), code_on_disk(tmp_path, {"c.py"})["c.py::send"]),
                               symbol="c.py::send")}], actor="loop")
    w.close()
    r = attach("c.py::send")
    assert [a["conflict"] for a in r["applied"]] == [None], r
    st = Workspace(cd, readonly=True).store
    assert queued(st) == [] and [o.kind for o in st.ops if o.caused_by == ho.id][0] == K.BIND_REFRESH


def test_new_code_a_daemonless_turn_wrote_binds_and_settles_when_the_turn_ends(tmp_path):
    """No pass indexed the turn's code: the attach reads it off the disk."""
    from codoc.calculus.derive import queued
    from codoc.workspace.epoch import close_epoch, write_activity
    cd, ws = workspace(tmp_path)
    ho = handoff(ws, "h1", actor=H)
    ws.close()
    (tmp_path / "c.py").write_text("def send():\n    return 1\n\n\ndef retry_twice():\n    return send()\n")
    write_activity(cd, {"version": 1, "epoch": {"id": "ep-s", "open": True}, "cited": []})
    try:
        r = tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": ["c.py::retry_twice"]}],
                          caused_by=f"d:{ho.id}", root_dir=str(tmp_path))
    finally:
        client.release(cd)
    assert r["ok"], r
    close_epoch(cd, "ep-s")
    client.settle_closed_epoch(cd)
    client.release(cd)
    assert queued(Workspace(cd, readonly=True).store) == []


def _owned_as_indexed(tmp_path, raw: bytes):
    """A workspace whose `h1` owns `c.py::send` hashed as the index hashes `raw`, and a hand-off of it."""
    from codoc.calculus import ops as K
    from codoc.index.app import file_chunks
    (tmp_path / "c.py").write_bytes(raw)
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed(ws, bind=False)
    w = {c.symbol: h for c, h in file_chunks("c.py", raw)}["c.py::send"]
    ws.submit([{"kind": K.BIND_ATTACH, "target": {"fid": "h1"},
                "payload": {"symbol": "c.py::send", "fingerprint": w.fingerprint, "types_hash": w.types_hash}}],
              actor="loop")
    ho = handoff(ws, "h1", actor=H)
    publish(cd, ws.store, root_dir=str(tmp_path))
    ws.close()
    return cd, ho


@pytest.mark.parametrize("raw", [
    b'def send():\r\n    """Send once.\r\n\r\n    Then stop."""\r\n    return 1\r\n',
    b"# caf\xe9\ndef send():\n    return 1\n",
    "def send():\n    return 1\n".encode("utf-16"),
], ids=["crlf", "latin-1 byte", "utf-16 bom"])
def test_the_evidence_is_read_as_the_index_reads_the_file(tmp_path, raw):
    """CRLF, a non-UTF-8 byte, UTF-16: unchanged code writes nothing and an added function binds."""
    from codoc.calculus.derive import queued
    cd, ho = _owned_as_indexed(tmp_path, raw)
    try:
        r = tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": ["c.py::send"]}],
                          caused_by=f"d:{ho.id}", root_dir=str(tmp_path))
        assert r["ok"] and r["applied"] == [], r
        added = raw.decode("utf-16") if raw.startswith(b"\xff\xfe") else None
        with (tmp_path / "c.py").open("ab") as fh:
            fh.write(("\n\ndef send_twice():\n    return send() + send()\n".encode("utf-16-le")) if added
                     else b"\n\ndef send_twice():\n    return send() + send()\n")
        r = tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": ["c.py::send_twice"]}],
                          caused_by=f"d:{ho.id}", root_dir=str(tmp_path))
        assert r["ok"], r
    finally:
        client.release(cd)
    assert queued(Workspace(cd, readonly=True).store) == []


def test_a_binding_is_keyed_by_the_file_as_the_index_names_it(tmp_path):
    """Absolute, `./` or `..` paths land under the key a reflect pass would produce; outside the repo is refused."""
    cd, ho = _owned_as_indexed(tmp_path, b"def send():\n    return 1\n\n\ndef retry():\n    return send()\n")
    root = str(tmp_path)

    def attach(*symbols):
        try:
            return tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": list(symbols)}],
                                 caused_by=f"d:{ho.id}", root_dir=root)
        finally:
            client.release(cd)
    assert attach(f"{tmp_path.resolve()}/c.py::send")["applied"] == []      # owned, unchanged
    assert attach("./c.py::retry")["ok"]
    r = attach("../elsewhere.py::x")
    assert not r["ok"] and "outside the repository" in r["error"], r
    st = Workspace(cd, readonly=True).store
    assert sorted(st.bindings) == ["c.py::retry", "c.py::send"]


def test_a_binding_names_a_file_as_the_index_walk_does(tmp_path):
    """A linked file by its link, nothing in a linked directory: lexically, never through a symlink."""
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path
    from codoc.index.app import canonical_file, code_on_disk
    (tmp_path / "real.py").write_text("def f():\n    return 1\n")
    os.symlink("real.py", tmp_path / "link.py")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("def g():\n    return 2\n")
    os.symlink("pkg", tmp_path / "pkg_link")
    assert {canonical_file(tmp_path, f) for f in ("link.py", "./link.py", "pkg/../link.py",
                                                  str(tmp_path / "link.py"))} == {"link.py"}
    assert canonical_file(tmp_path, "../elsewhere.py") is None
    walk = subprocess.run(
        [sys.executable, "-c", "import json, sys; from codoc.index.changes import compute_changeset; "
         "print(json.dumps(sorted(r.symbol for r in compute_changeset(sys.argv[1], sys.argv[1] + '/.codoc').rows)))",
         str(tmp_path)], capture_output=True, text=True, timeout=120,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])})
    assert walk.returncode == 0, walk.stderr
    named = {canonical_file(tmp_path, f) for f in ("real.py", "link.py", "pkg/mod.py", "pkg_link/mod.py")}
    assert sorted(code_on_disk(tmp_path, named)) == json.loads(walk.stdout) == [
        "link.py::f", "pkg/mod.py::g", "real.py::f"]


def test_a_binding_may_reach_the_repository_by_another_path(tmp_path):
    """Through a symlinked parent, or out of the repo and back in; refused only when no ancestor is the repo."""
    import os
    from codoc.index.app import canonical_file
    real = tmp_path.resolve() / "real" / "repo"
    real.mkdir(parents=True)
    (real / "c.py").write_text("def send():\n    return 1\n")
    os.symlink(real.parent, tmp_path / "alias")
    assert canonical_file(real, str(tmp_path / "alias" / "repo" / "c.py")) == "c.py"
    assert canonical_file(real, "../repo/c.py") == "c.py"
    assert canonical_file(real, "../elsewhere/c.py") is None


def test_a_binding_may_name_a_file_through_an_outside_link_into_a_subdirectory(tmp_path):
    """`outside/src -> repo/src` names the file by its real path; a link into an excluded directory is refused."""
    import os
    repo = tmp_path.resolve() / "repo"
    (tmp_path / "outside").mkdir()
    for d in ("src", "vendor"):
        (repo / d).mkdir(parents=True)
        (repo / d / "c.py").write_text("def retry():\n    return 1\n")
        os.symlink(repo / d, tmp_path / "outside" / d)
    cd = repo / ".codoc"
    ws = Workspace(cd)
    seed(ws, bind=False)
    ws.close()

    def attach(sym):
        try:
            return tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": [sym]}],
                                 root_dir=str(repo))
        finally:
            client.release(cd)
    assert attach(f"{tmp_path}/outside/src/c.py::retry")["ok"]
    r = attach(f"{tmp_path}/outside/vendor/c.py::retry")
    assert not r["ok"] and "outside the repository" in r["error"], r
    assert sorted(Workspace(cd, readonly=True).store.bindings) == ["src/c.py::retry"]


def test_a_plan_reports_no_build_so_it_refreshes_nothing(tmp_path):
    """Refreshing under a plan would conflict `not_plannable`."""
    cd, ho = _owned_as_indexed(tmp_path, b"def send():\n    return 1\n")
    (tmp_path / "c.py").write_bytes(b"def send():\n    return 2\n")
    try:
        r = tools.propose(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": ["c.py::send"]}],
                          caused_by=f"d:{ho.id}", root_dir=str(tmp_path))
    finally:
        client.release(cd)
    assert "not_plannable" not in str(r), r


def test_context_for_a_feature_is_its_range_and_the_features_one_call_away(tmp_path):
    """A caller breaks when the build changes a signature; a feature only sharing a file is not context."""
    from codoc.index.graph import Graph
    from codoc.workspace.layout import GRAPH_CACHE
    cd, ws = workspace(tmp_path)

    def feature(bid, text, level, after, symbol):
        ws.submit([{"kind": K.BLOCK_ADD, "target": {"bid": bid}, "payload": {"kind": "heading", "level": level, "after": after}},
                   {"kind": K.TEXT_INSERT, "target": {"bid": bid, "path": "text"}, "payload": {"after": START, "text": text}},
                   {"kind": K.BIND_ATTACH, "target": {"fid": bid}, "payload": {"symbol": symbol}}], actor="loop")
    feature("h1a", "Sending one", 2, "p1", "c.py::send_one")
    feature("h2", "Server", 1, "h1a", "c.py::serve")
    feature("h3", "Retry policy", 1, "h2", "r.py::retry")
    feature("h4", "Logging", 1, "h3", "c.py::log")
    calls = [("c.py::send_one", "r.py::retry"), ("c.py::serve", "c.py::send")]
    (cd / GRAPH_CACHE).parent.mkdir(exist_ok=True)
    (cd / GRAPH_CACHE).write_text(Graph([{"src_symbol": s, "dst_name": d, "dst_symbol": d, "kind": "call",
                                          "src_file": s.split("::")[0], "internal": True} for s, d in calls]).dumps())
    ws.close()
    ctx = tools.read_context(str(cd), feature_id="h1")
    assert [e["id"] for e in ctx["subtree"]] == ["h1", "h1a", "h2", "h3"]
    assert ctx["subtree"][0]["blocks"] == [{"id": "p1", "text": "Retries once."}]
    assert not tools.read_context(str(cd), feature_id="p1")["ok"]


def test_the_agent_is_claude_code_unless_codoc_agent_names_another(monkeypatch):
    from codoc.workspace.inbox import actor_for
    monkeypatch.delenv("CODOC_AGENT", raising=False)
    assert actor_for(tools.agent_client()) == "agent:claude-code"
    monkeypatch.setenv("CODOC_AGENT", "codex")
    assert actor_for(tools.agent_client()) == "agent:codex"
    # The name becomes an inbox file name and an actor id: anything else refuses to start.
    import pytest
    from codoc.mcp import server
    monkeypatch.setenv("CODOC_AGENT", "../Cursor")
    with pytest.raises(SystemExit, match="CODOC_AGENT"):
        server.main()
    assert actor_for("agent-../Cursor") is None


def test_an_unbindable_symbol_is_refused_with_the_reason(tmp_path):
    """Excluded directory, symlinked directory, excluded file, too large, or undefined: each says why."""
    cd, ws = workspace(tmp_path)
    ws.close()
    (tmp_path / "c.py").write_text("def send():\n    return 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_lists.py").write_text("def test_natural_list_conjunction():\n    pass\n")
    (tmp_path / "test_root.py").write_text("def test_root():\n    pass\n")
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "lib.py").write_text("def f():\n    return 2\n")
    (tmp_path / "linked").symlink_to(tmp_path / "real", target_is_directory=True)
    (tmp_path / "bundle.py").write_text("def big():\n    return 1\n" + "#" * 1_500_000)

    def attach(sym):
        try:
            return tools.reflect(str(cd), ops=[{"kind": "attach", "feature_id": "h1", "bindings": [sym]}],
                                 root_dir=str(tmp_path))
        finally:
            client.release(cd)
    got = {sym: attach(sym) for sym in ("tests/test_lists.py::test_natural_list_conjunction", "test_root.py::test_root",
                                        "linked/lib.py::f", "bundle.py::big", "c.py::nope")}
    assert not any(r["ok"] for r in got.values()), got
    assert "is under tests/, a directory codoc does not index (index_exclude in .codoc/config.json" in \
        got["tests/test_lists.py::test_natural_list_conjunction"]["error"]
    assert "test_root.py is a file codoc does not index (index_exclude" in got["test_root.py::test_root"]["error"]
    assert "is under linked/, a symlinked directory the index does not enter" in got["linked/lib.py::f"]["error"]
    assert "bundle.py is over 1,500,000 bytes" in got["bundle.py::big"]["error"]
    assert all("does not define" not in r["error"] for sym, r in got.items() if sym != "c.py::nope")
    assert "the code does not define c.py::nope" in got["c.py::nope"]["error"]
