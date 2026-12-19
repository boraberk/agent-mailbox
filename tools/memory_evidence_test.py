"""memory_evidence_test.py: isolated tests for memory_evidence.py (temporary database and mailboxes;
never touches real mailboxes or the real memory). Run: python -B tools/memory_evidence_test.py
"""
import json, os, sqlite3, sys, tempfile
T = tempfile.mkdtemp(prefix="memory_evidence_test_")
os.environ["AGENTS_ROOT"] = T                        # never touch the live root's data (set before the import)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memory_evidence as ev
import memory_quality as mq

DB, STATE, INBOX = os.path.join(T, "m.db"), os.path.join(T, "evidence.json"), os.path.join(T, "inbox")
SCHEMA = ("CREATE TABLE lesson(id INTEGER PRIMARY KEY, text TEXT, owner TEXT, status TEXT, evidence TEXT)")
os.makedirs(INBOX)
for box in ("research", "experiment", "user"):
    open(os.path.join(INBOX, box + ".jsonl"), "w").close()
c = sqlite3.connect(DB)
c.execute(SCHEMA)
c.executemany("INSERT INTO lesson VALUES(?,?,?,?,?)", [
    (1, "not secret but must not reach the mail", "research", "unverified", None),
    (2, "has evidence", "experiment", "verified", "notes/x.md"),
    (3, "stale", "experiment", "stale", None),
    (4, "owner without a box", "ghost", "unverified", ""),
    (5, "belongs to the user", "user", "unverified", None),
    (6, "missing lesson of the experiment box", "experiment", "unverified", "   ")])
c.commit()
sent = []
ok = bad = 0


def check(name, cond, detail=""):
    global ok, bad
    if cond: ok += 1; print("ok   ", name)
    else: bad += 1; print("FAIL ", name, detail)


# live mailboxes (next to the code, without AGENTS_ROOT) and the module's own mailboxes (temporary root)
LIVE_INBOX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "status", "inbox")
path_ok = ev.INBOX.startswith(T)


def real_notice_count():
    """MEMORY-EVIDENCE lines in real mailboxes (only these, so other sessions' mail cannot break the test)"""
    n = 0
    for folder in (LIVE_INBOX, ev.INBOX):
        if not os.path.isdir(folder):
            continue
        for f in os.listdir(folder):
            if f.endswith(".jsonl"):
                with open(os.path.join(folder, f), encoding="utf-8", errors="replace") as h:
                    n += sum(1 for l in h if "MEMORY-EVIDENCE-" in l)
    return n


REAL_BEFORE = real_notice_count()


