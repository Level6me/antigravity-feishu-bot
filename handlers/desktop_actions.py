"""Interactive Feishu card action callbacks for Antigravity Desktop panel (`/desktop list`)."""
from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any, Dict, Optional

from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

import app_state
from card_builder import CardBuilder
from database import get_session_async, save_session_async
from lark_client import patch_interactive_card_sdk
from logger import log
from utils.auth import SCOPE_PROJECT, has_scope, is_admin
from utils.desktop_bridge import (
    _extract_desktop_conv_preview,
    bind_desktop_conversation,
    continue_desktop_conversation,
    get_desktop_agent_tree,
    handoff_to_desktop,
    launch_desktop_app,
    list_desktop_conversations,
    probe_desktop_ls_health,
    pull_from_desktop,
    resolve_desktop_project_id,
    search_desktop_conversations,
)

_DESKTOP_ACTIONS = frozenset({
    "desktop_tab",
    "desktop_filter",
    "desktop_page",
    "desktop_refresh",
    "desktop_detail",
    "desktop_bind",
    "desktop_pull",
    "desktop_unlink",
    "desktop_toggle_notify",
    "desktop_toggle_auto",
    "desktop_handoff_new",
    "desktop_launch_app",
    "desktop_search_submit",
    "desktop_search_clear",
    "desktop_send_submit",
})


def _safe_int(val: Any, default: int = 1) -> int:
    try:
        return int(val)
    except Exception:
        return default


async def _render_desktop_card(
    chat_id: str,
    card_message_id: str,
    *,
    active_tab: str = "list",
    filter_mode: str = "all",
    page: int = 1,
    expanded_id: str = "",
    search_query: str = "",
    notice: str = "",
    notice_level: str = "info",
    do_patch: bool = True,
) -> Dict[str, Any]:
    sess_data = await get_session_async(chat_id) or {}
    link = sess_data.get("desktop_handoff") if isinstance(sess_data.get("desktop_handoff"), dict) else {}
    bound_conv_id = str(link.get("desktop_conv_id") or "").strip()

    import os as _os
    cur_proj = str(sess_data.get("project") or "").strip()
    has_proj = bool(cur_proj and cur_proj not in ("默认", "Default") and _os.path.isdir(cur_proj))
    cur_proj_name = _os.path.basename(cur_proj) if has_proj else ""

    loop = asyncio.get_running_loop()
    cur_proj_id = (await loop.run_in_executor(None, lambda: resolve_desktop_project_id(cur_proj))) if has_proj else ""
    convs = await loop.run_in_executor(None, lambda: list_desktop_conversations(limit=40))
    ls_health = await loop.run_in_executor(None, lambda: probe_desktop_ls_health(timeout=0.3))

    search_hits = None
    if search_query:
        search_hits = await loop.run_in_executor(None, lambda: search_desktop_conversations(search_query, limit=15))

    agent_tree = None
    if active_tab == "tree":
        agent_tree = await loop.run_in_executor(None, lambda: get_desktop_agent_tree(limit=30))

    expanded_preview = ""
    if expanded_id:
        expanded_preview, _ = await loop.run_in_executor(None, lambda: _extract_desktop_conv_preview(expanded_id))

    card = CardBuilder.build_desktop_panel_card(
        convs,
        active_tab=active_tab,
        filter_mode=filter_mode,
        page=page,
        bound_conv_id=bound_conv_id,
        expanded_id=expanded_id,
        expanded_preview=expanded_preview,
        search_query=search_query,
        search_hits=search_hits,
        agent_tree=agent_tree,
        ls_health=ls_health,
        auto_pull=bool(sess_data.get("desktop_auto_pull")),
        notify_on=bool(sess_data.get("desktop_notify")),
        current_project_name=cur_proj_name,
        current_project_id=cur_proj_id,
        notice=notice,
        notice_level=notice_level,
    )
    if do_patch and card_message_id:
        await loop.run_in_executor(None, lambda: patch_interactive_card_sdk(card_message_id, card))
    return card


