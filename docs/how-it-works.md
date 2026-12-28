# How sieve works

[← README](../README.md)

- **Sections.** Each document is split into sections: markdown and HTML headings; top-level keys in YAML, TOML
  and JSON, with JSON flattened to `a.b.c: value` lines so names and numbers are searchable; long text in 80-line
  blocks. SQLite FTS5 ranks sections with BM25 and English stemming, and a document ranks by its best section.
  Sections are numbered (`#1`, `#2`, ...) as well as given a line, because minified HTML and one-line JSON put many
  sections on one line: `sieve show FILE '#N'` always finds the right one. With `office_pdf: true`, `.docx`/`.xlsx`/
  `.pptx` (pure stdlib, incl. embedded charts/SmartArt/xlsx) and `.pdf` (optional `pymupdf` or `pypdf`) are also
  split into sections and read by `tree`/`show`; `csv_max_bytes` opts in small `.csv`/`.tsv` files with repeating
  headers.
- **Several wordings.** Matching is by word, so meaning comes from probing several facets in the documents'
  vocabulary. Wordings support grep-style grouped syntax — `(syn1|syn2*) (facet1|facet2*)`, where spaces
  between groups mean `AND`, `|` means `OR`, `*` matches a prefix stem, and `"..."` matches an exact phrase —
  falling back to flat `OR` when a grouped `AND` returns 0 hits. Plain ungrouped wordings strip unquoted
  English stopwords and bare 1-character alphanumeric tokens before matching. Results are fused by reciprocal
  rank (score = sum of mult/(20 + rank)), with `mult = 0.4` for data files (JSON/YAML/TOML/text) unless a
  wording names a data extension, `snake_case` field, or dotted key. Identical copies (by SHA) are deduplicated,
  preferring active paths over `/archive/`, `/old/`, or `/deprecated/`.
- **Lineage.** References in a document (markdown links, backticked paths, bare paths and file names) count only
  when they resolve to a file that exists, relative to the document's folder or a folder above it up to its root.
  A bare name never jumps to another root, and nothing outside your home folder counts. From those links and the
  files beside each document, sieve works out a role (`near-data`, `synthesis`, `note`, or `data` for an indexed
  results file, config or log), the fewest citation steps to data, who cites it, and status words (superseded,
  deprecated, retired, ...) on the lines of other documents that link to it. Roles describe position, never
  correctness.
- **Datasets aren't documents.** A folder with more than 50 files of one non-markdown type, or with 16 or more
  subfolders of which 80% hold that type (one folder per item, the usual shape of batch output), is a dataset: its
  files aren't searched, but lineage counts them as data. Indexed markdown, HTML, reStructuredText and Org files
  are documents in lineage; indexed JSON, YAML, TOML and text are searched but count as data.
- **Units of work.** "folder last active" in `find` and `stale` is dated per unit of work (a "thread"): the highest
  folder that sits directly inside a container, such as one experiment or one spec folder. A container is a root,
  or a folder with more than 15 subfolders.
- **Frontmatter metadata & doc-ID links.** Leading YAML frontmatter in markdown docs is parsed (pure stdlib)
  for `status`, `doc_date` (`last_reviewed`/`updated`/`modified`/`date`/`created`), `review_date`
  (`next_review`/`review_by`/`expires`), and `doc_id`/`id`. Stale statuses (`deprecated`, `superseded`,
  `obsolete`, `retired`, `archived`) are flagged and demoted by `stale_demote` (default `0.55`); overdue review
  dates raise a `⚑ review overdue` flag. Rare structured IDs matching `<= rare_id_max_docs` (default `10`) get an
  exact-phrase boost bypassing `DATA_DEMOTE`. With `id_links: true`, unambiguous doc IDs declared in frontmatter,
  headings, or Markdown table column 1 resolve prose mentions into the `links` table.
- **Opt-in Office/PDF, semantic & visual sidecars.** With `office_pdf: true`, `.docx`/`.xlsx`/`.pptx` (pure
  stdlib) and `.pdf` (optional `pymupdf` or `pypdf`) are extracted and indexed; PDFs also track unextracted
  raster/vector visual regions. Optional local sidecars (`sieve semantic`, `sieve visual`) live decoupled beside
  the index (`semantic.npy` fp16 doc vectors; `visuals/` content-addressed crops + `visual-extract (unverified)`
  FTS5 sections) and fall back silently when disabled or missing.
- **Inline `LINKED UNITS` & `PAST ROUTES`.** When scribe's `map.json` is present (`map_graph`), `find` surfaces
  up to 3 linked units not in the top 15 when results cluster tightly (`top2_share >= 0.50`). When `routes.jsonl`
  has enough history (`routes_show`), `find` lists up to 5 docs opened after similar past finds in a separate
  block never merged into BM25 ranking.
- **Wide cast.** Wordings only reach the facets someone thought of. `sieve wide` defaults to 2 cheap-subagent steps:
  1. a `scribe` map + damped-PPR graph expansion with one line per unit, from which the subagent picks units and
     wordings;
  2. a shelf of the documents inside those units, ranked by keyword, each with its lead/best-matching section,
     from which it picks documents.

  Pass `--deep` to add the optional 3rd bridge-wordings step (extracting bridge concepts from the best passages of
  picked docs and keeping the top 10 new documents), or `--fast` for zero-subagent expansion (graph PPR + matching
  scribe records + semantic units when active).

  Each run is kept in a folder under `~/.cache/sieve/wide/` (question, packets, briefs, picks, result) and can be
  replayed.
- **Auto-discovery (`discover`).** Off by default. When enabled, `sieve build` (throttled) and `sieve discover`
  scan configured parent directories using marker/glob/git rules and either append new projects to `roots`
  (`"mode": "auto"`) or record them in `discover.json` (`"mode": "suggest"`). Removing an auto-added root is
  respected until `sieve discover unignore PATH` or `--recheck`.
- **Sensitive-term scanning (`scan`).** `sieve scan` checks files or staged git diffs (`--staged`) against
  caller-configured `sensitive_terms` (`tokens`, `patterns`, `allow`) or `--terms-file` / `--term` / `--pattern`
  flags.
- **Misses.** `sieve miss` records a document an answer should have used, with what sieve can work out itself: the
  session's find wordings and wide runs (from the usage log), whether the document was among what they showed, and
  its rank now for those wordings. "not shown this session; rank 140 now" means the wordings ranked it below what was
  shown; "shown by find" means it was shown and not used. Logged misses are test cases for changes to sieve.

The project graph moved to scribe (`scribe map`; its docs/map.md); records it keeps reach `find` as described in [records.md](records.md), and what sieve learns from Claude Code
sessions in [routes.md](routes.md).
