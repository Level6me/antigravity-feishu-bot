"""Card builders: projects."""

import os
import re
from datetime import datetime
from config import WORKSPACE_ROOT
from logger import log

from cards.common import create_footer, as_card_v2

def _quick_git_branch(path: str) -> str:
    """Read `.git/HEAD` directly in <0.1ms without spawning a git subprocess."""
    try:
        head_file = os.path.join(path, ".git", "HEAD")
        if os.path.isfile(head_file):
            with open(head_file, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read(256).strip()
            if raw.startswith("ref: refs/heads/"):
                return raw[len("ref: refs/heads/"):]
            return raw[:8]
    except Exception:
        pass
    return ""


@as_card_v2
def build_dir_browser_card(
    active_project_path,
    recent_projects=None,
    recent_page=1,
    workspace_root=None,
    ignored_projects=None,
    active_form="",
    notice="",
):
    elements = []

    proj_root = workspace_root if workspace_root else WORKSPACE_ROOT

    desktop_mode = False
    desktop_real_paths = set()
    desktop_projects = []
    following_desktop_root = False
    try:
        import config as _cfg
        desktop_mode = _cfg.is_desktop_flavor()
        if desktop_mode:
            from utils.desktop_bridge import (
                get_desktop_active_project_path,
                get_desktop_scratch_dir,
                list_desktop_projects,
                resolve_default_desktop_workspace_root,
            )
            desktop_projects = list_desktop_projects()
            desktop_real_paths = {dp["real_path"] for dp in desktop_projects if dp.get("real_path")}
            proj_root = resolve_default_desktop_workspace_root(workspace_root)
            scratch_dir = get_desktop_scratch_dir()
            following_desktop_root = (
                os.path.normpath(os.path.abspath(proj_root)) == os.path.normpath(os.path.abspath(scratch_dir))
            )
            if str(active_project_path or "").strip() in ("", "默认", "Default") or not os.path.exists(str(active_project_path)):
                active_project_path = get_desktop_active_project_path() or proj_root
    except Exception:
        desktop_mode = False

    active_branch = _quick_git_branch(active_project_path) if (active_project_path and os.path.isdir(str(active_project_path))) else ""
    branch_badge = f"  ·  🌿 `{active_branch}`" if active_branch else ""

    if desktop_mode:
        root_label = "⚙️ **项目根目录（跟随桌面端）**" if following_desktop_root else "⚙️ **新建/克隆默认目录**"
        header_md = (
            "🖥️ **项目列表来源**：Antigravity 桌面端项目库（与桌面端双向同步）\n"
            f"📂 **当前活跃工作区**：`{active_project_path}`{branch_badge}\n"
            f"{root_label}：`{proj_root}`"
        )
    else:
        header_md = (
            f"⚙️ **公共项目根目录**：`{proj_root}`\n"
            f"📂 **当前活跃工作区**：`{active_project_path}`{branch_badge}"
        )
    if notice:
        header_md += f"\n\n💡 {notice}"
    elements.append({"tag": "markdown", "content": header_md})

    if desktop_mode:
        # 严格 2×2 等宽网格：第 1 行项目操作，第 2 行目录与桌面联动
        top_actions = [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔼 收起新建" if active_form == "create" else "➕ 新建 / 克隆"},
                "type": "primary" if active_form != "create" else "default",
                "value": {
                    "action": "toggle_project_form",
                    "form": "" if active_form == "create" else "create",
                    "page": recent_page,
                },
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔼 返回桌面库" if active_form == "import" else "📥 导入本地"},
                "type": "primary" if active_form == "import" else "default",
                "value": {
                    "action": "toggle_project_form",
                    "form": "" if active_form == "import" else "import",
                    "page": 1,
                },
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔼 收起路径" if active_form == "root" else "⚙️ 项目根目录"},
                "type": "primary" if active_form == "root" else "default",
                "value": {
                    "action": "toggle_project_form",
                    "form": "" if active_form == "root" else "root",
                    "page": recent_page,
                },
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "💬 桌面会话"},
                "type": "default",
                "value": {"action": "user_choice", "choice": "/desktop", "label": "查看桌面会话"},
            },
        ]
    else:
        top_actions = [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔼 收起新建框" if active_form == "create" else "➕ 新建 / 克隆项目"},
                "type": "primary" if active_form != "create" else "default",
                "value": {
                    "action": "toggle_project_form",
                    "form": "" if active_form == "create" else "create",
                    "page": recent_page,
                },
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔼 收起路径框" if active_form == "root" else "⚙️ 设置根目录"},
                "type": "default" if active_form != "root" else "primary",
                "value": {
                    "action": "toggle_project_form",
                    "form": "" if active_form == "root" else "root",
                    "page": recent_page,
                },
            },
        ]

    elements.append({
        "tag": "action",
        "layout": "flow",
        "actions": top_actions,
    })

    if active_form == "create":
        elements.append({
            "tag": "form",
            "name": "project_create_form",
            "elements": [
                {
                    "tag": "input",
                    "name": "project_target",
                    "label": {"tag": "plain_text", "content": "新项目名称、Git 仓库 URL 或已有目录绝对路径"},
                    "placeholder": {"tag": "plain_text", "content": "例如：my-new-app 或 https://github.com/org/repo.git"},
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
                                    "name": "proj_create_submit",
                                    "text": {"tag": "plain_text", "content": "✅ 创建并切换工作区"},
                                    "type": "primary",
                                    "action_type": "form_submit",
                                    "value": {"action": "project_create_submit", "parent_path": proj_root},
                                }
                            ],
                        }
                    ],
                },
            ],
        })
    elif active_form == "root":
        elements.append({
            "tag": "form",
            "name": "project_root_form",
            "elements": [
                {
                    "tag": "input",
                    "name": "workspace_root_input",
                    "default_value": str(proj_root),
                    "label": {"tag": "plain_text", "content": "公共项目根目录绝对路径"},
                    "placeholder": {"tag": "plain_text", "content": "例如：/home/ubuntu/projects"},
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
                                    "name": "proj_root_submit",
                                    "text": {"tag": "plain_text", "content": "✅ 保存根目录"},
                                    "type": "primary",
                                    "action_type": "form_submit",
                                    "value": {"action": "project_root_submit"},
                                }
                            ],
                        }
                    ],
                },
            ],
        })

    elements.append({"tag": "hr"})

    # 桌面端模式：直接沿用 Antigravity 桌面端项目库（不再扫描 proj_root 下的无关系统/用户目录）
    # CLI 模式：保持原逻辑，扫描项目根目录 proj_root 下子目录 + recent_projects
    scanned_map = {}
    if desktop_mode:
        existing_reals = set()
        for dp in desktop_projects:
            dp_path = dp.get("path") or ""
            dp_real = dp.get("real_path") or ""
            if not dp_path or (ignored_projects and dp_path in ignored_projects):
                continue
            if dp_real and dp_real not in existing_reals:
                scanned_map[dp_path] = dp.get("name") or os.path.basename(dp_path) or dp_path
                existing_reals.add(dp_real)
        # 若当前活跃工作区是具体项目目录（非默认根目录及用户主目录）且尚未在桌面库中，也保留展示避免迷失
        act_str = str(active_project_path or "").strip()
        home_real = os.path.realpath(os.path.expanduser("~"))
        if (
            act_str
            and act_str not in ("默认", "Default", "/")
            and os.path.isdir(act_str)
            and os.path.realpath(act_str) not in (os.path.realpath(proj_root), home_real)
            and os.path.realpath(act_str) not in existing_reals
            and not (ignored_projects and act_str in ignored_projects)
        ):
            scanned_map[act_str] = os.path.basename(act_str) or act_str
    else:
        try:
            for name in os.listdir(proj_root):
                if name.startswith('.') or name in ["venv", "downloads", "__pycache__", "node_modules"]:
                    continue
                full_path = os.path.join(proj_root, name)
                if ignored_projects and full_path in ignored_projects:
                    continue
                if os.path.isdir(full_path):
                    scanned_map[full_path] = name
        except Exception as e:
            log.error(f"Failed to scan project root: {e}")

        if recent_projects:
            for p in recent_projects:
                if ignored_projects and p in ignored_projects:
                    continue
                if os.path.exists(p) and os.path.isdir(p) and p != "/" and p not in scanned_map:
                    scanned_map[p] = os.path.basename(p) or p

    recent_rank = {p: idx for idx, p in enumerate(recent_projects or [])}

    def _proj_sort_key(item):
        name, full_p = item
        is_act = 0 if full_p == active_project_path else 1
        rec_idx = recent_rank.get(full_p, 999)
        is_desk = 0 if (desktop_mode and os.path.realpath(full_p) in desktop_real_paths) else 1
        return (is_act, rec_idx, is_desk, name.lower())

    all_projects = sorted(
        [(nm, fp) for fp, nm in scanned_map.items()],
        key=_proj_sort_key,
    )

    show_desktop_import = bool(desktop_mode and (active_form == "import" or not all_projects))

    if show_desktop_import:
        candidates = []
        try:
            from utils.desktop_bridge import discover_desktop_candidate_projects
            exclude_reals = set(desktop_real_paths)
            for _, fp in all_projects:
                if fp and os.path.exists(fp):
                    exclude_reals.add(os.path.realpath(fp))
            for ig in (ignored_projects or []):
                if ig and os.path.exists(ig):
                    exclude_reals.add(os.path.realpath(ig))
            candidates = discover_desktop_candidate_projects(
                exclude_real_paths=exclude_reals,
                workspace_root=proj_root,
                limit=48,
            )
        except Exception as e:
            log.debug(f"Failed to discover desktop candidate projects: {e}")

        if candidates:
            items_per_page = 6
            total_items = len(candidates)
            total_pages = max(1, (total_items + items_per_page - 1) // items_per_page)
            page = max(1, min(int(recent_page or 1), total_pages))

            if not all_projects and active_form != "import":
                title_md = (
                    "📭 *当前 Antigravity 桌面端尚未添加任何项目；以下已自动发现你的桌面历史工作区与本地代码仓库，点击「➕ 导入并切换」即可一键同步至桌面端：*\n\n"
                    f"📥 **可一键导入的本地项目** (第 {page}/{total_pages} 页 · 共 {total_items} 个)："
                )
            else:
                title_md = (
                    f"📥 **发现可一键导入至 Antigravity 桌面端的本地项目** (第 {page}/{total_pages} 页 · 共 {total_items} 个)："
                )
            elements.append({"tag": "markdown", "content": title_md})

            start_idx = (page - 1) * items_per_page
            for cand in candidates[start_idx:start_idx + items_per_page]:
                c_path = cand["path"]
                c_name = cand["name"]
                c_src = cand.get("source") or "local_repo"
                if c_src == "desktop_scratch":
                    src_icon = "✨"
                    src_label = " · 桌面默认目录"
                elif c_src == "desktop_history":
                    src_icon = "🕘"
                    src_label = " · 桌面会话"
                else:
                    src_icon = "📦"
                    src_label = ""
                p_branch = _quick_git_branch(c_path)
                br_tag = f" `({p_branch})`" if p_branch else ""
                elements.append({
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": f"{src_icon} **{c_name}**{br_tag}{src_label}\n*`{c_path}`*",
                                }
                            ],
                        },
                        {
                            "tag": "column",
                            "width": "auto",
                            "vertical_align": "center",
                            "elements": [
                                {
                                    "tag": "button",
                                    "size": "small",
                                    "text": {"tag": "plain_text", "content": "➕ 导入并切换"},
                                    "type": "primary",
                                    "value": {"action": "select_project", "path": c_path, "page": 1},
                                }
                            ],
                        },
                    ],
                })

            page_actions = []
            form_tag = "import" if active_form == "import" else ""
            if page > 1:
                page_actions.append({
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "◀️ 上一页"},
                    "type": "default",
                    "value": {
                        "action": "browse_recent_page",
                        "page": page - 1,
                        "current_path": active_project_path,
                        "form": form_tag,
                    },
                })
            if page < total_pages:
                page_actions.append({
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "下一页 ▶️"},
                    "type": "default",
                    "value": {
                        "action": "browse_recent_page",
                        "page": page + 1,
                        "current_path": active_project_path,
                        "form": form_tag,
                    },
                })
            if page_actions:
                elements.append({"tag": "action", "actions": page_actions})
        else:
            empty_tip = (
                "✅ *常用代码目录与桌面历史工作区中的本地项目均已导入，或暂未发现新项目；可点击上方「➕ 新建 / 克隆项目」手动输入目录路径。*"
                if active_form == "import"
                else "📭 *当前 Antigravity 桌面端尚未添加任何项目，请点击上方「➕ 新建 / 克隆项目」输入项目名、Git 仓库地址或已有本地目录即可添加并同步至桌面端！*"
            )
            elements.append({"tag": "markdown", "content": empty_tip})
    elif all_projects:
        items_per_page = 6
        total_items = len(all_projects)
        total_pages = max(1, (total_items + items_per_page - 1) // items_per_page)
        page = max(1, min(int(recent_page or 1), total_pages))

        list_title = (
            f"🖥️ **Antigravity 桌面端项目列表** (第 {page}/{total_pages} 页 · 共 {total_items} 个)："
            if desktop_mode
            else f"📁 **项目选择列表** (第 {page}/{total_pages} 页 · 共 {total_items} 个，常用置顶)："
        )
        elements.append({
            "tag": "markdown",
            "content": list_title
        })

        start_idx = (page - 1) * items_per_page
        page_items = all_projects[start_idx:start_idx + items_per_page]

        for name, p in page_items:
            is_active = (p == active_project_path)
            is_recent = p in recent_rank and not is_active
            is_desktop_proj = bool(desktop_mode and os.path.realpath(p) in desktop_real_paths)
            desk_tag = " 🖥️" if is_desktop_proj else ""
            p_branch = _quick_git_branch(p)
            br_tag = f" `({p_branch})`" if p_branch else ""
            if is_active:
                name_display = f"🌟 **{name} (当前活跃)**{desk_tag}{br_tag}"
            elif is_recent:
                name_display = f"🕘 **{name}**{desk_tag}{br_tag}"
            else:
                name_display = f"📁 **{name}**{desk_tag}{br_tag}"

            columns = [
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "elements": [
                        {
                            "tag": "markdown",
                            "content": f"{name_display}\n*`{p}`*"
                        }
                    ]
                }
            ]

            if not is_active:
                columns.append({
                    "tag": "column",
                    "width": "auto",
                    "vertical_align": "center",
                    "elements": [
                        {
                            "tag": "button",
                            "size": "small",
                            "text": {"tag": "plain_text", "content": "切换"},
                            "type": "primary",
                            "value": {"action": "select_project", "path": p, "page": page}
                        }
                    ]
                })
                columns.append({
                    "tag": "column",
                    "width": "auto",
                    "vertical_align": "center",
                    "elements": [
                        {
                            "tag": "button",
                            "size": "small",
                            "text": {"tag": "plain_text", "content": "🙈 隐藏"},
                            "type": "default",
                            "confirm": {
                                "title": {"tag": "plain_text", "content": "从列表隐藏项目"},
                                "text": {"tag": "plain_text", "content": f"仅将「{name}」移出飞书面板列表，不会删除磁盘上的任何代码文件。确定隐藏吗？"}
                            },
                            "value": {"action": "remove_project_from_list", "path": p, "page": page}
                        }
                    ]
                })
            else:
                if desktop_mode and os.path.isdir(str(p)):
                    active_btn = {
                        "tag": "button",
                        "size": "small",
                        "text": {"tag": "plain_text", "content": "🖥️ 桌面打开"},
                        "type": "default",
                        "value": {"action": "open_project_in_desktop", "path": str(p)},
                    }
                else:
                    active_btn = {
                        "tag": "button",
                        "size": "small",
                        "text": {"tag": "plain_text", "content": "✅ 当前活跃"},
                        "type": "default",
                        "disabled": True,
                    }
                columns.append({
                    "tag": "column",
                    "width": "auto",
                    "vertical_align": "center",
                    "elements": [active_btn],
                })

            elements.append({
                "tag": "column_set",
                "flex_mode": "none",
                "columns": columns
            })

        page_actions = []
        if page > 1:
            page_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": "◀️ 上一页"},
                "type": "default",
                "value": {"action": "browse_recent_page", "page": page - 1, "current_path": active_project_path}
            })
        if page < total_pages:
            page_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": "下一页 ▶️"},
                "type": "default",
                "value": {"action": "browse_recent_page", "page": page + 1, "current_path": active_project_path}
            })

        if page_actions:
            elements.append({
                "tag": "action",
                "actions": page_actions
            })
    else:
        empty_tip = (
            "📭 *当前 Antigravity 桌面端尚未添加任何项目，请点击上方「➕ 新建 / 克隆项目」输入项目名、Git 仓库地址或已有本地目录即可添加并同步至桌面端！*"
            if desktop_mode
            else "📭 *当前没有可用的项目，请点击上方「➕ 新建 / 克隆项目」创建！*"
        )
        elements.append({
            "tag": "markdown",
            "content": empty_tip
        })

    elements.append(create_footer())

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {"content": "📁 项目管理器", "tag": "plain_text"}
        },
        "elements": elements
    }
