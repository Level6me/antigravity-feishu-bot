# -*- coding: utf-8 -*-
"""Unit & Regression Suite for Antigravity Feishu Bot v3.4 Interactive Card Upgrades."""

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import app_state
import config
import database
from cards import CardBuilder
from commands import get_system_status_card_data, get_version_string, handle_slash_command, PendingCommand
from handlers.card_actions import do_p2_card_action_trigger
from utils import agy_plugin_manager, mcp_manager, quota, skill_manager


def _make_trigger_event(chat_id: str, action_val: dict, form_val: dict = None, open_id: str = "ou_test"):
    ev = MagicMock()
    ev.event.action.value = action_val
    ev.event.action.form_value = form_val or {}
    ev.event.context.open_chat_id = chat_id
    ev.event.context.open_message_id = "om_card_v34"
    ev.event.operator.open_id = open_id
    return ev


class TestV34InteractiveCards(unittest.IsolatedAsyncioTestCase):
    def test_01_version_bumped_to_v3_4(self):
        self.assertEqual(config.BASE_VERSION_PREFIX, "v3.4.")
        ver = get_version_string("HEAD")
        self.assertTrue(ver.startswith("v3.4."), f"Expected v3.4.x, got {ver}")

    def test_02_fast_status_proc_metrics_and_dual_buttons(self):
        real_run = __import__("subprocess").run
        called_cmds = []

        def _spy_run(cmd, *a, **kw):
            called_cmds.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
            return real_run(cmd, *a, **kw)

        with patch("commands.subprocess.run", side_effect=_spy_run):
            t0 = time.perf_counter()
            cpu, mem_mb, uptime_str, status, restarts, _, git_status, bot_stats = get_system_status_card_data(
                fetch_remote=False
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        for cmd_argv in called_cmds:
            self.assertNotIn("fetch", cmd_argv)
            self.assertNotIn("pm2", cmd_argv)
        self.assertEqual(status, "online")
        self.assertGreaterEqual(mem_mb, 0.0)
        self.assertLess(elapsed_ms, 300.0)
        card = CardBuilder.build_status_card(cpu, mem_mb, uptime_str, status, restarts, "", git_status, bot_stats)
        raw = json.dumps(card, ensure_ascii=False)
        self.assertIn("秒级刷新", raw)
        self.assertIn("检查远端更新", raw)

    def test_03_quota_preserves_warm_cache_and_context_confirm(self):
        quota._AGY_VERSION_CACHE = "1.5.99-cached"
        quota._PORT_CACHE = (time.time(), 45678)
        sample_quota = {
            "response": {
                "groups": [
                    {"displayName": "Gemini", "buckets": [{"displayName": "Pro", "remainingFraction": 0.92}]},
                    {"displayName": "Claude 3P", "buckets": [{"displayName": "Sonnet", "remainingFraction": 0.15}]},
                    {"displayName": "Argon", "buckets": [{"displayName": "Argon", "remainingFraction": 0.80}]},
                ]
            }
        }
        with patch("utils.quota._probe_lsp", return_value=sample_quota):
            res = quota.fetch_quota(force_refresh=True)
        self.assertEqual(res, sample_quota)
        self.assertEqual(quota._AGY_VERSION_CACHE, "1.5.99-cached")
        q_card = CardBuilder.build_quota_card(sample_quota)
        self.assertIn("一键切高余量", json.dumps(q_card, ensure_ascii=False))

        ctx_card = CardBuilder.build_context_card({"model": "gemini-3.8-flash-high", "total_pct": 25.0})
        self.assertIn('"confirm"', json.dumps(ctx_card, ensure_ascii=False))

    async def test_04_cron_inline_form_and_action_type_inference(self):
        create_card = CardBuilder.build_cron_panel_card([], active_tab="create")
        c_str = json.dumps(create_card, ensure_ascii=False)
        self.assertIn("cron_create_form", c_str)
        self.assertIn("cron_create_submit", c_str)

        sys_tasks = [{
            "id": "sys_1",
            "category": "system",
            "name": "系统心跳巡检",
            "task_type": "cron",
            "action_type": "ai_agent",
            "cron_expr": "0 * * * *",
            "prompt": "检查服务健康",
            "is_active": True,
        }]
        sys_card = CardBuilder.build_cron_panel_card(sys_tasks, active_tab="system")
        self.assertIn('"tab": "system"', json.dumps(sys_card, ensure_ascii=False))

        saved_tasks = []
        sess = {"pending_command": PendingCommand.CRON_ADD.value, "project": ROOT_DIR}
        with patch("database.save_cron_task", side_effect=lambda td: saved_tasks.append(td) or True), \
             patch("commands.save_session_async", AsyncMock()), \
             patch("commands.send_interactive_card_sdk", return_value="om_1"):
            handled, _ = await handle_slash_command(
                "日志分析 | 600s | 提取日志并分析报告", "om_msg", "oc_cron_t", sess, {}, {}, {}
            )
        self.assertTrue(handled)
        self.assertEqual(saved_tasks[0]["action_type"], "ai_agent")

    def test_05_project_browser_pinning_and_inline_forms(self):
        with tempfile.TemporaryDirectory() as tmp:
            for nm in ("alpha_proj", "beta_proj", "zeta_proj"):
                os.makedirs(os.path.join(tmp, nm))
            zeta_p = os.path.join(tmp, "zeta_proj")
            beta_p = os.path.join(tmp, "beta_proj")
            card = CardBuilder.build_dir_browser_card(
                active_project_path=beta_p,
                recent_projects=[zeta_p],
                workspace_root=tmp,
                active_form="create",
            )
            raw = json.dumps(card, ensure_ascii=False)
            self.assertIn("project_create_form", raw)
            self.assertIn("🙈 隐藏", raw)
            self.assertIn('"disabled": true', raw)
            # Active (beta) and recent (zeta) appear before alphabetical alpha
            self.assertLess(raw.index("beta_proj"), raw.index("zeta_proj"))
            self.assertLess(raw.index("zeta_proj"), raw.index("alpha_proj"))

    def test_06_s1_inline_form_auto_mode_and_slim_l3_payload(self):
        def _assert_no_form_in_collapsible(node, in_collapsible=False):
            if isinstance(node, dict):
                tag = node.get("tag")
                if in_collapsible and tag == "form":
                    self.fail("Feishu Card 2.0 forbids `form` nested inside `collapsible_panel` (ErrCode 200621)")
                next_in = in_collapsible or (tag == "collapsible_panel")
                for v in node.values():
                    _assert_no_form_in_collapsible(v, next_in)
            elif isinstance(node, list):
                for item in node:
                    _assert_no_form_in_collapsible(item, in_collapsible)

        s1_collapsed = CardBuilder.build_typesafe_config_card(
            api_key="ts_live_abcd1234efgh",
            enabled=True,
            model="jev-latest",
            base_url="https://custom.example.com/v1",
            tier="copilot",
            auto_mode=False,
            show_credentials_form=False,
        )
        _assert_no_form_in_collapsible(s1_collapsed)
        self.assertIn("自定义模型 / 网关端点 / Key", json.dumps(s1_collapsed, ensure_ascii=False))

        s1_card = CardBuilder.build_typesafe_config_card(
            api_key="ts_live_abcd1234efgh",
            enabled=True,
            model="jev-latest",
            base_url="https://custom.example.com/v1",
            tier="copilot",
            auto_mode=False,
            show_credentials_form=True,
        )
        _assert_no_form_in_collapsible(s1_card)
        body_els = (s1_card.get("body") or {}).get("elements") or []
        top_forms = [el for el in body_els if isinstance(el, dict) and el.get("tag") == "form"]
        self.assertEqual(len(top_forms), 1)
        self.assertEqual(top_forms[0].get("name"), "typesafe_cred_form")

        s1_raw = json.dumps(s1_card, ensure_ascii=False)
        self.assertIn("typesafe_cred_form", s1_raw)
        self.assertIn("ts_api_key", s1_raw)
        self.assertIn("ts_base_url", s1_raw)
        self.assertIn("ts_model", s1_raw)
        self.assertIn("ts_form_submit_btn", s1_raw)
        self.assertIn("锁定手动模式", s1_raw)
        self.assertNotIn("ts_live_abcd1234efgh", s1_raw)  # Masked in display

        huge_cmd = "timeout 30 python3 -c '" + ("x = 1; " * 800) + "'"
        l3_card = CardBuilder.build_l3_high_risk_confirm_card(
            tool_name="run_command",
            command=huge_cmd,
            chat_id="oc_admin",
            project_dir=ROOT_DIR,
            call_id="call_99",
        )
        l3_raw = json.dumps(l3_card, ensure_ascii=False)
        self.assertLess(len(l3_raw), 4500)

    def test_07_note_chinese_multiline_inline_expand_and_memory_form(self):
        long_cn_note = (
            "服务器数据库备份规范说明文档与异地容灾恢复演练操作指南超长第一行测试\n"
            + ("第二行详细运维参数配置说明与故障切换步骤分解" * 3)
            + "\n第四行末尾隐藏详情锚点"
        )
        collapsed = CardBuilder.build_note_list_card([long_cn_note], expanded_idx=None, show_add_form=True)
        col_raw = json.dumps(collapsed, ensure_ascii=False)
        self.assertIn("note_add_form", col_raw)
        self.assertNotIn("第四行末尾隐藏详情锚点", col_raw)

        expanded = CardBuilder.build_note_list_card([long_cn_note], expanded_idx=0)
        exp_raw = json.dumps(expanded, ensure_ascii=False)
        self.assertIn("第四行末尾隐藏详情锚点", exp_raw)
        self.assertIn("🔼 收起", exp_raw)
        self.assertNotIn("\\\\n", exp_raw)

        mem_card = CardBuilder.build_memory_card(["偏好中文精炼输出"], show_add_form=True)
        self.assertIn("memory_add_form", json.dumps(mem_card, ensure_ascii=False))

    def test_08_model_matrix_help_tabs_and_choice_lock(self):
        models = [
            "gemini-3.8-flash-low Gemini 3.8 Flash (Low)",
            "gemini-3.8-flash-medium Gemini 3.8 Flash (Medium)",
            "gemini-3.8-flash-high Gemini 3.8 Flash (High)",
            "gemini-4-argon-low Gemini 4 Argon (Low)",
            "gemini-4-argon-high Gemini 4 Argon (High)",
            "gemini-4-argon-medium Gemini 4 Argon (Medium)",
            "gemini-4-hydrogen-low Gemini 4 Hydrogen (Low)",
            "gemini-4-hydrogen-xhigh Gemini 4 Hydrogen (xHigh)",
            "gemini-4-hydrogen-medium Gemini 4 Hydrogen (Medium)",
            "gemini-4-hydrogen-high Gemini 4 Hydrogen (High)",
        ]
        m_card = CardBuilder.build_model_panel(models, "gemini-3.8-flash-high", agent_mode="plan")
        m_raw = json.dumps(m_card, ensure_ascii=False)
        self.assertIn("switch_agent_mode", m_raw)
        # 1. Selected tier uses blue primary highlight without ✅ prefix
        self.assertNotIn("✅ High", m_raw)
        m_elems = (m_card.get("body") or m_card)["elements"]
        col_sets = [
            el for el in m_elems
            if el.get("tag") == "column_set"
            and el.get("columns")
            and el["columns"][0].get("elements")
            and el["columns"][0]["elements"][0].get("tag") == "markdown"
        ]
        row_titles = [cs["columns"][0]["elements"][0]["content"] for cs in col_sets]
        # 2. Gemini 3.8 Flash is placed directly below Gemini 4 Argon
        argon_pos = next(i for i, t in enumerate(row_titles) if "Gemini 4 Argon" in t)
        flash_pos = next(i for i, t in enumerate(row_titles) if "Gemini 3.8 Flash" in t)
        self.assertEqual(flash_pos, argon_pos + 1)
        # 3. Reasoning depth order is xHigh -> High -> Med -> Low
        h_row = next(cs for cs in col_sets if "Gemini 4 Hydrogen" in cs["columns"][0]["elements"][0]["content"])
        h_btn_labels = [c["elements"][0]["text"]["content"] for c in h_row["columns"][1:]]
        self.assertEqual(h_btn_labels, ["xHigh", "High", "Med", "Low"])
        f_row = col_sets[flash_pos]
        f_btns = [c["elements"][0] for c in f_row["columns"][1:]]
        self.assertEqual([b["text"]["content"] for b in f_btns], ["High", "Med", "Low"])
        self.assertEqual(f_btns[0]["type"], "primary")  # High is selected -> blue highlight
        self.assertEqual(f_btns[1]["type"], "default")

        h_common = CardBuilder.build_help_card(is_admin_user=False, active_tab="common")
        h_raw = json.dumps(h_common, ensure_ascii=False)
        h_md = "\n".join(el.get("content", "") for el in (h_common.get("body") or h_common)["elements"] if el.get("tag") == "markdown")
        self.assertIn("help_switch_tab", h_raw)
        self.assertIn("/model", h_md)
        self.assertNotIn("/agyplugin", h_md)  # Filtered out in "common" tab markdown body

        ai_card = CardBuilder.build_ai_response(
            "请选择部署方案",
            choice_card_data={"question": "部署环境", "options": ["方案A: 灰度发布", "方案B: 全量发布"]},
        )
        self.assertIn('"from_choice_card": true', json.dumps(ai_card, ensure_ascii=False))
        locked = CardBuilder.build_choice_locked_card("方案A", "方案A: 灰度发布", question="部署环境")
        self.assertIn('"disabled": true', json.dumps(locked, ensure_ascii=False))

    async def test_09_snapshot_caches_guest_auth_and_sync_ws_callback(self):
        with tempfile.TemporaryDirectory() as tmp:
            sk_dir = os.path.join(tmp, ".agents", "skills")
            skill_manager.invalidate_skill_cache()
            ok, _ = skill_manager.create_custom_skill("demo-sk", "Demo trigger", "Step 1", scope="workspace", workspace_dir=tmp)
            self.assertTrue(ok)
            s1 = skill_manager.list_skills(workspace_dir=tmp)
            self.assertTrue(any(x["name"] == "demo-sk" for x in s1))
            with patch("utils.skill_manager._inspect_skill_dir") as mock_insp:
                s2 = skill_manager.list_skills(workspace_dir=tmp, search_query="demo")
                mock_insp.assert_not_called()  # Served from 15s snapshot cache
                self.assertEqual(len(s2), 1)

        hint_card = CardBuilder.build_auth_hint_card()
        self.assertIn("guest_request_auth", json.dumps(hint_card, ensure_ascii=False))

        # Verify worker-thread WS callback returns synchronous `card` payload (zero extra HTTP PATCH)
        old_loop = app_state.main_loop
        app_state.main_loop = asyncio.get_running_loop()
        try:
            holder = {}
            with patch("handlers.card_actions.get_role", return_value="admin"), \
                 patch("handlers.card_actions.is_admin", return_value=True), \
                 patch("handlers.card_actions.patch_interactive_card_sdk") as mock_patch:
                def _ws_worker():
                    ev = _make_trigger_event("oc_admin", {"action": "help_switch_tab", "tab": "project"})
                    holder["resp"] = do_p2_card_action_trigger(ev)

                t = threading.Thread(target=_ws_worker)
                t.start()
                while t.is_alive():
                    await asyncio.sleep(0.01)
                t.join()
                mock_patch.assert_not_called()
                self.assertIsNotNone(getattr(holder["resp"], "card", None))
        finally:
            app_state.main_loop = old_loop

    async def test_10_typewriter_streaming_only_on_final_result(self):
        from lark_client import CardKitStreamController, _CARDKIT_CAPABILITY_STATE

        calls = []

        class _MockCardKitHttp:
            async def post(self, path, json=None, headers=None):
                calls.append(("POST", path, json))
                resp = MagicMock()
                if path == "/open-apis/cardkit/v1/cards":
                    resp.json.return_value = {"code": 0, "data": {"card_id": "ck_card_100"}}
                else:
                    resp.json.return_value = {"code": 0, "data": {"message_id": "om_reply_100"}}
                return resp

            async def put(self, path, json=None, headers=None):
                calls.append(("PUT", path, json))
                resp = MagicMock()
                resp.json.return_value = {"code": 0}
                return resp

            async def patch(self, path, json=None, headers=None):
                calls.append(("PATCH", path, json))
                resp = MagicMock()
                resp.json.return_value = {"code": 0}
                return resp

        orig_state = _CARDKIT_CAPABILITY_STATE.get("supported")
        _CARDKIT_CAPABILITY_STATE["supported"] = True
        try:
            with patch("lark_client._get_tenant_access_token_async", AsyncMock(return_value="t_ok")), \
                 patch("lark_client._get_async_http_client", return_value=_MockCardKitHttp()), \
                 patch.object(config, "ENABLE_CARDKIT_STREAMING", True), \
                 patch.object(config, "APP_ID", "cli_test"), \
                 patch.object(config, "APP_SECRET", "sec_test"):
                ctrl = CardKitStreamController("om_user_1", "oc_chat_1")

                # 1. Initial thinking card MUST be created with streaming_mode=False (no typewriter!)
                typing_card = CardBuilder.build_typing_indicator(user_text="分析代码", think_seconds=0)
                mid = await ctrl.create_and_send(typing_card)
                self.assertEqual(mid, "om_reply_100")
                self.assertFalse(ctrl.streaming_enabled)
                created_data = json.loads(calls[0][2]["data"])
                self.assertFalse(created_data["config"]["streaming_mode"])

                # 2. Tool / task-plan progress updates MUST stay streaming_mode=False (no /elements/stream_md/content!)
                tool_card = CardBuilder.build_tool_indicator("读取 executor.py", "分析代码", None, True, 3, completed_steps=["读取 lark_client.py"])
                ok_inst = await ctrl.update_card_instant(tool_card)
                self.assertTrue(ok_inst)
                self.assertFalse(ctrl.streaming_enabled)
                self.assertFalse(any("/elements/stream_md/content" in p for _, p, _ in calls))
                put_tool_card = json.loads(calls[-1][2]["card"]["data"])
                self.assertFalse(put_tool_card["config"]["streaming_mode"])

                # 3. Final answer streaming turns ON streaming_mode=True and streams pure prefix-appended text
                ok_s1 = await ctrl.stream_final_text("已完成全链路排查，核心结论如下：")
                ok_s2 = await ctrl.stream_final_text("已完成全链路排查，核心结论如下：\n1. 仅最终结果启用打字机。")
                self.assertTrue(ok_s1 and ok_s2)
                self.assertTrue(ctrl.streaming_enabled)
                stream_puts = [c for c in calls if "/elements/stream_md/content" in c[1]]
                self.assertEqual(len(stream_puts), 2)
                self.assertTrue(stream_puts[1][2]["content"].startswith(stream_puts[0][2]["content"]))

                # 4. Finalize closes streaming_mode=False and commits final card
                final_card = CardBuilder.build_ai_response("已完成全链路排查，核心结论如下：\n1. 仅最终结果启用打字机。")
                ok_fin = await ctrl.finalize(final_card)
                self.assertTrue(ok_fin)
                self.assertFalse(ctrl.streaming_enabled)
                self.assertFalse(ctrl.active)
        finally:
            _CARDKIT_CAPABILITY_STATE["supported"] = orig_state



    def test_11_tier1_tier2_cards_upgraded_to_v2_and_tier3_kept_v1(self):
        from card_builder import CardBuilder
        from plugins.macos_desktop_tools.plugin import build_mac_health_card

        v2_cards = [
            CardBuilder.build_quota_card({"error": None, "groups": [], "total_models": 0}),
            CardBuilder.build_context_card({"session_id": "s1", "model": "m1", "total_tokens": 100}),
            CardBuilder.build_help_card(is_admin_user=False),
            CardBuilder.build_status_card("1%", 50, "1m", "online", 0, err_logs="ERROR sample traceback"),
            CardBuilder.build_memory_card([]),
            CardBuilder.build_note_list_card([]),
            CardBuilder.build_global_memory_card([]),
            CardBuilder.build_dir_browser_card("/tmp", []),
            CardBuilder.build_desktop_panel_card([]),
            CardBuilder.build_model_panel(["gemini-4-neon-high Gemini 4 Neon (High)"], "gemini-4-neon-high"),
            CardBuilder.build_model_switch_result_card("gemini-4-neon-high", "gemini-3.8-flash-high"),
            CardBuilder.build_mcp_panel_card({}),
            CardBuilder.build_skill_panel_card([]),
            CardBuilder.build_plugin_panel_card([]),
            CardBuilder.build_agy_plugin_panel_card([]),
            CardBuilder.build_cron_panel_card([]),
            CardBuilder.build_typesafe_config_card(""),
            CardBuilder.build_typesafe_tier_menu_card(),
            build_mac_health_card({"disk_path": "/", "disk_pct": 50.0, "disk_total_gb": 100.0, "disk_used_gb": 50.0, "disk_free_gb": 50.0, "disk_warning": False, "disk_warn_pct": 92.0, "memory": "50%", "load_avg": "1.0", "desktop_ls": {"online": True}}),
        ]
        for idx, c in enumerate(v2_cards):
            self.assertEqual(c.get("schema"), "2.0", f"Tier1/2 card #{idx} should be Schema 2.0")
            self.assertIn("body", c)
            self.assertIsInstance(c["body"].get("elements"), list)
        self.assertIn("collapsible_panel", json.dumps(v2_cards[3], ensure_ascii=False))

        v1_cards = [
            CardBuilder.build_acp_permission_card("tok1", {"toolCall": {"title": "run"}, "options": [{"optionId": "allow", "name": "允许"}]}),
            CardBuilder.build_l3_high_risk_confirm_card("cmd", "reason", "tok2"),
            CardBuilder.build_budget_pause_card("q", reason="预算暂停", elapsed_seconds=60),
            CardBuilder.build_capacity_choice_card("m1", user_text="q", candidate_models=[{"id": "m2", "label": "M2"}]),
            CardBuilder.build_stall_warning_card("q", 30, 15),
            CardBuilder.build_no_update_card("v3.4"),
            CardBuilder.build_auth_hint_card(),
            CardBuilder.build_cron_start_card({"name": "t", "prompt": "p"}),
        ]
        for idx, c in enumerate(v1_cards):
            self.assertNotEqual(c.get("schema"), "2.0", f"Tier3 card #{idx} must stay Card 1.0")
            self.assertIn("elements", c)

if __name__ == "__main__":
    unittest.main()
