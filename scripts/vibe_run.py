#!/usr/bin/env python3
"""vibe_run.py - Smart Command Runner & Stdout/Stderr Compressor for Dogflooded.

Executes shell/CLI commands, preserves exact exit codes, archives full raw output
to <root>/.vibe/logs/ when compressed or failed, and emits ultra-compact,
high-signal digests optimized for LLM context budgets.

Strictly Python 3.8+ standard library, Windows & Unix safe.
"""
from __future__ import annotations

import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common  # noqa: E402


# ---------------------------------------------------------------------------
# Constants & Regexes
# ---------------------------------------------------------------------------

import vibe_app_filter as _vaf

APP_MODES = tuple(a for a in _vaf.SUPPORTED_APPS if a != "generic")
VALID_MODES = ("auto", "test", "build", "git", "lint", "install", "raw") + APP_MODES

LIB_FRAME_MARKERS = (
    "node_modules",
    "site-packages",
    "dist-packages",
    "/_pytest/",
    "\\_pytest\\",
    "/pluggy/",
    "\\pluggy\\",
    "node:internal",
    "internal/modules",
    "jest-circus",
    "jest-runner",
    "jest-runtime",
    "vitest/dist",
    "@vitest/",
    "unittest/case.py",
    "unittest\\case.py",
    "unittest/suite.py",
    "unittest\\suite.py",
    "unittest/runner.py",
    "unittest\\runner.py",
    "runpy.py",
    "<frozen ",
    "/usr/lib/python",
    "\\python3",
    "\\lib\\threading.py",
    "\\lib\\subprocess.py",
)

GENERATED_DIFF_FILES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lockb",
    "bun.lock",
    "cargo.lock",
    "poetry.lock",
    "pipfile.lock",
    "uv.lock",
    "composer.lock",
    "gemfile.lock",
    "pubspec.lock",
    "go.sum",
    "flake.lock",
}

GENERATED_DIFF_SUFFIXES = (
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".chunk.js",
    ".map",
    ".snap",
    ".pb.go",
    ".pb.py",
    ".g.dart",
    ".freezed.dart",
    ".svg",
)

ERROR_LINE_RE = re.compile(
    r"(?:^|\b)(?:error|err!|fatal|failed|failure|exception|traceback|panic|panicked|"
    r"assertionerror|syntaxerror|typeerror|referenceerror|valueerror|importerror|"
    r"modulenotfounderror|keyerror|attributeerror|runtimeerror|segfault|cannot find|"
    r"not found|permission denied|command failed|npm err|ts\d{4}|e\d{4})(?:\b|:)",
    re.IGNORECASE,
)

WARNING_LINE_RE = re.compile(
    r"(?:^|\b)(?:warn|warning|deprecated|vulnerability|vulnerabilities)(?:\b|:)",
    re.IGNORECASE,
)

# Compiler / typecheck error patterns
TSC_ERR_RE = re.compile(
    r"^(?P<file>[^\s:(][^:(]*)\((?P<line>\d+),\d+\):\s*(?P<sev>error|warning)\s+(?P<code>TS\d+):\s*(?P<msg>.+)$"
)
TSC_COLON_RE = re.compile(
    r"^(?P<file>[^\s:][^:]*):(?P<line>\d+):\d+\s*-\s*(?P<sev>error|warning)\s+(?P<code>TS\d+):\s*(?P<msg>.+)$"
)
MYPY_ERR_RE = re.compile(
    r"^(?P<file>[^\s:][^:]*):(?P<line>\d+)(?::\d+)?:\s*(?P<sev>error|warning|note):\s*(?P<msg>.+?)(?:\s+\[(?P<code>[^\]]+)\])?$"
)
PYRIGHT_ERR_RE = re.compile(
    r"^\s*(?P<file>[^\s:][^:]*):(?P<line>\d+):\d+\s*-\s*(?P<sev>error|warning):\s*(?P<msg>.+?)(?:\s+\((?P<code>[^)]+)\))?$"
)
RUST_SHORT_RE = re.compile(
    r"^(?P<file>[^\s:][^:]*):(?P<line>\d+):\d+:\s*(?P<sev>error|warning)(?:\[(?P<code>[^\]]+)\])?:\s*(?P<msg>.+)$"
)
DART_ERR_RE = re.compile(
    r"^\s*(?P<sev>error|warning|info)\s*(?:•|-)\s*(?P<msg>.+?)\s*(?:•|-)\s*(?P<file>[^:]+):(?P<line>\d+):\d+\s*(?:•|-)\s*(?P<code>\S+)\s*$",
    re.IGNORECASE,
)
DART_ERR_ALT_RE = re.compile(
    r"^\s*(?P<sev>error|warning|info)\s*-\s*(?P<file>[^:]+):(?P<line>\d+):\d+\s*-\s*(?P<msg>.+?)\s*-\s*(?P<code>\S+)\s*$",
    re.IGNORECASE,
)
GO_ERR_RE = re.compile(
    r"^(?P<file>(?:\./)?[^\s:]+\.go):(?P<line>\d+)(?::\d+)?:\s*(?P<msg>.+)$"
)
GENERIC_FILE_ERR_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:)?[^\s:]+?\.[A-Za-z0-9_]+):(?P<line>\d+)(?::\d+)?:\s*(?P<msg>.+)$"
)

# Lint patterns
RUFF_FLAKE8_RE = re.compile(
    r"^(?P<file>[^\s:][^:]*):(?P<line>\d+):\d+:\s*(?P<code>[A-Z]+\d+)\s+(?P<msg>.+)$"
)
ESLINT_LINE_RE = re.compile(
    r"^\s*(?P<line>\d+):\d+\s+(?P<sev>error|warning)\s+(?P<msg>.+?)\s{2,}(?P<code>[\w/@-]+)\s*$"
)
PYLINT_LINE_RE = re.compile(
    r"^(?P<file>[^\s:][^:]*):(?P<line>\d+):\d+:\s*(?P<code>[CRWEF]\d{4}):\s*(?P<msg>.+?)(?:\s+\((?P<sym>[^)]+)\))?$"
)


# ---------------------------------------------------------------------------
# Text Normalization & Token Budgeting
# ---------------------------------------------------------------------------

def clean_terminal_text(raw_text: str) -> List[str]:
    """Normalize line endings, resolve CR overwrites, and strip ANSI codes."""
    if not raw_text:
        return []
    text = raw_text.replace("\r\n", "\n")
    raw_lines = text.split("\n")
    cleaned: List[str] = []
    for line in raw_lines:
        if "\r" in line:
            # Progress bars overwrite lines using bare \r: keep the final non-empty frame.
            parts = [p for p in line.split("\r") if p.strip()]
            line = parts[-1] if parts else ""
        line = vibe_common.strip_ansi(line).rstrip()
        cleaned.append(line)
    # Trim leading/trailing empty lines
    while cleaned and not cleaned[0].strip():
        cleaned.pop(0)
    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    return cleaned


def collapse_repeats(lines: List[str]) -> Tuple[List[str], bool]:
    """Collapse blank-line floods and runs of 3+ identical lines."""
    out: List[str] = []
    changed = False
    i = 0
    n = len(lines)
    while i < n:
        cur = lines[i]
        # Blank line flood
        if not cur.strip():
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            if j - i > 1:
                changed = True
            if out:
                out.append("")
            i = j
            continue
        # Repeated identical lines
        j = i + 1
        while j < n and lines[j] == cur:
            j += 1
        count = j - i
        if count >= 3:
            out.append(cur)
            out.append("  [repeated {} more times]".format(count - 1))
            changed = True
        else:
            for _ in range(count):
                out.append(cur)
        i = j
    return out, changed


