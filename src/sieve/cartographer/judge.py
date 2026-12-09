"""Judgment calls the first wave leaves open, made without a model: what kind of thing a folder is, and how two
units relate. Every call returns (answer, margin, evidence); a call whose margin is small is `uncertain`, and the
uncertain calls are the ruling list the author settles (or, in a hybrid, what a model would be asked).

Kinds: P own project · S sub-project (its own identity inside a bigger project) · C component · D data ·
V someone else's code · J junk (environment, cache, build output, scratch).
Relations: S same effort · R related (one uses or builds on the other) · U unrelated.

Signals (all from the graph file, the index and the disk; nothing is executed, no network):
- sub-project score: own summary doc, own specs/tests/scripts/docs folders, citers from other projects, documents
  elsewhere that name the folder (index full-text search; names common across the index carry no signal), a note
  named after it, months of documents;
- data: a census of the folder's files, skipped ones included;
- junk: build, environment and output folder names, or nothing indexed, no code and no citers;
- same effort: the same head word (first word of the name after a date), a direct document link of weight ≥ 1,
  rare shared name words, and for siblings in a container, similar text (TF-IDF cosine of titles and opening
  lines);
- related: any link (documents or code: imports, wrappers, copies), documents that cite both (co-citation), or
  similar text.
"""
import collections, math, os, re

from . import units as U

T = {                                   # thresholds, set on the dev set (CASES-granularity.md) only
    "sub_s": 3, "sub_band": 1,          # sub-project score ≥ sub_s → S; within sub_band of it → uncertain
    "ext_in": 3, "ext_in_hi": 8,        # citers from other projects
    "mentions": 3,                      # other projects whose documents name the folder
    "generic_df": 0.10,                 # a name in more than this share of indexed docs says nothing
    "span_days": 45,                    # documents spread over this many days
    "data_share": 0.8, "data_min": 20,  # data: at least this share of files, and this many
    "link_s": 1.0, "link_band": 0.35,   # direct document link weight for same effort
    "cos_sib": 0.30, "cos_r": 0.20, "cos_band": 0.05,
    "cocite": 2,                        # third units citing both, for related
    "cociter_out": 12,                  # ... counting only citers that cite at most this many units
}
JUNK = {"venv", ".venv", "env", "node_modules", "__pycache__", "build", "dist", "out", "output", "outputs", "cache",
        ".cache", "tmp", "temp", "scratch", "logs", "log", "target", "coverage", ".next", "site-packages", "bak",
        "backup", "old", "trash"}
WALK_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "site-packages"}
SUMMARY = re.compile(r"^(readme|plan|handoff|spec|design|overview|index|report)[^/]*\.(md|markdown|rst|txt)$", re.I)
OWN_DIRS = {"specs", "spec", "tests", "test", "scripts", "docs", "doc"}   # not src: every package has one
PROSE_EXTS = U.DOC_EXTS                    # same as the unit detector: .html and .txt are prose
DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}[-_ ]?")
WORD = re.compile(r"[a-z][a-z0-9]{2,}")
STOP = set("""the and for with from that this are was were not but you your our its into over under than then
there their they them what when where which who why how all any can has have had will would should could about
also only more most such each other some into out use used using via per one two three new see note notes run
runs file files folder doc docs readme md py json html see status todo done open""".split())
GENERIC_NAMES = {"src", "lib", "core", "docs", "data", "tools", "scripts", "test", "tests", "app", "apps", "main",
                 "common", "shared", "utils", "util", "research", "notes", "work", "misc", "packages", "examples"}


def head(path):
    b = DATE_PREFIX.sub("", os.path.basename(path).lower())
    parts = [x for x in re.split(r"[-_\s.]+", b) if x]
    return parts[0] if parts else b


def name_tokens(path):
    b = DATE_PREFIX.sub("", os.path.splitext(os.path.basename(path))[0].lower())
    return {t for t in re.split(r"[-_\s.]+", b) if len(t) >= 3 and not t.isdigit() and t not in STOP}


