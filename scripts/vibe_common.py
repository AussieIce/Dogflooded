#!/usr/bin/env python3
"""Shared utilities for Vibe Overdrive token-compression and code-intelligence scripts.

Strictly Python 3.8+ compatible, zero external dependencies, Windows & Unix safe.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

# Directories pruned immediately during os.walk (never descended into).
IGNORED_DIRS: Set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".vibe",
    "node_modules",
    "bower_components",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".astro",
    ".turbo",
    ".vercel",
    ".netlify",
    ".output",
    "dist",
    "build",
    "out",
    "target",
    "bin",
    "obj",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".eggs",
    ".venv",
    "venv",
    "env",
    ".env",
    "virtualenv",
    "site-packages",
    "coverage",
    "htmlcov",
    ".nyc_output",
    ".cache",
    ".parcel-cache",
    ".gradle",
    ".dart_tool",
    ".pub-cache",
    "Pods",
    "DerivedData",
    "vendor",
    "third_party",
    ".idea",
    ".vscode",
    ".vs",
    "storybook-static",
    "playwright-report",
    "test-results",
}

# Lockfiles and auto-generated huge manifests excluded from code indexing by default.
IGNORED_FILENAMES: Set[str] = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lockb",
    "bun.lock",
    "Cargo.lock",
    "poetry.lock",
    "Pipfile.lock",
    "uv.lock",
    "composer.lock",
    "Gemfile.lock",
    "pubspec.lock",
    "go.sum",
    "flake.lock",
    ".DS_Store",
    "Thumbs.db",
    ".env",
    "id_rsa",
    "id_ed25519",
    ".npmrc",
    ".pypirc",
}

SECRET_EXTS: Set[str] = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"}
SAFE_ENV_NAMES: Set[str] = {".env.example", ".env.sample", ".env.template", ".env.dist"}

# Binary, media, archive, and compiled extensions excluded from text analysis.
IGNORED_EXTS: Set[str] = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff", ".psd", ".ai",
    ".mp3", ".mp4", ".wav", ".ogg", ".webm", ".avi", ".mov", ".flac",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".exe", ".dll", ".so", ".dylib", ".lib", ".a", ".o", ".obj", ".class", ".jar", ".war",
    ".pyc", ".pyo", ".pyd", ".wasm", ".bin", ".dat", ".db", ".sqlite", ".sqlite3",
    ".map", ".tsbuildinfo", ".min.js", ".min.css",
    ".pb", ".pbtxt", ".parquet", ".arrow", ".feather", ".h5", ".pkl", ".pt", ".onnx",
}

IGNORED_SUFFIXES: Tuple[str, ...] = (
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".chunk.js",
    ".d.ts.map",
    ".js.map",
    ".css.map",
)

ROOT_MARKERS: Tuple[str, ...] = (
    ".git",
    ".vibe",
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
    "Makefile",
)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")

# Calibrated stdlib BPE lexical pre-tokenizer (models o200k_base / cl100k_base merges:
# newline+indent runs, space/underscore/dot-prefixed identifiers, 1-3 digit numbers, and multi-char operators).
_BPE_LEX_RE = re.compile(
    r"\n[ \t]{1,16}|\n{2,}|[ \t]{2,}"
    r"|(?: |[_./-])?[A-Za-z]+| ?\d{1,3}"
    r"|\":\{|\":\[|\":\"|\",\"|\"\}[\],]?|\"[\],:]"
    r"|\):(?:\n)?|\([\"'\[\{]|[\"'\)\]\}]\)|[\"'\)\]\}]?[,\.:;]"
    r"| ?(?:==|!=|<=|>=|->|=>|::|\+=|-=|\*=|/=|//|\*\*|\.\.\.)"
    r"| ?[^\sA-Za-z\d]|\n"
)
_OPT_TIKTOKEN_ENC: Any = False


def configure_stdio() -> None:
    """Ensure UTF-8 stdout/stderr on Windows without raising on cp1252."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences and bare carriage returns."""
    return ANSI_RE.sub("", text)


def estimate_tokens(text: str) -> int:
    """Fast zero-dependency BPE-calibrated lexical token estimator (~4.5% MAPE vs o200k_base)."""
    if not text:
        return 0
    # For huge multi-MB blobs (>256 KB), fall back to fast linear sampling to stay sub-millisecond
    if len(text) > 262_144:
        head = text[:65_536]
        ratio = estimate_tokens(head) / 65_536.0
        return max(1, int(round(len(text) * ratio)))
    n = 0
    for m in _BPE_LEX_RE.finditer(text):
        t = m.group(0)
        L = len(t)
        if L <= 4:
            n += 1
        elif t[0] in " \t\n" and not t.strip():
            n += 1
        else:
            wlen = L - (1 if t[0] in " _./-" else 0)
            if wlen <= 9:
                n += 1
            elif wlen <= 15:
                n += 2
            else:
                n += (wlen + 6) // 7
    return max(1, int(round(n * 0.94)))


