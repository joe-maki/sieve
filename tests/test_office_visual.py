"""Phase 1 tests: OOXML embedded charts/SmartArt/xlsx extraction and PDF visual-region detection."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, office  # noqa: E402


def _make_xlsx_bytes(sheet_name: str, rows: list[list[str]]) -> bytes:
    shared = []
    idx_map = {}

    def s_idx(val: str) -> int:
        if val not in idx_map:
            idx_map[val] = len(shared)
            shared.append(val)
        return idx_map[val]

    xml_rows = []
    for r_i, row in enumerate(rows, 1):
        cells = []
        for c_i, val in enumerate(row):
            col = chr(ord("A") + c_i)
            cells.append(f'<c r="{col}{r_i}" t="s"><v>{s_idx(val)}</v></c>')
        xml_rows.append(f'<row r="{r_i}">{"".join(cells)}</row>')

    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in shared)
        + "</sst>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>'
    )
    sh_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sh_xml)
    return buf.getvalue()


def _make_chart_xml(title: str, cats: list[str], series: list[tuple[str, list[str]]]) -> str:
    sers_xml = []
    for s_idx, (sname, vals) in enumerate(series):
        cat_pts = "".join(f'<c:pt idx="{i}"><c:v>{c}</c:v></c:pt>' for i, c in enumerate(cats))
        val_pts = "".join(f'<c:pt idx="{i}"><c:v>{v}</c:v></c:pt>' for i, v in enumerate(vals))
        sers_xml.append(
            f'<c:ser><c:idx val="{s_idx}"/>'
            f'<c:tx><c:strRef><c:strCache><c:pt idx="0"><c:v>{sname}</c:v></c:pt></c:strCache></c:strRef></c:tx>'
            f'<c:cat><c:strRef><c:strCache>{cat_pts}</c:strCache></c:strRef></c:cat>'
            f'<c:val><c:numRef><c:numCache>{val_pts}</c:numCache></c:numRef></c:val>'
            f"</c:ser>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<c:chart>"
        f"<c:title><c:tx><c:rich><a:p><a:r><a:t>{title}</a:t></a:r></a:p></c:rich></c:tx></c:title>"
        f'<c:plotArea><c:barChart>{"".join(sers_xml)}</c:barChart></c:plotArea>'
        "</c:chart></c:chartSpace>"
    )


def _make_smartart_xml(nodes: list[str]) -> str:
    pts = []
    for i, txt in enumerate(nodes):
        pts.append(
            f'<dgm:pt modelId="n{i}"><dgm:t>'
            f'<a:p><a:r><a:t>{txt}</a:t></a:r></a:p>'
            f"</dgm:t></dgm:pt>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<dgm:dataModel xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f'<dgm:ptLst>{"".join(pts)}</dgm:ptLst></dgm:dataModel>'
    )


def _png_bytes(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([4, 4, width - 5, height - 5], outline=(20, 20, 20), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class OfficeVisualTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self._home = core.HOME
        core.HOME = self.t

    def tearDown(self):
        core.HOME = self._home
        core.reload()
        self.tmp.cleanup()

    def _cfg(self, **extra):
        cfg_p = Path(self.t) / "config.json"
        data = {
            "roots": [os.path.join(self.t, "ws")],
            "index": os.path.join(self.t, "index.sqlite"),
            "records_graphs": [],
            "semantic": False,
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

    def test_pptx_embedded_chart_smartart_and_xlsx(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        px = ws / "board_q4.pptx"
        slide_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Q4 Exec Review</a:t></a:r></a:p>"
            "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
        )
        chart_xml = _make_chart_xml(
            "Regional ARR Split",
            ["NA", "EMEA"],
            [("FY2026", ["41.5", "28.3"]), ("FY2025", ["30.0", "19.2"])],
        )
        smartart_xml = _make_smartart_xml(["Intake Triage", "Security Gatekeeper", "Production Rollout"])
        embed_bytes = _make_xlsx_bytes("Underlying", [["Region", "TargetBPS"], ["APAC", "742"]])
        with zipfile.ZipFile(px, "w") as zf:
            zf.writestr("ppt/slides/slide1.xml", slide_xml)
            zf.writestr("ppt/charts/chart1.xml", chart_xml)
            zf.writestr("ppt/diagrams/data1.xml", smartart_xml)
            zf.writestr("ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx", embed_bytes)

        text, secs, meta = office.read_document(px)
        self.assertEqual(meta["ooxml_charts"], 1)
        self.assertEqual(meta["ooxml_smartart"], 1)
        self.assertEqual(meta["ooxml_embeddings"], 1)
        self.assertIn("NA | 41.5 | 30.0", text)
        self.assertIn("Security Gatekeeper", text)
        self.assertIn("742", text)

        c = self._cfg(office_pdf=True)
        try:
            core.build(c, verbose=False)
            self.assertIn("board_q4.pptx", self._find(c, "Regional ARR Split 41.5"))
            self.assertIn("board_q4.pptx", self._find(c, "Security Gatekeeper"))
            self.assertIn("board_q4.pptx", self._find(c, "TargetBPS 742"))
        finally:
            c.close()

    def test_docx_embedded_chart_and_xlsx(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        dx = ws / "vendor_memo.docx"
        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Annual vendor scorecard memo.</w:t></w:r></w:p></w:body></w:document>"
        )
        chart_xml = _make_chart_xml(
            "Vendor Latency P99",
            ["Alpha", "Beta"],
            [("ms", ["112", "248"])],
        )
        embed_bytes = _make_xlsx_bytes("Scores", [["Vendor", "Code"], ["CobaltNet", "VND-8841"]])
        with zipfile.ZipFile(dx, "w") as zf:
            zf.writestr("word/document.xml", doc_xml)
            zf.writestr("word/charts/chart1.xml", chart_xml)
            zf.writestr("word/embeddings/chart_data.xlsx", embed_bytes)

        text, _secs, meta = office.read_document(dx)
        self.assertEqual(meta["ooxml_charts"], 1)
        self.assertEqual(meta["ooxml_embeddings"], 1)
        self.assertIn("Alpha | 112", text)
        self.assertIn("VND-8841", text)

        c = self._cfg(office_pdf=True)
        try:
            core.build(c, verbose=False)
            self.assertIn("vendor_memo.docx", self._find(c, "Vendor Latency P99"))
            self.assertIn("vendor_memo.docx", self._find(c, "VND-8841"))
        finally:
            c.close()

    def test_pdf_raster_detection_and_find_badge(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("fitz not installed")
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        pdf_p = ws / "metrics_report.pdf"
        doc = fitz.open()
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 72), "Quarterly Platform Reliability Summary")
        page.insert_text((72, 95), "This page contains a key latency distribution graphic.")
        page.insert_text((72, 132), "Figure 1: P99 Latency Heatmap by Zone")
        page.insert_image(fitz.Rect(72, 145, 420, 320), stream=_png_bytes(300, 150, (70, 130, 180)))
        doc.save(str(pdf_p))
        doc.close()

        text, _secs, meta = office.read_document(pdf_p)
        self.assertFalse(meta["scanned"])
        self.assertEqual(meta["visual_count"], 1)
        self.assertEqual(len(meta["visual_regions"]), 1)
        self.assertEqual(meta["visual_regions"][0]["kind"], "raster")
        self.assertIn("[visual: 1 unextracted graphic(s) on p. 1 (1 raster)", text)
        self.assertIn("Figure 1: P99 Latency Heatmap", text)

        c = self._cfg(office_pdf=True)
        try:
            core.build(c, verbose=False)
            regs = core.visual_regions_for(c, str(pdf_p))
            self.assertEqual(len(regs), 1)
            self.assertFalse(regs[0]["repeated"])
            out = self._find(c, "Quarterly Platform Reliability")
            self.assertIn("⚑ 1 unextracted visual(s)", out)
        finally:
            c.close()

    def test_pdf_repeated_logo_suppressed_within_doc(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("fitz not installed")
        pdf_p = Path(self.t) / "deck_with_logo.pdf"
        logo = _png_bytes(80, 40, (20, 60, 100))
        chart = _png_bytes(320, 180, (200, 90, 30))
        doc = fitz.open()
        for i in range(4):
            page = doc.new_page(width=612, height=792)
            page.insert_text((72, 110), f"Slide {i + 1}: Operational update with standard text layer.")
            page.insert_image(fitz.Rect(460, 20, 560, 65), stream=logo)
            if i == 1:
                page.insert_image(fitz.Rect(72, 160, 420, 360), stream=chart)
        doc.save(str(pdf_p))
        doc.close()

        _text, _secs, meta = office.read_document(pdf_p)
        self.assertEqual(len(meta["visual_regions"]), 5)  # 4 logos + 1 chart
        self.assertEqual(meta["visual_count"], 1)
        rep = [r for r in meta["visual_regions"] if r["repeated"]]
        nonrep = [r for r in meta["visual_regions"] if not r["repeated"]]
        self.assertEqual(len(rep), 4)
        self.assertEqual(len(nonrep), 1)
        self.assertEqual(nonrep[0]["page"], 2)

    def test_pdf_vector_rubric_vs_monochrome_table(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("fitz not installed")
        # (a) Color-coded RAG rubric grid + Harvey balls
        rubric_p = Path(self.t) / "rag_rubric.pdf"
        doc = fitz.open()
        pg = doc.new_page(width=612, height=792)
        pg.insert_text((72, 72), "Vendor Assessment Rubric — Q4 Review")
        pg.insert_text((72, 105), "Figure 2: RAG Security Scorecard")
        colors = [(0.15, 0.65, 0.30), (0.95, 0.72, 0.12), (0.82, 0.20, 0.20)]
        for r_i in range(3):
            for c_i in range(3):
                rect = fitz.Rect(72 + c_i * 90, 120 + r_i * 36, 162 + c_i * 90, 156 + r_i * 36)
                pg.draw_rect(rect, color=(0.2, 0.2, 0.2), fill=colors[(r_i + c_i) % 3], width=1)
        # Add Harvey-ball circles below (uses Bezier 'c' curves)
        for c_i in range(3):
            pg.draw_circle(fitz.Point(110 + c_i * 50, 290), 12, color=(0.1, 0.1, 0.1), fill=(0.2, 0.2, 0.2))
        doc.save(str(rubric_p))
        doc.close()

        # (b) Plain monochrome table with single accent header
        tbl_p = Path(self.t) / "plain_table.pdf"
        doc2 = fitz.open()
        pg2 = doc2.new_page(width=612, height=792)
        pg2.insert_text((72, 72), "Plain Inventory Table")
        for c_i in range(3):
            rect = fitz.Rect(72 + c_i * 100, 110, 172 + c_i * 100, 136)
            pg2.draw_rect(rect, color=(0.1, 0.1, 0.1), fill=(0.10, 0.28, 0.48), width=0.8)
        for r_i in range(1, 5):
            for c_i in range(3):
                rect = fitz.Rect(72 + c_i * 100, 110 + r_i * 26, 172 + c_i * 100, 136 + r_i * 26)
                fill = (0.94, 0.94, 0.94) if r_i % 2 == 0 else (1.0, 1.0, 1.0)
                pg2.draw_rect(rect, color=(0.2, 0.2, 0.2), fill=fill, width=0.5)
        doc2.save(str(tbl_p))
        doc2.close()

        _t1, _s1, m1 = office.read_document(rubric_p)
        _t2, _s2, m2 = office.read_document(tbl_p)
        self.assertGreaterEqual(m1["visual_count"], 1)
        self.assertTrue(all(r["kind"] == "vector_graphic" for r in m1["visual_regions"]))
        self.assertEqual(m2["visual_count"], 0)

    def test_pdf_mixed_text_and_scanned_page(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("fitz not installed")
        pdf_p = Path(self.t) / "mixed.pdf"
        doc = fitz.open()
        p1 = doc.new_page(width=612, height=792)
        p1.insert_text((72, 72), "Cover page with sufficient native text layer for indexing.")
        p2 = doc.new_page(width=612, height=792)
        p2.insert_image(fitz.Rect(20, 20, 592, 772), stream=_png_bytes(500, 650, (240, 240, 235)))
        doc.save(str(pdf_p))
        doc.close()

        text, secs, meta = office.read_document(pdf_p)
        self.assertFalse(meta["scanned"])
        self.assertGreaterEqual(meta["visual_count"], 1)
        self.assertTrue(any("image-only / OCR required" in s[1] for s in secs))
        self.assertIn("[page-image: page 2 has no extractable text layer", text)

    def test_corpus_smoke_voltaris_and_heliovolt(self):
        hv = Path("/Users/username/projects/sieve/eval/.cache/voltaris-v1/heliovolt")
        vol = Path("/Users/username/projects/sieve/eval/.cache/voltaris-v1/corpus")
        if not (hv.is_dir() and vol.is_dir()):
            self.skipTest("voltaris-v1 cache not present")
        try:
            import fitz  # noqa: F401
        except ImportError:
            self.skipTest("fitz not installed")

        _, _, mq = office.read_document(hv / "06_finance_sales" / "quarterly_report_Q1_2026.pdf")
        self.assertEqual(mq["visual_count"], 2)

        _, _, mp = office.read_document(hv / "04_products" / "product_catalog_2025.pdf")
        self.assertEqual(mp["visual_count"], 0)

        ar = vol / "01_corporate" / "annual_reports" / "Voltaris_Annual_Report_FY2023_21.pdf"
        _, _, mar = office.read_document(ar)
        placed_pages = sorted({r["page"] for r in mar["visual_regions"] if r["kind"] == "raster"})
        self.assertEqual(placed_pages, [3])
        self.assertEqual(len([r for r in mar["visual_regions"] if r["kind"] == "raster"]), 2)


if __name__ == "__main__":
    unittest.main()