"""Tests of away.py and of the tools that use it, in a temporary root. Run python -B tools/away_test.py"""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(tempfile.mkdtemp(prefix="away_test_")).resolve()
os.environ["AGENTS_ROOT"] = str(ROOT)
os.environ.pop("AGENT_MAIL_AUTO", None)
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import away
import coord_watch
import mail_watch
import memory_evidence
import memory_quality
import status
import usage_watch

BOXES = ("coordinator", "user", "codex", "codex-lab", "gemini", "research", "writer")
TEAMS = {"codex": ["codex", "codex-*"], "gemini": ["gemini*"], "claude": ["research", "writer", "coordinator"]}
HOUR, WEEK = 3600, 168


def msg(to, text, sender, *flags, env=None, isolated=False):
    return subprocess.run([sys.executable, *(["-I"] if isolated else []), "-B", str(HERE / "status.py"), "msg", to,
                           "--from", sender, *flags, text], capture_output=True, encoding="utf-8",
                          env=dict(os.environ, PYTHONIOENCODING="utf-8", **(env or {})), timeout=60)


def texts(box):
    return [m["text"] for m in status.inbox_read(box)[0]]


def run(*args):
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        try:
            code = away.main(list(args))
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue()


def row(used, hours=WEEK, resets=0, source="codex"):
    return dict(source=source, hours=hours, used=used, resets=resets)


class AwayTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(status.ROOT), ROOT)
        shutil.rmtree(status.BOARD, ignore_errors=True)
        Path(status.INBOX).mkdir(parents=True)
        for box in BOXES:
            (Path(status.INBOX) / (box + ".jsonl")).touch()
        self.settings(teams=TEAMS)
        self.now = time.time()
        self.soon = self.now + 24 * HOUR

    def settings(self, **values):
        (ROOT / "settings.json").write_text(json.dumps(values), encoding="utf-8")

    def held(self, box):
        return away.held().get(box, 0)

    def test_nobody_away(self):
        self.assertEqual(msg("codex", "a", "research", "--auto").returncode, 0)
        self.assertEqual(texts("codex"), ["a"])
        self.assertFalse(away.FOLDER.exists())
        self.assertEqual(run("list"), (0, "nobody is away\n"))

    def test_automatic_mail_is_refused(self):
        away.set_away("codex", self.soon)
        for box, flags, env, isolated in (("codex", ("--auto",), None, False), ("codex-lab", (), {"AGENT_MAIL_AUTO": "1"}, False),
                                          ("codex", ("--auto",), None, True)):
            for sender in ("coordinator", "codex-lab"):
                r = msg(box, "reminder", sender, *flags, env=env, isolated=isolated)
                self.assertEqual((r.returncode, r.stdout), (75, ""), r.stderr)
                self.assertIn("away until", r.stderr)
            self.assertEqual((texts(box), self.held(box)), ([], 0))
        self.assertEqual(msg("research", "x", "coordinator", "--auto").returncode, 0)

    def test_other_mail_is_held(self):
        away.set_away("codex", self.soon)
        r = msg("codex-lab", "job", "research", "--id", "demo-1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("held for codex-lab: away until"), r.stdout)
        self.assertEqual((texts("codex-lab"), self.held("codex-lab"), away.release()), ([], 1, {}))
        for sender in ("user", "codex", "codex-lab"):
            self.assertTrue(msg("codex-lab", sender, sender).stdout.startswith("left for"))
        self.assertTrue(msg("codex-lab", "forced", "research", "--force", "--auto").stdout.startswith("left for"))
        self.assertEqual(texts("codex-lab"), ["user", "codex", "codex-lab", "forced"])
        board = subprocess.run([sys.executable, "-B", str(HERE / "status.py"), "show"], capture_output=True, encoding="utf-8").stdout
        self.assertIn("AWAY: codex until", board)
        self.assertIn("AWAY: held mail: codex-lab 1", board)

    def test_coordinator_and_user_are_never_away(self):
        away.set_away("claude", self.soon)
        self.assertEqual(away.decide("research", "coordinator")[0], "hold")
        self.assertEqual(away.decide("research", "writer")[0], "deliver")
        for box in ("coordinator", "user"):
            self.assertTrue(msg(box, "warning", "codex", "--auto").stdout.startswith("left for"))
            self.assertEqual(run("set", box)[0], 2)

    def test_single_box_and_no_teams(self):
        self.settings()
        away.set_away("codex")
        self.assertEqual([away.decide("codex", s)[0] for s in ("research", "codex-lab", "codex", "user")], ["hold", "hold", "deliver", "deliver"])
        self.assertEqual(away.decide("codex-lab", "research", True)[0], "deliver")
        self.assertIn("codex until `back` (no reason given)", run("list")[1])
        self.assertEqual(away.sync([row(99, resets=self.soon)], 98), [])

    def test_covered_box_gets_its_mail(self):
        away.set_away("codex", self.soon)
        away.COVER.parent.mkdir(parents=True)
        away.COVER.write_text('{"boxes": ["codex"]}', encoding="utf-8")
        self.assertEqual([away.decide("codex", "research", auto)[0] for auto in (False, True)], ["deliver", "refuse"])
        self.assertEqual(away.decide("codex-lab", "research")[0], "hold")

    def test_renamed_box(self):
        self.settings(teams=TEAMS, old_names={"old-lab": "codex-lab"})
        away.set_away("codex", self.soon)
        with patch.object(status, "OLD_NAMES", {"old-lab": "codex-lab"}):
            self.assertEqual(away.decide("codex", "old-lab")[0], "deliver")
        self.assertTrue(msg("old-lab", "x", "research").stdout.startswith("held for old-lab"))
        self.assertEqual(self.held("codex-lab"), 1)

    def test_return_delivers_unchanged_and_once(self):
        away.set_away("codex", self.soon)
        for i in range(3):
            msg("codex", "m%d \u0130\u015f\u2028 | x" % i, "research", "--id", "demo-1")
        before = away.held_path("codex").read_bytes()
        self.assertEqual(run("back", "codex"), (0, "codex is back\ndelivered: codex 3\n"))
        self.assertEqual((Path(status.INBOX) / "codex.jsonl").read_bytes(), before)
        self.assertEqual(set(json.loads(before.splitlines()[0])), {"at", "from", "text", "id"})
        self.assertEqual((run("release"), run("back", "codex")), ((0, "delivered: nothing\n"), (0, "codex was not away\n")))
        self.assertEqual(len(list(away.DELIVERED.iterdir())), 1)

    def test_an_expired_absence_needs_no_watcher(self):
        def expire():
            data = away.load()
            data["away"]["codex"]["until"] = time.time() - 1
            away.save(data)
        away.set_away("codex", self.soon)
        msg("codex", "one", "research")
        expire()
        shown = subprocess.run([sys.executable, "-B", str(HERE / "status.py"), "inbox", "codex"], capture_output=True, encoding="utf-8").stdout
        self.assertIn("one", shown)
        away.set_away("codex", self.soon)
        msg("codex", "two", "research")
        expire()
        self.assertEqual(msg("codex", "three", "research", "--auto").returncode, 0)
        self.assertEqual(texts("codex"), ["one", "two", "three"])              # held mail goes first

    def test_watchers_deliver(self):
        for text, go in (("a", lambda: mail_watch.main(["list"])), ("b", self.one_round)):
            away.set_away("codex", self.soon)
            msg("codex", text, "research")
            data = away.load()
            data["away"].clear()
            away.save(data)
            with redirect_stdout(io.StringIO()):
                go()
        self.assertEqual(texts("codex"), ["a", "b"])

    @staticmethod
    def one_round():
        with patch.object(sys, "argv", ["coord_watch.py", "--hours", "0.0001", "--every", "1"]), \
             patch.object(coord_watch, "memory_quality_step", lambda: []):
            try:
                coord_watch.main()
            except SystemExit:
                pass

    def test_crash_between_the_steps_does_not_deliver_twice(self):
        away.set_away("codex", self.soon)
        msg("codex", "one", "research")
        msg("codex", "two", "research")
        first = away.held_path("codex").read_bytes().splitlines(True)[0]
        (Path(status.INBOX) / "codex.jsonl").write_bytes(first)
        self.assertEqual(away.set_back("codex"), (True, {"codex": 1}))
        self.assertEqual(texts("codex"), ["one", "two"])

    def test_failed_delivery_stays_held(self):
        away.set_away("codex", self.soon)
        msg("codex", "one", "research")
        with patch.object(status, "append_bytes", side_effect=OSError("disk full")):
            self.assertEqual(away.set_back("codex")[1], {})
        self.assertEqual((texts("codex"), away.release(), texts("codex")), ([], {"codex": 1}, ["one"]))

    def test_damaged_state_does_not_stop_mail(self):
        away.FOLDER.mkdir(parents=True)
        entry = '{"away": {"codex": {"until": %s, "by": "person", "reason": "", "window": ""}}, "back": {}, "full": {}}'
        bad = ("{", "[]", "{}", entry % '"x"', entry % "false", entry % "NaN", entry % "-1", '{"away": {}, "back": {"codex": 5}, "full": {}}')
        for text in bad:
            away.STATE.write_text(text, encoding="utf-8")
            r = msg("codex", "x", "research", "--auto")
            self.assertEqual(r.returncode, 0, text)
            self.assertIn("nobody counts as away", r.stderr)
            self.assertEqual(run("set", "codex")[0], 1)
            self.assertEqual(away.STATE.read_text(encoding="utf-8"), text)      # not overwritten
            self.assertIn("cannot be read", run("list")[1])
        self.assertEqual(len(texts("codex")), len(bad))

    def test_command_line(self):
        end = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
        self.assertIn("codex until 20", run("set", "codex", "--until", end, "--reason", "weekly  limit")[1])
        self.assertIn("(weekly limit)", run("list")[1])
        self.assertEqual(run("set", "writer", "--hours", "2")[0], 0)
        for args in (("set", "nobody"), ("back", "nobody"), ("set", "codex", "--hours", "0"), ("set", "codex", "--hours", "nan"),
                     ("set", "codex", "--hours", "1e300"), ("set", "codex", "--until", "2020-01-01T00:00+00:00"),
                     ("set", "codex", "--until", "2040-01-01T00:00"), ("set", "codex", "--until", "soon"),
                     ("set", "codex", "--until", end, "--hours", "1"), ("set", "a/b"), ()):
            self.assertEqual(run(*args)[0], 2, args)

    def test_odd_team_settings(self):
        for value in ([], "codex", {"codex": "codex"}, {"codex": []}, {"codex": [1]}, {"Bad name": ["codex"]}, {"box:codex": ["codex"]}):
            self.settings(teams=value)
            self.assertEqual(away.teams(), {}, value)

    # ---- usage limits

    def sync(self, *rows, now=None):
        return away.sync(list(rows), 98, now)

    def test_usage_marks_and_ends(self):
        week, short = self.now + 90 * HOUR, self.now + 3 * HOUR
        self.assertEqual(self.sync(row(97, resets=week)), [])
        self.assertEqual(self.sync(row(None, resets=week)), [])
        self.assertEqual(self.sync(row(99)), [])                                # no reset time known: nobody would end it
        self.assertEqual(self.sync(row(99, resets=week, source="other")), [])
        self.assertEqual(len(self.sync(row(98, resets=week), row(40, 5, short))), 1)
        self.assertEqual(away.absence("codex-lab")[1]["until"], week)
        self.assertEqual(self.sync(row(99, resets=week + 60)), [])              # the same window
        self.assertEqual(self.sync(row(None, resets=week), row(3, 5, short)), [])   # too old to trust: stays
        self.assertEqual(self.sync(), [])
        self.assertIsNotNone(away.absence("codex")[0])
        self.assertEqual(self.sync(row(2, resets=week + 80 * HOUR)), ["codex is back"])   # an early reset
        self.assertIsNone(away.absence("codex")[0])

    def test_usage_with_two_windows(self):
        week, short = self.now + 90 * HOUR, self.now + 3 * HOUR
        self.sync(row(50, resets=week), row(99, 5, short))
        self.assertEqual(away.absence("codex")[1]["until"], short)
        self.sync(row(98, resets=week), row(99, 5, short))
        self.assertEqual(away.absence("codex")[1]["until"], week)
        self.sync(row(None, resets=week), row(99, 5, short))                    # the longer one is not forgotten
        self.assertEqual(away.absence("codex")[1]["until"], week)
        away.set_back("codex")
        self.sync(row(99, resets=week), row(10, 5, short))
        self.assertIsNone(away.absence("codex")[0])                             # a person said it is back
        self.sync(row(99, resets=week), row(99, 5, short + 5 * HOUR))
        self.assertEqual(away.absence("codex")[1]["until"], short + 5 * HOUR)   # but this is another window

    def test_a_person_wins(self):
        week = self.now + 90 * HOUR
        away.set_away("codex")
        self.assertEqual(self.sync(row(1, resets=week)), [])
        self.assertEqual(self.sync(row(99, resets=week)), [])
        self.assertEqual(away.absence("codex")[1]["until"], 0)
        away.set_back("codex")
        self.assertEqual(self.sync(row(99, resets=week)), [])                   # the window was known when `back` came
        self.assertEqual(len(self.sync(row(99, resets=week + WEEK * HOUR), now=week + 1)), 1)

    def test_usage_watch_marks_after_the_warning(self):
        ends = datetime.fromtimestamp(self.soon, timezone.utc).isoformat()
        usage_watch.record("codex", WEEK, 98.5, ends)
        self.assertEqual(len(usage_watch.check(dry_run=True)), 1)
        self.assertIsNone(away.absence("codex")[0])
        self.assertEqual(len(usage_watch.check()), 1)
        self.assertEqual(away.absence("codex-lab")[0], "codex")
        self.assertEqual(len(texts("coordinator")), 1)
        usage_watch.record("codex", WEEK, 98.7, ends)
        with patch.object(away, "sync", side_effect=OSError("locked")):
            self.assertEqual(usage_watch.check(), [])

    # ---- tools that send mail by themselves

    def test_lesson_reminders(self):
        tool = ROOT / "timer.py"
        tool.write_text("import subprocess, sys\nprint('rc', subprocess.run([sys.executable, '-B', %r, 'msg', 'codex', '--from', "
                        "'coordinator', 'x'], capture_output=True).returncode)\n" % str(HERE / "status.py"), encoding="utf-8")
        away.set_away("codex", self.soon)
        self.assertFalse(memory_evidence.send_mail("codex", "y"))
        self.assertIn("rc 75", memory_quality.timer_step(str(tool), str(ROOT / "quality.json")))
        self.assertEqual((texts("codex"), self.held("codex")), ([], 0))
        away.set_back("codex")
        self.assertTrue(memory_evidence.send_mail("codex", "y"))
        self.assertIn("rc 0", memory_quality.timer_step(str(tool), str(ROOT / "quality.json")))
        self.assertEqual(texts("codex"), ["y", "x"])

    def test_writers_race_with_the_return(self):
        away.set_away("codex", self.soon)
        codes = []
        threads = [threading.Thread(target=lambda n=n: codes.extend(msg("codex", "w%d-%d" % (n, i), "research").returncode for i in range(8)))
                   for n in range(4)]
        for t in threads:
            t.start()
        while self.held("codex") < 5 and any(t.is_alive() for t in threads):
            time.sleep(.02)
        away.set_back("codex")
        for t in threads:
            t.join()
        away.release()
        self.assertEqual(codes, [0] * 32)
        self.assertEqual(sorted(texts("codex")), sorted("w%d-%d" % (n, i) for n in range(4) for i in range(8)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
