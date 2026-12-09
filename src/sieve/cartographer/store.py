"""Build the cartographer graph and keep it as a JSON Graph Format v2 file (https://jsongraphformat.info/)
beside sieve's index: `cartographer.json`. Rebuildable; never inside index.sqlite.

Layout (all JGF v2; ours lives in `metadata`):
  graph.metadata  generator (carries sieve:generated), built, roots, counts, broadcasters, vocabulary
  graph.nodes     {path: {label, metadata: {id, kind, parent, top, why, docs, first, last, community, z, p,
                   role, betweenness, degree, strength, flag, flag_why, ext_in}}}
  graph.edges     [{source, target, relation, directed, metadata: {level, weight, docs, links, first, last,
                    provenance, evidence: [[path, line], ...]}}]
Edge relations borrow Dublin Core and SKOS terms: isPartOf (dcterms:isPartOf), references (dcterms:references),
related (skos:related). level = "unit" (folder to folder) or "top" (rolled up to projects, studies, notes).
"""
import collections, datetime, json, os, time

from .. import core
from . import graph as G
from . import settings
from . import units as U

FORMAT = "JSON Graph Format v2"
VOCABULARY = {"isPartOf": "dcterms:isPartOf", "references": "dcterms:references", "related": "skos:related"}


def store_path():
    p = settings.get()["store"]
    return os.path.expanduser(p) if p else os.path.join(os.path.dirname(str(core.CFG.index)), "cartographer.json")


def short(path):
    h = os.path.expanduser("~")
    return "~" + path[len(h):] if path.startswith(h + os.sep) else path


def iso(t):
    return datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds") if t else None


def _r(x, n=3):
    return None if x is None else round(x, n)


