"""sieve: find, rank and trace your working documents. Local only: no model, no network.

  sieve init FOLDER [FOLDER ...]       write a config that indexes these folders, then build
  sieve add-root FOLDER                index one more folder
  sieve discover [ACTION] [PATH ...]   watch configured dirs for new projects (run|list|status|baseline|ignore|unignore)
  sieve find "wording" ["other wording" ...] [-n 15] [--in PATH_PART] [--since YYYY-MM-DD] [--recent] [--all-terms] [--no-semantic] [--snippets]
  sieve lineage FILE                   what it cites, what cites it, data beside it, status words
  sieve stale FILE                     its claims beside the disk: folder dates and counts, newer docs and citers
  sieve usage [--days 14]              what the local usage log shows (calls, wordings, follow-ups)
  sieve routes learn [--full] [--hook] | stats | eval [--json FILE] | misses [--days N]
                                       what each find led to, from Claude Code and Antigravity transcripts
  sieve miss "QUESTION" --doc PATH[:LINE] [--why TEXT] [--cause CAUSE]  /  sieve miss --list
                                       log a document an answer missed (sieve fills in the session's finds)
  sieve carto ...                      moved to scribe (2026-12-14): `scribe map ...`
  sieve gaps "wording" ... --transcript auto   matching sections never read; summaries missing their numbers
  sieve wide "QUESTION" -w "wording" ... [--fast|--deep]  /  sieve wide --next RUN
                                       one level wider for surveys: 2-step scribe map → shelf (or --fast 0-subagent,
                                       --deep 3-step with bridge wordings); cheap subagents make each choice
  sieve semantic setup|build|status|on|off     optional local semantic sidecar (potion-retrieval-32M via model2vec)
  sieve visual setup|build|status|on|off       optional two-speed local PDF visual extraction sidecar
  sieve scan [PATHS...] [--terms-file F] [--term T] [--pattern RE] [--allow W] [--staged]
                                       scan paths or staged diff for caller-configured sensitive terms
  sieve tree FILE / sieve show FILE LINE|#N      outline with section numbers / one section
  sieve build [--full] / sieve stats / sieve doctor
  sieve install-skill [--project DIR] [--no-claude-md]  the skill (default ~/.claude/skills/sieve) + CLAUDE.md block

Matching is by word. Give several wordings of one question: results are fused by reciprocal rank, so
documents that several wordings agree on rise. See README.md and docs/
"""
import argparse, collections, datetime, json, os, re, shutil, sqlite3, sys, time
from pathlib import Path

from . import core
from .formats import doc_sections

SKILL_SRC = Path(__file__).resolve().parent / "skill"


def cmd_init(a):
    cfg = core.CFG
    if cfg.path.exists() and not a.force:
        raise SystemExit(f"sieve: {cfg.path} exists. Use `sieve add-root FOLDER`, edit it, or pass --force.")
    roots = [os.path.abspath(os.path.expanduser(r)) for r in a.folders]
    missing = [r for r in roots if not os.path.isdir(r)]
    if missing:
        raise SystemExit(f"sieve: not a folder: {', '.join(missing)}")
    cfg.data["roots"] = roots
    cfg.save()
    print(f"wrote {cfg.path}\n  roots: {', '.join(roots)}\n  index: {cfg.index}")
    cfg = core.reload()
    if not a.no_build:
        c, _ = core.connect()
        core.build(c)


def cmd_add_root(a):
    cfg = core.CFG
    r = os.path.abspath(os.path.expanduser(a.folder))
    if not os.path.isdir(r):
        raise SystemExit(f"sieve: not a folder: {r}")
    if r in cfg.roots:
        print(f"already a root: {r}")
        return
    cfg.data["roots"] = cfg.data["roots"] + [r]
    cfg.save()
    print(f"added {r} to {cfg.path}; run `sieve build` (or any `find`) to index it")


def cmd_discover(a):
    from . import discover as DISC
    cfg = core.CFG
    act = a.action or "run"
    if act == "status":
        st = DISC.status(cfg)
        if a.json:
            print(json.dumps(st, indent=2))
            return 0
        print(f"discover: {'enabled' if st['enabled'] else 'disabled'} · mode: {st['mode']} · rules: {st['rules']}")
        if st["dirs"]:
            print("  dirs: " + ", ".join(core.short(d) for d in st["dirs"]))
        if st["missing_dirs"]:
            print("  ⚑ missing dirs: " + ", ".join(core.short(d) for d in st["missing_dirs"]))
        print(f"  state: {core.short(st['state_path'])} (last scan: {st['last_scan'] or 'never'})")
        print(f"  added: {st['added']} · ignored: {st['ignored']} · suggested: {st['suggested']}")
        for p in st["suggested_paths"]:
            print(f"    suggested: {core.short(p)}")
        return 0
    if act == "ignore":
        if not a.paths:
            print("error: discover ignore requires at least one path", file=sys.stderr)
            return 2
        done = DISC.ignore(cfg, a.paths, why=a.why)
        if a.json:
            print(json.dumps({"ignored": done}, indent=2))
        else:
            for p in done:
                print(f"ignored: {core.short(p)} ({a.why})")
        return 0
    if act == "unignore":
        if not a.paths:
            print("error: discover unignore requires at least one path", file=sys.stderr)
            return 2
        done = DISC.unignore(cfg, a.paths)
        if a.json:
            print(json.dumps({"unignored": done}, indent=2))
        else:
            for p in done:
                print(f"unignored: {core.short(p)}")
        return 0
    if act == "baseline":
        res = DISC.baseline(cfg, dry_run=a.dry_run)
        if a.json:
            print(json.dumps(res, indent=2))
        else:
            verb = "would baseline" if a.dry_run else "baselined"
            print(f"{verb} {len(res['baselined'])} project(s)")
            for p in res["baselined"]:
                print(f"  {core.short(p)}")
        return 0
    dry = a.dry_run or (act == "list")
    res = DISC.sync(cfg, dry_run=dry, force_apply=a.apply, recheck=a.recheck)
    if a.json:
        print(json.dumps(res, indent=2, default=str))
        return 0
    if not DISC.is_enabled(cfg) and not res["matches"]:
        print(f"discover: disabled (set \"discover\": {{\"enabled\": true, \"dirs\": [...]}} in {cfg.path})")
        return 0
    if dry:
        print(f"discover ({res['mode']}, dry-run): {len(res['matches'])} match(es)")
        for m in res["matches"]:
            print(f"  [{m['rule']}] {core.short(m['path'])} — {m['reason']}")
        return 0
    if res["added"]:
        print(f"discover: added {len(res['added'])} root(s) to {cfg.path}")
        for p in res["added"]:
            print(f"  + {core.short(p)}")
    elif res["suggested"]:
        print(f"discover: {len(res['suggested'])} suggestion(s) recorded (run `sieve discover --apply` to add)")
        for p in res["suggested"]:
            print(f"  ? {core.short(p)}")
    else:
        print("discover: no new projects")
    return 0


HUB_MIN = 8            # cited by at least this many documents: worth a `sieve lineage`
STALE_DAYS = 7         # the document's own folder changed this many days after it: worth a `sieve stale`


def _like_prefix(prefix):
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _quote(q):
    return '"' + q.replace('"', '\\"') + '"'


