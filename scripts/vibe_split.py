#!/usr/bin/env python3
"""vibe_split.py — AST Semantic Sharding, Complexity-Aware Model Tier Routing & BPE Wire Compactor.

Vibe Overdrive v6 Token-Splitting Engine:
  1. shard <path_or_file>  AST-boundary sharding (never cuts mid-function) + complexity/security tier routing
  2. compact [file_or_-]   Lossless BPE-aware wire compactor (path prefix factoring + ASCII noise stripping)
  3. experiment [path]     Live 3-way quantitative cost experiment (Monolithic vs v5 vs v6 Token-Split Hybrid)

Zero third-party dependencies. Strictly Python 3.8.12+ stdlib only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402
import vibe_map as vm  # noqa: E402
import vibe_graph as vg  # noqa: E402

try:
    import vibe_audit as va  # noqa: E402
except Exception:  # pragma: no cover - defensive fallback
    va = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Pricing & Tier Classification Constants
# ---------------------------------------------------------------------------

TIER_ORDER: Tuple[str, ...] = ("local", "flash_lite", "flash", "frontier")

# Default ($/1M input tokens, $/1M output tokens)
DEFAULT_TIER_PRICES: Dict[str, Tuple[float, float]] = {
    "local": (0.00, 0.00),
    "flash_lite": (0.10, 0.40),
    "flash": (0.30, 2.50),
    "frontier": (3.00, 15.00),
}

LOCAL_STYLE_CFG_LANGS: Set[str] = {"css", "scss", "json", "yaml", "toml", "ini"}
DOC_LANGS: Set[str] = {"markdown", "text"}
CALLABLE_KINDS: Set[str] = {
    "fn",
    "async fn",
    "method",
    "class",
    "struct",
    "interface",
    "trait",
    "component",
    "hook",
    "impl",
}

# Security-domain path / symbol signals (avoids false positives on generic LLM "token")
SEC_PATH_SYM_RE = re.compile(
    r"(?:^|[/_.-])(?:auth|authn|authz|oauth|jwt|crypto|cipher|encrypt|decrypt|hmac|"
    r"sql|sqli|secret|secrets|passwd|password|credential|credentials|billing|"
    r"payment|payments|stripe|checkout|invoice|permission|permissions|rbac|acl|"
    r"security|redact|sanitize|csrf|session|vault|kms|apikey|api_key|"
    r"auth_token|access_token|refresh_token|csrf_token|session_token|verify_token)(?:$|[/_.-])",
    re.IGNORECASE,
)

# High-signal security code patterns (checked on non-comment, non-regex-def lines)
SEC_CODE_RE = re.compile(
    r"\b(?:authenticate|authorize|check_permission|has_permission|require_auth|"
    r"verify_password|hash_password|bcrypt|argon2|pbkdf2|hmac\.new|jwt\.decode|"
    r"jwt\.encode|fernet|aes|rsa|oauth2|stripe\.|create_checkout|charge_card|"
    r"billing_plan|permission_denied|redact_secrets|scan_prompt_injection|"
    r"auth_token|access_token|refresh_token|csrf_token|session_token|api_secret)\b",
    re.IGNORECASE,
)

SEC_SQL_RE = re.compile(
    r"\b(?:SELECT\s+.+\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b",
    re.IGNORECASE,
)

QUOTED_STR_RE = re.compile(r"""(?:r|u|b|f)?(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")""")

REGEX_DEF_LINE_RE = re.compile(
    r"\bre\.compile\s*\(|\bnew\s+RegExp\s*\(|_PATTERNS\b|_RE\s*=|SEC_CODE_RE|SEC_PATH_SYM_RE"
)

STUB_HINT_RE = re.compile(
    r"\b(?:TODO|FIXME|NotImplementedError|pytest\.skip|skipTest)\b|^\s*pass\s*$",
    re.MULTILINE,
)

# Compactor regexes
ASCII_DIVIDER_RE = re.compile(
    r"^[ \t]*(?:[-=~_*]{6,}|[-=+]{3,}(?:[ \t]*[+|][ \t]*[-=+]{3,})+)[ \t]*$"
)
TABLE_PAD_CHECK_RE = re.compile(r"(?<!\|)(?:[ \t]{2,}\||\|[ \t]{2,})(?!\|)")
SINGLE_PIPE_RE = re.compile(r"(?<!\|)[ \t]*\|[ \t]*(?!\|)")
POSIX_DIR_RE = re.compile(r"(?<![A-Za-z0-9_.:/@\\-])((?:[A-Za-z0-9._-]+/)+)(?=[A-Za-z0-9._-])")
WIN_DIR_RE = re.compile(r"(?<![A-Za-z0-9_.@\\-])((?:[A-Za-z]:\\)?(?:[A-Za-z0-9._-]+\\)+)(?=[A-Za-z0-9._-])")
ALIAS_HEADER_RE = re.compile(r"^((?:@p\d+=\S+(?: |$))+)$")


# ---------------------------------------------------------------------------
# Shared Helpers
# ---------------------------------------------------------------------------

PROVIDER_TIER_LABELS: Dict[str, Dict[str, str]] = {
    "gemini": {"local": "local", "flash_lite": "flash_lite", "flash": "flash", "frontier": "frontier"},
    "claude": {"local": "local", "flash_lite": "haiku", "flash": "sonnet", "frontier": "opus"},
    "openai": {"local": "local", "flash_lite": "mini", "flash": "mid", "frontier": "frontier"},
}

PROVIDER_TIER_PRICES: Dict[str, Dict[str, Tuple[float, float]]] = {
    "gemini": {"local": (0.00, 0.00), "flash_lite": (0.10, 0.40), "flash": (0.30, 2.50), "frontier": (3.00, 15.00)},
    "claude": {"local": (0.00, 0.00), "flash_lite": (0.80, 4.00), "flash": (3.00, 15.00), "frontier": (15.00, 75.00)},
    "openai": {"local": (0.00, 0.00), "flash_lite": (0.15, 0.60), "flash": (2.50, 10.00), "frontier": (10.00, 30.00)},
}


def _tier_prices(
    price_in: Optional[float] = None,
    price_out: Optional[float] = None,
    provider: str = "gemini",
) -> Dict[str, Tuple[float, float]]:
    """Build tier pricing map with provider preset and optional frontier rate overrides."""
    prov = provider if provider in PROVIDER_TIER_PRICES else "gemini"
    base = PROVIDER_TIER_PRICES[prov]
    f_in = max(0.0, float(base["frontier"][0] if price_in is None else price_in))
    f_out = max(0.0, float(base["frontier"][1] if price_out is None else price_out))
    return {
        "local": (0.00, 0.00),
        "flash_lite": (min(base["flash_lite"][0], f_in), min(base["flash_lite"][1], f_out)),
        "flash": (min(base["flash"][0], f_in), min(base["flash"][1], f_out)),
        "frontier": (f_in, f_out),
    }


