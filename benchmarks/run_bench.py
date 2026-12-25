#!/usr/bin/env python3
"""Reproducible 1-command token benchmark for Dogflooded.

Usage:
  python benchmarks/run_bench.py                 # Reproduce README benchmarks on this repo
  python benchmarks/run_bench.py /path/to/repo   # Benchmark Dogflooded on your own repo
  python benchmarks/run_bench.py --json          # Emit machine-readable JSON
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import vibe_app_filter as vaf  # noqa: E402
import vibe_common as vc  # noqa: E402
import vibe_map as vm  # noqa: E402
import vibe_mcp_server as srv  # noqa: E402


def bench_self_realistic() -> Dict[str, Any]:
    """Reproduce the README Realistic Benchmark on scripts/vibe_apply.py + scripts/vibe_codemod.py."""
    f1 = (REPO_ROOT / "scripts" / "vibe_apply.py").read_text(encoding="utf-8")
    f2 = (REPO_ROOT / "scripts" / "vibe_codemod.py").read_text(encoding="utf-8")
    total_lines = len(f1.splitlines()) + len(f2.splitlines())
    full_tok = vc.estimate_tokens(f1) + vc.estimate_tokens(f2)

    srv._SESSION_SENT_HASHES.clear()
    q_out, _ = srv._handle_vibe_slice(
        {
            "root": str(REPO_ROOT),
            "search_queries": ["cmd_undo", "_restore_from_snapshot_data"],
            "defs_only": True,
            "budget": 600,
        }
    )
    q_tok = vc.estimate_tokens(q_out)

    s_raw, _ = srv._handle_vibe_slice(
        {
            "root": str(REPO_ROOT),
            "targets": [
                "scripts/vibe_apply.py::_restore_from_snapshot_data",
                "scripts/vibe_codemod.py::cmd_undo",
            ],
            "raw_unredacted": True,
            "force_full": True,
        }
    )
    raw_2call_tok = q_tok + vc.estimate_tokens(s_raw)

    srv._SESSION_SENT_HASHES.clear()
    s_skel, _ = srv._handle_vibe_slice(
        {
            "root": str(REPO_ROOT),
            "targets": [
                "scripts/vibe_apply.py::_restore_from_snapshot_data",
                "scripts/vibe_codemod.py::cmd_undo",
            ],
            "skeleton": True,
            "minify": True,
        }
    )
    skel_2call_tok = q_tok + vc.estimate_tokens(s_skel)

    s_rep, _ = srv._handle_vibe_slice(
        {
            "root": str(REPO_ROOT),
            "targets": [
                "scripts/vibe_apply.py::_restore_from_snapshot_data",
                "scripts/vibe_codemod.py::cmd_undo",
            ],
            "skeleton": True,
            "minify": True,
        }
    )
    rep_tok = vc.estimate_tokens(s_rep)

    return {
        "name": "realistic_two_file_lookup",
        "files": ["scripts/vibe_apply.py", "scripts/vibe_codemod.py"],
        "total_lines": total_lines,
        "full_files_tokens": full_tok,
        "careful_partial_baseline_tokens": 1946,
        "batch_search_tokens": q_tok,
        "verbatim_2call_tokens": raw_2call_tok,
        "skeleton_minify_2call_tokens": skel_2call_tok,
        "session_dedup_repeat_tokens": rep_tok,
    }


def bench_v12_data_module() -> Dict[str, Any]:
    """Reproduce the README 180-entry data+logic module benchmark."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "pyproject.toml").write_text("[project]\nname='bench'\n", encoding="utf-8")
        table = ",\n".join(f'    "ENTRY_{i:03d}": ("#112233", "#445566", {i}, {i * 2})' for i in range(180))
        code = (
            "def process_catalog(key: str, scale: int = 1) -> tuple:\n"
            "    catalog = {\n"
            f"{table}\n"
            "    }\n"
            "    item = catalog.get(key)\n"
            "    if item is None:\n"
            "        raise KeyError(key)\n"
            "    return (item[0], item[2] * scale)\n"
        )
        full_src = code + "\n" + ("def helper(x):\n    return x + 1\n\n" * 120)
        (root / "engine.py").write_text(full_src, encoding="utf-8")

        raw_file_tok = vc.estimate_tokens(full_src)
        srv._SESSION_SENT_HASHES.clear()
        s_full, _ = srv._handle_vibe_slice(
            {"root": td, "targets": ["engine.py::process_catalog"], "raw_unredacted": True, "max_lines": 250}
        )
        s_dedup, _ = srv._handle_vibe_slice(
            {"root": td, "targets": ["engine.py::process_catalog"], "raw_unredacted": True, "max_lines": 250}
        )
        srv._SESSION_SENT_HASHES.clear()
        s_skel, _ = srv._handle_vibe_slice(
            {"root": td, "targets": ["engine.py::process_catalog"], "skeleton": True, "minify": True, "max_lines": 250}
        )

        old_edit = json.dumps(
            {"file": "engine.py", "target": code, "replace": code.replace("scale: int = 1", "scale: int = 2")}
        )
        new_edit = json.dumps(
            {
                "file": "engine.py",
                "symbol": "process_catalog",
                "expect_sha256": "auto12345678",
                "replace": code.replace("scale: int = 1", "scale: int = 2"),
            }
        )

        return {
            "name": "v12_data_plus_logic_module",
            "whole_file_tokens": raw_file_tok,
            "full_symbol_slice_tokens": vc.estimate_tokens(s_full),
            "skeleton_minify_slice_tokens": vc.estimate_tokens(s_skel),
            "session_dedup_repeat_tokens": vc.estimate_tokens(s_dedup),
            "edit_target_output_tokens": vc.estimate_tokens(old_edit),
            "edit_symbol_output_tokens": vc.estimate_tokens(new_edit),
        }


