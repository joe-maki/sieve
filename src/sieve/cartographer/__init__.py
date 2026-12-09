"""cartographer: a graph of the projects, studies, components and notes under sieve's roots.

Wave 0 is deterministic: folder markers decide the units (repo, vendored clone, package, dated study, container,
notes), sieve's link table and wiki-links give the edges, and plain graph measures (communities, hub roles,
bridges) run on top. No model calls, no network, standard library only.

The package depends on sieve only through `core.CFG` and the index's docs/links tables, so it can be split off.
"""
VERSION = "0.1.0"
