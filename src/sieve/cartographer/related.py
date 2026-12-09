"""related: documents in other projects that link to where find's answers sit.

`find` ranks documents by their words. A question like "who else used X" or "what came before this" is answered
in other projects that link to X, and those documents often don't share the search's words. `related` runs find,
takes the units its top results sit in, walks the graph to their strongest neighbours (broadcasters and hidden
folders left out), and shows one document per neighbour: its best match for the words if it has one, else its
summary document (README, HANDOFF, SYNTHESIS, REPORT, PLAN … at the shallowest level, newest first).

This is the procedure the W2 evaluation tested as the "hop" arm: on usage and lineage questions it added more
judged-useful documents than both find's next 15 results and a same-area placebo; on topic questions that find
already answers it added little.
"""
import bisect, collections, os

from .. import core

SUMMARY_NAMES = ["readme", "handoff", "synthesis", "report", "results", "plan", "index", "notes", "spec", "design"]
DATA_EXTS = {".json", ".jsonl", ".csv", ".tsv", ".parquet"}


def is_text(p):
    b = os.path.basename(p).lower()
    return os.path.splitext(b)[1] not in DATA_EXTS and not b.endswith(".lock") and "lock." not in b


class Docs:
    """Indexed document paths, for 'documents under this unit'."""

    def __init__(self, conn):
        self.paths = sorted(p for (p,) in conn.execute("select path from docs"))
        self.set = set(self.paths)

    def under(self, unit):
        if unit in self.set:                       # a note is a unit and a document at once
            return [unit]
        lo = bisect.bisect_left(self.paths, unit + os.sep)
        hi = bisect.bisect_left(self.paths, unit + os.sep + "￿")
        return self.paths[lo:hi]


def unit_of(nodes, p):
    q = p
    while q and q != os.sep:
        if q in nodes:
            return q
        q = os.path.dirname(q)
    return None


def summary_doc(docs, unit, skip):
    cands = [p for p in docs.under(unit) if is_text(p) and p not in skip]
    if not cands:
        return None

    def key(p):
        rel = os.path.relpath(p, unit) if p != unit else os.path.basename(p)
        stem = os.path.splitext(os.path.basename(p))[0].lower()
        pri = next((i for i, n in enumerate(SUMMARY_NAMES) if stem.startswith(n)), len(SUMMARY_NAMES))
        try:
            mt = os.stat(p).st_mtime
        except OSError:
            mt = 0
        return (rel.count(os.sep), pri, -mt)
    return min(cands, key=key)


def related(conn, g, wordings, n_seed=15, n=15):
    """Returns (seed_docs, seed_tops Counter, rows). Each row: unit, score, dirs ('→' the seeds cite it, '←' it
    cites the seeds), evidence [(doc, line)], doc, rank (find's rank of doc, or None for a summary document)."""
    ranked = [r[0] for r in core.rank_many(conn, wordings)[0]]
    pos = {p: i for i, p in enumerate(ranked)}
    seed_docs = ranked[:n_seed]
    nodes = g.nodes
    seeds = collections.Counter()
    for p in seed_docs:
        u = unit_of(nodes, p)
        if u:
            seeds[nodes[u]["top"]] += 1
    nb = {}
    for t, k in seeds.items():
        for e, q, d in [(e, e["target"], "→") for e in g.out[("top", t)]] + \
                       [(e, e["source"], "←") for e in g.inn[("top", t)]]:
            r = nodes.get(q, {})
            if q in seeds or r.get("flag") or r.get("role") == "hidden":
                continue
            x = nb.setdefault(q, {"score": 0.0, "dirs": set(), "evidence": []})
            x["score"] += k * e["metadata"]["weight"]
            x["dirs"].add(d)
            x["evidence"] += [tuple(v) for v in e["metadata"]["evidence"]]
    docs = Docs(conn)
    taken = set(seed_docs)
    rows = []
    for q in sorted(nb, key=lambda q: -nb[q]["score"]):
        if len(rows) >= n:
            break
        inside = [p for p in docs.under(q) if p in pos and p not in taken and is_text(p)]
        doc = min(inside, key=pos.get) if inside else summary_doc(docs, q, taken)
        if not doc:
            continue
        taken.add(doc)
        rows.append(dict(nb[q], unit=q, doc=doc, rank=pos.get(doc) + 1 if doc in pos else None))
    return seed_docs, seeds, rows
