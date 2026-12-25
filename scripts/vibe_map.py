#!/usr/bin/env python3
"""vibe_map.py — Polyglot AST/Symbol Codebase Cartographer & Dependency Map.

Generates a token-budgeted architectural map of a repository with exact symbol
line ranges, importance-ranked tiered detail, optional internal dependency graph,
and reusable JSON symbol index (.vibe/index.json).

Zero third-party dependencies. Python 3.8+ compatible.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402


# ---------------------------------------------------------------------------
# AST & Text Helpers (Python 3.8 safe)
# ---------------------------------------------------------------------------

def _truncate(text: str, max_len: int = 64) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _ast_expr_to_str(node: Optional[ast.AST]) -> str:
    """Compact Python 3.8-compatible AST expression formatter (no ast.unparse)."""
    if node is None:
        return ""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "None"
        if isinstance(node.value, str):
            val = node.value
            if len(val) > 18:
                val = val[:15] + "..."
            return repr(val)
        return repr(node.value)
    if isinstance(node, ast.Attribute):
        base = _ast_expr_to_str(node.value)
        return "{}.{}".format(base, node.attr) if base else node.attr
    if isinstance(node, ast.Subscript):
        val = _ast_expr_to_str(node.value)
        slc = node.slice
        # Python 3.8 wraps subscript slices in ast.Index
        if hasattr(ast, "Index") and isinstance(slc, ast.Index):  # type: ignore[attr-defined]
            slc_str = _ast_expr_to_str(slc.value)
        elif isinstance(slc, ast.Slice):
            lo = _ast_expr_to_str(slc.lower)
            hi = _ast_expr_to_str(slc.upper)
            st = _ast_expr_to_str(slc.step)
            slc_str = "{}:{}{}".format(lo, hi, ":" + st if st else "")
        elif hasattr(ast, "ExtSlice") and isinstance(slc, ast.ExtSlice):  # type: ignore[attr-defined]
            slc_str = ", ".join(_ast_expr_to_str(d) for d in slc.dims)
        else:
            slc_str = _ast_expr_to_str(slc)
        return "{}[{}]".format(val, slc_str)
    if isinstance(node, ast.Tuple):
        return ", ".join(_ast_expr_to_str(e) for e in node.elts)
    if isinstance(node, ast.List):
        return "[{}]".format(", ".join(_ast_expr_to_str(e) for e in node.elts))
    if isinstance(node, ast.BinOp):
        left = _ast_expr_to_str(node.left)
        right = _ast_expr_to_str(node.right)
        op_map = {
            ast.BitOr: "|",
            ast.Add: "+",
            ast.Sub: "-",
            ast.Mult: "*",
            ast.Div: "/",
        }
        op = op_map.get(type(node.op), "?")
        return "{}{}{}".format(left, op, right)
    if isinstance(node, ast.Call):
        fn = _ast_expr_to_str(node.func)
        return "{}(...)".format(fn)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return "-" + _ast_expr_to_str(node.operand)
    if isinstance(node, ast.Ellipsis):
        return "..."
    return ""


def _node_end_lineno(node: ast.AST, fallback: int) -> int:
    end = getattr(node, "end_lineno", None)
    if isinstance(end, int) and end >= fallback:
        return end
    max_ln = fallback
    for child in ast.walk(node):
        ln = getattr(child, "end_lineno", None) or getattr(child, "lineno", None)
        if isinstance(ln, int) and ln > max_ln:
            max_ln = ln
    return max_ln


def _node_start_lineno(node: ast.AST) -> int:
    ln = getattr(node, "lineno", 1)
    decs = getattr(node, "decorator_list", None) or []
    for d in decs:
        dln = getattr(d, "lineno", None)
        if isinstance(dln, int) and dln < ln:
            ln = dln
    return ln


def _format_py_args(args_node: ast.arguments, is_method: bool = False) -> str:
    parts: List[str] = []
    posonly = list(getattr(args_node, "posonlyargs", []))
    regular = list(args_node.args)
    all_pos = posonly + regular
    defaults = list(args_node.defaults)
    default_offset = len(all_pos) - len(defaults)

    for idx, arg in enumerate(all_pos):
        name = arg.arg
        if is_method and idx == 0 and name in ("self", "cls"):
            continue
        piece = name
        if arg.annotation is not None:
            ann = _ast_expr_to_str(arg.annotation)
            if ann and len(ann) <= 20:
                piece += ":" + ann
        if idx >= default_offset:
            piece += "=?"
        parts.append(piece)

    if args_node.vararg is not None:
        parts.append("*" + args_node.vararg.arg)

    for idx, arg in enumerate(args_node.kwonlyargs):
        piece = arg.arg
        if arg.annotation is not None:
            ann = _ast_expr_to_str(arg.annotation)
            if ann and len(ann) <= 18:
                piece += ":" + ann
        if idx < len(args_node.kw_defaults) and args_node.kw_defaults[idx] is not None:
            piece += "=?"
        parts.append(piece)

    if args_node.kwarg is not None:
        parts.append("**" + args_node.kwarg.arg)

    sig = ", ".join(parts)
    if len(sig) > 54:
        sig = sig[:51] + "..."
    return "({})".format(sig)


# ---------------------------------------------------------------------------
# Block End Detection (Braces, Indentation, Lua)
# ---------------------------------------------------------------------------

def _strip_comments_and_strings(line: str, in_block_comment: bool, hash_comment: bool = False) -> Tuple[str, bool]:
    """Strip string literals and comments from a single line for accurate brace counting."""
    out: List[str] = []
    i = 0
    n = len(line)
    quote: Optional[str] = None
    while i < n:
        ch = line[i]
        nxt = line[i + 1] if i + 1 < n else ""
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "/":
            break
        if hash_comment and ch == "#":
            break
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out), in_block_comment


def find_brace_block_end(lines: List[str], start_idx: int, max_scan: int = 1500) -> int:
    """Find 1-indexed end line of a brace-delimited block starting at 0-indexed start_idx."""
    depth = 0
    seen_open = False
    in_block_comment = False
    limit = min(len(lines), start_idx + max_scan)

    for i in range(start_idx, limit):
        cleaned, in_block_comment = _strip_comments_and_strings(lines[i], in_block_comment)
        for ch in cleaned:
            if ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}":
                depth -= 1
                if seen_open and depth <= 0:
                    return i + 1
            elif ch == ";" and not seen_open and i >= start_idx:
                # Single-line type/interface/arrow or prototype statement
                return i + 1
        # Arrow function without braces on one line: `const x = (a) => a + 1`
        if not seen_open and i > start_idx + 4:
            return start_idx + 1
    return min(len(lines), start_idx + 1)


def find_indent_block_end(lines: List[str], start_idx: int) -> int:
    """Find 1-indexed end line of an indentation-delimited block (Python fallback)."""
    if start_idx >= len(lines):
        return len(lines)
    base_line = lines[start_idx]
    base_indent = len(base_line) - len(base_line.lstrip(" \t"))
    last_nonblank = start_idx + 1
    for i in range(start_idx + 1, len(lines)):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" \t"))
        if indent <= base_indent:
            break
        last_nonblank = i + 1
    return last_nonblank


_LUA_OPEN_RE = re.compile(r"\b(?:function|if|for|while|repeat)\b")
_LUA_CLOSE_RE = re.compile(r"\b(?:end|until)\b")


def find_lua_block_end(lines: List[str], start_idx: int, max_scan: int = 1200) -> int:
    """Find 1-indexed end line of a Lua/Luau function block."""
    depth = 0
    limit = min(len(lines), start_idx + max_scan)
    for i in range(start_idx, limit):
        # Strip -- comments
        line = lines[i].split("--", 1)[0]
        # Strip quoted strings
        line = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', "", line)
        opens = len(_LUA_OPEN_RE.findall(line))
        closes = len(_LUA_CLOSE_RE.findall(line))
        depth += opens - closes
        if depth <= 0 and i >= start_idx:
            return i + 1
    return min(len(lines), start_idx + 1)


# ---------------------------------------------------------------------------
# Polyglot Symbol & Import Parsers
# ---------------------------------------------------------------------------

def _parse_python(text: str, lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return _parse_python_regex(lines)

    const_count = 0
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * (node.level or 0)
            mod = node.module or ""
            if prefix or mod:
                imports.append(prefix + mod)
            for alias in node.names:
                if alias.name and alias.name != "*":
                    sep = "." if mod else ""
                    imports.append(prefix + mod + sep + alias.name)
        elif isinstance(node, ast.ClassDef):
            start = _node_start_lineno(node)
            end = _node_end_lineno(node, node.lineno)
            bases = [_ast_expr_to_str(b) for b in node.bases]
            bases = [b for b in bases if b]
            sig = "({})".format(", ".join(bases[:3])) if bases else ""
            methods: List[Dict[str, Any]] = []
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    m_start = _node_start_lineno(item)
                    m_end = _node_end_lineno(item, item.lineno)
                    m_args = _format_py_args(item.args, is_method=True)
                    ret = _ast_expr_to_str(item.returns) if item.returns else ""
                    m_sig = m_args + ("->" + _truncate(ret, 22) if ret else "")
                    methods.append({
                        "kind": "method",
                        "name": item.name,
                        "qualname": "{}.{}".format(node.name, item.name),
                        "signature": m_sig,
                        "start": m_start,
                        "end": m_end,
                        "exported": not item.name.startswith("_") or item.name in ("__init__", "__call__"),
                        "children": [],
                    })
            symbols.append({
                "kind": "class",
                "name": node.name,
                "qualname": node.name,
                "signature": sig,
                "start": start,
                "end": end,
                "exported": not node.name.startswith("_"),
                "children": methods,
            })
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = _node_start_lineno(node)
            end = _node_end_lineno(node, node.lineno)
            f_args = _format_py_args(node.args, is_method=False)
            ret = _ast_expr_to_str(node.returns) if node.returns else ""
            f_sig = f_args + ("->" + _truncate(ret, 22) if ret else "")
            kind = "async fn" if isinstance(node, ast.AsyncFunctionDef) else "fn"
            symbols.append({
                "kind": kind,
                "name": node.name,
                "qualname": node.name,
                "signature": f_sig,
                "start": start,
                "end": end,
                "exported": not node.name.startswith("_"),
                "children": [],
            })
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and const_count < 8:
            targets: List[ast.AST] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and re.match(r"^[A-Z][A-Z0-9_]{2,}$", t.id):
                    const_count += 1
                    ln = getattr(node, "lineno", 1)
                    end = _node_end_lineno(node, ln)
                    symbols.append({
                        "kind": "const",
                        "name": t.id,
                        "qualname": t.id,
                        "signature": "",
                        "start": ln,
                        "end": end,
                        "exported": True,
                        "children": [],
                    })
    return symbols, imports, ""


_PY_CLASS_RE = re.compile(r"^class\s+([A-Za-z_]\w*)\s*(\([^)]*\))?\s*:")
_PY_DEF_RE = re.compile(r"^(\s*)(?:async\s+)?def\s+([A-Za-z_]\w*)\s*(\([^)]*\))(?:\s*->\s*([^:]+))?\s*:")
_PY_IMP_RE = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))")


def _parse_python_regex(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    cur_class: Optional[Dict[str, Any]] = None
    for idx, line in enumerate(lines):
        m_imp = _PY_IMP_RE.match(line)
        if m_imp:
            mod = m_imp.group(1) or m_imp.group(2)
            if mod:
                imports.append(mod)
            continue
        m_cls = _PY_CLASS_RE.match(line)
        if m_cls:
            end = find_indent_block_end(lines, idx)
            cur_class = {
                "kind": "class",
                "name": m_cls.group(1),
                "qualname": m_cls.group(1),
                "signature": m_cls.group(2) or "",
                "start": idx + 1,
                "end": end,
                "exported": not m_cls.group(1).startswith("_"),
                "children": [],
            }
            symbols.append(cur_class)
            continue
        m_def = _PY_DEF_RE.match(line)
        if m_def:
            indent, name, args, ret = m_def.group(1), m_def.group(2), m_def.group(3), m_def.group(4)
            end = find_indent_block_end(lines, idx)
            sig = _truncate(args, 42) + ("->" + _truncate(ret.strip(), 18) if ret else "")
            if indent and cur_class is not None and (idx + 1) <= cur_class["end"]:
                cur_class["children"].append({
                    "kind": "method",
                    "name": name,
                    "qualname": "{}.{}".format(cur_class["name"], name),
                    "signature": sig,
                    "start": idx + 1,
                    "end": end,
                    "exported": not name.startswith("_") or name == "__init__",
                    "children": [],
                })
            elif not indent:
                cur_class = None
                symbols.append({
                    "kind": "fn",
                    "name": name,
                    "qualname": name,
                    "signature": sig,
                    "start": idx + 1,
                    "end": end,
                    "exported": not name.startswith("_"),
                    "children": [],
                })
    return symbols, imports, ""


# TypeScript / JavaScript / TSX / JSX
_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[\s\S]*?\s+from\s+)?|export\s+[^;]*?\s+from\s+|require\s*\(\s*|import\s*\(\s*)['"]([^'"]+)['"]"""
)
_JS_CLASS_RE = re.compile(
    r"^(export\s+)?(default\s+)?(abstract\s+)?class\s+([A-Za-z_$][\w$]*)(?:\s*<[^>]*>)?(?:\s+extends\s+([A-Za-z_$][\w$.]*))?"
)
_JS_FUNC_RE = re.compile(
    r"^(export\s+)?(default\s+)?(async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*(\([^)]*\))(?:\s*:\s*([^{=]+))?"
)
_JS_IFACE_RE = re.compile(
    r"^(export\s+)?(default\s+)?interface\s+([A-Za-z_$][\w$]*)(?:\s*<[^>]*>)?"
)
_JS_TYPE_RE = re.compile(
    r"^(export\s+)?type\s+([A-Za-z_$][\w$]*)(?:\s*<[^>]*>)?\s*="
)
_JS_ENUM_RE = re.compile(
    r"^(export\s+)?(const\s+)?enum\s+([A-Za-z_$][\w$]*)"
)
_JS_ARROW_RE = re.compile(
    r"^(export\s+)?(const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?(\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*([^=]+))?=>"
)
_JS_HOC_RE = re.compile(
    r"^(export\s+)?const\s+([A-Z][\w$]*)\s*=\s*(?:React\.)?(?:memo|forwardRef|lazy)\s*\("
)
_JS_CONST_RE = re.compile(r"^(export\s+)?const\s+([A-Z][A-Z0-9_]{2,})\s*(?::[^=]+)?=")
_JS_METHOD_RE = re.compile(
    r"^\s{2,4}(?:public\s+|private\s+|protected\s+|static\s+|readonly\s+|override\s+|async\s+|get\s+|set\s+)*([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\s*(\([^)]*\))(?:\s*:\s*([^{;]+))?\s*\{"
)
_JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "else", "return", "try", "do"}


