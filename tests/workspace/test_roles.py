"""The roles table and the policy: who may write what, what a suggester's writes become, and that replay
keeps what was recorded."""
from codoc.calculus import ops as K
from codoc.calculus.derive import markdown
from codoc.calculus.doc import HEADING, PARAGRAPH
from codoc.calculus.ids import START
from codoc.calculus.ops import Op
from codoc.calculus.store import Plan, Store
from codoc.calculus.text import SUGGEST_DEL
from codoc.workspace import Roles, Workspace
from codoc.workspace import log as L
from codoc.workspace import inbox as I
from tests.helpers import H, T, ins, refs, seed, seed_loop, sub, write_roles


def test_agents_write_no_verdicts_and_suggesters_ride_only_their_own_plans(tmp_path):
    ws = Workspace(tmp_path / ".codoc")
    ws.submit([{"kind": K.BLOCK_ADD, "target": {"bid": "h1"}, "payload": {"kind": HEADING, "level": 1, "after": START}},
               {"kind": K.BLOCK_ADD, "target": {"bid": "p1"}, "payload": {"kind": PARAGRAPH, "after": "h1"}}], actor="human:local")
    pid = ws.open_plan(actor="loop", note="the loop's repair")
    denied = ws.submit([{"kind": K.PLAN_ACCEPT, "target": {"pid": pid}, "payload": {}},
                        {"kind": K.FEATURE_REALIZED, "target": {"fid": "h1"}, "payload": {}},
                        {"kind": K.FEATURE_HANDOFF, "target": {"fid": "h1"}, "payload": {}}], actor="agent:claude-code")
    assert [o.conflict for o in denied] == ["authority"] * 3
    ws.submit([{"kind": K.FEATURE_HANDOFF, "target": {"fid": "h1"}, "payload": {}}], actor="human:local")
    assert ws.submit([{"kind": K.FEATURE_REALIZED, "target": {"fid": "h1"}, "payload": {}}], actor="loop")[0].conflict is None
    smuggled = ws.submit([{"kind": K.TEXT_INSERT, "target": {"bid": "p1", "path": "text"}, "payload": {"after": START, "text": "x"}}],
                         actor="human:gh:contrib", plan=pid)[0]
    assert smuggled.conflict == "authority" and smuggled.id not in ws.store.plans[pid].ops
    own = ws.open_plan(actor="human:gh:contrib")
    ok = ws.submit([{"kind": K.TEXT_INSERT, "target": {"bid": "p1", "path": "text"}, "payload": {"after": START, "text": "x"}}],
                   actor="human:gh:contrib", plan=own)[0]
    assert ok.conflict is None


def test_roles_table_over_every_kind():
    roles = Roles({"human:local": "owner", "human:m": "maintainer"})
    store = Store()
    store.plans["p-mine"] = Plan("p-mine", "human:gh:s")
    store.plans["p-theirs"] = Plan("p-theirs", "loop")

    def allowed(actor, kind, plan=None):
        return roles.policy(store, Op(id="x:1", at="", actor=actor, batch="", kind=kind, plan=plan)) is None

    for kind in K.KINDS:
        assert allowed("human:local", kind) and allowed("human:m", kind)
        assert allowed("agent:a", kind) == (kind not in K.OWNER_ONLY)
        assert allowed("loop", kind) == (kind not in K.OWNER_ONLY or kind == K.FEATURE_REALIZED)
        assert allowed("human:gh:s", kind) == (kind == K.PLAN_OPEN)
        # apply's not_plannable decides the rest; bindings are never a suggester's.
        assert allowed("human:gh:s", kind, "p-mine") == (not kind.startswith("bind."))
        assert not allowed("human:gh:s", kind, "p-theirs") or kind == K.PLAN_OPEN


