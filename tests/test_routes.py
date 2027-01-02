"""Routes V1: learning what each find led to from (made-up) Claude Code transcripts, and the replay eval.
Run: python3 -m unittest discover tests"""
import argparse, contextlib, datetime, io, json, os, sys, tempfile, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, routes  # noqa: E402

NOW = time.time() + 3600                     # transcript times after the documents were written


def iso(offset, base=None):
    t = (base if base is not None else NOW) + offset
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return str(p)


class Transcript:
    """Builds one transcript file record by record, in Claude Code's shapes."""

    def __init__(self, path, cwd):
        self.path, self.cwd, self.recs, self.t, self.n = path, cwd, [], 0, 0

    def _ts(self, at=None):
        self.t += 1
        return at or iso(self.t)

    def user(self, text, **extra):
        self.recs.append({"type": "user", "timestamp": self._ts(), "cwd": self.cwd,
                          "message": {"role": "user", "content": text}, **extra})
        return self

    def tool(self, name, inp, result="", at=None):
        self.n += 1
        tid = f"toolu_{self.n}"
        self.recs.append({"type": "assistant", "timestamp": self._ts(at), "cwd": self.cwd,
                          "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}})
        self.recs.append({"type": "api-request-blob", "timestamp": self._ts(), "message": {"content": "dup"}})
        self.recs.append({"type": "user", "timestamp": self._ts(), "cwd": self.cwd, "message": {"content": [
            {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": result}]}]}})
        return self

    def find(self, wordings, shown=(), result=None, at=None):
        cmd = "~/bin/sieve find " + " ".join(f'"{w}"' for w in wordings) + " -n 5 --in work 2>&1 | head -80"
        out = result if result is not None else "".join(
            f"\n{routes.tilde(p)}  (2026-12-01, 3 section hits)\n   [note]\n" for p in shown)
        return self.tool("Bash", {"command": cmd, "description": "search"}, out, at)

    def wide(self, run, result, at=None):
        return self.tool("Bash", {"command": f"~/bin/sieve wide --next {run} 2>&1"}, result, at)

    def read(self, path, at=None):
        return self.tool("Read", {"file_path": path}, "text", at)

    def say(self, text):
        self.recs.append({"type": "assistant", "timestamp": self._ts(), "cwd": self.cwd,
                          "message": {"content": [{"type": "text", "text": text}]}})
        return self

    def save(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.path).write_text("".join(json.dumps(r) + "\n" for r in self.recs))
        return self


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.t = os.path.realpath(cls.tmp.name)
        r = os.path.join(t, "work")
        cls.A = write(r, "exp-a/alpha-notes.md", "# Widget speed\nThe widget grades 120 paragraphs per second.\n")
        cls.B = write(r, "exp-b/beta-notes.md", "# Widget memory\nThe widget uses 2 GB.\n")
        cls.C = write(r, "exp-c/gamma-notes.md", "# Widget plan\nMeasure the widget.\n")
        cls.D = write(r, "exp-d/delta-notes.md", "# Widget budget\nThe widget costs 3 dollars.\n")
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

    def setUp(self):
        self.d = tempfile.mkdtemp(dir=self.t)
        self.projects = os.path.join(self.d, "projects")
        self.saved = dict(core.CFG.data)
        core.CFG.data.update({"routes_store": os.path.join(self.d, "routes.jsonl"),
                              "usage_log": os.path.join(self.d, "usage.jsonl"),
                              "routes_transcripts": [os.path.join(self.projects, "*", "*.jsonl"),
                                                     os.path.join(self.projects, "*", "*", "subagents", "*.jsonl")]})
        self.live = os.environ.pop("CLAUDE_CODE_SESSION_ID", None)      # the session running these tests
        self.live_ag = os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)

    def tearDown(self):
        core.CFG.data.clear()
        core.CFG.data.update(self.saved)
        if self.live is not None:
            os.environ["CLAUDE_CODE_SESSION_ID"] = self.live
        if self.live_ag is not None:
            os.environ["ANTIGRAVITY_CONVERSATION_ID"] = self.live_ag

    def tr(self, session="s1", project="-work-proj"):
        return Transcript(os.path.join(self.projects, project, f"{session}.jsonl"), os.path.join(self.t, "work"))

    def learn(self, full=False, **kw):
        kw.setdefault("settle_s", 0)                                       # transcripts here were just written
        return routes.learn(full, show=lambda *_: None, conn=self.c, **kw)

    def finds(self):
        return list(routes.fold().values())                               # store order = transcript order

    # 1
    def test_one_find_one_open(self):
        self.tr().user("how fast is the widget?").find(["widget speed"], [self.A]) \
            .read(self.A).read(self.B).say("beta-notes.md has the memory number").save()
        got = self.learn()
        self.assertEqual((got["finds"], got["opens"]), (1, 2))
        [f] = self.finds()
        self.assertEqual(f["wordings"], ["widget speed"])                  # flags, values and the pipe dropped
        self.assertEqual(f["shown"], [routes.tilde(self.A)])
        self.assertEqual(f["shown_src"], "transcript")
        self.assertEqual(f["transcript"], "-work-proj/s1.jsonl")
        opens = {o["doc"]: o for o in f["opens"]}
        self.assertTrue(opens[routes.tilde(self.A)]["in_shown"])
        self.assertFalse(opens[routes.tilde(self.B)]["in_shown"])
        self.assertTrue(opens[routes.tilde(self.B)]["cited"])
        self.assertFalse(opens[routes.tilde(self.A)]["cited"])
        self.assertTrue(opens[routes.tilde(self.B)]["doc"].startswith("~/"))

    # 2
    def test_open_after_second_find_belongs_to_it(self):
        self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.A) \
            .find(["widget memory"], [self.B]).read(self.B).tool("Bash", {"command": f"sed -n 1,5p {self.C}"}).save()
        self.learn()
        f1, f2 = self.finds()
        self.assertEqual([o["doc"] for o in f1["opens"]], [routes.tilde(self.A)])
        self.assertEqual([o["doc"] for o in f2["opens"]], [routes.tilde(self.B), routes.tilde(self.C)])

    # 3
    def test_pointer_rule(self):
        self.tr().user("check beta-notes.md for the widget").find(["widget memory"], [self.A]) \
            .read(self.B).read(self.C).save()
        self.learn()
        [f] = self.finds()
        self.assertEqual([o["doc"] for o in f["opens"]], [routes.tilde(self.C)])

    # 4
    def test_hand_backs_and_notifications_start_no_turn(self):
        self.tr().user("widget?").find(["widget speed"], [self.A]) \
            .user("Another Claude session sent a message:\n<agent-message from=\"x\">done</agent-message>") \
            .user("<task-notification>agent finished</task-notification>") \
            .user("Base directory for this skill: /x", isMeta=True) \
            .user([{"type": "text", "text": "<system-reminder>context</system-reminder>"}]) \
            .read(self.B).save()
        self.learn()
        [f] = self.finds()
        self.assertEqual([o["doc"] for o in f["opens"]], [routes.tilde(self.B)])

    # 5
    def test_shown_list_sources(self):
        at = NOW + 50
        local = datetime.datetime.fromtimestamp(at + 3).isoformat(timespec="seconds")   # usage.jsonl: local time
        Path(core.CFG.data["usage_log"]).write_text(json.dumps(
            {"ts": local, "cmd": "find", "session": "s1", "queries": ["widget plan"],
             "returned": [[routes.tilde(self.C), [1]]]}) + "\n")
        self.tr().user("plan?").find(["widget plan"], [self.A], at=iso(50)).read(self.C) \
            .find(["widget speed"], [self.A]).read(self.A) \
            .find(["widget memory"], result="Output too large (40KB). Full output saved").read(self.B).save()
        self.learn()
        f1, f2, f3 = self.finds()
        self.assertEqual((f1["shown_src"], f1["shown"]), ("usage", [routes.tilde(self.C)]))
        self.assertTrue(f1["opens"][0]["in_shown"])
        self.assertEqual((f2["shown_src"], f2["shown"]), ("transcript", [routes.tilde(self.A)]))
        self.assertEqual((f3["shown_src"], f3["shown"]), ("none", []))
        self.assertIsNone(f3["opens"][0]["in_shown"])

    # 6
    def test_idempotent_and_cursor(self):
        t = self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        self.assertEqual(self.learn()["finds"], 1)
        size = os.path.getsize(core.CFG.data["routes_store"])
        self.assertEqual(self.learn(), {"files": 0, "finds": 0, "opens": 0})
        self.assertEqual(os.path.getsize(core.CFG.data["routes_store"]), size)   # no change, no new cursor
        t.user("and memory?").find(["widget memory"], [self.B]).read(self.C).save()
        got = self.learn()
        self.assertEqual((got["files"], got["finds"], got["opens"]), (1, 1, 1))
        before = routes.fold()
        self.assertEqual(self.learn(full=True)["finds"], 0)
        self.assertEqual(routes.fold(), before)

    # 7
    def test_stamps(self):
        sha = dict(self.c.execute("select path, sha from docs"))
        self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.B) \
            .read(self.C, at=iso(0, base=time.time() - 10 * 365 * 86400)).save()    # read before C was written
        self.learn()
        opens = {o["doc"]: o for o in self.finds()[0]["opens"]}
        self.assertEqual(opens[routes.tilde(self.B)]["sha"], sha[self.B])
        self.assertIsNone(opens[routes.tilde(self.C)]["sha"])

    # 8
    def test_privacy_and_exclusions(self):
        self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        core.CFG.data["usage_log_queries"] = False
        self.learn()
        self.assertFalse(Path(core.CFG.data["routes_store"]).exists())
        core.CFG.data["usage_log_queries"] = True
        # a session that touched the eval material: dropped whole, its subagents too
        self.tr("s2").user("widget?").find(["widget memory"], [self.A]).read(self.B) \
            .tool("Bash", {"command": "cat ~/eval/cases.json"}).save()
        Transcript(os.path.join(self.projects, "-work-proj", "s2", "subagents", "agent-1.jsonl"), self.t) \
            .user("subagent prompt").find(["widget plan"], [self.A]).read(self.C).save()
        self.tr("s3", project="-work-scratch-a").user("widget?").find(["widget plan"], [self.A]).read(self.C).save()
        core.CFG.data["routes_exclude"] = {"text_re": r"cases\.json", "projects": ["*scratch-*"]}
        self.learn()
        self.assertEqual({f["session"] for f in self.finds()}, {"s1"})

    def test_subagent_session_is_the_parent(self):
        Transcript(os.path.join(self.projects, "-work-proj", "s9", "subagents", "agent-1.jsonl"), self.t) \
            .user("You are a reader. Find the widget speed.").find(["widget speed"], [self.A]).read(self.B).save()
        self.learn()
        [f] = self.finds()
        self.assertEqual((f["session"], f["subagent"]), ("s9", True))
        self.assertEqual(f["transcript"], "-work-proj/s9/subagents/agent-1.jsonl")

    def test_live_session_skipped(self):
        self.tr("live").user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        os.environ["CLAUDE_CODE_SESSION_ID"] = "live"
        try:
            self.assertEqual(self.learn()["finds"], 0)
        finally:
            del os.environ["CLAUDE_CODE_SESSION_ID"]
        self.assertEqual(self.learn()["finds"], 1)                         # retried once the session is over

    def test_shell_parsing(self):
        tok = routes._split
        self.assertEqual(routes.find_wordings(tok('sieve find "a b" -n 9 --since 2026-01-01 c 2>/dev/null')), ["a b", "c"])
        self.assertEqual(routes.find_wordings(tok('/x/bin/sieve find "[a]" q > out.txt')), ["q"])
        self.assertIsNone(routes.find_wordings(tok('grep "sieve find" log.txt')))
        self.assertIsNone(routes.find_wordings(tok("sieve gaps x")))
        steps = routes.bash_steps(f'cd {self.t}/work && cat exp-a/alpha-notes.md | head && ~/bin/sieve show '
                                  f'exp-b/beta-notes.md 12', "/elsewhere", (".md",))
        self.assertEqual(steps, [("open", self.A), ("open", self.B)])

    # 9
    def test_find_output_untouched(self):
        a = argparse.Namespace(queries=["widget speed", "widget memory"], within="", since=None, all_terms=False,
                               n=10, recent=False)
        outs = []
        for on in (True, False):
            core.CFG.data["routes"] = on
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli.cmd_find(self.c, a)
            outs.append(buf.getvalue())
        self.assertEqual(outs[0], outs[1])
        self.assertIn("alpha-notes.md", outs[0])

    # 10
    def test_eval_arithmetic(self):
        ev, n = [], [0]

        def find(session, ts, wordings, opens, shown=(), not_shown=()):
            n[0] += 1
            fid = f"f_{n[0]:012x}"
            ev.append({"ev": "find", "v": 1, "id": fid, "session": session, "call_ts": iso(ts), "wordings": wordings,
                       "shown": list(shown), "shown_src": "transcript"})
            for d in opens:
                ev.append({"ev": "open", "v": 1, "find": fid, "doc": d, "in_shown": True})   # evidence, no targets
            for d in not_shown:
                ev.append({"ev": "open", "v": 1, "find": fid, "doc": d, "in_shown": False})
            return fid

        ys = [f"~/Y{i}.md" for i in range(5)]
        find("s1", 10, ["widget speed"], ["~/X.md", "~/Z.md"])               # the route F should get
        find("s2", 20, ["cats"], ys + ["~/Z.md"])                             # popularity favours Y*, Z
        find("s3", 30, ["dogs"], ys + ["~/Z.md"])
        find("s4", 40, ["widget speed"], ["~/W.md"])                         # F's own session: ignored
        fid = find("s4", 50, ["widget speed numbers"], [], shown=["~/Z.md"], not_shown=["~/X.md"])
        rows, tot = routes.replay(routes.fold(ev))
        row = next(r for r in rows if r["id"] == fid)
        for m in ("fts", "fts-idf", "overlap"):
            got = row["matchers"][m]
            self.assertEqual(got["block"], ["~/X.md"], m)                    # no Z (shown), no W (same session)
            self.assertEqual((got["route_hits"], got["pop_hits"]), (1, 0), m)
        self.assertEqual(row["popularity"], ys)
        self.assertNotIn("~/Z.md", row["popularity"])
        self.assertEqual(tot["fts-idf"]["eligible"], 1)
        self.assertEqual(tot["fts-idf"]["route_hits"], 1)
        self.assertEqual(tot["fts-idf"]["hit_finds"], 1)

    # 11
    def test_gate_line(self):
        self.assertTrue(routes.gate_line(29, 10, 5).startswith("gate not met (eligible 29/30"))
        self.assertEqual(routes.gate_line(30, 10, 5), "GATE MET")
        self.assertTrue(routes.gate_line(30, 10, 6).startswith("gate not met"))
        self.assertTrue(routes.gate_line(30, 9, 0).startswith("gate not met"))

    def test_stats_and_eval_run(self):
        self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        self.learn()
        lines = []
        routes.stats(show=lines.append)
        routes.eval_(show=lines.append)
        text = "\n".join(lines)
        self.assertIn("finds: 1", text)
        self.assertIn("not shown 1", text)
        self.assertIn("eval-ready: 0/30", text)
        self.assertIn("gate not met", text)

    # V1.2: an open belongs to the find that showed it, not just the turn's latest find
    def test_open_goes_to_the_find_that_showed_it(self):
        # three finds back to back, then the opens: each open belongs to the latest find that showed its document
        self.tr().user("widget?").find(["widget speed"], [self.A, self.D]).find(["widget memory"], [self.B]) \
            .find(["widget size"], [self.D]).read(self.A).read(self.B).read(self.C).read(self.D).save()
        self.learn()
        f1, f2, f3 = self.finds()
        by = lambda f: [(o["doc"], o["in_shown"], o["shown_by"]) for o in f["opens"]]
        self.assertEqual(by(f1), [(routes.tilde(self.A), True, "find")])
        self.assertEqual(by(f2), [(routes.tilde(self.B), True, "find")])
        self.assertEqual(by(f3), [(routes.tilde(self.C), False, ""),     # shown by none: stays with the latest
                                  (routes.tilde(self.D), True, "find")])  # shown by 1 and 3: the latest wins

    def test_reopened_document_moves_once(self):
        # opened under find 1, then again after find 2 (which did not show it): one open, under find 1
        self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.A) \
            .find(["widget memory"], [self.B]).read(self.A).save()
        self.learn()
        f1, f2 = self.finds()
        self.assertEqual([o["doc"] for o in f1["opens"]], [routes.tilde(self.A)])
        self.assertEqual(f2["opens"], [])

    def test_open_goes_to_an_earlier_finds_wide_cast(self):
        self.tr().user("survey the widget work").find(["widget"], [self.A]) \
            .wide("20261207-1-ab", self.wide_result([self.C])) \
            .find(["widget memory"], [self.B]).read(self.C).save()
        self.learn()
        f1, f2 = self.finds()
        self.assertEqual([(o["doc"], o["shown_by"]) for o in f1["opens"]], [(routes.tilde(self.C), "wide")])
        self.assertEqual(f2["opens"], [])

    def test_turns_do_not_share_attribution(self):
        # a find in an earlier turn showed A; the open in the next turn stays with that turn's find
        self.tr().user("widget?").find(["widget speed"], [self.A]).say("ok") \
            .user("and memory?").find(["widget memory"], [self.B]).read(self.A).save()
        self.learn()
        f1, f2 = self.finds()
        self.assertEqual(f1["opens"], [])
        self.assertEqual([(o["doc"], o["in_shown"]) for o in f2["opens"]], [(routes.tilde(self.A), False)])

    # V1.1: a wide cast widens what the turn's find showed
    def wide_result(self, shelf=(), also=()):
        lines = "".join(f"  {routes.tilde(p)}  (2026-12-01)  Widget\n" for p in shelf)
        out = (f"Wide cast: {len(shelf)} documents beyond find's top 30 ({len(shelf)} picked from the shelf, 0 from "
               f"bridge wordings)\n\nPicked from the shelf (inside the threads the map step chose):\n{lines}"
               "\nFound through bridge wordings:\n  (none)\n")
        if also:
            out += "\nAlso picked, already in find's top 30: " + ", ".join(routes.tilde(p) for p in also) + "\n"
        return out + "\nNext: open the ones that bear on the question\n"

    def test_wide_result_counts_as_shown(self):
        self.tr().user("survey the widget work").find(["widget"], [self.A]).read(self.B) \
            .tool("Bash", {"command": '~/bin/sieve wide "survey the widget work" -w "widget"'}, "wide cast run: /x/r1") \
            .wide("$R", "shelf: 2 threads, 9 documents listed") \
            .wide("20261207-1-ab", self.wide_result([self.C], also=[self.D])) \
            .read(self.C).read(self.D).read(self.A).save()
        self.learn()
        [f] = self.finds()
        self.assertEqual(f["wide"][0]["shown"], [routes.tilde(self.C), routes.tilde(self.D)])
        self.assertEqual(f["wide"][0]["src"], "transcript")
        got = {o["doc"]: (o["in_shown"], o["shown_by"]) for o in f["opens"]}
        self.assertEqual(got[routes.tilde(self.B)], (False, ""))        # opened before the wide result
        self.assertEqual(got[routes.tilde(self.C)], (True, "wide"))
        self.assertEqual(got[routes.tilde(self.D)], (True, "wide"))
        self.assertEqual(got[routes.tilde(self.A)], (True, "find"))

    def test_wide_run_without_a_find_anchors_its_own_record(self):
        run = routes._run_folder("20261208-1-cd")
        run.mkdir(parents=True, exist_ok=True)
        (run / "run.json").write_text(json.dumps({"wordings": ["widget plan", "widget budget"]}))
        self.tr().user("carry on with the survey").wide("20261208-1-cd", self.wide_result([self.C])) \
            .read(self.C).read(self.D).save()
        self.learn()
        [f] = self.finds()
        self.assertEqual((f["anchor"], f["wordings"]), ("wide", ["widget plan", "widget budget"]))
        self.assertEqual((f["shown"], f["shown_src"]), ([], "anchor"))
        got = {o["doc"]: (o["in_shown"], o["shown_by"]) for o in f["opens"]}
        self.assertEqual(got, {routes.tilde(self.C): (True, "wide"), routes.tilde(self.D): (False, "")})
        rows, tot = routes.replay(routes.fold())
        self.assertEqual(rows, [])                                   # the gate counts finds only
        said = []
        routes.misses(days=3650, show=said.append)
        self.assertIn("wide run, no find in its turn", "\n".join(said))
        self.assertIn(routes.tilde(self.D), "\n".join(said))

    def test_wide_cut_output_uses_result_json_or_is_unknown(self):
        run = Path(self.d) / "wide" / "20261207-2-cd"
        run.mkdir(parents=True)
        finished = datetime.datetime.fromtimestamp(NOW + 3).isoformat(timespec="seconds")     # local, like wide
        (run / "result.json").write_text(json.dumps({"shelf": [routes.tilde(self.C)], "forward": [], "base": [],
                                                    "finished": finished}))
        cut = "Output too large (40KB). Full output saved to: /x/persisted-output.txt"
        self.tr().user("widget?").find(["widget"], [self.A]).wide(str(run), cut, at=iso(1)).read(self.C).read(self.B) \
            .user("again?").find(["widget memory"], [self.A]).wide("$R", cut).read(self.B).save()
        self.learn()
        f1, f2 = self.finds()
        self.assertEqual((f1["wide"][0]["src"], f1["wide"][0]["shown"]), ("result.json", [routes.tilde(self.C)]))
        got = {o["doc"]: o["in_shown"] for o in f1["opens"]}
        self.assertEqual((got[routes.tilde(self.C)], got[routes.tilde(self.B)]), (True, False))
        self.assertEqual(f2["wide"][0]["src"], "none")
        self.assertIsNone(f2["opens"][0]["in_shown"])                   # can't tell whether wide showed it

    def test_eval_treats_wide_shown_as_shown(self):
        ev = [{"ev": "find", "v": 1, "id": "f_1", "session": "s1", "call_ts": iso(1), "wordings": ["widget speed"],
               "shown": [], "shown_src": "transcript"},
              {"ev": "open", "v": 1, "find": "f_1", "doc": "~/X.md", "in_shown": True},
              {"ev": "open", "v": 1, "find": "f_1", "doc": "~/Y.md", "in_shown": True},
              {"ev": "find", "v": 1, "id": "f_2", "session": "s2", "call_ts": iso(2), "wordings": ["widget speed"],
               "shown": [], "shown_src": "transcript", "wide": [{"shown": ["~/X.md"], "src": "transcript"}]},
              {"ev": "open", "v": 1, "find": "f_2", "doc": "~/Y.md", "in_shown": False}]
        rows, _ = routes.replay(routes.fold(ev))
        row = next(r for r in rows if r["id"] == "f_2")
        self.assertEqual(row["matchers"]["fts-idf"]["block"], ["~/Y.md"])     # X: shown by the wide cast
        self.assertNotIn("~/X.md", row["popularity"])

    def test_shell_parsing_wide(self):
        tok = routes._split
        self.assertEqual(routes.wide_run(tok("~/bin/sieve wide --next /x/run 2>&1")), "/x/run")
        self.assertEqual(routes.wide_run(tok("sieve wide --next $R")), "")
        self.assertIsNone(routes.wide_run(tok('sieve wide "q" -w a b')))
        self.assertEqual(routes.bash_steps("sieve wide --next r1 && cat a.md", "/w", (".md",)),
                         [("wide", "r1"), ("open", "/w/a.md")])

    # V1.1: session end hook, settle window, lock
    def test_recent_transcripts_wait_unless_their_session_ended(self):
        self.tr("s1").user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        self.tr("s2").user("widget?").find(["widget memory"], [self.A]).read(self.C).save()
        self.assertEqual(self.learn(settle_s=600)["finds"], 0)                # both may still be running
        self.assertEqual(self.learn(settle_s=600, ended=["s1"])["finds"], 1)
        self.assertEqual({f["session"] for f in self.finds()}, {"s1"})
        self.assertEqual(self.learn()["finds"], 1)                           # s2 once it has settled

    def test_hook_learns_the_ended_session(self):
        self.tr("s7").user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        hook = io.StringIO(json.dumps({"session_id": "s7", "hook_event_name": "SessionEnd", "reason": "exit"}))
        said = []
        routes.hook_learn(stdin=hook, show=said.append)
        self.assertEqual([f["session"] for f in self.finds()], ["s7"])
        routes.hook_learn(stdin=io.StringIO("not json"), show=said.append)      # never raises
        self.assertIn("hook learn failed", said[-1])

    def test_misses_lists_opened_but_not_shown(self):
        self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.A).read(self.B).save()
        self.learn()
        said = []
        rows = routes.misses(days=3650, show=said.append)
        self.assertEqual([[o["doc"] for o in r[2]] for r in rows], [[routes.tilde(self.B)]])
        self.assertIn("session s1", "\n".join(said))

    # 0.4.2: the cursor lives in an overwritten sidecar, not in the append-only store
    def events(self, ev):
        return [e for e in routes.read_store() if e.get("ev") == ev]

    def test_cursor_lives_in_a_sidecar(self):
        t = self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        self.learn()
        self.assertEqual(self.events("cursor"), [])
        cur = routes.read_cursor()
        self.assertIn(os.path.realpath(t.path), cur["files"])
        self.assertTrue(cur["new_ts"])
        size = os.path.getsize(core.CFG.data["routes_store"])
        t.say("The widget is fast.").save()                        # a turn with no find: the transcript grows
        self.assertEqual(self.learn(), {"files": 1, "finds": 0, "opens": 0})
        self.assertEqual(os.path.getsize(core.CFG.data["routes_store"]), size)   # the store doesn't grow
        after = routes.read_cursor()
        self.assertNotEqual(after["files"], cur["files"])
        self.assertEqual(after["new_ts"], cur["new_ts"])          # no new events, so "last new" stays
        self.assertEqual(self.learn()["files"], 0)                  # and the sidecar is honoured

    def test_legacy_cursor_events_move_to_the_sidecar(self):
        self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        self.learn()
        sp, cp = routes.store_path(), routes.cursor_path()
        files = json.loads(cp.read_text())["files"]
        cp.unlink()                                                 # a pre-0.4.2 store: cursors inside it
        with open(sp, "a") as fh:
            for k in range(3):
                fh.write(json.dumps({"ev": "cursor", "v": 1, "files": files if k == 2 else {},
                                     "ts": f"2026-12-08T0{k}:00:00+00:00"}) + "\n")
        before = routes.fold()
        said = []
        got = routes.learn(show=said.append, conn=self.c, settle_s=0)
        self.assertEqual(got["files"], 0)                           # the latest legacy cursor was honoured
        self.assertEqual(self.events("cursor"), [])
        self.assertEqual(routes.read_cursor()["files"], files)
        self.assertEqual(routes.fold(), before)
        self.assertTrue(any("moved the cursor" in s for s in said))

    def test_a_running_learn_holds_the_lock(self):
        self.tr().user("widget?").find(["widget speed"], [self.A]).read(self.B).save()
        Path(core.CFG.data["routes_store"]).parent.mkdir(parents=True, exist_ok=True)
        held = routes._lock(routes.store_path())
        try:
            self.assertEqual(self.learn()["finds"], 0)
            self.assertFalse(routes.store_path().exists())
        finally:
            held.close()
        self.assertEqual(self.learn()["finds"], 1)

    def test_mcp_calls_become_steps_in_either_harness(self):
        for name, args in (("mcp__sieve-scribe__sieve_find", {"wordings": ["w x"]}),
                           ("call_mcp_tool", {"ToolName": "sieve_find", "Arguments": {"wordings": ["w x"]}})):
            self.assertEqual(routes._ag_tool_steps(name, args, "", (".md",)), [("find", ["w x"])])
        self.assertEqual(routes._ag_tool_steps("call_mcp_tool", {"ToolName": "scribe_brief", "Arguments": {}}, "", ()), [])

    def test_antigravity_transcript_mcp_and_read_file(self):
        ag = Path(self.d) / "antigravity" / "brain" / "conv-1234-abcd" / ".system_generated" / "logs" / "transcript_full.jsonl"
        ag.parent.mkdir(parents=True, exist_ok=True)
        find_out = f"Created At: x\nCompleted At: y\n\n{routes.tilde(self.A)}  (2026-12-01, 3 section hits)\n   [note]\n"
        rows = [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": iso(1),
             "content": f"<USER_REQUEST>\nhow fast is the widget?\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nOther open documents:\n- {self.B}\n</ADDITIONAL_METADATA>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": iso(2),
             "tool_calls": [{"name": "mcp_sieve-scribe_sieve_find", "args": {"wordings": ["widget speed"]}}]},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "created_at": iso(3), "content": find_out},
            {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": iso(4),
             "tool_calls": [
                 {"name": "read_file", "args": {"Path": self.A}},
                 {"name": "read_file", "args": {"Path": self.B}},
             ]},
            {"step_index": 4, "source": "MODEL", "type": "GENERIC", "created_at": iso(5), "content": "alpha"},
            {"step_index": 5, "source": "MODEL", "type": "GENERIC", "created_at": iso(6), "content": "beta"},
            {"step_index": 6, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": iso(7),
             "content": "beta-notes.md has the memory number."},
        ]
        ag.write_text("".join(json.dumps(r) + "\n" for r in rows))
        core.CFG.data["routes_transcripts"] = [str(Path(self.d) / "antigravity" / "brain" / "*" / ".system_generated" / "logs" / "transcript_full.jsonl")]
        # Verify hook_learn accepts camelCase conversationId (Antigravity Stop hook payload)
        routes.hook_learn(stdin=io.StringIO(json.dumps({"conversationId": "conv-1234-abcd"})), show=lambda *_: None)
        [f] = self.finds()
        self.assertEqual(f["session"], "conv-1234-abcd")
        self.assertEqual(f["wordings"], ["widget speed"])
        self.assertEqual(f["shown"], [routes.tilde(self.A)])
        self.assertEqual(f["shown_src"], "transcript")
        opens = {o["doc"]: o for o in f["opens"]}
        # B was in ADDITIONAL_METADATA, NOT in USER_REQUEST, so it must NOT be filtered as user-pointed
        self.assertIn(routes.tilde(self.B), opens)
        self.assertTrue(opens[routes.tilde(self.A)]["in_shown"])
        self.assertFalse(opens[routes.tilde(self.B)]["in_shown"])
        self.assertTrue(opens[routes.tilde(self.B)]["cited"])

    def test_past_routes_block_isolation_and_filter(self):
        # Test config defaults routes_show off unless enabled
        self.assertEqual(routes.block(["widget speed"], [self.A]), ([], []))
        sp = routes.store_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        evs = []
        for k in range(6):
            fid = f"f_hist_{k}"
            evs.append({"ev": "find", "v": 1, "id": fid, "session": f"sess-{k}", "call_ts": iso(k),
                        "wordings": ["widget speed benchmark"], "shown": [routes.tilde(self.A)], "shown_src": "transcript"})
            evs.append({"ev": "open", "v": 1, "find": fid, "doc": routes.tilde(self.B),
                        "sha": "x", "in_shown": False, "shown_by": "", "cited": True, "open_ts": iso(k + 1)})
        sp.write_text("".join(json.dumps(e) + "\n" for e in evs))
        core.CFG.data["routes_show"] = True
        routes._ROUTE_CACHE.clear()
        try:
            # Default min_finds=30 suppresses a 6-find history
            self.assertEqual(routes.block(["widget speed benchmark"], [self.A]), ([], []))
            lines, paths = routes.block(["widget speed benchmark"], [self.A], min_finds=5)
            self.assertTrue(lines and "PAST ROUTES" in lines[0])
            self.assertEqual(paths, [os.path.normpath(self.B)])
            # Already shown doc is excluded
            lines2, paths2 = routes.block(["widget speed benchmark"], [self.A, self.B], min_finds=5)
            self.assertEqual((lines2, paths2), ([], []))
        finally:
            core.CFG.data.pop("routes_show", None)
            routes._ROUTE_CACHE.clear()

    def test_eval_harness_transcripts_auto_excluded(self):
        # Even with no user routes_exclude config, isolated eval-harness transcripts are tainted and skipped
        core.CFG.data.pop("routes_exclude", None)
        ag_root = Path(self.d) / "antigravity-cli" / "brain"
        ag_eval = ag_root / "eval-runner-1" / ".system_generated" / "logs" / "transcript_full.jsonl"
        ag_eval.parent.mkdir(parents=True, exist_ok=True)
        ag_eval.write_text("".join(json.dumps(r) + "\n" for r in [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": iso(1),
             "content": "<USER_REQUEST>\nRun benchmark in /tmp/affordance-v2-runners/arm_a\n</USER_REQUEST>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": iso(2),
             "tool_calls": [{"name": "mcp_sieve-scribe_sieve_find", "args": {"wordings": ["widget speed"]}}]},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "created_at": iso(3), "content": ""},
        ]))
        ag_clean = ag_root / "clean-cli-1" / ".system_generated" / "logs" / "transcript_full.jsonl"
        ag_clean.parent.mkdir(parents=True, exist_ok=True)
        ag_clean.write_text("".join(json.dumps(r) + "\n" for r in [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": iso(1),
             "content": "<USER_REQUEST>\nhow fast is the widget?\n</USER_REQUEST>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": iso(2),
             "tool_calls": [{"name": "mcp_sieve-scribe_sieve_find", "args": {"wordings": ["widget speed"]}}]},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "created_at": iso(3),
             "content": f"{routes.tilde(self.A)}  (2026-12-01, 3 section hits)\n"},
        ]))
        # Claude transcripts: eval/.cache/ in tool input, eval-arm in user prompt, and eval isolation: in user prompt
        self.tr("claude-cache").user("widget?").find(["widget speed"], [self.A]) \
            .tool("Read", {"file_path": "/work/eval/.cache/corpus/doc.md"}).save()
        self.tr("claude-arm").user("Running --agent eval-arm task").find(["widget speed"], [self.A]).save()
        self.tr("claude-iso").user("eval isolation: read-only sandbox").find(["widget speed"], [self.A]).save()
        self.tr("claude-clean").user("how fast is the widget?").find(["widget speed"], [self.A]).read(self.A).save()

        core.CFG.data["routes_transcripts"] = [
            os.path.join(self.projects, "*", "*.jsonl"),
            str(ag_root / "*" / ".system_generated" / "logs" / "transcript_full.jsonl"),
        ]
        self.learn()
        self.assertEqual({f["session"] for f in self.finds()}, {"clean-cli-1", "claude-clean"})


if __name__ == "__main__":
    unittest.main()
