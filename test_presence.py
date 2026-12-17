"""Tests for presence.py. Standard library only:  python -m unittest -v test_presence

Nothing here touches the real Claude Code folder, the real runtime folder or
the real Discord pipe. Transcripts are synthetic and live in temp folders;
Discord is replaced by a small local stand-in (FakeDiscord).
"""

import contextlib
import datetime
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import presence  # noqa: E402

T0 = 1790000000.0                       # a fixed moment in 2026
SECRET_TEXT = "TOPSECRET_PROMPT_TEXT_9471"
SECRET_FOLDER = "SECRETPROJECT_FOLDER_5512"
SECRET_CWD = "SECRET_WORKDIR_2203"
MIDDLE_DOT = u"\u00b7"


def iso(epoch):
    whole = int(epoch)
    millis = int(round((epoch - whole) * 1000))
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(whole)) + ".%03dZ" % millis


def assistant(ts, message_id, request_id, inp=0, out=0, created=0, read=0, stop=None):
    record = {
        "type": "assistant",
        "timestamp": iso(ts),
        "requestId": request_id,
        "uuid": str(uuid.uuid4()),
        "cwd": "/work/" + SECRET_CWD,
        "message": {
            "id": message_id,
            "role": "assistant",
            "content": [{"type": "text", "text": SECRET_TEXT}],
            "usage": {
                "input_tokens": inp,
                "output_tokens": out,
                "cache_creation_input_tokens": created,
                "cache_read_input_tokens": read,
                "service_tier": "standard",
                "cache_creation": {"ephemeral_5m_input_tokens": created},
            },
        },
    }
    if stop is not None:
        record["message"]["stop_reason"] = stop
    return record


def other(ts, line_type="system"):
    """A line that is neither a prompt nor a reply (Claude Code writes many kinds)."""
    return {"type": line_type, "timestamp": iso(ts), "uuid": str(uuid.uuid4()),
            "subtype": "turn_duration", "content": SECRET_TEXT}


def user(ts, usage=None):
    record = {
        "type": "user",
        "timestamp": iso(ts),
        "uuid": str(uuid.uuid4()),
        "cwd": "/work/" + SECRET_CWD,
        "message": {"role": "user", "content": SECRET_TEXT},
    }
    if usage is not None:
        record["message"]["usage"] = usage
    return record


def encode(records):
    return b"".join(json.dumps(item).encode("utf-8") + b"\n" for item in records)


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="presence-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.claude = os.path.join(self.tmp, "claude")
        self.root = os.path.join(self.claude, "projects")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.root)
        os.makedirs(self.home)
        self.paths = presence.Paths(self.home)

    def write(self, relative, records, mode="wb", mtime=None):
        path = os.path.join(self.root, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = records if isinstance(records, bytes) else encode(records)
        with open(path, mode) as handle:
            handle.write(data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def scan(self, ledger, now=T0 + 10000):
        return presence.scan(ledger, self.root, now=now)


# --------------------------------------------------------------------------
# Number formatting
# --------------------------------------------------------------------------

class FormattingTests(unittest.TestCase):
    def test_tokens(self):
        self.assertEqual(presence.format_tokens(12340000000), "12.34B+")
        self.assertEqual(presence.format_tokens(812400000), "812.4M+")
        self.assertEqual(presence.format_tokens(45200), "45.2K+")
        self.assertEqual(presence.format_tokens(1000000000), "1.00B+")
        self.assertEqual(presence.format_tokens(1000000), "1.0M+")
        self.assertEqual(presence.format_tokens(1000), "1.0K+")
        self.assertEqual(presence.format_tokens(999), "999+")
        self.assertEqual(presence.format_tokens(0), "0")

    def test_tokens_round_down_never_up(self):
        self.assertEqual(presence.format_tokens(12349999999), "12.34B+")
        self.assertEqual(presence.format_tokens(999999999), "999.9M+")
        self.assertEqual(presence.format_tokens(45299), "45.2K+")

    def test_hours(self):
        self.assertEqual(presence.format_hours(120 * 3600 + 3599), "120h+")
        self.assertEqual(presence.format_hours(3600), "1h+")
        self.assertEqual(presence.format_hours(3599), "59m+")
        self.assertEqual(presence.format_hours(45 * 60), "45m+")
        self.assertEqual(presence.format_hours(59), "0m")
        self.assertEqual(presence.format_hours(0), "0m")

    def test_parse_timestamp(self):
        expected = datetime.datetime(2026, 7, 30, 1, 12, 35, 594000, tzinfo=datetime.timezone.utc).timestamp()
        self.assertAlmostEqual(presence.parse_timestamp("2026-07-30T01:12:35.594Z"), expected, 3)
        self.assertEqual(presence.parse_timestamp("1970-01-01T00:00:00Z"), 0)
        self.assertEqual(presence.parse_timestamp("2026-07-30T03:12:35+02:00"),
                         presence.parse_timestamp("2026-07-30T01:12:35Z"))
        self.assertEqual(presence.parse_timestamp(iso(T0)), T0)
        self.assertIsNone(presence.parse_timestamp("yesterday at noon, more or less"))
        self.assertIsNone(presence.parse_timestamp(None))
        self.assertIsNone(presence.parse_timestamp({"a": 1}))


# --------------------------------------------------------------------------
# Usage de-duplication
# --------------------------------------------------------------------------

class UsageTests(TempCase):
    def test_extract_reads_only_usage_ids_and_timestamp(self):
        raw = encode([assistant(T0, "msg_1", "req_1", inp=3, out=5, created=7, read=11)])
        timestamp, usage = presence.extract_line(raw)
        self.assertEqual(timestamp, T0)
        self.assertEqual(usage, ("msg_1", "req_1", 26))

    def test_usage_on_non_assistant_lines_is_ignored(self):
        raw = encode([user(T0, usage={"input_tokens": 999, "output_tokens": 999})])
        timestamp, usage = presence.extract_line(raw)
        self.assertEqual(timestamp, T0)
        self.assertIsNone(usage)

    def test_lines_without_the_keys_are_skipped_before_parsing(self):
        with mock.patch.object(presence.json, "loads", side_effect=AssertionError("parsed")):
            self.assertEqual(presence.extract_line(b'{"type":"mode","mode":"x"}\n'), (None, None))

    def test_repeated_message_lines_count_once(self):
        # One message streamed as three content block lines, then a second message.
        self.write("p1/a.jsonl", [
            assistant(T0, "msg_1", "req_1", inp=10, out=1, read=100),
            assistant(T0 + 1, "msg_1", "req_1", inp=10, out=1, read=100),
            assistant(T0 + 2, "msg_1", "req_1", inp=10, out=1, read=100),
            assistant(T0 + 3, "msg_2", "req_2", inp=20, out=2, read=200),
        ])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 111 + 222)
        self.assertEqual(len(ledger.seen), 2)

    def test_same_message_id_with_another_request_id_is_another_message(self):
        self.write("p1/a.jsonl", [
            assistant(T0, "msg_1", "req_1", inp=10),
            assistant(T0 + 1, "msg_1", "req_2", inp=10),
        ])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 20)

    def test_final_usage_wins_when_a_repeat_carries_more(self):
        # Early lines of a streamed message carry a partial output count.
        self.write("p1/a.jsonl", [
            assistant(T0, "msg_1", "req_1", inp=10, out=1),
            assistant(T0 + 1, "msg_1", "req_1", inp=10, out=1),
            assistant(T0 + 2, "msg_1", "req_1", inp=10, out=500),
        ])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 510)

    def test_message_copied_into_another_transcript_counts_once(self):
        # Resumed and forked sessions copy old messages into a new file.
        original = [assistant(T0, "msg_1", "req_1", inp=1000), assistant(T0 + 5, "msg_2", "req_2", inp=2000)]
        self.write("p1/a.jsonl", original)
        self.write("p1/b.jsonl", original + [assistant(T0 + 9, "msg_3", "req_3", inp=4000)])
        self.write("p1/a/subagents/agent-1.jsonl", original[:1])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 7000)
        self.assertEqual(len(ledger.seen), 3)
        self.assertEqual(sum(entry["tokens"] for entry in ledger.files.values()), 7000)

    def test_subfolder_transcripts_are_included(self):
        self.write("p1/session/subagents/agent-7.jsonl", [assistant(T0, "msg_9", "req_9", out=42)])
        ledger = presence.Ledger()
        stats = self.scan(ledger)
        self.assertEqual(stats["files_seen"], 1)
        self.assertEqual(ledger.tokens, 42)

    def test_bad_lines_do_not_stop_a_scan(self):
        data = (b"not json at all\n" + b'{"timestamp": 5, "usage": [1,2]}\n' + b"\n"
                + encode([assistant(T0, "msg_1", "req_1", inp=7)]) + b'[1, 2, "usage"]\n')
        self.write("p1/a.jsonl", data)
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 7)


# --------------------------------------------------------------------------
# Active hours
# --------------------------------------------------------------------------

class ActiveTimeTests(TempCase):
    def test_gaps_under_five_minutes_are_summed(self):
        self.write("p1/a.jsonl", [
            user(T0), user(T0 + 60), user(T0 + 120),    # 120 s active
            user(T0 + 120 + 600),                       # 10 minute gap: not counted
            user(T0 + 120 + 600 + 30),                  # 30 s active
        ])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertAlmostEqual(ledger.per_file_seconds(), 150.0, 3)
        self.assertAlmostEqual(ledger.clock_seconds(), 150.0, 3)
        self.assertEqual(len(ledger.intervals), 2)

    def test_a_gap_of_exactly_five_minutes_is_not_active(self):
        self.write("p1/a.jsonl", [user(T0), user(T0 + 300), user(T0 + 300 + 299)])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertAlmostEqual(ledger.per_file_seconds(), 299.0, 3)
        self.assertAlmostEqual(ledger.clock_seconds(), 299.0, 3)

    def test_gaps_are_per_file_for_the_per_file_total(self):
        self.write("p1/a.jsonl", [user(T0), user(T0 + 100)])
        self.write("p1/b.jsonl", [user(T0 + 5000), user(T0 + 5040)])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertAlmostEqual(ledger.per_file_seconds(), 140.0, 3)
        self.assertAlmostEqual(ledger.files["p1/a.jsonl"]["active_seconds"], 100.0, 3)
        self.assertAlmostEqual(ledger.files["p1/b.jsonl"]["active_seconds"], 40.0, 3)

    def test_clock_time_does_not_double_count_copies_or_parallel_sessions(self):
        base = [user(T0), user(T0 + 100), user(T0 + 200)]
        self.write("p1/a.jsonl", base)
        self.write("p1/b.jsonl", base + [user(T0 + 250)])         # a copy plus 50 s
        self.write("p1/c.jsonl", [user(T0 + 50), user(T0 + 150)])   # a parallel session
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertAlmostEqual(ledger.per_file_seconds(), 200 + 250 + 100, 3)
        self.assertAlmostEqual(ledger.clock_seconds(), 250.0, 3)
        self.assertEqual(ledger.hours_seconds("clock"), ledger.clock_seconds())
        self.assertEqual(ledger.hours_seconds("per_file"), ledger.per_file_seconds())

    def test_timestamps_out_of_order_never_subtract(self):
        self.write("p1/a.jsonl", [user(T0 + 100), user(T0), user(T0 + 50)])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertAlmostEqual(ledger.per_file_seconds(), 50.0, 3)
        self.assertAlmostEqual(ledger.clock_seconds(), 100.0, 3)

    def test_merge_intervals(self):
        merged = presence.merge_intervals(
            [[900, 1000], [0, 10], [200, 250], [5, 20], [1300, 1310], [1609.9, 1700]], 300)
        # 5 overlaps 0..10; 200 is 180 s after 20; 900 is 650 s after 250;
        # 1300 is exactly 300 s after 1000 (not merged); 1609.9 is 299.9 s after 1310.
        self.assertEqual(merged, [[0, 250], [900, 1000], [1300, 1700]])


# --------------------------------------------------------------------------
# The ledger
# --------------------------------------------------------------------------

