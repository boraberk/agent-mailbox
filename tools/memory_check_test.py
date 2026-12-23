"""Tests of memory_check.py and of its warning line in memory.py search. Run python -B tools/memory_check_test.py

Every test builds its own project root in a temporary folder.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class CheckTests(unittest.TestCase):
    PROBE = ("--file", "app/conf.txt", "--look", "WARN_AT =", "--expect", "= 90")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="memory_check_", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "app").mkdir()
        self.conf = self.root / "app/conf.txt"
        self.conf.write_text("# settings\nWARN_AT = 90   # per cent\nSTOP_AT = 98\n", encoding="utf-8")

    def tool(self, name, *args, code=0, js=True, env=None, folder=HERE):
        e = {k: v for k, v in os.environ.items() if k != "MEMORY_DB"}
        e.update(AGENTS_ROOT=str(self.root), PYTHONIOENCODING="utf-8", **(env or {}))
        r = subprocess.run([sys.executable, "-B", str(folder / name), *(["--json"] if js else []), *map(str, args)],
                           capture_output=True, text=True, encoding="utf-8", env=e, cwd=self.root)
        self.assertEqual(r.returncode, code, (args, r.stdout, r.stderr))
        return r.stdout or r.stderr

    def lesson(self, text="The warning limit is 90 per cent.", evidence="app/conf.txt", owner="writer", author="lab"):
        return json.loads(self.tool("memory.py", "add", "--text", text, "--project", "general", "--owner", owner,
                                    "--added-by", author, "--evidence", evidence))["id"]

    def set(self, i, *args, who="writer", code=0):
        return self.tool("memory_check.py", "set", i, "--who", who, *args, code=code)

    def result(self, i, code):
        return json.loads(self.tool("memory_check.py", "run", i, code=code))

    def test_holds_then_refuted(self):
        i = self.lesson()
        self.assertEqual(self.result(i, 3)["state"], "no_probe")
        self.set(i, *self.PROBE)
        self.assertEqual(self.result(i, 0)["show"], "Lesson: The warning limit is 90 per cent.\nToday: WARN_AT = 90   # per cent")
        self.assertIn("checked today: holds", self.tool("memory.py", "search", "warning", js=False))
        self.conf.write_text("WARN_AT = 80\n", encoding="utf-8")
        r = self.result(i, 4)
        self.assertEqual((r["state"], r["show"]), ("refuted", "Today: WARN_AT = 80"))      # the old lesson is not handed on
        self.assertIn("does not confirm this lesson; now: WARN_AT = 80", self.tool("memory.py", "search", "warning", js=False))
        a = json.loads(self.tool("memory_check.py", "audit"))
        self.assertEqual((a["probes"], a["refuted"], [p["id"] for p in a["problems"]]), (1, 1, [i]))

    def test_no_clear_answer(self):
        i = self.lesson()
        self.set(i, *self.PROBE)
        for text, state in (("OTHER = 1\n", "line_not_found"), ("WARN_AT = 90\nWARN_AT = 90\n", "several_lines"),
                            ("WARN_AT = 90 token" + ": abcdefgh1\n", "hidden_line")):
            self.conf.write_text(text, encoding="utf-8")
            r = self.result(i, 3)
            self.assertEqual((r["state"], r["line"]), (state, None))
            self.assertIn("Lesson: ", r["show"])
        self.conf.write_bytes(b"WARN_AT = \xff\xfe")
        self.assertEqual(self.result(i, 3)["state"], "unreadable")
        self.conf.unlink()
        r = self.result(i, 3)
        self.assertEqual((r["state"], r["evidence"]), ("file_missing", "evidence_missing"))
        self.conf.write_text("WARN_AT = 90\n", encoding="utf-8")
        self.tool("memory.py", "edit", i, "--by", "writer", "--reason", "x", "--text", "Another lesson.", js=False)
        self.assertEqual(self.result(i, 3)["state"], "lesson_changed")

    def test_exists_and_clear(self):
        i = self.lesson()
        self.set(i, "--file", "app/conf.txt", "--exists")
        self.assertEqual(self.result(i, 0)["line"], "app/conf.txt exists")
        self.conf.unlink()
        self.assertEqual(self.result(i, 4)["show"], "Today: app/conf.txt does not exist")
        self.tool("memory_check.py", "clear", i, "--who", "Lab ")
        self.assertEqual(self.result(i, 3)["state"], "no_probe")

    def test_refusals(self):
        i = self.lesson()
        self.set(i, *self.PROBE, who="stranger", code=1)
        self.set(i, "--file", "app/conf.txt", "--look", "WARN_AT =", "--expect", "80", code=1)       # does not hold now
        self.set(i, "--file", "app/conf.txt", "--look", "_AT =", "--expect", "9", code=1)            # two lines
        self.set(i, "--file", "app/conf.txt", "--look", "WARN_AT =", code=1)
        self.set(i, "--file", "app/conf.txt", "--exists", "--look", "WARN", code=1)
        self.set(i, "--file", "app/conf.txt", "--look", "WARN\nSTOP", "--expect", "9", code=1)
        self.set(999, *self.PROBE, code=1)
        self.assertEqual(self.result(i, 3)["state"], "no_probe")

    def test_closed_paths(self):
        i = self.lesson()
        (self.root / "tools/status/inbox").mkdir(parents=True)
        names = ["app/.env", "app/x.env.local", "app/x.db", "app/x.db-wal", "app/a.key", "x/.git/config", "secrets/a.txt", "app/auth.json",
                 ".claude/settings.json", ".codex/a.toml", "tools/status/inbox/a.jsonl", "tools/res/claims.json"]
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("HOST = example\n", encoding="utf-8")
        outside = self.root.parent / (self.root.name + "_outside.txt")
        outside.write_text("HOST = example\n")
        self.addCleanup(outside.unlink)
        for name in (*names, names[0].upper(), "tools/memory/memory.db", "tools/memory", "app/../app/conf.txt", "../" + outside.name, str(outside)):
            self.set(i, "--file", name, "--exists", code=1)
            self.set(i, "--file", name, "--look", "HOST =", "--expect", "example", code=1)
        for name in ("app/environment.py", "tools/memory_x.py", "app/keyboard.txt"):                  # similar names stay open
            (self.root / name).write_text("HOST = 1\n", encoding="utf-8")
            self.set(i, "--file", name, "--exists")

    def test_link_is_not_followed(self):
        (self.root / "real").mkdir()
        (self.root / "real/a.txt").write_text("x")
        link = self.root / "app/link"
        if os.name == "nt":
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.root / "real")], capture_output=True).returncode == 0
        else:
            os.symlink(self.root / "real", link)
            made = True
        if not made:
            self.skipTest("links cannot be made here")
        self.set(self.lesson(), "--file", "app/link/a.txt", "--exists", code=1)

    def test_expected_text_is_whole(self):
        i = self.lesson()
        self.set(i, "--file", "app/conf.txt", "--look", "WARN_AT =", "--expect", "90")
        for value, code in (("900", 4), ("190", 4), ("90%", 0), ("'90'", 0), ("x90", 4)):
            self.conf.write_text("WARN_AT = %s\n" % value, encoding="utf-8")
            self.result(i, code)

    def test_nothing_is_executed(self):
        i, mark = self.lesson(), self.root / "ran.txt"
        self.conf.write_text("X = $(touch ran.txt); __import__('os').system('echo 1 > ran.txt')\n", encoding="utf-8")
        self.set(i, "--file", "app/conf.txt", "--look", "X = $(touch", "--expect", "__import__('os').system(")
        self.result(i, 0)
        self.assertFalse(mark.exists())

    def test_evidence(self):
        gone = "evidence_missing"
        for k, want in (("app/conf.txt", None), ("app/none.md", gone), (str(self.root / "app/none.md") + ":12", gone), ("app/conf.txt (14:31)", None),
                        ("app/conf.txt; app/none.log", gone), ("python app/none.py --x", None), ("https://example.org/a/b.html", None),
                        ("app/*.md", None), ("LOGBOOK", None), ("app/conf.txt#L1-L3", None)):
            self.assertEqual(self.result(self.lesson("Lesson " + k, k), 3)["evidence"], want, k)

    def test_quoted_source(self):
        i = self.lesson()
        self.tool("memory_choice.py", "attach", i, "--who", "writer", "--original", "WARN_AT = 90   # per cent\nSTOP_AT = 98",
                  "--evidence", "app/conf.txt:2-3")
        self.assertIsNone(self.result(i, 3)["evidence"])
        self.conf.write_bytes(b"FIRST\r\nWARN_AT = 90   # per cent\r\nSTOP_AT = 98\r\n")                 # moved lines and CRLF are fine
        self.assertIsNone(self.result(i, 3)["evidence"])
        self.conf.write_text("WARN_AT = 80\n", encoding="utf-8")
        self.assertEqual(self.result(i, 3)["evidence"], "quote_gone")

    def test_search_does_not_depend_on_it(self):
        i = self.lesson()
        copies = self.root / "copies"
        copies.mkdir()
        for name in ("memory.py", "config.py"):
            shutil.copyfile(HERE / name, copies / name)
        before = self.tool("memory.py", "search", "warning")
        plain = self.tool("memory.py", "search", "warning", js=False, folder=copies)                    # no memory_check.py there
        self.set(i, *self.PROBE)
        self.assertEqual(self.tool("memory.py", "search", "warning"), before)                           # JSON output unchanged
        for broken in ("raise RuntimeError('x')\n", "syntax error(\n"):
            (copies / "memory_check.py").write_text(broken)
            self.assertEqual(self.tool("memory.py", "search", "warning", js=False, folder=copies), plain)

    def test_database_of_another_place(self):
        i = self.lesson()
        self.set(i, *self.PROBE)
        self.conf.unlink()
        other = self.root / "other.db"
        shutil.copyfile(self.root / "tools/memory/memory.db", other)
        env = {"MEMORY_DB": str(other)}
        self.assertNotIn("WARNING", self.tool("memory.py", "search", "warning", js=False, env=env))
        self.tool("memory_check.py", "run", i, code=1, env=env)

    def test_append_only(self):
        i = self.lesson()
        with closing(sqlite3.connect(self.root / "tools/memory/memory.db")) as c:
            def all_rows():
                return [c.execute("SELECT * FROM %s ORDER BY 1" % t).fetchall() for t in ("lesson", "history")]
            old = all_rows()
            self.set(i, *self.PROBE)
            self.set(i, "--file", "app/conf.txt", "--exists", who="lab")
            self.assertEqual(all_rows(), old)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM probe").fetchone()[0], 2)

    def test_empty_memory(self):
        self.assertEqual(json.loads(self.tool("memory_check.py", "audit"))["lessons"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
