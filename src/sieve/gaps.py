"""`sieve gaps`: what matched the question but was never read, and whether summaries carry what was found.

Rigor checks for an agent that has already searched in its own way. No model, no network; meant to run in
seconds. Two checks per matching section:

  coverage   ranked sections matching the wordings, marked seen / glimpsed / unseen from what the agent
             actually read (a transcript, or --seen paths and line ranges)
  summaries  whether summary documents carry the section's numbers: `carried` (a summary line holds one of
             its distinctive numbers next to its name or a shared word), `other numbers` (a summary names it
             but with none of its numbers: possibly stale), or `in no summary`

Retrieval only: string matching over files. A hit is a pointer for the agent to open, not a verdict.
"""
import collections, datetime, fnmatch, glob, json, os, re, shlex, sqlite3, time
from pathlib import Path

from . import calls as CALLS, core, office

MIN_LINE = 25                          # shorter lines are too generic to prove a section was read
SUMMARY_NAMES = r"^(README|INDEX|SUMMARY|HANDOFF|STATUS|OVERVIEW|MEMORY|NOTES|CHANGELOG|CLAUDE)\b"
NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w])")
DATEISH = re.compile(r"^(19|20)\d\d$")
STOP = set("""about above after again against among because before being below between could doesn
during every first found from having higher into itself lower might model models more most other paragraph
paragraphs rather score scores section should since their there these those through under until using where
which while within without would human humans writing written prose""".split())


# ---------- what the agent saw ----------

_PREFIX = re.compile(r"^\s*(?:\S+?:)?\d+(?:[\t→]|[:\-](?=\S|\s))\s?")    # cat -n / Read / grep -n prefixes


def _norm(s):
    return " ".join(s.split())


_AG_HEADER = re.compile(r"^(?:Created At:|Completed At:|Showing lines \d+-\d+ of \d+|Command exited with code |Command output:)")


def seen_from_transcript(path):
    """Every line of tool output in a Claude Code or Antigravity transcript (.jsonl), normalised, as one set.
    Tool-call inputs are not counted: asking for a file is not reading it."""
    p = Path(path)
    if p.name == "transcript.jsonl":
        full = p.with_name("transcript_full.jsonl")
        if full.is_file():
            p = full
    out = set()
    with open(p, encoding="utf-8", errors="replace") as fh:
        rows = fh.readlines()
    for raw in rows:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if d.get("type") == "GENERIC" and d.get("source") in (None, "MODEL") and isinstance(d.get("content"), str):
            for line in d["content"].splitlines():
                if _AG_HEADER.match(line):
                    continue
                n = _norm(_PREFIX.sub("", line, count=1))
                if len(n) >= MIN_LINE:
                    out.add(n)
            continue
        msg = d.get("message") or {}
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            c = block.get("content")
            texts = [c] if isinstance(c, str) else [x.get("text", "") for x in c or [] if isinstance(x, dict)]
            for t in texts:
                for line in t.splitlines():
                    n = _norm(_PREFIX.sub("", line, count=1))
                    if len(n) >= MIN_LINE:
                        out.add(n)
    return out


TAIL_BYTES = 1 << 20        # the running call was written moments ago: it sits near the end of its transcript
FOLDER_HOURS = 24          # without a session id, transcripts touched this recently are candidates


def _projects_dir():
    return Path.home() / ".claude" / "projects"


def _ag_brain_dirs():
    base = Path.home() / ".gemini"
    return [base / prod / "brain" for prod in ("antigravity", "antigravity-ide", "antigravity-cli")]


def _session_files(main):
    """A session's own transcript and its subagents' (Claude Code keeps those in <session>/subagents/)."""
    main = Path(main)
    return [main] + sorted(main.with_suffix("").joinpath("subagents").rglob("*.jsonl"))


