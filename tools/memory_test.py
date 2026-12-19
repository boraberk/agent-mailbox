"""memory_test.py: unit tests for tools/memory.py in a temporary database (never touches the real memory).
Run: python -B tools/memory_test.py   (AGENTS_ROOT is set to a temporary folder)
"""
import json, os, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

MEM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memory.py")
TMP = tempfile.mkdtemp(prefix="memory_test_")
os.environ["AGENTS_ROOT"] = TMP                      # never touch the live root's data
ENV = dict(os.environ, MEMORY_DB=os.path.join(TMP, "t.db"), PYTHONIOENCODING="utf-8")
ok = bad = 0


def run(*a, js=False):
    r = subprocess.run([sys.executable, "-B", MEM] + (["--json"] if js else []) + list(a),
                       capture_output=True, text=True, encoding="utf-8", env=ENV)
    return r.returncode, (json.loads(r.stdout) if js and r.returncode == 0 else r.stdout + r.stderr)


def check(name, cond, detail=""):
    global ok, bad
    if cond: ok += 1; print("ok   ", name)
    else: bad += 1; print("FAIL ", name, detail)


rc, r = run("add", "--text", "For irreversible steps such as deleting, an approval relayed by another session is not enough; the user must approve in that session.",
            "--project", "general", "--owner", "coordinator", "--added-by", "test", "--job", "JOB-12", js=True)
check("add", rc == 0 and r["added"] and r["id"] == 1, r)
rc, r = run("add", "--text", "  For irreversible steps such as deleting,   an approval relayed by another session is not enough;\n the user must approve in that session. ",
            "--project", "general", "--owner", "x", "--added-by", "test", js=True)
check("duplicate blocked (whitespace only)", rc == 0 and not r["added"] and r["existing"]["id"] == 1, r)
rc, r = run("search", "irreversible approval", js=True)
check("search", rc == 0 and [x["id"] for x in r] == [1], r)
rc, r = run("search", "APPROVAL", js=True)
check("upper-case query works", rc == 0 and len(r) == 1, r)
rc, r = run("search", "JOB-12", js=True)
check("search by job code", rc == 0 and len(r) == 1, r)
rc, r = run("add", "--text", "Sıcak önbellek onaylı çıktıyı hızlandırır.", "--project", "general", "--owner", "x",
            "--added-by", "test", js=True)
tr = r["id"] if rc == 0 else None
rc, r = run("search", "sicak onay", js=True)
check("Turkish text found without diacritics, prefix match", rc == 0 and [x["id"] for x in r] == [tr], r)
rc, r = run("add", "--text", "Server token: token=abcdef123456 use it", "--project", "general", "--owner", "x", "--added-by", "test")
check("secret refused", rc != 0 and "refused" in r, r)
rc, r = run("add", "--text", "long " * 200, "--project", "general", "--owner", "x", "--added-by", "test")
check("long text refused", rc != 0 and "too long" in r, r)
rc, r = run("edit", "1", "--by", "test", "--reason", "evidence added", "--evidence", "notes/LOG.md")
check("edit", rc == 0 and "updated" in r, r)
rc, r = run("verify", "1", "--by", "checker", "--status", "verified", "--reason", "seen in two sessions")  # adder 'test' cannot verify
check("verify", rc == 0, r)
rc, r = run("show", "1", js=True)
check("history has 3 rows (created, evidence, status)", rc == 0 and [g["field"] for g in r["history"]] == ["created", "evidence", "status"]
      and r["lesson"]["status"] == "verified", r)
rc, r = run("verify", "1", "--by", "test", "--status", "stale", "--reason", "rule changed")
rc, r = run("search", "approval", js=True)
check("stale lesson hidden from default search", rc == 0 and r == [], r)
rc, r = run("search", "approval", "--all", js=True)
check("visible with --all", rc == 0 and len(r) == 1, r)
rc, r = run("edit", "1", "--by", "test", "--text", "new")
check("edit needs --reason", rc != 0, r)


rc, r = run("add", "--text", "For irreversible steps an approval relayed by another session is not enough; the user must approve in that session, for push too.",
            "--project", "general", "--owner", "x", "--added-by", "test", js=True)
check("similar lesson warning (stale included)", rc == 0 and r["added"] and [b["id"] for b in r["similar"]] == [1], r)
rc, r = run("add", "--text", "Claim memory with res.py before a large build.", "--project", "experiment", "--owner", "x",
            "--added-by", "test", js=True)
check("no similar warning for an unrelated lesson", rc == 0 and r["similar"] == [], r)


