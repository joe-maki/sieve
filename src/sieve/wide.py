"""Wide cast: for surveys, inventories and many-faceted questions, look one level wider than `find`.

Code prepares every packet. A cheap fast model only chooses from what it is shown; sieve itself never calls a model.

  Default (2 steps, W2a):
    1. map      one line per clean `scribe map` unit (kind, date, doc count, external citers, lead titles,
                optional scribe record summary; falls back to `thread_of` map when map.json is absent)
                → pick units + grouped lexical probes
    2. shelf    the picked units + top-6 damped-PPR graph neighbors, best keyword match first, with
                [lineage · staleness · record] tags and › extracts → pick documents

  --deep (3 steps): adds a 3rd bridge-wordings step over best passages of found docs.
  --fast (0 subagents): deterministic `base30` + damped-PPR neighbor docs + matching scribe record cites
                        + top semantic docs inside matched/PPR units (when the local semantic sidecar is on).
"""
import datetime, hashlib, json, os, re, secrets, collections, time
from pathlib import Path

from . import core

LEAD = re.compile(r"^(README|REPORT|SUMMARY|FINDINGS|HANDOFF|PLAN|RESULTS?|VISION|SPEC|INDEX|RUNBOOK|EXPLAINER)", re.I)
SHELF_CAP = 80        # documents listed per picked thread
BASE_N = 30           # find's fused top N: the baseline a run adds to
PASSAGE_BASE = 10     # base documents whose best passage goes into the bridge packet
FORWARD_N = 10        # new documents kept from the bridge wordings
PASSAGE_CHARS = 500

STEPS = ["picks-1-map.json", "picks-2-shelf.json", "picks-3-bridges.json"]


def runs_dir():
    return Path(core.CFG.index).parent / "wide"


def tilde(p):
    return "~" + p[len(core.HOME):] if p.startswith(core.HOME + "/") else p


def untilde(p):
    return core.HOME + p[1:] if p.startswith("~/") else p


def _title(c, p, n=90):
    """The document's first heading. Front matter with no heading above it (title '(top)') gives its
    description or title line instead, since a title is most of what the picking model has to go on."""
    r = c.execute("select s.title, f.body from secs s join docs d on d.id=s.doc join fts f on f.rowid=s.id "
                  "where d.path=? order by s.id limit 1", (p,)).fetchone()
    t = r[0] if r and r[0] else ""
    if r and t in ("", "(top)"):
        m = re.search(r"^\s*(?:description|title|summary)\s*:\s*[\"']?(.+?)[\"']?\s*$", r[1] or "", re.M | re.I)
        t = m.group(1) if m else ""
    return (t or os.path.basename(p))[:n]


def _date(ts):
    return str(datetime.date.fromtimestamp(ts)) if ts else "?"


def threads(c):
    """thread folder → [(path, mtime)] of its prose documents (data and code files left out)."""
    out = collections.defaultdict(list)
    for path, mt in c.execute("select path, mtime from docs"):
        if core.kind_of(path) == "doc":
            out[core.thread_of(path)].append((path, mt))
    return out


def _mark(what):
    """First line of a generated listing: keeps it out of the index wherever it is copied (core.GENERATED_MARK)."""
    return f"# {core.GENERATED_MARK} ({what} for one wide cast; not a source document)\n"


def _docs_under(c, unit):
    u = unit.rstrip("/")
    pref = u + "/"
    return [(p, mt) for p, mt in c.execute(
        "select path, mtime from docs where path = ? or (path >= ? and path < ?)", (u, pref, u + "0")
    ) if core.kind_of(p) == "doc"]


def _unit_rec_summaries(mg, recs):
    """Map top unit -> list of short `RID: headline` strings from scribe pages/records citing into that unit."""
    from . import map_hint as MH
    by_u = collections.defaultdict(list)
    if not recs:
        return by_u
    for rid, r in recs.recs.items():
        if r.page and r.headline:
            hit_tops = {MH.unit_of(mg, p) for p, _ in r.cites}
            for u in hit_tops:
                if u:
                    by_u[u].append(f"{rid}: {r.headline[:70]}")
    for rid, r in recs.recs.items():
        if not r.page and r.headline and (r.status or "").lower() not in ("retracted", "removed"):
            for p, _ in r.cites[:1]:
                u = MH.unit_of(mg, p)
                if u and len(by_u[u]) < 2:
                    by_u[u].append(f"{rid}: {r.headline[:55]}")
    return by_u


