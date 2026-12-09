"""`sieve terrain …` subcommands: build, units, hop, hubs, report."""
import datetime, json, os

from . import store as S

ROLE_MARK = {"connector hub": "★ connector hub", "provincial hub": "★ hub", "connector": "⇄ bridge"}


def _day(t):
    return datetime.date.fromtimestamp(t).isoformat() if t else "—"


class View:
    """Read side of the store, with path shortening relative to the roots' common folder."""

    def __init__(self, db):
        self.db = db
        self.u = {r["path"]: dict(r) for r in db.execute("select * from units")}
        roots = json.loads(db.execute("select value from meta where key='roots'").fetchone()[0])
        common = os.path.commonpath(roots) if roots else ""
        self.base = common + os.sep if common and common != os.sep else ""

    def s(self, p):
        return p[len(self.base):] if self.base and p.startswith(self.base) else S.short(p)

    def resolve(self, arg):
        """A path (absolute, relative to here, or relative to the common root), an id, or a unique substring."""
        cands = [os.path.abspath(os.path.expanduser(arg)), self.base + arg.rstrip("/")]
        for c in cands:
            c = os.path.normpath(c)
            if not os.path.exists(c):              # walk up only from a real file or folder inside a unit
                continue
            while c and c != os.sep:
                if c in self.u:
                    return c
                c = os.path.dirname(c)
        for p, r in self.u.items():
            if r["id"] == arg:
                return p
        tail = os.sep + arg.strip(os.sep).lower()
        exact = [p for p in self.u if p.lower().endswith(tail)]
        if len(exact) == 1:
            return exact[0]
        hits = exact or [p for p in self.u if arg.lower() in p.lower()]
        tops = [p for p in hits if self.u[p]["top"] == p]
        hits = tops or hits
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise SystemExit(f"terrain: nothing matches {arg!r}")
        best = sorted(hits, key=lambda p: (len(p), p))
        raise SystemExit("terrain: several units match; give more of the path:\n  " +
                         "\n  ".join(self.s(p) for p in best[:12]))

    def tag(self, p):
        r = self.u[p]
        bits = [r["kind"]]
        if r["role"] in ROLE_MARK:
            bits.append(ROLE_MARK[r["role"]])
        if r["flag"]:
            bits.append(r["flag"])
        if r["docs"]:
            bits.append(f"{r['docs']} docs, last {_day(r['last'])}")
        return " · ".join(bits)


def cmd_units(db, path=None, depth=2):
    v = View(db)
    if path:
        start = v.resolve(path)
        roots = [start]
    else:
        roots = sorted(p for p, r in v.u.items() if r["parent"] is None)
    kids = {}
    for p, r in v.u.items():
        kids.setdefault(r["parent"], []).append(p)

    def walk(p, d):
        r = v.u[p]
        extra = f"  [cited from {r['ext_in']} other projects]" if r["ext_in"] and r["top"] != p else ""
        print("  " * d + f"{v.s(p) if d == 0 else os.path.basename(p)}  ({v.tag(p)}){extra}  — {r['why']}")
        ch = sorted(kids.get(p, []))
        if d >= depth:
            if ch:
                print("  " * (d + 1) + f"… {len(ch)} more below")
            return
        notes = [c for c in ch if v.u[c]["kind"] == "note"]
        for c in ch:
            if v.u[c]["kind"] != "note":
                walk(c, d + 1)
        if notes:
            print("  " * (d + 1) + f"{len(notes)} notes")
    for p in roots:
        walk(p, 0)


def _edges(db, p, level):
    """Edges in and out of p; at unit level, of p's whole subtree (edges inside the subtree dropped)."""
    if level == "top":
        out = db.execute("select * from edges where level='top' and src=?", (p,)).fetchall()
        inn = db.execute("select * from edges where level='top' and dst=?", (p,)).fetchall()
        return out, inn
    sub = p + os.sep
    inside = lambda x: x == p or x.startswith(sub)
    q = "select * from edges where level='unit' and rel!='isPartOf' and ({0} = ? or {0} like ? escape '\\')"
    like = sub.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    out = [e for e in db.execute(q.format("src"), (p, like)) if not inside(e["dst"])]
    inn = [e for e in db.execute(q.format("dst"), (p, like)) if not inside(e["src"])]
    return out, inn


