"""`sieve cartographer …` subcommands: build, units, hop, hubs, tools, report, export (learn lives in runs.py)."""
import os, re

from . import store as S

ROLE_MARK = {"connector hub": "★ connector hub", "provincial hub": "★ hub", "connector": "⇄ bridge"}
CMD = "sieve cartographer"


def _day(t):
    return t[:10] if t else "—"


class View:
    """The loaded graph, with path shortening relative to the roots' common folder."""

    def __init__(self, g):
        self.g = g
        self.u = g.nodes
        roots = g.meta.get("roots") or []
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
            raise SystemExit(f"cartographer: nothing matches {arg!r}")
        best = sorted(hits, key=lambda p: (len(p), p))
        raise SystemExit("cartographer: several units match; give more of the path:\n  " +
                         "\n  ".join(self.s(p) for p in best[:12]))

    def tag(self, p):
        r = self.u[p]
        bits = [f"{r['role']}: {r['kind']}" if r.get("role") else r["kind"]]
        if r.get("hub_role") in ROLE_MARK:
            bits.append(ROLE_MARK[r["hub_role"]])
        if r["flag"]:
            bits.append(r["flag"])
        if r["docs"]:
            bits.append(f"{r['docs']} docs, last {_day(r['last'])}")
        if r.get("runs"):
            bits.append(f"run {r['runs']}× in {r['sessions']} sessions, last {_day(r['last_run'])}")
        return " · ".join(bits)

    def edges(self, p, level):
        """Edges in and out of p; at unit level, of p's whole subtree (edges inside the subtree dropped)."""
        if level == "top":
            return self.g.out[("top", p)], self.g.inn[("top", p)]
        sub = p + os.sep
        inside = lambda x: x == p or x.startswith(sub)
        keys = [q for q in self.u if inside(q)]
        out = [e for q in keys for e in self.g.out[("unit", q)] if not inside(e["target"])]
        inn = [e for q in keys for e in self.g.inn[("unit", q)] if not inside(e["source"])]
        return out, inn


def freshness_line(g, conn=None):
    """One line up front: when the graph was built and how far the disk has moved since. A stale graph is still
    used, with this warning, never as a silent miss."""
    f = S.freshness(g, conn)
    if not f["built"]:
        return "graph: no build date recorded · rebuild: sieve cartographer build"
    age = f["age_days"]
    age = max(0.0, age)
    ago = f"{age * 24:.0f} h ago" if age < 1 else f"{age:.0f} d ago"
    bits = [f"graph built {f['built'][:16].replace('T', ' ')} ({ago})"]
    if conn is not None:
        bits.append(f"{f['changed']} of its {f['tops']} top-level units have documents changed since")
        if f["new_dirs"]:
            bits.append(f"{f['new_dirs']} new folder{'s' if f['new_dirs'] > 1 else ''} it doesn't know")
    if f["gone"]:
        bits.append(f"{f['gone']} gone from disk")
    line = " · ".join(bits)
    if f["stale"]:
        line += f"\n  ⚑ stale: links made since are missing from it; using it anyway → refresh: {CMD} build (~10 s)"
    return line


def cmd_units(g, path=None, depth=2, conn=None):
    v = View(g)
    print(freshness_line(g, conn))
    roots = [v.resolve(path)] if path else sorted(p for p, r in v.u.items() if r["parent"] is None)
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
        tools = [c for c in ch if v.u[c]["kind"] == "tool"]
        for c in ch:
            if v.u[c]["kind"] not in ("note", "tool"):
                walk(c, d + 1)
        if notes:
            print("  " * (d + 1) + f"{len(notes)} notes")
        if tools:
            names = [os.path.basename(t) for t in tools]
            print("  " * (d + 1) + f"{len(tools)} tools: " + ", ".join(names[:8]) + (" …" if len(names) > 8 else "") +
                  f"   ({CMD} tools {v.s(p)!r})")
    for p in roots:
        walk(p, 0)


