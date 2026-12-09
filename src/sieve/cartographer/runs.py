"""Script runs captured from Claude Code transcripts, kept from now on so tools can be weighted by use.

Runs never decide whether a script is a tool (transcripts are swept after about 30 days, and a tool put down for
months still counts); they are metadata: how many runs, in how many sessions, first and last. The store
(`runs.jsonl` beside the index, or `cartographer.runs_store`) is append-only, so runs outlive the transcripts.

Each event: {"ev": "run", "v": 1, "id": "<tool_use id>:<n>", "script": "~/…", "session", "ts", "project",
"subagent"}. The command's arguments are never stored: only which script ran, when, and in which session.
Learned by `sieve carto learn` and by the Stop/SessionEnd hook that already runs `sieve routes learn --hook`.
Turn off with `"cartographer": {"capture_runs": false}`.
"""
import collections, fnmatch, json, os, re
from pathlib import Path

from .. import core, routes
from . import settings

V = 1
PY = re.compile(r"^python(\d(\.\d+)?)?$")
SHELLS = {"bash", "sh", "zsh"}
PREFIXES = {"nohup", "exec", "time", "caffeinate", "env", "command", "sudo", "nice"}
SCRIPT_EXTS = (".py", ".sh", ".bash", ".zsh")
PY_VALUE_FLAGS = {"-X", "-W", "-c"}
SEGMENTS = re.compile(r"&&|\|\||;|\n|\|")
TEMP = ("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/")


def store_path():
    v = settings.get().get("runs_store")
    return Path(os.path.expanduser(v)) if v else Path(os.path.dirname(str(core.CFG.index))) / "runs.jsonl"


def cursor_path(sp=None):
    sp = sp or store_path()
    return sp.with_name(sp.stem + ".cursor.json")


def tool_dirs():
    return [os.path.normpath(os.path.expanduser(d)) for d in settings.get()["tool_dirs"]]


def scripts_in(cmd, cwd, tdirs=()):
    """Absolute paths of the scripts one shell command runs, in order. `cd` moves the cwd for later segments."""
    out = []
    for seg in SEGMENTS.split(cmd):
        toks = routes._split(seg)
        while toks and ("=" in toks[0] and not toks[0].startswith(("-", "/", ".", "~")) or toks[0] in PREFIXES):
            toks = toks[1:]
        if toks[:1] == ["timeout"] and len(toks) > 2:
            toks = toks[2:]
        if not toks:
            continue
        if toks[0] == "cd" and len(toks) > 1:
            cwd = routes._resolve(toks[1], cwd)
            continue
        head, rest = os.path.basename(toks[0]), toks[1:]
        if head == "uv" and rest[:1] == ["run"]:          # uv's own flags take values: look for the program
            i = next((i for i, t in enumerate(rest[1:], 1) if PY.match(os.path.basename(t)) or t.endswith(SCRIPT_EXTS)),
                     None)
            if i is None:
                continue
            head, rest = ("python", rest[i:]) if rest[i].endswith(SCRIPT_EXTS) else (os.path.basename(rest[i]),
                                                                                     rest[i + 1:])
        cand = None
        if PY.match(head):
            skip = False
            for t in rest:
                if skip:
                    skip = False
                    continue
                if t in PY_VALUE_FLAGS or t == "-m":
                    break                                  # -c code or -m module: not a script file
                if t.startswith("-"):
                    continue
                cand = t
                break
        elif head in SHELLS:
            cand = next((t for t in rest if not t.startswith("-")), None)
        elif "/" in toks[0]:
            cand = toks[0]
        else:
            cand = next((os.path.join(d, toks[0]) for d in tdirs if os.path.isfile(os.path.join(d, toks[0]))), None)
        if not cand:
            continue
        p = routes._resolve(cand, cwd)
        in_tdir = any(p.startswith(d + os.sep) for d in tdirs)
        if "$" in p or p.startswith(TEMP) and not (core.root_of(p) or in_tdir):   # unexpanded variable; temp script
            continue
        if p.endswith(SCRIPT_EXTS) or in_tdir:
            out.append(p)
    return out


