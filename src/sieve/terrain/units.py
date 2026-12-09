"""Units: which folders are projects, components, studies, vendored clones, containers or data, read from markers.

The rules follow the architecture-recovery practice of deciding units from structure first (ACDC-style
patterns): own version control or a package manifest makes a unit; a folder whose children are mostly dated
folders is a log of studies; a clone with no local commits is someone else's code. Folders deeper inside a
unit fold into it unless they carry their own marker or look like a sub-component.
"""
import os, re

MANIFESTS = {"pyproject.toml", "setup.py", "setup.cfg", "package.json", "Cargo.toml", "go.mod", "pom.xml",
             "build.gradle", "Gemfile", "composer.json", "deno.json", "Package.swift"}
README_RE = re.compile(r"^(readme|index|overview|handoff|plan|report)[^/]*\.(md|markdown|rst|txt|html)$", re.I)
DATED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([-_ ].*)?$")
DOC_EXTS = {".md", ".markdown", ".rst", ".org", ".txt", ".html"}
CODE_EXTS = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".sh", ".r", ".ipynb", ".sql", ".rb", ".go",
             ".rs", ".java", ".kt", ".swift", ".c", ".cc", ".cpp", ".h", ".scad", ".lua"}

# kinds that own the folders beneath them, and the kinds whose children are units of their own
OWNING = {"repo", "project", "package", "study", "component"}
CONTAINING = {"container", "log", "notes"}


class Unit:
    __slots__ = ("path", "kind", "parent", "why", "files", "readme", "children")

    def __init__(self, path, kind, parent, why, files=None, readme=False):
        self.path, self.kind, self.parent, self.why = path, kind, parent, why
        self.files, self.readme, self.children = files or {}, readme, []

    @property
    def name(self):
        return os.path.basename(self.path)


def _scan(path):
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:
        return []


def git_kind(gitpath):
    """'repo' for a repository with local commits, 'vendored' for a clone that was only ever pulled, checked
    out or reset (its reflog holds no commit). A .git file (worktree, submodule) counts as a repo."""
    if os.path.isfile(gitpath):
        return "repo", "git worktree or submodule"
    log = os.path.join(gitpath, "logs", "HEAD")
    try:
        with open(log, errors="replace") as fh:
            actions = [ln.split("\t", 1)[1].split(":", 1)[0].strip() for ln in fh if "\t" in ln]
    except OSError:
        return "repo", "git, no reflog"
    if any(a.startswith("commit") or a.startswith("merge") or a.startswith("cherry-pick") or a.startswith("rebase")
           for a in actions):
        return "repo", "git with local commits"
    if any(a.startswith("clone") for a in actions):
        return "vendored", "git clone with no local commits"
    return "repo", "git"


def _profile(entries):
    files = {"doc": 0, "code": 0, "data": 0}
    readme = False
    for e in entries:
        if not e.is_file() or e.name.startswith("."):
            continue
        ext = os.path.splitext(e.name)[1].lower()
        files["doc" if ext in DOC_EXTS else "code" if ext in CODE_EXTS else "data"] += 1
        readme = readme or bool(README_RE.match(e.name))
    return files, readme


def _is_notes(entries):
    """A folder of front-matter notes (one file = one note with a `name:`), such as an agent memory folder."""
    mds = [e for e in entries if e.is_file() and e.name.endswith(".md")]
    if len(mds) < 10:
        return False
    hits = 0
    for e in mds[:40]:
        try:
            with open(e.path, errors="replace") as fh:
                head = fh.read(400)
        except OSError:
            continue
        hits += head.startswith("---") and "\nname:" in head
    return hits >= 0.8 * min(len(mds), 40)


