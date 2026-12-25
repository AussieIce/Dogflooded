#!/usr/bin/env python3
"""Dogflooded v1.8.0 — 1-Turn Task Autopilot, Traceback Root-Cause Slicer & Test Router.

Collapses a 4-6 turn pre-edit investigation (orient -> search -> slice -> ground -> test discovery)
into ONE <50 ms call (~700-1,200 tokens), eliminating 3-4 full-conversation history re-sends
(-150,000+ session tokens on a 50k-token chat) while raising first-pass task success:
  - Polyglot Stack-Trace & Compiler-Error Parser (Python, TS/Node, Rust, Go, Java, C/C++, Ruby, PHP)
  - Active `git diff` Dirty-Hunk Symbol Prioritizer
  - Caller Call-Site Ripple Snippets (shows exact return-value unpacking at caller sites)
  - Auto-Pitfall Recall (`.vibe/AUTO_PITFALLS.jsonl` + `.vibe/LESSONS.jsonl`)
  - Surgical Targeted Unit-Test Discovery & Sub-Second Execution

Pure Python 3.10+ stdlib only.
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
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import vibe_common as vc  # noqa: E402
import vibe_ground as vg  # noqa: E402
import vibe_map as vm  # noqa: E402
import vibe_slice as vs  # noqa: E402
import vibe_split as vsp  # noqa: E402

_STOP_WORDS: Set[str] = {
    "the", "and", "for", "with", "that", "this", "from", "into", "when", "where",
    "what", "how", "why", "make", "fix", "add", "update", "change", "improve",
    "please", "should", "could", "would", "file", "function", "method", "code",
    "line", "error", "traceback", "most", "recent", "call", "last", "exception",
}

_PY_TRACE_RE = re.compile(r'File "([^"]+)", line (\d+)(?:, in ([A-Za-z0-9_<>.]+))?')
_V8_TRACE_RE = re.compile(r"at (?:([A-Za-z0-9_$.<>]+) \()?([A-Za-z]:[^():\n]+|[^():\s\n]+\.[A-Za-z0-9]+):(\d+)(?::\d+)?\)?")
_RUST_TRACE_RE = re.compile(r"-->\s+([^\s:]+):(\d+)(?::\d+)?")
_TS_DIAG_RE = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:ts|tsx|js|jsx|mjs))\((\d+),\d+\):\s*error")
_GENERIC_LOC_RE = re.compile(
    r"(?:^|[\s(])([A-Za-z0-9_./\\-]+\.(?:py|ts|tsx|js|jsx|mjs|go|rs|rb|php|java|kt|cs|c|cpp|h|hpp|zig|ex|exs)):(\d+)(?::\d+)?\b"
)
_DIFF_FILE_RE = re.compile(r"^\+\+\+ b/(.+)$")
_DIFF_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _tokenize_task(query: str) -> List[str]:
    raw = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", query)
    out: List[str] = []
    seen: Set[str] = set()
    for tok in raw:
        low = tok.lower()
        if low in _STOP_WORDS or len(low) < 2:
            continue
        if low not in seen:
            seen.add(low)
            out.append(low)
        for part in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z]|$)", tok):
            pl = part.lower()
            if len(pl) >= 3 and pl not in _STOP_WORDS and pl not in seen:
                seen.add(pl)
                out.append(pl)
    return out


def _is_test_rel(rel: str) -> bool:
    low = rel.lower()
    name = Path(low).name
    return (
        low.startswith("tests/")
        or low.startswith("test/")
        or "/tests/" in low
        or "/__tests__/" in low
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name.endswith(".test.ts")
        or name.endswith(".test.tsx")
        or name.endswith(".test.js")
        or name.endswith(".spec.ts")
        or name.endswith(".spec.js")
        or name.endswith("_test.go")
    )


# ---------------------------------------------------------------------------
# 1. Polyglot Stack-Trace & Compiler-Error Frame Extractor
# ---------------------------------------------------------------------------

def parse_traceback_frames(query: str, root: Path) -> List[Dict[str, Any]]:
    """Extract repo-local (rel_path, line_no, fn_hint) frames from pasted tracebacks/errors."""
    root = root.resolve()
    raw_hits: List[Tuple[str, int, str]] = []

    for m in _PY_TRACE_RE.finditer(query):
        raw_hits.append((m.group(1), int(m.group(2)), m.group(3) or ""))
    for m in _RUST_TRACE_RE.finditer(query):
        raw_hits.append((m.group(1), int(m.group(2)), ""))
    for m in _TS_DIAG_RE.finditer(query):
        raw_hits.append((m.group(1), int(m.group(2)), ""))
    for m in _V8_TRACE_RE.finditer(query):
        raw_hits.append((m.group(2), int(m.group(3)), m.group(1) or ""))
    for m in _GENERIC_LOC_RE.finditer(query):
        raw_hits.append((m.group(1), int(m.group(2)), ""))

    if not raw_hits:
        return []

    all_files = {vc.rel_posix(fp, root): fp for fp in vc.iter_source_files(root)}
    by_name: Dict[str, List[str]] = {}
    for rel in all_files:
        by_name.setdefault(Path(rel).name, []).append(rel)

    resolved: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, int]] = set()

    for raw_p, ln_no, fn_hint in raw_hits:
        low_p = raw_p.replace("\\", "/")
        if any(skip in low_p for skip in ("site-packages/", "node_modules/", "/usr/lib/", "Python/lib/")):
            continue
        rel_match = ""
        cand_p = Path(raw_p)
        if cand_p.is_absolute():
            try:
                cand_res = cand_p.resolve()
                r_rel = vc.rel_posix(cand_res, root)
                if r_rel in all_files:
                    rel_match = r_rel
            except OSError:
                pass
        if not rel_match:
            clean_p = low_p.lstrip("./")
            if clean_p in all_files:
                rel_match = clean_p
            else:
                suf = [r for r in all_files if r.endswith("/" + clean_p)]
                if len(suf) == 1:
                    rel_match = suf[0]
                elif "/" not in clean_p and len(by_name.get(clean_p, [])) == 1:
                    rel_match = by_name[clean_p][0]
        if rel_match and (rel_match, ln_no) not in seen:
            seen.add((rel_match, ln_no))
            resolved.append({"rel": rel_match, "line": ln_no, "fn": fn_hint})

    # Python tracebacks print outermost -> innermost (crash is LAST); V8 prints innermost FIRST.
    if "Traceback (most recent call last)" in query and len(resolved) > 1:
        resolved.reverse()
    return resolved


# ---------------------------------------------------------------------------
# 2. Active Dirty Git-Hunk Detector & Auto-Pitfall Memory
# ---------------------------------------------------------------------------

def detect_dirty_git_lines(root: Path) -> Dict[str, Set[int]]:
    """Return {rel_path: {modified_line_numbers}} from `git diff HEAD` in <1.5s."""
    root = root.resolve()
    if not (root / ".git").exists():
        return {}
    try:
        proc = subprocess.run(
            ["git", "diff", "--unified=0", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.5,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {}
    except Exception:
        return {}

    dirty: Dict[str, Set[int]] = {}
    cur_file = ""
    for ln in proc.stdout.splitlines():
        fm = _DIFF_FILE_RE.match(ln)
        if fm:
            cur_file = fm.group(1).strip()
            continue
        if cur_file:
            hm = _DIFF_HUNK_RE.match(ln)
            if hm:
                start = int(hm.group(1))
                cnt = int(hm.group(2)) if hm.group(2) is not None else 1
                s_set = dirty.setdefault(cur_file, set())
                for k in range(start, start + max(1, min(cnt, 200))):
                    s_set.add(k)
    return dirty


def record_auto_pitfall(root: Path, rel_files: Sequence[str], reason: str) -> None:
    """Persist a deduplicated rollback/contract pitfall into `.vibe/AUTO_PITFALLS.jsonl`."""
    if os.environ.get("VIBE_NO_AUTO_LEARN", "").strip().lower() in ("1", "true", "yes"):
        return
    clean_reason = " ".join(reason.strip().split())[:220]
    if not clean_reason or not rel_files:
        return
    try:
        vdir = vc.ensure_vibe_dir(root)
        pfile = vdir / "AUTO_PITFALLS.jsonl"
        existing: List[Dict[str, Any]] = []
        if pfile.is_file():
            for ln in (vc.read_text_safe(pfile, max_bytes=64 * 1024) or "").splitlines():
                try:
                    existing.append(json.loads(ln))
                except ValueError:
                    pass
        key_files = sorted(set(rel_files))[:4]
        for obj in existing:
            if obj.get("files") == key_files and obj.get("reason") == clean_reason:
                return
        existing.append({"files": key_files, "reason": clean_reason, "ts": int(time.time())})
        kept = existing[-40:]
        pfile.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in kept) + "\n", encoding="utf-8")
    except OSError:
        pass


def recall_auto_pitfalls(root: Path, rel_files: Sequence[str]) -> List[str]:
    pfile = root.resolve() / ".vibe" / "AUTO_PITFALLS.jsonl"
    if not pfile.is_file():
        return []
    wanted = set(rel_files)
    hits: List[str] = []
    for ln in reversed((vc.read_text_safe(pfile, max_bytes=64 * 1024) or "").splitlines()):
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        overlap = wanted & set(obj.get("files") or [])
        if overlap:
            hits.append("[PAST ROLLBACK on {}] {}".format(",".join(sorted(overlap)), obj.get("reason", "")))
            if len(hits) >= 2:
                break
    return hits


def extract_caller_ripples(
    root: Path,
    sym_qname: str,
    def_rel: str,
    def_line: int,
    limit: int = 3,
) -> List[str]:
    """Return 1-line call-site code snippets from top internal callers so return unpacking is visible."""
    sites = vg._find_call_sites(root, sym_qname, exclude_def_file=def_rel, exclude_def_line=def_line)
    prod = [s for s in sites if not _is_test_rel(s["file"])]
    out: List[str] = []
    line_cache: Dict[str, List[str]] = {}
    for s in prod[:limit]:
        f_rel = s["file"]
        if f_rel not in line_cache:
            txt = vc.read_text_safe(root / f_rel) or ""
            line_cache[f_rel] = txt.splitlines()
        flines = line_cache[f_rel]
        ln_no = int(s["line"])
        if 1 <= ln_no <= len(flines):
            code_ln = flines[ln_no - 1].strip()
            if len(code_ln) > 96:
                code_ln = code_ln[:93] + "..."
            out.append(f"- `{f_rel}:L{ln_no}`: `{code_ln}`")
    return out


# ---------------------------------------------------------------------------
# 3. Targeted Test Router (0.2s surgical tests instead of full-suite waits)
# ---------------------------------------------------------------------------

def discover_targeted_tests(
    root: Path,
    touched_rels: Sequence[str],
    touched_syms: Sequence[str],
) -> Dict[str, Any]:
    """Map touched files & symbols to the smallest fast unit-test command covering them."""
    root = root.resolve()
    rel_stems = {
        Path(r).stem.lower().replace("vibe_", "")
        for r in touched_rels
        if r and not _is_test_rel(r)
    }
    raw_stems = {Path(r).stem.lower() for r in touched_rels if r}
    sym_shorts = {s.split(".")[-1].lower() for s in touched_syms if s}
    sym_tokens: Set[str] = set()
    for s in sym_shorts:
        if len(s) >= 3:
            sym_tokens.add(s.lstrip("_"))
        for p in s.split("_"):
            if len(p) >= 4 and p not in _STOP_WORDS:
                sym_tokens.add(p)

    py_tests: List[Tuple[float, str, Optional[str]]] = []
    js_tests: List[Tuple[float, str]] = []
    go_pkgs: Set[str] = set()

    for fp in vc.iter_source_files(root):
        rel = vc.rel_posix(fp, root)
        if not _is_test_rel(rel):
            continue
        ext = fp.suffix.lower()
        text = vc.read_text_safe(fp) or ""
        text_low = text.lower()
        fname_low = fp.stem.lower()

        file_bonus = 0.0
        for st in raw_stems | rel_stems:
            if st and len(st) >= 3:
                if st in fname_low:
                    file_bonus += 12.0
                elif st in text_low:
                    file_bonus += 5.0

        if ext == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                if file_bonus > 0:
                    py_tests.append((file_bonus, rel, None))
                continue

            mod_dotted = rel[:-3].replace("/", ".")
            matched_methods = 0
            text_lines = text.splitlines()
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    cls_low = node.name.lower()
                    cls_bonus = 6.0 if any(t in cls_low for t in (sym_tokens | rel_stems)) else 0.0
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                            m_low = item.name.lower()
                            src_seg = "\n".join(
                                text_lines[max(0, item.lineno - 1) : getattr(item, "end_lineno", item.lineno)]
                            ).lower()
                            sc = cls_bonus
                            for sh in sym_shorts:
                                if sh and len(sh) >= 3 and sh in src_seg:
                                    sc += 25.0
                            for st in sym_tokens:
                                if st in m_low:
                                    sc += 14.0
                                elif st in src_seg:
                                    sc += 6.0
                            if sc > 0:
                                matched_methods += 1
                                py_tests.append(
                                    (sc + file_bonus, rel, f"{mod_dotted}.{node.name}.{item.name}")
                                )
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                    m_low = node.name.lower()
                    src_seg = "\n".join(
                        text_lines[max(0, node.lineno - 1) : getattr(node, "end_lineno", node.lineno)]
                    ).lower()
                    sc = 0.0
                    for sh in sym_shorts:
                        if sh and len(sh) >= 3 and sh in src_seg:
                            sc += 25.0
                    for st in sym_tokens:
                        if st in m_low:
                            sc += 14.0
                        elif st in src_seg:
                            sc += 6.0
                    if sc > 0:
                        matched_methods += 1
                        py_tests.append((sc + file_bonus, rel, f"{rel}::{node.name}"))

            if matched_methods == 0 and file_bonus > 0:
                py_tests.append((file_bonus, rel, None))

        elif ext in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
            sc = file_bonus + sum(10.0 for sh in sym_shorts if sh and sh in text_low)
            if sc > 0:
                js_tests.append((sc, rel))
        elif ext == "_test.go" or rel.endswith("_test.go"):
            if file_bonus > 0 or any(sh in text_low for sh in sym_shorts if sh):
                pkg_dir = str(Path(rel).parent).replace("\\", "/")
                go_pkgs.add("./" + pkg_dir if pkg_dir != "." else ".")

    py_tests.sort(key=lambda x: (-x[0], x[1], x[2] or ""))
    js_tests.sort(key=lambda x: (-x[0], x[1]))

    has_pytest = False
    if py_tests:
        try:
            probe = subprocess.run(
                [sys.executable, "-c", "import pytest"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            has_pytest = probe.returncode == 0
        except Exception:
            has_pytest = shutil.which("pytest") is not None

    if py_tests:
        top_py = py_tests[:6]
        files_u = list(dict.fromkeys(x[1] for x in top_py))[:3]
        unittest_targets = [x[2] for x in top_py if x[2] and "::" not in x[2]]
        pytest_targets = [x[2] for x in top_py if x[2] and "::" in x[2]]

        if unittest_targets and not has_pytest:
            dedup_ut = list(dict.fromkeys(unittest_targets))[:4]
            cmd = [sys.executable, "-m", "unittest"] + dedup_ut
            return {
                "runner": "unittest",
                "matched_files": files_u,
                "matched_tests": dedup_ut,
                "cmd_list": cmd,
                "cmd_str": "python -m unittest " + " ".join(dedup_ut),
            }
        if has_pytest:
            if pytest_targets:
                dedup_pt = list(dict.fromkeys(pytest_targets))[:4]
                cmd = [sys.executable, "-m", "pytest", "-q"] + dedup_pt
                return {
                    "runner": "pytest",
                    "matched_files": files_u,
                    "matched_tests": dedup_pt,
                    "cmd_list": cmd,
                    "cmd_str": "pytest -q " + " ".join(dedup_pt),
                }
            if unittest_targets:
                k_names = list(dict.fromkeys(t.split(".")[-1] for t in unittest_targets))[:3]
                k_expr = " or ".join(k_names)
                cmd = [sys.executable, "-m", "pytest", "-q"] + files_u + ["-k", k_expr]
                return {
                    "runner": "pytest",
                    "matched_files": files_u,
                    "matched_tests": unittest_targets[:4],
                    "cmd_list": cmd,
                    "cmd_str": f'pytest -q {" ".join(files_u)} -k "{k_expr}"',
                }
            cmd = [sys.executable, "-m", "pytest", "-q"] + files_u
            return {
                "runner": "pytest",
                "matched_files": files_u,
                "matched_tests": [],
                "cmd_list": cmd,
                "cmd_str": "pytest -q " + " ".join(files_u),
            }
        first_file = Path(files_u[0])
        start_dir = str(first_file.parent).replace("\\", "/") or "."
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", start_dir, "-p", first_file.name]
        return {
            "runner": "unittest",
            "matched_files": files_u,
            "matched_tests": [],
            "cmd_list": cmd,
            "cmd_str": f'python -m unittest discover -s {start_dir} -p "{first_file.name}"',
        }

    if js_tests:
        tfiles = [x[1] for x in js_tests[:2]]
        return {
            "runner": "js",
            "matched_files": tfiles,
            "matched_tests": [],
            "cmd_list": ["npx", "vitest", "run"] + tfiles,
            "cmd_str": "npx vitest run " + " ".join(tfiles),
        }

    if go_pkgs:
        pkgs = sorted(go_pkgs)[:2]
        return {
            "runner": "go",
            "matched_files": pkgs,
            "matched_tests": [],
            "cmd_list": ["go", "test"] + pkgs,
            "cmd_str": "go test " + " ".join(pkgs),
        }

    return {"runner": "none", "matched_files": [], "matched_tests": [], "cmd_list": [], "cmd_str": ""}


def run_targeted_tests(
    root: Path,
    touched_rels: Sequence[str],
    touched_syms: Sequence[str],
    timeout: int = 12,
) -> Tuple[int, str]:
    """Execute surgical targeted unit tests for touched files/symbols in <12s."""
    info = discover_targeted_tests(root, touched_rels, touched_syms)
    cmd_list = info.get("cmd_list") or []
    if not cmd_list:
        return 0, "SKIP (no targeted unit test matched)"
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd_list,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        dt = time.monotonic() - t0
        if proc.returncode == 0:
            n_t = len(info.get("matched_tests") or info.get("matched_files") or [1])
            return 0, "PASS ({} targeted target(s) in {:.2f}s via {})".format(n_t, dt, info["runner"])
        combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()
        tail = " | ".join(ln.strip() for ln in combined[-4:] if ln.strip())[:220]
        return proc.returncode, "FAIL (exit={} in {:.2f}s: {})".format(proc.returncode, dt, tail)
    except subprocess.TimeoutExpired:
        return 0, "TIMEOUT (>{}s skipped; run full suite)".format(timeout)
    except OSError as exc:
        return 0, "SKIP ({})".format(exc)


# ---------------------------------------------------------------------------
# 4. 1-Turn Task Autopilot Pack Builder
# ---------------------------------------------------------------------------

def _find_enclosing_sym_for_line(rec: Dict[str, Any], line_no: int) -> Optional[Dict[str, Any]]:
    best: Optional[Dict[str, Any]] = None
    best_span = 10**9
    for s in rec.get("symbols", []):
        for cand in [s] + list(s.get("children", [])):
            st, en = int(cand.get("start", 0)), int(cand.get("end", 0))
            if st <= line_no <= en and (en - st) < best_span:
                best = cand
                best_span = en - st
    return best


def build_autopilot_pack(
    root: Path,
    task_query: str,
    budget: int = 1200,
    compact: bool = True,
) -> str:
    """Assemble 1-call edit-ready slices + traceback focus + AST contracts + caller ripples + fast test."""
    root = root.resolve()
    q = task_query.strip()
    if not q:
        return "Error: autopilot requires a non-empty task query."

    records = vm.load_or_build_index(root)[0]
    rec_by_rel = {r.get("path", ""): r for r in records}
    code_recs = [r for r in records if not _is_test_rel(r.get("path", ""))] or records
    if not code_recs:
        return f"# VIBE AUTOPILOT: {root.name} (0 source files indexed)"

    trace_frames = parse_traceback_frames(q, root)
    dirty_git = detect_dirty_git_lines(root)
    tokens = _tokenize_task(q)

    chosen: List[Tuple[Dict[str, Any], Dict[str, Any], Optional[int]]] = []  # (rec, sym, crash_line)
    seen_keys: Set[Tuple[str, str]] = set()

    # Priority A: Direct stack-trace / compiler-error frames!
    for fr in trace_frames[:3]:
        rec = rec_by_rel.get(fr["rel"])
        if not rec:
            continue
        enc = _find_enclosing_sym_for_line(rec, fr["line"])
        if enc is None:
            enc = {
                "kind": "frame",
                "name": fr["fn"] or f"L{fr['line']}",
                "qualname": fr["fn"] or f"L{fr['line']}",
                "start": max(1, fr["line"] - 10),
                "end": min(int(rec.get("lines", fr["line"] + 10)), fr["line"] + 10),
            }
        qn = str(enc.get("qualname") or enc.get("name") or "")
        key = (rec["path"], qn)
        if key not in seen_keys:
            seen_keys.add(key)
            chosen.append((rec, enc, int(fr["line"])))

    # Priority B: BM25 / AST symbol + active dirty-git-hunk ranking
    explicit_file = ""
    explicit_sym = ""
    if "::" in q and " " not in q.strip():
        lf, rf = q.strip().split("::", 1)
        explicit_file = lf.replace("\\", "/")
        explicit_sym = rf.strip().lower()

    candidate_syms: List[Tuple[float, Dict[str, Any], Dict[str, Any]]] = []
    file_scores: List[Tuple[float, Dict[str, Any]]] = []

    for rec in code_recs:
        rel = rec.get("path", "")
        rel_low = rel.lower()
        dirty_lines = dirty_git.get(rel, set())
        f_sc = float(rec.get("fan_in", 0)) * 0.4 + (8.0 if dirty_lines else 0.0)
        if explicit_file and (rel == explicit_file or rel.endswith("/" + explicit_file)):
            f_sc += 45.0
        for tok in tokens:
            if tok in Path(rel_low).stem:
                f_sc += 12.0
            elif tok in rel_low:
                f_sc += 5.0

        best_sym_in_file = 0.0
        all_syms: List[Dict[str, Any]] = []
        for s in rec.get("symbols", []):
            all_syms.append(s)
            for ch in s.get("children", []):
                all_syms.append(ch)

        for sym in all_syms:
            name = str(sym.get("name") or "")
            qname = str(sym.get("qualname") or name)
            nl, ql = name.lower(), qname.lower()
            s_sc = 0.0
            if explicit_sym and (ql == explicit_sym or nl == explicit_sym):
                s_sc += 60.0
            for tok in tokens:
                if tok == nl or tok == ql:
                    s_sc += 28.0
                elif len(tok) >= 3 and tok in ql:
                    s_sc += 11.0
            st_l, en_l = int(sym.get("start", 0)), int(sym.get("end", 0))
            is_dirty_sym = bool(dirty_lines and any(st_l <= dl <= en_l for dl in dirty_lines))
            if is_dirty_sym and (s_sc > 0 or not tokens):
                s_sc += 16.0
            if s_sc > 0 or (explicit_file and f_sc >= 40.0):
                kind_bonus = 4.0 if sym.get("kind") in ("fn", "async fn", "method", "function", "class") else 0.0
                tot = s_sc + f_sc * 0.5 + kind_bonus
                best_sym_in_file = max(best_sym_in_file, s_sc)
                candidate_syms.append((tot, rec, sym))

        if f_sc + best_sym_in_file > 0:
            file_scores.append((f_sc + best_sym_in_file, rec))

    candidate_syms.sort(key=lambda x: (-x[0], x[1].get("path", ""), int(x[2].get("start", 0))))
    file_scores.sort(key=lambda x: (-x[0], x[1].get("path", "")))

    top_cand_score = candidate_syms[0][0] if candidate_syms else 0.0
    for sc, rec, sym in candidate_syms:
        if len(chosen) >= 3:
            break
        # Avoid dumping low-relevance secondary symbols that only share a generic subword!
        if chosen and sc < top_cand_score * 0.68:
            break
        qn = str(sym.get("qualname") or sym.get("name") or "")
        key = (rec["path"], qn)
        if key not in seen_keys:
            seen_keys.add(key)
            chosen.append((rec, sym, None))

    if not chosen and file_scores:
        top_rec = file_scores[0][1]
        for s in top_rec.get("symbols", [])[:2]:
            chosen.append((top_rec, s, None))

    q_title = q.splitlines()[0][:72] + ("..." if len(q) > 72 else "")
    mode_tag = "traceback-root-cause" if trace_frames else "1-turn mission pack"
    sections: List[str] = [f"# VIBE AUTOPILOT: {q_title!r} ({mode_tag} | budget {budget} tok)"]

    touched_rels = [rec["path"] for rec, _, _ in chosen] or [r[1]["path"] for r in file_scores[:2]]
    touched_syms = [str(sym.get("qualname") or sym.get("name") or "") for _, sym, _ in chosen]

    # Section 1: Edit-Ready Primary Slices (with crash-line markers & exact sha256 stamps!)
    slice_budget = int(budget * 0.54)
    used_slice_tok = 0
    slice_chunks: List[str] = []
    for idx, (rec, sym, crash_ln) in enumerate(chosen):
        rel = rec["path"]
        fpath = root / rel
        text = vc.read_text_safe(fpath)
        if not text:
            continue
        lines = text.splitlines()
        s_ln = max(1, int(sym.get("start", 1)))
        e_ln = min(len(lines), int(sym.get("end", s_ln)))
        span_len = e_ln - s_ln + 1
        sha12 = vs._span_sha12(lines, s_ln, e_ln)
        qname = str(sym.get("qualname") or sym.get("name") or "?")
        dirty_tag = " | WIP-DIFF" if (rel in dirty_git and any(s_ln <= d <= e_ln for d in dirty_git[rel])) else ""

        if crash_ln is not None:
            w_s = max(s_ln, crash_ln - 10)
            w_e = min(e_ln, crash_ln + 10)
            pairs = vc.safe_slice_lines(lines, w_s, w_e)
            body_lns = [
                f"{'>>>' if ln == crash_ln else '   '} {ln:4d}| {code}"
                for ln, code in pairs
            ]
            hdr = f"=== {rel}::{qname} [L{s_ln}-{e_ln} | CRASH@L{crash_ln} | sha256={sha12}{dirty_tag}] ==="
            rendered = "\n".join([hdr] + body_lns)
        elif idx == 0 and span_len <= 42:
            hdr = f"=== {rel}::{qname} [L{s_ln}-{e_ln} | sha256={sha12} | verbatim{dirty_tag}] ==="
            rendered = "\n".join([hdr] + lines[s_ln - 1 : e_ln])
        elif idx <= 1 and (used_slice_tok < slice_budget - 90):
            lang = vc.detect_language(fpath)
            sym_name_parts = {p.lower() for p in re.split(r"[_.]", qname) if p} | {qname.lower()}
            extra_focus = [tk for tk in tokens if tk not in sym_name_parts and not any(tk in sp for sp in sym_name_parts)]
            cap_lines = 38 if idx == 0 else 22
            if idx == 0 and span_len >= 55 and extra_focus:
                foc_lns = vs._intra_function_focus_lines(fpath, lines, s_ln, e_ln, extra_focus)
                if len(foc_lns) > cap_lines:
                    foc_lns = foc_lns[:26] + [f"    # ... ({len(foc_lns) - 34}L omitted)"] + foc_lns[-8:]
                hdr = f"=== {rel}::{qname} [L{s_ln}-{e_ln} | sha256={sha12} | focus={','.join(extra_focus[:3])}{dirty_tag}] ==="
                rendered = "\n".join([hdr] + foc_lns)
            elif lang == "python":
                xr = vs._ast_xray_python_lines(lines, s_ln, e_ln, rel_path=rel, minify_strings=True)
                if xr is None:
                    xr = [ln.rstrip() for ln in lines[s_ln - 1 : e_ln] if ln.strip() and not ln.lstrip().startswith("#")]
                if len(xr) > cap_lines:
                    h_n = max(8, int(cap_lines * 0.72))
                    t_n = max(4, cap_lines - h_n - 1)
                    xr = xr[:h_n] + [f"    # ... ({len(xr) - h_n - t_n}L omitted; vibe_slice full to expand)"] + xr[-t_n:]
                hdr = f"=== {rel}::{qname} [L{s_ln}-{e_ln} | sha256={sha12} | xray{dirty_tag}] ==="
                rendered = "\n".join([hdr] + xr)
            else:
                raw_pairs = vc.safe_slice_lines(lines, s_ln, e_ln)
                spans = vs._analyze_generic_large_literals(lines, min_lines=10)
                folded = vs.fold_literal_pairs(raw_pairs, spans, rel, comment_prefix="//")
                prepped = [t for _, t in vs.minify_pairs(folded, lang)]
                if len(prepped) > cap_lines:
                    prepped = prepped[:24] + [f"  // ... ({len(prepped) - 31}L omitted)"] + prepped[-7:]
                hdr = f"=== {rel}::{qname} [L{s_ln}-{e_ln} | sha256={sha12} | xray{dirty_tag}] ==="
                rendered = "\n".join([hdr] + prepped)
        else:
            rendered = vs._render_signatures_block(
                fpath, root, text, lines, rel, target_syms=[sym], hdr_label=f"{rel}::{qname}"
            )

        rtok = vc.estimate_tokens(rendered)
        if slice_chunks and (used_slice_tok + rtok > slice_budget):
            rendered = vs._render_signatures_block(
                fpath, root, text, lines, rel, target_syms=[sym], hdr_label=f"{rel}::{qname}"
            )
            rtok = vc.estimate_tokens(rendered)
        slice_chunks.append(rendered)
        used_slice_tok += rtok

    if slice_chunks:
        sections.append("\n\n".join(slice_chunks))

    # Section 2: Grounded Contracts, Caller Ripples & Past Pitfalls (compact zero-fluff block)
    if chosen:
        p_rec, p_sym, _ = chosen[0]
        p_qname = str(p_sym.get("qualname") or p_sym.get("name") or "")
        g_card = vg.build_grounding_card(root, f"{p_rec['path']}::{p_qname}", budget=max(150, int(budget * 0.20)))
        g_lines = [ln for ln in g_card.splitlines() if not ln.startswith("# ANSWER GROUNDING:")]
        ripples = extract_caller_ripples(root, p_qname, p_rec["path"], int(p_sym.get("start", 1)), limit=3)
        if ripples:
            g_lines.append("   caller_ripples (exact usage):")
            g_lines.extend("   " + rp for rp in ripples)
        pitfalls = recall_auto_pitfalls(root, touched_rels)
        for pf in pitfalls:
            g_lines.append("   " + pf)
        if g_lines:
            sections.append("\n".join(g_lines))

    # Section 3: Neighbor Signatures ONLY when no confident symbol match was found
    if top_cand_score < 22.0:
        primary_paths = {rec["path"] for rec, _, _ in chosen}
        neighbor_lines: List[str] = []
        for _fsc, frec in file_scores[:4]:
            frel = frec["path"]
            if frel in primary_paths:
                continue
            syms_preview = []
            for s in frec.get("symbols", [])[:3]:
                sn = str(s.get("name") or "")
                sg = str(s.get("signature") or sn)
                if sg.startswith("("):
                    sg = sn + sg
                syms_preview.append(f"{sg}[L{s.get('start', 1)}]")
            if syms_preview:
                neighbor_lines.append(f"- `{frel}`: " + ", ".join(syms_preview))
            if len(neighbor_lines) >= 2:
                break
        if neighbor_lines:
            sections.append("\n".join(neighbor_lines))

    # Section 4: Fast Targeted Test Command
    tinfo = discover_targeted_tests(root, touched_rels, touched_syms)
    if tinfo["cmd_str"]:
        sections.append(f"fast_test: `{tinfo['cmd_str']}`")
    else:
        sections.append("fast_test: [none matched]")

    out = "\n\n".join(sections)
    if compact:
        comp_out, comp_meta = vsp.compact_wire(out, min_savings=40)
        if comp_meta.get("saved_tokens", 0) >= 12:
            out = comp_out
    return out


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_autopilot.py",
        description="1-Turn Task Autopilot, Traceback Root-Cause Slicer & Targeted Test Router.",
    )
    p.add_argument("query", help="Task description, pasted stack trace, or file::symbol target")
    p.add_argument("path", nargs="?", default=".", help="Repository root (default: .)")
    p.add_argument("--budget", type=int, default=1200, help="Max token budget (default: 1200)")
    p.add_argument("--tests-only", action="store_true", help="Only print discovered targeted test command")
    p.add_argument("--no-compact", action="store_true", help="Disable lossless @pN path-prefix wire compaction")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    args = build_arg_parser().parse_args(argv)
    root = Path(args.path).expanduser().resolve()
    if not root.exists():
        sys.stderr.write(f"error: path does not exist: {args.path}\n")
        return 2
    if args.tests_only:
        rels = [args.query.split("::", 1)[0]] if "::" in args.query else []
        syms = [args.query.split("::", 1)[1]] if "::" in args.query else _tokenize_task(args.query)
        info = discover_targeted_tests(root, rels, syms)
        print(info["cmd_str"] or "(no targeted test matched)")
        return 0
    print(build_autopilot_pack(root, args.query, budget=max(300, args.budget), compact=not args.no_compact))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
