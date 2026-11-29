import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from cards import CardBuilder
from cards.common import format_elapsed_duration
from executor import _RE_CARD_THINK_ROTATION, _RE_CARD_TIMER_TICK


class TestElapsedDurationFormatting(unittest.TestCase):
    def test_format_elapsed_duration_boundaries(self):
        self.assertEqual(format_elapsed_duration(0), "0秒")
        self.assertEqual(format_elapsed_duration(45), "45秒")
        self.assertEqual(format_elapsed_duration(60), "1分钟")
        self.assertEqual(format_elapsed_duration(95), "1分35秒")
        self.assertEqual(format_elapsed_duration(3600), "1小时")
        self.assertEqual(format_elapsed_duration(3660), "1小时1分钟")
        self.assertEqual(format_elapsed_duration(3605), "1小时0分5秒")
        self.assertEqual(format_elapsed_duration(3665), "1小时1分5秒")
        self.assertEqual(format_elapsed_duration(7325), "2小时2分5秒")

    def test_indicator_and_pause_cards_use_human_duration(self):
        typing = CardBuilder.build_typing_indicator(user_text="排查性能", think_seconds=125)
        self.assertIn("已耗时 2分5秒", typing["elements"][0]["content"])

        planned = CardBuilder.build_tool_indicator(
            "读取 executor.py",
            "排查性能",
            think_seconds=3665,
            planned_steps=["定位问题", "修改代码", "运行测试"],
            current_step_idx=1,
        )
        self.assertIn("耗时 1小时1分5秒", planned["elements"][0]["content"])

        unplanned = CardBuilder.build_tool_indicator(
            "读取 executor.py",
            "排查性能",
            think_seconds=75,
            planned_steps=[],
        )
        # Fallback auto-synthesizes planned steps and still formats elapsed duration
        self.assertIn("1分15秒", unplanned["elements"][0]["content"])

        streaming = CardBuilder.build_streaming_indicator("正在输出正文", think_seconds=3600)
        self.assertIn("已耗时 1小时", streaming["elements"][0]["content"])

        stall_warn = CardBuilder.build_stall_warning_card("编译固件", think_seconds=3720, stall_seconds=185)
        self.assertIn("2小时", CardBuilder.build_stall_warning_card("x", think_seconds=7200, stall_seconds=60)["elements"][0]["content"])
        self.assertIn("1小时2分钟", stall_warn["elements"][0]["content"])
        self.assertIn("3分5秒", stall_warn["elements"][0]["content"])

        stall_err = CardBuilder.build_stall_error_card("编译固件", think_seconds=3600, stall_seconds=3605)
        self.assertIn("1小时0分5秒", stall_err["elements"][0]["content"])

        pause_card = CardBuilder.build_budget_pause_card(
            user_text="全量编译",
            reason="超时",
            elapsed_seconds=3665,
        )
        self.assertIn("耗时 1小时1分5秒", pause_card["elements"][0]["content"])

    def test_card_timer_tick_regex_normalizes_minutes_and_hours(self):
        samples = [
            CardBuilder.build_tool_indicator("读取文件", "任务", think_seconds=15, planned_steps=["步骤1", "步骤2"]),
            CardBuilder.build_tool_indicator("读取文件", "任务", think_seconds=95, planned_steps=["步骤1", "步骤2"]),
            CardBuilder.build_tool_indicator("读取文件", "任务", think_seconds=3600, planned_steps=["步骤1", "步骤2"]),
            CardBuilder.build_tool_indicator("读取文件", "任务", think_seconds=3665, planned_steps=["步骤1", "步骤2"]),
        ]
        sigs = [
            _RE_CARD_THINK_ROTATION.sub("<R>", _RE_CARD_TIMER_TICK.sub("<T>", str(c["elements"][:-1])))
            for c in samples
        ]
        self.assertEqual(len(set(sigs)), 1, f"Expected identical quiet signatures, got: {sigs}")


if __name__ == "__main__":
    unittest.main()
