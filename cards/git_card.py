"""Interactive Feishu card builder for `/git` workspace console + AI synergy."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from cards.common import create_footer, sanitize_feishu_markdown

_BRANCH_PAGE_SIZE = 8
_LOG_PAGE_SIZE = 8


def _truncate(text: str, limit: int = 80) -> str:
    s = str(text or "").strip().replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 1] + "…"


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
    notice: str = "",
    notice_level: str = "info",
    can_write: bool = False,
    is_admin_user: bool = False,
) -> Dict[str, Any]:
    """Build the `/git` multi-tab interactive console card with AI synergy controls."""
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
    is_dirty = bool(staged or unstaged or untracked or conflicts)

    if not is_repo:
        header_tpl = "grey"
    elif has_conflicts:
        header_tpl = "red"
    elif is_dirty:
        header_tpl = "orange"
    else:
        header_tpl = "green"

    elements: List[Dict[str, Any]] = []

    if notice:
        n_icon = {"success": "✅", "error": "❌", "warning": "⚠️"}.get(notice_level, "💡")
        elements.append({"tag": "markdown", "content": f"{n_icon} {sanitize_feishu_markdown(notice)}"})

    if not is_repo:
        err_txt = str(snapshot.get("error") or "当前活跃工作区不是 Git 仓库")
        elements.append({
            "tag": "markdown",
            "content": (
                f"📂 **当前工作区**：`{workspace_dir}`\n"
                f"⚠️ {sanitize_feishu_markdown(err_txt)}\n\n"
                "提示：可使用 `/project` 切换到 Git 仓库目录后再执行 `/git`。"
            ),
        })
        elements.append(create_footer())
        return {
            "config": {"wide_screen_mode": True, "update_multi": True},
            "header": {"template": header_tpl, "title": {"tag": "plain_text", "content": f"🌿 Git 控制台 · {repo_name}"}},
            "elements": elements,
        }

    # Top overview bar
    sync_badges = []
    if upstream:
        sync_badges.append(f"远端 `{upstream}` (↑{ahead} / ↓{behind})")
    else:
        sync_badges.append("未关联上游分支")
    if stash_count > 0:
        sync_badges.append(f"📦 Stash: {stash_count}")
    status_badge = (
        f"🚨 **存在 {len(conflicts)} 个合并冲突**"
        if has_conflicts
        else (f"🟡 **工作区有变更**（暂存 {len(staged)} · 修改 {len(unstaged)} · 未跟踪 {len(untracked)}）" if is_dirty else "🟢 **工作区干净**")
    )
    head_line = f"`{head_hash}` {_truncate(head_subject, 64)}" if head_hash else "（暂无提交）"
    elements.append({
        "tag": "markdown",
        "content": (
            f"📂 **仓库**：`{repo_name}` · 🌿 **分支**：`{branch}` · {' · '.join(sync_badges)}\n"
            f"🏷️ **HEAD**：{sanitize_feishu_markdown(head_line)}\n"
            f"📌 **状态**：{status_badge}"
        ),
    })

    # Top tab bar
    tab_actions = [
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "📊 状态与提交"},
            "type": "primary" if tab == "status" else "default",
            "value": {"action": "git_tab", "tab": "status", "page": 1},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🌿 分支管理"},
            "type": "primary" if tab == "branches" else "default",
            "value": {"action": "git_tab", "tab": "branches", "page": 1},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "📜 提交历史"},
            "type": "primary" if tab == "log" else "default",
            "value": {"action": "git_tab", "tab": "log", "page": 1},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🔄 刷新"},
            "type": "default",
            "value": {"action": "git_refresh", "tab": tab, "page": page},
        },
    ]
    elements.append({"tag": "action", "layout": "flow", "actions": tab_actions})
    elements.append({"tag": "hr"})

    if tab == "status":
        # File changes summary
        change_lines: List[str] = []
        if conflicts:
            change_lines.append("🚨 **冲突文件**：")
            for fp in conflicts[:8]:
                change_lines.append(f"  • `{fp}`")
        if staged:
            change_lines.append(f"🟢 **已暂存 ({len(staged)})**：")
            for st_c, fp in staged[:8]:
                change_lines.append(f"  • `[{st_c}]` `{fp}`")
            if len(staged) > 8:
                change_lines.append(f"  • *…其余 {len(staged) - 8} 个文件*")
        if unstaged:
            change_lines.append(f"🟠 **未暂存修改 ({len(unstaged)})**：")
            for st_c, fp in unstaged[:8]:
                change_lines.append(f"  • `[{st_c}]` `{fp}`")
            if len(unstaged) > 8:
                change_lines.append(f"  • *…其余 {len(unstaged) - 8} 个文件*")
        if untracked:
            change_lines.append(f"⚪ **未跟踪文件 ({len(untracked)})**：")
            for fp in untracked[:6]:
                change_lines.append(f"  • `{fp}`")
            if len(untracked) > 6:
                change_lines.append(f"  • *…其余 {len(untracked) - 6} 个文件*")

        if change_lines:
            elements.append({"tag": "markdown", "content": "\n".join(change_lines)})
        else:
            elements.append({"tag": "markdown", "content": "✨ 当前分支工作区无未提交改动。"})

        if show_diff and diff_preview:
            safe_diff = diff_preview.replace("```", "'''")
            elements.append({"tag": "markdown", "content": f"```diff\n{safe_diff}\n```"})

        # Sync & Diff actions
        op_actions: List[Dict[str, Any]] = []
        if can_write:
            op_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": f"⬇️ Pull{f' ({behind})' if behind else ''}"},
                "type": "primary" if behind > 0 else "default",
                "value": {"action": "git_pull"},
            })
            op_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": f"⬆️ Push{f' ({ahead})' if ahead else ''}"},
                "type": "primary" if ahead > 0 and not is_dirty else "default",
                "value": {"action": "git_push"},
            })
        if is_dirty:
            op_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔼 收起 Diff" if show_diff else "🔍 查看 Diff"},
                "type": "default",
                "value": {"action": "git_diff_toggle", "show": not show_diff},
            })
        if can_write and is_dirty:
            op_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": "📦 Stash 暂存"},
                "type": "default",
                "value": {"action": "git_stash", "op": "push"},
            })
        if can_write and stash_count > 0:
            op_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": f"📤 Stash 弹出 ({stash_count})"},
                "type": "default",
                "value": {"action": "git_stash", "op": "pop"},
            })
        if op_actions:
            elements.append({"tag": "action", "layout": "flow", "actions": op_actions})

        # AI Synergy Row (Scheme 4)
        ai_actions: List[Dict[str, Any]] = []
        if has_conflicts and can_write:
            ai_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🛠️ AI 协助解决冲突"},
                "type": "danger",
                "value": {"action": "git_ai_resolve_conflict"},
            })
        if is_dirty:
            if can_write and not has_conflicts:
                ai_actions.append({
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "✨ AI 生成 Commit 并提交"},
                    "type": "primary",
                    "value": {"action": "git_ai_commit"},
                })
            ai_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔍 AI 审查当前变更"},
                "type": "default",
                "value": {"action": "git_ai_review"},
            })
        if ai_actions:
            elements.append({"tag": "hr"})
            elements.append({"tag": "markdown", "content": "🤖 **AI 协同快捷操作**（按需触发主 Agent 深度处理）："})
            elements.append({"tag": "action", "layout": "flow", "actions": ai_actions})

        # Inline commit form when dirty and writable
        if can_write and is_dirty and not has_conflicts:
            elements.append({"tag": "hr"})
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
                        "label": {"tag": "plain_text", "content": "快速提交（自动 git add -A）"},
                        "placeholder": {"tag": "plain_text", "content": "例如：feat(git): add interactive git console"},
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
                    {
                        "tag": "column_set",
                        "flex_mode": "none",
                        "columns": [
                            {
                                "tag": "column",
                                "width": "auto",
                                "elements": [
                                    {
                                        "tag": "button",
                                        "name": "git_commit_submit_btn",
                                        "text": {"tag": "plain_text", "content": "✅ 立即提交"},
                                        "type": "primary",
                                        "action_type": "form_submit",
                                        "value": {"action": "git_commit_submit"},
                                    }
                                ],
                            }
                        ],
                    },
                ],
            })

        if is_admin_user and unstaged:
            elements.append({
                "tag": "action",
                "layout": "flow",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "↩️ 放弃未暂存修改"},
                        "type": "danger",
                        "confirm": {
                            "title": {"tag": "plain_text", "content": "确认放弃未暂存修改？"},
                            "text": {"tag": "plain_text", "content": "将执行 `git checkout -- .`，丢弃所有已跟踪文件的未暂存修改且不可恢复。确定继续吗？"},
                        },
                        "value": {"action": "git_discard"},
                    }
                ],
            })

    elif tab == "branches":
        all_branches = list(branches or [])
        total_pages = max(1, math.ceil(len(all_branches) / _BRANCH_PAGE_SIZE))
        cur_page = max(1, min(int(page or 1), total_pages))
        page_items = all_branches[(cur_page - 1) * _BRANCH_PAGE_SIZE : cur_page * _BRANCH_PAGE_SIZE]

        if not page_items:
            elements.append({"tag": "markdown", "content": "📭 暂无本地分支记录。"})
        else:
            elements.append({
                "tag": "markdown",
                "content": f"🌿 **本地分支列表**（第 {cur_page}/{total_pages} 页 · 共 {len(all_branches)} 个）：",
            })
            for b in page_items:
                b_name = b.get("name", "")
                is_cur = bool(b.get("current"))
                tag_str = "🌟 **(当前)**" if is_cur else ""
                b_desc = f"**`{b_name}`** {tag_str}\n<font color='grey'>`{b.get('hash', '')}` · {b.get('rel_time', '')} · {_truncate(b.get('subject', ''), 48)}</font>"
                cols: List[Dict[str, Any]] = [
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "elements": [{"tag": "markdown", "content": sanitize_feishu_markdown(b_desc)}],
                    }
                ]
                if can_write and not is_cur:
                    cols.append({
                        "tag": "column",
                        "width": "auto",
                        "vertical_align": "center",
                        "elements": [
                            {
                                "tag": "button",
                                "size": "small",
                                "text": {"tag": "plain_text", "content": "切换"},
                                "type": "default",
                                "value": {"action": "git_checkout", "branch": b_name, "page": cur_page},
                            }
                        ],
                    })
                elements.append({"tag": "column_set", "flex_mode": "none", "columns": cols})

            if total_pages > 1:
                p_btns = []
                if cur_page > 1:
                    p_btns.append({
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "◀️ 上一页"},
                        "type": "default",
                        "value": {"action": "git_page", "tab": "branches", "page": cur_page - 1},
                    })
                if cur_page < total_pages:
                    p_btns.append({
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": f"下一页 ({cur_page}/{total_pages}) ▶️"},
                        "type": "default",
                        "value": {"action": "git_page", "tab": "branches", "page": cur_page + 1},
                    })
                elements.append({"tag": "action", "layout": "flow", "actions": p_btns})

        if can_write:
            elements.append({"tag": "hr"})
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
                        "label": {"tag": "plain_text", "content": "新建并切换分支"},
                        "placeholder": {"tag": "plain_text", "content": "例如：feat/new-git-console"},
                    },
                    {
                        "tag": "column_set",
                        "flex_mode": "none",
                        "columns": [
                            {
                                "tag": "column",
                                "width": "auto",
                                "elements": [
                                    {
                                        "tag": "button",
                                        "name": "git_create_branch_btn",
                                        "text": {"tag": "plain_text", "content": "🌿 创建并切换"},
                                        "type": "primary",
                                        "action_type": "form_submit",
                                        "value": {"action": "git_create_branch_submit"},
                                    }
                                ],
                            }
                        ],
                    },
                ],
            })

    else:
        # TAB 3: COMMIT LOG
        all_commits = list(commits or [])
        total_pages = max(1, math.ceil(len(all_commits) / _LOG_PAGE_SIZE))
        cur_page = max(1, min(int(page or 1), total_pages))
        page_items = all_commits[(cur_page - 1) * _LOG_PAGE_SIZE : cur_page * _LOG_PAGE_SIZE]

        if not page_items:
            elements.append({"tag": "markdown", "content": "📭 当前仓库暂无提交历史。"})
        else:
            elements.append({
                "tag": "markdown",
                "content": f"📜 **最近提交记录**（第 {cur_page}/{total_pages} 页 · 共 {len(all_commits)} 条）：",
            })
            for cm in page_items:
                sh = cm.get("short_hash", "")
                is_exp = bool(expanded_commit and expanded_commit == sh)
                line_md = (
                    f"**`{sh}`** {_truncate(cm.get('subject', ''), 64)}\n"
                    f"<font color='grey'>{cm.get('author', '')} · {cm.get('rel_time', '')}</font>"
                )
                if is_exp and commit_detail_text:
                    safe_det = commit_detail_text.replace("```", "'''")
                    line_md += f"\n```\n{safe_det}\n```"
                elements.append({
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "elements": [{"tag": "markdown", "content": sanitize_feishu_markdown(line_md)}],
                        },
                        {
                            "tag": "column",
                            "width": "auto",
                            "vertical_align": "top",
                            "elements": [
                                {
                                    "tag": "button",
                                    "size": "small",
                                    "text": {"tag": "plain_text", "content": "🔼 收起" if is_exp else "🔍 详情"},
                                    "type": "primary" if is_exp else "default",
                                    "value": {
                                        "action": "git_commit_detail",
                                        "hash": "" if is_exp else sh,
                                        "page": cur_page,
                                    },
                                }
                            ],
                        },
                    ],
                })

            if total_pages > 1:
                p_btns = []
                if cur_page > 1:
                    p_btns.append({
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "◀️ 上一页"},
                        "type": "default",
                        "value": {"action": "git_page", "tab": "log", "page": cur_page - 1},
                    })
                if cur_page < total_pages:
                    p_btns.append({
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": f"下一页 ({cur_page}/{total_pages}) ▶️"},
                        "type": "default",
                        "value": {"action": "git_page", "tab": "log", "page": cur_page + 1},
                    })
                elements.append({"tag": "action", "layout": "flow", "actions": p_btns})

    elements.append(create_footer())
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": header_tpl,
            "title": {"tag": "plain_text", "content": f"🌿 Git 控制台 · {repo_name}"},
        },
        "elements": elements,
    }
