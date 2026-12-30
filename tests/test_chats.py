"""Behavioral tests for `sieve chats` dual-schema search, pushback flags, exclusions, and secret redaction."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from sieve import chats, core  # noqa: E402


def _write_jsonl(path: Path, rows: list[dict]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return str(path.resolve())


class ChatsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_redaction_matrix_and_placeholder_allowlist(self):
        pem = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA123456\n-----END " + "RSA PRIVATE KEY-----"
        tok_ant = "sk-" + "ant-api03-abcdefghijklmnop123456"
        tok_oai = "sk-" + "proj-abcdefghijklmnopqrstuvwxyz1234"
        tok_gh = "ghp" + "_1234567890abcdefghij1234567890"
        tok_aws = "AKIA" + "1234567890ABCDEF"
        tok_jwt = "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0NTYifQ" + ".signaturepart1234"
        url_cred = "https://" + "alice:hunter2pass@" + "example.com/api"
        sample = "\n".join([
            pem,
            f"anthropic={tok_ant}",
            f"openai={tok_oai}",
            f"gh={tok_gh}",
            f"aws={tok_aws}",
            f"jwt={tok_jwt}",
            "Authorization: Bearer super_secret_bearer_token_999",
            url_cred,
            'MY_API_KEY="real_secret_value_12345"',
            'EXAMPLE_API_KEY="YOUR_API_KEY"',
            'FLAG_TOKEN=true',
        ])
        out, count = chats.redact_text(sample)
        self.assertGreaterEqual(count, 9)
        self.assertIn("[REDACTED:PRIVATE_KEY]", out)
        self.assertIn("[REDACTED:API_KEY]", out)
        self.assertIn("[REDACTED:JWT]", out)
        self.assertIn("[REDACTED:AUTH_HEADER]", out)
        self.assertIn("[REDACTED:URL_CREDS]", out)
        self.assertIn("[REDACTED:ENV_SECRET]", out)
        for leak in ("MIIEpAIBAAKCAQEA", "sk-ant-api03", "sk-proj-", "ghp_1234", "AKIA1234",
                     "eyJhbGci", "super_secret_bearer", "hunter2pass", "real_secret_value_12345"):
            self.assertNotIn(leak, out)
        # Placeholders and booleans stay unredacted
        self.assertIn("YOUR_API_KEY", out)
        self.assertIn("FLAG_TOKEN=true", out)

    def test_dual_schema_search_pushback_exclusions_and_show(self):
        cc_path = _write_jsonl(
            self.root / "proj-alpha" / "aaaa1111-2222.jsonl",
            [
                {"type": "user", "isMeta": True, "timestamp": "2026-12-01T10:00:00Z",
                 "message": {"content": "meta noise about cache-engine"}},
                {"type": "user", "timestamp": "2026-12-01T10:01:00Z",
                 "message": {"content": "How should we design cache-engine eviction in redis-adapter?"}},
                {"type": "assistant", "timestamp": "2026-12-01T10:02:00Z",
                 "message": {"content": [
                     {"type": "thinking", "thinking": "hidden scratchpad"},
                     {"type": "text", "text": "Use unbounded LRU inside cache-engine with redis-adapter and key " + "sk-" + "ant-api03-secretvalue1234567890."},
                 ]}},
                {"type": "user", "timestamp": "2026-12-01T10:03:00Z",
                 "message": {"content": "No, actually cap memory at 256MB instead of unbounded LRU."}},
            ],
        )
        ag_path = _write_jsonl(
            self.root / "antigravity" / "brain" / "bbbb3333-4444" / ".system_generated" / "logs" / "transcript_full.jsonl",
            [
                {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-12-10T10:00:00Z",
                 "content": "<USER_REQUEST>Review cache-engine TTL plan for docs/design.md</USER_REQUEST><ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"},
                {"type": "PLANNER_RESPONSE", "created_at": "2026-12-10T10:01:00Z",
                 "content": "Set a 30m TTL in cache-engine and keep docs/design.md synced."},
            ],
        )
        tainted_path = _write_jsonl(
            self.root / "proj-alpha" / "cccc5555-6666.jsonl",
            [
                {"type": "user", "timestamp": "2026-12-05T10:00:00Z",
                 "message": {"content": "DO_NOT_INDEX_MARKER cache-engine design"}},
            ],
        )
        sub_path = _write_jsonl(
            self.root / "proj-alpha" / "aaaa1111-2222" / "subagents" / "agent-1.jsonl",
            [
                {"type": "user", "timestamp": "2026-12-02T10:00:00Z",
                 "message": {"content": "subagent copy of cache-engine eviction"}},
            ],
        )

        old_data = dict(core.CFG.data)
        try:
            core.CFG.data = {**old_data, "chats_exclude": {"text_re": "DO_NOT_INDEX_MARKER"}}
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "other-session"}):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    res = chats.search(
                        ["(cache-engine|evict*) (lru|ttl)"],
                        entities=["redis-adapter"],
                        paths=[cc_path, ag_path, tainted_path, sub_path],
                        as_json=True,
                    )
                hits = res["hits"]
                # Tainted and subagent excluded; both Claude and Antigravity found
                sessions = {h["short_session"] for h in hits}
                self.assertIn("aaaa1111", sessions)
                self.assertIn("bbbb3333", sessions)
                self.assertNotIn("cccc5555", sessions)
                self.assertEqual(res["redacted"], 1)
                cc_hit = next(h for h in hits if h["short_session"] == "aaaa1111" and h["role"] == "assistant")
                self.assertNotIn("sk-ant-api03", cc_hit["snippet"])
                self.assertIn("[REDACTED:API_KEY]", cc_hit["snippet"])
                self.assertEqual(cc_hit["pushback_line"], 4)

                # touched filter narrows to Antigravity session mentioning docs/design.md
                buf_t = io.StringIO()
                with contextlib.redirect_stdout(buf_t):
                    res_t = chats.search(
                        ["cache-engine"],
                        touched=["docs/design.md"],
                        paths=[cc_path, ag_path],
                        as_json=True,
                    )
                self.assertEqual({h["short_session"] for h in res_t["hits"]}, {"bbbb3333"})

                # Active session excluded by default
                with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "aaaa1111-2222"}):
                    buf_a = io.StringIO()
                    with contextlib.redirect_stdout(buf_a):
                        res_a = chats.search(["cache-engine"], paths=[cc_path, ag_path], as_json=True)
                    self.assertNotIn("aaaa1111", {h["short_session"] for h in res_a["hits"]})

                # list returns newest first
                buf_ls = io.StringIO()
                with contextlib.redirect_stdout(buf_ls):
                    ls_res = chats.list_sessions(paths=[cc_path, ag_path], as_json=True)
                self.assertEqual(ls_res["sessions"][0]["short_session"], "bbbb3333")

                # show displays redacted surrounding context
                buf_sh = io.StringIO()
                with contextlib.redirect_stdout(buf_sh):
                    rc = chats.show("aaaa1111", line=3, context=1, paths=[cc_path, ag_path])
                self.assertEqual(rc, 0)
                self.assertIn("[REDACTED:API_KEY]", buf_sh.getvalue())
                self.assertIn("No, actually cap memory", buf_sh.getvalue())

                # show fails closed on ambiguous prefix
                dup_path = _write_jsonl(
                    self.root / "proj-alpha" / "aaaa9999-8888.jsonl",
                    [{"type": "user", "timestamp": "2026-12-03T10:00:00Z", "message": {"content": "hello"}}],
                )
                buf_amb = io.StringIO()
                with contextlib.redirect_stdout(buf_amb):
                    rc_amb = chats.show("aaaa", line=1, paths=[cc_path, dup_path])
                self.assertEqual(rc_amb, 1)
                self.assertIn("ambiguous", buf_amb.getvalue())
        finally:
            core.CFG.data = old_data


if __name__ == "__main__":
    unittest.main()
