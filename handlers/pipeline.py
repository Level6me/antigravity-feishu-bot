import os
import sys
import asyncio
import re

from database import (
    delete_pending_task_async,
    get_profile_async,
    get_session_async,
    save_pending_task_async,
    save_session_async,
)
from card_builder import CardBuilder
from lark_client import send_interactive_card_sdk, patch_interactive_card_sdk, set_emoji_sdk, delete_emoji_sdk
from executor import execute_antigravity
from logger import log
import config
import stats
import app_state
from handlers.media import (
    _process_image_message,
    _process_post_message,
    _process_link_message,
    _process_file_audio_media_message,
    _process_batch_media_message,
)

# Local aliases so extracted code that referenced globals still works after light rewrite
running_processes = app_state.running_processes
chat_queues = app_state.chat_queues
chat_workers = app_state.chat_workers


def get_recent_conversation_context(session_data: dict, max_chars: int = 600) -> str:
    """提取前一轮对话上下文（待办任务、AI提出的方案或最近交互），用于决策网关评估."""
    if not isinstance(session_data, dict):
        return ""
    # 1. 优先使用已持久化记录的上一轮 AI 输出摘要
    last_summary = session_data.get("last_ai_summary")
    if last_summary and isinstance(last_summary, str) and last_summary.strip():
        last_user = session_data.get("last_user_query", "")
        if last_user:
            return f"Previous User Request: {last_user[:150]}\nPrevious AI Response/Plan: {last_summary.strip()[:max_chars]}"
        return last_summary.strip()[:max_chars]

    # 2. 兜底从 transcript.jsonl 中快速读取最近的 PLANNER_RESPONSE
    conv_id = session_data.get("conversation")
    if not conv_id:
        return ""

    from config import get_transcript_path
    transcript_path = get_transcript_path(conv_id)
    if not os.path.exists(transcript_path):
        return ""

    try:
        import json
        file_size = os.path.getsize(transcript_path)
        with open(transcript_path, "rb") as bf:
            if file_size > 131072:
                bf.seek(file_size - 131072)
            tail_text = bf.read().decode("utf-8", errors="ignore")
        lines = tail_text.splitlines()
        for line in reversed(lines[-200:]):
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                if data.get("type") == "PLANNER_RESPONSE" and data.get("content"):
                    content = str(data["content"]).strip()
                    if content:
                        clean_content = re.sub(r'```.*?```', '[代码块]', content, flags=re.DOTALL)
                        clean_content = re.sub(r'[\r\n]+', ' ', clean_content).strip()
                        return clean_content[:max_chars]
            except Exception:
                continue
    except Exception as e:
        log.warning(f"[Pipeline] Failed to read recent transcript context: {e}")

    return ""


CREDENTIAL_SENSITIVE_PATTERN = re.compile(
    r'(?:密码|password|token|令牌|ghp_|ssh|端口|port|root|ip\s*[:：地址\d]|服务器|server|vps|nas|macmini)',
    re.IGNORECASE
)

BROAD_QUERY_PATTERN = re.compile(
    r'(?:所有服务器|全部服务器|服务器列表|备忘录|每台服务器|所有主机|全部主机|密码本|服务器密码|列出凭证|所有凭证|凭证列表|'
    r'所有笔记|全部笔记|笔记列表|笔记(?:里|中|内容|里面|写了|记录)|/notes?\b|随身记|记事本)',
    re.IGNORECASE
)