class LedgerTests(TempCase):
    def test_totals_are_kept_when_a_file_disappears(self):
        keep = self.write("p1/keep.jsonl", [assistant(T0, "msg_1", "req_1", inp=100), user(T0 + 60)])
        gone = self.write("p1/gone.jsonl", [assistant(T0 + 1000, "msg_2", "req_2", inp=900), user(T0 + 1090)])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 1000)
        self.assertAlmostEqual(ledger.per_file_seconds(), 150.0, 3)
        self.assertEqual(ledger.file_counts(), (2, 0))

        os.remove(gone)
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 1000)
        self.assertAlmostEqual(ledger.per_file_seconds(), 150.0, 3)
        self.assertAlmostEqual(ledger.clock_seconds(), 150.0, 3)
        self.assertEqual(ledger.file_counts(), (1, 1))
        self.assertTrue(ledger.files["p1/gone.jsonl"]["gone"])

        # The same holds after a save and a fresh load, and with every file gone.
        presence.save_ledger(ledger, self.paths.state)
        os.remove(keep)
        reloaded = presence.load_ledger(self.paths.state)
        self.scan(reloaded)
        self.assertEqual(reloaded.tokens, 1000)
        self.assertAlmostEqual(reloaded.per_file_seconds(), 150.0, 3)
        self.assertEqual(reloaded.file_counts(), (0, 2))

    def test_a_file_that_comes_back_is_not_counted_twice(self):
        records = [assistant(T0, "msg_1", "req_1", inp=100), user(T0 + 60)]
        path = self.write("p1/a.jsonl", records, mtime=T0 + 100)
        ledger = presence.Ledger()
        self.scan(ledger)
        os.rename(path, path + ".hidden")
        self.scan(ledger)
        self.assertEqual(ledger.file_counts(), (0, 1))
        os.rename(path + ".hidden", path)
        self.scan(ledger)
        self.assertEqual(ledger.file_counts(), (1, 0))
        self.assertEqual(ledger.tokens, 100)
        self.assertAlmostEqual(ledger.per_file_seconds(), 60.0, 3)

    def test_resume_from_byte_offset_when_a_file_grows(self):
        first = encode([assistant(T0, "msg_1", "req_1", inp=100), user(T0 + 10)])
        path = self.write("p1/a.jsonl", first, mtime=T0 + 10)
        ledger = presence.Ledger()
        stats = self.scan(ledger)
        entry = ledger.files["p1/a.jsonl"]
        self.assertEqual(stats["bytes_read"], len(first))
        self.assertEqual(entry["offset"], len(first))
        self.assertEqual(ledger.tokens, 100)

        more = encode([user(T0 + 40), assistant(T0 + 70, "msg_2", "req_2", inp=50)])
        self.write("p1/a.jsonl", more, mode="ab", mtime=T0 + 70)
        opened = []
        real_open = open

        def spy(file, *args, **kwargs):
            handle = real_open(file, *args, **kwargs)
            if file == path:
                opened.append(handle)
            return handle

        with mock.patch("builtins.open", side_effect=spy):
            stats = self.scan(ledger)
        # Only the appended bytes were read, starting at the stored offset.
        self.assertEqual(stats["files_read"], 1)
        self.assertEqual(stats["bytes_read"], len(more))
        self.assertEqual(entry["offset"], len(first) + len(more))
        self.assertEqual(entry["offset"], os.path.getsize(path))
        self.assertEqual(ledger.tokens, 150)
        # The gap across the resume point (10 -> 40) counts, using the stored last timestamp.
        self.assertAlmostEqual(entry["active_seconds"], 10 + 30 + 30, 3)
        self.assertAlmostEqual(ledger.clock_seconds(), 70.0, 3)
        self.assertEqual(len(opened), 1)

        stats = self.scan(ledger)
        self.assertEqual(stats["files_read"], 0)
        self.assertEqual(stats["bytes_read"], 0)

    def test_resume_does_not_recount_a_message_split_across_two_scans(self):
        path = self.write("p1/a.jsonl", [assistant(T0, "msg_1", "req_1", inp=10, out=1)], mtime=T0)
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 11)
        self.write("p1/a.jsonl", [assistant(T0 + 1, "msg_1", "req_1", inp=10, out=90)], mode="ab", mtime=T0 + 1)
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 100)
        self.assertEqual(len(ledger.seen), 1)
        self.assertEqual(ledger.files["p1/a.jsonl"]["tokens"], 100)
        self.assertEqual(os.path.getsize(path), ledger.files["p1/a.jsonl"]["offset"])

    def test_a_half_written_last_line_waits_for_the_next_scan(self):
        whole = encode([assistant(T0, "msg_1", "req_1", inp=100)])
        second = encode([assistant(T0 + 5, "msg_2", "req_2", inp=50)])
        self.write("p1/a.jsonl", whole + second[:40], mtime=T0 + 5)
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 100)
        self.assertEqual(ledger.files["p1/a.jsonl"]["offset"], len(whole))
        self.write("p1/a.jsonl", second[40:], mode="ab", mtime=T0 + 6)
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 150)
        self.assertEqual(ledger.files["p1/a.jsonl"]["offset"], len(whole) + len(second))

    def test_a_rewritten_shorter_file_cannot_double_count(self):
        records = [assistant(T0 + i * 10, "msg_%d" % i, "req_%d" % i, inp=100) for i in range(6)]
        self.write("p1/a.jsonl", records, mtime=T0 + 60)
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 600)
        self.write("p1/a.jsonl", records[:3], mtime=T0 + 70)
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 600)
        self.assertAlmostEqual(ledger.per_file_seconds(), 50.0, 3)
        self.assertAlmostEqual(ledger.clock_seconds(), 50.0, 3)

    def test_save_and_load_round_trip(self):
        self.write("p1/a.jsonl", [assistant(T0, "msg_1", "req_1", inp=123456789), user(T0 + 77.25)])
        self.write("p2/b.jsonl", [assistant(T0 + 900, "msg_2", "req_2", read=4000000000)])
        ledger = presence.Ledger()
        self.scan(ledger)
        ledger.streak = {"start": T0, "seen": T0 + 5}
        self.assertTrue(presence.save_ledger(ledger, self.paths.state))
        self.assertFalse(ledger.dirty)
        loaded = presence.load_ledger(self.paths.state)
        self.assertEqual(loaded.tokens, ledger.tokens)
        self.assertEqual(loaded.seen, ledger.seen)
        self.assertEqual(loaded.files, ledger.files)
        self.assertEqual(loaded.streak, ledger.streak)
        self.assertAlmostEqual(loaded.clock_seconds(), ledger.clock_seconds(), 2)
        self.assertEqual(loaded.first_scan["files"], 2)
        # A loaded ledger skips unchanged files without opening them.
        with mock.patch.object(presence, "scan_file", side_effect=AssertionError("opened")):
            stats = self.scan(loaded)
        self.assertEqual(stats["files_read"], 0)
        self.assertFalse(stats["first"])

    def test_backup_comes_only_from_a_finished_scan_and_rescues_a_damaged_state(self):
        self.write("p1/a.jsonl", [assistant(T0, "msg_1", "req_1", inp=100)])
        ledger = presence.Ledger()
        presence.save_ledger(ledger, self.paths.state)          # mid first scan: no backup yet
        self.assertFalse(os.path.exists(self.paths.state + ".bak"))
        self.scan(ledger)
        presence.save_ledger(ledger, self.paths.state)
        self.assertTrue(os.path.exists(self.paths.state + ".bak"))
        self.assertEqual(sorted(os.listdir(self.home)), ["state.json", "state.json.bak"])
        with open(self.paths.state, "w") as handle:
            handle.write("garbage")
        self.assertEqual(presence.load_ledger(self.paths.state).tokens, 100)

    def test_a_damaged_state_file_is_set_aside_not_deleted(self):
        with open(self.paths.state, "w") as handle:
            handle.write("{ this is not json")
        ledger = presence.load_ledger(self.paths.state)
        self.assertEqual(ledger.tokens, 0)
        self.assertTrue(os.path.exists(self.paths.state + ".unreadable"))

    def test_state_file_holds_numbers_and_hashes_not_transcript_text(self):
        self.write("p1/a.jsonl", [assistant(T0, "msg_PRIVATE_ID", "req_PRIVATE_ID", inp=5), user(T0 + 1)])
        ledger = presence.Ledger()
        self.scan(ledger)
        presence.save_ledger(ledger, self.paths.state)
        with open(self.paths.state, "r", encoding="utf-8") as handle:
            text = handle.read()
        for marker in (SECRET_TEXT, SECRET_CWD, "msg_PRIVATE_ID", "req_PRIVATE_ID"):
            self.assertNotIn(marker, text)


# --------------------------------------------------------------------------
# Working / Idle, the streak and the card
# --------------------------------------------------------------------------

class CardTests(unittest.TestCase):
    CONFIG = dict(presence.DEFAULT_CONFIG, plan_label="Max 20x", idle_minutes=15.0,
                  working_seconds=90.0, update_seconds=15.0)

    def test_state_thresholds(self):
        self.assertEqual(presence.presence_state(T0, T0 + 0, 90, 900), "Working")
        self.assertEqual(presence.presence_state(T0, T0 + 90, 90, 900), "Working")
        self.assertEqual(presence.presence_state(T0, T0 + 91, 90, 900), "Idle")
        self.assertEqual(presence.presence_state(T0, T0 + 900, 90, 900), "Idle")
        self.assertIsNone(presence.presence_state(T0, T0 + 901, 90, 900))
        self.assertIsNone(presence.presence_state(0.0, T0, 90, 900))

    def test_streak_starts_at_first_activity_after_a_clear(self):
        streak = presence.update_streak(None, "Working", T0, 900)
        self.assertEqual(streak, {"start": T0, "seen": T0})
        streak = presence.update_streak(streak, "Working", T0 + 400, 900)
        self.assertEqual(streak, {"start": T0, "seen": T0 + 400})
        streak = presence.update_streak(streak, "Idle", T0 + 400, 900)
        self.assertEqual(streak["start"], T0)
        self.assertIsNone(presence.update_streak(streak, None, T0 + 400, 900))
        streak = presence.update_streak(None, "Working", T0 + 5000, 900)
        self.assertEqual(streak["start"], T0 + 5000)

    def test_streak_restarts_if_the_daemon_missed_a_long_gap(self):
        stored = {"start": T0, "seen": T0 + 100}
        streak = presence.update_streak(stored, "Working", T0 + 100 + 901, 900)
        self.assertEqual(streak["start"], T0 + 100 + 901)

    def test_card_text(self):
        activity = presence.build_activity(
            self.CONFIG, "Working", {"start": T0 + 0.9, "seen": T0 + 5}, 12340000000, 120 * 3600 + 12)
        self.assertEqual(activity, {
            "details": "Max 20x %s Working" % MIDDLE_DOT,
            "state": "12.34B+ tokens %s 120h+ all time" % MIDDLE_DOT,
            "timestamps": {"start": int(T0)},
        })
        idle = presence.build_activity(self.CONFIG, "Idle", {"start": T0, "seen": T0}, 45200, 1800)
        self.assertEqual(idle["details"], "Max 20x %s Idle" % MIDDLE_DOT)
        self.assertEqual(idle["state"], "45.2K+ tokens %s 30m+ all time" % MIDDLE_DOT)

    def test_empty_plan_label_shows_just_the_state(self):
        config = dict(self.CONFIG, plan_label="   ")
        activity = presence.build_activity(config, "Working", {"start": T0, "seen": T0}, 1, 1)
        self.assertEqual(activity["details"], "Working")

    def test_no_image_assets_unless_configured(self):
        activity = presence.build_activity(self.CONFIG, "Working", {"start": T0, "seen": T0}, 1, 1)
        self.assertNotIn("assets", activity)
        config = dict(self.CONFIG, large_image="logo", large_text="Claude Code")
        activity = presence.build_activity(config, "Working", {"start": T0, "seen": T0}, 1, 1)
        self.assertEqual(activity["assets"], {"large_image": "logo", "large_text": "Claude Code"})

    def test_text_limits(self):
        config = dict(self.CONFIG, plan_label="x" * 500)
        activity = presence.build_activity(config, "Working", {"start": T0, "seen": T0}, 10 ** 15, 10 ** 9)
        for key in ("details", "state"):
            self.assertGreaterEqual(len(activity[key]), 2)
            self.assertLessEqual(len(activity[key]), 128)

    def test_no_state_means_no_activity_and_a_clearing_payload(self):
        self.assertIsNone(presence.build_activity(self.CONFIG, None, None, 5, 5))
        payload = presence.activity_payload(None, pid=4321, nonce="n-1")
        self.assertEqual(payload, {"cmd": "SET_ACTIVITY", "args": {"pid": 4321, "activity": None}, "nonce": "n-1"})

    def test_payload_shape(self):
        payload = presence.activity_payload({"details": "Working"})
        self.assertEqual(payload["cmd"], "SET_ACTIVITY")
        self.assertEqual(payload["args"]["pid"], os.getpid())
        uuid.UUID(payload["nonce"])
        self.assertNotEqual(payload["nonce"], presence.activity_payload({"details": "Working"})["nonce"])


# --------------------------------------------------------------------------
# Frames and pipe locations
# --------------------------------------------------------------------------

class FrameTests(unittest.TestCase):
    def test_round_trip(self):
        payload = {"cmd": "SET_ACTIVITY", "args": {"pid": 7, "activity": {"details": "Max 20x %s Idle" % MIDDLE_DOT}},
                   "nonce": "abc"}
        frame = presence.encode_frame(presence.OP_FRAME, payload)
        opcode, decoded, rest = presence.decode_frame(frame)
        self.assertEqual((opcode, decoded, rest), (presence.OP_FRAME, payload, b""))

    def test_header_is_two_little_endian_uint32(self):
        frame = presence.encode_frame(presence.OP_HANDSHAKE, {"v": 1, "client_id": "123456789012345678"})
        body = b'{"v":1,"client_id":"123456789012345678"}'
        self.assertEqual(frame[0:4], b"\x00\x00\x00\x00")
        self.assertEqual(frame[4:8], struct.pack("<I", len(body)))
        self.assertEqual(frame[8:], body)
        self.assertEqual(presence.encode_frame(3, b"")[:8], b"\x03\x00\x00\x00\x00\x00\x00\x00")

    def test_length_counts_utf8_bytes_not_characters(self):
        frame = presence.encode_frame(1, {"t": MIDDLE_DOT})
        self.assertEqual(struct.unpack("<II", frame[:8])[1], len(frame) - 8)
        self.assertIn(MIDDLE_DOT.encode("utf-8"), frame)

    def test_partial_and_back_to_back_frames(self):
        first = presence.encode_frame(1, {"a": 1})
        second = presence.encode_frame(4, {"b": 2})
        stream = first + second
        for cut in range(len(first)):
            self.assertIsNone(presence.decode_frame(stream[:cut]))
        opcode, payload, rest = presence.decode_frame(stream)
        self.assertEqual((opcode, payload), (1, {"a": 1}))
        self.assertEqual(presence.decode_frame(rest), (4, {"b": 2}, b""))

    def test_absurd_length_is_refused(self):
        with self.assertRaises(presence.IPCError):
            presence.decode_frame(struct.pack("<II", 1, 2 ** 31) + b"x")

    def test_pipe_locations(self):
        windows = presence.ipc_paths("win32", {})
        self.assertEqual(windows[0], "\\\\?\\pipe\\discord-ipc-0")
        self.assertEqual(windows[-1], "\\\\?\\pipe\\discord-ipc-9")
        self.assertEqual(len(windows), 10)
        mac = presence.ipc_paths("darwin", {"TMPDIR": "/var/folders/ab/T/"})
        self.assertEqual(mac[0], "/var/folders/ab/T/discord-ipc-0")
        self.assertIn("/tmp/discord-ipc-9", mac)
        linux = presence.ipc_paths("linux", {"XDG_RUNTIME_DIR": "/run/user/1000", "TMPDIR": "/t", "TMP": "/t"})
        self.assertEqual(linux[0], "/run/user/1000/discord-ipc-0")
        self.assertIn("/run/user/1000/app/com.discordapp.Discord/discord-ipc-0", linux)
        self.assertIn("/run/user/1000/snap.discord/discord-ipc-0", linux)
        self.assertLess(linux.index("/run/user/1000/discord-ipc-9"), linux.index("/t/discord-ipc-0"))
        self.assertLess(linux.index("/t/discord-ipc-0"), linux.index("/tmp/discord-ipc-0"))
        self.assertEqual(presence.ipc_paths("linux", {})[0], "/tmp/discord-ipc-0")


# --------------------------------------------------------------------------
# A local stand-in for the Discord desktop app
# --------------------------------------------------------------------------

class FakeDiscord(object):
    """Speaks the Discord IPC framing on a private local pipe or unix socket."""

    def __init__(self, folder):
        self.handshakes = []
        self.activities = []
        self.pids = []
        self.pongs = []
        self.opcodes = []
        self.reject_handshake = False
        self.reject_activity = False
        self.ping_after_ready = False
        self.ping_before_reply = False
        self.drop_on_activity = False
        self.sessions = 0
        self._closing = False
        if os.name == "nt":
            from multiprocessing.connection import Listener
            name = "claude-presence-test-%d-%s" % (os.getpid(), uuid.uuid4().hex[:10])
            self._server_path = "\\\\.\\pipe\\" + name
            self.path = "\\\\?\\pipe\\" + name          # the form the real client uses
            self._listener = Listener(self._server_path, family="AF_PIPE")
        else:
            import socket
            self.path = self._server_path = os.path.join(folder, "discord-ipc-0")
            self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._listener.bind(self.path)
            self._listener.listen(4)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _accept(self):
        if os.name == "nt":
            return self._listener.accept()
        return self._listener.accept()[0]

    @staticmethod
    def _recv(connection):
        if os.name == "nt":
            return connection.recv_bytes()
        data = connection.recv(65536)
        if not data:
            raise EOFError()
        return data

    @staticmethod
    def _send(connection, data):
        if os.name == "nt":
            connection.send_bytes(data)
        else:
            connection.sendall(data)

    def _serve(self):
        while not self._closing:
            try:
                connection = self._accept()
            except Exception:
                return
            try:
                if not self._closing:
                    self.sessions += 1
                    self._session(connection)
            except (EOFError, OSError):
                pass
            finally:
                try:
                    connection.close()
                except OSError:
                    pass

    def _session(self, connection):
        buffer = b""
        while True:
            parsed = presence.decode_frame(buffer)
            if parsed is None:
                buffer += self._recv(connection)
                continue
            opcode, payload, buffer = parsed
            self.opcodes.append(opcode)
            if opcode == presence.OP_HANDSHAKE:
                self.handshakes.append(payload)
                if self.reject_handshake:
                    self._send(connection, presence.encode_frame(
                        presence.OP_CLOSE, {"code": 4000, "message": "Invalid Client ID"}))
                    return
                self._send(connection, presence.encode_frame(presence.OP_FRAME, {
                    "cmd": "DISPATCH", "evt": "READY", "nonce": None,
                    "data": {"v": 1, "config": {"environment": "production"}}}))
                if self.ping_after_ready:
                    self._send(connection, presence.encode_frame(presence.OP_PING, {"n": 7}))
            elif opcode == presence.OP_FRAME and payload.get("cmd") == "SET_ACTIVITY":
                if self.drop_on_activity:
                    self.drop_on_activity = False
                    return
                self.activities.append(payload["args"]["activity"])
                self.pids.append(payload["args"]["pid"])
                if self.ping_before_reply:
                    self._send(connection, presence.encode_frame(presence.OP_PING, {"n": 8}))
                if self.reject_activity:
                    reply = {"cmd": "SET_ACTIVITY", "evt": "ERROR", "nonce": payload["nonce"],
                             "data": {"code": 4000, "message": "bad activity"}}
                else:
                    reply = {"cmd": "SET_ACTIVITY", "evt": None, "nonce": payload["nonce"],
                             "data": payload["args"]["activity"]}
                self._send(connection, presence.encode_frame(presence.OP_FRAME, reply))
            elif opcode == presence.OP_PONG:
                self.pongs.append(payload)

    def stop(self):
        self._closing = True
        try:                                   # wake the accept call
            presence.open_transport(self.path).close()
        except Exception:
            pass
        self._thread.join(3)
        try:
            self._listener.close()
        except Exception:
            pass


