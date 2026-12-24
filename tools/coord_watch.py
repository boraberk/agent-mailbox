"""coord_watch.py: light background watcher for the coordinator session.

Why: the Claude desktop app pauses IDLE sessions when memory runs low, and the coordinator, idle between messages,
is the one paused most often; a paused session misses direct messages. A session with background work counts as
working, so the coordinator keeps this running. It also checks the coordinator's own mailbox
(status.py msg <coordinator> ...) and exits when mail arrives, which wakes the coordinator to read it (it then
starts the watcher again).

Wake-up dispatch: a mailbox is only a file, so an idle session does not notice new mail. The watcher also looks at
the other sessions' mailboxes. When a message from one of settings.json "dispatch_senders" (default: "user") or a
room note (id "room:...") lands in one, it adds a line to the dispatch queue and exits, so the coordinator wakes,
runs `coord_watch.py queue` and pokes that session ("read your mailbox"). Messages sessions leave for each other are
not dispatched: the sender already tried a direct message. A box whose session has its own live watcher
(mailbox_wait.py) is skipped: that watcher wakes it.

Use (from the coordinator session, as a background task):
  python tools/coord_watch.py [--box <coordinator box>] [--hours 12] [--every 60]
  python tools/coord_watch.py queue      print waiting dispatches (box, session id, sender, text) and mark them
                                         done; the coordinator then messages each session id
Exit: 0 = mail, a dispatch or a notice waiting (lines MAIL / DISPATCH / MAILWATCH / HEARTBEAT on stdout),
      1 = --hours ran out (just start it again).
Session ids: from the status board (status.py set <name> --id ...); boxes without one fall back to
  status/dispatch/session_ids.json ({"research": "<id>"}). A dispatch with no id is printed with id "-".
Files, in status/dispatch/ (not status/ itself: every *.json there is read as a board entry): state.json
  (messages already seen per mailbox), queue.jsonl (append-only; done lines are counted in queue.done),
  session_ids.json, cover.json (optional: {"boxes": ["lab"]} = boxes whose owner is away; every real new message
  in them is queued for the coordinator; delete the file to stop), mail_watch.on (switch for the hourly mail watch).
Hourly mail watch (only while status/dispatch/mail_watch.on exists): mail_watch.list_boxes(); if a session with a
  known id must be woken, the watcher exits with MAILWATCH. It also checks the heartbeat of the scheduled task
  (mail_watch_task.py) and warns once if it is older than 3 hours.
Log: status/coord_watch.log (every 10 min: free RAM, unread mail, dispatch count, res.py waiters, and the optional
  daily shared-memory quality step from memory_quality.py when that module and its checker are present).
Cost: one file read per minute, a few MB of RAM, no CPU worth claiming.
"""
import os, sys, time, json, argparse, ctypes

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config  # noqa: E402
import status  # noqa: E402
import mailbox_wait  # noqa: E402  (is_live(box): the session has its own Stop-hook watcher)
import mail_watch  # noqa: E402  (hourly check for sleeping sessions)
import away  # noqa: E402  (held mail of teams that are back)
import usage_watch  # noqa: E402  (one mail per usage window that is nearly used up; idle until something is recorded)
try:
    import memory_quality  # noqa: E402  (optional: daily shared-memory quality audit)
except ImportError:
    memory_quality = None

DISPATCH = os.path.join(status.BOARD, "dispatch")      # own folder: *.json in status/ are read as board entries
STATE = os.path.join(DISPATCH, "state.json")
QUEUE = os.path.join(DISPATCH, "queue.jsonl")
QUEUE_DONE = os.path.join(DISPATCH, "queue.done")
IDS = os.path.join(DISPATCH, "session_ids.json")
COVER = os.path.join(DISPATCH, "cover.json")
MAILWATCH_SWITCH = os.path.join(DISPATCH, "mail_watch.on")
LOG = os.path.join(status.BOARD, "coord_watch.log")
MAILWATCH_EVERY = 3600         # seconds between mail watch checks
HEARTBEAT = os.path.join(mail_watch.FOLDER, "task_heartbeat.txt")   # written by mail_watch_task.py
HEARTBEAT_LIMIT = 3 * 3600     # seconds: the hourly task missed three runs, it may be switched off


def log(line):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


def mail_watch_check(state, now=None):
    """Once an hour mail_watch.list_boxes(): the sessions with a known id that must be woken (else [])."""
    now = now or time.time()
    if now - state.get("@mailwatch:last", 0) < MAILWATCH_EVERY:
        return []
    l = mail_watch.list_boxes()
    state["@mailwatch:last"] = now          # set only after list_boxes() worked: a failure is retried next step
    no_id = [x["box"] for x in l if not x.get("session")]
    if no_id:                               # cannot be woken; at least visible in the log
        log("mail watch: boxes with unknown session id, not woken: %s" % ", ".join(no_id))
    return [x for x in l if x.get("session") and x.get("box") != config.coordinator()]


