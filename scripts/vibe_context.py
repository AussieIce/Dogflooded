#!/usr/bin/env python3
"""vibe_context.py — 1-Shot Task Context Pack Builder (BM25 + Semantic + Trigram + AST + 1-Hop Graph).

Collapses multi-turn repository exploration (map -> search -> slice -> deps -> state)
into a single zero-LLM local Python call that emits a strictly token-budgeted
Context Pack with exact 1-indexed line numbers ready for surgical editing.

v5 Semantic-Recall Edition: combines exact BM25 + AST scoring with a zero-dependency
engineering concept synonym graph, character trigram fuzzy matching, and lightweight
docstring/header-comment recall while preserving strict exact-match precedence.

Zero third-party dependencies. Python 3.8+ compatible.
"""
from __future__ import annotations

import argparse
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402
import vibe_map as vm  # noqa: E402
import vibe_slice as vs  # noqa: E402


# ---------------------------------------------------------------------------
# Query Tokenization (Code-Aware)
# ---------------------------------------------------------------------------

STOP_WORDS: Set[str] = {
    "a", "an", "and", "any", "are", "as", "at", "all", "also", "about",
    "be", "been", "being", "both", "but", "by",
    "can", "change", "check", "could", "create",
    "did", "do", "does",
    "each", "else",
    "few", "find", "fix", "for", "from",
    "had", "has", "have", "help", "how",
    "if", "implement", "improve", "in", "into", "is", "it", "its",
    "just",
    "look",
    "make", "may", "might", "modify", "more", "most", "must",
    "need", "no", "nor", "not",
    "of", "on", "only", "onto", "or", "other", "our", "own",
    "per", "please",
    "refactor",
    "same", "shall", "should", "show", "so", "some", "such",
    "than", "that", "the", "their", "then", "there", "these", "they", "this",
    "those", "to", "too",
    "update", "use", "used", "using",
    "very", "via",
    "want", "was", "we", "were", "what", "when", "where", "which", "who",
    "why", "will", "with", "would",
    "add",
}

TEST_QUERY_HINTS: Set[str] = {
    "test", "tests", "testing", "spec", "specs", "pytest", "jest", "vitest",
    "unittest", "mock", "mocks", "fixture", "fixtures", "assert",
}

DOC_QUERY_HINTS: Set[str] = {
    "doc", "docs", "readme", "markdown", "guide", "skill", "reference",
    "references", "documentation", "changelog", "spec",
}

_RAW_TOKEN_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./:-]*")
_CAMEL_1_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_2_RE = re.compile(r"([a-z0-9])([A-Z])")
_SEP_RE = re.compile(r"[^A-Za-z0-9]+")
_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec|specs|fixtures?|mocks?)/"
    r"|(?:^|/)(?:test_[^/]+|[^/]+_(?:test|spec)\.[^/]+|[^/]+\.(?:test|spec)\.[^/]+)$",
    re.IGNORECASE,
)


def split_code_tokens(text: str) -> List[str]:
    """Split identifiers (camelCase, PascalCase, snake_case, kebab-case, paths) into lowercase tokens."""
    if not text:
        return []
    spaced = _SEP_RE.sub(" ", text)
    spaced = _CAMEL_1_RE.sub(r"\1 \2", spaced)
    spaced = _CAMEL_2_RE.sub(r"\1 \2", spaced)
    return [tok.lower() for tok in spaced.split() if len(tok) >= 2]


def parse_query(query: str) -> Dict[str, Any]:
    """Extract weighted sub-tokens and high-priority exact identifiers from a task query."""
    exact_terms: List[str] = []
    exact_seen: Set[str] = set()

    def _add_exact(val: str) -> None:
        v = val.strip().strip(".,:;()[]{}\"'`").lower()
        if len(v) >= 2 and v not in STOP_WORDS and v not in exact_seen:
            exact_seen.add(v)
            exact_terms.append(v)

    for m in _RAW_TOKEN_RE.finditer(query):
        raw = m.group(0).strip(".,:;()[]{}\"'`")
        if not raw:
            continue
        is_compound = (
            "_" in raw
            or "-" in raw
            or "." in raw
            or "/" in raw
            or ":" in raw
            or (any(c.isupper() for c in raw[1:]) and any(c.islower() for c in raw))
        )
        if is_compound:
            _add_exact(raw)
            # Also add filename stem or right-hand symbol in Class.method / path/file.py
            if "/" in raw:
                _add_exact(raw.rsplit("/", 1)[-1])
            if "::" in raw:
                for part in raw.split("::"):
                    _add_exact(part)
            elif "." in raw:
                parts = raw.split(".")
                _add_exact(parts[0])
                if len(parts[-1]) >= 2:
                    _add_exact(parts[-1])
        else:
            low = raw.lower()
            if len(low) >= 3 and low not in STOP_WORDS:
                _add_exact(low)

    all_sub = split_code_tokens(query)
    terms: List[str] = []
    seen_t: Set[str] = set()
    for t in all_sub:
        if t not in STOP_WORDS and t not in seen_t:
            seen_t.add(t)
            terms.append(t)

    # Fallback if every token was a stop word
    if not terms:
        for t in all_sub:
            if t not in seen_t:
                seen_t.add(t)
                terms.append(t)
    if not terms:
        fallback = re.sub(r"\s+", " ", query).strip().lower()
        if fallback:
            terms = [fallback]

    compound_exacts: Set[str] = {
        e for e in exact_terms
        if ("_" in e or "-" in e or "." in e or "/" in e or ":" in e or len(e) >= 6)
    }
    term_set = set(terms)
    return {
        "raw": query,
        "terms": terms,
        "term_set": term_set,
        "exact_set": set(exact_terms),
        "compound_exacts": compound_exacts,
        "wants_tests": bool(term_set & TEST_QUERY_HINTS),
        "wants_docs": bool(term_set & DOC_QUERY_HINTS),
    }


# ---------------------------------------------------------------------------
# Engineering Concept Synonym Graph & Trigram Fuzzy Engine (Zero-Dep)
# ---------------------------------------------------------------------------

