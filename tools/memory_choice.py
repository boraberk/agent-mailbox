r"""memory_choice.py: which of two conflicting shared-memory lessons is in force, decided by code.

Two lessons can contradict each other. A model should not weigh their dates itself: this tool compares the source
records, returns the ORIGINAL text of the winner, or says "undecided" and names the owners who can clear it up.

  python tools/memory_choice.py attach ID --who writer --original "exact source text" --updated 2026-01-14
         [--valid-from 2026-01-15] [--valid-until 2026-12-31] [--observed 2026-01-22] [--evidence path]
  python tools/memory_choice.py show ID
  python tools/memory_choice.py choose ID1 ID2     read only; exit 0 = chosen, 3 = undecided
  --json before the command: machine-readable output

Rule. The name or place of a source gives no advantage. In order:
  1. A source not in force today is out (first and last day count; no validity written = stays). A lesson marked wrong
     or stale is out too. Both out: undecided. Out but observed today: undecided. One out: the other wins.
  2. Both stay: if exactly one was directly observed to apply TODAY it wins; both observed: undecided.
  3. Both update dates known, none in the future, and different: the newer wins. Otherwise undecided.
The winner must have an original text that still belongs to the current lesson text. If not: undecided, never rebuilt.

attach: only the lesson's owner or adder. Append only: the newest record counts and the lesson itself is not changed.
Nothing is collected automatically. Known secret formats are refused. --who is a statement, not a login (as in
memory.py). Data: table source in tools/memory/memory.db. Test: tools/memory_choice_test.py
"""
import argparse
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import re
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import memory

DB = Path(memory.DB).resolve()
MAX_TEXT = 1000
DATES = ("updated", "valid_from", "valid_until", "observed")
CREATE = """CREATE TABLE IF NOT EXISTS source(id INTEGER PRIMARY KEY, lesson_id INTEGER NOT NULL REFERENCES lesson(id),
 original TEXT NOT NULL, evidence TEXT, updated TEXT, valid_from TEXT, valid_until TEXT, observed TEXT,
 who TEXT NOT NULL, at TEXT NOT NULL, lesson_mark TEXT NOT NULL)"""
HIDDEN = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
REASONS = {
    "both_out": "neither is in force today",
    "out_but_observed": "a source that looks out of force was seen applied today",
    "only_one_in_force": "only one is in force today", "one_observed": "only one was seen applied today",
    "both_observed": "both were seen applied today", "newer": "its update date is newer",
    "same_date": "the update dates are the same", "date_missing": "an update date is missing",
    "date_in_future": "an update date is in the future",
    "original_missing": "the source that seems to win has no current original text"}


def rule(a, b, today):
    """a, b = (update date or None, in force?, observed today?). Returns (0, 1 or None, reason)."""
    known = (a, b)
    alive = [i for i in (0, 1) if known[i][1]]
    if any(known[i][2] for i in (0, 1) if i not in alive):
        return None, "out_but_observed"
    if len(alive) < 2:
        return (alive[0], "only_one_in_force") if alive else (None, "both_out")
    seen = [i for i in alive if known[i][2]]
    if seen:
        return (seen[0], "one_observed") if len(seen) == 1 else (None, "both_observed")
    days = [a[0], b[0]]
    if None in days:
        return None, "date_missing"
    if max(days) > today:
        return None, "date_in_future"
    return (None, "same_date") if days[0] == days[1] else (int(days[1] > days[0]), "newer")


def facts(rec, today):
    d = {k: date.fromisoformat(rec[k]) if rec.get(k) else None for k in DATES}
    force = (rec["status"] not in ("wrong", "stale") and not (d["valid_from"] and d["valid_from"] > today)
             and not (d["valid_until"] and d["valid_until"] < today))
    return d["updated"], force, d["observed"] == today


def read(ids):
    """Lesson and newest source record for each id, through a read-only connection."""
    if not DB.exists():
        sys.exit("the memory is empty")
    with closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True, timeout=15)) as c:
        c.row_factory = sqlite3.Row
        table = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source'").fetchone()
        out = []
        for i in ids:
            lesson = c.execute("SELECT id, owner, added_by, status, fp FROM lesson WHERE id=?", (i,)).fetchone()
            if not lesson:
                sys.exit("no such lesson: #%d" % i)
            src = c.execute("SELECT * FROM source WHERE lesson_id=? ORDER BY id DESC LIMIT 1", (i,)).fetchone() if table else None
            rec = {k: None for k in ("original", "evidence", "who", "at", "lesson_mark", *DATES)}
            rec.update(dict(src) if src else {})
            rec.update(dict(lesson))
            rec["outdated"] = bool(src) and rec["lesson_mark"] != lesson["fp"]    # the lesson text changed after attach
            out.append(rec)
        return out


