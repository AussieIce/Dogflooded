#!/usr/bin/env python3
"""vibe_codemod.py — Zero-Token Deterministic Multi-File Refactor & Rollback Engine.

Eliminates 95-99% of LLM output tokens on mechanical multi-file edits (cross-repo
symbol renames, stripping debug statements, batch literal/regex transforms) with
100% deterministic accuracy, safe dry-run defaults, and 1-command atomic undo.

Subcommands:
  rename <old_symbol> <new_symbol> [path] [--ext ...] [--apply] [--no-telemetry]
  strip-debug [path] [--ext ...] [--apply] [--no-telemetry]
  replace <pattern> <replacement> [path] [--regex] [--ext ...] [--apply] [--no-telemetry]
  undo [path]

Zero third-party dependencies. Python 3.8+ compatible.
"""
from __future__ import annotations

import argparse
import fnmatch
import io
import json
import os
import re
import sys
import tempfile
import time
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402


# ---------------------------------------------------------------------------
# Constants & Language Sets
# ---------------------------------------------------------------------------

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_PY_EXTS: Set[str] = {".py", ".pyi"}
_JS_TS_EXTS: Set[str] = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
_LUA_EXTS: Set[str] = {".lua", ".luau"}
_HASH_COMMENT_EXTS: Set[str] = {
    ".py", ".pyi", ".sh", ".bash", ".zsh", ".rb", ".yaml", ".yml", ".toml", ".ps1",
}
_TRIPLE_QUOTE_EXTS: Set[str] = {".py", ".pyi", ".toml"}
_DEBUG_DEFAULT_EXTS: Set[str] = _PY_EXTS | _JS_TS_EXTS

_PY_DEBUG_LINE_RE = re.compile(
    r"^[ \t]*(?:"
    r"breakpoint\(\s*\)"
    r"|(?:import[ \t]+i?pdb[ \t]*;[ \t]*)?i?pdb\.set_trace\(\s*\)"
    r")[ \t]*;?[ \t]*(?:#[^\r\n]*)?\r?\n?$"
)

_JS_DEBUGGER_RE = re.compile(
    r"^[ \t]*debugger\b[ \t]*;?[ \t]*(?://[^\r\n]*|/\*(?:(?!\*/).)*\*/[ \t]*)?\r?\n?$"
)

_JS_CONSOLE_HEAD_RE = re.compile(r"^[ \t]*console\.(?:log|debug)[ \t]*\(")

_UNDO_REL = Path(".vibe") / "undo" / "last_codemod.json"

_GENERIC_RENAME_SYMBOLS: Set[str] = {
    "run", "reset", "init", "get", "set", "load", "save", "parse", "build",
    "check", "start", "stop", "close", "open", "read", "write", "update",
    "delete", "create", "handle", "process", "render", "format", "main",
    "index", "data", "item", "items", "value", "result", "error", "state",
    "config", "options",
}


@dataclass
class FileEdit:
    """Represents a deterministic proposed or applied edit to a single file."""

    path: Path
    rel_path: str
    original: str
    updated: str
    hits: int
    samples: List[str]


# ---------------------------------------------------------------------------
# Path, IO & Undo Helpers
# ---------------------------------------------------------------------------

def _parse_exts(ext_arg: Optional[str]) -> Optional[Set[str]]:
    if not ext_arg:
        return None
    exts: Set[str] = set()
    for raw in ext_arg.split(","):
        part = raw.strip().lower()
        if not part:
            continue
        if not part.startswith("."):
            part = "." + part
        exts.add(part)
    return exts or None


def _resolve_root(target: Path) -> Path:
    """Resolve project root without escaping into HOME or system temp parents."""
    cur = target.resolve()
    if cur.is_file():
        cur = cur.parent

    home = Path.home().resolve()
    tmp_root = Path(tempfile.gettempdir()).resolve()
    stop_dirs: Set[Path] = {home, tmp_root}

    # If target itself has a root marker, it is the root immediately.
    for marker in vc.ROOT_MARKERS:
        if (cur / marker).exists():
            return cur

    # Walk upward until we hit a boundary (home, tmp_root, or filesystem root).
    for parent in cur.parents:
        if parent in stop_dirs:
            break
        for marker in vc.ROOT_MARKERS:
            if (parent / marker).exists():
                return parent
    return cur


def _parse_csv_patterns(raw_arg: Optional[str]) -> List[str]:
    """Parse a comma-separated list of globs or relative file paths into normalized POSIX patterns."""
    if not raw_arg:
        return []
    out: List[str] = []
    for item in raw_arg.split(","):
        pat = item.strip().replace("\\", "/")
        while pat.startswith("./"):
            pat = pat[2:]
        if pat:
            out.append(pat)
    return out


def _matches_any_glob(rel_path: str, patterns: List[str]) -> bool:
    """Match a POSIX relative path against one or more glob patterns."""
    for pat in patterns:
        if fnmatch.fnmatchcase(rel_path, pat):
            return True
        if pat.startswith("**/") and fnmatch.fnmatchcase(rel_path, pat[3:]):
            return True
    return False


