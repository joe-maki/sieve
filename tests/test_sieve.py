"""Tests on a small made-up collection, built in a temporary folder. Run: python3 -m unittest discover tests"""
import json, os, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import core  # noqa: E402
from sieve.formats import doc_sections  # noqa: E402
from sieve.markdown import sections  # noqa: E402


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


class Markdown(unittest.TestCase):
    def test_headings_bold_fences_frontmatter(self):
        text = ("---\ntitle: x\n# not a heading\n---\nintro line\n# Results\nbody\n**Key finding**\nAUC 0.9\n"
                "```\n# code, not a heading\n```\n~~~\n# also code\n~~~\n## Method\nsteps\n")
        secs = sections(text)
        self.assertEqual([s[1] for s in secs], ["(top)", "Results", "Key finding", "Method"])
        self.assertEqual(secs[2][0], "Results")               # bold line nests under the heading above
        self.assertEqual(secs[3][0], "Results")
        self.assertIn("intro line", secs[0][3])               # text before the first heading is kept
        self.assertEqual(secs[1][2], 6)                       # 1-based line numbers


class Formats(unittest.TestCase):
    def test_html(self):
        html = ("<html><head><title>Report</title><style>h1{}</style></head><body><p>lead</p>"
                "<h1>Findings</h1><p>AUC <b>0.91</b></p><script>var h2 = 1;</script><h2>Caveats</h2><p>small n</p>")
        secs = doc_sections("r.html", html)
        self.assertEqual([s[1] for s in secs], ["Report", "Findings", "Caveats"])
        self.assertIn("AUC 0.91", secs[1][3])
        self.assertNotIn("var h2", " ".join(s[3] for s in secs))
        self.assertEqual(secs[2][0], "Findings")

    def test_json_yaml_toml(self):
        secs = doc_sections("r.json", json.dumps({"auc": 0.893, "runs": [{"seed": 1}]}, indent=1))
        body = " ".join(s[3] for s in secs)
        self.assertIn("auc: 0.893", body)
        self.assertIn("runs[0].seed: 1", body)
        y = doc_sections("c.yaml", "model: glm\nlimits:\n  tokens: 10\n")
        self.assertIn("tokens: 10", y[0][3])
        t = doc_sections("p.toml", "name = 'x'\n[tool.sieve]\nroots = []\n")
        self.assertEqual([s[1] for s in t], ["(top) … tool.sieve (2 keys)"])

    def test_long_sections_split(self):
        secs = doc_sections("n.txt", "\n".join(f"line {i}" for i in range(400)))
        self.assertGreater(len(secs), 3)
        secs = doc_sections("big.json", json.dumps({"blob": "x" * 70000}))
        self.assertTrue(all(len(s[3]) <= 20000 for s in secs))


class Collection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = os.path.realpath(cls.tmp.name)
        cls.root, cls.other = os.path.join(t, "work"), os.path.join(t, "other")
        r = cls.root
        cls.report = write(r, "exp-a/REPORT.md", "# Speed result\nThe detector grades 120 paragraphs per second on "
                           "the laptop. Numbers in `results.json`.\n")
        write(r, "exp-a/results.json", json.dumps({"paragraphs_per_second": 120}))
        cls.summary = write(r, "notes/SUMMARY.md", "# Summary\nSee [a](../exp-a/REPORT.md), ../exp-b/REPORT.md and "
                            "`exp-c/PLAN.md`.\nexp-b/REPORT.md is superseded by exp-a/REPORT.md\n")
        cls.b = write(r, "exp-b/REPORT.md", "# Old speed\nThroughput was lower before batching.\n")
        write(r, "exp-c/PLAN.md", "# Plan\nMeasure throughput.\n")
        write(r, "exp-a/sub/deep.md", "# Deep\nrefers to `../results.json` and bare `package.json`\n")
        write(cls.other, "package.json", "{}")
        for i in range(60):                                    # a dataset folder: many files of one type
            write(r, f"exp-a/outputs/{i}.txt", "throughput laptop paragraph " * 3)
        for i in range(20):                                    # a wide dataset: one folder per item
            write(r, f"batch/item{i}/out.json", json.dumps({"text": "throughput laptop"}))
        for i in range(60):                                    # many markdown notes are still documents
            write(r, f"memory/note{i}.md", f"# Note {i}\nsomething\n")
        write(r, "exp-a/REVIEW.html", "<h1>Review</h1><p>batching doubled throughput</p>")
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [cls.root, cls.other], "index": os.path.join(t, "i.sqlite")}))
        cls._home = core.HOME
        core.HOME = t                                          # links may only point inside this folder
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        core.load_docs(cls.c)

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        cls.c.close()
        cls.tmp.cleanup()

    def paths(self):
        return {p for (p,) in self.c.execute("select path from docs")}

    def test_datasets_skipped_documents_kept(self):
        ps = self.paths()
        self.assertFalse(any("/outputs/" in p for p in ps))
        self.assertFalse(any("/batch/" in p for p in ps))
        self.assertEqual(sum("/memory/" in p for p in ps), 60)
        self.assertIn(os.path.join(self.root, "exp-a/REVIEW.html"), ps)
        self.assertIn(os.path.join(self.root, "exp-a/results.json"), ps)

    def test_resolve(self):
        r = self.root
        self.assertEqual(core.resolve("../exp-a/REPORT.md", self.summary), self.report)
        self.assertEqual(core.resolve("./REPORT.md.", self.report.replace("REPORT", "x")), self.report)
        self.assertEqual(core.resolve("exp-c/PLAN.md", self.summary), os.path.join(r, "exp-c/PLAN.md"))
        deep = os.path.join(r, "exp-a/sub/deep.md")
        self.assertEqual(core.resolve("../results.json", deep), os.path.join(r, "exp-a/results.json"))
        self.assertIsNone(core.resolve("package.json", deep))  # never another root's file by bare name
        self.assertIsNone(core.resolve("/dev/null", deep))     # outside the home folder
        self.assertIsNone(core.resolve("https://x.org/a.md", deep))

    def test_find_and_fusion(self):
        ranked, _ = core.rank(self.c, "speed laptop")
        self.assertEqual(ranked[0][0], self.report)
        fused, _ = core.rank_many(self.c, ["throughput batching", "speed laptop paragraphs"])
        top = [p for p, *_ in fused[:3]]
        self.assertIn(self.report, top)

    def test_lineage(self):
        lin = core.lineage(self.c, self.report)
        self.assertEqual(lin["role"], "near-data")
        self.assertEqual(lin["hops_to_data"], 0)
        self.assertIn(self.summary, [p for p, _, _ in lin["cited_by"]])
        s = core.lineage(self.c, self.summary)
        self.assertEqual(s["role"], "synthesis")
        self.assertEqual(s["hops_to_data"], 1)
        b = core.lineage(self.c, self.b)
        self.assertTrue(b["status_in_citing"])                # "superseded" beside a link to it
        self.assertEqual(core.kind_of(os.path.join(self.root, "exp-a/REVIEW.html")), "doc")
        self.assertEqual(core.kind_of(os.path.join(self.root, "exp-a/outputs/1.txt")), "data")
        res = os.path.join(self.root, "exp-a/results.json")             # indexed, but still data
        self.assertEqual(core.kind_of(res), "data")
        self.assertEqual(core.lineage(self.c, res)["role"], "data")
        self.assertEqual(core.lineage(self.c, res)["hops_to_data"], 0)

    def test_section_numbers(self):
        import io, contextlib
        from sieve import cli
        ranked, _ = core.rank(self.c, "speed laptop")
        crumb, title, line, snip, num = ranked[0][3][0]
        self.assertEqual((title, num), ("Speed result", 1))
        html = write(self.root, "exp-a/min.html", "<h1>One</h1><p>alpha</p><h1>Two</h1><p>beta</p>")  # one line
        secs = doc_sections(html, open(html).read())
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            cli.show_section(secs, "1")
        self.assertIn("alpha", out.getvalue())
        self.assertIn("#2", err.getvalue())                     # says another section starts on that line
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.show_section(secs, "#2")
        self.assertIn("beta", out.getvalue())

    def test_thread_of(self):
        self.assertEqual(core.thread_of(os.path.join(self.root, "exp-a/sub/deep.md")),
                         os.path.join(self.root, "exp-a"))


