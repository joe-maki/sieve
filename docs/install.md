# Installing and Setting Up `sieve`

[← README](../README.md) · [Configuration](configuration.md) · [Records](records.md)

Needs Python 3.9+ whose `sqlite3` includes FTS5 (python.org, Homebrew, `uv` and the macOS system Python do).

```sh
pipx install git+https://github.com/joe-maki/sieve      # or: uv tool install git+https://github.com/joe-maki/sieve
command -v sieve                                         # should print a path; if not, see below
sieve init ~/projects ~/notes                            # the folders to index; builds the index (a minute or so)
sieve doctor                                             # checks Python, FTS5, config, roots, index and skill
```

From a clone: `pipx install --editable .` (or `uv tool install --editable .`). Edits to the checkout take effect
without reinstalling. `pip install .` can put `sieve` in a folder that isn't on your `PATH` (the macOS system Python
does), so prefer `pipx` or `uv`.

---

## Optional Tiers (Zero Core Dependency Bloat)

`sieve` core keeps `dependencies = []` (Python 3.9+ standard library only). Everything heavier is opt-in (or walk
through every choice interactively with `scribe`'s [configurator.html](https://github.com/joe-maki/scribe/blob/main/docs/configurator.html)
/ `scribe setup --ui`):

| Tier | What it adds | How to enable / install | Approx. disk |
|---|---|---|---|
| **0. Core (default)** | Pure-stdlib search, lineage, `stale`, `wide`, `gaps`; optional OOXML (`.docx`/`.xlsx`/`.pptx`, incl. embedded charts/SmartArt/xlsx) when `"office_pdf": true` (and `"pdf": false` to skip PDFs) is set in `config.json` | `pipx install git+https://github.com/joe-maki/sieve` | `< 1 MB` |
| **1. PDF text only** | Native PDF text layer (`pypdf` fallback; requires `"office_pdf": true`, `"pdf"` defaults to `true`) | `pipx inject sieve-docs "pypdf>=4.0"` *(from a clone: `pip install ".[pdf-lite]"`)*. | `~1 MB` |
| **2. PDF text + visual inventory** | Fast PDF text + per-page raster/vector graphic detection (`⚑ N unextracted visual(s)`) + `scribe` region-pinned visual cites | `pipx inject sieve-docs "pymupdf>=1.24" "pillow>=10.0"` *(and `pipx inject scribe-records "pymupdf>=1.24" "pillow>=10.0"` for `scribe`; from a clone: `pip install ".[pdf]"`)*. | `~130–200 MB` |
| **3. Local semantic sidecar** | `potion-retrieval-32M` hybrid embeddings (CPU, `<1 ms/query`) in isolated `~/.cache/sieve/semantic-venv` | `sieve semantic setup` *(or `pipx inject sieve-docs "model2vec>=0.3" "numpy>=1.24"`; from a clone: `pip install ".[semantic]"`)*. | `~200 MB` |
| **4. Visual extraction sidecar** | Two-speed local extraction: fast `granite-docling-258M-mlx` (~5s/crop) → auto-escalation to `Qwen3-VL-2B-Instruct-4bit` (~20–30s/crop) in isolated `~/.cache/sieve/visual-venv`, **or zero Python deps** via `"backend": "cmd"` (Ollama / `llama.cpp` / API CLI) | `sieve visual setup` *(MLX on Apple Silicon drops `torch`)* | `~2.5 GB` weights + venv (`0` if `cmd`) |

---

## Standalone `sieve` vs `sieve` + `scribe`

- **Standalone `sieve`:** use when you just want fast, lineage-aware keyword search over your working docs, plus
  `lineage`, `stale`, `wide`, and `gaps`. No records schema, no hooks required (optional routes hooks below).
