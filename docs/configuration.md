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
| `routes`, `routes_store`, `routes_transcripts`, `routes_exclude`, `routes_show` | see [routes.md](routes.md). `routes_show` (default `true` under user config) prints the separate `PAST ROUTES` block in `find` |
| `records_graphs` | JSON Graph Format exports of a record keeper's records ([records.md](records.md)). Default: scribe's `~/.cache/scribe/graph.json` when it exists, under your own config only (a test config that sets nothing sees none) |
| `records_skip_owned` | default `true`: don't index the folders an export says its keeper owns (records, pages, review) |
| `map_graph` | path to scribe's `map.json` (JSON Graph Format v2) for inline `LINKED UNITS` hints in `find` (default `~/.cache/scribe/map.json` under user config only; `""`/`[]`/`false` disables) |
| `missing_refs_skip` | documents whose missing references `lineage` and `stale` don't report, for folders that quote other documents (judge packets, say). Each entry is an fnmatch glob on the full path (`"~/work/eval/packets/*"`) or plain path parts matched as whole folder names anywhere (`"packets"`, `"w2/packets"`). Default `[]` |
| `worktrees` | prototype, default `false`. `true`: git worktrees of repos under the roots are indexed too, but only their documents that differ from the trunk's copy at the same path, plus new ones; `find` and `stale` flag a trunk document whose worktree copy is newer (`⚑ a worktree (branch) has a newer copy`) or whose folder holds newer worktree-only documents; the graph gets a `worktree` node, `variantOf` (prov:alternateOf) the trunk. Each refresh re-compares the worktree files with the trunk (measured +0.2 s on one worktree) |
| `office_pdf` | default `false`. `true`: extract `.docx`/`.xlsx`/`.pptx` (pure stdlib, incl. embedded charts/SmartArt/xlsx) and `.pdf` (via optional `pymupdf` or `pypdf`, with per-page visual-region inventory and `⚑ N unextracted visual(s)` badges) |
| `binary_max_bytes` | max file size for indexed `.docx`/`.xlsx`/`.pptx`/`.pdf` files when `office_pdf` is `true` (default `15_000_000`) |
| `pdf_ocr_cmd` | optional external OCR command hook for image-only PDFs (e.g. `["ocrmypdf_txt", "{path}"]`, default `null`) |
| `csv_max_bytes` | opt-in small `.csv`/`.tsv` indexing with repeating headers (`0` = disabled, default `0`; e.g. `1_000_000` indexes up to 1 MB) |
| `id_links` | opt-in doc-ID cross-reference resolution (e.g. `INC-2026-0530`, `POL-FIN-003`) from frontmatter `doc_id`/`id`, headings, or Markdown table column 1 into the `links` table (default `false`) |
| `stale_demote` | multiplier applied per wording in `rank_many()` when YAML frontmatter `status:` is `deprecated`, `superseded`, `obsolete`, `retired`, or `archived` (default `0.55`) |
| `rare_id_max_docs` | boost exact rare structured IDs (e.g. `OPP-2026-61421`, `INV-2024-100883`) bypassing `DATA_DEMOTE` when they match at most this many docs (default `10`; `0` disables) |
| `skipped_hints` | default `true`: show unindexed-file filename hints in `find` when matching `.pdf`/`.docx`/`.xlsx`/`.pptx`/`.csv` files sit skipped |
| `semantic` | optional local doc-level embeddings sidecar: `{"enabled": true, "model": "minishlab/potion-retrieval-32M", "alpha": 0.35, "venv": ""}` (CPU-only `model2vec`, isolated venv; enabled by default under user config once built, off under test configs). Managed via `sieve semantic setup\|build\|status\|on\|off` |
| `visual` | optional two-speed local visual extraction sidecar: `{"enabled": false, "model": "ibm-granite/granite-docling-258M-mlx", "escalate": "auto", "escalate_model": "mlx-community/Qwen3-VL-2B-Instruct-4bit", "backend": "auto", "cmd": [], "escalate_cmd": [], "venv": "~/.cache/sieve/visual-venv", "dpi": 200, "max_side": 1024, "max_regions_per_pdf": 50}`. Escalates automatically on empty/diagram outputs, repetition loops, empty table cells (rubrics/Harvey balls), missed footnote cues, or sparse bespoke vectors. Managed via `sieve visual setup\|build\|status\|on\|off` |
| `discover` | optional rule-based auto-discovery of new projects (`enabled: false` by default). See [Project auto-discovery](#project-auto-discovery-discover) below |
| `sensitive_terms` | optional caller-configured `{tokens, patterns, allow}` rules for `sieve scan` (default `{}`) |

## Project auto-discovery (`discover`)

Off by default. When enabled, `sieve build` (throttled by `interval_seconds`) and `sieve discover` watch configured
parent directories for new projects and either append them to `roots` (`"mode": "auto"`) or record them as pending
suggestions in `~/.cache/sieve/discover.json` (`"mode": "suggest"`). Removing an auto-added root from `config.json`
is respected: it is not re-added unless you run `sieve discover unignore PATH` or pass `--recheck`.

```json
"discover": {
  "enabled": true,
  "mode": "auto",
  "state": null,
  "interval_seconds": 60,
  "dirs": ["~/projects"],
  "depth": 1,
  "min_depth": 1,
  "descend_into_projects": false,
  "markers": [".git", "pyproject.toml", "package.json", "Cargo.toml", "go.mod", "README.md"],
  "require_all_markers": [],
  "dated_dir": false,
  "min_docs": 0,
  "include": ["*"],
  "exclude": ["tmp-*", "scratch*"],
  "skip_worktrees": true,
  "skip_vendored": true,
  "skip_hidden": true,
  "skip_overlapping": true,
  "since": "2026-12-01"
}
```

Use `"rules": [...]` instead of top-level `"dirs"` to combine multiple rule sets (each inherits top-level defaults).
Commands: `sieve discover [run|list|status|baseline|ignore|unignore] [--dry-run] [--apply] [--recheck] [--json]`.

## Files sieve writes

All beside the index in `~/.cache/sieve/` unless configured elsewhere:

| file | holds |
|---|---|
| `index.sqlite` | the index, including a copy of the text of every indexed document. `sieve build --full` rebuilds it |
| `usage.jsonl` | one line per call: time, command, working folder, Claude Code session id, wordings, flags, seconds, result count, and for `find` and `wide` the documents shown with their section lines |
| `misses.jsonl` | one line per `sieve miss`: the question, documents, reason and cause, the session's find wordings and wide runs, and per document whether it exists, is indexed, was shown, and its rank now |
| `wide/<run>/` | one folder per wide cast: question, wordings and baseline (`run.json`), map, shelf, passages, briefs, the subagents' picks, `result.json` |
| `routes.jsonl`, `routes.cursor.json` | see [routes.md](routes.md) |
| `discover.json` | state for optional rule-based auto-discovery: added roots, ignored/removed paths, pending suggestions, and last scan time |
| `semantic.npy`, `semantic.meta.json` | optional local semantic sidecar: fp16 doc-level embeddings for prose docs and their metadata (plus optional `semantic-venv/` created by `sieve semantic setup`) |
| `visuals/` | content-addressed PDF visual-region crops, extraction JSON, and manifests written by the optional visual sidecar (plus optional `visual-venv/` created by `sieve visual setup`) |

sieve never indexes these files or the `wide/` folder, wherever the config puts them. The listings a wide cast
writes (map, shelf, passages) begin with a `sieve:generated` line; any file carrying that line in its first 300
characters is skipped at index time, so a copy saved into an indexed folder can't turn into a document that cites
everything.

## Extending `sieve` (practical recipes)

`sieve` stays local, deterministic, and model-free. Five config hooks adapt it cleanly to almost any workspace:

### 1. Keep headline write-ups while skipping noisy output trees (`skip` + `keep_names_re`)
Don't blindly ignore `runs/`, `eval/`, or `out/` if the final `REPORT.md` or `RESULTS.md` lives inside them:
```json
"skip": [
  {
    "why": "experiment run outputs — keep only summaries",
    "globs": ["~/projects/*/runs/*", "~/projects/*/out/*"],
    "keep_names_re": "^(README|REPORT|RESULTS|HANDOFF)[^/]*\\.md$"
  },
  {
    "why": "vendored snapshots",
    "globs": ["~/projects/*/vendor/*", "~/projects/*/snapshots/*"]
  }
]
```

### 2. Avoid false "missing ref" warnings on quoted material (`missing_refs_skip`)
Folders holding judge packets, archived emails, or pasted logs quote paths that no longer exist on disk:
```json
"missing_refs_skip": ["packets", "w2/packets", "~/notes/archive/*"]
```

### 3. Exclude script-generated artifacts everywhere (`sieve:generated`)
Start any generated markdown file with `<!-- sieve:generated -->` (or line 1 of a JSONL file with
`{"_": "sieve:generated"}`). `sieve` skips any file holding that marker in its first 300 characters so derived
summaries and manifests never outrank the evidence underneath them.

### 4. Tailor summary & status detection (`summary_globs`, `summary_names_re`, `status_regex`)
`sieve gaps` compares summaries against source docs, and `find`/`lineage` raise `⚑` status flags using `status_regex`.
If your team names decision docs `ADR-*.md`, `RFC-*.md`, or `OVERVIEW-*.md`, extend `summary_names_re` or set
`summary_globs` so `gaps` checks the docs people actually read.

### 5. Plug in custom transcripts or record keepers (`routes_transcripts`, `records_graphs`)
- Pass custom globs in `routes_transcripts` pointing at any transcript JSONL matching Claude Code or Antigravity
  format.
- Add any third-party record keeper's JSON Graph Format export to `records_graphs` — see [records.md](records.md)
  for the full schema and troubleshooting tips.

### Concrete starting presets

- **Software engineering multi-repo:** set `doc_exts: [".md", ".rst", ".yaml", ".yml", ".toml"]`, skip `dist/`,
  `coverage/`, `generated/`, and keep `^(README|ADR|RFC|POSTMORTEM|RUNBOOK)[^/]*\.md$`.
- **ML / empirical research:** keep default `doc_exts`, skip `*/runs/*` and `*/checkpoints/*` with
  `keep_names_re` for `README|REPORT|RESULTS|HANDOFF|PREREG`, and add `packets`/`blind` to `missing_refs_skip`.
- **Notes / ontology / product KB:** set `doc_exts: [".md", ".markdown", ".txt", ".yaml"]`, raise `bulk_threshold`
  if you keep hundreds of small `.md`/`.txt` notes in one flat folder, and point `summary_globs` at your index/overview docs.