class Unresolved(unittest.TestCase):
    """References whose target is missing are kept apart from links and reported, never dropped as clean."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.t = os.path.realpath(cls.tmp.name)
        r = cls.root = os.path.join(t, "work")
        cls.keep = write(r, "exp/keep.md", "# Keep\n")
        cls.loose_kept = write(r, "exp/loose-kept.md", "# Loose\n")
        write(r, "elsewhere/moved/PLAN-unique-2026.md", "# Moved plan\n")
        for d in ("a", "b"):
            write(r, f"{d}/README.md", "# readme\n")
        cls.doc = write(r, "notes/SUMMARY.md", "\n".join([
            "# Summary",
            "Old plan: [plan](../exp/PLAN-unique-2026.md) and [readme](../gone/README.md).",
            f"Worktree at {t}/work-removed-branch and kept at `../exp/keep.md`.",
            "Code in `src/app/main.ts` and `../ipc/guard`; and/or TP/FP 3/5; https://x.org/a/b.md; `runs/*/x.md`",
            "Shell talk: /usr/bin/env.",
            "Bare from the root: exp/loose-kept.md here.",
            f"This file: {r}/notes/SUMMARY.md and [me](./SUMMARY.md).",
        ]) + "\n")
        cls.packet = write(r, "w2/packets/case-01.md", "# Packet\nQuoted: [old](../../gone/OLD-quoted.md)\n")
        write(r, "data/list.json", json.dumps({"files": ["../nope/a.md", "missing/b.md"]}))
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite")}))
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        core.load_docs(cls.c)

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        cls.c.close()
        cls.tmp.cleanup()

    def rows(self):
        return sorted(self.c.execute("select raw, how from unresolved u join docs d on d.id=u.doc where d.path=?",
                                     (self.doc,)).fetchall())

    def test_kept_apart_and_classified(self):
        got = dict(self.rows())
        self.assertEqual(got.get("../exp/PLAN-unique-2026.md"), "anchored")          # a markdown link
        self.assertEqual(got.get("../gone/README.md"), "anchored")
        self.assertEqual(got.get(f"{self.t}/work-removed-branch"), "anchored")      # an absolute path
        self.assertEqual(got.get("src/app/main.ts"), "loose")                       # written from a repo root?
        self.assertEqual(got.get("../ipc/guard"), "loose")                          # an import specifier
        for noise in ("and/or", "TP/FP", "3/5", "https://x.org/a/b.md", "runs/*/x.md", "/usr/bin/env",
                      "../exp/keep.md", f"{self.root}/notes/SUMMARY.md", "./SUMMARY.md"):
            self.assertNotIn(noise, got)   # a document citing itself is not missing          # not paths, outside home (the test's home), globs, or resolved
        n = self.c.execute("select count(*) from unresolved u join docs d on d.id=u.doc where d.path like ?",
                           ("%.json",)).fetchone()[0]
        self.assertEqual(n, 0)                                                      # data lists paths, doesn't cite

    def test_missing_refs_and_guess(self):
        miss = {m[1]: m for m in core.missing_refs(self.c, self.doc)}
        plan = miss["../exp/PLAN-unique-2026.md"]
        self.assertEqual(plan[4], os.path.join(self.root, "elsewhere/moved/PLAN-unique-2026.md"))   # unique name
        self.assertIsNone(miss["../gone/README.md"][4])           # a common name shared by others: no guess
        self.assertEqual(miss["../gone/README.md"][5], 2)
        os.remove(self.keep)                                       # resolved when indexed, gone now
        try:
            miss = {m[1]: m for m in core.missing_refs(self.c, self.doc)}
            self.assertEqual(miss["../exp/keep.md"][3], "anchored")
        finally:
            write(self.root, "exp/keep.md", "# Keep\n")

    def test_backfill_and_drop(self):
        before = self.rows()
        self.c.execute("delete from unresolved")
        self.c.execute("delete from unresdone")
        self.assertGreaterEqual(core.sync_links(self.c), 1)
        self.assertEqual(self.rows(), before)
        n_links = self.c.execute("select count(*) from links").fetchone()[0]
        self.assertEqual(core.sync_links(self.c), 0)                # done: nothing read again
        self.assertEqual(self.c.execute("select count(*) from links").fetchone()[0], n_links)   # no duplicates
        doc = self.c.execute("select id from docs where path=?", (self.doc,)).fetchone()[0]
        core.drop(self.c, doc)
        self.assertEqual(self.c.execute("select count(*) from unresolved where doc=?", (doc,)).fetchone()[0], 0)
        core.build(self.c, verbose=False)
        self.assertEqual(self.rows(), before)

    def test_lineage_prints_missing(self):
        import io, contextlib
        from sieve import cli
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.cmd_lineage(self.c, self.doc)
        o = out.getvalue()
        self.assertIn("cites 3 paths missing now", o)                  # anchored only
        self.assertIn("moved to? ", o)
        self.assertIn("(unconfirmed guess)", o)
        for loose in ("src/app/main.ts", "../ipc/guard", "couldn't place"):
            self.assertNotIn(loose, o)                  # loose refs: never reported missing, no count either

    def test_loose_link_gone_stays_silent(self):
        """A bare relative path that resolved when indexed and is gone now stays loose: not reported."""
        import io, contextlib
        from sieve import cli
        os.remove(self.loose_kept)
        try:
            miss = {m[1]: m for m in core.missing_refs(self.c, self.doc)}
            self.assertEqual(miss["exp/loose-kept.md"][3], "loose")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.print_missing(self.c, self.doc)
            self.assertNotIn("loose-kept", out.getvalue())
            self.assertIn("cites 3 paths missing now", out.getvalue())
        finally:
            write(self.root, "exp/loose-kept.md", "# Loose\n")

    def test_missing_refs_skip(self):
        import io, contextlib
        from sieve import cli

        def printed(path):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.print_missing(self.c, path)
            return out.getvalue()
        self.assertEqual(core.DEFAULTS["missing_refs_skip"], [])
        self.assertIn("cites 1 path missing now", printed(self.packet))                 # fires by default
        saved = core.CFG.missing_skip
        try:
            for rule in (["w2/packets"], ["packets"], [os.path.join(self.root, "w2", "packets", "*")]):
                core.CFG.missing_skip = rule
                self.assertEqual(core.missing_refs(self.c, self.packet), [], rule)
                self.assertEqual(printed(self.packet), "", rule)                         # silent when skipped
                self.assertIn("cites 3 paths missing now", printed(self.doc))            # others still report
            for rule in (["packet"], ["kets"], ["*/other/*"]):                           # whole folder names only
                core.CFG.missing_skip = rule
                self.assertIn("cites 1 path missing now", printed(self.packet), rule)
        finally:
            core.CFG.missing_skip = saved


class Worktrees(unittest.TestCase):
    """A git worktree beside a trunk under the roots: only documents that differ from the trunk are indexed, and
    the trunk's documents say when a worktree holds a newer copy. Git's files are made by hand (no git needed)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.t = os.path.realpath(cls.tmp.name)
        tr, wt = cls.trunk, cls.wt = os.path.join(t, "repo"), os.path.join(t, "repo-feature")
        meta = os.path.join(tr, ".git", "worktrees", "repo-feature")
        write(meta, "gitdir", os.path.join(wt, ".git") + "\n")
        write(meta, "HEAD", "ref: refs/heads/feature\n")
        write(meta, "logs/HEAD", "0 1 A <a@b> 1700000000 +0000\tcommit: first\n"
                                 "1 2 A <a@b> 1700000500 +0000\tcheckout: moving\n")
        write(wt, ".git", f"gitdir: {meta}\n")
        write(os.path.join(t, "sub"), ".git", "gitdir: ../.git/modules/sub\n")     # a submodule: not a worktree
        cls.same = write(tr, "specs/a/PLAN.md", "# Plan\nthe phase plan\n")
        write(wt, "specs/a/PLAN.md", "# Plan\nthe phase plan\n")                   # identical: not indexed
        cls.changed = write(tr, "specs/a/HANDOFF.md", "# Handoff\nNot yet executed.\n")
        cls.wt_changed = write(wt, "specs/a/HANDOFF.md", "# Handoff\nPhase 1 done.\n")
        cls.wt_new = write(wt, "specs/a/runs/P1.md", "# P1 record\nphase one executed\n")
        old = 1600000000
        for p in (cls.same, cls.changed):
            os.utime(p, (old, old))
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [tr], "index": os.path.join(t, "i.sqlite"), "worktrees": True}))
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        core.load_docs(cls.c)

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        core.reload()
        cls.c.close()
        cls.tmp.cleanup()

    def test_detect(self):
        w = core.worktree_of(self.wt)
        self.assertEqual((w["trunk"], w["name"], w["branch"], w["last_commit"]),
                         (self.trunk, "repo-feature", "feature", 1700000000.0))        # the last commit, not checkout
        self.assertIsNone(core.worktree_of(os.path.join(self.t, "sub")))
        self.assertIsNone(core.worktree_of(self.trunk))
        self.assertEqual([x["path"] for x in core.worktrees_of_trunk(self.trunk)], [self.wt])

    def test_only_differences_indexed(self):
        docs = {p for (p,) in self.c.execute("select path from docs")}
        self.assertIn(self.wt_changed, docs)
        self.assertIn(self.wt_new, docs)
        self.assertNotIn(os.path.join(self.wt, "specs/a/PLAN.md"), docs)
        self.assertEqual(self.c.execute("select branch from worktrees").fetchall(), [("feature",)])

    def test_flags(self):
        from sieve import cli
        newer, copy_of = core.worktree_copies(self.c)
        notes = cli.worktree_notes(self.changed, 1600000000, newer, copy_of)
        self.assertTrue(any("a worktree (feature) has a newer copy" in n for n in notes))
        plan = cli.worktree_notes(self.same, 1600000000, newer, copy_of)
        self.assertEqual(plan, ["⚑ a worktree (feature) has 1 newer document under this folder, not on the trunk"])
        self.assertIn("worktree copy (feature)", cli.worktree_notes(self.wt_changed, 0, newer, copy_of)[0])

    def test_off_by_default(self):
        self.assertFalse(core.DEFAULTS["worktrees"])
        cfgp = os.path.join(self.t, "config-off.json")
        Path(cfgp).write_text(json.dumps({"roots": [self.trunk], "index": os.path.join(self.t, "off.sqlite")}))
        core.reload(cfgp)
        try:
            c, _ = core.connect()
            core.build(c, verbose=False)
            self.assertFalse(any(p.startswith(self.wt) for (p,) in c.execute("select path from docs")))
            self.assertEqual(c.execute("select count(*) from worktrees").fetchone()[0], 0)
            c.close()
        finally:
            core.reload(os.path.join(self.t, "config.json"))

