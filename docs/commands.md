# Commands

[← README](../README.md) · Every command and flag. [The skill](../src/sieve/skill/SKILL.md) says which to run when.

```
sieve find "wording" ["another wording" ...]   ranked documents, best sections, lineage tag per document,
     -n 15  --in PATH_PART  --since YYYY-MM-DD  --recent  --all-terms
                          the newest of the top 30, a ⚑ when a document's folder changed after it, the
                          next steps this result calls for (lineage on hubs, stale on moved-on docs, gaps),
                          and the next best results grouped by area. --recent: the 50 most relevant, newest first
sieve lineage FILE        what it cites (docs, data, code, folders), what cites it, data beside it,
                          citation path to data, status words, and paths it cites that are missing now
sieve stale FILE          is it still true on disk? its count and status claims beside the folders it cites,
                          newer documents in its folder and elsewhere on its topic, newer documents citing it,
                          and paths it cites that are missing now
sieve gaps "w1" "w2" ... --transcript auto
     -n 25  --pool 60  --seen PATH[:A-B] ...  --in PATH_PART  --since YYYY-MM-DD  --data  --json FILE
                          matching sections the agent never read (from what its tool calls returned),
                          documents it opened but mostly skipped, and sections whose numbers no summary
                          carries or carries differently. `auto` = the session's or subagent's transcript
                          that records this very call as running; if none does, nothing counts as read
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
                          linked to where find's answers sit (cartographer.md)
sieve show FILE LINE|#N   the section holding that line, or section N
sieve tree FILE           outline with section numbers, lines and word counts
sieve usage [--days 14]   what the local usage log shows: calls, wordings per find, follow-ups per session
sieve routes learn [--full] [--hook] | stats | eval [--json FILE] | misses [--days 14]
                          what each find led to, learned from Claude Code transcripts (routes.md)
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

**Paths missing now** (`lineage`, `stale`): `⚑ cites N paths missing now`, one line each, counts only references
that name one place: a markdown link, an absolute or `~` path, or a `./` / `../` path to a file. Bare relative paths
(`src/app/main.ts`) are often written from a repo root or another project; sieve keeps them as unresolved but never
reports them missing and never counts them as checked. `→ moved to? X (unconfirmed guess)` names an indexed file of
the same name elsewhere (unique in the index, or sharing the last two path parts); it is a guess, often a file that
was cited from another base rather than moved. A path on another machine (a remote host's `~/…`) also shows as
missing. Prose documents only (`.md`, `.rst`, `.org`); `missing_refs_skip` in the config silences folders that quote
other documents. The first refresh after upgrading reads every prose document once (about 20 s on 16k documents).
