"""Pure-Python sensitive-term scanner (stdlib only; caller-injected vocabulary).

No project-specific terms live in this module or its defaults. Callers supply
tokens/patterns/allowlists via config (`sensitive_terms`), a JSON or line-based
file (`--terms-file`), or CLI flags (`--term`, `--pattern`, `--allow`).
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Iterable, Optional, Pattern, Sequence, Union

_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "build", "dist"})
_MAX_BYTES = 2_000_000
_HUNK_RE = re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@")


@dataclass(frozen=True)
class ScanRule:
    """Caller-configured token/regex scanning rule."""

    rule_id: str
    severity: str = "error"
    tokens: tuple[str, ...] = ()
    pattern: Optional[Union[str, Pattern[str]]] = None
    message: str = ""


@dataclass(frozen=True)
class ScanHit:
    """A single sensitive-term match."""

    rule_id: str
    severity: str
    message: str
    path: str = ""
    line: int = 0


def scan_text(
    text: str,
    rules: Sequence[ScanRule],
    allow: Iterable[str] = (),
    *,
    path: str = "",
) -> list[ScanHit]:
    """Scan text against token and regex rules, honoring case-insensitive allowlist."""
    if not text or not rules:
        return []

    allowed_lower = {str(item).lower() for item in allow if item}
    lowered = text.lower()
    hits: list[ScanHit] = []

    for rule in rules:
        for token in rule.tokens:
            if not token:
                continue
            tok_lower = token.lower()
            if tok_lower in allowed_lower:
                continue
            pos = 0
            while True:
                idx = lowered.find(tok_lower, pos)
                if idx == -1:
                    break
                line_no = text.count("\n", 0, idx) + 1
                msg = rule.message or f"matched sensitive token {token!r}"
                hits.append(ScanHit(rule.rule_id, rule.severity, msg, path, line_no))
                pos = idx + len(tok_lower)

        if rule.pattern is not None:
            compiled = re.compile(rule.pattern) if isinstance(rule.pattern, str) else rule.pattern
            for match in compiled.finditer(text):
                matched = match.group(0)
                if matched.lower() in allowed_lower:
                    continue
                line_no = text.count("\n", 0, match.start()) + 1
                msg = rule.message or f"matched sensitive pattern {matched!r}"
                hits.append(ScanHit(rule.rule_id, rule.severity, msg, path, line_no))

    return hits


def rules_from_spec(spec: Optional[dict]) -> tuple[list[ScanRule], set[str]]:
    """Build (rules, allowset) from a dict `{tokens: [...], patterns: [...], allow: [...]}`."""
    data = spec if isinstance(spec, dict) else {}
    tokens = tuple(str(t) for t in (data.get("tokens") or []) if str(t))
    patterns = [str(p) for p in (data.get("patterns") or []) if str(p)]
    allow = {str(a).lower() for a in (data.get("allow") or []) if str(a)}

    rules: list[ScanRule] = []
    if tokens:
        rules.append(ScanRule("sensitive.token", "error", tokens=tokens))
    for i, pat in enumerate(patterns, 1):
        rules.append(ScanRule(f"sensitive.pattern.{i}", "error", pattern=pat))
    return rules, allow


def load_terms_file(path: Union[str, Path]) -> dict:
    """Load terms spec from a JSON file (`{tokens, patterns, allow}`) or plain newline-separated tokens file."""
    p = Path(path).expanduser()
    raw = p.read_text(encoding="utf-8")
    stripped = raw.strip()
    if stripped.startswith("{"):
        loaded = json.loads(stripped)
        if not isinstance(loaded, dict):
            raise ValueError(f"{p}: JSON terms file must be an object")
        return loaded
    tokens = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    return {"tokens": tokens, "patterns": [], "allow": []}


def _is_probably_binary(sample: bytes) -> bool:
    return b"\x00" in sample[:4096]


def scan_paths(
    paths: Sequence[Union[str, Path]],
    rules: Sequence[ScanRule],
    allow: Iterable[str] = (),
) -> list[ScanHit]:
    """Scan files or directories recursively, skipping VCS/caches, binaries, and files > 2MB."""
    hits: list[ScanHit] = []
    seen: set[str] = set()

    def _scan_file(fp: Path) -> None:
        key = str(fp.resolve())
        if key in seen:
            return
        seen.add(key)
        try:
            st = fp.stat()
            if st.st_size > _MAX_BYTES:
                return
            data = fp.read_bytes()
        except OSError:
            return
        if _is_probably_binary(data):
            return
        text = data.decode("utf-8", errors="replace")
        hits.extend(scan_text(text, rules, allow, path=str(fp)))

    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_file():
            _scan_file(p)
        elif p.is_dir():
            for dp, dn, fn in os.walk(p):
                dn[:] = [d for d in sorted(dn) if d not in _SKIP_DIRS]
                for name in sorted(fn):
                    _scan_file(Path(dp) / name)
    return hits


def scan_diff_text(
    diff_text: str,
    rules: Sequence[ScanRule],
    allow: Iterable[str] = (),
) -> list[ScanHit]:
    """Scan only added (`+`) lines of a unified diff, mapping hits back to (rel_path, line)."""
    hits: list[ScanHit] = []
    current_file: Optional[str] = None
    new_line = 0

    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                current_file = None
            elif target.startswith("b/"):
                current_file = target[2:]
            else:
                current_file = target
            continue

        hunk = _HUNK_RE.match(line)
        if hunk:
            new_line = int(hunk.group(1))
            continue

        if current_file is None:
            continue

        if line.startswith("+") and not line.startswith("+++"):
            line_hits = scan_text(line[1:], rules, allow, path=current_file)
            for h in line_hits:
                hits.append(ScanHit(h.rule_id, h.severity, h.message, current_file, new_line))
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
        elif line.startswith(" "):
            new_line += 1

    return hits


def scan_staged(
    cwd: Union[str, Path],
    rules: Sequence[ScanRule],
    allow: Iterable[str] = (),
) -> list[ScanHit]:
    """Run `git diff --cached -U0` in `cwd` and scan only staged added lines."""
    proc = subprocess.run(
        ["git", "diff", "--cached", "-U0"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git diff --cached failed (exit {proc.returncode})")
    return scan_diff_text(proc.stdout, rules, allow)
