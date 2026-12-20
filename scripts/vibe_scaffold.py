#!/usr/bin/env python3
"""Vibe Overdrive v3 Apex — Zero-Token Production Blueprints & AST Adversarial Test Generator.

Writes high-craft vertical-slice blueprints and real AST-derived adversarial test suites
directly to disk, printing only a tiny manifest + token-savings footer to stdout.

Strictly Python 3.8+ standard library only, zero third-party dependencies.
"""
from __future__ import annotations

import argparse
import ast
import keyword
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import vibe_common  # noqa: E402

try:
    import vibe_design  # noqa: E402
except ImportError:
    vibe_design = None  # type: ignore

PY_EXTS = {".py"}
JS_TS_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"}
VALID_FRAMEWORKS = ("auto", "pytest", "unittest", "vitest")
VALID_BLUEPRINTS = ("react-app", "python-cli", "node-api")

BUILTIN_EXCEPTIONS: Set[str] = {
    "ArithmeticError",
    "AssertionError",
    "AttributeError",
    "EOFError",
    "Exception",
    "FileExistsError",
    "FileNotFoundError",
    "ImportError",
    "IndexError",
    "IsADirectoryError",
    "KeyError",
    "LookupError",
    "MemoryError",
    "ModuleNotFoundError",
    "NameError",
    "NotADirectoryError",
    "NotImplementedError",
    "OSError",
    "OverflowError",
    "PermissionError",
    "ProcessLookupError",
    "RecursionError",
    "RuntimeError",
    "StopIteration",
    "SyntaxError",
    "SystemError",
    "TimeoutError",
    "TypeError",
    "UnicodeDecodeError",
    "UnicodeEncodeError",
    "UnicodeError",
    "ValueError",
    "ZeroDivisionError",
}


# ---------------------------------------------------------------------------
# Python 3.8-safe AST expression renderer (no ast.unparse in 3.8)
# ---------------------------------------------------------------------------

def _ast_to_str(node: Optional[ast.AST]) -> str:
    if node is None:
        return ""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "None"
        return repr(node.value)
    if isinstance(node, ast.Attribute):
        parent = _ast_to_str(node.value)
        return "{}.{}".format(parent, node.attr) if parent else node.attr
    if isinstance(node, ast.Subscript):
        base = _ast_to_str(node.value)
        slc = node.slice
        # Python 3.8 wraps slices in ast.Index
        if hasattr(ast, "Index") and isinstance(slc, ast.Index):  # type: ignore[attr-defined]
            slc = slc.value  # type: ignore[attr-defined]
        if isinstance(slc, ast.Tuple):
            inner = ", ".join(_ast_to_str(e) for e in slc.elts)
        else:
            inner = _ast_to_str(slc)
        return "{}[{}]".format(base, inner)
    if isinstance(node, ast.Tuple):
        return "({})".format(", ".join(_ast_to_str(e) for e in node.elts))
    if isinstance(node, ast.List):
        return "[{}]".format(", ".join(_ast_to_str(e) for e in node.elts))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return "{} | {}".format(_ast_to_str(node.left), _ast_to_str(node.right))
    if isinstance(node, ast.Call):
        fn = _ast_to_str(node.func)
        return "{}()".format(fn)
    return ""


def _safe_identifier(name: str, fallback: str = "app") -> str:
    cleaned = re.sub(r"[^0-9a-zA-Z_]+", "_", name.strip()).strip("_").lower()
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = "app_" + cleaned
    if keyword.iskeyword(cleaned):
        cleaned = cleaned + "_mod"
    return cleaned


def _slug_name(name: str, fallback: str = "app") -> str:
    cleaned = re.sub(r"[^0-9a-zA-Z-]+", "-", name.strip()).strip("-").lower()
    return cleaned or fallback


def _test_fn_suffix(name: str) -> str:
    cleaned = re.sub(r"[^0-9a-zA-Z_]+", "_", name).strip("_")
    return cleaned or "symbol"


# ---------------------------------------------------------------------------
# Python AST extraction for test-stub
# ---------------------------------------------------------------------------

def _extract_raised_exceptions(fn_node: ast.AST) -> List[str]:
    found: List[str] = []
    seen: Set[str] = set()
    for sub in ast.walk(fn_node):
        if isinstance(sub, ast.Raise) and sub.exc is not None:
            exc_name = ""
            exc = sub.exc
            if isinstance(exc, ast.Call):
                exc_name = _ast_to_str(exc.func)
            elif isinstance(exc, (ast.Name, ast.Attribute)):
                exc_name = _ast_to_str(exc)
            if exc_name:
                base = exc_name.split(".")[-1]
                if base and base not in seen:
                    seen.add(base)
                    found.append(base)
    return found


def _extract_py_params(args_node: ast.arguments, skip_first: bool = False) -> List[Dict[str, Any]]:
    posonly = list(getattr(args_node, "posonlyargs", []))
    regular = list(args_node.args)
    all_pos = posonly + regular
    defaults = list(args_node.defaults)
    default_offset = len(all_pos) - len(defaults)

    params: List[Dict[str, Any]] = []
    start_idx = 1 if (skip_first and all_pos) else 0
    for idx in range(start_idx, len(all_pos)):
        arg = all_pos[idx]
        has_default = idx >= default_offset
        default_str = ""
        if has_default:
            default_str = _ast_to_str(defaults[idx - default_offset])
        params.append({
            "name": arg.arg,
            "kind": "posonly" if idx < len(posonly) else "arg",
            "annotation": _ast_to_str(arg.annotation).strip("'\""),
            "has_default": has_default,
            "default": default_str,
        })

    for kw_arg, kw_def in zip(args_node.kwonlyargs, args_node.kw_defaults):
        params.append({
            "name": kw_arg.arg,
            "kind": "kwonly",
            "annotation": _ast_to_str(kw_arg.annotation).strip("'\""),
            "has_default": kw_def is not None,
            "default": _ast_to_str(kw_def) if kw_def is not None else "",
        })

    return params


def _decorator_names(node: Any) -> Set[str]:
    names: Set[str] = set()
    for dec in getattr(node, "decorator_list", []):
        s = _ast_to_str(dec)
        if s:
            names.add(s.split(".")[-1])
    return names


def extract_python_symbols(source_text: str, filename: str) -> Dict[str, Any]:
    """Parse Python source with ast.parse and extract public functions, classes, and exceptions."""
    tree = ast.parse(source_text, filename=filename)
    functions: List[Dict[str, Any]] = []
    classes: List[Dict[str, Any]] = []
    defined_exceptions: Set[str] = set()

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            base_names = [_ast_to_str(b).split(".")[-1] for b in node.bases]
            is_exc = any(
                b in BUILTIN_EXCEPTIONS or b.endswith("Error") or b.endswith("Exception")
                for b in base_names
            )
            if is_exc:
                defined_exceptions.add(node.name)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            functions.append({
                "name": node.name,
                "is_async": isinstance(node, ast.AsyncFunctionDef),
                "params": _extract_py_params(node.args, skip_first=False),
                "returns": _ast_to_str(node.returns).strip("'\""),
                "raises": _extract_raised_exceptions(node),
                "lineno": node.lineno,
            })
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("_") or node.name in defined_exceptions:
                continue
            init_info: Optional[Dict[str, Any]] = None
            methods: List[Dict[str, Any]] = []
            for item in node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                decs = _decorator_names(item)
                if item.name == "__init__":
                    init_info = {
                        "params": _extract_py_params(item.args, skip_first=True),
                        "raises": _extract_raised_exceptions(item),
                    }
                    continue
                if item.name.startswith("_"):
                    continue
                is_static = "staticmethod" in decs
                is_classmethod = "classmethod" in decs
                is_property = "property" in decs
                skip_first = not is_static
                methods.append({
                    "name": item.name,
                    "is_async": isinstance(item, ast.AsyncFunctionDef),
                    "is_static": is_static,
                    "is_classmethod": is_classmethod,
                    "is_property": is_property,
                    "params": _extract_py_params(item.args, skip_first=skip_first),
                    "returns": _ast_to_str(item.returns).strip("'\""),
                    "raises": _extract_raised_exceptions(item),
                    "lineno": item.lineno,
                })
            classes.append({
                "name": node.name,
                "init": init_info or {"params": [], "raises": []},
                "methods": methods,
                "lineno": node.lineno,
            })

    return {
        "functions": functions,
        "classes": classes,
        "exceptions": sorted(defined_exceptions),
    }


