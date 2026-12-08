"""Wide cast on a small made-up collection: the run folder, the packets each step builds, and the result.
The subagents' picks are written by the test. Run: python3 -m unittest discover tests"""
import contextlib, io, json, os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import core, wide  # noqa: E402


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


def quiet(f, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = f(*a)
    return out, buf.getvalue()


class WideCast(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = os.path.realpath(cls.tmp.name)
        r = cls.root = os.path.join(t, "work")
        write(r, "speed/REPORT.md", "# Speed result\nThe detector grades 120 paragraphs per second on the laptop.\n")
        write(r, "speed/PLAN.md", "# Plan\nMeasure detector throughput on the laptop.\n")
        cls.memo = write(r, "memo/NOTES.md", "# Memory use\nThe grader peaks at 2 GB; see the HB7 batch for details.\n")
        cls.hb7 = write(r, "batch/HB7.md", "# HB7 batch\nHB7 grading run: 4 machines, peak memory per machine.\n")
        write(r, "other/README.md", "# Unrelated\nGarden plans.\n")
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite")}))
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        cls.c.close()
        cls.tmp.cleanup()

    def test_full_run(self):
        out, text = quiet(wide.start, self.c, "how fast and how heavy is the grader?", ["detector speed laptop"])
        run = wide.runs_dir() / out["run"]
        self.assertTrue((run / "map.txt").exists())
        self.assertIn("Read " + str(run / "brief-1-map.md"), text)
        m = (run / "map.txt").read_text()
        self.assertIn("/work/speed | ", m)
        self.assertIn("how fast and how heavy", (run / "brief-1-map.md").read_text())

        # waiting for the map subagent
        out, text = quiet(wide.advance, self.c, str(run))
        self.assertEqual(out["step"], "waiting-1")

        # map picks (with the decoration a model may copy) -> shelf
        (run / "picks-1-map.json").write_text(json.dumps(
            {"facets": ["speed", "memory"], "threads": [wide.tilde(os.path.join(self.root, "speed")) + " | x",
                                                        os.path.join(self.root, "memo"), "~/nowhere"],
             "wordings": ["grader memory peak"]}))
        out, text = quiet(wide.advance, self.c, str(run))
        self.assertEqual(out["step"], "shelf")
        self.assertIn("ignored: ~/nowhere", text)
        idx = json.loads((run / "shelf.idx.json").read_text())
        self.assertIn(self.memo, idx.values())
        self.assertNotIn(self.hb7, idx.values())                  # its thread wasn't picked
        shelf_txt = (run / "shelf.txt").read_text()
        self.assertIn("     › ", shelf_txt)                         # matched docs carry an extract line
        self.assertIn("«", shelf_txt)
        self.assertIn("extracts are your evidence", (run / "brief-2-shelf.md").read_text())

        # shelf picks -> passages; a model's prose around the JSON is tolerated
        d_memo = next(d for d, p in idx.items() if p == self.memo)
        (run / "picks-2-shelf.json").write_text('Here you go: {"docs": ["%s", "d999"]}' % d_memo)
        out, text = quiet(wide.advance, self.c, str(run))
        self.assertEqual(out["step"], "passages")
        self.assertIn("HB7", (run / "passages.txt").read_text())

        # bridge wordings -> result: HB7 is found forward, memo is a shelf pick, neither twice
        (run / "picks-3-bridges.json").write_text(json.dumps({"bridges": ["the batch"], "wordings": ["HB7 batch"]}))
        out, text = quiet(wide.advance, self.c, str(run))
        self.assertEqual(out["step"], "result")
        got = [p for p, _ in out["returned"]]
        self.assertIn(wide.tilde(self.hb7), got)
        self.assertIn(wide.tilde(self.memo), got)
        self.assertEqual(len(got), len(set(got)))
        rec = json.loads((run / "result.json").read_text())
        self.assertEqual(rec["forward"][0], [wide.tilde(self.hb7), "HB7 batch"])
        self.assertIn('"HB7 batch"', text)                        # bridge wordings join the gaps call

    def test_bad_run(self):
        with self.assertRaises(SystemExit):
            wide.advance(self.c, "no-such-run")


if __name__ == "__main__":
    unittest.main()
