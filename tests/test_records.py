"""records: another tool's record graph (scribe's export) shown by find as a RECORDED block and as hit tags, and the
keeper's own folders left out of the index. Run: python3 -m unittest discover tests"""
import argparse, contextlib, io, json, os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, records as RC  # noqa: E402


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


class Records(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.t = os.path.realpath(cls.tmp.name)
        cls.report = write(t, "work/exp-a/REPORT.md", "# Speed result\nThe detector grades 120 paragraphs per second "
                                                     "on the laptop.\n")
        cls.other = write(t, "work/exp-b/REPORT.md", "# Unrelated\nOnly about the weather.\n")
        ks = os.path.join(t, "keeper")
        write(ks, "records/r.md", "## F-001 · speed on the laptop\nlaptop speed paragraphs per second\n")
        write(ks, "pages/chains/CH-001.md", "# CH-001 laptop speed paragraphs\n")
        write(ks, "README.md", "# keeper workspace\n")
        rf = os.path.join(ks, "records", "r.md")
        node = lambda rid, kind, head, text, **m: (f"{rf}#{rid}", {"label": rid, "metadata": dict(
            record=rid, kind=kind, headline=head, text=text, path=rf, line=1, status=m.pop("status", None), **m)})
        nodes = dict([
            node("F-001", "finding", "The detector grades 120 paragraphs per second on the laptop",
                 "statement: grades 120 paragraphs per second on the laptop", status="current", checks=[]),
            node("FL-001", "flag", "The speed number has no data file", "speed number laptop no data file",
                 status="open", checks=["cite-drifted"]),
            node("CH-001", "chain", "How fast is the detector?", "how fast is the detector speed laptop",
                 status="active", checks=[], page=os.path.join(ks, "pages", "chains", "CH-001.md"),
                 members=["F-001", "FL-001"]),
            node("F-002", "finding", "Weather is unrelated", "rain and sun", status="current", checks=[]),
        ])
        edges = [{"source": f"{rf}#F-001", "target": cls.report, "relation": "cites", "metadata": {"lines": "2"}},
                 {"source": f"{rf}#FL-001", "target": cls.report, "relation": "cites", "metadata": {"lines": "2"}}]
        cls.export = write(t, "cache/graph.json", json.dumps({"_": "sieve:generated", "graph": {
            "metadata": {"written": "2026-12-14T23:00:00", "owned": [os.path.join(ks, "records"),
                                                                     os.path.join(ks, "pages")]},
            "nodes": nodes, "edges": edges}}))
        write(t, "cache/cases.json", json.dumps({"_": "sieve:generated", "records": {"F-001": [["case-1", "overstated", "new", 2]]},
                                                 "paths": {cls.other: [["case-2", "stale", "new", 1]]}}))
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [os.path.join(t, "work"), ks], "index": os.path.join(t, "i.sqlite"),
                                          "records_graphs": [cls.export]}))
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        cls.c.close()
        core.reload()
        cls.tmp.cleanup()

    def find(self, *queries):
        a = argparse.Namespace(queries=list(queries), within="", since=None, all_terms=False, n=5, recent=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.cmd_find(self.c, a)
        return buf.getvalue()

    def test_keeper_folders_not_indexed(self):
        ps = {p for (p,) in self.c.execute("select path from docs")}
        self.assertFalse([p for p in ps if "/keeper/records/" in p or "/keeper/pages/" in p])
        self.assertIn(os.path.join(self.t, "keeper", "README.md"), ps)       # the workspace itself stays a document

    def test_block_and_tags(self):
        out = self.find("detector speed laptop", "paragraphs per second")
        head = out.split("newest of the top 30")[0]
        self.assertIn("RECORDED", head)
        self.assertIn("page CH-001", head)                    # the page gathering the matches leads
        self.assertIn("F-001 · The detector grades", head)
        self.assertNotIn("F-002", head)                       # no match, cites nothing returned
        self.assertIn("recorded: F-001 ✓ (⚠ case-1 overstated open) · FL-001 ⚑ cite-drifted", out)   # the tag on the cited result

    def test_usage_row_names_the_records_shown(self):
        a = argparse.Namespace(queries=["detector speed laptop", "paragraphs per second"], within="", since=None,
                               all_terms=False, n=5, recent=False)
        with contextlib.redirect_stdout(io.StringIO()):
            info = cli.cmd_find(self.c, a)
        h = info["hints"]
        self.assertEqual(h["recorded_ids"][:2], ["CH-001", "F-001"])      # the page leads, then its record
        self.assertNotIn("F-002", h["recorded_ids"])
        self.assertEqual(h["recorded"], len(h["recorded_ids"]))         # a count of records, not of block lines
        self.assertIn("FL-001", h["tagged_ids"])                          # shown in a hit tag, not in the block

    def test_open_cases_marked(self):
        out = self.find("detector speed laptop", "paragraphs per second")
        head = out.split("newest of the top 30")[0]
        self.assertIn("F-001 · The detector grades", head)
        self.assertIn("✓ (⚠ case-1 overstated open)", head)       # a suspected error is pending on the record
        self.assertIn("scribe clue ID", head)                 # the footer says how to file one
        rs = RC.load([self.export])
        self.assertIn("case-2 stale open on this document", RC.tag(rs, self.other))

    def test_page_needs_its_own_match(self):
        out = self.find("paragraphs per second")              # F-001 matches; CH-001's own text does not
        head = out.split("newest of the top 30")[0]
        self.assertIn("F-001 · The detector grades", head)
        self.assertNotIn("page CH-001", head)

    def test_no_block_off_topic(self):
        self.assertNotIn("RECORDED", self.find("volcano eruption"))

    def test_match_needs_most_terms(self):
        rs = RC.load([self.export])
        self.assertIn("F-001", rs.match(["paragraphs per second laptop"]))
        self.assertNotIn("F-001", rs.match(["laptop volcano eruption magma"]))   # 1 of 4 terms is not a match

    def test_match_idf_prefers_rare_terms(self):
        rs = RC.load([self.export])
        # "study"/"report"/"results" are stripped from flat matching; rare token "laptop" carries the weight
        self.assertIn("F-001", rs.match(["laptop study report results"]))

    def test_match_grouped_dedupes_per_group(self):
        rs = RC.load([self.export])
        self.assertIn("F-001", rs.match(["(detector|classifier|model) (speed|throughput|laptop)"]))
        # F-001 matches both synonyms in group 1, none in group 2 -> must NOT satisfy 2-group match
        self.assertNotIn("F-001", rs.match(["(detector|grades) (volcano|magma)"]))
        out = self.find("(detector|classifier|model) (speed|throughput|laptop)")
        head = out.split("newest of the top 30")[0]
        self.assertIn("RECORDED", head)
        self.assertIn("F-001 · The detector grades", head)

    def test_default_only_under_the_users_config(self):
        saved = core.CFG.data.pop("records_graphs")
        try:
            self.assertEqual(RC.paths(), [])                  # a test config that sets nothing sees no records
        finally:
            core.CFG.data["records_graphs"] = saved


if __name__ == "__main__":
    unittest.main()
