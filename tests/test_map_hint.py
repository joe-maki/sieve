"""Inline `LINKED UNITS` hints from scribe's JSON Graph Format `map.json`.

Run: SIEVE_CONFIG=/tmp/sieve_test_dummy.json python3 -m unittest discover -s tests -v
"""
import argparse, contextlib, io, json, os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, map_hint as MH  # noqa: E402


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


def make_node(nid, kind="study", top=None, role="unit", flag=None, last=None):
    return nid, {
        "label": os.path.basename(nid),
        "metadata": {
            "kind": kind,
            "top": top or nid,
            "role": role,
            "flag": flag,
            "last": last,
        },
    }


def make_edge(src, dst, relation="references", weight=1.0, directed=True, level="top",
              provenance="EXTRACTED", override=None):
    meta = {"level": level, "weight": weight, "provenance": provenance}
    if override is not None:
        meta["override"] = override
    return {"source": src, "target": dst, "relation": relation, "directed": directed, "metadata": meta}


class MapHintUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        MH._CACHE.clear()

    def tearDown(self):
        MH._CACHE.clear()
        self.tmp.cleanup()

    def write_map(self, data, name="map.json"):
        p = os.path.join(self.t, name)
        Path(p).write_text(data if isinstance(data, str) else json.dumps(data))
        return p

    def test_missing_or_corrupt_map_fails_open(self):
        missing = os.path.join(self.t, "nope.json")
        self.assertIsNone(MH.load(missing))
        self.assertEqual(MH.hint(["/a/1.md", "/a/2.md", "/a/3.md"], mp=missing), ([], []))

        bad_json = self.write_map("{not valid json", "bad.json")
        self.assertIsNone(MH.load(bad_json))
        self.assertEqual(MH.hint(["/a/1.md", "/a/2.md", "/a/3.md"], mp=bad_json), ([], []))

        wrong_shape = self.write_map({"graph": {"nodes": [], "edges": {}}}, "shape.json")
        self.assertIsNone(MH.load(wrong_shape))
        self.assertEqual(MH.hint(["/a/1.md", "/a/2.md", "/a/3.md"], mp=wrong_shape), ([], []))

    def test_concentration_gate_and_min_results(self):
        units = [os.path.join(self.t, f"u{i}") for i in range(6)]
        nodes = dict([make_node(u) for u in units])
        edges = [make_edge(units[0], units[5], weight=2.0)]
        mp = self.write_map({"graph": {"metadata": {}, "nodes": nodes, "edges": edges}})

        # fewer than min_results -> silent
        self.assertEqual(MH.hint([f"{units[0]}/a.md", f"{units[0]}/b.md"], mp=mp), ([], []))

        # spread evenly across 5 units -> top2_share = 2/5 = 0.40 < 0.50 -> silent
        spread = [f"{units[i]}/doc.md" for i in range(5)]
        self.assertEqual(MH.hint(spread, mp=mp), ([], []))

        # concentrated in 2 units -> top2_share = 4/6 = 0.67 >= 0.50 -> fires
        conc = [f"{units[0]}/a.md", f"{units[0]}/b.md", f"{units[0]}/c.md",
                f"{units[1]}/a.md", f"{units[2]}/a.md", f"{units[3]}/a.md"]
        lines, picked = MH.hint(conc, mp=mp)
        self.assertEqual(picked, [units[5]])
        self.assertTrue(lines[0].startswith("LINKED UNITS ("))
        self.assertIn("67%", lines[0])
        self.assertIn("scribe related --from", lines[0])
        self.assertIn("→", lines[1])

    def test_hub_norm_boosted_and_filters(self):
        r = self.t
        seed = os.path.join(r, "seed")
        in_top15 = os.path.join(r, "already-hit")
        specific_rec = os.path.join(r, "specific-rec")
        specific_code = os.path.join(r, "specific-code")
        big_hub = os.path.join(r, "big-hub")
        broadcaster = os.path.join(r, "broadcaster")
        hidden = os.path.join(r, "hidden")
        worktree = os.path.join(r, "worktree")
        spokes = [os.path.join(r, f"spoke-{i}") for i in range(30)]

        nodes = dict([
            make_node(seed, kind="study", last="2026-12-20T10:00:00"),
            make_node(f"{seed}/sub", kind="component", top=seed),
            make_node(in_top15, kind="study"),
            make_node(specific_rec, kind="study", last="2026-11-12T08:00:00"),
            make_node(specific_code, kind="tool", last="2026-12-01T09:00:00"),
            make_node(big_hub, kind="project"),
            make_node(broadcaster, kind="study", flag="broadcaster"),
            make_node(hidden, kind="study", role="hidden"),
            make_node(worktree, kind="worktree"),
        ] + [make_node(s, kind="study") for s in spokes])

        edges = [
            # specific RECORDED/override neighbour (incoming, weak hub degree)
            make_edge(specific_rec, seed, relation="references", weight=1.0,
                      provenance="RECORDED", override=["builds-on"]),
            # specific code neighbour (outgoing imports)
            make_edge(seed, specific_code, relation="imports,references", weight=1.0),
            # massive generic hub with higher raw weight than specific neighbours
            make_edge(seed, big_hub, relation="references", weight=2.0),
            # units that must be skipped
            make_edge(seed, in_top15, weight=50.0),
            make_edge(seed, broadcaster, weight=50.0),
            make_edge(seed, hidden, weight=50.0),
            make_edge(seed, worktree, weight=50.0),
            # unit-level edge must be ignored for top-level scoring
            make_edge(f"{seed}/sub", hidden, level="unit", weight=100.0),
        ] + [make_edge(big_hub, s, weight=2.0) for s in spokes]

        mp = self.write_map({"graph": {"metadata": {"broadcasters": [broadcaster]},
                                       "nodes": nodes, "edges": edges}})
        results = [
            f"{seed}/sub/a.md", f"{seed}/b.md", f"{seed}/c.md",
            f"{in_top15}/doc.md",
        ]
        lines, picked = MH.hint(results, k=3, mp=mp)
        self.assertEqual(picked, [specific_rec, specific_code, big_hub])
        for forbidden in (in_top15, broadcaster, hidden, worktree):
            self.assertNotIn(forbidden, picked)
        self.assertIn("←", lines[1])
        self.assertIn("builds-on", lines[1])
        self.assertIn("last 2026-11-12", lines[1])
        self.assertIn("→", lines[2])
        self.assertIn("imports", lines[2])
        self.assertIn("tool", lines[2])

    def test_default_only_under_user_config_and_disable(self):
        cfg_file = os.path.join(self.t, "other_cfg.json")
        Path(cfg_file).write_text(json.dumps({"roots": []}))
        saved_cfg = core.CFG
        try:
            core.reload(cfg_file)
            self.assertIsNone(MH.path())               # isolated test config sees no live map
            for off in ("", [], False):
                core.CFG.data["map_graph"] = off
                self.assertIsNone(MH.path())
            custom = os.path.join(self.t, "my_map.json")
            core.CFG.data["map_graph"] = custom
            self.assertEqual(MH.path(), custom)
        finally:
            core.CFG = saved_cfg


class MapHintCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.t = os.path.realpath(cls.tmp.name)
        r = os.path.join(t, "work")
        cls.s1 = write(r, "exp-a/doc1.md", "# Alpha\nwidget calibration latency budget\n")
        cls.s2 = write(r, "exp-a/doc2.md", "# Beta\nwidget calibration latency report\n")
        cls.s3 = write(r, "exp-a/doc3.md", "# Gamma\nwidget calibration latency summary\n")
        write(r, "exp-b/notes.md", "# Unrelated\nbananas and citrus\n")

        seed_dir = os.path.join(r, "exp-a")
        linked_dir = os.path.join(r, "exp-b")
        mp = os.path.join(t, "map.json")
        nodes = dict([
            make_node(seed_dir, kind="study", last="2026-12-20T00:00:00"),
            make_node(linked_dir, kind="study", last="2026-12-10T00:00:00"),
        ])
        edges = [make_edge(linked_dir, seed_dir, relation="references", weight=1.5,
                           provenance="RECORDED", override=["continues"])]
        Path(mp).write_text(json.dumps({"graph": {"metadata": {}, "nodes": nodes, "edges": edges}}))

        cls.cfgp = os.path.join(t, "config.json")
        Path(cls.cfgp).write_text(json.dumps({
            "roots": [r],
            "index": os.path.join(t, "i.sqlite"),
            "map_graph": mp,
        }))
        cls._home = core.HOME
        cls._cfg = core.CFG
        core.HOME = t
        MH._CACHE.clear()
        core.reload(cls.cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        core.load_docs(cls.c)

    @classmethod
    def tearDownClass(cls):
        MH._CACHE.clear()
        core.HOME = cls._home
        core.CFG = cls._cfg
        cls.c.close()
        cls.tmp.cleanup()

    def test_cmd_find_prints_linked_units_and_counts_hint(self):
        a = argparse.Namespace(queries=["widget calibration latency"], within="", since=None,
                               all_terms=False, n=5, recent=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            info = cli.cmd_find(self.c, a)
        out = buf.getvalue()
        self.assertIn("LINKED UNITS (top 3 concentrate in work/exp-a, 100%; 0 hits in top 3", out)
        self.assertIn("← work/exp-b  (study, last 2026-12-10, continues)", out)
        self.assertLess(out.index("LINKED UNITS"), out.index("Next steps for this result:"))
        self.assertEqual(info["hints"]["linked_units"], 1)


if __name__ == "__main__":
    unittest.main()