def _running_calls(path):
    """Tool calls, as (name, input), that a Claude Code transcript records with no result yet: the calls running
    now. Claude Code writes a tool_use record before it runs the tool, so a running `sieve gaps` finds its own call,
    made in the shell or through the MCP server."""
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - TAIL_BYTES))
            data = fh.read()
    except OSError:
        return []
    if b"gaps" not in data:
        return []
    running, done = {}, set()
    for raw in data.decode("utf-8", "replace").splitlines():
        if '"tool_' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue                                      # incl. a line cut by the tail
        msg = d.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and d.get("type") == "assistant":
                running[b.get("id")] = (b.get("name") or "", b.get("input"))
            elif b.get("type") == "tool_result":
                done.add(b.get("tool_use_id"))
    return [call for i, call in running.items() if i not in done]


def _ag_running_calls(path):
    """Tool calls of the trailing Antigravity PLANNER_RESPONSE that still have pending GENERIC results."""
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - TAIL_BYTES))
            data = fh.read()
    except OSError:
        return []
    if b"gaps" not in data:
        return []
    last_calls, n_generic = None, 0
    for raw in data.decode("utf-8", "replace").splitlines():
        if '"PLANNER_RESPONSE"' not in raw and '"GENERIC"' not in raw and '"USER_INPUT"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        t = d.get("type")
        if t == "PLANNER_RESPONSE":
            tcs = d.get("tool_calls") or []
            last_calls = [(tc.get("name") or "", tc.get("args") if isinstance(tc.get("args"), dict) else (
                tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}))
                          for tc in tcs if isinstance(tc, dict)]
            n_generic = 0
        elif t == "GENERIC" and d.get("source") in (None, "MODEL"):
            n_generic += 1
        elif t == "USER_INPUT":
            last_calls, n_generic = None, 0
    if not last_calls or len(last_calls) <= n_generic:
        return []
    return last_calls


def _gaps_queries_from_argv(argv):
    """The wordings of a `gaps` call built by the MCP server, which puts them before any option."""
    out = []
    for tok in argv[1:]:
        if tok.startswith("-"):
            break
        out.append(tok)
    return out


def _call_matches(name, args, argv):
    """Is this recorded tool call (Claude Code or Antigravity) the `sieve gaps` run with these arguments?"""
    name, args = CALLS.unwrap(name, args)
    if CALLS.sieve_tool(name) == "sieve_gaps":
        w = args.get("wordings") or args.get("queries") or []
        return isinstance(w, list) and [str(x) for x in w] == _gaps_queries_from_argv(argv)
    cmd = args.get("CommandLine") or args.get("command")
    return isinstance(cmd, str) and runs_this(cmd, argv)