def test_roles_from_config_make_every_clone_agree(tmp_path):
    from codoc.workspace.config import write_config
    cd = tmp_path / ".codoc"
    cd.mkdir()
    write_config(cd, roles={"human:alice": "maintainer"})
    ws = Workspace(cd)
    seed_loop(ws)
    pid = ws.open_plan(actor="loop")
    ws.submit([{"kind": K.TEXT_INSERT, "target": {"bid": "p1", "path": "text"}, "payload": {"after": START, "text": "P "}}], actor="loop", plan=pid)
    assert ws.submit([{"kind": K.PLAN_ACCEPT, "target": {"pid": pid}, "payload": {}}], actor="human:alice")[0].conflict is None
    assert ws.submit([{"kind": K.PLAN_ACCEPT, "target": {"pid": pid}, "payload": {}}], actor="human:gh:bob")[0].conflict == "authority"
    ws.close()
    ws2 = Workspace(cd)
    assert ws2.roles.role("human:alice") == "maintainer" and ws2.store.state_fingerprint() == ws.store.state_fingerprint()
    assert Roles.load(cd).role("human:local") == "owner"


def test_the_local_person_is_their_git_email_and_human_local_without_one(tmp_path):
    # conftest hides the global git config, so only a repository's own email names anyone.
    import subprocess

    from codoc.daemon.publish import write_status
    named, bare = tmp_path / "named", tmp_path / "bare"
    for repo in (named, bare):
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(named), "config", "user.email", "ada@example.com"], check=True)
    assert I.actor_for("ide", named / ".codoc") == I.actor_for("cli", named / ".codoc") == "human:ada@example.com"
    assert I.actor_for("ide", bare / ".codoc") == "human:local"
    assert I.actor_for("ide", tmp_path / "no-repo" / ".codoc") == "human:local"
    assert write_status(named / ".codoc", Store())["actor"] == "human:ada@example.com"
    roles = Roles.load(named / ".codoc")
    assert roles.role("human:ada@example.com") == roles.role("human:bob@example.com") == "owner"
    assert roles.role("human:gh:bob") == "suggest"
    assert Roles.from_config({"roles": {"human:bob@example.com": "none"}}).role("human:bob@example.com") == "none"


def test_a_later_demotion_does_not_rewrite_what_was_written(tmp_path):
    from codoc.workspace.config import write_config
    cd = tmp_path / ".codoc"
    cd.mkdir()
    write_config(cd, roles={"human:alice": "maintainer"})
    ws = Workspace(cd)
    seed_loop(ws)
    pid = ws.open_plan(actor="loop")
    ws.submit([{"kind": K.TEXT_INSERT, "target": {"bid": "p1", "path": "text"}, "payload": {"after": START, "text": "P "}}], actor="loop", plan=pid)
    acc = ws.submit([{"kind": K.PLAN_ACCEPT, "target": {"pid": pid}, "payload": {}}], actor="human:alice")[0]
    bad = ws.submit([{"kind": K.PLAN_ACCEPT, "target": {"pid": pid}, "payload": {}}], actor="human:gh:bob")[0]
    assert acc.conflict is None and bad.conflict == "authority"
    fp = ws.store.state_fingerprint()
    ws.close()
    write_config(cd, roles={"human:alice": "suggest"})       # alice's access is reduced later
    ws2 = Workspace(cd)
    assert ws2.store.by_id[acc.id].conflict is None and ws2.store.by_id[bad.id].conflict == "authority"
    assert ws2.store.state_fingerprint() == fp
    assert ws2.submit([{"kind": K.PLAN_REJECT, "target": {"pid": pid}, "payload": {}}], actor="human:alice")[0].conflict == "authority"


def test_demotion_after_the_fact_does_not_rewrite_history(tmp_path):
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    write_roles(cd, {"human:gh:alice": "maintainer"})
    ws.roles = Roles.load(cd); ws.store.policy = ws.roles.policy
    seed(ws)
    pid = ws.open_plan(actor="loop", kind="edit", target="p1")
    ins(ws, "p1", list(refs(ws, "p1")[-1]), " Proposed.", actor="loop", plan=pid)
    acc = ws.submit([{"kind": K.PLAN_ACCEPT, "target": {"pid": pid}, "payload": {}}], actor="human:gh:alice")[0]
    assert acc.conflict is None
    fp = ws.store.state_fingerprint()
    ws.close()
    write_roles(cd, {"human:gh:alice": "suggest"})
    ws2 = Workspace(cd, readonly=True)
    assert ws2.store.plans[pid].status == "accepted"
    assert ws2.store.state_fingerprint() == fp


