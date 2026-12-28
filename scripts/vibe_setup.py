#!/usr/bin/env python3
"""Dogflooded — Health Doctor, Safe Hook Installer, Multi-Agent MCP Installer & Config Initializer.

Subcommands:
  doctor [path]
  enable-hooks [--project|--global] [--profile safe|turbo|strict] [path] [--dry-run]
  disable-hooks [--project|--global] [path] [--dry-run]
  init-config [path] [--force]
  install-mcp [client] [--write] [--dry-run] [--list]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS_DIR.parent
def _first_existing(*candidates: Path) -> Path:
    for cand in candidates:
        if cand.is_file():
            return cand
    return candidates[0]


# Repo layout keeps these at the root; the installed wheel ships copies
# inside the scripts package (see pyproject package-data), so doctor must
# look in both places or a PyPI/uvx install reports FAIL/WARN out of the box.
HOOK_TEMPLATE_PATH = _first_existing(
    SKILL_ROOT / "resources" / "hooks.dogflooded.json",
    SCRIPTS_DIR / "resources" / "hooks.dogflooded.json",
)
SKILL_MD_PATH = _first_existing(SKILL_ROOT / "SKILL.md", SCRIPTS_DIR / "SKILL.md")
TS_AST_PATH = SCRIPTS_DIR / "vibe_ts_ast.mjs"

sys.path.insert(0, str(SCRIPTS_DIR))

import vibe_common  # noqa: E402

EXPECTED_SCRIPTS: Tuple[str, ...] = (
    "vibe.py",
    "vibe_common.py",
    "vibe_batch.py",
    "vibe_context.py",
    "vibe_map.py",
    "vibe_slice.py",
    "vibe_search.py",
    "vibe_graph.py",
    "vibe_design.py",
    "vibe_scaffold.py",
    "vibe_codemod.py",
    "vibe_apply.py",
    "vibe_run.py",
    "vibe_verify.py",
    "vibe_audit.py",
    "vibe_diff.py",
    "vibe_ship.py",
    "vibe_memory.py",
    "vibe_state.py",
    "vibe_hook.py",
    "vibe_split.py",
    "vibe_probe.py",
    "vibe_setup.py",
)

CORE_REQUIRED_SCRIPTS: Tuple[str, ...] = (
    "vibe.py",
    "vibe_common.py",
    "vibe_map.py",
    "vibe_slice.py",
    "vibe_context.py",
    "vibe_setup.py",
    "vibe_probe.py",
)

DEFAULT_CONFIG: Dict[str, Any] = {
    "extra_ignore_dirs": [],
    "price_in": 3.0,
    "price_out": 15.0,
    "audit_ignore_rules": [],
}

VIBE_HOOK_PREFIX = "dogflooded-"

MCP_CLIENTS: Dict[str, Dict[str, Any]] = {
    "claude-code": {"label": "Claude Code CLI", "format": "json", "root_key": "mcpServers", "default_path": ".mcp.json", "cli_hint": "claude mcp add --scope user dogflooded -- uvx dogflooded"},
    "claude-desktop": {"label": "Claude Desktop", "format": "json", "root_key": "mcpServers", "default_path": "~/claude_desktop_config.json"},
    "cursor": {"label": "Cursor IDE", "format": "json", "root_key": "mcpServers", "default_path": "~/.cursor/mcp.json"},
    "windsurf": {"label": "Windsurf (Codeium)", "format": "json", "root_key": "mcpServers", "default_path": "~/.codeium/windsurf/mcp_config.json"},
    "codex": {"label": "OpenAI Codex CLI", "format": "toml", "root_key": "mcp_servers", "default_path": "~/.codex/config.toml"},
    "gemini-cli": {"label": "Gemini CLI", "format": "json", "root_key": "mcpServers", "default_path": "~/.gemini/settings.json"},
    "antigravity": {"label": "Google Antigravity", "format": "json", "root_key": "mcpServers", "default_path": "~/.gemini/antigravity/mcp_config.json"},
    "vscode-copilot": {"label": "VS Code GitHub Copilot", "format": "json", "root_key": "servers", "default_path": ".vscode/mcp.json"},
    "cline": {"label": "Cline (VS Code)", "format": "json", "root_key": "mcpServers", "default_path": "~/.cline/cline_mcp_settings.json"},
    "roo-code": {"label": "Roo Code", "format": "json", "root_key": "mcpServers", "default_path": ".roo/mcp.json"},
    "zed": {"label": "Zed Editor", "format": "json", "root_key": "context_servers", "default_path": "~/.config/zed/settings.json"},
    "opencode": {"label": "OpenCode (Grok / DeepSeek / Qwen / Local)", "format": "json", "root_key": "mcp", "default_path": "opencode.json"},
}


def _run_quick_cmd(cmd: List[str], cwd: Optional[Path] = None, timeout: float = 3.0) -> Tuple[int, str]:
    """Run a quick version/status probe without ever raising."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
            universal_newlines=True,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        first = out.splitlines()[0].strip() if out else ""
        return int(proc.returncode), first
    except FileNotFoundError:
        return 127, "not found"
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except OSError as exc:
        return 1, str(exc)


