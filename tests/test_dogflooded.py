#!/usr/bin/env python3
"""Regression & unit test suite for Dogflooded (stdlib unittest only).

Run with:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
MCP_SERVER = SKILL_ROOT / "vibe_mcp_server.py"
if not MCP_SERVER.is_file():
    MCP_SERVER = SKILL_ROOT.parent.parent / "plugins" / "dogflooded" / "vibe_mcp_server.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import vibe_apply  # noqa: E402
import vibe_codemod  # noqa: E402
import vibe_common  # noqa: E402
import vibe_map  # noqa: E402
import vibe_run  # noqa: E402
import vibe_slice  # noqa: E402
import vibe_split  # noqa: E402
import vibe_state  # noqa: E402


def _load_mcp_module():
    spec = importlib.util.spec_from_file_location("vibe_mcp_server_testmod", str(MCP_SERVER))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestVibeApply(unittest.TestCase):
    def test_atomic_multi_file_apply_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text("[project]\nname='t'\n", encoding="utf-8")
            a = root / "a.py"
            b = root / "b.py"
            c = root / "c.py"
            a.write_text("x = 1\n", encoding="utf-8")
            b.write_text("remove_me = True\n", encoding="utf-8")

            spec = root / "spec.json"
            spec.write_text(
                json.dumps(
                    {
                        "edits": [
                            {"file": "a.py", "target": "x = 1", "replace": "x = 2"},
                            {"file": "b.py", "delete": True},
                            {"file": "c.py", "write": "created = True\n"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            rc = vibe_apply.main(["apply", str(root), "--spec", str(spec), "--no-ship", "--no-telemetry"])
            self.assertEqual(rc, 0)
            self.assertEqual(a.read_text(encoding="utf-8"), "x = 2\n")
            self.assertFalse(b.exists())
            self.assertEqual(c.read_text(encoding="utf-8"), "created = True\n")

            rc_u = vibe_apply.main(["undo", str(root)])
            self.assertEqual(rc_u, 0)
            self.assertEqual(a.read_text(encoding="utf-8"), "x = 1\n")
            self.assertEqual(b.read_text(encoding="utf-8"), "remove_me = True\n")
            self.assertFalse(c.exists())

    def test_path_traversal_and_ambiguous_target_abort_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            root.mkdir()
            a = root / "a.py"
            a.write_text("x = 1\nx = 1\n", encoding="utf-8")

            # Traversal blocked
            plan, errs = vibe_apply._validate_and_plan(root, [{"file": "../escape.py", "write": "bad"}])
            self.assertEqual(plan, [])
            self.assertTrue(any("escapes root" in e for e in errs))

            # Ambiguous target blocked
            plan2, errs2 = vibe_apply._validate_and_plan(
                root, [{"file": "a.py", "target": "x = 1", "replace": "x = 2"}]
            )
            self.assertEqual(plan2, [])
            self.assertTrue(any("ambiguous" in e for e in errs2))
            self.assertEqual(a.read_text(encoding="utf-8"), "x = 1\nx = 1\n")

    def test_crlf_preserved_on_single_line_target_multiline_replace(self) -> None:
        content = "a = 1\r\nb = 2\r\nc = 3\r\n"
        updated, err = vibe_apply._apply_single_replace(content, "b = 2", "b = 20\nb2 = 21", False)
        self.assertIsNone(err)
        self.assertEqual(updated, "a = 1\r\nb = 20\r\nb2 = 21\r\nc = 3\r\n")

    def test_dry_run_logs_zero_saved_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.py").write_text("x = 1\n" * 100, encoding="utf-8")
            spec = root / "spec.json"
            spec.write_text(
                json.dumps({"edits": [{"file": "a.py", "target": "x = 1", "replace": "x = 2", "all": True}]}),
                encoding="utf-8",
            )
            rc = vibe_apply.main(["apply", str(root), "--spec", str(spec), "--dry-run"])
            self.assertEqual(rc, 0)
            tel_path = root / ".vibe" / "telemetry.jsonl"
            rec = json.loads(tel_path.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(rec["saved_tokens"], 0)

    def test_missing_vibe_ship_never_reports_ship_ready(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(vibe_apply, "vibe_ship", None):
                rc, summary, _, _ = vibe_apply._run_ship_gate(Path(td), True, False, 3.0, 1200)
                self.assertNotEqual(rc, 0)
                self.assertIn("BLOCKED", summary)


class TestVibeCodemod(unittest.TestCase):
    def test_js_ts_template_literal_interpolation_renamed(self) -> None:
        src = "const msg = `hello oldSym ${oldSym} and ${fn(`inner ${oldSym}`)}`;\n"
        updated, hits, _ = vibe_codemod.rename_in_text(src, ".ts", "oldSym", "newSym")
        self.assertEqual(hits, 2)
        self.assertEqual(
            updated,
            "const msg = `hello oldSym ${newSym} and ${fn(`inner ${newSym}`)}`;\n",
        )

    def test_strip_debug_python_preserves_valid_syntax_on_sole_block_stmt(self) -> None:
        src = "def f(flag):\n    if flag:\n        breakpoint()\n    return 1\n"
        updated, count, _ = vibe_codemod.strip_debug_in_text(src, ".py")
        self.assertEqual(count, 1)
        self.assertIn("        pass\n", updated)
        # Must compile cleanly without IndentationError
        compile(updated, "<test>", "exec")

    def test_partial_write_failure_rolls_back_previous_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f1 = root / "f1.py"
            f2 = root / "f2.py"
            f1.write_text("old_var = 1\n", encoding="utf-8")
            f2.write_text("old_var = 2\n", encoding="utf-8")
            edits = [
                vibe_codemod.FileEdit(f1, "f1.py", "old_var = 1\n", "new_var = 1\n", 1, []),
                vibe_codemod.FileEdit(f2, "f2.py", "old_var = 2\n", "new_var = 2\n", 1, []),
            ]
            real_write = vibe_codemod._write_utf8_atomic
            calls = {"n": 0}

            def flaky_write(p: Path, txt: str) -> None:
                # Call 1 = undo snapshot, Call 2 = f1, Call 3 = f2 (fail!), Call 4 = rollback f1
                calls["n"] += 1
                if p == f2 and txt == "new_var = 2\n":
                    raise OSError("simulated lock")
                real_write(p, txt)

            with mock.patch.object(vibe_codemod, "_write_utf8_atomic", side_effect=flaky_write):
                rc = vibe_codemod._emit_report("rename", "update", "occ", edits, 2, root, True, True)
            self.assertEqual(rc, 1)
            self.assertEqual(f1.read_text(encoding="utf-8"), "old_var = 1\n")
            self.assertEqual(f2.read_text(encoding="utf-8"), "old_var = 2\n")

    def test_undo_validates_all_entries_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f1 = root / "f1.py"
            f1.write_text("current\n", encoding="utf-8")
            undo_dir = root / ".vibe" / "undo"
            undo_dir.mkdir(parents=True)
            (undo_dir / "last_codemod.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "files": [
                            {"rel_path": "f1.py", "original_text": "restored\n"},
                            {"rel_path": "../escape.py", "original_text": "bad\n"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            rc = vibe_codemod.main(["undo", str(root)])
            self.assertEqual(rc, 1)
            # f1 must NOT have been touched because entry #2 failed validation
            self.assertEqual(f1.read_text(encoding="utf-8"), "current\n")


class TestMeterAndSplit(unittest.TestCase):
    def test_meter_deduplicates_identical_lines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vdir = root / ".vibe"
            vdir.mkdir()
            dup = '{"ts":1700000000,"tool":"vibe_ship","detail":"SHIP READY","raw_tokens":100,"out_tokens":20,"saved_tokens":80,"reduction_pct":80.0}'
            (vdir / "telemetry.jsonl").write_text(dup + "\n" + dup + "\n", encoding="utf-8")
            summary = vibe_state.load_telemetry_summary(root)
            self.assertEqual(summary["total_calls"], 1)
            self.assertEqual(summary["total_saved"], 80)

    def test_vibe_split_no_fake_local_floor_and_modeled_label(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Only Python code (no config files) -> 0% local shard share
            (root / "core.py").write_text(
                "def compute(items):\n"
                "    total = 0\n"
                "    for x in items:\n"
                "        if x > 0:\n"
                "            total += x\n"
                "        elif x < -5:\n"
                "            total -= x\n"
                "    return total\n",
                encoding="utf-8",
            )
            text, _meta = vibe_split.run_experiment(root)
            self.assertIn("modeled estimate", text)
            self.assertIn("local=0t", text)

            text_claude, _ = vibe_split.run_experiment(root, provider="claude")
            self.assertIn("haiku=", text_claude)
            self.assertIn("opus=", text_claude)

            text_openai, _ = vibe_split.run_experiment(root, provider="openai")
            self.assertIn("mini=", text_openai)
            self.assertIn("mid=", text_openai)

    def test_vibe_batch_caps_raw_baseline_at_repo_size(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
            (root / "a.py").write_text(
                "\n".join("def alpha_{}(x):\n    return x + 1".format(i) for i in range(40)) + "\n",
                encoding="utf-8",
            )
            (root / "b.py").write_text(
                "from a import alpha_0\n"
                + "\n".join("def beta_{}(y):\n    return alpha_0(y) * 2".format(i) for i in range(40))
                + "\n",
                encoding="utf-8",
            )
            p = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vibe_batch.py"), str(root), "--pipe", "map", "cycles", "audit"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            tel_lines = (root / ".vibe" / "telemetry.jsonl").read_text(encoding="utf-8").splitlines()
            batch_entries = [json.loads(ln) for ln in tel_lines if '"vibe_batch"' in ln]
            self.assertEqual(len(batch_entries), 1)
            # Raw baseline for 3 repo-scanning steps must not exceed 1x total repo size (plus small output headroom)
            repo_chars = sum(f.stat().st_size for f in root.iterdir() if f.is_file())
            max_expected_raw_tok = int(repo_chars / 3.0) + 150
            self.assertLessEqual(batch_entries[0]["raw_tokens"], max_expected_raw_tok)

    def test_vibe_ship_cached_rerun_logs_zero_saved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
            (root / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
            cmd = [sys.executable, str(SCRIPTS_DIR / "vibe_ship.py"), str(root), "--fast"]
            p1 = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            p2 = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            self.assertEqual(p1.returncode, 0, msg=p1.stderr)
            self.assertEqual(p2.returncode, 0, msg=p2.stderr)
            self.assertIn("cached", p2.stdout.lower())
            tel_lines = (root / ".vibe" / "telemetry.jsonl").read_text(encoding="utf-8").splitlines()
            ship_entries = [json.loads(ln) for ln in tel_lines if '"vibe_ship"' in ln]
            self.assertGreaterEqual(len(ship_entries), 2)
            self.assertEqual(ship_entries[-1]["saved_tokens"], 0)

    def test_vibe_ship_scopes_baseline_to_changed_files_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
            # Large unchanged file (~30 KB) + tiny file we edit later
            (root / "big_unchanged.py").write_text(
                "\n".join("def noop_{}(x):\n    return x".format(i) for i in range(1000)) + "\n",
                encoding="utf-8",
            )
            small = root / "small.py"
            small.write_text("def hi():\n    return 1\n", encoding="utf-8")
            cmd = [sys.executable, str(SCRIPTS_DIR / "vibe_ship.py"), str(root), "--fast"]
            p1 = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            self.assertEqual(p1.returncode, 0, msg=p1.stderr)
            # Now edit only small.py (1 line) -> baseline must NOT re-credit big_unchanged.py
            small.write_text("def hi():\n    return 2\n", encoding="utf-8")
            p2 = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            self.assertEqual(p2.returncode, 0, msg=p2.stderr)
            tel_lines = (root / ".vibe" / "telemetry.jsonl").read_text(encoding="utf-8").splitlines()
            ship_entries = [json.loads(ln) for ln in tel_lines if '"vibe_ship"' in ln]
            self.assertGreaterEqual(len(ship_entries), 2)
            # big_unchanged.py is ~27,000 bytes (~7,300 tok); changed-only run must be far below that
            self.assertLess(ship_entries[-1]["raw_tokens"], 1500)

    def test_vibe_graph_failed_trace_logs_zero_savings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
            (root / "mod.py").write_text("def real_fn():\n    return 42\n" * 50, encoding="utf-8")
            p = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vibe_graph.py"), "trace", "DoesNotExistSymbol", str(root)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(p.returncode, 1)
            tel = root / ".vibe" / "telemetry.jsonl"
            if tel.exists():
                entries = [json.loads(ln) for ln in tel.read_text(encoding="utf-8").splitlines() if '"vibe_graph"' in ln]
                self.assertEqual(entries, [])


class TestRunProbeSliceAndMCP(unittest.TestCase):
    def test_vibe_run_timeout_kills_process(self) -> None:
        t0 = time.monotonic()
        p = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "vibe_run.py"),
                "--timeout",
                "2",
                "--no-telemetry",
                "--cmd",
                'python -c "import time; time.sleep(10)"',
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(p.returncode, 124)
        self.assertLess(time.monotonic() - t0, 10.0)
        self.assertIn("timed out after 2s", p.stdout)

    def test_vibe_probe_localhost_and_redirect_guard(self) -> None:
        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path == "/redir":
                    self.send_response(302)
                    self.send_header("Location", "https://example.com/")
                    self.end_headers()
                else:
                    body = b"<html><head><title>T</title></head><body>ok</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        httpd = socketserver.TCPServer(("127.0.0.1", 0), _H)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            p_rem = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vibe_probe.py"), "https://example.com", "--no-telemetry"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(p_rem.returncode, 1)
            self.assertIn("refusing non-local host", p_rem.stderr)

            p_redir = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vibe_probe.py"), f"http://127.0.0.1:{port}/redir", "--no-telemetry"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(p_redir.returncode, 0)
            self.assertIn("blocked redirect to non-local host", p_redir.stdout + p_redir.stderr)

            p_ok = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vibe_probe.py"), f"http://127.0.0.1:{port}/", "--no-telemetry"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(p_ok.returncode, 0)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_mcp_protocol_cache_isolation_and_codemod_default(self) -> None:
        mod = _load_mcp_module()
        orig = [{"path": "a.py", "symbols": [{"name": "f"}]}]
        r1, d1, m1 = mod._clone_index_result(orig, {"a.py": ["b.py"]}, {"k": [1]}, ram_hit=True)
        r1[0]["symbols"].append({"name": "MUTATED"})
        d1["a.py"].append("MUTATED")
        m1["k"].append(2)
        self.assertEqual(len(orig[0]["symbols"]), 1)
        self.assertFalse(mod._same_or_child(os.path.join("foobar", "a.py"), "foo"))
        self.assertTrue(mod._same_or_child(os.path.join("foo", "a.py"), "foo"))

        with tempfile.TemporaryDirectory() as custom_scripts:
            with mock.patch.dict(os.environ, {"VIBE_SCRIPTS_DIR": custom_scripts}):
                self.assertEqual(mod._resolve_scripts_dir().resolve(), Path(custom_scripts).resolve())

        # Leaf module hot-reload: editing a cached module on disk triggers reload on next _get_module()
        with tempfile.TemporaryDirectory() as td_mod:
            mod_name = "_vibe_hot_reload_probe_mod"
            mod_file = Path(td_mod) / f"{mod_name}.py"
            mod_file.write_text("VALUE = 1\n", encoding="utf-8")
            sys.path.insert(0, td_mod)
            try:
                m1 = mod._get_module(mod_name)
                self.assertEqual(m1.VALUE, 1)
                mod_file.write_text("VALUE = 2\n", encoding="utf-8")
                # Bump mtime explicitly so fast filesystems always observe a change
                st = os.stat(mod_file)
                os.utime(mod_file, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
                m2 = mod._get_module(mod_name)
                self.assertEqual(m2.VALUE, 2)
            finally:
                sys.path.remove(td_mod)
                sys.modules.pop(mod_name, None)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            (td_p / "a.py").write_text("def foo():\n    return 1\n", encoding="utf-8")
            msgs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "vibe_edit_and_ship",
                        "arguments": {"path": td, "codemod": {"action": "rename", "old": "foo", "new": "bar"}},
                    },
                },
            ]
            p = subprocess.run(
                [sys.executable, str(MCP_SERVER)],
                input="\n".join(json.dumps(m) for m in msgs) + "\n",
                capture_output=True,
                text=True,
                timeout=30,
            )
            res = {json.loads(l)["id"]: json.loads(l)["result"] for l in p.stdout.splitlines() if l.strip()}
            self.assertEqual(res[1]["protocolVersion"], "2024-11-05")
            self.assertEqual(res[1]["serverInfo"]["name"], "dogflooded")
            self.assertIn("def foo():", (td_p / "a.py").read_text(encoding="utf-8"))

    def test_vibe_slice_batch_search_queries(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            (td_p / "alpha.py").write_text("def alpha_fn():\n    return 1\n", encoding="utf-8")
            (td_p / "beta.py").write_text("def beta_fn():\n    return 2\n", encoding="utf-8")
            out, is_err = mod._handle_vibe_slice(
                {"root": td, "search_queries": ["alpha_fn", "beta_fn"], "defs_only": True, "budget": 800}
            )
            self.assertFalse(is_err)
            self.assertIn("alpha_fn", out)
            self.assertIn("beta_fn", out)

    def test_ts_ast_skips_oversized_files(self) -> None:
        import shutil
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        with tempfile.TemporaryDirectory() as td:
            big = Path(td) / "bundle.js"
            big.write_bytes(b"// " + b"x" * (2 * 1024 * 1024 + 128))
            p = subprocess.run(
                [node, str(SCRIPTS_DIR / "vibe_ts_ast.mjs"), "--lexer", str(big)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(p.returncode, 0, msg=p.stderr)
            data = json.loads(p.stdout)
            entry = data["files"][str(big)]
            self.assertEqual(entry["symbols"], [])
            self.assertIn("skipped", entry)

    def test_token_tree_ranks_files_and_flags_large_ones(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "monster.py").write_text("def big():\n    return 1\n" * 400, encoding="utf-8")
            (root / "src" / "tiny.py").write_text("x = 1\n", encoding="utf-8")
            out, is_err = mod._handle_vibe_ship({"path": td, "action": "token_tree"})
            self.assertFalse(is_err)
            self.assertIn("# TOKEN TREE:", out)
            self.assertIn("src/monster.py", out)
            self.assertIn("[SLICE]", out)
            self.assertLess(out.index("src/monster.py"), out.index("src/tiny.py"))

    def test_vibe_run_folds_library_traceback_frames(self) -> None:
        raw_tb = (
            "Traceback (most recent call last):\n"
            '  File "/app/src/handler.py", line 12, in handle\n'
            "    return parse_payload(data)\n"
            '  File "/usr/lib/python3.12/site-packages/pkg/core.py", line 88, in parse\n'
            "    return inner(x)\n"
            '  File "/usr/lib/python3.12/site-packages/pkg/sub.py", line 41, in inner\n'
            "    raise ValueError('bad')\n"
            "ValueError: bad\n"
            "Error: boom\n"
            "    at handleRequest (/app/src/server.js:10:5)\n"
            "    at Layer.handle (/app/node_modules/express/lib/router/layer.js:95:5)\n"
            "    at next (node:internal/process/task_queues:95:5)\n"
        )
        compressed, was_comp, meta = vibe_run.compress_output(raw_tb, mode="generic", exit_code=1)
        self.assertTrue(was_comp)
        self.assertEqual(meta.get("folded_frames"), 4)
        self.assertIn("/app/src/handler.py", compressed)
        self.assertIn("ValueError: bad", compressed)
        self.assertIn("/app/src/server.js:10:5", compressed)
        self.assertIn("library/internal frame", compressed)
        self.assertNotIn("site-packages/pkg/core.py", compressed)
        self.assertNotIn("node_modules/express", compressed)

    def test_skeleton_literal_folding_and_session_dedup(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            rows = ",\n".join(f'        "ROW_{i:03d}_PIXEL_PALETTE_DATA_STRING"' for i in range(80))
            (root / "renderer.py").write_text(
                "def render_badge(flag: bool) -> str:\n"
                "    palette = [\n"
                f"{rows}\n"
                "    ]\n"
                "    if flag:\n"
                "        return palette[0]\n"
                "    return palette[-1]\n",
                encoding="utf-8",
            )
            full_out, err1 = mod._handle_vibe_slice(
                {"root": td, "targets": ["renderer.py::render_badge"], "raw_unredacted": True, "force_full": True}
            )
            skel_out, err2 = mod._handle_vibe_slice(
                {"root": td, "targets": ["renderer.py::render_badge"], "skeleton": True, "raw_unredacted": True, "force_full": True}
            )
            self.assertFalse(err1)
            self.assertFalse(err2)
            self.assertIn("literal lines", skel_out)
            self.assertIn("if flag:", skel_out)
            self.assertLess(len(skel_out), len(full_out) * 0.35)

            # Calling the exact same non-trivial slice again in the same session deduplicates to a 1-line receipt
            mod._SESSION_SENT_HASHES.clear()
            first_pass, _ = mod._handle_vibe_slice(
                {"root": td, "targets": ["renderer.py::render_badge"], "raw_unredacted": True}
            )
            second_pass, _ = mod._handle_vibe_slice(
                {"root": td, "targets": ["renderer.py::render_badge"], "raw_unredacted": True}
            )
            self.assertIn("ROW_010_PIXEL_PALETTE_DATA_STRING", first_pass)
            self.assertIn("ALREADY IN SESSION CONTEXT", second_pass)
            self.assertLess(len(second_pass), len(first_pass) * 0.25)

            # Mutating the file on disk immediately invalidates the SHA-256 match and emits fresh content
            (root / "renderer.py").write_text(
                (root / "renderer.py").read_text(encoding="utf-8").replace("palette[-1]", "palette[1]"),
                encoding="utf-8",
            )
            third_pass, _ = mod._handle_vibe_slice(
                {"root": td, "targets": ["renderer.py::render_badge"], "raw_unredacted": True}
            )
            self.assertNotIn("ALREADY IN SESSION CONTEXT", third_pass)
            self.assertIn("palette[1]", third_pass)

    def test_zero_target_symbol_and_line_span_apply_with_sha256_guard(self) -> None:
        import re as _re
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            mod_file = root / "service.py"
            mod_file.write_text(
                "class Calculator:\n"
                "    def add(self, a: int, b: int) -> int:\n"
                "        total = a + b\n"
                "        return total\n"
                "\n"
                "    def mul(self, a: int, b: int) -> int:\n"
                "        return a * b\n",
                encoding="utf-8",
            )
            # Slice Calculator.add to grab its header sha256
            sp = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vibe_slice.py"), "--root", td, "--no-telemetry", "service.py::Calculator.add"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(sp.returncode, 0, msg=sp.stderr)
            m = _re.search(r"sha256=([0-9a-f]{12})", sp.stdout)
            self.assertIsNotNone(m)
            sha12 = m.group(1)  # type: ignore[union-attr]

            # Wrong expect_sha256 must abort cleanly without modifying disk
            bad_spec = {
                "edits": [
                    {
                        "file": "service.py",
                        "symbol": "Calculator.add",
                        "expect_sha256": "000000000000",
                        "replace": "    def add(self, a: int, b: int) -> int:\n        return a + b + 1\n",
                    }
                ]
            }
            rc_bad = vibe_apply.cmd_apply(
                argparse.Namespace(
                    path=td,
                    spec="-",
                    dry_run=False,
                    no_ship=True,
                    fast=True,
                    rollback_on_block=True,
                    allow_audit_warn=False,
                    price_in=3.0,
                    budget=1200,
                    no_telemetry=True,
                )
            ) if False else None  # use _validate_and_plan directly for fast unit verification
            plan_bad, errs_bad = vibe_apply._validate_and_plan(root, bad_spec["edits"])
            self.assertEqual(plan_bad, [])
            self.assertTrue(any("sha256 mismatch" in e for e in errs_bad))

            # Matching expect_sha256 + symbol replaces Calculator.add with ZERO old target echoed
            good_spec = [
                {
                    "file": "service.py",
                    "symbol": "Calculator.add",
                    "expect_sha256": sha12,
                    "replace": "    def add(self, a: int, b: int) -> int:\n        return a + b + 100\n",
                }
            ]
            plan_ok, errs_ok = vibe_apply._validate_and_plan(root, good_spec)
            self.assertEqual(errs_ok, [])
            self.assertEqual(len(plan_ok), 1)
            self.assertIn("return a + b + 100", plan_ok[0]["final"])
            self.assertIn("def mul(", plan_ok[0]["final"])

    def test_reproducible_benchmark_runner_and_cli_entrypoint(self) -> None:
        import contextlib
        import io
        repo_root = SCRIPTS_DIR.parent
        bench_script = repo_root / "benchmarks" / "run_bench.py"
        if not bench_script.is_file():
            self.skipTest("benchmarks/run_bench.py not present in standalone skill layout")
        p = subprocess.run(
            [sys.executable, str(bench_script), "--json"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        data = json.loads(p.stdout)
        self.assertIn("tier1_corpus_census", data)
        self.assertIn("tier2_two_symbol_retrieval", data)
        self.assertIn("tier3_fixtures_and_controls", data)
        lit = data["tier3_fixtures_and_controls"]["literal_heavy_180entry_fixture"]
        self.assertLess(lit["skeleton_minify_symbol_tokens"], lit["verbatim_symbol_tokens"])
        census = data["tier1_corpus_census"]
        self.assertEqual(census["skeleton_leq_verbatim_count"], census["file_count"])
        # Verify console_script entrypoint scripts.vibe:main accepts zero args cleanly
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        import scripts.vibe as vibe_cli
        buf = io.StringIO()
        with mock.patch("sys.argv", ["dogflooded-cli", "--help"]), contextlib.redirect_stdout(buf):
            rc = vibe_cli.main()
        self.assertEqual(rc, 0)
        self.assertIn("slice", buf.getvalue())

    def test_go_and_rust_multiline_generics_comments_and_symbol_patching(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")

            # Go: aliased import, raw string containing fake func, generic receiver, multi-line sig, grouped type
            go_file = root / "store.go"
            go_file.write_text(
                'package store\n'
                'import f "fmt"\n'
                'const doc = `\n'
                'func FakeInRawString() {}\n'
                '`\n'
                'type (\n'
                '    ID string\n'
                '    Store[T any] struct {\n'
                '        items map[ID]T\n'
                '    }\n'
                ')\n'
                'func (s *Store[T]) Get(\n'
                '    id ID,\n'
                ') (T, bool) {\n'
                '    v, ok := s.items[id]\n'
                '    return v, ok\n'
                '}\n',
                encoding="utf-8",
            )
            go_rec = vibe_map.parse_file_symbols(go_file, root)
            self.assertIsNotNone(go_rec)
            assert go_rec is not None
            go_names = {s["qualname"] for s in go_rec["symbols"]}
            self.assertIn("fmt", go_rec["imports"])
            self.assertIn("ID", go_names)
            self.assertIn("Store", go_names)
            self.assertIn("Store.Get", go_names)
            self.assertNotIn("FakeInRawString", go_names)

            # Rust: nested block comment, raw string, #[derive], impl with multi-line method + nested inner fn
            rs_file = root / "engine.rs"
            rs_file.write_text(
                '/* outer /* nested\n'
                'pub fn fake_in_comment() {}\n'
                '*/ still comment */\n'
                'const RAW: &str = r#"\n'
                'pub fn fake_in_raw() {}\n'
                '"#;\n'
                '#[derive(Debug, Clone)]\n'
                'pub struct Engine {\n'
                '    pub count: usize,\n'
                '}\n'
                'impl Engine {\n'
                '    #[inline]\n'
                '    pub async fn run(\n'
                '        &self,\n'
                '        limit: usize,\n'
                '    ) -> usize {\n'
                '        fn inner_helper(x: usize) -> usize { x + 1 }\n'
                '        inner_helper(self.count + limit)\n'
                '    }\n'
                '}\n',
                encoding="utf-8",
            )
            rs_rec = vibe_map.parse_file_symbols(rs_file, root)
            self.assertIsNotNone(rs_rec)
            assert rs_rec is not None
            rs_all = set()
            engine_sym = None
            run_sym = None
            for s in rs_rec["symbols"]:
                rs_all.add(s["qualname"])
                if s["qualname"] == "Engine" and s["kind"] == "struct":
                    engine_sym = s
                for ch in s.get("children", []):
                    rs_all.add(ch["qualname"])
                    if ch["qualname"] == "Engine.run":
                        run_sym = ch
            self.assertIn("Engine", rs_all)
            self.assertIn("Engine.run", rs_all)
            self.assertNotIn("fake_in_comment", rs_all)
            self.assertNotIn("fake_in_raw", rs_all)
            self.assertNotIn("Engine.inner_helper", rs_all)
            # Attributes must be included in start line
            self.assertIsNotNone(engine_sym)
            self.assertEqual(engine_sym["start"], 7)  # #[derive(Debug, Clone)]
            self.assertIsNotNone(run_sym)
            self.assertEqual(run_sym["start"], 12)  # #[inline]

            # Zero-target AST symbol patching works on Go methods too
            plan, errs = vibe_apply._validate_and_plan(
                root,
                [{"file": "store.go", "symbol": "Store.Get", "replace": "func (s *Store[T]) Get(id ID) (T, bool) {\n    return s.items[id], true\n}"}],
            )
            self.assertEqual(errs, [])
            self.assertIn("return s.items[id], true", plan[0]["final"])

    def test_vibe_run_argv_list_prevents_shell_injection(self) -> None:
        rc, out, _ = vibe_run.run_command_capture(
            [sys.executable, "-c", "import sys; print(sys.argv[1])", "safe & echo INJECTED"],
            timeout=10,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "safe & echo INJECTED")

    def test_posix_pipeline_normalizer_strips_trailing_tail_head_safely(self) -> None:
        self.assertEqual(vibe_run._normalize_posix_pipeline("pytest -q | tail -5"), "pytest -q")
        self.assertEqual(vibe_run._normalize_posix_pipeline("pytest -q | tail -n 12"), "pytest -q")
        self.assertEqual(vibe_run._normalize_posix_pipeline("cargo test | head -n 20"), "cargo test")
        # Never strip compound commands after the last pipe
        compound = "pytest -q | tail -5; echo done"
        self.assertEqual(vibe_run._normalize_posix_pipeline(compound), compound)
        if os.name != "nt":
            rc, out, _ = vibe_run.run_command_capture(
                f'"{sys.executable}" -c "import sys; print(\'FAIL test_broken_widget\'); sys.exit(1)" | tail -1',
                timeout=10,
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("test_broken_widget", out)

    def test_blender_progress_line_errors_and_keywordless_crashes_kept(self) -> None:
        import vibe_app_filter
        raw = "\n".join(
            [
                "Fra:100 Mem:12.0M | Rendering",
                "Fra:101 Mem:12.1M | Error: missing shader node",
                "Saved: '/tmp/frame_0100.png'",
                "Saved: '/tmp/frame_0101.png' Error: disk full",
                "frame=  101 fps=30 q=28.0 Error: encoder failed",
                "Fra:102 Mem:12.2M | Rendering",
            ]
        )
        out, meta = vibe_app_filter.filter_blender(raw)
        self.assertIn("missing shader node", out)
        self.assertIn("disk full", out)
        self.assertIn("encoder failed", out)
        self.assertEqual(len(meta["artifacts"]["sequences"]), 0)
        self.assertIn("/tmp/frame_0100.png", meta["artifacts"]["deliverables"])

    def test_keywordless_crash_lines_survive_similar_run_collapse(self) -> None:
        import vibe_app_filter
        lines = [f"worker tick ok {i}" for i in range(10)]
        lines.insert(5, "worker tick Segmentation fault (core dumped)")
        lines.insert(7, "worker tick Out of memory: Killed process 4122")
        out, _ = vibe_app_filter.filter_payload("\n".join(lines), app="generic")
        self.assertIn("Segmentation fault", out)
        self.assertIn("Out of memory", out)

    def test_bundled_wheel_assets_synced_and_doctor_passes_isolated(self) -> None:
        import vibe_setup
        bundled_skill = SCRIPTS_DIR / "SKILL.md"
        bundled_hooks = SCRIPTS_DIR / "resources" / "hooks.dogflooded.json"
        self.assertTrue(bundled_skill.is_file())
        self.assertTrue(bundled_hooks.is_file())
        self.assertFalse(bundled_skill.is_symlink())
        self.assertFalse(bundled_hooks.is_symlink())
        self.assertEqual(
            bundled_skill.read_text(encoding="utf-8"),
            (SCRIPTS_DIR.parent / "SKILL.md").read_text(encoding="utf-8"),
        )
        self.assertEqual(
            bundled_hooks.read_text(encoding="utf-8"),
            (SCRIPTS_DIR.parent / "resources" / "hooks.dogflooded.json").read_text(encoding="utf-8"),
        )
        # Simulate installed wheel layout where root SKILL.md / resources do not exist
        with tempfile.TemporaryDirectory() as td:
            fake_root = Path(td)
            resolved_skill = vibe_setup._resolve_bundled_file(fake_root / "SKILL.md", bundled_skill)
            resolved_hooks = vibe_setup._resolve_bundled_file(
                fake_root / "resources" / "hooks.dogflooded.json", bundled_hooks
            )
            self.assertEqual(resolved_skill, bundled_skill)
            self.assertEqual(resolved_hooks, bundled_hooks)

    def test_ml_tqdm_and_orm_query_filters_keep_errors_and_nan(self) -> None:
        import vibe_app_filter
        ml_log = "\n".join(
            ["Epoch 1/3"]
            + [f" {i}%|████      | {i}/100 [00:05<00:05, 18.2it/s, loss=0.412]" for i in range(1, 95, 5)]
            + [" 96%|█████████ | 96/100 [00:09<00:01, 18.0it/s, loss=nan]", "100%|██████████| 100/100 [00:10<00:00, val_loss=0.198]"]
        )
        out_ml, meta_ml = vibe_app_filter.filter_payload(ml_log, app="auto")
        self.assertEqual(meta_ml["app"], "ml")
        self.assertIn("loss=nan", out_ml)
        self.assertIn("val_loss=0.198", out_ml)
        self.assertGreater(meta_ml["savings_pct"], 50.0)

        orm_log = "\n".join(
            [f'prisma:query SELECT "User"."id" FROM "User" WHERE "User"."id" = {i}' for i in range(30)]
            + ["Error: P2002 Unique constraint failed on the fields: (`email`)"]
        )
        out_orm, meta_orm = vibe_app_filter.filter_payload(orm_log, app="auto")
        self.assertEqual(meta_orm["app"], "orm")
        self.assertIn("P2002 Unique constraint failed", out_orm)
        self.assertGreater(meta_orm["savings_pct"], 60.0)

    def test_windows_pipeline_select_object_normalizer(self) -> None:
        self.assertEqual(
            vibe_run._normalize_win_pipeline("pytest -q | Select-Object -Last 10"),
            "pytest -q",
        )
        self.assertEqual(
            vibe_run._normalize_win_pipeline("cargo test | select -First 5"),
            "cargo test",
        )

    def test_wrapped_test_runner_output_routes_to_test_compressor(self) -> None:
        raw = "\n".join(
            [f"tests/test_api.py::test_case_{i} PASSED [ {i}%]" for i in range(1, 60)]
            + ["tests/test_api.py::test_case_60 FAILED [100%]", "AssertionError: expected 200 got 500"]
        )
        comp, did_comp, meta = vibe_run.compress_output(raw, mode="auto", cmd_str="python scripts/run_ci_checks.py", exit_code=1)
        self.assertEqual(meta["mode"], "test")
        self.assertTrue(did_comp)
        self.assertIn("AssertionError: expected 200 got 500", comp)

    def test_ts_ast_parsing_extracts_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ts_file = root / "service.ts"
            ts_file.write_text(
                "import { join } from 'path';\n"
                "export interface UserConfig {\n"
                "  id: string;\n"
                "}\n"
                "export class AuthService {\n"
                "  async verifyToken(tok: string): Promise<boolean> {\n"
                "    return tok.length > 0;\n"
                "  }\n"
                "}\n"
                "export const formatUser = (u: UserConfig) => join(u.id);\n",
                encoding="utf-8",
            )
            rec = vibe_map.parse_file_symbols(ts_file, root)
            self.assertIsNotNone(rec)
            assert rec is not None
            all_qualnames = set()
            for s in rec.get("symbols", []):
                all_qualnames.add(s.get("qualname") or s.get("name"))
                for ch in s.get("children", []):
                    all_qualnames.add(ch.get("qualname") or ch.get("name"))
            self.assertIn("UserConfig", all_qualnames)
            self.assertIn("AuthService", all_qualnames)
            self.assertIn("AuthService.verifyToken", all_qualnames)
            self.assertIn("formatUser", all_qualnames)
            self.assertIn("path", rec.get("imports", []))

    def test_slice_blocks_parent_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            outer = Path(td)
            secret = outer / "secret.txt"
            secret.write_text("TOP_SECRET\n", encoding="utf-8")
            proj = outer / "proj"
            proj.mkdir()

            p = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vibe_slice.py"), "--root", str(proj), "--no-telemetry", "../secret.txt"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("ESCAPES ROOT", p.stdout)
            self.assertNotIn("TOP_SECRET", p.stdout)

    def test_slice_blocks_escaping_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            outer = Path(td)
            secret_dir = outer / "secret_dir"
            secret_dir.mkdir()
            secret = secret_dir / "secret.txt"
            secret.write_text("TOP_SECRET\n", encoding="utf-8")
            proj = outer / "proj"
            proj.mkdir()

            link_path = proj / "leak.txt"
            target_arg = "leak.txt"
            try:
                os.symlink(str(secret), str(link_path))
            except OSError:
                if os.name == "nt":
                    junc = proj / "leak_dir"
                    jr = subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(junc), str(secret_dir)],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    if jr.returncode != 0:
                        self.skipTest("OS does not permit unprivileged symlink or junction creation")
                    target_arg = "leak_dir/secret.txt"
                else:
                    self.skipTest("OS does not permit unprivileged symlink creation")
            p2 = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vibe_slice.py"), "--root", str(proj), "--no-telemetry", target_arg],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(p2.returncode, 0)
            self.assertNotIn("TOP_SECRET", p2.stdout)

    def test_session_audit_detects_real_token_leaks(self) -> None:
        import vibe_session_audit

        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            records = []
            # 5 separate image reads
            for i in range(5):
                records.append({"type": "GENERIC", "content": "Showing binary file of type image/png"})
            # 3 large write_file rewrites
            big_code = "\n".join(f"x_{i} = {i}" for i in range(60))
            for i in range(3):
                records.append({
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "write_file", "args": {"Path": f"render_{i}.py", "Content": big_code}}],
                })
            # 3 large edit_file target echoes
            big_target = "line\n" * 120
            for i in range(3):
                records.append({
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "edit_file", "args": {"Path": "app.py", "Target": big_target, "Replacement": "ok"}}],
                })
            # 4 inline python -c shell commands
            for i in range(4):
                records.append({
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python -c 'print(1)'"}}],
                })
            tp.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

            report, is_err = vibe_session_audit.audit_transcript(str(tp))
            self.assertFalse(is_err)
            self.assertIn("5 separate image reads", report)
            self.assertIn("contact sheet", report)
            self.assertIn("3 large full-file write_file calls", report)
            self.assertIn("3 large edit_file calls", report)
            self.assertIn("4 long/inline shell commands", report)

    def test_vibe_ship_compact_flushes_session_dedup_cache(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            mod._SESSION_SENT_HASHES.clear()
            mod._SESSION_SENT_TS.clear()
            mod._SESSION_SENT_HASHES["dummy|SLICE|a"] = "deadbeef"
            mod._SESSION_SENT_HASHES["dummy|ORIENT|b"] = "cafebabe"
            out, is_err = mod._handle_vibe_ship({"path": td, "action": "compact"})
            self.assertFalse(is_err)
            self.assertEqual(len(mod._SESSION_SENT_HASHES), 0)
            self.assertIn("flushed 2 session-dedup hash(es)", out)

    def test_session_dedup_ttl_and_epoch_auto_flush(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".vibe").mkdir()
            epoch = root / ".vibe" / ".session_epoch"
            epoch.write_text("1", encoding="utf-8")
            mod._SESSION_SENT_HASHES.clear()
            mod._SESSION_SENT_TS.clear()
            mod._SESSION_EPOCH_MTIMES.clear()

            # Record hit and verify active
            mod._record_session_dedup("k1", "sha1")
            self.assertTrue(mod._session_dedup_hit("k1", "sha1", root))

            # Expire via TTL
            mod._SESSION_SENT_TS["k1"] = mod.time.monotonic() - 5000.0
            self.assertFalse(mod._session_dedup_hit("k1", "sha1", root))

            # Epoch file mtime change flushes all session hashes automatically
            mod._record_session_dedup("k2", "sha2")
            self.assertTrue(mod._session_dedup_hit("k2", "sha2", root))
            st = epoch.stat()
            os.utime(str(epoch), ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
            self.assertFalse(mod._session_dedup_hit("k2", "sha2", root))
            self.assertEqual(len(mod._SESSION_SENT_HASHES), 0)

    def test_connected_app_filters_blender_photoshop_chrome(self) -> None:
        import vibe_app_filter

        # Blender: 100 frame lines + float array -> collapses frames while preserving Error
        b_raw = "\n".join(
            [f"Fra:{i} Mem:140M | Time:00:00.20\n00:01.000 render | Saved: 'frame_{i:04d}.jpg'" for i in range(1, 101)]
            + ["verts=[" + ",".join(["0.5"] * 20) + "]", "Error: missing shader"]
        )
        b_out, b_meta = vibe_app_filter.filter_payload(b_raw, app="blender")
        self.assertGreater(b_meta["savings_pct"], 85.0)
        self.assertIn("Error: missing shader", b_out)
        self.assertIn("20 floats omitted", b_out)
        self.assertEqual(vibe_run.detect_mode("blender -b --python render.py"), "blender")

        # Photoshop: 40 layer rows + base64 -> collapses layers & base64 while keeping Warning
        p_raw = "\n".join(
            [f'Layer #{i:02d}: "Badge_{i:02d}" (opacity=100%, blendMode=normal)' for i in range(1, 41)]
            + ["preview=data:image/png;base64," + ("A" * 500), "Warning: Missing font 'Inter'"]
        )
        p_out, p_meta = vibe_app_filter.filter_payload(p_raw, app="photoshop")
        self.assertGreater(p_meta["savings_pct"], 75.0)
        self.assertIn("Missing font", p_out)
        self.assertIn("base64 omitted", p_out)
        self.assertEqual(vibe_run.detect_mode("magick convert input.psd out.png"), "photoshop")

        # Chrome: 50 DOM/a11y sibling rows + empty wrappers + base64 -> keeps button & error
        c_raw = "\n".join(
            [f'  uid=1_{i} generic ""\n  uid=2_{i} listitem "Row #{i}"' for i in range(1, 51)]
            + ['img src="data:image/webp;base64,' + ("B" * 500) + '"', 'uid=9_9 button "Pay" (Error: 500)']
        )
        c_out, c_meta = vibe_app_filter.filter_payload(c_raw, app="chrome")
        self.assertGreater(c_meta["savings_pct"], 75.0)
        self.assertIn('button "Pay"', c_out)
        self.assertIn("base64 omitted", c_out)
        self.assertEqual(vibe_run.detect_mode("playwright screenshot https://example.com"), "chrome")

    def test_v17_signatures_only_and_cross_flag_subsumption(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code = "\n".join(
                [
                    'def compute_price(qty: int, unit_cents: int = 100) -> int:',
                    '    """Compute total price in cents with bulk discount."""',
                    "    subtotal = qty * unit_cents",
                    "    for step in range(40):",
                    "        subtotal += step * 0",
                    "    if qty >= 10:",
                    "        return int(subtotal * 0.9)",
                    "    return subtotal",
                ]
                + [f"CONST_{i} = {i}" for i in range(60)]
            )
            (root / "billing.py").write_text(code, encoding="utf-8")

            mod._SESSION_SENT_HASHES.clear()
            mod._SESSION_SENT_TS.clear()
            sig_out, sig_err = mod._handle_vibe_slice(
                {"root": td, "targets": ["billing.py::compute_price"], "signatures_only": True}
            )
            self.assertFalse(sig_err)
            self.assertIn("compute_price(qty:int, unit_cents:int=?)->int", sig_out)
            self.assertIn("Compute total price in cents", sig_out)
            self.assertNotIn("subtotal = qty * unit_cents", sig_out)

            mod._SESSION_SENT_HASHES.clear()
            mod._SESSION_SENT_TS.clear()
            full_out, full_err = mod._handle_vibe_slice(
                {"root": td, "targets": ["billing.py::compute_price"], "raw_unredacted": True}
            )
            self.assertFalse(full_err)
            self.assertNotIn("ALREADY IN SESSION CONTEXT", full_out)

            sub_out, sub_err = mod._handle_vibe_slice(
                {"root": td, "targets": ["billing.py::compute_price"], "skeleton": True, "minify": True}
            )
            self.assertFalse(sub_err)
            self.assertIn("ALREADY IN SESSION CONTEXT", sub_out)

    def test_v17_mcp_spill_guard_defers_without_poisoning_dedup(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fns = []
            for k in range(1, 5):
                body = "\n".join([f"    acc_{i} = x + {i} * {k} + (x // 2)" for i in range(55)])
                fns.append(f"def worker_{k}(x: int) -> int:\n{body}\n    return acc_0\n")
            (root / "heavy.py").write_text("\n".join(fns), encoding="utf-8")

            mod._SESSION_SENT_HASHES.clear()
            mod._SESSION_SENT_TS.clear()
            out, is_err = mod._handle_vibe_slice(
                {
                    "root": td,
                    "targets": [f"heavy.py::worker_{k}" for k in range(1, 5)],
                    "budget": 650,
                }
            )
            self.assertFalse(is_err)
            self.assertIn("DEFERRED BY SPILL-GUARD", out)

            w4_out, w4_err = mod._handle_vibe_slice(
                {"root": td, "targets": ["heavy.py::worker_4"]}
            )
            self.assertFalse(w4_err)
            self.assertIn("def worker_4", w4_out)
            self.assertNotIn("ALREADY IN SESSION CONTEXT", w4_out)

    def test_v17_multi_span_top_to_bottom_and_caller_contract_warn(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = "\n".join(
                [
                    "def add_tax(amount: int) -> int:",
                    "    return int(amount * 1.1)",
                    "",
                    "def checkout() -> int:",
                    "    return add_tax(100)",
                    "",
                    "FOOTER = 'v1'",
                ]
            )
            (root / "shop.py").write_text(src, encoding="utf-8")

            spec = {
                "edits": [
                    {
                        "file": "shop.py",
                        "start_line": 1,
                        "end_line": 2,
                        "replace": "def add_tax(amount: int, tax_rate: float) -> int:\n    rate = tax_rate\n    return int(amount * (1.0 + rate))",
                    },
                    {
                        "file": "shop.py",
                        "start_line": 7,
                        "end_line": 7,
                        "replace": "FOOTER = 'v2'",
                    },
                ]
            }
            spec_file = root / "spec.json"
            spec_file.write_text(json.dumps(spec), encoding="utf-8")

            import io as _io
            import contextlib as _cl

            buf = _io.StringIO()
            with _cl.redirect_stdout(buf):
                rc = vibe_apply.main(["apply", td, "--spec", str(spec_file), "--no-ship", "--no-telemetry"])
            self.assertEqual(rc, 0)
            updated = (root / "shop.py").read_text(encoding="utf-8")
            self.assertIn("FOOTER = 'v2'", updated)
            self.assertIn("def checkout() -> int:", updated)
            report = buf.getvalue()
            self.assertIn("contract_warn:", report)
            self.assertIn("add_tax", report)

    def test_v17_answer_grounding_and_fact_checker(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "auth.py").write_text(
                "\n".join(
                    [
                        "def verify_token(token: str, strict: bool = True, cache=[]) -> Optional[dict]:",
                        '    """Verify JWT signature and return claims or None."""',
                        "    if not token:",
                        "        return None",
                        "    try:",
                        "        return {'sub': token}",
                        "    except Exception:",
                        "        pass",
                    ]
                ),
                encoding="utf-8",
            )
            (root / "api.py").write_text(
                "from auth import verify_token\n\ndef handle(req):\n    return verify_token(req)\n",
                encoding="utf-8",
            )

            g_out, g_err = mod._handle_vibe_ship(
                {"path": td, "action": "ground", "query": "verify_token"}
            )
            self.assertFalse(g_err)
            self.assertIn("auth.py:L1-L8", g_out)
            self.assertIn("api.py:L4", g_out)
            self.assertIn("mutable default arg", g_out)
            self.assertIn("NO DIRECT TEST FOUND", g_out)

            bad_draft = (
                "Great question! In `ghost.py:L12` and `auth.py:L99`, calling "
                "`verify_token()` with zero arguments validates the user."
            )
            v_out, v_err = mod._handle_vibe_ship(
                {"path": td, "action": "verify_answer", "query": bad_draft}
            )
            self.assertFalse(v_err)
            self.assertIn("FAIL", v_out)
            self.assertIn("[HALLUCINATED FILE]", v_out)
            self.assertIn("[OUT-OF-RANGE LINE]", v_out)
            self.assertIn("[ARITY MISMATCH]", v_out)
            self.assertIn("[STYLE BLOAT]", v_out)

            good_draft = "Token validation runs in `auth.py:L1-L8` via `verify_token(req)` called from `api.py:L4`."
            ok_out, _ = mod._handle_vibe_ship(
                {"path": td, "action": "verify_answer", "query": good_draft}
            )
            self.assertIn("ANSWER VERIFICATION: PASS", ok_out)

    def test_v18_symbol_sub_isolation_and_targeted_tests_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "calc.py").write_text(
                "\n".join(
                    [
                        "def alpha(x: int) -> int:",
                        "    factor = 2",
                        "    return x * factor",
                        "",
                        "def beta(x: int) -> int:",
                        "    factor = 2",
                        "    return x + factor",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "test_calc.py").write_text(
                "\n".join(
                    [
                        "import unittest",
                        "from calc import alpha, beta",
                        "",
                        "class TestCalc(unittest.TestCase):",
                        "    def test_alpha(self):",
                        "        self.assertEqual(alpha(5), 15)",
                        "    def test_beta(self):",
                        "        self.assertEqual(beta(5), 7)",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # 1. Symbol-scoped `sub` patches `factor = 2` ONLY inside `alpha` (leaving `beta` untouched!)
            # and passes targeted unit tests automatically!
            spec_ok = {
                "edits": [
                    {
                        "file": "calc.py",
                        "symbol": "alpha",
                        "sub": [["factor = 2", "factor = 3"]],
                    }
                ]
            }
            sf_ok = root / "spec_ok.json"
            sf_ok.write_text(json.dumps(spec_ok), encoding="utf-8")

            import io as _io
            import contextlib as _cl

            buf = _io.StringIO()
            with _cl.redirect_stdout(buf):
                rc = vibe_apply.main(
                    ["apply", td, "--spec", str(sf_ok), "--no-ship", "--targeted-tests", "--rollback-on-block", "--no-telemetry"]
                )
            self.assertEqual(rc, 0)
            updated = (root / "calc.py").read_text(encoding="utf-8")
            self.assertIn("def alpha(x: int) -> int:\n    factor = 3", updated)
            self.assertIn("def beta(x: int) -> int:\n    factor = 2", updated)
            self.assertIn("targeted_tests: PASS", buf.getvalue())

            # 2. Breaking `alpha` fails targeted tests and auto-rolls back `calc.py`!
            spec_bad = {
                "edits": [
                    {
                        "file": "calc.py",
                        "symbol": "alpha",
                        "sub": [["factor = 3", "factor = 99"]],
                    }
                ]
            }
            sf_bad = root / "spec_bad.json"
            sf_bad.write_text(json.dumps(spec_bad), encoding="utf-8")
            buf2 = _io.StringIO()
            with _cl.redirect_stdout(buf2):
                rc2 = vibe_apply.main(
                    ["apply", td, "--spec", str(sf_bad), "--no-ship", "--targeted-tests", "--rollback-on-block", "--no-telemetry"]
                )
            self.assertNotEqual(rc2, 0)
            self.assertIn("ROLLED BACK — targeted tests FAILED", buf2.getvalue())
            self.assertIn("factor = 3", (root / "calc.py").read_text(encoding="utf-8"))

    def test_v18_post_edit_delta_slice_dedup(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lines = ["def big_pipeline(n: int) -> int:", "    total = 0"]
            for i in range(1, 55):
                lines.append(f"    total += (n + {i}) % 7")
            lines.append("    return total")
            (root / "pipe.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

            mod._SESSION_SENT_HASHES.clear()
            mod._SESSION_SENT_TS.clear()
            mod._SESSION_SENT_TEXTS.clear()

            first_out, err1 = mod._handle_vibe_slice({"root": td, "targets": ["pipe.py::big_pipeline"]})
            self.assertFalse(err1)
            self.assertNotIn("DELTA FROM PREVIOUS SLICE", first_out)

            # Mutate 1 line out of 57 lines -> re-slicing (non-raw) emits compact delta instead of 57 lines!
            lines[25] = "    total += (n + 999) % 13"
            (root / "pipe.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
            delta_out, err2 = mod._handle_vibe_slice({"root": td, "targets": ["pipe.py::big_pipeline"]})
            self.assertFalse(err2)
            self.assertIn("DELTA FROM PREVIOUS SLICE", delta_out)
            self.assertIn("+     total += (n + 999) % 13", delta_out)
            self.assertLess(len(delta_out), len(first_out) * 0.45)

            # Opt-in numbered=True preserves explicit 1-indexed line prefixes
            num_out, err_n = mod._handle_vibe_slice(
                {"root": td, "targets": ["pipe.py::big_pipeline"], "numbered": True, "force_full": True}
            )
            self.assertFalse(err_n)
            self.assertIn("26|     total += (n + 999) % 13", num_out)

            # raw_unredacted=True still returns 100% full verbatim body for editing!
            raw_out, err3 = mod._handle_vibe_slice(
                {"root": td, "targets": ["pipe.py::big_pipeline"], "raw_unredacted": True}
            )
            self.assertFalse(err3)
            self.assertNotIn("DELTA FROM PREVIOUS SLICE", raw_out)
            self.assertIn("total += (n + 50) % 7", raw_out)

    def test_v18_autopilot_and_vibedsl_one_turn(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orders.py").write_text(
                "\n".join(
                    [
                        "def apply_discount(cents: int, pct: int = 10) -> int:",
                        '    """Apply integer percentage discount."""',
                        "    return cents - (cents * pct // 100)",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (root / "tests").mkdir()
            (root / "tests" / "test_orders.py").write_text(
                "import unittest\nfrom orders import apply_discount\n"
                "class T(unittest.TestCase):\n"
                "    def test_apply_discount(self):\n"
                "        self.assertEqual(apply_discount(100), 90)\n",
                encoding="utf-8",
            )

            # 1. 1-turn autopilot returns edit-ready slice + sha256 + contracts + fast_test
            ap_out, ap_err = mod._handle_vibe_orient(
                {"path": td, "query": "apply_discount", "autopilot": True}
            )
            self.assertFalse(ap_err)
            self.assertIn("# VIBE AUTOPILOT:", ap_out)
            self.assertIn("sha256=", ap_out)
            self.assertIn("fast_test:", ap_out)
            self.assertIn("test_orders", ap_out)

            # 2. VibeDSL executes multi-op inspection + symbol micro-sub in 1 call
            dsl_prog = (
                '@sig orders.py; '
                '@sub orders.py::apply_discount "pct: int = 10" -> "pct: int = 15"; '
                '@ground orders.py::apply_discount'
            )
            dsl_out, dsl_err = mod._handle_vibe_ship({"path": td, "action": "dsl", "query": dsl_prog})
            self.assertFalse(dsl_err)
            self.assertIn("pct: int = 15", (root / "orders.py").read_text(encoding="utf-8"))
            self.assertIn("# ANSWER GROUNDING:", dsl_out)

    def test_v18_polyglot_ast_parsers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            samples = {
                "app.rb": "require 'json'\nclass Billing\n  def charge(cents)\n    cents\n  end\nend\n",
                "User.php": "<?php\nuse App\\Auth;\nclass User {\n  public function fullName(string $a): string { return $a; }\n}\n",
                "schema.sql": "CREATE TABLE accounts (\n  id INT PRIMARY KEY\n);\nCREATE VIEW active_accounts AS SELECT * FROM accounts;\n",
                "api.graphql": "type Query {\n  user(id: ID!): User\n}\ntype User {\n  id: ID!\n}\n",
                "svc.proto": 'syntax = "proto3";\nmessage OrderReq { int32 id = 1; }\nservice OrderSvc { rpc Get(OrderReq) returns (OrderReq); }\n',
                "math.zig": 'const std = @import("std");\npub const Vec2 = struct { x: f32, y: f32 };\npub fn dot(a: Vec2, b: Vec2) f32 {\n  return a.x * b.x;\n}\n',
                "worker.ex": "defmodule App.Worker do\n  alias App.Repo\n  def perform(job_id) do\n    job_id\n  end\nend\n",
            }
            for fname, body in samples.items():
                fp = root / fname
                fp.write_text(body, encoding="utf-8")
                rec = vibe_map.parse_file_symbols(fp, root)
                self.assertIsNotNone(rec, f"failed to parse {fname}")
                self.assertGreaterEqual(len(rec["symbols"]), 1, f"0 symbols extracted from {fname}")

    def test_v18_traceback_autopilot_and_caller_ripples(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pricing.py").write_text(
                "\n".join(
                    [
                        "def split_bill(total_cents: int, guests: int) -> int:",
                        "    fee = 50",
                        "    per_head = (total_cents + fee) // guests",
                        "    return per_head",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (root / "checkout.py").write_text(
                "from pricing import split_bill\n\ndef run_order() -> int:\n    share = split_bill(1200, 0)\n    return share\n",
                encoding="utf-8",
            )
            tb = (
                "Traceback (most recent call last):\n"
                '  File "checkout.py", line 4, in run_order\n'
                "    share = split_bill(1200, 0)\n"
                '  File "pricing.py", line 3, in split_bill\n'
                "    per_head = (total_cents + fee) // guests\n"
                "ZeroDivisionError: integer division or modulo by zero\n"
            )
            ap_out, ap_err = mod._handle_vibe_orient({"path": td, "query": tb, "autopilot": True})
            self.assertFalse(ap_err)
            self.assertIn("traceback-root-cause", ap_out)
            self.assertIn("CRASH@L3", ap_out)
            self.assertIn(">>>    3|", ap_out)
            self.assertIn("caller_ripples (exact usage):", ap_out)
            self.assertIn("share = split_bill(1200, 0)", ap_out)

    def test_v18_delete_symbol_and_insert_before_after_dsl(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "service.py").write_text(
                "\n".join(
                    [
                        "def legacy_unused(x: int) -> int:",
                        "    return x * 999",
                        "",
                        "def process_payment(cents: int) -> str:",
                        "    charged = cents",
                        "    return f'paid:{charged}'",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            dsl = (
                "@del_sym service.py::legacy_unused; "
                '@before service.py::process_payment "    charged = cents" += "    if cents <= 0:\\n        raise ValueError(\'bad\')"; '
                '@after service.py::process_payment "    charged = cents" += "    charged += 10"'
            )
            out, is_err = mod._handle_vibe_ship({"path": td, "action": "dsl", "query": dsl})
            self.assertFalse(is_err, out)
            updated = (root / "service.py").read_text(encoding="utf-8")
            self.assertNotIn("legacy_unused", updated)
            self.assertIn("if cents <= 0:", updated)
            self.assertIn("charged += 10", updated)

    def test_v18_auto_pitfall_immunization_recall(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "math_mod.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
            (root / "tests").mkdir()
            (root / "tests" / "test_math.py").write_text(
                "import unittest\nfrom math_mod import double\n"
                "class T(unittest.TestCase):\n    def test_double(self):\n        self.assertEqual(double(4), 8)\n",
                encoding="utf-8",
            )
            spec_bad = {"edits": [{"file": "math_mod.py", "symbol": "double", "sub": [["x * 2", "x * 5"]]}]}
            sf = root / "bad.json"
            sf.write_text(json.dumps(spec_bad), encoding="utf-8")
            import io as _io
            import contextlib as _cl
            with _cl.redirect_stdout(_io.StringIO()):
                rc = vibe_apply.main(["apply", td, "--spec", str(sf), "--no-ship", "--targeted-tests", "--rollback-on-block", "--no-telemetry"])
            self.assertNotEqual(rc, 0)
            self.assertTrue((root / ".vibe" / "AUTO_PITFALLS.jsonl").is_file())

            ap_out, ap_err = mod._handle_vibe_orient({"path": td, "query": "double", "autopilot": True})
            self.assertFalse(ap_err)
            self.assertIn("[PAST ROLLBACK on math_mod.py]", ap_out)

    def test_v18_polyglot_ts_rust_go_caller_drift_and_risks(self) -> None:
        mod = _load_mcp_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            orig_ts = "export function parsePayload(raw: string): any {\n  const obj = JSON.parse(raw);\n  return obj!.id;\n}\n"
            (root / "parser.ts").write_text(orig_ts, encoding="utf-8")
            (root / "handler.ts").write_text("import { parsePayload } from './parser';\nexport function run(s: string) { return parsePayload(s); }\n", encoding="utf-8")
            (root / "engine.rs").write_text("pub fn decode(buf: Option<i32>) -> i32 {\n    let v = buf.unwrap();\n    unsafe { v }\n}\n", encoding="utf-8")
            (root / "store.go").write_text("package main\nfunc Save(k string) {\n    _ = writeDisk(k)\n}\n", encoding="utf-8")

            g_ts, _ = mod._handle_vibe_ship({"path": td, "action": "ground", "query": "parser.ts::parsePayload"})
            self.assertIn("unguarded `JSON.parse()`", g_ts)
            self.assertIn("TypeScript `any`", g_ts)
            self.assertIn("non-null `!.`", g_ts)

            g_rs, _ = mod._handle_vibe_ship({"path": td, "action": "ground", "query": "engine.rs::decode"})
            self.assertIn(".unwrap()", g_rs)
            self.assertIn("`unsafe` block", g_rs)

            g_go, _ = mod._handle_vibe_ship({"path": td, "action": "ground", "query": "store.go::Save"})
            self.assertIn("ignored return/error value", g_go)

            # Check TypeScript caller arity drift warning when required params grow 1 -> 2
            import vibe_ground
            warns = vibe_ground.check_signature_drift(
                root,
                [
                    {
                        "rel": "parser.ts",
                        "original": orig_ts,
                        "final": "export function parsePayload(raw: string, schemaVersion: number): any {\n  return JSON.parse(raw);\n}\n",
                    }
                ],
            )
            self.assertTrue(any("handler.ts:L2" in w for w in warns), f"expected TS drift warning, got {warns}")

    def test_v18_global_mcp_spill_shield_and_wire_decompress(self) -> None:
        mod = _load_mcp_module()
        huge = "\n".join([f"scripts/vibe_module_{i % 5}.py: line {i} payload data " + ("x" * 60) for i in range(250)])
        shielded = mod._apply_global_mcp_shield("vibe_ship", {"action": "diff"}, huge)
        self.assertLessEqual(len(shielded.encode("utf-8")), 9400)
        self.assertIn("MCP SPILL-SHIELD", shielded)

        # Bypassed when force_full=True
        unshielded = mod._apply_global_mcp_shield("vibe_ship", {"action": "diff", "force_full": True}, huge)
        self.assertEqual(unshielded, huge)

        # Wire alias roundtrip inside VibeDSL
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pkg" / "sub").mkdir(parents=True)
            (root / "pkg" / "sub" / "mod.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
            prog = "@p1=pkg/sub/\n@sub @p1mod.py::greet \"'hi'\" -> \"'hello'\""
            _out, is_err = mod._handle_vibe_ship({"path": td, "action": "dsl", "query": prog})
            self.assertFalse(is_err)
            self.assertIn("'hello'", (root / "pkg" / "sub" / "mod.py").read_text(encoding="utf-8"))

    def test_v18_codex_audit_capped_skeleton_never_inflates_and_compact_schema(self) -> None:
        mod = _load_mcp_module()
        import vibe_common as vc
        import vibe_mcp_schemas as vschemas

        # 1. MCP wire schema must stay ultra-lean (< 1,350 tokens across all 6 tools combined)
        wire = json.dumps(vschemas.TOOL_DEFINITIONS, ensure_ascii=False, separators=(",", ":"))
        self.assertLess(vc.estimate_tokens(wire), 1350)

        repo_root = SCRIPTS_DIR.parent
        # 2. Default-capped (max_lines=160) skeleton+minify on visit_Call must strictly reduce tokens vs verbatim
        mod._SESSION_SENT_HASHES.clear()
        s_verb, e1 = mod._handle_vibe_slice(
            {"root": str(repo_root), "targets": ["scripts/vibe_audit.py::_PythonAuditor.visit_Call"], "raw_unredacted": True}
        )
        mod._SESSION_SENT_HASHES.clear()
        s_skel, e2 = mod._handle_vibe_slice(
            {"root": str(repo_root), "targets": ["scripts/vibe_audit.py::_PythonAuditor.visit_Call"], "skeleton": True, "minify": True}
        )
        mod._SESSION_SENT_HASHES.clear()
        s_foc, e3 = mod._handle_vibe_slice(
            {"root": str(repo_root), "targets": ["scripts/vibe_audit.py::_PythonAuditor.visit_Call?subprocess"]}
        )
        self.assertFalse(e1 or e2 or e3)
        self.assertLess(vc.estimate_tokens(s_skel), vc.estimate_tokens(s_verb))
        self.assertIn("focus=subprocess", s_foc)
        self.assertLess(vc.estimate_tokens(s_foc), int(vc.estimate_tokens(s_verb) * 0.35))

        # 3. Deterministic compact handoff must produce identical token counts across repeated runs
        bench_file = repo_root / "benchmarks" / "run_bench.py"
        if bench_file.is_file():
            import importlib.util
            spec = importlib.util.spec_from_file_location("run_bench_mod", str(bench_file))
            assert spec and spec.loader
            rb = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(rb)
            c1 = rb.bench_deterministic_compact_handoff()
            c2 = rb.bench_deterministic_compact_handoff()
            self.assertEqual(c1["compact_handoff_only_tokens"], c2["compact_handoff_only_tokens"])
            self.assertEqual(c1["handoff_plus_active_symbol_slice_tokens"], c2["handoff_plus_active_symbol_slice_tokens"])

    def test_v181_ten_connected_app_filters_and_twelve_agent_mcp_installer(self) -> None:
        import vibe_app_filter as vaf
        import vibe_setup as vset

        # 1. All 7 new connected-app filters auto-detect, compress heavily, and preserve errors
        cases = [
            ("figma", '{"name":"Hero","absoluteBoundingBox":{"x":0},"fillGeometry":[{"path":"M0 0 ' + ("L10 20 " * 60) + '"}]}\n'
             + "\n".join(f'  "blendMode": "PASS_THROUGH"' for _ in range(18))
             + '\n  "error": "missing font Inter-Bold"'),
            ("unity", "\n".join(f"Shader compiler: compiling variant {i}/400" for i in range(40))
             + "\nAssets/Player.cs(42,12): error CS1002: ; expected"),
            ("unreal", "\n".join(f"LogShaderCompilers: Display: Compiling shader {i}" for i in range(40))
             + "\nLogScript: Error: Assertion failed: Actor != nullptr"),
            ("roblox", "\n".join(f"Workspace.Map.Part{i} CFrame.new(1.0, 2.0, 3.0, 1, 0, 0, 0, 1, 0, 0, 0, 1)" for i in range(30))
             + "\nServerScriptService.Main:14: ScriptError: attempt to index nil"),
            ("docker", "\n".join(f"a1b2c3d4e5f6: Pulling fs layer {i}" for i in range(35))
             + "\nERROR: failed to solve: process exited with exit code 1"),
            ("sql", " id | email | status\n----+-------+--------\n"
             + "\n".join(f" {i} | user{i}@example.com | active" for i in range(45))
             + "\n(45 rows)\nERROR: duplicate key value violates unique constraint"),
            ("ci", "\n".join(f"2026-12-27T08:00:{i%60:02d}Z npm warn deprecated pkg-{i}@1.0.0" for i in range(35))
             + "\n2026-12-27T08:01:00Z ##[error]Process completed with exit code 1."),
        ]
        for expected_app, payload in cases:
            out, meta = vaf.filter_payload(payload, app="auto")
            self.assertEqual(meta["app"], expected_app)
            self.assertGreater(meta["savings_pct"], 55.0, f"{expected_app} did not compress enough: {meta}")
            self.assertIn("error", out.lower())

        # 2. All 12 AI coding agents supported by vibe_setup install-mcp + atomic --write
        self.assertGreaterEqual(len(vset.MCP_CLIENTS), 12)
        for client in vset.MCP_CLIENTS:
            snippet, meta = vset.build_mcp_snippet(client)
            self.assertIn("dogflooded", snippet)
            if meta["format"] == "json":
                parsed = json.loads(snippet)
                self.assertIn(meta["root_key"], parsed)

        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "mcp.json"
            rc = vset.main(["install-mcp", "cursor", "--write", "--target", str(target)])
            self.assertEqual(rc, 0)
            written = json.loads(target.read_text(encoding="utf-8"))
            self.assertIn("dogflooded", written["mcpServers"])

    def test_v182_blender_explicit_artifact_manifest_and_sequences(self):
        import vibe_app_filter as vaf

        lines = [
            "Blender 4.2.0 (hash 000000)",
            "Saved: 'out/preview.png'",
        ]
        for i in range(1, 61):
            lines.append(f"Fra:{i} Mem:210.4M (Peak 240.0M) | Sample 64/64")
            lines.append(f"Saved: 'out/frame_{i:04d}.png'")
        lines.extend(
            [
                "Output #0, mp4, to 'out/final_reel.mp4':",
                "frame=   30 fps= 24 q=22.0 size=   512kB time=00:00:01.25 bitrate=3355.4kbits/s speed=1.0x",
                "frame=   60 fps= 24 q=22.0 size=  1024kB time=00:00:02.50 bitrate=3355.4kbits/s speed=1.0x",
            ]
        )
        raw = "\n".join(lines)
        out, meta = vaf.filter_payload(raw, app="auto")
        self.assertEqual(meta["app"], "blender")
        self.assertGreaterEqual(meta["savings_pct"], 85.0)
        arts = meta["artifacts"]
        self.assertEqual(arts["deliverables"], ["out/preview.png", "out/final_reel.mp4"])
        self.assertEqual(len(arts["sequences"]), 1)
        self.assertEqual(arts["sequences"][0]["first"], "out/frame_0001.png")
        self.assertEqual(arts["sequences"][0]["last"], "out/frame_0060.png")
        self.assertEqual(arts["sequences"][0]["count"], 60)
        self.assertIn("[artifacts: out/preview.png, out/final_reel.mp4 | seq: out/frame_0001.png..out/frame_0060.png (60 frames)]", out)

    def test_v190_eighteen_connected_apps_and_wrapper_autodetect(self):
        import vibe_app_filter as vaf
        import vibe_run as vr

        self.assertEqual(len([a for a in vaf.SUPPORTED_APPS if a != "generic"]), 20)

        fixtures = {
            "xcode": "\n".join([f"CompileSwift normal arm64 File{i}.swift" for i in range(40)] + ["File12.swift:9: error: cannot find 'foo'", "** BUILD FAILED **"]),
            "android": "\n".join([f"> Task :app:compileTask{i} UP-TO-DATE" for i in range(40)] + ["FATAL EXCEPTION: main NullPointerException"]),
            "terraform": "\n".join([f"aws_s3_bucket.b{i}: Refreshing state... [id=b-{i}]" for i in range(40)] + ["Plan: 1 to add, 0 to change, 0 to destroy."]),
            "cloud": "\n".join(['{"Arn": "arn:aws:s3:::demo",'] + [f'"RequestId": "req-{i}",\n"ETag": "etag-{i}",' for i in range(25)] + ['"Status": "Error: AccessDenied"}']),
            "godot": "\n".join(["Godot Engine v4.3.stable"] + [f"Importing: res://assets/sprite_{i}.png" for i in range(40)] + ["SCRIPT ERROR: Invalid get index 'hp'"]),
            "davinci": "\n".join(["aerender version 24.0"] + [f"PROGRESS: 0:00:0{i%9}:00 ({i}): 1 Seconds" for i in range(40)] + ["Output To: 'renders/final_cut.mp4'"]),
            "frontend": "\n".join([f"dist/assets/chunk-{i}.js   12.4 kB | gzip: 4.1 kB" for i in range(40)] + ["transforming (412)", "ERROR: failed to resolve import './missing'"]),
            "obsidian": "---\n" + "\n".join([f"prop_{i}: val_{i}" for i in range(25)]) + "\n---\n# Vault Note\nSee [[ProjectPlan]]\n" + "\n".join([f"- backlink [[Note{i}]]" for i in range(20)]),
        }
        for expected_app, raw in fixtures.items():
            out, meta = vaf.filter_payload(raw, app="auto")
            self.assertEqual(meta["app"], expected_app, f"failed app detect for {expected_app}")
            self.assertGreater(meta["savings_pct"], 40.0, f"weak savings for {expected_app}: {meta}")
            if expected_app == "davinci":
                self.assertIn("renders/final_cut.mp4", meta["artifacts"]["deliverables"])

        # Verify vibe_run auto-probes connected-app output even under a generic wrapper command
        wrapped_out, was_comp, run_meta = vr.compress_output(
            fixtures["terraform"], mode="auto", cmd_str="python deploy_wrapper.py", exit_code=0
        )
        self.assertTrue(was_comp)
        self.assertEqual(run_meta["mode"], "terraform")
        self.assertIn("Plan: 1 to add", wrapped_out)

    def test_v190_vibe_run_accepts_path_alias_in_mcp_server(self):
        import tempfile
        import vibe_mcp_server as vms

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "hello_marker.txt"
            p.write_text("marker_ok", encoding="utf-8")
            out, is_err = vms._handle_vibe_run(
                {"path": td, "cmd": 'python -c "import os; print(os.path.exists(\'hello_marker.txt\'))"'}
            )
            self.assertFalse(is_err, out)
            self.assertIn("True", out)


if __name__ == "__main__":
    unittest.main()
