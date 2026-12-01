"""Atomic control-file IO: a per-writer tmp, so two writers never race on one tmp name, and no tmp is left
behind."""
from __future__ import annotations

import json

import pytest

from codoc.workspace import layout


def _tmps(d):
    return sorted(p.name for p in d.iterdir() if p.name.endswith(".tmp"))


def test_atomic_write_writes_and_leaves_no_tmp(tmp_path):
    dest = tmp_path / "status.json"
    layout.atomic_write(dest, "hello")
    assert dest.read_text() == "hello"
    assert _tmps(tmp_path) == []


def test_write_json_roundtrips(tmp_path):
    dest = tmp_path / "status.json"
    layout.write_json(dest, {"state": "synced", "pending": ["b-1"]})
    assert json.loads(dest.read_text()) == {"state": "synced", "pending": ["b-1"]}
    assert _tmps(tmp_path) == []


def test_creates_missing_parent(tmp_path):
    dest = tmp_path / "nested" / "deep" / "out.json"
    layout.write_json(dest, {"ok": True})
    assert json.loads(dest.read_text()) == {"ok": True}


def test_repeated_writes_never_collide_on_tmp(tmp_path):
    dest = tmp_path / "status.json"
    for i in range(20):
        layout.write_json(dest, {"n": i})
    assert json.loads(dest.read_text()) == {"n": 19}
    assert _tmps(tmp_path) == []


def test_serialization_error_writes_nothing(tmp_path):
    dest = tmp_path / "out.json"
    with pytest.raises(TypeError):
        layout.write_json(dest, {"bad": object()})
    assert _tmps(tmp_path) == []
    assert not dest.exists()


def test_failed_replace_cleans_up_tmp(tmp_path):
    dest = tmp_path / "adir"          # a directory, so os.replace raises
    dest.mkdir()
    with pytest.raises(OSError):
        layout.atomic_write(dest, "x")
    assert _tmps(tmp_path) == []


def test_read_json_quarantines_a_corrupt_nonempty_file(tmp_path):
    """Moved aside, so the next writer, which merges over ``{}``, does not overwrite what it held."""
    dest = tmp_path / "offsets.json"
    dest.write_text('{"ide": [ truncated…')  # invalid JSON, non-empty
    assert layout.read_json(dest, default={}) == {}
    assert not dest.exists()
    corrupt = list(tmp_path.glob("offsets.json.corrupt-*"))
    assert len(corrupt) == 1
    assert "truncated" in corrupt[0].read_text()


def test_read_json_missing_and_empty_do_not_quarantine(tmp_path):
    missing = tmp_path / "nope.json"
    assert layout.read_json(missing, default={"d": 1}) == {"d": 1}
    empty = tmp_path / "empty.json"
    empty.write_text("   \n")
    assert layout.read_json(empty, default={}) == {}
    assert empty.exists()
    assert list(tmp_path.glob("*.corrupt-*")) == []