class Detector:
    def __init__(self, skip_names, max_depth=6, bulk=50, ignore=None, own_dirs=()):
        self.skip = set(skip_names)
        self.ignore = ignore or (lambda p: False)
        self.own = set(own_dirs)
        self.max_depth, self.bulk = max_depth, bulk
        self.units = {}

    def _subdirs(self, entries):
        return sorted((e for e in entries if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")
                       and e.name not in self.skip and e.path not in self.own and not self.ignore(e.path)),
                      key=lambda e: e.name)

    def _skipped_repos(self, entries, parent):
        """A folder sieve skips for indexing (say, a third-party clone) still exists: record it if it is a
        repository, without looking inside."""
        for e in sorted(entries, key=lambda e: e.name):
            if e.is_dir(follow_symlinks=False) and e.name in self.skip and not e.name.startswith(".") \
                    and os.path.exists(os.path.join(e.path, ".git")):
                kind, why = git_kind(os.path.join(e.path, ".git"))
                self._add(e.path, kind, parent, why + " (skipped for indexing)")

    def _wide_dataset(self, subdirs):
        """16+ subfolders, 80 % of which directly hold files of one non-document type (batch output, one folder
        per item). Mirrors sieve's own dataset rule."""
        if len(subdirs) < 16:
            return False
        has = {}
        for d in subdirs:
            for x in {os.path.splitext(e.name)[1].lower() for e in _scan(d.path) if e.is_file()}:
                has[x] = has.get(x, 0) + 1
        return any(x and x not in DOC_EXTS and x not in CODE_EXTS and k >= 0.8 * len(subdirs) for x, k in has.items())

    def run(self, roots):
        for r in roots:
            if os.path.isdir(r):
                self._visit(os.path.normpath(r), None, 0, 0)
        return self.units

    def _add(self, path, kind, parent, why, files=None, readme=False):
        u = Unit(path, kind, parent.path if parent else None, why, files, readme)
        self.units[path] = u
        if parent:
            parent.children.append(path)
        return u

    def _visit(self, path, parent, depth, inner):
        """inner = depth below the nearest owning unit (0 = the unit itself)."""
        entries = _scan(path)
        names = {e.name for e in entries}
        subdirs = self._subdirs(entries)
        files, readme = _profile(entries)
        pk = parent.kind if parent else None
        kind = why = None

        if ".git" in names:
            kind, why = git_kind(os.path.join(path, ".git"))
        elif names & MANIFESTS:
            m = sorted(names & MANIFESTS)[0]
            kind, why = ("package", f"manifest {m} inside a unit") if pk in OWNING else ("project", f"manifest {m}")
        elif pk == "study":                  # a study is a leaf: only its own repo or package is a unit
            pass
        elif pk in CONTAINING and DATED_RE.match(os.path.basename(path)):
            kind, why = "study", "dated folder in a log"
        elif pk not in OWNING and _is_notes(entries):
            kind, why = "notes", "folder of front-matter notes"
        elif len(subdirs) >= 3 and sum(bool(DATED_RE.match(d.name)) for d in subdirs) >= 0.5 * len(subdirs):
            kind, why = "log", "mostly dated subfolders"
        elif files["data"] >= self.bulk and files["doc"] + files["code"] <= 3:
            kind, why = "data", f"{files['data']} data files, few docs"
        elif self._wide_dataset(subdirs):
            kind, why = "data", f"{len(subdirs)} subfolders of one file type"
        elif parent is None:
            kind, why = "container", "root without version control or manifest"
        elif pk in CONTAINING:
            if files["doc"] + files["code"] + files["data"] == 0 and not subdirs:
                return
            kind, why = "project", f"child of a {pk}"
        elif pk != "study" and ((inner == 1 and (readme or files["doc"] >= 3 or files["code"] >= 3))
                                or (inner == 2 and readme)):
            kind, why = "component", ("own summary doc" if readme else "own docs or code") + f", {inner} below its unit"

        if kind is None:                       # folds into the parent unit; still look deeper for markers
            if parent is not None:
                self._skipped_repos(entries, parent)
            if depth < self.max_depth:
                for d in subdirs:
                    self._visit(d.path, parent, depth + 1, inner + 1)
            return
        u = self._add(path, kind, parent, why, files, readme)
        if kind == "notes":
            for e in sorted((e for e in entries if e.is_file() and e.name.endswith(".md")), key=lambda e: e.name):
                self._add(e.path, "note", u, "note file")
            return
        if kind in ("vendored", "data") or depth >= self.max_depth:
            return
        self._skipped_repos(entries, u)
        for d in subdirs:
            self._visit(d.path, u, depth + 1, 1)


def detect(roots, skip_names, max_depth=6, bulk=50, ignore=None, own_dirs=()):
    return Detector(skip_names, max_depth, bulk, ignore, own_dirs).run(roots)


class Resolver:
    """Maps any path to the deepest unit that holds it (longest prefix, cached)."""

    def __init__(self, units):
        self.units = units
        self.cache = {}

    def __call__(self, path):
        p = os.path.normpath(path)
        seen = []
        while p and p not in self.units and p not in self.cache:
            seen.append(p)
            q = os.path.dirname(p)
            if q == p:
                p = None
                break
            p = q
        hit = None if not p else (p if p in self.units else self.cache[p])
        for s in seen:
            self.cache[s] = hit
        return hit

    def ancestors(self, path):
        out = []
        u = self.units.get(path)
        while u and u.parent:
            out.append(u.parent)
            u = self.units.get(u.parent)
        return out