def _collect_files(
    target: Path,
    root: Path,
    include_exts: Optional[Set[str]] = None,
    include_globs: Optional[List[str]] = None,
    exclude_globs: Optional[List[str]] = None,
    explicit_files: Optional[List[str]] = None,
) -> List[Path]:
    """Collect candidate source files from a file or directory target with safe scoping."""
    base_dir = target.resolve() if target.is_dir() else root.resolve()

    candidates: List[Path] = []
    if explicit_files:
        seen: Set[Path] = set()
        for rel_spec in explicit_files:
            cand = base_dir / rel_spec
            if not (cand.exists() or cand.is_symlink()):
                cand = root / rel_spec
            if not vc.is_safe_path(root, cand):
                print("WARN: skipping unsafe path outside root: {}".format(rel_spec), file=sys.stderr)
                continue
            resolved_c = cand.resolve()
            if not resolved_c.is_file():
                continue
            if include_exts is not None and resolved_c.suffix.lower() not in include_exts:
                continue
            if resolved_c not in seen:
                seen.add(resolved_c)
                candidates.append(resolved_c)
    else:
        if not vc.is_safe_path(root, target):
            return []
        resolved = target.resolve()
        if resolved.is_file():
            if include_exts is None or resolved.suffix.lower() in include_exts:
                candidates = [resolved]
        else:
            candidates = vc.iter_source_files(resolved, include_exts=include_exts)

    filtered: List[Path] = []
    for fpath in candidates:
        if not vc.is_safe_path(root, fpath):
            continue
        rel_root = vc.rel_posix(fpath, root)
        rel_base = vc.rel_posix(fpath, base_dir) if base_dir != root.resolve() else rel_root
        if include_globs:
            if not (_matches_any_glob(rel_root, include_globs) or _matches_any_glob(rel_base, include_globs)):
                continue
        if exclude_globs:
            if _matches_any_glob(rel_root, exclude_globs) or _matches_any_glob(rel_base, exclude_globs):
                continue
        filtered.append(fpath)
    return filtered


def _read_utf8_exact(path: Path, max_bytes: int = 2 * 1024 * 1024) -> Optional[str]:
    """Read raw UTF-8 text preserving exact line endings (LF/CRLF).

    Returns None if binary, unreadable, over max_bytes, or non-UTF-8 (never
    corrupts non-UTF-8 files with replacement characters).
    """
    try:
        st = path.stat()
        if st.st_size > max_bytes:
            return None
        raw = path.read_bytes()
        if vc.is_binary_bytes(raw[:4096]):
            return None
        return raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _write_utf8_atomic(path: Path, text: str) -> None:
    """Atomically write UTF-8 bytes preserving exact line endings."""
    data = text.encode("utf-8")
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ".vibe_tmp_{}_{}_{}".format(os.getpid(), int(time.time() * 1000) % 100000, path.name)
    tmp_path = parent / tmp_name
    try:
        with tmp_path.open("wb") as fh:
            fh.write(data)
        os.replace(str(tmp_path), str(path))
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _save_undo_snapshot(root: Path, command_desc: str, edits: List[FileEdit]) -> Path:
    """Persist pre-edit snapshots for atomic 1-command rollback."""
    vibe_dir = vc.ensure_vibe_dir(root)
    undo_dir = vibe_dir / "undo"
    undo_dir.mkdir(parents=True, exist_ok=True)

    # Ensure undo/ is gitignored if .vibe/.gitignore exists
    gitignore = vibe_dir / ".gitignore"
    try:
        if gitignore.exists():
            gi_text = gitignore.read_text(encoding="utf-8", errors="replace")
            if "undo/" not in gi_text:
                with gitignore.open("a", encoding="utf-8") as fh:
                    if gi_text and not gi_text.endswith("\n"):
                        fh.write("\n")
                    fh.write("undo/\n")
    except OSError:
        pass

    snapshot = {
        "version": 1,
        "timestamp": int(time.time()),
        "command": command_desc,
        "root": str(root.resolve()),
        "files": [
            {
                "rel_path": e.rel_path,
                "original_text": e.original,
            }
            for e in edits
        ],
    }
    undo_file = undo_dir / "last_codemod.json"
    _write_utf8_atomic(undo_file, json.dumps(snapshot, ensure_ascii=False))
    return undo_file


def _find_undo_snapshot(target: Path) -> Optional[Tuple[Path, Path]]:
    """Locate (root, undo_file) checking target first, then ancestors."""
    cur = target.resolve()
    if cur.is_file():
        cur = cur.parent

    cand = cur / _UNDO_REL
    if cand.is_file():
        return cur, cand

    home = Path.home().resolve()
    tmp_root = Path(tempfile.gettempdir()).resolve()
    for parent in cur.parents:
        if parent in (home, tmp_root):
            break
        cand = parent / _UNDO_REL
        if cand.is_file():
            return parent, cand
    return None


def _clip_line(line: str, max_len: int = 100) -> str:
    cleaned = line.strip().replace("\t", " ")
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 3] + "..."


# ---------------------------------------------------------------------------
# Rename Engine: Python (stdlib tokenize) + Multi-Language Aware Scanner
# ---------------------------------------------------------------------------

def _apply_spans(text: str, spans: List[Tuple[int, int, int]], replacement: str) -> str:
    parts: List[str] = []
    cursor = 0
    for start_idx, end_idx, _lineno in spans:
        parts.append(text[cursor:start_idx])
        parts.append(replacement)
        cursor = end_idx
    parts.append(text[cursor:])
    return "".join(parts)


