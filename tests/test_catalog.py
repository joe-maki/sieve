"""Behavioral acceptance tests for sieve.catalog (C2 catalog + early-cite nuance warnings)."""
import argparse
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from sieve import catalog, cli, core, records as RC  # noqa: E402


class TestCatalog(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._orig_cfg = core.CFG
        self._orig_env_cfg = os.environ.get("SIEVE_CONFIG")
        self._orig_env_idx = os.environ.get("SIEVE_INDEX")
        self.cfg_path = self.root / "config.json"
        self.idx_path = self.root / "index.sqlite"
        self.docs = self.root / "docs"
        self.docs.mkdir()
        self.cfg_path.write_text(
            f'{{"roots": ["{self.docs}"], "index": "{self.idx_path}", "records_graphs": [], "skip": []}}\n',
            encoding="utf-8",
        )
        os.environ["SIEVE_INDEX"] = str(self.idx_path)
        core.CFG = core.Config(self.cfg_path)
        self.c, _ = core.connect()

    def tearDown(self):
        self.c.close()
        core.CFG = self._orig_cfg
        if self._orig_env_cfg is None:
            os.environ.pop("SIEVE_CONFIG", None)
        else:
            os.environ["SIEVE_CONFIG"] = self._orig_env_cfg
        if self._orig_env_idx is None:
            os.environ.pop("SIEVE_INDEX", None)
        else:
            os.environ["SIEVE_INDEX"] = self._orig_env_idx
        self._tmp.cleanup()

    def _make_long_eval(self, name="cache-eval-2026.md"):
        p = self.docs / name
        lines = [
            "# Cache Eviction Evaluation",
            "",
            "## Initial Recommendation",
            "",
            "Switch production cache from LRU to LFU with 24h TTL because synthetic hit rate rose 18%.",
            "",
        ]
        for i in range(220):
            lines.append(f"Baseline observation row {i}: partition latency remained stable at 12.{i % 9} ms.")
        lines += [
            "",
            "## Revised Conclusion",
            "",
            "Mixed write replay reversed LFU: p99 regressed +38 ms, so retain LRU with 6h TTL.",
            "",
        ]
        p.write_text("\n".join(lines), encoding="utf-8")
        return p

    def test_find_emits_c2_catalog_by_default_and_snippets_opt_in(self):
        self._make_long_eval()
        core.build(self.c, full=True)

        a_def = argparse.Namespace(
            queries=["cache eviction LFU LRU"], within="", since=None,
            all_terms=False, n=5, recent=False, no_semantic=True, snippets=False,
        )
        buf_def = io.StringIO()
        with contextlib.redirect_stdout(buf_def):
            cli.cmd_find(self.c, a_def)
        out_def = buf_def.getvalue()

        # Default C2 catalog prints structural census + nuance headings, suppresses body snippets
        self.assertIn("census: role=evaluation", out_def)
        self.assertIn("matches span L", out_def)
        self.assertIn("nuance-sections: Revised Conclusion", out_def)
        self.assertNotIn("synthetic hit rate rose 18%", out_def)

        # Opt-in --snippets restores inline text snippet
        a_snip = argparse.Namespace(**{**vars(a_def), "snippets": True})
        buf_snip = io.StringIO()
        with contextlib.redirect_stdout(buf_snip):
            cli.cmd_find(self.c, a_snip)
        out_snip = buf_snip.getvalue()
        self.assertIn("census: role=evaluation", out_snip)
        self.assertIn("synthetic hit rate rose 18", out_snip)

    def test_correspondence_date_span_and_email_boilerplate_stripping(self):
        multi = self.docs / "2024-03-26_rate_inquiry_thread.md"
        parts = []
        for idx, dt in enumerate(["Tue, 26 Mar 2024 10:15:32 -0700", "Thu, 04 Apr 2024 09:02:55 -0700", "Thu, 23 May 2024 11:15:38 -0700"], 1):
            parts.append(
                f"From: sender{idx}@example.com\n"
                f"To: receiver@example.com\n"
                f"Date: {dt}\n"
                f"Subject: Rate negotiation\n\n"
                f"Follow-up note {idx}. Call (503) 555-1212.\n"
                f"123 Wellness Way, Portland, OR 97201\n"
            )
        multi.write_text("\n---\n".join(parts), encoding="utf-8")

        single = self.docs / "2024-03-26_single_email.md"
        single.write_text(
            "From: a@example.com\nDate: Tue, 26 Mar 2024 10:15:32 -0700\nSubject: Hello\n\nShort reply 90837.\n",
            encoding="utf-8",
        )
        core.build(self.c, full=True)
        cen_map = catalog.load_census(self.c, [str(multi), str(single)])
        self.assertEqual(cen_map[str(multi)]["date_span"], "2024-03-26..2024-05-23")
        self.assertEqual(cen_map[str(single)]["date_span"], "")
        cleaned = catalog.clean_distinctive_numbers(multi.read_text(encoding="utf-8"))
        self.assertNotIn("555", cleaned)
        self.assertNotIn("1212", cleaned)
        self.assertNotIn("97201", cleaned)

    def test_non_text_file_census_fallback(self):
        fake_pdf = self.docs / "report.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4\n\x00\xff\xfe binary bytes")
        self.c.execute(
            "insert into docs(path, mtime, size, sha) values (?, 0, 20, 'x')",
            (str(fake_pdf),),
        )
        did = self.c.execute("select id from docs where path=?", (str(fake_pdf),)).fetchone()[0]
        self.c.execute(
            "insert into secs(doc, crumb, title, line) values (?, '', 'Caveats & Limits', 5)",
            (did,),
        )
        sid = self.c.execute("select id from secs where doc=?", (did,)).fetchone()[0]
        self.c.execute(
            "insert into fts(rowid, path, crumb, title, body) values (?, ?, '', 'Caveats & Limits', 'Error rate 19.4% on DEC-013.')",
            (sid, str(fake_pdf)),
        )
        self.c.commit()
        cen = catalog.compute_file_census(self.c, str(fake_pdf))
        self.assertEqual(cen["total_sections"], 1)
        self.assertEqual(cen["formal_ids"], 1)
        self.assertTrue(cen["nuance_sections"])

    def test_recorded_block_early_cite_nuance_warning_pair(self):
        long_p = self._make_long_eval("policy-long.md")
        short_p = self.docs / "short.md"
        short_p.write_text("# Short\n\n## Decision\n\nKeep X.\n", encoding="utf-8")

        def _rec(rid, p, lines):
            return RC.Rec({
                "record": rid,
                "kind": "decision",
                "headline": f"Headline for {rid}",
                "status": "current",
                "checks": [],
                "text": f"cache eviction policy decision {rid}",
            }), str(p), lines

        r_early, p_e, l_e = _rec("DEC-101", long_p, "1-6")
        r_early.cites = [(p_e, l_e)]
        r_late, p_l, l_l = _rec("DEC-102", long_p, "225-232")
        r_late.cites = [(p_l, l_l)]
        r_short, p_s, l_s = _rec("DEC-103", short_p, "1-4")
        r_short.cites = [(p_s, l_s)]

        rs = RC.Records({"DEC-101": r_early, "DEC-102": r_late, "DEC-103": r_short}, [])
        out = "\n".join(RC.block(rs, ["cache eviction policy decision"], [p_e]))

        # Must-fire: early cite on long doc with late Revised Conclusion (headline kept ON!)
        self.assertIn("Headline for DEC-101", out)
        self.assertIn("⚑ early cite (L1-6 of", out)
        self.assertIn("Revised Conclusion", out)
        # Must-stay-silent: late cite covering nuance & short doc emit no early-cite warning
        dec102_line = next(ln for ln in out.splitlines() if "policy-long.md:225-232" in ln)
        dec103_line = next(ln for ln in out.splitlines() if "short.md:1-4" in ln)
        self.assertNotIn("⚑ early cite", dec102_line)
        self.assertNotIn("⚑ early cite", dec103_line)


if __name__ == "__main__":
    unittest.main()
