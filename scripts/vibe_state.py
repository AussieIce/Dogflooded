#!/usr/bin/env python3
"""vibe_state.py - Zero-Bloat Working Memory, Session Handoff & Token Meter.

Maintains a compact (<350 tokens) <root>/.vibe/STATE.md working-memory file,
generates ultra-dense (<400 tokens) session handoff packs for /compact boundaries,
and aggregates cumulative token savings from <root>/.vibe/telemetry.jsonl.

Strictly Python 3.8+ standard library, Windows & Unix safe.
"""
from __future__ import annotations

import argparse
import datetime
import json
import shutil
import subprocess
import sys
from collections import Counter, OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common  # noqa: E402


STATE_TOKEN_LIMIT = 345
HANDOFF_TOKEN_LIMIT = 395
MAX_DONE = 8
MAX_DECISIONS = 8
MAX_ACTIVE_FILES = 10
MAX_BLOCKERS = 6
DEFAULT_PRICE_IN = 3.00
DEFAULT_PRICE_OUT = 15.00

KNOWN_TOOLS_ORDER = (
    "vibe_map",
    "vibe_slice",
    "vibe_search",
    "vibe_diff",
    "vibe_context",
    "vibe_design",
    "vibe_run",
    "vibe_verify",
)

COMMON_ENTRY_CANDIDATES = (
    "main.py",
    "app.py",
    "cli.py",
    "manage.py",
    "wsgi.py",
    "asgi.py",
    "server.py",
    "src/main.py",
    "src/app.py",
    "index.ts",
    "index.js",
    "src/index.ts",
    "src/index.tsx",
    "src/main.ts",
    "src/main.tsx",
    "src/App.tsx",
    "src/index.js",
    "app/page.tsx",
    "src/main.rs",
    "src/lib.rs",
    "main.go",
    "lib/main.dart",
    "SKILL.md",
)


# ---------------------------------------------------------------------------
# Project Fingerprinting
# ---------------------------------------------------------------------------

def detect_project_fingerprint(root: Path) -> Dict[str, Any]:
    """Detect stacks, entry points, and source file count for root."""
    files = vibe_common.iter_source_files(root, max_files=3000)
    lang_counts: Counter = Counter()
    for f in files:
        lang = vibe_common.detect_language(f)
        if lang not in ("json", "markdown", "yaml", "toml", "text"):
            lang_counts[lang] += 1

    stacks: List[str] = []
    manifest_map = (
        ("package.json", "node"),
        ("tsconfig.json", "typescript"),
        ("pyproject.toml", "python"),
        ("setup.py", "python"),
        ("requirements.txt", "python"),
        ("Cargo.toml", "rust"),
        ("go.mod", "go"),
        ("pubspec.yaml", "dart/flutter"),
        ("pom.xml", "java"),
        ("build.gradle", "java/kotlin"),
        ("Gemfile", "ruby"),
        ("composer.json", "php"),
    )
    for fname, label in manifest_map:
        if (root / fname).exists() and label not in stacks:
            stacks.append(label)

    for lang, _ in lang_counts.most_common(3):
        if lang not in stacks:
            stacks.append(lang)
    stacks = stacks[:4] or ["generic"]

    # Entry points
    entries: List[str] = []
    pkg_path = root / "package.json"
    if pkg_path.is_file():
        txt = vibe_common.read_text_safe(pkg_path, max_bytes=128 * 1024)
        if txt:
            try:
                pkg = json.loads(txt)
                if isinstance(pkg, dict):
                    for key in ("main", "module"):
                        val = pkg.get(key)
                        if isinstance(val, str) and val.strip():
                            clean = val.strip().lstrip("./")
                            if clean not in entries:
                                entries.append(clean)
            except ValueError:
                pass

    for cand in COMMON_ENTRY_CANDIDATES:
        if (root / cand).is_file() and cand not in entries:
            entries.append(cand)
        if len(entries) >= 4:
            break

    # Fallback: check cmd/*/main.go or scripts/*.py
    if len(entries) < 2:
        for f in files[:200]:
            rel = vibe_common.rel_posix(f, root)
            if rel.endswith("/main.go") or rel.endswith("/__main__.py"):
                if rel not in entries:
                    entries.append(rel)
            if len(entries) >= 4:
                break

    return {
        "name": root.name or str(root),
        "stack": ", ".join(stacks),
        "file_count": len(files),
        "entries": ", ".join(entries[:4]) if entries else "n/a",
    }


