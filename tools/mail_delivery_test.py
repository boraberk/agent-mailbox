"""Regression tests for mailbox and dispatch delivery. Only synthetic state is used."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = Path(tempfile.mkdtemp(prefix="delivery_"))
os.environ["AGENTS_ROOT"] = str(ROOT)
sys.path.insert(0, str(HERE))
import coord_watch as coord
import mailbox_wait as wait
import mail_watch
import status


class BrokenOutput(io.StringIO):
    def flush(self):
        raise BrokenPipeError()


class Delivery(unittest.TestCase):
    def test_windows_replace_retry(self):
        transient = PermissionError()
        transient.winerror = 32
        with patch.object(status.os, "replace", side_effect=[transient, None]) as rename:
            status.replace_file("staged", "mark")
            self.assertEqual(rename.call_count, 2)
            self.assertEqual(rename.call_args_list[0], rename.call_args_list[1])

    def test_replace_denied(self):
        with patch.object(status.os, "replace", side_effect=PermissionError()) as rename:
            with self.assertRaises(PermissionError):
                status.replace_file("staged", "mark")
            self.assertEqual(rename.call_count, 1)

    def test_replace_deadline(self):
        transient = PermissionError()
        transient.winerror = 5
        with patch.object(status.os, "replace", side_effect=transient) as rename, \
                patch.object(status.time, "monotonic", side_effect=[0, 2]):
            with self.assertRaises(PermissionError):
                status.replace_file("staged", "mark")
            self.assertEqual(rename.call_count, 1)

    def setUp(self):
        self.assertEqual(Path(status.ROOT), ROOT)
        self.name = self._testMethodName
        self.box, self.mark = map(Path, status.inbox_paths(self.name))
        self.box.parent.mkdir(parents=True, exist_ok=True)
        for attr, filename in (("QUEUE", "queue.jsonl"), ("QUEUE_DONE", "queue.done")):
            self.use(patch.object(coord, attr, str(ROOT / (self.name + filename))))
        self.use(patch.object(coord, "other_boxes", return_value=[self.name]))

    def use(self, change):
        change.start()
        self.addCleanup(change.stop)

    def cli(self, *args):
        with patch.object(sys, "argv", ["status.py", *args]), redirect_stdout(io.StringIO()):
            status.main()

    def send(self):
        self.cli("msg", self.name, "--from", "user", "next")

    def test_name_collision(self):
        self.cli("msg", "ab", "--from", "user", "keep")
        with self.assertRaises(SystemExit):
            self.cli("msg", "a/b", "--from", "user", "wrong box")
        self.assertEqual([m["text"] for m in status.inbox_read("ab")[0]], ["keep"])

    def test_reserved_names(self):
        for name in ("a b", r"a\b", "ab.", ".", "..", "", "code_COUNTER", "_cover", "hook",
                     "NUL", "aux.log", "PRN", "CoN.txt", "COM1", "LPT9.test", "COM¹", "lpt².x"):
            with self.subTest(name=name), self.assertRaises(SystemExit):
                status.path_of(name)

    def test_code_counter(self):
        status.save(status.CODE_FILE, {"last": 41})
        with self.assertRaises(SystemExit):
            self.cli("set", "code_counter", "--state", "idle")
        self.assertEqual(status.load(status.CODE_FILE), {"last": 41})

    def test_alias(self):
        with patch.dict(status.OLD_NAMES, {"previous": self.name, "bad": "code_counter", "a/b": "ab"}):
            self.assertEqual(status.inbox_paths("previous"), status.inbox_paths(self.name))
            self.cli("set", "previous", "--state", "idle")
            self.assertEqual(status.load(status.path_of(self.name))["name"], self.name)
            for name in ("bad", "a/b"):
                with self.assertRaises(SystemExit):
                    status.inbox_paths(name)
        self.assertTrue(status.path_of("équipe_2.x-5").endswith("équipe_2.x-5.json"))

    @unittest.skipUnless(os.name == "nt", "case-insensitive Windows paths")
    def test_windows_case_collision(self):
        self.send()
        with self.assertRaises(SystemExit):
            status.inbox_paths(self.name.upper())

    def test_alias_mark(self):
        self.send()
        with patch.dict(status.OLD_NAMES, {"previous": self.name}):
            mail_watch.mark("previous", 1)
        self.assertEqual(mail_watch.ln.read_json(mail_watch.STATE, {}).get(self.name), 1)

    def test_stale_heartbeat(self):
        self.send()
        state = {self.name: 0}
        with patch.object(wait, "is_live", return_value=True):
            self.assertEqual(coord.scan_dispatch(state), 0)
        with patch.object(wait, "is_live", return_value=False):
            self.assertEqual(coord.scan_dispatch(state), 1)

    def test_delivered_wake(self):
        self.send()
        Path(wait.WAIT_DIR).mkdir(parents=True, exist_ok=True)
        wait.save_state(str(Path(wait.WAIT_DIR) / (self.name + ".json")), {"woke_at": 1})
        self.assertEqual(coord.scan_dispatch({self.name: 0}), 0)
        with patch.object(mail_watch.ln, "watched_boxes", return_value=[self.name]):
            self.assertEqual(mail_watch.list_boxes(live=lambda _: False), [])

    def test_crash_heartbeat(self):
        Path(wait.WAIT_DIR).mkdir(parents=True, exist_ok=True)
        state = Path(wait.WAIT_DIR) / (self.name + ".json")
        state.write_text(json.dumps({"pid": -1, "beat": wait.time.time()}), encoding="utf-8")
        self.send()
        with patch.object(sys, "argv", ["mailbox_wait", "--box", self.name, "--hours", "0.001"]), \
                patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(wait.main(), 2)
        self.assertEqual(wait.load_state(str(state))["woke_at"], 1)

    def test_watch_retries_denied_read(self):
        self.send()
        rows, seen = status.inbox_read(self.name)
        with patch.object(sys, "argv", ["mailbox_wait", "--box", self.name, "--hours", "0.001"]), \
                patch.object(status, "inbox_read", side_effect=[PermissionError(), (rows, seen)]) as read, \
                patch.object(wait.time, "sleep") as sleep, patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(wait.main(), 2)
        self.assertEqual(read.call_count, 2)
        sleep.assert_called_once()
        self.assertEqual(status.inbox_read(self.name)[1], seen)

    def test_failed_save_preserves_target(self):
        self.mark.write_text("7", encoding="utf-8")
        before = set(Path(status.BOARD).glob("*.tmp"))
        with patch.object(status, "replace_file", side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                status.save(self.mark, 8)
        self.assertEqual(self.mark.read_text(encoding="utf-8"), "7")
        self.assertEqual(set(Path(status.BOARD).glob("*.tmp")), before)

    def test_own_notice_failure(self):
        self.send()
        target = ROOT / "own.json"
        with patch.object(coord, "STATE", str(target)), patch.object(coord, "memory_quality_step", return_value=[]), \
                patch.object(coord, "free_ram_gb", return_value=1), patch.object(coord, "res_waiters", return_value=0), \
                patch.object(coord, "other_boxes", return_value=[]), redirect_stdout(BrokenOutput()), \
                patch.object(sys, "argv", ["coord_watch", "--box", self.name]):
            with self.assertRaises(BrokenPipeError):
                coord.main()
        self.assertNotIn("@own:" + self.name, coord.load_json(str(target), {}))

    def test_partial_tail(self):
        self.box.write_bytes(b'{"text":"cut')
        self.send()
        self.assertEqual([r["text"] for r in status.inbox_read(self.name)[0]], ["next"])

    def test_torn_utf8(self):
        self.box.write_bytes(b'{"text":"\xc3\n{"from":"user","text":"next"}\n')
        self.assertEqual(status.inbox_read(self.name)[0], [{"from":"user", "text":"next"}])

    def test_missing_delimiter(self):
        self.box.write_bytes(b'{"from":"user","text":"first"}')
        self.send()
        self.assertEqual([r["text"] for r in status.inbox_read(self.name)[0]], ["first", "next"])

    def test_stale_reader(self):
        self.send()
        self.send()
        messages, _ = status.inbox_read(self.name)
        self.mark.write_text("2")
        with patch.object(status, "inbox_read", return_value=(messages[:1], 0)):
            self.cli("inbox", self.name)
        self.assertEqual(self.mark.read_text(), "2")

    def test_failed_output(self):
        self.send()
        with patch.object(sys, "argv", ["status.py", "inbox", self.name]), redirect_stdout(BrokenOutput()):
            with self.assertRaises(BrokenPipeError):
                status.main()
        self.assertFalse(self.mark.exists())

    def test_already_read(self):
        self.send()
        self.cli("inbox", self.name)
        self.send()
        self.assertEqual(coord.scan_dispatch({self.name: 0}), 1)

    def test_partial_dispatch(self):
        Path(coord.QUEUE).write_bytes(b'{"box":"cut')
        self.send()
        self.assertEqual(coord.scan_dispatch({self.name: 0}), 1)
        self.assertEqual([r["box"] for r in coord.queue_pending()[0]], [self.name])

    def test_queue_output(self):
        self.send()
        coord.scan_dispatch({self.name: 0})
        with redirect_stdout(BrokenOutput()):
            with self.assertRaises(BrokenPipeError):
                coord.print_queue()
        self.assertEqual(coord.queue_pending()[1], 0)

    def test_impossible_total(self):
        self.send()
        with self.assertRaises(ValueError):
            mail_watch.mark(self.name, 2)
        self.assertNotIn(self.name, mail_watch.ln.read_json(mail_watch.STATE, {}))

    def test_live_lock_never_expires(self):
        Path(wait.WAIT_DIR).mkdir(parents=True, exist_ok=True)
        child = """
import sys, time
sys.path.insert(0, sys.argv[1])
import mailbox_wait as wait
wait._real_clock = lambda: time.time() + 60
try:
    with wait.box_lock(sys.argv[2]):
        print("acquired")
except wait.Busy:
    print("busy")
"""
        def acquire():
            return subprocess.check_output([sys.executable, "-I", "-B", "-c", child, str(HERE), self.name],
                                           timeout=10, text=True).strip()
        with wait.box_lock(self.name):
            self.assertEqual(acquire(), "busy")
        self.assertEqual(acquire(), "acquired")


if __name__ == "__main__":
    unittest.main(verbosity=2)
