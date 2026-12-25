#!/usr/bin/env python3
"""Dogflooded Connected-App Output & Payload Filter (Blender, Photoshop, Chrome).

Zero-dependency Python 3.10+ stdlib compressor that strips high-volume noise from
external tools and MCP servers connected to AI coding agents:
  - Blender / FFmpeg : collapses Fra:N render progress, sample counters, Saved: runs,
                       and giant vertex/matrix float arrays while keeping tracebacks/errors.
  - Photoshop / PSD  : strips inline base64/hex blobs and collapses repetitive layer/channel
                       metadata rows while preserving errors, missing fonts, and export paths.
  - Chrome / DevTools: collapses repeated accessibility-tree / DOM sibling nodes, strips
                       data:image base64 URIs & long SVG paths, keeps errors & interactive refs.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402

_DATA_URI_RE = re.compile(r"data:(?:image|font|audio|video)/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]{40,}")
_SVG_PATH_RE = re.compile(r'd="[Mm][^"]{120,}"')
_FLOAT_ARRAY_RE = re.compile(r"\[(?:\s*-?\d+(?:\.\d+)?(?:e[+-]?\d+)?\s*,){8,}\s*-?\d+(?:\.\d+)?(?:e[+-]?\d+)?\s*\]")
_BLENDER_FRA_RE = re.compile(r"^\s*(?:Fra:\d+\s+Mem:|Time:\d+:\d+|Append frame \d+|\d+:\d+\.\d+\s+render\s+\|\s+Saved:)", re.IGNORECASE)
_BLENDER_SAVED_RE = re.compile(r"Saved:\s*'([^']+)'")
_FFMPEG_PROG_RE = re.compile(r"^\s*(?:frame=\s*\d+\s+fps=|size=\s*\d+kB\s+time=)", re.IGNORECASE)
_NUM_NORM_RE = re.compile(r"\d+(?:\.\d+)?")
_QUOTED_NORM_RE = re.compile(r'"[^"]{1,80}"')
_ERR_KEEP_RE = re.compile(r"\b(error|exception|traceback|failed|fatal|warning|missing font|404|500|403|401)\b", re.IGNORECASE)


def scrub_heavy_blobs(text: str) -> Tuple[str, Dict[str, int]]:
    """Replace huge base64 data URIs, SVG path strings, and >8-float arrays with compact markers."""
    stats = {"base64": 0, "svg_paths": 0, "float_arrays": 0}

    def _rep_b64(m: re.Match) -> str:
        stats["base64"] += 1
        return f"[base64 omitted: {len(m.group(0)):,} chars]"

    def _rep_svg(m: re.Match) -> str:
        stats["svg_paths"] += 1
        return f'd="[svg path omitted: {len(m.group(0)):,} chars]"'

    def _rep_floats(m: re.Match) -> str:
        stats["float_arrays"] += 1
        cnt = m.group(0).count(",") + 1
        return f"[{cnt} floats omitted]"

    out = _DATA_URI_RE.sub(_rep_b64, text)
    out = _SVG_PATH_RE.sub(_rep_svg, out)
    out = _FLOAT_ARRAY_RE.sub(_rep_floats, out)
    return out, stats


def _collapse_similar_runs(lines: List[str], min_run: int = 5, label: str = "similar lines") -> Tuple[List[str], int]:
    """Collapse runs of >=min_run structurally similar lines (preserving errors)."""
    if len(lines) < min_run:
        return lines, 0

    def _sig(ln: str) -> str:
        s = ln.strip()
        if not s or _ERR_KEEP_RE.search(s):
            return "__KEEP__" + s
        indent = len(ln) - len(ln.lstrip(" \t"))
        norm = _QUOTED_NORM_RE.sub('"<str>"', s)
        norm = _NUM_NORM_RE.sub("<N>", norm)
        return f"{indent}:{norm[:90]}"

    out: List[str] = []
    collapsed_total = 0
    i = 0
    n = len(lines)
    while i < n:
        sig_i = _sig(lines[i])
        if sig_i.startswith("__KEEP__"):
            out.append(lines[i])
            i += 1
            continue
        j = i + 1
        while j < n and _sig(lines[j]) == sig_i:
            j += 1
        run_len = j - i
        if run_len >= min_run:
            out.append(lines[i])
            out.append(lines[i + 1])
            omitted = run_len - 3
            collapsed_total += omitted
            out.append(f"  [... {omitted} {label} collapsed ...]")
            out.append(lines[j - 1])
        else:
            out.extend(lines[i:j])
        i = j
    return out, collapsed_total


def detect_app(text: str, hint: str = "auto") -> str:
    h = (hint or "auto").strip().lower()
    if h in ("blender", "photoshop", "chrome", "generic"):
        return h
    sample = text[:6000].lower()
    if "fra:" in sample or "blender" in sample or "bpy." in sample or "frame=" in sample and "fps=" in sample:
        return "blender"
    if "photoshop" in sample or "blendmode" in sample or "layer #" in sample or ".psd" in sample or "artlayer" in sample:
        return "photoshop"
    if "rootwebarea" in sample or "listitem" in sample or "aria-" in sample or "data:image/" in sample or "statictext" in sample or "uid=" in sample:
        return "chrome"
    return "generic"


def filter_blender(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    out: List[str] = []
    frame_lines = 0
    ffmpeg_lines = 0
    last_saved = ""
    seen_dep_warns = set()

    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        m_saved = _BLENDER_SAVED_RE.search(s)
        if m_saved:
            last_saved = m_saved.group(1)
            frame_lines += 1
            continue
        if _BLENDER_FRA_RE.match(s):
            frame_lines += 1
            continue
        if _FFMPEG_PROG_RE.match(s):
            ffmpeg_lines += 1
            continue
        if "DeprecationWarning:" in s:
            key = s.split("DeprecationWarning:", 1)[-1].strip()[:60]
            if key in seen_dep_warns:
                continue
            seen_dep_warns.add(key)
        out.append(ln)

    out, collapsed = _collapse_similar_runs(out, min_run=5, label="blender lines")
    if frame_lines:
        tail = f" -> last: {last_saved}" if last_saved else ""
        out.append(f"[blender: {frame_lines} frame/progress lines collapsed{tail}]")
    if ffmpeg_lines:
        out.append(f"[ffmpeg: {ffmpeg_lines} progress lines collapsed]")
    meta = {"app": "blender", "frame_lines": frame_lines, "ffmpeg_lines": ffmpeg_lines, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_photoshop(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = [ln for ln in text.replace("\r\n", "\n").splitlines() if ln.strip()]
    out, collapsed = _collapse_similar_runs(lines, min_run=5, label="layer/metadata rows")
    meta = {"app": "photoshop", "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_chrome(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    raw_lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    empty_wrappers = 0
    for ln in raw_lines:
        s = ln.strip()
        if not s:
            continue
        # Drop pure empty ARIA/DOM wrapper nodes that carry no text or role value
        if re.match(r'^(?:uid=\S+\s+)?(?:generic|none|presentation|StaticText)\s*(?:""|\'\')?$', s):
            empty_wrappers += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="DOM/a11y sibling nodes")
    if empty_wrappers >= 4:
        out.append(f"[chrome: {empty_wrappers} empty wrapper nodes stripped]")
    meta = {"app": "chrome", "empty_wrappers": empty_wrappers, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_payload(text: str, app: str = "auto") -> Tuple[str, Dict[str, Any]]:
    raw_tok = vc.estimate_tokens(text)
    resolved = detect_app(text, hint=app)
    if resolved == "blender":
        out, meta = filter_blender(text)
    elif resolved == "photoshop":
        out, meta = filter_photoshop(text)
    elif resolved == "chrome":
        out, meta = filter_chrome(text)
    else:
        scrubbed, blob_stats = scrub_heavy_blobs(text)
        lines = [ln for ln in scrubbed.replace("\r\n", "\n").splitlines() if ln.strip()]
        out_lines, collapsed = _collapse_similar_runs(lines, min_run=5, label="similar lines")
        out = "\n".join(out_lines) or "(no output)"
        meta = {"app": "generic", "collapsed": collapsed, **blob_stats}
    filt_tok = vc.estimate_tokens(out)
    pct = 0.0 if raw_tok <= 0 else round(100.0 * (1.0 - (filt_tok / float(raw_tok))), 1)
    meta.update({"raw_tok": raw_tok, "filtered_tok": filt_tok, "savings_pct": pct})
    return out, meta


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    p = argparse.ArgumentParser(description="Compress Blender, Photoshop, or Chrome/DOM payloads & logs.")
    p.add_argument("target", nargs="?", default="-", help="File path to filter, or '-' for stdin")
    p.add_argument("--app", default="auto", choices=["auto", "blender", "photoshop", "chrome", "generic"])
    args = p.parse_args(argv)
    if args.target == "-":
        raw = sys.stdin.read()
    else:
        fp = Path(args.target).expanduser()
        if not fp.is_file():
            print(f"Error: file not found: {args.target}", file=sys.stderr)
            return 1
        raw_bytes = fp.read_bytes()
        if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
            raw = raw_bytes.decode("utf-16", errors="replace")
        else:
            raw = raw_bytes.decode("utf-8", errors="replace").replace("\x00", "")
    out, meta = filter_payload(raw, app=args.app)
    print(out)
    print(
        f"[vibe_filter:{meta['app']} ~{meta['filtered_tok']:,} tok vs ~{meta['raw_tok']:,} raw | -{meta['savings_pct']}%]"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
