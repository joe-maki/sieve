"""Compact file-level Nature + Quantity catalog and early-cite nuance warnings for `sieve`.

Production port of the holdout-confirmed `C2` design from `catalog-bait-v1`:
  - Structural census per hit: role, lines, ~tokens, sections, tables/rows,
    boilerplate-stripped distinctive numbers, formal IDs, multi-day correspondence
    `Date:` header span, match line span, and `nuance-sections:` headings.
  - Pure-file `early_cite_nuance_warning()` for flagging records that cite early
    lines of long documents containing later nuance/reversal/exception headings.
"""
from __future__ import annotations

import collections
import email.utils
import json
import os
from pathlib import Path
import re

from . import core, gaps

CENSUS_VERSION = "v3"
MAX_TEXT_BYTES = 4 * 1024 * 1024
TEXT_EXTS = {
    ".md", ".markdown", ".txt", ".rst", ".csv", ".tsv",
    ".yaml", ".yml", ".toml", ".json", ".html", ".htm", ".log",
}

FORMAL_ID_RE = re.compile(
    r"\b(?:RU|FL|DEC|POL|INC|REQ|OPP|INV|DOC|CLM|ACT|ADD|AMD|EVAL|PLAN|SPEC|ARCH|LOG|LED|ROAD|RUN|VGS|CPT)[-_]?\d[\w-]*\b"
)
CODE_FENCE_RE = re.compile(r"^```")
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
MD_LINK_RE = re.compile(r"\[[^\]]+\]\([^)]+\)")
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
NUANCE_HEAD_RE = re.compile(
    r"(?:follow[- ]?up|revis(?:ed|ion)|amend(?:ment|ed)?|caveat|known\s+limit|exception|conflict|"
    r"supersed|threats?\s+to\s+validity|leaves\s+behind|open\s+(?:decision|question)|post[- ]?mortem|"
    r"reconcil|override|residual\s+risk|final\s+decision|updated\s+standard)",
    re.I,
)
ROLE_RULES = [
    ("evaluation", re.compile(r"(?:eval|benchmark|measurement|results|report)", re.I)),
    ("addendum", re.compile(r"(?:addendum|amendment|run-outcomes|outcomes)", re.I)),
    ("audit-log", re.compile(r"(?:audit[-_ ]?log|verify[-_ ]?log|reconcil|ledger)", re.I)),
    ("policy", re.compile(r"(?:policy|standard|compliance)", re.I)),
    ("spec", re.compile(r"(?:spec|architecture|rfc|design)", re.I)),
    ("minutes", re.compile(r"(?:minutes|notes|meeting|transcript|interview)", re.I)),
    ("correspondence", re.compile(r"(?:email|inquiry|correspondence|thread)", re.I)),
    ("plan", re.compile(r"(?:plan|roadmap|proposal)", re.I)),
    ("canon", re.compile(r"(?:canon|overview|pricing|products|glossary|incidents)", re.I)),
]

EMAIL_HDR_RE = re.compile(r"^(?:From|To|Cc|Bcc|Date|Subject|Message-ID|Reply-To):.*$", re.I | re.M)
PHONE_RE = re.compile(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}")
US_ZIP_RE = re.compile(r"\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b")
SIG_ADDR_RE = re.compile(
    r"^\s*\d{1,5}\s+[A-Z][\w\s]{2,30}\b(?:Way|St|Street|Ave|Avenue|Blvd|Rd|Road|Dr|Drive|Ln|Lane|Suite|Ste)\b.*$",
    re.M,
)
TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
TZ_OFF_RE = re.compile(r"(?<!\w)[+-]\d{4}\b")
DATE_HDR_LINE_RE = re.compile(r"^Date:\s*(.+)$", re.I | re.M)
_LINE_RANGE_RE = re.compile(r"^\s*(\d+)(?:\s*[-–]\s*(\d+))?\s*$")


def strip_email_boilerplate(text: str) -> str:
    """Remove repeated email headers, phone numbers, ZIP codes, signature addresses, and clock timestamps."""
    t = EMAIL_HDR_RE.sub("", text)
    t = SIG_ADDR_RE.sub("", t)
    t = PHONE_RE.sub("", t)
    t = US_ZIP_RE.sub("", t)
    t = TIME_RE.sub("", t)
    t = TZ_OFF_RE.sub("", t)
    return t


