r"""login_notifier.py: tells the user when mail arrives for a session that is closed (Windows desktop notification).

Why: a closed chat in the Claude desktop app cannot be woken from outside. A session's own mailbox watcher
(mailbox_wait.py in its Stop hook) only runs while that session is open, and the coordinator's watcher
(coord_watch.py) can only be started from inside the coordinator's chat. After a reboot both are off.

This script starts at Windows login (a Startup shortcut) and checks the mailboxes once a minute. It never calls a
model, never opens a chat and never marks mail as read. If a session's box has new, real mail but that session's
own watcher is not running, it shows a Windows notification such as "New mail: research (2). Open these
sessions in the app." When the user opens the session, it reads its own box and its Stop hook is set up again.

Boxes watched: every board entry (status.py), the boxes in status/login/titles.json and in mailboxes.json (if that
file exists), and the coordinator's box (settings.json "coordinator_box"); not "user", names ending in -test, or settings.json "unwatched_boxes".
For the coordinator's box the user is told only when coord_watch.py is not running.

No repeats: for each box, the mail count at the last notice is kept in status/login/state.json. The same mail is
not announced twice; new mail is announced again. Pure thank-yous and exact repeats are skipped
(mailbox_wait.is_unnecessary()).

Single instance: status/login/notifier.lock holds the process id (pid). If that process is dead, the lock is taken
over. Log: status/login/notifier.log (timestamped). titles.json (box -> session title shown in the app) is
optional and written by hand or by the coordinator.

Use:
  pythonw -B tools/login_notifier.py                 (runs forever; the Startup shortcut runs this)
  python  -B tools/login_notifier.py --once          (one round; prints what it announced)
  python  -B tools/login_notifier.py --once --dry-run   (one round, no notification, state unchanged)
Test: tools/login_notifier_test.py. The notification needs Windows PowerShell 5.1 (WinRT); elsewhere the
notice only goes to the log.
"""
import json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config          # noqa: E402
import status          # noqa: E402
import mailbox_wait    # noqa: E402

FOLDER = os.path.join(status.BOARD, "login")
STATE = os.path.join(FOLDER, "state.json")
LOCK = os.path.join(FOLDER, "notifier.lock")
LOG = os.path.join(FOLDER, "notifier.log")
TITLES = os.path.join(FOLDER, "titles.json")     # box -> session title in the app (optional)
INTERVAL = 60


def log(line):
    os.makedirs(FOLDER, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")


def read_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, type(default)) else default
    except (OSError, ValueError):
        return default


def write_json(p, d):
    import tempfile
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def watched_boxes():
    """board entries + titles.json + the coordinator's box, minus "user", *-test and settings "unwatched_boxes" """
    skip = {"user"} | {k for k in (config.setting("unwatched_boxes", []) or []) if isinstance(k, str)}
    names = {e["name"] for e in status.entries()} | set(read_json(TITLES, {})) | {config.coordinator()}
    if os.path.exists(config.MAILBOXES_FILE):      # mailboxes.json: every box the project knows
        names |= set(config.mailboxes())
    boxes = {status.mapped_name(n) for n in names if n not in skip}
    return sorted(n for n in boxes if n and n not in skip and not n.endswith("-test"))


def coord_watch_count():
    """number of running coord_watch.py watcher processes (the `queue` command excluded), or None if unknown"""
    try:
        if os.name == "nt":
            r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                "@(Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | "
                                "Where-Object { $_.CommandLine -like '*coord_watch.py*' -and "
                                "$_.CommandLine -notlike '*queue*' }).Count"],
                               capture_output=True, text=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode != 0:
                return None
            return int((r.stdout or "").strip() or 0)
        r = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return None
        return sum(1 for l in r.stdout.splitlines() if "coord_watch.py" in l and "queue" not in l)
    except Exception:                          # noqa: BLE001
        return None


def coord_watch_running():
    """is the coordinator's watcher running? When unsure, say yes: no false alarm."""
    n = coord_watch_count()
    return True if n is None else n > 0


def watcher_live(box):
    if box == config.coordinator():
        return coord_watch_running()
    return mailbox_wait.is_live(box)


def real_new(box, last_announced):
    """(total mail, number of real mail not yet announced)"""
    msgs, seen = status.inbox_read(box)
    base = max(seen, last_announced)
    real = [m for i, m in enumerate(msgs[base:]) if not mailbox_wait.is_unnecessary(m, msgs[:base + i])]
    return len(msgs), len(real)


def show_notification(title, text):
    """Windows notification (PowerShell 5.1 WinRT, nothing to install); the texts travel in environment variables"""
    if os.name != "nt":
        return False
    ps = ("$null=[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
          "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
          "$t=$x.GetElementsByTagName('text');$null=$t.Item(0).AppendChild($x.CreateTextNode($env:LN_TITLE));"
          "$null=$t.Item(1).AppendChild($x.CreateTextNode($env:LN_TEXT));"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show("
          "[Windows.UI.Notifications.ToastNotification]::new($x))")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30,
                       env=dict(os.environ, LN_TITLE=title, LN_TEXT=text),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode == 0


def one_round(dry_run=False, notify=show_notification):
    """one scan; returns the list of (box, new, total) announced"""
    d = read_json(STATE, {})
    titles = read_json(TITLES, {})
    news = []
    for box in watched_boxes():
        total, new = real_new(box, d.get(box, 0))
        if not new:
            continue
        if watcher_live(box):
            d[box] = total                   # session open, its own watcher will wake it: nothing to announce
            continue
        news.append((box, new, total))
    if news:
        parts = ["%s (%d)" % (titles.get(k, k), n) for k, n, _ in news]
        title = "Agents: mail for a closed session"
        text = "New mail: " + ", ".join(parts) + ". Open these sessions in the app."
        if dry_run:
            log("dry run: " + text)
        else:
            ok = notify(title, text)
            log("announced: %s (notification %s)" % (", ".join(parts), ok))
            for k, _, total in news:
                d[k] = total
    if not dry_run:
        write_json(STATE, d)
    return news


def _pid_alive(pid):
    try:
        import res                         # res.py's pid_alive works on Windows (access denied counts as alive)
        return res.pid_alive(int(pid))
    except Exception:                      # noqa: BLE001
        return False


def take_lock():
    os.makedirs(FOLDER, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode()); os.close(fd)
            return True
        except FileExistsError:
            try:
                old = open(LOCK).read().strip()
            except OSError:
                old = ""
            if old.isdigit() and _pid_alive(old):
                return False
            try:
                os.remove(LOCK)
            except OSError:
                return False
    return False


def main():
    if "--once" in sys.argv:
        h = one_round(dry_run="--dry-run" in sys.argv)
        print("announced:", h or "nothing")
        return
    if not take_lock():
        log("another instance is running, exiting")
        return
    log("started (pid %d)" % os.getpid())
    try:
        while True:
            try:
                one_round()
            except Exception as e:             # noqa: BLE001 - one failed round must not stop the watcher
                log("round failed: %s" % type(e).__name__)
            time.sleep(INTERVAL)
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass


if __name__ == "__main__":
    main()
