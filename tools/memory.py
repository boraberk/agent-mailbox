r"""memory.py: SHARED lesson memory for the agent sessions of one project.

What for: a short, useful lesson one session learned ("doing X causes Y, do Z instead") can be found by the
others. Only lessons added EXPLICITLY go in; no file or mail is scanned automatically. Nothing is deleted: a wrong
or outdated lesson is marked "wrong"/"stale", and its old version stays in the edit history.

Data: <ROOT>/tools/memory/memory.db (local SQLite; ROOT: see config.py). Tables: lesson (the lessons), history
(old and new value of every change, who, when, why), lesson_fts (search index).
This is a fresh schema: databases written by older, non-English versions of this tool are not migrated.

Fields:
  text       the lesson itself, short (at most 600 characters): what happened, why, what to do.
  project    e.g. general, research, experiment, mail, machine (free text)
  owner      the session / mailbox the lesson belongs to (e.g. research, coordinator)
  job        job code, e.g. JOB-12 (optional)
  evidence   file path, PR/comment link or command (optional but recommended)
  status     unverified | verified | wrong | stale    (default: unverified)
  added_by   the session that wrote the record

No self-verification: whoever marks a lesson "verified" must be a session OTHER than the one that added it (an
agent approving its own result is not an independent check). `add --status verified` still succeeds but stores
"unverified" and prints a note on stderr; the adder's own `verify`/`edit --status verified` is refused (exit code 2).
The adder may mark it wrong/stale. --owner and --added-by may differ (the coordinator writes for someone else);
search/list/show print the adder. This is an honesty check, not authentication: --by is a claim.

Use (python tools/memory.py ...):
  add     --text "..." --project experiment --owner experiment --added-by experiment [--job JOB-12]
          [--evidence path] [--status wrong|stale]
          (--status verified is accepted but stored as "unverified": another session verifies)
          If the same lesson exists (only whitespace is ignored; case, punctuation, digits and letters such as
          dotless i count as different lessons), nothing is added and the existing one is shown. Similar lessons
          are listed too: consider editing them first.
  search  "query" [--project p] [--owner o] [--status s] [--all] [--limit 10]
          Finds Turkish text typed without diacritics too (sicak = sıcak; prefixes match). By default wrong/stale
          lessons are hidden; --all shows them.
          (a lesson whose evidence file is gone, or whose own check fails today, gets a warning line; memory_check.py)
  show ID                          the lesson and its edit history
  edit ID --by experiment --reason "..." [--text ..] [--project ..] [--owner ..] [--job ..] [--evidence ..] [--status ..]
  verify ID --by research --status verified|wrong|stale --reason "..." [--evidence ..]
          (for --status verified, --by cannot be the lesson's adder; the same rule applies to edit --status verified)
  list    [--project p] [--owner o] [--last 20]
  summary                          counts per project and status
  --json                           (add, search, show, list, summary) machine-readable output

WSL: SQLite WAL files cannot be shared safely through /mnt/<drive>; from WSL call the Windows python.exe too
(python.exe <ROOT>\tools\memory.py ...).

Rules: no passwords, keys, tokens, personal or patient data (known formats are refused). Nothing is sent
anywhere. A lesson comes from your own work; when you edit another session's lesson, give --reason.
"""
import argparse, hashlib, json, os, re, sqlite3, sys, time, unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402

DB = os.environ.get("MEMORY_DB") or os.path.join(config.TOOLS, "memory", "memory.db")   # MEMORY_DB: tests only
STATUSES = ("unverified", "verified", "wrong", "stale")
FIELDS = ("text", "project", "owner", "job", "evidence", "status")
MAX_LEN = 600

