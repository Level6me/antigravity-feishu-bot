"""Interactive Feishu card builder for Antigravity Desktop conversation management (`/desktop list`)."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from cards.common import create_footer, as_card_v2

_PAGE_SIZE = 5


def _truncate(text: str, limit: int = 90) -> str:
    s = (text or "").strip().replace("\n", " ")
    if len(s) <= limit:
        return s
    return s[: limit - 1] + "…"


@as_card_v2
def build_desktop_panel_card(
    conversations: List[Dict[str, Any]],
    *,
    active_tab: str = "list",
    filter_mode: str = "all",
    page: int = 1,
    bound_conv_id: str = "",
    expanded_id: str = "",
    expanded_preview: str = "",
    search_query: str = "",
    search_hits: Optional[List[Dict[str, Any]]] = None,
    agent_tree: Optional[Dict[str, Any]] = None,
    ls_health: Optional[Dict[str, Any]] = None,
    auto_pull: bool = False,
    notify_on: bool = False,
    current_project_name: str = "",
    current_project_id: str = "",
    notice: str = "",
    notice_level: str = "info",
) -> Dict[str, Any]:
    """Build interactive Feishu card panel for `/desktop list`.

    Tabs:
      - `list`: Paginated Desktop conversations with filter, bind, pull, and detail expand.
      - `tree`: Parent-child subagent execution tree.
      - `tools`: Inline search form, follow-up prompt injection form, and automation switches.
    """
    all_convs = list(conversations or [])
    total_cnt = len(all_convs)
    running_cnt = sum(1 for c in all_convs if c.get("run_state") == "RUN_STATE_RUNNING")

    tab = active_tab if active_tab in ("list", "tree", "tools") else "list"
    ls_info = ls_health if isinstance(ls_health, dict) else {}
    ls_online = bool(ls_info.get("online"))
    ls_addr = str(ls_info.get("ls_address") or "").strip()

    elements: List[Dict[str, Any]] = []

    # 1. Feedback / status banner
    if notice:
        icon = {"success": "✅", "warning": "⚠️", "error": "❌"}.get(notice_level, "ℹ️")
        elements.append({"tag": "markdown", "content": f"{icon} {notice}"})
        elements.append({"tag": "hr"})

    ls_badge = (
        f"🟢 LS 在线 (`{ls_addr}`)"
        if ls_online
        else (f"🔴 LS 离线 (`{ls_addr}`)" if ls_addr else "⚪ 未检测到活跃 LS（本地目录模式）")
    )
    bound_badge = f"🔗 已绑定 `{bound_conv_id[:8]}`" if bound_conv_id else "🔗 未绑定会话"
    auto_badge = "自动拉取: 开" if auto_pull else "自动拉取: 关"
    notify_badge = "完成推送: 开" if notify_on else "完成推送: 关"
    elements.append({
        "tag": "markdown",
        "content": f"{ls_badge} · {bound_badge}\n⚙️ *{auto_badge} · {notify_badge}*",
    })

    # 2. Top navigation bar
    nav_actions: List[Dict[str, Any]] = [
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": f"{'▶ ' if tab == 'list' else ''}📋 会话列表 ({total_cnt})"},
            "type": "primary" if tab == "list" else "default",
            "value": {"action": "desktop_tab", "tab": "list", "filter": filter_mode, "page": 1, "q": search_query},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": f"{'▶ ' if tab == 'tree' else ''}🌳 Agent 树"},
            "type": "primary" if tab == "tree" else "default",
            "value": {"action": "desktop_tab", "tab": "tree", "filter": filter_mode, "page": page, "q": search_query},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": f"{'▶ ' if tab == 'tools' else ''}🔍 检索 / 续聊"},
            "type": "primary" if tab == "tools" else "default",
            "value": {"action": "desktop_tab", "tab": "tools", "filter": filter_mode, "page": page, "q": search_query},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🔄 刷新"},
            "type": "default",
            "value": {"action": "desktop_refresh", "tab": tab, "filter": filter_mode, "page": page, "q": search_query},
        },
    ]
    elements.append({"tag": "action", "layout": "flow", "actions": nav_actions})
    elements.append({"tag": "hr"})

    # 3. Tab content
    if tab == "list":
        f_norm = filter_mode if filter_mode in ("all", "project", "running", "bound") else "all"

        if search_query:
            elements.append({
                "tag": "markdown",
                "content": f"🔍 **全文检索关键词**：`{search_query}`（命中 {len(search_hits or [])} 条）",
            })
            elements.append({
                "tag": "action",
                "layout": "flow",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "✖️ 清除检索过滤"},
                        "type": "default",
                        "value": {"action": "desktop_search_clear", "filter": "all"},
                    }
                ],
            })
            items_source = [
                {
                    "id": h.get("conv_id", ""),
                    "title": h.get("title") or f"会话 {str(h.get('conv_id', ''))[:8]}",
                    "run_state": "SEARCH_HIT",
                    "snippet": h.get("snippet", ""),
                    "role": h.get("role", ""),
                    "update_time": "",
                }
                for h in (search_hits or [])
            ]
        else:
            proj_convs = [
                c for c in all_convs
                if (current_project_id and c.get("project_id") == current_project_id)
                or (not current_project_id and bound_conv_id and c.get("id") == bound_conv_id)
            ]
            filter_actions = [
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": f"{'● ' if f_norm == 'all' else ''}全部 ({total_cnt})"},
                    "type": "primary" if f_norm == "all" else "default",
                    "value": {"action": "desktop_filter", "filter": "all"},
                },
            ]
            if current_project_name:
                p_label = _truncate(current_project_name, 14)
                filter_actions.append({
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": f"{'● ' if f_norm == 'project' else ''}📁 {p_label} ({len(proj_convs)})"},
                    "type": "primary" if f_norm == "project" else "default",
                    "value": {"action": "desktop_filter", "filter": "project"},
                })
            filter_actions.extend([
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": f"{'● ' if f_norm == 'running' else ''}🟢 运行中 ({running_cnt})"},
                    "type": "primary" if f_norm == "running" else "default",
                    "value": {"action": "desktop_filter", "filter": "running"},
                },
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": f"{'● ' if f_norm == 'bound' else ''}🔗 已绑定"},
                    "type": "primary" if f_norm == "bound" else "default",
                    "value": {"action": "desktop_filter", "filter": "bound"},
                },
            ])
            elements.append({"tag": "action", "layout": "flow", "actions": filter_actions})

            if f_norm == "project":
                items_source = proj_convs
            elif f_norm == "running":
                items_source = [c for c in all_convs if c.get("run_state") == "RUN_STATE_RUNNING"]
            elif f_norm == "bound":
                items_source = [c for c in all_convs if bound_conv_id and c.get("id") == bound_conv_id]
            else:
                items_source = all_convs

        total_pages = max(1, math.ceil(len(items_source) / _PAGE_SIZE))
        cur_page = max(1, min(int(page or 1), total_pages))
        page_items = items_source[(cur_page - 1) * _PAGE_SIZE : cur_page * _PAGE_SIZE]

        if not page_items:
            if f_norm == "project" and not current_project_id:
                empty_msg = f"当前项目 `{current_project_name}` 尚未在 Antigravity 桌面端中注册，可前往 `/project` 点击「🖥️ 桌面端打开当前项目」或直接点击下方「🖥️ 接力新会话」。"
            elif total_cnt == 0:
                empty_msg = "未发现 Antigravity 桌面端会话记录，可点击下方「🖥️ 接力新会话」发起。"
            else:
                empty_msg = "当前筛选/检索条件下没有匹配的桌面端会话。"
            elements.append({"tag": "markdown", "content": f"ℹ️ *{empty_msg}*"})
        else:
            for idx, conv in enumerate(page_items, start=(cur_page - 1) * _PAGE_SIZE + 1):
                cid = str(conv.get("id") or "")
                short_id = cid[:8] if cid else "unknown"
                title = _truncate(str(conv.get("title") or f"会话 {short_id}"), 75)
                r_state = str(conv.get("run_state") or "UNKNOWN")
                if r_state == "RUN_STATE_RUNNING":
                    st_badge = "🟢 运行中"
                elif r_state == "RUN_STATE_IDLE":
                    st_badge = "⚪ 空闲"
                elif r_state == "SEARCH_HIT":
                    st_badge = f"🔍 命中[{conv.get('role') or '内容'}]"
                else:
                    st_badge = "📁 本地"

                is_bound = bool(bound_conv_id and cid == bound_conv_id)
                bound_tag = " · **🔗 当前绑定**" if is_bound else ""
                upd_time = str(conv.get("update_time") or "").strip()
                time_tag = f" · `{upd_time[:16]}`" if upd_time else ""

                line = f"**{idx}. {title}**\n`{short_id}` · {st_badge}{bound_tag}{time_tag}"
                if conv.get("snippet"):
                    line += f"\n> {_truncate(str(conv['snippet']), 130)}"
                if expanded_id and cid == expanded_id:
                    tags = conv.get("tags") or []
                    tag_line = f"\n🏷️ 标签：`{', '.join(str(t) for t in tags[:6])}`" if tags else ""
                    prev_line = f"\n💬 最新摘录：{_truncate(expanded_preview, 220)}" if expanded_preview else ""
                    line += f"\n🆔 完整 ID：`{cid}`{tag_line}{prev_line}"

                elements.append({"tag": "markdown", "content": line})

                item_actions: List[Dict[str, Any]] = [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "✅ 已绑定" if is_bound else "🔗 绑定"},
                        "type": "primary" if is_bound else "default",
                        "value": {
                            "action": "desktop_bind",
                            "conv_id": cid,
                            "filter": f_norm,
                            "page": cur_page,
                            "q": search_query,
                        },
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🔄 拉回飞书"},
                        "type": "default",
                        "value": {
                            "action": "desktop_pull",
                            "conv_id": cid,
                            "filter": f_norm,
                            "page": cur_page,
                            "q": search_query,
                        },
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🔼 收起" if (expanded_id == cid) else "📄 详情"},
                        "type": "default",
                        "value": {
                            "action": "desktop_detail",
                            "conv_id": "" if (expanded_id == cid) else cid,
                            "filter": f_norm,
                            "page": cur_page,
                            "q": search_query,
                        },
                    },
                ]
                elements.append({"tag": "action", "layout": "flow", "actions": item_actions})

        if total_pages > 1:
            elements.append({"tag": "hr"})
            pager: List[Dict[str, Any]] = []
            if cur_page > 1:
                pager.append({
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "⬅️ 上一页"},
                    "type": "default",
                    "value": {"action": "desktop_page", "filter": f_norm, "page": cur_page - 1, "q": search_query},
                })
            pager.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": f"第 {cur_page} / {total_pages} 页"},
                "type": "default",
                "value": {"action": "desktop_refresh", "tab": "list", "filter": f_norm, "page": cur_page, "q": search_query},
            })
            if cur_page < total_pages:
                pager.append({
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "➡️ 下一页"},
                    "type": "default",
                    "value": {"action": "desktop_page", "filter": f_norm, "page": cur_page + 1, "q": search_query},
                })
            elements.append({"tag": "action", "layout": "flow", "actions": pager})

    elif tab == "tree":
        t_data = agent_tree if isinstance(agent_tree, dict) else {}
        roots = t_data.get("roots") or []
        children_map = t_data.get("children_map") or {}
        if not roots:
            elements.append({"tag": "markdown", "content": "🌳 *当前未检测到桌面端 Agent 会话树。*"})
        else:
            lines = [
                f"🌳 **桌面端 Agent 执行树**（共 {t_data.get('total_count', len(roots))} 个，运行中 {t_data.get('running_count', 0)} 个）：\n"
            ]
            for r in roots[:10]:
                rid = str(r.get("id") or "")
                icon = "🟢" if r.get("run_state") == "RUN_STATE_RUNNING" else "⚪"
                mark = " 🔗" if bound_conv_id and rid == bound_conv_id else ""
                lines.append(f"• {icon} `{rid[:8]}` {_truncate(str(r.get('title') or ''), 55)}{mark}")
                for ch in (children_map.get(rid) or [])[:5]:
                    cid_ch = str(ch.get("id") or "")
                    c_icon = "🟢" if ch.get("run_state") == "RUN_STATE_RUNNING" else "▫️"
                    lines.append(f"  └─ {c_icon} `{cid_ch[:8]}` {_truncate(str(ch.get('title') or ''), 50)}")
            elements.append({"tag": "markdown", "content": "\n".join(lines)})

    else:  # tab == "tools"
        # Form 1: Full-text search
        elements.append({
            "tag": "form",
            "name": "desktop_search_form",
            "elements": [
                {"tag": "markdown", "content": "🔍 **全文检索桌面端历史会话**"},
                {
                    "tag": "input",
                    "name": "search_query",
                    "placeholder": {"tag": "plain_text", "content": "输入关键词（匹配标题与正文）"},
                    "default_value": search_query or "",
                    "width": "fill",
                },
                {
                    "tag": "button",
                    "name": "desktop_search_btn",
                    "text": {"tag": "plain_text", "content": "🔍 立即检索"},
                    "type": "primary",
                    "action_type": "form_submit",
                    "value": {"action": "desktop_search_submit"},
                },
            ],
        })
        elements.append({"tag": "hr"})
        # Form 2: Follow-up message injection
        target_label = f"当前绑定会话 `{bound_conv_id[:8]}`" if bound_conv_id else "新建桌面端会话"
        elements.append({
            "tag": "form",
            "name": "desktop_send_form",
            "elements": [
                {"tag": "markdown", "content": f"🚀 **向桌面端发送续聊指令**（目标：{target_label}）"},
                {
                    "tag": "input",
                    "name": "prompt_text",
                    "placeholder": {"tag": "plain_text", "content": "输入追加任务或续聊指令..."},
                    "width": "fill",
                },
                {
                    "tag": "button",
                    "name": "desktop_send_btn",
                    "text": {"tag": "plain_text", "content": "🚀 发送至桌面端"},
                    "type": "primary",
                    "action_type": "form_submit",
                    "value": {"action": "desktop_send_submit"},
                },
            ],
        })

    # 4. Global quick control bar at bottom
    elements.append({"tag": "hr"})
    footer_actions: List[Dict[str, Any]] = [
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🔔 完成推送: 开" if notify_on else "🔕 完成推送: 关"},
            "type": "primary" if notify_on else "default",
            "value": {"action": "desktop_toggle_notify", "tab": tab, "filter": filter_mode, "page": page, "q": search_query},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🔄 自动拉取: 开" if auto_pull else "⏸️ 自动拉取: 关"},
            "type": "primary" if auto_pull else "default",
            "value": {"action": "desktop_toggle_auto", "tab": tab, "filter": filter_mode, "page": page, "q": search_query},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🖥️ 接力新会话"},
            "type": "default",
            "value": {"action": "desktop_handoff_new", "tab": tab, "filter": filter_mode, "page": page},
        },
    ]
    if bound_conv_id:
        footer_actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🧹 解绑"},
            "type": "danger",
            "value": {"action": "desktop_unlink", "tab": tab, "filter": filter_mode, "page": page},
        })
    elements.append({"tag": "action", "layout": "flow", "actions": footer_actions})
    elements.append(create_footer())

    header_tpl = "green" if (ls_online and running_cnt > 0) else "blue"
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": header_tpl,
            "title": {"tag": "plain_text", "content": "🖥️ Antigravity 桌面端会话总控面板"},
        },
        "elements": elements,
    }
