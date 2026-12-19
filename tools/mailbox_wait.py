r"""mailbox_wait.py: watcher that waits on one session's own mailbox (for a Claude Code Stop hook).

What it does: reads `<ROOT>/tools/status/inbox/<box>.jsonl` at fixed intervals. When new mail arrives it writes a
short note to stderr and exits with code 2. In Claude Code, a hook with `asyncRewake: true` that ends with code 2
wakes the idle session and shows it this note. No model is called.

Use (as a hook command, bound to the Stop event with `asyncRewake` in the Claude Code settings file):
  python <ROOT>/tools/mailbox_wait.py [--box <board name>] [--id <session id>] [--every 20] [--hours 12]
Without --box the box is found by itself: the hook inherits the session's environment variable
CLAUDE_CODE_HOST_SESSION_ID (or --id is given). That id is matched against the `id` field on the board
(status.py set <name> --id ...), else against `tools/status/dispatch/session_ids.json` ({"box": "id"}). With no
match (a session outside this project, or one that never wrote its id) it exits 0 and does nothing; attempts are
logged to `tools/status/wait/hook.log`. Skipped boxes: the coordinator's (settings.json "coordinator_box"; it has
its own watcher, coord_watch.py), "user", and the boxes in settings.json "unwatched_boxes" (watched elsewhere).
Note: asyncRewake on the SessionStart event did not wake the session in testing; only Stop is used. After the app
restarts, a session has no watcher until its first turn; meanwhile the coordinator's dispatch (coord_watch.py)
covers it.

Exit codes:
  2  new mail (the session wakes)
  0  another watcher already runs for the same box, the box is skipped, or --hours ran out
  1  the note could not be written; the messages wait for the next watcher

One watcher per box: `tools/status/wait/<box>.json` is a heartbeat file updated every round. While a watcher with a
heartbeat younger than 3 rounds exists, a second one exits at once. So even though the hook fires again after every
turn, one watcher per box remains.
When it wakes: when the number of lines in the box exceeds max(read count, line count at the last wake). So an old
unread message does not wake the session again and again, yet an unread message it never woke for is not missed.
Filtering: if every new message is unnecessary, it does not wake and only logs "filtered". Unnecessary means: from a
known agent (one that has a mailbox here) and either the whole text is a pure thank-you / acknowledgement (ACK_ONLY,
full-text match) or an exact repeat of the same sender's job-coded REQUEST/RESULT line. The user, room notes
(id "room:..."), BLOCKED, DELAYED, tests and anything unclear are never filtered. Messages stay in the box; nothing
is deleted (`is_unnecessary()`).
Log (timestamped start/wake/exit lines): `tools/status/wait/<box>.log`.
"""
import argparse
import json
import os
import re
import sys
import time
from time import time as _real_clock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import status  # noqa: E402
import config  # noqa: E402

WAIT_DIR = os.path.join(status.BOARD, "wait")
IDS = os.path.join(status.BOARD, "dispatch", "session_ids.json")
FRESH = 90         # seconds: a heartbeat younger than this means the box has a live watcher


def skipped_boxes():
    """boxes this watcher never serves: the coordinator's, "user", and settings.json "unwatched_boxes" """
    extra = config.setting("unwatched_boxes", []) or []
    return {config.coordinator(), "user"} | {k for k in extra if isinstance(k, str)}


def find_box(sid):
    """board name whose id is this session id, else from session_ids.json, else None"""
    if not sid:
        return None
    try:
        for fn in os.listdir(status.BOARD):
            if fn.endswith(".json"):
                try:
                    with open(os.path.join(status.BOARD, fn), encoding="utf-8") as f:
                        d = json.load(f)
                except (OSError, ValueError):
                    continue
                if isinstance(d, dict) and d.get("id") == sid and d.get("name"):
                    return d["name"]
    except OSError:
        pass
    try:
        with open(IDS, encoding="utf-8") as f:
            for name, i in json.load(f).items():
                if i == sid:
                    return name
    except (OSError, ValueError, AttributeError):
        pass
    return None


def is_live(box):
    """True if this box has its own live watcher, or it woke its session in the last 2 minutes"""
    st = load_state(os.path.join(WAIT_DIR, box + ".json"))
    now = time.time()
    return now - st.get("beat", 0) < FRESH or now - st.get("woke_time", 0) < 120


# Pure acknowledgements (full-text match after normalising case and punctuation). English and Turkish forms,
# because users and agents write both; extend the set for other languages.
ACK_ONLY = {"thanks", "thank you", "thanks a lot", "many thanks", "got it", "received", "noted", "ok", "okay",
            "ack", "acknowledged", "understood", "will do", "roger", "thx", "ty",
            "teşekkürler", "teşekkür ederim", "sağol", "sağ ol", "aldım", "alındı", "tamam", "anlaşıldı",
            "not edildi", "tamamdır"}
PROTECT = re.compile(r"(BLOCKED|DELAYED|\btest)", re.I)
CODE = r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
# only a versioned code (...-vN) with every field filled counts as a protocol line
REPEAT_KIND = re.compile(r"^" + CODE + r"-v\d+\s*\|\s*(REQUEST|RESULT)\s*\|\s*[^|\s][^|]*\|\s*[^|\s][^|]*", re.I)


def _norm(t):
    t = t.strip()
    if re.match(r"^\S*\d", t):                       # drop a leading job code
        t = re.sub(r"^" + CODE + r"\s*\|\s*", "", t)
    return re.sub(r"[\s.,!;:]+", " ", t.lower()).strip()


def _known(frm):
    """a known agent: one that has a mailbox here"""
    return bool(frm) and frm != "user" and os.path.exists(os.path.join(status.INBOX, frm + ".jsonl"))


