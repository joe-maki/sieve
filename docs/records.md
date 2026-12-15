# Records beside the results

[← README](../README.md)

sieve ranks documents. A record keeper such as scribe holds **checked claims** about them: a finding pinned to the
exact lines it cites, re-checked when those lines change, gathered onto a summary page. scribe writes its record graph
as JSON Graph Format (`scribe graph export`, and on every `scribe watch`). sieve reads that file; it never imports
scribe and never indexes the records as documents.

## What `find` shows

**A RECORDED block**, before the results, when records match the question:

```
RECORDED (scribe: checked claims; 9 record(s) on this; status as of 2026-01-20 18:05) → scribe brief 'cache warmup latency'
   page CH-003 · Does warming the cache before deploys cut p95 latency? · chain · active · ✓ · 12 records under it, 1 ⚑
        ~/work/records-ws/pages/chains/CH-003.md
   F-041 · Warmup cut p95 from 840 ms to 310 ms on the staging replay · finding · current · ✓
        cites ~/work/2026-01-12-warmup/REPORT.md:14-19
```
A record is shown when one wording holds most of its terms (at least 60 %, all of a one- or two-term wording; the
porter stemming `find` uses), or when it cites one of the documents `find` returns. Scores are fused across wordings
the way `find` fuses documents. The page that gathers the matches leads, but only when its own text matches a
wording too; a second page only on a close match.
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
