r"""memory_evidence.py: tells the owner of a shared-memory lesson that its EVIDENCE IS MISSING.

Why: a lesson without evidence cannot be verified; a gap seen once should not be forgotten, so the session that
owns the lesson is told automatically.

When it runs: when the daily quality check (memory_quality.py) succeeds, with THAT run's output. No notice is
sent from an old report.

What it does:
  1. From the output it takes the lines "#<id> | <owner> | <reason, reason, ...>" where one of the
     comma-separated reasons is exactly "missing evidence" (the external checker's output contract, see
     memory_quality.py).
  2. It checks each line LIVE in memory.db. A notice needs all of these:
     - the lesson still exists;
     - its status is one of the two active ones (unverified, verified);
     - its owner is the one in the report;
     - its evidence field is really empty or a placeholder the checker counts as empty ("-", "?", "none", "N/A" ...).
  3. If the owner has no real mailbox (<ROOT>/tools/status/inbox/<owner>.jsonl), nothing is sent and the state
     file notes it; if the mailbox appears later, the next check sends it. The "user" box never gets one.
  4. The owner gets one line through status.py mail (sender: the coordinator's box, settings.json
     "coordinator_box"). The line holds only the job code (MEMORY-EVIDENCE-<id>-v<n>), the id and a fixed short
     text; never the lesson text or the evidence path.
     While the owner is away (away.py) nothing is written; the next daily check tries again.
  5. No repeats: open cases are kept in <ROOT>/tools/memory/evidence_notices.json. The same gap is not reported
     twice. If it closes (evidence added or lesson made stale) and opens again, it is reported with a new
     version (-v2, -v3 ...). Before sending, the same job code is looked up in the recipient's mailbox: if the
     mail went out but the state could not be written, no second mail is sent.

It changes no settings, fixes no lessons, calls no model. On an error it does not break the quality check; it
returns a short error class.
Public function: notify(output).
Test: python -B tools/memory_evidence_test.py
"""
import json, os, re, sqlite3, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402

DB = os.environ.get("MEMORY_DB") or os.path.join(config.TOOLS, "memory", "memory.db")
STATE = os.path.join(config.TOOLS, "memory", "evidence_notices.json")
INBOX = os.path.join(config.TOOLS, "status", "inbox")
STATUS = os.path.join(HERE, "status.py")                   # code: the status.py next to this module
SENDER = config.coordinator()                              # the box the notice is sent from
LINE = re.compile(r"^#(\d+)\s*\|\s*([A-Za-z0-9_.-]+)\s*\|\s*(.+?)\s*$")   # reasons are comma-separated
REASON = "missing evidence"
ACTIVE = ("unverified", "verified")
# Keep in step with the placeholders the quality checker counts as empty: these mean "no evidence".
EMPTY = frozenset({"", "-", "\u2014", "?", "...", "\u2026", "none", "None", "NONE", "N/A", "n/a"})
CODE = "MEMORY-EVIDENCE-%s-v%d"
TEXT = ("MEMORY-EVIDENCE-{id}-v{v} | REQUEST | {owner} | Lesson #{id} in the shared memory has no evidence; "
        "add it: python tools/memory.py edit {id} --by {owner} --reason \"evidence added\" --evidence <path>")


def _read(p):
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(p, d):
    import tempfile
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=os.path.basename(p) + ".", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def still_missing(db, i, owner):
    """in memory.db: the lesson exists, is active, has the same owner, and its evidence is empty"""
    c = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=15)
    try:
        r = c.execute("SELECT owner, status, evidence FROM lesson WHERE id=?", (i,)).fetchone()
    finally:
        c.close()
    ev = " ".join(r[2].split()) if r and isinstance(r[2], str) else ""
    return bool(r) and r[0] == owner and r[1] in ACTIVE and ev in EMPTY


def already_in_box(owner, code, inbox=INBOX):
    """is a notice with this job code already in the recipient's box (prevents a second mail when the state
    file could not be written)"""
    try:
        with open(os.path.join(inbox, owner + ".jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("from") == SENDER and str(r.get("text", "")).startswith(code + " |"):
                    return True
    except OSError:
        pass
    return False


def send_mail(owner, text):
    r = subprocess.run([sys.executable, "-B", STATUS, "msg", owner, "--from", SENDER, "--auto", text],
                       capture_output=True, timeout=30)
    return r.returncode == 0


def has_box(owner, inbox=INBOX):
    return owner != "user" and os.path.exists(os.path.join(inbox, owner + ".jsonl"))


def notify(output, db=DB, state=STATE, inbox=INBOX, send=send_mail, now=None):
    """Handles the missing-evidence lines of a quality check output. Returns a short log line or None."""
    try:
        now = now or time.strftime("%Y-%m-%d %H:%M:%S")
        d = _read(state)
        open_ = d.setdefault("open", {})           # id -> {owner, version, state, time}
        versions = d.setdefault("version", {})     # id -> last version used (grows when a case reopens)
        found = {}
        for line in (output or "").splitlines()[1:]:
            m = LINE.match(line.strip())
            if m and REASON in [n.strip() for n in m.group(3).split(",")]:
                found[m.group(1)] = m.group(2)
        current = {i: o for i, o in found.items() if still_missing(db, int(i), o)}
        closed = [i for i in list(open_) if i not in current or open_[i]["owner"] != current[i]]
        for i in closed:
            del open_[i]
        sent, boxless, failed, earlier = [], [], [], []
        for i, owner in sorted(current.items(), key=lambda kv: int(kv[0])):
            if i in open_ and open_[i].get("state") != "no_box":
                continue                            # same case: do not report it again
            if not has_box(owner, inbox):
                if i not in open_:
                    boxless.append(i)               # logged only the first time; sent once the box exists
                open_[i] = {"owner": owner, "state": "no_box", "time": now}; continue
            v = versions.get(i, 0) + 1
            code = CODE % (i, v)
            if already_in_box(owner, code, inbox):  # an earlier run sent it but could not write the state
                versions[i] = v
                open_[i] = {"owner": owner, "state": "notified", "version": v, "time": now}; earlier.append(i)
                continue
            if send(owner, TEXT.format(id=i, owner=owner, v=v)):
                versions[i] = v
                open_[i] = {"owner": owner, "state": "notified", "version": v, "time": now}; sent.append(i)
            else:
                failed.append(i)                    # not added to open: the next check tries again
        d["last_run"] = now
        _write(state, d)
        parts = []
        if sent: parts.append("notified " + ", ".join("#%s->%s" % (i, current[i]) for i in sent))
        if boxless: parts.append("owner has no mailbox " + ", ".join("#" + i for i in boxless))
        if failed: parts.append("could not send (will retry) " + ", ".join("#" + i for i in failed))
        if earlier: parts.append("already in the box, no second mail " + ", ".join("#" + i for i in earlier))
        if closed: parts.append("closed " + ", ".join("#" + i for i in closed))
        return ("missing evidence notice: " + "; ".join(parts)) if parts else None
    except Exception as e:                          # noqa: BLE001 - never break the quality check
        return "missing evidence notice: unexpected error (%s)" % type(e).__name__
