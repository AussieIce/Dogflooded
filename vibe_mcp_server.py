#!/usr/bin/env python3
"""Dogflooded v1.9.0 — Persistent Local MCP Server (Python 3.10+ stdlib only).

Exposes 6 high-ROI native MCP tools backed by the single-source-of-truth engines
in scripts/, with:
  - Strict binary/UTF-8 JSON-RPC 2.0 over stdio (auto-detects newline-delimited
    MCP stdio OR LSP Content-Length header framing).
  - Hard OS fd-1 isolation so sibling scripts or child processes can NEVER
    corrupt the JSON-RPC wire.
  - Persistent in-RAM hot AST/symbol/audit cache (_HOT_INDEX) keyed by fast
    (mtime_ns, size) repo fingerprints for <15ms warm orientations & slices.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import difflib
import hashlib
import importlib
import io
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Set, Tuple

SERVER_NAME = "dogflooded"
SERVER_VERSION = "1.9.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS: Tuple[str, ...] = ("2024-11-05", "2025-03-26", "2025-06-18")

# ---------------------------------------------------------------------------
# Locate Dogflooded Single-Source-of-Truth Scripts Directory
# ---------------------------------------------------------------------------

def _resolve_scripts_dir() -> Path:
    env_dir = os.environ.get("VIBE_SCRIPTS_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser()
        if p.is_dir():
            return p
    here = Path(__file__).resolve().parent
    candidates = [
        here / "scripts",
        Path.home() / ".gemini" / "config" / "skills" / "dogflooded" / "scripts",
        Path.home() / ".claude" / "skills" / "dogflooded" / "scripts",
        Path.home() / ".codex" / "skills" / "dogflooded" / "scripts",
        here.parent.parent / "skills" / "dogflooded" / "scripts",
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return candidates[1]


SCRIPTS_DIR = _resolve_scripts_dir()
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

# ---------------------------------------------------------------------------
# Bulletproof Binary Stdio Isolation (set up before importing sibling scripts)
# ---------------------------------------------------------------------------

def _set_binary_mode_win32(fd: int) -> None:
    if os.name != "nt":
        return
    try:
        import msvcrt  # type: ignore
        msvcrt.setmode(fd, os.O_BINARY)
    except Exception:
        pass


_PROTO_IN: BinaryIO = sys.stdin.buffer
_PROTO_OUT: BinaryIO = sys.stdout.buffer
_STDIO_ISOLATED: bool = False


def _isolate_protocol_stdio() -> None:
    """Duplicate fd 1 for exclusive JSON-RPC output and shield fd 1 from noise."""
    global _PROTO_IN, _PROTO_OUT, _STDIO_ISOLATED
    if _STDIO_ISOLATED:
        return
    _set_binary_mode_win32(0)
    _set_binary_mode_win32(1)
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        saved_out_fd = os.dup(1)
        _set_binary_mode_win32(saved_out_fd)
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull_fd, 1)
        finally:
            os.close(devnull_fd)
        _PROTO_OUT = os.fdopen(saved_out_fd, "wb", buffering=0)
    except OSError:
        _PROTO_OUT = sys.stdout.buffer
    _PROTO_IN = sys.stdin.buffer
    sys.stdout = sys.stderr
    _STDIO_ISOLATED = True


# Import shared utilities safely
import vibe_common  # noqa: E402


def _noop_configure_stdio() -> None:
    return None


# ---------------------------------------------------------------------------
# Persistent In-RAM Hot Index Cache (extracted to scripts/vibe_mcp_cache.py)
# ---------------------------------------------------------------------------

from vibe_mcp_cache import (  # noqa: E402
    _HOT_AUDIT_CACHE,
    _HOT_DISK_VIEW,
    _HOT_FILE_SYMBOLS,
    _HOT_INDEX,
    _HOT_ORIENT_CACHE,
    _SESSION_SENT_HASHES,
    _clone_index_result,
    _compute_dir_fingerprint,
    _get_module,
    _install_hot_cache_hooks,
    _invalidate_repo_caches,
    _norm_key,
    _same_or_child,
)
from vibe_mcp_schemas import TOOL_DEFINITIONS  # noqa: E402


# ---------------------------------------------------------------------------
# In-Process Engine Execution Harness (Zero Stdout Leakage)
# ---------------------------------------------------------------------------

def _run_engine(module_name: str, argv: List[str]) -> Tuple[int, str, str]:
    """Invoke a vibe_* engine's main(argv) in-process with complete stdio capture."""
    _install_hot_cache_hooks()
    mod = _get_module(module_name)
    main_fn = getattr(mod, "main", None)
    if not callable(main_fn):
        return 1, "", "engine '{}' has no callable main()".format(module_name)

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    saved_stdin = sys.stdin
    rc = 0
    try:
        sys.stdin = io.StringIO("")
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            res = main_fn(argv)
            rc = int(res) if isinstance(res, int) else 0
    except SystemExit as exc:
        code = exc.code
        rc = int(code) if isinstance(code, int) else (0 if code is None else 1)
    except Exception as exc:
        err_buf.write("Error in {}: {}\n".format(module_name, exc))
        rc = 1
    finally:
        sys.stdin = saved_stdin

    return rc, out_buf.getvalue().strip(), err_buf.getvalue().strip()


def _combine_output(out_s: str, err_s: str, fallback: str = "") -> str:
    parts: List[str] = []
    if out_s:
        parts.append(out_s)
    if err_s:
        if not out_s:
            parts.append(err_s)
        elif err_s not in out_s:
            parts.append("[stderr]\n" + err_s)
    text = "\n".join(parts).strip()
    return text if text else fallback


def _as_bool(val: Any, default: bool) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    return bool(val)


def _as_int(val: Any, default: int, min_val: Optional[int] = None) -> int:
    try:
        num = int(val) if val is not None else default
    except (TypeError, ValueError):
        num = default
    if min_val is not None and num < min_val:
        return min_val
    return num


def _as_float(val: Any, default: float) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Tool Handlers (6 High-ROI Native Tools)
# ---------------------------------------------------------------------------

