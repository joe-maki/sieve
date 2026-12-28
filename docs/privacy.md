# Privacy

[← README](../README.md)

sieve sends nothing anywhere; everything it writes stays in the files listed in [configuration.md](configuration.md#files-sieve-writes).

- The index holds a copy of the text of every indexed document: treat it like the originals. Use `skip` for
  folders that must never be read (keys, private notes).
- What Claude Code sends to its model is governed by your Claude Code settings, as for any file it reads. That
  includes sieve's output and the wide-cast packets (folder names, titles, extracts and passages), which Claude
  subagents read.
- `sieve routes learn` reads your Claude Code and Antigravity transcripts but stores only find wordings, document
  paths, hashes, times and session ids, never message text. `scribe map learn` (formerly `sieve carto learn`) stores
  script paths, times and session ids, never a command's arguments.
- Core `sieve` makes no network calls. The only opt-in commands that download packages or model weights are
  `sieve semantic setup` and `sieve visual setup` (into isolated sidecar venvs under `~/.cache/sieve/`); once set
  up, both run completely locally.
- To remove what sieve keeps, delete the files: `routes.jsonl` and `routes.cursor.json`, `runs.jsonl` and
  `runs.cursor.json`, `misses.jsonl`, `usage.jsonl`, `discover.json`, `semantic.npy` and `semantic.meta.json`,
  the `wide/` and `visuals/` folders (plus optional `semantic-venv/` and `visual-venv/`), and `index.sqlite`.
