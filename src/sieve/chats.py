"""Dual-schema chat transcript search, context viewer, and pre-LLM secret redactor (`sieve chats`).

Reads Claude Code and Antigravity JSONL transcripts directly with zero persistent disk cache:
reuses `routes.py` discovery/exclusions and `core.parse_query()` grouped lexical probes inside
an in-memory SQLite FTS5 table. Every snippet, preview, and turn passes through `redact_text()`
before leaving this module.
"""
from __future__ import annotations

import datetime
import fnmatch
import glob
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Iterator, Optional, Sequence

from . import core, routes, scan as SC

_MAX_LINE_BYTES = 2_000_000
_ATOM_RE = re.compile(r"[A-Za-z0-9_]{3,}")
_RARE_IDENT_RE = re.compile(r"`([^`\s]{2,})`|\b([A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+)\b")
_STRIP_TAGS_RE = re.compile(
    r"<(system-reminder|pasted_content|command-[a-z-]+|local-command-[a-z-]+|ide_[a-z_]+)[^>]*>.*?</\1[^>]*>",
    re.S | re.I,
)
_PUSHBACK_RE = re.compile(
    r"(?:^\s*(?:no\b[,.!—-]?|nope\b|wrong\b|incorrect\b|actually\b|wait\b[,.!]?|hold on\b|scratch that\b|"
    r"never\s*mind\b|cancel\b|stop\b))"
    r"|\b(?:that'?s not (?:right|true|correct|what (?:i|we) (?:asked|said|meant|decided))|"
    r"that'?s (?:wrong|incorrect)|instead\b|let'?s not\b|don'?t do\b|do not do\b|override\b|"
    r"change of plan|no,? (?:let'?s|we should|use|do|keep|skip))\b",
    re.I,
)

# ---------- always-on pre-LLM secret redaction ----------

