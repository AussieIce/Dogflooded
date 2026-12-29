#!/usr/bin/env python3
"""Dogflooded v1.8.0 — VibeDSL v2 Compact 1-Turn Command & Zero-Echo AST Patch Language.

Why VibeDSL instead of inventing a new language for user apps:
  LLMs lose accuracy when forced to write application code in an unfamiliar custom language,
  burning tokens on syntax retries. VibeDSL keeps user apps in native languages (25+ supported)
  while giving the AI an ultra-terse, deterministic 1-turn micro-language for inspection,
  traceback root-cause slicing, zero-echo AST mutations (`@sub`, `@after`, `@before`, `@del_sym`),
  and sub-second targeted test verification (-85% to -99.5% output tokens).

Supported Directives (newline or `;` separated):
  @autopilot "<task_or_traceback>" [budget=1100]
  @trace_err "<pasted_stack_trace>" [budget=1100]
  @sig <target1> [target2 ...]
  @slice <target1> [target2 ...] [-s] [-m] [-r] [max=120]
  @ground <query>
  @search "<query>" [-d]
  @tests <file_or_symbol>
  @sub <file::Symbol> "<old>" -> "<new>" [sha=<sha12>] [all]
  @after <file::Symbol> "<anchor>" += "<inserted_code>" [sha=<sha12>]
  @before <file::Symbol> "<anchor>" += "<inserted_code>" [sha=<sha12>]
  @del_sym <file::Symbol> [sha=<sha12>]
  @verify [targeted|fast|full]
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import shlex
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import vibe_apply  # noqa: E402
import vibe_autopilot  # noqa: E402
import vibe_common as vc  # noqa: E402
import vibe_ground  # noqa: E402
import vibe_search  # noqa: E402
import vibe_ship  # noqa: E402
import vibe_slice  # noqa: E402
import vibe_split  # noqa: E402


def _split_statements(program: str) -> List[str]:
    """Split a VibeDSL program on newlines and top-level unquoted semicolons."""
    stmts: List[str] = []
    cur: List[str] = []
    quote: Optional[str] = None
    escaped = False

    for ch in program:
        if escaped:
            cur.append(ch)
            escaped = False
            continue
        if ch == "\\" and quote is not None:
            cur.append(ch)
            escaped = True
            continue
        if quote is not None:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            cur.append(ch)
            continue
        if ch in ("\n", ";"):
            s = "".join(cur).strip()
            if s and not s.startswith("#"):
                stmts.append(s)
            cur = []
            continue
        cur.append(ch)

    tail = "".join(cur).strip()
    if tail and not tail.startswith("#"):
        stmts.append(tail)
    return stmts


def _unescape_code(raw: str) -> str:
    """Decode `\\n` and `\\t` escapes inside VibeDSL single-line code operands."""
    return raw.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "    ")


def _capture_main(fn: Any, argv: List[str]) -> Tuple[int, str]:
    out_b = io.StringIO()
    err_b = io.StringIO()
    rc = 0
    try:
        with contextlib.redirect_stdout(out_b), contextlib.redirect_stderr(err_b):
            res = fn(argv)
            rc = int(res) if isinstance(res, int) else 0
    except SystemExit as exc:
        rc = int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    combined = "\n".join(x.strip() for x in (out_b.getvalue(), err_b.getvalue()) if x.strip())
    return rc, combined


def execute_dsl(root: Path, program: str) -> Tuple[str, bool]:
    """Compile and execute a VibeDSL v2 program against `root` in a single turn."""
    root = root.resolve()
    expanded_prog = vibe_split.decompress_wire(program)
    stmts = _split_statements(expanded_prog)
    if not stmts:
        return "Error: empty VibeDSL program.", True

    outputs: List[str] = []
    pending_edits: List[Dict[str, Any]] = []
    touched_rels: List[str] = []
    touched_syms: List[str] = []
    had_err = False

    def _flush_edits() -> None:
        nonlocal pending_edits, had_err
        if not pending_edits:
            return
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", prefix="vibe_dsl_edit_", encoding="utf-8", delete=False
            ) as tf:
                json.dump({"edits": pending_edits}, tf, ensure_ascii=False)
                tmp_path = tf.name
            rc, rep = _capture_main(
                vibe_apply.main, ["apply", str(root), "--spec", tmp_path, "--fast", "--rollback-on-block", "--no-ship"]
            )
            if rc != 0:
                had_err = True
            outputs.append(rep)
        finally:
            pending_edits = []
            if tmp_path:
                try:
                    Path(tmp_path).unlink()
                except OSError:
                    pass

    for idx, raw_stmt in enumerate(stmts, 1):
        try:
            toks = shlex.split(raw_stmt, posix=True)
        except ValueError as exc:
            return f"Error [stmt #{idx}]: invalid quoting in `{raw_stmt}` ({exc})", True
        if not toks:
            continue

        op = toks[0].lower()
        if not op.startswith("@"):
            op = "@" + op
        rest = toks[1:]

        if op in ("@sub", "@after", "@before"):
            sep_tok = "->" if op == "@sub" else "+="
            if sep_tok in rest:
                sep_i = rest.index(sep_tok)
                if sep_i < 2 or sep_i + 1 >= len(rest):
                    return f"Error [stmt #{idx}]: `{op}` expects `{op} file::Symbol \"anchor\" {sep_tok} \"code\"`", True
                target_spec = rest[0]
                lhs = _unescape_code(rest[sep_i - 1])
                rhs = _unescape_code(rest[sep_i + 1])
                opts = rest[sep_i + 2 :]
            elif len(rest) >= 3:
                target_spec, lhs, rhs = rest[0], _unescape_code(rest[1]), _unescape_code(rest[2])
                opts = rest[3:]
            else:
                return f"Error [stmt #{idx}]: `{op}` expects 3 arguments", True

            sha_val = None
            rep_all = False
            for o in opts:
                if o.startswith("sha="):
                    sha_val = o.split("=", 1)[1].strip()
                elif o == "all":
                    rep_all = True

            if "::" not in target_spec and op != "@sub":
                return f"Error [stmt #{idx}]: `{op}` requires `file::Symbol` target", True

            if "::" in target_spec:
                f_rel, sym_name = target_spec.split("::", 1)
                edit_obj: Dict[str, Any] = {"file": f_rel, "symbol": sym_name}
                if op == "@sub":
                    edit_obj["sub"] = [{"old": lhs, "new": rhs, "all": rep_all}]
                elif op == "@after":
                    edit_obj["insert_after"] = [lhs, rhs]
                else:
                    edit_obj["insert_before"] = [lhs, rhs]
                if sha_val:
                    edit_obj["expect_sha256"] = sha_val
                touched_rels.append(f_rel)
                touched_syms.append(sym_name)
            else:
                edit_obj = {"file": target_spec, "target": lhs, "replace": rhs, "all": rep_all}
                touched_rels.append(target_spec)
            pending_edits.append(edit_obj)
            continue

        if op == "@del_sym":
            if not rest or "::" not in rest[0]:
                return f"Error [stmt #{idx}]: `@del_sym` expects `@del_sym file::Symbol [sha=...]`", True
            f_rel, sym_name = rest[0].split("::", 1)
            edit_obj = {"file": f_rel, "symbol": sym_name, "delete_symbol": True}
            for o in rest[1:]:
                if o.startswith("sha="):
                    edit_obj["expect_sha256"] = o.split("=", 1)[1].strip()
            touched_rels.append(f_rel)
            touched_syms.append(sym_name)
            pending_edits.append(edit_obj)
            continue

        _flush_edits()
        if had_err:
            break

        if op in ("@autopilot", "@trace_err"):
            budget = 1150
            q_parts = []
            for r in rest:
                if r.startswith("budget="):
                    try:
                        budget = max(300, int(r.split("=", 1)[1]))
                    except ValueError:
                        pass
                else:
                    q_parts.append(r)
            outputs.append(vibe_autopilot.build_autopilot_pack(root, " ".join(q_parts), budget=budget))

        elif op == "@sig":
            if not rest:
                had_err = True
                outputs.append("Error: `@sig` requires at least 1 target.")
            else:
                rc, out = _capture_main(
                    vibe_slice.main, ["--root", str(root), "--signatures", "--no-telemetry"] + rest
                )
                if rc != 0:
                    had_err = True
                outputs.append(out)

        elif op == "@slice":
            s_argv = ["--root", str(root), "--no-telemetry"]
            targets = []
            for r in rest:
                if r in ("-s", "--skeleton", "-sm", "-ms"):
                    if "--skeleton" not in s_argv:
                        s_argv.append("--skeleton")
                    if r in ("-sm", "-ms") and "--minify" not in s_argv:
                        s_argv.append("--minify")
                elif r in ("-m", "--minify"):
                    s_argv.append("--minify")
                elif r in ("-r", "--raw", "--raw-unredacted"):
                    s_argv.append("--raw-unredacted")
                elif r.startswith("max="):
                    s_argv.extend(["--max-lines", r.split("=", 1)[1]])
                else:
                    targets.append(r)
            if not targets:
                had_err = True
                outputs.append("Error: `@slice` requires at least 1 target.")
            else:
                rc, out = _capture_main(vibe_slice.main, s_argv + targets)
                if rc != 0:
                    had_err = True
                outputs.append(out)

        elif op == "@ground":
            q = " ".join(rest).strip()
            outputs.append(vibe_ground.build_grounding_card(root, q, budget=420))

        elif op == "@search":
            defs = False
            q_parts = []
            for r in rest:
                if r in ("-d", "--defs"):
                    defs = True
                else:
                    q_parts.append(r)
            s_argv = [" ".join(q_parts), str(root), "--budget", "700"]
            if defs:
                s_argv.append("--defs")
            rc, out = _capture_main(vibe_search.main, s_argv)
            if rc != 0:
                had_err = True
            outputs.append(out)

        elif op == "@tests":
            rels = [r.split("::", 1)[0] for r in rest if "::" in r or "." in r]
            syms = [r.split("::", 1)[1] if "::" in r else r for r in rest]
            info = vibe_autopilot.discover_targeted_tests(root, rels or touched_rels, syms or touched_syms)
            outputs.append("# TARGETED TESTS: " + (info["cmd_str"] or "(none matched)"))

        elif op == "@verify":
            mode = rest[0].lower() if rest else "targeted"
            if mode == "targeted" and (touched_rels or touched_syms):
                t_rc, t_msg = vibe_autopilot.run_targeted_tests(root, touched_rels, touched_syms)
                if t_rc != 0:
                    had_err = True
                outputs.append(f"# TARGETED VERIFY: {t_msg}")
            else:
                sh_argv = [str(root), "--fast"] if mode != "full" else [str(root)]
                rc, out = _capture_main(vibe_ship.main, sh_argv)
                if rc != 0:
                    had_err = True
                outputs.append(out)

        else:
            return f"Error [stmt #{idx}]: unknown VibeDSL directive `{op}`", True

    _flush_edits()
    return "\n\n".join(o for o in outputs if o), had_err


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_dsl.py",
        description="Execute a compact 1-turn VibeDSL v2 inspection & zero-echo AST patch script.",
    )
    p.add_argument("program", help="VibeDSL script string (or '-' to read from stdin)")
    p.add_argument("path", nargs="?", default=".", help="Repository root (default: .)")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    args = build_arg_parser().parse_args(argv)
    root = Path(args.path).expanduser().resolve()
    if not root.exists():
        sys.stderr.write(f"error: path does not exist: {args.path}\n")
        return 2
    prog = sys.stdin.read() if args.program == "-" else args.program
    out, is_err = execute_dsl(root, prog)
    print(out)
    return 1 if is_err else 0


if __name__ == "__main__":
    raise SystemExit(main())