def _parse_js_ts(text: str, lines: List[str], lang: str) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    seen_imp: Set[str] = set()
    for m in _JS_IMPORT_RE.finditer(text):
        spec = m.group(1)
        if spec not in seen_imp:
            seen_imp.add(spec)
            imports.append(spec)

    const_count = 0
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line or line[0] in (" ", "\t", "/", "*"):
            i += 1
            continue

        m = _JS_CLASS_RE.match(line)
        if m:
            exported = bool(m.group(1))
            name = m.group(4)
            ext = m.group(5)
            end = find_brace_block_end(lines, i)
            methods: List[Dict[str, Any]] = []
            for j in range(i + 1, min(end, n)):
                mm = _JS_METHOD_RE.match(lines[j])
                if mm and mm.group(1) not in _JS_KEYWORDS:
                    mname = mm.group(1)
                    margs = _truncate(mm.group(2), 36)
                    mret = _truncate(mm.group(3).strip(), 18) if mm.group(3) else ""
                    mend = find_brace_block_end(lines, j)
                    methods.append({
                        "kind": "method",
                        "name": mname,
                        "qualname": "{}.{}".format(name, mname),
                        "signature": margs + ("->" + mret if mret else ""),
                        "start": j + 1,
                        "end": mend,
                        "exported": not mname.startswith("_"),
                        "children": [],
                    })
            symbols.append({
                "kind": "class",
                "name": name,
                "qualname": name,
                "signature": "({})".format(ext) if ext else "",
                "start": i + 1,
                "end": end,
                "exported": exported,
                "children": methods,
            })
            i = max(i + 1, end)
            continue

        m = _JS_FUNC_RE.match(line)
        if m:
            exported = bool(m.group(1))
            is_async = bool(m.group(3))
            name = m.group(4)
            args = _truncate(m.group(5), 42)
            ret = _truncate(m.group(6).strip(), 18) if m.group(6) else ""
            end = find_brace_block_end(lines, i)
            kind = "component" if (lang in ("tsx", "jsx") and name[0].isupper()) else ("async fn" if is_async else "fn")
            symbols.append({
                "kind": kind,
                "name": name,
                "qualname": name,
                "signature": args + ("->" + ret if ret else ""),
                "start": i + 1,
                "end": end,
                "exported": exported,
                "children": [],
            })
            i = max(i + 1, end)
            continue

        m = _JS_IFACE_RE.match(line)
        if m:
            end = find_brace_block_end(lines, i)
            symbols.append({
                "kind": "interface",
                "name": m.group(3),
                "qualname": m.group(3),
                "signature": "",
                "start": i + 1,
                "end": end,
                "exported": bool(m.group(1)),
                "children": [],
            })
            i = max(i + 1, end)
            continue

        m = _JS_TYPE_RE.match(line)
        if m:
            end = find_brace_block_end(lines, i)
            symbols.append({
                "kind": "type",
                "name": m.group(2),
                "qualname": m.group(2),
                "signature": "",
                "start": i + 1,
                "end": end,
                "exported": bool(m.group(1)),
                "children": [],
            })
            i = max(i + 1, end)
            continue

        m = _JS_ENUM_RE.match(line)
        if m:
            end = find_brace_block_end(lines, i)
            symbols.append({
                "kind": "enum",
                "name": m.group(3),
                "qualname": m.group(3),
                "signature": "",
                "start": i + 1,
                "end": end,
                "exported": bool(m.group(1)),
                "children": [],
            })
            i = max(i + 1, end)
            continue

        m = _JS_ARROW_RE.match(line)
        if m:
            exported = bool(m.group(1))
            name = m.group(3)
            args = m.group(4)
            if not args.startswith("("):
                args = "({})".format(args)
            args = _truncate(args, 42)
            ret = _truncate(m.group(5).strip(), 18) if m.group(5) else ""
            end = find_brace_block_end(lines, i)
            kind = "component" if (lang in ("tsx", "jsx") and name[0].isupper()) else "fn"
            symbols.append({
                "kind": kind,
                "name": name,
                "qualname": name,
                "signature": args + ("->" + ret if ret else ""),
                "start": i + 1,
                "end": end,
                "exported": exported,
                "children": [],
            })
            i = max(i + 1, end)
            continue

        m = _JS_HOC_RE.match(line)
        if m:
            end = find_brace_block_end(lines, i)
            symbols.append({
                "kind": "component",
                "name": m.group(2),
                "qualname": m.group(2),
                "signature": "",
                "start": i + 1,
                "end": end,
                "exported": bool(m.group(1)),
                "children": [],
            })
            i = max(i + 1, end)
            continue

        m = _JS_CONST_RE.match(line)
        if m and const_count < 8:
            const_count += 1
            end = find_brace_block_end(lines, i) if "{" in line else i + 1
            symbols.append({
                "kind": "const",
                "name": m.group(2),
                "qualname": m.group(2),
                "signature": "",
                "start": i + 1,
                "end": end,
                "exported": bool(m.group(1)),
                "children": [],
            })
            i += 1
            continue

        i += 1

    return symbols, imports, ""


# ---------------------------------------------------------------------------
# Shared C-family Comment & Raw-String Masker (Go + Rust)
# ---------------------------------------------------------------------------

