"""Export the graph as GraphML (http://graphml.graphdrawing.org/) for viewers such as Gephi, yEd and Cytoscape.

The canonical file is already JSON Graph Format v2 (`cartographer.json`); GraphML is for tools that don't read JGF.
Lists (evidence) become JSON strings, since GraphML attributes are scalar. The file starts with a comment carrying
sieve's generated-file marker, so an export saved into an indexed folder is never indexed.
"""
import json
from xml.sax.saxutils import escape, quoteattr

from .. import core

NODE_KEYS = [("label", "string"), ("kind", "string"), ("parent", "string"), ("top", "string"), ("why", "string"),
             ("docs", "int"), ("first", "string"), ("last", "string"), ("community", "int"), ("role", "string"), ("hub_role", "string"),
             ("betweenness", "double"), ("degree", "int"), ("flag", "string"), ("ext_in", "int")]
EDGE_KEYS = [("relation", "string"), ("level", "string"), ("weight", "double"), ("docs", "int"),
             ("first", "string"), ("last", "string"), ("evidence", "string")]


def graphml(g, out, level="top"):
    """level: 'top' (projects, studies, notes and their rolled-up edges), 'unit' (every unit, folder-level edges
    and isPartOf), or 'all'."""
    if level == "top":
        nodes = {p for p, r in g.nodes.items() if r["top"] == p}
        edges = [e for e in g.edges if e["metadata"]["level"] == "top"]
    else:
        nodes = set(g.nodes)
        edges = [e for e in g.edges if level == "all" or e["metadata"]["level"] == "unit"]
    edges = [e for e in edges if e["source"] in nodes and e["target"] in nodes]
    w = []
    w.append('<?xml version="1.0" encoding="UTF-8"?>')
    w.append(f"<!-- {core.GENERATED_MARK} · sieve cartographer export ({level}); canonical: cartographer.json -->")
    w.append('<graphml xmlns="http://graphml.graphdrawing.org/xmlns" '
             'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
             'xsi:schemaLocation="http://graphml.graphdrawing.org/xmlns '
             'http://graphml.graphdrawing.org/xmlns/1.0/graphml.xsd">')
    for k, t in NODE_KEYS:
        w.append(f'  <key id="n_{k}" for="node" attr.name="{k}" attr.type="{t}"/>')
    for k, t in EDGE_KEYS:
        w.append(f'  <key id="e_{k}" for="edge" attr.name="{k}" attr.type="{t}"/>')
    w.append('  <graph id="cartographer" edgedefault="directed">')
    for p in sorted(nodes):
        r = g.nodes[p]
        w.append(f"    <node id={quoteattr(p)}>")
        for k, _ in NODE_KEYS:
            v = r.get(k)
            if v is not None:
                w.append(f'      <data key="n_{k}">{escape(str(v))}</data>')
        w.append("    </node>")
    for i, e in enumerate(edges):
        m = e["metadata"]
        w.append(f'    <edge id="e{i}" source={quoteattr(e["source"])} target={quoteattr(e["target"])}>')
        vals = {"relation": e["relation"], **m, "evidence": json.dumps(m.get("evidence") or [])}
        for k, _ in EDGE_KEYS:
            v = vals.get(k)
            if v is not None:
                w.append(f'      <data key="e_{k}">{escape(str(v))}</data>')
        w.append("    </edge>")
    w.append("  </graph>")
    w.append("</graphml>")
    with open(out, "w") as fh:
        fh.write("\n".join(w) + "\n")
    return len(nodes), len(edges)