def send(owner, text, works=[True]):
    """fake sender: writes to the TEMPORARY box in the same format as status.py (never to real boxes)"""
    if works[0]:
        sent.append((owner, text))
        with open(os.path.join(INBOX, owner + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": "t", "from": ev.SENDER, "text": text}, ensure_ascii=False) + "\n")
    return works[0]


def run(output):
    return ev.notify(output, db=DB, state=STATE, inbox=INBOX, send=send)


def set_evidence(i, k):
    c.execute("UPDATE lesson SET evidence=? WHERE id=?", (k, i)); c.commit()


REPORT = ("Memory quality · total 6 · active 5 · problems 6\n#1 | research | missing evidence\n#2 | experiment | missing evidence\n"
          "#3 | experiment | missing evidence\n#4 | ghost | missing evidence\n#5 | user | missing evidence\n#6 | experiment | missing evidence\n"
          "#9 | research | missing evidence\n#1 | research | duplicate lesson\n")
s = run(REPORT)
check("only live-confirmed active gaps notified (#1 research, #6 experiment)", sorted(x[0] for x in sent) == ["experiment", "research"]
      and "#1->research" in s and "#6->experiment" in s, (sent, s))
check("with evidence (#2), stale (#3), unknown (#9) skipped", all("#%d " % i not in m and "Lesson #%d " % i not in m
                                                                 for i in (2, 3, 9) for _, m in sent), sent)
check("nothing sent to the 'user' box", all(x[0] != "user" for x in sent))
check("owner without a box not sent to, noted", "owner has no mailbox #4" in s and "#5" in s, s)
check("mail is a fixed short text: no lesson text or evidence path, job code and id present",
      all("reach the mail" not in m and "MEMORY-EVIDENCE-" in m and "-v1 | REQUEST |" in m for _, m in sent), sent)
check("mail line is ASCII", all(m.isascii() for _, m in sent), sent)
check("line contract: other problems such as 'duplicate lesson' are not notified", len(sent) == 2)
n = len(sent)
check("the same gap is not notified again", run(REPORT) is None and len(sent) == n)
# closing: evidence added to #1, the report no longer lists it
set_evidence(1, "notes/evidence.md")
s = run(REPORT.replace("#1 | research | missing evidence\n", ""))
check("closed case is noted", s and "closed #1" in s and len(sent) == n, s)
# reopening: evidence emptied again by an edit, the report lists it -> v2
set_evidence(1, None)
s = run(REPORT)
check("closed and reopened gap is notified again as v2", len(sent) == n + 1 and "-v2 |" in sent[-1][1]
      and sent[-1][0] == "research", sent[-1:])
# no notice from an old report: the report lists #1 but the live data has evidence
set_evidence(1, "notes/evidence.md")
d = json.load(open(STATE, encoding="utf-8")); d["open"].pop("1", None); json.dump(d, open(STATE, "w", encoding="utf-8"))
n = len(sent)
run(REPORT)
check("old/stale report line filtered by the live check", len(sent) == n)
# send failure: not counted as open, retried at the next check
set_evidence(1, None)
d = json.load(open(STATE, encoding="utf-8")); d["open"].pop("1", None); json.dump(d, open(STATE, "w", encoding="utf-8"))
send.__defaults__[0][0] = False
s = run(REPORT)
check("send failure is noted", s and "could not send" in s and "#1" in s, s)
send.__defaults__[0][0] = True
n = len(sent)
run(REPORT)
check("retried after the failure and sent", len(sent) == n + 1 and sent[-1][0] == "research")
# seed: a case notified by hand (#17) counts as open
d = json.load(open(STATE, encoding="utf-8")); d["open"]["17"] = {"owner": "research", "state": "notified_by_hand"}
json.dump(d, open(STATE, "w", encoding="utf-8"))
c.execute("INSERT INTO lesson VALUES(17,'x','research','unverified',NULL)"); c.commit()
n = len(sent)
run(REPORT + "#17 | research | missing evidence\n")
check("a case notified by hand (#17) is not sent again", len(sent) == n)
# missing database / broken state: safe failure
s = ev.notify(REPORT, db=os.path.join(T, "missing.db"), state=STATE, inbox=INBOX, send=send)
check("database cannot be opened: short error class, no exception", s and "unexpected error" in s, s)
open(STATE, "w").write("[broken")
s = run("header\n")
check("a broken state file does not break it", s is None or "unexpected" not in s, s)
# together with the quality check: called after a successful report; its error does not undo the report
TOOL = os.path.join(T, "tool.py")
open(TOOL, "w", encoding="utf-8").write("import sys\nsys.stdout.reconfigure(encoding='utf-8')\nprint('Memory quality · problems 1')\nprint('#6 | experiment | missing evidence')\n")
got = []
s = mq.daily_check(tool=TOOL, report=os.path.join(T, "Q.md"), state=os.path.join(T, "qs.json"), limit=10,
                   notify=lambda out: got.append(out) or "missing evidence notice: notified #6->experiment")
check("the daily check calls notify with that run's output", got and "#6 | experiment" in got[0] and "notified #6" in s, s)
s = mq.daily_check(tool=TOOL, report=os.path.join(T, "Q2.md"), state=os.path.join(T, "qs2.json"), limit=10,
                   notify=lambda out: 1 / 0)
check("a notify error does not undo the report", s and "problems 1" in s and "unexpected error" in s and os.path.exists(os.path.join(T, "Q2.md")), s)
# --- reasons, placeholders, boxless owner, unwritable state ---
T2 = tempfile.mkdtemp(prefix="memory_evidence_v2_")
DB, STATE, INBOX = os.path.join(T2, "m.db"), os.path.join(T2, "e.json"), os.path.join(T2, "inbox")
os.makedirs(INBOX)
open(os.path.join(INBOX, "experiment.jsonl"), "w").close()
c = sqlite3.connect(DB)
c.execute(SCHEMA)
c.executemany("INSERT INTO lesson VALUES(?,?,?,?,?)", [
    (7, "a", "experiment", "unverified", None), (8, "b", "experiment", "unverified", None),
    (10, "c", "experiment", "verified", "N/A"), (11, "d", "experiment", "unverified", " \u2014 "),
    (12, "e", "experiment", "unverified", "  none "),
    (13, "f", "experiment", "pending", None), (14, "g", "experiment", "unverified", "nonexistent.md"),
    (15, "h", "new-box", "unverified", None)])
c.commit()
sent.clear()
R2 = ("Memory quality · problems 8\n#7 | experiment | unverified for 30 days, missing evidence\n#8 | experiment | missing evidence suspected\n"
      "#10 | experiment | missing evidence\n#11 | experiment | missing evidence, empty lesson\n#12 | experiment | missing evidence\n"
      "#13 | experiment | missing evidence\n#14 | experiment | missing evidence\n#15 | new-box | missing evidence\n"
      "#16 | \u2014 | owner unknown, missing evidence\n")
s = run(R2)
ids = sorted(int(m.split("MEMORY-EVIDENCE-")[1].split("-")[0]) for _, m in sent)
check("comma-separated reasons: exact 'missing evidence' item (#7), not a look-alike (#8)", 7 in ids and 8 not in ids, ids)
check("empty placeholders (N/A, dash, none) count as missing (#10 #11 #12)", {10, 11, 12} <= set(ids), ids)
check("inactive status (#13) and a real evidence 'nonexistent.md' (#14) skipped", 13 not in ids and 14 not in ids, ids)
check("unknown owner (#16) skipped, boxless owner (#15) noted", 16 not in ids and "no mailbox #15" in s, s)
check("boxless owner not logged again on the next run", "#15" not in (run(R2) or ""))
open(os.path.join(INBOX, "new-box.jsonl"), "w").close()
s = run(R2)
check("sent at the next check once the box exists", s and "#15->new-box" in s and sent[-1][0] == "new-box", s)
# the state file cannot be written after sending: no second mail
set_evidence(7, "notes/a.md"); run(R2); set_evidence(7, None)        # #7 closed and reopened -> v2 goes out
real_write, n = ev._write, len(sent)
def broken_write(p, d): raise OSError("disk full")
ev._write = broken_write
s = run(R2)
ev._write = real_write
check("state not written: mail sent once, short error class", len(sent) == n + 1 and "-v2 |" in sent[-1][1]
      and s and "unexpected error (OSError)" in s, (sent[-1:], s))
d = json.load(open(STATE, encoding="utf-8")); d["open"].pop("7", None); json.dump(d, open(STATE, "w", encoding="utf-8"))
s = run(R2)
check("the next run finds the same job code in the box, no second mail", len(sent) == n + 1 and s and "already in the box" in s and "#7" in s, s)
check("module's default mailboxes are under the temporary root", path_ok and ev.DB.startswith(T), (ev.INBOX, ev.DB))
check("fake inputs left nothing in real mailboxes", real_notice_count() == REAL_BEFORE)
print("\n%d passed, %d failed  (temporary folder %s)" % (ok, bad, T))
sys.exit(1 if bad else 0)
