"""Sections for every indexed format: [(breadcrumb, title, line, text)].

Markdown follows markdown.py. Other formats get sections that suit them:
  HTML           h1-h6 headings start sections; script/style/head are dropped; tags become text
  YAML           one section per top-level key
  TOML           one section per [table] (keys before the first table form a "(top)" section)
  JSON           one section per top-level key (or per block of list items), flattened to "a.b.c: value" lines
                 so names and numbers are searchable; line numbers point at the key in the file
  plain text     markdown rules, then any section over WINDOW lines is split into WINDOW-line blocks
"""
import json, os, re
from html.parser import HTMLParser

from .markdown import sections as md_sections

WINDOW = 80
MARKDOWN = {".md", ".markdown"}


MAX_CHARS = 20000


def _windows(secs, lines_total):
    """Split long sections into WINDOW-line blocks, and any block over MAX_CHARS into character pieces
    (a one-line JSON value can be megabytes), so a hit points somewhere useful and snippets stay cheap."""
    out = []
    for crumb, title, line, body in secs:
        rows = body.split("\n")
        blocks = [(title, line, body)] if len(rows) <= WINDOW * 1.5 else [
            (f"{title} · lines {line + k}-{min(line + k + WINDOW - 1, line + len(rows) - 1)}", line + k,
             "\n".join(rows[k:k + WINDOW]).strip()) for k in range(0, len(rows), WINDOW)]
        for t, ln, b in blocks:
            if len(b) <= MAX_CHARS:
                out.append((crumb, t, ln, b))
            else:
                for j in range(0, len(b), MAX_CHARS):
                    out.append((crumb, f"{t} · part {j // MAX_CHARS + 1}", ln, b[j:j + MAX_CHARS]))
    return out


def _merge_small(secs):
    """Join consecutive small keyed sections (JSON / YAML / TOML keys) into blocks of about WINDOW lines,
    so a file with thousands of tiny keys doesn't become thousands of sections."""
    out, cur = [], None
    for crumb, title, line, body in secs:
        n = body.count("\n") + 1
        if cur and cur[4] + n <= WINDOW:
            cur[1].append(title)
            cur[3] += "\n" + body
            cur[4] += n
        else:
            if cur:
                out.append(cur)
            cur = [crumb, [title], line, body, n]
    if cur:
        out.append(cur)
    return [(c, t[0] if len(t) == 1 else f"{t[0]} … {t[-1]} ({len(t)} keys)", ln, b) for c, t, ln, b, _ in out]


class _HTML(HTMLParser):
    SKIP = {"script", "style", "head", "noscript", "svg", "template"}
    HEADS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
    BLOCK = {"p", "div", "li", "tr", "br", "section", "article", "table", "ul", "ol", "pre", "blockquote",
             "dt", "dd", "figcaption", "header", "footer", "main", "nav", "aside"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.heading, self.title_buf, self.title_line = 0, None, [], 1
        self.nodes = []                       # [title, line, level, [text parts]]
        self.cur = ["(top)", 1, 99, []]
        self.page_title, self.in_title = None, False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.HEADS and not self.skip:
            self.heading, self.title_buf, self.title_line = self.HEADS[tag], [], self.getpos()[0]
        elif tag in self.BLOCK:
            self.cur[3].append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.HEADS and self.heading:
            title = " ".join("".join(self.title_buf).split()) or tag
            self.nodes.append(self.cur)
            self.cur = [title, self.title_line, self.heading, [title, "\n"]]
            self.heading = None

    def handle_data(self, data):
        if self.in_title and not self.page_title and data.strip():
            self.page_title = " ".join(data.split())
        if self.skip:
            return
        if self.heading:
            self.title_buf.append(data)
        else:
            self.cur[3].append(data)


def html_sections(text):
    p = _HTML()
    try:
        p.feed(text)
        p.close()
    except Exception:                          # malformed markup: keep what was parsed
        pass
    nodes = p.nodes + [p.cur]
    if p.page_title and nodes and nodes[0][0] == "(top)":
        nodes[0][0] = p.page_title
    out, stack = [], []
    for title, line, level, parts in nodes:
        body = re.sub(r"\n\s*\n+", "\n", "".join(parts)).strip()
        if title == "(top)" and not body:
            continue
        while stack and stack[-1][1] >= level:
            stack.pop()
        out.append((" > ".join(t for t, _ in stack), title, line, body))
        stack.append((title, level))
    return _windows(out, len(text.split("\n"))) or [("", "(top)", 1, "")]


def _keyed(lines, starts):
    """Sections from (line index, title) starts over raw lines."""
    out = []
    if not starts or starts[0][0] > 0:
        starts = [(0, "(top)")] + starts
    for i, (a, title) in enumerate(starts):
        b = starts[i + 1][0] if i + 1 < len(starts) else len(lines)
        body = "\n".join(lines[a:b]).strip()
        if body:
            out.append(("", title, a + 1, body))
    return out


def yaml_sections(text):
    lines = text.split("\n")
    starts = [(i, m.group(1).strip("'\"")) for i, l in enumerate(lines)
              for m in [re.match(r"^([A-Za-z0-9_\"'][^:#\n]*?)\s*:(?:\s|$)", l)] if m]
    return _windows(_merge_small(_keyed(lines, starts)), len(lines))


def toml_sections(text):
    lines = text.split("\n")
    starts = [(i, m.group(1).strip()) for i, l in enumerate(lines) for m in [re.match(r"^\s*\[\[?([^\]]+)\]\]?\s*$", l)] if m]
    return _windows(_merge_small(_keyed(lines, starts)), len(lines))


def _flatten(v, prefix, out, limit=4000):
    if len(out) >= limit:
        return
    if isinstance(v, dict):
        for k, x in v.items():
            _flatten(x, f"{prefix}.{k}" if prefix else str(k), out, limit)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _flatten(x, f"{prefix}[{i}]", out, limit)
    else:
        out.append(f"{prefix}: {v}")


def json_sections(text):
    try:
        data = json.loads(text)
    except ValueError:
        return _windows(md_sections(text), 0)
    lines = text.split("\n")

    def line_of(key):
        pat = json.dumps(key)
        return next((i + 1 for i, l in enumerate(lines) if pat in l), 1)
    out = []
    if isinstance(data, dict):
        for k, v in data.items():
            flat = []
            _flatten(v, str(k), flat)
            out.append(("", str(k), line_of(str(k)), "\n".join(flat)))
    elif isinstance(data, list):
        for a in range(0, len(data), 25):
            flat = []
            for i, x in enumerate(data[a:a + 25], a):
                _flatten(x, f"[{i}]", flat)
            out.append(("", f"items {a}-{min(a + 24, len(data) - 1)}", 1, "\n".join(flat)))
    else:
        out.append(("", "(top)", 1, str(data)))
    return _windows(_merge_small(out), len(lines)) or [("", "(top)", 1, "")]


def doc_sections(path, text):
    ext = os.path.splitext(path)[1].lower()
    if ext in MARKDOWN:
        return md_sections(text)
    if ext in (".html", ".htm"):
        return html_sections(text)
    if ext in (".yaml", ".yml"):
        return yaml_sections(text)
    if ext == ".toml":
        return toml_sections(text)
    if ext == ".json":
        return json_sections(text)
    return _windows(md_sections(text), 0)