def cmd_hop(g, arg, n=15, fine=False):
    v = View(g)
    p = v.resolve(arg)
    r = v.u[p]
    level = "unit" if fine or r["top"] != p else "top"
    print(f"{v.s(p)}  ({v.tag(p)})")
    if r["top"] != p:
        print(f"  part of {v.s(r['top'])}")
    if r["kind"] == "tool":
        if r.get("summary"):
            print(f"  “{r['summary']}”")
        print(f"  tool because: {'; '.join(r.get('qualified_by') or [])}")
    if r.get("role_why"):
        print(f"  {r['role']} because: {'; '.join(r['role_why'])}")
    if r.get("hub_role"):
        print(f"  hub role: {r['hub_role']} · community {r['community']} · z {r['z']:.1f} · participation {r['p']:.2f}"
              f" · {r['degree']} neighbours")
    out, inn = v.edges(p, level)
    nb = {}
    for e, d in [(e, "→") for e in out] + [(e, "←") for e in inn]:
        q = e["target"] if d == "→" else e["source"]
        m = e["metadata"]
        x = nb.setdefault(q, {"w": 0.0, "dirs": set(), "docs": 0, "last": None, "ev": []})
        x["w"] += m["weight"]
        x["dirs"].add(d)
        x["docs"] += m["docs"]
        if m["last"]:
            x["last"] = max(x["last"] or "", m["last"])
        x["ev"] += m["evidence"]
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
    hubs = [q for q in ranked[:n] if v.u[q].get("hub_role") in ROLE_MARK]
    if hubs:
        print("\nNext hops worth taking (hubs and bridges among the neighbours):")
        for q in hubs:
            print(f"  {CMD} hop {v.s(q)!r}   # {v.u[q]['hub_role']}, {v.u[q]['degree']} neighbours")


def related_rows(v, rows):
    """The text of related's rows, as the caller sees them: the unit, the document to open with its own title, and
    the quoted lines where the link is made."""
    from . import related as R
    out = []
    for r in rows:
        dirs = "↔" if len(r["dirs"]) == 2 else next(iter(r["dirs"]))
        how = f"find rank {r['rank']}" if r["rank"] else "its summary document"
        out.append(f"  {dirs} {r['score']:5.1f}  {v.s(r['unit'])}  ({v.tag(r['unit'])})"
                   + (f" · newest link {_day(r['last'])}" if r.get("last") else ""))
        t = R.title(r["doc"])
        out.append(f"       open: {v.s(r['doc'])}" + (f"  “{t}”" if t else "") + f"  ({how})")
        for d, line, q in r["links"]:
            out.append(f"       link: {v.s(d)}:{line}  “{q}”")
    return out


def cmd_related(conn, g, wordings, n=15, start=None, direction=None):
    """Documents in other projects linked to where find's top 15 sit (or to units the caller names)."""
    from . import related as R
    v = View(g)
    starts = [v.resolve(s) for s in start] if start else None
    seed_docs, seeds, rows = R.related(conn, g, wordings, n=n, start=starts, direction=direction)
    print(freshness_line(g, conn))
    if not seeds:
        print("related: find returned nothing for these wordings")
        return
    src = "start" if starts else "find's top 15 sit in"
    print(f"{src}: " + " · ".join(f"{v.s(t)} ({k})" for t, k in seeds.most_common()))
    if not rows:
        print("  no links " + {"users": "into", "sources": "out of"}.get(direction, "in or out of") +
              " these units (only the folder tree places them)")
        return
    print("\nLinked elsewhere, strongest link first (→ they cite it · ← it cites them). Each row: the unit, the"
          "\ndocument to open (its own title), and the line where the link is made. Open only rows whose link fits.")
    print("\n".join(related_rows(v, rows)))
    print(f"\nSteer: --from UNIT (start from a unit you choose) · --users (who cites or uses it) · --sources (what it"
          f"\nbuilt on). For one row: {CMD} hop UNIT · sieve lineage FILE")