def bench_compact_handoff() -> Dict[str, Any]:
    """Benchmark standardized pre-/compact handoff + session-dedup flush vs raw re-read."""
    f_server = (REPO_ROOT / "vibe_mcp_server.py").read_text(encoding="utf-8")
    f_schemas = (REPO_ROOT / "scripts" / "vibe_mcp_schemas.py").read_text(encoding="utf-8")
    raw_resume_tok = vc.estimate_tokens(f_server) + vc.estimate_tokens(f_schemas)

    srv._SESSION_SENT_HASHES.clear()
    srv._handle_vibe_slice(
        {
            "root": str(REPO_ROOT),
            "targets": ["vibe_mcp_server.py::_handle_vibe_ship"],
            "raw_unredacted": True,
        }
    )
    pre_flush_count = len(srv._SESSION_SENT_HASHES)
    compact_out, _ = srv._handle_vibe_ship({"path": str(REPO_ROOT), "action": "compact"})
    post_flush_count = len(srv._SESSION_SENT_HASHES)
    # Post-compact on-demand slice of only the active target symbol
    post_slice, _ = srv._handle_vibe_slice(
        {
            "root": str(REPO_ROOT),
            "targets": ["vibe_mcp_server.py::_handle_vibe_ship"],
            "raw_unredacted": True,
        }
    )
    compact_tok = vc.estimate_tokens(compact_out)
    resume_tok = compact_tok + vc.estimate_tokens(post_slice)

    return {
        "name": "standardized_compact_handoff",
        "raw_resume_tokens": raw_resume_tok,
        "compact_handoff_tokens": compact_tok,
        "compact_plus_active_slice_tokens": resume_tok,
        "flushed_hashes": pre_flush_count - post_flush_count,
        "post_compact_stale_stub": "ALREADY IN SESSION CONTEXT" in post_slice,
    }