def clean_distinctive_numbers(text: str, drop: set[str] | None = None) -> set[str]:
    """Extract distinctive numbers after stripping email boilerplate and optional repeated numbers."""
    nums = gaps.distinctive_numbers(strip_email_boilerplate(text))
    return nums - drop if drop else nums


def doc_role(path: str, title: str = "") -> str:
    ext = Path(path).suffix.lower()
    if ext in (".csv", ".tsv"):
        return "table"
    name = os.path.basename(path) + " " + title
    for role, rx in ROLE_RULES:
        if rx.search(name):
            return role
    return "doc"


def _table_stats(seg: list[str]) -> tuple[int, int]:
    tables = 0
    table_rows = 0
    in_table = False
    in_code = False
    for i, ln in enumerate(seg):
        if CODE_FENCE_RE.match(ln.strip()):
            in_code = not in_code
            continue
        if in_code:
            continue
        if i + 1 < len(seg) and TABLE_SEP_RE.match(seg[i + 1]) and "|" in ln:
            tables += 1
            in_table = True
            continue
        if in_table:
            if TABLE_SEP_RE.match(ln):
                continue
            if "|" in ln and ln.strip():
                table_rows += 1
            else:
                in_table = False
    return tables, table_rows


def _correspondence_date_span(raw: str) -> str:
    parsed_dates: list[str] = []
    for dm_raw in DATE_HDR_LINE_RE.findall(raw):
        try:
            dt = email.utils.parsedate_to_datetime(dm_raw.strip())
            parsed_dates.append(dt.date().isoformat())
        except Exception:
            continue
    if parsed_dates:
        dmin, dmax = min(parsed_dates), max(parsed_dates)
        if dmin < dmax:
            return f"{dmin}..{dmax}"
    return ""