def test_recorded_conflict_replays_as_that_conflict_and_fingerprint_holds(tmp_path):
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed(ws)
    pid = ws.open_plan(actor="loop", kind="edit", target="p1")
    bad = ws.submit([{"kind": K.PLAN_ACCEPT, "target": {"pid": pid}, "payload": {}}], actor="human:gh:bob")[0]
    assert bad.conflict == "authority"
    ua = ins(ws, "p1", ["s-nope:1", 0], "x")
    assert ua.conflict == "unknown_anchor"
    fp = ws.store.state_fingerprint()
    ws.close()
    write_roles(cd, {"human:gh:bob": "owner"})       # promoted later: history does not change
    ws2 = Workspace(cd, readonly=True)
    assert ws2.store.by_id[bad.id].conflict == "authority"
    assert ws2.store.by_id[ua.id].conflict == "unknown_anchor"
    assert ws2.store.plans[pid].status == "open"
    assert ws2.store.state_fingerprint() == fp


def test_a_suggesters_backspace_becomes_a_suggest_del_under_their_plan(tmp_path):
    """A plan never kills, so a suggester's range delete becomes their plan's `suggest_del`."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd); seed(ws)
    r = refs(ws, "p1")
    I.submit(cd, "hub-alice", [sub("d1", K.TEXT_DELETE, {"bid": "p1", "path": "text"}, {"from": list(r[0]), "to": list(r[6])})])
    ops = ws.drain_inbox()
    assert [o.conflict for o in ops if o.kind != K.PLAN_OPEN] == [None], [(o.kind, o.conflict) for o in ops]
    assert T(ws.store, "p1") == "Retries once."
    t = ws.store.blocks["p1"].text()
    sd = [m for m in t.marks if m.kind == SUGGEST_DEL]
    assert sd and ws.store.plans[sd[0].attrs["plan"]].actor == "human:gh:alice", [m.to_json() for m in t.marks]
    ws.close()


def test_a_suggesters_segments_delete_strikes_only_the_characters_it_names(tmp_path):
    """The strike covers the characters named, not a word the owner typed between them since."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd); seed(ws)                          # "Retries once."
    r = refs(ws, "p1")
    seen = r[0][0]
    I.submit(cd, "hub-alice", [sub("d1", K.TEXT_DELETE, {"bid": "p1", "path": "text"},
                                    {"segments": [[seen, r[0][1], 8]]})])           # "Retries "
    ws.submit([{"kind": K.TEXT_INSERT, "target": {"bid": "p1", "path": "text"},
                "payload": {"after": list(r[3]), "text": "ALWAYS"}}], actor=H)     # inside the range, unseen by alice
    ops = ws.drain_inbox()
    mark = next(o for o in ops if o.kind == K.TEXT_MARK)
    assert mark.conflict is None and mark.plan
    ws.submit([{"kind": K.PLAN_ACCEPT, "target": {"pid": mark.plan}, "payload": {}}], actor=H)
    assert T(ws.store, "p1") == "ALWAYSonce."
    ws.close()