def _handle_vibe_orient(args: Dict[str, Any]) -> Tuple[str, bool]:
    path = str(args.get("path") or ".")
    query = str(args.get("query") or "").strip()
    trace_symbol = str(args.get("trace_symbol") or "").strip()
    depth = _as_int(args.get("depth"), 2, min_val=1)
    include_map = _as_bool(args.get("include_map"), False)
    include_hotspots = _as_bool(args.get("include_hotspots"), False)
    include_cycles = _as_bool(args.get("include_cycles"), True)
    include_audit = _as_bool(args.get("include_audit"), True)
    autopilot = _as_bool(args.get("autopilot"), False)
    compact_wire = _as_bool(args.get("compact_wire"), True)
    budget = _as_int(args.get("budget"), 1800, min_val=200)
    force_full = _as_bool(args.get("force_full"), False)

    if autopilot:
        if not query:
            return "Error: vibe_orient(autopilot=true) requires a task or symbol in 'query'.", True
        ap_argv = [query, path, "--budget", str(budget)]
        if not compact_wire:
            ap_argv.append("--no-compact")
        rc, out_s, err_s = _run_engine("vibe_autopilot", ap_argv)
        ap_text = _combine_output(out_s, err_s, "(no autopilot output)")
        if rc == 0:
            try:
                rkey = _norm_key(Path(path).expanduser().resolve())
                for ln in ap_text.splitlines():
                    if ln.startswith("=== ") and "| verbatim" in ln and "sha256=" in ln:
                        hdr_id = ln.split(" [", 1)[0]
                        sha12 = _extract_hdr_sha12(ln)
                        if sha12:
                            _record_session_dedup(f"{rkey}|SLICE_FULL|{hdr_id}", sha12)
            except OSError:
                pass
        return ap_text, rc != 0
    target_p = Path(path).expanduser().resolve()
    orient_ckey: Optional[Tuple[str, str]] = None
    orient_fp = ""
    args_sig = json.dumps(
        [query, trace_symbol, depth, include_map, include_hotspots, include_cycles, include_audit, compact_wire, budget],
        separators=(",", ":"),
    )
    if target_p.exists():
        orient_fp = _compute_dir_fingerprint(target_p, include_vibe_config=True)
        orient_ckey = (_norm_key(target_p), args_sig)
        cached = _HOT_ORIENT_CACHE.get(orient_ckey)
        if orient_fp and cached is not None and cached[0] == orient_fp:
            c_text, c_err = cached[1]
            if not c_err:
                c_sha = hashlib.sha256(c_text.encode("utf-8")).hexdigest()[:12]
                c_tok = vibe_common.estimate_tokens(c_text)
                okey = "{}|ORIENT|{}".format(_norm_key(target_p), args_sig)
                if not force_full and c_tok >= 80 and _session_dedup_hit(okey, c_sha, target_p):
                    return (
                        "[ALREADY IN SESSION CONTEXT: vibe_orient {} (-{:,} tok); force_full=true]".format(
                            c_sha, max(1, c_tok - 12)
                        ),
                        False,
                    )
                _record_session_dedup(okey, c_sha)
            return cached[1]

    if query and not any((trace_symbol, include_map, include_hotspots, include_cycles, include_audit)):
        rc, out_s, err_s = _run_engine("vibe_context", [query, path, "--budget", str(budget)])
        res = (_combine_output(out_s, err_s, "(empty context)"), rc != 0)
    elif include_map and not any((query, trace_symbol, include_hotspots, include_cycles, include_audit)):
        rc, out_s, err_s = _run_engine(
            "vibe_map", [path, "--budget", str(budget), "--depth", str(depth), "--deps"]
        )
        res = (_combine_output(out_s, err_s, "(empty map)"), rc != 0)
    else:
        pipe: List[str] = []
        if query:
            pipe.append("context:{}".format(query))
        if include_map or (not query and not trace_symbol and not include_hotspots):
            pipe.append("map")
        if trace_symbol:
            pipe.append("trace:{}:{}".format(trace_symbol, depth))
        if include_hotspots:
            pipe.append("hotspots")
        if include_cycles:
            pipe.append("cycles")
        if include_audit:
            pipe.append("audit")

        if not pipe:
            pipe = ["map"]

        rc, out_s, err_s = _run_engine("vibe_batch", [path, "--budget", str(budget), "--pipe"] + pipe)
        res = (_combine_output(out_s, err_s, "(no orientation output)"), rc != 0)

    if compact_wire and not res[1]:
        try:
            vsp = _get_module("vibe_split")
            comp_txt, comp_meta = vsp.compact_wire(res[0], min_savings=45)
            if comp_meta.get("saved_tokens", 0) >= 12:
                res = (comp_txt, False)
        except Exception:
            pass

    if orient_ckey is not None and orient_fp and not res[1]:
        if len(_HOT_ORIENT_CACHE) > 32:
            _HOT_ORIENT_CACHE.clear()
        _HOT_ORIENT_CACHE[orient_ckey] = (orient_fp, res)
    if not res[1] and target_p.exists():
        r_sha = hashlib.sha256(res[0].encode("utf-8")).hexdigest()[:12]
        r_tok = vibe_common.estimate_tokens(res[0])
        okey = "{}|ORIENT|{}".format(_norm_key(target_p), args_sig)
        if not force_full and r_tok >= 80 and _session_dedup_hit(okey, r_sha, target_p):
            return (
                "[ALREADY IN SESSION CONTEXT: vibe_orient {} (-{:,} tok); force_full=true]".format(
                    r_sha, max(1, r_tok - 12)
                ),
                False,
            )
        _record_session_dedup(okey, r_sha)
    return res


_SESSION_SENT_TS: Dict[str, float] = {}
_SESSION_EPOCH_MTIMES: Dict[str, int] = {}


def _session_dedup_ttl() -> float:
    try:
        return max(0.0, float(os.environ.get("VIBE_SESSION_DEDUP_TTL", "1200")))
    except ValueError:
        return 1200.0


def _sync_session_epoch(root_path: Optional[Path]) -> None:
    if root_path is None:
        return
    try:
        epoch_file = root_path / ".vibe" / ".session_epoch"
        if not epoch_file.is_file():
            return
        mt = epoch_file.stat().st_mtime_ns
        rkey = _norm_key(root_path)
        prev = _SESSION_EPOCH_MTIMES.get(rkey)
        if prev is not None and prev != mt:
            _SESSION_SENT_HASHES.clear()
            _SESSION_SENT_TS.clear()
            _SESSION_SENT_TEXTS.clear()
        _SESSION_EPOCH_MTIMES[rkey] = mt
    except OSError:
        return


def _session_dedup_hit(key: str, sha: str, root_path: Optional[Path] = None) -> bool:
    _sync_session_epoch(root_path)
    if _SESSION_SENT_HASHES.get(key) != sha:
        return False
    ts = _SESSION_SENT_TS.get(key)
    ttl = _session_dedup_ttl()
    if ts is not None and ttl > 0.0 and (time.monotonic() - ts) > ttl:
        _SESSION_SENT_HASHES.pop(key, None)
        _SESSION_SENT_TS.pop(key, None)
        return False
    return True


_SESSION_SENT_TEXTS: Dict[str, Tuple[str, str]] = {}


