# Using Dogflooded Across 12 AI Coding Agents

`vibe_mcp_server.py` (`uvx dogflooded`) speaks standard MCP JSON-RPC 2.0 over stdio (`2024-11-05`, `2025-03-26`, `2025-06-18`) and requires only Python 3.10+ (plus Node.js optionally for TS/JS AST).

### Instant 1-Command Config Generator (`v1.8.2`)
```bash
python scripts/vibe_setup.py install-mcp --list
python scripts/vibe_setup.py install-mcp cursor --write
python scripts/vibe_setup.py install-mcp windsurf --write
python scripts/vibe_setup.py install-mcp vscode-copilot --write
python scripts/vibe_setup.py install-mcp opencode --write
```

Supported clients: `claude-code`, `claude-desktop`, `cursor`, `windsurf`, `codex`, `gemini-cli`, `antigravity`, `vscode-copilot`, `cline`, `roo-code`, `zed`, and `opencode` (works with Grok, DeepSeek, Qwen, Llama, and local models).

## 0. Make Agents Actually Call Dogflooded (Important)

By default, most coding agents ignore lazy-loaded MCP tools and fall back to built-in `read_file` on every turn. Add this short rule to your `CLAUDE.md`, `AGENTS.md`, or `.cursorrules` so the agent uses Dogflooded where it actually saves context:

```markdown
## Dogflooded v1.8.2 MCP Routing
- Before editing code or diagnosing a stack trace, call `vibe_orient(path=".", query="<task or traceback>", autopilot=true)` to get edit-ready AST slices, SHA-256 hashes, caller contracts, and targeted unit-test commands in 1 turn.
- For code files over **200 lines**, call `vibe_slice` (`signatures_only: true` for API scans, `skeleton: true` to fold large literals, `raw_unredacted: true` for verbatim patch prep) instead of reading whole files.
- When changing 1–10 lines inside a function across 25+ languages, use `vibe_edit_and_ship` with `{"file": "...", "symbol": "fn", "sub": [["old", "new"]]}` (`targeted_tests: true`) or `vibe_ship(action="dsl", query='@sub ...')` to avoid echoing unchanged lines.
- Skip `vibe_*` and use built-in file reads for small files (<200 lines), configs, Markdown, images, or PDFs.
- On long sessions (>100k context or >=4 images), run `vibe_ship(action="compact")` then compact chat history — tool output slicing cannot shrink prior history or images.
```

## 1. Claude Code (CLI)

Register the MCP server globally:

```bash
claude mcp add --scope user dogflooded -- python "/path/to/dogflooded/vibe_mcp_server.py"
```

Or add to a project's `.mcp.json`:

```json
{
  "mcpServers": {
    "dogflooded": {
      "command": "python",
      "args": ["/path/to/dogflooded/vibe_mcp_server.py"],
      "env": {
        "PYTHONUNBUFFERED": "1",
        "VIBE_SCRIPTS_DIR": "/path/to/dogflooded/scripts"
      }
    }
  }
}
```

Optional: copy `plugins/dogflooded/rules/AGENTS.md` into your `CLAUDE.md` (or `~/.claude/CLAUDE.md`) to keep the pushback and safe-MCP rules active.

## 2. Claude Desktop

Add to `%APPDATA%\Claude\claude_desktop_config.json` (Windows) or `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS):

```json
{
  "mcpServers": {
    "dogflooded": {
      "command": "python",
      "args": ["/path/to/dogflooded/vibe_mcp_server.py"],
      "env": {
        "PYTHONUNBUFFERED": "1",
        "VIBE_SCRIPTS_DIR": "/path/to/dogflooded/scripts"
      }
    }
  }
}
```

## 3. OpenAI Codex CLI

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.dogflooded]
command = "python"
args = ["/path/to/dogflooded/vibe_mcp_server.py"]

[mcp_servers.dogflooded.env]
PYTHONUNBUFFERED = "1"
VIBE_SCRIPTS_DIR = "/path/to/dogflooded/scripts"
```

Optional: copy `plugins/dogflooded/rules/AGENTS.md` into `~/.codex/AGENTS.md` or your repo's `AGENTS.md`.

## 4. Cursor

Add to `.cursor/mcp.json` (or `~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "dogflooded": {
      "command": "python",
      "args": ["/path/to/dogflooded/vibe_mcp_server.py"],
      "env": {
        "PYTHONUNBUFFERED": "1",
        "VIBE_SCRIPTS_DIR": "/path/to/dogflooded/scripts"
      }
    }
  }
}
```

## 5. Moving to Another Machine (Portable Layout)

Put `vibe_mcp_server.py` and the `scripts/` folder side by side in any directory:

```text
dogflooded-portable/
├── vibe_mcp_server.py
└── scripts/
```

`vibe_mcp_server.py` checks in order:
1. `VIBE_SCRIPTS_DIR` environment variable
2. Sibling `./scripts` next to `vibe_mcp_server.py`
3. `~/.gemini/config/skills/dogflooded/scripts`
4. `~/.claude/skills/dogflooded/scripts`
5. `~/.codex/skills/dogflooded/scripts`

## 6. Provider Pricing Presets (`vibe_split.py`)

Use `--provider` to match your model family when sharding or modeling costs:

```bash
python scripts/vibe_split.py experiment . --provider claude
python scripts/vibe_split.py experiment . --provider openai
python scripts/vibe_split.py experiment . --provider gemini
```
