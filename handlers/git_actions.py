"""Interactive Feishu card actions & AI synergy dispatch for `/git` console."""
from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FuturesTimeoutError
import json
import os
from typing import Any, Dict, Optional

from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse

import app_state
from card_builder import CardBuilder
from database import get_session_async
from lark_client import patch_interactive_card_sdk
from logger import log
from utils.auth import SCOPE_PROJECT, SCOPE_SHELL, has_scope, is_admin
from utils.git_manager import (
    get_commit_detail,
    get_git_diff_preview,
    get_git_status_snapshot,
    git_checkout_branch,
    git_commit_all,
    git_discard_unstaged,
    git_pull,
    git_push,
    git_stash_op,
    list_git_branches,
    list_git_commits,
)

_GIT_READ_ACTIONS = frozenset({
    "git_tab",
    "git_page",
    "git_refresh",
    "git_diff_toggle",
    "git_commit_detail",
    "git_ai_review",
})

_GIT_WRITE_ACTIONS = frozenset({
    "git_pull",
    "git_push",
    "git_stash",
    "git_commit_submit",
    "git_checkout",
    "git_create_branch_submit",
    "git_ai_commit",
    "git_ai_resolve_conflict",
})

_GIT_ADMIN_ACTIONS = frozenset({
    "git_discard",
})

_GIT_ALL_ACTIONS = _GIT_READ_ACTIONS | _GIT_WRITE_ACTIONS | _GIT_ADMIN_ACTIONS


def _can_read_git(chat_id: str) -> bool:
    return bool(is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT))


def _can_write_git(chat_id: str) -> bool:
    return bool(is_admin(chat_id) or has_scope(chat_id, SCOPE_SHELL))


async def _resolve_chat_workspace(chat_id: str) -> str:
    try:
        sess_data = await get_session_async(chat_id)
        proj = str((sess_data or {}).get("project") or "").strip()
        if proj and proj not in ("默认", "Default") and os.path.isdir(proj):
            return proj
    except Exception:
        pass
    import config
    return config.BASE_DIR


async def render_git_card(
    chat_id: str,
    *,
    active_tab: str = "status",
    page: int = 1,
    expanded_commit: str = "",
    show_diff: bool = False,
    notice: str = "",
    notice_level: str = "info",
    workspace_dir: str = "",
) -> Dict[str, Any]:
    ws_dir = workspace_dir or await _resolve_chat_workspace(chat_id)
    snap = await asyncio.to_thread(get_git_status_snapshot, ws_dir)
    repo_dir = snap.get("repo_root") or ws_dir

    branches = None
    commits = None
    commit_detail_text = ""
    diff_preview = ""

    if snap.get("is_repo"):
        if active_tab == "branches":
            branches = await asyncio.to_thread(list_git_branches, repo_dir)
        elif active_tab == "log":
            commits = await asyncio.to_thread(list_git_commits, repo_dir, 40)
            if expanded_commit:
                commit_detail_text = await asyncio.to_thread(get_commit_detail, repo_dir, expanded_commit)
        elif show_diff:
            diff_preview = await asyncio.to_thread(get_git_diff_preview, repo_dir)

    return CardBuilder.build_git_panel_card(
        snap,
        active_tab=active_tab,
        page=page,
        branches=branches,
        commits=commits,
        expanded_commit=expanded_commit,
        commit_detail_text=commit_detail_text,
        show_diff=show_diff,
        diff_preview=diff_preview,
        notice=notice,
        notice_level=notice_level,
        can_write=_can_write_git(chat_id),
        is_admin_user=is_admin(chat_id),
    )


