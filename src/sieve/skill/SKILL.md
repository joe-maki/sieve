---
name: sieve
description: Search, rank and trace the user's own working documents (notes, specs, reports, handoffs, logs of decisions; markdown, HTML, YAML, TOML, JSON, text) with the local `sieve` command, and check summaries against the records under them and the newer documents beside them. Load it BEFORE the first search or file read whenever the user asks what is known, recorded or decided about something; where things stand on a project ("where are we on X", "pick up where we left off"); for an inventory or "lay of the land"; whether something was already done or exists; or whether a summary or status doc is still true.
---

# sieve

`sieve` is a local command-line index of the user's working documents. It ranks sections by keyword (BM25,
stemmed), fuses several wordings of one question, and tags every result with its **lineage**: whether it sits
next to data or mostly cites other documents, how many citation steps it is from data, who cites it, and whether
another document calls it superseded. No model, no network. Run `sieve doctor` if anything seems off.

It works **alongside** your own grep and reading, not instead of them. What it adds is rigor agents tend to skip
(did I read what matched? is this doc still true on disk? is there something newer?), each check taking a few
seconds. Use the checks when the situation below calls for them, not on every question: every pointer you follow
costs reading time.

## Before the first search

Do these three things before you read any file or answer, even when you think you know where the answer is.

**1. List the question's parts and facets.** A question often asks several things at once ("what's done, what's
running, what's next"), and a single word in it can cover several levels ("markers" can mean words,
constructions, scenes and whole-story shape; "datasets" can mean obtained, identified-but-not-obtained,
processed, registered). Write the parts and facets down. The most common miss is an answer that covers one facet
well and silently drops the rest. A facet nobody wrote a wording for can't be found, however good the ranking.

**2. Pick the starting mode.**

| The question | Start with | The answer must include |
|---|---|---|
| **Lookup**: "where is / did we / what did we decide" | `find`, 3–6 wordings | `path:line`; a miss stated as a miss, with what wasn't searched |
| **Status**: "where are we on X", "pick up where we left off" | `find` on the topic, then the same wordings with `--recent` | the date of the last activity **on the topic's own folder** and what it was (see below); "nothing since <date>" when nothing is newer |
| **Before starting work**: "has this been done", planning | `find` with words for the work and for its result | the prior work found, or a stated miss |
| **Survey**: "what do we know", "lay of the land", inventory, "pull together everything on X" | `find` once per facet (or one call with a wording per facet), then a **wide cast** (below), `lineage` on hubs, then read | which threads were read and which weren't |
| **Audit**: "is X still true", "is this doc current" | `sieve stale` and `sieve lineage` on the document(s) | each claim set against what the disk and newer documents show |
| **Usage or lineage**: "who else used / built on X", "what came before this", "what grew out of it" | `find`, then `scribe related` if the user has scribe (see "Related work in other projects"); without it, `sieve lineage` on the hits | the other projects found, each with the document that shows how it links, or a stated miss |

**Dating a topic.** The newest document that *mentions* a topic is not the last activity *on* it: a plan can be
quoted in a later survey while the plan's own folder hasn't changed in weeks. Date the topic by its own folder:
`find` prints "folder last active <date>" per hit, and `sieve stale FILE` prints the folder's last change and the
newer documents in it.

Questions blend: an inventory is often an audit too. Start with the mode for the main ask; the next section says
when to go further.

**3. Write the wordings: at least one per facet, 3–6 in all** (see "Writing wordings").

## After the first `find`: go further when it shows

`find` ends with **"Next steps for this result"**: the commands this result suggests. Run the ones that touch a
document you will rely on; skip the rest. The table says why.

