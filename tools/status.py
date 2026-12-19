"""status.py: shared status board and mailboxes for the agent sessions working in one project folder.

Each session keeps ONE small JSON file, <ROOT>/tools/status/<name>.json, up to date. The coordinator session
reads the board, so nobody has to send (or wake a session with) a "what is your status?" message. Messages
stay for real events: a job finished, a session is blocked, a help request.
(<ROOT> is the project root, see config.py: the AGENTS_ROOT environment variable, else the parent of tools/.)

Fields (all optional except the name; `set` only changes the fields you pass, the rest are kept):
  state     busy | waiting | idle | blocked | done   (waiting = a long job of yours runs, you have nothing to do)
  job       what you are doing, one short line
  progress  where it stands, e.g. "step 3 of 7" or "60 %"
  eta       rough end time or duration, free text
  log       path of the job's progress log (`show` prints its last line)
  need      help you want from another session (a short brief or a file path); empty = none
  user      something only the user can do or decide; empty = none
  id        your session id, so others (and mailbox_wait.py) can find you
  can_help  yes/no: idle enough to take in-project helper work

Use:
  python tools/status.py set arastirma --state waiting --job "long search, part 1" --progress "3h20m" \\
         --log runs/part1.log --id <session id> --can-help no
  python tools/status.py set arastirma --progress "part 1 done, 5/7"    (update one field)
  python tools/status.py set arastirma --need -                         (clear a field; "" works too,
                                                                         except from PowerShell 5.1)
  python tools/status.py show                                           (the whole board)
  python tools/status.py show --json                                    (machine-readable)
  python tools/status.py clear arastirma                                (remove your own entry)
From WSL the same script works with python3 (Windows paths written on the board are translated).

Mailbox (fallback when a session is closed and a direct message cannot reach it):
  python tools/status.py msg coordinator --from arastirma "heartbeat died; details in <path>"
  python tools/status.py inbox coordinator          (print unread messages and mark them read)
  python tools/status.py inbox coordinator --peek   (print without marking)
Every session reads its own inbox when it starts or resumes. `show` lists unread counts.
Messages are kept in status/inbox/<name>.jsonl (append-only; nothing is deleted).
Write lock: `msg` appends while holding the first byte of status/inbox/.lock/writer.lock. Any other program that
rewrites a mailbox (read-modify-write) must hold the same lock; without it two writers lost mail in practice
(test: tools/status_lock_test.py). If the lock stays busy for 4 s, `msg` fails with "mailbox lock busy" and
writes nothing: retry. Note: from WSL, fcntl.flock does not see a lock held by a Windows process.

Job codes: a NEW job gets a unique code from
  python tools/status.py code deney       ->  JOB-1328-DENEY-v1
The number is one above the highest leading JOB-<n> in every mailbox (boxes ending in -test excepted) and the
saved counter (status/code_counter.json), taken under a lock, so two sessions never get the same number. Replies keep
the code; an update raises only the version (-v2). Old codes stay valid.

`show` prints two ages per entry: "job" = when the entry was last set (STALE after --stale hours), and
"watcher" = the mailbox watcher's own heartbeat (status/wait/<name>.json, written by mailbox_wait.py). An idle
session can be STALE by job and still have a live watcher; never refresh `set` just to clear STALE.

Open user decisions: an entry with `user` filled (or state blocked/waiting and a job ending in
"| [USER DECISION]") carries a random decision_id while the decision is open, so a viewer (e.g. a phone page)
can tell one decision from the next; on close it moves to last_decision_id.

Renamed sessions: settings.json "old_names": {"old": "new"} makes the old board/mailbox name lead to the new one.

Rules: write only your own entry. Update it when your state changes (start/finish of a job, blocked, idle) and
when progress moves noticeably; there is no need to update it more than every ~15 minutes. Entries older than
--stale hours (default 2) are marked STALE in `show`.
"""
import os, sys, json, time, argparse, tempfile, re
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config  # noqa: E402

ROOT = config.ROOT
BOARD = os.path.join(config.TOOLS, "status")
FIELDS = ["state", "job", "progress", "eta", "log", "need", "user", "id", "can_help"]
STATES = {"busy", "waiting", "idle", "blocked", "done"}
NOT_ENTRIES = {"code_counter.json"}               # files in the board folder that are not session entries


def win_to_local(p):
    """Let a Windows path written on the board be read from WSL and the other way round."""
    if not p:
        return p
    if os.name != "nt" and len(p) > 2 and p[1] == ":":
        return config.wsl_path(p)
    if os.name == "nt" and p.startswith("/mnt/") and len(p) > 6:
        return p[5].upper() + ":" + p[6:].replace("/", "\\")
    return p


