"""Offline acceptance. Run python -B tools/wake_agent_test.py. No provider is launched."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

ROOT = Path(tempfile.mkdtemp(prefix="wake_test_")).resolve()
os.environ["AGENTS_ROOT"] = str(ROOT)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import wake_agent as wake
import wake_pause


def deny(event, args):
    if event in ("subprocess.Popen", "os.system", "os.startfile", "socket.connect", "socket.bind"):
        raise AssertionError("offline only")


class WakeTests(unittest.TestCase):
    def setup_mock(self, change):
        self.addCleanup(change.stop)
        return change.start()

    def setUp(self):
        self.assertEqual(Path(wake.status.ROOT), ROOT)
        self.name = "lab-" + uuid.uuid4().hex[:10]
        self.uid = str(uuid.uuid4())
        self.home = ROOT / self.name
        self.home.mkdir()
        self.setup_mock(patch.object(wake.config, "mailboxes", return_value=[self.name, "user", "coordinator"]))
        self.setup_mock(patch.object(wake.config, "coordinator", return_value="coordinator"))
        self.excluded = self.setup_mock(patch.object(wake.config, "setting", return_value=[self.name, "coordinator"]))
        self.setup_mock(patch.object(wake, "WINDOWS", True))
        self.setup_mock(patch.object(Path, "home", return_value=self.home))
        self.setup_mock(patch.object(os, "access", return_value=True))
        self.signer = self.setup_mock(patch.object(wake, "windows_signer", return_value="OpenAI OpCo, LLC"))
        self.run_provider = self.setup_mock(patch.object(subprocess, "run"))
        self.response = subprocess.CompletedProcess([], 0, f"Queued message example for thread {self.uid}.\n".encode(), b"")
        self.run_provider.return_value = self.response
        self.exe = self.home / "codex.exe"
        self.exe.write_bytes(b"not executable")
        self.box, self.mark = map(Path, wake.status.inbox_paths(self.name))
        self.box.parent.mkdir(parents=True, exist_ok=True)
        self.state = wake.STORE / (self.name + ".json")
        self.args = ["--provider", "codex", "--thread", self.uid, "--box", self.name,
                     "--executable", str(self.exe), "--once"]

    def call(self, expected, rc=0, args=None):
        output = io.StringIO()
        with redirect_stdout(output):
            code = wake.main(self.args if args is None else args)
        self.assertEqual(code, rc, output.getvalue())
        self.assertEqual(json.loads(output.getvalue()), {"status": expected})

    def append(self, text="private body", sender="unknown", **extra):
        row = {"at": "now", "from": sender, "text": text, **extra}
        with self.box.open("ab") as f:
            f.write(json.dumps(row).encode() + b"\n")

    def gemini(self):
        self.args[1] = "gemini"
        self.signer.return_value = "Google LLC"
        self.setup_mock(patch.dict(os.environ, {"ANTIGRAVITY_EXECUTABLE_DATA_DIR": str(self.home)}))
        self.response.stdout = b'{"response":{}}'

    def wrapper(self):
        self.gemini()
        wrapper = self.home / ".gemini/antigravity/bin/agentapi.bat"
        server = self.home / "AppData/Local/Programs/antigravity/resources/bin/language_server.exe"
        for p in (wrapper, server):
            p.parent.mkdir(parents=True)
        server.write_bytes(b"not executable")
        wrapper.write_bytes(f'@echo off\r\n"{server}" agentapi %*\r\n'.encode())
        self.args[7] = str(wrapper)
        return wrapper, server

    def test_baseline_and_idle(self):
        self.append()
        self.call("initialized")
        self.call("idle")
        self.run_provider.assert_not_called()
        self.assertFalse(self.mark.exists())

    def test_codex_batch(self):
        self.call("initialized")
        self.append("private body & --resume", "private-sender")
        self.append(str(self.home), "user")
        self.call("accepted")
        self.call("idle")
        self.run_provider.assert_called_once()
        argv = self.run_provider.call_args.args[0]
        self.assertEqual(argv, [str(self.exe), "queue", "--thread", self.uid,
                                "--message", wake.NOTICE.format(box=self.name), "--resume"])
        self.assertFalse(self.run_provider.call_args.kwargs["shell"])
        self.assertEqual(self.run_provider.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(self.run_provider.call_args.kwargs["timeout"], 45)
        self.assertEqual(self.run_provider.call_args.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for value in ("private body", "private-sender", self.uid, str(self.home)):
            self.assertNotIn(value, self.state.read_text())
            self.assertNotIn(value, argv[5])
        self.assertFalse(self.mark.exists())

    def test_matches_filter(self):
        self.call("initialized")
        (self.box.parent / "peer.jsonl").touch()
        task = "JOB-123-v2 | REQUEST | peer | example"
        self.append(task, "peer")
        self.call("accepted")
        self.append(task, "peer")
        self.append("Thanks!", "peer")
        self.call("filtered")
        self.append("Thanks!", "user")
        self.call("accepted")
        self.append("Thanks!", "peer", id="room:1")
        self.call("accepted")
        self.assertEqual(self.run_provider.call_count, 3)

    def test_read_marker(self):
        self.call("initialized")
        self.append()
        self.mark.write_bytes(b"1")
        old = self.mark.stat().st_mtime_ns
        self.call("filtered")
        self.append()
        self.call("accepted")
        self.assertEqual((self.mark.read_bytes(), self.mark.stat().st_mtime_ns), (b"1", old))
        self.run_provider.assert_called_once()

    def test_preview(self):
        self.call("initialized", args=self.args + ["--dry-run"])
        self.assertFalse(self.state.exists())
        self.assertFalse((Path(wake.mailbox_wait.WAIT_DIR) / (self.name + ".lock")).exists())
        self.call("initialized")
        self.append()
        before = self.state.read_bytes()
        self.call("ready", args=self.args[:-1] + ["--watch", "--dry-run"])
        self.assertEqual(before, self.state.read_bytes())
        self.run_provider.assert_not_called()

    def test_warning_after_success(self):
        self.call("initialized")
        self.append()
        self.response.stderr = b"warning: resume failed (private)"
        self.call("uncertain", 1)
        self.call("uncertain", 1)
        self.run_provider.assert_called_once()
        self.response.stderr = b""
        self.append("new")
        self.call("accepted")
        self.assertEqual(self.run_provider.call_count, 2)

    def test_nonzero_and_unknown_receipt(self):
        self.call("initialized")
        for rc, body in [(1, b""), (0, b""), (0, b"warning: resume failed"),
                         (0, b"Queued message example for thread wrong.")]:
            self.append()
            self.response.returncode, self.response.stdout = rc, body
            self.call("uncertain", 1)
            self.call("uncertain", 1)
        self.assertEqual(self.run_provider.call_count, 4)

    def test_timeout(self):
        self.call("initialized")
        self.append()
        self.run_provider.side_effect = subprocess.TimeoutExpired("private", 45)
        self.call("uncertain", 1)
        self.call("uncertain", 1)
        self.run_provider.assert_called_once()

    def test_interruption(self):
        self.call("initialized")
        self.append()
        def crash(*args, **kwargs):
            self.assertEqual(json.loads(self.state.read_bytes())["phase"], "reserved")
            raise SystemExit(8)
        self.run_provider.side_effect = crash
        with self.assertRaises(SystemExit):
            wake.main(self.args)
        self.call("uncertain", 1)
        self.run_provider.assert_called_once()

    def test_failed_reservation(self):
        self.call("initialized")
        self.append()
        with patch.object(wake.status, "replace_file", side_effect=OSError("private")):
            self.call("unavailable", 1)
        self.run_provider.assert_not_called()

    def test_shared_lock_and_arrival(self):
        self.call("initialized")
        self.append()
        nested = []
        def during(*args, **kwargs):
            with redirect_stdout(io.StringIO()):
                nested.append(wake.main(self.args))
            with wake.status.mailbox_writer():
                self.append("later")
            return self.response
        self.run_provider.side_effect = during
        self.call("accepted")
        self.assertEqual(nested, [3])
        self.run_provider.side_effect = None
        self.call("accepted")
        self.call("idle")
        self.assertEqual(self.run_provider.call_count, 2)

    def test_watch_no_idle_calls(self):
        out = io.StringIO()
        def next_poll(seconds):
            self.assertGreaterEqual(seconds, 1)
            if self.run_provider.call_count:
                raise KeyboardInterrupt()
            self.append()
        with patch.object(wake.time, "sleep", side_effect=next_poll), redirect_stdout(out):
            self.assertEqual(wake.main(self.args[:-1] + ["--watch"]), 130)
        self.assertEqual([json.loads(s)["status"] for s in out.getvalue().splitlines()],
                         ["initialized", "accepted"])
        self.run_provider.assert_called_once()

    def test_bad_names_and_targets(self):
        for index, value in [(1, "other"), (3, "name"), (3, self.uid + "/extra"), (3, str(uuid.UUID(int=0))),
                             (5, "../lab"), (5, "user"), (5, "unknown"), (5, "ab & echo"),
                             (7, "codex.exe"), (7, str(self.home / "run.cmd"))]:
            args = self.args.copy()
            args[index] = value
            self.call("invalid", 2, args)
        self.call("invalid", 2, self.args + ["--command", "echo"])
        self.call("invalid", 2, self.args + ["--watch"])
        self.assertFalse(self.state.exists())
        self.run_provider.assert_not_called()

    def test_other_watcher(self):
        other = self.args.copy()
        other[5] = "coordinator"
        self.call("invalid", 2, other)
        for value in ([], self.name, None, {"box": self.name}):
            self.excluded.return_value = value
            self.call("invalid", 2)
        self.run_provider.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_transient_watch_errors(self):
        out = io.StringIO()
        outcomes = [TimeoutError(), PermissionError(), wake.PartialMailbox(), "idle", KeyboardInterrupt()]
        with patch.object(wake, "tick", side_effect=outcomes), patch.object(wake.time, "sleep") as sleep, \
                redirect_stdout(out):
            self.assertEqual(wake.main(self.args[:-1] + ["--watch"]), 130)
        self.assertEqual(sleep.call_count, 4)
        self.assertEqual([json.loads(s)["status"] for s in out.getvalue().splitlines()],
                         ["busy", "unavailable", "idle"])
        self.run_provider.assert_not_called()

    def test_state_links(self):
        self.call("initialized")
        old = Path.lstat
        def linked(path):
            value = old(path)
            if path == self.state:
                return Mock(st_mode=value.st_mode, st_nlink=2, st_file_attributes=0)
            return value
        with patch.object(Path, "lstat", linked):
            self.call("invalid", 2)
        self.run_provider.assert_not_called()

    def test_bound_target_and_changed_prefix(self):
        self.append()
        self.call("initialized")
        other = self.args.copy()
        other[3] = str(uuid.uuid4())
        self.call("invalid", 2, other)
        self.box.write_bytes(b"")
        self.call("invalid", 2)
        self.append("changed")
        self.call("invalid", 2)
        self.state.write_bytes(b"{")
        self.call("invalid", 2)
        self.run_provider.assert_not_called()

    def test_partial_mail(self):
        self.call("initialized")
        self.box.write_bytes(b'{"text":')
        self.call("unavailable", 1)
        self.run_provider.assert_not_called()

    def test_windows_wrapper(self):
        wrapper, exe = self.wrapper()
        self.call("initialized")
        self.append()
        self.call("accepted")
        self.run_provider.assert_called_once()
        self.assertEqual(self.run_provider.call_args.args[0], [str(exe), "agentapi", "send-message",
                         self.uid, wake.NOTICE.format(box=self.name)])
        self.assertFalse(self.run_provider.call_args.kwargs["shell"])
        self.signer.assert_called_with(exe)
        self.assertNotIn(str(wrapper), self.run_provider.call_args.args[0])

    def test_wrapper_rejection(self):
        wrapper, exe = self.wrapper()
        clean = wrapper.read_bytes()
        for raw in (clean + b"echo bad\n", clean.replace(b"%*", b"--as-user %*"),
                    clean.replace(b"language_server.exe", b"other.exe"), b"agentapi %*\n"):
            wrapper.write_bytes(raw)
            self.call("invalid", 2)
        wrapper.write_bytes(clean)
        for path in (exe, self.home / "agentapi.bat", self.home / "agentapi.cmd"):
            self.args[7] = str(path)
            self.call("invalid", 2)
        self.args[7] = str(wrapper)
        self.signer.return_value = "Other"
        self.call("invalid", 2)
        self.run_provider.assert_not_called()

    def test_native_sidecar(self):
        self.gemini()
        exe = self.home / "agentapi.exe"
        exe.touch()
        self.args[7] = str(exe)
        with patch.dict(os.environ, {"ANTIGRAVITY_EXECUTABLE_DATA_DIR": ""}):
            self.call("invalid", 2)
        self.call("initialized")
        self.append()
        self.response.stdout = b'{"response":{},"error":"private"}'
        self.call("uncertain", 1)
        self.call("uncertain", 1)
        self.run_provider.assert_called_once()
        self.assertEqual(self.run_provider.call_args.args[0][:3], [str(exe), "send-message", self.uid])

    def test_native_posix_names(self):
        with patch.object(wake, "WINDOWS", False):
            for name, provider in (("agentapi", "gemini"), ("codex", "codex")):
                path = self.home / name
                path.touch()
                self.assertEqual(wake.executable(provider, path), [str(path)])
            self.assertRaises(wake.Invalid, wake.executable, "codex", self.exe)

    def test_codex_missing_cli_during_watch_update(self):
        out = io.StringIO()
        state_before = {}
        signer_calls = []
        step = 0
        orig_writer = wake.status.mailbox_writer
        in_writer = [False]

        class TrackWriter:
            def __enter__(self_w):
                self_w._cm = orig_writer()
                res = self_w._cm.__enter__()
                in_writer[0] = True
                return res

            def __exit__(self_w, *exc):
                in_writer[0] = False
                return self_w._cm.__exit__(*exc)

        def check_signer(path):
            self.assertFalse(in_writer[0], "signer check must run outside mailbox_writer")
            signer_calls.append(step)
            return "OpenAI OpCo, LLC"

        def next_poll(seconds):
            nonlocal step
            step += 1
            if step == 1:
                state_before["bytes"] = self.state.read_bytes()
            elif step == 2:
                self.exe.unlink()
                self.append("during update", "peer")
            elif step == 3:
                self.assertEqual(self.state.read_bytes(), state_before["bytes"])
                self.exe.write_bytes(b"updated executable")
            elif step == 4:
                raise KeyboardInterrupt()

        self.signer.side_effect = check_signer
        with patch.object(wake.status, "mailbox_writer", TrackWriter), \
                patch.object(wake.time, "sleep", side_effect=next_poll), redirect_stdout(out):
            self.assertEqual(wake.main(self.args[:-1] + ["--watch"]), 130)
        self.assertEqual([json.loads(s)["status"] for s in out.getvalue().splitlines()],
                         ["initialized", "idle", "unavailable", "accepted"])
        self.assertNotIn(1, signer_calls)
        self.run_provider.assert_called_once()
        self.call("idle")
        self.run_provider.assert_called_once()

    def test_codex_watch_vanishes_during_signer_check(self):
        out = io.StringIO()
        state_before = {}
        step = 0
        vanished = [False]

        def flaky_signer(path):
            if step == 1 and not vanished[0]:
                vanished[0] = True
                self.exe.unlink()
                raise wake.Invalid()
            return "OpenAI OpCo, LLC"

        def next_poll(seconds):
            nonlocal step
            step += 1
            if step == 1:
                state_before["bytes"] = self.state.read_bytes()
                self.append("vanishes mid-check", "peer")
            elif step == 2:
                self.assertEqual(self.state.read_bytes(), state_before["bytes"])
                self.exe.write_bytes(b"restored executable")
            elif step == 3:
                raise KeyboardInterrupt()

        self.signer.side_effect = flaky_signer
        with patch.object(wake.time, "sleep", side_effect=next_poll), redirect_stdout(out):
            self.assertEqual(wake.main(self.args[:-1] + ["--watch"]), 130)
        self.assertEqual([json.loads(s)["status"] for s in out.getvalue().splitlines()],
                         ["initialized", "unavailable", "accepted"])
        self.run_provider.assert_called_once()

    def test_codex_watch_wrong_signature_stays_invalid(self):
        out = io.StringIO()
        state_before = {}
        step = 0

        def next_poll(seconds):
            nonlocal step
            step += 1
            if step == 1:
                state_before["bytes"] = self.state.read_bytes()
                self.signer.return_value = "Other Org"
                self.append("tampered binary", "peer")
            else:
                self.fail("watch must stop on invalid signature")

        with patch.object(wake.time, "sleep", side_effect=next_poll), redirect_stdout(out):
            self.assertEqual(wake.main(self.args[:-1] + ["--watch"]), 2)
        self.assertEqual([json.loads(s)["status"] for s in out.getvalue().splitlines()],
                         ["initialized", "invalid"])
        self.assertEqual(self.state.read_bytes(), state_before["bytes"])
        self.run_provider.assert_not_called()

    def test_codex_missing_cli_once_and_after_reservation(self):
        self.call("initialized")
        before = self.state.read_bytes()
        self.append("queued while updating", "peer")
        self.exe.unlink()
        self.call("unavailable", 1)
        self.assertEqual(self.state.read_bytes(), before)
        self.run_provider.assert_not_called()

        self.exe.write_bytes(b"restored executable")
        self.run_provider.side_effect = FileNotFoundError("removed during launch")
        self.call("uncertain", 1)
        self.run_provider.side_effect = None
        self.call("uncertain", 1)
        self.run_provider.assert_called_once()


    def pause(self, seconds=3600, boxes=None):
        self.addCleanup(wake_pause.note().unlink, missing_ok=True)
        wake_pause.write(wake_pause.time.time() + seconds, boxes)

    def test_pause_holds_the_notice_and_skips_nothing(self):
        self.call("initialized")
        before = self.state.read_bytes()
        self.pause()
        self.append("first")
        self.append("second")
        self.call("paused")
        self.call("paused", args=[*self.args, "--dry-run"])
        self.assertEqual(self.state.read_bytes(), before)
        self.run_provider.assert_not_called()
        wake_pause.note().unlink()
        self.call("accepted")
        self.call("idle")
        self.run_provider.assert_called_once()

    def test_first_run_during_a_pause_sets_the_baseline(self):
        self.append("old")
        self.pause()
        self.call("initialized")
        self.append("new")
        self.call("paused")
        wake_pause.note().unlink()
        self.call("accepted")

    def test_pause_of_another_box(self):
        self.call("initialized")
        self.pause(boxes=["other"])
        self.append()
        self.call("accepted")

    def test_pause_in_watch_mode_needs_no_executable(self):
        self.call("initialized")
        self.append()
        self.pause()
        outcomes, checks = [], []
        def step(seconds):
            checks.append(len(self.run_provider.call_args_list))
            if len(checks) == 1:
                self.exe.unlink()                      # an update may replace the program during the pause
            elif len(checks) == 2:
                self.exe.write_bytes(b"new executable")
                wake_pause.note().unlink()
            else:
                raise KeyboardInterrupt
        output = io.StringIO()
        with patch.object(wake.time, "sleep", step), redirect_stdout(output):
            wake.main([a if a != "--once" else "--watch" for a in self.args])
        outcomes = [json.loads(line)["status"] for line in output.getvalue().splitlines()]
        self.assertEqual(outcomes, ["paused", "accepted"])
        self.assertEqual(checks, [0, 0, 1])

    def test_bad_or_old_notes_are_ignored(self):
        self.pause()
        path, now = wake_pause.note(), 1_000_000
        self.assertEqual(wake_pause.active("codex", now), 0)      # far more than 14 days ahead of this clock
        for text in ("", "{", "[]", "{}", '{"until": 1000060}', '{"until": "1000060", "boxes": null}',
                     '{"until": true, "boxes": null}', '{"until": 1000000, "boxes": null}', '{"until": 999999, "boxes": null}',
                     '{"until": 1000060, "boxes": "codex"}', '{"until": 1000060, "boxes": []}'):
            path.write_text(text)
            self.assertEqual(wake_pause.active("codex", now), 0, text)
        path.write_text('{"until": 1000060, "boxes": ["codex"]}')
        self.assertEqual((wake_pause.active("codex", now), wake_pause.active("gemini", now)), (1000060, 0))
        for until in (now, now - 1, now + wake_pause.LONGEST + 1):
            with self.assertRaises(ValueError):
                wake_pause.write(until, None, now)

    def test_pause_commands(self):
        def command(*args):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(wake_pause.main(list(args)), 0)
            return output.getvalue()
        self.addCleanup(wake_pause.note().unlink, missing_ok=True)
        self.assertIn("no pause", command())
        self.assertIn("codex, gemini", command("--hours", "2", "--box", "gemini", "--box", "codex"))
        self.assertIn("all adapter boxes", command("--hours", "0.5"))
        self.assertIn("paused until", command())
        wake_pause.note().write_text(json.dumps({"until": int(wake_pause.time.time()) + 60, "boxes": ["codex", 5]}))
        self.assertIn("codex, 5", command())
        self.assertIn("no pause", command("--clear"))
        for bad in (["--hours", "0"], ["--hours", "400"], ["--hours", "nan"], ["--until", "2030-01-01T10:00"], ["--until", "x"],
                    ["--box", "codex"], ["--hours", "1", "--box", "../x"]):
            with self.assertRaises(SystemExit) as stop, patch.object(sys, "stderr", io.StringIO()):
                wake_pause.main(bad)
            self.assertEqual(stop.exception.code, 2)
        self.assertFalse(wake_pause.note().exists())


if __name__ == "__main__":
    sys.addaudithook(deny)
    unittest.main(verbosity=2)
