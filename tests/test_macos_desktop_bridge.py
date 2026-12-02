"""Unit tests for macOS compatibility & Antigravity Desktop bidirectional bridge."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


class TestMacOSCompatibility(unittest.TestCase):
    def test_darwin_process_tree_and_self_metrics_fallback(self) -> None:
        import commands
        import executor
        import math_decision_model as mdm
        from utils import quota

        # 1. commands._read_self_proc_metrics works cleanly when /proc/self/stat is absent
        with patch("os.path.exists", return_value=False):
            cpu, mem, up = commands._read_self_proc_metrics()
        self.assertGreaterEqual(cpu, 0.0)
        self.assertGreater(mem, 0.0)
        self.assertTrue(up)

        # 2. math_decision_model BSD `ps` fallback works when /proc is absent
        ps_tree_out = "  100     1   100\n  101   100   100\n  102   101   100\n  999     1   999\n"
        ps_cpu_out = "  100 R   0:01.20\n  101 S   0:02.50\n  102 R   0:00.10\n"
        with patch("os.path.isdir", return_value=False), \
             patch("subprocess.check_output", side_effect=[ps_tree_out, ps_cpu_out]):
            pids = mdm.snapshot_process_group_pids(100, fast_subtree=False)
            self.assertEqual(pids, {100, 101, 102})
            vstate = mdm.ProcessVitalityState()
            res = mdm.measure_process_tree_vitality(100, vstate, precomputed_pids=pids)
            self.assertTrue(res["active"])
            self.assertGreater(res["vitality"], 0.0)

        # 3. executor._get_process_tree_status uses macOS BSD `ps -axo` without Linux-only wchan:20
        mac_ps = (
            "  PID  PPID STAT COMM              TIME ARGS\n"
            "  200     1 S    agy           00:01.00 /opt/homebrew/bin/agy acp\n"
            "  201   200 R    python3       00:03.50 python3 -m unittest\n"
        )
        with patch("os.path.isdir", return_value=False), \
             patch.object(sys, "platform", "darwin"), \
             patch("subprocess.check_output", return_value=mac_ps) as mock_co:
            status = executor._get_process_tree_status(200)
        self.assertIn("python3", status["worker_names"])
        called_cmd = mock_co.call_args[0][0]
        self.assertIn("-axo", called_cmd)
        self.assertNotIn("wchan:20", ",".join(called_cmd))

        # 4. quota._get_csrf_token macOS `ps eww` fallback
        with patch.dict(os.environ, {}, clear=True), \
             patch("os.path.isdir", return_value=False), \
             patch("subprocess.check_output", return_value="agy /Applications/Antigravity.app ANTIGRAVITY_CSRF_TOKEN=tok-mac-123\n"):
            self.assertEqual(quota._get_csrf_token(), "tok-mac-123")


class TestDesktopBidirectionalBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.desktop_home = os.path.join(self.tmp.name, "desktop_home")
        self.cli_home = os.path.join(self.tmp.name, "cli_home")
        self.cfg_dir = os.path.join(self.tmp.name, "config_dir")
        self.proj_dir = os.path.join(self.tmp.name, "my_project")
        os.makedirs(self.desktop_home, exist_ok=True)
        os.makedirs(self.cli_home, exist_ok=True)
        os.makedirs(self.cfg_dir, exist_ok=True)
        os.makedirs(self.proj_dir, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_handoff_via_conversation_service_and_pull_back(self) -> None:
        from utils import desktop_bridge

        # Write desktop project registry & config
        with open(os.path.join(self.desktop_home, "projects.json"), "w", encoding="utf-8") as f:
            json.dump({"projects": [{"id": "proj-mac-1", "path": self.proj_dir}]}, f)

        session_data = {
            "project": self.proj_dir,
            "conversation": "11111111-1111-1111-1111-111111111111",
            "model": "gemini-3.8-flash-low",
            "last_user_query": "排查登录接口超时",
            "last_ai_summary": "已定位是连接池未关闭，准备修改 server.py",
        }

        class _FakeHTTPResp:
            def __init__(self, obj: dict):
                self._raw = json.dumps(obj).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._raw

        captured_reqs = []

        def fake_urlopen(req, timeout=8.0):
            body = json.loads(req.data.decode("utf-8"))
            captured_reqs.append((req.full_url, body))
            if req.full_url.endswith("/CreateConversation"):
                return _FakeHTTPResp({"conversation": {"id": "22222222-2222-2222-2222-222222222222"}})
            return _FakeHTTPResp({
                "id": "22222222-2222-2222-2222-222222222222",
                "state": {"summary": "已在桌面端修复连接池泄漏", "runState": "RUN_STATE_IDLE"},
            })

        with patch.dict(os.environ, {
            "ANTIGRAVITY_DESKTOP_HOME": self.desktop_home,
            "ANTIGRAVITY_HOME": self.cli_home,
            "ANTIGRAVITY_CONFIG_DIR": self.cfg_dir,
            "FEISHU_DESKTOP_LS_ADDRESS": "127.0.0.1:43210",
            "FEISHU_DESKTOP_CSRF_TOKEN": "csrf-xyz",
        }), patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = desktop_bridge.handoff_to_desktop("oc_test_1", session_data, extra_instruction="继续验证单测")

            self.assertTrue(res["ok"])
            self.assertEqual(res["transport"], "conversation_service")
            self.assertEqual(res["desktop_conv_id"], "22222222-2222-2222-2222-222222222222")
            self.assertEqual(res["project_id"], "proj-mac-1")
            self.assertTrue(os.path.isfile(os.path.join(self.proj_dir, ".agents", "feishu_handoff.md")))
            self.assertEqual(captured_reqs[0][1]["projectId"], "proj-mac-1")
            self.assertIn("继续验证单测", captured_reqs[0][1]["prompt"][0]["text"])

            # Simulate user continuing work in Antigravity Desktop GUI -> writes desktop transcript.jsonl
            tp = desktop_bridge.get_desktop_transcript_path("22222222-2222-2222-2222-222222222222")
            os.makedirs(os.path.dirname(tp), exist_ok=True)
            future_ts = session_data["desktop_handoff"]["last_pulled_ts"] + 5.0
            with open(tp, "w", encoding="utf-8") as tf:
                tf.write(json.dumps({"type": "USER_INPUT", "content": "帮我跑完单测", "timestamp": future_ts}) + "\n")
                tf.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "单测全部通过，18/18 OK。", "timestamp": future_ts + 1}) + "\n")

            # Pull back into Feishu session
            pull_res = desktop_bridge.pull_from_desktop("oc_test_1", session_data, only_if_newer=True)
            self.assertTrue(pull_res["ok"])
            self.assertTrue(pull_res["has_updates"])
            self.assertEqual(pull_res["turns_count"], 2)
            self.assertIn("单测全部通过", session_data["_relay_handoff_context"])

            # Subsequent only_if_newer pull with no new desktop turns is a no-op
            pull_noop = desktop_bridge.pull_from_desktop("oc_test_1", session_data, only_if_newer=True)
            self.assertFalse(pull_noop["has_updates"])

    def test_slash_commands_desktop_and_pull_and_send_text(self) -> None:
        import commands
        import send_to_feishu

        sent_replies = []
        sent_cards = []
        session_data = {"project": self.proj_dir}

        async def _run():
            with patch("commands.is_admin", return_value=True), \
                 patch("commands.send_reply_sdk", side_effect=lambda mid, txt: sent_replies.append(txt)), \
                 patch("commands.send_interactive_card_sdk", side_effect=lambda mid, card: sent_cards.append(card)), \
                 patch("commands.save_session_async", return_value=None), \
                 patch.dict(os.environ, {
                     "FEISHU_BOT_FLAVOR": "desktop",
                     "ANTIGRAVITY_DESKTOP_HOME": self.desktop_home,
                     "ANTIGRAVITY_CONFIG_DIR": self.cfg_dir,
                 }, clear=False):
                handled0, _ = await commands.handle_slash_command(
                    "/desktop", "msg_0", "oc_chat_1", session_data, {}, {}, None
                )
                self.assertTrue(handled0)
                self.assertEqual(len(sent_cards), 1)
                self.assertIn("Antigravity 桌面端会话总控面板", json.dumps(sent_cards[-1], ensure_ascii=False))

                handled1, _ = await commands.handle_slash_command(
                    "/desktop handoff", "msg_1", "oc_chat_1", session_data, {}, {}, None
                )
                self.assertTrue(handled1)
                self.assertIn("feishu_handoff.md", sent_replies[-1])

                handled2, _ = await commands.handle_slash_command(
                    "/desktop auto on", "msg_2", "oc_chat_1", session_data, {}, {}, None
                )
                self.assertTrue(handled2)
                self.assertTrue(session_data["desktop_auto_pull"])

                handled3, _ = await commands.handle_slash_command(
                    "/desktop status", "msg_3", "oc_chat_1", session_data, {}, {}, None
                )
                self.assertTrue(handled3)
                self.assertIn("开启", sent_replies[-1])

        asyncio.run(_run())

        # Test send_to_feishu.send_message card delivery
        with patch("send_to_feishu.send_card_to_chat_sdk", return_value=True) as mock_card:
            ok, _ = send_to_feishu.send_message("桌面端已修复完成", chat_id="oc_chat_1", title="桌面端同步")
        self.assertTrue(ok)
        mock_card.assert_called_once()

    def test_install_macos_sidecar_config_writer(self) -> None:
        from tools import install_macos_desktop

        cfg_path = install_macos_desktop.ensure_sidecar_config(
            self.cfg_dir, BASE_DIR, project_id="proj-abc", enable=True
        )
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        sc = cfg["sidecars"]["feishu-bridge/feishu-bot-desktop"]
        self.assertTrue(sc["enabled"])
        self.assertEqual(sc["projectId"], "proj-abc")
        self.assertEqual(sc["env"]["FEISHU_BOT_DIR"], BASE_DIR)
        self.assertEqual(sc["env"]["FEISHU_BOT_FLAVOR"], "desktop")

    def test_install_sh_detects_cli_desktop_and_both_modes(self) -> None:
        import subprocess

        install_sh = os.path.join(BASE_DIR, "install.sh")
        # Test 1: syntax check
        chk = subprocess.run(["bash", "-n", install_sh], capture_output=True, text=True, timeout=5)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        # Test 2: CLI + Desktop both present -> detects `both`
        fake_home = os.path.join(self.tmp.name, "fake_home")
        os.makedirs(os.path.join(fake_home, ".local", "bin"), exist_ok=True)
        os.makedirs(os.path.join(fake_home, ".gemini", "antigravity"), exist_ok=True)
        fake_agy = os.path.join(fake_home, ".local", "bin", "agy")
        with open(fake_agy, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho '1.5.21'\n")
        os.chmod(fake_agy, 0o755)

        env_both = os.environ.copy()
        env_both["HOME"] = fake_home
        env_both["PATH"] = f"{os.path.join(fake_home, '.local', 'bin')}:/usr/bin:/bin"
        env_both.pop("ANTIGRAVITY_HOME", None)
        env_both.pop("ANTIGRAVITY_DESKTOP_HOME", None)

        res_both = subprocess.run(["bash", install_sh, "detect"], capture_output=True, text=True, env=env_both, timeout=5)
        self.assertEqual(res_both.returncode, 0, res_both.stderr)
        self.assertIn("判定模式  : both", res_both.stdout)

        # Test 3: Remove CLI -> detects `desktop` only
        os.remove(fake_agy)
        res_desk = subprocess.run(["bash", install_sh, "detect"], capture_output=True, text=True, env=env_both, timeout=5)
        self.assertEqual(res_desk.returncode, 0, res_desk.stderr)
        self.assertIn("判定模式  : desktop", res_desk.stdout)

        # Test 4: Verify is_python_ge_310 helper skips 3.9 and accepts current >=3.10
        fake_py39 = os.path.join(self.tmp.name, "python3_fake39")
        with open(fake_py39, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(fake_py39, 0o755)
        probe_cmd = (
            f"source <(sed -n '/^is_python_ge_310()/,/^}}/p' {install_sh}); "
            f"is_python_ge_310 '{fake_py39}' && echo BAD || echo SKIP39; "
            f"is_python_ge_310 '{sys.executable}' && echo OK310"
        )
        res_py = subprocess.run(["bash", "-c", probe_cmd], capture_output=True, text=True, timeout=5)
        self.assertEqual(res_py.returncode, 0, res_py.stderr)
        self.assertIn("SKIP39", res_py.stdout)
        self.assertIn("OK310", res_py.stdout)

    def test_feishu_qr_onboarding_flow_and_env_writer(self) -> None:
        from tools import feishu_qr_onboard

        calls = []
        poll_responses = [
            (400, {"error": "authorization_pending", "code": 20094}),
            (400, {"error": "slow_down"}),
            (200, {
                "client_id": "cli_qr_test_1234",
                "client_secret": "sec_qr_test_5678",
                "user_info": {"open_id": "ou_owner_999"},
            }),
        ]

        def fake_post(url: str, params: dict):
            calls.append((url, dict(params)))
            action = params.get("action")
            if action == "init":
                return 200, {"nonce": "n-1", "supported_auth_methods": ["client_secret"]}
            if action == "begin":
                return 200, {
                    "device_code": "dc-1",
                    "user_code": "ABCD-1234",
                    "verification_uri_complete": "https://accounts.feishu.cn/oauth/v1/app/registration?user_code=ABCD-1234",
                    "expires_in": 300,
                    "interval": 2,
                }
            return poll_responses.pop(0)

        printed = []
        slept = []
        creds = feishu_qr_onboard.run_qr_registration(
            domain="feishu",
            timeout_seconds=60,
            post_fn=fake_post,
            sleep_fn=lambda s: slept.append(s),
            qr_printer=lambda url, code, dom: printed.append((url, code, dom)),
        )
        self.assertEqual(creds["app_id"], "cli_qr_test_1234")
        self.assertEqual(creds["app_secret"], "sec_qr_test_5678")
        self.assertEqual(creds["open_id"], "ou_owner_999")
        self.assertEqual(len(printed), 1)
        # slow_down increases polling interval from 2 to 7
        self.assertEqual(slept, [2, 2, 7])

        # Verify QR rendering produces non-empty block matrix when qrcode is available
        qr_text = feishu_qr_onboard.render_qr_terminal("https://accounts.feishu.cn/test")
        self.assertTrue(len(qr_text) > 0)

        # Verify built-in zero-dependency pure-Python QR encoder matches ISO/IEC 18004 bit-for-bit
        import qrcode
        for sample_url in (
            "https://accounts.feishu.cn/oauth/v1/app/registration?user_code=4TL5-Y7DG",
            "https://accounts.feishu.cn/oauth/v1/app/registration?device=abc&x=" + "a" * 90,
        ):
            pure_m = feishu_qr_onboard._encode_qr_matrix_pure(sample_url)
            matched = False
            for mask_id in range(8):
                ref_qr = qrcode.QRCode(
                    error_correction=qrcode.constants.ERROR_CORRECT_L,
                    border=0,
                    mask_pattern=mask_id,
                )
                ref_qr.add_data(sample_url)
                ref_qr.make(fit=True)
                if pure_m == ref_qr.get_matrix():
                    matched = True
                    break
            self.assertTrue(matched, f"Pure-Python QR matrix mismatch for len={len(sample_url)}")

        # Verify atomic env file writer preserves unrelated keys and updates credentials
        env_path = os.path.join(self.tmp.name, ".env.desktop")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("WORKSPACE_ROOT=/tmp\nFEISHU_APP_ID=old\n")
        feishu_qr_onboard.write_env_credentials(env_path, "cli_qr_test_1234", "sec_qr_test_5678", flavor="desktop")
        with open(env_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn("WORKSPACE_ROOT=/tmp", content)
        self.assertIn("FEISHU_APP_ID=cli_qr_test_1234", content)
        self.assertIn("FEISHU_APP_SECRET=sec_qr_test_5678", content)
        self.assertIn("FEISHU_BOT_FLAVOR=desktop", content)

    def test_p0_fixes_send_cli_bridge_edge_cases_mcp_and_concurrency(self) -> None:
        import importlib.util
        import urllib.error
        from unittest.mock import AsyncMock, MagicMock
        import acp_client
        import database
        import executor
        import math_decision_model as mdm
        import send_to_feishu
        from tools import feishu_qr_onboard, install_macos_desktop
        from utils import desktop_bridge, quota

        # 1. send_to_feishu CLI `--text` without positional `target` + DB connection close
        fake_conn = MagicMock()
        fake_conn.execute.return_value.fetchone.return_value = ("oc_default_1",)
        with patch("send_to_feishu.get_db", return_value=fake_conn):
            self.assertEqual(send_to_feishu.resolve_default_chat_id(), "oc_default_1")
        fake_conn.close.assert_called_once()

        with patch.object(sys, "argv", ["send_to_feishu.py", "--text", "桌面端已完结", "--title", "同步"]), \
             patch("send_to_feishu.send_message", return_value=(True, "ok")) as mock_send_msg:
            with self.assertRaises(SystemExit) as cm:
                send_to_feishu.main()
            self.assertEqual(cm.exception.code, 0)
        mock_send_msg.assert_called_once_with("桌面端已完结", None, title="同步")

        # 2. desktop_bridge: URI unquote (%20), no cross-project fallback_pid leak, runtime LS creds
        spaced_dir = os.path.join(self.tmp.name, "My Project")
        other_dir = os.path.join(self.tmp.name, "Other Project")
        os.makedirs(spaced_dir, exist_ok=True)
        os.makedirs(other_dir, exist_ok=True)
        with open(os.path.join(self.desktop_home, "projects.json"), "w", encoding="utf-8") as f:
            json.dump({"projects": [{"id": "pid-spaced", "uri": f"file://{spaced_dir.replace(' ', '%20')}"}]}, f)
        with open(os.path.join(self.cfg_dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"sidecars": {"feishu-bridge/feishu-bot-desktop": {"projectId": "pid-wrong-fallback"}}}, f)
        with patch.dict(os.environ, {
            "ANTIGRAVITY_DESKTOP_HOME": self.desktop_home,
            "ANTIGRAVITY_CONFIG_DIR": self.cfg_dir,
        }, clear=True):
            self.assertEqual(desktop_bridge.resolve_desktop_project_id(spaced_dir), "pid-spaced")
            self.assertEqual(desktop_bridge.resolve_desktop_project_id(other_dir), "")

            exec_rt_dir = os.path.join(self.tmp.name, "exec_data")
            with patch.dict(os.environ, {"ANTIGRAVITY_EXECUTABLE_DATA_DIR": exec_rt_dir}, clear=False):
                rt_file = desktop_bridge.persist_desktop_ls_runtime("127.0.0.1:54321", "csrf-rt", "pid-rt")
                self.assertTrue(rt_file and os.path.isfile(rt_file))
                addr, csrf = desktop_bridge.resolve_desktop_ls_credentials()
                self.assertEqual((addr, csrf), ("127.0.0.1:54321", "csrf-rt"))

        # 3. desktop_bridge: ms timestamp normalization, offset incremental pull, HTTPS fallback, project switch clear
        conv_ms = "33333333-3333-3333-3333-333333333333"
        tp_ms = os.path.join(self.desktop_home, "brain", conv_ms, ".system_generated", "logs", "transcript.jsonl")
        os.makedirs(os.path.dirname(tp_ms), exist_ok=True)
        ms_now = int((1730000000.0) * 1000)
        with open(tp_ms, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "FINAL_RESPONSE", "content": "第1轮结果", "timestamp": ms_now}) + "\n")

        seen_schemes = []

        class _FakeResp:
            def __init__(self, obj: dict):
                self._raw = json.dumps(obj).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._raw

        def fake_https_fallback(req, timeout=8.0, context=None):
            seen_schemes.append("https" if req.full_url.startswith("https://") else "http")
            if req.full_url.startswith("http://"):
                raise urllib.error.URLError("http refused, use https")
            return _FakeResp({"state": {"summary": "第一版摘要", "runState": "RUN_STATE_IDLE"}})

        sdata = {"desktop_handoff": {"desktop_conv_id": conv_ms, "project_dir": spaced_dir, "last_pulled_ts": 100.0}}
        with patch.dict(os.environ, {
            "ANTIGRAVITY_DESKTOP_HOME": self.desktop_home,
            "FEISHU_DESKTOP_LS_ADDRESS": "127.0.0.1:44444",
            "FEISHU_DESKTOP_CSRF_TOKEN": "tok-https",
        }), patch("urllib.request.urlopen", side_effect=fake_https_fallback):
            r1 = desktop_bridge.pull_from_desktop("oc_ms", sdata, only_if_newer=True)
            self.assertTrue(r1["has_updates"])
            self.assertIn("https", seen_schemes)
            self.assertLess(sdata["desktop_handoff"]["last_pulled_ts"], 1e11)

            # Append line with older/missing ts -> still caught via byte-offset cursor!
            with open(tp_ms, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "FINAL_RESPONSE", "content": "第2轮增量补充"}) + "\n")
            r2 = desktop_bridge.pull_from_desktop("oc_ms", sdata, only_if_newer=True)
            self.assertTrue(r2["has_updates"])
            self.assertIn("第2轮增量补充", r2["summary_preview"])

        # Project switch without LS clears stale desktop_conv_id
        with patch.dict(os.environ, {
            "ANTIGRAVITY_DESKTOP_HOME": self.desktop_home,
            "ANTIGRAVITY_CONFIG_DIR": self.cfg_dir,
        }, clear=True):
            sdata["project"] = other_dir
            res_sw = desktop_bridge.handoff_to_desktop("oc_ms", sdata)
            self.assertEqual(res_sw["desktop_conv_id"], "")

        # 4. macOS `ps` COMM with spaces & DD-HH:MM:SS CPU time parsing
        mac_ps_spaces = (
            "  PID  PPID STAT COMM                              TIME ARGS\n"
            "  500     1 S    /Applications/Antigravity.app/Contents/Frameworks/Antigravity Helper 00:02.00 /Applications/Antigravity Helper\n"
            "  501   500 R    python3                            1-02:03:04 python3 worker.py\n"
        )
        with patch("os.path.isdir", return_value=False), \
             patch.object(sys, "platform", "darwin"), \
             patch("subprocess.check_output", return_value=mac_ps_spaces):
            st = executor._get_process_tree_status(500)
        self.assertIn("python3", st["worker_names"])
        self.assertGreater(st["total_cputime"], 86400)
        self.assertEqual(mdm._parse_bsd_ps_cputime_ticks("1-00:00:01"), 8640100)

        # 5. QR onboarding retries transient URLError during poll
        poll_seq = [urllib.error.URLError("temp glitch"), (200, {"client_id": "cid_retry", "client_secret": "csec_retry"})]

        def fake_poll_net(url, params):
            act = params.get("action")
            if act == "init":
                return 200, {"nonce": "n1"}
            if act == "begin":
                return 200, {"device_code": "dc1", "verification_uri_complete": "https://accounts.feishu.cn/x", "interval": 2}
            nxt = poll_seq.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

        qr_creds = feishu_qr_onboard.run_qr_registration(
            timeout_seconds=30,
            post_fn=fake_poll_net,
            sleep_fn=lambda _: None,
            qr_printer=lambda *_: None,
        )
        self.assertEqual(qr_creds["app_id"], "cid_retry")

        # 6. install_macos_desktop fallback plugin copy & MCP server tool dispatch
        plugin_src = os.path.join(BASE_DIR, "desktop_plugin", "feishu-bridge")
        copied_plug = install_macos_desktop.sync_plugin_dir_fallback(plugin_src, self.cfg_dir, enable=True)
        self.assertTrue(os.path.isfile(os.path.join(copied_plug, "mcp_config.json")))
        self.assertTrue(os.path.isfile(os.path.join(copied_plug, "mcp", "feishu_mcp_server.py")))
        install_macos_desktop.sync_plugin_dir_fallback(plugin_src, self.cfg_dir, enable=False)
        self.assertFalse(os.path.exists(copied_plug))

        mcp_path = os.path.join(plugin_src, "mcp", "feishu_mcp_server.py")
        spec = importlib.util.spec_from_file_location("feishu_mcp_server", mcp_path)
        mcp_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mcp_mod)
        tl = mcp_mod.handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual([t["name"] for t in tl["result"]["tools"]], ["feishu_reply", "feishu_send_file"])
        with patch.object(mcp_mod, "_run_send_cli", return_value={"ok": True, "text": "sent"}) as mock_cli:
            tc = mcp_mod.handle_rpc_request({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "feishu_reply", "arguments": {"text": "MCP汇报", "title": "桌面端"}},
            })
            self.assertFalse(tc["result"]["isError"])
            mock_cli.assert_called_once_with(["--text", "MCP汇报", "--title", "桌面端"])

        # 7. database deep-merge + ephemeral base_model preservation & acp CancelledError cleanup
        san = database._sanitize_ephemeral_session_copy({
            "model": "gemini-3.8-pro-high",
            "base_model": "gemini-3.8-flash-low",
            "_ephemeral_adaptive_active": True,
            "_ephemeral_base_model": "gemini-3.8-flash-low",
            "_ephemeral_base_effort": "low",
            "_ephemeral_had_base_model": True,
        })
        self.assertEqual(san["model"], "gemini-3.8-flash-low")
        self.assertNotIn("_ephemeral_adaptive_active", san)
        merged_nested = database._three_way_merge_value(
            {"desktop_conv_id": "d1", "other": 1},
            {"desktop_conv_id": "old", "other": 1},
            {"desktop_conv_id": "old", "other": 1, "last_pulled_ts": 99.0},
        )
        self.assertEqual(merged_nested, {"desktop_conv_id": "d1", "other": 1, "last_pulled_ts": 99.0})

        async def _test_acp_cancel():
            sess = acp_client.AcpPersistentSession("oc_cancel", "gemini-3.8-flash-low", project_dir=self.proj_dir)
            fake_proc = MagicMock()
            fake_proc.returncode = None
            fake_proc.pid = 99999
            fake_proc.stdout = MagicMock()
            fake_proc.stderr = MagicMock()
            with patch("acp_client.ANTIGRAVITY_BIN", "/bin/true"), \
                 patch("asyncio.create_subprocess_exec", AsyncMock(return_value=fake_proc)), \
                 patch.object(sess, "_drain_stderr", AsyncMock()), \
                 patch.object(sess, "_read_stdout_loop", AsyncMock()), \
                 patch.object(sess, "_initialize_and_open_session", AsyncMock(side_effect=asyncio.CancelledError())), \
                 patch.object(sess, "_terminate_process_only", AsyncMock()) as mock_term:
                with self.assertRaises(asyncio.CancelledError):
                    await sess._start_process()
                mock_term.assert_awaited_once()

        asyncio.run(_test_acp_cancel())

        # 8. quota._discover_lsof recognizes truncated macOS language_server name
        with patch("subprocess.check_output", return_value="language_ 123 user 12u IPv4 0x1234 0t0 TCP 127.0.0.1:49152 (LISTEN)\n"):
            self.assertIn(49152, quota._discover_lsof())


if __name__ == "__main__":
    unittest.main()