def read_transcript(path, tdirs):
    """Run events in one transcript (Bash tool calls only)."""
    project, session, sub = routes.where(path)
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            if '"Bash"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") != "assistant":
                continue
            for b in (d.get("message") or {}).get("content") or []:
                if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash"):
                    continue
                cmd = (b.get("input") or {}).get("command") or ""
                for k, s in enumerate(scripts_in(cmd, d.get("cwd"), tdirs)):
                    out.append({"ev": "run", "v": V, "id": f"{b.get('id')}:{k}", "script": routes.tilde(s),
                                "session": d.get("sessionId") or session, "ts": d.get("timestamp"),
                                "project": project, "subagent": sub})
    return out


def read_store(sp=None):
    sp = sp or store_path()
    out = []
    if not sp.exists():
        return out
    with open(sp, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("ev") == "run":
                out.append(e)
    return out


def learn(full=False, show=print):
    """Read transcripts changed since the last learn (all with full=True) and append new run events.
    Returns {"files": read, "runs": new}."""
    done = {"files": 0, "runs": 0}
    if not settings.get().get("capture_runs", True):
        show('runs: off ("cartographer": {"capture_runs": false}); nothing learned')
        return done
    sp = store_path()
    sp.parent.mkdir(parents=True, exist_ok=True)
    lock = routes._lock(sp)
    if lock is False:
        show("runs: another learn is running; nothing done")
        return done
    try:
        have = {e["id"] for e in read_store(sp)}
        try:
            cursor = json.loads(cursor_path(sp).read_text()).get("files", {})
        except (OSError, ValueError, AttributeError):
            cursor = {}
        projects, sessions, _ = routes._exclusions()
        tdirs = tool_dirs()
        new, seen = [], {}
        for p in routes.transcript_files():
            try:
                st = os.stat(p)
            except OSError:
                continue
            seen[p] = [st.st_size, st.st_mtime]
            project, session, _ = routes.where(p)
            if session in sessions or any(fnmatch.fnmatch(project, g) for g in projects):
                continue
            if not full and cursor.get(p) == seen[p]:
                continue
            try:
                evs = read_transcript(p, tdirs)
            except Exception as e:                     # one bad transcript must not stop the learn
                show(f"runs: skipped {p}: {e}")
                seen.pop(p, None)
                continue
            done["files"] += 1
            for e in evs:
                if e["id"] not in have:
                    have.add(e["id"])
                    new.append(e)
        if new:
            with open(sp, "a", encoding="utf-8") as fh:
                for e in new:
                    fh.write(json.dumps(e, ensure_ascii=False) + "\n")
        routes._atomic_write(cursor_path(sp), json.dumps({"files": {**cursor, **seen}}))
        done["runs"] = len(new)
        show(f"runs: read {done['files']} transcripts, {done['runs']} new script runs → {routes.tilde(str(sp))}")
        return done
    finally:
        if lock:
            lock.close()


def script_path(e):
    return os.path.normpath(routes.untilde(e["script"]))


def usage(events=None):
    """{absolute script path: {"runs", "sessions", "first_run", "last_run"}} from the store."""
    events = read_store() if events is None else events
    acc = collections.defaultdict(lambda: {"runs": 0, "sessions": set(), "first_run": None, "last_run": None})
    for e in events:
        a = acc[script_path(e)]
        a["runs"] += 1
        a["sessions"].add(e.get("session"))
        ts = e.get("ts")
        if ts:
            a["first_run"] = ts if a["first_run"] is None else min(a["first_run"], ts)
            a["last_run"] = ts if a["last_run"] is None else max(a["last_run"], ts)
    return {p: {**a, "sessions": len(a["sessions"])} for p, a in acc.items()}
