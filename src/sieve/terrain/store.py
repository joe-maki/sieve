"""Build the terrain graph and keep it in its own SQLite file beside sieve's index (rebuildable, never inside
index.sqlite). The author's rulings and aliases (wave 1) will live outside the cache."""
import json, os, sqlite3, time

from .. import core
from . import graph as G
from . import settings
from . import units as U

SCHEMA = """
create table meta(key text primary key, value text);
create table units(path text primary key, id text, kind text, parent text, top text, why text,
                   docs int, first real, last real, community int, z real, p real, role text,
                   btw real, degree int, strength real, flag text, flag_why text, ext_in int);
create table edges(src text, dst text, level text, rel text, weight real, n_docs int, n_links int,
                   first real, last real, prov text, evidence text);
create index edges_src on edges(level, src);
create index edges_dst on edges(level, dst);
"""


def store_path():
    p = settings.get()["store"]
    return os.path.expanduser(p) if p else os.path.join(os.path.dirname(str(core.CFG.index)), "terrain.sqlite")


def short(path):
    h = os.path.expanduser("~")
    return "~" + path[len(h):] if path.startswith(h + os.sep) else path


def node_id(u):
    return f"{u.kind}:{short(u.path)}"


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

    out = out or store_path()
    tmp = out + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    rows = []
    for p, u in units.items():
        s = stats.get(p, [0, None, None])
        r = rl.get(p, {})
        rows.append((p, node_id(u), u.kind, u.parent, top[p], u.why, s[0], s[1], s[2], comm.get(p),
                     r.get("z"), r.get("p"), r.get("role"), btw.get(p), r.get("degree"), r.get("strength"),
                     "broadcaster" if p in flags else None, flags.get(p), len(citers.get(p, ()))))
    db.executemany("insert into units values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    erows = [(a, b, "unit", rel, e["weight"], e["n_docs"], e["n_links"], e["first"], e["last"], "EXTRACTED",
              json.dumps(e["evidence"])) for (a, b, rel), e in edges.items()]
    erows += [(a, b, "top", ",".join(sorted(e["rels"])), e["weight"], e["n_docs"], e["n_links"], e["first"],
               e["last"], "EXTRACTED", json.dumps(e["evidence"])) for (a, b), e in tedges.items()]
    erows += [(p, u.parent, "unit", "isPartOf", 1.0, 0, 0, None, None, "EXTRACTED", "[]")
              for p, u in units.items() if u.parent]
    db.executemany("insert into edges values (?,?,?,?,?,?,?,?,?,?,?)", erows)
    meta = {"built": time.time(), "roots": cfg.roots, "units": len(units), "top_nodes": len(adj),
            "edges_unit": len(edges), "edges_top": len(tedges), "communities": len(set(comm.values())), "broadcasters": sorted(flags),
            "seconds": round(time.time() - t0, 1)}
    db.executemany("insert into meta values (?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
    db.commit()
    db.close()
    os.replace(tmp, out)
    if not quiet:
        print(f"terrain: {meta['units']} units, {meta['top_nodes']} top-level nodes linked, "
              f"{meta['edges_top']} top-level edges, {meta['communities']} communities · {meta['seconds']}s → {short(out)}")
    return meta


def broadcaster_flags(st, tedges, tops):
    """{unit: why} from the automatic rule (terrain.broadcaster) plus the config's two override lists."""
    b = st["broadcaster"]
    flags = {}
    if b["auto"]:
        for p, (o, i) in G.broadcasters(tedges, floor=b["floor"], ratio=b["ratio"], sd=b["sd"]).items():
            flags[p] = f"auto: links to {o} units, linked from {i}"
    force, never = settings.Globs(st["broadcasters"]), settings.Globs(st["not_broadcasters"])
    for p in tops:
        if force and force(p):
            flags[p] = "config: terrain.broadcasters"
    for p in list(flags):
        if never and never(p):
            del flags[p]
    return flags


def open_store(path=None):
    p = path or store_path()
    if not os.path.exists(p):
        raise SystemExit(f"terrain: no graph at {short(p)}; run `sieve terrain build` first")
    db = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db
