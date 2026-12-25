"""Which transcript `gaps --transcript auto` reads, parallel index refreshes, and a stable ranking order.
Run: python3 -m unittest discover tests"""
import contextlib, io, json, os, re, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

SRC = str(Path(__file__).resolve().parent.parent / "src")
sys.path.insert(0, SRC)
from sieve import core  # noqa: E402
from sieve import gaps as G  # noqa: E402


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


def call(tid, command=None, **inp):
    """An assistant record holding one tool call."""
    if command is not None:
        inp["command"] = command
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": "Bash",
                                                          "input": inp}]}}


def result(tid, text="ok"):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]}}


def transcript(path, records, age=0):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in records))
    if age:
        t = time.time() - age
        os.utime(path, (t, t))
    return str(path)


ARGV = ["gaps", "throughput gate", "queue depth", "--transcript", "auto"]
CMD = '~/bin/sieve gaps "throughput gate" "queue depth" --transcript auto 2>&1 | head -40'


class TranscriptAuto(unittest.TestCase):
    """The transcript chosen must record this very call as running; a subagent inherits its parent's session id."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)
        self.cwd = os.path.join(self.home, "proj")
        os.makedirs(self.cwd)
        self.folder = Path(self.home, ".claude", "projects", re.sub(r"[^A-Za-z0-9]", "-", self.cwd))
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID")}
        env["HOME"] = self.home
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def session(self, sid, main_records, subagents=(), age=0):
        main = transcript(self.folder / f"{sid}.jsonl", main_records, age)
        subs = [transcript(self.folder / sid / "subagents" / f"agent-{k}.jsonl", recs, age)
                for k, recs in enumerate(subagents)]
        return main, subs

    def test_subagent_gets_its_own_transcript(self):
        # the parent ran the same command earlier (finished) and is now waiting on an Agent call whose prompt
        # quotes it; the subagent's transcript holds the running call
        parent = [call("p1", CMD), result("p1"), call("p2", prompt=f"run `{CMD}` when done")]
        sub = [call("s1", "cat notes.md"), result("s1", "x" * 40), call("s2", CMD)]
        main, subs = self.session("aaaaaaaa-1111", parent, [[call("o1", "ls"), result("o1")], sub])
        os.utime(main, (time.time() + 5,) * 2)                    # the parent's file is the newest
        os.environ["CLAUDE_CODE_SESSION_ID"] = "aaaaaaaa-1111"
        path, why = G.auto_transcript(ARGV, cwd=self.cwd, tries=1)
        self.assertEqual(path, subs[1], why)

    def test_main_session_still_found(self):
        main, _ = self.session("bbbbbbbb-2222", [call("m1", "ls"), result("m1"), call("m2", CMD)],
                               [[call("s1", CMD), result("s1")]])          # a subagent's finished run of it
        os.environ["CLAUDE_CODE_SESSION_ID"] = "bbbbbbbb-2222"
        self.assertEqual(G.auto_transcript(ARGV, cwd=self.cwd, tries=1), (main, ""))

    def test_unconfirmed_fails_closed(self):
        self.session("cccccccc-3333", [call("m1", CMD), result("m1")])     # finished, not running
        os.environ["CLAUDE_CODE_SESSION_ID"] = "cccccccc-3333"
        path, why = G.auto_transcript(ARGV, cwd=self.cwd, tries=1)
        self.assertIsNone(path)
        self.assertIn("records this `sieve gaps` call as running", why)

    def test_same_call_running_twice_is_ambiguous(self):
        self.session("dddddddd-4444", [call("m1", "ls")], [[call("a", CMD)], [call("b", CMD)]])
        os.environ["CLAUDE_CODE_SESSION_ID"] = "dddddddd-4444"
        path, why = G.auto_transcript(ARGV, cwd=self.cwd, tries=1)
        self.assertIsNone(path)
        self.assertIn("2 transcripts", why)

    def test_folder_fallback_confirms_too(self):
        # no session id: two sessions share the folder; the newest file is the other session's
        _, subs = self.session("eeeeeeee-5555", [call("m1", "ls")], [[call("s1", CMD)]], age=60)
        self.session("ffffffff-6666", [call("m1", "cat x"), result("m1")])
        path, why = G.auto_transcript(ARGV, cwd=self.cwd, tries=1)
        self.assertEqual(path, subs[0], why)

    def test_mcp_call_is_found_in_either_harness(self):
        """Claude Code names the MCP tool; Antigravity wraps it in call_mcp_tool (shape from real transcripts)."""
        w = {"wordings": ["throughput gate", "queue depth"]}
        def cc(name, inp):
            return {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "m1", "name": name, "input": inp}]}}
        tr = Path(self.cwd) / "one.jsonl"
        gaps_tool = "mcp__sieve-scribe__sieve_gaps"
        for argv in (ARGV, ARGV + ["--seen", "a.md", "b.md", "-n", "5"]):
            transcript(tr, [cc(gaps_tool, w)])
            self.assertTrue(any(G._call_matches(n, a, argv) for n, a in G._running_calls(tr)))
        for silent in ([cc(gaps_tool, {"wordings": ["other"]})], [cc("mcp__x__sieve_find", w)],
                       [cc(gaps_tool, w), result("m1")]):
            transcript(tr, silent)
            self.assertFalse(any(G._call_matches(n, a, ARGV) for n, a in G._running_calls(tr)))
        for args in (w, json.dumps(w)):
            ag = {"ServerName": "sieve-scribe", "ToolName": "sieve_gaps", "Arguments": args}
            self.assertTrue(G._call_matches("call_mcp_tool", ag, ARGV))
        self.assertFalse(G._call_matches("call_mcp_tool", {"ToolName": "sieve_show", "Arguments": w}, ARGV))

    def test_runs_this(self):
        os.environ["W"] = "queue depth"
        want = ARGV
        self.assertTrue(G.runs_this(CMD, want))
        self.assertTrue(G.runs_this("cd /x && python3 -m sieve gaps 'throughput gate' \"$W\" --transcript auto", want))
        self.assertTrue(G.runs_this("cat <<'EOF'\nit's\nEOF\nsieve gaps \"throughput gate\" \"queue depth\" "
                                    "--transcript auto", want))
        self.assertFalse(G.runs_this('sieve gaps "throughput gate" --transcript auto', want))      # other args
        self.assertFalse(G.runs_this('echo gaps "throughput gate" "queue depth" --transcript auto', want))
        self.assertFalse(G.runs_this('sieve gaps "throughput gate" "queue depth" "more" --transcript auto',
                                     want[:3]))

    def test_cli_says_not_confirmed_and_counts_nothing_seen(self):
        from sieve import cli
        r = os.path.join(self.home, "docs")
        write(r, "a.md", "# Throughput gate\nbatching lifted paragraph throughput from 41.5 to 87.25 per second\n")
        cfgp = write(self.home, "config.json", json.dumps({"roots": [r], "index": os.path.join(self.home, "i.sqlite"),
                                                           "usage_log": False}))
        # a stale transcript for this folder that read a.md: the old fallback would count it as seen
        transcript(self.folder / "old.jsonl", [call("m1", "cat a.md"), result("m1", Path(r, "a.md").read_text())])
        old = core.CFG
        core.reload(cfgp)
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()), \
                    mock.patch.object(os, "getcwd", return_value=self.cwd):
                cli.main(["gaps", "throughput gate", "--transcript", "auto"])
            out = buf.getvalue()
        finally:
            core.CFG = old
        self.assertIn("transcript not confirmed: none of", out)
        self.assertIn("pass --seen or --transcript PATH", out)
        self.assertIn("0 seen", out)

    def test_antigravity_auto_transcript_and_seen(self):
        brain = Path(self.home) / ".gemini" / "antigravity" / "brain"
        ag = brain / "conv-9999-aaaa" / ".system_generated" / "logs" / "transcript_full.jsonl"
        ag.parent.mkdir(parents=True, exist_ok=True)
        line_text = "batching lifted paragraph throughput from 41.5 to 87.25 per second"
        rows = [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>status?</USER_REQUEST>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE",
             "tool_calls": [{"name": "read_file", "args": {"Path": "/tmp/a.md"}}]},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC",
             "content": f"Created At: x\nCompleted At: y\nShowing lines 1-2 of 2\n# Throughput gate\n{line_text}\n"},
            {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE",
             "tool_calls": [{"name": "mcp_sieve-scribe_sieve_gaps",
                             "args": {"wordings": ["throughput gate", "queue depth"]}}]},
        ]
        ag.write_text("".join(json.dumps(r) + "\n" for r in rows))
        with mock.patch.object(G, "_ag_brain_dirs", return_value=[brain]):
            path, why = G.auto_transcript(ARGV, cwd=self.cwd, tries=1)
        self.assertEqual(path, str(ag), why)
        seen = G.seen_from_transcript(path)
        self.assertIn(line_text, seen)
        # Also verify passing transcript.jsonl resolves to sibling transcript_full.jsonl
        compact = ag.with_name("transcript.jsonl")
        compact.write_text("{}\n")
        self.assertIn(line_text, G.seen_from_transcript(str(compact)))


WORKER = """
import sys, time
sys.path.insert(0, {src!r})
from sieve import core
core.reload({cfg!r})
while time.time() < {start}:
    time.sleep(0.001)
