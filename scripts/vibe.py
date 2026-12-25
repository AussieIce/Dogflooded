#!/usr/bin/env python3
"""Vibe Overdrive v6 — Unified Single-Entry CLI Router.

Dispatches `python vibe.py <cmd> [args...]` to the appropriate Vibe Overdrive
engine while preserving stdin/stdout/stderr and exact exit codes.
"""
from __future__ import annotations

import difflib
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import vibe_common  # noqa: E402

# Map command -> (script_filename, prepended_subargs)
COMMAND_MAP: Dict[str, Tuple[str, List[str]]] = {
    "batch": ("vibe_batch.py", []),
    "autopilot": ("vibe_autopilot.py", []),
    "dsl": ("vibe_dsl.py", []),
    "ctx": ("vibe_context.py", []),
    "context": ("vibe_context.py", []),
    "map": ("vibe_map.py", []),
    "slice": ("vibe_slice.py", []),
    "search": ("vibe_search.py", []),
    "graph": ("vibe_graph.py", []),
    "design": ("vibe_design.py", []),
    "scaffold": ("vibe_scaffold.py", []),
    "codemod": ("vibe_codemod.py", []),
    "apply": ("vibe_apply.py", []),
    "run": ("vibe_run.py", []),
    "verify": ("vibe_verify.py", []),
    "audit": ("vibe_audit.py", []),
    "diff": ("vibe_diff.py", []),
    "ship": ("vibe_ship.py", []),
    "memory": ("vibe_memory.py", []),
    "mem": ("vibe_memory.py", []),
    "state": ("vibe_state.py", []),
    "meter": ("vibe_state.py", ["meter"]),
    "handoff": ("vibe_state.py", ["handoff"]),
    "split": ("vibe_split.py", []),
    "probe": ("vibe_probe.py", []),
    "ground": ("vibe_ground.py", []),
    "session-audit": ("vibe_session_audit.py", []),
    "session_audit": ("vibe_session_audit.py", []),
    "app-filter": ("vibe_app_filter.py", []),
    "doctor": ("vibe_setup.py", ["doctor"]),
    "setup": ("vibe_setup.py", []),
}

CHEAT_SHEET = """Vibe Overdrive v6 — Unified CLI: python vibe.py <cmd> [args...]
  [Orient]  autopilot | dsl | batch | ctx (context) | map | slice | search | graph | split
  [Build]   design | scaffold | codemod | apply
  [Verify]  run | verify | audit | diff | probe | ground | session-audit | app-filter | ship
  [Memory]  memory (mem) | state | meter | handoff
  [Setup]   doctor | setup [doctor|enable-hooks|disable-hooks|init-config]

Quick commands:
  ctx <goal>          Ranked multi-file context pack for a task
  batch --spec <file> Run multiple engines in 1 turn
  apply --ship        Atomic multi-file patch + verify + audit + diff
  probe <url>         Zero-token localhost HTML/asset/API smoke check
  split <file>        Plan clean module split for oversized files
  doctor [path]       Check Python, Node/AST, Git, scripts & hooks
  meter / handoff     Token savings scorecard / session handoff brief

Run `python vibe.py <cmd> --help` for command-specific flags."""


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    if argv is None:
        argv = sys.argv[1:]

    if not argv or argv[0] in ("-h", "--help", "help"):
        print(CHEAT_SHEET)
        return 0

    cmd = argv[0].lower()
    extra_args = argv[1:]

    entry = COMMAND_MAP.get(cmd)
    if entry is None:
        suggestions = difflib.get_close_matches(cmd, sorted(COMMAND_MAP.keys()), n=3, cutoff=0.5)
        hint = " (did you mean: {}?)".format(", ".join(suggestions)) if suggestions else ""
        sys.stderr.write("[vibe] unknown command {!r}{}. Run `python vibe.py --help`.\n".format(cmd, hint))
        return 2

    target_name, prefix_args = entry
    target_path = SCRIPTS_DIR / target_name
    if not target_path.is_file():
        sys.stderr.write("[vibe] script not found: {}\n".format(target_path))
        return 1

    full_cmd = [sys.executable, str(target_path)] + prefix_args + extra_args
    try:
        proc = subprocess.run(full_cmd)
        return int(proc.returncode)
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        sys.stderr.write("[vibe] failed to launch {}: {}\n".format(target_name, exc))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