def _census_from_sqlite(c, path: str, did: int | None, secs_raw: list[tuple[str, str, int]]) -> dict:
    """Fallback structural census for binary/non-text docs (PDF, DOCX, PPTX, XLSX) using indexed FTS text."""
    bodies: list[str] = []
    if did is not None:
        try:
            rows = c.execute(
                "select f.body from secs s join fts f on f.rowid=s.id where s.doc=? order by s.line, s.id",
                (did,),
            ).fetchall()
            bodies = [r[0] or "" for r in rows]
        except Exception:
            bodies = []
    joined = "\n".join(bodies)
    est_tokens = max(1, len(joined) // 4) if joined else 0
    total_lines = max((ln for _, _, ln in secs_raw), default=0) if secs_raw else 0
    secs = []
    for idx, (crumb, title, ln) in enumerate(secs_raw):
        nxt = secs_raw[idx + 1][2] - 1 if idx + 1 < len(secs_raw) else max(ln, total_lines)
        end = max(ln, nxt)
        t = title or ""
        secs.append({
            "sec_num": idx + 1,
            "start": ln,
            "end": end,
            "title": t,
            "is_nuance": bool(NUANCE_HEAD_RE.search(t)),
        })
    if not secs:
        secs.append({"sec_num": 1, "start": 1, "end": max(1, total_lines), "title": os.path.basename(path), "is_nuance": False})
    nuance = [
        {"sec_num": s["sec_num"], "start": s["start"], "end": s["end"], "title": s["title"]}
        for s in secs if s["is_nuance"]
    ]
    return {
        "role": doc_role(path, secs[0]["title"] if secs else ""),
        "date_span": "",
        "total_lines": total_lines,
        "est_tokens": est_tokens,
        "total_sections": len(secs),
        "tables": 0,
        "table_rows": 0,
        "numbers": len(clean_distinctive_numbers(joined)) if joined else 0,
        "formal_ids": len(set(FORMAL_ID_RE.findall(joined))) if joined else 0,
        "nuance_sections": nuance,
        "sections": secs,
    }


def compute_file_census(c, path: str) -> dict:
    """Compute structural census for a single indexed document."""
    ext = Path(path).suffix.lower()
    row = c.execute("select id from docs where path=?", (path,)).fetchone()
    did = row[0] if row else None
    secs_raw = []
    if did is not None:
        secs_raw = c.execute(
            "select crumb, title, line from secs where doc=? order by line, id", (did,)
        ).fetchall()

    if ext not in TEXT_EXTS:
        return _census_from_sqlite(c, path, did, secs_raw)

    try:
        st = os.stat(path)
        if st.st_size > MAX_TEXT_BYTES:
            return _census_from_sqlite(c, path, did, secs_raw)
        raw = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"error": True}

    lines = raw.splitlines()
    n_lines = len(lines)
    est_tokens = max(1, len(raw) // 4)

    spans: list[tuple[int, int, str, int]] = []
    if secs_raw:
        for idx, (_crumb, title, ln) in enumerate(secs_raw):
            nxt = secs_raw[idx + 1][2] - 1 if idx + 1 < len(secs_raw) else n_lines
            end = max(ln, nxt)
            spans.append((ln, end, title or "", idx + 1))
    else:
        spans.append((1, max(1, n_lines), os.path.basename(path), 1))

    repeated_nums: set[str] = set()
    if len(spans) >= 3:
        sec_freq: collections.Counter = collections.Counter()
        for ln, end, _, _ in spans:
            seg_body = "\n".join(lines[max(0, ln - 1):min(len(lines), end)])
            for num in clean_distinctive_numbers(seg_body):
                sec_freq[num] += 1
        thresh = max(3, int((len(spans) * 0.45) + 0.999))
        repeated_nums = {num for num, cnt in sec_freq.items() if cnt >= thresh}

    secs = []
    tables = 0
    table_rows = 0
    for ln, end, title, sec_num in spans:
        seg = lines[max(0, ln - 1):min(len(lines), end)]
        if ext not in (".csv", ".tsv"):
            t_cnt, r_cnt = _table_stats(seg)
            tables += t_cnt
            table_rows += r_cnt
        secs.append({
            "sec_num": sec_num,
            "start": ln,
            "end": end,
            "title": title,
            "is_nuance": bool(NUANCE_HEAD_RE.search(title)),
        })

    if ext in (".csv", ".tsv"):
        tables = 1
        table_rows = max(0, n_lines - 1)

    role = doc_role(path, secs[0]["title"] if secs else "")
    date_span = _correspondence_date_span(raw) if role == "correspondence" else ""
    nuance = [
        {"sec_num": s["sec_num"], "start": s["start"], "end": s["end"], "title": s["title"]}
        for s in secs if s["is_nuance"]
    ]
    return {
        "role": role,
        "date_span": date_span,
        "total_lines": n_lines,
        "est_tokens": est_tokens,
        "total_sections": len(secs),
        "tables": tables,
        "table_rows": table_rows,
        "numbers": len(clean_distinctive_numbers(raw, repeated_nums)),
        "formal_ids": len(set(FORMAL_ID_RE.findall(raw))),
        "nuance_sections": nuance,
        "sections": secs,
    }


def _cache_path() -> Path | None:
    idx = str(core.CFG.index or "")
    if not idx or idx == ":memory:":
        return None
    p = Path(idx).parent / "census.json"
    return p if p.parent.exists() else None


def load_census(c, paths: list[str]) -> dict[str, dict]:
    """Load cached census entries for `paths`, computing stale/missing ones on the fly."""
    cp = _cache_path()
    cache: dict[str, dict] = {}
    if cp and cp.is_file():
        try:
            loaded = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache = loaded
        except (OSError, ValueError):
            cache = {}

    dirty = False
    out: dict[str, dict] = {}
    for p in paths:
        try:
            st = os.stat(p)
            sig = f"{CENSUS_VERSION}:{int(st.st_mtime)}:{st.st_size}"
        except OSError:
            continue
        ent = cache.get(p)
        if not ent or ent.get("_sig") != sig:
            data = compute_file_census(c, p)
            data["_sig"] = sig
            cache[p] = data
            dirty = True
        out[p] = cache[p]

    if dirty and cp:
        try:
            tmp = cp.with_name(f".{cp.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(cache, indent=1), encoding="utf-8")
            os.replace(tmp, cp)
        except OSError:
            pass
    return out


def match_span(c, path: str, queries: list[str], cen: dict) -> tuple[int, int] | None:
    """Return (min_start, max_end) across all matching sections for `path` across `queries`."""
    row = c.execute("select id from docs where path=?", (path,)).fetchone()
    if not row:
        return None
    did = row[0]
    sec_by_start = {s["start"]: s for s in cen.get("sections") or []}
    found_lines: set[int] = set()
    for q in queries:
        primary, fallback, _ = core.parse_query(q)
        for fq in (primary, fallback):
            if not fq:
                continue
            try:
                rows = c.execute(
                    "select s.line from fts join secs s on s.id=fts.rowid "
                    "where fts match ? and s.doc=? order by bm25(fts) limit 15",
                    (fq, did),
                ).fetchall()
            except Exception:
                continue
            if rows:
                for (ln,) in rows:
                    found_lines.add(ln)
                break
    matched = [sec_by_start[ln] for ln in found_lines if ln in sec_by_start]
    if not matched:
        return None
    return min(s["start"] for s in matched), max(s["end"] for s in matched)


def format_census_lines(cen: dict, span: tuple[int, int] | None = None) -> list[str]:
    """Render compact C2 file-level census lines (zero body text)."""
    date_txt = f" · dates={cen['date_span']}" if cen.get("date_span") else ""
    span_txt = f" · matches span L{span[0]}–L{span[1]}" if span and span[1] >= span[0] and span[0] > 0 else ""
    lines = [
        f"   census: role={cen['role']} · {cen['total_lines']}L (~{cen['est_tokens']} tok, "
        f"{cen['total_sections']} secs) · {cen['tables']} tbl ({cen['table_rows']} rows) · "
        f"{cen['numbers']} nums · {cen['formal_ids']} IDs{date_txt}{span_txt}"
    ]
    nuance = cen.get("nuance_sections") or []
    if nuance:
        ns = ", ".join(f"{n['title']} (:{n['start']})" for n in nuance[:5])
        extra_n = f" (+{len(nuance) - 5} more)" if len(nuance) > 5 else ""
        lines.append(f"   nuance-sections: {ns}{extra_n}")
    return lines


def _parse_line_end(lines_spec: str) -> int | None:
    if not lines_spec:
        return None
    m = _LINE_RANGE_RE.match(str(lines_spec))
    if not m:
        return None
    return int(m.group(2) or m.group(1))


def nuance_sections_after(path: str, cite_end: int, min_lines: int = 200) -> tuple[int, list[tuple[str, int]]]:
    """Scan a text file for markdown nuance headings located after `cite_end`."""
    ext = Path(path).suffix.lower()
    if ext not in TEXT_EXTS:
        return 0, []
    try:
        st = os.stat(path)
        if st.st_size > MAX_TEXT_BYTES:
            return 0, []
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0, []
    total = len(lines)
    if total < min_lines or cite_end >= total - 50:
        return total, []
    hits: list[tuple[str, int]] = []
    in_code = False
    for idx, ln in enumerate(lines, 1):
        if CODE_FENCE_RE.match(ln.strip()):
            in_code = not in_code
            continue
        if in_code or idx <= cite_end:
            continue
        m = MD_HEADING_RE.match(ln)
        if m and NUANCE_HEAD_RE.search(m.group(2)):
            hits.append((m.group(2).strip(), idx))
    return total, hits


def early_cite_nuance_warning(path: str, lines_spec: str, min_lines: int = 200) -> str:
    """Return a compact warning when a cite targets early lines of a long file with later nuance headings."""
    end = _parse_line_end(lines_spec)
    if end is None or not path:
        return ""
    total, hits = nuance_sections_after(path, end, min_lines=min_lines)
    if not hits:
        return ""
    shown = ", ".join(f"{t} (:{ln})" for t, ln in hits[:3])
    extra = f" (+{len(hits) - 3} more)" if len(hits) > 3 else ""
    return f"⚑ early cite (L{lines_spec} of {total}L) — later nuance: {shown}{extra}"