def _mask_c_family_lines(lines: List[str], lang: str) -> List[str]:
    """Return 1:1 masked lines with comments and string/raw-string interiors blanked.

    Handles:
      - `//` line comments and `/* ... */` block comments (nested for Rust)
      - Go multi-line raw backtick strings `` `...` ``
      - Rust raw strings `r#"..."#` / `r"..."` and lifetimes `'a` (not char literals)
    """
    out: List[str] = []
    block_depth = 0
    in_go_raw = False
    rs_raw_hashes = -1  # >=0 when inside Rust raw string r###"..."###

    for line in lines:
        n = len(line)
        buf: List[str] = []
        i = 0
        while i < n:
            ch = line[i]
            nxt = line[i + 1] if i + 1 < n else ""

            if block_depth > 0:
                if lang == "rust" and ch == "/" and nxt == "*":
                    block_depth += 1
                    buf.append("  ")
                    i += 2
                elif ch == "*" and nxt == "/":
                    block_depth -= 1
                    buf.append("  ")
                    i += 2
                else:
                    buf.append(" ")
                    i += 1
                continue

            if in_go_raw:
                if ch == "`":
                    in_go_raw = False
                    buf.append("`")
                else:
                    buf.append(" ")
                i += 1
                continue

            if rs_raw_hashes >= 0:
                if ch == '"':
                    hashes_ok = True
                    for h in range(rs_raw_hashes):
                        if i + 1 + h >= n or line[i + 1 + h] != "#":
                            hashes_ok = False
                            break
                    if hashes_ok:
                        buf.append('"' + ("#" * rs_raw_hashes))
                        i += 1 + rs_raw_hashes
                        rs_raw_hashes = -1
                        continue
                buf.append(" ")
                i += 1
                continue

            # Line comment
            if ch == "/" and nxt == "/":
                buf.append(" " * (n - i))
                break

            # Block comment start
            if ch == "/" and nxt == "*":
                block_depth = 1
                buf.append("  ")
                i += 2
                continue

            # Go raw string start
            if lang == "go" and ch == "`":
                in_go_raw = True
                buf.append("`")
                i += 1
                continue

            # Rust raw string start: r"...", r#"..."#, br#"..."#
            if lang == "rust" and ch == "r" and (i == 0 or not (line[i - 1].isalnum() or line[i - 1] == "_")):
                j = i + 1
                while j < n and line[j] == "#":
                    j += 1
                if j < n and line[j] == '"':
                    rs_raw_hashes = j - (i + 1)
                    buf.append(" " * (j - i + 1))
                    i = j + 1
                    continue

            # Double-quoted string literal (single line)
            if ch == '"':
                buf.append('"')
                i += 1
                while i < n:
                    c2 = line[i]
                    if c2 == "\\" and i + 1 < n:
                        buf.append("  ")
                        i += 2
                        continue
                    if c2 == '"':
                        buf.append('"')
                        i += 1
                        break
                    buf.append(" ")
                    i += 1
                continue

            # Char literal `'x'` or `'\n'` (distinguish from Rust lifetimes `'a`, `'static`)
            if ch == "'":
                if i + 2 < n and line[i + 1] != "\\" and line[i + 2] == "'":
                    buf.append("' '")
                    i += 3
                    continue
                if i + 3 < n and line[i + 1] == "\\" and line[i + 3] == "'":
                    buf.append("'  '")
                    i += 4
                    continue

            buf.append(ch)
            i += 1

        out.append("".join(buf))
    return out


def _find_masked_brace_end(masked: List[str], start_idx: int, max_scan: int = 1500) -> int:
    """Find 1-indexed closing line of a brace block using pre-masked lines."""
    depth = 0
    seen_open = False
    limit = min(len(masked), start_idx + max_scan)
    for i in range(start_idx, limit):
        for ch in masked[i]:
            if ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}":
                depth -= 1
                if seen_open and depth <= 0:
                    return i + 1
            elif ch == ";" and not seen_open and depth == 0:
                return i + 1
        if not seen_open and i > start_idx + 12:
            return start_idx + 1
    return min(len(masked), start_idx + 1)


def _collect_header_text(masked: List[str], start_idx: int, max_lines: int = 12) -> Tuple[str, int]:
    """Join multi-line declaration header until `{` or `;` is seen."""
    parts: List[str] = []
    limit = min(len(masked), start_idx + max_lines)
    for j in range(start_idx, limit):
        s = masked[j].strip()
        if s:
            parts.append(s)
        if "{" in s or ";" in s:
            return " ".join(parts), j
    return " ".join(parts), start_idx


# Rust
_RS_FN_START_RE = re.compile(
    r"^(\s*)(pub(?:\([^)]*\))?\s+)?(?:default\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?(?:extern\s+(?:\"[^\"]*\"\s+)?)?fn\s+([A-Za-z_]\w*)"
)
_RS_FN_HEADER_RE = re.compile(
    r"fn\s+([A-Za-z_]\w*)(?:<[^({]*>)?\s*(\([^)]*\))(?:\s*->\s*([^{;]+?))?(?:\s+where\b|\s*[{;]|$)"
)
_RS_TYPE_RE = re.compile(
    r"^(pub(?:\([^)]*\))?\s+)?(struct|enum|trait|type)\s+([A-Za-z_]\w*)"
)
_RS_IMPL_RE = re.compile(
    r"^(?:unsafe\s+)?impl(?:<[^>]*>)?\s+(?:([A-Za-z_][\w:<>]*)\s+for\s+)?([A-Za-z_][\w:]*)"
)
_RS_MACRO_RE = re.compile(r"^macro_rules!\s+([A-Za-z_]\w*)")
_RS_MOD_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_]\w*)\s*([;{])")
_RS_USE_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+((?:crate|super|self|[A-Za-z_]\w*)::[\w:*{} ,]+)")


def _rs_attr_start(masked: List[str], decl_idx: int, floor_idx: int = 0) -> int:
    """Walk upward from decl_idx to include contiguous outer `#[...]` attributes."""
    s = decl_idx
    j = decl_idx - 1
    while j >= floor_idx:
        st = masked[j].strip()
        if not st:
            break
        if st.startswith("#[") or (st.endswith("]") and j > floor_idx and "#[" in masked[j - 1]):
            s = j
            j -= 1
            continue
        break
    return s


def _parse_rust(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    masked = _mask_c_family_lines(lines, "rust")
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    i = 0
    n = len(lines)
    while i < n:
        mline = masked[i]
        mstripped = mline.strip()
        if not mstripped or mstripped.startswith("#["):
            i += 1
            continue

        mm = _RS_MOD_RE.match(mline)
        if mm:
            mod_name, delim = mm.group(1), mm.group(2)
            if delim == ";":
                imports.append("mod::" + mod_name)
                i += 1
                continue
            attr_s = _rs_attr_start(masked, i)
            end = _find_masked_brace_end(masked, i)
            symbols.append({
                "kind": "mod",
                "name": mod_name,
                "qualname": mod_name,
                "signature": "",
                "start": attr_s + 1,
                "end": end,
                "exported": mstripped.startswith("pub"),
                "children": [],
            })
            i = max(i + 1, end)
            continue

        mu = _RS_USE_RE.match(lines[i])
        if mu and mstripped.startswith(("use ", "pub ")):
            imports.append(mu.group(1).strip().rstrip(";"))
            i += 1
            continue

        mmac = _RS_MACRO_RE.match(mline)
        if mmac:
            attr_s = _rs_attr_start(masked, i)
            end = _find_masked_brace_end(masked, i)
            symbols.append({
                "kind": "macro",
                "name": mmac.group(1),
                "qualname": mmac.group(1),
                "signature": "!",
                "start": attr_s + 1,
                "end": end,
                "exported": True,
                "children": [],
            })
            i = max(i + 1, end)
            continue

        mt = _RS_TYPE_RE.match(mline)
        if mt:
            attr_s = _rs_attr_start(masked, i)
            end = _find_masked_brace_end(masked, i)
            symbols.append({
                "kind": mt.group(2),
                "name": mt.group(3),
                "qualname": mt.group(3),
                "signature": "",
                "start": attr_s + 1,
                "end": end,
                "exported": bool(mt.group(1)),
                "children": [],
            })
            i = max(i + 1, end)
            continue

        mi = _RS_IMPL_RE.match(mline)
        if mi:
            attr_s = _rs_attr_start(masked, i)
            hdr_text, _ = _collect_header_text(masked, i, max_lines=6)
            mi_full = _RS_IMPL_RE.match(hdr_text) or mi
            trait_name = mi_full.group(1)
            target = mi_full.group(2).split("::")[-1]
            end = _find_masked_brace_end(masked, i)
            methods: List[Dict[str, Any]] = []
            j = i + 1
            while j < min(end, n):
                mf = _RS_FN_START_RE.match(masked[j])
                if mf and mf.group(1):
                    m_attr_s = _rs_attr_start(masked, j, floor_idx=i + 1)
                    m_hdr, _ = _collect_header_text(masked, j, max_lines=10)
                    mend = _find_masked_brace_end(masked, j)
                    mh = _RS_FN_HEADER_RE.search(m_hdr)
                    args = _truncate(mh.group(2), 34) if mh else "()"
                    ret = _truncate(mh.group(3).strip(), 18) if (mh and mh.group(3)) else ""
                    methods.append({
                        "kind": "method",
                        "name": mf.group(3),
                        "qualname": "{}.{}".format(target, mf.group(3)),
                        "signature": args + ("->" + ret if ret else ""),
                        "start": m_attr_s + 1,
                        "end": mend,
                        "exported": bool(mf.group(2)),
                        "children": [],
                    })
                    j = max(j + 1, mend)
                    continue
                j += 1
            symbols.append({
                "kind": "impl",
                "name": target,
                "qualname": target,
                "signature": "({})".format(trait_name) if trait_name else "",
                "start": attr_s + 1,
                "end": end,
                "exported": True,
                "children": methods,
            })
            i = max(i + 1, end)
            continue

        mf = _RS_FN_START_RE.match(mline)
        if mf and not mf.group(1):
            attr_s = _rs_attr_start(masked, i)
            hdr_text, _ = _collect_header_text(masked, i, max_lines=10)
            end = _find_masked_brace_end(masked, i)
            mh = _RS_FN_HEADER_RE.search(hdr_text)
            args = _truncate(mh.group(2), 40) if mh else "()"
            ret = _truncate(mh.group(3).strip(), 18) if (mh and mh.group(3)) else ""
            symbols.append({
                "kind": "fn",
                "name": mf.group(3),
                "qualname": mf.group(3),
                "signature": args + ("->" + ret if ret else ""),
                "start": attr_s + 1,
                "end": end,
                "exported": bool(mf.group(2)),
                "children": [],
            })
            i = max(i + 1, end)
            continue

        i += 1
    return symbols, imports, ""


# Go
_GO_FUNC_START_RE = re.compile(
    r"^func\s+(?:\(([^)]+)\)\s+)?([A-Za-z_]\w*)(?:\[[^\]]*\])?\s*\("
)
_GO_FUNC_HEADER_RE = re.compile(
    r"^func\s+(?:\(([^)]+)\)\s+)?([A-Za-z_]\w*)(?:\[[^\]]*\])?\s*(\([^)]*\))(?:\s*([^{]+))?"
)
_GO_TYPE_BLOCK_RE = re.compile(r"^type\s*\(")
_GO_TYPE_RE = re.compile(
    r"^\s*(?:type\s+)?([A-Za-z_]\w*)(?:\[[^\]]*\])?\s+(?:=\s*)?(struct|interface|[A-Za-z_\[\]*][\w.\[\]*() ]*)"
)
_GO_IMP_RE = re.compile(r'^\s*(?:[A-Za-z_.]\w*\s+)?"([^"]+)"')
_GO_SINGLE_IMP_RE = re.compile(r'^import\s+(?:[A-Za-z_.]\w*\s+)?"([^"]+)"')


def _parse_go(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    masked = _mask_c_family_lines(lines, "go")
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    in_import = False
    in_type_group = False
    i = 0
    n = len(lines)
    while i < n:
        mline = masked[i]
        mstripped = mline.strip()
        if not mstripped:
            i += 1
            continue

        if mstripped.startswith("import ("):
            in_import = True
            i += 1
            continue
        if in_import:
            if mstripped.startswith(")"):
                in_import = False
            else:
                mi = _GO_IMP_RE.match(lines[i])
                if mi:
                    imports.append(mi.group(1))
            i += 1
            continue

        msimp = _GO_SINGLE_IMP_RE.match(lines[i].strip())
        if msimp and mstripped.startswith("import "):
            imports.append(msimp.group(1))
            i += 1
            continue

        if _GO_TYPE_BLOCK_RE.match(mstripped):
            in_type_group = True
            i += 1
            continue
        if in_type_group:
            if mstripped.startswith(")"):
                in_type_group = False
                i += 1
                continue
            mt = _GO_TYPE_RE.match(mline)
            if mt:
                tname = mt.group(1)
                tkind = mt.group(2).strip()
                is_block = tkind in ("struct", "interface") and "{" in mline
                end = _find_masked_brace_end(masked, i) if is_block else i + 1
                symbols.append({
                    "kind": tkind if tkind in ("struct", "interface") else "type",
                    "name": tname,
                    "qualname": tname,
                    "signature": "" if tkind in ("struct", "interface") else _truncate(tkind, 32),
                    "start": i + 1,
                    "end": end,
                    "exported": tname[0].isupper(),
                    "children": [],
                })
                i = max(i + 1, end)
                continue
            i += 1
            continue

        if mline.startswith("type "):
            mt = _GO_TYPE_RE.match(mline)
            if mt:
                tname = mt.group(1)
                tkind = mt.group(2).strip()
                is_block = tkind in ("struct", "interface") and "{" in mline
                end = _find_masked_brace_end(masked, i) if is_block else i + 1
                symbols.append({
                    "kind": tkind if tkind in ("struct", "interface") else "type",
                    "name": tname,
                    "qualname": tname,
                    "signature": "" if tkind in ("struct", "interface") else _truncate(tkind, 32),
                    "start": i + 1,
                    "end": end,
                    "exported": tname[0].isupper(),
                    "children": [],
                })
                i = max(i + 1, end)
                continue

        if _GO_FUNC_START_RE.match(mline):
            hdr_text, _ = _collect_header_text(masked, i, max_lines=10)
            mf = _GO_FUNC_HEADER_RE.match(hdr_text)
            if mf:
                recv = mf.group(1)
                name = mf.group(2)
                args = _truncate(mf.group(3), 38)
                ret = _truncate(mf.group(4).strip(), 18) if mf.group(4) else ""
                end = _find_masked_brace_end(masked, i)
                qual = name
                kind = "fn"
                if recv:
                    recv_type = recv.strip().split()[-1].lstrip("*")
                    # Strip Go generic type params from receiver e.g. Store[T] -> Store
                    recv_type = recv_type.split("[", 1)[0]
                    qual = "{}.{}".format(recv_type, name)
                    kind = "method"
                symbols.append({
                    "kind": kind,
                    "name": name,
                    "qualname": qual,
                    "signature": args + ("->" + ret if ret else ""),
                    "start": i + 1,
                    "end": end,
                    "exported": name[0].isupper(),
                    "children": [],
                })
                i = max(i + 1, end)
                continue
        i += 1
    return symbols, imports, ""


# Dart / Java / C# / Kotlin / Swift / C / C++
_OOP_CLASS_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|abstract|final|sealed|open|data|static|partial)\s+)*"
    r"(class|interface|enum|mixin|struct|record|protocol|extension)\s+([A-Za-z_]\w*)"
)
_OOP_METHOD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|final|override|virtual|abstract|async|suspend|inline|extern)\s+)*"
    r"(?:(?:fun|func)\s+|[\w<>\[\]?.,*&\s]+\s+)([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*(\([^)]*\))\s*(?:async\s*)?(?:throws\s+[\w,\s]+)?\{"
)
_OOP_IMP_RE = re.compile(r"""^\s*(?:import\s+['"]([^'"]+)['"]|import\s+([\w.]+)|#include\s+"([^"]+)"|using\s+([\w.]+)\s*;)""")
_OOP_SKIP = {"if", "for", "while", "switch", "catch", "else", "synchronized", "lock", "using", "return"}