def _record_session_dedup(key: str, sha: str, body_text: Optional[str] = None) -> None:
    if len(_SESSION_SENT_HASHES) > 4096:
        _SESSION_SENT_HASHES.clear()
        _SESSION_SENT_TS.clear()
        _SESSION_SENT_TEXTS.clear()
    _SESSION_SENT_HASHES[key] = sha
    _SESSION_SENT_TS[key] = time.monotonic()
    if body_text is not None:
        if len(_SESSION_SENT_TEXTS) > 512:
            _SESSION_SENT_TEXTS.clear()
        _SESSION_SENT_TEXTS[key] = (sha, body_text)


def _extract_hdr_sha12(hdr: str) -> str:
    idx = hdr.find("sha256=")
    if idx < 0:
        return ""
    cand = hdr[idx + 7 : idx + 19]
    return cand if len(cand) == 12 else ""


def _build_slice_delta_receipt(
    hdr: str,
    old_sha: str,
    new_sha: str,
    old_body: str,
    new_body: str,
    context_lines: int = 2,
) -> Optional[Tuple[str, int]]:
    """Build a surgical unified hunk delta when a previously sliced symbol changed by <45%."""
    old_lines = old_body.splitlines()
    new_lines = new_body.splitlines()
    if len(new_lines) < 12 or old_lines == new_lines:
        return None
    sm = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    hunks: List[str] = []
    for group in sm.get_grouped_opcodes(n=context_lines):
        g_lines: List[str] = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for ln in new_lines[j1:j2]:
                    g_lines.append("  " + ln)
            else:
                if tag in ("replace", "delete"):
                    for ln in old_lines[i1:i2]:
                        g_lines.append("- " + ln)
                if tag in ("replace", "insert"):
                    for ln in new_lines[j1:j2]:
                        g_lines.append("+ " + ln)
        if g_lines:
            hunks.append("\n".join(g_lines))
    if not hunks:
        return None
    delta_body = "\n  ...\n".join(hunks)
    full_tok = vibe_common.estimate_tokens(new_body)
    delta_tok = vibe_common.estimate_tokens(delta_body) + 18
    saved = full_tok - delta_tok
    if saved < 40 or delta_tok > int(full_tok * 0.48):
        return None
    stub = "{}\n[DELTA FROM PREVIOUS SLICE {} -> {} (-{:,} tok); pass raw_unredacted=true or force_full=true for full body]\n{}".format(
        hdr, old_sha, new_sha, saved, delta_body
    )
    return stub, saved


def _dedup_slice_blocks(
    root_key: str,
    flags_sig: str,
    text: str,
    force_full: bool,
    root_path: Optional[Path] = None,
    is_full_mode: bool = False,
    max_total_tokens: int = 0,
    allow_delta: bool = False,
) -> str:
    """Session SHA-256 dedup (exact + subsumption + post-edit delta) and MCP spill-guard budgeting."""
    lines = text.splitlines()
    if not lines:
        return text
    footer_lines: List[str] = []
    if lines and lines[-1].startswith("[vibe:"):
        footer_lines = [lines.pop()]

    blocks: List[Tuple[str, List[str]]] = []
    cur_hdr = ""
    cur_body: List[str] = []
    for ln in lines:
        if ln.startswith("=== ") and ln.endswith(" ==="):
            if cur_hdr or cur_body:
                blocks.append((cur_hdr, cur_body))
            cur_hdr = ln
            cur_body = []
        else:
            cur_body.append(ln)
    if cur_hdr or cur_body:
        blocks.append((cur_hdr, cur_body))

    out_chunks: List[str] = []
    dedup_saved = 0
    delta_saved = 0
    spill_deferred = 0
    running_tok = 0
    emitted_full_blocks = 0

    for hdr, body_lines in blocks:
        while body_lines and body_lines[-1] == "":
            body_lines.pop()
        body_str = "\n".join(body_lines)
        if not hdr or "NOT FOUND" in hdr or "BLOCKED" in hdr or not body_str.strip():
            chunk = "\n".join([hdr] + body_lines) if hdr else body_str
            if chunk:
                out_chunks.append(chunk)
                running_tok += vibe_common.estimate_tokens(chunk)
            continue

        body_tok = vibe_common.estimate_tokens(body_str)
        body_sha = hashlib.sha256(body_str.encode("utf-8")).hexdigest()[:12]
        span_sha = _extract_hdr_sha12(hdr)
        hdr_id = hdr.split(" [", 1)[0]
        dkey = "{}|SLICE|{}|{}".format(root_key, hdr_id, flags_sig)
        full_key = "{}|SLICE_FULL|{}".format(root_key, hdr_id)

        if body_tok >= 45 and not force_full:
            exact_hit = _session_dedup_hit(dkey, body_sha, root_path)
            subsumed_hit = (
                (not exact_hit)
                and (not is_full_mode)
                and bool(span_sha)
                and _session_dedup_hit(full_key, span_sha, root_path)
            )
            if exact_hit or subsumed_hit:
                saved = max(1, body_tok - 10)
                dedup_saved += saved
                hdr_core = hdr[:-4] if hdr.endswith(" ===") else hdr
                stub = "{} | ALREADY IN SESSION CONTEXT (-{:,} tok; force_full=true)] ===".format(
                    hdr_core[:-1] if hdr_core.endswith("]") else hdr_core + " [",
                    saved,
                )
                out_chunks.append(stub)
                running_tok += vibe_common.estimate_tokens(stub)
                continue

            # Post-edit Incremental Delta Dedup when only a small hunk changed since last slice!
            if allow_delta and dkey in _SESSION_SENT_TEXTS:
                prev_sha, prev_body = _SESSION_SENT_TEXTS[dkey]
                ts_prev = _SESSION_SENT_TS.get(dkey)
                ttl = _session_dedup_ttl()
                if prev_sha != body_sha and (ts_prev is None or ttl <= 0.0 or (time.monotonic() - ts_prev) <= ttl):
                    delta_res = _build_slice_delta_receipt(
                        hdr, span_sha or prev_sha, span_sha or body_sha, prev_body, body_str
                    )
                    if delta_res is not None:
                        delta_stub, d_saved = delta_res
                        delta_saved += d_saved
                        _record_session_dedup(dkey, body_sha, body_text=body_str)
                        if is_full_mode and span_sha and "lines omitted; pass --max-lines" not in body_str:
                            _record_session_dedup(full_key, span_sha)
                        out_chunks.append(delta_stub)
                        running_tok += vibe_common.estimate_tokens(delta_stub)
                        continue

        full_chunk = "\n".join([hdr, body_str])
        chunk_tok = vibe_common.estimate_tokens(full_chunk)
        if (
            max_total_tokens > 0
            and not force_full
            and emitted_full_blocks >= 1
            and (running_tok + chunk_tok) > max_total_tokens
            and body_tok >= 80
        ):
            spill_deferred += 1
            target_hint = hdr_id[4:].strip() if hdr_id.startswith("=== ") else hdr_id
            defer_stub = "{}\n[DEFERRED BY SPILL-GUARD (~{:,} tok > {:,} budget): slice `{}` next or raise budget]".format(
                hdr, body_tok, max_total_tokens, target_hint
            )
            out_chunks.append(defer_stub)
            running_tok += vibe_common.estimate_tokens(defer_stub)
            continue

        if body_tok >= 45:
            _record_session_dedup(dkey, body_sha, body_text=body_str)
            if (
                is_full_mode
                and span_sha
                and "lines omitted; pass --max-lines" not in body_str
            ):
                _record_session_dedup(full_key, span_sha)

        out_chunks.append(full_chunk)
        running_tok += chunk_tok
        emitted_full_blocks += 1

    res = "\n\n".join(out_chunks)
    # Omit `[vibe: ...]` telemetry vanity footers on MCP responses to avoid burning 25-35 LLM prompt tokens per call!
    return res