def enforce_limits(
    lines: List[str],
    max_lines: int,
    budget_tokens: int,
) -> Tuple[List[str], bool]:
    """Enforce max_lines and budget_tokens while keeping head + tail intact."""
    truncated = False
    cur = list(lines)

    if max_lines > 0 and len(cur) > max_lines:
        truncated = True
        if max_lines <= 4:
            cur = cur[:max_lines]
        else:
            head_n = max(2, int(max_lines * 0.65))
            tail_n = max(1, max_lines - head_n - 1)
            omitted = len(cur) - head_n - tail_n
            cur = cur[:head_n] + ["[...{} lines omitted...]".format(omitted)] + cur[-tail_n:]

    if budget_tokens > 0:
        max_chars = int(budget_tokens * 3.7)
        joined = "\n".join(cur)
        if len(joined) > max_chars:
            truncated = True
            # First trim overly long individual lines (> 240 chars)
            trimmed: List[str] = []
            for ln in cur:
                if len(ln) > 240:
                    trimmed.append(ln[:220] + "... [truncated]")
                else:
                    trimmed.append(ln)
            cur = trimmed
            joined = "\n".join(cur)
            if len(joined) > max_chars:
                # Keep head + tail lines that fit within max_chars
                head_budget = int(max_chars * 0.65)
                tail_budget = max_chars - head_budget - 40
                head_lines: List[str] = []
                used = 0
                for ln in cur:
                    if used + len(ln) + 1 > head_budget and head_lines:
                        break
                    head_lines.append(ln)
                    used += len(ln) + 1
                tail_lines: List[str] = []
                used_tail = 0
                rem = cur[len(head_lines):]
                for ln in reversed(rem):
                    if used_tail + len(ln) + 1 > tail_budget and tail_lines:
                        break
                    tail_lines.append(ln)
                    used_tail += len(ln) + 1
                tail_lines.reverse()
                omitted_n = max(0, len(cur) - len(head_lines) - len(tail_lines))
                if omitted_n > 0:
                    cur = head_lines + ["[...{} lines omitted for token budget...]".format(omitted_n)] + tail_lines
                else:
                    cur = head_lines + tail_lines
                # Absolute hard char cap safety net
                final_text = "\n".join(cur)
                if len(final_text) > max_chars + 120:
                    cur = final_text[:max_chars].splitlines() + ["[...truncated to budget...]"]
    return cur, truncated


# ---------------------------------------------------------------------------
# Mode Detection
# ---------------------------------------------------------------------------

def detect_mode(cmd_str: str) -> str:
    """Auto-detect command category from command string."""
    s = " " + cmd_str.strip().lower() + " "
    tokens = cmd_str.strip().lower().split()
    first = Path(tokens[0]).name if tokens else ""
    if first.endswith(".exe") or first.endswith(".cmd") or first.endswith(".bat"):
        first = first[:-4]

    # Git
    if first == "git":
        return "git"

    # Install / package managers
    install_phrases = (
        " npm install", " npm i ", " npm ci", " pnpm install", " pnpm add",
        " yarn install", " yarn add", " pip install", " pip3 install",
        " uv pip install", " uv sync", " uv add", " poetry install",
        " cargo fetch", " pub get", " bundle install", " composer install",
        " dotnet restore", " go mod download", " go mod tidy",
    )
    if any(p in s for p in install_phrases):
        return "install"

    # Test runners
    test_bins = {"pytest", "py.test", "jest", "vitest", "mocha", "ava", "rspec", "phpunit", "ctest"}
    test_phrases = (
        " pytest", " -m pytest", " -m unittest", " unittest",
        " jest", " vitest", " mocha", " npm test", " npm run test",
        " pnpm test", " pnpm run test", " yarn test", " bun test",
        " cargo test", " go test", " flutter test", " dart test",
        " dotnet test", " mvn test", " gradle test", " playwright test",
    )
    if first in test_bins or any(p in s for p in test_phrases):
        return "test"

    # Linters
    lint_bins = {"eslint", "ruff", "flake8", "pylint", "biome", "stylelint", "golangci-lint", "rubocop", "shellcheck"}
    lint_phrases = (
        " eslint", " ruff", " flake8", " pylint", " biome",
        " cargo clippy", " npm run lint", " pnpm lint", " yarn lint",
        " prettier --check", " golangci-lint",
    )
    if first in lint_bins or any(p in s for p in lint_phrases):
        return "lint"

    # Build / typecheck
    build_bins = {"tsc", "mypy", "pyright", "basedpyright", "vite", "webpack", "esbuild", "rollup", "javac", "gcc", "g++", "clang"}
    build_phrases = (
        " tsc", " mypy", " pyright", " basedpyright", " py_compile",
        " vite build", " webpack", " next build", " nuxt build", " turbo ",
        " cargo check", " cargo build", " go build", " go vet",
        " dart analyze", " flutter analyze", " flutter build",
        " dotnet build", " npm run build", " npm run typecheck", " pnpm build", " yarn build",
    )
    if first in build_bins or any(p in s for p in build_phrases):
        return "build"

    # Connected creative, browser, game-engine, container, DB, and CI apps (10 apps)
    blender_bins = {"blender", "ffmpeg", "ffprobe"}
    if first in blender_bins or " blender " in s or "blender.exe" in s or " ffmpeg " in s:
        return "blender"

    ps_bins = {"photoshop", "magick", "convert"}
    if first in ps_bins or "photoshop" in s or ".psd" in s:
        return "photoshop"

    chrome_bins = {"chrome", "chromium", "playwright", "lighthouse"}
    if first in chrome_bins or "chrome-devtools" in s or "puppeteer" in s or "lighthouse " in s:
        return "chrome"

    if first == "figma" or "figma" in s:
        return "figma"

    unity_bins = {"unity", "unityeditor"}
    if first in unity_bins or "unity.exe" in s or "-batchmode" in s and "unity" in s:
        return "unity"

    unreal_bins = {"unrealcmd", "unrealeditor", "unrealeditor-cmd", "uat", "runuat"}
    if first in unreal_bins or "unrealbuildtool" in s or "unrealeditor" in s:
        return "unreal"

    if first in {"rojo", "lune", "rbxcloud"} or "roblox" in s:
        return "roblox"

    docker_bins = {"docker", "docker-compose", "podman", "kubectl", "helm", "minikube"}
    if first in docker_bins or " docker " in s or " kubectl " in s:
        return "docker"

    sql_bins = {"psql", "mysql", "sqlite3", "bq", "duckdb", "clickhouse-client", "supabase"}
    if first in sql_bins or " psql " in s or " sqlite3 " in s or " supabase db " in s:
        return "sql"

    if first == "gh" and (" run " in s or " workflow " in s):
        return "ci"

    if first in {"xcodebuild", "xcrun"} or "xcodebuild" in s:
        return "xcode"

    if first in {"adb", "gradle", "gradlew"} or "./gradlew" in s or "adb logcat" in s:
        return "android"

    if first in {"terraform", "tofu", "pulumi"} or " terraform " in s:
        return "terraform"

    if first in {"aws", "gcloud", "az"}:
        return "cloud"

    if first in {"godot", "godot4"} or "godot" in s:
        return "godot"

    if first in {"aerender", "resolve"} or "aerender" in s:
        return "davinci"

    if first == "obsidian" or "obsidian" in s:
        return "obsidian"

    return "generic"


