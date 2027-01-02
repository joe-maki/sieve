"""Index, search and lineage. Standard library only; no network (an audit hook blocks sockets)."""
import collections, datetime, fnmatch, hashlib, json, os, re, sqlite3, sys, time
from pathlib import Path

from .formats import MARKDOWN, doc_sections, parse_frontmatter
from . import office


def _no_network(event, _args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        raise RuntimeError(f"sieve is offline by design; blocked {event}")


sys.addaudithook(_no_network)

HOME = str(Path.home())
CONFIG_PATH = Path(os.environ.get("SIEVE_CONFIG") or
                   Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "sieve" / "config.json")
DEFAULT_INDEX = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "sieve" / "index.sqlite"

DEFAULTS = {
    "roots": [],
    # plain-text formats LLM workflows write; Office files and binaries are never read
    "doc_exts": [".md", ".markdown", ".html", ".htm", ".txt", ".rst", ".org", ".yaml", ".yml", ".toml", ".json"],
    # a folder holding more than this many non-markdown files of one type is a dataset (a corpus, a batch of
    # model outputs): its files are not searched, though lineage still counts them as data
    "bulk_threshold": 50,
    # exempt folders of multi-line prose .txt files (notes, emails, transcripts) from bulk_threshold
    "bulk_txt_prose": True,
    "bulk_prose_txt_max": 2000,
    "skip_dir_names": ["node_modules", ".git", ".hg", ".svn", ".venv", "venv", "env", "site-packages", "dist",
                       "build", "__pycache__", ".cache", ".next", ".tox", ".mypy_cache", ".pytest_cache", "target"],
    # [{"why": "label", "globs": ["/abs/path/*"], "keep_names_re": "^(README|REPORT)[^/]*\\.md$"}]
    "skip": [],
    "max_bytes": 2_000_000,
    # opt-in Office (.docx/.xlsx/.pptx) and .pdf extraction + indexing (pure stdlib OOXML; optional fitz/pypdf)
    "office_pdf": False,
    "pdf": True,
    "binary_max_bytes": 15_000_000,
    # opt-in external OCR command hook for image-only PDFs (e.g. ["ocrmypdf_txt", "{path}"] or shell-free string)
    "pdf_ocr_cmd": None,
    # opt-in small CSV/TSV indexing (0 = disabled; e.g. 1_000_000 indexes CSVs <= 1 MB with repeating headers)
    "csv_max_bytes": 0,
    # opt-in doc-ID cross-reference resolution (e.g. INC-2026-0530, POL-FIN-003) into the links table
    "id_links": False,
    # multiplier applied per wording in rank_many() when YAML frontmatter `status:` is deprecated/superseded/etc.
    "stale_demote": 0.55,
    # boost exact rare structured IDs (e.g. OPP-2026-61421, INV-2024-100883) when <= rare_id_max_docs match
    "rare_id_max_docs": 10,
    # show unindexed-file filename hints in `find` when matching .pdf/.docx/.xlsx/.pptx/.csv sit skipped
    "skipped_hints": True,
    "container_subdirs": 15,
    "index": str(DEFAULT_INDEX),
    # git worktrees of repos under the roots (`.git` file → gitdir …/.git/worktrees/NAME): index only the documents
    # that differ from the trunk's copy at the same path, plus new ones, and flag trunk documents with a newer copy
    "worktrees": False,
    # documents whose missing references lineage and stale don't report: folders that quote other documents
    # (judge packets, say). fnmatch globs on the full path ("~/x/packets/*"), or plain path parts ("packets",
    # "w2/packets") matched as whole folder names anywhere in the path
    "missing_refs_skip": [],
    # routes: what each find led to, learned from Claude Code transcripts by `sieve routes learn` (capture only)
    "routes": True,                 # also needs usage_log_queries: routes store wordings
    "routes_store": None,           # None → routes.jsonl beside the default index, never beside a test index
    "routes_transcripts": None,     # globs; None → Claude Code's main and subagent transcripts
    "routes_exclude": {},           # {"projects": [globs], "sessions": [ids], "text_re": "drops a whole session"}
    # records another tool keeps about these documents (records.py): JSON Graph Format exports; None → scribe's
    # default export if it exists. find shows them as a RECORDED block and tags the results they cite.
    "records_graphs": None,
    "records_skip_owned": True,     # don't index the folders an export says its keeper owns (records, pages, review)
    # optional scribe map.json (JSON Graph Format v2) for inline LINKED UNITS hints in find; None → default under user config
    "map_graph": None,
    # optional rule-based auto-discovery of new projects (discover.py); off by default
    "discover": {"enabled": False},
    # optional caller-injected sensitive-term rules for `sieve scan` (tokens/patterns/allow; empty by default)
    "sensitive_terms": {},
}
BM25_W = (2.0, 1.5, 4.0, 1.0)                        # path, breadcrumb, title, body
RRF_K = 20                                           # sharper than 60 so single-wording bullseyes beat generic hits
DATA_DEMOTE = 0.4                                    # downweight data files for prose wordings (no field/file tokens)
SECTION_CAP = 4000
STOP = frozenset("a an and are as at be but by can did do does for from has have how i in is it its me my no not of "
                 "on or our so that the their them then there these this to was we were what when where which who "
                 "why will with you your vs versus about into over under between through only all any some more most "
                 "than".split())
_LONG_Q_FILLER = frozenset(
    "please based extract integrate organize combine complete using including relevant information existing "
    "files file documents document according identify following ensure ensuring well such each find folder "
    "directory same create prepare make need want wants must said".split()
)
_DATA_QUERY_RE = re.compile(
    r"(?:\.(?:json|jsonl|yaml|yml|toml|csv|tsv|txt|log|xlsx|xls|ods|parquet)\b|"
    r"\b(?:spreadsheets?|workbooks?|worksheets?|xlsx|csv|tsv)\b|"
    r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b|\b[a-z][a-z0-9]*\.[a-z][a-z0-9_]+\b)",
    re.I,
)
_RARE_ID_RE = re.compile(r"\b[A-Z]{2,8}-(?:[A-Z]{2,6}-)?\d{2,}(?:-\d+)?\b")
_NAMED_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9/\\._-])([A-Za-z0-9][A-Za-z0-9_.-]{3,80}\."
    r"(?:md|markdown|txt|json|jsonl|yaml|yml|toml|csv|tsv|xlsx|xls|ods|docx|doc|pptx|ppt|pdf|html|htm|rst|org))\b",
    re.I,
)
KINDS = {"doc": [".md", ".markdown", ".rst", ".org"],
         "data": [".json", ".jsonl", ".ndjson", ".csv", ".tsv", ".parquet", ".feather", ".arrow", ".xlsx", ".xls",
                  ".ods", ".sqlite", ".db", ".duckdb", ".npy", ".npz", ".pkl", ".pickle", ".h5", ".hdf5",
                  ".log", ".out", ".txt", ".html", ".xml", ".yaml", ".yml"],
         "code": [".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".sh", ".r", ".ipynb", ".sql", ".rb", ".go",
                  ".rs", ".java", ".kt", ".swift", ".c", ".cc", ".cpp", ".h", ".scad", ".lua"]}
STATUS_DEFAULT = (r"\b(supersed\w*|deprecat\w*|obsolete|retired|retract\w*|invalidat\w*|outdated|replaced by|"
                  r"no longer (?:valid|true|current|used|holds)|do not use|don't use|out of date)\b")


# Files sieve writes that list or link nearly everything (wide's map, shelf, passages; scribe's map and exports) begin with
# this marker. Wherever such a file ends up (copied into a research folder, say), it is not indexed, so it can't
# turn into a document that cites everything.
GENERATED_MARK = "sieve:generated"


def own_outputs():
    """(folders, files) sieve itself writes, wherever the config puts them: never indexed or graphed."""
    from . import discover, misses, routes, usage, wide
    rs = routes.store_path()
    files = {str(CFG.index), str(usage.log_path()), str(misses.log_path()), str(rs), str(routes.cursor_path(rs)),
             str(discover.state_path())}
    dirs = {str(wide.runs_dir())}
    if CFG.data.get("records_skip_owned", True):      # a record keeper's own folders (records.py): not documents
        from . import records
        dirs |= records.owned_dirs()
    return {os.path.normpath(d) for d in dirs}, {os.path.normpath(f) for f in files}


class Config:
    def __init__(self, path=CONFIG_PATH):
        self.path = Path(path)
        user = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.data = {**DEFAULTS, **user}
        d = self.data
        self.roots = [os.path.normpath(os.path.expanduser(r)) for r in d["roots"]]
        self.index = Path(os.path.expanduser(os.environ.get("SIEVE_INDEX") or d["index"]))
        kinds = {**KINDS, **d.get("kinds", {})}
        self.ext_kind = {e: k for k, es in kinds.items() for e in es}
        self.status_re = re.compile(d.get("status_regex", STATUS_DEFAULT), re.I)
        self.skip = [{"why": s.get("why", "skipped"), "globs": [os.path.expanduser(g) for g in s["globs"]],
                      "keep": re.compile(s["keep_names_re"]) if s.get("keep_names_re") else None}
                     for s in d["skip"]]
        self.missing_skip = [os.path.expanduser(g) for g in d.get("missing_refs_skip") or []]

    def skips_missing(self, path):
        """Is `path` one whose missing references are not reported (config missing_refs_skip)?"""
        parts = path.split("/")
        for g in self.missing_skip:
            if any(ch in g for ch in "*?["):
                if fnmatch.fnmatch(path, g):
                    return True
                continue
            want = [x for x in g.strip("/").split("/") if x]
            if want and any(parts[i:i + len(want)] == want for i in range(len(parts) - len(want) + 1)):
                return True
        return False

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        user = {k: v for k, v in self.data.items() if k not in DEFAULTS or v != DEFAULTS[k] or k == "roots"}
        self.path.write_text(json.dumps(user, indent=2) + "\n")


CFG = Config()


def reload(path=None):
    """Re-read the config (tests and `sieve init` use this)."""
    global CFG, _DOCS_KEY
    CFG = Config(path or CONFIG_PATH)
    _SUBDIRS.clear()
    _DOCS.clear()
    _DOCS_KEY = None
    return CFG


# ---------- index ----------

