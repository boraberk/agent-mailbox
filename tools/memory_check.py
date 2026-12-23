r"""memory_check.py: is a shared-memory lesson still true today? Small read-only checks.

A lesson can go stale without anyone saying so: a tool or a setting changes, the note stays. Two checks, both only read
local text files under the project root:
  evidence  is the file the lesson points to still there, and (for lessons with a source record from memory_choice.py)
            is the quoted sentence still in it?
  probe     optional, written by the lesson's owner or adder: "in FILE, the one line that contains LOOK must also contain
            EXPECT", or "FILE exists". It is data, not a command: nothing stored in the memory is ever executed.

  python tools/memory_check.py set ID --who writer --file settings.json --look "timezone" --expect UTC
  python tools/memory_check.py set ID --who writer --file tools/res.py --exists
  python tools/memory_check.py clear ID --who writer
  python tools/memory_check.py run ID     exit 0 = holds, 4 = refuted, 3 = cannot tell (no probe, line not found, ...)
  python tools/memory_check.py audit      one line of counts, then only the lessons with a problem
  --json before the command: machine-readable output

run prints what may be handed to a model: the lesson and today's line when the probe holds, and ONLY today's line when it
is refuted, so that an old lesson does not compete with fresh evidence. A refuted probe does not change the lesson: tell
its owner, who corrects it or marks it stale. `memory.py search` adds one line under a lesson that has a problem or a
probe; its JSON output does not change.

Paths: only inside the project root. Board, mail, memory, resource book, .git, credential folders and files, databases
and keys are closed; links are not followed. Write a probe only when it is much cheaper than looking at the source
anyway, and do not point it at a comment, a log or a file that changes daily. "holds" speaks for that one line only.
Data: table probe in tools/memory/memory.db, append only, the newest row counts. Test: tools/memory_check_test.py
"""
import argparse
import json
import os
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import config
import memory

DB = Path(memory.DB).resolve()
ROOT = Path(config.ROOT).resolve()
if DB != ROOT / "tools" / "memory" / "memory.db":
    ROOT = None                                    # a database elsewhere (tests) says nothing about this root
CLOSED = re.compile(r"tools/(?:status|memory|res)(?:/|$)"
                    r"|(?:.*/)?(?:secrets?|\.git|\.ssh|\.claude|\.codex|\.gemini)(?:/|$)"
                    r"|(?:.*/)?(?:auth|credentials?)\.json$"
                    r"|(?:.*/)?[^/]*\.(?:env|db|sqlite3?|pem|key|pfx|p12)(?:[.\-][^/]*)?$")
MAX_FILE = 5_000_000
SHOWN = 300
RETIRED = ("wrong", "stale")
CREATE = """CREATE TABLE IF NOT EXISTS probe(id INTEGER PRIMARY KEY, lesson_id INTEGER NOT NULL REFERENCES lesson(id),
 file TEXT, look TEXT, expect TEXT, who TEXT NOT NULL, at TEXT NOT NULL, lesson_mark TEXT NOT NULL)"""
# a clear file path, optionally with a line number or a note in brackets; commands, links and prose do not match
PIECE = re.compile(r"\s*((?:[A-Za-z]:[\\/]|/|[\w.-]+[\\/])[^\s;,:*?\"<>|#()]*\.\w{1,8})"
                   r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)?\s*(?:\(.*\))?\s*$", re.S)
HIDDEN = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
TEXT = {
    "holds": "holds", "refuted": "does not hold today", "no_probe": "no probe written",
    "file_missing": "the checked file is missing", "unreadable": "the file cannot be read",
    "line_not_found": "no line contains the text looked for",
    "several_lines": "several lines contain the text looked for",
    "lesson_changed": "the lesson text changed after the probe was written",
    "hidden_line": "the line looks like sensitive data and is not shown",
    "closed": "the path is closed or outside the root",
    "evidence_missing": "the evidence file is missing",
    "quote_gone": "the quoted source text is no longer in the evidence file"}


def resolve(name):
    """The path if it is inside the root and open, else None. Links and closed places give None."""
    if not ROOT or not name:
        return None
    path = Path(name.replace("\\", "/"))
    if ".." in path.parts:
        return None
    path = path if path.is_absolute() else ROOT / path
    try:
        real = path.resolve().relative_to(ROOT).as_posix()
        plain = Path(os.path.abspath(path)).relative_to(ROOT).as_posix()
    except (ValueError, OSError):
        return None
    if os.path.normcase(real) != os.path.normcase(plain) or ":" in real:      # ":" = a named NTFS stream
        return None
    return None if CLOSED.match(real.lower()) else ROOT / real


