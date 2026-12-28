"""Phase 2 tests: optional visual sidecar (cropping, caching, invalidation, decorative filtering,
derived FTS5 indexing with explicit unverified badges, and disabled fallback).
100% offline using backend="cmd".
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, visual  # noqa: E402


def _png_bytes(w: int, h: int, rgb: tuple[int, int, int]) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), rgb)
    draw = ImageDraw.Draw(img)
    draw.rectangle([4, 4, w - 5, h - 5], outline=(20, 20, 20), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_pdf_with_img(path: Path, title: str, caption: str, rgb: tuple[int, int, int]) -> None:
    import fitz
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    pg.insert_text((72, 72), title)
    pg.insert_text((72, 118), caption)
    pg.insert_image(fitz.Rect(72, 130, 420, 320), stream=_png_bytes(320, 180, rgb))
    doc.save(str(path))
    doc.close()


class VisualSidecarTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self._home = core.HOME
        core.HOME = self.t

    def tearDown(self):
        core.HOME = self._home
        core.reload()
        self.tmp.cleanup()

    def _write_fake_extractor(self, responses: dict | None = None, counter_file: Path | None = None) -> list[str]:
        script = Path(self.t) / "fake_vis.py"
        code = f"""import json, pathlib, sys
payload = json.loads(sys.stdin.read())
cf = {str(counter_file)!r}
if cf and cf != "None":
    p = pathlib.Path(cf)
    n = int(p.read_text()) if p.exists() else 0
    p.write_text(str(n + 1))
resp_map = {json.dumps(responses or {})!r}
import json as _j
rm = _j.loads(resp_map)
ctx = payload.get("context", "")
for key, val in rm.items():
    if key in ctx:
        print(json.dumps(val))
        raise SystemExit(0)
