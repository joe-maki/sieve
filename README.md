# sieve

**Local search and a project map for the working documents your LLM projects pile up, usable from Claude Code,
Antigravity, Codex CLI, Cursor, or any shell.**

## What it is

- **A search index** (the `sieve` command) over the folders you choose: markdown, HTML, YAML, TOML, JSON and text.
  A search returns ranked sections, and each result is tagged with where its document sits: beside the data it
  describes, or summarising other documents.
- **Records beside the results**: when a record keeper (scribe, a separate tool) exports
  its record graph, `find` shows the checked records on the question first (a RECORDED block) and tags each result
  that records cite with their live state. The project map that used to live here (`sieve carto`) moved into
  scribe as `scribe map` / `scribe related`, where it is joined with the records.
- **Agent integrations:** a Claude Code skill (`sieve install-skill`), plus a local stdio MCP server and lifecycle
  hooks via companion [`scribe`](https://github.com/joe-maki/scribe) (`scribe setup`) for Antigravity, Claude Code,
  Codex CLI, and Cursor.

## Why

Working with LLM agents leaves thousands of files behind: specs, plans, handoffs, reports, run logs, memory
notes. At that scale three things go wrong:

- **You can't find things.** grep returns hundreds of files in path order, and an agent searching for you reads
  whichever few it happens to open. A note that uses different words from yours never turns up.
- **Summaries drift from the record.** Findings get summarised, the summaries get summarised, and the detail that
  mattered stays in a run log nobody reopens. Agents read the summary because it ranks first.
- **Related work hides in other projects.** A tool built on your shared library, a study that grew out of an
  earlier one: the documents that matter link to the thing you're asking about without using its words.

sieve's purpose is to get you, or your agent, to the document that actually answers, and to show whether that
document is the record or a retelling of it.

## Install

Needs Python 3.9+ whose `sqlite3` includes FTS5 (python.org, Homebrew, uv and the macOS system Python do).

```sh
pipx install git+https://github.com/joe-maki/sieve      # or: uv tool install git+https://github.com/joe-maki/sieve
sieve init ~/projects ~/notes                            # the folders to index; builds the index (a minute or so)
sieve install-skill                                      # the Claude Code skill, plus a block in ~/.claude/CLAUDE.md
                                                         # saying when to load it
sieve doctor                                             # checks Python, FTS5, config, roots, index and skill
sieve discover [status|list|baseline|ignore|unignore]    # optional rule-based auto-discovery of new projects
```

Then ask Claude Code things like *"what do we know about the flaky tests?"*, *"did we already try caching the
embeddings?"*, *"who else uses the shared parser?"* or *"is the summary in PLAN.md still true?"*. If `sieve` isn't
found, or you want the optional session hooks, see [docs/install.md](docs/install.md).

## How it works

1. **Index.** Each document is split into sections (markdown and HTML headings, top-level keys in YAML, TOML and
   JSON) and stored in a local SQLite full-text index. A folder full of one kind of file (batch output, say) is
   treated as a dataset: counted as data, not searched.
2. **Search.** `sieve find` takes several wordings of one question and fuses their rankings, so the documents
   several wordings agree on rise. Matching is by word, so the wordings carry the meaning; the skill has the agent
   write them in the vocabulary documents tend to use.
3. **Lineage.** sieve resolves the links in every document to files on disk. From them it tells whether a
   document sits beside its data or summarises other documents, how many citation steps it is from data, who cites
   it, and whether another document calls it superseded. `lineage` and `stale` set a document's claims against the
   folders it cites and the newer documents around it.
4. **Wider.** For surveys, `sieve wide` defaults to 2 cheap-subagent steps (`scribe map` + damped-PPR graph
   expansion → shelf of documents in picked threads), adds an optional 3rd bridge-wordings step with `--deep`,
   and offers a zero-subagent mode with `--fast` (graph PPR + matching scribe records + semantic units when
   active). `gaps` lists what matched but was never read.
5. **Records.** If a record keeper exports a record graph ([records.md](docs/records.md)), `find` prints the
   records that match the question before the results, and tags results that records cite. sieve never indexes
   the keeper's own folders: what they say arrives checked, in the block, not as documents that mention
   everything and rank first.
6. **Skill.** The skill ties it together: several wordings per question, the right check for the question
   (status, audit, survey, who-else-used), and a stated miss rather than a guess.

More: [docs/how-it-works.md](docs/how-it-works.md), [docs/records.md](docs/records.md).

## Behind the scenes

- **The index keeps itself current.** `find` and the other commands re-index changed files as they run.
- **A local usage log** records each call (command, wordings, documents shown) in `~/.cache/sieve/usage.jsonl`, so
  misses can be studied later. It can be turned off or kept to counts only.
- **With the optional hooks**, sieve reads Claude Code's transcripts after each turn and records which documents
  each search led to, and which scripts were run: paths, hashes, times and session ids, never message text or a
  command's arguments ([docs/routes.md](docs/routes.md)).
- **`install-skill`** writes the skill to `~/.claude/skills/sieve` and adds a when-to-load block to
  `~/.claude/CLAUDE.md`. Apart from that and its config, sieve writes only under `~/.cache/sieve/`.
- **Its own outputs are never indexed**, so its lists can't turn into documents that seem to cite everything.

What each file holds and how to delete it: [docs/configuration.md](docs/configuration.md#files-sieve-writes),
[docs/privacy.md](docs/privacy.md).

## What it promises

- **Local and private.** No network (an audit hook blocks sockets), no model, no API key, Python's standard
  library only. The subagents a wide cast uses are run by your agent, under your Claude Code settings.
- **Hands off your documents.** It reads what it indexes and never changes it.
- **Checkable answers.** Every result points at a file and a line, so any claim can be checked at its source.
- **Honest signals.** Lineage tags, dates and status flags say where a document sits and how fresh it is, never
  whether it is right.
- **Measured, including what didn't work.** [docs/evaluation.md](docs/evaluation.md) has the numbers: several
  wordings put a document that shares no words with the question in the top 15 for 9 of 16 questions instead of
  1; `related` adds about 2.6 useful documents per question that find's top 30 never shows.

And what it doesn't do:

- It is keyword search by default: if none of your wordings uses a document's words, `find` won't find it. Write
  grouped probes or several wordings (or opt into the local semantic sidecar via `sieve semantic setup`).
- Code, files over 2 MB, and dataset folders aren't searched; grep them. Office (`.docx`, `.xlsx`, `.pptx`) and
  PDF files are skipped by default unless you enable `"office_pdf": true` (and optional `sieve visual setup` for
  two-speed local PDF graphic extraction).
- Lineage relies on documents naming their files. Status flags (⚑) come from words like "superseded" near a link
  and are often about something else on the line (or from YAML frontmatter `status:` / `next_review:`).
- Multi-step wide casts (`sieve wide`, `--deep`) need an agent that can launch subagents; use `sieve wide --fast`
  for zero-subagent expansion. Routes, run capture and `sieve miss` read Claude Code and Antigravity transcripts
  (`~/.claude/projects/` and `~/.gemini/antigravity*/brain/`).

## Documentation

| doc | covers |
|---|---|
| [install.md](docs/install.md) | install options, when `sieve` won't run, the session hooks |
| [commands.md](docs/commands.md) | every command and flag, with an example result |
| [how-it-works.md](docs/how-it-works.md) | sections, wordings, lineage, datasets, units of work, wide cast, misses |
| [records.md](docs/records.md) | records another tool keeps (scribe): the RECORDED block, hit tags, owned folders |
| [routes.md](docs/routes.md) | what each search led to, learned from Claude Code transcripts |
| [configuration.md](docs/configuration.md) | config keys and the files sieve writes |
| [privacy.md](docs/privacy.md) | what sieve keeps, what leaves your machine, how to delete it |
| [evaluation.md](docs/evaluation.md) | how well each part works, and what didn't help |

When pairing `sieve` with `scribe` — especially when configuring a custom domain or asking an agent to set up the
stack — start with `scribe`'s
[agent onboarding playbook](https://github.com/joe-maki/scribe/blob/main/docs/agent-onboarding.md), then
[setup guide](https://github.com/joe-maki/scribe/blob/main/docs/setup.md),
[autofill guide](https://github.com/joe-maki/scribe/blob/main/docs/autofill.md), and
[extending cookbook](https://github.com/joe-maki/scribe/blob/main/docs/extending.md).

## Development

```sh
pipx install --editable .                     # a `sieve` that runs your checkout
python3 -m unittest discover tests            # builds small made-up collections in temp folders
```

MIT licence.