class Evidence:
    """Everything the judge reads, loaded once: the graph (nodes, top-level edges split by relation) and the
    index (full-text search, section titles)."""

    def __init__(self, g, conn):
        self.g, self.c = g, conn
        self.n = g.nodes
        self.flags = {p for p, r in self.n.items() if r.get("flag")}
        self.w = collections.defaultdict(lambda: collections.defaultdict(float))   # {a, b} -> relation -> weight
        self.cites = collections.defaultdict(set)                                   # top -> tops it cites
        self.cited = collections.defaultdict(set)
        for e in g.edges:
            m = e["metadata"]
            if m["level"] != "top":
                continue
            a, b = e["source"], e["target"]
            ws = m.get("weights") or {e["relation"]: m["weight"]}
            for rel, wt in ws.items():
                self.w[frozenset((a, b))][rel] += wt or 0.0
            if a not in self.flags and any(r in ("references", "related") for r in ws):
                self.cites[a].add(b)
                self.cited[b].add(a)
        self.resolver = U.Resolver({p: None for p in self.n})
        self.ndocs = conn.execute("select count(*) from docs").fetchone()[0] or 1
        self.notes = [p for p, r in self.n.items() if r["kind"] == "note"]
        self._vec, self._idf = {}, None
        self.tops = sorted(p for p, r in self.n.items() if r["top"] == p and r["kind"] not in
                           ("container", "log", "notes", "tooldir", "tool", "note"))

    def top(self, p):
        r = self.n.get(p)
        if r:
            return r["top"]
        u = self.resolver(p)
        return self.n[u]["top"] if u else None

    # ---- names ----
    def mentions(self, path):
        """(other top units whose documents name the folder, share of indexed docs naming it). A name made of
        common words is searched as a phrase."""
        name = DATE_PREFIX.sub("", os.path.basename(path))
        words = [w for w in re.split(r"[-_\s.]+", name.lower()) if w]
        if not words or name.lower() in GENERIC_NAMES or len("".join(words)) < 4:
            return 0, 1.0
        q = '"' + " ".join(words) + '"'
        try:
            rows = self.c.execute("select distinct d.path from fts join secs s on s.id = fts.rowid "
                                  "join docs d on d.id = s.doc where fts match ? limit 5000", (q,)).fetchall()
        except Exception:
            return 0, 1.0
        share = len(rows) / self.ndocs
        own = self.top(path)
        tops = set()
        for (dp,) in rows:
            if dp.startswith(path + os.sep):
                continue
            t = self.top(dp)
            if t and t != own and t not in self.flags:
                tops.add(t)
        return len(tops), share

    def named_note(self, path):
        toks = name_tokens(path) - GENERIC_NAMES
        name = DATE_PREFIX.sub("", os.path.basename(path)).lower().replace("-", "_")
        if not toks:
            return None
        # the name must open the note's subject (after an optional type prefix such as project_), so a folder
        # called "prompts" doesn't match "feedback_..._over_prompts"
        pat = re.compile(r"^([a-z0-9]+_)?" + re.escape(name) + r"(_|$)")
        for p in self.notes:
            stem = os.path.splitext(os.path.basename(p))[0].lower().replace("-", "_")
            if pat.search(stem):
                return p
        return None

    # ---- text ----
    def _text(self, path):
        toks = collections.Counter()
        rows = self.c.execute("select d.id from docs d where d.path like ? escape '\\' limit 60",
                              (path.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%",)).fetchall()
        for (did,) in rows:
            secs = self.c.execute("select s.id, s.crumb, s.title from secs s where s.doc = ? order by s.line limit 12",
                                  (did,)).fetchall()
            for k, (sid, crumb, title) in enumerate(secs):
                toks.update(WORD.findall(f"{crumb or ''} {title or ''}".lower()))
                if k < 2:
                    b = self.c.execute("select body from fts where rowid = ?", (sid,)).fetchone()
                    if b and b[0]:
                        toks.update(WORD.findall(b[0][:600].lower()))
        if not rows:                                   # not indexed (a vendored clone): its README from disk
            try:
                for f in sorted(os.listdir(path)):
                    if SUMMARY.match(f):
                        with open(os.path.join(path, f), errors="replace") as fh:
                            toks.update(WORD.findall(fh.read(4000).lower()))
                        break
            except OSError:
                pass
        for s in STOP:
            toks.pop(s, None)
        return toks

    def vec(self, path):
        if path not in self._vec:
            self._vec[path] = self._text(path)
        return self._vec[path]

    def idf(self):
        if self._idf is None:
            df = collections.Counter()
            for p in self.tops:
                df.update(set(self.vec(p)))
            n = len(self.tops) or 1
            self._idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items()}
            self._idf_default = math.log(1 + n) + 1
        return self._idf

    def cosine(self, a, b):
        idf = self.idf()
        va, vb = self.vec(a), self.vec(b)
        if not va or not vb:
            return 0.0
        wa = {t: (1 + math.log(c)) * idf.get(t, self._idf_default) for t, c in va.items()}
        wb = {t: (1 + math.log(c)) * idf.get(t, self._idf_default) for t, c in vb.items()}
        dot = sum(x * wb.get(t, 0.0) for t, x in wa.items())
        na = math.sqrt(sum(x * x for x in wa.values()))
        nb = math.sqrt(sum(x * x for x in wb.values()))
        return dot / (na * nb) if na and nb else 0.0

    # ---- disk ----
    @staticmethod
    def census(path, cap=20000):
        """(prose docs, code, other files) under the folder, skipped folders included, up to `cap` files."""
        doc = code = other = 0
        for dp, dn, fn in os.walk(path):
            dn[:] = [d for d in dn if d not in WALK_SKIP and not d.startswith(".")]
            for f in fn:
                if f.startswith("."):
                    continue
                ext = os.path.splitext(f)[1].lower()
                if ext in PROSE_EXTS:
                    doc += 1
                elif ext in U.CODE_EXTS:
                    code += 1
                else:
                    other += 1
                if doc + code + other >= cap:
                    return doc, code, other
        return doc, code, other


def subproject_score(ev, path):
    r = ev.n.get(path, {})
    score, why = 0, []
    try:
        names = os.listdir(path)
    except OSError:
        names = []
    if any(SUMMARY.match(f) for f in names):
        score += 1
        why.append("own summary doc")
    own = sorted(d for d in names if d.lower() in OWN_DIRS and os.path.isdir(os.path.join(path, d)))
    if own:
        score += 1
        why.append("own " + "/".join(own))
    ext = r.get("ext_in") or 0
    if ext >= T["ext_in"]:
        score += 1 + (ext >= T["ext_in_hi"])
        why.append(f"cited from {ext} other projects")
    m, share = ev.mentions(path)
    if m >= T["mentions"] and share <= T["generic_df"]:
        score += 1
        why.append(f"named in documents of {m} other projects")
    note = ev.named_note(path)
    if note:
        score += 1
        why.append(f"a note is named after it ({os.path.basename(note)})")
    f, l = r.get("first"), r.get("last")
    if f and l:
        import datetime
        span = (datetime.datetime.fromisoformat(l) - datetime.datetime.fromisoformat(f)).days
        if span >= T["span_days"] and (r.get("docs") or 0) >= 5:
            score += 1
            why.append(f"documents over {span} days")
    return score, why


def kind(ev, path):
    """(answer, margin, evidence list). margin 0 = a coin flip; ≥ 1 = clear."""
    r = ev.n.get(path)
    k = r["kind"] if r else None
    base = os.path.basename(path).lower()
    if base in JUNK:
        return "J", 2, [f"folder name {base!r} is build, environment or output"]
    if k == "vendored":
        return "V", 2, [r["why"]]
    parent = ev.n.get(r["parent"]) if r and r.get("parent") else None
    if k in ("repo", "project") and (parent is None or parent["kind"] in ("container", "log", "notes", "tooldir")):
        return "P", 2, [r["why"]]
    doc, code, other = Evidence.census(path)
    total = doc + code + other
    if total and other >= T["data_min"] and other / total >= T["data_share"]:
        share = other / total
        return "D", 2 if share >= 0.95 else 1 if share >= T["data_share"] + 0.05 else 0, \
            [f"{other} of {total} files are neither prose nor code"]
    if k == "data":
        return "D", 1, [r["why"]]
    if total == 0 or (not (r or {}).get("docs") and code == 0 and not (r or {}).get("ext_in")):
        return "J", 0 if total else 1, [f"nothing indexed, no code, no citers ({total} files)"]
    s, why = subproject_score(ev, path)
    if k in ("repo", "project"):            # its own marker, inside another unit: a project of its own inside one
        why = [r["why"], f"inside {os.path.basename(parent['path'])}"] + why
        return "S", 1 if s >= T["sub_s"] - 1 else 0, why
    if k in ("container", "log", "notes"):
        return "P", 1, [r["why"]]
    margin = abs(s - T["sub_s"] + 0.5) - 0.5     # distance from the threshold in score points
    margin = 0 if margin < T["sub_band"] else (1 if margin < T["sub_band"] + 1 else 2)
    return ("S" if s >= T["sub_s"] else "C"), margin, [f"sub-project score {s} (S at {T['sub_s']})"] + why


# ---- roles: what the map does with a folder (W1 follow-up, 2026-12-08) ----
# unit: own node (projects, sub-projects, studies, specs) · part: folds into its parent (code, docs, task folders,
# run outputs) · resource: own node marked as data (corpora, archives, kept third-party code) · hidden: ignored.
# The P/S/C/D/V/J letters asked what a folder *is*; the map only needs what to *do* with it.
HIDE = {"venv", ".venv", "env", "node_modules", "__pycache__", "build", "dist", "cache", ".cache", "tmp", "temp",
        "scratch", "target", "coverage", ".next", "site-packages", "bak", "backup", "old", "trash"}
OUTPUT = {"out", "output", "outputs", "logs", "log", "runs", "results", "batches", "run-outcomes"}
SPEC_DIRS = {"specs", "spec"}
TASK_DIRS = {"tasks"}
ARCHIVE_DIRS = {"archive", "archives", "attic"}


def _children(ev, path):
    kids = getattr(ev, "_kids", None)
    if kids is None:
        kids = ev._kids = collections.defaultdict(list)
        for p, r in ev.n.items():
            if r.get("parent") and r.get("kind") not in ("note", "tool"):
                kids[r["parent"]].append(p)
    return kids.get(path, [])


def role(ev, path):
    cache = getattr(ev, "_roles", None)
    if cache is None:
        cache = ev._roles = {}
    if path not in cache:
        cache[path] = None                        # a cycle guard; the unit tree has none
        cache[path] = _role(ev, path)
    return cache[path] or ("part", 0, ["(cycle)"])


def _role(ev, path):
    """(role, margin, evidence list): unit / part / resource / hidden. margin 0 = a coin flip; ≥ 1 = clear.

    Order: names that say build/env/output; own markers; data by file census; conventions (specs, task
    folders); studies; then the folders the first wave called projects only because they sit in a container,
    which need evidence of their own to be units (a data root's children are resources unless they show it)."""
    r = ev.n.get(path)
    k = r["kind"] if r else None
    why0 = (r or {}).get("why") or ""
    base = os.path.basename(path).lower()
    owner = (r or {}).get("parent") or os.path.dirname(path)      # the unit it sits in
    dbase = os.path.basename(os.path.dirname(path)).lower()       # the folder it sits in
    in_unit = bool(owner) and (ev.n.get(owner, {}).get("kind") in ("repo", "project", "package", "study",
                                                                   "component")) \
        and not (ev.n.get(owner, {}).get("why") or "").startswith("child of a")
    if base in HIDE:
        return "hidden", 2, [f"folder name {base!r} is build, environment or scratch"]
    if base in OUTPUT or base.endswith(".d"):
        return "part", 2, [f"folder name {base!r} is run output: part of {os.path.basename(owner)}"]
    if k == "vendored":
        return "resource", 1, [r["why"] + ": someone else's code, kept"]
    if base in ARCHIVE_DIRS or dbase in ARCHIVE_DIRS:
        return "resource", 1, [f"archived material ({base if base in ARCHIVE_DIRS else dbase}/)"]
    if k in ("repo", "project") and not why0.startswith("child of a"):
        return "unit", 2, [why0]
    doc, code, other = Evidence.census(path)
    total = doc + code + other
    data_heavy = bool(total) and other >= T["data_min"] and other / total >= T["data_share"]
    ext = (r or {}).get("ext_in") or 0
    if data_heavy or k == "data":
        # tried and dropped 12-08: "data nobody cites, inside a project = its output" swept up whole corpora
        # (documents cite the corpus root, not each subfolder)
        reason = f"{other} of {total} files are neither prose nor code" if data_heavy else why0
        share = other / total if total else 1.0
        return "resource", 2 if share >= 0.95 else 1 if share >= T["data_share"] + 0.05 else 0, [reason]
    if base in TASK_DIRS:
        return "part", 1, [f"a {base}/ folder belongs to {os.path.basename(os.path.dirname(path))}"]
    if dbase in SPEC_DIRS:
        return "unit", 1, [f"a spec in {dbase}/"]
    if k == "study":
        return "unit", 2, [why0]
    s, why = subproject_score(ev, path)
    if why0.startswith("child of a") or k in ("container", "log", "notes"):
        if s >= T["sub_s"]:
            return "unit", 1 if s >= T["sub_s"] + 1 else 0, [f"project evidence {s}"] + why
        kids = _children(ev, path)
        kinds = collections.Counter(ev.n[c].get("kind") for c in kids)
        if kids and kinds["vendored"] + kinds["data"] == len(kids):
            return "resource", 1, [f"holds only third-party code or data ({dict(kinds)})"] + why
        if kids:
            return "unit", 0, [f"groups {len(kids)} units of its own"] + why
        if total and other / total >= 0.5:
            return "resource", 0 if other / total < 0.65 else 1, \
                [f"{other} of {total} files are data; no project evidence (score {s})"]
        return "part", 0, [f"no project evidence (score {s}) and not mostly data: part of "
                           f"{os.path.basename(owner)}"]
    if total == 0 or (not (r or {}).get("docs") and code == 0 and not (r or {}).get("ext_in")):
        return "part", 1, [f"nothing indexed, no code, no citers ({total} files)"]
    margin = abs(s - T["sub_s"] + 0.5) - 0.5
    margin = 0 if margin < T["sub_band"] else (1 if margin < T["sub_band"] + 1 else 2)
    return ("unit" if s >= T["sub_s"] else "part"), margin, [f"sub-project score {s} (unit at {T['sub_s']})"] + why


def relation(ev, a, b):
    """(answer, margin, evidence list) for two units."""
    pair = frozenset((a, b))
    ws = ev.w.get(pair, {})
    w_doc = sum(v for k, v in ws.items() if k in ("references", "related"))
    w_code = sum(v for k, v in ws.items() if k not in ("references", "related"))
    if a in ev.flags or b in ev.flags:
        w_doc = 0.0                                   # a broadcaster's links say nothing about this pair
    why = []
    same_head = head(a) == head(b) and head(a) not in GENERIC_NAMES
    toks = (name_tokens(a) & name_tokens(b)) - GENERIC_NAMES
    about = toks & {head(a), head(b)}               # one is named after the other's subject: "corpus-index-scan"
    toks -= about                                    # beside "index" reads as B about A, not one effort
    bc = a in ev.flags or b in ev.flags
    co = 0 if bc else sum(1 for c in (ev.cited[a] & ev.cited[b]) - ev.flags
                          if len(ev.cites[c]) <= T["cociter_out"])
    pa, pb = ev.n.get(a, {}).get("parent"), ev.n.get(b, {}).get("parent")
    siblings = pa and pa == pb and ev.n.get(pa, {}).get("kind") == "container"
    cos = 0.0 if bc else ev.cosine(a, b)
    if same_head:
        why.append(f"same head word {head(a)!r}")
    if w_doc:
        why.append(f"document links {w_doc:.2f}")
    if w_code:
        why.append("code: " + ", ".join(f"{k} {v:.2f}" for k, v in sorted(ws.items())
                                        if k not in ("references", "related")))
    if toks:
        why.append("shared name words " + ", ".join(sorted(toks)))
    if about:
        why.append(f"one is named after the other's subject ({', '.join(sorted(about))})")
    if co:
        why.append(f"cited together by {co} units")
    why.append(f"text cosine {cos:.2f}")

    # same effort
    if same_head:
        return "S", 2 if (w_doc or toks - {head(a)}) else 1, why
    if w_doc >= T["link_s"]:
        return "S", 0 if w_doc < T["link_s"] + T["link_band"] else 1, why
    if siblings and cos >= T["cos_sib"]:
        return "S", 0 if cos < T["cos_sib"] + T["cos_band"] else 1, why
    if toks and (w_doc or cos >= T["cos_r"]):
        return "S", 0, why
    # related
    if about:
        return "R", 1 if (w_doc or w_code) else 0, why
    if w_doc or w_code:
        near = w_doc >= T["link_s"] - T["link_band"]
        return "R", 0 if near else (2 if w_doc >= 0.3 or w_code else 1), why
    if co >= T["cocite"] or cos >= T["cos_r"]:
        return "R", 0 if cos < T["cos_r"] + T["cos_band"] and co < T["cocite"] + 1 else 1, why
    if toks:
        return "U", 0, why
    near = cos >= T["cos_r"] - T["cos_band"] or co == T["cocite"] - 1
    return "U", 0 if near else 2, why
