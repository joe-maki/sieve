# sieve

**Find, rank and trace the working documents your LLM projects pile up, and check what the summaries say
against the records underneath.**

Working with LLM agents leaves thousands of files behind: specs, plans, handoffs, reports, run logs, HTML
explainers, JSON results, memory notes. Two things go wrong at that scale:

- **You can't find things.** grep returns hundreds of files in path order, and an agent searching for you reads
  whichever few it happens to open. A note that uses different words from yours never turns up at all.
- **Summaries drift from the record.** Findings get summarised, the summaries get summarised, and the detail
  that mattered stays behind in a run log nobody reopens. Agents read the summary because it ranks first.

sieve is two things:

1. **A local search index** (`sieve` command) over your documents: markdown, HTML, YAML, TOML, JSON and text.
   It ranks sections by relevance, fuses several wordings of one question, and tags every result with its
   **lineage**: is it next to data, or a summary of other documents? How many citation steps to the data?
   Who cites it? Does another document call it superseded?
2. **A Claude Code skill** that tells the agent when to use which check: several wordings per question,
   `lineage` on hub documents, `stale` on documents whose folder has moved on, and `gaps` before answering, so
   matching sections it never read and summaries that dropped or changed a number turn up in seconds.

It runs entirely on your machine: no model, no API key, no network (an audit hook blocks sockets), no
dependencies beyond Python's standard library.

## Install

Needs Python 3.9+ whose `sqlite3` includes FTS5 (python.org, Homebrew, uv and the macOS system Python do).

```sh
pipx install git+https://github.com/joe-maki/sieve      # or: uv tool install git+https://github.com/joe-maki/sieve
command -v sieve                                         # should print a path; if not, see "If sieve won't run"
sieve init ~/projects ~/notes                            # the folders to index; builds the index (a minute or so)
sieve install-skill                                      # adds the Claude Code skill to ~/.claude/skills/sieve
sieve doctor                                             # checks Python, FTS5, config, index and skill
```

From a clone instead: `pipx install --editable .` (or `uv tool install --editable .`). Edits to the checkout take
effect without reinstalling. Prefer this to `pip install .`, which can put `sieve` in a folder that isn't on your
PATH (the macOS system Python does).

### If sieve won't run

The Claude Code skill runs plain `sieve`, so it has to work in a fresh shell, not just in the terminal you
installed from. What the error means:

| You see | Cause | Fix |
|---|---|---|
| `command not found: sieve` | pipx/uv put `sieve` in a folder that isn't on your PATH (usually `~/.local/bin`) | `pipx ensurepath` (or `uv tool update-shell`), then open a new terminal |
| `permission denied: sieve`, while `command -v sieve` prints nothing | A **folder** named `sieve` (often a clone of this repo) is inside a folder on your PATH, and no installed `sieve` program was found | Install it as above. Once a real `sieve` is on PATH, the folder no longer matters |
| Works in your terminal, fails in Claude Code | The PATH change is in a file Claude Code's shell doesn't read | Put it in your shell's startup file (`~/.zshrc` for zsh, `~/.bashrc` for bash), then restart Claude Code |

Once `command -v sieve` prints a path, run `sieve doctor` to check the rest (Python, FTS5, config, index, skill).

Then ask Claude Code things like *"what do we know about the flaky tests?"*, *"did we already try caching the
embeddings?"*, or *"sieve: is the summary in PLAN.md grounded?"*. The skill tells Claude when and how to use the
index; you can also run the commands yourself.

## Commands

```
sieve find "wording" ["another wording" ...]   ranked documents, best sections, lineage tag per document,
     -n 30  --in PATH_PART  --since 2026-01-01  --recent  --all-terms
                          the newest of the top 30, a ⚑ when a document's folder changed after it, and the
                          next steps this result calls for (lineage on hubs, stale on moved-on docs, gaps)
sieve lineage FILE        what it cites (docs, data, code, folders), what cites it, data beside it,
                          citation path to data, status words
sieve stale FILE          is it still true on disk? its count and status claims beside the folders it cites,
                          newer documents in its folder and elsewhere on its topic, newer documents citing it
sieve gaps "w1" "w2" ... --transcript auto   matching sections the agent never read (from what its tool
                          calls returned), documents it opened but mostly skipped, and sections whose numbers
                          no summary carries (or carries different numbers: possibly stale)
sieve wide "QUESTION" -w "w1" "w2" ...   then   sieve wide --next RUN   (after each subagent)
                          one level wider for surveys: a thread map, a shelf of documents in the picked
                          threads, and bridge wordings; the skill has a cheap subagent make each choice
sieve show FILE LINE|#N   the section holding that line, or section N      sieve tree FILE   outline
sieve usage [--days 14]   what the local usage log shows: calls, wordings per find, follow-ups per session
sieve routes learn [--full] [--hook] | stats | eval [--json FILE] | misses [--days 14]
                          what each find led to, from Claude Code transcripts (experimental, capture only)
sieve miss "QUESTION" --doc PATH[:LINE] [--why TEXT] [--cause CAUSE]   /   sieve miss --list [--days N]
                          log a document an answer missed; sieve adds the session's finds, whether the
                          document was shown, and where find ranks it now
sieve init / add-root FOLDER / build [--full] / stats / doctor / install-skill [--project DIR]
```

