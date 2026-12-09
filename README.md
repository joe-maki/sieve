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
2. **A Claude Code skill** that tells the agent how to search and which check to run when: several wordings per
   question, `lineage` on hub documents, `stale` on documents whose folder has moved on, a wide cast for surveys,
   `gaps` before answering, and `miss` when an answer turns out to have missed a document.

sieve itself makes no network calls (an audit hook blocks sockets), runs no model and needs no API key. It uses
only Python's standard library.

## Install

Needs Python 3.9+ whose `sqlite3` includes FTS5 (python.org, Homebrew, uv and the macOS system Python do).

```sh
pipx install git+https://github.com/joe-maki/sieve      # or: uv tool install git+https://github.com/joe-maki/sieve
command -v sieve                                         # should print a path; if not, see "If sieve won't run"
sieve init ~/projects ~/notes                            # the folders to index; builds the index (a minute or so)
sieve install-skill                                      # adds the Claude Code skill to ~/.claude/skills/sieve, plus a
                                                         # block in ~/.claude/CLAUDE.md saying when to load it
sieve doctor                                             # checks Python, FTS5, config, roots, index and skill
```

From a clone: `pipx install --editable .` (or `uv tool install --editable .`). Edits to the checkout take effect
without reinstalling. `pip install .` can put `sieve` in a folder that isn't on your PATH (the macOS system Python
does), so prefer pipx or uv.

### If sieve won't run

The Claude Code skill runs plain `sieve`, so it has to work in a fresh shell, not just in the terminal you
installed from.

| You see | Cause | Fix |
|---|---|---|
| `command not found: sieve` | pipx/uv put `sieve` in a folder that isn't on your PATH (usually `~/.local/bin`) | `pipx ensurepath` (or `uv tool update-shell`), then open a new terminal |
| `permission denied: sieve`, while `command -v sieve` prints nothing | A **folder** named `sieve` (often a clone of this repo) is inside a folder on your PATH, and no installed `sieve` program was found | Install it as above. Once a real `sieve` is on PATH, the folder no longer matters |
| Works in your terminal, fails in Claude Code | The PATH change is in a file Claude Code's shell doesn't read | Put it in your shell's startup file (`~/.zshrc` for zsh, `~/.bashrc` for bash), then restart Claude Code |

Once `command -v sieve` prints a path, run `sieve doctor` to check the rest.

## Use

Ask Claude Code things like *"what do we know about the flaky tests?"*, *"did we already try caching the
embeddings?"*, or *"sieve: is the summary in PLAN.md grounded?"*. The skill tells Claude when and how to use the
index. You can also run the commands yourself.

## Commands

```
sieve find "wording" ["another wording" ...]   ranked documents, best sections, lineage tag per document,
     -n 15  --in PATH_PART  --since YYYY-MM-DD  --recent  --all-terms
                          the newest of the top 30, a ⚑ when a document's folder changed after it, the
                          next steps this result calls for (lineage on hubs, stale on moved-on docs, gaps),
                          and the next best results grouped by area. --recent: the 50 most relevant, newest first
sieve lineage FILE        what it cites (docs, data, code, folders), what cites it, data beside it,
                          citation path to data, status words
sieve stale FILE          is it still true on disk? its count and status claims beside the folders it cites,
                          newer documents in its folder and elsewhere on its topic, newer documents citing it
sieve gaps "w1" "w2" ... --transcript auto
     -n 25  --pool 60  --seen PATH[:A-B] ...  --in PATH_PART  --since YYYY-MM-DD  --data  --json FILE
                          matching sections the agent never read (from what its tool calls returned),
                          documents it opened but mostly skipped, and sections whose numbers no summary
                          carries or carries differently
sieve wide "QUESTION" -w "w1" "w2" ...   then   sieve wide --next RUN   (after each subagent)
                          one level wider for surveys: a thread map, a shelf of documents in the picked
                          threads, and bridge wordings; a cheap subagent makes each choice
sieve miss "QUESTION" --doc PATH[:LINE] [--doc ...] [--why TEXT] [--cause CAUSE] [--session ID]
sieve miss --list [--days N]
                          log a document an answer missed; sieve adds the session's finds and wide runs,
                          whether the document was shown, and where find ranks it now
sieve cartographer build | units [PATH] [--depth N] | hop UNIT [-n N] [--fine] | hubs | report
sieve cartographer export --graphml FILE [--level top|unit|all]        (`sieve carto` for short)
sieve cartographer tools [UNIT|WORDS] [--sort cited|runs|recent] | learn [--full]
sieve cartographer related ["wording" ...] [--from UNIT ...] [--users | --sources] [-n 15]
                          a graph of the projects, studies, components, notes and tools under the roots:
                          what each folder is, what links to what, hubs and bridges, which scripts are
                          shared tools and how often they run; related: documents in other projects
                          linked to where find's answers sit (see Cartographer)
sieve show FILE LINE|#N   the section holding that line, or section N
sieve tree FILE           outline with section numbers, lines and word counts
sieve usage [--days 14]   what the local usage log shows: calls, wordings per find, follow-ups per session
sieve routes learn [--full] [--hook] | stats | eval [--json FILE] | misses [--days 14]
                          what each find led to, learned from Claude Code transcripts (see Routes)
sieve init FOLDER ... [--force] [--no-build]    write a config for these folders and build the index
sieve add-root FOLDER     index one more folder
sieve build [--full]      update the index (find and the other commands also update it as they run)
sieve stats               indexed documents by area
sieve doctor              check the install
sieve install-skill [--project DIR] [--no-claude-md]   install the skill into ~/.claude/skills (or
                          DIR/.claude/skills) and its when-to-load block into the matching .claude/CLAUDE.md
```

