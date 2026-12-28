# Records beside the results

[← README](../README.md) · [Configuration](configuration.md)

## Why separate checked claims from keyword search?

In a normal search index, summaries and status docs always rank first because they mention every keyword in the
project. That is backwards when you care about truth: a summary is *derived* and can drift silently from the source
lines underneath it.

`sieve` solves this by keeping **documents** and **checked claims** separate:

- `sieve` ranks ordinary documents (reports, specs, logs, notes).
- A record keeper such as [`scribe`](https://github.com/joe-maki/scribe) holds **checked claims** (pinned to exact
  cited lines and re-checked whenever those lines change) and exports them as JSON Graph Format (`scribe graph export`,
  refreshed on every `scribe watch`).
- `sieve` reads that single file (never importing `scribe`), shows matching checked claims **above** the search
  results in a `RECORDED` block, tags source hits with their live check state, and **skips indexing the keeper's own
  folders** so derived prose never competes with primary evidence.

## What `find` shows

**A RECORDED block**, before the results, when records match the question:

```
RECORDED (scribe: checked claims; 9 record(s) on this; status as of 2026-01-20 18:05) → scribe brief 'cache warmup latency'
   page CH-003 · Does warming the cache before deploys cut p95 latency? · chain · active · ✓ · 12 records under it, 1 ⚑
        ~/work/records-ws/pages/chains/CH-003.md
   F-041 · Warmup cut p95 from 840 ms to 310 ms on the staging replay · finding · current · ✓
        cites ~/work/2026-01-12-warmup/REPORT.md:14-19
```
A record is shown when one wording holds at least 55 % of its IDF-weighted terms (or groups for grouped probes,
stripping stopwords and generic meta-words; the porter stemming `find` uses), or when it cites one of the top-5
documents `find` returns and shares at least 25 % IDF overlap (preventing zero-overlap splashes from shared
canon/hub files). Scores are fused across wordings the way `find` fuses documents (`RRF_K = 20`). The page that
gathers the matches leads, but only when its own text matches a wording too; a second page only on a close match.
`✓` means the keeper's checks are clean; `⚑ rule` names the check that fired.

**A tag on each result that records cite**: `recorded: F-117 ✓ · FL-104 ⚑ cite-drifted`.

## What sieve leaves out

The export names the folders its keeper owns (records, pages, review). sieve does not index them
(`records_skip_owned`, default on): their text would rank first for every topic it touches, and the same claims
arrive through the block with their check state.

## Config

| key | |
|---|---|
| `records_graphs` | list of export paths. Unset: scribe's `~/.cache/scribe/graph.json` if it exists, under your own config only |
| `records_skip_owned` | `true` (default) / `false` |

A broken or missing export never breaks `find`: the block is simply absent.

## Writing a custom exporter

Any record keeper (not only `scribe`) can plug into `find`'s `RECORDED` block by writing a JSON Graph Format file
and adding its path to `records_graphs` in `~/.config/sieve/config.json`:

```json
{
  "graph": {
    "metadata": {
      "built": "2026-01-20T18:05:00",
      "owned": ["/abs/path/to/records", "/abs/path/to/pages"],
      "with_checks": true
    },
    "nodes": {
      "ws#F-041": {
        "label": "Warmup cut p95 from 840 ms to 310 ms",
        "metadata": {
          "record": "F-041",
          "kind": "finding",
          "status": "current",
          "text": "Warmup cut p95 from 840 ms to 310 ms on the staging replay.",
          "checks": [],
          "page": "/abs/path/to/pages/projects/X-003.md",
          "members": ["F-041"]
        }
      }
    },
    "edges": [
      {
        "source": "ws#F-041",
        "target": "/abs/path/to/work/2026-01-12-warmup/REPORT.md",
        "relation": "cites",
        "metadata": {"lines": "14-19"}
      }
    ]
  }
}
```

Folders listed in `metadata.owned` are automatically excluded from indexing when `records_skip_owned` is `true`,
so summaries appear only in the checked `RECORDED` block rather than outranking source documents.

## Troubleshooting

- **No `RECORDED` block appears:** verify the export file exists at a path in `records_graphs` (default:
  `~/.cache/scribe/graph.json`), parses as valid JSON, and holds `graph.nodes` with `metadata.record` and
  `metadata.text`. Run `sieve doctor` to inspect config and index health.
- **Records still show up as regular search hits:** confirm `metadata.owned` lists the absolute paths to your
  records/pages/review folders and `records_skip_owned` is not `false`.
- **Stale check status in `RECORDED`:** `sieve` displays whatever `metadata.checks` holds at export time. Run
  `scribe watch --force` (or your custom exporter) to refresh it.
