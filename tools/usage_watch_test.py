"""Tests of usage_watch.py with a made-up clock and logs in a temporary root. Run python -B tools/usage_watch_test.py"""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(tempfile.mkdtemp(prefix="usage_watch_")).resolve()
os.environ["AGENTS_ROOT"] = str(ROOT)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import coord_watch
import mailbox_wait
import usage_watch as tool

NOW = 1_800_000_000.0
HOUR = 3600


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(tool.status.ROOT), ROOT)
        for folder in (tool.FOLDER, Path(tool.status.INBOX)):
            shutil.rmtree(folder, ignore_errors=True)
        (ROOT / "settings.json").unlink(missing_ok=True)

    def mail(self):
        return [m["text"] for m in tool.status.inbox_read("coordinator")[0]]

    def record(self, used, hours=168, left=50 * HOUR, now=NOW, source="claude"):
        return tool.record(source, hours, used, iso(now + left) if left else "", now)

    def test_nothing_recorded(self):
        self.assertEqual(tool.check(now=NOW), [])
        self.assertFalse(tool.FOLDER.exists())

    def test_one_early_and_one_stop_warning(self):
        for used, count in ((89.9, 0), (90, 1), (95, 1), (97.9, 1), (98, 2), (100, 2), (97, 2)):
            self.record(used)
            tool.check(now=NOW)
            self.assertEqual(len(self.mail()), count, used)
        early, stop = self.mail()
        self.assertIn("USAGE | REQUEST | coordinator | claude weekly window: 90 % used", early)
        self.assertIn("begin the handover note", early)
        self.assertIn("Start no new work", stop)

    def test_straight_to_stop(self):
        self.record(99)
        tool.check(now=NOW)
        self.record(96)
        tool.check(now=NOW)
        self.assertEqual(len(self.mail()), 1)

    def test_next_window_warns_again(self):
        self.record(99)
        tool.check(now=NOW)
        self.record(99, left=50 * HOUR + 300)                              # the same reset time, written a little differently
        tool.check(now=NOW)
        self.assertEqual(len(self.mail()), 1)
        later = NOW + 51 * HOUR
        self.assertEqual(tool.check(now=later), [])                        # reset: the old number says nothing
        self.record(99, left=160 * HOUR, now=later)
        tool.check(now=later)
        self.assertEqual(len(self.mail()), 2)

    def test_windows_and_sources_are_separate(self):
        self.record(99)
        self.record(99, hours=5, left=HOUR)
        self.record(99, source="other")
        self.assertEqual(len(tool.check(now=NOW)), 3)

    def test_old_numbers_are_ignored(self):
        self.record(99, hours=5, left=0)
        self.assertEqual(tool.check(now=NOW + 6.1 * HOUR), [])
        self.record(99)
        self.assertEqual(tool.check(now=NOW + 25 * HOUR), [])
        self.assertIn("too long ago", tool.describe(tool.rows(NOW + 25 * HOUR)[0]))

    def test_without_a_reset_time_once_per_window_length(self):
        for hours, count in ((0, 1), (4, 1), (5.5, 2)):
            now = NOW + hours * HOUR
            self.record(99, hours=5, left=0, now=now)
            tool.check(now=now)
            self.assertEqual(len(self.mail()), count, hours)

    def test_failed_mail_is_tried_again(self):
        self.record(99)
        with patch.object(tool.status, "append_record", side_effect=TimeoutError()), self.assertRaises(TimeoutError):
            tool.check(now=NOW)
        self.assertEqual(self.mail(), [])
        tool.check(now=NOW)
        self.assertEqual(len(self.mail()), 1)

    def test_dry_run(self):
        self.record(99)
        self.assertEqual(len(tool.check(dry_run=True, now=NOW)), 1)
        self.assertEqual(self.mail(), [])
        self.assertFalse(tool.WARNED.exists())

    def test_damaged_files(self):
        self.record(99)
        tool.WARNED.write_text('{"claude|168|stop": 5, "claude|168|early": {"resets": "x"}}')
        self.assertEqual(len(tool.check(now=NOW)), 1)
        for text in ("{", "[]", '{"a": 1}', '{"a": {"source": "x", "hours": 0, "used": 99, "resets": 0, "at": 1}}', '{"a": {"source": "x"}}'):
            tool.RECORDS.write_text(text)
            self.assertEqual(tool.check(now=NOW), [], text)

    def test_warning_wakes_the_coordinator(self):
        self.record(99)
        tool.check(now=NOW)
        rows = tool.status.inbox_read("coordinator")[0]
        self.assertFalse(mailbox_wait.is_unnecessary(rows[0], []))

    def test_coord_watch_wakes_in_the_same_round(self):
        now = tool.time.time()
        self.record(99, now=now)
        out = io.StringIO()
        with patch.object(sys, "argv", ["coord_watch.py", "--hours", "0.01", "--every", "1"]), redirect_stdout(out), \
                self.assertRaises(SystemExit) as stop:
            coord_watch.main()
        self.assertEqual(stop.exception.code, 0)
        self.assertIn("MAIL: 1 unread", out.getvalue())

    # ---- Codex session logs
    def logs(self, *records, name="a.jsonl", age=60):
        folder = ROOT / "codex_logs/2030"
        folder.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, ROOT / "codex_logs", True)
        path = folder / name
        path.write_text("private text\n" + "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        os.utime(path, (NOW - age, NOW - age))
        (ROOT / "settings.json").write_text(json.dumps({"usage_codex_sessions": str(ROOT / "codex_logs")}))

    @staticmethod
    def limits(used, limit="codex", resets=NOW + 50 * HOUR):
        return {"payload": {"info": "private text", "rate_limits": {"limit_id": limit, "primary": {
            "used_percent": used, "window_minutes": 10080, "resets_at": resets}, "secondary": None}}}

    def test_codex_logs_are_off_by_default(self):
        self.logs(self.limits(99))
        (ROOT / "settings.json").unlink()
        with patch.object(Path, "rglob", side_effect=AssertionError("must not look")):
            self.assertEqual(tool.check(now=NOW), [])
            self.record(10)
            self.assertEqual(tool.check(now=NOW), [])

    def test_codex_newest_number_counts(self):
        self.logs(self.limits(99), name="old.jsonl", age=9000)
        self.logs(self.limits(20), {"rate_limits": {"limit_id": "other", "primary": {}}}, self.limits(92), self.limits(99, "other"))
        sent = tool.check(now=NOW)
        self.assertEqual(len(sent), 1)
        self.assertIn("codex weekly window: 92 % used", sent[0])
        self.assertNotIn("private", json.dumps(self.mail()) + tool.LOG.read_text())

    def test_codex_reset_and_odd_values(self):
        for record in (self.limits(99, resets=NOW - 5), self.limits("99"), self.limits(None), {"rate_limits": []}, {"rate_limits": {"primary": [1]}}):
            self.logs(record)
            self.assertEqual(tool.check(now=NOW), [], record)
        self.logs(self.limits(99, resets=(NOW + HOUR) * 1000))                # milliseconds
        self.assertEqual(len(tool.check(now=NOW)), 1)

    def test_command_line(self):
        def run(*args):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                try:
                    code = tool.main(list(args))
                except SystemExit as stop:
                    code = stop.code
            return code, out.getvalue()
        self.assertEqual(run("status"), (0, "nothing recorded\n"))
        good = ("record", "--source", "claude", "--hours", "5", "--used")
        self.assertEqual(run(*good, "93", "--resets", iso(tool.time.time() + HOUR))[0], 0)
        self.assertIn("93 % used", run("status")[1])
        self.assertIn("would warn", run("check", "--dry-run")[1])
        self.assertIn("warned: claude 5-hour", run("check")[1])
        self.assertEqual(run("check"), (0, "no warning due\n"))
        for bad in ((*good, "101"), (*good, "nan"), (*good, "5", "--resets", "2030-01-01T10:00"), (*good, "5", "--resets", "x"),
                    (*good, "5", "--resets", iso(tool.time.time() - 9)), (*good, "5", "--resets", iso(tool.time.time() + 99 * HOUR)),
                    ("record", "--source", "A b", "--hours", "5", "--used", "5"), ("record", "--source", "a", "--hours", "0", "--used", "5")):
            self.assertEqual(run(*bad)[0], 2, bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
