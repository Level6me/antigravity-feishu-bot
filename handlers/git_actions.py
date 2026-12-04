"""Interactive Feishu card actions & AI synergy dispatch for `/git` console."""
from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FuturesTimeoutError
import json
import os
import threading
import time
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
    git_pull_streaming,
    git_push,
    git_push_streaming,
    git_stash_op,
    list_git_branches,
    list_git_commits,
)

# Per-repo active streaming op guard (`realpath(ws) -> op_name`)
_ACTIVE_GIT_OPS: Dict[str, str] = {}
_ACTIVE_OPS_LOCK = threading.Lock()
_PROGRESS_PATCH_MIN_INTERVAL = 0.9
_PROGRESS_STAGE_MIN_INTERVAL = 0.5
_FAST_SYNC_GRACE_SEC = 0.35

_GIT_READ_ACTIONS = frozenset({
    "git_tab",
    "git_page",
    "git_refresh",
    "git_diff_toggle",
    "git_commit_detail",
    "git_toggle_commit_form",
    "git_toggle_branch_form",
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
    show_commit_form: bool = False,
    show_branch_form: bool = False,
    notice: str = "",
    notice_level: str = "info",
    workspace_dir: str = "",
    progress: Optional[Dict[str, Any]] = None,
    op_log: str = "",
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
        show_commit_form=show_commit_form,
        show_branch_form=show_branch_form,
        notice=notice,
        notice_level=notice_level,
        can_write=_can_write_git(chat_id),
        is_admin_user=is_admin(chat_id),
        progress=progress,
        op_log=op_log,
    )


async def _run_streaming_git_op_coroutine(
    chat_id: str,
    card_message_id: str,
    op: str,
    title: str,
    *,
    commit_msg: str = "",
    wait_grace_sec: float = _FAST_SYNC_GRACE_SEC,
) -> tuple:
    """Coordinate a streaming `git pull` / `git push` / `commit & push` with live throttled PATCHes.

    Returns a tuple describing immediate WS response state:
      - ("busy", running_op_name)
      - ("done", (final_card, final_level, final_toast))
      - ("running", initial_progress_card)
    """
    ws = await _resolve_chat_workspace(chat_id)
    lock_key = os.path.realpath(ws) if ws and os.path.exists(ws) else ws

    with _ACTIVE_OPS_LOCK:
        existing_op = _ACTIVE_GIT_OPS.get(lock_key)
        if existing_op:
            return ("busy", existing_op)
        _ACTIVE_GIT_OPS[lock_key] = op

    can_write = _can_write_git(chat_id)
    is_admin_user = is_admin(chat_id)
    try:
        base_snap = await asyncio.to_thread(get_git_status_snapshot, ws)
    except Exception:
        with _ACTIVE_OPS_LOCK:
            _ACTIVE_GIT_OPS.pop(lock_key, None)
        raise

    started_at = time.monotonic()
    latest_prog: Dict[str, Any] = {
        "op": op,
        "title": title,
        "stage": "正在提交本地变更…" if op == "commit_push" else "正在连接远端…",
        "percent": 5,
        "detail": "",
        "elapsed": 0.0,
        "lines": [],
    }
    dirty_evt = asyncio.Event()
    state = {"handed_to_bg": wait_grace_sec <= 0.0}

    def _build_prog_card() -> Dict[str, Any]:
        snap_copy = dict(latest_prog)
        snap_copy["lines"] = list(latest_prog.get("lines") or [])
        return CardBuilder.build_git_panel_card(
            base_snap,
            active_tab="status",
            can_write=can_write,
            is_admin_user=is_admin_user,
            progress=snap_copy,
        )

    def _on_progress(p: Dict[str, Any]) -> None:
        latest_prog["stage"] = str(p.get("stage") or latest_prog["stage"])
        latest_prog["percent"] = max(int(latest_prog.get("percent") or 0), int(p.get("percent") or 0))
        latest_prog["detail"] = str(p.get("detail") or "")
        latest_prog["elapsed"] = round(time.monotonic() - started_at, 1)
        if p.get("lines") is not None:
            latest_prog["lines"] = list(p["lines"])
        dirty_evt.set()

    async def _patch_card(card_payload: Dict[str, Any]) -> None:
        if not card_message_id or not card_payload:
            return
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, lambda: patch_interactive_card_sdk(card_message_id, card_payload))

    async def _patcher_loop() -> None:
        # Let synchronous WS callback return its initial running card before first bg PATCH
        await asyncio.sleep(max(0.45, wait_grace_sec + 0.15))
        last_patch_ts = 0.0
        last_stage = ""
        last_key = None
        while True:
            try:
                await asyncio.wait_for(dirty_evt.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            dirty_evt.clear()
            if not state["handed_to_bg"]:
                continue

            now = time.monotonic()
            latest_prog["elapsed"] = round(now - started_at, 1)
            cur_stage = str(latest_prog.get("stage") or "")
            stage_changed = bool(cur_stage and cur_stage != last_stage)
            min_gap = _PROGRESS_STAGE_MIN_INTERVAL if stage_changed else _PROGRESS_PATCH_MIN_INTERVAL
            if last_patch_ts > 0 and (now - last_patch_ts) < min_gap:
                await asyncio.sleep(min_gap - (now - last_patch_ts))
                now = time.monotonic()
                latest_prog["elapsed"] = round(now - started_at, 1)

            cur_key = (
                latest_prog.get("stage"),
                latest_prog.get("percent"),
                latest_prog.get("detail"),
                int(latest_prog.get("elapsed") or 0),
                tuple(latest_prog.get("lines") or ()),
            )
            if cur_key == last_key:
                continue

            try:
                await _patch_card(_build_prog_card())
                last_patch_ts = time.monotonic()
                last_stage = str(latest_prog.get("stage") or "")
                last_key = cur_key
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(f"[GitActions] Progress PATCH failed: {exc}")

    async def _worker() -> tuple:
        patcher_task = asyncio.create_task(_patcher_loop())
        try:
            full_log = ""
            if op == "pull":
                ok, msg, has_conf, full_log = await git_pull_streaming(ws, on_progress=_on_progress)
                level = "success" if ok else ("warning" if has_conf else "error")
            elif op == "push":
                ok, msg, full_log = await git_push_streaming(ws, on_progress=_on_progress)
                level = "success" if ok else "error"
            elif op == "commit_push":
                ok_cm, cm_msg = await asyncio.to_thread(git_commit_all, ws, commit_msg, push_after=False)
                if not ok_cm:
                    ok, msg, level = False, cm_msg, "error"
                else:
                    latest_prog["stage"] = "本地已提交，正在推送远端…"
                    latest_prog["percent"] = 12
                    latest_prog["lines"] = [cm_msg]
                    dirty_evt.set()
                    ok_p, p_msg, full_log = await git_push_streaming(ws, on_progress=_on_progress)
                    if ok_p:
                        ok, msg, level = True, f"{cm_msg} · {p_msg}", "success"
                    else:
                        ok, msg, level = False, f"{cm_msg}，但 {p_msg}", "error"
            else:
                ok, msg, level = False, f"不支持的流式操作: {op}", "error"

            elapsed_total = round(time.monotonic() - started_at, 1)
            final_notice = f"{msg}（耗时 {elapsed_total:.1f}s）"
        except Exception as exc:
            log.error(f"[GitActions] Streaming git op ({op}) crashed: {exc}", exc_info=True)
            final_notice = f"Git {op} 执行异常：{str(exc)[:180]}"
            level = "error"
            full_log = str(exc)
        finally:
            patcher_task.cancel()
            await asyncio.gather(patcher_task, return_exceptions=True)
            with _ACTIVE_OPS_LOCK:
                _ACTIVE_GIT_OPS.pop(lock_key, None)

        final_card = await render_git_card(
            chat_id,
            active_tab="status",
            notice=final_notice,
            notice_level=level,
            workspace_dir=ws,
            op_log=full_log,
        )
        if state["handed_to_bg"]:
            # Ensure Feishu finishes applying synchronous initial running card if op ended right after grace window
            if (time.monotonic() - started_at) < (wait_grace_sec + 0.25):
                await asyncio.sleep(0.2)
            try:
                await _patch_card(final_card)
            except Exception as exc:
                log.error(f"[GitActions] Final git PATCH failed: {exc}")
        return (final_card, level, final_notice[:60])

    worker_task = asyncio.create_task(_worker())

    if wait_grace_sec <= 0.0:
        return ("running", _build_prog_card())

    try:
        res = await asyncio.wait_for(asyncio.shield(worker_task), timeout=wait_grace_sec)
        return ("done", res)
    except asyncio.TimeoutError:
        state["handed_to_bg"] = True
        return ("running", _build_prog_card())


def _launch_streaming_git_op(
    chat_id: str,
    card_message_id: str,
    op: str,
    title: str,
    toast_text: str,
    *,
    commit_msg: str = "",
) -> P2CardActionTriggerResponse:
    """Launch a streaming git pull/push/commit_push with live `□■` progress in the card."""
    if asyncio._get_running_loop() is None and app_state.main_loop and app_state.main_loop.is_running():
        fut = asyncio.run_coroutine_threadsafe(
            _run_streaming_git_op_coroutine(
                chat_id,
                card_message_id,
                op,
                title,
                commit_msg=commit_msg,
                wait_grace_sec=_FAST_SYNC_GRACE_SEC,
            ),
            app_state.main_loop,
        )
        try:
            outcome = fut.result(timeout=2.2)
        except FuturesTimeoutError:
            return P2CardActionTriggerResponse({"toast": {"type": "info", "content": toast_text}})
        except Exception as exc:
            log.error(f"[GitActions] Streaming op launch failed: {exc}", exc_info=True)
            return P2CardActionTriggerResponse({"toast": {"type": "error", "content": f"Git 操作启动失败：{str(exc)[:80]}"}})

        kind, payload = outcome
        if kind == "busy":
            return P2CardActionTriggerResponse({
                "toast": {"type": "warning", "content": f"⏳ 当前仓库正在执行 git {payload}，请稍候…"}
            })

        from cards.common import adapt_card_for_message
        if kind == "done":
            final_card, final_level, final_toast = payload
            return P2CardActionTriggerResponse({
                "card": {"type": "raw", "data": adapt_card_for_message(final_card, message_id=card_message_id)},
                "toast": {"type": final_level, "content": final_toast},
            })
        # kind == "running": synchronously show the live □■ progress card while bg task streams PATCH updates
        return P2CardActionTriggerResponse({
            "card": {"type": "raw", "data": adapt_card_for_message(payload, message_id=card_message_id)},
            "toast": {"type": "info", "content": toast_text},
        })

    # In-loop fallback (e.g. unit tests)
    async def _bg_start():
        outcome = await _run_streaming_git_op_coroutine(
            chat_id,
            card_message_id,
            op,
            title,
            commit_msg=commit_msg,
            wait_grace_sec=0.0,
        )
        if outcome[0] == "running" and card_message_id:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: patch_interactive_card_sdk(card_message_id, outcome[1])
            )

    app_state.schedule_bg_coro(_bg_start, label=f"GitStream:{op}")
    return P2CardActionTriggerResponse({"toast": {"type": "info", "content": toast_text}})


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

    if action == "git_toggle_commit_form":
        show = bool(val.get("show", True))
        return _smart_git_response(
            lambda: render_git_card(chat_id, active_tab="status", show_commit_form=show),
            card_message_id,
            "已展开手动提交表单" if show else "已收起手动提交表单",
        )

    if action == "git_toggle_branch_form":
        show = bool(val.get("show", True))
        try:
            page = max(1, int(val.get("page") or 1))
        except (TypeError, ValueError):
            page = 1
        return _smart_git_response(
            lambda: render_git_card(chat_id, active_tab="branches", page=page, show_branch_form=show),
            card_message_id,
            "已展开新建分支表单" if show else "已收起新建分支表单",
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
        return _launch_streaming_git_op(
            chat_id,
            card_message_id,
            "pull",
            "正在执行 git pull…",
            "⏳ 正在拉取远端更新，卡片将实时刷新进度…",
        )

    if action == "git_push":
        return _launch_streaming_git_op(
            chat_id,
            card_message_id,
            "push",
            "正在执行 git push…",
            "⏳ 正在推送至远端，卡片将实时刷新进度…",
        )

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

        if push_after:
            return _launch_streaming_git_op(
                chat_id,
                card_message_id,
                "commit_push",
                "正在提交并推送远端…",
                "⏳ 正在提交并推送，卡片将实时刷新进度…",
                commit_msg=commit_msg,
            )

        async def _do_commit():
            ws = await _resolve_chat_workspace(chat_id)
            ok, msg = await asyncio.to_thread(git_commit_all, ws, commit_msg, push_after=False)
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
            "正在提交变更...",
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