SECRETS = [  # known secret formats: a match refuses the record
    r"\bsk-[A-Za-z0-9_-]{16,}", r"\bgh[pousr]_[A-Za-z0-9]{20,}", r"\bxox[abpr]-[A-Za-z0-9-]{10,}",
    r"\bAKIA[0-9A-Z]{16}\b", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.",
    # "parola", "şifre", "sifre" are the Turkish words for password
    r"(?i)\b(password|parola|şifre|sifre|passwd|token|api[_-]?key|secret)\s*[:=]\s*\S{6,}",
    r"\b\d{11}\b",                       # national ID number format (11 digits)
    r"\b(?:\d[ -]?){15,16}\b",           # payment card number format
]


def fold(s):
    """Turkish-aware lower case + strip diacritics: 'İŞ Onaylı Çıktı' -> 'is onayli cikti'"""
    s = (s or "").replace("\u0130", "i").replace("I", "\u0131").lower().replace("\u0131", "i")
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def fingerprint(text):
    """exact duplicate check: only NFC form and whitespace are ignored. Case, punctuation, digits and letters are
    kept: 'x < y' != 'x > y' (schema 2), 'P < p' != 'p < P' (schema 3; in mathematics P and p may be different
    objects). Loose matching is used only in search and in the 'similar lesson' warning."""
    return hashlib.sha256(" ".join(unicodedata.normalize("NFC", text or "").split()).encode()).hexdigest()


SCHEMA = 3   # PRAGMA user_version: 2 = punctuation/digits kept, 3 = case kept too


class transaction:
    """BEGIN IMMEDIATE ... COMMIT: read-modify-write steps do not interleave with another writer"""
    def __init__(self, c): self.c = c
    def __enter__(self):
        self.c.execute("BEGIN IMMEDIATE"); return self.c
    def __exit__(self, t, v, tb):
        self.c.execute("COMMIT" if t is None else "ROLLBACK"); return False


def overlap(a, b):
    """share of common words of two texts (Jaccard, 0..1): for the 'similar lesson' warning"""
    x, y = set(re.findall(r"[a-z0-9]{3,}", fold(a))), set(re.findall(r"[a-z0-9]{3,}", fold(b)))
    return len(x & y) / len(x | y) if x and y else 0.0


