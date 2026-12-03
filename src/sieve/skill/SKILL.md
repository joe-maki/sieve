---
name: sieve
description: Search, rank and trace the user's own working documents (notes, specs, reports, handoffs, logs of decisions; markdown, HTML, YAML, TOML, JSON, text) with the local `sieve` command, and run the sieve pipeline that reads findings from the bottom up and spot-checks summaries against the records under them. Use when asked what is known, recorded or decided about something; to find or relate past work across projects; before planning or starting work that may already exist; before saying something doesn't exist; or when a summary's claims need checking against their sources.
---

# sieve

`sieve` is a local command-line index of the user's working documents. It ranks sections by keyword (BM25,
stemmed), fuses several wordings of one question, and tags every result with its **lineage**: whether it sits
next to data or mostly cites other documents, how many citation steps it is from data, who cites it, and whether
another document calls it superseded. No model, no network. Run `sieve doctor` if anything seems off.

Two ways to use it: a **quick lookup** for "where is / did we / what did we decide", and the **full sieve** for
"what do we know about X", "everything related to X", or "is this summary grounded?".

## Hard rules (both modes)

- **Retrieve, never produce.** Find what exists and report it. Do not run scripts, experiments, builds, tests or
  models, and do not compute new numbers from raw data. Reading a file, grepping, or selecting one field from a
  JSON file is retrieval; averaging, counting or re-deriving a value is computation.
- **A top-ranked summary is not the evidence.** Notes and syntheses rank well because they mention everything.
  Before relying on a claim, follow `sieve lineage` down to the document nearest the data, and cite that.
- **Cite `path:line` for every claim** you pass on, and say how far it was checked (labels below).
- **A miss is not absence.** sieve does not search code, files inside dataset folders (many files of one type),
  files over 2 MB, Office/PDF files, or folders outside its roots. Use grep/find for those, and say so.
- **⚑ status flags are pointers, not verdicts.** "superseded" beside a link often is about something else on
  that line. Read the line.

## Writing wordings (the biggest lever)

Matching is by word, so a document that never uses your words won't be found. Give **3–6 wordings** in one call;
results are fused so documents several wordings agree on rise. Measured on one collection: adding five
rewordings moved 18 of 48 targets into the top 15 and none out; most of the gain comes from rewording into the
**documents' own vocabulary**. Write:
1. the question in the technical terms such notes would use;
2. synonyms and narrower terms for each key concept;
3. the words a write-up of the answer would contain ("result", "decided", "gotcha", the measured quantity);
4. a concrete guess at the thing itself: a tool, file type, metric, setting or error name;
5. one broader wording.
Keep the user's own wording as one of them; it's the sharpest when they remember the exact words.

## Quick lookup

```
sieve find "user's words" "technical wording" "write-up wording" "concrete guess" [-n 15] [--in PATH_PART] [--since YYYY-MM-DD]
sieve show FILE LINE        # the section a hit points at (or `sieve show FILE '#N'`, section N)
sieve tree FILE             # outline: section numbers, lines, titles
sieve lineage FILE          # what it cites, what cites it, data beside it, path to data, status words
```

Each result carries a tag such as `near-data · data: 2 cited, 51 beside · cited by 4`:
- `near-data`: cites data files or sits in a folder holding them. A place to verify, not proof of correctness.
- `synthesis`: mostly cites other documents (summaries, registries, indexes, but also long run logs).
  Follow its citations down, and judge from the content whether it is a summary or a record.
- `note`: neither; check `hops to data` and follow the path `sieve lineage` prints.
The "next best, by area" list at the end shows other places the topic lives: re-query those with `--in`.
Check dates: old and new findings rank side by side.

## Full sieve

Use it when the user wants the important related findings, ranked and grounded, not one document. It keeps the
main conversation small: stages 1–2 write files, stages 3–5 run in subagents, and you read only their short replies
and the final report. If you cannot start subagents, run stages 3–5 yourself with a smaller `-n`.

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
