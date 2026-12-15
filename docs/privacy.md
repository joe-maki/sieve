# Privacy

[← README](../README.md)

sieve sends nothing anywhere; everything it writes stays in the files listed in [configuration.md](configuration.md#files-sieve-writes).

- The index holds a copy of the text of every indexed document: treat it like the originals. Use `skip` for
  folders that must never be read (keys, private notes).
- What Claude Code sends to its model is governed by your Claude Code settings, as for any file it reads. That
  includes sieve's output and the wide-cast packets (folder names, titles, extracts and passages), which Claude
  subagents read.
- `sieve routes learn` reads your Claude Code transcripts but stores only find wordings, document paths, hashes,
  times and session ids, never message text. `scribe map learn` (formerly `sieve carto learn`) stores script paths, times and session ids,
  never a command's arguments.
- To remove what sieve keeps, delete the files: `routes.jsonl` and `routes.cursor.json`, `runs.jsonl` and
  `runs.cursor.json`, `misses.jsonl`,
  `usage.jsonl`, the `wide/` folder, and `index.sqlite`.