class Gaps(unittest.TestCase):
    """`sieve gaps`: coverage from a transcript, and the summary check (carried / other numbers / none)."""

    @classmethod
    def setUpClass(cls):
        from sieve import gaps as G
        cls.G = G
        cls.tmp = tempfile.TemporaryDirectory()
        t = os.path.realpath(cls.tmp.name)
        r = os.path.join(t, "work")
        cls.reg = write(r, "metrics/CATALOG.md", "\n".join([
            "# Catalog",
            "### Throughput gate (`throughput-gate`)",
            "- result: batching lifted paragraph throughput from 41.5 to 87.25 per second on the laptop",
            "- caveat: measured on one laptop only, never repeated elsewhere",
            "### Latency budget (`latency-budget`)",
            "- result: p95 paragraph latency 312.4 ms against a 250.0 ms budget on the laptop",
            "### Cache warmup (`cache-warmup`)",
            "- result: paragraph cache warmup took 18.75 s on a cold start, 2.40 s warm",
            "### Queue depth (`queue-depth`)",
            "- result: paragraph queue depth peaked at 1,204 items with 64.5 percent drained per tick",
            ""]))
        cls.mem = write(r, "memory/notes.md", "\n".join([
            "# Notes",
            "- latency-budget: p95 312.4 ms, over budget",                       # carries its numbers
            "- cache-warmup: about 30 s cold (old run)",                         # names it, other numbers
            ""]))
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite"),
                                          "summary_globs": [os.path.join(r, "memory", "*.md")]}))
        # the agent read the throughput section through a numbered Read (cat -n style prefixes)
        cls.tr = os.path.join(t, "t.jsonl")
        body = "\n".join(f"     {i}\t{l}" for i, l in enumerate(Path(cls.reg).read_text().splitlines()[1:4], 2))
        Path(cls.tr).write_text(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "x", "content": body}]}}) + "\n")
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        core.load_docs(cls.c)
        cls.res = G.gaps(cls.c, ["paragraph laptop result", "throughput latency cache queue"],
                         G.seen_from_transcript(cls.tr))

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        cls.c.close()
        cls.tmp.cleanup()

    def by_title(self, word):
        return next(s for s in self.res["sections"] if word in s["title"])

    def test_coverage_from_transcript(self):
        self.assertEqual(self.by_title("Throughput")["state"], "seen")
        for w in ("Latency", "Cache", "Queue"):
            self.assertEqual(self.by_title(w)["state"], "unseen", w)

    def test_summary_status(self):
        self.assertEqual(self.by_title("Latency")["summary"], "carried")
        self.assertEqual(self.by_title("Cache")["summary"], "other numbers")       # possibly stale
        self.assertEqual(self.by_title("Queue")["summary"], "in no summary")
        self.assertTrue(self.by_title("Cache")["summary_where"][0].endswith("notes.md:3"))

    def test_opened_doc_lists_its_unread_sections(self):
        reg = [d for d in self.res["opened_docs"] if d["path"] == self.reg]
        self.assertEqual(len(reg), 1)
        self.assertEqual({u["title"].split(" (")[0] for u in reg[0]["unread"]},
                         {"Latency budget", "Cache warmup", "Queue depth"})

    def test_seen_ranges(self):
        rng = self.G.parse_seen_args([f"{self.reg}:5-6"])
        res = self.G.gaps(self.c, ["paragraph laptop result"], set(), rng)
        self.assertEqual(next(s for s in res["sections"] if "Latency" in s["title"])["state"], "seen")