def build_scribe_map(c, mg, recs=None):
    """Compact one-line-per-unit map from scribe's `map.json` + optional scribe record/page summaries."""
    from . import map_hint as MH
    units = MH.clean_units(mg)
    if not units:
        return "", 0
    by_u = _unit_rec_summaries(mg, recs)
    rows = []
    for u in units:
        m = mg.nodes.get(u) or {}
        last = str(m.get("last_all") or m.get("last") or "?")[:10]
        nd = m.get("docs_all") or m.get("docs") or 0
        ext = m.get("ext_in") or 0
        kind = m.get("kind") or "unit"
        if m.get("role") == "resource":
            kind = f"{kind}/resource"
        cands = _docs_under(c, u)
        lead = sorted(cands, key=lambda d: (not bool(LEAD.match(os.path.basename(d[0]))), -d[1]))[:2]
        titles = " · ".join(_title(c, p, 55) for p, _ in lead)
        rec_str = f" | scribe: {'; '.join(by_u[u][:1])}" if u in by_u else ""
        rows.append((last, f"{tilde(u)} | {kind} | {last} | {nd}d ext={ext} | {titles}{rec_str}"))
    rows.sort(key=lambda x: x[0], reverse=True)
    return "\n".join(line for _, line in rows) + "\n", len(units)


def build_map(c, th):
    """One line per thread, newest first: folder | newest date | doc count | titles of up to 3 lead docs."""
    rows = []
    for t, docs in th.items():
        newest = max(m for _, m in docs)
        lead = sorted(docs, key=lambda d: (not LEAD.match(os.path.basename(d[0])), -d[1]))[:3]
        titles = " · ".join(_title(c, p, 70) for p, _ in lead)
        rows.append((newest, f"{tilde(t)} | {_date(newest)} | {len(docs)} docs | {titles}"))
    return "\n".join(line for _, line in sorted(rows, reverse=True)) + "\n"


# ---------- briefs: what each subagent is told (the measured wording; the question goes in verbatim) ----------

def _q(question):
    return f'Question (verbatim from the user):\n"""\n{question}\n"""\n'


def brief_map(run, question, map_source="thread"):
    if map_source == "scribe":
        line_desc = (
            "- Each map line is: unit path | kind | newest date | doc count & external citers | lead titles "
            "| optional scribe summary. Newest first."
        )
        pick_inst = (
            "2. Pick up to 12 units from the map most likely to hold the answer, covering all facets, "
            "not just the obvious one. Copy unit paths exactly as written in the map."
        )
        schema = '{"facets": ["..."], "units": ["~/..."], "wordings": ["..."]}'
    else:
        line_desc = "- Each map line is: thread folder | newest date | doc count | titles of its lead documents. Newest first."
        pick_inst = (
            "2. Pick up to 15 thread folders from the map most likely to hold the answer, covering all facets, "
            "not just the obvious one. Copy folder paths exactly as written in the map."
        )
        schema = '{"facets": ["..."], "threads": ["~/..."], "wordings": ["..."]}'
    return f"""You are helping a document search tool decide WHERE to look before it searches. You will read a map of a user's working folders and pick the ones worth searching for a question.

Rules:
- Besides this brief, read exactly one file: {run}/map.txt (use Read with allow_large, or read it in parts). Do NOT search, grep, list or open any other file. Judge from the map alone.
{line_desc}

{_q(question)}
Task:
1. First list the distinct FACETS this question could cover in this user's work (think broadly: different levels, kinds, and angles the answer could live under; the obvious reading is usually too narrow).
{pick_inst}
3. Write 6–10 lexical probes covering all facets, using the vocabulary the map's titles use. Prefer grouped 2-slot probes like `(topic|syn*) (facet|term*)` (`|` = OR, space = AND, `*` = prefix stem, `"..."` = exact phrase); plain short wordings also work.

Write your answer as JSON to {run}/{STEPS[0]} and also return it as your final message:
{schema}
"""


def brief_shelf(run, question):
    return f"""You help a document search tool pick which documents to open. Besides this brief, read exactly one file and judge from it alone: {run}/shelf.txt (Read it; use allow_large if needed). Do not search, grep, list or open anything else.

The file lists, per project folder/unit, its documents: id | path inside the unit | date | title, followed by a [lineage/staleness/record] tag line. Under a matched document, an indented line starting with › shows its best-matching passage for the search: the section heading, then a short extract with the matched words in «». Documents with no match have no such line. They are ordered best keyword match first, but keyword match is often wrong; titles, paths, tags and extracts are your evidence (an extract is a small sample, not the whole document).

{_q(question)}
Pick up to 20 documents most likely to hold the answer. Cover every distinct facet of the question (different levels, kinds, angles), not just the obvious reading. Prefer reports, results, registers and ledgers over plans when both exist, and newer over older for the same thing.

Write JSON to {run}/{STEPS[1]} and return it as your final message:
{{"docs": [{{"id": "d12", "quote": "..."}}, {{"id": "d40"}}, ...], "facets_covered": ["..."]}}
"quote" is 4–15 consecutive words copied exactly from that document's › line, showing why you picked it. Leave out the «» marks and don't cross a "…". Omit "quote" when the document has no › line.
"""


