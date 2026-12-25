#!/usr/bin/env python3
"""Vibe Overdrive v5 Zero-Waste — Atomic Multi-File Patch + 1-Turn Ship Gate.

Collapses multi-file edits (exact search/replace, multi-op edits, file writes,
and deletions) + rollback snapshotting + `vibe_ship` pre-flight gate into ONE
transactional tool call and ONE model turn.

CLI:
  python vibe_apply.py apply [path] --spec <json_file|-> [--dry-run] [--no-ship]
      [--fast] [--rollback-on-block] [--allow-audit-warn]
      [--price-in 3.00] [--budget 1200] [--no-telemetry]
  python vibe_apply.py [path] --spec <json_file|-> ...   (shorthand)
  python vibe_apply.py undo [path]

Strictly Python 3.8+ standard library only, zero third-party dependencies.
"""
from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import vibe_common  # noqa: E402

try:
    import vibe_ship  # noqa: E402
except ImportError:
    vibe_ship = None  # type: ignore

UNDO_REL_PATH = Path(".vibe") / "undo" / "last_apply.json"
MAX_EDIT_FILE_BYTES = 4 * 1024 * 1024
DEFAULT_PRICE_IN = 3.00
DEFAULT_BUDGET = 1200


# ---------------------------------------------------------------------------
# Path & Safe File I/O Helpers
# ---------------------------------------------------------------------------

def _is_strictly_within(target: Path, root: Path) -> bool:
    """Return True iff target resolves strictly inside root (blocks traversal & root itself)."""
    try:
        rel = target.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return str(rel) not in ("", ".")


def _resolve_edit_path(root: Path, raw_file: str) -> Optional[Path]:
    """Resolve an edit spec file path and enforce strict containment within root."""
    if not isinstance(raw_file, str):
        return None
    cleaned = raw_file.strip()
    if not cleaned or "\x00" in cleaned:
        return None
    p = Path(cleaned)
    candidate = p.resolve() if p.is_absolute() else (root / p).resolve()
    if not _is_strictly_within(candidate, root):
        return None
    return candidate