def _parse_oop(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        mi = _OOP_IMP_RE.match(line)
        if mi:
            spec = mi.group(1) or mi.group(2) or mi.group(3) or mi.group(4)
            if spec:
                imports.append(spec)
            i += 1
            continue
        mc = _OOP_CLASS_RE.match(line)
        if mc:
            kind, name = mc.group(1), mc.group(2)
            end = find_brace_block_end(lines, i)
            methods: List[Dict[str, Any]] = []
            for j in range(i + 1, min(end, n)):
                mm = _OOP_METHOD_RE.match(lines[j])
                if mm and mm.group(1) not in _OOP_SKIP:
                    mname = mm.group(1)
                    mend = find_brace_block_end(lines, j)
                    methods.append({
                        "kind": "method",
                        "name": mname,
                        "qualname": "{}.{}".format(name, mname),
                        "signature": _truncate(mm.group(2), 36),
                        "start": j + 1,
                        "end": mend,
                        "exported": not mname.startswith("_"),
                        "children": [],
                    })
            symbols.append({
                "kind": kind,
                "name": name,
                "qualname": name,
                "signature": "",
                "start": i + 1,
                "end": end,
                "exported": not name.startswith("_"),
                "children": methods,
            })
            i = max(i + 1, end)
            continue
        mm = _OOP_METHOD_RE.match(line)
        if mm and mm.group(1) not in _OOP_SKIP and not line[0].isspace():
            end = find_brace_block_end(lines, i)
            symbols.append({
                "kind": "fn",
                "name": mm.group(1),
                "qualname": mm.group(1),
                "signature": _truncate(mm.group(2), 40),
                "start": i + 1,
                "end": end,
                "exported": not mm.group(1).startswith("_"),
                "children": [],
            })
            i = max(i + 1, end)
            continue
        i += 1
    return symbols, imports, ""


# Lua / Luau
_LUA_FN_RE = re.compile(r"^\s*(local\s+)?function\s+([A-Za-z_][\w.:]*)\s*(\([^)]*\))")
_LUA_ASSIGN_FN_RE = re.compile(r"^\s*(local\s+)?([A-Za-z_][\w.]*)\s*=\s*function\s*(\([^)]*\))")
_LUA_REQ_RE = re.compile(r"""require\s*\(?\s*['"]([^'"]+)['"]\s*\)?""")


def _parse_lua(text: str, lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = [m.group(1) for m in _LUA_REQ_RE.finditer(text)]
    for idx, line in enumerate(lines):
        m = _LUA_FN_RE.match(line) or _LUA_ASSIGN_FN_RE.match(line)
        if m:
            is_local = bool(m.group(1))
            name = m.group(2)
            args = _truncate(m.group(3), 38)
            end = find_lua_block_end(lines, idx)
            symbols.append({
                "kind": "fn",
                "name": name.split(":")[-1].split(".")[-1],
                "qualname": name,
                "signature": args,
                "start": idx + 1,
                "end": end,
                "exported": not is_local,
                "children": [],
            })
    return symbols, imports, ""


# JSON / YAML / TOML / CSS / HTML / Markdown / Shell
def _parse_json(text: str, path_name: str) -> Tuple[List[Dict[str, Any]], List[str], str]:
    try:
        data = json.loads(text)
    except Exception:
        return [], [], ""
    if not isinstance(data, dict):
        return [], [], "json array ({} items)".format(len(data)) if isinstance(data, list) else ""
    if path_name == "package.json":
        bits: List[str] = []
        if data.get("name"):
            bits.append("pkg:" + str(data["name"]))
        scripts = data.get("scripts")
        if isinstance(scripts, dict) and scripts:
            bits.append("scripts:[{}]".format(",".join(list(scripts.keys())[:8])))
        deps = data.get("dependencies")
        if isinstance(deps, dict) and deps:
            top_deps = list(deps.keys())[:8]
            extra = "+{}".format(len(deps) - len(top_deps)) if len(deps) > len(top_deps) else ""
            bits.append("deps:[{}{}]".format(",".join(top_deps), extra))
        dev_deps = data.get("devDependencies")
        if isinstance(dev_deps, dict) and dev_deps:
            bits.append("devDeps:{}".format(len(dev_deps)))
        return [], [], " | ".join(bits)
    keys = list(data.keys())[:10]
    more = "+{}".format(len(data) - len(keys)) if len(data) > len(keys) else ""
    return [], [], "keys: " + ", ".join(keys) + more


def _parse_yaml(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    keys: List[str] = []
    symbols: List[Dict[str, Any]] = []
    for idx, line in enumerate(lines):
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*:", line)
        if m:
            k = m.group(1)
            keys.append(k)
            if len(symbols) < 12:
                symbols.append({
                    "kind": "key",
                    "name": k,
                    "qualname": k,
                    "signature": "",
                    "start": idx + 1,
                    "end": idx + 1,
                    "exported": True,
                    "children": [],
                })
    summary = "keys: " + ", ".join(keys[:10]) + ("+{}".format(len(keys) - 10) if len(keys) > 10 else "") if keys else ""
    return symbols, [], summary


def _parse_toml(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    sections: List[str] = []
    symbols: List[Dict[str, Any]] = []
    for idx, line in enumerate(lines):
        m = re.match(r"^\[+([^\]]+)\]+", line.strip())
        if m:
            sec = m.group(1).strip()
            sections.append(sec)
            if len(symbols) < 12:
                symbols.append({
                    "kind": "section",
                    "name": sec,
                    "qualname": sec,
                    "signature": "",
                    "start": idx + 1,
                    "end": idx + 1,
                    "exported": True,
                    "children": [],
                })
    summary = "sections: " + ", ".join(sections[:10]) if sections else ""
    return symbols, [], summary


def _parse_css(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    selectors: List[str] = []
    for line in lines:
        m = re.match(r"^([.#@:A-Za-z][^{;]{1,40})\{", line.strip())
        if m:
            sel = m.group(1).strip()
            if sel not in selectors:
                selectors.append(sel)
            if len(selectors) >= 8:
                break
    return [], [], "rules: " + ", ".join(selectors) if selectors else ""


def _parse_html_sfc(text: str, lines: List[str], lang: str) -> Tuple[List[Dict[str, Any]], List[str], str]:
    if lang in ("vue", "svelte"):
        m = re.search(r"<script[^>]*>([\s\S]*?)</script>", text, re.IGNORECASE)
        if m:
            script_text = m.group(1)
            prefix_lines = text[: m.start(1)].count("\n")
            syms, imps, _ = _parse_js_ts(script_text, script_text.splitlines(), "tsx")
            for s in syms:
                s["start"] += prefix_lines
                s["end"] += prefix_lines
                for c in s.get("children", []):
                    c["start"] += prefix_lines
                    c["end"] += prefix_lines
            return syms, imps, ""
    title_m = re.search(r"<title[^>]*>([^<]+)</title>", text, re.IGNORECASE)
    ids = re.findall(r'id="([^"]+)"', text)[:6]
    bits: List[str] = []
    if title_m:
        bits.append("title:" + _truncate(title_m.group(1), 28))
    if ids:
        bits.append("ids:#" + ",#".join(ids))
    return [], [], " | ".join(bits)


def _parse_markdown(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    headings: List[str] = []
    symbols: List[Dict[str, Any]] = []
    for idx, line in enumerate(lines):
        m = re.match(r"^(#{1,3})\s+(.+)", line)
        if m:
            h = _truncate(m.group(2).strip(), 36)
            headings.append(h)
            if len(symbols) < 10:
                symbols.append({
                    "kind": "section",
                    "name": h,
                    "qualname": h,
                    "signature": "",
                    "start": idx + 1,
                    "end": idx + 1,
                    "exported": True,
                    "children": [],
                })
    return symbols, [], "headings: " + ", ".join(headings[:6]) if headings else ""


def _parse_shell(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    for idx, line in enumerate(lines):
        m = re.match(r"^\s*(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\s*\)\s*\{?", line) or re.match(
            r"^\s*function\s+([A-Za-z_][\w-]*)\s*(?:\([^)]*\))?\s*\{", line, re.IGNORECASE
        )
        if m:
            end = find_brace_block_end(lines, idx) if "{" in line else idx + 1
            symbols.append({
                "kind": "fn",
                "name": m.group(1),
                "qualname": m.group(1),
                "signature": "",
                "start": idx + 1,
                "end": end,
                "exported": True,
                "children": [],
            })
    return symbols, [], ""


def _find_ruby_end(lines: List[str], start_idx: int, max_scan: int = 1200) -> int:
    depth = 0
    open_re = re.compile(r"^\s*(?:class|module|def|if|unless|case|while|until|for|begin)\b|\bdo\s*(?:\|[^|]*\|)?\s*$")
    end_re = re.compile(r"^\s*end\b")
    limit = min(len(lines), start_idx + max_scan)
    for i in range(start_idx, limit):
        ln = lines[i].split("#", 1)[0]
        if open_re.search(ln):
            depth += 1
        if end_re.search(ln):
            depth -= 1
            if depth <= 0:
                return i + 1
    return min(len(lines), start_idx + 1)


def _parse_ruby(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    cur_cls: Optional[Dict[str, Any]] = None
    for idx, line in enumerate(lines):
        req_m = re.match(r"^\s*require(?:_relative)?\s+['\"]([^'\"]+)['\"]", line)
        if req_m:
            imports.append(req_m.group(1))
            continue
        cls_m = re.match(r"^\s*(class|module)\s+([A-Z][\w:]*)", line)
        if cls_m:
            end = _find_ruby_end(lines, idx)
            node = {
                "kind": cls_m.group(1),
                "name": cls_m.group(2),
                "qualname": cls_m.group(2),
                "signature": "",
                "start": idx + 1,
                "end": end,
                "exported": True,
                "children": [],
            }
            symbols.append(node)
            cur_cls = node
            continue
        fn_m = re.match(r"^\s*def\s+(?:self\.)?([A-Za-z_][\w?!]*)\s*(\([^)]*\))?", line)
        if fn_m:
            end = _find_ruby_end(lines, idx)
            fname = fn_m.group(1)
            sig = fn_m.group(2) or "()"
            in_cls = cur_cls is not None and (idx + 1) <= int(cur_cls["end"])
            qname = f"{cur_cls['name']}.{fname}" if in_cls and cur_cls else fname
            fnode = {
                "kind": "method" if in_cls else "fn",
                "name": fname,
                "qualname": qname,
                "signature": sig,
                "start": idx + 1,
                "end": end,
                "exported": not fname.startswith("_"),
                "children": [],
            }
            if in_cls and cur_cls is not None:
                cur_cls["children"].append(fnode)
            else:
                symbols.append(fnode)
    return symbols, imports, ""


def _parse_php(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    cur_cls: Optional[Dict[str, Any]] = None
    for idx, line in enumerate(lines):
        use_m = re.match(r"^\s*(?:use|require_once|include_once)\s+['\"]?([A-Za-z0-9_\\./-]+)", line)
        if use_m:
            imports.append(use_m.group(1))
            continue
        cls_m = re.match(r"^\s*(?:abstract\s+|final\s+|readonly\s+)*(class|interface|trait|enum)\s+([A-Za-z_]\w*)", line)
        if cls_m:
            end = find_brace_block_end(lines, idx)
            node = {
                "kind": cls_m.group(1),
                "name": cls_m.group(2),
                "qualname": cls_m.group(2),
                "signature": "",
                "start": idx + 1,
                "end": end,
                "exported": True,
                "children": [],
            }
            symbols.append(node)
            cur_cls = node
            continue
        fn_m = re.match(
            r"^\s*(?:public|protected|private|static|abstract|final|\s)*function\s+&?([A-Za-z_]\w*)\s*(\([^)]*\))(?:\s*:\s*\??([A-Za-z0-9_\\|]+))?",
            line,
        )
        if fn_m:
            end = find_brace_block_end(lines, idx) if "{" in line or (idx + 1 < len(lines) and "{" in lines[idx + 1]) else idx + 1
            fname = fn_m.group(1)
            ret = f"->{fn_m.group(3)}" if fn_m.group(3) else ""
            in_cls = cur_cls is not None and (idx + 1) <= int(cur_cls["end"])
            qname = f"{cur_cls['name']}.{fname}" if in_cls and cur_cls else fname
            fnode = {
                "kind": "method" if in_cls else "fn",
                "name": fname,
                "qualname": qname,
                "signature": (fn_m.group(2) or "()") + ret,
                "start": idx + 1,
                "end": end,
                "exported": "private" not in line,
                "children": [],
            }
            if in_cls and cur_cls is not None:
                cur_cls["children"].append(fnode)
            else:
                symbols.append(fnode)
    return symbols, imports, ""


def _parse_sql(lines: List[str]) -> Tuple[List[Dict[str, Any]], List[str], str]:
    symbols: List[Dict[str, Any]] = []
    ddl_re = re.compile(
        r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+|MATERIALIZED\s+|UNIQUE\s+)?"
        r"(TABLE|VIEW|FUNCTION|PROCEDURE|INDEX|TRIGGER|TYPE)\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"']?([A-Za-z_][\w.]*)[`\"']?",
        re.IGNORECASE,
    )
    for idx, line in enumerate(lines):
        m = ddl_re.match(line)
        if not m:
            continue
        kind = m.group(1).lower()
        name = m.group(2)
        end = idx + 1
        for j in range(idx, min(len(lines), idx + 300)):
            end = j + 1
            if ";" in lines[j] and kind in ("table", "view", "index", "type"):
                break
            if re.search(r"\bEND\s*;|\$\$\s*;", lines[j], re.IGNORECASE):
                break
        symbols.append({
            "kind": kind,
            "name": name,
            "qualname": name,
            "signature": "",
            "start": idx + 1,
            "end": end,
            "exported": True,
            "children": [],
        })
    return symbols, [], ""


def _parse_modern_polyglot(lines: List[str], lang: str) -> Tuple[List[Dict[str, Any]], List[str], str]:
    """Fast structural AST/symbol extraction for GraphQL, Protobuf, Zig, Elixir, and R."""
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    for idx, line in enumerate(lines):
        if lang == "graphql":
            m = re.match(r"^\s*(type|input|interface|enum|union|scalar|fragment)\s+([A-Za-z_]\w*)", line)
            if m:
                end = find_brace_block_end(lines, idx) if "{" in line else idx + 1
                symbols.append({"kind": m.group(1), "name": m.group(2), "qualname": m.group(2), "signature": "", "start": idx + 1, "end": end, "exported": True, "children": []})
        elif lang == "proto":
            im = re.match(r'^\s*import\s+"([^"]+)"', line)
            if im:
                imports.append(im.group(1))
                continue
            m = re.match(r"^\s*(message|service|enum|rpc)\s+([A-Za-z_]\w*)", line)
            if m:
                end = find_brace_block_end(lines, idx) if "{" in line else idx + 1
                symbols.append({"kind": m.group(1), "name": m.group(2), "qualname": m.group(2), "signature": "", "start": idx + 1, "end": end, "exported": True, "children": []})
        elif lang == "zig":
            im = re.search(r'@import\("([^"]+)"\)', line)
            if im:
                imports.append(im.group(1))
            m = re.match(r"^\s*(?:pub\s+)?fn\s+([A-Za-z_]\w*)\s*(\([^)]*\))", line) or re.match(
                r"^\s*(?:pub\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:packed\s+|extern\s+)?(struct|enum|union)\b", line
            )
            if m:
                end = find_brace_block_end(lines, idx)
                is_fn = "fn " in line
                symbols.append({
                    "kind": "fn" if is_fn else m.group(2),
                    "name": m.group(1),
                    "qualname": m.group(1),
                    "signature": m.group(2) if is_fn else "",
                    "start": idx + 1,
                    "end": end,
                    "exported": line.lstrip().startswith("pub "),
                    "children": [],
                })
        elif lang == "elixir":
            im = re.match(r"^\s*(?:alias|use|import)\s+([A-Z][\w.]*)", line)
            if im:
                imports.append(im.group(1))
                continue
            m = re.match(r"^\s*(defmodule|def|defp|defmacro)\s+([A-Za-z_][\w.?!]*)\s*(\([^)]*\))?", line)
            if m:
                end = _find_ruby_end(lines, idx)
                kind = "module" if m.group(1) == "defmodule" else "fn"
                symbols.append({
                    "kind": kind,
                    "name": m.group(2),
                    "qualname": m.group(2),
                    "signature": m.group(3) or "",
                    "start": idx + 1,
                    "end": end,
                    "exported": m.group(1) != "defp",
                    "children": [],
                })
        elif lang == "r":
            m = re.match(r"^\s*([A-Za-z_.][\w.]*)\s*(?:<-|=)\s*function\s*(\([^)]*\))", line)
            if m:
                end = find_brace_block_end(lines, idx) if "{" in line else idx + 1
                symbols.append({"kind": "fn", "name": m.group(1), "qualname": m.group(1), "signature": m.group(2), "start": idx + 1, "end": end, "exported": True, "children": []})
    return symbols, imports, ""

_JS_TS_EXTS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"})
_NODE_TS_AST_SCRIPT = Path(__file__).resolve().parent / "vibe_ts_ast.mjs"


def _run_node_ts_ast_batch(
    root: Path,
    file_paths: List[Path],
    timeout: float = 10.0,
    sources: Optional[Dict[str, str]] = None,
) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    """Batch-parse JS/TS/JSX/TSX files via a single Node vibe_ts_ast.mjs spawn.

    Returns (parser_name, {abs_path_str: ast_entry}). On missing Node, timeout,
    or any error, returns ("", {}) so callers fall back cleanly to _parse_js_ts.
    """
    if not file_paths:
        return "", {}
    node_bin = shutil.which("node")
    if not node_bin or not _NODE_TS_AST_SCRIPT.is_file():
        return "", {}

    abs_paths = [str(p.resolve()) for p in file_paths]
    req_obj: Dict[str, Any] = {"root": str(root.resolve()), "files": abs_paths}
    if sources:
        req_obj["sources"] = sources
    payload = json.dumps(req_obj, separators=(",", ":"))
    try:
        proc = subprocess.run(
            [node_bin, str(_NODE_TS_AST_SCRIPT), "--batch"],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "", {}

    if proc.returncode != 0 or not proc.stdout:
        return "", {}

    try:
        data = json.loads(proc.stdout)
    except Exception:
        return "", {}

    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        return "", {}

    parser_name = str(data.get("parser") or "node-lexer")
    raw_files = data["files"]
    out: Dict[str, Dict[str, Any]] = {}
    for key, val in raw_files.items():
        if isinstance(key, str) and isinstance(val, dict):
            out[key] = val
    return parser_name, out


def _convert_node_ast_result(
    ast_entry: Dict[str, Any],
) -> Optional[Tuple[List[Dict[str, Any]], List[str], Dict[str, List[str]]]]:
    """Map vibe_ts_ast.mjs per-file output into vibe_map's symbol/import schema."""
    if not isinstance(ast_entry, dict) or ast_entry.get("error"):
        return None
    raw_syms = ast_entry.get("symbols")
    raw_imps = ast_entry.get("imports")
    if not isinstance(raw_syms, list) or not isinstance(raw_imps, list):
        return None

    symbols: List[Dict[str, Any]] = []
    for sym in raw_syms:
        if not isinstance(sym, dict):
            continue
        name = str(sym.get("name") or "").strip()
        if not name:
            continue
        kind = str(sym.get("kind") or "fn")
        try:
            start = max(1, int(sym.get("start") or 1))
            end = max(start, int(sym.get("end") or start))
        except (TypeError, ValueError):
            continue
        sig = str(sym.get("sig") or "")
        exported = bool(sym.get("exported", False))

        children: List[Dict[str, Any]] = []
        raw_methods = sym.get("methods")
        if isinstance(raw_methods, list):
            for m in raw_methods:
                if not isinstance(m, dict):
                    continue
                mname = str(m.get("name") or "").strip()
                if not mname:
                    continue
                try:
                    mstart = max(1, int(m.get("start") or start))
                    mend = max(mstart, int(m.get("end") or mstart))
                except (TypeError, ValueError):
                    continue
                children.append({
                    "kind": str(m.get("kind") or "method"),
                    "name": mname,
                    "qualname": "{}.{}".format(name, mname),
                    "signature": str(m.get("sig") or ""),
                    "start": mstart,
                    "end": mend,
                    "exported": bool(m.get("exported", True)),
                    "children": [],
                })

        symbols.append({
            "kind": kind,
            "name": name,
            "qualname": name,
            "signature": sig,
            "start": start,
            "end": end,
            "exported": exported,
            "children": children,
        })

    imports: List[str] = []
    seen_imp: Set[str] = set()
    for imp in raw_imps:
        if isinstance(imp, str) and imp and imp not in seen_imp:
            seen_imp.add(imp)
            imports.append(imp)

    calls: Dict[str, List[str]] = {}
    raw_calls = ast_entry.get("calls")
    if isinstance(raw_calls, dict):
        for k, v in raw_calls.items():
            if isinstance(k, str) and isinstance(v, list):
                cleaned = [str(c) for c in v if isinstance(c, str) and c]
                if cleaned:
                    calls[k] = cleaned

    return symbols, imports, calls


def parse_file_symbols(
    path: Path,
    root: Path,
    text: Optional[str] = None,
    stat_result: Optional[os.stat_result] = None,
    node_ast: Optional[Dict[str, Any]] = None,
    allow_node_single: bool = True,
) -> Optional[Dict[str, Any]]:
    """Parse a single file into a structured symbol & import record."""
    had_inline_text = text is not None
    if text is None:
        text = vc.read_text_safe(path)
    if text is None:
        return None
    lines = text.splitlines()
    lang = vc.detect_language(path)
    rel = vc.rel_posix(path, root)
    calls: Dict[str, List[str]] = {}

    if lang == "python":
        syms, imps, note = _parse_python(text, lines)
    elif lang in ("typescript", "tsx", "javascript", "jsx"):
        effective_ast = node_ast
        if effective_ast is None and allow_node_single and had_inline_text:
            abs_key = str(path.resolve())
            _, single_map = _run_node_ts_ast_batch(
                root, [path], timeout=5.0, sources={abs_key: text}
            )
            effective_ast = single_map.get(abs_key)
        converted = _convert_node_ast_result(effective_ast) if effective_ast is not None else None
        if converted is not None:
            syms, imps, calls = converted
            note = ""
        else:
            syms, imps, note = _parse_js_ts(text, lines, lang)
    elif lang == "rust":
        syms, imps, note = _parse_rust(lines)
    elif lang == "go":
        syms, imps, note = _parse_go(lines)
    elif lang in ("dart", "java", "csharp", "kotlin", "swift", "cpp", "c", "scala"):
        syms, imps, note = _parse_oop(lines)
    elif lang == "ruby":
        syms, imps, note = _parse_ruby(lines)
    elif lang == "php":
        syms, imps, note = _parse_php(lines)
    elif lang == "sql":
        syms, imps, note = _parse_sql(lines)
    elif lang in ("graphql", "proto", "zig", "elixir", "r"):
        syms, imps, note = _parse_modern_polyglot(lines, lang)
    elif lang in ("lua", "luau"):
        syms, imps, note = _parse_lua(text, lines)
    elif lang == "json":
        syms, imps, note = _parse_json(text, path.name.lower())
    elif lang == "yaml":
        syms, imps, note = _parse_yaml(lines)
    elif lang == "toml":
        syms, imps, note = _parse_toml(lines)
    elif lang in ("css", "scss"):
        syms, imps, note = _parse_css(lines)
    elif lang in ("html", "vue", "svelte"):
        syms, imps, note = _parse_html_sfc(text, lines, lang)
    elif lang == "markdown":
        syms, imps, note = _parse_markdown(lines)
    elif lang in ("shell", "powershell"):
        syms, imps, note = _parse_shell(lines)
    else:
        syms, imps, note = [], [], ""

    try:
        st = stat_result if stat_result is not None else path.stat()
        mtime = st.st_mtime
        mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
        size = st.st_size
    except OSError:
        mtime = 0.0
        mtime_ns = 0
        size = 0

    record: Dict[str, Any] = {
        "path": rel,
        "lang": lang,
        "lines": len(lines),
        "chars": len(text),
        "mtime": mtime,
        "mtime_ns": mtime_ns,
        "size": size,
        "symbols": syms,
        "imports": imps,
        "deps": [],
        "summary_note": note,
        "score": 0.0,
        "fan_in": 0,
    }
    if calls:
        record["calls"] = calls
    return record


# ---------------------------------------------------------------------------
# Internal Dependency Resolution & File Importance Scoring
# ---------------------------------------------------------------------------

def _resolve_dependencies(records: List[Dict[str, Any]]) -> None:
    by_path: Dict[str, Dict[str, Any]] = {r["path"]: r for r in records}
    by_stem: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        p = Path(r["path"])
        by_stem[p.stem].append(r["path"])

    js_exts = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", "/index.ts", "/index.tsx", "/index.js", "/index.jsx")

    for rec in records:
        src_path = rec["path"]
        src_dir = Path(src_path).parent
        lang = rec["lang"]
        resolved: List[str] = []
        seen: Set[str] = set()

        for imp in rec.get("imports", []):
            target: Optional[str] = None
            if lang == "python":
                if imp.startswith("."):
                    dots = len(imp) - len(imp.lstrip("."))
                    rest = imp.lstrip(".")
                    base = src_dir
                    for _ in range(dots - 1):
                        base = base.parent
                    parts = [p for p in rest.split(".") if p]
                    cand_base = (base / "/".join(parts)).as_posix() if parts else base.as_posix()
                    cand_base = cand_base.lstrip("./")
                    for cand in (cand_base + ".py", cand_base + "/__init__.py"):
                        if cand in by_path:
                            target = cand
                            break
                else:
                    mod_path = imp.replace(".", "/")
                    candidates = [
                        mod_path + ".py",
                        mod_path + "/__init__.py",
                        "src/" + mod_path + ".py",
                        "src/" + mod_path + "/__init__.py",
                    ]
                    if src_dir.as_posix() not in ("", "."):
                        candidates.append((src_dir / (mod_path + ".py")).as_posix())
                        candidates.append((src_dir / (mod_path + "/__init__.py")).as_posix())
                    for cand in candidates:
                        if cand in by_path:
                            target = cand
                            break
                    if target is None and "." not in imp and imp in by_stem and len(by_stem[imp]) == 1:
                        target = by_stem[imp][0]

            elif lang in ("typescript", "tsx", "javascript", "jsx", "vue", "svelte"):
                if imp.startswith("."):
                    joined = os.path.normpath((src_dir / imp).as_posix()).replace("\\", "/")
                    if joined.startswith("./"):
                        joined = joined[2:]
                    for ext in js_exts:
                        cand = joined + ext
                        if cand in by_path:
                            target = cand
                            break
                elif imp.startswith("@/") or imp.startswith("~/"):
                    stripped = imp[2:]
                    for prefix in ("src/", ""):
                        for ext in js_exts:
                            cand = prefix + stripped + ext
                            if cand in by_path:
                                target = cand
                                break
                        if target:
                            break

            elif lang == "rust":
                stem = imp.split("::")[-1]
                for cand in (
                    (src_dir / (stem + ".rs")).as_posix(),
                    (src_dir / stem / "mod.rs").as_posix(),
                    "src/" + stem + ".rs",
                    "src/" + stem + "/mod.rs",
                ):
                    if cand in by_path:
                        target = cand
                        break

            else:
                stem = Path(imp.replace(".", "/")).stem
                if stem in by_stem and len(by_stem[stem]) == 1:
                    target = by_stem[stem][0]

            if target and target != src_path and target not in seen:
                seen.add(target)
                resolved.append(target)

        rec["deps"] = resolved

    fan_in: Counter = Counter()
    for rec in records:
        for dep in rec["deps"]:
            fan_in[dep] += 1
    for rec in records:
        rec["fan_in"] = fan_in.get(rec["path"], 0)


_ENTRY_STEMS = {
    "main", "index", "app", "server", "cli", "__init__", "lib", "mod",
    "program", "startup", "router", "routes", "schema", "models", "config",
}
_MANIFEST_NAMES = {
    "package.json", "pyproject.toml", "setup.py", "cargo.toml", "go.mod",
    "pubspec.yaml", "makefile", "dockerfile", "readme.md",
}
_TEST_PAT = re.compile(r"(?:^|/)(?:tests?|__tests__|spec|specs|fixtures?|mocks?)/|(?:^|/)(?:test_[^/]+|[^/]+_(?:test|spec)\.[^/]+|[^/]+\.(?:test|spec)\.[^/]+)$", re.IGNORECASE)


def _score_files(records: List[Dict[str, Any]]) -> None:
    for rec in records:
        rel = rec["path"]
        p = Path(rel)
        name_l = p.name.lower()
        stem_l = p.stem.lower()
        score = 10.0

        if stem_l in _ENTRY_STEMS:
            score += 38.0
        if name_l in _MANIFEST_NAMES:
            score += 34.0
        parts = [pt.lower() for pt in p.parts[:-1]]
        if any(pt in ("src", "lib", "app", "core", "pkg", "scripts", "internal", "api") for pt in parts):
            score += 18.0
        if _TEST_PAT.search(rel):
            score -= 32.0
        if rec["lang"] in ("css", "scss", "markdown", "json", "yaml", "toml") and name_l not in _MANIFEST_NAMES:
            score -= 10.0

        sym_count = len(rec["symbols"]) + sum(len(s.get("children", [])) for s in rec["symbols"])
        score += min(25.0, sym_count * 2.2)
        score += min(48.0, rec["fan_in"] * 12.0)
        # Mildly favor shallower paths
        score -= min(12.0, len(parts) * 2.0)
        rec["score"] = round(score, 1)


# ---------------------------------------------------------------------------
# Formatting & Budgeted Rendering
# ---------------------------------------------------------------------------

def _format_full_file(rec: Dict[str, Any]) -> str:
    header_extra = ""
    if rec["fan_in"] >= 2:
        header_extra = " [hub <-{}]".format(rec["fan_in"])
    lines_out = ["{} ({}L){}".format(rec["path"], rec["lines"], header_extra)]

    syms = rec["symbols"]
    if not syms and rec["summary_note"]:
        lines_out.append("  " + rec["summary_note"])
        return "\n".join(lines_out)

    for sym in syms:
        kind = sym["kind"]
        name = sym.get("qualname") or sym["name"]
        sig = sym.get("signature", "")
        span = "[L{}-{}]".format(sym["start"], sym["end"]) if sym["end"] > sym["start"] else "[L{}]".format(sym["start"])
        children = sym.get("children", [])
        if children:
            # Render class/impl + compact method list
            m_parts: List[str] = []
            for ch in children[:14]:
                c_span = "[L{}-{}]".format(ch["start"], ch["end"])
                m_parts.append("{}{} {}".format(ch["name"], ch.get("signature", ""), c_span))
            if len(children) > 14:
                m_parts.append("+{} more".format(len(children) - 14))
            lines_out.append("  {} {}{} {}: {}".format(kind, name, sig, span, ", ".join(m_parts)))
        else:
            lines_out.append("  {} {}{} {}".format(kind, name, sig, span))
    return "\n".join(lines_out)


def _format_compact_file(rec: Dict[str, Any]) -> str:
    syms = rec["symbols"]
    if syms:
        names = [
            "{} {}".format(s["kind"], s["name"]) if s["kind"] in ("class", "interface", "struct", "trait", "enum") else s["name"]
            for s in syms[:6]
        ]
        more = " +{}".format(len(syms) - 6) if len(syms) > 6 else ""
        detail = ", ".join(names) + more
    elif rec["summary_note"]:
        detail = rec["summary_note"]
    else:
        detail = rec["lang"]
    return "{} ({}L) — {}".format(rec["path"], rec["lines"], detail)


def render_map(
    root: Path,
    records: List[Dict[str, Any]],
    budget_tokens: int,
    show_deps: bool = False,
) -> str:
    total_files = len(records)
    total_loc = sum(r["lines"] for r in records)
    lang_counts = Counter(r["lang"] for r in records)
    top_langs = ", ".join(l for l, _ in lang_counts.most_common(4))

    header = "# MAP: {} ({:,} files | {:,} LOC | {})".format(
        root.name or str(root), total_files, total_loc, top_langs or "empty"
    )
    if not records:
        return header + "\n(no matching source files found)"

    # Build optional deps section first so we can budget accurately
    deps_block = ""
    if show_deps:
        dep_lines: List[str] = ["", "## Dependencies"]
        hubs = [r for r in sorted(records, key=lambda x: (-x["fan_in"], x["path"])) if r["fan_in"] >= 1]
        if hubs:
            hub_str = ", ".join("{} (<-{})".format(h["path"], h["fan_in"]) for h in hubs[:8])
            dep_lines.append("Hubs: " + hub_str)
        edges = [r for r in sorted(records, key=lambda x: (-x["score"], x["path"])) if r["deps"]]
        if edges:
            max_edges = min(len(edges), max(8, budget_tokens // 60))
            for r in edges[:max_edges]:
                dep_lines.append("{} -> {}".format(r["path"], ", ".join(r["deps"][:8])))
            if len(edges) > max_edges:
                dep_lines.append("... +{} more dependency edges".format(len(edges) - max_edges))
        else:
            dep_lines.append("(no internal module edges detected)")
        deps_block = "\n".join(dep_lines)

    budget_chars = int(budget_tokens * 3.7)
    reserved_chars = len(header) + len(deps_block) + 120
    avail_chars = max(250, budget_chars - reserved_chars)

    ranked = sorted(records, key=lambda r: (-r["score"], r["path"]))

    full_entries: List[Tuple[str, str]] = []
    compact_entries: List[Tuple[str, str]] = []
    omitted: List[Dict[str, Any]] = []

    used = 0
    # Pass 1: allocate up to ~75% of budget to full outlines for highest-value files
    full_cap = int(avail_chars * 0.78) if len(ranked) > 6 else avail_chars
    idx = 0
    while idx < len(ranked):
        rec = ranked[idx]
        block = _format_full_file(rec)
        cost = len(block) + 1
        if used + cost <= full_cap or (not full_entries and used + cost <= avail_chars):
            full_entries.append((rec["path"], block))
            used += cost
            idx += 1
        else:
            break

    # Pass 2: remaining files get 1-line summaries until budget reached
    while idx < len(ranked):
        rec = ranked[idx]
        line = _format_compact_file(rec)
        cost = len(line) + 1
        if used + cost <= avail_chars:
            compact_entries.append((rec["path"], line))
            used += cost
            idx += 1
        else:
            omitted = ranked[idx:]
            break

    out_parts: List[str] = [header]
    if full_entries:
        out_parts.append("## Core Architecture")
        for _, block in sorted(full_entries, key=lambda x: x[0]):
            out_parts.append(block)
    if compact_entries:
        out_parts.append("## Other Files")
        for _, line in sorted(compact_entries, key=lambda x: x[0]):
            out_parts.append(line)
    if omitted:
        dir_counts = Counter(str(Path(r["path"]).parent.as_posix()) for r in omitted)
        top_dirs = ", ".join("{}({})".format(d, c) for d, c in dir_counts.most_common(6))
        out_parts.append(
            "... +{} more files omitted for budget [{}] (use --focus <dir> or raise --budget)".format(
                len(omitted), top_dirs
            )
        )
    if deps_block:
        out_parts.append(deps_block)

    return "\n".join(out_parts)


INDEX_VERSION = 3


def build_dep_graph(
    records: List[Dict[str, Any]],
) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """Return (imports_map, callers_map) for internal resolved file dependencies."""
    imports_map: Dict[str, List[str]] = {}
    callers_sets: Dict[str, Set[str]] = defaultdict(set)
    for rec in records:
        p = rec["path"]
        deps = list(rec.get("deps", []))
        imports_map[p] = deps
        for dep in deps:
            callers_sets[dep].add(p)
    callers_map: Dict[str, List[str]] = {
        rec["path"]: sorted(callers_sets.get(rec["path"], set()))
        for rec in records
    }
    return imports_map, callers_map


def save_index(
    root: Path,
    records: List[Dict[str, Any]],
    base_root: Optional[Path] = None,
) -> Path:
    vibe_dir = vc.ensure_vibe_dir(root)
    idx_path = vibe_dir / "index.json"
    payload = {
        "version": INDEX_VERSION,
        "root": str(root.resolve()),
        "base_root": str((base_root or root).resolve()),
        "generated_at": int(time.time()),
        "file_count": len(records),
        "files": {r["path"]: r for r in records},
    }
    idx_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return idx_path


def load_index(root: Path) -> Optional[Dict[str, Any]]:
    idx_path = root.resolve() / ".vibe" / "index.json"
    if not idx_path.is_file():
        return None
    try:
        return json.loads(idx_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _norm_path_key(p: Any) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _is_valid_cached_record(rec: Any, mtime_ns: int, size: int) -> bool:
    if not isinstance(rec, dict):
        return False
    if rec.get("mtime_ns") != mtime_ns or rec.get("size") != size:
        return False
    return (
        isinstance(rec.get("path"), str)
        and isinstance(rec.get("symbols"), list)
        and isinstance(rec.get("imports"), list)
        and isinstance(rec.get("chars"), int)
        and isinstance(rec.get("lines"), int)
    )


def load_or_build_index(
    root: Path,
    *,
    scan_root: Optional[Path] = None,
    include_exts: Optional[Set[str]] = None,
    max_depth: int = -1,
    persist: bool = False,
    index_root: Optional[Path] = None,
    use_cache: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]], Dict[str, Any]]:
    """Incrementally load/update the symbol index using (mtime_ns, size) caching.

    Returns (records, dep_graph, meta) where:
      - records: list of file symbol/import records with resolved deps & scores
      - dep_graph: {rel_path: [direct internal dependency rel_paths]}
      - meta: {"raw_chars", "cached", "parsed", "removed", "total",
               "cache_hit", "saved", "save_error"}
    """
    root_resolved = root.resolve()
    actual_scan = (scan_root or root_resolved).resolve()
    idx_root = (index_root or vc.find_repo_root(root_resolved)).resolve()

    cached_files: Dict[str, Any] = {}
    had_v2_cache = False
    if use_cache:
        idx = load_index(idx_root)
        if (
            isinstance(idx, dict)
            and idx.get("version") == INDEX_VERSION
            and isinstance(idx.get("files"), dict)
        ):
            cached_base = idx.get("base_root") or idx.get("root") or ""
            if cached_base and _norm_path_key(cached_base) == _norm_path_key(root_resolved):
                cached_files = idx["files"]
                had_v2_cache = True

    files = vc.iter_source_files(actual_scan, include_exts=include_exts)

    if max_depth >= 0:
        filtered: List[Path] = []
        for f in files:
            try:
                rel_parts = f.resolve().relative_to(actual_scan).parts
                if len(rel_parts) - 1 <= max_depth:
                    filtered.append(f)
            except ValueError:
                filtered.append(f)
        files = filtered

    records: List[Dict[str, Any]] = []
    cached_count = 0
    parsed_count = 0
    raw_chars = 0

    # Partition files into cached hits vs uncached files so JS/TS files can be
    # parsed in ONE single batched Node AST process spawn.
    slots: List[Tuple[bool, Any]] = []
    uncached_js_ts: List[Path] = []

    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
        size = st.st_size
        rel = vc.rel_posix(f, root_resolved)

        cached_rec = cached_files.get(rel) if had_v2_cache else None
        if cached_rec is not None and _is_valid_cached_record(cached_rec, mtime_ns, size):
            rec = dict(cached_rec)
            rec["deps"] = []
            rec["fan_in"] = 0
            rec["score"] = 0.0
            slots.append((True, rec))
        else:
            slots.append((False, (f, st)))
            if f.suffix.lower() in _JS_TS_EXTS:
                uncached_js_ts.append(f)

    ts_parser_name = ""
    node_ast_map: Dict[str, Dict[str, Any]] = {}
    if uncached_js_ts:
        ts_parser_name, node_ast_map = _run_node_ts_ast_batch(root_resolved, uncached_js_ts)

    for is_cached, item in slots:
        if is_cached:
            rec = item
            records.append(rec)
            raw_chars += rec["chars"]
            cached_count += 1
        else:
            f, st = item
            ast_entry = node_ast_map.get(str(f.resolve())) if node_ast_map else None
            rec = parse_file_symbols(
                f,
                root_resolved,
                stat_result=st,
                node_ast=ast_entry,
                allow_node_single=False,
            )
            if rec is not None:
                records.append(rec)
                raw_chars += rec["chars"]
                parsed_count += 1

    _resolve_dependencies(records)
    _score_files(records)

    dep_graph: Dict[str, List[str]] = {
        r["path"]: list(r.get("deps", [])) for r in records
    }

    current_paths = {r["path"] for r in records}
    removed_count = (
        sum(1 for k in cached_files if k not in current_paths)
        if had_v2_cache
        else 0
    )

    saved = False
    save_error = ""
    if persist:
        needs_write = (not had_v2_cache) or parsed_count > 0 or removed_count > 0
        if needs_write:
            try:
                save_index(idx_root, records, base_root=root_resolved)
                saved = True
            except OSError as exc:
                save_error = str(exc)

    meta: Dict[str, Any] = {
        "raw_chars": raw_chars,
        "cached": cached_count,
        "parsed": parsed_count,
        "removed": removed_count,
        "total": len(records),
        "cache_hit": had_v2_cache,
        "saved": saved,
        "save_error": save_error,
        "ts_parser": ts_parser_name,
    }
    return records, dep_graph, meta


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_map.py",
        description="Polyglot AST/symbol codebase cartographer & dependency map.",
    )
    p.add_argument("path", nargs="?", default=".", help="Directory or repo root to map (default: .)")
    p.add_argument("--budget", type=int, default=1800, help="Target output token budget (default: 1800)")
    p.add_argument("--depth", type=int, default=4, help="Max directory depth relative to scan root (default: 4)")
    p.add_argument("--ext", default="", help="Comma-separated extensions filter, e.g. py,ts,tsx")
    p.add_argument("--focus", default="", help="Focus on a specific subdirectory relative to path")
    p.add_argument("--deps", action="store_true", help="Include internal dependency graph & hub files")
    p.add_argument("--json", dest="as_json", action="store_true", help="Emit structured JSON instead of text map")
    p.add_argument("--save-index", action="store_true", help="Save full symbol index to <root>/.vibe/index.json")
    p.add_argument("--no-telemetry", action="store_true", help="Skip persisting token-savings telemetry")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    raw_target = Path(args.path).resolve()
    if not raw_target.exists():
        print("Error: path does not exist: {}".format(args.path), file=sys.stderr)
        return 2
    is_explicit_dir = raw_target.is_dir()
    target_dir = raw_target if is_explicit_dir else raw_target.parent

    cand_root = vc.find_repo_root(target_dir)
    try:
        is_home = cand_root == Path.home().resolve()
    except Exception:
        is_home = False
    if cand_root != target_dir and not (cand_root / ".git").exists():
        if is_explicit_dir or is_home or not (cand_root / ".vibe").exists():
            base_root = target_dir
        else:
            base_root = cand_root
    else:
        base_root = cand_root
    scan_root = target_dir
    if args.focus:
        focus_cand = Path(args.focus)
        scan_root = focus_cand.resolve() if focus_cand.is_absolute() else (target_dir / args.focus).resolve()
        if not scan_root.exists():
            print("Error: --focus directory does not exist: {}".format(args.focus), file=sys.stderr)
            return 2

    include_exts: Optional[Set[str]] = None
    if args.ext.strip():
        include_exts = {e.strip().lstrip(".") for e in args.ext.split(",") if e.strip()}

    records, _dep_graph, idx_meta = load_or_build_index(
        target_dir,
        scan_root=scan_root,
        include_exts=include_exts,
        max_depth=args.depth,
        persist=args.save_index,
        index_root=base_root,
    )
    raw_chars = int(idx_meta["raw_chars"])

    saved_note = ""
    if args.save_index:
        if idx_meta["save_error"]:
            print("Warning: failed to save index: {}".format(idx_meta["save_error"]), file=sys.stderr)
        else:
            saved_note = "index saved"

    if args.as_json:
        out_text = json.dumps(
            {
                "root": str(target_dir),
                "file_count": len(records),
                "files": records,
            },
            indent=2,
        )
        print(out_text)
        vc.record_telemetry(
            "vibe_map",
            raw_chars,
            len(out_text),
            root=base_root,
            detail="json {} files".format(len(records)),
            persist=not args.no_telemetry,
        )
        return 0

    out_text = render_map(target_dir, records, max(200, args.budget), show_deps=args.deps)
    stats = vc.record_telemetry(
        "vibe_map",
        raw_chars,
        len(out_text),
        root=base_root,
        detail="{} files".format(len(records)),
        persist=not args.no_telemetry,
    )
    print(out_text)
    print(vc.format_savings_footer(stats, extra=saved_note))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