`--cause` for `sieve miss` is one of `narrow-search`, `stale-doc`, `summary-not-source`, `output-cut`,
`no-recency`, `out-of-scope`, `shown-not-read`, `other`, `unknown` (the default).

Example `find` result:

```
~/projects/shop-app/runs/2026-03-02-load-test/REPORT.md  (2026-03-04, 6 section hits, wordings 1,3)
   [near-data · data: 2 cited, 14 beside · cited by 3 · ⚑ status word beside a link to it in 1 doc]
   :41  Load test > Results
      …p95 «latency» rose to 840 ms at 200 «concurrent» users; the «timeout» errors came from the pool…
```

## How it works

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

## Configuration

`~/.config/sieve/config.json` (or `$SIEVE_CONFIG`). Only `roots` is required. Defaults:

```json
{
  "roots": ["/Users/me/projects", "/Users/me/notes"],
  "doc_exts": [".md", ".markdown", ".html", ".htm", ".txt", ".rst", ".org", ".yaml", ".yml", ".toml", ".json"],
  "skip_dir_names": ["node_modules", ".git", ".hg", ".svn", ".venv", "venv", "env", "site-packages", "dist",
                     "build", "__pycache__", ".cache", ".next", ".tox", ".mypy_cache", ".pytest_cache", "target"],
  "skip": [],
  "bulk_threshold": 50,
  "max_bytes": 2000000,
  "container_subdirs": 15,
  "index": "~/.cache/sieve/index.sqlite"
}
```

| key | what it does |
|---|---|
| `roots` | folders to index |
| `doc_exts` | file types to index. Markdown only: `[".md", ".markdown"]` |
| `skip_dir_names` | folder names never entered |
| `skip` | `[{"why": "model outputs", "globs": ["/Users/me/projects/*/runs/*"], "keep_names_re": "^(README\|REPORT)[^/]*\\.md$"}]`: leave out matching paths, except file names matching `keep_names_re` |
| `bulk_threshold` | files of one non-markdown type that make a folder a dataset |
| `max_bytes` | larger files are skipped |
| `container_subdirs` | a folder with more subfolders than this is a container (see Units of work) |
| `index` | the index file. `$SIEVE_INDEX` overrides it |
| `summary_globs` | the documents people read instead of the records (notes, memory files, overviews), for `gaps`' summary check. When unset, files whose names match `summary_names_re` count |
| `summary_names_re` | default `^(README\|INDEX\|SUMMARY\|HANDOFF\|STATUS\|OVERVIEW\|MEMORY\|NOTES\|CHANGELOG\|CLAUDE)\b`, case-insensitive |
| `kinds` | extension lists for `doc` / `data` / `code`; a list given replaces the built-in list for that kind |
| `status_regex` | the words that raise a ⚑ status flag |
| `usage_log` | path of the usage log, or `false` to turn it off |
| `usage_log_queries` | `false` keeps counts but drops wordings and shown documents from the usage log; also turns routes off |
| `misses_log` | path of the miss log |
| `routes`, `routes_store`, `routes_transcripts`, `routes_exclude` | see Routes |
| `cartographer` | see Cartographer |

