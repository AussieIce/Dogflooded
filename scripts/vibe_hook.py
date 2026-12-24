#!/usr/bin/env python3
"""Optional Antigravity lifecycle hook handler for Vibe Overdrive (v6 Hardened).

Implements Antigravity's strict camelCase protojson stdin/stdout contract:
  - --event session-start : Injects a tiny <45-token v6 reminder pointing to vibe.py.
  - --event pre-tool      : Passive {"decision": "allow"} by default. With --guard-danger,
                            prompts ("ask") on high-risk destructive/exfiltration shell
                            patterns. With --auto-wrap, wraps safe high-noise commands
                            through sibling vibe_run.py via `overwrite`.
  - --event pre-read      : For PreToolUse matcher `read_file`. Passive allow by
                            default; with --enforce-slice, denies full-file reads
                            of source code files > --max-lines (default 250) while
                            allowing ranged slices and docs/configs (.md/.txt/.json).
  - --event stop-gate     : For Stop hook. Never loops (checks continuationActive
                            and terminationReason == "NO_TOOL_CALL"). Runs fast
                            cached vibe_ship.py --fast --no-telemetry and returns
                            {"decision": "continue", "reason": ...} only on BLOCKED.

Fail-open guarantee:
  Never emits raw tracebacks; handles empty/malformed stdin, missing paths,
  timeouts, and unexpected errors gracefully by emitting valid JSON and exiting 0.

Python 3.8+ standard library only, Windows & Unix safe.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common  # noqa: E402

# Strictly <= 45 tokens (~29 tokens)
SESSION_REMINDER = (
    "Vibe v6: use vibe.py (orient/slice/apply/ship/codemod/audit/probe/split) "
    "for 95% token savings & safe edits."
)

# Shell operators/constructs that could change semantics if naively wrapped.
UNSAFE_SHELL_TOKENS: Tuple[str, ...] = (
    "|",
    ">",
    "<",
    "&&",
    "||",
    ";",
    "`",
    "$(",
    "\n",
    "\r",
)

# Already-compressed or self-referential scripts that must never be double-wrapped.
ALREADY_WRAPPED_MARKERS: Tuple[str, ...] = (
    "vibe.py",
    "vibe_run.py",
    "vibe_verify.py",
    "vibe_hook.py",
    "vibe_map.py",
    "vibe_slice.py",
    "vibe_state.py",
    "vibe_context.py",
    "vibe_design.py",
    "vibe_diff.py",
    "vibe_batch.py",
    "vibe_codemod.py",
    "vibe_audit.py",
    "vibe_search.py",
    "vibe_graph.py",
    "vibe_memory.py",
    "vibe_scaffold.py",
    "vibe_ship.py",
    "vibe_apply.py",
    "vibe_split.py",
    "vibe_setup.py",
    "vibe_probe.py",
)

# High-risk destructive or exfiltration shell patterns for --guard-danger.
DANGER_CMD_PATTERNS: Tuple[Tuple[str, Any], ...] = (
    (
        "pipe-to-shell",
        re.compile(
            r"(?i)\b(?:curl|wget)\b[^|\r\n]*\|\s*(?:sudo\s+)?(?:(?:/(?:usr/)?bin/)?(?:ba|z|da|a)?sh|pwsh|powershell)\b"
        ),
    ),
    (
        "powershell-iex",
        re.compile(
            r"(?i)(?:\b(?:irm|iwr|Invoke-RestMethod|Invoke-WebRequest)\b[^|\r\n]*\|\s*(?:iex|Invoke-Expression)\b|\bInvoke-Expression\b)"
        ),
    ),
    (
        "destructive-rm-root",
        re.compile(
            r"(?i)(?:^|[;&|]\s*)(?:sudo\s+)?rm\s+(?:-[a-zA-Z]*[rR][a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*[rR][a-zA-Z]*|--recursive\b[^\r\n;&|]*--force\b)\s+(?:/(?:\*|\s|$|[\"'])|~(?:/|\s|$)|\$HOME\b)"
        ),
    ),
    (
        "destructive-remove-item",
        re.compile(
            r"(?i)(?:\bRemove-Item\b[^\r\n;&|]*-(?:Recurse|r)\b[^\r\n;&|]*(?:[A-Za-z]:[\\/](?:\*|\s|$|[\"'])|\$env:USERPROFILE\b)|\bRemove-Item\b[^\r\n;&|]*(?:[A-Za-z]:[\\/](?:\*|\s|$|[\"'])|\$env:USERPROFILE\b)[^\r\n;&|]*-(?:Recurse|r)\b)"
        ),
    ),
    (
        "credential-read",
        re.compile(r"(?i)(?:\.ssh[\\/]id_[A-Za-z0-9_.-]*|\.aws[\\/]credentials\b)"),
    ),
    (
        "env-exfil",
        re.compile(
            r"(?i)\b(?:printenv|env|Get-ChildItem\s+Env:)\b[^|\r\n]*\|\s*(?:curl|wget|nc|ncat|Invoke-WebRequest|Invoke-RestMethod|irm|iwr)\b"
        ),
    ),
)

# Known high-noise commands safe to compress via vibe_run.py when standalone.
NOISY_CMD_RE = re.compile(
    r"^\s*(?:"
    r"pytest\b|"
    r"(?:python|python3|py)\s+-m\s+pytest\b|"
    r"npm\s+(?:run\s+)?test\b|"
    r"(?:npx\s+)?(?:vitest|jest|tsc|eslint)\b|"
    r"(?:cargo|go)\s+test\b|"
    r"(?:ruff\s+check|mypy)\b|"
    r"git\s+(?:diff|log)\b"
    r")",
    re.IGNORECASE,
)

# Docs, configs, and skill/reference files always allowed for full reads.
EXEMPT_READ_EXTS = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".csv",
        ".tsv",
        ".xml",
        ".svg",
        ".lock",
    }
)

DEFAULT_MAX_LINES = 250
DEFAULT_STOP_TIMEOUT = 12.0


def read_stdin_json() -> Dict[str, Any]:
    """Read and parse a JSON object from stdin; return {} on empty/malformed input."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
        if not raw or not raw.strip():
            return {}
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        return {}
    except Exception:
        return {}