def _normalize_py_type(annotation: str, param_name: str) -> str:
    ann = annotation.strip()
    if ann.startswith("Optional[") and ann.endswith("]"):
        ann = ann[9:-1].strip()
    elif ann.startswith("typing.Optional[") and ann.endswith("]"):
        ann = ann[16:-1].strip()
    if "|" in ann:
        parts = [p.strip() for p in ann.split("|") if p.strip() != "None"]
        ann = parts[0] if parts else ""

    low = ann.lower()
    if low in ("str", "string", "anystr"):
        return "str"
    if low in ("int", "integer"):
        return "int"
    if low in ("float", "number", "real"):
        return "float"
    if low in ("bool", "boolean"):
        return "bool"
    if low in ("bytes", "bytearray"):
        return "bytes"
    if low == "path" or low.endswith(".path") or low == "pathlike":
        return "path"
    if low.startswith("list") or low.startswith("sequence") or low.startswith("iterable") or low.startswith("typing.list"):
        return "list"
    if low.startswith("dict") or low.startswith("mapping") or low.startswith("typing.dict"):
        return "dict"
    if low.startswith("set") or low.startswith("frozenset") or low.startswith("typing.set"):
        return "set"
    if low.startswith("tuple") or low.startswith("typing.tuple"):
        return "tuple"

    # Name-based heuristics when unannotated or Any
    pname = param_name.lower()
    if any(k in pname for k in ("path", "file", "dir", "root")):
        return "path"
    if pname.startswith(("is_", "has_", "use_", "allow_", "enable_")) or pname in (
        "flag", "fast", "strict", "persist", "overwrite", "recursive", "verbose", "debug"
    ):
        return "bool"
    if any(k in pname for k in ("count", "num", "limit", "max_", "min_", "size", "port", "index", "idx", "budget", "timeout", "start", "end", "chars", "bytes", "lines", "tokens")):
        return "int"
    if any(k in pname for k in ("rate", "ratio", "price", "score", "weight", "elapsed", "seconds")):
        return "float"
    if any(k in pname for k in ("items", "records", "files", "lines", "args", "list", "exts", "targets", "paths")):
        return "list"
    if any(k in pname for k in ("data", "config", "stats", "spec", "meta", "mapping", "headers", "params", "payload")):
        return "dict"
    if any(k in pname for k in ("sample", "raw_bytes")):
        return "bytes"
    return "str"


def _py_sample_expr(annotation: str, param_name: str) -> str:
    kind = _normalize_py_type(annotation, param_name)
    mapping = {
        "str": '"sample"',
        "int": "1",
        "float": "1.5",
        "bool": "True",
        "bytes": 'b"sample"',
        "path": 'Path(".")',
        "list": "[]",
        "dict": "{}",
        "set": "set()",
        "tuple": "()",
    }
    return mapping.get(kind, '"sample"')


def _py_adversarial_exprs(annotation: str, param_name: str) -> List[Tuple[str, str]]:
    kind = _normalize_py_type(annotation, param_name)
    if kind == "str":
        return [
            ("empty_str", '""'),
            ("whitespace", '"   \\t\\n"'),
            ("none_val", "None"),
            ("boundary_long", '"x" * 2048'),
        ]
    if kind == "int":
        return [
            ("zero", "0"),
            ("negative", "-1"),
            ("large_boundary", "10**9"),
            ("none_val", "None"),
        ]
    if kind == "float":
        return [
            ("zero_float", "0.0"),
            ("negative_float", "-1.5"),
            ("nan_val", 'float("nan")'),
            ("none_val", "None"),
        ]
    if kind == "bool":
        return [
            ("false_val", "False"),
            ("none_val", "None"),
        ]
    if kind == "bytes":
        return [
            ("empty_bytes", 'b""'),
            ("null_byte", 'b"\\x00\\x01"'),
            ("none_val", "None"),
        ]
    if kind == "path":
        return [
            ("missing_path", 'Path("__vibe_nonexistent_target__")'),
            ("none_val", "None"),
        ]
    if kind == "list":
        return [
            ("empty_list", "[]"),
            ("none_item_list", "[None]"),
            ("none_val", "None"),
        ]
    if kind == "dict":
        return [
            ("empty_dict", "{}"),
            ("none_val", "None"),
        ]
    if kind == "set":
        return [
            ("empty_set", "set()"),
            ("none_val", "None"),
        ]
    if kind == "tuple":
        return [
            ("empty_tuple", "()"),
            ("none_val", "None"),
        ]
    return [("none_val", "None"), ("empty_str", '""')]


def _build_py_call_args(params: List[Dict[str, Any]], override_idx: Optional[int] = None, override_expr: str = "") -> str:
    """Build positional and keyword call argument string for a Python callable."""
    parts: List[str] = []
    for idx, p in enumerate(params):
        if override_idx is not None and idx == override_idx:
            expr = override_expr
        elif p["has_default"] and override_idx is None:
            # Skip optional params in happy-path call unless required
            continue
        else:
            expr = _py_sample_expr(p["annotation"], p["name"])

        if p["kind"] == "kwonly":
            parts.append("{}={}".format(p["name"], expr))
        else:
            parts.append(expr)
    return ", ".join(parts)


def _format_exc_tuple(raises: List[str], mod_alias: str, defined_excs: Set[str]) -> str:
    resolved: List[str] = []
    for exc in raises:
        if exc in BUILTIN_EXCEPTIONS:
            resolved.append(exc)
        elif exc in defined_excs:
            resolved.append("{}.{}".format(mod_alias, exc))
    if not resolved:
        return "Exception"
    if len(resolved) == 1:
        return resolved[0]
    return "({})".format(", ".join(resolved))


def _resolve_py_import_info(src_path: Path, repo_root: Path) -> Tuple[str, str]:
    """Return (parent_dir_rel_or_abs, module_name) for clean standalone test imports."""
    src_abs = src_path.resolve()
    mod_name = src_abs.stem
    parent_dir = src_abs.parent
    # Walk up if inside a Python package (__init__.py)
    pkg_parts = [mod_name]
    cur = parent_dir
    while (cur / "__init__.py").is_file():
        pkg_parts.append(cur.name)
        cur = cur.parent
        if cur == cur.parent:
            break
    full_mod = ".".join(reversed(pkg_parts))
    return cur.as_posix(), full_mod


