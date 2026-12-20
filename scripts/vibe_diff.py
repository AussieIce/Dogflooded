#!/usr/bin/env python3
"""vibe_diff.py - Semantic Symbol Diff, Cross-Repo Blast-Radius & Pre-Ship Audit.

Replaces thousands of tokens of raw `git diff` + manual grep with an ultra-dense
summary containing:
  1. AST/symbol-level change map ([SIG CHANGED], [body], [added], [deleted])
  2. Cross-repo external caller blast-radius for modified/deleted symbols
  3. Pre-ship hygiene audit (leaked secrets, debug hooks, FIXME/HACK/XXX)

Strictly Python 3.8+ standard library, Windows & Unix safe.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common  # noqa: E402
import vibe_map  # noqa: E402


# ---------------------------------------------------------------------------
# Constants & Audit Patterns
# ---------------------------------------------------------------------------

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
DIFF_GIT_RE = re.compile(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?$')

# Generic names that are noisy for standalone cross-repo word-boundary scans
GENERIC_SHORT_NAMES: Set[str] = {
    "main",
    "run",
    "get",
    "set",
    "add",
    "new",
    "init",
    "load",
    "save",
    "read",
    "open",
    "close",
    "start",
    "stop",
    "test",
    "data",
    "info",
    "item",
    "next",
    "prev",
    "keys",
    "name",
    "type",
    "value",
}

SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("secret:openai", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("secret:google", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("secret:github", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("secret:aws", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("secret:privkey", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)

HARDCODED_KEY_RE = re.compile(
    r"""(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)\s*[:=]\s*["']([^"'\s]{12,})["']"""
)

PLACEHOLDER_TOKENS: Tuple[str, ...] = (
    "example",
    "test",
    "dummy",
    "placeholder",
    "your_",
    "your-",
    "changeme",
    "replace",
    "sample",
    "fake",
    "mock",
    "xxx",
    "000000",
    "123456",
    "todo",
    "insert",
    "<",
    ">",
    "${",
    "{{",
)

DEBUG_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("debug:console.log", re.compile(r"\bconsole\.log\s*\(")),
    ("debug:debugger", re.compile(r"(?:^|[;\s])debugger\s*(?:;|$)")),
    ("debug:pdb", re.compile(r"\bpdb\.set_trace\s*\(")),
    ("debug:breakpoint", re.compile(r"\bbreakpoint\s*\(")),
)

MARKER_RE = re.compile(r"\b(FIXME|HACK|XXX)\b")

COMMENT_PREFIXES: Tuple[str, ...] = ("#", "//", "/*", "*", "<!--", "--")

SNAPSHOT_FILENAME = "snapshot_baseline.json"
SNAPSHOT_MAX_FILES = 500
SNAPSHOT_MAX_BYTES = 512 * 1024


# ---------------------------------------------------------------------------
# Git Helpers
# ---------------------------------------------------------------------------

def _run_git(
    args: List[str],
    cwd: Path,
    timeout: int = 30,
) -> Tuple[int, str, str]:
    """Run git command safely with UTF-8 decoding and disabled path quoting."""
    cmd = ["git", "-c", "core.quotepath=false"] + args
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
        out = proc.stdout.decode("utf-8", errors="replace")
        err = proc.stderr.decode("utf-8", errors="replace")
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        return 124, "", "git command timed out"
    except OSError as exc:
        return 127, "", str(exc)


def _find_git_root(target: Path) -> Optional[Path]:
    cwd = target if target.is_dir() else target.parent
    rc, out, _ = _run_git(["rev-parse", "--show-toplevel"], cwd=cwd)
    if rc != 0:
        return None
    line = out.strip().splitlines()
    if not line:
        return None
    return Path(line[0]).resolve()


def _git_show_blob(repo_root: Path, spec: str) -> Optional[str]:
    """Read a git blob (e.g. 'HEAD:src/a.py' or ':src/a.py') as UTF-8 text."""
    cmd = ["git", "-c", "core.quotepath=false", "show", spec]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=15,
        )
        if proc.returncode != 0:
            return None
        raw = proc.stdout
        if len(raw) > 1024 * 1024:
            return None
        if vibe_common.is_binary_bytes(raw[:4096]):
            return None
        return raw.decode("utf-8", errors="replace")
    except (subprocess.TimeoutExpired, OSError):
        return None


def _is_ignored_relpath(rel_posix: str) -> bool:
    """Return True if any directory segment or filename should be skipped."""
    norm = rel_posix.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return True
    parts = norm.split("/")
    for d in parts[:-1]:
        if vibe_common.should_ignore_dir(d):
            return True
    return vibe_common.should_ignore_file(Path(parts[-1]))


def _unquote_git_path(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    if s.startswith("a/") or s.startswith("b/"):
        s = s[2:]
    return s.replace("\\", "/")


# ---------------------------------------------------------------------------
# Unified Diff Parsing
# ---------------------------------------------------------------------------

def parse_unified_diff(diff_text: str) -> List[Dict[str, Any]]:
    """Parse `git diff --unified=0` output into structured per-file change records."""
    files: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    old_ln = 0
    new_ln = 0
    in_hunk = False

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            m = DIFF_GIT_RE.match(line)
            if m:
                old_p = m.group(1).replace("\\", "/")
                new_p = m.group(2).replace("\\", "/")
            else:
                parts = line.split()
                old_p = _unquote_git_path(parts[2]) if len(parts) > 2 else ""
                new_p = _unquote_git_path(parts[3]) if len(parts) > 3 else old_p
            cur = {
                "path": new_p,
                "old_path": old_p,
                "status": "M",
                "binary": False,
                "added_count": 0,
                "deleted_count": 0,
                "added_lines": [],      # List[Tuple[int, str]]
                "deleted_lines": [],    # List[Tuple[int, str]]
                "delete_anchors": [],   # List[int] (approx line in new file)
                "changed_new_lines": set(),  # Set[int]
                "changed_old_lines": set(),  # Set[int]
                "hunk_snippets": [],    # List[str] compact preview lines
            }
            files.append(cur)
            in_hunk = False
            continue

        if cur is None:
            continue

        if line.startswith("new file mode "):
            cur["status"] = "A"
            continue
        if line.startswith("deleted file mode "):
            cur["status"] = "D"
            continue
        if line.startswith("rename from "):
            cur["old_path"] = line[len("rename from "):].strip().replace("\\", "/")
            cur["status"] = "R"
            continue
        if line.startswith("rename to "):
            cur["path"] = line[len("rename to "):].strip().replace("\\", "/")
            cur["status"] = "R"
            continue
        if line.startswith("Binary files ") or line == "GIT binary patch":
            cur["binary"] = True
            in_hunk = False
            continue
        if line.startswith("--- ") or line.startswith("+++ "):
            if line == "--- /dev/null":
                cur["status"] = "A"
            elif line == "+++ /dev/null":
                cur["status"] = "D"
            continue

        hm = HUNK_RE.match(line)
        if hm:
            old_start = int(hm.group(1))
            new_start = int(hm.group(3))
            old_ln = old_start
            new_ln = new_start
            in_hunk = True
            continue

        if not in_hunk:
            continue

        if line.startswith("+"):
            content = line[1:]
            cur["added_count"] += 1
            cur["added_lines"].append((new_ln, content))
            cur["changed_new_lines"].add(new_ln)
            cur["hunk_snippets"].append("+{}: {}".format(new_ln, content.strip()[:90]))
            new_ln += 1
        elif line.startswith("-"):
            content = line[1:]
            cur["deleted_count"] += 1
            cur["deleted_lines"].append((old_ln, content))
            cur["changed_old_lines"].add(old_ln)
            anchor = new_ln if new_ln > 0 else 1
            cur["delete_anchors"].append(anchor)
            cur["changed_new_lines"].add(anchor)
            cur["hunk_snippets"].append("-{}: {}".format(old_ln, content.strip()[:90]))
            old_ln += 1
        elif line.startswith(" "):
            old_ln += 1
            new_ln += 1

    return files


def parse_porcelain_status(status_text: str) -> Tuple[List[str], int]:
    """Return (untracked_rel_paths, staged_count) from `git status --porcelain`."""
    untracked: List[str] = []
    staged_count = 0
    for line in status_text.splitlines():
        if len(line) < 4:
            continue
        xy = line[:2]
        raw_path = line[3:]
        if xy == "??":
            p = _unquote_git_path(raw_path)
            if p and not p.endswith("/"):
                untracked.append(p)
        elif xy[0] not in (" ", "?"):
            staged_count += 1
    return untracked, staged_count


# ---------------------------------------------------------------------------
# Symbol Mapping & Signature Change Detection
# ---------------------------------------------------------------------------

def _flatten_symbols(symbols: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flatten top-level symbols and their child methods."""
    flat: List[Dict[str, Any]] = []
    for sym in symbols:
        flat.append(sym)
        for ch in sym.get("children", []):
            flat.append(ch)
    return flat


