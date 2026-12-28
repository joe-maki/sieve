# How well does it work?

[← README](../README.md)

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

## Several wordings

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

## The checks, replayed on past misses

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

## Wide cast

7 survey questions, with 40 documents that a full answer needed, listed in hindsight:

| | documents found (of 40) | documents handed to the agent |
|---|---|---|
| `find`, top 30 | 19 | 30 |
| + map and shelf steps | 26 | ~43 |
| + bridge step (the full wide cast) | 28 | ~53 |

Adding an extract of each document's best section to the shelf lines raised the shelf step from 24–25 to 28–29
(two runs each, same number of documents); `sieve wide` has done this since 0.4.2. Each step is one subagent call on
a small model.

## Whole answers

Five real questions were re-asked in fresh sessions, and a grader who didn't know which setup wrote which answer
scored them against what a complete answer needed. The first comparison (the reworked skill against the earlier
one) split 2–2 with one tie; after a second revision, the current skill won 4–1 with no material errors, at about
40% more cost and similar time. The margins were within what re-grading the same answers changed, so this shows
the skill doesn't hurt, not that it clearly helps. Both setups had sieve's search, so these comparisons say nothing
about sieve against no sieve.

## What didn't help

- **Embeddings.** A dense index found fewer answer documents than keyword search (16 vs 20 of 48 in the top 30)
  and none that keyword search missed; its top results filled with JSON data files. Embeddings help when the words
  differ, but the misses here came from parts of a question nobody searched for, which no ranking can find. *(Update:
  `sieve` now offers an opt-in, decoupled prose-only local sidecar — `minishlab/potion-retrieval-32M` via `model2vec`,
  fused with `alpha = 0.35`, `sieve semantic setup` — which avoids JSON flooding while leaving core `sieve`
  pure-stdlib lexical BM25.)*
- **A checklist of ways to read the question** before searching found nothing extra, and nearly doubled the
  documents handed over.
- **Reusing past searches** (showing documents that earlier, similar searches led to) caught 0 of 48 targets in an
  offline test. `sieve` records them (see [routes.md](routes.md)) and can now surface them in a separate
  `PAST ROUTES` block (never merged into BM25 ranking; toggle via `routes_show`).

## Related work in other projects (`sieve carto related`, now `scribe related`)

Measured on 10 real questions (5 usage or lineage, 5 topic), each pool judged blind by two or three model judges
with planted controls: `related` adds about 2.6 useful documents per question that find's top 30 never shows
(3.8 on usage and lineage questions, 1.4 on topic questions), against about 0.5 from random folders in the same
area. About 1 row in 5 is useful. It does not beat reading find's next 15 results on average; it finds different
things. Use it after find, not instead of it.

Reading the rows pays: shown the same 150 rows, a model choosing which to open picked about 4 per question and
got 75 % of the useful ones at 56 % precision with the quoted lines (Opus; Sonnet 62 % at 50 %), against 66 % at
47 % (Sonnet 59 % at 40 %) with path-only rows.

Method: 10 questions (5 usage or lineage, 5 topic). For each, find's top 15 plus three ways of adding 15 more
(find's next 15, `related`, random folders from the same area), pooled, shuffled and graded 0–3 by two or three
model judges who didn't know where a document came from, with documents the session had actually opened and random
far-off documents planted as checks (the judges passed both). `related` did not meet the bar set beforehand (beat
both find's next 15 and the random folders); what it adds is different documents, not more of the same. Starting
from a named unit (`--from X --users`) on the four questions that name a shared piece lifted the two that find had
seeded badly (4 → 11 and 1 → 6 useful of 15) and tied the other two; four cases, so a direction, not a measurement.

## Links

An agent read 60 randomly sampled resolved links in context: 57 pointed at the right file, and the three misses
came from the rule that a link must stay inside your home folder. 61% of `.md` references resolve; most of the rest
are bare names shared by several files (left unresolved on purpose), templates, or files that no longer exist.