| `find` shows | Then |
|---|---|
| a hub (`hub: newest citer …`, cited by 8 or more) among the top hits | `sieve lineage HUB`: who quotes it, and is it older than its citers? An error in a hub spreads. |
| `⚑ its folder changed N d after it` on a hit you'll rely on | `sieve stale FILE`: newer documents in its folder and elsewhere on its topic, and its claims beside the disk |
| a status or count claim ("0 acquired", "28 books", "not started") | `sieve stale FILE` puts the claim beside the folders it cites (file counts, last change) and newer documents; check before passing it on |
| a claim that a decision or ruling is still owed / open | find the newest handoff, rulings or decisions file for that work and check it there first: rulings are often recorded after the plan that asked for them |
| ⚑ status flags on a top hit | read the flagged line; look for the newer document |
| `⚑ cites N paths missing now` (from `lineage` or `stale`) | the cited file or folder is gone from where the document says, so a claim resting on it is unchecked. `moved to? X` is a guess: open X before you rely on it. No such line doesn't mean every reference was checked: bare relative paths aren't |
| a **RECORDED** block above the results | `scribe brief "wording"` (the block names the call) before reading summaries: see "Recorded claims" below |
| `recorded: F-117 ✓` (or `⚑ rule`) on a result | records cite this document; ⚑ means one of their checks fired (often: the cited lines changed since). `scribe related ID` for one record |
| the newest of the top 30 (header) is newer than what you were going to cite | open it: it may supersede your top hit |
| nothing recent on a status question | that is the answer: report the last activity date |
| only data files (JSON, YAML) | reword toward the prose such a write-up would use |
| hits span unrelated sibling project/task folders on a generic request ("the download folder", "these files") | verify folder scope before reading deeply — compare candidate folders via `ls`/filenames or `sieve wide` and re-run with `--in FOLDER` once the right folder is confirmed |
| a facet with no hits | reword that facet 2–3 more ways before calling it absent |

## Wide cast: surveys and many-faceted questions

