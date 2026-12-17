#!/usr/bin/env python3
"""Claude Code Discord Rich Presence. Local only, standard library only.

Shows a "Claude Code" activity card on your Discord profile:

    details:  <plan label> (middle dot) Working      (or Thinking, Waiting, Idle)
    state:    1.25B+ tokens (middle dot) 300h+ all time
    timer:    elapsed time of the current working streak

"python presence.py init" writes a config that works as it is: a moving
picture per state, a small round badge, four states and a second line that
rotates. Every one of those parts is optional and is set in config.json
(see README.md), along with buttons, a session count and a countdown.

What it reads: from each Claude Code transcript line
(<claude dir>/projects/**/*.jsonl) only the token usage numbers, the message
and request ids (so each message is counted once), the timestamp, the line
type and the assistant message's stop reason. No transcript text, file path
or folder name is ever printed, logged or sent.

What it never does: no hooks, no writes under the Claude Code folder, no
network calls (the only I/O besides local files is the local Discord IPC pipe
or unix socket), no telemetry, no update check, no third party packages.

Commands:  python presence.py init | run | status | scan | preview     (see README.md)
"""

import argparse
import base64
import calendar
import hashlib
import json
import os
import signal
import struct
import sys
import time
import uuid

__version__ = "2.0.0"

DOT = u"\u00b7"       # middle dot
TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)
ACTIVE_GAP_SECONDS = 300.0        # gaps under 5 minutes count as active time
MIN_TIMESTAMP = 1577836800.0      # 2020-01-01; anything older is treated as garbage
MAX_MESSAGE_TOKENS = 0xFFFFFFFF   # per message cap so a count fits in 32 bits on disk
STATE_VERSION = 1
SAVE_EVERY_SECONDS = 60.0         # the daemon writes state.json at most this often
SCAN_SAVE_EVERY_SECONDS = 20.0    # checkpoint interval inside a long scan
CONNECT_RETRY_SECONDS = 30.0
HEARTBEAT_SECONDS = 30.0
LOCK_STALE_SECONDS = 180.0        # macOS/Linux: a lock not refreshed for this long is stale
MIN_UPDATE_SECONDS = 15           # Discord presence updates are never sent more often
LOG_MAX_BYTES = 256 * 1024
MAX_FRAME_BYTES = 16 * 1024 * 1024
TEXT_MIN = 2
TEXT_MAX = 128
IMAGE_MAX = 300                   # asset key or https URL (Discord: 1 to 300 characters)
URL_MAX = 256                     # the clickable links on the card
BUTTON_LABEL_MAX = 32
BUTTON_URL_MAX = 512
MAX_BUTTONS = 2
RECENT_SECONDS = 3600.0           # scans remember files changed at least this recently
PARTY_ID = "claude-code-sessions"

# The last message line of a transcript, kept as one letter per file.
TAIL_USER = "u"                   # a prompt or a tool result: the model is writing
TAIL_TOOL = "t"                   # an assistant message that is not final: a tool call is open
TAIL_DONE = "e"                   # an assistant message that ended the turn
FINAL_STOP_REASONS = ("end_turn", "stop_sequence", "max_tokens", "refusal")

STATE_KEYS = ("working", "thinking", "waiting", "idle")
ROTATE_FRAMES = ("all_time", "today", "messages_today", "sessions")

# What "init" writes. The application id is a public identifier: it only names
# the card ("ClaudeCode"). The pictures are fetched by Discord, never by this tool.
SHARED_CLIENT_ID = "1582897738344046745"
ART_BASE = "https://raw.githubusercontent.com/NekterAi/claude-code-discord-presence/main/art/"
PLAN_BADGES = (("20x", "badge_20x.png"), ("5x", "badge_5x.png"))
GENERIC_BADGE = "badge_claude.png"
STARTER_TEXTS = (("working", "Heads down"), ("thinking", "Thinking it through"),
                 ("waiting", "Your turn"), ("idle", "Asleep at the keyboard"))
ACTIVITY_TYPES = {"playing": 0, "listening": 2, "watching": 3, "competing": 5}
STATUS_DISPLAY = {"name": 0, "state": 1, "details": 2}

OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
OP_PING = 3
OP_PONG = 4

DEFAULT_CONFIG = {
    "client_id": "",
    "plan_label": "",
    "working_seconds": 90,
    "idle_minutes": 15,
    "update_seconds": 15,
    "hours_mode": "clock",
    "large_image": "",
    "large_text": "",
    # Everything below is optional and off by default.
    "states": "basic",
    "thinking_seconds": 10,
    "waiting_minutes": 5,
    "state_images": {},
    "state_texts": {},
    "small_image": "",
    "small_text": "",
    "state_small_images": {},
    "rotate": [],
    "rotate_seconds": 30,
    "buttons": [],
    "party": False,
    "activity_type": "playing",
    "status_display": "",
    "idle_countdown": False,
    "large_url": "",
    "small_url": "",
    "details_url": "",
    "state_url": "",
}


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

class Paths(object):
    """Runtime files. Everything this tool writes lives in one folder."""

    def __init__(self, home=None):
        if home is None:
            home = os.environ.get("CLAUDE_PRESENCE_HOME") or os.path.join(
                os.path.expanduser("~"), ".claude-presence")
        self.home = home
        self.config = os.path.join(home, "config.json")
        self.state = os.path.join(home, "state.json")
        self.log = os.path.join(home, "presence.log")
        self.lock = os.path.join(home, "presence.lock")


def claude_dir():
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    if override:
        return override
    return os.path.join(os.path.expanduser("~"), ".claude")


def projects_dir():
    """The only folder this tool ever reads transcripts from."""
    return os.path.join(claude_dir(), "projects")


# --------------------------------------------------------------------------
# Number formatting
# --------------------------------------------------------------------------