def worktree_notes(path, mt, wt_newer, wt_copy):
    """A worktree's copy of this document, newer than it; or this document is itself a worktree's copy."""
    out = []
    if path in wt_copy:
        t, br = wt_copy[path]
        out.append(f"worktree copy ({br}) of {core.short(t)}")
    for p, br, m in wt_newer.get(path, []):
        if m > mt:
            out.append(f"⚑ a worktree ({br}) has a newer copy ({core.day(m)}): {core.short(p)}")
    if path not in wt_copy:        # documents a worktree added beside this one (new run records, say)
        d = os.path.dirname(path) + os.sep
        new = collections.Counter(br for t, xs in wt_newer.items() if t.startswith(d) and not os.path.exists(t)
                                  for _, br, m in xs if m > mt)
        for br, k in new.items():
            out.append(f"⚑ a worktree ({br}) has {k} newer document{'s' if k > 1 else ''} under this folder, not on the trunk")
    return out


def cmd_find(c, a):
    use_sem = not getattr(a, "no_semantic", False)
    ranked, capped = core.rank_many(c, a.queries, a.within, a.since, a.all_terms, semantic=use_sem)
    multi = len(a.queries) > 1
    pool = ranked[:200]
    meta50 = core.doc_meta_map(c, [r[0] for r in ranked[:50]])

    def _eff_ts(path, mt):
        dm = meta50.get(path)
        return dm["doc_date"] if (dm and dm.get("doc_date")) else mt

    act = {}                                          # path -> (thread folder, newest mtime) or None
    for p, *_ in pool[:60]:
        ta = core.thread_activity(p)
        act[p] = (ta[0], ta[1][0]) if ta else None
    if a.recent:            # the 50 most relevant, newest first by the document's own date (a busy shared
        pool = sorted(pool[:50], key=lambda r: _eff_ts(r[0], r[1]), reverse=True)   # folder would float everything in it)
    from . import records as RC
    try:
        recs = RC.load()
    except Exception:                                 # a broken export must never break find
        recs = RC.Records({}, [])
    block_ids, tag_ids = [], []
    rblock = RC.block(recs, a.queries, [r[0] for r in pool[:max(a.n, 15)]], shown=block_ids)
    if rblock:
        print("\n".join(rblock) + "\n")
    now = datetime.datetime.now().timestamp()
    top30 = ranked[:30]                     # newest among the relevant, not among everything that shares a word
    newest = sorted(top30, key=lambda r: _eff_ts(r[0], r[1]), reverse=True)[:3]
    week = sum(1 for r in top30 if now - _eff_ts(r[0], r[1]) < 7 * 86400)
    if newest:
        print("newest of the top 30: " + " · ".join(f"{core.short(p)} ({core.day(_eff_ts(p, mt))}, #{ranked.index(r) + 1})"
                                                    for r in newest for p, mt in [r[:2]])
              + f"\n{week} of the top 30 changed in the last 7 days"
              + (" · newest first (--recent)" if a.recent else ""))
    hubs, stale, returned = [], [], []
    wt_newer, wt_copy = core.worktree_copies(c)
    from . import catalog as CAT, visual as VIS
    top_paths = [r[0] for r in pool[:a.n]]
    show_snippets = bool(getattr(a, "snippets", False) or core.CFG.data.get("find_snippets", False))
    census_map = CAT.load_census(c, top_paths)
    meta_by_path = core.doc_meta_map(c, top_paths)
    vis_by_path = core.visual_counts_map(c, top_paths)
    vis_ext_by_path = VIS.extracted_counts_map(c, top_paths)
    today_ts = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
    for path, mt, hits, ss, sc, by in pool[:a.n]:
        returned.append([path.replace(core.HOME, "~"), [line for _, _, line, _, _ in ss[:2]]])
        which = f", wordings {','.join(str(q + 1) for q, _ in by)}" if multi else ""
        dm = meta_by_path.get(path) or {}
        date_bit = core.day(mt)
        if dm.get("doc_date") and abs(dm["doc_date"] - mt) > 86400:
            date_bit += f" · doc {core.day(dm['doc_date'])}"
        print(f"\n{path.replace(core.HOME, '~')}  ({date_bit}, {hits} section hits{which})")
        lin = core.lineage(c, path)
        extra = []
        if dm.get("status") in core.STALE_STATUSES:
            extra.append(f"⚑ frontmatter status: {dm['status']}")
        elif dm.get("status") in core.DRAFT_STATUSES:
            extra.append(f"status: {dm['status']}")
        if dm.get("review_date") and dm["review_date"] < today_ts:
            extra.append(f"⚑ review overdue ({core.day(dm['review_date'])})")
        if dm.get("scanned"):
            extra.append("⚑ image-only PDF (OCR required)")
        elif (vis_by_path.get(path) or {}).get("count", 0) > 0:
            vc = vis_by_path[path]
            n_tot = vc["count"]
            n_ext = vis_ext_by_path.get(path, 0)
            if n_ext >= n_tot:
                extra.append(f"visual-extract: {n_ext} extracted (unverified)")
            elif n_ext > 0:
                extra.append(f"visual-extract: {n_ext}/{n_tot} extracted (unverified) · ⚑ {n_tot - n_ext} unextracted")
            else:
                extra.append(f"⚑ {n_tot} unextracted visual(s)")
        citers = {p for p, _, _ in lin["cited_by"]}
        if len(citers) >= HUB_MIN:
            top = lin["cited_by"][0][0]                # cited_by is newest first
            tmt = c.execute("select mtime from docs where path=?", (top,)).fetchone()
            extra.append(f"hub: newest citer {core.day(tmt[0]) if tmt else '?'} {os.path.basename(top)}")
            hubs.append((path, len(citers)))
        if path not in act:
            t = core.thread_activity(path)
            act[path] = (t[0], t[1][0]) if t else None
        ta = act[path]
        if ta:
            gap = (ta[1] - mt) / 86400
            if gap >= STALE_DAYS:
                extra.append(f"⚑ its folder changed {gap:.0f} d after it ({core.day(ta[1])})")
                if core.kind_of(path) == "doc":       # a data file's folder moving is normal; prose may be stale
                    stale.append((path, gap))
            else:
                extra.append(f"folder last active {core.day(ta[1])}")
        extra += worktree_notes(path, mt, wt_newer, wt_copy)
        rt = RC.tag(recs, path, shown=tag_ids)
        if rt:
            extra.append(rt)
        print(f"   [{core.tag(lin)}{' · ' + ' · '.join(extra) if extra else ''}]")
        cen = census_map.get(path)
        if cen and not cen.get("error"):
            span = CAT.match_span(c, path, a.queries, cen)
            for cl in CAT.format_census_lines(cen, span):
                print(cl)
        if show_snippets:
            for crumb, title, line, snip, num in ss[:2]:
                print(f"   :{line} #{num}  {(crumb + ' > ') if crumb else ''}{title}"[:200])
                print("      " + " ".join(snip.split())[:260])
    shown = {r[0] for r in pool[:a.n]}
    rest = collections.Counter(core.group(r[0]) for r in ranked[:200] if r[0] not in shown)
    print(f"\n{len(ranked)} documents matched{' (section cap reached)' if capped else ''}, "
          f"{min(a.n, len(ranked))} shown. Next best (to rank 200), by area; narrow with --in:")
    for g, k in rest.most_common(25):
        print(f"   {k:4d}  {g}")
    from . import map_hint as MH
    try:
        lblock, lunits = MH.hint([r[0] for r in pool[:max(a.n, 15)]])
    except Exception:
        lblock, lunits = [], []
    if lblock:
        print("\n" + "\n".join(lblock))
    from . import routes as RT
    try:
        rt_block, rt_paths = RT.block(a.queries, shown, within=a.within, since=a.since, conn=c)
    except Exception:
        rt_block, rt_paths = [], []
    if rt_block:
        print("\n" + "\n".join(rt_block))
    skipped_hits = core.matching_skipped(c, a.queries) if core.CFG.data.get("skipped_hints", True) else []
    if skipped_hits:
        print("\nUnindexed files matching query terms (enable \"office_pdf\": true or inspect directly):")
        for sp, sext, ssz in skipped_hits:
            sz_lbl = f"{ssz / 1024:.0f} KB" if ssz >= 1024 else f"{ssz} B"
            print(f"   {core.short(sp)}  ({sext}, {sz_lbl})")
    # next steps: only the ones this result calls for, plus the coverage check before answering
    print("\nNext steps for this result:")
    for p, k in sorted(hubs, key=lambda x: -x[1])[:2]:
        print(f"   hub (cited by {k}): an error in it spreads → sieve lineage {p.replace(core.HOME, '~')}")
    for p, g in stale[:3]:                            # in relevance order
        print(f"   its folder moved on ({g:.0f} d) → check it against disk: sieve stale {p.replace(core.HOME, '~')}")
    if not a.recent:
        print("   'where are we on X'? → rerun with --recent (the most relevant, newest first)")
    print("   survey, multi-part question, or output you cut? before answering → sieve gaps " + " ".join(_quote(q) for q in a.queries) + " --transcript auto")
    # what was shown, in display order, with the section lines printed: the raw material for routes
    # `recorded` is now the number of records the block names (it was the block's line count less the header, which
    # also counted the footer and the "… more" line). The ids are what scribe's exposure measure reads: which records
    # this find put in front of the agent, in the block and in hit tags
    return {"results": len(ranked), "hints": {"hub": len(hubs), "stale": len(stale), "recorded": len(block_ids),
                                              "recorded_ids": block_ids,
                                              "tagged_ids": list(dict.fromkeys(tag_ids)),
                                              "linked_units": len(lunits),
                                              "routes_shown": len(rt_paths)},
            "returned": returned}


