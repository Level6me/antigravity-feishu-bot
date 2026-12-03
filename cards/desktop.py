"""Interactive Feishu card builder for Antigravity Desktop conversation management (`/desktop list`)."""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional

from cards.common import as_card_v2, build_collapsible_panel, create_footer

_PAGE_SIZE = 5


def _truncate(text: str, limit: int = 90) -> str:
    s = (text or "").strip().replace("\n", " ")
    if len(s) <= limit:
        return s
    return s[: limit - 1] + "…"


def _format_short_time(raw: str) -> str:
    """Format ISO-like timestamp into compact mobile-friendly `MM-DD HH:MM`."""
    s = (raw or "").strip()
    if not s:
        return ""
    m = re.match(r"^\d{4}-(\d{2}-\d{2})[T ](\d{2}:\d{2})", s)
    if m:
        return f"{m.group(1)} {m.group(2)}"
    return s[:16]


def _format_compact_tokens(num: int) -> str:
    n = max(0, int(num or 0))
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _format_ctx_badge(ctx: Optional[Dict[str, Any]]) -> str:
    if not isinstance(ctx, dict) or not ctx.get("total_tokens"):
        return ""
    pct = float(ctx.get("total_pct") or 0.0)
    tok_s = _format_compact_tokens(int(ctx.get("total_tokens") or 0))
    dot = "🔴" if pct >= 80.0 else ("🟠" if pct >= 50.0 else "🟢")
    prefix = "~" if ctx.get("source") == "pb_est" else ""
    return f" · {dot} {prefix}{tok_s}({pct:.1f}%)"


def _format_ctx_detail(ctx: Optional[Dict[str, Any]]) -> str:
    if not isinstance(ctx, dict) or not ctx.get("total_tokens"):
        return ""
    total_tok = int(ctx.get("total_tokens") or 0)
    max_tok = int(ctx.get("max_tokens") or 1_000_000)
    pct = float(ctx.get("total_pct") or 0.0)
    filled = max(0, min(8, int(round((pct / 100.0) * 8))))
    bar = "🟩" * filled + "⬜" * (8 - filled)
    steps = int(ctx.get("steps_count") or 0)
    step_s = f" · {steps} 步" if steps > 0 else " · 估算"
    return f"\n📊 上下文：{bar} `{_format_compact_tokens(total_tok)} / {_format_compact_tokens(max_tok)}` ({pct:.1f}%{step_s})"


def _btn(
    label: str,
    value: Dict[str, Any],
    *,
    btn_type: str = "default",
    size: str = "small",
    width: str = "fill",
) -> Dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": btn_type,
        "size": size,
        "width": width,
        "value": value,
    }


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


