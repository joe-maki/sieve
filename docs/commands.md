# Commands

[← README](../README.md) · Every command and flag. [The skill](../src/sieve/skill/SKILL.md) says which to run when.

```
sieve find "(topic|syn*) (facet|term*)" ["another probe" ...]   ranked documents, best sections, lineage tag per document,
     -n 15  --in PATH_PART  --since YYYY-MM-DD  --recent  --all-terms  --no-semantic
                          grouped probes: space = AND between groups, | = OR within a group, * = prefix stem,
                          "..." = exact phrase (falls back to flat OR on 0 hits). Plain wordings strip unquoted
                          stopwords; data files are downweighted unless a wording names a data extension,
                          snake_case field, or dotted key. Output includes newest of top 30, ⚑ folder-changed
                          flags, frontmatter status/review-overdue and PDF visual badges, `LINKED UNITS` (from
                          scribe's map.json), `PAST ROUTES` (from routes.jsonl), unindexed file hints
                          (`skipped_hints`), next steps (lineage on hubs, stale on moved-on docs, gaps), and
                          next best by area. --recent: the 50 most relevant, newest first. --no-semantic skips
                          the optional local semantic sidecar
sieve lineage FILE        what it cites (docs, data, code, folders), what cites it, data beside it,
                          citation path to data, status words, and paths it cites that are missing now
sieve stale FILE          is it still true on disk? its count and status claims beside the folders it cites,
                          frontmatter status / review-overdue and PDF visual badges, newer documents in its folder
                          and elsewhere on its topic, newer documents citing it, and paths it cites missing now
sieve gaps "w1" "w2" ... --transcript auto
     -n 25  --pool 60  --seen PATH[:A-B] ...  --in PATH_PART  --since YYYY-MM-DD  --data  --json FILE
                          matching sections the agent never read (from what its tool calls returned),
                          documents it opened but mostly skipped, and sections whose numbers no summary
                          carries or carries differently. `auto` checks Claude Code and Antigravity transcripts
                          (including MCP calls) for the one recording this very call as running; if none does,
                          nothing counts as read
sieve wide "QUESTION" -w "w1" "w2" ... [--fast | --deep]   then   sieve wide --next RUN   (after each subagent)
                          one level wider for surveys: defaults to 2 steps (scribe map + graph PPR → shelf of
                          documents in picked threads), each choice made by a cheap subagent. --deep adds the
                          optional 3rd bridge-wordings step; --fast runs with 0 subagents (graph PPR + matching
                          scribe records + semantic units when the sidecar is active)
sieve miss "QUESTION" --doc PATH[:LINE] [--doc ...] [--why TEXT] [--cause CAUSE] [--session ID]
sieve miss --list [--days N]
                          log a document an answer missed; sieve adds the session's finds and wide runs,
                          whether the document was shown, and where find ranks it now
sieve carto ...           moved to scribe (2026-12-14): `scribe map ...` and `scribe related ...`, where the
                          project map is joined with scribe's records. `find` shows those records itself
                          (a RECORDED block and hit tags; records.md)
sieve show FILE LINE|#N   the section holding that line, or section N (also reads .docx, .xlsx, .pptx, .pdf)
sieve tree FILE           outline with section numbers, lines and word counts (also reads .docx, .xlsx, .pptx, .pdf)
sieve usage [--days 14]   what the local usage log shows: calls, wordings per find, follow-ups per session
sieve routes learn [--full] [--hook] | stats | eval [--json FILE] | misses [--days 14]
                          what each find led to, learned from Claude Code and Antigravity transcripts (routes.md)
sieve init FOLDER ... [--force] [--no-build]    write a config for these folders and build the index
sieve add-root FOLDER     index one more folder
sieve discover [run|list|status|baseline|ignore|unignore] [PATH ...] [--dry-run] [--apply] [--recheck] [--why T] [--json]
                          optional rule-based auto-discovery of new projects under configured directories
sieve build [--full]      update the index (and semantic sidecar if enabled; find also refreshes as it runs)
sieve semantic setup|build|status|on|off [--model ID] [--venv DIR] [--full]
                          optional local semantic sidecar (`potion-retrieval-32M` via `model2vec`, CPU-only)
sieve visual setup|build|status|on|off [--model ID] [--escalate-model ID] [--no-escalate] [--venv DIR] [--full] [--limit N] [--file SUBSTR]
                          optional two-speed local PDF visual extraction sidecar (derived text marked unverified)
sieve scan [PATHS...] [--terms-file FILE] [--term T] [--pattern RE] [--allow W] [--staged]
                          scan paths or staged git diff for caller-configured `sensitive_terms`
sieve stats               indexed documents by area
sieve doctor              check Python/FTS5, config, roots, index integrity & links, semantic sidecar, discover,
                          skill and miss backlog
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