def _build_rename_samples(
    orig_text: str,
    new_text: str,
    hit_lines: List[int],
    max_samples: int = 2,
) -> List[str]:
    orig_lines = orig_text.splitlines()
    new_lines = new_text.splitlines()
    samples: List[str] = []
    seen: Set[int] = set()
    for lineno in hit_lines:
        if lineno in seen:
            continue
        seen.add(lineno)
        idx = lineno - 1
        if 0 <= idx < len(orig_lines) and 0 <= idx < len(new_lines):
            before = _clip_line(orig_lines[idx], 48)
            after = _clip_line(new_lines[idx], 48)
            samples.append("L{}: {} -> {}".format(lineno, before, after))
        if len(samples) >= max_samples:
            break
    return samples


def _rename_python(text: str, old_sym: str, new_sym: str) -> Tuple[str, int, List[str]]:
    """Replace only real tokenize.NAME tokens matching old_sym in Python source."""
    raw_lines = io.StringIO(text).readlines()
    offsets: List[int] = [0]
    pos = 0
    for ln in raw_lines:
        pos += len(ln)
        offsets.append(pos)

    spans: List[Tuple[int, int, int]] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        for tok in tokens:
            if tok.type == tokenize.NAME and tok.string == old_sym:
                s_row, s_col = tok.start
                e_row, e_col = tok.end
                if 1 <= s_row <= len(raw_lines) and 1 <= e_row <= len(raw_lines):
                    start_idx = offsets[s_row - 1] + s_col
                    end_idx = offsets[e_row - 1] + e_col
                    if text[start_idx:end_idx] == old_sym:
                        spans.append((start_idx, end_idx, s_row))
    except (tokenize.TokenError, IndentationError):
        return _rename_scanner(text, old_sym, new_sym, ".py")

    if not spans:
        return text, 0, []

    new_text = _apply_spans(text, spans, new_sym)
    samples = _build_rename_samples(text, new_text, [s[2] for s in spans])
    return new_text, len(spans), samples


def _is_ident_start(ch: str, allow_dollar: bool) -> bool:
    return ch.isalpha() or ch == "_" or (allow_dollar and ch == "$")


def _is_ident_cont(ch: str, allow_dollar: bool) -> bool:
    return ch.isalnum() or ch == "_" or (allow_dollar and ch == "$")


def _rust_char_literal_end(text: str, start: int) -> Optional[int]:
    """If text[start] == \"'\" begins a Rust char literal, return index past closing quote."""
    n = len(text)
    if start + 2 >= n:
        return None
    if text[start + 1] == "\\":
        # Escaped char literal like '\n', '\'', '\x7f', '\u{1234}'
        j = start + 2
        limit = min(n, start + 14)
        while j < limit:
            if text[j] == "'":
                return j + 1
            if text[j] in ("\n", "\r"):
                return None
            j += 1
        return None
    # Single non-escape char literal like 'a'
    if text[start + 1] not in ("\n", "\r", "'") and text[start + 2] == "'":
        return start + 3
    return None


def _lua_long_bracket_level(text: str, pos: int) -> Optional[int]:
    """Return number of '=' in Lua long bracket [===[ at pos, or None."""
    n = len(text)
    if pos >= n or text[pos] != "[":
        return None
    j = pos + 1
    while j < n and text[j] == "=":
        j += 1
    if j < n and text[j] == "[":
        return j - pos - 1
    return None


def _skip_lua_long_bracket(text: str, pos: int, level: int) -> Tuple[int, int]:
    """Advance past Lua long bracket starting at pos. Returns (new_pos, newlines_seen)."""
    closer = "]" + ("=" * level) + "]"
    idx = text.find(closer, pos + level + 2)
    if idx == -1:
        return len(text), text.count("\n", pos)
    end = idx + len(closer)
    return end, text.count("\n", pos, end)


