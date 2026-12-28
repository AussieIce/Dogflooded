#!/usr/bin/env python3
"""Ultra-Lean MCP Tool Definitions (JSON Schemas) for vibe_mcp_server.

Strictly 6 tools exposed over JSON-RPC 2.0 stdio; serialized wire payload is
~1,035 o200k_base tokens (4,049 bytes, -47.8% vs v1.7.0) to minimize per-session prompt overhead.
"""
from __future__ import annotations

from typing import Any, Dict, List

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "vibe_orient",
        "description": "AST repo map, context, call trace, cycles, CWE audit, or 1-turn autopilot.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "query": {"type": "string", "description": "Task query or stack trace."},
                "trace_symbol": {"type": "string"},
                "depth": {"type": "integer", "minimum": 1},
                "include_map": {"type": "boolean"},
                "include_hotspots": {"type": "boolean"},
                "include_cycles": {"type": "boolean"},
                "include_audit": {"type": "boolean"},
                "autopilot": {"type": "boolean", "description": "1-turn slice+sha256+callers+test."},
                "compact_wire": {"type": "boolean"},
                "budget": {"type": "integer", "minimum": 200},
                "force_full": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_slice",
        "description": "AST slice (`file::Sym`, `file::Sym?focus`, `::Sym`, `file:10-40`) or code search.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string"},
                "targets": {"type": "array", "items": {"type": "string"}},
                "search_query": {"type": "string"},
                "search_queries": {"type": "array", "items": {"type": "string"}},
                "defs_only": {"type": "boolean"},
                "with_imports": {"type": "boolean"},
                "minify": {"type": "boolean"},
                "skeleton": {"type": "boolean"},
                "signatures_only": {"type": "boolean"},
                "numbered": {"type": "boolean"},
                "raw_unredacted": {"type": "boolean"},
                "force_full": {"type": "boolean"},
                "max_lines": {"type": "integer", "minimum": 10},
                "budget": {"type": "integer", "minimum": 100},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_edit_and_ship",
        "description": "Atomic AST/line/target edits (`sub`/`insert_after`/`insert_before`/`delete_symbol`/`replace`), codemods, undo & ship.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "edits": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "{file,symbol,expect_sha256?,sub:[[old,new]]|insert_after:[a,c]|insert_before:[a,c]|delete_symbol:true|replace} or {file,start_line,end_line|target,replace} or {file,write|delete}.",
                },
                "codemod": {
                    "type": "object",
                    "description": "{action:rename|strip-debug|replace|undo,old,new,pattern,replacement,regex,ext,include,exclude,files,apply}.",
                },
                "undo_apply": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
                "rollback_on_block": {"type": "boolean"},
                "fast": {"type": "boolean"},
                "targeted_tests": {"type": "boolean"},
                "no_ship": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_generate",
        "description": "Generate WCAG design tokens, blueprints (react-app|python-cli|node-api), or AST test stubs.",
        "inputSchema": {
            "type": "object",
            "required": ["kind", "target"],
            "properties": {
                "kind": {"type": "string", "enum": ["design", "blueprint", "test_stub"]},
                "target": {"type": "string"},
                "theme": {"type": "string"},
                "mode": {"type": "string"},
                "accent": {"type": "string"},
                "format": {"type": "string"},
                "blueprint": {"type": "string"},
                "name": {"type": "string"},
                "framework": {"type": "string"},
                "overwrite": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_run",
        "description": "Compressed shell runner (auto|test|build|git|lint|install|18 connected apps|raw) or HTTP probe.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string"},
                "cwd": {"type": "string"},
                "path": {"type": "string"},
                "mode": {"type": "string"},
                "probe_url": {"type": "string"},
                "probe_api": {"type": "string"},
                "budget": {"type": "integer", "minimum": 100},
                "timeout": {"type": "integer", "minimum": 1},
                "allow_remote": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_ship",
        "description": "Ship gate, ground, verify_answer, autopilot, VibeDSL (`dsl`), diff, compact, shard split & memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "action": {
                    "type": "string",
                    "enum": [
                        "ship",
                        "diff",
                        "snapshot",
                        "token_tree",
                        "session_audit",
                        "filter_payload",
                        "ground",
                        "verify_answer",
                        "autopilot",
                        "dsl",
                        "compact",
                        "meter",
                        "handoff",
                        "split_shard",
                        "split_experiment",
                        "memory_learn",
                        "memory_invariant",
                        "memory_recall",
                        "state_note",
                    ],
                },
                "fast": {"type": "boolean"},
                "force": {"type": "boolean"},
                "price_in": {"type": "number"},
                "query": {"type": "string"},
                "symptom": {"type": "string"},
                "cause": {"type": "string"},
                "rule": {"type": "string"},
                "tags": {"type": "string"},
                "done": {"type": "string"},
                "decision": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
]