def _resolve_project_root(path_arg: Optional[str]) -> Path:
    """Resolve explicit path directly; fall back to find_repo_root(cwd) when omitted."""
    if path_arg:
        return Path(path_arg).expanduser().resolve()
    return vibe_common.find_repo_root(Path.cwd())


def _resolve_hooks_target(use_global: bool, path_arg: Optional[str]) -> Path:
    if use_global:
        return (Path.home() / ".gemini" / "config" / "hooks.json").resolve()
    root = _resolve_project_root(path_arg)
    return root / ".agents" / "hooks.json"


def _inspect_hooks_file(path: Path) -> str:
    """Return a concise status string for Vibe hooks in a hooks.json file."""
    if not path.is_file():
        return "none ({})".format(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return "INVALID JSON ({}: {})".format(path, exc)
    if not isinstance(data, dict):
        return "INVALID root (expected object) ({})".format(path)

    vibe_keys = sorted(k for k in data.keys() if k.startswith(VIBE_HOOK_PREFIX))
    custom_count = len(data) - len(vibe_keys)
    if not vibe_keys:
        return "0 vibe hooks, {} custom ({})".format(custom_count, path)

    enabled = [
        k[len(VIBE_HOOK_PREFIX):]
        for k in vibe_keys
        if isinstance(data.get(k), dict) and bool(data[k].get("enabled"))
    ]
    extra = ", +{} custom".format(custom_count) if custom_count else ""
    if enabled:
        return "{}/{} on [{}]{}".format(len(enabled), len(vibe_keys), ", ".join(enabled), extra)
    return "0/{} on (all disabled){}".format(len(vibe_keys), extra)


def _profile_enabled(hook_key: str, profile: str) -> bool:
    """Determine enabled boolean for a dogflooded-* hook key under a profile."""
    if profile == "strict":
        return True
    if profile == "safe":
        return hook_key == "dogflooded-session"
    if profile == "turbo":
        return hook_key in (
            "dogflooded-session",
            "dogflooded-autowrap",
            "dogflooded-danger-guard",
        )
    return False


def _atomic_write_json(target: Path, payload: Dict[str, Any]) -> None:
    """Write JSON atomically via sibling temp file + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / (target.name + ".tmp.{}".format(os.getpid()))
    text = json.dumps(payload, indent=2) + "\n"
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(str(tmp_path), str(target))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def cmd_doctor(args: argparse.Namespace) -> int:
    root = _resolve_project_root(args.path)
    issues = 0
    warnings = 0

    # 1. Python version
    py_ver = "{}.{}.{}".format(sys.version_info[0], sys.version_info[1], sys.version_info[2])
    py_ok = sys.version_info >= (3, 8)
    if not py_ok:
        issues += 1
    py_line = "python   : {} {} (>=3.8)".format("OK" if py_ok else "FAIL", py_ver)

    # 2. Node + vibe_ts_ast.mjs
    node_rc, node_out = _run_quick_cmd(["node", "--version"])
    ast_ok = TS_AST_PATH.is_file()
    if node_rc == 0 and ast_ok:
        node_line = "node/ast : OK {} | vibe_ts_ast.mjs ready".format(node_out)
    else:
        warnings += 1
        node_stat = node_out if node_rc == 0 else "node missing"
        ast_stat = "vibe_ts_ast.mjs ok" if ast_ok else "vibe_ts_ast.mjs missing"
        node_line = "node/ast : WARN {} | {} (TS AST fallback to regex)".format(node_stat, ast_stat)

    # 3. Git availability
    git_rc, git_out = _run_quick_cmd(["git", "--version"])
    if git_rc == 0:
        in_repo_rc, _ = _run_quick_cmd(["git", "rev-parse", "--is-inside-work-tree"], cwd=root)
        repo_flag = "repo=yes" if in_repo_rc == 0 else "repo=no"
        git_ver = git_out.replace("git version ", "")
        git_line = "git      : OK {} | {}".format(git_ver, repo_flag)
    else:
        warnings += 1
        git_line = "git      : WARN missing (vibe_diff/ship limited)"

    # 4. Expected scripts
    missing = [name for name in EXPECTED_SCRIPTS if not (SCRIPTS_DIR / name).is_file()]
    present_count = len(EXPECTED_SCRIPTS) - len(missing)
    missing_core = [name for name in CORE_REQUIRED_SCRIPTS if name in missing]
    if not missing:
        scripts_line = "scripts  : OK {}/{} present".format(present_count, len(EXPECTED_SCRIPTS))
    elif missing_core:
        issues += 1
        scripts_line = "scripts  : FAIL {}/{} (missing: {})".format(
            present_count, len(EXPECTED_SCRIPTS), ", ".join(missing)
        )
    else:
        warnings += 1
        scripts_line = "scripts  : WARN {}/{} (missing: {})".format(
            present_count, len(EXPECTED_SCRIPTS), ", ".join(missing)
        )

    # 5. SKILL.md readable
    try:
        skill_text = SKILL_MD_PATH.read_text(encoding="utf-8")
        skill_line = "skill.md : OK readable ({:,} chars)".format(len(skill_text))
    except OSError as exc:
        issues += 1
        skill_line = "skill.md : FAIL unreadable ({})".format(exc)

    # 6. .vibe/config.json
    cfg_path = root / ".vibe" / "config.json"
    if not cfg_path.is_file():
        cfg_line = "config   : DEFAULT (not created; run `vibe setup init-config`)"
    else:
        try:
            cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg_data, dict):
                cfg_line = "config   : OK {} (keys={})".format(cfg_path.name, len(cfg_data))
            else:
                warnings += 1
                cfg_line = "config   : WARN {} (not a JSON object)".format(cfg_path)
        except Exception as exc:
            warnings += 1
            cfg_line = "config   : WARN invalid JSON ({})".format(exc)

    # 7. Hooks status (project + global + template)
    proj_hooks = root / ".agents" / "hooks.json"
    glob_hooks = Path.home() / ".gemini" / "config" / "hooks.json"
    proj_line = "hooks/prj: {}".format(_inspect_hooks_file(proj_hooks))
    glob_line = "hooks/glb: {}".format(_inspect_hooks_file(glob_hooks))

    if HOOK_TEMPLATE_PATH.is_file():
        try:
            tpl = json.loads(HOOK_TEMPLATE_PATH.read_text(encoding="utf-8"))
            tpl_n = len(tpl) if isinstance(tpl, dict) else 0
            tpl_line = "hooks/tpl: OK {} ({} entries)".format(HOOK_TEMPLATE_PATH.name, tpl_n)
        except Exception as exc:
            warnings += 1
            tpl_line = "hooks/tpl: WARN invalid template ({})".format(exc)
    else:
        warnings += 1
        tpl_line = "hooks/tpl: WARN missing ({})".format(HOOK_TEMPLATE_PATH)

    status = "FAIL" if issues > 0 else ("WARN" if warnings > 0 else "READY")
    header = "# VIBE DOCTOR: {} [{} | issues={} warnings={}]".format(root, status, issues, warnings)
    print(header)
    for line in (py_line, node_line, git_line, scripts_line, skill_line, cfg_line, proj_line, glob_line, tpl_line):
        print(line)
    return 1 if issues > 0 else 0


def cmd_enable_hooks(args: argparse.Namespace) -> int:
    if not HOOK_TEMPLATE_PATH.is_file():
        sys.stderr.write("[vibe_setup] hook template missing: {}\n".format(HOOK_TEMPLATE_PATH))
        return 1
    try:
        template = json.loads(HOOK_TEMPLATE_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        sys.stderr.write("[vibe_setup] failed to parse hook template: {}\n".format(exc))
        return 1
    if not isinstance(template, dict):
        sys.stderr.write("[vibe_setup] hook template must be a JSON object.\n")
        return 1

    target = _resolve_hooks_target(bool(args.use_global), args.path)
    existing: Dict[str, Any] = {}
    existed = target.is_file()

    if existed:
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
        except Exception as exc:
            sys.stderr.write("[vibe_setup] refusing to overwrite invalid JSON at {}: {}\n".format(target, exc))
            return 1
        if not isinstance(loaded, dict):
            sys.stderr.write("[vibe_setup] refusing to overwrite non-object JSON at {}\n".format(target))
            return 1
        existing = loaded

    merged: Dict[str, Any] = {}
    preserved_custom: List[str] = []
    for k, v in existing.items():
        if not k.startswith(VIBE_HOOK_PREFIX):
            merged[k] = v
            preserved_custom.append(k)
        elif k not in template:
            # Keep any extra dogflooded-* hook key, updating its enabled flag for profile.
            if isinstance(v, dict):
                copy_v = dict(v)
                copy_v["enabled"] = _profile_enabled(k, args.profile)
                merged[k] = copy_v
            else:
                merged[k] = v

    enabled_names: List[str] = []
    disabled_names: List[str] = []
    for k, v in template.items():
        if not k.startswith(VIBE_HOOK_PREFIX):
            continue
        if isinstance(v, dict):
            entry = dict(v)
            flag = _profile_enabled(k, args.profile)
            entry["enabled"] = flag
            merged[k] = entry
            short = k[len(VIBE_HOOK_PREFIX):]
            if flag:
                enabled_names.append(short)
            else:
                disabled_names.append(short)
        else:
            merged[k] = v

    scope = "global" if args.use_global else "project"
    if args.dry_run:
        print("# VIBE SETUP enable-hooks [DRY-RUN | scope={} | profile={}]".format(scope, args.profile))
        print("target   : {} ({})".format(target, "would backup & merge" if existed else "would create"))
        print("enabled  : {}".format(", ".join(enabled_names) if enabled_names else "none"))
        print("disabled : {}".format(", ".join(disabled_names) if disabled_names else "none"))
        print("preserved: {} non-vibe hook(s)".format(len(preserved_custom)))
        return 0

    backup_note = "none (new file)"
    if existed:
        backup_path = Path(str(target) + ".bak")
        try:
            shutil.copy2(str(target), str(backup_path))
            backup_note = str(backup_path)
        except OSError as exc:
            sys.stderr.write("[vibe_setup] failed to create backup {}: {}\n".format(backup_path, exc))
            return 1

    try:
        _atomic_write_json(target, merged)
    except OSError as exc:
        sys.stderr.write("[vibe_setup] failed to write {}: {}\n".format(target, exc))
        return 1

    print("# VIBE SETUP enable-hooks [OK | scope={} | profile={}]".format(scope, args.profile))
    print("target   : {}".format(target))
    print("backup   : {}".format(backup_note))
    print("enabled  : {}".format(", ".join(enabled_names) if enabled_names else "none"))
    print("disabled : {}".format(", ".join(disabled_names) if disabled_names else "none"))
    print("preserved: {} non-vibe hook(s)".format(len(preserved_custom)))
    return 0


def cmd_disable_hooks(args: argparse.Namespace) -> int:
    target = _resolve_hooks_target(bool(args.use_global), args.path)
    scope = "global" if args.use_global else "project"

    if not target.is_file():
        print("# VIBE SETUP disable-hooks [NOOP | scope={}]".format(scope))
        print("target   : {} (does not exist)".format(target))
        return 0

    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        sys.stderr.write("[vibe_setup] refusing to edit invalid JSON at {}: {}\n".format(target, exc))
        return 1
    if not isinstance(data, dict):
        sys.stderr.write("[vibe_setup] refusing to edit non-object JSON at {}\n".format(target))
        return 1

    disabled_keys: List[str] = []
    preserved_custom = 0
    updated: Dict[str, Any] = {}
    for k, v in data.items():
        if k.startswith(VIBE_HOOK_PREFIX) and isinstance(v, dict):
            entry = dict(v)
            entry["enabled"] = False
            updated[k] = entry
            disabled_keys.append(k[len(VIBE_HOOK_PREFIX):])
        else:
            updated[k] = v
            if not k.startswith(VIBE_HOOK_PREFIX):
                preserved_custom += 1

    if args.dry_run:
        print("# VIBE SETUP disable-hooks [DRY-RUN | scope={}]".format(scope))
        print("target   : {}".format(target))
        print("disable  : {}".format(", ".join(disabled_keys) if disabled_keys else "none"))
        print("preserved: {} non-vibe hook(s)".format(preserved_custom))
        return 0

    backup_path = Path(str(target) + ".bak")
    try:
        shutil.copy2(str(target), str(backup_path))
        _atomic_write_json(target, updated)
    except OSError as exc:
        sys.stderr.write("[vibe_setup] failed to update {}: {}\n".format(target, exc))
        return 1

    print("# VIBE SETUP disable-hooks [OK | scope={}]".format(scope))
    print("target   : {}".format(target))
    print("backup   : {}".format(backup_path))
    print("disabled : {}".format(", ".join(disabled_keys) if disabled_keys else "none"))
    print("preserved: {} non-vibe hook(s)".format(preserved_custom))
    return 0


def cmd_init_config(args: argparse.Namespace) -> int:
    root = _resolve_project_root(args.path)
    if not root.exists():
        sys.stderr.write("[vibe_setup] target path does not exist: {}\n".format(root))
        return 1

    vibe_dir = vibe_common.ensure_vibe_dir(root)
    cfg_path = vibe_dir / "config.json"

    if cfg_path.is_file() and not args.force:
        print("# VIBE SETUP init-config [EXISTS]")
        print("config   : {} (already exists; pass --force to overwrite)".format(cfg_path))
        return 0

    try:
        _atomic_write_json(cfg_path, DEFAULT_CONFIG)
    except OSError as exc:
        sys.stderr.write("[vibe_setup] failed to write {}: {}\n".format(cfg_path, exc))
        return 1

    action = "OVERWRITTEN" if args.force else "CREATED"
    print("# VIBE SETUP init-config [{}]".format(action))
    print("config   : {}".format(cfg_path))
    print("defaults : price_in=3.0, price_out=15.0, extra_ignore_dirs=[], audit_ignore_rules=[]")
    return 0


def build_mcp_snippet(client: str, use_uvx: bool = True) -> Tuple[str, Dict[str, Any]]:
    """Build an MCP config snippet (JSON or TOML) for any of the 12 supported AI coding agents."""
    meta = MCP_CLIENTS[client]
    server_script = str((SKILL_ROOT / "vibe_mcp_server.py").resolve())
    if use_uvx:
        cmd, args_list = "uvx", ["dogflooded"]
    else:
        cmd, args_list = "python", [server_script]

    if meta["format"] == "toml":
        toml_txt = (
            "[mcp_servers.dogflooded]\n"
            f'command = "{cmd}"\n'
            f"args = {json.dumps(args_list)}\n"
        )
        return toml_txt, meta

    rk = meta["root_key"]
    if client == "zed":
        entry = {"command": {"path": cmd, "args": args_list, "env": {}}}
    elif client == "opencode":
        entry = {"type": "local", "command": [cmd, *args_list], "enabled": True}
    elif client == "vscode-copilot":
        entry = {"type": "stdio", "command": cmd, "args": args_list}
    else:
        entry = {"command": cmd, "args": args_list}
    payload = {rk: {"dogflooded": entry}}
    return json.dumps(payload, indent=2), meta


def cmd_install_mcp(args: argparse.Namespace) -> int:
    if getattr(args, "list_clients", False) or not getattr(args, "client", None):
        print(f"# DOGFLOODED SUPPORTED AI AGENTS ({len(MCP_CLIENTS)})")
        for key, meta in MCP_CLIENTS.items():
            print(f"- {key:<16} {meta['label']} ({meta['default_path']})")
        return 0
    client = args.client.strip().lower()
    if client not in MCP_CLIENTS:
        sys.stderr.write(f"[vibe_setup] unknown client {client!r}. Supported: {', '.join(MCP_CLIENTS)}\n")
        return 2
    snippet, meta = build_mcp_snippet(client, use_uvx=not getattr(args, "python_path", False))
    target_path = Path(args.target).expanduser().resolve() if getattr(args, "target", None) else Path(meta["default_path"]).expanduser()
    if getattr(args, "write", False) and not getattr(args, "dry_run", False):
        if meta["format"] == "toml":
            existing = target_path.read_text(encoding="utf-8") if target_path.is_file() else ""
            if "[mcp_servers.dogflooded]" not in existing:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text((existing.rstrip() + "\n\n" + snippet).lstrip(), encoding="utf-8")
        else:
            existing_obj: Dict[str, Any] = {}
            if target_path.is_file():
                existing_obj = json.loads(target_path.read_text(encoding="utf-8"))
            new_obj = json.loads(snippet)
            rk = meta["root_key"]
            existing_obj.setdefault(rk, {})
            existing_obj[rk]["dogflooded"] = new_obj[rk]["dogflooded"]
            _atomic_write_json(target_path, existing_obj)
        print(f"# DOGFLOODED install-mcp [WRITTEN] {meta['label']} -> {target_path}")
        return 0
    print(f"# DOGFLOODED install-mcp [{meta['label']}] -> {target_path}")
    if meta.get("cli_hint"):
        print(f"# CLI shortcut: {meta['cli_hint']}")
    print(snippet)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_setup.py",
        description="Dogflooded health doctor, safe hook manager, multi-agent MCP installer & config initializer.",
    )
    sub = parser.add_subparsers(dest="subcmd")

    p_doc = sub.add_parser("doctor", help="Print environment, script & hooks readiness scorecard.")
    p_doc.add_argument("path", nargs="?", default=None, help="Optional project path (defaults to repo root).")

    p_en = sub.add_parser("enable-hooks", help="Safely merge Dogflooded hooks into hooks.json.")
    g_en = p_en.add_mutually_exclusive_group()
    g_en.add_argument("--project", dest="use_global", action="store_false", help="Write <root>/.agents/hooks.json (default).")
    g_en.add_argument("--global", dest="use_global", action="store_true", help="Write ~/.gemini/config/hooks.json.")
    p_en.set_defaults(use_global=False)
    p_en.add_argument(
        "--profile",
        choices=("safe", "turbo", "strict"),
        default="safe",
        help="Hook profile: safe (session only), turbo (session+autowrap+danger), strict (all).",
    )
    p_en.add_argument("path", nargs="?", default=None, help="Optional project path (for --project).")
    p_en.add_argument("--dry-run", action="store_true", help="Preview changes without modifying disk.")

    p_dis = sub.add_parser("disable-hooks", help="Disable all dogflooded-* hooks without deleting user hooks.")
    g_dis = p_dis.add_mutually_exclusive_group()
    g_dis.add_argument("--project", dest="use_global", action="store_false", help="Target <root>/.agents/hooks.json (default).")
    g_dis.add_argument("--global", dest="use_global", action="store_true", help="Target ~/.gemini/config/hooks.json.")
    p_dis.set_defaults(use_global=False)
    p_dis.add_argument("path", nargs="?", default=None, help="Optional project path (for --project).")
    p_dis.add_argument("--dry-run", action="store_true", help="Preview changes without modifying disk.")

    p_cfg = sub.add_parser("init-config", help="Create clean <root>/.vibe/config.json template.")
    p_cfg.add_argument("path", nargs="?", default=None, help="Optional project path (defaults to repo root).")
    p_cfg.add_argument("--force", action="store_true", help="Overwrite existing .vibe/config.json.")

    p_mcp = sub.add_parser("install-mcp", help="Print or write Dogflooded MCP config for 12 AI coding agents.")
    p_mcp.add_argument("client", nargs="?", default=None, help="Agent client id (or pass --list).")
    p_mcp.add_argument("--list", dest="list_clients", action="store_true", help="List all supported AI coding agents.")
    p_mcp.add_argument("--write", action="store_true", help="Safely merge Dogflooded into the client's config file.")
    p_mcp.add_argument("--target", default=None, help="Override target config file path.")
    p_mcp.add_argument("--python-path", action="store_true", help="Use local python vibe_mcp_server.py instead of uvx dogflooded.")
    p_mcp.add_argument("--dry-run", action="store_true", help="Preview snippet without modifying disk.")

    return parser


def main(argv: List[str]) -> int:
    vibe_common.configure_stdio()
    parser = build_parser()
    if not argv:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)
    if args.subcmd == "doctor":
        return cmd_doctor(args)
    if args.subcmd == "enable-hooks":
        return cmd_enable_hooks(args)
    if args.subcmd == "disable-hooks":
        return cmd_disable_hooks(args)
    if args.subcmd == "init-config":
        return cmd_init_config(args)
    if args.subcmd == "install-mcp":
        return cmd_install_mcp(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