def brief_bridges(run, question):
    return f"""You help a document search tool search one step further. Besides this brief, read exactly one file and judge from it alone: {run}/passages.txt. Do not search, grep, list or open anything else.

The file holds the best-matching passage of each document found so far for the question below (path:line [heading] then text).

{_q(question)}
Task: name the BRIDGE concepts: things these passages mention or imply that likely have their own documents NOT already in this set, and that bear on the question. Look for: named studies, codes and ids, other levels or kinds of the same thing (e.g. sentence vs scene vs story level), follow-up or newer results, registers/ledgers/sheets that a passage refers to, and other folders' work a passage cites. Skip concepts the set already covers well.

Write 5–8 lexical probes, one per bridge concept, in the vocabulary the passages use. Prefer grouped 2-slot probes like `(concept|code*) (study|report|spec*)` (`|` = OR, space = AND, `*` = prefix stem, `"..."` = exact phrase); plain short wordings also work. Write JSON to {run}/{STEPS[2]} and return it as your final message:
{{"bridges": [{{"why": "short why", "doc": "~/path:line", "quote": "..."}}, ...], "wordings": ["..."]}}
"doc" is the header (path:line) of the passage that mentions the concept, and "quote" is 4–15 consecutive words copied exactly from that passage.
"""


# ---------- run folder ----------

def _read_json(p):
    """A subagent's picks file. Tolerates text around the JSON object; None when missing or unreadable."""
    if not p.exists():
        return None
    t = p.read_text(errors="replace")
    try:
        return json.loads(t)
    except ValueError:
        m = re.search(r"\{.*\}", t, re.S)
        try:
            return json.loads(m.group(0)) if m else None
        except ValueError:
            return None


def _run_path(run):
    p = Path(os.path.expanduser(run))
    if not p.is_absolute() and not p.exists():
        p = runs_dir() / run
    if not (p / "question.txt").exists():
        raise SystemExit(f"sieve wide: no run at {p}")
    return p


def _say_next(run, brief):
    print(f"\nNext: launch ONE subagent on a fast mid-tier model (e.g. flash or Helium Medium; avoid ultra-small "
          f"flash_lite on the shelf step) with exactly this prompt:\n"
          f"    Read {run / brief} and follow it exactly.\n"
          f"When it has finished, run:  sieve wide --next {run}")


def _load_recs():
    from . import records as RC
    try:
        return RC.load()
    except Exception:
        return RC.Records({}, [])


def _doc_meta_tag(c, recs, p, mt):
    from . import records as RC
    bits = [core.tag(core.lineage(c, p))]
    ta = core.thread_activity(p)
    if ta:
        gap = (ta[1][0] - mt) / 86400
        if gap >= 7:
            bits.append(f"⚑ folder changed {gap:.0f} d after it ({_date(ta[1][0])})")
    rt = RC.tag(recs, p)
    if rt:
        bits.append(rt)
    return " · ".join(bits)


def start(c, question, wordings, deep=False):
    t0 = time.time()
    core.load_docs(c)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run = runs_dir() / f"{stamp}-{secrets.token_hex(2)}"
    run.mkdir(parents=True)
    from . import map_hint as MH
    mg = MH.load()
    recs = _load_recs()
    smap, n_units = build_scribe_map(c, mg, recs) if mg else ("", 0)
    if smap and n_units:
        map_source = "scribe"
        map_text = smap
    else:
        map_source = "thread"
        th = threads(c)
        map_text = build_map(c, th)
        n_units = len(th)
    (run / "map.txt").write_text(_mark("unit map" if map_source == "scribe" else "thread map") + map_text)
    base = [r[0] for r in core.rank_many(c, wordings, hydrate_top=0)[0] if core.kind_of(r[0]) == "doc"][:BASE_N]
    mode = "deep" if deep else "standard"
    (run / "question.txt").write_text(question.strip() + "\n")
    (run / "run.json").write_text(json.dumps({
        "wordings": wordings, "base": base, "started": stamp,
        "threads_in_map": n_units, "map_source": map_source, "mode": mode,
    }, indent=1))
    (run / "brief-1-map.md").write_text(brief_map(run, question.strip(), map_source=map_source))
    steps_n = 3 if deep else 2
    print(f"wide cast run ({mode}, {steps_n} steps, {map_source} map): {run}\n"
          f"  map: {n_units} {'units' if map_source == 'scribe' else 'threads'} "
          f"({(run / 'map.txt').stat().st_size // 1024} KB), "
          f"baseline: find's top {len(base)} for your {len(wordings)} wordings · {time.time() - t0:.1f}s")
    _say_next(run, "brief-1-map.md")
    return {"results": 0, "run": run.name, "step": "start", "mode": mode, "map_source": map_source}


def _norm_thread(t):
    return untilde(t.split(" |")[0].strip()).rstrip("/")