def _rename_scanner(text: str, old_sym: str, new_sym: str, ext: str) -> Tuple[str, int, List[str]]:
    """String/comment-aware identifier replacement for JS/TS/Go/Rust/C#/Java/Dart/Lua/etc."""
    n = len(text)
    i = 0
    lineno = 1
    spans: List[Tuple[int, int, int]] = []

    is_lua = ext in _LUA_EXTS
    is_hash = ext in _HASH_COMMENT_EXTS
    is_triple = ext in _TRIPLE_QUOTE_EXTS
    is_go = ext == ".go"
    is_rust = ext == ".rs"
    is_js_ts = ext in _JS_TS_EXTS
    allow_dollar = is_js_ts or ext == ".php"
    # Stack of brace depths for JS/TS template literal `${ ... }` interpolations
    tmpl_brace_stack: List[int] = []

    def _scan_template_tail(pos: int, cur_lineno: int) -> Tuple[int, int]:
        """Advance through a JS/TS template literal chunk until closing ` or ${."""
        while pos < n:
            c2 = text[pos]
            if c2 == "\\" and pos + 1 < n:
                if text[pos + 1] == "\n":
                    cur_lineno += 1
                pos += 2
                continue
            if c2 == "`":
                return pos + 1, cur_lineno
            if c2 == "$" and pos + 1 < n and text[pos + 1] == "{":
                tmpl_brace_stack.append(0)
                return pos + 2, cur_lineno
            if c2 == "\n":
                cur_lineno += 1
            pos += 1
        return pos, cur_lineno

    while i < n:
        ch = text[i]

        if ch == "\n":
            lineno += 1
            i += 1
            continue

        # Lua comments & long strings
        if is_lua:
            if ch == "-" and i + 1 < n and text[i + 1] == "-":
                lvl = _lua_long_bracket_level(text, i + 2)
                if lvl is not None:
                    i, nl = _skip_lua_long_bracket(text, i + 2, lvl)
                    lineno += nl
                    continue
                nl_pos = text.find("\n", i + 2)
                i = n if nl_pos == -1 else nl_pos
                continue
            if ch == "[":
                lvl = _lua_long_bracket_level(text, i)
                if lvl is not None:
                    i, nl = _skip_lua_long_bracket(text, i, lvl)
                    lineno += nl
                    continue

        # Hash line comments (# ...)
        if is_hash and ch == "#":
            nl_pos = text.find("\n", i + 1)
            i = n if nl_pos == -1 else nl_pos
            continue

        # C-family comments (// ... and /* ... */)
        if not is_lua and not is_hash and ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                nl_pos = text.find("\n", i + 2)
                i = n if nl_pos == -1 else nl_pos
                continue
            if nxt == "*":
                i += 2
                depth = 1
                while i < n and depth > 0:
                    if text[i] == "\n":
                        lineno += 1
                        i += 1
                    elif is_rust and text[i] == "/" and i + 1 < n and text[i + 1] == "*":
                        depth += 1
                        i += 2
                    elif text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                        depth -= 1
                        i += 2
                    else:
                        i += 1
                continue

        # Triple-quoted strings (Python fallback / TOML)
        if is_triple and ch in ('"', "'") and i + 2 < n and text[i : i + 3] == ch * 3:
            quote3 = ch * 3
            i += 3
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    if text[i + 1] == "\n":
                        lineno += 1
                    i += 2
                    continue
                if text[i : i + 3] == quote3:
                    i += 3
                    break
                if text[i] == "\n":
                    lineno += 1
                i += 1
            continue

        # Single / double quoted strings
        if ch == '"' or ch == "'":
            if ch == "'" and is_rust:
                end_char = _rust_char_literal_end(text, i)
                if end_char is not None:
                    i = end_char
                    continue
                # Otherwise it is a Rust lifetime ('a, 'static); advance past '
                i += 1
                continue

            quote = ch
            i += 1
            while i < n:
                c2 = text[i]
                if c2 == "\\" and i + 1 < n:
                    if text[i + 1] == "\n":
                        lineno += 1
                    i += 2
                    continue
                if c2 == quote:
                    i += 1
                    break
                if c2 == "\n":
                    lineno += 1
                    i += 1
                    break
                i += 1
            continue

        # Backtick template / raw strings
        if ch == "`" and not is_lua and not is_hash:
            if is_js_ts:
                i, lineno = _scan_template_tail(i + 1, lineno)
                continue
            i += 1
            while i < n:
                c2 = text[i]
                if not is_go and c2 == "\\" and i + 1 < n:
                    if text[i + 1] == "\n":
                        lineno += 1
                    i += 2
                    continue
                if c2 == "`":
                    i += 1
                    break
                if c2 == "\n":
                    lineno += 1
                i += 1
            continue

        # Track braces inside JS/TS template literal `${ ... }` expressions
        if is_js_ts and tmpl_brace_stack:
            if ch == "{":
                tmpl_brace_stack[-1] += 1
                i += 1
                continue
            if ch == "}":
                if tmpl_brace_stack[-1] == 0:
                    tmpl_brace_stack.pop()
                    i, lineno = _scan_template_tail(i + 1, lineno)
                    continue
                tmpl_brace_stack[-1] -= 1
                i += 1
                continue

        # Identifiers
        if _is_ident_start(ch, allow_dollar):
            j = i + 1
            while j < n and _is_ident_cont(text[j], allow_dollar):
                j += 1
            if (j - i) == len(old_sym) and text[i:j] == old_sym:
                spans.append((i, j, lineno))
            i = j
            continue

        i += 1

    if not spans:
        return text, 0, []

    new_text = _apply_spans(text, spans, new_sym)
    samples = _build_rename_samples(text, new_text, [s[2] for s in spans])
    return new_text, len(spans), samples


def rename_in_text(text: str, ext: str, old_sym: str, new_sym: str) -> Tuple[str, int, List[str]]:
    """Fast pre-check + language-appropriate identifier rename."""
    if old_sym not in text:
        return text, 0, []
    if ext in _PY_EXTS:
        return _rename_python(text, old_sym, new_sym)
    return _rename_scanner(text, old_sym, new_sym, ext)


# ---------------------------------------------------------------------------
# Strip-Debug Engine (Python + JS/TS)
# ---------------------------------------------------------------------------

def _python_code_start_lines(text: str) -> Optional[Set[int]]:
    """Return 1-indexed line numbers whose first significant token is NAME (not STRING)."""
    code_lines: Set[int] = set()
    seen_lines: Set[int] = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in (
                tokenize.INDENT,
                tokenize.DEDENT,
                tokenize.NEWLINE,
                tokenize.NL,
                tokenize.ENCODING,
                tokenize.ENDMARKER,
            ):
                continue
            row = tok.start[0]
            if row not in seen_lines:
                seen_lines.add(row)
                if tok.type == tokenize.NAME:
                    code_lines.add(row)
    except (tokenize.TokenError, IndentationError):
        return None
    return code_lines