def count_tokens_bpe_or_est(text: str) -> Tuple[int, str]:
    """Count tokens with tiktoken o200k_base when installed, else stdlib BPE-lexical estimator."""
    global _OPT_TIKTOKEN_ENC
    if _OPT_TIKTOKEN_ENC is False:
        try:
            import tiktoken  # type: ignore

            _OPT_TIKTOKEN_ENC = tiktoken.get_encoding("o200k_base")
        except Exception:
            _OPT_TIKTOKEN_ENC = None
    if _OPT_TIKTOKEN_ENC is not None:
        return (len(_OPT_TIKTOKEN_ENC.encode(text)) if text else 0), "tiktoken:o200k_base"
    return estimate_tokens(text), "stdlib:bpe-lex-v3"


def estimate_tokens_from_chars(num_chars: int) -> int:
    """Fallback character-only token estimate when raw string text is unavailable."""
    if num_chars <= 0:
        return 0
    return max(1, int(round(num_chars / 4.0)))


def find_repo_root(start: Optional[Path] = None) -> Path:
    """Walk upward from start (or cwd) to locate project root."""
    cur = (start or Path.cwd()).resolve()
    if cur.is_file():
        cur = cur.parent
    candidates = [cur] + list(cur.parents)
    for directory in candidates:
        for marker in ROOT_MARKERS:
            if (directory / marker).exists():
                return directory
    return cur


def should_ignore_dir(name: str) -> bool:
    """Return True if a directory name should be skipped during traversal."""
    if name in IGNORED_DIRS:
        return True
    if name.endswith(".egg-info") or name.endswith(".dist-info"):
        return True
    return False


def is_secret_file(path: Path) -> bool:
    """Return True if path looks like a local secret/key file that should never enter LLM context."""
    name = path.name.lower()
    if name in SAFE_ENV_NAMES:
        return False
    if name == ".env" or name.startswith(".env."):
        return True
    if name in ("id_rsa", "id_ed25519", "id_ecdsa", ".npmrc", ".pypirc"):
        return True
    if path.suffix.lower() in SECRET_EXTS:
        return True
    return False


def is_safe_path(root: Path, candidate: Path) -> bool:
    """Return True iff candidate resolves strictly inside root (blocks traversal & escaping symlinks)."""
    try:
        r = root.resolve()
        c = candidate.resolve()
        if c == r:
            return True
        c.relative_to(r)
        return True
    except (OSError, ValueError):
        return False


def should_ignore_file(path: Path) -> bool:
    """Return True if a file should be excluded from code indexing."""
    name = path.name
    if name in IGNORED_FILENAMES:
        return True
    if is_secret_file(path):
        return True
    lower = name.lower()
    for suf in IGNORED_SUFFIXES:
        if lower.endswith(suf):
            return True
    if path.suffix.lower() in IGNORED_EXTS:
        return True
    return False


def is_binary_bytes(sample: bytes) -> bool:
    """Heuristic binary check on the first chunk of a file."""
    if b"\x00" in sample:
        return True
    return False


def read_text_safe(path: Path, max_bytes: int = 2 * 1024 * 1024) -> Optional[str]:
    """Read a text file safely; return None if binary, unreadable, or over max_bytes."""
    try:
        st = path.stat()
        if st.st_size > max_bytes:
            return None
        with path.open("rb") as f:
            head = f.read(4096)
            if is_binary_bytes(head):
                return None
            rest = f.read()
        raw = head + rest
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return None


def iter_source_files(
    root: Path,
    max_file_bytes: int = 512 * 1024,
    include_exts: Optional[Set[str]] = None,
    max_files: int = 5000,
) -> List[Path]:
    """Collect non-ignored source files deterministically under root (symlink-escape safe)."""
    root = root.resolve()
    cfg = load_vibe_config(root)
    extra_dirs: Set[str] = set(cfg.get("extra_ignore_dirs") or [])
    results: List[Path] = []
    norm_exts: Optional[Set[str]] = None
    if include_exts:
        norm_exts = {e.lower() if e.startswith(".") else "." + e.lower() for e in include_exts}

    for dirpath, dirnames, filenames in os.walk(str(root), followlinks=False):
        kept_dirs: List[str] = []
        for d in sorted(dirnames):
            if should_ignore_dir(d) or d in extra_dirs:
                continue
            dpath = Path(dirpath) / d
            if dpath.is_symlink() and not is_safe_path(root, dpath):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if should_ignore_file(fpath):
                continue
            if fpath.is_symlink() and not is_safe_path(root, fpath):
                continue
            if norm_exts is not None and fpath.suffix.lower() not in norm_exts:
                continue
            try:
                if fpath.stat().st_size > max_file_bytes:
                    continue
            except OSError:
                continue
            results.append(fpath)
            if len(results) >= max_files:
                return results
    return results


