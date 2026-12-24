r"""memory_quality.py: runs the daily quality check of the shared memory (memory.py).

The check itself is done by an EXTERNAL tool (not part of this package; you can write your own). Its contract:
it runs without arguments and prints UTF-8; the first line holds the counts (e.g. "total 22 · problems 2"), each
further line names only an id, an owner and the reasons: "#<id> | <owner> | <reason, reason, ...>".
The tool's path is a setting in settings.json (see config.py):
  "memory_quality_tool": ""   path, relative to ROOT or absolute. Empty = the check is OFF: daily_check() and
                              interim_check() return None and write nothing (run by hand, it prints "no checker").
  "memory_timer_tool": ""     optional second tool, called with `--apply` on every step (e.g. a script that mails
                              the owners of lessons left unverified for more than an hour). Empty = skipped.
This module runs the checker only ONCE A DAY and keeps the result:

  - The day follows the settings.json "timezone" (an IANA name; see config.py for the default). If that day has
    no successful report yet it runs at the first chance; a missed day (machine off, watcher stopped) runs at the
    next start.
  - If the tool is set but missing, or fails, the next check (coord_watch.py's 10-minute step) tries again.
  - On success it writes the one current report atomically to <ROOT>/tools/memory/QUALITY.md (.tmp, then os.replace).
  - Persistent state: <ROOT>/tools/memory/quality_state.json (last good day, last attempt, last error). The same
    error is logged once per day; no warning mail.
  - Time limit 120 s. It does not touch memory records; no model call, no settings change. After a successful
    report, lessons with missing evidence are reported to their owners through memory_evidence.py.

Called by: tools/coord_watch.py (its 10-minute log step) and status.py show (reads only the report header).
Public functions: daily_check(), interim_check(), timer_step(), summary_line().
By hand: python tools/memory_quality.py           (runs if needed today, prints the result)
         python tools/memory_quality.py --force   (runs again even if today already succeeded)
Test:    python -B tools/memory_quality_test.py  (temporary folder; never touches the real report)
"""
import datetime, json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402


def _tool_path(key):
    """tool path from settings.json: "" when empty, relative paths are taken from ROOT"""
    p = str(config.setting(key, "") or "").strip()
    return "" if not p else (p if os.path.isabs(p) else os.path.join(config.ROOT, p))


TOOL = _tool_path("memory_quality_tool")
FOLDER = os.path.join(config.TOOLS, "memory")
REPORT = os.path.join(FOLDER, "QUALITY.md")
STATE = os.path.join(FOLDER, "quality_state.json")
LIMIT = 120
TZ_NAME = str(config.setting("timezone") or "UTC")


