"""Retrieval check: where does each query's target document rank, alone and with extra wordings?

  python eval/run_eval.py QUERIES.json [REWORDINGS.json] [-v]

QUERIES.json: [{"id": "q01", "kind": "A", "query": "...", "path": "/abs/path/to/target.md"}, ...]
  kind is free text used to group results, e.g. A = shares words with the target, B = mostly reworded,
  C = no shared words. Pick targets by browsing, not by searching, or the set favours what search finds.
REWORDINGS.json (optional): {"q01": ["wording", ...], ...}, ideally written by someone (or an agent) who saw
  only the query text, never the target.
Uses the index and config sieve normally uses (SIEVE_CONFIG / SIEVE_INDEX to point elsewhere).
This is a regression check for one collection, not a tuning set: don't tune on it.
"""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import core  # noqa: E402


def target_rank(c, q, wordings, shas):
    fused, _ = core.rank_many(c, wordings)
    for i, (path, *_rest) in enumerate(fused, 1):
        if path == q["path"] or shas.get(path) == shas.get(q["path"]):
            return i
    return None


def summary(rows, arm):
    out = []
    for kind in sorted({q["kind"] for q in rows}) + ["all"]:
        rk = [q[arm] for q in rows if kind in ("all", q["kind"])]
        at = lambda k: sum(1 for r in rk if r and r <= k)
        mrr = sum(1 / r for r in rk if r) / len(rk)
        out.append(f"{kind:>4} n={len(rk):3d}  @1 {at(1):3d}  @5 {at(5):3d}  @15 {at(15):3d}  @50 {at(50):3d}  "
                   f"miss {sum(1 for r in rk if not r):3d}  MRR {mrr:.3f}")
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    queries = json.loads(Path(args[0]).read_text())
    rewordings = json.loads(Path(args[1]).read_text()) if len(args) > 1 else {}
    c, writable = core.connect()
    core.refresh(c, writable)
    shas = dict(c.execute("select path, sha from docs"))
    arms = {"query alone": lambda q: [q["query"]]}
    if rewordings:
        arms["query + rewordings"] = lambda q: [q["query"]] + rewordings.get(q["id"], [])
    for q in queries:
        for name, fn in arms.items():
            q[name] = target_rank(c, q, fn(q), shas)
    for name in arms:
        print(f"\n== {name}")
        print("\n".join(summary(queries, name)))
    if "-v" in sys.argv:
        print(f"\n{'id':6} kind " + " ".join(f"{n[:16]:>16}" for n in arms) + "  query")
        for q in queries:
            print(f"{q['id']:6} {q['kind']:>4} " + " ".join(f"{str(q[n] or '-'):>16}" for n in arms) + f"  {q['query']}")
    return queries


if __name__ == "__main__":
    main()