def cmd_hubs(g, n=20):
    v = View(g)
    rows = [r for r in v.u.values() if r.get("hub_role") and not r["flag"]]
    print("Hubs by role (Guimerà–Amaral: z = pull inside its community, P = spread across communities)\n")
    for role in ("connector hub", "provincial hub", "connector"):
        sel = sorted((r for r in rows if r["hub_role"] == role), key=lambda r: -(r["strength"] or 0))[:n]
        if sel:
            print(f"{role} ({len(sel)}):")
            for r in sel:
                print(f"  {v.s(r['path'])}  ({r['kind']}) · {r['degree']} neighbours · z {r['z']:.1f} · P {r['p']:.2f}")
            print()
    print("Bridges (betweenness on links of weight ≥ 1):")
    for r in sorted(rows, key=lambda r: -(r["betweenness"] or 0))[:n]:
        if r["betweenness"]:
            print(f"  {r['betweenness']:.3f}  {v.s(r['path'])}  ({r['kind']}, {r['hub_role']})")
    fl = [r for r in v.u.values() if r["flag"]]
    if fl:
        print("\nBroadcasters (cite nearly everything; left out of clustering and bridges; still shown by hop):")
        for r in fl:
            print(f"  {v.s(r['path'])}  ({r['kind']}) · {r['flag_why']}")
        print("  Override in the config: cartographer.not_broadcasters / cartographer.broadcasters (globs), or tune "
              "cartographer.broadcaster {sd, floor, ratio}.")


def _tool_rows(v, arg=None):
    rows = [r for r in v.u.values() if r["kind"] == "tool"]
    if arg:
        base = os.path.normpath(os.path.abspath(os.path.expanduser(arg)))
        try:
            p = v.resolve(arg)
        except SystemExit:
            p = None
        if p and v.u[p]["kind"] != "tool":           # a unit: its tools and the tools below it
            rows = [r for r in rows if r["path"].startswith(p + os.sep)]
        elif not os.path.exists(base) or p is None:   # otherwise words to match in the name, path or summary
            words = arg.lower().split()
            rows = [r for r in rows if all(w in (r["path"] + " " + (r.get("summary") or "")).lower() for w in words)]
        else:
            rows = [v.u[p]]
    return rows


def cmd_tools(g, arg=None, n=40, sort="cited"):
    """Scripts that count as tools, with what they do (docstring), why they count, who cites them and how often
    they were run (runs only since capture began)."""
    v = View(g)
    rows = _tool_rows(v, arg)
    cites = {r["path"]: sum(1 for e in g.inn[("unit", r["path"])] if e["relation"] == "references") for r in rows}
    users = {r["path"]: sum(1 for e in g.inn[("unit", r["path"])] if e["relation"] in ("imports", "wraps"))
             for r in rows}
    key = {"cited": lambda r: (-(r["ext_in"] or 0), -cites[r["path"]], r["path"]),
           "runs": lambda r: (-(r.get("runs") or 0), -(r.get("sessions") or 0), r["path"]),
           "recent": lambda r: (r.get("last_run") or "", r["path"])}[sort]
    rows = sorted(rows, key=key, reverse=(sort == "recent"))
    if not rows:
        print("cartographer: no tools match" + (f" {arg!r}" if arg else ""))
        return
    print(f"{len(rows)} tools" + (f" matching {arg!r}" if arg else "") + f", by {sort}:")
    for r in rows[:n]:
        bits = []
        if r["ext_in"]:
            bits.append(f"cited from {r['ext_in']} other projects")
        if cites[r["path"]]:
            bits.append(f"{cites[r['path']]} citing units")
        if users[r["path"]]:
            bits.append(f"imported or wrapped by {users[r['path']]}")
        if r.get("entry"):
            bits.append(f"entry point {r['entry']}")
        if r.get("runs"):
            bits.append(f"run {r['runs']}× / {r['sessions']} sessions, last {_day(r['last_run'])}")
        print(f"  {v.s(r['path'])}" + (f"  — {r['summary']}" if r.get("summary") else ""))
        print(f"      {' · '.join(bits) or r['why']}")
    if len(rows) > n:
        print(f"  … {len(rows) - n} more (-n to see more)")
    print(f"\nFollow one: {CMD} hop PATH   (who cites, imports, wraps or copied it)")


