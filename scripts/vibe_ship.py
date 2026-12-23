#!/usr/bin/env python3
"""Vibe Overdrive v4 Zero-Waste — 1-Shot Pre-Flight Ship Gate.

Collapses end-of-task verification (`vibe_verify`), semantic diff + blast radius + secret audit
(`vibe_diff`), circular import check (`vibe_graph`), CWE security & silent-bug audit (`vibe_audit`),
unchanged-repo short-circuit cache, and token/dollar savings meter (`vibe_state`) into a single
high-signal command and turn.

Strictly Python 3.8+ standard library only, zero third-party dependencies.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import vibe_common  # noqa: E402

try:
    import vibe_verify  # noqa: E402
except ImportError:
    vibe_verify = None  # type: ignore

try:
    import vibe_diff  # noqa: E402
except ImportError:
    vibe_diff = None  # type: ignore

try:
    import vibe_graph  # noqa: E402
except ImportError:
    vibe_graph = None  # type: ignore

try:
    import vibe_audit  # noqa: E402
except ImportError:
    vibe_audit = None  # type: ignore

try:
    import vibe_state  # noqa: E402
except ImportError:
    vibe_state = None  # type: ignore


DEFAULT_PRICE_IN = 3.00
DEFAULT_BUDGET = 1200


def _format_usd(amount: float) -> str:
    if vibe_state is not None and hasattr(vibe_state, "_format_usd"):
        return str(vibe_state._format_usd(amount))
    if amount <= 0.0:
        return "$0.00"
    if amount < 0.01:
        return "${:.4f}".format(amount)
    return "${:.2f}".format(amount)


def _resolve_project_root(target_path: Path) -> Tuple[Path, List[Path]]:
    """Resolve target directory/file to project root safely without escaping into unrelated parents."""
    target_files: List[Path] = []
    if target_path.is_file():
        target_files.append(target_path)
        start = target_path.parent
    else:
        start = target_path

    candidate = vibe_common.find_repo_root(start)
    if target_path.is_dir() and candidate != target_path:
        # Only walk upward if the ancestor is a real git repo; avoids stray markers in $HOME.
        if not (candidate / ".git").exists():
            candidate = target_path
    return candidate, target_files


def _dedupe_lines(lines: List[str], max_items: int = 12) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in lines:
        cleaned = raw.strip()
        if not cleaned:
            continue
        norm = " ".join(cleaned.split())
        if norm in seen:
            continue
        seen.add(norm)
        if len(cleaned) > 130:
            cleaned = cleaned[:127] + "..."
        out.append(cleaned)
        if len(out) >= max_items:
            break
    return out


# ---------------------------------------------------------------------------
# Gate 1: Verify (vibe_verify)
# ---------------------------------------------------------------------------

def _run_verify_gate(
    root: Path,
    target_files: List[Path],
    fast: bool,
    budget: int,
) -> Dict[str, Any]:
    if vibe_verify is None:
        return {
            "status": "SKIP",
            "blocked_count": 0,
            "summary_line": "- verify: SKIP (vibe_verify unavailable)",
            "details": [],
            "raw_chars": 0,
        }

    allowed = set(vibe_verify.VALID_CATEGORIES)
    _stacks, specs = vibe_verify.discover_checks(
        root=root,
        allowed_categories=allowed,
        fast=fast,
        explicit_only=False,
        target_files=target_files,
    )
    if not specs:
        return {
            "status": "SKIP",
            "blocked_count": 0,
            "summary_line": "- verify: SKIP (no checks detected)",
            "details": [],
            "raw_chars": 0,
        }

    per_check_budget = max(120, int(budget * 0.45 / max(1, len(specs))))
    results: List[Any] = []
    raw_chars = 0
    for spec in specs:
        res = vibe_verify.run_check(spec, root, per_check_budget=per_check_budget)
        results.append(res)
        raw_chars += max(0, int(res.raw_chars or 0))

    failed = [r for r in results if not r.passed]
    if not failed:
        parts = []
        for r in results:
            label = r.category if r.name == "py-syntax" else r.name
            parts.append("{}: {}".format(label, r.summary))
        return {
            "status": "PASS",
            "blocked_count": 0,
            "summary_line": "- verify: PASS ({})".format(", ".join(parts)),
            "details": [],
            "raw_chars": raw_chars,
        }

    fail_parts = ["{}: {}".format(r.name, r.summary) for r in failed]
    raw_details: List[str] = []
    for r in failed:
        for ln in r.details:
            raw_details.append("[{}] {}".format(r.name, ln))
        if r.log_rel:
            raw_details.append("[{}] log: {}".format(r.name, r.log_rel))
    details = _dedupe_lines(raw_details, max_items=14)
    return {
        "status": "FAIL",
        "blocked_count": len(failed),
        "summary_line": "- verify: FAIL ({}/{} failed | {})".format(
            len(failed), len(results), "; ".join(fail_parts)
        ),
        "details": details,
        "raw_chars": raw_chars,
    }


# ---------------------------------------------------------------------------
# Gate 2: Semantic Diff + Blast Radius + Pre-Ship Audit (vibe_diff)
# ---------------------------------------------------------------------------

def _collect_untracked_or_new_records(
    repo_root: Path,
    rel_paths: List[str],
    seen: Set[str],
) -> Tuple[List[Dict[str, Any]], int]:
    records: List[Dict[str, Any]] = []
    raw_chars = 0
    for upath in rel_paths:
        if upath in seen:
            continue
        if vibe_diff._is_ignored_relpath(upath):
            continue
        full_u = repo_root / upath
        if not full_u.is_file():
            continue
        utext = vibe_common.read_text_safe(full_u, max_bytes=512 * 1024)
        if utext is None:
            continue
        ulines = utext.splitlines()
        raw_chars += len(utext)
        records.append({
            "path": upath,
            "old_path": upath,
            "status": "U",
            "binary": False,
            "added_count": len(ulines),
            "deleted_count": 0,
            "added_lines": [(i + 1, ln) for i, ln in enumerate(ulines)],
            "deleted_lines": [],
            "delete_anchors": [],
            "changed_new_lines": set(range(1, len(ulines) + 1)),
            "changed_old_lines": set(),
            "hunk_snippets": [],
        })
    return records, raw_chars


def _format_diff_gate_findings(
    kept_files: List[Dict[str, Any]],
    blast_hits: List[Dict[str, Any]],
    audit_findings: List[Dict[str, Any]],
    raw_chars: int,
    source_suffix: str = "",
) -> Dict[str, Any]:
    secrets = [f for f in audit_findings if int(f.get("severity", 2)) == 0]
    debugs = [f for f in audit_findings if int(f.get("severity", 2)) == 1]
    markers = [f for f in audit_findings if int(f.get("severity", 2)) >= 2]

    details: List[str] = []
    for f in secrets[:6]:
        details.append("[SECRET] {}:{} ({}) {}".format(f["file"], f["line"], f["category"], f["snippet"]))
    for f in debugs[:4]:
        details.append("[DEBUG] {}:{} ({}) {}".format(f["file"], f["line"], f["category"], f["snippet"]))
    for f in markers[:4]:
        details.append("[MARKER] {}:{} ({}) {}".format(f["file"], f["line"], f["category"], f["snippet"]))
    for hit in blast_hits[:4]:
        ev = hit["event"]
        sym_name = ev.get("qualname") or ev.get("name") or ev.get("symbol", "?")
        ref_locs = ", ".join("{}:{}".format(r[0], r[1]) for r in hit["refs"][:3])
        details.append(
            "[BLAST] {} ({}) -> {} ref(s) in {} file(s): {}".format(
                sym_name,
                ev.get("file", "?"),
                hit.get("total_refs", 0),
                len(hit.get("ref_files", [])),
                ref_locs,
            )
        )

    changed_files = [str(r.get("path", "")) for r in kept_files if r.get("path")]

    if secrets:
        return {
            "status": "FAIL",
            "blocked_count": len(secrets),
            "summary_line": "- diff/audit: FAIL ({} secret(s) leaked | {} debug | {} marker | {} blast{})".format(
                len(secrets), len(debugs), len(markers), len(blast_hits), source_suffix
            ),
            "details": _dedupe_lines(details, max_items=12),
            "raw_chars": raw_chars,
            "changed_files": changed_files,
        }

    if debugs or markers or blast_hits:
        notes: List[str] = []
        if debugs:
            notes.append("{} debug".format(len(debugs)))
        if markers:
            notes.append("{} marker".format(len(markers)))
        if blast_hits:
            notes.append("{} blast".format(len(blast_hits)))
        return {
            "status": "WARN",
            "blocked_count": 0,
            "summary_line": "- diff/audit: WARN ({} file(s) | {}{})".format(
                len(kept_files), ", ".join(notes), source_suffix
            ),
            "details": _dedupe_lines(details, max_items=10),
            "raw_chars": raw_chars,
            "changed_files": changed_files,
        }

    return {
        "status": "CLEAN",
        "blocked_count": 0,
        "summary_line": "- diff/audit: CLEAN ({} file(s), 0 secrets, 0 blast{})".format(
            len(kept_files), source_suffix
        ),
        "details": [],
        "raw_chars": raw_chars,
        "changed_files": changed_files,
    }


def _run_diff_audit_gate(
    target_path: Path,
    staged: bool,
    base_ref: Optional[str],
    root: Optional[Path] = None,
) -> Dict[str, Any]:
    if vibe_diff is None:
        return {
            "status": "SKIP",
            "blocked_count": 0,
            "summary_line": "- diff/audit: SKIP (vibe_diff unavailable)",
            "details": [],
            "raw_chars": 0,
        }

    git_available = shutil.which("git") is not None
    repo_root = vibe_diff._find_git_root(target_path) if git_available else None

    if repo_root is None:
        if staged or base_ref:
            reason = "git unavailable" if not git_available else "not a git repo"
            return {
                "status": "SKIP",
                "blocked_count": 0,
                "summary_line": "- diff/audit: SKIP ({} for --staged/--base)".format(reason),
                "details": [],
                "raw_chars": 0,
            }
        snap_root = (root if root is not None else target_path).resolve()
        if snap_root.is_file():
            snap_root = snap_root.parent
        res = vibe_diff.run_gitfree_diff(
            snap_root,
            scope_path=target_path,
            run_blast=True,
            run_audit=True,
            auto_init_baseline=True,
        )
        if res["baseline_created"]:
            return {
                "status": "CLEAN",
                "blocked_count": 0,
                "summary_line": "- diff/audit: CLEAN (git-free baseline saved: {} file(s))".format(
                    res["baseline_file_count"]
                ),
                "details": [],
                "raw_chars": int(res.get("raw_chars", 0)),
                "changed_files": None,
            }
        kept_snap = res["file_records"]
        if not kept_snap:
            return {
                "status": "CLEAN",
                "blocked_count": 0,
                "summary_line": "- diff/audit: CLEAN (git-free snapshot, 0 changed files)",
                "details": [],
                "raw_chars": int(res.get("raw_chars", 0)),
                "changed_files": [],
            }
        return _format_diff_gate_findings(
            kept_files=kept_snap,
            blast_hits=res["blast_hits"],
            audit_findings=res["audit_findings"],
            raw_chars=int(res["raw_chars"]) + int(res["blast_raw_chars"]),
            source_suffix=" | git-free snapshot",
        )

    scope_args: List[str] = []
    if target_path != repo_root:
        rel_scope = vibe_common.rel_posix(target_path, repo_root)
        if rel_scope and rel_scope != ".":
            scope_args = ["--", rel_scope]

    diff_text = ""
    if base_ref:
        mode = "base"
        mode_label = "{}...HEAD".format(base_ref)
        rc, diff_text, err = vibe_diff._run_git(
            ["diff", "--unified=0", "--no-color", "--no-ext-diff", "{}...HEAD".format(base_ref)] + scope_args,
            cwd=repo_root,
        )
        if rc != 0:
            rc2, diff_text2, err2 = vibe_diff._run_git(
                ["diff", "--unified=0", "--no-color", "--no-ext-diff", base_ref, "HEAD"] + scope_args,
                cwd=repo_root,
            )
            if rc2 != 0:
                return {
                    "status": "WARN",
                    "blocked_count": 0,
                    "summary_line": "- diff/audit: SKIP (invalid --base '{}')".format(base_ref),
                    "details": [(err2 or err).strip()[:120]] if (err2 or err).strip() else [],
                    "raw_chars": 0,
                }
            diff_text = diff_text2
            mode_label = "{}..HEAD".format(base_ref)
    elif staged:
        mode = "staged"
        mode_label = "staged"
        rc, diff_text, _err = vibe_diff._run_git(
            ["diff", "--unified=0", "--no-color", "--no-ext-diff", "--staged"] + scope_args,
            cwd=repo_root,
        )
        if rc != 0:
            diff_text = ""
    else:
        mode = "working"
        mode_label = "working"
        rc, diff_text, _err = vibe_diff._run_git(
            ["diff", "--unified=0", "--no-color", "--no-ext-diff"] + scope_args,
            cwd=repo_root,
        )
        if rc != 0:
            diff_text = ""

    untracked_paths: List[str] = []
    staged_hint_count = 0
    if mode == "working":
        s_rc, status_text, _ = vibe_diff._run_git(
            ["status", "--porcelain", "--untracked-files=all"] + scope_args,
            cwd=repo_root,
        )
        if s_rc == 0:
            untracked_paths, staged_hint_count = vibe_diff.parse_porcelain_status(status_text)

    parsed_files = vibe_diff.parse_unified_diff(diff_text)
    raw_chars = len(diff_text)
    kept_files: List[Dict[str, Any]] = []
    for rec in parsed_files:
        if rec["binary"] or vibe_diff._is_ignored_relpath(rec["path"]):
            continue
        kept_files.append(rec)

    seen_paths = {r["path"] for r in kept_files}
    new_recs, new_chars = _collect_untracked_or_new_records(repo_root, untracked_paths, seen_paths)
    kept_files.extend(new_recs)
    raw_chars += new_chars

    if not kept_files:
        extra = " ({} staged; use --staged)".format(staged_hint_count) if (mode == "working" and staged_hint_count > 0) else ""
        return {
            "status": "CLEAN",
            "blocked_count": 0,
            "summary_line": "- diff/audit: CLEAN ({}, 0 changed files{})".format(mode_label, extra),
            "details": [],
            "raw_chars": raw_chars,
            "changed_files": [],
        }

    all_events: List[Dict[str, Any]] = []
    for rec in kept_files:
        evs, _ = vibe_diff.analyze_file_symbols(repo_root, rec, mode=mode, base_ref=base_ref)
        rec["events"] = evs
        all_events.extend(evs)

    blast_hits, blast_raw_chars = vibe_diff.scan_blast_radius(repo_root, all_events)
    audit_findings = vibe_diff.run_pre_ship_audit(kept_files)
    raw_chars += blast_raw_chars

    return _format_diff_gate_findings(
        kept_files=kept_files,
        blast_hits=blast_hits,
        audit_findings=audit_findings,
        raw_chars=raw_chars,
    )


# ---------------------------------------------------------------------------
# Gate 3: Circular Import Check (vibe_graph)
# ---------------------------------------------------------------------------

def _normalize_cycles(raw_cycles: Any) -> List[List[str]]:
    if raw_cycles is None:
        return []
    if isinstance(raw_cycles, dict) and "cycles" in raw_cycles:
        raw_cycles = raw_cycles["cycles"]
    if not isinstance(raw_cycles, (list, tuple)):
        return []
    normalized: List[List[str]] = []
    for cyc in raw_cycles:
        if not isinstance(cyc, (list, tuple)) or not cyc:
            continue
        chain = [str(node) for node in cyc]
        if len(chain) >= 2 and chain[0] != chain[-1]:
            chain.append(chain[0])
        normalized.append(chain)
    return normalized


def _run_cycles_gate(root: Path) -> Dict[str, Any]:
    if vibe_graph is None or not hasattr(vibe_graph, "find_import_cycles"):
        return {
            "status": "SKIP",
            "blocked_count": 0,
            "summary_line": "- cycles: SKIP (vibe_graph unavailable)",
            "details": [],
            "raw_chars": 0,
        }

    try:
        raw_cycles = vibe_graph.find_import_cycles(root)
    except Exception as exc:
        return {
            "status": "WARN",
            "blocked_count": 0,
            "summary_line": "- cycles: WARN (analysis error: {})".format(str(exc)[:80]),
            "details": [],
            "raw_chars": 0,
        }

    cycles = _normalize_cycles(raw_cycles)
    if not cycles:
        return {
            "status": "PASS",
            "blocked_count": 0,
            "summary_line": "- cycles: PASS (0 import cycles)",
            "details": [],
            "raw_chars": 600,
        }

    details = [" -> ".join(c) for c in cycles[:8]]
    if len(cycles) > 8:
        details.append("... (+{} more cycles)".format(len(cycles) - 8))
    label = "cycle" if len(cycles) == 1 else "cycles"
    return {
        "status": "FAIL",
        "blocked_count": len(cycles),
        "summary_line": "- cycles: FAIL ({} {})".format(len(cycles), label),
        "details": details,
        "raw_chars": 600 + sum(len(d) * 4 for d in details),
    }


# ---------------------------------------------------------------------------
# Gate 4: Zero-Token CWE Security & Silent-Bug Audit (vibe_audit)
# ---------------------------------------------------------------------------

def _run_audit_gate(
    root: Path,
    target_files: List[Path],
    allow_audit_warn: bool,
    source_bytes: int = 0,
) -> Dict[str, Any]:
    if vibe_audit is None:
        return {
            "status": "SKIP",
            "blocked_count": 0,
            "summary_line": "- audit: SKIP (vibe_audit unavailable)",
            "details": [],
            "raw_chars": 0,
        }

    try:
        findings = vibe_audit.audit_repo(
            root=root,
            files=target_files if target_files else None,
            min_severity="medium",
        )
    except Exception as exc:
        return {
            "status": "WARN",
            "blocked_count": 0,
            "summary_line": "- audit: WARN (analysis error: {})".format(str(exc)[:80]),
            "details": [],
            "raw_chars": 0,
        }

    high_findings = [f for f in findings if f.get("severity") == "HIGH"]
    med_findings = [f for f in findings if f.get("severity") == "MEDIUM"]
    raw_chars = max(0, int(source_bytes or 0))

    def _fmt_finding(f: Dict[str, Any]) -> str:
        sev = f.get("severity", "MED")
        sev_short = "MED" if sev == "MEDIUM" else sev
        cwe = f.get("cwe", "BUG")
        rel = f.get("file", "?")
        ln = f.get("line", 0)
        msg = f.get("message", "")
        line_str = "[{}] {} {}:{} - {}".format(sev_short, cwe, rel, ln, msg)
        if len(line_str) > 130:
            line_str = line_str[:127] + "..."
        return line_str

    if not high_findings:
        med_details = [_fmt_finding(f) for f in med_findings[:4]]
        if len(med_findings) > 4:
            med_details.append("... (+{} more MED warnings)".format(len(med_findings) - 4))
        return {
            "status": "PASS",
            "blocked_count": 0,
            "summary_line": "- audit: PASS (0 HIGH, {} MED)".format(len(med_findings)),
            "details": med_details,
            "raw_chars": raw_chars,
        }

    details: List[str] = [_fmt_finding(f) for f in high_findings[:8]]
    if len(high_findings) > 8:
        details.append("... (+{} more HIGH findings)".format(len(high_findings) - 8))
    if len(details) < 10 and med_findings:
        room = 10 - len(details)
        details.extend(_fmt_finding(f) for f in med_findings[:room])

    if allow_audit_warn:
        return {
            "status": "WARN",
            "blocked_count": 0,
            "summary_line": "- audit: WARN ({} HIGH allowed, {} MED)".format(
                len(high_findings), len(med_findings)
            ),
            "details": details,
            "raw_chars": raw_chars,
        }

    return {
        "status": "FAIL",
        "blocked_count": len(high_findings),
        "summary_line": "- audit: BLOCKED ({} HIGH, {} MED)".format(
            len(high_findings), len(med_findings)
        ),
        "details": details,
        "raw_chars": raw_chars,
    }


# ---------------------------------------------------------------------------
# Unchanged-Repo Fingerprint Short-Circuit Cache
# ---------------------------------------------------------------------------

SHIP_CACHE_FILENAME = "ship_cache.json"
SHIP_CACHE_VERSION = 1


def _compute_repo_fingerprint(
    root: Path,
    target_path: Path,
    fast: bool,
    staged: bool,
    base_ref: Optional[str],
    allow_audit_warn: bool,
) -> Tuple[str, int, int]:
    """Compute fast SHA-256 fingerprint over sorted (rel_posix, mtime_ns, size) + mode flags."""
    hasher = hashlib.sha256()
    mode_header = "v{}|target={}|fast={}|staged={}|base={}|allow_audit_warn={}\n".format(
        SHIP_CACHE_VERSION,
        vibe_common.rel_posix(target_path, root),
        int(fast),
        int(staged),
        base_ref or "",
        int(allow_audit_warn),
    )
    hasher.update(mode_header.encode("utf-8", errors="replace"))

    # Include git HEAD & index metadata when present so staging/commits invalidate cache
    git_dir = root / ".git"
    if git_dir.is_dir():
        for git_file in ("HEAD", "index"):
            gp = git_dir / git_file
            try:
                st = gp.stat()
                hasher.update(
                    "git:{}:{}:{}\n".format(git_file, st.st_mtime_ns, st.st_size).encode("utf-8")
                )
            except OSError:
                pass

    source_files = vibe_common.iter_source_files(root)
    entries: List[Tuple[str, int, int]] = []
    total_bytes = 0
    for fpath in source_files:
        try:
            st = fpath.stat()
        except OSError:
            continue
        rel = vibe_common.rel_posix(fpath, root)
        entries.append((rel, int(st.st_mtime_ns), int(st.st_size)))
        total_bytes += int(st.st_size)

    entries.sort(key=lambda item: item[0])
    for rel, mtime_ns, size in entries:
        hasher.update("{}|{}|{}\n".format(rel, mtime_ns, size).encode("utf-8", errors="replace"))

    return hasher.hexdigest(), len(entries), total_bytes


def _load_ship_cache(root: Path) -> Optional[Dict[str, Any]]:
    cache_path = root.resolve() / ".vibe" / SHIP_CACHE_FILENAME
    try:
        if not cache_path.is_file():
            return None
        data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict) and data.get("version") == SHIP_CACHE_VERSION:
            return data
    except (OSError, ValueError, TypeError):
        pass
    return None


def _save_ship_cache(
    root: Path,
    fingerprint: str,
    status: str,
    raw_chars: int,
    files_count: int,
) -> None:
    try:
        vibe_dir = vibe_common.ensure_vibe_dir(root)
        cache_path = vibe_dir / SHIP_CACHE_FILENAME
        payload = {
            "version": SHIP_CACHE_VERSION,
            "fingerprint": fingerprint,
            "status": status,
            "ts": int(time.time()),
            "raw_chars": int(raw_chars),
            "files_count": int(files_count),
        }
        cache_path.write_text(
            json.dumps(payload, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Gate 5: Token & Dollar Savings Meter (vibe_state)
# ---------------------------------------------------------------------------

def _build_meter_line(root: Path, price_in: float) -> str:
    if vibe_state is not None and hasattr(vibe_state, "load_telemetry_summary"):
        tel = vibe_state.load_telemetry_summary(root)
        saved = int(tel.get("total_saved") or 0)
        pct = float(tel.get("pct") or 0.0)
        saved_usd = (saved / 1_000_000.0) * price_in
        pct_str = "-{:.1f}%".format(pct) if pct > 0 else "0.0%"
        return "- meter: {:,} tok saved ({} | ~{} @ ${:.2f}/1M)".format(
            saved, pct_str, _format_usd(saved_usd), price_in
        )
    return "- meter: unavailable (vibe_state missing)"


# ---------------------------------------------------------------------------
# Output Renderer with Strict Token Budget
# ---------------------------------------------------------------------------

def _render_report(
    repo_name: str,
    total_issues: int,
    elapsed: float,
    gates: List[Dict[str, Any]],
    meter_line: str,
    budget: int,
) -> str:
    if total_issues == 0:
        header = "# APEX SHIP GATE: {} [SHIP READY | {:.1f}s]".format(repo_name, elapsed)
    else:
        issue_word = "issue" if total_issues == 1 else "issues"
        header = "# APEX SHIP GATE: {} [BLOCKED: {} {} | {:.1f}s]".format(
            repo_name, total_issues, issue_word, elapsed
        )

    def _assemble(max_details_per_gate: int) -> str:
        lines: List[str] = [header]
        for g in gates:
            lines.append(g["summary_line"])
            dets: List[str] = g.get("details", [])
            if dets and max_details_per_gate > 0:
                shown = dets[:max_details_per_gate]
                for d in shown:
                    lines.append("  " + d)
                rem = len(dets) - len(shown)
                if rem > 0:
                    lines.append("  ... (+{} more)".format(rem))
        lines.append(meter_line)
        return "\n".join(lines)

    for cap in (14, 8, 5, 3, 2, 1, 0):
        candidate = _assemble(cap)
        if vibe_common.estimate_tokens(candidate) <= budget:
            return candidate

    # Hard clip fallback if budget is tiny
    minimal = _assemble(0)
    max_chars = max(120, int(budget * 3.7))
    if len(minimal) > max_chars:
        minimal = minimal[: max_chars - 3] + "..."
    return minimal


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_ship.py",
        description="1-shot Apex pre-flight ship gate (verify + diff/audit + import cycles + token meter).",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Repository root, subdirectory, or file to gate (default: .)",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Fast verify mode (skip slow test suites; syntax/typecheck/lint only)",
    )
    parser.add_argument(
        "--staged",
        action="store_true",
        help="Audit staged git changes instead of working tree",
    )
    parser.add_argument(
        "--base",
        default=None,
        metavar="REF",
        help="Audit git diff from REF...HEAD (e.g. main, origin/main, HEAD~1)",
    )
    parser.add_argument(
        "--price-in",
        type=float,
        default=DEFAULT_PRICE_IN,
        help="Input token price per 1M tokens in USD for meter (default: 3.00)",
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=DEFAULT_BUDGET,
        help="Strict maximum output token budget (default: 1200)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass unchanged-repo short-circuit cache and re-run all gates",
    )
    parser.add_argument(
        "--allow-audit-warn",
        action="store_true",
        help="Do not block ship gate on HIGH CWE audit findings (report as WARN)",
    )
    parser.add_argument(
        "--snapshot",
        action="store_true",
        help="Refresh .vibe/snapshot_baseline.json after a clean SHIP READY",
    )
    parser.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip persisting token-savings telemetry",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vibe_common.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.price_in < 0:
        sys.stderr.write("error: --price-in must be >= 0\n")
        return 2
    if args.budget < 80:
        sys.stderr.write("error: --budget must be >= 80\n")
        return 2

    target_path = Path(args.path).expanduser().resolve()
    if not target_path.exists():
        sys.stderr.write("error: path does not exist: {}\n".format(args.path))
        return 2

    t0 = time.monotonic()
    root, target_files = _resolve_project_root(target_path)
    repo_name = root.name or str(root)

    # 0. Repo Fingerprint Short-Circuit Cache (<root>/.vibe/ship_cache.json)
    fingerprint, files_count, total_source_bytes = _compute_repo_fingerprint(
        root=root,
        target_path=target_path,
        fast=bool(args.fast),
        staged=bool(args.staged),
        base_ref=args.base,
        allow_audit_warn=bool(args.allow_audit_warn),
    )
    if not args.force:
        cached = _load_ship_cache(root)
        if (
            cached is not None
            and cached.get("fingerprint") == fingerprint
            and cached.get("status") == "SHIP READY"
        ):
            elapsed = time.monotonic() - t0
            cached_line = "# APEX SHIP GATE: {} [SHIP READY (cached — 0 files changed) | {:.2f}s]".format(
                repo_name, elapsed
            )
            if args.snapshot and vibe_diff is not None:
                snap_count = vibe_diff.save_snapshot_baseline(root)
                cached_line += "\n- snapshot: refreshed ({} file(s) -> .vibe/snapshot_baseline.json)".format(
                    snap_count
                )
            # Cache hit did no work and avoided no reads: record zero savings
            # (previously each no-op rerun re-claimed the entire repo as "saved").
            vibe_common.record_telemetry(
                tool="vibe_ship",
                raw_chars=len(cached_line),
                out_chars=len(cached_line),
                root=root,
                detail="SHIP READY (cached)",
                persist=not args.no_telemetry,
            )
            sys.stdout.write(cached_line + "\n")
            return 0

    # 1. Verify Gate
    verify_gate = _run_verify_gate(
        root=root,
        target_files=target_files,
        fast=bool(args.fast),
        budget=args.budget,
    )

    # 2. Diff + Blast Radius + Pre-Ship Audit Gate
    diff_gate = _run_diff_audit_gate(
        target_path=target_path,
        staged=bool(args.staged),
        base_ref=args.base,
        root=root,
    )

    # 3. Circular Import Check Gate
    cycles_gate = _run_cycles_gate(root=root)

    # 4. Zero-Token CWE Security & Silent-Bug Audit Gate
    audit_gate = _run_audit_gate(
        root=root,
        target_files=target_files,
        allow_audit_warn=bool(args.allow_audit_warn),
        source_bytes=total_source_bytes,
    )

    gates = [verify_gate, diff_gate, cycles_gate, audit_gate]
    total_issues = sum(int(g.get("blocked_count", 0)) for g in gates)
    elapsed = time.monotonic() - t0

    # Estimate raw baseline chars vs ship-gate output and persist telemetry.
    # Scope the baseline to the actually changed files + verify command output when
    # diff_gate tracked a diff; only fall back to 1x full repo on initial baseline
    # creation or when diff tracking was skipped.
    total_raw_chars = sum(int(g.get("raw_chars", 0)) for g in gates)
    _verify_raw = int(verify_gate.get("raw_chars", 0))
    _changed_files = diff_gate.get("changed_files")
    if isinstance(_changed_files, list):
        _changed_bytes = 0
        for _rel in _changed_files:
            try:
                _p = (root / _rel).resolve()
                if _p.is_file():
                    _changed_bytes += _p.stat().st_size
            except OSError:
                continue
        total_raw_chars = min(total_raw_chars, _changed_bytes + _verify_raw)
    elif total_source_bytes:
        total_raw_chars = min(total_raw_chars, int(total_source_bytes) + _verify_raw)
    placeholder_meter = _build_meter_line(root, args.price_in)
    prelim_report = _render_report(
        repo_name=repo_name,
        total_issues=total_issues,
        elapsed=elapsed,
        gates=gates,
        meter_line=placeholder_meter,
        budget=args.budget,
    )

    if total_raw_chars > 0:
        vibe_common.record_telemetry(
            tool="vibe_ship",
            raw_chars=max(total_raw_chars, len(prelim_report)),
            out_chars=len(prelim_report),
            root=root,
            detail="SHIP READY" if total_issues == 0 else "BLOCKED ({})".format(total_issues),
            persist=not args.no_telemetry,
        )

    # Persist ship cache so unchanged reruns short-circuit in ~0.02s
    _save_ship_cache(
        root=root,
        fingerprint=fingerprint,
        status="SHIP READY" if total_issues == 0 else "BLOCKED",
        raw_chars=max(total_raw_chars, len(prelim_report)),
        files_count=files_count,
    )

    snapshot_note = ""
    if args.snapshot and total_issues == 0 and vibe_diff is not None:
        snap_count = vibe_diff.save_snapshot_baseline(root)
        snapshot_note = "\n- snapshot: refreshed ({} file(s) -> .vibe/snapshot_baseline.json)".format(
            snap_count
        )

    final_meter = _build_meter_line(root, args.price_in)
    report = _render_report(
        repo_name=repo_name,
        total_issues=total_issues,
        elapsed=elapsed,
        gates=gates,
        meter_line=final_meter,
        budget=args.budget,
    )
    sys.stdout.write(report + snapshot_note + "\n")
    return 0 if total_issues == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
