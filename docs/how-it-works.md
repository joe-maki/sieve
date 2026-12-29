# How sieve works

[← README](../README.md) · [Commands](commands.md) · [Records](records.md) · [Routes](routes.md)

`sieve` splits working documents into sections, indexes them in local SQLite FTS5, and uses resolved file links to show how close each hit sits to primary evidence.

## Section indexing

Documents are split into searchable sections before indexing:

- Markdown and HTML split at headings.
- YAML, TOML, and JSON split at top-level keys. JSON flattens to `a.b.c: value` lines so keys and values match cleanly.
- Plain text splits into 80-line blocks.

Every section gets both a line number and a sequential number (`#1`, `#2`). Use `sieve show FILE '#N'` on minified HTML or single-line JSON where line numbers collide.

When `office_pdf` is enabled, `.docx`, `.xlsx`, `.pptx`, and `.pdf` files split into sections the same way. Small `.csv` and `.tsv` files opt in via `csv_max_bytes`.

## Grouped queries and ranking

`sieve find` supports grouped grep-style probes:

- Spaces between groups mean `AND`.
- `|` inside parentheses means `OR`.
- `*` matches a prefix stem.
- `"..."` matches an exact phrase.

Example: `(latency|slow*) (cache|warmup)` matches documents mentioning both concepts. If a grouped `AND` query returns zero hits, it falls back automatically to flat `OR`. Plain wordings strip unquoted English stopwords and bare 1-character tokens.

SQLite FTS5 ranks sections by BM25 (a standard term-frequency keyword score) with English stemming. Each document scores by its best matching section, then rankings combine across wordings with reciprocal rank fusion (scoring documents by rank position across multiple queries). Data files (JSON, YAML, TOML, and text) are downweighted unless a wording names a data extension, `snake_case` field, or dotted key.

Identical copies (by SHA) are deduplicated, keeping active paths ahead of `/archive/`, `/old/`, or `/deprecated/`. When the optional semantic sidecar is enabled, prose-only document embeddings fuse into the final score.

## Citation lineage

During indexing, `sieve` resolves Markdown links, backticked paths, bare paths, and filenames that point to real files under the document's folder or home directory. Bare names never jump across separate roots.

From resolved links and sibling files, `sieve` assigns each document a role:

- `near-data`: cites data files or sits beside them.
- `synthesis`: cites mostly other documents.
- `note`: neither `near-data` nor `synthesis`.
- `data`: an indexed results file, config, or log.

It also computes citation hops to data, inbound citers, and status flags (`superseded`, `deprecated`, `retired`) found on lines linking to the document. Roles describe position in the link graph, leaving accuracy judgments to you or `scribe`.

## Datasets and units of work

A folder holding more than `bulk_threshold` (default 50) files of one non-Markdown type is treated as a dataset. The same applies to a folder with 16 or more subfolders where at least 80% hold that type. Dataset files stay out of keyword search, while lineage still counts them as nearby data.

"Folder last active" in `find` and `stale` tracks the nearest unit of work ("thread"). A thread is the highest folder sitting directly inside a container, matching what `scribe`'s project map calls a unit. A container is a root or a folder with more than `container_subdirs` (default `15`) subfolders.

## Frontmatter and doc-ID links

Leading YAML frontmatter supplies `status`, `doc_date`, `review_date`, and `doc_id` or `id`. For `doc_date`, `sieve` checks `last_reviewed`, `updated`, `modified`, `date`, and `created`. For `review_date`, it checks `next_review`, `review_by`, and `expires`.

- Stale statuses (`deprecated`, `superseded`, `obsolete`, `retired`, `archived`) raise a `⚑` flag and reduce rank by `stale_demote`.
- Overdue `review_date` values raise `⚑ review overdue`.
- Rare structured IDs matching at most `rare_id_max_docs` documents (default `10`) get an exact-phrase boost that skips data-file downweighting.
- With `id_links: true`, unambiguous doc IDs declared in frontmatter, headings, or Markdown table column 1 resolve prose mentions into the link graph.

## Wide search

A single set of wordings only reaches facets you already named. `sieve wide` expands survey questions in two steps by default:

1. A subagent reads a compact map of units (from `scribe`'s project map plus graph neighbors) and picks relevant units and wordings.
2. A second subagent reads a ranked shelf of documents inside those units with matching excerpts and selects the final set.

Add `--deep` for a third bridge-wordings step, or pass `--fast` to run deterministically with zero subagents. Each run saves its artifacts under `~/.cache/sieve/wide/`.

## Inline side blocks

- **`LINKED UNITS`:** when `scribe`'s `map.json` exists and top results cluster tightly in one or two units, `find` lists up to 3 connected units missing from the top 15.
- **`PAST ROUTES`:** when `routes.jsonl` has sufficient history, `find` appends up to 5 documents opened after similar past searches in a separate block. It is never merged into BM25 ranking.

## Logged misses

`sieve miss` records a document an answer failed to use. `sieve` attaches the session's search wordings, wide runs, whether the document appeared, and its current rank so misses become concrete regression cases.

## Further reading

- [Records](records.md) — how checked claims from `scribe` appear inside `find`.
- [Routes](routes.md) — how session transcript learning works.
- [Configuration](configuration.md) — all tuning keys and file locations.
