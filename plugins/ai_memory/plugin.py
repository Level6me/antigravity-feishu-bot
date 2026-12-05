"""AI Memory Plugin for antigravity-feishu-bot."""

import asyncio
import re
from plugin_base import BasePlugin
from cards import CardBuilder
from database import get_profile_async, save_profile_async
from logger import log

_ADD_SUBCMD_RE = re.compile(r"^add(?:\s+([\s\S]*))?$", re.IGNORECASE)


class AIMemoryPlugin(BasePlugin):

    def initialize(self):
        log.info(f"[Plugin:{self.plugin_id}] AI Memory plugin initialized.")

    async def on_command(self, command: str, args: str, chat_id: str, message_id: str, session_data: dict) -> bool:
        if command.lower() in ("/memory", "/pref"):
            memories = list(await get_profile_async(chat_id))
            cleaned_args = (args or "").strip()
            notice = ""
            page = 1

            add_match = _ADD_SUBCMD_RE.match(cleaned_args) if cleaned_args else None
            if add_match is not None:
                mem_txt = (add_match.group(1) or "").strip()
                if not mem_txt:
                    await asyncio.get_running_loop().run_in_executor(
                        None,
                        lambda: self.send_reply_text(
                            message_id,
                            "❌ 请在 `/memory add` 后填写要保存的偏好内容（支持多行、不限字数）。",
                        ),
                    )
                    return True
                memories.append(mem_txt)
                await save_profile_async(chat_id, memories)
                page = max(1, (len(memories) + 9) // 10)
                notice = f"已通过指令保存新偏好（{len(mem_txt)} 字）"
            elif cleaned_args:
                notice = "提示：如需命令行直写超长偏好，请使用 `/memory add <内容>`"

            proj_summary = None
            try:
                from agent_memory import get_project_memory_summary, inspect_and_backfill_transcript
                import config
                proj_dir = (session_data or {}).get("project", "默认")
                conv_id = (session_data or {}).get("conversation", "")
                proj_summary = get_project_memory_summary(proj_dir, session_data=session_data)
                if conv_id:
                    tx_path = config.get_transcript_path(conv_id)
                    asyncio.get_running_loop().run_in_executor(
                        None,
                        lambda: inspect_and_backfill_transcript(
                            tx_path, project_dir=proj_dir, chat_id=chat_id, conv_id=conv_id
                        ),
                    )
            except Exception as e:
                log.warning(f"[Plugin:ai_memory] Failed to load project memory summary: {e}")
            card = CardBuilder.build_memory_card(
                memories, project_memory_summary=proj_summary, page=page, notice=notice
            )
            await asyncio.get_running_loop().run_in_executor(None, lambda: self.send_reply_card(message_id, card))
            return True
        return False

    async def on_before_ai(self, user_text: str, chat_id: str, session_data: dict) -> tuple[str, dict]:
        memories = await get_profile_async(chat_id)
        if memories:
            mem_str = " | ".join(memories)
            log.info(f"[Plugin:ai_memory] Auto-injecting {len(memories)} user memories into prompt.")
            session_data["memory_context"] = mem_str
        return user_text, session_data