def cmd_hop(db, arg, n=15, fine=False):
    v = View(db)
    p = v.resolve(arg)
    r = v.u[p]
    level = "unit" if fine or r["top"] != p else "top"
    print(f"{v.s(p)}  ({v.tag(p)})")
    if r["top"] != p:
        print(f"  part of {v.s(r['top'])}")
    if r["role"]:
        print(f"  role: {r['role']} · community {r['community']} · z {r['z']:.1f} · participation {r['p']:.2f}"
              f" · {r['degree']} neighbours")
    out, inn = _edges(db, p, level)
    nb = {}
    for e, d in [(e, "→") for e in out] + [(e, "←") for e in inn]:
        q = e["dst"] if d == "→" else e["src"]
        x = nb.setdefault(q, {"w": 0.0, "dirs": set(), "docs": 0, "last": None, "ev": [], "rel": set()})
        x["w"] += e["weight"]
        x["dirs"].add(d)
        x["docs"] += e["n_docs"]
        x["rel"].update(e["rel"].split(","))
        if e["last"]:
            x["last"] = max(x["last"] or 0, e["last"])
        x["ev"] += json.loads(e["evidence"])
    if not nb:
        print("  no links in or out (only the folder tree places it)")
        return
    flagged = [q for q in nb if v.u.get(q, {}).get("flag")]
    ranked = sorted((q for q in nb if q not in flagged), key=lambda q: -nb[q]["w"])
    print(f"\n{len(nb)} neighbours ({level} level), strongest first; → it cites them, ← they cite it:")
    for q in ranked[:n]:
        x = nb[q]
        dirs = "↔" if len(x["dirs"]) == 2 else next(iter(x["dirs"]))
        ev = x["ev"][0] if x["ev"] else None
        evs = f"  e.g. {v.s(ev[0])}:{ev[1]}" if ev else ""
        print(f"  {dirs} {x['w']:5.1f}  {v.s(q)}  ({v.tag(q)}) · {x['docs']} docs, last {_day(x['last'])}{evs}")
    if len(ranked) > n:
        print(f"  … {len(ranked) - n} weaker neighbours (-n to see more)")
    if flagged:
        print(f"  also linked with {len(flagged)} broadcaster(s), which cite nearly everything: " +
              ", ".join(v.s(q) for q in flagged))
    hubs = [q for q in ranked[:n] if v.u[q]["role"] in ROLE_MARK]
    if hubs:
        print("\nNext hops worth taking (hubs and bridges among the neighbours):")
        for q in hubs:
            print(f"  sieve terrain hop {v.s(q)!r}   # {v.u[q]['role']}, {v.u[q]['degree']} neighbours")


def cmd_hubs(db, n=20):
    v = View(db)
    rows = [r for r in v.u.values() if r["role"] and not r["flag"]]
    print("Hubs by role (Guimerà–Amaral: z = pull inside its community, P = spread across communities)\n")
    for role in ("connector hub", "provincial hub", "connector"):
        sel = sorted((r for r in rows if r["role"] == role), key=lambda r: -(r["strength"] or 0))[:n]
        if sel:
            print(f"{role} ({len(sel)}):")
            for r in sel:
                print(f"  {v.s(r['path'])}  ({r['kind']}) · {r['degree']} neighbours · z {r['z']:.1f} · P {r['p']:.2f}")
            print()
    print("Bridges (betweenness on links of weight ≥ 1):")
    for r in sorted(rows, key=lambda r: -(r["btw"] or 0))[:n]:
        if r["btw"]:
            print(f"  {r['btw']:.3f}  {v.s(r['path'])}  ({r['kind']}, {r['role']})")
    fl = [r for r in v.u.values() if r["flag"]]
    if fl:
        print("\nBroadcasters (cite nearly everything; left out of clustering and bridges; still shown by hop):")
        for r in fl:
            print(f"  {v.s(r['path'])}  ({r['kind']}) · {r['flag_why']}")
        print("  Override in the config: terrain.not_broadcasters / terrain.broadcasters (globs), or tune "
              "terrain.broadcaster {sd, floor, ratio}.")


def cmd_report(db, n=12):
    v = View(db)
    meta = {k: json.loads(x) for k, x in db.execute("select key, value from meta")}
    kinds = {}
    for r in v.u.values():
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    print(f"terrain report · built {datetime.datetime.fromtimestamp(meta['built']):%Y-%m-%d %H:%M} · "
          f"{meta['units']} units: " + ", ".join(f"{k} {c}" for k, c in sorted(kinds.items(), key=lambda x: -x[1])))
    print(f"{meta['top_nodes']} project-level nodes linked · {meta['edges_top']} edges · {meta['communities']} communities\n")
    cmd_hubs(db, n)
    promo = sorted((r for r in v.u.values() if r["kind"] in ("component", "package") and (r["ext_in"] or 0) >= 3),
                   key=lambda r: -r["ext_in"])[:n]
    if promo:
        print("\nComponents cited from many other projects (sub-project, shared library or misplaced data?):")
        for r in promo:
            print(f"  {r['ext_in']:3}  {v.s(r['path'])}  (in {v.s(r['top'])})")
    vend = [r for r in v.u.values() if r["kind"] == "vendored"]
    if vend:
        print(f"\nVendored clones ({len(vend)}): " + ", ".join(sorted(os.path.basename(r["path"]) for r in vend)[:n]) +
              (" …" if len(vend) > n else ""))
    iso = [r for r in v.u.values() if r["top"] == r["path"] and r["kind"] in ("project", "repo", "study")
           and not r["degree"] and not r["flag"]]
    if iso:
        print(f"\nProjects and studies with no links to anything else ({len(iso)}): " +
              ", ".join(v.s(r["path"]) for r in sorted(iso, key=lambda r: r["path"])[:n]) + (" …" if len(iso) > n else ""))