def emit_json(payload: Dict[str, Any]) -> None:
    """Write compact protojson to stdout."""
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def handle_session_start(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return a minimal SessionStart injectSteps payload (<=45 tokens) and bump .vibe/.session_epoch."""
    try:
        cwd_raw = str((payload or {}).get("cwd") or os.getcwd())
        vibe_dir = Path(cwd_raw) / ".vibe"
        if vibe_dir.is_dir():
            (vibe_dir / ".session_epoch").write_text(str(int(time.time() * 1000)), encoding="utf-8")
    except OSError:
        pass
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": SESSION_REMINDER,
                }
            }
        ]
    }


def is_wrappable_command(cmd: str) -> bool:
    """Return True if cmd is a standalone noisy command safe to route via vibe_run.py."""
    stripped = cmd.strip()
    if not stripped:
        return False

    lower = stripped.lower()
    for marker in ALREADY_WRAPPED_MARKERS:
        if marker in lower:
            return False

    for token in UNSAFE_SHELL_TOKENS:
        if token in stripped:
            return False

    return NOISY_CMD_RE.match(stripped) is not None


def build_wrapped_command(cmd: str, python_exe: str, runner_path: Path) -> str:
    """Format the wrapped CommandLine string safely for Windows PowerShell & POSIX."""
    runner_str = str(runner_path).replace('"', '\\"')
    exe = python_exe.strip() or "python"
    return '{} "{}" -- {}'.format(exe, runner_str, cmd.strip())


def detect_dangerous_command(cmd: str) -> Optional[str]:
    """Return the matched rule name if cmd triggers a high-risk security pattern, else None."""
    if not cmd or not cmd.strip():
        return None
    for rule_name, pattern in DANGER_CMD_PATTERNS:
        if pattern.search(cmd):
            return rule_name
    return None


def handle_pre_tool(
    payload: Dict[str, Any],
    auto_wrap: bool,
    python_exe: str,
    runner_path: Path,
    guard_danger: bool = False,
) -> Dict[str, Any]:
    """Handle PreToolUse for run_command: optional danger confirmation & noisy-command auto-wrap."""
    allow_only: Dict[str, Any] = {"decision": "allow"}
    if not auto_wrap and not guard_danger:
        return allow_only

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return allow_only

    tool_name = tool_call.get("name")
    if isinstance(tool_name, str) and tool_name and tool_name != "run_command":
        return allow_only

    args = tool_call.get("args")
    if not isinstance(args, dict):
        return allow_only

    cmd = args.get("CommandLine")
    if not isinstance(cmd, str) or not cmd.strip():
        return allow_only

    if guard_danger:
        rule = detect_dangerous_command(cmd)
        if rule is not None:
            return {
                "decision": "ask",
                "reason": "Vibe Security Guard: high-risk command pattern ({}). Confirm before running.".format(
                    rule
                ),
            }

    if not auto_wrap or not is_wrappable_command(cmd):
        return allow_only

    wrapped = build_wrapped_command(cmd, python_exe, runner_path)
    return {
        "decision": "allow",
        "overwrite": {
            "CommandLine": wrapped,
        },
    }


def _fast_count_text_lines(path: Path) -> Optional[int]:
    """Fast C-level newline count (<5ms). Returns None if binary or unreadable."""
    total = 0
    last_byte = b""
    has_data = False
    first_chunk = True
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                if first_chunk:
                    first_chunk = False
                    if vibe_common.is_binary_bytes(chunk[:4096]):
                        return None
                has_data = True
                total += chunk.count(b"\n")
                last_byte = chunk[-1:]
    except OSError:
        return None
    if has_data and last_byte != b"\n":
        total += 1
    return total


def _is_range_provided(val: Any) -> bool:
    """Return True if StartLine or EndLine argument was explicitly provided."""
    if val is None or isinstance(val, bool):
        return False
    if isinstance(val, (int, float)):
        return True
    if isinstance(val, str):
        return bool(val.strip())
    return False


def handle_pre_read(
    payload: Dict[str, Any],
    enforce_slice: bool,
    max_lines: int,
) -> Dict[str, Any]:
    """Handle PreToolUse for read_file.

    Passive allow by default. When --enforce-slice is enabled, denies full-file
    reads of large source files (> max_lines) while allowing targeted line slices,
    missing files, binary assets, and docs/configs (.md/.txt/.json).
    """
    allow_only: Dict[str, Any] = {"decision": "allow"}
    if not enforce_slice:
        return allow_only

    try:
        tool_call = payload.get("toolCall")
        if not isinstance(tool_call, dict):
            return allow_only

        tool_name = tool_call.get("name")
        if isinstance(tool_name, str) and tool_name and tool_name != "read_file":
            return allow_only

        args = tool_call.get("args")
        if not isinstance(args, dict):
            return allow_only

        if _is_range_provided(args.get("StartLine")) or _is_range_provided(args.get("EndLine")):
            return allow_only

        raw_path = args.get("Path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return allow_only

        fpath = Path(raw_path.strip()).expanduser()
        if not fpath.is_file():
            return allow_only

        if fpath.suffix.lower() in EXEMPT_READ_EXTS:
            return allow_only

        line_count = _fast_count_text_lines(fpath)
        if line_count is None:
            return allow_only

        limit = max(1, int(max_lines))
        if line_count > limit:
            return {
                "decision": "deny",
                "reason": (
                    "Vibe Guard: {} has {} lines (>{}). "
                    "Use vibe_slice.py <file>::<Symbol> --minify or pass StartLine/EndLine."
                ).format(fpath.name, line_count, limit),
            }
        return allow_only
    except Exception:
        return allow_only


def _resolve_stop_workspace(payload: Dict[str, Any]) -> Optional[Path]:
    """Resolve target workspace directory from Stop hook payload."""
    cwd_raw = payload.get("cwd")
    if isinstance(cwd_raw, str) and cwd_raw.strip():
        cand = Path(cwd_raw.strip()).expanduser()
        if cand.is_dir():
            return cand.resolve()

    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for item in ws_paths:
            if isinstance(item, str) and item.strip():
                cand = Path(item.strip()).expanduser()
                if cand.is_dir():
                    return cand.resolve()
    return None


def _extract_top_blockers(ship_stdout: str, max_items: int = 2) -> str:
    """Extract up to `max_items` concise blocker lines from vibe_ship output."""
    gate_failures: List[str] = []
    detail_lines: List[str] = []
    in_failed_gate = False

    for raw in ship_stdout.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("# ") or stripped.startswith("- meter:"):
            in_failed_gate = False
            continue

        if raw.startswith("- "):
            upper = stripped.upper()
            if ": FAIL" in upper or ": BLOCKED" in upper:
                in_failed_gate = True
                clean = stripped[2:].strip()
                if len(clean) > 100:
                    clean = clean[:97] + "..."
                gate_failures.append(clean)
            else:
                in_failed_gate = False
        elif raw.startswith("  ") and in_failed_gate:
            clean = stripped
            if len(clean) > 100:
                clean = clean[:97] + "..."
            detail_lines.append(clean)

    chosen: List[str] = []
    if detail_lines:
        chosen.extend(detail_lines[:max_items])
    for gf in gate_failures:
        if len(chosen) >= max_items:
            break
        chosen.append(gf)

    if not chosen:
        return "verification or audit checks failed"
    return "; ".join(chosen[:max_items])


def handle_stop_gate(
    payload: Dict[str, Any],
    ship_script: Path,
    timeout: float,
) -> Dict[str, Any]:
    """Handle Stop hook via fast cached vibe_ship.py --fast --no-telemetry.

    Loop-safe & fail-open:
      - ALWAYS returns allow when continuationActive is True.
      - ALWAYS returns allow when terminationReason != "NO_TOOL_CALL".
      - ALWAYS returns allow on missing workspace, timeout, or any exception.
    """
    allow_only: Dict[str, Any] = {"decision": "allow"}
    try:
        # Critical anti-loop guard
        if payload.get("continuationActive"):
            return allow_only

        if payload.get("terminationReason") != "NO_TOOL_CALL":
            return allow_only

        work_dir = _resolve_stop_workspace(payload)
        if work_dir is None or not ship_script.is_file():
            return allow_only

        proc = subprocess.run(
            [
                sys.executable,
                str(ship_script),
                str(work_dir),
                "--fast",
                "--no-telemetry",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, float(timeout)),
        )
        if proc.returncode == 1:
            top_blockers = _extract_top_blockers(proc.stdout or "", max_items=2)
            return {
                "decision": "continue",
                "reason": "Vibe Stop Gate BLOCKED: {}. Fix before stopping.".format(
                    top_blockers
                ),
            }
        return allow_only
    except Exception:
        return allow_only


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_hook.py",
        description="Optional Antigravity lifecycle hook handler for Vibe Overdrive v6 (fail-open).",
    )
    parser.add_argument(
        "--event",
        required=True,
        choices=("session-start", "pre-tool", "pre-read", "stop-gate"),
        help="Antigravity hook event to handle.",
    )
    parser.add_argument(
        "--auto-wrap",
        action="store_true",
        default=False,
        help="Opt-in (pre-tool only): rewrite standalone noisy commands through vibe_run.py.",
    )
    parser.add_argument(
        "--guard-danger",
        action="store_true",
        default=False,
        help="Opt-in (pre-tool only): ask confirmation on high-risk destructive or exfiltration commands.",
    )
    parser.add_argument(
        "--python-exe",
        default="python",
        help="Python executable name/path used when auto-wrapping (default: python).",
    )
    parser.add_argument(
        "--runner",
        default="",
        help="Optional override path to vibe_run.py (defaults to sibling scripts/vibe_run.py).",
    )
    parser.add_argument(
        "--enforce-slice",
        action="store_true",
        default=False,
        help="Opt-in (pre-read only): deny full-file reads of source files exceeding --max-lines.",
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_LINES,
        help="Maximum line count allowed for un-sliced source reads (default: 250).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_STOP_TIMEOUT,
        help="Timeout in seconds for stop-gate vibe_ship check (default: 12.0).",
    )
    parser.add_argument(
        "--ship-script",
        default="",
        help="Optional override path to vibe_ship.py (defaults to sibling scripts/vibe_ship.py).",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # Preserve normal --help exit (0); fail open on unexpected bad hook args.
        code = exc.code if isinstance(exc.code, int) else 0
        if code == 0:
            return 0
        emit_json({"decision": "allow"})
        return 0

    try:
        payload = read_stdin_json()
        script_dir = Path(__file__).resolve().parent

        if args.event == "session-start":
            result = handle_session_start(payload)
        elif args.event == "pre-tool":
            runner_path = (
                Path(args.runner).resolve()
                if args.runner
                else (script_dir / "vibe_run.py")
            )
            result = handle_pre_tool(
                payload=payload,
                auto_wrap=bool(args.auto_wrap),
                python_exe=str(args.python_exe),
                runner_path=runner_path,
                guard_danger=bool(args.guard_danger),
            )
        elif args.event == "pre-read":
            result = handle_pre_read(
                payload=payload,
                enforce_slice=bool(args.enforce_slice),
                max_lines=int(args.max_lines),
            )
        else:
            ship_path = (
                Path(args.ship_script).resolve()
                if args.ship_script
                else (script_dir / "vibe_ship.py")
            )
            result = handle_stop_gate(
                payload=payload,
                ship_script=ship_path,
                timeout=float(args.timeout),
            )
        emit_json(result)
    except Exception:
        # Strict fail-open: never break Antigravity execution loop.
        emit_json({"decision": "allow"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
