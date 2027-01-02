# Commands

[← README](../README.md) · [Install](install.md) · [How it works](how-it-works.md) · [Configuration](configuration.md)

Complete CLI reference for `sieve`. Run `sieve <command> --help` for live usage text.

## Search and inspection

| Command | Description |
|---|---|
| `sieve find WORDING [WORDING ...]` | Rank documents across one or more grouped probes or plain wordings. Prints the `RECORDED` block (with early-cite nuance warnings when configured), lineage tags, a compact file-level catalog (`census:`, `dates=`, `matches span`, `nuance-sections:`), recency header, `LINKED UNITS`, `PAST ROUTES`, and suggested next steps. |
| `sieve wide "QUESTION" -w W1 [W2 ...]` | Run a two-step survey search ("wide cast"): pick related units from the project map, then select documents from a ranked shelf of matching excerpts. |
| `sieve wide --next RUN` | Advance a multi-step wide cast after a subagent writes its picks. |
| `sieve show FILE LINE\|#N` | Print the section containing `LINE`, or section number `#N`. Supports `.docx`, `.xlsx`, `.pptx`, and `.pdf` when enabled. |
| `sieve tree FILE` | Print a document's section outline with section numbers, line numbers, and word counts. |

### `sieve find` flags

| Flag | Default | Description |
|---|---|---|
| `-n N` | `15` | Maximum documents to display. |
| `--in PATH_PART` | none | Filter to paths containing `PATH_PART`. |
| `--since YYYY-MM-DD` | none | Include only documents modified on or after this date. |
| `--recent` | off | Sort the top 50 matching documents newest first. |
| `--all-terms` | off | Require every term in a wording to match. |
| `--no-semantic` | off | Skip the optional local semantic sidecar for this call. |
| `--snippets` | off | Also print inline matching section snippets (or set `"find_snippets": true` in `config.json`). |

### `sieve wide` flags

| Flag | Description |
|---|---|
| `-w`, `--wording` | One or more search wordings (repeatable). |
| `--fast` | Zero-subagent expansion using graph neighbors, matching `scribe` records, and semantic embeddings when enabled. |
| `--deep` | Add an optional third step that pulls new search terms ("bridge wordings") from picked passages. |
| `--next RUN` | Resume an in-progress wide cast directory under `~/.cache/sieve/wide/`. |

### Example `sieve find` output

```text
~/projects/shop-app/runs/2026-03-02-load-test/REPORT.md  (2026-03-04, 6 section hits, wordings 1,3)
   [near-data · data: 2 cited, 14 beside · cited by 3 · ⚑ status word beside a link to it in 1 doc]
   :41  Load test > Results
      …p95 «latency» rose to 840 ms at 200 «concurrent» users; the «timeout» errors came from the pool…
```

## Lineage, freshness, and gap checks

| Command | Flags | Description |
|---|---|---|
| `sieve lineage FILE` | none | Show what `FILE` cites, what cites it, nearby data files, shortest citation path to data, status words, and missing cited paths. |
| `sieve stale FILE` | none | Compare `FILE`'s status and count claims against disk dates, newer docs in its folder, newer citers, frontmatter status, and missing cited paths. |
| `sieve gaps W1 [W2 ...]` | `--transcript PATH\|auto`, `-n 25`, `--pool 60`, `--seen PATH[:A-B]`, `--in PATH_PART`, `--since YYYY-MM-DD`, `--data`, `--json FILE` | List matching sections never read, opened documents mostly skipped, and sections whose numbers no summary carries accurately. |

With `--transcript auto`, `sieve gaps` checks Claude Code and Antigravity transcripts (including MCP calls) for the transcript recording the active call. If none matches, nothing counts as read.

**Missing cited paths:** `lineage` and `stale` report `⚑ cites N paths missing now` for Markdown links, absolute/`~` paths, and `./` or `../` paths absent from disk. Bare relative paths stay unresolved and uncounted.

`→ moved to? X (unconfirmed guess)` suggests an indexed file sharing the same name elsewhere. Silence folders that quote external docs with `missing_refs_skip` in [Configuration](configuration.md).

## Indexing and setup

| Command | Flags | Description |
|---|---|---|
| `sieve init FOLDER [...]` | `--force`, `--no-build` | Write `~/.config/sieve/config.json` and build the initial index. |
| `sieve add-root FOLDER` | none | Add another folder to `roots`. |
| `sieve build` | `--full` | Update the index (and semantic sidecar when enabled). |
| `sieve discover [ACTION] [PATH ...]` | `--dry-run`, `--apply`, `--recheck`, `--why TEXT`, `--json` | Auto-discover new folders for `sieve`'s `roots`. Actions: `run`, `list`, `status`, `baseline`, `ignore`, `unignore`. |
| `sieve stats` | none | Print indexed document counts grouped by area. |
| `sieve doctor` | none | Check Python, FTS5, config, roots, SQLite integrity, links, sidecars, discovery, skill, and miss backlog. |
| `sieve install-skill` | `--project DIR`, `--no-claude-md` | Install the Claude Code skill and its when-to-load block. |

## Sidecars, logs, and scanning

| Command | Flags | Description |
|---|---|---|
| `sieve semantic ACTION` | `--model ID`, `--venv DIR`, `--full` | Actions: `setup`, `build`, `status`, `on`, `off`. |
| `sieve visual ACTION` | `--model ID`, `--escalate-model ID`, `--no-escalate`, `--venv DIR`, `--full`, `--limit N`, `--file SUBSTR` | Actions: `setup`, `build`, `status`, `on`, `off`. |
| `sieve routes ACTION` | `--full`, `--hook`, `--json FILE`, `--days 14` | Actions: `learn`, `stats`, `eval`, `misses`. See [Routes](routes.md). |
| `sieve miss "QUESTION" --doc PATH[:LINE]` | `--why TEXT`, `--cause CAUSE`, `--session ID`, `--list`, `--days N` | Log a missed document with the session's search history and current rank. |
| `sieve usage` | `--days 14` | Summarize local usage log calls, wordings per find, and follow-ups. |
| `sieve scan [PATHS...]` | `--terms-file FILE`, `--term T`, `--pattern RE`, `--allow W`, `--staged` | Scan files or staged git diffs for configured `sensitive_terms`. |

### `sieve miss --cause` values

`narrow-search`, `stale-doc`, `summary-not-source`, `output-cut`, `no-recency`, `out-of-scope`, `shown-not-read`, `other`, `unknown` (default).
