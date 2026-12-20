#!/usr/bin/env python3
"""vibe_batch.py — 1-Turn Multi-Engine Local Pipeline Runner.

Executes a sequence of local Vibe Overdrive engines (context, map, trace,
hotspots, cycles, audit, slice, slice-min, search, search-defs, state, memory)
in ONE single shell call and ONE model turn with proportional token-budget
allocation, cross-step deduplication, and a single combined savings footer.

Zero third-party dependencies. Python 3.8.12+ compatible.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import io
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import vibe_common as vc  # noqa: E402

# ---------------------------------------------------------------------------
# Constants & Patterns
# ---------------------------------------------------------------------------

STEP_WEIGHTS: Dict[str, float] = {
    "context": 4.0,
    "map": 3.0,
    "slice": 2.5,
    "slice-min": 2.5,
    "search": 2.0,
    "search-defs": 2.0,
    "hotspots": 1.5,
    "trace": 1.3,
    "audit": 1.3,
    "cycles": 0.8,
    "memory": 0.7,
    "state": 0.6,
}

REPO_SCAN_KINDS: Set[str] = {
    "context",
    "map",
    "trace",
    "hotspots",
    "cycles",
    "search",
    "search-defs",
    "audit",
}

VIBE_FOOTER_RE = re.compile(
    r"^\[vibe:\s*~([\d,]+)\s+tok\s+vs\s+~([\d,]+)\s+raw[^\]]*\]\s*$"
)
STATE_FOOTER_RE = re.compile(r"^\[state:\s*~([\d,]+)\s+tok\]\s*$")
TRACE_DEPTH_RE = re.compile(r"^(.*[^:]):(\d+)$")
SLICE_BLOCK_HDR_RE = re.compile(r"^===\s+(.+?)\s+===\s*$")
SECTION_HDR_RE = re.compile(r"^##\s+(.+?)\s*$")
FILE_OUTLINE_HDR_RE = re.compile(r"^([^\s].*\S)\s+\(\d+L\)\s*$")


# ---------------------------------------------------------------------------
# Step Spec Parsing
# ---------------------------------------------------------------------------

def parse_step_spec(raw_spec: str) -> Dict[str, Any]:
    """Parse a --pipe step specification string into a structured command dict."""
    spec = raw_spec.strip()
    if not spec:
        return {"kind": "invalid", "raw": raw_spec, "error": "empty step spec"}

    low = spec.lower()

    if low == "map":
        return {"kind": "map", "raw": spec, "focus": ""}
    if low.startswith("map:"):
        return {"kind": "map", "raw": spec, "focus": spec[4:].strip()}

    if low == "cycles":
        return {"kind": "cycles", "raw": spec}

    if low == "state":
        return {"kind": "state", "raw": spec}

    if low == "hotspots":
        return {"kind": "hotspots", "raw": spec, "top": None}
    if low.startswith("hotspots:"):
        val = spec[9:].strip()
        if not val:
            return {"kind": "hotspots", "raw": spec, "top": None}
        try:
            return {"kind": "hotspots", "raw": spec, "top": max(1, int(val))}
        except ValueError:
            return {
                "kind": "invalid",
                "raw": spec,
                "error": "hotspots:<top> requires an integer, got {!r}".format(val),
            }

    if low == "audit":
        return {"kind": "audit", "raw": spec, "arg": ""}
    if low.startswith("audit:"):
        return {"kind": "audit", "raw": spec, "arg": spec[6:].strip()}

    if low.startswith("context:"):
        query = spec[8:].strip()
        if not query:
            return {"kind": "invalid", "raw": spec, "error": "context:<query> requires a query"}
        return {"kind": "context", "raw": spec, "query": query}

    if low.startswith("trace:"):
        rest = spec[6:].strip()
        if not rest:
            return {"kind": "invalid", "raw": spec, "error": "trace:<symbol>[:depth] requires a symbol"}
        depth = 2
        symbol = rest
        m = TRACE_DEPTH_RE.match(rest)
        if m:
            symbol = m.group(1).strip()
            depth = max(1, int(m.group(2)))
        return {"kind": "trace", "raw": spec, "symbol": symbol, "depth": depth}

    if low.startswith("slice-min:"):
        target = spec[10:].strip()
        if not target:
            return {"kind": "invalid", "raw": spec, "error": "slice-min:<target> requires a target"}
        return {"kind": "slice-min", "raw": spec, "target": target, "minify": True}

    if low.startswith("slice:"):
        target = spec[6:].strip()
        if not target:
            return {"kind": "invalid", "raw": spec, "error": "slice:<target> requires a target"}
        return {"kind": "slice", "raw": spec, "target": target, "minify": False}

    if low.startswith("search-defs:"):
        query = spec[12:].strip()
        if not query:
            return {"kind": "invalid", "raw": spec, "error": "search-defs:<query> requires a query"}
        return {"kind": "search-defs", "raw": spec, "query": query, "defs": True}

    if low.startswith("search:"):
        query = spec[7:].strip()
        if not query:
            return {"kind": "invalid", "raw": spec, "error": "search:<query> requires a query"}
        return {"kind": "search", "raw": spec, "query": query, "defs": False}

    if low.startswith("memory:"):
        query = spec[7:].strip()
        if not query:
            return {"kind": "invalid", "raw": spec, "error": "memory:<query> requires a query"}
        return {"kind": "memory", "raw": spec, "query": query}

    return {
        "kind": "invalid",
        "raw": spec,
        "error": (
            "unknown step {!r}; supported: context:<q>, map[:dir], trace:<sym>[:depth], "
            "hotspots[:top], cycles, audit, slice:<t>, slice-min:<t>, search:<q>, "
            "search-defs:<q>, state, memory:<q>"
        ).format(spec),
    }


# ---------------------------------------------------------------------------
# Footer Stripping & In-Process Execution Helpers
# ---------------------------------------------------------------------------

def _strip_footers(text: str) -> Tuple[str, Optional[int]]:
    """Strip per-step [vibe: ...] / [state: ...] footers and extract raw chars."""
    if not text:
        return "", None
    lines = text.replace("\r\n", "\n").splitlines()
    kept: List[str] = []
    raw_chars: Optional[int] = None

    for line in lines:
        s = line.strip()
        m_vibe = VIBE_FOOTER_RE.match(s)
        if m_vibe:
            try:
                raw_tok = int(m_vibe.group(2).replace(",", ""))
                # Invert estimate_tokens (3.7 chars/token) consistently
                raw_chars = (raw_chars or 0) + int(round(raw_tok * 3.7))
            except ValueError:
                pass
            continue
        if STATE_FOOTER_RE.match(s):
            continue
        kept.append(line)

    cleaned = "\n".join(kept).strip()
    return cleaned, raw_chars


def _run_module_inprocess(module_name: str, argv: List[str]) -> Tuple[int, str, str]:
    """Import sibling script and execute its main(argv) in-process, capturing output."""
    try:
        mod = importlib.import_module(module_name)
    except Exception:
        return _run_script_subprocess(module_name, argv)

    main_fn = getattr(mod, "main", None)
    if main_fn is None:
        return _run_script_subprocess(module_name, argv)

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    rc = 0
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            res = main_fn(argv)
            rc = int(res) if isinstance(res, int) else 0
    except SystemExit as exc:
        code = exc.code
        rc = int(code) if isinstance(code, int) else (0 if code is None else 1)
    except Exception as exc:
        err_buf.write("Error in {}: {}\n".format(module_name, exc))
        rc = 1

    return rc, out_buf.getvalue(), err_buf.getvalue()


def _run_script_subprocess(module_name: str, argv: List[str]) -> Tuple[int, str, str]:
    """Subprocess fallback for executing a sibling script."""
    script_path = SCRIPTS_DIR / (module_name + ".py")
    if not script_path.is_file():
        return 127, "", "script not found: {}".format(script_path.name)
    try:
        proc = subprocess.run(
            [sys.executable, str(script_path)] + argv,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except Exception as exc:
        return 1, "", "subprocess error ({}): {}".format(module_name, exc)


def _split_slice_targets(target_str: str, target_dir: Path) -> List[str]:
    """Split multi-target slice spec safely while keeping single paths intact."""
    s = target_str.strip()
    if not s:
        return []
    # Keep intact if exact file path exists as-is
    if (target_dir / s).exists() or Path(s).exists():
        return [s]
    if "," in s:
        parts = [p.strip() for p in s.split(",") if p.strip()]
        if parts:
            return parts
    if " " in s:
        parts = [p.strip() for p in s.split() if p.strip()]
        if parts:
            return parts
    return [s]


def _estimate_repo_raw_chars(target_dir: Path, cache: Dict[str, int]) -> int:
    """Lazily compute total raw source chars under target_dir (cached once)."""
    if "repo_raw_chars" in cache:
        return cache["repo_raw_chars"]
    total = 0
    for fpath in vc.iter_source_files(target_dir):
        try:
            total += fpath.stat().st_size
        except OSError:
            pass
    cache["repo_raw_chars"] = total
    return total


# ---------------------------------------------------------------------------
# Cross-Step Deduplication Engine
# ---------------------------------------------------------------------------

class DedupTracker:
    """Tracks emitted sections, slices, file outlines, state, and memory lines."""

    def __init__(self) -> None:
        self.has_state: bool = False
        self.seen_memory_lines: Set[str] = set()
        self.seen_slice_keys: Dict[str, bool] = {}
        self.seen_section_hashes: Set[str] = set()
        self.seen_outline_files: Set[str] = set()
        self.deduped_items: int = 0

    def _norm_key(self, text: str) -> str:
        return re.sub(r"\s+", " ", text.strip()).lower()

    def _hash_text(self, text: str) -> str:
        norm = "\n".join(ln.rstrip() for ln in text.strip().splitlines() if ln.strip())
        return hashlib.sha1(norm.encode("utf-8", errors="replace")).hexdigest()[:16]

    def filter_step_output(self, kind: str, text: str) -> str:
        """Deduplicate sections, slice blocks, outlines, and consecutive lines."""
        if not text.strip():
            return ""

        lines = text.splitlines()

        # 1. Special case: pure state step
        if kind == "state":
            if self.has_state:
                self.deduped_items += 1
                return ""
            self.has_state = True
            return self._collapse_consecutive_lines(lines)

        # 2. Special case: pure memory step
        if kind == "memory":
            kept_mem: List[str] = []
            new_entries = 0
            for ln in lines:
                s = ln.strip()
                if not s:
                    kept_mem.append(ln)
                    continue
                if s.startswith(("-", "*", "[")):
                    nk = self._norm_key(s)
                    if nk in self.seen_memory_lines:
                        self.deduped_items += 1
                        continue
                    self.seen_memory_lines.add(nk)
                    new_entries += 1
                    kept_mem.append(ln)
                else:
                    kept_mem.append(ln)
            if new_entries == 0 and self.seen_memory_lines:
                return ""
            return self._collapse_consecutive_lines(kept_mem)

        # 3. Split by top-level `## ` sections first
        sections = self._split_by_pattern(lines, SECTION_HDR_RE)
        kept_sections: List[str] = []

        for sec_hdr, sec_lines in sections:
            if sec_hdr is not None:
                hdr_low = sec_hdr.lower()
                if hdr_low == "active state":
                    if self.has_state:
                        self.deduped_items += 1
                        continue
                    self.has_state = True
                elif "recalled lessons" in hdr_low or "invariants" in hdr_low:
                    for ml in sec_lines[1:]:
                        ms = ml.strip()
                        if ms.startswith(("-", "*", "[")):
                            self.seen_memory_lines.add(self._norm_key(ms))

                sec_body = "\n".join(sec_lines).strip()
                sec_hash = hdr_low + ":" + self._hash_text(sec_body)
                if sec_hash in self.seen_section_hashes:
                    self.deduped_items += 1
                    continue
                self.seen_section_hashes.add(sec_hash)

            # 4. Within each section, deduplicate `=== ... ===` slice blocks
            filtered_sec = self._dedupe_slice_blocks(sec_lines)
            if filtered_sec:
                # 5. Deduplicate repeated file-outline blocks across steps (e.g. map + slice)
                filtered_sec = self._dedupe_outline_blocks(filtered_sec)
            if filtered_sec:
                kept_sections.append("\n".join(filtered_sec).rstrip())

        merged = "\n\n".join(s for s in kept_sections if s.strip())
        if not merged.strip():
            return ""
        return self._collapse_consecutive_lines(merged.splitlines())

    def _split_by_pattern(
        self, lines: List[str], pattern: Any
    ) -> List[Tuple[Optional[str], List[str]]]:
        chunks: List[Tuple[Optional[str], List[str]]] = []
        cur_hdr: Optional[str] = None
        cur_lines: List[str] = []
        for ln in lines:
            m = pattern.match(ln)
            if m:
                if cur_lines:
                    chunks.append((cur_hdr, cur_lines))
                cur_hdr = m.group(1).strip()
                cur_lines = [ln]
            else:
                cur_lines.append(ln)
        if cur_lines:
            chunks.append((cur_hdr, cur_lines))
        return chunks

    def _dedupe_slice_blocks(self, lines: List[str]) -> List[str]:
        blocks = self._split_by_pattern(lines, SLICE_BLOCK_HDR_RE)
        if len(blocks) == 1 and blocks[0][0] is None:
            return lines
        out: List[str] = []
        for hdr, blines in blocks:
            if hdr is None:
                out.extend(blines)
                continue
            key = self._norm_key(hdr)
            is_elided = any("lines omitted; pass --max-lines" in bl for bl in blines)
            if key in self.seen_slice_keys:
                prev_was_full = self.seen_slice_keys[key]
                if prev_was_full or is_elided:
                    self.deduped_items += 1
                    continue
            self.seen_slice_keys[key] = not is_elided
            out.extend(blines)
        # If only a bare `## Surgical Slices` header remains after deduping all its blocks, drop it
        non_empty = [ln for ln in out if ln.strip()]
        if len(non_empty) == 1 and SECTION_HDR_RE.match(non_empty[0]):
            return []
        return out

    def _dedupe_outline_blocks(self, lines: List[str]) -> List[str]:
        """Avoid emitting identical multi-line file-outline blocks twice across steps."""
        out: List[str] = []
        i = 0
        n = len(lines)
        while i < n:
            ln = lines[i]
            m = FILE_OUTLINE_HDR_RE.match(ln)
            if m and (i + 1 < n) and lines[i + 1].startswith("  "):
                j = i + 1
                while j < n and lines[j].startswith("  "):
                    j += 1
                block_lines = lines[i:j]
                block_sig = self._norm_key(m.group(1)) + ":" + self._hash_text("\n".join(block_lines))
                if block_sig in self.seen_outline_files:
                    self.deduped_items += 1
                    i = j
                    continue
                self.seen_outline_files.add(block_sig)
                out.extend(block_lines)
                i = j
            else:
                out.append(ln)
                i += 1
        return out

    def _collapse_consecutive_lines(self, lines: List[str]) -> str:
        out: List[str] = []
        prev_norm: Optional[str] = None
        prev_blank = False
        for ln in lines:
            s = ln.strip()
            if not s:
                if prev_blank:
                    continue
                prev_blank = True
                prev_norm = None
                out.append("")
                continue
            prev_blank = False
            # Collapse identical consecutive section/block headers
            if SECTION_HDR_RE.match(ln) or SLICE_BLOCK_HDR_RE.match(ln):
                nk = self._norm_key(ln)
                if nk == prev_norm:
                    self.deduped_items += 1
                    continue
                prev_norm = nk
            else:
                prev_norm = None
            out.append(ln)
        return "\n".join(out).strip()


# ---------------------------------------------------------------------------
# Step Execution Dispatcher
# ---------------------------------------------------------------------------

def _execute_step(
    step: Dict[str, Any],
    target_dir: Path,
    repo_root: Path,
    step_budget: int,
    dedup: DedupTracker,
    raw_cache: Dict[str, int],
) -> Tuple[str, int, bool]:
    """Execute one pipeline step and return (clean_output, raw_chars, ok)."""
    kind = step["kind"]

    if kind == "invalid":
        return "[error] {}".format(step["error"]), 0, False

    if kind == "context":
        try:
            import vibe_context as vctx  # noqa: E402

            out_text, meta = vctx.build_context_pack(
                query=step["query"],
                target_dir=target_dir,
                repo_root=repo_root,
                budget=max(120, step_budget),
                no_state=dedup.has_state,
                persist_index=True,
            )
            raw_chars = int(meta.get("raw_chars", 0))
            return out_text.strip(), raw_chars, True
        except Exception:
            argv = [
                step["query"],
                str(target_dir),
                "--budget",
                str(max(120, step_budget)),
                "--no-telemetry",
            ]
            if dedup.has_state:
                argv.append("--no-state")
            rc, out, err = _run_script_subprocess("vibe_context", argv)
            body, raw_c = _strip_footers(out)
            if not body and err.strip():
                return "[error] {}".format(err.strip().splitlines()[0]), raw_c or 0, False
            return body, raw_c or _estimate_repo_raw_chars(target_dir, raw_cache), rc == 0

    if kind == "map":
        argv = [
            str(target_dir),
            "--deps",
            "--save-index",
            "--budget",
            str(max(120, step_budget)),
            "--no-telemetry",
        ]
        if step.get("focus"):
            argv.extend(["--focus", step["focus"]])
        rc, out, err = _run_module_inprocess("vibe_map", argv)
        body, raw_c = _strip_footers(out)
        if not body and err.strip():
            return "[error] {}".format(err.strip().splitlines()[0]), raw_c or 0, False
        return body, raw_c or _estimate_repo_raw_chars(target_dir, raw_cache), rc == 0

    if kind == "trace":
        argv = [
            "trace",
            step["symbol"],
            str(target_dir),
            "--depth",
            str(step["depth"]),
            "--budget",
            str(max(100, step_budget)),
            "--no-telemetry",
        ]
        rc, out, err = _run_module_inprocess("vibe_graph", argv)
        body, raw_c = _strip_footers(out)
        if not body and err.strip():
            return "[error] {}".format(err.strip().splitlines()[0]), raw_c or 0, False
        return body, raw_c or _estimate_repo_raw_chars(target_dir, raw_cache), rc == 0

    if kind == "hotspots":
        argv = [
            "hotspots",
            str(target_dir),
            "--budget",
            str(max(100, step_budget)),
            "--no-telemetry",
        ]
        if step.get("top") is not None:
            argv.extend(["--top", str(step["top"])])
        rc, out, err = _run_module_inprocess("vibe_graph", argv)
        body, raw_c = _strip_footers(out)
        if not body and err.strip():
            return "[error] {}".format(err.strip().splitlines()[0]), raw_c or 0, False
        return body, raw_c or _estimate_repo_raw_chars(target_dir, raw_cache), rc == 0

    if kind == "cycles":
        argv = [
            "cycles",
            str(target_dir),
            "--budget",
            str(max(80, step_budget)),
            "--no-telemetry",
        ]
        rc, out, err = _run_module_inprocess("vibe_graph", argv)
        body, raw_c = _strip_footers(out)
        if not body and err.strip():
            return "[error] {}".format(err.strip().splitlines()[0]), raw_c or 0, False
        return body, raw_c or _estimate_repo_raw_chars(target_dir, raw_cache), rc == 0

    if kind == "audit":
        return _execute_audit_step(step, target_dir, step_budget, raw_cache)

    if kind in ("slice", "slice-min"):
        targets = _split_slice_targets(step["target"], target_dir)
        if not targets:
            return "[error] empty slice target", 0, False
        # Estimate reasonable line cap from allocated token budget (~13 tok/line)
        max_lines = max(16, min(160, int(step_budget / max(1, len(targets)) / 13)))
        argv = list(targets) + [
            "--root",
            str(target_dir),
            "--max-lines",
            str(max_lines),
            "--no-telemetry",
        ]
        if step.get("minify"):
            argv.append("--minify")
        rc, out, err = _run_module_inprocess("vibe_slice", argv)
        body, raw_c = _strip_footers(out)
        if not body and err.strip():
            return "[error] {}".format(err.strip().splitlines()[0]), raw_c or 0, False
        return body, raw_c or len(body), rc == 0

    if kind in ("search", "search-defs"):
        argv = [
            step["query"],
            str(target_dir),
            "--budget",
            str(max(100, step_budget)),
            "--no-telemetry",
        ]
        if step.get("defs"):
            argv.append("--defs")
        rc, out, err = _run_module_inprocess("vibe_search", argv)
        body, raw_c = _strip_footers(out)
        if not body and err.strip():
            return "[error] {}".format(err.strip().splitlines()[0]), raw_c or 0, False
        return body, raw_c or _estimate_repo_raw_chars(target_dir, raw_cache), rc == 0

    if kind == "state":
        if dedup.has_state:
            dedup.deduped_items += 1
            return "", 0, True
        state_file = repo_root / ".vibe" / "STATE.md"
        if not state_file.is_file():
            state_file = target_dir / ".vibe" / "STATE.md"
        if not state_file.is_file():
            return "(no .vibe/STATE.md found)", 0, True
        content = vc.read_text_safe(state_file) or ""
        return content.strip(), len(content), True

    if kind == "memory":
        argv = [
            "recall",
            step["query"],
            str(target_dir),
            "--budget",
            str(max(40, min(320, step_budget))),
        ]
        rc, out, err = _run_module_inprocess("vibe_memory", argv)
        body, raw_c = _strip_footers(out)
        # Estimate raw chars from project lessons file if footer absent
        if raw_c is None:
            lessons_file = repo_root / ".vibe" / "LESSONS.jsonl"
            try:
                raw_c = lessons_file.stat().st_size if lessons_file.is_file() else len(body)
            except OSError:
                raw_c = len(body)
        if not body and err.strip():
            return "[error] {}".format(err.strip().splitlines()[0]), raw_c or 0, False
        if not body:
            return "(no matching lessons/invariants)", raw_c or 0, True
        return body, raw_c or 0, rc == 0

    return "[error] unsupported step kind: {}".format(kind), 0, False


def _execute_audit_step(
    step: Dict[str, Any],
    target_dir: Path,
    step_budget: int,
    raw_cache: Dict[str, int],
) -> Tuple[str, int, bool]:
    """Run vibe_audit gracefully if present, or emit a crisp skip notice."""
    audit_path = SCRIPTS_DIR / "vibe_audit.py"
    if not audit_path.is_file():
        return "(vibe_audit unavailable — skipped)", 0, True

    argv: List[str] = [str(target_dir)]
    extra_arg = step.get("arg", "")
    if extra_arg:
        argv.extend(extra_arg.split())

    # Dynamically detect optional flags supported by vibe_audit if available
    try:
        mod = importlib.import_module("vibe_audit")
        builder = getattr(mod, "build_arg_parser", None) or getattr(mod, "build_parser", None)
        if callable(builder):
            parser = builder()
            opt_strings: Set[str] = set()
            for act in getattr(parser, "_actions", []):
                opt_strings.update(getattr(act, "option_strings", []))
            if "--budget" in opt_strings:
                argv.extend(["--budget", str(max(100, step_budget))])
            if "--no-telemetry" in opt_strings:
                argv.append("--no-telemetry")
    except Exception:
        pass

    rc, out, err = _run_module_inprocess("vibe_audit", argv)
    body, raw_c = _strip_footers(out)
    if not body and err.strip():
        return "(vibe_audit failed: {})".format(err.strip().splitlines()[0]), raw_c or 0, False
    if not body:
        body = "(vibe_audit: 0 findings)"
    return body, raw_c or _estimate_repo_raw_chars(target_dir, raw_cache), rc == 0


# ---------------------------------------------------------------------------
# Strict Total Budget Enforcement & Assembly
# ---------------------------------------------------------------------------

def _trim_body_to_chars(body: str, max_chars: int, budget_tok: int) -> str:
    """Trim a step body at line boundaries to fit within max_chars."""
    if len(body) <= max_chars:
        return body
    marker = "... (trimmed to fit --budget {})".format(budget_tok)
    if max_chars <= len(marker) + 8:
        return marker[:max(1, max_chars)]
    keep_limit = max_chars - len(marker) - 1
    lines = body.splitlines()
    kept: List[str] = []
    acc = 0
    for ln in lines:
        add = len(ln) + (1 if kept else 0)
        if acc + add > keep_limit:
            if not kept:
                kept.append(ln[:keep_limit])
            break
        kept.append(ln)
        acc += add
    kept.append(marker)
    return "\n".join(kept)


def _assemble_and_enforce_budget(
    header_line: str,
    sections: List[Tuple[str, str]],
    total_budget: int,
    footer_reserve_tok: int = 22,
) -> str:
    """Combine header + step sections and strictly enforce total_budget tokens."""
    max_body_chars = max(80, (total_budget - footer_reserve_tok) * 4)

    def _render(items: List[Tuple[str, str]]) -> str:
        parts = [header_line]
        for label, body in items:
            if not body.strip():
                continue
            parts.append("{}\n{}".format(label, body.rstrip()))
        return "\n\n".join(parts)

    items = [(lbl, txt) for lbl, txt in sections if txt.strip()]
    rendered = _render(items)
    if len(rendered) <= max_body_chars:
        return rendered

    # Iteratively trim the largest step body until strictly under ceiling
    for _ in range(len(items) * 3 + 4):
        rendered = _render(items)
        excess = len(rendered) - max_body_chars
        if excess <= 0:
            break
        # Find the step with the longest body
        largest_idx = -1
        largest_len = 0
        for idx, (_lbl, txt) in enumerate(items):
            if len(txt) > largest_len:
                largest_len = len(txt)
                largest_idx = idx
        if largest_idx < 0 or largest_len <= 60:
            break
        lbl, txt = items[largest_idx]
        # Trim enough to close the excess, keeping at least a compact snippet
        new_cap = max(48, largest_len - excess - 16)
        new_txt = _trim_body_to_chars(txt, new_cap, total_budget)
        if len(new_txt) >= len(txt):
            # Force hard slice if marker prevented shrinking
            new_txt = txt[: max(32, largest_len - excess - 4)].rstrip() + "..."
        items[largest_idx] = (lbl, new_txt)

    rendered = _render(items)
    if len(rendered) > max_body_chars:
        marker = "\n... (trimmed to fit --budget {})".format(total_budget)
        cut = max(24, max_body_chars - len(marker))
        rendered = rendered[:cut].rstrip() + marker
    return rendered


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_batch.py",
        description="1-turn multi-engine local pipeline runner with unified budget & deduplication.",
    )
    p.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Target directory or repository root (default: .)",
    )
    p.add_argument(
        "--pipe",
        nargs="+",
        required=True,
        metavar="SPEC",
        help=(
            "Ordered step specs: context:<query>, map[:focus_dir], trace:<sym>[:depth], "
            "hotspots[:top], cycles, audit, slice:<target>, slice-min:<target>, "
            "search:<query>, search-defs:<query>, state, memory:<query>"
        ),
    )
    p.add_argument(
        "--budget",
        type=int,
        default=2000,
        help="Strict total output token budget across all steps (default: 2000)",
    )
    p.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip persisting combined token-savings telemetry",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    target_dir = Path(args.path).resolve()
    if not target_dir.exists():
        print("Error: path does not exist: {}".format(args.path), file=sys.stderr)
        return 2
    if target_dir.is_file():
        target_dir = target_dir.parent

    repo_root = vc.find_repo_root(target_dir)
    total_budget = max(120, int(args.budget))
    parsed_steps = [parse_step_spec(s) for s in args.pipe]

    # Reserve overhead for batch header, step dividers, and single combined footer
    n_steps = len(parsed_steps)
    overhead_tok = min(total_budget // 4, 30 + 14 * n_steps)
    content_budget = max(80, total_budget - overhead_tok)

    dedup = DedupTracker()
    raw_cache: Dict[str, int] = {}
    sections: List[Tuple[str, str]] = []
    total_raw_chars = 0
    used_tok = 0
    executed_steps = 0
    had_error = False

    for idx, step in enumerate(parsed_steps):
        rem_weight = sum(STEP_WEIGHTS.get(s["kind"], 1.0) for s in parsed_steps[idx:])
        cur_weight = STEP_WEIGHTS.get(step["kind"], 1.0)
        rem_budget = max(60, content_budget - used_tok)
        step_budget = max(60, int(round(rem_budget * (cur_weight / max(0.1, rem_weight)))))

        raw_out, step_raw_chars, ok = _execute_step(
            step=step,
            target_dir=target_dir,
            repo_root=repo_root,
            step_budget=step_budget,
            dedup=dedup,
            raw_cache=raw_cache,
        )
        executed_steps += 1
        if not ok:
            had_error = True
        total_raw_chars += max(0, step_raw_chars)

        deduped_out = dedup.filter_step_output(step["kind"], raw_out)
        if not deduped_out:
            continue

        # Trim step locally if it vastly exceeded its proportional share (leaving slack)
        soft_cap_chars = max(240, int(step_budget * 4 * 1.15))
        if len(deduped_out) > soft_cap_chars and idx < n_steps - 1:
            deduped_out = _trim_body_to_chars(deduped_out, soft_cap_chars, total_budget)

        used_tok += vc.estimate_tokens(deduped_out)
        label = "--- [{}/{}: {}] ---".format(idx + 1, n_steps, step["raw"])
        sections.append((label, deduped_out))

    dedup_note = " | {} deduped".format(dedup.deduped_items) if dedup.deduped_items else ""
    header = "# VIBE BATCH ({} | {} step{} | budget {} tok{})".format(
        target_dir.name or str(target_dir),
        executed_steps,
        "s" if executed_steps != 1 else "",
        total_budget,
        dedup_note,
    )

    body_text = _assemble_and_enforce_budget(
        header_line=header,
        sections=sections,
        total_budget=total_budget,
        footer_reserve_tok=24,
    )

    # Every step reads from the same repo: the honest raw baseline is the union of
    # what the steps could have read, i.e. capped at one full read of the repo
    # (summing per-step repo sizes double/triple-counted the same files).
    repo_cap = _estimate_repo_raw_chars(target_dir, raw_cache)
    if repo_cap > 0:
        total_raw_chars = min(total_raw_chars, repo_cap)
    effective_raw_chars = max(total_raw_chars, len(body_text))
    step_kinds_summary = ",".join(s["kind"] for s in parsed_steps)
    stats = vc.record_telemetry(
        "vibe_batch",
        effective_raw_chars,
        len(body_text),
        root=repo_root,
        detail="{} ({} steps)".format(step_kinds_summary, executed_steps),
        persist=not args.no_telemetry,
    )
    extra = "{} step{} in 1 turn".format(executed_steps, "s" if executed_steps != 1 else "")
    footer = vc.format_savings_footer(stats, extra=extra)

    print(body_text)
    print(footer)
    return 1 if (had_error and not sections) else 0


if __name__ == "__main__":
    raise SystemExit(main())