def _col(element: Dict[str, Any], *, weight: int = 1, auto: bool = False) -> Dict[str, Any]:
    if auto:
        return {"tag": "column", "width": "auto", "elements": [element]}
    return {"tag": "column", "width": "weighted", "weight": weight, "elements": [element]}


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
    app_running = bool(ls_info.get("app_running", ls_online))
    ls_addr = str(ls_info.get("ls_address") or "").strip()

    elements: List[Dict[str, Any]] = []

    # 1. Feedback / status banner (single compact line)
    if notice:
        icon = {"success": "✅", "warning": "⚠️", "error": "❌"}.get(notice_level, "ℹ️")
        elements.append({"tag": "markdown", "content": f"{icon} {notice}"})
        elements.append({"tag": "hr"})

    if ls_online:
        ls_badge = "🟢 桌面端在线"
    elif app_running:
        ls_badge = "🟡 桌面端启动中"
    else:
        ls_badge = "🔴 桌面端未启动"
    bound_badge = f"🔗 已绑定 `{bound_conv_id[:8]}`" if bound_conv_id else "未绑定会话"
    elements.append({
        "tag": "markdown",
        "content": f"{ls_badge} · {bound_badge}",
    })

    if not ls_online and not app_running:
        elements.append(
            _row([
                _col(
                    _btn(
                        "🚀 启动 Antigravity",
                        {
                            "action": "desktop_launch_app",
                            "tab": tab,
                            "filter": filter_mode,
                            "page": page,
                            "q": search_query,
                        },
                        btn_type="primary",
                        size="medium",
                    )
                )
            ])
        )

    # 2. Single-row compact navigation bar
    elements.append(
        _row([
            _col(
                _btn(
                    f"会话({total_cnt})",
                    {"action": "desktop_tab", "tab": "list", "filter": filter_mode, "page": 1, "q": search_query},
                    btn_type="primary" if tab == "list" else "default",
                ),
                weight=3,
            ),
            _col(
                _btn(
                    "Agent树",
                    {"action": "desktop_tab", "tab": "tree", "filter": filter_mode, "page": page, "q": search_query},
                    btn_type="primary" if tab == "tree" else "default",
                ),
                weight=3,
            ),
            _col(
                _btn(
                    "检索",
                    {"action": "desktop_tab", "tab": "tools", "filter": filter_mode, "page": page, "q": search_query},
                    btn_type="primary" if tab == "tools" else "default",
                ),
                weight=2,
            ),
            _col(
                _btn(
                    "🔄",
                    {"action": "desktop_refresh", "tab": tab, "filter": filter_mode, "page": page, "q": search_query},
                    width="default",
                ),
                auto=True,
            ),
        ])
    )
    elements.append({"tag": "hr"})

    # 3. Tab content
    if tab == "list":
        f_norm = filter_mode if filter_mode in ("all", "project", "running", "bound") else "all"

        if search_query:
            elements.append(
                _row([
                    _col(
                        {"tag": "markdown", "content": f"🔍 `{search_query}`（命中 {len(search_hits or [])} 条）"},
                        weight=3,
                    ),
                    _col(
                        _btn("✖ 清除", {"action": "desktop_search_clear", "filter": "all"}, width="default"),
                        auto=True,
                    ),
                ])
            )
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
            filter_cols: List[Dict[str, Any]] = [
                _col(
                    _btn(
                        f"全部({total_cnt})",
                        {"action": "desktop_filter", "filter": "all"},
                        btn_type="primary" if f_norm == "all" else "default",
                    )
                ),
            ]
            if current_project_name:
                filter_cols.append(
                    _col(
                        _btn(
                            f"当前项目({len(proj_convs)})",
                            {"action": "desktop_filter", "filter": "project"},
                            btn_type="primary" if f_norm == "project" else "default",
                        )
                    )
                )
            filter_cols.append(
                _col(
                    _btn(
                        f"运行中({running_cnt})",
                        {"action": "desktop_filter", "filter": "running"},
                        btn_type="primary" if f_norm == "running" else "default",
                    )
                )
            )
            elements.append(
                _row(filter_cols, flex_mode="trisect" if len(filter_cols) == 3 else "bisect")
            )

            if f_norm == "project":
                if current_project_name:
                    elements.append({
                        "tag": "markdown",
                        "text_size": "notation",
                        "content": f"<font color='grey'>📁 当前项目：{current_project_name}</font>",
                    })
                items_source = proj_convs
            elif f_norm == "running":
                items_source = [c for c in all_convs if c.get("run_state") == "RUN_STATE_RUNNING"]
            elif f_norm == "bound":
                items_source = [c for c in all_convs if bound_conv_id and c.get("id") == bound_conv_id]
            else:
                if bound_conv_id:
                    pinned = [c for c in all_convs if c.get("id") == bound_conv_id]
                    others = [c for c in all_convs if c.get("id") != bound_conv_id]
                    items_source = pinned + others
                else:
                    items_source = all_convs

        total_pages = max(1, math.ceil(len(items_source) / _PAGE_SIZE))
        cur_page = max(1, min(int(page or 1), total_pages))
        page_items = items_source[(cur_page - 1) * _PAGE_SIZE : cur_page * _PAGE_SIZE]

        if not page_items:
            if f_norm == "project" and not current_project_id:
                empty_msg = f"当前项目 `{current_project_name}` 暂无桌面会话，可点击下方「🖥️ 推送当前会话」同步到桌面端。"
            elif total_cnt == 0:
                empty_msg = "暂无桌面端会话记录，可点击下方「🖥️ 推送当前会话」同步到桌面端。"
            else:
                empty_msg = "当前条件下暂无匹配的桌面端会话。"
            elements.append({"tag": "markdown", "content": f"ℹ️ *{empty_msg}*"})
        else:
            for idx, conv in enumerate(page_items, start=(cur_page - 1) * _PAGE_SIZE + 1):
                cid = str(conv.get("id") or "")
                short_id = cid[:8] if cid else "unknown"
                title = _truncate(str(conv.get("title") or f"会话 {short_id}"), 60)
                r_state = str(conv.get("run_state") or "UNKNOWN")
                if r_state == "RUN_STATE_RUNNING":
                    st_badge = "🟢 运行中"
                elif r_state == "RUN_STATE_IDLE":
                    st_badge = "⚪ 空闲"
                elif r_state == "SEARCH_HIT":
                    st_badge = f"🔍 {conv.get('role') or '命中'}"
                else:
                    st_badge = "📁 本地"

                is_bound = bool(bound_conv_id and cid == bound_conv_id)
                bound_prefix = "🔗 " if is_bound else ""
                upd_short = _format_short_time(str(conv.get("update_time") or ""))
                time_tag = f" · {upd_short}" if upd_short else ""

                ctx_stats = conv.get("context_stats")
                if ctx_stats is None and cid:
                    try:
                        from utils.desktop_bridge import get_desktop_conversation_context_stats
                        ctx_stats = get_desktop_conversation_context_stats(cid)
                    except Exception:
                        ctx_stats = None
                ctx_badge = _format_ctx_badge(ctx_stats)

                line = f"**{idx}. {bound_prefix}{title}**\n<font color='grey'>{st_badge} · {short_id}{time_tag}{ctx_badge}</font>"
                if conv.get("snippet"):
                    line += f"\n> {_truncate(str(conv['snippet']), 120)}"
                if expanded_id and cid == expanded_id:
                    tags = conv.get("tags") or []
                    tag_line = f"\n🏷️ `{', '.join(str(t) for t in tags[:6])}`" if tags else ""
                    ctx_detail = _format_ctx_detail(ctx_stats)
                    prev_line = f"\n💬 {_truncate(expanded_preview, 200)}" if expanded_preview else ""
                    line += f"\n🆔 `{cid}`{ctx_detail}{tag_line}{prev_line}"

                elements.append({"tag": "markdown", "content": line})

                elements.append(
                    _row(
                        [
                            _col(
                                _btn(
                                    "✅ 已绑" if is_bound else "🔗 绑定",
                                    {
                                        "action": "desktop_bind",
                                        "conv_id": cid,
                                        "filter": f_norm,
                                        "page": cur_page,
                                        "q": search_query,
                                    },
                                    btn_type="primary" if is_bound else "default",
                                )
                            ),
                            _col(
                                _btn(
                                    "🔄 拉回",
                                    {
                                        "action": "desktop_pull",
                                        "conv_id": cid,
                                        "filter": f_norm,
                                        "page": cur_page,
                                        "q": search_query,
                                    },
                                )
                            ),
                            _col(
                                _btn(
                                    "🔼 收起" if (expanded_id == cid) else "📄 详情",
                                    {
                                        "action": "desktop_detail",
                                        "conv_id": "" if (expanded_id == cid) else cid,
                                        "filter": f_norm,
                                        "page": cur_page,
                                        "q": search_query,
                                    },
                                )
                            ),
                        ],
                        flex_mode="trisect",
                    )
                )

        if total_pages > 1:
            elements.append({"tag": "hr"})
            pager_cols: List[Dict[str, Any]] = []
            if cur_page > 1:
                pager_cols.append(
                    _col(
                        _btn(
                            "⬅️ 上一页",
                            {"action": "desktop_page", "filter": f_norm, "page": cur_page - 1, "q": search_query},
                        )
                    )
                )
            pager_cols.append(
                _col(
                    _btn(
                        f"第 {cur_page} / {total_pages} 页",
                        {"action": "desktop_refresh", "tab": "list", "filter": f_norm, "page": cur_page, "q": search_query},
                    )
                )
            )
            if cur_page < total_pages:
                pager_cols.append(
                    _col(
                        _btn(
                            "➡️ 下一页",
                            {"action": "desktop_page", "filter": f_norm, "page": cur_page + 1, "q": search_query},
                        )
                    )
                )
            elements.append(
                _row(pager_cols, flex_mode="trisect" if len(pager_cols) == 3 else "bisect")
            )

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

    # 4. Primary bottom CTA + collapsible automation settings
    elements.append({"tag": "hr"})
    cta_cols: List[Dict[str, Any]] = [
        _col(
            _btn(
                "🖥️ 推送当前会话",
                {"action": "desktop_handoff_new", "tab": tab, "filter": filter_mode, "page": page},
                btn_type="primary" if (ls_online or app_running) else "default",
                size="medium",
            ),
            weight=3,
        ),
    ]
    if bound_conv_id:
        cta_cols.append(
            _col(
                _btn(
                    "🧹 解绑",
                    {"action": "desktop_unlink", "tab": tab, "filter": filter_mode, "page": page},
                    btn_type="danger",
                    size="medium",
                ),
                weight=1,
            )
        )
    elements.append(_row(cta_cols))

    notify_state_txt = "开" if notify_on else "关"
    auto_state_txt = "开" if auto_pull else "关"
    settings_panel = build_collapsible_panel(
        f"⚙️ 联动开关（推送: {notify_state_txt} · 自动拉取: {auto_state_txt}）",
        [
            _row(
                [
                    _col(
                        _btn(
                            "🔔 完成推送: 开" if notify_on else "🔕 完成推送: 关",
                            {"action": "desktop_toggle_notify", "tab": tab, "filter": filter_mode, "page": page, "q": search_query},
                            btn_type="primary" if notify_on else "default",
                        )
                    ),
                    _col(
                        _btn(
                            "🔄 自动拉取: 开" if auto_pull else "⏸️ 自动拉取: 关",
                            {"action": "desktop_toggle_auto", "tab": tab, "filter": filter_mode, "page": page, "q": search_query},
                            btn_type="primary" if auto_pull else "default",
                        )
                    ),
                ],
                flex_mode="bisect",
            )
        ],
        expanded=False,
    )
    elements.append(settings_panel)
    elements.append(create_footer())

    header_tpl = "green" if (ls_online and running_cnt > 0) else "blue"
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": header_tpl,
            "title": {"tag": "plain_text", "content": "🖥️ Antigravity 桌面端"},
        },
        "elements": elements,
    }
