#!/usr/bin/env python3
"""vibe_verify.py - Unified Auto-Detecting Quality & Verification Gate for Vibe Overdrive.

Auto-detects project stack(s) (Node/TS, Python, Rust, Go, Dart/Flutter), executes
all relevant verification checks (syntax, typecheck, lint, test) in one pass,
compresses outputs via vibe_run, and emits a single deduplicated scorecard.

Strictly Python 3.8+ standard library, Windows & Unix safe.
"""
from __future__ import annotations

import argparse
import json
import os
import py_compile
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common  # noqa: E402
import vibe_run  # noqa: E402


VALID_CATEGORIES = ("syntax", "typecheck", "lint", "test")


class CheckSpec:
    """Definition of a single verification check to execute."""

    def __init__(
        self,
        name: str,
        category: str,
        mode: str,
        cmd: Optional[List[str]] = None,
        kind: str = "subprocess",
        py_files: Optional[List[Path]] = None,
    ) -> None:
        self.name = name
        self.category = category
        self.mode = mode
        self.cmd = cmd or []
        self.kind = kind  # "subprocess" or "py_compile"
        self.py_files = py_files or []


class CheckResult:
    """Captured and compressed result of a single verification check."""

    def __init__(
        self,
        name: str,
        category: str,
        passed: bool,
        elapsed: float,
        summary: str,
        details: List[str],
        raw_chars: int,
        log_rel: str = "",
    ) -> None:
        self.name = name
        self.category = category
        self.passed = passed
        self.elapsed = elapsed
        self.summary = summary
        self.details = details
        self.raw_chars = raw_chars
        self.log_rel = log_rel


# ---------------------------------------------------------------------------
# Environment & Stack Helpers
# ---------------------------------------------------------------------------

def _find_node_bin(root: Path, name: str) -> Optional[str]:
    """Locate a Node binary in local node_modules/.bin first, then PATH."""
    bin_dir = root / "node_modules" / ".bin"
    candidates = [bin_dir / (name + ".cmd"), bin_dir / name] if os.name == "nt" else [bin_dir / name]
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which(name)


def _read_json_safe(path: Path) -> Dict[str, Any]:
    text = vibe_common.read_text_safe(path, max_bytes=512 * 1024)
    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _git_modified_files(root: Path) -> List[Path]:
    """Return modified/untracked files from git status if inside a git repo."""
    if not (root / ".git").exists() or not shutil.which("git"):
        return []
    rc, out, _ = vibe_run.run_command_capture(["git", "status", "--porcelain"], cwd=root, timeout=10)
    if rc != 0 or not out.strip():
        return []
    paths: List[Path] = []
    for ln in out.splitlines():
        if len(ln) < 4:
            continue
        rel = ln[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1].strip()
        p = (root / rel).resolve()
        if p.is_file():
            paths.append(p)
    return paths


def _has_python_tests(root: Path, py_files: List[Path]) -> bool:
    if (root / "tests").is_dir() or (root / "test").is_dir():
        return True
    for p in py_files:
        name = p.name
        if name.startswith("test_") or name.endswith("_test.py"):
            return True
    return False


# ---------------------------------------------------------------------------
# Stack Auto-Detection & Plan Builder
# ---------------------------------------------------------------------------