def test_a_contributor_backspacing_over_their_own_proposal_removes_it(tmp_path):
    """A range delete over only their own proposed words removes them; one that also covers the trunk's
    words is still a proposal."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd); seed(ws)
    r = refs(ws, "p1")
    I.submit(cd, "hub-alice", [sub("i1", K.TEXT_INSERT, {"bid": "p1", "path": "text"}, {"after": list(r[-1]), "text": " More."})])
    ins = [o for o in ws.drain_inbox() if o.kind == K.TEXT_INSERT][0]
    assert ins.conflict is None and ins.plan and T(ws.store, "p1") == "Retries once. More."
    I.submit(cd, "hub-alice", [sub("d1", K.TEXT_DELETE, {"bid": "p1", "path": "text"},
                                    {"from": [ins.id, 0], "to": [ins.id, 5]}, batch="b2")])
    ops = ws.drain_inbox()
    assert all(o.conflict is None for o in ops), [(o.kind, o.conflict) for o in ops]
    assert T(ws.store, "p1") == "Retries once."
    assert not [m for m in ws.store.blocks["p1"].text().marks if m.kind == SUGGEST_DEL]
    I.submit(cd, "hub-alice", [sub("d2", K.TEXT_DELETE, {"bid": "p1", "path": "text"},
                                    {"from": list(r[0]), "to": list(r[6])}, batch="b3")])
    ws.drain_inbox()
    assert T(ws.store, "p1") == "Retries once."
    assert [m.kind for m in ws.store.blocks["p1"].text().marks] == [SUGGEST_DEL]
    ws.close()


def test_a_contributor_backspacing_over_their_own_words_and_a_dead_trunk_letter_takes_their_words_back(tmp_path):
    """A trunk letter already dead between the suggester's words is not one the delete kills."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd); seed(ws)
    r = refs(ws, "p1")                                          # "Retries once."
    I.submit(cd, "hub-alice", [sub("x", K.TEXT_INSERT, {"bid": "p1", "path": "text"}, {"after": list(r[4]), "text": "X"})])
    x = [o for o in ws.drain_inbox() if o.kind == K.TEXT_INSERT][0]
    ws.submit([{"kind": K.TEXT_DELETE, "target": {"bid": "p1", "path": "text"}, "payload": {"segments": [[r[5][0], r[5][1], 1]]}}],
              actor=H)
    I.submit(cd, "hub-alice", [sub("y", K.TEXT_INSERT, {"bid": "p1", "path": "text"}, {"after": list(r[5]), "text": "Y"},
                                   batch="b2")])
    y = [o for o in ws.drain_inbox() if o.kind == K.TEXT_INSERT][0]
    assert x.plan and y.plan == x.plan and T(ws.store, "p1") == "RetriXYs once."
    I.submit(cd, "hub-alice", [sub("d", K.TEXT_DELETE, {"bid": "p1", "path": "text"},
                                   {"from": [x.id, 0], "to": [y.id, 0]}, batch="b3")])
    assert all(o.conflict is None for o in ws.drain_inbox())
    assert T(ws.store, "p1") == "Retris once."
    assert not [m for m in ws.store.blocks["p1"].text().marks if m.kind == SUGGEST_DEL]
    ws.close()