def heartbeat_check(state, now=None):
    """Warning text, once per heartbeat value, when the hourly task's heartbeat is older than 3 hours; else None.
    No heartbeat file at all (the task never ran) -> None."""
    now = now or time.time()
    try:
        with open(HEARTBEAT, encoding="utf-8") as f:
            last = int(f.read().strip())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        last = 0
    if now - last < HEARTBEAT_LIMIT or state.get("@heartbeat:warned") == last:
        return None
    state["@heartbeat:warned"] = last
    age = "for %.1f hours" % ((now - last) / 3600) if last else "(heartbeat unreadable)"
    return ("the hourly mail watch task has not run %s; the scheduled task in the app may be switched off" % age)


def cover_boxes():
    """boxes whose owner is away (cover.json {"boxes": [...]}); every real new message goes to the queue"""
    try:
        with open(COVER, encoding="utf-8") as f:
            return [k for k in json.load(f).get("boxes", []) if isinstance(k, str)]
    except (OSError, ValueError, AttributeError):
        return []


def skipped_boxes():
    """the coordinator's own box, "user", and settings.json "unwatched_boxes" (watched by another tool)"""
    extra = config.setting("unwatched_boxes", []) or []
    return {config.coordinator(), "user"} | {k for k in extra if isinstance(k, str)}


def other_boxes():
    try:
        names = [fn[:-6] for fn in os.listdir(status.INBOX)
                 if fn.endswith(".jsonl") and status.mapped_name(fn[:-6]) == fn[:-6]]
    except OSError:
        return []
    # an old name (settings "old_names") reads the new box: skip it, or mail is dispatched twice
    cover = cover_boxes()
    skip = skipped_boxes()
    return [n for n in names if n in cover or (n not in skip and not n.endswith("-test")
            and n not in status.OLD_NAMES)]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    status.replace_file(tmp, path)


def session_id(box):
    try:
        e = status.load(status.path_of(box))
        if e.get("id"):
            return e["id"]
    except Exception:
        pass
    return load_json(IDS, {}).get(box, "-")


def dispatch_senders():
    s = config.setting("dispatch_senders", ["user"]) or []
    return {x for x in s if isinstance(x, str)}


def scan_dispatch(state):
    """append new dispatchable messages in other mailboxes to the queue; return how many were queued"""
    queued = 0
    senders = dispatch_senders()
    cover = cover_boxes()
    me = config.coordinator()
    for box in other_boxes():
        msgs, seen = status.inbox_read(box)
        covered = box in cover
        before = state.setdefault("_cover", [])
        if covered and box not in before:      # newly covered: its old position may be stale, start from its end
            before.append(box); state[box] = len(msgs); continue
        if not covered and box in before:
            before.remove(box)
        if box not in state:                   # first sight of a mailbox: start from its end, no replays
            state[box] = len(msgs); continue
        if not covered:
            seen = max(seen, min(mailbox_wait.wake_count(box), len(msgs)))
        if not covered and mailbox_wait.is_live(box):
            # A heartbeat alone does not establish delivery. Revisit unread mail
            # if the hook exits before it can wake its session.
            state[box] = max(state[box], seen)
            continue
        start = state[box] if covered else max(state[box], seen)
        for i, m in enumerate(msgs[start:], start=start):
            if m.get("from") == me:            # the coordinator's own notes: it already knows
                continue
            if mailbox_wait.is_unnecessary(m, msgs[:i]):   # exact repeats and pure thank-yous wake no one
                continue
            if covered or m.get("from") in senders or str(m.get("id", "")).startswith("room:"):
                os.makedirs(DISPATCH, exist_ok=True)
                status.append_record(QUEUE, {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "box": box,
                                             "sid": session_id(box), "from": m.get("from"),
                                             "text": (m.get("text") or "")[:200]})
                queued += 1
        state[box] = len(msgs)
    return queued


def queue_pending():
    rows = status.read_records(QUEUE)
    return rows, min(status.read_count(QUEUE_DONE), len(rows))


def print_queue():
    with status.file_lock(os.path.join(DISPATCH, "reader.lock")):
        _print_queue()


def _print_queue():
    rows, done = queue_pending()
    todo = rows[done:]
    if not todo:
        print("nothing to dispatch"); return
    for r in todo:
        print("%s  %-10s %s  from %s: %s" % (r["at"], r["box"], r["sid"], r["from"],
                                            r["text"].replace("\n", " | ")))
    sys.stdout.flush()
    status.save(QUEUE_DONE, len(rows))
    log("queue: %d dispatch printed" % len(todo))


def free_ram_gb():
    if os.name != "nt":
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) / 2 ** 20
        except (OSError, ValueError):
            pass
        return -1.0
    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MS(); m.dwLength = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.ullAvailPhys / 2 ** 30


def res_waiters():
    try:
        with open(os.path.join(config.TOOLS, "res", "claims.json"), encoding="utf-8") as f:
            L = json.load(f)
        now = time.time()
        return [c["who"] for c in L if c.get("state") == "wait" and c.get("until", 0) > now]
    except (OSError, ValueError, TypeError, KeyError):
        return []


