"""close_epoch: the locked read-modify-write that closes a stale epoch without overwriting a session
that took the slot since the caller checked."""
from __future__ import annotations

import json

from codoc.workspace.epoch import EPOCH_STALE_SECONDS, activity_path, close_epoch


def _write(codoc_dir, *, open: bool, epoch_id: str) -> None:
    data = {
        "version": 1,
        "epoch": {"id": epoch_id, "open": open, "started_at": "2026-07-11T00:00:00+00:00", "ended_at": None},
    }
    activity_path(codoc_dir).write_text(json.dumps(data))


def test_closes_matching_stale_epoch(tmp_path):
    codoc_dir = tmp_path / ".codoc"
    codoc_dir.mkdir()
    _write(codoc_dir, open=True, epoch_id="ep-dead")

    assert close_epoch(codoc_dir, "ep-dead") is True

    healed = json.loads(activity_path(codoc_dir).read_text())
    assert healed["epoch"]["open"] is False
    assert healed["epoch"]["ended_at"]  # stamped


def test_refuses_when_a_newer_session_took_the_slot(tmp_path):
    codoc_dir = tmp_path / ".codoc"
    codoc_dir.mkdir()
    _write(codoc_dir, open=True, epoch_id="ep-fresh")

    assert close_epoch(codoc_dir, "ep-dead") is False

    still = json.loads(activity_path(codoc_dir).read_text())
    assert still["epoch"]["id"] == "ep-fresh"
    assert still["epoch"]["open"] is True


def test_refuses_when_same_id_but_freshly_rewritten(tmp_path):
    """The same session rewrote the file after the caller's check: a fresh mtime keeps it open."""
    codoc_dir = tmp_path / ".codoc"
    codoc_dir.mkdir()
    _write(codoc_dir, open=True, epoch_id="ep-1")
    mtime = activity_path(codoc_dir).stat().st_mtime
    assert close_epoch(codoc_dir, "ep-1", now=mtime + 1, stale_after=EPOCH_STALE_SECONDS) is False
    assert json.loads(activity_path(codoc_dir).read_text())["epoch"]["open"] is True


def test_closes_same_id_when_confirmed_stale_under_lock(tmp_path):
    codoc_dir = tmp_path / ".codoc"
    codoc_dir.mkdir()
    _write(codoc_dir, open=True, epoch_id="ep-1")
    mtime = activity_path(codoc_dir).stat().st_mtime

    assert close_epoch(codoc_dir, "ep-1", now=mtime + EPOCH_STALE_SECONDS + 1,
                       stale_after=EPOCH_STALE_SECONDS) is True
    assert json.loads(activity_path(codoc_dir).read_text())["epoch"]["open"] is False


def test_noop_when_already_closed(tmp_path):
    codoc_dir = tmp_path / ".codoc"
    codoc_dir.mkdir()
    _write(codoc_dir, open=False, epoch_id="ep-1")
    assert close_epoch(codoc_dir, "ep-1") is False


def test_empty_expected_id_matches_any_open_epoch(tmp_path):
    codoc_dir = tmp_path / ".codoc"
    codoc_dir.mkdir()
    _write(codoc_dir, open=True, epoch_id="ep-anything")
    assert close_epoch(codoc_dir, "") is True
    assert json.loads(activity_path(codoc_dir).read_text())["epoch"]["open"] is False


def test_every_epoch_a_turn_opens_has_an_id_its_stop_can_name(tmp_path):
    """A turn that opens with no epoch on disk opens one under its session's id."""
    from codoc.workspace.epoch import read_activity, reopen_epoch
    codoc_dir = tmp_path / ".codoc"
    codoc_dir.mkdir()
    reopen_epoch(codoc_dir, "realize-1")
    assert read_activity(codoc_dir)["epoch"]["id"] == "ep-realize-1"
    assert close_epoch(codoc_dir, "ep-abc") is False
    assert close_epoch(codoc_dir, "ep-realize-1") is True
