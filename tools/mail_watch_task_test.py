"""mail_watch_task_test.py: tests of mail_watch_task.py. AGENTS_ROOT points at a temporary folder, so no real file
is touched. Run: python -B tools/mail_watch_task_test.py
"""
import io
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = tempfile.mkdtemp(prefix="mail_watch_task_test_")
os.environ["AGENTS_ROOT"] = ROOT                  # before importing: all state lives in the temp root
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mail_watch_task as g   # noqa: E402


def output(running, sid="no-id"):
    with patch.object(g, "watcher_running", return_value=running), \
         patch.object(g, "coordinator_id", return_value=sid):
        f = io.StringIO()
        with redirect_stdout(f):
            g.main()
        return f.getvalue().strip()


class Test(unittest.TestCase):
    def test_folder_is_temporary(self):
        self.assertTrue(g.HEARTBEAT.startswith(ROOT))

    def test_running(self):
        self.assertEqual(output(True), "watcher-running")
        with open(g.HEARTBEAT) as f:
            self.assertLess(abs(int(f.read()) - time.time()), 5)

    def test_missing_and_unknown(self):
        self.assertEqual(output(False, "sid-1"), "watcher-missing sid-1")
        self.assertEqual(output(None), "watcher-missing no-id")
        with open(g.mail_watch.LOG, encoding="utf-8") as f:
            self.assertIn("task: watcher unknown", f.read())

    def test_process_count(self):
        ln = g.mail_watch.ln
        with patch.object(ln, "coord_watch_count", return_value=1):
            self.assertIs(g.watcher_running(), True)
        with patch.object(ln, "coord_watch_count", return_value=0):
            self.assertIs(g.watcher_running(), False)
        with patch.object(ln, "coord_watch_count", return_value=None):
            self.assertIsNone(g.watcher_running())

    def test_coordinator_id(self):
        with patch.object(g.mail_watch, "session_id", return_value="sid-1") as k:
            self.assertEqual(g.coordinator_id(), "sid-1")
            k.assert_called_with(g.config.coordinator())
        with patch.object(g.mail_watch, "session_id", return_value=None):
            self.assertEqual(g.coordinator_id(), "no-id")
        with patch.object(g.mail_watch, "session_id", side_effect=OSError):
            self.assertEqual(g.coordinator_id(), "no-id")
        self.assertEqual(g.coordinator_id(), "no-id")     # temp board is empty


if __name__ == "__main__":
    unittest.main()