# ---------------------------------------------------------------------------
# Specialized Compressors
# ---------------------------------------------------------------------------

def _is_lib_frame(line: str) -> bool:
    low = line.lower()
    if any(m in low for m in LIB_FRAME_MARKERS):
        return True
    return False


def _is_stack_frame(line: str) -> bool:
    s = line.strip()
    if s.startswith("at ") and ("(" in s or ":" in s):
        return True
    if s.startswith('File "') and ", line " in s:
        return True
    if re.match(r"^\d+:\s+0x[0-9a-f]+", s):
        return True
    return False


def _collapse_stack_frames(lines: List[str]) -> Tuple[List[str], bool]:
    """Collapse consecutive library/framework stack frames into 1 line."""
    out: List[str] = []
    changed = False
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if _is_lib_frame(ln):
            # Count consecutive library frames (including Python traceback code line after File "...")
            lib_count = 0
            j = i
            while j < n:
                cur = lines[j]
                if _is_lib_frame(cur):
                    lib_count += 1
                    j += 1
                    # Python tracebacks have a 2nd indented source line right after File "..."
                    if cur.strip().startswith('File "') and j < n and lines[j].startswith("    ") and not _is_stack_frame(lines[j]):
                        j += 1
                else:
                    break
            if lib_count >= 2:
                out.append("  [...{} library frames]".format(lib_count))
                changed = True
            else:
                out.extend(lines[i:j])
            i = j
        else:
            out.append(ln)
            i += 1
    return out, changed


def compress_test(
    lines: List[str],
    exit_code: int,
    max_lines: int,
    budget_tokens: int,
    keep_pass: bool = False,
) -> Tuple[List[str], bool, Dict[str, Any]]:
    """Compress pytest, jest, vitest, mocha, cargo test, go test, flutter/dart, unittest."""
    meta: Dict[str, Any] = {}
    if not lines:
        return (["(no output)"], False, meta)

    # Extract summary lines across common test runners
    summary_re = re.compile(
        r"(?:\b\d+\s+(?:passed|failed|skipped|error|errors|xfailed|xpassed|warnings?)\b|"
        r"^Tests:\s+\d+|^Test Suites:\s+\d+|^test result:\s+(?:ok|FAILED)\.|"
        r"^Ran\s+\d+\s+tests?\s+in\b|^FAIL\t|^ok\s+\S+\s+[\d.]+s|^All tests passed|"
        r"^Some tests failed|^\s*Test Files\s+\d+)",
        re.IGNORECASE,
    )
    dot_progress_re = re.compile(r"^[.sFxE]+(?:\s+\[\s*\d+%\])?$")
    pass_noise_re = re.compile(
        r"^(?:={3,}\s*test session starts\s*={3,}|"
        r"platform\s+\S+|rootdir:|configfile:|plugins:|cachedir:|"
        r"collecting\s+\.\.\.|collected\s+\d+\s+items?|"
        r"PASS\s+\S+|✓\s+|✔\s+|√\s+|·\s+|"
        r"test\s+\S+\s+\.\.\.\s+ok$|"
        r"running\s+\d+\s+tests?$|"
        r"=== RUN\s+|--- PASS:|"
        r"\d{2}:\d{2}\s+\+\d+(?:\s+-\d+)?:\s+.*|"
        r".*::.*\s+PASSED\s*(?:\[\s*\d+%\])?$|"
        r"Compiling\s+\S+|Finished\s+.*target|"
        r"Running\s+(?:unittests|tests/))",
        re.IGNORECASE,
    )
    fail_marker_re = re.compile(
        r"(?:^FAILED\s+|^FAIL\s+|^ERROR\s+|^✕\s+|^×\s+|^✗\s+|^●\s+|^--- FAIL:|"
        r"^test\s+\S+\s+\.\.\.\s+FAILED$|^_{3,}\s+.+\s+_{3,}$|^={3,}\s+FAILURES\s+={3,}|"
        r"^={3,}\s+ERRORS\s+={3,}|^={3,}\s+short test summary info\s+={3,}|"
        r"^\s*E\s{3,}|^AssertionError|^Expected[:\s]|^Received[:\s]|^Actual[:\s]|"
        r"panicked at|^\s*>\s+|^\s*[-+]\s+)",
        re.IGNORECASE,
    )

    summaries: List[str] = []
    for ln in lines:
        s = ln.strip()
        if summary_re.search(s):
            # Clean pytest === 12 passed in 0.4s === decoration
            clean_s = re.sub(r"^=+\s*|\s*=+$", "", s).strip()
            if clean_s and clean_s not in summaries:
                summaries.append(clean_s)

    if summaries:
        meta["summary"] = summaries[-1]

    # Fast path: everything passed and caller doesn't want passing lines
    if exit_code == 0 and not keep_pass:
        out: List[str] = []
        if summaries:
            out.extend(summaries[-4:])
        else:
            # Keep last 3 non-empty lines as summary
            non_empty = [l for l in lines if l.strip()]
            out.extend(non_empty[-3:])
        # Keep any warning summary count line
        warn_lines = [l.strip() for l in lines if "warnings summary" in l.lower() or re.search(r"\d+\s+warnings?\b", l.lower())]
        for wl in warn_lines[:2]:
            clean_w = re.sub(r"^=+\s*|\s*=+$", "", wl).strip()
            if clean_w and clean_w not in out:
                out.append(clean_w)
        out, _ = enforce_limits(out, max_lines, budget_tokens)
        was_compressed = len(out) < len(lines)
        return out, was_compressed, meta

    # Failure path (or --keep-pass): strip pass noise, collapse library frames
    filtered: List[str] = []
    dropped = 0
    for ln in lines:
        s = ln.strip()
        if not keep_pass and s and (dot_progress_re.match(s) or pass_noise_re.match(s)) and not fail_marker_re.search(s):
            dropped += 1
            continue
        filtered.append(ln)

    filtered, collapsed_frames = _collapse_stack_frames(filtered)
    filtered, collapsed_rep = collapse_repeats(filtered)

    # If still large, prioritize failure markers + surrounding context + summaries
    if len(filtered) > max_lines:
        keep_idx = set()
        for idx, ln in enumerate(filtered):
            if fail_marker_re.search(ln) or summary_re.search(ln) or ERROR_LINE_RE.search(ln):
                for k in range(max(0, idx - 1), min(len(filtered), idx + 3)):
                    keep_idx.add(k)
        # Always keep last 5 lines (usually summary)
        for k in range(max(0, len(filtered) - 5), len(filtered)):
            keep_idx.add(k)
        if keep_idx:
            prioritized: List[str] = []
            prev = -1
            for idx in sorted(keep_idx):
                if prev >= 0 and idx > prev + 1:
                    prioritized.append("[...{} lines omitted...]".format(idx - prev - 1))
                prioritized.append(filtered[idx])
                prev = idx
            filtered = prioritized

    out, truncated = enforce_limits(filtered, max_lines, budget_tokens)
    was_compressed = dropped > 0 or collapsed_frames or collapsed_rep or truncated or len(out) < len(lines)
    return out, was_compressed, meta