## Files sieve writes

All beside the index in `~/.cache/sieve/` unless configured elsewhere:

| file | holds |
|---|---|
| `index.sqlite` | the index, including a copy of the text of every indexed document. `sieve build --full` rebuilds it |
| `usage.jsonl` | one line per call: time, command, working folder, Claude Code session id, wordings, flags, seconds, result count, and for `find` and `wide` the documents shown with their section lines |
| `misses.jsonl` | one line per `sieve miss`: the question, documents, reason and cause, the session's find wordings and wide runs, and per document whether it exists, is indexed, was shown, and its rank now |
| `wide/<run>/` | one folder per wide cast: question, wordings and baseline (`run.json`), map, shelf, passages, briefs, the subagents' picks, `result.json` |
| `routes.jsonl`, `routes.cursor.json` | see Routes |
| `cartographer.json` | the graph, in JSON Graph Format v2: units, edges with evidence and dates, communities and roles. `sieve cartographer build` rebuilds it |
| `runs.jsonl`, `runs.cursor.json` | script runs seen in Claude Code transcripts: which script, when, which session (never its arguments). See Cartographer |

sieve never indexes these files or the `wide/` folder, wherever the config puts them. The listings a wide cast
writes (map, shelf, passages) begin with a `sieve:generated` line; any file carrying that line in its first 300
characters is skipped at index time, so a copy saved into an indexed folder can't turn into a document that cites
everything.

## Routes

Capture and measurement only: nothing here changes what `find` shows.

