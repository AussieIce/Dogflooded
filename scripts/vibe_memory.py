#!/usr/bin/env python3
"""vibe_memory.py — Persistent Reflexion & Invariant Memory Bank.

Stores learned bug post-mortems (lessons) and permanent codebase invariants in
compact JSONL stores and recalls strictly token-budgeted guidance so the AI
never repeats the same bug or violates a codebase invariant twice.

Storage:
  Project-local: <root>/.vibe/LESSONS.jsonl
  Global:        ~/.gemini/config/vibe-memory/global_lessons.jsonl

Zero third-party dependencies. Python 3.8.12+ compatible.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402

try:
    from vibe_context import expand_semantic_terms, trigram_similarity  # noqa: E402
except Exception:
    def trigram_similarity(a: str, b: str) -> float:
        al = (a or "").lower()
        bl = (b or "").lower()
        if not al or not bl:
            return 0.0
        if al == bl:
            return 1.0
        if len(al) < 5 or len(bl) < 5:
            return 0.0
        ta = {al[i : i + 3] for i in range(len(al) - 2)}
        tb = {bl[i : i + 3] for i in range(len(bl) - 2)}
        if not ta or not tb:
            return 0.0
        overlap = len(ta & tb)
        return (2.0 * overlap) / float(len(ta) + len(tb)) if overlap else 0.0

    def expand_semantic_terms(tokens: List[str]) -> Dict[str, float]:
        return {}


MIN_RELEVANCE_SCORE = 0.75


# ---------------------------------------------------------------------------
# Code-Aware Tokenization & Normalization
# ---------------------------------------------------------------------------

_SEP_RE = re.compile(r"[^A-Za-z0-9]+")
_CAMEL_1_RE = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_2_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_NORM_RE = re.compile(r"[^a-z0-9]+")

STOP_WORDS: Set[str] = {
    "a", "an", "and", "any", "are", "as", "at", "all", "also", "about",
    "be", "been", "being", "both", "but", "by", "can", "could", "did",
    "do", "does", "each", "else", "for", "from", "had", "has", "have",
    "how", "if", "in", "into", "is", "it", "its", "just", "make", "may",
    "might", "more", "most", "must", "need", "no", "nor", "not", "of",
    "on", "only", "onto", "or", "other", "our", "own", "per", "same",
    "shall", "should", "so", "some", "such", "than", "that", "the",
    "their", "then", "there", "these", "they", "this", "those", "to",
    "too", "use", "used", "using", "very", "via", "was", "we", "were",
    "what", "when", "where", "which", "who", "why", "will", "with", "would",
}


def split_code_tokens(text: str) -> List[str]:
    """Split identifiers (camelCase, PascalCase, snake_case, paths) into lowercase tokens."""
    if not text:
        return []
    spaced = _SEP_RE.sub(" ", text)
    spaced = _CAMEL_1_RE.sub(r"\1 \2", spaced)
    spaced = _CAMEL_2_RE.sub(r"\1 \2", spaced)
    raw = [tok.lower() for tok in spaced.split() if len(tok) >= 2]
    filtered = [t for t in raw if t not in STOP_WORDS]
    return filtered if filtered else raw


def _normalize_text(text: str) -> str:
    return _NORM_RE.sub(" ", (text or "").lower()).strip()


def _parse_tags(raw: str) -> List[str]:
    if not raw:
        return []
    seen: Set[str] = set()
    tags: List[str] = []
    for part in raw.split(","):
        t = part.strip().lower()
        if t and t not in seen:
            seen.add(t)
            tags.append(t)
    return tags


def _clip(text: str, max_chars: int) -> str:
    s = " ".join((text or "").split())
    if len(s) <= max_chars:
        return s
    return s[: max(4, max_chars - 3)].rstrip() + "..."


# ---------------------------------------------------------------------------
# Storage Paths & JSONL Persistence
# ---------------------------------------------------------------------------

def resolve_memory_root(path_arg: str = ".") -> Path:
    """Resolve the project root cleanly without accidentally climbing to home dir."""
    target = Path(path_arg).resolve()
    if target.is_file():
        target = target.parent
    if (target / ".vibe").exists():
        return target
    found = vc.find_repo_root(target)
    try:
        home = Path.home().resolve()
        if found == home and target != home:
            return target
    except Exception:
        pass
    return found


def get_project_store_path(root: Path) -> Path:
    return Path(root).resolve() / ".vibe" / "LESSONS.jsonl"


def get_global_store_path() -> Path:
    return Path.home() / ".gemini" / "config" / "vibe-memory" / "global_lessons.jsonl"


def load_entries(store_path: Path) -> List[Dict[str, Any]]:
    """Read valid JSONL lesson/invariant entries from `store_path`."""
    if not store_path.exists():
        return []
    entries: List[Dict[str, Any]] = []
    try:
        raw = store_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("id") and obj.get("rule"):
            entries.append(obj)
    return entries


def save_entries(store_path: Path, entries: List[Dict[str, Any]], is_global: bool = False) -> None:
    """Persist entries cleanly to `store_path`."""
    if is_global:
        store_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        # Ensure <root>/.vibe exists (its .gitignore does NOT ignore LESSONS.jsonl)
        vc.ensure_vibe_dir(store_path.parent.parent)
        store_path.parent.mkdir(parents=True, exist_ok=True)

    lines = [json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in entries]
    content = ("\n".join(lines) + "\n") if lines else ""
    tmp_path = store_path.with_suffix(".jsonl.tmp")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        tmp_path.replace(store_path)
    except OSError:
        # Fallback direct write on Windows if replace races
        store_path.write_text(content, encoding="utf-8")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def _next_id(entries: List[Dict[str, Any]], kind: str) -> str:
    prefix = "I" if kind == "invariant" else "L"
    max_num = 0
    for e in entries:
        eid = str(e.get("id", ""))
        if eid.startswith(prefix) and eid[len(prefix) :].isdigit():
            num = int(eid[len(prefix) :])
            if num > max_num:
                max_num = num
    return "{}{:03d}".format(prefix, max_num + 1)


def _jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return float(inter) / float(union) if union else 0.0


def upsert_entry(
    store_path: Path,
    *,
    kind: str,
    rule: str,
    symptom: str = "",
    cause: str = "",
    tags: Optional[List[str]] = None,
    is_global: bool = False,
) -> Tuple[Dict[str, Any], bool]:
    """Insert or deduplicate-update a lesson/invariant. Returns (entry, was_updated)."""
    entries = load_entries(store_path)
    clean_rule = " ".join(rule.split())
    clean_symptom = " ".join(symptom.split())
    clean_cause = " ".join(cause.split())
    tag_list = list(tags or [])

    norm_rule = _normalize_text(clean_rule)
    norm_sym = _normalize_text(clean_symptom)
    rule_toks = set(split_code_tokens(clean_rule))

    now_ts = int(time.time())
    today = datetime.now().strftime("%Y-%m-%d")

    for existing in entries:
        ex_kind = existing.get("kind", "lesson")
        ex_norm_rule = _normalize_text(existing.get("rule", ""))
        ex_norm_sym = _normalize_text(existing.get("symptom", ""))
        ex_rule_toks = set(split_code_tokens(existing.get("rule", "")))

        is_dup = False
        if ex_kind == kind and ex_norm_rule == norm_rule:
            is_dup = True
        elif (
            kind == "lesson"
            and ex_kind == "lesson"
            and norm_sym
            and ex_norm_sym == norm_sym
            and (_jaccard(rule_toks, ex_rule_toks) >= 0.65 or ex_norm_rule == norm_rule)
        ):
            is_dup = True

        if is_dup:
            merged_tags = list(existing.get("tags", []))
            for t in tag_list:
                if t not in merged_tags:
                    merged_tags.append(t)
            existing["tags"] = merged_tags
            existing["rule"] = clean_rule
            if clean_symptom:
                existing["symptom"] = clean_symptom
            if clean_cause:
                existing["cause"] = clean_cause
            existing["ts"] = now_ts
            existing["updated"] = today
            save_entries(store_path, entries, is_global=is_global)
            return existing, True

    new_entry: Dict[str, Any] = {
        "id": _next_id(entries, kind),
        "kind": kind,
        "ts": now_ts,
        "updated": today,
        "tags": tag_list,
        "symptom": clean_symptom,
        "cause": clean_cause,
        "rule": clean_rule,
    }
    entries.append(new_entry)
    save_entries(store_path, entries, is_global=is_global)
    return new_entry, False


def delete_entry(store_path: Path, entry_id: str, is_global: bool = False) -> Optional[Dict[str, Any]]:
    """Delete an entry by case-insensitive ID. Returns the removed entry or None."""
    entries = load_entries(store_path)
    target = entry_id.strip().upper()
    removed: Optional[Dict[str, Any]] = None
    kept: List[Dict[str, Any]] = []
    for e in entries:
        if str(e.get("id", "")).upper() == target and removed is None:
            removed = e
        else:
            kept.append(e)
    if removed is not None:
        save_entries(store_path, kept, is_global=is_global)
    return removed


# ---------------------------------------------------------------------------
# Scoring, Recall & Ultra-Dense Formatting (Public API)
# ---------------------------------------------------------------------------

def _score_entry(
    entry: Dict[str, Any],
    q_tokens: Set[str],
    q_norm: str,
    scope: str,
    sem_terms: Optional[Dict[str, float]] = None,
) -> float:
    """Compute relevance score combining exact lexical, semantic concept, trigram fuzzy & invariant boost."""
    kind = entry.get("kind", "lesson")
    tags = [str(t).lower() for t in entry.get("tags", [])]
    tag_set = set(tags)
    tag_subtokens: Set[str] = set()
    for t in tags:
        tag_subtokens.update(split_code_tokens(t))

    rule_toks = set(split_code_tokens(entry.get("rule", "")))
    sym_toks = set(split_code_tokens(entry.get("symptom", "")))
    cause_toks = set(split_code_tokens(entry.get("cause", "")))

    match_score = 0.0
    if q_tokens:
        # 1) Exact lexical matches (primary weight)
        exact_tag_hits = len(q_tokens & tag_set)
        sub_tag_hits = len((q_tokens & tag_subtokens) - tag_set)
        match_score += exact_tag_hits * 4.5 + sub_tag_hits * 2.2

        # Rule / symptom / cause overlap
        rule_hits = len(q_tokens & rule_toks)
        sym_hits = len(q_tokens & sym_toks)
        cause_hits = len(q_tokens & cause_toks)
        match_score += rule_hits * 2.4 + sym_hits * 2.0 + cause_hits * 1.2

        # 2) Conceptual semantic synonym recall (strictly secondary weight, capped)
        expanded = sem_terms if sem_terms is not None else expand_semantic_terms(list(q_tokens))
        if expanded:
            sem_score = 0.0
            for st, w in expanded.items():
                if st in tag_set:
                    sem_score += 2.6 * w
                elif st in tag_subtokens:
                    sem_score += 1.5 * w
                if st in rule_toks:
                    sem_score += 1.4 * w
                if st in sym_toks:
                    sem_score += 1.2 * w
                if st in cause_toks:
                    sem_score += 0.8 * w
            if sem_score > 0.0:
                match_score += min(7.5, sem_score)

        # 3) Character trigram fuzzy matching for morphological variants (len >= 5)
        long_q = [qt for qt in q_tokens if len(qt) >= 5]
        if long_q:
            all_tag_vocab = [t for t in (tag_set | tag_subtokens) if len(t) >= 5 and t not in q_tokens]
            all_body_vocab = [
                t for t in (rule_toks | sym_toks | cause_toks)
                if len(t) >= 5 and t not in q_tokens
            ]
            fuzzy_score = 0.0
            for qt in long_q:
                best_tag = 0.0
                for tv in all_tag_vocab:
                    sim = trigram_similarity(qt, tv)
                    if sim > best_tag:
                        best_tag = sim
                if best_tag >= 0.58:
                    fuzzy_score += 2.2 * best_tag

                best_body = 0.0
                for bv in all_body_vocab:
                    sim = trigram_similarity(qt, bv)
                    if sim > best_body:
                        best_body = sim
                if best_body >= 0.58:
                    fuzzy_score += 1.5 * best_body
            if fuzzy_score > 0.0:
                match_score += min(4.0, fuzzy_score)

        # 4) Prefix / substring token affinity for partial technical terms (e.g. "cp1252", "auth")
        if match_score == 0.0:
            haystack = _normalize_text(
                " ".join([
                    " ".join(tags),
                    entry.get("rule", ""),
                    entry.get("symptom", ""),
                    entry.get("cause", ""),
                ])
            )
            for qt in q_tokens:
                if len(qt) >= 4 and qt in haystack:
                    match_score += 1.6

        # 5) Exact normalized phrase hit bonus
        if q_norm and len(q_norm) >= 4:
            if q_norm in _normalize_text(entry.get("rule", "")):
                match_score += 2.5
            elif q_norm in _normalize_text(entry.get("symptom", "")):
                match_score += 2.0

        # Strict zero-noise gate: unrelated queries return 0 matches for BOTH lessons & invariants
        if match_score < MIN_RELEVANCE_SCORE:
            return 0.0

        if kind != "invariant":
            return match_score + (0.6 if scope == "local" else 0.0)
        return match_score + (6.5 if scope == "local" else 4.5)

    # Empty query: surface local permanent invariants only
    if kind == "invariant" and scope == "local":
        return 1.8
    return 0.0


def _format_single_bullet(item: Dict[str, Any], compact: bool = False) -> str:
    """Format one recalled lesson/invariant into a crisp single bullet line."""
    kind = item.get("kind", "lesson")
    eid = str(item.get("id", ""))
    scope = item.get("scope", "local")
    rule = _clip(item.get("rule", ""), 140 if not compact else 95)
    symptom = _clip(item.get("symptom", ""), 70 if not compact else 42)
    tags = item.get("tags", [])
    tag_str = " [{}]".format(",".join(tags[:3])) if (tags and not compact) else ""

    if kind == "invariant":
        label = "INV/global" if scope == "global" else "INV"
        return "- [{}] {}{}".format(label, rule, tag_str)

    id_label = "{}/global".format(eid) if scope == "global" else eid
    if symptom:
        return "- [{}] {} -> {}".format(id_label, symptom, rule)
    return "- [{}] {}{}".format(id_label, rule, tag_str)


def format_recalled_lessons(items: List[Dict[str, Any]], budget: int = 150) -> str:
    """Format recalled items into ultra-dense bullets strictly within `budget` tokens."""
    if not items or budget <= 0:
        return ""
    lines: List[str] = []
    used = 0
    for item in items:
        bullet = _format_single_bullet(item, compact=False)
        btok = vc.estimate_tokens(bullet) + 1
        if used + btok > budget:
            bullet = _format_single_bullet(item, compact=True)
            btok = vc.estimate_tokens(bullet) + 1
        if used + btok > budget:
            if not lines:
                # Guarantee at least the top item fits cleanly within budget
                max_chars = max(24, int(budget * 3.4))
                lines.append(_clip(bullet, max_chars))
            break
        lines.append(bullet)
        used += btok
    return "\n".join(lines)


def recall_lessons(
    query: str,
    root: Path,
    limit: int = 3,
    budget: int = 150,
    include_global: bool = True,
) -> List[Dict[str, Any]]:
    """Public API: recall top matching lessons & invariants within `limit` and `budget` tokens."""
    if limit <= 0 or budget <= 0:
        return []
    root_path = resolve_memory_root(str(root))
    q_tokens = set(split_code_tokens(query))
    q_norm = _normalize_text(query)
    sem_terms = expand_semantic_terms(list(q_tokens)) if q_tokens else {}

    candidates: List[Tuple[float, int, Dict[str, Any]]] = []
    seen_rules: Set[str] = set()

    local_entries = load_entries(get_project_store_path(root_path))
    for e in local_entries:
        score = _score_entry(e, q_tokens, q_norm, scope="local", sem_terms=sem_terms)
        if score > 0.0:
            item = dict(e)
            item["scope"] = "local"
            item["score"] = round(score, 2)
            nr = _normalize_text(item.get("rule", ""))
            seen_rules.add(nr)
            candidates.append((score, int(e.get("ts", 0)), item))

    if include_global:
        global_entries = load_entries(get_global_store_path())
        for e in global_entries:
            nr = _normalize_text(e.get("rule", ""))
            if nr in seen_rules:
                continue
            score = _score_entry(e, q_tokens, q_norm, scope="global", sem_terms=sem_terms)
            if score > 0.0:
                item = dict(e)
                item["scope"] = "global"
                item["score"] = round(score, 2)
                seen_rules.add(nr)
                candidates.append((score, int(e.get("ts", 0)), item))

    if not candidates:
        return []

    # Sort by score descending, then invariants before lessons on ties, then recency
    candidates.sort(
        key=lambda t: (
            -t[0],
            0 if t[2].get("kind") == "invariant" else 1,
            -t[1],
        )
    )

    selected: List[Dict[str, Any]] = []
    used_tok = 0
    for _score, _ts, item in candidates:
        if len(selected) >= limit:
            break
        bullet = _format_single_bullet(item, compact=False)
        btok = vc.estimate_tokens(bullet) + 1
        if used_tok + btok > budget:
            bullet = _format_single_bullet(item, compact=True)
            btok = vc.estimate_tokens(bullet) + 1
        if used_tok + btok > budget:
            if not selected:
                selected.append(item)
            break
        selected.append(item)
        used_tok += btok

    return selected


# ---------------------------------------------------------------------------
# CLI Subcommand Handlers
# ---------------------------------------------------------------------------

def _cmd_learn(args: argparse.Namespace) -> int:
    if not args.rule.strip():
        print("Error: --rule must not be empty.", file=sys.stderr)
        return 2
    is_global = bool(args.is_global)
    if is_global:
        store = get_global_store_path()
    else:
        root = resolve_memory_root(args.path)
        store = get_project_store_path(root)

    entry, updated = upsert_entry(
        store,
        kind="lesson",
        rule=args.rule,
        symptom=args.symptom,
        cause=args.cause,
        tags=_parse_tags(args.tags),
        is_global=is_global,
    )
    action = "Updated existing lesson" if updated else "Saved lesson"
    scope = "global" if is_global else str(store)
    tag_s = " [{}]".format(",".join(entry["tags"])) if entry.get("tags") else ""
    print("{} [{}]{} ({})".format(action, entry["id"], tag_s, scope))
    print("  {} -> {}".format(_clip(entry["symptom"], 80), _clip(entry["rule"], 140)))
    return 0


def _cmd_invariant(args: argparse.Namespace) -> int:
    if not args.rule.strip():
        print("Error: --rule must not be empty.", file=sys.stderr)
        return 2
    is_global = bool(args.is_global)
    if is_global:
        store = get_global_store_path()
    else:
        root = resolve_memory_root(args.path)
        store = get_project_store_path(root)

    entry, updated = upsert_entry(
        store,
        kind="invariant",
        rule=args.rule,
        tags=_parse_tags(args.tags),
        is_global=is_global,
    )
    action = "Updated existing invariant" if updated else "Saved invariant"
    scope = "global" if is_global else str(store)
    tag_s = " [{}]".format(",".join(entry["tags"])) if entry.get("tags") else ""
    print("{} [{}]{} ({})".format(action, entry["id"], tag_s, scope))
    print("  [INV] {}".format(_clip(entry["rule"], 140)))
    return 0


def _cmd_recall(args: argparse.Namespace) -> int:
    root = resolve_memory_root(args.path)
    items = recall_lessons(
        query=args.query,
        root=root,
        limit=max(1, args.limit),
        budget=max(24, args.budget),
        include_global=bool(args.include_global),
    )
    if not items:
        return 0
    formatted = format_recalled_lessons(items, budget=max(24, args.budget))
    if formatted:
        print(formatted)
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    is_global = bool(args.is_global)
    if is_global:
        store = get_global_store_path()
        label = "global"
    else:
        root = resolve_memory_root(args.path)
        store = get_project_store_path(root)
        label = root.name

    entries = load_entries(store)
    if not entries:
        print("# MEMORY ({}): 0 entries".format(label))
        return 0

    invs = [e for e in entries if e.get("kind") == "invariant"]
    lessons = [e for e in entries if e.get("kind") != "invariant"]
    print("# MEMORY ({}): {} invariant(s), {} lesson(s)".format(label, len(invs), len(lessons)))
    for e in invs:
        tags = ",".join(e.get("tags", []))
        tag_s = " [{}]".format(tags) if tags else ""
        print("  {:<5} INV  {}{}".format(e["id"], _clip(e["rule"], 110), tag_s))
    for e in lessons:
        tags = ",".join(e.get("tags", []))
        tag_s = " [{}]".format(tags) if tags else ""
        sym = _clip(e.get("symptom", ""), 48)
        rule = _clip(e.get("rule", ""), 80)
        if sym:
            print("  {:<5} LES  {} -> {}{}".format(e["id"], sym, rule, tag_s))
        else:
            print("  {:<5} LES  {}{}".format(e["id"], rule, tag_s))
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    is_global = bool(args.is_global)
    if is_global:
        store = get_global_store_path()
    else:
        root = resolve_memory_root(args.path)
        store = get_project_store_path(root)

    removed = delete_entry(store, args.id, is_global=is_global)
    if removed is None:
        print("Error: entry ID not found: {}".format(args.id), file=sys.stderr)
        return 1
    print("Deleted [{}] ({}): {}".format(
        removed["id"], removed.get("kind", "lesson"), _clip(removed.get("rule", ""), 100)
    ))
    return 0


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_memory.py",
        description="Persistent Reflexion & Invariant Memory Bank for Vibe Overdrive.",
    )
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND")

    p_learn = sub.add_parser("learn", help="Record a bug/reflexion lesson (deduplicated)")
    p_learn.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_learn.add_argument("--symptom", required=True, help="Observable error or failure symptom")
    p_learn.add_argument("--cause", required=True, help="Root cause of the issue")
    p_learn.add_argument("--rule", required=True, help="Actionable prevention rule to follow")
    p_learn.add_argument("--tags", default="", help="Comma-separated tags (e.g. 'auth,windows')")
    p_learn.add_argument(
        "--global", dest="is_global", action="store_true",
        help="Store in ~/.gemini/config/vibe-memory/global_lessons.jsonl",
    )

    p_inv = sub.add_parser("invariant", help="Record a permanent codebase invariant")
    p_inv.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_inv.add_argument("--rule", required=True, help="Permanent codebase invariant rule")
    p_inv.add_argument("--tags", default="", help="Comma-separated tags (e.g. 'runtime,security')")
    p_inv.add_argument(
        "--global", dest="is_global", action="store_true",
        help="Store in ~/.gemini/config/vibe-memory/global_lessons.jsonl",
    )

    p_rec = sub.add_parser("recall", help="Recall matching lessons & invariants within a token budget")
    p_rec.add_argument("query", help="Task query or keywords")
    p_rec.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_rec.add_argument("--limit", type=int, default=4, help="Max recalled items (default: 4)")
    p_rec.add_argument("--budget", type=int, default=180, help="Max output token budget (default: 180)")
    p_rec.add_argument(
        "--include-global", action="store_true",
        help="Also include matching entries from global_lessons.jsonl",
    )

    p_list = sub.add_parser("list", help="List stored lessons and invariants")
    p_list.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_list.add_argument(
        "--global", dest="is_global", action="store_true",
        help="List global memory bank entries",
    )

    p_del = sub.add_parser("delete", help="Delete an entry by ID (e.g. L001 or I001)")
    p_del.add_argument("id", help="Entry ID to delete")
    p_del.add_argument("path", nargs="?", default=".", help="Project path (default: .)")
    p_del.add_argument(
        "--global", dest="is_global", action="store_true",
        help="Delete from global memory bank",
    )

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if not args.cmd:
        parser.print_help()
        return 2

    if not getattr(args, "is_global", False):
        p = Path(args.path)
        if not p.exists():
            print("Error: path does not exist: {}".format(args.path), file=sys.stderr)
            return 2

    if args.cmd == "learn":
        return _cmd_learn(args)
    if args.cmd == "invariant":
        return _cmd_invariant(args)
    if args.cmd == "recall":
        return _cmd_recall(args)
    if args.cmd == "list":
        return _cmd_list(args)
    if args.cmd == "delete":
        return _cmd_delete(args)

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
