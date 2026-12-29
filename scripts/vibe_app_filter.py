#!/usr/bin/env python3
"""Dogflooded Connected-App Output & Payload Filter (20 Apps).

Zero-dependency Python 3.10+ stdlib compressor that strips high-volume noise from
external apps, engines, mobile/cloud CLIs, databases, CI runners, and MCP servers:
  - blender   : Blender / FFmpeg render progress, Fra:N counters, Saved: runs + [artifacts] manifest
  - photoshop : Photoshop / PSD base64/hex blobs & repetitive layer/channel metadata rows
  - chrome    : Chrome DevTools / Playwright / a11y DOM sibling runs, empty wrappers, data URIs
  - figma     : Figma MCP / REST JSON vectorPaths, fillGeometry, bounding-box noise & node runs
  - unity     : Unity shader compiler, AssetDatabase.Refresh, ImportWorker & progress spam
  - unreal    : Unreal Engine LogShaderCompilers, LogCook, LogDerivedDataCache spam
  - roblox    : Roblox Studio CFrame/Vector3 matrices & repetitive Part/MeshPart tree dumps
  - docker    : Docker BuildKit layer progress, sha256 digests & Kubernetes pod/probe noise
  - sql       : Postgres / Supabase / SQLite / BigQuery huge ASCII tables & JSON row dumps
  - ci        : GitHub Actions / CI timestamps, ANSI escapes, download bars & npm warn dupes
  - xcode     : Xcode / xcodebuild / Swift compile, link & asset-copy spam (keeps errors/warnings)
  - android   : Android Studio / Gradle UP-TO-DATE tasks & verbose adb logcat (keeps E/F/FATAL)
  - terraform : Terraform / OpenTofu / Pulumi state-refresh & read-complete spam (keeps Plan/diffs)
  - cloud     : AWS CLI / GCP gcloud / Azure CLI huge JSON describe/list & metadata noise
  - godot     : Godot Engine / GDScript import, reimport & shader compilation spam
  - davinci   : After Effects (aerender) / DaVinci Resolve / Premiere frame progress + [artifacts]
  - frontend  : Vite / Webpack / Next.js / Turbo bundle-chunk & module-transform progress spam
  - obsidian  : Obsidian / Notion / Markdown vault YAML frontmatter & repetitive backlink dumps
  - ml        : PyTorch / TensorFlow / tqdm / HuggingFace / Jupyter epoch & shard progress bars
  - orm       : Prisma / Drizzle / SQLAlchemy / Alembic verbose SQL query & migration echo floods
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402

SUPPORTED_APPS: Tuple[str, ...] = (
    "blender",
    "photoshop",
    "chrome",
    "figma",
    "unity",
    "unreal",
    "roblox",
    "docker",
    "sql",
    "ci",
    "xcode",
    "android",
    "terraform",
    "cloud",
    "godot",
    "davinci",
    "frontend",
    "obsidian",
    "ml",
    "orm",
    "generic",
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_DATA_URI_RE = re.compile(r"data:(?:image|font|audio|video)/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]{40,}")
_SVG_PATH_RE = re.compile(r'd="[Mm][^"]{120,}"')
_FIGMA_PATH_RE = re.compile(r'"(?:path|vectorPaths|fillGeometry|strokeGeometry)"\s*:\s*(?:"[^"]{100,}"|\[[^\]]{120,}\])')
_FLOAT_ARRAY_RE = re.compile(r"\[(?:\s*-?\d+(?:\.\d+)?(?:e[+-]?\d+)?\s*,){8,}\s*-?\d+(?:\.\d+)?(?:e[+-]?\d+)?\s*\]")
_CFRAME_RE = re.compile(r"CFrame\.new\((?:[^)]{40,})\)")
_BLENDER_FRA_RE = re.compile(r"^\s*(?:Fra:\d+\s+Mem:|Time:\d+:\d+|Append frame \d+|\d+:\d+\.\d+\s+render\s+\|\s+Saved:)", re.IGNORECASE)
_BLENDER_SAVED_RE = re.compile(r"Saved:\s*'([^']+)'")
_FFMPEG_PROG_RE = re.compile(r"^\s*(?:frame=\s*\d+\s+fps=|size=\s*\d+kB\s+time=)", re.IGNORECASE)
_FFMPEG_OUT_RE = re.compile(r"^\s*Output\s+#\d+,\s*[^,]+,\s*to\s+'([^']+)'\s*:?", re.IGNORECASE)
_SEQ_PATH_RE = re.compile(r"^(.*?)(\d{2,})(\.[^./\\]+)$")
_UNITY_NOISE_RE = re.compile(
    r"^\s*(?:Shader compiler:|AssetDatabase\.Refresh|ImportWorker|\[Worker\d+\]|DisplayProgressbar:|"
    r"Unloading \d+ unused Assets|RefreshInfo:|Start importing )",
    re.IGNORECASE,
)
_UNREAL_NOISE_RE = re.compile(
    r"^\s*(?:LogShaderCompilers:|LogCook:\s*Display:|LogDerivedDataCache:|LogPackageName:\s*Display:|"
    r"LogAssetRegistry:|LogTexture:\s*Display:)",
    re.IGNORECASE,
)
_DOCKER_NOISE_RE = re.compile(
    r"^\s*(?:#\d+\s+(?:DONE|CACHED|transferring|sha256:|\d+\.\d+s|\[internal\])|"
    r"[0-9a-f]{12}:\s*(?:Pulling fs layer|Waiting|Verifying Checksum|Download complete|Extracting|Pull complete)|"
    r"Step \d+/\d+\s*:?\s*---> Using cache)",
    re.IGNORECASE,
)
_CI_TS_RE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s*")
_CI_NOISE_RE = re.compile(
    r"^\s*(?:Downloading |Installing |Unpacking |Compiling |Preparing to unpack |Setting up |Get:\d+\s+http|"
    r"npm warn deprecated |added \d+ packages in )",
    re.IGNORECASE,
)
_XCODE_NOISE_RE = re.compile(
    r"^\s*(?:CompileSwift\b|CompileC\b|SwiftCompile\b|CopyPNGFile\b|CpResource\b|ProcessInfoPlistFile\b|"
    r"PhaseScriptExecution\b|Ld\s+/|CodeSign\b|WriteAuxiliaryFile\b|CreateBuildDirectory\b|cd\s+/|"
    r"export\s+[A-Z0-9_]+=|/Applications/Xcode\.app/)",
)
_ANDROID_NOISE_RE = re.compile(
    r"^\s*(?:> Task :[^\n]+(?:UP-TO-DATE|FROM-CACHE|NO-SOURCE)|"
    r"\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+\d+\s+[VDI]\s+|"
    r"[VDI]/[A-Za-z0-9_.-]+\(\s*\d+\):)",
)
_TERRAFORM_NOISE_RE = re.compile(
    r"^\s*(?:[^\s:]+:\s*(?:Refreshing state\.\.\.|Reading\.\.\.|Read complete after|Still creating\.\.\.|Still modifying\.\.\.)|"
    r"#\s+\(unchanged\)|Acquiring state lock\.|Releasing state lock\.)",
    re.IGNORECASE,
)
_CLOUD_META_KEY_RE = re.compile(
    r'^"(?:ETag|RequestId|ResponseMetadata|HTTPHeaders|RetryAttempts|ManagedFields|ResourceVersion|SelfLink|CreationTimestamp|LastModified)"\s*:',
)
_GODOT_NOISE_RE = re.compile(
    r"^\s*(?:Importing:|Reimporting:|Checking file:|Scanning files|Shader compilation|"
    r"savepack:|Godot Engine v\d|OpenGL API |Vulkan API )",
    re.IGNORECASE,
)
_DAVINCI_NOISE_RE = re.compile(
    r"^\s*(?:PROGRESS:\s*\d+:\d+:|Rendering frame\s+\d+|Encoded frame\s+\d+|Frame\s+\d+\s+of\s+\d+|"
    r"aerender\s+version|INFO\s+.*render progress)",
    re.IGNORECASE,
)
_DAVINCI_OUT_RE = re.compile(r"(?:Output To|Rendered to|Writing file|Saved):\s*['\"]?([^'\"\r\n]+)['\"]?", re.IGNORECASE)
_FRONTEND_NOISE_RE = re.compile(
    r"^\s*(?:transforming\s*\(\d+\)|✓\s*\d+\s+modules transformed|dist/assets/[^\s]+\s+\d+(?:\.\d+)?\s*kB|"
    r"\[webpack\.Progress\]|\s*✓\s*Compiled\s+/|○\s+Compiling\s+/|asset\s+[^\s]+\s+\d+(?:\.\d+)?\s*KiB)",
    re.IGNORECASE,
)
_TQDM_STEP_RE = re.compile(
    r"(?:^\s*\d{1,3}%\|[^|]{2,40}\|\s*\d+/\d+\s*\[|^\s*\d+/\d+\s+\[=*>?\.*\]\s*-\s*ETA:)",
    re.IGNORECASE,
)
_ML_DIVERGE_RE = re.compile(r"\b(?:nan|inf|cuda out of memory|cudnn_status|diverged)\b", re.IGNORECASE)
_ORM_QUERY_RE = re.compile(
    r"^\s*(?:prisma:query\s+|INFO\s+sqlalchemy\.engine\.Engine\s+(?:SELECT|INSERT|UPDATE|DELETE|BEGIN|COMMIT|ROLLBACK|\[generated in|\[cached since)|drizzle:query\s+)",
    re.IGNORECASE,
)
_NUM_NORM_RE = re.compile(r"\d+(?:\.\d+)?")
_QUOTED_NORM_RE = re.compile(r'"[^"]{1,80}"')
_ERR_KEEP_RE = re.compile(
    r"(?:##\[error\]|\b(?:error|exception|traceback|failed|fatal|warning|missing font|404|500|403|401|"
    r"oomkilled|oom-killer|out of memory|crashloopbackoff|scripterror|nullreferenceexception|"
    r"assertion failed|ensure condition failed|segmentation fault|segfault|core dumped|"
    r"killed|no space left|disk full|permission denied|access denied)\b)",
    re.IGNORECASE,
)


def scrub_heavy_blobs(text: str) -> Tuple[str, Dict[str, int]]:
    """Replace huge base64 data URIs, SVG/Figma path strings, CFrames, and >8-float arrays with compact markers."""
    stats = {"base64": 0, "svg_paths": 0, "float_arrays": 0}

    def _rep_b64(m: re.Match) -> str:
        stats["base64"] += 1
        return f"[base64 omitted: {len(m.group(0)):,} chars]"

    def _rep_svg(m: re.Match) -> str:
        stats["svg_paths"] += 1
        return f'd="[svg path omitted: {len(m.group(0)):,} chars]"'

    def _rep_figma(m: re.Match) -> str:
        stats["svg_paths"] += 1
        key = m.group(0).split(":", 1)[0]
        return f'{key}: "[vector geometry omitted: {len(m.group(0)):,} chars]"'

    def _rep_floats(m: re.Match) -> str:
        stats["float_arrays"] += 1
        cnt = m.group(0).count(",") + 1
        return f"[{cnt} floats omitted]"

    def _rep_cframe(m: re.Match) -> str:
        stats["float_arrays"] += 1
        return "CFrame.new([matrix omitted])"

    out = _ANSI_RE.sub("", text)
    out = _DATA_URI_RE.sub(_rep_b64, out)
    out = _SVG_PATH_RE.sub(_rep_svg, out)
    out = _FIGMA_PATH_RE.sub(_rep_figma, out)
    out = _FLOAT_ARRAY_RE.sub(_rep_floats, out)
    out = _CFRAME_RE.sub(_rep_cframe, out)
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
    if h in SUPPORTED_APPS:
        return h
    sample = text[:6000].lower()
    if "fra:" in sample or "blender" in sample or "bpy." in sample or ("frame=" in sample and "fps=" in sample):
        return "blender"
    if "aerender" in sample or "davinci resolve" in sample or ("progress:" in sample and "rendering frame" in sample):
        return "davinci"
    if "absoluteboundingbox" in sample or "fillgeometry" in sample or "vectorpaths" in sample or "figma" in sample:
        return "figma"
    if "photoshop" in sample or "blendmode" in sample or "layer #" in sample or ".psd" in sample or "artlayer" in sample:
        return "photoshop"
    if "rootwebarea" in sample or "listitem" in sample or "aria-" in sample or "data:image/" in sample or "statictext" in sample or "uid=" in sample:
        return "chrome"
    if "assetdatabase" in sample or "shader compiler:" in sample or "importworker" in sample or "unityengine" in sample:
        return "unity"
    if "logshadercompilers:" in sample or "logcook:" in sample or "logderiveddatacache:" in sample or "unrealengine" in sample:
        return "unreal"
    if "godot engine v" in sample or "gdscript" in sample or "res://" in sample:
        return "godot"
    if "workspace." in sample or "replicatedstorage" in sample or "meshpart" in sample or "cframe.new(" in sample or "roblox" in sample:
        return "roblox"
    if "xcodebuild" in sample or "compileswift" in sample or "** build failed **" in sample or "** build succeeded **" in sample:
        return "xcode"
    if "> task :app:" in sample or "fatal exception:" in sample or "adb logcat" in sample or re.search(r"^\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+\d+\s+\d+\s+[vdief]\s+", sample, re.M):
        return "android"
    if "refreshing state..." in sample or "terraform will perform" in sample or "apply complete! resources:" in sample or "tofu plan" in sample:
        return "terraform"
    if '"responsemetadata"' in sample or '"arn:aws:' in sample or '"managedfields"' in sample or "projects/" in sample and '"selflink"' in sample:
        return "cloud"
    if "pulling fs layer" in sample or "#1 [internal]" in sample or "crashloopbackoff" in sample or "docker.io/" in sample or "kubectl" in sample:
        return "docker"
    if "transforming (" in sample or "[webpack.progress]" in sample or "dist/assets/" in sample or "modules transformed" in sample:
        return "frontend"
    if "it/s]" in sample or "s/it]" in sample or "- eta:" in sample or "epoch " in sample and ("val_loss" in sample or "train_loss" in sample or "%|" in sample):
        return "ml"
    if "prisma:query" in sample or "sqlalchemy.engine.engine" in sample or "drizzle:query" in sample:
        return "orm"
    if ("|---" in sample or "+---" in sample or " rows)" in sample or "explain analyze" in sample) and ("|" in sample or "select " in sample):
        return "sql"
    if ("[[" in sample and "]]" in sample and "---\n" in sample) or "obsidian" in sample:
        return "obsidian"
    if "##[group]" in sample or "##[error]" in sample or "npm warn deprecated" in sample or re.search(r"^\d{4}-\d{2}-\d{2}t\d{2}:\d{2}:\d{2}", sample, re.M):
        return "ci"
    return "generic"


def _summarize_blender_artifacts(
    saved_paths: List[str],
    ffmpeg_outputs: List[str],
    max_deliverables: int = 12,
) -> Dict[str, Any]:
    """Separate numbered frame sequences from explicit deliverables (previews, final videos)."""
    seen_saved: List[str] = []
    seen_set = set()
    for p in saved_paths:
        if p not in seen_set:
            seen_set.add(p)
            seen_saved.append(p)

    seq_groups: Dict[Tuple[str, str], List[str]] = {}
    for p in seen_saved:
        m = _SEQ_PATH_RE.match(p)
        if m:
            key = (m.group(1), m.group(3).lower())
            seq_groups.setdefault(key, []).append(p)

    seq_members = set()
    sequences: List[Dict[str, Any]] = []
    for (prefix, ext), paths in seq_groups.items():
        if len(paths) >= 2:
            seq_members.update(paths)
            sequences.append(
                {
                    "pattern": f"{prefix}<N>{ext}",
                    "first": paths[0],
                    "last": paths[-1],
                    "count": len(paths),
                }
            )

    deliverables: List[str] = []
    deliv_set = set()
    for p in seen_saved:
        if p not in seq_members and p not in deliv_set:
            deliv_set.add(p)
            deliverables.append(p)
    for p in ffmpeg_outputs:
        if p not in deliv_set:
            deliv_set.add(p)
            deliverables.append(p)

    truncated = 0
    if len(deliverables) > max_deliverables:
        truncated = len(deliverables) - max_deliverables
        deliverables = deliverables[:max_deliverables]
    return {"deliverables": deliverables, "sequences": sequences, "truncated": truncated}


def filter_blender(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    out: List[str] = []
    frame_lines = 0
    ffmpeg_lines = 0
    saved_paths: List[str] = []
    ffmpeg_outputs: List[str] = []
    seen_dep_warns = set()

    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        has_err = bool(_ERR_KEEP_RE.search(s))
        m_saved = _BLENDER_SAVED_RE.search(s)
        if m_saved:
            if not has_err:
                saved_paths.append(m_saved.group(1))
                frame_lines += 1
                continue
        m_ffout = _FFMPEG_OUT_RE.match(s)
        if m_ffout:
            ffmpeg_outputs.append(m_ffout.group(1))
        if not has_err and _BLENDER_FRA_RE.match(s):
            frame_lines += 1
            continue
        if not has_err and _FFMPEG_PROG_RE.match(s):
            ffmpeg_lines += 1
            continue
        if "DeprecationWarning:" in s:
            key = s.split("DeprecationWarning:", 1)[-1].strip()[:60]
            if key in seen_dep_warns:
                continue
            seen_dep_warns.add(key)
        out.append(ln)

    out, collapsed = _collapse_similar_runs(out, min_run=5, label="blender lines")
    artifacts = _summarize_blender_artifacts(saved_paths, ffmpeg_outputs)
    if frame_lines:
        out.append(f"[blender: {frame_lines} frame/progress lines collapsed]")
    if ffmpeg_lines:
        out.append(f"[ffmpeg: {ffmpeg_lines} progress lines collapsed]")
    manifest_parts: List[str] = []
    if artifacts["deliverables"]:
        extra = f" (+{artifacts['truncated']} more)" if artifacts["truncated"] else ""
        manifest_parts.append(", ".join(artifacts["deliverables"]) + extra)
    if artifacts["sequences"]:
        seq_str = ", ".join(f"{sq['first']}..{sq['last']} ({sq['count']} frames)" for sq in artifacts["sequences"])
        manifest_parts.append(f"seq: {seq_str}")
    if manifest_parts:
        out.append(f"[artifacts: {' | '.join(manifest_parts)}]")
    meta = {
        "app": "blender",
        "frame_lines": frame_lines,
        "ffmpeg_lines": ffmpeg_lines,
        "collapsed": collapsed,
        "artifacts": artifacts,
        **blob_stats,
    }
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
        if re.match(r'^(?:uid=\S+\s+)?(?:generic|none|presentation|StaticText)\s*(?:""|\'\')?$', s):
            empty_wrappers += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="DOM/a11y sibling nodes")
    if empty_wrappers >= 4:
        out.append(f"[chrome: {empty_wrappers} empty wrapper nodes stripped]")
    meta = {"app": "chrome", "empty_wrappers": empty_wrappers, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_figma(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    raw_lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    dropped_meta = 0
    for ln in raw_lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and re.match(
            r'^"(?:blendMode|scrollBehavior|isMask|preserveRatio|layoutAlign|layoutGrow|strokeWeight|strokeAlign|opacity|visible)"\s*:',
            s,
        ):
            dropped_meta += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="figma node rows")
    if dropped_meta >= 4:
        out.append(f"[figma: {dropped_meta} boilerplate style/layout keys stripped]")
    meta = {"app": "figma", "dropped_meta": dropped_meta, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_unity(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _UNITY_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="unity log lines")
    if noise:
        out.append(f"[unity: {noise} shader/import/refresh lines collapsed]")
    meta = {"app": "unity", "noise_lines": noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_unreal(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _UNREAL_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="unreal log lines")
    if noise:
        out.append(f"[unreal: {noise} cook/shader/DDC display lines collapsed]")
    meta = {"app": "unreal", "noise_lines": noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_roblox(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = [ln for ln in text.replace("\r\n", "\n").splitlines() if ln.strip()]
    out, collapsed = _collapse_similar_runs(lines, min_run=5, label="roblox instance rows")
    meta = {"app": "roblox", "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_docker(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    layer_noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _DOCKER_NOISE_RE.match(s):
            layer_noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="docker/k8s lines")
    if layer_noise:
        out.append(f"[docker: {layer_noise} build/layer progress lines collapsed]")
    meta = {"app": "docker", "layer_noise": layer_noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_sql(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = [ln for ln in text.replace("\r\n", "\n").splitlines() if ln.strip()]
    out, collapsed = _collapse_similar_runs(lines, min_run=5, label="SQL result rows")
    meta = {"app": "sql", "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_ci(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    for ln in lines:
        s = _CI_TS_RE.sub("", ln).strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _CI_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(s)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="CI log lines")
    if noise:
        out.append(f"[ci: {noise} download/install/deprecation lines collapsed]")
    meta = {"app": "ci", "noise_lines": noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_xcode(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _XCODE_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="xcodebuild lines")
    if noise:
        out.append(f"[xcode: {noise} compile/link/sign lines collapsed]")
    meta = {"app": "xcode", "noise_lines": noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_android(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _ANDROID_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="android/gradle lines")
    if noise:
        out.append(f"[android: {noise} gradle/logcat verbose lines collapsed]")
    meta = {"app": "android", "noise_lines": noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_terraform(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _TERRAFORM_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="terraform lines")
    if noise:
        out.append(f"[terraform: {noise} state-refresh/read lines collapsed]")
    meta = {"app": "terraform", "noise_lines": noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_cloud(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    dropped = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _CLOUD_META_KEY_RE.match(s):
            dropped += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="cloud CLI rows")
    if dropped >= 4:
        out.append(f"[cloud: {dropped} boilerplate metadata fields stripped]")
    meta = {"app": "cloud", "dropped_meta": dropped, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_godot(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _GODOT_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="godot log lines")
    if noise:
        out.append(f"[godot: {noise} import/shader lines collapsed]")
    meta = {"app": "godot", "noise_lines": noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_davinci(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    outputs: List[str] = []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        m_out = _DAVINCI_OUT_RE.search(s)
        if m_out:
            outputs.append(m_out.group(1).strip())
        if not _ERR_KEEP_RE.search(s) and _DAVINCI_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="render lines")
    artifacts = _summarize_blender_artifacts([], outputs)
    if noise:
        out.append(f"[davinci: {noise} frame/progress lines collapsed]")
    if artifacts["deliverables"]:
        out.append(f"[artifacts: {', '.join(artifacts['deliverables'])}]")
    meta = {"app": "davinci", "noise_lines": noise, "collapsed": collapsed, "artifacts": artifacts, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_frontend(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _FRONTEND_NOISE_RE.match(s):
            noise += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="bundler chunk lines")
    if noise:
        out.append(f"[frontend: {noise} transform/chunk progress lines collapsed]")
    meta = {"app": "frontend", "noise_lines": noise, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_obsidian(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    fm_dropped = 0
    in_fm = False
    fm_lines = 0
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if idx == 0 and s == "---":
            in_fm = True
            fm_lines = 0
            continue
        if in_fm:
            if s == "---":
                in_fm = False
                if fm_lines > 6:
                    fm_dropped += fm_lines
                    cleaned.append(f"[obsidian: {fm_lines} YAML frontmatter lines folded]")
                continue
            fm_lines += 1
            if fm_lines <= 6:
                cleaned.append(ln)
            continue
        if not s:
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="markdown/backlink rows")
    meta = {"app": "obsidian", "frontmatter_folded": fm_dropped, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_ml(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    cleaned: List[str] = []
    bars_dropped = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        has_alert = bool(_ERR_KEEP_RE.search(s) or _ML_DIVERGE_RE.search(s))
        if not has_alert and _TQDM_STEP_RE.search(s):
            # Keep completed 100% summary lines that carry validation metrics; drop intermediate ticks
            if "100%|" in s and ("val_" in s.lower() or "eval_" in s.lower()):
                cleaned.append(ln)
            else:
                bars_dropped += 1
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=6, label="training step lines")
    if bars_dropped:
        out.append(f"[ml: {bars_dropped} tqdm/step progress lines collapsed]")
    meta = {"app": "ml", "progress_bars_collapsed": bars_dropped, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


def filter_orm(text: str) -> Tuple[str, Dict[str, Any]]:
    text, blob_stats = scrub_heavy_blobs(text)
    lines = text.replace("\r\n", "\n").splitlines()
    cleaned: List[str] = []
    queries_folded = 0
    kept_samples = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if not _ERR_KEEP_RE.search(s) and _ORM_QUERY_RE.match(s):
            queries_folded += 1
            if kept_samples < 2:
                kept_samples += 1
                cleaned.append(ln[:160] + ("..." if len(ln) > 160 else ""))
            continue
        cleaned.append(ln)
    out, collapsed = _collapse_similar_runs(cleaned, min_run=5, label="orm log lines")
    if queries_folded > kept_samples:
        out.append(f"[orm: {queries_folded - kept_samples} repetitive SQL query echo lines collapsed]")
    meta = {"app": "orm", "queries_folded": queries_folded, "collapsed": collapsed, **blob_stats}
    return "\n".join(out) or "(no output)", meta


_FILTER_DISPATCH = {
    "blender": filter_blender,
    "photoshop": filter_photoshop,
    "chrome": filter_chrome,
    "figma": filter_figma,
    "unity": filter_unity,
    "unreal": filter_unreal,
    "roblox": filter_roblox,
    "docker": filter_docker,
    "sql": filter_sql,
    "ci": filter_ci,
    "xcode": filter_xcode,
    "android": filter_android,
    "terraform": filter_terraform,
    "cloud": filter_cloud,
    "godot": filter_godot,
    "davinci": filter_davinci,
    "frontend": filter_frontend,
    "obsidian": filter_obsidian,
    "ml": filter_ml,
    "orm": filter_orm,
}


def filter_payload(text: str, app: str = "auto") -> Tuple[str, Dict[str, Any]]:
    raw_tok = vc.estimate_tokens(text)
    resolved = detect_app(text, hint=app)
    fn = _FILTER_DISPATCH.get(resolved)
    if fn is not None:
        out, meta = fn(text)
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
    p = argparse.ArgumentParser(
        description="Compress Blender, Photoshop, Chrome, Figma, Unity, Unreal, Roblox, Docker, SQL, and CI payloads/logs."
    )
    p.add_argument("target", nargs="?", default="-", help="File path to filter, or '-' for stdin")
    p.add_argument("--app", default="auto", choices=["auto", *SUPPORTED_APPS])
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
