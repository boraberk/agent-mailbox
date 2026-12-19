"""status_lock_test.py: isolated test of the mailbox write lock in status.py (never touches real mailboxes).

AGENTS_ROOT points at a fresh temporary folder, so the board, the inbox and the lock
(<temp>/tools/status/inbox/.lock/writer.lock) all live there.
Two kinds of writers run at the same time:
  - 6 processes x 25 times `status.py msg deneme ...` (append);
  - 1 "panel" process that 40 times reads the mailbox, adds one line and rewrites the whole file
    (read-modify-write), holding the same lock.
Without the lock the panel's rewrite can drop msg lines; with it no line may be lost.
Run: python -B tools/status_lock_test.py [path of the status.py to test]   (default: the one next to this file)
"""
import json, os, subprocess, sys, tempfile, time

ST = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else
                     os.path.join(os.path.dirname(os.path.abspath(__file__)), "status.py"))
T = tempfile.mkdtemp(prefix="status_lock_")
ENV = dict(os.environ, AGENTS_ROOT=T)
INBOX = os.path.join(T, "tools", "status", "inbox")
os.makedirs(INBOX)
BOX = os.path.join(INBOX, "deneme.jsonl")
lock = os.path.join(INBOX, ".lock", "writer.lock")
NO_LOCK = "mailbox_writer" not in open(ST, encoding="utf-8").read()

PANEL = r'''
import os, sys, time, json
from pathlib import Path
box, lock, mode = sys.argv[1], sys.argv[2], sys.argv[3]
Path(lock).parent.mkdir(parents=True, exist_ok=True)

def take(g):
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                g.seek(0); msvcrt.locking(g.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(g, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            time.sleep(.005)

for i in range(40):
    with open(lock, "a+b", buffering=0) as g:
        if mode == "locked":
            take(g)
        try:
            with open(box, encoding="utf-8") as source:
                old = source.read()
        except FileNotFoundError:
            old = ""
        time.sleep(.01)                                   # window between read and write
        tmp = box + ".tmp"
        with open(tmp, "w", encoding="utf-8") as target:
            target.write(old + json.dumps({"from": "panel", "text": "p%d" % i}) + "\n")
        # Windows can briefly deny a rename while another handle is open.
        # Keep the writer lock and retry only the rename of this same file.
        deadline = time.monotonic() + 1
        while True:
            try:
                os.replace(tmp, box)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32) or time.monotonic() >= deadline:
                    raise
                time.sleep(.02)
    time.sleep(.005)
'''
pf = os.path.join(T, "panel.py"); open(pf, "w", encoding="utf-8").write(PANEL)
WRITER = ("import subprocess,sys\nfor i in range(25):\n"
         "    subprocess.run([sys.executable,'-B',sys.argv[1],'msg','deneme','--from','w'+sys.argv[2],'m%d'%i],"
         "stdout=subprocess.PIPE,check=True,timeout=30)\n")
wf = os.path.join(T, "writer.py"); open(wf, "w", encoding="utf-8").write(WRITER)

t0 = time.time()
ps = [subprocess.Popen([sys.executable, "-B", pf, BOX, lock, "unlocked" if NO_LOCK else "locked"], env=ENV)]
ps += [subprocess.Popen([sys.executable, "-B", wf, ST, str(k)], env=ENV) for k in range(6)]
for p in ps:
    p.wait()
rows = [json.loads(l) for l in open(BOX, encoding="utf-8") if l.strip()]
msg = sum(1 for r in rows if r["from"] != "panel"); npanel = sum(1 for r in rows if r["from"] == "panel")
print("status.py: %s (%s)" % (ST, "unlocked" if NO_LOCK else "locked"))
print("msg lines %d/150, panel lines %d/40, %.1f s, temp %s" % (msg, npanel, time.time() - t0, T))
expected = {("w%d" % k, "m%d" % i) for k in range(6) for i in range(25)}
expected.update(("panel", "p%d" % i) for i in range(40))
ok = (all(p.returncode == 0 for p in ps) and len(rows) == len(expected)
      and {(r["from"], r["text"]) for r in rows} == expected)
print("RESULT:", "no loss" if ok else "LINES LOST")
print("passed %d, failed %d" % (1 if ok else 0, 0 if ok else 1))
sys.exit(0 if ok else 1)
