"""Routes V1: what each `sieve find` led to, learned from Claude Code transcripts, and a replay eval.

Capture only: nothing here changes what `find` shows. `learn` reads transcripts and appends events to an append-only
store (`routes.jsonl`, beside the usage log) and keeps its reading position in a sidecar (`routes.cursor.json`); `stats` counts them; `eval` replays them to test whether showing past
routes would beat both cold find and a plain popularity list. Reads files only: no model, no network.

Store events (one JSON object per line, all carry "v": 1):
  find    a `sieve find` call: session, wordings, the documents it showed (and where that list came from)
  open    the first open of an indexed document after that find, in the same turn, before the next find

The cursor, (size, mtime) per transcript at the end of a learn, is overwritten in the sidecar. Stores written before
0.4.2 carried it as "cursor" events (~140 KB each, one per learn); the first learn after that moves the latest one to
the sidecar and drops them from the store.
"""
import datetime, fnmatch, glob, hashlib, json, math, os, re, shlex, sqlite3, sys
from collections import Counter, defaultdict
from pathlib import Path

from . import calls as CALLS, core

V = 1
TRANSCRIPT_GLOBS = [
    "~/.claude/projects/*/*.jsonl",
    "~/.claude/projects/*/*/subagents/*.jsonl",
    "~/.gemini/antigravity/brain/*/.system_generated/logs/transcript_full.jsonl",
    "~/.gemini/antigravity-ide/brain/*/.system_generated/logs/transcript_full.jsonl",
    "~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript_full.jsonl",
]
_AG_USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
_AG_META = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>.*?"
    r"</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>",
    re.S,
)
# user records that hold text but are not the user asking something: hand-backs, notifications, injected context
NOT_TURNS = ("<task-notification>", "<system-reminder>", "Another Claude session sent a message", "<agent-message",
             "[Request interrupted", "<local-command", "<command-", "Caveat:")
# built-in markers identifying isolated eval-harness transcripts that must never enter live routes learning
_EVAL_HARNESS_RE = re.compile(
    r"(?:eval/\.cache/|/tmp/[A-Za-z0-9_.-]+-runners/|eval isolation:|--agent[\"']?\s+[\"']?eval-arm|\beval-arm\b)"
)
# names too common to count as a citation when the answer uses the bare file name
GENERIC = {"readme.md", "handoff.md", "plan.md", "index.md", "report.md", "notes.md", "memory.md", "spec.md",
           "summary.md", "todo.md", "changelog.md", "claude.md", "agents.md", "skill.md", "results.md", "status.md"}
SHOWN_RE = re.compile(r"^(~?/.+?)  \((\d{4}-\d{2}-\d{2}), \d+ section hits", re.M)   # cmd_find's header line
TRUNCATED = ("persisted-output", "Output too large")
VALUE_FLAGS = {"-n", "--in", "--since"}
OPENERS = re.compile(r"(?:\S*/)?(cat|sed|head|tail|less|bat|sieve\s+(?:show|tree|lineage|stale))\b(.*)", re.S)
SEGMENTS = re.compile(r"&&|\|\||;|\n")
USAGE_WINDOW = 120                       # seconds between a transcript's find call and its usage.jsonl row
SETTLE_S = 600                           # a transcript written to this recently may be a session still running
# `sieve wide --next RUN` prints documents to the host agent only at its result step
WIDE_HEAD = re.compile(r"^Wide cast: \d+ documents", re.M)
WIDE_LINE = re.compile(r"^  (~?/.+?)  \((?:\d{4}-\d{2}-\d{2}|\?)\)", re.M)
WIDE_ALSO = re.compile(r"^Also picked, already in find's top \d+: (.+)$", re.M)
BLOCK = 5                                # docs in a route or popularity block
GATE = {"eligible": 30, "hits": 10, "ratio": 2}
JACCARD_MIN = 0.3
STOP = set("a an and are as at be but by can do does for from has have how i in is it its me my no not of on or our "
           "so that the their them then there these this to was we were what when where which who why will with "
           "you your".split())


# ---------- paths and config ----------

def store_path():
    v = core.CFG.data.get("routes_store")
    return Path(os.path.expanduser(v)) if v else Path(core.CFG.index).parent / "routes.jsonl"


def cursor_path(sp=None):
    sp = sp or store_path()
    return sp.with_name(sp.stem + ".cursor.json")


def read_cursor(sp=None, events=None):
    """{"files": {transcript: [size, mtime]}, "ts": last write, "new_ts": last learn that stored events}.
    From the sidecar; for a store written before 0.4.2, from its latest cursor event."""
    cp = cursor_path(sp)
    try:
        d = json.loads(cp.read_text())
        if isinstance(d, dict) and isinstance(d.get("files"), dict):
            return d
    except (OSError, ValueError):
        pass
    events = read_store(sp) if events is None else events
    e = next((e for e in reversed(events) if e.get("ev") == "cursor"), None)
    return {"files": e["files"], "ts": e.get("ts"), "new_ts": e.get("ts")} if e else {"files": {}}


