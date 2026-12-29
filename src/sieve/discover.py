"""Optional rule-based project auto-discovery for sieve.

Off by default (`"discover": {"enabled": false}` in `~/.config/sieve/config.json`).
When enabled, scans configured parent directories according to marker/glob/git rules and
either appends newly matched projects to `roots` (`"mode": "auto"`) or records them as
suggestions in `discover.json` (`"mode": "suggest"`). Standard library only; no network.
"""
import datetime as dt
import fcntl
import fnmatch
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from . import core

DEFAULT_MARKERS = [
    ".git",
    "pyproject.toml",
    "setup.py",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "Package.swift",
    "Gemfile",
    "README.md",
    "CLAUDE.md",
    "AGENTS.md",
]

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "site-packages",
    "dist",
    "build",
    ".cache",
    ".next",
    ".nuxt",
    ".tox",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "target",
    "coverage",
}

DATED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([-_ ].*)?$")
DOC_EXTS = {".md", ".markdown", ".rst", ".txt"}

DEFAULTS = {
    "enabled": False,
    "mode": "auto",  # "auto" | "suggest"
    "state": None,
    "interval_seconds": 60,
    "depth": 1,
    "min_depth": 1,
    "descend_into_projects": False,
    "markers": list(DEFAULT_MARKERS),
    "require_all_markers": [],
    "dated_dir": False,
    "min_docs": 0,
    "include": ["*"],
    "exclude": [],
    "skip_worktrees": True,
    "skip_vendored": True,
    "skip_hidden": True,
    "skip_overlapping": True,
    "since": None,
    "rules": [],
}

_RULE_KEYS = (
    "name",
    "dirs",
    "depth",
    "max_depth",
    "min_depth",
    "descend_into_projects",
    "markers",
    "require_all_markers",
    "dated_dir",
    "min_docs",
    "include",
    "exclude",
    "skip_worktrees",
    "skip_vendored",
    "skip_hidden",
    "skip_overlapping",
    "since",
)


def _norm(path):
    return os.path.normpath(os.path.realpath(os.path.expanduser(str(path))))


def _norm_expand(path):
    return os.path.normpath(os.path.expanduser(str(path)))


def _iso_now():
    return dt.datetime.now().isoformat(timespec="seconds")


def conf(cfg=None):
    c = cfg or core.CFG
    raw = c.data.get("discover") if hasattr(c, "data") else {}
    if not isinstance(raw, dict):
        raw = {}
    out = dict(DEFAULTS)
    out.update(raw)
    if out.get("mode") not in ("auto", "suggest"):
        out["mode"] = "auto"
    return out


def is_enabled(cfg=None):
    return bool(conf(cfg).get("enabled", False))


def state_path(cfg=None):
    c = cfg or core.CFG
    raw = conf(c).get("state")
    if raw:
        return Path(os.path.expanduser(str(raw)))
    return Path(c.index).parent / "discover.json"


def _empty_state():
    return {
        "_": f"{core.GENERATED_MARK} (sieve discover state)",
        "last_scan": None,
        "added": {},
        "ignored": {},
        "suggested": {},
    }


def load_state(cfg=None):
    p = state_path(cfg)
    if not p.is_file():
        return _empty_state()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_state()
    if not isinstance(data, dict):
        return _empty_state()
    st = _empty_state()
    st["last_scan"] = data.get("last_scan")
    for k in ("added", "ignored", "suggested"):
        v = data.get(k)
        st[k] = dict(v) if isinstance(v, dict) else {}
    return st


def save_state(cfg, state):
    p = state_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    out = dict(state)
    out["_"] = f"{core.GENERATED_MARK} (sieve discover state)"
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)