def _handle_vibe_slice(args: Dict[str, Any]) -> Tuple[str, bool]:
    root = str(args.get("root") or ".")
    raw_targets = args.get("targets")
    targets: List[str] = []
    if isinstance(raw_targets, list):
        targets = [str(t).strip() for t in raw_targets if str(t).strip()]
    elif isinstance(raw_targets, str) and raw_targets.strip():
        targets = [raw_targets.strip()]

    search_query = str(args.get("search_query") or "").strip()
    raw_queries = args.get("search_queries")
    search_queries: List[str] = []
    if search_query:
        search_queries.append(search_query)
    if isinstance(raw_queries, list):
        for q in raw_queries:
            qs = str(q).strip()
            if qs and qs not in search_queries:
                search_queries.append(qs)
    elif isinstance(raw_queries, str) and raw_queries.strip():
        qs = raw_queries.strip()
        if qs not in search_queries:
            search_queries.append(qs)

    defs_only = _as_bool(args.get("defs_only"), False)
    with_imports = _as_bool(args.get("with_imports"), False)
    minify = _as_bool(args.get("minify"), False)
    skeleton = _as_bool(args.get("skeleton"), False)
    signatures_only = _as_bool(args.get("signatures_only"), False)
    numbered = _as_bool(args.get("numbered"), False)
    raw_unredacted = _as_bool(args.get("raw_unredacted"), False)
    force_full = _as_bool(args.get("force_full"), False)
    max_lines = _as_int(args.get("max_lines"), 160, min_val=10)
    budget = _as_int(args.get("budget"), 1200, min_val=100)

    if not targets and not search_queries:
        return "Error: provide at least one of 'targets' (e.g. ['src/app.py::fn']), 'search_query', or 'search_queries'.", True

    sections: List[str] = []
    had_err = False

    if targets:
        argv = ["--root", root, "--max-lines", str(max_lines)]
        if with_imports:
            argv.append("--with-imports")
        if minify:
            argv.append("--minify")
        if skeleton:
            argv.append("--skeleton")
        if signatures_only:
            argv.append("--signatures")
        if numbered:
            argv.append("--numbered")
        if raw_unredacted:
            argv.append("--raw-unredacted")
        argv.extend(targets)
        rc, out_s, err_s = _run_engine("vibe_slice", argv)
        if rc != 0:
            had_err = True
        slice_combined = _combine_output(out_s, err_s, "(empty slice)")
        try:
            root_resolved: Optional[Path] = Path(root).expanduser().resolve()
            rkey = _norm_key(root_resolved)
        except OSError:
            root_resolved = None
            rkey = root
        flags_sig = "{}{}{}{}{}{}{}".format(
            int(with_imports),
            int(minify),
            int(skeleton),
            int(signatures_only),
            int(numbered),
            int(raw_unredacted),
            max_lines,
        )
        is_full_mode = (not minify) and (not skeleton) and (not signatures_only)
        spill_budget = 0
        if len(targets) > 1 and not force_full:
            spill_budget = _as_int(args.get("budget"), 2200, min_val=200) if ("budget" in args and args.get("budget") is not None) else 2200
        allow_delta = (not raw_unredacted) and (not signatures_only)
        sections.append(
            _dedup_slice_blocks(
                rkey,
                flags_sig,
                slice_combined,
                force_full=force_full,
                root_path=root_resolved,
                is_full_mode=is_full_mode,
                max_total_tokens=spill_budget,
                allow_delta=allow_delta,
            )
        )

    if search_queries:
        # Fast <2ms in-RAM AST definition locator when defs_only=True (-81% tokens vs verbose text grep!)
        handled_fast_defs = False
        if defs_only:
            try:
                vmap = _get_module("vibe_map")
                rpath = Path(root).expanduser().resolve()
                records = vmap.load_or_build_index(rpath)[0]
                def_rows: List[str] = []
                for q in search_queries:
                    ql = q.lower()
                    q_hits: List[str] = []
                    for rec in records:
                        rel_p = rec.get("path", "")
                        for sym in rec.get("symbols", []):
                            for cand in [sym] + list(sym.get("children", [])):
                                nm = str(cand.get("name") or "")
                                qn = str(cand.get("qualname") or nm)
                                if ql == nm.lower() or ql == qn.lower() or ql in qn.lower():
                                    sig = str(cand.get("signature") or nm)
                                    if sig.startswith("("):
                                        sig = qn + sig
                                    q_hits.append(
                                        "{}::{} [L{}-{}] {} {}".format(
                                            rel_p, qn, cand.get("start", 1), cand.get("end", 1), cand.get("kind", "sym"), sig
                                        )
                                    )
                    if q_hits:
                        def_rows.extend(q_hits[:8])
                if def_rows:
                    sections.append("\n".join(def_rows))
                    handled_fast_defs = True
            except Exception:
                handled_fast_defs = False

        if not handled_fast_defs:
            per_q_budget = max(100, budget // len(search_queries))
            for q in search_queries:
                s_argv = [q, root, "--budget", str(per_q_budget)]
                if defs_only:
                    s_argv.append("--defs")
                rc, out_s, err_s = _run_engine("vibe_search", s_argv)
                if rc != 0:
                    had_err = True
                clean_s = "\n".join(ln for ln in _combine_output(out_s, err_s, "(no matches)").splitlines() if not ln.startswith("[vibe:"))
                sections.append(clean_s)

    return "\n\n".join(s for s in sections if s), had_err


def _handle_vibe_edit_and_ship(args: Dict[str, Any]) -> Tuple[str, bool]:
    path = str(args.get("path") or ".")
    edits = args.get("edits")
    codemod = args.get("codemod")
    undo_apply = _as_bool(args.get("undo_apply"), False)
    dry_run = _as_bool(args.get("dry_run"), False)
    rollback_on_block = _as_bool(args.get("rollback_on_block"), True)
    fast = _as_bool(args.get("fast"), True)
    targeted_tests = _as_bool(args.get("targeted_tests"), False)
    no_ship = _as_bool(args.get("no_ship"), False)
    modes = sum(1 for flag in (undo_apply, edits is not None, codemod is not None) if flag)
    if modes == 0:
        return "Error: provide one of 'edits', 'codemod', or 'undo_apply=true'.", True
    if modes > 1:
        return "Error: specify only one of 'edits', 'codemod', or 'undo_apply=true' per call.", True

    if undo_apply:
        rc, out_s, err_s = _run_engine("vibe_apply", ["undo", path])
        _invalidate_repo_caches(path)
        return _combine_output(out_s, err_s, "(undo complete)"), rc != 0

    if edits is not None:
        if not isinstance(edits, list) or not edits:
            return "Error: 'edits' must be a non-empty array of edit objects.", True
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", prefix="vibe_mcp_spec_", encoding="utf-8", delete=False
            ) as tf:
                json.dump({"edits": edits}, tf, ensure_ascii=False)
                tmp_path = tf.name

            argv = ["apply", path, "--spec", tmp_path]
            if dry_run:
                argv.append("--dry-run")
            if no_ship:
                argv.append("--no-ship")
            if fast:
                argv.append("--fast")
            if targeted_tests:
                argv.append("--targeted-tests")
            if rollback_on_block:
                argv.append("--rollback-on-block")
            rc, out_s, err_s = _run_engine("vibe_apply", argv)
            if not dry_run:
                _invalidate_repo_caches(path)
            return _combine_output(out_s, err_s, "(apply complete)"), rc != 0
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    # Codemod mode
    if not isinstance(codemod, dict):
        return "Error: 'codemod' must be an object with 'action'.", True
    action = str(codemod.get("action") or "").strip().lower()
    if action not in ("rename", "strip-debug", "replace", "undo"):
        return "Error: codemod.action must be one of rename|strip-debug|replace|undo.", True

    if action == "undo":
        rc, out_s, err_s = _run_engine("vibe_codemod", ["undo", path])
        _invalidate_repo_caches(path)
        return _combine_output(out_s, err_s, "(codemod undo complete)"), rc != 0

    cm_argv: List[str] = [action]
    if action == "rename":
        old_sym = str(codemod.get("old") or "").strip()
        new_sym = str(codemod.get("new") or "").strip()
        if not old_sym or not new_sym:
            return "Error: codemod rename requires non-empty 'old' and 'new'.", True
        cm_argv.extend([old_sym, new_sym, path])
    elif action == "replace":
        pattern = codemod.get("pattern")
        replacement = codemod.get("replacement")
        if not isinstance(pattern, str) or not pattern:
            return "Error: codemod replace requires non-empty string 'pattern'.", True
        if not isinstance(replacement, str):
            return "Error: codemod replace requires string 'replacement'.", True
        if _as_bool(codemod.get("regex"), False):
            cm_argv.append("--regex")
        cm_argv.extend([pattern, replacement, path])
    else:  # strip-debug
        cm_argv.append(path)

    for opt_key, flag in (("ext", "--ext"), ("include", "--include"), ("exclude", "--exclude"), ("files", "--files")):
        val = codemod.get(opt_key)
        if isinstance(val, list):
            val = ",".join(str(v).strip() for v in val if str(v).strip())
        if isinstance(val, str) and val.strip():
            cm_argv.extend([flag, val.strip()])

    # Default to dry-run preview unless codemod.apply=true is explicitly passed.
    should_apply = _as_bool(codemod.get("apply"), False) and (not dry_run)
    if should_apply:
        cm_argv.append("--apply")

    rc, out_s, err_s = _run_engine("vibe_codemod", cm_argv)
    if should_apply:
        _invalidate_repo_caches(path)

    combined = _combine_output(out_s, err_s, "(codemod complete)")
    if rc != 0 or not should_apply or no_ship:
        return combined, rc != 0

    ship_argv = [path]
    if fast:
        ship_argv.append("--fast")
    ship_rc, ship_out, ship_err = _run_engine("vibe_ship", ship_argv)
    ship_text = _combine_output(ship_out, ship_err, "(ship gate complete)")
    parts = [combined, "", ship_text]

    if ship_rc != 0 and rollback_on_block:
        u_rc, u_out, u_err = _run_engine("vibe_codemod", ["undo", path])
        _invalidate_repo_caches(path)
        u_text = _combine_output(u_out, u_err, "undo rc={}".format(u_rc))
        parts.append("\n[rollback] Ship BLOCKED — restored codemod snapshot:\n" + u_text)

    return "\n".join(parts).strip(), ship_rc != 0


