"""Records another tool keeps about these documents (scribe's graph export), shown beside `find`'s results.

sieve ranks documents. A record keeper such as scribe holds checked claims about them: a finding pinned to the lines
it cites, whether those lines changed since, which page summarises it. scribe writes its record graph as JSON Graph
Format (`scribe graph export`, and on every `scribe watch`); sieve reads it, never imports scribe, and never indexes
records as documents. Two things come of it, both printed by `find` with no extra call:

- **RECORDED block**, before the results: the records on the question. A record is shown when one of the wordings
  matches all of its terms (the same porter stemming `find` uses, over the record's own text), or when it cites one of
  the documents `find` returns. A page record that gathers them comes first, when its own text matches too.
- **Hit tags**: a result that records cite says so (`recorded: F-117 ✓ · FL-104 open`), and a cite whose lines changed
  since the record was checked shows ⚑ with the rule that fired.

Config: `"records_graphs"`: paths of such exports (default: scribe's, `~/.cache/scribe/graph.json`, if it exists).
"""
import collections
import json
import math
import os
import re
import sqlite3

from . import core

DEFAULT = ["~/.cache/scribe/graph.json"]
IDF_SHARE = 0.55
MATCH_STOP = core.STOP | {"study", "find", "found", "results", "result", "report", "notes", "plan", "status", "check", "look"}
_CACHE = {}


class Rec:
    __slots__ = ("id", "kind", "headline", "status", "checks", "text", "page", "members", "cites", "path", "line")

    def __init__(self, m):
        self.id = m.get("record")
        self.kind = m.get("kind") or ""
        self.headline = m.get("headline") or ""
        self.status = m.get("status")
        self.checks = m.get("checks")          # None: the export was written without checks
        self.text = m.get("text") or self.headline
        self.page = m.get("page")
        self.members = m.get("members") or []
        self.cites = []                        # [(abs path, lines)]
        self.path, self.line = m.get("path"), m.get("line")


class Records:
    def __init__(self, recs, meta, cases=None):
        self.recs = recs                       # id → Rec
        self.meta = meta                       # [(export path, metadata)]
        cases = cases or {}
        self.cases = cases.get("records") or {}           # rid → [[case id, class, stage, clues]]: suspected errors
        self.path_cases = cases.get("paths") or {}        # abs path → same, for cases about a document
        self.by_path = collections.defaultdict(list)
        for r in recs.values():
            for p, ln in r.cites:
                self.by_path[p].append((r.id, ln))
        self.page_of = collections.defaultdict(list)
        for r in recs.values():
            for m in r.members:
                self.page_of[m].append(r.id)
        self._db = None

    def __bool__(self):
        return bool(self.recs)

    # ---- matching, with find's own stemmer ----
    def _fts(self):
        if self._db is None:
            db = sqlite3.connect(":memory:")
            db.execute("create virtual table r using fts5(rid unindexed, head, body, tokenize='porter unicode61')")
            db.executemany("insert into r values (?,?,?)", [(r.id, r.headline, r.text) for r in self.recs.values()])
            self._db = db
        return self._db

    def _term_stats(self, q):
        """Parse wording `q` into (kind, order_q, hits_list, n_oov, n_spec, n_gen) over this catalog's FTS index."""
        db = self._fts()
        n_recs = max(1, len(self.recs))
        gen_cut = 0.10 * n_recs

        def _hits(fts_q):
            try:
                return {rid for (rid,) in db.execute("select rid from r where r match ?", (fts_q,))}
            except sqlite3.Error:
                return set()

        primary, fallback, groups = core.parse_query(q)
        if not primary:
            return None
        if groups:
            return ("groups", fallback or primary, [_hits(g) for g in groups], 0, 0, 0)
        words = list(dict.fromkeys(
            t.strip('"') for t in re.findall(r'"[^"]+"|[\w\'-]+\*?', q) if t
        ))
        kept = [w for w in words
                if w.lower() not in MATCH_STOP and len(w) >= 2]
        terms = list(dict.fromkeys(
            ft for ft in (core._fts_term(w) for w in (kept or words)) if ft
        ))
        if not terms:
            return None
        hits_list = [_hits(ft) for ft in terms]
        n_oov = sum(1 for h in hits_list if not h)
        n_spec = sum(1 for h in hits_list if 0 < len(h) < gen_cut)
        n_gen = sum(1 for h in hits_list if len(h) >= gen_cut)
        return ("flat", " OR ".join(terms), hits_list, n_oov, n_spec, n_gen)

    def _is_generic_query(self, wordings):
        """True on catalogs with >= 20 records when every present query term hits >= 10% of the catalog."""
        if len(self.recs) < 20:
            return False
        saw_gen = False
        for q in wordings:
            st = self._term_stats(q)
            if not st:
                continue
            kind, _, _, _, n_spec, n_gen = st
            if kind == "groups" or n_spec > 0:
                return False
            if n_gen > 0:
                saw_gen = True
        return saw_gen

    def match(self, wordings, share=IDF_SHARE):
        """{id: [rank under each wording]} for records covering at least `share` (default 0.55) of each wording's
        IDF-weighted terms (or groups for grouped queries), ordered by IDF coverage then BM25."""
        out = {}
        db = self._fts()
        n_recs = max(1, len(self.recs))
        max_iw = math.log(n_recs + 1) + 1.0
        for q in wordings:
            st = self._term_stats(q)
            if not st:
                continue
            kind, order_q, hits_list, n_oov, n_spec, n_gen = st
            if kind == "flat" and n_recs >= 20:
                # Reject boilerplate-only queries and OOV rare-term + generic boilerplate decoys.
                if n_spec == 0 and n_gen > 0 and n_oov == 0:
                    continue
                if n_oov >= 1 and n_gen >= 2 and n_spec <= 1:
                    continue
            acc = collections.defaultdict(float)
            total_w = 0.0
            for rids in hits_list:
                iw = math.log((n_recs + 1) / (len(rids) + 1)) + 1.0 if rids else max_iw
                total_w += iw
                for rid in rids:
                    acc[rid] += iw
            if total_w <= 0:
                continue
            keep = {rid: sw / total_w for rid, sw in acc.items() if (sw / total_w) >= share}
            if not keep:
                continue
            try:
                order = [rid for (rid,) in db.execute("select rid from r where r match ? order by bm25(r, 4.0, 1.0)",
                                                      (order_q,))]
            except sqlite3.Error:
                order = sorted(keep)
            pos = {rid: i for i, rid in enumerate(order)}
            for i, rid in enumerate(sorted(keep, key=lambda r: (-keep[r], pos.get(r, 10 ** 6), r))):
                out.setdefault(rid, []).append(i)
        return out

    # ---- labels ----
    def state(self, rid):
        r = self.recs.get(rid)
        if r is None:
            return "?"
        if r.checks is None:
            return "unchecked"
        st = "✓" if not r.checks else "⚑ " + ", ".join(r.checks[:2])
        cs = self.cases.get(rid) or []
        return st + (" (⚠ " + ", ".join(f"{c[0]} {c[1]}" for c in cs[:2]) + " open)" if cs else "")

    def ident(self, rid, width=90):
        r = self.recs[rid]
        h = r.headline if len(r.headline) <= width else r.headline[:width - 1] + "…"
        return f"{rid} · {h} · {r.kind}" + (f" · {r.status}" if r.status else "") + f" · {self.state(rid)}"