def _header_end_line(lines: List[str], sym: Dict[str, Any]) -> int:
    """Estimate the last line of a symbol's declaration/signature header."""
    start = max(1, int(sym.get("start", 1)))
    end = max(start, int(sym.get("end", start)))
    name = sym.get("name", "")
    # Scan from start (which may include decorators) up to 6 lines ahead
    limit = min(end, start + 6, len(lines))
    found_def = False
    for ln in range(start, limit + 1):
        txt = lines[ln - 1].strip()
        if not found_def and name and name in txt:
            found_def = True
        if found_def:
            # Header typically finishes with ':', '{', '=>', or closing ')'
            if txt.endswith(":") or "{" in txt or "=>" in txt or txt.endswith(";"):
                return ln
    return min(end, start + 1)


def _lines_in_range(line_set: Set[int], start: int, end: int) -> bool:
    for ln in line_set:
        if start <= ln <= end:
            return True
    return False


def _extract_file_symbols(
    repo_root: Path,
    rel_path: str,
    text: Optional[str],
) -> List[Dict[str, Any]]:
    if not text:
        return []
    rec = vibe_map.parse_file_symbols(repo_root / rel_path, repo_root, text=text)
    if not rec:
        return []
    return rec.get("symbols", [])


def analyze_file_symbols(
    repo_root: Path,
    file_rec: Dict[str, Any],
    mode: str,
    base_ref: Optional[str],
    old_text_override: Optional[str] = None,
    new_text_override: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Map changed lines in `file_rec` to AST/symbol changes.

    Returns (symbol_events, extra_raw_chars_used_for_untracked).
    Each event dict has:
      op: '+' | '~' | '-'
      qualname: str
      name: str
      parent_name: str
      kind: str
      start: int
      end: int
      tag: 'SIG CHANGED' | 'body' | 'added' | 'deleted'
      exported: bool
      file: str
      signature: str
    """
    rel_path = file_rec["path"]
    old_path = file_rec.get("old_path") or rel_path
    status = file_rec["status"]
    full_path = repo_root / rel_path

    # Load new text
    new_text: Optional[str] = (
        new_text_override if new_text_override is not None else file_rec.get("_new_text")
    )
    if new_text is None and status != "D":
        if mode == "staged":
            new_text = _git_show_blob(repo_root, ":" + rel_path)
            if new_text is None and full_path.is_file():
                new_text = vibe_common.read_text_safe(full_path)
        elif mode == "base":
            new_text = _git_show_blob(repo_root, "HEAD:" + rel_path)
            if new_text is None and full_path.is_file():
                new_text = vibe_common.read_text_safe(full_path)
        else:
            if full_path.is_file():
                new_text = vibe_common.read_text_safe(full_path)

    # Load old text for signature/addition/deletion comparison
    old_text: Optional[str] = (
        old_text_override if old_text_override is not None else file_rec.get("_old_text")
    )
    if old_text is None and status not in ("A", "U"):
        if mode == "snapshot":
            old_text = None
        elif mode == "base" and base_ref:
            old_text = _git_show_blob(repo_root, "{}:{}".format(base_ref, old_path))
        else:
            old_text = _git_show_blob(repo_root, "HEAD:" + old_path)

    new_syms_tree = _extract_file_symbols(repo_root, rel_path, new_text)
    old_syms_tree = _extract_file_symbols(repo_root, old_path, old_text)

    new_flat = _flatten_symbols(new_syms_tree)
    old_flat = _flatten_symbols(old_syms_tree)

    old_by_qual: Dict[str, Dict[str, Any]] = {}
    for s in old_flat:
        old_by_qual[s.get("qualname") or s["name"]] = s

    new_by_qual: Dict[str, Dict[str, Any]] = {}
    for s in new_flat:
        new_by_qual[s.get("qualname") or s["name"]] = s

    new_lines = new_text.splitlines() if new_text else []
    changed_new: Set[int] = file_rec["changed_new_lines"]
    events: List[Dict[str, Any]] = []

    def _make_event(op: str, sym: Dict[str, Any], tag: str) -> Dict[str, Any]:
        qual = sym.get("qualname") or sym["name"]
        parent = qual.split(".", 1)[0] if "." in qual else ""
        return {
            "op": op,
            "qualname": qual,
            "name": sym["name"],
            "parent_name": parent,
            "kind": sym.get("kind", "fn"),
            "start": int(sym.get("start", 1)),
            "end": int(sym.get("end", sym.get("start", 1))),
            "tag": tag,
            "exported": bool(sym.get("exported", True)),
            "file": rel_path,
            "signature": sym.get("signature", ""),
        }

    # Handle entirely deleted file
    if status == "D":
        for s in old_flat:
            if s.get("kind") == "class" and s.get("children"):
                events.append(_make_event("-", s, "deleted"))
                continue
            if "." not in (s.get("qualname") or ""):
                events.append(_make_event("-", s, "deleted"))
        return events, 0

    # Handle newly added or untracked file
    if status in ("A", "U"):
        for s in new_syms_tree:
            events.append(_make_event("+", s, "added"))
            for ch in s.get("children", [])[:6]:
                events.append(_make_event("+", ch, "added"))
        return events, 0

    # Modified / Renamed file: walk top-level and children carefully
    covered_new_lines: Set[int] = set()
    for sym in new_syms_tree:
        qual = sym.get("qualname") or sym["name"]
        children = sym.get("children", [])
        s_start = int(sym.get("start", 1))
        s_end = int(sym.get("end", s_start))

        # First inspect child methods (e.g., class methods)
        child_events: List[Dict[str, Any]] = []
        child_ranges: List[Tuple[int, int]] = []
        for ch in children:
            c_qual = ch.get("qualname") or ch["name"]
            c_start = int(ch.get("start", 1))
            c_end = int(ch.get("end", c_start))
            child_ranges.append((c_start, c_end))
            if not _lines_in_range(changed_new, c_start, c_end):
                continue
            for ln in range(c_start, c_end + 1):
                if ln in changed_new:
                    covered_new_lines.add(ln)
            old_ch = old_by_qual.get(c_qual)
            if old_ch is None:
                child_events.append(_make_event("+", ch, "added"))
            else:
                hdr_end = _header_end_line(new_lines, ch)
                sig_changed = (
                    (old_ch.get("signature", "") != ch.get("signature", ""))
                    or (old_ch.get("kind", "") != ch.get("kind", ""))
                    or _lines_in_range(changed_new, c_start, hdr_end)
                )
                child_events.append(
                    _make_event("~", ch, "SIG CHANGED" if sig_changed else "body")
                )

        # Check the parent symbol itself (function, const, or class header/body)
        if children:
            hdr_end = _header_end_line(new_lines, sym)
            old_sym = old_by_qual.get(qual)
            non_child_changed = [
                ln for ln in changed_new
                if s_start <= ln <= s_end
                and not any(cs <= ln <= ce for cs, ce in child_ranges)
            ]
            if old_sym is None and _lines_in_range(changed_new, s_start, s_end):
                events.append(_make_event("+", sym, "added"))
            elif old_sym is not None:
                sig_changed = (
                    (old_sym.get("signature", "") != sym.get("signature", ""))
                    or _lines_in_range(changed_new, s_start, hdr_end)
                )
                if sig_changed:
                    events.append(_make_event("~", sym, "SIG CHANGED"))
                elif non_child_changed and not child_events:
                    events.append(_make_event("~", sym, "body"))
            events.extend(child_events)
            for ln in non_child_changed:
                covered_new_lines.add(ln)
        else:
            if not _lines_in_range(changed_new, s_start, s_end):
                continue
            for ln in range(s_start, s_end + 1):
                if ln in changed_new:
                    covered_new_lines.add(ln)
            old_sym = old_by_qual.get(qual)
            if old_sym is None:
                events.append(_make_event("+", sym, "added"))
            else:
                hdr_end = _header_end_line(new_lines, sym)
                sig_changed = (
                    (old_sym.get("signature", "") != sym.get("signature", ""))
                    or (old_sym.get("kind", "") != sym.get("kind", ""))
                    or _lines_in_range(changed_new, s_start, hdr_end)
                )
                events.append(
                    _make_event("~", sym, "SIG CHANGED" if sig_changed else "body")
                )

    # Detect deleted symbols (present in old, absent in new)
    for old_qual, old_sym in old_by_qual.items():
        if old_qual not in new_by_qual:
            # Skip child methods if their entire parent class was already deleted
            if "." in old_qual:
                parent_q = old_qual.split(".", 1)[0]
                if parent_q in old_by_qual and parent_q not in new_by_qual:
                    continue
            events.append(_make_event("-", old_sym, "deleted"))

    # Note top-level/uncovered non-blank changes
    uncovered = sorted(
        ln for ln in changed_new
        if ln not in covered_new_lines
        and (ln - 1 >= len(new_lines) or new_lines[ln - 1].strip())
    )
    if uncovered and not events:
        file_rec["uncovered_range"] = (uncovered[0], uncovered[-1])
    elif uncovered:
        file_rec["top_level_lines"] = uncovered

    return events, 0


# ---------------------------------------------------------------------------
# Blast-Radius Scanner
# ---------------------------------------------------------------------------

def _is_dunder(name: str) -> bool:
    return len(name) >= 4 and name.startswith("__") and name.endswith("__")


def _select_blast_targets(all_events: List[Dict[str, Any]], max_targets: int = 12) -> List[Dict[str, Any]]:
    """Prioritize modified/deleted symbols for cross-repo caller scanning."""
    candidates: List[Tuple[int, Dict[str, Any], str, re.Pattern]] = []
    seen_keys: Set[Tuple[str, str]] = set()

    for ev in all_events:
        tag = ev["tag"]
        if tag == "added":
            continue
        name = ev["name"]
        parent = ev.get("parent_name", "")
        qual = ev["qualname"]
        key = (ev["file"], qual)
        if key in seen_keys:
            continue

        # Handle dunders: skip generic dunders, except __init__ with SIG CHANGED -> scan ClassName(
        if _is_dunder(name):
            if name == "__init__" and tag == "SIG CHANGED" and parent and len(parent) >= 3:
                pat = re.compile(r"\b{}\s*\(".format(re.escape(parent)))
                candidates.append((0, ev, parent, pat))
                seen_keys.add(key)
            continue

        if len(name) < 3:
            continue

        low = name.lower()
        if low in GENERIC_SHORT_NAMES and tag not in ("SIG CHANGED", "deleted"):
            continue

        # Priority: 0 = SIG CHANGED / deleted, 1 = exported body, 2 = private body
        if tag in ("SIG CHANGED", "deleted"):
            prio = 0
        elif ev.get("exported", True):
            prio = 1
        else:
            prio = 2

        if low in GENERIC_SHORT_NAMES and parent:
            # Narrow generic method names to `.method(` or `Parent.method`
            pat = re.compile(
                r"(?:\.{}\s*\(|\b{}\.{}\b)".format(
                    re.escape(name), re.escape(parent), re.escape(name)
                )
            )
        else:
            pat = re.compile(r"\b{}\b".format(re.escape(name)))

        candidates.append((prio, ev, name, pat))
        seen_keys.add(key)

    candidates.sort(key=lambda item: (item[0], item[1]["file"], item[1]["start"]))
    selected: List[Dict[str, Any]] = []
    for prio, ev, token, pat in candidates[:max_targets]:
        selected.append({
            "priority": prio,
            "event": ev,
            "token": token,
            "pattern": pat,
            "refs": [],        # List[Tuple[str, int, str]]
            "total_refs": 0,
            "ref_files": set(),
        })
    return selected


def scan_blast_radius(
    repo_root: Path,
    all_events: List[Dict[str, Any]],
    max_targets: int = 12,
    max_refs_per_symbol: int = 6,
) -> Tuple[List[Dict[str, Any]], int]:
    """Scan repo source files once for external references to modified symbols.

    Returns (target_results_with_refs, matched_files_raw_chars).
    """
    targets = _select_blast_targets(all_events, max_targets=max_targets)
    if not targets:
        return [], 0

    # Fast pre-filter regex matching ANY target token before running per-target regexes
    unique_tokens = sorted({t["token"] for t in targets})
    prefilter_re = re.compile(r"\b(?:" + "|".join(re.escape(tok) for tok in unique_tokens) + r")\b")

    source_files = vibe_common.iter_source_files(repo_root, max_file_bytes=512 * 1024, max_files=4000)
    matched_file_chars = 0

    for fpath in source_files:
        rel = vibe_common.rel_posix(fpath, repo_root)
        text = vibe_common.read_text_safe(fpath, max_bytes=512 * 1024)
        if not text:
            continue
        if not prefilter_re.search(text):
            continue

        file_had_match = False
        lines = text.splitlines()
        for t in targets:
            if rel == t["event"]["file"]:
                continue
            pat = t["pattern"]
            if not pat.search(text):
                continue
            for idx, ln_text in enumerate(lines, 1):
                if pat.search(ln_text):
                    t["total_refs"] += 1
                    t["ref_files"].add(rel)
                    file_had_match = True
                    if len(t["refs"]) < max_refs_per_symbol:
                        trimmed = " ".join(ln_text.strip().split())
                        if len(trimmed) > 84:
                            trimmed = trimmed[:81] + "..."
                        t["refs"].append((rel, idx, trimmed))

        if file_had_match:
            matched_file_chars += len(text)

    hits = [t for t in targets if t["total_refs"] > 0]
    return hits, matched_file_chars


# ---------------------------------------------------------------------------
# Pre-Ship Hygiene Audit
# ---------------------------------------------------------------------------

def _is_placeholder_secret(val: str) -> bool:
    low = val.lower()
    for marker in PLACEHOLDER_TOKENS:
        if marker in low:
            return True
    # Reject strings with very low character variety (e.g. "aaaaaaaaaaaa")
    if len(set(low)) <= 3:
        return True
    return False


def _redact_secret(snippet: str, secret_val: str) -> str:
    if len(secret_val) <= 8:
        masked = secret_val[:2] + "..."
    else:
        masked = secret_val[:4] + "..." + secret_val[-4:]
    return snippet.replace(secret_val, masked)


def _is_comment_only(line: str) -> bool:
    s = line.lstrip()
    if not s:
        return True
    for pref in COMMENT_PREFIXES:
        if s.startswith(pref):
            return True
    return False


def run_pre_ship_audit(file_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Audit ONLY added diff lines (and new untracked source files)."""
    findings: List[Dict[str, Any]] = []

    for rec in file_records:
        rel_path = rec["path"]
        added_lines: List[Tuple[int, str]] = rec.get("added_lines", [])
        for ln, raw_line in added_lines:
            stripped = raw_line.strip()
            if not stripped:
                continue

            # 1. Secret patterns (checked even inside comments)
            secret_hit = False
            for cat, pat in SECRET_PATTERNS:
                m = pat.search(raw_line)
                if m:
                    val = m.group(0)
                    snip = _redact_secret(" ".join(stripped.split()), val)
                    if len(snip) > 84:
                        snip = snip[:81] + "..."
                    findings.append({
                        "severity": 0,
                        "file": rel_path,
                        "line": ln,
                        "category": cat,
                        "snippet": snip,
                    })
                    secret_hit = True
                    break

            if not secret_hit:
                hm = HARDCODED_KEY_RE.search(raw_line)
                if hm:
                    val = hm.group(1)
                    if not _is_placeholder_secret(val):
                        snip = _redact_secret(" ".join(stripped.split()), val)
                        if len(snip) > 84:
                            snip = snip[:81] + "..."
                        findings.append({
                            "severity": 0,
                            "file": rel_path,
                            "line": ln,
                            "category": "secret:hardcoded",
                            "snippet": snip,
                        })

            # 2. Debug hooks (skip comment-only lines)
            if not _is_comment_only(raw_line):
                for cat, pat in DEBUG_PATTERNS:
                    if pat.search(raw_line):
                        snip = " ".join(stripped.split())
                        if len(snip) > 84:
                            snip = snip[:81] + "..."
                        findings.append({
                            "severity": 1,
                            "file": rel_path,
                            "line": ln,
                            "category": cat,
                            "snippet": snip,
                        })
                        break

            # 3. High-severity markers
            mm = MARKER_RE.search(raw_line)
            if mm:
                snip = " ".join(stripped.split())
                if len(snip) > 84:
                    snip = snip[:81] + "..."
                findings.append({
                    "severity": 2,
                    "file": rel_path,
                    "line": ln,
                    "category": "marker:" + mm.group(1),
                    "snippet": snip,
                })

    findings.sort(key=lambda f: (f["severity"], f["file"], f["line"]))
    return findings


# ---------------------------------------------------------------------------
# Git-Free Snapshot Baseline & Semantic Diff
# ---------------------------------------------------------------------------

def _resolve_non_git_root(target: Path) -> Path:
    """Resolve target directory/file to a safe project root when git is unavailable."""
    start = target if target.is_dir() else target.parent
    cand = vibe_common.find_repo_root(start)
    if cand == start:
        return start
    if (cand / ".git").exists():
        return cand
    if target.is_dir():
        return start
    try:
        if cand == Path.home().resolve() or cand == cand.parent:
            return start
    except Exception:
        pass
    if (cand / ".vibe").exists():
        return cand
    return start


def _collect_snapshot_files(root: Path) -> Dict[str, str]:
    """Collect {rel_posix: text} for non-ignored, non-secret text source files."""
    root = root.resolve()
    files = vibe_common.iter_source_files(
        root,
        max_file_bytes=SNAPSHOT_MAX_BYTES,
        max_files=SNAPSHOT_MAX_FILES,
    )
    snapshot: Dict[str, str] = {}
    for fpath in files:
        if vibe_common.is_secret_file(fpath):
            continue
        rel = vibe_common.rel_posix(fpath, root)
        if _is_ignored_relpath(rel):
            continue
        text = vibe_common.read_text_safe(fpath, max_bytes=SNAPSHOT_MAX_BYTES)
        if text is None:
            continue
        snapshot[rel] = text
    return snapshot


def save_snapshot_baseline(root: Path) -> int:
    """Save/refresh <root>/.vibe/snapshot_baseline.json storing {rel_posix: text}."""
    root = root.resolve()
    snapshot = _collect_snapshot_files(root)
    vibe_dir = vibe_common.ensure_vibe_dir(root)
    snap_path = vibe_dir / SNAPSHOT_FILENAME
    snap_path.write_text(
        json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return len(snapshot)


def _load_snapshot_baseline(root: Path) -> Optional[Dict[str, str]]:
    """Load <root>/.vibe/snapshot_baseline.json if present and valid."""
    snap_path = root.resolve() / ".vibe" / SNAPSHOT_FILENAME
    if not snap_path.is_file():
        return None
    try:
        raw = json.loads(snap_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if "files" in raw and isinstance(raw["files"], dict) and all(
        not isinstance(v, str) or k in ("root",) for k, v in raw.items() if k != "files"
    ):
        raw = raw["files"]
    out: Dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str):
            out[k.replace("\\", "/")] = v
    return out


def run_gitfree_diff(
    root: Path,
    scope_path: Optional[Path] = None,
    run_blast: bool = True,
    run_audit: bool = True,
    max_hunk_lines: int = 12,
    auto_init_baseline: bool = True,
) -> Dict[str, Any]:
    """Compare current source files against .vibe/snapshot_baseline.json using AST diff, blast-radius, and audit."""
    root = root.resolve()
    baseline = _load_snapshot_baseline(root)
    if baseline is None:
        count = save_snapshot_baseline(root) if auto_init_baseline else 0
        return {
            "baseline_created": bool(auto_init_baseline),
            "baseline_file_count": count,
            "file_records": [],
            "skipped_files": [],
            "events": [],
            "blast_hits": [],
            "audit_findings": [],
            "raw_chars": 0,
            "blast_raw_chars": 0,
            "mode_label": "source: git-free snapshot",
        }

    current = _collect_snapshot_files(root)

    rel_scope: Optional[str] = None
    if scope_path is not None:
        sp = scope_path.resolve()
        if sp != root:
            cand_scope = vibe_common.rel_posix(sp, root)
            if cand_scope and cand_scope != "." and not cand_scope.startswith(".."):
                rel_scope = cand_scope

    all_paths = sorted(set(baseline.keys()) | set(current.keys()))
    file_records: List[Dict[str, Any]] = []
    skipped_files: List[str] = []
    raw_chars = 0

    for rel in all_paths:
        if rel_scope is not None:
            if rel != rel_scope and not rel.startswith(rel_scope + "/"):
                continue
        if _is_ignored_relpath(rel):
            skipped_files.append(rel)
            continue

        in_old = rel in baseline
        in_new = rel in current

        if in_old and in_new:
            old_text = baseline[rel]
            new_text = current[rel]
            if old_text == new_text:
                continue
            diff_lines = list(
                difflib.unified_diff(
                    old_text.splitlines(),
                    new_text.splitlines(),
                    fromfile="a/" + rel,
                    tofile="b/" + rel,
                    lineterm="",
                    n=0,
                )
            )
            if not diff_lines:
                continue
            diff_chunk = "diff --git a/{0} b/{0}\n".format(rel) + "\n".join(diff_lines) + "\n"
            parsed = parse_unified_diff(diff_chunk)
            for rec in parsed:
                if rec["added_count"] == 0 and rec["deleted_count"] == 0:
                    continue
                rec["_old_text"] = old_text
                rec["_new_text"] = new_text
                file_records.append(rec)
                raw_chars += len(diff_chunk)

        elif in_new and not in_old:
            new_text = current[rel]
            ulines = new_text.splitlines()
            raw_chars += len(new_text)
            file_records.append({
                "path": rel,
                "old_path": rel,
                "status": "A",
                "binary": False,
                "added_count": len(ulines),
                "deleted_count": 0,
                "added_lines": [(i + 1, ln) for i, ln in enumerate(ulines)],
                "deleted_lines": [],
                "delete_anchors": [],
                "changed_new_lines": set(range(1, len(ulines) + 1)),
                "changed_old_lines": set(),
                "hunk_snippets": [
                    "+{}: {}".format(i + 1, ln.strip()[:90])
                    for i, ln in enumerate(ulines[: max_hunk_lines + 1])
                    if ln.strip()
                ],
                "_old_text": None,
                "_new_text": new_text,
            })

        elif in_old and not in_new:
            old_text = baseline[rel]
            olines = old_text.splitlines()
            raw_chars += len(old_text)
            file_records.append({
                "path": rel,
                "old_path": rel,
                "status": "D",
                "binary": False,
                "added_count": 0,
                "deleted_count": len(olines),
                "added_lines": [],
                "deleted_lines": [(i + 1, ln) for i, ln in enumerate(olines)],
                "delete_anchors": [1],
                "changed_new_lines": set(),
                "changed_old_lines": set(range(1, len(olines) + 1)),
                "hunk_snippets": [
                    "-{}: {}".format(i + 1, ln.strip()[:90])
                    for i, ln in enumerate(olines[: max_hunk_lines + 1])
                    if ln.strip()
                ],
                "_old_text": old_text,
                "_new_text": None,
            })

    all_events: List[Dict[str, Any]] = []
    for rec in file_records:
        evs, _ = analyze_file_symbols(
            root,
            rec,
            mode="snapshot",
            base_ref=None,
            old_text_override=rec.get("_old_text"),
            new_text_override=rec.get("_new_text"),
        )
        rec["events"] = evs
        all_events.extend(evs)

    blast_hits: List[Dict[str, Any]] = []
    blast_raw_chars = 0
    if run_blast and all_events:
        blast_hits, blast_raw_chars = scan_blast_radius(root, all_events)

    audit_findings: List[Dict[str, Any]] = []
    if run_audit and file_records:
        audit_findings = run_pre_ship_audit(file_records)

    return {
        "baseline_created": False,
        "baseline_file_count": len(baseline),
        "file_records": file_records,
        "skipped_files": skipped_files,
        "events": all_events,
        "blast_hits": blast_hits,
        "audit_findings": audit_findings,
        "raw_chars": raw_chars,
        "blast_raw_chars": blast_raw_chars,
        "mode_label": "source: git-free snapshot",
    }


# ---------------------------------------------------------------------------
# Rendering & Budget Enforcement
# ---------------------------------------------------------------------------

def _render_output(
    repo_name: str,
    mode_label: str,
    file_records: List[Dict[str, Any]],
    skipped_files: List[str],
    blast_hits: List[Dict[str, Any]],
    audit_findings: List[Dict[str, Any]],
    run_blast: bool,
    run_audit: bool,
    max_hunk_lines: int,
    max_syms_per_file: int,
    max_blast_refs: int,
    only_high_risk_blast: bool,
    max_audit_items: int,
) -> str:
    total_add = sum(r["added_count"] for r in file_records)
    total_del = sum(r["deleted_count"] for r in file_records)
    if mode_label == "source: git-free snapshot":
        header_line = "# DIFF: {} (source: git-free snapshot) ({} file(s) | +{}/-{})".format(
            repo_name, len(file_records), total_add, total_del
        )
    else:
        header_line = "# DIFF: {} ({} | {} file(s) | +{}/-{})".format(
            repo_name, mode_label, len(file_records), total_add, total_del
        )
    lines: List[str] = [header_line]

    if skipped_files:
        preview = ", ".join(skipped_files[:3])
        if len(skipped_files) > 3:
            preview += ", +{} more".format(len(skipped_files) - 3)
        lines.append(
            "Skipped {} lockfile/generated/binary diff(s) ({})".format(
                len(skipped_files), preview
            )
        )

    # Section 1: Semantic Changes
    lines.append("## Semantic Changes")
    for rec in file_records:
        tag_extra = ""
        if rec["status"] == "A":
            tag_extra = " [new]"
        elif rec["status"] == "U":
            tag_extra = " [untracked]"
        elif rec["status"] == "D":
            tag_extra = " [deleted]"
        elif rec["status"] == "R":
            tag_extra = " [renamed from {}]".format(rec["old_path"])

        lines.append("{} (+{}/-{}){}".format(
            rec["path"], rec["added_count"], rec["deleted_count"], tag_extra
        ))

        events: List[Dict[str, Any]] = rec.get("events", [])
        if events:
            # Sort high-signal events first while keeping line order within priority
            ordered = sorted(
                events,
                key=lambda e: (
                    0 if e["tag"] in ("SIG CHANGED", "deleted") else (1 if e["tag"] == "added" else 2),
                    e["start"],
                ),
            )
            shown = ordered[:max_syms_per_file]
            shown.sort(key=lambda e: e["start"])
            for ev in shown:
                lines.append("  {} {} [L{}-{}] [{}]".format(
                    ev["op"], ev["qualname"], ev["start"], ev["end"], ev["tag"]
                ))
            omitted = len(events) - len(shown)
            if omitted > 0:
                lines.append("  ... +{} more symbol(s)".format(omitted))
            top_lines = rec.get("top_level_lines")
            if top_lines:
                lines.append("  ~ <top-level> [L{}-{}] ({} line(s))".format(
                    top_lines[0], top_lines[-1], len(top_lines)
                ))
        else:
            unc = rec.get("uncovered_range")
            if unc:
                lines.append("  ~ <top-level> [L{}-{}]".format(unc[0], unc[1]))
            hunks = rec.get("hunk_snippets", [])
            if max_hunk_lines > 0 and hunks:
                for hs in hunks[:max_hunk_lines]:
                    lines.append("    " + hs)
                if len(hunks) > max_hunk_lines:
                    lines.append("    ... +{} more diff line(s)".format(len(hunks) - max_hunk_lines))

    # Section 2: Blast Radius
    if run_blast:
        filtered_hits = [
            h for h in blast_hits
            if (not only_high_risk_blast) or h["priority"] == 0
        ]
        if not filtered_hits:
            lines.append("## Blast Radius: 0 external callers matched")
        else:
            lines.append("## Blast Radius ({} symbol(s) referenced)".format(len(filtered_hits)))
            for h in filtered_hits:
                ev = h["event"]
                lines.append("  {} [{}] ({} ref(s) in {} file(s)):".format(
                    ev["qualname"], ev["tag"], h["total_refs"], len(h["ref_files"])
                ))
                shown_refs = h["refs"][:max_blast_refs]
                for rfile, rln, rtxt in shown_refs:
                    lines.append("    {}:{} | {}".format(rfile, rln, rtxt))
                rem = h["total_refs"] - len(shown_refs)
                if rem > 0:
                    lines.append("    ... +{} more ref(s)".format(rem))

    # Section 3: Pre-Ship Audit
    if run_audit:
        if not audit_findings:
            lines.append("## Pre-Ship Audit: CLEAN")
        else:
            lines.append("## Pre-Ship Audit ({} finding(s))".format(len(audit_findings)))
            for f in audit_findings[:max_audit_items]:
                lines.append("  {}:{} [{}] {}".format(
                    f["file"], f["line"], f["category"], f["snippet"]
                ))
            rem = len(audit_findings) - max_audit_items
            if rem > 0:
                lines.append("  ... +{} more finding(s)".format(rem))

    return "\n".join(lines)


def fit_to_budget(
    budget: int,
    repo_name: str,
    mode_label: str,
    file_records: List[Dict[str, Any]],
    skipped_files: List[str],
    blast_hits: List[Dict[str, Any]],
    audit_findings: List[Dict[str, Any]],
    run_blast: bool,
    run_audit: bool,
    max_hunk_lines: int,
) -> str:
    """Progressively compress sections until output fits cleanly inside `budget` tokens."""
    tiers: List[Tuple[int, int, int, bool, int]] = [
        (max_hunk_lines, 14, 6, False, 20),
        (min(max_hunk_lines, 4), 10, 4, False, 15),
        (min(max_hunk_lines, 2), 6, 3, True, 12),
        (0, 4, 2, True, 10),
    ]
    out = ""
    for h_lim, s_lim, b_lim, hi_only, a_lim in tiers:
        out = _render_output(
            repo_name=repo_name,
            mode_label=mode_label,
            file_records=file_records,
            skipped_files=skipped_files,
            blast_hits=blast_hits,
            audit_findings=audit_findings,
            run_blast=run_blast,
            run_audit=run_audit,
            max_hunk_lines=h_lim,
            max_syms_per_file=s_lim,
            max_blast_refs=b_lim,
            only_high_risk_blast=hi_only,
            max_audit_items=a_lim,
        )
        if vibe_common.estimate_tokens(out) <= budget:
            return out

    # Final hard character cap if still above budget
    max_chars = max(200, int(budget * 3.7) - 48)
    if len(out) > max_chars:
        out = out[:max_chars].rstrip() + "\n... [truncated to ~{} tok budget]".format(budget)
    return out


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_diff.py",
        description="Semantic symbol diff, cross-repo blast-radius scanner, and pre-ship hygiene audit.",
    )
    p.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Repository or subpath to inspect (default: .)",
    )
    p.add_argument(
        "--staged",
        action="store_true",
        help="Inspect staged (--cached) changes instead of working tree.",
    )
    p.add_argument(
        "--base",
        type=str,
        default=None,
        metavar="REF",
        help="Compare against base git ref (uses <REF>...HEAD).",
    )
    p.add_argument(
        "--snapshot",
        action="store_true",
        help="Save or refresh git-free snapshot baseline in .vibe/snapshot_baseline.json.",
    )
    p.add_argument(
        "--no-blast",
        action="store_true",
        help="Skip cross-repo blast-radius caller scan.",
    )
    p.add_argument(
        "--no-audit",
        action="store_true",
        help="Skip pre-ship secrets/debug/marker hygiene audit.",
    )
    p.add_argument(
        "--max-hunk-lines",
        type=int,
        default=12,
        help="Max fallback hunk lines for non-symbol diffs (default: 12).",
    )
    p.add_argument(
        "--budget",
        type=int,
        default=1400,
        help="Target maximum output token budget (default: 1400).",
    )
    p.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip recording token-savings telemetry to .vibe/telemetry.jsonl.",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.budget < 100:
        sys.stderr.write("error: --budget must be >= 100\n")
        return 2
    if args.max_hunk_lines < 0:
        sys.stderr.write("error: --max-hunk-lines must be >= 0\n")
        return 2

    target = Path(args.path).expanduser().resolve()
    if not target.exists():
        sys.stderr.write("error: path does not exist: {}\n".format(args.path))
        return 2

    git_available = shutil.which("git") is not None
    git_root = _find_git_root(target) if git_available else None

    if args.snapshot:
        snap_root = git_root if git_root is not None else _resolve_non_git_root(target)
        repo_name = snap_root.name or str(snap_root)
        count = save_snapshot_baseline(snap_root)
        sys.stdout.write(
            "# VIBE DIFF: {} [git-free baseline saved: {} files — future runs will report symbol diffs & blast-radius]\n".format(
                repo_name, count
            )
        )
        return 0

    if git_root is None:
        if args.staged or args.base:
            sys.stderr.write("error: --staged/--base require a git repository with git installed.\n")
            return 2
        snap_root = _resolve_non_git_root(target)
        repo_name = snap_root.name or str(snap_root)
        res = run_gitfree_diff(
            snap_root,
            scope_path=target,
            run_blast=not args.no_blast,
            run_audit=not args.no_audit,
            max_hunk_lines=args.max_hunk_lines,
            auto_init_baseline=True,
        )
        if res["baseline_created"]:
            sys.stdout.write(
                "# VIBE DIFF: {} [git-free baseline saved: {} files — future runs will report symbol diffs & blast-radius]\n".format(
                    repo_name, res["baseline_file_count"]
                )
            )
            return 0

        kept_files = res["file_records"]
        skipped_files = res["skipped_files"]
        if not kept_files:
            sys.stdout.write(
                "# DIFF: {} (source: git-free snapshot) (0 file(s) | +0/-0)\n"
                "Clean (source: git-free snapshot has no changes).\n".format(repo_name)
            )
            return 0

        blast_hits = res["blast_hits"]
        audit_findings = res["audit_findings"]
        output = fit_to_budget(
            budget=args.budget,
            repo_name=repo_name,
            mode_label=res["mode_label"],
            file_records=kept_files,
            skipped_files=skipped_files,
            blast_hits=blast_hits,
            audit_findings=audit_findings,
            run_blast=not args.no_blast,
            run_audit=not args.no_audit,
            max_hunk_lines=args.max_hunk_lines,
        )
        total_raw_chars = max(res["raw_chars"] + res["blast_raw_chars"], len(output))
        stats = vibe_common.record_telemetry(
            tool="vibe_diff",
            raw_chars=total_raw_chars,
            out_chars=len(output),
            root=snap_root,
            detail="git-free snapshot",
            persist=not args.no_telemetry,
        )
        extra = "{} file(s)".format(len(kept_files))
        if not args.no_audit and audit_findings:
            extra += " | {} audit".format(len(audit_findings))
        footer = vibe_common.format_savings_footer(stats, extra=extra)
        sys.stdout.write(output + "\n" + footer + "\n")
        return 0

    repo_root = git_root

    # Scope git commands if user pointed to a subpath inside the repo
    scope_args: List[str] = []
    if target != repo_root:
        rel_scope = vibe_common.rel_posix(target, repo_root)
        if rel_scope and rel_scope != ".":
            scope_args = ["--", rel_scope]

    # Select diff mode
    if args.base:
        mode = "base"
        mode_label = "{}...HEAD".format(args.base)
        rc, diff_text, err = _run_git(
            ["diff", "--unified=0", "--no-color", "--no-ext-diff", "{}...HEAD".format(args.base)] + scope_args,
            cwd=repo_root,
        )
        if rc != 0:
            # Fallback to two-dot diff when merge-base is unavailable
            rc2, diff_text2, err2 = _run_git(
                ["diff", "--unified=0", "--no-color", "--no-ext-diff", args.base, "HEAD"] + scope_args,
                cwd=repo_root,
            )
            if rc2 != 0:
                sys.stderr.write("error: git diff against '{}' failed: {}\n".format(args.base, (err2 or err).strip()))
                return 1
            diff_text = diff_text2
            mode_label = "{}..HEAD".format(args.base)
    elif args.staged:
        mode = "staged"
        mode_label = "staged"
        rc, diff_text, err = _run_git(
            ["diff", "--unified=0", "--no-color", "--no-ext-diff", "--staged"] + scope_args,
            cwd=repo_root,
        )
        if rc != 0:
            sys.stderr.write("error: git diff --staged failed: {}\n".format(err.strip()))
            return 1
    else:
        mode = "working"
        mode_label = "working tree"
        rc, diff_text, err = _run_git(
            ["diff", "--unified=0", "--no-color", "--no-ext-diff"] + scope_args,
            cwd=repo_root,
        )
        if rc != 0:
            sys.stderr.write("error: git diff failed: {}\n".format(err.strip()))
            return 1

    untracked_paths: List[str] = []
    staged_hint_count = 0
    if mode == "working":
        s_rc, status_text, _ = _run_git(
            ["status", "--porcelain", "--untracked-files=all"] + scope_args,
            cwd=repo_root,
        )
        if s_rc == 0:
            untracked_paths, staged_hint_count = parse_porcelain_status(status_text)

    parsed_files = parse_unified_diff(diff_text)
    raw_chars = len(diff_text)

    # Filter ignored/lockfile/binary diffs and collect untracked source files
    kept_files: List[Dict[str, Any]] = []
    skipped_files: List[str] = []

    for rec in parsed_files:
        if rec["binary"] or _is_ignored_relpath(rec["path"]):
            skipped_files.append(rec["path"])
            continue
        kept_files.append(rec)

    seen_paths = {r["path"] for r in kept_files}
    for upath in untracked_paths:
        if upath in seen_paths:
            continue
        if _is_ignored_relpath(upath):
            skipped_files.append(upath)
            continue
        full_u = repo_root / upath
        if not full_u.is_file():
            continue
        utext = vibe_common.read_text_safe(full_u, max_bytes=512 * 1024)
        if utext is None:
            skipped_files.append(upath)
            continue
        ulines = utext.splitlines()
        raw_chars += len(utext)
        kept_files.append({
            "path": upath,
            "old_path": upath,
            "status": "U",
            "binary": False,
            "added_count": len(ulines),
            "deleted_count": 0,
            "added_lines": [(i + 1, ln) for i, ln in enumerate(ulines)],
            "deleted_lines": [],
            "delete_anchors": [],
            "changed_new_lines": set(range(1, len(ulines) + 1)),
            "changed_old_lines": set(),
            "hunk_snippets": [
                "+{}: {}".format(i + 1, ln.strip()[:90])
                for i, ln in enumerate(ulines[: args.max_hunk_lines + 1])
                if ln.strip()
            ],
        })

    if not kept_files:
        if skipped_files:
            sys.stdout.write(
                "# DIFF: {} ({} | 0 source files | skipped {} generated/binary)\n".format(
                    repo_root.name, mode_label, len(skipped_files)
                )
            )
            return 0
        if mode == "working" and staged_hint_count > 0:
            sys.stdout.write(
                "Working tree clean ({} staged file(s) — run with --staged).\n".format(
                    staged_hint_count
                )
            )
        else:
            sys.stdout.write("Clean ({} has no changes).\n".format(mode_label))
        return 0

    # Map changed lines -> AST/symbol events
    all_events: List[Dict[str, Any]] = []
    for rec in kept_files:
        evs, _ = analyze_file_symbols(repo_root, rec, mode=mode, base_ref=args.base)
        rec["events"] = evs
        all_events.extend(evs)

    # Blast-radius scan
    blast_hits: List[Dict[str, Any]] = []
    blast_raw_chars = 0
    if not args.no_blast:
        blast_hits, blast_raw_chars = scan_blast_radius(repo_root, all_events)

    # Pre-ship hygiene audit
    audit_findings: List[Dict[str, Any]] = []
    if not args.no_audit:
        audit_findings = run_pre_ship_audit(kept_files)

    output = fit_to_budget(
        budget=args.budget,
        repo_name=repo_root.name or str(repo_root),
        mode_label=mode_label,
        file_records=kept_files,
        skipped_files=skipped_files,
        blast_hits=blast_hits,
        audit_findings=audit_findings,
        run_blast=not args.no_blast,
        run_audit=not args.no_audit,
        max_hunk_lines=args.max_hunk_lines,
    )

    total_raw_chars = max(raw_chars + blast_raw_chars, len(output))
    stats = vibe_common.record_telemetry(
        tool="vibe_diff",
        raw_chars=total_raw_chars,
        out_chars=len(output),
        root=repo_root,
        detail=mode_label,
        persist=not args.no_telemetry,
    )
    extra = "{} file(s)".format(len(kept_files))
    if not args.no_audit and audit_findings:
        extra += " | {} audit".format(len(audit_findings))
    footer = vibe_common.format_savings_footer(stats, extra=extra)
    sys.stdout.write(output + "\n" + footer + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
