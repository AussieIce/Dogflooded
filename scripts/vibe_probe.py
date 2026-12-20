#!/usr/bin/env python3
"""Vibe Overdrive v6 — Zero-Token Localhost Web/API Runtime Smoke Prober.

Probes an HTTP/HTTPS URL, checks for broken-app markers, verifies same-origin
<script>/<link rel="stylesheet"> assets (capped at 12), and optionally validates
API endpoints (HTTP 2xx + valid JSON when content-type is JSON).
"""
from __future__ import annotations

import argparse
import html.parser
import json
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import vibe_common  # noqa: E402

ALLOWED_SCHEMES = ("http", "https")
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_SUB_BYTES = 256 * 1024
MAX_ASSETS = 12
USER_AGENT = "VibeProbe/6.0"

BROKEN_MARKERS: Tuple[str, ...] = (
    "Internal Server Error",
    "Unhandled Runtime Error",
    "Cannot GET /",
    "Traceback (most recent call last)",
)


def _is_local_host(host: str) -> bool:
    """True iff every address the host resolves to is loopback / private / link-local."""
    import ipaddress
    import socket
    h = (host or "").strip().strip("[]").lower()
    if not h:
        return False
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        infos = socket.getaddrinfo(h, None)
    except (OSError, UnicodeError):
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        except ValueError:
            return False
        if not (ip.is_loopback or ip.is_private or ip.is_link_local):
            return False
    return True


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow HTTP redirects only to http/https schemes (and local hosts unless allow_remote)."""

    def __init__(self, allow_remote: bool = False) -> None:
        super().__init__()
        self.allow_remote = allow_remote

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme.lower() not in ALLOWED_SCHEMES:
            raise urllib.error.URLError("blocked redirect to disallowed scheme: {}".format(parsed.scheme or "none"))
        if not self.allow_remote and not _is_local_host(parsed.hostname or ""):
            raise urllib.error.URLError("blocked redirect to non-local host: {}".format(parsed.hostname))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _HtmlAssetParser(html.parser.HTMLParser):
    """Extract <title>, <script src>, and <link rel='stylesheet' href> in one pass."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_title = False
        self._title_parts: List[str] = []
        self.assets: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = True
            return
        attr_map: Dict[str, str] = {}
        for k, v in attrs:
            if k and v is not None:
                attr_map[k.lower()] = v.strip()
        if t == "script":
            src = attr_map.get("src", "")
            if src:
                self.assets.append(src)
        elif t == "link":
            rel_tokens = set(attr_map.get("rel", "").lower().split())
            href = attr_map.get("href", "")
            if "stylesheet" in rel_tokens and href:
                self.assets.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title and len(self._title_parts) < 16:
            self._title_parts.append(data)

    @property
    def title(self) -> str:
        raw = " ".join("".join(self._title_parts).split()).strip()
        if len(raw) > 64:
            return raw[:61] + "..."
        return raw


def _validate_http_url(url: str) -> Tuple[Optional[urllib.parse.SplitResult], Optional[str]]:
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        return None, "unsupported scheme {!r} (only http/https allowed)".format(scheme or "none")
    if not parsed.netloc:
        return None, "missing host in URL {!r}".format(url)
    return parsed, None


def _build_opener(allow_remote: bool = False) -> urllib.request.OpenerDirector:
    # Ignore env proxies so localhost probes are never routed through a remote proxy.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafeRedirectHandler(allow_remote))


