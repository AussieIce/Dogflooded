# Dogflooded (Vibe Overdrive)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B%20stdlib%20only-green.svg)](#requirements)
[![MCP Compatible](https://img.shields.io/badge/MCP-JSON--RPC%202.0-purple.svg)](#quickstart)

Local, **zero-dependency** MCP server and Python/Node code-intelligence toolkit that cuts AI coding token usage via AST mapping, surgical symbol slicing, dry-run codemods, atomic multi-file edits, and verification gates.

Works with **Antigravity**, **Claude Code**, **Claude Desktop**, **OpenAI Codex CLI**, and **Cursor**.

---

## Real Output Example

Pulling one function (`_resolve_scripts_dir`) out of the 1,470-line `vibe_mcp_server.py` instead of reading the whole file:

```console
$ python scripts/vibe.py slice vibe_mcp_server.py::_resolve_scripts_dir --raw-unredacted --no-telemetry

=== vibe_mcp_server.py::_resolve_scripts_dir [L38-55] ===
  36| # ---------------------------------------------------------------------------
  37|
  38| def _resolve_scripts_dir() -> Path:
  39|     env_dir = os.environ.get("VIBE_SCRIPTS_DIR", "").strip()
  40|     if env_dir:
  41|         p = Path(env_dir).expanduser()
  42|         if p.is_dir():
  43|             return p
  44|     here = Path(__file__).resolve().parent
  45|     candidates = [
  46|         here / "scripts",
  47|         Path.home() / ".gemini" / "config" / "skills" / "vibe-overdrive" / "scripts",
  48|         Path.home() / ".claude" / "skills" / "vibe-overdrive" / "scripts",
  49|         Path.home() / ".codex" / "skills" / "vibe-overdrive" / "scripts",
  50|         here.parent.parent / "skills" / "vibe-overdrive" / "scripts",
  51|     ]
  52|     for cand in candidates:
  53|         if cand.is_dir():
  54|             return cand
  55|     return candidates[1]
  56|
  57|
[vibe: ~262 tok vs ~16,124 raw | -98.4% | 1 file(s)]
```

Running AST sharding & modeled cost routing on this repo with the Claude provider preset (`--provider claude`):

```console
$ python scripts/vibe.py split experiment . --provider claude --no-telemetry

# VIBE SPLIT EXPERIMENT: dogflooded (43 files | 304,885 raw tok | 382 AST shards)
Workload: multi-file feature (15,244 sliced work tok + 6,000 out tok) | Frontier=$15.00/$75.00/1M
Repo Shards: local:20sh(7.1% @$0.00/$0.00) | haiku:70sh(14.1% @$0.80/$4.00) | sonnet:95sh(16.3% @$3.00/$15.00) | opus:197sh(62.5% @$15.00/$75.00)
BPE Wire Compact (vibe_map): ~1,807 -> ~1,691 tok (-6.4% extra | 1 path alias)
Output Split (C): local=429t | haiku=844t | sonnet=977t | opus=3,750t (skel=300)

| Strategy | In Tok | Out Tok | Blended In $/1M | Blended Out $/1M | Total Cost | vs A (Monolithic) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| A. Monolithic Frontier (raw) | 304,885 | 6,000 | $15.00 | $75.00 | $5.02 | 1.00x (baseline) |
| B. Compressed Frontier (v5) | 17,051 | 6,000 | $15.00 | $75.00 | $0.706 | 7.1x (-86.0%) |
| C. Token-Split Hybrid (v6) | 16,935 | 6,000 | $10.48 | $49.88 | $0.477 | 10.5x (-90.5%) |

Verdict (modeled estimate, not live API billing): v6 Hybrid est. 10.5x vs Monolithic (-90.5%) and 1.5x vs v5 Compressed (-32.5%) via $10.48/1M in & $49.88/1M out blended rates.
```

> **Honest note on numbers:** The `raw` baseline compares against reading files in full (an upper bound). On real coding sessions — once you include fixed system prompts and conversation history — expect roughly **50–90% fewer file-read tokens** (around **5x–15x** lower read-heavy session spend), not magic 99.9% savings.

---

## What It Provides

6 native MCP tools (`vibe_mcp_server.py`) backed by 24 local scripts:

| Tool | Purpose |
| :--- | :--- |
| `vibe_orient` | AST symbol map, ranked context pack, call-graph trace, circular imports, hotspots, and heuristic CWE audit |
| `vibe_slice` | Surgical symbol/line-range extraction and definition-first search (supports `raw_unredacted=true` for verbatim edit targets) |
| `vibe_edit_and_ship` | Atomic multi-file edits with rollback/undo and dry-run-by-default codemods (`rename`, `strip-debug`, `replace`) |
| `vibe_generate` | Deterministic WCAG design tokens, project blueprints, and AST-derived test stubs |
| `vibe_run` | Timeout-protected (`120s` default) compressed command runner and localhost-only HTTP smoke prober |
| `vibe_ship` | Verification gate, Git or Git-free semantic diff, token meter, session handoff, AST token-splitting (`--provider gemini\|claude\|openai`), and Reflexion memory |

### Safety Defaults
- Codemods **preview (dry-run) by default** unless `apply=true` is explicitly passed.
- `vibe_run` kills timed-out command trees (`120s` default) and never inherits MCP stdin.
- `vibe_probe` restricts requests and redirects to loopback/private hosts unless `--allow-remote` is passed.
- `rules/AGENTS.md` keeps shell commands and file edits on your host agent's built-in approval/sandbox tools.

---

## Requirements

- **Python 3.8+** (standard library only — zero `pip` dependencies)
- **Node.js** *(optional)* — enables native TypeScript/JavaScript AST parsing via `scripts/vibe_ts_ast.mjs`

---

## Quickstart

### Claude Code
```bash
claude mcp add --scope user dogflooded -- python "/path/to/dogflooded/vibe_mcp_server.py"
```

### Claude Desktop / Cursor / OpenAI Codex / Antigravity
See [`resources/external-clients.md`](resources/external-clients.md) for copy-paste configs for every client.

### CLI
```bash
python scripts/vibe.py map .
python scripts/vibe.py slice path/to/file.py::MyFunc --raw-unredacted
python scripts/vibe.py split experiment . --provider claude
```

---

## Tests

```bash
python -m unittest discover -s tests -v
```