def shelf(c, run, meta, map_picks):
    from . import map_hint as MH
    th = threads(c)
    mg = MH.load()
    recs = _load_recs()
    raw_picks = map_picks.get("units") or map_picks.get("threads") or []
    picked, ignored, seen_u = [], [], set()
    for raw in raw_picks:
        t = _norm_thread(raw)
        if t in seen_u:
            continue
        if mg and t in mg.nodes:
            docs = [p for p, _ in _docs_under(c, t)]
            if docs:
                picked.append((t, docs))
                seen_u.add(t)
                continue
        if t in th:
            picked.append((t, [p for p, _ in th[t]]))
            seen_u.add(t)
        else:                                  # a sub-folder or a mistyped folder: take what sits under it
            docs = [p for ts in th.values() for p, _ in ts if p.startswith(t + "/")]
            if docs:
                picked.append((t, docs))
                seen_u.add(t)
            else:
                ignored.append(raw)
    # Deterministic damped-PPR graph expansion when scribe's map.json is available (W2a)
    ppr_added = []
    if mg and picked:
        seed_tops = {mg.nodes[t].get("top") or t: 1.0 for t, _ in picked if t in mg.nodes}
        for q in MH.ppr_expand_units(mg, seed_tops, k=6):
            if q not in seen_u:
                docs = [p for p, _ in _docs_under(c, q)]
                if docs:
                    picked.append((q, docs))
                    seen_u.add(q)
                    ppr_added.append(q)
    # Thread/unit-scoped ranking inside each picked unit so global SECTION_CAP never starves picked units
    # or strips their extracts. Unmatched docs sort by LEAD filename first, then newest mtime.
    W = list(dict.fromkeys(meta["wordings"] + map_picks.get("wordings", [])))
    cap = 50 if meta.get("map_source") == "scribe" else SHELF_CAP
    out, idx, n, seen_p = [], {}, 0, set()
    for t, docs in picked:
        docs = [p for p in docs if p not in seen_p]
        if not docs:
            continue
        t_res, _ = core.rank_many(c, W, within=t.rstrip("/") + "/", hydrate_top=cap, semantic=False)
        pos = {r[0]: i for i, r in enumerate(t_res)}
        best = {r[0]: r[3][0] for r in t_res if r[3] and r[3][0][3]}
        mtimes = {p: (os.path.getmtime(p) if os.path.exists(p) else 0) for p in docs}
        docs = sorted(docs, key=lambda p: (pos.get(p, 10 ** 9), not bool(LEAD.match(os.path.basename(p))), -mtimes[p]))
        shown = docs[:cap]
        out.append(f"\n### {tilde(t)}  ({len(docs)} docs, {len(shown)} shown, best match first)")
        for p in shown:
            n += 1
            seen_p.add(p)
            idx[f"d{n}"] = p
            mt = mtimes[p]
            title = _title(c, p)
            out.append(f"d{n} | {os.path.relpath(p, t)} | {_date(mt)} | {title}")
            out.append(f"     [{_doc_meta_tag(c, recs, p, mt)}]")
            x = _extract(best.get(p), title)
            if x:
                out.append(x)
    (run / "shelf.txt").write_text(_mark("shelf") + "\n".join(out).lstrip() + "\n")
    (run / "shelf.idx.json").write_text(json.dumps(idx))
    (run / "brief-2-shelf.md").write_text(brief_shelf(run, (run / "question.txt").read_text().strip()))
    ppr_note = f" (+{len(ppr_added)} via graph PPR)" if ppr_added else ""
    print(f"shelf: {len(picked)} units{ppr_note}, {n} documents listed"
          + (f"; not in the map, ignored: {', '.join(ignored)}" if ignored else ""))
    _say_next(run, "brief-2-shelf.md")
    return {"results": n, "step": "shelf", "threads": len(picked), "ppr_added": len(ppr_added)}


def _extract(sec, title):
    """The indented line under a shelf entry: section heading (unless it repeats the title) and snippet."""
    if not sec:
        return ""
    crumb, heading, line, snip, num = sec
    text = " ".join((snip or "").split())
    if not text:
        return ""
    h = heading if heading and heading not in ("(top)", title) else ""
    return f"     › {h + ': ' if h else ''}{text}"


def _shelf_picks(run, picks):
    idx = json.loads((run / "shelf.idx.json").read_text())
    ids = []
    for entry in picks.get("docs", []):
        if isinstance(entry, dict):
            d_id = entry.get("id")
        else:
            d_id = entry
        if d_id and d_id in idx:
            ids.append(idx[d_id])
    return list(dict.fromkeys(ids))


def _quote_norm(text):
    """Whitespace collapsed, and marks that aren't words removed: the «» a shelf extract adds, and markdown's
    backticks and asterisks, which subagents drop when they copy (7 of 21 real quotes in the first live run)."""
    return " ".join(re.sub(r"[«»`*]", "", str(text or "")).split())


def _shown_blocks(run, name, header):
    """{key: text} of a generated listing, split at the lines `header` matches (its group 1 is the key)."""
    out, key = {}, None
    try:
        lines = (run / name).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for ln in lines:
        m = re.match(header, ln)
        if m:
            key = m.group(1)
            out.setdefault(key, "")
        elif key is not None:
            out[key] += ln + "\n"
    return out