def _handle_vibe_generate(args: Dict[str, Any]) -> Tuple[str, bool]:
    kind = str(args.get("kind") or "").strip().lower()
    target = str(args.get("target") or "").strip()
    theme = str(args.get("theme") or "obsidian").strip()
    mode = str(args.get("mode") or "both").strip()
    accent = str(args.get("accent") or "").strip()
    fmt = str(args.get("format") or "css").strip()
    blueprint = str(args.get("blueprint") or "react-app").strip()
    name = str(args.get("name") or "app").strip()
    framework = str(args.get("framework") or "auto").strip()
    overwrite = _as_bool(args.get("overwrite"), False)

    if kind not in ("design", "blueprint", "test_stub"):
        return "Error: 'kind' must be one of design|blueprint|test_stub.", True
    if not target:
        return "Error: 'target' is required (output file, target dir, or source file).", True

    if kind == "design":
        target_p = Path(target).expanduser()
        if target_p.exists() and not overwrite and fmt != "summary":
            return "Error: target already exists (pass overwrite=true to replace): {}".format(target), True
        argv = ["--theme", theme, "--mode", mode, "--format", fmt]
        if accent:
            argv.extend(["--accent", accent])
        if fmt != "summary":
            argv.extend(["--out", target])
        rc, out_s, err_s = _run_engine("vibe_design", argv)
        _invalidate_repo_caches(str(target_p.parent))
        return _combine_output(out_s, err_s, "(design generated)"), rc != 0

    if kind == "blueprint":
        argv = ["blueprint", blueprint, target, "--name", name, "--theme", theme]
        if overwrite:
            argv.append("--overwrite")
        rc, out_s, err_s = _run_engine("vibe_scaffold", argv)
        _invalidate_repo_caches(target)
        return _combine_output(out_s, err_s, "(blueprint generated)"), rc != 0

    # test_stub
    argv = ["test-stub", target, "--framework", framework]
    if overwrite:
        argv.append("--overwrite")
    rc, out_s, err_s = _run_engine("vibe_scaffold", argv)
    _invalidate_repo_caches(str(Path(target).expanduser().parent))
    return _combine_output(out_s, err_s, "(test stub generated)"), rc != 0


