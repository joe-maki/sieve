# Cartographer: a map of your projects

[← README](../README.md)

A graph of what lives under the roots, built from the disk and the index alone (no model, about seconds).
`sieve cartographer build` writes it as a [JSON Graph Format v2](https://jsongraphformat.info/) file
(`cartographer.json`, beside the index); the other subcommands read it, and any JGF reader can too.
`export --graphml FILE` writes GraphML for viewers such as Gephi, yEd and Cytoscape. It is not rebuilt
automatically: rerun `build` after the index changes. `related` and `units` say how old it is on their first line
(read from the index, no file walk): when it was built, how many top-level units have documents changed since, new
folders it has no unit for, units gone from disk. They add `⚑ stale … using it anyway` when any unit is gone, a
folder is new, 10 % or more of the units changed, or the graph is a week old; the stale graph is still used.

**Units** come from folder markers. A folder with its own `.git` and local commits is a `repo`; a clone whose
history holds no local commit is `vendored` (recorded even when `skip_dir_names` keeps it out of the index); a
package manifest makes a `project`, or a `package` inside another unit; a folder whose subfolders are mostly
dated is a `log` of `study` units; a folder of front-matter notes is `notes`, each file a `note`; a folder of
data files is `data`; a root without markers is a `container` whose children are projects. Subfolders with
their own docs or code become `component`s of the unit above. A study is a leaf: its subfolders fold into it.

**Edges** are typed and carry evidence (`path:line`) and dates. `references`: a document in one unit links to a
path in another; each citing document adds 1/√k, where k is the number of units it links to, so an index that
links everything adds little to each edge. `related`: a `[[wiki-link]]` between notes (`-`, `_` and spaces match
each other). `isPartOf`: the folder tree. The project-level graph rolls
edges up by each folder's role (below); a rolled-up edge keeps each relation's share of its weight (`weights`).

**Roles.** Each folder also gets a role, judged from evidence on disk (`role_why` lists it), which decides how it
appears in the project-level graph:
- `unit`: its own node: a project, a sub-project with its own marker or citers, a study, a spec;
- `part`: folds into its owner: code, docs, task lists, run output (`out/`, `results/`, `*.d/`);
- `resource`: its own node, marked as data: corpora, archives, kept third-party clones;
- `hidden`: left out: environments, caches, build output, scratch.

A child of a data folder is a resource unless it shows project evidence of its own (a marker, code, citers).

**Related.** `sieve carto related` runs `find` on the wordings, takes the units its top 15 results sit in, and
walks to their strongest neighbours in the project-level graph (broadcasters and hidden folders left out). For
each neighbour it shows one document (its best match for the words, else its summary document: README,
HANDOFF, SYNTHESIS, REPORT, PLAN … at the shallowest level) with its own title, and the two link lines that say
most about the link (quoted from the link table: lines using the search's words first, then lines with prose rather
than bare paths). The rows are built for a reader that chooses, usually the calling model: the quoted line tells a
real use ("built on X's packer") from a passing mention without opening anything.

The caller can steer. `--from UNIT` starts from a unit it names instead of find's top results (the wordings then
only choose each row's document); `--users` keeps the units that cite the start (who used or built on it),
`--sources` the units it cites (what it built on). It is meant for "who else used or built on X" and "what came
before this", whose answers sit in other projects that link to X and often don't share the search's words. It is
an addition to `find`, not a replacement: about 1 row in 5 is useful, and a reader choosing by the quoted lines
opens about 4 per question. Measurements: [evaluation.md](evaluation.md#related-work-in-other-projects-sieve-carto-related).

**Tools.** A script (a `.sh`, or a `.py` with a shebang or a `__main__` block) becomes its own `tool` node, under
the unit that holds it, when any of these holds:
- a document outside the script's own folder names its path;
- a manifest declares it as an entry point (`[project.scripts]` in pyproject.toml, `bin` in package.json);
- it sits in a folder listed in `tool_dirs` (such as `~/bin`), which needn't be under a root;
- Python code in another unit imports it (a module qualifies this way without a `__main__` block);
- a file with the same contents sits in another unit.

How often a script ran is not a qualifier, because transcripts are swept after about 30 days, and a tool put down
for months still counts. Other scripts stay folded into their folder. The tool's summary is its module docstring,
the argparse description or a shell script's first comment, read with `ast` and never executed. Tools fold into
their unit's project in the project-level graph (a tool in a tool folder stays itself) and add three
relations:
- `imports`: Python imports, resolved through the importing file's folder and literal `sys.path` entries;
- `wraps`: a tool-folder wrapper → the paths it runs;
- `wasDerivedFrom` (PROV): a copied script → the oldest file with the same contents.

Each source file spreads one unit of weight across the units it reaches, as a document does. Pairs inside one
unit's own subtree are structure, not edges. A copy or an import means "builds on", not "same effort".

**Runs** are captured from now on, as metadata. `sieve carto learn` (and the Stop/SessionEnd hook that already runs
`sieve routes learn --hook`) reads Bash calls in Claude Code transcripts and appends one event per script run to
`runs.jsonl`: script path, time, session, project folder, and whether it was a subagent. Arguments are never kept.
`cd` is followed, `python`, `uv run`, `bash`/`sh`/`zsh` and direct paths are recognised, `-c`/`-m` and throwaway
temp scripts are skipped. The first learn backfills whatever transcripts are still on disk. `build` adds `runs`,
`sessions`, `first_run` and `last_run` to each tool, and counts other scripts' runs toward the unit that holds
them. Run capture reads the transcripts `routes_transcripts` names and honours `routes_exclude` (projects and
sessions).

**Measures** on the project-level graph: Louvain communities; Guimerà–Amaral roles (`provincial hub`: the centre
of one community; `connector hub`: a hub linked across communities; `connector`: a bridge); betweenness for
bridges. A **broadcaster** links to nearly everything and is linked from almost nothing (an eval folder whose
cases point all over, an index note): by default, out-degree above the mean plus 3 standard deviations, at
least 20, and at least 10 × (in-degree + 1). Broadcasters stay in the graph and in `hop`, but sit out
communities, roles and bridges.

```
sieve carto related "shared-lib" "shared lib used by"   # other projects' documents linked to find's answers
sieve carto hop shared-lib         # neighbours, strongest first: ← cites it, → it cites; evidence and dates
sieve carto hop app/parser         # a component: edges of its whole subtree
sieve carto units ~/projects       # the unit tree, with why each folder got its kind
sieve carto report                 # hubs, bridges, broadcasters, components cited from many other
                                   # projects, tools, vendored clones, projects and studies linked to nothing
sieve carto tools                  # every tool: what it does, who cites, imports or wraps it, runs
sieve carto tools corpus registry  # tools whose name, path or summary hold all the words
sieve carto tools app --sort runs  # the tools in one unit, most run first
```

Configuration, every key optional:

```json
"cartographer": {
  "store": null,
  "resolution": 1.0,
  "broadcaster": {"auto": true, "sd": 3.0, "floor": 20, "ratio": 10},
  "broadcasters": [],
  "not_broadcasters": [],
  "ignore": [],
  "tool_dirs": [],
  "capture_runs": true,
  "runs_store": null
}
```

`broadcasters` and `not_broadcasters` are globs that force or veto the flag; `ignore` (globs) leaves folders
or files out of the graph entirely. `store` defaults to `cartographer.json` beside the index, and `runs_store` to
`runs.jsonl` beside it. `capture_runs: false` stops run capture (the hook and `learn` then record nothing).
