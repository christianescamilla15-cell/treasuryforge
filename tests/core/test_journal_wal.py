"""The journal as a real WAL: ordered events, a checkpoint that says how far it got, and
crash tolerance that does not lose the event AFTER the crash.

Reasons (each test names its own):
  * defect reproduced 2026-11-24: after a torn final line, the next append was glued onto
    the fragment and the first good event after the restart was silently lost;
  * architecture invariant: the checkpoint is never ahead of the WAL and records which WAL
    event it already includes (`wal_seq`), so recovery replays exactly the missing tail.
"""

from __future__ import annotations

import json

from treasuryforge.journal import Journal


def test_first_event_after_a_torn_write_is_not_lost(tmp_path):
    # exact repro: crash mid-append leaves '{"x": "ro' without a newline; the process restarts
    j = Journal(str(tmp_path))
    j.append_event({"x": "a"})
    with open(j.ledger_path, "a", encoding="utf-8") as f:
        f.write('{"x": "ro')
    reopened = Journal(str(tmp_path))
    reopened.append_event({"x": "after the crash"})
    assert [e["x"] for e in reopened.read_ledger()] == ["a", "after the crash"]


def test_reopen_cuts_the_torn_tail_and_keeps_every_complete_line(tmp_path):
    j = Journal(str(tmp_path))
    for i in range(3):
        j.append_event({"i": i})
    with open(j.ledger_path, "a", encoding="utf-8") as f:
        f.write('{"i": 3, "torn": tr')
    Journal(str(tmp_path))
    with open(j.ledger_path, encoding="utf-8") as f:
        raw = f.read()
    assert raw.endswith("\n") and raw.count("\n") == 3
    assert [json.loads(line)["i"] for line in raw.splitlines()] == [0, 1, 2]


def test_a_torn_first_line_leaves_an_empty_ledger(tmp_path):
    # the crash hit the very first append: nothing complete survives, and nothing is invented
    Journal(str(tmp_path))
    with open(tmp_path / "ledger.jsonl", "w", encoding="utf-8") as f:
        f.write('{"i": 0, "to')
    j = Journal(str(tmp_path))
    assert j.read_ledger() == [] and j.last_seq == 0
    assert (tmp_path / "ledger.jsonl").read_bytes() == b""


def test_a_torn_tail_longer_than_one_scan_chunk_is_cut_to_the_last_newline(tmp_path):
    j = Journal(str(tmp_path))
    j.append_event({"i": 0})
    with open(j.ledger_path, "a", encoding="utf-8") as f:
        f.write('{"blob": "' + "x" * 10_000)                 # torn fragment spans several chunks
    assert [e["i"] for e in Journal(str(tmp_path)).read_ledger()] == [0]


def test_seq_is_monotonic_and_continues_across_reopen(tmp_path):
    j = Journal(str(tmp_path))
    assert [j.append_event({"k": n}) for n in range(3)] == [1, 2, 3]
    again = Journal(str(tmp_path))
    assert again.last_seq == 3 and again.append_event({"k": 3}) == 4
    assert [e["seq"] for e in again.read_ledger()] == [1, 2, 3, 4]


def test_checkpoint_records_the_last_wal_event_it_includes(tmp_path):
    j = Journal(str(tmp_path))
    j.checkpoint({"v": 0})
    assert j.load_state() == {"v": 0, "wal_seq": 0}            # nothing in the WAL yet
    j.append_event({"e": 1})
    j.append_event({"e": 2})
    j.checkpoint({"v": 2})
    assert j.load_state() == {"v": 2, "wal_seq": 2}
    j.append_event({"e": 3})                                    # WAL ahead of the checkpoint ...
    assert j.load_state()["wal_seq"] < j.last_seq               # ... never the other way round


def test_ledger_without_seq_from_an_older_version_starts_at_one(tmp_path):
    with open(tmp_path / "ledger.jsonl", "w", encoding="utf-8") as f:
        f.write('{"ts": 0}\n{"ts": 1}\n')
    j = Journal(str(tmp_path))
    assert j.last_seq == 0 and j.append_event({"ts": 2}) == 1