def _respond_sync_or_patch(
    coro_factory,
    card_message_id: str,
    toast_text: str,
    toast_type: str = "info",
    sync_timeout: float = 1.6,
) -> P2CardActionTriggerResponse:
    if asyncio._get_running_loop() is None and app_state.main_loop and app_state.main_loop.is_running():
        fut = asyncio.run_coroutine_threadsafe(coro_factory(False), app_state.main_loop)
        try:
            card = fut.result(timeout=sync_timeout)
            if isinstance(card, dict):
                from cards.common import adapt_card_for_message
                return P2CardActionTriggerResponse({
                    "card": {"type": "raw", "data": adapt_card_for_message(card, message_id=card_message_id)},
                    "toast": {"type": toast_type, "content": toast_text},
                })
        except FuturesTimeoutError:
            async def _late_patch():
                c = await asyncio.wrap_future(fut)
                if card_message_id and isinstance(c, dict):
                    await asyncio.get_running_loop().run_in_executor(
                        None, lambda: patch_interactive_card_sdk(card_message_id, c)
                    )
            app_state.schedule_bg_coro(_late_patch, label="DesktopCardLatePatch")
            return P2CardActionTriggerResponse({"toast": {"type": toast_type, "content": toast_text}})
        except Exception as exc:
            log.error(f"[DesktopActions] Sync callback failed: {exc}", exc_info=True)
            return P2CardActionTriggerResponse({"toast": {"type": "error", "content": f"操作失败：{str(exc)[:60]}"}})

    app_state.schedule_bg_coro(lambda: coro_factory(True), label="DesktopCardAsync")
    return P2CardActionTriggerResponse({"toast": {"type": toast_type, "content": toast_text}})