def print_missing(c, path, cap=8):
    """'cites N paths missing now' for anchored references only (a markdown link, an absolute or ~ path, ./ or ../
    to a file), with an unconfirmed 'moved to?' where a file of the same name is indexed elsewhere. Bare relative
    paths sieve couldn't place print nothing: they are kept as unresolved, never reported missing and never counted
    as checked (most are written from a repo root or another project, so a count would show on most documents and
    say nothing). Silent for documents under config missing_refs_skip."""
    gone = [m for m in core.missing_refs(c, path) if m[3] == "anchored"]
    if gone:
        print(f"\n  ⚑ cites {len(gone)} path{'s' if len(gone) > 1 else ''} missing now:")
        for line, raw, _, _, guess, _ in gone[:cap]:
            print(f"     :{line}  {raw[:110]}" + (f"   → moved to? {core.short(guess)} (unconfirmed guess)" if guess else ""))
        if len(gone) > cap:
            print(f"     … {len(gone) - cap} more")
    return gone


def cmd_lineage(c, path):
    lin = core.lineage(c, path)
    print(f"{core.short(path)}\n  {core.tag(lin)}")
    if lin["chain_to_data"] and lin["hops_to_data"]:
        print("  path to data: " + " → ".join(core.short(p) for p in lin["chain_to_data"]))
    for k in ("data", "doc", "code", "dir", "other"):
        v = lin["cites"].get(k, [])
        if v:
            print(f"  cites {k} ({len(v)}):")
            for t in v[:12]:
                print(f"     {core.short(t)}")
            if len(v) > 12:
                print(f"     … {len(v) - 12} more")
    if lin["beside_data"]:
        print(f"  data beside it ({lin['beside'].get('data', 0)}): " +
              ", ".join(os.path.relpath(p, os.path.dirname(path)) for p in lin["beside_data"][:10]))
    if lin["cited_by"]:
        print(f"  cited by ({len({p for p, _, _ in lin['cited_by']})} docs):")
        for p, n, _ in lin["cited_by"][:12]:
            print(f"     {core.short(p)}:{n}")
    for label, rows in (("status words here", [(path, n, t) for n, t in lin["status_here"]]),
                        ("status words where cited", lin["status_in_citing"])):
        if rows:
            print(f"  ⚑ {label}:")
            for p, n, t in rows[:6]:
                print(f"     {core.short(p)}:{n}  {t[:150]}")
    print_missing(c, path)


COUNT_RE = re.compile(r"\b\d[\d,]*(?:\.\d+)?\s+(?:[\w'-]+\s+){0,2}(?:files?|books?|docs?|documents?|items?|texts?|novels?|"
                      r"chapters?|epubs?|rows?|sheets?|runs?|stories|story|samples?|records?|entries|titles?|"
                      r"paragraphs?|scenes?|authors?|folders?|tests?|cases?)\b", re.I)
STATE_RE = re.compile(r"(?:\b(?:acquired?|downloaded|fetched|bought|done|complete[d]?|remaining|pending|"
                      r"to do|todo|not (?:yet )?(?:run|started|done))\b.{0,30}\b\d[\d,]*\b|"
                      r"\b\d[\d,]*\b.{0,30}\b(?:acquired|downloaded|fetched|bought|done|complete[d]?|remaining|pending)\b)", re.I)


