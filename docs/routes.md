# Routes: What Each Search Led To

[← README](../README.md) · [Commands](commands.md) · [Privacy](privacy.md)

When enough history exists in `routes.jsonl` and `routes_show` is enabled, `sieve find` prints up to 5 documents opened after similar past searches in a separate `PAST ROUTES` block. It never merges them into BM25 ranking.

## How learning works

`sieve routes learn` reads transcripts from two harnesses:

- Claude Code: `~/.claude/projects/`, including subagents.
- Antigravity: `~/.gemini/antigravity*/brain/*/.system_generated/logs/transcript_full.jsonl`.

It appends two event types to `routes.jsonl`:

- A `find` event for each `sieve find` call: session, time, wordings, shown documents, and documents shown by any `sieve wide --next` call in the same turn.
- An `open` event for each indexed document opened afterward in the same turn via Read, `cat`, `sed`, `head`, `tail`, `less`, `bat`, or `sieve show`/`tree`/`lineage`/`stale`.

Each `open` attaches to the latest `find` that showed the document, or otherwise to the latest `find` in that turn. A wide run without a `find` stores its own `"anchor": "wide"` record. Documents named in the user's message are skipped.

Transcripts modified in the last 10 minutes wait for a later run unless a hook signals turn or session end. Learning is incremental and stores its offset in `routes.cursor.json`. Pass `--full` to re-read available transcripts.

## Hook setup

Claude Code deletes transcripts after `cleanupPeriodDays` (30 by default). Install hooks so `routes.jsonl` captures sessions before transcripts expire:

```json
{
  "hooks": {
    "Stop": [{
      "hooks": [{
        "type": "command",
        "timeout": 30,
        "async": true,
        "command": "sieve routes learn --hook >/dev/null 2>&1 || true"
      }]
    }],
    "SessionEnd": [{
      "hooks": [{
        "type": "command",
        "timeout": 60,
        "command": "sieve routes learn --hook >/dev/null 2>&1 || true"
      }]
    }]
  }
}
```

If the hook shell cannot find `sieve`, use the full path printed by `command -v sieve`.

## Inspect and evaluate

- `sieve routes stats`: show captured event counts.
- `sieve routes eval`: replay earlier sessions to test whether past wordings predict opened documents better than a popularity baseline (requires at least 30 eligible finds, 10 hits, and 2× popularity).
- `sieve routes misses`: list documents opened after a search that did not show them.

## Configuration

```json
{
  "routes": true,
  "routes_show": true,
  "routes_store": null,
  "routes_transcripts": null,
  "routes_exclude": {
    "projects": ["*scratch*"],
    "sessions": [],
    "text_re": "my-eval-folder|answers\\.json"
  }
}
```

- `routes_show` (default `true` in `~/.config/sieve/config.json`) enables the `PAST ROUTES` block.
- `routes_store` relocates `routes.jsonl` and its sibling `routes.cursor.json`.
- `routes_transcripts` overrides transcript globs.
- `routes_exclude` skips matching project folders, session IDs, or whole sessions matching `text_re`.
- Setting `usage_log_queries` to `false` stops logging search queries and disables routes.
