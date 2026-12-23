r"""start_outside_job.py: start one program outside the Windows job of the process that asks for it.

Why: Task Scheduler puts everything a task starts into a job object that does not allow CREATE_BREAKAWAY_FROM_JOB.
A program that must detach itself (some background servers do) then fails with "access denied", although the same
command works from a terminal. A process created through WMI (Win32_Process.Create) is not in that job. It runs as
the same user, in the same Windows session, with the environment and rights of the caller.

  python tools/start_outside_job.py [--cwd DIR] -- C:\path\program.exe arg ...              start it and return
  python tools/start_outside_job.py --wait 240 [--cwd DIR] -- C:\path\program.exe arg ...   also wait for its end

Prints one JSON line. "status" is one of:
  started   running (without --wait), or still running when the --wait time was over
  exited    ended; "exit_code" is the program's own exit code
  refused   surely nothing was started: starting it another way is safe
  unknown   the request was sent but no answer came, or the process could not be followed. It may be running:
            do NOT start it again blindly
Exit codes of this tool: 0 started or exited with 0, 1 exited with another code, 2 refused or bad arguments,
3 unknown. Windows only, standard library only. From Python: start(args, cwd, wait) returns the same dictionary.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

READY = 60                                         # seconds allowed for the helper to report the start

# The helper writes one word per line. "refused" is only used when nothing can have been created.
HELPER = r"""
$ErrorActionPreference = 'Stop'
try {
  $in = [Console]::In.ReadToEnd() | ConvertFrom-Json
  $si = New-CimInstance -ClassName Win32_ProcessStartup -Namespace root/cimv2 -ClientOnly -Property @{
    CreateFlags = [uint32]$in.flags; ShowWindow = [uint16]0; EnvironmentVariables = [string[]]$in.env }
  $order = @{ CommandLine = [string]$in.command; CurrentDirectory = [string]$in.cwd; ProcessStartupInformation = $si }
  $me = Get-CimInstance -ClassName Win32_Process -Namespace root/cimv2 -Filter "ProcessId=$PID" -Property ProcessId
  if ($me.ProcessId -ne $PID) { throw 'wmi' }
} catch { 'refused'; exit }
$from = [DateTime]::UtcNow.AddMilliseconds(-100)
try {
  $r = Invoke-CimMethod -ClassName Win32_Process -Namespace root/cimv2 -MethodName Create -Arguments $order
} catch { 'unknown'; exit }
$to = [DateTime]::UtcNow
if ($null -eq $r -or $null -eq $r.ReturnValue) { 'unknown'; exit }
if ($r.ReturnValue -ne 0) { 'refused'; exit }
try {
  # A PID can be reused: accept only a process born during the request, with the expected name.
  $p = [Diagnostics.Process]::GetProcessById([int]$r.ProcessId)
  $null = $p.Handle
  $born = $p.StartTime.ToUniversalTime()
  if ($born -lt $from -or $born -gt $to -or $p.ProcessName -ine [string]$in.name) { throw 'other process' }
  "started $($p.Id)"
  if ($in.wait) { $p.WaitForExit(); "exit $($p.ExitCode)" }
} catch { 'unknown'; exit }
"""


class Follow:
    """The helper process and its words. Threads do all pipe work, so neither side can block the caller."""

    def __init__(self, order):
        shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.words, self.done = [], threading.Event()
        self.helper = subprocess.Popen([str(shell), "-NoProfile", "-NonInteractive", "-Command", HELPER],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
        threading.Thread(target=self._write, args=(json.dumps(order).encode("ascii"),), daemon=True).start()
        threading.Thread(target=self._read, daemon=True).start()

    def _write(self, data):
        try:
            with self.helper.stdin as pipe:
                pipe.write(data)
        except (OSError, ValueError):
            pass                                   # the helper ended early; its words tell why

    def _read(self):
        try:
            with self.helper.stdout as pipe:
                for line in pipe:
                    self.words.append(line.decode("ascii", "replace").split())
        except (OSError, ValueError):
            pass
        self.done.set()
        self.helper.wait()


def result(words, finished, wait):
    """The status dictionary for the helper's words so far, or None when the answer is not complete yet."""
    pid = None
    for word in words:
        if word == ["refused"] and pid is None:
            return {"status": "refused"}
        if word == ["unknown"]:
            return {"status": "unknown"}
        if len(word) == 2 and word[0] == "started" and word[1].isdigit():
            pid = int(word[1])
            if not wait:
                return {"status": "started", "pid": pid}
        if len(word) == 2 and word[0] == "exit" and word[1].lstrip("-").isdigit() and pid is not None:
            return {"status": "exited", "pid": pid, "exit_code": int(word[1])}
    return {"status": "unknown"} if finished else None


def start(args, cwd=None, wait=None):
    """args[0] must be the full path of an .exe. wait: None, or the seconds to wait for the program's end."""
    if os.name != "nt":
        raise ValueError("Windows only")
    exe, folder = Path(args[0]), Path(cwd or os.getcwd())
    if not exe.is_absolute() or exe.suffix.lower() != ".exe" or not exe.is_file():
        raise ValueError("the program must be the full path of an existing .exe file")
    if not folder.is_dir():
        raise ValueError("the folder does not exist")
    if wait is not None and not wait > 0:
        raise ValueError("the waiting time must be positive")
    order = {"command": subprocess.list2cmdline([str(a) for a in args]), "cwd": str(folder.absolute()),
             "name": exe.stem, "wait": wait is not None,
             "flags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
             "env": ["%s=%s" % pair for pair in os.environ.items()]}
    try:
        follow = Follow(order)
    except OSError:
        return {"status": "refused"}               # no helper, so no request
    begin, limit = time.monotonic(), READY
    while True:
        finished = follow.done.is_set()            # read before the words: nothing can be added afterwards
        words = list(follow.words)
        answer = result(words, finished, wait is not None)
        if answer:
            return answer
        begun = [w for w in words if w[:1] == ["started"]]
        if begun and wait is not None:
            limit = max(limit, wait)
            if time.monotonic() - begin >= wait:
                return {"status": "started", "pid": int(begun[0][1])}
        if time.monotonic() - begin >= limit:
            return {"status": "unknown"}
        time.sleep(0.05)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    parser.add_argument("--cwd", help="working folder of the program (default: the current one)")
    parser.add_argument("--wait", type=float, metavar="SECONDS", help="wait at most this long for its end")
    parser.add_argument("program", nargs="+", help="after --: full path of the .exe and its arguments")
    a = parser.parse_args(argv)
    try:
        answer = start(a.program, a.cwd, a.wait)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(answer), flush=True)
    if answer["status"] == "exited":
        return 0 if answer["exit_code"] == 0 else 1
    return {"started": 0, "refused": 2, "unknown": 3}[answer["status"]]


if __name__ == "__main__":
    sys.exit(main())