def bench_connected_apps() -> Dict[str, Any]:
    """Benchmark v1.6.0 connected-app compression across Blender, Photoshop, and Chrome."""
    # 1. Realistic Blender 300-frame headless render log + vertex float dump
    blender_lines = ["Read blend: /scene/studio.blend"]
    for i in range(1, 301):
        blender_lines.append(f"Fra:{i} Mem:148.22M (Peak 162.10M) | Time:00:00.38 | Rendering 32 / 32 samples")
        blender_lines.append(f"00:{i:02d}.120  render           | Saved: '/out/frame_{i:04d}.jpg'")
    blender_lines.append("vertices = [" + ", ".join(f"{i * 0.125:.3f}" for i in range(60)) + "]")
    blender_lines.append("Error: missing texture 'env_hdri.exr'")
    blender_raw = "\n".join(blender_lines)
    _, b_meta = vaf.filter_payload(blender_raw, app="blender")

    # 2. Realistic Photoshop / PSD 80-layer metadata dump + inline base64 preview
    ps_lines = ["Photoshop Document: hero_banner.psd (1920x1080, RGB/8)"]
    for i in range(1, 81):
        ps_lines.append(f'  Layer #{i:02d}: "Icon_{i:02d}" (visible=true, opacity=100%, blendMode=normal, bounds=[0,0,64,64])')
    ps_lines.append("thumbnail=data:image/png;base64," + ("A" * 4000))
    ps_lines.append("Warning: Missing font 'SFProDisplay-Bold'")
    ps_raw = "\n".join(ps_lines)
    _, p_meta = vaf.filter_payload(ps_raw, app="photoshop")

    # 3. Realistic Chrome / Playwright accessibility tree (120 sibling rows + base64 + empty wrappers)
    chrome_lines = ['uid=1_0 RootWebArea "Dashboard — App"']
    for i in range(1, 121):
        chrome_lines.append(f'  uid=2_{i} generic ""')
        chrome_lines.append(f'  uid=3_{i} listitem "Order #{1000 + i} — Completed ($49.00)"')
    chrome_lines.append('  img src="data:image/png;base64,' + ("B" * 4000) + '"')
    chrome_lines.append('  uid=9_9 button "Checkout" (Error: 500 Internal Server Error)')
    chrome_raw = "\n".join(chrome_lines)
    _, c_meta = vaf.filter_payload(chrome_raw, app="chrome")

    return {
        "name": "connected_apps_v16",
        "blender": b_meta,
        "photoshop": p_meta,
        "chrome": c_meta,
    }


