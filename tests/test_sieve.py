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

    def test_threads(self):
        self.assertEqual(core.thread_of(os.path.join(self.root, "exp-a/sub/deep.md")),
                         os.path.join(self.root, "exp-a"))
        out = core.cast(self.c, ["throughput", "speed"], n=10)
        self.assertTrue(out["threads"])
        self.assertIn("lineage", out["candidates"][0])


if __name__ == "__main__":
    unittest.main()