Example result:

```
~/projects/shop-app/runs/2026-03-02-load-test/REPORT.md  (2026-03-04, 6 section hits, wordings 1,3)
   [near-data · data: 2 cited, 14 beside · cited by 3 · ⚑ status word beside a link to it in 1 doc]
   :41  Load test > Results
      …p95 «latency» rose to 840 ms at 200 «concurrent» users; the «timeout» errors came from the pool…
```

## How it works

- **Sections.** Each document is split into sections (markdown and HTML headings; top-level keys in YAML,
  TOML and JSON, with JSON flattened to `a.b.c: value` lines so names and numbers are searchable; long text in
  80-line blocks). SQLite FTS5 ranks sections with BM25 and English stemming; a document ranks by its best section.
  Sections are numbered (`#1`, `#2`, ...) as well as given a line, because minified HTML and one-line JSON put many
  sections on the same line: `sieve show FILE '#N'` always finds the right one.
- **Several wordings.** Matching is by word, so meaning comes from asking several ways. Results for each
  wording are fused by reciprocal rank (score = sum of 1/(60 + rank)), so documents several wordings agree on
  rise. The skill has Claude write the wordings in the vocabulary documents tend to use.
- **Lineage.** References in a document (markdown links, backticked paths, bare paths and file names) count
  only when they resolve to a file that exists: relative to the document's folder and each folder above it up to
  its root. A bare name never jumps to another root, and nothing outside your home folder counts. From those
  links and the files beside each document, sieve works out a role (`near-data`, `synthesis`, `note`, or
  `data` for an indexed results file, config or log, which is the data itself), the
  fewest citation steps to data, who cites it, and status words (superseded, deprecated, retired, ...) on the
  lines of other documents that link to it. Roles describe position, never correctness.
- **Datasets aren't documents.** A folder with more than 50 files of one non-markdown type, or with 16+
  subfolders of which 80% hold that type (one folder per item, the usual shape of batch output), is treated as a
  dataset: its files aren't searched, but lineage counts them as data. An indexed markdown or HTML file is a
  document in lineage; indexed JSON, YAML, TOML and text are searched but stay data.
- **Units of work.** "folder last active" in `find` and `stale` is dated per unit of work: the highest folder
  that sits directly inside a "container" (a root, or a folder with 15+ subfolders), such as one experiment or
  one spec folder.
- **Wide cast.** For surveys, wordings only reach the facets someone thought of. `sieve wide` prepares three
  packets, and a cheap model picks from each one (the host agent runs it as a subagent; sieve calls no model).
  First comes a map with one line per unit of work (folder, newest date, document count, titles of its lead
  documents), from which it picks folders and wordings. Then comes the shelf, the documents inside those folders
  ranked by keyword, each with a one-line extract of its best-matching section, from which it picks documents. Last come the best passages found so far, from which it names
  "bridge" concepts that probably have documents of their own; sieve searches those and keeps the top 10 new
  documents. Each run is kept in a folder under `~/.cache/sieve/wide/` (question, packets, picks, result), so it
  can be replayed or turned into a test case. On one collection, across 7 survey questions with 40 known answer
  documents, `find`'s fused top 30 held 19. The wide cast brought that to 28 and added about 23 documents per
  question. Dense embeddings tried on the same questions added nothing: the misses were facets nobody had
  searched for, not synonyms. Shelf extracts came later: on the same questions, with the map step held fixed, find's top 30 plus
  the shelf picks held 28 and 29 of the 40 with extracts against 24 and 25 with titles alone (two runs each), at
  the same number of documents and about a third more subagent tokens.

## Configuration