class Recency(unittest.TestCase):
    """find's recency header, folder flag and next steps; `sieve stale` setting claims beside the disk."""

    @classmethod
    def setUpClass(cls):
        import contextlib, io, time
        from sieve import cli
        cls.cli, cls.io, cls.ctx = cli, io, contextlib
        cls.tmp = tempfile.TemporaryDirectory()
        t = os.path.realpath(cls.tmp.name)
        r = os.path.join(t, "work")
        old = time.time() - 40 * 86400
        cls.method = write(r, "pilot/METHOD.md", "# Pilot method for the widget corpus\nResult: 0 books acquired.\n"
                                                 "See `books/` for the download folder.\n")
        cls.goals = write(r, "pilot/GOALS.md", "# Widget corpus goals\nAcquire every widget book.\n")
        for i in range(12):
            write(r, f"pilot/books/b{i}.epub", "x")
        cls.later = write(r, "elsewhere/HANDOFF.md", "# Widget corpus pilot method: handoff\n12 books acquired so far.\n")
        os.utime(cls.method, (old, old))
        os.utime(cls.goals, (old + 20 * 86400,) * 2)
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite")}))
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        core.load_docs(cls.c)

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        cls.c.close()
        cls.tmp.cleanup()

    def run_cli(self, fn, *args):
        buf = self.io.StringIO()
        with self.ctx.redirect_stdout(buf):
            fn(self.c, *args)
        return buf.getvalue()

    def test_find_flags_folder_and_suggests_next_steps(self):
        import argparse
        a = argparse.Namespace(queries=["widget pilot method", "books acquired"], within="", since=None,
                               all_terms=False, n=10, recent=False)
        out = self.run_cli(self.cli.cmd_find, a)
        self.assertIn("newest of the top 30", out)
        self.assertIn("⚑ its folder changed", out)                  # METHOD.md is 40 days older than books/
        self.assertIn("sieve stale", out)
        self.assertIn('before answering → sieve gaps "widget pilot method" "books acquired" --transcript auto', out)

    def test_stale_sets_claims_beside_disk(self):
        out = self.run_cli(self.cli.cmd_stale, self.method)
        self.assertIn("0 books acquired", out)                       # the claim
        self.assertIn("12 files", out)                               # the cited folder on disk
        self.assertIn("GOALS.md", out)                               # newer document in the same folder
        self.assertIn("elsewhere/HANDOFF.md", out)                   # newer document elsewhere on its topic