def paths():
    """Configured exports; unset → scribe's default, but only under the user's own config (a test or replay config
    that sets nothing sees no records)."""
    cfgd = core.CFG.data.get("records_graphs")
    if cfgd is None:
        cfgd = DEFAULT if os.path.normpath(str(core.CFG.path)) == os.path.normpath(str(core.CONFIG_PATH)) else []
    return [os.path.expanduser(p) for p in cfgd]


def load(ps=None):
    """Every configured export that exists, merged, with the open cases scribe keeps beside it (cases.json).
    Cached per process by mtime."""
    recs, meta, cases = {}, [], {}
    for p in ps or paths():
        try:
            st = os.stat(p)
        except OSError:
            continue
        key = (p, st.st_mtime)
        if key not in _CACHE:
            try:
                with open(p) as fh:
                    _CACHE[key] = json.load(fh)
            except (OSError, ValueError):
                continue
        g = _CACHE[key].get("graph") or {}
        nodes = g.get("nodes") or {}
        local = {}
        for nid, n in nodes.items():
            m = n.get("metadata") or {}
            if m.get("record"):
                local[nid] = Rec(m)
        for e in g.get("edges") or []:
            if e.get("relation") == "cites" and e.get("source") in local:
                local[e["source"]].cites.append((e["target"], (e.get("metadata") or {}).get("lines", "")))
        for r in local.values():
            recs.setdefault(r.id, r)
        meta.append((p, g.get("metadata") or {}))
        cp = os.path.join(os.path.dirname(p), "cases.json")       # scribe's open cases (suspected errors), if any
        try:
            with open(cp) as fh:
                cj = json.load(fh)
            for k in ("records", "paths"):
                for key, v in (cj.get(k) or {}).items():
                    cases.setdefault(k, {}).setdefault(key, []).extend(v)
        except (OSError, ValueError):
            pass
    return Records(recs, meta, cases)


def owned_dirs(ps=None):
    """Folders a record keeper owns (its records, pages, review files), from the exports' metadata. sieve does not
    index them: what they say reaches find through the RECORDED block, checked, instead of as documents that mention
    everything and rank first."""
    out = set()
    for p in ps or paths():
        try:
            with open(p) as fh:
                m = (json.load(fh).get("graph") or {}).get("metadata") or {}
        except (OSError, ValueError):
            continue
        out.update(os.path.normpath(d) for d in m.get("owned") or [])
    return out


def _short(p):
    return p.replace(core.HOME, "~") if p else p


