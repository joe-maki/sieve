"""cartographer: unit detection, edges, graph measures and the commands, on a small made-up workspace.
Run: python3 -m unittest discover tests"""
import contextlib, io, json, os, sqlite3, sys, tempfile, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import core  # noqa: E402
from sieve.cartographer import commands as TC, export as X, graph as G, judge as JD, runs as R, store as TS, \
    tools as T, units as U  # noqa: E402


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


def reflog(root, rel, actions):
    lines = [f"{'0' * 40} {'1' * 40} A <a@example.com> 1700000000 +0000\t{a}: x\n" for a in actions]
    write(root, f"{rel}/.git/logs/HEAD", "".join(lines))


class Workspace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = os.path.realpath(cls.tmp.name)
        ws = cls.ws = os.path.join(t, "ws")
        reflog(ws, "app", ["commit (initial)", "commit"])
        write(ws, "app/README.md", "# App\nUses [shared](../lib/README.md).\n")
        write(ws, "app/packages/core/package.json", "{}")
        write(ws, "app/docs/README.md", "# Docs\nSee ../../lab/2026-01-01-alpha-one/REPORT.md\n")
        reflog(ws, "vendor", ["clone"])
        write(ws, "vendor/README.md", "# someone else's code\n")
        reflog(ws, "Clone", ["clone"])                        # skipped for indexing, still a unit
        write(ws, "lib/pyproject.toml", "[project]\nname='lib'\n\n[project.scripts]\nlibcli = \"lib.cli:main\"\n")
        write(ws, "lib/src/lib/cli.py", '"""The lib command line."""\ndef main():\n    return 0\n')
        write(ws, "lib/README.md", "# Lib\n")
        write(ws, "lab/2026-01-01-alpha-one/REPORT.md", "# Alpha one\nresult 1, from `../../app/scripts/run_eval.py`\n")
        write(ws, "lab/2026-01-02-alpha-two/REPORT.md", "# Alpha two\nBuilds on ../2026-01-01-alpha-one/REPORT.md "
                                                       "and ../../lib/README.md\n")
        write(ws, "lab/2026-01-02-alpha-two/sub/deep/README.md", "# inside a study: not a unit\n")
        write(ws, "lab/2026-01-03-beta/REPORT.md", "# Beta\nalone\n")
        write(ws, "lab/2026-01-04-gamma/REPORT.md", "# Gamma\n")
        for i in range(10):
            stem = f"note_{i}"
            nxt = f"note-{(i + 1) % 10}"                    # hyphen vs underscore: still the same note
            write(ws, f"mem/{stem}.md", f"---\nname: {stem}\ndescription: d\n---\n\nsee [[{nxt}]]\n")
        # sieve's own outputs inside a root: the index's folder holds wide's run folders
        write(ws, "out/wide/run1/shelf.md", "# Shelf\n../../../lab/2026-01-03-beta/REPORT.md ../../../lib/README.md\n")
        # a generated listing copied into a study: carries the marker, so it is never indexed
        write(ws, "lab/2026-01-04-gamma/map.txt", f"# {core.GENERATED_MARK} (thread map)\n"
                                                  "../2026-01-03-beta/REPORT.md ../../lib/README.md\n")
        write(ws, "scratch/README.md", "# scratch\n../lab/2026-01-03-beta/REPORT.md\n")
        for i in range(25):                                   # a folder of records: data, by census
            write(ws, f"app/samples/s{i}.jsonl", "{}\n")
        # scripts: cited elsewhere (run_eval), imported across units (shared), copied (gamma's copy), an entry
        # point (lib's cli), a tool folder's wrapper (bin/mytool); lonely.py qualifies by nothing
        run_eval = '"""Run the eval over every case."""\nimport sys\n' + "# padding\n" * 30 + \
            'if __name__ == "__main__":\n    print(sys.argv)\n'
        write(ws, "app/scripts/run_eval.py", run_eval)
        write(ws, "lab/2026-01-04-gamma/run_eval_copy.py", run_eval)
        os.utime(os.path.join(ws, "app/scripts/run_eval.py"), (1600000000, 1600000000))   # the original is older
        write(ws, "app/scripts/lonely.py", '"""Never cited."""\nif __name__ == "__main__":\n    pass\n')
        write(ws, "app/scripts/shared.py", '"""Helpers the lab imports."""\ndef f():\n    return 1\n')
        write(ws, "lab/2026-01-02-alpha-two/analyze.py", f'import sys\nsys.path.insert(0, "{ws}/app/scripts")\n'
              'import shared\nif __name__ == "__main__":\n    shared.f()\n')
        os.chmod(write(t, "bin/mytool", '#!/bin/sh\n# mytool: runs the app\'s eval\n'
                                       'exec python3 "$HOME/ws/app/scripts/run_eval.py" "$@"\n'), 0o755)
        write(t, "bin/mytool.bak-2026-01-01", "#!/bin/sh\necho old\n")                   # a backup copy: never a tool
        # one transcript: a Bash call that runs two scripts (arguments are never stored)
        bash = {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command":
                "cd app && python3 -u scripts/run_eval.py --token SECRET123 | head; python3 -c 'print(1)'; "
                "mytool x; bash /tmp/throwaway.sh; python3 $TMPDIR/y.py"}}
        write(t, "transcripts/proj/s1.jsonl", json.dumps({"type": "assistant", "sessionId": "s1", "cwd": ws,
              "timestamp": "2026-01-05T10:00:00Z", "message": {"content": [bash]}}) + "\n")
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [ws], "index": os.path.join(ws, "out", "i.sqlite"),
                                          "skip_dir_names": core.DEFAULTS["skip_dir_names"] + ["Clone"],
                                          "routes_transcripts": [os.path.join(t, "transcripts", "*", "*.jsonl")],
                                          "cartographer": {"ignore": [os.path.join(ws, "scratch")],
                                                           "broadcasters": [os.path.join(ws, "lib")],
                                                           "tool_dirs": [os.path.join(t, "bin")],
                                                           "runs_store": os.path.join(t, "runs.jsonl")}}))
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        cls.t = t
        cls.learned = R.learn(show=lambda m: None)
        cls.store = os.path.join(t, "cartographer.json")
        cls.meta = TS.build(cls.c, out=cls.store, quiet=True)
        cls.db = TS.load(cls.store)
        cls.units = cls.db.nodes

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        core.reload()
        cls.tmp.cleanup()

    def kind(self, rel):
        return self.units.get(os.path.join(self.ws, rel), {}).get("kind")

    def test_kinds_from_markers(self):
        self.assertEqual(self.kind(""), None)                  # the root itself is keyed without a trailing sep
        self.assertEqual(self.units[self.ws]["kind"], "container")
        self.assertEqual(self.kind("app"), "repo")
        self.assertEqual(self.kind("app/packages/core"), "package")
        self.assertEqual(self.kind("app/docs"), "component")
        self.assertEqual(self.kind("vendor"), "vendored")
        self.assertEqual(self.kind("Clone"), "vendored")       # kept although sieve skips it for indexing
        self.assertEqual(self.kind("lib"), "project")
        self.assertEqual(self.kind("lab"), "log")
        self.assertEqual(self.kind("lab/2026-01-02-alpha-two"), "study")
        self.assertIsNone(self.kind("lab/2026-01-02-alpha-two/sub/deep"))   # a study is a leaf
        self.assertEqual(self.kind("mem"), "notes")
        self.assertEqual(self.kind("mem/note_3.md"), "note")

    def test_own_outputs_and_generated_files_stay_out(self):
        docs = {r[0] for r in self.c.execute("select path from docs")}
        self.assertFalse(any("/out/wide/" in d for d in docs))               # wide's runs folder: never indexed
        self.assertNotIn(os.path.join(self.ws, "lab/2026-01-04-gamma/map.txt"), docs)   # marked listing
        self.assertIn(os.path.join(self.ws, "lab/2026-01-04-gamma/REPORT.md"), docs)
        self.assertNotIn(os.path.join(self.ws, "out/wide"), self.units)

    def test_config_ignore_and_forced_broadcaster(self):
        self.assertNotIn(os.path.join(self.ws, "scratch"), self.units)
        ends = {x for e in self.db.edges for x in (e["source"], e["target"])}
        self.assertFalse(any(x.startswith(os.path.join(self.ws, "scratch")) for x in ends))
        lib = self.units[os.path.join(self.ws, "lib")]
        self.assertEqual((lib["flag"], lib["flag_why"]), ("broadcaster", "config: cartographer.broadcasters"))

    def test_not_broadcasters_overrides_the_rule(self):
        st = {"broadcaster": {"auto": True, "sd": 3.0, "floor": 20, "ratio": 10}, "broadcasters": [],
              "not_broadcasters": ["/x/eval*"]}
        edges = {("/x/eval", f"/x/n{i}"): {} for i in range(40)}
        edges.update({(f"/x/n{i}", f"/x/n{i + 1}"): {} for i in range(39)})
        self.assertEqual(TS.broadcaster_flags(st, edges, set()), {})
        st["not_broadcasters"] = []
        self.assertIn("auto:", TS.broadcaster_flags(st, edges, set())["/x/eval"])

    def test_top_rolls_components_into_their_repo(self):
        self.assertEqual(self.units[os.path.join(self.ws, "app/docs")]["top"], os.path.join(self.ws, "app"))
        self.assertEqual(self.units[os.path.join(self.ws, "lib")]["top"], os.path.join(self.ws, "lib"))

    def test_edges(self):
        rows = [e for e in self.db.edges if e["relation"] != "isPartOf"]
        pairs = {(os.path.relpath(e["source"], self.ws), os.path.relpath(e["target"], self.ws), e["metadata"]["level"])
                 for e in rows}
        self.assertIn(("lab/2026-01-02-alpha-two", "lab/2026-01-01-alpha-one", "top"), pairs)
        self.assertIn(("app/docs", "lab/2026-01-01-alpha-one", "unit"), pairs)
        self.assertIn(("app", "lab/2026-01-01-alpha-one", "top"), pairs)          # rolled up from app/docs
        self.assertIn(("mem/note_3.md", "mem/note_4.md", "unit"), pairs)          # [[note-4]] → note_4.md
        ev = [e["metadata"]["evidence"] for e in rows if e["relation"] == "references"]
        self.assertTrue(all(e and isinstance(e[0][1], int) for e in ev))          # path:line evidence on every edge

    def test_hop_and_units_print(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            TC.cmd_hop(self.db, os.path.join(self.ws, "lab/2026-01-01-alpha-one"))
        out = buf.getvalue()
        self.assertIn("alpha-two", out)
        self.assertIn("←", out)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            TC.cmd_units(self.db, self.ws, 1)
            TC.cmd_report(self.db)
        self.assertIn("vendored", buf.getvalue())
        self.assertIn("2026-01-03-beta", buf.getvalue())                          # listed as linked to nothing

    def test_file_is_json_graph_format(self):
        with open(self.store) as fh:
            head = fh.read(300)
            fh.seek(0)
            doc = json.load(fh)
        self.assertIn(core.GENERATED_MARK, head)                                  # never indexed if copied
        g = doc["graph"]
        self.assertTrue(g["directed"])
        self.assertIsInstance(g["nodes"], dict)                                   # JGF v2: nodes keyed by id
        e = g["edges"][0]
        self.assertTrue({"source", "target", "relation", "metadata"} <= set(e))
        self.assertTrue(all(x["source"] in g["nodes"] and x["target"] in g["nodes"] for x in g["edges"]))

    def test_graphml_export(self):
        import xml.etree.ElementTree as ET
        out = os.path.join(os.path.dirname(self.store), "g.graphml")
        n, m = X.graphml(self.db, out, "top")
        ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
        root = ET.parse(out).getroot()
        self.assertEqual(len(root.findall(".//g:node", ns)), n)
        self.assertEqual(len(root.findall(".//g:edge", ns)), m)
        self.assertGreater(m, 0)
        with open(out) as fh:
            self.assertIn(core.GENERATED_MARK, fh.read(300))
        n2, m2 = X.graphml(self.db, out, "all")
        self.assertGreater(m2, m)                                                 # adds unit edges and isPartOf

    def tool(self, rel):
        return self.units.get(os.path.join(self.ws, rel)) or self.units.get(os.path.join(self.t, rel))

    def test_tools_qualify_without_runs(self):
        kinds = {rel: (self.tool(rel) or {}).get("kind") for rel in (
            "app/scripts/run_eval.py", "app/scripts/shared.py", "lab/2026-01-04-gamma/run_eval_copy.py",
            "lib/src/lib/cli.py", "bin/mytool", "app/scripts/lonely.py", "bin/mytool.bak-2026-01-01",
            "lab/2026-01-02-alpha-two/analyze.py")}
        self.assertEqual(kinds, {"app/scripts/run_eval.py": "tool", "app/scripts/shared.py": "tool",
                                 "lab/2026-01-04-gamma/run_eval_copy.py": "tool", "lib/src/lib/cli.py": "tool",
                                 "bin/mytool": "tool", "app/scripts/lonely.py": None,
                                 "bin/mytool.bak-2026-01-01": None, "lab/2026-01-02-alpha-two/analyze.py": None})
        r = self.tool("app/scripts/run_eval.py")
        self.assertEqual(r["summary"], "Run the eval over every case.")             # docstring, never executed
        self.assertTrue(any(q.startswith("cited by") for q in r["qualified_by"]))
        self.assertEqual(r["top"], os.path.join(self.ws, "app"))                     # folds into its repo
        self.assertEqual(self.tool("lib/src/lib/cli.py")["entry"], "libcli")
        self.assertEqual(self.tool("bin/mytool")["top"], os.path.join(self.t, "bin/mytool"))  # tool folder: itself
        self.assertEqual(self.units[os.path.join(self.t, "bin")]["kind"], "tooldir")

    def test_code_edges(self):
        rel = lambda p: os.path.relpath(p, self.t)
        got = {(rel(e["source"]), rel(e["target"]), e["relation"]) for e in self.db.edges
               if e["metadata"]["level"] == "unit" and e["relation"] != "isPartOf"}
        self.assertIn(("ws/lab/2026-01-02-alpha-two", "ws/app/scripts/shared.py", "imports"), got)
        self.assertIn(("ws/lab/2026-01-04-gamma/run_eval_copy.py", "ws/app/scripts/run_eval.py", "wasDerivedFrom"), got)
        self.assertIn(("bin/mytool", "ws/app/scripts/run_eval.py", "wraps"), got)
        self.assertIn(("ws/lab/2026-01-01-alpha-one", "ws/app/scripts/run_eval.py", "references"), got)  # lands on the tool
        top = {(rel(e["source"]), rel(e["target"])) for e in self.db.edges if e["metadata"]["level"] == "top"}
        self.assertIn(("ws/lab/2026-01-02-alpha-two", "ws/app"), top)              # imports roll up like links

    def test_runs_are_metadata_and_never_store_arguments(self):
        self.assertEqual(self.learned["runs"], 2)                 # run_eval and mytool; -c, /tmp and $TMPDIR skipped
        with open(os.path.join(self.t, "runs.jsonl")) as fh:
            text = fh.read()
        self.assertNotIn("SECRET123", text)
        self.assertNotIn("--token", text)
        ev = [json.loads(x) for x in text.splitlines()]
        self.assertEqual({e["script"] for e in ev}, {"~/ws/app/scripts/run_eval.py", "~/bin/mytool"})
        r = self.tool("app/scripts/run_eval.py")
        self.assertEqual((r["runs"], r["sessions"], r["last_run"]), (1, 1, "2026-01-05T10:00:00Z"))
        self.assertNotIn("runs", self.tool("lib/src/lib/cli.py"))  # never run, still a tool
        self.assertEqual(R.learn(show=lambda m: None)["runs"], 0)                    # nothing new: no duplicates
        own = core.own_outputs()[1]
        self.assertIn(os.path.join(self.t, "runs.jsonl"), own)

    def test_scripts_in_commands(self):
        f = lambda c, cwd="/w": R.scripts_in(c, cwd)
        self.assertEqual(f("cd sub && python3 a.py x"), ["/w/sub/a.py"])
        self.assertEqual(f("FOO=1 timeout 60 uv run --with x b.py"), ["/w/b.py"])
        self.assertEqual(f("python3 -m pkg.mod; python3 -c 'x'"), [])
        self.assertEqual(f("nohup bash ./go.sh > log 2>&1 &"), ["/w/go.sh"])
        self.assertEqual(f("cat x.py | python3 - "), [])
        self.assertEqual(f("/w/tools/run.py --n 3"), ["/w/tools/run.py"])

    def test_tools_command(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            TC.cmd_tools(self.db, "eval")
            TC.cmd_hop(self.db, os.path.join(self.ws, "app/scripts/run_eval.py"))
            TC.cmd_report(self.db)
        out = buf.getvalue()
        self.assertIn("Run the eval over every case.", out)
        self.assertIn("tool because:", out)
        self.assertIn("Tools (", out)

    def test_judge_kinds_and_relations(self):
        ev = JD.Evidence(self.db, self.c)
        k = lambda rel: JD.kind(ev, os.path.join(self.ws, rel))[0]
        self.assertEqual([k("app"), k("vendor"), k("app/samples"), k("out")], ["P", "V", "D", "J"])
        self.assertEqual(k("app/docs"), "C")                                 # one doc, nothing else: a part
        rel = lambda a, b: JD.relation(ev, os.path.join(self.ws, a), os.path.join(self.ws, b))
        self.assertEqual(rel("lab/2026-01-01-alpha-one", "lab/2026-01-02-alpha-two")[0], "S")   # same head word
        ans, margin, why = rel("lab/2026-01-03-beta", "app")
        self.assertEqual(ans, "U")
        self.assertTrue(any("cosine" in w for w in why))                    # every call shows its evidence
        self.assertEqual(JD.head("/x/2026-01-05-index-scan"), "index")

    def test_judge_roles(self):
        ev = JD.Evidence(self.db, self.c)
        r = lambda rel: JD.role(ev, os.path.join(self.ws, rel))[0]
        self.assertEqual([r("app"), r("vendor"), r("app/samples"), r("out")], ["unit", "resource", "resource", "part"])
        self.assertEqual([r("app/docs"), r("app/packages/core"), r("lab/2026-01-01-alpha-one")],
                         ["part", "part", "unit"])
        with tempfile.TemporaryDirectory() as d:                 # conventions, read from disk alone
            for rel in ("specs/feature-x/PLAN.md", "specs/feature-x/tasks/01.md", "archive/2025/notes.md",
                        "node_modules/x/index.js"):
                write(d, rel, "x\n")
            rr = lambda rel: JD.role(ev, os.path.join(d, rel))[0]
            self.assertEqual([rr("specs/feature-x"), rr("specs/feature-x/tasks"), rr("archive/2025"),
                              rr("node_modules")], ["unit", "part", "resource", "hidden"])

    def test_build_stores_roles_and_folds_parts(self):
        n = self.db.nodes
        p = lambda rel: n[os.path.join(self.ws, rel)]
        self.assertEqual((p("app/docs")["role"], p("app/docs")["top"]), ("part", os.path.join(self.ws, "app")))
        self.assertEqual((p("vendor")["role"], p("vendor")["top"]), ("resource", os.path.join(self.ws, "vendor")))
        self.assertTrue(p("app")["role_why"])                              # every role shows its evidence
        self.assertIn("roles", self.db.meta)
        self.assertTrue(all("hub_role" in r for r in n.values()))
        ev = JD.Evidence(self.db, self.c)
        self.assertIsNone(ev.named_note(os.path.join(self.ws, "app/scripts")))   # generic names never match

    def test_related_walks_from_find_to_linked_units(self):
        from sieve.cartographer import related as RL
        seed_docs, seeds, rows = RL.related(self.c, self.db, ["Builds"])
        two, one = (os.path.join(self.ws, "lab", s) for s in ("2026-01-02-alpha-two", "2026-01-01-alpha-one"))
        self.assertEqual(list(seeds), [two])                              # find's hit sits in alpha-two
        by_unit = {r["unit"]: r for r in rows}
        self.assertIn(one, by_unit)                                       # alpha-two cites alpha-one
        self.assertEqual(by_unit[one]["doc"], os.path.join(one, "REPORT.md"))
        self.assertEqual(by_unit[one]["dirs"], {"→"})
        self.assertIsNone(by_unit[one]["rank"])                          # not a find hit: its summary document
        self.assertNotIn(os.path.join(self.ws, "lib"), by_unit)            # broadcasters sit out
        self.assertEqual(len(RL.related(self.c, self.db, ["Builds"], n=1)[2]), 1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            TC.cmd_related(self.c, self.db, ["Builds"])
        self.assertIn("alpha-one/REPORT.md", out.getvalue())
        self.assertIn("“Alpha one”", out.getvalue())                     # the document's own title
        # steered: start from alpha-one, keep only who cites it; the quoted line is the citing sentence
        _, seeds, rows = RL.related(self.c, self.db, [], start=[one], direction="users")
        self.assertEqual(list(seeds), [one])
        by_unit = {r["unit"]: r for r in rows}
        self.assertEqual(set(by_unit), {two, os.path.join(self.ws, "app")})   # both cite alpha-one
        self.assertTrue(all(r["dirs"] == {"←"} for r in rows))
        self.assertIn("Builds on", by_unit[two]["links"][0][2])
        src = RL.related(self.c, self.db, [], start=[one], direction="sources")[2]          # what alpha-one cites
        self.assertEqual([(r["unit"], r["dirs"]) for r in src], [(os.path.join(self.ws, "app"), {"→"})])
        self.assertIn("run", src[0]["links"][0][2])

    def test_freshness_line(self):
        f = TS.freshness(self.db, self.c)
        self.assertEqual((f["changed"], f["new_dirs"], f["gone"], f["stale"]), (0, 0, 0, False))
        self.assertNotIn("stale", TC.freshness_line(self.db, self.c))
        new = write(self.ws, "lab/2026-01-09-new/REPORT.md", "# New study\n")       # a folder the graph lacks
        old = os.path.join(self.ws, "lab/2026-01-03-beta/REPORT.md")
        st = os.stat(old)
        os.utime(old, (st.st_atime, st.st_mtime + 86400 * 400))                       # an edit after the build
        os.utime(new, (st.st_atime, st.st_mtime + 86400 * 400))
        try:
            core.build(self.c, verbose=False)
            f = TS.freshness(self.db, self.c)
            self.assertEqual((f["new_dirs"], f["changed"], f["stale"]), (1, 1, True))
            line = TC.freshness_line(self.db, self.c)
            self.assertIn("1 new folder it doesn't know", line)
            self.assertIn("⚑ stale", line)
            self.assertIn("cartographer build", line)
            self.assertTrue(TS.freshness(self.db, self.c, now=time.time() + 8 * 86400)["stale"])   # old enough
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                TC.cmd_related(self.c, self.db, ["Builds"])
                TC.cmd_units(self.db, None, 1, self.c)
            self.assertEqual(out.getvalue().count("graph built "), 2)        # both say it up front
        finally:
            os.remove(new)
            os.rmdir(os.path.dirname(new))
            os.utime(old, (st.st_atime, st.st_mtime))
            core.build(self.c, verbose=False)

    def test_resolve_prefers_exact_tail(self):
        v = TC.View(self.db)
        self.assertEqual(v.resolve("lab"), os.path.join(self.ws, "lab"))
        self.assertEqual(v.resolve("alpha-one"), os.path.join(self.ws, "lab/2026-01-01-alpha-one"))


class Measures(unittest.TestCase):
    def cliques(self):
        adj = {}

        def link(a, b, w=1.0):
            adj.setdefault(a, {})[b] = adj.get(a, {}).get(b, 0) + w
            adj.setdefault(b, {})[a] = adj.get(b, {}).get(a, 0) + w
        for grp in ("abcde", "vwxyz"):
            for i in grp:
                for j in grp:
                    if i < j:
                        link(i, j)
        link("e", "v", 0.5)                                    # one bridge
        return adj

    def test_louvain_splits_two_cliques(self):
        c = G.louvain(self.cliques())
        self.assertEqual(len(set(c.values())), 2)
        self.assertEqual(len({c[x] for x in "abcde"}), 1)
        self.assertNotEqual(c["a"], c["z"])
        self.assertEqual(c, G.louvain(self.cliques()))         # deterministic

    def test_bridge_nodes_have_top_betweenness(self):
        b = G.betweenness(self.cliques())
        top2 = sorted(b, key=lambda n: -b[n])[:2]
        self.assertEqual(set(top2), {"e", "v"})

    def test_roles_participation(self):
        adj = self.cliques()
        r = G.roles(adj, G.louvain(adj))
        self.assertGreater(r["e"]["p"], r["a"]["p"])
        self.assertEqual(r["a"]["p"], 0.0)

    def test_ppr_stays_near_seed(self):
        r = G.ppr(self.cliques(), ["a"])
        self.assertGreater(r["b"], r["z"])

    def test_broadcasters(self):
        edges = {("eval", f"n{i}"): {} for i in range(40)}
        edges.update({(f"n{i}", f"n{i + 1}"): {} for i in range(39)})
        edges[("n1", "eval")] = {}
        self.assertEqual(G.broadcasters(edges), {"eval": (40, 1)})
        self.assertEqual(G.broadcasters(edges, floor=50), {})                   # the thresholds are settings

    def test_git_kind(self):
        with tempfile.TemporaryDirectory() as t:
            reflog(t, "own", ["clone", "pull", "commit"])
            reflog(t, "theirs", ["clone", "pull", "checkout"])
            write(t, "wt/.git", "gitdir: elsewhere\n")
            self.assertEqual(U.git_kind(os.path.join(t, "own/.git"))[0], "repo")
            self.assertEqual(U.git_kind(os.path.join(t, "theirs/.git"))[0], "vendored")
            self.assertEqual(U.git_kind(os.path.join(t, "wt/.git"))[0], "repo")


if __name__ == "__main__":
    unittest.main()