Your wordings only reach the facets you thought of. A wide cast looks one level wider using `scribe map`'s
clean unit map and cross-project citation graph (falling back to folder threads when `map.json` isn't built):

- **Default (2 steps, W2a):** step 1 reads a compact one-line-per-unit map and picks up to 12 units + grouped
  probes; `sieve` expands those units with top-6 damped-PPR graph neighbors; step 2 reads the tagged shelf
  (with lineage/staleness/record tags and `›` extracts) and picks documents. Measured on 15 surveys (83 known
  opens): `W2a` beat 3-step `wide` on recall (`58/83` vs `55/83`) with 1 fewer subagent, 16% fewer tokens, and
  `+11.6 pp` higher precision (`60.4%` vs `48.8%`).
- **`--fast` (0 subagents):** deterministic `base30` + graph PPR neighbor docs + matching scribe record cites
  + top semantic docs inside matched/PPR units when the local semantic sidecar is enabled (`50/83` GT, `87`
  blind-judged useful docs beyond 30, zero LLM calls).
- **`--deep` (3 steps):** adds the optional 3rd bridge-wordings pass over best passages.

1. After your first `find`: `sieve wide "the user's question, verbatim" -w "wording 1" "wording 2" ...`
   (or add `--fast` for zero-subagent expansion, or `--deep` for the 3-step bridge pass).
2. For 2-step / 3-step runs, launch ONE subagent on a fast mid-tier model (e.g. `flash` or `Gemini Helium
   (Medium)`; avoid ultra-small `flash_lite` on the shelf step — Claude `haiku` vs `sonnet` was not separately
   benchmarked here) with: `Read RUN/brief-N-....md and follow it exactly.` Wait for it to finish.
3. `sieve wide --next RUN`. Repeat steps 2–3 until it prints the result (2 subagents by default; 3 with `--deep`).
4. Treat the result like `find` output: open what bears on the question, check dates. Run the `sieve gaps`
   line it prints before answering.

Don't read the map or the packets yourself; they are large and meant for the subagents. If a subagent didn't
write its picks, `--next` says so: relaunch it once. If you can't launch subagents, use `sieve wide --fast`.
A document the answer missed after a wide cast is logged like any other miss (below): `sieve miss` attaches
the run.

## Optional local semantic layer & past routes

- **Semantic hybrid (decoupled, optional):** `sieve find` stays pure-stdlib lexical BM25 by default unless the
  optional local sidecar is set up (`sieve semantic setup` installs `model2vec` + `minishlab/potion-retrieval-32M`
  in a sidecar venv, ~12 MB fp16 doc vectors, CPU-only, ~9 s full build, <1 ms/query). Toggle with
  `sieve semantic on|off`, inspect with `sieve semantic status`, or bypass once with `--no-semantic`.
- **`PAST ROUTES` block:** when enough past finds exist in `routes.jsonl`, `sieve find` shows up to 5 docs
  opened after similar past finds in a separate block (never merged into BM25 ranking). Disable with
  `"routes_show": false` in config.

## Hard rules (all modes)

- **Read the whole output.** Never pipe `sieve` (or a long `grep`) through `head`, `tail` or `grep`: that drops
  the lineage tags, status flags and the "next best by area" list, and has cut off the one line that held the
  answer. Use `-n` to get fewer results, `--in` to narrow.
- **A memory note or summary is a pointer, not the evidence.** One-line notes and status tables lag behind the
  work. Open the document they point to, and the newest document in that folder, before you quote them.
- **Retrieve, never produce.** Find what exists and report it. Do not run scripts, experiments, builds, tests or
  models, and do not compute new numbers from raw data. Reading a file, grepping, selecting one field from a
  JSON file, or listing a folder (file count, newest date) is retrieval; averaging, or re-deriving a value from
  the contents of data files, is computation.
- **A top-ranked summary is not the evidence.** Notes and syntheses rank well because they mention everything.
  Before relying on a claim, follow `sieve lineage` down to the document nearest the data, and cite that.
- **Cite `path:line` for every claim** you pass on, and say how far it was checked (labels below).
- **A miss is not absence.** sieve does not search source code (`.py`, `.js`, `.ts`, `.java`, …), legacy binary Office (`.doc`, `.xls`, `.ppt`), images, files inside dataset folders (many files of one type), files over 2 MB, Office/PDF files (unless `office_pdf` is enabled), past chat transcripts, or folders outside its roots. When a request involves scripts/codebases, legacy Office, images, or `Unindexed files matching query terms`, switch immediately to `Glob`/`Grep` or inspect the folder directly instead of looping on `sieve find`.
- **Answers that exist only in a past chat.** If the user remembers deciding or listing something and no document
  holds it, search past Claude Code and Antigravity transcripts with `sieve chats` (`list`, `search`, `show`) instead
  of raw-reading JSONL files. `sieve chats` strips tool-result noise, flags next-turn user pushbacks, and redacts
  pasted secrets before output. Cite `harness <short-session>:L<line>` and never copy raw transcripts elsewhere.
- **⚑ status flags are pointers, not verdicts.** "superseded" beside a link often is about something else on
  that line. Read the line.
- **Delegating a sweep:** tell each subagent to load this skill, and give it the question's facets and your
  wordings. Don't hand it a typed list of starting points.

## Writing wordings (the biggest lever)

Matching is by word, so a document that never uses your words won't be found. Give **3–6 lexical probes** in one
call, **at least one per facet** from step 1; results are fused so documents several probes agree on rise.

Prefer **grep-style grouped probes** (`(syn1|syn2*) (facet1|facet2*)`): spaces between groups mean `AND`, `|`
inside a group means `OR`, `*` matches a prefix stem, and `"..."` matches an exact phrase. Keep each probe to
**2 concept slots** (3 max) so it stays sharp without going empty (a grouped probe that hits 0 falls back to
flat `OR` automatically):

- `"(cache|redis|ttl) (evict*|invalida*|stale)"`
- `"(runbook|playbook|sop|guide) (deploy*|release|rollback)"`
- `"(latency|p99|slow*) (\"cold start\"|timeout|pool)"`

Rules:
1. **Expand surface forms, not question phrasing.** Put synonyms, acronyms, code/ID shapes, file types,
   settings, error names, and compound variants (`"rate limit"|rate-limit|ratelimit|throttl*`) inside `|`.
2. **Skip stopwords and conversational filler.** Do not paste the user's question verbatim unless they are
   quoting a literal phrase, and avoid generic meta-words (`result`, `plan`, `status`, `things`) unless that
   exact artifact is what you want.
3. **Never write unanchored flat synonym bags.** A flat wording with only synonyms and no topic anchor sprays
   across the whole index; pair topic variants with facet variants in a grouped probe.
4. **Plain flat wordings still work** (unquoted English stopwords are stripped automatically) when a single
   concept or exact phrase is enough.

## Quick lookup

```
sieve find "(topic|syn*) (facet|term*)" "(other|syn*) (metric|doc*)" [-n 15] [--in PATH_PART] [--since YYYY-MM-DD] [--recent] [--snippets]
# find returns a compact file-level catalog (census:, dates=, matches span, nuance-sections:) by default; --snippets adds inline excerpts
sieve show FILE LINE        # the section a hit points at (or `sieve show FILE '#N'`, section N)
sieve tree FILE             # outline: section numbers, lines, titles
sieve lineage FILE          # what it cites, what cites it, data beside it, path to data, status words, cited paths missing now
sieve stale FILE            # its claims beside the disk; newer docs in its folder and elsewhere; newer citers; cited paths missing now
sieve gaps "w1" "w2" ... --transcript auto   # what matched but you never read; summaries missing its numbers
scribe brief "topic words"           # what the records say: summary sentences, open items, live status, what isn't recorded yet
scribe related ID | FILE | "w1" "w2" [--from UNIT]   # one graph: records, documents and projects linked to the start
```

## Recorded claims (the RECORDED block)

If the user runs scribe (a separate record keeper), some work is kept as **records**: findings, rulings, flags and
chains, each pinned to the exact lines it cites, re-checked whenever those lines change. When records match the question, `find` prints a RECORDED block
before the results: the page that summarises them, then the records, each with its live state (`✓` checks clean;
`⚑ rule` a check fired) and its first cite.

- **On a status, survey or "what do we know" question, run `scribe brief "wording"` next.** It gives the page's
  summary sentences with the records each rests on, the open rulings and flags, and a list headed **Not recorded
  yet**: write-ups in those projects that no record cites, or that changed after their cites were read. That list
  is where the records stop: read those documents with sieve as usual.
- **Records are claims, not evidence.** A `✓` record is a good map, and its cites are the evidence. For anything you
  pass on, open the cited `path:lines`. A `⚑` record may be stale: read its cited lines before relying on it.
  A `⚑ early cite (L… of …L) — later nuance: …` warning beside a cite means the record pins early lines of a long
  document containing later reversal/exception/amendment sections: open those too.
- **Below record grain, go to the documents**: a table row, a procedure, a config value, a number a record doesn't
  state, or work in projects the records don't cover.
- No block means no record matched the wordings. It is not a miss: search as usual.

## Related work in other projects

`scribe related` lists documents in **other** projects linked to a starting point: who used, cited or built
on it, and what it built on. (It was `sieve carto related`; the map moved into scribe, which joins it with records.) It finds what words can't (the answer shares no words with the search) and is an
addition to `find`, never a replacement. Each row shows the linked unit, the document to open (with its own title)
and the quoted lines where the link is made.

| The question | Run |
|---|---|
| names the thing: "who else used X", "what uses X" | `scribe related "X" "other wording" --from X --users` |
| "what did X build on", "what came before X" | `scribe related "X" … --from X --sources` |
| "what grew out of X" (lineage, both ways) | `scribe related "X" … --from X` (both directions; `→` X cites it, `←` it cites X) |
| no clear starting unit | `scribe related "wording" "wording"` (starts from find's top 15) |
| a record or a file: "what rests on F-117", "who cites this report" | `scribe related F-117` / `scribe related PATH`: what it rests on, what rests on it, other records on the same files, documents elsewhere linking to them |

Wordings come before `--from`. `X` is a unit: a path, or a unique part of one (`scribe map units` lists them). The wordings then only choose
each row's document. **Read the rows, then open only those whose quoted link fits the question**: measured, about
1 row in 5 is useful, and choosing by the quoted lines opens about 4 of 15 rows and gets about three quarters of
the useful ones. Rows whose link is only a path, a log line or a dependency pin are usually not worth opening.
On a plain topic question skip it: `find` alone usually suffices. It reads the map built by
`scribe map build`; its first line says how old the map is, and `⚑ stale` means links made since are missing
from it (rerun `scribe map build` when that matters). Rows also list the records citing into each project.

Each result carries a tag such as `near-data · data: 2 cited, 51 beside · cited by 4`:
- `near-data`: cites data files or sits in a folder holding them. A place to verify, not proof of correctness.
- `synthesis`: mostly cites other documents (summaries, registries, indexes, but also long run logs).
  Follow its citations down, and judge from the content whether it is a summary or a record.
- `note`: neither; check `hops to data` and follow the path `sieve lineage` prints.
The "next best, by area" list at the end shows other places the topic lives: re-query those with `--in`.
Check dates: old and new findings rank side by side.

## Check labels

Say how far each claim you pass on was checked:

- `verified-in-data`: the value was found as stated in a data or output file (path and key/line given).
- `matches-record`: another document closer to the data states the same thing. A `✓` scribe record counts here
  (give its id and its cited `path:lines`); once you open those lines, label by what you found.
- `source-only`: only the document itself says it; nothing underneath was found.
- `contradicted`: a record says something different (both quoted).
- `needs-computation`: the value could only be confirmed by computing from raw data, which this skill doesn't do.
- `unchecked`: passed on as the document states it, not checked.

## When an answer missed something: log it

When the user names a document your answer should have used, or you find one yourself after answering, log it
at once, before going on:

```
sieve miss "the user's question, verbatim" --doc PATH[:LINE] --why "what it held that the answer needed"
```

It takes a second. sieve adds this session's finds and wide casts, whether the document was shown, and where
`find` ranks it now, so you only give what it can't know. Add `--cause` when it's clear (`narrow-search`,
`stale-doc`, `summary-not-source`, `output-cut`, `no-recency`, `out-of-scope`, `shown-not-read`, `other`).
Logged misses are the test cases every later change to sieve is measured on; an unlogged miss is lost.

## When a record, summary or document looks wrong: file a clue

When something you read disagrees with its source, file a **clue** at once, before going on. That covers a scribe
record or page sentence that says more or less than its cited lines, a number that differs from the data, a status
a newer document overtakes, a document claim the disk contradicts, or a map link that's wrong. Also file one when
the user pushes back on a claim. Don't fix it yourself, and don't edit the record or the document. The clue joins a
**case**, which is triaged by code first and by models only as far as needed.

```
scribe clue F-117 --class overstated --quote "the exact words you doubt" \
    -e ~/path/REPORT.md:40-44#refutes --settle-by "the check that would settle it" --doing "what you were doing"
```

- **Target:** a record id, one summary sentence (`CH-101#stands.3`), a document range (`PATH:A-B`) or a map unit
  (`unit:PATH`).
- **Class:** `numeric cite stale superseded contradiction overstated understated omission misattribution
  structure gap other`.
- **Evidence:** `-e PATH:A-B#role` (role `refutes supports newer context`). scribe quotes the lines itself.
- **`--settle-by`** is the most useful field: say what would prove you wrong.
- **A number:** add `--data FILE#key --propose set:FIELD=VALUE` and code settles it.
- **Never propose new wording** for a sentence. Give the class and the evidence; a writer rewrites from the sources.
- It takes seconds and changes nothing. In find's RECORDED block and in `scribe brief`, `⚠ case-N` means a case is
  already open on that record. Read it (`scribe case show case-N`) before relying on the record, and add your
  evidence to it with another clue rather than arguing in your answer.

## Before you answer

1. **Run the coverage check when it pays**, with every wording you used (all `find` calls together):
   ```
   sieve gaps "w1" "w2" ... --transcript auto
   ```
   Run it for surveys and multi-part questions; when you cut, piped or skimmed output, or read only part of a long
   document; and when your answer rests on a summary or memory note. Skip it for a single fact you have already
   read in its source. It reads what your tool calls returned this session and lists, in a few seconds:
   matching sections you never read, documents you opened but mostly skipped, and sections whose numbers no
   summary carries or that a summary states differently. Open only the unread sections that bear on the question.
   `auto` reads the transcript (yours, in a subagent too) that records this very call. When it prints
   `transcript not confirmed`, or without a transcript (another tool), pass what you read with `--seen PATH` or
   `PATH:A-B`. Give the wordings literally, not through shell variables, so the call can be confirmed.
2. **A pointer can lead to an older document.** Before quoting a count or status from a document a check pointed
   you to, compare its date with what you already have; keep the newer source.
3. **Check the answer against step 1:** every part of the question answered, every facet searched or stated as
   not found. For a status question, the last activity date on the topic's own folder is in the answer.
4. **Lead with the direct answer** (the definition, the count, the date, the decision), then the depth. Extra
   reading should add to the plain answer, not crowd it out.
5. **Claims you pass on from a summary or status doc** (counts, "done", "owed"): checked with `sieve stale` or
   against the newest handoff when `find` flagged the doc or the claim matters, otherwise labelled unchecked.
