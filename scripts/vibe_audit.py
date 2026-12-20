#!/usr/bin/env python3
"""Vibe Overdrive v6 Hardened — Zero-Token Local CWE Security & Silent-Bug Analyzer.

Deterministically catches real CWE vulnerabilities, supply-chain traps, and silent bugs
across Python, JS/TS/JSX/TSX, Go, Rust, and project manifests in <100ms — 0 LLM tokens.

Strictly Python 3.8+ standard library only, zero third-party dependencies.
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import vibe_common  # noqa: E402


DEFAULT_BUDGET = 1000
DEFAULT_MIN_SEVERITY = "medium"

SEVERITY_RANK: Dict[str, int] = {
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
}

PYTHON_EXTS: Set[str] = {".py"}
JS_TS_EXTS: Set[str] = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
GO_EXTS: Set[str] = {".go"}
RUST_EXTS: Set[str] = {".rs"}
SECRET_ONLY_EXTS: Set[str] = {".sh", ".bash", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg"}

AUDITED_EXTS: Set[str] = PYTHON_EXTS | JS_TS_EXTS | GO_EXTS | RUST_EXTS | SECRET_ONLY_EXTS

TEST_DIR_NAMES: Set[str] = {
    "test",
    "tests",
    "__tests__",
    "spec",
    "specs",
    "fixtures",
    "testdata",
}

SUPPRESS_MARKERS: Tuple[str, ...] = (
    "nosec",
    "vibe-audit: ignore",
    "vibe-audit:ignore",
    "vibe-ignore",
)

_SUPPRESS_DIRECTIVE_RE = re.compile(
    r"(?:vibe-audit\s*:\s*ignore|vibe-ignore)(?:\s*:\s*([^\n#*/]*))?",
    re.IGNORECASE,
)
_NOSEC_RE = re.compile(r"\bnosec\b", re.IGNORECASE)
_SUPPRESS_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+")

# Untrusted input & taint patterns for CWE-918 (SSRF), CWE-22 (Path Traversal), CWE-601 (Open Redirect)
UNTRUSTED_REQ_ROOTS: Set[str] = {"req", "request", "flask_request"}
UNTRUSTED_REQ_ATTRS: Set[str] = {
    "args",
    "form",
    "values",
    "json",
    "data",
    "files",
    "headers",
    "cookies",
    "query",
    "query_params",
    "params",
    "path_params",
    "body",
    "GET",
    "POST",
    "REQUEST",
    "META",
}
UNTRUSTED_PARAM_CONTAINERS: Set[str] = {
    "params",
    "query",
    "query_params",
    "path_params",
    "form",
    "payload",
    "body",
}
UNTRUSTED_URL_VAR_RE = re.compile(
    r"^(?:user|target|callback|webhook|redirect|return|next|remote|external|dest|"
    r"fetch|proxy|input|raw|req|request|client|untrusted|endpoint|avatar|image|"
    r"file|download)_?url$|"
    r"^(?:url_?param|url_?input|target_?uri|user_?uri|callback_?uri|next_?uri|redirect_?uri)$",
    re.IGNORECASE,
)
UNTRUSTED_PATH_VAR_RE = re.compile(
    r"^(?:user_?path|user_?file|user_?filename|req_?path|req_?file|request_?path|"
    r"target_?file|target_?path|upload_?name|upload_?file|upload_?path|"
    r"file_?param|path_?param|raw_?path|input_?path|input_?file|"
    r"filename|file_?name|doc_?name|attachment_?name)$",
    re.IGNORECASE,
)
UNTRUSTED_REDIRECT_VAR_RE = re.compile(
    r"^(?:next_?url|redirect_?url|return_?url|redir_?url|goto_?url|dest_?url|"
    r"target_?url|user_?url|callback_?url|next_?path|return_?to|redirect_?to|next)$",
    re.IGNORECASE,
)

# Header-based CORS patterns (built without triggering self-matches)
_ACAO_NAME = "Access-Control-" + "Allow-Origin"
_ACAC_NAME = "Access-Control-" + "Allow-Credentials"
CORS_HDR_ORIGIN_WILD_RE = re.compile(
    r"""(?:['"]""" + _ACAO_NAME + r"""['"]\s*(?:\]\s*=|:|,)\s*['"]\*['"]|"""
    + _ACAO_NAME + r"""\s*:\s*\*(?:\s|$|['"]))""",
    re.IGNORECASE,
)
CORS_HDR_CREDS_TRUE_RE = re.compile(
    r"""(?:['"]""" + _ACAC_NAME + r"""['"]\s*(?:\]\s*=|:|,)\s*(?:['"]true['"]|True|true)|"""
    + _ACAC_NAME + r"""\s*:\s*true\b)""",
    re.IGNORECASE,
)

# Supply-chain constants (CWE-200 & CWE-506)
LIVE_SECRET_EXACT_NAMES: Set[str] = {".env", "id_rsa", "id_ed25519", "id_ecdsa"}
LIVE_SECRET_EXTS: Set[str] = {".pem", ".key", ".p12", ".pfx"}
SAFE_ENV_FILENAMES: Set[str] = set(vibe_common.SAFE_ENV_NAMES)
INSTALL_SCRIPT_HOOKS: Tuple[str, ...] = ("preinstall", "postinstall", "install")
SUSPICIOUS_INSTALL_PATTERNS: Tuple[Tuple[str, Any], ...] = (
    ("curl piped to interpreter", re.compile(r"\bcurl\b[^|\n]*\|\s*(?:sh|bash|zsh|dash|ksh|node|python\d?)\b", re.IGNORECASE)),
    ("wget piped to interpreter", re.compile(r"\bwget\b[^|\n]*\|\s*(?:sh|bash|zsh|dash|ksh|node|python\d?)\b", re.IGNORECASE)),
    ("PowerShell invocation", re.compile(r"\b(?:powershell(?:\.exe)?|pwsh(?:\.exe)?)\b", re.IGNORECASE)),
    ("Invoke-RestMethod/irm piped to iex", re.compile(r"\b(?:irm|iwr|invoke-restmethod|invoke-webrequest)\b[^|\n]*\|\s*(?:iex|invoke-expression)\b", re.IGNORECASE)),
    ("base64 decode payload", re.compile(r"\bbase64\s+(?:-d|--decode)\b", re.IGNORECASE)),
    ("eval of downloaded script", re.compile(r"""\beval\s+["']?\$\(\s*(?:curl|wget)\b""", re.IGNORECASE)),
)

# SQL keywords used for CWE-89 detection inside dynamic query expressions
SQL_KEYWORD_RE = re.compile(
    r"\b(?:SELECT|INSERT|UPDATE|DELETE|DROP)\b",
    re.IGNORECASE,
)

# Auth/permission identifiers for BUG-PY-AUTH-ASSERT
AUTH_ASSERT_RE = re.compile(
    r"(?:^|_)(?:auth|authenticated|admin|role|roles|token|perm|perms|permission|permissions|"
    r"authorized|superuser|scope|scopes|acl|privilege|privileges|owner)(?:$|_)",
    re.IGNORECASE,
)

# Security-sensitive context keywords for CWE-327 weak crypto / weak RNG
CRYPTO_SENSITIVE_RE = re.compile(
    r"\b(?:password|passwd|pwd|token|secret|auth|credential|apikey|api_key|jwt|"
    r"session|hmac|sign|signature|bearer)\b",
    re.IGNORECASE,
)

RNG_SENSITIVE_RE = re.compile(
    r"\b(?:token|secret|key|apikey|api_key|password|passwd|nonce|otp|salt|csrf|"
    r"session_id|reset_code|verify_code)\b",
    re.IGNORECASE,
)

# Hardcoded secret patterns (CWE-798). Built without triggering self-matches.
_PEM_BEGIN = "-----" + "BEGIN "
_PEM_END = "PRIVATE " + "KEY-----"
SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("OpenAI/Stripe API key", re.compile(r"\bsk-(?:proj-|live-)?[A-Za-z0-9]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "Private key block",
        re.compile(_PEM_BEGIN + r"(?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?" + _PEM_END),
    ),
)

PLACEHOLDER_SUBSTRINGS: Tuple[str, ...] = (
    "example",
    "dummy",
    "your_",
    "your-",
    "placeholder",
    "changeme",
    "fake",
    "sample",
    "mock",
    "redacted",
    "xxxx",
    "000000",
    "test_key",
    "testkey",
    "test_token",
    "testtoken",
    "insert_",
    "replace_",
)

REGEX_DEF_LINE_RE = re.compile(
    r"\bre\.compile\s*\(|\bnew\s+RegExp\s*\(|\bRegExp\s*\(|"
    r"SECRET_PATTERNS|AUDIT_PATTERNS|_SECRET_RE",
)

# JS/TS regex detectors (applied on comment-stripped text)
JS_SQLI_TEMPLATE_RE = re.compile(
    r"\.\s*(?:query|execute|raw)\s*\(\s*`([^`]*\$\{[^`]+)`",
    re.DOTALL,
)
JS_SQLI_CONCAT_RE = re.compile(
    r"""\.\s*(?:query|execute|raw)\s*\(\s*(?:(['"])([^'"]*)\1\s*\+[^)]+|[^)]+\+\s*(['"])([^'"]*)\3)""",
    re.DOTALL,
)
JS_CHILD_PROC_IMPORT_RE = re.compile(r"""['"](?:node:)?child_process['"]""")
JS_CP_EXEC_QUALIFIED_RE = re.compile(
    r"\b(?:child_process|cp|childProcess)\.(?:exec|execSync)\s*\(([^)\n]+)\)"
)
JS_EXECSYNC_RE = re.compile(r"(?<![.\w])execSync\s*\(([^)\n]+)\)")
JS_EXEC_BARE_RE = re.compile(r"(?<![.\w])exec\s*\(([^)\n]+)\)")
JS_EVAL_RE = re.compile(r"(?<![.\w])eval\s*\(([^)\n]+)\)")
JS_NEW_FUNC_RE = re.compile(r"\bnew\s+Function\s*\(")
JS_DANGEROUS_HTML_RE = re.compile(r"\bdangerouslySetInnerHTML\b")
JS_INNER_HTML_RE = re.compile(r"\.innerHTML\s*(?:\+?=)\s*([^;\n]+)")
JS_DOC_WRITE_RE = re.compile(r"\bdocument\.write(?:ln)?\s*\(")
JS_TLS_REJECT_RE = re.compile(r"\brejectUnauthorized\s*:\s*false\b")
JS_NODE_TLS_ENV_RE = re.compile(r"""NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['"]0['"]""")
JS_WEAK_HASH_RE = re.compile(r"""\.createHash\s*\(\s*['"](?:md5|sha1)['"]\s*\)""")
JS_MATH_RANDOM_RE = re.compile(r"\bMath\.random\s*\(\s*\)")

# JS/TS v6 detectors (CWE-918 SSRF, CWE-22 Path Traversal, CWE-347 JWT, CWE-942 CORS, CWE-601 Redirect)
JS_SSRF_CALL_RE = re.compile(
    r"(?:(?<![.\w])fetch|\baxios(?:\.(?:get|post|put|delete|patch|head|options|request))?)\s*\(([^)\n]+)"
)
JS_UNTRUSTED_REQ_EXPR_RE = re.compile(
    r"\b(?:req|request)\.(?:query|body|params|headers|cookies)\b|"
    r"\b(?:params|query|args)(?:\.[A-Za-z_]\w*|\s*\[|\s*\.get\s*\()|"
    r"\bsearchParams\.get\s*\("
)
JS_UNTRUSTED_URL_EXPR_RE = re.compile(
    r"\b(?:user_?url|target_?url|callback_?url|webhook_?url|redirect_?url|return_?url|"
    r"remote_?url|external_?url|fetch_?url|proxy_?url|input_?url|raw_?url|req_?url|"
    r"request_?url|endpoint_?url|url_?param|url_?input)\b",
    re.IGNORECASE,
)
JS_UNTRUSTED_PATH_EXPR_RE = re.compile(
    r"\b(?:user_?path|user_?file|user_?filename|req_?path|req_?file|request_?path|"
    r"target_?file|target_?path|upload_?name|file_?param|path_?param|filename|file_?name)\b",
    re.IGNORECASE,
)
JS_UNTRUSTED_REDIR_EXPR_RE = re.compile(
    r"\b(?:next_?url|redirect_?url|return_?url|redir_?url|goto_?url|dest_?url|"
    r"target_?url|user_?url|callback_?url|return_?to|redirect_?to)\b",
    re.IGNORECASE,
)
JS_VAR_ASSIGN_RE = re.compile(
    r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*([^;\n]+)"
)
JS_FS_SINK_RE = re.compile(
    r"\b(?:fs(?:\.promises)?\.(?:readFile|readFileSync|writeFile|writeFileSync|"
    r"createReadStream|createWriteStream|open|openSync|unlink|unlinkSync|rm|rmSync|"
    r"stat|statSync|access|accessSync)|(?:res|response)\.(?:sendFile|download))\s*\(([^;\n]+)"
)
JS_PATH_JOIN_RE = re.compile(r"\bpath\.(?:join|resolve)\s*\(")
JS_PATH_GUARD_RE = re.compile(
    r"\b(?:isSafePath|is_safe_path|startsWith|relative_to|basename|secure_filename)\s*\("
)
JS_JWT_VERIFY_SIG_FALSE_RE = re.compile(
    r"""['"]?verify_signature['"]?\s*:\s*false\b"""
)
JS_JWT_DECODE_VERIFY_FALSE_RE = re.compile(
    r"\bjwt\.(?:decode|verify)\s*\([^)\n]*\bverify\s*:\s*false\b"
)
JS_JWT_ALG_NONE_RE = re.compile(
    r"""\balgorithms\s*:\s*\[[^\]]*['"]none['"]|\balgorithm\s*:\s*['"]none['"]""",
    re.IGNORECASE,
)
JS_CORS_OBJ_RE = re.compile(r"\{[^{}]{0,600}\}", re.DOTALL)
JS_CORS_ORIGIN_WILD_RE = re.compile(r"""\borigin\s*:\s*(?:['"]\*['"]|true\b)""")
JS_CORS_CREDS_TRUE_RE = re.compile(r"\bcredentials\s*:\s*true\b")
JS_REDIRECT_RE = re.compile(
    r"\b(?:(?:res|response|reply|ctx|c)\.redirect|(?:NextResponse|Response)\.redirect)\s*\(([^)\n]+)"
)

# Go regex detectors (applied on comment-stripped text)
GO_SQLI_SPRINTF_RE = re.compile(
    r"""\.\s*(?:Query|QueryRow|Exec|QueryContext|QueryRowContext|ExecContext)\s*\([^)\n]*fmt\.Sprintf\s*\(\s*(?:"([^"]*)"|`([^`]*)`)"""
)
GO_SQLI_CONCAT_RE = re.compile(
    r"""\.\s*(?:Query|QueryRow|Exec|QueryContext|QueryRowContext|ExecContext)\s*\([^)\n]*"([^"]*)"\s*\+"""
)
GO_CMD_SHELL_RE = re.compile(
    r"""\bexec\.Command(?:Context)?\s*\([^)\n]*"(?:sh|bash|zsh|cmd|powershell)"\s*,\s*"(?:-c|/c|/C)"\s*,\s*([^)\n]+)"""
)
GO_TLS_INSECURE_RE = re.compile(r"\bInsecureSkipVerify\s*:\s*true\b")
GO_WEAK_HASH_RE = re.compile(r"\b(?:md5|sha1)\.(?:New|Sum)\s*\(")

# Rust regex detectors (applied on comment-stripped text)
RUST_SQLI_FORMAT_RE = re.compile(
    r"""(?:sql_query|\.\s*(?:execute|query|query_as|fetch_all|fetch_one))\s*\([^)\n]*format!\s*\(\s*"([^"]*)" """.rstrip()
)
RUST_TLS_INSECURE_RE = re.compile(r"\.danger_accept_invalid_certs\s*\(\s*true\s*\)")
RUST_CMD_SHELL_RE = re.compile(
    r"""Command::new\s*\(\s*"(?:sh|bash|cmd)"\s*\)[^\n;]*\.arg\s*\(\s*"(?:-c|/c|/C)"\s*\)[^\n;]*\.arg\s*\(\s*([^)\n]+)"""
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_test_file(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lower()
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    for part in parts[:-1]:
        if part in TEST_DIR_NAMES:
            return True
    name = parts[-1]
    if name.startswith("test_") or name.endswith("_test.py"):
        return True
    for suf in (
        ".test.js",
        ".test.ts",
        ".test.jsx",
        ".test.tsx",
        ".spec.js",
        ".spec.ts",
        ".spec.jsx",
        ".spec.tsx",
        "_test.go",
        "_test.rs",
    ):
        if name.endswith(suf):
            return True
    return False


def _extract_inline_comment(line: str) -> str:
    """Return the comment suffix of a line (#, //, or /*) outside string literals."""
    n = len(line)
    i = 0
    in_quote: Optional[str] = None
    while i < n:
        ch = line[i]
        if in_quote is not None:
            if ch == "\\" and in_quote != "`" and i + 1 < n:
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
            i += 1
            continue
        if ch == "#":
            return line[i:]
        if ch == "/" and i + 1 < n and line[i + 1] in ("/", "*"):
            return line[i:]
        i += 1
    return ""


def _comment_suppresses(comment_text: str, cwe: str = "*", rule: str = "*") -> bool:
    """Check whether a comment suppresses the given (cwe, rule) finding."""
    if not comment_text:
        return False
    if _NOSEC_RE.search(comment_text):
        return True
    cwe_u = cwe.strip().upper()
    rule_u = rule.strip().upper()
    for m in _SUPPRESS_DIRECTIVE_RE.finditer(comment_text):
        spec = (m.group(1) or "").strip()
        if not spec:
            return True
        spec_head = re.split(r"--|\(", spec, maxsplit=1)[0].strip()
        if not spec_head or spec_head in ("*", "all", "ALL"):
            return True
        tokens = {tok.upper() for tok in _SUPPRESS_TOKEN_RE.findall(spec_head)}
        if not tokens:
            return True
        if cwe_u == "*" or rule_u == "*":
            return True
        if cwe_u in tokens or rule_u in tokens:
            return True
    return False


def _is_suppressed_at_line(
    lines: List[str],
    line_no: int,
    cwe: str,
    rule: str,
) -> bool:
    """Support same-line or immediately preceding comment line suppression directives."""
    if 1 <= line_no <= len(lines):
        cur_comment = _extract_inline_comment(lines[line_no - 1])
        if _comment_suppresses(cur_comment, cwe, rule):
            return True
    if 2 <= line_no <= len(lines):
        prev = lines[line_no - 2].lstrip()
        if prev.startswith("#") or prev.startswith("//") or prev.startswith("/*"):
            if _comment_suppresses(prev, cwe, rule):
                return True
    return False


def _has_suppress_comment(line: str) -> bool:
    return _comment_suppresses(_extract_inline_comment(line), "*", "*")


def _is_placeholder_secret(matched: str) -> bool:
    low = matched.lower()
    # Regex metacharacters mean this is a regex pattern, not an actual credential
    for ch in ("[", "]", "(", ")", "{", "}", "*", "+", "?", "^", "$", "\\"):
        if ch in matched:
            return True
    for ph in PLACEHOLDER_SUBSTRINGS:
        if ph in low:
            return True
    # Reject trivial repeated characters (e.g. sk-aaaaaaaaaaaaaaaaaaaa)
    body = matched
    if body.startswith("sk-proj-"):
        body = body[8:]
    elif body.startswith("sk-"):
        body = body[3:]
    elif body.startswith("AIza") or body.startswith("AKIA"):
        body = body[4:]
    elif len(body) > 4 and body[3] == "_":
        body = body[4:]
    if body and not matched.startswith(_PEM_BEGIN) and len(set(body)) <= 3:
        return True
    return False


def _redact_text(text: str) -> str:
    """Redact any secret-like tokens in text so credentials never leak to output."""
    redacted = text
    for _label, pat in SECRET_PATTERNS:
        def _repl(m: re.Match) -> str:
            val = m.group(0)
            if val.startswith(_PEM_BEGIN):
                return "-----BEGIN ***REDACTED PRIVATE KEY***-----"
            prefix = val[:6] if len(val) > 8 else val[:3]
            return prefix + "...***REDACTED***"

        redacted = pat.sub(_repl, redacted)
    return redacted


def _clean_snippet(raw_line: str, max_len: int = 80) -> str:
    compact = " ".join(_redact_text(raw_line).strip().split())
    if len(compact) > max_len:
        return compact[: max_len - 3] + "..."
    return compact


def _make_finding(
    rel_path: str,
    line: int,
    severity: str,
    cwe: str,
    rule: str,
    message: str,
    lines: List[str],
) -> Dict[str, Any]:
    raw_line = lines[line - 1] if 1 <= line <= len(lines) else ""
    return {
        "file": rel_path,
        "line": int(line),
        "severity": severity,
        "cwe": cwe,
        "rule": rule,
        "message": message,
        "snippet": _clean_snippet(raw_line, max_len=80),
    }


def _offset_to_line(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _strip_c_style_comments(text: str) -> str:
    """Replace // and /* ... */ comments with spaces while preserving newlines & strings."""
    n = len(text)
    out: List[str] = []
    i = 0
    in_quote: Optional[str] = None
    while i < n:
        ch = text[i]
        if in_quote is not None:
            out.append(ch)
            if ch == "\\" and in_quote != "`" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue

        if ch in ("'", '"', "`"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                out.append("  ")
                i += 2
                while i < n and text[i] != "\n":
                    out.append(" ")
                    i += 1
                continue
            if nxt == "*":
                out.append("  ")
                i += 2
                while i < n:
                    if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                        out.append("  ")
                        i += 2
                        break
                    out.append("\n" if text[i] == "\n" else " ")
                    i += 1
                continue

        out.append(ch)
        i += 1
    return "".join(out)


def _window_text(lines: List[str], line_no: int, radius: int = 3) -> str:
    lo = max(0, line_no - 1 - radius)
    hi = min(len(lines), line_no + radius)
    return "\n".join(lines[lo:hi])


def _is_js_static_literal(expr: str) -> bool:
    s = expr.strip()
    if not s:
        return True
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        inner = s[1:-1]
        if s[0] not in inner.replace("\\" + s[0], ""):
            return True
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`" and "${" not in s:
        return True
    return False


# ---------------------------------------------------------------------------
# Secret Scanner (Language-Agnostic, False-Positive Hardened)
# ---------------------------------------------------------------------------

def _scan_secrets(
    rel_path: str,
    text: str,
    lines: List[str],
    is_python: bool,
    cleaned_lines: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    scan_lines = cleaned_lines if cleaned_lines is not None else lines
    for idx, line in enumerate(scan_lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if is_python and stripped.startswith("#"):
            continue
        orig_line = lines[idx - 1] if idx <= len(lines) else line
        if _is_suppressed_at_line(lines, idx, "CWE-798", "HARDCODED-SECRET"):
            continue
        if REGEX_DEF_LINE_RE.search(orig_line):
            continue

        matched_this_line = False
        for label, pat in SECRET_PATTERNS:
            for m in pat.finditer(line):
                token = m.group(0)
                if _is_placeholder_secret(token):
                    continue
                # Skip raw regex strings like r"...AKIA..." or r"-----BEGIN..."
                prefix_ctx = line[max(0, m.start() - 12) : m.start()]
                if 'r"' in prefix_ctx or "r'" in prefix_ctx:
                    continue
                findings.append(
                    _make_finding(
                        rel_path=rel_path,
                        line=idx,
                        severity="HIGH",
                        cwe="CWE-798",
                        rule="HARDCODED-SECRET",
                        message="Hardcoded {} detected".format(label),
                        lines=lines,
                    )
                )
                matched_this_line = True
                break
            if matched_this_line:
                break
    return findings


def _audit_cors_headers_text(
    rel_path: str,
    lines: List[str],
    scan_lines: Optional[List[str]] = None,
    is_python: bool = False,
) -> List[Dict[str, Any]]:
    """Detect wildcard CORS origin header paired with allow-credentials true."""
    src_lines = scan_lines if scan_lines is not None else lines
    origin_lines: List[int] = []
    creds_lines: List[int] = []
    for idx, line in enumerate(src_lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if is_python and (
            stripped.startswith("#")
            or stripped.startswith('"""')
            or stripped.startswith("'''")
        ):
            continue
        orig = lines[idx - 1] if idx <= len(lines) else line
        if REGEX_DEF_LINE_RE.search(orig):
            continue
        if CORS_HDR_ORIGIN_WILD_RE.search(line):
            origin_lines.append(idx)
        if CORS_HDR_CREDS_TRUE_RE.search(line):
            creds_lines.append(idx)
    if not origin_lines or not creds_lines:
        return []
    findings: List[Dict[str, Any]] = []
    report_line = origin_lines[0]
    if not (
        _is_suppressed_at_line(lines, report_line, "CWE-942", "CORS-WILDCARD-CREDS")
        or _is_suppressed_at_line(lines, creds_lines[0], "CWE-942", "CORS-WILDCARD-CREDS")
    ):
        findings.append(
            _make_finding(
                rel_path=rel_path,
                line=report_line,
                severity="HIGH",
                cwe="CWE-942",
                rule="CORS-WILDCARD-CREDS",
                message="Wildcard CORS Access-Control-Allow-Origin: * paired with Allow-Credentials: true",
                lines=lines,
            )
        )
    return findings


# ---------------------------------------------------------------------------
# Python AST Analyzer
# ---------------------------------------------------------------------------

def _is_str_constant(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_bool_constant(node: ast.AST, expected: bool) -> bool:
    return isinstance(node, ast.Constant) and node.value is expected


def _collect_string_fragments(node: ast.AST) -> List[str]:
    frags: List[str] = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            frags.append(sub.value)
    return frags


def _is_dynamic_string_expr(node: ast.AST) -> bool:
    """Return True if node builds a string via f-string, %, +, or .format()."""
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(v, ast.FormattedValue) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        # Constant + Constant is static; require at least one non-constant operand
        if _is_str_constant(node.left) and _is_str_constant(node.right):
            return False
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        return True
    return False


def _expr_contains_sql(node: ast.AST) -> bool:
    joined = " ".join(_collect_string_fragments(node))
    return bool(SQL_KEYWORD_RE.search(joined))


def _get_dotted_name(node: ast.AST) -> str:
    parts: List[str] = []
    cur: Optional[ast.AST] = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    parts.reverse()
    return ".".join(parts)


def _get_keyword(call: ast.Call, name: str) -> Optional[ast.AST]:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _is_dual_mode_shell_dispatch(
    call: ast.Call,
    ancestors: List[ast.AST],
) -> bool:
    """Detect deliberate `if isinstance(cmd, str): subprocess.*(cmd, shell=True) else: subprocess.*(..., shell=False)`."""
    first_arg = call.args[0] if call.args else _get_keyword(call, "args")
    if not isinstance(first_arg, ast.Name):
        return False
    arg_name = first_arg.id

    for anc in reversed(ancestors):
        if not isinstance(anc, ast.If):
            continue
        test = anc.test
        # Check `isinstance(<arg_name>, str)`
        if (
            isinstance(test, ast.Call)
            and isinstance(test.func, ast.Name)
            and test.func.id == "isinstance"
            and len(test.args) == 2
            and isinstance(test.args[0], ast.Name)
            and test.args[0].id == arg_name
            and isinstance(test.args[1], ast.Name)
            and test.args[1].id == "str"
        ):
            # Confirm the else branch explicitly uses subprocess with shell=False
            for else_stmt in anc.orelse:
                for sub in ast.walk(else_stmt):
                    if isinstance(sub, ast.Call):
                        dotted = _get_dotted_name(sub.func)
                        if dotted.startswith("subprocess."):
                            sh_kw = _get_keyword(sub, "shell")
                            if sh_kw is not None and _is_bool_constant(sh_kw, False):
                                return True
    return False


def _is_mutable_default(node: Optional[ast.AST]) -> bool:
    if node is None:
        return False
    if isinstance(node, (ast.List, ast.Dict, ast.Set)):
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("list", "dict", "set")
        and not node.args
        and not node.keywords
    ):
        return True
    return False


_PATH_GUARD_CALLS: Set[str] = {
    "is_safe_path",
    "relative_to",
    "resolve",
    "commonpath",
    "secure_filename",
    "startswith",
}
_REDIRECT_GUARD_CALLS: Set[str] = {
    "is_safe_url",
    "url_has_allowed_host",
    "url_has_allowed_host_and_scheme",
    "is_safe_redirect",
    "validate_redirect",
}


def _ast_has_call_names(node: ast.AST, names: Set[str]) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name) and sub.func.id in names:
                return True
            if isinstance(sub.func, ast.Attribute) and sub.func.attr in names:
                return True
    return False


def _ast_has_wildcard_origin(node: ast.AST) -> bool:
    if _is_str_constant(node) and str(node.value).strip() == "*":
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for elt in node.elts:
            if _is_str_constant(elt) and str(elt.value).strip() == "*":
                return True
    return False


def _ast_has_none_algorithm(node: ast.AST) -> bool:
    if _is_str_constant(node) and str(node.value).strip().lower() == "none":
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for elt in node.elts:
            if _is_str_constant(elt) and str(elt.value).strip().lower() == "none":
                return True
    return False


def _ast_has_verify_signature_false(node: ast.AST) -> bool:
    if not isinstance(node, ast.Dict):
        return False
    for k, v in zip(node.keys, node.values):
        if k is not None and _is_str_constant(k) and str(k.value) == "verify_signature":
            if _is_bool_constant(v, False):
                return True
    return False


def _ast_is_untrusted_req_source(node: ast.AST, allow_args_attr: bool = True) -> bool:
    """Return True if expression accesses web/request/user parameter containers."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute):
            dotted = _get_dotted_name(sub)
            parts = dotted.split(".") if dotted else []
            if len(parts) >= 2:
                root_id = parts[0]
                if root_id in UNTRUSTED_REQ_ROOTS and parts[1] in UNTRUSTED_REQ_ATTRS:
                    return True
                if root_id in UNTRUSTED_PARAM_CONTAINERS:
                    return True
                if allow_args_attr and root_id == "args":
                    return True
        elif isinstance(sub, ast.Subscript):
            val = sub.value
            if isinstance(val, ast.Name):
                if val.id in UNTRUSTED_REQ_ROOTS or val.id in UNTRUSTED_PARAM_CONTAINERS:
                    return True
                if allow_args_attr and val.id == "args":
                    return True
            elif isinstance(val, ast.Attribute):
                dotted = _get_dotted_name(val)
                parts = dotted.split(".") if dotted else []
                if parts and parts[0] in UNTRUSTED_REQ_ROOTS:
                    return True
                if parts and parts[0] in UNTRUSTED_PARAM_CONTAINERS:
                    return True
    return False


def _ast_extract_path_join_parts(node: ast.AST) -> Tuple[bool, List[ast.AST]]:
    """If node joins path segments (os.path.join, Path / x, f'{base}/{x}'), return (True, dynamic_parts)."""
    if isinstance(node, ast.Call):
        dotted = _get_dotted_name(node.func)
        if dotted in ("os.path.join", "posixpath.join", "ntpath.join", "path.join"):
            parts = list(node.args[1:]) if len(node.args) > 1 else list(node.args)
            return True, parts
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        rhs_parts: List[ast.AST] = []
        cur: ast.AST = node
        while isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Div):
            rhs_parts.append(cur.right)
            cur = cur.left
        return True, rhs_parts
    if _is_dynamic_string_expr(node):
        frags = "".join(_collect_string_fragments(node))
        if "/" in frags or "\\" in frags:
            return True, [node]
    return False, []


def _collect_target_names(target: ast.AST) -> List[str]:
    names: List[str] = []
    for sub in ast.walk(target):
        if isinstance(sub, ast.Name):
            names.append(sub.id)
    return names


class _PythonAuditor(ast.NodeVisitor):
    """Single-pass Python AST auditor for CWE vulnerabilities and silent bugs."""

    SQL_METHODS: Set[str] = {"execute", "executemany", "executescript", "query", "raw"}
    SUBPROCESS_FUNCS: Set[str] = {
        "subprocess.run",
        "subprocess.Popen",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
    }
    SUBPROCESS_ALWAYS_SHELL: Set[str] = {
        "subprocess.getoutput",
        "subprocess.getstatusoutput",
    }
    PICKLE_LOAD_FUNCS: Set[str] = {
        "pickle.loads",
        "pickle.load",
        "_pickle.loads",
        "_pickle.load",
        "cPickle.loads",
        "cPickle.load",
        "marshal.loads",
        "marshal.load",
    }
    SAFE_YAML_LOADERS: Set[str] = {
        "SafeLoader",
        "CSafeLoader",
        "BaseLoader",
        "CBaseLoader",
    }
    WEAK_RNG_FUNCS: Set[str] = {
        "random.choice",
        "random.choices",
        "random.randint",
        "random.randrange",
        "random.getrandbits",
        "random.sample",
    }
    HTTP_CLIENT_FUNCS: Set[str] = {
        "requests.get",
        "requests.post",
        "requests.put",
        "requests.delete",
        "requests.patch",
        "requests.head",
        "requests.options",
        "requests.request",
        "httpx.get",
        "httpx.post",
        "httpx.put",
        "httpx.delete",
        "httpx.patch",
        "httpx.head",
        "httpx.options",
        "httpx.request",
        "urllib.request.urlopen",
        "urllib.urlopen",
        "urlopen",
    }
    PATH_IO_FUNCS: Set[str] = {
        "open",
        "io.open",
        "builtins.open",
        "send_file",
        "flask.send_file",
        "FileResponse",
        "os.open",
        "os.remove",
        "os.unlink",
        "shutil.copy",
        "shutil.copyfile",
    }
    PATH_IO_METHODS: Set[str] = {
        "open",
        "read_text",
        "read_bytes",
        "write_text",
        "write_bytes",
        "unlink",
    }
    REDIRECT_FUNCS: Set[str] = {
        "redirect",
        "RedirectResponse",
        "HttpResponseRedirect",
    }

    def __init__(self, rel_path: str, lines: List[str], is_test: bool) -> None:
        self.rel_path = rel_path
        self.lines = lines
        self.is_test = is_test
        self.findings: List[Dict[str, Any]] = []
        self._ancestors: List[ast.AST] = []
        # Scoped stacks for 1-hop taint tracking
        self._sql_tainted_scopes: List[Set[str]] = [set()]
        self._untrusted_var_scopes: List[Set[str]] = [set()]
        self._path_tainted_scopes: List[Set[str]] = [set()]
        self._safe_loop_var_scopes: List[Set[str]] = [set()]
        self._func_name_stack: List[str] = []
        self._func_has_path_guard_stack: List[bool] = [False]
        self._func_has_redir_guard_stack: List[bool] = [False]

    def _add(self, line: int, severity: str, cwe: str, rule: str, message: str) -> None:
        if _is_suppressed_at_line(self.lines, line, cwe, rule):
            return
        self.findings.append(
            _make_finding(
                rel_path=self.rel_path,
                line=line,
                severity=severity,
                cwe=cwe,
                rule=rule,
                message=message,
                lines=self.lines,
            )
        )

    def _is_tainted_sql_var(self, name: str) -> bool:
        for scope in reversed(self._sql_tainted_scopes):
            if name in scope:
                return True
        return False

    def _is_untrusted_var(self, name: str) -> bool:
        for scope in reversed(self._untrusted_var_scopes):
            if name in scope:
                return True
        return False

    def _is_path_tainted_var(self, name: str) -> bool:
        for scope in reversed(self._path_tainted_scopes):
            if name in scope:
                return True
        return False

    def _is_safe_loop_var(self, name: str) -> bool:
        for scope in reversed(self._safe_loop_var_scopes):
            if name in scope:
                return True
        return False

    def _has_nearby_path_guard(self, line: int) -> bool:
        if len(self._func_has_path_guard_stack) > 1:
            return self._func_has_path_guard_stack[-1]
        lo = max(0, line - 10)
        win = "\n".join(self.lines[lo:line])
        return bool(
            re.search(
                r"\b(?:is_safe_path|relative_to|commonpath|secure_filename)\b|\.resolve\s*\(|\bstartswith\s*\(",
                win,
            )
        )

    def _is_ssrf_tainted(self, node: ast.AST) -> bool:
        if _is_str_constant(node):
            return False
        if _ast_is_untrusted_req_source(node, allow_args_attr=True):
            return True
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                if self._is_untrusted_var(sub.id):
                    return True
                if UNTRUSTED_URL_VAR_RE.match(sub.id):
                    return True
            elif isinstance(sub, ast.Attribute):
                if UNTRUSTED_URL_VAR_RE.match(sub.attr):
                    return True
        return False

    def _is_path_component_tainted(self, node: ast.AST, allow_filename: bool = True) -> bool:
        if _is_str_constant(node):
            return False
        if _ast_is_untrusted_req_source(node, allow_args_attr=False):
            return True
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                if self._is_safe_loop_var(sub.id):
                    continue
                if self._is_untrusted_var(sub.id):
                    return True
                if UNTRUSTED_PATH_VAR_RE.match(sub.id):
                    if not allow_filename and sub.id.lower() in ("filename", "file_name"):
                        continue
                    return True
            elif isinstance(sub, ast.Attribute):
                if UNTRUSTED_PATH_VAR_RE.match(sub.attr):
                    if not allow_filename and sub.attr.lower() in ("filename", "file_name"):
                        continue
                    return True
        return False

    def _is_redirect_tainted(self, node: ast.AST) -> bool:
        if _is_str_constant(node):
            return False
        if _ast_is_untrusted_req_source(node, allow_args_attr=False):
            return True
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                if self._is_untrusted_var(sub.id):
                    return True
                if UNTRUSTED_REDIRECT_VAR_RE.match(sub.id):
                    return True
            elif isinstance(sub, ast.Attribute):
                if UNTRUSTED_REDIRECT_VAR_RE.match(sub.attr):
                    return True
        return False

    def _update_taint_on_assign(self, names: List[str], value: Optional[ast.AST]) -> None:
        if value is None:
            for nm in names:
                self._sql_tainted_scopes[-1].discard(nm)
                self._untrusted_var_scopes[-1].discard(nm)
                self._path_tainted_scopes[-1].discard(nm)
            return

        is_sql = _is_dynamic_string_expr(value) and _expr_contains_sql(value)
        is_untrusted = _ast_is_untrusted_req_source(value, allow_args_attr=False)
        if not is_untrusted and isinstance(value, ast.Call):
            dotted = _get_dotted_name(value.func)
            if dotted in ("urllib.request.Request", "Request") and value.args:
                if self._is_ssrf_tainted(value.args[0]):
                    is_untrusted = True
        is_join, join_parts = _ast_extract_path_join_parts(value)
        is_path_tainted = is_join and any(
            self._is_path_component_tainted(p, allow_filename=True) for p in join_parts
        )

        for nm in names:
            if is_sql:
                self._sql_tainted_scopes[-1].add(nm)
            else:
                self._sql_tainted_scopes[-1].discard(nm)
            if is_untrusted:
                self._untrusted_var_scopes[-1].add(nm)
            else:
                self._untrusted_var_scopes[-1].discard(nm)
            if is_path_tainted:
                self._path_tainted_scopes[-1].add(nm)
            else:
                self._path_tainted_scopes[-1].discard(nm)

    def generic_visit(self, node: ast.AST) -> None:
        self._ancestors.append(node)
        super().generic_visit(node)
        self._ancestors.pop()

    def _visit_func(self, node: Any) -> None:
        # 9. BUG-PY-MUTABLE: mutable default arguments
        all_defaults: List[Optional[ast.AST]] = list(node.args.defaults) + list(
            node.args.kw_defaults
        )
        for default in all_defaults:
            if _is_mutable_default(default):
                line = getattr(default, "lineno", node.lineno)
                self._add(
                    line=line,
                    severity="MEDIUM",
                    cwe="BUG",
                    rule="BUG-PY-MUTABLE",
                    message="Mutable default argument in '{}()'".format(node.name),
                )
                break  # 1 finding per function signature

        self._sql_tainted_scopes.append(set())
        self._untrusted_var_scopes.append(set())
        self._path_tainted_scopes.append(set())
        self._safe_loop_var_scopes.append(set())
        self._func_name_stack.append(node.name)
        self._func_has_path_guard_stack.append(_ast_has_call_names(node, _PATH_GUARD_CALLS))
        self._func_has_redir_guard_stack.append(_ast_has_call_names(node, _REDIRECT_GUARD_CALLS))
        self._ancestors.append(node)
        super().generic_visit(node)
        self._ancestors.pop()
        self._func_has_redir_guard_stack.pop()
        self._func_has_path_guard_stack.pop()
        self._func_name_stack.pop()
        self._safe_loop_var_scopes.pop()
        self._path_tainted_scopes.pop()
        self._untrusted_var_scopes.pop()
        self._sql_tainted_scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_func(node)

    def _visit_for_loop(self, node: Any) -> None:
        if not _ast_is_untrusted_req_source(node.iter, allow_args_attr=False):
            for nm in _collect_target_names(node.target):
                self._safe_loop_var_scopes[-1].add(nm)
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self._visit_for_loop(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_for_loop(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        names = [tgt.id for tgt in node.targets if isinstance(tgt, ast.Name)]
        self._update_taint_on_assign(names, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if isinstance(node.target, ast.Name):
            self._update_taint_on_assign([node.target.id], node.value)
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        # CWE-347 JWT Signature Bypass via options dict {"verify_signature": False}
        if _ast_has_verify_signature_false(node):
            self._add(
                line=node.lineno,
                severity="HIGH",
                cwe="CWE-347",
                rule="JWT-BYPASS",
                message="JWT signature verification disabled (verify_signature: False)",
            )
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        # 10. BUG-PY-BARE-EXCEPT
        if node.type is None:
            self._add(
                line=node.lineno,
                severity="MEDIUM",
                cwe="BUG",
                rule="BUG-PY-BARE-EXCEPT",
                message="Bare except catches SystemExit/KeyboardInterrupt",
            )
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        # 11. BUG-PY-AUTH-ASSERT (skip test files)
        if not self.is_test:
            tokens: List[str] = []
            for sub in ast.walk(node.test):
                if isinstance(sub, ast.Name):
                    tokens.append(sub.id)
                elif isinstance(sub, ast.Attribute):
                    tokens.append(sub.attr)
                elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    tokens.append(sub.value)
            if node.msg is not None:
                for sub in ast.walk(node.msg):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        tokens.append(sub.value)
            if any(AUTH_ASSERT_RE.search(tok) for tok in tokens):
                self._add(
                    line=node.lineno,
                    severity="MEDIUM",
                    cwe="BUG",
                    rule="BUG-PY-AUTH-ASSERT",
                    message="Auth/permission check uses assert (stripped under python -O)",
                )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        dotted = _get_dotted_name(node.func)
        line = node.lineno

        # 1. CWE-89 SQL Injection
        if isinstance(node.func, ast.Attribute) and node.func.attr in self.SQL_METHODS:
            sql_arg: Optional[ast.AST] = None
            if node.args:
                sql_arg = node.args[0]
            else:
                for kw_name in ("sql", "query", "statement"):
                    sql_arg = _get_keyword(node, kw_name)
                    if sql_arg is not None:
                        break
            if sql_arg is not None:
                if _is_dynamic_string_expr(sql_arg) and _expr_contains_sql(sql_arg):
                    self._add(
                        line=line,
                        severity="HIGH",
                        cwe="CWE-89",
                        rule="SQLI",
                        message="SQL query built via string interpolation in .{}()".format(
                            node.func.attr
                        ),
                    )
                elif isinstance(sql_arg, ast.Name) and self._is_tainted_sql_var(sql_arg.id):
                    self._add(
                        line=line,
                        severity="HIGH",
                        cwe="CWE-89",
                        rule="SQLI",
                        message="Dynamic SQL variable '{}' passed to .{}()".format(
                            sql_arg.id, node.func.attr
                        ),
                    )

        # 2. CWE-78 Command Injection
        if dotted in self.SUBPROCESS_FUNCS:
            sh_kw = _get_keyword(node, "shell")
            if sh_kw is not None and _is_bool_constant(sh_kw, True):
                cmd_arg = node.args[0] if node.args else _get_keyword(node, "args")
                if cmd_arg is not None and not _is_str_constant(cmd_arg):
                    if _is_dual_mode_shell_dispatch(node, self._ancestors):
                        self._add(
                            line=line,
                            severity="LOW",
                            cwe="CWE-78",
                            rule="CMD-INJ",
                            message="Dual-mode shell=True dispatch in {}".format(dotted),
                        )
                    else:
                        self._add(
                            line=line,
                            severity="HIGH",
                            cwe="CWE-78",
                            rule="CMD-INJ",
                            message="{}() with shell=True and non-literal command".format(dotted),
                        )
        elif dotted in self.SUBPROCESS_ALWAYS_SHELL:
            cmd_arg = node.args[0] if node.args else None
            if cmd_arg is not None and not _is_str_constant(cmd_arg):
                self._add(
                    line=line,
                    severity="HIGH",
                    cwe="CWE-78",
                    rule="CMD-INJ",
                    message="{}() executes shell command with non-literal arg".format(dotted),
                )
        elif dotted in ("os.system", "os.popen"):
            cmd_arg = node.args[0] if node.args else None
            if cmd_arg is not None and not _is_str_constant(cmd_arg):
                self._add(
                    line=line,
                    severity="HIGH",
                    cwe="CWE-78",
                    rule="CMD-INJ",
                    message="{}() called with non-literal shell command".format(dotted),
                )

        # 3. CWE-94 Code Injection (bare eval/exec only, skips ast.literal_eval / model.eval)
        if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
            first = node.args[0] if node.args else None
            if first is not None and not _is_str_constant(first):
                self._add(
                    line=line,
                    severity="HIGH",
                    cwe="CWE-94",
                    rule="CODE-INJ",
                    message="Dynamic {}() executes untrusted code".format(node.func.id),
                )

        # 4. CWE-502 Unsafe Deserialization
        if dotted in self.PICKLE_LOAD_FUNCS:
            self._add(
                line=line,
                severity="HIGH",
                cwe="CWE-502",
                rule="UNSAFE-DESER",
                message="Unsafe deserialization via {}()".format(dotted),
            )
        elif dotted == "yaml.unsafe_load":
            self._add(
                line=line,
                severity="HIGH",
                cwe="CWE-502",
                rule="UNSAFE-DESER",
                message="Unsafe YAML deserialization via yaml.unsafe_load()",
            )
        elif dotted == "yaml.load":
            loader_node = _get_keyword(node, "Loader")
            if loader_node is None and len(node.args) >= 2:
                loader_node = node.args[1]
            safe_loader = False
            if loader_node is not None:
                loader_name = _get_dotted_name(loader_node).split(".")[-1]
                if loader_name in self.SAFE_YAML_LOADERS:
                    safe_loader = True
            if not safe_loader:
                self._add(
                    line=line,
                    severity="HIGH",
                    cwe="CWE-502",
                    rule="UNSAFE-DESER",
                    message="yaml.load() without SafeLoader allows arbitrary code execution",
                )

        # 7. CWE-295 Disabled TLS Verification (skip JWT decode calls handled by CWE-347)
        is_jwt_call = "jwt" in dotted.lower() or dotted.endswith(".decode")
        verify_kw = _get_keyword(node, "verify")
        if verify_kw is not None and _is_bool_constant(verify_kw, False):
            if is_jwt_call:
                self._add(
                    line=line,
                    severity="HIGH",
                    cwe="CWE-347",
                    rule="JWT-BYPASS",
                    message="JWT signature verification disabled ({}(verify=False))".format(
                        dotted or "jwt.decode"
                    ),
                )
            elif not dotted.startswith("assert"):
                self._add(
                    line=line,
                    severity="HIGH",
                    cwe="CWE-295",
                    rule="TLS-NO-VERIFY",
                    message="TLS certificate verification disabled (verify=False)",
                )
        elif dotted == "ssl._create_unverified_context":
            self._add(
                line=line,
                severity="HIGH",
                cwe="CWE-295",
                rule="TLS-NO-VERIFY",
                message="Unverified SSL context disables TLS certificate checks",
            )

        # 8. CWE-327 Weak Crypto & Weak RNG in security contexts
        is_weak_hash = dotted in ("hashlib.md5", "hashlib.sha1")
        if dotted == "hashlib.new" and node.args and _is_str_constant(node.args[0]):
            algo = str(node.args[0].value).lower()
            if algo in ("md5", "sha1", "sha-1"):
                is_weak_hash = True
        if is_weak_hash:
            ctx = _window_text(self.lines, line, radius=3)
            fn_ctx = " ".join(self._func_name_stack)
            if CRYPTO_SENSITIVE_RE.search(ctx) or CRYPTO_SENSITIVE_RE.search(fn_ctx):
                self._add(
                    line=line,
                    severity="MEDIUM",
                    cwe="CWE-327",
                    rule="WEAK-CRYPTO",
                    message="Weak hash ({}) used in security/auth context".format(dotted),
                )

        if dotted in self.WEAK_RNG_FUNCS:
            ctx = _window_text(self.lines, line, radius=2)
            fn_ctx = " ".join(self._func_name_stack)
            if RNG_SENSITIVE_RE.search(ctx) or RNG_SENSITIVE_RE.search(fn_ctx):
                self._add(
                    line=line,
                    severity="MEDIUM",
                    cwe="CWE-327",
                    rule="WEAK-CRYPTO",
                    message="Non-cryptographic {}() used for secret/token generation".format(dotted),
                )

        # 12. CWE-918 SSRF
        if dotted in self.HTTP_CLIENT_FUNCS:
            url_arg: Optional[ast.AST] = _get_keyword(node, "url")
            if url_arg is None:
                if dotted.endswith(".request"):
                    url_arg = node.args[1] if len(node.args) >= 2 else None
                else:
                    url_arg = node.args[0] if node.args else None
            if url_arg is not None and self._is_ssrf_tainted(url_arg):
                self._add(
                    line=line,
                    severity="HIGH",
                    cwe="CWE-918",
                    rule="SSRF",
                    message="Untrusted/dynamic URL passed to {}() risks SSRF".format(dotted),
                )

        # 13. CWE-22 Path Traversal
        path_target: Optional[ast.AST] = None
        if dotted in self.PATH_IO_FUNCS:
            path_target = node.args[0] if node.args else _get_keyword(node, "file") or _get_keyword(node, "path")
        elif isinstance(node.func, ast.Attribute) and node.func.attr in self.PATH_IO_METHODS:
            path_target = node.func.value
        if path_target is not None and not self._has_nearby_path_guard(line):
            is_traversal = False
            is_join, join_parts = _ast_extract_path_join_parts(path_target)
            if is_join and any(
                self._is_path_component_tainted(p, allow_filename=True) for p in join_parts
            ):
                is_traversal = True
            elif isinstance(path_target, ast.Name) and self._is_path_tainted_var(path_target.id):
                is_traversal = True
            elif self._is_path_component_tainted(path_target, allow_filename=False):
                is_traversal = True
            if is_traversal:
                self._add(
                    line=line,
                    severity="HIGH",
                    cwe="CWE-22",
                    rule="PATH-TRAVERSAL",
                    message="Untrusted path used in file I/O without containment check",
                )

        # 14. CWE-347 JWT Signature Bypass (verify_signature=False, algorithms=["none"], algorithm="none")
        ver_sig_kw = _get_keyword(node, "verify_signature")
        if ver_sig_kw is not None and _is_bool_constant(ver_sig_kw, False):
            self._add(
                line=line,
                severity="HIGH",
                cwe="CWE-347",
                rule="JWT-BYPASS",
                message="JWT signature verification disabled (verify_signature=False)",
            )
        alg_kw = _get_keyword(node, "algorithms") or _get_keyword(node, "algorithm")
        if alg_kw is not None and _ast_has_none_algorithm(alg_kw):
            self._add(
                line=line,
                severity="HIGH",
                cwe="CWE-347",
                rule="JWT-BYPASS",
                message="JWT accepts insecure 'none' algorithm",
            )

        # 15. CWE-942 Wide-Open CORS + Credentials
        origins_kw = _get_keyword(node, "allow_origins") or _get_keyword(node, "origins")
        creds_kw = _get_keyword(node, "allow_credentials") or _get_keyword(node, "supports_credentials")
        if (
            origins_kw is not None
            and creds_kw is not None
            and _ast_has_wildcard_origin(origins_kw)
            and _is_bool_constant(creds_kw, True)
        ):
            self._add(
                line=line,
                severity="HIGH",
                cwe="CWE-942",
                rule="CORS-WILDCARD-CREDS",
                message="Wide-open CORS wildcard origin ('*') paired with credentials=True",
            )

        # 16. CWE-601 Open Redirect
        short_name = dotted.split(".")[-1] if dotted else ""
        if short_name in self.REDIRECT_FUNCS:
            if not (len(self._func_has_redir_guard_stack) > 1 and self._func_has_redir_guard_stack[-1]):
                redir_arg = (
                    (node.args[0] if node.args else None)
                    or _get_keyword(node, "url")
                    or _get_keyword(node, "location")
                )
                if redir_arg is not None and self._is_redirect_tainted(redir_arg):
                    self._add(
                        line=line,
                        severity="MEDIUM",
                        cwe="CWE-601",
                        rule="OPEN-REDIRECT",
                        message="Untrusted redirect target in {}() risks open redirect".format(
                            short_name
                        ),
                    )

        self.generic_visit(node)


def _audit_python(rel_path: str, text: str, lines: List[str]) -> List[Dict[str, Any]]:
    findings = _scan_secrets(rel_path, text, lines, is_python=True)
    findings.extend(_audit_cors_headers_text(rel_path, lines, is_python=True))
    try:
        tree = ast.parse(text, filename=rel_path)
    except (SyntaxError, ValueError, TypeError):
        return findings

    visitor = _PythonAuditor(rel_path=rel_path, lines=lines, is_test=_is_test_file(rel_path))
    visitor.visit(tree)
    findings.extend(visitor.findings)
    return findings


# ---------------------------------------------------------------------------
# JS / TS / JSX / TSX Analyzer
# ---------------------------------------------------------------------------

def _audit_js_ts(rel_path: str, text: str, lines: List[str]) -> List[Dict[str, Any]]:
    cleaned = _strip_c_style_comments(text)
    cleaned_lines = cleaned.splitlines()
    findings = _scan_secrets(
        rel_path, text, lines, is_python=False, cleaned_lines=cleaned_lines
    )

    def _add_at_offset(offset: int, severity: str, cwe: str, rule: str, message: str) -> None:
        line_no = _offset_to_line(cleaned, offset)
        if _is_suppressed_at_line(lines, line_no, cwe, rule):
            return
        findings.append(
            _make_finding(rel_path, line_no, severity, cwe, rule, message, lines)
        )

    # Pre-scan 1-hop untrusted variable assignments & path joins for CWE-918 / CWE-22 / CWE-601
    untrusted_vars: Set[str] = set()
    path_tainted_vars: Set[str] = set()
    for m in JS_VAR_ASSIGN_RE.finditer(cleaned):
        vname, rhs = m.group(1), m.group(2)
        if JS_UNTRUSTED_REQ_EXPR_RE.search(rhs):
            untrusted_vars.add(vname)
        if JS_PATH_JOIN_RE.search(rhs) and (
            JS_UNTRUSTED_REQ_EXPR_RE.search(rhs)
            or JS_UNTRUSTED_PATH_EXPR_RE.search(rhs)
            or any(
                tok in untrusted_vars
                for tok in re.findall(r"\b[A-Za-z_$][\w$]*\b", rhs)
            )
        ):
            path_tainted_vars.add(vname)

    def _js_refs_any(expr: str, names: Set[str]) -> bool:
        if not names:
            return False
        return any(tok in names for tok in re.findall(r"\b[A-Za-z_$][\w$]*\b", expr))

    # 1. CWE-89 SQL Injection
    for m in JS_SQLI_TEMPLATE_RE.finditer(cleaned):
        if SQL_KEYWORD_RE.search(m.group(1)):
            _add_at_offset(
                m.start(),
                "HIGH",
                "CWE-89",
                "SQLI",
                "SQL query uses template literal interpolation",
            )
    for m in JS_SQLI_CONCAT_RE.finditer(cleaned):
        frag = (m.group(2) or "") + " " + (m.group(4) or "")
        if SQL_KEYWORD_RE.search(frag):
            _add_at_offset(
                m.start(),
                "HIGH",
                "CWE-89",
                "SQLI",
                "SQL query built via string concatenation",
            )

    # 2. CWE-78 Command Injection
    has_child_process = bool(JS_CHILD_PROC_IMPORT_RE.search(cleaned))
    seen_cmd_lines: Set[int] = set()
    for pat, needs_import in (
        (JS_CP_EXEC_QUALIFIED_RE, False),
        (JS_EXECSYNC_RE, False),
        (JS_EXEC_BARE_RE, True),
    ):
        if needs_import and not has_child_process:
            continue
        for m in pat.finditer(cleaned):
            arg_expr = m.group(1).split(",")[0].strip()
            if _is_js_static_literal(arg_expr):
                continue
            ln = _offset_to_line(cleaned, m.start())
            if ln in seen_cmd_lines:
                continue
            seen_cmd_lines.add(ln)
            _add_at_offset(
                m.start(),
                "HIGH",
                "CWE-78",
                "CMD-INJ",
                "Shell exec with dynamic command argument",
            )

    # 3. CWE-94 Code Injection
    for m in JS_EVAL_RE.finditer(cleaned):
        arg_expr = m.group(1).strip()
        if not _is_js_static_literal(arg_expr):
            _add_at_offset(
                m.start(),
                "HIGH",
                "CWE-94",
                "CODE-INJ",
                "Dynamic eval() executes untrusted code",
            )
    for m in JS_NEW_FUNC_RE.finditer(cleaned):
        _add_at_offset(
            m.start(),
            "HIGH",
            "CWE-94",
            "CODE-INJ",
            "new Function() executes dynamic code string",
        )

    # 5. CWE-79 XSS
    for m in JS_DANGEROUS_HTML_RE.finditer(cleaned):
        _add_at_offset(
            m.start(),
            "HIGH",
            "CWE-79",
            "XSS",
            "dangerouslySetInnerHTML risks cross-site scripting",
        )
    for m in JS_INNER_HTML_RE.finditer(cleaned):
        rhs = m.group(1).strip().rstrip(";,)")
        if not rhs or rhs in ('""', "''", "``"):
            continue
        if _is_js_static_literal(rhs):
            continue
        _add_at_offset(
            m.start(),
            "HIGH",
            "CWE-79",
            "XSS",
            "Dynamic assignment to .innerHTML risks XSS",
        )
    for m in JS_DOC_WRITE_RE.finditer(cleaned):
        _add_at_offset(
            m.start(),
            "HIGH",
            "CWE-79",
            "XSS",
            "document.write() risks cross-site scripting",
        )

    # 7. CWE-295 Disabled TLS Verification
    for m in JS_TLS_REJECT_RE.finditer(cleaned):
        _add_at_offset(
            m.start(),
            "HIGH",
            "CWE-295",
            "TLS-NO-VERIFY",
            "TLS verification disabled (rejectUnauthorized: false)",
        )
    for m in JS_NODE_TLS_ENV_RE.finditer(cleaned):
        _add_at_offset(
            m.start(),
            "HIGH",
            "CWE-295",
            "TLS-NO-VERIFY",
            "NODE_TLS_REJECT_UNAUTHORIZED='0' disables TLS verification",
        )

    # 8. CWE-327 Weak Crypto / Weak RNG
    for m in JS_WEAK_HASH_RE.finditer(cleaned):
        ln = _offset_to_line(cleaned, m.start())
        if CRYPTO_SENSITIVE_RE.search(_window_text(cleaned_lines, ln, radius=3)):
            _add_at_offset(
                m.start(),
                "MEDIUM",
                "CWE-327",
                "WEAK-CRYPTO",
                "Weak hash (md5/sha1) used in security/auth context",
            )
    for m in JS_MATH_RANDOM_RE.finditer(cleaned):
        ln = _offset_to_line(cleaned, m.start())
        if RNG_SENSITIVE_RE.search(_window_text(cleaned_lines, ln, radius=2)):
            _add_at_offset(
                m.start(),
                "MEDIUM",
                "CWE-327",
                "WEAK-CRYPTO",
                "Math.random() used for secret/token generation",
            )

    # 12. CWE-918 SSRF
    for m in JS_SSRF_CALL_RE.finditer(cleaned):
        raw_args = m.group(1)
        first_arg = raw_args.split(",")[0].strip()
        if not first_arg or _is_js_static_literal(first_arg):
            continue
        target_expr = raw_args if first_arg.startswith("{") else first_arg
        if (
            JS_UNTRUSTED_REQ_EXPR_RE.search(target_expr)
            or JS_UNTRUSTED_URL_EXPR_RE.search(target_expr)
            or _js_refs_any(target_expr, untrusted_vars)
        ):
            _add_at_offset(
                m.start(),
                "HIGH",
                "CWE-918",
                "SSRF",
                "Untrusted/dynamic URL passed to HTTP client risks SSRF",
            )

    # 13. CWE-22 Path Traversal
    for m in JS_FS_SINK_RE.finditer(cleaned):
        raw_args = m.group(1)
        first_arg = raw_args.split(",")[0].strip()
        ln = _offset_to_line(cleaned, m.start())
        guard_win = "\n".join(cleaned_lines[max(0, ln - 10) : ln])
        if JS_PATH_GUARD_RE.search(guard_win):
            continue
        has_join_taint = JS_PATH_JOIN_RE.search(raw_args) and (
            JS_UNTRUSTED_REQ_EXPR_RE.search(raw_args)
            or JS_UNTRUSTED_PATH_EXPR_RE.search(raw_args)
            or _js_refs_any(raw_args, untrusted_vars)
        )
        has_direct_taint = (
            _js_refs_any(first_arg, path_tainted_vars)
            or bool(JS_UNTRUSTED_REQ_EXPR_RE.search(first_arg))
        )
        if has_join_taint or has_direct_taint:
            _add_at_offset(
                m.start(),
                "HIGH",
                "CWE-22",
                "PATH-TRAVERSAL",
                "Untrusted path passed to filesystem I/O without containment check",
            )

    # 14. CWE-347 JWT Signature Bypass
    for pat, msg in (
        (JS_JWT_VERIFY_SIG_FALSE_RE, "JWT signature verification disabled (verify_signature: false)"),
        (JS_JWT_DECODE_VERIFY_FALSE_RE, "JWT signature verification disabled (verify: false)"),
        (JS_JWT_ALG_NONE_RE, "JWT accepts insecure 'none' algorithm"),
    ):
        for m in pat.finditer(cleaned):
            _add_at_offset(m.start(), "HIGH", "CWE-347", "JWT-BYPASS", msg)

    # 15. CWE-942 Wide-Open CORS + Credentials
    for m in JS_CORS_OBJ_RE.finditer(cleaned):
        block = m.group(0)
        om = JS_CORS_ORIGIN_WILD_RE.search(block)
        if om and JS_CORS_CREDS_TRUE_RE.search(block):
            _add_at_offset(
                m.start() + om.start(),
                "HIGH",
                "CWE-942",
                "CORS-WILDCARD-CREDS",
                "Wide-open CORS origin ('*'/true) paired with credentials: true",
            )
    findings.extend(
        _audit_cors_headers_text(rel_path, lines, scan_lines=cleaned_lines, is_python=False)
    )

    # 16. CWE-601 Open Redirect
    for m in JS_REDIRECT_RE.finditer(cleaned):
        raw_args = m.group(1).strip()
        if not raw_args or _is_js_static_literal(raw_args):
            continue
        if (
            JS_UNTRUSTED_REQ_EXPR_RE.search(raw_args)
            or JS_UNTRUSTED_REDIR_EXPR_RE.search(raw_args)
            or _js_refs_any(raw_args, untrusted_vars)
        ):
            _add_at_offset(
                m.start(),
                "MEDIUM",
                "CWE-601",
                "OPEN-REDIRECT",
                "Untrusted redirect target passed to redirect() risks open redirect",
            )

    return findings


# ---------------------------------------------------------------------------
# Go & Rust Analyzers
# ---------------------------------------------------------------------------

def _audit_go(rel_path: str, text: str, lines: List[str]) -> List[Dict[str, Any]]:
    cleaned = _strip_c_style_comments(text)
    cleaned_lines = cleaned.splitlines()
    findings = _scan_secrets(
        rel_path, text, lines, is_python=False, cleaned_lines=cleaned_lines
    )

    def _add(offset: int, severity: str, cwe: str, rule: str, message: str) -> None:
        ln = _offset_to_line(cleaned, offset)
        if _is_suppressed_at_line(lines, ln, cwe, rule):
            return
        findings.append(_make_finding(rel_path, ln, severity, cwe, rule, message, lines))

    for m in GO_SQLI_SPRINTF_RE.finditer(cleaned):
        fmt_str = (m.group(1) or "") + (m.group(2) or "")
        if SQL_KEYWORD_RE.search(fmt_str):
            _add(m.start(), "HIGH", "CWE-89", "SQLI", "SQL query built via fmt.Sprintf()")
    for m in GO_SQLI_CONCAT_RE.finditer(cleaned):
        if SQL_KEYWORD_RE.search(m.group(1)):
            _add(m.start(), "HIGH", "CWE-89", "SQLI", "SQL query built via string concatenation")
    for m in GO_CMD_SHELL_RE.finditer(cleaned):
        arg = m.group(1).strip()
        if not (arg.startswith('"') and arg.endswith('"') and "+" not in arg):
            _add(m.start(), "HIGH", "CWE-78", "CMD-INJ", "Shell command executed with dynamic arg")
    for m in GO_TLS_INSECURE_RE.finditer(cleaned):
        _add(m.start(), "HIGH", "CWE-295", "TLS-NO-VERIFY", "TLS verification disabled (InsecureSkipVerify: true)")
    for m in GO_WEAK_HASH_RE.finditer(cleaned):
        ln = _offset_to_line(cleaned, m.start())
        if CRYPTO_SENSITIVE_RE.search(_window_text(cleaned_lines, ln, radius=3)):
            _add(m.start(), "MEDIUM", "CWE-327", "WEAK-CRYPTO", "Weak hash (md5/sha1) used in security context")

    return findings


def _audit_rust(rel_path: str, text: str, lines: List[str]) -> List[Dict[str, Any]]:
    cleaned = _strip_c_style_comments(text)
    cleaned_lines = cleaned.splitlines()
    findings = _scan_secrets(
        rel_path, text, lines, is_python=False, cleaned_lines=cleaned_lines
    )

    def _add(offset: int, severity: str, cwe: str, rule: str, message: str) -> None:
        ln = _offset_to_line(cleaned, offset)
        if _is_suppressed_at_line(lines, ln, cwe, rule):
            return
        findings.append(_make_finding(rel_path, ln, severity, cwe, rule, message, lines))

    for m in RUST_SQLI_FORMAT_RE.finditer(cleaned):
        if SQL_KEYWORD_RE.search(m.group(1)):
            _add(m.start(), "HIGH", "CWE-89", "SQLI", "SQL query built via format!() macro")
    for m in RUST_TLS_INSECURE_RE.finditer(cleaned):
        _add(m.start(), "HIGH", "CWE-295", "TLS-NO-VERIFY", "TLS verification disabled (danger_accept_invalid_certs)")
    for m in RUST_CMD_SHELL_RE.finditer(cleaned):
        arg = m.group(1).strip()
        if not (arg.startswith('"') and arg.endswith('"')):
            _add(m.start(), "HIGH", "CWE-78", "CMD-INJ", "Shell command executed with dynamic arg")

    return findings


# ---------------------------------------------------------------------------
# Supply-Chain Analyzers (CWE-200 Unignored Secret Files & CWE-506 Install Scripts)
# ---------------------------------------------------------------------------

def _is_live_secret_filename(name: str) -> bool:
    low = name.lower()
    if low in SAFE_ENV_FILENAMES:
        return False
    for safe_suf in (".example", ".sample", ".template", ".dist"):
        if low.endswith(safe_suf):
            return False
    if low in LIVE_SECRET_EXACT_NAMES:
        return True
    if low.startswith(".env."):
        return True
    if Path(low).suffix in LIVE_SECRET_EXTS:
        return True
    return False


def _parse_gitignore_lines(text: str) -> List[Tuple[str, bool, bool]]:
    rules: List[Tuple[str, bool, bool]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = False
        if line.startswith("!"):
            negated = True
            line = line[1:].strip()
            if not line:
                continue
        dir_only = line.endswith("/")
        if dir_only:
            line = line.rstrip("/")
        if line.startswith("./"):
            line = line[2:]
        if line.startswith("/"):
            line = line[1:]
        if line:
            rules.append((line, negated, dir_only))
    return rules


def _load_gitignore_rules(root: Path) -> List[Tuple[str, bool, bool]]:
    """Collect .gitignore rules from git repo root down to root (plus .git/info/exclude)."""
    root = root.resolve()
    chain: List[Path] = [root]
    cur = root
    git_dir: Optional[Path] = None
    if (cur / ".git").exists():
        git_dir = cur / ".git"
    else:
        for parent in cur.parents:
            chain.append(parent)
            if (parent / ".git").exists():
                git_dir = parent / ".git"
                break
        if git_dir is None:
            # Not inside a git repo — only check root/.gitignore
            chain = [root]

    rules: List[Tuple[str, bool, bool]] = []
    if git_dir is not None and git_dir.is_dir():
        excl = git_dir / "info" / "exclude"
        if excl.is_file():
            txt = vibe_common.read_text_safe(excl, max_bytes=128 * 1024)
            if txt:
                rules.extend(_parse_gitignore_lines(txt))

    for d in reversed(chain):
        gi = d / ".gitignore"
        if gi.is_file():
            txt = vibe_common.read_text_safe(gi, max_bytes=128 * 1024)
            if txt:
                rules.extend(_parse_gitignore_lines(txt))
    return rules


def _is_ignored_by_gitignore(filename: str, rules: List[Tuple[str, bool, bool]]) -> bool:
    ignored = False
    for pat, negated, dir_only in rules:
        if dir_only:
            continue
        candidates = [pat]
        if pat.startswith("**/"):
            candidates.append(pat[3:])
        matched = any(fnmatch.fnmatch(filename, c) for c in candidates)
        if matched:
            ignored = not negated
    return ignored


def _audit_unignored_secret_files(root: Path) -> List[Dict[str, Any]]:
    """Flag live secret files (.env*, *.pem, *.key, id_rsa) in root not covered by .gitignore."""
    root = root.resolve()
    if not root.is_dir():
        return []
    secret_files: List[Path] = []
    try:
        for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file() and _is_live_secret_filename(entry.name):
                secret_files.append(entry)
    except OSError:
        return []

    if not secret_files:
        return []

    rules = _load_gitignore_rules(root)
    findings: List[Dict[str, Any]] = []
    for p in secret_files:
        if _is_ignored_by_gitignore(p.name, rules):
            continue
        findings.append(
            _make_finding(
                rel_path=p.name,
                line=1,
                severity="HIGH",
                cwe="CWE-200",
                rule="unignored-secret-file",
                message="Live secret file '{}' exists on disk and is not covered by .gitignore".format(
                    p.name
                ),
                lines=[],
            )
        )
    return findings


def _audit_package_json(rel_path: str, text: str, lines: List[str]) -> List[Dict[str, Any]]:
    """Inspect package.json install hooks for suspicious shell downloaders or encoded payloads."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return []

    findings: List[Dict[str, Any]] = []
    for hook in INSTALL_SCRIPT_HOOKS:
        cmd = scripts.get(hook)
        if not isinstance(cmd, str) or not cmd.strip():
            continue
        for desc, pat in SUSPICIOUS_INSTALL_PATTERNS:
            if pat.search(cmd):
                hook_line = 1
                needle = '"{}"'.format(hook)
                for idx, ln_text in enumerate(lines, start=1):
                    if needle in ln_text:
                        hook_line = idx
                        break
                findings.append(
                    _make_finding(
                        rel_path=rel_path,
                        line=hook_line,
                        severity="HIGH",
                        cwe="CWE-506",
                        rule="suspicious-install-script",
                        message="Suspicious {} script executes {}".format(hook, desc),
                        lines=lines,
                    )
                )
                break
    return findings


# ---------------------------------------------------------------------------
# Public API (used by vibe_ship.py & standalone CLI)
# ---------------------------------------------------------------------------

def _dedupe_findings(findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Set[Tuple[str, int, str, str]] = set()
    unique: List[Dict[str, Any]] = []
    for f in findings:
        key = (f["file"], int(f["line"]), f["cwe"], f["rule"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(f)
    unique.sort(
        key=lambda x: (-SEVERITY_RANK.get(x["severity"], 0), x["file"], int(x["line"]), x["rule"])
    )
    return unique


def _audit_single_file(path: Path, root: Path) -> Tuple[List[Dict[str, Any]], int]:
    text = vibe_common.read_text_safe(path, max_bytes=512 * 1024)
    if text is None:
        return [], 0

    rel = vibe_common.rel_posix(path, root)
    lines = text.splitlines()
    ext = path.suffix.lower()

    if ext in PYTHON_EXTS:
        found = _audit_python(rel, text, lines)
    elif ext in JS_TS_EXTS:
        found = _audit_js_ts(rel, text, lines)
    elif ext in GO_EXTS:
        found = _audit_go(rel, text, lines)
    elif ext in RUST_EXTS:
        found = _audit_rust(rel, text, lines)
    elif ext in SECRET_ONLY_EXTS:
        found = _scan_secrets(rel, text, lines, is_python=(ext in {".sh", ".bash", ".yaml", ".yml", ".toml"}))
        if path.name.lower() == "package.json":
            found.extend(_audit_package_json(rel, text, lines))
    else:
        found = []
    return found, len(text)


def _collect_audit_files(root: Path, files: Optional[List[Path]] = None) -> List[Path]:
    if files:
        resolved: List[Path] = []
        seen: Set[Path] = set()
        for f in files:
            p = f if f.is_absolute() else (root / f)
            p = p.resolve()
            if p.is_file() and p not in seen:
                seen.add(p)
                resolved.append(p)
        return resolved
    return vibe_common.iter_source_files(root, include_exts=AUDITED_EXTS)


def audit_repo_with_stats(
    root: Path,
    files: Optional[List[Path]] = None,
    min_severity: str = DEFAULT_MIN_SEVERITY,
) -> Tuple[List[Dict[str, Any]], int, int]:
    """Run CWE & bug audit returning (findings, files_scanned, total_raw_chars)."""
    root = root.resolve()
    min_rank = SEVERITY_RANK.get(min_severity.strip().upper(), SEVERITY_RANK["MEDIUM"])
    cfg = vibe_common.load_vibe_config(root)
    raw_ignored = cfg.get("audit_ignore_rules") or []
    ignored_rules: Set[str] = {
        str(r).strip().upper()
        for r in raw_ignored
        if isinstance(r, str) and r.strip()
    }
    targets = _collect_audit_files(root, files=files)

    all_findings: List[Dict[str, Any]] = []
    total_chars = 0

    def _keep(item: Dict[str, Any]) -> bool:
        if SEVERITY_RANK.get(item["severity"], 0) < min_rank:
            return False
        if ignored_rules and (
            item["cwe"].upper() in ignored_rules
            or item["rule"].upper() in ignored_rules
        ):
            return False
        return True

    for fpath in targets:
        found, chars = _audit_single_file(fpath, root)
        total_chars += chars
        for item in found:
            if _keep(item):
                all_findings.append(item)

    if files is None:
        for item in _audit_unignored_secret_files(root):
            if _keep(item):
                all_findings.append(item)

    return _dedupe_findings(all_findings), len(targets), total_chars


def audit_repo(
    root: Path,
    files: Optional[List[Path]] = None,
    min_severity: str = DEFAULT_MIN_SEVERITY,
) -> List[Dict[str, Any]]:
    """Public API: Audit repository or explicit files and return sorted finding dicts.

    Each finding has: file, line, severity, cwe, rule, message, snippet.
    """
    findings, _files_scanned, _raw_chars = audit_repo_with_stats(
        root=root,
        files=files,
        min_severity=min_severity,
    )
    return findings


# ---------------------------------------------------------------------------
# Compact LLM-Optimized Output Renderer & CLI
# ---------------------------------------------------------------------------

def _render_audit_report(
    repo_name: str,
    findings: List[Dict[str, Any]],
    files_scanned: int,
    elapsed_ms: int,
    budget: int,
    strict: bool,
) -> str:
    high_cnt = sum(1 for f in findings if f["severity"] == "HIGH")
    med_cnt = sum(1 for f in findings if f["severity"] == "MEDIUM")
    low_cnt = sum(1 for f in findings if f["severity"] == "LOW")

    blocked = high_cnt > 0 or (strict and med_cnt > 0)
    if blocked:
        status = "FAIL"
    elif med_cnt > 0 or low_cnt > 0:
        status = "WARN"
    else:
        status = "PASS"

    counts = "{} HIGH, {} MED".format(high_cnt, med_cnt)
    if low_cnt > 0:
        counts += ", {} LOW".format(low_cnt)

    header = "# VIBE AUDIT: {} [{} | {} | {} files | {}ms]".format(
        repo_name, status, counts, files_scanned, elapsed_ms
    )
    if not findings:
        return header

    lines: List[str] = [header]
    max_chars = max(200, int(budget * 3.7))
    used_chars = len(header) + 1
    shown = 0

    for f in findings:
        head = "[{}] {} {} {}:{} - {}".format(
            f["severity"], f["cwe"], f["rule"], f["file"], f["line"], f["message"]
        )
        snip = "  | {}".format(f["snippet"]) if f.get("snippet") else ""
        block_len = len(head) + 1 + (len(snip) + 1 if snip else 0)
        if shown > 0 and used_chars + block_len + 48 > max_chars:
            rem = len(findings) - shown
            lines.append("... (+{} more findings truncated by --budget)".format(rem))
            break
        lines.append(head)
        if snip:
            lines.append(snip)
        used_chars += block_len
        shown += 1

    return "\n".join(lines)


def _parse_files_arg(raw_files: Optional[str], base_dir: Path) -> Optional[List[Path]]:
    if not raw_files:
        return None
    out: List[Path] = []
    for part in raw_files.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        p = Path(cleaned).expanduser()
        if not p.is_absolute():
            p = (base_dir / p).resolve()
        else:
            p = p.resolve()
        out.append(p)
    return out or None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_audit.py",
        description="Zero-token local CWE security & silent-bug static analyzer (Python, JS/TS, Go, Rust).",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Repository root, directory, or single file to audit (default: .)",
    )
    parser.add_argument(
        "--files",
        default=None,
        metavar="F1,F2",
        help="Comma-separated list of specific files to audit",
    )
    parser.add_argument(
        "--min-severity",
        choices=("low", "medium", "high"),
        default=DEFAULT_MIN_SEVERITY,
        help="Minimum severity to report: low, medium, high (default: medium)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero on MEDIUM findings in addition to HIGH",
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=DEFAULT_BUDGET,
        help="Strict maximum output token budget (default: 1000)",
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

    if args.budget < 60:
        sys.stderr.write("error: --budget must be >= 60\n")
        return 2

    target_path = Path(args.path).expanduser().resolve()
    if not target_path.exists():
        sys.stderr.write("error: path does not exist: {}\n".format(args.path))
        return 2

    t0 = time.monotonic()
    explicit_files: Optional[List[Path]] = None
    if target_path.is_file():
        root = target_path.parent
        explicit_files = [target_path]
    else:
        root = target_path

    if args.files:
        parsed_files = _parse_files_arg(args.files, root)
        if parsed_files:
            missing = [str(p) for p in parsed_files if not p.exists()]
            if missing:
                sys.stderr.write("error: file(s) not found: {}\n".format(", ".join(missing)))
                return 2
            explicit_files = parsed_files

    findings, files_scanned, raw_chars = audit_repo_with_stats(
        root=root,
        files=explicit_files,
        min_severity=args.min_severity,
    )
    elapsed_ms = max(1, int(round((time.monotonic() - t0) * 1000.0)))
    repo_name = root.name or str(root)

    report = _render_audit_report(
        repo_name=repo_name,
        findings=findings,
        files_scanned=files_scanned,
        elapsed_ms=elapsed_ms,
        budget=args.budget,
        strict=bool(args.strict),
    )

    high_cnt = sum(1 for f in findings if f["severity"] == "HIGH")
    med_cnt = sum(1 for f in findings if f["severity"] == "MEDIUM")
    stats = vibe_common.record_telemetry(
        tool="vibe_audit",
        raw_chars=max(raw_chars, len(report)),
        out_chars=len(report),
        root=root,
        detail="{}H/{}M in {} files".format(high_cnt, med_cnt, files_scanned),
        persist=not args.no_telemetry,
    )
    footer = vibe_common.format_savings_footer(
        stats, extra="{} files | {}ms".format(files_scanned, elapsed_ms)
    )
    sys.stdout.write(report + "\n" + footer + "\n")

    if high_cnt > 0 or (args.strict and med_cnt > 0):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
