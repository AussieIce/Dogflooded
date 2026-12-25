#!/usr/bin/env python3
"""vibe_slice.py — Surgical Multi-Symbol & Line-Range Extractor.

Extract exact symbols (Class, Class.method, function, interface, type) or
line ranges across one or more files in a single call, with 1-indexed line
numbers ready for edit_file and optional import headers.

Zero third-party dependencies. Python 3.8+ compatible.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import os
import re
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402
import vibe_map as vm  # noqa: E402


# ---------------------------------------------------------------------------
# Target Parsing (Windows drive-letter safe)
# ---------------------------------------------------------------------------

_LINE_RANGE_RE = re.compile(r"^(.+?):(\d+)(?:-(\d+))?$")


def _split_focus(sym_str: str) -> Tuple[str, List[str]]:
    if "?" not in sym_str:
        return sym_str.strip(), []
    base, raw_f = sym_str.split("?", 1)
    terms = [t.strip() for t in re.split(r"[,|+\s]+", raw_f.strip()) if t.strip()]
    return base.strip(), terms


def parse_target(spec: str) -> Dict[str, Any]:
    """Parse a target specification into file/symbol/range/focus components."""
    spec = spec.strip()
    if spec.startswith("::"):
        sym_clean, focus = _split_focus(spec[2:])
        return {"mode": "global_symbol", "file": None, "symbol": sym_clean, "focus": focus}
    if "::" in spec:
        file_part, sym_part = spec.split("::", 1)
        sym_clean, focus = _split_focus(sym_part)
        return {"mode": "file_symbol", "file": file_part.strip(), "symbol": sym_clean, "focus": focus}
    m = _LINE_RANGE_RE.match(spec)
    if m:
        file_part = m.group(1).strip()
        # Guard against bare Windows drive letter like "C:"
        if len(file_part) > 1:
            start = int(m.group(2))
            end = int(m.group(3)) if m.group(3) else start
            if end < start:
                start, end = end, start
            return {"mode": "line_range", "file": file_part, "start": start, "end": end, "focus": []}
    return {"mode": "file", "file": spec, "focus": []}


def resolve_file_path(file_str: str, root: Path) -> Optional[Path]:
    p = Path(file_str)
    if p.is_absolute():
        if p.is_symlink() and not vc.is_safe_path(root, p):
            return None
        if p.is_file():
            resolved = p.resolve()
            try:
                p.relative_to(root.resolve())
                if not vc.is_safe_path(root, resolved):
                    return None
            except ValueError:
                pass
            return resolved
        return None
    raw_cand = root / p
    if raw_cand.exists() or raw_cand.is_symlink():
        cand = raw_cand.resolve()
        if not vc.is_safe_path(root, cand):
            return None
        if cand.is_file():
            return cand
        return None
    raw_cwd = Path.cwd() / p
    if raw_cwd.exists() or raw_cwd.is_symlink():
        cand_cwd = raw_cwd.resolve()
        if not vc.is_safe_path(root, cand_cwd):
            return None
        if cand_cwd.is_file():
            return cand_cwd
    return None


# ---------------------------------------------------------------------------
# Import Header Extraction
# ---------------------------------------------------------------------------

def extract_import_lines(path: Path, text: str, lines: List[str], max_import_lines: int = 35) -> List[Tuple[int, str]]:
    """Extract top-level import lines (1-indexed) for a file."""
    lang = vc.detect_language(path)
    spans: List[Tuple[int, int]] = []

    if lang == "python":
        try:
            tree = ast.parse(text)
            for node in tree.body:
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    s = getattr(node, "lineno", 1)
                    e = vm._node_end_lineno(node, s)
                    spans.append((s, e))
        except SyntaxError:
            for idx, line in enumerate(lines[:120]):
                if re.match(r"^\s*(?:import |from .+ import )", line):
                    spans.append((idx + 1, idx + 1))
    elif lang in ("typescript", "tsx", "javascript", "jsx", "vue", "svelte"):
        i = 0
        limit = min(len(lines), 160)
        while i < limit:
            stripped = lines[i].strip()
            if re.match(r"^(?:import\b|const\s+.*=\s*require\s*\(|let\s+.*=\s*require\s*\(|var\s+.*=\s*require\s*\()", stripped):
                start = i + 1
                end = start
                if stripped.startswith("import") and "from" not in stripped and ";" not in stripped and "{" in stripped:
                    j = i + 1
                    while j < limit and j < i + 25:
                        end = j + 1
                        if "from" in lines[j] or ";" in lines[j]:
                            break
                        j += 1
                    i = end
                else:
                    i += 1
                spans.append((start, end))
                continue
            i += 1
    elif lang == "go":
        in_block = False
        for idx, line in enumerate(lines[:120]):
            st = line.strip()
            if st.startswith("import ("):
                in_block = True
                spans.append((idx + 1, idx + 1))
            elif in_block:
                spans.append((idx + 1, idx + 1))
                if st.startswith(")"):
                    in_block = False
            elif st.startswith('import "'):
                spans.append((idx + 1, idx + 1))
    elif lang == "rust":
        for idx, line in enumerate(lines[:120]):
            if re.match(r"^\s*(?:pub\s+)?(?:use |mod |extern crate )", line):
                spans.append((idx + 1, idx + 1))
    elif lang in ("dart", "java", "csharp", "kotlin", "swift", "cpp", "c"):
        for idx, line in enumerate(lines[:120]):
            if re.match(r"^\s*(?:import |using |#include |package )", line):
                spans.append((idx + 1, idx + 1))
    elif lang in ("lua", "luau"):
        for idx, line in enumerate(lines[:100]):
            if "require(" in line or "require '" in line or 'require "' in line:
                spans.append((idx + 1, idx + 1))

    result: List[Tuple[int, str]] = []
    seen_ln: Set[int] = set()
    for s, e in spans:
        for ln, txt in vc.safe_slice_lines(lines, s, e):
            if ln not in seen_ln:
                seen_ln.add(ln)
                result.append((ln, txt))
                if len(result) >= max_import_lines:
                    return result
    return result


# ---------------------------------------------------------------------------
# Symbol Resolution (AST + Polyglot + Repo Index)
# ---------------------------------------------------------------------------

def _flatten_symbols(symbols: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    flat: List[Dict[str, Any]] = []
    for s in symbols:
        flat.append(s)
        for ch in s.get("children", []):
            flat.append(ch)
    return flat


def _find_py_symbol_deep(text: str, query: str) -> List[Dict[str, Any]]:
    """Deep AST fallback for Python (catches any constant, nested fn, or dotted qualname)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    matches: List[Dict[str, Any]] = []
    want_dotted = "." in query

    def _visit(body: List[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                qn = "{}.{}".format(prefix, node.name) if prefix else node.name
                if qn == query or (not want_dotted and node.name == query):
                    matches.append({
                        "kind": "class",
                        "name": node.name,
                        "qualname": qn,
                        "start": vm._node_start_lineno(node),
                        "end": vm._node_end_lineno(node, node.lineno),
                    })
                _visit(node.body, qn)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qn = "{}.{}".format(prefix, node.name) if prefix else node.name
                if qn == query or (not want_dotted and node.name == query):
                    matches.append({
                        "kind": "method" if prefix else "fn",
                        "name": node.name,
                        "qualname": qn,
                        "start": vm._node_start_lineno(node),
                        "end": vm._node_end_lineno(node, node.lineno),
                    })
                _visit(node.body, qn)
            elif not prefix and isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = list(node.targets) if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name) and t.id == query:
                        ln = getattr(node, "lineno", 1)
                        matches.append({
                            "kind": "const",
                            "name": t.id,
                            "qualname": t.id,
                            "start": ln,
                            "end": vm._node_end_lineno(node, ln),
                        })

    _visit(tree.body)
    return matches


def _find_regex_symbol_fallback(lines: List[str], lang: str, query: str) -> List[Dict[str, Any]]:
    """Fallback declaration search for any symbol missed by primary parser."""
    leaf = query.split(".")[-1]
    escaped = re.escape(leaf)
    pat = re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:local\s+)?"
        r"(?:function|class|interface|type|enum|struct|trait|const|let|var|fn|func|def)\s+"
        + escaped + r"\b"
    )
    matches: List[Dict[str, Any]] = []
    for idx, line in enumerate(lines):
        if pat.match(line):
            if lang == "python":
                end = vm.find_indent_block_end(lines, idx)
            elif lang in ("lua", "luau"):
                end = vm.find_lua_block_end(lines, idx)
            else:
                end = vm.find_brace_block_end(lines, idx)
            matches.append({
                "kind": "symbol",
                "name": leaf,
                "qualname": query,
                "start": idx + 1,
                "end": end,
            })
            break
    return matches