# ---------------------------------------------------------------------------
# STATE.md Model, Parser & Compact Serializer
# ---------------------------------------------------------------------------

def _empty_state(fp: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": fp["name"],
        "stack": fp["stack"],
        "file_count": str(fp["file_count"]),
        "entries": fp["entries"],
        "updated": _utc_now(),
        "goal": "(not set)",
        "phase": "init",
        "next": "(not set)",
        "decisions": [],
        "files": [],
        "done": [],
        "blockers": [],
    }


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%MZ")


def _clean_bullet(text: str, max_len: int = 120) -> str:
    cleaned = " ".join(text.strip().splitlines()).strip()
    while cleaned.startswith("- "):
        cleaned = cleaned[2:].strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len - 3].rstrip() + "..."
    return cleaned


def state_path(root: Path) -> Path:
    return root.resolve() / ".vibe" / "STATE.md"


def parse_state(path: Path, fp: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Parse existing .vibe/STATE.md into a structured dict."""
    base = _empty_state(fp or {"name": path.parent.parent.name, "stack": "unknown", "file_count": 0, "entries": "n/a"})
    text = vibe_common.read_text_safe(path, max_bytes=128 * 1024)
    if not text:
        return base

    section = ""
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("# VIBE STATE:"):
            base["name"] = ln.split(":", 1)[1].strip() or base["name"]
            continue
        if ln.startswith("## "):
            hdr = ln[3:].strip().lower()
            if hdr.startswith("decision"):
                section = "decisions"
            elif hdr.startswith("active file") or hdr == "files":
                section = "files"
            elif hdr.startswith("done"):
                section = "done"
            elif hdr.startswith("blocker"):
                section = "blockers"
            else:
                section = ""
            continue
        if not section and ln.startswith("- "):
            kv = ln[2:]
            if kv.startswith("Stack:"):
                # Format: Stack: x | Files: N | Entry: y
                parts = [p.strip() for p in kv.split("|")]
                for p in parts:
                    if p.startswith("Stack:"):
                        base["stack"] = p[6:].strip()
                    elif p.startswith("Files:"):
                        base["file_count"] = p[6:].strip()
                    elif p.startswith("Entry:"):
                        base["entries"] = p[6:].strip()
            elif kv.startswith("Updated:"):
                base["updated"] = kv[8:].strip()
            elif kv.startswith("Goal:"):
                base["goal"] = kv[5:].strip()
            elif kv.startswith("Phase:"):
                if "|" in kv and "Next:" in kv:
                    left, right = kv.split("|", 1)
                    base["phase"] = left.strip()[6:].strip()
                    r_strip = right.strip()
                    if r_strip.startswith("Next:"):
                        base["next"] = r_strip[5:].strip()
                else:
                    base["phase"] = kv[6:].strip()
            elif kv.startswith("Next:"):
                base["next"] = kv[5:].strip()
        elif section and ln.startswith("- "):
            item = ln[2:].strip()
            if item and item.lower() != "(none)":
                base[section].append(item)

    return base


def _dedupe_append(items: List[str], new_item: str, max_items: int, key_by_colon: bool = False) -> None:
    clean = _clean_bullet(new_item)
    if not clean:
        return
    if key_by_colon and ":" in clean:
        new_key = clean.split(":", 1)[0].strip().lower()
        items[:] = [it for it in items if not (":" in it and it.split(":", 1)[0].strip().lower() == new_key)]
    else:
        low = clean.lower()
        items[:] = [it for it in items if it.lower() != low]
    items.append(clean)
    if len(items) > max_items:
        del items[:-max_items]


def render_state(state: Dict[str, Any]) -> str:
    """Serialize state to Markdown while strictly staying under STATE_TOKEN_LIMIT (~345 tokens)."""
    # Copy lists so pruning does not lose caller reference unexpectedly
    decisions = list(state.get("decisions") or [])[-MAX_DECISIONS:]
    files = list(state.get("files") or [])[-MAX_ACTIVE_FILES:]
    done = list(state.get("done") or [])[-MAX_DONE:]
    blockers = list(state.get("blockers") or [])[-MAX_BLOCKERS:]

    def _build(dec: List[str], fls: List[str], dn: List[str], blk: List[str]) -> str:
        lines: List[str] = [
            "# VIBE STATE: {}".format(state.get("name", "project")),
            "- Stack: {} | Files: {} | Entry: {}".format(
                state.get("stack", "unknown"),
                state.get("file_count", "0"),
                state.get("entries", "n/a"),
            ),
            "- Updated: {}".format(state.get("updated", _utc_now())),
            "- Goal: {}".format(_clean_bullet(str(state.get("goal", "(not set)")), 140)),
            "- Phase: {} | Next: {}".format(
                _clean_bullet(str(state.get("phase", "init")), 40),
                _clean_bullet(str(state.get("next", "(not set)")), 120),
            ),
        ]
        if dec:
            lines.append("## Decisions")
            lines.extend("- " + x for x in dec)
        if fls:
            lines.append("## Active Files")
            lines.extend("- " + x for x in fls)
        if dn:
            lines.append("## Done")
            lines.extend("- " + x for x in dn)
        if blk:
            lines.append("## Blockers")
            lines.extend("- " + x for x in blk)
        return "\n".join(lines) + "\n"

    rendered = _build(decisions, files, done, blockers)
    # Iteratively prune oldest lower-priority items if over token budget
    while vibe_common.estimate_tokens(rendered) > STATE_TOKEN_LIMIT:
        if len(done) > 2:
            done.pop(0)
        elif len(files) > 3:
            files.pop(0)
        elif len(decisions) > 3:
            decisions.pop(0)
        elif len(done) > 0:
            done.pop(0)
        elif len(blockers) > 2:
            blockers.pop(0)
        else:
            # Trim long lines slightly as last resort
            decisions = [_clean_bullet(x, 70) for x in decisions]
            files = [_clean_bullet(x, 70) for x in files]
            done = [_clean_bullet(x, 70) for x in done]
            blockers = [_clean_bullet(x, 70) for x in blockers]
            rendered = _build(decisions, files, done, blockers)
            break
        rendered = _build(decisions, files, done, blockers)

    return rendered


def save_state(root: Path, state: Dict[str, Any]) -> Tuple[Path, str]:
    vibe_common.ensure_vibe_dir(root)
    state["updated"] = _utc_now()
    content = render_state(state)
    sp = state_path(root)
    with sp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return sp, content


# ---------------------------------------------------------------------------
# Git & Telemetry Helpers
# ---------------------------------------------------------------------------

def _git_dirty_summary(root: Path) -> str:
    if not (root / ".git").exists() or not shutil.which("git"):
        return "n/a (not a git repo)"
    try:
        proc = subprocess.run(
            ["git", "status", "--short", "--branch"],
            cwd=str(root),
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=8,
        )
        if proc.returncode != 0:
            return "git status unavailable"
        lines = proc.stdout.decode("utf-8", errors="replace").splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return "git status unavailable"

    branch = "detached"
    staged = 0
    modified = 0
    untracked = 0
    top_files: List[str] = []

    for ln in lines:
        if ln.startswith("## "):
            branch = ln[3:].strip().split("...")[0]
            continue
        if len(ln) < 4:
            continue
        x, y = ln[0], ln[1]
        fname = ln[3:].strip()
        if x == "?" and y == "?":
            untracked += 1
        else:
            if x not in (" ", "?"):
                staged += 1
            if y not in (" ", "?"):
                modified += 1
        if len(top_files) < 5:
            top_files.append(fname)

    total_dirty = staged + modified + untracked
    if total_dirty == 0:
        return "{} (clean)".format(branch)
    summary = "{} (staged:{}, mod:{}, untracked:{})".format(branch, staged, modified, untracked)
    if top_files:
        extra = " +{}".format(total_dirty - len(top_files)) if total_dirty > len(top_files) else ""
        summary += " -> {}{}".format(", ".join(top_files), extra)
    return summary


def load_telemetry_summary(root: Path) -> Dict[str, Any]:
    """Read <root>/.vibe/telemetry.jsonl and aggregate stats by tool."""
    tpath = root.resolve() / ".vibe" / "telemetry.jsonl"
    by_tool: "OrderedDict[str, Dict[str, int]]" = OrderedDict()
    total_calls = 0
    total_raw = 0
    total_out = 0
    total_saved = 0

    if tpath.is_file():
        text = vibe_common.read_text_safe(tpath, max_bytes=10 * 1024 * 1024) or ""
        seen_lines: set = set()
        for ln in text.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            # Byte-identical records (same second, tool, detail, sizes) are
            # double-logged calls; count them once.
            if ln in seen_lines:
                continue
            seen_lines.add(ln)
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            tool = str(rec.get("tool") or "other")
            raw_t = int(rec.get("raw_tokens") or 0)
            out_t = int(rec.get("out_tokens") or 0)
            saved_t = int(rec.get("saved_tokens") or max(0, raw_t - out_t))

            bucket = by_tool.setdefault(tool, {"calls": 0, "raw": 0, "out": 0, "saved": 0})
            bucket["calls"] += 1
            bucket["raw"] += raw_t
            bucket["out"] += out_t
            bucket["saved"] += saved_t

            total_calls += 1
            total_raw += raw_t
            total_out += out_t
            total_saved += saved_t

    pct = (total_saved / total_raw * 100.0) if total_raw > 0 else 0.0
    return {
        "path": tpath,
        "by_tool": by_tool,
        "total_calls": total_calls,
        "total_raw": total_raw,
        "total_out": total_out,
        "total_saved": total_saved,
        "pct": round(pct, 1),
    }


# ---------------------------------------------------------------------------
# Subcommand Handlers
# ---------------------------------------------------------------------------

def _resolve_root(path_arg: Optional[str]) -> Optional[Path]:
    p = Path(path_arg or ".").resolve()
    if not p.exists():
        sys.stderr.write("error: path does not exist: {}\n".format(path_arg))
        return None
    return vibe_common.find_repo_root(p)


def cmd_init(args: argparse.Namespace) -> int:
    root = _resolve_root(args.path)
    if root is None:
        return 2
    fp = detect_project_fingerprint(root)
    sp = state_path(root)
    if sp.is_file():
        state = parse_state(sp, fp)
        state["name"] = fp["name"]
        state["stack"] = fp["stack"]
        state["file_count"] = str(fp["file_count"])
        state["entries"] = fp["entries"]
    else:
        state = _empty_state(fp)

    if args.goal:
        state["goal"] = _clean_bullet(args.goal, 140)
    sp, content = save_state(root, state)
    tok = vibe_common.estimate_tokens(content)
    sys.stdout.write(content)
    sys.stdout.write("[state: saved {} (~{} tok)]\n".format(vibe_common.rel_posix(sp, root), tok))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    root = _resolve_root(args.path)
    if root is None:
        return 2
    sp = state_path(root)
    if not sp.is_file():
        sys.stdout.write(
            "No .vibe/STATE.md found in {}. Initialize with: python vibe_state.py init {}\n".format(
                root, args.path or "."
            )
        )
        return 0
    content = (vibe_common.read_text_safe(sp) or "").replace("\r\n", "\n")
    tok = vibe_common.estimate_tokens(content)
    sys.stdout.write(content.rstrip() + "\n")
    sys.stdout.write("[state: ~{} tok]\n".format(tok))
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    if not any([args.goal, args.phase, args.next]):
        sys.stderr.write("error: provide at least one of --goal, --phase, or --next.\n")
        return 2
    root = _resolve_root(args.path)
    if root is None:
        return 2
    fp = detect_project_fingerprint(root)
    sp = state_path(root)
    state = parse_state(sp, fp) if sp.is_file() else _empty_state(fp)

    changed: List[str] = []
    if args.goal is not None:
        state["goal"] = _clean_bullet(args.goal, 140)
        changed.append("goal")
    if args.phase is not None:
        state["phase"] = _clean_bullet(args.phase, 40)
        changed.append("phase")
    if args.next is not None:
        state["next"] = _clean_bullet(args.next, 120)
        changed.append("next")

    sp, content = save_state(root, state)
    tok = vibe_common.estimate_tokens(content)
    sys.stdout.write("Updated {} in {} (~{} tok)\n".format(", ".join(changed), vibe_common.rel_posix(sp, root), tok))
    sys.stdout.write("- Goal: {}\n".format(state["goal"]))
    sys.stdout.write("- Phase: {} | Next: {}\n".format(state["phase"], state["next"]))
    return 0


def cmd_note(args: argparse.Namespace) -> int:
    decisions = args.decision or []
    done_items = args.done or []
    blockers = args.blocker or []
    files = args.file or []
    clear_blockers = args.clear_blocker or []

    if not any([decisions, done_items, blockers, files, clear_blockers]):
        sys.stderr.write(
            "error: provide at least one of --decision, --done, --blocker, --file, or --clear-blocker.\n"
        )
        return 2

    root = _resolve_root(args.path)
    if root is None:
        return 2
    fp = detect_project_fingerprint(root)
    sp = state_path(root)
    state = parse_state(sp, fp) if sp.is_file() else _empty_state(fp)

    added: List[str] = []
    for d in decisions:
        _dedupe_append(state["decisions"], d, MAX_DECISIONS)
        added.append("decision")
    for dn in done_items:
        _dedupe_append(state["done"], dn, MAX_DONE)
        added.append("done")
    for blk in blockers:
        _dedupe_append(state["blockers"], blk, MAX_BLOCKERS)
        added.append("blocker")
    for fl in files:
        _dedupe_append(state["files"], fl, MAX_ACTIVE_FILES, key_by_colon=True)
        added.append("file")
    for cb in clear_blockers:
        needle = cb.strip().lower()
        before = len(state["blockers"])
        state["blockers"] = [b for b in state["blockers"] if needle not in b.lower()]
        if len(state["blockers"]) < before:
            added.append("cleared-blocker")

    sp, content = save_state(root, state)
    tok = vibe_common.estimate_tokens(content)
    counts = Counter(added)
    summary = ", ".join("{}x {}".format(v, k) for k, v in counts.items()) or "no change"
    sys.stdout.write("Recorded {} in {} (~{} tok)\n".format(summary, vibe_common.rel_posix(sp, root), tok))
    return 0


def _format_usd(amount: float) -> str:
    """Format a USD dollar figure cleanly for both small and large sessions."""
    if amount <= 0.0:
        return "$0.00"
    if amount < 0.01:
        return "${:.4f}".format(amount)
    return "${:.2f}".format(amount)


def cmd_handoff(args: argparse.Namespace) -> int:
    root = _resolve_root(args.path)
    if root is None:
        return 2
    price_in = getattr(args, "price_in", DEFAULT_PRICE_IN)
    if price_in < 0:
        sys.stderr.write("error: --price-in must be >= 0\n")
        return 2
    fp = detect_project_fingerprint(root)
    sp = state_path(root)
    state = parse_state(sp, fp) if sp.is_file() else _empty_state(fp)

    git_line = _git_dirty_summary(root)
    tel = load_telemetry_summary(root)
    if tel["total_calls"] > 0:
        saved_usd = (tel["total_saved"] / 1_000_000.0) * price_in
        meter_line = "{} calls | saved ~{:,} tok (-{:.1f}% vs ~{:,} raw | ~{} @ ${:.2f}/1M)".format(
            tel["total_calls"],
            tel["total_saved"],
            tel["pct"],
            tel["total_raw"],
            _format_usd(saved_usd),
            price_in,
        )
    else:
        meter_line = "0 calls recorded yet"

    dec = list(state.get("decisions") or [])[-5:]
    fls = list(state.get("files") or [])[-6:]
    blk = list(state.get("blockers") or [])[-4:]
    dn = list(state.get("done") or [])[-3:]

    def _build_pack(d_list: List[str], f_list: List[str], b_list: List[str], done_list: List[str]) -> str:
        lines: List[str] = [
            "# HANDOFF PACK: {} ({})".format(state["name"], state["stack"]),
            "- Goal: {}".format(state["goal"]),
            "- Phase: {} | Next: {}".format(state["phase"], state["next"]),
            "- Git: {}".format(git_line),
            "- Meter: {}".format(meter_line),
        ]
        if d_list:
            lines.append("- Decisions: " + " ; ".join(d_list))
        if f_list:
            lines.append("- Active Files: " + " ; ".join(f_list))
        if done_list:
            lines.append("- Recent Done: " + " ; ".join(done_list))
        if b_list:
            lines.append("- Blockers: " + " ; ".join(b_list))
        return "\n".join(lines)

    pack = _build_pack(dec, fls, blk, dn)
    while vibe_common.estimate_tokens(pack) > HANDOFF_TOKEN_LIMIT:
        if dn:
            dn.pop(0)
        elif len(fls) > 2:
            fls.pop(0)
        elif len(dec) > 2:
            dec.pop(0)
        elif len(blk) > 1:
            blk.pop(0)
        else:
            max_chars = int(HANDOFF_TOKEN_LIMIT * 3.7)
            pack = pack[:max_chars - 16].rstrip() + "\n[...trimmed]"
            break
        pack = _build_pack(dec, fls, blk, dn)

    tok = vibe_common.estimate_tokens(pack)
    sys.stdout.write(pack + "\n")
    sys.stdout.write("[handoff: ~{} tok]\n".format(tok))
    return 0


def cmd_meter(args: argparse.Namespace) -> int:
    root = _resolve_root(args.path)
    if root is None:
        return 2
    price_in = getattr(args, "price_in", DEFAULT_PRICE_IN)
    price_out = getattr(args, "price_out", DEFAULT_PRICE_OUT)
    if price_in < 0 or price_out < 0:
        sys.stderr.write("error: --price-in and --price-out must be >= 0\n")
        return 2
    tpath = root.resolve() / ".vibe" / "telemetry.jsonl"

    if args.reset:
        try:
            if tpath.exists():
                tpath.unlink()
            sys.stdout.write("Reset token telemetry: {}\n".format(vibe_common.rel_posix(tpath, root)))
        except OSError as exc:
            sys.stderr.write("error: failed to reset telemetry: {}\n".format(exc))
            return 1
        return 0

    tel = load_telemetry_summary(root)
    if tel["total_calls"] == 0:
        sys.stdout.write("No telemetry recorded yet in {}\n".format(vibe_common.rel_posix(tpath, root)))
        return 0

    # Order known tools first, then any extra tools alphabetically
    ordered_tools: List[str] = []
    for k in KNOWN_TOOLS_ORDER:
        if k in tel["by_tool"]:
            ordered_tools.append(k)
    for k in sorted(tel["by_tool"].keys()):
        if k not in ordered_tools:
            ordered_tools.append(k)

    lines: List[str] = [
        "# VIBE TOKEN METER: {}".format(root.name or str(root)),
        "{:<13} {:>5} {:>10} {:>10} {:>10} {:>7}".format("Tool", "Calls", "Raw Tok", "Used Tok", "Saved", "Red%"),
        "-" * 60,
    ]
    for tool in ordered_tools:
        b = tel["by_tool"][tool]
        red = (b["saved"] / b["raw"] * 100.0) if b["raw"] > 0 else 0.0
        lines.append("{:<13} {:>5} {:>10,} {:>10,} {:>10,} {:>6.1f}%".format(
            tool, b["calls"], b["raw"], b["out"], b["saved"], red
        ))
    lines.append("-" * 60)
    lines.append("{:<13} {:>5} {:>10,} {:>10,} {:>10,} {:>6.1f}%".format(
        "TOTAL", tel["total_calls"], tel["total_raw"], tel["total_out"], tel["total_saved"], tel["pct"]
    ))
    raw_usd = (tel["total_raw"] / 1_000_000.0) * price_in
    used_usd = (tel["total_out"] / 1_000_000.0) * price_in
    saved_usd = (tel["total_saved"] / 1_000_000.0) * price_in
    lines.append(
        "Est. Input Cost Saved (@ ${:.2f}/1M): {}  (raw {} -> used {})".format(
            price_in, _format_usd(saved_usd), _format_usd(raw_usd), _format_usd(used_usd)
        )
    )
    if tel["total_raw"] > 0:
        eff_rate = (tel["total_out"] / float(tel["total_raw"])) * price_in
        lines.append(
            "Effective Input Rate: {}/1M raw-equiv  (ref out: ${:.2f}/1M)".format(
                _format_usd(eff_rate), price_out
            )
        )
    lines.append(
        "Note: 'raw' = reading every scanned file in full (an upper bound). "
        "Real savings vs. a careful grep + few-file read are much lower."
    )
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_state.py",
        description="Zero-bloat working memory (.vibe/STATE.md), session handoff, and token savings meter.",
    )
    sub = p.add_subparsers(dest="subcommand", metavar="<command>")

    # init
    p_init = sub.add_parser("init", help="Initialize .vibe/STATE.md with project fingerprint.")
    p_init.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_init.add_argument("--goal", type=str, default=None, help="Initial session goal.")
    p_init.set_defaults(func=cmd_init)

    # show
    p_show = sub.add_parser("show", help="Print .vibe/STATE.md concisely (<350 tokens).")
    p_show.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_show.set_defaults(func=cmd_show)

    # set
    p_set = sub.add_parser("set", help="Update goal, phase, and/or next step in .vibe/STATE.md.")
    p_set.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_set.add_argument("--goal", type=str, default=None, help="Set current goal.")
    p_set.add_argument("--phase", type=str, default=None, help="Set current phase (e.g. design, impl, verify).")
    p_set.add_argument("--next", type=str, default=None, help="Set concrete next step.")
    p_set.set_defaults(func=cmd_set)

    # note
    p_note = sub.add_parser("note", help="Append deduplicated decision/done/blocker/file notes.")
    p_note.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_note.add_argument("--decision", action="append", help="Architecture or workflow decision (repeatable).")
    p_note.add_argument("--done", action="append", help="Completed milestone (repeatable; auto-pruned at 8).")
    p_note.add_argument("--blocker", action="append", help="Active blocker or open issue (repeatable).")
    p_note.add_argument("--file", action="append", help="Active file as 'path:role' (repeatable).")
    p_note.add_argument("--clear-blocker", action="append", help="Remove blockers matching substring (repeatable).")
    p_note.set_defaults(func=cmd_note)

    # handoff
    p_ho = sub.add_parser("handoff", help="Generate ultra-dense (<400 tokens) Resume Pack.")
    p_ho.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_ho.add_argument(
        "--price-in",
        type=float,
        default=DEFAULT_PRICE_IN,
        help="Input token price in USD per 1M tokens for savings estimate (default: 3.00).",
    )
    p_ho.set_defaults(func=cmd_handoff)

    # meter
    p_mt = sub.add_parser("meter", help="Show cumulative token-savings scorecard from telemetry.jsonl.")
    p_mt.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_mt.add_argument("--reset", action="store_true", help="Clear .vibe/telemetry.jsonl.")
    p_mt.add_argument(
        "--price-in",
        type=float,
        default=DEFAULT_PRICE_IN,
        help="Input token price in USD per 1M tokens (default: 3.00).",
    )
    p_mt.add_argument(
        "--price-out",
        type=float,
        default=DEFAULT_PRICE_OUT,
        help="Optional display reference output token price in USD per 1M tokens (default: 15.00).",
    )
    p_mt.set_defaults(func=cmd_meter)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help(sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