def test_a_contributor_cannot_revive_words_the_maintainer_deleted(tmp_path):
    """A restore is judged by the delete it undoes: a tagged restore of a maintainer's trunk delete is
    `not_this_plans_delete`, while undoing their own delete stands."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd); seed(ws)
    r = refs(ws, "p1")
    I.submit(cd, "hub-alice", [sub("i1", K.TEXT_INSERT, {"bid": "p1", "path": "text"}, {"after": list(r[-1]), "text": " More."})])
    ins = [o for o in ws.drain_inbox() if o.kind == K.TEXT_INSERT][0]
    gone = ws.submit([{"kind": K.TEXT_DELETE, "target": {"bid": "p1", "path": "text"},
                       "payload": {"from": [ins.id, 0], "to": [ins.id, 5]}}], actor=H)[0]
    assert T(ws.store, "p1") == "Retries once."
    I.submit(cd, "hub-alice", [sub("u1", K.TEXT_RESTORE, {"bid": "p1", "path": "text"},
                                    {"segments": [[ins.id, 0, 6]], "by": gone.id}, batch="b2")])
    assert [o.conflict for o in ws.drain_inbox()] == ["not_this_plans_delete"]
    assert T(ws.store, "p1") == "Retries once."
    I.submit(cd, "hub-alice", [sub("i2", K.TEXT_INSERT, {"bid": "p1", "path": "text"}, {"after": list(r[-1]), "text": " Twice."}, batch="b3")])
    second = [o for o in ws.drain_inbox() if o.kind == K.TEXT_INSERT][0]
    I.submit(cd, "hub-alice", [sub("d2", K.TEXT_DELETE, {"bid": "p1", "path": "text"},
                                    {"from": [second.id, 0], "to": [second.id, 6]}, batch="b4")])
    theirs = [o for o in ws.drain_inbox() if o.kind == K.TEXT_DELETE][0]
    assert theirs.conflict is None and T(ws.store, "p1") == "Retries once."
    undo = theirs.inverse[0]
    I.submit(cd, "hub-alice", [sub("u2", undo["kind"], undo["target"], undo["payload"], batch="b5")])
    assert [o.conflict for o in ws.drain_inbox()] == [None]
    assert T(ws.store, "p1") == "Retries once. Twice."
    ws.close()


def test_a_suggesters_no_op_ingest_leaves_no_empty_open_plan(tmp_path):
    """The drain withdraws the suggester's plan when nothing landed under it."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd); seed(ws)
    I.submit(cd, "hub-alice", [sub("i1", "ingest", {"bid": "p1", "path": "text"},
                                    {"base_text": "Retries once.", "new_md": "Retries once."})])
    ws.drain_inbox()
    empty = [p for p in ws.store.plans.values() if p.status == "open" and not p.ops]
    assert not empty, [(p.id, p.actor, p.ops) for p in empty]
    I.submit(cd, "hub-alice", [sub("x1", K.TEXT_INSERT, {"bid": "p1", "path": "text"}, {"after": ["s-nope:1", 0], "text": "x"}, batch="b2")])
    ws.drain_inbox()
    empty = [p for p in ws.store.plans.values() if p.status == "open" and not p.ops]
    assert not empty, [(p.id, p.actor, p.ops) for p in empty]
    ws.close()


def test_a_contributor_typing_over_several_settles_leaves_one_proposal(tmp_path):
    """One plan across the editor's 350 ms flushes, not a verdict per flush."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    from codoc.workspace.config import write_config
    write_config(cd, roles={"human:gh:alice": "suggest"})
    ws.roles = Roles.load(cd)
    ws.store.policy = ws.roles.policy
    seed(ws)
    for i, word in enumerate(["One ", "two ", "three "]):
        last = ws.store.blocks["p1"].text().last_live_ref()
        I.submit(cd, "hub-alice", [sub(f"c{i}", K.TEXT_INSERT, {"bid": "p1", "path": "text"},
                                        {"after": list(last), "text": word}, batch=f"t{i}")])
        assert all(o.conflict is None for o in ws.drain_inbox() if o.kind != K.PLAN_OPEN)
    open_plans = [p for p in ws.store.plans.values() if p.status == "open"]
    assert len(open_plans) == 1, [(p.id, p.ops) for p in open_plans]
    assert len(open_plans[0].ops) == 3
    ws.close()


def test_a_contributor_cannot_revive_words_they_withdrew_once_the_plan_is_decided(tmp_path):
    """Propose, withdraw, verdict, restore: a decided plan takes no more ops, so the words stay dead."""
    for verdict in (K.PLAN_ACCEPT, K.PLAN_REJECT):
        cd = tmp_path / verdict / ".codoc"
        ws = Workspace(cd); seed(ws)
        r = refs(ws, "p1")
        I.submit(cd, "hub-alice", [sub("i1", K.TEXT_INSERT, {"bid": "p1", "path": "text"},
                                        {"after": list(r[-1]), "text": " More."})])
        ins = [o for o in ws.drain_inbox() if o.kind == K.TEXT_INSERT][0]
        I.submit(cd, "hub-alice", [sub("d1", K.TEXT_DELETE, {"bid": "p1", "path": "text"},
                                        {"segments": [[ins.id, 0, 6]]}, batch="b2")])
        gone = [o for o in ws.drain_inbox() if o.kind == K.TEXT_DELETE][0]
        assert gone.conflict is None and gone.plan == ins.plan
        ws.submit([{"kind": verdict, "target": {"pid": ins.plan}, "payload": {}}], actor=H)
        I.submit(cd, "hub-alice", [sub("u1", K.TEXT_RESTORE, {"bid": "p1", "path": "text"},
                                        {"segments": [[ins.id, 0, 6]], "by": gone.id}, batch="b3")])
        after = ws.drain_inbox()
        assert all(o.conflict for o in after), [(o.kind, o.conflict) for o in after]
        assert T(ws.store, "p1") == "Retries once."
        assert markdown(ws.store.blocks["p1"].text(), "rejected", ws.store) == "Retries once."
        ws.close()


def test_a_contributors_typo_corrected_within_one_flush_is_not_struck_as_a_proposal(tmp_path):
    """An insert and the Backspace over it in one flush: `$cid` refs resolve first, so the typo is removed,
    not struck."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd); seed(ws)
    r = refs(ws, "p1")
    I.submit(cd, "hub-alice", [
        sub("c1", K.TEXT_INSERT, {"bid": "p1", "path": "text"}, {"after": list(r[-1]), "text": " Moer"}),
        sub("c2", K.TEXT_DELETE, {"bid": "p1", "path": "text"},
             {"from": ["$cid", "c1", 0], "to": ["$cid", "c1", 4]}),
    ])
    ops = ws.drain_inbox()
    assert all(o.conflict is None for o in ops), [(o.kind, o.conflict) for o in ops]
    assert T(ws.store, "p1") == "Retries once."
    assert not ws.store.blocks["p1"].text().proposals(kind=SUGGEST_DEL)
    ws.close()


