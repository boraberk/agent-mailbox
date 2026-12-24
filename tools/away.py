r"""away.py: who is away, so that automatic mail does not pile up for a team or session that cannot read it.

Why: when an assistant has used up its plan limit, or a session is closed for days, reminders written by tools fill its
mailbox. On its return it would work through notices that are long out of date.

  python tools/away.py list                                             who is away, until when, how much mail is held
  python tools/away.py set codex --until 2030-01-31T09:30+01:00 [--reason "weekly limit"]
  python tools/away.py set research --hours 12                          (without --until or --hours: away until `back`)
  python tools/away.py back codex                                       back now; its held mail is delivered at once
  python tools/away.py release                                          deliver held mail of everyone who is back

A name is a team or one mailbox. Teams come from settings.json, with * as a wildcard; none are set by default:
  "teams": {"codex": ["codex", "codex-*"], "gemini": ["gemini", "gemini-*"]}
A team name wins over a mailbox with the same name. The coordinator's box and `user` are never away: warnings must
always arrive.

What `status.py msg` does with mail for a box that is away:
  automatic mail (--auto, or the environment variable AGENT_MAIL_AUTO=1)   refused: exit code 75, nothing is written.
      The tool that sends it tries again later, so only what is still true is sent after the return.
  mail from `user`, from the same team or from the box itself              delivered as usual.
  mail for a box the coordinator covers (dispatch/cover.json)              delivered as usual.
  any other mail                                                           held, exit code 0; delivered unchanged when
      the box is back. --force writes any of these to the box anyway.

usage_watch.py marks a team away by itself when a recorded limit with the same --source name reaches 98 % and its
reset time is known, until that reset. A lower number for that window ends it earlier. After `back` the same window does
not mark the team again. An entry a person made is never changed by this.
An entry ends by itself at its end time. Held mail is then delivered by coord_watch.py (every round), mail_watch.py
(list), or at the latest by the next `status.py msg` or `status.py inbox` for that box.
Only mail is affected. To hold back wake-ups of the Codex and Antigravity adapters, see wake_pause.py.

Files in tools/status/away/: away.json, held/, delivered/ (what was handed over; nothing is deleted), away.log.
Everything is written under the mailbox writer lock. If away.json cannot be read, nobody counts as away and a warning
goes to stderr: a damaged file must not stop the mail. No model and no network is used.
Exit codes: 0 done, 1 state unreadable or not writable, 2 bad arguments. Test: python -B tools/away_test.py
"""
import argparse
from datetime import datetime
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config
import status

FOLDER = Path(status.BOARD) / "away"               # a subfolder: *.json directly in status/ are board entries
STATE, HELD, DELIVERED, LOG = FOLDER / "away.json", FOLDER / "held", FOLDER / "delivered", FOLDER / "away.log"
COVER = Path(status.BOARD) / "dispatch" / "cover.json"
REFUSED = 75                                       # EX_TEMPFAIL: try again later
SAME = 600                                         # reset times this close belong to the same usage window


def log(text):
    try:
        FOLDER.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


def teams():
    """{team: [mailbox patterns]} from settings.json; entries of another form are ignored"""
    data = config.setting("teams", {})
    if not isinstance(data, dict):
        return {}
    return {name: boxes for name, boxes in data.items() if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,29}", name)
            and isinstance(boxes, list) and boxes and all(isinstance(b, str) for b in boxes)}


def never(box):
    return box in ("user", config.coordinator())


def in_team(box, team):
    return not never(box) and any(fnmatchcase(box, pattern) for pattern in teams().get(team, []))


def number(value):
    return type(value) in (int, float) and 0 <= value < 1e11       # also refuses NaN