STALE_STATUSES = frozenset({"deprecated", "superseded", "obsolete", "retired", "archived"})
DRAFT_STATUSES = frozenset({"draft", "in review", "in-review", "wip", "proposed"})
_DOC_ID_RE = re.compile(r"^[A-Z]{2,8}-(?:[A-Z]{2,6}-)?\d+(?:-\d+)?$")
_ID_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_-])[A-Z]{2,8}-(?:[A-Z]{2,6}-)?\d+(?:-\d+)?(?![A-Za-z0-9_-])")
_HEAD_ID_RE = re.compile(r"^([A-Z]{2,8}-(?:[A-Z]{2,6}-)?\d+(?:-\d+)?)\b")
_TABLE_ID_RE = re.compile(r"^\|\s*`?([A-Z]{2,8}-(?:[A-Z]{2,6}-)?\d+(?:-\d+)?)`?\s*\|")
_LOG_OR_NUM_LINE_RE = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}[T\s]\d{2}:|\[?(?:INFO|WARN(?:ING)?|ERROR|DEBUG|TRACE|FATAL)\]?\b|"
    r"\d+(?:[.,]\d+)?(?:\s+|\t|,))"
)
_DOC_HEADER_RE = re.compile(
    r"^(?:from|to|cc|bcc|subject|date|sent|title|author|owner|channel|source|summary|"
    r"attendees|participants|meeting|id|thread)\s*:\s*\S",
    re.I,
)
_SPEAKER_TURN_RE = re.compile(
    r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s+)?([A-Za-z][A-Za-z0-9._ -]{1,28}):\s+\S"
)
_SKIPPED_CAP = 50_000

SCHEMA = """
  create table if not exists docs(id integer primary key, path text unique, mtime real, size int, sha text);
  create table if not exists secs(id integer primary key, doc int, crumb text, title text, line int);
  create index if not exists secs_doc on secs(doc);
  create virtual table if not exists fts using fts5(path, crumb, title, body, tokenize='porter unicode61');
  create table if not exists links(doc int, line int, raw text, target text, ctx text, origin text default 'md');
  create index if not exists links_doc on links(doc);
  create index if not exists links_target on links(target);
  create table if not exists linkdone(doc integer primary key);
  create table if not exists unresolved(doc int, line int, raw text, ctx text, how text);
  create index if not exists unresolved_doc on unresolved(doc);
  create table if not exists unresdone(doc integer primary key);
  create table if not exists worktrees(path text primary key, trunk text, name text, branch text, last_commit real);
  create table if not exists doc_meta(doc integer primary key, status text, doc_date real, review_date real, doc_id text, scanned int default 0);
  create table if not exists skipped_files(path text primary key, ext text, size int);
  create table if not exists index_meta(key text primary key, val text);
  create table if not exists visual_regions(doc int, page int, region_idx int, kind text, bbox text, img_sha text, repeated int default 0, nearby text);
  create index if not exists visual_regions_doc on visual_regions(doc);"""


def connect():
    """Open the index read-write, or read-only when its folder can't be written (e.g. inside an agent
    sandbox). Returns (connection, writable)."""
    try:
        CFG.index.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(CFG.index, timeout=60)
        c.executescript(SCHEMA)
        try:
            cols = {row[1] for row in c.execute("PRAGMA table_info(links)")}
            if "origin" not in cols:
                c.execute("ALTER TABLE links ADD COLUMN origin TEXT DEFAULT 'md'")
        except sqlite3.OperationalError:
            pass
        return c, True
    except (sqlite3.OperationalError, OSError) as e:
        if CFG.index.exists():
            return sqlite3.connect(f"file:{CFG.index}?mode=ro", uri=True), False
        raise SystemExit(f"sieve: cannot create the index at {CFG.index} ({e}). Run `sieve build` where that "
                         f"folder is writable, or set \"index\" in {CFG.path}.")


def _wide_dataset_exts(dp, dn):
    """Types that make a folder a wide dataset: 16+ subfolders, at least 80% of which directly hold files of
    that type (one folder per item, the usual shape of batch model output). Markdown never counts."""
    if len(dn) < 16:
        return set()
    has = collections.Counter()
    for d in dn:
        has.update({os.path.splitext(e.name)[1].lower() for e in _scan(os.path.join(dp, d)) if e.is_file()})
    return {x for x, k in has.items() if x and x not in MARKDOWN and k >= 0.8 * len(dn)}