def wait_for(condition, seconds=3.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


class IPCTests(TempCase):
    def setUp(self):
        super(IPCTests, self).setUp()
        self.server = FakeDiscord(self.tmp)
        self.addCleanup(self.server.stop)

    def connect(self):
        ipc = presence.DiscordIPC("123456789012345678", [self.server.path])
        self.addCleanup(ipc.close)
        ipc.connect()
        return ipc

    def test_handshake_then_set_and_clear(self):
        ipc = self.connect()
        self.assertEqual(self.server.handshakes, [{"v": 1, "client_id": "123456789012345678"}])
        self.assertEqual(self.server.opcodes, [presence.OP_HANDSHAKE])
        activity = {"details": "Max 20x %s Working" % MIDDLE_DOT, "state": "1.0K+ tokens %s 2h+ all time" % MIDDLE_DOT,
                    "timestamps": {"start": 1790000000}}
        self.assertTrue(ipc.set_activity(activity))
        self.assertTrue(ipc.set_activity(None))
        self.assertEqual(self.server.activities, [activity, None])
        self.assertEqual(self.server.pids, [os.getpid(), os.getpid()])
        self.assertEqual(self.server.opcodes, [presence.OP_HANDSHAKE, presence.OP_FRAME, presence.OP_FRAME])

    def test_skips_pipes_that_do_not_exist(self):
        missing = self.server.path + "-missing"
        ipc = presence.DiscordIPC("123456789012345678", [missing, self.server.path])
        self.addCleanup(ipc.close)
        ipc.connect()
        self.assertEqual(len(self.server.handshakes), 1)

    def test_no_discord_is_an_ordinary_error(self):
        ipc = presence.DiscordIPC("123456789012345678", [self.server.path + "-missing"])
        with self.assertRaises(presence.IPC_ERRORS):
            ipc.connect()
        with self.assertRaises(presence.IPC_ERRORS):
            ipc.set_activity(None)

    def test_ping_is_answered_with_the_same_data(self):
        self.server.ping_after_ready = True
        ipc = self.connect()
        self.assertTrue(wait_for(lambda: (ipc.poll(), bool(self.server.pongs))[1]))
        self.assertEqual(self.server.pongs, [{"n": 7}])
        self.server.ping_before_reply = True
        self.assertTrue(ipc.set_activity({"details": "Working"}))
        self.assertTrue(wait_for(lambda: len(self.server.pongs) == 2))
        self.assertEqual(self.server.pongs[1], {"n": 8})

    def test_rejected_client_id_reports_the_close_code(self):
        self.server.reject_handshake = True
        ipc = presence.DiscordIPC("1", [self.server.path])
        with self.assertRaises(presence.IPCError) as caught:
            ipc.connect()
        self.assertIn("4000", str(caught.exception))
        self.assertIsNone(ipc.transport)

    def test_rejected_activity_keeps_the_connection(self):
        ipc = self.connect()
        self.server.reject_activity = True
        with self.assertRaises(presence.ActivityRejected):
            ipc.set_activity({"details": "x"})
        self.server.reject_activity = False
        self.assertTrue(ipc.set_activity({"details": "Working"}))

    def test_a_dropped_pipe_raises_an_ordinary_error(self):
        ipc = self.connect()
        self.server.drop_on_activity = True
        with self.assertRaises(presence.IPC_ERRORS):
            ipc.set_activity({"details": "Working"})
            for _ in range(50):          # the close may land a moment later
                time.sleep(0.02)
                ipc.poll()
                ipc.set_activity({"details": "Working"})

    def test_probe_opens_and_closes_without_a_handshake(self):
        self.assertEqual(presence.probe_pipe([self.server.path + "-missing", self.server.path]), 1)
        self.assertIsNone(presence.probe_pipe([self.server.path + "-missing"]))
        self.assertTrue(wait_for(lambda: self.server.sessions >= 1))
        self.assertEqual(self.server.handshakes, [])


# --------------------------------------------------------------------------
# The daemon, one tick at a time, against the stand-in
# --------------------------------------------------------------------------

class FakeTime(object):
    def __init__(self, start):
        self.now = start

    def clock(self):
        return self.now

    def monotonic(self):
        return self.now


class DaemonTests(TempCase):
    def setUp(self):
        super(DaemonTests, self).setUp()
        self.server = FakeDiscord(self.tmp)
        self.addCleanup(self.server.stop)
        self.lines = []
        self.config = dict(presence.DEFAULT_CONFIG, client_id="123456789012345678", plan_label="Max 20x",
                           working_seconds=90.0, idle_minutes=15.0, update_seconds=15.0)
        self.time = FakeTime(float(int(time.time())))

    def daemon(self, pipe=None):
        daemon = presence.Daemon(
            self.config, self.paths, self.lines.append, root=self.root,
            pipe_paths=[pipe or self.server.path], clock=self.time.clock, monotonic=self.time.monotonic)
        self.addCleanup(daemon._drop)
        return daemon

    def test_working_idle_clear_and_a_new_streak(self):
        start = self.time.now
        path = self.write(SECRET_FOLDER + "/a.jsonl", [
            assistant(start - 50, "msg_1", "req_1", inp=1500),
            user(start - 20),
        ], mtime=start - 5)
        daemon = self.daemon()

        daemon.tick()
        self.assertEqual(len(self.server.activities), 1)
        self.assertEqual(self.server.activities[0], {
            "details": "Max 20x %s Working" % MIDDLE_DOT,
            "state": "1.5K+ tokens %s 0m all time" % MIDDLE_DOT,
            "timestamps": {"start": int(start - 5)},
        })
        self.assertEqual(self.server.handshakes, [{"v": 1, "client_id": "123456789012345678"}])

        self.time.now = start + 1
        daemon.tick()                               # nothing changed: nothing sent
        self.assertEqual(len(self.server.activities), 1)

        self.time.now = start + 100                 # last write is now 105 s old
        daemon.tick()
        self.assertEqual(self.server.activities[-1]["details"], "Max 20x %s Idle" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["timestamps"], {"start": int(start - 5)})

        self.write(SECRET_FOLDER + "/a.jsonl", [assistant(start + 110, "msg_2", "req_2", inp=2500)],
                   mode="ab", mtime=start + 110)
        self.time.now = start + 116
        daemon.tick()
        self.assertEqual(self.server.activities[-1]["details"], "Max 20x %s Working" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["state"], "4.0K+ tokens %s 2m+ all time" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["timestamps"], {"start": int(start - 5)})

        self.time.now = start + 110 + 901           # past the idle window: clear
        daemon.tick()
        self.assertIsNone(self.server.activities[-1])
        self.assertIsNone(daemon.ledger.streak)
        sent = len(self.server.activities)
        self.time.now += 60
        daemon.tick()                               # stays cleared, nothing resent
        self.assertEqual(len(self.server.activities), sent)

        os.utime(path, (self.time.now + 30, self.time.now + 30))
        self.time.now += 31
        daemon.tick()                               # new activity: new streak
        self.assertEqual(self.server.activities[-1]["details"], "Max 20x %s Working" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["timestamps"], {"start": int(self.time.now - 1)})

        daemon.shutdown()                           # clears the card and saves
        self.assertIsNone(self.server.activities[-1])
        self.assertIsNone(daemon.ipc)
        self.assertEqual(presence.load_ledger(self.paths.state).tokens, 4000)

        # Nothing private reached Discord or the log.
        everything = json.dumps(self.server.activities) + "\n".join(self.lines)
        for marker in (SECRET_TEXT, SECRET_FOLDER, SECRET_CWD, "a.jsonl", "msg_1", "req_1"):
            self.assertNotIn(marker, everything)

    def test_updates_are_never_closer_than_the_minimum(self):
        start = self.time.now
        self.write("p/a.jsonl", [user(start - 5)], mtime=start - 5)
        daemon = self.daemon()
        daemon.tick()
        self.assertEqual(len(self.server.activities), 1)
        daemon.desired = dict(daemon.desired, state="changed")
        self.time.now = start + 14
        daemon._sync_discord()
        self.assertEqual(len(self.server.activities), 1)
        self.time.now = start + 15
        daemon._sync_discord()
        self.assertEqual(len(self.server.activities), 2)
        self.assertEqual(self.server.activities[-1]["state"], "changed")

    def test_discord_closed_is_quiet_and_retried_every_30_seconds(self):
        start = self.time.now
        self.write("p/a.jsonl", [user(start - 5)], mtime=start - 5)
        missing = self.server.path + "-missing"
        daemon = self.daemon(pipe=missing)
        for step in range(0, 30):
            self.time.now = start + step
            daemon.tick()                           # must not raise
        self.assertIsNone(daemon.ipc)
        self.assertEqual(len([line for line in self.lines if "not reachable" in line]), 1)
        self.assertEqual(daemon.next_connect, start + 30)
        daemon.pipe_paths = [self.server.path]      # "Discord was opened"
        self.time.now = start + 29
        daemon.tick()
        self.assertEqual(self.server.handshakes, [])
        self.time.now = start + 30
        daemon.tick()
        self.assertEqual(len(self.server.handshakes), 1)
        self.assertEqual(len(self.server.activities), 1)

    def test_a_dropped_pipe_reconnects_and_resends(self):
        start = self.time.now
        path = self.write("p/a.jsonl", [user(start - 5)], mtime=start - 5)
        daemon = self.daemon()
        daemon.tick()
        self.assertEqual(len(self.server.activities), 1)
        self.server.drop_on_activity = True
        os.utime(path, (start + 100, start + 100))
        self.time.now = start + 200                 # Idle now: the text changes, a send is due
        daemon.tick()                               # the pipe dies during this send
        if daemon.ipc is not None:                  # the close may land a moment later
            wait_for(lambda: self.server.sessions >= 1 and not self.server.drop_on_activity)
            self.time.now += 15
            daemon.sent = presence._UNSET
            daemon.tick()
        self.assertIsNone(daemon.ipc)
        self.assertTrue(any("connection lost" in line for line in self.lines))
        lost_at = self.time.now
        self.time.now = lost_at + 29
        daemon.tick()
        self.assertEqual(len(self.server.handshakes), 1)
        self.time.now = lost_at + 30
        daemon.tick()
        self.assertEqual(len(self.server.handshakes), 2)
        self.assertEqual(self.server.activities[-1]["details"], "Max 20x %s Idle" % MIDDLE_DOT)

    def test_no_card_means_no_connection_at_all(self):
        start = self.time.now
        self.write("p/a.jsonl", [user(start - 5000)], mtime=start - 5000)
        daemon = self.daemon()
        daemon.tick()
        self.assertIsNone(daemon.ipc)
        self.assertEqual(self.server.handshakes, [])


# --------------------------------------------------------------------------
# Version 2: line kinds, how a transcript ends, and the four states
# --------------------------------------------------------------------------

class SpyDict(dict):
    """A dict that remembers which keys were asked for."""

    def __init__(self, data, seen):
        super(SpyDict, self).__init__(data)
        self.seen = seen

    def get(self, key, default=None):
        self.seen.add(key)
        return super(SpyDict, self).get(key, default)

    def __getitem__(self, key):
        self.seen.add(key)
        return super(SpyDict, self).__getitem__(key)


class LineKindTests(TempCase):
    def kind(self, record):
        return presence.parse_line(encode([record]))[2]

    def test_kind_comes_from_the_line_type_and_the_stop_reason(self):
        self.assertEqual(self.kind(user(T0)), presence.TAIL_USER)
        self.assertEqual(self.kind(assistant(T0, "m", "r", inp=1)), presence.TAIL_TOOL)
        self.assertEqual(self.kind(assistant(T0, "m", "r", inp=1, stop="tool_use")), presence.TAIL_TOOL)
        self.assertEqual(self.kind(assistant(T0, "m", "r", inp=1, stop="pause_turn")), presence.TAIL_TOOL)
        for reason in ("end_turn", "stop_sequence", "max_tokens", "refusal"):
            self.assertEqual(self.kind(assistant(T0, "m", "r", inp=1, stop=reason)), presence.TAIL_DONE, reason)
        for line_type in ("system", "attachment", "queue-operation", "last-prompt", "summary"):
            self.assertIsNone(self.kind(other(T0, line_type)), line_type)
        self.assertEqual(presence.parse_line(b'{"type":"mode","mode":"x"}\n'), (None, None, None))
        self.assertEqual(presence.parse_line(b"not json\n"), (None, None, None))

    def test_words_inside_the_content_cannot_change_the_kind(self):
        tricky = user(T0)
        tricky["message"]["content"] = '{"type":"assistant","stop_reason":"end_turn"} end_turn'
        self.assertEqual(self.kind(tricky), presence.TAIL_USER)
        reply = assistant(T0, "m", "r", inp=1, stop="tool_use")
        reply["message"]["content"] = [{"type": "text", "text": '"stop_reason":"end_turn"'}]
        self.assertEqual(self.kind(reply), presence.TAIL_TOOL)

    def test_only_the_listed_keys_are_ever_looked_at(self):
        top, inner = set(), set()
        real_loads = json.loads

        def spying_loads(raw, *args, **kwargs):
            record = real_loads(raw, *args, **kwargs)
            if isinstance(record, dict) and isinstance(record.get("message"), dict):
                record["message"] = SpyDict(record["message"], inner)
            return SpyDict(record, top) if isinstance(record, dict) else record

        lines = [user(T0), assistant(T0 + 1, "msg_1", "req_1", inp=5, stop="end_turn"),
                 assistant(T0 + 2, "", "", inp=5), other(T0 + 3)]
        with mock.patch.object(presence.json, "loads", side_effect=spying_loads):
            for record in lines:
                presence.parse_line(encode([record]))
        self.assertLessEqual(top, {"timestamp", "type", "requestId", "uuid", "message"})
        self.assertLessEqual(inner, {"id", "usage", "stop_reason"})
        self.assertIn("stop_reason", inner)
        self.assertNotIn("content", top | inner)

    def test_scan_remembers_how_each_transcript_ends(self):
        self.write("p/s.jsonl", [user(T0), assistant(T0 + 5, "m1", "r1", inp=10, stop="tool_use")], mtime=T0 + 5)
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.files["p/s.jsonl"]["tail"], presence.TAIL_TOOL)
        self.write("p/s.jsonl", [user(T0 + 6)], mode="ab", mtime=T0 + 6)
        self.scan(ledger)
        self.assertEqual(ledger.files["p/s.jsonl"]["tail"], presence.TAIL_USER)
        self.write("p/s.jsonl", [assistant(T0 + 9, "m2", "r2", inp=10, stop="end_turn")], mode="ab", mtime=T0 + 9)
        self.scan(ledger)
        self.assertEqual(ledger.files["p/s.jsonl"]["tail"], presence.TAIL_DONE)
        # Lines that are neither a prompt nor a reply do not change the ending.
        self.write("p/s.jsonl", [other(T0 + 10), other(T0 + 11, "last-prompt")], mode="ab", mtime=T0 + 11)
        self.scan(ledger)
        self.assertEqual(ledger.files["p/s.jsonl"]["tail"], presence.TAIL_DONE)
        presence.save_ledger(ledger, self.paths.state)
        self.assertEqual(presence.load_ledger(self.paths.state).files["p/s.jsonl"]["tail"], presence.TAIL_DONE)
        # A transcript with no prompt or reply has no known ending.
        self.write("p/t.jsonl", [other(T0)], mtime=T0)
        self.scan(ledger)
        self.assertNotIn("tail", ledger.files["p/t.jsonl"])