def build(conn, out=None, quiet=False):
    t0 = time.time()
    cfg = core.CFG
    st = settings.get()
    ignore = settings.Globs(st["ignore"])
    own_dirs, _ = core.own_outputs()
    units = U.detect(cfg.roots, cfg.data["skip_dir_names"], bulk=cfg.data["bulk_threshold"], ignore=ignore,
                     own_dirs=own_dirs)
    resolve = U.Resolver(units)
    ledges, stats = G.link_edges(conn, units, resolve, ignore)
    wedges = G.wiki_edges(units)
    edges = {}
    for src, rel in ((ledges, "references"), (wedges, "related")):
        for k, e in src.items():
            edges[(k[0], k[1], rel)] = e
    top = {p: G.top_of(units, p) for p in units}

    # project-level graph: roll every edge up to its top units, dropping pairs that are inside one top unit
    tedges = {}
    for (a, b, rel), e in edges.items():
        ta, tb = top[a], top[b]
        if ta == tb:
            continue
        t = tedges.setdefault((ta, tb), {"weight": 0.0, "n_docs": 0, "n_links": 0, "first": e["first"],
                                         "last": e["last"], "evidence": [], "rels": set()})
        t["weight"] += e["weight"]
        t["n_docs"] += e["n_docs"]
        t["n_links"] += e["n_links"]
        t["rels"].add(rel)
        for f, fn in (("first", min), ("last", max)):
            if e[f] is not None:
                t[f] = e[f] if t[f] is None else fn(t[f], e[f])
        t["evidence"] = (t["evidence"] + e["evidence"])[:3]
    tops = {p for p in units if top[p] == p and units[p].kind not in ("container", "log", "notes")}
    flags = broadcaster_flags(st, tedges, tops)
    citers = {}                                 # unit -> top units outside its own top that cite it (or below it)
    for (a, b, rel) in edges:
        if top[a] != top[b] and top[a] not in flags:
            q = b
            while q is not None and q != top[b]:
                citers.setdefault(q, set()).add(top[a])
                q = units[q].parent
    adj = G.undirected(tedges, tops - set(flags))
    comm = G.louvain(adj, resolution=float(st["resolution"])) if adj else {}
    rl = G.roles(adj, comm) if adj else {}
    btw = G.betweenness(adj, min_weight=1.0) if adj else {}

    nodes = {}
    for p, u in units.items():
        s = stats.get(p, [0, None, None])
        r = rl.get(p, {})
        nodes[p] = {"label": os.path.basename(p) or p, "metadata": {
            "id": f"{u.kind}:{short(p)}", "kind": u.kind, "parent": u.parent, "top": top[p], "why": u.why,
            "docs": s[0], "first": iso(s[1]), "last": iso(s[2]), "community": comm.get(p), "z": _r(r.get("z")),
            "p": _r(r.get("p")), "role": r.get("role"), "betweenness": _r(btw.get(p), 5), "degree": r.get("degree"),
            "strength": _r(r.get("strength")), "flag": "broadcaster" if p in flags else None,
            "flag_why": flags.get(p), "ext_in": len(citers.get(p, ()))}}

    def edge(a, b, rel, level, e):
        return {"source": a, "target": b, "relation": rel, "directed": True, "metadata": {
            "level": level, "weight": _r(e["weight"]), "docs": e["n_docs"], "links": e["n_links"],
            "first": iso(e["first"]), "last": iso(e["last"]), "provenance": "EXTRACTED",
            "evidence": [list(x) for x in e["evidence"]]}}
    elist = [edge(a, b, rel, "unit", e) for (a, b, rel), e in edges.items()]
    elist += [edge(a, b, ",".join(sorted(e["rels"])), "top", e) for (a, b), e in tedges.items()]
    elist += [{"source": p, "target": u.parent, "relation": "isPartOf", "directed": True,
               "metadata": {"level": "unit", "provenance": "EXTRACTED"}} for p, u in units.items() if u.parent]
    meta = {"generator": f"{core.GENERATED_MARK} · sieve cartographer", "format": FORMAT, "built": iso(time.time()),
            "roots": cfg.roots, "units": len(units), "top_nodes": len(adj), "edges_unit": len(edges),
            "edges_top": len(tedges), "communities": len(set(comm.values())), "broadcasters": sorted(flags),
            "vocabulary": VOCABULARY, "seconds": round(time.time() - t0, 1)}
    doc = {"graph": {"id": "cartographer", "type": "sieve cartographer", "directed": True, "metadata": meta,
                     "nodes": nodes, "edges": elist}}
    out = out or store_path()
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"), ensure_ascii=False)
    os.replace(tmp, out)
    if not quiet:
        print(f"cartographer: {meta['units']} units, {meta['top_nodes']} top-level nodes linked, "
              f"{meta['edges_top']} top-level edges, {meta['communities']} communities · {meta['seconds']}s → "
              f"{short(out)}")
    return meta


def broadcaster_flags(st, tedges, tops):
    """{unit: why} from the automatic rule (cartographer.broadcaster) plus the config's two override lists."""
    b = st["broadcaster"]
    flags = {}
    if b["auto"]:
        for p, (o, i) in G.broadcasters(tedges, floor=b["floor"], ratio=b["ratio"], sd=b["sd"]).items():
            flags[p] = f"auto: links to {o} units, linked from {i}"
    force, never = settings.Globs(st["broadcasters"]), settings.Globs(st["not_broadcasters"])
    for p in tops:
        if force and force(p):
            flags[p] = "config: cartographer.broadcasters"
    for p in list(flags):
        if never and never(p):
            del flags[p]
    return flags


class Graph:
    """The JGF file loaded into memory, with lookups by node and by edge end."""

    def __init__(self, doc):
        g = doc["graph"]
        self.meta = g["metadata"]
        self.nodes = {k: {"path": k, "label": v.get("label"), **v["metadata"]} for k, v in g["nodes"].items()}
        self.edges = g["edges"]
        self.out = collections.defaultdict(list)
        self.inn = collections.defaultdict(list)
        for e in self.edges:
            if e["relation"] != "isPartOf":
                self.out[(e["metadata"]["level"], e["source"])].append(e)
                self.inn[(e["metadata"]["level"], e["target"])].append(e)


def load(path=None):
    p = path or store_path()
    if not os.path.exists(p):
        raise SystemExit(f"cartographer: no graph at {short(p)}; run `sieve cartographer build` first")
    with open(p) as fh:
        return Graph(json.load(fh))
