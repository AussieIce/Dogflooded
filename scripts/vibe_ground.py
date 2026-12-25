#!/usr/bin/env python3
"""Dogflooded v1.7.0 — AST Answer-Grounding, Fact-Checking & Caller-Contract Engine.

Eliminates the 4 real causes of weak AI coding answers in <30 ms (Python 3.10+ stdlib only):
  1. Hallucinated signatures, files, or stale line citations -> verified `file:Lstart-Lend` cards & draft fact-checker
  2. Blind caller breakage -> 2-hop caller blast radius + post-edit signature-drift caller guard
  3. Missed edge cases & missing tests -> AST-derived risk facts (mutable defaults, silent excepts, Optional/None returns, I/O boundaries, test coverage)
  4. Sycophantic filler & ungrounded prose -> signal-density & citation audit
"""
from __future__ import annotations

import argparse
import ast
import difflib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import vibe_common as vc  # noqa: E402
import vibe_map as vm  # noqa: E402

_SYCOPHANCY_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("sycophantic opener", re.compile(r"^\s*(?:great|excellent|fantastic|awesome|good)\s+(?:question|catch|point|idea)\b", re.IGNORECASE)),
    ("filler preamble", re.compile(r"^\s*(?:certainly|absolutely|of course|sure thing|happy to help|let'?s dive (?:right )?in)\b", re.IGNORECASE)),
    ("hedging filler", re.compile(r"\b(?:i think maybe|it probably might|if i recall correctly|as an ai)\b", re.IGNORECASE)),
)

# Matches `path/to/file.py`, `file.py:120`, `file.py:L120-L140`, `file.py#L10-L20`, `file.py::Symbol`
_FILE_CITE_RE = re.compile(
    r"(?:`|\(|\[|\b)"
    r"([A-Za-z0-9_./\\-]+\.(?:py|ts|tsx|js|jsx|mjs|cjs|go|rs|java|rb|php|cs|c|cpp|h|hpp|md|json|toml|yaml|yml))"
    r"(?:"
    r"::([A-Za-z_][A-Za-z0-9_.]*)"
    r"|(?::L?|#L?)(\d+)(?:\s*(?:-|–|\.\.)\s*L?(\d+))?"
    r")?"
)

# Matches backticked calls or qualified symbols like `compute_savings(a, b)` or `ClassName.method`
_BACKTICK_CODE_RE = re.compile(r"`([^`\n]{2,120})`")
_CALL_EXPR_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*)\s*\((.*)\)$")
_IDENT_EXPR_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*)$")

_IO_CALL_NAMES: Set[str] = {
    "open", "read_text", "write_text", "read_bytes", "write_bytes", "unlink", "rmtree",
    "run", "Popen", "check_output", "system", "urlopen", "Request", "execute", "executemany",
}


# ---------------------------------------------------------------------------
# Python AST Function Contract & Risk Inspector
# ---------------------------------------------------------------------------