def _tokens(text):
    lex = shlex.shlex(text, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    return list(lex)


def runs_this(cmd, argv):
    """Does this shell command run `sieve gaps` with exactly these arguments (argv from `gaps` on)?"""
    want = list(argv)
    n = len(want)
    for text in [cmd] + cmd.splitlines():                 # a heredoc or stray quote can spoil the whole command
        try:
            toks = _tokens(text)
        except ValueError:
            continue
        for i in range(1, len(toks) - n + 1):
            if os.path.basename(toks[i - 1]) != "sieve":
                continue
            if all(t == w or os.path.expanduser(os.path.expandvars(t)) == w for t, w in zip(toks[i:i + n], want)) \
                    and _ends(toks, i + n):
                return True
    return False


_OPS = set("();<>|&")


def _ends(toks, j):
    """Does the command end at token j (end of text, a shell operator, or a redirection like `2>&1`)?"""
    if j >= len(toks):
        return True
    t = toks[j]
    return set(t) <= _OPS or (t.isdigit() and j + 1 < len(toks) and toks[j + 1][:1] in "<>")


def _ag_candidates(cutoff):
    ag_sid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
    out = []
    for brain in _ag_brain_dirs():
        if not brain.is_dir():
            continue
        if ag_sid and re.fullmatch(r"[\w-]{8,80}", ag_sid):
            p = brain / ag_sid / ".system_generated" / "logs" / "transcript_full.jsonl"
            if p.is_file():
                out.append(p)
        else:
            for p in brain.glob("*/.system_generated/logs/transcript_full.jsonl"):
                try:
                    if p.stat().st_mtime >= cutoff:
                        out.append(p)
                except OSError:
                    continue
    return out


def auto_transcript(argv, cwd=None, tries=3):
    """The transcript of the agent running this command, or (None, reason). Candidates are the session's own
    transcript and its subagents' (by CLAUDE_CODE_SESSION_ID, which a subagent inherits from its parent), else
    every transcript for this working folder touched in the last day, plus recent Antigravity transcripts. The one
    chosen must record this very `sieve gaps` call (same arguments) as running; with none, or more than one,
    nothing is confirmed."""
    if "gaps" not in argv:
        return None, "no `gaps` command in the arguments"
    argv = argv[argv.index("gaps"):]
    projects = _projects_dir()
    cutoff = time.time() - FOLDER_HOURS * 3600
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    mains = glob.glob(str(projects / "*" / f"{sid}.jsonl")) if sid and re.fullmatch(r"[\w-]{8,80}", sid) else []
    cwd = os.path.realpath(cwd or os.getcwd())
    cc_cands = [p for m in mains for p in _session_files(m)]
    where = f"session {sid} and its {len(cc_cands) - len(mains)} subagent transcripts" if mains else ""
    # An MCP server outlives the session it was started in (after /clear its session id is an old one), so the
    # folder's recent transcripts are candidates too. The match on this very running call still decides.
    folder = projects / re.sub(r"[^A-Za-z0-9]", "-", cwd)
    if (not mains or os.environ.get("SIEVE_MCP")) and folder.is_dir():
        near = [p for m in folder.glob("*.jsonl") for p in _session_files(m)
                if p.exists() and p.stat().st_mtime >= cutoff and p not in cc_cands]
        cc_cands += near
        near_txt = f"{len(near)} transcripts for {cwd} touched in the last {FOLDER_HOURS} h"
        where = f"{where} and {near_txt}" if where else near_txt
    ag_cands = _ag_candidates(cutoff)
    if not cc_cands and not ag_cands:
        return None, f"no Claude Code transcripts for {cwd}"
    if not where:
        where = f"{len(ag_cands)} Antigravity transcripts touched in the last {FOLDER_HOURS} h"
    elif ag_cands:
        where = f"{where} and {len(ag_cands)} Antigravity transcripts"
    for k in range(tries):
        hits = [str(p) for p in cc_cands if any(_call_matches(n, a, argv) for n, a in _running_calls(p))]
        hits += [str(p) for p in ag_cands if any(_call_matches(n, a, argv) for n, a in _ag_running_calls(p))]
        if len(hits) == 1:
            return hits[0], ""
        if len(hits) > 1:
            return None, f"{len(hits)} transcripts are running this same call ({', '.join(map(os.path.basename, hits))})"
        if k + 1 < tries:
            time.sleep(0.3)                                # in case the call's record is still being written
    return None, f"none of {where} records this `sieve gaps` call as running"


def parse_seen_args(items):
    """--seen PATH (whole file) or PATH:A-B (lines A..B) → {path: [(a, b)]}."""
    ranges = collections.defaultdict(list)
    for it in items or []:
        m = re.match(r"^(.*?)(?::(\d+)(?:-(\d+))?)?$", it)
        p = os.path.abspath(os.path.expanduser(m.group(1)))
        a = int(m.group(2)) if m.group(2) else 1
        b = int(m.group(3)) if m.group(3) else (a if m.group(2) else 10 ** 9)
        ranges[p].append((a, b))
    return ranges


# ---------- sections ----------

def rank_sections(c, queries, within="", since=None):
    """Sections fused across wordings by reciprocal rank (like `find`, one level down)."""
    since_ts = datetime.datetime.combine(datetime.date.fromisoformat(since), datetime.time()).timestamp() \
        if since else 0
    score, hits = collections.Counter(), collections.defaultdict(list)
    sql = ("select s.id from fts join secs s on s.id=fts.rowid join docs d on d.id=s.doc "
           "where fts match ? and d.path like ? and d.mtime>=? "
           f"order by bm25(fts,{','.join(map(str, core.BM25_W))}), d.path, s.line "
           f"limit {core.SECTION_CAP}")
    for qi, q in enumerate(queries):
        primary, fallback, _ = core.parse_query(q)
        if not primary:
            continue
        rows = []
        try:
            rows = c.execute(sql, (primary, f"%{within}%", float(since_ts))).fetchall()
        except sqlite3.OperationalError:
            safe = fallback or core._flat_query(q, all_terms=False)
            if safe:
                try:
                    rows = c.execute(sql, (safe, f"%{within}%", float(since_ts))).fetchall()
                except sqlite3.OperationalError:
                    continue
        if not rows and fallback:
            try:
                rows = c.execute(sql, (fallback, f"%{within}%", float(since_ts))).fetchall()
            except sqlite3.OperationalError:
                continue
        for r, (sid,) in enumerate(rows, 1):
            score[sid] += 1 / (core.RRF_K + r)
            hits[sid].append(qi)
    return score, hits


def section_rows(c, sids):
    """id → (path, title, crumb, start line, end line, number in doc, body)."""
    out = {}
    if not sids:
        return out
    docs = collections.defaultdict(list)
    q = ",".join("?" * len(sids))
    for sid, doc in c.execute(f"select id, doc from secs where id in ({q})", list(sids)):
        docs[doc].append(sid)
    for doc, want in docs.items():
        path = c.execute("select path from docs where id=?", (doc,)).fetchone()[0]
        allsecs = c.execute("select id, title, crumb, line from secs where doc=? order by id", (doc,)).fetchall()
        n_lines = None
        for k, (sid, title, crumb, line) in enumerate(allsecs):
            if sid not in want:
                continue
            nxt = next((l2 for _, _, _, l2 in allsecs[k + 1:] if l2 > line), None)
            if nxt is None:
                if n_lines is None:
                    n_lines = len(file_lines(path)) or line
                nxt = n_lines + 1
            body = c.execute("select body from fts where rowid=?", (sid,)).fetchone()
            out[sid] = (path, title, crumb, line, nxt - 1, k + 1, body[0] if body else "")
    return out


_FILE_LINES = {}


def file_lines(path):
    if path not in _FILE_LINES:
        try:
            if Path(path).suffix.lower() in office.BINARY_DOC_EXTS:
                text, _, _ = office.read_document(path, ocr_cmd=core.CFG.data.get("pdf_ocr_cmd"))
                _FILE_LINES[path] = text.splitlines()
            else:
                _FILE_LINES[path] = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            _FILE_LINES[path] = []
    return _FILE_LINES[path]


def coverage(path, a, b, seen_text, seen_ranges):
    """Share of a section's distinctive lines (long, unique in the file) that the agent saw."""
    lines = file_lines(path)
    if not lines:
        return 0.0
    if path in seen_ranges:
        got = {n for lo, hi in seen_ranges[path] for n in range(max(lo, a), min(hi, b) + 1)}
        if got:
            return len(got) / max(1, b - a + 1)
    counts = collections.Counter(_norm(x) for x in lines)
    mine = [_norm(x) for x in lines[a - 1:b]]
    distinct = [x for x in mine if len(x) >= MIN_LINE and counts[x] == 1]
    if not distinct:
        return 0.0
    return sum(1 for x in distinct if x in seen_text) / len(distinct)


# ---------- summaries ----------

def summary_paths(c):
    """Indexed documents that are summaries: user globs (config `summary_globs`) or summary-like names."""
    globs = [os.path.expanduser(g) for g in core.CFG.data.get("summary_globs", [])]
    name_re = re.compile(core.CFG.data.get("summary_names_re", SUMMARY_NAMES), re.I)
    out = []
    for (p,) in c.execute("select path from docs"):
        # configured globs win; summary-like file names are the fallback for a config that names none
        if (any(fnmatch.fnmatch(p, g) for g in globs) if globs else name_re.match(os.path.basename(p))):
            out.append(p)
    return out


_TEXT = {}


def file_text(path):
    if path not in _TEXT:
        _TEXT[path] = "\n".join(file_lines(path))
    return _TEXT[path]


def distinctive_numbers(text):
    out = set()
    for t in NUM.findall(text):
        u = t.replace(",", "")
        if DATEISH.match(u):
            continue
        digits = u.replace(".", "").lstrip("0")
        if ("." in u and len(digits) >= 2) or len(u) >= 3:
            out.add(t)
    return out


def name_keys(title):
    """How a summary would name this section: a backticked id in the title, else the title itself."""
    ids = re.findall(r"`([^`]{3,80})`", title)
    plain = re.sub(r"\s*\(`[^`]+`\)\s*$", "", title).strip()
    keys = set(ids)
    if len(plain) >= 8:
        keys.add(plain)
    return keys


def title_words(title):
    return {w.lower()[:5] for w in re.findall(r"[A-Za-z][A-Za-z-]{4,}", title) if w.lower() not in STOP}


def summary_status(title, body, own_path, summaries):
    """carried / other numbers / in no summary, with up to 3 pointers each."""
    nums = distinctive_numbers(body)
    keys = name_keys(title)
    words = title_words(title)
    num_re = re.compile(r"(?<![\w.])(?:" + "|".join(sorted(map(re.escape, nums), key=len, reverse=True)) + r")(?![\w])") \
        if nums else None
    key_re = re.compile("|".join(re.escape(k) for k in sorted(keys, key=len, reverse=True)), re.I) if keys else None
    carried, named = [], []
    for sp in summaries:
        if sp == own_path:
            continue
        txt = file_text(sp)
        if not ((key_re and key_re.search(txt)) or (num_re and num_re.search(txt))):
            continue                                  # one C-speed pass rules out most files
        for i, line in enumerate(file_lines(sp), 1):
            has_key = bool(key_re and key_re.search(line))
            got = set(num_re.findall(line)) if num_re else set()
            if got:
                low = line.lower()
                shared = any(re.search(r"\b" + re.escape(w), low) for w in words)
                # its name with one of its numbers, or two of its numbers beside a word of its title
                if has_key or (shared and len(got) >= 2):
                    carried.append(f"{sp}:{i}")
                    continue
            if has_key and not got:
                named.append(f"{sp}:{i}")
    if carried:
        return "carried", carried[:3], len(nums)
    if named:
        return "other numbers", named[:3], len(nums)
    return "in no summary", [], len(nums)


# ---------- command ----------

def gaps(c, queries, seen_text=(), seen_ranges=None, n=25, within="", since=None, pool=60, data=False,
         max_per_doc=6):
    t0 = time.time()
    seen_ranges = seen_ranges or {}
    score, hits = rank_sections(c, queries, within, since)
    ranked = [sid for sid, _ in score.most_common(pool * 8)]
    rows = section_rows(c, ranked)
    if not data:      # records (JSON/YAML/TXT) match prose wordings by accident; leave them to `find`
        ranked = [s for s in ranked if s in rows and core.kind_of(rows[s][0]) == "doc"]
    top, per_doc = [], collections.Counter()
    for sid in ranked:
        if sid not in rows:
            continue
        p = rows[sid][0]
        if max_per_doc and per_doc[p] >= max_per_doc:
            continue
        per_doc[p] += 1
        top.append(sid)
        if len(top) >= pool:
            break
    summaries = summary_paths(c)
    out = []
    for r, sid in enumerate(top, 1):
        if sid not in rows:
            continue
        path, title, crumb, a, b, num, body = rows[sid]
        cov = coverage(path, a, b, seen_text, seen_ranges)
        state = "seen" if cov >= 0.3 else "glimpsed" if cov > 0 else "unseen"
        status, where, n_nums = summary_status(title, body, path, summaries)
        out.append({"rank": r, "path": path, "line": a, "end": b, "section": num, "title": title,
                    "crumb": crumb, "wordings": sorted(set(hits[sid])), "coverage": round(cov, 2), "state": state,
                    "numbers": n_nums, "summary": status, "summary_where": where,
                    "is_summary": path in set(summaries)})
    # depth: documents the agent opened (some section read) but mostly didn't read, with their matching unread
    # sections in rank order. This is the "opened the registry, read 5 % of it" case.
    by_doc = collections.defaultdict(list)
    for r, sid in enumerate(ranked, 1):
        if sid in rows:
            by_doc[rows[sid][0]].append((r, sid))
    opened = []
    for path, lst in by_doc.items():
        if len(lst) < 3:
            continue
        cov = [(r, sid, coverage(rows[sid][0], rows[sid][3], rows[sid][4], seen_text, seen_ranges)) for r, sid in lst]
        read_n = sum(1 for _, _, cv in cov if cv >= 0.3)
        if not read_n:
            continue
        unread = [(r, sid) for r, sid, cv in cov if cv < 0.3]
        if not unread:
            continue
        unread_rows = [{"rank": r, "line": rows[sid][3], "section": rows[sid][5], "title": rows[sid][1],
                        "numbers": len(distinctive_numbers(rows[sid][6]))} for r, sid in unread]
        n_unread_nums = sum(1 for u in unread_rows if u["numbers"])
        if read_n / len(lst) > 0.65 and n_unread_nums < 2:
            continue
        opened.append({"path": path, "matching_sections": len(lst), "read": read_n,
                       "unread": unread_rows})
    opened.sort(key=lambda d: -len(d["unread"]))
    return {"wordings": list(queries), "sections_matched": len(score), "pool": len(out),
            "seconds": round(time.time() - t0, 2), "summaries_checked": len(summaries), "sections": out,
            "opened_docs": opened}


def render(res, n=25, show=print):
    secs = res["sections"]
    st = collections.Counter(s["state"] for s in secs)
    show(f"gaps · {len(res['wordings'])} wordings · {res['sections_matched']} sections matched · top {res['pool']} "
         f"checked: {st['seen']} seen, {st['glimpsed']} glimpsed, {st['unseen']} unseen · "
         f"{res['summaries_checked']} summary docs · {res['seconds']}s")

    def line(s):
        # the summary check means something only for sections that carry results (2+ distinctive numbers)
        if s["numbers"] >= 2:
            flag = {"carried": "", "other numbers": " ⚑ summary has OTHER numbers",
                    "in no summary": " ⚑ in no summary"}[s["summary"]]
            tail = f" → {s['summary_where'][0].replace(core.HOME, '~')}" if s["summary_where"] else ""
        else:
            flag = tail = ""
        kind = " [summary]" if s["is_summary"] else ""
        return (f"  {core.short(s['path'])}:{s['line']} #{s['section']}  {s['title'][:80]}{kind}\n"
                f"      rank {s['rank']} · wordings {','.join(str(w + 1) for w in s['wordings'])} · "
                f"{s['numbers']} numbers · read {int(100 * s['coverage'])}%{flag}{tail}")

    for d in res.get("opened_docs", [])[:5]:
        with_nums = [u for u in d["unread"] if u["numbers"]]
        if with_nums:
            show(f"\nOPENED BUT MOSTLY UNREAD: {core.short(d['path'])} · {d['read']} of {d['matching_sections']} matching "
                 f"sections read. Unread, by match (with numbers):")
            for u in with_nums[:n]:
                show(f"  :{u['line']} #{u['section']}  {u['title'][:90]}  ({u['numbers']} numbers)")
        elif d["matching_sections"] and d["read"] / d["matching_sections"] <= 0.5 and d["unread"]:
            show(f"\nOPENED BUT MOSTLY UNREAD: {core.short(d['path'])} · {d['read']} of {d['matching_sections']} matching "
                 f"sections read. Top unread sections:")
            for u in d["unread"][:3]:
                show(f"  :{u['line']} #{u['section']}  {u['title'][:90]}")
    unseen = [s for s in secs if s["state"] != "seen" and not s["is_summary"]]
    show(f"\nNOT READ, ranked ({len(unseen)}; open the ones with numbers that bear on the question):")
    for s in unseen[:n]:
        show(line(s))
    flagged = [s for s in secs if s["state"] == "seen" and s["summary"] != "carried" and s["numbers"] >= 2
               and not s["is_summary"]]
    if flagged:
        show(f"\nREAD, but summaries don't carry its numbers ({len(flagged)}; say so in the answer, or check the summary):")
        for s in flagged[:n]:
            show(line(s))
    show("\nPointers only: a match is a place to look, not a finding. `sieve show FILE '#N'` opens a section.")