CONCEPT_CLUSTERS: Tuple[Tuple[str, ...], ...] = (
    # 1. Payments, billing & reconciliation
    (
        "payment", "payments", "pay", "billing", "bill", "charge", "charges",
        "invoice", "invoices", "invoicing", "checkout", "stripe", "refund",
        "refunds", "payout", "payouts", "subscription", "subscriptions",
        "ledger", "settle", "settlement", "reconcile", "reconciliation",
        "receipt", "pricing", "currency", "merchant", "cart",
    ),
    # 2. Authentication, identity & credentials
    (
        "auth", "authenticate", "authentication", "authorize", "authorization",
        "login", "signin", "logout", "signout", "credential", "credentials",
        "password", "passwd", "jwt", "oauth", "oidc", "sso", "saml", "bearer",
        "claim", "claims", "identity", "principal", "whoami", "mfa", "totp",
        "passkey", "gate", "guard", "session", "verify", "validate",
    ),
    # 3. Sessions, cookies & RBAC permissions
    (
        "session", "sessions", "cookie", "cookies", "rbac", "role", "roles",
        "permission", "permissions", "acl", "scope", "scopes", "policy",
        "policies", "tenant", "privilege", "privileges", "admin", "grant",
        "revoke", "impersonate", "csrf", "xsrf",
    ),
    # 4. Retries, resilience & backoff
    (
        "retry", "retries", "retrying", "retried", "attempt", "attempts",
        "backoff", "resilience", "resilient", "recover", "recovery",
        "reconcile", "reconciliation", "circuit", "breaker", "fallback",
        "idempotent", "idempotency", "redrive", "dlq", "deadletter",
        "transient", "jitter", "worker",
    ),
    # 5. Expiry, TTL & time boundaries
    (
        "expiry", "expire", "expires", "expired", "expiration", "exp", "ttl",
        "lifetime", "timeout", "timeouts", "deadline", "stale", "staleness",
        "refresh", "renew", "renewal", "timestamp", "epoch", "duration",
        "interval", "clock", "utc",
    ),
    # 6. Caching & invalidation
    (
        "cache", "caching", "cached", "memo", "memoize", "invalidate",
        "invalidation", "evict", "eviction", "redis", "memcached", "lru",
        "etag", "cdn", "warmup", "snapshot",
    ),
    # 7. Database, SQL & migrations
    (
        "database", "db", "sql", "sqlite", "postgres", "postgresql", "mysql",
        "schema", "migration", "migrations", "migrate", "orm", "transaction",
        "transactions", "commit", "rollback", "cursor", "repository", "dao",
        "entity", "crud", "upsert", "join", "dialect",
    ),
    # 8. UI components & rendering
    (
        "ui", "component", "components", "widget", "widgets", "modal",
        "dialog", "drawer", "button", "form", "navbar", "sidebar", "layout",
        "render", "renderer", "template", "react", "vue", "svelte", "jsx",
        "tsx", "html", "dom", "viewport",
    ),
    # 9. Design systems, styling & WCAG accessibility
    (
        "design", "theme", "themes", "palette", "color", "colors", "contrast",
        "wcag", "a11y", "accessibility", "aria", "typography", "font",
        "spacing", "css", "scss", "tailwind", "stylesheet", "responsive",
        "breakpoint", "darkmode", "animation",
    ),
    # 10. Security, CWE & sanitization
    (
        "security", "secure", "vuln", "vulnerability", "cwe", "xss", "sqli",
        "injection", "sanitize", "sanitizer", "escape", "audit", "secret",
        "secrets", "leak", "redact", "redaction", "cors", "csp", "hardening",
    ),
    # 11. Cryptography, signing & keys
    (
        "crypto", "encrypt", "encryption", "decrypt", "decryption", "cipher",
        "hash", "hashing", "hmac", "sign", "signature", "rsa", "ecdsa",
        "ed25519", "aes", "gcm", "sha256", "salt", "kdf", "pbkdf2", "argon2",
        "bcrypt", "nonce", "digest", "jwk", "jwks", "kms", "vault", "rotate",
        "rotation",
    ),
    # 12. Errors, exceptions & fault handling
    (
        "error", "errors", "err", "exception", "exceptions", "fault",
        "failure", "failures", "crash", "panic", "bug", "defect", "traceback",
        "stacktrace", "catch", "boundary", "raise", "throw", "diagnostic",
        "diagnostics",
    ),
    # 13. Logging, metrics & observability
    (
        "log", "logs", "logging", "logger", "metric", "metrics", "telemetry",
        "trace", "tracing", "span", "spans", "monitor", "monitoring",
        "observability", "alert", "alerting", "health", "healthcheck",
        "probe", "profiler", "latency", "benchmark", "stats",
    ),
    # 14. Testing, mocks & fixtures
    (
        "test", "tests", "testing", "spec", "specs", "pytest", "unittest",
        "jest", "vitest", "mock", "mocks", "stub", "fake", "spy", "fixture",
        "fixtures", "assert", "assertion", "expect", "harness", "coverage",
        "regression",
    ),
    # 15. HTTP routing, APIs & middleware
    (
        "route", "routes", "router", "routing", "endpoint", "endpoints",
        "api", "rest", "graphql", "rpc", "grpc", "http", "https", "request",
        "req", "response", "res", "controller", "middleware", "interceptor",
        "proxy", "gateway", "webhook", "webhooks", "fetch", "uri", "url",
    ),
    # 16. Parsing, AST & tokenization
    (
        "parse", "parser", "parsing", "ast", "syntax", "lex", "lexer",
        "tokenize", "tokenizer", "grammar", "compiler", "transpile", "symbol",
        "symbols", "outline", "indexer", "visitor", "regex", "extract",
        "extractor",
    ),
    # 17. Dependency graph, call-graph & ranking
    (
        "graph", "dag", "dep", "deps", "dependency", "dependencies", "import",
        "imports", "caller", "callers", "callee", "impact", "blast", "cycle",
        "cycles", "circular", "hop", "neighbor", "neighbors", "hotspot",
        "coupling", "fanin", "fanout",
    ),
    # 18. Search, BM25 & semantic recall
    (
        "search", "lookup", "bm25", "tfidf", "semantic", "recall", "fuzzy",
        "trigram", "similarity", "rank", "ranking", "score", "scoring",
        "synonym", "synonyms", "corpus", "retrieve", "retrieval",
    ),
    # 19. Queues, workers & async jobs
    (
        "queue", "queues", "worker", "workers", "job", "jobs", "task", "tasks",
        "background", "async", "await", "coroutine", "thread", "threads",
        "concurrency", "parallel", "batch", "consumer", "producer", "broker",
        "kafka", "rabbitmq", "sqs", "celery", "pubsub", "dispatch",
        "dispatcher", "pipeline",
    ),
    # 20. Events, pubsub & listeners
    (
        "event", "events", "bus", "emit", "emitter", "listener", "listeners",
        "subscribe", "subscriber", "publish", "publisher", "broadcast",
        "signal", "signals", "trigger", "callback", "callbacks", "webhook",
    ),
    # 21. Filesystem, storage & I/O
    (
        "file", "files", "filesystem", "fs", "directory", "folder", "blob",
        "bucket", "s3", "gcs", "upload", "download", "archive", "disk",
        "persist", "persistence", "atomic", "lockfile", "stream", "buffer",
    ),
    # 22. Serialization, codecs & formats
    (
        "serialize", "serialization", "deserialize", "deserialization",
        "encode", "encoding", "decode", "decoding", "marshal", "unmarshal",
        "json", "jsonl", "yaml", "toml", "xml", "csv", "protobuf", "msgpack",
        "utf8", "unicode", "cp1252", "charset", "payload", "dto", "formatter",
    ),
    # 23. State, memory & handoff
    (
        "state", "memory", "handoff", "checkpoint", "context", "lesson",
        "lessons", "invariant", "invariants", "reflexion", "resume", "restore",
        "knowledge", "summary", "history",
    ),
    # 24. Config, environment & CLI hooks
    (
        "config", "configuration", "settings", "setting", "prefs", "option",
        "options", "flag", "flags", "cli", "env", "environ", "dotenv",
        "manifest", "hook", "hooks", "bootstrap", "plugin", "plugins",
    ),
    # 25. Git, diffs, patches & codemods
    (
        "git", "diff", "patch", "commit", "branch", "merge", "rebase", "blame",
        "staged", "unstaged", "codemod", "rename", "replace", "apply", "undo",
        "rollback", "backup", "rewrite", "transform", "hunk",
    ),
    # 26. Notifications & messaging
    (
        "notify", "notification", "notifications", "email", "mail", "smtp",
        "sms", "push", "slack", "message", "messages", "messaging", "digest",
        "unsubscribe", "inbox",
    ),
    # 27. Users, accounts & onboarding
    (
        "user", "users", "account", "accounts", "profile", "profiles",
        "member", "members", "org", "organization", "team", "teams",
        "workspace", "customer", "customers", "signup", "register",
        "registration", "onboard", "onboarding", "invite", "avatar",
    ),
    # 28. Rate limiting, quotas & budgets
    (
        "ratelimit", "limiter", "throttle", "throttling", "quota", "quotas",
        "budget", "budgets", "cap", "burst", "backpressure", "semaphore",
        "tokenbucket", "leaky",
    ),
    # 29. Networking, sockets & connections
    (
        "network", "socket", "sockets", "tcp", "udp", "websocket", "ws", "sse",
        "dns", "port", "host", "tls", "ssl", "cert", "certificate", "firewall",
        "keepalive", "connect", "connection", "disconnect", "reconnect",
        "heartbeat", "ping",
    ),
    # 30. Deployment, CI/CD & release gates
    (
        "deploy", "deployment", "release", "ci", "cd", "docker", "container",
        "kubernetes", "k8s", "helm", "terraform", "cluster", "replica",
        "autoscale", "rollout", "canary", "artifact", "publish", "ship",
    ),
    # 31. Scheduling, cron & timers
    (
        "schedule", "scheduler", "cron", "timer", "timers", "delay", "sleep",
        "poll", "polling", "periodic", "recurring", "alarm", "tick",
        "calendar", "timezone",
    ),
    # 32. Validation, typing & linting
    (
        "validate", "validation", "validator", "verify", "verifier", "lint",
        "linter", "typecheck", "mypy", "tsc", "ruff", "eslint", "constraint",
        "invariant", "typing", "schema",
    ),
    # 33. Concurrency, locks & synchronization
    (
        "lock", "locks", "mutex", "rwlock", "latch", "barrier", "cas", "race",
        "deadlock", "contention", "synchronize", "isolation", "optimistic",
        "pessimistic",
    ),
    # 34. Feature flags & experiments
    (
        "feature", "toggle", "toggles", "experiment", "experiments", "abtest",
        "variant", "cohort", "killswitch", "override", "rollout",
    ),
    # 35. Pagination, filtering & sorting
    (
        "paginate", "pagination", "cursor", "offset", "filter", "filters",
        "sort", "sorting", "facet", "autocomplete", "suggest", "highlight",
    ),
    # 36. Compression & binary encoding
    (
        "compress", "compression", "decompress", "gzip", "zlib", "brotli",
        "deflate", "base64", "minify", "compact", "unpack",
    ),
    # 37. Scaffolding & code generation
    (
        "scaffold", "generate", "generator", "codegen", "boilerplate",
        "blueprint", "starter", "skeleton",
    ),
    # 38. Lifecycle, cleanup & garbage collection
    (
        "startup", "shutdown", "cleanup", "teardown", "dispose", "destroy",
        "gc", "prune", "purge", "sweep", "vacuum", "drain",
    ),
    # 39. Media, images & assets
    (
        "image", "images", "img", "photo", "video", "audio", "media", "asset",
        "assets", "sprite", "icon", "icons", "svg", "png", "jpeg", "pdf",
        "thumbnail", "resize", "crop", "canvas", "pixel",
    ),
    # 40. LLM, AI agents & prompt context
    (
        "llm", "prompt", "prompts", "embed", "embedding", "vector", "rag",
        "agent", "agents", "inference", "completion", "summarize", "savings",
    ),
)


