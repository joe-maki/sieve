# Privacy

[← README](../README.md) · [Configuration](configuration.md)

`sieve` sends nothing over the network. All data it stores stays in the local files listed in [Configuration](configuration.md#files-sieve-writes).

- **Index contents:** `index.sqlite` stores text from every indexed document. Use `skip` rules for folders holding keys or private notes.
- **Model exposure:** your agent harness governs what reaches a model, including `sieve` search output and `sieve wide` packets read by subagents.
- **Transcript metadata only:** `sieve routes learn` reads Claude Code and Antigravity transcripts to record wordings, document paths, hashes, timestamps, and session IDs. Message text is never stored.
- **Offline core:** core `sieve` makes no network calls. Only `sieve semantic setup` and `sieve visual setup` download packages or weights into isolated venvs under `~/.cache/sieve/`. Both run locally afterward.
- **Deleting stored data:** remove `~/.cache/sieve/` to clear all local state. To delete selectively, remove `routes.jsonl`, `routes.cursor.json`, `misses.jsonl`, `usage.jsonl`, `discover.json`, `semantic.npy`, `semantic.meta.json`, `wide/`, `visuals/`, `semantic-venv/`, `visual-venv/`, or `index.sqlite`.