_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_API_KEY_RES = (
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{20,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{20,}"),
    re.compile(r"\bpypi-[A-Za-z0-9_-]{20,}"),
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_AUTH_HDR_RE = re.compile(r"(?i)(\bAuthorization\s*:\s*(?:Bearer|Basic|Token)\s+)[^\s\"'`<>]+")
_URL_CREDS_RE = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@")
_ENV_SECRET_RE = re.compile(
    r"""(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PRIVATE_KEY)\s*[=:]\s*["']?)([^\s"'`,;]{8,})(["']?)"""
)
_PLACEHOLDER_RE = re.compile(
    r"^(?:<[^>]+>|\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*|your[_-].*|example.*|changeme.*|dummy.*|"
    r"placeholder.*|redacted.*|replace[_-].*|none|null|true|false|xxx+|\.\.\.)$",
    re.I,
)
_TAG_PAT_RE = re.compile(r"\[REDACTED:[A-Z_]+\]")


def _sensitive_rules():
    spec = core.CFG.data.get("sensitive_terms") or {}
    if not isinstance(spec, dict) or not (spec.get("tokens") or spec.get("patterns")):
        return [], set()
    return SC.rules_from_spec(spec)


def redact_text(
    text: str,
    extra_rules=None,
    extra_allow=None,
) -> tuple[str, int]:
    """Scrub secrets and collapse $HOME without echoing matched secret substrings."""
    if not text:
        return "", 0
    out = text
    count = 0

    def _sub(rx: re.Pattern[str], repl: str) -> None:
        nonlocal out, count
        out, n = rx.subn(repl, out)
        count += n

    _sub(_PEM_RE, "[REDACTED:PRIVATE_KEY]")
    for rx in _API_KEY_RES:
        _sub(rx, "[REDACTED:API_KEY]")
    _sub(_JWT_RE, "[REDACTED:JWT]")
    _sub(_AUTH_HDR_RE, r"\1[REDACTED:AUTH_HEADER]")
    _sub(_URL_CREDS_RE, r"\1[REDACTED:URL_CREDS]@")

    def _env_repl(m: re.Match[str]) -> str:
        nonlocal count
        val = m.group(2)
        if _TAG_PAT_RE.fullmatch(val) or _PLACEHOLDER_RE.match(val):
            return m.group(0)
        count += 1
        return f"{m.group(1)}[REDACTED:ENV_SECRET]{m.group(3)}"

    out = _ENV_SECRET_RE.sub(_env_repl, out)

    rules, allow = _sensitive_rules()
    if extra_rules:
        rules = list(rules) + list(extra_rules)
    if extra_allow:
        allow = set(allow) | {str(a).lower() for a in extra_allow if a}
    if rules:
        hits = SC.scan_text(out, rules, allow)
        if hits:
            allowed_lower = {a.lower() for a in allow}
            for rule in rules:
                for tok in rule.tokens:
                    if tok and tok.lower() not in allowed_lower:
                        rx = re.compile(re.escape(tok), re.I)
                        out, n = rx.subn("[REDACTED:CUSTOM]", out)
                        count += n
                if rule.pattern is not None:
                    rx = re.compile(rule.pattern) if isinstance(rule.pattern, str) else rule.pattern
                    out, n = rx.subn("[REDACTED:CUSTOM]", out)
                    count += n

    if core.HOME and core.HOME in out:
        out = out.replace(core.HOME + "/", "~/")
    return out, count


# ---------- discovery & exclusions ----------

def _merged_exclusions():
    r_proj, r_sess, r_rx = routes._exclusions()
    cx = core.CFG.data.get("chats_exclude") or {}
    c_proj = list(cx.get("projects") or []) if isinstance(cx, dict) else []
    c_sess = set(cx.get("sessions") or []) if isinstance(cx, dict) else set()
    c_rx_raw = cx.get("text_re") if isinstance(cx, dict) else None
    taint_res = [rx for rx in (r_rx, re.compile(c_rx_raw) if c_rx_raw else None) if rx is not None]
    return list(dict.fromkeys(list(r_proj) + c_proj)), set(r_sess) | c_sess, taint_res


def _active_sessions() -> set[str]:
    out = set()
    for env_k in ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID"):
        val = os.environ.get(env_k)
        if val:
            out.add(val.strip())
    return out


def _harness_of(path: str) -> str:
    return "antigravity" if routes.is_antigravity_path(path) else "claude"


def discover_transcripts(
    source: str = "all",
    include_subagents: bool = False,
    include_current: bool = False,
    extra_paths: Optional[Sequence[str]] = None,
) -> tuple[list[str], list[re.Pattern[str]]]:
    """Return (candidate_paths, taint_regexes) respecting exclusions and harness filters."""
    projects, sessions, taint_res = _merged_exclusions()
    active = set() if include_current else _active_sessions()

    if extra_paths is not None:
        raw_paths = sorted({os.path.realpath(os.path.expanduser(str(p))) for p in extra_paths if os.path.isfile(os.path.expanduser(str(p)))})
    else:
        globs = (
            core.CFG.data.get("chats_transcripts")
            or core.CFG.data.get("routes_transcripts")
            or list(routes.TRANSCRIPT_GLOBS)
        )
        found: set[str] = set()
        for g in globs:
            for p in glob.glob(os.path.expanduser(str(g))):
                if os.path.isfile(p):
                    found.add(os.path.realpath(p))
        # Antigravity fallback: include transcript.jsonl only when transcript_full.jsonl is absent in that session dir
        ag_full_dirs = {
            os.path.dirname(p) for p in found
            if routes.is_antigravity_path(p) and os.path.basename(p) == "transcript_full.jsonl"
        }
        for g in globs:
            if "transcript_full.jsonl" not in str(g):
                continue
            alt_g = str(g).replace("transcript_full.jsonl", "transcript.jsonl")
            for p in glob.glob(os.path.expanduser(alt_g)):
                rp = os.path.realpath(p)
                if os.path.isfile(rp) and os.path.dirname(rp) not in ag_full_dirs:
                    found.add(rp)
        raw_paths = sorted(found)

    out: list[str] = []
    for p in raw_paths:
        harness = _harness_of(p)
        if source != "all" and harness != source:
            continue
        proj, sess, is_sub = routes.where(p)
        if is_sub and not include_subagents:
            continue
        if sess in sessions or sess in active:
            continue
        if any(fnmatch.fnmatch(proj, pat) for pat in projects):
            continue
        out.append(p)
    return out, taint_res


# ---------- dual-schema clean turn extraction ----------

def _clean_text(text: str, role: str) -> str:
    cleaned = _STRIP_TAGS_RE.sub(" ", text or "").strip()
    if not cleaned:
        return ""
    if role == "user" and any(cleaned.startswith(pref) for pref in routes.NOT_TURNS):
        return ""
    return cleaned


def _extract_turn(d: dict, is_ag: bool, include_tools: bool) -> Optional[dict]:
    ts = str(d.get("timestamp") or d.get("created_at") or "")
    cwd = str(d.get("cwd") or "")
    t = d.get("type")

    if is_ag or t in ("USER_INPUT", "PLANNER_RESPONSE"):
        if t == "USER_INPUT":
            src = d.get("source")
            if src is not None and src != "USER_EXPLICIT":
                return None
            raw = d.get("content")
            if not isinstance(raw, str):
                return None
            txt = _clean_text(routes.ag_user_text(raw), "user")
            if not txt:
                return None
            return {"role": "user", "ts": ts, "cwd": cwd, "text": txt}
        if t == "PLANNER_RESPONSE":
            raw = d.get("content")
            parts: list[str] = []
            if isinstance(raw, str) and raw.strip():
                parts.append(raw)
            if include_tools and isinstance(d.get("tool_calls"), list):
                for tc in d["tool_calls"]:
                    if isinstance(tc, dict):
                        parts.append(f"[tool:{tc.get('name') or tc.get('toolName') or '?'}]")
            txt = _clean_text("\n".join(parts), "assistant")
            if not txt:
                return None
            return {"role": "assistant", "ts": ts, "cwd": cwd, "text": txt}
        return None

    # Claude Code JSONL schema
    msg = d.get("message")
    if not isinstance(msg, dict):
        return None
    c = msg.get("content")

    if t == "user":
        if d.get("isMeta") or d.get("isCompactSummary") or d.get("toolUseResult"):
            return None
        if isinstance(c, str):
            parts = [c]
        elif isinstance(c, list):
            parts = []
            for b in c:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    parts.append(str(b.get("text") or ""))
                elif include_tools and b.get("type") == "tool_result":
                    rc = b.get("content")
                    if isinstance(rc, str):
                        parts.append(f"[tool_result] {rc[:400]}")
        else:
            return None
        txt = _clean_text("\n".join(p for p in parts if p), "user")
        if not txt:
            return None
        return {"role": "user", "ts": ts, "cwd": cwd, "text": txt}

    if t == "assistant":
        if isinstance(c, str):
            parts = [c]
        elif isinstance(c, list):
            parts = []
            for b in c:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    parts.append(str(b.get("text") or ""))
                elif include_tools and b.get("type") == "tool_use":
                    parts.append(f"[tool:{b.get('name') or '?'}]")
        else:
            return None
        txt = _clean_text("\n".join(p for p in parts if p), "assistant")
        if not txt:
            return None
        return {"role": "assistant", "ts": ts, "cwd": cwd, "text": txt}

    return None


def iter_turns(path: str, include_tools: bool = False) -> Iterator[dict]:
    """Yield clean normalized turns with 1-based JSONL line numbers."""
    is_ag = routes.is_antigravity_path(path)
    try:
        with open(path, "rb") as fh:
            for line_no, raw in enumerate(fh, 1):
                if len(raw) > _MAX_LINE_BYTES:
                    continue
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                turn = _extract_turn(d, is_ag, include_tools=include_tools)
                if turn is not None:
                    turn["line"] = line_no
                    yield turn
    except OSError:
        return


def _load_session_turns(
    path: str,
    taint_res: Sequence[re.Pattern[str]],
    include_tools: bool = False,
) -> Optional[list[dict]]:
    """Return clean turns for one file, or None when session is tainted by an exclusion regex."""
    turns: list[dict] = []
    for turn in iter_turns(path, include_tools=include_tools):
        if taint_res and any(rx.search(turn["text"]) for rx in taint_res):
            return None
        turns.append(turn)
    return turns


# ---------- filters, scoring & formatting ----------

def _date_bounds(since: Optional[str], until: Optional[str]) -> tuple[Optional[float], Optional[float]]:
    lo = hi = None
    if since:
        d = datetime.date.fromisoformat(str(since)[:10])
        lo = datetime.datetime.combine(d, datetime.time.min).timestamp()
    if until:
        d = datetime.date.fromisoformat(str(until)[:10])
        hi = datetime.datetime.combine(d, datetime.time.max).timestamp()
    return lo, hi


def _file_in_range(path: str, lo: Optional[float], hi: Optional[float]) -> bool:
    if lo is None and hi is None:
        return True
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return False
    if lo is not None and mt < lo:
        return False
    if hi is not None and mt > hi:
        return False
    return True


def _raw_contains_all(raw_low: bytes, needles: Sequence[bytes]) -> bool:
    return all(nd in raw_low for nd in needles)


def _query_atoms(probes: Sequence[str], entities: Sequence[str]) -> list[bytes]:
    atoms: set[str] = set()
    for s in list(probes) + list(entities):
        for tok in _ATOM_RE.findall(str(s).lower()):
            if tok not in core.STOP:
                atoms.add(tok[:4] if len(tok) > 6 else tok)
    return [a.encode("utf-8", errors="ignore") for a in sorted(atoms)]


def _entity_terms(probes: Sequence[str], explicit: Sequence[str]) -> list[str]:
    out: dict[str, str] = {}
    for e in explicit or ():
        s = str(e).strip()
        if s:
            out[s.lower()] = s
    for q in probes or ():
        for m in _RARE_IDENT_RE.finditer(str(q)):
            tok = (m.group(1) or m.group(2) or "").strip()
            if len(tok) >= 3 and tok.lower() not in core.STOP:
                out.setdefault(tok.lower(), tok)
    return list(out.values())


def _is_pushback(text: str) -> bool:
    return bool(_PUSHBACK_RE.search(text or ""))


def _turn_date(turn: dict, fallback_path: str) -> str:
    ts = str(turn.get("ts") or "")
    if len(ts) >= 10 and ts[4:5] == "-":
        return ts[:10]
    try:
        return datetime.date.fromtimestamp(os.path.getmtime(fallback_path)).isoformat()
    except OSError:
        return "?"


def _snippet(text: str, terms: Sequence[str], width: int = 240) -> str:
    flat = " ".join(text.split())
    if len(flat) <= width:
        return flat
    low = flat.lower()
    idx = -1
    for t in terms:
        pos = low.find(t.lower())
        if pos != -1 and (idx == -1 or pos < idx):
            idx = pos
    if idx == -1:
        return flat[: width - 1] + "…"
    start = max(0, idx - width // 3)
    end = min(len(flat), start + width)
    piece = flat[start:end]
    return ("…" if start > 0 else "") + piece + ("…" if end < len(flat) else "")


def _fts_ids(db: sqlite3.Connection, probe: str) -> list[int]:
    primary, fallback, _ = core.parse_query(probe)
    for q in (primary, fallback):
        if not q:
            continue
        try:
            rows = [r[0] for r in db.execute("select rowid from turns where turns match ? order by bm25(turns)", (q,))]
            if rows:
                return rows
        except sqlite3.OperationalError:
            continue
    return []


# ---------- public commands ----------

def list_sessions(
    *,
    project: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    touched: Sequence[str] = (),
    source: str = "all",
    include_subagents: bool = False,
    include_current: bool = False,
    n: int = 20,
    as_json: bool = False,
    paths: Optional[Sequence[str]] = None,
) -> dict:
    cands, taint_res = discover_transcripts(
        source=source, include_subagents=include_subagents, include_current=include_current, extra_paths=paths
    )
    lo, hi = _date_bounds(since, until)
    proj_low = str(project).lower() if project else ""
    touch_bytes = [str(t).lower().encode("utf-8", errors="ignore") for t in touched if t]

    rows: list[dict] = []
    total_redacted = 0
    for p in cands:
        if not _file_in_range(p, lo, hi):
            continue
        proj, sess, _ = routes.where(p)
        if proj_low and proj_low not in proj.lower():
            continue
        if touch_bytes:
            try:
                raw_low = Path(p).read_bytes().lower()
            except OSError:
                continue
            if not _raw_contains_all(raw_low, touch_bytes):
                continue
        turns = _load_session_turns(p, taint_res, include_tools=False)
        if not turns:
            continue
        first_user = next((t["text"] for t in turns if t["role"] == "user"), turns[0]["text"])
        preview, red_n = redact_text(" ".join(first_user.split())[:140])
        total_redacted += red_n
        last_turn = turns[-1]
        date = _turn_date(last_turn, p)
        rows.append({
            "session": sess,
            "short_session": sess[:8],
            "harness": _harness_of(p),
            "project": proj,
            "date": date,
            "turns": len(turns),
            "preview": preview,
        })

    rows.sort(key=lambda r: (r["date"], r["session"]), reverse=True)
    shown = rows[: max(1, int(n))]
    res = {"total": len(rows), "redacted": total_redacted, "sessions": shown}
    if as_json:
        print(json.dumps(res, indent=2))
    else:
        if not shown:
            print("chats list: 0 matching sessions")
        else:
            print(f"chats list: showing {len(shown)} of {len(rows)} session(s)")
            for r in shown:
                print(f"  {r['harness']:11} {r['short_session']}  {r['date']}  {r['turns']:3d}t  {r['project']}  | {r['preview']}")
        if total_redacted:
            print(f"[redaction: {total_redacted} secret(s) scrubbed]")
    return res


def search(
    probes: Sequence[str],
    *,
    entities: Sequence[str] = (),
    touched: Sequence[str] = (),
    project: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    role: str = "all",
    source: str = "all",
    include_tools: bool = False,
    include_subagents: bool = False,
    include_current: bool = False,
    n: int = 15,
    per_session: int = 3,
    recent: bool = False,
    as_json: bool = False,
    paths: Optional[Sequence[str]] = None,
) -> dict:
    clean_probes = [str(q).strip() for q in (probes or ()) if str(q).strip()]
    if not clean_probes:
        raise ValueError("sieve chats search requires at least one wording")

    cands, taint_res = discover_transcripts(
        source=source, include_subagents=include_subagents, include_current=include_current, extra_paths=paths
    )
    lo, hi = _date_bounds(since, until)
    proj_low = str(project).lower() if project else ""
    touch_bytes = [str(t).lower().encode("utf-8", errors="ignore") for t in touched if t]
    atoms = _query_atoms(clean_probes, entities)
    ent_terms = _entity_terms(clean_probes, entities)
    snippet_terms = list(ent_terms) + [t for q in clean_probes for t in _ATOM_RE.findall(q) if t.lower() not in core.STOP]

    records: list[dict] = []
    for p in cands:
        if not _file_in_range(p, lo, hi):
            continue
        proj, sess, _ = routes.where(p)
        if proj_low and proj_low not in proj.lower():
            continue
        try:
            raw_low = Path(p).read_bytes().lower()
        except OSError:
            continue
        if touch_bytes and not _raw_contains_all(raw_low, touch_bytes):
            continue
        if atoms and not any(a in raw_low for a in atoms):
            continue
        turns = _load_session_turns(p, taint_res, include_tools=include_tools)
        if not turns:
            continue
        harness = _harness_of(p)
        for idx, t in enumerate(turns):
            if role != "all" and t["role"] != role:
                continue
            pushback_line = None
            pushback_raw = ""
            if t["role"] == "assistant":
                nxt = next((x for x in turns[idx + 1:] if x["role"] == "user"), None)
                if nxt is not None and _is_pushback(nxt["text"]):
                    pushback_line = nxt["line"]
                    pushback_raw = " ".join(nxt["text"].split())[:140]
            records.append({
                "path": p,
                "harness": harness,
                "project": proj,
                "session": sess,
                "short_session": sess[:8],
                "line": t["line"],
                "role": t["role"],
                "date": _turn_date(t, p),
                "text": t["text"],
                "pushback_line": pushback_line,
                "pushback_raw": pushback_raw,
            })

    if not records:
        res = {"total": 0, "redacted": 0, "hits": []}
        if as_json:
            print(json.dumps(res, indent=2))
        else:
            print("chats search: 0 hits")
        return res

    db = sqlite3.connect(":memory:")
    try:
        db.execute("create virtual table turns using fts5(body, tokenize='porter unicode61')")
        db.executemany("insert into turns(rowid, body) values(?, ?)", [(i + 1, r["text"]) for i, r in enumerate(records)])
        scores: dict[int, float] = {}
        for q in clean_probes:
            for rank, rowid in enumerate(_fts_ids(db, q), 1):
                idx0 = rowid - 1
                scores[idx0] = scores.get(idx0, 0.0) + 1.0 / (core.RRF_K + rank)
    finally:
        db.close()

    if ent_terms:
        ent_lows = [e.lower() for e in ent_terms]
        for idx0 in list(scores):
            body_low = records[idx0]["text"].lower()
            matched = sum(1 for e in ent_lows if e in body_low)
            if matched:
                scores[idx0] *= (1.0 + 0.35 * matched)

    ranked_indices = sorted(scores, key=lambda i: (-scores[i], records[i]["date"], records[i]["line"]))
    per_sess_count: dict[str, int] = {}
    capped: list[int] = []
    cap = max(1, int(per_session))
    for i in ranked_indices:
        s = records[i]["session"]
        if per_sess_count.get(s, 0) >= cap:
            continue
        per_sess_count[s] = per_sess_count.get(s, 0) + 1
        capped.append(i)

    if recent:
        pool = capped[:50]
        pool.sort(key=lambda i: (records[i]["date"], scores[i]), reverse=True)
        picked = pool[: max(1, int(n))]
    else:
        picked = capped[: max(1, int(n))]

    total_redacted = 0
    hits_out: list[dict] = []
    for i in picked:
        rec = records[i]
        snip, red1 = redact_text(_snippet(rec["text"], snippet_terms))
        total_redacted += red1
        pb_prev = ""
        if rec["pushback_line"] is not None:
            pb_prev, red2 = redact_text(rec["pushback_raw"])
            total_redacted += red2
        hits_out.append({
            "harness": rec["harness"],
            "session": rec["session"],
            "short_session": rec["short_session"],
            "line": rec["line"],
            "date": rec["date"],
            "project": rec["project"],
            "role": rec["role"],
            "score": round(scores[i], 4),
            "snippet": snip,
            "pushback_line": rec["pushback_line"],
            "pushback_preview": pb_prev,
        })

    res = {"total": len(capped), "redacted": total_redacted, "hits": hits_out}
    if as_json:
        print(json.dumps(res, indent=2))
    else:
        if not hits_out:
            print("chats search: 0 hits")
        else:
            print(f"chats search: showing {len(hits_out)} of {len(capped)} hit(s)")
            for h in hits_out:
                print(f"  {h['harness']} {h['short_session']}:L{h['line']} ({h['date']}, {h['project']}, {h['role']})")
                print(f"    {h['snippet']}")
                if h["pushback_line"] is not None:
                    print(f"    ⚑ next user turn pushed back at L{h['pushback_line']}: {h['pushback_preview']}")
        if total_redacted:
            print(f"[redaction: {total_redacted} secret(s) scrubbed]")
    return res


def show(
    session_ref: str,
    *,
    line: int,
    context: int = 2,
    max_chars: int = 8000,
    offset: int = 0,
    include_tools: bool = False,
    include_subagents: bool = False,
    include_current: bool = True,
    as_json: bool = False,
    paths: Optional[Sequence[str]] = None,
) -> int:
    cands, taint_res = discover_transcripts(
        source="all", include_subagents=include_subagents, include_current=include_current, extra_paths=paths
    )
    ref = str(session_ref or "").strip()
    exact = []
    prefix = []
    for p in cands:
        proj, sess, _ = routes.where(p)
        if sess == ref:
            exact.append((p, proj, sess))
        elif sess.startswith(ref):
            prefix.append((p, proj, sess))
    matches = exact or prefix
    if not matches:
        print(f"chats show: session {ref!r} not found")
        return 1
    if len(matches) > 1:
        print(f"chats show: ambiguous session prefix {ref!r} ({len(matches)} matches):")
        for p, proj, sess in matches[:10]:
            try:
                day = datetime.date.fromtimestamp(os.path.getmtime(p)).isoformat()
            except OSError:
                day = "?"
            print(f"  {sess}  ({day}, {proj})")
        return 1

    path, proj, sess = matches[0]
    turns = _load_session_turns(path, taint_res, include_tools=include_tools)
    if turns is None:
        print(f"chats show: session {sess} excluded by redaction/taint policy")
        return 1
    if not turns:
        print(f"chats show: session {sess} has no readable turns")
        return 1

    target_line = int(line)
    center = min(range(len(turns)), key=lambda i: abs(turns[i]["line"] - target_line))
    lo = max(0, center - max(0, int(context)))
    hi = min(len(turns), center + max(0, int(context)) + 1)

    harness = _harness_of(path)
    total_redacted = 0
    chunks: list[str] = []
    turns_out: list[dict] = []
    for t in turns[lo:hi]:
        red_txt, rn = redact_text(t["text"])
        total_redacted += rn
        dt_str = _turn_date(t, path)
        mark = " <<<" if t["line"] == turns[center]["line"] else ""
        chunks.append(f"--- {harness} {sess[:8]}:L{t['line']} ({dt_str}, {t['role']}){mark} ---\n{red_txt}")
        turns_out.append({"line": t["line"], "role": t["role"], "date": dt_str, "text": red_txt})

    full_body = "\n\n".join(chunks)
    off = max(0, int(offset))
    cap = max(200, int(max_chars))
    sliced = full_body[off: off + cap]
    truncated = (off + cap) < len(full_body)

    if as_json:
        print(json.dumps({
            "harness": harness,
            "session": sess,
            "project": proj,
            "target_line": target_line,
            "truncated": truncated,
            "redacted": total_redacted,
            "turns": turns_out,
        }, indent=2))
        return 0

    print(f"{harness} {sess} ({proj}) · turns around L{target_line}")
    print(sliced)
    if truncated:
        print(f"\n[truncated at {off + cap}/{len(full_body)} chars; pass --offset {off + cap}]")
    if total_redacted:
        print(f"[redaction: {total_redacted} secret(s) scrubbed]")
    return 0