def _handle_vibe_run(args: Dict[str, Any]) -> Tuple[str, bool]:
    cmd = str(args.get("cmd") or "").strip()
    cwd = str(args.get("cwd") or args.get("path") or args.get("root") or ".")
    mode = str(args.get("mode") or "auto").strip()
    probe_url = str(args.get("probe_url") or "").strip()
    probe_api = str(args.get("probe_api") or "").strip()
    budget = _as_int(args.get("budget"), 900, min_val=100)
    timeout_s = _as_int(args.get("timeout"), 120, min_val=1)
    allow_remote = _as_bool(args.get("allow_remote"), False)

    if not cmd and not probe_url:
        return "Error: provide 'cmd' (shell command) and/or 'probe_url' (http/https URL).", True

    outputs: List[str] = []
    had_err = False

    if cmd:
        argv = ["--mode", mode, "--budget", str(budget), "--timeout", str(timeout_s), "--cwd", cwd, "--cmd", cmd]
        rc, out_s, err_s = _run_engine("vibe_run", argv)
        outputs.append(_combine_output(out_s, err_s, "(exit {})".format(rc)))
        if rc != 0:
            had_err = True

    if probe_url and (not cmd or not had_err):
        p_argv = [probe_url]
        if probe_api:
            p_argv.extend(["--api", probe_api])
        if allow_remote:
            p_argv.append("--allow-remote")
        p_rc, p_out, p_err = _run_engine("vibe_probe", p_argv)
        outputs.append(_combine_output(p_out, p_err, "(probe exit {})".format(p_rc)))
        if p_rc != 0:
            had_err = True

    return "\n\n".join(o for o in outputs if o), had_err


def _build_repo_snapshot(path_str: str) -> Tuple[str, bool]:
    """Build an ultra-compact repo snapshot: hot AST index refresh + state + diff."""
    _install_hot_cache_hooks()
    target = Path(path_str).expanduser().resolve()
    if not target.exists():
        return "Error: path does not exist: {}".format(path_str), True
    scan_dir = target.parent if target.is_file() else target
    repo_root = vibe_common.find_repo_root(scan_dir)

    vm = _get_module("vibe_map")
    records, dep_graph, meta = vm.load_or_build_index(scan_dir, persist=True)
    raw_tok = vibe_common.estimate_tokens_from_chars(int(meta.get("raw_chars", 0)))
    total_syms = sum(len(r.get("symbols", [])) for r in records)
    fp = _compute_dir_fingerprint(scan_dir)[:12]

    lines: List[str] = [
        "# SNAPSHOT: {} (fp={} | {} files | {} syms | ~{:,} raw tok | ram_hit={})".format(
            repo_root.name,
            fp,
            len(records),
            total_syms,
            raw_tok,
            bool(meta.get("ram_cache_hit", False)),
        )
    ]

    # Compact working-state summary if present
    state_file = repo_root / ".vibe" / "STATE.md"
    if state_file.is_file():
        _, st_out, _ = _run_engine("vibe_state", ["show", str(repo_root)])
        if st_out:
            lines.append(st_out)

    # Compact semantic diff summary
    _, diff_out, _ = _run_engine("vibe_diff", [str(scan_dir), "--budget", "600", "--no-telemetry"])
    if diff_out:
        lines.append(diff_out)

    return "\n".join(lines).strip(), False


def _build_token_tree(path_str: str, top_n: int = 25) -> Tuple[str, bool]:
    """Repomix-inspired token-count tree: rank largest directories and files by estimated tokens."""
    root = Path(path_str).expanduser().resolve()
    if not root.exists():
        return "Error: path does not exist: {}".format(path_str), True
    if root.is_file():
        root = root.parent

    file_rows: List[Tuple[int, str]] = []
    dir_totals: Dict[str, Tuple[int, int]] = {}  # dir -> (tokens, count)
    total_tok = 0

    for fp in vibe_common.iter_source_files(root):
        try:
            size = fp.stat().st_size
        except OSError:
            continue
        tok = max(1, int(round(size / 3.7))) if size > 0 else 0
        rel = vibe_common.rel_posix(fp, root)
        file_rows.append((tok, rel))
        total_tok += tok
        top_dir = rel.split("/", 1)[0] + "/" if "/" in rel else "./"
        prev_tok, prev_cnt = dir_totals.get(top_dir, (0, 0))
        dir_totals[top_dir] = (prev_tok + tok, prev_cnt + 1)

    if not file_rows:
        return "# TOKEN TREE: {} (0 source files)".format(root.name or str(root)), False

    file_rows.sort(key=lambda x: (-x[0], x[1]))
    dir_rows = sorted(dir_totals.items(), key=lambda kv: (-kv[1][0], kv[0]))

    lines = [
        "# TOKEN TREE: {} ({} files | ~{:,} tok total)".format(
            root.name or str(root), len(file_rows), total_tok
        ),
        "## Top Directories",
    ]
    for dname, (dtok, dcnt) in dir_rows[:10]:
        pct = (100.0 * dtok / total_tok) if total_tok else 0.0
        lines.append("  {:<28s} {:>8,d} tok ({:>4.1f}% | {} files)".format(dname, dtok, pct, dcnt))

    lines.append("## Top Files ([SLICE] = >1,500 tok, use vibe_slice instead of reading whole)")
    for ftok, rel in file_rows[: max(5, top_n)]:
        pct = (100.0 * ftok / total_tok) if total_tok else 0.0
        tag = " [SLICE]" if ftok >= 1500 else ""
        lines.append("  {:<42s} {:>8,d} tok ({:>4.1f}%){}".format(rel, ftok, pct, tag))

    if len(file_rows) > top_n:
        lines.append("  ... ({} smaller files omitted)".format(len(file_rows) - top_n))

    return "\n".join(lines), False


