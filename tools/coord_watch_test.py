"""coord_watch_test.py: isolated tests of coord_watch.py, mailbox_wait.py filtering and status.py basics.
AGENTS_ROOT points at a temporary folder; real mailboxes are never touched. Run: python -B tools/coord_watch_test.py
"""
import io, json, os, subprocess, sys, tempfile, time, contextlib
T = tempfile.mkdtemp(prefix="coord_watch_test_")
os.environ["AGENTS_ROOT"] = T                      # before importing: all state lives in the temp root
with open(os.path.join(T, "settings.json"), "w", encoding="utf-8") as f:
    json.dump({"dispatch_senders": ["user"], "unwatched_boxes": ["external"]}, f)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import coord_watch as cw
st, mbw = cw.status, cw.mailbox_wait
ENV = dict(os.environ, AGENTS_ROOT=T)

ok = bad = 0
def check(name, cond, detail=""):
    global ok, bad
    if cond: ok += 1; print("ok    ", name)
    else: bad += 1; print("FAIL  ", name, detail)

def cli(*args):
    r = subprocess.run([sys.executable, "-B", os.path.join(HERE, "status.py")] + list(args),
                       capture_output=True, text=True, encoding="utf-8", env=ENV)
    return r.returncode, r.stdout + r.stderr

check("board and dispatch folders are in the temp root", st.BOARD.startswith(T) and cw.DISPATCH.startswith(T))
# status.py basics through the command line
rc, out = cli("set", "lab", "--state", "busy", "--job", "a job", "--id", "sid-lab")
check("status set", rc == 0 and os.path.exists(st.path_of("lab")), out)
rc, out = cli("code", "lab")
check("status code prints an ASCII job code", rc == 0 and out.strip() == "JOB-1-LAB-v1", out)
rc, out = cli("msg", "lab", "--from", "user", "JOB-1-LAB-v1 | REQUEST | lab | please look")
check("status msg writes the box", rc == 0 and len(st.inbox_read("lab")[0]) == 1, out)
rc, out = cli("code", "research")
check("the next code is one above the highest in the mailboxes", out.strip() == "JOB-2-RESEARCH-v1", out)
rc, out = cli("set", "lab", "--state", "blocked", "--job", "JOB-1-LAB-v1 | [USER DECISION]", "--progress", "A or B?")
d = st.load(st.path_of("lab"))
check("an open user decision gets a decision_id", rc == 0 and len(d.get("decision_id", "")) == 16, d)
rc, out = cli("show")
check("status show lists the entry and the unread mail", rc == 0 and "lab" in out and "UNREAD MAIL" in out, out)

# mailbox_wait filter
for b in ("lab", "analysis"):
    open(os.path.join(st.INBOX, b + ".jsonl"), "a").close()
line = {"from": "analysis", "text": "JOB-5-v1 | RESULT | lab | done"}
check("a pure thank-you from a known agent is unnecessary", mbw.is_unnecessary({"from": "analysis", "text": "Thanks!"}, []))
check("thank-you from the user is never filtered", not mbw.is_unnecessary({"from": "user", "text": "thanks"}, []))
check("'ok, stop the job' wakes", not mbw.is_unnecessary({"from": "analysis", "text": "ok, stop the job"}, []))
check("an exact repeat of a job-coded RESULT is unnecessary", mbw.is_unnecessary(line, [line]))
check("BLOCKED is never filtered", not mbw.is_unnecessary({"from": "analysis", "text": "thanks BLOCKED"}, []))
check("a room note is never filtered", not mbw.is_unnecessary({"from": "analysis", "text": "ok", "id": "room:1"}, []))
check("the coordinator's box is skipped by mailbox_wait", "coordinator" in mbw.skipped_boxes()
      and "external" in mbw.skipped_boxes())

# dispatch
state = {}
check("first sight of the boxes queues nothing", cw.scan_dispatch(state) == 0 and state.get("lab") == 1, state)
cli("msg", "lab", "--from", "user", "please answer")
cli("msg", "lab", "--from", "analysis", "a note between sessions")
cli("msg", "external", "--from", "user", "for another tool")
cli("msg", "lab", "--from", "analysis", "--id", "room:7", "room note")
check("user mail and room notes are queued, session mail and unwatched boxes are not",
      cw.scan_dispatch(state) == 2, cw.queue_pending())
rows, done = cw.queue_pending()
check("queue rows carry the session id", rows[0]["box"] == "lab" and rows[0]["sid"] == "sid-lab", rows)
b = io.StringIO()
with contextlib.redirect_stdout(b):
    cw.print_queue()
check("queue prints and marks done", "please answer" in b.getvalue() and cw.queue_pending()[1] == 2, b.getvalue())
os.makedirs(mbw.WAIT_DIR, exist_ok=True)
with open(os.path.join(mbw.WAIT_DIR, "lab.json"), "w") as f:
    json.dump({"beat": time.time()}, f)
cli("msg", "lab", "--from", "user", "while its watcher is live")
check("a box with its own live watcher is not dispatched", cw.scan_dispatch(state) == 0)
json.dump({"boxes": ["lab"]}, open(cw.COVER, "w"))
cw.scan_dispatch(state)
cli("msg", "lab", "--from", "analysis", "covered box mail")
check("a covered box queues every real message", cw.scan_dispatch(state) == 1)
os.remove(cw.COVER)

# heartbeat and hourly mail watch
check("no heartbeat file: no warning", cw.heartbeat_check({}) is None)
os.makedirs(os.path.dirname(cw.HEARTBEAT), exist_ok=True)
open(cw.HEARTBEAT, "w").write(str(int(time.time() - 4 * 3600)))
s = {}
w = cw.heartbeat_check(s)
check("an old heartbeat warns once", w and "has not run" in w and cw.heartbeat_check(s) is None, w)
cw.mail_watch.list_boxes = lambda: [{"box": "lab", "session": "sid-lab", "new": 1},
                                    {"box": "analysis", "session": None, "new": 2}]
s = {}
check("mail watch returns sessions with a known id", [x["box"] for x in cw.mail_watch_check(s)] == ["lab"])
check("mail watch runs at most once an hour", cw.mail_watch_check(s) == [])
check("optional memory step never raises", isinstance(cw.memory_quality_step(), list))
print("\npassed %d, failed %d  (temp %s)" % (ok, bad, T))
sys.exit(1 if bad else 0)