def format_tokens(count):
    """12340000000 -> '12.34B+', 812400000 -> '812.4M+', 45200 -> '45.2K+'.

    Always rounds down: the plus sign means "at least this many".
    """
    count = int(count)
    if count <= 0:
        return "0"
    for divisor, suffix, places in ((10 ** 9, "B", 2), (10 ** 6, "M", 1), (10 ** 3, "K", 1)):
        if count >= divisor:
            scale = 10 ** places
            scaled = count * scale // divisor
            return "%d.%0*d%s+" % (scaled // scale, places, scaled % scale, suffix)
    return "%d+" % count


def format_hours(seconds):
    """Whole hours with a plus ('120h+'); under one hour, minutes ('45m+')."""
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    if hours >= 1:
        return "%dh+" % hours
    minutes = int(seconds // 60)
    if minutes >= 1:
        return "%dm+" % minutes
    return "0m"


# --------------------------------------------------------------------------
# Transcript lines: usage numbers, ids, the timestamp, the line type and the
# stop reason. Nothing else.
# --------------------------------------------------------------------------

def parse_timestamp(value):
    """'2026-07-30T01:12:35.594Z' -> epoch seconds (float), or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        value = float(value)
        return value / 1000.0 if value > 1e11 else value
    if not isinstance(value, str) or len(value) < 19:
        return None
    try:
        base = calendar.timegm((
            int(value[0:4]), int(value[5:7]), int(value[8:10]),
            int(value[11:13]), int(value[14:16]), int(value[17:19]), 0, 0, 0))
        rest = value[19:]
        fraction = 0.0
        if rest[:1] == ".":
            end = 1
            while end < len(rest) and rest[end].isdigit():
                end += 1
            if end > 1:
                fraction = float("0" + rest[:end])
            rest = rest[end:]
        if rest in ("Z", "z", ""):
            offset = 0
        elif len(rest) == 6 and rest[0] in "+-" and rest[3] == ":":
            offset = int(rest[1:3]) * 3600 + int(rest[4:6]) * 60
            if rest[0] == "-":
                offset = -offset
        else:
            return None
        return base + fraction - offset
    except (ValueError, TypeError, OverflowError):
        return None


def parse_line(raw):
    """Pull the timestamp, the usage record and the kind out of one raw line.

    Returns (timestamp or None, usage or None, kind or None). usage is
    (message id, request id, total tokens). kind says what the line means for
    the turn: TAIL_USER for a user line (a prompt or a tool result),
    TAIL_DONE for an assistant line whose message ended the turn, TAIL_TOOL
    for any other assistant line, None for everything else.

    Only these keys are looked at: top level "timestamp", "type", "requestId"
    (and "uuid" as an id of last resort), and inside "message" only "id",
    "usage" and "stop_reason". Message content is never touched.
    """
    has_usage = b'"usage"' in raw
    if not has_usage and b'"timestamp"' not in raw:
        return None, None, None
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError):
        return None, None, None
    if not isinstance(record, dict):
        return None, None, None
    timestamp = parse_timestamp(record.get("timestamp"))
    usage = None
    kind = None
    line_type = record.get("type")
    if line_type == "user":
        kind = TAIL_USER
    elif line_type == "assistant":
        message = record.get("message")
        if not isinstance(message, dict):
            message = None
        reason = message.get("stop_reason") if message is not None else None
        kind = TAIL_DONE if isinstance(reason, str) and reason in FINAL_STOP_REASONS else TAIL_TOOL
        if has_usage and message is not None:
            numbers = message.get("usage")
            if isinstance(numbers, dict):
                total = 0
                for field in TOKEN_FIELDS:
                    value = numbers.get(field)
                    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                        total += value
                message_id = message.get("id")
                request_id = record.get("requestId")
                if not isinstance(message_id, str):
                    message_id = ""
                if not isinstance(request_id, str):
                    request_id = ""
                if not message_id and not request_id:
                    line_id = record.get("uuid")
                    message_id = line_id if isinstance(line_id, str) else ""
                if total > 0 and (message_id or request_id):
                    usage = (message_id, request_id, total)
    return timestamp, usage, kind


def extract_line(raw):
    """(timestamp or None, usage or None) of one raw line. See parse_line."""
    return parse_line(raw)[:2]


def day_bounds(moment):
    """(start, end, label) of the local calendar day that holds moment."""
    local = time.localtime(moment)
    start = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1))
    end = time.mktime((local.tm_year, local.tm_mon, local.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    return start, end, "%04d-%02d-%02d" % (local.tm_year, local.tm_mon, local.tm_mday)


def session_of(key):
    """The session a transcript belongs to: its first two path parts.

    A session file is <project>/<session>.jsonl. Its subagents write under
    <project>/<session>/..., so they count as the same session.
    """
    parts = key.split("/")
    if len(parts) < 2:
        return key
    name = parts[1]
    return parts[0] + "/" + (name[:-6] if name.endswith(".jsonl") else name)


def is_session_file(key):
    """True for <project>/<session>.jsonl, False for anything deeper (subagents)."""
    return key.count("/") <= 1


def message_key(message_id, request_id):
    """Stable 64 bit key for (message id, request id). Only this hash is stored."""
    digest = hashlib.blake2b(digest_size=8)
    digest.update(message_id.encode("utf-8", "replace"))
    digest.update(b"\x00")
    digest.update(request_id.encode("utf-8", "replace"))
    return int.from_bytes(digest.digest(), "little")


def _complete_json(raw):
    try:
        json.loads(raw)
        return True
    except (ValueError, RecursionError):
        return False


def merge_intervals(intervals, gap):
    """Merge [start, end] pairs that overlap or sit closer than gap seconds."""
    merged = []
    for start, end in sorted(intervals):
        if merged and start - merged[-1][1] < gap:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])
    return merged


# --------------------------------------------------------------------------
# The ledger: totals that only ever grow
# --------------------------------------------------------------------------

class Ledger(object):
    """All time totals, kept in state.json.

    files      per transcript file (key = path relative to the projects
               folder): size, mtime, byte offset already read, tokens this
               file added, active seconds inside this file, last timestamp.
               An entry is kept, flagged "gone", after its file is deleted.
    seen       64 bit hash of (message id, request id) -> tokens counted for
               that message. This is what makes each message count exactly
               once, even when Claude Code copies old messages into a new
               transcript (resumed or forked sessions). tokens == the sum of
               its values, so re-reading a line can never count it twice.
    intervals  merged clock time spans in which at least one transcript was
               active (line timestamps under 5 minutes apart).
    days       local calendar day -> [tokens, messages] first counted on a
               line stamped that day. Feeds the "today" lines of the card.
    """

    def __init__(self):
        self.created = time.time()
        self.files = {}
        self.seen = {}
        self.tokens = 0
        self.intervals = []
        self.streak = None
        self.first_scan = None
        self.partial_scan = None
        self.newest_mtime = 0.0     # newest transcript modification time (not saved)
        self.days = {}
        self.days_pending = False   # a ledger from before "days": today is filled in once
        self.recent = []            # (mtime, key) of recently changed transcripts (not saved)
        self.dirty = False

    def credit(self, key, total):
        """Count a message. Returns how many new tokens this added (0 if seen)."""
        if total > MAX_MESSAGE_TOKENS:
            total = MAX_MESSAGE_TOKENS
        counted = self.seen.get(key)
        if counted is None:
            self.seen[key] = total
            self.tokens += total
            return total
        if total > counted:
            self.seen[key] = total
            self.tokens += total - counted
            return total - counted
        return 0

    def add_intervals(self, new):
        if new:
            self.intervals = merge_intervals(
                self.intervals + [[start, end] for start, end in new], ACTIVE_GAP_SECONDS)
            self.dirty = True

    def clock_seconds(self):
        return sum(end - start for start, end in self.intervals)

    def per_file_seconds(self):
        return sum(entry.get("active_seconds", 0.0) for entry in self.files.values())

    def hours_seconds(self, mode):
        if mode == "per_file":
            return self.per_file_seconds()
        return self.clock_seconds()

    def clock_seconds_between(self, start, end):
        """Active clock time that falls inside [start, end]."""
        total = 0.0
        for begin, finish in self.intervals:
            overlap = min(finish, end) - max(begin, start)
            if overlap > 0:
                total += overlap
        return total

    def day_totals(self, moment):
        """(tokens, messages) counted so far for the local day that holds moment."""
        bucket = self.days.get(day_bounds(moment)[2])
        if not bucket:
            return 0, 0
        return int(bucket[0]), int(bucket[1])

    def file_counts(self):
        gone = sum(1 for entry in self.files.values() if entry.get("gone"))
        return len(self.files) - gone, gone

    def to_dict(self):
        count = len(self.seen)
        keys = struct.pack("<%dQ" % count, *self.seen.keys())
        values = struct.pack("<%dI" % count, *self.seen.values())
        flat = []
        for start, end in self.intervals:
            flat.append(int(round(start * 1000)))
            flat.append(int(round(end * 1000)))
        data = {
            "version": STATE_VERSION,
            "created": self.created,
            "first_scan": self.first_scan,
            "partial_scan": self.partial_scan,
            "streak": self.streak,
            "tokens": self.tokens,
            "messages": count,
            "clock_seconds": round(self.clock_seconds(), 3),
            "per_file_seconds": round(self.per_file_seconds(), 3),
            "intervals_ms": flat,
            "files": self.files,
            "seen": {
                "keys": base64.b64encode(keys).decode("ascii"),
                "values": base64.b64encode(values).decode("ascii"),
            },
        }
        if not self.days_pending:       # left out until today has been filled in
            data["days"] = self.days
        return data

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            raise ValueError("unsupported state file")
        ledger = cls()
        ledger.created = float(data.get("created") or ledger.created)
        ledger.first_scan = data.get("first_scan")
        ledger.partial_scan = data.get("partial_scan")
        streak = data.get("streak")
        if isinstance(streak, dict) and "start" in streak and "seen" in streak:
            ledger.streak = {"start": float(streak["start"]), "seen": float(streak["seen"])}
        files = data.get("files") or {}
        if not isinstance(files, dict):
            raise ValueError("bad files table")
        ledger.files = files
        flat = data.get("intervals_ms") or []
        ledger.intervals = [[flat[i] / 1000.0, flat[i + 1] / 1000.0]
                            for i in range(0, len(flat) - 1, 2)]
        seen = data.get("seen") or {}
        keys = base64.b64decode(seen.get("keys", ""))
        values = base64.b64decode(seen.get("values", ""))
        count = len(keys) // 8
        if len(values) // 4 != count:
            raise ValueError("bad seen table")
        ledger.seen = dict(zip(
            struct.unpack("<%dQ" % count, keys), struct.unpack("<%dI" % count, values)))
        ledger.tokens = sum(ledger.seen.values())
        days = data.get("days")
        if isinstance(days, dict):
            for label, bucket in days.items():
                if (isinstance(label, str) and isinstance(bucket, list) and len(bucket) == 2
                        and all(isinstance(item, int) and not isinstance(item, bool) for item in bucket)):
                    ledger.days[label] = [bucket[0], bucket[1]]
        else:
            ledger.days_pending = True
        return ledger


def load_ledger(path, log=None):
    """Read state.json. Falls back to the daily backup; never deletes a ledger."""
    damaged = False
    for candidate in (path, path + ".bak"):
        try:
            with open(candidate, "r", encoding="utf-8") as handle:
                return Ledger.from_dict(json.load(handle))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError, IndexError, struct.error):
            damaged = True
    if damaged:
        try:
            os.replace(path, path + ".unreadable")
        except OSError:
            pass
        if log:
            log("state file could not be read; set aside, starting a new ledger")
    return Ledger()


def save_ledger(ledger, path):
    """Atomic write (temp file, then replace). Refreshes one backup copy a day."""
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, mode=0o700, exist_ok=True)
    payload = json.dumps(ledger.to_dict(), separators=(",", ":"))
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    replaced = False
    for _ in range(5):
        try:
            os.replace(temp, path)
            replaced = True
            break
        except OSError:             # Windows: another process has the file open
            time.sleep(0.05)
    if not replaced:
        try:
            os.remove(temp)
        except OSError:
            pass
        return False
    ledger.dirty = False
    backup = path + ".bak"
    try:
        # Only a ledger whose first full scan is complete is worth keeping.
        if ledger.first_scan is not None and (
                not os.path.exists(backup) or time.time() - os.path.getmtime(backup) > 86400):
            with open(backup + ".tmp", "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(backup + ".tmp", backup)
    except OSError:
        pass
    return True


# --------------------------------------------------------------------------
# Scanning
# --------------------------------------------------------------------------

def walk_transcripts(root):
    """Yield (key, path, size, mtime) for every .jsonl under root.

    Never follows symlinks or junctions, so it cannot leave the projects folder.
    """
    prefix = len(root.rstrip("\\/")) + 1
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            iterator = os.scandir(folder)
        except OSError:
            continue
        with iterator:
            for item in iterator:
                try:
                    if item.is_dir(follow_symlinks=False):
                        is_junction = getattr(item, "is_junction", None)
                        if is_junction is None or not is_junction():
                            stack.append(item.path)
                    elif item.name.endswith(".jsonl") and item.is_file(follow_symlinks=False):
                        info = item.stat(follow_symlinks=False)
                        key = item.path[prefix:].replace("\\", "/")
                        yield key, item.path, info.st_size, info.st_mtime
                except OSError:
                    continue


def scan_file(ledger, path, entry, now, new_intervals):
    """Read the unread complete lines of one transcript into the ledger.

    Resumes at the stored byte offset. Streams line by line. A last line
    with no newline is left for the next scan unless it is complete JSON.
    Returns the number of bytes consumed.
    """
    offset = int(entry.get("offset") or 0)
    previous = entry.get("last_ts")
    restarted = False
    consumed = 0
    active = 0.0
    credited = 0
    span_start = None
    span_end = None
    limit = now + 86400.0
    gap_limit = ACTIVE_GAP_SECONDS
    credit = ledger.credit
    seen = ledger.seen
    days = ledger.days
    day_start, day_end, day_label = 0.0, 0.0, ""
    tail = None
    try:
        with open(path, "rb", buffering=1 << 20) as handle:
            if os.fstat(handle.fileno()).st_size < offset:
                # The file shrank, so it was rewritten: read it again from the
                # top. Tokens cannot double count (see Ledger.seen).
                offset = 0
                previous = None
                restarted = True
            if offset:
                handle.seek(offset)
            for raw in handle:
                if raw[-1:] != b"\n" and not _complete_json(raw):
                    break
                consumed += len(raw)
                timestamp, usage, kind = parse_line(raw)
                if kind is not None:
                    tail = kind
                dated = timestamp is not None and MIN_TIMESTAMP <= timestamp <= limit
                if dated:
                    if previous is not None:
                        gap = timestamp - previous
                        if 0.0 <= gap < gap_limit:
                            active += gap
                    previous = timestamp
                    if span_start is None:
                        span_start = span_end = timestamp
                    elif span_start - gap_limit < timestamp < span_end + gap_limit:
                        if timestamp < span_start:
                            span_start = timestamp
                        elif timestamp > span_end:
                            span_end = timestamp
                    else:
                        new_intervals.append((span_start, span_end))
                        span_start = span_end = timestamp
                if usage is not None:
                    key = message_key(usage[0], usage[1])
                    fresh = key not in seen
                    added = credit(key, usage[2])
                    credited += added
                    if dated and (added or fresh):
                        if not day_start <= timestamp < day_end:
                            day_start, day_end, day_label = day_bounds(timestamp)
                        bucket = days.get(day_label)
                        if bucket is None:
                            bucket = days[day_label] = [0, 0]
                        bucket[0] += added
                        if fresh:
                            bucket[1] += 1
    finally:
        # Commit whatever was fully processed, even if the read was interrupted.
        entry["offset"] = offset + consumed
        entry["tokens"] = int(entry.get("tokens") or 0) + credited
        before = float(entry.get("active_seconds") or 0.0)
        entry["active_seconds"] = max(before, active) if restarted else before + active
        entry["last_ts"] = previous
        if tail is not None:
            entry["tail"] = tail
        if span_start is not None:
            new_intervals.append((span_start, span_end))
    return consumed


def scan(ledger, root, now=None, checkpoint=None, progress=None, recent_seconds=RECENT_SECONDS):
    """Bring the ledger up to date with the transcripts on disk.

    Unchanged files (same size and mtime) are skipped without being opened.
    Files that disappeared keep their totals and are flagged "gone".
    ledger.recent is set to (mtime, key) for every transcript changed in the
    last recent_seconds. Returns counts and timings only.
    """
    started = time.time()
    if now is None:
        now = started
    stats = {
        "first": ledger.first_scan is None,
        "files_seen": 0,
        "files_read": 0,
        "bytes_read": 0,
        "errors": 0,
        "seconds": 0.0,
    }
    present = set()
    newest = 0.0
    todo = []
    recent = []
    for key, path, size, mtime in walk_transcripts(root):
        stats["files_seen"] += 1
        present.add(key)
        if mtime > newest:
            newest = mtime
        if now - mtime <= recent_seconds:
            recent.append((min(mtime, now), key))
        entry = ledger.files.get(key)
        if entry is not None:
            if entry.pop("gone", None):
                ledger.dirty = True
            if entry.get("size") == size and entry.get("mtime") == mtime:
                continue
        todo.append((mtime, key, path, size))
    todo.sort()

    new_intervals = []
    last_tick = time.time()
    finished = False
    try:
        for index, (mtime, key, path, size) in enumerate(todo):
            entry = ledger.files.get(key)
            if entry is None:
                entry = {"size": -1, "mtime": 0.0, "offset": 0, "tokens": 0,
                         "active_seconds": 0.0, "last_ts": None}
                ledger.files[key] = entry
            ledger.dirty = True
            try:
                stats["bytes_read"] += scan_file(ledger, path, entry, now, new_intervals)
                entry["size"] = size
                entry["mtime"] = mtime
                stats["files_read"] += 1
            except OSError:
                stats["errors"] += 1
            if checkpoint is not None or progress is not None:
                tick = time.time()
                if progress is not None:
                    progress(index + 1, len(todo), stats["bytes_read"])
                if checkpoint is not None and tick - last_tick >= SCAN_SAVE_EVERY_SECONDS:
                    ledger.add_intervals(new_intervals)
                    del new_intervals[:]
                    checkpoint()
                    last_tick = tick
        finished = True
    finally:
        ledger.add_intervals(new_intervals)
        stats["seconds"] = time.time() - started
        if stats["first"]:
            earlier = ledger.partial_scan or {"files": 0, "bytes": 0, "seconds": 0.0}
            total = {
                "files": earlier["files"] + stats["files_read"],
                "bytes": earlier["bytes"] + stats["bytes_read"],
                "seconds": round(earlier["seconds"] + stats["seconds"], 1),
            }
            if finished:
                total["at"] = now
                ledger.first_scan = total
                ledger.partial_scan = None
            else:
                ledger.partial_scan = total
            ledger.dirty = True

    for key, entry in ledger.files.items():
        if key not in present and not entry.get("gone"):
            entry["gone"] = True
            ledger.dirty = True
    ledger.newest_mtime = min(newest, now)
    ledger.recent = recent
    if ledger.days_pending and finished:
        fill_today(ledger, root, now)
    return stats


def fill_today(ledger, root, now):
    """Work out today's totals once, for a ledger written before "days" existed.

    Reads again, from the top and only as far as the ledger has already read,
    the transcripts that changed since local midnight. Counts each message
    stamped today once, at its largest usage. All time totals are not touched.
    """
    start, end, label = day_bounds(now)
    best = {}
    for key, path, size, mtime in walk_transcripts(root):
        if mtime < start:
            continue
        left = int((ledger.files.get(key) or {}).get("offset") or 0)
        if left <= 0:
            continue
        try:
            with open(path, "rb", buffering=1 << 20) as handle:
                for raw in handle:
                    left -= len(raw)
                    if left < 0:
                        break
                    timestamp, usage, _ = parse_line(raw)
                    if usage is None or timestamp is None or not start <= timestamp < end:
                        continue
                    message = message_key(usage[0], usage[1])
                    total = min(usage[2], MAX_MESSAGE_TOKENS)
                    if total > best.get(message, 0):
                        best[message] = total
        except OSError:
            continue
    ledger.days[label] = [sum(best.values()), len(best)]
    ledger.days_pending = False
    ledger.dirty = True


# --------------------------------------------------------------------------
# The state (Working, Thinking, Waiting, Idle) and the card
# --------------------------------------------------------------------------

def presence_state(newest_mtime, now, working_seconds, idle_seconds):
    """'Working', 'Idle' or None (no card). File modification times only."""
    if not newest_mtime:
        return None
    age = now - newest_mtime
    if age <= working_seconds:
        return "Working"
    if age <= idle_seconds:
        return "Idle"
    return None


def detailed_state(recent, files, now, working_seconds, idle_seconds,
                   thinking_seconds, waiting_seconds):
    """'Working', 'Thinking', 'Waiting', 'Idle' or None (no card).

    recent is (mtime, key) per recently changed transcript; files is the
    ledger's table, whose "tail" letter says how each transcript ends.

    Inside the working window: a transcript that ends on an open tool call
    (or whose ending is not known yet) means Working. One that ends on a
    prompt or a tool result means the model is writing: Thinking once every
    such transcript has been quiet for thinking_seconds, Working before that.
    With nothing in flight: Waiting while the newest session file ends on a
    finished turn and is at most waiting_seconds old, otherwise Idle.
    """
    newest = 0.0
    for mtime, _ in recent:
        if mtime > newest:
            newest = mtime
    if not newest or now - newest > idle_seconds:
        return None
    tool_open = False
    model_quiet = None
    session = None
    for mtime, key in recent:
        if is_session_file(key) and (session is None or mtime > session[0]):
            session = (mtime, key)
        age = now - mtime
        if age > working_seconds:
            continue
        tail = (files.get(key) or {}).get("tail")
        if tail == TAIL_USER:
            if model_quiet is None or age < model_quiet:
                model_quiet = age
        elif tail != TAIL_DONE:
            tool_open = True
    if tool_open:
        return "Working"
    if model_quiet is not None:
        return "Thinking" if model_quiet >= thinking_seconds else "Working"
    if session is not None and now - session[0] <= waiting_seconds:
        if (files.get(session[1]) or {}).get("tail") == TAIL_DONE:
            return "Waiting"
    return "Idle"


def update_streak(streak, state, newest_mtime, idle_seconds):
    """The streak starts at the first activity after the card was last cleared."""
    if state is None:
        return None
    if (streak is None or newest_mtime - streak["seen"] > idle_seconds
            or newest_mtime < streak["start"]):
        return {"start": newest_mtime, "seen": newest_mtime}
    if newest_mtime > streak["seen"]:
        return {"start": streak["start"], "seen": newest_mtime}
    return streak


def live_numbers(ledger, config, now):
    """The numbers behind the optional lines: today's totals and session counts."""
    working_seconds = config["working_seconds"]
    idle_seconds = config["idle_minutes"] * 60.0
    working, opened = set(), set()
    for mtime, key in ledger.recent:
        age = now - mtime
        if age <= idle_seconds:
            opened.add(session_of(key))
            if age <= working_seconds:
                working.add(session_of(key))
    tokens, messages = ledger.day_totals(now)
    return {
        "today_tokens": tokens,
        "today_messages": messages,
        "today_seconds": ledger.clock_seconds_between(day_bounds(now)[0], now),
        "sessions_working": len(working),
        "sessions_open": len(opened),
        "clear_at": ledger.newest_mtime + idle_seconds,
    }


def frame_text(name, tokens, hours_seconds, live):
    """One candidate for the second line of the card, or None if it has nothing to say."""
    if name == "all_time":
        return "%s tokens %s %s all time" % (format_tokens(tokens), DOT, format_hours(hours_seconds))
    if not live:
        return None
    if name == "today" and live["today_tokens"] > 0:
        return "%s tokens %s %s today" % (
            format_tokens(live["today_tokens"]), DOT, format_hours(live["today_seconds"]))
    if name == "messages_today" and live["today_messages"] > 0:
        count = live["today_messages"]
        return "%s message%s today" % (format(count, ","), "" if count == 1 else "s")
    if name == "sessions" and live["sessions_working"] > 0:
        count = live["sessions_working"]
        return "%d session%s active now" % (count, "" if count == 1 else "s")
    return None


def state_line(config, tokens, hours_seconds, live, now):
    """The second line. With "rotate" set it steps through the frames that have
    something to say, one every rotate_seconds, by the clock."""
    lines = []
    for name in config.get("rotate") or ():
        text = frame_text(name, tokens, hours_seconds, live)
        if text:
            lines.append(text)
    if not lines:
        return frame_text("all_time", tokens, hours_seconds, live)
    step = max(float(MIN_UPDATE_SECONDS), float(config.get("rotate_seconds") or 0))
    return lines[int((now or 0.0) // step) % len(lines)]


def _clip(text):
    text = " ".join(str(text).split())
    return text[:TEXT_MAX]


def build_activity(config, state, streak, tokens, hours_seconds, live=None, now=None):
    """The Discord activity object, or None when the card should be cleared.

    Every value comes from the config file or from numbers. Nothing here can
    come from transcript text.
    """
    if state is None:
        return None
    label = _clip(config.get("plan_label") or "")
    details = "%s %s %s" % (label, DOT, state) if label else state
    activity = {"details": _clip(details),
                "state": _clip(state_line(config, tokens, hours_seconds, live, now))}
    kind = ACTIVITY_TYPES.get(config.get("activity_type") or "playing", 0)
    if kind:
        activity["type"] = kind
    shown = STATUS_DISPLAY.get(config.get("status_display") or "")
    if shown is not None:
        activity["status_display_type"] = shown
    for field in ("details_url", "state_url"):
        if config.get(field):
            activity[field] = config[field]
    if streak:
        activity["timestamps"] = {"start": int(streak["start"])}
        if config.get("idle_countdown") and live and state in ("Idle", "Waiting"):
            activity["timestamps"]["end"] = int(live["clear_at"])
    key = state.lower()
    assets = {}
    image = (config.get("state_images") or {}).get(key) or str(config.get("large_image") or "").strip()
    if image:
        assets["large_image"] = image
        text = _clip((config.get("state_texts") or {}).get(key) or config.get("large_text") or "")
        if len(text) >= TEXT_MIN:
            assets["large_text"] = text
        if config.get("large_url"):
            assets["large_url"] = config["large_url"]
    badge = (config.get("state_small_images") or {}).get(key) or config.get("small_image")
    if badge:
        assets["small_image"] = badge
        text = _clip(config.get("small_text") or label)
        if len(text) >= TEXT_MIN:
            assets["small_text"] = text
        if config.get("small_url"):
            assets["small_url"] = config["small_url"]
    if assets:
        activity["assets"] = assets
    if (config.get("party") and live and live["sessions_working"] >= 1
            and live["sessions_open"] >= 2):
        activity["party"] = {"id": PARTY_ID, "size": [
            min(live["sessions_working"], live["sessions_open"]), live["sessions_open"]]}
    if config.get("buttons"):
        activity["buttons"] = [dict(button) for button in config["buttons"]]
    return activity


def activity_payload(activity, pid=None, nonce=None):
    """The exact SET_ACTIVITY command. activity None clears the card."""
    return {
        "cmd": "SET_ACTIVITY",
        "args": {"pid": int(pid if pid is not None else os.getpid()), "activity": activity},
        "nonce": nonce or str(uuid.uuid4()),
    }


def current_presence(ledger, config, now):
    """(state, streak, activity) for the ledger as it stands."""
    idle_seconds = config["idle_minutes"] * 60.0
    if config.get("states") == "detailed":
        state = detailed_state(
            ledger.recent, ledger.files, now, config["working_seconds"], idle_seconds,
            config["thinking_seconds"], config["waiting_minutes"] * 60.0)
    else:
        state = presence_state(ledger.newest_mtime, now, config["working_seconds"], idle_seconds)
    streak = update_streak(ledger.streak, state, ledger.newest_mtime, idle_seconds)
    activity = build_activity(
        config, state, streak, ledger.tokens, ledger.hours_seconds(config["hours_mode"]),
        live=live_numbers(ledger, config, now), now=now)
    return state, streak, activity


# --------------------------------------------------------------------------
# Discord local IPC (named pipe on Windows, unix socket elsewhere)
# --------------------------------------------------------------------------

class IPCError(Exception):
    pass


class ActivityRejected(IPCError):
    pass


IPC_ERRORS = (OSError, IPCError, ValueError, struct.error)
_HEADER = struct.Struct("<II")


def encode_frame(opcode, payload):
    """8 byte header (opcode, length: little endian uint32) then UTF-8 JSON."""
    if isinstance(payload, (bytes, bytearray)):
        body = bytes(payload)
    else:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return _HEADER.pack(opcode, len(body)) + body


def decode_frame(buffer):
    """Decode one frame from the start of buffer.

    Returns (opcode, payload, rest), or None if the buffer does not hold a
    whole frame yet.
    """
    if len(buffer) < _HEADER.size:
        return None
    opcode, length = _HEADER.unpack_from(buffer, 0)
    if length > MAX_FRAME_BYTES:
        raise IPCError("frame too large")
    end = _HEADER.size + length
    if len(buffer) < end:
        return None
    body = bytes(buffer[_HEADER.size:end])
    payload = json.loads(body.decode("utf-8")) if body else None
    return opcode, payload, bytes(buffer[end:])


def ipc_paths(platform=None, environ=None):
    """Every place the Discord desktop app may listen, in the order to try."""
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    if platform.startswith("win"):
        return ["\\\\?\\pipe\\discord-ipc-%d" % index for index in range(10)]
    folders = []
    for name in ("XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP"):
        value = environ.get(name)
        if value and value not in folders:
            folders.append(value)
    if platform == "darwin":
        try:
            value = os.confstr("CS_DARWIN_USER_TEMP_DIR")
            if value and value not in folders:
                folders.append(value)
        except (AttributeError, ValueError, OSError):
            pass
    if "/tmp" not in folders:
        folders.append("/tmp")
    subfolders = [""]
    if platform.startswith("linux"):
        subfolders += ["app/com.discordapp.Discord", "snap.discord"]   # Flatpak, Snap
    paths = []
    for folder in folders:
        for sub in subfolders:
            base = folder.rstrip("/") + "/" + (sub + "/" if sub else "")
            for index in range(10):
                paths.append("%sdiscord-ipc-%d" % (base, index))
    return paths


class _WindowsPipe(object):
    """A client handle on a local named pipe, with reads that can time out."""

    def __init__(self, path):
        import ctypes
        import msvcrt
        from ctypes import wintypes
        self._fd = os.open(path, os.O_RDWR | os.O_BINARY)
        try:
            self._handle = msvcrt.get_osfhandle(self._fd)
            peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
            peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
            peek.restype = wintypes.BOOL
            self._peek = peek
            self._count = wintypes.DWORD
            self._byref = ctypes.byref
            self.available()
        except Exception:
            os.close(self._fd)
            raise

    def available(self):
        waiting = self._count(0)
        if not self._peek(self._handle, None, 0, None, self._byref(waiting), None):
            raise ConnectionError("pipe closed")
        return waiting.value

    def write(self, data):
        view = memoryview(data)
        while len(view):
            view = view[os.write(self._fd, view):]

    def read_exact(self, size, timeout):
        deadline = time.monotonic() + timeout
        chunks = []
        while size:
            waiting = self.available()
            if waiting:
                chunk = os.read(self._fd, min(waiting, size))
                if not chunk:
                    raise ConnectionError("pipe closed")
                chunks.append(chunk)
                size -= len(chunk)
            elif time.monotonic() >= deadline:
                if chunks:
                    raise ConnectionError("truncated read")
                raise TimeoutError("timed out")
            else:
                time.sleep(0.02)
        return b"".join(chunks)

    def close(self):
        try:
            os.close(self._fd)
        except OSError:
            pass


class _UnixSocket(object):
    """A client connection to the local Discord unix domain socket."""

    def __init__(self, path):
        import socket      # local unix domain socket only; never a network address
        self._module = socket
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(3.0)
            connection.connect(path)
        except Exception:
            connection.close()
            raise
        self._connection = connection

    def available(self):
        self._connection.setblocking(False)
        try:
            data = self._connection.recv(1, self._module.MSG_PEEK)
        except (BlockingIOError, InterruptedError):
            return 0
        finally:
            self._connection.setblocking(True)
        if not data:
            raise ConnectionError("socket closed")
        return 1

    def write(self, data):
        self._connection.settimeout(5.0)
        self._connection.sendall(data)

    def read_exact(self, size, timeout):
        deadline = time.monotonic() + timeout
        chunks = []
        while size:
            left = deadline - time.monotonic()
            if left <= 0:
                if chunks:
                    raise ConnectionError("truncated read")
                raise TimeoutError("timed out")
            self._connection.settimeout(left)
            try:
                chunk = self._connection.recv(size)
            except self._module.timeout:
                if chunks:
                    raise ConnectionError("truncated read")
                raise TimeoutError("timed out")
            if not chunk:
                raise ConnectionError("socket closed")
            chunks.append(chunk)
            size -= len(chunk)
        return b"".join(chunks)

    def close(self):
        try:
            self._connection.close()
        except OSError:
            pass


def open_transport(path):
    if os.name == "nt":
        return _WindowsPipe(path)
    return _UnixSocket(path)


def probe_pipe(paths=None):
    """Open and close the first reachable Discord pipe. No handshake is sent.

    Returns its index in the candidate list, or None.
    """
    for index, path in enumerate(ipc_paths() if paths is None else paths):
        try:
            open_transport(path).close()
            return index
        except IPC_ERRORS:
            continue
    return None


class DiscordIPC(object):
    """Just enough of Discord's local RPC to set and clear one activity."""

    def __init__(self, client_id, paths=None):
        self.client_id = str(client_id)
        self.paths = paths
        self.transport = None

    def connect(self):
        failure = None
        for path in (ipc_paths() if self.paths is None else self.paths):
            try:
                transport = open_transport(path)
            except IPC_ERRORS:
                continue
            try:
                self._handshake(transport)
            except IPC_ERRORS as exc:
                transport.close()
                failure = exc
                continue
            self.transport = transport
            return
        if failure is not None:
            raise failure
        raise IPCError("no Discord pipe found (is the Discord desktop app open?)")

    def _read(self, transport, timeout):
        opcode, length = _HEADER.unpack(transport.read_exact(_HEADER.size, timeout))
        if length > MAX_FRAME_BYTES:
            raise IPCError("frame too large")
        try:
            body = transport.read_exact(length, max(timeout, 2.0)) if length else b""
        except TimeoutError:
            raise IPCError("truncated frame from Discord")
        return opcode, body

    def _handle(self, transport, opcode, body):
        """Answer pings, surface closes. Returns the JSON payload of a FRAME."""
        if opcode == OP_PING:
            transport.write(encode_frame(OP_PONG, body))
            return None
        if opcode == OP_CLOSE:
            code, message = "?", ""
            try:
                data = json.loads(body.decode("utf-8"))
                code, message = data.get("code", "?"), str(data.get("message", ""))[:120]
            except (ValueError, AttributeError):
                pass
            raise IPCError("Discord closed the connection (code %s) %s" % (code, message))
        if opcode == OP_FRAME and body:
            data = json.loads(body.decode("utf-8"))
            return data if isinstance(data, dict) else None
        return None

    def _handshake(self, transport):
        transport.write(encode_frame(OP_HANDSHAKE, {"v": 1, "client_id": self.client_id}))
        deadline = time.monotonic() + 5.0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise IPCError("no READY from Discord")
            opcode, body = self._read(transport, left)
            data = self._handle(transport, opcode, body)
            if data is None:
                continue
            if data.get("evt") == "READY":
                return
            if data.get("evt") == "ERROR":
                detail = data.get("data") or {}
                raise IPCError("Discord refused the handshake (code %s) %s" % (
                    detail.get("code", "?"), str(detail.get("message", ""))[:120]))

    def set_activity(self, activity, pid=None):
        """Send SET_ACTIVITY (None clears). True once Discord confirmed it."""
        if self.transport is None:
            raise IPCError("not connected")
        payload = activity_payload(activity, pid=pid)
        self.transport.write(encode_frame(OP_FRAME, payload))
        deadline = time.monotonic() + 3.0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            try:
                opcode, body = self._read(self.transport, left)
            except TimeoutError:
                return False
            data = self._handle(self.transport, opcode, body)
            if data is None or data.get("nonce") != payload["nonce"]:
                continue
            if data.get("evt") == "ERROR":
                detail = data.get("data") or {}
                raise ActivityRejected("(code %s) %s" % (
                    detail.get("code", "?"), str(detail.get("message", ""))[:160]))
            return True

    def poll(self):
        """Handle anything Discord sent on its own (ping, close)."""
        if self.transport is None:
            return
        while self.transport.available():
            opcode, body = self._read(self.transport, 2.0)
            self._handle(self.transport, opcode, body)

    def close(self):
        if self.transport is not None:
            self.transport.close()
            self.transport = None


# --------------------------------------------------------------------------
# Single instance lock (pid file with a stale pid check)
# --------------------------------------------------------------------------

def _windows_process(pid):
    """(is running, creation time as epoch seconds or None) for a Windows pid."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, pid)    # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5, None        # access denied: exists, not ours
    try:
        code = wintypes.DWORD(0)
        running = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        created = None
        times = [wintypes.FILETIME() for _ in range(4)]
        if kernel32.GetProcessTimes(handle, *[ctypes.byref(item) for item in times]):
            ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            created = ticks / 1e7 - 11644473600.0
        return running, created
    finally:
        kernel32.CloseHandle(handle)


def own_start_time():
    if os.name == "nt":
        try:
            created = _windows_process(os.getpid())[1]
            if created:
                return created
        except (OSError, AttributeError):
            pass
    return time.time()


def read_lock(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            info = json.load(handle)
        if isinstance(info, dict) and isinstance(info.get("pid"), int):
            return info
    except (OSError, ValueError):
        pass
    return None


def lock_is_live(info, path):
    """True only if the lock names a running copy of this daemon."""
    if not info:
        return False
    pid = info["pid"]
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    started = info.get("started")
    if os.name == "nt":
        try:
            running, created = _windows_process(pid)
        except (OSError, AttributeError):
            return False
        if not running or created is None:
            return False
        # A reused pid has a different creation time.
        return not isinstance(started, (int, float)) or abs(created - started) <= 5.0
    try:
        os.kill(pid, 0)          # POSIX only: signal 0 tests for existence
    except (ProcessLookupError, PermissionError):
        return False
    except OSError:
        return False
    try:
        return time.time() - os.path.getmtime(path) <= LOCK_STALE_SECONDS
    except OSError:
        return False


def _write_lock(path, flags):
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"pid": os.getpid(), "started": own_start_time()}, handle)


def acquire_lock(path):
    """(True, our pid) or (False, pid of the running copy)."""
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, mode=0o700, exist_ok=True)
    for _ in range(3):
        try:
            _write_lock(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            return True, os.getpid()
        except FileExistsError:
            info = read_lock(path)
            if lock_is_live(info, path):
                return False, info["pid"]
            try:
                os.remove(path)      # stale: its process is gone or the pid was reused
            except OSError:
                time.sleep(0.1)
    return False, None


def heartbeat_lock(path):
    """Refresh our lock. False if another copy has taken it over."""
    info = read_lock(path)
    if info is None:
        try:
            _write_lock(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY)
        except OSError:
            pass
        return True
    if info["pid"] != os.getpid():
        return False
    try:
        os.utime(path, None)
    except OSError:
        pass
    return True


def release_lock(path):
    info = read_lock(path)
    if info and info["pid"] == os.getpid():
        try:
            os.remove(path)
        except OSError:
            pass


# --------------------------------------------------------------------------
# Log (small, size capped) and config
# --------------------------------------------------------------------------

class Log(object):
    """Appends short event lines. Never given transcript text or paths."""

    def __init__(self, path, echo=False):
        self.path = path
        self.echo = echo

    def __call__(self, message):
        line = "%s %s" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), message)
        if self.echo and sys.stdout is not None:
            try:
                print(line)
                sys.stdout.flush()
            except (OSError, ValueError):
                pass
        try:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
            if os.path.getsize(self.path) > LOG_MAX_BYTES:
                with open(self.path, "rb") as handle:
                    handle.seek(-(LOG_MAX_BYTES // 2), os.SEEK_END)
                    tail = handle.read()
                tail = tail[tail.find(b"\n") + 1:]
                with open(self.path, "wb") as handle:
                    handle.write(tail)
        except OSError:
            pass


def describe_error(exc):
    """A log safe description: our own messages, or just the error class and code."""
    if isinstance(exc, IPCError):
        return "%s" % exc
    if isinstance(exc, OSError):
        return "%s errno=%s winerror=%s" % (
            type(exc).__name__, exc.errno, getattr(exc, "winerror", None))
    return type(exc).__name__


class ConfigError(Exception):
    pass


def clean_image(value):
    """An image for the card: an uploaded asset key, or an https address.

    Returns "" when the value cannot be used. Asset keys are lower case on
    Discord's side, so a key is lowered here; an address is kept as written.
    """
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or len(value) > IMAGE_MAX or any(char.isspace() for char in value):
        return ""
    if "://" in value:
        return value if value.startswith("https://") and len(value) > len("https://") else ""
    return value.lower()


def clean_link(value, limit):
    """An http or https address no longer than limit, or ""."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if len(value) > limit or any(char.isspace() for char in value):
        return ""
    for scheme in ("https://", "http://"):
        if value.startswith(scheme) and len(value) > len(scheme):
            return value
    return ""


def _clean_optional(config, data, warn):
    """Check the optional keys. A bad value is dropped and named in a warning;
    it never stops the card."""
    def number(key, floor):
        value = data.get(key)
        if value is None:
            return
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            warn("%s must be a number" % key)
            return
        config[key] = max(float(floor), float(value))

    states = data.get("states")
    if states is not None:
        if states in ("basic", "detailed"):
            config["states"] = states
        else:
            warn('states must be "basic" or "detailed"')
    number("thinking_seconds", 0)
    number("waiting_minutes", 0)
    number("rotate_seconds", MIN_UPDATE_SECONDS)
    config["rotate_seconds"] = max(config["rotate_seconds"], config["update_seconds"])

    for key in ("large_image", "small_image"):
        value = data.get(key)
        if value in (None, ""):
            continue
        config[key] = clean_image(value)
        if not config[key]:
            warn("%s is not an asset key or an https address" % key)
    for key in ("state_images", "state_small_images", "state_texts"):
        table = data.get(key)
        cleaned = {}
        if table is None:
            pass
        elif not isinstance(table, dict):
            warn("%s must be an object" % key)
        else:
            for name, value in table.items():
                if name not in STATE_KEYS:
                    warn("%s has a state that does not exist (use %s)" % (key, ", ".join(STATE_KEYS)))
                elif value in (None, ""):
                    continue
                elif key == "state_texts":
                    if isinstance(value, str) and len(_clip(value)) >= TEXT_MIN:
                        cleaned[name] = _clip(value)
                    else:
                        warn("%s.%s must be text of 2 to 128 characters" % (key, name))
                elif clean_image(value):
                    cleaned[name] = clean_image(value)
                else:
                    warn("%s.%s is not an asset key or an https address" % (key, name))
        config[key] = cleaned
    value = data.get("small_text")
    if value is not None:
        config["small_text"] = _clip(value) if isinstance(value, str) else ""
        if value != "" and len(config["small_text"]) < TEXT_MIN:
            config["small_text"] = ""
            warn("small_text must be text of 2 to 128 characters")
    for key in ("large_url", "small_url", "details_url", "state_url"):
        value = data.get(key)
        if value in (None, ""):
            continue
        config[key] = clean_link(value, URL_MAX)
        if not config[key]:
            warn("%s must be an http or https address of at most %d characters" % (key, URL_MAX))

    frames = data.get("rotate")
    if frames is not None:
        config["rotate"] = []
        if not isinstance(frames, list):
            warn("rotate must be a list")
        else:
            for name in frames:
                if name in ROTATE_FRAMES:
                    if name not in config["rotate"]:
                        config["rotate"].append(name)
                else:
                    warn("rotate has a line that does not exist (use %s)" % ", ".join(ROTATE_FRAMES))

    buttons = data.get("buttons")
    if buttons is not None:
        config["buttons"] = []
        if not isinstance(buttons, list):
            warn("buttons must be a list")
        else:
            for item in buttons:
                label = _clip(item.get("label") or "")[:BUTTON_LABEL_MAX] if isinstance(item, dict) else ""
                url = clean_link(item.get("url"), BUTTON_URL_MAX) if isinstance(item, dict) else ""
                if not label or not url:
                    warn("a button needs a label and an http or https url")
                elif len(config["buttons"]) >= MAX_BUTTONS:
                    warn("only the first %d buttons are used" % MAX_BUTTONS)
                else:
                    config["buttons"].append({"label": label, "url": url})

    for key in ("party", "idle_countdown"):
        value = data.get(key)
        if value is None:
            continue
        if isinstance(value, bool):
            config[key] = value
        else:
            warn("%s must be true or false" % key)
    kind = data.get("activity_type")
    if kind is not None:
        if kind in ACTIVITY_TYPES:
            config["activity_type"] = kind
        else:
            warn("activity_type must be one of %s" % ", ".join(sorted(ACTIVITY_TYPES)))
    shown = data.get("status_display")
    if shown not in (None, ""):
        if shown in STATUS_DISPLAY:
            config["status_display"] = shown
        else:
            warn("status_display must be one of %s" % ", ".join(sorted(STATUS_DISPLAY)))


def starter_config(plan="", client_id=""):
    """The config that "init" writes: a moving card that works as it is.

    plan is the text before the dot on the first line, for example "Max 20x".
    A plan that names 20x or 5x gets the matching badge; any other plan, or
    none, gets the plain one.
    """
    plan = _clip(plan or "")
    words = "".join(char if char.isalnum() else " " for char in plan.lower()).split()
    badge = GENERIC_BADGE
    for mark, name in PLAN_BADGES:
        if mark in words:
            badge = name
            break
    config = {
        "client_id": str(client_id or SHARED_CLIENT_ID),
        "plan_label": plan,
        "states": "detailed",
        "state_images": {},
        "state_texts": {},
        "small_image": ART_BASE + badge,
        "small_text": "" if plan else "Claude Code",
        "rotate": list(ROTATE_FRAMES),
        "rotate_seconds": 30,
    }
    for state in STATE_KEYS:
        config["state_images"][state] = "%sclaude_%s.gif" % (ART_BASE, state)
    for state, text in STARTER_TEXTS:
        config["state_texts"][state] = text
    return config


def starter_text(plan="", client_id=""):
    """The starter config as the exact text of a config.json file."""
    return json.dumps(starter_config(plan, client_id), indent=2) + "\n"


def load_config(path):
    """Defaults merged with config.json. Raises ConfigError with a one line reason.

    Only the original keys can raise. A bad optional key is dropped and
    listed in config["warnings"] (key names only), so it cannot stop the card.
    """
    config = dict(DEFAULT_CONFIG)
    for key, value in DEFAULT_CONFIG.items():
        if isinstance(value, (dict, list)):
            config[key] = type(value)(value)
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        raise ConfigError("config.json could not be read as JSON")
    if not isinstance(data, dict):
        raise ConfigError("config.json must hold one JSON object")
    for key in ("client_id", "plan_label", "working_seconds", "idle_minutes", "update_seconds",
                "hours_mode", "large_text"):
        if data.get(key) is not None:
            config[key] = data[key]
    client_id = config["client_id"]
    if isinstance(client_id, bool):
        client_id = ""
    client_id = str(client_id).strip()
    config["client_id"] = client_id if client_id.isdigit() else ""
    config["client_id_invalid"] = bool(client_id) and not client_id.isdigit()
    for key in ("plan_label", "large_text"):
        config[key] = str(config[key] or "")
    try:
        config["working_seconds"] = max(1.0, float(config["working_seconds"]))
        config["idle_minutes"] = max(config["working_seconds"] / 60.0, float(config["idle_minutes"]))
        config["update_seconds"] = max(float(MIN_UPDATE_SECONDS), float(config["update_seconds"]))
    except (TypeError, ValueError):
        raise ConfigError("working_seconds, idle_minutes and update_seconds must be numbers")
    if config["hours_mode"] not in ("clock", "per_file"):
        raise ConfigError('hours_mode must be "clock" or "per_file"')
    warnings = []
    _clean_optional(config, data, lambda text: warnings.append(text) if text not in warnings else None)
    config["warnings"] = warnings
    return config


# --------------------------------------------------------------------------
# The daemon
# --------------------------------------------------------------------------

_UNSET = object()


def recent_window(config):
    """How far back a scan must remember changed files for this config."""
    return max(RECENT_SECONDS, config["idle_minutes"] * 60.0, config["working_seconds"])


class Daemon(object):
    """One tick: scan, work out the card, keep Discord in step with it."""

    def __init__(self, config, paths, log, root=None, pipe_paths=None,
                 clock=time.time, monotonic=time.monotonic):
        self.config = config
        self.paths = paths
        self.log = log
        self.root = projects_dir() if root is None else root
        self.pipe_paths = pipe_paths
        self.clock = clock
        self.monotonic = monotonic
        self.update_seconds = config["update_seconds"]
        self.config_stamp = self._config_stamp()
        self.ledger = load_ledger(paths.state, log)
        self.ipc = None
        self.state = _UNSET
        self.desired = None
        self.have_desired = False
        self.sent = _UNSET
        self.last_send = float("-inf")
        self.next_scan = float("-inf")
        self.next_connect = float("-inf")
        self.last_save = monotonic()
        self.last_note = None

    def save(self):
        if not save_ledger(self.ledger, self.paths.state):
            self._note("state file is busy; will retry")
        self.last_save = self.monotonic()

    def _note(self, message):
        if message != self.last_note:
            self.last_note = message
            self.log(message)

    def _config_stamp(self):
        try:
            info = os.stat(self.paths.config)
            return (info.st_mtime_ns, info.st_size)
        except OSError:
            return None

    def _reload_config(self):
        """Pick up an edited config.json without a restart. A file that cannot
        be used is skipped, and the card carries on with the last good one."""
        stamp = self._config_stamp()
        if stamp == self.config_stamp:
            return
        self.config_stamp = stamp
        try:
            config = load_config(self.paths.config)
        except ConfigError as exc:
            self.log("config.json changed but was not loaded: %s" % exc)
            return
        if not config["client_id"]:
            self.log("config.json changed but was not loaded: client_id is not set")
            return
        if config["client_id"] != self.config["client_id"]:
            self._drop()                    # another application: connect again
        self.config = config
        self.update_seconds = config["update_seconds"]
        self.log("config.json loaded again")
        for warning in config["warnings"]:
            self.log("config: %s" % warning)

    def tick(self):
        if self.monotonic() >= self.next_scan:
            try:
                self._refresh()
            finally:
                self.next_scan = self.monotonic() + self.update_seconds
        if self.ledger.dirty and self.monotonic() - self.last_save >= SAVE_EVERY_SECONDS:
            self.save()
        self._sync_discord()

    def _refresh(self):
        now = self.clock()
        self._reload_config()
        first = self.ledger.first_scan is None
        stats = scan(self.ledger, self.root, now=now, checkpoint=self.save,
                     recent_seconds=recent_window(self.config))
        if first and self.ledger.first_scan is not None:
            done = self.ledger.first_scan
            self.log("first full scan: %d files, %.2f GB, %.1f s" % (
                done["files"], done["bytes"] / 1e9, done["seconds"]))
            self.save()
        if stats["errors"]:
            self._note("%d transcript files could not be read this pass" % stats["errors"])
        state, streak, activity = current_presence(self.ledger, self.config, now)
        if streak != self.ledger.streak:
            self.ledger.streak = streak
            self.ledger.dirty = True
        self.desired = activity
        self.have_desired = True
        # Thinking comes and goes every few seconds; the log keeps it as Working.
        logged = "Working" if state == "Thinking" else state
        if logged != self.state:
            self.state = logged
            self.log("state: %s" % (logged or "none (card cleared)"))

    def _drop(self):
        if self.ipc is not None:
            self.ipc.close()
            self.ipc = None

    def _sync_discord(self):
        mono = self.monotonic()
        if self.ipc is None:
            if not self.have_desired or self.desired is None or mono < self.next_connect:
                return
            ipc = DiscordIPC(self.config["client_id"], self.pipe_paths)
            try:
                ipc.connect()
            except IPC_ERRORS as exc:
                self.next_connect = mono + CONNECT_RETRY_SECONDS
                self._note("Discord not reachable: %s" % describe_error(exc))
                return
            self.ipc = ipc
            self.sent = _UNSET
            self.last_note = None
            self.log("connected to Discord")
        try:
            self.ipc.poll()
            if (self.have_desired and self.desired != self.sent
                    and mono - self.last_send >= self.update_seconds):
                if self.desired is None and self.sent is _UNSET:
                    self.sent = None        # nothing shown yet, nothing to clear
                else:
                    try:
                        self.ipc.set_activity(self.desired)
                    except ActivityRejected as exc:
                        self._note("Discord rejected the activity %s" % exc)
                    self.sent = self.desired
                    self.last_send = mono
        except IPC_ERRORS as exc:
            self._drop()
            self.next_connect = mono + CONNECT_RETRY_SECONDS
            self.log("Discord connection lost: %s" % describe_error(exc))

    def shutdown(self):
        if self.ipc is not None:
            try:
                self.ipc.set_activity(None)
            except IPC_ERRORS:
                pass
            self._drop()
        if self.ledger.dirty:
            self.save()


def _sleep(seconds, stop):
    deadline = time.monotonic() + seconds
    while not stop["flag"] and time.monotonic() < deadline:
        time.sleep(0.2)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def _say(text=""):
    if sys.stdout is None:
        return
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"))


def _progress_printer():
    """Progress on stderr when a person is watching. Counts only."""
    if sys.stderr is None or not sys.stderr.isatty():
        return None
    last = {"at": 0.0}

    def report(done, total, bytes_read):
        tick = time.time()
        if tick - last["at"] >= 5.0 or done == total:
            last["at"] = tick
            sys.stderr.write("  read %d of %d files, %.2f GB\n" % (done, total, bytes_read / 1e9))
            sys.stderr.flush()
    return report


def _load_config_or_exit(paths):
    try:
        return load_config(paths.config)
    except ConfigError as exc:
        _say("%s (%s). See README.md next to presence.py." % (exc, paths.config))
        raise SystemExit(2)


def _scan_and_save(paths, announce=True, recent_seconds=RECENT_SECONDS):
    ledger = load_ledger(paths.state)
    if announce and ledger.first_scan is None and sys.stderr is not None:
        sys.stderr.write("first full scan of the transcripts folder, this can take a few minutes\n")
        sys.stderr.flush()
    try:
        stats = scan(ledger, projects_dir(),
                     checkpoint=lambda: save_ledger(ledger, paths.state),
                     progress=_progress_printer(), recent_seconds=recent_seconds)
    finally:
        if ledger.dirty:      # also after Ctrl+C: keep what was finished
            save_ledger(ledger, paths.state)
    return ledger, stats


def _totals_lines(ledger, config):
    present, gone = ledger.file_counts()
    clock, per_file = ledger.clock_seconds(), ledger.per_file_seconds()
    on_card = "clock" if config["hours_mode"] == "clock" else "per file"
    return [
        "tokens, all time:       %s  (%s)" % (format(ledger.tokens, ","), format_tokens(ledger.tokens)),
        "messages counted:       %s" % format(len(ledger.seen), ","),
        "active hours, clock:    %.2f  (%s)" % (clock / 3600.0, format_hours(clock)),
        "active hours, per file: %.2f  (%s)" % (per_file / 3600.0, format_hours(per_file)),
        "hours shown on card:    %s" % on_card,
        "transcript files:       %d on disk, %d gone (totals kept), %d in ledger" % (
            present, gone, present + gone),
    ]


def cmd_init(args):
    """Write a first config.json. An existing one is never changed."""
    paths = Paths()
    client_id = str(getattr(args, "client_id", None) or "").strip()
    if client_id and not client_id.isdigit():
        _say("--client-id must be a Discord application id (digits only). Nothing was written.")
        return 2
    text = starter_text(getattr(args, "plan", None) or "", client_id)
    os.makedirs(paths.home, mode=0o700, exist_ok=True)     # for this user only, where that means something
    try:
        # O_EXCL: if the file is there, this fails instead of replacing it.
        descriptor = os.open(paths.config, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        _say("%s is already there. It was left exactly as it is." % paths.config)
        _say("To change the plan label or the badge, edit that file (see README.md).")
        return 0
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    _say("Wrote %s" % paths.config)
    _say("Next, with the Discord desktop app open:  python presence.py run")
    _say("To see what it would send without touching Discord:  python presence.py preview")
    return 0


def cmd_scan(args):
    paths = Paths()
    config = _load_config_or_exit(paths)
    ledger, stats = _scan_and_save(paths)
    kind = "first full scan" if stats["first"] else "incremental scan"
    _say("%s: %d files on disk, %d read, %.3f GB read in %.2f s" % (
        kind, stats["files_seen"], stats["files_read"], stats["bytes_read"] / 1e9,
        stats["seconds"]))
    if stats["errors"]:
        _say("files that could not be read: %d (they are retried next scan)" % stats["errors"])
    for line in _totals_lines(ledger, config):
        _say(line)
    return 0


def _optional_lines(config):
    """Which optional parts of the card are switched on. Names and counts only."""
    pictures = sorted(config["state_images"])
    badges = sorted(config["state_small_images"])
    lines = [
        "states:                 %s" % ("Working, Thinking, Waiting, Idle" if config["states"] == "detailed"
                                        else "Working, Idle"),
        "large image:            %s" % (
            ("one per state (%s)" % ", ".join(pictures)) if pictures
            else "one for every state" if config["large_image"] else "the application icon"),
        "small badge:            %s" % (
            ("one per state (%s)" % ", ".join(badges)) if badges
            else "on" if config["small_image"] else "off"),
        "second line:            %s" % (
            ("rotates every %g s: %s" % (config["rotate_seconds"], ", ".join(config["rotate"])))
            if len(config["rotate"]) > 1 else (config["rotate"][0] if config["rotate"] else "all_time")),
        "buttons:                %d" % len(config["buttons"]),
        "session count (party):  %s" % ("on" if config["party"] else "off"),
        "countdown while idle:   %s" % ("on" if config["idle_countdown"] else "off"),
    ]
    for warning in config["warnings"]:
        lines.append("config warning:         %s" % warning)
    return lines


def cmd_status(args):
    paths = Paths()
    config = _load_config_or_exit(paths)
    ledger, stats = _scan_and_save(paths, recent_seconds=recent_window(config))
    now = time.time()
    state, streak, _ = current_presence(ledger, config, now)
    for line in _totals_lines(ledger, config):
        _say(line)
    live = live_numbers(ledger, config, now)
    _say("today so far:           %s tokens, %s messages, %s active" % (
        format(live["today_tokens"], ","), format(live["today_messages"], ","),
        format_hours(live["today_seconds"])))
    _say("sessions:               %d active now, %d inside the idle window" % (
        live["sessions_working"], live["sessions_open"]))
    if ledger.first_scan:
        done = ledger.first_scan
        _say("first full scan:        %d files, %.2f GB, %.1f s, on %s" % (
            done["files"], done["bytes"] / 1e9, done["seconds"],
            time.strftime("%Y-%m-%d", time.localtime(done.get("at", ledger.created)))))
    _say("ledger started:         %s" % time.strftime("%Y-%m-%d", time.localtime(ledger.created)))
    if state is None:
        _say("state right now:        none (no card)")
    else:
        _say("state right now:        %s (last activity %d s ago, streak %d min)" % (
            state, max(0, int(now - ledger.newest_mtime)),
            int((now - streak["start"]) // 60) if streak else 0))
    holder = read_lock(paths.lock)
    if lock_is_live(holder, paths.lock):
        _say("daemon:                 running (pid %d)" % holder["pid"])
    else:
        _say("daemon:                 not running")
    if config["client_id"]:
        _say("client_id:              set")
    elif config.get("client_id_invalid"):
        _say("client_id:              not a Discord application id (digits only)")
    else:
        _say("client_id:              not set (run: python presence.py init)")
    index = probe_pipe()
    if index is None:
        _say("Discord pipe:           could not be opened (is the Discord desktop app running?)")
    else:
        _say("Discord pipe:           opened (candidate %d), no handshake sent" % index)
    for line in _optional_lines(config):
        _say(line)
    return 0


def cmd_preview(args):
    paths = Paths()
    config = _load_config_or_exit(paths)
    ledger, stats = _scan_and_save(paths, recent_seconds=recent_window(config))
    state, streak, activity = current_presence(ledger, config, time.time())
    if activity is None and sys.stderr is not None:
        sys.stderr.write("state is none (no transcript activity in the last %g minutes): "
                         "this payload clears the card\n" % config["idle_minutes"])
    # On a console show the real characters. When piped, stay pure ASCII
    # (the middle dot prints as \u00b7) so no code page can garble it.
    piped = sys.stdout is None or not sys.stdout.isatty()
    _say(json.dumps(activity_payload(activity), indent=2, ensure_ascii=piped))
    return 0


def cmd_run(args):
    paths = Paths()
    config = _load_config_or_exit(paths)
    if not config["client_id"]:
        reason = "is not a Discord application id" if config.get("client_id_invalid") else "is not set"
        _say("client_id %s in %s. Run \"python presence.py init\" first (see README.md next to presence.py)."
             % (reason, paths.config))
        return 2
    os.makedirs(paths.home, mode=0o700, exist_ok=True)
    acquired, holder = acquire_lock(paths.lock)
    if not acquired:
        _say("already running (pid %s). Nothing started." % holder)
        return 1
    log = Log(paths.log, echo=True)
    stop = {"flag": False}

    def request_stop(signum, frame):
        stop["flag"] = True

    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), request_stop)
            except (OSError, ValueError):
                pass
    daemon = None
    try:
        log("started (pid %d, version %s)" % (os.getpid(), __version__))
        for warning in config["warnings"]:
            log("config: %s" % warning)
        daemon = Daemon(config, paths, log)
        next_heartbeat = 0.0
        while not stop["flag"]:
            try:
                daemon.tick()
            except Exception as exc:       # never crash the loop
                trace = sys.exc_info()[2]
                while trace.tb_next is not None:
                    trace = trace.tb_next
                daemon._note("error in loop: %s at line %d" % (type(exc).__name__, trace.tb_lineno))
            if time.monotonic() >= next_heartbeat:
                if not heartbeat_lock(paths.lock):
                    log("another copy holds the lock; stopping this one")
                    break
                next_heartbeat = time.monotonic() + HEARTBEAT_SECONDS
            _sleep(1.0, stop)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if daemon is not None:
                daemon.shutdown()
        finally:
            release_lock(paths.lock)
            log("stopped")
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (OSError, ValueError):
                pass
    parser = argparse.ArgumentParser(
        prog="presence.py",
        description="Claude Code Discord Rich Presence. Local only. See README.md.")
    commands = parser.add_subparsers(dest="command")
    setup = commands.add_parser("init", help="write a first config.json; an existing one is never changed")
    setup.add_argument("--plan", default="", help='text before the dot on the first line, for example "Max 20x"')
    setup.add_argument("--client-id", dest="client_id", default="",
                       help="your own Discord application id, in place of the shared one")
    commands.add_parser("run", help="run in the foreground and keep the Discord card up to date")
    commands.add_parser("status", help="print totals, current state and whether Discord is reachable")
    commands.add_parser("scan", help="update the ledger from the transcripts and exit")
    commands.add_parser("preview", help="print the payload that would be sent now; Discord is not touched")
    args = parser.parse_args(argv)
    handlers = {"init": cmd_init, "run": cmd_run, "status": cmd_status, "scan": cmd_scan,
                "preview": cmd_preview}
    if args.command not in handlers:
        parser.print_help()
        return 2
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
