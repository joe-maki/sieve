"""related: documents in other projects that link to where find's answers sit.

`find` ranks documents by their words. A question like "who else used X" or "what came before this" is answered
in other projects that link to X, and those documents often don't share the search's words. `related` runs find,
takes the units its top results sit in, walks the graph to their strongest neighbours (broadcasters and hidden
folders left out), and shows one document per neighbour: its best match for the words if it has one, else its
summary document (README, HANDOFF, SYNTHESIS, REPORT, PLAN … at the shallowest level, newest first).

Each row is built for a reader that chooses (usually the calling model): the document's own title and the quoted
line where the link is made, so a real use ("built on X's packer") can be told from a passing mention without
opening anything. The caller can also steer: start from units it names instead of find's top results, and keep
only one direction (who uses the start, or what the start built on).

This is the procedure the W2 evaluation tested as the "hop" arm: on usage and lineage questions it added more
judged-useful documents than both find's next 15 results and a same-area placebo; on topic questions that find
already answers it added little.
"""
import bisect, collections, html, os, re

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


_LINES = {}


def _lines(path):           # a document's lines, for its title
    if path not in _LINES:
        try:
            with open(path, errors="replace") as fh:
                _LINES[path] = fh.read(400_000).splitlines()
        except OSError:
            _LINES[path] = []
    return _LINES[path]


def _clean(t):
    t = re.sub(r"<[^>]+>", " ", html.unescape(t))
    t = re.sub(r"[*_`#>|]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def cut(text, width=180):
    """A link's context, cleaned, cut around the first path-like token when long."""
    t = _clean(text)
    if len(t) <= width:
        return t
    m = re.search(r"[\w.-]+/[\w./-]+", t)
    start = max(0, (m.start() if m else 0) - width // 3)
    return ("…" if start else "") + t[start:start + width] + ("…" if start + width < len(t) else "")


STOP = set("the and for with that this from into what when were have been which their there about after before "
           "other also only some more most than then they them over under does done used using uses another".split())


def words_of(wordings):
    return sorted({w for x in wordings or [] for w in re.findall(r"[a-z][a-z0-9-]{3,}", x.lower())} - STOP)


def link_lines(conn, citing, targets, limit=3000):
    """Links from documents under any `citing` unit to paths under any `targets` unit: [(doc, line, context)]."""
    out = []
    for t in targets:
        for d, line, ctx in conn.execute(
                "select d.path, l.line, l.ctx from links l join docs d on d.id = l.doc "
                "where l.target >= ? and l.target < ? limit ?", (t + os.sep, t + os.sep + "￿", limit)):
            if any(d == c or d.startswith(c + os.sep) for c in citing) and \
                    not any(d == x or d.startswith(x + os.sep) for x in targets):
                out.append((d, line, ctx or ""))
    return out


def best_links(conn, unit, seeds, dirs, words, doc, ok=None, k=2):
    """The k link lines that say most about this link: ones using the search's words first, then wordy ones (words
    outside paths), the opened document's own links given a head start; one per citing document."""
    cands = []
    if "←" in dirs:
        cands += link_lines(conn, [unit], list(seeds))
    if "→" in dirs:
        cands += link_lines(conn, list(seeds), [unit])

    def score(x):
        q = _clean(x[2]).lower()
        prose = len(re.findall(r"(?<![/\w.-])[a-z]{3,}(?![/\w.-])", q))
        return 4 * sum(w in q for w in words) + min(prose, 12) + (5 if x[0] == doc else 0)
    out, seen = [], set()
    for d, line, ctx in sorted(cands, key=lambda x: -score(x)):
        if d in seen or (ok and not ok(d)):
            continue
        seen.add(d)
        out.append((d, line, cut(ctx)))
        if len(out) == k:
            break
    return out


def title(path, width=100):
    """A document's own title: its first heading, an HTML <title>, else its first non-empty line."""
    ls = _lines(path)
    head = "\n".join(ls[:60])
    m = re.search(r"<title>(.*?)</title>", head, re.S | re.I) if path.lower().endswith((".html", ".htm")) else None
    if m:
        return _clean(m.group(1))[:width]
    for ln in ls[:60]:
        if ln.startswith("#") and ln.lstrip("#").strip():
            return _clean(ln)[:width]
    in_front = bool(ls) and ls[0].strip() == "---"
    for i, ln in enumerate(ls[:60]):
        if in_front:
            if i > 0 and ln.strip() == "---":
                in_front = False
            elif ln.startswith(("description:", "name:")):
                return _clean(ln.split(":", 1)[1])[:width]
            continue
        if ln.strip():
            return _clean(ln)[:width]
    return ""


def related(conn, g, wordings, n_seed=15, n=15, start=None, direction=None):
    """Returns (seed_docs, seed_tops Counter, rows).

    Seeds: the units find's top `n_seed` documents sit in, or `start` (unit paths the caller chose; the wordings,
    if any, then only pick each neighbour's document). direction: None for both, "users" for units that cite the
    seeds (who used or built on them), "sources" for units the seeds cite (what they built on).
    Each row: unit, score, dirs ('→' the seeds cite it, '←' it cites the seeds), evidence [(doc, line)] (the
    graph's samples), links [(doc, line, quoted context)] (best_links), doc, rank (find's rank of doc, or None for a summary document), last (the
    newest linking document's date)."""
    ranked = [r[0] for r in core.rank_many(conn, wordings)[0]] if wordings else []
    words = words_of(wordings)
    pos = {p: i for i, p in enumerate(ranked)}
    nodes = g.nodes
    seeds = collections.Counter()
    if start:
        seed_docs = []
        for u in start:
            seeds[nodes[u]["top"]] += 1
    else:
        seed_docs = ranked[:n_seed]
        for p in seed_docs:
            u = unit_of(nodes, p)
            if u:
                seeds[nodes[u]["top"]] += 1
    want = {"users": "←", "sources": "→"}.get(direction)
    nb = {}
    for t, k in seeds.items():
        for e, q, d in [(e, e["target"], "→") for e in g.out[("top", t)]] + \
                       [(e, e["source"], "←") for e in g.inn[("top", t)]]:
            r = nodes.get(q, {})
            if q in seeds or r.get("flag") or r.get("role") == "hidden" or (want and d != want):
                continue
            m = e["metadata"]
            x = nb.setdefault(q, {"score": 0.0, "dirs": set(), "evidence": [], "last": None})
            x["score"] += k * m["weight"]
            x["dirs"].add(d)
            x["evidence"] += [tuple(v) for v in m["evidence"]]
            if m.get("last"):
                x["last"] = max(x["last"] or "", m["last"])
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
        rows.append(dict(nb[q], unit=q, doc=doc, rank=pos.get(doc) + 1 if doc in pos else None,
                         links=best_links(conn, q, seeds, nb[q]["dirs"], words, doc)))
    return seed_docs, seeds, rows
