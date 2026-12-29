"""Inline `LINKED UNITS` hint for `sieve find`, read from scribe's JSON Graph Format `map.json`.

Pure stdlib JSON reader; never imports scribe and never raises into `find`. When `find`'s top 15 results
concentrate in one or two top-level units (`top2_share >= 0.50`), surfaces up to 3 directly linked units
that had zero hits in the top 15, ranked by `hub_norm_boosted`:

    score[q] += k_t * w * boost / sqrt(strength[t] * strength[q])

Config: `"map_graph"`: path to `map.json` (None → scribe's default `~/.cache/scribe/map.json` only under
the user's own config, matching `records.py:paths()` test isolation; `""` / `[]` / `False` disables).
"""
import collections
import json
import math
import os

from . import core

DEFAULT = "~/.cache/scribe/map.json"
CODE_RELS = frozenset({"imports", "wraps", "wasDerivedFrom"})
_CACHE = {}


class MapGraph:
    __slots__ = ("nodes", "broadcasters", "out", "inn", "strength")

    def __init__(self, nodes, broadcasters, out, inn, strength):
        self.nodes = nodes                # nid -> metadata dict
        self.broadcasters = broadcasters  # set of broadcaster nids
        self.out = out                    # src -> [(dst, w, rels, directed, edge_meta), ...]
        self.inn = inn                    # dst -> [(src, w, rels, directed, edge_meta), ...]
        self.strength = strength          # nid -> undirected top-level edge weight sum


def path():
    """Configured `map.json` path; None when disabled or under a non-default (test/replay) config."""
    cfgd = core.CFG.data.get("map_graph")
    if cfgd is None:
        if os.path.normpath(str(core.CFG.path)) == os.path.normpath(str(core.CONFIG_PATH)):
            return os.path.expanduser(DEFAULT)
        return None
    if not cfgd:
        return None
    return os.path.expanduser(cfgd) if isinstance(cfgd, str) else None


def _is_skipped(nid, meta, broadcasters):
    if not meta:
        return True
    if nid in broadcasters or meta.get("flag"):
        return True
    return meta.get("role") == "hidden" or meta.get("kind") == "worktree"


def _parse_rels(relation):
    if not relation:
        return frozenset()
    if isinstance(relation, str):
        return frozenset(r.strip() for r in relation.split(",") if r.strip())
    if isinstance(relation, (list, tuple, set)):
        return frozenset(str(r).strip() for r in relation if str(r).strip())
    return frozenset()