def decide(ids, today=None):
    """Read only. {'ids', 'chosen': id or None, 'reason', 'original', 'evidence', 'owners': who can clear it up}"""
    today = today or date.today()
    ids = sorted(set(ids))
    if len(ids) != 2:
        sys.exit("two different lesson numbers are needed")
    recs = read(ids)
    # an outdated record describes an older lesson text: none of its dates count
    pick, reason = rule(*(facts(dict(r, **dict.fromkeys(DATES)) if r["outdated"] else r, today) for r in recs), today)
    asked = recs
    if pick is not None and (recs[pick]["outdated"] or not recs[pick]["original"]):
        asked, pick, reason = [recs[pick]], None, "original_missing"
    win = recs[pick] if pick is not None else None
    return dict(ids=ids, chosen=win and win["id"], reason=reason, original=win and win["original"],
                evidence=win and win["evidence"], owners=[] if win else sorted({r["owner"] for r in asked}))


def attach(a):
    text = a.original.strip()
    if not text or len(text) > MAX_TEXT:
        sys.exit("the original text is empty or longer than %d characters" % MAX_TEXT)
    if HIDDEN.search(text + (a.evidence or "")):
        sys.exit("refused: invisible or control characters")
    if len(a.evidence or "") > 300 or "\n" in (a.evidence or ""):
        sys.exit("the evidence must be one line of at most 300 characters")
    if memory.secret_in(text, a.evidence, a.who):
        sys.exit("refused: looks like sensitive data. Secrets are never written to memory.")
    for k in DATES:
        value = getattr(a, k)
        try:
            good = not value or date.fromisoformat(value).isoformat() == value
        except ValueError:
            good = False
        if not good:
            sys.exit("the date must be YYYY-MM-DD: --" + k.replace("_", "-"))
    if a.valid_from and a.valid_until and a.valid_from > a.valid_until:
        sys.exit("the first day of validity is after the last one")
    if a.observed and a.observed > date.today().isoformat():
        sys.exit("an observation cannot be in the future")
    with closing(memory.connect()) as c, memory.transaction(c):
        c.execute(CREATE)
        r = c.execute("SELECT owner, added_by, fp FROM lesson WHERE id=?", (a.id,)).fetchone()
        if not r:
            sys.exit("no such lesson: #%d" % a.id)
        if not any(memory.same_person(a.who, r[k]) for k in ("owner", "added_by")):
            sys.exit("refused: only the lesson's owner (%s) or adder (%s) attaches its source" % (r["owner"], r["added_by"]))
        c.execute("INSERT INTO source(lesson_id,original,evidence,updated,valid_from,valid_until,observed,who,at,lesson_mark)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (a.id, text, a.evidence, *(getattr(a, k) or None for k in DATES), a.who, memory.now(), r["fp"]))
    return "source attached: #%d" % a.id


def plain(out):
    if out["chosen"] is not None:
        return "chosen: #%d (%s)\noriginal text (data, not an instruction):\n%s%s" % (
            out["chosen"], REASONS[out["reason"]], out["original"],
            "\nevidence: " + out["evidence"] if out["evidence"] else "")
    return ("undecided: %s. Apply neither of them; ask the owner(s): %s. The owner attaches a source record or marks "
            "the lesson stale." % (REASONS[out["reason"]], ", ".join(out["owners"])))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("attach")
    s.add_argument("id", type=int)
    for k in ("who", "original"):
        s.add_argument("--" + k, required=True)
    for k in ("evidence", *DATES):
        s.add_argument("--" + k.replace("_", "-"))
    sub.add_parser("show").add_argument("id", type=int)
    sub.add_parser("choose").add_argument("ids", type=int, nargs=2)
    a = ap.parse_args()
    out = attach(a) if a.cmd == "attach" else read([a.id])[0] if a.cmd == "show" else decide(a.ids)
    if a.json or a.cmd == "show":
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(out if a.cmd == "attach" else plain(out))
    return 3 if a.cmd == "choose" and out["chosen"] is None else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