def _stem_lite(tok: str) -> str:
    """Lightweight deterministic suffix normalizer for code/English tokens."""
    t = tok.lower()
    if len(t) <= 4:
        return t
    if t.endswith("ies") and len(t) >= 6:
        return t[:-3] + "y"
    if t.endswith("ied") and len(t) >= 6:
        return t[:-3] + "y"
    if t.endswith("ing") and len(t) >= 7:
        return t[:-3]
    if t.endswith("ed") and len(t) >= 6:
        return t[:-2]
    if t.endswith("es") and len(t) >= 6 and t[-3] in ("s", "x", "z", "h"):
        return t[:-2]
    if t.endswith("s") and not t.endswith("ss") and len(t) >= 5:
        return t[:-1]
    return t


def _trigrams(token: str) -> FrozenSet[str]:
    """Return character trigrams for a lowercased token."""
    if len(token) < 3:
        return frozenset()
    return frozenset(token[i : i + 3] for i in range(len(token) - 2))


def trigram_similarity(a: str, b: str) -> float:
    """Dice similarity over character trigrams for morphological matching (len >= 5)."""
    al = a.lower()
    bl = b.lower()
    if not al or not bl:
        return 0.0
    if al == bl:
        return 1.0
    if len(al) < 5 or len(bl) < 5:
        return 0.0
    ta = _trigrams(al)
    tb = _trigrams(bl)
    if not ta or not tb:
        return 0.0
    overlap = len(ta & tb)
    if overlap == 0:
        return 0.0
    return (2.0 * overlap) / float(len(ta) + len(tb))


def _build_concept_lookup() -> Tuple[
    Dict[str, List[int]],
    Dict[str, List[int]],
    List[Tuple[str, FrozenSet[str], List[int]]],
    Dict[str, List[int]],
]:
    exact_idx: Dict[str, List[int]] = defaultdict(list)
    stem_idx: Dict[str, List[int]] = defaultdict(list)
    for cid, cluster in enumerate(CONCEPT_CLUSTERS):
        for term in cluster:
            t = term.lower()
            if cid not in exact_idx[t]:
                exact_idx[t].append(cid)
            st = _stem_lite(t)
            if len(st) >= 4 and cid not in stem_idx[st]:
                stem_idx[st].append(cid)

    long_terms: List[Tuple[str, FrozenSet[str], List[int]]] = []
    tri_map: Dict[str, List[int]] = defaultdict(list)
    for term, cids in exact_idx.items():
        if len(term) >= 5:
            tris = _trigrams(term)
            idx = len(long_terms)
            long_terms.append((term, tris, cids))
            for tri in tris:
                tri_map[tri].append(idx)

    return dict(exact_idx), dict(stem_idx), long_terms, dict(tri_map)


(
    _CONCEPT_EXACT_IDX,
    _CONCEPT_STEM_IDX,
    _CONCEPT_LONG_TERMS,
    _CONCEPT_TRI_MAP,
) = _build_concept_lookup()


def _expand_semantic_with_sources(
    tokens: List[str],
) -> Tuple[Dict[str, float], Dict[str, Set[str]]]:
    """Expand query tokens into weighted conceptual synonyms and source query terms."""
    norm_tokens: List[str] = []
    seen: Set[str] = set()
    for raw in tokens:
        t = (raw or "").strip().lower()
        if len(t) >= 2 and t not in STOP_WORDS and t not in seen:
            seen.add(t)
            norm_tokens.append(t)

    if not norm_tokens:
        return {}, {}

    weights: Dict[str, float] = {}
    sources: Dict[str, Set[str]] = defaultdict(set)

    for qt in norm_tokens:
        matched_clusters: Dict[int, float] = {}

        # 1) Exact concept term match
        for cid in _CONCEPT_EXACT_IDX.get(qt, ()):
            matched_clusters[cid] = 1.0

        # 2) Lightweight stem match
        if not matched_clusters:
            st = _stem_lite(qt)
            for cid in _CONCEPT_STEM_IDX.get(st, ()):
                if matched_clusters.get(cid, 0.0) < 0.92:
                    matched_clusters[cid] = 0.92

        # 3) Trigram fuzzy match against concept vocabulary (len >= 5)
        if not matched_clusters and len(qt) >= 5:
            q_tris = _trigrams(qt)
            cand_hits: Counter = Counter()
            for tri in q_tris:
                for lidx in _CONCEPT_TRI_MAP.get(tri, ()):
                    cand_hits[lidx] += 1
            for lidx, shared in cand_hits.items():
                if shared < 2:
                    continue
                _term, t_tris, cids = _CONCEPT_LONG_TERMS[lidx]
                sim = (2.0 * shared) / float(len(q_tris) + len(t_tris))
                if sim >= 0.58:
                    conf = 0.85 * sim
                    for cid in cids:
                        if matched_clusters.get(cid, 0.0) < conf:
                            matched_clusters[cid] = conf

        if not matched_clusters:
            continue

        # Expand synonyms from matched clusters with strictly secondary weight (< 1.0)
        for cid, conf in matched_clusters.items():
            base_w = 0.38 * conf
            for syn in CONCEPT_CLUSTERS[cid]:
                if syn in seen or syn in STOP_WORDS:
                    continue
                if qt not in sources[syn]:
                    sources[syn].add(qt)
                    prev = weights.get(syn, 0.0)
                    if prev == 0.0:
                        weights[syn] = round(base_w, 3)
                    else:
                        # Converging concepts get a bounded secondary boost (strictly < 1.0)
                        weights[syn] = round(min(0.62, max(prev, base_w) + 0.12), 3)
                else:
                    if base_w > weights.get(syn, 0.0):
                        weights[syn] = round(base_w, 3)

    return weights, dict(sources)


def expand_semantic_terms(tokens: List[str]) -> Dict[str, float]:
    """Return weighted conceptual synonyms for query tokens (strictly secondary weights)."""
    weights, _sources = _expand_semantic_with_sources(tokens)
    return weights


def _find_vocab_fuzzy_matches(
    terms: List[str],
    vocab: Set[str],
    min_sim: float = 0.55,
    max_per_term: int = 8,
) -> Tuple[Dict[str, float], Dict[str, Set[str]]]:
    """Match query tokens (len >= 5) to morphological variants in repo vocabulary via trigrams."""
    long_q = [t for t in terms if len(t) >= 5]
    if not long_q or not vocab:
        return {}, {}

    long_vocab = [v for v in vocab if len(v) >= 5]
    if not long_vocab:
        return {}, {}

    # Build lightweight inverted trigram index over corpus vocabulary
    v_tris: List[FrozenSet[str]] = []
    tri_idx: Dict[str, List[int]] = defaultdict(list)
    for i, vt in enumerate(long_vocab):
        ts = _trigrams(vt)
        v_tris.append(ts)
        for tri in ts:
            tri_idx[tri].append(i)

    term_set = set(terms)
    fuzzy_weights: Dict[str, float] = {}
    fuzzy_sources: Dict[str, Set[str]] = defaultdict(set)

    for qt in long_q:
        q_ts = _trigrams(qt)
        q_len = len(q_ts)
        if q_len == 0:
            continue
        counts: Counter = Counter()
        for tri in q_ts:
            for vi in tri_idx.get(tri, ()):
                counts[vi] += 1

        scored: List[Tuple[float, str]] = []
        for vi, shared in counts.items():
            if shared < 2:
                continue
            vt = long_vocab[vi]
            if vt in term_set:
                continue
            sim = (2.0 * shared) / float(q_len + len(v_tris[vi]))
            if sim >= min_sim:
                scored.append((sim, vt))

        scored.sort(key=lambda x: (-x[0], x[1]))
        for sim, vt in scored[:max_per_term]:
            w = round(min(0.55, 0.55 * sim), 3)
            if w > fuzzy_weights.get(vt, 0.0):
                fuzzy_weights[vt] = w
            fuzzy_sources[vt].add(qt)

    return fuzzy_weights, dict(fuzzy_sources)