def _read_utf8_exact(path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Read UTF-8 text preserving exact LF/CRLF line endings.

    Returns (text, error_reason). Exactly one of the two is None.
    """
    try:
        st = path.stat()
    except OSError as exc:
        return None, "cannot stat file: {}".format(exc)
    if st.st_size > MAX_EDIT_FILE_BYTES:
        return None, "file exceeds {}MB safety limit".format(MAX_EDIT_FILE_BYTES // (1024 * 1024))
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, "cannot read file: {}".format(exc)
    if vibe_common.is_binary_bytes(raw[:4096]):
        return None, "binary file not supported"
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "file is not valid UTF-8"


def _write_utf8_atomic(path: Path, text: str) -> None:
    """Atomically write UTF-8 bytes preserving exact LF/CRLF endings."""
    data = text.encode("utf-8")
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ".vibe_apply_tmp_{}_{}_{}".format(
        os.getpid(), int(time.time() * 1000000) % 1000000, path.name
    )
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


def _count_line_delta(old_text: Optional[str], new_text: Optional[str]) -> Tuple[int, int]:
    """Return (added_lines, removed_lines) between old_text and new_text."""
    if old_text is None and new_text is None:
        return 0, 0
    if old_text is None:
        return len(new_text.splitlines()) if new_text else 0, 0
    if new_text is None:
        return 0, len(old_text.splitlines()) if old_text else 0
    if old_text == new_text:
        return 0, 0
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    added = 0
    removed = 0
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def _apply_line_span_replace(
    content: str,
    start_line: int,
    end_line: int,
    replace: str,
    expect_sha256: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Replace 1-indexed inclusive [start_line..end_line] without echoing target text."""
    if not isinstance(replace, str):
        return None, "replace must be a string"
    if not isinstance(start_line, int) or not isinstance(end_line, int):
        return None, "start_line and end_line must be integers"
    use_crlf = "\r\n" in content
    had_trailing_nl = content.endswith("\n")
    norm_lines = content.replace("\r\n", "\n").split("\n")
    if had_trailing_nl and norm_lines and norm_lines[-1] == "":
        norm_lines.pop()
    total = len(norm_lines)
    if start_line < 1 or end_line < start_line or end_line > total:
        return None, "line span {}-{} out of range (1..{})".format(start_line, end_line, total)
    if expect_sha256:
        exp = str(expect_sha256).strip().lower()
        canonical = "\n".join(norm_lines[start_line - 1 : end_line])
        actual = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if not actual.startswith(exp):
            return None, "sha256 mismatch on L{}-{} (expected {}, actual {})".format(
                start_line, end_line, exp, actual[:12]
            )
    rep_norm = replace.replace("\r\n", "\n")
    if rep_norm.endswith("\n"):
        rep_lines = rep_norm[:-1].split("\n") if rep_norm[:-1] != "" else [""]
        if replace == "":
            rep_lines = []
    else:
        rep_lines = rep_norm.split("\n") if rep_norm != "" else []
    new_lines = norm_lines[: start_line - 1] + rep_lines + norm_lines[end_line:]
    sep = "\r\n" if use_crlf else "\n"
    joined = sep.join(new_lines)
    if had_trailing_nl and (new_lines or replace.endswith("\n")):
        joined += sep
    return joined, None


def _apply_symbol_replace(
    fpath: Path,
    root_resolved: Path,
    content: str,
    symbol_name: str,
    replace: str,
    expect_sha256: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Replace an AST symbol (function, class, or Class.method) by name with zero target echoing."""
    if not isinstance(symbol_name, str) or not symbol_name.strip():
        return None, "symbol must be a non-empty string"
    try:
        import vibe_slice as _vs
    except ImportError as exc:
        return None, "vibe_slice unavailable for symbol patching: {}".format(exc)
    norm_text = content.replace("\r\n", "\n")
    matches, available = _vs.find_symbol_in_file(fpath, root_resolved, norm_text, symbol_name.strip())
    if not matches:
        hint = ", ".join(available[:8]) if available else "no symbols parsed"
        return None, "symbol {!r} not found (available: {})".format(symbol_name, hint)
    if len(matches) > 1:
        spans = ", ".join("{}[L{}-{}]".format(m.get("qualname"), m.get("start"), m.get("end")) for m in matches[:5])
        return None, "ambiguous symbol {!r} ({} matches: {})".format(symbol_name, len(matches), spans)
    sym = matches[0]
    return _apply_line_span_replace(
        content,
        int(sym["start"]),
        int(sym["end"]),
        replace,
        expect_sha256=expect_sha256,
    )


def _apply_symbol_sub(
    fpath: Path,
    root_resolved: Path,
    content: str,
    symbol_name: str,
    subs: Any,
    expect_sha256: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Apply 1+ micro search/replace subs scoped strictly inside an AST symbol's line boundaries."""
    if not isinstance(symbol_name, str) or not symbol_name.strip():
        return None, "symbol must be a non-empty string"
    if not isinstance(subs, list) or not subs:
        return None, "'sub' must be a non-empty list of [old, new] pairs or {old, new} objects"
    try:
        import vibe_slice as _vs
    except ImportError as exc:
        return None, "vibe_slice unavailable for symbol patching: {}".format(exc)

    use_crlf = "\r\n" in content
    norm_text = content.replace("\r\n", "\n")
    matches, available = _vs.find_symbol_in_file(fpath, root_resolved, norm_text, symbol_name.strip())
    if not matches:
        hint = ", ".join(available[:8]) if available else "no symbols parsed"
        return None, "symbol {!r} not found (available: {})".format(symbol_name, hint)
    if len(matches) > 1:
        spans = ", ".join("{}[L{}-{}]".format(m.get("qualname"), m.get("start"), m.get("end")) for m in matches[:5])
        return None, "ambiguous symbol {!r} ({} matches: {})".format(symbol_name, len(matches), spans)

    sym = matches[0]
    s_ln, e_ln = int(sym["start"]), int(sym["end"])
    norm_lines = norm_text.split("\n")
    if norm_text.endswith("\n") and norm_lines and norm_lines[-1] == "":
        norm_lines = norm_lines[:-1]
    span_text = "\n".join(norm_lines[s_ln - 1 : e_ln])

    for s_idx, item in enumerate(subs, 1):
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            old_s, new_s = item[0], item[1]
            rep_all = bool(item[2]) if len(item) >= 3 else False
        elif isinstance(item, dict):
            old_s, new_s = item.get("old"), item.get("new")
            rep_all = bool(item.get("all", False))
        else:
            return None, "sub #{} in symbol {!r} must be [old, new] or {{old, new}}".format(s_idx, symbol_name)
        updated_span, sub_err = _apply_single_replace(span_text, old_s, new_s, rep_all)
        if sub_err is not None:
            return None, "symbol {!r} sub #{}: {}".format(symbol_name, s_idx, sub_err)
        assert updated_span is not None
        span_text = updated_span

    if use_crlf:
        span_text = span_text.replace("\n", "\r\n")
    return _apply_line_span_replace(content, s_ln, e_ln, span_text, expect_sha256=expect_sha256)


def _locate_unique_symbol(
    fpath: Path,
    root_resolved: Path,
    content: str,
    symbol_name: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if not isinstance(symbol_name, str) or not symbol_name.strip():
        return None, "symbol must be a non-empty string"
    try:
        import vibe_slice as _vs
    except ImportError as exc:
        return None, "vibe_slice unavailable for symbol patching: {}".format(exc)
    norm_text = content.replace("\r\n", "\n")
    matches, available = _vs.find_symbol_in_file(fpath, root_resolved, norm_text, symbol_name.strip())
    if not matches:
        hint = ", ".join(available[:8]) if available else "no symbols parsed"
        return None, "symbol {!r} not found (available: {})".format(symbol_name, hint)
    if len(matches) > 1:
        spans = ", ".join("{}[L{}-{}]".format(m.get("qualname"), m.get("start"), m.get("end")) for m in matches[:5])
        return None, "ambiguous symbol {!r} ({} matches: {})".format(symbol_name, len(matches), spans)
    return matches[0], None


def _apply_symbol_delete(
    fpath: Path,
    root_resolved: Path,
    content: str,
    symbol_name: str,
    expect_sha256: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Delete an entire AST symbol cleanly by line span (-99% output tokens vs echoing target)."""
    sym, err = _locate_unique_symbol(fpath, root_resolved, content, symbol_name)
    if err is not None or sym is None:
        return None, err
    s_ln, e_ln = int(sym["start"]), int(sym["end"])
    if expect_sha256 is not None:
        _, sha_err = _apply_line_span_replace(content, s_ln, e_ln, "", expect_sha256=expect_sha256)
        if sha_err is not None:
            return None, sha_err
    norm_lines = content.replace("\r\n", "\n").splitlines()
    if e_ln < len(norm_lines) and not norm_lines[e_ln].strip():
        e_ln += 1
    return _apply_line_span_replace(content, s_ln, e_ln, "")


def _apply_symbol_insert(
    fpath: Path,
    root_resolved: Path,
    content: str,
    symbol_name: str,
    spec: Any,
    after: bool,
    expect_sha256: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Insert code immediately before or after an anchor snippet strictly inside an AST symbol."""
    sym, err = _locate_unique_symbol(fpath, root_resolved, content, symbol_name)
    if err is not None or sym is None:
        return None, err
    if isinstance(spec, (list, tuple)) and len(spec) == 2 and isinstance(spec[0], str) and isinstance(spec[1], str):
        pairs = [(spec[0], spec[1])]
    elif isinstance(spec, list) and spec and all(isinstance(x, (list, tuple)) and len(x) >= 2 for x in spec):
        pairs = [(str(x[0]), str(x[1])) for x in spec]
    elif isinstance(spec, dict) and isinstance(spec.get("anchor"), str) and isinstance(spec.get("code"), str):
        pairs = [(spec["anchor"], spec["code"])]
    else:
        key_n = "insert_after" if after else "insert_before"
        return None, f"'{key_n}' must be [anchor, code] or {{anchor, code}}"

    subs: List[List[str]] = []
    for anchor, code in pairs:
        if not anchor:
            return None, "insert anchor must be non-empty"
        joiner = "" if (anchor.endswith("\n") or code.startswith("\n")) else "\n"
        combined = (anchor + joiner + code) if after else (code + ("" if code.endswith("\n") else "\n") + anchor)
        subs.append([anchor, combined])
    return _apply_symbol_sub(fpath, root_resolved, content, symbol_name, subs, expect_sha256=expect_sha256)


def _apply_single_op_dict(
    fpath: Path,
    root_resolved: Path,
    content: str,
    op: Dict[str, Any],
) -> Tuple[Optional[str], Optional[str]]:
    """Dispatch a single edit dict (symbol+sub/insert/delete/replace, start_line/end_line, or target/replace)."""
    if "symbol" in op:
        if op.get("delete_symbol"):
            return _apply_symbol_delete(
                fpath,
                root_resolved,
                content,
                op["symbol"],
                expect_sha256=op.get("expect_sha256"),
            )
        if "insert_after" in op:
            return _apply_symbol_insert(
                fpath,
                root_resolved,
                content,
                op["symbol"],
                op["insert_after"],
                after=True,
                expect_sha256=op.get("expect_sha256"),
            )
        if "insert_before" in op:
            return _apply_symbol_insert(
                fpath,
                root_resolved,
                content,
                op["symbol"],
                op["insert_before"],
                after=False,
                expect_sha256=op.get("expect_sha256"),
            )
        if "sub" in op:
            return _apply_symbol_sub(
                fpath,
                root_resolved,
                content,
                op["symbol"],
                op["sub"],
                expect_sha256=op.get("expect_sha256"),
            )
        if "replace" not in op:
            return None, "'symbol' edit requires one of 'sub', 'insert_after', 'insert_before', 'delete_symbol', or 'replace'"
        return _apply_symbol_replace(
            fpath,
            root_resolved,
            content,
            op["symbol"],
            op["replace"],
            expect_sha256=op.get("expect_sha256"),
        )
    if "start_line" in op or "end_line" in op:
        if "start_line" not in op or "end_line" not in op or "replace" not in op:
            return None, "line-span edit requires 'start_line', 'end_line', and 'replace'"
        return _apply_line_span_replace(
            content,
            op["start_line"],
            op["end_line"],
            op["replace"],
            expect_sha256=op.get("expect_sha256"),
        )
    if "target" in op and "replace" in op:
        return _apply_single_replace(content, op["target"], op["replace"], bool(op.get("all", False)))
    return None, "requires ('symbol' + mutation), ('start_line' + 'end_line' + 'replace'), or ('target' + 'replace')"
def _apply_single_replace(
    content: str,
    target: str,
    replace: str,
    replace_all: bool,
) -> Tuple[Optional[str], Optional[str]]:
    """Apply one exact search/replace op in memory (CRLF-aware).

    Returns (new_content, error_reason).
    """
    if not isinstance(target, str) or target == "":
        return None, "target must be a non-empty string"
    if not isinstance(replace, str):
        return None, "replace must be a string"

    eff_target = target
    eff_replace = replace
    count = content.count(eff_target)

    # Graceful LF -> CRLF adaptation when editing CRLF files on Windows
    if count == 0 and "\r\n" in content and "\r\n" not in target and "\n" in target:
        crlf_target = target.replace("\n", "\r\n")
        crlf_count = content.count(crlf_target)
        if crlf_count > 0:
            eff_target = crlf_target
            eff_replace = replace.replace("\r\n", "\n").replace("\n", "\r\n")
            count = crlf_count
    elif count > 0 and "\r\n" in content and "\r\n" not in eff_replace and "\n" in eff_replace:
        # Preserve CRLF line endings when inserting multi-line LF text into a CRLF file
        eff_replace = eff_replace.replace("\n", "\r\n")

    if count == 0:
        preview = target.replace("\n", "\\n")
        if len(preview) > 48:
            preview = preview[:45] + "..."
        return None, "target not found ({!r})".format(preview)

    if count > 1 and not replace_all:
        return None, "ambiguous target ({} matches)".format(count)

    if replace_all:
        updated = content.replace(eff_target, eff_replace)
    else:
        updated = content.replace(eff_target, eff_replace, 1)
    return updated, None


# ---------------------------------------------------------------------------
# Spec Loading & Phase 1 Transactional Validation
# ---------------------------------------------------------------------------

def _load_spec(spec_arg: str) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """Load and parse JSON spec from file path or stdin ('-')."""
    try:
        if spec_arg == "-":
            if sys.stdin is None:
                return None, "stdin is unavailable"
            raw_text = sys.stdin.read()
        else:
            spec_path = Path(spec_arg).expanduser().resolve()
            if not spec_path.is_file():
                return None, "spec file not found: {}".format(spec_arg)
            raw_text = spec_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, "failed to read spec: {}".format(exc)

    if not raw_text.strip():
        return None, "spec input is empty"

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return None, "invalid JSON spec: {}".format(exc)

    if not isinstance(parsed, dict) or not isinstance(parsed.get("edits"), list):
        return None, 'spec must be a JSON object with an "edits" array'

    edits = parsed["edits"]
    if not edits:
        return None, '"edits" array is empty'

    validated: List[Dict[str, Any]] = []
    for idx, item in enumerate(edits):
        if not isinstance(item, dict):
            return None, "edit #{} must be a JSON object".format(idx + 1)
        validated.append(item)
    return validated, None


def _validate_and_plan(
    root: Path,
    edits: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Phase 1: Validate every edit purely in memory before touching disk.

    Returns (plan_items, errors). If errors is non-empty, disk must NOT be modified.
    Each plan item:
      {
        "path": Path,
        "rel": str,
        "existed": bool,
        "original": Optional[str],
        "final": Optional[str],   # None means delete
        "action": "edit" | "write" | "delete",
        "added": int,
        "removed": int,
      }
    """
    errors: List[str] = []
    root_resolved = root.resolve()

    # Ordered tracking of touched files
    order: List[Path] = []
    originals: Dict[Path, Tuple[bool, Optional[str]]] = {}
    virtual: Dict[Path, Optional[str]] = {}
    actions: Dict[Path, str] = {}

    def _ensure_loaded(fpath: Path, label: str) -> bool:
        if fpath in originals:
            return True
        if fpath.exists():
            if fpath.is_dir():
                errors.append("{}: target path is a directory".format(label))
                return False
            text, err = _read_utf8_exact(fpath)
            if err is not None:
                errors.append("{}: {}".format(label, err))
                return False
            originals[fpath] = (True, text)
            virtual[fpath] = text
        else:
            originals[fpath] = (False, None)
            virtual[fpath] = None
        order.append(fpath)
        return True

    # Order multiple non-overlapping start_line..end_line edits on the same file bottom-to-top
    # so pre-edit line numbers stay exact instead of shifting after earlier edits.
    span_groups: Dict[str, List[Tuple[int, int, int]]] = {}
    for i, entry in enumerate(edits):
        if isinstance(entry, dict) and isinstance(entry.get("file"), str) and ("start_line" in entry or "end_line" in entry):
            try:
                sl = int(entry["start_line"])
                el = int(entry["end_line"])
                span_groups.setdefault(entry["file"].strip(), []).append((sl, el, i))
            except (KeyError, TypeError, ValueError):
                pass
    ordered_edits = list(edits)
    for raw_f, spans in span_groups.items():
        if len(spans) <= 1:
            continue
        asc = sorted(spans, key=lambda x: (x[0], x[1]))
        overlap = next(((asc[k], asc[k + 1]) for k in range(len(asc) - 1) if asc[k][1] >= asc[k + 1][0]), None)
        if overlap is not None:
            errors.append(
                "{}: overlapping line-range edits L{}-{} and L{}-{}".format(
                    raw_f, overlap[0][0], overlap[0][1], overlap[1][0], overlap[1][1]
                )
            )
            continue
        orig_positions = sorted(x[2] for x in spans)
        desc_entries = [edits[x[2]] for x in reversed(asc)]
        for pos, ent in zip(orig_positions, desc_entries):
            ordered_edits[pos] = ent
    if errors:
        return [], errors

    for idx, entry in enumerate(ordered_edits, start=1):
        raw_file = entry.get("file")
        if not isinstance(raw_file, str) or not raw_file.strip():
            errors.append("edit #{}: missing or invalid 'file' field".format(idx))
            continue

        fpath = _resolve_edit_path(root_resolved, raw_file)
        if fpath is None:
            errors.append("{}: path escapes root (path-traversal blocked)".format(raw_file))
            continue

        rel = vibe_common.rel_posix(fpath, root_resolved)

        has_symbol = "symbol" in entry
        has_span = "start_line" in entry or "end_line" in entry
        has_target = ("target" in entry) or ("replace" in entry and not has_symbol and not has_span)
        has_ops = "ops" in entry
        has_write = "write" in entry
        has_delete = bool(entry.get("delete"))

        mode_count = sum(1 for flag in (has_symbol, has_span, has_target, has_ops, has_write, has_delete) if flag)
        if mode_count == 0:
            errors.append(
                "{}: must specify one of symbol/replace, start_line..end_line/replace, target/replace, ops, write, or delete".format(rel)
            )
            continue
        if mode_count > 1:
            errors.append(
                "{}: conflicting actions (use only one edit mode per entry)".format(
                    rel
                )
            )
            continue

        if not _ensure_loaded(fpath, rel):
            continue

        if has_write:
            new_content = entry.get("write")
            if not isinstance(new_content, str):
                errors.append("{}: 'write' must be a string".format(rel))
                continue
            virtual[fpath] = new_content
            actions[fpath] = "write" if not originals[fpath][0] else "edit"
            continue

        if has_delete:
            if virtual[fpath] is None:
                errors.append("{}: cannot delete missing file".format(rel))
                continue
            virtual[fpath] = None
            actions[fpath] = "delete"
            continue

        # Target/replace or multi-op edit requires existing virtual file
        cur_text = virtual[fpath]
        if cur_text is None:
            errors.append("{}: file does not exist".format(rel))
            continue

        if has_symbol or has_span or has_target:
            if has_target and ("target" not in entry or "replace" not in entry):
                errors.append("{}: both 'target' and 'replace' are required".format(rel))
                continue
            updated, err = _apply_single_op_dict(fpath, root_resolved, cur_text, entry)
            if err is not None:
                errors.append("{}: {}".format(rel, err))
                continue
            virtual[fpath] = updated
            actions[fpath] = "edit"
            continue

        if has_ops:
            ops = entry.get("ops")
            if not isinstance(ops, list) or not ops:
                errors.append("{}: 'ops' must be a non-empty list".format(rel))
                continue
            working = cur_text
            op_failed = False
            for op_idx, op in enumerate(ops, start=1):
                if not isinstance(op, dict):
                    errors.append(
                        "{} [op #{}]: op must be a dict".format(rel, op_idx)
                    )
                    op_failed = True
                    break
                updated, err = _apply_single_op_dict(fpath, root_resolved, working, op)
                if err is not None:
                    errors.append("{} [op #{}]: {}".format(rel, op_idx, err))
                    op_failed = True
                    break
                assert updated is not None
                working = updated
            if not op_failed:
                virtual[fpath] = working
                actions[fpath] = "edit"

    if errors:
        return [], errors

    plan: List[Dict[str, Any]] = []
    for fpath in order:
        existed, orig_text = originals[fpath]
        final_text = virtual[fpath]
        rel = vibe_common.rel_posix(fpath, root_resolved)
        added, removed = _count_line_delta(orig_text, final_text)
        plan.append(
            {
                "path": fpath,
                "rel": rel,
                "existed": existed,
                "original": orig_text,
                "final": final_text,
                "action": actions.get(fpath, "edit"),
                "added": added,
                "removed": removed,
            }
        )
    return plan, []


# ---------------------------------------------------------------------------
# Phase 2: Snapshot, Atomic Apply & Rollback/Undo
# ---------------------------------------------------------------------------

def _save_snapshot(root: Path, plan: List[Dict[str, Any]]) -> Path:
    """Persist pre-apply rollback snapshot to <root>/.vibe/undo/last_apply.json."""
    vibe_common.ensure_vibe_dir(root)
    snap_path = root.resolve() / UNDO_REL_PATH
    snap_files: List[Dict[str, Any]] = []
    for item in plan:
        snap_files.append(
            {
                "rel": item["rel"],
                "existed": bool(item["existed"]),
                "content": item["original"],
                "action": item["action"],
            }
        )
    payload = {
        "version": 1,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "root": str(root.resolve()),
        "files": snap_files,
    }
    _write_utf8_atomic(snap_path, json.dumps(payload, indent=2) + "\n")
    return snap_path


def _restore_from_snapshot_data(root: Path, files_list: List[Dict[str, Any]]) -> Tuple[int, Optional[str]]:
    """Restore files strictly inside root from snapshot file entries.

    Returns (restored_count, error_reason).
    """
    root_resolved = root.resolve()
    # Validate all paths first before touching disk
    validated: List[Tuple[Path, bool, Optional[str]]] = []
    for idx, entry in enumerate(files_list):
        if not isinstance(entry, dict):
            return 0, "malformed snapshot entry #{}".format(idx + 1)
        rel = entry.get("rel")
        existed = entry.get("existed")
        content = entry.get("content")
        if not isinstance(rel, str) or not isinstance(existed, bool):
            return 0, "malformed snapshot entry #{}".format(idx + 1)
        if existed and not isinstance(content, str):
            return 0, "snapshot entry '{}' missing original content".format(rel)
        dest = _resolve_edit_path(root_resolved, rel)
        if dest is None:
            return 0, "unsafe path in snapshot: {}".format(rel)
        validated.append((dest, existed, content))

    restored = 0
    for dest, existed, content in validated:
        if existed:
            assert content is not None
            _write_utf8_atomic(dest, content)
            restored += 1
        else:
            if dest.exists():
                dest.unlink()
            restored += 1
    return restored, None


def _execute_plan(root: Path, plan: List[Dict[str, Any]]) -> Tuple[Optional[Path], Optional[str]]:
    """Save snapshot and apply all file writes/deletes with automatic failure rollback."""
    try:
        snap_path = _save_snapshot(root, plan)
    except OSError as exc:
        return None, "failed to save undo snapshot: {}".format(exc)

    applied_so_far: List[Dict[str, Any]] = []
    try:
        for item in plan:
            fpath: Path = item["path"]
            final_text: Optional[str] = item["final"]
            if final_text is None:
                if fpath.exists():
                    fpath.unlink()
            else:
                _write_utf8_atomic(fpath, final_text)
            applied_so_far.append(
                {
                    "rel": item["rel"],
                    "existed": bool(item["existed"]),
                    "content": item["original"],
                }
            )
    except OSError as exc:
        # Best-effort immediate rollback of already-written files
        try:
            _restore_from_snapshot_data(root, applied_so_far)
        except OSError:
            pass
        return snap_path, "write error (rolled back partial writes): {}".format(exc)

    return snap_path, None


def _find_undo_snapshot(target: Path) -> Optional[Tuple[Path, Path]]:
    """Locate (root, last_apply.json) checking target first, then repo ancestors."""
    resolved = target.expanduser().resolve()
    start = resolved if resolved.is_dir() else resolved.parent
    direct = start / UNDO_REL_PATH
    if direct.is_file():
        return start, direct

    repo_root = vibe_common.find_repo_root(start)
    candidate = repo_root / UNDO_REL_PATH
    if candidate.is_file():
        return repo_root, candidate
    return None


# ---------------------------------------------------------------------------
# Integrated In-Process Ship Gate (vibe_ship)
# ---------------------------------------------------------------------------

def _summarize_ship_output(ship_rc: int, raw_output: str) -> Tuple[str, List[str]]:
    """Distill vibe_ship stdout into a 1-line summary + concise blocker details."""
    lines = [ln.rstrip() for ln in raw_output.splitlines() if ln.strip()]

    verify_tag = "SKIP"
    audit_tag = "0 HIGH"
    cycles_tag = "0"
    failing_summaries: List[str] = []
    blocker_details: List[str] = []

    in_failing_gate = False
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith("# ") or stripped.startswith("- meter:"):
            in_failing_gate = False
            continue

        if ln.startswith("- verify:"):
            rest = ln[len("- verify:"):].strip()
            in_failing_gate = rest.startswith("FAIL")
            if rest.startswith("PASS"):
                verify_tag = "PASS"
            elif rest.startswith("FAIL"):
                verify_tag = "FAIL"
                failing_summaries.append("verify " + rest)
            else:
                verify_tag = rest.split(" ", 1)[0]
        elif ln.startswith("- audit:"):
            rest = ln[len("- audit:"):].strip()
            in_failing_gate = rest.startswith("BLOCKED") or rest.startswith("FAIL")
            m = re.search(r"(\d+)\s+HIGH", rest)
            if m:
                audit_tag = "{} HIGH".format(m.group(1))
            elif rest.startswith("SKIP"):
                audit_tag = "SKIP"
            if in_failing_gate:
                failing_summaries.append("audit " + rest)
        elif ln.startswith("- cycles:"):
            rest = ln[len("- cycles:"):].strip()
            in_failing_gate = rest.startswith("FAIL")
            m = re.search(r"\((\d+)\s+", rest)
            if m:
                cycles_tag = m.group(1)
            elif rest.startswith("SKIP"):
                cycles_tag = "SKIP"
            if in_failing_gate:
                failing_summaries.append("cycles " + rest)
        elif ln.startswith("- diff:"):
            rest = ln[len("- diff:"):].strip()
            in_failing_gate = rest.startswith("BLOCKED") or rest.startswith("FAIL")
            if in_failing_gate:
                failing_summaries.append("diff " + rest)
        elif ln.startswith("  ") and in_failing_gate:
            detail = stripped
            if len(detail) > 120:
                detail = detail[:117] + "..."
            blocker_details.append(detail)

    if ship_rc == 0:
        summary = "SHIP READY (verify {} | audit {} | cycles {})".format(
            verify_tag, audit_tag, cycles_tag
        )
        return summary, []

    if failing_summaries:
        summary = "BLOCKED ({})".format(" | ".join(failing_summaries[:3]))
    else:
        summary = "BLOCKED (ship gate exited {})".format(ship_rc)
    return summary, blocker_details[:8]


def _run_ship_gate(
    root: Path,
    fast: bool,
    allow_audit_warn: bool,
    price_in: float,
    budget: int,
) -> Tuple[int, str, List[str], int]:
    """Invoke vibe_ship in-process with force=True and return (rc, summary, details, raw_chars)."""
    if vibe_ship is None:
        return 1, "BLOCKED (vibe_ship unavailable)", [], 0

    ship_argv: List[str] = [
        str(root),
        "--force",
        "--price-in",
        str(price_in),
        "--budget",
        str(budget),
        "--no-telemetry",
    ]
    if fast:
        ship_argv.append("--fast")
    if allow_audit_warn:
        ship_argv.append("--allow-audit-warn")

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = int(vibe_ship.main(ship_argv))
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:
        return 1, "BLOCKED (ship error: {})".format(str(exc)[:80]), [], 0

    captured = out_buf.getvalue()
    if not captured.strip() and err_buf.getvalue().strip():
        captured = err_buf.getvalue()
    summary, details = _summarize_ship_output(rc, captured)
    return rc, summary, details, len(captured)


# ---------------------------------------------------------------------------
# Subcommand Handlers
# ---------------------------------------------------------------------------

def cmd_apply(args: argparse.Namespace) -> int:
    if args.price_in < 0:
        sys.stderr.write("error: --price-in must be >= 0\n")
        return 2
    if args.budget < 80:
        sys.stderr.write("error: --budget must be >= 80\n")
        return 2

    target_dir = Path(args.path).expanduser().resolve()
    if not target_dir.exists() or not target_dir.is_dir():
        sys.stderr.write("error: target directory does not exist: {}\n".format(args.path))
        return 2

    t0 = time.monotonic()
    edits, load_err = _load_spec(args.spec)
    if load_err is not None or edits is None:
        sys.stderr.write("error: {}\n".format(load_err))
        return 1

    repo_name = target_dir.name or str(target_dir)

    # Phase 1: Pure in-memory transactional validation
    plan, val_errors = _validate_and_plan(target_dir, edits)
    if val_errors:
        elapsed = time.monotonic() - t0
        lines = [
            "# VIBE APPLY: {} [ABORTED — 0 files modified | {} error(s) | {:.2f}s]".format(
                repo_name, len(val_errors), elapsed
            )
        ]
        for err in val_errors[:15]:
            lines.append("- " + err)
        if len(val_errors) > 15:
            lines.append("- ... (+{} more errors)".format(len(val_errors) - 15))
        sys.stdout.write("\n".join(lines) + "\n")
        return 1

    total_added = sum(int(item["added"]) for item in plan)
    total_removed = sum(int(item["removed"]) for item in plan)
    file_count = len(plan)
    file_word = "file" if file_count == 1 else "files"

    # Raw baseline chars: once per touched file (no artificial padding or double-counting)
    raw_file_chars = sum(
        max(len(item["original"] or ""), len(item["final"] or ""))
        for item in plan
    )

    # Dry-run mode: report validated plan without touching disk
    if args.dry_run:
        elapsed = time.monotonic() - t0
        lines = [
            "# VIBE APPLY: {} [DRY-RUN {} {} (+{}/-{}) | {:.2f}s]".format(
                repo_name, file_count, file_word, total_added, total_removed, elapsed
            )
        ]
        for item in plan:
            tag = ""
            if item["action"] == "write" and not item["existed"]:
                tag = " [NEW]"
            elif item["action"] == "delete":
                tag = " [DEL]"
            lines.append("- {} (+{}/-{}){}".format(item["rel"], item["added"], item["removed"], tag))
        body = "\n".join(lines)
        # Dry-run writes nothing; record 0 saved tokens
        stats = vibe_common.record_telemetry(
            tool="vibe_apply",
            raw_chars=len(body),
            out_chars=len(body),
            root=target_dir,
            detail="DRY-RUN ({} {})".format(file_count, file_word),
            persist=not args.no_telemetry,
        )
        sys.stdout.write(body + "\n" + vibe_common.format_savings_footer(stats) + "\n")
        return 0

    # Phase 2: Snapshot & Atomic Write
    snap_path, exec_err = _execute_plan(target_dir, plan)
    if exec_err is not None:
        sys.stderr.write("error: {}\n".format(exec_err))
        return 1

    # Optional Integrated Ship Gate
    ship_rc = 0
    ship_summary = ""
    ship_details: List[str] = []
    ship_raw_chars = 0
    rolled_back = False

    if not args.no_ship:
        ship_rc, ship_summary, ship_details, ship_raw_chars = _run_ship_gate(
            root=target_dir,
            fast=bool(args.fast),
            allow_audit_warn=bool(args.allow_audit_warn),
            price_in=float(args.price_in),
            budget=int(args.budget),
        )
        if ship_rc != 0 and args.rollback_on_block and snap_path is not None:
            try:
                snap_payload = json.loads(snap_path.read_bytes().decode("utf-8"))
                snap_files = snap_payload.get("files", [])
                _restored, rb_err = _restore_from_snapshot_data(target_dir, snap_files)
                if rb_err is not None:
                    ship_details.append("rollback error: {}".format(rb_err))
                else:
                    try:
                        snap_path.unlink()
                    except OSError:
                        pass
                    rolled_back = True
            except Exception as exc:
                ship_details.append("rollback error: {}".format(exc))

    elapsed = time.monotonic() - t0

    # Build ultra-compact combined report
    if rolled_back:
        header = "# VIBE APPLY: {} [ROLLED BACK — ship gate BLOCKED | {:.2f}s]".format(
            repo_name, elapsed
        )
    elif args.no_ship:
        header = "# VIBE APPLY: {} [APPLIED {} {} (+{}/-{}) | {:.2f}s]".format(
            repo_name, file_count, file_word, total_added, total_removed, elapsed
        )
    elif ship_rc == 0:
        header = "# VIBE APPLY: {} [APPLIED {} {} (+{}/-{}) -> SHIP READY | {:.2f}s]".format(
            repo_name, file_count, file_word, total_added, total_removed, elapsed
        )
    else:
        header = "# VIBE APPLY: {} [APPLIED {} {} (+{}/-{}) -> BLOCKED | {:.2f}s]".format(
            repo_name, file_count, file_word, total_added, total_removed, elapsed
        )

    lines = [header]
    if rolled_back:
        lines.append("- restored {} {} from undo snapshot".format(file_count, file_word))
    else:
        for item in plan:
            tag = ""
            if item["action"] == "write" and not item["existed"]:
                tag = " [NEW]"
            elif item["action"] == "delete":
                tag = " [DEL]"
            lines.append("- {} (+{}/-{}){}".format(item["rel"], item["added"], item["removed"], tag))
        try:
            import vibe_ground
            for cwarn in vibe_ground.check_signature_drift(target_dir, plan):
                lines.append("- contract_warn: " + cwarn)
        except Exception:
            pass

    if not args.no_ship:
        lines.append("- ship: {}".format(ship_summary))
        for detail in ship_details:
            lines.append("  " + detail)

    t_rc = 0
    if getattr(args, "targeted_tests", False) and not rolled_back and (args.no_ship or ship_rc == 0):
        try:
            import vibe_autopilot
            t_rels = [item["rel"] for item in plan]
            t_syms = [str(e.get("symbol")) for e in edits if isinstance(e, dict) and e.get("symbol")]
            t_rc, t_summary = vibe_autopilot.run_targeted_tests(target_dir, t_rels, t_syms)
            lines.append("- targeted_tests: " + t_summary)
            if t_rc != 0 and args.rollback_on_block and snap_path is not None and snap_path.is_file():
                snap_payload = json.loads(snap_path.read_bytes().decode("utf-8"))
                _restored, rb_err = _restore_from_snapshot_data(target_dir, snap_payload.get("files", []))
                if rb_err is None:
                    try:
                        snap_path.unlink()
                    except OSError:
                        pass
                    lines[0] = "# VIBE APPLY: {} [ROLLED BACK — targeted tests FAILED | {:.2f}s]".format(
                        repo_name, time.monotonic() - t0
                    )
                    vibe_autopilot.record_auto_pitfall(target_dir, t_rels, t_summary)
        except Exception as exc:
            lines.append("- targeted_tests: SKIP ({})".format(exc))
    if rolled_back:
        try:
            import vibe_autopilot as _vap
            _vap.record_auto_pitfall(target_dir, [it["rel"] for it in plan], ship_summary or "ship gate BLOCKED")
        except Exception:
            pass
            lines.append("- targeted_tests: SKIP ({})".format(exc))
    # Enforce strict token budget
    report = "\n".join(lines)
    if vibe_common.estimate_tokens(report) > args.budget:
        max_chars = max(240, int(args.budget * 3.6))
        if len(report) > max_chars:
            report = report[: max_chars - 3] + "..."

    total_raw_chars = max(raw_file_chars + ship_raw_chars, len(report))
    detail_label = (
        "ROLLED BACK"
        if rolled_back
        else ("APPLIED+SHIP READY" if (not args.no_ship and ship_rc == 0) else ("APPLIED" if args.no_ship else "APPLIED+BLOCKED"))
    )
    stats = vibe_common.record_telemetry(
        tool="vibe_apply",
        raw_chars=total_raw_chars,
        out_chars=len(report),
        root=target_dir,
        detail="{} ({} {})".format(detail_label, file_count, file_word),
        persist=not args.no_telemetry,
    )
    footer = vibe_common.format_savings_footer(stats)
    sys.stdout.write(report + "\n" + footer + "\n")
    return 0 if ((args.no_ship or ship_rc == 0) and t_rc == 0) else 1


def cmd_undo(args: argparse.Namespace) -> int:
    target = Path(args.path).expanduser()
    if not target.exists():
        sys.stderr.write("error: path does not exist: {}\n".format(args.path))
        return 2

    found = _find_undo_snapshot(target)
    if found is None:
        sys.stderr.write("error: no apply undo snapshot found under {}\n".format(target.resolve()))
        return 1

    root, snap_path = found
    try:
        payload = json.loads(snap_path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        sys.stderr.write("error: failed to read undo snapshot: {}\n".format(exc))
        return 1

    files_list = payload.get("files")
    if not isinstance(files_list, list):
        sys.stderr.write("error: malformed undo snapshot (missing 'files' list)\n")
        return 1

    restored, err = _restore_from_snapshot_data(root, files_list)
    if err is not None:
        sys.stderr.write("error: {}\n".format(err))
        return 1

    try:
        snap_path.unlink()
    except OSError:
        pass

    repo_name = root.name or str(root)
    file_word = "file" if restored == 1 else "files"
    sys.stdout.write("# VIBE APPLY UNDO: {} [RESTORED {} {}]\n".format(repo_name, restored, file_word))
    return 0


# ---------------------------------------------------------------------------
# CLI Argument Parsing
# ---------------------------------------------------------------------------

def _normalize_argv(argv: List[str]) -> List[str]:
    """Allow omitting the `apply` subcommand when `--spec` is passed directly."""
    if not argv:
        return argv
    first = argv[0]
    if first in ("apply", "undo", "-h", "--help"):
        return argv
    for tok in argv:
        if tok == "--spec" or tok.startswith("--spec="):
            return ["apply"] + list(argv)
    return argv


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_apply.py",
        description=(
            "Atomic multi-file patch + integrated 1-turn ship gate. "
            "Shorthand: omit 'apply' when passing --spec."
        ),
    )
    sub = parser.add_subparsers(dest="command")

    p_apply = sub.add_parser(
        "apply",
        help="Validate and apply multi-file JSON patch spec atomically, then run vibe_ship.",
    )
    p_apply.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Project root directory (default: .)",
    )
    p_apply.add_argument(
        "--spec",
        required=True,
        metavar="JSON_OR_DASH",
        help="Path to JSON edit spec file, or '-' to read JSON from stdin.",
    )
    p_apply.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate all edits in memory without writing to disk or running ship gate.",
    )
    p_apply.add_argument(
        "--no-ship",
        action="store_true",
        help="Apply edits atomically without running the integrated vibe_ship gate.",
    )
    p_apply.add_argument(
        "--fast",
        action="store_true",
        help="Pass --fast to vibe_ship (syntax/typecheck/lint only; skip slow tests).",
    )
    p_apply.add_argument(
        "--targeted-tests",
        action="store_true",
        help="Auto-discover and run fast targeted unit tests covering touched files/symbols.",
    )
    p_apply.add_argument(
        "--rollback-on-block",
        action="store_true",
        help="Automatically restore files from undo snapshot if vibe_ship returns BLOCKED.",
    )
    p_apply.add_argument(
        "--allow-audit-warn",
        action="store_true",
        help="Pass --allow-audit-warn to vibe_ship (do not block on HIGH audit warnings).",
    )
    p_apply.add_argument(
        "--price-in",
        type=float,
        default=DEFAULT_PRICE_IN,
        help="Input token price per 1M tokens in USD for vibe_ship meter (default: 3.00).",
    )
    p_apply.add_argument(
        "--budget",
        type=int,
        default=DEFAULT_BUDGET,
        help="Strict maximum output token budget (default: 1200).",
    )
    p_apply.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip persisting token-savings telemetry.",
    )

    p_undo = sub.add_parser(
        "undo",
        help="Atomically restore the most recent vibe_apply snapshot (.vibe/undo/last_apply.json).",
    )
    p_undo.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Project root directory (default: .)",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    norm_argv = _normalize_argv(raw_argv)

    parser = build_parser()
    args = parser.parse_args(norm_argv)

    if args.command == "apply":
        return cmd_apply(args)
    if args.command == "undo":
        return cmd_undo(args)

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