def _old_names():
    d = config.setting("old_names", {})
    return d if isinstance(d, dict) else {}


# Renamed sessions: the old name keeps working and leads to the new one; the old files stay as an archive.
OLD_NAMES = _old_names()


def path_of(name):
    name = OLD_NAMES.get(name, name)
    safe = "".join(c for c in name if c.isalnum() or c in "-_.")
    if not safe or not safe.strip("."):          # empty or only dots ("." / "..") is not a board name

        sys.exit("bad name: %r" % name)
    return os.path.join(BOARD, safe + ".json")


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save(path, data):
    os.makedirs(BOARD, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=BOARD, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)                # atomic: a reader never sees half a file
    except BaseException:
        try:
            os.remove(tmp)                   # do not leave a half-written .tmp behind
        except OSError:
            pass
        raise


def entries():
    out = []
    if os.path.isdir(BOARD):
        for fn in sorted(os.listdir(BOARD)):
            if fn.endswith(".json") and fn not in NOT_ENTRIES:
                d = load(os.path.join(BOARD, fn))
                if d:
                    d.setdefault("name", fn[:-5])
                    out.append(d)
    return out


def last_line(path):
    path = win_to_local(path)
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 4096))
            data = f.read().decode("utf-8", errors="replace")
        lines = [l for l in data.replace("\r", "\n").split("\n") if l.strip()]
        age = (time.time() - os.path.getmtime(path)) / 60
        return (lines[-1][:110] if lines else "(empty)"), age
    except OSError:
        return "(log not found)", None


INBOX = os.path.join(BOARD, "inbox")


def inbox_paths(name):
    safe = os.path.basename(path_of(name))[:-5]
    return os.path.join(INBOX, safe + ".jsonl"), os.path.join(INBOX, safe + ".read")


def inbox_read(name):
    """(all messages, number already read)"""
    box, mark = inbox_paths(name)
    msgs = []
    try:
        with open(box, encoding="utf-8") as f:
            for line in f:
                try: msgs.append(json.loads(line))
                except ValueError: pass
    except OSError:
        pass
    try:
        with open(mark, encoding="utf-8") as f: seen = int(f.read().strip() or 0)
    except (OSError, ValueError):
        seen = 0
    return msgs, min(seen, len(msgs))


def unread_counts():
    out = {}
    if os.path.isdir(INBOX):
        for fn in os.listdir(INBOX):
            if fn.endswith(".jsonl") and fn[:-6] not in OLD_NAMES:   # an old name's file is an archive
                msgs, seen = inbox_read(fn[:-6])
                if len(msgs) > seen: out[fn[:-6]] = len(msgs) - seen
    return out


def ago(ts):
    m = (time.time() - ts) / 60
    return "%.0f min" % m if m < 120 else "%.1f h" % (m / 60)


WAIT_DIR = os.path.join(BOARD, "wait")
WATCH_FRESH = 90                                # seconds; mailbox_wait beats every 20 s


def watcher(name):
    """(kind, seconds since the watcher's last heartbeat) or None when the box has no known watcher"""
    safe = os.path.basename(path_of(name))[:-5]
    st = load(os.path.join(WAIT_DIR, safe + ".json"))
    if st and st.get("beat"):
        return "live", time.time() - st["beat"]
    if st and st.get("woke_time"):                     # mailbox_wait woke the session and re-arms when its turn ends
        return "woke", time.time() - st["woke_time"]
    return None


def watcher_text(name):
    w = watcher(name)
    if w is None:
        return "watcher -"
    kind, age = w
    s = "%.0f s" % age if age < 120 else ago(time.time() - age)
    if kind == "woke":
        return "watcher woke the session %s ago (re-arms when its turn ends)" % s
    return ("watcher live (%s)" if age < WATCH_FRESH else "watcher SILENT (%s)") % s


CODE_PATTERN = r"(?<![\w-])JOB-[0-9]{1,12}(?:-[A-Za-z0-9]+)*"   # full code incl. -v1/-v2
DECISION_LABEL = "| [USER DECISION]"


def needs_decision(rec):
    """an open user decision: `user` is filled, or a blocked/waiting job ends with the decision label"""
    job = str(rec.get("job") or "")
    return bool(str(rec.get("user") or "").strip()) or (
        rec.get("state") in ("blocked", "waiting") and job.rstrip().endswith(DECISION_LABEL))


def job_codes(text):
    """full job codes in text, version included (JOB-1400-A-v1 differs from JOB-1400-A-v2)"""
    return re.findall(CODE_PATTERN, text)