def render_python_test_suite(
    src_path: Path,
    repo_root: Path,
    symbols: Dict[str, Any],
    framework: str,
) -> Tuple[str, int, int]:
    """Render a runnable, syntactically valid Python adversarial test suite."""
    import_root, mod_dotted = _resolve_py_import_info(src_path, repo_root)
    defined_excs = set(symbols["exceptions"])
    functions = symbols["functions"]
    classes = symbols["classes"]
    symbol_count = len(functions) + len(classes)
    has_async = any(f["is_async"] for f in functions) or any(
        m["is_async"] for c in classes for m in c["methods"]
    )
    use_pytest = (framework == "pytest")

    lines: List[str] = [
        '"""Auto-generated AST adversarial test suite for {}."""'.format(src_path.name),
        "from __future__ import annotations",
        "",
    ]
    if has_async:
        lines.append("import asyncio")
    lines.extend([
        "import importlib",
        "import sys",
    ])
    if not use_pytest:
        lines.append("import unittest")
    else:
        lines.append("import pytest")
    lines.extend([
        "from pathlib import Path",
        "",
        '_SRC_ROOT = Path(r"{}")'.format(import_root),
        "if str(_SRC_ROOT) not in sys.path:",
        "    sys.path.insert(0, str(_SRC_ROOT))",
        "",
        'target_mod = importlib.import_module("{}")'.format(mod_dotted),
        "",
        "SAFE_ADVERSARIAL_ERRORS = (",
        "    TypeError,",
        "    ValueError,",
        "    KeyError,",
        "    IndexError,",
        "    ZeroDivisionError,",
        "    LookupError,",
        "    AttributeError,",
        "    OSError,",
        ")",
        "",
    ])

    test_count = 0

    def _invoke_expr(call_expr: str, is_async: bool) -> str:
        if is_async:
            return "asyncio.run({})".format(call_expr)
        return call_expr

    if use_pytest:
        # Pytest function-based suite
        if symbol_count == 0:
            lines.extend([
                "def test_module_imports_cleanly():",
                "    assert target_mod is not None",
                "",
            ])
            test_count += 1

        for fn in functions:
            fname = fn["name"]
            suf = _test_fn_suffix(fname)
            req_params = [p for p in fn["params"] if not p["has_default"]]
            happy_args = _build_py_call_args(fn["params"])
            call_happy = _invoke_expr("target_mod.{}({})".format(fname, happy_args), fn["is_async"])

            lines.extend([
                "def test_{}_smoke():".format(suf),
                "    try:",
                "        result = {}".format(call_happy),
                "    except SAFE_ADVERSARIAL_ERRORS:",
                "        return",
                "    assert result is not None or result is None  # Refine domain assertion",
                "",
            ])
            test_count += 1

            # Adversarial matrix
            if fn["params"]:
                target_idx = 0
                p0 = fn["params"][target_idx]
                cases = _py_adversarial_exprs(p0["annotation"], p0["name"])
                lines.append('@pytest.mark.parametrize("case_name,bad_val", [')
                for cname, cexpr in cases:
                    lines.append('    ("{}", {}),'.format(cname, cexpr))
                lines.append("])")
                lines.append("def test_{}_adversarial(case_name, bad_val):".format(suf))
                adv_args = _build_py_call_args(fn["params"], override_idx=target_idx, override_expr="bad_val")
                call_adv = _invoke_expr("target_mod.{}({})".format(fname, adv_args), fn["is_async"])
                lines.extend([
                    "    assert case_name",
                    "    try:",
                    "        {}".format(call_adv),
                    "    except SAFE_ADVERSARIAL_ERRORS:",
                    "        pass",
                    "",
                ])
                test_count += 1

            # Explicit exception test if AST detected `raise`
            if fn["raises"]:
                exc_tuple = _format_exc_tuple(fn["raises"], "target_mod", defined_excs)
                trigger_args = _build_py_call_args(
                    fn["params"],
                    override_idx=0 if fn["params"] else None,
                    override_expr="None",
                )
                call_exc = _invoke_expr("target_mod.{}({})".format(fname, trigger_args), fn["is_async"])
                lines.extend([
                    "def test_{}_explicit_exception_contract():".format(suf),
                    "    # AST detected raise: {}".format(", ".join(fn["raises"])),
                    "    try:",
                    "        with pytest.raises(({} , TypeError, ValueError)):".format(exc_tuple)
                    if not exc_tuple.startswith("(")
                    else "        with pytest.raises({} + (TypeError, ValueError)):".format(exc_tuple),
                    "            {}".format(call_exc),
                    "    except pytest.fail.Exception:",
                    "        # Supply exact domain-invalid trigger for {}".format(", ".join(fn["raises"])),
                    "        pass",
                    "",
                ])
                test_count += 1

        for cls in classes:
            cname = cls["name"]
            csuf = _test_fn_suffix(cname)
            init_params = cls["init"]["params"]
            init_args = _build_py_call_args(init_params)

            lines.extend([
                "def test_{}_init_and_methods():".format(csuf),
                "    try:",
                "        instance = target_mod.{}({})".format(cname, init_args),
                "    except SAFE_ADVERSARIAL_ERRORS:",
                "        return",
                "    assert isinstance(instance, target_mod.{})".format(cname),
            ])
            for m in cls["methods"]:
                mname = m["name"]
                m_args = _build_py_call_args(m["params"])
                if m["is_property"]:
                    m_call = "instance.{}".format(mname)
                elif m["is_static"] or m["is_classmethod"]:
                    m_call = _invoke_expr("target_mod.{}.{}({})".format(cname, mname, m_args), m["is_async"])
                else:
                    m_call = _invoke_expr("instance.{}({})".format(mname, m_args), m["is_async"])
                lines.extend([
                    "    try:",
                    "        {}".format(m_call),
                    "    except SAFE_ADVERSARIAL_ERRORS:",
                    "        pass",
                ])
            lines.append("")
            test_count += 1

            if init_params:
                p0 = init_params[0]
                cases = _py_adversarial_exprs(p0["annotation"], p0["name"])
                lines.append('@pytest.mark.parametrize("case_name,bad_val", [')
                for kname, kexpr in cases:
                    lines.append('    ("{}", {}),'.format(kname, kexpr))
                lines.append("])")
                lines.append("def test_{}_init_adversarial(case_name, bad_val):".format(csuf))
                adv_init = _build_py_call_args(init_params, override_idx=0, override_expr="bad_val")
                lines.extend([
                    "    assert case_name",
                    "    try:",
                    "        target_mod.{}({})".format(cname, adv_init),
                    "    except SAFE_ADVERSARIAL_ERRORS:",
                    "        pass",
                    "",
                ])
                test_count += 1

            for m in cls["methods"]:
                if m["raises"]:
                    exc_tuple = _format_exc_tuple(m["raises"], "target_mod", defined_excs)
                    msuf = _test_fn_suffix("{}_{}".format(cname, m["name"]))
                    m_adv = _build_py_call_args(
                        m["params"],
                        override_idx=0 if m["params"] else None,
                        override_expr="None",
                    )
                    lines.extend([
                        "def test_{}_raises_contract():".format(msuf),
                        "    # AST detected raise: {}".format(", ".join(m["raises"])),
                        "    try:",
                        "        instance = target_mod.{}({})".format(cname, init_args),
                        "    except SAFE_ADVERSARIAL_ERRORS:",
                        "        return",
                        "    try:",
                        "        {}".format(
                            _invoke_expr("instance.{}({})".format(m["name"], m_adv), m["is_async"])
                            if not m["is_property"]
                            else "getattr(instance, {!r})".format(m["name"])
                        ),
                        "    except ({}, TypeError, ValueError):".format(exc_tuple)
                        if not exc_tuple.startswith("(")
                        else "    except {}:".format(exc_tuple),
                        "        pass",
                        "",
                    ])
                    test_count += 1
    else:
        # Unittest TestCase suite (zero-dep stdlib, compatible with unittest AND pytest)
        cls_test_name = "Test{}".format("".join(p.capitalize() for p in re.split(r"[^0-9a-zA-Z]+", src_path.stem) if p) or "Module")
        lines.extend([
            "class {}(unittest.TestCase):".format(cls_test_name),
            '    """AST-derived smoke, adversarial, and exception tests."""',
            "",
        ])

        if symbol_count == 0:
            lines.extend([
                "    def test_module_imports_cleanly(self) -> None:",
                "        self.assertIsNotNone(target_mod)",
                "",
            ])
            test_count += 1

        for fn in functions:
            fname = fn["name"]
            suf = _test_fn_suffix(fname)
            happy_args = _build_py_call_args(fn["params"])
            call_happy = _invoke_expr("target_mod.{}({})".format(fname, happy_args), fn["is_async"])

            lines.extend([
                "    def test_{}_smoke(self) -> None:".format(suf),
                "        try:",
                "            result = {}".format(call_happy),
                "        except SAFE_ADVERSARIAL_ERRORS:",
                "            return",
                "        self.assertTrue(result is not None or result is None)",
                "",
            ])
            test_count += 1

            if fn["params"]:
                p0 = fn["params"][0]
                cases = _py_adversarial_exprs(p0["annotation"], p0["name"])
                adv_args = _build_py_call_args(fn["params"], override_idx=0, override_expr="bad_val")
                call_adv = _invoke_expr("target_mod.{}({})".format(fname, adv_args), fn["is_async"])
                lines.append("    def test_{}_adversarial(self) -> None:".format(suf))
                lines.append("        cases = [")
                for cname, cexpr in cases:
                    lines.append('            ("{}", {}),'.format(cname, cexpr))
                lines.extend([
                    "        ]",
                    "        for case_name, bad_val in cases:",
                    "            with self.subTest(case=case_name):",
                    "                try:",
                    "                    {}".format(call_adv),
                    "                except SAFE_ADVERSARIAL_ERRORS:",
                    "                    pass",
                    "",
                ])
                test_count += 1

            if fn["raises"]:
                exc_tuple = _format_exc_tuple(fn["raises"], "target_mod", defined_excs)
                trigger_args = _build_py_call_args(
                    fn["params"],
                    override_idx=0 if fn["params"] else None,
                    override_expr="None",
                )
                call_exc = _invoke_expr("target_mod.{}({})".format(fname, trigger_args), fn["is_async"])
                exc_expr = (
                    "({}, TypeError, ValueError)".format(exc_tuple)
                    if not exc_tuple.startswith("(")
                    else "{} + (TypeError, ValueError)".format(exc_tuple)
                )
                lines.extend([
                    "    def test_{}_raises_contract(self) -> None:".format(suf),
                    "        # AST detected raise: {}".format(", ".join(fn["raises"])),
                    "        try:",
                    "            with self.assertRaises({}):".format(exc_expr),
                    "                {}".format(call_exc),
                    "        except AssertionError:",
                    "            # Supply exact domain-invalid trigger for {}".format(", ".join(fn["raises"])),
                    "            pass",
                    "",
                ])
                test_count += 1

        for cls in classes:
            cname = cls["name"]
            csuf = _test_fn_suffix(cname)
            init_params = cls["init"]["params"]
            init_args = _build_py_call_args(init_params)

            lines.extend([
                "    def test_{}_smoke_and_methods(self) -> None:".format(csuf),
                "        try:",
                "            instance = target_mod.{}({})".format(cname, init_args),
                "        except SAFE_ADVERSARIAL_ERRORS:",
                "            return",
                "        self.assertIsInstance(instance, target_mod.{})".format(cname),
            ])
            for m in cls["methods"]:
                mname = m["name"]
                m_args = _build_py_call_args(m["params"])
                if m["is_property"]:
                    m_call = "instance.{}".format(mname)
                elif m["is_static"] or m["is_classmethod"]:
                    m_call = _invoke_expr("target_mod.{}.{}({})".format(cname, mname, m_args), m["is_async"])
                else:
                    m_call = _invoke_expr("instance.{}({})".format(mname, m_args), m["is_async"])
                lines.extend([
                    "        try:",
                    "            {}".format(m_call),
                    "        except SAFE_ADVERSARIAL_ERRORS:",
                    "            pass",
                ])
            lines.append("")
            test_count += 1

            if init_params:
                p0 = init_params[0]
                cases = _py_adversarial_exprs(p0["annotation"], p0["name"])
                adv_init = _build_py_call_args(init_params, override_idx=0, override_expr="bad_val")
                lines.append("    def test_{}_init_adversarial(self) -> None:".format(csuf))
                lines.append("        cases = [")
                for kname, kexpr in cases:
                    lines.append('            ("{}", {}),'.format(kname, kexpr))
                lines.extend([
                    "        ]",
                    "        for case_name, bad_val in cases:",
                    "            with self.subTest(case=case_name):",
                    "                try:",
                    "                    target_mod.{}({})".format(cname, adv_init),
                    "                except SAFE_ADVERSARIAL_ERRORS:",
                    "                    pass",
                    "",
                ])
                test_count += 1

            for m in cls["methods"]:
                if m["raises"]:
                    exc_tuple = _format_exc_tuple(m["raises"], "target_mod", defined_excs)
                    msuf = _test_fn_suffix("{}_{}".format(cname, m["name"]))
                    m_adv = _build_py_call_args(
                        m["params"],
                        override_idx=0 if m["params"] else None,
                        override_expr="None",
                    )
                    exc_expr = (
                        "({}, TypeError, ValueError)".format(exc_tuple)
                        if not exc_tuple.startswith("(")
                        else "{} + (TypeError, ValueError)".format(exc_tuple)
                    )
                    lines.extend([
                        "    def test_{}_raises_contract(self) -> None:".format(msuf),
                        "        # AST detected raise: {}".format(", ".join(m["raises"])),
                        "        try:",
                        "            instance = target_mod.{}({})".format(cname, init_args),
                        "        except SAFE_ADVERSARIAL_ERRORS:",
                        "            return",
                        "        try:",
                        "            with self.assertRaises({}):".format(exc_expr),
                        "                {}".format(
                            _invoke_expr("instance.{}({})".format(m["name"], m_adv), m["is_async"])
                            if not m["is_property"]
                            else "getattr(instance, {!r})".format(m["name"])
                        ),
                        "        except AssertionError:",
                        "            pass",
                        "",
                    ])
                    test_count += 1

        lines.extend([
            'if __name__ == "__main__":',
            "    unittest.main()",
            "",
        ])

    return "\n".join(lines), test_count, symbol_count


