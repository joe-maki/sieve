"""Edges between units, and the graph measures that run on them.

Edges (all EXTRACTED: read from disk, no judgement):
- references: a document in unit A links to a path in unit B (sieve's link table). Each citing document adds
  1/sqrt(k) to the edge, where k is the number of distinct units that document links to. An index or an eval
  folder that cites everything adds little to each edge, a focused document adds a full 1 (the inverse-degree
  idea of Adamic-Adar, applied per document; architecture recovery calls such senders "omnipresent").
- related: a [[wiki-link]] between two notes in the same notes folder.
- isPartOf: the folder structure.

Measures: Louvain communities on the top-level graph; Guimerà-Amaral roles (within-community z-score and
participation coefficient); Brandes betweenness for bridges; personalized PageRank (not wired to a command yet).
"""
import collections, math, os, re

WIKI_RE = re.compile(r"\[\[([^\]|#]+)(?:[#|][^\]]*)?\]\]")
NAME_RE = re.compile(r"^name:\s*(.+?)\s*$", re.M)


def top_of(units, path, roles=None):
    """The unit a node rolls up to in the project-level graph. Tools (scripts) fold into the unit that holds them.
    Without roles (the first pass), components and packages fold into their owner; with roles (judge.role), the
    folders judged `part` fold and units and resources stay themselves. Nothing folds into a container, log, notes
    or tool folder: those only group."""
    def folds(u):
        if u.kind == "tool":
            return True
        if roles is not None and u.path in roles:
            return roles[u.path] == "part"
        return u.kind in ("component", "package")
    u = units[path]
    while folds(u) and u.parent and units[u.parent].kind not in ("container", "log", "notes", "tooldir"):
        u = units[u.parent]
    return u.path


def _norm(s):
    return re.sub(r"[-_\s]+", "-", s.strip().lower())


def link_edges(conn, units, resolve, ignore=None):
    """Read sieve's docs and links tables. Returns (edges, docstats).
    edges[(a, b)] = {weight, n_docs, n_links, first, last, evidence[(doc, line)]}; docstats[unit] = [n, first, last]."""
    docs = {}
    stats = collections.defaultdict(lambda: [0, None, None])
    ignore = ignore or (lambda p: False)
    for did, path, mtime in conn.execute("select id, path, mtime from docs"):
        if ignore(path):
            continue
        u = resolve(path)
        if u is None:
            continue
        docs[did] = (path, u, mtime)
        s = stats[u]
        s[0] += 1
        s[1] = mtime if s[1] is None else min(s[1], mtime)
        s[2] = mtime if s[2] is None else max(s[2], mtime)
    per_doc = collections.defaultdict(lambda: collections.defaultdict(list))   # doc -> target unit -> lines
    for did, line, target in conn.execute("select doc, line, target from links where target is not null"):
        d = docs.get(did)
        if not d or not target.startswith("/"):
            continue
        tu = resolve(target)
        if tu is None or tu == d[1] or ignore(target):
            continue
        per_doc[did][tu].append(line)
    anc = {}

    def ancestors(p):
        if p not in anc:
            out, u = set(), units[p]
            while u.parent:
                out.add(u.parent)
                u = units[u.parent]
            anc[p] = out
        return anc[p]

    edges = {}
    for did, targets in per_doc.items():
        path, su, mtime = docs[did]
        # a doc never links to its own unit's ancestors or descendants, except a tool: a README naming its own
        # script documents that tool
        tg = {t: ls for t, ls in targets.items()
              if t not in ancestors(su) and (su not in ancestors(t) or units[t].kind == "tool")}
        if not tg:
            continue
        w = 1.0 / math.sqrt(len(tg))
        for t, lines in tg.items():
            e = edges.setdefault((su, t), {"weight": 0.0, "n_docs": 0, "n_links": 0, "first": mtime, "last": mtime,
                                           "evidence": []})
            e["weight"] += w
            e["n_docs"] += 1
            e["n_links"] += len(lines)
            e["first"], e["last"] = min(e["first"], mtime), max(e["last"], mtime)
            if len(e["evidence"]) < 3:
                e["evidence"].append((path, min(lines)))
    return edges, stats


