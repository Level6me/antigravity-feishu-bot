"""Interactive Feishu Card 2.0 builder for `/git` workspace console + AI synergy."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from cards.common import (
    as_card_v2,
    build_collapsible_panel,
    create_footer,
    sanitize_feishu_markdown,
)

_BRANCH_PAGE_SIZE = 5
_LOG_PAGE_SIZE = 5
_INLINE_FILE_LIMIT = 6


def _truncate(text: str, limit: int = 64) -> str:
    s = str(text or "").strip().replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def format_square_progress_bar(percent: int, width: int = 10) -> str:
    """Format a compact `■`/`□` progress bar (e.g. `■■■■■■□□□□`)."""
    pct = max(0, min(100, int(percent or 0)))
    filled = int(round((pct / 100.0) * width))
    if pct > 0 and filled == 0:
        filled = 1
    if pct < 100 and filled == width:
        filled = width - 1
    return "■" * filled + "□" * (width - filled)


def _btn(
    label: str,
    value: Dict[str, Any],
    *,
    btn_type: str = "default",
    size: str = "small",
    width: str = "fill",
    confirm: Optional[Dict[str, Any]] = None,
    disabled: bool = False,
) -> Dict[str, Any]:
    b: Dict[str, Any] = {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": btn_type,
        "size": size,
        "width": width,
        "value": value,
    }
    if confirm:
        b["confirm"] = confirm
    if disabled:
        b["disabled"] = True
    return b


def _row(
    columns: List[Dict[str, Any]],
    *,
    flex_mode: str = "none",
    spacing: str = "small",
) -> Dict[str, Any]:
    return {
        "tag": "column_set",
        "flex_mode": flex_mode,
        "horizontal_spacing": spacing,
        "columns": columns,
    }


def _col(
    element: Dict[str, Any],
    *,
    weight: int = 1,
    auto: bool = False,
    vertical_align: str = "top",
) -> Dict[str, Any]:
    if auto:
        return {
            "tag": "column",
            "width": "auto",
            "vertical_align": vertical_align,
            "elements": [element],
        }
    return {
        "tag": "column",
        "width": "weighted",
        "weight": weight,
        "vertical_align": vertical_align,
        "elements": [element],
    }


def _build_pager_row(tab: str, cur_page: int, total_pages: int) -> Dict[str, Any]:
    cols: List[Dict[str, Any]] = []
    if cur_page > 1:
        cols.append(
            _col(
                _btn(
                    "⬅️ 上一页",
                    {"action": "git_page", "tab": tab, "page": cur_page - 1},
                )
            )
        )
    cols.append(
        _col(
            _btn(
                f"第 {cur_page} / {total_pages} 页",
                {"action": "git_refresh", "tab": tab, "page": cur_page},
            )
        )
    )
    if cur_page < total_pages:
        cols.append(
            _col(
                _btn(
                    "➡️ 下一页",
                    {"action": "git_page", "tab": tab, "page": cur_page + 1},
                )
            )
        )
    return _row(cols, flex_mode="trisect" if len(cols) == 3 else "bisect")


def _format_file_groups(
    staged: List[Any],
    unstaged: List[Any],
    untracked: List[Any],
    *,
    max_per_group: int = 8,
) -> str:
    lines: List[str] = []
    if staged:
        lines.append(f"🟢 **已暂存 ({len(staged)})**")
        for st_c, fp in staged[:max_per_group]:
            lines.append(f"• `{st_c}` `{_truncate(fp, 56)}`")
        if len(staged) > max_per_group:
            lines.append(f"• *…其余 {len(staged) - max_per_group} 个文件*")
    if unstaged:
        lines.append(f"🟠 **已修改 ({len(unstaged)})**")
        for st_c, fp in unstaged[:max_per_group]:
            lines.append(f"• `{st_c}` `{_truncate(fp, 56)}`")
        if len(unstaged) > max_per_group:
            lines.append(f"• *…其余 {len(unstaged) - max_per_group} 个文件*")
    if untracked:
        lines.append(f"⚪ **未跟踪 ({len(untracked)})**")
        for fp in untracked[:max_per_group]:
            lines.append(f"• `?` `{_truncate(fp, 56)}`")
        if len(untracked) > max_per_group:
            lines.append(f"• *…其余 {len(untracked) - max_per_group} 个文件*")
    return sanitize_feishu_markdown("\n".join(lines))


@as_card_v2
def build_git_panel_card(
    snapshot: Dict[str, Any],
    *,
    active_tab: str = "status",
    page: int = 1,
    branches: Optional[List[Dict[str, Any]]] = None,
    commits: Optional[List[Dict[str, Any]]] = None,
    expanded_commit: str = "",
    commit_detail_text: str = "",
    show_diff: bool = False,
    diff_preview: str = "",
    show_commit_form: bool = False,
    show_branch_form: bool = False,
    notice: str = "",
    notice_level: str = "info",
    can_write: bool = False,
    is_admin_user: bool = False,
    progress: Optional[Dict[str, Any]] = None,
    op_log: str = "",
) -> Dict[str, Any]:
    """Build the `/git` multi-tab interactive Card 2.0 console with AI synergy & live progress."""
    tab = active_tab if active_tab in ("status", "branches", "log") else "status"
    is_repo = bool(snapshot.get("is_repo"))
    repo_name = str(snapshot.get("repo_name") or "Workspace")
    workspace_dir = str(snapshot.get("workspace_dir") or "")
    branch = str(snapshot.get("branch") or "(detached)")
    upstream = str(snapshot.get("upstream") or "")
    ahead = int(snapshot.get("ahead") or 0)
    behind = int(snapshot.get("behind") or 0)
    staged = list(snapshot.get("staged") or [])
    unstaged = list(snapshot.get("unstaged") or [])
    untracked = list(snapshot.get("untracked") or [])
    conflicts = list(snapshot.get("conflicts") or [])
    stash_count = int(snapshot.get("stash_count") or 0)
    head_hash = str(snapshot.get("head_hash") or "")
    head_subject = str(snapshot.get("head_subject") or "")

    has_conflicts = len(conflicts) > 0
    non_conflict_cnt = len(staged) + len(unstaged) + len(untracked)
    total_dirty = len(conflicts) + non_conflict_cnt
    is_dirty = total_dirty > 0

    prog = progress if isinstance(progress, dict) and progress else None
    is_busy = prog is not None
    busy_op = str(prog.get("op") or "") if prog else ""

    if not is_repo:
        header_tpl = "grey"
    elif is_busy:
        header_tpl = "wathet"
    elif has_conflicts:
        header_tpl = "red"
    elif is_dirty:
        header_tpl = "orange"
    elif ahead > 0 or behind > 0:
        header_tpl = "blue"
    else:
        header_tpl = "green"

    elements: List[Dict[str, Any]] = []

    # 0. Optional live progress panel OR completion feedback banner
    if prog:
        p_title = str(prog.get("title") or (f"正在执行 git {busy_op}…" if busy_op else "正在执行 Git 操作…"))
        p_stage = str(prog.get("stage") or "正在连接远端…")
        p_pct = max(0, min(100, int(prog.get("percent") or 0)))
        p_detail = str(prog.get("detail") or "").strip()
        p_elapsed = float(prog.get("elapsed") or 0.0)
        p_lines = [str(x) for x in (prog.get("lines") or []) if str(x).strip()][-5:]

        bar_str = format_square_progress_bar(p_pct, width=10)
        stage_suffix = f"（{sanitize_feishu_markdown(_truncate(p_detail, 48))}）" if p_detail else ""
        prog_md = (
            f"⏳ **{sanitize_feishu_markdown(p_title)}** · 耗时 `{p_elapsed:.1f}s`\n"
            f"`{bar_str}` **{p_pct}%** · {sanitize_feishu_markdown(p_stage)}{stage_suffix}"
        )
        if p_lines:
            safe_recent = "\n".join(p_lines).replace("```", "'''")
            prog_md += f"\n```\n{safe_recent}\n```"
        elements.append({"tag": "markdown", "content": prog_md})
        elements.append({"tag": "hr"})
    elif notice:
        n_icon = {"success": "✅", "error": "❌", "warning": "⚠️"}.get(notice_level, "ℹ️")
        elements.append({"tag": "markdown", "content": f"{n_icon} {sanitize_feishu_markdown(notice)}"})
        if op_log and op_log.strip():
            safe_log = op_log.strip()[-2200:].replace("```", "'''")
            elements.append(
                build_collapsible_panel(
                    "📋 **本次执行日志**",
                    [{"tag": "markdown", "content": f"```\n{safe_log}\n```"}],
                    expanded=(notice_level == "error"),
                )
            )
        elements.append({"tag": "hr"})

    if not is_repo:
        err_txt = str(snapshot.get("error") or "当前活跃工作区不是 Git 仓库")
        elements.append({
            "tag": "markdown",
            "content": (
                f"📂 **当前工作区**：`{workspace_dir}`\n"
                f"⚠️ {sanitize_feishu_markdown(err_txt)}\n\n"
                "<font color='grey'>提示：可使用 `/project` 切换到 Git 仓库目录后再执行 `/git`。</font>"
            ),
        })
        elements.append(create_footer())
        return {
            "config": {"wide_screen_mode": True, "update_multi": True},
            "header": {
                "template": header_tpl,
                "title": {"tag": "plain_text", "content": f"🌿 Git 控制台 · {repo_name}"},
            },
            "elements": elements,
        }

    # 1. Compact two-column repository overview
    sync_line = f"{upstream} · ↑{ahead} ↓{behind}" if upstream else "未关联上游分支"
    if has_conflicts:
        state_title = f"🚨 **{len(conflicts)} 个合并冲突**"
    elif is_dirty:
        state_title = f"🟡 **{total_dirty} 处变更**"
    else:
        state_title = "🟢 **工作区干净**"

    stat_parts: List[str] = []
    if is_dirty:
        stat_parts.append(f"暂存 {len(staged)} · 修改 {len(unstaged)} · 新增 {len(untracked)}")
    else:
        stat_parts.append("无未提交改动")
    if stash_count > 0:
        stat_parts.append(f"Stash {stash_count}")

    elements.append(
        _row(
            [
                _col(
                    {
                        "tag": "markdown",
                        "content": f"🌿 **`{_truncate(branch, 28)}`**\n<font color='grey'>{sanitize_feishu_markdown(sync_line)}</font>",
                    }
                ),
                _col(
                    {
                        "tag": "markdown",
                        "content": f"{state_title}\n<font color='grey'>{' · '.join(stat_parts)}</font>",
                    }
                ),
            ],
            flex_mode="bisect",
        )
    )

    if head_hash:
        elements.append({
            "tag": "markdown",
            "text_size": "notation",
            "content": f"<font color='grey'>🏷️ HEAD `{head_hash}` · {sanitize_feishu_markdown(_truncate(head_subject, 52))}</font>",
        })

    # 2. Single-row compact navigation bar (never wraps)
    status_tab_label = f"状态({total_dirty})" if is_dirty else "状态"
    elements.append(
        _row(
            [
                _col(
                    _btn(
                        status_tab_label,
                        {"action": "git_tab", "tab": "status", "page": 1},
                        btn_type="primary" if tab == "status" else "default",
                    ),
                    weight=3,
                ),
                _col(
                    _btn(
                        "分支",
                        {"action": "git_tab", "tab": "branches", "page": 1},
                        btn_type="primary" if tab == "branches" else "default",
                    ),
                    weight=2,
                ),
                _col(
                    _btn(
                        "提交",
                        {"action": "git_tab", "tab": "log", "page": 1},
                        btn_type="primary" if tab == "log" else "default",
                    ),
                    weight=2,
                ),
                _col(
                    _btn(
                        "🔄",
                        {"action": "git_refresh", "tab": tab, "page": page},
                        width="default",
                    ),
                    auto=True,
                ),
            ]
        )
    )
    elements.append({"tag": "hr"})

    # 3. Tab content
    if tab == "status":
        # 3a. Changed files overview
        if has_conflicts:
            c_lines = [f"🚨 **合并冲突 ({len(conflicts)})**"]
            for fp in conflicts[:8]:
                c_lines.append(f"• `{_truncate(fp, 56)}`")
            if len(conflicts) > 8:
                c_lines.append(f"• *…其余 {len(conflicts) - 8} 个冲突文件*")
            elements.append({"tag": "markdown", "content": sanitize_feishu_markdown("\n".join(c_lines))})

        if non_conflict_cnt > 0:
            if non_conflict_cnt <= _INLINE_FILE_LIMIT:
                elements.append({
                    "tag": "markdown",
                    "content": _format_file_groups(staged, unstaged, untracked, max_per_group=6),
                })
            else:
                elements.append(
                    build_collapsible_panel(
                        f"📂 **变更文件清单**（共 {non_conflict_cnt} 个：暂存 {len(staged)} · 修改 {len(unstaged)} · 未跟踪 {len(untracked)}）",
                        [
                            {
                                "tag": "markdown",
                                "content": _format_file_groups(staged, unstaged, untracked, max_per_group=10),
                            }
                        ],
                        expanded=False,
                    )
                )
        elif not has_conflicts:
            elements.append({"tag": "markdown", "content": "✨ **工作区干净** — 当前分支无未提交改动。"})

        # 3b. Optional Diff preview inside bordered panel
        if show_diff:
            if diff_preview:
                safe_diff = diff_preview.replace("```", "'''")
                diff_body = f"```diff\n{safe_diff}\n```"
            else:
                diff_body = "<font color='grey'>暂无可展示的文本 Diff（可能仅含未跟踪文件或二进制改动）。</font>"
            elements.append(
                build_collapsible_panel(
                    "🔍 **Diff 变更预览**",
                    [{"tag": "markdown", "content": diff_body}],
                    expanded=True,
                )
            )

        # 3c. Row 1: Aligned Sync & Diff toolbar
        row1_cols: List[Dict[str, Any]] = []
        if can_write:
            pull_label = "⏳ Pull 中…" if (is_busy and busy_op == "pull") else (f"⬇️ Pull({behind})" if behind > 0 else "⬇️ Pull")
            push_label = "⏳ Push 中…" if (is_busy and busy_op in ("push", "commit_push")) else (f"⬆️ Push({ahead})" if ahead > 0 else "⬆️ Push")
            row1_cols.append(
                _col(
                    _btn(
                        pull_label,
                        {"action": "git_pull"},
                        btn_type="primary" if (behind > 0 and not is_busy) else "default",
                        disabled=is_busy,
                    )
                )
            )
            row1_cols.append(
                _col(
                    _btn(
                        push_label,
                        {"action": "git_push"},
                        btn_type="primary" if (ahead > 0 and not is_dirty and not is_busy) else "default",
                        disabled=is_busy,
                    )
                )
            )
        if is_dirty:
            row1_cols.append(
                _col(
                    _btn(
                        "🔼 收起 Diff" if show_diff else "🔍 Diff",
                        {"action": "git_diff_toggle", "show": not show_diff},
                    )
                )
            )
        if row1_cols:
            fm1 = "trisect" if len(row1_cols) == 3 else ("bisect" if len(row1_cols) == 2 else "none")
            elements.append(_row(row1_cols, flex_mode=fm1))

        # 3d. Row 2: Aligned Stash toolbar (only when relevant)
        stash_cols: List[Dict[str, Any]] = []
        if can_write and is_dirty:
            stash_cols.append(_col(_btn("📦 暂存 Stash", {"action": "git_stash", "op": "push"}, disabled=is_busy)))
        if can_write and stash_count > 0:
            stash_cols.append(_col(_btn(f"📤 弹出 Stash({stash_count})", {"action": "git_stash", "op": "pop"}, disabled=is_busy)))
        if stash_cols:
            elements.append(_row(stash_cols, flex_mode="bisect" if len(stash_cols) == 2 else "none"))

        # 3e. AI Synergy Section (Scheme 4)
        ai_cols: List[Dict[str, Any]] = []
        if has_conflicts and can_write:
            ai_cols.append(
                _col(
                    _btn("🛠️ AI 解决冲突", {"action": "git_ai_resolve_conflict"}, btn_type="danger", disabled=is_busy)
                )
            )
        elif is_dirty and can_write:
            ai_cols.append(
                _col(
                    _btn("✨ AI 生成并提交", {"action": "git_ai_commit"}, btn_type="primary", disabled=is_busy)
                )
            )
        if is_dirty or has_conflicts:
            ai_cols.append(
                _col(
                    _btn(
                        "🔍 AI 审查变更",
                        {"action": "git_ai_review"},
                        btn_type="primary" if not ai_cols else "default",
                    )
                )
            )
        if ai_cols:
            elements.append({"tag": "hr"})
            elements.append({
                "tag": "markdown",
                "text_size": "notation",
                "content": "<font color='grey'>🤖 AI 协同（点击将触发主 Agent 自动执行）</font>",
            })
            elements.append(_row(ai_cols, flex_mode="bisect" if len(ai_cols) == 2 else "none"))

        # 3f. On-demand Manual Commit Form (top-level form; Feishu Card 2.0 forbids form inside collapsible_panel)
        if can_write and is_dirty and not has_conflicts and not is_busy:
            if not show_commit_form:
                elements.append(
                    _row([
                        _col(
                            _btn(
                                "📝 手动提交（自定义 Commit 信息）",
                                {"action": "git_toggle_commit_form", "show": True},
                            )
                        )
                    ])
                )
            else:
                elements.append({"tag": "hr"})
                elements.append(
                    _row([
                        _col(
                            {"tag": "markdown", "content": "📝 **手动提交** <font color='grey'>（自动 `git add -A`）</font>"},
                            weight=1,
                            vertical_align="center",
                        ),
                        _col(
                            _btn("✖ 收起", {"action": "git_toggle_commit_form", "show": False}, width="default"),
                            auto=True,
                            vertical_align="center",
                        ),
                    ])
                )
                elements.append({
                    "tag": "form",
                    "name": "git_commit_form",
                    "elements": [
                        {
                            "tag": "input",
                            "name": "commit_message",
                            "required": True,
                            "width": "fill",
                            "max_length": 200,
                            "label": {"tag": "plain_text", "content": "提交信息 (Commit Message)"},
                            "placeholder": {"tag": "plain_text", "content": "如：feat(git): refine interactive card layout"},
                        },
                        {
                            "tag": "select_static",
                            "name": "commit_mode",
                            "initial_option": "commit_only",
                            "placeholder": {"tag": "plain_text", "content": "提交后动作"},
                            "options": [
                                {"text": {"tag": "plain_text", "content": "📝 仅本地提交 (Commit)"}, "value": "commit_only"},
                                {"text": {"tag": "plain_text", "content": "🚀 提交并推送远端 (Commit & Push)"}, "value": "commit_push"},
                            ],
                        },
                        _row([
                            _col({
                                "tag": "button",
                                "name": "git_commit_submit_btn",
                                "text": {"tag": "plain_text", "content": "✅ 立即提交"},
                                "type": "primary",
                                "size": "small",
                                "width": "fill",
                                "action_type": "form_submit",
                                "value": {"action": "git_commit_submit"},
                            })
                        ]),
                    ],
                })

        # 3g. Collapsible Danger Drawer (admin-only discard with confirmation modal)
        if is_admin_user and unstaged and not is_busy:
            discard_btn = _btn(
                "↩️ 放弃所有未暂存修改 (git checkout -- .)",
                {"action": "git_discard"},
                btn_type="danger",
                confirm={
                    "title": {"tag": "plain_text", "content": "确认放弃未暂存修改？"},
                    "text": {
                        "tag": "plain_text",
                        "content": "将执行 git checkout -- .，丢弃所有已跟踪文件的未暂存修改且不可恢复。确定继续吗？",
                    },
                },
            )
            elements.append(
                build_collapsible_panel(
                    "⚠️ **危险操作**（放弃本地未暂存修改）",
                    [_row([_col(discard_btn)])],
                    expanded=False,
                )
            )

    elif tab == "branches":
        all_branches = list(branches or [])
        total_pages = max(1, math.ceil(len(all_branches) / _BRANCH_PAGE_SIZE))
        cur_page = max(1, min(int(page or 1), total_pages))
        page_items = all_branches[(cur_page - 1) * _BRANCH_PAGE_SIZE : cur_page * _BRANCH_PAGE_SIZE]

        if not page_items:
            elements.append({"tag": "markdown", "content": "📭 *暂无本地分支记录。*"})
        else:
            elements.append({
                "tag": "markdown",
                "text_size": "notation",
                "content": f"<font color='grey'>🌿 本地分支 · 共 {len(all_branches)} 个（第 {cur_page}/{total_pages} 页）</font>",
            })
            for idx, b in enumerate(page_items):
                b_name = str(b.get("name") or "")
                is_cur = bool(b.get("current"))
                icon = "🌟" if is_cur else "🌿"
                cur_tag = " · `当前`" if is_cur else ""
                meta = f"`{b.get('hash', '')}` · {b.get('rel_time', '')} · {_truncate(b.get('subject', ''), 36)}"
                b_md = f"{icon} **`{_truncate(b_name, 32)}`**{cur_tag}\n<font color='grey'>{sanitize_feishu_markdown(meta)}</font>"

                cols: List[Dict[str, Any]] = [_col({"tag": "markdown", "content": b_md}, weight=1)]
                if can_write and not is_cur:
                    cols.append(
                        _col(
                            _btn(
                                "切换",
                                {"action": "git_checkout", "branch": b_name, "page": cur_page},
                                width="default",
                            ),
                            auto=True,
                            vertical_align="center",
                        )
                    )
                elements.append(_row(cols))
                if idx < len(page_items) - 1:
                    elements.append({"tag": "hr"})

            if total_pages > 1:
                elements.append({"tag": "hr"})
                elements.append(_build_pager_row("branches", cur_page, total_pages))

        if can_write:
            elements.append({"tag": "hr"})
            if not show_branch_form:
                elements.append(
                    _row([
                        _col(
                            _btn(
                                "➕ 新建并切换分支",
                                {"action": "git_toggle_branch_form", "show": True, "page": cur_page},
                            )
                        )
                    ])
                )
            else:
                elements.append(
                    _row([
                        _col({"tag": "markdown", "content": "➕ **新建并切换分支**"}, weight=1, vertical_align="center"),
                        _col(
                            _btn(
                                "✖ 收起",
                                {"action": "git_toggle_branch_form", "show": False, "page": cur_page},
                                width="default",
                            ),
                            auto=True,
                            vertical_align="center",
                        ),
                    ])
                )
                elements.append({
                    "tag": "form",
                    "name": "git_create_branch_form",
                    "elements": [
                        {
                            "tag": "input",
                            "name": "new_branch_name",
                            "required": True,
                            "width": "fill",
                            "max_length": 100,
                            "label": {"tag": "plain_text", "content": "新分支名称"},
                            "placeholder": {"tag": "plain_text", "content": "例如：feat/new-git-console"},
                        },
                        _row([
                            _col({
                                "tag": "button",
                                "name": "git_create_branch_btn",
                                "text": {"tag": "plain_text", "content": "🌿 创建并切换"},
                                "type": "primary",
                                "size": "small",
                                "width": "fill",
                                "action_type": "form_submit",
                                "value": {"action": "git_create_branch_submit"},
                            })
                        ]),
                    ],
                })

    else:
        # TAB 3: COMMIT LOG
        all_commits = list(commits or [])
        total_pages = max(1, math.ceil(len(all_commits) / _LOG_PAGE_SIZE))
        cur_page = max(1, min(int(page or 1), total_pages))
        page_items = all_commits[(cur_page - 1) * _LOG_PAGE_SIZE : cur_page * _LOG_PAGE_SIZE]

        if not page_items:
            elements.append({"tag": "markdown", "content": "📭 *当前仓库暂无提交历史。*"})
        else:
            elements.append({
                "tag": "markdown",
                "text_size": "notation",
                "content": f"<font color='grey'>📜 最近提交 · 共 {len(all_commits)} 条（第 {cur_page}/{total_pages} 页）</font>",
            })
            for idx, cm in enumerate(page_items):
                sh = str(cm.get("short_hash") or "")
                is_exp = bool(expanded_commit and expanded_commit == sh)
                header_md = (
                    f"**`{sh}`** {sanitize_feishu_markdown(_truncate(cm.get('subject', ''), 48))}\n"
                    f"<font color='grey'>{sanitize_feishu_markdown(str(cm.get('author') or ''))} · {cm.get('rel_time', '')}</font>"
                )
                elements.append(
                    _row(
                        [
                            _col({"tag": "markdown", "content": header_md}, weight=1),
                            _col(
                                _btn(
                                    "🔼 收起" if is_exp else "详情",
                                    {
                                        "action": "git_commit_detail",
                                        "hash": "" if is_exp else sh,
                                        "page": cur_page,
                                    },
                                    btn_type="primary" if is_exp else "default",
                                    width="default",
                                ),
                                auto=True,
                                vertical_align="center",
                            ),
                        ]
                    )
                )
                # Render expanded commit detail at FULL width below the row (never squeezed in a narrow column)
                if is_exp and commit_detail_text:
                    safe_det = commit_detail_text.replace("```", "'''")
                    elements.append({
                        "tag": "markdown",
                        "content": f"```\n{safe_det}\n```",
                    })
                if idx < len(page_items) - 1:
                    elements.append({"tag": "hr"})

            if total_pages > 1:
                elements.append({"tag": "hr"})
                elements.append(_build_pager_row("log", cur_page, total_pages))

    elements.append(create_footer())
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": header_tpl,
            "title": {"tag": "plain_text", "content": f"🌿 Git 控制台 · {repo_name}"},
        },
        "elements": elements,
    }