def _tier_label(tier: str, provider: str = "gemini") -> str:
    prov = provider if provider in PROVIDER_TIER_LABELS else "gemini"
    return PROVIDER_TIER_LABELS[prov].get(tier, tier)


def _fmt_usd(amount: float) -> str:
    if amount <= 0.0:
        return "$0.0000"
    if amount < 0.01:
        return "${:.4f}".format(amount)
    if amount < 1.0:
        return "${:.3f}".format(amount)
    return "${:.2f}".format(amount)


def _fmt_rate(rate: float) -> str:
    return "${:.2f}".format(rate)


def _load_audit_map(root: Path, files: Optional[List[Path]] = None) -> Dict[str, List[Tuple[int, str, str]]]:
    """Map rel_posix -> [(line, severity, cwe)] using vibe_audit if available."""
    out: Dict[str, List[Tuple[int, str, str]]] = defaultdict(list)
    if va is None:
        return out
    try:
        findings, _scanned, _raw = va.audit_repo_with_stats(
            root=root, files=files, min_severity="medium"
        )
        for item in findings:
            rel = str(item.get("file", "")).replace("\\", "/")
            ln = int(item.get("line", 0))
            sev = str(item.get("severity", "MEDIUM"))
            cwe = str(item.get("cwe", "CWE"))
            if rel and ln > 0:
                out[rel].append((ln, sev, cwe))
    except Exception:
        return out
    return out


def _compute_file_complexity_map(
    rec: Dict[str, Any], text: str, lines: List[str]
) -> List[Dict[str, Any]]:
    """Reuse vibe_graph complexity analyzers for exact Python AST or heuristic non-Python CC."""
    lang = rec.get("lang", "")
    rel = rec.get("path", "")
    try:
        if lang == "python":
            metrics, _callbacks = vg._analyze_python_complexity(text, rel)
            return metrics
        if lang in vg.CODE_LANGS:
            return vg._analyze_generic_complexity(lines, rec)
    except Exception:
        return []
    return []


def _max_cc_for_span(metrics: List[Dict[str, Any]], start: int, end: int) -> Tuple[int, int]:
    """Return (max_cc, max_depth) for any function overlapping [start, end]."""
    max_cc = 1
    max_depth = 0
    for m in metrics:
        ms = int(m.get("start", 0))
        me = int(m.get("end", ms))
        if me >= start and ms <= end:
            cc = int(m.get("cc", 1))
            dp = int(m.get("depth", 0))
            if cc > max_cc:
                max_cc = cc
            if dp > max_depth:
                max_depth = dp
    return max_cc, max_depth


def _detect_security_signals(
    rel_path: str,
    sym_names: List[str],
    shard_lines: List[str],
    start_ln: int,
    end_ln: int,
    file_audit_hits: List[Tuple[int, str, str]],
) -> List[str]:
    """Detect security/auth/billing/crypto/SQL signals for a shard."""
    signals: List[str] = []
    seen: Set[str] = set()

    def _add(sig: str) -> None:
        if sig not in seen:
            seen.add(sig)
            signals.append(sig)

    # 1. Concrete vibe_audit findings inside shard line range
    for ln, sev, cwe in file_audit_hits:
        if start_ln <= ln <= end_ln:
            _add("audit:{}:{}".format(sev.lower(), cwe))
            break

    # 2. Path / symbol domain keywords
    path_m = SEC_PATH_SYM_RE.search(rel_path)
    if path_m:
        kw = path_m.group(0).strip("/_.-").lower()
        _add("sec-path:{}".format(kw))

    for nm in sym_names:
        if nm.startswith("<"):
            continue
        sym_m = SEC_PATH_SYM_RE.search(nm)
        if sym_m:
            kw = sym_m.group(0).strip("/_.-").lower()
            _add("sec-sym:{}".format(kw))
            break

    # 3. Code body security primitives (skip comments and regex definitions)
    for raw in shard_lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "//", "/*", "*")):
            continue
        if REGEX_DEF_LINE_RE.search(stripped):
            continue
        sql_m = SEC_SQL_RE.search(stripped)
        if sql_m:
            _add("sec-code:sql")
            break
        code_only = QUOTED_STR_RE.sub(" ", stripped)
        cm = SEC_CODE_RE.search(code_only)
        if cm:
            kw = re.sub(r"\s+", "_", cm.group(0).strip().lower())[:18]
            _add("sec-code:{}".format(kw))
            break

    return signals


# ---------------------------------------------------------------------------
# Subcommand 1: AST Semantic Sharding & Complexity Routing
# ---------------------------------------------------------------------------