def wiki_edges(units):
    """[[name]] links between notes in one notes folder, matched by file stem or front-matter name, with
    '-', '_' and spaces treated alike."""
    edges = {}
    for folder in [p for p, u in units.items() if u.kind == "notes"]:
        notes = [p for p in units[folder].children if units[p].kind == "note"]
        key, texts = {}, {}
        for p in notes:
            try:
                with open(p, errors="replace") as fh:
                    t = fh.read()
            except OSError:
                continue
            texts[p] = t
            key[_norm(os.path.splitext(os.path.basename(p))[0])] = p
            m = NAME_RE.search(t[:600])
            if m:
                key[_norm(m.group(1).strip("\"'"))] = p
        for p, t in texts.items():
            for n, m in enumerate(WIKI_RE.finditer(t)):
                q = key.get(_norm(m.group(1)))
                if q and q != p and (p, q) not in edges:
                    line = t.count("\n", 0, m.start()) + 1
                    edges[(p, q)] = {"weight": 1.0, "n_docs": 1, "n_links": 1, "first": None, "last": None,
                                     "evidence": [(p, line)]}
    return edges


def broadcasters(edges, floor=20, ratio=10, sd=3.0):
    """Senders that cite nearly everything and are cited by almost nothing: eval folders, indexes, registries.
    Out-degree above mean + `sd` standard deviations (and at least `floor`), and at least `ratio` times (in-degree
    + 1). Returns {unit: (out-degree, in-degree)}. The thresholds come from the config (cartographer.broadcaster). They stay in
    the graph but sit out clustering and betweenness, as architecture recovery sets aside omnipresent modules
    (Müller et al. 1993) before clustering."""
    out, inn = collections.Counter(), collections.Counter()
    for a, b in {(k[0], k[1]) for k in edges}:
        out[a] += 1
        inn[b] += 1
    nodes = set(out) | set(inn)
    if not nodes:
        return {}
    vals = [out[n] for n in nodes]
    mu = sum(vals) / len(vals)
    dev = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals))
    cut = max(floor, mu + sd * dev)
    return {n: (out[n], inn[n]) for n in nodes if out[n] >= cut and out[n] >= ratio * (inn[n] + 1)}


def undirected(edges, nodes=None):
    adj = collections.defaultdict(lambda: collections.defaultdict(float))
    for (a, b), e in edges.items():
        if a == b or (nodes is not None and (a not in nodes or b not in nodes)):
            continue
        adj[a][b] += e["weight"]
        adj[b][a] += e["weight"]
    return adj


def louvain(adj, resolution=1.0, seed_order=None):
    """Deterministic Louvain (Blondel et al. 2008): local moving then aggregation, nodes visited in sorted order.
    adj: node -> {neighbour: weight}, symmetric. Returns node -> community index."""
    nodes = sorted(adj) if seed_order is None else list(seed_order)
    member = {n: n for n in nodes}                   # original node -> current super-node
    g = {n: dict(adj[n]) for n in nodes}
    while True:
        m2 = sum(sum(nb.values()) for nb in g.values())
        if m2 == 0:
            break
        k = {n: sum(nb.values()) for n, nb in g.items()}
        comm = {n: n for n in g}
        tot = dict(k)
        moved_any, improved = False, True
        order = sorted(g)
        while improved:
            improved = False
            for n in order:
                c0 = comm[n]
                links = collections.defaultdict(float)
                for nb, w in g[n].items():
                    if nb != n:
                        links[comm[nb]] += w
                tot[c0] -= k[n]
                best, best_gain = c0, links.get(c0, 0.0) - resolution * tot[c0] * k[n] / m2
                for c, w in sorted(links.items()):
                    gain = w - resolution * tot[c] * k[n] / m2
                    if gain > best_gain + 1e-12:
                        best, best_gain = c, gain
                tot[best] += k[n]
                if best != c0:
                    comm[n] = best
                    improved = moved_any = True
        if not moved_any:
            break
        ng = collections.defaultdict(lambda: collections.defaultdict(float))
        for n, nb in g.items():
            for m, w in nb.items():
                ng[comm[n]][comm[m]] += w
        for o in member:
            member[o] = comm[member[o]]
        g = {n: dict(nb) for n, nb in ng.items()}
    ids = {c: i for i, c in enumerate(sorted(set(member.values()),
                                             key=lambda c: (-sum(1 for v in member.values() if v == c), c)))}
    return {n: ids[c] for n, c in member.items()}


