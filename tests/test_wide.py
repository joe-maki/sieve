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

        # Default (2-step standard) mode finishes directly after shelf picks!
        d_memo = next(d for d, p in idx.items() if p == self.memo)
        (run / "picks-2-shelf.json").write_text('Here you go: {"docs": ["%s", "d999"]}' % d_memo)
        out, text = quiet(wide.advance, self.c, str(run))
        self.assertEqual(out["step"], "result")
        got = [p for p, _ in out["returned"]]
        self.assertIn(wide.tilde(self.memo), got)
        self.assertIn("--deep", text)
        self.assertIn("[", text)
        self.assertIn("cited by", text)

    def test_deep_three_step_run(self):
        out, text = quiet(wide.start, self.c, "how fast and how heavy is the grader?", ["detector speed laptop"], True)
        run = wide.runs_dir() / out["run"]
        (run / "picks-1-map.json").write_text(json.dumps(
            {"facets": ["speed", "memory"], "threads": [wide.tilde(os.path.join(self.root, "speed")),
                                                        os.path.join(self.root, "memo")],
             "wordings": ["grader memory peak"]}))
        out, _ = quiet(wide.advance, self.c, str(run))
        self.assertEqual(out["step"], "shelf")
        idx = json.loads((run / "shelf.idx.json").read_text())
        d_memo = next(d for d, p in idx.items() if p == self.memo)
        (run / "picks-2-shelf.json").write_text('Here you go: {"docs": ["%s", "d999"]}' % d_memo)
        out, _ = quiet(wide.advance, self.c, str(run))
        self.assertEqual(out["step"], "passages")
        self.assertIn("HB7", (run / "passages.txt").read_text())

        (run / "picks-3-bridges.json").write_text(json.dumps({"bridges": ["the batch"], "wordings": ["HB7 batch"]}))
        out, text = quiet(wide.advance, self.c, str(run))
        self.assertEqual(out["step"], "result")
        got = [p for p, _ in out["returned"]]
        self.assertIn(wide.tilde(self.hb7), got)
        self.assertIn(wide.tilde(self.memo), got)
        self.assertEqual(len(got), len(set(got)))
        rec = json.loads((run / "result.json").read_text())
        self.assertEqual(rec["forward"][0], [wide.tilde(self.hb7), "HB7 batch"])
        self.assertIn('"HB7 batch"', text)

    def test_fast_zero_subagent_mode(self):
        out, text = quiet(wide.fast, self.c, "how fast is the grader?", ["detector speed laptop"])
        self.assertEqual(out["step"], "fast")
        self.assertIn("Wide cast (--fast, 0 subagents", text)
        run = wide.runs_dir() / out["run"]
        self.assertTrue((run / "result.json").exists())

    def test_shelf_lead_and_recency_sort_and_best_section(self):
        with tempfile.TemporaryDirectory() as td:
            t = os.path.realpath(td)
            r = os.path.join(t, "work")
            # Create unmatched docs in a thread; REPORT.md should sort ahead of misc_old.md & misc_new.md
            old_misc = write(r, "big/misc_old.md", "# Old Misc\nUnrelated alpha filler.\n")
            new_misc = write(r, "big/misc_new.md", "# New Misc\nUnrelated beta filler.\n")
            rep = write(r, "big/REPORT.md", "# Report\nSummary overview without query words.\n")
            os.utime(old_misc, (1000, 1000))
            os.utime(rep, (2000, 2000))
            os.utime(new_misc, (3000, 3000))
            # Multi-section doc where wording 2 has a much better BM25 match than wording 1
            multi = write(r, "big/multi.md",
                          "# Intro\nMentions commonword once.\n\n"
                          "## Rare Target\nRareterm rareterm rareterm exact hit.\n")
            cfgp = os.path.join(t, "config.json")
            Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite"), "usage_log": False}))
            old_cfg, old_home = core.CFG, core.HOME
            core.HOME = t
            core.reload(cfgp)
            try:
                c, _ = core.connect()
                try:
                    core.build(c, verbose=False)
                    core.load_docs(c)
                    sec = wide._best_section(c, multi, ["commonword", "rareterm"])
                    self.assertIsNotNone(sec)
                    self.assertEqual(sec[1], "Rare Target")

                    out, _ = quiet(wide.start, c, "check big", ["commonword"])
                    run = wide.runs_dir() / out["run"]
                    (run / "picks-1-map.json").write_text(json.dumps(
                        {"facets": ["x"], "threads": [wide.tilde(os.path.join(r, "big"))], "wordings": []}))
                    quiet(wide.advance, c, str(run))
                    shelf_lines = [ln for ln in (run / "shelf.txt").read_text().splitlines() if ln.startswith("d")]
                    paths = [ln.split(" | ")[1] for ln in shelf_lines]
                    self.assertEqual(paths[0], "multi.md")
                    self.assertEqual(paths[1], "REPORT.md")
                    self.assertEqual(paths[2], "misc_new.md")
                    self.assertEqual(paths[3], "misc_old.md")
                finally:
                    c.close()
            finally:
                core.CFG, core.HOME = old_cfg, old_home

    def test_fast_surfaces_explicitly_linked_non_lead_doc(self):
        with tempfile.TemporaryDirectory() as td:
            t = os.path.realpath(td)
            r = os.path.join(t, "work")
            seed_u = os.path.join(r, "seed_u")
            nb_u = os.path.join(r, "nb_u")
            both_u = os.path.join(r, "both_u")
            bc_u = os.path.join(r, "bc_u")
            nb_brief = write(nb_u, "BRIEF.md", "# Nb Brief\nunique non-lead memo\n")
            nb_readme = write(nb_u, "README.md", "# Nb Readme\noverview text\n")
            both_brief = write(both_u, "BRIEF.md", "# Both Brief\nlinked memo inside seed unit\n")
            both_readme = write(both_u, "README.md", "# Both Readme\nzeppelin anchor\n")
            bc_brief = write(bc_u, "BRIEF.md", "# BC Brief\nshould be ignored\n")
            write(seed_u, "README.md",
                  f"# Seed\nzeppelin anchor\n"
                  f"[nb]({nb_brief})\n"
                  f"[both]({both_brief})\n"
                  f"[bc]({bc_brief})\n")
            map_p = os.path.join(t, "map.json")
            nodes = {}
            for u, flag in ((seed_u, None), (nb_u, None), (both_u, None), (bc_u, "broadcaster")):
                nodes[u] = {"label": os.path.basename(u),
                            "metadata": {"kind": "repo", "top": u, "role": "unit", "flag": flag, "docs": 1}}
            edges = [
                {"source": seed_u, "target": nb_u, "relation": "references", "directed": True,
                 "metadata": {"level": "top", "weight": 1.0, "docs": 1, "links": 1}},
                {"source": seed_u, "target": both_u, "relation": "references", "directed": True,
                 "metadata": {"level": "top", "weight": 1.0, "docs": 1, "links": 1}},
                {"source": seed_u, "target": bc_u, "relation": "references", "directed": True,
                 "metadata": {"level": "top", "weight": 1.0, "docs": 1, "links": 1}},
            ]
            Path(map_p).write_text(json.dumps({"graph": {"metadata": {"broadcasters": [bc_u]},
                                                         "nodes": nodes, "edges": edges}}))
            cfgp = os.path.join(t, "config.json")
            Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite"),
                                              "map_graph": map_p, "usage_log": False}))
            old_cfg, old_home = core.CFG, core.HOME
            core.HOME = t
            core.reload(cfgp)
            try:
                c, _ = core.connect()
                try:
                    core.build(c, verbose=False)
                    out, _ = quiet(wide.fast, c, "check zeppelin", ["zeppelin anchor"])
                    got = {p for p, _ in out["returned"]}
                    self.assertIn(wide.tilde(nb_brief), got)
                    self.assertIn(wide.tilde(nb_readme), got)
                    self.assertIn(wide.tilde(both_brief), got)
                    self.assertNotIn(wide.tilde(both_readme), got)
                    self.assertNotIn(wide.tilde(bc_brief), got)
                finally:
                    c.close()
            finally:
                core.CFG, core.HOME = old_cfg, old_home

    def test_bad_run(self):
        with self.assertRaises(SystemExit):
            wide.advance(self.c, "no-such-run")


if __name__ == "__main__":
    unittest.main()
