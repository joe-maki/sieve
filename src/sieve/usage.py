"""A local usage log: one JSON line per sieve call, so how sieve is used can be counted instead of remembered.

Written to `usage_log` in the config (default ~/.cache/sieve/usage.jsonl, beside the index, which agent sandboxes
usually let sieve write). Never leaves the machine. `"usage_log": false` turns it off; `"usage_log_queries": false`
keeps counts but drops the wordings themselves and the paths `find` returned.
"""
import collections, datetime, json, os, time
from pathlib import Path

from . import core

FOLLOW_UPS = ("gaps", "stale", "lineage", "show")


def log_path():
    env_v = os.environ.get("SIEVE_USAGE_LOG")
    if env_v is not None:
        raw = env_v.strip()
        if raw.lower() in ("", "0", "false", "off", "none", "no"):
            return None
        return Path(os.path.expanduser(raw))
    v = core.CFG.data.get("usage_log", None)
    if v is False:
        return None
    return Path(os.path.expanduser(v)) if v else core.DEFAULT_INDEX.parent / "usage.jsonl"


def record(cmd, args, seconds, results=None, extra=None):
    """Append one row; never raises (a logging failure must not break a search)."""
    try:
        p = log_path()
        if not p:
            return
        qs = list(getattr(args, "queries", []) or [])
        flags = sorted(k for k in ("since", "within", "recent", "all_terms", "transcript", "seen", "data")
                       if getattr(args, k, None))
        row = {"ts": datetime.datetime.now().isoformat(timespec="seconds"), "cmd": cmd,
               "session": os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID"),
               "cwd": os.getcwd(),
               "n_wordings": len(qs) or None, "flags": flags, "seconds": round(seconds, 2), "results": results,
               "file": getattr(args, "file", None)}
        keep_text = core.CFG.data.get("usage_log_queries", True)
        if qs and keep_text:
            row["queries"] = qs
        if extra:
            row.update(extra)
        if not keep_text:                 # the returned paths say what was asked about as plainly as the wordings
            row.pop("returned", None)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception:
        pass


def summary(days=14, show=print):
    p = log_path()
    if not p or not p.exists():
        show(f"no usage log yet ({p or 'logging is off'})")
        return
    since = time.time() - days * 86400
    rows = []
    for line in p.read_text(errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if datetime.datetime.fromisoformat(r["ts"]).timestamp() >= since:
            rows.append(r)
    if not rows:
        show(f"no calls in the last {days} days ({p})")
        return
    by_cmd = collections.Counter(r["cmd"] for r in rows)
    sessions = collections.defaultdict(list)
    for r in rows:
        sessions[r.get("session") or f"no-session:{r['ts'][:10]}"].append(r)
    finds = [r for r in rows if r["cmd"] == "find"]
    show(f"sieve usage, last {days} days ({p}): {len(rows)} calls in {len(sessions)} sessions")
    show("  by command: " + ", ".join(f"{k} {v}" for k, v in by_cmd.most_common()))
    if finds:
        w = collections.Counter(r.get("n_wordings") or 0 for r in finds)
        show("  wordings per find: " + ", ".join(f"{k}: {w[k]}" for k in sorted(w)))
        for flag in ("recent", "since", "within"):
            n = sum(flag in r.get("flags", []) for r in finds)
            if n:
                show(f"  finds with --{flag}: {n} of {len(finds)}")
    fs = [s for s in sessions.values() if any(r["cmd"] == "find" for r in s)]
    if fs:
        show(f"  sessions with a find ({len(fs)}), share that also ran: " +
             ", ".join(f"{c} {sum(any(r['cmd'] == c for r in s) for s in fs)}/{len(fs)}" for c in FOLLOW_UPS))
        hinted = [s for s in fs if any((r.get("hints") or {}).get(k) for r in s for k in ("hub", "stale"))]
        if hinted:
            followed = sum(any(r["cmd"] in ("lineage", "stale") for r in s) for s in hinted)
            show(f"  sessions where find suggested lineage/stale: {len(hinted)}; ran one of them: {followed}")
    show("\n  recent sessions (newest first): first wordings")
    for sid, s in sorted(sessions.items(), key=lambda kv: kv[1][-1]["ts"], reverse=True)[:12]:
        q = next((r.get("queries") for r in s if r.get("queries")), None)
        cmds = collections.Counter(r["cmd"] for r in s)
        show(f"  {s[0]['ts'][:16]}  {'/'.join(f'{k}×{v}' for k, v in cmds.items()):28s} "
             f"{('; '.join(q[:3]))[:90] if q else ''}")