`~/.config/sieve/config.json` (or `$SIEVE_CONFIG`). Only `roots` is required:

```json
{
  "roots": ["/Users/me/projects", "/Users/me/notes"],
  "doc_exts": [".md", ".markdown", ".html", ".htm", ".txt", ".rst", ".org", ".yaml", ".yml", ".toml", ".json"],
  "skip_dir_names": ["node_modules", ".git", ".venv", "dist", "build"],
  "skip": [{"why": "model outputs", "globs": ["/Users/me/projects/*/runs/*"],
            "keep_names_re": "^(README|REPORT|SUMMARY)[^/]*\\.md$"}],
  "bulk_threshold": 50,
  "max_bytes": 2000000,
  "container_subdirs": 15,
  "index": "~/.cache/sieve/index.sqlite",
  "summary_globs": ["/Users/me/notes/*.md"]
}
```

Every call appends one line to a local usage log (`~/.cache/sieve/usage.jsonl`: time, command, wordings, flags,
Claude Code session id, result count, and for `find` the documents it showed with their section lines). It never
leaves the machine; `"usage_log": false` turns it off and `"usage_log_queries": false` keeps the counts but drops
the wordings and the shown documents.

`sieve miss` appends to `misses.jsonl` beside the usage log (`"misses_log"` to move it): the question, the
documents and your reason, plus the session's find wordings, whether each document was shown, and its rank now.
Logged misses are the material for testing any change to sieve on cases it actually failed.

`summary_globs` names the documents people read instead of the records (notes, memory files, overviews), for
`sieve gaps`' summary check. Without it, files named README, INDEX, SUMMARY, HANDOFF, STATUS, ... count.

`skip` entries leave out matching paths, except file names matching `keep_names_re` (handy for keeping the
README of an output folder). Optional: `kinds` (extension lists for `doc` / `data` / `code`) and `status_regex`.

## Routes (experimental, capture only)

