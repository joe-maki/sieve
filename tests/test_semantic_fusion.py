"""Targeted tests for semantic fusion, stale/data/rare-ID preservation, id_links pruning,
Contract B (pdf sub-toggle), wide._docs_under single-file notes, and non-compounding PPR boost.
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import core, map_hint as MH, office, semantic as SEM, wide  # noqa: E402


def _write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


def _write_minimal_docx(path, text):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:t>' + text + '</w:t></w:r></w:p></w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", doc_xml)
    return str(p)


class SemanticFusionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self.root = os.path.join(self.t, "work")
        self.approved = _write(
            self.root,
            "policy/v2.md",
            "---\nstatus: approved\n---\n# Retention Policy v2\nRetention policy window is 90 days for logs.\n",
        )
        self.deprecated = _write(
            self.root,
            "policy/v1.md",
            "---\nstatus: deprecated\n---\n# Retention Policy v1\nRetention policy window is 30 days for logs.\n",
        )
        self.other = _write(
            self.root,
            "notes/other.md",
            "# Other Memo\nUnrelated topic about gardening and compost.\n",
        )
        self.data_rare = _write(
            self.root,
            "data/ledger.json",
            '{"record": "OPP-2026-61421", "note": "retention policy backup"}\n',
        )
        self.data_plain = _write(
            self.root,
            "data/plain.json",
            '{"note": "retention policy window logs retention policy"}\n',
        )
        self.cfgp = os.path.join(self.t, "config.json")
        Path(self.cfgp).write_text(json.dumps({
            "roots": [self.root],
            "index": os.path.join(self.t, "i.sqlite"),
            "semantic": {"enabled": True, "alpha": 0.35},
        }))
        self._cfg, self._home = core.CFG, core.HOME
        core.HOME = self.t
        core.reload(self.cfgp)
        self.c, _ = core.connect()
        core.build(self.c, verbose=False)
        core.load_docs(self.c)

    def tearDown(self):
        self.c.close()
        core.CFG, core.HOME = self._cfg, self._home
        self.tmp.cleanup()

    def test_defaults_expose_min_cos_and_alpha(self):
        self.assertEqual(SEM.DEFAULTS["min_cos"], 0.25)
        self.assertEqual(SEM.DEFAULTS["alpha"], 0.35)
        cfg = SEM.config()
        self.assertEqual(cfg["min_cos"], 0.25)
        self.assertEqual(cfg["alpha"], 0.35)

    def test_5a_approved_outranks_deprecated_under_semantic_fusion(self):
        # Deprecated v1 is #1 dense and #2 lex; Approved v2 is #1 lex and #5 dense.
        # Post-fusion stale_mult (0.55) must keep Approved v2 above Deprecated v1.
        d_list = [
            (self.deprecated, 1.0 / 21, 0.85),
            (self.other, 1.0 / 22, 0.60),
            ("/nonexistent/a.md", 1.0 / 23, 0.50),
            ("/nonexistent/b.md", 1.0 / 24, 0.45),
            (self.approved, 1.0 / 25, 0.40),
        ]
        # Force Approved lex rank #1, Deprecated lex rank #2 by mocking _rank_raw.
        def fake_rank_raw(c, query, within="", since=None, all_terms=False):
            return ([
                (self.approved, 100.0, 1, 1, [(0, "", "v2", 1)]),
                (self.deprecated, 90.0, 1, 2, [(0, "", "v1", 1)]),
            ], False, "retention")

        with mock.patch.object(core, "_rank_raw", side_effect=fake_rank_raw), \
                mock.patch.object(SEM, "is_active", return_value=True), \
                mock.patch.object(SEM, "rank_queries", return_value=d_list):
            ranked, _ = core.rank_many(self.c, ["retention policy"], semantic=True)
        paths = [r[0] for r in ranked]
        self.assertIn(self.approved, paths)
        self.assertIn(self.deprecated, paths)
        self.assertLess(paths.index(self.approved), paths.index(self.deprecated))
        sc_app = next(r[4] for r in ranked if r[0] == self.approved)
        sc_dep = next(r[4] for r in ranked if r[0] == self.deprecated)
        self.assertGreater(sc_app, sc_dep)
        # Verify exact post-fusion formula: (lex + alpha*dense) * stale_mult
        expected_app = (1.0 / 21) + 0.35 * (1.0 / 25)
        expected_dep = ((1.0 / 22) + 0.35 * (1.0 / 21)) * 0.55
        self.assertAlmostEqual(sc_app, expected_app, places=6)
        self.assertAlmostEqual(sc_dep, expected_dep, places=6)

    def test_rare_bonus_preserved_and_data_demote_post_fusion(self):
        # Data file with rare structured ID bypasses DATA_DEMOTE and keeps rare_bonus after fusion.
        # Plain data file without rare ID is demoted by DATA_DEMOTE post-fusion.
        d_list = [
            (self.data_plain, 1.0 / 21, 0.80),
            (self.approved, 1.0 / 22, 0.70),
        ]
        with mock.patch.object(SEM, "is_active", return_value=True), \
                mock.patch.object(SEM, "rank_queries", return_value=d_list):
            ranked, _ = core.rank_many(self.c, ["OPP-2026-61421 retention policy"], semantic=True)
        by_path = {r[0]: r[4] for r in ranked}
        self.assertIn(self.data_rare, by_path)
        self.assertIn(self.approved, by_path)
        self.assertIn(self.data_plain, by_path)
        # rare data file got rare_bonus + un-demoted lex score
        self.assertGreater(by_path[self.data_rare], by_path[self.data_plain])
        # Approved prose beats plain data file once DATA_DEMOTE applies post-fusion
        self.assertGreater(by_path[self.approved], by_path[self.data_plain])

    def test_5b_zero_lexical_structured_token_suppresses_dense_only(self):
        with mock.patch.object(SEM, "is_active", return_value=True), \
                mock.patch.object(SEM, "rank_queries", return_value=[(self.other, 1.0 / 21, 0.90)]) as mr:
            for q in (
                ["COMPLETELY_ABSENT_TOKEN_99999"],
                ["OPP-2099-99999"],
                ['"absent exact phrase"'],
                ["-absentterm"],
            ):
                ranked, _ = core.rank_many(self.c, q, semantic=True)
                self.assertEqual(ranked, [], f"expected empty for {q}")
            mr.assert_not_called()

        # Zero-lexical prose query DOES allow dense-only hit when max_cos >= min_cos
        with mock.patch.object(SEM, "is_active", return_value=True), \
                mock.patch.object(SEM, "rank_queries", return_value=[(self.other, 1.0 / 21, 0.40)]):
            ranked, _ = core.rank_many(self.c, ["zxqvabsentprose"], semantic=True)
            self.assertEqual([r[0] for r in ranked], [self.other])

        # Dense-only hit below min_cos (0.25) is filtered out
        with mock.patch.object(SEM, "is_active", return_value=True), \
                mock.patch.object(SEM, "rank_queries", return_value=[(self.other, 1.0 / 21, 0.15)]):
            ranked, _ = core.rank_many(self.c, ["zxqvabsentprose"], semantic=True)
            self.assertEqual(ranked, [])

    def test_rank_inproc_skips_oov_zero_norm_and_filters_min_cos(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy not installed")
        npy_p, meta_p = SEM.sidecar_paths()
        vecs = np.array([[1.0, 0.0], [0.1, 0.995]], dtype=np.float16)
        np.save(npy_p, vecs)
        meta_p.write_text(json.dumps({
            "version": 1,
            "model": "fake",
            "dim": 2,
            "docs": [
                [1, self.approved, "sha1", 100.0],
                [2, self.other, "sha2", 100.0],
            ],
        }))
        SEM._MEM_CACHE.clear()

        class FakeModel:
            @classmethod
            def from_pretrained(cls, _m):
                return cls()

            def encode(self, texts):
                rows = []
                for t in texts:
                    if "oov" in t:
                        rows.append([0.0, 0.0])
                    else:
                        rows.append([1.0, 0.0])
                return np.array(rows, dtype=np.float32)

        fake_m2v = types.SimpleNamespace(StaticModel=FakeModel)
        with mock.patch.dict(sys.modules, {"model2vec": fake_m2v}):
            # All-OOV returns []
            res_oov = SEM._rank_inproc(["oov"], npy_p, meta_p, "fake", min_cos=0.25)
            self.assertEqual(res_oov, [])

            # Mixed OOV + valid query: skips OOV, filters doc with cos=0.10 < 0.25, keeps approved (cos=1.0)
            res_mix = SEM._rank_inproc(["oov", "retention"], npy_p, meta_p, "fake", min_cos=0.25)
            self.assertEqual(len(res_mix), 1)
            self.assertEqual(res_mix[0][0], self.approved)
            self.assertGreaterEqual(res_mix[0][2], 0.99)

    def test_incremental_semantic_build_on_refresh_and_build(self):
        with mock.patch.object(SEM, "is_active", return_value=True), \
                mock.patch.object(SEM, "build") as mb:
            # No changes -> no rebuild
            core.refresh(self.c, True)
            mb.assert_not_called()

            # Add new file -> refresh triggers incremental quiet build
            _write(self.root, "notes/new.md", "# New Note\nBrand new document content.\n")
            core.refresh(self.c, True)
            mb.assert_called_once_with(self.c, full=False, quiet=True)

            # Error inside SEM.build does not break refresh
            mb.reset_mock()
            mb.side_effect = RuntimeError("sidecar boom")
            _write(self.root, "notes/new2.md", "# New Note 2\nAnother document.\n")
            core.refresh(self.c, True)
            mb.assert_called_once_with(self.c, full=False, quiet=True)


    def test_model_cache_reuses_same_class_and_reloads_on_change(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy not installed")
        npy_p, meta_p = SEM.sidecar_paths()
        np.save(npy_p, np.array([[1.0, 0.0]], dtype=np.float16))
        meta_p.write_text(json.dumps({
            "version": 1, "model": "fake", "dim": 2,
            "docs": [[1, self.approved, "sha1", 100.0]],
        }))
        SEM._MEM_CACHE.clear()
        SEM._MODEL_CACHE.clear()
        calls_a, calls_b = [], []

        class FakeModelA:
            @classmethod
            def from_pretrained(cls, _m):
                calls_a.append(_m)
                return cls()

            def encode(self, texts):
                return np.array([[1.0, 0.0] for _ in texts], dtype=np.float32)

        class FakeModelB:
            @classmethod
            def from_pretrained(cls, _m):
                calls_b.append(_m)
                return cls()

            def encode(self, texts):
                return np.array([[1.0, 0.0] for _ in texts], dtype=np.float32)

        with mock.patch.dict(sys.modules, {"model2vec": types.SimpleNamespace(StaticModel=FakeModelA)}):
            SEM._rank_inproc(["retention"], npy_p, meta_p, "fake", min_cos=0.25)
            SEM._rank_inproc(["policy"], npy_p, meta_p, "fake", min_cos=0.25)
        self.assertEqual(len(calls_a), 1)
        with mock.patch.dict(sys.modules, {"model2vec": types.SimpleNamespace(StaticModel=FakeModelB)}):
            SEM._rank_inproc(["retention"], npy_p, meta_p, "fake", min_cos=0.25)
        self.assertEqual(len(calls_b), 1)

    def test_build_embeds_txt_and_excludes_json(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy not installed")
        txt_p = _write(self.root, "notes/email.txt", "Quarterly update\nConfirmed rollout schedule for teams.\n")
        core.build(self.c, verbose=False)
        SEM._MODEL_CACHE.clear()

        class FakeModel:
            @classmethod
            def from_pretrained(cls, _m):
                return cls()

            def encode(self, texts):
                return np.array([[1.0, 0.0] for _ in texts], dtype=np.float32)

        with mock.patch.dict(sys.modules, {"model2vec": types.SimpleNamespace(StaticModel=FakeModel)}):
            res = SEM.build(self.c, full=True, quiet=True)
        _, meta_p = SEM.sidecar_paths()
        meta_paths = {rec[1] for rec in json.loads(meta_p.read_text())["docs"]}
        self.assertIn(txt_p, meta_paths)
        self.assertNotIn(self.data_plain, meta_paths)
        self.assertEqual(res["docs"], len(meta_paths))


class IdLinksPruningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self.root = os.path.join(self.t, "work")
        self.owner = _write(
            self.root,
            "policies/pol.md",
            "---\ndoc_id: POL-FIN-003\n---\n# Finance Policy\nRules for expenses.\n",
        )
        self.citer = _write(
            self.root,
            "memos/m1.md",
            "# Memo\nSee POL-FIN-003 and [owner](../policies/pol.md) or [other](../policies/other.md).\n",
        )
        self.other = _write(
            self.root,
            "policies/other.md",
            "# Other\nMarkdown link target.\n",
        )
        self.cfgp = os.path.join(self.t, "config.json")
        Path(self.cfgp).write_text(json.dumps({
            "roots": [self.root],
            "index": os.path.join(self.t, "i.sqlite"),
            "id_links": True,
        }))
        self._cfg, self._home = core.CFG, core.HOME
        core.HOME = self.t
        core.reload(self.cfgp)
        self.c, _ = core.connect()

    def tearDown(self):
        self.c.close()
        core.CFG, core.HOME = self._cfg, self._home
        self.tmp.cleanup()

    def test_id_links_pruned_on_doc_id_removal_and_disable(self):
        core.build(self.c, verbose=False)
        # Write a second citer that only cites by ID (no markdown link)
        id_only = _write(self.root, "memos/id_only.md", "# ID Only\nReferences POL-FIN-003 here.\n")
        core.build(self.c, verbose=False)

        id_rows = self.c.execute("select raw, origin from links where origin='id'").fetchall()
        self.assertTrue(id_rows)
        md_rows = self.c.execute("select target, origin from links where origin='md' and target=?", (self.other,)).fetchall()
        self.assertTrue(md_rows)

        # Remove doc_id from owner -> id link must be pruned on rebuild
        Path(self.owner).write_text("# Finance Policy\nRules for expenses (no id).\n", encoding="utf-8")
        os.utime(self.owner, (os.stat(self.owner).st_atime, os.stat(self.owner).st_mtime + 2))
        core.build(self.c, verbose=False)
        self.assertEqual(self.c.execute("select count(*) from links where origin='id'").fetchone()[0], 0)
        self.assertTrue(
            self.c.execute("select count(*) from links where origin='md' and target=?", (self.other,)).fetchone()[0] > 0
        )

        # Restore doc_id -> id link comes back; then disable id_links -> pruned even without full=True
        Path(self.owner).write_text("---\ndoc_id: POL-FIN-003\n---\n# Finance Policy\nRestored.\n", encoding="utf-8")
        os.utime(self.owner, (os.stat(self.owner).st_atime, os.stat(self.owner).st_mtime + 4))
        core.build(self.c, verbose=False)
        self.assertTrue(self.c.execute("select count(*) from links where origin='id'").fetchone()[0] > 0)
        self.assertEqual(
            self.c.execute("select val from index_meta where key='id_links_built'").fetchone()[0], "1"
        )

        core.CFG.data["id_links"] = False
        core.build(self.c, full=False, verbose=False)
        self.assertEqual(self.c.execute("select count(*) from links where origin='id'").fetchone()[0], 0)
        self.assertIsNone(self.c.execute("select val from index_meta where key='id_links_built'").fetchone())
        self.assertTrue(
            self.c.execute("select count(*) from links where origin='md' and target=?", (self.other,)).fetchone()[0] > 0
        )
        self.assertTrue(os.path.exists(id_only))

    def test_connect_migrates_legacy_links_table_without_origin(self):
        legacy_db = os.path.join(self.t, "legacy.sqlite")
        con = sqlite3.connect(legacy_db)
        con.execute("create table links(doc int, line int, raw text, target text, ctx text)")
        con.execute("insert into links values(1, 1, 'x', '/y', 'ctx')")
        con.commit()
        con.close()

        core.CFG.index = Path(legacy_db)
        c2, writable = core.connect()
        try:
            self.assertTrue(writable)
            cols = {r[1] for r in c2.execute("PRAGMA table_info(links)")}
            self.assertIn("origin", cols)
            val = c2.execute("select origin from links").fetchone()[0]
            self.assertEqual(val, "md")
        finally:
            c2.close()


class ContractBPdfToggleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self.root = os.path.join(self.t, "work")
        self.docx = _write_minimal_docx(os.path.join(self.root, "docs/spec.docx"), "Quarterly launch checklist")
        self.pdf = _write(self.root, "docs/report.pdf", "%PDF-1.4\nfake pdf content\n")
        self.cfgp = os.path.join(self.t, "config.json")
        Path(self.cfgp).write_text(json.dumps({
            "roots": [self.root],
            "index": os.path.join(self.t, "i.sqlite"),
            "office_pdf": True,
            "pdf": False,
        }))
        self._cfg, self._home = core.CFG, core.HOME
        core.HOME = self.t
        core.reload(self.cfgp)
        self.c, _ = core.connect()

    def tearDown(self):
        self.c.close()
        core.CFG, self.cfgp = self._cfg, None
        core.HOME = self._home
        self.tmp.cleanup()

    def test_defaults_pdf_true_and_ooxml_only_skips_pdf(self):
        self.assertIs(core.DEFAULTS["pdf"], True)
        orig_read = office.read_document

        def spy_read(p, ocr_cmd=None):
            if p.endswith(".pdf"):
                raise AssertionError("PDF must not be read when pdf=False")
            return orig_read(p, ocr_cmd=ocr_cmd)

        with mock.patch.object(office, "read_document", side_effect=spy_read):
            core.build(self.c, verbose=False)

        docs = {p for (p,) in self.c.execute("select path from docs")}
        skipped = {p for (p,) in self.c.execute("select path from skipped_files")}
        self.assertIn(self.docx, docs)
        self.assertNotIn(self.pdf, docs)
        self.assertIn(self.pdf, skipped)


class GraphHelperFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self.root = os.path.join(self.t, "work")
        self.single_note = _write(self.root, "standalone.md", "# Standalone\nA single-file note unit.\n")
        self.nested = _write(self.root, "proj/readme.md", "# Project\nInside a folder unit.\n")
        self.cfgp = os.path.join(self.t, "config.json")
        Path(self.cfgp).write_text(json.dumps({
            "roots": [self.root],
            "index": os.path.join(self.t, "i.sqlite"),
        }))
        self._cfg, self._home = core.CFG, core.HOME
        core.HOME = self.t
        core.reload(self.cfgp)
        self.c, _ = core.connect()
        core.build(self.c, verbose=False)
        core.load_docs(self.c)

    def tearDown(self):
        self.c.close()
        core.CFG, core.HOME = self._cfg, self._home
        self.tmp.cleanup()

    def test_wide_docs_under_includes_single_file_note(self):
        got_single = [p for p, _ in wide._docs_under(self.c, self.single_note)]
        self.assertEqual(got_single, [self.single_note])
        got_dir = [p for p, _ in wide._docs_under(self.c, os.path.join(self.root, "proj"))]
        self.assertEqual(got_dir, [self.nested])

    def test_ppr_expand_units_same_line_boost_non_compounding(self):
        # Two completely symmetric 2-node components:
        #   Component 1: s1 <-> a_multi (2 RECORDED edges in out[s1] + 1 in inn[a_multi])
        #   Component 2: s2 <-> b_one   (1 RECORDED edge)
        # Transition probabilities in both components are identical (w/w = 1.0), so gp(a_multi) == gp(b_one).
        # With seed_weights = {s1: 1.0, s2: 1.1}:
        #   - Base damped PPR ratio b_one / a_multi == 1.1
        #   - Old compounding bug: a_multi = 1.0 * 1.5^2 = 2.25 > b_one = 1.1 * 1.5 = 1.65 (WRONG)
        #   - Fixed non-compounding: b_one = 1.1 * 1.5 = 1.65 > a_multi = 1.0 * 1.5 = 1.50 (RIGHT)
        s1, s2 = "/u/s1", "/u/s2"
        a_multi, b_one = "/u/a_multi", "/u/b_one"
        nodes = {u: {"kind": "study", "top": u, "role": "unit"} for u in (s1, s2, a_multi, b_one)}
        out = {
            s1: [
                (a_multi, 0.5, frozenset(), True, {"provenance": "RECORDED"}),
                (a_multi, 0.5, frozenset({"imports"}), True, {"provenance": "RECORDED"}),
            ],
            s2: [(b_one, 1.0, frozenset(), True, {"provenance": "RECORDED"})],
        }
        inn = {
            a_multi: [
                (s1, 0.5, frozenset(), True, {"provenance": "RECORDED"}),
                (s1, 0.5, frozenset({"imports"}), True, {"provenance": "RECORDED"}),
            ],
            b_one: [(s2, 1.0, frozenset(), True, {"provenance": "RECORDED"})],
        }
        mg = MH.MapGraph(nodes, set(), out, inn, {s1: 1.0, s2: 1.0, a_multi: 1.0, b_one: 1.0})
        self.assertEqual(MH.ppr_expand_units(mg, {s1: 1.0, s2: 1.1}, k=2), [b_one, a_multi])

        # Also verify RECORDED (1.5x) does not stack with CODE_RELS (1.25x):
        # 1.5 * 1.25 = 1.875 > 1.1 * 1.5 = 1.65, so with mixed RECORDED + CODE_RELS edges b_one must still win.
        out[s1] = [
            (a_multi, 0.5, frozenset(), True, {"provenance": "RECORDED"}),
            (a_multi, 0.5, frozenset({"imports"}), True, {"provenance": "EXTRACTED"}),
        ]
        inn[a_multi] = [
            (s1, 0.5, frozenset(), True, {"provenance": "RECORDED"}),
            (s1, 0.5, frozenset({"imports"}), True, {"provenance": "EXTRACTED"}),
        ]
        mg_mix = MH.MapGraph(nodes, set(), out, inn, {s1: 1.0, s2: 1.0, a_multi: 1.0, b_one: 1.0})
        self.assertEqual(MH.ppr_expand_units(mg_mix, {s1: 1.0, s2: 1.1}, k=2), [b_one, a_multi])


if __name__ == "__main__":
    unittest.main()
