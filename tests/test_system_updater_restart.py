"""Unit tests for SystemUpdaterPlugin restart target resolution and error reporting."""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from plugins.system_updater import plugin as updater_plugin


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


if __name__ == "__main__":
    unittest.main()
