"""Optional local CPU/MLX visual extraction sidecar for sieve (decoupled from pure-stdlib core).

Mirrors `semantic.py`:
- Zero required third-party dependencies in `sieve` core.
- Isolated venv (`~/.cache/sieve/visual-venv`) or pluggable `cmd` backend.
- Content-addressed cache under `<index_dir>/visuals/<file_sha[:16]>/`:
  - `manifest.json`
  - `p<P>_r<R>_<crop_sha>.png`
  - `p<P>_r<R>_<crop_sha>.json`
- Derived sections injected into FTS5 are ALWAYS tagged explicitly as unverified:
  `crumb = "visual-extract (unverified)"`.
- Falls back silently when disabled, missing, or broken.

Config (`"visual"` in `~/.config/sieve/config.json`):
  {
    "enabled": false,
    "model": "ibm-granite/granite-docling-258M-mlx",
    "backend": "auto",        # auto | mlx_vlm | transformers_cpu | cmd
    "cmd": [],                # optional command for backend="cmd"
    "venv": "~/.cache/sieve/visual-venv",
    "dpi": 200,
    "max_regions_per_pdf": 50
  }
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import core, office

DEFAULT_MODEL = "ibm-granite/granite-docling-258M-mlx"
DEFAULT_CPU_MODEL = "ibm-granite/granite-docling-258M"
DEFAULT_ESCALATE_MODEL = "mlx-community/Qwen3-VL-2B-Instruct-4bit"
DEFAULT_VENV = "~/.cache/sieve/visual-venv"
EXTRACTOR_VERSION = "0.2"
DERIVED_CRUMB = "visual-extract (unverified)"
_COMPLEX_HINTS = re.compile(r"\b(?:rubric|harvey|maturity|scorecard|traffic[- ]?light|rag\b|matrix|swimlane|architecture|sequence|diagram|workflow|flowchart)\b", re.I)
_FOOTNOTE_CUE_RE = re.compile(
    r"\b(?:footnote|important note|in eur|in usd|hundreds|thousands|millions|restated|excludes|caveat|pull[- ]forward|multiply|red cell|harvey)\b",
    re.I,
)
_ARTIFACT_RE = re.compile(r"(?:<picture>|<flow_chart>|\btcpdf\b)", re.I)
_CAPTION_RE = re.compile(r"^(?:fig(?:ure)?|table|chart|exhibit|slide|source|note)\b", re.I)
_VISUAL_STUB_ANY_RE = re.compile(r"\[visual:\s*\d+\s+unextracted graphic\(s\)\s+on\s+p\.\s*(\d+)\b[^\n]*\]")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def _is_apple_silicon() -> bool:
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def config() -> dict:
    """Normalized visual sidecar config; disabled by default everywhere."""
    raw = core.CFG.data.get("visual")
    if isinstance(raw, bool):
        raw = {"enabled": raw}
    elif not isinstance(raw, dict):
        raw = {}
    cmd = raw.get("cmd") or []
    if isinstance(cmd, str):
        cmd = [cmd]
    esc_cmd = raw.get("escalate_cmd") or []
    if isinstance(esc_cmd, str):
        esc_cmd = [esc_cmd]
    backend = str(raw.get("backend") or "auto").lower()
    if "escalate_model" in raw:
        esc_model = "" if raw.get("escalate_model") in (None, False, "") else str(raw.get("escalate_model"))
    else:
        esc_model = DEFAULT_ESCALATE_MODEL if (_is_apple_silicon() and backend != "cmd") else ""
    esc_mode = str(raw.get("escalate") or "auto").lower()
    if esc_mode not in ("auto", "never", "always"):
        esc_mode = "auto"
    try:
        dpi = max(72, min(400, int(raw.get("dpi") or 200)))
    except (TypeError, ValueError):
        dpi = 200
    try:
        max_regs = max(1, int(raw.get("max_regions_per_pdf") or 50))
    except (TypeError, ValueError):
        max_regs = 50
    try:
        max_side = max(256, int(raw.get("max_side") or 1024))
    except (TypeError, ValueError):
        max_side = 1024
    return {
        "enabled": bool(raw.get("enabled", False)),
        "model": str(raw.get("model") or DEFAULT_MODEL),
        "backend": backend,
        "cmd": [os.path.expanduser(str(x)) for x in cmd if str(x).strip()],
        "escalate": esc_mode,
        "escalate_model": esc_model,
        "escalate_cmd": [os.path.expanduser(str(x)) for x in esc_cmd if str(x).strip()],
        "venv": str(raw.get("venv") or DEFAULT_VENV),
        "dpi": dpi,
        "max_regions_per_pdf": max_regs,
        "max_side": max_side,
        "max_tokens": int(raw.get("max_tokens") or 512),
    }


def cache_root() -> Path:
    return Path(core.CFG.index).parent / "visuals"


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _venv_python(cfg: dict | None = None) -> str | None:
    cfg = cfg or config()
    vp = Path(os.path.expanduser(cfg.get("venv") or DEFAULT_VENV))
    p = vp if vp.is_file() else vp / "bin" / "python"
    if p.is_file() and os.access(p, os.X_OK):
        return str(p)
    return None


def _has_mod(py: str, mod: str) -> bool:
    try:
        r = subprocess.run(
            [py, "-c", f"import {mod}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _resolve_backend(cfg: dict) -> str:
    b = cfg["backend"]
    if b in ("cmd", "mlx_vlm", "transformers_cpu"):
        return b
    if cfg.get("cmd"):
        return "cmd"
    vpy = _venv_python(cfg) or sys.executable
    if platform.system() == "Darwin" and platform.machine() == "arm64" and _has_mod(vpy, "mlx_vlm"):
        return "mlx_vlm"
    return "transformers_cpu"


def _sub_env() -> dict:
    env = os.environ.copy()
    src_root = str(Path(__file__).resolve().parent.parent)
    prev = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([src_root, prev]) if prev else src_root
    return env


def _context_around(page, bbox, max_chars: int = 600) -> str:
    """Gather nearby caption + surrounding text blocks around bbox (Contract A: 130 pt / 600 chars)."""
    try:
        blocks = page.get_text("blocks")
    except Exception:
        return ""
    x0, y0, x1, y1 = [round(float(v), 1) for v in bbox]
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
            items.append((0 if _CAPTION_RE.search(txt) else 1, round(dist, 1), round(by0, 1), txt))
    items.sort(key=lambda t: (t[0], t[1], t[2]))
    parts = []
    seen = set()
    for _cap, _d, _y, txt in items:
        if txt in seen:
            continue
        seen.add(txt)
        parts.append(txt)
    return "\n".join(parts)[:max_chars].strip()


def crop_region(pdf_path: str | Path, page_num: int, bbox: list[float],
                dpi: int = 200, pad: float = 12.0, max_side: int = 1024) -> tuple[bytes, str, str, str]:
    """Render a padded PNG crop of (page_num, bbox), capped to max_side px on the long edge.
    Computes crop_sha on unscaled pix.samples before thumbnail downscaling (Contract A).
    Returns (png_bytes, crop_sha, context_text, context_sha)."""
    import fitz  # type: ignore
    from PIL import Image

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
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if max_side and max(img.width, img.height) > max_side:
            resample = getattr(Image, "Resampling", Image).LANCZOS
            img.thumbnail((max_side, max_side), resample)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        ctx = _context_around(page, (x0, y0, x1, y1))
        ctx_norm = " ".join(ctx.split()).strip()
        ctx_sha = hashlib.sha256(ctx_norm.encode("utf-8")).hexdigest()[:16] if ctx_norm else ""
        return buf.getvalue(), crop_sha, ctx, ctx_sha
    finally:
        doc.close()


def is_doctags_model(model_id: str) -> bool:
    """True for DocTags/OTSL specialist models (e.g. Granite-Docling / SmolDocling)."""
    return "docling" in (model_id or "").lower()


def extract_prompt(context_text: str, model_id: str = "", source_kind: str = "") -> str:
    if is_doctags_model(model_id):
        if source_kind == "chart" or source_kind == "standard_chart":
            return "Convert chart to table."
        return "Convert this page to docling."
    ctx_block = f"\nSurrounding PDF text:\n{context_text}\n" if context_text else ""
    return (
        "Extract factual content from this cropped PDF graphic into strict JSON ONLY.\n"
        f"{ctx_block}"
        "Schema:\n"
        "{\n"
        '  "decorative": false,               // true ONLY for logos, icons, banners with no data\n'
        '  "region_type": "chart",            // chart | table | rubric_grid | harvey_ball | diagram | scanned_text | logo\n'
        '  "complexity_tier": "standard",     // standard | complex_bespoke (rubrics, Harvey balls, color-coded matrices, dense diagrams)\n'
        '  "search_summary": "...",           // concise keywords, title, axes, legend, entities, footnotes for search\n'
        '  "extracted_markdown": "...",       // best-effort markdown table or key lines (empty if illegible)\n'
        '  "extracted_json": null,            // structured key/value table if clearly readable, else null\n'
        '  "abstained": false                 // true if values are missing/illegible — NEVER invent numbers or colors\n'
        "}\n"
        "Rules: Copy printed labels/numbers verbatim. Combine units/caveats from surrounding text. "
        "Output ONLY valid JSON."
    )


_OTSL_CELL_RE = re.compile(r"<(ched|fcel|ecel|lcel|ucel|rcel|xcel)>([^<]*)")


def _otsl_to_markdown(raw: str) -> str:
    """Convert DocTags/OTSL table markup (<ched>/<fcel>/<ecel>/<nl>) into clean Markdown pipe rows."""
    cleaned = re.sub(r"<loc_\d+>", "", raw)
    if "<otsl>" not in cleaned and "<ched>" not in cleaned and "<fcel>" not in cleaned:
        return ""
    body = cleaned
    m = re.search(r"<otsl>(.*?)(?:</otsl>|</doctag>|$)", cleaned, re.S)
    if m:
        body = m.group(1)
    rows = []
    for raw_row in re.split(r"<nl>", body):
        cells = []
        for tag, txt in _OTSL_CELL_RE.findall(raw_row):
            if tag == "ecel":
                cells.append("")
            else:
                cells.append(" ".join(txt.split()).strip())
        if cells and any(cells):
            rows.append("| " + " | ".join(cells) + " |")
        elif cells:
            rows.append("| " + " | ".join("" for _ in cells) + " |")
    if not rows:
        return ""
    if len(rows) >= 2:
        ncols = max(r.count("|") - 1 for r in rows)
        sep = "| " + " | ".join("---" for _ in range(ncols)) + " |"
        return "\n".join([rows[0], sep] + rows[1:])
    return "\n".join(rows)


def parse_model_output(raw: str, context_text: str = "", source_kind: str = "") -> dict:
    """Parse strict JSON if emitted; otherwise wrap raw DocTags/Markdown gracefully."""
    text = (raw or "").strip()
    parsed = None
    m = _JSON_FENCE_RE.search(text)
    if m:
        try:
            parsed = json.loads(m.group(1))
        except ValueError:
            parsed = None
    if parsed is None:
        i0 = text.find("{")
        i1 = text.rfind("}")
        if 0 <= i0 < i1:
            try:
                parsed = json.loads(text[i0:i1 + 1])
            except ValueError:
                parsed = None
    if isinstance(parsed, dict):
        rtype = str(parsed.get("region_type") or "graphic")
        tier = str(parsed.get("complexity_tier") or "")
        if tier not in ("standard", "complex_bespoke"):
            tier = "complex_bespoke" if _COMPLEX_HINTS.search(f"{rtype} {context_text}") else "standard"
        return {
            "decorative": bool(parsed.get("decorative", False)),
            "region_type": rtype,
            "complexity_tier": tier,
            "search_summary": str(parsed.get("search_summary") or "").strip(),
            "extracted_markdown": str(parsed.get("extracted_markdown") or "").strip(),
            "extracted_json": parsed.get("extracted_json"),
            "abstained": bool(parsed.get("abstained", False)),
        }
    # Fallback for DocTags / OTSL / Markdown models (e.g., Granite-Docling 258M)
    otsl_md = _otsl_to_markdown(text)
    cleaned = re.sub(r"<loc_\d+>", "", text)
    cleaned = re.sub(r"</?(?:doctag|page|otsl|table|chart|text|picture|caption|section_header_level_\d+|ched|fcel|ecel|lcel|ucel|rcel|xcel|nl|p|h\d)>", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    md_out = otsl_md if otsl_md else cleaned[:4000]
    summary_src = " ".join(otsl_md.replace("|", " ").replace("---", " ").split()) if otsl_md else cleaned
    tier = "complex_bespoke" if _COMPLEX_HINTS.search(f"{source_kind} {context_text} {summary_src}") else "standard"
    return {
        "decorative": False,
        "region_type": source_kind or "graphic",
        "complexity_tier": tier,
        "search_summary": summary_src[:400],
        "extracted_markdown": md_out[:4000],
        "extracted_json": None,
        "abstained": not bool(summary_src),
    }


def _run_cmd_backend(cmd: list[str], jobs: list[dict]) -> list[dict]:
    out = []
    for job in jobs:
        payload = {
            "image": job["png_path"],
            "context": job["context_text"],
            "prompt": job["prompt"],
            "region_kind": job["source_kind"],
            "page": job["page"],
        }
        t0 = time.time()
        proc = subprocess.run(
            cmd, input=json.dumps(payload),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180,
        )
        secs = round(time.time() - t0, 3)
        if proc.returncode != 0:
            raise RuntimeError(f"visual cmd failed (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")
        parsed = parse_model_output(proc.stdout, job["context_text"], job["source_kind"])
        parsed["secs"] = secs
        out.append(parsed)
    return out


def _run_venv_backend(helper_cmd: str, cfg: dict, jobs: list[dict]) -> list[dict]:
    vpy = _venv_python(cfg) or sys.executable
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump({
            "model": cfg["model"],
            "max_tokens": cfg.get("max_tokens", 512),
            "jobs": [
                {
                    "png_path": j["png_path"],
                    "prompt": j["prompt"],
                    "context_text": j["context_text"],
                    "source_kind": j["source_kind"],
                }
                for j in jobs
            ],
        }, tf)
        req_path = tf.name
    try:
        proc = subprocess.run(
            [vpy, "-m", "sieve.visual", helper_cmd, req_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_sub_env(), timeout=600,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"visual backend {helper_cmd} failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        try:
            os.unlink(req_path)
        except OSError:
            pass


def _manifest_path(fsha: str) -> Path:
    return cache_root() / fsha / "manifest.json"


def _load_valid_manifest(pdf_path: str, fsha: str | None = None) -> dict | None:
    if fsha is None:
        try:
            fsha = file_sha256(pdf_path)
        except OSError:
            return None
    mp = _manifest_path(fsha)
    if not mp.is_file():
        return None
    try:
        data = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("file_sha") != fsha:
        return None
    return data


def _format_derived_body(entry: dict) -> str:
    pg = entry.get("page", 1)
    tier = entry.get("complexity_tier") or "standard"
    model = entry.get("model") or "?"
    parts = [f"[visual-extract · p.{pg} · {tier} · unverified · model={model}]"]
    for k in ("caption_context", "search_summary", "extracted_markdown"):
        val = str(entry.get(k) or "").strip()
        if val:
            parts.append(val)
    ej = entry.get("extracted_json")
    if ej is not None:
        parts.append(json.dumps(ej, ensure_ascii=False))
    return "\n".join(parts)


def _strip_visual_stubs(body: str, covered_pages: set[int]) -> str:
    """Strip `[visual: N unextracted graphic(s) on p. P ...]` markers for pages covered by manifest.json."""
    if not body or "[visual:" not in body or not covered_pages:
        return body
    changed = False
    out_lines = []
    for ln in body.splitlines():
        if "[visual:" in ln:
            def _repl(m):
                nonlocal changed
                if int(m.group(1)) in covered_pages:
                    changed = True
                    return ""
                return m.group(0)
            new_ln = _VISUAL_STUB_ANY_RE.sub(_repl, ln).rstrip()
            if new_ln or not ln.strip():
                out_lines.append(new_ln)
        else:
            out_lines.append(ln)
    if not changed:
        return body
    return "\n".join(out_lines).strip()


def sync_doc(conn, doc_id: int, pdf_path: str) -> int:
    """Replace derived visual sections for one indexed PDF using its content-addressed cache if valid."""
    conn.execute("delete from fts where rowid in (select id from secs where doc=? and crumb=?)", (doc_id, DERIVED_CRUMB))
    conn.execute("delete from secs where doc=? and crumb=?", (doc_id, DERIVED_CRUMB))
    try:
        fsha = file_sha256(pdf_path)
    except OSError:
        return 0
    manifest = _load_valid_manifest(pdf_path, fsha)
    if not manifest:
        return 0
    regions = manifest.get("regions") or []
    covered_pages = {int(rec.get("page") or 1) for rec in regions}
    if covered_pages:
        native_rows = conn.execute(
            "select s.id, f.body from secs s join fts f on f.rowid=s.id where s.doc=? and s.crumb<>?",
            (doc_id, DERIVED_CRUMB),
        ).fetchall()
        for n_sid, n_body in native_rows:
            cleaned = _strip_visual_stubs(n_body or "", covered_pages)
            if cleaned != (n_body or ""):
                conn.execute("update fts set body=? where rowid=?", (cleaned, n_sid))
    inserted = 0
    path_toks = re.sub(r"[/_.\-]", " ", pdf_path.replace(core.HOME, ""))
    for rec in regions:
        if rec.get("decorative"):
            continue
        if rec.get("abstained") and not rec.get("search_summary") and not rec.get("extracted_markdown"):
            continue
        pg = int(rec.get("page") or 1)
        rtype = rec.get("region_type") or "graphic"
        tier = rec.get("complexity_tier") or "standard"
        title = f"Visual p.{pg} ({rtype}, {tier}, unverified)"
        body = _format_derived_body(rec)
        sid = conn.execute(
            "insert into secs(doc,crumb,title,line) values(?,?,?,?)",
            (doc_id, DERIVED_CRUMB, title, pg),
        ).lastrowid
        conn.execute(
            "insert into fts(rowid,path,crumb,title,body) values(?,?,?,?,?)",
            (sid, path_toks, DERIVED_CRUMB, title, body),
        )
        inserted += 1
    return inserted


def sync_to_index(conn, paths: list[str] | None = None) -> int:
    """Sync cached visual extractions into FTS5 for given paths (or all docs with visual_regions)."""
    if paths is not None:
        if not paths:
            return 0
        ph = ",".join("?" * len(paths))
        rows = conn.execute(f"select id, path from docs where path in ({ph})", paths).fetchall()
    else:
        rows = conn.execute(
            "select distinct d.id, d.path from docs d join visual_regions v on v.doc=d.id where v.repeated=0"
        ).fetchall()
    total = 0
    for did, p in rows:
        total += sync_doc(conn, did, p)
    conn.commit()
    return total


def extracted_counts_map(conn, paths: list[str]) -> dict[str, int]:
    """Return {path: count} of derived visual sections currently indexed."""
    if not paths:
        return {}
    plist = list(dict.fromkeys(paths))
    ph = ",".join("?" * len(plist))
    try:
        rows = conn.execute(
            f"select d.path, count(*) from secs s join docs d on d.id=s.doc "
            f"where s.crumb=? and d.path in ({ph}) group by d.path",
            [DERIVED_CRUMB] + plist,
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {p: int(cnt) for p, cnt in rows}


def should_escalate(fast_res: dict, context_text: str, source_kind: str, cfg: dict) -> tuple[bool, str]:
    """Decide whether a fast-pass visual extraction should escalate to the stronger local VLM.

    Returns (escalate_bool, reason_tag). Empirically calibrated on visual-v1 dev outputs.
    """
    esc_mode = (cfg.get("escalate") or "auto").lower()
    if esc_mode == "never" or (not cfg.get("escalate_model") and not cfg.get("escalate_cmd")):
        return False, ""
    if fast_res.get("decorative"):
        return False, ""
    if esc_mode == "always":
        return True, "always"

    summary = str(fast_res.get("search_summary") or "").strip()
    md = str(fast_res.get("extracted_markdown") or "").strip()
    combined = f"{summary}\n{md}".strip()
    combined_low = combined.lower()

    # 1. Empty / abstained / bare diagram artifact
    if fast_res.get("abstained") or _ARTIFACT_RE.search(combined) or len(summary) < 35:
        return True, "empty-or-diagram"

    # Parse pipe-table rows if present
    pipe_rows = []
    for ln in md.splitlines():
        s = ln.strip()
        if s.startswith("|") and s.endswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-+:?", c) for c in cells if c):
                continue
            pipe_rows.append(cells)

    # 2. Repetition loop (header/cell loop or 3-word phrase loop)
    for row in pipe_rows:
        non_empty = [c.lower() for c in row if c]
        if len(non_empty) >= 4:
            counts = {}
            for cell in non_empty:
                counts[cell] = counts.get(cell, 0) + 1
            if max(counts.values()) >= 4:
                return True, "repetition-loop"
    words = re.findall(r"[a-z0-9$€%._-]+", md.lower())
    if len(words) >= 12:
        trigrams = {}
        for i in range(len(words) - 2):
            tg = (words[i], words[i + 1], words[i + 2])
            trigrams[tg] = trigrams.get(tg, 0) + 1
        if trigrams and max(trigrams.values()) >= 4:
            return True, "repetition-loop"

    # 3. Empty table cells (classic RAG rubric / Harvey-ball matrix output from DocTags parsers)
    if len(pipe_rows) >= 3:  # header + >= 2 data rows
        data_cells = []
        for row in pipe_rows[1:]:
            data_cells.extend(row[1:] if len(row) > 1 else row)
        if data_cells:
            empty_frac = sum(1 for c in data_cells if not c) / len(data_cells)
            if empty_frac >= 0.5:
                return True, "empty-table-cells"

    # 4. Surrounding context carries unit/caveat/footnote cues absent from fast-pass output
    if context_text:
        cues = sorted({m.group(0).lower() for m in _FOOTNOTE_CUE_RE.finditer(context_text)})
        if cues:
            present = sum(1 for cue in cues if cue in combined_low)
            if present * 2 < len(cues):
                return True, "footnote-caveat-missed"

    # 5. Bespoke vector graphic with sparse output
    if source_kind == "vector_graphic" and (len(pipe_rows) < 2 or len(md) < 60):
        return True, "vector-bespoke"

    return False, ""


def build(conn, full: bool = False, limit: int | None = None,
          file_filter: str | None = None, escalate_override: str | None = None,
          show=print) -> dict:
    """Crop uncached non-repeated visual regions, run fast pass (+ batched escalation pass), sync to index."""
    t0 = time.time()
    cfg = config()
    if escalate_override in ("auto", "never", "always"):
        cfg["escalate"] = escalate_override
    backend = _resolve_backend(cfg)
    if backend == "cmd" and not cfg.get("cmd"):
        raise RuntimeError("visual: backend='cmd' requires a non-empty 'cmd' list in config")

    rows = conn.execute(
        "select d.id, d.path, v.page, v.region_idx, v.kind, v.bbox, v.nearby "
        "from visual_regions v join docs d on d.id=v.doc "
        "where v.repeated=0 order by d.path, v.page, v.region_idx"
    ).fetchall()
    if file_filter:
        fl = file_filter.lower()
        rows = [r for r in rows if fl in r[1].lower()]

    by_doc = {}
    for did, p, pg, ridx, kind, bbox_s, nearby in rows:
        by_doc.setdefault((did, p), []).append((pg, ridx, kind, json.loads(bbox_s), nearby or ""))

    cache_hits = 0
    jobs = []
    manifests_to_write = {}  # (did, p, fsha) -> (prior_by_id, updated_by_id)
    for (did, p), regs in by_doc.items():
        if not os.path.isfile(p):
            continue
        fsha = file_sha256(p)
        doc_dir = cache_root() / fsha
        doc_dir.mkdir(parents=True, exist_ok=True)
        prior_manifest = _load_valid_manifest(p, fsha)
        prior_by_id = {
            (int(r.get("page") or 1), int(r.get("region_idx") or 1)): r
            for r in ((prior_manifest or {}).get("regions") or [])
        }
        updated_by_id = {}
        for pg, ridx, kind, bbox, _nearby in regs[:cfg["max_regions_per_pdf"]]:
            if limit is not None and len(jobs) >= limit:
                break
            png_bytes, crop_sha, ctx_text, ctx_sha = crop_region(
                p, pg, bbox, dpi=cfg["dpi"], max_side=cfg["max_side"]
            )
            stem = f"p{pg}_r{ridx}_{crop_sha}"
            png_path = doc_dir / f"{stem}.png"
            json_path = doc_dir / f"{stem}.json"
            if not png_path.is_file():
                png_path.write_bytes(png_bytes)
            key = (int(pg), int(ridx))
            if not full and json_path.is_file():
                try:
                    cached = json.loads(json_path.read_text(encoding="utf-8"))
                    if (
                        cached.get("crop_sha") == crop_sha
                        and cached.get("context_sha") == ctx_sha
                        and cached.get("fast_model", cached.get("model")) == cfg["model"]
                        and cached.get("escalate_mode") == cfg["escalate"]
                        and cached.get("escalate_model", "") == cfg["escalate_model"]
                        and cached.get("extractor_version") == EXTRACTOR_VERSION
                    ):
                        updated_by_id[key] = cached
                        cache_hits += 1
                        continue
                except (OSError, ValueError):
                    pass
            job = {
                "did": did,
                "pdf_path": p,
                "file_sha": fsha,
                "page": pg,
                "region_idx": ridx,
                "bbox": bbox,
                "crop_sha": crop_sha,
                "context_sha": ctx_sha,
                "context_text": ctx_text,
                "source_kind": kind,
                "png_path": str(png_path),
                "json_path": str(json_path),
                "prompt": extract_prompt(ctx_text, model_id=cfg["model"], source_kind=kind),
            }
            updated_by_id[key] = ("__JOB__", len(jobs))
            jobs.append(job)
        if updated_by_id:
            manifests_to_write[(did, p, fsha)] = (prior_by_id, updated_by_id)

    # Pass 1: fast pass across all uncached jobs
    results = []
    if jobs:
        if backend == "cmd":
            results = _run_cmd_backend(cfg["cmd"], jobs)
        elif backend == "mlx_vlm":
            results = _run_venv_backend("_extract_mlx", cfg, jobs)
        else:
            results = _run_venv_backend("_extract_cpu", cfg, jobs)

    # Decide which jobs escalate to Pass 2 (loaded at most once in a single batch)
    esc_indices = []
    esc_reasons = {}
    for idx, (job, res) in enumerate(zip(jobs, results)):
        do_esc, reason = should_escalate(res, job["context_text"], job["source_kind"], cfg)
        if do_esc:
            esc_indices.append(idx)
            esc_reasons[idx] = reason

    esc_results_map = {}
    if esc_indices:
        esc_model = cfg["escalate_model"] or ("cmd" if cfg.get("escalate_cmd") else cfg["model"])
        esc_jobs = []
        for idx in esc_indices:
            j = dict(jobs[idx])
            j["prompt"] = extract_prompt(j["context_text"], model_id=esc_model, source_kind=j["source_kind"])
            esc_jobs.append(j)
        if cfg.get("escalate_cmd"):
            esc_out = _run_cmd_backend(cfg["escalate_cmd"], esc_jobs)
        else:
            esc_cfg = dict(cfg, model=cfg["escalate_model"])
            esc_backend = _resolve_backend(dict(esc_cfg, cmd=[]))
            if esc_backend == "mlx_vlm":
                esc_out = _run_venv_backend("_extract_mlx", esc_cfg, esc_jobs)
            else:
                esc_out = _run_venv_backend("_extract_cpu", esc_cfg, esc_jobs)
        for idx, er in zip(esc_indices, esc_out):
            esc_results_map[idx] = er

    final_entries_by_job = {}
    for idx, (job, fast_res) in enumerate(zip(jobs, results)):
        if idx in esc_results_map:
            er = esc_results_map[idx]
            reason = esc_reasons[idx]
            final_model = cfg["escalate_model"] or "escalate_cmd"
            tier = "complex_bespoke" if reason == "empty-table-cells" else (er.get("complexity_tier") or "standard")
            entry = {
                "page": job["page"],
                "region_idx": job["region_idx"],
                "bbox": job["bbox"],
                "crop_sha": job["crop_sha"],
                "context_sha": job["context_sha"],
                "source_kind": job["source_kind"],
                "decorative": bool(er.get("decorative", False)),
                "region_type": er.get("region_type") or job["source_kind"],
                "complexity_tier": tier,
                "abstained": bool(er.get("abstained", False)),
                "caption_context": job["context_text"],
                "search_summary": er.get("search_summary") or "",
                "extracted_markdown": er.get("extracted_markdown") or "",
                "extracted_json": er.get("extracted_json"),
                "model": final_model,
                "fast_model": cfg["model"],
                "escalated": True,
                "escalation_reason": reason,
                "escalate_mode": cfg["escalate"],
                "escalate_model": cfg["escalate_model"],
                "fast_secs": fast_res.get("secs", 0.0),
                "escalate_secs": er.get("secs", 0.0),
                "secs": round(float(fast_res.get("secs", 0.0)) + float(er.get("secs", 0.0)), 3),
                "extractor_version": EXTRACTOR_VERSION,
            }
        else:
            entry = {
                "page": job["page"],
                "region_idx": job["region_idx"],
                "bbox": job["bbox"],
                "crop_sha": job["crop_sha"],
                "context_sha": job["context_sha"],
                "source_kind": job["source_kind"],
                "decorative": bool(fast_res.get("decorative", False)),
                "region_type": fast_res.get("region_type") or job["source_kind"],
                "complexity_tier": fast_res.get("complexity_tier") or "standard",
                "abstained": bool(fast_res.get("abstained", False)),
                "caption_context": job["context_text"],
                "search_summary": fast_res.get("search_summary") or "",
                "extracted_markdown": fast_res.get("extracted_markdown") or "",
                "extracted_json": fast_res.get("extracted_json"),
                "model": cfg["model"],
                "fast_model": cfg["model"],
                "escalated": False,
                "escalation_reason": "",
                "escalate_mode": cfg["escalate"],
                "escalate_model": cfg["escalate_model"],
                "fast_secs": fast_res.get("secs", 0.0),
                "escalate_secs": 0.0,
                "secs": fast_res.get("secs", 0.0),
                "extractor_version": EXTRACTOR_VERSION,
            }
        Path(job["json_path"]).write_text(json.dumps(entry, indent=2, ensure_ascii=False), encoding="utf-8")
        final_entries_by_job[(job["file_sha"], job["page"], job["region_idx"])] = entry

    touched_paths = []
    for (did, p, fsha), (prior_by_id, updated_by_id) in manifests_to_write.items():
        merged_by_id = dict(prior_by_id)
        for key, it in updated_by_id.items():
            if isinstance(it, tuple) and it[0] == "__JOB__":
                j = jobs[it[1]]
                merged_by_id[key] = final_entries_by_job[(j["file_sha"], j["page"], j["region_idx"])]
            else:
                merged_by_id[key] = it
        merged = [merged_by_id[k] for k in sorted(merged_by_id)]
        if merged:
            mp = _manifest_path(fsha)
            mp.write_text(json.dumps({
                "pdf_path": p,
                "file_sha": fsha,
                "model": cfg["model"],
                "escalate_mode": cfg["escalate"],
                "escalate_model": cfg["escalate_model"],
                "extractor_version": EXTRACTOR_VERSION,
                "dpi": cfg["dpi"],
                "built": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "regions": merged,
            }, indent=2, ensure_ascii=False), encoding="utf-8")
            touched_paths.append(p)

    indexed = sync_to_index(conn, touched_paths) if touched_paths else 0
    dt = round(time.time() - t0, 2)
    stats = {
        "backend": backend,
        "model": cfg["model"],
        "escalate_mode": cfg["escalate"],
        "escalate_model": cfg["escalate_model"],
        "docs": len(touched_paths),
        "extracted": len(jobs),
        "escalated": len(esc_indices),
        "cache_hits": cache_hits,
        "indexed_sections": indexed,
        "build_s": dt,
    }
    show(
        f"visual: {len(jobs)} extracted ({len(esc_indices)} escalated), {cache_hits} cached across {len(touched_paths)} doc(s) "
        f"({indexed} FTS sections, backend={backend}, {dt:.2f}s)"
    )
    return stats


def set_enabled(flag: bool, show=print) -> int:
    cfg_data = dict(core.CFG.data.get("visual") or {}) if isinstance(core.CFG.data.get("visual"), dict) else {}
    cfg_data.setdefault("model", DEFAULT_MODEL)
    cfg_data.setdefault("backend", "auto")
    cfg_data.setdefault("venv", DEFAULT_VENV)
    cfg_data["enabled"] = bool(flag)
    core.CFG.data["visual"] = cfg_data
    core.CFG.save()
    show(f"visual: {'enabled' if flag else 'disabled'} in {core.CFG.path}")
    return 0


def status(conn=None, show=print) -> int:
    cfg = config()
    vpy = _venv_python(cfg) or "missing"
    cr = cache_root()
    n_manifests = len(list(cr.glob("*/manifest.json"))) if cr.is_dir() else 0
    state = "on" if cfg["enabled"] else "off"
    show(
        f"visual: {state} · backend={_resolve_backend(cfg)} · model={cfg['model']} · "
        f"escalate={cfg['escalate']} ({cfg['escalate_model'] or 'none'}) · "
        f"dpi={cfg['dpi']} · max_side={cfg['max_side']} · cached_pdfs={n_manifests} · venv={vpy}"
    )
    return 0


def setup(model: str | None = None, escalate_model: str | None = None,
          venv: str | None = None, backend: str = "auto", show=print) -> int:
    vdir = Path(os.path.expanduser(venv or DEFAULT_VENV))
    vpy = vdir / "bin" / "python"
    if not vpy.is_file():
        show(f"visual: creating venv at {vdir}")
        vdir.parent.mkdir(parents=True, exist_ok=True)
        uv = shutil.which("uv")
        if uv:
            subprocess.run([uv, "venv", str(vdir)], check=True)
        else:
            subprocess.run([sys.executable, "-m", "venv", str(vdir)], check=True)
    use_mlx = _is_apple_silicon() and backend != "transformers_cpu"
    pkgs = ["pymupdf", "pillow", "mlx-vlm"] if use_mlx else ["pymupdf", "pillow", "transformers", "torch"]
    show(f"visual: installing {', '.join(pkgs)} into {vdir}")
    uv = shutil.which("uv")
    if uv:
        subprocess.run([uv, "pip", "install", "--python", str(vpy)] + pkgs, check=True)
    else:
        subprocess.run([str(vpy), "-m", "pip", "install"] + pkgs, check=True)
    fast_m = model or (DEFAULT_MODEL if use_mlx else DEFAULT_CPU_MODEL)
    esc_m = escalate_model if escalate_model is not None else (DEFAULT_ESCALATE_MODEL if use_mlx else "")
    core.CFG.data["visual"] = {
        "enabled": True,
        "model": fast_m,
        "escalate": "auto" if esc_m else "never",
        "escalate_model": esc_m,
        "backend": "mlx_vlm" if use_mlx else "transformers_cpu",
        "venv": str(vdir),
        "dpi": 200,
        "max_side": 1024,
        "max_regions_per_pdf": 50,
    }
    core.CFG.save()
    core.reload()
    show(f"visual: ready (fast={fast_m}, escalate={esc_m or 'none'})")
    return 0


def _cli_helper(argv: list[str]) -> int:
    cmd = argv[0]
    req = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    model_id = req["model"]
    max_tokens = int(req.get("max_tokens") or 512)
    jobs = req["jobs"]
    out = []

    if cmd == "_extract_mlx":
        from mlx_vlm import apply_chat_template, generate, load, stream_generate  # type: ignore
        from mlx_vlm.utils import load_config  # type: ignore

        model, processor = load(model_id)
        mcfg = load_config(model_id)
        doctags = is_doctags_model(model_id)
        for job in jobs:
            t0 = time.time()
            prompt = apply_chat_template(processor, mcfg, job["prompt"], num_images=1)
            if doctags:
                chunks = []
                for tok in stream_generate(model, processor, prompt, [job["png_path"]], max_tokens=max_tokens, temperature=0.0):
                    t_txt = tok.text if hasattr(tok, "text") else str(tok)
                    chunks.append(t_txt)
                    joined_tail = "".join(chunks[-4:])
                    if "</doctag>" in joined_tail or "</otsl>" in joined_tail:
                        break
                raw = "".join(chunks)
            else:
                raw_obj = generate(model, processor, prompt, [job["png_path"]], max_tokens=max_tokens, temperature=0.0, verbose=False)
                raw = raw_obj.text if hasattr(raw_obj, "text") else str(raw_obj)
            parsed = parse_model_output(str(raw), job["context_text"], job["source_kind"])
            parsed["secs"] = round(time.time() - t0, 3)
            out.append(parsed)
        print(json.dumps(out))
        return 0

    if cmd == "_extract_cpu":
        import torch  # type: ignore
        from PIL import Image
        from transformers import AutoProcessor  # type: ignore
        try:
            from transformers import AutoModelForImageTextToText as AutoVLM  # type: ignore
        except ImportError:
            from transformers import AutoModelForVision2Seq as AutoVLM  # type: ignore

        processor = AutoProcessor.from_pretrained(model_id)
        model = AutoVLM.from_pretrained(model_id, torch_dtype=torch.float32).to("cpu").eval()
        for job in jobs:
            t0 = time.time()
            img = Image.open(job["png_path"]).convert("RGB")
            messages = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": job["prompt"]}]}]
            prompt = processor.apply_chat_template(messages, add_generation_prompt=True)
            inputs = processor(text=prompt, images=[img], return_tensors="pt")
            with torch.no_grad():
                gen = model.generate(**inputs, max_new_tokens=max_tokens)
            trimmed = gen[:, inputs["input_ids"].shape[1]:]
            raw = processor.batch_decode(trimmed, skip_special_tokens=True)[0]
            parsed = parse_model_output(raw, job["context_text"], job["source_kind"])
            parsed["secs"] = round(time.time() - t0, 3)
            out.append(parsed)
        print(json.dumps(out))
        return 0

    raise SystemExit(f"unknown visual helper command: {cmd}")


if __name__ == "__main__":
    raise SystemExit(_cli_helper(sys.argv[1:]))