def _handle_vibe_ship(args: Dict[str, Any]) -> Tuple[str, bool]:
    path = str(args.get("path") or ".")
    action = str(args.get("action") or "ship").strip().lower()
    fast = _as_bool(args.get("fast"), True)
    force = _as_bool(args.get("force"), False)
    price_in = _as_float(args.get("price_in"), 3.0)
    query = str(args.get("query") or "").strip()
    symptom = str(args.get("symptom") or "").strip()
    cause = str(args.get("cause") or "").strip()
    rule = str(args.get("rule") or "").strip()
    tags = str(args.get("tags") or "").strip()
    done = str(args.get("done") or "").strip()
    decision = str(args.get("decision") or "").strip()

    if action == "ship":
        argv = [path, "--price-in", "{:.4f}".format(price_in)]
        if fast:
            argv.append("--fast")
        if force:
            argv.append("--force")
        rc, out_s, err_s = _run_engine("vibe_ship", argv)
        return _combine_output(out_s, err_s, "(ship complete)"), rc != 0

    if action == "diff":
        rc, out_s, err_s = _run_engine("vibe_diff", [path])
        return _combine_output(out_s, err_s, "(clean)"), rc != 0

    if action == "snapshot":
        return _build_repo_snapshot(path)

    if action == "token_tree":
        return _build_token_tree(path)

    if action == "session_audit":
        rc, out_s, err_s = _run_engine("vibe_session_audit", [path])
        return _combine_output(out_s, err_s, "(session audit complete)"), rc != 0

    if action == "filter_payload":
        vaf = _get_module("vibe_app_filter")
        valid_apps = ("auto",) + tuple(getattr(vaf, "SUPPORTED_APPS", ("generic",)))
        app_hint = tags.split(",")[0].strip().lower() if tags else "auto"
        if app_hint not in valid_apps:
            app_hint = "auto"
        rc, out_s, err_s = _run_engine("vibe_app_filter", [path, "--app", app_hint])
        return _combine_output(out_s, err_s, "(filtered empty)"), rc != 0

    if action == "ground":
        if not query:
            return "Error: ground requires 'query' (symbol, file::symbol, or question).", True
        rc, out_s, err_s = _run_engine("vibe_ground", [query, path, "--budget", "450"])
        return _combine_output(out_s, err_s, "(no grounding output)"), rc != 0

    if action == "verify_answer":
        if not query:
            return "Error: verify_answer requires draft answer markdown in 'query'.", True
        _rc, out_s, err_s = _run_engine("vibe_ground", [query, path, "--verify"])
        return _combine_output(out_s, err_s, "(verification empty)"), False

    if action == "meter":
        rc, out_s, err_s = _run_engine("vibe_state", ["meter", path, "--price-in", "{:.4f}".format(price_in)])
        return _combine_output(out_s, err_s, "(no telemetry yet)"), rc != 0

    if action == "handoff":
        rc, out_s, err_s = _run_engine("vibe_state", ["handoff", path, "--price-in", "{:.4f}".format(price_in)])
        return _combine_output(out_s, err_s, "(empty handoff)"), rc != 0

    if action == "autopilot":
        if not query:
            return "Error: autopilot requires a task description or symbol in 'query'.", True
        rc, out_s, err_s = _run_engine("vibe_autopilot", [query, path, "--budget", "1200"])
        return _combine_output(out_s, err_s, "(no autopilot output)"), rc != 0

    if action == "dsl":
        if not query:
            return "Error: dsl requires a VibeDSL script in 'query'.", True
        rc, out_s, err_s = _run_engine("vibe_dsl", [query, path])
        _invalidate_repo_caches(path)
        return _combine_output(out_s, err_s, "(dsl complete)"), rc != 0

    if action == "compact":
        cleared = len(_SESSION_SENT_HASHES)
        _SESSION_SENT_HASHES.clear()
        _SESSION_SENT_TS.clear()
        _SESSION_SENT_TEXTS.clear()
        rc, out_s, err_s = _run_engine("vibe_state", ["handoff", path, "--price-in", "{:.4f}".format(price_in)])
        body = _combine_output(out_s, err_s, "(empty handoff)")
        footer = "\n[compact: flushed {} session-dedup hash(es); ready for /compact]".format(cleared)
        return body + footer, rc != 0
    if action == "split_shard":
        rc, out_s, err_s = _run_engine("vibe_split", ["shard", path])
        return _combine_output(out_s, err_s, "(no shards)"), rc != 0

    if action == "split_experiment":
        rc, out_s, err_s = _run_engine(
            "vibe_split", ["experiment", path, "--price-in", "{:.4f}".format(price_in)]
        )
        return _combine_output(out_s, err_s, "(experiment complete)"), rc != 0

    if action == "memory_learn":
        if not (symptom and cause and rule):
            return "Error: memory_learn requires 'symptom', 'cause', and 'rule'.", True
        argv = ["learn", path, "--symptom", symptom, "--cause", cause, "--rule", rule]
        if tags:
            argv.extend(["--tags", tags])
        rc, out_s, err_s = _run_engine("vibe_memory", argv)
        _invalidate_repo_caches(path)
        return _combine_output(out_s, err_s, "(lesson saved)"), rc != 0

    if action == "memory_invariant":
        if not rule:
            return "Error: memory_invariant requires 'rule'.", True
        argv = ["invariant", path, "--rule", rule]
        if tags:
            argv.extend(["--tags", tags])
        rc, out_s, err_s = _run_engine("vibe_memory", argv)
        _invalidate_repo_caches(path)
        return _combine_output(out_s, err_s, "(invariant saved)"), rc != 0

    if action == "memory_recall":
        if not query:
            return "Error: memory_recall requires 'query'.", True
        rc, out_s, err_s = _run_engine("vibe_memory", ["recall", query, path])
        return _combine_output(out_s, err_s, "(no matching lessons)"), rc != 0

    if action == "state_note":
        if not (done or decision):
            return "Error: state_note requires at least one of 'done' or 'decision'.", True
        argv = ["note", path]
        if done:
            argv.extend(["--done", done])
        if decision:
            argv.extend(["--decision", decision])
        rc, out_s, err_s = _run_engine("vibe_state", argv)
        _invalidate_repo_caches(path)
        return _combine_output(out_s, err_s, "(state updated)"), rc != 0

    return "Error: unknown action {!r}.".format(action), True


TOOL_HANDLERS: Dict[str, Callable[[Dict[str, Any]], Tuple[str, bool]]] = {
    "vibe_orient": _handle_vibe_orient,
    "vibe_slice": _handle_vibe_slice,
    "vibe_edit_and_ship": _handle_vibe_edit_and_ship,
    "vibe_generate": _handle_vibe_generate,
    "vibe_run": _handle_vibe_run,
    "vibe_ship": _handle_vibe_ship,
}


def _apply_global_mcp_shield(tool_name: str, tool_args: Dict[str, Any], text: str) -> str:
    """Keep MCP tool responses safely under the 10,240-byte host disk-spill ceiling."""
    if not text:
        return text
    try:
        max_bytes = int(os.environ.get("VIBE_MCP_MAX_BYTES", "9400"))
    except ValueError:
        max_bytes = 9400
    if max_bytes <= 0:
        return text
    if _as_bool(tool_args.get("force_full"), False):
        return text
    if tool_name == "vibe_slice" and _as_bool(tool_args.get("raw_unredacted"), False):
        raw_t = tool_args.get("targets")
        if isinstance(raw_t, str) or (isinstance(raw_t, list) and len(raw_t) <= 1):
            return text

    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text

    # Pass 1: Try lossless @pN=... path-prefix wire compaction before truncating
    if not _as_bool(tool_args.get("raw_unredacted"), False):
        try:
            vsp = _get_module("vibe_split")
            comp_txt, _ = vsp.compact_wire(text, min_savings=25)
            if len(comp_txt.encode("utf-8")) <= max_bytes:
                return comp_txt
            text = comp_txt
        except Exception:
            pass

    lines = text.splitlines()
    footer = lines.pop() if (lines and lines[-1].startswith("[vibe:")) else ""
    notice = "[MCP SPILL-SHIELD: response capped at ~{:,}B to prevent >10KB host disk spill; pass force_full=true or slice narrower targets]".format(
        max_bytes
    )
    reserve = len(notice.encode("utf-8")) + (len(footer.encode("utf-8")) + 2 if footer else 2) + 8
    budget_b = max(512, max_bytes - reserve)

    kept: List[str] = []
    used_b = 0
    for ln in lines:
        lb = len(ln.encode("utf-8")) + 1
        if used_b + lb > budget_b and kept:
            break
        kept.append(ln)
        used_b += lb

    kept.append(notice)
    if footer:
        kept.append(footer)
    return "\n".join(kept)
