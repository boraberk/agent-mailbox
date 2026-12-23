"""Tests of notes_archive.py in a temporary folder. Run python -B tools/notes_archive_test.py"""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ["AGENTS_ROOT"] = tempfile.mkdtemp(prefix="notes_archive_root_")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import notes_archive as tool

NOTES = "# Notes\n\nRules stay here.\n\n## 1 March\n- old ğüş\n\n## 2 March\n```\n## 3 March\n```\n- old too\n\n## 3 March\n- new\n\n## 4 March\n- newest"


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="notes_archive_")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.notes, self.archive = self.folder / "NOTES.md", self.folder / "archive/NOTES-old.md"
        self.write(NOTES)

    def write(self, text):
        self.notes.write_bytes(text.encode("utf-8"))

    def call(self, *extra, keep="3 March"):
        out = io.StringIO()
        with redirect_stdout(out):
            code = tool.main([str(self.notes), str(self.archive), "--keep-from", keep, *extra])
        self.assertEqual(code, 0)
        return out.getvalue()

    def refused(self, word, keep="3 March"):
        before = self.notes.read_bytes()
        with self.assertRaises(SystemExit) as stop:
            self.call(keep=keep)
        self.assertIn(word, str(stop.exception.code))
        self.assertEqual(self.notes.read_bytes(), before)
        self.assertEqual(list(self.folder.glob("*.tmp")), [])

    def test_moves_only_the_old_sections(self):
        for nl in ("\n", "\r\n"):
            with self.subTest(nl=nl):
                text = NOTES.replace("\n", nl)
                self.write(text)
                self.archive.unlink(missing_ok=True)
                self.assertIn("sections that move: 2", self.call())
                start, stop = text.index("## 1 March"), text.rindex("## 3 March")
                kept, moved = self.notes.read_bytes().decode(), self.archive.read_bytes().decode()
                self.assertTrue(moved.endswith(text[start:stop]))
                self.assertTrue(kept.startswith(text[:start] + "## Older sections archived" + nl))
                self.assertTrue(kept.endswith(text[stop:]))
                self.assertIn("`archive/NOTES-old.md`", kept)
                self.assertEqual(kept.count("\n") - kept.count("\r\n"), 0 if nl == "\r\n" else kept.count("\n"))

    def test_dry_run_changes_nothing(self):
        self.assertIn("from '1 March' to '2 March'", self.call("--dry-run"))
        self.assertEqual(self.notes.read_bytes(), NOTES.encode())
        self.assertFalse(self.archive.exists())

    def test_heading_in_a_code_block_is_text(self):
        self.write("# N\n\n## A\n~~~~\n~~~\n## B\n~~~~\nx\n\n## C\ny\n")
        self.refused("contains", keep="B")
        self.call(keep="C")
        self.assertIn("## B", self.archive.read_text(encoding="utf-8"))

    def test_refusals(self):
        self.refused("contains", keep="9 March")
        self.refused("nothing to archive", keep="1 March")
        self.archive.parent.mkdir()
        self.archive.write_text("earlier archive")
        self.refused("exists")
        self.assertEqual(self.archive.read_text(), "earlier archive")
        self.archive.unlink()
        self.write("# only a header\n")
        self.refused("no '## ' sections")
        self.notes.write_bytes(b"## a\n\xff\n## b\n")
        self.refused("cannot be read", keep="b")

    def test_another_writer(self):
        real, calls = os.stat, []

        def stat(path, *a, **k):
            if str(path) == str(self.notes):
                calls.append(1)
                if len(calls) == 2:                # just before the notes file is replaced
                    with open(self.notes, "ab") as f:
                        f.write(b"\nadded by another session")
            return real(path, *a, **k)
        with patch.object(tool.os, "stat", stat), self.assertRaises(SystemExit) as stop:
            self.call()
        self.assertIn("changed while", str(stop.exception.code))
        self.assertEqual(self.notes.read_bytes(), NOTES.encode() + b"\nadded by another session")
        self.assertFalse(self.archive.exists())
        self.assertEqual(list(self.folder.glob("*.tmp")), [])

    def test_replace_fails(self):
        with patch.object(tool.status, "replace_file", side_effect=PermissionError()):
            self.refused("nothing changed")
        self.assertFalse(self.archive.exists())

    def test_twice(self):
        self.call()
        first = self.archive.read_bytes()
        self.archive = self.folder / "archive/NOTES-second.md"
        self.call(keep="4 March")
        self.assertIn("## 3 March\n- new", self.archive.read_text(encoding="utf-8"))
        self.assertIn("NOTES-old.md", self.archive.read_text(encoding="utf-8"))      # the first pointer is not lost
        self.assertEqual((self.folder / "archive/NOTES-old.md").read_bytes(), first)


if __name__ == "__main__":
    unittest.main(verbosity=2)