def block(rs, wordings, result_paths, n=6, shown=None):
    """The RECORDED block's lines (empty when nothing applies). `shown`, a list, gains the ids the block names (pages
    first), so the usage log can say which records an agent saw (scribe's exposure measure, KICKOFF-clues-W2 §3)."""
    if not rs or rs._is_generic_query(wordings):
        return []
    hits = rs.match(wordings)
    loose_hits = {} if hits else rs.match(wordings, share=0.25)
    # Fused like find: each wording matching enough of a record's IDF-weighted terms adds 1/(RRF_K + rank);
    # citing a returned doc boosts full hits. When no full hit exists, allow top-3 low-degree cites
    # (fan-in <= 2 on catalogs with >= 20 records) before the first hub doc, or non-hub (fan-in < 5)
    # top-5 loose hits; hubs (fan-in >= 5) require full hits.
    n_recs = len(rs.recs)
    cited = {}
    saw_hub = False
    for i, p in enumerate(result_paths):
        plist = rs.by_path.get(p, [])
        fan = len(plist)
        for rid, _ in plist:
            allow_ld = (not hits and not saw_hub and i < 3 and fan <= 2 and n_recs >= 20)
            allow_loose = (not hits and i < 5 and fan < 5 and rid in loose_hits)
            if (rid in hits or allow_ld or allow_loose) and rid not in cited:
                cited[rid] = i
        if fan >= 5:
            saw_hub = True
    score = collections.Counter()
    for rid, ranks in hits.items():
        score[rid] += sum(1 / (core.RRF_K + r) for r in ranks)
    for rid, i in cited.items():
        score[rid] += 1 / (core.RRF_K + i)
    pick = sorted(score, key=lambda r: (-score[r], r))
    if not pick:
        return []
    # a page leads only when its own text matches a wording: pages gather many records, so one member matching
    # (often through the cite route) would otherwise put a broad page first on unrelated questions
    pages = collections.Counter()
    for rid in pick:
        for pg in rs.page_of.get(rid, []):
            if pg in hits:
                pages[pg] += 1
        if rs.recs[rid].page and rid in hits:
            pages[rid] += 2
    top = pages.most_common(2)
    shown_pages = [pg for pg, k in top if k * 2 >= top[0][1]]           # a second page only on a close match
    rest = [r for r in pick if r not in shown_pages][:n]
    when = max((m.get("written") or m.get("date") or "" for _, m in rs.meta), default="")
    out = [f"RECORDED (scribe: checked claims; {len(pick)} record(s) on this; status as of {when.replace('T', ' ')[:16]})"
           f" → scribe brief {' '.join(wordings[:1])!r}"]
    for pg in shown_pages:
        r = rs.recs[pg]
        mem = [m for m in r.members if m in rs.recs]
        flagged = sum(1 for m in mem if rs.recs[m].checks)
        out.append(f"   page {rs.ident(pg, 80)} · {len(mem)} records under it" + (f", {flagged} ⚑" if flagged else "")
                   + f"\n        {_short(r.page)}")
    from . import catalog as CAT
    for rid in rest:
        r = rs.recs[rid]
        c = next(((p, ln) for p, ln in r.cites), None)
        if c:
            warn = CAT.early_cite_nuance_warning(c[0], c[1]) if c[1] and c[1] != "data" else ""
            cite_tail = f"\n        cites {_short(c[0])}" + (f":{c[1]}" if c[1] else "") + (f"  {warn}" if warn else "")
        else:
            cite_tail = ""
        out.append(f"   {rs.ident(rid)}" + cite_tail)
    more = len(pick) - len(rest) - len([p for p in shown_pages if p in pick])
    if more > 0:
        out.append(f"   … {more} more: scribe brief / scribe related ID")
    if shown is not None:
        shown.extend(list(shown_pages) + list(rest))
    out.append("   a record wrong, stale or overstated against its source? file it, don't fix it: "
               "scribe clue ID --class C --quote \"…\" -e PATH:A-B#refutes  (⚠ = a case is already open)")
    return out


def tag(rs, path, k=4, shown=None):
    """`recorded: F-117 ✓ · FL-104 open` for a result that records cite, else ''. `shown`, a list, gains the ids
    the tag prints (not the `+N` it only counts)."""
    if not rs:
        return ""
    ids = list(dict.fromkeys(rid for rid, _ in rs.by_path.get(path, [])))
    doc = rs.path_cases.get(path) or []
    warn = (" · ⚠ " + ", ".join(f"{c[0]} {c[1]}" for c in doc[:2]) + " open on this document") if doc else ""
    if not ids:
        return ("case:" + warn[2:]) if doc else ""
    bits = []
    for rid in ids[:k]:
        bits.append(f"{rid} {rs.state(rid)}")
    if shown is not None:
        shown.extend(ids[:k])
    return "recorded: " + " · ".join(bits) + (f" · +{len(ids) - k}" if len(ids) > k else "") + warn