def _check_quote(path, quote, line, shown):
    """A quote stands if the document has it, or the text the subagent was shown for that document does (the
    index strips HTML, so an exact copy of what was shown may not be in the raw file)."""
    q = _quote_norm(quote).strip("… ").strip()
    if q and q in _quote_norm(shown):
        return True, ""
    return verify_quote(path, q, line=line)


def verify_quote(path, quote, line=None, window=3):
    """Verify a quote appears verbatim (up to whitespace normalization) in `path`.

    When `line` (1-based) is provided, checks lines `[max(1, line - window) .. line + window]`.
    Returns `(ok, reason)`.
    """
    q_norm = _quote_norm(quote)
    if not q_norm:
        return False, "empty quote"
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False, "unreadable"
    if line is not None:
        try:
            ln = int(line)
        except (TypeError, ValueError):
            return False, f"invalid line {line!r}"
        lines = text.splitlines()
        lo = max(0, ln - 1 - window)
        hi = min(len(lines), ln + window)
        hay = _quote_norm(" ".join(lines[lo:hi]))
    else:
        hay = _quote_norm(text)
    if q_norm in hay:
        return True, ""
    return False, "quote not found at location"


def _verify_shelf_picks(run, picks):
    """Verify any quotes attached to shelf picks; return `(verified, failures)`."""
    idx = json.loads((run / "shelf.idx.json").read_text())
    verified, failures = [], []
    quote_map = picks.get("quotes") if isinstance(picks.get("quotes"), dict) else {}
    shown = _shown_blocks(run, "shelf.txt", r"(d\d+) \| ")

    for entry in picks.get("docs", []):
        if isinstance(entry, dict):
            d_id = entry.get("id")
            q = entry.get("quote")
            ln = entry.get("line")
        else:
            d_id = entry
            q = quote_map.get(d_id)
            ln = None
        if not d_id or d_id not in idx or not q:
            continue
        p = idx[d_id]
        ok, why = _check_quote(p, q, ln, shown.get(d_id, ""))
        if ok:
            verified.append({"step": "shelf", "id": d_id, "path": tilde(p), "line": ln, "quote": str(q)})
        else:
            failures.append({"step": "shelf", "id": d_id, "path": tilde(p), "line": ln,
                             "quote": str(q)[:160], "reason": why})
    return verified, failures


def _verify_bridge_picks(run, picks):
    """Verify any quotes attached to bridge picks; return `(verified, failures)`."""
    verified, failures = [], []
    passages_path = run / "passages.txt"
    blocks = _shown_blocks(run, "passages.txt", r"--- (\S.*?)(?::\d+)?  \[")

    for entry in picks.get("bridges", []):
        if not isinstance(entry, dict):
            continue
        q = entry.get("quote")
        if not q:
            continue
        doc, ln = entry.get("doc"), entry.get("line")
        m = re.match(r"^(.*?):(\d+)$", str(doc or "").strip())
        if m:                                  # the passage header form, path:line (its section can be long)
            doc, ln = m.group(1), None
        target = untilde(str(doc)) if doc else str(passages_path)
        shown = tilde(target) if doc else "passages.txt"
        ok, why = _check_quote(target, q, ln if doc else None, blocks.get(shown, ""))
        if ok:
            verified.append({"step": "bridges", "path": shown, "line": ln, "quote": str(q)})
        else:
            failures.append({"step": "bridges", "path": shown, "line": ln,
                             "quote": str(q)[:160], "reason": why})

    quote_map = picks.get("quotes") if isinstance(picks.get("quotes"), dict) else {}
    for ref, q in quote_map.items():
        if not q:
            continue
        m = re.match(r"^(.*?)(?::(\d+))?$", str(ref))
        raw_doc = m.group(1) if m else str(ref)
        ln = int(m.group(2)) if m and m.group(2) else None
        target = untilde(raw_doc)
        ok, why = verify_quote(target, q, line=ln)
        if ok:
            verified.append({"step": "bridges", "path": tilde(target), "line": ln, "quote": str(q)})
        else:
            failures.append({"step": "bridges", "path": tilde(target), "line": ln,
                             "quote": str(q)[:160], "reason": why})
    return verified, failures


def _brief_shas(run):
    out = {}
    for name in ("brief-1-map.md", "brief-2-shelf.md", "brief-3-bridges.md"):
        p = run / name
        if p.is_file():
            out[name] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    return out


