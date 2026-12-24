r"""mail_watch.py: finds mail waiting for sleeping or closed sessions (for a scheduled task inside the agent app).

Why: a session is woken by its own Stop hook (mailbox_wait.py) when mail arrives. If the app pauses an idle
session when memory runs low, or the computer restarts, that hook does not run. Such a session can only be woken
by a message sent from inside the app, not by an outside script. A scheduled task of the Claude desktop app (it
starts with the app and runs a missed run once at start) runs this script and then messages every listed session
from inside the app. coord_watch.py can run the same check every hour (see NOBET in coord_watch.py). No model is
called; it only reads and writes its own state file.

Use:
  python tools/mail_watch.py list                  sessions to wake (one JSON object per line), or "empty"
  python tools/mail_watch.py mark <box> <total>    woken: do not count the first <total> messages of this box again
A list line: {"box", "session" (session id or null), "title", "new", "total"}.
Rule: the box is one of login_notifier.watched_boxes(), its own watcher is not running (for the coordinator's box:
coord_watch.py), it has unread mail that is not filtered (mailbox_wait.is_unnecessary), and nobody was woken for
that mail before.
The session id comes from the board's `id` field, else from tools/status/dispatch/session_ids.json; a box whose
id is unknown is listed with "session": null (it cannot be woken, only reported).
State: tools/status/mailwatch/state.json (box -> number of messages already woken for); log:
tools/status/mailwatch/mail_watch.log.
Test: python -B tools/mail_watch_test.py
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import away                   # noqa: E402  (held mail of teams that are back)
import login_notifier as ln   # noqa: E402  (box list, watcher liveness, real new-mail count)
import status                 # noqa: E402

FOLDER = os.path.join(status.BOARD, "mailwatch")
STATE = os.path.join(FOLDER, "state.json")
LOG = os.path.join(FOLDER, "mail_watch.log")
IDS = os.path.join(status.BOARD, "dispatch", "session_ids.json")


def log(line):
    os.makedirs(FOLDER, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


def session_id(box):
    """the board's id for this box, else session_ids.json, else None (empty or non-string ids do not count)"""
    for e in status.entries():
        if e.get("name") == box and isinstance(e.get("id"), str) and e["id"].strip():
            return e["id"]
    k = ln.read_json(IDS, {}).get(box)
    return k if isinstance(k, str) and k.strip() else None


def list_boxes(live=None):
    live = live or ln.watcher_live
    d = ln.read_json(STATE, {})
    titles = ln.read_json(ln.TITLES, {})
    out = []
    for box in ln.watched_boxes():
        prior = max(d.get(box, 0), ln.mailbox_wait.wake_count(box))
        total, new = ln.real_new(box, prior)
        if not new or live(box):
            continue
        out.append({"box": box, "session": session_id(box), "title": titles.get(box, box),
                    "new": new, "total": total})
    return out


def mark(box, total):
    box = status.canonical_name(box)
    total = int(total)
    with status.mailbox_writer():
        if not 0 <= total <= len(status.inbox_read(box)[0]):
            raise ValueError("count outside mailbox")
        d = ln.read_json(STATE, {})
        d[box] = max(total, d.get(box, 0))
        ln.write_json(STATE, d)


def main(argv):
    if argv[:1] == ["list"]:
        away.release()
        l = list_boxes()
        log("list: " + (", ".join("%s(%d)" % (x["box"], x["new"]) for x in l) or "empty"))
        print("\n".join(json.dumps(x, ensure_ascii=False) for x in l) if l else "empty")
        return 0
    if argv[:1] == ["mark"] and len(argv) == 3:
        try:
            mark(argv[1], argv[2])
        except ValueError:
            print("invalid mailbox count", file=sys.stderr)
            return 1
        log("marked: %s %s" % (argv[1], argv[2]))
        print("marked: %s %s" % (argv[1], argv[2]))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