def _atomic_write(path, text):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _drop_legacy_cursors(sp):
    """Rewrite a pre-0.4.2 store without its cursor events (the sidecar holds the latest). Returns bytes saved."""
    if not sp.exists():
        return 0
    before = sp.stat().st_size
    keep = []
    with open(sp, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                keep.append(line)              # not ours to judge: keep it as it was
                continue
            if not (isinstance(e, dict) and e.get("ev") == "cursor"):
                keep.append(line)
    _atomic_write(sp, "".join(keep))
    return before - sp.stat().st_size


def transcript_files():
    globs = core.CFG.data.get("routes_transcripts") or TRANSCRIPT_GLOBS
    return sorted({os.path.realpath(p) for g in globs for p in glob.glob(os.path.expanduser(g))})


def is_antigravity_path(path):
    """True for Antigravity transcripts: .../<product>/brain/<session>/.system_generated/logs/transcript[_full].jsonl."""
    parts = Path(path).parts
    return len(parts) >= 5 and parts[-2] == "logs" and parts[-3] == ".system_generated" and parts[-5] == "brain"


def where(path):
    """(project folder name, session id, subagent?) from Claude Code's or Antigravity's layout."""
    p = Path(path)
    if is_antigravity_path(p):
        parts = p.parts
        product = parts[-6] if len(parts) >= 6 else "antigravity"
        return product, parts[-4], False
    if p.parent.name == "subagents":
        return p.parent.parent.parent.name, p.parent.parent.name, True
    return p.parent.name, p.stem, False


def tilde(p):
    return "~" + p[len(core.HOME):] if p == core.HOME or p.startswith(core.HOME + "/") else p


def untilde(p):
    return core.HOME + p[1:] if p == "~" or p.startswith("~/") else p


def utc(ts):
    """An aware datetime from a transcript timestamp (UTC, 'Z') or a usage.jsonl one (local, naive)."""
    if not ts:
        return None
    try:
        d = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.astimezone(datetime.timezone.utc) if d.tzinfo else d.astimezone().astimezone(datetime.timezone.utc)


def find_id(session, call_ts, wordings):
    return "f_" + hashlib.sha1("\0".join([session, call_ts, "\x1f".join(wordings)]).encode()).hexdigest()[:12]


# ---------- reading one transcript ----------

def _split(segment):
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def find_wordings(tokens):
    """Wordings of a `sieve find` in one shell segment's tokens, or None when the segment runs no find."""
    for i, t in enumerate(tokens[:-1]):
        if os.path.basename(t) == "sieve" and tokens[i + 1] == "find":
            out, skip = [], False
            for r in tokens[i + 2:]:
                if skip:
                    skip = False
                    continue
                if r in ("|", ">", "2>&1") or r.startswith(("|", ">", "2>")):
                    break
                if r.startswith("-"):
                    skip = r in VALUE_FLAGS
                    continue
                if r.startswith("[") or "/dev/" in r:
                    continue
                out.append(r)
            return out
    return None


def wide_run(tokens):
    """The RUN of a `sieve wide --next RUN` in one segment's tokens ("" when it can't be read, e.g. a shell
    variable), or None when the segment isn't one."""
    for i, t in enumerate(tokens[:-1]):
        if os.path.basename(t) == "sieve" and tokens[i + 1] == "wide":
            rest = tokens[i + 2:]
            if "--next" not in rest:
                return None                    # starting a run shows the host agent no documents
            k = rest.index("--next")
            run = rest[k + 1] if k + 1 < len(rest) else ""
            return "" if "$" in run or run.startswith(("|", ">")) else run
    return None


def _run_folder(run):
    from .wide import runs_dir
    p = Path(os.path.expanduser(run)) if run else None
    return (runs_dir() / run) if p and not p.is_absolute() else p


def run_wordings(run):
    """The find wordings a wide run was started with (its run.json), or [] when the run can't be read."""
    try:
        return list(json.loads((_run_folder(run) / "run.json").read_text()).get("wordings") or [])
    except (OSError, ValueError, TypeError):
        return []


def _doc_tokens(rest, exts):
    out = []
    for t in _split(rest):
        t = re.sub(r":\d+(?:-\d+)?$", "", t.strip("'\"`").rstrip(".,;)"))
        if t.lower().endswith(exts) and not t.startswith("-"):
            out.append(t)
    return out


def bash_steps(cmd, cwd, exts):
    """('find', wordings), ('wide', run) and ('open', path) steps of one shell command, in order. `cd` moves the
    cwd for the segments after it."""
    steps = []
    for seg in SEGMENTS.split(cmd):
        toks = _split(seg)
        if toks[:1] == ["cd"] and len(toks) > 1:
            cwd = os.path.join(cwd, os.path.expanduser(toks[1])) if cwd else toks[1]
            continue
        w = find_wordings(toks)
        if w is not None:
            steps.append(("find", w))
            continue
        run = wide_run(toks)
        if run is not None:
            steps.append(("wide", run))
            continue
        for part in seg.split("|"):
            m = OPENERS.match(part.strip())
            if m:
                steps += [("open", _resolve(t, cwd)) for t in _doc_tokens(m.group(2), exts)]
    return steps


def _resolve(p, cwd):
    p = untilde(p.replace("${HOME}", "~").replace("$HOME", "~"))
    if not os.path.isabs(p) and cwd:
        p = os.path.join(cwd, p)
    return os.path.normpath(p)


def _text_blocks(content):
    if isinstance(content, str):
        return [content]
    return [b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]


def _result_text(block):
    c = block.get("content")
    return c if isinstance(c, str) else "\n".join(_text_blocks(c))


def _named(doc, text):
    """The answer names this document: its last two path parts, or its basename when that isn't generic."""
    parts = doc.split("/")
    base = parts[-1].lower()
    return "/".join(parts[-2:]).lower() in text or (base not in GENERIC and base in text)


def ag_user_text(content):
    """User message text from an Antigravity USER_INPUT step, without open-editor metadata."""
    if not isinstance(content, str):
        return ""
    m = _AG_USER_REQ.search(content)
    if m:
        return m.group(1).strip()
    return _AG_META.sub("", content).strip()


def _mcp_steps(name, args, cwd):
    """Steps of a sieve call made through the MCP server, in either harness."""
    mcp = CALLS.sieve_tool(name)
    if mcp == "sieve_find":
        w = args.get("wordings") or args.get("queries") or []
        return [("find", [str(x) for x in w])] if isinstance(w, list) and w else []
    if mcp == "sieve_wide":
        run = args.get("next") or args.get("run") or ""
        return [("wide", str(run))] if run else []
    if mcp in ("sieve_show", "sieve_tree", "sieve_lineage", "sieve_stale"):
        p = args.get("file") or args.get("path") or ""
        return [("open", _resolve(str(p), cwd))] if p else []
    return []


def _ag_tool_steps(name, args, cwd, exts):
    name, args = CALLS.unwrap(name, args)
    if name in ("read_file", "view_file"):
        p = args.get("Path") or args.get("AbsolutePath") or args.get("path") or ""
        return [("open", _resolve(str(p), cwd))] if p else []
    if name == "run_command":
        return bash_steps(str(args.get("CommandLine") or args.get("command") or ""), cwd, exts)
    return _mcp_steps(name, args, cwd)


def read_transcript(path, docs, taint=None):
    """Find calls and opens in one transcript (Claude Code or Antigravity). `docs` maps indexed path -> (sha, mtime).
    Returns (finds, tainted): each find a dict with its opens; tainted when `taint` or built-in `_EVAL_HARNESS_RE`
    matches a user message or a tool call's input (the caller then drops the whole session)."""
    project, session, sub = where(path)
    ag_path = is_antigravity_path(path)
    tr_label = f"{project}/{session}/{Path(path).name}" if ag_path else "/".join(Path(path).parts[-4 if sub else -2:])
    exts = tuple(e.lower() for e in core.CFG.data["doc_exts"])
    finds, turn, tainted, turns = [], None, False, 0
    pending = {}                           # Claude tool_use id -> finds/wides waiting for tool_result
    pending_ag = []                        # Antigravity FIFO: one list per tool_call waiting for GENERIC result

    def is_tainted(text):
        return bool((taint and taint.search(text)) or _EVAL_HARNESS_RE.search(text))

    def close():
        if not turn:
            return
        said = turn["answer"].lower()
        for f in turn["finds"]:
            for o in f["opens"]:
                o["cited"] = _named(o["doc"], said)
        finds.extend(turn["finds"])

    def start_turn(ts, text):
        nonlocal turn, turns, tainted
        if is_tainted(text):
            tainted = True
        close()
        turns += 1
        turn = {"ts": ts, "user": text.lower(), "answer": "", "finds": [], "cur": None, "n": turns}

    def apply_steps(steps, ts, slot):
        for kind, val in steps:
            if kind == "find":
                f = {"session": session, "turn_ts": turn["ts"], "call_ts": ts, "wordings": val, "subagent": sub,
                     "transcript": tr_label, "opens": [], "wide": [], "_seen": set(), "_turn": turn["n"]}
                turn["finds"].append(f)
                turn["cur"] = f
                slot.append(f)
                continue
            f = turn["cur"]
            if kind == "wide":                 # widens what the turn's find showed
                if not f:                      # no find this turn: the run anchors its own record
                    f = {"session": session, "turn_ts": turn["ts"], "call_ts": ts, "wordings": run_wordings(val),
                         "subagent": sub, "transcript": tr_label,
                         "opens": [], "wide": [], "_seen": set(), "_turn": turn["n"], "anchor": "wide"}
                    turn["finds"].append(f)
                    turn["cur"] = f
                w = {"run": val, "ts": ts}
                f["wide"].append(w)
                slot.append(w)
                continue
            if not f or val not in docs or val in f["_seen"]:
                continue
            f["_seen"].add(val)
            if os.path.basename(val).lower() in turn["user"]:      # the user pointed at it: not a route
                continue
            sha, mtime = docs[val]
            when = utc(ts)
            stamp = sha if when and mtime <= when.timestamp() else None   # changed since it was read
            f["opens"].append({"doc": tilde(val), "sha": stamp, "open_ts": ts, "after_wide": len(f["wide"])})

    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            t = d.get("type")
            if t == "USER_INPUT":
                if d.get("source") and d.get("source") != "USER_EXPLICIT":
                    continue
                pending_ag.clear()
                text = ag_user_text(d.get("content") or "")
                if not text or text.lstrip().startswith(NOT_TURNS):
                    continue
                start_turn(d.get("created_at") or "", text)
                continue
            if t == "PLANNER_RESPONSE":
                if turn is None:
                    continue
                pending_ag.clear()
                if isinstance(d.get("content"), str) and d["content"]:
                    turn["answer"] += "\n" + d["content"]
                ts, cwd = d.get("created_at") or "", d.get("cwd") or ""
                for tc in d.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        pending_ag.append([])
                        continue
                    args = tc.get("args") if isinstance(tc.get("args"), dict) else (
                        tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {})
                    if is_tainted(json.dumps(args)):
                        tainted = True
                    slot = []
                    apply_steps(_ag_tool_steps(tc.get("name") or "", args, cwd, exts), ts, slot)
                    pending_ag.append(slot)
                continue
            if t == "GENERIC":
                if d.get("source") in (None, "MODEL") and pending_ag:
                    slot = pending_ag.pop(0)
                    out_text = d.get("content") if isinstance(d.get("content"), str) else ""
                    for f in slot:
                        f["_result"] = out_text
                continue
            if t not in ("user", "assistant"):
                continue
            content = (d.get("message") or {}).get("content")
            if t == "user":
                blocks = content if isinstance(content, list) else []
                results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
                for b in results:
                    for f in pending.pop(b.get("tool_use_id"), []):
                        f["_result"] = _result_text(b)
                if results or d.get("isMeta") or d.get("isCompactSummary"):
                    continue
                text = "\n".join(x for x in _text_blocks(content) if x.strip() and not x.lstrip().startswith(NOT_TURNS))
                if not text.strip():
                    continue
                start_turn(d.get("timestamp") or "", text)
                continue
            if turn is None or not isinstance(content, list):
                continue
            ts, cwd = d.get("timestamp") or "", d.get("cwd") or ""
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    turn["answer"] += "\n" + b.get("text", "")
                    continue
                if b.get("type") != "tool_use":
                    continue
                inp = b.get("input") or {}
                if is_tainted(json.dumps(inp)):
                    tainted = True
                name = b.get("name")
                if name == "Read":
                    steps = [("open", _resolve(inp.get("file_path") or "", cwd))]
                elif name == "Bash":
                    steps = bash_steps(inp.get("command") or "", cwd, exts)
                else:
                    steps = _mcp_steps(*CALLS.unwrap(name, inp), cwd)
                    if not steps:
                        continue
                apply_steps(steps, ts, pending.setdefault(b.get("id"), []))
    close()
    return finds, tainted


# ---------- the shown list ----------

def load_usage():
    """usage.jsonl find rows with their returned paths: {(session, wordings): [(utc time, [~paths])]}."""
    from . import usage
    p = usage.log_path()
    rows = defaultdict(list)
    if not p or not p.exists():
        return rows
    for line in p.read_text(errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("cmd") != "find" or "returned" not in r or not r.get("queries"):
            continue
        when = utc(r.get("ts"))
        if when:
            rows[(r.get("session"), tuple(r["queries"]))].append([when, [x[0] for x in r["returned"]], False])
    return rows


def shown_for(f, usage_rows):
    """(shown ~paths, source) for one find: the usage.jsonl row first, else the transcript's tool result."""
    when = utc(f["call_ts"])
    best = None
    for row in usage_rows.get((f["session"], tuple(f["wordings"])), []):
        gap = abs((row[0] - when).total_seconds()) if when else None
        if gap is not None and gap <= USAGE_WINDOW and not row[2] and (best is None or gap < best[0]):
            best = (gap, row)
    if best:
        best[1][2] = True                  # one row per call
        return best[1][1], "usage"
    out = f.get("_result")
    if out is None or any(x in out for x in TRUNCATED):
        return [], "none"
    # several finds in one command share one result; each gets the whole list (a doc either showed counts as
    # shown, so the eval's targets stay conservative)
    return [m.group(1) for m in SHOWN_RE.finditer(out)], "transcript"


def wide_shown(w):
    """(shown ~paths, source) for one `sieve wide --next` call, or None when that call was not the result step.
    The transcript text is what the agent saw; the run's result.json stands in when that text was cut."""
    out = w.get("_result")
    if out is None:
        return None
    cut = any(x in out for x in TRUNCATED)
    if WIDE_HEAD.search(out) and not cut:
        docs = [m.group(1) for m in WIDE_LINE.finditer(out)]
        for m in WIDE_ALSO.finditer(out):
            docs += [x.strip() for x in m.group(1).split(", ")]
        return list(dict.fromkeys(docs)), "transcript"
    if not cut:
        return None                            # a packet step: the documents went to the subagent, not the agent
    run = _run_folder(w["run"])
    try:
        rec = json.loads((run / "result.json").read_text()) if run else None
    except (OSError, ValueError):
        rec = None
    done, when = utc((rec or {}).get("finished")), utc(w["ts"])
    if rec and done and when and abs((done - when).total_seconds()) <= USAGE_WINDOW:
        return list(dict.fromkeys(rec.get("shelf", []) + [x[0] for x in rec.get("forward", [])])), "result.json"
    return ([], "none") if WIDE_HEAD.search(out) or run is None else None


def attribute(fs):
    """Give each open to the find that showed it. Opens are first collected under the turn's latest find; when that
    find did not show the document but an earlier find of the same turn did (its own list or its wide cast), the open
    moves to the most recent such find. Needs each find's "_shown", "_src" and "_waves"; sets each open's "_by"."""
    turns = defaultdict(list)
    for f in fs:
        turns[f.get("_turn")].append(f)
    for group in turns.values():
        moved = [[] for _ in group]
        for i, owner in enumerate(group):
            for o in owner["opens"]:
                doc, to, by = untilde(o["doc"]), i, None
                for j in range(i, -1, -1):
                    cand = group[j]
                    aw = o["after_wide"] if j == i else len(cand["wide"])   # an earlier find's casts were all done
                    b = shown_by(doc, {untilde(x) for x in cand["_shown"]}, cand["_src"],
                                 [x for x in cand["_waves"][:aw] if x])
                    if j == i:
                        by = b
                    if b in ("find", "wide"):
                        to, by = j, b
                        if j != i:
                            o = {**o, "after_wide": aw}
                        break
                moved[to].append({**o, "_by": by})
        for f, opens in zip(group, moved):
            seen, f["opens"] = set(), []
            for o in sorted(opens, key=lambda o: o["open_ts"]):
                if o["doc"] not in seen:                          # opened under two finds, both now this one's
                    seen.add(o["doc"])
                    f["opens"].append(o)


# ---------- the store ----------

def shown_by(doc, find_shown, find_src, waves):
    """Who showed an opened document before it was opened: "find", "wide", "" (neither), or "?" (unknown: a
    shown list that couldn't be recovered)."""
    if doc in find_shown:
        return "find"
    if any(doc in {untilde(x) for x in docs} for docs, src in waves if src != "none"):
        return "wide"
    if find_src == "none" or any(src == "none" for _, src in waves):
        return "?"
    return ""


def read_store(path=None):
    p = path or store_path()
    events = []
    if not p.exists():
        return events
    with open(p, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("v") == V:
                events.append(e)
    return events


def _exclusions():
    ex = core.CFG.data.get("routes_exclude") or {}
    rx = ex.get("text_re")
    return ex.get("projects") or [], set(ex.get("sessions") or []), re.compile(rx) if rx else None


def _lock(sp):
    """An exclusive lock beside the store (two sessions ending at once both learn). None where locks aren't
    available; False when another learn holds it."""
    try:
        import fcntl
    except ImportError:
        return None
    fh = open(str(sp) + ".lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return False


def learn(full=False, show=print, conn=None, ended=(), settle_s=SETTLE_S):
    """Read transcripts changed since the last learn (all with full=True) and append new events.
    A transcript written in the last `settle_s` seconds may belong to a running session, whose last turn is still
    open: it waits for a later learn, unless its session is in `ended` (a Stop or SessionEnd hook passes its own).
    Returns {"files": read, "finds": new, "opens": new}."""
    done = {"files": 0, "finds": 0, "opens": 0}
    if not core.CFG.data.get("routes", True):
        show('routes: off ("routes": false in the config); nothing learned')
        return done
    if not core.CFG.data.get("usage_log_queries", True):
        show('routes: off because "usage_log_queries" is false (routes store wordings); nothing learned')
        return done
    sp = store_path()
    sp.parent.mkdir(parents=True, exist_ok=True)
    lock = _lock(sp)
    if lock is False:
        show("routes: another learn is running; nothing done (the next one catches up)")
        return done
    try:
        return _learn(full, show, conn, set(ended), settle_s, done, sp)
    finally:
        if lock:
            lock.close()


def _learn(full, show, conn, ended, settle_s, done, sp):
    events = read_store(sp)
    have_f = {e["id"] for e in events if e.get("ev") == "find"}
    have_o = {(e["find"], e["doc"]) for e in events if e.get("ev") == "open"}
    cur = read_cursor(sp, events)
    cursor = cur["files"]
    legacy = any(e.get("ev") == "cursor" for e in events)
    files = transcript_files()
    live = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
    projects, sessions, taint = _exclusions()
    stat = {}
    for p in files:
        try:
            st = os.stat(p)
            stat[p] = [st.st_size, st.st_mtime]
        except OSError:
            continue
    todo, skipped, now = [], 0, datetime.datetime.now().timestamp()
    for p in stat:
        project, session, _ = where(p)
        running = session not in ended and (session == live or now - stat[p][1] < settle_s)
        if running or session in sessions or any(fnmatch.fnmatch(project, g) for g in projects):
            skipped += 1
            continue
        if full or cursor.get(p) != stat[p]:
            todo.append(p)
    # taint is per session: a match in any of the session's transcripts drops all of them
    by_session = defaultdict(list)
    for p in stat:
        by_session[where(p)[1]].append(p)
    c = conn or core.connect()[0]
    docs = {p: (sha, mt) for p, sha, mt in c.execute("select path, sha, mtime from docs")}
    usage_rows = load_usage()
    read, failed, tainted = {}, set(), set()
    for s in sorted({where(p)[1] for p in todo}):
        for p in sorted(by_session[s]):
            if p not in todo and not taint:
                continue
            try:
                fs, bad = read_transcript(p, docs, taint)
            except Exception as e:                       # one bad transcript must not stop the learn
                show(f"routes: skipped {p}: {e}")
                failed.add(p)
                continue
            if bad:
                tainted.add(s)
            if p in todo:
                read[p] = fs
    new = []
    for p, fs in read.items():
        done["files"] += 1
        if where(p)[1] in tainted:
            continue
        for f in fs:
            # a wide-anchored record showed nothing of its own: everything it showed came from its casts
            f["_shown"], f["_src"] = ([], "anchor") if f.get("anchor") else shown_for(f, usage_rows)
            f["_waves"] = [wide_shown(w) for w in f["wide"]]  # None for wide calls that showed no documents
        attribute(fs)
        for f in fs:
            fid = find_id(f["session"], f["call_ts"], f["wordings"])
            shown, src, waves = f["_shown"], f["_src"], f["_waves"]
            if fid not in have_f:
                have_f.add(fid)
                done["finds"] += 1
                new.append({"ev": "find", "v": V, "id": fid, "session": f["session"], "turn_ts": f.get("turn_ts"),
                            "call_ts": f["call_ts"], "wordings": f["wordings"], "shown": shown, "shown_src": src,
                            "wide": [{"shown": x[0], "src": x[1], "ts": w["ts"]} for w, x in zip(f["wide"], waves) if x],
                            "subagent": f["subagent"], "transcript": f["transcript"],
                            **({"anchor": f["anchor"]} if f.get("anchor") else {})})
            for o in f["opens"]:
                if (fid, o["doc"]) in have_o:
                    continue
                have_o.add((fid, o["doc"]))
                done["opens"] += 1
                by = o["_by"]
                new.append({"ev": "open", "v": V, "find": fid, "doc": o["doc"], "sha": o["sha"],
                            "in_shown": None if by == "?" else bool(by), "shown_by": by if by != "?" else None,
                            "cited": o["cited"], "open_ts": o["open_ts"]})
    files_out = dict(cursor)
    for p in todo:
        if p not in failed:
            files_out[p] = stat[p]
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    if new:                            # events first, cursor second: a crash between re-reads, and ids dedupe
        with open(sp, "a") as fh:
            for e in new:
                fh.write(json.dumps(e) + "\n")
    if new or files_out != cursor or legacy:
        _atomic_write(cursor_path(sp), json.dumps({"v": V, "files": files_out, "ts": now_iso,
                                                   "new_ts": now_iso if new else cur.get("new_ts")}))
    if legacy:
        saved = _drop_legacy_cursors(sp)
        show(f"routes: moved the cursor to {cursor_path(sp)}; store {saved // 1024} KB smaller")
    show(f"routes: read {done['files']} transcripts ({len(stat) - len(todo) - skipped} unchanged, {skipped} excluded"
         f" or still running"
         f"{f', {len(tainted)} sessions excluded by text_re' if tainted else ''}"
         f"{f', {len(failed)} failed' if failed else ''}); new: {done['finds']} finds, {done['opens']} opens → {sp}")
    return done


def hook_learn(stdin=None, show=print):
    """`sieve routes learn --hook`, run by a Claude Code or Antigravity Stop / SessionEnd hook. The hook's JSON
    (stdin) names the session whose turn or session just ended: its last turn is complete, so it is learned now rather
    than after the settle window.
    Never raises: a failing hook must not disturb the host agent."""
    try:
        src = stdin or sys.stdin
        raw = "" if src.isatty() else src.read()
        payload = json.loads(raw) if raw.strip() else {}
        sid = payload.get("session_id") or payload.get("conversationId")
        learn(show=show, conn=core.connect()[0], ended=[sid] if sid else [])
    except (Exception, SystemExit) as e:
        show(f"routes: hook learn failed ({e}); the next learn catches up")


# ---------- fold, stats, eval ----------

def fold(events=None):
    """{find id: find event + "opens": [open events]}; first write wins."""
    events = read_store() if events is None else events
    finds = {}
    for e in events:
        if e.get("ev") == "find" and e["id"] not in finds:
            finds[e["id"]] = {**e, "opens": []}
    seen = set()
    for e in events:
        if e.get("ev") == "open" and e.get("find") in finds and (e["find"], e["doc"]) not in seen:
            seen.add((e["find"], e["doc"]))
            finds[e["find"]]["opens"].append(e)
    return finds


def _terms(wordings):
    return {w for q in wordings for w in re.findall(r"[\w']+", q.lower()) if w not in STOP}


def _fts_query(q):
    primary, fallback, _ = core.parse_query(q)
    return fallback or primary or None


def gate_line(eligible, hits, pop):
    if eligible >= GATE["eligible"] and hits >= GATE["hits"] and hits >= GATE["ratio"] * pop:
        return "GATE MET"
    ratio = f"{hits / pop:.1f}" if pop else ("∞" if hits else "–")
    return f"gate not met (eligible {eligible}/{GATE['eligible']}, hits {hits}/{GATE['hits']}, ratio {ratio})"


def replay(finds):
    """Per-find rows and per-matcher totals. M2 (fts-idf) is the gate variant; M1 and M3 are information.
    Wide-anchored records (a wide run with no find in its turn) are left out: the gate counts finds."""
    finds = {i: f for i, f in finds.items() if not f.get("anchor")}
    when = {i: utc(f.get("call_ts")) for i, f in finds.items()}
    order = sorted((f for i, f in finds.items() if when[i]), key=lambda f: (when[f["id"]], f["id"]))
    db = sqlite3.connect(":memory:")
    db.execute("create virtual table e using fts5(w, tokenize='porter unicode61')")
    rows, earlier, k = [], [], 0
    matchers = ("fts", "fts-idf", "overlap")
    tot = {m: Counter() for m in matchers}
    for f in order:
        t = when[f["id"]]
        while k < len(order) and when[order[k]["id"]] < t:
            g = order[k]
            db.execute("insert into e(rowid, w) values(?, ?)", (k + 1, " ".join(g["wordings"])))
            earlier.append(g)
            k += 1
        if f.get("shown_src") == "none":
            continue
        other = [(i, g) for i, g in enumerate(earlier) if g["session"] != f["session"]]
        shown = set(f.get("shown") or []) | {d for w in f.get("wide") or [] for d in w["shown"]}
        targets = {o["doc"] for o in f["opens"] if o.get("in_shown") is False}
        sessions_of = defaultdict(set)                  # doc -> earlier other sessions that opened it
        for _, g in other:
            for o in g["opens"]:
                sessions_of[o["doc"]].add(g["session"])
        S = len({g["session"] for _, g in other})
        pop = [d for d, _ in sorted(sessions_of.items(), key=lambda kv: (-len(kv[1]), kv[0])) if d not in shown][:BLOCK]
        ok = {i for i, _ in other}
        fused = Counter()                               # earlier find index -> RRF over F's wordings
        for q in f["wordings"]:
            fq = _fts_query(q)
            if not fq:
                continue
            try:
                hits = [r - 1 for (r,) in db.execute("select rowid from e where e match ? order by bm25(e)", (fq,))]
            except sqlite3.OperationalError:
                continue
            for r, i in enumerate([i for i in hits if i in ok], 1):
                fused[i] += 1 / (core.RRF_K + r)
        m1 = Counter()
        for i, s in fused.items():
            for o in earlier[i]["opens"]:
                m1[o["doc"]] += s
        m2 = Counter({d: s * math.log(1 + S / len(sessions_of[d])) for d, s in m1.items()})
        mine = _terms(f["wordings"])
        m3 = Counter()
        for _, g in other:
            theirs = _terms(g["wordings"])
            j = len(mine & theirs) / len(mine | theirs) if mine | theirs else 0
            if j >= JACCARD_MIN:
                for o in g["opens"]:
                    m3[o["doc"]] += j
        row = {"id": f["id"], "session": f["session"], "call_ts": f["call_ts"], "wordings": f["wordings"],
               "targets": sorted(targets), "popularity": pop, "matchers": {}}
        for m, sc in zip(matchers, (m1, m2, m3)):
            block = [d for d, _ in sorted(sc.items(), key=lambda kv: (-kv[1], kv[0])) if d not in shown][:BLOCK]
            eligible = bool(targets) and bool(block)
            rh, ph = len(targets & set(block)), len(targets & set(pop))
            row["matchers"][m] = {"eligible": eligible, "block": block, "route_hits": rh, "pop_hits": ph}
            if eligible:
                tot[m].update({"eligible": 1, "targets": len(targets), "route_hits": rh, "pop_hits": ph,
                               "slots": len(block), "hit_finds": int(rh > 0)})
        rows.append(row)
    return rows, tot


def eval_(json_out=None, show=print):
    finds = fold()
    rows, tot = replay(finds)
    scored = len(rows)
    show(f"routes eval: {len(finds)} finds stored, {scored} with a known shown list, "
         f"{sum(bool(r['targets']) for r in rows)} with ≥1 opened-not-shown target")
    show(f"  {'matcher':10s} {'eligible':>8s} {'targets':>8s} {'route':>6s} {'pop':>5s} {'slots':>6s} {'hit finds':>9s}")
    for m in ("fts", "fts-idf", "overlap"):
        t = tot[m]
        show(f"  {m + (' *' if m == 'fts-idf' else ''):10s} {t['eligible']:8d} {t['targets']:8d} {t['route_hits']:6d} "
             f"{t['pop_hits']:5d} {t['slots']:6d} {t['hit_finds']:9d}")
    g = tot["fts-idf"]
    show(f"  * gate variant: {gate_line(g['eligible'], g['route_hits'], g['pop_hits'])}")
    if json_out:
        Path(json_out).expanduser().write_text(json.dumps(rows, indent=1))
        show(f"  per-find rows → {json_out}")
    return tot


def misses(days=14, show=print):
    """Candidate misses: documents an agent opened after a find that didn't show them (nor a wide cast after it).
    Some were reached another way on purpose (a memory pointer, a path the user gave); the rest are misses worth
    logging with `sieve miss`."""
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    rows = []
    for f in fold().values():
        t = utc(f.get("call_ts"))
        if not t or t < since:
            continue
        opened = [o for o in f["opens"] if o.get("in_shown") is False]
        if opened:
            rows.append((t, f, opened))
    if not rows:
        show(f"routes: no opened-but-not-shown documents in the last {days} days (run `sieve routes learn` first?)")
        return
    n = sum(len(o) for _, _, o in rows)
    show(f"{n} documents opened after a find that didn't show them, in {len(rows)} finds (last {days} days), newest first:")
    for t, f, opened in sorted(rows, key=lambda r: r[0], reverse=True):
        what = "wide run, no find in its turn; its wordings" if f.get("anchor") else "find"
        show(f"\n{t.strftime('%Y-%m-%d %H:%M')} UTC  session {f['session']}\n  {what}: " + "; ".join(f["wordings"])[:140])
        for o in opened:
            show(f"  {o['doc']}{'  (cited in the answer)' if o.get('cited') else ''}")
    show("\nThe ones the answer needed: log with  sieve miss \"QUESTION\" --doc PATH --why \"...\" --session SESSION")
    return rows


_ROUTE_CACHE = {}  # (store_path, mtime) -> (finds_list, sessions_of, db_rows)


def _show_enabled():
    val = core.CFG.data.get("routes_show")
    if val is not None:
        return bool(val)
    return os.path.normpath(str(core.CFG.path)) == os.path.normpath(str(core.CONFIG_PATH))


def _doc_eff_ts(ap, conn=None):
    """Effective timestamp for a candidate route doc: doc_meta.doc_date, else docs.mtime, else os.stat."""
    if conn is not None:
        try:
            row = conn.execute(
                "select d.mtime, m.doc_date from docs d left join doc_meta m on m.doc=d.id where d.path=?",
                (ap,),
            ).fetchone()
            if row:
                mt, dd = row
                return float(dd) if dd else float(mt)
        except sqlite3.Error:
            pass
    try:
        return os.stat(ap).st_mtime
    except OSError:
        return 0.0


def block(wordings, shown_paths, n=BLOCK, min_finds=30, within=None, since_ts=None, since=None, conn=None):
    """Separate `PAST ROUTES` block for `sieve find`, using the gate-winning `fts-idf` matcher.

    Never mutates or merges into `find`'s main ranking. Returns `(lines, picked_abs_paths)`.
    """
    if not _show_enabled() or not wordings:
        return [], []
    sp = store_path()
    if not sp.is_file():
        return [], []
    try:
        st = os.stat(sp)
    except OSError:
        return [], []
    ck = (str(sp), st.st_mtime)
    if ck not in _ROUTE_CACHE:
        _ROUTE_CACHE.clear()
        finds = [f for f in fold(read_store(sp)).values() if not f.get("anchor") and f.get("opens")]
        sessions_of = defaultdict(set)
        for f in finds:
            for o in f["opens"]:
                sessions_of[o["doc"]].add(f["session"])
        _ROUTE_CACHE[ck] = (finds, sessions_of)
    finds, sessions_of = _ROUTE_CACHE[ck]
    if len(finds) < min_finds:
        return [], []

    eff_since_ts = None
    if since_ts is not None:
        eff_since_ts = float(since_ts)
    elif since:
        try:
            d_obj = datetime.date.fromisoformat(str(since)[:10])
            eff_since_ts = datetime.datetime.combine(d_obj, datetime.time()).timestamp()
        except ValueError:
            eff_since_ts = None
    within_low = str(within).lower() if within else ""

    live = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
    other = [(i, f) for i, f in enumerate(finds) if not live or f["session"] != live]
    if not other:
        return [], []
    db = sqlite3.connect(":memory:")
    db.execute("create virtual table e using fts5(w, tokenize='porter unicode61')")
    db.executemany("insert into e(rowid, w) values(?, ?)", [(i + 1, " ".join(f["wordings"])) for i, f in other])
    ok = {i for i, _ in other}
    fused = Counter()
    for q in wordings:
        fq = _fts_query(q)
        if not fq:
            continue
        try:
            hits = [r - 1 for (r,) in db.execute("select rowid from e where e match ? order by bm25(e)", (fq,))]
        except sqlite3.OperationalError:
            continue
        for r, i in enumerate([i for i in hits if i in ok], 1):
            fused[i] += 1.0 / (core.RRF_K + r)
    db.close()
    if not fused:
        return [], []

    shown_norm = {os.path.normpath(untilde(p)) for p in (shown_paths or ())}
    total_s = max(1, len({f["session"] for _, f in other}))
    m1 = Counter()
    similar_cnt = Counter()
    for i, s in fused.items():
        for o in finds[i]["opens"]:
            d = o["doc"]
            m1[d] += s
            similar_cnt[d] += 1
    m2 = {d: s * math.log(1 + total_s / max(1, len(sessions_of[d]))) for d, s in m1.items()}
    picked, abs_out = [], []
    for d, _ in sorted(m2.items(), key=lambda kv: (-kv[1], kv[0])):
        ap = os.path.normpath(untilde(d))
        if ap in shown_norm or not os.path.exists(ap):
            continue
        if within_low and within_low not in ap.lower():
            continue
        if eff_since_ts is not None and _doc_eff_ts(ap, conn=conn) < eff_since_ts:
            continue
        picked.append((d, similar_cnt[d]))
        abs_out.append(ap)
        if len(picked) >= n:
            break
    if not picked:
        return [], []
    lines = [f"PAST ROUTES (similar past finds opened these, not in top {len(shown_paths or ())} above):"]
    for d, cnt in picked:
        lines.append(f"  {d}  (opened after {cnt} similar find{'s' if cnt != 1 else ''})")
    return lines, abs_out


def stats(show=print):
    p = store_path()
    events = read_store()
    if not events:
        show(f"routes: no store yet ({p}); run `sieve routes learn`")
        return
    finds = fold(events)
    opens = [o for f in finds.values() for o in f["opens"]]
    states = Counter(("shown by wide" if o.get("shown_by") == "wide" else "shown") if o.get("in_shown") else "not shown" if o.get("in_shown") is False else "unknown"
                     for o in opens)
    days = sorted(f["call_ts"][:10] for f in finds.values() if f.get("call_ts"))
    cur = read_cursor(p, events)
    _, tot = replay(finds)
    show(f"routes store {p} ({p.stat().st_size / 1024:.0f} KB)")
    show(f"  finds: {len(finds)} · with ≥1 open: {sum(bool(f['opens']) for f in finds.values())}"
         f" · widened by a wide cast: {sum(bool(f.get('wide')) and not f.get('anchor') for f in finds.values())}"
         f" · wide runs with no find in their turn: {sum(bool(f.get('anchor')) for f in finds.values())}"
         f" · shown list unknown: {sum(f.get('shown_src') == 'none' for f in finds.values())}")
    show(f"  opens: {len(opens)} (shown {states['shown']} · shown by wide {states['shown by wide']} · not shown {states['not shown']} · unknown "
         f"{states['unknown']}) · cited in the answer: "
         f"{(sum(bool(o.get('cited')) for o in opens) / len(opens) * 100) if opens else 0:.0f} %")
    show(f"  sessions: {len({f['session'] for f in finds.values()})}"
         f"{f' · {days[0]} to {days[-1]}' if days else ''}")
    show(f"  last learn: {cur.get('ts') or 'never'} · last new finds or opens: {cur.get('new_ts') or 'never'}"
         f" · eval-ready: {tot['fts-idf']['eligible']}/{GATE['eligible']}")
