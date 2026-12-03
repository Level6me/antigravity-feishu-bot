"""Regression tests for Antigravity Desktop command adaptations (ensuring zero CLI regression)."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)


class _FakeHTTPResp:
    def __init__(self, obj: dict):
        self._raw = json.dumps(obj).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._raw


class TestDesktopCommandsAdaptation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cli_home = os.path.join(self.tmp.name, "antigravity-cli")
        self.desktop_home = os.path.join(self.tmp.name, "antigravity")
        self.cfg_dir = os.path.join(self.tmp.name, "config")
        self.proj_dir = os.path.join(self.tmp.name, "workspace")
        for d in (self.cli_home, self.desktop_home, self.cfg_dir, self.proj_dir):
            os.makedirs(d, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _desktop_env(self, extra: dict | None = None) -> dict:
        env = {
            "FEISHU_BOT_FLAVOR": "desktop",
            "ANTIGRAVITY_DESKTOP_HOME": self.desktop_home,
            "ANTIGRAVITY_CONFIG_DIR": self.cfg_dir,
        }
        if extra:
            env.update(extra)
        return env

    def test_quota_desktop_multi_port_connect_headers_and_get_user_status(self) -> None:
        from cards import stats_cards
        from utils import quota

        quota._PORT_CACHE = None
        quota._QUOTA_RESULT_CACHE = {"ts": 0.0, "data": None}
        quota._LSP_FAST_HINT = {"port": None, "scheme": "https", "csrf": None, "ts": 0.0}
        quota._LSP_ACCOUNT_EMAIL_CACHE = {"email": "", "ts": 0.0}
        stats_cards._ACCOUNT_EMAIL_CACHE = {"email": "", "mtime": -1.0, "ts": 0.0}

        captured_headers = []

        def fake_urlopen(req, context=None, timeout=3):
            url = req.full_url
            captured_headers.append((url, dict(req.header_items())))
            if ":41000/" in url:
                raise urllib.error.URLError("Connection refused")
            if ":42000/" in url and url.endswith("/RetrieveUserQuotaSummary"):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if ":42000/" in url and url.endswith("/GetUserStatus"):
                return _FakeHTTPResp({
                    "userStatus": {
                        "email": "desktop-user@example.com",
                        "cascadeModelConfigData": {
                            "clientModelConfigs": [
                                {
                                    "label": "Gemini 3.8 Pro (High)",
                                    "quotaInfo": {"remainingFraction": 0.85, "resetTime": "2026-12-03T12:00:00Z"},
                                },
                                {
                                    "label": "Claude Sonnet 5.5",
                                    "quotaInfo": {"remainingFraction": 0.60, "resetTime": "2026-12-03T12:00:00Z"},
                                },
                            ]
                        },
                    }
                })
            raise urllib.error.URLError("Unexpected URL")

        fake_ps = "language_server /Applications/Antigravity.app/language_server_macos_arm --csrf_token tok-desk-777 --port 42000\n"
        with patch.dict(os.environ, self._desktop_env(), clear=True), \
             patch("os.path.isdir", side_effect=lambda p: False if p == "/proc" else os.path.exists(p)), \
             patch("utils.quota._discover_lsof", return_value={41000, 42000}), \
             patch("subprocess.check_output", return_value=fake_ps), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen):
            data = quota.fetch_quota(force_refresh=True)
            self.assertIsNotNone(data)
            groups = data["response"]["groups"]
            names = {g["displayName"] for g in groups}
            self.assertIn("Gemini", names)
            self.assertIn("Claude / 3P", names)

            ok_headers = [h for u, h in captured_headers if ":42000/" in u and u.endswith("/GetUserStatus")]
            self.assertTrue(ok_headers)
            low_hdrs = {k.lower(): v for k, v in ok_headers[0].items()}
            self.assertEqual(low_hdrs.get("connect-protocol-version"), "1")
            self.assertEqual(low_hdrs.get("x-antigravity-csrf-token"), "tok-desk-777")
            self.assertEqual(low_hdrs.get("x-codeium-csrf-token"), "tok-desk-777")

            self.assertEqual(stats_cards.get_antigravity_account(), "desktop-user@example.com")
            card = stats_cards.build_quota_card(data)
            card_str = json.dumps(card, ensure_ascii=False)
            self.assertIn("desktop-user@example.com", card_str)
            self.assertIn("实时配额", card_str)
            self.assertNotIn("Antigravity 桌面端 LS", card_str)

    def test_quota_unwrapped_groups_and_desktop_log_check_and_cli_isolation(self) -> None:
        import config
        from utils import quota

        norm = quota._normalize_quota_response({
            "groups": [{"displayName": "Gemini", "buckets": [{"displayName": "Flash", "remainingFraction": 0.9}]}]
        })
        self.assertEqual(norm["response"]["groups"][0]["displayName"], "Gemini")

        d_log_dir = os.path.join(self.desktop_home, "log")
        os.makedirs(d_log_dir, exist_ok=True)
        with open(os.path.join(d_log_dir, "desktop.log"), "w", encoding="utf-8") as f:
            f.write("ERROR Individual quota reached. Resets in 2h10m.\n")

        with patch.dict(os.environ, self._desktop_env(), clear=True):
            line = quota.check_latest_agy_log_for_quota_error()
            self.assertIsNotNone(line)
            self.assertIn("Resets in 2h10m", line)

        with patch.dict(os.environ, {"FEISHU_BOT_FLAVOR": "cli"}, clear=True), \
             patch.object(config.settings, "antigravity_home", self.cli_home):
            self.assertFalse(config.is_desktop_flavor())
            self.assertEqual(config.get_antigravity_homes_ordered(), [self.cli_home])
            self.assertEqual(
                config.get_oauth_token_path(),
                os.path.join(self.cli_home, "antigravity-oauth-token"),
            )

    def test_mcp_pure_desktop_crud_and_merge(self) -> None:
        from utils import mcp_manager

        mcp_manager.invalidate_mcp_cache()

        async def _run():
            with patch.dict(os.environ, self._desktop_env(), clear=True), \
                 patch.object(mcp_manager, "_get_agy_bin", return_value=None):
                ok, msg = await mcp_manager.add_mcp_server("desk-fetch", "npx", args=["-y", "@modelcontextprotocol/server-fetch"])
                self.assertTrue(ok, msg)

                servers, err = await mcp_manager.list_mcp_servers(force_refresh=True)
                self.assertIsNone(err)
                self.assertEqual([s["name"] for s in servers], ["desk-fetch"])
                self.assertTrue(servers[0]["enabled"])

                ok_dis, _ = await mcp_manager.run_raw_mcp_cli(["disable", "desk-fetch"])
                self.assertTrue(ok_dis)
                servers2, _ = await mcp_manager.list_mcp_servers(force_refresh=True)
                self.assertFalse(servers2[0]["enabled"])

                ok_rm, _ = await mcp_manager.remove_mcp_server("desk-fetch")
                self.assertTrue(ok_rm)
                servers3, _ = await mcp_manager.list_mcp_servers(force_refresh=True)
                self.assertEqual(servers3, [])

        asyncio.run(_run())

    def test_skills_and_agyplugin_desktop_discovery_and_pure_desktop_ops(self) -> None:
        from utils import agy_plugin_manager, skill_manager

        skill_manager.invalidate_skill_cache()
        agy_plugin_manager.invalidate_agy_plugin_cache()

        d_skill = os.path.join(self.desktop_home, "skills", "desktop-only-skill")
        os.makedirs(d_skill, exist_ok=True)
        with open(os.path.join(d_skill, "SKILL.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: desktop-only-skill\ndescription: Desktop skill\n---\n# Body\n")

        src_plug = os.path.join(self.tmp.name, "my-desk-plugin")
        os.makedirs(src_plug, exist_ok=True)
        with open(os.path.join(src_plug, "plugin.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "my-desk-plugin", "version": "1.0.0", "description": "Demo"}, f)

        d_plug = os.path.join(self.desktop_home, "plugins", "preinstalled-desk")
        os.makedirs(d_plug, exist_ok=True)
        with open(os.path.join(d_plug, "plugin.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "preinstalled-desk", "version": "0.2.0"}, f)

        async def _run():
            with patch.dict(os.environ, self._desktop_env(), clear=True), \
                 patch.object(agy_plugin_manager, "_get_agy_bin", return_value=None):
                sks = skill_manager.list_skills(workspace_dir=self.proj_dir, force_refresh=True)
                self.assertIn("desktop-only-skill", [s["name"] for s in sks])

                ok_sk, _ = skill_manager.create_custom_skill("shared-new", "Test desc", "Body", scope="global")
                self.assertTrue(ok_sk)
                self.assertTrue(os.path.isfile(os.path.join(self.cfg_dir, "skills", "shared-new", "SKILL.md")))

                plugs, err = await agy_plugin_manager.list_agy_plugins(workspace_dir=self.proj_dir, force_refresh=True)
                self.assertIsNone(err)
                self.assertIn("preinstalled-desk", [p["name"] for p in plugs])

                ok_val, msg_val = await agy_plugin_manager.validate_agy_plugin(src_plug)
                self.assertTrue(ok_val, msg_val)
                self.assertIn("本地结构校验通过", msg_val)

                ok_ins, msg_ins = await agy_plugin_manager.install_agy_plugin(src_plug)
                self.assertTrue(ok_ins, msg_ins)
                self.assertTrue(os.path.isfile(os.path.join(self.cfg_dir, "plugins", "my-desk-plugin", "plugin.json")))

        asyncio.run(_run())

    def test_context_brain_gui_launcher_guard_status_mode_and_help(self) -> None:
        import commands
        import config
        from cards import system as sys_cards
        from utils import get_context_usage_stats

        self.assertTrue(config.is_gui_launcher_binary("/Applications/Antigravity.app/Contents/Resources/app/bin/antigravity"))
        self.assertFalse(config.is_gui_launcher_binary("/Applications/Antigravity.app/Contents/Resources/app/bin/agy"))
        self.assertFalse(config.is_gui_launcher_binary("/opt/homebrew/bin/agy"))

        d_conv = "99999999-9999-9999-9999-999999999999"
        d_tp = os.path.join(self.desktop_home, "brain", d_conv, ".system_generated", "logs", "transcript.jsonl")
        os.makedirs(os.path.dirname(d_tp), exist_ok=True)
        with open(d_tp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "请检查桌面端状态"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "一切正常，所有服务在线。"}) + "\n")

        with patch.dict(os.environ, self._desktop_env(), clear=True):
            st = get_context_usage_stats({"conversation": d_conv, "model": "gemini-3.8-flash-low"})
            self.assertGreater(st["total_tokens"], 0)
            self.assertEqual(st["steps_count"], 2)

            with open(os.path.join(self.desktop_home, "global_memory.json"), "w", encoding="utf-8") as f:
                json.dump(["桌面端记忆A", "共享记忆"], f)
            with open(os.path.join(self.cli_home, "global_memory.json"), "w", encoding="utf-8") as f:
                json.dump(["共享记忆", "CLI记忆B"], f)

            sent_cards = []
            sent_texts = []

            async def _run_cmds():
                with patch.object(config.settings, "antigravity_home", self.cli_home), \
                     patch("commands.is_admin", return_value=True), \
                     patch("commands.send_interactive_card_sdk", side_effect=lambda mid, c: sent_cards.append(c)), \
                     patch("commands.send_reply_sdk", side_effect=lambda mid, t: sent_texts.append(t)):
                    h_brain, _ = await commands.handle_slash_command("/brain", "m1", "oc_1", {}, {}, {}, None)
                    self.assertTrue(h_brain)
                    brain_str = json.dumps(sent_cards[-1], ensure_ascii=False)
                    self.assertIn("桌面端记忆A", brain_str)
                    self.assertIn("CLI记忆B", brain_str)

                    h_mode, _ = await commands.handle_slash_command("/mode", "m2", "oc_1", {}, {}, {}, None)
                    self.assertTrue(h_mode)
                    self.assertIn("当前执行模式", sent_texts[-1])
                    self.assertNotIn("不影响 Antigravity 桌面端 GUI", sent_texts[-1])

                    h_desk, _ = await commands.handle_slash_command("/desktop status", "m3", "oc_1", {}, {}, {}, None)
                    self.assertTrue(h_desk)
                    self.assertIn("Desktop LS 状态", sent_texts[-1])

            asyncio.run(_run_cmds())

            status_card = sys_cards.build_status_card(
                1.2, 64.0, "5分钟", "online", 0, "", "v3.4",
                bot_stats={
                    "total_requests": 3,
                    "success_requests": 3,
                    "failed_requests": 0,
                    "bot_flavor": "desktop",
                    "desktop_ls": {"online": True, "ls_address": "127.0.0.1:45678", "sidecar_active": True},
                },
            )
            st_str = json.dumps(status_card, ensure_ascii=False)
            self.assertIn("桌面端连接", st_str)
            self.assertNotIn("独立 PM2 桌面模式", st_str)
            self.assertIn("🟢 在线", st_str)

            help_card = sys_cards.build_help_card(is_admin_user=True)
            help_str = json.dumps(help_card, ensure_ascii=False)
            self.assertIn("/job", help_str)
            self.assertNotIn("已适配桌面端", help_str)
            self.assertIn("/screen", help_str)

    def test_executor_hydrates_truncated_compact_transcript_from_full(self) -> None:
        import executor

        log_dir = os.path.join(self.cli_home, "brain", "conv-trunc-1", ".system_generated", "logs")
        os.makedirs(log_dir, exist_ok=True)
        compact_p = os.path.join(log_dir, "transcript.jsonl")
        full_p = os.path.join(log_dir, "transcript_full.jsonl")

        full_body = (
            "### 一、更新验证\n已完成 macOS 桌面端更新（提交 55fd398）。\n\n"
            + ("### 二、详细功能清单\n- P0/P1/P2 桌面端增强详情说明。\n" * 60)
            + "\n### 三、结语\n全部验证完成。"
        )
        compact_body = (
            "### 一、更新验证\n已完成 macOS 桌面端更新（提交 55fd398）。"
            "<truncated 4309 bytes>"
            "\n### 三、结语\n全部验证完成。"
        )

        with open(compact_p, "w", encoding="utf-8") as cf:
            cf.write(json.dumps({"type": "USER_INPUT", "content": "执行并列出功能"}) + "\n")
            cf.write(json.dumps({"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": compact_body}) + "\n")
        with open(full_p, "w", encoding="utf-8") as ff:
            ff.write(json.dumps({"type": "USER_INPUT", "content": "执行并列出功能"}) + "\n")
            ff.write(json.dumps({"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "content": full_body}) + "\n")

        recovered = executor.extract_final_response_from_transcript(compact_p, initial_size=0)
        self.assertIsNotNone(recovered)
        self.assertNotIn("<truncated", recovered)
        self.assertIn("详细功能清单", recovered)
        self.assertEqual(len(recovered), len(full_body))

    def test_p1_desktop_conversations_search_tree_schedules_and_completion_push(self) -> None:
        import commands
        from utils import desktop_bridge

        cid1 = "aaaaaaaa-1111-2222-3333-444444444444"
        cid2 = "bbbbbbbb-1111-2222-3333-555555555555"
        tp1 = os.path.join(self.desktop_home, "brain", cid1, ".system_generated", "logs", "transcript.jsonl")
        os.makedirs(os.path.dirname(tp1), exist_ok=True)
        with open(tp1, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "排查 OpenWrt QEMU 网卡桥接"}) + "\n")
            f.write(json.dumps({"type": "PLANNER_RESPONSE", "content": "已修复 QEMU socat 转发配置。"}) + "\n")

        with open(os.path.join(self.desktop_home, "schedules.json"), "w", encoding="utf-8") as f:
            json.dump({"schedules": [{"id": "s1", "name": "每日巡检", "cron": "0 9 * * *", "prompt": "检查磁盘"}]}, f)

        def fake_cs(method, payload, timeout=8.0):
            if method == "ListConversations":
                return {
                    "conversations": [
                        {"id": cid1, "annotations": {"title": "OpenWrt 排查"}, "metadata": {}, "state": {"runState": "RUN_STATE_RUNNING"}},
                        {"id": cid2, "annotations": {"title": "子Agent分析"}, "metadata": {"parentConversationId": cid1}, "state": {"runState": "RUN_STATE_IDLE"}},
                    ]
                }
            if method == "GetConversation":
                return {"id": cid1, "state": {"runState": "RUN_STATE_IDLE", "summary": "桌面端任务执行完毕"}}
            return None

        with patch.dict(os.environ, self._desktop_env(), clear=True), \
             patch.object(desktop_bridge, "_call_conversation_service", side_effect=fake_cs):
            convs = desktop_bridge.list_desktop_conversations()
            self.assertEqual(len(convs), 2)

            hits = desktop_bridge.search_desktop_conversations("socat")
            self.assertTrue(hits)
            self.assertEqual(hits[0]["conv_id"], cid1)

            tree = desktop_bridge.get_desktop_agent_tree()
            self.assertEqual(tree["running_count"], 1)
            self.assertEqual(len(tree["children_map"][cid1]), 1)

            scheds = desktop_bridge.list_desktop_native_schedules()
            self.assertEqual(len(scheds), 1)
            self.assertEqual(scheds[0]["name"], "每日巡检")

            # Bind + completion auto-push detection
            sdata: dict = {"desktop_notify": True}
            b_res = desktop_bridge.bind_desktop_conversation(sdata, "aaaaaaaa")
            self.assertTrue(b_res["ok"])
            self.assertEqual(b_res["desktop_conv_id"], cid1)
            sdata["desktop_handoff"]["last_run_state"] = "RUN_STATE_RUNNING"
            upd = desktop_bridge.poll_desktop_completion_update("oc_push", sdata)
            self.assertIsNotNone(upd)
            self.assertIn("桌面端任务执行完毕", upd["summary_preview"])

            # Slash command checks: /desktop list (interactive card) + search|tree|cron|notify on
            replies = []
            cards_sent = []

            async def _run_slash():
                with patch("commands.is_admin", return_value=True), \
                     patch("commands.send_reply_sdk", side_effect=lambda mid, txt: replies.append(txt)), \
                     patch("commands.send_interactive_card_sdk", side_effect=lambda mid, c: cards_sent.append(c)), \
                     patch("commands.save_session_async", return_value=None):
                    for cmd in ("/desktop list", "/desktop search socat", "/desktop tree", "/desktop cron", "/desktop notify on"):
                        handled, _ = await commands.handle_slash_command(cmd, "m", "oc_1", sdata, {}, {}, None)
                        self.assertTrue(handled)

            asyncio.run(_run_slash())
            self.assertEqual(len(cards_sent), 1)
            list_card_str = json.dumps(cards_sent[0], ensure_ascii=False)
            self.assertTrue(cards_sent[0]["config"].get("update_multi"))
            self.assertIn("Antigravity 桌面端", list_card_str)
            self.assertIn("OpenWrt 排查", list_card_str)
            self.assertIn("desktop_bind", list_card_str)
            self.assertIn("desktop_pull", list_card_str)

            joined = "\n".join(replies)
            self.assertIn("socat", joined)
            self.assertIn("Agent 会话树", joined)
            self.assertIn("每日巡检", joined)
            self.assertTrue(sdata.get("desktop_notify"))

            # Card panel tabs & interactive callback actions
            from card_builder import CardBuilder
            from handlers import desktop_actions

            convs_many = [
                {"id": f"conv-{i:04d}-aaaa-bbbb-cccc-dddddddddddd", "title": f"桌面会话 {i}", "run_state": "RUN_STATE_RUNNING" if i == 1 else "RUN_STATE_IDLE"}
                for i in range(1, 8)
            ]
            p1_card = CardBuilder.build_desktop_panel_card(convs_many, page=1, bound_conv_id=convs_many[0]["id"])
            self.assertIn("第 1 / 2 页", json.dumps(p1_card, ensure_ascii=False))
            tree_card = CardBuilder.build_desktop_panel_card(convs_many, active_tab="tree", agent_tree=tree)
            self.assertIn("桌面端 Agent 执行树", json.dumps(tree_card, ensure_ascii=False))
            tools_card = CardBuilder.build_desktop_panel_card(convs_many, active_tab="tools", bound_conv_id=cid1)
            tools_str = json.dumps(tools_card, ensure_ascii=False)
            self.assertIn("desktop_search_submit", tools_str)
            self.assertIn("desktop_send_submit", tools_str)

            async def _run_card_cb():
                patched_cards = []
                store_sess = {"desktop_notify": False, "desktop_auto_pull": False}

                async def _fake_get_sess(_cid):
                    return store_sess

                async def _fake_save_sess(_cid, d):
                    store_sess.update(d)

                with patch.object(desktop_actions, "is_admin", return_value=True), \
                     patch.object(desktop_actions, "get_session_async", side_effect=_fake_get_sess), \
                     patch.object(desktop_actions, "save_session_async", side_effect=_fake_save_sess), \
                     patch.object(desktop_actions, "patch_interactive_card_sdk", side_effect=lambda mid, c: patched_cards.append(c)):
                    c_out = await desktop_actions._render_desktop_card("oc_1", "om_card_1", active_tab="list", do_patch=True)
                    self.assertIn("OpenWrt 排查", json.dumps(c_out, ensure_ascii=False))
                    self.assertEqual(len(patched_cards), 1)
                    self.assertIsNone(desktop_actions.handle_desktop_card_action({"action": "other"}, "oc_1", "om_card_1"))
                    resp_empty = desktop_actions.handle_desktop_card_action(
                        {"action": "desktop_send_submit"}, "oc_1", "om_card_1", form_value={"prompt_text": "   "}
                    )
                    self.assertIsNotNone(resp_empty)

            asyncio.run(_run_card_cb())

    def test_p2_macos_desktop_tools_plugin_and_cli_isolation(self) -> None:
        from unittest.mock import MagicMock
        from plugins.macos_desktop_tools.plugin import MacOSDesktopToolsPlugin, build_mac_health_card

        plug_dir = os.path.join(BASE_DIR, "plugins", "macos_desktop_tools")
        with open(os.path.join(plug_dir, "manifest.json"), "r", encoding="utf-8") as f:
            manifest = json.load(f)

        # 1. CLI flavor isolation: initialize must NOT start monitor thread & commands reply desktop-only notice
        import commands
        from cards import system as sys_cards
        from handlers import desktop_actions

        cli_texts = []
        with patch.dict(os.environ, {"FEISHU_BOT_FLAVOR": "cli"}, clear=True):
            cli_plug = MacOSDesktopToolsPlugin(plug_dir, manifest)
            cli_plug.initialize()
            self.assertIsNone(cli_plug._monitor_thread)
            cli_plug.send_reply_text_async = lambda mid, txt: asyncio.sleep(0, result=cli_texts.append(txt))

            async def _run_cli_blocked():
                with patch("commands.is_admin", return_value=True), \
                     patch("commands.send_reply_sdk", side_effect=lambda mid, txt: cli_texts.append(txt)):
                    for c_cmd in ("/job", "/desktop", "/pull"):
                        h_c, _ = await commands.handle_slash_command(c_cmd, "m", "oc_1", {}, {}, {}, None)
                        self.assertTrue(h_c)
                        self.assertIn("桌面端专属指令", cli_texts[-1])
                for p_cmd in ("/screen", "/clip", "/focus", "/awake", "/macnotify", "/machealth"):
                    self.assertTrue(await cli_plug.on_command(p_cmd, "", "oc_1", "m", {}))
                    self.assertIn("桌面端专属指令", cli_texts[-1])

            asyncio.run(_run_cli_blocked())

            cb_resp = desktop_actions.handle_desktop_card_action({"action": "desktop_refresh"}, "oc_1", "om_1")
            self.assertIsNotNone(cb_resp)
            cli_help_str = json.dumps(sys_cards.build_help_card(is_admin_user=True), ensure_ascii=False)
            self.assertNotIn("/job", cli_help_str)
            self.assertNotIn("/desktop", cli_help_str)
            self.assertNotIn("/screen", cli_help_str)

        # 2. macOS commands with mocked subprocess (desktop flavor)
        mac_plug = MacOSDesktopToolsPlugin(plug_dir, manifest)
        sent_texts = []
        sent_cards = []
        mac_plug.send_reply_text_async = lambda mid, txt: asyncio.sleep(0, result=sent_texts.append(txt))
        mac_plug.send_reply_card_async = lambda mid, card: asyncio.sleep(0, result=sent_cards.append(card))
        mac_plug.send_card = lambda cid, card: sent_cards.append(card)

        fake_ok = MagicMock(returncode=0, stdout="API_KEY=secret123456\nhello mac", stderr="")
        fake_popen = MagicMock()
        fake_popen.poll.return_value = None

        async def _run_mac():
            with patch.dict(os.environ, self._desktop_env(), clear=True), \
                 patch("plugins.macos_desktop_tools.plugin.is_admin", return_value=True), \
                 patch.object(sys, "platform", "darwin"), \
                 patch("subprocess.run", return_value=fake_ok), \
                 patch("subprocess.Popen", return_value=fake_popen), \
                 patch("shutil.which", return_value="/usr/bin/caffeinate"), \
                 patch("os.path.exists", return_value=True):
                self.assertTrue(await mac_plug.on_command("/clip", "get", "oc_1", "m1", {}))
                self.assertIn("API_KEY=***", sent_texts[-1])
                self.assertNotIn("secret123456", sent_texts[-1])

                self.assertTrue(await mac_plug.on_command("/clip", "set hello", "oc_1", "m2", {}))
                self.assertIn("已写入 Mac 剪贴板", sent_texts[-1])

                self.assertTrue(await mac_plug.on_command("/focus", "", "oc_1", "m3", {}))
                self.assertIn("Antigravity", sent_texts[-1])

                self.assertTrue(await mac_plug.on_command("/awake", "30m", "oc_1", "m4", {}))
                self.assertTrue(mac_plug._is_awake_running())
                self.assertTrue(await mac_plug.on_command("/awake", "off", "oc_1", "m5", {}))
                self.assertFalse(mac_plug._is_awake_running())

                self.assertTrue(await mac_plug.on_command("/macnotify", "测试 | 构建完成", "oc_1", "m6", {}))
                self.assertIn("原生通知", sent_texts[-1])

                self.assertTrue(await mac_plug.on_command("/machealth", "", "oc_1", "m7", {}))
                self.assertTrue(sent_cards)

        asyncio.run(_run_mac())

        # 3. Low-disk warning card & 6-hour rate-limit
        high_snap = {
            "disk_path": "/System/Volumes/Data",
            "disk_total_gb": 228.0,
            "disk_used_gb": 221.4,
            "disk_free_gb": 6.6,
            "disk_pct": 97.1,
            "disk_warning": True,
            "disk_warn_pct": 92.0,
            "memory": "70%",
            "load_avg": "1.2 / 1.1 / 1.0",
            "desktop_ls": {"online": True, "ls_address": "127.0.0.1:45678"},
        }
        card_warn = build_mac_health_card(high_snap)
        self.assertEqual(card_warn["header"]["template"], "red")
        self.assertIn("低磁盘空间预警", json.dumps(card_warn, ensure_ascii=False))

        with patch.object(sys, "platform", "darwin"), \
             patch("plugins.macos_desktop_tools.plugin.collect_mac_health_snapshot", return_value=high_snap), \
             patch("utils.auth.get_admin_chat_id", return_value="oc_admin"):
            self.assertTrue(mac_plug._check_and_push_disk_alert(now_ts=10000.0))
            # Second call within 6h must be rate-limited
            self.assertFalse(mac_plug._check_and_push_disk_alert(now_ts=10060.0))
            # Call after 6h triggers again
            self.assertTrue(mac_plug._check_and_push_disk_alert(now_ts=10000.0 + 7 * 3600))

    def test_project_desktop_sync_auto_unlink_and_project_filter(self) -> None:
        from card_builder import CardBuilder
        from utils import desktop_bridge

        ws_root = os.path.join(self.tmp.name, "root_ws")
        proj_a = os.path.join(ws_root, "proj_a")
        noise_dir = os.path.join(ws_root, "Downloads_noise")
        proj_desk = os.path.join(self.tmp.name, "elsewhere", "mac_desk_app")
        proj_feishu_new = os.path.join(ws_root, "feishu_created_app")
        os.makedirs(proj_a, exist_ok=True)
        os.makedirs(noise_dir, exist_ok=True)
        proj_other_dir = os.path.join(self.tmp.name, "custom_nested", "poster")
        os.makedirs(proj_desk, exist_ok=True)
        os.makedirs(proj_feishu_new, exist_ok=True)
        os.makedirs(proj_other_dir, exist_ok=True)

        # Official Antigravity 2.0 schema: both flat folderUri and nested gitFolder.folderUri (real macOS format)
        cfg_projects_dir = os.path.join(self.cfg_dir, "projects")
        os.makedirs(cfg_projects_dir, exist_ok=True)
        with open(os.path.join(cfg_projects_dir, "pid-desk-1.json"), "w", encoding="utf-8") as f:
            json.dump({
                "id": "pid-desk-1",
                "name": "MacDeskApp",
                "projectResources": {
                    "resources": [{"folderUri": f"file://{proj_desk}"}]
                },
            }, f)
        with open(os.path.join(cfg_projects_dir, "pid-desk-2.json"), "w", encoding="utf-8") as f:
            json.dump({
                "id": "pid-desk-2",
                "name": "poster",
                "projectResources": {
                    "resources": [
                        {
                            "gitFolder": {
                                "folderUri": f"file://{proj_other_dir}",
                                "defaultBranch": "main",
                            }
                        }
                    ]
                },
                "permissionGrants": {"v2Migrated": True},
                "isWorkspaceOnly": False,
            }, f)

        # 1. Desktop -> Feishu: `/project` uses desktop project registry directly (including custom nested gitFolder paths)
        with patch.dict(os.environ, self._desktop_env(), clear=True):
            d_projs = desktop_bridge.list_desktop_projects()
            self.assertEqual([p["id"] for p in d_projs], ["pid-desk-1", "pid-desk-2"])
            self.assertEqual(desktop_bridge.resolve_desktop_project_id(proj_desk), "pid-desk-1")
            self.assertEqual(desktop_bridge.resolve_desktop_project_id(proj_other_dir), "pid-desk-2")

            card_desk = CardBuilder.build_dir_browser_card(proj_desk, [], workspace_root=ws_root)
            s_desk = json.dumps(card_desk, ensure_ascii=False)
            self.assertIn("MacDeskApp", s_desk)
            self.assertIn("poster", s_desk)
            self.assertIn(proj_other_dir, s_desk)
            self.assertNotIn("Downloads_noise", s_desk)
            self.assertNotIn("与桌面端双向同步", s_desk)
            self.assertNotIn("跟随桌面端", s_desk)
            self.assertIn("🖥️ 桌面打开", s_desk)
            self.assertIn("open_project_in_desktop", s_desk)
            # Verify top buttons are a single clean 2-column bisect row (without 项目根目录 / 桌面会话)
            top_row = card_desk["body"]["elements"][1]
            self.assertEqual(top_row.get("tag"), "column_set")
            self.assertEqual(top_row.get("flex_mode"), "bisect")
            self.assertEqual(len(top_row["columns"]), 2)
            self.assertNotIn("⚙️ 项目根目录", s_desk)
            self.assertNotIn("💬 桌面会话", s_desk)

            # 1b. Feishu -> Desktop: register_project_in_desktop writes official gitFolder schema & is idempotent
            reg1 = desktop_bridge.register_project_in_desktop(proj_feishu_new, name="FeishuNewApp")
            self.assertTrue(reg1["ok"])
            self.assertTrue(reg1["created"])
            self.assertTrue(os.path.isfile(reg1["file"]))
            with open(reg1["file"], "r", encoding="utf-8") as rf:
                saved_obj = json.load(rf)
            self.assertEqual(saved_obj["id"], reg1["id"])
            self.assertEqual(saved_obj["name"], "FeishuNewApp")
            self.assertEqual(
                saved_obj["projectResources"]["resources"][0]["gitFolder"]["folderUri"],
                f"file://{os.path.abspath(proj_feishu_new)}",
            )

            # Calling again for the same directory is idempotent (no duplicate file)
            reg2 = desktop_bridge.register_project_in_desktop(proj_feishu_new)
            self.assertTrue(reg2["ok"])
            self.assertFalse(reg2["created"])
            self.assertEqual(reg2["id"], reg1["id"])
            self.assertEqual(desktop_bridge.resolve_desktop_project_id(proj_feishu_new), reg1["id"])

        # 2. CLI mode: `/project` keeps workspace_root directory scanning & skips desktop registration
        with patch.dict(os.environ, {"FEISHU_BOT_FLAVOR": "cli", "ANTIGRAVITY_CONFIG_DIR": self.cfg_dir}, clear=True):
            reg_cli = desktop_bridge.register_project_in_desktop(proj_a)
            self.assertTrue(reg_cli.get("skipped"))
            card_cli = CardBuilder.build_dir_browser_card(proj_a, [], workspace_root=ws_root)
            s_cli = json.dumps(card_cli, ensure_ascii=False)
            self.assertIn("Downloads_noise", s_cli)
            self.assertNotIn("MacDeskApp", s_cli)
            self.assertNotIn("open_project_in_desktop", s_cli)

        # 3. Switching project auto-unlinks cross-project desktop_handoff (keeps same-project binding)
        sess = {"project": proj_a, "desktop_handoff": {"desktop_conv_id": "c-1", "project_dir": proj_a}}
        self.assertFalse(desktop_bridge.sync_desktop_handoff_on_project_switch(sess, proj_a))
        self.assertIn("desktop_handoff", sess)
        self.assertTrue(desktop_bridge.sync_desktop_handoff_on_project_switch(sess, proj_desk))
        self.assertNotIn("desktop_handoff", sess)

        # 4. `/desktop` panel supports `filter_mode="project"` filtering by `project_id`
        convs = [
            {"id": "11111111-aaaa", "title": "桌面项目会话", "run_state": "RUN_STATE_IDLE", "project_id": "pid-desk-1"},
            {"id": "22222222-bbbb", "title": "其他项目会话", "run_state": "RUN_STATE_IDLE", "project_id": "pid-other"},
        ]
        p_card = CardBuilder.build_desktop_panel_card(
            convs,
            filter_mode="project",
            current_project_name="MacDeskApp",
            current_project_id="pid-desk-1",
        )
        p_str = json.dumps(p_card, ensure_ascii=False)
        self.assertIn("桌面项目会话", p_str)
        self.assertNotIn("其他项目会话", p_str)
        self.assertIn("当前项目(1)", p_str)
        self.assertIn("MacDeskApp", p_str)

    def test_desktop_empty_registry_candidate_discovery_and_import_view(self) -> None:
        import sqlite3
        import config
        from card_builder import CardBuilder
        from utils import desktop_bridge

        fake_home = os.path.join(self.tmp.name, "fake_home")
        gh_dir = os.path.join(fake_home, "github")
        repo_a = os.path.join(gh_dir, "my_git_app")
        hist_proj = os.path.join(fake_home, "antigravity-feishu-bot")
        downloads_dir = os.path.join(fake_home, "Downloads")
        random_empty = os.path.join(gh_dir, "not_a_project_dir")
        scratch_dir = os.path.join(self.desktop_home, "scratch")
        scratch_proj = os.path.join(scratch_dir, "desk_proto")
        os.makedirs(os.path.join(repo_a, ".git"), exist_ok=True)
        os.makedirs(hist_proj, exist_ok=True)
        os.makedirs(downloads_dir, exist_ok=True)
        os.makedirs(random_empty, exist_ok=True)
        os.makedirs(scratch_proj, exist_ok=True)

        # Seed Antigravity Desktop conversation_summaries.db with hist_proj + noise (~ and /var/folders)
        os.makedirs(self.desktop_home, exist_ok=True)
        db_path = os.path.join(self.desktop_home, "conversation_summaries.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, workspace_uris TEXT, last_modified_time TEXT)"
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
            ("c1", json.dumps([f"file://{hist_proj}"]), "2026-12-02 14:00:00"),
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
            ("c2", json.dumps([f"file://{fake_home}"]), "2026-12-02 14:01:00"),
        )
        conn.commit()
        conn.close()

        # Config projects dir only has default-cli-project (no folderUri) -> empty desktop library
        cfg_projects_dir = os.path.join(self.cfg_dir, "projects")
        os.makedirs(cfg_projects_dir, exist_ok=True)
        with open(os.path.join(cfg_projects_dir, "default-cli-project.json"), "w", encoding="utf-8") as f:
            json.dump({"id": "default-cli-project", "name": "CLI Project", "projectResources": {}}, f)

        app_storage_file = os.path.join(self.tmp.name, "app_storage.json")
        with open(app_storage_file, "w", encoding="utf-8") as f:
            json.dump({"new-convo-last-selected-project": "outside-of-project"}, f)

        env = dict(self._desktop_env())
        env["HOME"] = fake_home
        env["ANTIGRAVITY_APP_STORAGE_PATH"] = app_storage_file

        with patch.dict(os.environ, env, clear=True), \
             patch.object(config, "WORKSPACE_ROOT", fake_home), \
             patch("cards.projects.WORKSPACE_ROOT", fake_home):
            # Project root automatically follows Antigravity Desktop's official scratch directory
            self.assertEqual(
                os.path.realpath(desktop_bridge.resolve_default_desktop_workspace_root(None)),
                os.path.realpath(scratch_dir),
            )
            self.assertEqual(desktop_bridge.get_desktop_active_project_path(), "")

            # Candidate discovery finds desktop scratch + desktop history + git repo, ignores ~/Downloads & non-project dirs
            cands = desktop_bridge.discover_desktop_candidate_projects(workspace_root=scratch_dir)
            cand_names = [c["name"] for c in cands]
            self.assertEqual(cand_names, ["desk_proto", "antigravity-feishu-bot", "my_git_app"])
            self.assertEqual(cands[0]["source"], "desktop_scratch")
            self.assertEqual(cands[1]["source"], "desktop_history")
            self.assertEqual(cands[2]["source"], "local_repo")

            # Empty Desktop library `/project` card auto-follows Desktop root & surfaces one-click import list
            card_empty = CardBuilder.build_dir_browser_card("默认", [], workspace_root=None)
            s_empty = json.dumps(card_empty, ensure_ascii=False)
            self.assertIn("项目根目录", s_empty)
            self.assertNotIn("跟随桌面端", s_empty)
            self.assertNotIn("与桌面端双向同步", s_empty)
            self.assertIn(scratch_dir, s_empty)
            self.assertIn("可导入的本地项目", s_empty)
            self.assertIn("➕ 导入并切换", s_empty)
            self.assertIn("desk_proto", s_empty)
            self.assertIn("桌面默认目录", s_empty)
            self.assertIn("antigravity-feishu-bot", s_empty)
            self.assertIn("my_git_app", s_empty)
            self.assertNotIn("Downloads", s_empty)
            self.assertNotIn("not_a_project_dir", s_empty)

            # Register one project & select it in app_storage -> get_desktop_active_project_path follows it
            reg = desktop_bridge.register_project_in_desktop(repo_a)
            self.assertTrue(reg["ok"])
            with open(app_storage_file, "w", encoding="utf-8") as f:
                json.dump({"new-convo-last-selected-project": reg["id"]}, f)
            self.assertEqual(os.path.realpath(desktop_bridge.get_desktop_active_project_path()), os.path.realpath(repo_a))

            card_reg = CardBuilder.build_dir_browser_card("默认", [], workspace_root=None)
            s_reg = json.dumps(card_reg, ensure_ascii=False)
            self.assertIn("项目列表", s_reg)
            self.assertIn("my_git_app", s_reg)
            self.assertIn("📥 导入本地", s_reg)
            self.assertNotIn("可导入的本地项目", s_reg)

            # Opening `active_form="import"` shows remaining unregistered candidates (excluding my_git_app)
            card_imp = CardBuilder.build_dir_browser_card(repo_a, [], workspace_root=None, active_form="import")
            s_imp = json.dumps(card_imp, ensure_ascii=False)
            self.assertIn("可导入的本地项目", s_imp)
            self.assertIn("desk_proto", s_imp)
            self.assertIn("antigravity-feishu-bot", s_imp)
            self.assertIn("🔼 返回桌面库", s_imp)

        # CLI mode: discover_desktop_candidate_projects returns []
        with patch.dict(os.environ, {"FEISHU_BOT_FLAVOR": "cli", "HOME": fake_home}, clear=True):
            self.assertEqual(desktop_bridge.discover_desktop_candidate_projects(workspace_root=gh_dir), [])

    def test_launch_desktop_app_commands_and_card_buttons(self) -> None:
        from types import SimpleNamespace
        from cards import CardBuilder
        from cards.desktop import build_desktop_panel_card
        from plugins.macos_desktop_tools.plugin import build_mac_health_card
        from utils import desktop_bridge
        import commands

        # 1. CLI flavor strictly blocks launch_desktop_app
        with patch.dict(os.environ, {"FEISHU_BOT_FLAVOR": "cli"}, clear=True):
            res_cli = desktop_bridge.launch_desktop_app()
            self.assertFalse(res_cli["ok"])
            self.assertIn("仅在 Antigravity 桌面端模式下支持", res_cli["reason"])

        # 2. macOS process detection (distinguishes main app vs unrelated/helper processes)
        ps_stopped = SimpleNamespace(
            returncode=0,
            stdout="/usr/bin/python3 python3 main.py antigravity-feishu-bot\n"
                   "/Applications/Antigravity.app/Contents/Frameworks/Antigravity Helper.app/Contents/MacOS/Antigravity Helper\n",
        )
        ps_running = SimpleNamespace(
            returncode=0,
            stdout="/Applications/Antigravity.app/Contents/MacOS/Antigravity /Applications/Antigravity.app/Contents/MacOS/Antigravity\n",
        )
        with patch.object(desktop_bridge.sys, "platform", "darwin"), \
             patch.object(desktop_bridge.subprocess, "run", return_value=ps_stopped):
            self.assertFalse(desktop_bridge.is_desktop_app_running())
        with patch.object(desktop_bridge.sys, "platform", "darwin"), \
             patch.object(desktop_bridge.subprocess, "run", return_value=ps_running):
            self.assertTrue(desktop_bridge.is_desktop_app_running())

        # 3. macOS cold launch via `open -a`
        launch_cmds = []

        def fake_subproc_run(cmd, **kwargs):
            launch_cmds.append(cmd)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.dict(os.environ, self._desktop_env(), clear=True), \
             patch.object(desktop_bridge.sys, "platform", "darwin"), \
             patch.object(desktop_bridge, "find_desktop_app_path", return_value="/Applications/Antigravity.app"), \
             patch.object(desktop_bridge, "is_desktop_app_running", side_effect=[False, True]), \
             patch.object(desktop_bridge, "probe_desktop_ls_health", return_value={"online": False}), \
             patch.object(desktop_bridge.subprocess, "run", side_effect=fake_subproc_run):
            res_start = desktop_bridge.launch_desktop_app(wait_ready_sec=0.5)
            self.assertTrue(res_start["ok"])
            self.assertTrue(res_start["started"])
            self.assertFalse(res_start["already_running"])
            self.assertEqual(launch_cmds, [["open", "-a", "/Applications/Antigravity.app"]])

        # 4. Card buttons appear ONLY when desktop app is not running (hidden when running)
        with patch.dict(os.environ, self._desktop_env(), clear=True):
            c_desk_off = json.dumps(
                build_desktop_panel_card([], ls_health={"online": False, "app_running": False}),
                ensure_ascii=False,
            )
            c_desk_on = json.dumps(
                build_desktop_panel_card([], ls_health={"online": True, "app_running": True, "ls_address": "127.0.0.1:42000"}),
                ensure_ascii=False,
            )
            self.assertIn("desktop_launch_app", c_desk_off)
            self.assertIn("启动 Antigravity", c_desk_off)
            self.assertIn("collapsible_panel", c_desk_off)
            self.assertIn("联动开关", c_desk_off)
            self.assertNotIn("desktop_launch_app", c_desk_on)

            c_status_off = json.dumps(
                CardBuilder.build_status_card(
                    1.0, 128.0, "10m", "online", 0, "", "",
                    {"bot_flavor": "desktop", "desktop_ls": {"online": False, "app_running": False}},
                ),
                ensure_ascii=False,
            )
            c_status_on = json.dumps(
                CardBuilder.build_status_card(
                    1.0, 128.0, "10m", "online", 0, "", "",
                    {"bot_flavor": "desktop", "desktop_ls": {"online": True, "app_running": True}},
                ),
                ensure_ascii=False,
            )
            self.assertIn("launch_desktop_app", c_status_off)
            self.assertNotIn("launch_desktop_app", c_status_on)

            with patch.object(desktop_bridge, "is_desktop_app_running", return_value=False):
                c_help_off = json.dumps(CardBuilder.build_help_card(is_admin_user=True), ensure_ascii=False)
                c_quota_off = json.dumps(CardBuilder.build_quota_card(None), ensure_ascii=False)
            with patch.object(desktop_bridge, "is_desktop_app_running", return_value=True):
                c_help_on = json.dumps(CardBuilder.build_help_card(is_admin_user=True), ensure_ascii=False)
                c_quota_on = json.dumps(CardBuilder.build_quota_card(None), ensure_ascii=False)
            self.assertIn("launch_desktop_app", c_help_off)
            self.assertNotIn("launch_desktop_app", c_help_on)
            self.assertIn("launch_desktop_app", c_quota_off)
            self.assertNotIn("launch_desktop_app", c_quota_on)

            c_mac_off = json.dumps(
                build_mac_health_card({"desktop_ls": {"online": False, "app_running": False}}),
                ensure_ascii=False,
            )
            c_mac_on = json.dumps(
                build_mac_health_card({"desktop_ls": {"online": True, "app_running": True}}),
                ensure_ascii=False,
            )
            self.assertIn("launch_desktop_app", c_mac_off)
            self.assertNotIn("launch_desktop_app", c_mac_on)

        # 5. Slash commands `/launch` and `/desktop start`
        replies = []

        async def _run_cmds():
            sdata = {"project": self.proj_dir}
            with patch.dict(os.environ, self._desktop_env(), clear=True), \
                 patch.object(commands, "is_admin", return_value=True), \
                 patch.object(commands, "send_reply_sdk", side_effect=lambda mid, txt: replies.append(txt)), \
                 patch.object(
                     desktop_bridge,
                     "launch_desktop_app",
                     return_value={"ok": True, "already_running": False, "message": "已启动 Antigravity 桌面端"},
                 ) as m_launch:
                handled1, _ = await commands.handle_slash_command("/launch", "m1", "oc_test", sdata, {}, {})
                handled2, _ = await commands.handle_slash_command("/desktop start", "m2", "oc_test", sdata, {}, {})
                self.assertTrue(handled1)
                self.assertTrue(handled2)
                self.assertEqual(m_launch.call_count, 2)

        asyncio.run(_run_cmds())
        self.assertEqual(len(replies), 2)
        self.assertTrue(all("已启动 Antigravity 桌面端" in r for r in replies))

    def test_job_command_alias_and_per_conversation_context_usage(self) -> None:
        from cards.desktop import build_desktop_panel_card
        from utils import desktop_bridge
        import commands

        cid_tr = "conv-ctx-transcript-1111"
        cid_pb = "conv-ctx-pb-2222"
        tr_dir = os.path.join(self.desktop_home, "brain", cid_tr, ".system_generated", "logs")
        pb_dir = os.path.join(self.desktop_home, "conversations")
        os.makedirs(tr_dir, exist_ok=True)
        os.makedirs(pb_dir, exist_ok=True)

        with open(os.path.join(tr_dir, "transcript.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"role": "user", "content": "请帮我排查问题" * 200}, ensure_ascii=False) + "\n")
            f.write(json.dumps({"role": "assistant", "content": "已完成分析结果" * 300}, ensure_ascii=False) + "\n")
        with open(os.path.join(pb_dir, f"{cid_pb}.pb"), "wb") as f:
            f.write(b"x" * 42000)

        with patch.dict(os.environ, self._desktop_env(), clear=True):
            st_tr = desktop_bridge.get_desktop_conversation_context_stats(cid_tr)
            st_pb = desktop_bridge.get_desktop_conversation_context_stats(cid_pb)
            self.assertIsNotNone(st_tr)
            self.assertEqual(st_tr["source"], "transcript")
            self.assertEqual(st_tr["steps_count"], 2)
            self.assertGreater(st_tr["total_tokens"], 1000)

            self.assertIsNotNone(st_pb)
            self.assertEqual(st_pb["source"], "pb_est")
            self.assertGreater(st_pb["total_tokens"], 5000)

            convs = [
                {"id": cid_tr, "title": "Transcript 会话", "run_state": "RUN_STATE_IDLE"},
                {"id": cid_pb, "title": "PB 会话", "run_state": "RUN_STATE_IDLE"},
            ]
            card = build_desktop_panel_card(
                convs,
                expanded_id=cid_tr,
                ls_health={"online": True, "app_running": True},
            )
            card_str = json.dumps(card, ensure_ascii=False)
            self.assertIn("K(", card_str)
            self.assertIn("📊 上下文：", card_str)
            self.assertIn("2 步", card_str)
            self.assertIn("~10.0K", card_str)

            # `/job` opens the panel card directly in desktop mode
            sent_cards = []

            async def _run_job():
                with patch.object(commands, "is_admin", return_value=True), \
                     patch.object(commands, "send_interactive_card_sdk", side_effect=lambda mid, c: sent_cards.append(c)), \
                     patch.object(desktop_bridge, "list_desktop_conversations", return_value=convs), \
                     patch.object(desktop_bridge, "probe_desktop_ls_health", return_value={"online": True, "app_running": True}):
                    handled, _ = await commands.handle_slash_command("/job", "m_job", "oc_test", {}, {}, {})
                    self.assertTrue(handled)

            asyncio.run(_run_job())
            self.assertEqual(len(sent_cards), 1)
            self.assertIn("Transcript 会话", json.dumps(sent_cards[0], ensure_ascii=False))

    def test_seamless_handoff_prompt_includes_capsule_preferences_and_clean_turns(self) -> None:
        from utils import desktop_bridge

        cli_cid = "conv-handoff-seamless-9999"
        log_dir = os.path.join(self.cli_home, "brain", cli_cid, ".system_generated", "logs")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "transcript_full.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "USER_INPUT",
                "content": "[S1 scope=modify]\n[User's Message:]\n排查蓝牙重连超时并修复固件",
            }, ensure_ascii=False) + "\n")
            f.write(json.dumps({
                "type": "FINAL_RESPONSE",
                "content": "已定位蓝牙广播间隔异常，已完成 k50_ble_pke.c 修改并通过编译。",
            }, ensure_ascii=False) + "\n")

        sdata = {
            "project": self.proj_dir,
            "conversation": cli_cid,
            "model": "gemini-4-neon-high",
            "memories": ["不要自作主张", "所有编译工作在 macmini 上完成"],
        }
        fake_capsule = "# 项目长效记忆胶囊\n## 当前核心目标\n- 修复蓝牙重连超时\n## 已确认事实\n- 固件已编译"
        with patch.object(desktop_bridge.config, "get_antigravity_home", return_value=self.cli_home), \
             patch("agent_memory.store.read_project_capsule", return_value=fake_capsule):
            prompt = desktop_bridge.build_feishu_handoff_prompt("oc_test_chat", sdata)

        self.assertIn("无缝续接上下文", prompt)
        self.assertIn("不要自作主张", prompt)
        self.assertIn("修复蓝牙重连超时", prompt)
        self.assertIn("排查蓝牙重连超时并修复固件", prompt)
        self.assertNotIn("[S1 scope=modify]", prompt)
        self.assertIn("k50_ble_pke.c", prompt)
        self.assertIn("transcript_full.jsonl", prompt)

        # Verify seamless pull_from_desktop prefers transcript_full.jsonl, pulls up to 800 chars, and includes log path
        desk_cid = "desk-pull-seamless-8888"
        desk_log_dir = os.path.join(self.desktop_home, "brain", desk_cid, ".system_generated", "logs")
        os.makedirs(desk_log_dir, exist_ok=True)
        long_reply = "桌面端完整排查结论：" + ("关键细节ABC" * 80) + "【结尾标记Z】"
        with open(os.path.join(desk_log_dir, "transcript.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "FINAL_RESPONSE", "content": "压缩截断版"}, ensure_ascii=False) + "\n")
        with open(os.path.join(desk_log_dir, "transcript_full.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "帮我检查桌面端编译产物"}, ensure_ascii=False) + "\n")
            f.write(json.dumps({"type": "FINAL_RESPONSE", "content": long_reply}, ensure_ascii=False) + "\n")

        pull_sess = {"desktop_handoff": {"desktop_conv_id": desk_cid}}
        with patch.dict(os.environ, self._desktop_env(), clear=True), \
             patch.object(desktop_bridge, "_call_conversation_service", return_value={}):
            res_pull = desktop_bridge.pull_from_desktop("oc_test_chat", pull_sess, only_if_newer=False)
        self.assertTrue(res_pull["ok"])
        relay_ctx = pull_sess.get("_relay_handoff_context", "")
        self.assertIn("无缝拉回上下文", relay_ctx)
        self.assertIn("transcript_full.jsonl", relay_ctx)
        self.assertIn("帮我检查桌面端编译产物", relay_ctx)
        self.assertIn("【结尾标记Z】", relay_ctx)
        self.assertNotIn("压缩截断版", relay_ctx)

        # Verify card button `desktop_pull` sends a standalone summary message to chat_id
        from handlers import desktop_actions
        sent_summary_msgs = []

        async def _fake_send_text(cid, txt):
            sent_summary_msgs.append((cid, txt))

        async def _run_card_pull():
            with patch.dict(os.environ, self._desktop_env(), clear=True), \
                 patch.object(desktop_actions, "get_session_async", return_value={"desktop_handoff": {"desktop_conv_id": desk_cid}}), \
                 patch.object(desktop_actions, "save_session_async", return_value=None), \
                 patch.object(desktop_actions, "list_desktop_conversations", return_value=[]), \
                 patch.object(desktop_actions, "probe_desktop_ls_health", return_value={"online": True, "app_running": True}), \
                 patch.object(desktop_bridge, "_call_conversation_service", return_value={}), \
                 patch("lark_client.send_text_to_chat_async", side_effect=_fake_send_text), \
                 patch.object(desktop_actions, "is_admin", return_value=True):
                # Invoke the inner coroutine via run_coroutine_threadsafe patch or direct loop
                def _sync_submit(coro, _loop):
                    fut = asyncio.get_running_loop().create_future()
                    fut.set_result(None)
                    asyncio.ensure_future(coro)
                    return fut

                orig_submit = desktop_actions._respond_sync_or_patch
                captured_coro = []

                def _capture(fn, mid, msg, lvl="success"):
                    captured_coro.append(fn(False))
                    return None

                with patch.object(desktop_actions, "_respond_sync_or_patch", side_effect=_capture):
                    desktop_actions.handle_desktop_card_action(
                        {"action": "desktop_pull", "conv_id": desk_cid},
                        "oc_test_chat",
                        "om_card_1",
                    )
                if captured_coro:
                    await captured_coro[0]

        asyncio.run(_run_card_pull())
        self.assertEqual(len(sent_summary_msgs), 1)
        self.assertEqual(sent_summary_msgs[0][0], "oc_test_chat")
        self.assertIn("已拉回桌面端会话进展", sent_summary_msgs[0][1])
        self.assertIn("帮我检查桌面端编译产物", sent_summary_msgs[0][1])
        self.assertIn("已注入下一轮上下文", sent_summary_msgs[0][1])


if __name__ == "__main__":
    unittest.main()
