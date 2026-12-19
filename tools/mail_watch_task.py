r"""mail_watch_task.py: first step of an hourly "mail watch" scheduled task in the agent app.

Why: the coordinator's watcher (coord_watch.py) can only start from inside the coordinator's chat. After a restart,
or while that chat sits idle, it is not running, and then no session is woken by mail for hours. A scheduled task of
the Claude desktop app starts with the app and can message sessions. The task runs this script first:
  - It writes a heartbeat: tools/status/mailwatch/task_heartbeat.txt (time of the last run, seconds). coord_watch.py
    warns the coordinator once if the heartbeat is older than 3 hours ("the task may be switched off").
  - It checks whether coord_watch.py is running. If it is, the task does nothing else (the watcher does the hourly
    mail check). If it is not, or this cannot be told, the task wakes sessions with `mail_watch.py list` and also
    wakes the coordinator so it restarts its watcher.

Output (one line):
  watcher-running
  watcher-missing <the coordinator's session id, or "no-id">
No model is called. It only writes the heartbeat file and the mail_watch log.
Test: python -B tools/mail_watch_task_test.py
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config        # noqa: E402
import mail_watch    # noqa: E402

HEARTBEAT = os.path.join(mail_watch.FOLDER, "task_heartbeat.txt")


def write_heartbeat(now=None):
    os.makedirs(mail_watch.FOLDER, exist_ok=True)
    tmp = HEARTBEAT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(str(int(now or time.time())))
    os.replace(tmp, HEARTBEAT)


def watcher_running():
    """True / False; None when it cannot be told (the task treats that as 'missing': a needless wake is better
    than missed mail)"""
    n = mail_watch.ln.coord_watch_count()
    return None if n is None else n > 0


def coordinator_id():
    """board entry, else session_ids.json (the same source mail_watch uses)"""
    try:
        return mail_watch.session_id(config.coordinator()) or "no-id"
    except Exception:   # noqa: BLE001
        return "no-id"


def main():
    write_heartbeat()
    running = watcher_running()
    mail_watch.log("task: watcher %s" % {True: "running", False: "missing", None: "unknown"}[running])
    print("watcher-running" if running else "watcher-missing " + coordinator_id())


if __name__ == "__main__":
    main()