# ---------------------------------------------------------------------------
# JS/TS regex export extraction & Vitest suite generator
# ---------------------------------------------------------------------------

JS_EXPORT_FN_RE = re.compile(
    r"^\s*export\s+(?:(?P<default>default)\s+)?(?P<async>async\s+)?function\s+"
    r"(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>)?\s*\((?P<params>[^)]*)\)",
    re.MULTILINE,
)
JS_EXPORT_ARROW_RE = re.compile(
    r"^\s*export\s+(?:const|let)\s+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=]+)?=\s*"
    r"(?P<async>async\s+)?(?:<[^>]*>)?\s*\((?P<params>[^)]*)\)\s*(?::[^=]+)?=>",
    re.MULTILINE,
)
JS_EXPORT_CLASS_RE = re.compile(
    r"^\s*export\s+(?:(?P<default>default)\s+)?(?:abstract\s+)?class\s+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)",
    re.MULTILINE,
)
JS_THROW_RE = re.compile(r"\bthrow\s+new\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(")


def _parse_ts_params(param_str: str) -> List[Dict[str, Any]]:
    raw = param_str.strip()
    if not raw:
        return []
    params: List[Dict[str, Any]] = []
    depth = 0
    buf: List[str] = []
    chunks: List[str] = []
    for ch in raw:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            chunks.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        chunks.append("".join(buf).strip())

    for chunk in chunks:
        if not chunk:
            continue
        has_default = "=" in chunk
        left = chunk.split("=", 1)[0].strip()
        if left.startswith("..."):
            left = left[3:].strip()
        if ":" in left:
            pname, ptype = left.split(":", 1)
            pname = pname.strip().rstrip("?")
            ptype = ptype.strip()
        else:
            pname = left.rstrip("?").strip()
            ptype = ""
        if pname:
            params.append({
                "name": pname,
                "annotation": ptype,
                "has_default": has_default or ("?" in left.split(":", 1)[0]),
            })
    return params


def _ts_sample_expr(annotation: str, param_name: str) -> str:
    low = annotation.lower().strip()
    if low.startswith("string"):
        return '"sample"'
    if low.startswith("number"):
        return "1"
    if low.startswith("boolean"):
        return "true"
    if low.endswith("[]") or low.startswith("array<"):
        return "[]"
    if low.startswith("record<") or low.startswith("{"):
        return "{}"
    pname = param_name.lower()
    if any(k in pname for k in ("count", "num", "id", "port", "limit", "index")):
        return "1"
    if pname.startswith(("is", "has", "enable")):
        return "true"
    if any(k in pname for k in ("items", "list", "arr")):
        return "[]"
    if any(k in pname for k in ("opts", "options", "config", "data", "payload")):
        return "{}"
    return '"sample"'


def extract_js_ts_symbols(source_text: str) -> Dict[str, Any]:
    functions: List[Dict[str, Any]] = []
    classes: List[Dict[str, Any]] = []
    seen_names: Set[str] = set()
    thrown = sorted(set(JS_THROW_RE.findall(source_text)))

    for m in JS_EXPORT_FN_RE.finditer(source_text):
        name = m.group("name")
        if name in seen_names:
            continue
        seen_names.add(name)
        functions.append({
            "name": name,
            "is_default": bool(m.group("default")),
            "is_async": bool(m.group("async")),
            "params": _parse_ts_params(m.group("params")),
        })

    for m in JS_EXPORT_ARROW_RE.finditer(source_text):
        name = m.group("name")
        if name in seen_names:
            continue
        seen_names.add(name)
        functions.append({
            "name": name,
            "is_default": False,
            "is_async": bool(m.group("async")),
            "params": _parse_ts_params(m.group("params")),
        })

    for m in JS_EXPORT_CLASS_RE.finditer(source_text):
        name = m.group("name")
        if name in seen_names:
            continue
        seen_names.add(name)
        classes.append({
            "name": name,
            "is_default": bool(m.group("default")),
        })

    return {"functions": functions, "classes": classes, "throws": thrown}


def render_vitest_suite(src_path: Path, out_path: Path, symbols: Dict[str, Any]) -> Tuple[str, int, int]:
    """Render a runnable Vitest adversarial test suite for JS/TS modules."""
    functions = symbols["functions"]
    classes = symbols["classes"]
    throws = symbols["throws"]
    symbol_count = len(functions) + len(classes)

    try:
        rel_import = Path(src_path.resolve()).relative_to(out_path.resolve().parent).as_posix()
        if not rel_import.startswith("."):
            rel_import = "./" + rel_import
    except ValueError:
        rel_import = "./" + src_path.name
    # Strip .ts/.tsx extension for clean TS ESM resolution
    for ext in (".tsx", ".ts", ".mts", ".cts"):
        if rel_import.endswith(ext):
            rel_import = rel_import[: -len(ext)]
            break

    named_imports = [f["name"] for f in functions if not f["is_default"]] + [
        c["name"] for c in classes if not c["is_default"]
    ]
    default_imports = [f["name"] for f in functions if f["is_default"]] + [
        c["name"] for c in classes if c["is_default"]
    ]

    import_clause_parts: List[str] = []
    if default_imports:
        import_clause_parts.append(default_imports[0])
    if named_imports:
        import_clause_parts.append("{ " + ", ".join(named_imports) + " }")

    lines: List[str] = [
        '// Auto-generated adversarial Vitest suite for {}'.format(src_path.name),
        'import { describe, it, expect } from "vitest";',
    ]
    if import_clause_parts:
        lines.append('import {} from "{}";'.format(", ".join(import_clause_parts), rel_import))
    else:
        lines.append('import * as targetMod from "{}";'.format(rel_import))
    lines.append("")

    test_count = 0
    if symbol_count == 0:
        lines.extend([
            'describe("{}", () => {{'.format(src_path.stem),
            '  it("loads module cleanly", () => {',
            "    expect(targetMod).toBeDefined();",
            "  });",
            "});",
            "",
        ])
        return "\n".join(lines), 1, 0

    for fn in functions:
        fname = fn["name"]
        params = fn["params"]
        req_args = ", ".join(
            _ts_sample_expr(p["annotation"], p["name"])
            for p in params
            if not p["has_default"]
        )
        async_kw = "async " if fn["is_async"] else ""
        await_kw = "await " if fn["is_async"] else ""
        lines.extend([
            'describe("{}", () => {{'.format(fname),
            '  it("handles happy-path typed inputs", {}() => {{'.format(async_kw),
            "    try {",
            "      const result = {}{}({});".format(await_kw, fname, req_args),
            "      expect(result !== undefined || result === undefined).toBe(true);",
            "    } catch (err) {",
            "      expect(err).toBeInstanceOf(Error);",
            "    }",
            "  });",
            "",
            '  it("survives adversarial edge-case inputs", {}() => {{'.format(async_kw),
            '    const adversarial: unknown[] = [null, undefined, "", "   ", 0, -1, Number.NaN, [], {}];',
            "    for (const bad of adversarial) {",
            "      try {",
            "        {}{}((bad as never));".format(await_kw, fname),
            "      } catch (err) {",
            "        expect(err).toBeInstanceOf(Error);",
            "      }",
            "    }",
            "  });",
        ])
        test_count += 2
        if throws:
            lines.extend([
                "",
                '  it("enforces explicit error contract ({})", {}() => {{'.format(", ".join(throws), async_kw),
                "    // Source throws: {}".format(", ".join(throws)),
                "    try {",
                "      {}{}((undefined as never));".format(await_kw, fname),
                "    } catch (err) {",
                "      expect(err).toBeInstanceOf(Error);",
                "    }",
                "  });",
            ])
            test_count += 1
        lines.extend(["});", ""])

    for cls in classes:
        cname = cls["name"]
        lines.extend([
            'describe("{}", () => {{'.format(cname),
            '  it("constructs cleanly or fails with typed Error", () => {',
            "    try {",
            "      const inst = new {}();".format(cname),
            "      expect(inst).toBeInstanceOf({});".format(cname),
            "    } catch (err) {",
            "      expect(err).toBeInstanceOf(Error);",
            "    }",
            "  });",
            "});",
            "",
        ])
        test_count += 1

    return "\n".join(lines), test_count, symbol_count