def _fetch_url(
    opener: urllib.request.OpenerDirector,
    url: str,
    timeout: float,
    max_bytes: int,
) -> Dict[str, Any]:
    """Fetch a URL safely and return structured result without raising."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(max_bytes)
            ms = int(round((time.monotonic() - t0) * 1000))
            status = int(getattr(resp, "status", resp.getcode() or 0))
            reason = getattr(resp, "reason", "") or ""
            ctype = resp.headers.get("Content-Type", "") if resp.headers else ""
            final_url = resp.geturl() or url
            return {
                "ok": True,
                "status": status,
                "reason": reason,
                "ms": ms,
                "content_type": ctype,
                "body": body,
                "final_url": final_url,
                "error": "",
            }
    except urllib.error.HTTPError as exc:
        ms = int(round((time.monotonic() - t0) * 1000))
        try:
            body = exc.read(max_bytes)
        except Exception:
            body = b""
        ctype = exc.headers.get("Content-Type", "") if exc.headers else ""
        return {
            "ok": False,
            "status": int(exc.code),
            "reason": str(exc.reason or ""),
            "ms": ms,
            "content_type": ctype,
            "body": body,
            "final_url": exc.geturl() or url,
            "error": "HTTP {} {}".format(exc.code, exc.reason or "").strip(),
        }
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, ValueError) as exc:
        ms = int(round((time.monotonic() - t0) * 1000))
        reason = getattr(exc, "reason", exc)
        return {
            "ok": False,
            "status": 0,
            "reason": "",
            "ms": ms,
            "content_type": "",
            "body": b"",
            "final_url": url,
            "error": str(reason),
        }


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return "{}B".format(num_bytes)
    if num_bytes < 1024 * 1024:
        return "{:.1f}KB".format(num_bytes / 1024.0)
    return "{:.2f}MB".format(num_bytes / (1024.0 * 1024.0))


def _short_path(url: str) -> str:
    p = urllib.parse.urlsplit(url)
    path = p.path or "/"
    if p.query:
        return "{}?{}".format(path, p.query)
    return path


def _is_html_response(content_type: str, body: bytes) -> bool:
    if "html" in content_type.lower():
        return True
    head = body[:256].lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html")


def _detect_project_root() -> Optional[Path]:
    """Return project root only if cwd is inside an actual project (avoid polluting arbitrary dirs)."""
    root = vibe_common.find_repo_root(Path.cwd())
    if (root / ".git").exists() or (root / ".vibe").exists():
        return root
    return None


def _parse_api_args(raw_apis: Optional[List[str]]) -> List[str]:
    endpoints: List[str] = []
    if not raw_apis:
        return endpoints
    for item in raw_apis:
        for part in item.split(","):
            ep = part.strip()
            if ep:
                endpoints.append(ep)
    return endpoints


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_probe.py",
        description="Zero-token localhost HTTP/HTML/asset/API runtime smoke prober.",
    )
    parser.add_argument("url", help="Target http:// or https:// URL to probe.")
    parser.add_argument(
        "--api",
        action="append",
        default=None,
        help="Comma-separated (or repeatable) API paths to verify (HTTP 2xx + valid JSON).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="Per-request timeout in seconds (default: 5).",
    )
    parser.add_argument(
        "--no-assets",
        action="store_true",
        help="Skip probing same-origin <script>/<link rel='stylesheet'> assets.",
    )
    parser.add_argument(
        "--expect-text",
        default=None,
        help="Require this exact substring to appear in the fetched response body.",
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow non-local (public internet) hosts. Default: loopback/private hosts only.",
    )
    parser.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Do not append token-savings telemetry to .vibe/telemetry.jsonl.",
    )
    return parser


def main(argv: List[str]) -> int:
    vibe_common.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.timeout <= 0:
        sys.stderr.write("[vibe_probe] --timeout must be > 0\n")
        return 1

    parsed, err = _validate_http_url(args.url)
    if err or parsed is None:
        sys.stderr.write("[vibe_probe] {}\n".format(err))
        return 1

    if not args.allow_remote and not _is_local_host(parsed.hostname or ""):
        sys.stderr.write(
            "[vibe_probe] refusing non-local host {!r} (pass --allow-remote to override)\n".format(parsed.hostname)
        )
        return 1

    opener = _build_opener(bool(args.allow_remote))
    raw_chars = 0
    failures: List[str] = []

    res = _fetch_url(opener, args.url, args.timeout, MAX_PAGE_BYTES)
    body_bytes: bytes = res["body"]
    raw_chars += len(body_bytes)
    status = int(res["status"])
    reason = str(res["reason"])
    ms = int(res["ms"])
    ctype = str(res["content_type"]).split(";")[0].strip() or "unknown"
    final_url = str(res["final_url"])

    if status == 0:
        failures.append("request: {}".format(res["error"]))
    elif status >= 400:
        failures.append("status: HTTP {} {}".format(status, reason).strip())

    body_text = body_bytes.decode("utf-8", errors="replace") if body_bytes else ""
    for marker in BROKEN_MARKERS:
        if marker in body_text:
            failures.append("marker: {}".format(marker))

    if args.expect_text is not None and args.expect_text not in body_text:
        preview = args.expect_text if len(args.expect_text) <= 40 else args.expect_text[:37] + "..."
        failures.append("expect: {!r} not found".format(preview))

    # Parse HTML for <title> and same-origin local assets
    title = ""
    asset_total = 0
    asset_ok = 0
    is_html = status > 0 and _is_html_response(ctype, body_bytes)

    if is_html and body_text:
        html_parser = _HtmlAssetParser()
        try:
            html_parser.feed(body_text)
        except Exception:
            pass
        title = html_parser.title

        if not args.no_assets:
            final_parsed = urllib.parse.urlsplit(final_url)
            origin_key = (final_parsed.scheme.lower(), final_parsed.netloc.lower())
            seen: Set[str] = set()
            same_origin_urls: List[str] = []
            for ref in html_parser.assets:
                abs_url = urllib.parse.urljoin(final_url, ref)
                u = urllib.parse.urlsplit(abs_url)
                if u.scheme.lower() not in ALLOWED_SCHEMES:
                    continue
                if (u.scheme.lower(), u.netloc.lower()) != origin_key:
                    continue
                clean_url = urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, u.query, ""))
                if clean_url in seen:
                    continue
                seen.add(clean_url)
                same_origin_urls.append(clean_url)
                if len(same_origin_urls) >= MAX_ASSETS:
                    break

            asset_total = len(same_origin_urls)
            for asset_url in same_origin_urls:
                ares = _fetch_url(opener, asset_url, args.timeout, MAX_SUB_BYTES)
                raw_chars += len(ares["body"])
                astatus = int(ares["status"])
                if 0 < astatus < 400:
                    asset_ok += 1
                else:
                    label = str(astatus) if astatus else ares["error"]
                    failures.append("asset: {} {}".format(label, _short_path(asset_url)))

    # Probe API endpoints if requested
    api_endpoints = _parse_api_args(args.api)
    api_total = len(api_endpoints)
    api_ok = 0
    origin_base = "{}://{}/".format(parsed.scheme.lower(), parsed.netloc)

    for ep in api_endpoints:
        ep_url = urllib.parse.urljoin(origin_base, ep)
        _, ep_err = _validate_http_url(ep_url)
        if ep_err:
            failures.append("api: {} ({})".format(ep, ep_err))
            continue
        eres = _fetch_url(opener, ep_url, args.timeout, MAX_SUB_BYTES)
        ebody: bytes = eres["body"]
        raw_chars += len(ebody)
        estatus = int(eres["status"])
        ectype = str(eres["content_type"]).lower()

        if 200 <= estatus < 300:
            if "json" in ectype:
                try:
                    json.loads(ebody.decode("utf-8", errors="replace"))
                    api_ok += 1
                except Exception:
                    failures.append("api: invalid-json {}".format(_short_path(ep_url)))
            else:
                api_ok += 1
        else:
            label = str(estatus) if estatus else eres["error"]
            failures.append("api: {} {}".format(label, _short_path(ep_url)))

    passed = len(failures) == 0
    verdict = "PASS" if passed else "FAIL"
    status_str = "{} {}".format(status, reason).strip() if status else "ERR"

    summary_parts = [verdict, status_str, "{}ms".format(ms)]
    if is_html and not args.no_assets:
        summary_parts.append("{}/{} assets".format(asset_ok, asset_total))
    if api_total > 0:
        summary_parts.append("{}/{} API".format(api_ok, api_total))

    lines: List[str] = [
        "# VIBE PROBE: {} [{}]".format(args.url, " | ".join(summary_parts)),
    ]

    meta_parts: List[str] = []
    if title:
        safe_title, _ = vibe_common.guard_untrusted_text(title)
        meta_parts.append('title="{}"'.format(safe_title))
    meta_parts.append("type={}".format(ctype))
    meta_parts.append("size={}".format(_format_size(len(body_bytes))))
    lines.append("page: " + " | ".join(meta_parts))

    for f in failures[:12]:
        safe_f, _ = vibe_common.guard_untrusted_text(f)
        lines.append("FAIL " + safe_f)
    if len(failures) > 12:
        lines.append("FAIL ... +{} more".format(len(failures) - 12))

    out_text = "\n".join(lines)
    if raw_chars > 0:
        root = None if args.no_telemetry else _detect_project_root()
        stats = vibe_common.record_telemetry(
            tool="vibe_probe",
            raw_chars=raw_chars,
            out_chars=len(out_text),
            root=root,
            detail=args.url,
            persist=(not args.no_telemetry and root is not None),
        )
        lines.append(vibe_common.format_savings_footer(stats))

    print("\n".join(lines))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