def memory_quality_step():
    """optional daily shared-memory audit; lines for the log. Off when memory_quality.py or its checker is missing."""
    if memory_quality is None:
        return []
    lines = []
    try:
        report = memory_quality.daily_check()      # once a day, retried each step until it succeeds
        if report is None:                           # between full scans, refresh the report only on change
            report = memory_quality.interim_check()
        lines += (report or "").splitlines()
    except Exception as e:                           # noqa: BLE001 - the watcher must keep running
        lines.append("memory quality step failed: %s" % str(e)[:160])
    step = getattr(memory_quality, "timer_step", None)
    if step:
        try:
            line = step()
            if line:
                lines.append(line)
        except Exception as e:                       # noqa: BLE001
            lines.append("memory timer step failed: %s" % str(e)[:160])
    return lines


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "queue":
        print_queue(); return
    ap = argparse.ArgumentParser(description="Background watcher for the coordinator session.")
    ap.add_argument("--box", default=config.coordinator(), help="the coordinator's mailbox (settings coordinator_box)")
    ap.add_argument("--hours", type=float, default=12)
    ap.add_argument("--every", type=float, default=60)
    a = ap.parse_args()
    t_end = time.time() + a.hours * 3600; last_log = 0; last_usage = 0
    log("start box=%s hours=%g" % (a.box, a.hours))
    state = load_json(STATE, {})
    status_cmd = config.script("status.py")
    me_cmd = config.script("coord_watch.py")
    while time.time() < t_end:
        if time.time() - last_usage >= usage_watch.EVERY:   # before the mailbox is read: a warning wakes in this round
            last_usage = time.time()
            try:
                for line in usage_watch.check():
                    log("usage: " + line)
            except Exception as e:                           # noqa: BLE001 - the watcher must keep running
                log("usage check failed: %s" % str(e)[:160])
        try:
            for box, n in away.release().items():
                log("away: %d held message(s) delivered to %s" % (n, box))
        except Exception as e:                               # noqa: BLE001 - the watcher must keep running
            log("delivery of held mail failed: %s" % str(e)[:160])
        msgs, seen = status.inbox_read(a.box)
        unread = len(msgs) - seen
        before = dict(state)
        # pure thank-yous / exact job-coded repeats in the coordinator's own box do not wake it. Messages stay
        # unread in the box; only the "@own:<box>" baseline moves past them.
        okey = "@own:" + a.box
        base = max(seen, state.get(okey, 0))
        new = msgs[base:]
        real = [m for i, m in enumerate(new) if not mailbox_wait.is_unnecessary(m, msgs[:base + i])]
        if new and not real:
            state[okey] = len(msgs)
            log("own box: %d unnecessary message(s) filtered, no wake" % len(new))
        mail_wake = bool(real)
        scan_dispatch(state)
        watch, beat = [], None
        if os.path.exists(MAILWATCH_SWITCH):
            try:
                watch = mail_watch_check(state)
            except Exception as e:
                log("mail watch failed: %s" % str(e)[:160])
            try:
                beat = heartbeat_check(state)
            except Exception as e:
                log("heartbeat check failed: %s" % str(e)[:160])
        if state != before:
            save_json(STATE, state)
        if beat:   # printed in the same exit as MAILWATCH / DISPATCH / MAIL, never instead of them
            log("heartbeat: " + beat + ", exiting to wake the coordinator")
            print("HEARTBEAT: " + beat, flush=True)
        rows, done = queue_pending()
        waiting = len(rows) - done
        if time.time() - last_log >= 600:
            log("free RAM %.1f GB, unread %d, dispatch %d, res waiters %s"
                % (free_ram_gb(), unread, waiting, res_waiters() or "-"))
            for line in memory_quality_step():
                log(line)
            last_log = time.time()
        if watch or waiting > 0 or mail_wake:
            if watch:
                log("mail watch: %s, exiting to wake the coordinator"
                    % ", ".join("%s(%d)" % (x["box"], x["new"]) for x in watch))
                print("MAILWATCH: %d session(s) to wake; run: %s list, then message each one and run "
                      "mail_watch.py mark <box> <total>" % (len(watch), config.script("mail_watch.py")), flush=True)
            if waiting > 0:                  # reported in the same exit, so the coordinator wakes once
                log("dispatch: %d waiting, exiting to wake the coordinator" % waiting)
                print("DISPATCH: %d waiting; run: %s queue" % (waiting, me_cmd), flush=True)
            if mail_wake:
                log("mail: %d unread (%d new needing attention), exiting to wake the coordinator"
                    % (unread, len(real)))
                print("MAIL: %d unread for %s; read with: %s inbox %s" % (unread, a.box, status_cmd, a.box),
                      flush=True)
                state[okey] = len(msgs); save_json(STATE, state)
            sys.exit(0)
        if beat:                                    # no other wake: exit with the heartbeat warning alone
            sys.exit(0)
        time.sleep(a.every)
    log("hours ran out"); print("watcher: --hours ran out, start it again", flush=True); sys.exit(1)


if __name__ == "__main__":
    main()
