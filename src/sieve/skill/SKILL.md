---
name: sieve
description: Search, rank and trace the user's own working documents (notes, specs, reports, handoffs, logs of decisions; markdown, HTML, YAML, TOML, JSON, text) with the local `sieve` command, and run the sieve pipeline that reads findings from the bottom up and spot-checks summaries against the records under them. Load it BEFORE the first search or file read whenever the user asks what is known, recorded or decided about something; where things stand on a project ("where are we on X", "pick up where we left off"); for an inventory or "lay of the land"; whether something was already done or exists; or whether a summary or status doc is still true.
---

# sieve

`sieve` is a local command-line index of the user's working documents. It ranks sections by keyword (BM25,
stemmed), fuses several wordings of one question, and tags every result with its **lineage**: whether it sits
next to data or mostly cites other documents, how many citation steps it is from data, who cites it, and whether
another document calls it superseded. No model, no network. Run `sieve doctor` if anything seems off.

It works **alongside** your own grep and reading, not instead of them. What it adds is rigor agents tend to skip
(did I read what matched? is this doc still true on disk? is there something newer?), each check taking a few
seconds. Use the checks when the situation below calls for them, not on every question: every pointer you follow
costs reading time. The expensive part, the full sieve, is opt-in.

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
| **Survey**: "what do we know", "lay of the land", inventory | `find` once per facet (or one call with a wording per facet), `lineage` on hubs, then read | which threads were read and which weren't; offer the full sieve (below), don't start it |
| **Audit**: "is X still true", "is this doc current" | `sieve stale` and `sieve lineage` on the document(s) | each claim set against what the disk and newer documents show |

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
| the newest of the top 30 (header) is newer than what you were going to cite | open it: it may supersede your top hit |
| nothing recent on a status question | that is the answer: report the last activity date |
| only data files (JSON, YAML) | reword toward the prose such a write-up would use |
| a facet with no hits | reword that facet 2–3 more ways before calling it absent |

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
- **A miss is not absence.** sieve does not search code, files inside dataset folders (many files of one type),
  files over 2 MB, Office/PDF files, past chat transcripts, or folders outside its roots. Say which of these
  could hold the answer, and grep them when it matters.
- **Answers that exist only in a past chat.** If the user remembers deciding or listing something and no document
  holds it, it may be in a chat transcript. Claude Code keeps them as `~/.claude/projects/<working folder, with
  each / and other non-alphanumeric character turned into ->/*.jsonl`. Grep them for the distinctive words
  (`grep -l` first, then read the matching lines). Transcripts can hold pasted secrets: quote only what answers
  the question, never tokens, keys or passwords, and never copy a transcript elsewhere.
- **⚑ status flags are pointers, not verdicts.** "superseded" beside a link often is about something else on
  that line. Read the line.
- **Delegating a sweep:** give each subagent a `cast` file and its thread numbers, or tell it to load this skill.
  Don't hand it a typed list of starting points.

## Writing wordings (the biggest lever)

Matching is by word, so a document that never uses your words won't be found. Give **3–6 wordings** in one call,
**at least one per facet** from step 1; results are fused so documents several wordings agree on rise. Measured
on one collection: adding five rewordings moved 18 of 48 targets into the top 15 and none out; most of the gain
comes from rewording into the **documents' own vocabulary**. Write:
1. the question in the technical terms such notes would use;
2. synonyms and narrower terms for each key concept;
3. the words a write-up of the answer would contain ("result", "decided", "gotcha", the measured quantity);
4. a concrete guess at the thing itself: a tool, file type, metric, setting or error name;
5. one broader wording.
Keep the user's own wording as one of them; it's the sharpest when they remember the exact words. Several
wordings that all describe the same facet are one wording, as far as breadth goes.

## Quick lookup

```
sieve find "user's words" "technical wording" "write-up wording" "concrete guess" [-n 15] [--in PATH_PART] [--since YYYY-MM-DD] [--recent]
sieve show FILE LINE        # the section a hit points at (or `sieve show FILE '#N'`, section N)
sieve tree FILE             # outline: section numbers, lines, titles
sieve lineage FILE          # what it cites, what cites it, data beside it, path to data, status words
sieve stale FILE            # its claims beside the disk; newer docs in its folder and elsewhere; newer citers
sieve gaps "w1" "w2" ... --transcript auto   # what matched but you never read; summaries missing its numbers
```