# ---------------------------------------------------------------------------
# Lightweight Docstring & Header-Comment Extractor
# ---------------------------------------------------------------------------

_PY_DOCSTRING_RE = re.compile(r'(?:"""([\s\S]{4,600}?)"""|\'\'\'([\s\S]{4,600}?)\'\'\')')
_BLOCK_COMMENT_RE = re.compile(r"/\*\*?([\s\S]{4,600}?)\*/")


def _extract_doc_tokens_from_text(text: str, lang: str, head_only: bool = True) -> Set[str]:
    """Extract informative tokens from top header comments, Python docstrings & JSDoc."""
    if not text:
        return set()
    fragments: List[str] = []

    lines = text.splitlines()
    # 1) First ~12 non-shebang lines: capture header comments & module doc banners
    head_lines = lines[:14]
    for idx, line in enumerate(head_lines):
        s = line.strip()
        if not s:
            continue
        if idx == 0 and s.startswith("#!"):
            continue
        if s.startswith("#") or s.startswith("//") or s.startswith("*") or s.startswith("--"):
            fragments.append(s.lstrip("#/*- \t"))
        elif head_only and idx < 12 and (s.startswith('"""') or s.startswith("'''")):
            fragments.append(s.strip("\"' "))

    scan_chunk = text[:2048] if head_only else text[:65536]

    # 2) Python triple-quoted docstrings
    if lang in ("python", "py", ""):
        for m in _PY_DOCSTRING_RE.finditer(scan_chunk):
            body = m.group(1) if m.group(1) is not None else m.group(2)
            if body:
                fragments.append(body)

    # 3) JSDoc / C-style block comments (JS/TS/Go/Rust/Java/C/C++/CSS)
    if lang not in ("python", "py"):
        for m in _BLOCK_COMMENT_RE.finditer(scan_chunk):
            body = m.group(1)
            if body:
                fragments.append(body)

    if not fragments:
        return set()

    out: Set[str] = set()
    for frag in fragments:
        for tok in split_code_tokens(frag):
            if tok not in STOP_WORDS:
                out.add(tok)
    return out


def _read_head_safe(path: Path, max_bytes: int = 2048) -> str:
    """Fast partial head read of a source file for header-comment / docstring indexing."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(max_bytes)
        if b"\x00" in raw:
            return ""
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# BM25 + Semantic + Trigram + AST Symbol & File Scoring
# ---------------------------------------------------------------------------

def _flatten_symbols_with_parent(symbols: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flatten top-level symbols and their child methods into a single list."""
    out: List[Dict[str, Any]] = []
    for s in symbols:
        out.append(s)
        for ch in s.get("children", []):
            out.append(ch)
    return out


def _build_corpus_docs(records: List[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], Counter, float]:
    """Precompute token bags and document frequencies across all indexed files."""
    docs: Dict[str, Dict[str, Any]] = {}
    df: Counter = Counter()
    total_len = 0

    for rec in records:
        rel = rec["path"]
        p = Path(rel)
        path_toks = split_code_tokens(rel)
        flat_syms = _flatten_symbols_with_parent(rec.get("symbols", []))

        bag: Counter = Counter()
        for t in path_toks:
            bag[t] += 3

        sym_entries: List[Dict[str, Any]] = []
        for s in flat_syms:
            name = s.get("name", "")
            qual = s.get("qualname") or name
            sig = s.get("signature", "")
            name_toks = split_code_tokens(qual)
            if name != qual:
                for nt in split_code_tokens(name):
                    if nt not in name_toks:
                        name_toks.append(nt)
            sig_toks = split_code_tokens(sig)

            for t in name_toks:
                bag[t] += 3
            for t in sig_toks:
                bag[t] += 1

            sym_entries.append({
                "sym": s,
                "name_lower": name.lower(),
                "qual_lower": qual.lower(),
                "name_toks": set(name_toks),
                "sig_toks": set(sig_toks),
            })

        for imp in rec.get("imports", []):
            for t in split_code_tokens(imp):
                bag[t] += 1

        note = rec.get("summary_note", "")
        if note:
            for t in split_code_tokens(note):
                bag[t] += 1

        doc_len = sum(bag.values()) or 1
        total_len += doc_len
        for t in bag:
            df[t] += 1

        docs[rel] = {
            "rec": rec,
            "path_lower": rel.lower(),
            "name_lower": p.name.lower(),
            "stem_lower": p.stem.lower(),
            "path_toks": set(path_toks),
            "bag": bag,
            "doc_len": doc_len,
            "sym_entries": sym_entries,
        }

    avg_dl = (total_len / float(len(records))) if records else 1.0
    return docs, df, avg_dl


def _bm25_idf(n_docs: int, doc_freq: int) -> float:
    return math.log(1.0 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))


