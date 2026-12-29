"""Pure-stdlib OOXML (.docx, .xlsx, .pptx) and optional PDF text extraction for sieve.

No network access, zero required third-party dependencies:
- .docx, .xlsx, .pptx are parsed via stdlib `zipfile` + `xml.etree.ElementTree`.
- .pdf uses optional `fitz` (PyMuPDF) if installed, else `pypdf` if installed; otherwise skipped cleanly.
  Image-only / scanned PDFs (no text layer) emit an explicit marker section so they stay discoverable.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
from pathlib import Path
import re
import shlex
import subprocess
import xml.etree.ElementTree as ET
import zipfile

from .formats import _windows, doc_sections

OFFICE_EXTS = frozenset({".docx", ".xlsx", ".pptx"})
PDF_EXTS = frozenset({".pdf"})
CSV_EXTS = frozenset({".csv", ".tsv"})
BINARY_DOC_EXTS = OFFICE_EXTS | PDF_EXTS
SKIPPED_INTEREST_EXTS = frozenset({".pdf", ".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt", ".csv", ".tsv"})


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _para_text(elem: ET.Element) -> str:
    return "".join(t.text for t in elem.iter() if _local(t.tag) == "t" and t.text).strip()


def _heading_level(p_elem: ET.Element) -> int | None:
    for sub in p_elem.iter():
        if _local(sub.tag) == "pStyle":
            for k, v in sub.attrib.items():
                if _local(k) == "val":
                    lv = v.strip().lower()
                    if lv == "title":
                        return 1
                    m = re.match(r"heading\s*([1-6])$", lv)
                    if m:
                        return int(m.group(1))
    return None


_CAPTION_RE = re.compile(r"\b(?:fig(?:ure)?|table|chart|exhibit|rubric|diagram)\b", re.I)


def _pts_by_idx(parent: ET.Element | None) -> list[tuple[int, str]]:
    if parent is None:
        return []
    pts = []
    for pos, el in enumerate(parent.iter()):
        if _local(el.tag) == "pt":
            raw_idx = el.attrib.get("idx")
            try:
                idx = int(raw_idx) if raw_idx is not None else pos
            except ValueError:
                idx = pos
            v_el = next((x for x in el if _local(x.tag) == "v"), None)
            val = (v_el.text or "").strip() if v_el is not None else ""
            if val != "":
                pts.append((idx, val))
    pts.sort(key=lambda pair: pair[0])
    return pts


def _ooxml_chart_section(name: str, xml_bytes: bytes):
    """Extract title, series, categories, and values from an OOXML chart XML part."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None

    title_parts = []
    chart_el = next((el for el in root.iter() if _local(el.tag) == "chart"), root)
    title_el = next((el for el in chart_el if _local(el.tag) == "title"), None)
    if title_el is not None:
        title_parts = [t.text.strip() for t in title_el.iter() if _local(t.tag) == "t" and t.text and t.text.strip()]
    title = " ".join(title_parts).strip()

    series_rows = []
    for ser in chart_el.iter():
        if _local(ser.tag) != "ser":
            continue
        sname = ""
        tx_el = next((el for el in ser if _local(el.tag) == "tx"), None)
        if tx_el is not None:
            v_tx = next((x.text.strip() for x in tx_el.iter() if _local(x.tag) == "v" and x.text and x.text.strip()), "")
            t_tx = " ".join(x.text.strip() for x in tx_el.iter() if _local(x.tag) == "t" and x.text and x.text.strip())
            sname = v_tx or t_tx
        cat_el = next((el for el in ser if _local(el.tag) == "cat"), None)
        val_el = next((el for el in ser if _local(el.tag) == "val"), None)
        if cat_el is None and val_el is None:
            cat_el = next((el for el in ser if _local(el.tag) == "xVal"), None)
            val_el = next((el for el in ser if _local(el.tag) == "yVal"), None)
        cats = _pts_by_idx(cat_el)
        vals = _pts_by_idx(val_el)
        if not cats and not vals:
            continue
        series_rows.append((sname or f"Series {len(series_rows) + 1}", dict(cats), dict(vals), [k for k, _ in cats], [k for k, _ in vals]))

    if not series_rows and not title:
        return None

    lines = []
    if title:
        lines.append(title)
    if series_rows:
        # Use a clean pipe table when series share aligned category indices/labels
        has_cats = all(bool(r[1]) for r in series_rows)
        if has_cats:
            cat_keys = []
            seen_k = set()
            for _, cmap, _, corder, _ in series_rows:
                for k in corder:
                    if k not in seen_k:
                        seen_k.add(k)
                        cat_keys.append(k)
            cat_labels = {}
            for k in cat_keys:
                for _, cmap, _, _, _ in series_rows:
                    if k in cmap:
                        cat_labels[k] = cmap[k]
                        break
            lines.append(" | ".join(["Category"] + [r[0] for r in series_rows]))
            for k in cat_keys:
                row_vals = [cat_labels.get(k, str(k))] + [r[2].get(k, "") for r in series_rows]
                lines.append(" | ".join(row_vals))
        else:
            for sname, cmap, vmap, corder, vorder in series_rows:
                pairs = []
                keys = corder or vorder
                for k in keys:
                    if k in cmap and k in vmap:
                        pairs.append(f"{cmap[k]}={vmap[k]}")
                    elif k in vmap:
                        pairs.append(vmap[k])
                    elif k in cmap:
                        pairs.append(cmap[k])
                lines.append(f"{sname}: {', '.join(pairs)}")
    body = "\n".join(lines).strip()
    if not body:
        return None
    sec_title = f"Chart: {title[:100]}" if title else f"Chart: {Path(name).stem}"
    return ("", sec_title, 1, body)