def compress_build(
    lines: List[str],
    exit_code: int,
    max_lines: int,
    budget_tokens: int,
) -> Tuple[List[str], bool, Dict[str, Any]]:
    """Compress compiler/typechecker output (tsc, mypy, pyright, cargo, go, vite, dart)."""
    meta: Dict[str, Any] = {}
    if not lines:
        return (["(no output)"], False, meta)

    noise_re = re.compile(
        r"^(?:\s*Compiling\s+|\s*Checking\s+|\s*Downloading\s+|\s*Downloaded\s+|"
        r"\s*Updating\s+crates\.io|\s*Locking\s+|\s*Fresh\s+|"
        r"transforming\s*\(|rendering chunks|computing gzip size|"
        r"vite v\d|webpack \d|assets by|modules by|orphan modules|runtime modules|"
        r"Starting compilation|File change detected)",
        re.IGNORECASE,
    )

    # Parse structured diagnostics grouped by file
    by_file: "OrderedDict[str, List[Tuple[str, str, str, str]]]" = OrderedDict()
    seen_diags = set()
    unmatched_important: List[str] = []
    warnings_count = 0
    errors_count = 0

    for ln in lines:
        s = ln.strip()
        if not s or noise_re.match(s):
            continue

        matched = None
        for regex in (TSC_ERR_RE, TSC_COLON_RE, PYRIGHT_ERR_RE, MYPY_ERR_RE, RUST_SHORT_RE, DART_ERR_RE, DART_ERR_ALT_RE):
            m = regex.match(ln)
            if m:
                gd = m.groupdict()
                sev = (gd.get("sev") or "error").lower()
                if sev == "note":
                    break
                f = gd["file"].strip().replace("\\", "/")
                lno = gd["line"]
                code = (gd.get("code") or "").strip()
                msg = gd["msg"].strip()
                matched = (f, lno, sev, code, msg)
                break

        if matched is None:
            m_go = GO_ERR_RE.match(s)
            if m_go:
                matched = (m_go.group("file").replace("\\", "/"), m_go.group("line"), "error", "", m_go.group("msg").strip())

        if matched is not None:
            f, lno, sev, code, msg = matched
            key = (f, lno, code, msg)
            if key in seen_diags:
                continue
            seen_diags.add(key)
            if sev == "warning" or sev == "info":
                warnings_count += 1
            else:
                errors_count += 1
            by_file.setdefault(f, []).append((lno, sev, code, msg))
            continue

        if ERROR_LINE_RE.search(s) or (exit_code != 0 and ("-->" in s or "error[" in s.lower())):
            unmatched_important.append(ln)

    if by_file:
        meta["error_count"] = errors_count
        meta["warning_count"] = warnings_count
        meta["file_count"] = len(by_file)
        out: List[str] = []
        summary_parts: List[str] = []
        if errors_count:
            summary_parts.append("{} errors".format(errors_count))
        if warnings_count:
            summary_parts.append("{} warnings".format(warnings_count))
        summary_parts.append("in {} files".format(len(by_file)))
        meta["summary"] = " ".join(summary_parts)

        # Group cleanly by file:line
        per_file_cap = 8
        for f, items in by_file.items():
            for lno, sev, code, msg in items[:per_file_cap]:
                code_part = " {}".format(code) if code else ""
                sev_prefix = "[W] " if sev == "warning" else ""
                out.append("{}:{}{} {}{}".format(f, lno, code_part, sev_prefix, msg))
            if len(items) > per_file_cap:
                out.append("  (+{} more in {})".format(len(items) - per_file_cap, f))
        for u in unmatched_important[:6]:
            if u not in out:
                out.append(u)
        out, truncated = enforce_limits(out, max_lines, budget_tokens)
        return out, (len(out) < len(lines) or truncated), meta

    # No structured diagnostics matched: fallback to clean summary or generic error filter
    if exit_code == 0:
        kept = [l for l in lines if l.strip() and not noise_re.match(l.strip())]
        out = kept[-4:] if kept else ["Build succeeded (0 errors)"]
        meta["summary"] = "0 errors"
        out, _ = enforce_limits(out, max_lines, budget_tokens)
        return out, len(out) < len(lines), meta

    return compress_generic(lines, exit_code, max_lines, budget_tokens)


