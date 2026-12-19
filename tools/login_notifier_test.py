"""login_notifier_test.py: isolated tests of the login notifier. Board, mailboxes and the notification are fakes;
AGENTS_ROOT points at a temporary folder, so no real mailbox or Windows notification is touched.
Run: python -B tools/login_notifier_test.py
"""
import json, os, sys, tempfile
T = tempfile.mkdtemp(prefix="login_test_")
os.environ["AGENTS_ROOT"] = T                      # before importing: all state lives in the temp root
with open(os.path.join(T, "settings.json"), "w", encoding="utf-8") as f:
    json.dump({"unwatched_boxes": ["external"]}, f)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import login_notifier as ln

ok = bad = 0
def check(name, cond, detail=""):
    global ok, bad
    if cond: ok += 1; print("ok    ", name)
    else: bad += 1; print("FAIL  ", name, detail)

check("state folder is in the temp root", ln.FOLDER.startswith(T), ln.FOLDER)
# fake world
BOARD = ["arastirma", "deney", "external", "lokal-test", "analiz"]
BOX = {k: ([], 0) for k in BOARD + ["coordinator"]}
LIVE = set(); COORD = [True]
ln.status.entries = lambda: [{"name": n} for n in BOARD]
ln.status.inbox_read = lambda k: BOX.get(k, ([], 0))
ln.mailbox_wait.is_live = lambda k: k in LIVE
ln.mailbox_wait._known = lambda frm: frm != "user"
ln.coord_watch_running = lambda: COORD[0]
NOTICES = []
def notify(t, m): NOTICES.append(m); return True
def rnd(): return ln.one_round(notify=notify)
def mail(k, text, sender="analiz"):
    msgs, seen = BOX[k]; BOX[k] = (msgs + [{"from": sender, "text": text}], seen)

check("unwatched and -test boxes skipped, coordinator watched",
      ln.watched_boxes() == ["analiz", "arastirma", "coordinator", "deney"], ln.watched_boxes())
check("empty boxes: nothing announced", rnd() == [] and not NOTICES)
mail("deney", "JOB-1400-v1 | REQUEST | deney | a job")
h = rnd()
check("real mail for a closed session: one notification", h and h[0][0] == "deney" and len(NOTICES) == 1, h)
check("no second notice for the same mail", rnd() == [] and len(NOTICES) == 1)
mail("deney", "JOB-1401-v1 | REQUEST | deney | second job")
check("new mail is announced again", rnd() and len(NOTICES) == 2)
mail("arastirma", "thanks", sender="deney")
check("a pure thank-you is not news", rnd() == [] and len(NOTICES) == 2)
LIVE.add("analiz"); mail("analiz", "JOB-1402-v1 | REQUEST | analiz | job", sender="deney")
check("no notice when the session's own watcher is live", rnd() == [] and len(NOTICES) == 2)
LIVE.discard("analiz")
check("no late notice after the watcher stops (seen while live)", rnd() == [])
mail("coordinator", "JOB-1403-v1 | REQUEST | coordinator | job")
check("coordinator: no notice while coord_watch runs", rnd() == [])
mail("coordinator", "JOB-1404-v1 | REQUEST | coordinator | job 2"); COORD[0] = False
h = rnd()
check("coordinator: notice when coord_watch is off", h and h[0][0] == "coordinator", h)
msgs, _ = BOX["deney"]; BOX["deney"] = (msgs, len(msgs))
mail("deney", "JOB-1405-v1 | REQUEST | deney | third job")
h = rnd()
check("after the session read its box only new mail counts", h and h[0][1] == 1, h)
n = len(NOTICES); mail("deney", "JOB-1406-v1 | REQUEST | deney | fourth")
ln.one_round(dry_run=True, notify=notify)
check("--dry-run: no notice, state unchanged", len(NOTICES) == n and rnd() and len(NOTICES) == n + 1)
with open(os.path.join(T, "mailboxes.json"), "w", encoding="utf-8") as f:
    json.dump(["belge", "external"], f)
check("mailboxes.json adds known boxes (unwatched still skipped)",
      "belge" in ln.watched_boxes() and "external" not in ln.watched_boxes(), ln.watched_boxes())
os.remove(os.path.join(T, "mailboxes.json"))
# single-instance lock
check("first lock is taken", ln.take_lock())
check("second instance cannot take a lock held by a live pid", not ln.take_lock())
open(ln.LOCK, "w").write("999999")
check("a lock of a dead pid is taken over", ln.take_lock())
os.remove(ln.LOCK)
print("\npassed %d, failed %d  (temp folder %s)" % (ok, bad, T))
sys.exit(1 if bad else 0)