def _build(raw):
    g = raw.get("graph") if isinstance(raw, dict) else None
    if not isinstance(g, dict):
        return None
    raw_nodes = g.get("nodes")
    raw_edges = g.get("edges")
    if not isinstance(raw_nodes, dict) or not isinstance(raw_edges, list):
        return None
    gmeta = g.get("metadata") if isinstance(g.get("metadata"), dict) else {}
    broadcasters = {str(b) for b in (gmeta.get("broadcasters") or ())}
    nodes = {}
    for nid, n in raw_nodes.items():
        if isinstance(n, dict):
            m = n.get("metadata")
            nodes[nid] = m if isinstance(m, dict) else {}

    out = collections.defaultdict(list)
    inn = collections.defaultdict(list)
    strength = collections.Counter()

    for e in raw_edges:
        if not isinstance(e, dict):
            continue
        em = e.get("metadata")
        if not isinstance(em, dict) or em.get("level") != "top":
            continue
        src = e.get("source")
        dst = e.get("target")
        if not src or not dst or src == dst:
            continue
        if src not in nodes or dst not in nodes:
            continue
        if _is_skipped(src, nodes[src], broadcasters) or _is_skipped(dst, nodes[dst], broadcasters):
            continue
        w_raw = em.get("weight", 1.0)
        try:
            w = float(1.0 if w_raw is None else w_raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(w) or w <= 0:
            continue
        rels = _parse_rels(e.get("relation"))
        directed = e.get("directed", True) is not False
        out[src].append((dst, w, rels, directed, em))
        inn[dst].append((src, w, rels, directed, em))
        strength[src] += w
        strength[dst] += w

    return MapGraph(nodes, broadcasters, dict(out), dict(inn), dict(strength))


def load(mp=None):
    """Load JSON Graph Format v2 `map.json`, cached by `(path, mtime)`. Returns None on any failure."""
    p = os.path.expanduser(mp) if mp is not None else path()
    if not p:
        return None
    try:
        st = os.stat(p)
    except OSError:
        return None
    key = (p, st.st_mtime)
    if key in _CACHE:
        return _CACHE[key]
    try:
        with open(p, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    mg = _build(raw)
    if mg is None:
        return None
    for old in [k for k in _CACHE if k[0] == p]:
        _CACHE.pop(old, None)
    _CACHE[key] = mg
    return mg


def _deepest_node(p, nodes):
    cur = p
    if cur in nodes:
        return cur
    cur = os.path.normpath(p)
    while True:
        if cur in nodes:
            return cur
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            return None
        cur = parent


def _edge_reason(rels, em):
    """Return `(priority, label)` for the best reason on an edge: override claim > code relation."""
    ov = em.get("override")
    if ov:
        if isinstance(ov, (list, tuple)):
            first = next((str(x) for x in ov if x), None)
        else:
            first = str(ov)
        if first:
            return (2, first)
    code = sorted(rels & CODE_RELS)
    if code:
        return (1, code[0])
    return (0, None)


def _edge_boost(rels, em):
    if em.get("provenance") == "RECORDED" or em.get("override"):
        return 3.0
    if rels & CODE_RELS:
        return 2.0
    return 1.0


def hint(result_paths, k=3, min_top2_share=0.50, min_results=3, mp=None):
    """Return `(lines, hinted_units)` for `cmd_find`, or `([], [])` when silent or unavailable."""
    mg = load(mp)
    if not mg or not result_paths or len(result_paths) < min_results or k <= 0:
        return ([], [])

    top15 = list(result_paths[:15])
    seeds = collections.Counter()
    for p in top15:
        if not p:
            continue
        nid = _deepest_node(p, mg.nodes)
        if nid is None:
            continue
        nmeta = mg.nodes.get(nid)
        if _is_skipped(nid, nmeta, mg.broadcasters):
            continue
        top = nmeta.get("top") or nid
        tmeta = mg.nodes.get(top)
        if _is_skipped(top, tmeta, mg.broadcasters):
            continue
        seeds[top] += 1

    if not seeds:
        return ([], [])

    top_two = seeds.most_common(2)
    top2_share = sum(c for _, c in top_two) / len(top15)
    if top2_share < min_top2_share:
        return ([], [])

    score = collections.Counter()
    dirs = collections.defaultdict(set)
    reasons = {}

    for t, k_t in seeds.items():
        s_t = max(1.0, mg.strength.get(t, 1.0))
        for is_out, adj in ((True, mg.out.get(t, ())), (False, mg.inn.get(t, ()))):
            for q, w, rels, directed, em in adj:
                if q in seeds:
                    continue
                s_q = max(1.0, mg.strength.get(q, 1.0))
                boost = _edge_boost(rels, em)
                score[q] += k_t * w * boost / math.sqrt(s_t * s_q)
                dirs[q].add("↔" if not directed else ("→" if is_out else "←"))
                prio, label = _edge_reason(rels, em)
                if prio and prio > reasons.get(q, (0, None))[0]:
                    reasons[q] = (prio, label)

    if not score:
        return ([], [])

    picked = sorted(score, key=lambda q: (-score[q], q))[:k]
    top_seed = top_two[0][0]
    seed_desc = core.short(top_seed)
    if len(top_two) > 1:
        seed_desc += f" + {core.short(top_two[1][0])}"

    lines = [
        f"LINKED UNITS (top {len(top15)} concentrate in {seed_desc}, {top2_share:.0%}; "
        f"0 hits in top {len(top15)} → scribe related --from {core.short(top_seed)}):"
    ]
    for q in picked:
        ds = dirs[q]
        arrow = "↔" if ("↔" in ds or ("→" in ds and "←" in ds)) else ("→" if "→" in ds else "←")
        qmeta = mg.nodes.get(q, {})
        parts = []
        if qmeta.get("kind"):
            parts.append(str(qmeta["kind"]))
        last = qmeta.get("last_all") or qmeta.get("last")
        if isinstance(last, str) and len(last) >= 10:
            parts.append(f"last {last[:10]}")
        rlabel = reasons.get(q, (0, None))[1]
        if rlabel:
            parts.append(rlabel)
        suffix = f"  ({', '.join(parts)})" if parts else ""
        lines.append(f"  {arrow} {core.short(q)}{suffix}")

    return (lines, picked)


_NON_UNIT_KINDS = frozenset({"worktree", "tool", "container", "log", "notes", "tooldir"})


def clean_units(mg):
    """Sorted list of clean top-level unit paths from a loaded MapGraph."""
    if not mg:
        return []
    out = []
    for nid, m in mg.nodes.items():
        if _is_skipped(nid, m, mg.broadcasters):
            continue
        if m.get("kind") in _NON_UNIT_KINDS:
            continue
        if m.get("top") == nid or m.get("role") == "unit":
            if m.get("docs_all", m.get("docs", 0)) or m.get("docs", 0):
                out.append(nid)
    return sorted(set(out))


def unit_of(mg, path):
    """Deepest non-skipped node's `top` unit path for `path`, or None."""
    if not mg or not path:
        return None
    nid = _deepest_node(path, mg.nodes)
    if nid is None:
        return None
    m = mg.nodes.get(nid)
    if _is_skipped(nid, m, mg.broadcasters):
        return None
    top = m.get("top") or nid
    if _is_skipped(top, mg.nodes.get(top), mg.broadcasters):
        return None
    return top


def _ppr_scores(adj, seeds, alpha=0.15, iters=40):
    """Simple pure-Python Personalized PageRank over an undirected/directed weighted adjacency dict."""
    if not adj or not seeds:
        return {}
    if isinstance(seeds, dict):
        tot = sum(max(0.0, float(v)) for v in seeds.values())
        if tot <= 0:
            return {}
        pers = {u: max(0.0, float(v)) / tot for u, v in seeds.items() if u in adj and v > 0}
    else:
        xs = [u for u in seeds if u in adj]
        if not xs:
            return {}
        pers = {u: 1.0 / len(xs) for u in xs}
    if not pers:
        return {}
    pr = dict(pers)
    for _ in range(iters):
        nxt = {u: alpha * p for u, p in pers.items()}
        for u, mass in pr.items():
            nbrs = adj.get(u)
            if not nbrs:
                continue
            wsum = sum(w for _, w in nbrs)
            if wsum <= 0:
                continue
            share = (1.0 - alpha) * mass / wsum
            for v, w in nbrs:
                nxt[v] = nxt.get(v, 0.0) + share * w
        pr = nxt
    return pr


def ppr_expand_units(mg, seed_weights, k=6, alpha=0.15, damp=0.75, iters=40):
    """Top-`k` non-seed linked top units using damped PPR (`sp / gp**damp`) with relation boosts."""
    if not mg or not seed_weights:
        return []
    adj = collections.defaultdict(dict)
    for u, edges in mg.out.items():
        for v, w, _rels, _d, _em in edges:
            adj[u][v] = adj[u].get(v, 0.0) + w
            adj[v][u] = adj[v].get(u, 0.0) + w
    adj_list = {u: list(vs.items()) for u, vs in adj.items()}
    if not adj_list:
        return []
    seed_pr = _ppr_scores(adj_list, dict(seed_weights), alpha=alpha, iters=iters)
    glob_pr = _ppr_scores(adj_list, sorted(adj_list.keys()), alpha=alpha, iters=iters)
    scores = {}
    for q, sp in seed_pr.items():
        if q in seed_weights or sp <= 0:
            continue
        gp = glob_pr.get(q, 0.0)
        if gp > 0:
            scores[q] = sp / (gp ** damp)
    same_line_targets = set()
    code_targets = set()
    for t in seed_weights:
        for nbrs in (mg.out.get(t, ()), mg.inn.get(t, ())):
            for q, _w, rels, _d, em in nbrs:
                if q in seed_weights or q not in scores:
                    continue
                if em.get("provenance") == "RECORDED" or em.get("override"):
                    same_line_targets.add(q)
                elif rels & CODE_RELS:
                    code_targets.add(q)
    for q in same_line_targets:
        scores[q] *= 1.5
    for q in code_targets - same_line_targets:
        scores[q] *= 1.25
    return [q for q, _ in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:k]]
