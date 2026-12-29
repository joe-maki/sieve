# Install and Quickstart

[← README](../README.md) · [Optional tiers](optional-tiers.md) · [Commands](commands.md) · [Configuration](configuration.md)

This guide installs core `sieve`, builds your first index, and connects your coding agent.

## Prerequisites

- Python 3.9 or later with SQLite FTS5 enabled (included with python.org, Homebrew, `uv`, and macOS system Python).

## 1. Install `sieve`

```sh
pipx install git+https://github.com/joe-maki/sieve      # or: uv tool install git+https://github.com/joe-maki/sieve
command -v sieve                                         # confirm the binary is on PATH
```

From a local clone, run `pipx install --editable .` (or `uv tool install --editable .`) so source edits take effect immediately. Avoid bare `pip install .` on macOS system Python, which can place the binary outside your `PATH`.

## 2. Build your first index

```sh
sieve init ~/projects ~/notes
sieve doctor
sieve stats
```

`sieve init` writes `~/.config/sieve/config.json` and builds `~/.cache/sieve/index.sqlite`. Indexing a large collection takes about a minute.

Check the output of `sieve stats` once before wiring hooks:

1. Verify the total document count matches expectations. Huge counts usually mean run logs, vendored code, or bulk exports entered the index.
2. Add targeted `skip` rules to exclude noisy output folders while keeping summary files searchable:

   ```json
   "skip": [
     {
       "why": "run outputs",
       "globs": ["~/projects/*/runs/*", "~/projects/*/out/*"],
       "keep_names_re": "^(README|REPORT|RESULTS|HANDOFF)[^/]*\\.md$"
     }
   ]
   ```

3. Raise `bulk_threshold` if a real notes folder holds more than 50 `.txt` files. Otherwise `sieve` treats that folder as a dataset and skips searching it.
4. Add custom summary filename patterns to `summary_names_re` or `summary_globs` if your team uses names like `OVERVIEW-*.md` or `RFC-*.md`.
5. Put `<!-- sieve:generated -->` at the top of script-generated Markdown files (or `{"_": "sieve:generated"}` on line 1 of JSONL files) so generated lists never outrank primary notes.

See [Configuration](configuration.md) for all config keys.

## 3. Connect your agent

### Claude Code (CLI skill)

Install the skill and its when-to-load block into `~/.claude/skills/sieve` and `~/.claude/CLAUDE.md`:

```sh
sieve install-skill
```

To enable automatic session route learning, merge the `Stop` and `SessionEnd` hooks from [Routes hook setup](routes.md#hook-setup) into `~/.claude/settings.json`.

### Antigravity, Codex CLI, and Cursor (with `scribe`)

Install [`scribe`](https://github.com/joe-maki/scribe) first. Once installed, `scribe setup` configures both `sieve_*` and `scribe_*` tools over local stdio MCP along with lifecycle hooks:

```sh
scribe setup --harness antigravity --apply
scribe setup --harness claude
scribe setup --harness codex
scribe setup --harness cursor
```

See `scribe`'s [setup guide](https://github.com/joe-maki/scribe/blob/main/docs/setup.md) for full details.

## Next steps

- Enable Office/PDF extraction or local model sidecars in [Optional tiers](optional-tiers.md).
- Look up every command and flag in [Commands](commands.md).

## Troubleshooting

The Claude Code skill invokes `sieve` by name, so verify it works in a fresh shell.

| Symptom | Cause | Fix |
|---|---|---|
| `command not found: sieve` | `pipx` or `uv` installed the binary outside `PATH` (often `~/.local/bin`) | Run `pipx ensurepath` (or `uv tool update-shell`), then open a new terminal |
| `permission denied: sieve` and `command -v sieve` is empty | A folder named `sieve` sits on `PATH` with no binary installed | Install `sieve` as shown in Step 1 |
| Works in terminal, fails in Claude Code | `PATH` is set in a file Claude Code's shell does not read | Export the path in `~/.zshrc` or `~/.bashrc`, then restart Claude Code |

Once `command -v sieve` prints a path, run `sieve doctor` to inspect the rest of the setup.
