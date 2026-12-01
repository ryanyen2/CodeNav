"""Bootstrap: a tree from the per-file and organising passes, with coverage."""
from codoc.calculus.derive import description, title
from codoc.calculus.doc import fold_tree
from codoc.index.graph import Graph
from codoc.index.lang import get_adapter
from codoc.loops.bootstrap import _ensure_file_coverage, _project_prose, bootstrap
from codoc.workspace import Workspace
from tests.helpers import ROWS, fake_file, fake_org, row


def test_bootstrap_builds_a_tree_with_coverage_and_themes(tmp_path):
    ws = Workspace(tmp_path / ".codoc")
    res = bootstrap(ws, ROWS, Graph(), propose_file=fake_file, propose_org=fake_org,
                    propose_the_brief=lambda *a, **k: {}, concurrency=1)
    assert res.features == 4 and not res.skipped
    roots = fold_tree(ws.store.headings())
    titles = {r.id: title(ws.store, r.id) for r in roots}
    assert sorted(titles.values()) == ["Networking", "Store"]
    net = next(r for r in roots if titles[r.id] == "Networking")
    assert [title(ws.store, c.id) for c in net.children] == ["HTTP client"]
    assert [title(ws.store, g.id) for g in net.children[0].children] == ["Sending"]
    client = net.children[0].id
    assert description(ws.store, client) == "Sends requests.\n\nRetries **once** on timeout."
    # Coverage: the helper the model ignored is bound to the file's node; the invented symbol is dropped.
    owner = {b.symbol: b.feature for b in ws.store.bindings.values()}
    assert "store/db.py::_helper" in owner and "store/db.py::nope" not in owner
    assert owner["store/db.py::_helper"] == owner["store/db.py::open"]
    # Every segment is the loop's.
    assert all(s.actor == "loop" for b in ws.store.ordered() for s in b.text().segs)


def test_the_module_chunk_joins_the_files_first_feature(tmp_path):
    """A node the model made for ``__module__`` alone is dropped and the chunk
    goes to the first top-level node; a parent that owns only it is kept."""
    f = "eval.py"
    rows = [row(f, f"{f}::__module__"), row(f, f"{f}::run"), row(f, f"{f}::score")]
    ops = [{"id": "n1", "kind": "add_node", "title": "Running", "bindings": [f"{f}::run"]},
           {"id": "n2", "kind": "add_node", "parent_id": "n1", "title": "Scoring", "bindings": [f"{f}::score"]},
           {"id": "n3", "kind": "add_node", "title": "Module imports", "bindings": [f"{f}::__module__"]}]
    out = _ensure_file_coverage(ops, rows, f)
    assert [o["title"] for o in out] == ["Running", "Scoring"]
    assert out[0]["bindings"] == [f"{f}::run", f"{f}::__module__"]

    parent = [{"id": "n1", "kind": "add_node", "title": "Optimizer", "bindings": [f"{f}::__module__"]},
              {"id": "n2", "kind": "add_node", "parent_id": "n1", "title": "Steps", "bindings": [f"{f}::run", f"{f}::score"]}]
    assert [o["bindings"] for o in _ensure_file_coverage(parent, rows, f)] == [
        [f"{f}::__module__"], [f"{f}::run", f"{f}::score"]]


def test_the_top_level_follows_the_order_of_the_reply(tmp_path):
    """A standalone feature is placed by a move with no parent; a move that
    names a theme added later waits for it."""
    ws = Workspace(tmp_path / ".codoc")

    def org(features, edges, **kw):
        ids = {f["title"]: f["id"] for f in features}
        return [{"kind": "move_node", "feature_id": ids["HTTP client"], "parent_id": "t1"},
                {"kind": "move_node", "feature_id": ids["Store"]},
                {"id": "t1", "kind": "add_node", "title": "Networking", "description": "On the wire."}]

    bootstrap(ws, ROWS, Graph(), propose_file=fake_file, propose_org=org,
              propose_the_brief=lambda *a, **k: {}, concurrency=1)
    roots = fold_tree(ws.store.headings())
    assert [title(ws.store, r.id) for r in roots] == ["Store", "Networking"]
    assert [title(ws.store, c.id) for c in roots[1].children] == ["HTTP client"]


def test_a_theme_titled_like_a_feature_is_dropped_with_its_moves(tmp_path):
    """Titles compare as ``norm_key`` does: an IME's full-width letters and a
    doubled space are the same title."""
    ws = Workspace(tmp_path / ".codoc")

    def org(features, edges, **kw):
        client = next(f["id"] for f in features if f["title"] == "HTTP client")
        return [{"id": "t1", "kind": "add_node", "title": "ＨＴＴＰ  client", "description": "Same name."},
                {"kind": "move_node", "feature_id": client, "parent_id": "t1"}]

    bootstrap(ws, ROWS, Graph(), propose_file=fake_file, propose_org=org,
              propose_the_brief=lambda *a, **k: {}, concurrency=1)
    assert [title(ws.store, r.id) for r in fold_tree(ws.store.headings())] == ["HTTP client", "Store"]


def test_a_files_opening_ends_at_its_first_definition_in_any_language(tmp_path):
    src = "// Retries with backoff.\nimport { x } from './x';\n\nexport function send() {}\n"
    (tmp_path / "net.ts").write_text(src)
    _, headers = _project_prose(str(tmp_path), get_adapter("typescript").extract_chunks("net.ts", src))
    assert headers == [{"file": "net.ts", "opening": "// Retries with backoff.\nimport { x } from './x';"}]