def compress_lint(
    lines: List[str],
    exit_code: int,
    max_lines: int,
    budget_tokens: int,
) -> Tuple[List[str], bool, Dict[str, Any]]:
    """Compress linter output (eslint, ruff, flake8, pylint, biome, clippy) grouped by rule."""
    meta: Dict[str, Any] = {}
    if not lines:
        return (["(no lint issues)"], False, meta)

    by_rule: "OrderedDict[str, List[Tuple[str, str, str]]]" = OrderedDict()
    cur_eslint_file = ""
    total_issues = 0
    summary_lines: List[str] = []

    for ln in lines:
        s = ln.strip()
        if not s:
            continue

        # ESLint file header (standalone path line)
        if not ln.startswith(" ") and not ln.startswith("\t") and (
            "/" in s or "\\" in s
        ) and not s.startswith("http") and os.path.splitext(s)[1] in (
            ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".css", ".scss"
        ):
            cur_eslint_file = s.replace("\\", "/")
            continue

        m_es = ESLINT_LINE_RE.match(ln)
        if m_es and cur_eslint_file:
            rule = m_es.group("code")
            by_rule.setdefault(rule, []).append((cur_eslint_file, m_es.group("line"), m_es.group("msg").strip()))
            total_issues += 1
            continue

        m_rf = RUFF_FLAKE8_RE.match(s)
        if m_rf:
            rule = m_rf.group("code")
            by_rule.setdefault(rule, []).append((m_rf.group("file").replace("\\", "/"), m_rf.group("line"), m_rf.group("msg").strip()))
            total_issues += 1
            continue

        m_pl = PYLINT_LINE_RE.match(s)
        if m_pl:
            rule = m_pl.group("sym") or m_pl.group("code")
            by_rule.setdefault(rule, []).append((m_pl.group("file").replace("\\", "/"), m_pl.group("line"), m_pl.group("msg").strip()))
            total_issues += 1
            continue

        m_rs = RUST_SHORT_RE.match(s)
        if m_rs:
            rule = m_rs.group("code") or m_rs.group("sev")
            by_rule.setdefault(rule, []).append((m_rs.group("file").replace("\\", "/"), m_rs.group("line"), m_rs.group("msg").strip()))
            total_issues += 1
            continue

        if re.search(r"(?:\b\d+\s+problems?\b|\bFound\s+\d+\s+errors?\b|\brated at\s+[\d.]+/10|Checked\s+\d+\s+files)", s, re.IGNORECASE):
            summary_lines.append(s)

    if by_rule:
        all_files = {f for items in by_rule.values() for f, _, _ in items}
        meta["error_count"] = total_issues
        meta["file_count"] = len(all_files)
        meta["summary"] = "{} issues ({} rules in {} files)".format(total_issues, len(by_rule), len(all_files))

        out: List[str] = []
        # Sort rules by frequency descending so highest-leverage rules show first
        sorted_rules = sorted(by_rule.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        per_rule_cap = 3
        for rule, items in sorted_rules:
            out.append("[{}] ({}x): {}".format(rule, len(items), items[0][2]))
            for f, lno, _ in items[:per_rule_cap]:
                out.append("  {}:{}".format(f, lno))
            if len(items) > per_rule_cap:
                more_files = len({f for f, _, _ in items[per_rule_cap:]})
                out.append("  (+{} more in {} files)".format(len(items) - per_rule_cap, more_files))
        if summary_lines:
            out.append(summary_lines[-1])
        out, truncated = enforce_limits(out, max_lines, budget_tokens)
        return out, (len(out) < len(lines) or truncated), meta

    if exit_code == 0:
        out = summary_lines[-2:] if summary_lines else (lines[-2:] if lines else ["Clean (0 lint issues)"])
        meta["summary"] = "0 issues"
        return out, len(out) < len(lines), meta

    return compress_generic(lines, exit_code, max_lines, budget_tokens)


def _is_generated_diff_file(filepath: str) -> bool:
    low = filepath.strip().lower().replace("\\", "/")
    base = low.rsplit("/", 1)[-1]
    if base in GENERATED_DIFF_FILES:
        return True
    for suf in GENERATED_DIFF_SUFFIXES:
        if low.endswith(suf):
            return True
    return False


def compress_git(
    lines: List[str],
    cmd_str: str,
    exit_code: int,
    max_lines: int,
    budget_tokens: int,
) -> Tuple[List[str], bool, Dict[str, Any]]:
    """Compress git status, git diff/show, and git log."""
    meta: Dict[str, Any] = {}
    if not lines:
        return (["(clean / no output)"], False, meta)

    low_cmd = cmd_str.lower()

    # 1. git status
    if " status" in low_cmd:
        # Handle both porcelain/short and long git status
        groups: "OrderedDict[str, List[str]]" = OrderedDict()
        branch_line = ""
        is_short = all(len(l) >= 3 and l[2] == " " for l in lines[:5] if l and not l.startswith("##"))
        if is_short:
            for ln in lines:
                if ln.startswith("##"):
                    branch_line = ln
                    continue
                code = ln[:2].strip() or "?"
                path = ln[3:].strip()
                groups.setdefault(code, []).append(path)
        else:
            cur_sec = "info"
            for ln in lines:
                s = ln.strip()
                if s.startswith("On branch "):
                    branch_line = s
                elif s.startswith("Changes to be committed"):
                    cur_sec = "staged"
                elif s.startswith("Changes not staged"):
                    cur_sec = "modified"
                elif s.startswith("Untracked files"):
                    cur_sec = "untracked"
                elif s.startswith("(") or not s or s.startswith("no changes added"):
                    continue
                else:
                    groups.setdefault(cur_sec, []).append(s)

        out: List[str] = []
        if branch_line:
            out.append(branch_line)
        cap = 12
        for k, items in groups.items():
            shown = items[:cap]
            more = " (+{} more)".format(len(items) - cap) if len(items) > cap else ""
            out.append("{}: {} ({}){}".format(k, ", ".join(shown), len(items), more))
        if not out:
            out = lines[:max_lines]
        out, truncated = enforce_limits(out, max_lines, budget_tokens)
        return out, (len(out) < len(lines) or truncated), meta

    # 2. git diff / git show
    if " diff" in low_cmd or " show" in low_cmd:
        # Split into per-file sections
        sections: List[Tuple[str, List[str]]] = []
        cur_file = ""
        cur_buf: List[str] = []
        preamble: List[str] = []

        for ln in lines:
            if ln.startswith("diff --git "):
                if cur_file:
                    sections.append((cur_file, cur_buf))
                elif cur_buf:
                    preamble.extend(cur_buf)
                parts = ln.split()
                raw_b = parts[-1] if len(parts) >= 4 else "unknown"
                cur_file = raw_b[2:] if raw_b.startswith("b/") else raw_b
                cur_buf = [ln]
            else:
                cur_buf.append(ln)
        if cur_file:
            sections.append((cur_file, cur_buf))
        elif cur_buf:
            preamble.extend(cur_buf)

        if sections:
            out_lines: List[str] = []
            if preamble:
                out_lines.extend(preamble[:6])

            # Filter generated/lockfile hunks immediately
            kept_sections: List[Tuple[str, List[str], int, int]] = []
            skipped_any = False
            for fname, slines in sections:
                adds = sum(1 for l in slines if l.startswith("+") and not l.startswith("+++"))
                dels = sum(1 for l in slines if l.startswith("-") and not l.startswith("---"))
                if _is_generated_diff_file(fname):
                    out_lines.append("[skipped generated/lockfile: {} (+{}/-{})]".format(fname, adds, dels))
                    skipped_any = True
                else:
                    kept_sections.append((fname, slines, adds, dels))

            total_kept_lines = sum(len(s[1]) for s in kept_sections)
            # If the remaining diff fits reasonably, emit compact diff (strip index/mode boilerplate)
            if total_kept_lines <= max_lines * 1.5 and vibe_common.estimate_tokens("\n".join(lines)) <= budget_tokens:
                for fname, slines, adds, dels in kept_sections:
                    out_lines.append("--- {} (+{}/-{})".format(fname, adds, dels))
                    for l in slines:
                        if l.startswith(("diff --git ", "index ", "--- ", "+++ ")):
                            continue
                        out_lines.append(l)
            else:
                # Huge diff: emit stat + hunk headers + key changed lines
                out_lines.append("# DIFF STAT ({} files):".format(len(kept_sections)))
                for fname, slines, adds, dels in kept_sections:
                    hunks = [l for l in slines if l.startswith("@@ ")]
                    out_lines.append("  {} (+{}/-{}) [{} hunks]".format(fname, adds, dels, len(hunks)))
                    for h in hunks[:3]:
                        out_lines.append("    " + h[:120])
                    if len(hunks) > 3:
                        out_lines.append("    (+{} more hunks)".format(len(hunks) - 3))
            out_lines, truncated = enforce_limits(out_lines, max_lines, budget_tokens)
            return out_lines, (skipped_any or truncated or len(out_lines) < len(lines)), meta

    # 3. git log
    if " log" in low_cmd:
        # Collapse multi-line git log into compact oneline entries if verbose
        if any(l.startswith("commit ") for l in lines[:10]):
            commits: List[str] = []
            cur_hash = ""
            cur_date = ""
            cur_subj = ""
            for ln in lines:
                if ln.startswith("commit "):
                    if cur_hash:
                        commits.append("{} {} {}".format(cur_hash, cur_date, cur_subj).strip())
                    cur_hash = ln.split()[1][:8]
                    cur_date = ""
                    cur_subj = ""
                elif ln.startswith("Date:"):
                    cur_date = ln[5:].strip()[:16]
                elif ln.startswith("    ") and not cur_subj and ln.strip():
                    cur_subj = ln.strip()
            if cur_hash:
                commits.append("{} {} {}".format(cur_hash, cur_date, cur_subj).strip())
            if commits:
                out, truncated = enforce_limits(commits, max_lines, budget_tokens)
                return out, True, meta

    return compress_generic(lines, exit_code, max_lines, budget_tokens)


def compress_install(
    lines: List[str],
    exit_code: int,
    max_lines: int,
    budget_tokens: int,
) -> Tuple[List[str], bool, Dict[str, Any]]:
    """Compress package install logs (npm, pnpm, yarn, pip, uv, cargo, pub)."""
    meta: Dict[str, Any] = {}
    if not lines:
        return (["(no output)"], False, meta)

    noise_re = re.compile(
        r"^(?:Collecting\s+|Downloading\s+|Using cached\s+|Requirement already satisfied:|"
        r"Installing build dependencies|Getting requirements to build|Preparing metadata|"
        r"Building wheel for|Created wheel for|Stored in directory|"
        r"Resolved\s+\d+|Prepared\s+\d+|Uninstalled\s+\d+|"
        r"Packages:\s+[+-]\d+|Progress:\s+resolved|Resolving packages|"
        r"Fetching packages|Linking dependencies|rebuilding|"
        r"npm http fetch|added \d+ packages? from|audited \d+ packages?|"
        r"^\s*[│├└─|+\s]+$)",
        re.IGNORECASE,
    )
    summary_re = re.compile(
        r"(?:Successfully installed\s+|added\s+\d+\s+packages?|removed\s+\d+\s+packages?|"
        r"changed\s+\d+\s+packages?|up to date|Installed\s+\d+\s+packages?|"
        r"Done in\s+[\d.]+|Audited\s+\d+\s+packages?|Got dependencies)",
        re.IGNORECASE,
    )

    summaries: List[str] = []
    warnings: List[str] = []
    errors: List[str] = []
    satisfied_count = 0

    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if s.lower().startswith("requirement already satisfied"):
            satisfied_count += 1
            continue
        if ERROR_LINE_RE.search(s):
            errors.append(s)
        elif WARNING_LINE_RE.search(s):
            warnings.append(s)
        elif summary_re.search(s):
            summaries.append(s)

    out: List[str] = []
    if summaries:
        for sm in summaries[-4:]:
            if len(sm) > 180:
                # e.g. Successfully installed pkg1 pkg2 ... (25 packages)
                pkgs = sm.split()
                if len(pkgs) > 10:
                    sm = " ".join(pkgs[:8]) + " ... ({} items)".format(len(pkgs) - 2)
            out.append(sm)
    elif satisfied_count > 0 and exit_code == 0:
        out.append("All {} requirements already satisfied.".format(satisfied_count))

    if warnings:
        uniq_w = list(OrderedDict.fromkeys(warnings))
        for w in uniq_w[:4]:
            out.append(w)
        if len(uniq_w) > 4:
            out.append("  (+{} more warnings)".format(len(uniq_w) - 4))

    if errors:
        uniq_e = list(OrderedDict.fromkeys(errors))
        out.extend(uniq_e[:20])
        if len(uniq_e) > 20:
            out.append("  (+{} more errors)".format(len(uniq_e) - 20))

    if not out:
        non_noise = [l for l in lines if l.strip() and not noise_re.match(l.strip())]
        out = non_noise[-8:] if non_noise else lines[-5:]

    out, truncated = enforce_limits(out, max_lines, budget_tokens)
    return out, (len(out) < len(lines) or truncated), meta


def compress_generic(
    lines: List[str],
    exit_code: int,
    max_lines: int,
    budget_tokens: int,
) -> Tuple[List[str], bool, Dict[str, Any]]:
    """Generic compressor: dedupe repeats, keep head + error lines + tail within budget."""
    meta: Dict[str, Any] = {}
    if not lines:
        return (["(no output)"], False, meta)

    deduped, changed = collapse_repeats(lines)
    if len(deduped) <= max_lines and vibe_common.estimate_tokens("\n".join(deduped)) <= budget_tokens:
        return deduped, changed, meta

    # Preserve head (20%), middle error lines (up to 45%), tail (35%)
    head_n = max(3, int(max_lines * 0.2))
    tail_n = max(4, int(max_lines * 0.35))
    mid_cap = max(3, max_lines - head_n - tail_n - 2)

    head = deduped[:head_n]
    tail = deduped[-tail_n:]
    middle = deduped[head_n:len(deduped) - tail_n]

    mid_errors: List[str] = []
    seen_err = set()
    for ln in middle:
        if ERROR_LINE_RE.search(ln) or (exit_code != 0 and WARNING_LINE_RE.search(ln)):
            if ln not in seen_err:
                seen_err.add(ln)
                mid_errors.append(ln)

    combined: List[str] = list(head)
    if mid_errors:
        omitted_mid = len(middle) - min(len(mid_errors), mid_cap)
        if omitted_mid > 0:
            combined.append("[...{} middle lines omitted; {} error/warn lines kept...]".format(
                omitted_mid, min(len(mid_errors), mid_cap)
            ))
        combined.extend(mid_errors[:mid_cap])
    elif middle:
        combined.append("[...{} lines omitted...]".format(len(middle)))
    combined.extend(tail)

    out, _ = enforce_limits(combined, max_lines, budget_tokens)
    return out, True, meta


def _guard_command_stdout(text: str) -> Tuple[str, int, int]:
    """Scrub live secrets and tag suspected prompt-injection lines in command output."""
    if not text:
        return text, 0, 0
    out, redacted_count = vibe_common.redact_secrets(text)
    inj_hits = vibe_common.scan_prompt_injection(out)
    inj_count = 0
    if inj_hits:
        inj_lines = {ln for ln, _ in inj_hits}
        inj_count = len(inj_lines)
        tagged: List[str] = []
        for idx, line in enumerate(out.splitlines(), 1):
            if idx in inj_lines and "[!UNTRUSTED-INJECTION-SUSPECT]" not in line:
                tagged.append(line + "  [!UNTRUSTED-INJECTION-SUSPECT]")
            else:
                tagged.append(line)
        out = "\n".join(tagged) + ("\n" if out.endswith("\n") else "")
    return out, redacted_count, inj_count


_PY_FRAME_RE = re.compile(r'^\s*File "([^"]+)", line \d+')
_JS_FRAME_RE = re.compile(r'^\s*at\s+.*(?:\(| )(?:node:|internal/|[^\s()]*node_modules[/\\])')
_PY_LIB_MARKERS = (
    "site-packages",
    "dist-packages",
    "<frozen ",
    "/lib/python",
    "\\lib\\python",
    "unittest/case.py",
    "unittest\\case.py",
    "/_pytest/",
    "\\_pytest\\",
    "/pluggy/",
    "\\pluggy\\",
)


def fold_library_frames(lines: List[str]) -> Tuple[List[str], int]:
    """RTK-inspired stack-trace folding: collapse consecutive library/internal frames
    in Python and JS/Node tracebacks while preserving all user-code frames and errors."""
    out: List[str] = []
    folded_total = 0
    pending_lib = 0
    i = 0
    n = len(lines)

    def _flush() -> None:
        nonlocal pending_lib
        if pending_lib > 0:
            out.append("  ... ({} library/internal frame{} folded)".format(
                pending_lib, "s" if pending_lib != 1 else ""
            ))
            pending_lib = 0

    while i < n:
        ln = lines[i]
        m_py = _PY_FRAME_RE.match(ln)
        if m_py:
            fpath = m_py.group(1).lower()
            if any(marker in fpath for marker in _PY_LIB_MARKERS):
                pending_lib += 1
                folded_total += 1
                i += 1
                # Skip the indented source snippet line (and optional caret line) right below a Python frame
                while i < n and lines[i].startswith("    ") and not _PY_FRAME_RE.match(lines[i]):
                    stripped = lines[i].strip()
                    if stripped and not stripped.startswith(("Traceback ", "During handling ", "The above exception ")):
                        i += 1
                        if not set(stripped).issubset({"^", "~", " "}):
                            # Only consume one code line + optional caret underline
                            if i < n and lines[i].startswith("    ") and set(lines[i].strip()).issubset({"^", "~", " "}):
                                i += 1
                            break
                    else:
                        break
                continue
            _flush()
            out.append(ln)
            i += 1
            continue

        if _JS_FRAME_RE.match(ln):
            pending_lib += 1
            folded_total += 1
            i += 1
            continue

        _flush()
        out.append(ln)
        i += 1

    _flush()
    return out, folded_total


def compress_output(
    raw_text: str,
    mode: str = "auto",
    cmd_str: str = "",
    exit_code: int = 0,
    max_lines: int = 60,
    budget_tokens: int = 900,
    keep_pass: bool = False,
) -> Tuple[str, bool, Dict[str, Any]]:
    """Public compression entrypoint (also imported by vibe_verify.py).

    Returns (compressed_text, was_compressed, meta_dict).
    """
    resolved_mode = detect_mode(cmd_str) if mode == "auto" else mode
    meta: Dict[str, Any] = {"mode": resolved_mode}

    if resolved_mode == "raw":
        raw_lines = raw_text.replace("\r\n", "\n").splitlines()
        out_lines, truncated = enforce_limits(raw_lines, max_lines, budget_tokens)
        safe_text, redacted_count, inj_count = _guard_command_stdout("\n".join(out_lines))
        if redacted_count:
            meta["redacted"] = redacted_count
        if inj_count:
            meta["injections"] = inj_count
        return safe_text, truncated, meta

    lines = clean_terminal_text(raw_text)
    if not lines:
        return "(no output)", False, meta

    folded_frames = 0
    if resolved_mode in ("test", "build", "generic"):
        lines, folded_frames = fold_library_frames(lines)
        if folded_frames:
            meta["folded_frames"] = folded_frames

    if resolved_mode == "test":
        out_lines, comp, sub_meta = compress_test(lines, exit_code, max_lines, budget_tokens, keep_pass=keep_pass)
    elif resolved_mode == "build":
        out_lines, comp, sub_meta = compress_build(lines, exit_code, max_lines, budget_tokens)
    elif resolved_mode == "lint":
        out_lines, comp, sub_meta = compress_lint(lines, exit_code, max_lines, budget_tokens)
    elif resolved_mode == "git":
        out_lines, comp, sub_meta = compress_git(lines, cmd_str, exit_code, max_lines, budget_tokens)
    elif resolved_mode == "install":
        out_lines, comp, sub_meta = compress_install(lines, exit_code, max_lines, budget_tokens)
    elif resolved_mode in APP_MODES:
        filt_txt, app_meta = _vaf.filter_payload("\n".join(lines), app=resolved_mode)
        out_lines, truncated = enforce_limits(filt_txt.splitlines(), max_lines, budget_tokens)
        comp = True if (truncated or app_meta.get("savings_pct", 0.0) > 5.0) else False
        sub_meta = app_meta
    else:
        # Auto-probe wrapped test-runner output first (e.g. `./check.sh` or `python ci.py` running pytest/unittest)
        joined_probe = "\n".join(lines[:120])
        if mode == "auto" and len(lines) >= 8 and len(_WRAPPED_TEST_PROBE_RE.findall(joined_probe)) >= 2:
            meta["mode"] = "test"
            out_lines, comp, sub_meta = compress_test(lines, exit_code, max_lines, budget_tokens, keep_pass=keep_pass)
        else:
            # Auto-probe connected-app payloads even when invoked via python/node/shell wrapper scripts
            auto_app = _vaf.detect_app("\n".join(lines), hint="auto") if (mode == "auto" and len(raw_text) > 400) else "generic"
            if auto_app != "generic":
                meta["mode"] = auto_app
                filt_txt, app_meta = _vaf.filter_payload("\n".join(lines), app=auto_app)
                out_lines, truncated = enforce_limits(filt_txt.splitlines(), max_lines, budget_tokens)
                comp = True if (truncated or app_meta.get("savings_pct", 0.0) > 5.0) else False
                sub_meta = app_meta
            else:
                out_lines, comp, sub_meta = compress_generic(lines, exit_code, max_lines, budget_tokens)

    meta.update(sub_meta)
    if folded_frames:
        comp = True
    compressed_text = "\n".join(out_lines)
    # Mark compressed if ANSI/CR stripping alone shrank text meaningfully (>15%)
    if not comp and len(raw_text) > 200 and len(compressed_text) < len(raw_text) * 0.85:
        comp = True
    compressed_text, redacted_count, inj_count = _guard_command_stdout(compressed_text)
    if redacted_count:
        meta["redacted"] = redacted_count
    if inj_count:
        meta["injections"] = inj_count
    return compressed_text, comp, meta


# ---------------------------------------------------------------------------
# Subprocess Execution & Log Archival
# ---------------------------------------------------------------------------

def _resolve_windows_exe(argv: List[str]) -> List[str]:
    """On Windows, resolve .cmd/.bat/.exe wrappers (npm, npx, pytest, etc.) cleanly."""
    if not argv:
        return argv
    exe = argv[0]
    if os.path.sep in exe or (os.path.altsep and os.path.altsep in exe):
        return argv
    found = shutil.which(exe)
    if found:
        return [found] + argv[1:]
    return argv


DEFAULT_TIMEOUT_S = 120


def _kill_tree(proc: "subprocess.Popen[bytes]") -> None:
    """Kill a process and all of its children (shell=True spawns grandchildren that
    keep the stdout pipe open, so killing only the shell would still hang)."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
        else:
            import signal
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (OSError, AttributeError):
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


_WRAPPED_TEST_PROBE_RE = re.compile(
    r"(?:^\s*tests?/[^\s]+::test_\w+\s+(?:PASSED|FAILED)|^test_\w+\s+\([^)]+\)\s+\.\.\.\s+(?:ok|FAIL|ERROR)|"
    r"^test result:\s+(?:ok|FAILED)\.|^===\s+RUN\s+Test\w+|^\s*Test Suites:\s+\d+)",
    re.MULTILINE,
)
_PS_SELECT_STAGE_RE = re.compile(
    r"\|\s*Select(?:-Object)?\s+-(?:Last|First)\s+\d+\s*$",
    re.IGNORECASE,
)
_TAIL_HEAD_STAGE_RE = re.compile(
    r"\|\s*(?:tail|head)(?:\s+(?:-[nc]\s+\+?\d+|--lines=\+?\d+|--bytes=\+?\d+|-\d+))*\s*$"
)


def _normalize_win_pipeline(cmd: str) -> str:
    """Strip redundant trailing `| Select-Object -Last/-First N` stages on Windows."""
    if "|" not in cmd:
        return cmd
    after_last_pipe = cmd.rsplit("|", 1)[-1]
    if any(tok in after_last_pipe for tok in (";", "&", "\n", "`")):
        return cmd
    stripped = _PS_SELECT_STAGE_RE.sub("", cmd).rstrip()
    return stripped if stripped else cmd


def _normalize_posix_pipeline(cmd: str) -> str:
    """Strip a redundant trailing `| tail` / `| head` stage on POSIX pipelines.

    Agents frequently wrap test/build runs in `pytest ... | tail -5`, which hides
    earlier failure headers before `vibe_run`'s own compressor sees them and masks
    non-zero exit codes when `pipefail` is off.
    """
    if "|" not in cmd:
        return cmd
    after_last_pipe = cmd.rsplit("|", 1)[-1]
    if any(tok in after_last_pipe for tok in (";", "&", "\n", "`", "$(")):
        return cmd
    stripped = _TAIL_HEAD_STAGE_RE.sub("", cmd).rstrip()
    return stripped if stripped else cmd


def run_command_capture(
    cmd: Union[str, Sequence[str]],
    cwd: Optional[Path] = None,
    timeout: Optional[int] = DEFAULT_TIMEOUT_S,
) -> Tuple[int, str, float]:
    """Run a command capturing merged stdout+stderr as UTF-8, returning (rc, output, elapsed_s).

    stdin is always DEVNULL: when hosted inside the MCP server, fd 0 is the JSON-RPC
    pipe, and an inheriting child could swallow protocol bytes or block on input.
    """
    t0 = time.monotonic()
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("NO_COLOR", "1")
    env.setdefault("FORCE_COLOR", "0")
    env.setdefault("CI", "1")

    if timeout is not None and timeout <= 0:
        timeout = None
    cwd_str = str(cwd) if cwd is not None else None
    popen_kw: Dict[str, Any] = {
        "cwd": cwd_str,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "env": env,
    }
    if os.name != "nt":
        popen_kw["start_new_session"] = True
    try:
        if isinstance(cmd, str):
            shell_cmd = cmd
            if os.name != "nt" and "|" in shell_cmd:
                shell_cmd = _normalize_posix_pipeline(shell_cmd)
                bash_bin = shutil.which("bash")
                if bash_bin:
                    popen_kw["executable"] = bash_bin
                    shell_cmd = "set -o pipefail; " + shell_cmd
            elif os.name == "nt" and "|" in shell_cmd:
                shell_cmd = _normalize_win_pipeline(shell_cmd)
            proc = subprocess.Popen(shell_cmd, shell=True, **popen_kw)
        else:
            argv = _resolve_windows_exe(list(cmd))
            proc = subprocess.Popen(argv, shell=False, **popen_kw)
    except FileNotFoundError as exc:
        return 127, "Command not found: {}".format(exc), time.monotonic() - t0
    except OSError as exc:
        return 126, "OS error executing command: {}".format(exc), time.monotonic() - t0

    try:
        raw_bytes, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        partial_b = b""
        try:
            partial_b, _ = proc.communicate(timeout=10)
        except Exception:
            pass
        partial = (partial_b or b"").decode("utf-8", errors="replace")
        return 124, partial + "\n[vibe_run: command timed out after {}s and was killed]".format(timeout), time.monotonic() - t0
    except KeyboardInterrupt:
        _kill_tree(proc)
        raise
    text = (raw_bytes or b"").decode("utf-8", errors="replace")
    return proc.returncode, text, time.monotonic() - t0


def save_raw_log(root: Path, cmd_str: str, raw_text: str) -> Optional[Path]:
    """Save full untruncated raw output to <root>/.vibe/logs/run_<ts>_<slug>.log."""
    try:
        vibe_dir = vibe_common.ensure_vibe_dir(root)
        logs_dir = vibe_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        slug_src = re.sub(r"[^a-zA-Z0-9]+", "_", cmd_str.strip())[:32].strip("_").lower() or "cmd"
        log_path = logs_dir / "run_{}_{}.log".format(ts, slug_src)
        # Avoid overwrite collision within the same second
        suffix = 1
        while log_path.exists():
            log_path = logs_dir / "run_{}_{}_{}.log".format(ts, slug_src, suffix)
            suffix += 1
        safe_raw, _ = vibe_common.redact_secrets(raw_text)
        with log_path.open("w", encoding="utf-8", errors="replace", newline="\n") as f:
            f.write(safe_raw.replace("\r\n", "\n"))
        return log_path
    except OSError:
        return None


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_run.py",
        description="Run a command and compress noisy stdout/stderr into an LLM-ready digest.",
        epilog=(
            "Examples:\n"
            "  python vibe_run.py --cmd \"pytest -q\"\n"
            "  python vibe_run.py --mode build -- npx tsc --noEmit\n"
            "  python vibe_run.py --max-lines 40 --budget 600 -- git diff\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--mode",
        choices=VALID_MODES,
        default="auto",
        help="Compression profile (default: auto).",
    )
    p.add_argument(
        "--max-lines",
        type=int,
        default=60,
        help="Maximum output lines (default: 60).",
    )
    p.add_argument(
        "--budget",
        type=int,
        default=900,
        help="Approximate token budget for compressed output (default: 900).",
    )
    p.add_argument(
        "--cwd",
        type=str,
        default=None,
        help="Working directory for command execution.",
    )
    p.add_argument(
        "--keep-pass",
        action="store_true",
        help="Keep passing test lines in test mode.",
    )
    p.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Do not append token-savings telemetry to .vibe/telemetry.jsonl.",
    )
    p.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_S,
        help="Kill the command (and its children) after N seconds; 0 = no limit (default: {}).".format(DEFAULT_TIMEOUT_S),
    )
    p.add_argument(
        "--cmd",
        type=str,
        default=None,
        help="Command string to run via shell (ergonomic in PowerShell).",
    )
    p.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Command and arguments to execute (prefix with -- to avoid flag conflicts).",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    cmd_args = list(args.command or [])
    if cmd_args and cmd_args[0] == "--":
        cmd_args = cmd_args[1:]

    if args.cmd and cmd_args:
        sys.stderr.write("error: specify either --cmd or positional command arguments, not both.\n")
        return 2
    if not args.cmd and not cmd_args:
        parser.print_help(sys.stderr)
        return 2

    cwd_path: Optional[Path] = None
    if args.cwd:
        cwd_path = Path(args.cwd).resolve()
        if not cwd_path.is_dir():
            sys.stderr.write("error: --cwd directory does not exist: {}\n".format(args.cwd))
            return 2

    root = vibe_common.find_repo_root(cwd_path or Path.cwd())
    cmd_exec: Union[str, List[str]] = args.cmd if args.cmd else cmd_args
    cmd_display = args.cmd if args.cmd else " ".join(cmd_args)

    try:
        rc, raw_text, elapsed = run_command_capture(cmd_exec, cwd=cwd_path, timeout=args.timeout)
    except KeyboardInterrupt:
        sys.stderr.write("[FAIL exit=130 interrupted]\n")
        return 130

    compressed, was_compressed, meta = compress_output(
        raw_text=raw_text,
        mode=args.mode,
        cmd_str=cmd_display,
        exit_code=rc,
        max_lines=max(1, args.max_lines),
        budget_tokens=max(50, args.budget),
        keep_pass=args.keep_pass,
    )

    log_line = ""
    if (was_compressed or rc != 0) and raw_text.strip():
        log_path = save_raw_log(root, cmd_display, raw_text)
        if log_path is not None:
            raw_line_count = raw_text.count("\n") + 1
            log_line = "log: {} ({} lines)".format(vibe_common.rel_posix(log_path, root), raw_line_count)

    status_tag = "OK" if rc == 0 else "FAIL"
    mode_tag = meta.get("mode", args.mode)
    header = "[{} exit={} {:.1f}s] (mode={})".format(status_tag, rc, elapsed, mode_tag)

    out_parts = [header]
    if compressed:
        out_parts.append(compressed)
    if log_line:
        out_parts.append(log_line)

    body_text = "\n".join(out_parts)
    safe_cmd_detail, _ = vibe_common.redact_secrets(cmd_display[:80])
    stats = vibe_common.record_telemetry(
        tool="vibe_run",
        raw_chars=len(raw_text),
        out_chars=len(body_text),
        root=root,
        detail=safe_cmd_detail,
        persist=not args.no_telemetry,
    )
    extra_parts: List[str] = []
    if meta.get("redacted"):
        extra_parts.append("redacted={}".format(meta["redacted"]))
    if meta.get("injections"):
        extra_parts.append("inj={}".format(meta["injections"]))
    footer = vibe_common.format_savings_footer(stats, extra=", ".join(extra_parts))

    sys.stdout.write(body_text + "\n" + footer + "\n")
    return rc


if __name__ == "__main__":
    sys.exit(main())