# TOOL_DEFINITIONS imported from scripts/vibe_mcp_schemas.py


# ---------------------------------------------------------------------------
# Strict Dual-Framing JSON-RPC 2.0 Transport Loop
# ---------------------------------------------------------------------------

def _read_exact(stream: BinaryIO, n: int) -> Optional[bytes]:
    chunks: List[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class MCPServer:
    """Persistent stdio JSON-RPC 2.0 MCP server with auto-detected framing."""

    def __init__(self, in_stream: BinaryIO, out_stream: BinaryIO) -> None:
        self.in_stream = in_stream
        self.out_stream = out_stream
        self.framing: Optional[str] = None  # "jsonl" or "lsp"

    def _read_message(self) -> Tuple[Optional[str], Optional[bytes]]:
        """Read next raw JSON message payload. Returns (mode, payload_bytes) or (None, None) on EOF."""
        while True:
            line = self.in_stream.readline()
            if not line:
                return None, None
            stripped = line.strip()
            if not stripped:
                continue

            low = stripped.lower()
            if low.startswith(b"content-length:") or low.startswith(b"content-type:"):
                if self.framing is None:
                    self.framing = "lsp"
                headers: Dict[str, str] = {}
                cur_line = stripped
                while True:
                    if b":" in cur_line:
                        k_b, v_b = cur_line.split(b":", 1)
                        headers[k_b.decode("ascii", "replace").strip().lower()] = (
                            v_b.decode("ascii", "replace").strip()
                        )
                    nxt = self.in_stream.readline()
                    if not nxt:
                        return None, None
                    if nxt in (b"\r\n", b"\n") or not nxt.strip():
                        break
                    cur_line = nxt.strip()

                cl_raw = headers.get("content-length", "")
                try:
                    length = int(cl_raw)
                except ValueError:
                    return "lsp", b""
                if length < 0:
                    return "lsp", b""
                body = _read_exact(self.in_stream, length)
                if body is None:
                    return None, None
                return "lsp", body

            if self.framing is None:
                self.framing = "jsonl"
            return "jsonl", stripped

    def _send_message(self, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if self.framing == "lsp":
            header = "Content-Length: {}\r\n\r\n".format(len(raw)).encode("ascii")
            self.out_stream.write(header + raw)
        else:
            self.out_stream.write(raw + b"\n")
        self.out_stream.flush()

    def _send_result(self, req_id: Any, result: Any) -> None:
        self._send_message({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _send_error(self, req_id: Any, code: int, message: str) -> None:
        self._send_message(
            {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
        )

    def _dispatch(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            self._send_error(None, -32600, "Invalid Request: expected JSON object")
            return

        has_id = "id" in msg
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params")

        if not isinstance(method, str):
            if has_id:
                self._send_error(req_id, -32600, "Invalid Request: missing method")
            return

        # Notifications (no id) require no response
        if not has_id or method.startswith("notifications/"):
            return

        if params is None:
            params = {}
        if not isinstance(params, dict):
            self._send_error(req_id, -32602, "Invalid params: expected object")
            return

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            if isinstance(client_proto, str) and client_proto.strip() in SUPPORTED_PROTOCOL_VERSIONS:
                proto_ver = client_proto.strip()
            else:
                proto_ver = DEFAULT_PROTOCOL_VERSION
            self._send_result(
                req_id,
                {
                    "protocolVersion": proto_ver,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            )
            return

        if method == "ping":
            self._send_result(req_id, {})
            return

        if method == "tools/list":
            self._send_result(req_id, {"tools": TOOL_DEFINITIONS})
            return

        if method == "resources/list":
            self._send_result(req_id, {"resources": []})
            return

        if method == "prompts/list":
            self._send_result(req_id, {"prompts": []})
            return

        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments")
            if not isinstance(tool_name, str) or tool_name not in TOOL_HANDLERS:
                self._send_error(req_id, -32602, "Unknown tool: {!r}".format(tool_name))
                return
            if tool_args is None:
                tool_args = {}
            if not isinstance(tool_args, dict):
                self._send_error(req_id, -32602, "Tool arguments must be a JSON object")
                return

            handler = TOOL_HANDLERS[tool_name]
            try:
                text, is_err = handler(tool_args)
            except Exception as exc:
                tb = traceback.format_exc(limit=3).strip()
                text = "Internal tool error in {}: {}\n{}".format(tool_name, exc, tb)
                is_err = True
            if not is_err:
                text = _apply_global_mcp_shield(tool_name, tool_args, text)

            self._send_result(
                req_id,
                {
                    "content": [{"type": "text", "text": text}],
                    "isError": bool(is_err),
                },
            )
            return
        self._send_error(req_id, -32601, "Method not found: {}".format(method))

    def serve_forever(self) -> int:
        while True:
            mode, body = self._read_message()
            if mode is None or body is None:
                return 0
            if not body:
                self._send_error(None, -32700, "Parse error: empty message")
                continue
            try:
                msg = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_error(None, -32700, "Parse error: {}".format(exc))
                continue
            self._dispatch(msg)


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vibe_mcp_server.py",
        description="Dogflooded persistent local MCP JSON-RPC 2.0 server (stdio).",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print server name/version and exit.",
    )
    args = parser.parse_args(argv)

    if args.version:
        vibe_common.configure_stdio()
        print("{} {} (scripts={})".format(SERVER_NAME, SERVER_VERSION, SCRIPTS_DIR))
        return 0

    _isolate_protocol_stdio()
    vibe_common.configure_stdio()
    vibe_common.configure_stdio = _noop_configure_stdio  # type: ignore

    if not SCRIPTS_DIR.is_dir():
        sys.stderr.write("[vibe-mcp] scripts dir not found: {}\n".format(SCRIPTS_DIR))
        return 1

    server = MCPServer(_PROTO_IN, _PROTO_OUT)
    try:
        return server.serve_forever()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