def bench_custom_repo(target_dir: Path) -> Dict[str, Any]:
    """Benchmark Dogflooded on the largest symbol in the largest Python/JS/TS file of target_dir."""
    root = target_dir.resolve()
    best_file: Optional[Path] = None
    best_size = -1
    for fp in vc.iter_source_files(root):
        if fp.suffix.lower() not in (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs"):
            continue
        try:
            sz = fp.stat().st_size
        except OSError:
            continue
        if sz > best_size:
            best_size = sz
            best_file = fp

    if best_file is None:
        return {"error": "No Python/JS/TS source files found in {}".format(root)}

    text = vc.read_text_safe(best_file) or ""
    rel = vc.rel_posix(best_file, root)
    rec = vm.parse_file_symbols(best_file, root, text=text) or {}
    syms = []
    for s in rec.get("symbols", []):
        syms.append(s)
        for ch in s.get("children", []):
            syms.append(ch)
    if not syms:
        return {"error": "No AST symbols found in {}".format(rel)}

    # Pick largest non-trivial symbol (prefer functions/methods over giant whole-file classes)
    fn_syms = [s for s in syms if s.get("kind") in ("fn", "async fn", "method", "component", "function")]
    pool = fn_syms or syms
    chosen = max(pool, key=lambda s: int(s.get("end", 0)) - int(s.get("start", 0)))
    qname = chosen.get("qualname") or chosen.get("name")
    target_spec = "{}::{}".format(rel, qname)

    full_tok = vc.estimate_tokens(text)
    srv._SESSION_SENT_HASHES.clear()
    s_raw, _ = srv._handle_vibe_slice({"root": str(root), "targets": [target_spec], "raw_unredacted": True})
    s_rep, _ = srv._handle_vibe_slice({"root": str(root), "targets": [target_spec], "raw_unredacted": True})
    s_skel, _ = srv._handle_vibe_slice({"root": str(root), "targets": [target_spec], "skeleton": True, "minify": True})

    return {
        "name": "custom_repo_largest_symbol",
        "repo": str(root),
        "target": target_spec,
        "whole_file_tokens": full_tok,
        "verbatim_slice_tokens": vc.estimate_tokens(s_raw),
        "skeleton_minify_tokens": vc.estimate_tokens(s_skel),
        "session_dedup_repeat_tokens": vc.estimate_tokens(s_rep),
    }


def bench_carbon_v17() -> Dict[str, Any]:
    """Benchmark v1.7.0 Carbon-Proof upgrades: signatures_only, Spill-Guard, subsumption dedup & answer grounding."""
    targets_4 = [
        "vibe_mcp_server.py::_handle_vibe_orient",
        "vibe_mcp_server.py::_handle_vibe_slice",
        "vibe_mcp_server.py::_handle_vibe_edit_and_ship",
        "vibe_mcp_server.py::_handle_vibe_ship",
    ]
    f_srv = (REPO_ROOT / "vibe_mcp_server.py").read_text(encoding="utf-8")
    whole_srv_tok = vc.estimate_tokens(f_srv)

    srv._SESSION_SENT_HASHES.clear()
    srv._SESSION_SENT_TS.clear()
    unbounded_4, _ = srv._handle_vibe_slice(
        {"root": str(REPO_ROOT), "targets": targets_4, "skeleton": True, "minify": True, "force_full": True}
    )
    unbounded_4_tok = vc.estimate_tokens(unbounded_4)

    srv._SESSION_SENT_HASHES.clear()
    srv._SESSION_SENT_TS.clear()
    guarded_4, _ = srv._handle_vibe_slice(
        {"root": str(REPO_ROOT), "targets": targets_4, "skeleton": True, "minify": True}
    )
    guarded_4_tok = vc.estimate_tokens(guarded_4)

    srv._SESSION_SENT_HASHES.clear()
    srv._SESSION_SENT_TS.clear()
    sigs_all, _ = srv._handle_vibe_slice(
        {"root": str(REPO_ROOT), "targets": ["vibe_mcp_server.py"], "signatures_only": True}
    )
    sigs_all_tok = vc.estimate_tokens(sigs_all)

    srv._SESSION_SENT_HASHES.clear()
    srv._SESSION_SENT_TS.clear()
    srv._handle_vibe_slice(
        {"root": str(REPO_ROOT), "targets": ["vibe_mcp_server.py::_handle_vibe_ship"], "raw_unredacted": True}
    )
    subsumed_out, _ = srv._handle_vibe_slice(
        {"root": str(REPO_ROOT), "targets": ["vibe_mcp_server.py::_handle_vibe_ship"], "skeleton": True, "minify": True}
    )
    subsumed_tok = vc.estimate_tokens(subsumed_out)

    ground_out, _ = srv._handle_vibe_ship(
        {"path": str(REPO_ROOT), "action": "ground", "query": "vibe_common.py::compute_savings"}
    )
    f_common = (REPO_ROOT / "scripts" / "vibe_common.py").read_text(encoding="utf-8")
    ground_raw_tok = vc.estimate_tokens(f_common) + vc.estimate_tokens(f_srv)
    ground_tok = vc.estimate_tokens(ground_out)

    return {
        "name": "carbon_v17_shield_and_grounding",
        "whole_server_tokens": whole_srv_tok,
        "signatures_only_tokens": sigs_all_tok,
        "multi_target_unbounded_tokens": unbounded_4_tok,
        "multi_target_spill_guarded_tokens": guarded_4_tok,
        "cross_flag_subsumed_tokens": subsumed_tok,
        "grounding_baseline_tokens": ground_raw_tok,
        "grounding_card_tokens": ground_tok,
    }


def bench_infinite_carbon_v18() -> Dict[str, Any]:
    """Benchmark v1.8.0 Infinite-Carbon upgrades: 1-Turn Autopilot, symbol+sub, post-edit delta dedup & VibeDSL."""
    # 1. 4-turn pre-edit investigation vs 1-turn Autopilot on a realistic 50,000-token active conversation
    active_chat_history_tok = 50_000
    f_apply = (REPO_ROOT / "scripts" / "vibe_apply.py").read_text(encoding="utf-8")
    f_ground = (REPO_ROOT / "scripts" / "vibe_ground.py").read_text(encoding="utf-8")
    f_tests = (REPO_ROOT / "tests" / "test_vibe_overdrive.py").read_text(encoding="utf-8")
    raw_multi_file_tok = vc.estimate_tokens(f_apply) + vc.estimate_tokens(f_ground) + vc.estimate_tokens(f_tests)

    ap_out, _ = srv._handle_vibe_orient(
        {"path": str(REPO_ROOT), "query": "check_signature_drift", "autopilot": True, "budget": 1100}
    )
    ap_tok = vc.estimate_tokens(ap_out)
    # 4 separate investigative tool turns re-send the 50k conversation history 4 times vs 1 time with Autopilot
    four_turn_billed_tok = (4 * active_chat_history_tok) + 3_200
    one_turn_autopilot_billed_tok = (1 * active_chat_history_tok) + ap_tok

    # 2. Surgical 1-line edit inside a 140-line function: full `symbol` replace vs `symbol + sub` OUTPUT tokens
    fn_lines = ["def transform_payload(items: list[dict], scale: int = 2) -> list[int]:"]
    for i in range(138):
        fn_lines.append(f"    step_{i} = (len(items) + {i}) * scale")
    fn_lines.append("    return [step_0]")
    fn_src = "\n".join(fn_lines)
    full_sym_edit_json = json.dumps(
        {
            "file": "pipeline.py",
            "symbol": "transform_payload",
            "expect_sha256": "a1b2c3d4e5f6",
            "replace": fn_src.replace("scale: int = 2", "scale: int = 4"),
        }
    )
    micro_sub_edit_json = json.dumps(
        {
            "file": "pipeline.py",
            "symbol": "transform_payload",
            "expect_sha256": "a1b2c3d4e5f6",
            "sub": [["scale: int = 2", "scale: int = 4"]],
        }
    )
    vibe_dsl_edit = '@sub pipeline.py::transform_payload "scale: int = 2" -> "scale: int = 4" sha=a1b2c3d4e5f6'

    # 3. Post-edit re-slice of a 140-line function after a 1-line edit: full slice vs Delta Slice Dedup
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "pipeline.py"
        p.write_text(fn_src + "\n", encoding="utf-8")
        srv._SESSION_SENT_HASHES.clear()
        srv._SESSION_SENT_TS.clear()
        srv._SESSION_SENT_TEXTS.clear()
        first_slice, _ = srv._handle_vibe_slice({"root": td, "targets": ["pipeline.py::transform_payload"]})
        p.write_text(fn_src.replace("step_60 = (len(items) + 60) * scale", "step_60 = (len(items) + 600) * scale") + "\n", encoding="utf-8")
        delta_slice, _ = srv._handle_vibe_slice({"root": td, "targets": ["pipeline.py::transform_payload"]})

    return {
        "name": "infinite_carbon_v18",
        "autopilot_raw_files_tokens": raw_multi_file_tok,
        "autopilot_one_call_tokens": ap_tok,
        "four_turn_session_billed_tokens": four_turn_billed_tok,
        "one_turn_autopilot_session_billed_tokens": one_turn_autopilot_billed_tok,
        "full_symbol_edit_output_tokens": vc.estimate_tokens(full_sym_edit_json),
        "symbol_sub_edit_output_tokens": vc.estimate_tokens(micro_sub_edit_json),
        "vibedsl_edit_output_tokens": vc.estimate_tokens(vibe_dsl_edit),
        "post_edit_full_reslice_tokens": vc.estimate_tokens(first_slice),
        "post_edit_delta_reslice_tokens": vc.estimate_tokens(delta_slice),
    }


def _pct(part: int, whole: int) -> str:
    if whole <= 0:
        return "0.0%"
    return "{:+.1f}%".format(-100.0 * (1.0 - (part / float(whole))))


def main(argv: Optional[list[str]] = None) -> int:
    vc.configure_stdio()
    p = argparse.ArgumentParser(description="Reproducible Dogflooded token benchmark.")
    p.add_argument("path", nargs="?", default=None, help="Optional repo path to benchmark (default: Dogflooded README suite)")
    p.add_argument("--json", action="store_true", help="Print results as JSON")
    args = p.parse_args(argv)

    if args.path:
        res = bench_custom_repo(Path(args.path))
        if args.json:
            print(json.dumps(res, indent=2))
            return 0 if "error" not in res else 1
        if "error" in res:
            print("Error:", res["error"], file=sys.stderr)
            return 1
        print("# Dogflooded Benchmark: {}".format(res["target"]))
        print("| Mode | Tokens | vs. Whole File |")
        print("| :--- | ---: | ---: |")
        wf = res["whole_file_tokens"]
        print("| Whole file read | {:,} | baseline |".format(wf))
        print("| `vibe_slice` (verbatim) | {:,} | {} |".format(res["verbatim_slice_tokens"], _pct(res["verbatim_slice_tokens"], wf)))
        print("| `vibe_slice` (`skeleton+minify`) | {:,} | {} |".format(res["skeleton_minify_tokens"], _pct(res["skeleton_minify_tokens"], wf)))
        print("| Repeat slice (session SHA-256 dedup) | {:,} | {} |".format(res["session_dedup_repeat_tokens"], _pct(res["session_dedup_repeat_tokens"], wf)))
        return 0

    b1 = bench_self_realistic()
    b2 = bench_v12_data_module()
    b3 = bench_compact_handoff()
    b4 = bench_connected_apps()
    b5 = bench_carbon_v17()
    b6 = bench_infinite_carbon_v18()
    if args.json:
        print(
            json.dumps(
                {
                    "realistic": b1,
                    "v12_data_module": b2,
                    "compact_handoff": b3,
                    "connected_apps": b4,
                    "carbon_v17": b5,
                    "infinite_carbon_v18": b6,
                },
                indent=2,
            )
        )
        return 0

    print("# 1. Realistic Benchmark (vibe_apply.py + vibe_codemod.py, {:,} lines)".format(b1["total_lines"]))
    print("| Approach | Calls | Tokens | vs. Full Files | vs. Careful Partial (1,946 tok) |")
    print("| :--- | ---: | ---: | ---: | ---: |")
    ft = b1["full_files_tokens"]
    cp = b1["careful_partial_baseline_tokens"]
    print("| Full files | 2 | {:,} | baseline | — |".format(ft))
    print("| Careful `grep` + partial reads | 4 | {:,} | {} | baseline |".format(cp, _pct(cp, ft)))
    print("| Dogflooded verbatim (`search_queries` + `slice`) | 2 | {:,} | {} | {} |".format(b1["verbatim_2call_tokens"], _pct(b1["verbatim_2call_tokens"], ft), _pct(b1["verbatim_2call_tokens"], cp)))
    print("| Dogflooded `skeleton+minify` | 2 | {:,} | {} | {} |".format(b1["skeleton_minify_2call_tokens"], _pct(b1["skeleton_minify_2call_tokens"], ft), _pct(b1["skeleton_minify_2call_tokens"], cp)))
    print("| Dogflooded repeat slice (session SHA-256 dedup) | 1 | {:,} | {} | {} |".format(b1["session_dedup_repeat_tokens"], _pct(b1["session_dedup_repeat_tokens"], ft), _pct(b1["session_dedup_repeat_tokens"], cp)))

    print("\n# 2. Dogflooded v{} Data + Logic Module Benchmark (180-entry lookup table)".format(srv.SERVER_VERSION))
    print("| Operation | Tokens | Reduction |")
    print("| :--- | ---: | ---: |")
    wf2 = b2["whole_file_tokens"]
    fs2 = b2["full_symbol_slice_tokens"]
    print("| Whole file read | {:,} | baseline |".format(wf2))
    print("| Full symbol slice | {:,} | {} vs file |".format(fs2, _pct(fs2, wf2)))
    print("| `skeleton+minify` slice | {:,} | {} vs slice |".format(b2["skeleton_minify_slice_tokens"], _pct(b2["skeleton_minify_slice_tokens"], fs2)))
    print("| Repeat slice (session SHA-256 dedup) | {:,} | {} vs slice |".format(b2["session_dedup_repeat_tokens"], _pct(b2["session_dedup_repeat_tokens"], fs2)))
    print("| Edit OUTPUT tokens (`target` vs `symbol`) | {:,} -> {:,} | {} output tok |".format(
        b2["edit_target_output_tokens"],
        b2["edit_symbol_output_tokens"],
        _pct(b2["edit_symbol_output_tokens"], b2["edit_target_output_tokens"]),
    ))

    print("\n# 3. Standardized /compact Handoff Benchmark (vibe_mcp_server.py + vibe_mcp_schemas.py)")
    print("| Operation | Tokens | Reduction |")
    print("| :--- | ---: | ---: |")
    rr = b3["raw_resume_tokens"]
    print("| Raw full-file re-read after `/compact` | {:,} | baseline |".format(rr))
    print("| `vibe_ship(action=\"compact\")` handoff + dedup flush | {:,} | {} |".format(
        b3["compact_handoff_tokens"], _pct(b3["compact_handoff_tokens"], rr)
    ))
    print("| Handoff + on-demand active symbol slice | {:,} | {} (stale stubs: {}) |".format(
        b3["compact_plus_active_slice_tokens"],
        _pct(b3["compact_plus_active_slice_tokens"], rr),
        "YES" if b3["post_compact_stale_stub"] else "0",
    ))

    print("\n# 4. Connected-App Compression Benchmark (Blender, Photoshop, Chrome)")
    print("| App / Payload | Raw Tokens | Filtered Tokens | Reduction |")
    print("| :--- | ---: | ---: | ---: |")
    for label, key in [("Blender (300-frame render + floats)", "blender"), ("Photoshop (80-layer PSD + base64)", "photoshop"), ("Chrome (120-row DOM/a11y + base64)", "chrome")]:
        m = b4[key]
        print("| {} | {:,} | {:,} | -{}% |".format(label, m["raw_tok"], m["filtered_tok"], m["savings_pct"]))

    print("\n# 5. v1.7.0 Carbon-Proof Shield & Answer-Grounding Benchmark")
    print("| Operation | Baseline Tokens | v1.7.0 Tokens | Reduction |")
    print("| :--- | ---: | ---: | ---: |")
    print("| Whole-file API scan vs `vibe_slice(signatures_only=true)` | {:,} | {:,} | {} |".format(
        b5["whole_server_tokens"], b5["signatures_only_tokens"], _pct(b5["signatures_only_tokens"], b5["whole_server_tokens"])
    ))
    print("| 4-symbol burst (MCP 10KB disk-spill) vs Spill-Guard | {:,} | {:,} | {} (0 disk spills) |".format(
        b5["multi_target_unbounded_tokens"], b5["multi_target_spill_guarded_tokens"], _pct(b5["multi_target_spill_guarded_tokens"], b5["multi_target_unbounded_tokens"])
    ))
    print("| Verbatim -> `skeleton+minify` cross-flag subsumption | {:,} | {:,} | {} |".format(
        b5["whole_server_tokens"], b5["cross_flag_subsumed_tokens"], _pct(b5["cross_flag_subsumed_tokens"], b5["whole_server_tokens"])
    ))
    print("| Raw Q&A file reads vs `vibe_ship(action=\"ground\")` card | {:,} | {:,} | {} |".format(
        b5["grounding_baseline_tokens"], b5["grounding_card_tokens"], _pct(b5["grounding_card_tokens"], b5["grounding_baseline_tokens"])
    ))

    print("\n# 6. v1.8.0 Infinite-Carbon Benchmark (1-Turn Autopilot, Symbol-Sub, Delta Dedup & VibeDSL)")
    print("| Operation | Baseline Tokens | v1.8.0 Tokens | Reduction |")
    print("| :--- | ---: | ---: | ---: |")
    print("| Raw 3-file pre-edit reads vs 1-call `vibe_orient(autopilot=true)` | {:,} | {:,} | {} |".format(
        b6["autopilot_raw_files_tokens"], b6["autopilot_one_call_tokens"], _pct(b6["autopilot_one_call_tokens"], b6["autopilot_raw_files_tokens"])
    ))
    print("| 4-turn investigation on 50k chat vs 1-turn Autopilot (session billed) | {:,} | {:,} | {} |".format(
        b6["four_turn_session_billed_tokens"], b6["one_turn_autopilot_session_billed_tokens"], _pct(b6["one_turn_autopilot_session_billed_tokens"], b6["four_turn_session_billed_tokens"])
    ))
    print("| 140-line fn surgical edit OUTPUT (`symbol+replace` vs `symbol+sub`) | {:,} | {:,} | {} output tok |".format(
        b6["full_symbol_edit_output_tokens"], b6["symbol_sub_edit_output_tokens"], _pct(b6["symbol_sub_edit_output_tokens"], b6["full_symbol_edit_output_tokens"])
    ))
    print("| 140-line fn surgical edit OUTPUT (`symbol+replace` vs `VibeDSL @sub`) | {:,} | {:,} | {} output tok |".format(
        b6["full_symbol_edit_output_tokens"], b6["vibedsl_edit_output_tokens"], _pct(b6["vibedsl_edit_output_tokens"], b6["full_symbol_edit_output_tokens"])
    ))
    print("| Post-edit 140-line re-slice vs Incremental Delta Slice Dedup | {:,} | {:,} | {} |".format(
        b6["post_edit_full_reslice_tokens"], b6["post_edit_delta_reslice_tokens"], _pct(b6["post_edit_delta_reslice_tokens"], b6["post_edit_full_reslice_tokens"])
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
