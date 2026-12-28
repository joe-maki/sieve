"""Unit tests for the decoupled optional local semantic sidecar (`sieve.semantic`)."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import core, semantic as SEM  # noqa: E402


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


class SemanticSidecar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self.root = os.path.join(self.t, "work")
        self.d1 = write(self.root, "a/alpha.md", "# Alpha Guide\nCaching eviction latency timeout strategies.\n")
        self.d2 = write(self.root, "b/beta.md", "# Beta Notes\nCompletely different vocabulary about vegetables.\n")
        self.d3 = write(self.root, "c/data.json", '{"key": "alpha caching"}\n')
        self.cfgp = os.path.join(self.t, "config.json")
        Path(self.cfgp).write_text(json.dumps({
            "roots": [self.root], "index": os.path.join(self.t, "i.sqlite"), "usage_log": False
        }))
        self._cfg, self._home = core.CFG, core.HOME
        core.HOME = self.t
        core.reload(self.cfgp)
        self.c, _ = core.connect()
        core.build(self.c, verbose=False)

    def tearDown(self):
        self.c.close()
        core.CFG, core.HOME = self._cfg, self._home
        self.tmp.cleanup()

    def test_test_config_defaults_disabled(self):
        self.assertFalse(SEM.config()["enabled"])
        self.assertFalse(SEM.is_active())

    def test_graceful_fallback_when_sidecar_missing(self):
        core.CFG.data["semantic"] = {"enabled": True, "alpha": 0.35}
        self.assertFalse(SEM.is_active())
        self.assertEqual(SEM.rank_queries(["caching"]), [])
        ranked, _ = core.rank_many(self.c, ["caching"], semantic=True)
        self.assertTrue(any(r[0] == self.d1 for r in ranked))

    def test_rrf_fusion_and_semantic_only_hydration(self):
        core.CFG.data["semantic"] = {"enabled": True, "alpha": 0.35}
        # Pretend sidecar exists and returns beta (no lexical match for "caching") at rank 1
        with mock.patch.object(SEM, "is_active", return_value=True), \
                mock.patch.object(SEM, "rank_queries", return_value=[(self.d2, 1.0 / 21), (self.d1, 1.0 / 22)]):
            ranked, _ = core.rank_many(self.c, ["caching"], hydrate_top=5, semantic=True)
            paths = [r[0] for r in ranked]
            self.assertIn(self.d1, paths)
            self.assertIn(self.d2, paths)
            beta_row = next(r for r in ranked if r[0] == self.d2)
            # Semantic-only hit gets hydrated first section preview with n_hits=0
            self.assertEqual(beta_row[2], 0)
            self.assertTrue(beta_row[3] and "Beta Notes" in beta_row[3][0][1])

            # semantic=False completely skips sidecar
            lex_only, _ = core.rank_many(self.c, ["caching"], hydrate_top=5, semantic=False)
            self.assertNotIn(self.d2, [r[0] for r in lex_only])

    def test_toggle_on_off_persists_config(self):
        SEM.set_enabled(True, show=lambda *_: None)
        self.assertTrue(json.loads(Path(self.cfgp).read_text())["semantic"]["enabled"])
        SEM.set_enabled(False, show=lambda *_: None)
        self.assertFalse(json.loads(Path(self.cfgp).read_text())["semantic"]["enabled"])

    def test_doc_text_skips_data_extension_in_prose_check(self):
        core.load_docs(self.c)
        self.assertEqual(core.kind_of(self.d1), "doc")
        self.assertEqual(core.kind_of(self.d3), "data")
        did = self.c.execute("select id from docs where path=?", (self.d1,)).fetchone()[0]
        txt = SEM.doc_text(self.c, did, self.d1)
        self.assertIn("Alpha Guide", txt)
        self.assertIn("Caching eviction", txt)


if __name__ == "__main__":
    unittest.main()