def _best_section(c, p, wordings):
    """Best-scoring section of `p` across all `wordings` using a single doc-scoped FTS lookup per wording."""
    row = c.execute("select id from docs where path=?", (p,)).fetchone()
    if not row:
        return None
    did = row[0]
    best = None  # (bm25_score, crumb, title, line, snip, num)
    bm25_expr = f"bm25(fts,{','.join(map(str, core.BM25_W))})"
    for w in wordings:
        primary, fallback, _ = core.parse_query(w)
        if not primary:
            continue
        hit, used_q = None, primary
        for cand in (primary, fallback):
            if not cand:
                continue
            try:
                hit = c.execute(
                    f"select s.id, s.crumb, s.title, s.line, {bm25_expr} "
                    "from fts join secs s on s.id=fts.rowid "
                    f"where fts match ? and s.doc=? order by {bm25_expr}, s.line limit 1",
                    (cand, did),
                ).fetchone()
                if hit:
                    used_q = cand
                    break
            except Exception:
                continue
        if hit and (best is None or hit[4] < best[0]):
            sid, crumb, title, line, score = hit
            best = (score, sid, crumb, title, line, used_q)
    if not best:
        return None
    _, sid, crumb, title, line, used_q = best
    info = core._hydrate_snippets(c, used_q, [(did, [(sid, crumb, title, line)])], max_secs=1)
    snip, num = info.get(sid, ("", 0))
    return (crumb, title, line, snip, num)


def passages(c, run, meta, map_picks, shelf_picks):
    W = meta["wordings"] + map_picks.get("wordings", [])
    base = [p for p in meta["base"] if core.kind_of(p) == "doc"][:PASSAGE_BASE]
    out = []
    for p in dict.fromkeys(base + _shelf_picks(run, shelf_picks)):
        s = _best_section(c, p, W)
        if s:
            crumb, ttl, line, snip, num = s
            body = c.execute("select f.body from secs s join docs d on d.id=s.doc join fts f on f.rowid=s.id "
                             "where d.path=? and s.line=?", (p, line)).fetchone()
            text = (body[0] if body else snip)[:PASSAGE_CHARS].replace("\n", " ")
            out.append(f"--- {tilde(p)}:{line}  [{' › '.join(x for x in (crumb, ttl) if x)}]\n{text}")
        else:
            out.append(f"--- {tilde(p)}  [{_title(c, p)}]")
    (run / "passages.txt").write_text(_mark("passages") + "\n".join(out) + "\n")
    (run / "brief-3-bridges.md").write_text(brief_bridges(run, (run / "question.txt").read_text().strip()))
    print(f"passages: {len(out)} documents (find's top {len(base)} + {len(out) - len(base)} more from the shelf)")
    _say_next(run, "brief-3-bridges.md")
    return {"results": len(out), "step": "passages"}


def result(c, run, meta, map_picks, shelf_picks, bridge_picks):
    base = meta["base"]
    shelf_docs = _shelf_picks(run, shelf_picks)
    bridges = bridge_picks.get("wordings", [])
    seen = set(base) | set(shelf_docs)
    fwd, via = [], {}
    if bridges:
        for path, mt, n, ss, sc, by in core.rank_many(c, bridges)[0]:
            if path in seen or core.kind_of(path) != "doc":
                continue
            fwd.append(path)
            via[path] = bridges[min(by, key=lambda x: x[1])[0]]
            if len(fwd) == FORWARD_N:
                break
    new_shelf = [p for p in shelf_docs if p not in set(base)]
    in_base = [p for p in shelf_docs if p in set(base)]

    from . import records as RC
    try:
        recs = RC.load()
    except Exception:
        recs = RC.Records({}, [])

    def _meta_tag(p, mt):
        bits = [core.tag(core.lineage(c, p))]
        ta = core.thread_activity(p)
        if ta:
            gap = (ta[1][0] - mt) / 86400
            if gap >= 7:
                bits.append(f"⚑ folder changed {gap:.0f} d after it ({_date(ta[1][0])})")
        rt = RC.tag(recs, p)
        if rt:
            bits.append(rt)
        return f"      [{' · '.join(bits)}]"

    def line(p, extra=""):
        mt = os.path.getmtime(p) if os.path.exists(p) else 0
        return f"  {tilde(p)}  ({_date(mt)})  {_title(c, p, 70)}{extra}\n{_meta_tag(p, mt)}"

    sv, sf = _verify_shelf_picks(run, shelf_picks)
    bv, bf = _verify_bridge_picks(run, bridge_picks)
    verified_quotes = sv + bv
    quote_failures = sf + bf
    why = {q["path"]: _quote_norm(q["quote"]) for q in sv}

    is_deep = meta.get("mode") == "deep"
    if is_deep:
        print(f"Wide cast: {len(new_shelf) + len(fwd)} documents beyond find's top {len(base)} "
              f"({len(new_shelf)} picked from the shelf, {len(fwd)} from bridge wordings)")
    else:
        print(f"Wide cast: {len(new_shelf)} documents beyond find's top {len(base)} "
              f"(picked from the shelf; rerun with --deep to add bridge wordings)")
    if map_picks.get("facets"):
        print("\nFacets the map step named: " + " · ".join(map_picks["facets"]))
    print("\nPicked from the shelf (inside the units/threads chosen + graph PPR):")
    for p in new_shelf:
        print(line(p))
        if tilde(p) in why:
            print(f'      picked for: "{why[tilde(p)]}"')
    if not new_shelf:
        print("  (none beyond find's top results)")
    if is_deep:
        print("\nFound through bridge wordings:")
        for p in fwd:
            print(line(p, f'   via "{via[p]}"'))
        if not fwd:
            print("  (none)")
    if in_base:
        print(f"\nAlso picked, already in find's top {len(base)}: " + ", ".join(tilde(p) for p in in_base))
    if quote_failures:
        print(f"\n⚑ dropped {len(quote_failures)} unverified quote(s) from wide picks:")
        for fail in quote_failures:
            loc = f"{fail['path']}:{fail['line']}" if fail.get("line") else fail["path"]
            print(f"  [{fail['step']}] {loc} ({fail['reason']}): {fail['quote']!r}")
    W = meta["wordings"] + map_picks.get("wordings", []) + bridges
    print("\nNext: open the ones that bear on the question, as you would find results (check dates; prefer the newest "
          "source). Before answering, include these wordings in the coverage check:\n"
          "  sieve gaps " + " ".join('"%s"' % w.replace('"', "") for w in W) + " --transcript auto"
          + "\nIf the user later names a document this missed, log it: sieve miss \"QUESTION\" --doc PATH --why \"...\"")
    rec = {"question": (run / "question.txt").read_text().strip(), "wordings": meta["wordings"],
           "map": map_picks, "shelf": [tilde(p) for p in shelf_docs], "bridges": bridge_picks,
           "forward": [[tilde(p), via[p]] for p in fwd], "base": [tilde(p) for p in base],
           "verified_quotes": verified_quotes, "quote_failures": quote_failures,
           "brief_shas": _brief_shas(run),
           "finished": datetime.datetime.now().isoformat(timespec="seconds")}
    (run / "result.json").write_text(json.dumps(rec, indent=1))
    return {"results": len(new_shelf) + len(fwd), "step": "result",
            "returned": [[tilde(p), []] for p in new_shelf + fwd],
            "quote_failures": len(quote_failures)}


