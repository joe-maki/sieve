"""sieve: find, rank and trace your working documents. Local only: no model, no network.

  sieve init FOLDER [FOLDER ...]       write a config that indexes these folders, then build
  sieve add-root FOLDER                index one more folder
  sieve find "wording" ["other wording" ...] [-n 15] [--in PATH_PART] [--since YYYY-MM-DD] [--all-terms]
  sieve cast "wording" ... --out FILE.json [-n 60]     candidates + lineage + threads, as JSON
  sieve lineage FILE                   what it cites, what cites it, data beside it, status words
  sieve tree FILE / sieve show FILE LINE
  sieve build [--full] / sieve stats / sieve doctor
  sieve install-skill [--project DIR]  install the Claude Code skill (default: ~/.claude/skills/sieve)

Matching is by word. Give several wordings of one question: results are fused by reciprocal rank, so
documents that several wordings agree on rise. See README.md.
"""
import argparse, collections, datetime, json, os, shutil, sqlite3, sys
from pathlib import Path

from . import core
from .formats import doc_sections

SKILL_SRC = Path(__file__).resolve().parent / "skill"


def cmd_init(a):
    cfg = core.CFG
    if cfg.path.exists() and not a.force:
        raise SystemExit(f"sieve: {cfg.path} exists. Use `sieve add-root FOLDER`, edit it, or pass --force.")
    roots = [os.path.abspath(os.path.expanduser(r)) for r in a.folders]
    missing = [r for r in roots if not os.path.isdir(r)]
    if missing:
        raise SystemExit(f"sieve: not a folder: {', '.join(missing)}")
    cfg.data["roots"] = roots
    cfg.save()
    print(f"wrote {cfg.path}\n  roots: {', '.join(roots)}\n  index: {cfg.index}\n  reports: {cfg.reports_dir}")
    cfg = core.reload()
    if not a.no_build:
        c, _ = core.connect()
        core.build(c)


def cmd_add_root(a):
    cfg = core.CFG
    r = os.path.abspath(os.path.expanduser(a.folder))
    if not os.path.isdir(r):
        raise SystemExit(f"sieve: not a folder: {r}")
    if r in cfg.roots:
        print(f"already a root: {r}")
        return
    cfg.data["roots"] = cfg.data["roots"] + [r]
    cfg.save()
    print(f"added {r} to {cfg.path}; run `sieve build` (or any `find`) to index it")


def cmd_find(c, a):
    ranked, capped = core.rank_many(c, a.queries, a.within, a.since, a.all_terms)
    multi = len(a.queries) > 1
    for path, mt, hits, ss, sc, by in ranked[:a.n]:
        which = f", wordings {','.join(str(q + 1) for q, _ in by)}" if multi else ""
        print(f"\n{path.replace(core.HOME, '~')}  ({datetime.date.fromtimestamp(mt)}, {hits} section hits{which})")
        print(f"   [{core.tag(core.lineage(c, path))}]")
        for crumb, title, line, snip in ss[:2]:
            print(f"   :{line}  {(crumb + ' > ') if crumb else ''}{title}"[:200])
            print("      " + " ".join(snip.split())[:260])
    shown = {r[0] for r in ranked[:a.n]}
    rest = collections.Counter(core.group(r[0]) for r in ranked[:200] if r[0] not in shown)
    print(f"\n{len(ranked)} documents matched{' (section cap reached)' if capped else ''}, "
          f"{min(a.n, len(ranked))} shown. Next best (to rank 200), by area; narrow with --in:")
    for g, k in rest.most_common(25):
        print(f"   {k:4d}  {g}")


def cmd_cast(c, a):
    out = core.cast(c, a.queries, a.n, a.within, a.since)
    Path(a.out).expanduser().write_text(json.dumps(out, indent=1))
    print(f"{len(out['candidates'])} candidates in {len(out['threads'])} threads → {a.out}")
    for g in out["threads"][:30]:
        roles = ", ".join(f"{k} {v}" for k, v in g["roles"].items())
        print(f"  thread {g['thread']:3d}  best #{min(g['members']):<3d} {len(g['members']):3d} docs  "
              f"{roles:30s} {core.short(g['folder'])}")


def cmd_lineage(c, path):
    lin = core.lineage(c, path)
    print(f"{core.short(path)}\n  {core.tag(lin)}")
    if lin["chain_to_data"] and lin["hops_to_data"]:
        print("  path to data: " + " → ".join(core.short(p) for p in lin["chain_to_data"]))
    for k in ("data", "doc", "code", "dir", "other"):
        v = lin["cites"].get(k, [])
        if v:
            print(f"  cites {k} ({len(v)}):")
            for t in v[:12]:
                print(f"     {core.short(t)}")
            if len(v) > 12:
                print(f"     … {len(v) - 12} more")
    if lin["beside_data"]:
        print(f"  data beside it ({lin['beside'].get('data', 0)}): " +
              ", ".join(os.path.relpath(p, os.path.dirname(path)) for p in lin["beside_data"][:10]))
    if lin["cited_by"]:
        print(f"  cited by ({len({p for p, _, _ in lin['cited_by']})} docs):")
        for p, n, _ in lin["cited_by"][:12]:
            print(f"     {core.short(p)}:{n}")
    for label, rows in (("status words here", [(path, n, t) for n, t in lin["status_here"]]),
                        ("status words where cited", lin["status_in_citing"])):
        if rows:
            print(f"  ⚑ {label}:")
            for p, n, t in rows[:6]:
                print(f"     {core.short(p)}:{n}  {t[:150]}")