print(json.dumps({{
    "decorative": False,
    "region_type": "rubric_grid",
    "complexity_tier": "complex_bespoke",
    "search_summary": "Zirconium vendor rubric Green on SSO Red on Failover",
    "extracted_markdown": "| Vendor | SSO | Failover |\\n| Zirconium | Green | Red |",
    "extracted_json": {{"Zirconium": {{"SSO": "Green", "Failover": "Red"}}}},
    "abstained": False,
}}))
"""
        script.write_text(code, encoding="utf-8")
        return [sys.executable, str(script)]

    def _cfg(self, **extra):
        cfg_p = Path(self.t) / "config.json"
        data = {
            "roots": [os.path.join(self.t, "ws")],
            "index": os.path.join(self.t, "index.sqlite"),
            "records_graphs": [],
            "semantic": False,
            "office_pdf": True,
        }
        data.update(extra)
        cfg_p.write_text(json.dumps(data))
        core.reload(str(cfg_p))
        c, _ = core.connect()
        return c

    def _find(self, c, *queries, n=5):
        a = argparse.Namespace(queries=list(queries), within="", since=None, all_terms=False, n=n, recent=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.cmd_find(c, a)
        return buf.getvalue()

    def test_disabled_fallback_and_unextracted_badge(self):
        try:
            import fitz  # noqa: F401
        except ImportError:
            self.skipTest("fitz not installed")
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        _make_pdf_with_img(ws / "scorecard.pdf", "Platform Vendor Review", "Figure 1: Rubric", (40, 120, 160))
        c = self._cfg(visual={"enabled": False})
        try:
            core.build(c, verbose=False)
            out = self._find(c, "Platform Vendor Review")
            self.assertIn("⚑ 1 unextracted visual(s)", out)
            self.assertNotIn("visual-extract:", out)
        finally:
            c.close()

    def test_crop_cache_reuse_invalidation_and_retrieval(self):
        try:
            import fitz  # noqa: F401
        except ImportError:
            self.skipTest("fitz not installed")
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        pdf_p = ws / "scorecard.pdf"
        _make_pdf_with_img(pdf_p, "Platform Vendor Review", "Figure 1: Vendor Matrix", (40, 120, 160))
        counter = Path(self.t) / "calls.txt"
        cmd = self._write_fake_extractor(counter_file=counter)
        c = self._cfg(visual={"enabled": True, "backend": "cmd", "cmd": cmd, "dpi": 150})
        try:
            core.build(c, verbose=False)
            # Graphic-only token is NOT found before visual build
            self.assertNotIn("scorecard.pdf", self._find(c, "Zirconium Failover"))

            s1 = visual.build(c, show=lambda *_: None)
            self.assertEqual(s1["extracted"], 1)
            self.assertEqual(s1["cache_hits"], 0)
            self.assertEqual(s1["indexed_sections"], 1)
            self.assertEqual(int(counter.read_text()), 1)

            # Second build hits cache without invoking extractor again
            s2 = visual.build(c, show=lambda *_: None)
            self.assertEqual(s2["extracted"], 0)
            self.assertEqual(s2["cache_hits"], 1)
            self.assertEqual(int(counter.read_text()), 1)

            # Graphic-only fact is now retrievable AND explicitly tagged unverified
            out = self._find(c, "Zirconium Failover")
            self.assertIn("scorecard.pdf", out)
            self.assertIn("visual-extract: 1 extracted (unverified)", out)

            # Changing PDF graphic pixels invalidates cache and re-runs extractor
            _make_pdf_with_img(pdf_p, "Platform Vendor Review", "Figure 1: Vendor Matrix", (210, 60, 40))
            os.utime(pdf_p, (pdf_p.stat().st_atime, pdf_p.stat().st_mtime + 5))
            core.build(c, verbose=False)
            s3 = visual.build(c, show=lambda *_: None)
            self.assertEqual(s3["extracted"], 1)
            self.assertEqual(s3["cache_hits"], 0)
            self.assertEqual(int(counter.read_text()), 2)
        finally:
            c.close()

    def test_decorative_region_dropped_from_fts(self):
        try:
            import fitz  # noqa: F401
        except ImportError:
            self.skipTest("fitz not installed")
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        _make_pdf_with_img(ws / "banner.pdf", "Quarterly Update", "Decorative Corporate Ribbon", (80, 80, 80))
        cmd = self._write_fake_extractor(responses={
            "Decorative Corporate Ribbon": {
                "decorative": True,
                "region_type": "logo",
                "complexity_tier": "standard",
                "search_summary": "SECRET_LOGO_TOKEN_XYZ",
                "extracted_markdown": "",
                "extracted_json": None,
                "abstained": False,
            }
        })
        c = self._cfg(visual={"enabled": True, "backend": "cmd", "cmd": cmd})
        try:
            core.build(c, verbose=False)
            st = visual.build(c, show=lambda *_: None)
            self.assertEqual(st["extracted"], 1)
            self.assertEqual(st["indexed_sections"], 0)
            self.assertNotIn("banner.pdf", self._find(c, "SECRET_LOGO_TOKEN_XYZ"))
        finally:
            c.close()

    def test_crop_region_respects_max_side(self):
        try:
            import fitz  # noqa: F401
            from PIL import Image
        except ImportError:
            self.skipTest("fitz/PIL not installed")
        pdf_p = Path(self.t) / "huge.pdf"
        _make_pdf_with_img(pdf_p, "Big Page", "Figure 1: Oversized Scan", (100, 120, 140))
        png_bytes, crop_sha, _ctx, _ctx_sha = visual.crop_region(pdf_p, 1, [0, 0, 612, 792], dpi=200, max_side=512)
        img = Image.open(io.BytesIO(png_bytes))
        self.assertLessEqual(max(img.width, img.height), 512)
        # Deterministic crop_sha across repeated calls
        _, crop_sha2, _, _ = visual.crop_region(pdf_p, 1, [0, 0, 612, 792], dpi=200, max_side=512)
        self.assertEqual(crop_sha, crop_sha2)

    def test_parse_doctags_fallback(self):
        raw = "<doctag><chart><text>Q4 Bookings 19.6 EUR M</text></chart></doctag>"
        p = visual.parse_model_output(raw, context_text="Figure 1: Rubric Grid", source_kind="vector_graphic")
        self.assertFalse(p["decorative"])
        self.assertEqual(p["complexity_tier"], "complex_bespoke")
        self.assertIn("Q4 Bookings 19.6", p["search_summary"])
        self.assertFalse(p["abstained"])

    def test_format_derived_body_includes_extracted_json(self):
        body = visual._format_derived_body({
            "page": 2,
            "complexity_tier": "standard",
            "model": "qwen3-vl-2b",
            "search_summary": "",
            "extracted_markdown": "",
            "extracted_json": {"values": [{"x": "Q4", "y": 19.6}]},
        })
        self.assertIn("19.6", body)
        self.assertIn("unverified", body)

    def test_doctags_native_prompt_and_otsl_markdown(self):
        self.assertTrue(visual.is_doctags_model("ibm-granite/granite-docling-258M-mlx"))
        self.assertFalse(visual.is_doctags_model("mlx-community/Qwen3-VL-2B-Instruct-4bit"))
        self.assertEqual(
            visual.extract_prompt("ctx", model_id="ibm-granite/granite-docling-258M-mlx", source_kind="standard_chart"),
            "Convert chart to table.",
        )
        self.assertEqual(
            visual.extract_prompt("ctx", model_id="ibm-granite/granite-docling-258M-mlx", source_kind="raster"),
            "Convert this page to docling.",
        )
        raw = "<doctag><otsl><loc_1><ched>Option<ched>SSO<ched>EU<nl><fcel>Helios<ecel><fcel>Amber</otsl></doctag>"
        parsed = visual.parse_model_output(raw, source_kind="vector_graphic")
        self.assertIn("| Option | SSO | EU |", parsed["extracted_markdown"])
        self.assertIn("| --- | --- | --- |", parsed["extracted_markdown"])
        self.assertIn("| Helios |  | Amber |", parsed["extracted_markdown"])
        self.assertNotIn("<loc_", parsed["search_summary"])

    def test_should_escalate_rules(self):
        cfg = {"escalate": "auto", "escalate_model": "esc-2b", "escalate_cmd": []}
        # Clean bar chart stays fast
        ok, why = visual.should_escalate(
            {"decorative": False, "abstained": False,
             "search_summary": "HelioVolt Quarterly Revenue Q1 2025 $3.95M Q1 2026 $4.82M",
             "extracted_markdown": "| Period | Revenue |\n| --- | --- |\n| Q1 2025 | $3.95M |\n| Q1 2026 | $4.82M |"},
            "Figure 1: Quarterly Revenue", "raster", cfg,
        )
        self.assertFalse(ok)
        self.assertEqual(why, "")

        # 1. Empty / diagram artifact
        ok1, why1 = visual.should_escalate(
            {"decorative": False, "abstained": False, "search_summary": "<flow_chart> Powered by TCPDF", "extracted_markdown": "<flow_chart>"},
            "", "raster", cfg,
        )
        self.assertTrue(ok1)
        self.assertEqual(why1, "empty-or-diagram")

        # 2. Repetition loop
        ok2, why2 = visual.should_escalate(
            {"decorative": False, "abstained": False, "search_summary": "Revenue ($M) chart with repeated headers across columns",
             "extracted_markdown": "| Revenue ($M) | Revenue ($M) | Revenue ($M) | Revenue ($M) |"},
            "", "raster", cfg,
        )
        self.assertTrue(ok2)
        self.assertEqual(why2, "repetition-loop")

        # 3. Empty table cells (RAG rubric / Harvey balls)
        ok3, why3 = visual.should_escalate(
            {"decorative": False, "abstained": False, "search_summary": "Option SSO SOC2 HeliosCloud NorthwindDB",
             "extracted_markdown": "| Option | SSO | SOC2 |\n| --- | --- | --- |\n| HeliosCloud |  |  |\n| NorthwindDB |  |  |"},
            "Figure 1: Vendor Security Rubric", "vector_graphic", cfg,
        )
        self.assertTrue(ok3)
        self.assertEqual(why3, "empty-table-cells")

        # 4. Footnote / unit caveat missed
        ok4, why4 = visual.should_escalate(
            {"decorative": False, "abstained": False, "search_summary": "EMEA Bookings Q1 12.4 Q2 15.8 Q3 14.1 Q4 19.6",
             "extracted_markdown": "| EMEA Bookings | Index |\n| --- | --- |\n| Q1 | 12.4 |\n| Q2 | 15.8 |\n| Q3 | 14.1 |\n| Q4 | 19.6 |"},
            "Important Note: Values are in EUR millions (not USD); Q4 includes a 3.2M EUR pull-forward.",
            "raster", cfg,
        )
        self.assertTrue(ok4)
        self.assertEqual(why4, "footnote-caveat-missed")

        # 5. Sparse vector graphic
        ok5, why5 = visual.should_escalate(
            {"decorative": False, "abstained": False, "search_summary": "Escalation workflow diagram showing three boxes and arrows",
             "extracted_markdown": "Escalation workflow diagram"},
            "", "vector_graphic", cfg,
        )
        self.assertTrue(ok5)
        self.assertEqual(why5, "vector-bespoke")

        # Explicit never / always modes
        self.assertEqual(visual.should_escalate({"abstained": True}, "", "raster", dict(cfg, escalate="never")), (False, ""))
        self.assertEqual(visual.should_escalate({"search_summary": "Long clean chart summary text with numbers 123456"}, "", "raster", dict(cfg, escalate="always")), (True, "always"))

    def test_two_pass_build_escalates_only_needed_region(self):
        try:
            import fitz  # noqa: F401
        except ImportError:
            self.skipTest("fitz not installed")
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        _make_pdf_with_img(ws / "clean_chart.pdf", "Quarterly Revenue", "Clean Bar Chart", (40, 120, 160))
        _make_pdf_with_img(ws / "rag_rubric.pdf", "Vendor Scorecard", "Security RAG Rubric Grid", (180, 60, 60))

        fast_cnt = Path(self.t) / "fast_cnt.txt"
        esc_cnt = Path(self.t) / "esc_cnt.txt"
        fast_script = Path(self.t) / "fast_pass.py"
        fast_script.write_text(
            f"import json, pathlib, sys\n"
            f"p = pathlib.Path({str(fast_cnt)!r})\n"
            f"p.write_text(str((int(p.read_text()) if p.exists() else 0) + 1))\n"
            f"ctx = json.loads(sys.stdin.read()).get('context', '')\n"
            f"if 'RAG Rubric' in ctx:\n"
            f"    print(json.dumps({{'decorative': False, 'region_type': 'table', 'complexity_tier': 'standard', "
            f"'search_summary': 'Option SSO SOC2 HeliosCloud NorthwindDB', "
            f"'extracted_markdown': '| Option | SSO | SOC2 |\\n| --- | --- | --- |\\n| HeliosCloud |  |  |\\n| NorthwindDB |  |  |', "
            f"'extracted_json': None, 'abstained': False}}))\n"
            f"else:\n"
            f"    print(json.dumps({{'decorative': False, 'region_type': 'chart', 'complexity_tier': 'standard', "
            f"'search_summary': 'Quarterly Revenue Q1 2025 $3.95M Q1 2026 $4.82M', "
            f"'extracted_markdown': '| Period | Rev |\\n| --- | --- |\\n| Q1 2025 | $3.95M |\\n| Q1 2026 | $4.82M |', "
            f"'extracted_json': None, 'abstained': False}}))\n",
            encoding="utf-8",
        )
        esc_script = Path(self.t) / "esc_pass.py"
        esc_script.write_text(
            f"import json, pathlib, sys\n"
            f"p = pathlib.Path({str(esc_cnt)!r})\n"
            f"p.write_text(str((int(p.read_text()) if p.exists() else 0) + 1))\n"
            f"print(json.dumps({{'decorative': False, 'region_type': 'rubric_grid', 'complexity_tier': 'complex_bespoke', "
            f"'search_summary': 'ESCALATED_RUBRIC_TOKEN HeliosCloud Green NorthwindDB Red', "
            f"'extracted_markdown': '| Option | SSO | SOC2 |\\n| HeliosCloud | Green | Green |', "
            f"'extracted_json': {{'HeliosCloud': 'Green'}}, 'abstained': False}}))\n",
            encoding="utf-8",
        )
        c = self._cfg(visual={
            "enabled": True,
            "backend": "cmd",
            "cmd": [sys.executable, str(fast_script)],
            "escalate": "auto",
            "escalate_model": "fake-esc-2b",
            "escalate_cmd": [sys.executable, str(esc_script)],
        })
        try:
            core.build(c, verbose=False)
            st = visual.build(c, show=lambda *_: None)
            self.assertEqual(st["extracted"], 2)
            self.assertEqual(st["escalated"], 1)
            self.assertEqual(int(fast_cnt.read_text()), 2)
            self.assertEqual(int(esc_cnt.read_text()), 1)
            # Clean chart kept fast-pass value; rubric got escalated value and complex_bespoke tier
            self.assertIn("clean_chart.pdf", self._find(c, "$4.82M"))
            out_rag = self._find(c, "ESCALATED_RUBRIC_TOKEN")
            self.assertIn("rag_rubric.pdf", out_rag)
            self.assertIn("visual-extract: 1 extracted (unverified)", out_rag)
            # Verify manifest metadata persisted escalated=True & reason
            manifests = list(visual.cache_root().glob("*/manifest.json"))
            m_data = [json.loads(mp.read_text()) for mp in manifests]
            esc_regs = [r for md in m_data for r in md["regions"] if r.get("escalated")]
            self.assertEqual(len(esc_regs), 1)
            self.assertEqual(esc_regs[0]["escalation_reason"], "empty-table-cells")
            self.assertEqual(esc_regs[0]["complexity_tier"], "complex_bespoke")
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main()