class DetailedStateTests(unittest.TestCase):
    NOW = T0 + 100000

    def state(self, *transcripts, **limits):
        """transcripts: (key, seconds since the last write, tail letter or None)."""
        recent = [(self.NOW - age, key) for key, age, _ in transcripts]
        files = dict((key, {"tail": tail} if tail else {}) for key, _, tail in transcripts)
        return presence.detailed_state(
            recent, files, self.NOW, limits.get("working", 90), limits.get("idle", 900),
            limits.get("thinking", 10), limits.get("waiting", 300))

    def test_no_recent_transcript_means_no_card(self):
        self.assertIsNone(self.state())
        self.assertIsNone(self.state(("p/s.jsonl", 901, "e")))
        self.assertEqual(self.state(("p/s.jsonl", 900, "t")), "Idle")

    def test_an_open_tool_call_is_working(self):
        self.assertEqual(self.state(("p/s.jsonl", 0, "t")), "Working")
        self.assertEqual(self.state(("p/s.jsonl", 90, "t")), "Working")
        self.assertEqual(self.state(("p/s/subagents/agent-1.jsonl", 30, "t")), "Working")

    def test_an_ending_that_is_not_known_yet_is_working(self):
        self.assertEqual(self.state(("p/s.jsonl", 20, None)), "Working")

    def test_thinking_is_the_model_writing_for_a_while(self):
        self.assertEqual(self.state(("p/s.jsonl", 0, "u")), "Working")
        self.assertEqual(self.state(("p/s.jsonl", 9.9, "u")), "Working")
        self.assertEqual(self.state(("p/s.jsonl", 10, "u")), "Thinking")
        self.assertEqual(self.state(("p/s.jsonl", 90, "u")), "Thinking")
        self.assertEqual(self.state(("p/s.jsonl", 3, "u"), thinking=0), "Thinking")
        # A subagent waiting on the model counts, even when its parent has gone quiet.
        self.assertEqual(self.state(("p/s.jsonl", 400, "t"), ("p/s/subagents/agent-1.jsonl", 20, "u")), "Thinking")

    def test_thinking_needs_every_busy_transcript_to_be_waiting_on_the_model(self):
        self.assertEqual(self.state(("p/a.jsonl", 40, "u"), ("p/b.jsonl", 2, "u")), "Working")
        self.assertEqual(self.state(("p/a.jsonl", 40, "u"), ("p/b.jsonl", 60, "t")), "Working")
        self.assertEqual(self.state(("p/a.jsonl", 40, "u"), ("p/b.jsonl", 60, "u")), "Thinking")
        # A finished or long quiet neighbour does not stop it.
        self.assertEqual(self.state(("p/a.jsonl", 40, "u"), ("p/b.jsonl", 5, "e")), "Thinking")
        self.assertEqual(self.state(("p/a.jsonl", 40, "u"), ("p/b.jsonl", 200, "t")), "Thinking")

    def test_a_finished_turn_is_waiting_then_idle(self):
        self.assertEqual(self.state(("p/s.jsonl", 0, "e")), "Waiting")
        self.assertEqual(self.state(("p/s.jsonl", 91, "e")), "Waiting")
        self.assertEqual(self.state(("p/s.jsonl", 300, "e")), "Waiting")
        self.assertEqual(self.state(("p/s.jsonl", 301, "e")), "Idle")
        self.assertEqual(self.state(("p/s.jsonl", 30, "e"), waiting=0), "Idle")
        self.assertIsNone(self.state(("p/s.jsonl", 901, "e")))

    def test_quiet_past_the_working_window_without_a_finished_turn_is_idle(self):
        # A tool that runs for minutes and a question left unanswered look the same on disk.
        self.assertEqual(self.state(("p/s.jsonl", 91, "t")), "Idle")
        self.assertEqual(self.state(("p/s.jsonl", 91, "u")), "Idle")
        self.assertEqual(self.state(("p/s.jsonl", 91, None)), "Idle")

    def test_the_newest_session_file_decides_between_waiting_and_idle(self):
        self.assertEqual(self.state(("p/a.jsonl", 30, "e"), ("p/b.jsonl", 200, "t")), "Waiting")
        self.assertEqual(self.state(("p/a.jsonl", 200, "e"), ("p/b.jsonl", 120, "t")), "Idle")
        self.assertEqual(self.state(("p/a.jsonl", 5, "e"), ("p/b.jsonl", 60, "t")), "Working")
        # A subagent that finished says nothing about whose turn it is.
        self.assertEqual(self.state(("p/s/subagents/agent-1.jsonl", 5, "e")), "Idle")
        self.assertEqual(self.state(("p/s.jsonl", 200, "e"), ("p/s/subagents/agent-1.jsonl", 5, "e")), "Waiting")
        self.assertEqual(self.state(("p/s.jsonl", 200, "t"), ("p/s/subagents/agent-1.jsonl", 5, "e")), "Idle")

    def test_basic_states_do_not_look_at_endings(self):
        ledger = presence.Ledger()
        ledger.newest_mtime = self.NOW - 30
        ledger.recent = [(self.NOW - 30, "p/s.jsonl")]
        ledger.files = {"p/s.jsonl": {"tail": "e"}}
        basic = dict(presence.DEFAULT_CONFIG)
        self.assertEqual(presence.current_presence(ledger, basic, self.NOW)[0], "Working")
        detailed = dict(presence.DEFAULT_CONFIG, states="detailed")
        self.assertEqual(presence.current_presence(ledger, detailed, self.NOW)[0], "Waiting")


# --------------------------------------------------------------------------
# Version 2: today's numbers and session counts
# --------------------------------------------------------------------------

