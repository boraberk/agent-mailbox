"""Release checks using only temporary synthetic files."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "tools").mkdir()
        for script in ("scan.py", "run_tests.py"):
            shutil.copyfile(ROOT / script, self.root / script)

    def invoke(self, script, *args):
        return subprocess.run(
            [sys.executable, "-B", script, *args], cwd=self.root,
            env=dict(os.environ, SCAN_PRIVATE="sensitive-example"),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
            encoding="utf-8", errors="replace")

    def test_empty_selection(self):
        (self.root / "tools/sample_test.py").write_text("raise SystemExit(1)")
        self.assertEqual(self.invoke("run_tests.py", "other").returncode, 2)
        self.assertEqual(self.invoke("run_tests.py", "sample").returncode, 1)

    def test_private_word_in_readme(self):
        (self.root / "README.md").write_text("sensitive-example")
        result = self.invoke("scan.py")
        self.assertEqual(result.returncode, 1)
        self.assertIn("README.md:1", result.stdout)
        self.assertNotIn("sensitive-example", result.stdout)

    def test_fixture_exception_does_not_cover_file(self):
        (self.root / "tools/memory_test.py").write_text("password" + ": example-value")
        result = self.invoke("scan.py")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("example-value", result.stdout)

    def test_quiet(self):
        (self.root / "sample.txt").write_text("sensitive-example")
        result = self.invoke("scan.py", "--quiet")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("sample.txt", result.stdout)

    def test_oid_exception_is_one_statement_in_one_file(self):
        line = 'count = name(info.contents.context, 3, 0, b"' + '2.5.' + '4.10", result, len(result))'
        (self.root / "tools/wake_agent.py").write_text(line)
        self.assertEqual(self.invoke("scan.py").returncode, 0)
        (self.root / "other.py").write_text(line)
        self.assertEqual(self.invoke("scan.py").returncode, 1)
        (self.root / "other.py").write_text("")
        (self.root / "tools/wake_agent.py").write_text(line + " # another match")
        self.assertEqual(self.invoke("scan.py").returncode, 1)

    def test_public_link_exception_is_local_to_match(self):
        owner = "bora" + "berk"
        url = "https://github.com/" + owner + "/agent-mailbox/security"
        page = self.root / "SECURITY.md"
        (self.root / "scan_private.txt").write_text(owner)
        page.write_text(url)
        self.assertEqual(self.invoke("scan.py").returncode, 0)
        page.write_text(url + " " + owner)
        self.assertEqual(self.invoke("scan.py").returncode, 1)
        page.write_text(url.replace("/agent-mailbox/", "/different/"))
        self.assertEqual(self.invoke("scan.py").returncode, 1)


if __name__ == "__main__":
    unittest.main()