def discover_checks(
    root: Path,
    allowed_categories: Set[str],
    fast: bool,
    explicit_only: bool,
    target_files: List[Path],
) -> Tuple[List[str], List[CheckSpec]]:
    """Detect stacks in root and assemble ordered CheckSpecs."""
    stacks: List[str] = []
    checks: List[CheckSpec] = []

    run_tests = ("test" in allowed_categories) and (not fast or explicit_only)
    target_py = [p for p in target_files if p.suffix.lower() == ".py"]
    target_js = [p for p in target_files if p.suffix.lower() in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")]

    # --- 1. Python ---
    all_py_files: List[Path] = []
    has_py_manifest = any((root / m).exists() for m in ("pyproject.toml", "setup.py", "requirements.txt", "Pipfile"))
    if target_py:
        all_py_files = target_py
    else:
        all_py_files = vibe_common.iter_source_files(root, include_exts={".py"}, max_files=500)

    if has_py_manifest or all_py_files:
        stacks.append("python")
        # 1a. Instant zero-dep syntax check via py_compile
        if "syntax" in allowed_categories and all_py_files:
            syntax_files = target_py
            if not syntax_files and fast:
                dirty_py = [p for p in _git_modified_files(root) if p.suffix.lower() == ".py"]
                syntax_files = dirty_py if dirty_py else all_py_files
            elif not syntax_files:
                syntax_files = all_py_files
            checks.append(CheckSpec(
                name="py-syntax",
                category="syntax",
                mode="build",
                kind="py_compile",
                py_files=syntax_files,
            ))

        # 1b. Python linter (ruff preferred, fallback flake8)
        if "lint" in allowed_categories:
            ruff_bin = shutil.which("ruff")
            flake8_bin = shutil.which("flake8")
            if ruff_bin:
                cmd = [ruff_bin, "check", "--output-format=concise"]
                if target_py:
                    cmd.extend(vibe_common.rel_posix(p, root) for p in target_py)
                checks.append(CheckSpec("ruff", "lint", "lint", cmd))
            elif flake8_bin and (root / ".flake8").exists():
                cmd = [flake8_bin]
                if target_py:
                    cmd.extend(vibe_common.rel_posix(p, root) for p in target_py)
                checks.append(CheckSpec("flake8", "lint", "lint", cmd))

        # 1c. Python typecheck (pyright / mypy only if installed AND configured or explicitly requested)
        if "typecheck" in allowed_categories:
            pyright_bin = shutil.which("pyright") or shutil.which("basedpyright")
            mypy_bin = shutil.which("mypy")
            has_pyright_cfg = (root / "pyrightconfig.json").exists()
            has_mypy_cfg = any((root / m).exists() for m in ("mypy.ini", ".mypy.ini", "pyproject.toml"))
            if pyright_bin and (has_pyright_cfg or (explicit_only and "typecheck" in allowed_categories)):
                cmd = [pyright_bin]
                if target_py:
                    cmd.extend(vibe_common.rel_posix(p, root) for p in target_py)
                checks.append(CheckSpec("pyright", "typecheck", "build", cmd))
            elif mypy_bin and (has_mypy_cfg or (explicit_only and "typecheck" in allowed_categories)):
                cmd = [mypy_bin, "--no-color-output"]
                if target_py:
                    cmd.extend(vibe_common.rel_posix(p, root) for p in target_py)
                else:
                    cmd.append(".")
                checks.append(CheckSpec("mypy", "typecheck", "build", cmd))

        # 1d. Python tests (pytest)
        if run_tests:
            pytest_bin = shutil.which("pytest")
            if pytest_bin and (target_py or _has_python_tests(root, all_py_files)):
                cmd = [pytest_bin, "-q", "--tb=short", "--no-header"]
                if target_py:
                    test_targets = [p for p in target_py if p.name.startswith("test_") or p.name.endswith("_test.py")]
                    if test_targets:
                        cmd.extend(vibe_common.rel_posix(p, root) for p in test_targets)
                checks.append(CheckSpec("pytest", "test", "test", cmd))

    # --- 2. Node / TypeScript ---
    pkg_json_path = root / "package.json"
    if pkg_json_path.is_file():
        stacks.append("node")
        pkg = _read_json_safe(pkg_json_path)
        scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
        deps = {}
        for dep_key in ("dependencies", "devDependencies"):
            d = pkg.get(dep_key)
            if isinstance(d, dict):
                deps.update(d)

        # 2a. TypeScript typecheck
        if "typecheck" in allowed_categories and (root / "tsconfig.json").is_file():
            tsc_bin = _find_node_bin(root, "tsc")
            if tsc_bin:
                checks.append(CheckSpec("tsc", "typecheck", "build", [tsc_bin, "--noEmit", "--pretty", "false"]))
            elif "typecheck" in scripts and shutil.which("npm"):
                checks.append(CheckSpec("typecheck", "typecheck", "build", ["npm", "run", "typecheck"]))

        # 2b. Node lint (biome / eslint / npm run lint)
        if "lint" in allowed_categories:
            biome_bin = _find_node_bin(root, "biome")
            eslint_bin = _find_node_bin(root, "eslint")
            if biome_bin and ("@biomejs/biome" in deps or (root / "biome.json").is_file()):
                cmd = [biome_bin, "check"]
                if target_js:
                    cmd.extend(vibe_common.rel_posix(p, root) for p in target_js)
                checks.append(CheckSpec("biome", "lint", "lint", cmd))
            elif eslint_bin and target_js:
                cmd = [eslint_bin, "--no-color"] + [vibe_common.rel_posix(p, root) for p in target_js]
                checks.append(CheckSpec("eslint", "lint", "lint", cmd))
            elif "lint" in scripts and shutil.which("npm"):
                checks.append(CheckSpec("lint", "lint", "lint", ["npm", "run", "lint"]))
            elif eslint_bin and any((root / f).exists() for f in (
                ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", "eslint.config.js", "eslint.config.mjs"
            )):
                checks.append(CheckSpec("eslint", "lint", "lint", [eslint_bin, "--no-color", "."]))

        # 2c. Node tests (vitest / jest / npm test)
        if run_tests:
            test_script = str(scripts.get("test", "")).strip()
            is_placeholder = "no test specified" in test_script.lower()
            vitest_bin = _find_node_bin(root, "vitest")
            jest_bin = _find_node_bin(root, "jest")
            if vitest_bin and ("vitest" in deps or "vitest" in test_script):
                cmd = [vitest_bin, "run"]
                if target_js:
                    cmd.extend(vibe_common.rel_posix(p, root) for p in target_js)
                checks.append(CheckSpec("vitest", "test", "test", cmd))
            elif jest_bin and ("jest" in deps or "jest" in test_script):
                cmd = [jest_bin, "--ci", "--no-color"]
                if target_js:
                    cmd.extend(vibe_common.rel_posix(p, root) for p in target_js)
                checks.append(CheckSpec("jest", "test", "test", cmd))
            elif test_script and not is_placeholder and shutil.which("npm"):
                checks.append(CheckSpec("npm-test", "test", "test", ["npm", "test"]))

    # --- 3. Rust ---
    if (root / "Cargo.toml").is_file() and shutil.which("cargo"):
        stacks.append("rust")
        if "typecheck" in allowed_categories:
            checks.append(CheckSpec("cargo-check", "typecheck", "build", ["cargo", "check", "--message-format=short"]))
        if "lint" in allowed_categories and (not fast or explicit_only):
            checks.append(CheckSpec("clippy", "lint", "lint", ["cargo", "clippy", "--message-format=short"]))
        if run_tests:
            checks.append(CheckSpec("cargo-test", "test", "test", ["cargo", "test"]))

    # --- 4. Go ---
    if (root / "go.mod").is_file() and shutil.which("go"):
        stacks.append("go")
        if "typecheck" in allowed_categories:
            checks.append(CheckSpec("go-vet", "typecheck", "build", ["go", "vet", "./..."]))
        if run_tests:
            checks.append(CheckSpec("go-test", "test", "test", ["go", "test", "./..."]))

    # --- 5. Dart / Flutter ---
    pubspec = root / "pubspec.yaml"
    if pubspec.is_file():
        pub_text = vibe_common.read_text_safe(pubspec, max_bytes=128 * 1024) or ""
        is_flutter = "sdk: flutter" in pub_text
        stacks.append("flutter" if is_flutter else "dart")
        dart_bin = shutil.which("dart")
        flutter_bin = shutil.which("flutter")
        if "typecheck" in allowed_categories or "lint" in allowed_categories:
            if dart_bin:
                checks.append(CheckSpec("dart-analyze", "typecheck", "build", [dart_bin, "analyze"]))
            elif flutter_bin:
                checks.append(CheckSpec("flutter-analyze", "typecheck", "build", [flutter_bin, "analyze"]))
        if run_tests and (root / "test").is_dir():
            if is_flutter and flutter_bin:
                checks.append(CheckSpec("flutter-test", "test", "test", [flutter_bin, "test"]))
            elif dart_bin:
                checks.append(CheckSpec("dart-test", "test", "test", [dart_bin, "test"]))

    return stacks, checks


# ---------------------------------------------------------------------------
# Check Execution
# ---------------------------------------------------------------------------

def _run_py_compile_check(spec: CheckSpec, root: Path) -> CheckResult:
    t0 = time.monotonic()
    errors: List[str] = []
    raw_chars = 0
    for fpath in spec.py_files:
        try:
            py_compile.compile(str(fpath), doraise=True)
            raw_chars += 40  # equivalent per-file shell output avoided
        except py_compile.PyCompileError as exc:
            rel = vibe_common.rel_posix(fpath, root)
            exc_msg = str(exc).replace("\n", " ").strip()
            raw_chars += len(exc_msg) + 80
            # Extract clean SyntaxError line info if present
            orig = exc.exc_value
            if isinstance(orig, SyntaxError) and orig.lineno:
                errors.append("{}:{} SyntaxError: {}".format(rel, orig.lineno, orig.msg))
            else:
                errors.append("{}: {}".format(rel, exc_msg[:180]))
        except OSError as exc:
            rel = vibe_common.rel_posix(fpath, root)
            errors.append("{}: OSError: {}".format(rel, exc))
            raw_chars += 100

    elapsed = time.monotonic() - t0
    if not errors:
        return CheckResult(
            name=spec.name,
            category=spec.category,
            passed=True,
            elapsed=elapsed,
            summary="{} files".format(len(spec.py_files)),
            details=[],
            raw_chars=max(raw_chars, len(spec.py_files) * 40),
        )
    return CheckResult(
        name=spec.name,
        category=spec.category,
        passed=False,
        elapsed=elapsed,
        summary="{} syntax errors in {} files".format(len(errors), len(errors)),
        details=errors,
        raw_chars=max(raw_chars, len("\n".join(errors))),
    )


def run_check(spec: CheckSpec, root: Path, per_check_budget: int) -> CheckResult:
    if spec.kind == "py_compile":
        return _run_py_compile_check(spec, root)

    cmd_display = " ".join(spec.cmd)
    rc, raw_text, elapsed = vibe_run.run_command_capture(spec.cmd, cwd=root, timeout=180)
    compressed, was_compressed, meta = vibe_run.compress_output(
        raw_text=raw_text,
        mode=spec.mode,
        cmd_str=cmd_display,
        exit_code=rc,
        max_lines=25,
        budget_tokens=per_check_budget,
        keep_pass=False,
    )

    passed = (rc == 0)
    summary = str(meta.get("summary") or "").strip()
    if not summary:
        if passed:
            summary = "0 errors" if spec.category in ("typecheck", "lint") else "ok"
        else:
            summary = "exit {}".format(rc)

    details: List[str] = []
    log_rel = ""
    if not passed:
        details = [ln for ln in compressed.splitlines() if ln.strip()]
        if raw_text.strip() and (was_compressed or len(raw_text) > 400):
            log_path = vibe_run.save_raw_log(root, "verify_" + spec.name, raw_text)
            if log_path is not None:
                log_rel = vibe_common.rel_posix(log_path, root)

    return CheckResult(
        name=spec.name,
        category=spec.category,
        passed=passed,
        elapsed=elapsed,
        summary=summary,
        details=details,
        raw_chars=len(raw_text),
        log_rel=log_rel,
    )


# ---------------------------------------------------------------------------
# Scorecard Formatting & CLI
# ---------------------------------------------------------------------------

def format_scorecard(
    project_name: str,
    stacks: List[str],
    results: List[CheckResult],
    total_elapsed: float,
    budget_tokens: int,
) -> str:
    failed = [r for r in results if not r.passed]
    total = len(results)
    if total == 0:
        stack_str = ", ".join(stacks) if stacks else "unknown"
        return "# VERIFY: {} [SKIP: 0 runnable checks | stack={} | {:.1f}s]".format(
            project_name, stack_str, total_elapsed
        )

    if failed:
        status_hdr = "FAIL: {}/{} checks failed".format(len(failed), total)
    else:
        status_hdr = "PASS: {}/{} checks".format(total, total)

    lines: List[str] = [
        "# VERIFY: {} [{} | {:.1f}s]".format(project_name, status_hdr, total_elapsed)
    ]

    # Budget detail lines across failing checks
    fail_count = max(1, len(failed))
    max_detail_lines = max(4, int((budget_tokens / 18) / fail_count))

    for res in results:
        tag = "PASS" if res.passed else "FAIL"
        label = res.category if res.name == res.category else "{} ({})".format(res.category, res.name)
        lines.append("- {}: {} ({})".format(label, tag, res.summary))
        if not res.passed and res.details:
            shown = res.details[:max_detail_lines]
            for d in shown:
                lines.append("  " + d)
            if len(res.details) > max_detail_lines:
                lines.append("  (+{} more lines)".format(len(res.details) - max_detail_lines))
            if res.log_rel:
                lines.append("  log: {}".format(res.log_rel))

    # Enforce overall scorecard token budget
    final_lines, _ = vibe_run.enforce_limits(lines, max_lines=120, budget_tokens=budget_tokens)
    return "\n".join(final_lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_verify.py",
        description="Auto-detect project stack and run unified verification checks with compressed output.",
        epilog=(
            "Examples:\n"
            "  python vibe_verify.py .\n"
            "  python vibe_verify.py --fast --only syntax,typecheck,lint\n"
            "  python vibe_verify.py --files src/api.py,tests/test_api.py\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Project directory or file path (default: current directory).",
    )
    p.add_argument(
        "--fast",
        action="store_true",
        help="Fast mode: skip slow full-suite tests and clippy unless explicitly requested via --only.",
    )
    p.add_argument(
        "--only",
        type=str,
        default=None,
        help="Comma-separated check categories to run: syntax,typecheck,lint,test.",
    )
    p.add_argument(
        "--files",
        type=str,
        default=None,
        help="Comma-separated target files to scope syntax/lint/test checks.",
    )
    p.add_argument(
        "--budget",
        type=int,
        default=1000,
        help="Approximate token budget for the combined scorecard (default: 1000).",
    )
    p.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Do not persist token-savings telemetry to .vibe/telemetry.jsonl.",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    target_path = Path(args.path).resolve()
    if not target_path.exists():
        sys.stderr.write("error: path does not exist: {}\n".format(args.path))
        return 2

    target_files: List[Path] = []
    if target_path.is_file():
        root = vibe_common.find_repo_root(target_path.parent)
        target_files.append(target_path)
    else:
        root = vibe_common.find_repo_root(target_path)

    # Parse --only
    explicit_only = False
    if args.only:
        explicit_only = True
        requested = [c.strip().lower() for c in args.only.split(",") if c.strip()]
        invalid = [c for c in requested if c not in VALID_CATEGORIES]
        if invalid:
            sys.stderr.write(
                "error: invalid --only category: {} (valid: {})\n".format(
                    ", ".join(invalid), ", ".join(VALID_CATEGORIES)
                )
            )
            return 2
        allowed_categories: Set[str] = set(requested)
    else:
        allowed_categories = set(VALID_CATEGORIES)

    # Parse --files
    if args.files:
        for raw_f in args.files.split(","):
            f_str = raw_f.strip()
            if not f_str:
                continue
            p = Path(f_str)
            if not p.is_absolute():
                cand = (root / p).resolve()
                if not cand.exists():
                    cand = p.resolve()
                p = cand
            if not p.exists():
                sys.stderr.write("warning: target file not found (skipped): {}\n".format(f_str))
                continue
            if p.is_file() and p not in target_files:
                target_files.append(p)

    t_start = time.monotonic()
    stacks, checks = discover_checks(
        root=root,
        allowed_categories=allowed_categories,
        fast=args.fast,
        explicit_only=explicit_only,
        target_files=target_files,
    )

    budget = max(100, args.budget)
    per_check_budget = max(150, int(budget / max(1, len(checks))))
    results: List[CheckResult] = []
    for spec in checks:
        results.append(run_check(spec, root, per_check_budget))

    total_elapsed = time.monotonic() - t_start
    scorecard = format_scorecard(
        project_name=root.name or str(root),
        stacks=stacks,
        results=results,
        total_elapsed=total_elapsed,
        budget_tokens=budget,
    )

    total_raw_chars = sum(r.raw_chars for r in results)
    stats = vibe_common.record_telemetry(
        tool="vibe_verify",
        raw_chars=max(total_raw_chars, len(scorecard)),
        out_chars=len(scorecard),
        root=root,
        detail="{} checks ({})".format(len(results), ",".join(stacks) or "none"),
        persist=not args.no_telemetry,
    )
    footer = vibe_common.format_savings_footer(stats)
    sys.stdout.write(scorecard + "\n" + footer + "\n")

    any_failed = any(not r.passed for r in results)
    return 1 if any_failed else 0


if __name__ == "__main__":
    sys.exit(main())