c, w = core.connect()
core.refresh(c, w)
print("ok")
"""


class ConcurrentRefresh(unittest.TestCase):
    """Several processes refreshing one index at once: none crashes, the index ends whole."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = os.path.realpath(self.tmp.name)
        self.root = os.path.join(t, "docs")
        self.files = [write(self.root, f"n{i:03d}.md", f"# Note {i}\nfirst text {i}\n## More\nbody {i}\n")
                      for i in range(300)]
        self.cfg = write(t, "config.json", json.dumps({"roots": [self.root], "index": os.path.join(t, "i.sqlite"),
                                                       "usage_log": False}))
        self.old = core.CFG
        core.reload(self.cfg)
        c, _ = core.connect()
        core.build(c, verbose=False)
        c.close()

    def tearDown(self):
        core.CFG = self.old
        self.tmp.cleanup()

    def touch_all(self, tag):
        for i, p in enumerate(self.files):
            Path(p).write_text(f"# Note {i} {tag}\nchanged text {i}\n## More\nbody {i} {tag}\n")

    def check_whole(self):
        c, _ = core.connect()
        try:
            self.assertEqual(c.execute("select count(*) from docs").fetchone()[0], len(self.files))
            self.assertEqual(c.execute("select count(*) from secs where doc not in (select id from docs)")
                             .fetchone()[0], 0)
            self.assertEqual(c.execute("select count(*) from docs where id not in (select doc from secs)")
                             .fetchone()[0], 0)
            self.assertEqual(c.execute("select count(*) from fts").fetchone()[0],
                             c.execute("select count(*) from secs").fetchone()[0])
        finally:
            c.close()

    def test_parallel_refreshes_do_not_crash(self):
        self.touch_all("v2")
        start = time.time() + 1.5
        code = WORKER.format(src=SRC, cfg=self.cfg, start=start)
        procs = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  universal_newlines=True) for _ in range(8)]
        outs = [p.communicate(timeout=120) for p in procs]
        for p, (out, err) in zip(procs, outs):
            self.assertEqual(p.returncode, 0, err)
            self.assertNotIn("Traceback", err)
            self.assertNotIn("not refreshed", err)
            self.assertEqual(out.strip(), "ok")
        self.check_whole()
        c, _ = core.connect()
        self.assertEqual(c.execute("select count(*) from fts where fts match 'v2'").fetchone()[0], 2 * len(self.files))
        c.close()

    def test_refresh_in_progress_uses_index_as_is(self):
        import fcntl
        self.touch_all("v3")
        with open(str(core.CFG.index) + ".lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)                     # another process is refreshing
            c, w = core.connect()
            err = io.StringIO()
            with mock.patch.object(core, "REFRESH_WAIT", 0.2), contextlib.redirect_stderr(err):
                core.refresh(c, w)
            self.assertIn("another sieve is refreshing the index", err.getvalue())
            self.assertEqual(len(err.getvalue().strip().splitlines()), 1)
            self.assertEqual(c.execute("select count(*) from fts where fts match 'v3'").fetchone()[0], 0)
            fcntl.flock(held, fcntl.LOCK_UN)
        core.refresh(c, w)                                       # free again: it refreshes
        self.assertEqual(c.execute("select count(*) from fts where fts match 'v3'").fetchone()[0], 2 * len(self.files))
        c.close()
        self.check_whole()

    def test_unresolved_backfill_runs_inside_the_serialized_refresh(self):
        """An index from before missing references were kept is backfilled by a refresh, under its lock."""
        import fcntl
        doc = write(self.root, "cites.md", "# Cites\nSee [old](./gone/OLD.md).\n")
        c, w = core.connect()
        core.build(c, verbose=False)
        q = "select count(*) from unresolved u join docs d on d.id=u.doc where d.path=?"
        self.assertEqual(c.execute(q, (doc,)).fetchone()[0], 1)
        c.execute("delete from unresolved")
        c.execute("delete from unresdone")                       # as an index from before the table existed
        c.commit()
        with open(str(core.CFG.index) + ".lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with mock.patch.object(core, "REFRESH_WAIT", 0.2), contextlib.redirect_stderr(io.StringIO()):
                core.refresh(c, w)
            self.assertEqual(c.execute("select count(*) from unresdone").fetchone()[0], 0)   # waited, did nothing
            fcntl.flock(held, fcntl.LOCK_UN)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            core.refresh(c, w)
        self.assertIn("references read for", err.getvalue())
        self.assertEqual(c.execute(q, (doc,)).fetchone()[0], 1)
        self.assertEqual(c.execute("select count(*) from unresdone").fetchone()[0], len(self.files) + 1)
        c.close()


class StableOrder(unittest.TestCase):
    """Equal BM25 scores rank by path, then line, whatever order the sections were indexed in."""

    def test_ties_rank_by_path_and_line(self):
        with tempfile.TemporaryDirectory() as t:
            t = os.path.realpath(t)
            r = os.path.join(t, "docs")
            ps = [write(r, f"{name}.md", f"# Note\nzebra quokka {name}\n") for name in ("b", "c", "d", "e")]
            cfg = write(t, "config.json", json.dumps({"roots": [r], "index": os.path.join(t, "i.sqlite"),
                                                      "usage_log": False}))
            old = core.CFG
            core.reload(cfg)
            try:
                c, _ = core.connect()
                core.build(c, verbose=False)
                a = write(r, "a.md", "# Note\nzebra quokka a\n")          # indexed last: the highest ids
                Path(ps[1]).write_text("# Note\nzebra quokka y\n")       # re-indexed: c.md gets new ids
                core.build(c, verbose=False)
                got = [p for p, _, _, _ in core.rank(c, "zebra quokka")[0]]
                self.assertEqual(got, sorted([a] + ps))
                from sieve import gaps
                score, _ = gaps.rank_sections(c, ["zebra quokka"])
                rows = gaps.section_rows(c, list(score))
                order = [rows[s][0] for s, _ in score.most_common()]
                self.assertEqual(order, sorted([a] + ps))
                c.close()
            finally:
                core.CFG = old


if __name__ == "__main__":
    unittest.main()
