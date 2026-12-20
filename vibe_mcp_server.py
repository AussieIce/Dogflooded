#!/usr/bin/env python3
"""Vibe Overdrive v6.1 — Persistent Local MCP Server (Python 3.8+ stdlib only).

Exposes 6 high-ROI native MCP tools backed by the single-source-of-truth engines
in ~/.gemini/config/skills/vibe-overdrive/scripts, with:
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
import hashlib
import importlib
import io
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Set, Tuple

SERVER_NAME = "vibe-overdrive"
SERVER_VERSION = "6.1.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS: Tuple[str, ...] = ("2024-11-05", "2025-03-26", "2025-06-18")

# ---------------------------------------------------------------------------
# Locate Vibe Overdrive Single-Source-of-Truth Scripts Directory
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
        Path.home() / ".gemini" / "config" / "skills" / "vibe-overdrive" / "scripts",
        Path.home() / ".claude" / "skills" / "vibe-overdrive" / "scripts",
        Path.home() / ".codex" / "skills" / "vibe-overdrive" / "scripts",
        here.parent.parent / "skills" / "vibe-overdrive" / "scripts",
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
# Persistent In-RAM Hot Index Cache (_HOT_INDEX)
# ---------------------------------------------------------------------------

# Keyed by resolved repo/scan key -> (fingerprint, cached_payload)
_HOT_INDEX: Dict[str, Tuple[str, Any]] = {}
# Keyed by resolved file path -> ((mtime_ns, size, text_len, root_key), symbol_record)
_HOT_FILE_SYMBOLS: Dict[str, Tuple[Tuple[int, int, int, str], Dict[str, Any]]] = {}
# Keyed by resolved root path -> (fingerprint, index_json_dict)
_HOT_DISK_VIEW: Dict[str, Tuple[str, Dict[str, Any]]] = {}
# Keyed by (target_key, flags_key) -> (fingerprint, (rc, stdout, stderr))
_HOT_AUDIT_CACHE: Dict[Tuple[str, Tuple[str, ...]], Tuple[str, Tuple[int, str, str]]] = {}
# Keyed by (target_key, args_json) -> (full_state_fp, (text, is_err))
_HOT_ORIENT_CACHE: Dict[Tuple[str, str], Tuple[str, Tuple[str, bool]]] = {}

_MODULES_CACHE: Dict[str, Any] = {}
_HOOKS_INSTALLED: bool = False
_ORIG_LOAD_OR_BUILD: Optional[Callable[..., Any]] = None
_ORIG_LOAD_INDEX: Optional[Callable[..., Any]] = None
_ORIG_PARSE_FILE_SYMBOLS: Optional[Callable[..., Any]] = None
_ORIG_AUDIT_MAIN: Optional[Callable[..., Any]] = None


def _norm_key(p: Path) -> str:
    return os.path.normcase(os.path.normpath(str(p.resolve())))


def _compute_dir_fingerprint(
    scan_root: Path,
    include_exts: Optional[Set[str]] = None,
    max_depth: int = -1,
    include_vibe_config: bool = False,
) -> str:
    """Fast Win32/POSIX os.scandir fingerprint over source files using (mtime_ns, size)."""
    hasher = hashlib.md5()
    root_resolved = scan_root.resolve()

    if root_resolved.is_file():
        try:
            st = root_resolved.stat()
            mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
            hasher.update("{}|{}|{}\n".format(root_resolved.name, mtime_ns, st.st_size).encode("utf-8", "replace"))
        except OSError:
            return ""
        return hasher.hexdigest()

    norm_exts: Optional[Set[str]] = None
    if include_exts:
        norm_exts = {e.lower() if e.startswith(".") else "." + e.lower() for e in include_exts}

    entries_list: List[Tuple[str, int, int]] = []

    def _walk(cur_dir: str, rel_prefix: str, depth: int) -> None:
        try:
            it = os.scandir(cur_dir)
        except OSError:
            return
        with it:
            subdirs: List[Tuple[str, str]] = []
            for entry in it:
                name = entry.name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if vibe_common.should_ignore_dir(name):
                            continue
                        if max_depth < 0 or depth < max_depth:
                            next_rel = "{}/{}".format(rel_prefix, name) if rel_prefix else name
                            subdirs.append((entry.path, next_rel))
                    elif entry.is_file(follow_symlinks=False):
                        p = Path(entry.path)
                        if vibe_common.should_ignore_file(p):
                            continue
                        if norm_exts is not None and p.suffix.lower() not in norm_exts:
                            continue
                        st = entry.stat(follow_symlinks=False)
                        mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
                        rel_p = "{}/{}".format(rel_prefix, name) if rel_prefix else name
                        entries_list.append((rel_p, mtime_ns, st.st_size))
                except OSError:
                    continue
            subdirs.sort(key=lambda x: x[0])
            for s_path, s_rel in subdirs:
                _walk(s_path, s_rel, depth + 1)

    _walk(str(root_resolved), "", 0)
    entries_list.sort(key=lambda x: x[0])
    for rel_p, mtime_ns, size in entries_list:
        hasher.update("{}|{}|{}\n".format(rel_p, mtime_ns, size).encode("utf-8", "replace"))

    if include_vibe_config:
        vibe_dir = vibe_common.find_repo_root(root_resolved) / ".vibe"
        for meta_name in ("config.json", "STATE.md", "LESSONS.jsonl"):
            mpath = vibe_dir / meta_name
            if mpath.is_file():
                try:
                    mst = mpath.stat()
                    mm = getattr(mst, "st_mtime_ns", int(mst.st_mtime * 1e9))
                    hasher.update("META|{}|{}|{}\n".format(meta_name, mm, mst.st_size).encode("ascii"))
                except OSError:
                    pass

    return hasher.hexdigest()


def _clone_index_result(
    records: List[Dict[str, Any]],
    dep_graph: Dict[str, List[str]],
    meta: Dict[str, Any],
    ram_hit: bool,
) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]], Dict[str, Any]]:
    rec_copy = copy.deepcopy(records)
    dep_copy = {k: list(v) for k, v in dep_graph.items()}
    meta_copy = copy.deepcopy(meta)
    meta_copy["ram_cache_hit"] = ram_hit
    if ram_hit:
        meta_copy["cached"] = len(rec_copy)
        meta_copy["parsed"] = 0
        meta_copy["cache_hit"] = True
    return rec_copy, dep_copy, meta_copy


def _hot_load_or_build_index(
    root: Path,
    *,
    scan_root: Optional[Path] = None,
    include_exts: Optional[Set[str]] = None,
    max_depth: int = -1,
    persist: bool = False,
    index_root: Optional[Path] = None,
    use_cache: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]], Dict[str, Any]]:
    assert _ORIG_LOAD_OR_BUILD is not None
    root_resolved = root.resolve()
    actual_scan = (scan_root or root_resolved).resolve()
    exts_key = ",".join(sorted(include_exts)) if include_exts else "*"
    cache_key = "{}|{}|{}|{}".format(_norm_key(root_resolved), _norm_key(actual_scan), exts_key, max_depth)

    fp = _compute_dir_fingerprint(actual_scan, include_exts=include_exts, max_depth=max_depth)
    if use_cache and fp:
        cached = _HOT_INDEX.get(cache_key)
        if cached is not None and cached[0] == fp:
            records, dep_graph, meta = cached[1]
            if persist:
                idx_root = (index_root or vibe_common.find_repo_root(root_resolved)).resolve()
                idx_file = idx_root / ".vibe" / "index.json"
                if not idx_file.is_file():
                    try:
                        vm = _get_module("vibe_map")
                        vm.save_index(idx_root, records, base_root=root_resolved)
                    except OSError:
                        pass
            return _clone_index_result(records, dep_graph, meta, ram_hit=True)

    records, dep_graph, meta = _ORIG_LOAD_OR_BUILD(
        root,
        scan_root=scan_root,
        include_exts=include_exts,
        max_depth=max_depth,
        persist=persist,
        index_root=index_root,
        use_cache=use_cache,
    )
    if fp:
        _HOT_INDEX[cache_key] = (fp, (records, dep_graph, meta))
        if actual_scan == root_resolved and include_exts is None and max_depth < 0:
            vm = _get_module("vibe_map")
            payload = {
                "version": getattr(vm, "INDEX_VERSION", 2),
                "root": str(root_resolved),
                "base_root": str(root_resolved),
                "file_count": len(records),
                "files": {r["path"]: r for r in records},
            }
            _HOT_DISK_VIEW[_norm_key(root_resolved)] = (fp, payload)
    return _clone_index_result(records, dep_graph, meta, ram_hit=False)


def _hot_load_index(root: Path) -> Optional[Dict[str, Any]]:
    assert _ORIG_LOAD_INDEX is not None
    root_resolved = root.resolve()
    rk = _norm_key(root_resolved)
    cached = _HOT_DISK_VIEW.get(rk)
    if cached is not None:
        fp = _compute_dir_fingerprint(root_resolved)
        if fp and fp == cached[0]:
            return copy.deepcopy(cached[1])
    return _ORIG_LOAD_INDEX(root)


def _hot_parse_file_symbols(
    path: Path,
    root: Path,
    text: Optional[str] = None,
    stat_result: Any = None,
    node_ast: Optional[Dict[str, Any]] = None,
    allow_node_single: bool = True,
) -> Optional[Dict[str, Any]]:
    assert _ORIG_PARSE_FILE_SYMBOLS is not None
    if node_ast is not None:
        return _ORIG_PARSE_FILE_SYMBOLS(
            path,
            root,
            text=text,
            stat_result=stat_result,
            node_ast=node_ast,
            allow_node_single=allow_node_single,
        )
    try:
        st = stat_result if stat_result is not None else path.stat()
        mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
        size = int(st.st_size)
        fkey = _norm_key(path)
        rkey = _norm_key(root)
        tlen = len(text) if text is not None else -1
        sig = (mtime_ns, size, tlen, rkey)
        cached = _HOT_FILE_SYMBOLS.get(fkey)
        if cached is not None and cached[0] == sig:
            return copy.deepcopy(cached[1])
    except OSError:
        fkey = ""
        sig = (0, 0, -1, "")

    rec = _ORIG_PARSE_FILE_SYMBOLS(
        path,
        root,
        text=text,
        stat_result=stat_result,
        node_ast=node_ast,
        allow_node_single=allow_node_single,
    )
    if rec is not None and fkey:
        if len(_HOT_FILE_SYMBOLS) > 2048:
            _HOT_FILE_SYMBOLS.clear()
        _HOT_FILE_SYMBOLS[fkey] = (sig, copy.deepcopy(rec))
    return rec


def _extract_audit_target(argv: Optional[List[str]]) -> Tuple[Path, Tuple[str, ...], Optional[int]]:
    args_list = list(argv) if argv is not None else []
    target_str = "."
    flags: List[str] = []
    req_budget: Optional[int] = None
    skip_next = False
    next_is_budget = False
    value_flags = {"--budget", "--min-severity", "--ext", "--max-findings", "--format"}
    for tok in args_list:
        if next_is_budget:
            try:
                req_budget = int(tok)
            except ValueError:
                req_budget = None
            next_is_budget = False
            continue
        if skip_next:
            flags.append(tok)
            skip_next = False
            continue
        if tok == "--budget":
            next_is_budget = True
            continue
        if tok.startswith("--budget="):
            try:
                req_budget = int(tok.split("=", 1)[1])
            except ValueError:
                req_budget = None
            continue
        if tok.startswith("-"):
            flags.append(tok)
            if tok in value_flags:
                skip_next = True
        else:
            target_str = tok
    return Path(target_str).expanduser().resolve(), tuple(flags), req_budget


def _hot_audit_main(argv: Optional[List[str]] = None) -> int:
    assert _ORIG_AUDIT_MAIN is not None
    target_path, flags_key, req_budget = _extract_audit_target(argv)
    if target_path.exists():
        fp = _compute_dir_fingerprint(target_path, include_vibe_config=True)
        ckey = (_norm_key(target_path), flags_key)
        cached = _HOT_AUDIT_CACHE.get(ckey)
        if fp and cached is not None and cached[0] == fp:
            rc, out_s, err_s = cached[1]
            # Reuse cached audit whenever output fits within requested budget and wasn't truncated
            fits_budget = (
                req_budget is None
                or (
                    vibe_common.estimate_tokens(out_s) <= req_budget
                    and "omitted" not in out_s.lower()
                    and "truncated" not in out_s.lower()
                )
            )
            if fits_budget:
                if out_s:
                    sys.stdout.write(out_s)
                if err_s:
                    sys.stderr.write(err_s)
                return rc

        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = _ORIG_AUDIT_MAIN(argv)
        out_s = out_buf.getvalue()
        err_s = err_buf.getvalue()
        if fp:
            if len(_HOT_AUDIT_CACHE) > 64:
                _HOT_AUDIT_CACHE.clear()
            _HOT_AUDIT_CACHE[ckey] = (fp, (int(rc), out_s, err_s))
        if out_s:
            sys.stdout.write(out_s)
        if err_s:
            sys.stderr.write(err_s)
        return int(rc)
    return int(_ORIG_AUDIT_MAIN(argv))


def _install_hot_cache_hooks() -> None:
    """Install in-RAM hot cache hooks on vibe_map and vibe_audit once."""
    global _HOOKS_INSTALLED, _ORIG_LOAD_OR_BUILD, _ORIG_LOAD_INDEX
    global _ORIG_PARSE_FILE_SYMBOLS, _ORIG_AUDIT_MAIN
    if _HOOKS_INSTALLED:
        return
    vm = _get_module("vibe_map")
    _ORIG_LOAD_OR_BUILD = vm.load_or_build_index
    _ORIG_LOAD_INDEX = vm.load_index
    _ORIG_PARSE_FILE_SYMBOLS = vm.parse_file_symbols
    vm.load_or_build_index = _hot_load_or_build_index
    vm.load_index = _hot_load_index
    vm.parse_file_symbols = _hot_parse_file_symbols

    try:
        va = _get_module("vibe_audit")
        _ORIG_AUDIT_MAIN = va.main
        va.main = _hot_audit_main
    except Exception:
        pass
    _HOOKS_INSTALLED = True


def _same_or_child(path_key: str, base_key: str) -> bool:
    if path_key == base_key:
        return True
    sep = os.sep
    base_prefix = base_key if base_key.endswith(sep) else (base_key + sep)
    return path_key.startswith(base_prefix)


def _invalidate_repo_caches(path_str: str) -> None:
    """Proactively evict cached entries under path_str after disk mutations."""
    try:
        target = Path(path_str).expanduser().resolve()
        if target.is_file():
            target = target.parent
        prefix = _norm_key(target)
        repo_root = _norm_key(vibe_common.find_repo_root(target))
    except OSError:
        _HOT_INDEX.clear()
        _HOT_FILE_SYMBOLS.clear()
        _HOT_DISK_VIEW.clear()
        _HOT_AUDIT_CACHE.clear()
        _HOT_ORIENT_CACHE.clear()
        return

    def _overlaps(k: str) -> bool:
        return (
            _same_or_child(k, prefix)
            or _same_or_child(k, repo_root)
            or _same_or_child(prefix, k)
        )

    for k in list(_HOT_INDEX.keys()):
        parts = k.split("|", 2)
        k_root = parts[0] if len(parts) > 0 else k
        k_scan = parts[1] if len(parts) > 1 else k
        if _overlaps(k_root) or _overlaps(k_scan):
            _HOT_INDEX.pop(k, None)
    for k in list(_HOT_DISK_VIEW.keys()):
        if _overlaps(k):
            _HOT_DISK_VIEW.pop(k, None)
    for k in list(_HOT_FILE_SYMBOLS.keys()):
        if _same_or_child(k, prefix) or _same_or_child(k, repo_root):
            _HOT_FILE_SYMBOLS.pop(k, None)
    for ck in list(_HOT_AUDIT_CACHE.keys()):
        if _overlaps(ck[0]):
            _HOT_AUDIT_CACHE.pop(ck, None)
    for ok in list(_HOT_ORIENT_CACHE.keys()):
        if _overlaps(ok[0]):
            _HOT_ORIENT_CACHE.pop(ok, None)


def _get_module(name: str) -> Any:
    mod = _MODULES_CACHE.get(name)
    if mod is None:
        mod = importlib.import_module(name)
        _MODULES_CACHE[name] = mod
    return mod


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
    budget = _as_int(args.get("budget"), 1800, min_val=200)

    target_p = Path(path).expanduser().resolve()
    orient_ckey: Optional[Tuple[str, str]] = None
    orient_fp = ""
    if target_p.exists():
        orient_fp = _compute_dir_fingerprint(target_p, include_vibe_config=True)
        args_sig = json.dumps(
            [query, trace_symbol, depth, include_map, include_hotspots, include_cycles, include_audit, budget],
            separators=(",", ":"),
        )
        orient_ckey = (_norm_key(target_p), args_sig)
        cached = _HOT_ORIENT_CACHE.get(orient_ckey)
        if orient_fp and cached is not None and cached[0] == orient_fp:
            return cached[1]

    # Fast single-engine direct paths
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

    if orient_ckey is not None and orient_fp and not res[1]:
        if len(_HOT_ORIENT_CACHE) > 32:
            _HOT_ORIENT_CACHE.clear()
        _HOT_ORIENT_CACHE[orient_ckey] = (orient_fp, res)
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
    defs_only = _as_bool(args.get("defs_only"), False)
    with_imports = _as_bool(args.get("with_imports"), False)
    minify = _as_bool(args.get("minify"), False)
    raw_unredacted = _as_bool(args.get("raw_unredacted"), False)
    max_lines = _as_int(args.get("max_lines"), 160, min_val=10)
    budget = _as_int(args.get("budget"), 1200, min_val=100)

    if not targets and not search_query:
        return "Error: provide at least one of 'targets' (e.g. ['src/app.py::fn']) or 'search_query'.", True

    sections: List[str] = []
    had_err = False

    if targets:
        argv = ["--root", root, "--max-lines", str(max_lines)]
        if with_imports:
            argv.append("--with-imports")
        if minify:
            argv.append("--minify")
        if raw_unredacted:
            argv.append("--raw-unredacted")
        argv.extend(targets)
        rc, out_s, err_s = _run_engine("vibe_slice", argv)
        if rc != 0:
            had_err = True
        sections.append(_combine_output(out_s, err_s, "(empty slice)"))

    if search_query:
        s_argv = [search_query, root, "--budget", str(budget)]
        if defs_only:
            s_argv.append("--defs")
        rc, out_s, err_s = _run_engine("vibe_search", s_argv)
        if rc != 0:
            had_err = True
        sections.append(_combine_output(out_s, err_s, "(no matches)"))

    return "\n\n".join(s for s in sections if s), had_err


def _handle_vibe_edit_and_ship(args: Dict[str, Any]) -> Tuple[str, bool]:
    path = str(args.get("path") or ".")
    edits = args.get("edits")
    codemod = args.get("codemod")
    undo_apply = _as_bool(args.get("undo_apply"), False)
    dry_run = _as_bool(args.get("dry_run"), False)
    rollback_on_block = _as_bool(args.get("rollback_on_block"), True)
    fast = _as_bool(args.get("fast"), True)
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
    cwd = str(args.get("cwd") or ".")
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

    if action == "meter":
        rc, out_s, err_s = _run_engine("vibe_state", ["meter", path, "--price-in", "{:.4f}".format(price_in)])
        return _combine_output(out_s, err_s, "(no telemetry yet)"), rc != 0

    if action == "handoff":
        rc, out_s, err_s = _run_engine("vibe_state", ["handoff", path, "--price-in", "{:.4f}".format(price_in)])
        return _combine_output(out_s, err_s, "(empty handoff)"), rc != 0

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

# ---------------------------------------------------------------------------
# MCP Tool Definitions (Strictly 6 High-ROI Tools)
# ---------------------------------------------------------------------------

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "vibe_orient",
        "description": (
            "1-shot repo orientation with in-RAM AST indexing: ranked context pack, "
            "symbol map, call-graph trace, hotspots, circular imports, and CWE audit."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": ".", "description": "Repo or directory path."},
                "query": {"type": "string", "description": "Task/keyword query for ranked context pack."},
                "trace_symbol": {"type": "string", "description": "Symbol to trace callers/callees."},
                "depth": {"type": "integer", "default": 2, "minimum": 1, "description": "Trace or map depth."},
                "include_map": {"type": "boolean", "default": False, "description": "Include AST symbol map."},
                "include_hotspots": {"type": "boolean", "default": False, "description": "Include complexity hotspots."},
                "include_cycles": {"type": "boolean", "default": True, "description": "Check circular internal imports."},
                "include_audit": {"type": "boolean", "default": True, "description": "Run 17-class CWE/supply-chain audit."},
                "budget": {"type": "integer", "default": 1800, "minimum": 200, "description": "Max output token budget."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_slice",
        "description": (
            "Exact surgical symbol/line-range extractor or definition-first code search with "
            "secret redaction & injection tagging. Omit minify=true when preparing verbatim edit targets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "default": ".", "description": "Repo root for relative paths."},
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Targets like ['src/auth.py::verify', 'src/api.py:10-40'].",
                },
                "search_query": {"type": "string", "description": "Code search query (runs vibe_search)."},
                "defs_only": {"type": "boolean", "default": False, "description": "Match definitions only in search."},
                "with_imports": {"type": "boolean", "default": False, "description": "Prepend file import headers."},
                "minify": {
                    "type": "boolean",
                    "default": False,
                    "description": "Strip comments/blank runs; omit when preparing verbatim edit targets.",
                },
                "raw_unredacted": {
                    "type": "boolean",
                    "default": False,
                    "description": "Disable secret redaction and injection tagging for exact verbatim edit targets.",
                },
                "max_lines": {"type": "integer", "default": 160, "minimum": 10, "description": "Max lines per slice."},
                "budget": {"type": "integer", "default": 1200, "minimum": 100, "description": "Max token budget for search."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_edit_and_ship",
        "description": (
            "Atomic multi-file patch (target/replace, ops, write, delete) or token-safe scoped codemod "
            "(rename, strip-debug, replace, undo) + instant ship verification in ONE call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": ".", "description": "Project root directory."},
                "edits": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "vibe_apply edit objects ({file, target/replace | ops | write | delete}).",
                },
                "codemod": {
                    "type": "object",
                    "description": "Scoped refactor: {action: rename|strip-debug|replace|undo, old, new, pattern, replacement, regex, include, exclude, files, ext, apply}.",
                    "properties": {
                        "action": {"type": "string", "enum": ["rename", "strip-debug", "replace", "undo"]},
                        "old": {"type": "string"},
                        "new": {"type": "string"},
                        "pattern": {"type": "string"},
                        "replacement": {"type": "string"},
                        "regex": {"type": "boolean"},
                        "ext": {"type": "string"},
                        "include": {"type": "string"},
                        "exclude": {"type": "string"},
                        "files": {"type": "string"},
                        "apply": {"type": "boolean"},
                    },
                },
                "undo_apply": {"type": "boolean", "default": False, "description": "Restore last vibe_apply snapshot."},
                "dry_run": {"type": "boolean", "default": False, "description": "Validate/preview without writing."},
                "rollback_on_block": {"type": "boolean", "default": True, "description": "Auto-rollback if ship gate blocks."},
                "fast": {"type": "boolean", "default": True, "description": "Fast ship verify (syntax/type/lint)."},
                "no_ship": {"type": "boolean", "default": False, "description": "Skip post-edit ship gate."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_generate",
        "description": (
            "Zero-token deterministic generation directly to disk: WCAG 2.1 design token systems, "
            "production vertical-slice blueprints, or AST-derived adversarial test stubs."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["kind", "target"],
            "properties": {
                "kind": {"type": "string", "enum": ["design", "blueprint", "test_stub"], "description": "Generator kind."},
                "target": {"type": "string", "description": "Output file path (design), dir (blueprint), or source file (test_stub)."},
                "theme": {"type": "string", "default": "obsidian", "description": "Theme preset (obsidian|editorial|kinetic|botanical|brutalist|cyber|warm-minimal|aurora)."},
                "mode": {"type": "string", "default": "both", "description": "Color mode (dark|light|both)."},
                "accent": {"type": "string", "description": "Optional custom hex accent color."},
                "format": {"type": "string", "default": "css", "description": "Design format (css|tailwind|json|summary)."},
                "blueprint": {"type": "string", "default": "react-app", "description": "Blueprint template (react-app|python-cli|node-api)."},
                "name": {"type": "string", "default": "app", "description": "Project/package name for blueprint."},
                "framework": {"type": "string", "default": "auto", "description": "Test framework (auto|pytest|unittest|vitest)."},
                "overwrite": {"type": "boolean", "default": False, "description": "Overwrite existing files."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_run",
        "description": (
            "Compressed shell command execution (secret & prompt-injection scrubbed) "
            "or zero-token localhost HTTP/HTML/asset/API runtime smoke probe."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "Shell command to execute and compress."},
                "cwd": {"type": "string", "default": ".", "description": "Working directory for cmd."},
                "mode": {"type": "string", "default": "auto", "description": "Compression profile (auto|test|build|git|lint|install|raw)."},
                "probe_url": {"type": "string", "description": "Target http:// or https:// URL to smoke probe."},
                "probe_api": {"type": "string", "description": "Comma-separated API paths (e.g. '/health,/api/v1')."},
                "budget": {"type": "integer", "default": 900, "minimum": 100, "description": "Max output token budget."},
                "timeout": {"type": "integer", "default": 120, "minimum": 1, "description": "Kill cmd (and children) after N seconds."},
                "allow_remote": {"type": "boolean", "default": False, "description": "Allow probing non-local hosts."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_ship",
        "description": (
            "Unified ship gate, semantic diff/snapshot, token/$ meter, session handoff, "
            "AST token-splitting, Reflexion memory bank, and working-state notes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": ".", "description": "Repository or target path."},
                "action": {
                    "type": "string",
                    "default": "ship",
                    "enum": [
                        "ship",
                        "diff",
                        "snapshot",
                        "meter",
                        "handoff",
                        "split_shard",
                        "split_experiment",
                        "memory_learn",
                        "memory_invariant",
                        "memory_recall",
                        "state_note",
                    ],
                    "description": "Operation to run.",
                },
                "fast": {"type": "boolean", "default": True, "description": "Fast verify mode for ship."},
                "force": {"type": "boolean", "default": False, "description": "Bypass ship unchanged-repo cache."},
                "price_in": {"type": "number", "default": 3.0, "description": "Input USD per 1M tokens for meter/experiment."},
                "query": {"type": "string", "description": "Query string for memory_recall."},
                "symptom": {"type": "string", "description": "Bug symptom for memory_learn."},
                "cause": {"type": "string", "description": "Root cause for memory_learn."},
                "rule": {"type": "string", "description": "Prevention rule for memory_learn or memory_invariant."},
                "tags": {"type": "string", "description": "Comma-separated tags for memory entries."},
                "done": {"type": "string", "description": "Completed milestone for state_note."},
                "decision": {"type": "string", "description": "Architecture decision for state_note."},
            },
            "additionalProperties": False,
        },
    },
]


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
        description="Vibe Overdrive persistent local MCP JSON-RPC 2.0 server (stdio).",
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