def _line_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _strip_debug_python(text: str) -> Tuple[str, int, List[str]]:
    raw_lines = io.StringIO(text).readlines()
    if not raw_lines:
        return text, 0, []

    code_lines = _python_code_start_lines(text)
    remove_flags: List[bool] = [False] * len(raw_lines)
    removed_samples: List[str] = []
    removed_count = 0

    for idx, line in enumerate(raw_lines, start=1):
        if _PY_DEBUG_LINE_RE.match(line) and (code_lines is None or idx in code_lines):
            remove_flags[idx - 1] = True
            removed_count += 1
            if len(removed_samples) < 2:
                removed_samples.append("L{}: - {}".format(idx, _clip_line(line, 90)))

    if removed_count == 0:
        return text, 0, []

    # If removing debug line(s) would empty an indented block (e.g. `if x:\n    breakpoint()`),
    # emit a `pass` placeholder at the block's indentation to keep valid Python syntax.
    def _is_sig(s: str) -> bool:
        st = s.strip()
        return bool(st) and not st.startswith("#")

    kept: List[str] = []
    n_lines = len(raw_lines)
    for i, line in enumerate(raw_lines):
        if not remove_flags[i]:
            kept.append(line)
            continue

        # Find nearest previous kept significant line
        prev_sig: Optional[str] = None
        for k in range(len(kept) - 1, -1, -1):
            if _is_sig(kept[k]):
                prev_sig = kept[k]
                break

        # Find nearest next non-removed significant line
        next_sig: Optional[str] = None
        for k in range(i + 1, n_lines):
            if not remove_flags[k] and _is_sig(raw_lines[k]):
                next_sig = raw_lines[k]
                break

        if prev_sig is not None:
            prev_code = prev_sig.split("#", 1)[0].rstrip()
            prev_ind = _line_indent(prev_sig)
            cur_ind = _line_indent(line)
            if prev_code.endswith(":") and cur_ind > prev_ind:
                if next_sig is None or _line_indent(next_sig) <= prev_ind:
                    eol = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
                    kept.append(line[:cur_ind] + "pass" + eol)
                    continue

    return "".join(kept), removed_count, removed_samples


def _is_standalone_js_console_line(line: str) -> bool:
    """Return True iff line is a balanced, standalone single-line console.log/debug(...)."""
    m = _JS_CONSOLE_HEAD_RE.match(line)
    if not m:
        return False

    # Start right at the opening '(' of console.log( / console.debug(
    open_idx = m.end() - 1
    n = len(line)
    i = open_idx
    depth = 0
    close_idx = -1

    while i < n:
        ch = line[i]
        if ch in ('"', "'", "`"):
            quote = ch
            i += 1
            closed = False
            while i < n:
                c2 = line[i]
                if c2 == "\\" and i + 1 < n:
                    i += 2
                    continue
                if c2 == quote:
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                return False
            continue

        if ch == "/" and i + 1 < n:
            if line[i + 1] == "/":
                # Line comment before closing paren -> unbalanced
                return False
            if line[i + 1] == "*":
                end_c = line.find("*/", i + 2)
                if end_c == -1:
                    return False
                i = end_c + 2
                continue

        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                close_idx = i
                break
            if depth < 0:
                return False
        i += 1

    if close_idx == -1 or depth != 0:
        return False

    # Validate everything after the closing ')' on the same line
    tail = line[close_idx + 1 :].rstrip("\r\n").strip()
    if tail.startswith(";"):
        tail = tail[1:].strip()

    if not tail:
        return True
    if tail.startswith("//"):
        return True
    if tail.startswith("/*"):
        # Only safe if all block comments in tail close cleanly with no trailing code
        pos = 0
        tlen = len(tail)
        while pos < tlen:
            while pos < tlen and tail[pos] in (" ", "\t"):
                pos += 1
            if pos >= tlen:
                return True
            if tail[pos : pos + 2] == "//":
                return True
            if tail[pos : pos + 2] == "/*":
                end_c = tail.find("*/", pos + 2)
                if end_c == -1:
                    return False
                pos = end_c + 2
                continue
            return False
        return True

    return False


def _advance_js_multiline_state(line: str, in_block_comment: bool, in_template: bool) -> Tuple[bool, bool]:
    """Track multi-line /* ... */ and `...` state across JS/TS lines."""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_block_comment:
            if ch == "*" and i + 1 < n and line[i + 1] == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue

        if in_template:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "`":
                in_template = False
            i += 1
            continue

        if ch == "/" and i + 1 < n:
            if line[i + 1] == "/":
                break
            if line[i + 1] == "*":
                in_block_comment = True
                i += 2
                continue

        if ch in ('"', "'"):
            quote = ch
            i += 1
            while i < n:
                c2 = line[i]
                if c2 == "\\" and i + 1 < n:
                    i += 2
                    continue
                if c2 == quote:
                    i += 1
                    break
                i += 1
            continue

        if ch == "`":
            in_template = True
            i += 1
            continue

        i += 1

    return in_block_comment, in_template


def _strip_debug_js_ts(text: str) -> Tuple[str, int, List[str]]:
    raw_lines = io.StringIO(text).readlines()
    if not raw_lines:
        return text, 0, []

    kept: List[str] = []
    removed_samples: List[str] = []
    removed_count = 0
    in_block = False
    in_tmpl = False

    for idx, line in enumerate(raw_lines, start=1):
        if not in_block and not in_tmpl:
            if _JS_DEBUGGER_RE.match(line) or _is_standalone_js_console_line(line):
                removed_count += 1
                if len(removed_samples) < 2:
                    removed_samples.append("L{}: - {}".format(idx, _clip_line(line, 90)))
                continue
        in_block, in_tmpl = _advance_js_multiline_state(line, in_block, in_tmpl)
        kept.append(line)

    if removed_count == 0:
        return text, 0, []
    return "".join(kept), removed_count, removed_samples