def cmd_doctor():
    cfg, ok = core.CFG, True
    print(f"python {sys.version.split()[0]} · sqlite {sqlite3.sqlite_version}")
    try:
        sqlite3.connect(":memory:").execute("create virtual table t using fts5(x, tokenize='porter unicode61')")
        print("  FTS5 with porter stemming: ok")
    except sqlite3.OperationalError as e:
        ok = False
        print(f"  FTS5: MISSING ({e}). Use a Python whose sqlite3 has FTS5 (python.org, Homebrew and uv builds do).")
    print(f"config: {cfg.path} {'(exists)' if cfg.path.exists() else '(MISSING: run `sieve init FOLDER ...`)'}")
    ok &= cfg.path.exists()
    for r in cfg.roots:
        print(f"  root {r} {'' if os.path.isdir(r) else '(MISSING)'}")
    print(f"index: {cfg.index} {'(exists, %.0f MB)' % (cfg.index.stat().st_size / 1e6) if cfg.index.exists() else '(not built yet)'}")
    print(f"reports: {cfg.reports_dir}")
    for where in (Path.home() / ".claude" / "skills" / "sieve", Path.cwd() / ".claude" / "skills" / "sieve"):
        if (where / "SKILL.md").exists():
            print(f"skill: {where}")
    print("ok" if ok else "problems above")


def cmd_install_skill(a):
    dest = (Path(a.project).expanduser() / ".claude" / "skills" / "sieve") if a.project \
        else Path.home() / ".claude" / "skills" / "sieve"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(SKILL_SRC, dest)
    print(f"installed the sieve skill to {dest}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sieve", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    i = sp.add_parser("init", help="write a config for these folders and build the index")
    i.add_argument("folders", nargs="+"); i.add_argument("--force", action="store_true")
    i.add_argument("--no-build", action="store_true")
    r = sp.add_parser("add-root", help="index one more folder"); r.add_argument("folder")
    f = sp.add_parser("find", help="ranked documents for one or more wordings")
    f.add_argument("queries", nargs="+"); f.add_argument("-n", type=int, default=15)
    f.add_argument("--in", dest="within", default=""); f.add_argument("--all-terms", action="store_true")
    f.add_argument("--since")
    ca = sp.add_parser("cast", help="candidates + lineage + threads as JSON (sieve stages 1-2)")
    ca.add_argument("queries", nargs="+"); ca.add_argument("--out", required=True)
    ca.add_argument("-n", type=int, default=60); ca.add_argument("--in", dest="within", default="")
    ca.add_argument("--since")
    li = sp.add_parser("lineage", help="where a document sits relative to its evidence"); li.add_argument("file")
    t = sp.add_parser("tree", help="section outline with line numbers"); t.add_argument("file")
    s = sp.add_parser("show", help="the section holding a line"); s.add_argument("file"); s.add_argument("line", type=int)
    b = sp.add_parser("build", help="update the index"); b.add_argument("--full", action="store_true")
    sp.add_parser("stats", help="indexed documents by area")
    sp.add_parser("doctor", help="check the install")
    k = sp.add_parser("install-skill", help="install the Claude Code skill")
    k.add_argument("--project", help="install into PROJECT/.claude/skills instead of ~/.claude/skills")
    a = ap.parse_args(argv)

    if a.cmd == "init":
        return cmd_init(a)
    if a.cmd == "add-root":
        return cmd_add_root(a)
    if a.cmd == "doctor":
        return cmd_doctor()
    if a.cmd == "install-skill":
        return cmd_install_skill(a)
    if a.cmd in ("tree", "show"):
        fp = Path(a.file).expanduser()
        secs = doc_sections(str(fp), fp.read_text(errors="replace"))
        if a.cmd == "tree":
            for crumb, title, line, body in secs:
                print(f"{line:6d} {'  ' * (crumb.count(' > ') + 1 if crumb else 0)}{title}  [{len(body.split())}w]")
        else:
            print(max((x for x in secs if x[2] <= a.line), key=lambda x: x[2])[3])
        return
    c, writable = core.connect()
    if a.cmd == "build":
        if not writable:
            raise SystemExit(f"sieve: the index at {core.CFG.index} is not writable from here.")
        return core.build(c, a.full)
    if a.cmd == "stats":
        cnt = collections.Counter(core.group(p) for (p,) in c.execute("select path from docs"))
        print(sum(cnt.values()), "docs")
        for g, n in cnt.most_common(60):
            print(n, g)
        return
    core.refresh(c, writable)
    if a.cmd == "find":
        cmd_find(c, a)
    elif a.cmd == "cast":
        cmd_cast(c, a)
    elif a.cmd == "lineage":
        cmd_lineage(c, os.path.abspath(os.path.expanduser(a.file)))


if __name__ == "__main__":
    main()
