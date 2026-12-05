"""Tests for /memory multiline input expansion and /memory add CLI command."""

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from cards.memory import build_memory_card
from plugins.ai_memory.plugin import AIMemoryPlugin


def _find_elements_by_tag(node, tag):
    found = []
    if isinstance(node, dict):
        if node.get("tag") == tag:
            found.append(node)
        for v in node.values():
            found.extend(_find_elements_by_tag(v, tag))
    elif isinstance(node, list):
        for item in node:
            found.extend(_find_elements_by_tag(item, tag))
    return found


class TestMemoryInputAndAddCommand(unittest.TestCase):
    def test_memory_card_input_is_multiline_with_max_length_1000(self):
        card = build_memory_card([], show_add_form=True)
        self.assertEqual(card.get("schema"), "2.0")
        inputs = _find_elements_by_tag(card, "input")
        self.assertEqual(len(inputs), 1)
        inp = inputs[0]
        self.assertEqual(inp.get("name"), "memory_text")
        self.assertEqual(inp.get("input_type"), "multiline_text")
        self.assertEqual(inp.get("max_length"), 1000)
        self.assertEqual(inp.get("width"), "fill")
        self.assertTrue(inp.get("auto_resize"))
        self.assertGreaterEqual(inp.get("rows", 0), 3)

    def test_memory_card_truncates_very_long_item_preview_only(self):
        long_text = "这是一条超长偏好提示词" * 80  # 880 chars
        card = build_memory_card([long_text], show_add_form=False)
        mds = _find_elements_by_tag(card, "markdown")
        joined = "\n".join(str(m.get("content") or "") for m in mds)
        self.assertIn(f"共 {len(long_text)} 字", joined)
        self.assertNotIn(long_text, joined)

    def test_ai_memory_plugin_add_multiline_and_long_text(self):
        plugin = AIMemoryPlugin("ai_memory", {})
        plugin.send_reply_card = MagicMock()
        plugin.send_reply_text = MagicMock()
        stored = ["已有偏好"]
        long_prompt = "第一行规则\n第二行规则：" + ("规范细则" * 400)  # > 1600 chars

        async def _fake_get(_chat_id):
            return list(stored)

        async def _fake_save(_chat_id, items):
            stored[:] = list(items)

        with patch("plugins.ai_memory.plugin.get_profile_async", side_effect=_fake_get), \
             patch("plugins.ai_memory.plugin.save_profile_async", side_effect=_fake_save):
            handled = asyncio.run(
                plugin.on_command("/memory", f"add\n{long_prompt}", "chat_1", "msg_1", {})
            )

        self.assertTrue(handled)
        self.assertEqual(len(stored), 2)
        self.assertEqual(stored[1], long_prompt)
        plugin.send_reply_card.assert_called_once()
        plugin.send_reply_text.assert_not_called()

    def test_ai_memory_plugin_pref_alias_and_empty_add_validation(self):
        plugin = AIMemoryPlugin("ai_memory", {})
        plugin.send_reply_card = MagicMock()
        plugin.send_reply_text = MagicMock()

        with patch("plugins.ai_memory.plugin.get_profile_async", new=AsyncMock(return_value=[])), \
             patch("plugins.ai_memory.plugin.save_profile_async", new=AsyncMock()) as mock_save:
            handled = asyncio.run(
                plugin.on_command("/pref", "add   ", "chat_1", "msg_2", {})
            )

        self.assertTrue(handled)
        mock_save.assert_not_called()
        plugin.send_reply_text.assert_called_once()
        plugin.send_reply_card.assert_not_called()


if __name__ == "__main__":
    unittest.main()