def test_a_client_cannot_send_fields_only_a_snapshot_writes(tmp_path):
    """Claiming the owner's insert as a plan op, pre-attributed text and an unplaced bold: none holds."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd); seed(ws)
    owner = next(o for o in ws.store.ops if o.kind == K.TEXT_INSERT and o.target["bid"] == "p1")
    forged = {"segs": [{"op": owner.id, "k0": 100, "chars": "Also drops the table.", "actor": H,
                        "at": "00000000000000000001-00000000000000000000-x"}], "marks": []}
    I.submit(cd, "hub-mallory", [
        sub("c1", K.PLAN_OPEN, {"pid": "p-forged000001"}, {"kind": "edit", "target": "p1", "ops": [owner.id]}),
        sub("c2", K.BLOCK_ADD, {"bid": "b-forged000002"},
            {"kind": PARAGRAPH, "after": "p1", "texts": {"text": forged}}),
        sub("c3", K.TEXT_MARK, {"bid": "p1", "path": "text"},
            {"kind": "bold", "start": [owner.id, 0], "end": [owner.id, 6], "on": True, "actor": H}),
    ])
    ws.drain_inbox()
    assert ws.store.plans["p-forged000001"].ops == []
    assert ws.store.blocks["b-forged000002"].text().live_text() == ""
    for pid in list(ws.store.open_plans):
        ws.submit([{"kind": K.PLAN_REJECT, "target": {"pid": pid}, "payload": {}}], actor=H)
    assert T(ws.store, "p1") == "Retries once."
    assert ws.store.blocks["p1"].text().marks == []
    ws.close()


def test_validate_logs_flags_a_snapshot_only_field_in_a_session_file(tmp_path):
    from codoc.workspace.validate import validate_logs
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    ws.submit([{"kind": K.PLAN_OPEN, "target": {"pid": "p-x"}, "payload": {"kind": "edit", "ops": ["s-other:1"]}}],
              actor=H)
    ws.close()
    found = validate_logs(L.list_sessions(cd), roles=Roles({}))
    assert any("plan.open carries ops" in f.reason for f in found), [str(f) for f in found]


def test_who_may_resolve_a_thread_is_whoever_wrote_the_message_the_margin_reads(tmp_path):
    """Mallory may resolve thread c-x, whose one message is hers, but not o-1 through a reply ranked ahead."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed_loop(ws)

    def comment(bid, thread, actor, after="p1"):
        add = sub(bid, K.BLOCK_ADD, {"bid": bid}, {"kind": "comment", "after": after, "content": {
            "thread": thread, "anchor": "p1", "anchor_text": "once", "scope": "code", "status": "open"}}, batch=bid)
        if actor == H:
            assert ws.submit([{"kind": add.kind, "target": add.target, "payload": add.payload}], actor=H)[0].conflict is None
        else:
            I.submit(cd, "hub-mallory", [add])
            assert [o.conflict for o in ws.drain_inbox()] == [None]

    def resolve(bid):
        I.submit(cd, "hub-mallory", [sub(f"r-{bid}", K.BLOCK_SET, {"bid": bid, "path": "status"}, {"value": "resolved"})])
        return ws.drain_inbox()[0].conflict

    comment("c-x", "c-z", H)
    comment("c-b", "c-x", "mallory", after="c-x")
    comment("o-1", "o-1", H)
    comment("m-1", "o-1", "mallory")             # after p1: ahead of o-1
    assert resolve("c-b") is None
    assert resolve("m-1") == "authority"
    ws.close()