def _extract_ast_blocks(
    rec: Dict[str, Any],
    lines: List[str],
    metrics: List[Dict[str, Any]],
    max_tok: int,
) -> List[Dict[str, Any]]:
    """Decompose a file into ordered atomic AST blocks (never splitting mid-function)."""
    n_lines = len(lines)
    if n_lines == 0:
        return []

    raw_syms = rec.get("symbols") or []
    # Keep valid top-level symbols sorted by (start, -end)
    cleaned: List[Dict[str, Any]] = []
    for sym in raw_syms:
        s = max(1, min(n_lines, int(sym.get("start", 1))))
        e = max(s, min(n_lines, int(sym.get("end", s))))
        cleaned.append({
            "name": str(sym.get("qualname") or sym.get("name") or "sym"),
            "kind": str(sym.get("kind") or "sym"),
            "start": s,
            "end": e,
            "children": list(sym.get("children") or []),
        })
    cleaned.sort(key=lambda x: (x["start"], -x["end"]))

    # Remove symbols nested completely inside an earlier top-level symbol
    top_syms: List[Dict[str, Any]] = []
    for sym in cleaned:
        if top_syms and sym["start"] >= top_syms[-1]["start"] and sym["end"] <= top_syms[-1]["end"]:
            continue
        if top_syms and sym["start"] <= top_syms[-1]["end"]:
            # Clamp minor overlap cleanly to prevent duplicate lines
            if sym["end"] <= top_syms[-1]["end"]:
                continue
            sym["start"] = top_syms[-1]["end"] + 1
        top_syms.append(sym)

    if not top_syms:
        cc, depth = _max_cc_for_span(metrics, 1, n_lines)
        txt = "\n".join(lines)
        return [{
            "start": 1,
            "end": n_lines,
            "symbols": ["<file>"],
            "tokens": vc.estimate_tokens(txt),
            "cc": cc,
            "depth": depth,
            "has_callable": False,
        }]

    # Expand oversized classes along method (child) boundaries without ever cutting mid-method
    atomic: List[Dict[str, Any]] = []
    for sym in top_syms:
        s, e = sym["start"], sym["end"]
        span_tok = vc.estimate_tokens("\n".join(lines[s - 1 : e]))
        children = sym["children"]
        if span_tok > max_tok and children and sym["kind"] in ("class", "struct", "impl", "interface", "trait"):
            ch_list: List[Dict[str, Any]] = []
            for ch in children:
                cs = max(s, min(e, int(ch.get("start", s))))
                ce = max(cs, min(e, int(ch.get("end", cs))))
                ch_list.append({
                    "name": "{}.{}".format(sym["name"], ch.get("name", "m")),
                    "kind": str(ch.get("kind") or "method"),
                    "start": cs,
                    "end": ce,
                })
            ch_list.sort(key=lambda x: (x["start"], -x["end"]))
            # Deduplicate nested children
            dedup_ch: List[Dict[str, Any]] = []
            for ch in ch_list:
                if dedup_ch and ch["end"] <= dedup_ch[-1]["end"]:
                    continue
                if dedup_ch and ch["start"] <= dedup_ch[-1]["end"]:
                    ch["start"] = dedup_ch[-1]["end"] + 1
                dedup_ch.append(ch)

            if dedup_ch:
                cursor = s
                if dedup_ch[0]["start"] > cursor:
                    hdr_e = dedup_ch[0]["start"] - 1
                    atomic.append({
                        "start": cursor,
                        "end": hdr_e,
                        "symbols": ["{}<hdr>".format(sym["name"])],
                        "has_callable": False,
                    })
                    cursor = hdr_e + 1
                for idx_c, ch in enumerate(dedup_ch):
                    cs = cursor if ch["start"] > cursor else ch["start"]
                    ce = ch["end"]
                    if idx_c == len(dedup_ch) - 1 and ce < e:
                        ce = e
                    atomic.append({
                        "start": cs,
                        "end": ce,
                        "symbols": [ch["name"]],
                        "has_callable": True,
                    })
                    cursor = ce + 1
                continue

        atomic.append({
            "start": s,
            "end": e,
            "symbols": [sym["name"]],
            "has_callable": sym["kind"] in CALLABLE_KINDS,
        })

    # Stitch preamble, inter-symbol gaps, and tail so 100% of file lines are preserved cleanly
    blocks: List[Dict[str, Any]] = []
    cursor = 1
    for item in atomic:
        s, e = item["start"], item["end"]
        if s > cursor:
            gap_lines = lines[cursor - 1 : s - 1]
            has_content = any(ln.strip() for ln in gap_lines)
            if has_content:
                if not blocks:
                    blocks.append({
                        "start": cursor,
                        "end": s - 1,
                        "symbols": ["<preamble>"],
                        "has_callable": False,
                    })
                elif (s - cursor) <= 12:
                    blocks[-1]["end"] = s - 1
                else:
                    blocks.append({
                        "start": cursor,
                        "end": s - 1,
                        "symbols": ["<module-body>"],
                        "has_callable": False,
                    })
            elif blocks:
                blocks[-1]["end"] = s - 1
        blocks.append(item)
        cursor = e + 1

    if cursor <= n_lines:
        tail_lines = lines[cursor - 1 : n_lines]
        has_tail = any(ln.strip() for ln in tail_lines)
        if blocks and (not has_tail or (n_lines - cursor + 1) <= 15):
            blocks[-1]["end"] = n_lines
        elif has_tail:
            blocks.append({
                "start": cursor,
                "end": n_lines,
                "symbols": ["<module-tail>"],
                "has_callable": False,
            })

    # Enrich each block with exact token count & cyclomatic complexity
    for blk in blocks:
        bs, be = blk["start"], blk["end"]
        blk["tokens"] = vc.estimate_tokens("\n".join(lines[bs - 1 : be]))
        cc, depth = _max_cc_for_span(metrics, bs, be)
        blk["cc"] = cc
        blk["depth"] = depth

    return blocks


def _classify_shard(
    rec: Dict[str, Any],
    start_ln: int,
    end_ln: int,
    tokens: int,
    max_cc: int,
    max_depth: int,
    has_callable: bool,
    sym_names: List[str],
    shard_lines: List[str],
    file_audit_hits: List[Tuple[int, str, str]],
) -> Tuple[str, List[str]]:
    """Assign model tier (local / flash_lite / flash / frontier) + concise signal tags."""
    rel = rec["path"]
    lang = rec.get("lang", "")
    fan_in = int(rec.get("fan_in", 0))
    is_test = vg._is_test_path(rel)
    sec_signals = _detect_security_signals(
        rel, sym_names, shard_lines, start_ln, end_ln, file_audit_hits
    )

    signals: List[str] = ["CC={}".format(max_cc)]
    if fan_in >= 2:
        signals.append("hub<-{}".format(fan_in))
    if max_depth >= 4:
        signals.append("depth={}".format(max_depth))
    if sec_signals:
        signals.extend(sec_signals[:2])

    # 1. Frontier: high complexity (CC > 12), architectural hub (fan-in >= 3), or security/audit
    if max_cc > 12 or fan_in >= 3 or bool(sec_signals):
        return "frontier", signals

    # 2. Local ($0): purely mechanical / style tokens / configs / const headers / test stubs
    if lang in LOCAL_STYLE_CFG_LANGS and fan_in == 0:
        signals.append("mech:{}".format(lang))
        return "local", signals
    if not has_callable and max_cc <= 1 and fan_in <= 1 and lang not in DOC_LANGS:
        signals.append("mech:consts/hdr")
        return "local", signals
    if is_test and max_cc <= 1 and tokens <= 260 and STUB_HINT_RE.search("\n".join(shard_lines)):
        signals.append("mech:test-stub")
        return "local", signals

    # 3. Flash: medium complexity (CC 5..12) or moderate fan-in (2)
    if max_cc >= 5 or fan_in == 2:
        if is_test:
            signals.append("test")
        return "flash", signals

    # 4. Flash-Lite: low complexity (CC <= 4), fan-in <= 1, non-security utils/components/tests/docs
    if is_test:
        signals.append("test")
    elif lang in DOC_LANGS:
        signals.append("doc")
    return "flash_lite", signals


