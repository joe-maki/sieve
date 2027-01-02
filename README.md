# sieve

Local full-text search over the working documents your AI agents create: specs, plans, handoffs, reports, run logs, and notes. Every result points to a file and line, and tags whether the document sits beside its data or summarizes other documents.

`sieve` runs on Python 3.9+ with SQLite FTS5 and zero third-party dependencies in its core.

## Install

```sh
pipx install git+https://github.com/joe-maki/sieve      # or: uv tool install git+https://github.com/joe-maki/sieve
sieve init ~/projects ~/notes                            # configure roots and build the index
sieve doctor                                             # check Python, FTS5, config, index, and skill
```

For optional Office/PDF parsing and local semantic or visual sidecars, see [Optional tiers](docs/optional-tiers.md).

## Quick example

Ask one question with grouped probes so synonyms and facets stay together:

```sh
sieve find "(latency|slow*) (cache|warmup)" "(p95|timeout) (staging|pool)"
```

```text
newest of the top 30: ~/projects/shop-app/runs/2026-03-02-load-test/REPORT.md (2026-03-04, #1)
2 of the top 30 changed in the last 7 days

~/projects/shop-app/runs/2026-03-02-load-test/REPORT.md  (2026-03-04, 6 section hits, wordings 1,2)
   [near-data · data: 2 cited, 14 beside · cited by 3]
   census: role=evaluation · 312L (~4200 tok, 8 secs) · 2 tbl (18 rows) · 14 nums · 3 IDs · matches span L28–L295
   nuance-sections: Follow-up 1 (:210), Revised Conclusion (:275)
```

By default `sieve find` emits this compact file-level catalog (`census:`, multi-day correspondence `dates=`, match span, and `nuance-sections:` headings) instead of inline snippets so results stay compact and point you at the full file/nuance sections; pass `--snippets` (or set `"find_snippets": true`) when you also want text excerpts. Lineage tags show where a file sits in the chain of evidence: `near-data` cites or sits beside data files, `synthesis` summarizes other documents, and `note` is neither.

## Pair with `scribe`

Add [`scribe`](https://github.com/joe-maki/scribe) when claims need line-level hash pinning, drift checks, or a cross-project citation graph. When `scribe` exports its record graph, `sieve find` displays checked claims in a `RECORDED` block above regular search results and skips indexing `scribe`'s own folders.

To configure both tools together, start with `scribe`'s [agent onboarding playbook](https://github.com/joe-maki/scribe/blob/main/docs/agent-onboarding.md). An interactive setup wizard is available in `scribe`'s [configurator.html](https://github.com/joe-maki/scribe/blob/main/docs/configurator.html).

## Promises and limits

- **Local and private.** Core `sieve` uses only Python's standard library, makes no network calls, and calls no model. Optional sidecars download packages only when you run their setup commands.
- **Read-only on your files.** `sieve` indexes your folders and leaves your documents unchanged.
- **Keyword search by default.** If none of your wordings uses a document's vocabulary, `find` will miss it. Use grouped probes, or enable the optional semantic sidecar.
- **Scoped index.** Code, dataset folders, and files over 2 MB are skipped. Office and PDF files are skipped unless you opt in.
- **Lineage signals are hints.** Citation roles and status flags (`⚑`) report document position and age, leaving final judgment to you.

## Documentation

| Page | Type | Covers |
|---|---|---|
| [Install and quickstart](docs/install.md) | Quickstart | Prerequisites, install, workspace checklist, agent hooks, troubleshooting |
| [Optional tiers](docs/optional-tiers.md) | How-to | Office/PDF extraction, local semantic search, and visual extraction |
| [Commands](docs/commands.md) | Reference | Every CLI command, flag, and sample output |
| [Configuration](docs/configuration.md) | Reference | Config keys, auto-discovery, files written, and starting presets |
| [Privacy](docs/privacy.md) | Reference | What stays local, what hooks read, and how to delete state |
| [How it works](docs/how-it-works.md) | Concept | Sections, grouped queries, lineage, datasets, wide search, and misses |
| [Records](docs/records.md) | Concept | The `RECORDED` block, hit tags, and custom JSON Graph exporters |
| [Routes](docs/routes.md) | Concept | Session learning from transcripts and the `PAST ROUTES` block |

## Development

```sh
pipx install --editable .
python3 -m unittest discover tests
```

MIT license.
