"""Behavioral acceptance tests for Fettle ports in sieve (quote check, scanner, state-aware doctor, flag pairs)."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, routes, scan, wide  # noqa: E402


def _write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


class WideQuoteCheckTests(unittest.TestCase):
    def test_shelf_and_bridge_quotes_verified_and_unverified_dropped(self):
        with tempfile.TemporaryDirectory() as td:
            t = os.path.realpath(td)
            r = os.path.join(t, "work")
            doc_a = _write(
                r,
                "alpha/REPORT.md",
                "# Alpha report\n\nBatching lifted throughput from 41.5 to 87.2 per second.\nSee beta/NOTES.md.\n",
            )
            _write(r, "beta/NOTES.md", "# Beta notes\n\nBeta handles retry jitter.\n")
            cfgp = _write(
                t,
                "config.json",
                json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite"), "usage_log": False}),
            )
            old_cfg, old_home = core.CFG, core.HOME
            core.HOME = t
            core.reload(cfgp)
            try:
                c, _ = core.connect()
                try:
                    core.build(c, verbose=False)
                    with contextlib.redirect_stdout(io.StringIO()):
                        st = wide.start(c, "throughput and retries", ["batching throughput"], deep=True)
                    run = wide.runs_dir() / st["run"]
                    (run / "picks-1-map.json").write_text(
                        json.dumps({"facets": ["speed"], "threads": [wide.tilde(os.path.join(r, "alpha"))], "wordings": ["batching throughput"]})
                    )
                    with contextlib.redirect_stdout(io.StringIO()):
                        wide.advance(c, str(run))
                    idx = json.loads((run / "shelf.idx.json").read_text())
                    d_alpha = next(k for k, v in idx.items() if v == doc_a)

                    # Valid quote on shelf + fabricated quote via quotes map.
                    (run / "picks-2-shelf.json").write_text(
                        json.dumps({
                            "docs": [{"id": d_alpha, "line": 3, "quote": "41.5 to 87.2 per second"}],
                            "quotes": {d_alpha: "this quote does not exist"},
                        })
                    )
                    with contextlib.redirect_stdout(io.StringIO()):
                        wide.advance(c, str(run))

                    # Valid bridge quote + fabricated bridge quote.
                    (run / "picks-3-bridges.json").write_text(
                        json.dumps({
                            "bridges": [
                                {"why": "ok", "doc": wide.tilde(doc_a), "line": 3, "quote": "lifted throughput"},
                                {"why": "bad", "doc": wide.tilde(doc_a), "line": 3, "quote": "completely invented line"},
                            ],
                            "wordings": ["retry jitter"],
                        })
                    )
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        out = wide.advance(c, str(run))
                    text = buf.getvalue()
                    rec = json.loads((run / "result.json").read_text())
                    self.assertEqual(out["quote_failures"], 1)
                    self.assertEqual(len(rec["quote_failures"]), 1)
                    self.assertIn("completely invented line", rec["quote_failures"][0]["quote"])
                    self.assertEqual(len(rec["verified_quotes"]), 2)
                    self.assertIn("dropped 1 unverified quote(s)", text)
                    self.assertEqual(len(rec["brief_shas"]), 3)
                finally:
                    c.close()
            finally:
                core.CFG, core.HOME = old_cfg, old_home

    def test_quotes_copied_from_what_the_subagent_saw(self):
        """The briefs ask for quotes; a copy of a marked-up extract or a passage header must verify."""
        self.assertIn('"quote"', wide.brief_shelf("/R", "q"))
        self.assertIn('"quote"', wide.brief_bridges("/R", "q"))
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            doc = _write(td, "r.html", "<p>The <b>batch</b> rate rose to 87.2 today</p>\n")
            (run / "shelf.idx.json").write_text(json.dumps({"d1": doc}))
            (run / "shelf.txt").write_text("d1 | r.html | 2026-12-01 | R\n     › Rates: …The «batch» rate rose to 87.2…\n")
            (run / "passages.txt").write_text(f"--- {wide.tilde(doc)}:1  [R]\nThe batch rate rose to 87.2 today\n")
            ok, bad = wide._verify_shelf_picks(run, {"docs": [{"id": "d1", "quote": "The «batch» rate rose"}]})
            self.assertEqual((len(ok), len(bad)), (1, 0))
            ok, bad = wide._verify_shelf_picks(run, {"docs": [{"id": "d1", "quote": "the rate fell to 12"}, "d1"]})
            self.assertEqual((len(ok), len(bad)), (0, 1))
            ref = f"{wide.tilde(doc)}:1"
            ok, bad = wide._verify_bridge_picks(run, {"bridges": [
                {"why": "w", "doc": ref, "quote": "batch rate rose to 87.2"},
                {"why": "w", "doc": ref, "quote": "an invented sentence"}, "a plain string"]})
            self.assertEqual((len(ok), len(bad)), (1, 1))

    def test_verify_quote_must_fire_and_must_stay_silent(self):
        with tempfile.TemporaryDirectory() as td:
            fp = _write(td, "note.md", "line 1\nexact phrase   here\nline 3\nline 4\nline 5\nline 6\nfar away\n")
            ok, why = wide.verify_quote(fp, "exact phrase here", line=2, window=1)
            self.assertTrue(ok, why)
            md = _write(td, "md.md", "after: **533 records in `x.md`**, 0 errors\n")
            self.assertTrue(wide.verify_quote(md, "533 records in x.md, 0 errors")[0])
            self.assertFalse(wide.verify_quote(md, "533 records in x.md, 2 errors")[0])
            bad, _ = wide.verify_quote(fp, "far away", line=2, window=1)
            self.assertFalse(bad)


class SensitiveScannerTests(unittest.TestCase):
    def test_scan_text_and_cli_must_fire_and_must_stay_silent(self):
        rules, allow = scan.rules_from_spec({
            "tokens": ["SECRET_CODENAME"],
            "patterns": [r"tok_[A-Za-z0-9]{6,}"],
            "allow": ["SECRET_CODENAME_PUBLIC"],
        })
        hits = scan.scan_text("ok line\nleak secret_codename and tok_abc1234\n", rules, allow, path="a.md")
        self.assertEqual(len(hits), 2)
        self.assertEqual({h.line for h in hits}, {2})

        clean = scan.scan_text("clean text only\nno forbidden words\n", rules, allow, path="b.md")
        self.assertEqual(clean, [])

        with tempfile.TemporaryDirectory() as td:
            bad_f = _write(td, "bad.txt", "contains SECRET_CODENAME\n")
            good_f = _write(td, "good.txt", "nothing sensitive\n")
            terms_f = _write(td, "terms.json", json.dumps({"tokens": ["SECRET_CODENAME"]}))
            old_cfg = core.CFG
            cfgp = _write(td, "cfg.json", json.dumps({"roots": [td], "index": os.path.join(td, "i.sqlite")}))
            core.reload(cfgp)
            try:
                buf_bad = io.StringIO()
                with contextlib.redirect_stdout(buf_bad):
                    rc_bad = cli.main(["scan", "--terms-file", terms_f, bad_f])
                self.assertEqual(rc_bad, 1)
                self.assertIn("sensitive.token", buf_bad.getvalue())

                buf_good = io.StringIO()
                with contextlib.redirect_stdout(buf_good):
                    rc_good = cli.main(["scan", "--terms-file", terms_f, good_f])
                self.assertEqual(rc_good, 0)
            finally:
                core.CFG = old_cfg

    def test_scan_staged_diff(self):
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["git", "init", "-q"], cwd=td, check=True)
            _write(td, "old.txt", "old clean text\n")
            subprocess.run(["git", "add", "old.txt"], cwd=td, check=True)
            rules, allow = scan.rules_from_spec({"tokens": ["FORBIDDEN_NAME"]})
            self.assertEqual(scan.scan_staged(td, rules, allow), [])

            _write(td, "new.txt", "line 1\nadded FORBIDDEN_NAME here\n")
            subprocess.run(["git", "add", "new.txt"], cwd=td, check=True)
            hits = scan.scan_staged(td, rules, allow)
            self.assertEqual(len(hits), 1)
            self.assertEqual((hits[0].path, hits[0].line), ("new.txt", 2))


class StateAwareDoctorTests(unittest.TestCase):
    def test_doctor_reports_healthy_and_detects_degraded_state(self):
        with tempfile.TemporaryDirectory() as td:
            t = os.path.realpath(td)
            r = os.path.join(t, "docs")
            _write(r, "a.md", "# A\nSee [b](./b.md).\n")
            _write(r, "b.md", "# B\nContent.\n")
            idx_path = os.path.join(t, "i.sqlite")
            cfgp = _write(t, "config.json", json.dumps({"roots": [r], "index": idx_path, "routes_store": os.path.join(t, "routes.jsonl")}))
            old_cfg, old_home = core.CFG, core.HOME
            core.HOME = t
            core.reload(cfgp)
            try:
                with mock.patch.dict(os.environ, {"HOME": t}), mock.patch.object(Path, "home", return_value=Path(t)):
                    c, _ = core.connect()
                    core.build(c, verbose=False)
                    c.close()

                    # Write a fresh cursor so routes stays clean.
                    cp = routes.cursor_path(routes.store_path())
                    cp.write_text(json.dumps({"files": {}, "ts": datetime.datetime.now().isoformat(timespec="seconds")}))

                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc = cli.main(["doctor"])
                    out = buf.getvalue()
                    self.assertEqual(rc, 0, out)
                    self.assertIn("sqlite: ok (2 docs", out)
                    self.assertIn("100.0% resolved", out)

                    # Now degrade state: stale routes cursor (>7d), broken links, and FTS mismatch.
                    old_ts = (datetime.datetime.now() - datetime.timedelta(days=12)).isoformat(timespec="seconds")
                    cp.write_text(json.dumps({"files": {}, "ts": old_ts}))
                    _write(r, "broken.md", "# Broken\nSee [m1](./miss1.md) [m2](./miss2.md) [m3](./miss3.md).\n")
                    c, _ = core.connect()
                    core.build(c, verbose=False)
                    c.execute("delete from fts where rowid = (select min(id) from secs)")
                    c.commit()
                    c.close()

                    buf2 = io.StringIO()
                    with contextlib.redirect_stdout(buf2):
                        rc2 = cli.main(["doctor"])
                    out2 = buf2.getvalue()
                    self.assertEqual(rc2, 1, out2)
                    self.assertIn("⚑ sqlite:", out2)
                    self.assertIn("⚑ links:", out2)
                    self.assertIn("⚑ routes:", out2)
            finally:
                core.CFG, core.HOME = old_cfg, old_home


class FlagAcceptancePairsTests(unittest.TestCase):
    def test_find_and_lineage_flags_must_fire_and_must_stay_silent(self):
        with tempfile.TemporaryDirectory() as td:
            t = os.path.realpath(td)
            r = os.path.join(t, "work")
            kept = _write(r, "area_a/note.md", "# Alpha\nalpha zebra token\nSee [old](../area_b/old.md) which is superseded.\n")
            _write(r, "area_b/old.md", "# Old\nalpha zebra token\nSee [missing](./gone.md).\n")
            _write(r, "packets/p1.md", "# Packet\nSee [ignored](./missing-in-packet.md).\n")
            cfgp = _write(
                t,
                "config.json",
                json.dumps({
                    "roots": [r],
                    "index": os.path.join(t, "i.sqlite"),
                    "usage_log": False,
                    "missing_refs_skip": ["packets"],
                }),
            )
            old_cfg, old_home = core.CFG, core.HOME
            core.HOME = t
            core.reload(cfgp)
            try:
                c, _ = core.connect()
                try:
                    core.build(c, verbose=False)
                    # --in filters to matching path and excludes other area.
                    r_in, _ = core.rank_many(c, ["alpha zebra"], within="area_a")
                    self.assertEqual([p for p, *_ in r_in], [kept])

                    # --all-terms requires every word in a wording.
                    r_all, _ = core.rank_many(c, ["alpha nonexistentword"], all_terms=True)
                    self.assertEqual(r_all, [])
                    r_any, _ = core.rank_many(c, ["alpha nonexistentword"], all_terms=False)
                    self.assertTrue(r_any)

                    # Status-word flag fires on area_b/old.md, stays silent on area_a/note.md.
                    self.assertTrue(core.lineage(c, os.path.join(r, "area_b/old.md"))["status_in_citing"])
                    self.assertFalse(core.lineage(c, kept)["status_in_citing"])

                    # Anchored missing ref fires on area_b/old.md, stays silent on skipped packets/.
                    self.assertTrue(any(m[3] == "anchored" for m in core.missing_refs(c, os.path.join(r, "area_b/old.md"))))
                    self.assertEqual(core.missing_refs(c, os.path.join(r, "packets/p1.md")), [])
                finally:
                    c.close()
            finally:
                core.CFG, core.HOME = old_cfg, old_home


if __name__ == "__main__":
    unittest.main()
