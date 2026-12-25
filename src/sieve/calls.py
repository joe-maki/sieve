"""Tool calls as harness transcripts record them, in one form: (tool name, arguments).

One place for the differences, so `gaps`, `routes` and scribe's read-before-cite gate agree on what a call was:
  Claude Code   MCP tools are named `mcp__<server>__<tool>`, with the arguments as the call's input
  Antigravity   every MCP call is a `call_mcp_tool` holding ServerName, ToolName and Arguments
"""
import json

SIEVE_TOOLS = ("sieve_find", "sieve_wide", "sieve_show", "sieve_tree", "sieve_lineage", "sieve_stale", "sieve_gaps")


def unwrap(name, args):
    """(tool name, arguments) with an MCP wrapper removed. Arguments are always a dict."""
    name = name if isinstance(name, str) else ""
    args = args if isinstance(args, dict) else {}
    if name != "call_mcp_tool":
        return name, args
    inner = args.get("Arguments")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            inner = {}
    return str(args.get("ToolName") or ""), inner if isinstance(inner, dict) else {}


def sieve_tool(name):
    """Canonical sieve MCP tool name (e.g. 'sieve_find') if `name` is one, else None."""
    if not isinstance(name, str):
        return None
    for tool in SIEVE_TOOLS:
        if name == tool or name.endswith("_" + tool) or name.endswith(":" + tool):
            return tool
    return None