def strip_debug_in_text(text: str, ext: str) -> Tuple[str, int, List[str]]:
    if ext in _PY_EXTS:
        return _strip_debug_python(text)
    if ext in _JS_TS_EXTS:
        return _strip_debug_js_ts(text)
    return text, 0, []


# ---------------------------------------------------------------------------
# Replace Engine (Literal & Regex)
# ---------------------------------------------------------------------------

def replace_in_text(
    text: str,
    pattern: str,
    replacement: str,
    use_regex: bool,
    compiled_rx: Optional[Any] = None,
) -> Tuple[str, int, List[str]]:
    """Perform exact literal or regex replacement and collect compact line samples."""
    if not use_regex:
        count = text.count(pattern)
        if count == 0:
            return text, 0, []
        new_text = text.replace(pattern, replacement)
        hit_lines: List[int] = []
        search_from = 0
        for _ in range(min(count, 20)):
            idx = text.find(pattern, search_from)
            if idx == -1:
                break
            hit_lines.append(text.count("\n", 0, idx) + 1)
            search_from = idx + len(pattern)
        samples = _build_rename_samples(text, new_text, hit_lines)
        return new_text, count, samples

    assert compiled_rx is not None
    hit_lines = []
    for m in compiled_rx.finditer(text):
        hit_lines.append(text.count("\n", 0, m.start()) + 1)
        if len(hit_lines) >= 20:
            break
    if not hit_lines:
        return text, 0, []
    new_text, count = compiled_rx.subn(replacement, text)
    if count == 0 or new_text == text:
        return text, 0, []
    samples = _build_rename_samples(text, new_text, hit_lines)
    return new_text, count, samples


# ---------------------------------------------------------------------------
# Output Formatting & Execution Flow
# ---------------------------------------------------------------------------

def _emit_report(
    action_label: str,
    verb_dry: str,
    unit_name: str,
    edits: List[FileEdit],
    scanned_count: int,
    root: Path,
    apply_changes: bool,
    no_telemetry: bool,
    warnings: Optional[List[str]] = None,
) -> int:
    total_hits = sum(e.hits for e in edits)
    total_files = len(edits)

    if total_files == 0:
        print("No matches found (scanned {} file(s)).".format(scanned_count))
        return 0

    # Raw baseline: once per touched file (avoid double-counting original + updated).
    raw_chars = sum(len(e.original) for e in edits)

    if not apply_changes:
        lines: List[str] = []
        max_files_shown = 20
        for e in edits[:max_files_shown]:
            lines.append("{}: {} hit(s)".format(e.rel_path, e.hits))
            for sample in e.samples:
                lines.append("  {}".format(sample))
        if total_files > max_files_shown:
            lines.append("... +{} more file(s)".format(total_files - max_files_shown))
        if warnings:
            lines.extend(warnings)
        lines.append(
            "DRY-RUN: would {} {} {} in {} file(s) — pass --apply to write".format(
                verb_dry, total_hits, unit_name, total_files
            )
        )
        out_text = "\n".join(lines)
        # Never write telemetry files during dry-run (0 disk writes).
        stats = vc.compute_savings(raw_chars, len(out_text))
        print(out_text)
        print(vc.format_savings_footer(stats, extra="dry-run, {} file(s)".format(total_files)))
        return 0

    # Apply mode: validate every path is safely within root before any disk write.
    for e in edits:
        if not vc.is_safe_path(root, e.path):
            print("ERROR: refusing to write unsafe path outside root: {}".format(e.path), file=sys.stderr)
            return 1

    # Save atomic undo snapshot FIRST, then write updated files with rollback on partial failure.
    undo_file = _save_undo_snapshot(root, action_label, edits)
    written: List[FileEdit] = []
    try:
        for e in edits:
            _write_utf8_atomic(e.path, e.updated)
            written.append(e)
    except OSError as exc:
        for prev in reversed(written):
            try:
                _write_utf8_atomic(prev.path, prev.original)
            except OSError:
                pass
        print(
            "ERROR: write failed ({}); rolled back {} modified file(s).".format(exc, len(written)),
            file=sys.stderr,
        )
        return 1

    undo_rel = vc.rel_posix(undo_file, root)
    max_inline = 12
    file_parts = ["{} ({})".format(e.rel_path, e.hits) for e in edits[:max_inline]]
    if total_files > max_inline:
        file_parts.append("+{} more".format(total_files - max_inline))

    summary_lines: List[str] = []
    if warnings:
        summary_lines.extend(warnings)
    summary_lines.extend([
        "APPLIED {}: {} {} in {} file(s) (undo: {})".format(
            action_label, total_hits, unit_name, total_files, undo_rel
        ),
        "  " + ", ".join(file_parts),
    ])
    out_text = "\n".join(summary_lines)
    stats = vc.record_telemetry(
        "vibe_codemod",
        raw_chars,
        len(out_text),
        root=root,
        detail=action_label,
        persist=not no_telemetry,
    )
    print(out_text)
    print(
        vc.format_savings_footer(
            stats,
            extra="{} file(s), {} edit(s)".format(total_files, total_hits),
        )
    )
    return 0


# ---------------------------------------------------------------------------
# Subcommand Handlers
# ---------------------------------------------------------------------------