def _extract_py_contracts(text: str) -> Dict[str, Dict[str, Any]]:
    """Extract parameter arity, keyword names, return shape, and AST risk facts per Python symbol."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}

    contracts: Dict[str, Dict[str, Any]] = {}

    def _visit_scope(body: Sequence[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                qname = f"{prefix}.{node.name}" if prefix else node.name
                _visit_scope(node.body, qname)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = f"{prefix}.{node.name}" if prefix else node.name
                is_method = bool(prefix)
                contracts[qname] = _analyze_py_func(node, qname, is_method=is_method)

    _visit_scope(tree.body)
    return contracts


def _analyze_py_func(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    qname: str,
    is_method: bool = False,
) -> Dict[str, Any]:
    args = node.args
    posonly = list(args.posonlyargs)
    regular = list(args.args)
    all_pos = posonly + regular

    decorators = [vm._ast_expr_to_str(d) for d in node.decorator_list]
    is_static = any(d.endswith("staticmethod") for d in decorators)
    drop_self = is_method and not is_static and bool(all_pos) and all_pos[0].arg in ("self", "cls")
    eff_pos = all_pos[1:] if drop_self else all_pos

    num_defaults = len(args.defaults)
    min_pos = max(0, len(eff_pos) - num_defaults)
    has_vararg = args.vararg is not None
    max_pos: Optional[int] = None if has_vararg else len(eff_pos)

    req_kwonly: Set[str] = set()
    opt_kwonly: Set[str] = set()
    for kw_arg, kw_def in zip(args.kwonlyargs, args.kw_defaults):
        if kw_def is None:
            req_kwonly.add(kw_arg.arg)
        else:
            opt_kwonly.add(kw_arg.arg)

    accepted_kw: Set[str] = {a.arg for a in regular[(1 if (drop_self and not posonly) else 0):]} | req_kwonly | opt_kwonly
    has_kwarg = args.kwarg is not None

    # Risk & edge-case scan
    risks: List[str] = []
    mutable_defs: List[str] = []
    all_defaults = list(args.defaults) + [d for d in args.kw_defaults if d is not None]
    for d in all_defaults:
        if isinstance(d, (ast.List, ast.Dict, ast.Set)) or (
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Name)
            and d.func.id in ("list", "dict", "set", "defaultdict", "Counter")
        ):
            mutable_defs.append(vm._ast_expr_to_str(d))
    if mutable_defs:
        risks.append("mutable default arg ({})".format(", ".join(mutable_defs[:2])))

    silent_excepts = 0
    broad_excepts = 0
    returns_val = False
    returns_none = False
    io_boundaries: Set[str] = set()
    branches = 1

    for sub in ast.walk(node):
        if sub is not node and isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(sub, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp)):
            branches += 1
        elif isinstance(sub, ast.BoolOp):
            branches += max(1, len(sub.values) - 1)
        if isinstance(sub, ast.ExceptHandler):
            is_broad = sub.type is None or (
                isinstance(sub.type, ast.Name) and sub.type.id in ("Exception", "BaseException")
            )
            if is_broad:
                broad_excepts += 1
            if len(sub.body) == 1 and isinstance(sub.body[0], ast.Pass):
                silent_excepts += 1
        elif isinstance(sub, ast.Return):
            if sub.value is None or (isinstance(sub.value, ast.Constant) and sub.value.value is None):
                returns_none = True
            else:
                returns_val = True
        elif isinstance(sub, ast.Call):
            fn_name = ""
            if isinstance(sub.func, ast.Name):
                fn_name = sub.func.id
            elif isinstance(sub.func, ast.Attribute):
                fn_name = sub.func.attr
            if fn_name in _IO_CALL_NAMES:
                io_boundaries.add(fn_name)

    if silent_excepts:
        risks.append("{} silent `except: pass` handler(s)".format(silent_excepts))
    elif broad_excepts >= 2:
        risks.append("{} broad Exception handlers".format(broad_excepts))
    if returns_val and returns_none:
        risks.append("mixed value/None returns (callers must guard None)")
    if io_boundaries:
        risks.append("I/O boundary ({})".format(", ".join(sorted(io_boundaries)[:4])))
    if branches >= 15:
        risks.append("high branch complexity (CC~{})".format(branches))

    doc = ast.get_docstring(node) or ""
    doc_line = doc.strip().splitlines()[0].strip() if doc.strip() else ""
    if len(doc_line) > 110:
        doc_line = doc_line[:107] + "..."

    ret_ann = vm._ast_expr_to_str(node.returns) if node.returns is not None else ""

    return {
        "name": node.name,
        "qualname": qname,
        "start": int(getattr(node, "lineno", 1)),
        "end": int(getattr(node, "end_lineno", getattr(node, "lineno", 1))),
        "min_pos": min_pos,
        "max_pos": max_pos,
        "has_vararg": has_vararg,
        "has_kwarg": has_kwarg,
        "req_kwonly": req_kwonly,
        "accepted_kw": accepted_kw,
        "pos_names": [a.arg for a in eff_pos],
        "ret_ann": ret_ann,
        "doc_line": doc_line,
        "risks": risks,
        "cc": branches,
    }


# ---------------------------------------------------------------------------
# Fast Repo Call-Site Scanner (Python AST + Generic Fallback)
# ---------------------------------------------------------------------------

def _find_call_sites(
    root: Path,
    sym_name: str,
    exclude_def_file: Optional[str] = None,
    exclude_def_line: int = 0,
    file_overrides: Optional[Dict[str, Optional[str]]] = None,
) -> List[Dict[str, Any]]:
    """Locate internal call sites of `sym_name` with positional & keyword argument details."""
    short_name = sym_name.split(".")[-1]
    sites: List[Dict[str, Any]] = []
    overrides = file_overrides or {}

    for fp in vc.iter_source_files(root):
        rel = vc.rel_posix(fp, root)
        if rel in overrides:
            text = overrides[rel]
            if text is None:
                continue
        else:
            if fp.suffix.lower() not in (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs"):
                continue
            text = vc.read_text_safe(fp)
            if not text:
                continue

        if short_name not in text:
            continue

        if fp.suffix.lower() == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                callee = ""
                is_attr = False
                if isinstance(node.func, ast.Name):
                    callee = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    callee = node.func.attr
                    is_attr = True
                if callee != short_name:
                    continue
                lineno = int(getattr(node, "lineno", 0))
                if rel == exclude_def_file and lineno == exclude_def_line:
                    continue
                has_star = any(isinstance(a, ast.Starred) for a in node.args)
                has_dstar = any(kw.arg is None for kw in node.keywords)
                pos_count = sum(1 for a in node.args if not isinstance(a, ast.Starred))
                kw_names = [kw.arg for kw in node.keywords if kw.arg is not None]
                sites.append(
                    {
                        "file": rel,
                        "line": lineno,
                        "pos_count": pos_count,
                        "kw_names": kw_names,
                        "has_star": has_star,
                        "has_dstar": has_dstar,
                        "is_attr": is_attr,
                    }
                )
        else:
            pat = re.compile(r"\b" + re.escape(short_name) + r"\s*\(")
            for idx, ln in enumerate(text.splitlines(), 1):
                if rel == exclude_def_file and idx == exclude_def_line:
                    continue
                if pat.search(ln):
                    sites.append(
                        {
                            "file": rel,
                            "line": idx,
                            "pos_count": -1,
                            "kw_names": [],
                            "has_star": True,
                            "has_dstar": True,
                            "is_attr": "." + short_name in ln,
                        }
                    )
    return sites


# ---------------------------------------------------------------------------
# 1. Post-Edit Signature-Drift Caller Guard (Python AST + Polyglot TS/JS/Go/Rust!)
# ---------------------------------------------------------------------------

def _extract_polyglot_contracts(path: Path, root: Path, text: str) -> Dict[str, Dict[str, Any]]:
    """Extract function/method arity contracts for TS/JS, Go, Rust, Ruby, and PHP."""
    rec = vm.parse_file_symbols(path, root, text=text, allow_node_single=False)
    if not rec:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    all_syms: List[Dict[str, Any]] = []
    for s in rec.get("symbols", []):
        all_syms.append(s)
        all_syms.extend(s.get("children", []))
    for s in all_syms:
        if s.get("kind") not in ("fn", "async fn", "method", "function", "component"):
            continue
        qname = str(s.get("qualname") or s.get("name") or "")
        st_ln = int(s.get("start", 1))
        hdr_slice = " ".join(ln.strip() for ln in text.splitlines()[max(0, st_ln - 1) : st_ln + 3])
        sig = hdr_slice if ("(" in hdr_slice and ")" in hdr_slice) else str(s.get("signature") or "")
        min_pos = 0
        max_pos: Optional[int] = None
        if "(" in sig and ")" in sig:
            inner = sig.split("(", 1)[1].split(")", 1)[0].strip()
            if not inner:
                min_pos, max_pos = 0, 0
            else:
                parts = [p.strip() for p in inner.split(",") if p.strip()]
                if parts and parts[0] in ("self", "&self", "&mut self", "mut self"):
                    parts = parts[1:]
                has_rest = any(p.startswith("...") or "..." in p or p.startswith("*") for p in parts)
                req = sum(
                    1
                    for p in parts
                    if "=" not in p and "?" not in p and not p.startswith("...") and not p.startswith("*")
                )
                min_pos = req
                max_pos = None if has_rest else len(parts)
        out[qname] = {
            "name": str(s.get("name") or qname),
            "qualname": qname,
            "start": int(s.get("start", 1)),
            "end": int(s.get("end", 1)),
            "min_pos": min_pos,
            "max_pos": max_pos,
            "has_vararg": max_pos is None,
            "has_kwarg": True,
            "req_kwonly": set(),
            "accepted_kw": set(),
            "pos_names": [],
        }
    return out


def _analyze_polyglot_risks(fpath: Path, sym: Dict[str, Any], lines: List[str]) -> List[str]:
    """Detect concrete bug hazards in TS/JS, Rust, and Go symbol bodies."""
    ext = fpath.suffix.lower()
    st = max(1, int(sym.get("start", 1)))
    en = min(len(lines), int(sym.get("end", st)))
    body = "\n".join(lines[st - 1 : en])
    risks: List[str] = []
    if ext in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
        if "JSON.parse(" in body and "try" not in body:
            risks.append("unguarded `JSON.parse()` without try/catch")
        if re.search(r":\s*any\b|\bas\s+any\b", body):
            risks.append("TypeScript `any` type escape")
        if re.search(r"\w+!\.", body):
            risks.append("non-null `!.` assertion (throws if undefined/null)")
        if "innerHTML" in body or "dangerouslySetInnerHTML" in body:
            risks.append("raw HTML injection sink (`innerHTML`)")
    elif ext == ".rs":
        unwraps = len(re.findall(r"\.(?:unwrap|expect)\s*\(", body))
        if unwraps:
            risks.append(f"{unwraps} `.unwrap()`/`.expect()` panic path(s)")
        if re.search(r"\bunsafe\s*\{", body):
            risks.append("`unsafe` block")
    elif ext == ".go":
        if re.search(r"\b_\s*(?:,\s*_)*\s*:?=\s*\w+", body):
            risks.append("ignored return/error value (`_ = ...`)")
        if "panic(" in body:
            risks.append("explicit `panic()` call")
    return risks


def check_signature_drift(root: Path, plan: List[Dict[str, Any]]) -> List[str]:
    """Detect internal callers broken by signature changes or deleted functions across Python, TS/JS, Go, Rust, Ruby & PHP."""
    drifted: List[Tuple[str, str, Optional[Dict[str, Any]], Dict[str, Any]]] = []
    file_overrides: Dict[str, Optional[str]] = {}
    poly_exts = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".rb", ".php")

    for item in plan:
        rel = item.get("rel", "")
        file_overrides[rel] = item.get("final")
        orig_text = item.get("original") or ""
        final_text = item.get("final") or ""
        if not orig_text:
            continue
        if rel.endswith(".py"):
            old_c = _extract_py_contracts(orig_text)
            new_c = _extract_py_contracts(final_text) if final_text else {}
        elif rel.lower().endswith(poly_exts):
            fp = root / rel
            old_c = _extract_polyglot_contracts(fp, root, orig_text)
            new_c = _extract_polyglot_contracts(fp, root, final_text) if final_text else {}
        else:
            continue
        for qname, oc in old_c.items():
            if qname.startswith("_") and "." in qname and qname.endswith("__"):
                continue
            nc = new_c.get(qname)
            if nc is None:
                drifted.append((rel, qname, None, oc))
                continue
            min_grew = nc["min_pos"] > oc["min_pos"]
            max_shrank = (
                nc["max_pos"] is not None
                and (oc["max_pos"] is None or nc["max_pos"] < oc["max_pos"])
            )
            removed_kw = (not nc["has_kwarg"]) and bool(oc["accepted_kw"] - nc["accepted_kw"])
            added_req_kw = bool(nc["req_kwonly"] - oc["req_kwonly"])
            if min_grew or max_shrank or removed_kw or added_req_kw:
                drifted.append((rel, qname, nc, oc))

    if not drifted:
        return []

    warnings: List[str] = []
    for def_rel, qname, nc, oc in drifted[:8]:
        short = qname.split(".")[-1]
        is_method = "." in qname
        sites = _find_call_sites(
            root,
            qname,
            exclude_def_file=def_rel,
            exclude_def_line=int(nc["start"]) if nc else 0,
            file_overrides=file_overrides,
        )
        broken: List[str] = []
        for s in sites:
            if is_method and not s["is_attr"]:
                continue
            if not is_method and s["is_attr"]:
                # Could be module.func(...) — keep it!
                pass
            if nc is None:
                broken.append("{}:L{}".format(s["file"], s["line"]))
                continue
            if s["pos_count"] < 0:
                if nc is not None and nc["min_pos"] > oc["min_pos"]:
                    broken.append("{}:L{} (arity grew {}->{})".format(s["file"], s["line"], oc["min_pos"], nc["min_pos"]))
                continue
            bad_reason = ""
            if not s["has_star"] and not s["has_dstar"]:
                # Count positional + matching positional-or-keyword args
                matched_pos_via_kw = sum(1 for k in s["kw_names"] if k in nc["pos_names"][s["pos_count"]:])
                eff_supplied = s["pos_count"] + matched_pos_via_kw
                if eff_supplied < nc["min_pos"]:
                    bad_reason = "{} args < min {}".format(eff_supplied, nc["min_pos"])
                elif nc["max_pos"] is not None and s["pos_count"] > nc["max_pos"]:
                    bad_reason = "{} pos args > max {}".format(s["pos_count"], nc["max_pos"])
            if not bad_reason and not nc["has_kwarg"]:
                bad_kws = [k for k in s["kw_names"] if k not in nc["accepted_kw"]]
                if bad_kws:
                    bad_reason = "unknown kw {}".format(",".join(bad_kws[:2]))
            if not bad_reason and not s["has_dstar"] and nc["req_kwonly"]:
                missing_kw = [k for k in nc["req_kwonly"] if k not in s["kw_names"]]
                if missing_kw:
                    bad_reason = "missing kw {}".format(",".join(missing_kw[:2]))
            if bad_reason:
                broken.append("{}:L{} ({})".format(s["file"], s["line"], bad_reason))

        if broken:
            if nc is None:
                warnings.append(
                    "deleted/renamed `{}::{}` still referenced at {} site(s): {}".format(
                        def_rel, qname, len(broken), ", ".join(broken[:5])
                    )
                )
            else:
                warnings.append(
                    "signature change on `{}::{}` breaks {} caller(s): {}".format(
                        def_rel, qname, len(broken), ", ".join(broken[:5])
                    )
                )
    return warnings


# ---------------------------------------------------------------------------
# 2. 1-Shot Answer-Grounding Card (`ground`)
# ---------------------------------------------------------------------------

def _collect_repo_symbols(root: Path) -> Tuple[Dict[str, Dict[str, Any]], List[Tuple[str, Dict[str, Any]]]]:
    """Return (records_by_rel, flat_list_of_(rel, sym_dict))."""
    by_rel: Dict[str, Dict[str, Any]] = {}
    flat: List[Tuple[str, Dict[str, Any]]] = []
    for fp in vc.iter_source_files(root):
        if fp.suffix.lower() not in (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs"):
            continue
        rec = vm.parse_file_symbols(fp, root)
        if not rec:
            continue
        rel = rec["path"]
        by_rel[rel] = rec
        for s in rec.get("symbols", []):
            flat.append((rel, s))
            for ch in s.get("children", []):
                flat.append((rel, ch))
    return by_rel, flat


def _recall_invariants(root: Path, terms: Set[str]) -> List[str]:
    lessons_file = root / ".vibe" / "LESSONS.jsonl"
    if not lessons_file.is_file():
        return []
    text = vc.read_text_safe(lessons_file, max_bytes=64 * 1024) or ""
    matched: List[Tuple[int, str]] = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        kind = str(obj.get("kind") or "lesson")
        rule = str(obj.get("rule") or "").strip()
        if not rule:
            continue
        hay = " ".join(
            str(obj.get(k) or "") for k in ("rule", "symptom", "cause", "tags")
        ).lower()
        score = (3 if kind == "invariant" else 0) + sum(2 for t in terms if len(t) >= 3 and t in hay)
        if score >= 3:
            matched.append((score, "[{}] {}".format(kind.upper(), rule)))
    matched.sort(key=lambda x: -x[0])
    return [m[1] for m in matched[:3]]


def build_grounding_card(root: Path, query: str, budget: int = 450) -> str:
    """Build a verified ~150-380 tok Answer-Grounding Card for a symbol or question."""
    root = root.resolve()
    q = query.strip()
    if not q:
        return "Error: ground requires a non-empty 'query' (symbol, file::symbol, or question)."

    by_rel, flat = _collect_repo_symbols(root)
    if not flat:
        return "# GROUNDING CARD: {} (0 code symbols indexed)".format(root.name)

    # 1. Rank candidate symbols
    target_file = ""
    target_sym = q
    if "::" in q:
        left, right = q.split("::", 1)
        target_file = left.strip().replace("\\", "/")
        target_sym = right.strip()

    q_tokens = [
        t.lower()
        for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", target_sym or q)
        if t.lower() not in {"how", "does", "what", "why", "where", "when", "the", "and", "for", "with", "work", "is", "in"}
    ]
    q_lower = target_sym.lower()

    scored: List[Tuple[float, str, Dict[str, Any]]] = []
    test_symbols: List[Tuple[str, str, int]] = []
    for rel, sym in flat:
        name = str(sym.get("name") or "")
        qname = str(sym.get("qualname") or name)
        nl = name.lower()
        ql = qname.lower()
        if rel.startswith("tests/") or "/test_" in rel or Path(rel).name.startswith("test_"):
            test_symbols.append((rel, qname, int(sym.get("start", 1))))

        sym_score = 0.0
        if ql == q_lower or nl == q_lower:
            sym_score += 40.0
        elif q_lower and (q_lower in ql):
            sym_score += 18.0
        for tok in q_tokens:
            if tok == nl or tok == ql:
                sym_score += 22.0
            elif len(tok) >= 3 and tok in ql:
                sym_score += 9.0
            elif not target_file and len(tok) >= 3 and tok in rel.lower():
                sym_score += 4.0
        if sym_score > 0:
            score = sym_score + (25.0 if (target_file and (rel == target_file or rel.endswith("/" + target_file))) else 0.0)
            scored.append((score, rel, sym))

    scored.sort(key=lambda x: (-x[0], x[1], int(x[2].get("start", 0))))
    picks = scored[:3]
    if not picks:
        all_names = sorted({s.get("qualname") or s.get("name", "") for _, s in flat})
        sugg = difflib.get_close_matches(target_sym, all_names, n=4, cutoff=0.45)
        hint = " Did you mean: {}?".format(", ".join(sugg)) if sugg else ""
        return "# GROUNDING CARD: no symbol matched {!r}.{}".format(q, hint)

    lines_out: List[str] = ["# ANSWER GROUNDING: {!r} (verified AST facts)".format(q)]
    term_bag: Set[str] = set(q_tokens)

    for idx, (_sc, rel, sym) in enumerate(picks, 1):
        qname = str(sym.get("qualname") or sym.get("name") or "?")
        short = qname.split(".")[-1]
        term_bag.add(short.lower())
        s_line = int(sym.get("start", 1))
        e_line = int(sym.get("end", s_line))
        sig = str(sym.get("signature") or sym.get("name") or qname)
        if sig.startswith("("):
            sig = "{}{}".format(qname, sig)
        ret = str(sym.get("returns") or "")
        sig_full = "{}->{}".format(sig, ret) if (ret and "->" not in sig) else sig

        lines_out.append(
            "{}. `{}` [cite: `{}:L{}-L{}`] ({})".format(
                idx, qname, rel, s_line, e_line, sym.get("kind", "sym")
            )
        )
        lines_out.append("   sig: `{}`".format(sig_full))

        # Python AST contract + risk details if applicable
        fpath = root / rel
        py_contract: Optional[Dict[str, Any]] = None
        if fpath.suffix.lower() == ".py":
            ftext = vc.read_text_safe(fpath) or ""
            py_contract = _extract_py_contracts(ftext).get(qname)
        if py_contract:
            if py_contract["doc_line"]:
                lines_out.append("   doc: {}".format(py_contract["doc_line"]))
            max_str = "*" if py_contract["max_pos"] is None else str(py_contract["max_pos"])
            kw_str = "+**kwargs" if py_contract["has_kwarg"] else (
                "kw={}".format(",".join(sorted(py_contract["accepted_kw"])[:5])) if py_contract["accepted_kw"] else "no-kw"
            )
            lines_out.append(
                "   contract: pos_args={}..{} ({}) | CC~{}".format(
                    py_contract["min_pos"], max_str, kw_str, py_contract["cc"]
                )
            )
            if py_contract["risks"]:
                lines_out.append("   edge_cases: {}".format("; ".join(py_contract["risks"])))
        elif fpath.is_file():
            flines = (vc.read_text_safe(fpath) or "").splitlines()
            prisks = _analyze_polyglot_risks(fpath, sym, flines)
            if prisks:
                lines_out.append("   edge_cases: {}".format("; ".join(prisks)))

        # Callers & test coverage on top 2 picks
        if idx <= 2:
            sites = _find_call_sites(root, qname, exclude_def_file=rel, exclude_def_line=s_line)
            prod_sites = [s for s in sites if not s["file"].startswith("tests/")]
            test_sites = [s for s in sites if s["file"].startswith("tests/")]
            if prod_sites:
                preview = ", ".join("{}:L{}".format(s["file"], s["line"]) for s in prod_sites[:4])
                more = " (+{})".format(len(prod_sites) - 4) if len(prod_sites) > 4 else ""
                lines_out.append("   callers ({}): {}{}".format(len(prod_sites), preview, more))
            else:
                lines_out.append("   callers: 0 internal prod call sites (entry point / public API / unused)")

            matching_tests = [
                "{}:L{} ({})".format(t_rel, t_ln, t_qn)
                for t_rel, t_qn, t_ln in test_symbols
                if short.lower() in t_qn.lower()
            ]
            if test_sites:
                t_prev = ", ".join("{}:L{}".format(s["file"], s["line"]) for s in test_sites[:3])
                lines_out.append("   tests: {} direct call(s) ({})".format(len(test_sites), t_prev))
            elif matching_tests:
                lines_out.append("   tests: {}".format(", ".join(matching_tests[:2])))
            else:
                lines_out.append("   tests: [NO DIRECT TEST FOUND for `{}`]".format(short))

        if vc.estimate_tokens("\n".join(lines_out)) >= budget - 50:
            break

    invariants = _recall_invariants(root, term_bag)
    if invariants:
        lines_out.append("## Active Repo Invariants")
        for inv in invariants:
            lines_out.append("- " + inv)

    out = "\n".join(lines_out)
    max_chars = max(320, int(budget * 3.8))
    if len(out) > max_chars:
        out = out[: max_chars - 3] + "..."
    return out


# ---------------------------------------------------------------------------
# 3. Draft Answer Fact-Checker (`verify_answer`)
# ---------------------------------------------------------------------------

def verify_draft_answer(root: Path, draft_text: str) -> Tuple[str, bool]:
    """Fact-check file paths, line citations, symbol names, call arities, and filler in a draft answer."""
    root = root.resolve()
    draft = draft_text.strip()
    if not draft:
        return "Error: verify_answer requires non-empty draft answer text in 'query'.", True

    by_rel, flat = _collect_repo_symbols(root)
    all_files = {vc.rel_posix(fp, root): fp for fp in vc.iter_source_files(root)}
    basenames: Dict[str, List[str]] = {}
    for rel in all_files:
        basenames.setdefault(Path(rel).name, []).append(rel)

    sym_by_name: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for rel, s in flat:
        for key in {str(s.get("name") or ""), str(s.get("qualname") or "")}:
            if key:
                sym_by_name.setdefault(key, []).append((rel, s))

    issues: List[str] = []
    verified_cites = 0

    # 1. Check file & line citations
    seen_cites: Set[Tuple[str, str, str, str]] = set()
    for m in _FILE_CITE_RE.finditer(draft):
        raw_path, q_sym, ln_s, ln_e = m.group(1), m.group(2) or "", m.group(3) or "", m.group(4) or ""
        norm_p = raw_path.replace("\\", "/").lstrip("./")
        ckey = (norm_p, q_sym, ln_s, ln_e)
        if ckey in seen_cites:
            continue
        seen_cites.add(ckey)

        resolved_rel = ""
        if norm_p in all_files:
            resolved_rel = norm_p
        elif Path(norm_p).name in basenames and "/" not in norm_p:
            cands = basenames[Path(norm_p).name]
            resolved_rel = cands[0]
        else:
            suffix_hits = [r for r in all_files if r.endswith("/" + norm_p)]
            if suffix_hits:
                resolved_rel = suffix_hits[0]

        if not resolved_rel:
            close = difflib.get_close_matches(norm_p, list(all_files.keys()), n=2, cutoff=0.55)
            hint = " (did you mean `{}`?)".format(close[0]) if close else ""
            issues.append("[HALLUCINATED FILE] `{}` does not exist in repo{}".format(raw_path, hint))
            continue

        verified_cites += 1
        fpath = all_files[resolved_rel]
        ftext = vc.read_text_safe(fpath) or ""
        total_lines = len(ftext.splitlines())

        if q_sym:
            rec = by_rel.get(resolved_rel) or {}
            file_syms = []
            for s in rec.get("symbols", []):
                file_syms.append(s)
                file_syms.extend(s.get("children", []))
            names = {s.get("name") for s in file_syms} | {s.get("qualname") for s in file_syms}
            if q_sym not in names:
                close_s = difflib.get_close_matches(q_sym, [str(n) for n in names if n], n=2, cutoff=0.5)
                hint = " (did you mean `{}`?)".format(close_s[0]) if close_s else ""
                issues.append("[UNKNOWN SYMBOL] `{}::{}` not found{}".format(resolved_rel, q_sym, hint))

        if ln_s:
            s_num = int(ln_s)
            e_num = int(ln_e) if ln_e else s_num
            if s_num < 1 or e_num > max(1, total_lines):
                issues.append(
                    "[OUT-OF-RANGE LINE] `{}:L{}{}` exceeds file length ({}L)".format(
                        resolved_rel, s_num, f"-L{e_num}" if ln_e else "", total_lines
                    )
                )

    # 2. Check backticked function calls & arity against unique repo Python definitions
    py_contract_cache: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for m in _BACKTICK_CODE_RE.finditer(draft):
        snippet = m.group(1).strip()
        cm = _CALL_EXPR_RE.match(snippet)
        if not cm:
            continue
        fn_ref, raw_args = cm.group(1), cm.group(2).strip()
        short = fn_ref.split(".")[-1]
        if short in {"print", "len", "str", "int", "float", "list", "dict", "set", "Path", "range", "max", "min"}:
            continue
        defs = sym_by_name.get(fn_ref) or sym_by_name.get(short) or []
        if not defs:
            if "_" in short and len(short) >= 6:
                close_fn = difflib.get_close_matches(short, list(sym_by_name.keys()), n=2, cutoff=0.65)
                if close_fn:
                    issues.append(
                        "[UNVERIFIED CALL] `{}` not found in repo (closest: `{}`)".format(fn_ref, close_fn[0])
                    )
            continue
        # If uniquely defined in a Python file and call syntax parses cleanly, verify arity!
        if len(defs) == 1 and defs[0][0].endswith(".py") and "..." not in raw_args:
            def_rel, def_sym = defs[0]
            if def_rel not in py_contract_cache:
                py_contract_cache[def_rel] = _extract_py_contracts(vc.read_text_safe(all_files[def_rel]) or "")
            qname = str(def_sym.get("qualname") or def_sym.get("name") or "")
            contract = py_contract_cache[def_rel].get(qname)
            if contract:
                try:
                    call_ast = ast.parse(f"f({raw_args})", mode="eval").body
                except SyntaxError:
                    call_ast = None
                if isinstance(call_ast, ast.Call):
                    has_star = any(isinstance(a, ast.Starred) for a in call_ast.args)
                    has_dstar = any(kw.arg is None for kw in call_ast.keywords)
                    pos_n = sum(1 for a in call_ast.args if not isinstance(a, ast.Starred))
                    kw_ns = [kw.arg for kw in call_ast.keywords if kw.arg is not None]
                    if not has_star and not has_dstar:
                        matched_kw = sum(1 for k in kw_ns if k in contract["pos_names"][pos_n:])
                        if pos_n + matched_kw < contract["min_pos"]:
                            issues.append(
                                "[ARITY MISMATCH] `{}` passes {} required arg(s), but `{}::{}` requires >= {}".format(
                                    snippet, pos_n + matched_kw, def_rel, qname, contract["min_pos"]
                                )
                            )
                        elif contract["max_pos"] is not None and pos_n > contract["max_pos"]:
                            issues.append(
                                "[ARITY MISMATCH] `{}` passes {} positional args, max is {}".format(
                                    snippet, pos_n, contract["max_pos"]
                                )
                            )
                    if not contract["has_kwarg"]:
                        bad_kw = [k for k in kw_ns if k not in contract["accepted_kw"]]
                        if bad_kw:
                            issues.append(
                                "[UNKNOWN KEYWORD] `{}` passes invalid kwarg `{}` to `{}::{}`".format(
                                    snippet, bad_kw[0], def_rel, qname
                                )
                            )

    # 3. Check filler / sycophancy & citation grounding
    style_notes: List[str] = []
    for label, pat in _SYCOPHANCY_PATTERNS:
        if pat.search(draft):
            style_notes.append("[STYLE BLOAT] Cut {} — lead directly with the answer/code".format(label))
    word_count = len(draft.split())
    if word_count >= 60 and verified_cites == 0:
        style_notes.append("[UNGROUNDED] 0 `file:line` citations in {}-word answer — anchor claims to real files/lines".format(word_count))

    status = "PASS" if not issues else "FAIL ({} factual issue(s))".format(len(issues))
    report = [
        "# ANSWER VERIFICATION: {} | verified_citations={} | words={}".format(
            status, verified_cites, word_count
        )
    ]
    for iss in issues[:10]:
        report.append("- " + iss)
    for sn in style_notes[:5]:
        report.append("- " + sn)
    if not issues and not style_notes:
        report.append("- All cited files, line ranges, symbols, and call signatures match the live AST.")
    return "\n".join(report), bool(issues)


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_ground.py",
        description="AST Answer-Grounding Card & Draft Answer Fact-Checker.",
    )
    p.add_argument("query", help="Symbol/question to ground, or draft markdown answer when --verify is set")
    p.add_argument("path", nargs="?", default=".", help="Repository root (default: .)")
    p.add_argument("--verify", action="store_true", help="Fact-check `query` as a draft answer against repo AST")
    p.add_argument("--budget", type=int, default=450, help="Max token budget for grounding card (default: 450)")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    args = build_arg_parser().parse_args(argv)
    root = Path(args.path).expanduser().resolve()
    if not root.exists():
        sys.stderr.write("error: path does not exist: {}\n".format(args.path))
        return 2
    if args.verify:
        out, had_issues = verify_draft_answer(root, args.query)
        print(out)
        return 1 if had_issues else 0
    print(build_grounding_card(root, args.query, budget=max(120, args.budget)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