def decision_key_of(rec):
    """what identifies ONE decision: full job code(s) + the question.
    - --user filled: the open question there wins (user text);
    - structured BLOCKED line in job: question = progress;
    - free text: only the field(s) that carry the decision (job and/or progress), so an unrelated progress change
      keeps the key but a second question that lives only in progress changes it."""
    import hashlib
    norm = lambda s: " ".join(str(s or "").split())
    job, prog, user = norm(rec.get("job")), norm(rec.get("progress")), norm(rec.get("user"))
    codes = job_codes(job)
    if user:
        part = ("user", codes, user)
    elif job.endswith(DECISION_LABEL):
        part = ("blocked", codes, prog)
    else:
        st = rec.get("state")
        in_job = needs_decision({"state": st, "job": job})
        in_prog = needs_decision({"state": st, "progress": prog})
        part = ("free", codes, job if in_job or not in_prog else "", prog if in_prog else "")
    return hashlib.sha256(json.dumps(part, ensure_ascii=False).encode()).hexdigest()[:16]


def update_decision_id(d, new_decision=False):
    """decision_id (16 lowercase hex, random) while a user decision is open. A new id when the decision changes
    (other code or question), when it closes and opens again, or with --new-decision; the same id for the same
    decision. On close the id moves to last_decision_id (kept on later updates) so a viewer can clear it."""
    import secrets
    if needs_decision(d):
        key = decision_key_of(d)
        if new_decision or not d.get("decision_id") or d.get("decision_key") != key:
            if d.get("decision_id"):
                d["last_decision_id"] = d["decision_id"]
            d["decision_id"] = secrets.token_hex(8)
        d["decision_key"] = key
    elif d.get("decision_id"):
        d["last_decision_id"] = d.pop("decision_id")
        d.pop("decision_key", None)
    else:
        d.pop("decision_key", None)
    return d


CODE_FILE = os.path.join(BOARD, "code_counter.json")
CODE_LOCK = os.path.join(BOARD, "code_counter.lock")


def highest_code():
    top = 0
    if os.path.isdir(INBOX):
        for fn in os.listdir(INBOX):
            if not fn.endswith(".jsonl") or fn[:-6].endswith("-test"):
                continue
            for r in inbox_read(fn[:-6])[0]:
                m = re.match(r"\s*JOB-(\d+)", str(r.get("text", "")))
                if m:
                    top = max(top, int(m.group(1)))
    return top