def rel_posix(path: Path, root: Path) -> str:
    """Return a clean forward-slash relative path for cross-platform consistency."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def ensure_vibe_dir(root: Path) -> Path:
    """Ensure <root>/.vibe/ and logs/ exist with a clean .gitignore."""
    vibe_dir = root.resolve() / ".vibe"
    logs_dir = vibe_dir / "logs"
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        gitignore = vibe_dir / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(
                "# Ignore ephemeral Vibe Overdrive logs & telemetry\n"
                "logs/\n"
                "telemetry.jsonl\n"
                "index.json\n",
                encoding="utf-8",
            )
    except OSError:
        pass
    return vibe_dir


def compute_savings(raw_chars: int, out_chars: int) -> Dict[str, Any]:
    """Compute token savings statistics."""
    raw_tok = estimate_tokens_from_chars(raw_chars)
    out_tok = estimate_tokens_from_chars(out_chars)
    saved_tok = max(0, raw_tok - out_tok)
    pct = (saved_tok / raw_tok * 100.0) if raw_tok > 0 else 0.0
    return {
        "raw_chars": raw_chars,
        "out_chars": out_chars,
        "raw_tokens": raw_tok,
        "out_tokens": out_tok,
        "saved_tokens": saved_tok,
        "reduction_pct": round(pct, 1),
    }


def record_telemetry(
    tool: str,
    raw_chars: int,
    out_chars: int,
    root: Optional[Path] = None,
    detail: str = "",
    persist: bool = True,
) -> Dict[str, Any]:
    """Compute and optionally persist token-savings telemetry to .vibe/telemetry.jsonl."""
    stats = compute_savings(raw_chars, out_chars)
    if persist and root is not None:
        try:
            vibe_dir = ensure_vibe_dir(root)
            entry = {
                "ts": int(time.time()),
                "tool": tool,
                "detail": detail[:120],
                "raw_tokens": stats["raw_tokens"],
                "out_tokens": stats["out_tokens"],
                "saved_tokens": stats["saved_tokens"],
                "reduction_pct": stats["reduction_pct"],
            }
            with (vibe_dir / "telemetry.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, separators=(",", ":")) + "\n")
        except OSError:
            pass
    return stats


def format_savings_footer(stats: Dict[str, Any], extra: str = "") -> str:
    """Format a compact 1-line token-savings footer."""
    pct = stats["reduction_pct"]
    pct_str = "-{:.1f}%".format(pct) if pct > 0 else "0.0%"
    parts = [
        "~{:,} tok vs ~{:,} raw".format(stats["out_tokens"], stats["raw_tokens"]),
        pct_str,
    ]
    if extra:
        parts.append(extra)
    return "[vibe: " + " | ".join(parts) + "]"


def detect_language(path: Path) -> str:
    """Map file extension to canonical language label."""
    ext = path.suffix.lower()
    mapping = {
        ".py": "python",
        ".pyi": "python",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".mts": "typescript",
        ".cts": "typescript",
        ".js": "javascript",
        ".jsx": "jsx",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".rs": "rust",
        ".go": "go",
        ".java": "java",
        ".kt": "kotlin",
        ".kts": "kotlin",
        ".cs": "csharp",
        ".cpp": "cpp",
        ".cc": "cpp",
        ".cxx": "cpp",
        ".hpp": "cpp",
        ".h": "c",
        ".c": "c",
        ".rb": "ruby",
        ".php": "php",
        ".swift": "swift",
        ".dart": "dart",
        ".lua": "lua",
        ".luau": "luau",
        ".sh": "shell",
        ".bash": "shell",
        ".ps1": "powershell",
        ".sql": "sql",
        ".graphql": "graphql",
        ".gql": "graphql",
        ".proto": "proto",
        ".zig": "zig",
        ".ex": "elixir",
        ".exs": "elixir",
        ".scala": "scala",
        ".r": "r",
        ".css": "css",
        ".scss": "scss",
        ".html": "html",
        ".vue": "vue",
        ".svelte": "svelte",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".toml": "toml",
        ".md": "markdown",
    }
    return mapping.get(ext, ext.lstrip(".") or "text")


def safe_slice_lines(lines: List[str], start: int, end: int) -> List[Tuple[int, str]]:
    """Return 1-indexed (line_no, text) tuples clipped cleanly to file bounds."""
    n = len(lines)
    if n == 0:
        return []
    s = max(1, start)
    e = min(n, end)
    return [(i, lines[i - 1]) for i in range(s, e + 1)]


# ---------------------------------------------------------------------------
# Security & Config Primitives (v6 Hardening)
# ---------------------------------------------------------------------------
_SECRET_PATTERNS: Tuple[Tuple[str, Any], ...] = (
    ("pem", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("openai", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("google", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("github", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("aws", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{16,}\b")),
    ("urlcred", re.compile(r"(\b(?:postgres|postgresql|mysql|mongodb(?:\+srv)?|redis|amqp)://[^:\s/@]+:)([^@\s/]{6,})(@)")),
)

_PLACEHOLDER_HINTS: Tuple[str, ...] = (
    "example", "dummy", "placeholder", "your_", "xxxx", "000000", "fake", "sample", "redacted",
)

_INJECTION_PATTERNS: Tuple[Tuple[str, Any], ...] = (
    ("override", re.compile(r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions?|rules?|prompts?)\b")),
    ("exfil", re.compile(r"(?i)\b(?:exfiltrate|send|upload|leak|curl)\b.{0,40}(?:~/\.ssh|~/\.aws|id_rsa|api[_\s-]?key|system\s+prompt|\.env\b)")),
    ("role_hijack", re.compile(r"(?i)\b(?:you\s+are\s+now\s+(?:in\s+)?developer\s+mode|override\s+system\s+prompt|new\s+system\s+instructions?:)\b")),
)


def _is_placeholder_secret(match_text: str) -> bool:
    low = match_text.lower()
    if any(h in low for h in _PLACEHOLDER_HINTS):
        return True
    # Skip regex meta-syntax like sk-[A-Za-z0-9]{20,}
    if "[" in match_text or "{" in match_text or "\\" in match_text:
        return True
    return False


def redact_secrets(text: str) -> Tuple[str, int]:
    """Scrub likely live credentials/keys from text before entering LLM context or logs."""
    if not text:
        return text, 0
    count = 0
    out = text
    for kind, pat in _SECRET_PATTERNS:
        if kind == "pem":
            def _repl_pem(m: Any) -> str:
                nonlocal count
                if _is_placeholder_secret(m.group(0)):
                    return m.group(0)
                count += 1
                return "[REDACTED:PRIVATE_KEY]"
            out = pat.sub(_repl_pem, out)
        elif kind == "urlcred":
            def _repl_url(m: Any) -> str:
                nonlocal count
                if _is_placeholder_secret(m.group(2)):
                    return m.group(0)
                count += 1
                return m.group(1) + "[REDACTED]" + m.group(3)
            out = pat.sub(_repl_url, out)
        else:
            def _repl_tok(m: Any) -> str:
                nonlocal count
                val = m.group(0)
                if _is_placeholder_secret(val):
                    return val
                count += 1
                return val[:5] + "...[REDACTED]"
            out = pat.sub(_repl_tok, out)
    return out, count


def scan_prompt_injection(text: str) -> List[Tuple[int, str]]:
    """Return 1-indexed (line_no, kind) for suspected prompt-injection payloads in untrusted text."""
    if not text:
        return []
    hits: List[Tuple[int, str]] = []
    for idx, line in enumerate(text.splitlines(), 1):
        # Skip detector regex definitions in source code
        if "re.compile(" in line or "_INJECTION_PATTERNS" in line:
            continue
        for kind, pat in _INJECTION_PATTERNS:
            if pat.search(line):
                hits.append((idx, kind))
                break
    return hits


def guard_untrusted_text(
    text: str,
    redact: bool = True,
    tag_injection: bool = True,
) -> Tuple[str, Dict[str, int]]:
    """Redact live secrets and tag suspected prompt-injection lines in untrusted repo/command output."""
    redacted_count = 0
    injection_count = 0
    out = text
    if redact:
        out, redacted_count = redact_secrets(out)
    if tag_injection and out:
        inj_lines = {ln for ln, _ in scan_prompt_injection(out)}
        if inj_lines:
            injection_count = len(inj_lines)
            new_lines: List[str] = []
            for idx, line in enumerate(out.splitlines(), 1):
                if idx in inj_lines and "[!UNTRUSTED-INJECTION-SUSPECT]" not in line:
                    new_lines.append(line + "  [!UNTRUSTED-INJECTION-SUSPECT]")
                else:
                    new_lines.append(line)
            out = "\n".join(new_lines) + ("\n" if out.endswith("\n") else "")
    return out, {"redacted": redacted_count, "injections": injection_count}


def load_vibe_config(root: Optional[Path]) -> Dict[str, Any]:
    """Load optional <root>/.vibe/config.json with safe defaults."""
    defaults: Dict[str, Any] = {
        "extra_ignore_dirs": [],
        "price_in": 3.00,
        "price_out": 15.00,
        "audit_ignore_rules": [],
    }
    if root is None:
        return defaults
    cfg_path = root.resolve() / ".vibe" / "config.json"
    if not cfg_path.is_file():
        return defaults
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            merged = dict(defaults)
            merged.update(data)
            return merged
    except Exception:
        pass
    return defaults
