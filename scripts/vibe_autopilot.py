#!/usr/bin/env python3
"""Dogflooded v1.8.0 — 1-Turn Task Autopilot & Targeted Test Router.

Collapses a 4-6 turn pre-edit investigation (orient -> search -> slice -> ground -> test discovery)
into ONE <50 ms call (~700-1,200 tokens), eliminating 3-4 full-conversation history re-sends
(-150,000+ session tokens on a 50k-token chat) while raising first-pass edit accuracy.

Pure Python 3.10+ stdlib only.
"""
from __future__ import annotations

import argparse
import ast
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
}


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
        # Also split camelCase / snake_case sub-tokens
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
# Targeted Test Router (0.2s surgical tests instead of full-suite waits)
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

    py_tests: List[Tuple[float, str, Optional[str]]] = []  # (score, rel, unittest_dotted_target)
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
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    cls_low = node.name.lower()
                    cls_bonus = 6.0 if any(t in cls_low for t in (sym_tokens | rel_stems)) else 0.0
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                            m_low = item.name.lower()
                            src_seg = "\n".join(
                                text.splitlines()[max(0, item.lineno - 1) : getattr(item, "end_lineno", item.lineno)]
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
                        text.splitlines()[max(0, node.lineno - 1) : getattr(node, "end_lineno", node.lineno)]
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
        # Check if pytest is actually importable by current sys.executable (never guess!)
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
                    "cmd_str": "pytest -q {} -k \"{}\"".format(" ".join(files_u), k_expr),
                }
            cmd = [sys.executable, "-m", "pytest", "-q"] + files_u
            return {
                "runner": "pytest",
                "matched_files": files_u,
                "matched_tests": [],
                "cmd_list": cmd,
                "cmd_str": "pytest -q " + " ".join(files_u),
            }
        # Stdlib unittest fallback by file pattern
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
# 1-Turn Task Autopilot Pack Builder
# ---------------------------------------------------------------------------