def text_of(path):
    if path.stat().st_size > MAX_FILE:
        raise ValueError("too large")
    return path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")


def probe_state(probe, mark):
    """(state, today's line or None). state: holds, refuted, or the reason why it cannot be told."""
    if not probe or probe["file"] is None:
        return "no_probe", None
    if probe["lesson_mark"] != mark:
        return "lesson_changed", None
    path = resolve(probe["file"])
    if path is None:
        return "closed", None
    if probe["look"] is None:
        there = path.exists()
        return ("holds" if there else "refuted"), "%s %s" % (probe["file"], "exists" if there else "does not exist")
    if not path.is_file():
        return "file_missing", None
    try:
        lines = [x.strip() for x in text_of(path).split("\n") if probe["look"] in x]
    except (OSError, ValueError):
        return "unreadable", None
    if len(lines) != 1:
        return ("several_lines" if lines else "line_not_found"), None
    if memory.secret_in(lines[0]):
        return "hidden_line", None
    at = max(0, lines[0].find(probe["look"]) - SHOWN // 3) if len(lines[0]) > SHOWN else 0
    want = probe["expect"]                         # whole words and numbers only: "90" is not found in "900"
    found = re.search((r"(?<!\w)" if want[0].isalnum() else "") + re.escape(want)
                      + (r"(?!\w)" if want[-1].isalnum() else ""), lines[0])
    return ("holds" if found else "refuted"), lines[0][at:at + SHOWN]


def evidence_state(evidence, source, mark):
    """None = nothing to report. Only clear file paths inside the root are judged."""
    for piece in re.split(r"[;\n|]|, (?=[A-Za-z]:[\\/]|/)", evidence or ""):
        m = PIECE.match(piece)
        path = resolve(m[1]) if m else None
        if path is not None and not path.exists():
            return "evidence_missing"
    if source and source["lesson_mark"] == mark and source["evidence"]:
        m = PIECE.match(source["evidence"])
        path = resolve(m[1]) if m else None
        if path is None:
            return None
        if not path.is_file():
            return "evidence_missing"
        try:
            return None if source["original"].replace("\r\n", "\n") in text_of(path) else "quote_gone"
        except (OSError, ValueError):
            return None
    return None


def read(ids=None):
    """Lessons (all active ones, or ids) with their newest probe and source record, through a read-only connection."""
    if not DB.exists():
        return []
    with closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True, timeout=15)) as c:
        c.row_factory = sqlite3.Row
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        def newest(table):
            if table not in have:
                return {}
            return {r["lesson_id"]: dict(r) for r in c.execute("SELECT * FROM %s ORDER BY id" % table)}

        probes, sources = newest("probe"), newest("source")
        rows = [dict(r) for r in c.execute("SELECT * FROM lesson ORDER BY id")
                if (r["id"] in ids if ids is not None else r["status"] not in RETIRED)]
    for r in rows:
        r["probe"], r["source"] = probes.get(r["id"]), sources.get(r["id"])
    return rows


def judge(r):
    state, line = probe_state(r["probe"], r["fp"])
    return dict(id=r["id"], owner=r["owner"], state=state, line=line,
                evidence=evidence_state(r["evidence"], r["source"], r["fp"]))


def note(j):
    """One line under a lesson in `memory.py search`, or None."""
    out = []
    if j["state"] == "holds":
        out.append("checked today: holds")
    elif j["state"] == "refuted":
        out.append("WARNING, today's check does not confirm this lesson; now: " + j["line"])
    elif j["state"] != "no_probe":
        out.append("the check gave no result: " + TEXT[j["state"]])
    if j["evidence"]:
        out.append("WARNING, " + TEXT[j["evidence"]])
    return " · ".join(out) or None


def notes(ids):
    """{id: note} for memory.py. Never raises: a search must not fail because of a check."""
    try:
        return {j["id"]: n for j in map(judge, read(set(ids))) if (n := note(j))} if ROOT else {}
    except Exception:                              # noqa: BLE001
        return {}