@contextmanager
def _lock(cfg, wait=5.0):
    p = state_path(cfg)
    lp = str(p) + ".lock"
    fh = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lp, "a")
    except OSError:
        yield False
        return
    deadline = time.time() + max(0.0, float(wait))
    locked = False
    try:
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.time() >= deadline:
                    raise RuntimeError(f"discover lock busy: {lp}")
                time.sleep(0.05)
        yield locked
    finally:
        try:
            if locked:
                fcntl.flock(fh, fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def is_worktree(path):
    """True when `path/.git` is a regular file pointing into `<trunk>/.git/worktrees/<name>`."""
    gitfile = os.path.join(path, ".git")
    if not os.path.isfile(gitfile):
        return False
    try:
        with open(gitfile, errors="replace") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    m = re.match(r"gitdir:\s*(.+)", head.strip())
    if not m:
        return False
    gd = os.path.normpath(os.path.join(path, m.group(1).strip()))
    parts = gd.split(os.sep)
    return len(parts) >= 3 and parts[-3:-1] == [".git", "worktrees"]


def is_vendored_git(path):
    """True when `path/.git` is a repo whose HEAD reflog shows `clone` and no local commits."""
    gitdir = os.path.join(path, ".git")
    if not os.path.isdir(gitdir):
        return False
    log = os.path.join(gitdir, "logs", "HEAD")
    if not os.path.isfile(log):
        return False
    try:
        with open(log, errors="replace") as fh:
            actions = [ln.split("\t", 1)[1].split(":", 1)[0].strip() for ln in fh if "\t" in ln]
    except OSError:
        return False
    if any(a.startswith(("commit", "merge", "cherry-pick", "rebase")) for a in actions):
        return False
    return any(a.startswith("clone") for a in actions)


def _parse_since(val):
    if not val:
        return None
    text = str(val).strip()
    try:
        d = dt.date.fromisoformat(text[:10])
        return dt.datetime.combine(d, dt.time()).timestamp()
    except ValueError:
        return None


def _activity_mtime(path):
    """Max mtime across dir itself, direct non-hidden files, direct files in docs/, and .git/logs/HEAD."""
    newest = 0.0
    try:
        newest = max(newest, os.stat(path).st_mtime)
    except OSError:
        return 0.0
    try:
        with os.scandir(path) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                if e.is_file(follow_symlinks=False):
                    try:
                        newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        pass
    except OSError:
        pass
    docs_dir = os.path.join(path, "docs")
    if os.path.isdir(docs_dir):
        try:
            with os.scandir(docs_dir) as it:
                for e in it:
                    if e.name.startswith("."):
                        continue
                    if e.is_file(follow_symlinks=False):
                        try:
                            newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                        except OSError:
                            pass
        except OSError:
            pass
    reflog = os.path.join(path, ".git", "logs", "HEAD")
    if os.path.isfile(reflog):
        try:
            newest = max(newest, os.stat(reflog).st_mtime)
        except OSError:
            pass
    return newest


def _matches_any_glob(path, globs):
    base = os.path.basename(path)
    norm_p = _norm_expand(path)
    for raw in globs or []:
        g = _norm_expand(raw) if ("~" in str(raw) or "/" in str(raw)) else str(raw)
        if fnmatch.fnmatch(base, str(raw)) or fnmatch.fnmatch(norm_p, g):
            return True
    return False


def _entry_matches_pattern(entries, pattern):
    return any(fnmatch.fnmatch(name, pattern) for name in entries)


def _count_direct_docs(path):
    count = 0
    for d in (path, os.path.join(path, "docs")):
        if not os.path.isdir(d):
            continue
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name.startswith("."):
                        continue
                    if e.is_file(follow_symlinks=False) and os.path.splitext(e.name)[1].lower() in DOC_EXTS:
                        count += 1
        except OSError:
            pass
    return count


def normalize_rules(dconf):
    raw_rules = dconf.get("rules") or []
    base = {k: dconf[k] for k in _RULE_KEYS if k in dconf}
    items = []
    if raw_rules:
        for idx, r in enumerate(raw_rules, 1):
            if not isinstance(r, dict) or r.get("enabled", True) is False:
                continue
            merged = dict(base)
            merged.update(r)
            merged["_idx"] = idx
            items.append(merged)
    elif dconf.get("dirs"):
        merged = dict(base)
        merged["_idx"] = 1
        items.append(merged)

    out = []
    for r in items:
        dirs = [_norm(d) for d in (r.get("dirs") or []) if d]
        if not dirs:
            continue
        depth = r.get("max_depth") if r.get("max_depth") is not None else r.get("depth", 1)
        depth = max(1, int(depth))
        min_depth = max(1, int(r.get("min_depth", 1)))
        if min_depth > depth:
            min_depth = depth
        name = r.get("name")
        if not name:
            name = f"rule-{r['_idx']}" if len(items) > 1 else (os.path.basename(dirs[0]) or f"rule-{r['_idx']}")
        out.append({
            "name": str(name),
            "dirs": dirs,
            "depth": depth,
            "min_depth": min_depth,
            "descend_into_projects": bool(r.get("descend_into_projects", False)),
            "markers": list(r.get("markers") if r.get("markers") is not None else DEFAULT_MARKERS),
            "require_all_markers": list(r.get("require_all_markers") or []),
            "dated_dir": bool(r.get("dated_dir", False)),
            "min_docs": max(0, int(r.get("min_docs") or 0)),
            "include": list(r.get("include") if r.get("include") is not None else ["*"]),
            "exclude": list(r.get("exclude") or []),
            "skip_worktrees": bool(r.get("skip_worktrees", True)),
            "skip_vendored": bool(r.get("skip_vendored", True)),
            "skip_hidden": bool(r.get("skip_hidden", True)),
            "skip_overlapping": bool(r.get("skip_overlapping", True)),
            "since": r.get("since"),
            "since_ts": _parse_since(r.get("since")),
        })
    return out


def _overlaps(cand, roots):
    for r in roots:
        if cand == r or cand.startswith(r + os.sep) or r.startswith(cand + os.sep):
            return True
    return False


def _skip_dir_by_sieve_cfg(cand, cfg):
    own_dirs, _ = core.own_outputs()
    own_norm = {_norm(d) for d in own_dirs}
    if cand in own_norm:
        return True
    for s in getattr(cfg, "skip", []):
        if s.get("keep") is not None:
            continue
        for g in s.get("globs") or []:
            if fnmatch.fnmatch(cand, g) or fnmatch.fnmatch(cand + os.sep, g) or fnmatch.fnmatch(os.path.join(cand, "x"), g):
                return True
    return False


def _check_markers(cand, entries, rule):
    """Return reason string if `cand` passes marker / dated_dir / min_docs checks, else None."""
    req = rule["require_all_markers"]
    markers = rule["markers"]
    dated = rule["dated_dir"]
    reasons = []
    if req:
        if not all(_entry_matches_pattern(entries, pat) for pat in req):
            return None
        reasons.append("all required markers: " + ", ".join(req))
    if markers or dated:
        hit = next((pat for pat in markers if _entry_matches_pattern(entries, pat)), None)
        if hit:
            reasons.append(f"marker: {hit}")
        elif dated and DATED_RE.match(os.path.basename(cand)):
            reasons.append("dated directory")
        else:
            return None
    elif not req:
        if not entries:
            return None
        reasons.append("non-empty directory")
    if rule["min_docs"] > 0:
        n_docs = _count_direct_docs(cand)
        if n_docs < rule["min_docs"]:
            return None
        reasons.append(f"{n_docs} doc(s)")
    return "; ".join(reasons)


def _eval_candidate(cand, rule, existing_roots, cfg_skip_names, cfg, state, recheck=False):
    """Return (status, reason) where status in {'match', 'configured', 'ignored', 'skip'}."""
    base = os.path.basename(cand)
    if rule["skip_hidden"] and base.startswith("."):
        return "skip", "hidden"
    if base in SKIP_DIRS or base in cfg_skip_names:
        return "skip", "skip dir"
    if _skip_dir_by_sieve_cfg(cand, cfg):
        return "skip", "sieve skip"
    if rule["include"] and not _matches_any_glob(cand, rule["include"]):
        return "skip", "not in include"
    if rule["exclude"] and _matches_any_glob(cand, rule["exclude"]):
        return "skip", "excluded"
    if rule["skip_worktrees"] and is_worktree(cand):
        return "skip", "git worktree"
    if rule["skip_vendored"] and is_vendored_git(cand):
        return "skip", "vendored git clone"
    if cand in existing_roots:
        return "configured", "already configured"
    if rule["skip_overlapping"] and _overlaps(cand, existing_roots):
        return "configured", "overlaps existing root"
    try:
        entries = [e.name for e in os.scandir(cand)]
    except OSError:
        return "skip", "unreadable"
    reason = _check_markers(cand, entries, rule)
    if not reason:
        return "skip", "no matching markers"
    if rule["since_ts"] is not None:
        if _activity_mtime(cand) < rule["since_ts"]:
            return "skip", f"older than since ({rule['since']})"
    if not recheck:
        if cand in state.get("ignored", {}):
            return "ignored", state["ignored"][cand].get("why") or "ignored"
        if cand in state.get("added", {}):
            return "ignored", "previously auto-added and removed"
    return "match", reason


def scan(cfg=None, *, recheck=False):
    """Scan all configured discovery rules without modifying config or state."""
    c = cfg or core.CFG
    dconf = conf(c)
    rules = normalize_rules(dconf)
    state = load_state(c)
    existing_roots = {_norm(r) for r in c.roots}
    cfg_skip_names = set(c.data.get("skip_dir_names") or [])

    matches = []
    seen_match = set()
    already_configured = []
    ignored = []

    def visit(cur, rule, depth):
        try:
            subdirs = sorted(
                (e.path for e in os.scandir(cur) if e.is_dir(follow_symlinks=False)),
                key=lambda p: os.path.basename(p),
            )
        except OSError:
            return
        for raw_sub in subdirs:
            cand = _norm(raw_sub)
            base = os.path.basename(cand)
            if rule["skip_hidden"] and base.startswith("."):
                continue
            if base in SKIP_DIRS or base in cfg_skip_names:
                continue
            if _skip_dir_by_sieve_cfg(cand, c):
                continue

            is_proj = False
            if depth >= rule["min_depth"]:
                st, why = _eval_candidate(cand, rule, existing_roots, cfg_skip_names, c, state, recheck=recheck)
                if st == "match":
                    is_proj = True
                    if cand not in seen_match:
                        seen_match.add(cand)
                        matches.append({"path": cand, "rule": rule["name"], "reason": why})
                elif st == "configured":
                    is_proj = True
                    already_configured.append({"path": cand, "rule": rule["name"], "reason": why})
                elif st == "ignored":
                    is_proj = True
                    ignored.append({"path": cand, "rule": rule["name"], "reason": why})

            if depth < rule["depth"]:
                if not rule["descend_into_projects"]:
                    if is_proj or os.path.exists(os.path.join(cand, ".git")):
                        continue
                visit(cand, rule, depth + 1)

    for rule in rules:
        for root in rule["dirs"]:
            if os.path.isdir(root):
                visit(root, rule, 1)

    return {
        "matches": matches,
        "already_configured": already_configured,
        "ignored": ignored,
        "state": state,
    }


def add_roots_to_config(cfg, paths):
    """Atomically append normalized `paths` to `cfg.path` JSON `roots` without touching other keys."""
    if not paths:
        return []
    cpath = Path(cfg.path)
    raw = json.loads(cpath.read_text(encoding="utf-8")) if cpath.exists() else {}
    if not isinstance(raw, dict):
        raise ValueError(f"{cpath}: config must be a JSON object")
    cur_roots = list(raw.get("roots") or [])
    cur_norm = {_norm(r) for r in cur_roots}
    added = []
    for p in paths:
        np = _norm(p)
        if np not in cur_norm:
            cur_roots.append(np)
            cur_norm.add(np)
            added.append(np)
    if not added:
        return []
    raw["roots"] = cur_roots
    cpath.parent.mkdir(parents=True, exist_ok=True)
    tmp = cpath.with_name(f".{cpath.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, cpath)
    if cfg is core.CFG or _norm(cpath) == _norm(core.CFG.path):
        core.reload(cpath)
    return added


def _prune_suggestions(state, existing_roots):
    sug = state.get("suggested") or {}
    keep = {}
    for p, info in sug.items():
        np = _norm(p)
        if not os.path.isdir(np):
            continue
        if np in existing_roots or _overlaps(np, existing_roots):
            continue
        if np in state.get("ignored", {}) or np in state.get("added", {}):
            continue
        keep[np] = info
    state["suggested"] = keep


def sync(cfg=None, *, dry_run=False, force_apply=False, recheck=False, throttle=False):
    """Run discovery scan and apply (`mode: auto` or `force_apply`) or record suggestions."""
    c = cfg or core.CFG
    dconf = conf(c)
    mode = dconf["mode"]
    interval = max(0, int(dconf.get("interval_seconds", 60) or 0))
    sp = state_path(c)
    if throttle and interval > 0 and sp.is_file():
        try:
            if time.time() - sp.stat().st_mtime < interval:
                return {"skipped_throttle": True, "added": [], "suggested": [], "matches": [], "mode": mode, "dry_run": dry_run}
        except OSError:
            pass

    if dry_run:
        res = scan(c, recheck=recheck)
        return {
            "skipped_throttle": False,
            "mode": mode,
            "dry_run": True,
            "matches": res["matches"],
            "added": [m["path"] for m in res["matches"]] if (mode == "auto" or force_apply) else [],
            "suggested": [m["path"] for m in res["matches"]] if (mode == "suggest" and not force_apply) else [],
            "ignored": res["ignored"],
            "already_configured": res["already_configured"],
        }

    with _lock(c):
        # Reload fresh config inside lock when operating on global CFG
        if c is core.CFG and c.path.exists():
            c = core.reload(c.path)
        res = scan(c, recheck=recheck)
        state = res["state"]
        existing_roots = {_norm(r) for r in c.roots}
        ts = _iso_now()
        state["last_scan"] = ts
        added = []
        suggested = []

        if mode == "auto" or force_apply:
            to_add = [m for m in res["matches"]]
            if to_add:
                added = add_roots_to_config(c, [m["path"] for m in to_add])
                by_path = {m["path"]: m for m in to_add}
                for p in added:
                    m = by_path.get(p, {})
                    state["added"][p] = {"ts": ts, "rule": m.get("rule", ""), "reason": m.get("reason", "")}
                    state["suggested"].pop(p, None)
                    state["ignored"].pop(p, None)
            existing_roots |= set(added)
        else:
            for m in res["matches"]:
                p = m["path"]
                state["suggested"][p] = {"ts": ts, "rule": m["rule"], "reason": m["reason"]}
                suggested.append(p)

        _prune_suggestions(state, existing_roots)
        save_state(c, state)
        return {
            "skipped_throttle": False,
            "mode": mode,
            "dry_run": False,
            "matches": res["matches"],
            "added": added,
            "suggested": suggested,
            "ignored": res["ignored"],
            "already_configured": res["already_configured"],
        }


def baseline(cfg=None, *, dry_run=False):
    """Record all currently matching unconfigured projects as ignored (`why: baseline`)."""
    c = cfg or core.CFG
    res = scan(c, recheck=False)
    paths = [m["path"] for m in res["matches"]]
    if dry_run:
        return {"baselined": paths, "dry_run": True}
    with _lock(c):
        res = scan(c, recheck=False)
        state = res["state"]
        ts = _iso_now()
        baselined = []
        for m in res["matches"]:
            p = m["path"]
            state["ignored"][p] = {"ts": ts, "why": "baseline", "rule": m["rule"]}
            state["suggested"].pop(p, None)
            baselined.append(p)
        state["last_scan"] = ts
        save_state(c, state)
        return {"baselined": baselined, "dry_run": False}


def ignore(cfg, paths, why="manual"):
    c = cfg or core.CFG
    with _lock(c):
        state = load_state(c)
        ts = _iso_now()
        done = []
        for raw in paths:
            p = _norm(raw)
            state["ignored"][p] = {"ts": ts, "why": why}
            state["suggested"].pop(p, None)
            done.append(p)
        save_state(c, state)
        return done


def unignore(cfg, paths):
    c = cfg or core.CFG
    with _lock(c):
        state = load_state(c)
        done = []
        for raw in paths:
            p = _norm(raw)
            removed = False
            if state["ignored"].pop(p, None) is not None:
                removed = True
            if state["added"].pop(p, None) is not None:
                removed = True
            if removed:
                done.append(p)
        save_state(c, state)
        return done


def status(cfg=None):
    c = cfg or core.CFG
    dconf = conf(c)
    rules = normalize_rules(dconf)
    state = load_state(c)
    watched_dirs = list(dict.fromkeys(d for r in rules for d in r["dirs"]))
    missing_dirs = [d for d in watched_dirs if not os.path.isdir(d)]
    existing_roots = {_norm(r) for r in c.roots}
    _prune_suggestions(state, existing_roots)
    return {
        "enabled": bool(dconf.get("enabled", False)),
        "mode": dconf["mode"],
        "rules": len(rules),
        "dirs": watched_dirs,
        "missing_dirs": missing_dirs,
        "state_path": str(state_path(c)),
        "last_scan": state.get("last_scan"),
        "added": len(state.get("added") or {}),
        "ignored": len(state.get("ignored") or {}),
        "suggested": len(state.get("suggested") or {}),
        "suggested_paths": sorted((state.get("suggested") or {}).keys()),
    }