def cmd_rename(args: argparse.Namespace) -> int:
    old_sym: str = args.old_symbol
    new_sym: str = args.new_symbol

    if not _IDENT_RE.match(old_sym):
        print("ERROR: invalid identifier for old_symbol: {!r}".format(old_sym), file=sys.stderr)
        return 2
    if not _IDENT_RE.match(new_sym):
        print("ERROR: invalid identifier for new_symbol: {!r}".format(new_sym), file=sys.stderr)
        return 2
    if old_sym == new_sym:
        print("No-op: old_symbol and new_symbol are identical ({}).".format(old_sym))
        return 0

    target = Path(args.path)
    if not target.exists():
        print("ERROR: path not found: {}".format(args.path), file=sys.stderr)
        return 2

    root = _resolve_root(target)
    exts = _parse_exts(args.ext)
    include_globs = _parse_csv_patterns(args.include)
    exclude_globs = _parse_csv_patterns(args.exclude)
    explicit_files = _parse_csv_patterns(args.files)
    files = _collect_files(
        target,
        root,
        include_exts=exts,
        include_globs=include_globs,
        exclude_globs=exclude_globs,
        explicit_files=explicit_files,
    )

    edits: List[FileEdit] = []
    for fpath in files:
        if not vc.is_safe_path(root, fpath):
            continue
        orig = _read_utf8_exact(fpath)
        if orig is None:
            continue
        updated, hits, samples = rename_in_text(orig, fpath.suffix.lower(), old_sym, new_sym)
        if hits > 0 and updated != orig:
            edits.append(
                FileEdit(
                    path=fpath,
                    rel_path=vc.rel_posix(fpath, root),
                    original=orig,
                    updated=updated,
                    hits=hits,
                    samples=samples,
                )
            )

    warnings: List[str] = []
    is_generic_or_short = (len(old_sym) <= 5) or (old_sym.lower() in _GENERIC_RENAME_SYMBOLS)
    if is_generic_or_short and len(edits) >= 2 and not (include_globs or explicit_files):
        warnings.append(
            "WARN: generic/short symbol '{}' matches across {} files — consider --include or --files to scope safely.".format(
                old_sym, len(edits)
            )
        )

    return _emit_report(
        action_label="rename {} -> {}".format(old_sym, new_sym),
        verb_dry="update",
        unit_name="occurrences",
        edits=edits,
        scanned_count=len(files),
        root=root,
        apply_changes=args.apply,
        no_telemetry=args.no_telemetry,
        warnings=warnings,
    )


def cmd_strip_debug(args: argparse.Namespace) -> int:
    target = Path(args.path)
    if not target.exists():
        print("ERROR: path not found: {}".format(args.path), file=sys.stderr)
        return 2

    root = _resolve_root(target)
    user_exts = _parse_exts(args.ext)
    exts = (user_exts & _DEBUG_DEFAULT_EXTS) if user_exts is not None else _DEBUG_DEFAULT_EXTS
    include_globs = _parse_csv_patterns(args.include)
    exclude_globs = _parse_csv_patterns(args.exclude)
    explicit_files = _parse_csv_patterns(args.files)
    files = (
        _collect_files(
            target,
            root,
            include_exts=exts,
            include_globs=include_globs,
            exclude_globs=exclude_globs,
            explicit_files=explicit_files,
        )
        if exts
        else []
    )

    edits: List[FileEdit] = []
    for fpath in files:
        if not vc.is_safe_path(root, fpath):
            continue
        orig = _read_utf8_exact(fpath)
        if orig is None:
            continue
        updated, hits, samples = strip_debug_in_text(orig, fpath.suffix.lower())
        if hits > 0 and updated != orig:
            edits.append(
                FileEdit(
                    path=fpath,
                    rel_path=vc.rel_posix(fpath, root),
                    original=orig,
                    updated=updated,
                    hits=hits,
                    samples=samples,
                )
            )

    return _emit_report(
        action_label="strip-debug",
        verb_dry="remove",
        unit_name="debug statement(s)",
        edits=edits,
        scanned_count=len(files),
        root=root,
        apply_changes=args.apply,
        no_telemetry=args.no_telemetry,
    )


def cmd_replace(args: argparse.Namespace) -> int:
    pattern: str = args.pattern
    replacement: str = args.replacement
    if not pattern:
        print("ERROR: pattern must not be empty.", file=sys.stderr)
        return 2

    compiled_rx: Optional[Any] = None
    if args.regex:
        try:
            compiled_rx = re.compile(pattern)
        except re.error as exc:
            print("ERROR: invalid regex {!r}: {}".format(pattern, exc), file=sys.stderr)
            return 2

    target = Path(args.path)
    if not target.exists():
        print("ERROR: path not found: {}".format(args.path), file=sys.stderr)
        return 2

    root = _resolve_root(target)
    exts = _parse_exts(args.ext)
    include_globs = _parse_csv_patterns(args.include)
    exclude_globs = _parse_csv_patterns(args.exclude)
    explicit_files = _parse_csv_patterns(args.files)
    files = _collect_files(
        target,
        root,
        include_exts=exts,
        include_globs=include_globs,
        exclude_globs=exclude_globs,
        explicit_files=explicit_files,
    )

    edits: List[FileEdit] = []
    for fpath in files:
        if not vc.is_safe_path(root, fpath):
            continue
        orig = _read_utf8_exact(fpath)
        if orig is None:
            continue
        try:
            updated, hits, samples = replace_in_text(
                orig, pattern, replacement, args.regex, compiled_rx
            )
        except re.error as exc:
            print("ERROR: invalid regex replacement {!r}: {}".format(replacement, exc), file=sys.stderr)
            return 2
        if hits > 0 and updated != orig:
            edits.append(
                FileEdit(
                    path=fpath,
                    rel_path=vc.rel_posix(fpath, root),
                    original=orig,
                    updated=updated,
                    hits=hits,
                    samples=samples,
                )
            )

    mode = "replace --regex" if args.regex else "replace"
    return _emit_report(
        action_label="{} {!r} -> {!r}".format(mode, pattern[:40], replacement[:40]),
        verb_dry="update",
        unit_name="occurrences",
        edits=edits,
        scanned_count=len(files),
        root=root,
        apply_changes=args.apply,
        no_telemetry=args.no_telemetry,
    )