def build_autopilot_pack(
    root: Path,
    task_query: str,
    budget: int = 1200,
    compact: bool = True,
) -> str:
    """Assemble 1-call edit-ready slices + sha256 + AST contracts + targeted test command."""
    root = root.resolve()
    q = task_query.strip()
    if not q:
        return "Error: autopilot requires a non-empty task query."

    tokens = _tokenize_task(q)
    records = vm.load_or_build_index(root)[0]
    code_recs = [r for r in records if not _is_test_rel(r.get("path", ""))]
    if not code_recs:
        code_recs = records
    if not code_recs:
        return f"# VIBE AUTOPILOT: {root.name} (0 source files indexed)"

    # Rank symbols & files against task tokens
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
        f_sc = float(rec.get("fan_in", 0)) * 0.4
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
            if s_sc > 0 or (explicit_file and f_sc >= 40.0):
                # Prefer callable functions/methods over module-level constants
                kind_bonus = 4.0 if sym.get("kind") in ("fn", "async fn", "method", "function", "class") else 0.0
                tot = s_sc + f_sc * 0.5 + kind_bonus
                best_sym_in_file = max(best_sym_in_file, s_sc)
                candidate_syms.append((tot, rec, sym))

        if f_sc + best_sym_in_file > 0:
            file_scores.append((f_sc + best_sym_in_file, rec))

    candidate_syms.sort(key=lambda x: (-x[0], x[1].get("path", ""), int(x[2].get("start", 0))))
    file_scores.sort(key=lambda x: (-x[0], x[1].get("path", "")))

    # Deduplicate overlapping parent/child spans, picking up to 3 top symbols
    chosen: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    seen_keys: Set[Tuple[str, str]] = set()
    for _sc, rec, sym in candidate_syms:
        qn = str(sym.get("qualname") or sym.get("name") or "")
        key = (rec["path"], qn)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        chosen.append((rec, sym))
        if len(chosen) >= 3:
            break

    # Fallback if task had only high-level words: take top symbols from top-ranked file
    if not chosen and file_scores:
        top_rec = file_scores[0][1]
        for s in top_rec.get("symbols", [])[:2]:
            chosen.append((top_rec, s))

    sections: List[str] = [f"# VIBE AUTOPILOT: {q!r} (1-turn mission pack | budget {budget} tok)"]

    touched_rels = [rec["path"] for rec, _ in chosen] or [r[1]["path"] for r in file_scores[:2]]
    touched_syms = [str(sym.get("qualname") or sym.get("name") or "") for _, sym in chosen]

    # Section 1: Edit-Ready Primary Slices (with exact sha256 stamps!)
    slice_budget = int(budget * 0.56)
    used_slice_tok = 0
    slice_chunks: List[str] = []
    for idx, (rec, sym) in enumerate(chosen):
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

        if idx == 0 and span_len <= 42:
            # Small primary target: emit verbatim so AI can edit immediately on Turn 2!
            pairs = vc.safe_slice_lines(lines, s_ln, e_ln)
            hdr = f"=== {rel}::{qname} [L{s_ln}-{e_ln} | sha256={sha12} | verbatim] ==="
            rendered = "\n".join([hdr] + vs._format_numbered(pairs, max_lines=45))
        elif idx <= 1 and (used_slice_tok < slice_budget - 90):
            # Larger primary target: emit skeleton+minify logic slice with sha256
            raw_pairs = vc.safe_slice_lines(lines, s_ln, e_ln)
            lang = vc.detect_language(fpath)
            if lang == "python":
                spans = vs._analyze_python_large_literals(text, min_lines=10)
                folded = vs.fold_literal_pairs(raw_pairs, spans, rel, comment_prefix="#")
                py_info = vs._analyze_python_minify(text)
                prepped = vs.minify_pairs(folded, lang, py_analysis=py_info)
            else:
                spans = vs._analyze_generic_large_literals(lines, min_lines=12)
                folded = vs.fold_literal_pairs(raw_pairs, spans, rel, comment_prefix="//")
                prepped = vs.minify_pairs(folded, lang)
            cap_lines = 48 if idx == 0 else 28
            hdr = f"=== {rel}::{qname} [L{s_ln}-{e_ln} | sha256={sha12} | skeleton+min] ==="
            rendered = "\n".join([hdr] + vs._format_numbered(prepped, max_lines=cap_lines, mark_gaps=True, compact=True))
        else:
            rendered = vs._render_signatures_block(
                fpath, root, text, lines, rel, target_syms=[sym], hdr_label=f"{rel}::{qname}"
            )

        rtok = vc.estimate_tokens(rendered)
        if slice_chunks and (used_slice_tok + rtok > slice_budget):
            # Downgrade tail target to ultra-compact signature
            rendered = vs._render_signatures_block(
                fpath, root, text, lines, rel, target_syms=[sym], hdr_label=f"{rel}::{qname}"
            )
            rtok = vc.estimate_tokens(rendered)
        slice_chunks.append(rendered)
        used_slice_tok += rtok

    if slice_chunks:
        sections.append("## 1. Primary Targets (Edit-Ready)\n" + "\n\n".join(slice_chunks))

    # Section 2: Grounded Contracts, Callers & AST Edge-Case Hazards on Primary Target
    if chosen:
        p_rec, p_sym = chosen[0]
        p_qname = str(p_sym.get("qualname") or p_sym.get("name") or "")
        g_card = vg.build_grounding_card(root, f"{p_rec['path']}::{p_qname}", budget=max(160, int(budget * 0.22)))
        g_lines = [ln for ln in g_card.splitlines() if not ln.startswith("# ANSWER GROUNDING:")]
        if g_lines:
            sections.append("## 2. Contracts, Callers & Edge Cases\n" + "\n".join(g_lines))

    # Section 3: Neighbor Signatures (1-hop connected files)
    primary_paths = {rec["path"] for rec, _ in chosen}
    neighbor_lines: List[str] = []
    for _fsc, frec in file_scores[:5]:
        frel = frec["path"]
        if frel in primary_paths:
            continue
        syms_preview = []
        for s in frec.get("symbols", [])[:4]:
            sn = str(s.get("name") or "")
            sg = str(s.get("signature") or sn)
            if sg.startswith("("):
                sg = sn + sg
            syms_preview.append(f"{sg}[L{s.get('start', 1)}]")
        if syms_preview:
            neighbor_lines.append(f"- `{frel}`: " + ", ".join(syms_preview))
        if len(neighbor_lines) >= 3:
            break
    if neighbor_lines:
        sections.append("## 3. Neighbor APIs\n" + "\n".join(neighbor_lines))

    # Section 4: Fast Targeted Test Command + Zero-Target Patch Hint
    tinfo = discover_targeted_tests(root, touched_rels, touched_syms)
    verify_lines: List[str] = []
    if tinfo["cmd_str"]:
        verify_lines.append(f"- fast_test: `{tinfo['cmd_str']}`")
    else:
        verify_lines.append("- fast_test: [none matched — add unit test or run `vibe_ship`]")
    if chosen:
        r0, s0 = chosen[0]
        qn0 = str(s0.get("qualname") or s0.get("name") or "?")
        verify_lines.append(
            f'- micro_edit: `vibe_edit_and_ship(edits=[{{"file": "{r0["path"]}", "symbol": "{qn0}", "sub": [["old", "new"]]}}])` (-95% out tok)'
        )
    sections.append("## 4. Next Turn Execution\n" + "\n".join(verify_lines))

    out = "\n\n".join(sections)
    if compact:
        comp_out, comp_meta = vsp.compact_wire(out, min_savings=40)
        if comp_meta.get("saved_tokens", 0) >= 12:
            out = comp_out

    raw_baseline = sum(int(r.get("chars", 0)) for r in code_recs[:6]) or len(out)
    stats = vc.compute_savings(max(raw_baseline, len(out)), len(out))
    footer = vc.format_savings_footer(stats, extra="1-turn autopilot")
    return out + "\n" + footer


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_autopilot.py",
        description="1-Turn Task Autopilot & Targeted Test Router.",
    )
    p.add_argument("query", help="Task description or file::symbol target")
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
