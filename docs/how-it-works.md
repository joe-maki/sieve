# How sieve works

[← README](../README.md)

- **Sections.** Each document is split into sections: markdown and HTML headings; top-level keys in YAML, TOML
  and JSON, with JSON flattened to `a.b.c: value` lines so names and numbers are searchable; long text in 80-line
  blocks. SQLite FTS5 ranks sections with BM25 and English stemming, and a document ranks by its best section.
  Sections are numbered (`#1`, `#2`, ...) as well as given a line, because minified HTML and one-line JSON put many
  sections on one line: `sieve show FILE '#N'` always finds the right one.
- **Several wordings.** Matching is by word, so meaning comes from asking several ways. The results for each
  wording are fused by reciprocal rank (score = sum of 1/(60 + rank)), so documents several wordings agree on
  rise. The skill has Claude write the wordings in the vocabulary documents tend to use.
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
- **Wide cast.** Wordings only reach the facets someone thought of. `sieve wide` prepares three packets, and a cheap
  model, run by the host agent as a subagent, picks from each (sieve itself calls no model):
  1. a map with one line per thread (folder, newest date, document count, titles of its lead documents), from
     which it picks threads and wordings;
  2. a shelf of the documents inside those threads, ranked by keyword, each with an extract of its best-matching
     section, from which it picks documents;
  3. the best passage of each document found so far, from which it names "bridge" concepts likely to have
     documents of their own. sieve searches those and keeps the top 10 new documents.

  Each run is kept in a folder under `~/.cache/sieve/wide/` (question, packets, briefs, picks, result) and can be
  replayed.
- **Misses.** `sieve miss` records a document an answer should have used, with what sieve can work out itself: the
  session's find wordings and wide runs (from the usage log), whether the document was among what they showed, and
  its rank now for those wordings. "not shown this session; rank 140 now" means the wordings ranked it below what was
  shown; "shown by find" means it was shown and not used. Logged misses are test cases for changes to sieve.

The project graph moved to scribe (`scribe map`; its docs/map.md); records it keeps reach `find` as described in [records.md](records.md), and what sieve learns from Claude Code
sessions in [routes.md](routes.md).