def _timezone(name):
    """the IANA zone `name`. Without the zoneinfo database (on Windows when the tzdata package is not installed):
    UTC for "UTC"/"Etc/UTC", otherwise the machine's local time zone."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:                               # noqa: BLE001 - ZoneInfoNotFoundError, ImportError, ValueError
        if name in ("UTC", "Etc/UTC", "Z"):
            return datetime.timezone.utc
        return datetime.datetime.now().astimezone().tzinfo


TZ = _timezone(TZ_NAME)


def now_local():
    return datetime.datetime.now(TZ)


def _read(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_atomic(p, text):
    """unique temporary file + os.replace: two writers never share a .tmp, a reader never sees half a file"""
    import tempfile
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=os.path.basename(p) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, p)
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise


# Short error classes: only these go to the state file and the board (never raw stderr or free text).
ERRORS = {"no_tool": "no checker (tool file not found), will look again at the next check",
          "exit_code": "tool exited with an error code", "timeout": "time limit exceeded",
          "empty_output": "tool printed nothing", "unexpected": "unexpected error"}


def report_of_today(report, day):
    """does QUALITY.md exist with today's date in its header (the success stamp alone is not enough: the file
    may have been deleted)"""
    try:
        with open(report, encoding="utf-8") as f:
            head = f.read(400)
        return ("Date: %s " % day) in head and "\n**" in head
    except OSError:
        return False


class _lock:
    """a single runner: when a manual call and the watcher arrive at once, the second leaves without waiting"""
    def __init__(self, p, stale_after):
        self.p, self.stale_after, self.got = p, stale_after, False
    def __enter__(self):
        os.makedirs(os.path.dirname(self.p), exist_ok=True)
        for _ in range(2):
            try:
                os.close(os.open(self.p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)); self.got = True; break
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.p) > self.stale_after: os.remove(self.p)   # left by a crash
                    else: break
                except OSError:
                    break
        return self.got
    def __exit__(self, *a):
        if self.got:
            try: os.remove(self.p)
            except OSError: pass
        return False


def report_body(output):
    """the part of the report after the date: the counts line and the problem records (interim_check compares it)"""
    s = output.strip().splitlines()
    return "**%s**\n\n%s" % (s[0].strip(), ("```\n%s\n```\n" % "\n".join(s[1:])) if len(s) > 1 else "No problem records.\n")


def report_text(now, tool, output, kind):
    return "# Memory quality check\n\nDate: %s (%s) · tool: %s · %s\n\n%s" % (
        now.strftime("%Y-%m-%d %H:%M"), TZ_NAME, os.path.basename(tool), kind, report_body(output))


def interim_check(tool=TOOL, report=REPORT, state=STATE, now=None, limit=LIMIT):
    """On each 10-minute step of coord_watch.py (when the daily full scan did not run in that step) runs the tool;
    if the output DIFFERS from the current report, QUALITY.md is updated (e.g. a lesson crossed the checker's
    verification threshold). Same output: the file is left alone. No mail, no evidence notice (that happens in the
    daily scan). Errors are silent: the daily scan and the next interim check try again. Returns the log line or None."""
    try:
        now = now or now_local()
        if not tool or not os.path.exists(tool):         # no checker set, or missing: silent
            return None
        with _lock(state + ".lock", limit + 60) as got:
            if not got:
                return None
            try:
                r = subprocess.run([sys.executable, "-B", tool], capture_output=True, timeout=limit, encoding="utf-8",
                                   errors="replace", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            except subprocess.TimeoutExpired:
                return None
            output = (r.stdout or "").strip()
            if r.returncode != 0 or not output:
                return None
            try:
                with open(report, encoding="utf-8") as f:
                    old = f.read()
            except OSError:
                old = ""
            if old.endswith(report_body(output)):
                return None                                   # no change: leave the file alone
            _write_atomic(report, report_text(now, tool, output, "interim check"))
            d = _read(state, {})
            if isinstance(d, dict):
                d["last_interim_update"] = now.strftime("%Y-%m-%d %H:%M:%S")
                _write_atomic(state, json.dumps(d, ensure_ascii=False, indent=1))
            return "memory quality (interim check, changed): %s" % output.splitlines()[0].strip()[:200]
    except Exception as e:                          # noqa: BLE001
        return "memory quality (interim check): %s (%s)" % (ERRORS["unexpected"], type(e).__name__)


TIMER_TOOL = _tool_path("memory_timer_tool")
TIMER_LIMIT = 60


def _apply(tool, label, key, state, limit, now):
    """Calls the external tool once with `--apply`. Skipped silently when the tool is not set or missing. Each tool
    has its own lock, so two calls never overlap. Only a non-empty summary that differs from the last one goes to
    the log; an error is logged once with its short class. Its mail counts as automatic: status.py msg refuses it with
    exit code 75 while the recipient is away (away.py), so the tool must not note it as sent. De-duplication and sending are the tool's job.
    Never raises."""
    try:
        if not tool or not os.path.exists(tool):
            return None
        now = now or now_local()
        with _lock(state + "." + key + ".lock", limit + 60) as got:
            if not got:
                return None
            d = _read(state, {})
            d = d if isinstance(d, dict) else {}
            try:
                r = subprocess.run([sys.executable, "-B", tool, "--apply"], capture_output=True, timeout=limit,
                                   encoding="utf-8", errors="replace",
                                   env=dict(os.environ, PYTHONIOENCODING="utf-8", AGENT_MAIL_AUTO="1"))
                summary = " / ".join(l.strip() for l in (r.stdout or "").splitlines() if l.strip())[:240]
                line = ("%s: %s" % (label, summary)) if r.returncode == 0 and summary else (
                    None if r.returncode == 0 else "%s: %s (%d)" % (label, ERRORS["exit_code"], r.returncode))
            except subprocess.TimeoutExpired:
                line = "%s: %s" % (label, ERRORS["timeout"])
            d["last_" + key] = now.strftime("%Y-%m-%d %H:%M:%S")
            repeat = line is not None and d.get("last_" + key + "_line") == line
            if line is not None:
                d["last_" + key + "_line"] = line
            _write_atomic(state, json.dumps(d, ensure_ascii=False, indent=1))
            return None if (line is None or repeat) else line
    except Exception as e:                          # noqa: BLE001
        return "%s: %s (%s)" % (label, ERRORS["unexpected"], type(e).__name__)


def timer_step(tool=TIMER_TOOL, state=STATE, limit=TIMER_LIMIT, now=None):
    """on every 10-minute step, even when the report did not change: settings.json "memory_timer_tool" --apply
    (e.g. a tool that mails the owners of lessons unverified for more than an hour). None when not set."""
    return _apply(tool, "timer notice", "timer", state, limit, now)


def _default_notify(output):
    import memory_evidence                       # report missing evidence to the lesson owners
    return memory_evidence.notify(output)


def daily_check(tool=TOOL, report=REPORT, state=STATE, now=None, force=False, limit=LIMIT, notify=_default_notify):
    """Runs the tool when today (in the configured time zone) has no valid report yet. Returns the single log line,
    or None when there is nothing to log (no checker set, today's report exists, the same error class was already
    logged today, or another call is running). Never raises."""
    if not tool:                                      # settings.json "memory_quality_tool" empty: feature off
        return None
    try:
        now = now or now_local()
        day = now.strftime("%Y-%m-%d")
        d0 = _read(state, {})
        if not force and isinstance(d0, dict) and d0.get("last_good_day") == day and report_of_today(report, day):
            return None
        with _lock(state + ".lock", limit + 60) as got:
            if not got:
                return None                                   # the other call is running; it will write
            d = _read(state, {})
            if not isinstance(d, dict):
                d = {}
            if not force and d.get("last_good_day") == day and report_of_today(report, day):
                return None                                   # the other call finished while we waited
            d["last_attempt"] = now.strftime("%Y-%m-%d %H:%M:%S")
            cls, code = None, None
            if not os.path.exists(tool):
                cls = "no_tool"
            else:
                try:
                    r = subprocess.run([sys.executable, "-B", tool], capture_output=True, timeout=limit,
                                       encoding="utf-8", errors="replace",
                                       env=dict(os.environ, PYTHONIOENCODING="utf-8"))
                    output = (r.stdout or "").strip()
                    if r.returncode != 0:
                        cls, code = "exit_code", r.returncode
                    elif not output:
                        cls = "empty_output"
                    else:
                        lines = output.splitlines()
                        _write_atomic(report, report_text(now, tool, output, "daily full scan"))
                        d.update(last_good_day=day, last_success=d["last_attempt"], last_error=None,
                                 last_error_day=None, last_error_code=None)
                        _write_atomic(state, json.dumps(d, ensure_ascii=False, indent=1))
                        line = "memory quality: %s (report %s)" % (lines[0].strip()[:200], report)
                        try:                          # the report is saved; a notification error does not undo it
                            extra = notify(output) if notify else None
                        except Exception as e:        # noqa: BLE001
                            extra = "missing evidence notice: unexpected error (%s)" % type(e).__name__
                        return line + ("\n" + extra if extra else "")
                except subprocess.TimeoutExpired:
                    cls = "timeout"
            repeat = d.get("last_error") == cls and d.get("last_error_day") == day
            d.update(last_error=cls, last_error_day=day, last_error_code=code)
            _write_atomic(state, json.dumps(d, ensure_ascii=False, indent=1))
            return None if repeat else "memory quality: %s%s" % (ERRORS[cls], " (%d)" % code if code is not None else "")
    except Exception as e:                          # noqa: BLE001 - the calling watcher must not fall over
        return "memory quality: %s (%s)" % (ERRORS["unexpected"], type(e).__name__)


def summary_line(report=REPORT, state=STATE):
    """for status.py show: '== Memory quality (QUALITY.md, date) ==' and the report's counts line; without a
    report, the state; None when there is neither."""
    try:
        with open(report, encoding="utf-8") as f:
            lines = [l.strip() for l in f.read().splitlines() if l.strip()]
        date = next((l for l in lines if l.startswith("Date:")), "Date: ?").split("·")[0][5:].strip()
        counts = next((l.strip("*") for l in lines if l.startswith("**")), "?")
        extra = ""
        d = _read(state, {})
        if isinstance(d, dict) and d.get("last_error") and d.get("last_error_day") == now_local().strftime("%Y-%m-%d"):
            extra = "\n   (today's attempt: %s)" % ERRORS.get(d["last_error"], "error")
        return "== Memory quality (QUALITY.md, %s) ==\n%s%s" % (date, counts, extra)
    except OSError:
        d = _read(state, {})
        if isinstance(d, dict) and d.get("last_error"):
            return "== Memory quality ==\n   no report yet: %s" % ERRORS.get(d["last_error"], "error")
        return None


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not TOOL:
        print("no checker: \"memory_quality_tool\" is empty in settings.json (see config.py); nothing done")
    else:
        print(daily_check(force="--force" in sys.argv) or "already succeeded today (or the same error was already logged)")
