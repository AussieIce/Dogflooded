#!/usr/bin/env python3
"""vibe_graph.py — Multi-Hop Call-Graph, Cycle Detector & Architecture X-Ray.

Zero third-party dependencies. Python 3.8.12+ compatible.

Subcommands:
  trace <symbol> [path]   Multi-hop upstream callers (<-) and downstream callees (->)
  cycles [path]           Tarjan SCC + elementary circular-import detector
  hotspots [path]         Complexity hotspots, coupling hubs & unreferenced symbols

Public library API:
  find_import_cycles(root: Path) -> List[List[str]]
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402
import vibe_map as vm  # noqa: E402


# ---------------------------------------------------------------------------
# Constants & Language Sets
# ---------------------------------------------------------------------------

CODE_LANGS: Set[str] = {
    "python",
    "typescript",
    "tsx",
    "javascript",
    "jsx",
    "rust",
    "go",
    "dart",
    "java",
    "csharp",
    "kotlin",
    "swift",
    "cpp",
    "c",
    "lua",
    "luau",
    "shell",
    "powershell",
    "vue",
    "svelte",
    "html",
}

CALLABLE_KINDS: Set[str] = {
    "fn",
    "async fn",
    "method",
    "class",
    "struct",
    "interface",
    "trait",
    "enum",
    "component",
    "hook",
    "impl",
    "export",
}

DEAD_SKIP_NAMES: Set[str] = {
    "main",
    "cli",
    "app",
    "run_cli",
    "handler",
    "setup",
    "teardown",
    "setUp",
    "tearDown",
    "init",
    "register",
    "unregister",
    "configure",
    "default",
    "GET",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "HEAD",
    "OPTIONS",
}

DEAD_DECORATOR_HINTS: Tuple[str, ...] = (
    "route",
    "get",
    "post",
    "put",
    "delete",
    "patch",
    "command",
    "group",
    "cli",
    "app.",
    "router.",
    "fixture",
    "pytest.",
    "hook",
    "task",
    "celery",
    "receiver",
    "signal",
    "event",
    "on_",
    "endpoint",
    "api_view",
    "mcp.",
    "tool",
)

GENERIC_SKIP_IDENTIFIERS: Set[str] = {
    "if", "else", "elif", "for", "while", "return", "yield", "break",
    "continue", "pass", "import", "from", "as", "try", "except", "finally",
    "raise", "with", "def", "class", "lambda", "and", "or", "not", "in", "is",
    "True", "False", "None", "self", "cls", "super", "print", "len", "str",
    "int", "float", "bool", "list", "dict", "set", "tuple", "range", "type",
    "object", "Exception", "ValueError", "TypeError", "KeyError", "OSError",
    "RuntimeError", "IndexError", "AttributeError", "isinstance", "issubclass",
    "getattr", "setattr", "hasattr", "enumerate", "zip", "map", "filter",
    "sorted", "reversed", "min", "max", "sum", "any", "all", "abs", "round",
    "open", "format", "repr", "id", "hash", "next", "iter", "callable",
    "function", "const", "let", "var", "new", "this", "typeof", "void",
    "async", "await", "export", "default", "switch", "case", "catch", "throw",
    "null", "undefined", "true", "false", "console", "Math", "JSON", "Object",
    "Array", "String", "Number", "Boolean", "Promise", "Error", "Date", "RegExp",
    "fn", "pub", "mut", "impl", "struct", "enum", "trait", "match", "use",
    "func", "package", "defer", "go", "chan", "select", "interface", "make",
    "append", "cap", "copy", "delete", "panic", "recover",
}

_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_CALL_RE = re.compile(r"(?:([A-Za-z_][A-Za-z0-9_]*)\s*(?:\.|::)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_NEW_RE = re.compile(r"\bnew\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_BRANCH_KW_RE = re.compile(
    r"\b(?:if|elif|else\s+if|for|while|case|catch|except|switch|until|elseif)\b"
)
_BOOL_OP_RE = re.compile(r"&&|\|\||\?\?|\band\b|\bor\b")
_TERNARY_RE = re.compile(r"(?<!\?)\?(?![.?])")
_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|specs?)/|(?:^|/)test_[^/]+$|(?:_test|\.test|\.spec)\.[^/]+$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Lightweight Comment / String Stripper (Non-Python)
# ---------------------------------------------------------------------------

def _strip_code_noise(line: str, in_block: bool, hash_comment: bool = False) -> Tuple[str, bool]:
    """Strip comments and string literal contents while preserving structure."""
    out: List[str] = []
    i = 0
    n = len(line)
    in_str: Optional[str] = None
    while i < n:
        ch = line[i]
        nxt = line[i + 1] if i + 1 < n else ""
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                i += 2
            else:
                i += 1
            continue
        if in_str is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            break
        if ch == "/" and nxt == "*":
            in_block = True
            i += 2
            continue
        if hash_comment and ch == "#":
            break
        if ch == "-" and nxt == "-" and not hash_comment:
            # Lua single-line comment
            if i + 2 < n and line[i + 2] == "-":
                break
        if ch in ('"', "'", "`"):
            in_str = ch
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out), in_block


def _is_test_path(rel_path: str) -> bool:
    return bool(_TEST_FILE_RE.search(rel_path.replace("\\", "/")))


def _is_import_line(stripped: str, lang: str) -> bool:
    if lang == "python":
        return stripped.startswith("import ") or stripped.startswith("from ")
    if lang in ("typescript", "tsx", "javascript", "jsx", "dart", "java", "kotlin", "swift", "go"):
        return stripped.startswith("import ") or stripped.startswith("export ") and " from " in stripped
    if lang == "rust":
        return stripped.startswith("use ") or stripped.startswith("extern crate ")
    if lang in ("c", "cpp"):
        return stripped.startswith("#include")
    if lang == "csharp":
        return stripped.startswith("using ")
    return False


# ---------------------------------------------------------------------------
# Tarjan SCC & Elementary Cycle Detection (Public API)
# ---------------------------------------------------------------------------

def _tarjan_scc(graph: Dict[str, List[str]]) -> List[List[str]]:
    """Compute strongly connected components using iterative/recursive Tarjan's algorithm."""
    nodes = sorted(set(graph.keys()) | {d for deps in graph.values() for d in deps})
    index_counter = [0]
    index_map: Dict[str, int] = {}
    lowlink: Dict[str, int] = {}
    stack: List[str] = []
    on_stack: Set[str] = set()
    sccs: List[List[str]] = []

    # Iterative Tarjan to avoid Python recursion limits on large repos
    for start in nodes:
        if start in index_map:
            continue
        call_stack: List[Tuple[str, int]] = [(start, 0)]
        index_map[start] = lowlink[start] = index_counter[0]
        index_counter[0] += 1
        stack.append(start)
        on_stack.add(start)

        while call_stack:
            v, edge_idx = call_stack[-1]
            neighbors = graph.get(v, [])
            if edge_idx < len(neighbors):
                call_stack[-1] = (v, edge_idx + 1)
                w = neighbors[edge_idx]
                if w not in index_map:
                    index_map[w] = lowlink[w] = index_counter[0]
                    index_counter[0] += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, 0))
                elif w in on_stack:
                    if index_map[w] < lowlink[v]:
                        lowlink[v] = index_map[w]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]
                if lowlink[v] == index_map[v]:
                    comp: List[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.discard(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(sorted(comp))
    return sccs


def detect_cycles_in_graph(
    dep_graph: Dict[str, List[str]],
    max_cycles: int = 100,
    max_cycle_len: int = 12,
) -> List[List[str]]:
    """Find sorted unique elementary cycles in a directed dependency graph.

    Each cycle is returned in canonical form rotated to its lexicographically
    smallest node with the start node repeated at the end, e.g.:
      [["src/a.py", "src/b.py", "src/a.py"]]
    Returns [] if the graph is acyclic.
    """
    if not dep_graph:
        return []

    # Deduplicate and sort adjacency lists for deterministic traversal
    clean_graph: Dict[str, List[str]] = {
        u: sorted(set(vs)) for u, vs in dep_graph.items()
    }
    sccs = _tarjan_scc(clean_graph)
    seen_cycles: Set[Tuple[str, ...]] = set()
    results: List[List[str]] = []

    for comp in sorted(sccs):
        if len(results) >= max_cycles:
            break
        comp_set = set(comp)

        # Check self-loops first
        for node in comp:
            if node in clean_graph.get(node, []):
                cyc = (node, node)
                if cyc not in seen_cycles:
                    seen_cycles.add(cyc)
                    results.append(list(cyc))

        if len(comp) < 2:
            continue

        # Bounded elementary cycle search inside this SCC.
        # Only allow nodes >= start_node to guarantee each cycle is found once
        # in canonical rotation starting from its minimum node.
        comp_order = {n: idx for idx, n in enumerate(comp)}
        sub_adj: Dict[str, List[str]] = {
            u: [v for v in clean_graph.get(u, []) if v in comp_set and v != u]
            for u in comp
        }

        per_scc_found = 0
        per_scc_cap = min(40, max_cycles - len(results))

        for start_idx, start_node in enumerate(comp):
            if per_scc_found >= per_scc_cap or len(results) >= max_cycles:
                break

            path: List[str] = [start_node]
            in_path: Set[str] = {start_node}

            def _dfs(curr: str) -> None:
                nonlocal per_scc_found
                if per_scc_found >= per_scc_cap or len(results) >= max_cycles:
                    return
                for nxt in sub_adj.get(curr, []):
                    if nxt == start_node:
                        cyc_tuple = tuple(path + [start_node])
                        if cyc_tuple not in seen_cycles:
                            seen_cycles.add(cyc_tuple)
                            results.append(list(cyc_tuple))
                            per_scc_found += 1
                            if per_scc_found >= per_scc_cap or len(results) >= max_cycles:
                                return
                    elif (
                        comp_order[nxt] > start_idx
                        and nxt not in in_path
                        and len(path) < max_cycle_len
                    ):
                        in_path.add(nxt)
                        path.append(nxt)
                        _dfs(nxt)
                        path.pop()
                        in_path.discard(nxt)

            _dfs(start_node)

    results.sort(key=lambda c: (len(c), c))
    return results


def find_import_cycles(root: Path) -> List[List[str]]:
    """Public API: detect circular imports under `root`.

    Returns sorted unique cycles like `[["src/a.py", "src/b.py", "src/a.py"]]`,
    or `[]` if the dependency graph is acyclic.
    """
    root_path = Path(root).resolve()
    if not root_path.exists():
        return []
    if root_path.is_file():
        root_path = root_path.parent
    repo_root = vc.find_repo_root(root_path)
    _records, dep_graph, _meta = vm.load_or_build_index(
        root_path,
        persist=False,
        index_root=repo_root,
    )
    return detect_cycles_in_graph(dep_graph)


# ---------------------------------------------------------------------------
# Symbol Table & Cross-File Call Graph Construction
# ---------------------------------------------------------------------------

def _flatten_record_symbols(rec: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Flatten top-level symbols and their child methods with path metadata."""
    path = rec["path"]
    lang = rec.get("lang", "")
    out: List[Dict[str, Any]] = []
    for sym in rec.get("symbols", []):
        node = {
            "id": "{}::{}".format(path, sym.get("qualname") or sym.get("name", "")),
            "path": path,
            "lang": lang,
            "name": sym.get("name", ""),
            "qualname": sym.get("qualname") or sym.get("name", ""),
            "kind": sym.get("kind", "fn"),
            "signature": sym.get("signature", ""),
            "start": int(sym.get("start", 1)),
            "end": int(sym.get("end", sym.get("start", 1))),
            "exported": bool(sym.get("exported", True)),
            "parent": "",
        }
        out.append(node)
        for ch in sym.get("children", []):
            ch_node = {
                "id": "{}::{}".format(path, ch.get("qualname") or ch.get("name", "")),
                "path": path,
                "lang": lang,
                "name": ch.get("name", ""),
                "qualname": ch.get("qualname") or ch.get("name", ""),
                "kind": ch.get("kind", "method"),
                "signature": ch.get("signature", ""),
                "start": int(ch.get("start", 1)),
                "end": int(ch.get("end", ch.get("start", 1))),
                "exported": bool(ch.get("exported", True)),
                "parent": sym.get("name", ""),
            }
            out.append(ch_node)
    return out


def _match_module_to_dep(mod_name: str, deps: List[str], all_paths: Set[str]) -> Optional[str]:
    """Match an imported Python module name (e.g., 'vibe_common' or 'pkg.mod') to a resolved dep path."""
    if not mod_name:
        return None
    parts = [p for p in mod_name.strip(".").split(".") if p]
    if not parts:
        return None
    suffix_py = "/".join(parts) + ".py"
    suffix_init = "/".join(parts) + "/__init__.py"
    tail_py = parts[-1] + ".py"
    for pool in (deps, sorted(all_paths)):
        for p in pool:
            if p == suffix_py or p.endswith("/" + suffix_py):
                return p
            if p == suffix_init or p.endswith("/" + suffix_init):
                return p
        for p in pool:
            if p == tail_py or p.endswith("/" + tail_py):
                return p
    return None


def _extract_py_imports_and_calls(
    text: str,
    rel_path: str,
    deps: List[str],
    all_paths: Set[str],
    known_names: Set[str],
) -> Tuple[Dict[str, str], Dict[str, Tuple[str, str]], List[Tuple[int, str, Optional[str], str]]]:
    """Extract Python import aliases and (lineno, callee_name, obj_alias, kind) sites via AST."""
    mod_aliases: Dict[str, str] = {}  # local alias -> resolved rel_path
    sym_aliases: Dict[str, Tuple[str, str]] = {}  # local name -> (resolved rel_path, orig_name)
    sites: List[Tuple[int, str, Optional[str], str]] = []

    try:
        tree = ast.parse(text)
    except SyntaxError:
        return mod_aliases, sym_aliases, sites

    # Pass 1: resolve local import aliases
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                matched = _match_module_to_dep(alias.name, deps, all_paths)
                if matched:
                    mod_aliases[local] = matched
        elif isinstance(node, ast.ImportFrom):
            mod_str = node.module or ""
            matched_mod = _match_module_to_dep(mod_str, deps, all_paths) if mod_str else None
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                if matched_mod:
                    sym_aliases[local] = (matched_mod, alias.name)
                else:
                    # e.g. `from . import vibe_common as vc`
                    sub_matched = _match_module_to_dep(alias.name, deps, all_paths)
                    if sub_matched:
                        mod_aliases[local] = sub_matched

    # Pass 2: collect calls, decorators, bases, and direct references to known symbols
    call_name_nodes: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            ln = getattr(node, "lineno", 0)
            func = node.func
            if isinstance(func, ast.Name):
                call_name_nodes.add(id(func))
                if func.id in known_names or func.id in sym_aliases:
                    sites.append((ln, func.id, None, "call"))
            elif isinstance(func, ast.Attribute):
                call_name_nodes.add(id(func))
                obj_name: Optional[str] = None
                if isinstance(func.value, ast.Name):
                    obj_name = func.value.id
                elif isinstance(func.value, ast.Attribute):
                    obj_name = func.value.attr
                if func.attr in known_names:
                    sites.append((ln, func.attr, obj_name, "call"))
        elif isinstance(node, ast.ClassDef):
            for base in node.bases:
                ln = getattr(base, "lineno", getattr(node, "lineno", 0))
                if isinstance(base, ast.Name) and (base.id in known_names or base.id in sym_aliases):
                    sites.append((ln, base.id, None, "ref"))
                elif isinstance(base, ast.Attribute) and base.attr in known_names:
                    obj = base.value.id if isinstance(base.value, ast.Name) else None
                    sites.append((ln, base.attr, obj, "ref"))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                ln = getattr(dec, "lineno", getattr(node, "lineno", 0))
                if isinstance(dec, ast.Name) and (dec.id in known_names or dec.id in sym_aliases):
                    sites.append((ln, dec.id, None, "ref"))
                elif isinstance(dec, ast.Attribute) and dec.attr in known_names:
                    obj = dec.value.id if isinstance(dec.value, ast.Name) else None
                    sites.append((ln, dec.attr, obj, "ref"))

    # Also capture non-call references (callbacks, constants, classes passed as values)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if id(node) not in call_name_nodes and (node.id in known_names or node.id in sym_aliases):
                ln = getattr(node, "lineno", 0)
                sites.append((ln, node.id, None, "ref"))
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if id(node) not in call_name_nodes and node.attr in known_names:
                obj = node.value.id if isinstance(node.value, ast.Name) else None
                if obj in mod_aliases or obj in ("self", "cls"):
                    ln = getattr(node, "lineno", 0)
                    sites.append((ln, node.attr, obj, "ref"))

    return mod_aliases, sym_aliases, sites


def _extract_generic_calls(
    lines: List[str],
    lang: str,
    known_names: Set[str],
) -> List[Tuple[int, str, Optional[str], str]]:
    """Extract call and constructor sites from non-Python source lines."""
    sites: List[Tuple[int, str, Optional[str], str]] = []
    hash_comment = lang in ("shell", "powershell", "ruby", "yaml", "toml")
    in_block = False
    for idx, raw in enumerate(lines, start=1):
        cleaned, in_block = _strip_code_noise(raw, in_block, hash_comment=hash_comment)
        stripped = cleaned.strip()
        if not stripped or _is_import_line(stripped, lang):
            continue
        for m in _CALL_RE.finditer(cleaned):
            obj_name = m.group(1)
            fn_name = m.group(2)
            if fn_name in known_names and fn_name not in GENERIC_SKIP_IDENTIFIERS:
                sites.append((idx, fn_name, obj_name, "call"))
        for m in _NEW_RE.finditer(cleaned):
            cls_name = m.group(1)
            if cls_name in known_names:
                sites.append((idx, cls_name, None, "call"))
    return sites


def _owner_for_line(
    ln: int,
    file_syms_by_span: List[Dict[str, Any]],
    rel_path: str,
) -> Dict[str, Any]:
    """Return the innermost symbol containing line `ln`, or a synthetic <module> node."""
    for sym in file_syms_by_span:
        if sym["start"] <= ln <= sym["end"]:
            return sym
    return {
        "id": "{}::<module>".format(rel_path),
        "path": rel_path,
        "name": "<module>",
        "qualname": "<module>",
        "kind": "module",
        "signature": "",
        "start": ln,
        "end": ln,
        "exported": False,
        "parent": "",
    }


def build_call_graph(
    target_dir: Path,
    records: List[Dict[str, Any]],
    dep_graph: Dict[str, List[str]],
) -> Dict[str, Any]:
    """Build cross-file symbol registry and caller/callee edge maps."""
    nodes_by_id: Dict[str, Dict[str, Any]] = {}
    name_to_nodes: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    qualname_to_nodes: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    file_syms: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    all_paths: Set[str] = {r["path"] for r in records}

    for rec in records:
        if rec.get("lang", "") not in CODE_LANGS:
            continue
        for sym in _flatten_record_symbols(rec):
            nodes_by_id[sym["id"]] = sym
            name = sym["name"]
            if len(name) >= 2 and name not in GENERIC_SKIP_IDENTIFIERS:
                name_to_nodes[name].append(sym)
            qualname_to_nodes[sym["qualname"]].append(sym)
            file_syms[rec["path"]].append(sym)

    known_names: Set[str] = set(name_to_nodes.keys())

    # Edges:
    # callees[caller_id] -> dict[callee_id, list of (call_line, kind)]
    # callers[callee_id] -> dict[caller_id, list of (call_line, kind)]
    callees: Dict[str, Dict[str, List[Tuple[int, str]]]] = defaultdict(lambda: defaultdict(list))
    callers: Dict[str, Dict[str, List[Tuple[int, str]]]] = defaultdict(lambda: defaultdict(list))

    for rec in records:
        lang = rec.get("lang", "")
        if lang not in CODE_LANGS:
            continue
        rel_path = rec["path"]
        abs_path = target_dir / rel_path
        text = vc.read_text_safe(abs_path)
        if text is None:
            continue

        deps = dep_graph.get(rel_path, [])
        deps_set = set(deps)
        syms_in_file = file_syms.get(rel_path, [])
        # Innermost (smallest span) first so methods beat their enclosing class
        syms_by_span = sorted(
            [s for s in syms_in_file if s["kind"] != "const"],
            key=lambda s: (s["end"] - s["start"], -s["start"]),
        )

        mod_aliases: Dict[str, str] = {}
        sym_aliases: Dict[str, Tuple[str, str]] = {}
        if lang == "python":
            mod_aliases, sym_aliases, sites = _extract_py_imports_and_calls(
                text, rel_path, deps, all_paths, known_names
            )
        else:
            sites = _extract_generic_calls(text.splitlines(), lang, known_names)

        for ln, raw_name, obj_name, edge_kind in sites:
            owner = _owner_for_line(ln, syms_by_span, rel_path)
            owner_id = owner["id"]
            if owner_id not in nodes_by_id:
                nodes_by_id[owner_id] = owner

            # Resolve target symbol(s)
            resolved: List[Dict[str, Any]] = []
            if obj_name is None and raw_name in sym_aliases:
                imp_path, orig_name = sym_aliases[raw_name]
                resolved = [
                    c for c in name_to_nodes.get(orig_name, [])
                    if c["path"] == imp_path
                ]
            elif obj_name and obj_name in mod_aliases:
                imp_path = mod_aliases[obj_name]
                resolved = [
                    c for c in name_to_nodes.get(raw_name, [])
                    if c["path"] == imp_path
                ]
            else:
                cands = name_to_nodes.get(raw_name, [])
                if not cands:
                    continue
                # Receiver is `self`/`cls` inside a class method -> resolve to sibling method in same class
                if obj_name in ("self", "cls") and owner.get("parent"):
                    same_cls = [
                        c for c in cands
                        if c["path"] == rel_path and c.get("parent") == owner.get("parent")
                    ]
                    if same_cls:
                        resolved = same_cls
                # Receiver matches a known Class name -> `ClassName.method`
                if not resolved and obj_name:
                    cls_match = [
                        c for c in cands
                        if c.get("parent") == obj_name
                        and (c["path"] == rel_path or c["path"] in deps_set)
                    ]
                    if cls_match:
                        resolved = cls_match
                # Prefer same-file or direct-dependency definitions
                if not resolved:
                    same_file = [c for c in cands if c["path"] == rel_path]
                    in_deps = [c for c in cands if c["path"] in deps_set]
                    if obj_name is None and same_file:
                        resolved = same_file
                    elif in_deps:
                        resolved = in_deps
                    elif same_file:
                        resolved = same_file
                    elif len(cands) == 1:
                        # Unique symbol across the entire repo
                        resolved = cands
                    else:
                        # Ambiguous across unrelated files: skip to prevent false edges
                        continue

            for tgt in resolved:
                tgt_id = tgt["id"]
                # Skip the definition header line itself
                if tgt_id == owner_id and ln <= tgt["start"] + 1:
                    continue
                # Also skip non-call self-ref to own name if it's a class/const definition line
                if tgt["path"] == rel_path and ln == tgt["start"]:
                    continue
                callees[owner_id][tgt_id].append((ln, edge_kind))
                callers[tgt_id][owner_id].append((ln, edge_kind))

    return {
        "nodes": nodes_by_id,
        "name_to_nodes": name_to_nodes,
        "qualname_to_nodes": qualname_to_nodes,
        "callees": callees,
        "callers": callers,
    }


def _find_target_symbols(query: str, graph: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Locate target symbol definition(s) matching `query`."""
    q = query.strip()
    nodes_by_id: Dict[str, Dict[str, Any]] = graph["nodes"]
    name_to_nodes: Dict[str, List[Dict[str, Any]]] = graph["name_to_nodes"]
    qualname_to_nodes: Dict[str, List[Dict[str, Any]]] = graph["qualname_to_nodes"]

    # 1) Exact path::symbol or suffix::symbol
    if "::" in q:
        file_part, sym_part = q.split("::", 1)
        file_norm = file_part.replace("\\", "/")
        hits: List[Dict[str, Any]] = []
        for nid, node in nodes_by_id.items():
            if node["kind"] == "module":
                continue
            if (node["path"] == file_norm or node["path"].endswith("/" + file_norm) or node["path"].endswith(file_norm)):
                if node["qualname"] == sym_part or node["name"] == sym_part:
                    hits.append(node)
        if hits:
            return sorted(hits, key=lambda n: (n["path"], n["start"]))

    # 2) Exact qualname match (e.g., Class.method)
    if q in qualname_to_nodes:
        return sorted(qualname_to_nodes[q], key=lambda n: (n["path"], n["start"]))

    # 3) Exact short name match
    if q in name_to_nodes:
        return sorted(name_to_nodes[q], key=lambda n: (n["path"], n["start"]))

    # 4) Case-insensitive exact match
    ql = q.lower()
    ci_hits = [
        n for n in nodes_by_id.values()
        if n["kind"] != "module" and (n["name"].lower() == ql or n["qualname"].lower() == ql)
    ]
    if ci_hits:
        return sorted(ci_hits, key=lambda n: (n["path"], n["start"]))

    # 5) Substring fallback
    sub_hits = [
        n for n in nodes_by_id.values()
        if n["kind"] != "module" and (ql in n["name"].lower() or ql in n["qualname"].lower())
    ]
    sub_hits.sort(key=lambda n: (len(n["name"]), n["path"], n["start"]))
    return sub_hits[:5]


def _best_site_line(sites: List[Tuple[int, str]]) -> Tuple[int, str]:
    """Pick the most informative (call preferred over ref) earliest line."""
    call_sites = [ln for ln, k in sites if k == "call"]
    if call_sites:
        return min(call_sites), "call"
    return min(ln for ln, _ in sites), "ref"


def _render_trace_tree(
    root_id: str,
    edge_map: Dict[str, Dict[str, List[Tuple[int, str]]]],
    nodes: Dict[str, Dict[str, Any]],
    arrow: str,
    max_depth: int,
    max_lines: int,
) -> Tuple[List[str], int, int]:
    """Render an ASCII multi-hop tree for callers (<-) or callees (->)."""
    lines: List[str] = []
    direct_count = len(edge_map.get(root_id, {}))
    omitted = 0
    expanded: Set[str] = set()

    def _walk(curr_id: str, depth: int, prefix: str, path_stack: Set[str]) -> None:
        nonlocal omitted
        neighbors = edge_map.get(curr_id, {})
        if not neighbors:
            return
        # Sort neighbors: calls first, then by path & line
        ordered: List[Tuple[int, str, int, str, str]] = []
        for nb_id, sites in neighbors.items():
            best_ln, best_kind = _best_site_line(sites)
            nb = nodes.get(nb_id)
            nb_path = nb["path"] if nb else nb_id
            nb_start = nb["start"] if nb else 0
            kind_rank = 0 if best_kind == "call" else 1
            ordered.append((kind_rank, nb_path, nb_start, nb_id, "{}:L{}".format(best_kind, best_ln)))
        ordered.sort()

        total = len(ordered)
        for idx, (_kr, _np, _ns, nb_id, site_tag) in enumerate(ordered):
            if len(lines) >= max_lines:
                omitted += total - idx
                return
            is_last = (idx == total - 1)
            branch = "`-- " if is_last else "|-- "
            child_prefix = prefix + ("    " if is_last else "|   ")
            nb = nodes.get(nb_id)
            nb_label = "{} ({}:L{})".format(nb["qualname"], nb["path"], nb["start"]) if nb else nb_id
            # For upstream callers (<-), site line is in caller (nb); for downstream (->), site line is in curr
            site_kind, site_l = site_tag.split(":", 1)
            suffix_note = ""
            if nb_id in path_stack:
                suffix_note = " [cycle]"
            elif nb_id in expanded and depth < max_depth and edge_map.get(nb_id):
                suffix_note = " [seen]"

            lines.append("{}{}{} {} [{} {}]{}".format(
                prefix, branch, arrow, nb_label, site_kind, site_l, suffix_note
            ))

            if nb_id in path_stack or nb_id in expanded or depth >= max_depth:
                continue
            if edge_map.get(nb_id):
                expanded.add(nb_id)
                path_stack.add(nb_id)
                _walk(nb_id, depth + 1, child_prefix, path_stack)
                path_stack.discard(nb_id)

    _walk(root_id, 1, "", {root_id})
    return lines, direct_count, omitted


def run_trace(
    symbol: str,
    target_dir: Path,
    repo_root: Path,
    depth: int = 2,
    budget: int = 1000,
    no_telemetry: bool = False,
) -> Tuple[str, Dict[str, Any], int]:
    """Execute `vibe_graph.py trace` and return (output_text, meta, exit_code)."""
    records, dep_graph, idx_meta = vm.load_or_build_index(
        target_dir, persist=True, index_root=repo_root
    )
    raw_chars = int(idx_meta.get("raw_chars", 0))
    if not records:
        msg = "# TRACE: {} (0 files indexed)\nNo source files found.".format(symbol)
        return msg, {"raw_chars": len(msg), "extra": "0 files"}, 1

    graph = build_call_graph(target_dir, records, dep_graph)
    targets = _find_target_symbols(symbol, graph)
    if not targets:
        msg = "# TRACE: {} ({} files indexed)\nSymbol not found: `{}`".format(
            symbol, len(records), symbol
        )
        return msg, {"raw_chars": len(msg), "extra": "not found"}, 1

    budget = max(220, budget)
    avail = max(180, budget - 28)
    depth = max(1, min(6, depth))

    out_lines: List[str] = []
    shown_targets = targets[:3]
    if len(targets) > 3:
        out_lines.append("# TRACE: {} ({} matches; showing top 3)".format(symbol, len(targets)))

    total_callers = 0
    total_callees = 0
    used_tok = vc.estimate_tokens("\n".join(out_lines))

    for tgt in shown_targets:
        sig = tgt.get("signature", "")
        sig_str = " {}".format(sig) if sig else ""
        hdr = [
            "# TRACE: {} ({}:L{}-L{})".format(
                tgt["qualname"], tgt["path"], tgt["start"], tgt["end"]
            ),
            "def: {} {}{}".format(tgt["kind"], tgt["qualname"], sig_str),
        ]
        hdr_tok = vc.estimate_tokens("\n".join(hdr)) + 2
        if out_lines and used_tok + hdr_tok + 40 > avail:
            out_lines.append("... (+{} matching definition(s) omitted for budget)".format(
                len(targets) - shown_targets.index(tgt)
            ))
            break
        out_lines.extend(hdr)
        used_tok += hdr_tok

        # Allocate roughly half remaining lines to upstream, half to downstream
        rem_tok = max(60, avail - used_tok)
        max_tree_lines = max(6, int(rem_tok / 16))
        up_cap = max(4, max_tree_lines // 2)
        down_cap = max(4, max_tree_lines - up_cap)

        up_lines, up_direct, up_omitted = _render_trace_tree(
            tgt["id"], graph["callers"], graph["nodes"], "<-", depth, up_cap
        )
        down_lines, down_direct, down_omitted = _render_trace_tree(
            tgt["id"], graph["callees"], graph["nodes"], "->", depth, down_cap
        )
        total_callers += up_direct
        total_callees += down_direct

        # Upstream section
        out_lines.append("## Upstream Callers (<- depth {} | {} direct)".format(depth, up_direct))
        if up_lines:
            for ln_txt in up_lines:
                t = vc.estimate_tokens(ln_txt) + 1
                if used_tok + t > avail - 30:
                    up_omitted += 1
                    continue
                out_lines.append(ln_txt)
                used_tok += t
            if up_omitted > 0:
                out_lines.append("... (+{} more caller edge(s) omitted for budget)".format(up_omitted))
        else:
            out_lines.append("(none found internally)")

        # Downstream section
        out_lines.append("## Downstream Callees (-> depth {} | {} direct)".format(depth, down_direct))
        if down_lines:
            for ln_txt in down_lines:
                t = vc.estimate_tokens(ln_txt) + 1
                if used_tok + t > avail:
                    down_omitted += 1
                    continue
                out_lines.append(ln_txt)
                used_tok += t
            if down_omitted > 0:
                out_lines.append("... (+{} more callee edge(s) omitted for budget)".format(down_omitted))
        else:
            out_lines.append("(none found internally)")

    out_text = "\n".join(out_lines)
    extra = "depth {} | <-{} ->{}".format(depth, total_callers, total_callees)
    return out_text, {"raw_chars": raw_chars, "extra": extra}, 0


# ---------------------------------------------------------------------------
# Complexity Hotspots, Coupling Hubs & Suspected Dead Symbols
# ---------------------------------------------------------------------------

def _py_func_complexity_and_depth(func_node: ast.AST) -> Tuple[int, int]:
    """Compute exact (cyclomatic_complexity, max_nesting_depth) for a Python function AST."""
    cc = 1
    max_depth = 0

    def _visit(node: ast.AST, depth: int) -> None:
        nonlocal cc, max_depth
        # Do not leak nested functions/classes into the outer function's complexity
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node is not func_node:
            return

        next_depth = depth
        if isinstance(node, ast.If):
            cc += 1
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
            _visit(node.test, depth)
            for stmt in node.body:
                _visit(stmt, next_depth)
            # Handle elif chains without artificially inflating nesting depth
            if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
                _visit(node.orelse[0], depth)
            else:
                for stmt in node.orelse:
                    _visit(stmt, next_depth)
            return

        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            cc += 1
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
        elif isinstance(node, ast.Try):
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
        elif isinstance(node, ast.ExceptHandler):
            cc += 1
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            cc += 1
            next_depth = depth + 1
            if next_depth > max_depth:
                max_depth = next_depth
        elif isinstance(node, ast.BoolOp):
            cc += max(0, len(node.values) - 1)
        elif isinstance(node, ast.IfExp):
            cc += 1
        elif isinstance(node, ast.Assert):
            cc += 1
        elif isinstance(node, ast.comprehension):
            cc += 1 + len(node.ifs)

        for child in ast.iter_child_nodes(node):
            _visit(child, next_depth)

    for stmt in getattr(func_node, "body", []):
        _visit(stmt, 0)
    return cc, max_depth


def _analyze_python_complexity(
    text: str, rel_path: str
) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """Return (function_metrics, decorated_callback_names) for a Python file."""
    metrics: List[Dict[str, Any]] = []
    callback_names: Set[str] = set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return metrics, callback_names

    def _decorator_is_callback(dec_list: List[ast.expr]) -> bool:
        for dec in dec_list:
            dec_s = vm._ast_expr_to_str(dec).lower()
            if any(h in dec_s for h in DEAD_DECORATOR_HINTS):
                return True
        return False

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _decorator_is_callback(node.decorator_list):
                callback_names.add(node.name)
            start = vm._node_start_lineno(node)
            end = vm._node_end_lineno(node, node.lineno)
            cc, depth = _py_func_complexity_and_depth(node)
            metrics.append({
                "path": rel_path,
                "qualname": node.name,
                "start": start,
                "end": end,
                "cc": cc,
                "depth": depth,
                "lines": max(1, end - start + 1),
            })
        elif isinstance(node, ast.ClassDef):
            if _decorator_is_callback(node.decorator_list):
                callback_names.add(node.name)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    start = vm._node_start_lineno(item)
                    end = vm._node_end_lineno(item, item.lineno)
                    cc, depth = _py_func_complexity_and_depth(item)
                    metrics.append({
                        "path": rel_path,
                        "qualname": "{}.{}".format(node.name, item.name),
                        "start": start,
                        "end": end,
                        "cc": cc,
                        "depth": depth,
                        "lines": max(1, end - start + 1),
                    })
    return metrics, callback_names


def _analyze_generic_complexity(
    lines: List[str], rec: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Compute heuristic cyclomatic complexity and nesting depth for non-Python functions."""
    metrics: List[Dict[str, Any]] = []
    lang = rec.get("lang", "")
    rel_path = rec["path"]
    hash_comment = lang in ("shell", "powershell", "ruby")
    syms = _flatten_record_symbols(rec)
    fn_syms = [s for s in syms if s["kind"] in ("fn", "async fn", "method", "component", "hook")]

    for sym in fn_syms:
        start = max(1, sym["start"])
        end = min(len(lines), max(start, sym["end"]))
        slice_lines = lines[start - 1 : end]
        if not slice_lines:
            continue
        base_indent = len(slice_lines[0]) - len(slice_lines[0].lstrip(" \t"))
        cc = 1
        max_depth = 0
        brace_depth = 0
        in_block = False
        has_braces = False

        for raw in slice_lines:
            cleaned, in_block = _strip_code_noise(raw, in_block, hash_comment=hash_comment)
            stripped = cleaned.strip()
            if not stripped:
                continue
            cc += len(_BRANCH_KW_RE.findall(cleaned))
            cc += len(_BOOL_OP_RE.findall(cleaned))
            cc += len(_TERNARY_RE.findall(cleaned))

            opens = cleaned.count("{")
            closes = cleaned.count("}")
            if opens or closes:
                has_braces = True
                brace_depth = max(0, brace_depth + opens - closes)
                if brace_depth > max_depth:
                    max_depth = brace_depth
            elif not has_braces:
                indent = len(raw.expandtabs(4)) - len(raw.expandtabs(4).lstrip(" "))
                rel_d = max(0, (indent - base_indent) // 4)
                if rel_d > max_depth:
                    max_depth = rel_d

        # Subtract 1 for the function body's own outer brace when braces are used
        eff_depth = max(0, max_depth - 1) if has_braces else max_depth
        metrics.append({
            "path": rel_path,
            "qualname": sym["qualname"],
            "start": start,
            "end": end,
            "cc": cc,
            "depth": eff_depth,
            "lines": max(1, end - start + 1),
        })
    return metrics


def _find_unreferenced_symbols(
    target_dir: Path,
    records: List[Dict[str, Any]],
    file_texts: Dict[str, str],
    callback_names_by_file: Dict[str, Set[str]],
) -> List[Dict[str, Any]]:
    """Identify exported/top-level functions/classes with 0 internal references repo-wide."""
    # Candidate exported/top-level symbols in non-test code files
    candidates: List[Dict[str, Any]] = []
    cand_names: Set[str] = set()

    for rec in records:
        lang = rec.get("lang", "")
        rel_path = rec["path"]
        if lang not in CODE_LANGS or _is_test_path(rel_path):
            continue
        cb_names = callback_names_by_file.get(rel_path, set())
        for sym in rec.get("symbols", []):
            kind = sym.get("kind", "")
            name = sym.get("name", "")
            if kind not in ("fn", "async fn", "class", "struct", "interface", "trait", "component", "hook"):
                continue
            if not name or len(name) < 2:
                continue
            if name in DEAD_SKIP_NAMES or name in cb_names:
                continue
            if name.startswith("__") and name.endswith("__"):
                continue
            if name.startswith("test_"):
                continue
            candidates.append({
                "path": rel_path,
                "name": name,
                "qualname": sym.get("qualname") or name,
                "kind": kind,
                "start": int(sym.get("start", 1)),
                "end": int(sym.get("end", sym.get("start", 1))),
                "exported": bool(sym.get("exported", True)),
            })
            cand_names.add(name)

    if not candidates:
        return []

    # Map each candidate name -> set of (file_path, line_no) where it appears in code
    ref_hits: Dict[str, List[Tuple[str, int]]] = defaultdict(list)

    for rec in records:
        rel_path = rec["path"]
        lang = rec.get("lang", "")
        if lang not in CODE_LANGS:
            continue
        text = file_texts.get(rel_path)
        if text is None:
            text = vc.read_text_safe(target_dir / rel_path)
            if text is None:
                continue
        if lang == "python":
            try:
                tok_gen = tokenize.generate_tokens(io.StringIO(text).readline)
                for tok_type, tok_str, tok_start, _tok_end, _tok_line in tok_gen:
                    if tok_type == tokenize.NAME and tok_str in cand_names:
                        ref_hits[tok_str].append((rel_path, tok_start[0]))
                continue
            except (tokenize.TokenError, IndentationError):
                pass
        hash_comment = lang in ("python", "shell", "powershell", "ruby")
        in_block = False
        for ln_no, raw in enumerate(text.splitlines(), start=1):
            cleaned, in_block = _strip_code_noise(raw, in_block, hash_comment=hash_comment)
            if not cleaned:
                continue
            # Also skip pure import statements? Actually keep `from x import sym` as a reference
            # because re-exporting or importing it counts as an internal reference!
            for tok in set(_IDENT_RE.findall(cleaned)):
                if tok in cand_names:
                    ref_hits[tok].append((rel_path, ln_no))

    unreferenced: List[Dict[str, Any]] = []
    for cand in candidates:
        name = cand["name"]
        cpath = cand["path"]
        cstart = cand["start"]
        cend = cand["end"]
        has_ref = False
        for rpath, rln in ref_hits.get(name, []):
            if rpath != cpath:
                has_ref = True
                break
            # Inside defining file, any reference outside the symbol's own [start..end]
            # span means it is used internally in that file.
            if rln < cstart or rln > cend:
                has_ref = True
                break
        if not has_ref:
            unreferenced.append(cand)

    # Prioritize exported symbols & larger definitions first
    unreferenced.sort(
        key=lambda c: (0 if c["exported"] else 1, -(c["end"] - c["start"]), c["path"], c["start"])
    )
    return unreferenced


def run_hotspots(
    target_dir: Path,
    repo_root: Path,
    top: int = 10,
    budget: int = 1000,
) -> Tuple[str, Dict[str, Any], int]:
    """Execute `vibe_graph.py hotspots` and return (output_text, meta, exit_code)."""
    records, _dep_graph, idx_meta = vm.load_or_build_index(
        target_dir, persist=True, index_root=repo_root
    )
    raw_chars = int(idx_meta.get("raw_chars", 0))
    if not records:
        msg = "# HOTSPOTS: {} (0 files indexed)\nNo source files found.".format(target_dir.name)
        return msg, {"raw_chars": raw_chars, "extra": "0 files"}, 0

    top = max(1, top)
    budget = max(260, budget)
    avail = max(220, budget - 28)

    all_metrics: List[Dict[str, Any]] = []
    file_texts: Dict[str, str] = {}
    callbacks_by_file: Dict[str, Set[str]] = {}

    for rec in records:
        lang = rec.get("lang", "")
        if lang not in CODE_LANGS:
            continue
        rel_path = rec["path"]
        text = vc.read_text_safe(target_dir / rel_path)
        if text is None:
            continue
        file_texts[rel_path] = text
        if lang == "python":
            m, cbs = _analyze_python_complexity(text, rel_path)
            all_metrics.extend(m)
            if cbs:
                callbacks_by_file[rel_path] = cbs
        else:
            all_metrics.extend(_analyze_generic_complexity(text.splitlines(), rec))

    all_metrics.sort(key=lambda m: (-m["cc"], -m["depth"], -m["lines"], m["path"], m["start"]))

    # Coupling hubs
    imports_map, callers_map = vm.build_dep_graph(records)
    hubs: List[Dict[str, Any]] = []
    for rec in records:
        p = rec["path"]
        f_in = len(callers_map.get(p, []))
        f_out = len(imports_map.get(p, []))
        if f_in + f_out > 0:
            hubs.append({
                "path": p,
                "fan_in": f_in,
                "fan_out": f_out,
                "total": f_in + f_out,
                "lines": rec.get("lines", 0),
            })
    hubs.sort(key=lambda h: (-h["total"], -h["fan_in"], -h["fan_out"], h["path"]))

    # Suspected dead / unreferenced symbols
    unreferenced = _find_unreferenced_symbols(target_dir, records, file_texts, callbacks_by_file)

    # Assemble strictly within budget across all 3 sections
    lines_out: List[str] = [
        "# ARCHITECTURE X-RAY: {} ({} files | {} functions analyzed)".format(
            target_dir.name, len(records), len(all_metrics)
        )
    ]
    used_tok = vc.estimate_tokens(lines_out[0]) + 1

    # Budget split: 46% Complexity, 27% Coupling Hubs, 27% Unreferenced
    rem = max(120, avail - used_tok)
    sec1_cap = int(rem * 0.46)
    sec2_cap = int(rem * 0.27)
    sec3_cap = max(60, rem - sec1_cap - sec2_cap)

    # Section 1: Complexity Hotspots
    sec1: List[str] = ["## 1. Complexity Hotspots (Top {})".format(min(top, len(all_metrics)))]
    s1_tok = vc.estimate_tokens(sec1[0]) + 1
    shown_hot = 0
    if not all_metrics:
        sec1.append("(no functions found)")
    else:
        for idx, m in enumerate(all_metrics[:top], start=1):
            row = "{}. {}:L{}-L{} {} (CC={}, depth={}, lines={})".format(
                idx, m["path"], m["start"], m["end"], m["qualname"],
                m["cc"], m["depth"], m["lines"]
            )
            rt = vc.estimate_tokens(row) + 1
            if shown_hot >= 3 and s1_tok + rt > sec1_cap:
                sec1.append("... (+{} more hotspots omitted for budget)".format(
                    min(top, len(all_metrics)) - shown_hot
                ))
                break
            sec1.append(row)
            s1_tok += rt
            shown_hot += 1
    lines_out.extend(sec1)
    used_tok += s1_tok

    # Section 2: Coupling Hubs
    hub_limit = min(top, 8, len(hubs))
    sec2: List[str] = ["## 2. Coupling Hubs (Fan-In / Fan-Out)"]
    s2_tok = vc.estimate_tokens(sec2[0]) + 1
    shown_hubs = 0
    if not hubs:
        sec2.append("(no internal cross-file imports detected)")
    else:
        for h in hubs[:hub_limit]:
            row = "- {} (in={}, out={}, total={}, {}L)".format(
                h["path"], h["fan_in"], h["fan_out"], h["total"], h["lines"]
            )
            rt = vc.estimate_tokens(row) + 1
            if shown_hubs >= 2 and s2_tok + rt > sec2_cap:
                sec2.append("... (+{} more hub(s) omitted for budget)".format(hub_limit - shown_hubs))
                break
            sec2.append(row)
            s2_tok += rt
            shown_hubs += 1
    lines_out.extend(sec2)
    used_tok += s2_tok

    # Section 3: Suspected Dead / Unreferenced Symbols
    dead_limit = min(top, 10, len(unreferenced))
    sec3: List[str] = [
        "## 3. Suspected Unreferenced Symbols ({} found — unreferenced internally; verify external/public API usage)".format(
            len(unreferenced)
        )
    ]
    s3_tok = vc.estimate_tokens(sec3[0]) + 1
    shown_dead = 0
    rem_final = max(sec3_cap, avail - used_tok)
    if not unreferenced:
        sec3.append("(none — all top-level/exported symbols are referenced internally)")
    else:
        for d in unreferenced[:dead_limit]:
            row = "- {}:L{} {} {} [unreferenced internally]".format(
                d["path"], d["start"], d["kind"], d["qualname"]
            )
            rt = vc.estimate_tokens(row) + 1
            if shown_dead >= 2 and s3_tok + rt > rem_final:
                sec3.append("... (+{} more unreferenced symbol(s) omitted for budget)".format(
                    len(unreferenced) - shown_dead
                ))
                break
            sec3.append(row)
            s3_tok += rt
            shown_dead += 1
        if len(unreferenced) > dead_limit and shown_dead == dead_limit:
            sec3.append("... (+{} more unreferenced symbol(s))".format(len(unreferenced) - dead_limit))
    lines_out.extend(sec3)

    out_text = "\n".join(lines_out)
    extra = "{}fn | {} hubs | {} unref".format(len(all_metrics), len(hubs), len(unreferenced))
    return out_text, {"raw_chars": raw_chars, "extra": extra}, 0


# ---------------------------------------------------------------------------
# Cycles Subcommand Runner
# ---------------------------------------------------------------------------

def run_cycles(
    target_dir: Path,
    repo_root: Path,
    budget: int = 800,
) -> Tuple[str, Dict[str, Any], int]:
    """Execute `vibe_graph.py cycles` and return (output_text, meta, exit_code)."""
    records, dep_graph, idx_meta = vm.load_or_build_index(
        target_dir, persist=True, index_root=repo_root
    )
    raw_chars = int(idx_meta.get("raw_chars", 0))
    cycles = detect_cycles_in_graph(dep_graph)

    budget = max(200, budget)
    avail = max(160, budget - 28)

    lines_out: List[str] = [
        "# IMPORT CYCLES: {} ({} files | {} cycle(s))".format(
            target_dir.name, len(records), len(cycles)
        )
    ]
    used_tok = vc.estimate_tokens(lines_out[0]) + 1

    if not cycles:
        lines_out.append("OK: Dependency graph is acyclic (0 circular imports).")
    else:
        shown = 0
        for idx, cyc in enumerate(cycles, start=1):
            row = "{}. [len={}] {}".format(idx, max(1, len(cyc) - 1), " -> ".join(cyc))
            rt = vc.estimate_tokens(row) + 1
            if shown >= 2 and used_tok + rt > avail:
                lines_out.append("... (+{} more cycle(s) omitted for budget)".format(len(cycles) - shown))
                break
            lines_out.append(row)
            used_tok += rt
            shown += 1

    out_text = "\n".join(lines_out)
    extra = "{} cycle(s)".format(len(cycles))
    return out_text, {"raw_chars": raw_chars, "extra": extra}, 0


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_graph.py",
        description="Multi-hop call-graph tracer, circular-import detector, and architecture X-ray.",
    )
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND")

    p_trace = sub.add_parser(
        "trace",
        help="Trace multi-hop upstream callers (<-) and downstream callees (->) for a symbol",
    )
    p_trace.add_argument("symbol", help="Symbol name, Class.method, or file.py::Symbol")
    p_trace.add_argument("path", nargs="?", default=".", help="Directory or repository root (default: .)")
    p_trace.add_argument("--depth", type=int, default=2, help="Max call-graph hop depth (default: 2)")
    p_trace.add_argument("--budget", type=int, default=1000, help="Output token budget (default: 1000)")
    p_trace.add_argument("--no-telemetry", action="store_true", help="Skip persisting token-savings telemetry")

    p_cyc = sub.add_parser(
        "cycles",
        help="Detect circular internal imports via Tarjan SCC + cycle extraction",
    )
    p_cyc.add_argument("path", nargs="?", default=".", help="Directory or repository root (default: .)")
    p_cyc.add_argument("--budget", type=int, default=800, help="Output token budget (default: 800)")
    p_cyc.add_argument("--no-telemetry", action="store_true", help="Skip persisting token-savings telemetry")

    p_hot = sub.add_parser(
        "hotspots",
        help="Architecture X-Ray: complexity hotspots, coupling hubs & unreferenced symbols",
    )
    p_hot.add_argument("path", nargs="?", default=".", help="Directory or repository root (default: .)")
    p_hot.add_argument("--top", type=int, default=10, help="Max items per section (default: 10)")
    p_hot.add_argument("--budget", type=int, default=1000, help="Output token budget (default: 1000)")
    p_hot.add_argument("--no-telemetry", action="store_true", help="Skip persisting token-savings telemetry")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if not args.cmd:
        parser.print_help()
        return 2

    target_dir = Path(args.path).resolve()
    if not target_dir.exists():
        print("Error: path does not exist: {}".format(args.path), file=sys.stderr)
        return 2
    if target_dir.is_file():
        target_dir = target_dir.parent
    repo_root = vc.find_repo_root(target_dir)

    if args.cmd == "trace":
        out_text, meta, rc = run_trace(
            symbol=args.symbol,
            target_dir=target_dir,
            repo_root=repo_root,
            depth=args.depth,
            budget=args.budget,
            no_telemetry=args.no_telemetry,
        )
        detail = "trace {}".format(args.symbol)
    elif args.cmd == "cycles":
        out_text, meta, rc = run_cycles(
            target_dir=target_dir,
            repo_root=repo_root,
            budget=args.budget,
        )
        detail = "cycles"
    elif args.cmd == "hotspots":
        out_text, meta, rc = run_hotspots(
            target_dir=target_dir,
            repo_root=repo_root,
            top=args.top,
            budget=args.budget,
        )
        detail = "hotspots"
    else:
        parser.print_help()
        return 2

    stats = vc.record_telemetry(
        "vibe_graph",
        len(out_text) if rc != 0 else meta.get("raw_chars", 0),
        len(out_text),
        root=repo_root,
        detail=detail,
        persist=(not args.no_telemetry) and (rc == 0),
    )
    print(out_text)
    print(vc.format_savings_footer(stats, extra=meta.get("extra", "")))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
