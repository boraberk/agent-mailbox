r"""wake_pause.py: keep wake_agent.py from waking anyone until a given time, e.g. while a usage limit is reached.

  python tools/wake_pause.py --hours 12 [--box codex]                   (all adapter boxes, or only the named ones)
  python tools/wake_pause.py --until 2030-01-31T09:30+01:00             (a time with its UTC offset)
  python tools/wake_pause.py --clear                                    (end the pause now)
  python tools/wake_pause.py                                            (show it)

Mail keeps arriving and nothing is skipped: the first check after the pause sends one notice for all of it. The pause
ends by itself and lasts at most 14 days. A note that cannot be read or is out of range counts as no pause, so a damaged
file never silences a box for good. A new note replaces the old one. Running watchers notice it at their next check.
Only wake_agent.py looks at it; the Claude Code hook, coord_watch.py and the hourly mail watch do not.
Exit codes: 0 done, 2 bad arguments.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import status

LONGEST = 14 * 86400


def note():
    # Box names start with a letter, so this name cannot belong to a box.
    return Path(status.BOARD) / "wake_agent" / "_pause.json"


def active(box, now=None):
    """The end of the pause for this box as a Unix time, or 0."""
    now = time.time() if now is None else now
    try:
        with note().open("rb") as f:
            data = json.loads(f.read(4096))
        until, boxes = data["until"], data["boxes"]
        if type(until) is not int or not 0 < until - now <= LONGEST:
            return 0
        if boxes is None or type(boxes) is list and box in boxes:
            return until
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return 0


def write(until, boxes, now=None):
    now = time.time() if now is None else now
    if not 0 < until - now <= LONGEST:
        raise ValueError("the end must be in the future, at most 14 days ahead")
    for box in boxes or []:
        if not re.fullmatch("[a-z][a-z0-9_-]{0,39}", box):
            raise ValueError("not an adapter box name")
    path = note()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps({"until": int(until), "boxes": sorted(set(boxes)) if boxes else None}), encoding="ascii")
    status.replace_file(tmp, path)


def show():
    try:
        boxes = json.loads(note().read_bytes())["boxes"]
        until = active(boxes[0] if boxes else "")
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        boxes, until = None, 0
    if not until:
        return "no pause"
    return "paused until %s: %s" % (datetime.fromtimestamp(until).astimezone().isoformat(timespec="minutes"),
                                    ", ".join(map(str, boxes)) if boxes else "all adapter boxes")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--until", help="ISO time with a UTC offset, at most 14 days ahead")
    mode.add_argument("--hours", type=float)
    mode.add_argument("--clear", action="store_true")
    parser.add_argument("--box", action="append", help="only this box; may be repeated")
    a = parser.parse_args(argv)
    if a.box and a.until is None and a.hours is None:
        parser.error("--box needs --until or --hours")
    try:
        if a.clear:
            note().unlink(missing_ok=True)
        elif a.hours is not None:
            write(time.time() + a.hours * 3600, a.box)
        elif a.until is not None:
            end = datetime.fromisoformat(a.until)
            if end.tzinfo is None:
                raise ValueError("the time needs a UTC offset, for example +01:00")
            write(end.astimezone(timezone.utc).timestamp(), a.box)
    except (ValueError, OverflowError) as exc:
        parser.error(str(exc))
    print(show())
    return 0


if __name__ == "__main__":
    sys.exit(main())
