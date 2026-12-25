"""Wide cast: for surveys, inventories and many-faceted questions, look one level wider than `find`.

Code prepares every packet. A cheap model only chooses from what it is shown, in three small subagent calls that
the host agent launches. sieve itself never calls a model.

  1. map      every thread folder on one line (newest date, doc count, lead titles) → pick threads + wordings
  2. shelf    the documents inside the picked threads, best keyword match first,
              each with its best-matching section and a short extract           → pick documents
  3. bridges  the best passage of each document found so far                       → name bridge concepts
  then        the bridge wordings are searched and the new documents kept          (sieve-forward)

  sieve wide "QUESTION" -w "wording" ...    start a run: writes the map and the first brief
  sieve wide --next RUN                    after each subagent: build the next packet, or print the result

Each run is a folder under <index folder>/wide/ that holds the question, the packets, briefs, picks and the
result, so a run can be replayed and turned into a test case. Measured on 7 breadth questions with 40 known answer
documents: find's fused top 30 held 19 of them; map + shelf + bridges brought that to 28, at ~53 documents per
question in all. Giving each shelf line an extract of the document's best section (not only its title) lifted
the shelf step from 24–25 to 28–29 of the 40 in two repetitions, at the same number of documents (~+35 % tokens).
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


def brief_map(run, question):
    return f"""You are helping a document search tool decide WHERE to look before it searches. You will read a map of a user's working folders and pick the ones worth searching for a question.

Rules:
- Besides this brief, read exactly one file: {run}/map.txt (use Read with allow_large, or read it in parts). Do NOT search, grep, list or open any other file. Judge from the map alone.
- Each map line is: thread folder | newest date | doc count | titles of its lead documents. Newest first.

{_q(question)}
Task:
1. First list the distinct FACETS this question could cover in this user's work (think broadly: different levels, kinds, and angles the answer could live under; the obvious reading is usually too narrow).
2. Pick up to 15 thread folders from the map most likely to hold the answer, covering all facets, not just the obvious one. Copy folder paths exactly as written in the map.
3. Write 6–10 search wordings (3–8 words each) that together cover the facets, using the vocabulary the map's titles use.

Write your answer as JSON to {run}/{STEPS[0]} and also return it as your final message:
{{"facets": ["..."], "threads": ["~/..."], "wordings": ["..."]}}
"""


def brief_shelf(run, question):
    return f"""You help a document search tool pick which documents to open. Besides this brief, read exactly one file and judge from it alone: {run}/shelf.txt (Read it; use allow_large if needed). Do not search, grep, list or open anything else.

The file lists, per project folder ("thread"), its documents: id | path inside the thread | date | title. Under a document, an indented line starting with › shows its best-matching passage for the search: the section heading, then a short extract with the matched words in «». Documents with no match have no such line. They are ordered best keyword match first, but keyword match is often wrong; titles, paths and extracts are your evidence (an extract is a small sample, not the whole document).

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

Write 5–8 search wordings (2–6 words each), one per bridge concept, in the vocabulary the passages use. Write JSON to {run}/{STEPS[2]} and return it as your final message:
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
    print(f"\nNext: launch ONE subagent on the cheapest model (e.g. haiku) with exactly this prompt:\n"
          f"    Read {run / brief} and follow it exactly.\n"
          f"When it has finished, run:  sieve wide --next {run}")


def start(c, question, wordings):
    t0 = time.time()
    core.load_docs(c)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run = runs_dir() / f"{stamp}-{secrets.token_hex(2)}"
    run.mkdir(parents=True)
    th = threads(c)
    (run / "map.txt").write_text(_mark("thread map") + build_map(c, th))
    base = [r[0] for r in core.rank_many(c, wordings)[0]][:BASE_N]
    (run / "question.txt").write_text(question.strip() + "\n")
    (run / "run.json").write_text(json.dumps({"wordings": wordings, "base": base, "started": stamp,
                                              "threads_in_map": len(th)}, indent=1))
    (run / "brief-1-map.md").write_text(brief_map(run, question.strip()))
    print(f"wide cast run: {run}\n  map: {len(th)} threads ({(run / 'map.txt').stat().st_size // 1024} KB), "
          f"baseline: find's top {len(base)} for your {len(wordings)} wordings · {time.time() - t0:.1f}s")
    _say_next(run, "brief-1-map.md")
    return {"results": 0, "run": run.name, "step": "start"}


def _norm_thread(t):
    return untilde(t.split(" |")[0].strip()).rstrip("/")