`sieve routes learn` reads Claude Code's transcripts (`~/.claude/projects/`, subagents included) and appends to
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
  "routes_store": null,
  "routes_transcripts": null,
  "routes_exclude": {"projects": ["*scratch*"], "sessions": [], "text_re": "my-eval-folder|answers\\.json"}
}
```

`routes_store` moves `routes.jsonl` (the cursor file sits beside it). `routes_transcripts` takes globs (default:
Claude Code's main and subagent transcripts). `routes_exclude` leaves out projects (globs on Claude Code's project
folder names) and sessions; `text_re` drops a whole session when it matches a user message or a tool call's input,
for example to keep sessions that saw evaluation answers out of the evidence. Routes are off when
`usage_log_queries` is false.

## Cartographer

A graph of what lives under the roots, built from the disk and the index alone (no model, about seconds).
`sieve cartographer build` writes it as a [JSON Graph Format v2](https://jsongraphformat.info/) file
(`cartographer.json`, beside the index); the other subcommands read it, and any JGF reader can too.
`export --graphml FILE` writes GraphML for viewers such as Gephi, yEd and Cytoscape. It is not rebuilt
automatically: rerun `build` after the index changes.

**Units** come from folder markers. A folder with its own `.git` and local commits is a `repo`; a clone whose
history holds no local commit is `vendored` (recorded even when `skip_dir_names` keeps it out of the index); a
package manifest makes a `project`, or a `package` inside another unit; a folder whose subfolders are mostly
dated is a `log` of `study` units; a folder of front-matter notes is `notes`, each file a `note`; a folder of
data files is `data`; a root without markers is a `container` whose children are projects. Subfolders with
their own docs or code become `component`s of the unit above. A study is a leaf: its subfolders fold into it.

**Edges** are typed and carry evidence (`path:line`) and dates. `references`: a document in one unit links to a
path in another; each citing document adds 1/√k, where k is the number of units it links to, so an index that
links everything adds little to each edge. `related`: a `[[wiki-link]]` between notes (`-`, `_` and spaces match
each other). `isPartOf`: the folder tree. The project-level graph rolls
edges up by each folder's role (below); a rolled-up edge keeps each relation's share of its weight (`weights`).

**Roles.** Each folder also gets a role, judged from evidence on disk (`role_why` lists it), which decides how it
appears in the project-level graph:
- `unit`: its own node: a project, a sub-project with its own marker or citers, a study, a spec;
- `part`: folds into its owner: code, docs, task lists, run output (`out/`, `results/`, `*.d/`);
- `resource`: its own node, marked as data: corpora, archives, kept third-party clones;
- `hidden`: left out: environments, caches, build output, scratch.

A child of a data folder is a resource unless it shows project evidence of its own (a marker, code, citers).

**Related.** `sieve carto related` runs `find` on the wordings, takes the units its top 15 results sit in, and
walks to their strongest neighbours in the project-level graph (broadcasters and hidden folders left out). For
each neighbour it shows one document (its best match for the words, else its summary document: README,
HANDOFF, SYNTHESIS, REPORT, PLAN … at the shallowest level) with its own title, and the two link lines that say
most about the link (quoted from the link table: lines using the search's words first, then lines with prose rather
than bare paths). The rows are built for a reader that chooses, usually the calling model: the quoted line tells a
real use ("built on X's packer") from a passing mention without opening anything.

The caller can steer. `--from UNIT` starts from a unit it names instead of find's top results (the wordings then
only choose each row's document); `--users` keeps the units that cite the start (who used or built on it),
`--sources` the units it cites (what it built on). It is meant for "who
else used or built on X" and "what came before this", whose answers sit in other projects that link to X and
often don't share the search's words.

Measured on 10 real questions (5 usage or lineage, 5 topic), each pool judged blind by two or three model judges
with planted controls: `related` adds about 2.6 useful documents per question that find's top 30 never shows
(3.8 on usage and lineage questions, 1.4 on topic questions), against about 0.5 from random folders in the same
area. About 1 row in 5 is useful. It does not beat reading find's next 15 results on average; it finds different
things. Use it after find, not instead of it.

Reading the rows pays: shown the same 150 rows, a model choosing which to open picked about 4 per question and
got 75 % of the useful ones at 56 % precision with the quoted lines (Opus; Sonnet 62 % at 50 %), against 66 % at
47 % (Sonnet 59 % at 40 %) with path-only rows.

**Tools.** A script (a `.sh`, or a `.py` with a shebang or a `__main__` block) becomes its own `tool` node, under
the unit that holds it, when any of these holds:
- a document outside the script's own folder names its path;
- a manifest declares it as an entry point (`[project.scripts]` in pyproject.toml, `bin` in package.json);
- it sits in a folder listed in `tool_dirs` (such as `~/bin`), which needn't be under a root;
- Python code in another unit imports it (a module qualifies this way without a `__main__` block);
- a file with the same contents sits in another unit.

How often a script ran is not a qualifier, because transcripts are swept after about 30 days, and a tool put down
for months still counts. Other scripts stay folded into their folder. The tool's summary is its module docstring,
the argparse description or a shell script's first comment, read with `ast` and never executed. Tools fold into
their unit's project in the project-level graph (a tool in a tool folder stays itself) and add three
relations:
- `imports`: Python imports, resolved through the importing file's folder and literal `sys.path` entries;
- `wraps`: a tool-folder wrapper → the paths it runs;
- `wasDerivedFrom` (PROV): a copied script → the oldest file with the same contents.

Each source file spreads one unit of weight across the units it reaches, as a document does. Pairs inside one
unit's own subtree are structure, not edges. A copy or an import means "builds on", not "same effort".

**Runs** are captured from now on, as metadata. `sieve carto learn` (and the Stop/SessionEnd hook that already runs
`sieve routes learn --hook`) reads Bash calls in Claude Code transcripts and appends one event per script run to
`runs.jsonl`: script path, time, session, project folder, and whether it was a subagent. Arguments are never kept.
`cd` is followed, `python`, `uv run`, `bash`/`sh`/`zsh` and direct paths are recognised, `-c`/`-m` and throwaway
temp scripts are skipped. The first learn backfills whatever transcripts are still on disk. `build` adds `runs`,
`sessions`, `first_run` and `last_run` to each tool, and counts other scripts' runs toward the unit that holds
them. Run capture reads the transcripts `routes_transcripts` names and honours `routes_exclude` (projects and
sessions).

**Measures** on the project-level graph: Louvain communities; Guimerà–Amaral roles (`provincial hub`: the centre
of one community; `connector hub`: a hub linked across communities; `connector`: a bridge); betweenness for
bridges. A **broadcaster** links to nearly everything and is linked from almost nothing (an eval folder whose
cases point all over, an index note): by default, out-degree above the mean plus 3 standard deviations, at
least 20, and at least 10 × (in-degree + 1). Broadcasters stay in the graph and in `hop`, but sit out
communities, roles and bridges.

```
sieve carto related "shared-lib" "shared lib used by"   # other projects' documents linked to find's answers
sieve carto hop shared-lib         # neighbours, strongest first: ← cites it, → it cites; evidence and dates
sieve carto hop app/parser         # a component: edges of its whole subtree
sieve carto units ~/projects       # the unit tree, with why each folder got its kind
sieve carto report                 # hubs, bridges, broadcasters, components cited from many other
                                   # projects, tools, vendored clones, projects and studies linked to nothing