class Usage(unittest.TestCase):
    """The local usage log: one row per call, a summary, and an off switch."""

    def test_log_and_summary(self):
        import argparse, contextlib, io
        from sieve import usage
        with tempfile.TemporaryDirectory() as t:
            log = os.path.join(t, "u.jsonl")
            core.CFG.data["usage_log"] = log
            try:
                a = argparse.Namespace(queries=["alpha beta", "gamma"], recent=True, since=None, within="")
                usage.record("find", a, 0.5, 12, {"hints": {"hub": 1, "stale": 0}})
                usage.record("lineage", argparse.Namespace(file="/x.md"), 0.1)
                rows = [json.loads(l) for l in open(log)]
                self.assertEqual([r["cmd"] for r in rows], ["find", "lineage"])
                self.assertEqual(rows[0]["n_wordings"], 2)
                self.assertEqual(rows[0]["flags"], ["recent"])
                self.assertEqual(rows[0]["queries"], ["alpha beta", "gamma"])
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    usage.summary(days=1)
                self.assertIn("by command: find 1, lineage 1", buf.getvalue())
                core.CFG.data["usage_log"] = False
                usage.record("find", a, 0.5)
                self.assertEqual(len(open(log).read().splitlines()), 2)
            finally:
                core.CFG.data.pop("usage_log", None)

    def test_returned_paths_follow_the_query_switch(self):
        import argparse
        from sieve import usage
        with tempfile.TemporaryDirectory() as t:
            log = os.path.join(t, "u.jsonl")
            core.CFG.data["usage_log"] = log
            try:
                a = argparse.Namespace(queries=["alpha"])
                shown = {"returned": [["~/notes/a.md", [3, 40]]]}
                usage.record("find", a, 0.5, 1, shown)
                core.CFG.data["usage_log_queries"] = False
                usage.record("find", a, 0.5, 1, shown)
                rows = [json.loads(l) for l in open(log)]
                self.assertEqual(rows[0]["returned"], [["~/notes/a.md", [3, 40]]])
                self.assertNotIn("returned", rows[1])
                self.assertNotIn("queries", rows[1])
            finally:
                core.CFG.data.pop("usage_log", None)
                core.CFG.data.pop("usage_log_queries", None)


