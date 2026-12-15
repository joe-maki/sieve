# Installing sieve

[← README](../README.md)

Needs Python 3.9+ whose `sqlite3` includes FTS5 (python.org, Homebrew, uv and the macOS system Python do).

```sh
pipx install git+https://github.com/joe-maki/sieve      # or: uv tool install git+https://github.com/joe-maki/sieve
command -v sieve                                         # should print a path; if not, see below
sieve init ~/projects ~/notes                            # the folders to index; builds the index (a minute or so)
sieve install-skill                                      # adds the Claude Code skill to ~/.claude/skills/sieve, plus a
                                                         # block in ~/.claude/CLAUDE.md saying when to load it
sieve doctor                                             # checks Python, FTS5, config, roots, index and skill
```

From a clone: `pipx install --editable .` (or `uv tool install --editable .`). Edits to the checkout take effect
without reinstalling. `pip install .` can put `sieve` in a folder that isn't on your PATH (the macOS system Python
does), so prefer pipx or uv.

## If sieve won't run

The Claude Code skill runs plain `sieve`, so it has to work in a fresh shell, not just in the terminal you
installed from.

| You see | Cause | Fix |
|---|---|---|
| `command not found: sieve` | pipx/uv put `sieve` in a folder that isn't on your PATH (usually `~/.local/bin`) | `pipx ensurepath` (or `uv tool update-shell`), then open a new terminal |
| `permission denied: sieve`, while `command -v sieve` prints nothing | A **folder** named `sieve` (often a clone of this repo) is inside a folder on your PATH, and no installed `sieve` program was found | Install it as above. Once a real `sieve` is on PATH, the folder no longer matters |
| Works in your terminal, fails in Claude Code | The PATH change is in a file Claude Code's shell doesn't read | Put it in your shell's startup file (`~/.zshrc` for zsh, `~/.bashrc` for bash), then restart Claude Code |

Once `command -v sieve` prints a path, run `sieve doctor` to check the rest.

## Learning from Claude Code sessions (optional)

`sieve routes learn` (and scribe's `map learn`) read Claude Code's transcripts, which Claude Code deletes after
`cleanupPeriodDays` (30 by default). Hooks in `~/.claude/settings.json` learn automatically: a Stop hook learns
each turn as it finishes, and a SessionEnd hook covers `/clear`, `/resume` and exit. If the hook's shell can't
find `sieve`, use the full path `command -v sieve` prints.

```json
{"hooks": {
  "Stop": [{"hooks": [{"type": "command", "timeout": 30, "async": true,
    "command": "sieve routes learn --hook >/dev/null 2>&1 || true"}]}],
  "SessionEnd": [{"hooks": [{"type": "command", "timeout": 60,
    "command": "sieve routes learn --hook >/dev/null 2>&1 || true"}]}]}}
```

See [routes.md](routes.md) for what is captured and [privacy.md](privacy.md) for what is kept.
