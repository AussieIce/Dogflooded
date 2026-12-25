#!/usr/bin/env python3
"""In-RAM hot index, symbol, and audit cache layer for vibe_mcp_server.

Extracted from vibe_mcp_server.py to keep the MCP transport/handlers lean while
preserving zero third-party dependencies (Python 3.10+ stdlib only).
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib
import io
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import vibe_common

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
# Session-level sent payload deduplication: dedup_key -> content_sha256_12
_SESSION_SENT_HASHES: Dict[str, str] = {}

_MODULES_CACHE: Dict[str, Any] = {}
_MODULE_MTIMES: Dict[str, int] = {}
_NON_RELOAD_MODULES: Set[str] = {"vibe_common", "vibe_map", "vibe_audit"}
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
        t_sig = hashlib.md5(text.encode("utf-8", "replace")).hexdigest() if text is not None else ""
        sig = (mtime_ns, size, t_sig, rkey)
        cached = _HOT_FILE_SYMBOLS.get(fkey)
        if cached is not None and cached[0] == sig:
            return copy.deepcopy(cached[1])
    except OSError:
        fkey = ""
        sig = (0, 0, "", "")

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
        _SESSION_SENT_HASHES.clear()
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
    for sk in list(_SESSION_SENT_HASHES.keys()):
        sk_root = sk.split("|", 1)[0]
        if _overlaps(sk_root):
            _SESSION_SENT_HASHES.pop(sk, None)


def _get_module(name: str) -> Any:
    mod = _MODULES_CACHE.get(name)
    if mod is None:
        mod = importlib.import_module(name)
        _MODULES_CACHE[name] = mod
        mod_file = getattr(mod, "__file__", None)
        if mod_file:
            try:
                _MODULE_MTIMES[name] = os.stat(mod_file).st_mtime_ns
            except OSError:
                pass
        return mod
    if name not in _NON_RELOAD_MODULES:
        mod_file = getattr(mod, "__file__", None)
        if mod_file:
            try:
                cur_mtime = os.stat(mod_file).st_mtime_ns
                if _MODULE_MTIMES.get(name) != cur_mtime:
                    mod = importlib.reload(mod)
                    _MODULES_CACHE[name] = mod
                    _MODULE_MTIMES[name] = cur_mtime
            except OSError:
                pass
    return mod