def write(a):
    """Append one probe row (or an empty one for clear). A probe must hold when it is written."""
    values = dict(file=None, look=None, expect=None)
    if a.cmd == "set":
        if bool(a.exists) == bool(a.look and a.expect) or a.exists and (a.look or a.expect):
            sys.exit("give either --exists, or --look with --expect")
        path = resolve(a.file)
        if path is None:
            sys.exit("refused: the path is outside the root, closed, or a link: " + a.file)
        values["file"] = path.relative_to(ROOT).as_posix()
        if not a.exists:
            values.update(look=a.look, expect=a.expect)
            for k, least in (("look", 3), ("expect", 1)):
                v = values[k]
                if len(v.strip()) < least or len(v) > 200 or HIDDEN.search(v) or v != v.strip():
                    sys.exit("--%s must be one line without outer spaces, %d to 200 characters" % (k, least))
        if memory.secret_in(*(v for v in values.values() if v)):
            sys.exit("refused: looks like sensitive data. Secrets are never written to memory.")
    with closing(memory.connect()) as c, memory.transaction(c):
        c.execute(CREATE)
        r = c.execute("SELECT owner, added_by, fp FROM lesson WHERE id=?", (a.id,)).fetchone()
        if not r:
            sys.exit("no such lesson: #%d" % a.id)
        if not any(memory.same_person(a.who, r[k]) for k in ("owner", "added_by")):
            sys.exit("refused: only the lesson's owner (%s) or adder (%s) writes its probe" % (r["owner"], r["added_by"]))
        if a.cmd == "set":
            state, line = probe_state(dict(values, lesson_mark=r["fp"]), r["fp"])
            if state != "holds":
                sys.exit("not written: the probe does not hold now (%s)%s" % (TEXT[state], ": " + line if line else ""))
        c.execute("INSERT INTO probe(lesson_id,file,look,expect,who,at,lesson_mark) VALUES(?,?,?,?,?,?,?)",
                  (a.id, values["file"], values["look"], values["expect"], a.who, memory.now(), r["fp"]))
    return ("probe written: #%d" if a.cmd == "set" else "probe removed: #%d") % a.id


def run(i):
    rows = read({i})
    if not rows:
        sys.exit("no such lesson: #%d" % i)
    j = judge(rows[0])
    show = [] if rows[0]["status"] in RETIRED or j["state"] == "refuted" else ["Lesson: " + rows[0]["text"]]
    if j["line"]:
        show.append("Today: " + j["line"])
    return dict(j, lesson_status=rows[0]["status"], show="\n".join(show))


def audit():
    every = [judge(r) for r in read()]
    probes = [j for j in every if j["state"] != "no_probe"]
    return dict(lessons=len(every), probes=len(probes), holds=sum(j["state"] == "holds" for j in probes),
                refuted=sum(j["state"] == "refuted" for j in probes),
                unclear=sum(j["state"] not in ("holds", "refuted") for j in probes),
                evidence_problems=sum(bool(j["evidence"]) for j in every),
                problems=[j for j in every if j["evidence"] or j["state"] not in ("holds", "no_probe")])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("set", "clear", "run"):
        s = sub.add_parser(name)
        s.add_argument("id", type=int)
        if name != "run":
            s.add_argument("--who", required=True)
        if name == "set":
            s.add_argument("--file", required=True)
            s.add_argument("--look")
            s.add_argument("--expect")
            s.add_argument("--exists", action="store_true")
    sub.add_parser("audit")
    a = ap.parse_args()
    if not ROOT:
        sys.exit("the memory database is not the one of this root, so there is nothing to check against")
    out = run(a.id) if a.cmd == "run" else audit() if a.cmd == "audit" else write(a)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    elif a.cmd == "run":
        print("#%d · %s%s\n%s" % (a.id, TEXT[out["state"]], " · " + TEXT[out["evidence"]] if out["evidence"] else "",
                                  out["show"]))
    elif a.cmd == "audit":
        print("%(lessons)d active lesson(s) · probes %(probes)d (holds %(holds)d, refuted %(refuted)d, no result "
              "%(unclear)d) · evidence problems %(evidence_problems)d" % out)
        for j in out["problems"]:
            print("  #%d owner %s: %s" % (j["id"], j["owner"], note(j)))
    else:
        print(out)
    return {"holds": 0, "refuted": 4}.get(out["state"], 3) if a.cmd == "run" else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
