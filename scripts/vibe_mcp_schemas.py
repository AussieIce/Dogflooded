#!/usr/bin/env python3
"""MCP Tool Definitions (JSON Schemas) for vibe_mcp_server.

Strictly 6 high-ROI tools exposed over JSON-RPC 2.0 stdio.
"""
from __future__ import annotations

from typing import Any, Dict, List

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "vibe_orient",
        "description": (
            "1-shot repo orientation with in-RAM AST indexing: ranked context pack, "
            "symbol map, call-graph trace, hotspots, circular imports, and CWE audit."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": ".", "description": "Repo or directory path."},
                "query": {"type": "string", "description": "Task/keyword query for ranked context pack."},
                "trace_symbol": {"type": "string", "description": "Symbol to trace callers/callees."},
                "depth": {"type": "integer", "default": 2, "minimum": 1, "description": "Trace or map depth."},
                "include_map": {"type": "boolean", "default": False, "description": "Include AST symbol map."},
                "include_hotspots": {"type": "boolean", "default": False, "description": "Include complexity hotspots."},
                "include_cycles": {"type": "boolean", "default": True, "description": "Check circular internal imports."},
                "include_audit": {"type": "boolean", "default": True, "description": "Run 17-class CWE/supply-chain audit."},
                "autopilot": {"type": "boolean", "default": False, "description": "1-turn task autopilot: edit-ready slices + sha256 + AST contracts/callers + targeted test command."},
                "compact_wire": {"type": "boolean", "default": True, "description": "Losslessly factor repeated path prefixes (@p1=...) when saving >=12 tokens."},
                "budget": {"type": "integer", "default": 1800, "minimum": 200, "description": "Max output token budget."},
                "force_full": {"type": "boolean", "default": False, "description": "Bypass session duplicate-output deduplication."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_slice",
        "description": (
            "Exact surgical symbol/line-range extractor or definition-first code search with "
            "secret redaction & injection tagging. Omit minify=true when preparing verbatim edit targets."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "root": {"type": "string", "default": ".", "description": "Repo root for relative paths."},
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Targets like ['src/auth.py::verify', 'src/api.py:10-40'].",
                },
                "search_query": {"type": "string", "description": "Single code search query (runs vibe_search)."},
                "search_queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Batch multiple code search queries in 1 call (budget split evenly).",
                },
                "defs_only": {"type": "boolean", "default": False, "description": "Match definitions only in search."},
                "with_imports": {"type": "boolean", "default": False, "description": "Prepend file import headers."},
                "minify": {
                    "type": "boolean",
                    "default": False,
                    "description": "Strip comments/blank runs; omit when preparing verbatim edit targets.",
                },
                "skeleton": {
                    "type": "boolean",
                    "default": False,
                    "description": "Fold large multi-line data literals (>=10 lines) while keeping all signatures, control flow, and calls.",
                },
                "signatures_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "Emit ultra-compact AST typed signatures, line ranges, and 1-line docstrings (~90-95% fewer tokens for API/Q&A inspection).",
                },
                "raw_unredacted": {
                    "type": "boolean",
                    "default": False,
                    "description": "Disable secret redaction and injection tagging for exact verbatim edit targets.",
                },
                "force_full": {
                    "type": "boolean",
                    "default": False,
                    "description": "Bypass session unchanged-slice deduplication and re-emit full body.",
                },
                "max_lines": {"type": "integer", "default": 160, "minimum": 10, "description": "Max lines per slice."},
                "budget": {"type": "integer", "default": 1200, "minimum": 100, "description": "Max token budget for search and multi-target MCP spill-guard."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_edit_and_ship",
        "description": (
            "Atomic multi-file patch (target/replace, ops, write, delete) or token-safe scoped codemod "
            "(rename, strip-debug, replace, undo) + instant ship verification in ONE call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": ".", "description": "Project root directory."},
                "edits": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "vibe_apply edit objects ({file, symbol+sub:[[old,new]] | symbol+insert_after:[anchor,code] | symbol+insert_before:[anchor,code] | symbol+delete_symbol:true | symbol/replace | start_line+end_line/replace | target/replace | ops | write | delete, expect_sha256?}). Zero-echo AST symbol mutations cut edit output tokens by 95-99%.",
                },
                "codemod": {
                    "type": "object",
                    "description": "Scoped refactor: {action: rename|strip-debug|replace|undo, old, new, pattern, replacement, regex, include, exclude, files, ext, apply}.",
                    "properties": {
                        "action": {"type": "string", "enum": ["rename", "strip-debug", "replace", "undo"]},
                        "old": {"type": "string"},
                        "new": {"type": "string"},
                        "pattern": {"type": "string"},
                        "replacement": {"type": "string"},
                        "regex": {"type": "boolean"},
                        "ext": {"type": "string"},
                        "include": {"type": "string"},
                        "exclude": {"type": "string"},
                        "files": {"type": "string"},
                        "apply": {"type": "boolean"},
                    },
                },
                "undo_apply": {"type": "boolean", "default": False, "description": "Restore last vibe_apply snapshot."},
                "dry_run": {"type": "boolean", "default": False, "description": "Validate/preview without writing."},
                "rollback_on_block": {"type": "boolean", "default": True, "description": "Auto-rollback if ship gate blocks."},
                "fast": {"type": "boolean", "default": True, "description": "Fast ship verify (syntax/type/lint)."},
                "targeted_tests": {"type": "boolean", "default": False, "description": "Auto-discover and run fast targeted unit tests covering edited files/symbols."},
                "no_ship": {"type": "boolean", "default": False, "description": "Skip post-edit ship gate."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_generate",
        "description": (
            "Zero-token deterministic generation directly to disk: WCAG 2.1 design token systems, "
            "production vertical-slice blueprints, or AST-derived adversarial test stubs."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["kind", "target"],
            "properties": {
                "kind": {"type": "string", "enum": ["design", "blueprint", "test_stub"], "description": "Generator kind."},
                "target": {"type": "string", "description": "Output file path (design), dir (blueprint), or source file (test_stub)."},
                "theme": {"type": "string", "default": "obsidian", "description": "Theme preset (obsidian|editorial|kinetic|botanical|brutalist|cyber|warm-minimal|aurora)."},
                "mode": {"type": "string", "default": "both", "description": "Color mode (dark|light|both)."},
                "accent": {"type": "string", "description": "Optional custom hex accent color."},
                "format": {"type": "string", "default": "css", "description": "Design format (css|tailwind|json|summary)."},
                "blueprint": {"type": "string", "default": "react-app", "description": "Blueprint template (react-app|python-cli|node-api)."},
                "name": {"type": "string", "default": "app", "description": "Project/package name for blueprint."},
                "framework": {"type": "string", "default": "auto", "description": "Test framework (auto|pytest|unittest|vitest)."},
                "overwrite": {"type": "boolean", "default": False, "description": "Overwrite existing files."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_run",
        "description": (
            "Compressed shell command execution (secret & prompt-injection scrubbed) "
            "or zero-token localhost HTTP/HTML/asset/API runtime smoke probe."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "Shell command to execute and compress."},
                "cwd": {"type": "string", "default": ".", "description": "Working directory for cmd."},
                "mode": {"type": "string", "default": "auto", "description": "Compression profile (auto|test|build|git|lint|install|blender|photoshop|chrome|raw)."},
                "probe_url": {"type": "string", "description": "Target http:// or https:// URL to smoke probe."},
                "probe_api": {"type": "string", "description": "Comma-separated API paths (e.g. '/health,/api/v1')."},
                "budget": {"type": "integer", "default": 900, "minimum": 100, "description": "Max output token budget."},
                "timeout": {"type": "integer", "default": 120, "minimum": 1, "description": "Kill cmd (and children) after N seconds."},
                "allow_remote": {"type": "boolean", "default": False, "description": "Allow probing non-local hosts."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vibe_ship",
        "description": (
            "Unified ship gate, semantic diff/snapshot, token/$ meter, session handoff, "
            "AST token-splitting, Reflexion memory bank, and working-state notes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "default": ".", "description": "Repository or target path."},
                "action": {
                    "type": "string",
                    "default": "ship",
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
                    "description": "Operation to run.",
                },
                "fast": {"type": "boolean", "default": True, "description": "Fast verify mode for ship."},
                "force": {"type": "boolean", "default": False, "description": "Bypass ship unchanged-repo cache."},
                "price_in": {"type": "number", "default": 3.0, "description": "Input USD per 1M tokens for meter/experiment."},
                "query": {"type": "string", "description": "Query for memory_recall/ground/autopilot, VibeDSL script for dsl, or draft markdown for verify_answer."},
                "symptom": {"type": "string", "description": "Bug symptom for memory_learn."},
                "cause": {"type": "string", "description": "Root cause for memory_learn."},
                "rule": {"type": "string", "description": "Prevention rule for memory_learn or memory_invariant."},
                "tags": {"type": "string", "description": "Comma-separated tags for memory entries."},
                "done": {"type": "string", "description": "Completed milestone for state_note."},
                "decision": {"type": "string", "description": "Architecture decision for state_note."},
            },
            "additionalProperties": False,
        },
    },
]
