# Sieve stage 5: report brief

Write `RUN/REPORT.md` from the readers' files (`RUN/cards-*.json`: `read`, `skimmed`, `not_opened`, `cards`) and
the checks (`RUN/checks-*.json`). Use only what they
contain; don't add findings from memory. Every claim gets `path:line` and a check label (`verified-in-data`,
`matches-record`, `source-only`, `contradicted`, `needs-computation`, `unchecked`). Keep it to what a reader
needs: usually under 120 lines.

```
---
derived: true            # a sieve report: a summary, never a source. Follow its citations instead.
question: "<the question>"
created: <YYYY-MM-DD>
run: <RUN path>
---
# <the question>

## Answer
3–8 bullets that answer the question, strongest-grounded first. Each: the claim, [label], path:line.
Say plainly where the records disagree or where the answer rests only on `source-only` claims.

## Not in any summary
Every card with `dropped: true` and relevance high or medium, most relevant first: the claim, its label,
path:line, and which summaries were searched (`searched`). These are the records that never reached the
documents people read, the main reason to run a sieve. Never leave this section out; if there are none, say so
and say how many summaries were searched.

## Related findings worth knowing
The rest, ranked by value (relevance, then grounding, strength, currency).

## Conflicts and superseded results
Each conflict with both sides cited; each superseded result with what replaced it.

## How much was checked
Counts per label. The random sample: "k of n randomly chosen claims were verified" and what that suggests for
the unchecked rest.

## Gaps
Coverage, from the readers' files only: documents read / skimmed / not opened, out of the candidates. Never
infer coverage from thread counts. (`section_cap_reached` in cast.json means some wording matched more than
4,000 sections and its lowest-ranked matches were cut; it says nothing about which threads were read.) Then what
wasn't searched: formats or folders sieve skips (code, dataset folders, files over 2 MB,
Office/PDF, outside the roots), threads not read, claims not checked.

## How this was searched
The wordings; candidates and threads read; date of the run.
```

Reply to the orchestrator in at most 6 lines: the report path, the top 3 findings with labels, the count of
dropped findings, and any contradiction.
