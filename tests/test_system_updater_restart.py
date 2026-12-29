"""Unit tests for SystemUpdaterPlugin restart target resolution and post-update notice consumption."""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from plugins.system_updater import plugin as updater_plugin
import main as bot_main


class TestSystemUpdaterRestart(unittest.TestCase):
    def test_cli_default_unchanged(self):
        mode, target = updater_plugin._resolve_restart_target({})
        self.assertEqual((mode, target), ("pm2", "feishu-bot"))

    def test_pm2_desktop_env_detected(self):
        env = {"pm_id": "2", "name": "feishu-bot-desktop"}
        mode, target = updater_plugin._resolve_restart_target(env)
        self.assertEqual((mode, target), ("pm2", "feishu-bot-desktop"))

    def test_pm2_cli_env_detected(self):
        env = {"pm_id": "0", "name": "feishu-bot"}
        mode, target = updater_plugin._resolve_restart_target(env)
        self.assertEqual((mode, target), ("pm2", "feishu-bot"))

    def test_pm2_id_fallback_when_name_missing(self):
        env = {"pm_id": "5"}
        mode, target = updater_plugin._resolve_restart_target(env)
        self.assertEqual((mode, target), ("pm2", "5"))

    def test_explicit_pm2_name_takes_precedence(self):
        env = {"FEISHU_PM2_NAME": "custom-svc", "pm_id": "2", "name": "feishu-bot-desktop"}
        mode, target = updater_plugin._resolve_restart_target(env)
        self.assertEqual((mode, target), ("pm2", "custom-svc"))

    def test_desktop_flavor_fallback(self):
        env = {"FEISHU_BOT_FLAVOR": "desktop"}
        mode, target = updater_plugin._resolve_restart_target(env)
        self.assertEqual((mode, target), ("pm2", "feishu-bot-desktop"))

    def test_native_sidecar_detected_when_not_in_pm2(self):
        env = {"ANTIGRAVITY_SIDECAR_ID": "feishu-bridge/feishu-bot-desktop"}
        mode, target = updater_plugin._resolve_restart_target(env)
        self.assertEqual((mode, target), ("sidecar", "feishu-bridge/feishu-bot-desktop"))

    def test_spawn_restart_uses_resolved_pm2_and_reports_failure(self):
        fake_proc = MagicMock()
        fake_proc.communicate.return_value = ("", "Process not found")
        fake_proc.returncode = 1

        with patch.dict(os.environ, {"pm_id": "2", "name": "feishu-bot-desktop"}, clear=True), \
             patch.object(updater_plugin, "_resolve_pm2_binary", return_value="/opt/homebrew/bin/pm2"), \
             patch.object(updater_plugin.subprocess, "Popen", return_value=fake_proc) as mock_popen, \
             patch.object(updater_plugin, "send_reply_sdk") as mock_reply:
            mode, target = updater_plugin._spawn_detached_pm2_restart(notify_message_id="om_test_1")
            self.assertEqual((mode, target), ("pm2", "feishu-bot-desktop"))
            args = mock_popen.call_args[0][0]
            self.assertEqual(args, ["/opt/homebrew/bin/pm2", "restart", "feishu-bot-desktop"])
            # Wait briefly for daemon reaper thread
            for t in list(updater_plugin.threading.enumerate()):
                if t.name == "pm2-restart-reaper":
                    t.join(timeout=2)
            mock_reply.assert_called_once()
            self.assertIn("feishu-bot-desktop", mock_reply.call_args[0][1])
            self.assertIn("Process not found", mock_reply.call_args[0][1])


class TestPostUpdateNoticeConsumption(unittest.TestCase):
    def test_consumes_both_file_and_db_so_second_restart_is_silent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            now_ts = 1_700_000_000.0
            payload = {
                "chat_id": "oc_test",
                "message_id": "om_upgrade_1",
                "old_version": "abc1234",
                "timestamp": now_ts - 5.0,
            }
            pending_file = os.path.join(tmpdir, ".update_pending.json")
            with open(pending_file, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            db_store = {"notice": dict(payload)}

            def _db_consumer():
                return db_store.pop("notice", None)

            first = bot_main._consume_pending_update_notice(tmpdir, _db_consumer, now=now_ts)
            self.assertIsNotNone(first)
            self.assertEqual(first["message_id"], "om_upgrade_1")
            self.assertFalse(os.path.exists(pending_file))
            self.assertNotIn("notice", db_store)
            self.assertTrue(os.path.exists(os.path.join(tmpdir, ".update_buzzer_pending")))

            # Subsequent normal restart must NOT re-emit the upgrade success notice
            second = bot_main._consume_pending_update_notice(tmpdir, _db_consumer, now=now_ts + 30.0)
            self.assertIsNone(second)

    def test_db_fallback_works_when_file_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            now_ts = 1_700_000_100.0
            db_store = {
                "notice": {
                    "chat_id": "oc_test",
                    "message_id": "om_db_only",
                    "old_version": "def5678",
                    "timestamp": now_ts - 10.0,
                }
            }

            def _db_consumer():
                return db_store.pop("notice", None)

            first = bot_main._consume_pending_update_notice(tmpdir, _db_consumer, now=now_ts)
            self.assertIsNotNone(first)
            self.assertEqual(first["message_id"], "om_db_only")
            self.assertIsNone(bot_main._consume_pending_update_notice(tmpdir, _db_consumer, now=now_ts + 5.0))

    def test_drops_stale_notice_and_clears_buzzer_flag(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            now_ts = 1_700_000_000.0
            stale_ts = now_ts - 3600.0  # 1 hour old > 600s max age
            buzzer_file = os.path.join(tmpdir, ".update_buzzer_pending")
            with open(buzzer_file, "w", encoding="utf-8") as f:
                f.write("pending")

            db_store = {
                "notice": {
                    "chat_id": "oc_test",
                    "message_id": "om_stale_13d",
                    "old_version": "oldver",
                    "timestamp": stale_ts,
                }
            }

            def _db_consumer():
                return db_store.pop("notice", None)

            res = bot_main._consume_pending_update_notice(tmpdir, _db_consumer, max_age_sec=600.0, now=now_ts)
            self.assertIsNone(res)
            self.assertNotIn("notice", db_store)
            self.assertFalse(os.path.exists(buzzer_file))

    def test_corrupt_file_removed_and_falls_back_to_valid_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            now_ts = 1_700_000_200.0
            pending_file = os.path.join(tmpdir, ".update_pending.json")
            with open(pending_file, "w", encoding="utf-8") as f:
                f.write("{corrupt json")

            db_store = {
                "notice": {
                    "chat_id": "oc_test",
                    "message_id": "om_recovered",
                    "old_version": "v1",
                    "timestamp": now_ts - 2.0,
                }
            }

            def _db_consumer():
                return db_store.pop("notice", None)

            res = bot_main._consume_pending_update_notice(tmpdir, _db_consumer, now=now_ts)
            self.assertIsNotNone(res)
            self.assertEqual(res["message_id"], "om_recovered")
            self.assertFalse(os.path.exists(pending_file))


if __name__ == "__main__":
    unittest.main()
