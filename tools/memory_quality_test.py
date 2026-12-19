"""memory_quality_test.py: isolated tests for memory_quality.py (temporary folder; never touches the real report).
Run: python -B tools/memory_quality_test.py   (AGENTS_ROOT is set to a temporary folder)
"""
import datetime, json, os, sys, tempfile
T = tempfile.mkdtemp(prefix="memory_quality_test_")
os.environ["AGENTS_ROOT"] = T                        # never touch the live root's data (set before the import)
with open(os.path.join(T, "settings.json"), "w", encoding="utf-8") as f:
    json.dump({"timezone": "UTC"}, f)                # deterministic day boundaries
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memory_quality as mq

TOOL, REPORT, STATE = (os.path.join(T, n) for n in ("tool.py", "QUALITY.md", "state.json"))
ok = bad = 0


def check(name, cond, detail=""):
    global ok, bad
    if cond: ok += 1; print("ok   ", name)
    else: bad += 1; print("FAIL ", name, detail)


def tool(body):
    with open(TOOL, "w", encoding="utf-8") as f:
        f.write("import sys, time\nsys.stdout.reconfigure(encoding='utf-8')\n" + body)


def day(d, hour=9):
    return datetime.datetime(2026, 12, d, hour, 0, tzinfo=mq.TZ)


def run(now, **k):
    return mq.daily_check(tool=TOOL, report=REPORT, state=STATE, now=now, limit=3, notify=None, **k)


def state():
    return json.load(open(STATE, encoding="utf-8"))


# 0) no checker configured (empty path): feature off, no file written
check("no checker set: None, no files", mq.TOOL == "" and mq.daily_check(tool="", report=REPORT, state=STATE,
      now=day(13, 8), limit=3, notify=None) is None and not os.path.exists(STATE)
      and mq.interim_check(tool="", report=REPORT, state=STATE, now=day(13, 8)) is None
      and mq.timer_step(tool="", state=STATE, now=day(13, 8)) is None)
check("default data path under the temporary root", mq.REPORT.startswith(T))
check("time zone from settings.json (UTC)", mq.TZ_NAME == "UTC" and day(13).utcoffset() == datetime.timedelta(0))
check("unknown time zone falls back without error", mq._timezone("Nowhere/Zone") is not None)
# 1) tool missing: logged once, not again the same day, no report
s1 = run(day(13, 9)); s2 = run(day(13, 9))
check("tool missing: one line, no repeat warning", s1 and "no checker" in s1 and s2 is None and not os.path.exists(REPORT), (s1, s2))
check("summary: shows the state when there is no report", "no report yet" in (mq.summary_line(REPORT, STATE) or ""))
# 2) the tool fails: logged, no report, no last good day
tool("print('x'); sys.stderr.write('SECRET_PATH C:/x/y token-like detail'); sys.exit(3)")
s = run(day(13, 10))
check("exit code logged (short class)", s and "error code (3)" in s and "last_good_day" not in state(), s)
check("same error not logged twice the same day", run(day(13, 10)) is None)
# 3) slow tool: time limit
tool("time.sleep(10); print('late')")
s = run(day(13, 11))
check("time limit", s and "time limit" in s, s)
# 4) empty output
tool("pass")
s = run(day(13, 11))
check("empty output is not a success", s and "printed nothing" in s and not os.path.exists(REPORT), s)
# 5) success: atomic report, persistent day, UTF-8 output
tool("print('total 22 · problems 2 · no evidence 1')\nprint('#6 experiment: evidence file missing')\nprint('#9 coordinator: unverified for 30 days')")
s = run(day(13, 12))
rep = open(REPORT, encoding="utf-8").read()
check("success: report written", s and "total 22" in s and "**total 22 · problems 2 · no evidence 1**" in rep and "#6 experiment" in rep, (s, rep))
check("success: last good day kept, error cleared", state().get("last_good_day") == "2026-12-13" and not state().get("last_error"))
check("no .tmp file left", not [f for f in os.listdir(T) if f.endswith(".tmp")])
check("summary line shows the report header", "total 22 · problems 2" in mq.summary_line(REPORT, STATE) and "2026-12-13 12:00" in mq.summary_line(REPORT, STATE))
# 6) no second run the same day
tool("raise SystemExit('should not have run')")
check("no second run the same day", run(day(13, 23)) is None)
# 7) error the next day: the old report stays
s = run(day(14, 0))
check("next-day error: old report kept", s and "error code" in s and "total 22" in open(REPORT, encoding="utf-8").read(), s)
# 8) missed days: runs at the first chance on the 17th
tool("print('total 25 · problems 0')")
s = run(day(17, 7))
check("after missed days runs at the first chance, clean report", s and "total 25" in s and "No problem records" in open(REPORT, encoding="utf-8").read()
      and state()["last_good_day"] == "2026-12-17", s)
# 9) --force runs again the same day
tool("print('total 26 · problems 0')")
check("force", "total 26" in (run(day(17, 8), force=True) or ""))
# 10) day boundary in the configured zone (UTC): 23:30 UTC is still the same day
utc = datetime.datetime(2026, 12, 17, 23, 30, tzinfo=datetime.timezone.utc).astimezone(mq.TZ)
check("day boundary follows the configured zone", utc.strftime("%Y-%m-%d") == "2026-12-17")
# 11) a broken state file does not break it
open(STATE, "w").write("{broken")
s = run(day(18, 9))
check("keeps working with a broken state file", s and "total 26" in s, s)