def shelf(c, run, meta, map_picks):
    th = threads(c)
    picked, ignored = [], []
    for raw in map_picks.get("threads", []):
        t = _norm_thread(raw)
        if t in th:
            picked.append((t, [p for p, _ in th[t]]))
        else:                                  # a sub-folder or a mistyped folder: take what sits under it
            docs = [p for ts in th.values() for p, _ in ts if p.startswith(t + "/")]
            (picked.append((t, docs)) if docs else ignored.append(raw))
    # ranked by the agent's wordings plus the map step's (the long verbatim question is left out: slow, and the
    # map wordings already carry its facets)
    fused = core.rank_many(c, meta["wordings"] + map_picks.get("wordings", []))[0]
    pos = {r[0]: i for i, r in enumerate(fused)}
    best = {r[0]: r[3][0] for r in fused if r[3]}     # each doc's best section, with its FTS5 snippet
    out, idx, n = [], {}, 0
    for t, docs in picked:
        docs = sorted(docs, key=lambda p: pos.get(p, 10 ** 9))
        shown = docs[:SHELF_CAP]
        out.append(f"\n### {tilde(t)}  ({len(docs)} docs, {len(shown)} shown, best match first)")
        for p in shown:
            n += 1
            idx[f"d{n}"] = p
            mt = os.path.getmtime(p) if os.path.exists(p) else 0
            title = _title(c, p)
            out.append(f"d{n} | {p[len(t) + 1:]} | {_date(mt)} | {title}")
            x = _extract(best.get(p), title)
            if x:
                out.append(x)
    (run / "shelf.txt").write_text(_mark("shelf") + "\n".join(out).lstrip() + "\n")
    (run / "shelf.idx.json").write_text(json.dumps(idx))
    (run / "brief-2-shelf.md").write_text(brief_shelf(run, (run / "question.txt").read_text().strip()))
    print(f"shelf: {len(picked)} threads, {n} documents listed"
          + (f"; not in the map, ignored: {', '.join(ignored)}" if ignored else ""))
    _say_next(run, "brief-2-shelf.md")
    return {"results": n, "step": "shelf", "threads": len(picked)}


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
    for w in wordings:
        for path, mt, n, ss in core.rank(c, w, within=p)[0]:
            if path == p and ss:
                return ss[0]
    return None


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

    def line(p, extra=""):
        mt = os.path.getmtime(p) if os.path.exists(p) else 0
        return f"  {tilde(p)}  ({_date(mt)})  {_title(c, p, 70)}{extra}"

    sv, sf = _verify_shelf_picks(run, shelf_picks)
    bv, bf = _verify_bridge_picks(run, bridge_picks)
    verified_quotes = sv + bv
    quote_failures = sf + bf
    why = {q["path"]: _quote_norm(q["quote"]) for q in sv}

    print(f"Wide cast: {len(new_shelf) + len(fwd)} documents beyond find's top {len(base)} "
          f"({len(new_shelf)} picked from the shelf, {len(fwd)} from bridge wordings)")
    if map_picks.get("facets"):
        print("\nFacets the map step named: " + " · ".join(map_picks["facets"]))
    print("\nPicked from the shelf (inside the threads the map step chose):")
    for p in new_shelf:
        print(line(p))
        if tilde(p) in why:
            print(f'      picked for: "{why[tilde(p)]}"')
    if not new_shelf:
        print("  (none beyond find's top results)")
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
    """Do whichever step the run is waiting for."""
    run = _run_path(run)
    core.load_docs(c)
    meta = json.loads((run / "run.json").read_text())
    picks = [_read_json(run / s) for s in STEPS]
    briefs = ["brief-1-map.md", "brief-2-shelf.md", "brief-3-bridges.md"]
    for k, pk in enumerate(picks):
        if pk is None:
            if not (run / briefs[k]).exists():
                break                          # its brief is built by the step before; fall through to build it
            state = "is unreadable" if (run / STEPS[k]).exists() else "isn't there yet"
            print(f"sieve wide: {run / STEPS[k]} {state}. The subagent for {briefs[k]} hasn't finished, or "
                  f"didn't write its picks; relaunch it once.")
            _say_next(run, briefs[k])
            return {"results": 0, "step": f"waiting-{k + 1}"}
    m, s, b = picks
    if b is not None:
        out = result(c, run, meta, m, s, b)
    elif s is not None:
        out = passages(c, run, meta, m, s)
    else:
        out = shelf(c, run, meta, m)
    out["run"] = run.name
    return out
