"""run_tests.py: runs every test of the toolkit and prints one line per test file plus the totals.

Every test sets AGENTS_ROOT to its own temporary folder, so running them never touches live state
(board, mailboxes, resource book, memory database). This runner also starts each test with AGENTS_ROOT set to a
fresh temporary folder, as a second guard.

Use:  python run_tests.py            (all tests)
      python run_tests.py memory     (only test files whose name contains "memory")
Exit codes: 0 for success, 1 for test failures, 2 for bad arguments or no matching tests.
"""
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "tools")
COUNT = [re.compile(r"passed (\d+), failed (\d+)"),            # most tests
         re.compile(r"(\d+) passed, (\d+) failed"),            # memory tests
         re.compile(r"Ran (\d+) tests?")]                       # unittest


def counts(out):
    """(passed, failed) read from a test's output, or None when it prints no count"""
    for rx in COUNT[:2]:
        m = rx.findall(out)
        if m:
            p, f = m[-1]
            return int(p), int(f)
    m = COUNT[2].findall(out)
    if m:
        n = int(m[-1])
        fm = re.search(r"FAILED \((?:failures=(\d+))?(?:, )?(?:errors=(\d+))?", out)
        failed = sum(int(x) for x in fm.groups() if x) if fm else 0
        return n - failed, failed
    lines = out.splitlines()                                    # res_selftest.py: one "ok ..." / "FAIL ..." per check
    p = sum(1 for l in lines if l.startswith("ok "))
    f = sum(1 for l in lines if l.startswith("FAIL"))
    return (p, f) if p or f else None


def main(argv):
    if len(argv) > 1:
        print("Usage: python run_tests.py [FILTER]", file=sys.stderr)
        return 2
    pick = argv[0] if argv else ""
    files = sorted(f for f in os.listdir(TOOLS)
                   if (f.endswith("_test.py") or f == "res_selftest.py") and pick in f)
    if not files:
        print("No test files matched the filter.", file=sys.stderr)
        return 2
    total_p = total_f = bad_files = 0
    for f in files:
        env = dict(os.environ, AGENTS_ROOT=tempfile.mkdtemp(prefix="run_tests_"), PYTHONDONTWRITEBYTECODE="1")
        t0 = time.time()
        r = subprocess.run([sys.executable, "-B", os.path.join(TOOLS, f)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, cwd=HERE, timeout=900)
        out = r.stdout + r.stderr
        c = counts(out)
        good = r.returncode == 0 and (c is None or c[1] == 0)
        if c:
            total_p += c[0]; total_f += c[1]
        if not good:
            bad_files += 1
        print("%-26s %-4s %s  (%.1f s)" % (f, "ok" if good else "FAIL",
                                          "passed %d, failed %d" % c if c else "exit %d" % r.returncode,
                                          time.time() - t0))
        if not good:
            print("   " + "\n   ".join(out.strip().splitlines()[-15:]))
    print("\n%d test files: %d ok, %d failed; checks: passed %d, failed %d"
          % (len(files), len(files) - bad_files, bad_files, total_p, total_f))
    return 1 if bad_files else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
