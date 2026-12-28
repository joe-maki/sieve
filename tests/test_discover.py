"""Tests for optional rule-based project auto-discovery in sieve (`sieve.discover`)."""
import contextlib
import datetime as dt
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from sieve import cli, core, discover  # noqa: E402


def _touch(path: Path, text: str = "x", age_days: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if age_days:
        ts = time.time() - age_days * 86400
        os.utime(path, (ts, ts))
        os.utime(path.parent, (ts, ts))
    return path


def _make_git_repo(path: Path, action: str = "commit: initial") -> Path:
    log = path / ".git" / "logs" / "HEAD"
    log.parent.mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    log.write_text(f"0000 1111 me <me@x> {now} +0000\t{action}\n", encoding="utf-8")
    return path


def _make_worktree(path: Path, trunk: Path, name: str = "wt-1") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / ".git").write_text(f"gitdir: {trunk}/.git/worktrees/{name}\n", encoding="utf-8")
    return path


def _run_cli(args):
    buf = io.StringIO()
    err = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(args)
            if isinstance(rc, int):
                code = rc
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    return code, buf.getvalue(), err.getvalue()


class SieveDiscoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self.tmp.name))
        self.watch = self.root / "projects"
        self.watch.mkdir()
        self.cfg_path = self.root / "config.json"
        self.idx_path = self.root / "index.sqlite"
        self._old_cfg_path = core.CFG.path
        self._write_cfg({"roots": [], "index": str(self.idx_path)})

    def tearDown(self):
        core.reload(self._old_cfg_path)
        self.tmp.cleanup()

    def _write_cfg(self, data):
        data.setdefault("index", str(self.idx_path))
        self.cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return core.reload(self.cfg_path)

    def test_disabled_by_default(self):
        _make_git_repo(self.watch / "alpha")
        self.assertFalse(discover.is_enabled(core.CFG))
        code, out, _ = _run_cli(["discover"])
        self.assertEqual(code, 0)
        self.assertIn("disabled", out)
        self.assertEqual(core.CFG.roots, [])

    def test_auto_mode_markers_filters_and_build_integration(self):
        # Matching repo
        p_repo = _make_git_repo(self.watch / "alpha")
        _touch(p_repo / "README.md", "# Alpha\nAlpha indexing test doc.\n")
        # Matching package.json
        p_pkg = self.watch / "beta"
        _touch(p_pkg / "package.json", "{}")
        # Worktree -> skipped
        _make_worktree(self.watch / "alpha-wt", p_repo)
        # Vendored clone -> skipped
        _make_git_repo(self.watch / "vendor-lib", action="clone: from https://example.com/lib")
        # Hidden -> skipped
        _make_git_repo(self.watch / ".hidden-proj")
        # Excluded -> skipped
        _make_git_repo(self.watch / "tmp-scratch")
        # No markers -> skipped
        _touch(self.watch / "emptyish" / "foo.bin", "123")
        # Overlapping existing root (child already configured) -> parent skipped
        child_existing = self.watch / "umbrella" / "sub"
        _touch(child_existing / "README.md", "# Sub\n")

        self._write_cfg({
            "roots": [str(child_existing)],
            "custom_keep_me": {"ok": True},
            "discover": {
                "enabled": True,
                "mode": "auto",
                "dirs": [str(self.watch)],
                "exclude": ["tmp-*"],
                "interval_seconds": 0,
            },
        })

        # `sieve build` should auto-discover and index alpha + beta in one pass
        conn, _ = core.connect()
        try:
            core.build(conn, verbose=False)
            docs = {p for (p,) in conn.execute("select path from docs")}
        finally:
            conn.close()

        self.assertIn(str(p_repo), core.CFG.roots)
        self.assertIn(str(p_pkg), core.CFG.roots)
        self.assertNotIn(str(self.watch / "alpha-wt"), core.CFG.roots)
        self.assertNotIn(str(self.watch / "vendor-lib"), core.CFG.roots)
        self.assertNotIn(str(self.watch / ".hidden-proj"), core.CFG.roots)
        self.assertNotIn(str(self.watch / "tmp-scratch"), core.CFG.roots)
        self.assertNotIn(str(self.watch / "emptyish"), core.CFG.roots)
        self.assertNotIn(str(self.watch / "umbrella"), core.CFG.roots)
        self.assertIn(str(p_repo / "README.md"), docs)

        # Unrelated keys preserved in config.json
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["custom_keep_me"], {"ok": True})

        # discover.json itself is excluded from own_outputs/indexing
        self.assertIn(str(discover.state_path(core.CFG)), core.own_outputs()[1])
        self.assertFalse(any(p.endswith("discover.json") for p in docs))

    def test_manual_removal_not_readded_until_unignore_or_recheck(self):
        p = _make_git_repo(self.watch / "gamma")
        self._write_cfg({
            "roots": [],
            "discover": {"enabled": True, "mode": "auto", "dirs": [str(self.watch)], "interval_seconds": 0},
        })
        r1 = discover.sync(core.CFG)
        self.assertEqual(r1["added"], [str(p)])

        # User manually removes gamma from config.json
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        raw["roots"] = []
        self._write_cfg(raw)

        # Should NOT be re-added
        r2 = discover.sync(core.CFG)
        self.assertEqual(r2["added"], [])
        self.assertEqual(core.CFG.roots, [])

        # `--recheck` overrides removal guard
        r3 = discover.sync(core.CFG, recheck=True)
        self.assertEqual(r3["added"], [str(p)])

        # Remove again, use unignore CLI, then run discover
        raw = json.loads(self.cfg_path.read_text(encoding="utf-8"))
        raw["roots"] = []
        self._write_cfg(raw)
        code, _, _ = _run_cli(["discover", "unignore", str(p)])
        self.assertEqual(code, 0)
        code, out, _ = _run_cli(["discover", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["added"], [str(p)])

    def test_suggest_mode_apply_and_baseline_and_ignore(self):
        p1 = _make_git_repo(self.watch / "old-one")
        p2 = _make_git_repo(self.watch / "new-one")
        self._write_cfg({
            "roots": [],
            "discover": {"enabled": True, "mode": "suggest", "dirs": [str(self.watch)], "interval_seconds": 0},
        })
        # Baseline existing projects -> ignored
        code, out, _ = _run_cli(["discover", "baseline", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(sorted(json.loads(out)["baselined"]), sorted([str(p1), str(p2)]))

        # Create a brand new project after baseline
        p3 = _make_git_repo(self.watch / "fresh-proj")
        r = discover.sync(core.CFG)
        self.assertEqual(r["added"], [])
        self.assertEqual(r["suggested"], [str(p3)])
        self.assertEqual(core.CFG.roots, [])

        # Status shows 1 suggested, 2 ignored
        code, out, _ = _run_cli(["discover", "status", "--json"])
        self.assertEqual(code, 0)
        st = json.loads(out)
        self.assertEqual(st["suggested"], 1)
        self.assertEqual(st["ignored"], 2)

        # --apply promotes suggestion into config.json
        code, out, _ = _run_cli(["discover", "--apply", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["added"], [str(p3)])
        self.assertIn(str(p3), core.CFG.roots)

        # Ignore CLI
        p4 = _make_git_repo(self.watch / "skip-me")
        code, _, _ = _run_cli(["discover", "ignore", str(p4), "--why", "noise"])
        self.assertEqual(code, 0)
        self.assertEqual(discover.sync(core.CFG)["suggested"], [])

    def test_rules_depth_dated_require_all_min_docs_and_since(self):
        # Nested depth 2 project; parent is container without marker
        nested = self.watch / "group" / "nested-proj"
        _touch(nested / "README.md", "# Nested\n")
        _touch(nested / "SPEC.md", "# Spec\n")
        # Already a repo at depth 1: should not descend into inner package
        outer = _make_git_repo(self.watch / "outer-repo")
        _touch(outer / "sub" / "package.json", "{}")
        # Dated dir without marker
        dated = self.watch / "2026-12-20-study"
        _touch(dated / "notes.txt", "hello")
        # Old project before since cutoff
        old = self.watch / "ancient"
        _touch(old / "README.md", "# Old\n", age_days=10)
        today_str = dt.date.today().isoformat()

        self._write_cfg({
            "roots": [],
            "discover": {
                "enabled": True,
                "mode": "auto",
                "interval_seconds": 0,
                "rules": [
                    {
                        "name": "nested-docs",
                        "dirs": [str(self.watch)],
                        "depth": 2,
                        "descend_into_projects": False,
                        "require_all_markers": ["README.md"],
                        "min_docs": 2,
                        "since": today_str,
                    },
                    {
                        "name": "dated-studies",
                        "dirs": [str(self.watch)],
                        "depth": 1,
                        "markers": [],
                        "dated_dir": True,
                    },
                ],
            },
        })
        res = discover.sync(core.CFG)
        self.assertEqual(sorted(res["added"]), sorted([str(nested), str(dated)]))
        self.assertNotIn(str(outer / "sub"), res["added"])
        self.assertNotIn(str(old), res["added"])


if __name__ == "__main__":
    unittest.main()
