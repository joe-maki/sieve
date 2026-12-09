"""Tools: runnable scripts and shared modules as their own nodes, with the edges that only code shows.

A runnable script (a `.sh`, or a file with a shebang or a `__main__` block) or a Python module becomes a `tool` node
when it qualifies by any of:
- **cited**: a document outside the script's own folder names its path (sieve's link table);
- **entry point**: a manifest declares it (`[project.scripts]` in pyproject.toml, `bin` in package.json);
- **tool folder**: it sits in a folder listed in `cartographer.tool_dirs` (such as ~/bin);
- **imported**: Python code in another unit imports it;
- **copied**: the same file contents sit in another unit.
How often it was run is never a requirement (chat transcripts are swept after 30 days; old tools still count).
Runs captured from transcripts (runs.py) are added to a tool's metadata.

Edges added here (all EXTRACTED): `imports` (Python import, resolved through the importing file's folder and
literal `sys.path` entries), `wraps` (a tool-folder wrapper → the path it runs), `wasDerivedFrom` (PROV: a copy →
the oldest file with the same contents). Nothing is executed: code is read with `ast` and regular expressions.
"""
import ast, collections, hashlib, json, math, os, re

from .. import core
from . import units as U

SCRIPT_EXTS = (".py", ".sh", ".bash", ".zsh")
SKIP_NAMES = re.compile(r"^(test_.*|.*_test|conftest|setup|__init__)\.py$|(\.bak|\.orig|~)(\b|$)|\.bak-")
HOME_RE = re.compile(r"(?:\$\{HOME\}|\$HOME|~)(/[^\s\"'`:;|&(){}$<>]+)")
ABS_RE = re.compile(r"(?<![\w$~.:/])(/[\w@+.-][^\s\"'`:;|&(){}$<>]*)")    # ends outside every unit drop out
MAX_BYTES = 1_000_000
MIN_COPY_BYTES = 200


class Script:
    __slots__ = ("path", "unit", "runnable", "label", "text", "imports", "syspath", "sha", "mtime", "lang")

    def __init__(self, path, unit):
        self.path, self.unit = path, unit
        self.runnable, self.label, self.text = False, None, ""
        self.imports, self.syspath, self.sha, self.mtime, self.lang = [], [], None, None, None


def _read(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _expand(s):
    s = s.replace("${HOME}", "~").replace("$HOME", "~")
    return os.path.normpath(core.HOME + s[1:] if s == "~" or s.startswith("~/") else s)


def _py_facts(sc):
    """Label (docstring or argparse description), imports with line numbers, literal sys.path entries."""
    try:
        tree = ast.parse(sc.text)
    except (SyntaxError, ValueError):
        return
    doc = ast.get_docstring(tree)
    if doc:
        sc.label = doc.strip().splitlines()[0][:120]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            sc.imports += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            sc.imports.append((node.module, node.lineno))
            sc.imports += [(f"{node.module}.{a.name}", node.lineno) for a in node.names]
        elif isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
            if name in ("insert", "append") and isinstance(f, ast.Attribute) and \
                    getattr(getattr(f.value, "attr", None), "lower", lambda: "")() == "path":
                for a in node.args:
                    s = _const_path(a)
                    if s:
                        sc.syspath.append(s)
            elif name == "ArgumentParser" and not sc.label:
                for k in node.keywords:
                    if k.arg == "description" and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str):
                        sc.label = k.value.value.strip().splitlines()[0][:120] if k.value.value.strip() else None


