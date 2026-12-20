#!/usr/bin/env python3
"""vibe_search.py — Token-Budgeted Smart Code Search & Reference Finder.

Replaces raw grep/Select-String dumps with deduplicated, file-grouped,
definition-prioritized, context-collapsed, token-budgeted code search.

Zero third-party dependencies. Python 3.8+ compatible.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402


# Polyglot symbol definition heuristic regexes
_DEF_LINE_RE = re.compile(
    r"^\s*(?:"
    r"(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:async\s+)?"
    r"(?:def|class|function|interface|type|enum|struct|trait|impl|fn|func|fun|protocol|record|mixin|extension|mod)\b"
    r"|(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:const\s+)?(?:fn|struct|enum|trait|type|mod|static|const)\b"
    r"|(?:export\s+)?(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*(?::[^=]+)?="
    r"|local\s+function\b"
    r"|(?:public|private|protected|internal|static|final|override|virtual|abstract|suspend|inline)\s+"
    r"(?:[\w<>\[\]?.,*&\s]+\s+)?[A-Za-z_]\w*\s*\("
    r"|[A-Z][A-Z0-9_]{2,}\s*(?::[^=]+)?="
    r")"
)

_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|specs?|fixtures?|mocks?)/|"
    r"(?:^|/)(?:test_[^/]+|[^/]+_(?:test|spec)\.[^/]+|[^/]+\.(?:test|spec)\.[^/]+)$",
    re.IGNORECASE,
)


def is_definition_line(line: str) -> bool:
    """Return True if a line looks like a symbol declaration/definition."""
    return bool(_DEF_LINE_RE.match(line))


def _clip_line(line: str, match_span: Optional[Tuple[int, int]] = None, max_len: int = 180) -> str:
    if len(line) <= max_len:
        return line
    if match_span is None:
        return line[: max_len - 3] + "..."
    start, end = match_span
    half = (max_len - 10) // 2
    lo = max(0, start - half)
    hi = min(len(line), max(end + half, lo + max_len - 6))
    prefix = "..." if lo > 0 else ""
    suffix = "..." if hi < len(line) else ""
    return prefix + line[lo:hi] + suffix


def _compile_pattern(query: str, is_regex: bool, case_sensitive: bool) -> Pattern[str]:
    flags = 0 if case_sensitive else re.IGNORECASE
    pattern_str = query if is_regex else re.escape(query)
    return re.compile(pattern_str, flags)


def _merge_hunks(
    total_lines: int,
    match_line_nos: List[int],
    context: int,
) -> List[Tuple[int, int]]:
    """Expand 1-indexed match lines by context and merge overlapping/adjacent intervals."""
    if not match_line_nos:
        return []
    intervals: List[Tuple[int, int]] = []
    for ln in sorted(match_line_nos):
        lo = max(1, ln - context)
        hi = min(total_lines, ln + context)
        if intervals and lo <= intervals[-1][1] + 1:
            intervals[-1] = (intervals[-1][0], max(intervals[-1][1], hi))
        else:
            intervals.append((lo, hi))
    return intervals


def _render_file_block(
    rel: str,
    lines: List[str],
    chosen_matches: List[Dict[str, Any]],
    total_in_file: int,
    def_count: int,
    context: int,
) -> str:
    match_map: Dict[int, Dict[str, Any]] = {m["ln"]: m for m in chosen_matches}
    hunks = _merge_hunks(len(lines), list(match_map.keys()), context)
    max_ln = hunks[-1][1] if hunks else 1
    width = max(4, len(str(max_ln)))

    tag = " [{} def{}]".format(def_count, "s" if def_count != 1 else "") if def_count > 0 else ""
    out: List[str] = ["{} ({} hit{}){}".format(rel, total_in_file, "s" if total_in_file != 1 else "", tag)]

    for h_idx, (lo, hi) in enumerate(hunks):
        if h_idx > 0:
            out.append(" " * width + " ---")
        for ln in range(lo, hi + 1):
            raw_line = lines[ln - 1]
            info = match_map.get(ln)
            if info is not None:
                clipped = _clip_line(raw_line, info["span"])
                marker = ">"
                suffix = "  # [def]" if info["is_def"] and not raw_line.rstrip().endswith("# [def]") else ""
                out.append("{:>{w}d}{} {}{}".format(ln, marker, clipped, suffix, w=width))
            else:
                clipped = _clip_line(raw_line)
                out.append("{:>{w}d}| {}".format(ln, clipped, w=width))

    hidden = total_in_file - len(chosen_matches)
    if hidden > 0:
        out.append("  (+{} more in file)".format(hidden))
    return "\n".join(out)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_search.py",
        description="Token-budgeted smart code search & reference finder.",
    )
    p.add_argument("query", help="Search string (literal by default; use --regex for regex)")
    p.add_argument("path", nargs="?", default=".", help="Directory or file to search (default: .)")
    p.add_argument("--regex", action="store_true", help="Treat query as a regular expression")
    p.add_argument("--case-sensitive", action="store_true", help="Case-sensitive match (default: insensitive)")
    p.add_argument("--ext", default="", help="Comma-separated extensions filter, e.g. py,ts")
    p.add_argument("--defs", action="store_true", help="Filter to symbol definition lines only")
    p.add_argument("--context", type=int, default=1, help="Context lines around each match (default: 1)")
    p.add_argument("--max-matches", type=int, default=40, help="Maximum total displayed matches (default: 40)")
    p.add_argument("--max-per-file", type=int, default=6, help="Maximum displayed matches per file (default: 6)")
    p.add_argument("--budget", type=int, default=1200, help="Target output token budget (default: 1200)")
    p.add_argument("--no-telemetry", action="store_true", help="Skip persisting token-savings telemetry")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if not args.query:
        print("Error: query cannot be empty.", file=sys.stderr)
        return 2

    try:
        pattern = _compile_pattern(args.query, args.regex, args.case_sensitive)
    except re.error as exc:
        print("Error: invalid regex {!r}: {}".format(args.query, exc), file=sys.stderr)
        return 2

    target = Path(args.path).resolve()
    if not target.exists():
        print("Error: path does not exist: {}".format(args.path), file=sys.stderr)
        return 2

    include_exts: Optional[Set[str]] = None
    if args.ext.strip():
        include_exts = {e.strip().lstrip(".") for e in args.ext.split(",") if e.strip()}

    if target.is_file():
        scan_root = target.parent
        files = [target]
    else:
        scan_root = target
        files = vc.iter_source_files(scan_root, include_exts=include_exts)

    cand_root = vc.find_repo_root(scan_root)
    try:
        is_home = cand_root == Path.home().resolve()
    except Exception:
        is_home = False
    if cand_root != scan_root and not (cand_root / ".git").exists():
        if target.is_dir() or is_home or not (cand_root / ".vibe").exists():
            search_root = scan_root
        else:
            search_root = cand_root
    else:
        search_root = cand_root

    context = max(0, args.context)
    max_matches = max(1, args.max_matches)
    max_per_file = max(1, args.max_per_file)
    budget_chars = int(max(150, args.budget) * 3.7)

    file_results: List[Dict[str, Any]] = []
    total_all_hits = 0
    total_usage_hits_skipped = 0
    raw_grep_chars = 0
    matched_files_total_chars = 0

    for fpath in files:
        text = vc.read_text_safe(fpath)
        if text is None:
            continue
        # Fast pre-check for literal insensitive/sensitive queries before splitting lines
        if not args.regex:
            if args.case_sensitive:
                if args.query not in text:
                    continue
            else:
                if args.query.lower() not in text.lower():
                    continue

        lines = text.splitlines()
        rel = vc.rel_posix(fpath, scan_root)
        hits: List[Dict[str, Any]] = []
        raw_hits_in_file = 0

        for idx, line in enumerate(lines):
            m = pattern.search(line)
            if not m:
                continue
            raw_hits_in_file += 1
            # Naive grep line + context cost
            raw_grep_chars += len(rel) + len(line) + 8
            is_def = is_definition_line(line)
            if args.defs and not is_def:
                total_usage_hits_skipped += 1
                continue
            hits.append({
                "ln": idx + 1,
                "span": (m.start(), m.end()),
                "is_def": is_def,
            })

        if raw_hits_in_file > 0:
            matched_files_total_chars += len(text)

        if not hits:
            continue

        total_all_hits += len(hits)
        def_count = sum(1 for h in hits if h["is_def"])
        is_test = bool(_TEST_FILE_RE.search(rel))
        # Prioritize files with definitions, non-test files, and shallower paths
        rank = (
            0 if def_count > 0 else 1,
            1 if is_test else 0,
            rel.count("/"),
            -def_count,
            rel,
        )
        file_results.append({
            "rel": rel,
            "lines": lines,
            "hits": hits,
            "def_count": def_count,
            "rank": rank,
        })

    file_results.sort(key=lambda r: r["rank"])

    mode_tag = " [defs-only]" if args.defs else ""
    header = "# SEARCH: {!r}{} ({} hit{} across {} file{})".format(
        args.query,
        mode_tag,
        total_all_hits,
        "s" if total_all_hits != 1 else "",
        len(file_results),
        "s" if len(file_results) != 1 else "",
    )

    if not file_results:
        lines_out = [header]
        if args.defs and total_usage_hits_skipped > 0:
            lines_out.append(
                "(0 definitions matched; {} usage{} skipped — omit --defs to inspect)".format(
                    total_usage_hits_skipped, "s" if total_usage_hits_skipped != 1 else ""
                )
            )
        else:
            lines_out.append("(no matches)")
        out_text = "\n".join(lines_out)
        raw_chars = max(raw_grep_chars, matched_files_total_chars)
        stats = vc.record_telemetry(
            "vibe_search",
            raw_chars,
            len(out_text),
            root=search_root,
            detail=args.query,
            persist=not args.no_telemetry,
        )
        print(out_text)
        print(vc.format_savings_footer(stats))
        return 0

    blocks: List[str] = [header]
    used_chars = len(header)
    shown_matches = 0
    shown_files = 0
    budget_hit = False
    match_cap_hit = False

    for fr in file_results:
        remaining_global = max_matches - shown_matches
        if remaining_global <= 0:
            match_cap_hit = True
            break

        hits = fr["hits"]
        # Pick definitions first, then earliest lines, up to min(max_per_file, remaining_global)
        take_n = min(max_per_file, remaining_global)
        if len(hits) > take_n:
            defs = [h for h in hits if h["is_def"]]
            non_defs = [h for h in hits if not h["is_def"]]
            chosen = (defs + non_defs)[:take_n]
            chosen.sort(key=lambda h: h["ln"])
        else:
            chosen = hits

        block = _render_file_block(
            fr["rel"],
            fr["lines"],
            chosen,
            len(hits),
            fr["def_count"],
            context,
        )
        block_cost = len(block) + 2
        if shown_files > 0 and used_chars + block_cost > budget_chars:
            budget_hit = True
            break

        blocks.append(block)
        used_chars += block_cost
        shown_matches += len(chosen)
        shown_files += 1

    if budget_hit or match_cap_hit or shown_files < len(file_results):
        reason = "budget cap" if budget_hit else "match cap"
        blocks.append(
            "... [{} reached: shown {}/{} matches across {}/{} files]".format(
                reason, shown_matches, total_all_hits, shown_files, len(file_results)
            )
        )

    out_text = "\n\n".join(blocks)
    raw_chars = max(raw_grep_chars, matched_files_total_chars)
    stats = vc.record_telemetry(
        "vibe_search",
        raw_chars,
        len(out_text),
        root=search_root,
        detail=args.query,
        persist=not args.no_telemetry,
    )
    print(out_text)
    print(vc.format_savings_footer(stats, extra="{}/{} hits".format(shown_matches, total_all_hits)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
