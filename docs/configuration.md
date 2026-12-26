# Configuration

[← README](../README.md) · `sieve init` writes a working config; everything here is optional except `roots`.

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
| `container_subdirs` | a folder with more subfolders than this is a container ("Units of work" in [how-it-works.md](how-it-works.md)) |
| `index` | the index file. `$SIEVE_INDEX` overrides it |
| `summary_globs` | the documents people read instead of the records (notes, memory files, overviews), for `gaps`' summary check. When unset, files whose names match `summary_names_re` count |
| `summary_names_re` | default `^(README\|INDEX\|SUMMARY\|HANDOFF\|STATUS\|OVERVIEW\|MEMORY\|NOTES\|CHANGELOG\|CLAUDE)\b`, case-insensitive |
| `kinds` | extension lists for `doc` / `data` / `code`; a list given replaces the built-in list for that kind |
| `status_regex` | the words that raise a ⚑ status flag |
| `usage_log` | path of the usage log, or `false` to turn it off |
| `usage_log_queries` | `false` keeps counts but drops wordings and shown documents from the usage log; also turns routes off |
| `misses_log` | path of the miss log |
| `routes`, `routes_store`, `routes_transcripts`, `routes_exclude` | see [routes.md](routes.md) |
| `records_graphs` | JSON Graph Format exports of a record keeper's records ([records.md](records.md)). Default: scribe's `~/.cache/scribe/graph.json` when it exists, under your own config only (a test config that sets nothing sees none) |
| `records_skip_owned` | default `true`: don't index the folders an export says its keeper owns (records, pages, review) |
| `missing_refs_skip` | documents whose missing references `lineage` and `stale` don't report, for folders that quote other documents (judge packets, say). Each entry is an fnmatch glob on the full path (`"~/work/eval/packets/*"`) or plain path parts matched as whole folder names anywhere (`"packets"`, `"w2/packets"`). Default `[]` |
| `worktrees` | prototype, default `false`. `true`: git worktrees of repos under the roots are indexed too, but only their documents that differ from the trunk's copy at the same path, plus new ones; `find` and `stale` flag a trunk document whose worktree copy is newer (`⚑ a worktree (branch) has a newer copy`) or whose folder holds newer worktree-only documents; the graph gets a `worktree` node, `variantOf` (prov:alternateOf) the trunk. Each refresh re-compares the worktree files with the trunk (measured +0.2 s on one worktree) |

## Files sieve writes

All beside the index in `~/.cache/sieve/` unless configured elsewhere:

| file | holds |
|---|---|
| `index.sqlite` | the index, including a copy of the text of every indexed document. `sieve build --full` rebuilds it |
| `usage.jsonl` | one line per call: time, command, working folder, Claude Code session id, wordings, flags, seconds, result count, and for `find` and `wide` the documents shown with their section lines |
| `misses.jsonl` | one line per `sieve miss`: the question, documents, reason and cause, the session's find wordings and wide runs, and per document whether it exists, is indexed, was shown, and its rank now |
| `wide/<run>/` | one folder per wide cast: question, wordings and baseline (`run.json`), map, shelf, passages, briefs, the subagents' picks, `result.json` |
| `routes.jsonl`, `routes.cursor.json` | see [routes.md](routes.md) |

sieve never indexes these files or the `wide/` folder, wherever the config puts them. The listings a wide cast
writes (map, shelf, passages) begin with a `sieve:generated` line; any file carrying that line in its first 300
characters is skipped at index time, so a copy saved into an indexed folder can't turn into a document that cites
everything.

## Extending `sieve`

`sieve` stays local and model-free. Four clean extension points let you adapt it to custom workflows:

1. **Keep outputs indexed selectively (`skip` + `keep_names_re`):** ignore noisy run/build folders while still
   indexing headline write-ups inside them:
   ```json
   "skip": [{"why": "run outputs", "globs": ["/Users/me/projects/*/runs/*"], "keep_names_re": "^(README|REPORT|RESULTS)[^/]*\\.md$"}]
   ```
2. **Exclude generated files (`sieve:generated`):** start any script-generated markdown file with
   `<!-- sieve:generated -->` (or a JSONL file's first line with `{"_": "sieve:generated"}`) and `sieve` skips it
   automatically.
3. **Custom transcript sources (`routes_transcripts`):** pass globs pointing at any harness transcript layout that
   matches the supported JSONL format (Claude Code or Antigravity).
4. **Custom summary detection (`summary_globs`) and status flags (`status_regex`):** override which files `gaps`
   treats as summaries and which prose markers raise `⚑` flags.
5. **External record keepers (`records_graphs`):** any tool can export a JSON Graph Format file matching
   [records.md](records.md) to appear in `find`'s `RECORDED` block without modifying `sieve`.