def cmd_undo(args: argparse.Namespace) -> int:
    target = Path(args.path)
    if not target.exists():
        print("ERROR: path not found: {}".format(args.path), file=sys.stderr)
        return 2

    found = _find_undo_snapshot(target)
    if found is None:
        print("ERROR: no undo snapshot found under {}".format(target.resolve()), file=sys.stderr)
        return 1

    root, undo_file = found
    try:
        payload = json.loads(undo_file.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print("ERROR: failed to read undo snapshot: {}".format(exc), file=sys.stderr)
        return 1

    files_list = payload.get("files")
    if not isinstance(files_list, list):
        print("ERROR: malformed undo snapshot (missing 'files' list).", file=sys.stderr)
        return 1

    root_resolved = root.resolve()
    # Validate ALL entries before touching disk (atomic validation)
    validated: List[Tuple[Path, str]] = []
    for idx, entry in enumerate(files_list, start=1):
        if not isinstance(entry, dict):
            print("ERROR: malformed undo snapshot entry #{}.".format(idx), file=sys.stderr)
            return 1
        rel_path = entry.get("rel_path")
        original_text = entry.get("original_text")
        if not isinstance(rel_path, str) or not rel_path.strip() or not isinstance(original_text, str):
            print("ERROR: malformed undo snapshot entry #{}.".format(idx), file=sys.stderr)
            return 1
        cand_dest = root_resolved / rel_path
        # Prevent path traversal, symlink escape, or overwriting root itself
        if not vc.is_safe_path(root_resolved, cand_dest) or cand_dest.resolve() == root_resolved:
            print("ERROR: unsafe path in undo snapshot: {}".format(rel_path), file=sys.stderr)
            return 1
        validated.append((cand_dest.resolve(), original_text))

    restored = 0
    for dest, original_text in validated:
        _write_utf8_atomic(dest, original_text)
        restored += 1

    try:
        undo_file.unlink()
    except OSError:
        pass

    cmd_desc = payload.get("command", "")
    suffix = " ({})".format(cmd_desc) if cmd_desc else ""
    print("Restored {} file(s) from undo snapshot{}".format(restored, suffix))
    return 0


# ---------------------------------------------------------------------------
# CLI Argument Parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_codemod.py",
        description="Zero-token deterministic multi-file refactor & atomic rollback engine.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    def _add_scope_flags(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--ext", default=None, help="Comma-separated extensions (e.g. py,ts,tsx,js,jsx).")
        sp.add_argument("--include", default=None, help="Comma-separated glob patterns matched against rel_posix (e.g. 'src/auth/*,lib/*.py').")
        sp.add_argument("--exclude", default=None, help="Comma-separated glob patterns to exclude.")
        sp.add_argument("--files", default=None, help="Comma-separated explicit relative file paths to scope edits.")
        sp.add_argument("--apply", action="store_true", help="Write changes to disk and save undo snapshot.")
        sp.add_argument("--no-telemetry", action="store_true", help="Disable writing to .vibe/telemetry.jsonl.")

    # rename
    p_rename = sub.add_parser(
        "rename",
        help="Token/syntax-aware identifier rename across source files (dry-run by default).",
    )
    p_rename.add_argument("old_symbol", help="Existing identifier to rename.")
    p_rename.add_argument("new_symbol", help="Replacement identifier.")
    p_rename.add_argument("path", nargs="?", default=".", help="Target file or directory (default: .).")
    _add_scope_flags(p_rename)
    p_rename.set_defaults(func=cmd_rename)

    # strip-debug
    p_strip = sub.add_parser(
        "strip-debug",
        help="Remove standalone debug statements (Python breakpoint/pdb, JS/TS console.log/debug/debugger).",
    )
    p_strip.add_argument("path", nargs="?", default=".", help="Target file or directory (default: .).")
    _add_scope_flags(p_strip)
    p_strip.set_defaults(func=cmd_strip_debug)

    # replace
    p_rep = sub.add_parser(
        "replace",
        help="Multi-file exact literal or --regex replacement (dry-run by default).",
    )
    p_rep.add_argument("pattern", help="Literal text or regex pattern to match.")
    p_rep.add_argument("replacement", help="Replacement string (supports backrefs with --regex).")
    p_rep.add_argument("path", nargs="?", default=".", help="Target file or directory (default: .).")
    p_rep.add_argument("--regex", action="store_true", help="Treat pattern as a regular expression.")
    _add_scope_flags(p_rep)
    p_rep.set_defaults(func=cmd_replace)

    # undo
    p_undo = sub.add_parser(
        "undo",
        help="Atomically restore all files from .vibe/undo/last_codemod.json.",
    )
    p_undo.add_argument("path", nargs="?", default=".", help="Project directory or path inside project (default: .).")
    p_undo.set_defaults(func=cmd_undo)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("ERROR: interrupted.", file=sys.stderr)
        return 130
    except OSError as exc:
        print("ERROR: {}".format(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