def find_symbol_in_file(path: Path, root: Path, text: str, query: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Find matching symbol(s) inside a file; also returns all known symbol names for suggestions."""
    rec = vm.parse_file_symbols(path, root, text=text)
    flat = _flatten_symbols(rec["symbols"]) if rec else []
    available = [s["qualname"] for s in flat]

    # 1. Exact qualname match
    exact_q = [s for s in flat if s["qualname"] == query]
    if exact_q:
        return exact_q, available

    # 2. Exact leaf name match
    exact_n = [s for s in flat if s["name"] == query]
    if exact_n:
        return exact_n, available

    # 3. Deep Python AST lookup (catches constants beyond cap / nested functions)
    lang = vc.detect_language(path)
    if lang == "python":
        deep = _find_py_symbol_deep(text, query)
        if deep:
            return deep, available

    # 4. Case-insensitive qualname or name match
    ql = query.lower()
    ci = [s for s in flat if s["qualname"].lower() == ql or s["name"].lower() == ql]
    if ci:
        return ci, available

    # 5. Suffix dotted match (e.g. ".method")
    suf = [s for s in flat if s["qualname"].lower().endswith("." + ql)]
    if suf:
        return suf, available

    # 6. Regex fallback
    fb = _find_regex_symbol_fallback(text.splitlines(), lang, query)
    if fb:
        return fb, available

    return [], available


def locate_global_symbol(root: Path, query: str) -> List[Tuple[Path, Dict[str, Any]]]:
    """Locate ::SymbolName across the repository using .vibe/index.json or fast scan."""
    hits: List[Tuple[Path, Dict[str, Any]]] = []
    ql = query.lower()

    def _match_record(rel_path: str, syms: List[Dict[str, Any]], score_tier: int) -> List[Tuple[int, Path, Dict[str, Any]]]:
        found: List[Tuple[int, Path, Dict[str, Any]]] = []
        full_p = (root / rel_path).resolve()
        if not full_p.is_file():
            return found
        for s in _flatten_symbols(syms):
            if s["qualname"] == query:
                found.append((0 + score_tier, full_p, s))
            elif s["name"] == query:
                found.append((1 + score_tier, full_p, s))
            elif s["qualname"].lower() == ql or s["name"].lower() == ql:
                found.append((2 + score_tier, full_p, s))
        return found

    ranked: List[Tuple[int, Path, Dict[str, Any]]] = []
    idx = vm.load_index(root)
    if idx and isinstance(idx.get("files"), dict):
        for rel_path, rec in idx["files"].items():
            ranked.extend(_match_record(rel_path, rec.get("symbols", []), 0))

    if not ranked:
        # Live scan across repo
        for fpath in vc.iter_source_files(root):
            rec = vm.parse_file_symbols(fpath, root)
            if rec:
                ranked.extend(_match_record(rec["path"], rec.get("symbols", []), 0))

    # Re-verify boundaries on disk for top candidates in case index is slightly stale
    ranked.sort(key=lambda x: (x[0], str(x[1]), x[2]["start"]))
    seen_keys: Set[Tuple[Path, str, int]] = set()
    for _, fpath, sym in ranked:
        key = (fpath, sym["qualname"], sym["start"])
        if key not in seen_keys:
            seen_keys.add(key)
            hits.append((fpath, sym))
        if len(hits) >= 10:
            break
    return hits


# ---------------------------------------------------------------------------
# Output Formatting
# ---------------------------------------------------------------------------
# Rendering & Minification
# ---------------------------------------------------------------------------

_HASH_COMMENT_LANGS: Set[str] = {
    "python", "ruby", "shell", "powershell", "yaml", "toml",
    "php", "perl", "r", "makefile", "dockerfile",
}
_SLASH_COMMENT_LANGS: Set[str] = {
    "typescript", "tsx", "javascript", "jsx", "rust", "go",
    "java", "kotlin", "csharp", "cpp", "c", "php", "swift",
    "dart", "scss",
}
_BLOCK_COMMENT_LANGS: Set[str] = _SLASH_COMMENT_LANGS | {"css", "sql"}

_HASH_PRAGMA_RE = re.compile(
    r"^#\s*(?:type\s*:|noqa\b|pragma\s*:|pylint\s*:|mypy\s*:|pyright\s*:|"
    r"fmt\s*:|isort\s*:|ruff\s*:|coding\s*[:=]|-\*-\s*coding)",
    re.IGNORECASE,
)
_SLASH_PRAGMA_RE = re.compile(
    r"^(?://|/\*)\s*(?:@ts-|eslint-|prettier-ignore|nolint|noinspection|pragma\b|go:|SAFETY:)",
    re.IGNORECASE,
)
_CRITICAL_COMMENT_RE = re.compile(
    r"\b(?:WARNING|IMPORTANT|INVARIANT|DO\s+NOT|CAUTION|SECURITY|CRITICAL|HACK|FIXME|BUG|vibe-ignore)\b",
    re.IGNORECASE,
)


def _analyze_python_minify(text: str) -> Tuple[Dict[int, int], Set[int]]:
    """Return (docstring_line_to_start, multiline_str_inner_lines) for Python."""
    line_to_doc_start: Dict[int, int] = {}
    multiline_str_inner: Set[int] = set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return line_to_doc_start, multiline_str_inner

    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body:
                first = body[0]
                if (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)
                ):
                    start_ln = getattr(first, "lineno", None)
                    end_ln = getattr(first, "end_lineno", None)
                    if start_ln is not None and end_ln is not None and (end_ln - start_ln + 1) > 2:
                        for dln in range(start_ln, end_ln + 1):
                            line_to_doc_start[dln] = start_ln
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            start_ln = getattr(node, "lineno", None)
            end_ln = getattr(node, "end_lineno", None)
            if start_ln is not None and end_ln is not None and end_ln > start_ln:
                for sln in range(start_ln + 1, end_ln + 1):
                    multiline_str_inner.add(sln)

    return line_to_doc_start, multiline_str_inner


def _analyze_block_comments(lines: List[str]) -> Set[int]:
    """Identify 1-indexed line numbers that are pure full-line /* ... */ comments."""
    pure_block_lines: Set[int] = set()
    in_block = False
    keep_current_block = False
    pending_block: List[int] = []

    for idx, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if in_block:
            if _CRITICAL_COMMENT_RE.search(stripped):
                keep_current_block = True
            if "*/" in raw:
                after = raw.split("*/", 1)[1].strip()
                if not keep_current_block and after == "":
                    pending_block.append(idx)
                    pure_block_lines.update(pending_block)
                elif not keep_current_block:
                    pure_block_lines.update(pending_block)
                pending_block = []
                in_block = False
                keep_current_block = False
            else:
                if not keep_current_block:
                    pending_block.append(idx)
            continue

        if stripped.startswith("/*"):
            is_keep = bool(_SLASH_PRAGMA_RE.match(stripped) or _CRITICAL_COMMENT_RE.search(stripped))
            if "*/" in stripped[2:]:
                if not is_keep:
                    after = stripped[2:].split("*/", 1)[1].strip()
                    if after == "":
                        pure_block_lines.add(idx)
            else:
                in_block = True
                keep_current_block = is_keep
                pending_block = [] if is_keep else [idx]

    if pending_block and not keep_current_block:
        pure_block_lines.update(pending_block)

    return pure_block_lines


_CONTROL_FLOW_TOKS = (
    "def ", "class ", "async ", "function ", "=>", "return ", "return;",
    "if ", "if(", "elif ", "else:", "else {", "for ", "for(", "while ", "while(",
    "switch ", "try:", "try {", "except ", "catch ", "import ", "export ",
)


def _analyze_python_large_literals(text: str, min_lines: int = 10) -> List[Tuple[int, int]]:
    """Return outermost non-overlapping (start_line, end_line) spans of Python data literals >= min_lines."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []

    raw_spans: List[Tuple[int, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Dict, ast.Set, ast.Tuple)):
            s = getattr(node, "lineno", None)
            e = getattr(node, "end_lineno", None)
            if s and e and (e - s + 1) >= min_lines:
                raw_spans.append((s, e))
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            s = getattr(node, "lineno", None)
            e = getattr(node, "end_lineno", None)
            if s and e and (e - s + 1) >= min_lines:
                raw_spans.append((s, e))

    raw_spans.sort(key=lambda r: (r[0], -r[1]))
    outer: List[Tuple[int, int]] = []
    last_end = 0
    for s, e in raw_spans:
        if s > last_end:
            outer.append((s, e))
            last_end = e
    return outer


def _analyze_generic_large_literals(lines: List[str], min_lines: int = 12) -> List[Tuple[int, int]]:
    """Return (start_line, end_line) spans of >= min_lines pure-data literal blocks in JS/TS/JSON/etc."""
    spans: List[Tuple[int, int]] = []
    run_start: Optional[int] = None
    depth = 0
    for idx, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        opens = raw.count("[") + raw.count("{")
        closes = raw.count("]") + raw.count("}")
        has_code = any(tok in stripped for tok in _CONTROL_FLOW_TOKS)
        if depth > 0 and not has_code:
            if run_start is None:
                run_start = idx - 1 if idx > 1 else idx
        else:
            if run_start is not None and (idx - 1 - run_start + 1) >= min_lines:
                spans.append((run_start, idx - 1))
            run_start = None
        depth = max(0, depth + opens - closes)
        if depth == 0 and run_start is not None:
            if (idx - run_start + 1) >= min_lines:
                spans.append((run_start, idx))
            run_start = None
    if run_start is not None and (len(lines) - run_start + 1) >= min_lines:
        spans.append((run_start, len(lines)))
    return spans


def fold_literal_pairs(
    pairs: List[Tuple[int, str]],
    spans: List[Tuple[int, int]],
    rel_path: str,
    comment_prefix: str = "#",
) -> List[Tuple[int, str]]:
    """Collapse interior lines of large data literals while keeping head (2L) + tail (1L)."""
    if not pairs or not spans:
        return pairs
    out: List[Tuple[int, str]] = []
    emitted_span: Set[Tuple[int, int]] = set()
    for ln, txt in pairs:
        matched: Optional[Tuple[int, int]] = None
        for s, e in spans:
            if (s + 2) <= ln <= (e - 1):
                matched = (s, e)
                break
        if matched is None:
            out.append((ln, txt))
            continue
        if matched not in emitted_span:
            emitted_span.add(matched)
            s, e = matched
            folded_n = max(1, (e - 1) - (s + 2) + 1)
            indent = txt[: len(txt) - len(txt.lstrip(" \t"))]
            marker = "{}... {} [{} literal lines L{}-{} folded; slice {}:{}-{} without skeleton to expand]".format(
                indent, comment_prefix, folded_n, s + 2, e - 1, rel_path, s, e
            )
            out.append((s + 2, marker))
    return out


def _span_sha12(lines: List[str], start_1idx: int, end_1idx: int) -> str:
    s = max(1, start_1idx)
    e = min(len(lines), end_1idx)
    canonical = "\n".join(lines[s - 1 : e])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def minify_pairs(
    pairs: List[Tuple[int, str]],
    lang: str,
    py_analysis: Optional[Tuple[Dict[int, int], Set[int]]] = None,
    block_comment_lines: Optional[Set[int]] = None,
) -> List[Tuple[int, str]]:
    """Strip pure comments, trim >2-line Python docstrings, collapse blank runs.

    Preserves exact original 1-indexed line numbers, shebangs, pragmas, and inline code.
    """
    if not pairs:
        return []

    line_to_doc_start: Dict[int, int] = py_analysis[0] if py_analysis else {}
    multiline_str_inner: Set[int] = py_analysis[1] if py_analysis else set()
    block_lines: Set[int] = block_comment_lines or set()

    emitted_docs: Set[int] = set()
    out: List[Tuple[int, str]] = []
    prev_blank = False

    for ln, txt in pairs:
        # 1. Trim >2-line Python docstrings into a single """...""" marker
        if lang == "python" and ln in line_to_doc_start:
            doc_start = line_to_doc_start[ln]
            if doc_start not in emitted_docs:
                emitted_docs.add(doc_start)
                indent = txt[: len(txt) - len(txt.lstrip(" \t"))]
                out.append((ln, indent + '"""..."""'))
                prev_blank = False
            continue

        # 2. Strip pure full-line block comments (/* ... */), preserving critical comments
        if ln in block_lines and not _CRITICAL_COMMENT_RE.search(txt):
            continue

        stripped = txt.strip()

        # 3. Strip pure full-line # or // comments (preserving shebangs, pragmas & critical warnings)
        if stripped:
            if lang in _HASH_COMMENT_LANGS and stripped.startswith("#"):
                if (
                    not stripped.startswith("#!")
                    and not _HASH_PRAGMA_RE.match(stripped)
                    and not _CRITICAL_COMMENT_RE.search(stripped)
                    and ln not in multiline_str_inner
                ):
                    continue
            elif lang in _SLASH_COMMENT_LANGS and stripped.startswith("//"):
                if (
                    not _SLASH_PRAGMA_RE.match(stripped)
                    and not _CRITICAL_COMMENT_RE.search(stripped)
                ):
                    continue

        # 4. Drop blank lines in minified output (line numbers preserve structure)
        if stripped == "":
            continue
        prev_blank = False
        out.append((ln, txt.rstrip()))

    # 5. Dedent common leading indent & compress 4-space steps -> 1-space (preserves nesting)
    if out:
        indents = [len(t) - len(t.lstrip(" ")) for _, t in out if t.strip() and not t.startswith("\t")]
        base_indent = min(indents) if indents else 0
        compacted: List[Tuple[int, str]] = []
        for ln, t in out:
            if not t.startswith("\t"):
                lead = len(t) - len(t.lstrip(" "))
                rel_indent = max(0, lead - base_indent)
                step = 4 if rel_indent >= 4 and rel_indent % 4 == 0 else (2 if rel_indent >= 2 and rel_indent % 2 == 0 else 1)
                new_lead = rel_indent // step
                t = (" " * new_lead) + t.lstrip(" ")
            compacted.append((ln, t))
        out = compacted

    return out


def _format_numbered(
    pairs: List[Tuple[int, str]],
    max_lines: int,
    mark_gaps: bool = False,
    compact: bool = False,
) -> List[str]:
    if not pairs:
        return []
    max_ln = pairs[-1][0]
    width = max(4, len(str(max_ln)))
    fmt = "{}|{}" if compact else ("{:>" + str(width) + "d}| {}")

    def _render_chunk(chunk: List[Tuple[int, str]]) -> List[str]:
        lines_out: List[str] = []
        prev_ln: Optional[int] = None
        for ln, txt in chunk:
            if mark_gaps and prev_ln is not None:
                gap = ln - prev_ln - 1
                if compact:
                    if gap >= 3:
                        lines_out.append("...({}L)".format(gap))
                elif gap >= 1:
                    lines_out.append(" " * width + "| ... ({} omitted)".format(gap))
            lines_out.append(fmt.format(ln, txt))
            prev_ln = ln
        return lines_out

    if len(pairs) <= max_lines:
        return _render_chunk(pairs)

    head_n = max(10, int(max_lines * 0.72))
    tail_n = max(5, max_lines - head_n - 1)
    omitted = len(pairs) - head_n - tail_n
    out = _render_chunk(pairs[:head_n])
    out.append(" " * width + "| ... ({} lines omitted; pass --max-lines {} to expand) ...".format(omitted, len(pairs)))
    out.extend(_render_chunk(pairs[-tail_n:]))
    return out


def _suggest_names(query: str, available: List[str]) -> str:
    if not available:
        return "(no symbols parsed in file)"
    ql = query.lower()
    scored = sorted(
        available,
        key=lambda name: (
            0 if ql in name.lower() else 1,
            abs(len(name) - len(query)),
            name,
        ),
    )
    return "available: " + ", ".join(scored[:8])


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def _extract_py_doclines(text: str) -> Dict[Tuple[str, int], str]:
    """Map (qualname, lineno) -> 1-line summary docstring for Python classes/functions."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    docs: Dict[Tuple[str, int], str] = {}

    def _walk(body: List[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = "{}.{}".format(prefix, node.name) if prefix else node.name
                raw_doc = ast.get_docstring(node) or ""
                if raw_doc.strip():
                    first = raw_doc.strip().splitlines()[0].strip()
                    if len(first) > 96:
                        first = first[:93] + "..."
                    docs[(qname, int(getattr(node, "lineno", 0)))] = first
                if isinstance(node, ast.ClassDef):
                    _walk(node.body, qname)

    _walk(tree.body)
    return docs


def _render_signatures_block(
    fpath: Path,
    root_dir: Path,
    text: str,
    lines: List[str],
    rel: str,
    target_syms: Optional[List[Dict[str, Any]]] = None,
    line_span: Optional[Tuple[int, int]] = None,
    hdr_label: str = "",
) -> str:
    """Render ultra-compact AST typed signatures + line ranges + 1-line docstrings."""
    rec = vm.parse_file_symbols(fpath, root_dir, text=text) or {}
    py_docs = _extract_py_doclines(text) if fpath.suffix.lower() == ".py" else {}

    items: List[Tuple[int, Dict[str, Any]]] = []
    if target_syms is not None:
        for s in target_syms:
            items.append((0, s))
            for ch in s.get("children", []):
                items.append((1, ch))
    else:
        for s in rec.get("symbols", []):
            s_st, s_en = int(s.get("start", 1)), int(s.get("end", 1))
            if line_span is not None and (s_en < line_span[0] or s_st > line_span[1]):
                continue
            items.append((0, s))
            for ch in s.get("children", []):
                c_st, c_en = int(ch.get("start", 1)), int(ch.get("end", 1))
                if line_span is not None and (c_en < line_span[0] or c_st > line_span[1]):
                    continue
                items.append((1, ch))

    if line_span is not None:
        sha12 = _span_sha12(lines, line_span[0], min(len(lines), line_span[1]))
    elif target_syms and len(target_syms) == 1:
        sha12 = _span_sha12(lines, int(target_syms[0]["start"]), int(target_syms[0]["end"]))
    else:
        sha12 = _span_sha12(lines, 1, max(1, len(lines)))

    title = hdr_label or rel
    hdr = "=== {} [signatures | {} syms | sha256={}] ===".format(title, len(items), sha12)
    if not items:
        return hdr + "\n  (0 AST symbols in range)"

    body: List[str] = [hdr]
    for depth, s in items:
        st, en = int(s.get("start", 1)), int(s.get("end", 1))
        kind = str(s.get("kind") or "sym")
        qname = str(s.get("qualname") or s.get("name") or "?")
        sname = str(s.get("name") or qname)
        sig = str(s.get("signature") or sname)
        if sig.startswith("("):
            sig = "{}{}".format(sname if depth > 0 else qname, sig)
        ret = str(s.get("returns") or "")
        if ret and "->" not in sig:
            sig = "{}->{}".format(sig, ret)
        doc = py_docs.get((qname, st), "")
        doc_sfx = "  # {}".format(doc) if doc else ""
        indent = "    " if depth > 0 else "  "
        body.append("{}L{}-{} {} {}{}".format(indent, st, en, kind, sig, doc_sfx))
    return "\n".join(body)


def _ast_xray_python_lines(
    src_lines: List[str],
    st_1idx: int,
    en_1idx: int,
    rel_path: str = "",
    minify_strings: bool = False,
) -> Optional[List[str]]:
    """Deep AST structural logic skeleton for Python functions/classes (preserves BPE newline+indent merges!)."""
    chunk = src_lines[max(0, st_1idx - 1) : min(len(src_lines), en_1idx)]
    if not chunk:
        return []
    ded_block = textwrap.dedent("\n".join(chunk))
    ded = ded_block.splitlines()
    try:
        tree = ast.parse(ded_block)
    except SyntaxError:
        return None

    fold_spans: List[Tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(getattr(first, "value", None), ast.Constant)
                and isinstance(first.value.value, str)
            ):
                fold_spans.append((first.lineno, getattr(first, "end_lineno", first.lineno), ""))
        if isinstance(node, (ast.Dict, ast.List, ast.Set, ast.Tuple, ast.Constant)):
            ns, ne = getattr(node, "lineno", 0), getattr(node, "end_lineno", 0)
            if ne - ns >= 4:
                fold_spans.append((ns + 1, ne - 1, "literal"))
        if isinstance(node, ast.Call):
            ns, ne = getattr(node, "lineno", 0), getattr(node, "end_lineno", 0)
            if ne - ns >= 5:
                has_def = any(
                    isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    for ch in ast.walk(node)
                )
                if not has_def:
                    fold_spans.append((ns + 1, ne - 1, "args"))

    skip_lines: Set[int] = set()
    replace_line: Dict[int, str] = {}
    for s_l, e_l, kind in sorted(fold_spans, key=lambda x: (x[0], -(x[1] - x[0]))):
        if s_l < 1 or e_l < s_l or any(k in skip_lines for k in range(s_l, e_l + 1)):
            continue
        if not kind:
            for k in range(s_l, e_l + 1):
                skip_lines.add(k)
        else:
            ind = ded[s_l - 1][: len(ded[s_l - 1]) - len(ded[s_l - 1].lstrip(" "))]
            abs_s, abs_e = st_1idx + s_l - 1, st_1idx + e_l - 1
            lbl = "literal lines" if kind == "literal" else "call arg lines"
            replace_line[s_l] = "{}# ... [{} {} L{}-{} folded]".format(
                ind, e_l - s_l + 1, lbl, abs_s, abs_e
            )
            for k in range(s_l + 1, e_l + 1):
                skip_lines.add(k)

    out: List[str] = []
    for idx, ln in enumerate(ded, start=1):
        if idx in skip_lines:
            continue
        if idx in replace_line:
            out.append(replace_line[idx])
            continue
        s = ln.strip()
        if not s or (
            s.startswith("#")
            and not s.startswith("#!")
            and not _HASH_PRAGMA_RE.match(s)
            and not _CRITICAL_COMMENT_RE.search(s)
        ):
            continue
        line_out = ln.rstrip()
        if minify_strings:
            line_out = re.sub(
                r'(["\'])(?:\\.|(?!\1).){68,}\1',
                lambda m: m.group(1) + m.group(0)[1:24] + "...[str]" + m.group(1),
                line_out,
            )
        out.append(line_out)
    return out


def _intra_function_focus_lines(
    fpath: Path,
    src_lines: List[str],
    st_1idx: int,
    en_1idx: int,
    focus_terms: List[str],
) -> List[str]:
    """Extract signature + only AST branches/blocks matching focus_terms + return statements inside large functions."""
    chunk = src_lines[max(0, st_1idx - 1) : min(len(src_lines), en_1idx)]
    if not chunk or not focus_terms:
        return chunk
    q_low = [q.lower() for q in focus_terms if q]
    lang = vc.detect_language(fpath)

    if lang == "python":
        ded_block = textwrap.dedent("\n".join(chunk))
        ded = ded_block.splitlines()
        try:
            tree = ast.parse(ded_block)
            if tree.body and isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                fn = tree.body[0]
                first_ln = fn.body[0].lineno if fn.body else len(ded) + 1
                keep: Set[int] = set(range(1, first_ln))

                def _walk_stmts(stmts: List[ast.stmt], depth: int = 0) -> None:
                    for idx_s, stmt in enumerate(stmts):
                        if (
                            depth == 0
                            and idx_s == 0
                            and isinstance(stmt, ast.Expr)
                            and isinstance(getattr(stmt, "value", None), ast.Constant)
                            and isinstance(stmt.value.value, str)
                        ):
                            continue
                        s_l, e_l = stmt.lineno, getattr(stmt, "end_lineno", stmt.lineno)
                        stmt_txt = "\n".join(ded[s_l - 1 : e_l]).lower()
                        is_hit = any(q in stmt_txt for q in q_low)
                        if isinstance(stmt, ast.Return) and depth == 0:
                            for k in range(s_l, e_l + 1):
                                keep.add(k)
                        elif is_hit:
                            child_lists = [
                                getattr(stmt, attr, [])
                                for attr in ("body", "orelse", "finalbody")
                                if isinstance(getattr(stmt, attr, None), list)
                            ]
                            if (e_l - s_l > 28) and any(child_lists):
                                keep.add(s_l)
                                for cl in child_lists:
                                    _walk_stmts([c for c in cl if isinstance(c, ast.stmt)], depth + 1)
                                if isinstance(stmt, ast.Try):
                                    for h in stmt.handlers:
                                        keep.add(h.lineno)
                                        _walk_stmts(h.body, depth + 1)
                            else:
                                for k in range(s_l, e_l + 1):
                                    keep.add(k)
                        elif (
                            depth == 0
                            and (e_l - s_l <= 1)
                            and s_l <= first_ln + 7
                            and isinstance(stmt, (ast.Assign, ast.AnnAssign))
                        ):
                            keep.add(s_l)

                _walk_stmts(fn.body)
                out_py: List[str] = []
                omitted = 0
                om_start = 0
                for idx, ln in enumerate(ded, start=1):
                    if idx in keep:
                        if omitted > 0:
                            ind = ln[: len(ln) - len(ln.lstrip(" "))]
                            out_py.append(
                                "{}# ... [{}L L{}-{} unrelated branches folded]".format(
                                    ind, omitted, st_1idx + om_start - 1, st_1idx + idx - 2
                                )
                            )
                            omitted = 0
                        if ln.strip() and not ln.lstrip().startswith("#"):
                            out_py.append(ln.rstrip())
                    else:
                        if omitted == 0:
                            om_start = idx
                        omitted += 1
                if omitted > 0:
                    out_py.append("    # ... [{}L L{}-{} folded]".format(omitted, st_1idx + om_start - 1, en_1idx))
                return out_py
        except SyntaxError:
            pass

    # Polyglot statement/window pruner (TS/JS/Go/Rust/Java/C#/Ruby/PHP)
    cpfx = "#" if lang in _HASH_COMMENT_LANGS else "//"
    ded = textwrap.dedent("\n".join(chunk)).splitlines()
    keep_g: Set[int] = {1, len(ded)}
    for idx, ln in enumerate(ded, start=1):
        low = ln.lower()
        if idx <= 3 or "return " in low or any(q in low for q in q_low):
            for k in range(max(1, idx - 2), min(len(ded), idx + 3) + 1):
                keep_g.add(k)
    out_g: List[str] = []
    omitted = 0
    om_start = 0
    for idx, ln in enumerate(ded, start=1):
        if idx in keep_g:
            if omitted > 0:
                out_g.append("  {} ... [{}L L{}-{} folded]".format(cpfx, omitted, st_1idx + om_start - 1, st_1idx + idx - 2))
                omitted = 0
            if ln.strip():
                out_g.append(ln.rstrip())
        else:
            if omitted == 0:
                om_start = idx
            omitted += 1
    return out_g


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_slice.py",
        description="Surgical multi-symbol & line-range code extractor.",
    )
    p.add_argument(
        "targets",
        nargs="+",
        help="Targets: file.py::Symbol, file.py::Cls.method, file.py:10-45, ::Symbol, or file.py",
    )
    p.add_argument("--root", default=None, help="Repository root for relative paths & ::Symbol search (default: .)")
    p.add_argument("--with-imports", action="store_true", help="Prepend file's import header once per file")
    p.add_argument("--pad", type=int, default=2, help="Context padding lines around each slice (default: 2)")
    p.add_argument("--max-lines", type=int, default=160, help="Max lines per slice before middle-elision (default: 160)")
    p.add_argument(
        "--minify",
        action="store_true",
        help="Strip pure comments (preserving critical warnings/pragmas), collapse blank runs, and trim >2-line Python docstrings while preserving exact line numbers",
    )
    p.add_argument(
        "--skeleton",
        action="store_true",
        help="Fold large multi-line data literals (>=10 lines) while keeping all signatures, control flow, and calls",
    )
    p.add_argument(
        "--signatures",
        action="store_true",
        help="Emit compact AST typed signatures, line ranges, and 1-line docstrings without function bodies",
    )
    p.add_argument(
        "--numbered",
        action="store_true",
        help="Include per-line `1255| ` prefixes on symbol slices (default: off on AST symbols to save ~26%% BPE tokens)",
    )
    p.add_argument(
        "--raw-unredacted",
        action="store_true",
        help="Disable read-boundary secret redaction and prompt-injection tagging",
    )
    p.add_argument("--no-telemetry", action="store_true", help="Skip persisting token-savings telemetry")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    root_explicit = args.root is not None
    root_dir = Path(args.root if root_explicit else ".").resolve()
    if not root_dir.exists():
        print("Error: --root does not exist: {}".format(args.root), file=sys.stderr)
        return 2
    pad = max(0, args.pad)
    max_lines = max(12, args.max_lines)

    file_cache: Dict[Path, Tuple[str, List[str]]] = {}
    minify_cache: Dict[Path, Tuple[str, Optional[Tuple[Dict[int, int], Set[int]]], Optional[Set[int]]]] = {}
    literal_cache: Dict[Path, Tuple[List[Tuple[int, int]], str]] = {}
    imports_emitted: Set[Path] = set()
    touched_files: Dict[Path, int] = {}
    out_blocks: List[str] = []
    had_error = False

    def _load(fpath: Path) -> Optional[Tuple[str, List[str]]]:
        if fpath in file_cache:
            return file_cache[fpath]
        text = vc.read_text_safe(fpath)
        if text is None:
            return None
        lines = text.splitlines()
        file_cache[fpath] = (text, lines)
        touched_files[fpath] = len(text)
        return text, lines

    def _fold_only(fpath: Path, text: str, lines: List[str], pairs: List[Tuple[int, str]], rel: str = "") -> List[Tuple[int, str]]:
        if not args.skeleton:
            return pairs
        if fpath not in literal_cache:
            lang = vc.detect_language(fpath)
            if lang == "python":
                spans = _analyze_python_large_literals(text, min_lines=10)
                cpfx = "#"
            else:
                spans = _analyze_generic_large_literals(lines, min_lines=12)
                cpfx = "#" if lang in _HASH_COMMENT_LANGS else "//"
            literal_cache[fpath] = (spans, cpfx)
        spans, cpfx = literal_cache[fpath]
        return fold_literal_pairs(pairs, spans, rel or fpath.name, comment_prefix=cpfx)

    def _minify_only(fpath: Path, text: str, lines: List[str], pairs: List[Tuple[int, str]]) -> List[Tuple[int, str]]:
        if not args.minify:
            return pairs
        if fpath not in minify_cache:
            lang = vc.detect_language(fpath)
            py_info = _analyze_python_minify(text) if lang == "python" else None
            blk_info = _analyze_block_comments(lines) if lang in _BLOCK_COMMENT_LANGS else None
            minify_cache[fpath] = (lang, py_info, blk_info)
        lang, py_info, blk_info = minify_cache[fpath]
        return minify_pairs(pairs, lang, py_analysis=py_info, block_comment_lines=blk_info)

    def _prepare_pairs(fpath: Path, text: str, lines: List[str], pairs: List[Tuple[int, str]], rel: str = "") -> List[Tuple[int, str]]:
        return _minify_only(fpath, text, lines, _fold_only(fpath, text, lines, pairs, rel=rel))

    def _elide_plain_lines(src_lns: List[str], limit_lines: int, c_pfx: str = "#") -> List[str]:
        if len(src_lns) <= limit_lines:
            return src_lns
        head_n = max(10, int(limit_lines * 0.72))
        tail_n = max(5, limit_lines - head_n - 1)
        omitted = len(src_lns) - head_n - tail_n
        return (
            src_lns[:head_n]
            + ["    {} ... ({} lines omitted; pass --max-lines {} to expand) ...".format(c_pfx, omitted, len(src_lns))]
            + src_lns[-tail_n:]
        )

    def _render_slice_body(
        fpath: Path,
        text: str,
        lines: List[str],
        raw_pairs: List[Tuple[int, str]],
        limit_lines: int,
        rel: str = "",
        use_numbered: bool = True,
        sym_span: Optional[Tuple[int, int]] = None,
        focus_terms: Optional[List[str]] = None,
    ) -> List[str]:
        """Render slice lines with optional BPE-native un-numbered mode, Deep AST X-Ray skeleton & Intra-Fn Focus."""
        if not raw_pairs:
            return []
        lang = vc.detect_language(fpath)
        cpfx = "#" if lang in _HASH_COMMENT_LANGS else "//"

        # 0. Intra-Function AST Branch Focus (`file::Symbol?focus`) for monster functions!
        if focus_terms and sym_span is not None and (sym_span[1] - sym_span[0] >= 18):
            foc_lns = _intra_function_focus_lines(fpath, lines, sym_span[0], sym_span[1], focus_terms)
            return _elide_plain_lines(foc_lns, limit_lines, c_pfx=cpfx)

        # 1. BPE-Native Un-Numbered Mode (default for AST symbol slices: saves ~26% o200k_base tokens & is copy-paste ready!)
        if not use_numbered:
            verb_plain = _elide_plain_lines([t for _, t in raw_pairs], limit_lines, c_pfx=cpfx)
            if not args.skeleton and not args.minify:
                return verb_plain

            # Deep AST X-Ray Skeleton on Python (with same-window elision when raw span exceeds limit_lines)
            if args.skeleton and lang == "python" and sym_span is not None:
                xr = _ast_xray_python_lines(lines, sym_span[0], sym_span[1], rel_path=rel, minify_strings=args.minify)
                if xr is not None:
                    cand_plain = _elide_plain_lines(xr, limit_lines, c_pfx="#")
                    if vc.estimate_tokens("\n".join(cand_plain)) < vc.estimate_tokens("\n".join(verb_plain)):
                        return cand_plain

            folded = _fold_only(fpath, text, lines, raw_pairs, rel=rel)
            if len(folded) <= limit_lines:
                kept = _minify_only(fpath, text, lines, folded) if args.minify else folded
                cand_plain = [lines[ln - 1].rstrip() if (args.minify and 1 <= ln <= len(lines) and "folded" not in t and '"""..."""' not in t) else t for ln, t in kept]
            else:
                head_n = max(10, int(limit_lines * 0.72))
                tail_n = max(5, limit_lines - head_n - 1)
                omitted = len(folded) - head_n - tail_n
                hp = _minify_only(fpath, text, lines, folded[:head_n])
                tp = _minify_only(fpath, text, lines, folded[-tail_n:])
                h_lns = [lines[ln - 1].rstrip() if (1 <= ln <= len(lines) and "folded" not in t and '"""..."""' not in t) else t for ln, t in hp]
                t_lns = [lines[ln - 1].rstrip() if (1 <= ln <= len(lines) and "folded" not in t and '"""..."""' not in t) else t for ln, t in tp]
                cand_plain = (
                    h_lns
                    + ["    {} ... ({} lines omitted; pass --max-lines {} to expand) ...".format(cpfx, omitted, len(folded))]
                    + t_lns
                )
            if args.minify:
                cand_plain = [
                    re.sub(r'(["\'])(?:\\.|(?!\1).){68,}\1', lambda m: m.group(1) + m.group(0)[1:24] + "...[str]" + m.group(1), l)
                    for l in cand_plain
                ]
            if vc.estimate_tokens("\n".join(cand_plain)) >= vc.estimate_tokens("\n".join(verb_plain)):
                return verb_plain
            return cand_plain

        # 2. Numbered Mode (`--numbered` or `file:start-end` line-range slices)
        folded = _fold_only(fpath, text, lines, raw_pairs, rel=rel)
        if len(folded) <= limit_lines:
            cand_lines = _format_numbered(
                _minify_only(fpath, text, lines, folded),
                limit_lines,
                mark_gaps=False,
                compact=args.minify,
            )
        else:
            head_n = max(10, int(limit_lines * 0.72))
            tail_n = max(5, limit_lines - head_n - 1)
            omitted = len(folded) - head_n - tail_n
            width = max(4, len(str(folded[-1][0])))
            head_p = _minify_only(fpath, text, lines, folded[:head_n])
            tail_p = _minify_only(fpath, text, lines, folded[-tail_n:])
            cand_lines = (
                _format_numbered(head_p, head_n + 2, mark_gaps=False, compact=args.minify)
                + [" " * width + "| ... ({} lines omitted; pass --max-lines {} to expand) ...".format(omitted, len(folded))]
                + _format_numbered(tail_p, tail_n + 2, mark_gaps=False, compact=args.minify)
            )
        if args.minify or args.skeleton:
            verb_lines = _format_numbered(raw_pairs, limit_lines, mark_gaps=False, compact=False)
            if vc.estimate_tokens("\n".join(cand_lines)) >= vc.estimate_tokens("\n".join(verb_lines)):
                return verb_lines
        return cand_lines

    def _maybe_imports(fpath: Path, text: str, lines: List[str], rel: str) -> None:
        if not args.with_imports or fpath in imports_emitted:
            return
        imports_emitted.add(fpath)
        imp_pairs = extract_import_lines(fpath, text, lines)
        if imp_pairs:
            imp_pairs = _prepare_pairs(fpath, text, lines, imp_pairs)
            if imp_pairs:
                block = ["=== {} [imports] ===".format(rel)]
                block.extend(_format_numbered(imp_pairs, max_lines=40))
                out_blocks.append("\n".join(block))

    for raw_target in args.targets:
        parsed = parse_target(raw_target)
        mode = parsed["mode"]

        if mode == "global_symbol":
            sym_query = parsed["symbol"]
            hits = locate_global_symbol(root_dir, sym_query)
            if not hits:
                out_blocks.append("=== ::{} [NOT FOUND] ===".format(sym_query))
                had_error = True
                continue
            show_hits = hits[:3]
            for fpath, sym in show_hits:
                if not vc.is_safe_path(root_dir, fpath):
                    continue
                loaded = _load(fpath)
                if loaded is None:
                    continue
                text, lines = loaded
                rel = vc.rel_posix(fpath, root_dir)
                # Refresh exact bounds live from file in case index drifted
                live_matches, _ = find_symbol_in_file(fpath, root_dir, text, sym["qualname"])
                active_sym = live_matches[0] if live_matches else sym
                _maybe_imports(fpath, text, lines, rel)
                if args.signatures:
                    out_blocks.append(
                        _render_signatures_block(
                            fpath,
                            root_dir,
                            text,
                            lines,
                            rel,
                            target_syms=[active_sym],
                            hdr_label="{}::{}".format(rel, active_sym["qualname"]),
                        )
                    )
                else:
                    sym_pad = pad if args.numbered else 0
                    s = max(1, active_sym["start"] - sym_pad)
                    e = min(len(lines), active_sym["end"] + sym_pad)
                    raw_p = vc.safe_slice_lines(lines, s, e)
                    sha12 = _span_sha12(lines, active_sym["start"], active_sym["end"])
                    foc = parsed.get("focus") or []
                    foc_tag = " | focus={}".format(",".join(foc)) if foc else ""
                    hdr = "=== {}::{} [L{}-{} | sha256={}{}] ===".format(rel, active_sym["qualname"], active_sym["start"], active_sym["end"], sha12, foc_tag)
                    out_blocks.append(
                        "\n".join(
                            [hdr]
                            + _render_slice_body(
                                fpath,
                                text,
                                lines,
                                raw_p,
                                max_lines,
                                rel=rel,
                                use_numbered=args.numbered,
                                sym_span=(int(active_sym["start"]), int(active_sym["end"])),
                                focus_terms=foc,
                            )
                        )
                    )
            if len(hits) > 3:
                others = ", ".join(
                    "{}::{}[L{}]".format(vc.rel_posix(p, root_dir), s["qualname"], s["start"])
                    for p, s in hits[3:]
                )
                out_blocks.append("... (+{} more matches for ::{}: {})".format(len(hits) - 3, sym_query, others))
            continue

        fpath = resolve_file_path(parsed["file"], root_dir)
        if fpath is None:
            raw_p = Path(parsed["file"])
            cand_check = raw_p if raw_p.is_absolute() else (root_dir / raw_p)
            if (cand_check.exists() or cand_check.is_symlink()) and not vc.is_safe_path(root_dir, cand_check):
                out_blocks.append("=== {} [BLOCKED: ESCAPES ROOT] ===".format(raw_target))
            else:
                out_blocks.append("=== {} [FILE NOT FOUND] ===".format(raw_target))
            had_error = True
            continue
        loaded = _load(fpath)
        if loaded is None:
            out_blocks.append("=== {} [UNREADABLE / BINARY] ===".format(raw_target))
            had_error = True
            continue

        text, lines = loaded
        rel = vc.rel_posix(fpath, root_dir)
        _maybe_imports(fpath, text, lines, rel)

        if mode == "line_range":
            req_s, req_e = parsed["start"], parsed["end"]
            if args.signatures:
                out_blocks.append(
                    _render_signatures_block(
                        fpath,
                        root_dir,
                        text,
                        lines,
                        rel,
                        line_span=(req_s, req_e),
                        hdr_label="{} [L{}-{}]".format(rel, req_s, req_e),
                    )
                )
            else:
                s = max(1, req_s - pad)
                e = min(len(lines), req_e + pad)
                raw_p = vc.safe_slice_lines(lines, s, e)
                sha12 = _span_sha12(lines, req_s, min(len(lines), req_e))
                hdr = "=== {} [L{}-{} of {} | sha256={}] ===".format(rel, req_s, req_e, len(lines), sha12)
                out_blocks.append("\n".join([hdr] + _render_slice_body(fpath, text, lines, raw_p, max_lines, rel=rel)))

        elif mode == "file_symbol":
            sym_query = parsed["symbol"]
            matches, available = find_symbol_in_file(fpath, root_dir, text, sym_query)
            if not matches:
                out_blocks.append(
                    "=== {}::{} [SYMBOL NOT FOUND] ===\n  {}".format(
                        rel, sym_query, _suggest_names(sym_query, available)
                    )
                )
                had_error = True
                continue
            if args.signatures:
                for sym in matches[:3]:
                    out_blocks.append(
                        _render_signatures_block(
                            fpath,
                            root_dir,
                            text,
                            lines,
                            rel,
                            target_syms=[sym],
                            hdr_label="{}::{}".format(rel, sym["qualname"]),
                        )
                    )
            else:
                for sym in matches[:3]:
                    sym_pad = pad if args.numbered else 0
                    s = max(1, sym["start"] - sym_pad)
                    e = min(len(lines), sym["end"] + sym_pad)
                    raw_p = vc.safe_slice_lines(lines, s, e)
                    sha12 = _span_sha12(lines, sym["start"], sym["end"])
                    foc = parsed.get("focus") or []
                    foc_tag = " | focus={}".format(",".join(foc)) if foc else ""
                    hdr = "=== {}::{} [L{}-{} | sha256={}{}] ===".format(rel, sym["qualname"], sym["start"], sym["end"], sha12, foc_tag)
                    out_blocks.append(
                        "\n".join(
                            [hdr]
                            + _render_slice_body(
                                fpath,
                                text,
                                lines,
                                raw_p,
                                max_lines,
                                rel=rel,
                                use_numbered=args.numbered,
                                sym_span=(int(sym["start"]), int(sym["end"])),
                                focus_terms=foc,
                            )
                        )
                    )

        else:
            if args.signatures:
                out_blocks.append(_render_signatures_block(fpath, root_dir, text, lines, rel))
            elif len(lines) <= max_lines:
                pairs = _prepare_pairs(fpath, text, lines, vc.safe_slice_lines(lines, 1, len(lines)))
                hdr = "=== {} ({}L) ===".format(rel, len(lines))
                out_blocks.append("\n".join([hdr] + _format_numbered(pairs, max_lines, mark_gaps=args.minify, compact=args.minify)))
            else:
                rec = vm.parse_file_symbols(fpath, root_dir, text=text)
                block = ["=== {} ({}L > max-lines {}; outline + preview) ===".format(rel, len(lines), max_lines)]
                if rec:
                    block.append(vm._format_full_file(rec))
                head_pairs = _prepare_pairs(fpath, text, lines, vc.safe_slice_lines(lines, 1, min(20, len(lines))))
                tail_start = max(21, len(lines) - 14)
                tail_pairs = _prepare_pairs(fpath, text, lines, vc.safe_slice_lines(lines, tail_start, len(lines)))
                block.append("--- head (L1-20) ---")
                block.extend(_format_numbered(head_pairs, 20, mark_gaps=args.minify, compact=args.minify))
                block.append("--- tail (L{}-{}) ---".format(tail_start, len(lines)))
                block.extend(_format_numbered(tail_pairs, 15, mark_gaps=args.minify, compact=args.minify))
                block.append("Tip: slice a symbol with `{}::<Symbol>` or lines with `{}:start-end`".format(rel, rel))
                out_blocks.append("\n".join(block))

    out_text = "\n\n".join(out_blocks)
    guard_stats: Dict[str, int] = {"redacted": 0, "injections": 0}
    if not args.raw_unredacted and out_text:
        out_text, guard_stats = vc.guard_untrusted_text(out_text, redact=True, tag_injection=True)
    raw_chars = sum(touched_files.values())
    if root_explicit:
        cand = vc.find_repo_root(root_dir)
        telemetry_root = cand if (cand == root_dir or (cand / ".git").exists()) else root_dir
    elif touched_files:
        try:
            common_dir = Path(
                os.path.commonpath([str(p.parent.resolve()) for p in touched_files])
            ).resolve()
        except ValueError:
            common_dir = next(iter(touched_files)).parent.resolve()
        cand = vc.find_repo_root(common_dir)
        try:
            is_home = cand == Path.home().resolve()
        except Exception:
            is_home = False
        if cand != common_dir and not is_home and ((cand / ".git").exists() or (cand / ".vibe").exists()):
            telemetry_root = cand
        elif all(vc.is_safe_path(root_dir, p) for p in touched_files) and any(
            (root_dir / m).exists() for m in vc.ROOT_MARKERS
        ):
            telemetry_root = root_dir
        else:
            telemetry_root = common_dir
    else:
        telemetry_root = vc.find_repo_root(root_dir)
    stats = vc.record_telemetry(
        "vibe_slice",
        raw_chars,
        len(out_text),
        root=telemetry_root,
        detail="{} target(s){}".format(len(args.targets), " [min]" if args.minify else ""),
        persist=not args.no_telemetry,
    )
    print(out_text)
    extra_parts = ["{} file(s)".format(len(touched_files))]
    if args.minify:
        extra_parts.append("minified")
    if args.skeleton:
        extra_parts.append("skeleton")
    if args.signatures:
        extra_parts.append("signatures")
    if guard_stats.get("redacted", 0) > 0:
        extra_parts.append("redacted={}".format(guard_stats["redacted"]))
    if guard_stats.get("injections", 0) > 0:
        extra_parts.append("inj={}".format(guard_stats["injections"]))
    if guard_stats.get("redacted", 0) > 0 or guard_stats.get("injections", 0) > 0:
        extra_parts.append("modified; pass --raw-unredacted for verbatim edit targets")
    extra = ", ".join(extra_parts)
    print(vc.format_savings_footer(stats, extra=extra))
    return 1 if (had_error and not touched_files) else 0


if __name__ == "__main__":
    raise SystemExit(main())