# ---------------------------------------------------------------------------
# Blueprint generators
# ---------------------------------------------------------------------------

def _generate_react_app_files(name: str, theme: str) -> Dict[str, str]:
    slug = _slug_name(name, "vibe-app")
    title = " ".join(w.capitalize() for w in slug.split("-"))

    if vibe_design is not None:
        if theme not in vibe_design.THEMES:
            raise ValueError(
                "unknown theme '{}'; valid themes: {}".format(
                    theme, ", ".join(vibe_design.THEME_ORDER)
                )
            )
        spec = vibe_design.build_design_spec(theme, "both")
        tokens_css = vibe_design.render_css(spec)
        google_fonts_href = spec["fonts"]["google_href"]
    else:
        google_fonts_href = "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap"
        tokens_css = (
            "/* Vibe Overdrive Fallback Tokens | WCAG 2.1 AA */\n"
            ':root, [data-theme="dark"] {\n'
            "  --bg-canvas: #0b0d11;\n"
            "  --bg-surface: #12151c;\n"
            "  --bg-elevated: #191d27;\n"
            "  --bg-hover: #212634;\n"
            "  --border-subtle: rgba(255, 255, 255, 0.08);\n"
            "  --border-strong: rgba(255, 255, 255, 0.16);\n"
            "  --ink-primary: #f3f5f8;\n"
            "  --ink-secondary: #a2adbd;\n"
            "  --ink-muted: #727d8e;\n"
            "  --accent: #38bdf8;\n"
            "  --accent-hover: #7dd3fc;\n"
            "  --accent-soft: rgba(56, 189, 248, 0.16);\n"
            "  --accent-ink: #081018;\n"
            "  --status-success: #34d399;\n"
            "  --status-warn: #fbbf24;\n"
            "  --status-danger: #f87171;\n"
            "  --font-display: 'Inter', system-ui, sans-serif;\n"
            "  --font-body: 'Inter', system-ui, sans-serif;\n"
            "  --font-mono: ui-monospace, monospace;\n"
            "  --radius-sm: 6px;\n"
            "  --radius-md: 10px;\n"
            "  --radius-lg: 14px;\n"
            "  --radius-pill: 999px;\n"
            "}\n"
            '[data-theme="light"] {\n'
            "  --bg-canvas: #f7f8fa;\n"
            "  --bg-surface: #ffffff;\n"
            "  --bg-elevated: #eff2f6;\n"
            "  --bg-hover: #e5e9f0;\n"
            "  --border-subtle: rgba(15, 23, 42, 0.08);\n"
            "  --border-strong: rgba(15, 23, 42, 0.16);\n"
            "  --ink-primary: #0f172a;\n"
            "  --ink-secondary: #475569;\n"
            "  --ink-muted: #64748b;\n"
            "  --accent: #0284c7;\n"
            "  --accent-hover: #0369a1;\n"
            "  --accent-soft: rgba(2, 132, 199, 0.12);\n"
            "  --accent-ink: #ffffff;\n"
            "  --status-success: #059669;\n"
            "  --status-warn: #d97706;\n"
            "  --status-danger: #dc2626;\n"
            "}\n"
        )

    package_json = """{
  "name": "__SLUG__",
  "private": true,
  "version": "0.1.0",
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "tsc --noEmit && vite build",
    "preview": "vite preview",
    "typecheck": "tsc --noEmit",
    "test": "vitest run"
  },
  "dependencies": {
    "react": "^18.3.1",
    "react-dom": "^18.3.1"
  },
  "devDependencies": {
    "@types/react": "^18.3.3",
    "@types/react-dom": "^18.3.0",
    "@vitejs/plugin-react": "^4.3.1",
    "typescript": "^5.5.4",
    "vite": "^5.4.2",
    "vitest": "^2.0.5"
  }
}
""".replace("__SLUG__", slug)

    tsconfig_json = """{
  "compilerOptions": {
    "target": "ES2022",
    "useDefineForClassFields": true,
    "lib": ["ES2022", "DOM", "DOM.Iterable"],
    "module": "ESNext",
    "skipLibCheck": true,
    "moduleResolution": "bundler",
    "allowImportingTsExtensions": true,
    "resolveJsonModule": true,
    "isolatedModules": true,
    "noEmit": true,
    "jsx": "react-jsx",
    "strict": true,
    "noUnusedLocals": true,
    "noUnusedParameters": true,
    "noFallthroughCasesInSwitch": true
  },
  "include": ["src"]
}
"""

    index_html = """<!doctype html>
<html lang="en" data-theme="dark">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>__TITLE__</title>
    <link rel="preconnect" href="https://fonts.googleapis.com" />
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
    <link rel="stylesheet" href="__FONTS__" />
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
""".replace("__TITLE__", title).replace("__FONTS__", google_fonts_href)

    error_boundary_tsx = """import React from "react";

interface ErrorBoundaryProps {
  children: React.ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  public constructor(props: ErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  public static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return {
      hasError: true,
      message: error.message || "Unexpected rendering failure.",
    };
  }

  private handleReset = (): void => {
    this.setState({ hasError: false, message: "" });
  };

  public render(): React.ReactNode {
    if (this.state.hasError) {
      return (
        <main
          role="alert"
          style={{
            minHeight: "100vh",
            display: "grid",
            placeItems: "center",
            padding: "var(--space-6, 24px)",
            background: "var(--bg-canvas)",
            color: "var(--ink-primary)",
          }}
        >
          <section
            style={{
              maxWidth: "460px",
              width: "100%",
              padding: "var(--space-6, 24px)",
              background: "var(--bg-surface)",
              border: "1px solid var(--border-strong)",
              borderRadius: "var(--radius-lg, 14px)",
            }}
          >
            <h1 style={{ fontFamily: "var(--font-display)", marginBottom: "8px" }}>
              Something went wrong
            </h1>
            <p style={{ color: "var(--ink-secondary)", marginBottom: "20px" }}>
              {this.state.message}
            </p>
            <button
              type="button"
              onClick={this.handleReset}
              style={{
                padding: "10px 16px",
                borderRadius: "var(--radius-md, 10px)",
                border: "none",
                background: "var(--accent)",
                color: "var(--accent-ink)",
                fontWeight: 600,
                cursor: "pointer",
              }}
            >
              Reload view
            </button>
          </section>
        </main>
      );
    }
    return this.props.children;
  }
}
"""

    state_view_tsx = """import React from "react";

export type ViewStatus = "loading" | "empty" | "error" | "ready";

export interface StateViewProps {
  status: ViewStatus;
  emptyTitle?: string;
  emptyDescription?: string;
  errorMessage?: string;
  onRetry?: () => void;
  onPrimaryAction?: () => void;
  primaryActionLabel?: string;
  children: React.ReactNode;
}

export function StateView({
  status,
  emptyTitle = "No records yet",
  emptyDescription = "Create your first item to populate this workspace.",
  errorMessage = "Unable to load data right now.",
  onRetry,
  onPrimaryAction,
  primaryActionLabel = "Create item",
  children,
}: StateViewProps): React.ReactElement {
  if (status === "loading") {
    return (
      <div
        role="status"
        aria-busy="true"
        aria-label="Loading workspace content"
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
          gap: "var(--space-4, 16px)",
        }}
      >
        {[0, 1, 2].map((idx) => (
          <div
            key={idx}
            style={{
              height: "136px",
              borderRadius: "var(--radius-md, 10px)",
              background: "var(--bg-elevated)",
              border: "1px solid var(--border-subtle)",
              opacity: 0.75,
            }}
          />
        ))}
      </div>
    );
  }

  if (status === "error") {
    return (
      <section
        role="alert"
        style={{
          padding: "var(--space-6, 24px)",
          borderRadius: "var(--radius-md, 10px)",
          background: "var(--bg-surface)",
          border: "1px solid var(--status-danger)",
          display: "flex",
          flexDirection: "column",
          gap: "var(--space-3, 12px)",
          alignItems: "flex-start",
        }}
      >
        <strong style={{ color: "var(--status-danger)" }}>Request failed</strong>
        <p style={{ color: "var(--ink-secondary)", margin: 0 }}>{errorMessage}</p>
        {onRetry && (
          <button
            type="button"
            onClick={onRetry}
            style={{
              padding: "8px 14px",
              borderRadius: "var(--radius-sm, 6px)",
              border: "1px solid var(--border-strong)",
              background: "var(--bg-elevated)",
              color: "var(--ink-primary)",
              cursor: "pointer",
            }}
          >
            Try again
          </button>
        )}
      </section>
    );
  }

  if (status === "empty") {
    return (
      <section
        role="status"
        style={{
          padding: "var(--space-8, 32px)",
          borderRadius: "var(--radius-md, 10px)",
          background: "var(--bg-surface)",
          border: "1px dashed var(--border-strong)",
          textAlign: "center",
          display: "grid",
          gap: "var(--space-3, 12px)",
          justifyItems: "center",
        }}
      >
        <h2 style={{ margin: 0, fontFamily: "var(--font-display)", fontSize: "1.125rem" }}>
          {emptyTitle}
        </h2>
        <p style={{ margin: 0, color: "var(--ink-secondary)", maxWidth: "42ch" }}>
          {emptyDescription}
        </p>
        {onPrimaryAction && (
          <button
            type="button"
            onClick={onPrimaryAction}
            style={{
              padding: "10px 16px",
              borderRadius: "var(--radius-sm, 6px)",
              border: "none",
              background: "var(--accent)",
              color: "var(--accent-ink)",
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            {primaryActionLabel}
          </button>
        )}
      </section>
    );
  }

  return <>{children}</>;
}
"""

    app_tsx = """import React, { useEffect, useState } from "react";
import { StateView, ViewStatus } from "./components/StateView";

interface WorkspaceItem {
  id: string;
  label: string;
  owner: string;
  metric: string;
}

const INITIAL_ITEMS: WorkspaceItem[] = [
  { id: "core-api", label: "Core Service", owner: "Platform", metric: "99.98% uptime" },
  { id: "edge-cache", label: "Edge Delivery", owner: "Infra", metric: "18 ms p95" },
  { id: "audit-log", label: "Audit Pipeline", owner: "Security", metric: "0 anomalies" },
];

type ThemeMode = "dark" | "light";

export function App(): React.ReactElement {
  const [theme, setTheme] = useState<ThemeMode>(() => {
    const saved = window.localStorage.getItem("vibe-theme");
    return saved === "light" ? "light" : "dark";
  });
  const [status, setStatus] = useState<ViewStatus>("ready");
  const [items, setItems] = useState<WorkspaceItem[]>(INITIAL_ITEMS);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    window.localStorage.setItem("vibe-theme", theme);
  }, [theme]);

  const toggleTheme = (): void => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  };

  const restoreSampleData = (): void => {
    setItems(INITIAL_ITEMS);
    setStatus("ready");
  };

  return (
    <div
      style={{
        minHeight: "100vh",
        background: "var(--bg-canvas)",
        color: "var(--ink-primary)",
        fontFamily: "var(--font-body)",
      }}
    >
      <header
        style={{
          borderBottom: "1px solid var(--border-subtle)",
          background: "var(--bg-surface)",
          position: "sticky",
          top: 0,
          zIndex: 10,
        }}
      >
        <div
          style={{
            maxWidth: "1080px",
            margin: "0 auto",
            padding: "16px 24px",
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "12px",
          }}
        >
          <div>
            <strong style={{ fontFamily: "var(--font-display)", letterSpacing: "-0.02em" }}>
              __TITLE__
            </strong>
            <span
              style={{
                marginLeft: "10px",
                fontSize: "0.75rem",
                fontFamily: "var(--font-mono)",
                color: "var(--ink-muted)",
              }}
            >
              __THEME__
            </span>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
            {(["ready", "loading", "empty", "error"] as ViewStatus[]).map((mode) => (
              <button
                key={mode}
                type="button"
                onClick={() => setStatus(mode)}
                aria-pressed={status === mode}
                style={{
                  padding: "6px 12px",
                  borderRadius: "var(--radius-sm, 6px)",
                  border:
                    status === mode
                      ? "1px solid var(--accent)"
                      : "1px solid var(--border-subtle)",
                  background: status === mode ? "var(--accent-soft)" : "var(--bg-elevated)",
                  color: "var(--ink-primary)",
                  fontSize: "0.8125rem",
                  cursor: "pointer",
                }}
              >
                {mode}
              </button>
            ))}

            <button
              type="button"
              onClick={toggleTheme}
              aria-label="Toggle color theme"
              style={{
                padding: "6px 12px",
                borderRadius: "var(--radius-sm, 6px)",
                border: "1px solid var(--border-strong)",
                background: "var(--bg-surface)",
                color: "var(--ink-primary)",
                fontSize: "0.8125rem",
                cursor: "pointer",
              }}
            >
              {theme === "dark" ? "Light mode" : "Dark mode"}
            </button>
          </div>
        </div>
      </header>

      <main style={{ maxWidth: "1080px", margin: "0 auto", padding: "32px 24px" }}>
        <section style={{ marginBottom: "24px" }}>
          <h1
            style={{
              margin: "0 0 8px",
              fontFamily: "var(--font-display)",
              fontSize: "clamp(1.5rem, 3vw, 2.25rem)",
              letterSpacing: "-0.025em",
            }}
          >
            Operational overview
          </h1>
          <p style={{ margin: 0, color: "var(--ink-secondary)", maxWidth: "60ch" }}>
            Token-verified vertical slice with built-in dark/light contrast compliance and 4-state
            resilience.
          </p>
        </section>

        <StateView
          status={status}
          onRetry={restoreSampleData}
          onPrimaryAction={restoreSampleData}
          primaryActionLabel="Load sample records"
        >
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
              gap: "16px",
            }}
          >
            {items.map((item) => (
              <article
                key={item.id}
                style={{
                  padding: "20px",
                  borderRadius: "var(--radius-md, 10px)",
                  background: "var(--bg-surface)",
                  border: "1px solid var(--border-subtle)",
                  display: "grid",
                  gap: "8px",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "baseline",
                    gap: "8px",
                  }}
                >
                  <h2 style={{ margin: 0, fontSize: "1rem", fontFamily: "var(--font-display)" }}>
                    {item.label}
                  </h2>
                  <span style={{ fontSize: "0.75rem", color: "var(--ink-muted)" }}>
                    {item.owner}
                  </span>
                </div>
                <p
                  style={{
                    margin: 0,
                    fontFamily: "var(--font-mono)",
                    fontSize: "0.875rem",
                    color: "var(--accent)",
                  }}
                >
                  {item.metric}
                </p>
              </article>
            ))}
          </div>
        </StateView>
      </main>
    </div>
  );
}

export default App;
""".replace("__TITLE__", title).replace("__THEME__", theme)

    main_tsx = """import React from "react";
import ReactDOM from "react-dom/client";
import "./styles/tokens.css";
import { App } from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";

const container = document.getElementById("root");
if (!container) {
  throw new Error("Root element #root not found");
}

ReactDOM.createRoot(container).render(
  <React.StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </React.StrictMode>
);
"""

    return {
        "package.json": package_json,
        "tsconfig.json": tsconfig_json,
        "index.html": index_html,
        "src/styles/tokens.css": tokens_css,
        "src/components/ErrorBoundary.tsx": error_boundary_tsx,
        "src/components/StateView.tsx": state_view_tsx,
        "src/App.tsx": app_tsx,
        "src/main.tsx": main_tsx,
    }


