"""A miss log: documents an answer should have used and sieve didn't surface, recorded in a second so they can
become test cases.

  sieve miss "QUESTION" --doc PATH[:LINE] [--doc ...] [--why TEXT] [--cause CAUSE]
  sieve miss --list [--days N]

What the agent can't know, it gives (the question, the document, why it mattered). What sieve can work out, it
fills in: the session, the finds and wide casts that session ran (from the usage log), whether the document was
in anything they showed, and where `find` ranks it now for that session's wordings. That last pair separates "the
wording never reached it" from "it was shown and passed over".

Written to `misses_log` in the config (default: misses.jsonl beside the usage log). Never leaves the machine.
"""
import datetime, json, os, re, time
from pathlib import Path

from . import core, usage

V = 1
CAUSES = ("narrow-search", "stale-doc", "summary-not-source", "output-cut", "no-recency", "out-of-scope", "shown-not-read",
          "other", "unknown")
RANK_DEPTH = 200          # how far down the fused ranking to look for the missed document
MAX_WORDINGS = 12         # the session's wordings used for the rank check (newest first)


def log_path():
    v = core.CFG.data.get("misses_log")
    if v:
        return Path(os.path.expanduser(v))
    u = usage.log_path()
    return (u.parent if u else core.DEFAULT_INDEX.parent) / "misses.jsonl"


def _split_doc(s):
    """PATH or PATH:LINE → (absolute path, line or None)."""
    m = re.match(r"^(.*?):(\d+)$", s)
    path, line = (m.group(1), int(m.group(2))) if m else (s, None)
    return os.path.abspath(os.path.expanduser(path)), line


def session_calls(session, rows=None):
    """The usage rows of one session, oldest first."""
    if not session:
        return []
    if rows is None:
        p = usage.log_path()
        rows = []
        if p and p.exists():
            for line in p.read_text(errors="replace").splitlines():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    return [r for r in rows if r.get("session") == session]


def _tilde(p):
    return "~" + p[len(core.HOME):] if p.startswith(core.HOME + "/") else p


def record(c, question, docs, why="", cause="unknown", session=None, rows=None, show=print):
    session = session if session is not None else os.environ.get("CLAUDE_CODE_SESSION_ID")
    calls = session_calls(session, rows)
    finds = [r for r in calls if r.get("cmd") == "find" and r.get("queries")]
    wides = [r for r in calls if r.get("cmd") == "wide"]
    shown = {}                                       # doc (tilde) → first command that showed it
    for r in calls:
        for item in r.get("returned") or []:
            p = item[0] if isinstance(item, (list, tuple)) else item
            shown.setdefault(p, r["cmd"])
    wordings = list(dict.fromkeys(w for r in reversed(finds) for w in r["queries"]))[:MAX_WORDINGS]
    ranked = [r[0] for r in core.rank_many(c, wordings)[0]][:RANK_DEPTH] if wordings else []
    indexed = {p for (p,) in c.execute("select path from docs")}
    out_docs = []
    for d in docs:
        path, line = _split_doc(d)
        t = _tilde(path)
        out_docs.append({"path": t, "line": line, "exists": os.path.exists(path), "indexed": path in indexed,
                         "shown_by": shown.get(t), "rank_now": ranked.index(path) + 1 if path in ranked else None})
    rec = {"v": V, "ts": datetime.datetime.now().isoformat(timespec="seconds"), "session": session,
           "cwd": os.getcwd(), "question": question.strip(), "docs": out_docs, "why": why, "cause": cause,
           "finds": [r["queries"] for r in finds], "wide_runs": [r["run"] for r in wides if r.get("run")],
           "wordings_ranked": len(wordings)}
    p = log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as fh:
        fh.write(json.dumps(rec) + "\n")
    show(f"logged a miss → {p}")
    if not session:
        show("  no session id (CLAUDE_CODE_SESSION_ID unset): the session's finds weren't attached")
    else:
        show(f"  session: {len(finds)} finds, {len(wides)} wide calls")
    for d in out_docs:
        show(f"  {d['path']}{':' + str(d['line']) if d['line'] else ''}: " + describe(d, len(wordings)))
    return rec


def describe(d, n_wordings):
    if not d["exists"]:
        return "no such file"
    if not d["indexed"]:
        return "not indexed (outside the roots, skipped, or a kind sieve doesn't read)"
    seen = f"shown by {d['shown_by']}" if d.get("shown_by") else "not shown this session"
    if not n_wordings:
        return f"{seen}; no find wordings this session to rank it against"
    rank = f"rank {d['rank_now']} now" if d.get("rank_now") else f"not in the top {RANK_DEPTH}"
    return f"{seen}; {rank} for this session's wordings"


def read(path=None):
    p = path or log_path()
    out = []
    if p.exists():
        for line in p.read_text(errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("v") == V:
                out.append(r)
    return out


def listing(days=None, show=print):
    recs = read()
    if days:
        since = time.time() - days * 86400
        recs = [r for r in recs if datetime.datetime.fromisoformat(r["ts"]).timestamp() >= since]
    p = log_path()
    if not recs:
        show(f"no misses logged{f' in the last {days} days' if days else ''} ({p})")
        return
    show(f"{len(recs)} misses logged ({p}), newest first")
    for r in reversed(recs):
        show(f"\n{r['ts'][:16]}  [{r.get('cause') or 'unknown'}]  {r['question'][:110]}")
        if r.get("why"):
            show(f"  why: {r['why'][:160]}")
        for d in r["docs"]:
            show(f"  {d['path']}{':' + str(d['line']) if d.get('line') else ''}: "
                 + describe(d, r.get("wordings_ranked", 0)))
    usable = sum(bool(any(d["indexed"] for d in r["docs"]) and r.get("finds")) for r in recs)
    show(f"\nWith an indexed document and the session's finds attached (usable as a replay case): {usable} of {len(recs)}")
