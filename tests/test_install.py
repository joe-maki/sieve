"""install-skill: the skill folder plus the CLAUDE.md block that gets the skill loaded.
Run: python3 -m unittest discover tests"""
import contextlib, io, os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli  # noqa: E402


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class InstallSkill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.md = self.dir / ".claude" / "CLAUDE.md"

    def tearDown(self):
        self.tmp.cleanup()

    def test_fresh_install_writes_skill_and_block(self):
        rc, out, _ = run("install-skill", "--project", str(self.dir))
        self.assertEqual(rc, 0)
        self.assertTrue((self.dir / ".claude" / "skills" / "sieve" / "SKILL.md").exists())
        text = self.md.read_text()
        self.assertTrue(text.startswith(cli.CLAUDE_MD_BEGIN))
        self.assertIn("Load the `sieve` skill", text)
        self.assertIn("added", out)

    def test_rerun_replaces_block_and_keeps_the_rest(self):
        self.md.parent.mkdir(parents=True)
        self.md.write_text("# Mine\nKeep this.\n")
        run("install-skill", "--project", str(self.dir))
        # an older block with different wording, followed by the user's own text
        text = self.md.read_text().replace("Load the `sieve` skill", "OLD WORDING") + "\n## After\nAlso mine.\n"
        self.md.write_text(text)
        rc, out, _ = run("install-skill", "--project", str(self.dir))
        text = self.md.read_text()
        self.assertEqual(rc, 0)
        self.assertIn("updated", out)
        self.assertEqual(text.count(cli.CLAUDE_MD_BEGIN), 1)
        self.assertNotIn("OLD WORDING", text)
        self.assertTrue(text.startswith("# Mine\nKeep this.\n\n<!-- sieve:begin"))
        self.assertTrue(text.endswith("## After\nAlso mine.\n"))
        rc, out, _ = run("install-skill", "--project", str(self.dir))
        self.assertIn("unchanged", out)

    def test_partial_block_is_left_alone(self):
        self.md.parent.mkdir(parents=True)
        self.md.write_text("x\n<!-- sieve:begin\nhalf a block\n")
        rc, _, err = run("install-skill", "--project", str(self.dir))
        self.assertEqual(rc, 1)
        self.assertIn("left it alone", err)
        self.assertEqual(self.md.read_text(), "x\n<!-- sieve:begin\nhalf a block\n")

    def test_opt_out(self):
        rc, _, _ = run("install-skill", "--project", str(self.dir), "--no-claude-md")
        self.assertEqual(rc, 0)
        self.assertFalse(self.md.exists())

    def test_empty_project_is_refused_not_home(self):
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(self.dir)
        try:
            rc, _, err = run("install-skill", "--project", "")
        finally:
            os.environ["HOME"] = old
        self.assertEqual(rc, 2)
        self.assertIn("--project is empty", err)
        self.assertFalse((self.dir / ".claude").exists())

    def test_default_is_the_home_folder(self):
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(self.dir)
        try:
            rc, _, _ = run("install-skill")
        finally:
            os.environ["HOME"] = old
        self.assertEqual(rc, 0)
        self.assertIn(cli.CLAUDE_MD_BEGIN, self.md.read_text())


if __name__ == "__main__":
    unittest.main()
