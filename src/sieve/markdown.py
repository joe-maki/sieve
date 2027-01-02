"""Split a markdown document into sections: (breadcrumb, title, line, text).

A section starts at a heading (`#` to `######`) or at a line that is only bold text (`**Like this**`),
and runs to the next one. Bold-line sections nest under the heading above them. Text before the first
heading is kept as a "(top)" section. Lines inside ``` or ~~~ fences and YAML front matter are never
headings. Breadcrumbs join the titles of enclosing sections with " > ".

The splitting rules follow PageIndex's markdown mode (github.com/VectifyAI/PageIndex), which this
replaces, with three repairs: the text before the first heading is kept, bold lines nest instead of
becoming top-level headings, and ~~~ fences and front matter are respected.
"""
import re

_HEADER = re.compile(r"^(#{1,6})\s+(.+)$")
_BOLD = re.compile(r"^\*\*(.+?)\*\*\s*$")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")


def _non_heading_lines(lines):
    """Line numbers (1-based) inside ~~~ fences or the front-matter block."""
    skip, fence = set(), False
    for i, line in enumerate(lines, 1):
        if line.strip().startswith("~~~"):
            fence = not fence
            skip.add(i)
        elif fence:
            skip.add(i)
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 2):
            if line.strip() == "---":
                skip.update(range(1, i + 1))
                break
    return skip


def sections(text):
    """[(breadcrumb, title, line, text)] in document order."""
    lines = text.split("\n")
    skip = _non_heading_lines(lines)
    nodes, in_code = [], False             # [title, line, level, is_hash_heading]
    for n, line in enumerate(lines, 1):
        s = line.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if not s or in_code or n in skip:
            continue
        m = _HEADER.match(s)
        if m:
            nodes.append([m.group(2).strip(), n, len(m.group(1)), True])
            continue
        b = _BOLD.match(s)
        if b and b.group(1).strip():
            nodes.append([b.group(1).strip(), n, 1, False])
    last = 0
    for node in nodes:                     # a bold line sits one level under the heading above it
        if node[3]:
            last = node[2]
        else:
            node[2] = last + 1
    if not nodes or nodes[0][1] > 1:
        nodes.insert(0, ["(top)", 1, 99, False])
    out, stack = [], []                    # stack of (title, level) for the breadcrumb
    for i, (title, line, level, _) in enumerate(nodes):
        end = nodes[i + 1][1] - 1 if i + 1 < len(nodes) else len(lines)
        body = "\n".join(lines[line - 1:end]).strip()
        while stack and stack[-1][1] >= level:
            stack.pop()
        out.append((" > ".join(t for t, _ in stack), title, line, body))
        stack.append((title, level))
    return out


def chunk_tables(secs, chunk_rows=10, min_rows=13):
    """Split large GFM pipe tables (>= min_rows data rows) into header-repeating row chunks.

    Sections without qualifying tables are returned unchanged. Fenced code blocks (``` or ~~~)
    are never treated as tables.
    """
    out = []
    for crumb, title, start_line, body in secs:
        lines = body.split("\n")
        n = len(lines)
        fence = None
        i = 0
        seg_start = 0
        parts = []
        split_any = False
        while i < n:
            s = lines[i].strip()
            if s.startswith(("```", "~~~")):
                marker = s[:3]
                if fence is None:
                    fence = marker
                elif fence == marker:
                    fence = None
                i += 1
                continue
            if (
                fence is None
                and "|" in lines[i]
                and i + 1 < n
                and _MD_TABLE_SEP_RE.match(lines[i + 1])
            ):
                j = i + 2
                while j < n:
                    sj = lines[j].strip()
                    if not sj or sj.startswith(("```", "~~~")) or "|" not in lines[j]:
                        break
                    j += 1
                data_rows = lines[i + 2:j]
                if len(data_rows) >= min_rows:
                    split_any = True
                    prefix = lines[seg_start:i]
                    nonempty_pre = [ln.strip() for ln in prefix if ln.strip()]
                    if nonempty_pre:
                        first_pre_idx = next(k for k in range(seg_start, i) if lines[k].strip())
                        is_lone_heading = (
                            seg_start == 0
                            and len(nonempty_pre) == 1
                            and (bool(_HEADER.match(nonempty_pre[0])) or bool(_BOLD.match(nonempty_pre[0])))
                        )
                        if not is_lone_heading:
                            pre_text = "\n".join(prefix).strip()
                            pre_title = title if seg_start == 0 else f"{title} · cont."
                            parts.append((crumb, pre_title, start_line + first_pre_idx, pre_text))
                    header_line = lines[i]
                    sep_line = lines[i + 1]
                    for offset in range(0, len(data_rows), chunk_rows):
                        sl = data_rows[offset:offset + chunk_rows]
                        r_start = offset + 1
                        r_end = offset + len(sl)
                        chunk_line = start_line + (i + 2 + offset)
                        chunk_body = "\n".join([header_line, sep_line] + sl)
                        parts.append((crumb, f"{title} · rows {r_start}-{r_end}", chunk_line, chunk_body))
                    seg_start = j
                    i = j
                    continue
                i = j
                continue
            i += 1
        if not split_any:
            out.append((crumb, title, start_line, body))
            continue
        if seg_start < n:
            trail = lines[seg_start:]
            if any(ln.strip() for ln in trail):
                first_tr_idx = next(k for k in range(seg_start, n) if lines[k].strip())
                parts.append((crumb, f"{title} · cont.", start_line + first_tr_idx, "\n".join(trail).strip()))
        out.extend(parts)
    return out
