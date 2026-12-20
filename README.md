# dogflooded (Vibe Overdrive)

Local, zero-dependency MCP server and Python/Node code-intelligence toolkit for AI coding agents.
Works with **Antigravity**, **Claude Code**, **Claude Desktop**, **OpenAI Codex CLI**, and **Cursor**.

## What It Provides

6 native MCP tools (`vibe_mcp_server.py`) backed by 24 local scripts:
- `vibe_orient` — AST symbol map, ranked context pack, call-graph trace, circular imports, hotspots, CWE audit.
- `vibe_slice` — exact symbol/line-range extraction and definition-first code search (with `--raw-unredacted` for verbatim edit targets).
- `vibe_edit_and_ship` — atomic multi-file apply/undo and dry-run-by-default codemods (`rename`, `strip-debug`, `replace`).
- `vibe_generate` — deterministic WCAG design tokens, project blueprints, and test stubs.
- `vibe_run` — timeout-protected compressed command runner (`120s` default) and localhost HTTP smoke prober.
- `vibe_ship` — verification gate, Git or Git-free semantic diff, token meter, session handoff, AST token-splitting (`--provider gemini|claude|openai`), and Reflexion memory.

## Requirements

- Python 3.8+ (standard library only, zero `pip` dependencies)
- Node.js (optional, for native TypeScript/JavaScript AST parsing via `scripts/vibe_ts_ast.mjs`)

## Quickstart

Register `vibe_mcp_server.py` in your MCP client (see [`resources/external-clients.md`](resources/external-clients.md) for Claude Code, Claude Desktop, OpenAI Codex, and Cursor configs).

CLI usage:

```bash
python scripts/vibe.py map .
python scripts/vibe.py slice path/to/file.py::MyFunc --raw-unredacted
python scripts/vibe.py split experiment . --provider claude
```

## Tests

```bash
python -m unittest discover -s tests -v
```