Each result carries a tag such as `near-data · data: 2 cited, 51 beside · cited by 4`:
- `near-data`: cites data files or sits in a folder holding them. A place to verify, not proof of correctness.
- `synthesis`: mostly cites other documents (summaries, registries, indexes, but also long run logs).
  Follow its citations down, and judge from the content whether it is a summary or a record.
- `note`: neither; check `hops to data` and follow the path `sieve lineage` prints.
The "next best, by area" list at the end shows other places the topic lives: re-query those with `--in`.
Check dates: old and new findings rank side by side.

## Full sieve (opt-in)

**Run it only when the user asks for it**, or when they agree after you offer it with its cost: it starts 6–10
subagents, takes several minutes or more, and costs many times a `find`-based answer. Wide hits are not a reason on
their own: in a collection built around one theme, nearly every survey spreads over many threads. For surveys, the
default is `find` per facet, `lineage` on hubs, reading, and `gaps` before answering; then offer the full sieve
("I can run the full sieve for a ranked, spot-checked report; it takes several minutes and many subagents").

It keeps the main conversation small: stages 1–2 write files, stages 3–5 run in subagents, and you read only their
short replies and the final report. Subagents must finish within your turn: don't start them in the background and
end the turn waiting for them. If you cannot start subagents, run stages 3–5 yourself with a smaller `-n`.

**Set up.** `sieve run-dir "short slug"` creates the folder for this run and prints its path (call it RUN).
It uses the reports folder, or `./.sieve/runs/` in the current folder when the reports folder can't be written
(sandboxed sessions). Everything for this run goes in RUN; tell the user where it is.

**Stages 1–2: cast and map.** Write 5–8 wordings that together cover the question's facets, then:
```
sieve cast "w1" "w2" ... --out RUN/cast.json -n 60
```
Read only the printed thread summary, not the JSON. Each thread is one unit of work (an experiment folder, a
spec folder). Merge threads with one or two documents into a few "misc" groups. Assign at most 6 groups.

**Stage 3: read from the bottom up.** Start one subagent per group, in parallel. Give each: the user's question,
the path to `cast.json`, its thread numbers, the output path `RUN/cards-<n>.json`, and the full text of
[references/reader.md](references/reader.md). Each reply is a few lines; the cards stay on disk, with a record of what each reader read, skimmed and
didn't open.

**Stage 4: spot-check.** From the readers' replies, pick the claims the answer will rest on (usually 4–10) plus
**3 picked at random** from the rest of the cards (the random ones estimate how far to trust the unchecked
remainder). Start one or two subagents with the card ids, the cards paths, output `RUN/checks-<n>.json`, and
the full text of [references/checker.md](references/checker.md).

**Stage 5: report.** Start one subagent with the question, RUN, and the full text of
[references/report.md](references/report.md); it reads the cards and checks and writes `RUN/REPORT.md`. Read
the report yourself; if a claim in it lacks a citation or label, send it back. Check that the report has a "Not in any summary" section and that its coverage comes from the readers'
records. Then give the user a short answer in chat (the top findings with labels, anything dropped from
summaries, anything contradicted) and the report's path. Don't paste the whole report.

**Check labels** (used by readers, checkers and the report):
- `verified-in-data`: the value was found as stated in a data or output file (path and key/line given).
- `matches-record`: another document closer to the data states the same thing.
- `source-only`: only the document itself says it; nothing underneath was found.
- `contradicted`: a record says something different (both quoted).
- `needs-computation`: the value could only be confirmed by computing from raw data, which the sieve doesn't do.
- `unchecked`: not looked at in stage 4.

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
   Without a transcript (another tool, or a subagent), pass what you read with `--seen PATH` or `PATH:A-B`.
2. **A pointer can lead to an older document.** Before quoting a count or status from a document a check pointed
   you to, compare its date with what you already have; keep the newer source.
3. **Check the answer against step 1:** every part of the question answered, every facet searched or stated as
   not found. For a status question, the last activity date on the topic's own folder is in the answer.
4. **Lead with the direct answer** (the definition, the count, the date, the decision), then the depth. Extra
   reading should add to the plain answer, not crowd it out.
5. **Claims you pass on from a summary or status doc** (counts, "done", "owed"): checked with `sieve stale` or
   against the newest handoff when `find` flagged the doc or the claim matters, otherwise labelled unchecked.
