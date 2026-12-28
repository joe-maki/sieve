# Routes: what each search led to

[← README](../README.md)

Capture, measurement, and an optional inline `PAST ROUTES` block: when enough history exists in `routes.jsonl`
(and `routes_show` is enabled — on by default under the user's config), `sieve find` prints up to 5 documents
opened after similar past finds in a separate block after the results. It is never merged into BM25 ranking.

`sieve routes learn` reads Claude Code's transcripts (`~/.claude/projects/`, subagents included) and Antigravity's
transcripts (`~/.gemini/antigravity*/brain/*/.system_generated/logs/transcript_full.jsonl`), and appends to
`routes.jsonl`:

- one `find` event per `sieve find` call: session, time, wordings, the documents it showed, and the documents any
  `sieve wide --next` result in the same turn showed;
- one `open` event per indexed document opened after it in the same turn (Read, `cat`, `sed`, `head`, `tail`,
  `less`, `bat`, `sieve show/tree/lineage/stale`): the document's hash when read, whether `find` or `wide` had shown
  it, and whether the answer named it.

When a turn runs several finds, an open belongs to the latest find that showed the document (in its own list or a
wide cast), otherwise to the latest find. A wide run in a turn with no find gets a record of its own (`"anchor":
"wide"`, with the run's wordings). Documents named in the user's own message are not counted. A transcript written
in the last 10 minutes waits for a later learn unless a hook says its session or turn has ended. Learning is
incremental and idempotent; `--full` re-reads every transcript. How far each transcript has been read is kept in
`routes.cursor.json`. A learn with nothing new takes about a tenth of a second.

Claude Code deletes transcripts after `cleanupPeriodDays` (30 by default), so learn at least that often: the store
then holds the only copy, and `--full` can rebuild only from transcripts that still exist. Hooks in
`~/.claude/settings.json` learn automatically. A Stop hook learns each turn as it finishes; a SessionEnd hook
covers `/clear`, `/resume` and exit. `--hook` reads the hook's JSON from stdin and never fails. If the hook's shell
can't find `sieve`, use the full path `command -v sieve` prints.

```json
{"hooks": {
  "Stop": [{"hooks": [{"type": "command", "timeout": 30, "async": true,
    "command": "sieve routes learn --hook >/dev/null 2>&1 || true"}]}],
  "SessionEnd": [{"hooks": [{"type": "command", "timeout": 60,
    "command": "sieve routes learn --hook >/dev/null 2>&1 || true"}]}]}}
```

- `sieve routes stats`: what has been captured.
- `sieve routes eval`: replays the store. For each find, could the finds of *earlier sessions* with matching
  wordings have pointed at the documents it opened but didn't show, better than a list of the most-opened
  documents? It prints three matchers and a pass/fail line against a fixed bar (≥ 30 eligible finds, ≥ 10 hits,
  ≥ 2× the popularity list's hits). Wide-anchored records are left out.
- `sieve routes misses`: documents opened after a find that didn't show them. Some were reached another way on
  purpose; the rest are candidates for `sieve miss`.

```json
{
  "routes": true,
  "routes_show": true,
  "routes_store": null,
  "routes_transcripts": null,
  "routes_exclude": {"projects": ["*scratch*"], "sessions": [], "text_re": "my-eval-folder|answers\\.json"}
}
```

`routes_show` (default `true` under user config) prints the separate `PAST ROUTES` block in `find`. `routes_store`
moves `routes.jsonl` (the cursor file sits beside it). `routes_transcripts` takes globs (default: Claude Code's
main/subagent transcripts and Antigravity transcripts). `routes_exclude` leaves out projects (globs on Claude Code's
project folder names) and sessions; `text_re` drops a whole session when it matches a user message or a tool call's
input, for example to keep sessions that saw evaluation answers out of the evidence. Routes are off when
`usage_log_queries` is false.