def _const_path(node):
    """A literal path argument: "…", os.path.expanduser("…"), Path("…"), str(Path("…")), Path("…").expanduser()."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _expand(node.value) if node.value.startswith(("/", "~", "$HOME")) else None
    if isinstance(node, ast.Call):
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
        if name in ("expanduser", "Path", "str", "abspath", "realpath", "normpath") and node.args:
            return _const_path(node.args[0])
        if name == "expanduser" and isinstance(node.func, ast.Attribute):
            return _const_path(node.func.value)
    return None


def _sh_label(text):
    for ln in text.splitlines()[1:8]:
        s = ln.strip()
        if s.startswith("#") and len(s) > 3:
            return s.lstrip("#").strip()[:120]
        if s and not s.startswith("#"):
            break
    return None


def scan(units, roots, skip_names, own_dirs, ignore, tool_dirs):
    """Every script under the roots and the tool folders, assigned to its deepest unit. Vendored clones and data
    folders are left out."""
    resolve = U.Resolver(units)
    pruned = {p for p, u in units.items() if u.kind in ("vendored", "data")}
    out = {}
    for root in list(roots) + list(tool_dirs):
        if not os.path.isdir(root):
            continue
        for dp, dn, fn in os.walk(root):
            dn[:] = [d for d in dn if d not in skip_names and not d.startswith(".")
                     and os.path.join(dp, d) not in own_dirs and os.path.join(dp, d) not in pruned
                     and not ignore(os.path.join(dp, d))]
            for f in fn:
                p = os.path.join(dp, f)
                in_tooldir = root in tool_dirs
                if SKIP_NAMES.search(f) or ignore(p):
                    continue
                if not f.endswith(SCRIPT_EXTS) and not (in_tooldir and os.access(p, os.X_OK)):
                    continue
                u = resolve(p)
                if u is None:
                    continue
                text = _read(p)
                if text is None:
                    continue
                sc = Script(p, u)
                sc.text = text
                sc.lang = "python" if f.endswith(".py") or text.startswith("#!") and "python" in text[:80] else "shell"
                sc.runnable = (not f.endswith(".py")) or text.startswith("#!") or \
                    ("__name__" in text and "__main__" in text) or f == "__main__.py"
                if sc.lang == "python":
                    _py_facts(sc)
                else:
                    sc.label = _sh_label(text)
                st = os.stat(p)
                sc.mtime = st.st_mtime
                sc.sha = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest() if len(text) >= MIN_COPY_BYTES else None
                out[p] = sc
    return out


def entry_points(units):
    """{script path: [entry name, ...]} from pyproject.toml [project.scripts] and package.json bin, read from the
    folders of project, repo and package units. pyproject is read with a regular expression (no tomllib in 3.9)."""
    out = collections.defaultdict(list)
    for p, u in units.items():
        if u.kind not in ("project", "repo", "package"):
            continue
        pp = os.path.join(p, "pyproject.toml")
        text = _read(pp) if os.path.exists(pp) else None
        if text:
            m = re.search(r"^\[project\.scripts\]\s*\n(.*?)(?=^\[|\Z)", text, re.M | re.S)
            for name, target in re.findall(r'^\s*([\w.-]+)\s*=\s*["\']([\w.]+)(?::[\w.]+)?["\']', m.group(1) if m else "", re.M):
                mod = target.replace(".", "/")
                for base in (os.path.join(p, "src"), p):
                    for cand in (mod + ".py", os.path.join(mod, "__main__.py"), os.path.join(mod, "__init__.py")):
                        f = os.path.join(base, cand)
                        if os.path.exists(f):
                            out[f].append(name)
                            break
        pj = os.path.join(p, "package.json")
        text = _read(pj) if os.path.exists(pj) else None
        if text:
            try:
                b = json.loads(text).get("bin")
            except (ValueError, AttributeError):
                b = None
            items = {os.path.basename(p): b} if isinstance(b, str) else (b if isinstance(b, dict) else {})
            for name, rel in items.items():
                if isinstance(rel, str):
                    out[os.path.normpath(os.path.join(p, rel))].append(name)
    return out


def _resolve_import(mod, dirs):
    parts = mod.split(".")
    for d in dirs:
        base = os.path.join(d, *parts)
        for f in (base + ".py", os.path.join(base, "__init__.py")):
            if os.path.isfile(f):
                return f
    return None


def detect(units, conn, roots, skip_names, own_dirs, ignore, tool_dirs):
    """Add `tool` units (and a `tooldir` unit per tool folder) to `units` in place. Returns the extra edges
    {(src, dst, rel): edge} and a {tool path: metadata} map."""
    tool_dirs = [os.path.normpath(os.path.expanduser(d)) for d in tool_dirs]
    for d in tool_dirs:
        if os.path.isdir(d) and d not in units:
            units[d] = U.Unit(d, "tooldir", None, "tool folder (cartographer.tool_dirs)")
    scripts = scan(units, roots, skip_names, own_dirs, ignore, tool_dirs)
    reasons = collections.defaultdict(list)
    found = collections.defaultdict(list)           # (src, dst, rel) -> evidence

    # cited from outside the script's own folder
    cited = collections.defaultdict(set)
    for doc, line, target in conn.execute(
            "select d.path, l.line, l.target from links l join docs d on d.id = l.doc where l.target like '/%'"):
        t = os.path.normpath(target)
        if t in scripts and os.path.dirname(doc) != os.path.dirname(t):
            cited[t].add((doc, line))
    for p, c in cited.items():
        reasons[p].append(f"cited by {len(c)} docs outside its folder")

    for p, names in entry_points(units).items():
        if p in scripts:
            reasons[p].append("entry point " + ", ".join(sorted(set(names))))

    for p, sc in scripts.items():
        if any(p.startswith(d + os.sep) for d in tool_dirs):
            reasons[p].append("in a tool folder")

    # imports across units
    for p, sc in scripts.items():
        if not sc.imports:
            continue
        dirs = [os.path.dirname(p)] + sc.syspath
        for mod, line in sc.imports:
            f = _resolve_import(mod, dirs)
            if f and f != p and f in scripts and scripts[f].unit != sc.unit:
                found[(p, f, "imports")].append((p, line))
    for (_, f, _), _ in found.items():
        if "imported by another unit" not in reasons[f]:
            reasons[f].append("imported by another unit")

    # copies: same contents in different units; each copy points at the oldest
    by_sha = collections.defaultdict(list)
    for p, sc in scripts.items():
        if sc.sha and sc.runnable:
            by_sha[sc.sha].append(p)
    for ps in by_sha.values():
        if len({scripts[p].unit for p in ps}) < 2:
            continue
        ps = sorted(ps, key=lambda p: (scripts[p].mtime, p))
        for p in ps[1:]:
            if scripts[p].unit != scripts[ps[0]].unit:
                found[(p, ps[0], "wasDerivedFrom")].append((p, 1))
                for q in (p, ps[0]):
                    if "copied across units" not in reasons[q]:
                        reasons[q].append("copied across units")

    # wrappers in tool folders → the paths they run
    for p, sc in scripts.items():
        if not any(p.startswith(d + os.sep) for d in tool_dirs):
            continue
        for n, ln in enumerate(sc.text.splitlines()[:200], 1):
            if ln.lstrip().startswith("#"):
                continue
            for m in list(HOME_RE.finditer(ln)) + list(ABS_RE.finditer(ln)):
                raw = m.group(0)
                t = _expand(raw) if not raw.startswith("/") else os.path.normpath(raw)
                if os.path.exists(t) and t != p:
                    found[(p, t, "wraps")].append((p, n))

    # a module that only gets imported, or that a manifest runs as an entry point, counts without a __main__
    tools = {p for p in reasons if p in scripts and (scripts[p].runnable or any(
        r == "imported by another unit" or r.startswith("entry point") for r in reasons[p]))}
    meta = {}
    for p in sorted(tools):
        sc = scripts[p]
        parent = units[sc.unit]
        units[p] = U.Unit(p, "tool", parent.path, "; ".join(reasons[p]))
        parent.children.append(p)
        meta[p] = {"label": sc.label, "lang": sc.lang, "runnable": sc.runnable, "qualified_by": reasons[p],
                   "entry": next((r[len("entry point "):] for r in reasons[p] if r.startswith("entry point ")), None)}
    # edges: endpoints resolve to the deepest unit (a tool when the file is one). As with documents, each source
    # file spreads one unit of weight over the units it reaches (1/sqrt(k)), so a script with 20 imports doesn't
    # outweigh a document's link; pairs inside one unit's own subtree are structure, not relations.
    resolve = U.Resolver(units)

    def under(x, y):
        return x.startswith(y + os.sep)
    per_src = collections.defaultdict(dict)
    for (a, b, rel), ev in found.items():
        ra, rb = resolve(a), resolve(b)
        if ra is None or rb is None or ra == rb:
            continue
        ua, ub = scripts[a].unit if a in scripts else ra, units[rb].parent if units[rb].kind == "tool" else rb
        if ua == ub or under(ua, ub) or under(ub, ua):
            continue
        per_src[a].setdefault((ra, rb, rel), []).extend(ev)
    edges = {}
    for a, targets in per_src.items():
        w = 1.0 / math.sqrt(len({k[1] for k in targets}))
        mt = scripts[a].mtime if a in scripts else None
        for key, ev in targets.items():
            e = edges.setdefault(key, {"weight": 0.0, "n_docs": 0, "n_links": 0, "first": mt, "last": mt,
                                       "evidence": []})
            e["weight"] += w
            e["n_docs"] += 1
            e["n_links"] += len(ev)
            if mt is not None:
                e["first"], e["last"] = min(e["first"] or mt, mt), max(e["last"] or mt, mt)
            e["evidence"] = (e["evidence"] + ev)[:3]
    return edges, meta