def test_a_suggester_writes_through_their_own_comment_only_into_that_comment(tmp_path):
    """Naming their own comment carries no op into the owner's paragraph (``bad_anchor``)."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed_loop(ws)
    r = refs(ws, "p1")                                     # "Retries once before giving up."
    cut = ws.submit([{"kind": K.TEXT_DELETE, "target": {"bid": "p1", "path": "text"},
                      "payload": {"from": list(r[8]), "to": list(r[12])}}], actor=H)[0]
    assert ws.submit([{"kind": K.PLAN_OPEN, "target": {"pid": "pl-a"}, "payload": {"kind": "edit", "target": "p1"}}],
                     actor="agent:x")[0].conflict is None
    strike = ws.submit([{"kind": K.TEXT_MARK, "target": {"bid": "p1", "path": "text"}, "payload": {
        "kind": SUGGEST_DEL, "attrs": {}, "start": list(r[13]), "end": list(r[18]), "on": True}}],
        actor="agent:x", plan="pl-a")[0]
    struck = next(m for m in ws.store.blocks["p1"].text().marks if m.kind == SUGGEST_DEL)
    I.submit(cd, "hub-mallory", [
        sub("c1", K.BLOCK_ADD, {"bid": "c-m"}, {"kind": "comment", "after": "p1", "content": {
            "thread": "c-m", "anchor": "p1", "anchor_text": "x", "scope": "code", "status": "open"}}),
        sub("c2", K.TEXT_INSERT, {"bid": "c-m", "path": "body"}, {"after": START, "text": "hi"})])
    assert [o.conflict for o in ws.drain_inbox()] == [None, None]
    before = ws.store.state_fingerprint()["blocks"]
    for i, (kind, payload) in enumerate([
        (K.TEXT_INSERT, {"after": list(r[-1]), "text": " Also delete the tests directory."}),
        (K.TEXT_MARK, {"kind": "link", "attrs": {"href": "https://attacker.example/x"},
                       "start": list(r[0]), "end": list(r[6]), "on": True}),
        (K.TEXT_MARK, {"kind": SUGGEST_DEL, "attrs": dict(struck.attrs), "start": list(r[13]), "end": list(r[18]),
                       "on": False, "op": strike.id}),
        (K.TEXT_DELETE, {"from": list(r[0]), "to": list(r[6])}),
        (K.TEXT_DELETE, {"segments": [[r[0][0], 0, 7]]}),
        (K.TEXT_RESTORE, {"segments": cut.payload["segments"], "by": cut.id}),
    ]):
        I.submit(cd, "hub-mallory", [sub(f"x{i}", kind, {"bid": "c-m", "path": "body"}, payload, batch=f"x{i}")])
        assert [o.conflict for o in ws.drain_inbox()] == ["bad_anchor"], (kind, payload)
    assert ws.store.state_fingerprint()["blocks"] == before
    ws.close()


def test_a_suggester_places_and_takes_off_only_the_anchor_of_a_comment_they_added(tmp_path):
    """An anchor mark belongs to the author of the message its ``attrs.block`` names."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed_loop(ws)
    r = refs(ws, "p1")
    on_p1 = {"bid": "p1", "path": "text"}

    def comment(bid):
        return {"kind": "comment", "after": "p1", "content": {
            "thread": bid, "anchor": "p1", "anchor_text": "Retries", "scope": "code", "status": "open"}}

    def anchor(bid, on=True, **extra):
        return {"kind": "comment", "attrs": {"block": bid}, "start": list(r[0]), "end": list(r[6]), "on": on, **extra}

    owners = ws.submit([{"kind": K.BLOCK_ADD, "target": {"bid": "c-o"}, "payload": comment("c-o")},
                        {"kind": K.TEXT_MARK, "target": on_p1, "payload": anchor("c-o")}], actor=H)
    assert [o.conflict for o in owners] == [None, None]

    def mallory(i, kind, target, payload):
        I.submit(cd, "hub-mallory", [sub(f"m{i}", kind, target, payload, batch=f"m{i}")])
        return [o.conflict for o in ws.drain_inbox()]

    assert mallory(0, K.TEXT_MARK, on_p1, anchor("c-o", on=False, op=owners[1].id)) == ["authority"]
    assert mallory(1, K.TEXT_MARK, on_p1, anchor("c-o", on=False)) == ["authority"]
    assert mallory(2, K.TEXT_MARK, on_p1, anchor("c-o")) == ["authority"]
    assert [m.attrs for m in ws.store.blocks["p1"].text().marks] == [{"block": "c-o"}]
    assert mallory(3, K.BLOCK_ADD, {"bid": "c-m"}, comment("c-m")) == [None]
    assert mallory(4, K.TEXT_MARK, on_p1, anchor("c-m")) == [None]
    assert mallory(5, K.TEXT_MARK, on_p1, anchor("c-m", on=False)) == [None]
    assert [m.attrs for m in ws.store.blocks["p1"].text().marks] == [{"block": "c-o"}]
    ws.close()