def cmd_stale(c, path):
    """Is this document still true on disk? Its date against its folder, newer documents beside it, its own
    count and status claims next to what the folders it cites hold now, and newer documents citing it.
    Retrieval only: sieve sets claims beside the disk; the reader decides whether they disagree."""
    st = os.stat(path)
    mt = st.st_mtime
    lin = core.lineage(c, path)
    dm = core.doc_meta_map(c, [path]).get(path) or {}
    date_lbl = f"modified {core.day(mt)}"
    if dm.get("doc_date") and abs(dm["doc_date"] - mt) > 86400:
        date_lbl += f", doc date {core.day(dm['doc_date'])}"
    print(f"{core.short(path)}  ({date_lbl})\n  [{core.tag(lin)}]")
    if dm.get("status") in core.STALE_STATUSES:
        print(f"  ⚑ frontmatter status: {dm['status']}")
    elif dm.get("status") in core.DRAFT_STATUSES:
        print(f"  status: {dm['status']}")
    today_ts = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
    if dm.get("review_date") and dm["review_date"] < today_ts:
        print(f"  ⚑ review overdue ({core.day(dm['review_date'])})")
    if dm.get("scanned"):
        print("  ⚑ image-only PDF (OCR required)")
    else:
        from . import visual as VIS
        vc = core.visual_counts_map(c, [path]).get(path)
        if vc and vc["count"] > 0:
            n_tot = vc["count"]
            n_ext = VIS.extracted_counts_map(c, [path]).get(path, 0)
            if n_ext >= n_tot:
                print(f"  visual-extract: {n_ext} extracted (unverified)")
            elif n_ext > 0:
                print(f"  visual-extract: {n_ext}/{n_tot} extracted (unverified) · ⚑ {n_tot - n_ext} unextracted")
            else:
                print(f"  ⚑ {n_tot} unextracted visual(s) across {vc['pages']} page(s)")
    for note in worktree_notes(path, mt, *core.worktree_copies(c)):
        print(f"  {note}")
    ta = core.thread_activity(path)
    unit = ta[0] if ta else os.path.dirname(path)
    if ta:
        newest, nfiles, capped = ta[1]
        gap = (newest - mt) / 86400
        print(f"  its folder {core.short(unit)}: last change {core.day(newest)}"
              f"{f' ({gap:+.0f} d vs this doc)' if abs(gap) >= 1 else ''}, {nfiles}{'+' if capped else ''} files")
    newer = c.execute("select path, mtime from docs where path like ? escape '\\' and path<>? and mtime>? order by mtime desc",
                      (_like_prefix(unit.rstrip('/') + '/'), path, mt + 86400)).fetchall()
    newer_data = [x for x in newer if core.kind_of(x[0]) != "doc"]
    newer = [x for x in newer if core.kind_of(x[0]) == "doc"]
    if newer or newer_data:
        print(f"\n  newer documents in the same folder ({len(newer)}"
              f"{f', plus {len(newer_data)} newer indexed data files' if newer_data else ''}):")
        for p, m in newer[:10]:
            t = c.execute("select title from secs where doc=(select id from docs where path=?) order by id limit 1",
                          (p,)).fetchone()
            print(f"     {core.day(m)}  {os.path.relpath(p, unit)}  {('— ' + t[0][:70]) if t and t[0] else ''}")
    # newer documents ELSEWHERE on its topic: its own title as the query, dated after it, outside its folder.
    # A stale count is usually corrected in a later doc somewhere else (a handoff, an evidence note).
    t = c.execute("select title from secs where doc=(select id from docs where path=?) order by id limit 1",
                  (path,)).fetchone()
    title = re.sub(r"\(?\d{4}-\d\d-\d\d\)?|[`*_#:()\[\]]", " ", (t[0] if t else "") or os.path.basename(path))
    if len(title.split()) >= 2:
        since = core.day(mt + 86400)
        ranked, _ = core.rank_many(c, [title], since=since)
        far = [(p, m) for p, m, *_ in ranked if not p.startswith(unit.rstrip("/") + "/") and p != path][:6]
        if far:
            print(f"\n  newer documents elsewhere on its topic (query: its title, after {since}):")
            for p, m in far:
                print(f"     {core.day(m)}  {core.short(p)}")
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    claims = [(n, l.strip()) for n, l in enumerate(lines, 1) if COUNT_RE.search(l) or STATE_RE.search(l)]
    if claims:
        print(f"\n  count and status claims in it ({len(claims)}; compare with disk below):")
        for n, l in claims[:15]:
            print(f"     :{n}  {l[:170]}")
    targets = sorted(set(lin["cites"].get("dir", [])) | {os.path.dirname(t) for t in lin["cites"].get("data", [])})
    if targets:
        print(f"\n  folders it cites, on disk now:")
        for d in targets[:15]:
            newest, nfiles, capped = core.folder_activity(d)
            gap = (newest - mt) / 86400
            print(f"     {core.short(d)}/  {nfiles}{'+' if capped else ''} files, last change {core.day(newest)}"
                  f"{f' ({gap:+.0f} d)' if gap >= 1 else ''}")
    later = []
    for p, n, ctx in lin["cited_by"]:
        m = c.execute("select mtime from docs where path=?", (p,)).fetchone()
        if m and m[0] > mt + 86400:
            later.append((m[0], p, n, ctx))
    if later:
        print(f"\n  newer documents citing it ({len({p for _, p, _, _ in later})}): where an error in it may have spread")
        for m, p, n, ctx in later[:8]:
            flag = " ⚑" if core.CFG.status_re.search(ctx) else ""
            print(f"     {core.day(m)}  {core.short(p)}:{n}{flag}")
    if lin["status_here"]:
        print(f"\n  ⚑ status words inside it:")
        for n, t in lin["status_here"][:6]:
            print(f"     :{n}  {t[:150]}")
    print_missing(c, path)
    print("\nPointers only: sieve doesn't judge whether a claim is still true. Open the newer docs and folders.")


def show_section(secs, where):
    """Print section #N, or the section holding a line. Minified HTML and one-line JSON put many sections on
    one line; then the first is printed with a note listing the others' numbers."""
    w = where.strip()
    if w.startswith("#"):
        k = int(w[1:])
        if not 1 <= k <= len(secs):
            raise SystemExit(f"sieve: no section #{k} (this file has {len(secs)})")
        print(secs[k - 1][3])
        return
    line = int(w)
    start = max(x[2] for x in secs if x[2] <= line) if any(x[2] <= line for x in secs) else secs[0][2]
    tied = [k for k, x in enumerate(secs, 1) if x[2] == start]
    print(secs[tied[0] - 1][3])
    if len(tied) > 1:
        shown = ", ".join(f"#{k}" for k in tied[:12]) + (" …" if len(tied) > 12 else "")
        print(f"\n[sieve: {len(tied)} sections start on line {start} ({shown}); this is #{tied[0]}. "
              f"Use `sieve show FILE '#N'` for another.]", file=sys.stderr)


def _parse_iso_ts(raw):
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt_obj = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt_obj.tzinfo is not None:
        return dt_obj.timestamp()
    return dt_obj.timestamp()


def _age_days(ts):
    return max(0.0, (time.time() - ts) / 86400.0)


