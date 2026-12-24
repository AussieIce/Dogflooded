#!/usr/bin/env python3
"""
vibe_session_audit.py — Zero-dependency Agent Transcript Token-Leak Auditor.

Scans an AI coding agent JSONL transcript (Antigravity, Claude Code, Codex) and
pinpoints the 4 highest-leverage token leaks:
  1. Separate image/screenshot reads (multimodal context bloat) -> stitch into contact sheets
  2. Repeated full-file write_file churn -> extract shared helpers & patch symbols
  3. Large edit_file Target echoes -> use zero-target vibe_edit_and_ship
  4. Long inline run_command scripts -> use vibe_run + small reusable scripts
"""

from __future__ import annotations

import collections
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")


def _resolve_transcript(path_str: str) -> Optional[Path]:
    p = Path(path_str).expanduser().resolve()
    if p.is_file():
        return p
    if p.is_dir():
        for cand in (
            p / "transcript.jsonl",
            p / ".system_generated" / "logs" / "transcript.jsonl",
        ):
            if cand.is_file():
                return cand
        # Fallback: most recent .jsonl inside directory
        jsonls = sorted(p.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)
        if jsonls:
            return jsonls[0]
    return None


def _iter_tool_calls(rec: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """Extract (tool_name, args_dict) across Antigravity / Claude Code / Codex JSONL formats."""
    found: List[Tuple[str, Dict[str, Any]]] = []
    # Antigravity format
    for tc in rec.get("tool_calls") or []:
        if isinstance(tc, dict):
            name = str(tc.get("name") or tc.get("function", {}).get("name") or "unknown")
            args = tc.get("args") or tc.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {"raw": args}
            if isinstance(args, dict):
                found.append((name, args))
    # Claude Code / Anthropic messages format
    msg = rec.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), list):
        for block in msg["content"]:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                name = str(block.get("name") or "unknown")
                args = block.get("input") or {}
                if isinstance(args, dict):
                    found.append((name, args))
    return found


def audit_transcript(path_str: str) -> Tuple[str, bool]:
    tp = _resolve_transcript(path_str)
    if tp is None or not tp.is_file():
        return f"Error: no JSONL transcript found at {path_str!r}.", True

    tool_cnt: collections.Counter = collections.Counter()
    tool_arg_tok: collections.Counter = collections.Counter()
    image_reads = 0
    long_cmds = 0
    large_writes = 0
    large_edits = 0
    app_captures = 0
    oversized_app_dumps = 0
    total_lines = 0
    total_out_chars = 0

    with tp.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            total_lines += 1
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue

            # Tool responses / multimodal image loads
            rtype = str(rec.get("type") or "")
            if rtype in ("GENERIC", "tool_result"):
                content_s = str(rec.get("content") or "")
                total_out_chars += len(line)
                if "Showing binary file of type image" in content_s:
                    image_reads += 1
                if len(content_s) >= 8000 and any(
                    k in content_s.lower() for k in ("rootwebarea", "listitem", "fra:", "data:image/", "layer #", "blendmode")
                ):
                    oversized_app_dumps += 1

            for name, args in _iter_tool_calls(rec):
                raw_args = json.dumps(args, ensure_ascii=False)
                tok = max(1, len(raw_args) // 4)
                tool_cnt[name] += 1
                tool_arg_tok[name] += tok

                lname = name.lower()
                if "read" in lname:
                    fp = str(args.get("Path") or args.get("path") or args.get("file_path") or "").lower()
                    if fp.endswith(IMG_EXTS):
                        # Avoid double-counting if GENERIC already counted it later; track separately below
                        pass
                elif "write" in lname:
                    body = str(args.get("Content") or args.get("content") or "")
                    if len(body) >= 1600 or body.count("\n") >= 40:
                        large_writes += 1
                elif "edit" in lname and "vibe_edit" not in lname:
                    tgt = str(args.get("Target") or args.get("old_string") or "")
                    if len(tgt) >= 500 or len(raw_args) >= 1200:
                        large_edits += 1
                elif lname in ("run_command", "bash", "execute_command", "shell"):
                    cmd_s = str(args.get("CommandLine") or args.get("command") or "")
                    if len(cmd_s) >= 400 or "python -c" in cmd_s:
                        long_cmds += 1
                elif any(k in lname for k in ("screenshot", "screen_capture", "capture_plugin_gui", "take_snapshot")):
                    app_captures += 1

    # Fallback image count from read_file args if transcript didn't include GENERIC markers
    if image_reads == 0:
        with tp.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                for name, args in _iter_tool_calls(rec):
                    if "read" in name.lower():
                        fp = str(args.get("Path") or args.get("path") or args.get("file_path") or "").lower()
                        if fp.endswith(IMG_EXTS):
                            image_reads += 1

    size_kb = tp.stat().st_size // 1024
    out_lines = [
        f"# VIBE SESSION AUDIT: {tp.name} ({total_lines} entries, {size_kb} KB)",
        "## Top Output-Token Burners (Tool Arguments)",
    ]
    if not tool_arg_tok:
        out_lines.append("  (no tool calls detected in transcript)")
    else:
        for name, tok in tool_arg_tok.most_common(6):
            out_lines.append(f"  - {name:24s} calls={tool_cnt[name]:3d}  ~{tok:,} out tok")
    if total_out_chars:
        out_lines.append(f"  - tool_responses (input)   ~{total_out_chars // 4:,} in tok")

    findings: List[str] = []
    if image_reads >= 4:
        findings.append(
            f"[LEAK] {image_reads} separate image reads (~{image_reads * 1200:,} multimodal tok/turn). "
            "Fix: stitch 4-6 lookdev/preview frames into 1 contact sheet before calling read_file (-75% image tokens)."
        )
    if large_writes >= 3:
        findings.append(
            f"[LEAK] {large_writes} large full-file write_file calls. "
            "Fix: extract shared helpers once and patch functions via vibe_edit_and_ship instead of rewriting scripts."
        )
    if large_edits >= 3:
        findings.append(
            f"[LEAK] {large_edits} large edit_file calls echoing old Target blocks. "
            "Fix: use zero-target vibe_edit_and_ship (symbol or start_line..end_line + expect_sha256) (~-50% edit output tok)."
        )
    if long_cmds >= 4:
        findings.append(
            f"[LEAK] {long_cmds} long/inline shell commands (e.g. python -c). "
            "Fix: use vibe_run for noisy tests/builds and keep reusable logic in small patched scripts."
        )
    if app_captures >= 4:
        findings.append(
            f"[LEAK] {app_captures} separate app/browser screenshot or DOM snapshot calls. "
            "Fix: batch lookdev frames into 1 contact sheet and use targeted DOM selectors instead of repeated full snapshots."
        )
    if oversized_app_dumps >= 2:
        findings.append(
            f"[LEAK] {oversized_app_dumps} oversized connected-app dumps (Chrome DOM/a11y, Blender frames, or Photoshop layers). "
            "Fix: route CLI runs via vibe_run(mode='blender'|'photoshop'|'chrome') or filter saved dumps with vibe_ship(action='filter_payload')."
        )

    out_lines.append("## Detected Token Leaks & Fixes")
    if findings:
        for f in findings:
            out_lines.append(f"  - {f}")
    else:
        out_lines.append("  - [CLEAN] No major token-leak anti-patterns detected.")

    return "\n".join(out_lines), False


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    target = args[0] if args else "."
    text, is_err = audit_transcript(target)
    print(text)
    return 1 if is_err else 0


if __name__ == "__main__":
    raise SystemExit(main())