def _score_corpus(
    root: Path,
    records: List[Dict[str, Any]],
    qinfo: Dict[str, Any],
    top_files: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], int]:
    """Score all files & symbols using BM25 + Semantic Concepts + Trigram Fuzzy + Docstrings."""
    n_docs = len(records)
    if n_docs == 0:
        return [], [], 0

    docs, df, avg_dl = _build_corpus_docs(records)
    terms: List[str] = qinfo["terms"]
    exact_set: Set[str] = qinfo["exact_set"]
    compound_exacts: Set[str] = qinfo["compound_exacts"]
    wants_tests: bool = qinfo["wants_tests"]
    wants_docs: bool = qinfo["wants_docs"]

    idf_map: Dict[str, float] = {t: _bm25_idf(n_docs, df.get(t, 0)) for t in terms}

    # Build secondary semantic + trigram fuzzy expansion maps (strictly < 1.0 exact weight)
    sem_weights, sem_sources = _expand_semantic_with_sources(terms)
    corpus_vocab: Set[str] = set(df.keys())
    fuzzy_weights, fuzzy_sources = _find_vocab_fuzzy_matches(terms, corpus_vocab)

    # Merge secondary channels, keeping the stronger weight per expanded token
    expanded_weights: Dict[str, float] = dict(sem_weights)
    expanded_sources: Dict[str, Set[str]] = {k: set(v) for k, v in sem_sources.items()}
    for ft, fw in fuzzy_weights.items():
        if ft in qinfo["term_set"]:
            continue
        if fw > expanded_weights.get(ft, 0.0):
            expanded_weights[ft] = fw
        if ft not in expanded_sources:
            expanded_sources[ft] = set()
        expanded_sources[ft].update(fuzzy_sources.get(ft, ()))

    # Precompute IDF for expanded terms present in corpus (plus modest default for docstring hits)
    exp_idf_map: Dict[str, float] = {
        et: _bm25_idf(n_docs, df.get(et, 0)) for et in expanded_weights
    }
    # Pre-filter to expanded terms actually appearing in the structural corpus for fast inner loops
    active_exp_terms: Dict[str, float] = {
        et: w for et, w in expanded_weights.items() if et in df
    }

    k1 = 1.5
    b = 0.75

    file_results: Dict[str, Dict[str, Any]] = {}
    all_sym_hits: List[Dict[str, Any]] = []

    for rel, doc in docs.items():
        rec = doc["rec"]
        bag: Counter = doc["bag"]
        dl = doc["doc_len"]

        # 1) File-level BM25 across structured bag (exact lexical primary channel)
        bm25 = 0.0
        matched_file_terms: Set[str] = set()
        for t in terms:
            tf = bag.get(t, 0)
            if tf > 0:
                matched_file_terms.add(t)
                denom = tf + k1 * (1.0 - b + b * (dl / avg_dl))
                bm25 += idf_map[t] * ((tf * (k1 + 1.0)) / denom)

        # 1b) File-level semantic & trigram fuzzy BM25 (strictly secondary, per-concept capped)
        sem_bm25_by_src: Dict[str, float] = defaultdict(float)
        matched_sem_concepts: Set[str] = set()
        if active_exp_terms:
            for et in bag:
                w = active_exp_terms.get(et)
                if w is None:
                    continue
                tf = bag[et]
                denom = tf + k1 * (1.0 - b + b * (dl / avg_dl))
                contrib = w * exp_idf_map[et] * ((tf * (k1 + 1.0)) / denom)
                for src in expanded_sources.get(et, ()):
                    if src not in matched_file_terms:
                        matched_sem_concepts.add(src)
                        sem_bm25_by_src[src] += contrib
        sem_bm25 = sum(min(2.6, v) for v in sem_bm25_by_src.values())

        # 2) Path / filename match (exact primary + semantic/fuzzy secondary)
        path_score = 0.0
        if (
            doc["path_lower"] in exact_set
            or doc["name_lower"] in exact_set
            or doc["stem_lower"] in exact_set
        ):
            path_score += 16.0
        else:
            for ex in compound_exacts:
                if ex in doc["path_lower"]:
                    path_score += 7.0
                    break
        for t in terms:
            if t in doc["path_toks"]:
                path_score += 3.2 * idf_map[t]

        sem_path_by_src: Dict[str, float] = defaultdict(float)
        if active_exp_terms:
            for pt in doc["path_toks"]:
                w = active_exp_terms.get(pt)
                if w is None:
                    continue
                p_contrib = 2.0 * w * exp_idf_map[pt]
                for src in expanded_sources.get(pt, ()):
                    if src not in matched_file_terms:
                        matched_sem_concepts.add(src)
                        sem_path_by_src[src] += p_contrib
        sem_path_score = sum(min(2.8, v) for v in sem_path_by_src.values())
        path_score += sem_path_score

        # 3) Score every symbol in this file
        file_sym_hits: List[Dict[str, Any]] = []
        for entry in doc["sym_entries"]:
            sym = entry["sym"]
            n_low = entry["name_lower"]
            q_low = entry["qual_lower"]
            n_toks = entry["name_toks"]
            s_toks = entry["sig_toks"]

            s_score = 0.0
            exact_hit = False
            if q_low in exact_set or n_low in exact_set:
                s_score += 18.0
                exact_hit = True
            else:
                for ex in compound_exacts:
                    if ex in q_low or ex in n_low:
                        s_score += 9.0
                        exact_hit = True
                        break

            matched_name_terms: Set[str] = set()
            for t in terms:
                if t in n_toks:
                    s_score += 4.5 * idf_map[t]
                    matched_name_terms.add(t)
                elif t in s_toks:
                    s_score += 1.4 * idf_map[t]

            if len(matched_name_terms) >= 2:
                s_score += 3.0 * (len(matched_name_terms) ** 1.35)

            # Secondary semantic & trigram fuzzy symbol matching (capped per concept)
            if active_exp_terms:
                sym_sem_by_src: Dict[str, float] = defaultdict(float)
                sym_sem_concepts: Set[str] = set()
                for nt in n_toks:
                    w = active_exp_terms.get(nt)
                    if w is None:
                        continue
                    c_val = 2.8 * w * exp_idf_map[nt]
                    for src in expanded_sources.get(nt, ()):
                        if src not in matched_name_terms:
                            sym_sem_concepts.add(src)
                            sym_sem_by_src[src] += c_val
                for st in s_toks:
                    if st in n_toks:
                        continue
                    w = active_exp_terms.get(st)
                    if w is None:
                        continue
                    c_val = 0.9 * w * exp_idf_map[st]
                    for src in expanded_sources.get(st, ()):
                        if src not in matched_name_terms:
                            sym_sem_concepts.add(src)
                            sym_sem_by_src[src] += c_val
                if sym_sem_by_src:
                    s_score += sum(min(3.2, v) for v in sym_sem_by_src.values())
                    total_sym_concepts = len(matched_name_terms | sym_sem_concepts)
                    if len(sym_sem_concepts) >= 2 or (matched_name_terms and sym_sem_concepts):
                        s_score += 1.8 * total_sym_concepts

            if s_score > 0.0:
                # Mild path alignment boost so symbols in the right module win ties
                if path_score > 0.0:
                    s_score += min(4.0, path_score * 0.22)
                # Slight preference for functions/classes/methods over 1-line constants unless exact
                kind = sym.get("kind", "")
                if kind == "const" and not exact_hit:
                    s_score *= 0.80
                if kind == "section" and not wants_docs:
                    s_score *= 0.72
                if _TEST_FILE_RE.search(rel) and not wants_tests:
                    s_score *= 0.65

                hit = {
                    "path": rel,
                    "rec": rec,
                    "sym": sym,
                    "score": round(s_score, 2),
                    "exact": exact_hit,
                }
                file_sym_hits.append(hit)
                all_sym_hits.append(hit)

        file_sym_hits.sort(key=lambda h: (-h["score"], h["sym"].get("start", 0)))

        # 4) Combine file score
        sym_boost = 0.0
        if file_sym_hits:
            sym_boost += 0.85 * file_sym_hits[0]["score"]
            for h in file_sym_hits[1:3]:
                sym_boost += 0.25 * h["score"]

        coverage = (len(matched_file_terms) / float(len(terms))) if terms else 0.0
        cov_boost = 6.0 * coverage if matched_file_terms else 0.0

        # Concept-convergence boost when semantic/fuzzy hits cover multiple distinct query concepts
        all_concepts = matched_file_terms | matched_sem_concepts
        sem_cov_boost = 0.0
        if matched_sem_concepts and terms:
            sem_only_cov = len(matched_sem_concepts) / float(len(terms))
            sem_cov_boost = 2.6 * sem_only_cov
            if len(all_concepts) >= 2 and not matched_file_terms:
                sem_cov_boost += 1.6 * len(all_concepts)

        total_score = bm25 * 2.2 + sem_bm25 * 1.15 + path_score + sym_boost + cov_boost + sem_cov_boost
        if total_score > 0.0:
            total_score += min(2.0, rec.get("fan_in", 0) * 0.25)

        if _TEST_FILE_RE.search(rel) and not wants_tests:
            total_score *= 0.65
        if rec.get("lang") == "markdown" and not wants_docs:
            total_score *= 0.72

        file_results[rel] = {
            "path": rel,
            "rec": rec,
            "score": round(total_score, 2),
            "sym_hits": file_sym_hits,
            "content_hits": 0,
            "exact_hits": len(matched_file_terms),
        }

    # 4b) Lightweight docstring & header-comment scoring pass (first ~2KB per candidate)
    ranked_prelim = sorted(
        file_results.values(),
        key=lambda x: (-x["score"], -x["rec"].get("score", 0.0), x["path"]),
    )
    doc_candidates = [
        item for item in ranked_prelim
        if item["rec"].get("size", item["rec"].get("chars", 0)) <= 256 * 1024
        and item["rec"].get("lang") != "markdown"
    ]
    if n_docs > 80:
        doc_candidates = doc_candidates[:60]

    for item in doc_candidates:
        rel = item["path"]
        rec = item["rec"]
        head_text = _read_head_safe((root / rel).resolve(), max_bytes=2048)
        if not head_text:
            continue
        doc_toks = _extract_doc_tokens_from_text(head_text, rec.get("lang", ""), head_only=True)
        if not doc_toks:
            continue

        doc_bonus = 0.0
        doc_exact_hits = 0
        for t in terms:
            if t in doc_toks:
                doc_exact_hits += 1
                doc_bonus += 2.2 * idf_map.get(t, 1.0)
        if expanded_weights:
            doc_sem_by_src: Dict[str, float] = defaultdict(float)
            for dt in doc_toks:
                w = expanded_weights.get(dt)
                if w is None:
                    continue
                d_idf = exp_idf_map.get(dt, 1.0)
                for src in expanded_sources.get(dt, ()):
                    doc_sem_by_src[src] += 1.2 * w * d_idf
            doc_bonus += sum(min(2.0, v) for v in doc_sem_by_src.values())

        if doc_bonus > 0.0:
            doc_bonus = min(6.5, doc_bonus)
            if _TEST_FILE_RE.search(rel) and not wants_tests:
                doc_bonus *= 0.65
            item["score"] = round(item["score"] + doc_bonus, 2)

    # 5) Lightweight content scan bonus ONLY if structural scores are sparse
    ranked_prelim = sorted(
        file_results.values(),
        key=lambda x: (-x["score"], -x["rec"].get("score", 0.0), x["path"]),
    )
    strong_count = sum(1 for item in ranked_prelim if item["score"] >= 6.0)
    top_score = ranked_prelim[0]["score"] if ranked_prelim else 0.0
    content_scanned = 0

    if strong_count < max(2, top_files // 2) or top_score < 10.0:
        # Select up to 40 fast candidates (skip huge files > 256 KB)
        candidates = [
            item for item in ranked_prelim
            if item["rec"].get("size", item["rec"].get("chars", 0)) <= 256 * 1024
        ][:40]
        raw_phrase = qinfo["raw"].strip().lower()
        term_res = [re.compile(r"\b" + re.escape(t) + r"\b", re.IGNORECASE) for t in terms if len(t) >= 2]
        exact_res = [re.compile(re.escape(e), re.IGNORECASE) for e in compound_exacts]

        # Top semantic terms for sparse content fallback (capped to keep scan ultra-fast)
        top_sem_pairs = sorted(
            expanded_weights.items(), key=lambda kv: (-kv[1], kv[0])
        )[:18]
        sem_res = [
            (st, w, re.compile(r"\b" + re.escape(st) + r"\b", re.IGNORECASE))
            for st, w in top_sem_pairs
            if len(st) >= 3
        ]

        for item in candidates:
            rel = item["path"]
            full_path = (root / rel).resolve()
            text = vc.read_text_safe(full_path, max_bytes=256 * 1024)
            if not text:
                continue
            content_scanned += 1
            text_low = text.lower()

            bonus = 0.0
            first_match_pos = -1

            if len(raw_phrase) >= 5 and raw_phrase in text_low:
                bonus += 10.0
                first_match_pos = text_low.find(raw_phrase)

            for er in exact_res:
                m = er.search(text)
                if m:
                    bonus += 6.0
                    if first_match_pos < 0:
                        first_match_pos = m.start()

            matched_content_terms = 0
            for idx_t, tr in enumerate(term_res):
                matches = tr.findall(text)
                if matches:
                    matched_content_terms += 1
                    t = terms[idx_t]
                    bonus += min(3.5, (1.0 + math.log(1.0 + len(matches))) * idf_map.get(t, 1.0))
                    if first_match_pos < 0:
                        m = tr.search(text)
                        if m:
                            first_match_pos = m.start()

            # Secondary semantic content scan (strictly capped below exact matches)
            if sem_res:
                sem_content_by_src: Dict[str, float] = defaultdict(float)
                for st, w, sr in sem_res:
                    m = sr.search(text)
                    if m:
                        c_val = min(1.8, 1.4 * w * exp_idf_map.get(st, 1.0))
                        for src in expanded_sources.get(st, ()):
                            sem_content_by_src[src] += c_val
                        if first_match_pos < 0:
                            first_match_pos = m.start()
                if sem_content_by_src:
                    bonus += min(5.5, sum(min(2.2, v) for v in sem_content_by_src.values()))

            # Deeper docstring/comment recall across full candidate file
            if len(text) > 2048 and item["rec"].get("lang") != "markdown":
                full_doc_toks = _extract_doc_tokens_from_text(
                    text, item["rec"].get("lang", ""), head_only=False
                )
                if full_doc_toks:
                    deep_doc_bonus = 0.0
                    for t in terms:
                        if t in full_doc_toks:
                            deep_doc_bonus += 1.4 * idf_map.get(t, 1.0)
                    bonus += min(3.5, deep_doc_bonus)

            if bonus <= 0.0:
                continue

            if matched_content_terms >= 2:
                bonus += 2.0 * matched_content_terms
            capped_bonus = min(14.0, bonus)
            if _TEST_FILE_RE.search(rel) and not wants_tests:
                capped_bonus *= 0.65
            if item["rec"].get("lang") == "markdown" and not wants_docs:
                capped_bonus *= 0.72

            item["score"] = round(item["score"] + capped_bonus, 2)
            item["content_hits"] = matched_content_terms

            # If this file had no strong symbol hits, surface the enclosing symbol of the first match
            if first_match_pos >= 0 and (not item["sym_hits"] or item["sym_hits"][0]["score"] < 4.0):
                match_ln = text.count("\n", 0, first_match_pos) + 1
                enclosing = _find_enclosing_symbol(item["rec"].get("symbols", []), match_ln)
                if enclosing is not None:
                    enc_hit = {
                        "path": rel,
                        "rec": item["rec"],
                        "sym": enclosing,
                        "score": round(capped_bonus * 0.85, 2),
                        "exact": False,
                    }
                    item["sym_hits"].append(enc_hit)
                    item["sym_hits"].sort(key=lambda h: (-h["score"], h["sym"].get("start", 0)))
                    all_sym_hits.append(enc_hit)

    ranked_files = sorted(
        file_results.values(),
        key=lambda x: (-x["score"], -x["rec"].get("score", 0.0), x["path"]),
    )
    all_sym_hits.sort(key=lambda h: (-h["score"], h["path"], h["sym"].get("start", 0)))
    return ranked_files, all_sym_hits, content_scanned


def _find_enclosing_symbol(symbols: List[Dict[str, Any]], line_no: int) -> Optional[Dict[str, Any]]:
    """Return the innermost symbol containing line_no, if any."""
    best: Optional[Dict[str, Any]] = None
    best_span = 10 ** 9
    for sym in _flatten_symbols_with_parent(symbols):
        s = int(sym.get("start", 0))
        e = int(sym.get("end", s))
        if s <= line_no <= e:
            span = e - s
            if span < best_span:
                best = sym
                best_span = span
    return best


# ---------------------------------------------------------------------------
# Slice Selection & Formatting Helpers
# ---------------------------------------------------------------------------

def _select_slices(
    all_sym_hits: List[Dict[str, Any]],
    top_slices: int,
) -> List[Dict[str, Any]]:
    """Select non-overlapping high-scoring symbol slices with gentle cross-file diversity."""
    if top_slices <= 0 or not all_sym_hits:
        return []

    # Deduplicate exact (path, start, end) candidates keeping highest score
    dedup: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
    for h in all_sym_hits:
        sym = h["sym"]
        key = (h["path"], int(sym.get("start", 0)), int(sym.get("end", 0)))
        if key not in dedup or h["score"] > dedup[key]["score"]:
            dedup[key] = h

    pool = list(dedup.values())
    chosen: List[Dict[str, Any]] = []
    per_file_count: Counter = Counter()
    chosen_spans: Dict[str, List[Tuple[int, int]]] = defaultdict(list)

    while pool and len(chosen) < top_slices:
        best_idx = -1
        best_eff = -1.0
        for idx, cand in enumerate(pool):
            rel = cand["path"]
            sym = cand["sym"]
            s = int(sym.get("start", 0))
            e = int(sym.get("end", s))

            # Skip overlapping spans in the same file
            overlaps = False
            for cs, ce in chosen_spans[rel]:
                if not (e < cs or s > ce):
                    overlaps = True
                    break
            if overlaps:
                continue

            # Soft diversity decay for repeated slices in the same file
            cnt = per_file_count[rel]
            decay = 1.0 if cnt == 0 else (0.85 if cnt == 1 else (0.70 if cnt == 2 else 0.50))
            # Slightly prefer leaf methods/functions over huge container classes when both match
            span_len = max(1, e - s + 1)
            size_factor = 0.88 if (sym.get("kind") == "class" and span_len > 90 and not cand.get("exact")) else 1.0
            eff = cand["score"] * decay * size_factor

            if eff > best_eff:
                best_eff = eff
                best_idx = idx

        if best_idx < 0:
            break
        pick = pool.pop(best_idx)
        chosen.append(pick)
        rel = pick["path"]
        sym = pick["sym"]
        per_file_count[rel] += 1
        chosen_spans[rel].append((int(sym.get("start", 0)), int(sym.get("end", 0))))

    return chosen


def _load_state_snippet(repo_root: Path, max_tokens: int = 150) -> str:
    """Load a compact snippet of .vibe/STATE.md capped at ~max_tokens."""
    state_file = repo_root / ".vibe" / "STATE.md"
    if not state_file.is_file():
        return ""
    text = vc.read_text_safe(state_file, max_bytes=32 * 1024)
    if not text:
        return ""

    kept: List[str] = []
    used_toks = 0
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        ltok = vc.estimate_tokens(line) + 1
        if used_toks + ltok > max_tokens and kept:
            kept.append("... (STATE.md truncated; run vibe_state.py show)")
            break
        kept.append(line)
        used_toks += ltok
    return "\n".join(kept)


def _format_dep_list(paths: List[str], limit: int = 5) -> str:
    if not paths:
        return ""
    shown = paths[:limit]
    extra = " (+{})".format(len(paths) - limit) if len(paths) > limit else ""
    return ", ".join(shown) + extra


def _format_file_entry(
    rank: int,
    item: Dict[str, Any],
    imports_map: Dict[str, List[str]],
    callers_map: Dict[str, List[str]],
    max_syms: int = 5,
) -> str:
    rec = item["rec"]
    rel = item["path"]
    tags: List[str] = ["score {:.1f}".format(item["score"])]
    if rec.get("fan_in", 0) >= 2:
        tags.append("hub <-{}".format(rec["fan_in"]))
    lines_out = ["{}. {} ({}L) [{}]".format(rank, rel, rec.get("lines", 0), " | ".join(tags))]

    deps = imports_map.get(rel, [])
    callers = callers_map.get(rel, [])
    dep_parts: List[str] = []
    if deps:
        dep_parts.append("-> " + _format_dep_list(deps, limit=4))
    if callers:
        dep_parts.append("<- " + _format_dep_list(callers, limit=4))
    if dep_parts:
        lines_out.append("   " + " | ".join(dep_parts))

    # Show top matched symbols first, then pad with key file symbols if needed
    sym_strs: List[str] = []
    seen_sym_keys: Set[Tuple[str, int]] = set()
    for h in item["sym_hits"][:max_syms]:
        s = h["sym"]
        key = (s.get("qualname") or s.get("name", ""), int(s.get("start", 0)))
        if key in seen_sym_keys:
            continue
        seen_sym_keys.add(key)
        sym_strs.append(_compact_sym(s))

    if len(sym_strs) < 3:
        for s in rec.get("symbols", []):
            key = (s.get("qualname") or s.get("name", ""), int(s.get("start", 0)))
            if key in seen_sym_keys:
                continue
            seen_sym_keys.add(key)
            sym_strs.append(_compact_sym(s))
            if len(sym_strs) >= min(max_syms, 4):
                break

    if sym_strs:
        lines_out.append("   syms: " + ", ".join(sym_strs))
    elif rec.get("summary_note"):
        lines_out.append("   note: " + rec["summary_note"])

    return "\n".join(lines_out)


def _compact_sym(sym: Dict[str, Any]) -> str:
    kind = sym.get("kind", "")
    name = sym.get("qualname") or sym.get("name", "")
    sig = sym.get("signature", "")
    if len(sig) > 36:
        sig = sig[:33] + "..."
    start = int(sym.get("start", 0))
    end = int(sym.get("end", start))
    span = "[L{}-{}]".format(start, end) if end > start else "[L{}]".format(start)
    prefix = (kind + " ") if kind in ("class", "interface", "struct", "trait", "enum") else ""
    return "{}{}{} {}".format(prefix, name, sig, span)


def _compute_1hop_neighbors(
    top_items: List[Dict[str, Any]],
    by_path: Dict[str, Dict[str, Any]],
    imports_map: Dict[str, List[str]],
    callers_map: Dict[str, List[str]],
    score_by_path: Dict[str, float],
    max_neighbors: int = 4,
) -> List[Tuple[str, str, Dict[str, Any]]]:
    """Identify highest-value 1-hop dependency/caller neighbors outside top_items."""
    top_set = {it["path"] for it in top_items}
    relations: Dict[str, List[str]] = defaultdict(list)
    degree: Counter = Counter()

    for it in top_items:
        p = it["path"]
        for dep in imports_map.get(p, []):
            if dep not in top_set and dep in by_path:
                relations[dep].append("imported by " + Path(p).name)
                degree[dep] += 2
        for caller in callers_map.get(p, []):
            if caller not in top_set and caller in by_path:
                relations[caller].append("imports " + Path(p).name)
                degree[caller] += 1

    ranked = sorted(
        relations.keys(),
        key=lambda np: (
            -degree[np],
            -score_by_path.get(np, 0.0),
            -by_path[np].get("fan_in", 0),
            np,
        ),
    )

    out: List[Tuple[str, str, Dict[str, Any]]] = []
    for np in ranked[:max_neighbors]:
        rels = list(dict.fromkeys(relations[np]))[:2]
        out.append((np, "; ".join(rels), by_path[np]))
    return out


def _render_slice_block(
    root: Path,
    pick: Dict[str, Any],
    file_cache: Dict[str, Tuple[str, List[str]]],
    include_imports: bool,
    emitted_imports: Set[str],
    pad: int,
    max_lines: int,
) -> Optional[str]:
    """Render a single surgical symbol slice with exact 1-indexed line numbers."""
    rel = pick["path"]
    sym = pick["sym"]
    if rel not in file_cache:
        full_path = (root / rel).resolve()
        text = vc.read_text_safe(full_path)
        if text is None:
            return None
        file_cache[rel] = (text, text.splitlines())

    text, lines = file_cache[rel]
    if not lines:
        return None

    start = max(1, int(sym.get("start", 1)))
    end = min(len(lines), int(sym.get("end", start)))
    s_pad = max(1, start - pad)
    e_pad = min(len(lines), end + pad)

    qual = sym.get("qualname") or sym.get("name", "?")
    header = "=== {}::{} [L{}-{}] ===".format(rel, qual, start, end)
    out_lines: List[str] = [header]

    if include_imports and rel not in emitted_imports:
        full_path = (root / rel).resolve()
        imp_pairs = vs.extract_import_lines(full_path, text, lines, max_import_lines=16)
        emitted_imports.add(rel)
        if imp_pairs:
            # Exclude import lines that already fall inside the slice span
            filtered_imp = [(ln, txt) for ln, txt in imp_pairs if ln < s_pad or ln > e_pad]
            if filtered_imp:
                out_lines.append("# imports")
                out_lines.extend(vs._format_numbered(filtered_imp, max_lines=16))
                out_lines.append("# ...")

    pairs = vc.safe_slice_lines(lines, s_pad, e_pad)
    out_lines.extend(vs._format_numbered(pairs, max_lines=max_lines))
    return "\n".join(out_lines)


# ---------------------------------------------------------------------------
# Context Pack Assembly (Strictly Budgeted)
# ---------------------------------------------------------------------------

def build_context_pack(
    query: str,
    target_dir: Path,
    repo_root: Path,
    budget: int = 1800,
    top_files: int = 6,
    top_slices: int = 4,
    with_imports: bool = False,
    no_state: bool = False,
    no_memory: bool = False,
    pad: int = 2,
    persist_index: bool = True,
) -> Tuple[str, Dict[str, Any]]:
    """Build the complete token-budgeted Context Pack and return (output_text, metadata)."""
    records, _dep_graph, idx_meta = vm.load_or_build_index(
        target_dir,
        persist=persist_index,
        index_root=repo_root,
    )
    if not records:
        empty_msg = '# CONTEXT PACK: "{}" ({} | 0 files indexed)\n(no source files found)'.format(
            query, target_dir.name
        )
        return empty_msg, {
            "raw_chars": 0,
            "idx_meta": idx_meta,
            "shown_files": 0,
            "shown_slices": 0,
            "content_scanned": 0,
            "recalled_lessons": 0,
        }

    imports_map, callers_map = vm.build_dep_graph(records)
    by_path = {r["path"]: r for r in records}
    qinfo = parse_query(query)

    ranked_files, all_sym_hits, content_scanned = _score_corpus(
        target_dir, records, qinfo, top_files=top_files
    )
    score_by_path = {it["path"]: it["score"] for it in ranked_files}

    positive_files = [it for it in ranked_files if it["score"] > 0.0]
    if positive_files:
        chosen_files = positive_files[:top_files]
    else:
        chosen_files = ranked_files[: min(top_files, 3)]

    chosen_slices = _select_slices(all_sym_hits, top_slices=top_slices)
    neighbors = _compute_1hop_neighbors(
        chosen_files, by_path, imports_map, callers_map, score_by_path, max_neighbors=4
    )

    budget = max(300, budget)
    footer_reserve = 28
    avail = max(250, budget - footer_reserve)

    sections: List[str] = []
    used_tokens = 0

    def _append_section(block: str) -> None:
        nonlocal used_tokens
        sections.append(block)
        used_tokens += vc.estimate_tokens(block) + 1

    # 1) Header
    header = '# CONTEXT PACK: "{}" ({} | {} files indexed)'.format(
        query, target_dir.name, len(records)
    )
    _append_section(header)

    # 2) Active .vibe/STATE.md snippet (if present and not --no-state)
    if not no_state:
        state_cap = min(150, max(60, int(avail * 0.12)))
        state_snip = _load_state_snippet(repo_root, max_tokens=state_cap)
        if state_snip:
            _append_section("## Active State\n" + state_snip)

    # 2b) Recalled Lessons & Invariants (if present and not --no-memory)
    recalled_count = 0
    if not no_memory:
        try:
            import vibe_memory as vmem  # noqa: E402
            mem_cap = min(140, max(50, int(avail * 0.12)))
            recalled = vmem.recall_lessons(query, repo_root, limit=3, budget=mem_cap)
            if recalled:
                mem_txt = vmem.format_recalled_lessons(recalled, budget=mem_cap)
                if mem_txt:
                    _append_section("## Recalled Lessons & Invariants\n" + mem_txt)
                    recalled_count = len(recalled)
        except Exception:
            pass

    # 3) Ranked Files & 1-Hop Neighbors (cap at ~42% of remaining budget when slices exist)
    rem_after_state = max(120, avail - used_tokens)
    files_budget = int(rem_after_state * (0.44 if chosen_slices else 0.92))
    file_lines: List[str] = ["## Ranked Files & 1-Hop Neighbors"]
    files_used = vc.estimate_tokens(file_lines[0]) + 1
    shown_files = 0

    if not positive_files:
        file_lines.append("(no direct keyword matches; showing top architectural entry files)")

    for rank, item in enumerate(chosen_files, start=1):
        entry_txt = _format_file_entry(rank, item, imports_map, callers_map, max_syms=5)
        etok = vc.estimate_tokens(entry_txt) + 1
        if shown_files >= 2 and files_used + etok > files_budget:
            # Retry ultra-compact single-line summary
            compact = "{}. {} ({}L) [score {:.1f}]".format(
                rank, item["path"], item["rec"].get("lines", 0), item["score"]
            )
            ctok = vc.estimate_tokens(compact) + 1
            if files_used + ctok <= files_budget:
                file_lines.append(compact)
                files_used += ctok
                shown_files += 1
            else:
                break
        else:
            file_lines.append(entry_txt)
            files_used += etok
            shown_files += 1

    # Add 1-hop neighbors if budget allows
    if neighbors and files_used + 24 <= files_budget:
        nbr_lines: List[str] = []
        for np, rel_desc, nrec in neighbors:
            top_n_syms = [
                s.get("name", "") for s in nrec.get("symbols", [])[:4] if s.get("name")
            ]
            sym_tail = " — " + ", ".join(top_n_syms) if top_n_syms else ""
            line = "  ~ {} ({}L) [{}]{}".format(np, nrec.get("lines", 0), rel_desc, sym_tail)
            ltok = vc.estimate_tokens(line) + 1
            if files_used + ltok > files_budget:
                break
            nbr_lines.append(line)
            files_used += ltok
        if nbr_lines:
            file_lines.append("1-hop neighbors:")
            file_lines.extend(nbr_lines)

    _append_section("\n".join(file_lines))

    # 4) Surgical Slices (strictly within remaining budget)
    top2_paths = {it["path"] for it in chosen_files[:2]}
    file_cache: Dict[str, Tuple[str, List[str]]] = {}
    emitted_imports: Set[str] = set()
    slice_blocks: List[str] = []
    omitted_pointers: List[str] = []
    shown_slices = 0

    if chosen_slices:
        slice_header = "## Surgical Slices"
        header_tok = vc.estimate_tokens(slice_header) + 1
        slices_used = header_tok
        slices_budget = max(80, avail - used_tokens)

        for idx_s, pick in enumerate(chosen_slices):
            remaining_count = len(chosen_slices) - idx_s
            rem_tok = slices_budget - slices_used
            if rem_tok < 45:
                sym = pick["sym"]
                omitted_pointers.append(
                    "{}::{} [L{}-{}]".format(
                        pick["path"],
                        sym.get("qualname") or sym.get("name", "?"),
                        sym.get("start", 0),
                        sym.get("end", 0),
                    )
                )
                continue

            # Allocate fair share of remaining tokens to this slice
            fair_tok = max(65, int(rem_tok / float(remaining_count) * 1.15))
            fair_tok = min(fair_tok, rem_tok)
            want_imp = bool(with_imports or (pick["path"] in top2_paths))
            # Disable imports on a slice if its token share is very tight
            if want_imp and fair_tok < 110 and not with_imports:
                want_imp = False

            max_lines = max(10, min(90, int(fair_tok * 3.7 / 44.0)))
            block = _render_slice_block(
                target_dir,
                pick,
                file_cache,
                include_imports=want_imp,
                emitted_imports=emitted_imports,
                pad=pad,
                max_lines=max_lines,
            )
            if not block:
                continue

            btok = vc.estimate_tokens(block) + 1
            # Tighten max_lines if the rendered slice exceeded remaining budget
            attempts = 0
            while btok > rem_tok and max_lines > 8 and attempts < 4:
                ratio = max(0.35, (rem_tok - 12) / float(max(1, btok)))
                max_lines = max(8, int(max_lines * ratio))
                # If we already marked imports emitted on first attempt, don't duplicate
                block = _render_slice_block(
                    target_dir,
                    pick,
                    file_cache,
                    include_imports=False,
                    emitted_imports=emitted_imports,
                    pad=1,
                    max_lines=max_lines,
                )
                if not block:
                    break
                btok = vc.estimate_tokens(block) + 1
                attempts += 1

            if block and (slices_used + btok <= slices_budget or shown_slices == 0):
                slice_blocks.append(block)
                slices_used += btok
                shown_slices += 1
            else:
                sym = pick["sym"]
                omitted_pointers.append(
                    "{}::{} [L{}-{}]".format(
                        pick["path"],
                        sym.get("qualname") or sym.get("name", "?"),
                        sym.get("start", 0),
                        sym.get("end", 0),
                    )
                )

        if slice_blocks:
            body = [slice_header] + slice_blocks
            if omitted_pointers:
                body.append(
                    "... omitted for budget (slice with vibe_slice.py): "
                    + ", ".join(omitted_pointers)
                )
            _append_section("\n".join(body))

    out_text = "\n".join(sections)
    meta: Dict[str, Any] = {
        "raw_chars": int(idx_meta["raw_chars"]),
        "idx_meta": idx_meta,
        "shown_files": shown_files,
        "shown_slices": shown_slices,
        "content_scanned": content_scanned,
        "recalled_lessons": recalled_count,
    }
    return out_text, meta


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vibe_context.py",
        description="1-shot task Context Pack builder (BM25 + AST + 1-hop dependency graph).",
    )
    p.add_argument("query", help="Natural-language task description or symbol/keyword query")
    p.add_argument("path", nargs="?", default=".", help="Directory or repository root (default: .)")
    p.add_argument("--budget", type=int, default=1800, help="Strict output token budget (default: 1800)")
    p.add_argument("--top-files", type=int, default=6, help="Max ranked files to include (default: 6)")
    p.add_argument("--top-slices", type=int, default=4, help="Max surgical symbol slices to extract (default: 4)")
    p.add_argument(
        "--with-imports",
        action="store_true",
        help="Include file import headers for all sliced files (top 2 files include them automatically)",
    )
    p.add_argument("--no-state", action="store_true", help="Omit active .vibe/STATE.md snippet")
    p.add_argument(
        "--no-memory",
        action="store_true",
        help="Omit recalled lessons & invariants from .vibe/LESSONS.jsonl",
    )
    p.add_argument("--no-telemetry", action="store_true", help="Skip persisting token-savings telemetry")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    query = args.query.strip()
    if not query:
        print("Error: query must not be empty.", file=sys.stderr)
        return 2

    raw_target = Path(args.path).resolve()
    if not raw_target.exists():
        print("Error: path does not exist: {}".format(args.path), file=sys.stderr)
        return 2
    is_explicit_dir = raw_target.is_dir()
    target_dir = raw_target if is_explicit_dir else raw_target.parent

    cand_root = vc.find_repo_root(target_dir)
    if cand_root != target_dir:
        _strong_markers = (
            ".git",
            "package.json",
            "pyproject.toml",
            "setup.py",
            "Cargo.toml",
            "go.mod",
            "pubspec.yaml",
            "pom.xml",
            "build.gradle",
            "composer.json",
            "Gemfile",
        )
        has_strong = any((cand_root / m).exists() for m in _strong_markers)
        try:
            is_home = cand_root == Path.home().resolve()
        except Exception:
            is_home = False
        if (cand_root / ".git").exists():
            target_root = cand_root
        elif has_strong and not is_home:
            target_root = cand_root
        elif not is_explicit_dir and (cand_root / ".vibe").exists() and not is_home:
            target_root = cand_root
        else:
            target_root = target_dir
    else:
        target_root = target_dir

    out_text, meta = build_context_pack(
        query=query,
        target_dir=target_dir,
        repo_root=target_root,
        budget=args.budget,
        top_files=max(1, args.top_files),
        top_slices=max(0, args.top_slices),
        with_imports=args.with_imports,
        no_state=args.no_state,
        no_memory=args.no_memory,
        persist_index=True,
    )

    stats = vc.record_telemetry(
        "vibe_context",
        meta["raw_chars"],
        len(out_text),
        root=target_root,
        detail=query,
        persist=not args.no_telemetry,
    )

    idx_m = meta["idx_meta"]
    extra = "{}f/{}s | idx {}c/{}p".format(
        meta["shown_files"],
        meta["shown_slices"],
        idx_m.get("cached", 0),
        idx_m.get("parsed", 0),
    )
    print(out_text)
    print(vc.format_savings_footer(stats, extra=extra))
    return 0


if __name__ == "__main__":
    sys.exit(main())