# --- punctuation / digit / letter differences are separate lessons; empty text; secrets in every field ---
E = ("--project", "general", "--owner", "x", "--added-by", "test")
rc1, r1 = run("add", "--text", "Sort if x < y.", *E, js=True)
rc2, r2 = run("add", "--text", "Sort if x > y.", *E, js=True)
check("'x < y' and 'x > y' are separate lessons", rc1 == 0 and rc2 == 0 and r1["added"] and r2["added"], (r1, r2))
rc1, r1 = run("add", "--text", "Stop when P < p holds.", *E, js=True)
rc2, r2 = run("add", "--text", "Stop when p < P holds.", *E, js=True)
check("'P < p' and 'p < P' are separate lessons (case kept)", rc1 == 0 and rc2 == 0 and r1["added"] and r2["added"], (r1, r2))
rc, r = run("search", "p holds", js=True)
check("search ignores case: both found", rc == 0 and len(r) == 2, r)
rc1, r1 = run("add", "--text", "Limit 40 GB.", *E, js=True)
rc2, r2 = run("add", "--text", "Limit 48 GB.", *E, js=True)
check("digit difference: separate lessons", r1["added"] and r2["added"], (r1, r2))
rc1, r1 = run("add", "--text", "Kod sıkıştırılır.", *E, js=True)
rc2, r2 = run("add", "--text", "Kod sikistirilir.", *E, js=True)
check("dotless i vs i: separate lessons", r1["added"] and r2["added"], (r1, r2))
rc, r = run("add", "--text", "   ", *E)
check("empty text refused", rc != 0 and "empty" in r, r)
rc, r = run("add", "--text", "valid lesson", "--project", " ", "--owner", "x", "--added-by", "t")
check("empty project refused", rc != 0 and "empty" in r, r)
rc, r = run("edit", "2", "--by", "test", "--reason", "password: hunter2abc", "--evidence", "x")
check("secret in --reason refused", rc != 0 and "refused" in r, r)
rc, r = run("verify", "2", "--by", "token=abcdef1234567", "--status", "verified", "--reason", "ok")
check("secret in --by refused", rc != 0 and "refused" in r, r)
rc, r = run("add", "--text", "valid lesson 2", "--project", "general", "--owner", "x", "--added-by", "t",
            "--job", "ghp_" + "a" * 30)
check("secret in --job refused", rc != 0 and "refused" in r, r)
rc, r = run("edit", "2", "--by", "test", "--reason", "emptying", "--text", "  ")
check("empty text refused on edit", rc != 0 and "empty" in r, r)


def add(i):
    return run("add", "--text", "parallel lesson %d: take a claim with res.py" % i, "--project", "machine", "--owner", "t", "--added-by", "t%d" % i)[0]


rc, before = run("summary", js=True)
with ThreadPoolExecutor(8) as ex:
    rcs = list(ex.map(add, range(16)))
rc, r = run("summary", js=True)
check("16 parallel adds without locking up", all(x == 0 for x in rcs) and r["total"] == before["total"] + 16, (rcs, r))
rc, r = run("search", "parallel claim", "--project", "machine", "--limit", "50", js=True)
check("project filter", rc == 0 and len(r) == 16, len(r) if isinstance(r, list) else r)


def add_same(i):
    return run("add", "--text", "A single lesson arriving at once.", "--project", "machine", "--owner", "t", "--added-by", "t%d" % i,
               js=True)[1]


with ThreadPoolExecutor(8) as ex:
    results = list(ex.map(add_same, range(8)))
check("same lesson in 8 parallel adds stored once", sum(1 for s in results if s["added"]) == 1, results)
rc, r = run("add", "--text", "Chain test lesson.", "--project", "machine", "--owner", "t", "--added-by", "t", js=True)
cid = str(r["id"])


def edit(i):
    return run("edit", cid, "--by", "k%d" % i, "--reason", "parallel edit %d" % i, "--evidence", "evidence-%d" % i)[0]


with ThreadPoolExecutor(8) as ex:
    rcs = list(ex.map(edit, range(10)))
rc, r = run("show", cid, js=True)
k = [g for g in r["history"] if g["field"] == "evidence"]
chain = all(k[j]["old_value"] == k[j - 1]["new_value"] for j in range(1, len(k))) and k[0]["old_value"] is None
check("10 parallel edits: 10 history rows, chain intact, last value equals last row",
      all(x == 0 for x in rcs) and len(k) == 10 and chain and r["lesson"]["evidence"] == k[-1]["new_value"], k)

# --- an older schema version (loose fingerprints) is upgraded in place, no data lost ---
import sqlite3
old_db = os.path.join(TMP, "old.db")
c = sqlite3.connect(old_db)
c.executescript("""
CREATE TABLE lesson(id INTEGER PRIMARY KEY, text TEXT NOT NULL, project TEXT NOT NULL, owner TEXT NOT NULL,
  job TEXT, evidence TEXT, status TEXT NOT NULL DEFAULT 'unverified', added_by TEXT NOT NULL,
  added TEXT NOT NULL, updated TEXT NOT NULL, fp TEXT NOT NULL UNIQUE);
CREATE TABLE history(id INTEGER PRIMARY KEY, lesson_id INTEGER NOT NULL, time TEXT NOT NULL, who TEXT NOT NULL,
  field TEXT NOT NULL, old_value TEXT, new_value TEXT, reason TEXT);
CREATE VIRTUAL TABLE lesson_fts USING fts5(folded, tokenize='unicode61');
INSERT INTO lesson VALUES(1,'stop if x < y','general','a',NULL,NULL,'unverified','a','t','t','old-fp-1');
INSERT INTO lesson_fts(rowid,folded) VALUES(1,'stop if x y');
""")
c.commit(); c.close()
ENV["MEMORY_DB"] = old_db
rc, r = run("add", "--text", "stop if x > y", "--project", "general", "--owner", "b", "--added-by", "b", js=True)
rc2, r2 = run("show", "1", js=True)
check("older schema upgraded: old lesson kept, 'x > y' added separately",
      rc == 0 and r["added"] and r2["lesson"]["text"] == "stop if x < y" and r2["lesson"]["fp"] != "old-fp-1", (r, r2))
print("\n%d passed, %d failed  (temporary database %s)" % (ok, bad, TMP))
sys.exit(1 if bad else 0)
