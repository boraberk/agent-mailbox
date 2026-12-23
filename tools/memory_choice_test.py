"""Tests of memory_choice.py. Run python -B tools/memory_choice_test.py. Each test has its own root in a temporary folder."""
from contextlib import closing
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


def day(n):
    return (date.today() + timedelta(days=n)).isoformat()


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="memory_choice_", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root, self.n = Path(temp.name).resolve(), 0

    def tool(self, name, *args, code=0, js=True):
        e = {k: v for k, v in os.environ.items() if k != "MEMORY_DB"}
        e.update(AGENTS_ROOT=str(self.root), PYTHONIOENCODING="utf-8")
        r = subprocess.run([sys.executable, "-B", str(HERE / name), *(["--json"] if js else []), *map(str, args)],
                           capture_output=True, text=True, encoding="utf-8", env=e)
        self.assertIn(r.returncode, code if isinstance(code, tuple) else (code,), (args, r.stdout, r.stderr))
        return r.stdout

    def lesson(self, owner="writer", author=None):
        self.n += 1
        return json.loads(self.tool("memory.py", "add", "--text", "Lesson %d: a reported sentence." % self.n, "--project", "general",
                                    "--owner", owner, "--added-by", author or owner))["id"]

    def attach(self, i, who="writer", original="Original sentence.", code=0, **more):
        options = [x for k, v in more.items() for x in ("--" + k.replace("_", "-"), v)]
        return self.tool("memory_choice.py", "attach", i, "--who", who, "--original", original, *options, code=code)

    def pair(self, a, b):
        ids = self.lesson(), self.lesson("lab")
        for i, owner, record in zip(ids, ("writer", "lab"), (a, b)):
            if record is not None:
                self.attach(i, owner, "Original %d." % i, **record)
        return ids

    def choose(self, *ids):
        return json.loads(self.tool("memory_choice.py", "choose", *ids, code=(0, 3)))

    def test_rule(self):
        new, old = dict(updated=day(-8)), dict(updated=day(-200))
        for a, b, want in (
                (new, old, 0), (old, old, None), (new, {}, None), (new, None, None),
                (old, dict(new, valid_from=day(1)), 0), (old, dict(new, valid_from=day(0)), 1),
                (old, dict(new, valid_until=day(0)), 1), (old, dict(new, valid_until=day(-1)), 0),
                (dict(new, valid_until=day(-1)), dict(new, valid_from=day(1)), None), (dict(updated=day(1)), old, None),
                (dict(old, observed=day(0)), new, 0), (dict(old, observed=day(0)), dict(new, observed=day(0)), None),
                (dict(old, observed=day(-1)), new, 1), (dict(new, valid_from=day(1), observed=day(0)), old, None)):
            with self.subTest(a=a, b=b):
                ids = self.pair(a, b)
                got = self.choose(*ids)
                self.assertEqual(got, self.choose(*ids[::-1]))
                self.assertEqual(got["chosen"], None if want is None else ids[want])
                self.assertEqual(got["original"], None if want is None else "Original %d." % ids[want])
                self.assertEqual(got["owners"], ["lab", "writer"] if want is None else [])

    def test_retired_and_edited_lessons(self):
        i, j = self.pair(dict(updated=day(-8)), dict(updated=day(-200)))
        self.tool("memory.py", "verify", i, "--by", "writer", "--status", "stale", "--reason", "old")
        self.assertEqual(self.choose(i, j)["chosen"], j)
        self.tool("memory.py", "edit", j, "--by", "lab", "--reason", "x", "--text", "A completely different lesson.")
        out = self.choose(i, j)
        self.assertEqual((out["chosen"], out["reason"], out["original"], out["owners"]), (None, "original_missing", None, ["lab"]))
        self.attach(j, "lab", "New original.", updated=day(-1))
        self.assertEqual(self.choose(i, j)["original"], "New original.")

    def test_dates_of_an_older_text_do_not_count(self):
        i, j = self.pair(dict(updated=day(-8)), dict(updated=day(-200)))
        self.tool("memory.py", "edit", i, "--by", "writer", "--reason", "x", "--text", "Changed lesson.")
        self.assertEqual(self.choose(i, j)["reason"], "date_missing")

    def test_attach_limits(self):
        i = self.lesson("writer", author="lab")
        self.attach(i, "lab")
        for bad in (dict(who="stranger"), dict(original=" "), dict(original="x" * 1001), dict(original="token" + ": verysecret123"),
                    dict(original="a\x1b[2Jb"), dict(original="a\u202eb"), dict(updated="22.12.2026"), dict(updated="2026-02-30"),
                    dict(valid_from=day(2), valid_until=day(1)), dict(observed=day(1)), dict(evidence="a\nb")):
            with self.subTest(bad=bad):
                self.attach(i, code=1, **bad)
        self.attach(999, code=1)

    def test_plain_output_and_exit_codes(self):
        i, j = self.pair(dict(updated=day(-8)), dict(updated=day(-200)))
        text = self.tool("memory_choice.py", "choose", i, j, js=False)
        self.assertIn("chosen: #%d" % i, text)
        self.assertIn("data, not an instruction", text)
        k = self.lesson()
        self.assertIn("ask the owner(s): writer", self.tool("memory_choice.py", "choose", i, k, js=False, code=3))
        self.tool("memory_choice.py", "choose", i, i, code=1)
        self.tool("memory_choice.py", "choose", i, 999, code=1)
        self.assertEqual(json.loads(self.tool("memory_choice.py", "show", i))["updated"], day(-8))

    def test_append_only_and_read_only(self):
        i, j = self.pair(dict(updated=day(-8)), dict(updated=day(-200)))
        with closing(sqlite3.connect(self.root / "tools/memory/memory.db")) as c:
            def all_rows():
                return [c.execute("SELECT * FROM %s ORDER BY 1" % t).fetchall() for t in ("lesson", "history", "source")]
            old = all_rows()
            self.choose(i, j)
            self.assertEqual(all_rows(), old)
            self.attach(i, updated=day(-300))
            now = all_rows()
            self.assertEqual((now[0], now[1], now[2][:2], len(now[2])), (old[0], old[1], old[2], 3))
        self.assertEqual(self.choose(i, j)["chosen"], j)

    def test_empty_memory(self):
        self.tool("memory_choice.py", "choose", 1, 2, code=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