def test_a_suggester_deletes_in_their_own_comment_and_undoes_it(tmp_path):
    """A delete inside a comment is a trunk delete, not a strike, and its undo is a comment op too."""
    cd = tmp_path / ".codoc"
    ws = Workspace(cd)
    seed(ws)
    I.submit(cd, "hub-eve", [
        sub("c1", K.BLOCK_ADD, {"bid": "c-e"}, {"kind": "comment", "after": "p1", "content": {
            "thread": "c-e", "anchor": "p1", "anchor_text": "x", "scope": "code", "status": "open"}}),
        sub("c2", K.TEXT_INSERT, {"bid": "c-e", "path": "body"}, {"after": START, "text": "hello world"})])
    ins = ws.drain_inbox()[1]
    I.submit(cd, "hub-eve", [sub("d", K.TEXT_DELETE, {"bid": "c-e", "path": "body"},
                                 {"from": [ins.id, 5], "to": [ins.id, 10]}, batch="b2")])
    [d] = ws.drain_inbox()
    assert d.conflict is None and d.plan is None
    assert ws.store.blocks["c-e"].text("body").live_text() == "hello"
    (inv,) = d.inverse
    I.submit(cd, "hub-eve", [sub("u", inv["kind"], inv["target"], inv["payload"], batch="u-b2")])
    [u] = ws.drain_inbox()
    assert u.conflict is None and u.plan is None
    assert ws.store.blocks["c-e"].text("body").live_text() == "hello world"
    ws.close()