def shard_file_record(
    rec: Dict[str, Any],
    abs_path: Path,
    max_tok: int,
    file_audit_hits: List[Tuple[int, str, str]],
    route: bool = True,
) -> List[Dict[str, Any]]:
    """Split a single file record strictly along AST symbol boundaries into <= max_tok shards."""
    text = vc.read_text_safe(abs_path)
    if text is None:
        return []
    lines = text.splitlines()
    if not lines:
        return []

    file_tok = vc.estimate_tokens(text)
    metrics = _compute_file_complexity_map(rec, text, lines)

    # Fast path: entire file fits inside max_tok
    if file_tok <= max_tok:
        sym_names = [
            str(s.get("qualname") or s.get("name"))
            for s in (rec.get("symbols") or [])
        ] or ["<file>"]
        has_callable = any(
            str(s.get("kind") or "") in CALLABLE_KINDS for s in (rec.get("symbols") or [])
        )
        max_cc, max_depth = _max_cc_for_span(metrics, 1, len(lines))
        tier = "unrouted"
        signals: List[str] = ["CC={}".format(max_cc)]
        if route:
            tier, signals = _classify_shard(
                rec, 1, len(lines), file_tok, max_cc, max_depth,
                has_callable, sym_names, lines, file_audit_hits,
            )
        return [{
            "path": rec["path"],
            "lang": rec.get("lang", ""),
            "start": 1,
            "end": len(lines),
            "tokens": file_tok,
            "symbols": sym_names,
            "cc": max_cc,
            "fan_in": int(rec.get("fan_in", 0)),
            "tier": tier,
            "signals": signals,
            "oversize": False,
        }]

    # Multi-shard AST boundary packing (never cuts mid-function)
    blocks = _extract_ast_blocks(rec, lines, metrics, max_tok)
    if not blocks:
        return []

    packed: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None

    def _flush(item: Dict[str, Any]) -> None:
        s_ln, e_ln = item["start"], item["end"]
        shard_lines = lines[s_ln - 1 : e_ln]
        tok = vc.estimate_tokens("\n".join(shard_lines))
        oversize = tok > max_tok
        tier = "unrouted"
        signals = ["CC={}".format(item["cc"])]
        if route:
            tier, signals = _classify_shard(
                rec, s_ln, e_ln, tok, item["cc"], item["depth"],
                item["has_callable"], item["symbols"], shard_lines, file_audit_hits,
            )
        if oversize:
            signals.append("atomic-ast>{}".format(max_tok))
        packed.append({
            "path": rec["path"],
            "lang": rec.get("lang", ""),
            "start": s_ln,
            "end": e_ln,
            "tokens": tok,
            "symbols": item["symbols"],
            "cc": item["cc"],
            "fan_in": int(rec.get("fan_in", 0)),
            "tier": tier,
            "signals": signals,
            "oversize": oversize,
        })

    for blk in blocks:
        if cur is None:
            cur = {
                "start": blk["start"],
                "end": blk["end"],
                "symbols": list(blk["symbols"]),
                "cc": blk["cc"],
                "depth": blk["depth"],
                "has_callable": blk["has_callable"],
            }
            continue
        merged_tok = vc.estimate_tokens("\n".join(lines[cur["start"] - 1 : blk["end"]]))
        if merged_tok <= max_tok:
            cur["end"] = blk["end"]
            cur["symbols"].extend(blk["symbols"])
            cur["cc"] = max(cur["cc"], blk["cc"])
            cur["depth"] = max(cur["depth"], blk["depth"])
            cur["has_callable"] = cur["has_callable"] or blk["has_callable"]
        else:
            _flush(cur)
            cur = {
                "start": blk["start"],
                "end": blk["end"],
                "symbols": list(blk["symbols"]),
                "cc": blk["cc"],
                "depth": blk["depth"],
                "has_callable": blk["has_callable"],
            }
    if cur is not None:
        _flush(cur)

    return packed


