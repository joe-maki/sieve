"""Wave 1b tests: OOXML/PDF extraction, unindexed-file hints, frontmatter status/dates,
doc-ID link resolution, and tightened RECORDED-block cite-route gating.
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
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, formats, office, records as RC  # noqa: E402


def _make_docx(path: Path, heading: str, body: str, table_rows: list[list[str]]) -> None:
    paras = [
        f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>{heading}</w:t></w:r></w:p>',
        f'<w:p><w:r><w:t>{body}</w:t></w:r></w:p>',
    ]
    trs = []
    for row in table_rows:
        tcs = "".join(f'<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>' for cell in row)
        trs.append(f"<w:tr>{tcs}</w:tr>")
    tbl = f"<w:tbl>{''.join(trs)}</w:tbl>"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(paras)}{tbl}</w:body></w:document>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)


def _make_xlsx(path: Path, sheet_name: str, rows: list[list[str]]) -> None:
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
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sh_xml)


def _make_pptx(path: Path, slides: list[list[str]], notes: list[str] | None = None) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for i, lines in enumerate(slides, 1):
            ps = "".join(f"<a:p><a:r><a:t>{ln}</a:t></a:r></a:p>" for ln in lines)
            s_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f'<p:cSld><p:spTree><p:sp><p:txBody>{ps}</p:txBody></p:sp></p:spTree></p:cSld></p:sld>'
            )
            zf.writestr(f"ppt/slides/slide{i}.xml", s_xml)
            if notes and i - 1 < len(notes) and notes[i - 1]:
                n_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    f'<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{notes[i - 1]}</a:t></a:r></a:p>'
                    '</p:txBody></p:sp></p:spTree></p:cSld></p:notes>'
                )
                zf.writestr(f"ppt/notesSlides/notesSlide{i}.xml", n_xml)


class Wave1bTests(unittest.TestCase):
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

    def test_office_extraction_and_indexing(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        dx = ws / "audit_DOC-9001.docx"
        xx = ws / "pipeline_XL-9002.xlsx"
        px = ws / "deck_PPT-9003.pptx"
        _make_docx(dx, "Audit Summary", "Approved by Jordan Lee on cobalt review.", [["Key", "Value"], ["Control", "SOC2-CC6"]])
        _make_xlsx(xx, "Deals", [["Opp", "Amount"], ["OPP-2026-77777", "940000"]])
        _make_pptx(px, [["QBR Deck", "Margin hit 64.2%"], ["Next Steps", "Expand EU grid"]], notes=["Mention tariff shift"])

        # Table text must not be duplicated outside its pipe row
        dtext, dsecs, _ = office.read_document(dx)
        self.assertEqual(dtext.count("SOC2-CC6"), 1)
        self.assertIn("Control | SOC2-CC6", dtext)
        self.assertEqual(dsecs[0][1], "Audit Summary")

        c = self._cfg(office_pdf=True)
        try:
            core.build(c, verbose=False)
            self.assertIn("SOC2-CC6", self._find(c, "SOC2-CC6 audit"))
            self.assertIn("pipeline_XL-9002.xlsx", self._find(c, "OPP-2026-77777"))
            self.assertIn("deck_PPT-9003.pptx", self._find(c, "tariff shift margin"))
            # tree & show work on Office files
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli._dispatch(argparse.Namespace(cmd="tree", file=str(xx)))
            self.assertIn("Sheet: Deals", buf.getvalue())
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                cli._dispatch(argparse.Namespace(cmd="show", file=str(px), where="#1"))
            self.assertIn("Margin hit 64.2%", buf2.getvalue())
        finally:
            c.close()

    def test_skipped_files_hint_when_office_pdf_off(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        (ws / "memo.md").write_text("# Finance Memo\nSee invoice INV-2024-100883 details.\n")
        _make_docx(ws / "INV-2024-100883_statement.docx", "Invoice", "Total due $1234.56", [])
        c = self._cfg(office_pdf=False)
        try:
            core.build(c, verbose=False)
            out = self._find(c, "INV-2024-100883 invoice total due")
            self.assertIn("Unindexed files matching query terms", out)
            self.assertIn("INV-2024-100883_statement.docx", out)
        finally:
            c.close()

    def test_frontmatter_status_demote_and_badges(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        stale = ws / "a_old.md"
        fresh = ws / "z_new.md"
        stale.write_text(
            "---\ndoc_id: MKT-001\nstatus: Deprecated\nlast_reviewed: 2023-01-10\nnext_review: 2024-01-10\n---\n"
            "# GridSense Campaign Brief\nGridSense telemetry campaign brief for utilities.\n"
        )
        fresh.write_text(
            "---\ndoc_id: MKT-002\nstatus: Approved\nlast_reviewed: 2026-06-01\nnext_review: 2027-06-01\n---\n"
            "# GridSense Campaign Brief\nGridSense telemetry campaign brief for utilities.\n"
        )
        fm = formats.parse_frontmatter(stale.read_text())
        self.assertEqual(fm["status"], "deprecated")
        self.assertEqual(fm["doc_id"], "MKT-001")
        self.assertIsNotNone(fm["doc_date"])
        self.assertIsNotNone(fm["review_date"])

        c = self._cfg(stale_demote=0.55)
        try:
            core.build(c, verbose=False)
            ranked, _ = core.rank_many(c, ["GridSense telemetry campaign brief"])
            paths = [p for p, *_ in ranked]
            self.assertEqual(paths[:2], [str(fresh), str(stale)])
            out = self._find(c, "GridSense telemetry campaign brief")
            self.assertIn("⚑ frontmatter status: deprecated", out)
            self.assertIn("⚑ review overdue (2024-01-10)", out)
            self.assertIn("doc 2023-01-10", out)
        finally:
            c.close()

    def test_id_links_resolution(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        target = ws / "incidents.md"
        citer = ws / "board.md"
        target.write_text(
            "---\ndoc_id: CANON-007\n---\n# Incidents\n\n### INC-2026-0530 — Firmware withdrawal\nDetails here.\n"
        )
        citer.write_text(
            "---\ndoc_id: CORP-001\n---\n# Board Minutes\n\nDiscussed INC-2026-0530 and CANON-007 in review.\n"
        )
        c = self._cfg(id_links=True)
        try:
            core.build(c, verbose=False)
            rows = c.execute(
                "select raw, target from links l join docs d on d.id=l.doc where d.path=?",
                (str(citer),),
            ).fetchall()
            self.assertTrue(any(raw == "INC-2026-0530" and tgt == str(target) for raw, tgt in rows))
            # Self-reference in frontmatter must not create a self-link
            self_rows = c.execute(
                "select * from links l join docs d on d.id=l.doc where d.path=l.target"
            ).fetchall()
            self.assertEqual(self_rows, [])
        finally:
            c.close()

    def test_records_block_no_zero_overlap_splash(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        canon = ws / "overview.md"
        canon.write_text("# Company Overview\nExecutive leadership CISO reports to CTO.\nRevenue is $100M.\n")
        rf = os.path.join(self.t, "r.md")
        nodes = {
            f"{rf}#CLM-1": {
                "label": "CLM-1",
                "metadata": {
                    "record": "CLM-1", "kind": "claim", "headline": "FY2026 revenue and ARR",
                    "text": "FY2026 total revenue ARR endpoints net retention",
                    "path": rf, "line": 1, "status": "current", "checks": [],
                },
            }
        }
        edges = [{"source": f"{rf}#CLM-1", "target": str(canon), "relation": "cites", "metadata": {"lines": "3"}}]
        exp = Path(self.t) / "graph.json"
        exp.write_text(json.dumps({"_": "sieve:generated", "graph": {"metadata": {"written": "2026-12-27"}, "nodes": nodes, "edges": edges}}))
        c = self._cfg(records_graphs=[str(exp)])
        try:
            core.build(c, verbose=False)
            rs = RC.load([str(exp)])
            # Off-topic query citing the same shared file must NOT splash CLM-1 into RECORDED block
            blk = RC.block(rs, ["who is the CISO reports to CTO"], [str(canon)])
            self.assertEqual(blk, [])
            # On-topic query still displays CLM-1
            blk_ok = RC.block(rs, ["FY2026 revenue and ARR"], [str(canon)])
            self.assertTrue(any("CLM-1" in ln for ln in blk_ok))
        finally:
            c.close()

    def test_heliovolt_scanned_pdf_if_present(self):
        scanned = Path("/Users/username/projects/sieve/eval/.cache/voltaris-v1/heliovolt/08_engineering/scanned_maintenance_log.pdf")
        if not scanned.is_file():
            self.skipTest("heliovolt fixture not present")
        secs, meta = office.pdf_sections(scanned)
        if meta.get("skipped") == "pdf library not installed":
            self.skipTest("no pdf library installed")
        self.assertTrue(meta["scanned"])
        self.assertIn("OCR required", secs[0][3])

    def test_xlsx_header_repeating_chunks(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        rows = [["Opportunity", "Account", "Stage", "Amount"]]
        for i in range(1, 61):
            oid = "OPP-2026-99123" if i == 55 else f"OPP-2026-{10000 + i}"
            rows.append([oid, f"Utility-{i}", "Proposal", str(i * 1000)])
        xx = ws / "deals.xlsx"
        _make_xlsx(xx, "Data", rows)
        secs, _ = office.xlsx_sections(xx)
        self.assertGreaterEqual(len(secs), 3)
        # Every chunk repeats the header row so column names stay searchable beside deep rows
        for _, title, _, body in secs:
            self.assertIn("Opportunity | Account | Stage | Amount", body, title)
        self.assertTrue(any("OPP-2026-99123" in body for _, _, _, body in secs))

    def test_wants_data_tabular_words_and_ru_preserved(self):
        self.assertTrue(core.wants_data(["In the sales spreadsheets"]))
        self.assertTrue(core.wants_data(["Check workbook XL-00014"]))
        self.assertTrue(core.wants_data(["pipeline.xlsx"]))
        self.assertFalse(core.wants_data(["RU-123803 check"]))
        self.assertFalse(core.wants_data(["(redis|cache) (ttl|stale)"]))

    def test_rare_id_exact_boost_beats_prose_noise(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        for i in range(15):
            (ws / f"sales_note_{i}.md").write_text(
                f"# Sales Opportunity Note {i}\nSales opportunity account stage amount finance review {i}.\n"
            )
        rows = [["Opportunity", "Account", "Stage", "Amount"]]
        for i in range(1, 51):
            oid = "OPP-2026-99123" if i == 42 else f"OPP-2026-{20000 + i}"
            rows.append([oid, f"GridCo-{i}", "Negotiation", str(i * 5000)])
        xx = ws / "pipeline_XL-1.xlsx"
        _make_xlsx(xx, "Data", rows)
        c = self._cfg(office_pdf=True, rare_id_max_docs=10)
        try:
            core.build(c, verbose=False)
            ranked, _ = core.rank_many(
                c, ["In the sales finance notes, what are the account, stage, and amount for opportunity OPP-2026-99123?"]
            )
            self.assertEqual(ranked[0][0], str(xx))
        finally:
            c.close()

    def test_skipped_hints_toggle(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        (ws / "memo.md").write_text("# Finance Memo\nSee invoice INV-2024-100883 details.\n")
        _make_docx(ws / "INV-2024-100883_statement.docx", "Invoice", "Total due $1234.56", [])
        c = self._cfg(office_pdf=False, skipped_hints=False)
        try:
            core.build(c, verbose=False)
            out = self._find(c, "INV-2024-100883 invoice total due")
            self.assertNotIn("Unindexed files matching query terms", out)
        finally:
            c.close()

    def test_sync_id_links_skipped_when_unchanged(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        target = ws / "incidents.md"
        citer = ws / "board.md"
        target.write_text("---\ndoc_id: CANON-007\n---\n# Incidents\n\n### INC-2026-0530 — Firmware withdrawal\nDetails.\n")
        citer.write_text("# Board Minutes\n\nReviewed INC-2026-0530.\n")
        calls = []
        orig = core.sync_id_links

        def wrapped(conn):
            calls.append(1)
            return orig(conn)

        c = self._cfg(id_links=True)
        core.sync_id_links = wrapped
        try:
            core.build(c, verbose=False)
            self.assertEqual(len(calls), 1)
            # Second incremental build with no file changes must skip sync_id_links
            core.build(c, verbose=False)
            self.assertEqual(len(calls), 1)
            # Touching/editing a doc triggers sync_id_links again
            citer.write_text("# Board Minutes\n\nReviewed INC-2026-0530 and CANON-007.\n")
            st = citer.stat()
            os.utime(citer, (st.st_atime + 2, st.st_mtime + 2))
            core.build(c, verbose=False)
            self.assertEqual(len(calls), 2)
        finally:
            core.sync_id_links = orig
            c.close()

    def test_id_links_table_col1_and_ambiguity(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        pol = ws / "policies.md"
        dup1 = ws / "dup1.md"
        dup2 = ws / "dup2.md"
        citer = ws / "memo.md"
        pol.write_text(
            "---\ndoc_id: CANON-009\n---\n# Policy Register\n\n"
            "| Policy ID | Title |\n|---|---|\n| POL-FIN-003 | Delegation of Authority |\n"
        )
        dup1.write_text("# Table A\n\n| ID | Name |\n|---|---|\n| ACCT-999999 | Foo |\n")
        dup2.write_text("# Table B\n\n| ID | Name |\n|---|---|\n| ACCT-999999 | Bar |\n")
        citer.write_text("# Memo\n\nSee POL-FIN-003 and ACCT-999999.\n")
        c = self._cfg(id_links=True)
        try:
            core.build(c, verbose=False)
            rows = c.execute(
                "select raw, target from links l join docs d on d.id=l.doc where d.path=?",
                (str(citer),),
            ).fetchall()
            self.assertIn(("POL-FIN-003", str(pol)), rows)
            self.assertFalse(any(raw == "ACCT-999999" for raw, _ in rows))
        finally:
            c.close()

    def test_csv_max_bytes_opt_in_and_chunking(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        small = ws / "employees.csv"
        header = "emp_id,name,role\n"
        body = "".join(
            f"VE{1000 + i},{'Fiona Holloway' if i == 40 else f'Person {i}'},{'Strategic AE' if i == 40 else 'Staff'}\n"
            for i in range(55)
        )
        small.write_text(header + body, encoding="utf-8")
        big = ws / "huge.csv"
        big.write_text("id,val\n" + "".join(f"{i},{'x' * 50}\n" for i in range(200)), encoding="utf-8")

        # Default (csv_max_bytes=0) skips CSVs
        c0 = self._cfg()
        try:
            core.build(c0, verbose=False)
            paths0 = {p for (p,) in c0.execute("select path from docs")}
            self.assertNotIn(str(small), paths0)
        finally:
            c0.close()

        # Opt-in csv_max_bytes indexes small CSV with repeating headers and skips oversized CSV
        c1 = self._cfg(csv_max_bytes=5000)
        try:
            core.build(c1, verbose=False)
            paths1 = {p for (p,) in c1.execute("select path from docs")}
            self.assertIn(str(small), paths1)
            self.assertNotIn(str(big), paths1)
            secs, _ = office.csv_sections(small)
            self.assertGreaterEqual(len(secs), 3)
            for _, _, _, b in secs:
                self.assertIn("Columns: emp_id | name | role", b)
            out = self._find(c1, "employees.csv Fiona Holloway")
            self.assertIn("employees.csv", out)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli._dispatch(argparse.Namespace(cmd="show", file=str(small), where="#2"))
            self.assertIn("Columns: emp_id | name | role", buf.getvalue())
        finally:
            c1.close()

    def test_recent_uses_frontmatter_doc_date(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        older = ws / "older.md"
        newer = ws / "newer.md"
        older.write_text("---\nlast_reviewed: 2023-05-01\n---\n# Grid Plan\nGrid telemetry rollout plan summary.\n")
        newer.write_text("---\nlast_reviewed: 2026-08-15\n---\n# Grid Plan\nGrid telemetry rollout plan summary.\n")
        # Give `older` a NEWER filesystem mtime so only doc_date can rank `newer` first
        os.utime(newer, (1700000000, 1700000000))
        os.utime(older, (1790000000, 1790000000))
        c = self._cfg()
        try:
            core.build(c, verbose=False)
            a = argparse.Namespace(queries=["Grid telemetry rollout plan"], within="", since=None, all_terms=False, n=5, recent=True)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli.cmd_find(c, a)
            out = buf.getvalue()
            self.assertLess(out.index("newer.md"), out.index("older.md"))
        finally:
            c.close()

    def test_pdf_ocr_cmd_hook(self):
        try:
            import fitz  # type: ignore
        except ImportError:
            self.skipTest("fitz not installed")
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        pdf_p = ws / "scan.pdf"
        doc = fitz.open()
        doc.new_page()  # blank image-only page with no text layer
        doc.save(str(pdf_p))
        doc.close()

        # Without ocr_cmd: flagged as scanned
        secs0, meta0 = office.pdf_sections(pdf_p)
        self.assertTrue(meta0["scanned"])
        self.assertIn("OCR required", secs0[0][3])

        # With mock ocr_cmd: OCR stdout is indexed and searchable
        mock_cmd = [sys.executable, "-c", "import sys; print('Transformer maintenance inspection log voltage 138kV ' + sys.argv[1])", "{path}"]
        c = self._cfg(office_pdf=True, pdf_ocr_cmd=mock_cmd)
        try:
            core.build(c, verbose=False)
            out = self._find(c, "Transformer maintenance inspection log 138kV")
            self.assertIn("scan.pdf", out)
            row = c.execute("select scanned from doc_meta m join docs d on d.id=m.doc where d.path=?", (str(pdf_p),)).fetchone()
            self.assertEqual(row[0], 0)
        finally:
            c.close()


    def test_prose_txt_bulk_exemption_and_kind(self):
        ws = Path(self.t) / "ws"
        prose_dir = ws / "messages"
        log_dir = ws / "logs"
        essay_dir = ws / "essays"
        prose_dir.mkdir(parents=True)
        log_dir.mkdir(parents=True)
        essay_dir.mkdir(parents=True)
        body_lines = [
            "Subject: Quarterly scheduling update for regional field teams",
            "From: Jordan Lee",
            "Summary: Please confirm availability for the maintenance review next Tuesday morning.",
            "We need all team leads to share updated inspection checklists before the noon briefing.",
            "Additional notes on equipment readiness and safety briefings are attached in the shared folder.",
        ]
        essay_lines = [
            "The morning fog drifted slowly across the harbor while fishermen checked their nets along the pier.",
            "Wooden boats knocked softly against weathered pilings as gulls circled above the breakwater.",
            "Inside the bakery on the corner, warm loaves cooled on steel racks beside glass jars of flour.",
            "A faint bell chimed somewhere uphill, signaling the opening of the small coastal market square.",
            "Shops lifted their shutters one by one while delivery carts rattled over damp cobblestones.",
        ]
        for i in range(60):
            (prose_dir / f"msg_{i:03d}.txt").write_text("\n".join(body_lines) + f"\nRef note {i}: alpha cobalt.\n")
            (log_dir / f"run_{i:03d}.txt").write_text(
                "\n".join(f"2026-01-01T12:00:{j:02d}Z INFO worker={i} status=ok" for j in range(10)) + "\n"
            )
            (essay_dir / f"essay_{i:03d}.txt").write_text("\n".join(essay_lines) + f"\nParagraph {i} ends quietly.\n")
        c = self._cfg()
        try:
            core.build(c, verbose=False)
            core.load_docs(c)
            paths = {p for (p,) in c.execute("select path from docs")}
            self.assertEqual(sum("/messages/" in p for p in paths), 60)
            self.assertEqual(sum("/logs/" in p for p in paths), 0)
            self.assertEqual(sum("/essays/" in p for p in paths), 0)
            sample_prose = str(prose_dir / "msg_000.txt")
            self.assertEqual(core.kind_of(sample_prose), "doc")
            self.assertEqual(core.kind_of(str(log_dir / "run_000.txt")), "data")
            # Prose .txt must NOT be multiplied by DATA_DEMOTE on prose queries
            md_doc = ws / "other.md"
            md_doc.write_text("# Other\nQuarterly scheduling update for regional field teams.\n")
            core.build(c, verbose=False)
            ranked, _ = core.rank_many(c, ["quarterly scheduling maintenance review inspection checklists"])
            self.assertTrue(ranked and "/messages/" in ranked[0][0])
        finally:
            c.close()

        # Opt-out toggle restores bulk skipping for prose .txt folders
        c_off = self._cfg(bulk_txt_prose=False)
        try:
            core.build(c_off, verbose=False)
            paths_off = {p for (p,) in c_off.execute("select path from docs")}
            self.assertEqual(sum("/messages/" in p for p in paths_off), 0)
        finally:
            c_off.close()

    def test_skipped_pdf_and_legacy_office_recorded(self):
        from unittest import mock

        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        pdf_miss = ws / "audit_PDF-4401.pdf"
        pdf_ok = ws / "notes_PDF-4402.pdf"
        pdf_miss.write_bytes(b"%PDF-1.4\nplaceholder\n")
        pdf_ok.write_bytes(b"%PDF-1.4\nplaceholder\n")
        for ext in (".doc", ".xls", ".ppt"):
            (ws / f"legacy_LEG-5501{ext}").write_bytes(b"binary")

        def fake_pdf(path, max_pages=120, ocr_cmd=None):
            if "4401" in str(path):
                return [], {"skipped": "pdf library not installed", "scanned": False}
            return [("", "Page 1", 1, "Indexed PDF content token zeta99.")], {"scanned": False, "pages": 1}

        c = self._cfg(office_pdf=True, pdf=True)
        try:
            with mock.patch.object(office, "pdf_sections", side_effect=fake_pdf):
                core.build(c, verbose=False)
            docs = {p for (p,) in c.execute("select path from docs")}
            skipped = {p for (p,) in c.execute("select path from skipped_files")}
            self.assertIn(str(pdf_ok), docs)
            self.assertNotIn(str(pdf_ok), skipped)
            self.assertNotIn(str(pdf_miss), docs)
            self.assertIn(str(pdf_miss), skipped)
            for ext in (".doc", ".xls", ".ppt"):
                self.assertIn(str(ws / f"legacy_LEG-5501{ext}"), skipped)
            out = self._find(c, "PDF-4401 audit")
            self.assertIn("audit_PDF-4401.pdf", out)
            out_leg = self._find(c, "LEG-5501 legacy")
            self.assertIn("legacy_LEG-5501.doc", out_leg)
        finally:
            c.close()

    def test_id_links_txt_and_no_prefix_substring_link(self):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True)
        target = ws / "incidents.md"
        citer_txt = ws / "thread.txt"
        target.write_text("# Incidents\n\n### INC-2026-0530 — Firmware withdrawal\nDetails.\n")
        citer_txt.write_text("Follow-up note:\nReviewed INC-2026-0530-9 separately and INC-2026-0530 in detail.\n")
        c_only_longer = ws / "longer.txt"
        c_only_longer.write_text("Discussed INC-2026-0530-9 only.\n")
        c = self._cfg(id_links=True)
        try:
            core.build(c, verbose=False)
            rows_txt = c.execute(
                "select raw, target from links l join docs d on d.id=l.doc where d.path=?",
                (str(citer_txt),),
            ).fetchall()
            self.assertIn(("INC-2026-0530", str(target)), rows_txt)
            rows_longer = c.execute(
                "select raw, target from links l join docs d on d.id=l.doc where d.path=?",
                (str(c_only_longer),),
            ).fetchall()
            self.assertEqual(rows_longer, [])
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main()
