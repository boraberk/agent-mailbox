r"""usage_watch.py: warns once when a usage limit (for example a 5-hour or weekly plan window) is nearly used up.

Why: sessions share one plan. If the limit is reached in the middle of a job and there is no handover note, someone else
can continue only by digging through files (RULES.md K14). A session sees the numbers only when it looks.

  python tools/usage_watch.py record --source claude --hours 5 --used 42 --resets 2026-01-14T18:00+01:00
  python tools/usage_watch.py record --source claude --hours 168 --used 91 --resets 2026-01-19T01:00Z
  python tools/usage_watch.py status                 (what is known; changes nothing)
  python tools/usage_watch.py check [--dry-run]      (send the warnings that are due; --dry-run only shows them)

Where the numbers come from:
  - A session that can see its usage writes it with `record` (--hours = length of the window, --used = per cent used).
  - Codex, optional: with "usage_codex_sessions" in settings.json set to the folder with Codex session logs, the newest
    logs are searched for their "rate_limits" numbers. Off by default. Only these numbers are kept, no other text.
At 90 % one early warning per window, at 98 % one stop warning, as mail to the coordinator's box. coord_watch.py runs the
check every two minutes, so the coordinator wakes and passes it on. No model and no network is used.
If settings.json "teams" has a team with the same name as --source, that team also counts as away from 98 % until the
reset, so automatic mail does not pile up for it (away.py). This needs --resets.
A number is ignored when its window has reset, or when it is too old to trust (older than 1.2 window lengths, at most a
day). A warning that could not be written is tried again at the next check.
Files: tools/status/usage/ (records.json, warned.json, usage.log). Test: python -B tools/usage_watch_test.py
"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import away
import config
import status

FOLDER = Path(status.BOARD) / "usage"              # a subfolder: *.json directly in status/ are board entries
RECORDS, WARNED, LOG = FOLDER / "records.json", FOLDER / "warned.json", FOLDER / "usage.log"
EARLY, STOP = 90.0, 98.0
EVERY = 120                                        # seconds between two checks of coord_watch.py
SAME = 600                                         # reset times this close belong to the same window
NEWEST = 30                                        # Codex logs to look at


def name_of(hours):
    return {168: "weekly", 24: "daily"}.get(hours, "%g-hour" % hours)


def load(path):
    data = status.load(str(path))
    return data if isinstance(data, dict) else {}


def save(path, data):
    FOLDER.mkdir(parents=True, exist_ok=True)
    status.save(str(path), data)


def log(text):
    FOLDER.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")


def number(value):
    return type(value) in (int, float) and value == value and abs(value) < 1e15


def moment(value):
    """seconds, milliseconds or ISO text -> seconds; 0 when it cannot be read or has no UTC offset"""
    if number(value):
        return value / 1000 if value > 1e11 else float(value)
    try:
        d = datetime.fromisoformat(value)
        return d.timestamp() if d.tzinfo else 0
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def row(source, hours, used, resets, at, now):
    """used becomes None, with the reason in "note", when the number says nothing about the present"""
    note = ""
    if resets and resets <= now:
        used, note = None, "the window has reset since"
    elif now - at > min(24, 1.2 * hours) * 3600:
        used, note = None, "recorded too long ago"
    return dict(source=source, hours=hours, used=used, resets=resets, at=at, note=note)


def recorded(now):
    out = []
    for r in load(RECORDS).values():
        if (isinstance(r, dict) and isinstance(r.get("source"), str) and all(number(r.get(k)) for k in ("hours", "used", "resets", "at"))
                and r["hours"] > 0):
            out.append(row(r["source"], r["hours"], r["used"], r["resets"], r["at"], now))
    return out


def limits_in(value):
    """the first "rate_limits" object anywhere in one log record"""
    todo = [value]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            if isinstance(x.get("rate_limits"), dict):
                return x["rate_limits"]
            todo += x.values()
        elif isinstance(x, list):
            todo += x
    return None


def codex(now):
    """the newest numbers in the Codex session logs, if the setting names a folder"""
    folder = config.setting("usage_codex_sessions", "")
    if not folder or not isinstance(folder, str):
        return []

    def changed(path):
        try:
            return path.stat().st_mtime
        except OSError:
            return 0

    logs = sorted(Path(os.path.expandvars(os.path.expanduser(folder))).rglob("*.jsonl"), key=changed)[-NEWEST:]
    for path in reversed(logs):
        found = None
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for text in f:
                    if '"rate_limits"' in text:
                        try:
                            limits = limits_in(json.loads(text))
                        except (ValueError, RecursionError):
                            continue
                        if limits and limits.get("limit_id", "codex") == "codex":
                            found = limits
        except OSError:
            continue
        out = []
        for part in ("primary", "secondary"):
            w = found.get(part) if found else None
            if isinstance(w, dict) and number(w.get("used_percent")) and number(w.get("window_minutes")) and w["window_minutes"] > 0:
                out.append(row("codex", w["window_minutes"] / 60, w["used_percent"], moment(w.get("resets_at")), changed(path), now))
        if out:
            return out
    return []


def rows(now=None):
    now = time.time() if now is None else now
    logged = codex(now)
    return logged + [r for r in recorded(now) if not (logged and r["source"] == "codex")]


def describe(r):
    ends = datetime.fromtimestamp(r["resets"]).astimezone().strftime("%Y-%m-%d %H:%M %z") if r["resets"] else "unknown"
    used = "-" if r["used"] is None else "%.0f %%" % r["used"]
    return "%s %s window: %s used, resets %s%s" % (r["source"], name_of(r["hours"]), used, ends,
                                                   " (%s)" % r["note"] if r["note"] else "")


def same_window(old, r, now):
    if not isinstance(old, dict) or not number(old.get("resets")) or not number(old.get("at")):
        return False
    if r["resets"] and old["resets"]:
        return abs(old["resets"] - r["resets"]) < SAME
    return now - old["at"] < r["hours"] * 3600     # no reset time known: at most one per window length


def check(dry_run=False, now=None):
    """Send every warning that is due; returns their texts. Two watchers at once cannot send the same one twice."""
    now = time.time() if now is None else now
    if not RECORDS.exists() and not config.setting("usage_codex_sessions", ""):
        return []
    FOLDER.mkdir(parents=True, exist_ok=True)
    sent, known = [], rows(now)
    with status.file_lock(str(FOLDER / "usage.lock")):
        warned = load(WARNED)
        for r in known:
            if r["used"] is None or r["used"] < EARLY:
                continue
            stop = r["used"] >= STOP
            keys = ["%s|%g|%s" % (r["source"], r["hours"], k) for k in ("stop", "early")]
            if any(same_window(warned.get(k), r, now) for k in (keys[:1] if stop else keys)):
                continue
            text = "%s. %s" % (describe(r), "Start no new work, write the handover note and hand over what cannot wait."
                               if stop else "Start no long job and begin the handover note.")
            sent.append(text)
            if dry_run:
                continue
            me = config.coordinator()
            os.makedirs(status.INBOX, exist_ok=True)
            status.append_record(status.inbox_paths(me)[0], {
                "at": time.strftime("%Y-%m-%d %H:%M:%S"), "from": "usage",
                "text": "USAGE | REQUEST | %s | %s Tell the sessions that use this plan (RULES.md K14)." % (me, text)})
            warned[keys[0 if stop else 1]] = {"resets": r["resets"], "at": now}
            save(WARNED, warned)                   # after the mail: a failure before this line is tried again
            log("warned: " + text)
    if not dry_run:
        try:
            away.sync(known, STOP, now)
        except (OSError, ValueError) as exc:       # the warnings are out; tried again at the next check
            log("teams not marked: %s" % str(exc)[:160])
    return sent


def record(source, hours, used, resets, now=None):
    now = time.time() if now is None else now
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,29}", source):
        raise ValueError("--source: 1 to 30 lowercase letters, digits, - or _")
    if not number(hours) or not 0 < hours <= 24 * 366:
        raise ValueError("--hours: the length of the window, for example 5 or 168")
    if not number(used) or not 0 <= used <= 100:
        raise ValueError("--used: per cent, 0 to 100")
    ends = 0
    if resets:
        ends = moment(resets)
        if not ends:
            raise ValueError("--resets: an ISO time with its UTC offset, for example 2026-01-14T18:00+01:00")
        if not 0 < ends - now <= (hours + 1) * 3600:
            raise ValueError("--resets: must be in the future and within one window length")
    FOLDER.mkdir(parents=True, exist_ok=True)
    with status.file_lock(str(FOLDER / "usage.lock")):
        data = load(RECORDS)
        data["%s|%g" % (source, hours)] = dict(source=source, hours=hours, used=used, resets=ends, at=now)
        save(RECORDS, data)
    return describe(row(source, hours, used, ends, now, now))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("record")
    s.add_argument("--source", required=True)
    s.add_argument("--hours", type=float, required=True)
    s.add_argument("--used", type=float, required=True)
    s.add_argument("--resets", default="")
    sub.add_parser("status")
    sub.add_parser("check").add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "record":
        try:
            print("recorded: " + record(a.source, a.hours, a.used, a.resets))
        except ValueError as e:
            ap.error(str(e))
    elif a.cmd == "status":
        print("\n".join(describe(r) for r in rows()) or "nothing recorded")
    else:
        due = check(a.dry_run)
        print("\n".join(("would warn: " if a.dry_run else "warned: ") + t for t in due) or "no warning due")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())