def load():
    """The state; ValueError or OSError when it cannot be trusted."""
    deadline = time.monotonic() + 1
    while True:
        try:
            data = json.loads(STATE.read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            return {"away": {}, "back": {}, "full": {}}
        except PermissionError:                    # being replaced just now
            if time.monotonic() >= deadline:
                raise
            time.sleep(.02)
        except RecursionError:
            raise ValueError("unexpected content") from None
    if not (isinstance(data, dict) and all(isinstance(data.get(k), dict) for k in ("away", "back", "full"))
            and all(isinstance(e, dict) and number(e.get("until")) and all(isinstance(e.get(k), str) for k in ("by", "reason", "window"))
                    for e in data["away"].values())
            and all(isinstance(w, dict) and all(map(number, w.values())) for k in ("back", "full") for w in data[k].values())):
        raise ValueError("unexpected content")
    return data


def save(data):
    FOLDER.mkdir(parents=True, exist_ok=True)
    status.save(str(STATE), data)


def active(entry, now=None):
    return bool(entry) and (not entry["until"] or entry["until"] > (time.time() if now is None else now))


def absence(box):
    """(key, entry) of what keeps this box away, or (None, None). The key is a team name or "box:<name>"."""
    if never(box):
        return None, None
    try:
        away = load()["away"]
    except (OSError, ValueError) as exc:
        print("warning: %s cannot be read (%s); nobody counts as away" % (STATE, str(exc)[:100]), file=sys.stderr)
        return None, None
    for key in ["box:" + box] + [team for team in teams() if in_team(box, team)]:
        if active(away.get(key)):
            return key, away[key]
    return None, None


def covered(box):
    try:
        return box in json.loads(COVER.read_text(encoding="utf-8"))["boxes"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def decide(box, sender, auto=False):
    """("deliver" | "hold" | "refuse", end of the absence as text) for one message"""
    key, entry = absence(box)
    if not key:
        return "deliver", ""
    if auto:
        return "refuse", ending(entry)
    sender = status.mapped_name(sender) or sender
    if sender in ("user", box) or in_team(sender, key) or covered(box):
        return "deliver", ending(entry)
    return "hold", ending(entry)


def ending(entry):
    if not entry["until"]:
        return "until `back`"
    return "until " + datetime.fromtimestamp(entry["until"]).astimezone().isoformat(timespec="minutes")


def held_path(box):
    return HELD / (box + ".jsonl")


def held():
    """{box: number of held messages}"""
    out = {}
    for path in sorted(HELD.glob("*.jsonl")):
        try:
            with open(path, "rb") as f:
                out[path.stem] = sum(1 for line in f if line.strip())
        except OSError:                            # delivered just now
            pass
    return out


def hold(box, record):
    """Keep one message for later. The caller holds the mailbox writer lock."""
    HELD.mkdir(parents=True, exist_ok=True)
    status.append_line(str(held_path(box)), record)
    log("held for %s from %s" % (box, record.get("from")))


def release(boxes=None):
    """Deliver the held mail of every box (or only these) that is back: {box: number}. On an error it stays held."""
    out = {}
    for box in (sorted(path.stem for path in HELD.glob("*.jsonl")) if boxes is None else boxes):
        path = held_path(box)
        if not path.exists() or status.mapped_name(box) is None or absence(box)[0]:
            continue
        try:
            with status.mailbox_writer():
                if not path.exists() or absence(box)[0]:
                    continue
                target = Path(status.inbox_paths(box)[0])
                lines = [line for line in path.read_bytes().splitlines() if line.strip()]
                # A crash between the two steps below must not deliver a message twice.
                present = set(target.read_bytes().splitlines()) if target.exists() else set()
                fresh = [line for line in lines if line not in present]
                if fresh:
                    status.append_bytes(str(target), b"\n".join(fresh) + b"\n")
                DELIVERED.mkdir(parents=True, exist_ok=True)
                status.replace_file(str(path), str(DELIVERED / ("%s.%d.jsonl" % (box, time.time_ns()))))
            out[box] = len(fresh)
            log("delivered %d to %s" % (len(fresh), box))
        except (OSError, ValueError) as exc:
            log("delivery to %s postponed: %s" % (box, str(exc)[:120]))
    return out


def key_of(name):
    """state key for a team or mailbox name; ValueError when there is no such name"""
    if name in teams():
        return name
    box = status.mapped_name(name)
    if box is None or not (os.path.exists(status.inbox_paths(box)[0]) or box in config.mailboxes()):
        raise ValueError("no team or mailbox called %r" % name)
    if never(box):
        raise ValueError("%s is never away" % name)
    return "box:" + box


def set_away(name, until=0, reason="", now=None):
    """until: Unix time, or 0 for no end"""
    now = time.time() if now is None else now
    key = key_of(name)
    if until and not (number(until) and until > now):
        raise ValueError("the end must be in the future")
    with status.mailbox_writer():
        data = load()
        data["away"][key] = {"until": until, "reason": reason, "by": "person", "window": "", "since": now}
        data["back"].pop(key, None)
        save(data)
    log("away: %s %s, %s" % (key, ending(data["away"][key]), reason or "no reason given"))


def set_back(name):
    """End the absence now: (was away, {box: delivered})."""
    key = key_of(name)
    with status.mailbox_writer():
        data = load()
        entry = data["away"].pop(key, None)
        windows = dict(data["full"].get(key, {}))
        if entry and entry["by"] == "usage":
            windows[entry["window"]] = entry["until"]
        if windows:                                # these windows may not mark the team away again
            data["back"][key] = windows
        save(data)
    log("back: " + key)
    return active(entry), release()


def sync(rows, limit, now=None):
    """usage_watch.py: mark teams away from its rows (source, hours, used, resets), or end that; the changes as texts."""
    now = time.time() if now is None else now
    names = teams()
    if not names:
        return []
    changes = []
    with status.mailbox_writer():
        data = load()
        before = json.dumps(data, sort_keys=True)
        data["away"] = {k: e for k, e in data["away"].items() if active(e, now)}
        data["back"] = {k: w for k, w in ((k, {h: t for h, t in w.items() if t > now}) for k, w in data["back"].items()) if w}
        data["full"] = {}
        for team in names:
            mine = {"%g" % r["hours"]: r for r in rows if r["source"] == team}
            full = {h: r["resets"] for h, r in mine.items() if r["used"] is not None and r["used"] >= limit and r["resets"] > now}
            if full:
                data["full"][team] = full
            entry = data["away"].get(team)
            if entry and entry["by"] != "usage":
                continue
            ended = data["back"].get(team, {})
            causes = {h: t for h, t in full.items() if abs(ended.get(h, 0) - t) >= SAME}
            if entry and entry["window"] not in causes:
                seen = mine.get(entry["window"])
                if not seen or seen["used"] is None or seen["used"] >= limit:
                    causes[entry["window"]] = entry["until"]       # nothing newer is known about this window
            if causes:
                window, until = max(causes.items(), key=lambda c: c[1])
                if not entry or entry["window"] != window or abs(entry["until"] - until) >= SAME:
                    data["away"][team] = {"until": until, "reason": "usage limit", "by": "usage", "window": window, "since": now}
                    changes.append("%s is away %s (usage limit)" % (team, ending(data["away"][team])))
            elif entry:
                del data["away"][team]
                changes.append("%s is back" % team)
        if json.dumps(data, sort_keys=True) != before:
            save(data)
    for change in changes:
        log("usage: " + change)
    return changes


def summary():
    """lines for `list` and for the board"""
    try:
        entries = load()["away"]
    except (OSError, ValueError) as exc:
        return ["away.json cannot be read (%s); nobody counts as away" % str(exc)[:100]]
    known = teams()
    lines = ["%s %s (%s)" % (key.removeprefix("box:"), ending(e), e["reason"] or "no reason given")
             for key, e in sorted(entries.items()) if active(e) and (key in known or key.startswith("box:"))]
    waiting = held()
    return lines + (["held mail: " + ", ".join("%s %d" % item for item in waiting.items())] if waiting else [])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("release")
    s = sub.add_parser("set")
    s.add_argument("name")
    end = s.add_mutually_exclusive_group()
    end.add_argument("--until", help="ISO time with a UTC offset")
    end.add_argument("--hours", type=float)
    s.add_argument("--reason", default="")
    sub.add_parser("back").add_argument("name")
    a = parser.parse_args(argv)
    delivered = {}
    try:
        if a.cmd in ("set", "back"):
            try:
                key_of(a.name)
                until = 0
                if a.cmd == "set" and a.hours is not None:
                    until = time.time() + a.hours * 3600
                elif a.cmd == "set" and a.until is not None:
                    moment = datetime.fromisoformat(a.until)
                    if moment.tzinfo is None:
                        raise ValueError("the time needs a UTC offset, for example +01:00")
                    until = moment.timestamp()
                if a.cmd == "set" and (a.hours is not None or a.until is not None) and not (number(until) and until > time.time()):
                    raise ValueError("the end must be in the future")
            except (ValueError, OverflowError) as exc:
                parser.error(str(exc))
        if a.cmd == "set":
            set_away(a.name, until, " ".join(a.reason.split()))
        elif a.cmd == "back":
            was, delivered = set_back(a.name)
            print("%s is back" % a.name if was else "%s was not away" % a.name)
        elif a.cmd == "release":
            delivered = release()
    except (OSError, ValueError) as exc:
        print("away: nothing changed: %s (%s)" % (str(exc)[:200], STATE), file=sys.stderr)
        return 1
    if a.cmd in ("list", "set"):
        print("\n".join(summary()) or "nobody is away")
    elif delivered or a.cmd == "release":
        print("delivered: " + (", ".join("%s %d" % item for item in sorted(delivered.items())) or "nothing"))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())