class LexicalQueries(unittest.TestCase):
    """Grouped grep-style probes, stopword stripping, 0-hit fallback, safe parsing, and data demotion."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = os.path.realpath(cls.tmp.name)
        cls.root = os.path.join(t, "work")
        cls.prose = write(cls.root, "notes/caching.md",
                          "# Caching notes\nRedis batching uses TTL eviction and stale invalidation.\n"
                          "Measured latency per second during cold start.\n")
        cls.other = write(cls.root, "notes/deploy.md",
                          "# Deploy runbook\nCheck post-cutoff rollback checklist before release.\n")
        cls.data = write(cls.root, "notes/metrics.json",
                         json.dumps({"cache_hits": 42, "latency": 12, "redis": "ttl eviction stale"}))
        cls.prose_tie = write(cls.root, "notes/summary.md",
                              "# Summary\nRedis ttl eviction stale metrics.\n")
        cfgp = os.path.join(t, "config.json")
        Path(cfgp).write_text(json.dumps({"roots": [cls.root], "index": os.path.join(t, "i.sqlite")}))
        cls._home = core.HOME
        core.HOME = t
        core.reload(cfgp)
        cls.c, _ = core.connect()
        core.build(cls.c, verbose=False)
        core.load_docs(cls.c)

    @classmethod
    def tearDownClass(cls):
        core.HOME = cls._home
        cls.c.close()
        cls.tmp.cleanup()

    def test_parse_query_grouped_and_flat(self):
        p, fb, gr = core.parse_query("(cache|redis*) (evict*|stale)")
        self.assertEqual(p, '("cache" OR redis*) AND (evict* OR "stale")')
        self.assertEqual(fb, '"cache" OR redis* OR evict* OR "stale"')
        self.assertEqual(gr, ['("cache" OR redis*)', '(evict* OR "stale")'])

        # Bare alternation shorthand
        p, fb, gr = core.parse_query("redis|cache evict*|rollback")
        self.assertEqual(p, '("redis" OR "cache") AND (evict* OR "rollback")')
        self.assertEqual(len(gr), 2)

        # Mixed standalone anchor + grouped synonym slot
        p, fb, gr = core.parse_query("redis (evict*|invalidat*)")
        self.assertEqual(p, '"redis" AND (evict* OR invalidat*)')

        # Quoted phrase inside group
        p, fb, gr = core.parse_query('("cold start"|timeout) (redis|pool)')
        self.assertEqual(p, '("cold start" OR "timeout") AND ("redis" OR "pool")')

        # Single parenthesized group without '|' stays flat
        p, fb, gr = core.parse_query("foo (bar) baz")
        self.assertEqual(gr, [])
        self.assertIsNone(fb)
        self.assertEqual(p, '"foo" OR "bar" OR "baz"')

    def test_stopwords_and_quotes(self):
        p, fb, gr = core.parse_query('how to check the "cold start" latency in a pool')
        self.assertEqual(gr, [])
        self.assertEqual(p, '"check" OR "cold start" OR "latency" OR "pool"')
        # All-stopword query falls back to original tokens rather than returning empty
        p, _, _ = core.parse_query("what is it")
        self.assertTrue(p)

    def test_grouped_rank_prefix_and_fallback(self):
        ranked, _ = core.rank(self.c, "(redis|memcached) (batch*|evict*)")
        self.assertIn(self.prose, [p for p, *_ in ranked])

        # 0-hit AND falls back to flat OR and still returns matching docs
        ranked_fb, _ = core.rank(self.c, "(redis|ttl) (nonexistent_xyz|no_such_term)")
        self.assertIn(self.prose, [p for p, *_ in ranked_fb])

    def test_malformed_queries_safe(self):
        for q in ["foo (bar)", "(a|b", "()", "post-cutoff*", '""', "a*"]:
            ranked, _ = core.rank(self.c, q)
            self.assertIsInstance(ranked, list)
        # Hyphenated prefix still finds post-cutoff
        ranked, _ = core.rank(self.c, "post-cutoff*")
        self.assertIn(self.other, [p for p, *_ in ranked])

    def test_data_demotion_prose_vs_field_or_file(self):
        self.assertFalse(core.wants_data(["(redis|cache) (ttl|stale)"]))
        self.assertFalse(core.wants_data(["RU-123803 check"]))
        self.assertTrue(core.wants_data(["metrics.json"]))
        self.assertTrue(core.wants_data(["cache_hits"]))
        self.assertTrue(core.wants_data(["server.port config"]))

        prose_res, _ = core.rank_many(self.c, ["redis ttl eviction stale"])
        prose_pos = {p: i for i, (p, *_) in enumerate(prose_res)}
        self.assertLess(prose_pos[self.prose_tie], prose_pos[self.data])

        field_res, _ = core.rank_many(self.c, ["redis ttl eviction stale", "cache_hits"])
        field_pos = {p: i for i, (p, *_) in enumerate(field_res)}
        self.assertIn(self.data, field_pos)
        self.assertEqual(field_pos[self.data], 0)

    def test_gaps_rank_sections_grouped(self):
        from sieve import gaps
        score, hits = gaps.rank_sections(self.c, ["(redis|memcached) (evict*|stale)"])
        self.assertTrue(score)
        self.assertTrue(hits)

    def test_hydrate_top_and_per_wording_data_demotion(self):
        # hydrate_top=0 skips snippets and section numbers cleanly without losing ranking
        raw, _ = core.rank(self.c, "redis ttl eviction stale", hydrate_top=0)
        self.assertTrue(raw)
        self.assertEqual(raw[0][3][0][3], "")
        self.assertEqual(raw[0][3][0][4], 0)
        # hydrate_top=1 hydrates the top doc only
        one, _ = core.rank(self.c, "redis ttl eviction stale", hydrate_top=1)
        self.assertIn("«", one[0][3][0][3])
        self.assertGreaterEqual(one[0][3][0][4], 1)

        # Per-wording wants_data: one identifier wording only un-demotes itself, not sibling prose wordings
        # Compare data doc's RRF score vs prose_tie under prose+field:
        res_pf, _ = core.rank_many(self.c, ["redis ttl eviction stale", "cache_hits"])
        scores = {p: sc for p, _, _, _, sc, _ in res_pf}
        prose_only, _ = core.rank(self.c, "redis ttl eviction stale", hydrate_top=0)
        data_rank_prose = [p for p, *_ in prose_only].index(self.data) + 1
        # data matches cache_hits at rank 1 (1.0x) and prose wording demoted (0.4x)
        self.assertAlmostEqual(
            scores[self.data],
            1.0 / (core.RRF_K + 1) + core.DATA_DEMOTE / (core.RRF_K + data_rank_prose),
            places=6,
        )

    def test_archive_sha_dedup_prefers_active_copy(self):
        with tempfile.TemporaryDirectory() as td:
            t = os.path.realpath(td)
            r = os.path.join(t, "work")
            body = "# Identical\nUnique token zxqv_canonical_99 appears here.\n"
            arch = write(r, "a_archive/archive/doc.md", body)
            live = write(r, "z_live/doc.md", body)
            cfgp = os.path.join(t, "config.json")
            Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite")}))
            old_cfg, old_home = core.CFG, core.HOME
            core.HOME = t
            core.reload(cfgp)
            try:
                c, _ = core.connect()
                try:
                    core.build(c, verbose=False)
                    ranked, _ = core.rank(c, "zxqv_canonical_99")
                    paths = [p for p, *_ in ranked]
                    self.assertEqual(paths, [live])
                    self.assertNotIn(arch, paths)
                finally:
                    c.close()
            finally:
                core.CFG, core.HOME = old_cfg, old_home

    def test_gaps_opened_threshold_and_per_doc_cap(self):
        from sieve import gaps
        with tempfile.TemporaryDirectory() as td:
            t = os.path.realpath(td)
            r = os.path.join(t, "work")
            secs = [f"## Sec {i}\nSpecial token qmzv_gaptest line for section {i} with distinct text alpha_{i} beta_{i}."
                    for i in range(1, 11)]
            big = write(r, "big.md", "\n\n".join(secs))
            other = write(r, "other.md", "## Other\nSpecial token qmzv_gaptest appears here too with unique prose.\n")
            cfgp = os.path.join(t, "config.json")
            Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite")}))
            old_cfg, old_home = core.CFG, core.HOME
            core.HOME = t
            core.reload(cfgp)
            try:
                c, _ = core.connect()
                try:
                    core.build(c, verbose=False)
                    # Per-doc cap keeps other.md in top pool even though big.md has 10 matching sections
                    res = gaps.gaps(c, ["qmzv_gaptest"], pool=8, max_per_doc=3)
                    big_in_pool = sum(1 for s in res["sections"] if s["path"] == big)
                    self.assertLessEqual(big_in_pool, 3)
                    self.assertIn(other, [s["path"] for s in res["sections"]])

                    # 9 of 10 sections read with 0 numbers in unread section -> must NOT flag mostly unread
                    res_ok = gaps.gaps(c, ["qmzv_gaptest"], seen_ranges={big: [(1, 26)]}, pool=20)
                    self.assertEqual([d["path"] for d in res_ok["opened_docs"]], [])

                    # 2 of 10 sections read -> SHOULD flag mostly unread
                    res_miss = gaps.gaps(c, ["qmzv_gaptest"], seen_ranges={big: [(1, 4)]}, pool=20)
                    self.assertEqual([d["path"] for d in res_miss["opened_docs"]], [big])
                finally:
                    c.close()
            finally:
                core.CFG, core.HOME = old_cfg, old_home

    def test_quick_gains_parse_guard_table_chunking_and_active_sha_and_fts_path(self):
        # #6 Guarded parse_query: compact parens stay grouped; natural prose with parens stays flat
        _, _, gr_ok = core.parse_query("(alpha beta) (gamma delta)")
        self.assertEqual(len(gr_ok), 2)
        _, fb_nat, gr_nat = core.parse_query(
            "Based on the management files (including training, attendance, and schedules) draft a summary (1) now."
        )
        self.assertEqual(gr_nat, [])
        self.assertIsNone(fb_nat)

        # #3 Markdown table chunking: large 30-row table splits with repeating header & accurate line nums;
        #    small 5-row table and fenced pipe blocks stay unsplit
        big_rows = [f"| Row-{i} | Account-{i} | {i * 10} |" for i in range(1, 31)]
        md_text = (
            "# Accounts\n\n"
            "## Big Table\n\n"
            "| ID | Name | Value |\n| --- | --- | --- |\n"
            + "\n".join(big_rows)
            + "\n\n## Small Table\n\n"
            "| A | B |\n| --- | --- |\n"
            + "\n".join(f"| {i} | {i} |" for i in range(1, 6))
            + "\n\n## Fenced\n\n```markdown\n| H1 | H2 |\n| --- | --- |\n"
            + "\n".join(f"| f{i} | g{i} |" for i in range(1, 16))
            + "\n```\n"
        )
        secs = doc_sections("accounts.md", md_text)
        big_chunks = [s for s in secs if s[1].startswith("Big Table · rows ")]
        self.assertEqual(len(big_chunks), 3)
        for ch_idx, (_cr, ch_t, ch_ln, ch_body) in enumerate(big_chunks):
            self.assertIn("| ID | Name | Value |", ch_body)
            self.assertEqual(ch_ln, 7 + ch_idx * 10)  # 1-based line of first data row in source
        self.assertEqual([s for s in secs if s[1].startswith("Small Table · rows ")], [])
        self.assertEqual([s for s in secs if s[1].startswith("Fenced · rows ")], [])

        # #1 lazy ensure_docs, #4 root-relative fts.path, #5 active-vs-active SHA kept alongside archive dedup
        with tempfile.TemporaryDirectory() as td:
            t = os.path.realpath(td)
            r = os.path.join(t, "deep_ancestor_xyz", "myroot")
            dup_body = "# Shared\nUnique token qg_dup_token_88 appears here.\n"
            act1 = write(r, "proj_a/doc.md", dup_body)
            act2 = write(r, "proj_b/doc.md", dup_body)
            arch = write(r, "archive/doc.md", dup_body)
            txt_p = write(r, "notes/memo.txt", "Unique token qg_txt_kind_77 quarterly review notes.\n")
            md_p = write(r, "notes/memo.md", "Unique token qg_txt_kind_77 quarterly review notes.\n")
            cfgp = os.path.join(t, "config.json")
            Path(cfgp).write_text(json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite")}))
            old_cfg, old_home = core.CFG, core.HOME
            core.HOME = t
            core.reload(cfgp)
            try:
                c_w, _ = core.connect()
                core.build(c_w, verbose=False)
                # #4 ancestor folder stripped; root basename + relpath kept
                fpath = c_w.execute(
                    "select f.path from fts f join secs s on s.id=f.rowid join docs d on d.id=s.doc where d.path=?",
                    (txt_p,),
                ).fetchone()[0]
                self.assertNotIn("deep_ancestor_xyz", fpath)
                self.assertNotIn("deep ancestor xyz", fpath)
                self.assertIn("myroot notes memo txt", fpath)
                c_w.close()

                # #1 fresh read-only connection without calling load_docs()
                import sqlite3
                core._DOCS.clear()
                core._DOCS_KEY = None
                c_ro = sqlite3.connect(f"file:{os.path.join(t, 'i.sqlite')}?mode=ro", uri=True)
                try:
                    ranked_txt, _ = core.rank_many(c_ro, ["qg_txt_kind_77 quarterly review"], semantic=False)
                    self.assertEqual(core.kind_of(txt_p), "doc")
                    scores = {p: sc for p, _, _, _, sc, _ in ranked_txt}
                    self.assertGreater(scores[txt_p], 0.9 / (core.RRF_K + 2))
                    for r_i, (rp, *_) in enumerate(ranked_txt, 1):
                        if rp in (txt_p, md_p):
                            self.assertAlmostEqual(scores[rp], 1.0 / (core.RRF_K + r_i), places=6)

                    # #5 both active copies kept; archive copy excluded
                    ranked_dup, _ = core.rank(c_ro, "qg_dup_token_88")
                    dup_paths = {p for p, *_ in ranked_dup}
                    self.assertEqual(dup_paths, {act1, act2})
                    self.assertNotIn(arch, dup_paths)
                finally:
                    c_ro.close()
            finally:
                core.CFG, core.HOME = old_cfg, old_home

    def test_usage_log_env_and_config_isolation(self):
        import types
        from sieve import usage

        with tempfile.TemporaryDirectory() as t:
            log_file = Path(t) / "usage.jsonl"
            cfgp = Path(t) / "config.json"
            old_cfg = core.CFG
            old_env = os.environ.get("SIEVE_USAGE_LOG")
            args = types.SimpleNamespace(queries=["alpha probe"], file=None)
            try:
                # Must-fire: writes when enabled via config path
                os.environ.pop("SIEVE_USAGE_LOG", None)
                cfgp.write_text(json.dumps({"roots": [], "usage_log": str(log_file)}))
                core.reload(str(cfgp))
                usage.record("find", args, 0.1, results=1)
                self.assertTrue(log_file.is_file())
                self.assertEqual(len(log_file.read_text().splitlines()), 1)

                # Must-stay-silent: disabled via SIEVE_USAGE_LOG env var (overrides config)
                for off_val in ("0", "false", "off", "none", "no", ""):
                    os.environ["SIEVE_USAGE_LOG"] = off_val
                    usage.record("find", args, 0.1, results=1)
                self.assertEqual(len(log_file.read_text().splitlines()), 1)

                # Must-fire: SIEVE_USAGE_LOG env path redirects writes away from config path
                env_log = Path(t) / "env_usage.jsonl"
                os.environ["SIEVE_USAGE_LOG"] = str(env_log)
                usage.record("find", args, 0.2, results=2)
                self.assertTrue(env_log.is_file())
                self.assertEqual(len(env_log.read_text().splitlines()), 1)
                self.assertEqual(len(log_file.read_text().splitlines()), 1)

                # Must-stay-silent: disabled via config usage_log: false
                os.environ.pop("SIEVE_USAGE_LOG", None)
                cfgp.write_text(json.dumps({"roots": [], "usage_log": False}))
                core.reload(str(cfgp))
                self.assertIsNone(usage.log_path())
                usage.record("find", args, 0.1, results=1)
                self.assertEqual(len(log_file.read_text().splitlines()), 1)
            finally:
                core.CFG = old_cfg
                if old_env is None:
                    os.environ.pop("SIEVE_USAGE_LOG", None)
                else:
                    os.environ["SIEVE_USAGE_LOG"] = old_env

    def test_rsi_target1_query_parsing_and_named_file_boost(self):
        # 1. Must-fire: wrapped long sentence quote (>6 words / >64 chars) unpacks into terms
        long_q = '"What is the complete required content of a production rollout plan for introducing a new model version?"'
        p_long, _, gr_long = core.parse_query(long_q)
        self.assertEqual(gr_long, [])
        self.assertIn(" OR ", p_long)
        self.assertIn('"production"', p_long)
        self.assertIn('"rollout"', p_long)

        # Must-stay-silent: short exact phrase stays intact as a literal phrase
        p_short, _, _ = core.parse_query('how to check "cold start" latency')
        self.assertIn('"cold start"', p_short)

        # 2. Must-fire: long-query filler pruning (>=12 non-stop tokens) drops scaffolding words
        verbose_q = (
            "Please based extract relevant information existing documents files folder "
            "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu"
        )
        p_verb, _, _ = core.parse_query(verbose_q)
        self.assertNotIn('"please"', p_verb.lower())
        self.assertNotIn('"relevant"', p_verb.lower())
        self.assertIn('"alpha"', p_verb.lower())
        self.assertIn('"lambda"', p_verb.lower())

        # Must-stay-silent: short query (<12 non-stop tokens) keeps words untouched
        p_keep, _, _ = core.parse_query("find relevant files alpha beta")
        self.assertIn('"relevant"', p_keep.lower())
        self.assertIn('"files"', p_keep.lower())

        # 3. Must-fire: explicit named filename boost (<= rare_id_max_docs) beats generic body-match doc
        #    Must-stay-silent: absent filename and high-frequency filename (> rare_id_max_docs) do not boost
        with tempfile.TemporaryDirectory() as t:
            target = write(t, "reports/monthly_alpha_report_01.txt", "Brief summary row.\n")
            distractor = write(
                t,
                "notes/generic.md",
                "# Generic\n" + ("monthly alpha report summary analysis overview " * 12) + "\n",
            )
            # 12 common-named files (> rare_id_max_docs=10) must NOT receive needle boost
            for i in range(12):
                write(t, f"bulk_{i:02d}/common_notes.md", f"Common note {i} with plain content.\n")
            cfgp = Path(t) / "cfg.json"
            cfgp.write_text(json.dumps({
                "roots": [t],
                "index": str(Path(t) / "i.sqlite"),
                "rare_id_max_docs": 10,
                "usage_log": False,
            }))
            old_cfg = core.CFG
            try:
                core.reload(str(cfgp))
                c, _ = core.connect()
                core.build(c, verbose=False)
                core.load_docs(c)
                ranked, _ = core.rank_many(
                    c,
                    ["Extract monthly alpha summary from `monthly_alpha_report_01.txt` and missing_file_99.txt"],
                    semantic=False,
                )
                self.assertGreaterEqual(len(ranked), 2)
                self.assertEqual(ranked[0][0], target)
                self.assertNotEqual(ranked[0][0], distractor)
                # Absent filename returns no spurious bonus; high-frequency filename stays unboosted
                r_common, _ = core.rank_many(c, ["common_notes.md plain content"], semantic=False)
                common_hits = [r for r in r_common if r[0].endswith("common_notes.md")]
                self.assertEqual(len(common_hits), 12)
                # Verify all hits stay at pure RRF rank score (no rare_bonus added)
                self.assertLessEqual(r_common[0][4], 1.0 / (core.RRF_K + 1) + 1e-9)
                c.close()
            finally:
                core.CFG = old_cfg

    def test_within_none_coercion_and_records_guards(self):
        from sieve import records as RC

        # 1. Must-fire / must-stay-silent: within=None matches within="" instead of filtering out everything
        with tempfile.TemporaryDirectory() as t:
            p_a = write(t, "alpha/note.md", "# Alpha\nCalibration curve for zeolite sample.\n")
            p_b = write(t, "beta/other.md", "# Beta\nUnrelated timber acoustics note.\n")
            cfgp = Path(t) / "cfg.json"
            cfgp.write_text(json.dumps({"roots": [t], "index": str(Path(t) / "i.sqlite"), "usage_log": False}))
            old_cfg = core.CFG
            try:
                core.reload(str(cfgp))
                c, _ = core.connect()
                core.build(c, verbose=False)
                core.load_docs(c)
                r_empty, _ = core.rank_many(c, ["zeolite calibration"], within="", semantic=False)
                r_none, _ = core.rank_many(c, ["zeolite calibration"], within=None, semantic=False)
                self.assertEqual([r[0] for r in r_none], [r[0] for r in r_empty])
                self.assertEqual(r_none[0][0], p_a)
                r_raw_none, _, _ = core._rank_raw(c, "zeolite calibration", within=None)
                self.assertEqual([r[0] for r in r_raw_none], [p_a])
                # Must-stay-silent: real within filter still excludes non-matching paths
                r_filt, _ = core.rank_many(c, ["zeolite calibration"], within="beta", semantic=False)
                self.assertEqual(r_filt, [])
                self.assertNotEqual(p_b, p_a)
                c.close()
            finally:
                core.CFG = old_cfg

        # 2. Records guards on a >= 20 record catalog with a hub doc (fan-in=6) and dedicated doc (fan-in=1)
        hub_doc = "/tmp/ws/hub/protocol.md"
        ded_doc = "/tmp/ws/unit/diagnostics.md"
        recs = {}
        for i in range(24):
            rid = f"F-{i:03d}"
            r = RC.Rec({
                "record": rid,
                "kind": "finding",
                "headline": f"unit{i} shared alpha beta gamma delta baseline",
                "text": f"unit{i} topic{i} shared alpha beta gamma delta baseline",
                "status": "current",
                "checks": [],
            })
            if i < 6:
                r.cites.append((hub_doc, "1"))
            if i == 10:
                r.cites.append((ded_doc, "1"))
                r.headline = "unit10 unique xenon catalyst finding"
                r.text = "unit10 unique xenon catalyst finding"
            recs[rid] = r
        rs = RC.Records(recs, [("/tmp/ws/graph.json", {"written": "2027-01-01"})])

        # Low-degree cite route must-fire when dedicated doc leads (i=0, fan-in=1, zero lexical overlap)
        shown_ld = []
        RC.block(rs, ["paraphrased unindexed terms"], [ded_doc], shown=shown_ld)
        self.assertEqual(shown_ld, ["F-010"])

        # Low-degree cite route must-stay-silent behind a hub doc (fan-in=6 at i=0)
        shown_hub_first = []
        RC.block(rs, ["paraphrased unindexed terms"], [hub_doc, ded_doc], shown=shown_hub_first)
        self.assertEqual(shown_hub_first, [])

        # Hub splash & OOV rare-term decoy must-stay-silent
        shown_gen = []
        RC.block(rs, ["shared alpha beta gamma delta"], [hub_doc], shown=shown_gen)
        self.assertEqual(shown_gen, [])
        shown_decoy = []
        RC.block(rs, ["shared alpha beta gamma unit0 rarestabsentterm"], [hub_doc], shown=shown_decoy)
        self.assertEqual(shown_decoy, [])

        # Specific recorded query must-fire (and suppress unrelated loose hub siblings)
        shown_pos = []
        RC.block(rs, ["xenon catalyst finding"], [hub_doc, ded_doc], shown=shown_pos)
        self.assertEqual(shown_pos, ["F-010"])
        # Multi-wording query with one OOV verb and >= 2 specific terms still fires
        shown_multi = []
        RC.block(rs, ["xenon catalyst shared unindexedverb"], [ded_doc], shown=shown_multi)
        self.assertEqual(shown_multi, ["F-010"])
