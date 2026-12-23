"""Tests of start_outside_job.py. Run python -B tools/start_outside_job_test.py. Starts only its own short children.

A copy of this file runs in a new Windows job without the breakaway right, like the job of a scheduled task. There the
ordinary way must fail and the tool must work. Then the real helper runs with one cmdlet replaced by a faulty one.
Only a small made-up environment is written to the temporary folder, never the real one.
"""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import start_outside_job as tool

PYTHON = getattr(sys, "_base_executable", None) or sys.executable   # a venv launcher would add a job of its own


def kernel():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.IsProcessInJob.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    k.CreateJobObjectW.restype = ctypes.c_void_p
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    return k


def facts():
    k, job, session = kernel(), ctypes.c_int(), ctypes.c_uint32()
    k.IsProcessInJob(k.GetCurrentProcess(), None, ctypes.byref(job))
    k.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    return {"job": bool(job.value), "session": session.value, "admin": bool(ctypes.windll.shell32.IsUserAnAdmin()),
            "env": dict(os.environ), "cwd": os.getcwd()}


def child(out, code, *rest):
    """Report what this process may do, then exit with the wanted code."""
    try:
        subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe"), "/c", "exit 0"], timeout=20,
                       stdin=subprocess.DEVNULL, capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB)
        detach = "allowed"
    except OSError as exc:
        detach = "winerror %s" % exc.winerror
    Path(out).write_text(json.dumps(dict(facts(), detach=detach, rest=rest)), encoding="utf-8")
    sys.exit(int(code))


def command(out, code):
    return [PYTHON, "-B", "-X", "utf8", str(Path(__file__).resolve()), "--child", str(out), str(code), "two words"]


def inside(folder):
    """Runs in the test's own job."""
    folder, report = Path(folder), {"self": facts()}
    subprocess.run(command(folder / "plain.json", 7), cwd=folder, stdin=subprocess.DEVNULL, timeout=60,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    report["answers"] = [tool.start(command(folder / ("tool%d.json" % code), code), folder, 60) for code in (0, 7)]
    (folder / "report.json").write_text(json.dumps(report), encoding="utf-8")


@unittest.skipUnless(os.name == "nt", "Windows only")
class StartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="start_outside_", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.addCleanup(setattr, tool, "HELPER", tool.HELPER)
        self.out = self.folder / "child.json"

    def faulty(self, prefix, wait=60):
        tool.HELPER = prefix + "\n" + tool.HELPER
        return tool.start(command(self.out, 5), self.folder, wait)["status"]

    def test_from_a_job_without_breakaway(self):
        keep = ("SystemRoot", "SystemDrive", "windir", "ComSpec", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
                "LOCALAPPDATA", "APPDATA")
        env = {name: os.environ[name] for name in keep if name in os.environ}
        env.update(PATH=str(Path(os.environ["SystemRoot"]) / "System32"), SAMPLE_TEXT="ğüşİ ı é",
                   SAMPLE_SIGNS='a=b "c" %d% ;', SAMPLE_LONG="x" * 20000)
        k = kernel()
        job = k.CreateJobObjectW(None, None)
        gate = subprocess.Popen([PYTHON, "-B", "-X", "utf8", __file__, "--inside", str(self.folder)],
                                stdin=subprocess.PIPE, env=env)
        self.assertTrue(k.AssignProcessToJobObject(job, int(gate._handle)))
        gate.communicate(b"go\n", timeout=200)     # it waits for this line: nothing starts before the job
        report = json.loads((self.folder / "report.json").read_text(encoding="utf-8"))
        plain, good = (json.loads((self.folder / name).read_text(encoding="utf-8")) for name in ("plain.json", "tool7.json"))
        me = report["self"]
        self.assertTrue(me["job"])
        self.assertEqual(plain["detach"], "winerror 5")
        self.assertEqual((good["detach"], good["job"]), ("allowed", False))
        self.assertEqual([(a["status"], a["exit_code"]) for a in report["answers"]], [("exited", 0), ("exited", 7)])
        self.assertEqual((good["session"], good["admin"]), (me["session"], me["admin"]))
        changed = [n for n in set(me["env"]) | set(good["env"]) if me["env"].get(n) != good["env"].get(n)]
        self.assertEqual(changed, [])
        self.assertEqual(good["rest"], ["two words"])
        self.assertTrue(os.path.samefile(good["cwd"], self.folder))

    def test_without_wait(self):
        answer = tool.start(command(self.out, 0), self.folder)
        self.assertEqual(answer["status"], "started")
        self.assertGreater(answer["pid"], 0)
        for _ in range(100):
            if self.out.exists():
                break
            time.sleep(0.1)
        self.assertTrue(self.out.exists())

    def test_still_running_after_the_wait(self):
        begin = time.monotonic()
        answer = tool.start([PYTHON, "-c", "import time; time.sleep(8)"], self.folder, 3)
        self.assertEqual(answer["status"], "started")
        self.assertLess(time.monotonic() - begin, 7)

    def test_request_without_an_answer(self):
        self.assertEqual(self.faulty("function Invoke-CimMethod { throw 'x' }"), "unknown")

    def test_created_but_the_answer_is_lost(self):
        self.assertEqual(self.faulty(
            "function Invoke-CimMethod { param($ClassName,$Namespace,$MethodName,$Arguments) $a = $PSBoundParameters; "
            "$null = CimCmdlets\\Invoke-CimMethod @a; throw 'lost' }"), "unknown")
        for _ in range(100):
            if self.out.exists():
                break
            time.sleep(0.1)
        self.assertTrue(self.out.exists())         # why "unknown" must never lead to a second start

    def test_create_refused(self):
        self.assertEqual(self.faulty("function Invoke-CimMethod { [pscustomobject]@{ ReturnValue = 2 } }"), "refused")
        self.assertFalse(self.out.exists())

    def test_wmi_not_available(self):
        self.assertEqual(self.faulty("function Get-CimInstance { throw 'x' }"), "refused")

    def test_pid_of_another_process(self):
        self.assertEqual(self.faulty(
            "function Invoke-CimMethod { [pscustomobject]@{ ReturnValue = 0; ProcessId = $PID } }"), "unknown")

    def test_helper_ends_without_a_word(self):
        self.assertEqual(self.faulty("exit 0"), "unknown")

    def test_helper_that_never_reads(self):
        self.addCleanup(setattr, tool, "READY", tool.READY)
        tool.READY = 2
        begin = time.monotonic()
        self.assertEqual(self.faulty("Start-Sleep 6; exit 0"), "unknown")
        self.assertLess(time.monotonic() - begin, 5)

    def test_bad_arguments(self):
        for args, cwd, wait in ((["python.exe"], None, None), ([str(self.folder / "none.exe")], None, None),
                                ([str(Path(__file__).resolve())], None, None), ([PYTHON], self.folder / "none", None),
                                ([PYTHON], None, 0)):
            with self.assertRaises(ValueError):
                tool.start(args, cwd, wait)

    def test_command_line(self):
        run = subprocess.run([sys.executable, "-B", tool.__file__, "--wait", "60", "--cwd", str(self.folder), "--",
                              *command(self.out, 91)], capture_output=True, timeout=90)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(json.loads(run.stdout)["exit_code"], 91)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(*sys.argv[2:])
    elif sys.argv[1:2] == ["--inside"]:
        sys.stdin.readline()
        inside(sys.argv[2])
    else:
        unittest.main(verbosity=2)
