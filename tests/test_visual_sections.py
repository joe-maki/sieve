"""Remediation tests for Track S2:
- Contract A visual region hashing (`crop_sha` on unscaled pix.samples, unified 130 pt / 600 char context_sha)
- `visual.build(..., full=True, limit=1)` manifest preservation ([4b])
- `visual.sync_doc()` stripping `[visual: N unextracted graphic(s)...]` markers from covered native page FTS rows
- `sieve tree` / `sieve show FILE '#(M+1)'` addressing visual-extract sections ([4a])
- `gaps.file_lines()` / `gaps.gaps()` reading binary PDFs via `office.read_document` ([6])
- `routes.store_path()` isolation, default `min_finds=30`, and `within`/`since` filtering
- `discover._lock()` raising RuntimeError when lock is busy
- SQL LIKE wildcard escaping (`%`, `_`, `\\`) in `cli.cmd_doctor` / `cli.cmd_stale`
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import hashlib
import io
import json
import math
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, discover, gaps, office, routes, visual  # noqa: E402


def _png_bytes(w: int, h: int, rgb: tuple[int, int, int]) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), rgb)
    draw = ImageDraw.Draw(img)
    draw.rectangle([6, 6, w - 7, h - 7], outline=(20, 20, 20), width=3)
    draw.line([0, 0, w, h], fill=(240, 240, 240), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _reference_contract_a(pdf_path: Path, page_num: int, bbox: list[float], dpi: int = 200, pad: float = 12.0):
    import fitz
    cap_re = re.compile(r"^(?:fig(?:ure)?|table|chart|exhibit|slide|source|note)\b", re.I)
    doc = fitz.open(str(pdf_path))
    try:
        page = doc[int(page_num) - 1]
        pr = page.rect
        x0, y0, x1, y1 = [round(float(v), 1) for v in bbox]
        clip = fitz.Rect(
            max(pr.x0, x0 - pad),
            max(pr.y0, y0 - pad),
            min(pr.x1, x1 + pad),
            min(pr.y1, y1 + pad),
        )
        pix = page.get_pixmap(dpi=int(dpi), clip=clip, alpha=False)
        crop_sha = hashlib.sha256(pix.samples).hexdigest()[:16]
        blocks = page.get_text("blocks")
        items = []
        for b in blocks:
            if (b[6] if len(b) > 6 else 0) != 0:
                continue
            txt = " ".join(str(b[4]).split()).strip()
            if not txt:
                continue
            bx0, by0, bx1, by1 = float(b[0]), float(b[1]), float(b[2]), float(b[3])
            dx = max(0.0, bx0 - x1, x0 - bx1)
            dy = max(0.0, by0 - y1, y0 - by1)
            dist = math.hypot(dx, dy)
            if dist <= 130.0:
                items.append((0 if cap_re.search(txt) else 1, round(dist, 1), round(by0, 1), txt))
        items.sort(key=lambda t: (t[0], t[1], t[2]))
        seen = set()
        parts = []
        for _, _, _, txt in items:
            if txt not in seen:
                seen.add(txt)
                parts.append(txt)
        ctx = "\n".join(parts)[:600].strip()
        ctx_norm = " ".join(ctx.split()).strip()
        ctx_sha = hashlib.sha256(ctx_norm.encode("utf-8")).hexdigest()[:16] if ctx_norm else ""
        return crop_sha, ctx, ctx_sha
    finally:
        doc.close()


def _make_two_region_pdf(path: Path) -> None:
    import fitz
    doc = fitz.open()
    pg = doc.new_page(width=612, height=792)
    pg.insert_text((72, 60), "Board Quarterly Summary")
    pg.insert_text((72, 95), "Figure 1: Revenue Mix")
    pg.insert_image(fitz.Rect(72, 105, 420, 265), stream=_png_bytes(320, 160, (30, 100, 180)))
    pg.insert_text((72, 395), "Table 2: Vendor Matrix")
    pg.insert_image(fitz.Rect(72, 410, 420, 570), stream=_png_bytes(320, 160, (180, 70, 50)))
    doc.save(str(path))
    doc.close()


def _make_fake_vis_cmd(tmp_dir: Path, tag_file: Path) -> list[str]:
    script = tmp_dir / "fake_vis_s2.py"
    script.write_text(
        f"import json, pathlib, sys\n"
        f"payload = json.loads(sys.stdin.read())\n"
        f"tag = pathlib.Path({str(tag_file)!r}).read_text().strip()\n"
        f"ctx = payload.get('context', '')\n"
        f"print(json.dumps({{\n"
        f"    'decorative': False,\n"
        f"    'region_type': 'chart',\n"
        f"    'complexity_tier': 'standard',\n"
        f"    'search_summary': f'VIS_{{tag}} ' + ctx[:40],\n"
        f"    'extracted_markdown': f'| Key | Val |\\n| --- | --- |\\n| {{tag}} | 42.5 |',\n"
        f"    'extracted_json': None,\n"
        f"    'abstained': False,\n"
        f"}}))\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


class VisualSectionsAndContractsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self._old_cfg = core.CFG
        self._old_home = core.HOME
        core.HOME = self.t
        gaps._FILE_LINES.clear()
        gaps._TEXT.clear()
        routes._ROUTE_CACHE.clear()

    def tearDown(self):
        core.CFG = self._old_cfg
        core.HOME = self._old_home
        gaps._FILE_LINES.clear()
        gaps._TEXT.clear()
        routes._ROUTE_CACHE.clear()
        self.tmp.cleanup()

    def _cfg(self, **extra):
        ws = Path(self.t) / "ws"
        ws.mkdir(parents=True, exist_ok=True)
        cfg_p = Path(self.t) / "config.json"
        data = {
            "roots": [str(ws)],
            "index": os.path.join(self.t, "index.sqlite"),
            "records_graphs": [],
            "semantic": False,
            "office_pdf": True,
            "usage_log": False,
        }
        data.update(extra)
        cfg_p.write_text(json.dumps(data), encoding="utf-8")
        core.reload(str(cfg_p))
        return core.connect()[0], ws

    def test_contract_a_hashes_large_region_and_empty_context(self):
        try:
            import fitz  # noqa: F401
            from PIL import Image
        except ImportError:
            self.skipTest("fitz/PIL not installed")
        pdf_p = Path(self.t) / "large.pdf"
        doc = fitz.open()
        pg = doc.new_page(width=612, height=792)
        pg.insert_text((72, 65), "Regular body text near chart")
        pg.insert_text((72, 92), "Figure 7: Unscaled Hash Check")
        pg.insert_image(fitz.Rect(50, 110, 560, 680), stream=_png_bytes(510, 570, (45, 130, 90)))
        pg2 = doc.new_page(width=612, height=792)
        pg2.insert_image(fitz.Rect(100, 100, 450, 450), stream=_png_bytes(350, 350, (90, 90, 150)))
        doc.save(str(pdf_p))
        doc.close()

        bbox = [50.14, 110.26, 560.38, 680.42]
        exp_crop, exp_ctx, exp_ctx_sha = _reference_contract_a(pdf_p, 1, bbox, dpi=200, pad=12.0)
        png_bytes, got_crop, got_ctx, got_ctx_sha = visual.crop_region(pdf_p, 1, bbox, dpi=200, pad=12.0, max_side=512)
        # Ensure thumbnail actually downscaled the PNG (< 512) while crop_sha stayed unscaled.
        img = Image.open(io.BytesIO(png_bytes))
        self.assertLessEqual(max(img.width, img.height), 512)
        self.assertEqual(got_crop, exp_crop)
        self.assertEqual(got_ctx, exp_ctx)
        self.assertEqual(got_ctx_sha, exp_ctx_sha)
        # Caption sorts before non-caption body text
        self.assertTrue(got_ctx.startswith("Figure 7:"))
        # Also verify invariance when max_side differs
        _, got_crop_full, _, _ = visual.crop_region(pdf_p, 1, bbox, dpi=200, pad=12.0, max_side=4096)
        self.assertEqual(got_crop, got_crop_full)

        # Page 2 has no text -> empty context_sha
        exp_crop2, exp_ctx2, exp_ctx_sha2 = _reference_contract_a(pdf_p, 2, [100, 100, 450, 450], dpi=200, pad=12.0)
        _, got_crop2, got_ctx2, got_ctx_sha2 = visual.crop_region(pdf_p, 2, [100, 100, 450, 450], dpi=200, pad=12.0, max_side=512)
        self.assertEqual(got_crop2, exp_crop2)
        self.assertEqual(exp_ctx2, "")
        self.assertEqual(got_ctx2, "")
        self.assertEqual(exp_ctx_sha2, "")
        self.assertEqual(got_ctx_sha2, "")

    def test_full_limit_preserves_manifest_and_strips_visual_stubs(self):
        try:
            import fitz  # noqa: F401
        except ImportError:
            self.skipTest("fitz not installed")
        tag_file = Path(self.t) / "tag.txt"
        tag_file.write_text("RUN1", encoding="utf-8")
        cmd = _make_fake_vis_cmd(Path(self.t), tag_file)
        c, ws = self._cfg(visual={"enabled": True, "backend": "cmd", "cmd": cmd, "escalate": "never"})
        try:
            pdf_p = ws / "two_regs.pdf"
            _make_two_region_pdf(pdf_p)
            core.build(c, verbose=False)

            # Before visual sync, native FTS row contains [visual: ... unextracted graphic(s) on p. 1 ...]
            before_bodies = [b for (b,) in c.execute("select body from fts")]
            self.assertTrue(any("unextracted graphic(s)" in (b or "") for b in before_bodies))

            s1 = visual.build(c, show=lambda *_: None)
            self.assertEqual(s1["extracted"], 2)
            fsha = visual.file_sha256(pdf_p)
            mp = visual._manifest_path(fsha)
            m1 = json.loads(mp.read_text(encoding="utf-8"))
            self.assertEqual(len(m1["regions"]), 2)
            self.assertTrue(all("VIS_RUN1" in r["search_summary"] for r in m1["regions"]))

            # Native page FTS stub must be stripped for covered page 1
            after_native = [
                b for (b,) in c.execute(
                    "select f.body from secs s join fts f on f.rowid=s.id where s.crumb<>?",
                    (visual.DERIVED_CRUMB,),
                )
            ]
            self.assertFalse(any("unextracted graphic(s)" in (b or "") for b in after_native))

            # [4b] --full --limit 1 must refresh only region 1 and preserve region 2
            tag_file.write_text("RUN2", encoding="utf-8")
            s2 = visual.build(c, full=True, limit=1, show=lambda *_: None)
            self.assertEqual(s2["extracted"], 1)
            m2 = json.loads(mp.read_text(encoding="utf-8"))
            self.assertEqual(len(m2["regions"]), 2)
            by_idx = {(r["page"], r["region_idx"]): r for r in m2["regions"]}
            self.assertIn("VIS_RUN2", by_idx[(1, 1)]["search_summary"])
            self.assertIn("VIS_RUN1", by_idx[(1, 2)]["search_summary"])

            # [4a] sieve tree / sieve show on #(M+1) and #(M+2)
            _, native_secs, _ = office.read_document(str(pdf_p))
            m_native = len(native_secs)
            tree_buf = io.StringIO()
            with contextlib.redirect_stdout(tree_buf):
                cli.main(["tree", str(pdf_p)])
            tree_out = tree_buf.getvalue()
            self.assertIn(f"#{m_native + 1}", tree_out)
            self.assertIn(f"#{m_native + 2}", tree_out)
            self.assertIn("unverified", tree_out)

            show_buf = io.StringIO()
            with contextlib.redirect_stdout(show_buf):
                cli.main(["show", str(pdf_p), f"#{m_native + 1}"])
            show_out = show_buf.getvalue()
            self.assertIn("VIS_RUN2", show_out)
            self.assertIn("visual-extract", show_out)
        finally:
            c.close()

    def test_gaps_reads_binary_pdf(self):
        try:
            import fitz  # noqa: F401
        except ImportError:
            self.skipTest("fitz not installed")
        c, ws = self._cfg()
        try:
            pdf_p = ws / "quarterly.pdf"
            doc = fitz.open()
            pg = doc.new_page(width=612, height=792)
            pg.insert_text((72, 72), "Helios quarterly telemetry report achieved 94.6% uptime and 1283 ms p99 latency.")
            doc.save(str(pdf_p))
            doc.close()

            core.build(c, verbose=False)
            core.load_docs(c)
            lines = gaps.file_lines(str(pdf_p))
            self.assertTrue(any("94.6%" in ln for ln in lines), lines)
            res = gaps.gaps(c, ["Helios uptime latency"], seen_text={"Helios quarterly telemetry report achieved 94.6% uptime and 1283 ms p99 latency."})
            self.assertTrue(res["sections"])
            self.assertEqual(res["sections"][0]["path"], str(pdf_p))
            self.assertEqual(res["sections"][0]["state"], "seen")
        finally:
            c.close()

    def test_routes_store_isolation_min_finds_and_filters(self):
        c, ws = self._cfg(routes_show=True)
        try:
            # store_path() must follow CFG.index parent, not core.DEFAULT_INDEX
            self.assertEqual(routes.store_path(), Path(self.t) / "routes.jsonl")
            self.assertNotEqual(routes.store_path(), core.DEFAULT_INDEX.parent / "routes.jsonl")

            # Create two candidate docs in different subdirs and dates
            d_old = ws / "area_alpha" / "old_note.md"
            d_new = ws / "area_beta" / "new_note.md"
            d_shown = ws / "area_alpha" / "shown_note.md"
            for p, txt in (
                (d_old, "# Old Alpha\nWidget benchmark old alpha 2025.\n"),
                (d_new, "# New Beta\nWidget benchmark new beta 2026.\n"),
                (d_shown, "# Shown\nWidget benchmark shown.\n"),
            ):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(txt, encoding="utf-8")
            ts_old = datetime.datetime(2025, 1, 15).timestamp()
            ts_new = datetime.datetime(2026, 6, 15).timestamp()
            os.utime(d_old, (ts_old, ts_old))
            os.utime(d_new, (ts_new, ts_new))
            os.utime(d_shown, (ts_new, ts_new))
            core.build(c, verbose=False)

            sp = routes.store_path()
            base = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc).timestamp()

            def _write_finds(count):
                evs = []
                for k in range(count):
                    fid = f"f_{k}"
                    t_iso = datetime.datetime.fromtimestamp(base + k * 10, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
                    evs.append({
                        "ev": "find", "v": 1, "id": fid, "session": f"s-{k}", "call_ts": t_iso,
                        "wordings": ["widget benchmark"], "shown": [routes.tilde(str(d_shown))], "shown_src": "transcript",
                    })
                    target = d_old if k % 2 == 0 else d_new
                    evs.append({
                        "ev": "open", "v": 1, "find": fid, "doc": routes.tilde(str(target)),
                        "sha": "x", "in_shown": False, "shown_by": "", "cited": True, "open_ts": t_iso,
                    })
                sp.write_text("".join(json.dumps(e) + "\n" for e in evs), encoding="utf-8")
                routes._ROUTE_CACHE.clear()

            # 29 finds -> below default min_finds=30 -> silent
            _write_finds(29)
            self.assertEqual(routes.block(["widget benchmark"], [str(d_shown)], conn=c), ([], []))

            # 30 finds -> fires with both docs
            _write_finds(30)
            lines, picked = routes.block(["widget benchmark"], [str(d_shown)], conn=c)
            self.assertTrue(lines and "PAST ROUTES" in lines[0])
            self.assertEqual(set(picked), {os.path.normpath(str(d_old)), os.path.normpath(str(d_new))})

            # within filter keeps only area_alpha
            _, picked_in = routes.block(["widget benchmark"], [str(d_shown)], within="area_alpha", conn=c)
            self.assertEqual(picked_in, [os.path.normpath(str(d_old))])

            # since ISO string filters out 2025-01-15 doc
            _, picked_since = routes.block(["widget benchmark"], [str(d_shown)], since="2026-01-01", conn=c)
            self.assertEqual(picked_since, [os.path.normpath(str(d_new))])

            # since_ts epoch using doc_meta.doc_date overrides older mtime
            did_old = c.execute("select id from docs where path=?", (str(d_old),)).fetchone()[0]
            c.execute("update doc_meta set doc_date=? where doc=?", (ts_new, did_old))
            c.commit()
            _, picked_dd = routes.block(["widget benchmark"], [str(d_shown)], since_ts=ts_new - 60, conn=c)
            self.assertEqual(set(picked_dd), {os.path.normpath(str(d_old)), os.path.normpath(str(d_new))})
        finally:
            c.close()

    def test_discover_lock_raises_when_busy(self):
        c, _ = self._cfg()
        try:
            lp = str(discover.state_path(core.CFG)) + ".lock"
            Path(lp).parent.mkdir(parents=True, exist_ok=True)
            with open(lp, "a") as holder:
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    with self.assertRaises(RuntimeError) as ctx:
                        with discover._lock(core.CFG, wait=0.05):
                            self.fail("should not enter lock context while busy")
                    self.assertIn("discover lock busy:", str(ctx.exception))
                finally:
                    fcntl.flock(holder, fcntl.LOCK_UN)
        finally:
            c.close()

    def test_doctor_like_escape_with_percent_and_underscore(self):
        r1 = Path(self.t) / "proj_100%"
        r2 = Path(self.t) / "projX100abc"
        (r1 / "a.md").parent.mkdir(parents=True, exist_ok=True)
        (r2 / "b.md").parent.mkdir(parents=True, exist_ok=True)
        (r1 / "a.md").write_text("# A\nSee [x](./x.md).\n", encoding="utf-8")
        (r1 / "x.md").write_text("# X\nOk.\n", encoding="utf-8")
        (r2 / "b.md").write_text("# B\nSee [miss](./gone.md).\n", encoding="utf-8")
        cfg_p = Path(self.t) / "config_like.json"
        cfg_p.write_text(json.dumps({
            "roots": [str(r1), str(r2)],
            "index": os.path.join(self.t, "like.sqlite"),
            "routes_store": os.path.join(self.t, "routes_like.jsonl"),
        }), encoding="utf-8")
        core.reload(str(cfg_p))
        c, _ = core.connect()
        core.build(c, verbose=False)
        c.close()
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": self.t}), mock.patch.object(Path, "home", return_value=Path(self.t)):
            with contextlib.redirect_stdout(buf):
                cli.main(["doctor"])
        out = buf.getvalue()
        # proj_100% has 1/1 (100.0%) resolved, NOT polluted by projX100abc's broken link (0/1)
        self.assertIn("proj_100%: 1/1 (100.0%)", out)
        self.assertIn("projX100abc: 0/1 (0.0%)", out)


if __name__ == "__main__":
    unittest.main()