def extract_note_identifiers(note: str) -> list:
    """从一条凭证/服务器备忘录中提取出用于检索匹配的关键实体词、IP或域名."""
    identifiers = set()

    # 1. 提取 IPv4 地址
    ips = re.findall(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', note)
    for ip in ips:
        identifiers.add(ip.lower())

    # 2. 提取域名
    domains = re.findall(r'\b[a-zA-Z0-9.-]+\.(?:pw|com|cn|org|net|xyz|top|me|cc|io)\b', note)
    for d in domains:
        identifiers.add(d.lower())

    # 3. 常见知名品牌、主机类型与代码托管平台
    known_targets = [
        "搬瓦工", "腾讯云", "阿里云", "华为云", "百度云", "飞牛", "群晖",
        "macmini", "mac mini", "树莓派", "raspberry", "github", "gitlab", "gitee"
    ]
    note_lower = note.lower()
    for kt in known_targets:
        if kt in note_lower:
            identifiers.add(kt)
            if kt == "macmini":
                identifiers.add("mac mini")
            elif kt == "mac mini":
                identifiers.add("macmini")

    # 4. 提取 "...服务器" / "...主机" / "...nas" / "...令牌" 前缀中的关键词
    prefix_matches = re.findall(r'([\u4e00-\u9fa5a-zA-Z0-9]{2,12})(?:服务器|主机|nas|令牌|token)', note)
    for m in prefix_matches:
        identifiers.add(m.lower())
        for brand in ["腾讯云", "阿里云", "华为云"]:
            if brand in m:
                identifiers.add(brand)
                region = m.replace(brand, "")
                if len(region) >= 2:
                    identifiers.add(region)

    if "github" in note_lower or "ghp_" in note_lower:
        identifiers.add("github")
        identifiers.add("ghp_")

    return [i for i in identifiers if i]


def _build_turn_notes_block(
    raw_notes: list,
    query: str,
    context: str,
    already_injected_static: bool,
    is_lightweight_chat: bool = False,
    action_type: str = "",
) -> str:
    """Build the `/notes` prompt block for this turn without dropping regular notes on follow-up turns."""
    if not raw_notes:
        return ""

    if is_lightweight_chat and action_type == "casual_greeting" and not BROAD_QUERY_PATTERN.search(query or ""):
        return ""

    relevant_notes = filter_relevant_notes(raw_notes, query, context=context)
    if not relevant_notes:
        return ""

    if not already_injected_static and not is_lightweight_chat:
        notes_block = "\n".join(f"- {note}" for note in relevant_notes)
        return f"[User's Permanent Notes / 备忘录]\n{notes_block}\n\n"

    # Follow-up & lightweight turns retain non-sensitive permanent notes (preventing loss after compaction
    # or mid-conversation `/note add`) alongside JIT-matched credential notes, with a size guard.
    selected = []
    non_sensitive_chars = 0
    for note in relevant_notes:
        if CREDENTIAL_SENSITIVE_PATTERN.search(note):
            selected.append(note)
        elif non_sensitive_chars + len(note) <= 1500:
            selected.append(note)
            non_sensitive_chars += len(note)

    if not selected:
        return ""
    notes_block = "\n".join(f"- {note}" for note in selected)
    return f"[User's Relevant Notes]\n{notes_block}\n"


def filter_relevant_notes(notes: list, query: str, context: str = "") -> list:
    """
    JIT Credential & Note Injection (按需敏感凭证挂载):
    1. 非敏感的普通偏好/常规备忘：默认安全放行保留；
    2. 含有账号密码/SSH/IP/Token的高危凭证：
       - 当用户意图明确涉及该特定目标（如提及主机名、IP、域名、特定云厂商或Git推送等）时，才精准动态挂载对应凭证；
       - 若为泛化查询所有备忘录/服务器信息，全量挂载；
       - 本地常规工程、CSS调整、业务逻辑开发、闲聊问答，100% 屏蔽敏感凭证，杜绝隐私泄露与 Prompt 臃肿！
    """
    if not notes:
        return []

    combined_text = f"{query} {context}".lower()

    # 若用户明确查询全部凭证或备忘录清单
    if BROAD_QUERY_PATTERN.search(combined_text):
        return list(notes)

    filtered = []
    for note in notes:
        # 非敏感常规提醒，安全保留
        if not CREDENTIAL_SENSITIVE_PATTERN.search(note):
            filtered.append(note)
            continue

        # 敏感凭证：按需匹配
        identifiers = extract_note_identifiers(note)
        matched = False
        for ident in identifiers:
            if ident in combined_text:
                matched = True
                break

        # 对 github 令牌的额外友好语义匹配（用户说 push / 推送代码 / git 推送 时自动按需注入）
        if not matched and ("github" in note.lower() or "ghp_" in note.lower()):
            if any(k in combined_text for k in ["git push", "push代码", "推送代码", "推送到远程", "提交到远程", "push 到"]):
                matched = True

        if matched:
            filtered.append(note)

    return filtered


_pipeline_bg_tasks = set()


def _track_bg_task(task: asyncio.Task) -> asyncio.Task:
    _pipeline_bg_tasks.add(task)
    def _done(t: asyncio.Task):
        _pipeline_bg_tasks.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc:
                log.warning(f"[Pipeline] Background task failed: {exc}")
    task.add_done_callback(_done)
    return task


async def process_chat_queue(chat_id):
    queue = chat_queues.get(chat_id)
    if queue is None:
        chat_workers.pop(chat_id, None)
        return
    current_worker = asyncio.current_task()
    was_cancelled = False
    try:
        while not queue.empty():
            task = await queue.get()
            done_evt = task.pop("_done_event", None)
            task_done_cleanly = False
            try:
                await _process_single_task(chat_id, task)
                stats.record_success()
                task_done_cleanly = True
            except asyncio.CancelledError:
                # 收到取消异常（如服务重启或被中断），不删除 pending_task，保留在数据库中供重启后 restore 恢复
                was_cancelled = True
                raise
            except Exception as e:
                stats.record_failure()
                log.error(f"Error processing queued task for {chat_id}: {e}")
                task_done_cleanly = True
            finally:
                queue.task_done()
                if isinstance(done_evt, asyncio.Event):
                    done_evt.set()
                if task_done_cleanly:
                    created_at = task.get("created_at")
                    if created_at:
                        await delete_pending_task_async(chat_id, created_at)
    except asyncio.CancelledError:
        was_cancelled = True
        log.info(f"Chat worker for {chat_id} was cancelled")
        try:
            from plugin_manager import plugin_manager
            await plugin_manager.dispatch_task_stop(chat_id)
        except Exception as e:
            log.error(f"Error dispatching task stop on worker cancellation: {e}")
    finally:
        if chat_workers.get(chat_id) is current_worker:
            chat_workers.pop(chat_id, None)
        q = chat_queues.get(chat_id)
        if q is not None:
            if q.empty():
                chat_queues.pop(chat_id, None)
            elif not was_cancelled and (chat_id not in chat_workers or chat_workers[chat_id].done()):
                # 二次防竞态兜底：若退出瞬间有新任务刚入队且无活跃 worker，立即自动续接消费
                chat_workers[chat_id] = asyncio.create_task(process_chat_queue(chat_id))


async def _finalize_fastpath_turn(message_id: str, chat_id: str, session_data: dict, is_error: bool = False, result_text: str = ""):
    """Finalizes a FastPath turn by notifying plugins (stopping buzzer/LED thinking state),
    marking the Feishu message as DONE, and releasing any pending state."""
    try:
        from plugin_manager import plugin_manager
        if is_error:
            session_data["last_execution_error"] = True
            await plugin_manager.dispatch_after_ai(result_text or "❌ 操作执行失败", chat_id, session_data)
        else:
            session_data["last_execution_error"] = False
            await plugin_manager.dispatch_after_ai(result_text or "已完成操作", chat_id, session_data)
    except Exception as e:
        log.warning(f"[Pipeline] FastPath dispatch_after_ai error: {e}")

    try:
        from database import save_session_async
        await save_session_async(chat_id, session_data)
    except Exception as e:
        log.debug(f"[Pipeline] FastPath save_session_async error: {e}")

    try:
        if is_error:
            await set_emoji(message_id, "CrossMark")
        else:
            await set_emoji(message_id, "DONE")
    except Exception as e:
        log.debug(f"[Pipeline] FastPath set_emoji error: {e}")


async def _process_single_task(chat_id, task):
    message_id = task["message_id"]
    message_type = task["message_type"]
    content_json = task["content_json"]
    content_raw = task["content_raw"]
    raw_text = task["raw_text"]
    
    loop = asyncio.get_running_loop()
    session_data = await get_session_async(chat_id)
    
    # 首次部署成功后的欢迎引导消息推送
    if not session_data.get("welcome_sent"):
        session_data["welcome_sent"] = True
        await save_session_async(chat_id, session_data)
        welcome_card = CardBuilder.build_welcome_card()
        await loop.run_in_executor(None, lambda: send_interactive_card_sdk(message_id, welcome_card))
        
    downloaded_file_name = None
    download_success = True
    bot_reply_msg_id = task.get("bot_reply_msg_id")
    is_resumed = bool(task.get("resumed"))

    if message_type == "text":
        user_text = raw_text
    elif message_type == "image":
        if is_resumed:
            user_text = raw_text
        else:
            user_text, downloaded_file_name, download_success, bot_reply_msg_id = await _process_image_message(loop, message_id, content_json, content_raw)
    elif message_type == "post":
        if is_resumed:
            user_text = raw_text
        else:
            user_text, downloaded_file_name, download_success, bot_reply_msg_id = await _process_post_message(loop, message_id, content_json)
    elif message_type == "link":
        if is_resumed:
            user_text = raw_text
        else:
            user_text, downloaded_file_name, download_success, bot_reply_msg_id = await _process_link_message(content_json)
    elif message_type in ["file", "audio", "media"]:
        if is_resumed:
            user_text = raw_text
        else:
            user_text, downloaded_file_name, download_success, bot_reply_msg_id = await _process_file_audio_media_message(loop, message_id, message_type, content_json)
    elif message_type == "batch_media":
        if is_resumed:
            user_text = raw_text
        else:
            user_text, downloaded_file_name, download_success, bot_reply_msg_id = await _process_batch_media_message(loop, message_id, content_json)
    else:
        user_text = f"[暂不支持的消息类型: {message_type}]"

    if not user_text:
        return

    # 会话轮次隔离守卫：仅当由受控内部卡片回调签发 `_trusted_internal_resume` 或一次性内存标记时才继承本轮高危授权；
    # 严禁仅凭用户输入文本前缀 `[AUTO_RESUME_AFTER_L3_APPROVAL]` / `[CONTINUE_PAUSED_TASK]` 放行，杜绝伪造前缀绕过门禁！
    _popped_l3_resume_flag = bool(session_data.pop("_is_authorized_l3_resume", False))
    _trusted_task_resume = bool(task.pop("_trusted_internal_resume", False))
    is_authorized_resume = _trusted_task_resume or _popped_l3_resume_flag
    if not is_authorized_resume:
        session_data.pop("_l3_authorize_all_turn", None)

    # 0. 插件前置输入拦截与预处理 (Hook: on_before_ai)
    # 优先拦截处理处于交互式等待状态的输入 (如配置网关 URL、Token 等)，杜绝无谓的 Jev 认知网关冷启动与 FastPath 串扰
    from plugin_manager import plugin_manager
    user_text, session_data = await plugin_manager.dispatch_before_ai(user_text, chat_id, session_data)
    if not user_text or not user_text.strip():
        log.info(f"Message in chat {chat_id} was intercepted and consumed by plugin hook. Skipping AI execution.")
        await _finalize_fastpath_turn(message_id, chat_id, session_data, is_error=False, result_text="已由插件前置拦截处理。")
        return

    # 🚀 极致性能优化：首张思考卡片下发 (~150ms) 与 System One / HMDM 认知路由评估 (~450ms) 全并行并发 (asyncio.gather)，
    # 消除串行等待带来的额外 TTFT 损耗！
    is_voice_message = bool(
        task.get("message_type") == "audio" or
        task.get("is_voice_message")
    )
    from system_one_gate import evaluate_message_gate, infer_effort_from_model, evaluate_adaptive_tier, resolve_adaptive_model

    recent_context = get_recent_conversation_context(session_data)

    # Use HMDM (<0.3ms) to predict effort before prewarming so we don't spawn and immediately kill a mismatched process
    prewarmed_model = session_data.get("model", "Default")
    prewarmed_effort = infer_effort_from_model(prewarmed_model, session_data.get("reasoning_effort", "medium"))
    try:
        from math_decision_model import math_decision_engine
        local_preview = math_decision_engine.evaluate_decision(
            chat_id, user_text, remote_jev_data=None, update_state=False
        )
        if getattr(config, "TYPESAFE_AUTO_MODE", True) and local_preview.effort_tier:
            base_m = session_data.get("base_model") or session_data.get("model", "Default")
            prewarmed_model = resolve_adaptive_model(
                base_m, local_preview.effort_tier, complexity_score=local_preview.complexity_index
            )
            prewarmed_effort = infer_effort_from_model(prewarmed_model, local_preview.effort_tier.lower())
    except Exception:
        pass

    async def _send_early_card_coro():
        nonlocal bot_reply_msg_id
        if bot_reply_msg_id or is_resumed:
            return
        resumed_prog = session_data.get("_resumed_task_progress") or {}
        if resumed_prog and (resumed_prog.get("planned_steps") or resumed_prog.get("completed_steps")):
            init_card = CardBuilder.build_tool_indicator(
                "继续推进剩余步骤",
                resumed_prog.get("user_text") or user_text,
                downloaded_file_name,
                download_success,
                int(resumed_prog.get("elapsed_seconds") or 0),
                completed_steps=list(resumed_prog.get("completed_steps") or []),
                planned_steps=list(resumed_prog.get("planned_steps") or []),
                current_step_idx=int(resumed_prog.get("current_plan_idx") or 0),
                min_pct=int(resumed_prog.get("max_progress_pct") or 0),
            )
        else:
            init_card = CardBuilder.build_typing_indicator(
                downloaded_file_name,
                download_success,
                user_text,
                think_seconds=int(resumed_prog.get("elapsed_seconds") or 0),
                is_voice=is_voice_message,
            )
        try:
            from lark_client import CardKitStreamController
            if (
                CardKitStreamController.can_attempt()
                and not hasattr(send_interactive_card_sdk, "_mock_name")
                and not hasattr(patch_interactive_card_sdk, "_mock_name")
            ):
                ck_ctrl = CardKitStreamController(message_id=message_id, chat_id=chat_id)
                ck_msg_id = await ck_ctrl.create_and_send(init_card)
                if ck_msg_id:
                    bot_reply_msg_id = ck_msg_id
                    task["_cardkit_ctrl"] = ck_ctrl
            if not bot_reply_msg_id:
                bot_reply_msg_id = await app_state.run_feishu_sync(
                    loop, lambda: send_interactive_card_sdk(message_id, init_card)
                )
            if bot_reply_msg_id:
                task["bot_reply_msg_id"] = bot_reply_msg_id
                persist_copy = {k: v for k, v in task.items() if k != "_cardkit_ctrl"}
                await save_pending_task_async(chat_id, persist_copy)
        except Exception as e:
            log.warning(f"[Pipeline] Failed to send early typing card for chat {chat_id}: {e}")

    async def _eval_gate_coro():
        try:
            return await evaluate_message_gate(
                user_text,
                context=recent_context,
                chat_id=chat_id,
                trusted_internal_resume=is_authorized_resume,
            )
        except TypeError:
            return await evaluate_message_gate(user_text, context=recent_context, chat_id=chat_id)

    _, decision = await asyncio.gather(_send_early_card_coro(), _eval_gate_coro())
    was_local_fast_path = bool(decision.raw_answers.get("fast_path"))
    if not decision.is_fallback:
        session_data["typesafe_decision_count"] = 1
    else:
        session_data["typesafe_decision_count"] = 0

    # 纯语义 + HMDM 连续数理模型判定自适应思考层级
    adaptive_tier = evaluate_adaptive_tier(decision)

    if adaptive_tier:
        _had_base_model = "base_model" in session_data
        _orig_model_before_turn = session_data.get("base_model") or session_data.get("model", "")
        _orig_effort_before_turn = session_data.get("reasoning_effort", "medium")
        session_data["typesafe_adaptive_tier"] = adaptive_tier
        base_model = _orig_model_before_turn
        session_data["base_model"] = base_model
        session_data["_ephemeral_adaptive_active"] = True
        session_data["_ephemeral_base_model"] = base_model
        session_data["_ephemeral_base_effort"] = _orig_effort_before_turn
        session_data["_ephemeral_had_base_model"] = _had_base_model
        session_data["model"] = resolve_adaptive_model(
            base_model, adaptive_tier, complexity_score=decision.complexity_score
        )
        session_data["reasoning_effort"] = infer_effort_from_model(
            session_data["model"], adaptive_tier.lower()
        )
    else:
        session_data.pop("_ephemeral_adaptive_active", None)
        session_data.pop("_ephemeral_base_model", None)
        session_data.pop("_ephemeral_base_effort", None)
        session_data.pop("_ephemeral_had_base_model", None)
        session_data.pop("typesafe_adaptive_tier", None)
        if "base_model" in session_data:
            session_data["model"] = session_data["base_model"]
        
        # 兼容处理：若用户显式指定了带档位的模型名（如 -high / -low / -medium / -xhigh），提取对应 effort，避免 CLI 参数冲突报错
        cur_m = session_data.get("model", "")
        session_data["reasoning_effort"] = infer_effort_from_model(cur_m, session_data.get("reasoning_effort", "medium"))

    selected_model = session_data.get("model", "Default")
    selected_effort = (
        infer_effort_from_model(selected_model, adaptive_tier.lower())
        if adaptive_tier in ("Low", "Medium", "High", "XHigh")
        else infer_effort_from_model(selected_model, session_data.get("reasoning_effort", "medium"))
    )
    session_data["reasoning_effort"] = selected_effort
    needs_selected_prewarm = (
        selected_model != prewarmed_model or selected_effort != prewarmed_effort
    )

    log.info(
        "[Adaptive Routing] source=%s action=%s operation=%s complexity=%.2f "
        "confidence=%.2f tier=%s model=%s effort=%s latency_ms=%.1f",
        "local-fast-path" if was_local_fast_path else ("fallback" if decision.is_fallback else "jev"),
        decision.action_type,
        decision.is_operation,
        decision.complexity_score,
        decision.intent_confidence,
        adaptive_tier or "disabled",
        session_data.get("model", ""),
        session_data.get("reasoning_effort", "medium"),
        decision.latency_ms,
    )

    session_data["bot_reply_msg_id"] = bot_reply_msg_id

    # 1. 安全沙箱门禁拦截（基于 TypeSafe Noul 概率评判与置信度兜底；仅豁免经调用栈验证的内部续跑消息）
    _popped_internal_resume = bool(session_data.pop("_is_authorized_l3_resume", False))
    is_internal_resume = is_authorized_resume or _popped_internal_resume
    if decision.is_dangerous and not is_internal_resume:
        log.warning(f"[Security] Intercepted dangerous request: '{user_text}' (prob={decision.danger_prob:.2f})")
        warn_card = CardBuilder.build_security_warning(user_text)
        _ck_early = task.get("_cardkit_ctrl")
        if _ck_early and getattr(_ck_early, "active", False):
            if not await _ck_early.finalize(warn_card):
                await loop.run_in_executor(None, lambda: send_interactive_card_sdk(message_id, warn_card))
        elif bot_reply_msg_id:
            await app_state.run_feishu_sync(loop, lambda: patch_interactive_card_sdk(bot_reply_msg_id, warn_card))
        else:
            await loop.run_in_executor(None, lambda: send_interactive_card_sdk(message_id, warn_card))
        await _finalize_fastpath_turn(message_id, chat_id, session_data, is_error=True, result_text="⚠️ 安全沙箱门禁拦截危险请求")
        return

    # 2. 插件极速直达通道 (Fast-Path / 零模型冷启动延迟)
    # 保护机制：若用户请求包含代码审查、方案探讨、排错分析或系统改造诉求，绝不走静态插件早退，交由主 Agent 深度处理
    _is_eng_or_analysis = bool(
        re.search(
            r"(?:代码|逻辑|方案|优化|修复|排查|审查|分析|为什么|怎么会|有什么好|系统|架构|重构|bug|报错|异常|\.py\b)",
            user_text,
            re.IGNORECASE,
        )
    )
    typesafe_keywords = ["typesafe", "type_safe", "s1", "system1", "system 1", "system one", "决策网关", "直觉决策"]
    user_text_lower = user_text.lower()
    is_explicit_typesafe = any(kw in user_text_lower for kw in typesafe_keywords)
    if (
        decision.intent == "typesafe_status"
        and decision.intent_confidence >= 0.65
        and is_explicit_typesafe
        and not _is_eng_or_analysis
    ):
        log.info(f"[TypeSafe FastPath] Direct dispatch typesafe config inquiry for chat {chat_id}")
        from system_one_gate import get_typesafe_config_state, test_typesafe_connectivity
        cfg = get_typesafe_config_state()
        res = await test_typesafe_connectivity()
        ts_card = CardBuilder.build_typesafe_config_card(
            api_key=cfg["api_key"],
            enabled=cfg["enabled"],
            model=cfg["model"],
            base_url=cfg["base_url"],
            test_result=res,
            tier=cfg.get("tier"),
            auto_mode=cfg.get("auto_mode"),
        )
        _ck_ts = task.get("_cardkit_ctrl")
        if _ck_ts and getattr(_ck_ts, "active", False):
            if not await _ck_ts.finalize(ts_card):
                await loop.run_in_executor(None, lambda: send_interactive_card_sdk(message_id, ts_card))
        elif bot_reply_msg_id:
            await app_state.run_feishu_sync(loop, lambda: patch_interactive_card_sdk(bot_reply_msg_id, ts_card))
        else:
            await loop.run_in_executor(None, lambda: send_interactive_card_sdk(message_id, ts_card))
        await _finalize_fastpath_turn(message_id, chat_id, session_data, is_error=False, result_text="已展示决策网关配置看板。")
        return

    elif (
        decision.intent == "server_health"
        and decision.intent_confidence >= 0.70
        and not _is_eng_or_analysis
        and decision.complexity_score < 1.15
    ):
        health_plugin = plugin_manager.plugins.get("server_health")
        if health_plugin and health_plugin.enabled:
            log.info(f"[TypeSafe FastPath] Direct dispatch to server_health plugin for chat {chat_id}")
            handled = await health_plugin.on_command("/health", "", chat_id, message_id, session_data)
            if handled:
                await _finalize_fastpath_turn(message_id, chat_id, session_data, is_error=False, result_text="已查询服务器健康状态。")
                return

    elif decision.intent == "notes" and decision.intent_confidence >= 0.75 and not _is_eng_or_analysis:
        notes_plugin = plugin_manager.plugins.get("notes_manager")
        if notes_plugin and notes_plugin.enabled:
            # 判断是查看备忘还是显式新增备忘
            is_view_notes = any(kw in user_text for kw in ["查看", "列出", "显示", "所有备忘", "所有笔记", "查备忘", "查笔记"])
            is_explicit_add_note = bool(
                re.match(r"^(?:请帮我|帮我|请)?(?:记录|记一下|记下|添加|新增|写下|存一下)(?:一条)?(?:备忘|笔记|待办)", user_text.strip())
            )
            if is_view_notes:
                log.info(f"[TypeSafe FastPath] Direct dispatch note listing to notes_manager for chat {chat_id}")
                handled = await notes_plugin.on_command("/notes", "", chat_id, message_id, session_data)
                if handled:
                    await _finalize_fastpath_turn(message_id, chat_id, session_data, is_error=False, result_text="已为您列出备忘录。")
                    return
            elif is_explicit_add_note:
                # 提取笔记文本
                cleaned_note = re.sub(r'^(请帮我|帮我|请)?(记录|记一下|记下|添加|新增|写下|存一下)?(一条)?(备忘|笔记|待办)?[:：\s]*', '', user_text).strip()
                if cleaned_note:
                    log.info(f"[TypeSafe FastPath] Direct dispatch add note to notes_manager for chat {chat_id}")
                    handled = await notes_plugin.on_command("/note", f"add {cleaned_note}", chat_id, message_id, session_data)
                    if handled:
                        await _finalize_fastpath_turn(message_id, chat_id, session_data, is_error=False, result_text=f"已成功记录备忘：{cleaned_note}")
                        return

    elif decision.intent == "cron" and decision.intent_confidence >= 0.75 and not _is_eng_or_analysis:
        cron_plugin = plugin_manager.plugins.get("cron_scheduler")
        if cron_plugin and cron_plugin.enabled:
            try:
                from plugins.cron_scheduler.scheduler import parse_schedule_intent
                if parse_schedule_intent(user_text):
                    log.info(f"[TypeSafe FastPath] Direct dispatch schedule intent to cron_scheduler for chat {chat_id}")
                    handled = await cron_plugin.on_command("/cron", user_text, chat_id, message_id, session_data)
                    if handled:
                        await _finalize_fastpath_turn(message_id, chat_id, session_data, is_error=False, result_text="已成功添加定时计划任务。")
                        return
            except Exception as e:
                log.warning(f"[TypeSafe FastPath] Failed to parse schedule intent: {e}")

    elif decision.intent == "smart_home" and decision.intent_confidence >= 0.70:
        ha_plugin = plugin_manager.plugins.get("home_assistant")
        if ha_plugin and ha_plugin.enabled and getattr(ha_plugin, "is_jev_enabled", lambda: True)():
            log.info(f"[TypeSafe FastPath] Direct dispatch smart_home to Home Assistant plugin for chat {chat_id}")
            try:
                handled = await ha_plugin.handle_nlp_intent(user_text, chat_id, message_id, session_data, bot_reply_msg_id=bot_reply_msg_id)
                if handled:
                    action_msg = getattr(ha_plugin, "last_action_msg", None) or "已为您完成智能家居操作。"
                    await _finalize_fastpath_turn(message_id, chat_id, session_data, is_error=False, result_text=action_msg)
                    return
            except Exception as e:
                log.warning(f"[TypeSafe FastPath] Home Assistant dispatch failed: {e}")

    # Plugin fast paths above do not need an agent process.
    # Scheme C: 0ms pre-flight circuit breaker — only auto-switches when AUTO_FALLBACK_ON_CAPACITY_ERROR is explicitly enabled.
    # By default (AUTO_FALLBACK_ON_CAPACITY_ERROR=False), we respect the user's selected model and pop up an interactive choice card if 503 occurs.
    try:
        if getattr(config, "AUTO_FALLBACK_ON_CAPACITY_ERROR", False) and selected_model:
            from utils.model_health import is_model_circuit_open, pick_healthy_fallback_model
            if is_model_circuit_open(selected_model):
                fallback_model = pick_healthy_fallback_model(selected_model, preferred_tier=selected_effort)
                if fallback_model and fallback_model != selected_model:
                    old_congested_model = selected_model
                    selected_model = fallback_model
                    selected_effort = infer_effort_from_model(fallback_model, selected_effort)
                    session_data["model"] = fallback_model
                    session_data["base_model"] = fallback_model
                    session_data["reasoning_effort"] = selected_effort
                    session_data["_capacity_fallback_notice"] = (
                        f"⚡ 检测到原模型 `{old_congested_model}` 当前处于 503 算力拥堵熔断期，"
                        f"已 0 秒自动无感切换至 **`{fallback_model}`** 执行。"
                    )
                    try:
                        from agent_memory import relay_conversation_for_model_switch
                        relay_conversation_for_model_switch(
                            chat_id=chat_id,
                            session_data=session_data,
                            new_model=fallback_model,
                            old_model=old_congested_model,
                            project_dir=session_data.get("project", "默认"),
                        )
                    except Exception as _r_err:
                        log.warning(f"[ModelHealth] Pre-flight fallback relay failed: {_r_err}")
                    await save_session_async(chat_id, session_data)
                    try:
                        from session_pool import session_pool
                        await session_pool.reset_session(chat_id)
                    except Exception:
                        pass
                    log.warning(
                        f"[ModelHealth] Pre-flight circuit-breaker auto-fallback for chat {chat_id}: "
                        f"{old_congested_model} -> {fallback_model}"
                    )
    except Exception as cb_err:
        log.warning(f"[Pipeline] Pre-flight model circuit-breaker check failed: {cb_err}")

    # Before prewarming the agent session, inspect the current conversation's compaction health
    # and perform Proactive Session Relay (`无感会话接力`) if checkpoints >= 3 or summary was corrupted.
    relay_handoff_context = ""
    try:
        from agent_memory import (
            check_and_prepare_session_relay,
            classify_task_scope_and_budget,
            recall_for_turn,
            write_turn_contract,
        )
        from hooks.agy_hooks import ensure_agy_hooks_installed
        proj_dir_for_hooks = session_data.get("project", "默认")
        valid_proj_for_hooks = (
            proj_dir_for_hooks
            if (proj_dir_for_hooks and proj_dir_for_hooks not in ("默认", "Default") and os.path.isdir(proj_dir_for_hooks))
            else config.BASE_DIR
        )
        ensured_dirs = getattr(app_state, "_agy_hooks_ensured_dirs", None)
        if ensured_dirs is None:
            ensured_dirs = set()
            app_state._agy_hooks_ensured_dirs = ensured_dirs
        def _sync_relay_and_hooks():
            if valid_proj_for_hooks not in ensured_dirs:
                ensure_agy_hooks_installed(workspace_dir=valid_proj_for_hooks)
                ensured_dirs.add(valid_proj_for_hooks)
            return check_and_prepare_session_relay(
                chat_id,
                session_data,
                project_dir=session_data.get("project", "默认"),
                current_model=selected_model,
            )

        relay_res = await loop.run_in_executor(None, _sync_relay_and_hooks)
        if relay_res.get("relayed"):
            relay_handoff_context = relay_res.get("handoff_context", "")
            await save_session_async(chat_id, session_data)
            try:
                from session_pool import session_pool
                await session_pool.reset_session(chat_id)
            except Exception:
                pass
        elif session_data.get("_relay_handoff_context"):
            relay_handoff_context = session_data.get("_relay_handoff_context", "")

        # Optional auto-pull from linked Antigravity Desktop conversation (append cleanly even if CLI relay fired)
        if (
            session_data.get("desktop_auto_pull")
            and isinstance(session_data.get("desktop_handoff"), dict)
            and session_data["desktop_handoff"].get("desktop_conv_id")
        ):
            from utils.desktop_bridge import pull_from_desktop
            pull_res = await loop.run_in_executor(
                None,
                lambda: pull_from_desktop(chat_id, session_data, only_if_newer=True),
            )
            if pull_res.get("has_updates") and pull_res.get("handoff_context"):
                if relay_handoff_context:
                    relay_handoff_context = f"{relay_handoff_context}\n\n{pull_res['handoff_context']}"
                else:
                    relay_handoff_context = pull_res["handoff_context"]
                await save_session_async(chat_id, session_data)
    except Exception as e:
        log.warning(f"[Pipeline] Proactive session relay check failed: {e}")

    # For model-backed requests, warm the exact selected model/effort before prompt construction.
    # Keep conv_id_to_resume aligned with executor.py so resumed tasks never overwrite an active conversation_id with an empty session!
    try:
        from session_pool import session_pool
        proj_val = session_data.get("project")
        cwd_dir = proj_val if (proj_val and os.path.isdir(proj_val) and proj_val not in ["默认", "Default"]) else None
        conv_id_to_resume = session_data.get("conversation", "")
        _track_bg_task(
            asyncio.create_task(
                session_pool.prewarm(
                    chat_id, selected_model, cwd_dir,
                    conversation_id=conv_id_to_resume, effort=selected_effort
                )
            )
        )
    except Exception as e:
        log.warning(f"[Pipeline] Selected-effort prewarm failed to schedule: {e}")

    # 3. 插件 on_before_ai 钩子已在流程入口处优先执行完毕 (跳过重复调用)

    # 4. 智能意图路由与人机交互规范 (严格贯彻：区分提问与命令 + 正交任务规划协议 + 任务范围契约)
    # 提问/咨询：纯文本高效解答，不无端调用工具
    # 命令/操作（包含 Medium 与 High 档位）：统一注入 [TASK_PLAN] 3~4 步规划协议并自主调用工具执行到底！
    is_pure_non_op_chat = (
        decision.action_type in ("casual_greeting", "informational_inquiry")
        and not decision.is_operation
        and not decision.needs_terminal
        and not getattr(decision, "needs_task_plan", False)
    )
    is_complex_agent = (
        session_data.get("mode") == "agent"
        or adaptive_tier in ("Medium", "High")
        or getattr(decision, "needs_task_plan", False)
        or decision.is_operation
        or decision.needs_terminal
    ) and not is_pure_non_op_chat
    if not adaptive_tier:  # Preserve the legacy behavior when auto mode is off.
        is_complex_agent = is_complex_agent or (
            decision.is_operation
            or (decision.action_type == "execute_task" and decision.complexity_score >= 0.25)
            or (decision.needs_terminal and decision.complexity_score >= 0.4)
            or decision.intent in ("server_health", "cron", "notes")
            or decision.complexity_score >= 0.6
        )
    session_data["needs_task_plan"] = bool(is_complex_agent)

    # Inject protocol into prompt
    current_proj = session_data.get("project", "默认")

    # Classify orthogonal Task Scope & Step/Time Budget (`inspect` | `advise` | `modify` | `execute_device` | `deploy`)
    scope_info = {"scope": "modify", "max_steps": 35, "max_seconds": 600, "boundary_directive": ""}
    try:
        from agent_memory import classify_task_scope_and_budget, write_turn_contract
        scope_info = classify_task_scope_and_budget(
            user_text,
            tier=adaptive_tier or "Medium",
            is_operation=bool(decision.is_operation or decision.needs_terminal),
            is_continuation=bool(task.get("is_continuation")),
        )
        session_data["_active_turn_scope"] = scope_info
        write_turn_contract(
            chat_id=chat_id,
            project_dir=current_proj,
            user_request=user_text,
            scope_info=scope_info,
            conv_id=session_data.get("conversation", ""),
            attempt=1,
        )
    except Exception as e:
        log.warning(f"[Pipeline] Scope classification / contract write failed: {e}")
    
    # 极速轻量模式判定：非操作、无需终端、且属于日常寒暄/致谢/身份咨询或超低复杂度问答
    is_lightweight_chat = (
        not decision.is_operation
        and not decision.needs_terminal
        and not is_complex_agent
        and (
            session_data.get("typesafe_adaptive_tier") == "Low"
        )
        and session_data.get("mode") != "agent"
    )

    if is_lightweight_chat:
        # 极速轻量模式：剥离厚重的工程上下文、代码工具定义与服务器备忘录，实现毫秒级闲聊响应
        system_instruction = (
            "[System Rule: MUST ALWAYS communicate, reply, explain, and write responses in Simplified Chinese (简体中文). "
            "Any English text in the response must be limited to code syntax or technical names only. "
            "Absolute directive: NEVER output internal chain-of-thought, reasoning steps, planning commentary, or English preambles. "
            "Output ONLY your final answer directly in Simplified Chinese.]\n\n"
            "[Role: A friendly, concise and warm AI assistant. Reply naturally and warmly in 1-2 natural sentences without calling tools or explaining technical rules.]\n\n"
            "[System One Adaptive Reasoning: LOW]\n"
            "当前任务判定为轻量日常问答或闲聊，请以极简快速思考直接给出精炼回答，避免冗长思考与过度分析。\n\n"
        )
        if task.get("message_type") == "audio" or task.get("is_voice_message"):
            system_instruction += (
                "[Voice Interaction Directive / 语音交互规范]\n"
                "用户正在通过飞书原生语音与你对话，请遵循口语化表达，语言自然亲切、凝练生动。\n\n"
            )
        notes_section = _build_turn_notes_block(
            session_data.get("notes", []),
            user_text,
            recent_context,
            already_injected_static=True,
            is_lightweight_chat=True,
            action_type=getattr(decision, "action_type", ""),
        )
        if notes_section:
            system_instruction += notes_section
        if relay_handoff_context:
            system_instruction += f"{relay_handoff_context.strip()}\n\n"
            session_data.pop("_relay_handoff_context", None)
    else:
        active_conv_id = session_data.get("conversation", "")
        already_injected_static = bool(
            active_conv_id
            and session_data.get("_sys_prompt_injected_conv") == active_conv_id
            and session_data.get("_sys_prompt_injected_proj") == current_proj
            and not is_resumed
        )

        t_scope = scope_info.get("scope", "modify")
        t_steps = scope_info.get("max_steps", 35)
        t_mins = max(1, int(scope_info.get("max_seconds", 600)) // 60)
        boundary_dir = scope_info.get("boundary_directive", "")

        send_script_path = os.path.join(config.BASE_DIR, "send_to_feishu.py")
        python_bin = sys.executable or "python3"
        is_internal_resume_turn = bool(
            is_resumed
            or task.get("trusted_internal_resume")
            or (user_text or "").lstrip().startswith(("[AUTO_RESUME_AFTER_L3_APPROVAL]", "[CONTINUE_PAUSED_TASK]"))
        )

        if already_injected_static:
            # 同会话后续轮次：采用超精简契约头 (<280B)，消除重复头部引发的上下文滚雪球膨胀与压缩触发
            system_instruction = (
                f"[S1 scope={t_scope} tier={adaptive_tier or 'Medium'} budget={t_steps}步/{t_mins}m | Proj: {current_proj} | 仅用简体中文回复，禁输出思考过程；后台任务等待时亦禁用英文过渡语；命令必加timeout；禁重启main.py；禁明文打印密钥]\n"
                f"[Feishu File Rule: 主动发文件运行 `{python_bin} {send_script_path} \"<绝对路径>\" {chat_id}` 或用 `📎 [文件名](/绝对路径)`；普通代码引用勿加 📎/📄]\n"
            )
            if boundary_dir:
                system_instruction += f"[{boundary_dir}]\n"
            if task.get("message_type") == "audio" or task.get("is_voice_message"):
                system_instruction += "[Voice Interaction: 请用自然亲切的口语化中文精炼回复，避免长代码块。]\n"
            if is_complex_agent and not is_internal_resume_turn:
                system_instruction += (
                    "[TASK_PLAN Rule: 若需调用工具，首行先输出 `[TASK_PLAN] 步骤1 | 步骤2 | ... [/TASK_PLAN]`（按任务复杂度自适应规划 3~8 步，复杂任务可细化至 6~8 步）并立即执行；纯文本问答严禁输出此标签。]\n"
                )
        else:
            session_data["_sys_prompt_injected_proj"] = current_proj
            session_data["_sys_prompt_pending_mark"] = True

            # 若工作区已配置原生 `.agents/rules/feishu-bot-core.md` 且开启精简模式，
            # 由 agy 原生 Rules 承接静态语言/文件/安全护栏，首轮仅注入动态上下文与任务规划指令，大幅省 Token
            native_core_rule_path = (
                os.path.join(current_proj, ".agents", "rules", "feishu-bot-core.md")
                if (current_proj and os.path.isdir(current_proj))
                else ""
            )
            has_native_core_rule = bool(
                getattr(config, "USE_NATIVE_RULES_SLIM_PROMPT", True)
                and native_core_rule_path
                and os.path.isfile(native_core_rule_path)
            )

            if has_native_core_rule:
                system_instruction = (
                    f"[System Active Project Context]\n- Current active project workspace path is: {current_proj}\n"
                    f"- Feishu active file delivery CLI: `{python_bin} {send_script_path} \"<文件绝对路径>\" {chat_id}`\n"
                    f"- Native rules loaded from `.agents/rules/feishu-bot-core.md`.\n\n"
                )
            else:
                system_instruction = (
                    "[System Rule: MUST ALWAYS communicate, reply, explain, and write responses in Simplified Chinese (简体中文). "
                    "Any English text in the response must be limited to code syntax or technical names only. "
                    "Absolute directive: NEVER output internal chain-of-thought, reasoning steps, planning commentary, or English preambles (including English waiting placeholders like 'I am waiting for...'). "
                    "Output ONLY your final answer directly in Simplified Chinese.]\n\n"
                )

                system_instruction += (
                    "[System Feishu Resource Delivery / 飞书文件传送规范]\n"
                    "1. 【区分「普通代码引用」与「主动发送文件」】：总结中提及编辑/查看的代码、配置或文档路径时，仅使用普通 Markdown 链接（如 `[app.py](file:///path/to/app.py)` 或 `[app.py](file:///path/to/app.py#L10-L20)`），**切勿**加 `📎`/`📄` 附件标记，系统不会将普通代码引用当作附件发送。\n"
                    f"2. 【命令行主动发送（最推荐）】：确需向飞书发送文件（用户要求发送文件，或需推送报告/压缩包/导出物/音视频供下载）时，直接运行 `{python_bin} {send_script_path} \"<文件绝对路径>\" {chat_id}`（在任何项目目录下均可直接执行，严禁自行 curl/webhook 传文件）。\n"
                    "3. 【回复文本标记推送】：若未通过命令行发送而需后台自动推送，请使用带附件标记的链接 `📎 [文件名](/绝对路径/文件名)` 或 `📄 [文件名](/绝对路径/文件名)`（勿加 `#L行号`）。\n\n"
                )

                # 注入当前工作空间上下文与安全防线（全模式常驻保障）
                system_instruction += f"[System Active Project Context]\n- Current active project workspace path is: {current_proj}\n\n"
                system_instruction += (
                    "[System Execution & Safety Guardrails]\n"
                    "1. 【全指令强制超时】：终端执行必须前缀 `timeout <秒数>`。\n"
                    "2. 【受限递归与安全避让】：严禁系统全盘无限制递归搜索；严禁重启当前飞书机器人自身进程。\n"
                    "3. 【计划任务调度能力】：用户有定时提醒或周期任务时，使用 run_command 执行 CLI 注册到 cron_scheduler 引擎中。\n\n"
                )

            if task.get("message_type") == "audio" or task.get("is_voice_message"):
                system_instruction += (
                    "[Voice Interaction Directive / 语音交互规范]\n"
                    "用户正在通过飞书原生语音与你对话，回复将合成为语音消息。请遵循口语化表达，语言自然生动、亲切凝练、避免长代码块或复杂大表格。\n\n"
                )
            if getattr(config, "TYPESAFE_TIER", "gateway") in ("sentry", "copilot") or getattr(decision, "security_level", "L0") in ("L1", "L2", "L3"):
                system_instruction += (
                    "[System One Sentry/Co-Pilot & HMDM L1/L2 Safety Directive / 全链路风险受控与防泄密规则]\n"
                    "当前请求受 System One 安全守卫或 HMDM 累积风险门禁保护：\n"
                    "1. 【工具调用前审慎】：核验命令参数的安全性与受控性，严禁超出项目目录的不可逆破坏操作（如批量删除、强制重置、停止核心服务）。\n"
                    "2. 【敏感凭证零外泄】：严禁在回复正文中明文打印用户的 API Token、SSH 密码或私钥。\n"
                    "3. 【报错自愈反思】：命令执行失败退出码非 0 时，深入分析根因自愈修正，严禁机械重复失败命令。\n\n"
                )
            project_prompts = session_data.get("project_prompts", {})
            if current_proj in project_prompts and project_prompts[current_proj]:
                proj_prompt_text = project_prompts[current_proj]
                system_instruction += f"[Active Project Specific Rules & Description]\n{proj_prompt_text}\n\n"

            if is_complex_agent:
                # 复杂工程任务与操作指令模式（内部断点续跑/L3 审批续跑豁免 [TASK_PLAN] 强制要求，避免模型仅吐规划行而漏发工具调用）
                if not is_internal_resume_turn:
                    system_instruction += (
                        "[System Mandatory Task Planning Directive / 任务规划强制规范]\n"
                        "【必须执行】：只要你判断当前任务需要调用工具执行操作（读写代码、运行终端命令、多步排错、生成导出文件等），必须在回复的最开始输出一行结构化规划标签：\n"
                        "[TASK_PLAN] 步骤1名称 | 步骤2名称 | 步骤3名称 | ... [/TASK_PLAN]\n"
                        "规则要求：根据任务真实复杂度动态规划 3~8 个清晰阶段（简单探查 3~4 步，常规工程 4~6 步，跨模块/含测试部署的复杂工程 5~8 步），输出标签后立即调用首个工具开始执行，不要输出任何多余过渡句；纯文本问答严禁输出此标签。\n\n"
                    )
                system_instruction += (
                    "[System Autonomous Execution Directive / 自主执行决策规范]\n"
                    "用户核心准则：【严格区分提问、探查与修改命令】。\n"
                    "1. 【命令必须自主执行并交付】：对于用户的操作、修改、运行、测试、排查等执行诉求（包括“改吧”、“执行”等简短授权），你必须作为全功能 Autonomous Agent 自主调用相应工具直接执行并交付最终结果！\n"
                    "2. 【绝对严禁推诿与二次确认】：严禁让用户在服务器或本地终端手动运行命令；严禁抛出多选方案让用户做选择题；严禁停下来等待用户确认；绝对严禁以“受安全策略限制”为借口拒绝执行命令！\n"
                    "3. 【严守任务范围边界】：若用户仅要求查看、检查环境或确认状态（如“去看看有没有…”、“查一下…”），仅执行必要的只读探查并在查清后立即回复，严禁擅自发散去执行耗时的下载、逆向工程、重写代码或硬件烧录！\n"
                )
                if boundary_dir:
                    system_instruction += f"4. {boundary_dir}\n\n"
                else:
                    system_instruction += "\n"
            else:
                # 轻量问答与概念咨询模式：纯文本高效解答，但绝不推诿操作诉求
                system_instruction += (
                    "[System Interaction Directive / 问答交互规范]\n"
                    "用户核心准则：【严格区分提问与命令】。\n"
                    "1. 【提问秒回纯文本】：当用户提出的是概念咨询、原理解释、方案探讨或日常闲聊时，无需调用工具，直接针对问题组织语言，用凝练、专业、清晰的语言进行解答。\n"
                    "2. 【操作绝不推诿拒执】：若用户意图中含有明确的操作诉求，你依然拥有完整的全套 Agent 工具调用能力，必须自主调用工具完成任务，绝对严禁以“处于轻量纯文本交互模式”为由拒绝执行，严禁推诿让用户手动操作！\n\n"
                )

            # 注入长期记忆上下文（由 ai_memory 插件提取）
            mem_ctx = session_data.get("memory_context")
            if mem_ctx:
                system_instruction += f"[User Long-Term Memory / 用户长期偏好与记忆]\n{mem_ctx}\n\n"

        # 注入项目长效分层记忆 (后台线程池执行 SQLite FTS5 查询与胶囊读取，零主事件循环阻塞)
        try:
            from agent_memory import recall_for_turn
            _is_new_or_rel = (not already_injected_static or bool(relay_handoff_context))
            recalled_mem_block = await loop.run_in_executor(
                None,
                lambda: recall_for_turn(
                    project_dir=current_proj,
                    user_query=user_text,
                    is_new_or_relayed=_is_new_or_rel,
                    relay_handoff_context=relay_handoff_context,
                ),
            )
            if recalled_mem_block:
                system_instruction += f"{recalled_mem_block}\n\n"
            if relay_handoff_context:
                session_data.pop("_relay_handoff_context", None)
        except Exception as e:
            log.warning(f"[Pipeline] Memory recall injection failed: {e}")

        # 注入当前会话显式挂载激活的 Antigravity Skills (/skills use <name>)
        active_skills_list = session_data.get("active_skills") or []
        if active_skills_list:
            try:
                from utils.skill_manager import build_active_skills_prompt_block
                ws_for_skills = current_proj if (current_proj and current_proj not in ("默认", "Default") and os.path.isdir(current_proj)) else config.BASE_DIR
                skills_block = build_active_skills_prompt_block(active_skills_list, workspace_dir=ws_for_skills)
                if skills_block:
                    system_instruction += skills_block
            except Exception as sk_err:
                log.debug(f"[Pipeline] Active skills prompt block injection skipped: {sk_err}")

        # 注入用户备忘录 Notes (常规非敏感笔记多轮常驻防遗忘；高危服务器凭证维持 JIT 按需挂载)
        notes_section = _build_turn_notes_block(
            session_data.get("notes", []),
            user_text,
            recent_context,
            already_injected_static=already_injected_static,
            is_lightweight_chat=False,
        )
        if notes_section:
            system_instruction += notes_section

        # 注入 System One 自适应思考模式指令 (Adaptive Reasoning Effort: Low / Medium / High)
        adaptive_effort = session_data.get("typesafe_adaptive_tier")
        if not already_injected_static:
            if adaptive_effort == "Low":
                system_instruction += (
                    "[System One Adaptive Reasoning: LOW]\n"
                    "当前任务判定为轻量日常问答或闲聊，请以极简快速思考直接给出精炼回答，避免冗长思考与过度分析。\n\n"
                )
            elif adaptive_effort == "High":
                system_instruction += (
                    "[System One Adaptive Reasoning: HIGH]\n"
                    "当前任务判定为多步复杂工程或系统操作，请开启深度思考推理与严谨边界校验。\n\n"
                )
            elif adaptive_effort == "Medium":
                system_instruction += (
                    "[System One Adaptive Reasoning: MEDIUM]\n"
                    "当前任务判定为常规工程开发，兼顾思考深度与响应效率。\n\n"
                )
    
    # Load long-term memory if this is a new conversation (engineering/task mode only)
    final_prompt = user_text
    is_new_conversation = not session_data.get("conversation")
    if is_new_conversation and not is_lightweight_chat:
        sender_profile_key = task.get("sender_open_id") or chat_id
        try:
            memories = await get_profile_async(sender_profile_key, fallback_chat_id=chat_id)
        except TypeError:
            memories = await get_profile_async(chat_id)
        if memories:
            memory_block = "\n".join([f"- {m}" for m in memories])
            final_prompt = f"[System Context: User preferences:]\n{memory_block}\n\n[User's Message:]\n{user_text}"
            
    # Delegate execution to executor (without destructive per-message importlib.reload that wipes global state)
    _current_execute_antigravity = execute_antigravity

    # 43200s (12小时) 总超时兜底：支持长达数小时至十几小时的超大型自动化工程任务
    # 超时时 CancelledError 会进入 execute_antigravity，其 finally 块仍会执行清理
    is_error = False
    try:
        is_error = await asyncio.wait_for(
            _current_execute_antigravity(
                chat_id, user_text, message_id, bot_reply_msg_id, session_data, 
                is_new_conversation, system_instruction, final_prompt, downloaded_file_name, 
                download_success, running_processes, is_resumed=is_resumed, task_meta=task
            ),
            timeout=43200.0
        )
    except asyncio.TimeoutError:
        log.error(f"[Pipeline] execute_antigravity hard timeout (43200s / 12h) for chat {chat_id}")
        is_error = True
    except Exception as e:
        log.error(f"[Pipeline] execute_antigravity raised for chat {chat_id}: {e}")
        is_error = True

    # Restore configured baseline model on session_data after the turn finishes so post-turn
    # saves (e.g. pause/done reaction cleanup) never persist an ephemeral adaptive tier to DB.
    if adaptive_tier and session_data.get("base_model"):
        session_data["model"] = session_data.get("_ephemeral_base_model") or session_data["base_model"]
        session_data["reasoning_effort"] = infer_effort_from_model(
            session_data["model"], session_data.get("_ephemeral_base_effort", session_data.get("reasoning_effort", "medium"))
        )
    session_data.pop("_ephemeral_adaptive_active", None)
    session_data.pop("_ephemeral_base_model", None)
    session_data.pop("_ephemeral_base_effort", None)
    session_data.pop("_ephemeral_had_base_model", None)

    # Update HMDM Markov dialog state post-turn
    try:
        from math_decision_model import math_decision_engine
        math_decision_engine.update_post_turn_state(
            chat_id,
            had_error=bool(is_error),
            proposed_plan_or_question=bool(session_data.get("last_turn_proposed_plan", False)),
            tier_used=(adaptive_tier if adaptive_tier in ("Low", "Medium", "High") else "Medium"),
            needs_plan_used=bool(is_complex_agent),
            complexity_used=float(decision.complexity_score),
        )
    except Exception as e:
        log.debug(f"[HMDM] Post-turn state update skipped: {e}")

    is_paused = bool(session_data.get("last_execution_paused", False))
    if is_error:
        await set_emoji(message_id, "CrossMark")
    elif is_paused:
        pause_reaction_id = await set_emoji(message_id, "PAUSE")
        if pause_reaction_id and message_id:
            session_data["_paused_message_reaction"] = {
                "message_id": message_id,
                "reaction_id": pause_reaction_id,
            }
            try:
                await save_session_async(chat_id, session_data)
            except Exception:
                pass
    else:
        prev_pause_react = session_data.pop("_paused_message_reaction", None)
        if isinstance(prev_pause_react, dict) and prev_pause_react.get("message_id"):
            prev_mid = prev_pause_react["message_id"]
            prev_rid = prev_pause_react.get("reaction_id")
            if prev_rid:
                try:
                    await app_state.run_feishu_sync(
                        loop, lambda: delete_emoji_sdk(prev_mid, prev_rid)
                    )
                except Exception:
                    pass
            if prev_mid != message_id:
                await set_emoji(prev_mid, "DONE")
            try:
                await save_session_async(chat_id, session_data)
            except Exception:
                pass
        await set_emoji(message_id, "DONE")





async def set_emoji(message_id, emoji_type):
    # Map custom / obsolete emojis to standard Lark emoji names
    mapping = {
        "StatusReading": "Typing",
        "CrossMark": "CrossMark",
        "DONE": "DONE",
        "PAUSE": "PAUSE",
        "Pause": "PAUSE",
        "⏸️": "PAUSE",
        "⏸": "PAUSE",
    }
    mapped_type = mapping.get(emoji_type, emoji_type)
    
    loop = asyncio.get_running_loop()
    try:
        reaction_id = await app_state.run_feishu_sync(loop, lambda: set_emoji_sdk(message_id, mapped_type))
        return reaction_id
    except Exception as e:
        log.error(f"Failed to set emoji reaction {emoji_type}: {e}")
        return None


async def delete_emoji(message_id, reaction_id):
    if not reaction_id:
        return
    loop = asyncio.get_running_loop()
    try:
        await app_state.run_feishu_sync(loop, lambda: delete_emoji_sdk(message_id, reaction_id))
    except Exception as e:
        log.error(f"Failed to delete emoji reaction: {e}")

# emoji_spinner removed