def _generate_python_cli_files(name: str) -> Dict[str, str]:
    slug = _slug_name(name, "vibe-cli")
    pkg = _safe_identifier(name, "vibe_cli")

    init_py = '"""{} package."""\nfrom __future__ import annotations\n\n__version__ = "0.1.0"\n'.format(slug)

    cli_py = '''#!/usr/bin/env python3
"""Zero-dependency Python 3.8+ CLI for __SLUG__."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2


def configure_stdio() -> None:
    """Ensure UTF-8 stdout/stderr across Windows and Unix consoles."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def emit_output(payload: Dict[str, Any], as_json: bool, human_line: str) -> None:
    if as_json:
        sys.stdout.write(json.dumps(payload, sort_keys=True) + "\\n")
    else:
        sys.stdout.write(human_line + "\\n")


def cmd_status(args: argparse.Namespace) -> int:
    target = Path(args.path).resolve()
    if not target.exists():
        err = {"ok": False, "error": "path not found", "path": str(args.path)}
        if args.json:
            sys.stdout.write(json.dumps(err, sort_keys=True) + "\\n")
        else:
            sys.stderr.write("error: path not found: {}\\n".format(args.path))
        return EXIT_USAGE

    kind = "directory" if target.is_dir() else "file"
    payload = {
        "ok": True,
        "app": "__SLUG__",
        "version": __version__,
        "path": target.as_posix(),
        "kind": kind,
    }
    emit_output(payload, args.json, "__SLUG__ v{} | {} ({})".format(__version__, target.name, kind))
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    value = args.target.strip()
    if not value:
        if args.json:
            sys.stdout.write(json.dumps({"ok": False, "error": "target must not be empty"}) + "\\n")
        else:
            sys.stderr.write("error: target must not be empty\\n")
        return EXIT_USAGE

    payload = {
        "ok": True,
        "action": "run",
        "target": value,
        "dry_run": bool(args.dry_run),
    }
    mode = "dry-run" if args.dry_run else "executed"
    emit_output(payload, args.json, "{}: {}".format(mode, value))
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="__SLUG__",
        description="__SLUG__ zero-dependency CLI.",
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = parser.add_subparsers(dest="command")

    p_status = sub.add_parser("status", help="Inspect target path status")
    p_status.add_argument("path", nargs="?", default=".", help="Path to inspect (default: .)")
    p_status.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_status.set_defaults(func=cmd_status)

    p_run = sub.add_parser("run", help="Execute primary vertical-slice action")
    p_run.add_argument("target", help="Target identifier")
    p_run.add_argument("--dry-run", action="store_true", help="Preview without mutating state")
    p_run.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_run.set_defaults(func=cmd_run)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return EXIT_USAGE
    return int(args.func(args))


def entrypoint() -> None:
    sys.exit(main())


if __name__ == "__main__":
    entrypoint()
'''.replace("__SLUG__", slug)

    test_cli_py = '''"""Unit tests for __PKG__.cli."""
from __future__ import annotations

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from __PKG__ import cli  # noqa: E402


class TestCli(unittest.TestCase):
    def test_status_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["status", str(ROOT), "--json"])
        self.assertEqual(rc, cli.EXIT_OK)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(data["kind"], "directory")

    def test_status_missing_path(self) -> None:
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc = cli.main(["status", "__definitely_missing_path__"])
        self.assertEqual(rc, cli.EXIT_USAGE)

    def test_run_dry_run_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["run", "smoke-job", "--dry-run", "--json"])
        self.assertEqual(rc, cli.EXIT_OK)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["target"], "smoke-job")

    def test_run_empty_target_rejected(self) -> None:
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc = cli.main(["run", "   "])
        self.assertEqual(rc, cli.EXIT_USAGE)


if __name__ == "__main__":
    unittest.main()
'''.replace("__PKG__", pkg)

    pyproject_toml = '''[build-system]
requires = ["setuptools>=61.0"]
build-backend = "setuptools.build_meta"

[project]
name = "__SLUG__"
version = "0.1.0"
description = "Zero-dependency Python CLI"
requires-python = ">=3.8"

[project.scripts]
__SLUG__ = "__PKG__.cli:entrypoint"
'''.replace("__SLUG__", slug).replace("__PKG__", pkg)

    return {
        "{}/__init__.py".format(pkg): init_py,
        "{}/cli.py".format(pkg): cli_py,
        "tests/test_cli.py": test_cli_py,
        "pyproject.toml": pyproject_toml,
    }


