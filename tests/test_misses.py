"""The miss log: what the agent gives, what sieve fills in from the usage log and the index.
Run: python3 -m unittest discover tests"""
import contextlib, io, json, os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, misses  # noqa: E402


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


class Misses(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.t = os.path.realpath(cls.tmp.name)
        r = os.path.join(t, "work")
        cls.A = write(r, "a/speed.md", "# Widget speed\nThe widget grades 120 paragraphs per second.\n")
        cls.B = write(r, "b/memory.md", "# Widget memory\nThe widget uses 2 GB of memory.\n")
        cls.C = write(r, "c/budget.md", "# Budget\nThree dollars a month.\n")
        cls.X = write(t, "outside/notes.md", "# Outside the roots\n")
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite"),
                                          "usage_log": os.path.join(t, "usage.jsonl")}))
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        core.load_docs(cls.c)

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        cls.c.close()
        cls.tmp.cleanup()

    def setUp(self):
        self.log = os.path.join(tempfile.mkdtemp(dir=self.t), "misses.jsonl")
        core.CFG.data["misses_log"] = self.log
        self.rows = [
            {"ts": "2026-12-08T10:00:00", "cmd": "find", "session": "s1", "queries": ["widget speed", "widget memory"],
             "returned": [[misses._tilde(self.A), [2]]]},
            {"ts": "2026-12-08T10:01:00", "cmd": "find", "session": "other", "queries": ["budget"],
             "returned": [[misses._tilde(self.C), [2]]]},
            {"ts": "2026-12-08T10:02:00", "cmd": "wide", "session": "s1", "run": "20261208-100200-abcd",
             "returned": [[misses._tilde(self.C), []]]},
        ]

    def test_record_fills_in_the_session(self):
        said = []
        rec = misses.record(self.c, " how heavy is the widget? ", [self.B + ":2", self.A, self.C, self.X, "/no/such.md"],
                            why="the memory figure", session="s1", rows=self.rows, show=said.append)
        self.assertEqual(rec["question"], "how heavy is the widget?")
        self.assertEqual(rec["finds"], [["widget speed", "widget memory"]])          # not the other session's
        self.assertEqual(rec["wide_runs"], ["20261208-100200-abcd"])
        b, a, c, x, none = rec["docs"]
        self.assertEqual((b["line"], b["shown_by"], b["indexed"]), (2, None, True))
        self.assertIsNotNone(b["rank_now"])                     # the wording reaches it: shown-not-read or cut
        self.assertEqual(a["shown_by"], "find")
        self.assertEqual(c["shown_by"], "wide")
        self.assertIsNone(c["rank_now"])                        # "budget" was the other session's wording
        self.assertFalse(x["indexed"])
        self.assertFalse(none["exists"])
        self.assertEqual(misses.read()[-1]["docs"][0]["path"], misses._tilde(self.B))
        text = "\n".join(said)
        self.assertIn("not shown this session; rank", text)
        self.assertIn("not indexed", text)
        self.assertIn("no such file", text)

    def test_no_session(self):
        said = []
        rec = misses.record(self.c, "q", [self.B], session="", rows=self.rows, show=said.append)
        self.assertEqual(rec["finds"], [])
        self.assertIn("no session id", "\n".join(said))
        self.assertIn("no find wordings", "\n".join(said))

    def test_list_and_cli(self):
        misses.record(self.c, "how heavy?", [self.B], session="s1", rows=self.rows, show=lambda *_: None)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["miss", "--list"])
        out = buf.getvalue()
        self.assertIn("1 misses logged", out)
        self.assertIn("usable as a replay case): 1 of 1", out)
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["miss", "question but no doc"])


if __name__ == "__main__":
    unittest.main()