def cmd_report(g, n=12):
    v = View(g)
    m = g.meta
    kinds = {}
    for r in v.u.values():
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    print(f"cartographer report · built {m['built'][:16].replace('T', ' ')} · {m['units']} units: " +
          ", ".join(f"{k} {c}" for k, c in sorted(kinds.items(), key=lambda x: -x[1])))
    if m.get("roles"):
        print("roles: " + ", ".join(f"{k} {c}" for k, c in sorted(m["roles"].items(), key=lambda x: -x[1])) +
              "  (unit = own node · part = folds into its owner · resource = data · hidden = ignored)")
    print(f"{m['top_nodes']} project-level nodes linked · {m['edges_top']} edges · {m['communities']} communities\n")
    cmd_hubs(g, n)
    folded = (lambda r: r.get("role") == "part") if m.get("roles") else \
        (lambda r: r["kind"] in ("component", "package"))
    promo = sorted((r for r in v.u.values() if folded(r) and r["kind"] != "tool" and (r["ext_in"] or 0) >= 3),
                   key=lambda r: -r["ext_in"])[:n]
    if promo:
        print("\nParts cited from many other projects (a unit or resource of their own?):")
        for r in promo:
            print(f"  {r['ext_in']:3}  {v.s(r['path'])}  (in {v.s(r['top'])})")
    tools = [r for r in v.u.values() if r["kind"] == "tool"]
    if tools:
        why = {}
        for r in tools:
            for q in r.get("qualified_by") or []:
                k = q.split(" ")[0] if not q.startswith("in a tool") else "tool folder"
                why[k] = why.get(k, 0) + 1
        print(f"\nTools ({len(tools)}): " + ", ".join(f"{k} {c}" for k, c in sorted(why.items(), key=lambda x: -x[1])))
        for r in sorted(tools, key=lambda r: -(r["ext_in"] or 0))[:min(n, 8)]:
            if r["ext_in"]:
                print(f"  {r['ext_in']:3}  {v.s(r['path'])}" + (f"  — {r['summary']}" if r.get("summary") else ""))
        ran = sorted((r for r in tools if r.get("runs")), key=lambda r: -r["runs"])[:min(n, 8)]
        if ran:
            print("  most run (since capture began): " +
                  ", ".join(f"{os.path.basename(r['path'])} {r['runs']}×" for r in ran))
        copies = sum(1 for e in g.edges if e["relation"] == "wasDerivedFrom" and e["metadata"]["level"] == "unit")
        if copies:
            print(f"  {copies} scripts are copies of a script in another unit (relation wasDerivedFrom)")
    vend = [r for r in v.u.values() if r["kind"] == "vendored"]
    if vend:
        print(f"\nVendored clones ({len(vend)}): " + ", ".join(sorted(os.path.basename(r["path"]) for r in vend)[:n]) +
              (" …" if len(vend) > n else ""))
    unitish = (lambda r: r.get("role") == "unit") if m.get("roles") else \
        (lambda r: r["kind"] in ("project", "repo", "study"))
    iso = [r for r in v.u.values() if r["top"] == r["path"] and unitish(r)
           and not r["degree"] and not r["flag"]]
    if iso:
        print(f"\nProjects and studies with no links to anything else ({len(iso)}): " +
              ", ".join(v.s(r["path"]) for r in sorted(iso, key=lambda r: r["path"])[:n]) + (" …" if len(iso) > n else ""))