- **`sieve` + [`scribe`](https://github.com/joe-maki/scribe):** add `scribe` when summaries and key claims need to
  stay pinned to exact source lines, when you want a cross-project citation graph (`scribe map` / `scribe related`),
  or when you want checked claims surfaced inside `sieve find`'s `RECORDED` block.

For configuring both tools on a custom domain (especially if an agent is setting them up for you), see `scribe`'s
[agent onboarding playbook](https://github.com/joe-maki/scribe/blob/main/docs/agent-onboarding.md).

---

## Workspace Setup Checklist (for humans and agents)

After running `sieve init`, inspect the index once before wiring hooks:

1. **Run `sieve stats`:** verify the total document count matches your expectations. If it's unexpectedly huge,
   run output folders, vendored libraries, or bulk exports are probably being indexed.
2. **Add targeted `skip` rules (keeping write-ups):** exclude noisy run/artifact folders while keeping headline
   docs searchable via `keep_names_re`:
   ```json
   "skip": [
     {"why": "run outputs", "globs": ["~/projects/*/runs/*", "~/projects/*/out/*"],
      "keep_names_re": "^(README|REPORT|RESULTS|HANDOFF)[^/]*\\.md$"}
   ]
   ```
3. **Check `bulk_threshold` and `container_subdirs`:** if a real notes folder has > 50 `.txt` files and gets
   treated as a dataset (not searched), raise `bulk_threshold`. See [configuration.md](configuration.md).
4. **Match `summary_names_re` / `summary_globs` to your team:** `sieve gaps` compares summaries against source docs;
   if your summaries are named `OVERVIEW-*.md`, `RFC-*.md`, or `ontology-*.md`, add them so `gaps` catches drift.
5. **Mark script-generated docs:** start generated markdown files with `<!-- sieve:generated -->` (or line 1
   `{"_": "sieve:generated"}` for JSONL) so they never outrank primary evidence.

---

## Connect your agent harness

### Claude Code (CLI skill)

`sieve install-skill` adds the skill to `~/.claude/skills/sieve` and a when-to-load block to `~/.claude/CLAUDE.md`.
For session learning hooks (optional), add the snippet below to `~/.claude/settings.json` (if the hook's shell can't
find `sieve`, use the full path `command -v sieve` prints):

```json
{"hooks": {
  "Stop": [{"hooks": [{"type": "command", "timeout": 30, "async": true,
    "command": "sieve routes learn --hook >/dev/null 2>&1 || true"}]}],
  "SessionEnd": [{"hooks": [{"type": "command", "timeout": 60,
    "command": "sieve routes learn --hook >/dev/null 2>&1 || true"}]}]}}
```

`sieve routes learn` (and `scribe`'s `map learn`) read Claude Code transcripts (deleted after `cleanupPeriodDays`,
30 by default) and Antigravity transcripts. See [routes.md](routes.md) for what is captured and
[privacy.md](privacy.md) for what is kept.

### Antigravity, Codex CLI, and Cursor (via `scribe`)

If you also use [`scribe`](https://github.com/joe-maki/scribe), run `scribe setup` to wire both `sieve_*` and
`scribe_*` tools over local stdio MCP (plus lifecycle hooks):

```sh
scribe setup --harness antigravity --apply    # writes ~/.gemini/config/plugins/sieve-scribe/
scribe setup --harness claude                 # prints MCP + hooks snippet for ~/.claude/settings.json
scribe setup --harness codex                  # prints MCP + hook commands for Codex CLI
scribe setup --harness cursor                 # prints ~/.cursor/mcp.json and ~/.cursor/hooks.json snippets
```

This avoids terminal sandbox friction across workspaces and automatically runs `sieve routes learn --hook` alongside
`scribe watch` on `Stop`. See `scribe`'s [setup guide](https://github.com/joe-maki/scribe/blob/main/docs/setup.md)
for details.

---

## If `sieve` won't run

The Claude Code skill runs plain `sieve`, so it has to work in a fresh shell, not just in the terminal you
installed from.

| You see | Cause | Fix |
|---|---|---|
| `command not found: sieve` | `pipx`/`uv` put `sieve` in a folder not on your `PATH` (usually `~/.local/bin`) | `pipx ensurepath` (or `uv tool update-shell`), then open a new terminal |
| `permission denied: sieve`, while `command -v sieve` prints nothing | A **folder** named `sieve` (often a clone of this repo) is inside a folder on your `PATH`, and no installed `sieve` binary was found | Install it as above. Once a real `sieve` is on `PATH`, the folder no longer matters |
| Works in your terminal, fails in Claude Code | The `PATH` change is in a file Claude Code's shell doesn't read | Put it in `~/.zshrc` (zsh) or `~/.bashrc` (bash), then restart Claude Code |

Once `command -v sieve` prints a path, run `sieve doctor` to check the rest.