def cmd_doctor():
    cfg, ok = core.CFG, True
    print(f"python {sys.version.split()[0]} · sqlite {sqlite3.sqlite_version}")
    try:
        sqlite3.connect(":memory:").execute("create virtual table t using fts5(x, tokenize='porter unicode61')")
        print("  FTS5 with porter stemming: ok")
    except sqlite3.OperationalError as e:
        ok = False
        print(f"  FTS5: MISSING ({e}). Use a Python whose sqlite3 has FTS5 (python.org, Homebrew and uv builds do).")
    print(f"config: {cfg.path} {'(exists)' if cfg.path.exists() else '(MISSING: run `sieve init FOLDER ...`)'}")
    ok &= cfg.path.exists()
    for r in cfg.roots:
        print(f"  root {r} {'' if os.path.isdir(r) else '(MISSING)'}")
    print(f"index: {cfg.index} {'(exists, %.0f MB)' % (cfg.index.stat().st_size / 1e6) if cfg.index.exists() else '(not built yet)'}")

    # State checks: SQLite integrity/FTS parity and link-resolution rate.
    if cfg.index.exists():
        try:
            conn = sqlite3.connect(f"file:{cfg.index}?mode=ro", uri=True)
            try:
                qc = conn.execute("PRAGMA quick_check").fetchone()
                qc_val = qc[0] if qc else "unknown"
                n_docs = conn.execute("select count(*) from docs").fetchone()[0]
                n_secs = conn.execute("select count(*) from secs").fetchone()[0]
                n_fts = conn.execute("select count(*) from fts").fetchone()[0]
                orphans = conn.execute("select count(*) from secs where doc not in (select id from docs)").fetchone()[0]
                if qc_val != "ok" or n_fts != n_secs or orphans > 0:
                    ok = False
                    print(f"  ⚑ sqlite: quick_check={qc_val}, docs={n_docs}, secs={n_secs}, fts={n_fts}, orphans={orphans}")
                else:
                    print(f"  sqlite: ok ({n_docs} docs, {n_secs} sections)")

                # Link-resolution rate (anchored unresolved only, matching print_missing).
                tables = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
                if "links" in tables and "unresolved" in tables:
                    resolved = conn.execute("select count(*) from links").fetchone()[0]
                    missing = conn.execute("select count(*) from unresolved where how='anchored'").fetchone()[0]
                    total = resolved + missing
                    if total > 0:
                        rate = 100.0 * resolved / total
                        flag = "⚑ " if rate < 50.0 else ""
                        print(f"  {flag}links: {resolved}/{total} ({rate:.1f}% resolved, {missing} unresolved)")
                        if len(cfg.roots) > 1:
                            for root in cfg.roots:
                                pat = _like_prefix(root.rstrip("/") + "/")
                                r_ok = conn.execute(
                                    "select count(*) from links l join docs d on d.id=l.doc where d.path like ? escape '\\'",
                                    (pat,),
                                ).fetchone()[0]
                                r_miss = conn.execute(
                                    "select count(*) from unresolved u join docs d on d.id=u.doc "
                                    "where u.how='anchored' and d.path like ? escape '\\'",
                                    (pat,),
                                ).fetchone()[0]
                                r_tot = r_ok + r_miss
                                if r_tot > 0:
                                    print(f"    {os.path.basename(root.rstrip('/'))}: {r_ok}/{r_tot} ({100.0 * r_ok / r_tot:.1f}%)")
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as e:
            ok = False
            print(f"  ⚑ sqlite: unreadable ({e})")

    # Last Stop-hook / routes capture.
    try:
        from . import routes as RT
        cur = RT.read_cursor()
        ts_val = _parse_iso_ts(cur.get("ts"))
        if ts_val is not None:
            age = _age_days(ts_val)
            flag = "⚑ " if age > 7.0 and cfg.data.get("routes", True) else ""
            print(f"  {flag}routes: last capture {str(cur.get('ts'))[:19]} ({age:.1f} d ago)")
        else:
            print("  routes: no capture yet")
    except Exception:
        pass

    # Records export & sibling map freshness.
    try:
        from . import records as RC
        for exp in RC.paths():
            if not exp.is_file():
                continue
            try:
                data = json.loads(exp.read_text(encoding="utf-8"))
                gmeta = ((data.get("graph") or {}).get("metadata") or {}) if isinstance(data, dict) else {}
                stamp = gmeta.get("written") or gmeta.get("generated")
                ts_val = _parse_iso_ts(stamp) if stamp else exp.stat().st_mtime
                age = _age_days(ts_val)
                cases_note = ""
                cases_p = exp.with_name("cases.json")
                if cases_p.is_file():
                    try:
                        cdata = json.loads(cases_p.read_text(encoding="utf-8"))
                        n_cases = sum(len(v) for v in (cdata.get("records") or {}).values()) + sum(
                            len(v) for v in (cdata.get("paths") or {}).values()
                        )
                        cases_note = f", {n_cases} open case(s)"
                    except (OSError, ValueError):
                        pass
                print(f"  records: {exp} ({age:.1f} d ago{cases_note})")
            except (OSError, ValueError) as e:
                print(f"  ⚑ records: {exp} unreadable ({e})")
    except Exception:
        pass

    map_p = Path.home() / ".cache" / "scribe" / "map.json"
    if map_p.is_file():
        try:
            mdata = json.loads(map_p.read_text(encoding="utf-8"))
            built = ((mdata.get("graph") or {}).get("metadata") or {}).get("built")
            ts_val = _parse_iso_ts(built) if built else map_p.stat().st_mtime
            print(f"  map: {map_p} (built {built or core.day(ts_val)}, {_age_days(ts_val):.1f} d ago)")
        except (OSError, ValueError):
            pass

    try:
        from . import semantic as SEM
        SEM.status(show=lambda s: print("  " + s))
    except Exception:
        pass

    try:
        from . import discover as DISC
        if DISC.is_enabled(cfg):
            st = DISC.status(cfg)
            miss_note = f", ⚑ {len(st['missing_dirs'])} missing dir(s)" if st["missing_dirs"] else ""
            print(f"  discover: on (mode={st['mode']}, {st['rules']} rule(s), "
                  f"{st['added']} added, {st['ignored']} ignored, {st['suggested']} suggested{miss_note})")
    except Exception:
        pass

    # Miss backlog.
    try:
        from . import misses as MS
        mp = MS.log_path()
        if mp and mp.is_file():
            cnt = sum(1 for ln in mp.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())
            print(f"  misses: {cnt} logged ({mp})")
    except Exception:
        pass

    mds = [b / ".claude" / "CLAUDE.md" for b in (Path.home(), Path.cwd())]
    has_block = any(md.exists() and CLAUDE_MD_BEGIN in md.read_text() for md in mds)
    for base in (Path.home(), Path.cwd()):
        where = base / ".claude" / "skills" / "sieve"
        if (where / "SKILL.md").exists():
            print(f"skill: {where}")
            if not has_block:
                print(f"  no sieve block in {mds[0]}: Claude may skip the skill. `sieve install-skill` adds it")
    print("ok" if ok else "problems above")
    return 0 if ok else 1


CLAUDE_MD_BEGIN = "<!-- sieve:begin"
CLAUDE_MD_END = "<!-- sieve:end -->"
# A skill's description only offers the skill; agents often answer from grep instead. A standing line in
# CLAUDE.md is what gets it loaded every time (2026-12-08: a second machine with the skill alone barely used it).
CLAUDE_MD_BLOCK = """\
<!-- sieve:begin (written by `sieve install-skill`; it replaces this block on every run) -->
## Searching my documents: sieve

Load the `sieve` skill (Skill tool) before the first search or file read when I ask:
- what is known, recorded or decided about something, or for everything on a topic (an inventory, "lay of the land");
- where things stand ("where are we on X", "pick up where we left off");
- whether something was already done or already exists, including before planning work that may have been done;
- whether a summary, status doc or memory note is still true.

Load it even when you think you know where the answer is, or a memory note points to a file: its checks catch the
newer document, the stale claim and the part of the question you didn't search for, in seconds. It runs alongside
grep and reading, not instead of them. It is for documents, not code.

When you hand a sweep of documents to a subagent, tell it to load the `sieve` skill too.{command_line}
<!-- sieve:end -->
"""


def sieve_command_path():
    """Where this `sieve` lives, in the form to write into CLAUDE.md (~ for the home folder), or None."""
    p = sys.argv[0] if os.path.basename(sys.argv[0]) == "sieve" else shutil.which("sieve")
    if not p:
        return None
    p = os.path.abspath(p)
    home = str(Path.home())
    return "~" + p[len(home):] if p.startswith(home + os.sep) else p


def write_claude_md(path, block):
    """Put the sieve block into PATH, replacing an earlier one. Returns added / updated / unchanged / malformed."""
    path = Path(path)
    text = path.read_text() if path.exists() else ""
    start = text.find(CLAUDE_MD_BEGIN)
    if start >= 0:
        end = text.find(CLAUDE_MD_END, start)
        if end < 0:
            return "malformed"
        end += len(CLAUDE_MD_END)
        if text[end:end + 1] == "\n":
            end += 1
        new, status = text[:start] + block + text[end:], "updated"
    else:
        new, status = (text.rstrip("\n") + "\n\n" if text.strip() else "") + block, "added"
    if new == text:
        return "unchanged"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new)
    return status