def test_the_organizing_call_names_features_by_alias_and_an_unplaced_one_is_reported(tmp_path):
    ws = Workspace(tmp_path / ".codoc")
    seen: list[str] = []

    def org(features, edges, **kw):
        seen.extend(f["id"] for f in features)
        client = next(f["id"] for f in features if f["title"] == "HTTP client")
        return [{"id": "t1", "kind": "add_node", "title": "Networking", "description": "On the wire."},
                {"kind": "move_node", "feature_id": client, "parent_id": "t1"},
                {"kind": "move_node", "feature_id": "f99"}]          # a name the list does not hold

    res = bootstrap(ws, ROWS, Graph(), propose_file=fake_file, propose_org=org,
                    propose_the_brief=lambda *a, **k: {}, concurrency=1)
    assert all(i.startswith("f") and i[1:].isdigit() for i in seen)
    assert res.unplaced == ["Store"] and ("move_node", "unknown feature 'f99'") in res.refused


def test_a_chunk_a_parent_and_its_child_both_bind_goes_to_the_child():
    f = "eval.py"
    rows = [row(f, f"{f}::run"), row(f, f"{f}::score")]
    ops = [{"id": "n1", "kind": "add_node", "title": "Running", "bindings": [f"{f}::run", f"{f}::score"]},
           {"id": "n2", "kind": "add_node", "parent_id": "n1", "title": "Scoring", "bindings": [f"{f}::score"]},
           {"id": "n3", "kind": "add_node", "parent_id": "n1", "title": "Ranking", "bindings": [f"{f}::run"]},
           {"id": "n4", "kind": "add_node", "parent_id": "n2", "title": "Elsewhere", "bindings": ["other.py::x"]}]
    out = _ensure_file_coverage(ops, rows, f)
    assert [(o["title"], o["bindings"]) for o in out] == [
        ("Running", []), ("Scoring", [f"{f}::score"]), ("Ranking", [f"{f}::run"])]


def test_the_readme_is_found_in_any_case_and_leaves_room_for_the_package_metadata(tmp_path):
    (tmp_path / "readme.md").write_text("# ky\n" + "x" * 20_000)
    (tmp_path / "package.json").write_text('{"name": "ky"}')
    readme, _ = _project_prose(str(tmp_path), [])
    assert "--- readme.md ---" in readme and '{"name": "ky"}' in readme


def test_the_file_prompts_cache_prefix_holds_no_growing_title_list():
    """The titles landed so far change with every file, so they ride in the
    per-call tail; the instructions and the brief stay one cacheable prefix."""
    from codoc.llm.prompt import load_prompt, split_prompt
    prefix, tail = split_prompt(load_prompt("bootstrap_file"))
    assert not any("{existing_titles}" in p for p in prefix)
    assert "{existing_titles}" in tail and "{brief}" in "".join(prefix)


def test_the_file_calls_overlap_and_land_in_file_order(tmp_path):
    """A slow file holds back landing, not the other calls, and the tree
    follows file order whichever call returns first."""
    import threading
    import time
    ws = Workspace(tmp_path / ".codoc")
    rows = [row(f"m{i}.py", f"m{i}.py::f") for i in range(8)]
    lock, live, peak = threading.Lock(), [0], [0]

    def slow_file(file, chunks, edges, titles, **kw):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.4 if file == "m0.py" else 0.05)
        with lock:
            live[0] -= 1
        # Cited, so the style check asks nothing more and only the calls' overlap is timed.
        return [{"id": "n1", "kind": "add_node", "title": f"Feature {file}",
                 "description": f"[Does it](codoc:{chunks[0]['symbol']}).", "bindings": [chunks[0]["symbol"]]}]
    start = time.monotonic()
    bootstrap(ws, rows, Graph(), propose_file=slow_file, propose_org=fake_org,
              propose_the_brief=lambda *a, **k: {}, concurrency=4, organize=False)
    assert peak[0] >= 4
    assert time.monotonic() - start < 0.4 + 0.05 * 8      # not one call after another
    assert [title(ws.store, h.id) for h in ws.store.headings()] == [f"Feature m{i}.py" for i in range(8)]


def test_a_theme_lists_its_features_and_sees_only_their_opening_paragraphs(tmp_path):
    """One `features` list per theme instead of a move per feature; the org
    pass is shown each description's opening paragraph, not all of it."""
    ws = Workspace(tmp_path / ".codoc")
    seen: dict[str, str] = {}

    def org(features, edges, **kw):
        seen.update({f["title"]: f["description"] for f in features})
        ids = {f["title"]: f["id"] for f in features}
        return [{"kind": "move_node", "feature_id": ids["Store"]},
                {"id": "t1", "kind": "add_node", "title": "Networking", "description": "On the wire.",
                 "features": [ids["HTTP client"], "f99"]}]

    res = bootstrap(ws, ROWS, Graph(), propose_file=fake_file, propose_org=org,
                    propose_the_brief=lambda *a, **k: {}, concurrency=1)
    assert seen["HTTP client"] == "Sends requests."
    roots = fold_tree(ws.store.headings())
    assert [title(ws.store, r.id) for r in roots] == ["Store", "Networking"]
    assert [title(ws.store, c.id) for c in roots[1].children] == ["HTTP client"]
    assert not res.unplaced and ("move_node", "unknown feature 'f99'") in res.refused