def is_unnecessary(m, earlier):
    """True only for messages that need no wake: from a known agent, and either (a) the whole text is a pure
    thank-you / acknowledgement from ACK_ONLY (full-text match, so "ok, stop the job" or "got it but the file is
    missing" still wake), or (b) a job-coded REQUEST/RESULT line identical to an earlier one from the same sender.
    Never for the user, room notes, BLOCKED/DELAYED, tests, or anything else. Records are kept in the mailbox.
    Why: pure thank-yous and duplicated protocol lines were waking idle sessions for nothing."""
    frm, text, mid = str(m.get("from", "")), str(m.get("text") or "").strip(), str(m.get("id", ""))
    if not _known(frm) or mid.startswith("room:") or not text or PROTECT.search(text):
        return False
    if _norm(text) in ACK_ONLY:
        return True
    if REPEAT_KIND.match(text):
        return any(str(e.get("from", "")) == frm and str(e.get("text") or "").strip() == text for e in earlier)
    return False


class Busy(Exception):
    """another watcher holds this box's lock"""


class box_lock:
    """per-box lock file: read-decide-write on <box>.json happens under it (two watchers starting at once could
    otherwise both decide to wake). A lock older than 30 s is stale (a killed watcher) and is taken over."""
    def __init__(self, box):
        self.path = os.path.join(WAIT_DIR, box + ".lock")

    def __enter__(self):
        """does not wait: if another watcher holds the lock, raise Busy (that watcher keeps the box)"""
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode()); os.close(fd)
                return self
            except FileExistsError:
                try:
                    if _real_clock() - os.path.getmtime(self.path) > 30:   # real clock: file times are real
                        os.remove(self.path); continue
                except OSError:
                    continue
                raise Busy(self.path)
        raise Busy(self.path)

    def __exit__(self, *exc):
        try:
            os.remove(self.path)
        except OSError:
            pass


def _other_owner(st, every):
    """another watcher holds the box: its pid is set, not ours, and its heartbeat is fresh"""
    return st.get("pid") not in (None, os.getpid()) and time.time() - st.get("beat", 0) < 3 * every


def log(box, text):
    os.makedirs(WAIT_DIR, exist_ok=True)
    with open(os.path.join(WAIT_DIR, box + ".log"), "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S") + f"  pid {os.getpid()}  {text}\n")


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(path, st):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description="Wait on a session's mailbox; exit 2 when new mail arrives.")
    ap.add_argument("--box", help="board / mailbox name (default: found from the session id)")
    ap.add_argument("--id", help="session id (default: $CLAUDE_CODE_HOST_SESSION_ID)")
    ap.add_argument("--every", type=float, default=20, help="seconds between checks (20)")
    ap.add_argument("--hours", type=float, default=12, help="give up after this many hours (12)")
    a = ap.parse_args()
    os.makedirs(WAIT_DIR, exist_ok=True)
    skip = skipped_boxes()
    if not a.box:
        sid = a.id or os.environ.get("CLAUDE_CODE_HOST_SESSION_ID", "")
        a.box = find_box(sid)
        if not a.box or a.box in skip:
            with open(os.path.join(WAIT_DIR, "hook.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S") + f"  {sid or '-'} -> {a.box or 'no box'}, no watcher\n")
            return 0
    if a.box in skip:
        return 0
    spath = os.path.join(WAIT_DIR, a.box + ".json")

    try:
        with box_lock(a.box):                        # claim the box atomically
            st = load_state(spath)
            if _other_owner(st, a.every):
                return 0                             # another watcher for this box is alive
            st.update(pid=os.getpid(), beat=time.time(), started=time.strftime("%Y-%m-%d %H:%M:%S"))
            save_state(spath, st)
    except Busy:
        return 0                                     # another watcher is starting right now
    log(a.box, "started")

    end = time.time() + a.hours * 3600
    while time.time() < end:
        msgs, seen = status.inbox_read(a.box)
        n = len(msgs)
        kl = box_lock(a.box)
        try:
            kl.__enter__()
        except Busy:
            log(a.box, "lock held by another watcher, exiting")
            return 0
        st = load_state(spath)                       # fresh: another watcher may have moved woke_at
        if _other_owner(st, a.every):
            kl.__exit__(); log(a.box, "another watcher took over, exiting")
            return 0
        base = max(seen, st.get("woke_at", 0))
        if n > base:
            new = msgs[base:]
            keep = [m for i, m in enumerate(new) if not is_unnecessary(m, msgs[:base + i])]
            if not keep:                              # only repeats / pure thank-yous: note it, do not wake
                st["woke_at"] = n
                save_state(spath, st)
                kl.__exit__()
                log(a.box, f"filtered (no wake): {len(new)} unnecessary message(s)")
                continue
            new = keep
            last = new[-1]
            try:                                     # advance woke_at only after the notice went out
                sys.stderr.write(
                    f"{len(new)} new message(s) in your mailbox (last: {last.get('from', '?')}, {last.get('at', '')}). "
                    f"Read: {config.script('status.py')} inbox {a.box}\n")
                sys.stderr.flush()
            except (OSError, ValueError):
                st.update(pid=None, beat=0)
                save_state(spath, st)
                kl.__exit__()
                log(a.box, "notice could not be written; messages wait, the next watcher retries")
                return 1
            st.update(woke_at=n, woke_time=time.time(), pid=None, beat=0)
            save_state(spath, st)
            kl.__exit__()
            log(a.box, f"waking: {len(new)} new message(s)")
            return 2
        st["beat"] = time.time()
        st["pid"] = os.getpid()
        save_state(spath, st)
        kl.__exit__()
        time.sleep(a.every)
    st.update(pid=None, beat=0)
    save_state(spath, st)
    log(a.box, "time ran out")
    return 0


if __name__ == "__main__":
    sys.exit(main())
