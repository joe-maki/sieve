"""cartographer: a graph of the projects, studies, components, notes and tools under sieve's roots.

Wave 0 is deterministic: folder markers decide the units (repo, vendored clone, package, dated study, container,
notes), sieve's link table and wiki-links give the edges, and plain graph measures (communities, hub roles,
bridges) run on top. Tools (0.2) are scripts that documents cite, manifests declare, other units import or copy,
or that live in a configured tool folder; imports, wrappers and copies add edges. Script runs captured from
Claude Code transcripts are metadata only. No model calls, no network, standard library only.

The package depends on sieve through `core.CFG`, the index's docs/links tables, and (for run capture) routes'
transcript reading, so it can be split off.
"""
VERSION = "0.2.0"
