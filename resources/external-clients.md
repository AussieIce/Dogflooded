# Using Vibe Overdrive Outside Antigravity

`vibe_mcp_server.py` speaks standard MCP JSON-RPC 2.0 over stdio (`2024-11-05`, `2025-03-26`, `2025-06-18`) and requires only Python 3.8+ (plus Node.js optionally for TS/JS AST).

## 1. Claude Code (CLI)

Register the MCP server globally:

```bash
claude mcp add --scope user vibe-overdrive -- python "/path/to/dogflooded/vibe_mcp_server.py"
```

Or add to a project's `.mcp.json`:

```json
{
  "mcpServers": {
    "vibe-overdrive": {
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

Optional: copy `plugins/vibe-overdrive/rules/AGENTS.md` into your `CLAUDE.md` (or `~/.claude/CLAUDE.md`) to keep the pushback and safe-MCP rules active.

## 2. Claude Desktop

Add to `%APPDATA%\Claude\claude_desktop_config.json` (Windows) or `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS):

```json
{
  "mcpServers": {
    "vibe-overdrive": {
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
[mcp_servers.vibe_overdrive]
command = "python"
args = ["/path/to/dogflooded/vibe_mcp_server.py"]

[mcp_servers.vibe_overdrive.env]
PYTHONUNBUFFERED = "1"
VIBE_SCRIPTS_DIR = "/path/to/dogflooded/scripts"
```

Optional: copy `plugins/vibe-overdrive/rules/AGENTS.md` into `~/.codex/AGENTS.md` or your repo's `AGENTS.md`.

## 4. Cursor

Add to `.cursor/mcp.json` (or `~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "vibe-overdrive": {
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
vibe-overdrive-portable/
├── vibe_mcp_server.py
└── scripts/
```

`vibe_mcp_server.py` checks in order:
1. `VIBE_SCRIPTS_DIR` environment variable
2. Sibling `./scripts` next to `vibe_mcp_server.py`
3. `~/.gemini/config/skills/vibe-overdrive/scripts`
4. `~/.claude/skills/vibe-overdrive/scripts`
5. `~/.codex/skills/vibe-overdrive/scripts`

## 6. Provider Pricing Presets (`vibe_split.py`)

Use `--provider` to match your model family when sharding or modeling costs:

```bash
python scripts/vibe_split.py experiment . --provider claude
python scripts/vibe_split.py experiment . --provider openai
python scripts/vibe_split.py experiment . --provider gemini
```