def handle_desktop_card_action(
    action_value: Dict[str, Any],
    chat_id: str,
    card_message_id: str,
    form_value: Optional[Dict[str, Any]] = None,
) -> Optional[P2CardActionTriggerResponse]:
    """Handle interactive button/form callbacks for `/desktop list` panel."""
    action = str(action_value.get("action") or "").strip()
    if action not in _DESKTOP_ACTIONS:
        return None

    import config
    if not config.is_desktop_flavor():
        return P2CardActionTriggerResponse({"toast": {"type": "info", "content": "ℹ️ 该面板为 Antigravity 桌面端专属功能，CLI 模式未启用"}})

    if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
        return P2CardActionTriggerResponse({"toast": {"type": "error", "content": "🔒 权限不足：需要桌面端工作区权限"}})

    tab = str(action_value.get("tab") or "list")
    f_mode = str(action_value.get("filter") or "all")
    page = _safe_int(action_value.get("page"), 1)
    query = str(action_value.get("q") or "").strip()
    target_cid = str(action_value.get("conv_id") or "").strip()
    fvals = form_value if isinstance(form_value, dict) else {}

    if action in ("desktop_tab", "desktop_filter", "desktop_page", "desktop_refresh", "desktop_detail", "desktop_search_clear"):
        if action == "desktop_filter":
            tab = "list"
            page = 1
        elif action == "desktop_search_clear":
            tab = "list"
            page = 1
            query = ""
        expanded_id = target_cid if action == "desktop_detail" else ""
        toast_map = {
            "desktop_tab": "已切换视图",
            "desktop_filter": "已更新筛选",
            "desktop_page": f"已跳转第 {page} 页",
            "desktop_refresh": "桌面端列表已刷新",
            "desktop_detail": "已展开详情" if expanded_id else "已收起详情",
            "desktop_search_clear": "已清除检索过滤",
        }
        return _respond_sync_or_patch(
            lambda do_patch: _render_desktop_card(
                chat_id,
                card_message_id,
                active_tab=tab,
                filter_mode=f_mode,
                page=page,
                expanded_id=expanded_id,
                search_query=query,
                do_patch=do_patch,
            ),
            card_message_id,
            toast_map.get(action, "已更新"),
        )

    if action == "desktop_bind":
        async def _do_bind(do_patch: bool):
            sdata = await get_session_async(chat_id) or {}
            res = await asyncio.get_running_loop().run_in_executor(
                None, lambda: bind_desktop_conversation(sdata, target_cid)
            )
            if res.get("ok"):
                await save_session_async(chat_id, sdata)
                notice = f"已绑定桌面端会话 `{res['desktop_conv_id'][:8]}`"
                lvl = "success"
            else:
                notice = res.get("reason") or "绑定失败"
                lvl = "error"
            return await _render_desktop_card(
                chat_id, card_message_id, active_tab="list", filter_mode=f_mode, page=page,
                search_query=query, notice=notice, notice_level=lvl, do_patch=do_patch,
            )

        return _respond_sync_or_patch(_do_bind, card_message_id, "已更新桌面端绑定", "success")

    if action == "desktop_pull":
        async def _do_pull(do_patch: bool):
            sdata = await get_session_async(chat_id) or {}
            loop = asyncio.get_running_loop()
            if target_cid:
                await loop.run_in_executor(None, lambda: bind_desktop_conversation(sdata, target_cid))
            res = await loop.run_in_executor(None, lambda: pull_from_desktop(chat_id, sdata, only_if_newer=False))
            await save_session_async(chat_id, sdata)
            if res.get("ok"):
                d_cid = str(res.get("desktop_conv_id") or target_cid or "").strip()
                short_cid = d_cid[:8] if d_cid else "unknown"
                turns_cnt = int(res.get("turns_count") or 0)
                run_state = str(res.get("run_state") or "").strip()
                state_txt = "🟢 运行中" if run_state == "RUN_STATE_RUNNING" else ("⚪ 空闲" if run_state == "RUN_STATE_IDLE" else "")
                title_txt = str(res.get("title") or "").strip()
                last_q = str(res.get("last_user_prompt") or "").strip()
                preview_full = str(res.get("summary_preview") or "").strip() or "已同步最新桌面端上下文"

                head_label = f"{title_txt} (`{short_cid}`)" if title_txt else f"`{short_cid}`"
                if state_txt:
                    head_label += f" · {state_txt}"
                msg_lines = [
                    "🔄 已拉回桌面端会话进展",
                    f"• 会话：{head_label}",
                    f"• 同步记录：{turns_cnt} 条",
                ]
                if last_q:
                    msg_lines.append(f"• 最近话题：{last_q[:160]}")
                msg_lines.append(f"• 最新进展摘要：\n{preview_full[:600]}")
                msg_lines.append("\n✅ 已注入下一轮上下文，现在可直接继续发送指令。")
                summary_msg = "\n".join(msg_lines)
                try:
                    from lark_client import send_text_to_chat_async
                    await send_text_to_chat_async(chat_id, summary_msg)
                except Exception as exc:
                    log.warning(f"[DesktopActions] Failed sending pull summary message to {chat_id}: {exc}")

                notice = f"已拉回桌面端进展（{turns_cnt} 条），摘要消息已发送到当前会话。"
                lvl = "success"
            else:
                notice = res.get("reason") or "桌面端暂无新进展"
                lvl = "warning"
            return await _render_desktop_card(
                chat_id, card_message_id, active_tab="list", filter_mode=f_mode, page=page,
                search_query=query, notice=notice, notice_level=lvl, do_patch=do_patch,
            )

        return _respond_sync_or_patch(_do_pull, card_message_id, "正在拉回桌面端进展...", "success")

    if action == "desktop_unlink":
        async def _do_unlink(do_patch: bool):
            sdata = await get_session_async(chat_id) or {}
            sdata.pop("desktop_handoff", None)
            sdata.pop("desktop_auto_pull", None)
            sdata.pop("desktop_notify", None)
            await save_session_async(chat_id, sdata)
            return await _render_desktop_card(
                chat_id, card_message_id, active_tab="list", filter_mode="all", page=1,
                notice="已解除桌面端会话绑定。", notice_level="info", do_patch=do_patch,
            )

        return _respond_sync_or_patch(_do_unlink, card_message_id, "已解除绑定", "info")

    if action in ("desktop_toggle_notify", "desktop_toggle_auto"):
        async def _do_toggle(do_patch: bool):
            sdata = await get_session_async(chat_id) or {}
            if action == "desktop_toggle_notify":
                new_val = not bool(sdata.get("desktop_notify"))
                sdata["desktop_notify"] = new_val
                notice = "已开启「桌面端任务完成自动推飞书」" if new_val else "已关闭「桌面端任务完成自动推飞书」"
            else:
                new_val = not bool(sdata.get("desktop_auto_pull"))
                sdata["desktop_auto_pull"] = new_val
                notice = "已开启「桌面端自动拉取进展」" if new_val else "已关闭「桌面端自动拉取进展」"
            await save_session_async(chat_id, sdata)
            return await _render_desktop_card(
                chat_id, card_message_id, active_tab=tab, filter_mode=f_mode, page=page,
                search_query=query, notice=notice, notice_level="success", do_patch=do_patch,
            )

        return _respond_sync_or_patch(_do_toggle, card_message_id, "已切换联动开关", "success")

    if action == "desktop_launch_app":
        async def _do_launch(do_patch: bool):
            res = await asyncio.get_running_loop().run_in_executor(
                None, lambda: launch_desktop_app(wait_ready_sec=2.5)
            )
            if res.get("ok"):
                notice = res.get("message") or "已启动 Antigravity 桌面端。"
                lvl = "success"
            else:
                notice = res.get("reason") or "启动桌面端 Antigravity 失败。"
                lvl = "error"
            return await _render_desktop_card(
                chat_id,
                card_message_id,
                active_tab=tab,
                filter_mode=f_mode,
                page=page,
                search_query=query,
                notice=notice,
                notice_level=lvl,
                do_patch=do_patch,
            )

        return _respond_sync_or_patch(_do_launch, card_message_id, "🚀 正在启动桌面端 Antigravity...", "info")

    if action == "desktop_handoff_new":
        async def _do_handoff(do_patch: bool):
            sdata = await get_session_async(chat_id) or {}
            res = await asyncio.get_running_loop().run_in_executor(
                None, lambda: handoff_to_desktop(chat_id, sdata)
            )
            await save_session_async(chat_id, sdata)
            d_cid = res.get("desktop_conv_id") or ""
            notice = (
                f"已发起新桌面会话 `{d_cid[:8]}`"
                if d_cid
                else f"已生成桌面端接力文件：`{res.get('handoff_file')}`"
            )
            return await _render_desktop_card(
                chat_id, card_message_id, active_tab="list", filter_mode="all", page=1,
                notice=notice, notice_level="success", do_patch=do_patch,
            )

        return _respond_sync_or_patch(_do_handoff, card_message_id, "正在接力至桌面端...", "success")

    if action == "desktop_search_submit":
        q_val = str(fvals.get("search_query") or "").strip()
        return _respond_sync_or_patch(
            lambda do_patch: _render_desktop_card(
                chat_id, card_message_id, active_tab="list", filter_mode="all", page=1,
                search_query=q_val,
                notice=f"已完成全文检索：「{q_val}」" if q_val else "已显示全部桌面端会话",
                notice_level="info",
                do_patch=do_patch,
            ),
            card_message_id,
            f"正在检索「{q_val}」..." if q_val else "已重置列表",
        )

    if action == "desktop_send_submit":
        prompt_val = str(fvals.get("prompt_text") or "").strip()
        if not prompt_val:
            return P2CardActionTriggerResponse({"toast": {"type": "warning", "content": "请输入要发送给桌面端的续聊内容"}})

        async def _do_send(do_patch: bool):
            sdata = await get_session_async(chat_id) or {}
            res = await asyncio.get_running_loop().run_in_executor(
                None, lambda: continue_desktop_conversation(chat_id, sdata, prompt_val)
            )
            await save_session_async(chat_id, sdata)
            if res.get("ok"):
                notice = "已发送续聊指令"
                lvl = "success"
            else:
                notice = res.get("reason") or "发送失败"
                lvl = "error"
            return await _render_desktop_card(
                chat_id, card_message_id, active_tab="list", filter_mode="all", page=1,
                notice=notice, notice_level=lvl, do_patch=do_patch,
            )

        return _respond_sync_or_patch(_do_send, card_message_id, "已发送续聊指令至桌面端", "success")

    return None