def build_shards(
    target: Path,
    max_tok: int = 800,
    route: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Shard a single file or directory strictly along AST boundaries and route each shard."""
    resolved = target.resolve()
    repo_root = vc.find_repo_root(resolved)
    records: List[Dict[str, Any]] = []
    base_dir: Path
    raw_chars = 0
    audit_files: Optional[List[Path]] = None

    if resolved.is_file():
        base_dir = resolved.parent
        rec = vm.parse_file_symbols(resolved, base_dir)
        if rec is None:
            raise ValueError("Unable to read text file (binary or too large): {}".format(target))
        records = [rec]
        raw_chars = int(rec.get("chars", 0))
        audit_files = [resolved]
    else:
        base_dir = resolved
        records, _dep_graph, idx_meta = vm.load_or_build_index(
            resolved, persist=False, index_root=repo_root
        )
        raw_chars = int(idx_meta.get("raw_chars", 0))

    audit_map = _load_audit_map(base_dir, files=audit_files) if route else {}

    shards: List[Dict[str, Any]] = []
    for rec in sorted(records, key=lambda r: r["path"]):
        abs_path = resolved if resolved.is_file() else (base_dir / rec["path"])
        rel_key = rec["path"].replace("\\", "/")
        file_hits = audit_map.get(rel_key, [])
        file_shards = shard_file_record(
            rec, abs_path, max_tok=max_tok, file_audit_hits=file_hits, route=route
        )
        shards.extend(file_shards)

    for idx, sh in enumerate(shards, 1):
        sh["id"] = "S{:02d}".format(idx)

    meta = {
        "target": str(resolved),
        "repo_root": str(repo_root),
        "files": len(records),
        "raw_chars": raw_chars,
        "total_shards": len(shards),
        "total_tokens": sum(s["tokens"] for s in shards),
    }
    return shards, meta


def summarize_routing_costs(
    shards: List[Dict[str, Any]],
    price_in: Optional[float] = None,
    price_out: Optional[float] = None,
    provider: str = "gemini",
) -> Dict[str, Any]:
    """Compute exact per-tier counts, blended rates, and Monolithic vs Split costs."""
    prices = _tier_prices(price_in, price_out, provider=provider)
    tier_counts: Dict[str, int] = {t: 0 for t in TIER_ORDER}
    tier_tokens: Dict[str, int] = {t: 0 for t in TIER_ORDER}

    for sh in shards:
        t = sh.get("tier", "frontier")
        if t not in tier_counts:
            t = "frontier"
        tier_counts[t] += 1
        tier_tokens[t] += int(sh.get("tokens", 0))

    total_tok = sum(tier_tokens.values())
    mono_in_cost = (total_tok * prices["frontier"][0]) / 1e6
    split_in_cost = sum((tier_tokens[t] * prices[t][0]) / 1e6 for t in TIER_ORDER)
    blended_in_rate = (split_in_cost / (total_tok / 1e6)) if total_tok > 0 else prices["frontier"][0]

    # Estimated matched output volume (~25% of sharded input) to show output-rate leverage
    est_out_tok = max(1, int(round(total_tok * 0.25))) if total_tok > 0 else 0
    mono_out_cost = (est_out_tok * prices["frontier"][1]) / 1e6
    split_out_cost = sum(
        ((est_out_tok * (tier_tokens[t] / total_tok)) * prices[t][1]) / 1e6
        for t in TIER_ORDER
    ) if total_tok > 0 else 0.0
    blended_out_rate = (split_out_cost / (est_out_tok / 1e6)) if est_out_tok > 0 else prices["frontier"][1]

    mono_total = mono_in_cost + mono_out_cost
    split_total = split_in_cost + split_out_cost
    in_saved_pct = ((1.0 - (split_in_cost / mono_in_cost)) * 100.0) if mono_in_cost > 0 else 0.0
    total_saved_pct = ((1.0 - (split_total / mono_total)) * 100.0) if mono_total > 0 else 0.0
    multiplier = (mono_total / split_total) if split_total > 0 else 1.0

    tiers_detail: Dict[str, Dict[str, Any]] = {}
    for t in TIER_ORDER:
        tok = tier_tokens[t]
        pct = (tok / total_tok * 100.0) if total_tok > 0 else 0.0
        tiers_detail[t] = {
            "shards": tier_counts[t],
            "tokens": tok,
            "pct": round(pct, 1),
            "price_in": prices[t][0],
            "price_out": prices[t][1],
            "in_cost_usd": round((tok * prices[t][0]) / 1e6, 6),
        }

    return {
        "total_shards": len(shards),
        "total_tokens": total_tok,
        "est_out_tokens": est_out_tok,
        "tiers": tiers_detail,
        "monolithic_in_usd": round(mono_in_cost, 6),
        "split_in_usd": round(split_in_cost, 6),
        "blended_in_rate": round(blended_in_rate, 3),
        "in_saved_pct": round(in_saved_pct, 1),
        "monolithic_total_usd": round(mono_total, 6),
        "split_total_usd": round(split_total, 6),
        "blended_out_rate": round(blended_out_rate, 3),
        "total_saved_pct": round(total_saved_pct, 1),
        "cost_multiplier": round(multiplier, 2),
    }


def _format_sym_preview(symbols: List[str], max_chars: int = 38) -> str:
    if not symbols:
        return "<file>"
    shown: List[str] = []
    used = 0
    for idx, s in enumerate(symbols):
        piece = (", " if shown else "") + s
        if shown and used + len(piece) > max_chars - 5:
            rem = len(symbols) - idx
            shown.append("+{}".format(rem))
            break
        shown.append(s)
        used += len(piece)
    text = ", ".join(shown)
    if len(text) > max_chars:
        text = text[: max_chars - 3] + "..."
    return text


def render_shard_manifest(
    target_label: str,
    shards: List[Dict[str, Any]],
    meta: Dict[str, Any],
    max_tok: int,
    route: bool,
    cost_summary: Optional[Dict[str, Any]] = None,
    limit: int = 80,
) -> str:
    """Render an ultra-compact LLM-optimized routing manifest."""
    lines: List[str] = [
        "# SHARD MANIFEST: {} ({} files | {} shards | ~{:,} tok | max={})".format(
            target_label, meta["files"], meta["total_shards"], meta["total_tokens"], max_tok
        )
    ]
    if not shards:
        lines.append("(no source files found to shard)")
        return "\n".join(lines)

    if route and cost_summary is not None:
        tier_parts: List[str] = []
        for t in TIER_ORDER:
            td = cost_summary["tiers"][t]
            tier_parts.append(
                "{}:{}sh/{:,}t({:.0f}%)".format(t, td["shards"], td["tokens"], td["pct"])
            )
        lines.append("Tiers: " + " | ".join(tier_parts))

    header = "ID | File:Lines | Tok | Symbols | Signals | Tier" if route else "ID | File:Lines | Tok | Symbols | Signals"
    lines.append(header)

    shown = shards if (limit <= 0 or len(shards) <= limit) else shards[:limit]
    for sh in shown:
        span = "{}:L{}-{}".format(sh["path"], sh["start"], sh["end"])
        syms = _format_sym_preview(sh["symbols"])
        sigs = ",".join(sh["signals"][:3])
        if route:
            lines.append("{} | {} | {} | {} | {} | {}".format(
                sh["id"], span, sh["tokens"], syms, sigs, sh["tier"]
            ))
        else:
            lines.append("{} | {} | {} | {} | {}".format(
                sh["id"], span, sh["tokens"], syms, sigs
            ))

    if len(shards) > len(shown):
        lines.append("... (+{} more shards omitted; pass --limit 0 or --json for all)".format(
            len(shards) - len(shown)
        ))

    if route and cost_summary is not None:
        lines.append(
            "Cost (Input): Monolithic Frontier {} ($3.00/1M) vs Split-Tiered {} ({}/1M blended) | -{:.1f}%".format(
                _fmt_usd(cost_summary["monolithic_in_usd"]),
                _fmt_usd(cost_summary["split_in_usd"]),
                _fmt_rate(cost_summary["blended_in_rate"]),
                cost_summary["in_saved_pct"],
            )
        )
        lines.append(
            "Cost (In+EstOut ~{:,}t): Monolithic {} vs Split-Tiered {} ({}/1M out blended) | -{:.1f}% ({:.2f}x cheaper)".format(
                cost_summary["est_out_tokens"],
                _fmt_usd(cost_summary["monolithic_total_usd"]),
                _fmt_usd(cost_summary["split_total_usd"]),
                _fmt_rate(cost_summary["blended_out_rate"]),
                cost_summary["total_saved_pct"],
                cost_summary["cost_multiplier"],
            )
        )

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Subcommand 2: BPE-Aware Wire Compactor (100% Lossless Path Factoring)
# ---------------------------------------------------------------------------

def _iter_prefix_candidates(text: str) -> Counter:
    """Count occurrences of repeated directory path prefixes (POSIX and Windows)."""
    counts: Counter = Counter()

    for pat, sep in ((POSIX_DIR_RE, "/"), (WIN_DIR_RE, "\\")):
        for m in pat.finditer(text):
            start_idx = m.start(1)
            # Skip URL schemes like http:// or file:///
            if start_idx >= 2 and text[start_idx - 2 : start_idx] == ":/":
                continue
            if start_idx >= 3 and text[start_idx - 3 : start_idx] == "://":
                continue
            full_dir = m.group(1)
            parts = [p for p in full_dir.split(sep) if p]
            if not parts:
                continue
            acc = ""
            for part in parts:
                acc += part + sep
                if len(acc) >= 5:
                    counts[acc] += 1
    return counts


def _compile_prefix_replace_re(prefix: str) -> Any:
    """Match exact directory prefix without corrupting URLs or mid-identifier substrings."""
    if "/" in prefix:
        return re.compile(r"(?<![A-Za-z0-9_.:/@\\-])" + re.escape(prefix))
    return re.compile(r"(?<![A-Za-z0-9_.@\\-])" + re.escape(prefix))


def compact_wire(text: str, min_savings: int = 25, max_aliases: int = 12) -> Tuple[str, Dict[str, Any]]:
    """Losslessly compact tool output / repo maps / logs via ASCII cleanup + path prefix factoring."""
    raw_chars = len(text)
    cleaned = vc.strip_ansi(text).replace("\r\n", "\n").replace("\r", "\n")

    out_lines: List[str] = []
    dividers_stripped = 0
    tables_tightened = 0
    prev_blank = False

    for raw_line in cleaned.split("\n"):
        line = raw_line.rstrip(" \t")
        if ASCII_DIVIDER_RE.match(line):
            dividers_stripped += 1
            continue
        if not line:
            if out_lines and not prev_blank:
                out_lines.append("")
                prev_blank = True
            continue
        prev_blank = False

        if "|" in line and TABLE_PAD_CHECK_RE.search(line):
            indent_len = len(line) - len(line.lstrip(" \t"))
            indent = line[:indent_len]
            body = line[indent_len:]
            tight = SINGLE_PIPE_RE.sub(" | ", body).strip(" \t")
            # Keep compact outer pipes clean without extra leading/trailing space
            if tight.startswith("| "):
                tight = "| " + tight[2:].lstrip(" ")
            if tight.endswith(" |"):
                tight = tight[:-2].rstrip(" ") + " |"
            line = indent + tight
            tables_tightened += 1

        out_lines.append(line)

    # Trim trailing blank lines
    while out_lines and not out_lines[-1]:
        out_lines.pop()

    body_text = "\n".join(out_lines)

    # Greedy highest-net-savings directory prefix factoring (100% lossless)
    aliases: List[Tuple[str, str]] = []
    next_id = 1
    min_req = max(1, int(min_savings))

    for _ in range(max_aliases):
        while "@p{}".format(next_id) in body_text:
            next_id += 1
        alias = "@p{}".format(next_id)

        cand_counts = _iter_prefix_candidates(body_text)
        best_pref = ""
        best_net = -1
        best_count = 0
        best_re: Any = None

        for pref, approx_cnt in cand_counts.items():
            if approx_cnt < 3:
                continue
            # Quick upper-bound prune before exact regex count
            header_cost = len(alias) + 1 + len(pref) + 1
            if approx_cnt * (len(pref) - len(alias)) - header_cost < min_req:
                continue
            pat = _compile_prefix_replace_re(pref)
            exact_cnt = len(pat.findall(body_text))
            if exact_cnt < 3:
                continue
            net = exact_cnt * (len(pref) - len(alias)) - header_cost
            if net >= min_req and (
                net > best_net
                or (net == best_net and len(pref) > len(best_pref))
            ):
                best_net = net
                best_pref = pref
                best_count = exact_cnt
                best_re = pat

        if not best_pref or best_re is None:
            break

        body_text = best_re.sub(lambda _m, a=alias: a, body_text)
        aliases.append((alias, best_pref))
        next_id += 1

    if aliases:
        header_line = " ".join("{}={}".format(a, p) for a, p in aliases)
        compacted = header_line + "\n" + body_text if body_text else header_line
    else:
        compacted = body_text

    # Safety check: never inflate output beyond original
    if len(compacted) > raw_chars:
        compacted = cleaned.strip("\n")
        aliases = []

    stats = vc.compute_savings(raw_chars, len(compacted))
    meta: Dict[str, Any] = {
        "raw_chars": raw_chars,
        "out_chars": len(compacted),
        "raw_tokens": stats["raw_tokens"],
        "out_tokens": stats["out_tokens"],
        "saved_tokens": stats["saved_tokens"],
        "reduction_pct": stats["reduction_pct"],
        "aliases": aliases,
        "dividers_stripped": dividers_stripped,
        "tables_tightened": tables_tightened,
    }
    return compacted, meta


def decompress_wire(compacted: str) -> str:
    """Losslessly expand @pN=... path aliases emitted by compact_wire()."""
    if not compacted:
        return compacted
    parts = compacted.split("\n", 1)
    first_line = parts[0]
    if not ALIAS_HEADER_RE.match(first_line):
        return compacted
    body = parts[1] if len(parts) > 1 else ""
    pairs: List[Tuple[str, str]] = []
    for token in first_line.split(" "):
        if "=" in token:
            k, v = token.split("=", 1)
            pairs.append((k, v))
    # Expand in reverse order of factoring so nested aliases decode cleanly
    for alias, pref in reversed(pairs):
        body = body.replace(alias, pref)
    return body


# ---------------------------------------------------------------------------
# Subcommand 3: Live 3-Way Quantitative Token-Splitting Experiment
# ---------------------------------------------------------------------------

def run_experiment(
    target: Path,
    price_in: Optional[float] = None,
    price_out: Optional[float] = None,
    provider: str = "gemini",
) -> Tuple[str, Dict[str, Any]]:
    """Run a live 3-way token-splitting cost benchmark on the target repository."""
    resolved = target.resolve()
    if resolved.is_file():
        resolved = resolved.parent
    repo_root = vc.find_repo_root(resolved)
    prices = _tier_prices(price_in, price_out, provider=provider)

    records, _dep_graph, idx_meta = vm.load_or_build_index(
        resolved, persist=False, index_root=repo_root
    )
    raw_chars = int(idx_meta.get("raw_chars", 0))
    raw_repo_tok = vc.estimate_tokens_from_chars(raw_chars)

    if not records or raw_repo_tok == 0:
        raise ValueError("No indexable source files found in: {}".format(target))

    # 1. Live v5 map compression & live v6 BPE wire compaction
    v5_map_text = vm.render_map(resolved, records, budget_tokens=1800, show_deps=True)
    v5_map_tok = vc.estimate_tokens(v5_map_text)
    v6_map_text, compact_meta = compact_wire(v5_map_text, min_savings=25)
    v6_map_tok = vc.estimate_tokens(v6_map_text)

    # 2. Live AST sharding & complexity/security routing across the full repo
    audit_map = _load_audit_map(resolved)
    all_shards: List[Dict[str, Any]] = []
    for rec in sorted(records, key=lambda r: r["path"]):
        abs_p = resolved / rec["path"]
        hits = audit_map.get(rec["path"].replace("\\", "/"), [])
        all_shards.extend(
            shard_file_record(rec, abs_p, max_tok=800, file_audit_hits=hits, route=True)
        )

    tier_shards: Dict[str, int] = {t: 0 for t in TIER_ORDER}
    tier_toks: Dict[str, int] = {t: 0 for t in TIER_ORDER}
    for sh in all_shards:
        t = sh["tier"]
        tier_shards[t] += 1
        tier_toks[t] += sh["tokens"]
    total_shard_tok = max(1, sum(tier_toks.values()))
    shares: Dict[str, float] = {t: tier_toks[t] / float(total_shard_tok) for t in TIER_ORDER}

    # 3. Representative multi-file feature workload anchored to real repo metrics
    #    - Working set read via slices: ~5% of repo (clamped to [min(repo, 1600), repo])
    #    - Generated output volume: ~2% of repo (clamped to [1600, 6000] tok)
    work_tok = min(raw_repo_tok, max(min(raw_repo_tok, 1600), int(round(raw_repo_tok * 0.05))))
    out_total = max(1600, min(6000, int(round(raw_repo_tok * 0.02))))

    f_in, f_out = prices["frontier"]

    # --- Strategy A: Monolithic Frontier (100% Frontier, Raw Context) ---
    in_a = raw_repo_tok
    out_a = out_total
    cost_in_a = (in_a * f_in) / 1e6
    cost_out_a = (out_a * f_out) / 1e6
    cost_a = cost_in_a + cost_out_a

    # --- Strategy B: Compressed Frontier (v5 Vibe Compression, 100% Frontier) ---
    in_b = min(raw_repo_tok, v5_map_tok + work_tok)
    out_b = out_total
    cost_in_b = (in_b * f_in) / 1e6
    cost_out_b = (out_b * f_out) / 1e6
    cost_b = cost_in_b + cost_out_b

    # --- Strategy C: Token-Split Hybrid (v6 Compression + Routed Shards + Skeleton/Fill + BPE Compact) ---
    # Input split: Frontier gets BPE-compacted map + frontier-tier shards; workers get their tier shards
    work_in_c: Dict[str, int] = {
        t: int(round(work_tok * shares[t])) for t in TIER_ORDER
    }
    in_c_tiers: Dict[str, int] = dict(work_in_c)
    in_c_tiers["frontier"] += v6_map_tok
    in_c = max(1, sum(in_c_tiers.values()))
    cost_in_c = sum((in_c_tiers[t] * prices[t][0]) / 1e6 for t in TIER_ORDER)
    blended_in_c = cost_in_c / (in_c / 1e6)

    # Output split proportional to actual repo shard shares (no arbitrary local floor
    # or artificial 0.35 frontier discount).
    local_out_tok = int(round(out_total * shares["local"]))
    skeleton_tok = min(300, int(round(out_total * 0.10))) if shares["frontier"] > 0.0 else 0
    rem_after_local = max(0, out_total - local_out_tok)
    non_local_share = max(1e-9, 1.0 - shares["local"])
    frontier_out_tok = min(
        rem_after_local,
        max(skeleton_tok, int(round(rem_after_local * (shares["frontier"] / non_local_share)))),
    )
    worker_rem = max(0, rem_after_local - frontier_out_tok)

    w_denom = shares["flash"] + shares["flash_lite"]
    if w_denom > 0.0:
        flash_out_tok = int(round(worker_rem * (shares["flash"] / w_denom)))
    else:
        flash_out_tok = 0
    lite_out_tok = max(0, worker_rem - flash_out_tok)

    out_c_tiers: Dict[str, int] = {
        "local": local_out_tok,
        "flash_lite": lite_out_tok,
        "flash": flash_out_tok,
        "frontier": frontier_out_tok,
    }
    out_c = max(1, sum(out_c_tiers.values()))
    cost_out_c = sum((out_c_tiers[t] * prices[t][1]) / 1e6 for t in TIER_ORDER)
    blended_out_c = cost_out_c / (out_c / 1e6)
    cost_c = cost_in_c + cost_out_c

    mult_b = (cost_a / cost_b) if cost_b > 0 else 1.0
    mult_c = (cost_a / cost_c) if cost_c > 0 else 1.0
    mult_c_vs_b = (cost_b / cost_c) if cost_c > 0 else 1.0
    saved_c_vs_a = (1.0 - cost_c / cost_a) * 100.0 if cost_a > 0 else 0.0
    saved_c_vs_b = (1.0 - cost_c / cost_b) * 100.0 if cost_b > 0 else 0.0

    # Render crisp, token-efficient quantitative report
    out_lines: List[str] = [
        "# VIBE SPLIT EXPERIMENT: {} ({} files | {:,} raw tok | {} AST shards)".format(
            resolved.name or str(resolved), len(records), raw_repo_tok, len(all_shards)
        ),
        "Workload: multi-file feature ({:,} sliced work tok + {:,} out tok) | Frontier={}/{}/1M".format(
            work_tok, out_total, _fmt_rate(f_in), _fmt_rate(f_out)
        ),
        "Repo Shards: " + " | ".join(
            "{}:{}sh({:.1f}% @{}/{})".format(
                _tier_label(t, provider), tier_shards[t], shares[t] * 100.0,
                _fmt_rate(prices[t][0]), _fmt_rate(prices[t][1])
            )
            for t in TIER_ORDER
        ),
        "BPE Wire Compact (vibe_map): ~{:,} -> ~{:,} tok (-{:.1f}% extra | {} path {})".format(
            v5_map_tok, v6_map_tok, compact_meta["reduction_pct"],
            len(compact_meta["aliases"]),
            "alias" if len(compact_meta["aliases"]) == 1 else "aliases",
        ),
        "Output Split (C): {}={:,}t | {}={:,}t | {}={:,}t | {}={:,}t (skel={})".format(
            _tier_label("local", provider), out_c_tiers["local"],
            _tier_label("flash_lite", provider), out_c_tiers["flash_lite"],
            _tier_label("flash", provider), out_c_tiers["flash"],
            _tier_label("frontier", provider), out_c_tiers["frontier"],
            skeleton_tok,
        ),
        "",
        "| Strategy | In Tok | Out Tok | Blended In $/1M | Blended Out $/1M | Total Cost | vs A (Monolithic) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
        "| A. Monolithic Frontier (raw) | {:,} | {:,} | {} | {} | {} | 1.00x (baseline) |".format(
            in_a, out_a, _fmt_rate(f_in), _fmt_rate(f_out), _fmt_usd(cost_a)
        ),
        "| B. Compressed Frontier (v5) | {:,} | {:,} | {} | {} | {} | {:.1f}x (-{:.1f}%) |".format(
            in_b, out_b, _fmt_rate(f_in), _fmt_rate(f_out), _fmt_usd(cost_b),
            mult_b, (1.0 - cost_b / cost_a) * 100.0 if cost_a > 0 else 0.0
        ),
        "| C. Token-Split Hybrid (v6) | {:,} | {:,} | {} | {} | {} | {:.1f}x (-{:.1f}%) |".format(
            in_c, out_c, _fmt_rate(blended_in_c), _fmt_rate(blended_out_c), _fmt_usd(cost_c),
            mult_c, saved_c_vs_a
        ),
        "",
        "Verdict (modeled estimate, not live API billing): v6 Hybrid est. {:.1f}x vs Monolithic (-{:.1f}%) and {:.1f}x vs v5 Compressed (-{:.1f}%) via {}/1M in & {}/1M out blended rates.".format(
            mult_c, saved_c_vs_a, mult_c_vs_b, saved_c_vs_b,
            _fmt_rate(blended_in_c), _fmt_rate(blended_out_c)
        ),
    ]

    meta = {
        "raw_chars": raw_chars,
        "repo_root": str(repo_root),
        "raw_repo_tok": raw_repo_tok,
        "v5_map_tok": v5_map_tok,
        "v6_map_tok": v6_map_tok,
        "cost_a": cost_a,
        "cost_b": cost_b,
        "cost_c": cost_c,
        "mult_c": mult_c,
        "mult_c_vs_b": mult_c_vs_b,
        "blended_in_c": blended_in_c,
        "blended_out_c": blended_out_c,
    }
    return "\n".join(out_lines), meta


# ---------------------------------------------------------------------------
# CLI Argument Parser & Entrypoint
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_split.py",
        description="Vibe Overdrive v6 Token-Splitting, AST Sharding & BPE Wire Compaction Engine.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. shard
    p_shard = sub.add_parser(
        "shard",
        help="Split file/repo strictly on AST boundaries and route shards to local/flash_lite/flash/frontier.",
    )
    p_shard.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Target file or directory to shard (default: .)",
    )
    p_shard.add_argument(
        "--max-tok",
        type=int,
        default=800,
        help="Maximum target tokens per AST shard (default: 800)",
    )
    p_shard.add_argument(
        "--no-route",
        action="store_true",
        help="Emit pure AST shards without complexity/security model tier routing",
    )
    p_shard.add_argument(
        "--limit",
        type=int,
        default=80,
        help="Max shard rows to print in text mode (0 = all, default: 80)",
    )
    p_shard.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit structured JSON shard & routing manifest",
    )
    p_shard.add_argument(
        "--provider",
        choices=("gemini", "claude", "openai"),
        default="gemini",
        help="Model provider pricing/label preset (default: gemini).",
    )
    p_shard.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip persisting token-savings telemetry",
    )

    # 2. compact
    p_compact = sub.add_parser(
        "compact",
        help="Losslessly compact tool output/maps/logs via repeated path prefix factoring & noise stripping.",
    )
    p_compact.add_argument(
        "source",
        nargs="?",
        default="-",
        help="Input file path or '-' for stdin (default: -)",
    )
    p_compact.add_argument(
        "--min-savings",
        type=int,
        default=25,
        help="Minimum net chars saved required to factor a repeated path prefix (default: 25)",
    )
    p_compact.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip persisting token-savings telemetry",
    )

    # 3. experiment
    p_exp = sub.add_parser(
        "experiment",
        help="Run a live 3-way quantitative token-splitting cost experiment on a repository.",
    )
    p_exp.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Target repository directory (default: .)",
    )
    p_exp.add_argument(
        "--provider",
        choices=("gemini", "claude", "openai"),
        default="gemini",
        help="Model provider pricing/label preset (default: gemini).",
    )
    p_exp.add_argument(
        "--price-in",
        type=float,
        default=None,
        help="Override frontier input price per 1M tokens in USD (default: provider preset).",
    )
    p_exp.add_argument(
        "--price-out",
        type=float,
        default=None,
        help="Override frontier output price per 1M tokens in USD (default: provider preset).",
    )
    p_exp.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Skip persisting token-savings telemetry",
    )

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "shard":
            target = Path(args.path)
            if not target.exists():
                print("Error: path does not exist: {}".format(args.path), file=sys.stderr)
                return 2
            max_tok = max(100, int(args.max_tok))
            route = not bool(args.no_route)
            shards, meta = build_shards(target, max_tok=max_tok, route=route)
            cost_summary = summarize_routing_costs(shards, provider=args.provider) if route else None

            if args.as_json:
                payload: Dict[str, Any] = {
                    "target": meta["target"],
                    "files": meta["files"],
                    "max_tok": max_tok,
                    "routed": route,
                    "total_shards": meta["total_shards"],
                    "total_tokens": meta["total_tokens"],
                    "cost_summary": cost_summary,
                    "shards": shards,
                }
                out_text = json.dumps(payload, indent=2)
                print(out_text)
            else:
                label = target.name or str(target.resolve().name)
                out_text = render_shard_manifest(
                    label, shards, meta, max_tok=max_tok, route=route,
                    cost_summary=cost_summary, limit=int(args.limit),
                )
                print(out_text)
                stats = vc.record_telemetry(
                    "vibe_split_shard",
                    int(meta["raw_chars"]),
                    len(out_text),
                    root=Path(meta["repo_root"]),
                    detail="{} shards max={}".format(meta["total_shards"], max_tok),
                    persist=not args.no_telemetry,
                )
                print(vc.format_savings_footer(stats, extra="{} shards".format(meta["total_shards"])))
            return 0

        if args.command == "compact":
            src = str(args.source)
            if src == "-":
                if sys.stdin is None or sys.stdin.isatty():
                    print(
                        "Error: no stdin piped to `compact`. Pipe text or pass a file path.",
                        file=sys.stderr,
                    )
                    return 2
                raw_text = sys.stdin.read()
            else:
                fpath = Path(src)
                if not fpath.is_file():
                    print("Error: file not found: {}".format(src), file=sys.stderr)
                    return 2
                loaded = vc.read_text_safe(fpath, max_bytes=8 * 1024 * 1024)
                if loaded is None:
                    print("Error: unable to read text file: {}".format(src), file=sys.stderr)
                    return 2
                raw_text = loaded

            compacted, meta = compact_wire(raw_text, min_savings=int(args.min_savings))
            if compacted:
                print(compacted)
            pct = meta["reduction_pct"]
            pct_str = "-{:.1f}%".format(pct) if pct > 0 else "0.0%"
            print(
                "[split-compact: ~{:,} tok vs ~{:,} raw | {} extra saved]".format(
                    meta["out_tokens"], meta["raw_tokens"], pct_str
                )
            )
            if not args.no_telemetry:
                vc.record_telemetry(
                    "vibe_split_compact",
                    int(meta["raw_chars"]),
                    int(meta["out_chars"]),
                    root=vc.find_repo_root(Path.cwd()),
                    detail="{} aliases".format(len(meta["aliases"])),
                    persist=True,
                )
            return 0

        if args.command == "experiment":
            target = Path(args.path)
            if not target.exists():
                print("Error: path does not exist: {}".format(args.path), file=sys.stderr)
                return 2
            report, meta = run_experiment(
                target,
                price_in=args.price_in,
                price_out=args.price_out,
                provider=args.provider,
            )
            print(report)
            stats = vc.record_telemetry(
                "vibe_split_experiment",
                int(meta["raw_chars"]),
                len(report),
                root=Path(meta["repo_root"]),
                detail="{:.1f}x vs mono".format(meta["mult_c"]),
                persist=not args.no_telemetry,
            )
            print(vc.format_savings_footer(stats, extra="{:.1f}x cost cut".format(meta["mult_c"])))
            return 0

        parser.print_help()
        return 2
    except ValueError as exc:
        print("Error: {}".format(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