def roles(adj, comm):
    """Guimerà & Amaral (2005): z = within-community strength z-score, P = participation coefficient.
    Hubs have z >= 2.5 (or are the top of a small community, see below); connector hubs have P > 0.3,
    non-hub connectors P > 0.62."""
    within = {}
    for n, nb in adj.items():
        within[n] = sum(w for m, w in nb.items() if comm.get(m) == comm.get(n))
    by_c = collections.defaultdict(list)
    for n in adj:
        by_c[comm[n]].append(within[n])
    mu = {c: sum(v) / len(v) for c, v in by_c.items()}
    sd = {c: math.sqrt(sum((x - mu[c]) ** 2 for x in v) / len(v)) for c, v in by_c.items()}
    out = {}
    for n, nb in adj.items():
        k = sum(nb.values())
        c = comm[n]
        z = (within[n] - mu[c]) / sd[c] if sd[c] > 0 else 0.0
        share = collections.defaultdict(float)
        for m, w in nb.items():
            share[comm[m]] += w
        p = 1.0 - sum((s / k) ** 2 for s in share.values()) if k else 0.0
        # z >= 2.5 cannot happen in communities under ~8 nodes; there, the strongest member with z >= 1.5 counts
        hub = z >= 2.5 or (len(by_c[c]) < 8 and z >= 1.5)
        if hub:
            role = "connector hub" if p > 0.3 else "provincial hub"
        else:
            role = "connector" if p > 0.62 else "peripheral" if p <= 0.05 else "member"
        out[n] = {"z": z, "p": p, "role": role, "strength": k, "degree": len(nb)}
    return out


def betweenness(adj, min_weight=0.0):
    """Brandes (2001), unweighted, on edges with weight >= min_weight. Normalised to [0, 1]."""
    g = {n: [m for m, w in nb.items() if w >= min_weight] for n, nb in adj.items()}
    bc = dict.fromkeys(g, 0.0)
    for s in sorted(g):
        stack, pred = [], {v: [] for v in g}
        sigma, dist = dict.fromkeys(g, 0), dict.fromkeys(g, -1)
        sigma[s], dist[s] = 1, 0
        q = collections.deque([s])
        while q:
            v = q.popleft()
            stack.append(v)
            for w in g[v]:
                if dist[w] < 0:
                    dist[w] = dist[v] + 1
                    q.append(w)
                if dist[w] == dist[v] + 1:
                    sigma[w] += sigma[v]
                    pred[w].append(v)
        delta = dict.fromkeys(g, 0.0)
        while stack:
            w = stack.pop()
            for v in pred[w]:
                delta[v] += sigma[v] / sigma[w] * (1 + delta[w])
            if w != s:
                bc[w] += delta[w]
    n = len(g)
    norm = (n - 1) * (n - 2) if n > 2 else 1
    return {v: x / norm for v, x in bc.items()}


def ppr(adj, seeds, alpha=0.15, iters=40):
    """Personalized PageRank (HippoRAG; Aider's repo map): random walk with restart to the seeds."""
    if not seeds:
        return {}
    restart = {s: 1.0 / len(seeds) for s in seeds}
    k = {n: sum(nb.values()) for n, nb in adj.items()}
    r = dict(restart)
    for _ in range(iters):
        nr = collections.defaultdict(float)
        for n, x in r.items():
            if k.get(n):
                for m, w in adj[n].items():
                    nr[m] += (1 - alpha) * x * w / k[n]
            else:
                for s, y in restart.items():
                    nr[s] += (1 - alpha) * x * y
        for s, y in restart.items():
            nr[s] += alpha * y
        r = nr
    return dict(r)