def _is_prose_txt_dir(dp, txt_files):
    """True when a folder of .txt files looks like structured communication/note archives (emails,
    transcripts, chat threads with metadata headers or multi-speaker turns), while rejecting plain
    fiction/model-output corpora, logs, tabular dumps, and tiny batch outputs."""
    if not CFG.data.get("bulk_txt_prose", True) or not txt_files:
        return False
    if len(txt_files) > int(CFG.data.get("bulk_prose_txt_max", 2000)):
        return False
    files = sorted(txt_files)
    step = max(1, len(files) // 8)
    sample = files[::step][:8]
    prose_hits = 0
    for f in sample:
        p = os.path.join(dp, f)
        try:
            if os.stat(p).st_size < 300:
                continue
            with open(p, encoding="utf-8", errors="replace") as fh:
                chunk = fh.read(4096)
        except OSError:
            continue
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        if len(lines) < 4:
            continue
        avg_words = sum(len(ln.split()) for ln in lines) / len(lines)
        long_lines = sum(1 for ln in lines if len(ln.split()) >= 8)
        if not (avg_words >= 4.0 or long_lines >= 2):
            continue
        log_lines = sum(1 for ln in lines if _LOG_OR_NUM_LINE_RE.match(ln))
        tab_lines = sum(1 for ln in lines if (ln.count("\t") >= 3 or ln.count(",") >= 3) and ln.count(" ") < 4)
        if log_lines * 2 < len(lines) and tab_lines * 2 < len(lines):
            hdr_hits = sum(1 for ln in lines[:25] if _DOC_HEADER_RE.match(ln))
            speakers = []
            for ln in lines[:40]:
                m = _SPEAKER_TURN_RE.match(ln)
                if m:
                    speakers.append(m.group(1).strip().lower())
            if hdr_hits >= 2 or (len(speakers) >= 3 and len(set(speakers)) >= 2):
                prose_hits += 1
    return prose_hits * 5 >= len(sample) * 3


def worktree_of(path):
    """If `path` is a git worktree (its `.git` is a file reading 'gitdir: <trunk>/.git/worktrees/<name>'), return
    {path, trunk, name, branch, last_commit}; else None. Standard library only: reads the files git keeps."""
    try:
        with open(os.path.join(path, ".git"), errors="replace") as fh:
            head = fh.read(4096)
    except OSError:                 # no .git, or a .git folder (a trunk)
        return None
    m = re.match(r"gitdir:\s*(.+)", head.strip())
    if not m:
        return None
    gd = os.path.normpath(os.path.join(path, m.group(1).strip()))
    parts = gd.split(os.sep)
    if len(parts) < 3 or parts[-2] != "worktrees" or parts[-3] != ".git":     # a submodule, not a worktree
        return None
    trunk = os.sep.join(parts[:-3])
    branch, last = None, None
    try:
        with open(os.path.join(gd, "HEAD"), errors="replace") as fh:
            h = fh.read().strip()
        branch = h[len("ref: refs/heads/"):] if h.startswith("ref: refs/heads/") else h[:12]
    except OSError:
        pass
    try:            # the newest reflog entry that made a commit, else the newest entry: its unix time
        with open(os.path.join(gd, "logs", "HEAD"), errors="replace") as fh:
            ents = [ln.split("\t", 1) for ln in fh if "\t" in ln]
        when = [(e[0].split()[-2], e[1]) for e in ents if len(e[0].split()) >= 2]
        made = [t for t, msg in when if msg.startswith(("commit", "merge", "cherry-pick", "rebase"))]
        last = float((made or [t for t, _ in when])[-1])
    except (OSError, ValueError, IndexError):
        pass
    return {"path": os.path.normpath(path), "trunk": trunk, "name": parts[-1], "branch": branch, "last_commit": last}


def worktrees_of_trunk(trunk):
    """The live worktrees git lists for a trunk (`<trunk>/.git/worktrees/*/gitdir`), each confirmed by its own
    `.git` file pointing back."""
    out = []
    base = os.path.join(trunk, ".git", "worktrees")
    for e in _scan(base):
        try:
            with open(os.path.join(e.path, "gitdir"), errors="replace") as fh:
                wt = os.path.dirname(os.path.normpath(fh.read().strip()))
        except OSError:
            continue
        info = worktree_of(wt)
        if info and os.path.normpath(info["trunk"]) == os.path.normpath(trunk):
            out.append(info)
    return out


def _same_file(a, b, sa):
    """Same bytes? Size first, then content."""
    try:
        if os.stat(b).st_size != sa.st_size:
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def candidates(skipped, found=None, skipped_records=None):
    """Documents to index under the roots: (path, stat). With `found` (a dict; the worktrees option on), worktrees
    of repos under the roots are collected into it and their differing documents yielded too."""
    bin_exts = ()
    if CFG.data.get("office_pdf"):
        bin_exts = tuple(office.BINARY_DOC_EXTS if CFG.data.get("pdf", True) else office.OFFICE_EXTS)
    exts = (
        tuple(CFG.data["doc_exts"])
        + bin_exts
        + (tuple(office.CSV_EXTS) if (CFG.data.get("csv_max_bytes") or 0) > 0 else ())
    )
    own_dirs, own_files = own_outputs()
    for root in CFG.roots:
        if not os.path.isdir(root):
            print(f"warning: root missing: {root}", file=sys.stderr)
            continue
        yield from _walk(root, skipped, exts, own_dirs, own_files, found, skipped_records=skipped_records)
    if found is not None:          # worktrees outside every root: only what differs from the trunk
        outside = [w for w in found.values() if not any(w["path"].startswith(r.rstrip("/") + "/") for r in CFG.roots)]
        _WT_ROOTS[:] = [w["path"] for w in outside]           # their links resolve as inside a root
        for w in outside:
            if os.path.isdir(w["path"]):
                yield from _walk(w["path"], skipped, exts, own_dirs, own_files, found, wt=w,
                                 skipped_records=skipped_records)


def _walk(root, skipped, exts, own_dirs, own_files, found=None, wt=None, skipped_records=None):
    """Documents under one folder. With `found` (worktrees on), a trunk's worktrees are collected into it, and
    files inside a worktree (`wt`, or one met on the way) are yielded only if they differ from the trunk's copy."""
    bulk = {}                                   # folder -> types treated as data in its subtree
    inside = {}                                 # folder -> the worktree it sits in
    if wt:
        inside[root] = wt
    for dp, dn, fn in os.walk(root):
        if found is not None:
            if ".git" in dn:
                for w in worktrees_of_trunk(dp):
                    found.setdefault(w["path"], w)
            w = inside.get(dp) or inside.get(os.path.dirname(dp))
            if w is None and ".git" in fn:
                w = worktree_of(dp)
                if w:
                    found.setdefault(w["path"], w)
            if w:
                inside[dp] = w
        dn[:] = [d for d in dn if d not in CFG.data["skip_dir_names"] and os.path.join(dp, d) not in own_dirs]
        bulk[dp] = bulk.get(os.path.dirname(dp), set()) | _wide_dataset_exts(dp, dn)
        per_ext = collections.Counter(os.path.splitext(f)[1].lower() for f in fn)
        prose_txt_ok = None
        for f in fn:
            ext = os.path.splitext(f)[1].lower()
            p = os.path.join(dp, f)
            if not f.lower().endswith(exts):
                if skipped_records is not None and ext in office.SKIPPED_INTEREST_EXTS and len(skipped_records) < _SKIPPED_CAP:
                    rule = next((s for s in CFG.skip if any(fnmatch.fnmatch(p, g) for g in s["globs"])), None)
                    if not (rule and not (rule["keep"] and rule["keep"].match(f))):
                        try:
                            skipped_records.append((p, ext, os.stat(p).st_size))
                        except OSError:
                            pass
                continue
            is_bin = ext in office.BINARY_DOC_EXTS
            is_csv = ext in office.CSV_EXTS
            if not is_bin and ext not in MARKDOWN and (per_ext[ext] > CFG.data["bulk_threshold"] or ext in bulk[dp]):
                if ext == ".txt" and ext not in bulk[dp]:
                    if prose_txt_ok is None:
                        prose_txt_ok = _is_prose_txt_dir(dp, [x for x in fn if os.path.splitext(x)[1].lower() == ".txt"])
                    if not prose_txt_ok:
                        skipped[f"dataset ({ext})"] += 1
                        continue
                else:
                    skipped[f"dataset ({ext})"] += 1
                    continue
            if p in own_files:
                skipped["sieve's own output"] += 1
                continue
            rule = next((s for s in CFG.skip if any(fnmatch.fnmatch(p, g) for g in s["globs"])), None)
            if rule and not (rule["keep"] and rule["keep"].match(f)):
                skipped[rule["why"]] += 1
                continue
            try:
                st = os.stat(p)
            except OSError:
                skipped["unreadable"] += 1
                continue
            cap_bytes = (
                CFG.data["binary_max_bytes"] if is_bin
                else CFG.data["csv_max_bytes"] if is_csv
                else CFG.data["max_bytes"]
            )
            if st.st_size > cap_bytes:
                skipped["over csv_max_bytes" if is_csv else "over max_bytes"] += 1
                if (is_csv or is_bin) and skipped_records is not None and len(skipped_records) < _SKIPPED_CAP:
                    skipped_records.append((p, ext, st.st_size))
                continue
            w = inside.get(dp) if found is not None else None
            if w and _same_file(p, os.path.join(w["trunk"], os.path.relpath(p, w["path"])), st):
                skipped["same as the trunk (worktree)"] += 1
                continue
            yield p, st


REFRESH_WAIT = 10.0        # seconds a query waits for another process's refresh before using the index as it is


def _index_lock(wait):
    """An exclusive flock beside the index, so one process refreshes at a time. Returns the open lock file,
    None where locks aren't available, or False when another process still holds it after `wait` seconds
    (None = wait as long as it takes)."""
    try:
        import fcntl
        fh = open(str(CFG.index) + ".lock", "a")
    except (ImportError, OSError):
        return None
    deadline = None if wait is None else time.time() + wait
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except OSError:
            if deadline is not None and time.time() >= deadline:
                fh.close()
                return False
            time.sleep(0.05)


def build(c, full=False, verbose=True, wait=None):
    """Bring the index up to date: new and changed documents are (re)read, removed ones dropped. One process at
    a time (a lock file beside the index), in one write transaction that reads the index's state inside it, so a
    reader sees the index before or after, never half-refreshed. Returns False, doing nothing, when another
    process holds the lock past `wait` seconds."""
    from . import discover
    if discover.is_enabled(CFG):
        try:
            dres = discover.sync(CFG, throttle=True)
            if verbose and dres.get("added"):
                print(f"[discover] added {len(dres['added'])} root(s): "
                      + ", ".join(short(p) for p in dres["added"]), file=sys.stderr)
        except (OSError, PermissionError, ValueError) as e:
            if verbose:
                print(f"[discover] skipped ({e})", file=sys.stderr)
    if not CFG.roots:
        raise SystemExit(f"sieve: no roots configured. Run `sieve init FOLDER ...` (config: {CFG.path}).")
    lock = _index_lock(wait)
    if lock is False:
        return False
    try:
        if c.in_transaction:
            c.commit()
        c.execute("begin immediate")          # the write lock first: `have` below can't go stale under us
        dirty = _build(c, full, verbose)
    except BaseException:
        if c.in_transaction:
            c.rollback()
        raise
    else:
        if dirty:
            load_docs(c)
            try:
                from . import semantic as SEM
                if SEM.is_active():
                    SEM.build(c, full=False, quiet=True)
            except Exception:
                pass
    finally:
        if lock:
            lock.close()                      # closing releases the flock


def _build(c, full, verbose):
    t, skipped, seen, changed = time.time(), collections.Counter(), set(), 0
    skipped_records = []
    have = {p: (i, m, s) for i, p, m, s in c.execute("select id,path,mtime,size from docs")}
    meta_done = {d for (d,) in c.execute("select doc from doc_meta")}
    found = {} if CFG.data.get("worktrees") else None
    for p, st in candidates(skipped, found, skipped_records=skipped_records):
        seen.add(p)
        old = have.get(p)
        if old and not full and (old[1], old[2]) == (st.st_mtime, st.st_size) and old[0] in meta_done:
            continue
        try:
            text, secs, dmeta = office.read_document(p, ocr_cmd=CFG.data.get("pdf_ocr_cmd"))
        except OSError as e:
            skipped["unreadable"] += 1
            print(f"warning: {p}: {e}", file=sys.stderr)
            continue
        if dmeta.get("skipped"):
            skipped[dmeta["skipped"]] += 1
            ext = os.path.splitext(p)[1].lower()
            if ext in office.SKIPPED_INTEREST_EXTS and len(skipped_records) < _SKIPPED_CAP:
                skipped_records.append((p, ext, st.st_size))
            continue
        drop(c, old[0] if old else None)
        if GENERATED_MARK in text[:300]:
            skipped["generated by sieve"] += 1
            continue
        doc = c.execute("insert into docs(path,mtime,size,sha) values(?,?,?,?)",
                        (p, st.st_mtime, st.st_size, hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest())).lastrowid
        ext = os.path.splitext(p)[1].lower()
        fm = parse_frontmatter(text) if ext in MARKDOWN else {"status": None, "doc_date": None, "review_date": None, "doc_id": None}
        c.execute("insert or replace into doc_meta(doc,status,doc_date,review_date,doc_id,scanned) values(?,?,?,?,?,?)",
                  (doc, fm["status"], fm["doc_date"], fm["review_date"], fm["doc_id"], 1 if dmeta.get("scanned") else 0))
        if dmeta.get("visual_regions"):
            c.executemany(
                "insert into visual_regions(doc,page,region_idx,kind,bbox,img_sha,repeated,nearby) values(?,?,?,?,?,?,?,?)",
                [(doc, r["page"], r.get("region_idx", 1), r["kind"], json.dumps(r["bbox"]),
                  r.get("img_sha") or "", 1 if r.get("repeated") else 0, r.get("nearby") or "")
                 for r in dmeta["visual_regions"]],
            )
        for crumb, title, line, body in secs:
            sid = c.execute("insert into secs(doc,crumb,title,line) values(?,?,?,?)",
                            (doc, crumb, title, line)).lastrowid
            c.execute("insert into fts(rowid,path,crumb,title,body) values(?,?,?,?,?)",
                      (sid, _fts_path(p), crumb, title, body))
        if dmeta.get("visual_regions"):
            vis_cfg = CFG.data.get("visual")
            if isinstance(vis_cfg, dict) and vis_cfg.get("enabled"):
                from . import visual as VIS
                VIS.sync_doc(c, doc, p)
        if ext not in office.BINARY_DOC_EXTS and ext not in office.CSV_EXTS:
            add_links(c, doc, p, text)
        else:
            c.execute("insert or replace into linkdone(doc) values(?)", (doc,))
            c.execute("insert or replace into unresdone(doc) values(?)", (doc,))
        changed += 1
    gone = [v[0] for p, v in have.items() if p not in seen]
    for d in gone:
        drop(c, d)
    c.execute("delete from worktrees")
    c.executemany("insert into worktrees(path,trunk,name,branch,last_commit) values(?,?,?,?,?)",
                  [(w["path"], w["trunk"], w["name"], w["branch"], w["last_commit"]) for w in (found or {}).values()])
    c.execute("delete from skipped_files")
    if skipped_records:
        c.executemany("insert or replace into skipped_files(path,ext,size) values(?,?,?)", skipped_records)
    backfill = sync_links(c)
    if CFG.data.get("id_links"):
        row = c.execute("select val from index_meta where key='id_links_built'").fetchone()
        if full or changed or gone or backfill or not (row and row[0] == "1"):
            sync_id_links(c)
            c.execute("insert or replace into index_meta(key,val) values('id_links_built','1')")
    else:
        row = c.execute("select val from index_meta where key='id_links_built'").fetchone()
        if full or (row and row[0] == "1"):
            c.execute("delete from links where origin='id'")
            c.execute("delete from index_meta where key='id_links_built'")
    c.commit()
    if verbose or changed or gone or backfill:
        n = c.execute("select count(*) from docs").fetchone()[0]
        print(f"[index] {n} docs · {changed} updated · {len(gone)} removed"
              f"{f' · references read for {backfill} older docs' if backfill else ''} · {time.time() - t:.1f}s",
              file=sys.stderr)
    if verbose and skipped:
        print("[index] skipped:", dict(skipped), file=sys.stderr)
    return bool(full or changed or gone)


def refresh(c, writable):
    """Quiet incremental build before a query; warns instead of failing when the index is read-only."""
    if not writable:
        print("warning: index is read-only here; results may be stale (run `sieve build` outside the sandbox)",
              file=sys.stderr)
    else:
        try:
            if build(c, verbose=False, wait=REFRESH_WAIT) is False:
                print("[index] another sieve is refreshing the index; using it as it is (newest changes may be "
                      "missing)", file=sys.stderr)
        except sqlite3.DatabaseError as e:
            print(f"warning: index not refreshed ({e}); results may be stale", file=sys.stderr)
    load_docs(c)


def sync_links(c):
    """Read links for documents indexed before link tracking existed (and unresolved references for those indexed
    before that was kept); drop rows of removed documents."""
    for t in ("links", "linkdone", "unresolved", "unresdone"):
        c.execute(f"delete from {t} where doc not in (select id from docs)")
    todo = c.execute("select id, path from docs where id not in (select doc from linkdone)").fetchall()
    more = c.execute("select id, path from docs where id in (select doc from linkdone) "
                     "and id not in (select doc from unresdone)").fetchall()
    prose = lambda p: os.path.splitext(p)[1].lower() in UNRES_EXTS                   # noqa: E731
    c.executemany("insert or ignore into unresdone(doc) values(?)", [(d,) for d, p in more if not prose(p)])
    more = [(d, p) for d, p in more if prose(p)]                                       # the rest record none
    for rows, links in ((todo, True), (more, False)):
        for doc, path in rows:
            try:
                add_links(c, doc, path, Path(path).read_text(encoding="utf-8", errors="replace"), links=links)
            except OSError:
                pass
    return len(todo) + len(more)


def sync_id_links(c):
    """Opt-in doc-ID cross-reference resolution (`id_links: true`).
    Maps unambiguous IDs declared in `doc_meta.doc_id`, leading `secs.title`, or Markdown table col-1
    (e.g. `INC-2026-0530`, `POL-FIN-003`, `ACCT-102740`) to their owning doc, then links prose mentions
    (skipping YAML frontmatter) into the standard `links` table.
    """
    c.execute("delete from links where origin='id'")
    claims = collections.defaultdict(set)
    doc_paths = dict(c.execute("select id, path from docs"))
    for did, doc_id in c.execute("select doc, doc_id from doc_meta where doc_id is not null and doc_id<>''"):
        if did in doc_paths and len(doc_id) >= 5 and _DOC_ID_RE.match(doc_id):
            claims[doc_id].add(doc_paths[did])
    for did, title in c.execute("select doc, title from secs"):
        if did not in doc_paths or not title:
            continue
        m = _HEAD_ID_RE.match(title.strip())
        if m and len(m.group(1)) >= 5:
            claims[m.group(1)].add(doc_paths[did])
    # Single read pass over prose docs: collect Markdown table col-1 ID claims and cache lines for matching
    prose_cache = {}
    for did, path in doc_paths.items():
        ext = os.path.splitext(path)[1].lower()
        if ext not in PROSE or ext in office.BINARY_DOC_EXTS:
            continue
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        fm_end = parse_frontmatter(text)["end_line"] if ext in MARKDOWN else 0
        lines = text.splitlines()
        prose_cache[did] = (path, fm_end, lines)
        if ext in MARKDOWN:
            for ln_no, line in enumerate(lines, 1):
                if ln_no <= fm_end or not line.startswith("|"):
                    continue
                m = _TABLE_ID_RE.match(line)
                if m and len(m.group(1)) >= 5:
                    claims[m.group(1)].add(path)
    id_map = {k: next(iter(v)) for k, v in claims.items() if len(v) == 1}
    if not id_map:
        return 0
    existing = {(d, t) for d, t in c.execute("select doc, target from links where target is not null")}
    new_rows = []
    for did, (path, fm_end, lines) in prose_cache.items():
        seen_targets = set()
        for ln_no, line in enumerate(lines, 1):
            if ln_no <= fm_end or "-" not in line:
                continue
            for m in _ID_MENTION_RE.finditer(line):
                raw = m.group(0)
                tgt = id_map.get(raw)
                if not tgt or tgt == path or tgt in seen_targets or (did, tgt) in existing:
                    continue
                seen_targets.add(tgt)
                existing.add((did, tgt))
                new_rows.append((did, ln_no, raw, tgt, line.strip()[:300]))
    if new_rows:
        c.executemany("insert into links(doc,line,raw,target,ctx,origin) values(?,?,?,?,?,'id')", new_rows)
    return len(new_rows)


def doc_meta_map(c, paths=None):
    """Return {path: {"status", "doc_date", "review_date", "doc_id", "scanned"}} for requested (or all) docs."""
    try:
        if paths is None:
            rows = c.execute(
                "select d.path, m.status, m.doc_date, m.review_date, m.doc_id, m.scanned "
                "from doc_meta m join docs d on d.id=m.doc"
            ).fetchall()
        elif not paths:
            return {}
        else:
            plist = list(dict.fromkeys(paths))
            ph = ",".join("?" * len(plist))
            rows = c.execute(
                f"select d.path, m.status, m.doc_date, m.review_date, m.doc_id, m.scanned "
                f"from doc_meta m join docs d on d.id=m.doc where d.path in ({ph})",
                plist,
            ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {p: {"status": st, "doc_date": dd, "review_date": rd, "doc_id": di, "scanned": bool(sc)}
            for p, st, dd, rd, di, sc in rows}


def visual_counts_map(c, paths):
    """Return {path: {"count": non_repeated_count, "pages": distinct_pages}} for requested paths."""
    if not paths:
        return {}
    plist = list(dict.fromkeys(paths))
    ph = ",".join("?" * len(plist))
    try:
        rows = c.execute(
            f"select d.path, count(*), count(distinct v.page) from visual_regions v "
            f"join docs d on d.id=v.doc where v.repeated=0 and d.path in ({ph}) group by d.path",
            plist,
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {p: {"count": int(cnt), "pages": int(npgs)} for p, cnt, npgs in rows}


def visual_regions_for(c, path):
    """Return ordered visual_regions dicts for a given indexed document path."""
    try:
        rows = c.execute(
            "select v.page, v.region_idx, v.kind, v.bbox, v.img_sha, v.repeated, v.nearby "
            "from visual_regions v join docs d on d.id=v.doc where d.path=? "
            "order by v.page, v.region_idx",
            (path,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for pg, ridx, kind, bbox_s, sha, rep, nearby in rows:
        try:
            bbox = json.loads(bbox_s) if bbox_s else []
        except (TypeError, ValueError):
            bbox = []
        out.append({
            "page": pg,
            "region_idx": ridx,
            "kind": kind,
            "bbox": bbox,
            "img_sha": sha,
            "repeated": bool(rep),
            "nearby": nearby,
        })
    return out


def matching_skipped(c, queries, limit=5):
    """Surface unindexed files (e.g. .pdf/.docx/.xlsx/.pptx/.csv) whose filename/path matches query terms."""
    try:
        rows = c.execute("select path, ext, size from skipped_files").fetchall()
    except sqlite3.OperationalError:
        return []
    if not rows:
        return []
    q_tokens = []
    seen = set()
    for q in queries:
        for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]*", q):
            low = tok.lower()
            if len(low) < 3 or low in STOP or low in seen:
                continue
            seen.add(low)
            is_id = bool(re.search(r"\d", low) and ("-" in low or "_" in low or len(low) >= 5))
            q_tokens.append((low, is_id))
    if not q_tokens:
        return []
    scored = []
    for p, ext, sz in rows:
        name_low = os.path.basename(p).lower()
        name_parts = set(re.findall(r"[a-z0-9]+", name_low))
        sc = 0.0
        for tok, is_id in q_tokens:
            if tok in name_low:
                sc += 4.0 if is_id else 2.0
            elif len(tok) >= 4 and tok in name_parts:
                sc += 1.5
        if sc >= 2.0:
            scored.append((sc, -len(name_low), p, ext, sz))
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    return [(p, ext, sz) for _, _, p, ext, sz in scored[:limit]]


def drop(c, doc):
    if doc is None:
        return
    c.execute("delete from links where doc=?", (doc,))
    c.execute("delete from linkdone where doc=?", (doc,))
    c.execute("delete from unresolved where doc=?", (doc,))
    c.execute("delete from unresdone where doc=?", (doc,))
    c.execute("delete from doc_meta where doc=?", (doc,))
    c.execute("delete from visual_regions where doc=?", (doc,))
    c.execute("delete from fts where rowid in (select id from secs where doc=?)", (doc,))
    c.execute("delete from secs where doc=?", (doc,))
    c.execute("delete from docs where id=?", (doc,))


# ---------- lineage: what a document cites, what cites it, how far it is from data ----------

_LINK_RES = [re.compile(r"\[[^\]\n]*\]\(<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\)"),       # [text](path)
             re.compile(r"`([^`\n]{2,300})`"),                                       # `path`
             # bare paths and bare names: a match may not begin inside a longer path (after a letter,
             # digit, - . @ + ~ or /), or `a-b/c.md` would also yield the fragment `b/c.md`
             re.compile(r"(?<![\w@+.\-/~`(\[])((?:~|\.{1,2})?/?[\w@+.\-]+(?:/[\w@+.\-]+)+/?)"),  # a/b/c
             re.compile(r"(?<![\w@+.\-/~`(\[])([\w@+\-][\w@+.\-]*\.[A-Za-z][A-Za-z0-9]{0,6})\b")]  # name.ext


_DOT_ALPHA_RE = re.compile(r"\.[A-Za-z]")
_DOCS = set()
_DOCS_KEY = None


def _conn_db_key(c):
    try:
        rows = c.execute("PRAGMA database_list").fetchall()
        db_file = next((r[2] for r in rows if r[1] == "main"), "") or ""
    except sqlite3.OperationalError:
        db_file = ""
    return (id(c), db_file)


def load_docs(c):
    """Remember which files are indexed: an indexed file is a document whatever its extension, so an
    HTML report counts as a document while an HTML page in a bulk folder counts as data."""
    global _DOCS_KEY
    _DOCS.clear()
    _DOCS.update(p for (p,) in c.execute("select path from docs"))
    _WT_ROOTS[:] = [p for (p,) in c.execute("select path from worktrees")]
    _DOCS_KEY = _conn_db_key(c)


def ensure_docs(c):
    """Lazily populate `_DOCS` for direct/read-only callers that skip `refresh()`."""
    if not _DOCS or _DOCS_KEY != _conn_db_key(c):
        try:
            load_docs(c)
        except sqlite3.OperationalError:
            pass


def _fts_path(p):
    """Root-relative tokenized path for `fts.path` so ancestor directories don't dilute BM25."""
    r = root_of(p)
    if r:
        r_clean = r.rstrip("/")
        base = os.path.basename(r_clean)
        rel = p[len(r_clean):].lstrip("/")
        shown = f"{base}/{rel}" if base else rel
    else:
        shown = p.replace(HOME, "").lstrip("/")
    return re.sub(r"[/_.\-]", " ", shown)


PROSE = {
    ".md", ".markdown", ".html", ".htm", ".txt", ".rst", ".org",
    ".docx", ".pptx", ".pdf", ".xlsx", ".csv", ".tsv",
}


def worktree_copies(c):
    """{trunk document: [(worktree copy, branch, its mtime)]} and {worktree copy: (trunk document, branch)} for the
    indexed worktree documents (those that differ from the trunk, or are new there)."""
    newer, copy_of = collections.defaultdict(list), {}
    for wt, trunk, branch in c.execute("select path, trunk, branch from worktrees").fetchall():
        for p, mt in c.execute("select path, mtime from docs where path >= ? and path < ?", (wt + "/", wt + "0")):
            t = os.path.join(trunk, os.path.relpath(p, wt))
            copy_of[p] = (t, branch)
            newer[t].append((p, branch, mt))
    return newer, copy_of


def kind_of(path):
    """doc / data / code / dir / other. An indexed prose file (markdown, HTML, .txt notes/transcripts/emails, ...)
    is a document even where its extension usually means data; unindexed .txt (e.g. skipped bulk datasets) and
    indexed JSON, YAML, TOML and CSV stay data: they are records."""
    if path in _DOCS and os.path.splitext(path)[1].lower() in PROSE:
        return "doc"
    if os.path.isdir(path):
        return "dir"
    return CFG.ext_kind.get(os.path.splitext(path)[1].lower(), "other")


def root_of(path):
    return next((r for r in CFG.roots + _WT_ROOTS if path.startswith(r.rstrip("/") + "/")), None)


_WT_ROOTS = []          # indexed worktrees outside the roots resolve their links like a root (load_docs fills it)


def resolve(raw, doc_path, self_ok=False):
    """The existing file or folder a reference in `doc_path` points at, or None. Tries the path as
    written, then relative to the document's folder and each folder above it up to its own root; a path
    with a slash may also sit one level above that root (a sibling project). Never jumps into another
    root by name alone, and never leaves the home folder (/dev/null, /usr/bin are shell talk). The document itself
    counts only with self_ok."""
    # quotes off both ends, trailing punctuation off the end only: a leading "." belongs to ./ and ../
    r = raw.strip().strip("'\"").rstrip(".,;:)").split("#")[0]
    r = re.sub(r":\d+(?:[-:]\d+)*$", "", r)          # file.py:42 / file.md:10-20
    if not r or "://" in r or r.startswith(("mailto:", "#")) or len(r) > 400 or " " in r.strip():
        return None
    r = os.path.expanduser(r)
    if os.path.isabs(r):
        tries = [r]
    else:
        r = r[2:] if r.startswith("./") else r
        d, root, tries = os.path.dirname(doc_path), root_of(doc_path), []
        while True:
            tries.append(os.path.join(d, r))
            if not root or d == root or len(d) <= len(root) or d == os.path.dirname(d):
                break
            d = os.path.dirname(d)
        if root and "/" in r.rstrip("/"):
            tries.append(os.path.join(os.path.dirname(root), r))
    for t in tries:
        t = os.path.normpath(t)
        if (self_ok or t != doc_path) and t.startswith(HOME + "/") and os.path.exists(t):
            return t
    return None


UNRES_EXTS = {".md", ".markdown", ".rst", ".org"}
_GLOBBY = re.compile(r"[*?{}<>$|\\]|\.\.\.|…")


def path_like(raw, markdown=False):
    """Is an unresolved reference worth keeping as 'a path that isn't there'? A markdown link's target, or a token
    with a slash that reads as a file path: it starts at ~, / or ./, ends in a folder slash, or its last part has an
    extension ("and/or", "TP/FP" and "3/5" don't). URLs, anchors, globs, placeholders and paths outside the home
    folder (/usr/bin, /dev/null: shell talk) are left out."""
    r = raw.strip().strip("'\"").rstrip(".,;:)").split("#")[0]
    r = re.sub(r":\d+(?:[-:]\d+)*$", "", r)
    if not r or "://" in r or r.startswith(("mailto:", "#")) or len(r) > 400 or " " in r or _GLOBBY.search(r):
        return False
    if r.startswith("/") and not r.startswith(HOME + "/"):
        return False
    if markdown:
        return True
    if "/" not in r.strip("/"):
        return False
    return r.startswith(("~", "/", "./", "../")) or r.endswith("/") or \
        bool(re.search(r"\.[A-Za-z][A-Za-z0-9]{0,6}$", r.rsplit("/", 1)[-1]))


def ref_how(raw, markdown=False):
    """'anchored' for a reference that names one place: a markdown link (relative to its own document), an absolute
    or ~ path, a ./ or ../ path to a file with an extension; 'loose' for a bare relative path, which is often written from a repo root or another
    project and so may exist somewhere sieve can't place it."""
    r = raw.strip().strip("'\"").split("#")[0]
    if markdown or r.startswith(("/", "~")):
        return "anchored"
    # ./x and ../x with a file extension; without one they are mostly code import specifiers ('../ipc/guard')
    if r.startswith(("./", "../")) and re.search(r"\.[A-Za-z][A-Za-z0-9]{0,6}$", r.rstrip("/").rsplit("/", 1)[-1]):
        return "anchored"
    return "loose"


def add_links(c, doc, path, text, links=True):
    """Record every reference in the document that resolves to a real file or folder, and, apart, the path-like
    ones that don't (markdown links and slashed paths, see path_like): a reference that can't be resolved is
    reported as unresolved, never dropped. links=False records only the unresolved ones (a backfill)."""
    rows, seen, unres = {}, {}, {}
    prose = os.path.splitext(path)[1].lower() in UNRES_EXTS       # data and logs list paths, they don't cite them
    rx0, rx1, rx2, rx3 = _LINK_RES
    for n, line in enumerate(text.splitlines(), 1):
        has_slash = "/" in line
        has_dot = "." in line
        if not has_slash and not has_dot:
            continue
        active = []
        if "](" in line:
            active.append((0, rx0))
        if "`" in line:
            active.append((1, rx1))
        if has_slash:
            active.append((2, rx2))
        if has_dot and _DOT_ALPHA_RE.search(line):
            active.append((3, rx3))
        for i, rx in active:
            for m in rx.finditer(line):
                raw = m.group(1)
                if raw not in seen:
                    seen[raw] = resolve(raw, path)
                if seen[raw]:
                    rows[(n, seen[raw])] = (doc, n, raw, seen[raw], line.strip()[:300])
                elif i != 3 and prose and path_like(raw, markdown=i == 0) and resolve(raw, path, self_ok=True) != path:
                    unres[(n, raw.strip().rstrip(".,;:)"))] = (doc, n, raw, line.strip()[:300], ref_how(raw, i == 0))
    # a token the markdown or backtick pattern resolved on this line is not also missing as a bare-path fragment
    rows_by_line = collections.defaultdict(list)
    for r in rows.values():
        rows_by_line[r[1]].append(r[2])
    unres = {k: v for k, v in unres.items() if not any(k[1] in raw for raw in rows_by_line.get(k[0], ()))}
    if links:
        c.executemany("insert into links(doc,line,raw,target,ctx) values(?,?,?,?,?)", rows.values())
        c.execute("insert or replace into linkdone(doc) values(?)", (doc,))
    c.executemany("insert into unresolved(doc,line,raw,ctx,how) values(?,?,?,?,?)", unres.values())
    c.execute("insert or replace into unresdone(doc) values(?)", (doc,))


def missing_refs(c, path):
    """References in the document to paths that aren't there now: the unresolved ones kept at index time, plus
    resolved links whose target has since gone. Each: (line, raw, context, how, guess, n_same_name); how is
    'anchored' (names one place: a markdown link, an absolute or ~ path, ./ or ../ to a file; so it is missing
    there) or 'loose' (a bare relative path: possibly written from a repo root or another project, so neither
    proof of a missing file nor checked clean); guess is an indexed file with the same name elsewhere (unconfirmed:
    'moved to?'), chosen only when its name is unique in the index or it shares the reference's last two path
    parts. Nothing for a document under config missing_refs_skip."""
    if CFG.skips_missing(path):
        return []
    doc = c.execute("select id from docs where path=?", (path,)).fetchone()
    if not doc:
        return []
    out, seen = [], set()
    for line, raw, ctx, how in c.execute("select line, raw, ctx, how from unresolved where doc=? order by line", doc):
        if raw not in seen:
            seen.add(raw)
            out.append((line, raw, ctx, how or ref_how(raw)))
    for line, raw, tgt, ctx in c.execute("select line, raw, target, ctx from links where doc=? order by line", doc):
        if raw not in seen and not os.path.exists(tgt):
            seen.add(raw)
            # anchored by the same rule as at index time; a bare name that resolved then stays loose, as it would
            # be had the document been read again since
            md = f"]({raw}" in (ctx or "") or f"](<{raw}" in (ctx or "")
            out.append((line, raw, ctx, ref_how(raw, md)))
    return [(line, raw, ctx, how) + moved_guess(c, raw, path) for line, raw, ctx, how in out]


def moved_guess(c, raw, path):
    """(best same-name candidate or None, how many indexed files share the name)."""
    r = raw.strip().strip("'\"").rstrip(".,;:)/").split("#")[0]
    r = re.sub(r":\d+(?:[-:]\d+)*$", "", r)
    base = os.path.basename(r)
    if not base or base in (".", ".."):
        return None, 0
    pat = "%/" + base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    cands = [p for (p,) in c.execute("select path from docs where path like ? escape '\\'", (pat,))
             if os.path.basename(p) == base and p != path and os.path.exists(p)]
    if not cands:
        return None, 0
    want = [x for x in r.split("/") if x not in ("", ".", "..", "~")]

    def shared(p):
        got, k = p.split("/"), 0
        while k < min(len(got), len(want)) and got[-1 - k] == want[-1 - k]:
            k += 1
        return k
    best = max(cands, key=lambda p: (shared(p), os.path.getmtime(p)))
    if len(cands) == 1 or shared(best) >= 2:
        return best, len(cands)
    return None, len(cands)


def _scan(d):
    try:
        return list(os.scandir(d))
    except OSError:
        return []


def beside(path, cap=2000):
    """Counts and names of files by kind in the document's own folder and its immediate subfolders."""
    cnt, names = collections.Counter(), collections.defaultdict(list)
    entries = _scan(os.path.dirname(path))
    subs = [e.path for e in entries if e.is_dir() and e.name not in CFG.data["skip_dir_names"]
            and not e.name.startswith(".")]
    seen = 0
    for e in entries + [x for s in subs[:50] for x in _scan(s)]:
        if seen >= cap:
            break
        if e.is_file() and e.path != path:
            k = kind_of(e.path)
            cnt[k] += 1
            names[k].append(e.path)
            seen += 1
    return cnt, names


def _targets(c, path):
    return [t for (t,) in c.execute("select distinct l.target from links l join docs d on d.id=l.doc "
                                    "where d.path=?", (path,))]


def _hops(c, path, depth):
    """Fewest citation steps from `path` to a document that cites data or sits beside it, or to a
    cited folder that holds data."""
    frontier, seen = [(path, [path])], {path}
    for h in range(1, depth + 1):
        nxt = []
        for p, chain in frontier:
            for t in _targets(c, p):
                if t in seen:
                    continue
                seen.add(t)
                k = kind_of(t)
                if k == "dir":
                    if any(e.is_file() and kind_of(e.path) == "data" for e in _scan(t)):
                        return h, chain + [t]
                    continue
                if k != "doc":
                    continue
                if any(kind_of(x) == "data" for x in _targets(c, t)) or beside(t)[0]["data"]:
                    return h, chain + [t]
                nxt.append((t, chain + [t]))
        frontier = nxt
    return None, []


def lineage(c, path, depth=3):
    """Where a document sits relative to its evidence, from its stored links plus its folder."""
    doc = c.execute("select id from docs where path=?", (path,)).fetchone()
    out = c.execute("select line, target from links where doc=? order by line", (doc[0],)).fetchall() \
        if doc else []
    cites = collections.defaultdict(set)
    for _, tgt in out:
        cites[kind_of(tgt)].add(tgt)
    cited_by = c.execute("select d.path, l.line, l.ctx from links l join docs d on d.id=l.doc "
                         "where l.target=? and d.path<>? order by d.mtime desc", (path, path)).fetchall()
    near, near_names = beside(path)
    status_here = []
    try:
        for n, line in enumerate(Path(path).read_text(errors="replace").splitlines(), 1):
            if CFG.status_re.search(line):
                status_here.append((n, line.strip()[:200]))
    except OSError:
        pass
    status_in = [(p, n, ctx) for p, n, ctx in cited_by if CFG.status_re.search(ctx)]
    grounded = bool(cites["data"] or near["data"])
    hops, chain = (0, [path]) if grounded else _hops(c, path, depth)
    n_docs, n_data = len(cites["doc"]), len(cites["data"])
    # Role from the mix of what a document points at, not from its name: mostly other documents means
    # it synthesises; data cited or sitting beside it, with few documents, means near-data. Where a
    # document sits says nothing about whether its claims are right: the sieve's readers judge that.
    if kind_of(path) == "data":                       # an indexed results file, config or log is the data itself
        role, hops, chain = "data", 0, [path]
    else:
        role = "synthesis" if n_docs >= 3 and n_docs > n_data else "near-data" if grounded else "note"
    return {"path": path, "role": role, "hops_to_data": hops, "chain_to_data": chain,
            "cites": {k: sorted(v) for k, v in cites.items()},
            "cited_by": cited_by, "beside": dict(near), "beside_data": near_names["data"][:20],
            "status_here": status_here, "status_in_citing": status_in}


def tag(lin):
    """One-line lineage label for a search result."""
    bits = [lin["role"]]
    if lin["role"] == "data":
        bits.append("a data file itself")
    elif lin["hops_to_data"] == 0:
        bits.append(f"data: {len(lin['cites'].get('data', []))} cited, {lin['beside'].get('data', 0)} beside")
    elif lin["hops_to_data"]:
        bits.append(f"{lin['hops_to_data']} hop{'s' if lin['hops_to_data'] > 1 else ''} to data")
    else:
        bits.append("no data within 3 hops")
    bits.append(f"cited by {len({p for p, _, _ in lin['cited_by']})}")
    k = len({p for p, _, _ in lin["status_in_citing"]})
    if k:      # another document links here with "superseded", "retired", ... on the same line
        bits.append(f"⚑ status word beside a link to it in {k} doc{'s' if k > 1 else ''}")
    if lin["status_here"]:
        bits.append(f"{len(lin['status_here'])} status words inside")
    return " · ".join(bits)


# ---------- ranking ----------

_PROSE_JSON_CACHE = {}


def _is_prose_json(path):
    """True for single-object JSON records containing a substantial natural-language prose field."""
    if not path or os.path.splitext(path)[1].lower() != ".json":
        return False
    try:
        st = os.stat(path)
    except OSError:
        return False
    if st.st_size < 200 or st.st_size > 200_000:
        return False
    ck = (path, st.st_mtime_ns, st.st_size)
    cached = _PROSE_JSON_CACHE.get(ck)
    if cached is not None:
        return cached
    res = False
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            obj = json.load(fh)
        if isinstance(obj, dict):
            for val in obj.values():
                if isinstance(val, str) and len(val) >= 250:
                    words = val.split()[:80]
                    if len(words) >= 40:
                        alpha = sum(1 for w in words if w.strip(".,;:!?\"'()-").isalpha())
                        if alpha >= len(words) * 0.65:
                            res = True
                            break
    except (OSError, ValueError):
        res = False
    if len(_PROSE_JSON_CACHE) > 4096:
        _PROSE_JSON_CACHE.clear()
    _PROSE_JSON_CACHE[ck] = res
    return res


def wants_data(queries):
    """True when any wording names a data extension, snake_case field, or dotted key."""
    return any(_DATA_QUERY_RE.search(q) for q in queries)


def _fts_term(raw):
    """Format one token or quoted phrase safely for SQLite FTS5 (allowing plain alphanumeric prefix*)."""
    t = raw.strip()
    if not t:
        return None
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        inner = t[1:-1].replace('"', "").strip()
        return f'"{inner}"' if inner else None
    if t.endswith("*"):
        stem = t[:-1].strip()
        if len(stem) >= 2 and re.fullmatch(r"[A-Za-z0-9_]+", stem):
            return f"{stem}*"
        stem = stem.replace('"', "").strip()
        return f'"{stem}"' if stem else None
    t = t.replace('"', "").strip()
    return f'"{t}"' if t else None


def _split_alts(text):
    """Split on | outside double quotes."""
    return [m.group(0).strip() for m in re.finditer(r'(?:"[^"]*"|[^|])+', text) if m.group(0).strip()]


def _flat_query(query, all_terms=False):
    """Flat OR (or AND) FTS5 query with unquoted stopwords and bare 1-char alnum tokens stripped.

    Quoted spans longer than 6 words or 64 chars are treated as wrapped sentences (not exact search
    phrases) and tokenized into their constituent terms so pasted questions do not return 0 hits.
    """
    raw = re.findall(r'"[^"]+"|[\w\'-]+\*?', query)
    if not raw:
        return ""
    expanded = []
    for w in raw:
        if len(w) >= 2 and w[0] == '"' and w[-1] == '"':
            inner = w[1:-1]
            if len(inner) > 64 or len(inner.split()) > 6:
                expanded.extend(re.findall(r"[\w'-]+\*?", inner))
                continue
        expanded.append(w)
    kept = [w for w in expanded if w.startswith('"') or (w.lower() not in STOP and not (len(w) == 1 and w.isalnum()))]
    if len(kept) >= 12:
        pruned = [w for w in kept if w.startswith('"') or w.lower() not in _LONG_Q_FILLER]
        if len(pruned) >= 6:
            kept = pruned
    use = kept or expanded
    terms = list(dict.fromkeys(ft for ft in (_fts_term(w) for w in use) if ft))
    if not terms:
        return ""
    return (" AND " if all_terms else " OR ").join(terms)


def parse_query(query, all_terms=False):
    """Compile a user wording into (primary_fts, fallback_fts_or_None, rendered_groups).

    Supports grouped grep-style lexical probes such as `(cache|redis|ttl) (evict*|stale)` or `a|b c|d`,
    compiled to FTS5 `("cache" OR "redis" OR "ttl") AND (evict* OR "stale")`. Plain ungrouped wordings
    compile to flat OR (or AND with all_terms=True) with unquoted English stopwords stripped.
    """
    items = re.findall(r'\([^()]+\)|"[^"]+"|\S+', query)
    paren_count = sum(1 for t in items if t.startswith("(") and t.endswith(")"))
    has_pipe_group = any(
        (t.startswith("(") and t.endswith(")") and "|" in t) or (not t.startswith('"') and "|" in t)
        for t in items
    )
    compact_parens = (
        paren_count >= 2
        and len(items) <= 6
        and not re.search(r"[.;:?!]", query)
        and all(len(t) <= 60 for t in items if t.startswith("(") and t.endswith(")"))
    )
    is_grouped = has_pipe_group or compact_parens
    if is_grouped:
        groups = []
        for t in items:
            if t.startswith('"') and t.endswith('"'):
                ft = _fts_term(t)
                if ft:
                    groups.append([ft])
                continue
            inner = t[1:-1].strip() if (t.startswith("(") and t.endswith(")")) else t.strip("()").strip()
            if not inner:
                continue
            if "|" in inner:
                alts = list(dict.fromkeys(ft for alt in _split_alts(inner)
                                          for ft in [_fts_term(alt)] if ft))
                if alts:
                    groups.append(alts)
            elif t.startswith("(") and t.endswith(")"):
                raw = re.findall(r'"[^"]+"|[\w\'-]+\*?', inner)
                kept = [w for w in raw if w.startswith('"') or (w.lower() not in STOP and not (len(w) == 1 and w.isalnum()))]
                alts = list(dict.fromkeys(ft for ft in (_fts_term(w) for w in (kept or raw)) if ft))
                if alts:
                    groups.append(alts)
            else:
                raw = re.findall(r'"[^"]+"|[\w\'-]+\*?', inner)
                kept = [w for w in raw if w.startswith('"') or (w.lower() not in STOP and not (len(w) == 1 and w.isalnum()))]
                for w in kept:
                    ft = _fts_term(w)
                    if ft:
                        groups.append([ft])
        if groups:
            rendered = [g[0] if len(g) == 1 else "(" + " OR ".join(g) + ")" for g in groups]
            primary = " AND ".join(rendered)
            flat_terms = list(dict.fromkeys(term for g in groups for term in g))
            fallback = " OR ".join(flat_terms) if len(groups) > 1 else None
            return primary, fallback, rendered
    return _flat_query(query, all_terms=all_terms), None, []


def _is_archive_path(path):
    low = path.lower()
    return "/archive/" in low or "/old/" in low or "/deprecated/" in low


def _run_fts_rows(c, fts_q, within, since_ts):
    return c.execute(
        "select d.path,d.mtime,d.sha,d.id,s.id,s.crumb,s.title,s.line "
        "from fts join secs s on s.id=fts.rowid join docs d on d.id=s.doc "
        "where fts match ? and d.path like ? and d.mtime>=? "
        f"order by bm25(fts,{','.join(map(str, BM25_W))}), d.path, s.line limit {SECTION_CAP}",  # ties: stable
        (fts_q, f"%{within}%", float(since_ts))).fetchall()


def _hydrate_snippets(c, fts_q, doc_secs, max_secs=2):
    """Hydrate (snippet, section_number) ONLY for the requested (doc_id, [(sid, crumb, title, line), ...]) pairs."""
    if not doc_secs:
        return {}
    doc_ids = list(dict.fromkeys(did for did, _ in doc_secs))
    ph_docs = ",".join("?" * len(doc_ids))
    min_sids = dict(c.execute(f"select doc, min(id) from secs where doc in ({ph_docs}) group by doc", doc_ids))
    sids = [sec[0] for _, secs in doc_secs for sec in secs[:max_secs]]
    snips = {}
    if fts_q and sids:
        ph_s = ",".join("?" * len(sids))
        try:
            snips = dict(c.execute(
                f"select rowid, snippet(fts,3,'«','»','…',18) from fts where fts match ? and rowid in ({ph_s})",
                [fts_q] + sids))
        except sqlite3.OperationalError:
            snips = {}
    out = {}
    for did, secs in doc_secs:
        base = min_sids.get(did, 0)
        for sid, crumb, title, line in secs[:max_secs]:
            out[sid] = (snips.get(sid, ""), (sid - base + 1) if base else 1)
    return out


def hydrate_doc_sections(c, entries, max_secs=2):
    """Hydrate snippets and section numbers in batches grouped by winning FTS query.
    entries: [(path, fts_q, doc_id, [(sid, crumb, title, line), ...])].
    Returns {path: [(crumb, title, line, snippet, number), ...]}.
    """
    by_q = collections.defaultdict(list)
    for path, fts_q, did, secs in entries:
        by_q[fts_q or ""].append((path, did, secs))
    out = {}
    for fts_q, items in by_q.items():
        info = _hydrate_snippets(c, fts_q, [(did, secs) for _, did, secs in items], max_secs=max_secs)
        for path, _, secs in items:
            hydrated = []
            for sid, crumb, title, line in secs:
                snip, num = info.get(sid, ("", 0))
                hydrated.append((crumb, title, line, snip, num))
            out[path] = hydrated
    return out


def _rank_raw(c, query, within="", since=None, all_terms=False):
    """Like rank(), but returns raw unhydrated rows + the FTS query that matched.
    Returns ([(path, mtime, n_section_hits, doc_id, [(sid, crumb, title, line), ...])], capped, used_fts_q).
    """
    within = within or ""
    primary, fallback, _ = parse_query(query, all_terms=all_terms)
    if not primary:
        return [], False, ""
    since_ts = datetime.datetime.combine(datetime.date.fromisoformat(since), datetime.time()).timestamp() \
        if since else 0
    rows, used_q = [], primary
    try:
        rows = _run_fts_rows(c, primary, within, since_ts)
    except sqlite3.OperationalError:
        safe = fallback or _flat_query(query, all_terms=False)
        if safe:
            try:
                rows = _run_fts_rows(c, safe, within, since_ts)
                used_q = safe
            except sqlite3.OperationalError:
                return [], False, ""
    if not rows and fallback:
        try:
            rows = _run_fts_rows(c, fallback, within, since_ts)
            used_q = fallback
        except sqlite3.OperationalError:
            return [], False, ""
    docs, active_shas, arch_shas = collections.OrderedDict(), set(), {}
    for path, mt, sha, did, sid, crumb, title, line in rows:
        if path not in docs:
            if _is_archive_path(path):
                if sha in active_shas or sha in arch_shas:
                    continue
                arch_shas[sha] = path
            else:
                prev_arch = arch_shas.pop(sha, None)
                if prev_arch is not None:
                    docs.pop(prev_arch, None)
                active_shas.add(sha)
            docs[path] = (mt, did, [])
        docs[path][2].append((sid, crumb, title, line))
    return [(p, mt, len(ss), did, ss) for p, (mt, did, ss) in docs.items()], len(rows) == SECTION_CAP, used_q


def rank(c, query, within="", since=None, all_terms=False, hydrate_top=50):
    """Ranked documents for one wording: [(path, mtime, n_section_hits, [(crumb, title, line, snippet, number)])]
    plus whether the section cap was reached. A document ranks by its best section.
    hydrate_top limits snippet/section-number hydration to the top N docs (0 skips hydration; None hydrates all).
    """
    raw, capped, used_q = _rank_raw(c, query, within, since, all_terms)
    limit = len(raw) if hydrate_top is None else max(0, int(hydrate_top))
    hyd = hydrate_doc_sections(c, [(p, used_q, did, ss) for p, _, _, did, ss in raw[:limit]]) if limit and raw else {}
    out = []
    for p, mt, n, _, ss in raw:
        if p in hyd:
            out.append((p, mt, n, hyd[p]))
        else:
            out.append((p, mt, n, [(crumb, title, line, "", 0) for _, crumb, title, line in ss]))
    return out, capped


def _is_structured_only_queries(queries):
    """True when every non-operator token in `queries` is a structured ID, code, exact literal, or negation."""
    tokens = []
    for q in queries:
        for tok in re.findall(r'-?"[^"]+"|[^\s()|]+', q or ""):
            if tok.lower() in ("and", "or", "not"):
                continue
            tokens.append(tok)
    if not tokens:
        return False
    for tok in tokens:
        if _RARE_ID_RE.search(tok):
            continue
        if tok.startswith('"') or tok.startswith("-"):
            continue
        if "_" in tok or any(ch.isdigit() for ch in tok):
            continue
        return False
    return True


def rank_many(c, queries, within="", since=None, all_terms=False, hydrate_top=30, semantic=True):
    """Several wordings of one question, fused by reciprocal rank: score = sum of mult / (RRF_K + rank).
    A document several wordings agree on beats one that a single wording ranks high; data files are
    downweighted per wording unless that wording contains a data filename, snake_case field, or dotted key.
    When the optional local semantic sidecar is enabled & built (and `all_terms` is False), fuses
    `alpha * dense_rrf` over prose docs.
    Returns [(path, mtime, n_hits, sections, score, [(wording index, rank)])] and the cap flag.
    """
    ensure_docs(c)
    within = within or ""
    score, raw_lex, rare_bonus = collections.Counter(), collections.Counter(), collections.Counter()
    best, hit_by, capped = {}, collections.defaultdict(list), False
    stale_mult = float(CFG.data.get("stale_demote", 1.0))
    stale_paths = set()
    if stale_mult != 1.0:
        try:
            stale_paths = {p for (p, st) in c.execute(
                "select d.path, m.status from doc_meta m join docs d on d.id=m.doc "
                "where m.status is not null"
            ) if st in STALE_STATUSES}
        except sqlite3.OperationalError:
            stale_paths = set()
    def _dd_mult(p, demote_flag):
        if demote_flag and kind_of(p) == "data" and not _is_prose_json(p):
            return DATA_DEMOTE
        return 1.0
    for qi, q in enumerate(queries):
        demote = not wants_data([q])
        ranked, cap, used_q = _rank_raw(c, q, within, since, all_terms)
        capped |= cap
        for r, (path, mt, n, did, ss) in enumerate(ranked, 1):
            mult = _dd_mult(path, demote)
            if path in stale_paths:
                mult *= stale_mult
            rrf = 1.0 / (RRF_K + r)
            raw_lex[path] += rrf
            score[path] += mult * rrf
            hit_by[path].append((qi, r))
            if path not in best or r < best[path][0]:
                best[path] = (r, mt, n, did, ss, used_q)
    # Rare structured-ID & explicit filename exact boost: a needle-in-a-haystack ID or named file
    # (matching <= rare_id_max_docs) bypasses DATA_DEMOTE so spreadsheets/PDFs/memos surface cleanly.
    rare_cap = int(CFG.data.get("rare_id_max_docs", 10))
    if rare_cap > 0:
        id_toks = list(dict.fromkeys(m.group(0) for q in queries for m in _RARE_ID_RE.finditer(q)))[:6]
        for id_tok in id_toks:
            id_q = f'"{id_tok}"'
            id_ranked, _, _ = _rank_raw(c, id_q, within, since, all_terms=False)
            if 1 <= len(id_ranked) <= rare_cap:
                for r, (path, mt, n, did, ss) in enumerate(id_ranked, 1):
                    rrf = 1.0 / (RRF_K + r)
                    rare_bonus[path] += rrf
                    mult = stale_mult if path in stale_paths else 1.0
                    score[path] += mult * rrf
                    if path not in best or r < best[path][0]:
                        best[path] = (r, mt, n, did, ss, id_q)
        fn_toks = list(dict.fromkeys(m.group(1) for q in queries for m in _NAMED_FILE_RE.finditer(q)))[:6]
        since_ts = datetime.datetime.combine(datetime.date.fromisoformat(since), datetime.time()).timestamp() \
            if since else 0
        for fn in fn_toks:
            fn_fts = f'path:"{re.sub(r"[^A-Za-z0-9]+", " ", fn).strip()}"'
            if fn_fts == 'path:""':
                continue
            try:
                fn_rows = _run_fts_rows(c, fn_fts, within, since_ts)
            except sqlite3.OperationalError:
                continue
            fn_docs = collections.OrderedDict()
            for path, mt, sha, did, sid, crumb, title, line in fn_rows:
                fn_docs.setdefault(path, (mt, did, []))[2].append((sid, crumb, title, line))
            if 1 <= len(fn_docs) <= rare_cap:
                for r, (path, (mt, did, ss)) in enumerate(fn_docs.items(), 1):
                    rrf = 1.0 / (RRF_K + r)
                    rare_bonus[path] += rrf
                    mult = stale_mult if path in stale_paths else 1.0
                    score[path] += mult * rrf
                    if path not in best or r < best[path][0]:
                        best[path] = (r, mt, len(ss), did, ss, fn_fts)
    # Zero-lexical structured-ID/code guard: suppress dense-only injection on absent IDs/literals.
    if not score and _is_structured_only_queries(queries):
        return [], capped
    # Optional decoupled local semantic RRF fusion (prose-only doc / section MaxSim embeddings).
    if semantic and not all_terms:
        from . import semantic as SEM
        if SEM.is_active():
            sem_cfg = SEM.config()
            alpha = sem_cfg["alpha"]
            min_cos = float(sem_cfg.get("min_cos", 0.25))
            den_k = max(1, int(sem_cfg.get("dense_rrf_k", 60)))
            lex_gate = str(sem_cfg.get("lex_gate", "auto")).lower()
            if lex_gate == "auto":
                lex_gate = "adaptive"
            den = SEM.rank_queries(queries, within=within, since=since, k=RRF_K)
            if den:
                # Preserve normalized multi-wording lexical margins instead of flattening to rank-only RRF.
                n_q = max(1, len(queries))
                lex_top = raw_lex.most_common(400)
                lex_rrf = {p: sc / n_q for p, sc in lex_top}
                den_ranks = {}
                den_cos = {}
                top_den_cos = -1.0
                for r, item in enumerate(den[:400], 1):
                    if len(item) >= 3:
                        p, _ds, mc = item[0], item[1], float(item[2])
                        den_cos[p] = mc
                        if mc > top_den_cos:
                            top_den_cos = mc
                    else:
                        p, _ds = item[0], item[1]
                    den_ranks[p] = r
                demote_all = not wants_data(queries)
                # Confidence-gated fusion (adaptive alpha or protected lexical #1).
                alpha_eff = alpha
                lex1_p = None
                if lex_gate in ("adaptive", "protect") and lex_rrf:
                    lex_eff = []
                    for p, lsc in lex_rrf.items():
                        s_m = stale_mult if p in stale_paths else 1.0
                        m_p = s_m
                        if demote_all and p not in rare_bonus:
                            m_p *= _dd_mult(p, True)
                        lex_eff.append((lsc * m_p + rare_bonus.get(p, 0.0) * s_m, p))
                    lex_eff.sort(reverse=True)
                    s1, p1 = lex_eff[0]
                    s2 = lex_eff[1][0] if len(lex_eff) > 1 else 0.0
                    p1_trusted = (p1 not in stale_paths) and (kind_of(p1) != "data" or p1 in rare_bonus or _is_prose_json(p1))
                    if p1_trusted and s1 > 0:
                        lex1_p = p1
                        if lex_gate == "adaptive":
                            ratio = s1 / max(s2, 1e-9)
                            lex1_cos = den_cos.get(p1, 0.0)
                            has_den_edge = (top_den_cos >= 0.0) and ((top_den_cos - lex1_cos) >= 0.12)
                            n_r1 = sum(1 for _, rr in hit_by.get(p1, ()) if rr == 1)
                            strong_consensus = (ratio >= 1.20) or (
                                len(hit_by.get(p1, ())) >= max(2, (len(queries) + 1) // 2) and n_r1 >= 1
                            )
                            if strong_consensus and not has_den_edge:
                                alpha_eff = alpha * 0.4
                den_rrf = {
                    p: (alpha_eff * min(1.0, max(0.0, den_cos[p] - 0.20) * 5.0) if p in den_cos else alpha_eff) / (den_k + r)
                    for p, r in den_ranks.items()
                }
                fused = collections.Counter()
                for p in set(lex_rrf) | set(den_rrf):
                    if p not in best and p in den_cos and den_cos[p] < min_cos:
                        continue
                    s_mult = stale_mult if p in stale_paths else 1.0
                    mult = s_mult
                    if demote_all and p not in rare_bonus:
                        mult *= _dd_mult(p, True)
                    rb = rare_bonus.get(p, 0.0) * s_mult
                    fused[p] = (lex_rrf.get(p, 0.0) + den_rrf.get(p, 0.0)) * mult + rb
                if lex_gate == "protect" and lex1_p is not None and lex1_p in fused:
                    p1_score = fused[lex1_p]
                    p1_cos = den_cos.get(lex1_p, 0.0)
                    blocked = [
                        (fsc, p) for p, fsc in fused.items()
                        if p != lex1_p and fsc > p1_score and (den_cos.get(p, 0.0) - p1_cos) < 0.12
                    ]
                    if blocked:
                        blocked.sort(reverse=True)
                        for idx_b, (_fsc, p) in enumerate(blocked):
                            fused[p] = p1_score - 1e-9 * (idx_b + 1)
                # Preserve lexical tail beyond top 400
                for p, sc in score.items():
                    if p not in fused:
                        fused[p] = sc * 1e-6
                # Preserve rare_bonus docs outside top 400 lex_top and dense list
                for p, rb_raw in rare_bonus.items():
                    if p not in lex_rrf and p not in den_rrf:
                        s_mult = stale_mult if p in stale_paths else 1.0
                        fused[p] = score.get(p, 0.0) * 1e-6 + rb_raw * s_mult
                score = fused
    ordered = score.most_common()
    limit = len(ordered) if hydrate_top is None else max(0, int(hydrate_top))
    lex_to_hyd = [
        (p, best[p][5], best[p][3], best[p][4])
        for p, _ in ordered[:limit] if p in best
    ]
    hyd = hydrate_doc_sections(c, lex_to_hyd) if lex_to_hyd else {}
    out = []
    for pos, (p, sc) in enumerate(ordered):
        if p in best:
            _, mt, n, _, ss, _ = best[p]
            secs = hyd[p] if p in hyd else [(crumb, title, line, "", 0) for _, crumb, title, line in ss]
            out.append((p, mt, n, secs, sc, hit_by[p]))
        else:
            # Semantic-only hit (no lexical section match): hydrate first section when inside hydrate_top
            row = c.execute("select id, mtime from docs where path=?", (p,)).fetchone()
            if not row:
                continue
            did, mt = row
            if pos < limit:
                srow = c.execute(
                    "select s.crumb, s.title, s.line, substr(f.body, 1, 200) "
                    "from secs s left join fts f on f.rowid=s.id where s.doc=? order by s.id limit 1",
                    (did,),
                ).fetchone()
                secs = [(srow[0], srow[1], srow[2], " ".join((srow[3] or "").split())[:180], 1)] if srow else []
            else:
                secs = []
            out.append((p, mt, 0, secs, sc, []))
    return out, capped


def short(path):
    """Path relative to the root that holds it, prefixed with that root's folder name."""
    r = root_of(path + "/")
    return (os.path.basename(r.rstrip("/")) + path[len(r.rstrip("/")):]) if r else path.replace(HOME, "~")


def group(path):
    """The area a document belongs to, for the 'next best, by area' summary: root plus two folders."""
    parts = short(path).split("/")
    return "/".join(parts[:3] if len(parts) > 3 else parts[:-1]) or parts[0]


# ---------- recency: when a unit of work last changed on disk ----------

_ACTIVITY = {}


def folder_activity(d, cap=5000):
    """(newest mtime, file count, capped?) over a folder's subtree, counting every file on disk (not only
    indexed documents) and the folders themselves: a folder's mtime moves whenever a file is added or removed,
    so big output folders still register when the walk is capped."""
    if d in _ACTIVITY:
        return _ACTIVITY[d]
    newest, files, seen, stack = 0.0, 0, 0, [d]
    while stack and seen < cap:
        cur = stack.pop()
        try:
            newest = max(newest, os.stat(cur).st_mtime)
        except OSError:
            continue
        for e in _scan(cur):
            seen += 1
            if e.name.startswith("."):
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    if e.name not in CFG.data["skip_dir_names"]:
                        stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    files += 1
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
            except OSError:
                pass
    _ACTIVITY[d] = (newest, files, bool(stack))
    return _ACTIVITY[d]


def thread_activity(path):
    """Last change in the document's own unit of work, or None when that unit is a root or a shelf of many
    folders (a root is always recently active, so its date says nothing about this document)."""
    t = thread_of(path)
    if _is_container(t):
        return None
    return t, folder_activity(t)


def day(ts):
    return str(datetime.date.fromtimestamp(ts))


# ---------- threads ----------

_SUBDIRS = {}


def _is_container(d):
    """A root (or above), or a folder that holds many sibling folders (a shelf of experiments, specs, ...)."""
    if d.rstrip("/") in {r.rstrip("/") for r in CFG.roots} or d == os.path.dirname(d) or not root_of(d + "/"):
        return True
    if d not in _SUBDIRS:
        _SUBDIRS[d] = sum(1 for e in _scan(d) if e.is_dir() and not e.name.startswith("."))
    return _SUBDIRS[d] > CFG.data["container_subdirs"]


def thread_of(path):
    """The unit of work a document belongs to: the highest folder above it that sits directly inside a
    container. `shelf/one-experiment/sub/REPORT.md` → `shelf/one-experiment`."""
    d = os.path.dirname(path)
    while not _is_container(d) and not _is_container(os.path.dirname(d)):
        d = os.path.dirname(d)
    return d