def cmd_install_skill(a):
    if a.project is not None and not a.project.strip():
        # an unset shell variable (`--project "$DIR"`) must not fall through to the home install
        print("--project is empty: give a folder, or leave --project out to install into ~/.claude",
              file=sys.stderr)
        return 2
    base = Path(a.project).expanduser() if a.project is not None else Path.home()
    dest = base / ".claude" / "skills" / "sieve"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(SKILL_SRC, dest)
    print(f"installed the sieve skill to {dest}")
    if a.no_claude_md:
        return 0
    md = base / ".claude" / "CLAUDE.md"
    cmd = sieve_command_path()
    line = f"\nThe command is `{cmd}`; if a bare `sieve` fails, use that path." if cmd else ""
    status = write_claude_md(md, CLAUDE_MD_BLOCK.format(command_line=line))
    if status == "malformed":
        print(f"{md} has `{CLAUDE_MD_BEGIN}` but no `{CLAUDE_MD_END}`: left it alone. Fix or remove the "
              f"partial block and run this again.", file=sys.stderr)
        return 1
    print(f"{status} the sieve block in {md} (tells Claude when to load the skill; --no-claude-md skips this)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sieve", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    i = sp.add_parser("init", help="write a config for these folders and build the index")
    i.add_argument("folders", nargs="+"); i.add_argument("--force", action="store_true")
    i.add_argument("--no-build", action="store_true")
    r = sp.add_parser("add-root", help="index one more folder"); r.add_argument("folder")
    dc = sp.add_parser("discover", help="auto-discover new projects under configured directories")
    dc.add_argument("action", nargs="?", default="run",
                    choices=["run", "list", "status", "baseline", "ignore", "unignore"])
    dc.add_argument("paths", nargs="*", help="paths for ignore / unignore")
    dc.add_argument("--dry-run", action="store_true", help="show what would change without writing")
    dc.add_argument("--apply", action="store_true", help="apply matches even when mode is suggest")
    dc.add_argument("--recheck", action="store_true", help="include previously ignored or removed projects")
    dc.add_argument("--why", default="manual", help="reason recorded by ignore")
    dc.add_argument("--json", action="store_true", help="print result as JSON")
    f = sp.add_parser("find", help="ranked documents for one or more wordings")
    f.add_argument("queries", nargs="+"); f.add_argument("-n", type=int, default=15)
    f.add_argument("--in", dest="within", default=""); f.add_argument("--all-terms", action="store_true")
    f.add_argument("--since")
    f.add_argument("--recent", action="store_true", help="the 50 most relevant, newest first")
    f.add_argument("--no-semantic", action="store_true", help="skip the optional local semantic sidecar")
    f.add_argument("--snippets", action="store_true",
                   help="also print matching section snippets (default: compact file-level catalog)")
    stl = sp.add_parser("stale", help="is this document still true on disk? claims beside folders and newer docs")
    stl.add_argument("file")
    g = sp.add_parser("gaps", help="matching sections the agent never read, and what summaries don't carry")
    g.add_argument("queries", nargs="+"); g.add_argument("-n", type=int, default=25)
    g.add_argument("--pool", type=int, default=60, help="top sections to check (default 60)")
    g.add_argument("--seen", nargs="*", default=[], help="PATH or PATH:A-B already read")
    g.add_argument("--transcript", help="a Claude Code transcript (.jsonl), or `auto` for the session's or subagent's "
                   "transcript that records this very call: what its tool calls returned counts as read")
    g.add_argument("--in", dest="within", default=""); g.add_argument("--since")
    g.add_argument("--json", help="also write the result as JSON to this file")
    g.add_argument("--data", action="store_true", help="include data files (JSON, YAML, text records)")
    wd = sp.add_parser("wide", help="one level wider for surveys: 2-step scribe map → shelf (or --fast 0-subagent, "
                       "--deep 3-step with bridge wordings)")
    wd.add_argument("question", nargs="?", help="the user's question, verbatim")
    wd.add_argument("-w", "--wordings", nargs="+", default=[], help="your find wordings")
    wd.add_argument("--next", dest="run", metavar="RUN", help="advance a run after its subagent has finished")
    wd.add_argument("--fast", action="store_true", help="zero-subagent wide cast (graph PPR + records + semantic units)")
    wd.add_argument("--deep", action="store_true", help="include the optional 3rd bridge-wordings step")
    li = sp.add_parser("lineage", help="where a document sits relative to its evidence"); li.add_argument("file")
    t = sp.add_parser("tree", help="section outline with line numbers"); t.add_argument("file")
    s = sp.add_parser("show", help="the section holding a line, or section #N")
    s.add_argument("file"); s.add_argument("where", help="a line number, or #N for the N-th section (see tree)")
    b = sp.add_parser("build", help="update the index"); b.add_argument("--full", action="store_true")
    sem = sp.add_parser("semantic", help="optional local semantic sidecar (potion-retrieval-32M via model2vec)")
    sem.add_argument("action", choices=["setup", "build", "status", "on", "off"])
    sem.add_argument("--model", help="model id or local path (default: minishlab/potion-retrieval-32M)")
    sem.add_argument("--venv", help="venv path for model2vec + numpy")
    sem.add_argument("--full", action="store_true", help="build: re-encode all prose docs")
    vis = sp.add_parser("visual", help="optional local CPU/MLX visual extraction sidecar for PDF graphics")
    vis.add_argument("action", choices=["setup", "build", "status", "on", "off"])
    vis.add_argument("--model", help="fast-pass model id or local path")
    vis.add_argument("--escalate-model", help="escalation model id (default on Apple Silicon: Qwen3-VL-2B-Instruct-4bit)")
    vis.add_argument("--no-escalate", action="store_true", help="disable escalation pass for this build/setup")
    vis.add_argument("--venv", help="venv path for visual extraction runtime")
    vis.add_argument("--full", action="store_true", help="build: re-extract all cached regions")
    vis.add_argument("--limit", type=int, help="build: max regions to extract in this run")
    vis.add_argument("--file", dest="file_filter", help="build: only PDFs whose path contains this substring")
    sp.add_parser("stats", help="indexed documents by area")
    sp.add_parser("doctor", help="check the install and live state")
    sc = sp.add_parser("scan", help="scan paths or staged git diff for caller-configured sensitive terms")
    sc.add_argument("paths", nargs="*")
    sc.add_argument("--terms-file", help="JSON ({tokens, patterns, allow}) or line-separated terms file")
    sc.add_argument("--term", action="append", default=[], help="sensitive token (repeatable)")
    sc.add_argument("--pattern", action="append", default=[], help="sensitive regex pattern (repeatable)")
    sc.add_argument("--allow", action="append", default=[], help="case-insensitive allowlist entry (repeatable)")
    sc.add_argument("--staged", action="store_true", help="scan only added lines in `git diff --cached -U0`")
    us = sp.add_parser("usage", help="summarise the local usage log"); us.add_argument("--days", type=int, default=14)
    ro = sp.add_parser("routes", help="what each find led to: learn from transcripts, stats, replay eval")
    ro.add_argument("action", choices=["learn", "stats", "eval", "misses"])
    ro.add_argument("--days", type=int, default=14, help="misses: look back this many days")
    ro.add_argument("--full", action="store_true", help="learn: re-read every transcript")
    ro.add_argument("--hook", action="store_true", help="learn: run from a Claude Code Stop or SessionEnd hook "
                    "(reads the hook's JSON on stdin; learns that session now; never fails)")
    ro.add_argument("--json", help="eval: write the per-find rows to this file")
    ch = sp.add_parser("chats", help="search past Claude Code and Antigravity transcripts with pre-LLM redaction")
    ch_sp = ch.add_subparsers(dest="chats_action", required=True)
    ch_ls = ch_sp.add_parser("list", help="list matching transcript sessions")
    ch_ls.add_argument("--project")
    ch_ls.add_argument("--since")
    ch_ls.add_argument("--until")
    ch_ls.add_argument("--touched", action="append", default=[])
    ch_ls.add_argument("--source", choices=["all", "claude", "antigravity"], default="all")
    ch_ls.add_argument("--subagents", action="store_true")
    ch_ls.add_argument("--include-current", action="store_true")
    ch_ls.add_argument("-n", type=int, default=20)
    ch_ls.add_argument("--path", action="append", default=None)
    ch_ls.add_argument("--json", action="store_true")
    ch_q = ch_sp.add_parser("search", help="search clean transcript turns using grouped lexical probes")
    ch_q.add_argument("wordings", nargs="+")
    ch_q.add_argument("-e", "--entity", action="append", default=[])
    ch_q.add_argument("--touched", action="append", default=[])
    ch_q.add_argument("--project")
    ch_q.add_argument("--since")
    ch_q.add_argument("--until")
    ch_q.add_argument("--role", choices=["all", "user", "assistant"], default="all")
    ch_q.add_argument("--source", choices=["all", "claude", "antigravity"], default="all")
    ch_q.add_argument("--include-tools", action="store_true")
    ch_q.add_argument("--subagents", action="store_true")
    ch_q.add_argument("--include-current", action="store_true")
    ch_q.add_argument("-n", type=int, default=15)
    ch_q.add_argument("--per-session", type=int, default=3)
    ch_q.add_argument("--recent", action="store_true")
    ch_q.add_argument("--path", action="append", default=None)
    ch_q.add_argument("--json", action="store_true")
    ch_sh = ch_sp.add_parser("show", help="show redacted surrounding turns for a session and line")
    ch_sh.add_argument("session")
    ch_sh.add_argument("--line", type=int, required=True)
    ch_sh.add_argument("--context", type=int, default=2)
    ch_sh.add_argument("--max-chars", type=int, default=8000)
    ch_sh.add_argument("--offset", type=int, default=0)
    ch_sh.add_argument("--include-tools", action="store_true")
    ch_sh.add_argument("--subagents", action="store_true")
    ch_sh.add_argument("--include-current", action="store_true", default=True)
    ch_sh.add_argument("--path", action="append", default=None)
    ch_sh.add_argument("--json", action="store_true")
    te = sp.add_parser("cartographer", aliases=["carto"], help="moved to scribe: `scribe map ...`")
    te.add_argument("rest", nargs=argparse.REMAINDER)
    from .misses import CAUSES
    mi = sp.add_parser("miss", help="log a document an answer missed, for later test cases")
    mi.add_argument("question", nargs="?", help="the user's question, verbatim")
    mi.add_argument("--doc", action="append", default=[], help="PATH or PATH:LINE (repeat for several)")
    mi.add_argument("--why", default="", help="one line: what it held that the answer needed")
    mi.add_argument("--cause", default="unknown", choices=CAUSES)
    mi.add_argument("--session", help="the Claude Code session id (default: CLAUDE_CODE_SESSION_ID)")
    mi.add_argument("--list", action="store_true", help="list the logged misses")
    mi.add_argument("--days", type=int, help="--list: only the last N days")
    k = sp.add_parser("install-skill", help="install the Claude Code skill")
    k.add_argument("--project", help="install into PROJECT/.claude/skills instead of ~/.claude/skills")
    k.add_argument("--no-claude-md", action="store_true",
                   help="don't add the block to .claude/CLAUDE.md that tells Claude when to load the skill")
    a = ap.parse_args(argv)
    a.argv = sys.argv[1:] if argv is None else list(argv)      # gaps --transcript auto looks for this very call
    if a.cmd == "install-skill":                   # its exit code matters (installers, scripts)
        return cmd_install_skill(a)
    if a.cmd == "doctor":
        return cmd_doctor()
    if a.cmd == "semantic":
        from . import semantic as SEM
        if a.action == "status":
            return SEM.status()
        if a.action == "on":
            return SEM.set_enabled(True)
        if a.action == "off":
            return SEM.set_enabled(False)
        if a.action == "setup":
            return SEM.setup(model=a.model, venv=a.venv)
        c, _ = core.connect()
        return SEM.build(c, full=a.full)
    if a.cmd == "visual":
        from . import visual as VIS
        if a.action == "status":
            return VIS.status()
        if a.action == "on":
            return VIS.set_enabled(True)
        if a.action == "off":
            return VIS.set_enabled(False)
        if a.action == "setup":
            esc_m = "" if a.no_escalate else a.escalate_model
            return VIS.setup(model=a.model, escalate_model=esc_m, venv=a.venv)
        c, writable = core.connect()
        if not writable:
            raise SystemExit(f"sieve: the index at {core.CFG.index} is not writable from here.")
        esc_ov = "never" if a.no_escalate else None
        return VIS.build(c, full=a.full, limit=a.limit, file_filter=a.file_filter, escalate_override=esc_ov)
    if a.cmd == "scan":
        return cmd_scan(a)
    if a.cmd == "usage":
        from . import usage
        return usage.summary(a.days)
    if a.cmd == "routes":                          # no usage row: routes reads transcripts, not documents
        from . import routes
        if a.action == "learn" and a.hook:
            return routes.hook_learn()
        if a.action == "learn":
            c, _ = core.connect()                      # docs path/sha/mtime only; learn never writes the index
            return routes.learn(a.full, conn=c)
        if a.action == "misses":
            return routes.misses(a.days)
        return routes.stats() if a.action == "stats" else routes.eval_(a.json)
    if a.cmd == "chats":                           # reads JSONL directly, never opens SQLite index
        from . import chats
        if a.chats_action == "list":
            chats.list_sessions(
                project=a.project, since=a.since, until=a.until, touched=a.touched,
                source=a.source, include_subagents=a.subagents, include_current=a.include_current,
                n=a.n, as_json=a.json, paths=a.path,
            )
            return 0
        if a.chats_action == "search":
            chats.search(
                a.wordings, entities=a.entity, touched=a.touched, project=a.project,
                since=a.since, until=a.until, role=a.role, source=a.source,
                include_tools=a.include_tools, include_subagents=a.subagents,
                include_current=a.include_current, n=a.n, per_session=a.per_session,
                recent=a.recent, as_json=a.json, paths=a.path,
            )
            return 0
        return chats.show(
            a.session, line=a.line, context=a.context, max_chars=a.max_chars, offset=a.offset,
            include_tools=a.include_tools, include_subagents=a.subagents,
            include_current=a.include_current, as_json=a.json, paths=a.path,
        )
    if a.cmd in ("cartographer", "carto"):
        raise SystemExit("the cartographer moved to scribe (2026-12-14): run `scribe map " + " ".join(a.rest) +
                         "`. scribe reads this index; its map also holds scribe's records.")
    if a.cmd == "miss" and a.list:
        from . import misses
        return misses.listing(a.days)
    t0 = time.time()
    out = _dispatch(a)
    if a.cmd in ("find", "lineage", "stale", "gaps", "show", "tree", "wide"):
        from . import usage
        info = out if isinstance(out, dict) else {}
        usage.record(a.cmd, a, time.time() - t0, info.get("results"), {k: v for k, v in info.items() if k != "results"})


def cmd_scan(a):
    from . import scan as SC
    base_spec = dict(core.CFG.data.get("sensitive_terms") or {})
    if a.terms_file:
        file_spec = SC.load_terms_file(a.terms_file)
        tokens = list(base_spec.get("tokens") or []) + list(file_spec.get("tokens") or [])
        patterns = list(base_spec.get("patterns") or []) + list(file_spec.get("patterns") or [])
        allow = list(base_spec.get("allow") or []) + list(file_spec.get("allow") or [])
    else:
        tokens = list(base_spec.get("tokens") or [])
        patterns = list(base_spec.get("patterns") or [])
        allow = list(base_spec.get("allow") or [])
    tokens.extend(a.term or [])
    patterns.extend(a.pattern or [])
    allow.extend(a.allow or [])
    rules, allowset = SC.rules_from_spec({"tokens": tokens, "patterns": patterns, "allow": allow})
    if not rules:
        print("scan: no terms configured (pass --terms-file, --term, --pattern, or set sensitive_terms in config)")
        return 0
    if a.staged:
        try:
            hits = SC.scan_staged(os.getcwd(), rules, allowset)
        except RuntimeError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    else:
        targets = a.paths or ["."]
        hits = SC.scan_paths(targets, rules, allowset)
    for h in hits:
        print(f"{h.path}:{h.line}  {h.rule_id}  {h.message}")
    if hits:
        print(f"{len(hits)} hit(s) found")
        return 1
    print("scan: 0 hits")
    return 0


def _visual_sections_for(path_str):
    """Fetch any indexed visual-extract sections for path_str as (crumb, title, line, body) tuples."""
    from . import visual as VIS
    idx = Path(core.CFG.index)
    if not idx.is_file():
        return []
    abs_p = os.path.abspath(os.path.expanduser(path_str))
    real_p = os.path.realpath(abs_p)
    try:
        conn = sqlite3.connect(f"file:{idx}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "select s.crumb, s.title, s.line, f.body "
                "from secs s join docs d on d.id=s.doc join fts f on f.rowid=s.id "
                "where (d.path=? or d.path=?) and s.crumb=? order by s.id",
                (abs_p, real_p, VIS.DERIVED_CRUMB),
            ).fetchall()
            return [(r[0], r[1], r[2], r[3]) for r in rows]
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return []


def _dispatch(a):
    if a.cmd == "init":
        return cmd_init(a)
    if a.cmd == "add-root":
        return cmd_add_root(a)
    if a.cmd == "discover":
        return cmd_discover(a)
    if a.cmd == "doctor":
        return cmd_doctor()
    if a.cmd == "semantic":
        from . import semantic as SEM
        if a.action == "status":
            return SEM.status()
        if a.action == "on":
            return SEM.set_enabled(True)
        if a.action == "off":
            return SEM.set_enabled(False)
        if a.action == "setup":
            return SEM.setup(model=a.model, venv=a.venv)
        c, _ = core.connect()
        return SEM.build(c, full=a.full)
    if a.cmd == "visual":
        from . import visual as VIS
        if a.action == "status":
            return VIS.status()
        if a.action == "on":
            return VIS.set_enabled(True)
        if a.action == "off":
            return VIS.set_enabled(False)
        if a.action == "setup":
            esc_m = "" if a.no_escalate else a.escalate_model
            return VIS.setup(model=a.model, escalate_model=esc_m, venv=a.venv)
        c, writable = core.connect()
        if not writable:
            raise SystemExit(f"sieve: the index at {core.CFG.index} is not writable from here.")
        esc_ov = "never" if a.no_escalate else None
        return VIS.build(c, full=a.full, limit=a.limit, file_filter=a.file_filter, escalate_override=esc_ov)
    if a.cmd in ("tree", "show"):
        from . import office as OFF
        fp = Path(a.file).expanduser()
        _, secs, _ = OFF.read_document(str(fp), ocr_cmd=core.CFG.data.get("pdf_ocr_cmd"))
        secs = list(secs) + _visual_sections_for(str(fp))
        if a.cmd == "tree":
            for k, (crumb, title, line, body) in enumerate(secs, 1):
                print(f"#{k:<4d}{line:6d} {'  ' * (crumb.count(' > ') + 1 if crumb else 0)}{title}  [{len(body.split())}w]")
        else:
            show_section(secs, a.where)
        return
    c, writable = core.connect()
    if a.cmd == "build":
        if not writable:
            raise SystemExit(f"sieve: the index at {core.CFG.index} is not writable from here.")
        rc = core.build(c, a.full)
        try:
            from . import semantic as SEM
            if SEM.config()["enabled"] and (SEM.sidecar_paths()[0].is_file() or SEM._inproc_ok() or SEM._venv_python()):
                SEM.build(c, full=a.full)
        except Exception as e:
            print(f"semantic: skipped update ({e})")
        return rc
    if a.cmd == "stats":
        cnt = collections.Counter(core.group(p) for (p,) in c.execute("select path from docs"))
        print(sum(cnt.values()), "docs")
        for g, n in cnt.most_common(60):
            print(n, g)
        return
    core.refresh(c, writable)
    out = None
    if a.cmd == "find":
        out = cmd_find(c, a)
    elif a.cmd == "wide":
        from . import wide
        if a.run:
            out = wide.advance(c, a.run)
        elif a.fast and a.question and a.wordings:
            a.queries = a.wordings
            out = wide.fast(c, a.question, a.wordings)
        elif a.question and a.wordings:
            a.queries = a.wordings                      # logged like find's wordings
            out = wide.start(c, a.question, a.wordings, deep=a.deep)
        else:
            raise SystemExit('sieve wide: give the question and your wordings (sieve wide "QUESTION" -w "w1" "w2" ...), '
                             "or --next RUN")
    elif a.cmd == "miss":
        from . import misses
        if not (a.question and a.doc):
            raise SystemExit('sieve miss: give the question and the missed document: '
                             'sieve miss "QUESTION" --doc PATH[:LINE] [--why TEXT]  (or --list)')
        misses.record(c, a.question, a.doc, a.why, a.cause, a.session)
    elif a.cmd == "lineage":
        cmd_lineage(c, os.path.abspath(os.path.expanduser(a.file)))
    elif a.cmd == "stale":
        cmd_stale(c, os.path.abspath(os.path.expanduser(a.file)))
    elif a.cmd == "gaps":
        from . import gaps as G
        tr = a.transcript
        if a.transcript == "auto":
            tr, why = G.auto_transcript(a.argv)
            if tr:
                print(f"[gaps] transcript: {tr}", file=sys.stderr)
            else:                     # fail closed: nothing counts as seen, so nothing is wrongly cleared
                print(f"transcript not confirmed: {why}; pass --seen or --transcript PATH")
        seen_text = G.seen_from_transcript(os.path.expanduser(tr)) if tr else set()
        res = G.gaps(c, a.queries, seen_text, G.parse_seen_args(a.seen), a.n, a.within, a.since, a.pool, a.data)
        G.render(res, a.n)
        st = collections.Counter(x["state"] for x in res["sections"])
        out = {"results": st["unseen"] + st["glimpsed"], "seen": st["seen"], "transcript_found": bool(tr)}
        if a.transcript == "auto" and not tr:
            out["transcript_note"] = why
        if a.json:
            Path(a.json).expanduser().write_text(json.dumps(res, indent=1))
    return out


if __name__ == "__main__":
    main()