def _smart_git_response(
    coro_factory,
    card_message_id: str,
    toast_text: str,
    toast_type: str = "info",
    sync_timeout: float = 1.6,
) -> P2CardActionTriggerResponse:
    """Return synchronous in-place card update from WS callback thread (<30ms),
    falling back to async PATCH on timeout or in-loop calls."""
    if asyncio._get_running_loop() is None and app_state.main_loop and app_state.main_loop.is_running():
        fut = asyncio.run_coroutine_threadsafe(coro_factory(), app_state.main_loop)
        try:
            res = fut.result(timeout=sync_timeout)
            if isinstance(res, tuple) and len(res) == 3:
                card, eff_type, eff_msg = res
            else:
                card, eff_type, eff_msg = res, toast_type, toast_text
            if card:
                from cards.common import adapt_card_for_message
                return P2CardActionTriggerResponse({
                    "card": {"type": "raw", "data": adapt_card_for_message(card, message_id=card_message_id)},
                    "toast": {"type": eff_type, "content": eff_msg},
                })
            return P2CardActionTriggerResponse({"toast": {"type": eff_type, "content": eff_msg}})
        except FuturesTimeoutError:
            async def _late_patch():
                res = await asyncio.wrap_future(fut)
                c = res[0] if (isinstance(res, tuple) and len(res) == 3) else res
                if card_message_id and c:
                    await asyncio.get_running_loop().run_in_executor(
                        None, lambda: patch_interactive_card_sdk(card_message_id, c)
                    )
            app_state.schedule_bg_coro(_late_patch, label="GitActionLatePatch")
            return P2CardActionTriggerResponse({"toast": {"type": toast_type, "content": toast_text}})
        except Exception as exc:
            log.error(f"[GitActions] Sync callback failed: {exc}", exc_info=True)
            return P2CardActionTriggerResponse({"toast": {"type": "error", "content": f"Git 操作失败：{str(exc)[:80]}"}})

    async def _loop_patch():
        res = await coro_factory()
        c = res[0] if (isinstance(res, tuple) and len(res) == 3) else res
        if card_message_id and c:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: patch_interactive_card_sdk(card_message_id, c)
            )
    app_state.schedule_bg_coro(_loop_patch, label="GitActionLoopPatch")
    return P2CardActionTriggerResponse({"toast": {"type": toast_type, "content": toast_text}})


def _schedule_ai_git_synergy(
    chat_id: str,
    card_message_id: str,
    operator_open_id: str,
    mode: str,
) -> P2CardActionTriggerResponse:
    """Dispatch an AI-assisted Git workflow (commit / review / conflict resolution) into the chat pipeline."""
    prompts = {
        "ai_commit": (
            "请先在当前活跃工作区检查 `git status` 和 `git diff`，分析所有未提交变更的真实意图，"
            "按 Conventional Commits 规范生成简洁准确的提交信息，执行 `git add -A && git commit -m \"...\"` 完成提交"
            "（严禁使用 --force 推送或打印敏感凭证），最后汇报提交哈希与变更摘要。"
        ),
        "ai_review": (
            "请在当前活跃工作区查看 `git status` 和未提交的 `git diff`（只读审查，不要修改代码或提交），"
            "重点排查逻辑漏洞、边界条件、异常处理、资源泄漏与敏感信息泄露风险，并给出简洁的简体中文审查结论与修改建议。"
        ),
        "ai_conflict": (
            "当前工作区存在 Git 合并冲突。请先运行 `git status` 定位全部冲突文件，逐一检查冲突标记（<<<<<<< / ======= / >>>>>>>），"
            "结合上下文安全合并冲突并运行基础语法或单元测试验证，完成后向我汇报解决结果。"
        ),
    }
    labels = {
        "ai_commit": "✨ 已触发 AI 生成 Commit 并提交，请关注对话流进度...",
        "ai_review": "🔍 已将当前变更交给 AI 深度审查，请稍候...",
        "ai_conflict": "🛠️ 已将合并冲突转交 AI 处理，请关注对话流进度...",
    }
    prompt_text = prompts[mode]

    async def _enqueue():
        from handlers.messages import _handle_message_async_internal
        await _handle_message_async_internal(
            message_id=card_message_id,
            chat_id=chat_id,
            message_type="text",
            content_raw=json.dumps({"text": prompt_text}, ensure_ascii=False),
            sender_open_id=operator_open_id or "",
        )

    app_state.schedule_bg_coro(_enqueue, label=f"GitAISynergy:{mode}")
    return P2CardActionTriggerResponse({"toast": {"type": "info", "content": labels[mode]}})