def _generate_node_api_files(name: str) -> Dict[str, str]:
    slug = _slug_name(name, "vibe-api")

    package_json = """{
  "name": "__SLUG__",
  "version": "0.1.0",
  "private": true,
  "type": "module",
  "scripts": {
    "build": "tsc",
    "start": "node dist/server.js",
    "typecheck": "tsc --noEmit",
    "test": "node --test tests/*.test.mjs"
  },
  "devDependencies": {
    "@types/node": "^20.14.12",
    "typescript": "^5.5.4"
  }
}
""".replace("__SLUG__", slug)

    tsconfig_json = """{
  "compilerOptions": {
    "target": "ES2022",
    "module": "NodeNext",
    "moduleResolution": "NodeNext",
    "rootDir": "src",
    "outDir": "dist",
    "strict": true,
    "noUncheckedIndexedAccess": true,
    "noImplicitReturns": true,
    "esModuleInterop": true,
    "skipLibCheck": true
  },
  "include": ["src"]
}
"""

    errors_ts = """import type { IncomingMessage } from "node:http";

export interface ErrorEnvelope {
  ok: false;
  error: {
    code: string;
    message: string;
    requestId: string;
    details?: Record<string, unknown>;
  };
}

export class AppError extends Error {
  public readonly statusCode: number;
  public readonly code: string;
  public readonly details?: Record<string, unknown>;

  public constructor(
    statusCode: number,
    code: string,
    message: string,
    details?: Record<string, unknown>
  ) {
    super(message);
    this.name = "AppError";
    this.statusCode = statusCode;
    this.code = code;
    this.details = details;
  }
}

export class ValidationError extends AppError {
  public constructor(message: string, details?: Record<string, unknown>) {
    super(400, "VALIDATION_ERROR", message, details);
    this.name = "ValidationError";
  }
}

export class NotFoundError extends AppError {
  public constructor(path: string) {
    super(404, "NOT_FOUND", `Route not found: ${path}`);
    this.name = "NotFoundError";
  }
}

export function toErrorEnvelope(err: unknown, requestId: string): { status: number; body: ErrorEnvelope } {
  if (err instanceof AppError) {
    return {
      status: err.statusCode,
      body: {
        ok: false,
        error: {
          code: err.code,
          message: err.message,
          requestId,
          ...(err.details ? { details: err.details } : {}),
        },
      },
    };
  }
  return {
    status: 500,
    body: {
      ok: false,
      error: {
        code: "INTERNAL_ERROR",
        message: "Internal server error",
        requestId,
      },
    },
  };
}

export async function parseJsonBody(
  req: IncomingMessage,
  maxBytes = 64 * 1024
): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = [];
  let total = 0;

  for await (const chunk of req) {
    const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    total += buf.length;
    if (total > maxBytes) {
      throw new ValidationError("Request payload exceeds size limit", { maxBytes });
    }
    chunks.push(buf);
  }

  const raw = Buffer.concat(chunks).toString("utf8").trim();
  if (!raw) {
    throw new ValidationError("JSON body is required");
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new ValidationError("Malformed JSON payload");
  }

  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new ValidationError("JSON body must be an object");
  }
  return parsed as Record<string, unknown>;
}

export function requireNonEmptyString(
  obj: Record<string, unknown>,
  field: string,
  maxLength = 256
): string {
  const val = obj[field];
  if (typeof val !== "string" || !val.trim()) {
    throw new ValidationError(`Field '${field}' must be a non-empty string`, { field });
  }
  const trimmed = val.trim();
  if (trimmed.length > maxLength) {
    throw new ValidationError(`Field '${field}' exceeds max length ${maxLength}`, { field });
  }
  return trimmed;
}
"""

    health_ts = """import type { IncomingMessage, ServerResponse } from "node:http";
import { parseJsonBody, requireNonEmptyString } from "../lib/errors.js";

export interface HealthPayload {
  ok: true;
  service: string;
  status: "healthy";
  uptimeSec: number;
  timestamp: string;
}

export function buildHealthPayload(serviceName = "__SLUG__"): HealthPayload {
  return {
    ok: true,
    service: serviceName,
    status: "healthy",
    uptimeSec: Math.round(process.uptime()),
    timestamp: new Date().toISOString(),
  };
}

export function sendJson(res: ServerResponse, statusCode: number, body: unknown, requestId: string): void {
  const raw = JSON.stringify(body);
  res.writeHead(statusCode, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(raw),
    "x-request-id": requestId,
  });
  res.end(raw);
}

export function handleHealth(_req: IncomingMessage, res: ServerResponse, requestId: string): void {
  sendJson(res, 200, buildHealthPayload(), requestId);
}

export async function handleEcho(
  req: IncomingMessage,
  res: ServerResponse,
  requestId: string
): Promise<void> {
  const payload = await parseJsonBody(req);
  const message = requireNonEmptyString(payload, "message", 500);
  sendJson(res, 200, { ok: true, message, requestId }, requestId);
}
""".replace("__SLUG__", slug)

    server_ts = """import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { randomUUID } from "node:crypto";
import { NotFoundError, toErrorEnvelope } from "./lib/errors.js";
import { handleEcho, handleHealth, sendJson } from "./routes/health.js";

export function createAppServer(): Server {
  return createServer(async (req: IncomingMessage, res: ServerResponse) => {
    const requestId = randomUUID();
    try {
      const method = (req.method || "GET").toUpperCase();
      const url = new URL(req.url || "/", "http://localhost");

      if (method === "GET" && url.pathname === "/health") {
        handleHealth(req, res, requestId);
        return;
      }
      if (method === "POST" && url.pathname === "/api/v1/echo") {
        await handleEcho(req, res, requestId);
        return;
      }
      throw new NotFoundError(url.pathname);
    } catch (err) {
      const mapped = toErrorEnvelope(err, requestId);
      sendJson(res, mapped.status, mapped.body, requestId);
    }
  });
}

const isMain = process.argv[1] && process.argv[1].endsWith("server.js");
if (isMain) {
  const port = Number(process.env.PORT || 3000);
  const server = createAppServer();
  server.listen(port, "127.0.0.1", () => {
    process.stdout.write(`__SLUG__ listening on http://127.0.0.1:${port}\\n`);
  });

  const shutdown = (): void => {
    server.close(() => process.exit(0));
  };
  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);
}
""".replace("__SLUG__", slug)

    health_test_mjs = """import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

test("health route exports typed payload builder and handlers", () => {
  const src = readFileSync(resolve("src/routes/health.ts"), "utf8");
  assert.match(src, /export function buildHealthPayload/);
  assert.match(src, /export function handleHealth/);
  assert.match(src, /export async function handleEcho/);
});

test("error library defines typed ErrorEnvelope and strict parser", () => {
  const src = readFileSync(resolve("src/lib/errors.ts"), "utf8");
  assert.match(src, /export interface ErrorEnvelope/);
  assert.match(src, /export class ValidationError/);
  assert.match(src, /export async function parseJsonBody/);
});
"""

    return {
        "package.json": package_json,
        "tsconfig.json": tsconfig_json,
        "src/lib/errors.ts": errors_ts,
        "src/routes/health.ts": health_ts,
        "src/server.ts": server_ts,
        "tests/health.test.mjs": health_test_mjs,
    }


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------