def advance(c, run):
    """Do whichever step the run is waiting for (2 steps by default; 3 steps when started with --deep)."""
    run = _run_path(run)
    core.load_docs(c)
    meta = json.loads((run / "run.json").read_text())
    is_deep = meta.get("mode") == "deep"
    need = 3 if is_deep else 2
    picks = [_read_json(run / s) for s in STEPS]
    briefs = ["brief-1-map.md", "brief-2-shelf.md", "brief-3-bridges.md"]
    for k in range(need):
        if picks[k] is None:
            if not (run / briefs[k]).exists():
                break                          # its brief is built by the step before; fall through to build it
            state = "is unreadable" if (run / STEPS[k]).exists() else "isn't there yet"
            print(f"sieve wide: {run / STEPS[k]} {state}. The subagent for {briefs[k]} hasn't finished, or "
                  f"didn't write its picks; relaunch it once.")
            _say_next(run, briefs[k])
            return {"results": 0, "step": f"waiting-{k + 1}"}
    m, s, b = picks
    if is_deep:
        if b is not None:
            out = result(c, run, meta, m, s, b)
        elif s is not None:
            out = passages(c, run, meta, m, s)
        else:
            out = shelf(c, run, meta, m)
    else:
        if s is not None:
            out = result(c, run, meta, m, s, {})
        else:
            out = shelf(c, run, meta, m)
    out["run"] = run.name
    return out


