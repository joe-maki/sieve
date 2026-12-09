"""cartographer's part of sieve's config file: a "cartographer" object, every key optional.

    "cartographer": {
      "store": null,                   // default: cartographer.json beside the index
      "resolution": 1.0,               // Louvain resolution for communities
      "broadcaster": {"auto": true, "sd": 3.0, "floor": 20, "ratio": 10},
      "broadcasters": [],              // globs: always treat these units as broadcasters
      "not_broadcasters": [],          // globs: never, even when the automatic rule fires
      "ignore": [],                    // globs: folders or files that are neither units nor edge ends
      "tool_dirs": [],                 // folders whose scripts are all tools (such as ~/bin), roots or not
      "capture_runs": true,            // record script runs from Claude Code transcripts (metadata only)
      "runs_store": null               // default: runs.jsonl beside the index
    }

A broadcaster is a unit that cites nearly everything and is cited by almost nothing (an eval folder whose test
cases point all over, an index note). The automatic rule finds them from link counts alone, so nothing is
named in code; the two lists override it. sieve's own outputs need no entry: they are never indexed or graphed.
"""
import fnmatch, os

from .. import core

DEFAULTS = {
    "store": None,
    "resolution": 1.0,
    "broadcaster": {"auto": True, "sd": 3.0, "floor": 20, "ratio": 10},
    "broadcasters": [],
    "not_broadcasters": [],
    "ignore": [],
    "tool_dirs": [],
    "capture_runs": True,
    "runs_store": None,
}


def get():
    user = core.CFG.data.get("cartographer") or {}
    out = {**DEFAULTS, **user}
    out["broadcaster"] = {**DEFAULTS["broadcaster"], **(user.get("broadcaster") or {})}
    for k in ("broadcasters", "not_broadcasters", "ignore"):
        out[k] = [os.path.normpath(os.path.expanduser(g)) for g in out[k]]
    return out


class Globs:
    """Does a path, or any folder above it, match one of these globs? Cached per folder."""

    def __init__(self, globs):
        self.globs = list(globs)
        self.cache = {}

    def __bool__(self):
        return bool(self.globs)

    def __call__(self, path):
        if not self.globs:
            return False
        p = os.path.normpath(path)
        if any(fnmatch.fnmatch(p, g) for g in self.globs):
            return True
        d = os.path.dirname(p)
        if d not in self.cache:
            self.cache[d] = d != p and d != os.path.dirname(d) and self(d)
        return self.cache[d]