def handle_git_card_action(
    action_value: Optional[Dict[str, Any]],
    chat_id: str,
    card_message_id: str,
    form_value: Optional[Dict[str, Any]] = None,
    operator_open_id: str = "",
) -> Optional[P2CardActionTriggerResponse]:
    """Handle `/git` interactive card callbacks. Returns None if not a git action."""
    val = action_value if isinstance(action_value, dict) else {}
    action = str(val.get("action") or "")
    if action not in _GIT_ALL_ACTIONS:
        return None

    if action in _GIT_ADMIN_ACTIONS and not is_admin(chat_id):
        return P2CardActionTriggerResponse({"toast": {"type": "error", "content": "🔒 此破坏性 Git 操作仅管理员可用！"}})
    if action in _GIT_WRITE_ACTIONS and not _can_write_git(chat_id):
        return P2CardActionTriggerResponse({"toast": {"type": "error", "content": "🔒 Git 写操作需要管理员或 Shell 权限！"}})
    if not _can_read_git(chat_id):
        return P2CardActionTriggerResponse({"toast": {"type": "error", "content": "🔒 当前会话无项目查看权限 (`SCOPE_PROJECT`)！"}})
    if not (app_state.main_loop and app_state.main_loop.is_running()):
        return P2CardActionTriggerResponse({"toast": {"type": "error", "content": "事件循环未就绪，请稍后重试"}})

    form = form_value if isinstance(form_value, dict) else {}

    # AI Synergy triggers (Scheme 4)
    if action == "git_ai_commit":
        return _schedule_ai_git_synergy(chat_id, card_message_id, operator_open_id, "ai_commit")
    if action == "git_ai_review":
        return _schedule_ai_git_synergy(chat_id, card_message_id, operator_open_id, "ai_review")
    if action == "git_ai_resolve_conflict":
        return _schedule_ai_git_synergy(chat_id, card_message_id, operator_open_id, "ai_conflict")

    if action in ("git_tab", "git_page", "git_refresh"):
        tab = str(val.get("tab") or "status")
        try:
            page = max(1, int(val.get("page") or 1))
        except (TypeError, ValueError):
            page = 1
        toast = f"第 {page} 页" if action == "git_page" else ("已刷新 Git 状态" if action == "git_refresh" else "已切换视图")
        return _smart_git_response(
            lambda: render_git_card(chat_id, active_tab=tab, page=page),
            card_message_id,
            toast,
        )

    if action == "git_diff_toggle":
        show = bool(val.get("show", True))
        return _smart_git_response(
            lambda: render_git_card(chat_id, active_tab="status", show_diff=show),
            card_message_id,
            "已展开 Diff 预览" if show else "已收起 Diff 预览",
        )

    if action == "git_commit_detail":
        c_hash = str(val.get("hash") or "").strip()
        try:
            page = max(1, int(val.get("page") or 1))
        except (TypeError, ValueError):
            page = 1
        return _smart_git_response(
            lambda: render_git_card(chat_id, active_tab="log", page=page, expanded_commit=c_hash),
            card_message_id,
            f"已展开 {c_hash} 详情" if c_hash else "已收起详情",
        )

    if action == "git_pull":
        async def _do_pull():
            ws = await _resolve_chat_workspace(chat_id)
            ok, msg, has_conf = await asyncio.to_thread(git_pull, ws)
            card = await render_git_card(
                chat_id,
                active_tab="status",
                notice=msg,
                notice_level="success" if ok else ("warning" if has_conf else "error"),
                workspace_dir=ws,
            )
            return card, ("success" if ok else "warning" if has_conf else "error"), msg[:60]

        return _smart_git_response(_do_pull, card_message_id, "正在执行 git pull...", sync_timeout=2.2)

    if action == "git_push":
        async def _do_push():
            ws = await _resolve_chat_workspace(chat_id)
            ok, msg = await asyncio.to_thread(git_push, ws)
            card = await render_git_card(
                chat_id,
                active_tab="status",
                notice=msg,
                notice_level="success" if ok else "error",
                workspace_dir=ws,
            )
            return card, ("success" if ok else "error"), msg[:60]

        return _smart_git_response(_do_push, card_message_id, "正在执行 git push...", sync_timeout=2.2)

    if action == "git_stash":
        op = "pop" if str(val.get("op") or "push") == "pop" else "push"

        async def _do_stash():
            ws = await _resolve_chat_workspace(chat_id)
            ok, msg = await asyncio.to_thread(git_stash_op, ws, op)
            card = await render_git_card(
                chat_id,
                active_tab="status",
                notice=msg,
                notice_level="success" if ok else "error",
                workspace_dir=ws,
            )
            return card, ("success" if ok else "error"), msg[:60]

        return _smart_git_response(_do_stash, card_message_id, "已执行 Stash 操作")

    if action == "git_commit_submit":
        commit_msg = str(form.get("commit_message") or "").strip()
        if not commit_msg:
            return P2CardActionTriggerResponse({"toast": {"type": "error", "content": "请填写 Commit Message"}})
        push_after = str(form.get("commit_mode") or "commit_only").strip() == "commit_push"

        async def _do_commit():
            ws = await _resolve_chat_workspace(chat_id)
            ok, msg = await asyncio.to_thread(git_commit_all, ws, commit_msg, push_after=push_after)
            card = await render_git_card(
                chat_id,
                active_tab="status",
                notice=msg,
                notice_level="success" if ok else "error",
                workspace_dir=ws,
            )
            return card, ("success" if ok else "error"), msg[:60]

        return _smart_git_response(
            _do_commit,
            card_message_id,
            "正在提交并推送..." if push_after else "正在提交变更...",
            sync_timeout=2.2,
        )

    if action == "git_checkout":
        b_name = str(val.get("branch") or "").strip()
        try:
            page = max(1, int(val.get("page") or 1))
        except (TypeError, ValueError):
            page = 1

        async def _do_checkout():
            ws = await _resolve_chat_workspace(chat_id)
            ok, msg = await asyncio.to_thread(git_checkout_branch, ws, b_name, create=False)
            card = await render_git_card(
                chat_id,
                active_tab="branches",
                page=page,
                notice=msg,
                notice_level="success" if ok else "error",
                workspace_dir=ws,
            )
            return card, ("success" if ok else "error"), msg[:60]

        return _smart_git_response(_do_checkout, card_message_id, f"正在切换分支 {b_name}...")

    if action == "git_create_branch_submit":
        new_b = str(form.get("new_branch_name") or "").strip()
        if not new_b:
            return P2CardActionTriggerResponse({"toast": {"type": "error", "content": "请输入新分支名称"}})

        async def _do_create_branch():
            ws = await _resolve_chat_workspace(chat_id)
            ok, msg = await asyncio.to_thread(git_checkout_branch, ws, new_b, create=True)
            card = await render_git_card(
                chat_id,
                active_tab="branches",
                page=1,
                notice=msg,
                notice_level="success" if ok else "error",
                workspace_dir=ws,
            )
            return card, ("success" if ok else "error"), msg[:60]

        return _smart_git_response(_do_create_branch, card_message_id, f"正在创建分支 {new_b}...")

    if action == "git_discard":
        async def _do_discard():
            ws = await _resolve_chat_workspace(chat_id)
            ok, msg = await asyncio.to_thread(git_discard_unstaged, ws)
            card = await render_git_card(
                chat_id,
                active_tab="status",
                notice=msg,
                notice_level="success" if ok else "error",
                workspace_dir=ws,
            )
            return card, ("success" if ok else "error"), msg[:60]

        return _smart_git_response(_do_discard, card_message_id, "已放弃未暂存修改")

    return None