def connect():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=15, isolation_level=None)   # `transaction` manages transactions explicitly
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=15000")
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS lesson(
        id INTEGER PRIMARY KEY, text TEXT NOT NULL, project TEXT NOT NULL, owner TEXT NOT NULL,
        job TEXT, evidence TEXT, status TEXT NOT NULL DEFAULT 'unverified', added_by TEXT NOT NULL,
        added TEXT NOT NULL, updated TEXT NOT NULL, fp TEXT NOT NULL UNIQUE);
    CREATE TABLE IF NOT EXISTS history(
        id INTEGER PRIMARY KEY, lesson_id INTEGER NOT NULL REFERENCES lesson(id), time TEXT NOT NULL,
        who TEXT NOT NULL, field TEXT NOT NULL, old_value TEXT, new_value TEXT, reason TEXT);
    CREATE VIRTUAL TABLE IF NOT EXISTS lesson_fts USING fts5(folded, tokenize='unicode61');
    """)
    if c.execute("PRAGMA user_version").fetchone()[0] < SCHEMA:
        with transaction(c):                             # refresh older (looser) fingerprints; no data is lost
            if c.execute("PRAGMA user_version").fetchone()[0] < SCHEMA:
                for r in c.execute("SELECT id, text FROM lesson").fetchall():
                    c.execute("UPDATE lesson SET fp=? WHERE id=?", (fingerprint(r["text"]), r["id"]))
                c.execute("PRAGMA user_version=%d" % SCHEMA)
    return c


def index(c, i):
    r = c.execute("SELECT * FROM lesson WHERE id=?", (i,)).fetchone()
    c.execute("DELETE FROM lesson_fts WHERE rowid=?", (i,))
    c.execute("INSERT INTO lesson_fts(rowid, folded) VALUES(?,?)",
              (i, fold(" ".join(str(r[k] or "") for k in ("text", "project", "owner", "job", "evidence")))))


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def secret_in(*texts):
    for m in texts:
        for p in SECRETS:
            if m and re.search(p, str(m)):
                return p
    return None


def check_input(values, required=()):
    """all inputs: no sensitive data; required ones not empty; text at most MAX_LEN characters"""
    for k in required:
        if not (values.get(k) or "").strip():
            sys.exit("cannot be empty: --%s" % k.replace("_", "-"))
    m = values.get("text")
    if m is not None and len(m.strip()) > MAX_LEN:
        sys.exit("text too long (%d > %d): write a short lesson, put details in the evidence file"
                 % (len(m.strip()), MAX_LEN))
    p = secret_in(*values.values())
    if p:
        sys.exit("refused: looks like sensitive data (%s). Secrets are never written to memory." % p)


def fts_query(q, all_words=True):
    t = re.findall(r"[a-z0-9]+", fold(q))
    return (" AND " if all_words else " OR ").join('"%s"*' % x for x in t) if t else None


def search(c, q, project=None, owner=None, status=None, show_all=False, limit=10, exclude=None):
    rows = []
    for all_words in (True, False):                 # all words first; if nothing, any of them
        f = fts_query(q, all_words)
        if not f:
            break
        sql = ("SELECT d.*, bm25(lesson_fts) AS score FROM lesson_fts JOIN lesson d ON d.id = lesson_fts.rowid "
               "WHERE lesson_fts MATCH ?")
        a = [f]
        for k, v in (("d.project", project), ("d.owner", owner), ("d.status", status)):
            if v:
                sql += " AND %s=?" % k; a.append(v)
        if not show_all and not status:
            sql += " AND d.status NOT IN ('wrong','stale')"
        if exclude:
            sql += " AND d.id<>?"; a.append(exclude)
        rows = c.execute(sql + " ORDER BY score LIMIT ?", a + [limit]).fetchall()
        if rows:
            break
    return [dict(r) for r in rows]


def line(r):
    job = "  [%s]" % r["job"] if r.get("job") else ""
    s = "#%d  %s · %s · owner %s · added by %s%s  (%s)\n    %s" % (
        r["id"], r["project"], r["status"], r["owner"], r.get("added_by") or "?", job, r["updated"][:16], r["text"])
    if r.get("evidence"):
        s += "\n    evidence: %s" % r["evidence"]
    return s


def out(data, js, text_fn):
    if js:
        json.dump(data, sys.stdout, ensure_ascii=False, indent=1); print()
    else:
        print(text_fn(data))


def same_person(a, b):
    """are two session names the same: whitespace, case and Turkish letter differences are ignored
    ('Experiment ' = 'experiment')"""
    return " ".join(fold(a).split()) == " ".join(fold(b).split())


def change(c, i, who, reason, new):
    """change fields; every changed field adds a history row (old, new, who, reason). Read and write happen in
    one BEGIN IMMEDIATE transaction: two concurrent edits apply one after the other, the history chain stays whole."""
    if "text" in new:
        new["text"] = new["text"].strip()
    check_input(dict(new, by=who, reason=reason),
                required=["by", "reason"] + [k for k in ("text", "project", "owner") if k in new])
    if new.get("status") and new["status"] not in STATUSES:
        sys.exit("status must be one of: " + ", ".join(STATUSES))
    if "text" in new:
        new["fp"] = fingerprint(new["text"])
    with transaction(c):
        r = c.execute("SELECT * FROM lesson WHERE id=?", (i,)).fetchone()
        if not r:
            sys.exit("no such lesson: #%s" % i)
        if new.get("status") == "verified" and r["status"] != "verified" and same_person(who, r["added_by"]):
            print("rejected: lesson #%d was added by %s, who cannot mark it 'verified'. Another session must "
                  "verify it: memory.py verify %d --by <another session> --status verified --reason \"...\""
                  % (i, r["added_by"], i), file=sys.stderr)
            sys.exit(2)                                  # SystemExit: the transaction rolls back, nothing changes
        if "fp" in new:
            dup = c.execute("SELECT id FROM lesson WHERE fp=? AND id<>?", (new["fp"], i)).fetchone()
            if dup:
                sys.exit("this text is already stored as #%d" % dup["id"])
        z = now(); n = 0
        for k, v in new.items():
            if k == "fp" or v is None or v == r[k]:
                continue
            c.execute("INSERT INTO history(lesson_id,time,who,field,old_value,new_value,reason) VALUES(?,?,?,?,?,?,?)",
                      (i, z, who, k, r[k], v, reason))
            n += 1
        if n:
            sets = ", ".join("%s=?" % k for k in new) + ", updated=?"
            c.execute("UPDATE lesson SET %s WHERE id=?" % sets, list(new.values()) + [z, i])
            index(c, i)
    print(("updated: #%d (%d field(s))" % (i, n)) if n else ("no change: #%d" % i))


def main():
    ap = argparse.ArgumentParser(description="Shared lesson memory of the agent sessions (local SQLite).")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("add", help="add a lesson")
    e.add_argument("--text", required=True); e.add_argument("--project", required=True)
    e.add_argument("--owner", required=True); e.add_argument("--added-by", dest="added_by", required=True)
    e.add_argument("--job"); e.add_argument("--evidence")
    e.add_argument("--status", default="unverified", choices=STATUSES)
    s = sub.add_parser("search", help="search lessons"); s.add_argument("query", nargs="+")
    for k in ("project", "owner"):
        s.add_argument("--" + k)
    s.add_argument("--status", choices=STATUSES)
    s.add_argument("--all", dest="show_all", action="store_true", help="include wrong/stale lessons")
    s.add_argument("--limit", type=int, default=10)
    g = sub.add_parser("show", help="a lesson and its history"); g.add_argument("id", type=int)
    d = sub.add_parser("edit", help="change fields of a lesson"); d.add_argument("id", type=int)
    d.add_argument("--by", required=True); d.add_argument("--reason", required=True)
    for k in ("text", "project", "owner", "evidence", "job"):
        d.add_argument("--" + k)
    d.add_argument("--status", choices=STATUSES)
    v = sub.add_parser("verify", help="set the status of another session's lesson"); v.add_argument("id", type=int)
    v.add_argument("--by", required=True); v.add_argument("--reason", required=True)
    v.add_argument("--status", required=True, choices=STATUSES); v.add_argument("--evidence")
    l = sub.add_parser("list", help="latest lessons"); l.add_argument("--project"); l.add_argument("--owner")
    l.add_argument("--last", type=int, default=20)
    sub.add_parser("summary", help="counts per project and status")
    a = ap.parse_args()
    c = connect()

    if a.cmd == "add":
        m = a.text.strip()
        check_input({"text": m, "project": a.project, "owner": a.owner, "added_by": a.added_by, "job": a.job,
                     "evidence": a.evidence}, required=("text", "project", "owner", "added_by"))
        fp = fingerprint(m)
        status, first_note = a.status, "first record"
        if status == "verified":                       # no self-verification: the command succeeds, status is lowered
            status, first_note = "unverified", "first record (verified was asked; the adder cannot verify, stored unverified)"
        with transaction(c):                           # exists? + add: one transaction, two concurrent adds do not clash
            existing = c.execute("SELECT * FROM lesson WHERE fp=?", (fp,)).fetchone()
            if not existing:
                z = now()
                cur = c.execute("INSERT INTO lesson(text,project,owner,job,evidence,status,added_by,added,updated,fp)"
                                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (m, a.project.strip(), a.owner.strip(), a.job, a.evidence, status, a.added_by.strip(),
                                 z, z, fp))
                i = cur.lastrowid
                c.execute("INSERT INTO history(lesson_id,time,who,field,old_value,new_value,reason) VALUES(?,?,?,?,?,?,?)",
                          (i, z, a.added_by, "created", None, m, first_note))
                index(c, i)
        if existing:
            out({"added": False, "existing": dict(existing)}, a.json,
                lambda x: "not added: the same lesson already exists\n" + line(x["existing"]))
            return
        if status != a.status:
            print("note: #%d was stored as 'unverified'; the adder cannot verify their own lesson. Another session "
                  "must verify it: memory.py verify %d --by <another session> --status verified --reason \"...\""
                  % (i, i), file=sys.stderr)
        similar = [b for b in search(c, m, limit=10, exclude=i, show_all=True) if overlap(m, b["text"]) >= 0.4][:3]
        out({"added": True, "id": i, "status": status, "similar": similar}, a.json,
            lambda x: "added: #%d" % i + ("\nsimilar lessons (edit one or mark it stale if needed):\n" +
                                          "\n".join(line(b) for b in similar) if similar else ""))
    elif a.cmd == "search":
        r = search(c, " ".join(a.query), a.project, a.owner, a.status, a.show_all, a.limit)
        extra = {}
        if r and not a.json:                       # is the evidence there, does the lesson's own check hold today?
            try:
                import memory_check
                extra = memory_check.notes([x["id"] for x in r])
            except Exception:                      # noqa: BLE001 - a search never depends on the check
                pass
        out(r, a.json, lambda x: "\n".join(line(y) + ("\n    " + extra[y["id"]] if y["id"] in extra else "") for y in x)
            if x else "no results")
    elif a.cmd == "show":
        r = c.execute("SELECT * FROM lesson WHERE id=?", (a.id,)).fetchone()
        if not r:
            sys.exit("no such lesson: #%d" % a.id)
        h = [dict(x) for x in c.execute("SELECT * FROM history WHERE lesson_id=? ORDER BY id", (a.id,))]
        out({"lesson": dict(r), "history": h}, a.json, lambda x: line(x["lesson"]) + "\n  added by %s, %s\n  history:\n" % (
            r["added_by"], r["added"]) + "\n".join("   %s %s %s: %r -> %r (%s)" % (
                g_["time"][:16], g_["who"], g_["field"], (g_["old_value"] or "")[:60], (g_["new_value"] or "")[:60],
                g_["reason"] or "") for g_ in x["history"]))
    elif a.cmd == "edit":
        new = {k: getattr(a, k) for k in FIELDS if getattr(a, k, None) is not None}
        if not new:
            sys.exit("give a field to change (--text, --evidence, --status ...)")
        change(c, a.id, a.by, a.reason, new)
    elif a.cmd == "verify":
        new = {"status": a.status}
        if a.evidence:
            new["evidence"] = a.evidence
        change(c, a.id, a.by, a.reason, new)
    elif a.cmd == "list":
        sql, ar = "SELECT * FROM lesson WHERE 1=1", []
        for k in ("project", "owner"):
            if getattr(a, k):
                sql += " AND %s=?" % k; ar.append(getattr(a, k))
        r = [dict(x) for x in c.execute(sql + " ORDER BY updated DESC LIMIT ?", ar + [a.last])]
        out(r, a.json, lambda x: "\n".join(line(y) for y in x) if x else "empty")
    elif a.cmd == "summary":
        r = {"total": c.execute("SELECT COUNT(*) FROM lesson").fetchone()[0],
             "project": dict(c.execute("SELECT project, COUNT(*) FROM lesson GROUP BY project").fetchall()),
             "status": dict(c.execute("SELECT status, COUNT(*) FROM lesson GROUP BY status").fetchall())}
        out(r, a.json, lambda x: "total %d lesson(s)\n  project: %s\n  status: %s" % (
            x["total"], ", ".join("%s %d" % kv for kv in sorted(x["project"].items())),
            ", ".join("%s %d" % kv for kv in sorted(x["status"].items()))))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    main()