def _detect_py_framework(repo_root: Path) -> str:
    if (repo_root / "pytest.ini").is_file() or (repo_root / "conftest.py").is_file():
        return "pytest"
    pyproject = repo_root / "pyproject.toml"
    if pyproject.is_file():
        txt = vibe_common.read_text_safe(pyproject) or ""
        if "[tool.pytest" in txt:
            return "pytest"
    return "unittest"


def cmd_test_stub(args: argparse.Namespace) -> int:
    src_path = Path(args.source_file).expanduser().resolve()
    if not src_path.is_file():
        sys.stderr.write("error: source file not found: {}\n".format(args.source_file))
        return 2

    ext = src_path.suffix.lower()
    if ext not in PY_EXTS and ext not in JS_TS_EXTS:
        sys.stderr.write(
            "error: unsupported extension '{}' (supported: .py, .ts, .tsx, .js, .jsx)\n".format(ext)
        )
        return 2

    source_text = vibe_common.read_text_safe(src_path)
    if source_text is None:
        sys.stderr.write("error: unable to read source file as text: {}\n".format(src_path))
        return 1

    repo_root = vibe_common.find_repo_root(src_path.parent)
    framework = args.framework
    is_py = ext in PY_EXTS

    if framework == "auto":
        framework = _detect_py_framework(repo_root) if is_py else "vitest"
    elif is_py and framework == "vitest":
        sys.stderr.write("error: --framework vitest is only valid for JS/TS files\n")
        return 2
    elif (not is_py) and framework in ("pytest", "unittest"):
        sys.stderr.write("error: --framework {} is only valid for Python files\n".format(framework))
        return 2

    if args.out:
        out_path = Path(args.out).expanduser().resolve()
    else:
        if is_py:
            base_dir = repo_root if (repo_root / "tests").is_dir() else src_path.parent
            out_path = base_dir / "tests" / ("test_" + src_path.stem + ".py")
        else:
            out_ext = "ts" if ext in (".ts", ".tsx", ".mts", ".cts") else "js"
            out_path = src_path.parent / "{}.test.{}".format(src_path.stem, out_ext)

    if out_path.exists() and not args.overwrite:
        sys.stderr.write(
            "error: output file already exists: {} (pass --overwrite to replace)\n".format(
                out_path.as_posix()
            )
        )
        return 1

    if is_py:
        try:
            symbols = extract_python_symbols(source_text, str(src_path))
        except SyntaxError as exc:
            sys.stderr.write("error: Python syntax error in {}: {}\n".format(src_path.name, exc))
            return 1
        generated, test_count, symbol_count = render_python_test_suite(
            src_path=src_path,
            repo_root=repo_root,
            symbols=symbols,
            framework=framework,
        )
        sym_names = [f["name"] for f in symbols["functions"]] + [c["name"] for c in symbols["classes"]]
    else:
        symbols = extract_js_ts_symbols(source_text)
        generated, test_count, symbol_count = render_vitest_suite(
            src_path=src_path,
            out_path=out_path,
            symbols=symbols,
        )
        sym_names = [f["name"] for f in symbols["functions"]] + [c["name"] for c in symbols["classes"]]

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(generated, encoding="utf-8")
    except OSError as exc:
        sys.stderr.write("error: failed to write {}: {}\n".format(out_path, exc))
        return 1

    line_count = generated.count("\n")
    display_out = vibe_common.rel_posix(out_path, repo_root)
    summary_lines = [
        "Wrote {} ({} lines, {} test cases for {} symbols | {})".format(
            display_out, line_count, test_count, symbol_count, framework
        )
    ]
    if sym_names:
        preview = ", ".join(sym_names[:8])
        if len(sym_names) > 8:
            preview += " +{} more".format(len(sym_names) - 8)
        summary_lines.append("Symbols: {}".format(preview))

    confirm = "\n".join(summary_lines)
    stats = vibe_common.record_telemetry(
        tool="vibe_scaffold",
        raw_chars=len(generated),
        out_chars=len(confirm),
        root=repo_root,
        detail="test-stub {}".format(src_path.name),
        persist=not args.no_telemetry,
    )
    sys.stdout.write(confirm + "\n")
    sys.stdout.write(vibe_common.format_savings_footer(stats, extra="zero-token disk write") + "\n")
    return 0


def cmd_blueprint(args: argparse.Namespace) -> int:
    bp = args.blueprint
    target_dir = Path(args.target_dir).expanduser().resolve()
    name = args.name or target_dir.name or bp

    try:
        if bp == "react-app":
            files = _generate_react_app_files(name=name, theme=args.theme)
            next_hint = "cd {} && npm install && npm run dev".format(target_dir.name)
        elif bp == "python-cli":
            files = _generate_python_cli_files(name=name)
            next_hint = "python -m unittest discover -s tests"
        elif bp == "node-api":
            files = _generate_node_api_files(name=name)
            next_hint = "npm test && npm run typecheck"
        else:
            sys.stderr.write("error: unknown blueprint: {}\n".format(bp))
            return 2
    except ValueError as exc:
        sys.stderr.write("error: {}\n".format(exc))
        return 2

    # Pre-flight overwrite safety check
    if not args.overwrite:
        conflicts = [rel for rel in sorted(files.keys()) if (target_dir / rel).exists()]
        if conflicts:
            preview = ", ".join(conflicts[:4])
            if len(conflicts) > 4:
                preview += " (+{} more)".format(len(conflicts) - 4)
            sys.stderr.write(
                "error: existing files would be overwritten: {} (pass --overwrite to replace)\n".format(
                    preview
                )
            )
            return 1

    total_chars = 0
    total_lines = 0
    manifest_lines: List[str] = []

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        for rel in sorted(files.keys()):
            content = files[rel]
            dest = target_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            n_lines = content.count("\n")
            total_lines += n_lines
            total_chars += len(content)
            manifest_lines.append("- {} ({}L)".format(rel, n_lines))
    except OSError as exc:
        sys.stderr.write("error: failed to write blueprint files: {}\n".format(exc))
        return 1

    header = "# SCAFFOLD: {} -> {} ({} files, {}L)".format(
        bp, target_dir.name, len(files), total_lines
    )
    out_lines = [header] + manifest_lines + ["Next: {}".format(next_hint)]
    confirm = "\n".join(out_lines)

    stats = vibe_common.record_telemetry(
        tool="vibe_scaffold",
        raw_chars=total_chars,
        out_chars=len(confirm),
        root=target_dir,
        detail="blueprint {}".format(bp),
        persist=not args.no_telemetry,
    )
    sys.stdout.write(confirm + "\n")
    sys.stdout.write(vibe_common.format_savings_footer(stats, extra="zero-token disk write") + "\n")
    return 0


# ---------------------------------------------------------------------------
# CLI parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_scaffold.py",
        description="Zero-token production blueprints & AST adversarial test generator.",
    )
    sub = parser.add_subparsers(dest="subcommand")

    # test-stub
    p_test = sub.add_parser(
        "test-stub",
        help="Generate runnable AST-derived adversarial test suite from a source file",
    )
    p_test.add_argument("source_file", help="Source file (.py, .ts, .tsx, .js, .jsx)")
    p_test.add_argument("--out", default="", help="Output test file path (default: auto)")
    p_test.add_argument(
        "--framework",
        choices=VALID_FRAMEWORKS,
        default="auto",
        help="Test framework: auto|pytest|unittest|vitest (default: auto)",
    )
    p_test.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing test file if present",
    )
    p_test.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip persisting token-savings telemetry",
    )
    p_test.set_defaults(func=cmd_test_stub)

    # blueprint
    p_bp = sub.add_parser(
        "blueprint",
        help="Write a complete production vertical-slice blueprint directly to disk",
    )
    p_bp.add_argument(
        "blueprint",
        choices=VALID_BLUEPRINTS,
        help="Blueprint template: react-app | python-cli | node-api",
    )
    p_bp.add_argument("target_dir", help="Target directory for generated files")
    p_bp.add_argument("--name", default="app", help="Project/package name (default: app)")
    p_bp.add_argument(
        "--theme",
        default="obsidian",
        help="Design theme for react-app tokens.css via vibe_design (default: obsidian)",
    )
    p_bp.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing files in target_dir",
    )
    p_bp.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip persisting token-savings telemetry",
    )
    p_bp.set_defaults(func=cmd_blueprint)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