# --- robustness ---
import threading
check("raw stderr not written to the state file", "SECRET_PATH" not in open(STATE, encoding="utf-8").read() if os.path.exists(STATE) else True)
# 12) success stamp present but today's report deleted: runs again
tool("print('total 30 · problems 0')")
run(day(20, 9))
os.remove(REPORT)
s = run(day(20, 10))
check("missing report: retries despite the stamp", s and "total 30" in s and os.path.exists(REPORT), s)
# 13) report belongs to another day (old manual copy): runs again
open(REPORT, "w", encoding="utf-8").write("# Memory quality check\n\nDate: 2026-12-19 09:00 (UTC)\n\n**old**\n")
s = run(day(20, 11))
check("report from another day: retries", s and "total 30" in s, s)
# 14) a valid report of today exists: no second run
check("valid report of today: no repeat", run(day(20, 12)) is None)
# 15) two calls at once: the tool runs once, no .tmp left, report valid
COUNTER = os.path.join(T, "counter.txt")
tool("open(r'%s','a').write('x')\ntime.sleep(1.5)\nprint('total 31 · problems 0')" % COUNTER)
results = []
ts = [threading.Thread(target=lambda: results.append(run(day(21, 9)))) for _ in range(4)]
[t.start() for t in ts]; [t.join() for t in ts]
n = len(open(COUNTER).read())
check("4 concurrent calls run the tool once", n == 1 and sum(1 for x in results if x and "total 31" in x) == 1, (n, results))
check("no .tmp or lock left after concurrency", not [f for f in os.listdir(T) if f.endswith(".tmp") or f.endswith(".lock")], os.listdir(T))
check("report valid after concurrency", mq.report_of_today(REPORT, "2026-12-21"))
# 16) a stale lock left by a crash is cleaned up
open(STATE + ".lock", "w").close(); os.utime(STATE + ".lock", (1, 1))
tool("print('total 32 · problems 0')")
check("stale lock cleaned up", "total 32" in (run(day(22, 9)) or ""))


# --- interim check (every 10 minutes, only on change) ---
def interim(now):
    return mq.interim_check(tool=TOOL, report=REPORT, state=STATE, now=now, limit=3)


m0 = os.path.getmtime(REPORT); os.utime(REPORT, (m0 - 100, m0 - 100)); m0 = os.path.getmtime(REPORT)
check("interim: same output -> None, file untouched", interim(day(22, 10)) is None and os.path.getmtime(REPORT) == m0)
tool("print('total 32 · problems 1')\nprint('#5 | research | unverified for 1 hour')")
s = interim(day(22, 11))
rep = open(REPORT, encoding="utf-8").read()
check("interim: report updated on change, kind 'interim check'", s and "changed" in s and "problems 1" in s
      and "interim check" in rep and "#5 | research | unverified for 1 hour" in rep and "Date: 2026-12-22 11:00" in rep, (s, rep))
check("interim: board summary shows the new counts", "problems 1" in mq.summary_line(REPORT, STATE))
check("interim: daily success stamp unchanged", state()["last_good_day"] == "2026-12-22"
      and state().get("last_interim_update") == "2026-12-22 11:00:00")
check("interim: same output not written twice", interim(day(22, 11)) is None)
check("after an interim check today's report is still valid (no repeat of the daily scan)", run(day(22, 12)) is None)
tool("print('x'); sys.exit(4)")
m1 = os.path.getmtime(REPORT)
check("interim: silent on tool error, report kept", interim(day(22, 13)) is None and os.path.getmtime(REPORT) == m1)
tool("time.sleep(10)")
check("interim: silent on timeout", interim(day(22, 13)) is None)
tool("print('total 33 · problems 0')")
open(STATE + ".lock", "w").close()
check("interim: skips while the lock is held (daily scan running)", interim(day(22, 14)) is None
      and "problems 1" in open(REPORT, encoding="utf-8").read())
os.remove(STATE + ".lock")
s = run(day(23, 9))
check("next day the daily full scan runs again", s and "total 33" in s and "daily full scan" in open(REPORT, encoding="utf-8").read(), s)

# --- timer step (every step, independent of the report) ---
TA = os.path.join(T, "timer.py")
def timer(): return mq.timer_step(tool=TA, state=STATE, limit=3, now=day(24, 9))
check("timer tool missing: skipped", timer() is None)
CNT = os.path.join(T, "timer_count.txt")
open(TA, "w", encoding="utf-8").write("import sys,time\nsys.stdout.reconfigure(encoding='utf-8')\nassert sys.argv[1:]==['--apply']\n"
                                      "open(r'%s','a').write('x')\ntime.sleep(0.8)\nprint('notified #31->experiment')\n" % CNT)
s = timer()
check("called with --apply, summary goes to the log", s == "timer notice: notified #31->experiment", s)
check("same summary not logged again (tool still runs)", timer() is None and len(open(CNT).read()) == 2)
open(TA, "w", encoding="utf-8").write("print('')\n")
check("empty summary: no log line", timer() is None)
open(TA, "w", encoding="utf-8").write("import sys; sys.exit(5)\n")
s = timer()
check("exit code as a short class", s and "error code (5)" in s, s)
check("same error not logged twice", timer() is None)
open(TA, "w", encoding="utf-8").write("import time; time.sleep(10)\n")
check("time limit", "time limit" in (timer() or ""))
open(CNT, "w").close()
open(TA, "w", encoding="utf-8").write("import time\nopen(r'%s','a').write('x')\ntime.sleep(1.5)\nprint('done')\n" % CNT)
ts = [threading.Thread(target=timer) for _ in range(4)]; [t.start() for t in ts]; [t.join() for t in ts]
check("4 concurrent calls run the tool once (single runner, no double send)", len(open(CNT).read()) == 1, open(CNT).read())
check("timer step does not change the daily report / success stamp", state()["last_good_day"] == "2026-12-23")
print("\n%d passed, %d failed  (temporary folder %s)" % (ok, bad, T))
sys.exit(1 if bad else 0)