sieve carto tools                  # every tool: what it does, who cites, imports or wraps it, runs
sieve carto tools corpus registry  # tools whose name, path or summary hold all the words
sieve carto tools app --sort runs  # the tools in one unit, most run first
```

Configuration, every key optional:

```json
"cartographer": {
  "store": null,
  "resolution": 1.0,
  "broadcaster": {"auto": true, "sd": 3.0, "floor": 20, "ratio": 10},
  "broadcasters": [],
  "not_broadcasters": [],
  "ignore": [],
  "tool_dirs": [],
  "capture_runs": true,
  "runs_store": null
}
```

`broadcasters` and `not_broadcasters` are globs that force or veto the flag; `ignore` (globs) leaves folders
or files out of the graph entirely. `store` defaults to `cartographer.json` beside the index, and `runs_store` to
`runs.jsonl` beside it. `capture_runs: false` stops run capture (the hook and `learn` then record nothing).

## Privacy

sieve sends nothing anywhere; everything it writes stays in the files listed above.

- The index holds a copy of the text of every indexed document: treat it like the originals. Use `skip` for
  folders that must never be read (keys, private notes).
- What Claude Code sends to its model is governed by your Claude Code settings, as for any file it reads. That
  includes sieve's output and the wide-cast packets (folder names, titles, extracts and passages), which Claude
  subagents read.
- `sieve routes learn` reads your Claude Code transcripts but stores only find wordings, document paths, hashes,
  times and session ids, never message text. `sieve carto learn` stores script paths, times and session ids,
  never a command's arguments.
- To remove what sieve keeps, delete the files: `routes.jsonl` and `routes.cursor.json`, `runs.jsonl` and
  `runs.cursor.json`, `misses.jsonl`,
  `usage.jsonl`, the `wide/` folder, and `index.sqlite`.

## How well does it work?

Everything below was measured on one person's working documents (6,700 markdown files at first, about 16,000
documents of all formats now), mostly using questions from real past sessions where an agent's answer had missed
something. The samples are small. Read these numbers as evidence that each part does its job, not as a benchmark.

**In short**

- **Several wordings matter most.** When a question shares no words with the document that answers it, the
  question alone puts that document in the top 15 for 1 question in 16. With five rewordings fused, it's 9 in 16.
- **`gaps` finds what the agent skipped.** In two of four past misses, the material the answer lacked was at or
  near the top of `gaps`' list of unread sections, about 4 seconds after the agent's searches.
- **`stale`, `lineage` and the recency header flag outdated documents.** In three past cases where an agent relied
  on an out-of-date document, `find`'s output flagged it or pointed to the newer one, in 2–5 seconds.
- **A wide cast widens surveys.** On 7 survey questions, `find`'s top 30 held 19 of the 40 documents a full
  answer needed; a wide cast found 28, for three cheap subagent calls and one to two minutes.
- **Effect on whole answers: small so far.** In blind grading of five real questions, the current skill beat the
  first version 4 to 1, by margins within grading noise, at about 40% more cost. No test has yet compared an agent
  with sieve to one without it.

### Several wordings

48 target documents were picked by an agent that browsed the collection without searching, and a question was
written for each: 16 that share words with their target, 16 that share at most one, 16 that share none. A second
agent, shown only the question, wrote five rewordings of each.

| Target in the top 15 | shares words | shares ≤1 word | shares none |
|---|---|---|---|
| the question alone | 14 / 16 | 2 / 16 | 1 / 16 |
| question + 5 rewordings | 15 / 16 | 11 / 16 | 9 / 16 |

Fusing moved 18 targets into the top 15 and none out. When the question already uses the document's words, the
target can slip a few places near the top. Measured with version 0.1.0, markdown only; the question set wasn't
kept, so later versions haven't been re-measured.

Indexing other formats has a cost and a gain: the HTML, JSON, YAML, TOML and text files beside the markdown
compete with it (33 of the 48 markdown targets in the top 15 instead of 35), and in exchange 24 targets in those
formats become findable (12 in the top 15 with rewordings). Terse data files are the hard case: a JSON value like
`recall 0.667` shares no words with "two thirds".

### The checks, replayed on past misses

Each case is a real question whose answer missed something. The new commands were run where the agent had
searched, to see whether their output would have shown it the miss.

| What went wrong | What sieve showed | Time |
|---|---|---|
| The agent cut a long result at 150 lines | `gaps`: 4 of the 6 missed points were in the top 10 unread sections | ~4 s |
| The agent answered from a summary note and read 3 of the 12 sections of the report it summarized | `gaps`: its "opened but mostly unread" list was the list of what the answer missed | ~4 s |
| A survey question where one facet was never searched, plus a miscount | `gaps`: nothing useful. It only works with the agent's own wordings, and counts aren't what it checks | ~4 s |
| A broad question over a large registry | `gaps`: the best missed section ranked 58th, too deep to help | ~4 s |
| A status question where the newest plan was missed and an outdated README was trusted | `find`'s header named the newest plan; `stale` on the README listed the newer documents | ~5 s |
| A document said "0 acquired" while hundreds of files sat on disk | `stale` listed the newer documents that held the real state | ~2 s |
| A document cited by 15 others, with an outdated catalogue, was relied on as it stood | `find` suggested `lineage` on it, which lists everything that copies its claims | ~4 s |

These are replays with the answer known, not fresh runs: they show what the output contained, not whether an
agent would have acted on it. In two weeks of real use, `find` suggested `lineage` or `stale` in 14 sessions, and
the agent ran one in 3.

### Wide cast

7 survey questions, with 40 documents that a full answer needed, listed in hindsight:

| | documents found (of 40) | documents handed to the agent |
|---|---|---|
| `find`, top 30 | 19 | 30 |
| + map and shelf steps | 26 | ~43 |
| + bridge step (the full wide cast) | 28 | ~53 |

Adding an extract of each document's best section to the shelf lines raised the shelf step from 24–25 to 28–29
(two runs each, same number of documents); `sieve wide` has done this since 0.4.2. Each step is one subagent call on
a small model.

### Whole answers

Five real questions were re-asked in fresh sessions, and a grader who didn't know which setup wrote which answer
scored them against what a complete answer needed. The first comparison (the reworked skill against the earlier
one) split 2–2 with one tie; after a second revision, the current skill won 4–1 with no material errors, at about
40% more cost and similar time. The margins were within what re-grading the same answers changed, so this shows
the skill doesn't hurt, not that it clearly helps. Both setups had sieve's search, so these comparisons say nothing
about sieve against no sieve.

### What didn't help

- **Embeddings.** A dense index found fewer answer documents than keyword search (16 vs 20 of 48 in the top 30)
  and none that keyword search missed; its top results filled with JSON data files. Embeddings help when the words
  differ, but the misses here came from parts of a question nobody searched for, which no ranking can find.
- **A checklist of ways to read the question** before searching found nothing extra, and nearly doubled the
  documents handed over.
- **Reusing past searches** (showing documents that earlier, similar searches led to) caught 0 of 48 targets in an
  offline test. sieve records them (see Routes) but doesn't use them yet.

### Links

An agent read 60 randomly sampled resolved links in context: 57 pointed at the right file, and the three misses
came from the rule that a link must stay inside your home folder. 61% of `.md` references resolve; most of the rest
are bare names shared by several files (left unresolved on purpose), templates, or files that no longer exist.

## Limits

- Keyword search: if none of your wordings uses the document's words, it won't be found. Write several.
- Code, files over 2 MB, dataset folders, Office and PDF files aren't searched; grep them.
- Lineage relies on documents naming their files. Lineage roles say where a document sits, not whether it's right.
- Status flags (⚑) come from words like "superseded" near a link and are often about something else on the line.
- Wide casts need an agent that can launch subagents.
- Routes and `sieve miss` read Claude Code's transcript and session conventions; other agents aren't supported.

## Development

```sh
python3 -m unittest discover tests            # builds small made-up collections in temp folders
PYTHONPATH=src python3 -m sieve find "..."    # run from the checkout
```

For a `sieve` command that runs your checkout, install it with `pipx install --editable .` (see Install).

MIT licence.