def new_code(box):
    safe = os.path.basename(path_of(box))[:-5]
    os.makedirs(BOARD, exist_ok=True)
    for _ in range(200):                               # wait up to ~10 s for the lock
        try:
            fd = os.open(CODE_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY); break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(CODE_LOCK) > 30: os.remove(CODE_LOCK)   # left by a crash
            except OSError:
                pass
            time.sleep(0.05)
    else:
        sys.exit("code: lock busy: %s" % CODE_LOCK)
    try:
        n = max((load(CODE_FILE) or {}).get("last", 0), highest_code()) + 1
        save(CODE_FILE, {"last": n, "box": safe, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    finally:
        os.close(fd); os.remove(CODE_LOCK)
    return "JOB-%d-%s-v1" % (n, safe.upper())


def show(stale_h, as_json, out=sys.stdout):
    es = entries()
    if as_json:
        json.dump(es, out, ensure_ascii=False, indent=1); out.write("\n"); return
    unread = unread_counts()
    if unread:
        out.write("UNREAD MAIL: " + ", ".join("%s %d" % kv for kv in sorted(unread.items())) +
                  "   (status.py inbox <name>)\n")
    if not es:
        out.write("(board empty: sessions add themselves with status.py set <name> ...)\n"); return
    for d in es:
        upd = d.get("updated", 0)
        stale = "  STALE" if time.time() - upd > stale_h * 3600 else ""
        help_ = "  can help" if str(d.get("can_help", "")).lower() in ("yes", "y", "true", "1") else ""
        out.write("%-14s %-8s job %s ago%s%s   %s\n" % (d["name"], d.get("state", "?"), ago(upd), help_, stale,
                                                         watcher_text(d["name"])))
        for k in ("job", "progress", "eta"):
            if d.get(k):
                out.write("   %-9s %s\n" % (k, d[k]))
        if d.get("log"):
            ln, age = last_line(d["log"])
            out.write("   %-9s %s%s\n" % ("log", ln, "" if age is None else "  (%.0f min ago)" % age))
        for k, label in (("need", "NEEDS"), ("user", "USER")):
            if d.get(k):
                out.write("   %-9s %s\n" % (label, d[k]))
    try:                                       # optional: header of the daily shared-memory quality report
        import memory_quality
        s = memory_quality.summary_line()
        if s:
            out.write(s + "\n")
    except ImportError:
        pass
    except Exception as e:                     # noqa: BLE001 - show must never fail
        out.write("== Memory quality ==\n   (summary unreadable: %s)\n" % str(e)[:120])


@contextmanager
def mailbox_writer():
    """Hold the first byte of INBOX/.lock/writer.lock while a mailbox is written (shared by every writer).
    The lock folder and file are checked to be a plain folder / a plain file (no link or reparse point), so a
    planted link cannot redirect the lock."""
    from pathlib import Path
    import stat

    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    folder = Path(INBOX).absolute() / ".lock"
    folder.mkdir(parents=True, exist_ok=True)
    for part in (folder.parent, folder):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & reparse:
            raise OSError("msg: invalid lock folder")
    path = folder / "writer.lock"

    def verify():
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                getattr(info, "st_file_attributes", 0) & reparse):
            raise OSError("msg: invalid lock file")
        return info

    try:
        verify()
    except FileNotFoundError:
        pass
    with path.open("a+b", buffering=0) as guard:
        if not os.path.samestat(verify(), os.fstat(guard.fileno())):
            raise OSError("msg: lock changed")
        deadline = time.monotonic() + 4
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    guard.seek(0)
                    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise OSError("msg: mailbox lock busy") from None
                time.sleep(.02)
        if not os.path.samestat(verify(), os.fstat(guard.fileno())):
            raise OSError("msg: lock changed")
        yield


def main():
    ap = argparse.ArgumentParser(description="Shared status board and mailboxes for the agent sessions.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set", help="create or update your entry (only the fields given change)")
    s.add_argument("name")
    s.add_argument("--new-decision", action="store_true",
                   help="give the open user decision a new decision_id even if code and question are the same")
    for f in FIELDS:
        s.add_argument("--" + f.replace("_", "-"), dest=f, default=None)
    sh = sub.add_parser("show", help="print the board")
    sh.add_argument("--stale", type=float, default=2, help="hours after which an entry is STALE (2)")
    sh.add_argument("--json", action="store_true")
    c = sub.add_parser("clear", help="remove your entry")
    c.add_argument("name")
    m = sub.add_parser("msg", help="leave a message in a session's mailbox (when a direct message cannot reach it)")
    m.add_argument("to"); m.add_argument("text", nargs="+")
    m.add_argument("--from", dest="sender", required=True, help="your board name")
    m.add_argument("--id", help="your session id, so the reader can answer")
    ib = sub.add_parser("inbox", help="print unread messages of a mailbox and mark them read")
    ib.add_argument("name"); ib.add_argument("--peek", action="store_true", help="do not mark as read")
    ib.add_argument("--all", action="store_true", help="print read messages too")
    k = sub.add_parser("code", help="print a new unique job code JOB-<n>-<BOX>-v1 for a new job sent to BOX")
    k.add_argument("box")
    a = ap.parse_args()

    if a.cmd == "code":
        print(new_code(a.box)); return
    if a.cmd == "msg":
        box, _ = inbox_paths(a.to)
        os.makedirs(INBOX, exist_ok=True)
        rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "from": a.sender, "text": " ".join(a.text)}
        if a.id: rec["id"] = a.id
        with mailbox_writer(), open(box, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print("left for %s: %s" % (a.to, box)); return
    if a.cmd == "inbox":
        msgs, seen = inbox_read(a.name)
        show_from = 0 if a.all else seen
        if len(msgs) <= show_from:
            print("no unread messages for %s" % a.name)
        for i, r in enumerate(msgs[show_from:], show_from):
            print("%s%s  from %s%s:\n   %s" % ("" if i >= seen else "(read) ", r.get("at", "?"), r.get("from", "?"),
                                            " (%s)" % r["id"] if r.get("id") else "", r.get("text", "")))
        if not a.peek and len(msgs) > seen:
            _, mark = inbox_paths(a.name)
            with open(mark, "w", encoding="utf-8") as f: f.write(str(len(msgs)))
        return

    if a.cmd == "set":
        p = path_of(a.name)
        d = load(p) or {"name": a.name}
        for f in FIELDS:
            v = getattr(a, f)
            if v is not None:
                if f == "state" and v and v not in STATES:
                    sys.exit("state must be one of: " + ", ".join(sorted(STATES)))
                if v in ("", "-"):           # "-" too: PowerShell 5.1 drops "" arguments
                    d.pop(f, None)
                else:
                    d[f] = v
        update_decision_id(d, a.new_decision)
        d["updated"] = time.time()
        d["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save(p, d)
        print("ok: %s" % p)
    elif a.cmd == "show":
        show(a.stale, a.json)
    elif a.cmd == "clear":
        p = path_of(a.name)
        if os.path.exists(p):
            os.remove(p); print("removed %s" % p)
        else:
            print("no entry %s" % a.name)


if __name__ == "__main__":
    main()