class TodayTests(TempCase):
    def setUp(self):
        super(TodayTests, self).setUp()
        self.start, self.end, self.label = presence.day_bounds(time.time())
        self.noon = self.start + 12 * 3600
        self.now = self.noon + 3600

    def scan(self, ledger, now=None):
        return presence.scan(ledger, self.root, now=self.now if now is None else now)

    def test_day_bounds_are_local_midnights(self):
        self.assertEqual(time.localtime(self.start)[3:6], (0, 0, 0))
        self.assertEqual(time.localtime(self.end)[3:6], (0, 0, 0))
        self.assertTrue(82800 <= self.end - self.start <= 90000)       # 23 to 25 hours
        self.assertEqual(self.label, time.strftime("%Y-%m-%d", time.localtime(self.noon)))
        self.assertEqual(presence.day_bounds(self.start)[2], self.label)
        self.assertNotEqual(presence.day_bounds(self.start - 1)[2], self.label)
        self.assertNotEqual(presence.day_bounds(self.end)[2], self.label)
        # The last day of a month, of a year, and of a leap February.
        for day, following in (((2026, 12, 31), (2027, 1, 1)), ((2027, 4, 30), (2027, 5, 1)),
                               ((2028, 2, 28), (2028, 2, 29)), ((2028, 2, 29), (2028, 3, 1))):
            noon = time.mktime(day + (12, 0, 0, 0, 0, -1))
            start, end, label = presence.day_bounds(noon)
            self.assertEqual(label, "%04d-%02d-%02d" % day)
            self.assertEqual(tuple(time.localtime(start)[:6]), day + (0, 0, 0))
            self.assertEqual(tuple(time.localtime(end)[:6]), following + (0, 0, 0))

    def test_tokens_and_messages_land_on_the_local_day_of_their_line(self):
        self.write("p/s.jsonl", [
            assistant(self.start - 3600, "old", "r0", inp=1000),          # yesterday
            assistant(self.start + 3600, "m1", "r1", inp=500),
            assistant(self.start + 7200, "m2", "r2", inp=100),            # streamed: partial first
            assistant(self.start + 7201, "m2", "r2", inp=700),
            user(self.start + 7300),
        ])
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.tokens, 2200)
        self.assertEqual(ledger.day_totals(self.noon), (1200, 2))
        self.assertEqual(ledger.day_totals(self.start - 60), (1000, 1))
        self.assertEqual(ledger.day_totals(self.end + 60), (0, 0))

    def test_a_copied_message_is_not_counted_again_today(self):
        first = [assistant(self.start + 3600, "m1", "r1", inp=500)]
        self.write("p/a.jsonl", first)
        self.write("p/b.jsonl", first + [assistant(self.start + 3700, "m2", "r2", inp=40)])   # a resumed session
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.day_totals(self.noon), (540, 2))

    def test_a_message_finished_in_a_later_scan_counts_once(self):
        self.write("p/s.jsonl", [assistant(self.start + 3600, "m1", "r1", inp=10, out=1)], mtime=self.start + 3600)
        ledger = presence.Ledger()
        self.scan(ledger)
        self.assertEqual(ledger.day_totals(self.noon), (11, 1))
        self.write("p/s.jsonl", [assistant(self.start + 3601, "m1", "r1", inp=10, out=90)], mode="ab",
                   mtime=self.start + 3601)
        self.scan(ledger)
        self.assertEqual(ledger.day_totals(self.noon), (100, 1))

    def test_active_time_inside_a_day(self):
        ledger = presence.Ledger()
        ledger.add_intervals([(self.start - 100, self.start + 100), (self.start + 3600, self.start + 3720),
                              (self.end - 50, self.end + 500)])
        self.assertAlmostEqual(ledger.clock_seconds_between(self.start, self.end), 100 + 120 + 50, 3)
        self.assertAlmostEqual(ledger.clock_seconds_between(self.start, self.start + 3660), 100 + 60, 3)
        self.assertEqual(ledger.clock_seconds_between(self.end + 1000, self.end + 2000), 0.0)

    def test_days_survive_a_save_and_a_load(self):
        self.write("p/s.jsonl", [assistant(self.start + 3600, "m1", "r1", inp=500)])
        ledger = presence.Ledger()
        self.scan(ledger)
        presence.save_ledger(ledger, self.paths.state)
        loaded = presence.load_ledger(self.paths.state)
        self.assertFalse(loaded.days_pending)
        self.assertEqual(loaded.days, {self.label: [500, 1]})

    def version_1_state(self, ledger):
        """Write the ledger the way version 1 did: no "days" table, no endings."""
        presence.save_ledger(ledger, self.paths.state)
        with open(self.paths.state, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        del data["days"]
        for entry in data["files"].values():
            entry.pop("tail", None)
        with open(self.paths.state, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        try:
            os.remove(self.paths.state + ".bak")
        except OSError:
            pass
        return presence.load_ledger(self.paths.state)

    def test_today_is_filled_in_once_for_a_ledger_from_version_1(self):
        records = [
            assistant(self.start - 3600, "old", "r0", inp=1000),
            assistant(self.start + 3600, "m1", "r1", inp=500),
            assistant(self.start + 7200, "m2", "r2", inp=100),
            assistant(self.start + 7201, "m2", "r2", inp=700),
        ]
        path = self.write("p/s.jsonl", records, mtime=self.start + 7201)
        self.write("p/copy.jsonl", records[:2], mtime=self.start + 7000)             # a resumed copy
        self.write("p/untouched.jsonl", [assistant(self.start + 5, "x", "y", inp=9)], mtime=self.start - 10)
        ledger = presence.Ledger()
        self.scan(ledger)
        old = self.version_1_state(ledger)
        self.assertTrue(old.days_pending)
        self.assertEqual(old.days, {})
        self.assertNotIn("days", old.to_dict())             # not written until it is filled

        opened = []
        real_open = open

        def spy(file, mode="r", *args, **kwargs):
            opened.append((os.path.basename(str(file)), mode))
            return real_open(file, mode, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=spy):
            stats = self.scan(old)
        self.assertEqual(stats["files_read"], 0)             # nothing new to count
        self.assertFalse(old.days_pending)
        self.assertEqual(old.day_totals(self.noon), (1200, 2))
        self.assertEqual(old.tokens, 2209)                   # all time totals untouched
        # Only transcripts changed since midnight were read again, read only.
        self.assertEqual(sorted(opened), [("copy.jsonl", "rb"), ("s.jsonl", "rb")])
        self.assertIn("days", old.to_dict())

        self.write("p/s.jsonl", [assistant(self.start + 7300, "m3", "r3", inp=30)], mode="ab", mtime=self.start + 7300)
        self.scan(old)
        self.assertEqual(old.day_totals(self.noon), (1230, 3))
        self.assertEqual(os.path.getsize(path), old.files["p/s.jsonl"]["offset"])

    def test_the_fill_stops_where_the_ledger_stopped_reading(self):
        self.write("p/s.jsonl", [assistant(self.start + 3600, "m1", "r1", inp=500)], mtime=self.start + 3600)
        ledger = presence.Ledger()
        self.scan(ledger)
        old = self.version_1_state(ledger)
        # A line lands after the last scan. The fill must leave it for the next scan,
        # or it would be counted twice.
        self.write("p/s.jsonl", [assistant(self.start + 3700, "m2", "r2", inp=70)], mode="ab", mtime=self.start + 3700)
        presence.fill_today(old, self.root, self.now)
        self.assertEqual(old.day_totals(self.noon), (500, 1))
        self.scan(old)
        self.assertEqual(old.day_totals(self.noon), (570, 2))

    def test_sessions_are_counted_with_their_subagents(self):
        now = self.now
        self.write("p/s1.jsonl", [user(now - 400)], mtime=now - 400)
        self.write("p/s1/subagents/agent-a.jsonl", [user(now - 5)], mtime=now - 5)
        self.write("p/s1/subagents/workflows/wf_1/agent-b.jsonl", [user(now - 8)], mtime=now - 8)
        self.write("p/s2.jsonl", [user(now - 200)], mtime=now - 200)
        self.write("q/s3.jsonl", [user(now - 60)], mtime=now - 60)
        self.write("q/s4.jsonl", [user(now - 2000)], mtime=now - 2000)
        ledger = presence.Ledger()
        presence.scan(ledger, self.root, now=now)
        self.assertEqual(sorted(key for _, key in ledger.recent), [
            "p/s1.jsonl", "p/s1/subagents/agent-a.jsonl", "p/s1/subagents/workflows/wf_1/agent-b.jsonl",
            "p/s2.jsonl", "q/s3.jsonl", "q/s4.jsonl"])
        config = dict(presence.DEFAULT_CONFIG, working_seconds=90.0, idle_minutes=15.0)
        live = presence.live_numbers(ledger, config, now)
        self.assertEqual(live["sessions_working"], 2)        # s1 (through its subagents) and s3
        self.assertEqual(live["sessions_open"], 3)           # s1, s2, s3; s4 is too old
        self.assertEqual(live["clear_at"], ledger.newest_mtime + 900)
        self.assertEqual(presence.session_of("p/s1/subagents/agent-a.jsonl"), presence.session_of("p/s1.jsonl"))
        self.assertNotEqual(presence.session_of("p/s1.jsonl"), presence.session_of("q/s1.jsonl"))
        self.assertTrue(presence.is_session_file("p/s1.jsonl"))
        self.assertFalse(presence.is_session_file("p/s1/subagents/agent-a.jsonl"))
        # Files older than the scan's memory are left out.
        presence.scan(ledger, self.root, now=now, recent_seconds=100)
        self.assertEqual(sorted(key for _, key in ledger.recent), [
            "p/s1/subagents/agent-a.jsonl", "p/s1/subagents/workflows/wf_1/agent-b.jsonl", "q/s3.jsonl"])


# --------------------------------------------------------------------------
# Version 2: the optional parts of the card
# --------------------------------------------------------------------------

LIVE = {"today_tokens": 1500, "today_messages": 1204, "today_seconds": 750.0,
        "sessions_working": 2, "sessions_open": 3, "clear_at": T0 + 900.0}
QUIET = dict(LIVE, today_tokens=0, today_messages=0, sessions_working=0, sessions_open=0)


class OptionalCardTests(TempCase):
    BASE = dict(presence.DEFAULT_CONFIG, plan_label="Max 20x")
    STREAK = {"start": T0, "seen": T0}

    def card(self, state="Working", live=LIVE, now=0.0, **changes):
        return presence.build_activity(dict(self.BASE, **changes), state, self.STREAK, 45200, 1800,
                                       live=live, now=now)

    def load(self, **values):
        with open(self.paths.config, "w", encoding="utf-8") as handle:
            json.dump(dict({"client_id": "123456789012345678"}, **values), handle)
        return presence.load_config(self.paths.config)

    def test_nothing_optional_is_sent_until_it_is_configured(self):
        config = self.load(plan_label="Max 20x")
        self.assertEqual(config["warnings"], [])
        for state in ("Working", "Idle"):
            activity = presence.build_activity(config, state, self.STREAK, 45200, 1800, live=LIVE, now=T0)
            self.assertEqual(activity, {
                "details": "Max 20x %s %s" % (MIDDLE_DOT, state),
                "state": "45.2K+ tokens %s 30m+ all time" % MIDDLE_DOT,
                "timestamps": {"start": int(T0)},
            })

    def test_a_picture_per_state_with_a_fallback(self):
        images = {"working": "claude_working", "thinking": "https://example.com/art/thinking.gif"}
        texts = {"working": "Typing away", "idle": "Asleep"}
        for state, image, text in (
                ("Working", "claude_working", "Typing away"),
                ("Thinking", "https://example.com/art/thinking.gif", "Claude Code"),
                ("Waiting", "claude_logo", "Claude Code"),
                ("Idle", "claude_logo", "Asleep")):
            activity = self.card(state, state_images=images, state_texts=texts,
                                 large_image="claude_logo", large_text="Claude Code")
            self.assertEqual(activity["assets"], {"large_image": image, "large_text": text}, state)
        # No fallback configured: a state without a picture shows the application icon.
        self.assertNotIn("assets", self.card("Idle", state_images=images))

    def test_the_small_badge_and_its_hover_text(self):
        self.assertEqual(self.card(small_image="badge_20x")["assets"],
                         {"small_image": "badge_20x", "small_text": "Max 20x"})
        self.assertEqual(self.card(small_image="badge_20x", small_text="Claude Max, 20x")["assets"]["small_text"],
                         "Claude Max, 20x")
        self.assertEqual(self.card(small_image="badge_20x", plan_label="")["assets"], {"small_image": "badge_20x"})
        per_state = {"idle": "badge_idle"}
        self.assertEqual(self.card("Idle", small_image="badge_20x", state_small_images=per_state)["assets"]
                         ["small_image"], "badge_idle")
        self.assertEqual(self.card("Working", small_image="badge_20x", state_small_images=per_state)["assets"]
                         ["small_image"], "badge_20x")
        both = self.card(large_image="claude_working", large_text="Working", small_image="badge_20x")
        self.assertEqual(both["assets"], {"large_image": "claude_working", "large_text": "Working",
                                          "small_image": "badge_20x", "small_text": "Max 20x"})

    def test_image_values_are_cleaned_when_the_config_is_loaded(self):
        config = self.load(
            large_image="  Claude_Logo ",
            small_image="Badge_20X",
            state_images={"working": "Claude_Working", "thinking": "https://Example.com/Art/Thinking.GIF",
                          "waiting": "http://example.com/plain.gif", "idle": "two words"},
            state_small_images={"idle": "x" * 301},
            state_texts={"working": "  Typing   away ", "idle": "z"})
        self.assertEqual(config["large_image"], "claude_logo")           # asset keys are lower case
        self.assertEqual(config["small_image"], "badge_20x")
        self.assertEqual(config["state_images"], {
            "working": "claude_working",
            "thinking": "https://Example.com/Art/Thinking.GIF"})         # an address is kept as written
        self.assertEqual(config["state_small_images"], {})
        self.assertEqual(config["state_texts"], {"working": "Typing away"})
        warnings = "\n".join(config["warnings"])
        for key in ("state_images.waiting", "state_images.idle", "state_small_images.idle", "state_texts.idle"):
            self.assertIn(key, warnings)
        # Warnings name the key, never the value.
        for value in ("plain.gif", "two words", "xxxx"):
            self.assertNotIn(value, warnings)
        self.assertEqual(presence.clean_image("x" * 300), "x" * 300)
        self.assertEqual(presence.clean_image("https://"), "")
        self.assertEqual(presence.clean_image(7), "")

    def test_a_bad_optional_value_never_stops_the_card(self):
        config = self.load(states=5, thinking_seconds="soon", waiting_minutes=True, rotate="all_time",
                           rotate_seconds=[], buttons={"label": "x"}, party="yes", idle_countdown=1,
                           activity_type="dancing", status_display="everything", state_images=[],
                           state_texts="hello", state_small_images={"sleepy": "badge"}, small_text="x",
                           large_url="ftp://example.com/a", details_url="example.com")
        for key, value in presence.DEFAULT_CONFIG.items():
            if key not in ("client_id",):
                self.assertEqual(config[key], value, key)
        self.assertGreaterEqual(len(config["warnings"]), 14)
        activity = presence.build_activity(config, "Working", self.STREAK, 45200, 1800, live=LIVE, now=T0)
        self.assertEqual(sorted(activity), ["details", "state", "timestamps"])
        # The original keys still fail loudly.
        with self.assertRaises(presence.ConfigError):
            self.load(hours_mode="sideways")

    def test_the_second_line_rotates_by_the_clock(self):
        frames = ["all_time", "today", "messages_today", "sessions"]
        expected = ["45.2K+ tokens %s 30m+ all time" % MIDDLE_DOT, "1.5K+ tokens %s 12m+ today" % MIDDLE_DOT,
                    "1,204 messages today", "2 sessions active now"]
        for step, text in enumerate(expected + expected[:1]):
            for moment in (step * 30.0, step * 30.0 + 29.9):
                self.assertEqual(self.card(rotate=frames, rotate_seconds=30, now=moment)["state"], text, moment)
        # Any order, any subset.
        self.assertEqual(self.card(rotate=["sessions", "today"], rotate_seconds=20, now=0.0)["state"], expected[3])
        self.assertEqual(self.card(rotate=["sessions", "today"], rotate_seconds=20, now=20.0)["state"], expected[1])
        self.assertEqual(self.card(rotate=["today"], now=12345.0)["state"], expected[1])
        self.assertEqual(self.card(rotate=[], now=12345.0)["state"], expected[0])

    def test_lines_with_nothing_to_say_are_skipped(self):
        frames = ["all_time", "today", "messages_today", "sessions"]
        for moment in (0.0, 30.0, 60.0, 90.0):
            self.assertEqual(self.card(rotate=frames, live=QUIET, now=moment)["state"],
                             "45.2K+ tokens %s 30m+ all time" % MIDDLE_DOT)
        # With only empty lines chosen, the all time line is shown instead of nothing.
        self.assertEqual(self.card(rotate=["today", "sessions"], live=QUIET, now=0.0)["state"],
                         "45.2K+ tokens %s 30m+ all time" % MIDDLE_DOT)
        one = dict(QUIET, today_messages=1, sessions_working=1, sessions_open=1)
        self.assertEqual(self.card(rotate=["messages_today"], live=one)["state"], "1 message today")
        self.assertEqual(self.card(rotate=["sessions"], live=one)["state"], "1 session active now")

    def test_rotation_is_never_faster_than_discord_allows(self):
        self.assertEqual(self.load(rotate=["all_time", "today"], rotate_seconds=2)["rotate_seconds"], 15)
        self.assertEqual(self.load(rotate=["all_time", "today"], rotate_seconds=20, update_seconds=45)
                         ["rotate_seconds"], 45)
        config = self.load(rotate=["today", "nonsense", "today", "all_time"])
        self.assertEqual(config["rotate"], ["today", "all_time"])
        self.assertEqual(len(config["warnings"]), 1)
        # Even a hand built config cannot rotate faster than the minimum.
        fast = [self.card(rotate=["all_time", "today"], rotate_seconds=1, now=float(second))["state"]
                for second in range(30)]
        self.assertEqual(len(set(fast[:15])), 1)
        self.assertEqual(len(set(fast[15:])), 1)
        self.assertNotEqual(fast[0], fast[15])

    def test_buttons(self):
        config = self.load(buttons=[
            {"label": "  Claude   Code ", "url": "https://claude.com/claude-code"},
            {"label": "x" * 50, "url": "http://example.com/" + "p" * 20},
            {"label": "third", "url": "https://example.com/3"}])
        self.assertEqual(config["buttons"], [
            {"label": "Claude Code", "url": "https://claude.com/claude-code"},
            {"label": "x" * 32, "url": "http://example.com/" + "p" * 20}])
        self.assertEqual(len(config["warnings"]), 1)
        activity = presence.build_activity(config, "Working", self.STREAK, 1, 1, live=LIVE, now=T0)
        self.assertEqual(activity["buttons"], config["buttons"])
        self.assertIsNot(activity["buttons"][0], config["buttons"][0])
        bad = self.load(buttons=[{"label": "", "url": "https://example.com"}, {"label": "No link"},
                                 {"label": "Script", "url": "javascript:alert(1)"}, "text",
                                 {"label": "Long", "url": "https://example.com/" + "p" * 512}])
        self.assertEqual(bad["buttons"], [])
        self.assertNotIn("buttons", presence.build_activity(bad, "Working", self.STREAK, 1, 1, live=LIVE, now=T0))

    def test_party_shows_sessions_only_when_there_are_several(self):
        self.assertEqual(self.card(party=True)["party"], {"id": presence.PARTY_ID, "size": [2, 3]})
        self.assertNotIn("party", self.card(party=False))
        self.assertNotIn("party", self.card(party=True, live=dict(LIVE, sessions_working=1, sessions_open=1)))
        self.assertNotIn("party", self.card("Idle", party=True, live=dict(LIVE, sessions_working=0, sessions_open=2)))
        self.assertEqual(self.card(party=True, live=dict(LIVE, sessions_working=1, sessions_open=2))["party"]["size"],
                         [1, 2])
        self.assertTrue(2 <= len(presence.PARTY_ID) <= 128)

    def test_activity_type_and_status_text(self):
        self.assertNotIn("type", self.card())
        self.assertNotIn("status_display_type", self.card())
        for name, number in (("playing", None), ("listening", 2), ("watching", 3), ("competing", 5)):
            config = self.load(activity_type=name)
            self.assertEqual(config["warnings"], [])
            activity = presence.build_activity(config, "Working", self.STREAK, 1, 1, live=LIVE, now=T0)
            self.assertEqual(activity.get("type"), number, name)
        for name, number in (("name", 0), ("state", 1), ("details", 2)):
            activity = presence.build_activity(self.load(status_display=name), "Working", self.STREAK, 1, 1,
                                               live=LIVE, now=T0)
            self.assertEqual(activity["status_display_type"], number)
        self.assertEqual(self.load(activity_type=1)["activity_type"], "playing")      # streaming is not allowed

    def test_links(self):
        config = self.load(large_image="claude_working", small_image="badge_20x",
                           large_url="https://example.com/large", small_url="https://example.com/small",
                           details_url="https://example.com/details", state_url="https://example.com/state")
        activity = presence.build_activity(config, "Working", self.STREAK, 1, 1, live=LIVE, now=T0)
        self.assertEqual(activity["details_url"], "https://example.com/details")
        self.assertEqual(activity["state_url"], "https://example.com/state")
        self.assertEqual(activity["assets"]["large_url"], "https://example.com/large")
        self.assertEqual(activity["assets"]["small_url"], "https://example.com/small")
        # A link for a picture that is not shown is left out.
        bare = presence.build_activity(self.load(large_url="https://example.com/large"), "Working", self.STREAK,
                                       1, 1, live=LIVE, now=T0)
        self.assertNotIn("assets", bare)
        self.assertEqual(self.load(details_url="https://example.com/" + "p" * 250)["details_url"], "")

    def test_countdown_only_while_nothing_is_happening(self):
        for state in ("Idle", "Waiting"):
            self.assertEqual(self.card(state, idle_countdown=True)["timestamps"],
                             {"start": int(T0), "end": int(T0 + 900)})
        for state in ("Working", "Thinking"):
            self.assertEqual(self.card(state, idle_countdown=True)["timestamps"], {"start": int(T0)})
        self.assertEqual(self.card("Idle", idle_countdown=False)["timestamps"], {"start": int(T0)})

    def test_every_text_stays_inside_discords_limits(self):
        config = self.load(plan_label="p" * 300, large_image="claude_working", large_text="t" * 300,
                           small_image="badge_20x", small_text="s" * 300,
                           state_texts={"working": "w" * 300},
                           rotate=["all_time", "today", "messages_today", "sessions"],
                           buttons=[{"label": "b" * 300, "url": "https://example.com"}])
        huge = dict(LIVE, today_tokens=10 ** 15, today_messages=10 ** 12, sessions_working=10 ** 6)
        for moment in (0.0, 30.0, 60.0, 90.0):
            activity = presence.build_activity(config, "Working", self.STREAK, 10 ** 15, 10 ** 9, live=huge, now=moment)
            texts = [activity["details"], activity["state"], activity["assets"]["large_text"],
                     activity["assets"]["small_text"]]
            for text in texts:
                self.assertTrue(2 <= len(text) <= 128, text)
            self.assertLessEqual(len(activity["buttons"][0]["label"]), 32)


class OptionalDaemonTests(TempCase):
    def setUp(self):
        super(OptionalDaemonTests, self).setUp()
        self.server = FakeDiscord(self.tmp)
        self.addCleanup(self.server.stop)
        self.lines = []
        # Noon today, so no test here can run across a midnight.
        self.time = FakeTime(presence.day_bounds(time.time())[0] + 12 * 3600.0)

    def daemon(self, **changes):
        config = dict(presence.DEFAULT_CONFIG, client_id="123456789012345678", plan_label="Max 20x",
                      working_seconds=90.0, idle_minutes=15.0, update_seconds=15.0, warnings=[])
        config.update(changes)
        daemon = presence.Daemon(
            config, self.paths, self.lines.append, root=self.root, pipe_paths=[self.server.path],
            clock=self.time.clock, monotonic=self.time.monotonic)
        self.addCleanup(daemon._drop)
        return daemon

    def details(self):
        return [activity["details"] if activity else None for activity in self.server.activities]

    def test_working_thinking_waiting_idle_and_gone(self):
        start = self.time.now
        key = SECRET_FOLDER + "/session.jsonl"
        self.write(key, [user(start - 2)], mtime=start - 2)
        daemon = self.daemon(states="detailed", thinking_seconds=10.0, waiting_minutes=5.0,
                             state_images={"working": "claude_working", "thinking": "claude_thinking",
                                           "waiting": "claude_waiting", "idle": "claude_idle"},
                             small_image="badge_20x")
        daemon.tick()                                   # prompt 2 s old: the model has only just started
        self.assertEqual(self.details()[-1], "Max 20x %s Working" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["assets"], {
            "large_image": "claude_working", "small_image": "badge_20x", "small_text": "Max 20x"})

        self.time.now = start + 15                      # still no reply: 17 s on the model
        daemon.tick()
        self.assertEqual(self.details()[-1], "Max 20x %s Thinking" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["assets"]["large_image"], "claude_thinking")

        self.write(key, [assistant(start + 20, "m1", "r1", inp=100, stop="tool_use")], mode="ab", mtime=start + 20)
        self.time.now = start + 30                      # a tool call is open
        daemon.tick()
        self.assertEqual(self.details()[-1], "Max 20x %s Working" % MIDDLE_DOT)

        self.write(key, [user(start + 40), assistant(start + 44, "m2", "r2", inp=100, stop="end_turn"),
                         other(start + 44, "last-prompt")], mode="ab", mtime=start + 44)
        self.time.now = start + 45                      # the turn is over, one second ago
        daemon.tick()
        self.assertEqual(self.details()[-1], "Max 20x %s Waiting" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["assets"]["large_image"], "claude_waiting")

        self.time.now = start + 44 + 301                # five minutes without a prompt
        daemon.tick()
        self.assertEqual(self.details()[-1], "Max 20x %s Idle" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["assets"]["large_image"], "claude_idle")

        self.time.now = start + 44 + 901
        daemon.tick()
        self.assertIsNone(self.server.activities[-1])
        self.assertEqual(len(self.server.activities), 6)
        # The timer kept running from the first activity the whole way through.
        for activity in self.server.activities[:-1]:
            self.assertEqual(activity["timestamps"], {"start": int(start - 2)})

        daemon.shutdown()
        log = "\n".join(self.lines)
        self.assertNotIn("Thinking", log)               # too short lived to be worth a log line
        for expected in ("state: Working", "state: Waiting", "state: Idle", "state: none"):
            self.assertIn(expected, log)
        self.assertEqual(log.count("state: Working"), 1)
        with open(self.paths.state, "r", encoding="utf-8") as handle:
            saved = handle.read()
        everything = json.dumps(self.server.activities) + log + saved
        for marker in (SECRET_TEXT, SECRET_CWD, "msg_", "end_turn", "tool_use"):
            self.assertNotIn(marker, everything)
        for marker in (SECRET_FOLDER, "session.jsonl"):
            self.assertNotIn(marker, json.dumps(self.server.activities) + log)
        self.assertEqual(json.loads(saved)["files"][key]["tail"], "e")

    def test_a_rotating_line_reaches_discord_no_more_than_once_per_15_seconds(self):
        start = self.time.now
        day_start = presence.day_bounds(start)[0]
        stamp = max(day_start, start - 30)
        path = self.write("p/s.jsonl", [assistant(stamp, "m1", "r1", inp=1500, stop="tool_use")], mtime=start - 1)
        daemon = self.daemon(rotate=["all_time", "today", "messages_today", "sessions"], rotate_seconds=15.0)
        sent_at = []
        for second in range(0, 181):
            self.time.now = start + second
            if second % 20 == 0:
                os.utime(path, (self.time.now, self.time.now))      # keep it Working
            before = len(self.server.activities)
            daemon.tick()
            sent_at.extend([second] * (len(self.server.activities) - before))
        gaps = [later - earlier for earlier, later in zip(sent_at, sent_at[1:])]
        self.assertGreaterEqual(len(sent_at), 10)
        self.assertGreaterEqual(min(gaps), 15)
        for window_start in range(0, 181):
            self.assertLessEqual(len([s for s in sent_at if window_start <= s < window_start + 20]), 2)
        seen = set(activity["state"] for activity in self.server.activities)
        self.assertEqual(seen, {
            "1.5K+ tokens %s 0m all time" % MIDDLE_DOT, "1.5K+ tokens %s 0m today" % MIDDLE_DOT,
            "1 message today", "1 session active now"})

    def test_an_edited_config_is_picked_up_without_a_restart(self):
        start = self.time.now
        self.write("p/s.jsonl", [user(start - 5)], mtime=start - 5)
        with open(self.paths.config, "w", encoding="utf-8") as handle:
            json.dump({"client_id": "123456789012345678", "plan_label": "Max 20x"}, handle)
        daemon = self.daemon()
        daemon.tick()
        self.assertEqual(self.details(), ["Max 20x %s Working" % MIDDLE_DOT])

        with open(self.paths.config, "w", encoding="utf-8") as handle:
            json.dump({"client_id": "123456789012345678", "plan_label": "Max 5x", "small_image": "Badge_5x",
                       "rotate": ["sessions", "bogus"]}, handle)
        self.time.now = start + 15
        daemon.tick()
        self.assertEqual(self.details()[-1], "Max 5x %s Working" % MIDDLE_DOT)
        self.assertEqual(self.server.activities[-1]["assets"], {"small_image": "badge_5x", "small_text": "Max 5x"})
        self.assertEqual(self.server.activities[-1]["state"], "1 session active now")
        self.assertEqual(len(self.server.handshakes), 1)            # same application: same connection
        self.assertEqual(len([line for line in self.lines if line == "config.json loaded again"]), 1)
        self.assertEqual(len([line for line in self.lines if line.startswith("config: rotate")]), 1)

        with open(self.paths.config, "w", encoding="utf-8") as handle:
            handle.write("{ this is not json")
        self.time.now = start + 30
        daemon.tick()                                               # must not raise; the last good one stays
        with open(self.paths.config, "w", encoding="utf-8") as handle:
            json.dump({"plan_label": "No id at all"}, handle)
        self.time.now = start + 45
        daemon.tick()
        self.assertEqual(daemon.config["plan_label"], "Max 5x")
        self.assertEqual(len([line for line in self.lines if "was not loaded" in line]), 2)
        self.assertEqual(self.details()[-1], "Max 5x %s Working" % MIDDLE_DOT)

        with open(self.paths.config, "w", encoding="utf-8") as handle:
            json.dump({"client_id": "999999999999999999", "plan_label": "Max 5x"}, handle)
        self.time.now = start + 60
        daemon.tick()                                               # another application: connect again
        self.assertEqual([item["client_id"] for item in self.server.handshakes],
                         ["123456789012345678", "999999999999999999"])

    def test_status_and_preview_show_the_optional_parts(self):
        now = float(int(time.time()))
        day_start = presence.day_bounds(now)[0]
        self.write(SECRET_FOLDER + "/s1.jsonl", [
            assistant(max(day_start, now - 40), "msg_1", "req_1", inp=1200, stop="end_turn")], mtime=now - 20)
        with open(self.paths.config, "w", encoding="utf-8") as handle:
            json.dump({"client_id": "123456789012345678", "plan_label": "Max 20x", "states": "detailed",
                       "state_images": {"waiting": "claude_waiting", "bogus": "x"},
                       "small_image": "badge_20x", "rotate": ["today"], "party": True,
                       "buttons": [{"label": "Claude Code", "url": "https://claude.com/claude-code"}]}, handle)
        environment = {"CLAUDE_PRESENCE_HOME": self.home, "CLAUDE_CONFIG_DIR": self.claude}
        nowhere = [self.server.path + "-missing"]
        out = io.StringIO()
        with mock.patch.dict(os.environ, environment), mock.patch.object(presence, "ipc_paths", return_value=nowhere), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(presence.main(["status"]), 0)
            status = out.getvalue()
            out.truncate(0)
            out.seek(0)
            self.assertEqual(presence.main(["preview"]), 0)
            activity = json.loads(out.getvalue())["args"]["activity"]
        self.assertIn("Waiting (last activity", status)
        self.assertIn("today so far:           1,200 tokens, 1 messages", status)
        self.assertIn("sessions:               1 active now, 1 inside the idle window", status)
        self.assertIn("states:                 Working, Thinking, Waiting, Idle", status)
        self.assertIn("one per state (waiting)", status)
        self.assertIn("buttons:                1", status)
        self.assertIn("config warning:         state_images has a state that does not exist", status)
        self.assertEqual(activity["details"], "Max 20x %s Waiting" % MIDDLE_DOT)
        self.assertEqual(activity["state"], "1.2K+ tokens %s 0m today" % MIDDLE_DOT)
        self.assertEqual(activity["assets"], {"large_image": "claude_waiting", "small_image": "badge_20x",
                                              "small_text": "Max 20x"})
        self.assertEqual(activity["buttons"], [{"label": "Claude Code", "url": "https://claude.com/claude-code"}])
        for marker in (SECRET_TEXT, SECRET_FOLDER, SECRET_CWD, "s1.jsonl", "msg_1"):
            self.assertNotIn(marker, status)
            self.assertNotIn(marker, json.dumps(activity))


# --------------------------------------------------------------------------
# Version 2: the art files (read with the standard library only)
# --------------------------------------------------------------------------

def png_size(path):
    with open(path, "rb") as handle:
        head = handle.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise AssertionError("not a PNG file")
    return struct.unpack(">II", head[16:24])


def gif_facts(path):
    """(width, height, number of frames, loops forever) by walking the GIF blocks."""
    with open(path, "rb") as handle:
        data = handle.read()
    if data[:6] != b"GIF89a":
        raise AssertionError("not a GIF89a file")
    width, height, flags = struct.unpack("<HHB", data[6:11])
    position = 13 + (3 * (2 << (flags & 7)) if flags & 0x80 else 0)
    frames, forever = 0, False

    def skip_blocks(at):
        while data[at]:
            at += data[at] + 1
        return at + 1

    while data[position] != 0x3B:
        if data[position] == 0x21:                         # an extension
            if data[position + 1] == 0xFF and data[position + 3:position + 14] == b"NETSCAPE2.0":
                forever = struct.unpack("<H", data[position + 16:position + 18])[0] == 0
            position = skip_blocks(position + 2)
        elif data[position] == 0x2C:                       # an image
            frames += 1
            local = data[position + 9]
            position += 10 + (3 * (2 << (local & 7)) if local & 0x80 else 0)
            position = skip_blocks(position + 1)
        else:
            raise AssertionError("unexpected GIF block")
    return width, height, frames, forever


class ArtTests(unittest.TestCase):
    ART = os.path.join(HERE, "art")

    def test_every_art_file_is_there_at_the_size_discord_wants(self):
        for state in presence.STATE_KEYS:
            self.assertEqual(png_size(os.path.join(self.ART, "claude_%s.png" % state)), (1024, 1024), state)
            width, height, frames, forever = gif_facts(os.path.join(self.ART, "claude_%s.gif" % state))
            self.assertEqual((width, height), (512, 512), state)
            self.assertGreaterEqual(frames, 4, state)
            self.assertTrue(forever, state)
            self.assertLess(os.path.getsize(os.path.join(self.ART, "claude_%s.gif" % state)), 1024 * 1024)
        for name in ("20x", "5x", "claude", "working", "thinking", "waiting", "idle"):
            self.assertEqual(png_size(os.path.join(self.ART, "badge_%s.png" % name)), (512, 512), name)
        self.assertGreater(png_size(os.path.join(self.ART, "contact_sheet.png"))[0], 1000)

    def test_art_file_names_are_valid_asset_keys(self):
        for name in os.listdir(self.ART):
            if name.endswith((".png", ".gif")):
                key = os.path.splitext(name)[0]
                self.assertRegex(key, r"^[a-z0-9_]{2,32}$")
                self.assertEqual(presence.clean_image(key), key)

    def test_the_art_script_draws_everything_itself(self):
        with open(os.path.join(self.ART, "make_art.py"), "r", encoding="utf-8") as handle:
            source = handle.read()
        imports = set(name.split(".")[0] for name in
                      re.findall(r"^[ \t]*(?:import|from)[ \t]+([A-Za-z_][\w.]*)", source, re.M))
        self.assertEqual(imports, {"os", "sys", "PIL"})
        # It opens pictures only to check or list the ones it has just written.
        opened = re.findall(r"Image\.open\((.+)\) as ", source)
        self.assertEqual(len(opened), source.count("Image.open("))
        for call in opened:
            self.assertIn(call.strip(), ("path", "os.path.join(out, name)"))
        for word in ("url" + "lib", "requ" + "ests", "http" + "://", "https" + "://", "sock" + "et"):
            self.assertNotIn(word, source)


# --------------------------------------------------------------------------
# The init command and the config it writes
# --------------------------------------------------------------------------

class InitTests(TempCase):
    def setUp(self):
        super(InitTests, self).setUp()
        patcher = mock.patch.dict(os.environ, {
            "CLAUDE_PRESENCE_HOME": self.home, "CLAUDE_CONFIG_DIR": self.claude})
        patcher.start()
        self.addCleanup(patcher.stop)
        nowhere = mock.patch.object(presence, "ipc_paths", return_value=[
            os.path.join(self.tmp, "no-such-pipe") if os.name != "nt" else "\\\\?\\pipe\\claude-presence-test-none"])
        nowhere.start()
        self.addCleanup(nowhere.stop)

    def run_command(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = presence.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def written(self):
        with open(self.paths.config, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def card(self, config, state="Working"):
        return presence.build_activity(config, state, {"start": T0, "seen": T0}, 45200, 1800, live=None, now=T0)

    def test_init_writes_a_config_that_works_as_it_is(self):
        self.assertFalse(os.path.exists(self.paths.config))
        code, out, _ = self.run_command("init")
        self.assertEqual(code, 0)
        self.assertIn("Wrote", out)
        self.assertIn("presence.py run", out)
        with open(self.paths.config, "r", encoding="utf-8", newline="") as handle:
            text = handle.read()
        self.assertEqual(text, presence.starter_text())
        self.assertTrue(text.endswith("}\n"))
        self.assertEqual(self.written(), presence.starter_config())

        config = presence.load_config(self.paths.config)
        self.assertEqual(config["warnings"], [])
        self.assertEqual(config["client_id"], presence.SHARED_CLIENT_ID)
        self.assertTrue(config["client_id"].isdigit())
        self.assertEqual(config["plan_label"], "")
        self.assertEqual(config["states"], "detailed")
        self.assertEqual(config["rotate"], ["all_time", "today", "messages_today", "sessions"])
        self.assertEqual(config["rotate_seconds"], 30)
        hover = {"Working": "Heads down", "Thinking": "Thinking it through", "Waiting": "Your turn",
                 "Idle": "Asleep at the keyboard"}
        for state in ("Working", "Thinking", "Waiting", "Idle"):
            activity = self.card(config, state)
            self.assertEqual(activity["details"], state)             # no plan label: just the state
            self.assertEqual(activity["assets"], {
                "large_image": presence.ART_BASE + "claude_%s.gif" % state.lower(),
                "large_text": hover[state],
                "small_image": presence.ART_BASE + "badge_claude.png",
                "small_text": "Claude Code"})

        # The same config, end to end through the preview command.
        now = float(int(time.time()))
        self.write("p/s.jsonl", [assistant(now - 30, "m1", "r1", inp=1500, stop="tool_use")], mtime=now - 5)
        code, out, _ = self.run_command("preview")
        self.assertEqual(code, 0)
        activity = json.loads(out)["args"]["activity"]
        self.assertEqual(activity["details"], "Working")
        self.assertEqual(activity["assets"]["large_image"], presence.ART_BASE + "claude_working.gif")

    def test_init_never_changes_an_existing_config(self):
        for content in (b'{"client_id": "42", "plan_label": "Mine"}', b"{ not json at all", b""):
            with open(self.paths.config, "wb") as handle:
                handle.write(content)
            old = time.time() - 5000
            os.utime(self.paths.config, (old, old))
            before = os.stat(self.paths.config).st_mtime_ns
            for argv in (("init",), ("init", "--plan", "Max 20x"), ("init", "--client-id", "123456789012345678")):
                code, out, _ = self.run_command(*argv)
                self.assertEqual(code, 0)
                self.assertIn("already there", out)
                self.assertNotIn("Wrote", out)
                with open(self.paths.config, "rb") as handle:
                    self.assertEqual(handle.read(), content)
                self.assertEqual(os.stat(self.paths.config).st_mtime_ns, before)
            self.assertEqual(os.listdir(self.home), ["config.json"])

    def test_init_makes_the_folder_and_touches_nothing_else(self):
        home = os.path.join(self.tmp, "not", "there", "yet")
        now = time.time()
        self.write("p/s.jsonl", [assistant(now - 30, "m1", "r1", inp=1500)], mtime=now - 5)
        opened = []
        real_open, real_os_open = open, os.open

        def spy_open(file, mode="r", *args, **kwargs):
            opened.append(os.path.abspath(str(file)))
            return real_open(file, mode, *args, **kwargs)

        def spy_os_open(file, flags, *args, **kwargs):
            opened.append(os.path.abspath(str(file)))
            return real_os_open(file, flags, *args, **kwargs)

        with mock.patch.dict(os.environ, {"CLAUDE_PRESENCE_HOME": home}), \
                mock.patch("builtins.open", side_effect=spy_open), \
                mock.patch.object(os, "open", side_effect=spy_os_open), \
                mock.patch.object(presence, "open_transport", side_effect=AssertionError("Discord was touched")), \
                mock.patch.object(presence, "scan", side_effect=AssertionError("transcripts were read")):
            code, out, _ = self.run_command("init")
        self.assertEqual(code, 0)
        self.assertEqual(os.listdir(home), ["config.json"])       # no ledger, no log, no lock
        self.assertEqual(opened, [os.path.abspath(os.path.join(home, "config.json"))])

    def test_plan_picks_the_matching_badge(self):
        cases = (
            ("Max 20x", "Max 20x", "badge_20x.png"),
            ("max 20X", "max 20X", "badge_20x.png"),
            ("20x", "20x", "badge_20x.png"),
            ("Max (20x)", "Max (20x)", "badge_20x.png"),
            ("  Max   5x ", "Max 5x", "badge_5x.png"),
            ("Pro", "Pro", "badge_claude.png"),
            ("Max 25x", "Max 25x", "badge_claude.png"),           # not a 5x plan
            ("Max 120x", "Max 120x", "badge_claude.png"),         # not a 20x plan
            ("", "", "badge_claude.png"),
        )
        for plan, label, badge in cases:
            config = presence.starter_config(plan)
            self.assertEqual(config["plan_label"], label, plan)
            self.assertEqual(config["small_image"], presence.ART_BASE + badge, plan)
            self.assertEqual(config["small_text"], "" if label else "Claude Code", plan)
        self.assertEqual(len(presence.starter_config("p" * 500)["plan_label"]), 128)

        code, _, _ = self.run_command("init", "--plan", "Max 20x")
        self.assertEqual(code, 0)
        self.assertEqual(self.written()["plan_label"], "Max 20x")
        self.assertEqual(self.written()["small_image"], presence.ART_BASE + "badge_20x.png")
        config = presence.load_config(self.paths.config)
        self.assertEqual(config["warnings"], [])
        activity = self.card(config)
        self.assertEqual(activity["details"], "Max 20x %s Working" % MIDDLE_DOT)
        self.assertEqual(activity["assets"]["small_image"], presence.ART_BASE + "badge_20x.png")
        self.assertEqual(activity["assets"]["small_text"], "Max 20x")    # the badge's hover text is the plan

    def test_your_own_application_id(self):
        code, out, _ = self.run_command("init", "--client-id", " 123456789012345678 ")
        self.assertEqual(code, 0)
        self.assertEqual(self.written()["client_id"], "123456789012345678")
        self.assertEqual(self.written()["state_images"], presence.starter_config()["state_images"])
        os.remove(self.paths.config)
        for bad in ("abc", "12 34", "12345x", "https://discord.com/1"):
            code, out, _ = self.run_command("init", "--client-id", bad)
            self.assertEqual(code, 2, bad)
            self.assertEqual(len(out.strip().splitlines()), 1)
            self.assertIn("Nothing was written", out)
            self.assertFalse(os.path.exists(self.paths.config), bad)

    def test_every_picture_the_starter_config_names_is_in_this_repo(self):
        self.assertRegex(presence.ART_BASE,
                         r"^https://raw\.githubusercontent\.com/[A-Za-z0-9-]+/claude-code-discord-presence/main/art/$")
        names = set()
        for plan in ("", "Max 20x", "Max 5x"):
            config = presence.starter_config(plan)
            addresses = list(config["state_images"].values()) + [config["small_image"]]
            self.assertEqual(sorted(config["state_images"]), sorted(presence.STATE_KEYS))
            for address in addresses:
                self.assertTrue(address.startswith(presence.ART_BASE), address)
                self.assertEqual(presence.clean_image(address), address)      # short enough, https, no spaces
                names.add(address[len(presence.ART_BASE):])
            for address in config["state_images"].values():
                self.assertTrue(address.endswith(".gif"), address)            # the moving ones
        self.assertEqual(len(names), 4 + 3)
        for name in names:
            self.assertTrue(os.path.isfile(os.path.join(HERE, "art", name)), name)

    def test_the_example_file_is_exactly_what_init_writes(self):
        with open(os.path.join(HERE, "config.example.json"), "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), presence.starter_text())

    def test_the_shipped_application_id_is_an_id_and_nothing_else(self):
        self.assertRegex(presence.SHARED_CLIENT_ID, r"^[0-9]{17,20}$")
        code, out, _ = self.run_command("init")
        # init prints where it wrote and what to do next, never the config itself.
        self.assertNotIn(presence.SHARED_CLIENT_ID, out)
        self.assertEqual(len(out.strip().splitlines()), 3)


# --------------------------------------------------------------------------
# Single instance lock
# --------------------------------------------------------------------------

class LockTests(TempCase):
    def sleeper(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])

        def stop():
            child.kill()
            child.wait()
        self.addCleanup(stop)
        return child

    def test_second_copy_is_refused_and_release_removes_the_file(self):
        self.assertEqual(presence.acquire_lock(self.paths.lock), (True, os.getpid()))
        self.assertEqual(presence.read_lock(self.paths.lock)["pid"], os.getpid())
        self.assertEqual(presence.acquire_lock(self.paths.lock), (False, os.getpid()))
        self.assertTrue(presence.heartbeat_lock(self.paths.lock))
        presence.release_lock(self.paths.lock)
        self.assertFalse(os.path.exists(self.paths.lock))

    def test_lock_of_a_dead_process_is_stale(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        with open(self.paths.lock, "w") as handle:
            json.dump({"pid": child.pid, "started": time.time()}, handle)
        self.assertFalse(presence.lock_is_live(presence.read_lock(self.paths.lock), self.paths.lock))
        self.assertEqual(presence.acquire_lock(self.paths.lock), (True, os.getpid()))

    def test_lock_of_a_running_copy_is_respected(self):
        child = self.sleeper()
        started = time.time()
        if os.name == "nt":
            started = presence._windows_process(child.pid)[1]
        with open(self.paths.lock, "w") as handle:
            json.dump({"pid": child.pid, "started": started}, handle)
        self.assertEqual(presence.acquire_lock(self.paths.lock), (False, child.pid))
        # We must never take over a lock held by a live copy, and never stop it.
        self.assertIsNone(child.poll())
        self.assertFalse(presence.heartbeat_lock(self.paths.lock))
        presence.release_lock(self.paths.lock)          # not ours: left alone
        self.assertTrue(os.path.exists(self.paths.lock))

    def test_a_reused_pid_does_not_block_startup(self):
        child = self.sleeper()                      # alive, but not the process the lock was written by
        with open(self.paths.lock, "w") as handle:
            json.dump({"pid": child.pid, "started": time.time() - 86400}, handle)
        if os.name != "nt":
            old = time.time() - presence.LOCK_STALE_SECONDS - 60
            os.utime(self.paths.lock, (old, old))
        self.assertFalse(presence.lock_is_live(presence.read_lock(self.paths.lock), self.paths.lock))
        self.assertEqual(presence.acquire_lock(self.paths.lock), (True, os.getpid()))
        self.assertIsNone(child.poll())

    def test_garbage_lock_file_is_stale(self):
        with open(self.paths.lock, "w") as handle:
            handle.write("not json")
        self.assertEqual(presence.acquire_lock(self.paths.lock), (True, os.getpid()))


# --------------------------------------------------------------------------
# Config and the command line
# --------------------------------------------------------------------------

class CommandTests(TempCase):
    def setUp(self):
        super(CommandTests, self).setUp()
        patcher = mock.patch.dict(os.environ, {
            "CLAUDE_PRESENCE_HOME": self.home, "CLAUDE_CONFIG_DIR": self.claude})
        patcher.start()
        self.addCleanup(patcher.stop)
        nowhere = mock.patch.object(presence, "ipc_paths", return_value=[
            os.path.join(self.tmp, "no-such-pipe") if os.name != "nt" else "\\\\?\\pipe\\claude-presence-test-none"])
        nowhere.start()
        self.addCleanup(nowhere.stop)

    def config(self, **values):
        with open(self.paths.config, "w", encoding="utf-8") as handle:
            json.dump(values, handle)

    def run_command(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = presence.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_defaults(self):
        config = presence.load_config(self.paths.config)
        self.assertEqual(config["client_id"], "")
        self.assertEqual(config["plan_label"], "")
        self.assertEqual((config["working_seconds"], config["idle_minutes"], config["update_seconds"]), (90, 15, 15))
        self.assertEqual(config["hours_mode"], "clock")
        self.assertEqual(config["large_image"], "")

    def test_config_values_and_floors(self):
        self.config(client_id=123456789012345678, plan_label="Max 20x", working_seconds=30,
                    idle_minutes=5, update_seconds=2, hours_mode="per_file")
        config = presence.load_config(self.paths.config)
        self.assertEqual(config["client_id"], "123456789012345678")
        self.assertEqual(config["working_seconds"], 30)
        self.assertEqual(config["idle_minutes"], 5)
        self.assertEqual(config["update_seconds"], 15)       # never faster than 15 s
        self.assertEqual(config["hours_mode"], "per_file")

    def test_config_written_by_windows_tools_with_a_bom(self):
        with open(self.paths.config, "w", encoding="utf-8-sig") as handle:
            json.dump({"client_id": "42", "plan_label": "Pro"}, handle)
        self.assertEqual(presence.load_config(self.paths.config)["client_id"], "42")

    def test_run_without_client_id_exits_with_one_line_pointing_at_the_readme(self):
        for values in (None, {"plan_label": "Max 20x"}, {"client_id": "PASTE_YOUR_DISCORD_APPLICATION_ID"}):
            if values is not None:
                self.config(**values)
            code, out, _ = self.run_command("run")
            self.assertEqual(code, 2)
            self.assertEqual(len(out.strip().splitlines()), 1)
            self.assertIn("client_id", out)
            self.assertIn("README.md", out)
            self.assertIn("presence.py init", out)
            self.assertFalse(os.path.exists(self.paths.lock))

    def test_run_refuses_to_start_a_second_copy(self):
        self.config(client_id="123456789012345678")
        self.assertTrue(presence.acquire_lock(self.paths.lock)[0])
        code, out, _ = self.run_command("run")
        self.assertEqual(code, 1)
        self.assertIn("already running", out)

    def test_broken_config_is_one_clear_line(self):
        with open(self.paths.config, "w") as handle:
            handle.write("{ nope")
        code, out, _ = self.run_command("status")
        self.assertEqual(code, 2)
        self.assertIn("config.json", out)

    def test_scan_status_preview_print_numbers_only(self):
        now = float(int(time.time()))
        self.write(SECRET_FOLDER + "/session-1.jsonl", [
            assistant(now - 400, "msg_1", "req_1", inp=1000, out=200, created=300, read=45000),
            user(now - 380),
            assistant(now - 350, "msg_1", "req_1", inp=1000, out=250, created=300, read=45000),
        ], mtime=now - 20)
        self.write(SECRET_FOLDER + "/session-1/subagents/agent-a.jsonl", [
            assistant(now - 300, "msg_2", "req_2", inp=10, out=20, created=0, read=3000),
        ], mtime=now - 300)
        self.config(plan_label="Max 20x")

        code, out, _ = self.run_command("scan")
        self.assertEqual(code, 0)
        self.assertIn("first full scan: 2 files on disk, 2 read", out)
        self.assertIn("49,580", out)                         # 46,550 + 3,030
        code, out2, _ = self.run_command("scan")
        self.assertIn("incremental scan: 2 files on disk, 0 read", out2)

        code, status, _ = self.run_command("status")
        self.assertEqual(code, 0)
        self.assertIn("49,580", status)
        self.assertIn("2 on disk, 0 gone", status)
        self.assertIn("Working", status)
        self.assertIn("daemon:                 not running", status)
        self.assertIn("client_id:              not set", status)
        self.assertIn("could not be opened", status)

        code, preview, _ = self.run_command("preview")
        self.assertEqual(code, 0)
        payload = json.loads(preview)
        self.assertEqual(payload["cmd"], "SET_ACTIVITY")
        self.assertEqual(payload["args"]["pid"], os.getpid())
        self.assertEqual(payload["args"]["activity"]["details"], "Max 20x %s Working" % MIDDLE_DOT)
        self.assertEqual(payload["args"]["activity"]["state"], "49.5K+ tokens %s 1m+ all time" % MIDDLE_DOT)
        self.assertEqual(payload["args"]["activity"]["timestamps"], {"start": int(now - 20)})
        self.assertNotIn("assets", payload["args"]["activity"])

        for text in (out, out2, status, preview):
            for marker in (SECRET_TEXT, SECRET_FOLDER, SECRET_CWD, "session-1", "agent-a", "msg_1", "req_1"):
                self.assertNotIn(marker, text)

    def test_preview_when_idle_too_long_is_the_clearing_payload(self):
        self.write("p/a.jsonl", [user(time.time() - 7200)], mtime=time.time() - 7200)
        code, out, err = self.run_command("preview")
        self.assertEqual(code, 0)
        self.assertIsNone(json.loads(out)["args"]["activity"])
        self.assertIn("clears the card", err)


# --------------------------------------------------------------------------
# Hard constraints: read only, transcripts only, no network
# --------------------------------------------------------------------------

class ConstraintTests(TempCase):
    def snapshot(self):
        seen = {}
        for folder, _, names in os.walk(self.claude):
            for name in names:
                path = os.path.join(folder, name)
                info = os.stat(path)
                with open(path, "rb") as handle:
                    seen[path] = (info.st_size, info.st_mtime_ns, handle.read())
        return seen

    def test_claude_folder_is_never_written_and_only_transcripts_are_opened(self):
        now = time.time()
        self.write("p1/a.jsonl", [assistant(now - 30, "msg_1", "req_1", inp=5), user(now - 10)], mtime=now - 5)
        self.write("p1/a/subagents/b.jsonl", [assistant(now - 20, "msg_2", "req_2", inp=5)], mtime=now - 5)
        # Decoys the tool has no business opening.
        decoys = [
            os.path.join(self.claude, "." + "cred" + "entials.json"),
            os.path.join(self.claude, "set" + "tings.json"),
            os.path.join(self.tmp, "." + "claude" + ".json"),
            os.path.join(self.root, "p1", "notes.txt"),
            os.path.join(self.root, "p1", "a.jsonl.bak"),
            os.path.join(self.root, "p1", "memory", "MEMORY.md"),
        ]
        for decoy in decoys:
            os.makedirs(os.path.dirname(decoy), exist_ok=True)
            with open(decoy, "w") as handle:
                handle.write('{"usage": {"input_tokens": 999999}, "timestamp": "2026-01-01T00:00:00Z"}\n')
        before = self.snapshot()

        opened = []
        real_open, real_os_open = open, os.open

        def spy_open(file, mode="r", *args, **kwargs):
            opened.append((os.path.abspath(str(file)), mode))
            return real_open(file, mode, *args, **kwargs)

        def spy_os_open(file, flags, *args, **kwargs):
            opened.append((os.path.abspath(str(file)), "os.open"))
            return real_os_open(file, flags, *args, **kwargs)

        config = dict(presence.DEFAULT_CONFIG, client_id="1", update_seconds=15.0, working_seconds=90.0,
                      idle_minutes=15.0)
        with mock.patch("builtins.open", side_effect=spy_open), mock.patch.object(os, "open", side_effect=spy_os_open):
            daemon = presence.Daemon(config, self.paths, presence.Log(self.paths.log), root=self.root,
                                     pipe_paths=[os.path.join(self.tmp, "no-pipe")])
            daemon.tick()
            daemon.shutdown()
            presence.acquire_lock(self.paths.lock)
            presence.release_lock(self.paths.lock)

        self.assertEqual(daemon.ledger.tokens, 10)
        inside = [(path, mode) for path, mode in opened
                  if os.path.commonpath([path, os.path.abspath(self.claude)]) == os.path.abspath(self.claude)]
        self.assertEqual(len(inside), 2)
        for path, mode in inside:
            self.assertTrue(path.endswith(".jsonl"))
            self.assertEqual(os.path.commonpath([path, os.path.abspath(self.root)]), os.path.abspath(self.root))
            self.assertEqual(mode, "rb")
        for path, _ in opened:
            self.assertNotIn(path, [os.path.abspath(decoy) for decoy in decoys])
        self.assertEqual(self.snapshot(), before)
        # Everything written landed in the runtime folder.
        written = [path for path, mode in opened if mode != "rb" and mode != "r"]
        self.assertTrue(written)
        for path in written:
            if path.endswith("no-pipe"):
                continue
            self.assertEqual(os.path.commonpath([path, os.path.abspath(self.home)]), os.path.abspath(self.home))

    def test_log_is_size_capped(self):
        log = presence.Log(self.paths.log)
        for index in range(3500):
            log("line %06d %s" % (index, "x" * 100))
        size = os.path.getsize(self.paths.log)
        self.assertLessEqual(size, presence.LOG_MAX_BYTES)
        with open(self.paths.log, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        self.assertTrue(lines[-1].endswith("line 003499 " + "x" * 100))
        self.assertRegex(lines[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ line \d{6} x+$")

    def test_source_has_no_network_code_and_no_forbidden_references(self):
        with open(os.path.join(HERE, "presence.py"), "r", encoding="utf-8") as handle:
            source = handle.read()
        imports = re.findall(r"^[ \t]*(?:import|from)[ \t]+([A-Za-z_][\w.]*)", source, re.M)
        allowed = {"argparse", "base64", "calendar", "ctypes", "hashlib", "json", "msvcrt", "os",
                   "signal", "socket", "struct", "sys", "time", "uuid"}
        self.assertEqual(set(name.split(".")[0] for name in imports) - allowed, set())
        # socket: imported in exactly one place, inside the unix domain socket class.
        self.assertEqual(len(re.findall(r"\bimport socket\b", source)), 1)
        unix_class = source[source.index("class _UnixSocket"):source.index("def open_transport")]
        self.assertIn("import socket", unix_class)
        self.assertIn("socket.AF_UNIX", unix_class)
        self.assertNotIn("AF_INET", source)
        for word in ("url" + "lib", "http" + ".client", "requ" + "ests", "web" + "browser", "sub" + "process",
                     "set" + "tings.json", ".cred" + "entials", "claude" + ".json", "os.sys" + "tem", "po" + "pen"):
            self.assertNotIn(word, source)


# --------------------------------------------------------------------------
# The repo keeps its own promises
# --------------------------------------------------------------------------

def repo_text_files():
    """Every text file that ships, as (relative path, text)."""
    found = []
    for folder, folders, names in os.walk(HERE):
        folders[:] = [name for name in folders if name not in (".git", "__pycache__")]
        for name in names:
            if name.endswith((".py", ".md", ".json", ".ps1", ".yml", ".txt")) or name in (
                    "LICENSE", ".gitignore", ".gitattributes"):
                path = os.path.join(folder, name)
                with open(path, "r", encoding="utf-8-sig") as handle:
                    found.append((os.path.relpath(path, HERE).replace("\\", "/"), handle.read()))
    return found


class RepoTests(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(HERE, *name.split("/")), "r", encoding="utf-8") as handle:
            return handle.read()

    def test_license_is_mit(self):
        text = self.read("LICENSE")
        self.assertTrue(text.startswith("MIT License\n"))
        self.assertIn("Copyright (c) 2026 NekterAI\n", text)
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND', text)

    def test_readme_says_what_it_must(self):
        readme = self.read("README.md")
        self.assertIn("Unofficial. Not affiliated with or endorsed by Anthropic or Discord. "
                      "Claude and Claude Code are trademarks of Anthropic.", readme)
        self.assertIn('<img src="art/claude_working.gif"', readme)
        self.assertTrue(os.path.isfile(os.path.join(HERE, "art", "claude_working.gif")))
        for phrase in ("## Set it up with Claude Code", "python presence.py init", "no network calls",
                       "adds no hooks", "nobody has yet watched it drive a real Discord card there", "## Stop and uninstall",
                       "original pixel art", "License: MIT"):
            self.assertIn(phrase, readme, phrase)
        # The set up section is the first one, straight after the introduction.
        sections = re.findall(r"^## (.+)$", readme, re.M)
        self.assertEqual(sections[:2], ["Set it up with Claude Code", "Set it up by hand (Windows)"])
        self.assertEqual(sections[-1], "License")

    def test_readme_documents_every_config_key_and_command(self):
        readme = self.read("README.md")
        for key in presence.DEFAULT_CONFIG:
            self.assertIn("`%s`" % key, readme, key)
        for command in ("init", "run", "status", "preview", "scan"):
            self.assertIn("`python presence.py %s`" % command, readme, command)
        for name in presence.ROTATE_FRAMES + presence.STATE_KEYS:
            self.assertIn("`%s`" % name, readme, name)

    def test_security_page_names_tests_that_exist(self):
        import test_presence as this_module
        named = re.findall(r"`([A-Z][A-Za-z]+Tests)\.(test_[a-z0-9_]+)`", self.read("SECURITY.md"))
        self.assertGreaterEqual(len(named), 8)
        for class_name, method in named:
            self.assertTrue(hasattr(getattr(this_module, class_name, None), method), "%s.%s" % (class_name, method))

    def test_the_greps_in_the_security_page_come_out_as_it_says(self):
        source = self.read("presence.py")
        modules = set(name.split(".")[0] for name in
                      re.findall(r"^\s*(?:import|from) ([A-Za-z_][\w.]*)", source, re.M))
        self.assertEqual(modules, {"argparse", "base64", "calendar", "ctypes", "hashlib", "json", "msvcrt", "os",
                                   "signal", "socket", "struct", "sys", "time", "uuid"})
        pattern = "url" + r"lib|http\.cli" + "ent|requ" + "ests|web" + "browser|sub" + r"process|os\.sys" + "tem|po" + "pen|AF_IN" + "ET"
        self.assertIn(pattern, self.read("SECURITY.md"))
        self.assertIsNone(re.search(pattern, source))
        self.assertEqual(len(re.findall(r"^\s*import socket\b", source, re.M)), 1)

    def test_workflow_is_read_only_and_uses_only_githubs_own_actions(self):
        workflow = self.read(".github/workflows/tests.yml")
        self.assertIn("\npermissions:\n  contents: read\n", workflow)
        self.assertEqual(workflow.count("permissions:"), 1)
        uses = re.findall(r"^\s*- uses: (\S+)", workflow, re.M)
        self.assertGreaterEqual(len(uses), 4)
        for action in uses:
            self.assertRegex(action, r"^actions/(checkout|setup-python)@v[0-9]+$")
        self.assertNotIn("secrets.", workflow)
        self.assertNotIn("pull_request_target", workflow)
        self.assertIn("windows-latest", workflow)
        self.assertIn("python -m unittest -v test_presence", workflow)
        # The Windows job must be able to fail the run; only the untested systems may not.
        windows_job = workflow[workflow.index("  windows:"):workflow.index("  other-systems:")]
        self.assertNotIn("continue-on-error", windows_job)

    def test_gitignore_keeps_personal_files_out(self):
        ignored = self.read(".gitignore").splitlines()
        for line in ("config.json", "state.json*", "presence.log", "presence.lock", "archive/", "__pycache__/"):
            self.assertIn(line, ignored, line)
        for name in os.listdir(HERE):
            self.assertNotIn(name, ("config.json", "state.json", "state.json.bak", "presence.log", "presence.lock"))

    def test_changelog_and_version_agree(self):
        changelog = self.read("CHANGELOG.md")
        self.assertIn("## %s " % presence.__version__, changelog)
        self.assertLess(changelog.index("## %s " % presence.__version__), changelog.index("## 1.0.0 "))

    def test_no_em_dashes_anywhere(self):
        files = repo_text_files()
        self.assertGreaterEqual(len(files), 14)
        for name, text in files:
            self.assertNotIn(u"\u2014", text, name)

    @unittest.skipIf(os.name == "nt", "folder modes mean nothing on Windows")
    def test_the_runtime_folder_is_for_this_user_only(self):
        import stat
        tmp = tempfile.mkdtemp(prefix="presence-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        home = os.path.join(tmp, "home")
        with mock.patch.dict(os.environ, {"CLAUDE_PRESENCE_HOME": home}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(presence.main(["init"]), 0)
        self.assertEqual(stat.S_IMODE(os.stat(home).st_mode) & 0o077, 0)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(home, "config.json")).st_mode) & 0o077, 0)


# --------------------------------------------------------------------------
# The real `run` command in a child process, against the stand-in
# --------------------------------------------------------------------------

class RunCommandTests(TempCase):
    def test_run_shows_the_card_then_clears_it_and_cleans_up_on_exit(self):
        server = FakeDiscord(self.tmp)
        self.addCleanup(server.stop)
        now = float(int(time.time()))
        self.write(SECRET_FOLDER + "/a.jsonl", [assistant(now - 30, "msg_1", "req_1", inp=2000000), user(now - 10)],
                   mtime=now - 3)
        with open(self.paths.config, "w", encoding="utf-8") as handle:
            json.dump({"client_id": "123456789012345678", "plan_label": "Max 20x"}, handle)
        # The child is the real daemon loop. Only two things differ from normal
        # use: the pipe location points at the stand-in, and a timer interrupts
        # it (as Ctrl+C would) after a few seconds.
        code = (
            "import sys, threading, _thread\n"
            "import presence\n"
            "presence.ipc_paths = lambda *a, **k: [sys.argv[1]]\n"
            "threading.Timer(float(sys.argv[2]), _thread.interrupt_main).start()\n"
            "sys.exit(presence.main(['run']))\n"
        )
        env = dict(os.environ, CLAUDE_PRESENCE_HOME=self.home, CLAUDE_CONFIG_DIR=self.claude)
        child = subprocess.Popen([sys.executable, "-c", code, server.path, "6"], cwd=HERE, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertTrue(wait_for(lambda: len(server.activities) >= 1, 20))
            lock = presence.read_lock(self.paths.lock)
            daemon_pid = lock["pid"]
            self.assertTrue(presence.lock_is_live(lock, self.paths.lock))
            self.assertEqual(presence.acquire_lock(self.paths.lock), (False, daemon_pid))
            out, err = child.communicate(timeout=30)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
        self.assertEqual(child.returncode, 0, err.decode("utf-8", "replace")[-400:])
        self.assertEqual(server.activities, [
            {"details": "Max 20x %s Working" % MIDDLE_DOT,
             "state": "2.0M+ tokens %s 0m all time" % MIDDLE_DOT,
             "timestamps": {"start": int(now - 3)}},
            None,
        ])
        self.assertEqual(server.pids, [daemon_pid, daemon_pid])
        self.assertFalse(os.path.exists(self.paths.lock))
        self.assertEqual(presence.load_ledger(self.paths.state).tokens, 2000000)
        with open(self.paths.log, "r", encoding="utf-8") as handle:
            log = handle.read()
        for expected in ("started (pid %d" % daemon_pid, "first full scan: 1 files", "state: Working",
                         "connected to Discord", "stopped"):
            self.assertIn(expected, log)
        for marker in (SECRET_TEXT, SECRET_FOLDER, SECRET_CWD, "a.jsonl", "msg_1"):
            self.assertNotIn(marker, log)
            self.assertNotIn(marker, out.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
