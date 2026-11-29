import os
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import database
import executor


class _FakeACPStream:
    def __init__(self, events):
        self._events = list(events)

    async def get_event(self, timeout=0.2):
        if self._events:
            return self._events.pop(0)
        return None

    def drain_all(self):
        rest = list(self._events)
        self._events.clear()
        return rest

    async def aclose(self):
        return None


class _FakeSession:
    def __init__(self, events, conversation_id="conv-adaptive-1", on_start=None):
        self.conversation_id = conversation_id
        self.transport_name = "acp"
        self.model = "gemini-4-hydrogen-low"
        self.effort = "low"
        self.lock = __import__("asyncio").Lock()
        self.process = MagicMock(pid=None, returncode=0)
        self._events = events
        self._on_start = on_start

    def is_alive(self):
        return True

    async def start(self):
        return None

    async def close(self):
        return None

    def get_recent_stderr(self):
        return ""

    async def send_prompt_and_stream(self, prompt_text):
        if self._on_start:
            self._on_start()
        return _FakeACPStream(self._events)


class TestAdaptiveModelCardAndMerge(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._orig_db_file = database.DB_FILE
        database.DB_FILE = os.path.join(self._tmp_dir.name, "test_adaptive_merge.db")
        database.init_db()

    def tearDown(self):
        database.DB_FILE = self._orig_db_file
        self._tmp_dir.cleanup()

    async def test_adaptive_low_card_shows_executed_model_while_db_keeps_base_model(self):
        chat_id = "oc_adaptive_card_test"
        await database.save_session_async(
            chat_id,
            {
                "conversation": "conv-1",
                "model": "gemini-4-hydrogen-high",
                "project": "默认",
                "reasoning_effort": "high",
            },
        )
        session_data = await database.get_session_async(chat_id)
        # Simulate handlers/pipeline.py adaptive Low routing before execute_antigravity
        session_data["typesafe_decision_count"] = 1
        session_data["typesafe_adaptive_tier"] = "Low"
        session_data["base_model"] = "gemini-4-hydrogen-high"
        session_data["model"] = "gemini-4-hydrogen-low"
        session_data["reasoning_effort"] = "low"

        fake_sess = _FakeSession(
            [
                {"event": "message", "content": "你好！有什么我可以帮你的吗？"},
                {"event": "result", "result": {"status": "SUCCESS", "response": "你好！有什么我可以帮你的吗？"}},
            ],
            conversation_id="conv-1",
        )
        fake_pool = MagicMock()
        fake_pool.get_or_create.return_value = fake_sess
        fake_pool.sync_live_session_config = AsyncMock()
        fake_pool.update_conversation_id = MagicMock()

        captured = []

        def fake_build_ai_response(*args, **kwargs):
            captured.append((args, kwargs))
            return {"mock_card": True}

        with patch("session_pool.session_pool", fake_pool), \
             patch("executor.send_interactive_card_sdk", return_value="om_init"), \
             patch("executor.patch_interactive_card_sdk", return_value=True), \
             patch("executor.CardBuilder.build_ai_response", side_effect=fake_build_ai_response), \
             patch("system_one_gate.evaluate_output_guard", AsyncMock(return_value=MagicMock(is_safe=True, is_fallback=False))), \
             patch("plugin_manager.plugin_manager.dispatch_after_ai", AsyncMock(side_effect=lambda txt, *a, **k: txt)):
            is_err = await executor.execute_antigravity(
                chat_id=chat_id,
                user_text="你好",
                message_id="om_user_1",
                bot_reply_msg_id=None,
                session_data=session_data,
                is_new_conversation=False,
                system_instruction="",
                final_prompt="你好",
                downloaded_file_name=None,
                download_success=False,
                running_processes={},
            )

        self.assertFalse(is_err)
        self.assertTrue(captured)
        _, card_kwargs = captured[-1]
        self.assertEqual(card_kwargs.get("current_model"), "gemini-4-hydrogen-low")
        self.assertIn("L3全流程决策x2次 · Low", session_data.get("typesafe_audit_summary", ""))

        # DB must preserve the user's configured baseline model rather than ephemeral -low
        saved = await database.get_session_async(chat_id)
        self.assertEqual(saved["model"], "gemini-4-hydrogen-high")
        self.assertEqual(saved["last_user_query"], "你好")

    async def test_concurrent_model_switch_preserved_during_adaptive_turn(self):
        chat_id = "oc_adaptive_concurrent_switch"
        await database.save_session_async(
            chat_id,
            {
                "conversation": "conv-2",
                "model": "gemini-4-hydrogen-high",
                "project": "默认",
                "reasoning_effort": "high",
            },
        )
        session_data = await database.get_session_async(chat_id)
        session_data["typesafe_decision_count"] = 1
        session_data["typesafe_adaptive_tier"] = "Low"
        session_data["base_model"] = "gemini-4-hydrogen-high"
        session_data["model"] = "gemini-4-hydrogen-low"
        session_data["reasoning_effort"] = "low"

        # Simulate user running /model claude-opus-5-5-high mid-turn
        async def _concurrent_user_switch():
            other = await database.get_session_async(chat_id)
            other["model"] = "claude-opus-5-5-high"
            other["base_model"] = "claude-opus-5-5-high"
            other["reasoning_effort"] = "high"
            await database.save_session_async(chat_id, other)

        class _SwitchDuringTurnSession(_FakeSession):
            async def start(self):
                await _concurrent_user_switch()

        fake_sess = _SwitchDuringTurnSession(
            [
                {"event": "message", "content": "回复完毕"},
                {"event": "result", "result": {"status": "SUCCESS", "response": "回复完毕"}},
            ],
            conversation_id="conv-2",
        )
        fake_sess.is_alive = lambda: False

        fake_pool = MagicMock()
        fake_pool.get_or_create.return_value = fake_sess
        fake_pool.sync_live_session_config = AsyncMock()
        fake_pool.update_conversation_id = MagicMock()

        captured = []

        def fake_build_ai_response(*args, **kwargs):
            captured.append((args, kwargs))
            return {"mock_card": True}

        with patch("session_pool.session_pool", fake_pool), \
             patch("executor.send_interactive_card_sdk", return_value="om_init"), \
             patch("executor.patch_interactive_card_sdk", return_value=True), \
             patch("executor.CardBuilder.build_ai_response", side_effect=fake_build_ai_response), \
             patch("system_one_gate.evaluate_output_guard", AsyncMock(return_value=MagicMock(is_safe=True, is_fallback=False))), \
             patch("plugin_manager.plugin_manager.dispatch_after_ai", AsyncMock(side_effect=lambda txt, *a, **k: txt)):
            is_err = await executor.execute_antigravity(
                chat_id=chat_id,
                user_text="你好",
                message_id="om_user_2",
                bot_reply_msg_id=None,
                session_data=session_data,
                is_new_conversation=False,
                system_instruction="",
                final_prompt="你好",
                downloaded_file_name=None,
                download_success=False,
                running_processes={},
            )

        self.assertFalse(is_err)
        _, card_kwargs = captured[-1]
        # Card for this turn displays the model that actually executed this turn
        self.assertEqual(card_kwargs.get("current_model"), "gemini-4-hydrogen-low")
        # DB preserves the concurrent /model switch
        saved = await database.get_session_async(chat_id)
        self.assertEqual(saved["model"], "claude-opus-5-5-high")
        self.assertEqual(saved["base_model"], "claude-opus-5-5-high")


if __name__ == "__main__":
    unittest.main()