Which documents did an agent open after a `find`, and had `find` shown them? `sieve routes learn` reads Claude
Code's transcripts (`~/.claude/projects/`, subagents included) and appends one event per `find` call (wordings, the
documents it showed) and per indexed document opened after it in the same turn (Read, `cat`, `sed`, `head`, `tail`,
`less`, `bat`, `sieve show/tree/lineage/stale`). When a turn runs several finds, an open belongs to the latest find
that showed the document (in its own list or its wide cast), else to the latest find. A document the user's own message names is
not counted, nor are opens in a session still running (a transcript written in the last 10 minutes waits for a later
learn). A `sieve wide --next` result widens what the turn's find showed: documents the wide cast listed count as shown,
so they are never scored as misses. A wide run in a turn with no find gets a record of its own (`"anchor": "wide"`,
with the run's wordings), so the documents opened after it are kept too; the eval leaves these out. Each open carries the document's hash when it was read and whether the answer
named it. Learning is incremental and idempotent; `--full` re-reads everything.

Claude Code deletes transcripts after `cleanupPeriodDays` (30 by default), so learn at least that often; the store
then holds the only copy, and `--full` can rebuild only from transcripts that still exist. Hooks in
`~/.claude/settings.json` do it for you. `--hook` reads the hook's JSON, learns that session at once, and never fails.
A Stop hook learns each turn as it finishes (sessions left open in a tab or editor panel may never end); a
SessionEnd hook covers `/clear` and `/resume`. A learn that finds nothing new takes about a tenth of a second.

```json
{"hooks": {
  "Stop": [{"hooks": [{"type": "command", "timeout": 30, "async": true,
    "command": "\"$HOME/bin/sieve\" routes learn --hook >/dev/null 2>&1 || true"}]}],
  "SessionEnd": [{"hooks": [{"type": "command", "timeout": 60,
    "command": "\"$HOME/bin/sieve\" routes learn --hook >/dev/null 2>&1 || true"}]}]}}
```

`sieve routes eval` replays the store: for each find, could the finds of *earlier sessions* with matching wordings
have pointed at the documents it opened but did not show, better than a plain list of the most-opened documents?
It prints three matchers and a fixed gate (≥ 30 eligible finds, ≥ 10 hits, ≥ 2× the popularity list's hits).
`sieve routes stats` counts what has been captured. `sieve routes misses` lists the documents opened after a find
that didn't show them: candidate misses, some reached on purpose another way, the rest worth a `sieve miss`.
Nothing here changes what `find` shows.

The store is `routes.jsonl` beside the usage log, append-only; where each transcript was read up to is kept in
`routes.cursor.json` beside it, overwritten on each learn. (Stores from before 0.4.2 carried that position inside
`routes.jsonl`, one copy per learn; the first learn after upgrading moves it out and shrinks the store.) Config:

```json
{
  "routes": true,
  "routes_store": null,
  "routes_transcripts": null,
  "routes_exclude": {"projects": ["*scratch*"], "sessions": [], "text_re": "my-eval-folder|answers\\.json"}
}
```

`routes_transcripts` takes globs (default: Claude Code's main and subagent transcripts). `routes_exclude.text_re`
drops a whole session when it matches a user message or a tool call's input: use it to keep sessions that saw
evaluation answers out of the evidence. Routes are off when `"usage_log_queries"` is false.

## Privacy

Nothing leaves your machine. The index (`~/.cache/sieve/index.sqlite`) holds a copy of the text of every
indexed document, so treat it like the originals; `sieve build --full` rebuilds it. Use `skip` for folders that
must never be read (keys, private notes). The skill asks Claude to work through subagents on your machine; what
Claude Code sends to its model is governed by your Claude Code settings, as for any file it reads.
A wide cast keeps the question and the packets (folder names, titles, short passages) in its run folder under
`~/.cache/sieve/wide/`. Its subagents read those packets the way Claude reads any file. Delete the folder to
remove the runs.
`sieve routes learn` reads your Claude Code transcripts but stores only find wordings, document paths, hashes and
times; never what you typed. Delete `routes.jsonl` and `routes.cursor.json` to remove it. `misses.jsonl` holds
the questions you log with `sieve miss`; delete it to remove them.

## How well does it work?

Measured on one private collection (about 6,700 markdown documents across 12 project folders), with 48 target
sections chosen by an agent that browsed without searching. 16 queries share words with their target, 16 share at
most one, 16 share none. Five rewordings per query were written by a second agent that saw only the query text.

| Target in the top 15 | shares words | ≤1 shared | none | MRR |
|---|---|---|---|---|
| the query alone | 14 / 16 | 2 / 16 | 1 / 16 | 0.30 |
| query + 5 rewordings, fused | 15 / 16 | 11 / 16 | 9 / 16 | 0.43 |

Per query, fused search moved 32 targets up and 6 down (sign test p < 0.0001); 18 entered the top 15 and none
left. The cost: when the query already uses the document's words, the target slips a few places at the top. Word
statistics without a model (pseudo-relevance feedback, co-occurrence expansion) were tried and dropped: no gain.

Those numbers index markdown only. With the default formats (8,600 more HTML, JSON, YAML, TOML and text files
in the same folders after dataset folders are left out), fused search puts 33 of the 48 markdown targets in the
top 15 instead of 35 (MRR 0.39 instead of 0.43): the extra files compete with the targets.

The benefit, measured the same way on 24 non-markdown targets (8 HTML, 6 JSON, 5 YAML/TOML, 5 text; 8 per kind):
with markdown only none can be found; with the default formats, the query alone puts 9 in the top 15, and with
five rewordings 12 are in the top 15 and all 24 are found somewhere. Queries that share words with the file do
well (8 of 8 in the top 15); fully reworded queries for terse data files mostly don't (1 of 8), because a JSON
value like `recall 0.667` shares no words with "two thirds". If you only want markdown, set
`"doc_exts": [".md", ".markdown"]`.

Links, judged by an agent that read each line in context: 57 of 60 randomly sampled resolved links pointed at the
right file; the three misses led to the "inside your home folder" rule. 61% of `.md` references resolve; most of
the rest are bare names shared by several files (left unresolved on purpose), templates, or files that no longer
exist.

These are one collection's numbers, not a benchmark.

## Limits

- Keyword search: if none of your wordings uses the document's words, it won't be found. Write several.
- Code, files over 2 MB, dataset folders, Office and PDF files aren't searched; grep them.
- Lineage relies on documents naming their files. Lineage roles say where a document sits, not whether it's right.
- Status flags (⚑) come from words like "superseded" near a link and are often about something else on the line.

## Development

```sh
python3 -m unittest discover tests      # builds a small made-up collection in a temp folder
PYTHONPATH=src python3 -m sieve find "..."   # run from the checkout
```

For a `sieve` command that runs your checkout, use `pipx install --editable .` (see Install) rather than a
hand-made wrapper script. A wrapper only works if its folder is on PATH, and a clone named `sieve` in a PATH
folder then gives `permission denied` instead of a clear error.

MIT licence.