def fast(c, question, wordings):
    """Zero-subagent wide cast (`W3_dense_p32` when semantic sidecar is active, else `W0`)."""
    t0 = time.time()
    core.load_docs(c)
    from . import map_hint as MH, semantic as SEM
    mg = MH.load()
    recs = _load_recs()
    base = [r[0] for r in core.rank_many(c, wordings, hydrate_top=0)[0] if core.kind_of(r[0]) == "doc"][:BASE_N]
    bset = set(base)

    # W0: damped-PPR graph neighbor units from base30 seeds + matching scribe records' first cited prose doc
    graph_docs, rec_docs, sem_docs = [], [], []
    seed_tops = collections.Counter()
    linked_by_unit = collections.defaultdict(list)
    if mg:
        seed_paths = base[:15]
        for p in seed_paths:
            u = MH.unit_of(mg, p)
            if u:
                seed_tops[u] += 1
        if seed_paths:
            marks = ",".join("?" * len(seed_paths))
            link_counts = collections.defaultdict(collections.Counter)
            for src_p, tgt_p in c.execute(
                f"select d.path, td.path from links l "
                f"join docs d on d.id = l.doc "
                f"join docs td on td.path = l.target "
                f"where d.path in ({marks})",
                seed_paths,
            ):
                if tgt_p in bset or core.kind_of(tgt_p) != "doc":
                    continue
                su = MH.unit_of(mg, src_p)
                tu = MH.unit_of(mg, tgt_p)
                if not su or not tu or su == tu:
                    continue
                link_counts[tu][tgt_p] += 1
            for tu, cnt in link_counts.items():
                linked_by_unit[tu] = [p for p, _n in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))]
        for u in MH.ppr_expand_units(mg, seed_tops, k=12):
            for p in linked_by_unit.get(u, ()):
                if p not in bset and p not in graph_docs:
                    graph_docs.append(p)
                    break
            cands = _docs_under(c, u)
            cands = sorted(cands, key=lambda d: (not bool(LEAD.match(os.path.basename(d[0]))), -d[1]))
            for p, _mt in cands:
                if p not in bset and p not in graph_docs:
                    graph_docs.append(p)
                    break
        for tu in seed_tops:
            for p in linked_by_unit.get(tu, ()):
                if p not in bset and p not in graph_docs:
                    graph_docs.append(p)
                    break
    if recs:
        rh = recs.match(wordings)
        for rid in sorted(rh, key=lambda r: (-len(rh[r]), min(rh[r])))[:10]:
            for p, _ln in recs.recs[rid].cites:
                if p not in bset and p not in graph_docs and core.kind_of(p) == "doc" and p not in rec_docs:
                    rec_docs.append(p)
                    break
            if len(rec_docs) >= 8:
                break

    # W3_dense_p32: embed scribe map units + query, expand with PPR, rank prose docs by cosine inside those units
    if mg and SEM.is_active():
        smap, n_u = build_scribe_map(c, mg, recs)
        if smap and n_u:
            lines = [ln.strip() for ln in smap.splitlines() if ln.strip()]
            units = [untilde(ln.split(" |", 1)[0].strip()).rstrip("/") for ln in lines]
            q_str = re.sub(r'[()|*"<>]', " ", question + " " + " ".join(wordings))
            vecs = SEM.encode_texts(lines + [" ".join(q_str.split())])
            if vecs and len(vecs) == len(lines) + 1:
                uvs, qv = vecs[:-1], vecs[-1]
                scored = [(sum(a * b for a, b in zip(uv, qv)), units[i]) for i, uv in enumerate(uvs)]
                scored.sort(key=lambda x: -x[0])
                sem_units = [u for _, u in scored[:12]]
                seeds = collections.Counter(seed_tops)
                for rk, u in enumerate(sem_units[:8], 1):
                    if u in mg.nodes:
                        seeds[mg.nodes[u].get("top") or u] += 1.5 / rk
                all_units = list(dict.fromkeys(sem_units + MH.ppr_expand_units(mg, seeds, k=6)))
                exclude = bset | set(graph_docs) | set(rec_docs)
                sem_docs = [p for p in SEM.rank_in_units(q_str, all_units, exclude=exclude, top_n=12)
                            if core.kind_of(p) == "doc"]

    extras = list(dict.fromkeys(graph_docs + rec_docs + sem_docs))
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run = runs_dir() / f"{stamp}-{secrets.token_hex(2)}"
    run.mkdir(parents=True)
    (run / "question.txt").write_text(question.strip() + "\n")
    mode_tag = "W3_dense_p32" if sem_docs else "W0"
    print(f"Wide cast (--fast, 0 subagents, {mode_tag}): {len(extras)} documents beyond find's top {len(base)} "
          f"({len(graph_docs)} graph PPR, {len(rec_docs)} scribe records, {len(sem_docs)} semantic) · {time.time() - t0:.1f}s")
    for label, group_docs in (
        ("From linked units (scribe map PPR):", graph_docs),
        ("Cited by matching scribe records:", rec_docs),
        ("From semantic unit router (potion-retrieval-32M):", sem_docs),
    ):
        if not group_docs:
            continue
        print(f"\n{label}")
        for p in group_docs:
            mt = os.path.getmtime(p) if os.path.exists(p) else 0
            print(f"  {tilde(p)}  ({_date(mt)})  {_title(c, p, 70)}")
            print(f"      [{_doc_meta_tag(c, recs, p, mt)}]")
    if not extras:
        print("  (none beyond find's top results)")
    print("\nNext: open the ones that bear on the question, check dates, and before answering run:\n"
          "  sieve gaps " + " ".join('"%s"' % w.replace('"', "") for w in wordings) + " --transcript auto")
    rec = {
        "question": question.strip(), "wordings": wordings, "mode": "fast", "variant": mode_tag,
        "base": [tilde(p) for p in base], "graph": [tilde(p) for p in graph_docs],
        "records": [tilde(p) for p in rec_docs], "semantic": [tilde(p) for p in sem_docs],
        "finished": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    (run / "result.json").write_text(json.dumps(rec, indent=1))
    return {"results": len(extras), "step": "fast", "run": run.name, "variant": mode_tag,
            "returned": [[tilde(p), []] for p in extras]}