def _ooxml_smartart_section(name: str, xml_bytes: bytes):
    """Extract ordered text nodes from an OOXML SmartArt diagram data XML part."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None
    items = []
    seen = set()
    for el in root.iter():
        if _local(el.tag) != "pt":
            continue
        paras = []
        for sub in el.iter():
            if _local(sub.tag) == "p":
                txt = _para_text(sub)
                if txt:
                    paras.append(txt)
        node_txt = " ".join(paras).strip()
        if node_txt and node_txt not in seen:
            seen.add(node_txt)
            items.append(node_txt)
    if not items:
        return None
    return ("", f"SmartArt: {Path(name).stem}", 1, "\n".join(f"- {x}" for x in items))


def _ooxml_extra_sections(zf: zipfile.ZipFile, names: set[str], prefix: str, max_rows: int = 500):
    """Extract embedded charts, SmartArt diagrams, and embedded .xlsx sheets from a docx/pptx zip."""
    extra = []
    chart_names = sorted(n for n in names if re.match(rf"{re.escape(prefix)}/charts/chart\d*\.xml$", n))
    diag_names = sorted(n for n in names if re.match(rf"{re.escape(prefix)}/diagrams/data\d*\.xml$", n))
    embed_names = sorted(n for n in names if re.match(rf"{re.escape(prefix)}/embeddings/.+\.xlsx$", n, re.I))

    n_charts = 0
    for cn in chart_names:
        try:
            sec = _ooxml_chart_section(cn, zf.read(cn))
        except (OSError, KeyError):
            sec = None
        if sec is not None:
            extra.append(sec)
            n_charts += 1

    n_smartart = 0
    for dn in diag_names:
        try:
            sec = _ooxml_smartart_section(dn, zf.read(dn))
        except (OSError, KeyError):
            sec = None
        if sec is not None:
            extra.append(sec)
            n_smartart += 1

    n_embeds = 0
    for en in embed_names:
        try:
            raw = zf.read(en)
            with zipfile.ZipFile(io.BytesIO(raw)) as ezf:
                esecs = _xlsx_sections_from_zip(ezf, max_rows=max_rows, sheet_prefix=f"Embedded ({Path(en).stem}): ")
                if esecs:
                    extra.extend(esecs)
                    n_embeds += 1
        except (zipfile.BadZipFile, OSError, KeyError):
            continue

    return extra, {"ooxml_charts": n_charts, "ooxml_smartart": n_smartart, "ooxml_embeddings": n_embeds}


def docx_sections(path: str | Path):
    """Extract sections [(crumb, title, line, body)] from a .docx file, walking body children
    so table paragraphs are emitted once as pipe-separated rows, plus embedded charts/SmartArt/xlsx."""
    p = Path(path)
    extra_secs = []
    extra_meta = {"ooxml_charts": 0, "ooxml_smartart": 0, "ooxml_embeddings": 0}
    try:
        with zipfile.ZipFile(p) as zf:
            names = set(zf.namelist())
            if "word/document.xml" not in names:
                return [], {"skipped": "invalid docx"}
            xml_bytes = zf.read("word/document.xml")
            extra_secs, extra_meta = _ooxml_extra_sections(zf, names, "word")
    except (zipfile.BadZipFile, OSError, KeyError):
        return [], {"skipped": "unreadable docx"}
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return [], {"skipped": "invalid docx xml"}

    body = next((el for el in root.iter() if _local(el.tag) == "body"), root)
    nodes = []  # [title, line, level, [text lines]]
    cur = ["(top)", 1, 99, []]
    line_no = 0
    for child in list(body):
        tag = _local(child.tag)
        if tag == "p":
            txt = _para_text(child)
            if not txt:
                continue
            line_no += 1
            lvl = _heading_level(child)
            if lvl is not None:
                if cur[3] or cur[0] != "(top)":
                    nodes.append(cur)
                cur = [txt[:120], line_no, lvl, [txt]]
            else:
                cur[3].append(txt)
        elif tag == "tbl":
            for tr in child:
                if _local(tr.tag) != "tr":
                    continue
                cells = []
                for tc in tr:
                    if _local(tc.tag) != "tc":
                        continue
                    parts = [_para_text(cp) for cp in tc.iter() if _local(cp.tag) == "p"]
                    cells.append(" ".join(x for x in parts if x))
                row_txt = " | ".join(cells).strip()
                if row_txt:
                    line_no += 1
                    cur[3].append(row_txt)
    if cur[3] or cur[0] != "(top)":
        nodes.append(cur)

    out, stack = [], []
    for title, ln, level, lines in nodes:
        text_body = "\n".join(lines).strip()
        if title == "(top)" and not text_body:
            continue
        while stack and stack[-1][1] >= level:
            stack.pop()
        out.append((" > ".join(t for t, _ in stack), title, ln, text_body))
        stack.append((title, level))
    out.extend(extra_secs)
    secs = _windows(out, line_no) or [("", "(top)", 1, "")]
    meta = {"scanned": False}
    meta.update(extra_meta)
    return secs, meta


def _col_index(ref: str) -> int:
    m = re.match(r"([A-Z]+)", ref or "")
    if not m:
        return 0
    idx = 0
    for ch in m.group(1):
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _xlsx_sections_from_zip(zf: zipfile.ZipFile, max_rows: int = 500, sheet_prefix: str = "Sheet: ", chunk_rows: int = 25):
    """Extract section tuples [(crumb, title, line, body)] from an opened .xlsx ZipFile."""
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names and not any(re.match(r"xl/worksheets/sheet\d+\.xml$", n) for n in names):
        return None
    shared = []
    if "xl/sharedStrings.xml" in names:
        try:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.iter():
                if _local(si.tag) == "si":
                    shared.append("".join(t.text for t in si.iter() if _local(t.tag) == "t" and t.text))
        except ET.ParseError:
            shared = []
    rels = {}
    if "xl/_rels/workbook.xml.rels" in names:
        try:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if tgt and not tgt.startswith("xl/"):
                    tgt = "xl/" + tgt
                if rid and tgt:
                    rels[rid] = tgt
        except ET.ParseError:
            rels = {}
    sheet_specs = []
    if "xl/workbook.xml" in names:
        try:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for sh in wb_root.iter():
                if _local(sh.tag) == "sheet":
                    sname = sh.attrib.get("name", "Sheet")
                    rid = next((v for k, v in sh.attrib.items() if _local(k) == "id"), None)
                    target = rels.get(rid or "", "")
                    if target in names:
                        sheet_specs.append((sname, target))
        except ET.ParseError:
            sheet_specs = []
    if not sheet_specs:
        sheet_specs = [(Path(n).stem, n) for n in sorted(names)
                       if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]

    out = []
    for sname, spath in sheet_specs:
        try:
            sroot = ET.fromstring(zf.read(spath))
        except ET.ParseError:
            continue
        rows = []
        truncated = False
        for row in sroot.iter():
            if _local(row.tag) != "row":
                continue
            if len(rows) >= max_rows:
                truncated = True
                break
            cells = {}
            for c in row:
                if _local(c.tag) != "c":
                    continue
                ci = _col_index(c.attrib.get("r", ""))
                ctype = c.attrib.get("t", "")
                val = ""
                if ctype == "s":
                    v_el = next((x for x in c if _local(x.tag) == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        try:
                            idx = int(v_el.text)
                            val = shared[idx] if 0 <= idx < len(shared) else v_el.text
                        except ValueError:
                            val = v_el.text
                elif ctype == "inlineStr":
                    val = "".join(t.text for t in c.iter() if _local(t.tag) == "t" and t.text)
                else:
                    v_el = next((x for x in c if _local(x.tag) == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        val = v_el.text
                if val != "":
                    cells[ci] = val
            if cells:
                max_c = max(cells)
                rows.append(" | ".join(cells.get(i, "") for i in range(max_c + 1)))
        if not rows:
            continue
        if len(rows) <= chunk_rows:
            if truncated:
                rows.append(f"[truncated after {max_rows} rows]")
            out.append(("", f"{sheet_prefix}{sname}", 1, "\n".join(rows).strip()))
        else:
            header_row = rows[0]
            data_rows = rows[1:]
            for start_idx in range(0, len(data_rows), chunk_rows):
                chunk = data_rows[start_idx:start_idx + chunk_rows]
                r_start = start_idx + 2
                r_end = start_idx + 1 + len(chunk)
                lines = [header_row] + chunk
                if truncated and start_idx + chunk_rows >= len(data_rows):
                    lines.append(f"[truncated after {max_rows} rows]")
                out.append(("", f"{sheet_prefix}{sname} · rows {r_start}-{r_end}", r_start, "\n".join(lines).strip()))
    return out


def xlsx_sections(path: str | Path, max_rows: int = 500, chunk_rows: int = 25):
    """Extract header-repeating row-chunk sections per sheet from an .xlsx workbook."""
    p = Path(path)
    try:
        with zipfile.ZipFile(p) as zf:
            out = _xlsx_sections_from_zip(zf, max_rows=max_rows, sheet_prefix="Sheet: ", chunk_rows=chunk_rows)
            if out is None:
                return [], {"skipped": "invalid xlsx"}
    except (zipfile.BadZipFile, OSError, KeyError):
        return [], {"skipped": "unreadable xlsx"}
    secs = _windows(out, 0) or [("", "(empty workbook)", 1, "")]
    return secs, {"scanned": False}


def pptx_sections(path: str | Path):
    """Extract one section per slide (plus speaker notes and embedded charts/SmartArt/xlsx) from a .pptx deck."""
    p = Path(path)
    extra_secs = []
    extra_meta = {"ooxml_charts": 0, "ooxml_smartart": 0, "ooxml_embeddings": 0}
    try:
        with zipfile.ZipFile(p) as zf:
            names = set(zf.namelist())
            slide_names = [n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)]
            if not slide_names:
                return [], {"skipped": "invalid pptx"}
            slide_names.sort(key=lambda n: int(re.search(r"slide(\d+)\.xml$", n).group(1)))
            out = []
            for sname in slide_names:
                num = int(re.search(r"slide(\d+)\.xml$", sname).group(1))
                try:
                    root = ET.fromstring(zf.read(sname))
                except ET.ParseError:
                    continue
                lines = []
                for el in root.iter():
                    if _local(el.tag) == "p":
                        txt = _para_text(el)
                        if txt:
                            lines.append(txt)
                notes_name = f"ppt/notesSlides/notesSlide{num}.xml"
                if notes_name in names:
                    try:
                        nroot = ET.fromstring(zf.read(notes_name))
                        nlines = [_para_text(el) for el in nroot.iter() if _local(el.tag) == "p"]
                        nlines = [x for x in nlines if x]
                        if nlines:
                            lines.append("Notes: " + " ".join(nlines))
                    except ET.ParseError:
                        pass
                body = "\n".join(lines).strip()
                title = f"Slide {num}: {lines[0][:80]}" if lines else f"Slide {num}"
                if body:
                    out.append(("", title, num, body))
            extra_secs, extra_meta = _ooxml_extra_sections(zf, names, "ppt")
            out.extend(extra_secs)
    except (zipfile.BadZipFile, OSError, KeyError):
        return [], {"skipped": "unreadable pptx"}
    secs = _windows(out, 0) or [("", "(empty presentation)", 1, "")]
    meta = {"scanned": False}
    meta.update(extra_meta)
    return secs, meta


def _rect_overlap(a, b, margin: float = 0.0) -> bool:
    return (
        a[0] - margin <= b[2]
        and b[0] - margin <= a[2]
        and a[1] - margin <= b[3]
        and b[1] - margin <= a[3]
    )


def _overlap_area(a, b) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _is_chromatic(rgb) -> tuple[float, float, float] | None:
    if not rgb or len(rgb) != 3:
        return None
    try:
        vals = (float(rgb[0]), float(rgb[1]), float(rgb[2]))
    except (TypeError, ValueError):
        return None
    if max(vals) - min(vals) <= 0.12:
        return None
    return (round(vals[0], 1), round(vals[1], 1), round(vals[2], 1))


def _pdf_nearby_text(blocks, bbox, max_dist: float = 65.0) -> str:
    """Return the nearest caption (preferred) or nearby text block within max_dist pt above/below bbox."""
    x0, y0, x1, y1 = bbox
    cands = []
    for blk in blocks:
        if len(blk) < 7 or blk[6] != 0:
            continue
        bx0, by0, bx1, by1, btxt = blk[0], blk[1], blk[2], blk[3], blk[4]
        txt = " ".join(str(btxt or "").split())
        if not txt:
            continue
        # Horizontal overlap / nearness
        if bx1 < x0 - 25 or bx0 > x1 + 25:
            continue
        if by1 <= y0:
            dist = y0 - by1
        elif by0 >= y1:
            dist = by0 - y1
        else:
            # Slightly overlapping/inside caption; treat as distance 0 only if short
            dist = 0.0
        if dist <= max_dist:
            is_cap = bool(_CAPTION_RE.search(txt))
            cands.append((0 if is_cap else 1, dist, txt[:140]))
    if not cands:
        return ""
    cands.sort(key=lambda t: (t[0], t[1]))
    return cands[0][2]


def _pdf_page_visuals(doc, page, page_num: int, xref_sha_cache: dict, blocks=None) -> list[dict]:
    """Detect actually placed raster images and non-trivial vector graphic clusters on a PDF page."""
    regions = []
    if blocks is None:
        try:
            blocks = page.get_text("blocks")
        except Exception:
            blocks = []

    # 1. Raster image placements (use get_image_info, never get_images, to avoid phantom shared XObjects)
    raster_bboxes = []
    try:
        infos = page.get_image_info(xrefs=True)
    except Exception:
        infos = []
    for info in infos:
        bbox = info.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        x0, y0, x1, y1 = (float(v) for v in bbox)
        if (x1 - x0) < 24 or (y1 - y0) < 24:
            continue
        xref = int(info.get("xref") or 0)
        sha = ""
        if xref > 0:
            if xref not in xref_sha_cache:
                try:
                    xb = doc.extract_image(xref)
                    xref_sha_cache[xref] = hashlib.sha256(xb["image"]).hexdigest()[:16] if xb and xb.get("image") else ""
                except Exception:
                    xref_sha_cache[xref] = ""
            sha = xref_sha_cache[xref]
        rb = [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]
        raster_bboxes.append(rb)
        regions.append({
            "page": page_num,
            "kind": "raster",
            "bbox": rb,
            "img_sha": sha,
            "repeated": False,
            "nearby": _pdf_nearby_text(blocks, rb),
        })

    # 2. Vector graphic clusters (rubric grids, Harvey balls, SmartArt, vector charts)
    try:
        drawings = page.get_drawings()
    except Exception:
        drawings = []
    if drawings:
        pw, ph = float(page.rect.width or 1.0), float(page.rect.height or 1.0)
        filtered = []
        for d in drawings:
            r = d.get("rect")
            if r is None:
                continue
            rw, rh = float(r.width), float(r.height)
            if rw < 0 and rh < 0:
                continue
            if rw > pw * 0.92 and rh > ph * 0.92:
                continue
            if rw < 2 and rh < 2:
                continue
            if (r.y1 < ph * 0.07 or r.y0 > ph * 0.93) and rh < 25:
                continue
            filtered.append((d, (float(r.x0), float(r.y0), float(r.x1), float(r.y1))))

        n = len(filtered)
        if n:
            parent = list(range(n))

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            def union(a, b):
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[ra] = rb

            for i in range(n):
                bi = filtered[i][1]
                for j in range(i + 1, n):
                    if _rect_overlap(bi, filtered[j][1], margin=8.0):
                        union(i, j)

            groups = {}
            for i in range(n):
                groups.setdefault(find(i), []).append(filtered[i])

            for members in groups.values():
                bx0 = min(m[1][0] for m in members)
                by0 = min(m[1][1] for m in members)
                bx1 = max(m[1][2] for m in members)
                by1 = max(m[1][3] for m in members)
                cw, ch = bx1 - bx0, by1 - by0
                if cw < 60 or ch < 40:
                    continue
                curves = 0
                diagonals = 0
                chromatic = set()
                for d, _rect in members:
                    cf = _is_chromatic(d.get("fill"))
                    if cf is not None:
                        chromatic.add(cf)
                    cs = _is_chromatic(d.get("color"))
                    if cs is not None:
                        chromatic.add(cs)
                    for item in d.get("items") or ():
                        op = item[0]
                        if op == "c":
                            curves += 1
                        elif op == "l" and len(item) >= 3:
                            p1, p2 = item[1], item[2]
                            if abs(p1.x - p2.x) > 4 and abs(p1.y - p2.y) > 4:
                                diagonals += 1
                cb = [round(bx0, 1), round(by0, 1), round(bx1, 1), round(by1, 1)]
                # Skip top full-width cover banners (e.g. title strip + small brand logo)
                if bx0 <= 2.0 and by0 <= 2.0 and cw >= pw * 0.92 and ch <= ph * 0.38:
                    continue
                if not (curves >= 4 or diagonals >= 3 or len(chromatic) >= 3 or (len(chromatic) >= 2 and ch >= 70)):
                    continue
                c_area = max(cw * ch, 1.0)
                if any(_overlap_area(cb, rb) / c_area > 0.6 for rb in raster_bboxes):
                    continue
                regions.append({
                    "page": page_num,
                    "kind": "vector_graphic",
                    "bbox": cb,
                    "img_sha": "",
                    "repeated": False,
                    "nearby": _pdf_nearby_text(blocks, cb),
                })

    return regions


def _format_visual_stub(page_num: int, regs: list[dict]) -> str:
    counts = {}
    first_nearby = ""
    for r in regs:
        k = r["kind"]
        counts[k] = counts.get(k, 0) + 1
        if not first_nearby and r.get("nearby"):
            first_nearby = r["nearby"]
    kinds_summary = ", ".join(f"{cnt} {k}" for k, cnt in sorted(counts.items()))
    nearby_part = f' — nearby: "{first_nearby}"' if first_nearby else ""
    return f"[visual: {len(regs)} unextracted graphic(s) on p. {page_num} ({kinds_summary}){nearby_part}]"


def _run_ocr_cmd(ocr_cmd, pdf_path: Path) -> str:
    """Invoke an opt-in external OCR command on an image-only PDF. Returns stripped stdout or ''."""
    if not ocr_cmd:
        return ""
    if isinstance(ocr_cmd, str):
        tokens = shlex.split(ocr_cmd)
    elif isinstance(ocr_cmd, (list, tuple)):
        tokens = [str(x) for x in ocr_cmd]
    else:
        return ""
    if not tokens:
        return ""
    p_str = str(pdf_path)
    if any("{path}" in t for t in tokens):
        argv = [t.replace("{path}", p_str) for t in tokens]
    else:
        argv = tokens + [p_str]
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    if res.returncode != 0:
        return ""
    return (res.stdout or "").strip()


def csv_sections(path: str | Path, chunk_rows: int = 25):
    """Extract header-repeating row-chunk sections from a small CSV/TSV file using stdlib csv."""
    p = Path(path)
    delim = "\t" if p.suffix.lower() == ".tsv" else ","
    raw_rows = []
    try:
        with p.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh, delimiter=delim)
            for row in reader:
                if any(str(c).strip() for c in row):
                    raw_rows.append([str(c).strip() for c in row])
    except (OSError, csv.Error):
        return [], {"skipped": "unreadable csv", "scanned": False}
    if not raw_rows:
        return [("", f"{p.stem} (empty)", 1, "(empty table)")], {"scanned": False, "rows": 0}
    header = raw_rows[0]
    header_line = " | ".join(header)[:500]
    data_rows = raw_rows[1:]
    if not data_rows:
        return [("", f"{p.stem} (header only)", 1, f"Columns: {header_line}")], {"scanned": False, "rows": 0}
    step = max(1, int(chunk_rows))
    out = []
    for i in range(0, len(data_rows), step):
        chunk = data_rows[i:i + step]
        start_row = i + 2   # 1-indexed file line (header is row 1)
        end_row = start_row + len(chunk) - 1
        row_lines = [" | ".join(r)[:500] for r in chunk]
        body = f"Columns: {header_line}\n" + "\n".join(row_lines)
        out.append(("", f"{p.stem} (rows {start_row}-{end_row})", start_row, body))
    return out, {"scanned": False, "rows": len(data_rows)}


def pdf_sections(path: str | Path, max_pages: int = 120, ocr_cmd=None):
    """Extract per-page sections and visual inventory from a PDF via optional `fitz` (PyMuPDF) or `pypdf`."""
    p = Path(path)
    pages_text = []
    visual_regions = []
    n_pages = 0
    used_fitz = False
    try:
        import fitz  # type: ignore
        used_fitz = True
        doc = fitz.open(str(p))
        try:
            n_pages = len(doc)
            xref_sha_cache = {}
            for i in range(min(n_pages, max_pages)):
                page = doc[i]
                txt = (page.get_text("text") or "").strip()
                pages_text.append((i + 1, txt))
                try:
                    blocks = page.get_text("blocks")
                except Exception:
                    blocks = []
                visual_regions.extend(_pdf_page_visuals(doc, page, i + 1, xref_sha_cache, blocks=blocks))
        finally:
            doc.close()
    except ImportError:
        try:
            from pypdf import PdfReader  # type: ignore
            reader = PdfReader(str(p))
            n_pages = len(reader.pages)
            for i in range(min(n_pages, max_pages)):
                pages_text.append((i + 1, (reader.pages[i].extract_text() or "").strip()))
        except ImportError:
            return [], {"skipped": "pdf library not installed", "scanned": False, "visual_regions": [], "visual_count": 0}
        except Exception:
            return [], {"skipped": "unreadable pdf", "scanned": False, "visual_regions": [], "visual_count": 0}
    except Exception:
        return [], {"skipped": "unreadable pdf", "scanned": False, "visual_regions": [], "visual_count": 0}

    # Within-PDF repetition tagging for logos/headers/footers (>= 3 distinct pages)
    sha_pages = {}
    for r in visual_regions:
        s = r.get("img_sha")
        if s:
            sha_pages.setdefault(s, set()).add(r["page"])
    repeated_shas = {s for s, pgs in sha_pages.items() if len(pgs) >= 3}

    by_page = {}
    for r in visual_regions:
        if r.get("img_sha") in repeated_shas:
            r["repeated"] = True
        by_page.setdefault(r["page"], []).append(r)

    for pg in sorted(by_page):
        for idx, r in enumerate(by_page[pg], 1):
            r["region_idx"] = idx

    active_by_page = {pg: [r for r in regs if not r["repeated"]] for pg, regs in by_page.items()}
    visual_count = sum(len(regs) for regs in active_by_page.values())

    if n_pages == 0:
        return [("", "(empty PDF)", 1, "")], {"scanned": False, "pages": 0, "visual_regions": [], "visual_count": 0}

    base_meta = {"pages": n_pages, "visual_regions": visual_regions, "visual_count": visual_count}
    if all(len(t) < 20 for _, t in pages_text):
        ocr_text = _run_ocr_cmd(ocr_cmd, p) if ocr_cmd else ""
        if len(ocr_text) >= 20:
            base_meta["scanned"] = False
            base_meta["ocr"] = True
            return _windows([("", "Page 1 (OCR)", 1, ocr_text)], n_pages) or [("", "Page 1 (OCR)", 1, ocr_text)], base_meta
        msg = f"[image-only PDF: {n_pages} page(s) with no extractable text layer; OCR required]"
        base_meta["scanned"] = True
        return [("", "Page 1 (image-only / OCR required)", 1, msg)], base_meta

    out = []
    for pg, txt in pages_text:
        active = active_by_page.get(pg) or []
        if len(txt) < 20 and active:
            stub = _format_visual_stub(pg, active)
            body = f"[page-image: page {pg} has no extractable text layer; visual/OCR extraction required]\n{stub}"
            out.append(("", f"Page {pg} (image-only / OCR required)", pg, body))
        elif txt:
            body = f"{txt}\n{_format_visual_stub(pg, active)}" if active else txt
            out.append(("", f"Page {pg}", pg, body))
        elif used_fitz and active:
            out.append(("", f"Page {pg}", pg, _format_visual_stub(pg, active)))

    secs = _windows(out, n_pages) or [("", "Page 1", 1, "")]
    base_meta["scanned"] = False
    return secs, base_meta


def read_document(path: str | Path, ocr_cmd=None):
    """Unified reader: returns (text, sections, meta) for plain-text, Office (.docx/.xlsx/.pptx), .pdf, or .csv/.tsv files."""
    p = str(path)
    ext = os.path.splitext(p)[1].lower()
    if ext == ".docx":
        secs, meta = docx_sections(p)
        text = "\n\n".join(b for _, _, _, b in secs)
        return text, secs, meta
    if ext == ".xlsx":
        secs, meta = xlsx_sections(p)
        text = "\n\n".join(b for _, _, _, b in secs)
        return text, secs, meta
    if ext == ".pptx":
        secs, meta = pptx_sections(p)
        text = "\n\n".join(b for _, _, _, b in secs)
        return text, secs, meta
    if ext == ".pdf":
        secs, meta = pdf_sections(p, ocr_cmd=ocr_cmd)
        text = "\n\n".join(b for _, _, _, b in secs)
        return text, secs, meta
    if ext in CSV_EXTS:
        secs, meta = csv_sections(p)
        text = "\n\n".join(b for _, _, _, b in secs)
        return text, secs, meta
    text = Path(p).read_text(encoding="utf-8", errors="replace")
    return text, doc_sections(p, text), {"scanned": False}
