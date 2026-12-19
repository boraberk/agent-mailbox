"""mail_watch_test.py: isolated tests of the mail watch. Board, mailboxes and watcher state are fakes; AGENTS_ROOT
points at a temporary folder, so no real mailbox or session is touched. Run: python -B tools/mail_watch_test.py
"""
import json, os, sys, tempfile
T = tempfile.mkdtemp(prefix="mailwatch_test_")
os.environ["AGENTS_ROOT"] = T                      # before importing: all state lives in the temp root
with open(os.path.join(T, "settings.json"), "w", encoding="utf-8") as f:
    json.dump({"unwatched_boxes": ["external"]}, f)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mail_watch as mw
ln = mw.ln

ok = bad = 0
def check(name, cond, detail=""):
    global ok, bad
    if cond: ok += 1; print("ok    ", name)
    else: bad += 1; print("FAIL  ", name, detail)

check("state folder is in the temp root", mw.FOLDER.startswith(T) and mw.IDS.startswith(T), mw.FOLDER)
BOARD = [{"name": "deney", "id": "sid-deney"}, {"name": "analiz"}, {"name": "external", "id": "sid-x"},
         {"name": "coordinator", "id": "sid-coord"}]
BOX = {k: ([], 0) for k in ("deney", "analiz", "external", "coordinator", "notlar")}
LIVE = set()
mw.status.entries = lambda: BOARD
ln.status.entries = lambda: BOARD
ln.status.inbox_read = lambda k: BOX.get(k, ([], 0))
ln.mailbox_wait._known = lambda frm: frm != "user"
ln.write_json(ln.TITLES, {"notlar": "Notes session"})
ln.write_json(mw.IDS, {"notlar": "sid-notes", "analiz": ""})
live = lambda k: k in LIVE
def mail(k, text, sender="analiz"):
    msgs, seen = BOX[k]; BOX[k] = (msgs + [{"from": sender, "text": text}], seen)
def boxes(): return sorted(x["box"] for x in mw.list_boxes(live))

check("empty list without mail", mw.list_boxes(live) == [])
mail("deney", "JOB-1-v1 | REQUEST | deney | a job"); mail("external", "JOB-9-v1 | REQUEST | external | x")
l = mw.list_boxes(live)
check("a box with a dead watcher is listed, an unwatched box is not", [x["box"] for x in l] == ["deney"], l)
check("session id from the board", l[0]["session"] == "sid-deney" and l[0]["new"] == 1 and l[0]["total"] == 1, l)
LIVE.add("deney")
check("not listed while its watcher is live (the hook wakes it)", mw.list_boxes(live) == [])
LIVE.discard("deney")
mw.mark("deney", 1)
check("marked mail does not wake again", mw.list_boxes(live) == [])
mail("deney", "thanks")
check("a pure thank-you does not wake", mw.list_boxes(live) == [])
mail("deney", "BLOCKED | deney | decision needed")
check("new real mail is listed again", [(x["box"], x["new"]) for x in mw.list_boxes(live)] == [("deney", 1)])
mw.mark("deney", 3)
BOX["deney"] = (BOX["deney"][0], 3)
mail("notlar", "hello", "user")
l = mw.list_boxes(live)
check("a box without a board entry comes from titles.json, its id from session_ids.json",
      [(x["box"], x["session"], x["title"]) for x in l] == [("notlar", "sid-notes", "Notes session")], l)
mail("analiz", "hi", "user")
check("a box with an empty id has session=null", {x["box"]: x["session"] for x in mw.list_boxes(live)}.get("analiz", 1) is None)
mail("coordinator", "JOB-2-v1 | REQUEST | coordinator | job")
check("coordinator box listed while coord_watch is not running", "coordinator" in boxes())
LIVE.add("coordinator")
check("not listed while coord_watch runs", "coordinator" not in boxes())
mw.mark("deney", 1)
check("a mark never goes back", ln.read_json(mw.STATE, {})["deney"] == 3)
import io, contextlib
b = io.StringIO()
with contextlib.redirect_stdout(b):
    ln.watcher_live = live; rc = mw.main(["list"])
rows = b.getvalue().strip().splitlines()
check("command line: every line is valid JSON", rc == 0 and all(json.loads(s)["box"] for s in rows), rows)
check("log written", os.path.exists(mw.LOG))
b = io.StringIO()
LIVE.update(x["box"] for x in mw.list_boxes(live))
with contextlib.redirect_stdout(b):
    rc = mw.main(["list"])
check('nothing to wake prints "empty"', rc == 0 and b.getvalue().strip() == "empty", b.getvalue())
print("\npassed %d, failed %d  (temp %s)" % (ok, bad, T))
sys.exit(1 if bad else 0)
