"""Card builders: models."""

import os
import re
from datetime import datetime

from cards.common import create_footer, as_card_v2

def _parse_model_entry(entry_str):
    entry_str = entry_str.strip()
    if not entry_str:
        return "", ""
        
    parts = entry_str.split(maxsplit=1)
    if len(parts) == 2:
        model_id, label = parts[0].strip(), parts[1].strip()
        if model_id.islower() or "-" in model_id:
            return model_id, label
            
    match = re.match(r'^([a-z0-9\.\_\-]+?)([A-Z].*)$', entry_str)
    if match:
        return match.group(1).strip(), match.group(2).strip()
        
    return entry_str, entry_str


_TIER_SUFFIX_RE = re.compile(r"-(low|medium|med|high|xhigh|max)$", re.IGNORECASE)
_LABEL_TIER_RE = re.compile(r"\s*\((Low|Medium|Med|High|xHigh|XHigh|Max)\)\s*$", re.IGNORECASE)
_TIER_SHORT_LABELS = {
    "low": "Low",
    "medium": "Med",
    "med": "Med",
    "high": "High",
    "xhigh": "xHigh",
    "max": "Max",
}
_TIER_DISPLAY_ORDER = {
    "Max": 0,
    "xHigh": 1,
    "High": 2,
    "Med": 3,
    "Low": 4,
}


def _split_model_base_and_tier(m_id: str, m_label: str):
    """Extract (base_id, base_label, tier_short) if m_id ends with a reasoning tier suffix."""
    m = _TIER_SUFFIX_RE.search(m_id)
    if not m:
        return m_id, m_label, ""
    raw_tier = m.group(1).lower()
    base_id = m_id[: m.start()]
    base_label = _LABEL_TIER_RE.sub("", m_label).strip() or base_id
    return base_id, base_label, _TIER_SHORT_LABELS.get(raw_tier, raw_tier.capitalize())


@as_card_v2
def build_model_panel(
    available_models,
    current_model,
    health_statuses=None,
    agent_mode=None,
    quota_data=None,
):
    if health_statuses is None:
        try:
            from utils.model_health import get_all_health_statuses
            health_statuses = get_all_health_statuses()
        except Exception:
            health_statuses = {}

    if quota_data is None:
        try:
            from utils.quota import get_cached_quota_snapshot
            quota_data = get_cached_quota_snapshot(max_age=300.0)
        except Exception:
            quota_data = None

    if not agent_mode:
        try:
            import config
            agent_mode = getattr(config, "DEFAULT_AGENT_MODE", "auto") or "auto"
        except Exception:
            agent_mode = "auto"

    parsed_models = []
    for item in available_models:
        m_id, m_label = _parse_model_entry(item)
        if m_id:
            parsed_models.append((m_id, m_label))

    model_groups = {}
    for m_id, m_label in parsed_models:
        lower = m_id.lower()
        if "gemini" in lower:
            group = "gemini"
        elif "claude" in lower:
            group = "claude"
        elif "gpt" in lower:
            group = "gpt"
        else:
            group = "other"
        model_groups.setdefault(group, []).append((m_id, m_label))

    group_meta = {
        "gemini": {"icon": "💎", "title": "Gemini 系列", "hint": "gemini"},
        "claude": {"icon": "🧠", "title": "Claude 系列", "hint": "claude"},
        "gpt": {"icon": "⚡", "title": "GPT 系列", "hint": "gpt"},
        "other": {"icon": "🔮", "title": "其他模型", "hint": "other"},
    }

    has_congested = any(
        isinstance(v, dict) and v.get("status") == "unhealthy"
        for v in (health_statuses or {}).values()
    )
    congested_tip = (
        "\n⚠️ 标有 `🔴 (503拥堵)` 的模型刚检测到服务端算力不足，建议优先选其他模型。"
        if has_congested
        else ""
    )

    mode_defs = [
        ("auto", "⚡ Auto 自动"),
        ("accept-edits", "📝 Accept-Edits"),
        ("plan", "🧭 Plan 只读规划"),
    ]
    mode_buttons = [
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": f"✓ {m_lbl}" if agent_mode == m_key else m_lbl},
            "type": "primary" if agent_mode == m_key else "default",
            "value": {"action": "switch_agent_mode", "mode": m_key},
        }
        for m_key, m_lbl in mode_defs
    ]

    elements = [
        {
            "tag": "markdown",
            "content": (
                f"🎯 **当前活跃模型**：`{current_model}` · **执行模式**：`{agent_mode}`\n"
                f"点击下方推理档位或模型按钮即可原地热切换：{congested_tip}"
            ),
        },
        {
            "tag": "action",
            "layout": "flow",
            "actions": mode_buttons,
        },
    ]

    for group_key in ["gemini", "claude", "gpt", "other"]:
        models = model_groups.get(group_key, [])
        if not models:
            continue
        meta = group_meta[group_key]

        quota_badge = ""
        if quota_data and meta["hint"] != "other":
            try:
                from utils.quota import get_group_min_remaining_pct
                min_pct = get_group_min_remaining_pct(quota_data, meta["hint"])
                if min_pct is not None:
                    q_icon = "🟢" if min_pct > 50 else ("🟡" if min_pct > 20 else "🔴")
                    quota_badge = f"  ·  {q_icon} 配额余量 `{min_pct:.0f}%`"
            except Exception:
                pass

        elements.append({"tag": "hr"})
        elements.append({
            "tag": "markdown",
            "content": f"{meta['icon']} **{meta['title']}**{quota_badge}"
        })

        # 按底座家族聚合推理档位（>=2 个档位且均无 503 拥堵时折叠为紧凑矩阵行）
        family_buckets = {}
        family_order = []
        for m_id, m_label in models:
            base_id, base_label, tier_short = _split_model_base_and_tier(m_id, m_label)
            if base_id not in family_buckets:
                family_buckets[base_id] = {"base_label": base_label, "items": []}
                family_order.append(base_id)
            family_buckets[base_id]["items"].append((m_id, m_label, tier_short))

        # 将 Gemini 3.8 Flash 精准排布在 Gemini 4 Argon 正下方
        if group_key == "gemini":
            flash_38_ids = [
                fid for fid in family_order
                if "3.8" in fid.lower() and "flash" in fid.lower()
            ]
            if flash_38_ids and any("argon" in fid.lower() for fid in family_order):
                reordered = [fid for fid in family_order if fid not in flash_38_ids]
                argon_idx = next((i for i, fid in enumerate(reordered) if "argon" in fid.lower()), len(reordered) - 1)
                for offset, fid in enumerate(flash_38_ids, start=1):
                    reordered.insert(argon_idx + offset, fid)
                family_order = reordered

        standalone_actions = []
        for base_id in family_order:
            bucket = family_buckets[base_id]
            # 思考深度统一按 xHigh -> High -> Med -> Low（从高到低）排列
            items = sorted(
                bucket["items"],
                key=lambda it: _TIER_DISPLAY_ORDER.get(it[2], 99),
            )
            has_unhealthy_in_family = any(
                isinstance((health_statuses or {}).get(mid.lower()), dict)
                and (health_statuses or {})[mid.lower()].get("status") == "unhealthy"
                for mid, _, _ in items
            )
            can_compact_row = (
                len(items) >= 2
                and all(bool(t_short) for _, _, t_short in items)
                and not has_unhealthy_in_family
            )
            if can_compact_row:
                if standalone_actions:
                    elements.append({"tag": "action", "layout": "flow", "actions": standalone_actions})
                    standalone_actions = []
                row_btns = []
                any_active_in_row = False
                for m_id, m_label, t_short in items:
                    is_current = (
                        m_id == current_model
                        or m_label == current_model
                        or m_id.lower() == str(current_model).lower()
                    )
                    if is_current:
                        any_active_in_row = True
                    # 选中档位仅用蓝色 primary 高亮，不加 ✅ 图标
                    row_btns.append({
                        "tag": "column",
                        "width": "auto",
                        "elements": [
                            {
                                "tag": "button",
                                "size": "small",
                                "text": {"tag": "plain_text", "content": t_short},
                                "type": "primary" if is_current else "default",
                                "value": {"action": "switch_model", "model": m_id},
                            }
                        ],
                    })
                title_md = (
                    f"🌟 **{bucket['base_label']}**"
                    if any_active_in_row
                    else f"**{bucket['base_label']}**"
                )
                elements.append({
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "vertical_align": "center",
                            "elements": [{"tag": "markdown", "content": title_md}],
                        },
                        *row_btns,
                    ],
                })
            else:
                for m_id, m_label, _ in items:
                    is_current = (
                        m_id == current_model
                        or m_label == current_model
                        or m_id.lower() == str(current_model).lower()
                    )
                    h_info = (health_statuses or {}).get(m_id.lower(), {})
                    h_status = h_info.get("status", "unknown") if isinstance(h_info, dict) else "unknown"
                    if h_status == "unhealthy":
                        display = f"🔴 {m_label} (503拥堵)"
                        btn_type = "danger"
                    elif h_status == "healthy":
                        display = f"🟢 {m_label}"
                        btn_type = "primary" if is_current else "default"
                    else:
                        display = m_label
                        btn_type = "primary" if is_current else "default"
                    standalone_actions.append({
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": display},
                        "type": btn_type,
                        "value": {"action": "switch_model", "model": m_id},
                    })

        if standalone_actions:
            elements.append({
                "tag": "action",
                "layout": "flow",
                "actions": standalone_actions
            })

    elements.append({"tag": "hr"})
    elements.append({
        "tag": "action",
        "layout": "flow",
        "actions": [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🔄 同步最新模型列表"},
                "type": "default",
                "value": {"action": "user_choice", "choice": "/model refresh", "label": "同步模型列表"},
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "📊 查看套餐额度"},
                "type": "default",
                "value": {"action": "user_choice", "choice": "/quota", "label": "查看套餐额度"},
            },
        ],
    })
    elements.append(create_footer())

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "violet",
            "title": {"content": "🎛️ 大模型切换控制台", "tag": "plain_text"}
        },
        "elements": elements
    }


@as_card_v2
def build_model_switch_result_card(
    new_model,
    old_model,
    auto_relayed=False,
    probe_status=None,
    probe_latency_ms=0.0,
    suggested_fallback=None,
):
    model_lower = new_model.lower()
    if "gemini" in model_lower:
        icon, color = "💎", "blue"
    elif "claude" in model_lower:
        icon, color = "🧠", "purple"
    elif "gpt" in model_lower:
        icon, color = "⚡", "green"
    else:
        icon, color = "🔮", "grey"

    title_text = f"{icon} 模型已切换"
    relay_note = (
        "\n\n♻️ **已自动隔离此前 503 异常轨迹并无感接力历史上下文**（无需手动 `/clear`，直接继续对话即可）。"
        if auto_relayed
        else ""
    )

    probe_note = ""
    fallback_actions = []
    if probe_status == "probing":
        probe_note = "\n\n🔍 *正在探活新模型服务端算力状态，稍后自动更新...*"
    elif probe_status == "healthy":
        sec = max(0.1, float(probe_latency_ms or 0.0) / 1000.0)
        probe_note = f"\n\n🟢 **算力探活正常**（首字延迟约 {sec:.1f}s），当前可用。"
    elif probe_status == "unhealthy":
        color = "red"
        title_text = "🔴 模型已切换（检测到 503 无容量）"
        probe_note = (
            f"\n\n🔴 **服务端算力告警**：实测 **`{new_model}`** 此刻返回 **HTTP 503 无容量**！"
            "\n建议立即改选其他可用模型（无需 `/clear`）。"
        )
        if suggested_fallback:
            fallback_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": f"⚡ 一键改切至 {suggested_fallback}"},
                "type": "primary",
                "value": {"action": "switch_model", "model": suggested_fallback},
            })
        fallback_actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🎛️ 打开模型列表 (/model)"},
            "type": "default",
            "value": {"action": "user_choice", "choice": "/model", "label": "打开模型列表"},
        })
    elif probe_status == "timeout":
        color = "orange"
        title_text = "🟠 模型已切换（探活超时预警）"
        probe_note = (
            f"\n\n🟠 **探活超时预警**：**`{new_model}`** 探活请求超过 18s 无首字响应，服务端此刻可能严重拥堵。"
        )
        if suggested_fallback:
            fallback_actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": f"⚡ 一键改切至 {suggested_fallback}"},
                "type": "primary",
                "value": {"action": "switch_model", "model": suggested_fallback},
            })
        fallback_actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🎛️ 打开模型列表 (/model)"},
            "type": "default",
            "value": {"action": "user_choice", "choice": "/model", "label": "打开模型列表"},
        })

    elements = [
        {
            "tag": "markdown",
            "content": (
                f"🎉 **模型切换成功！**\n\n{icon} 当前活跃模型已变更为：\n\n"
                f"> **`{new_model}`**\n\n🔄 上一个模型：~~{old_model}~~"
                f"{relay_note}{probe_note}\n\n*接下来的所有对话都将使用新模型进行响应。*"
            ),
        },
    ]
    if fallback_actions:
        elements.append({
            "tag": "action",
            "layout": "bisect" if len(fallback_actions) == 2 else "flow",
            "actions": fallback_actions,
        })
    elements.append({"tag": "hr"})
    elements.append(create_footer())

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": color,
            "title": {"content": title_text, "tag": "plain_text"}
        },
        "elements": elements
    }


def build_capacity_choice_card(
    failed_model: str,
    user_text: str = "",
    candidate_models=None,
    recommended_model: str = "",
    current_project: str = "默认",
    error_detail: str = "",
    resolved_status: str = "",
    resolved_model: str = "",
):
    """Build an interactive card when a model encounters HTTP 503 capacity exhaustion,
    allowing the user to choose whether to retry the current model, switch to a recommended
    model, or pick any specific target model to continue the task.
    """
    err_model = (failed_model or "当前模型").strip()
    if candidate_models is None:
        try:
            from utils.model_health import list_healthy_candidate_models
            candidate_models = list_healthy_candidate_models(err_model, limit=8)
        except Exception:
            candidate_models = []

    if not recommended_model and candidate_models:
        first_cand = candidate_models[0]
        if isinstance(first_cand, dict) and first_cand.get("health") != "unhealthy":
            recommended_model = first_cand.get("id", "")

    task_preview = (user_text or "").strip().replace("\n", " ")
    if len(task_preview) > 120:
        task_preview = task_preview[:117] + "..."

    if resolved_status == "retry_current":
        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "blue",
                "title": {"content": "🔄 已选择继续使用当前模型重试", "tag": "plain_text"},
            },
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"▶️ **正在使用原模型 `{resolved_model or err_model}` 重新执行任务...**\n\n"
                        + (f"📌 **待执行任务**：`{task_preview}`\n" if task_preview else "")
                        + "♻️ 已自动清理此前 503 失败轨迹并保留对话上下文。"
                    ),
                },
                create_footer(),
            ],
        }

    if resolved_status == "switched":
        target_m = resolved_model or recommended_model or "新模型"
        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "green",
                "title": {"content": f"⚡ 已切换至 {target_m} 并继续执行", "tag": "plain_text"},
            },
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"✅ **模型已从 ~~`{err_model}`~~ 切换为 `{target_m}`，正在自动继续执行当前任务！**\n\n"
                        + (f"📌 **继续任务**：`{task_preview}`\n" if task_preview else "")
                        + "♻️ 已无感接力近期对话上下文与项目记忆胶囊。"
                    ),
                },
                create_footer(),
            ],
        }

    if resolved_status == "cancelled":
        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "grey",
                "title": {"content": "⏹️ 已暂停当前任务重试", "tag": "plain_text"},
            },
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"已取消本次 503 算力拥堵任务的自动续跑（当前模型仍为 `{err_model}`）。\n"
                        "您可以随时重新发送消息，或发送 `/model` 切换其他模型。"
                    ),
                },
                create_footer(),
            ],
        }

    elements = [
        {
            "tag": "markdown",
            "content": (
                f"🚦 **模型服务端算力不足 (HTTP 503 No Capacity)**\n\n"
                f"当前模型 **`{err_model}`** 在云端暂时没有空闲算力容量（**并非**您的个人套餐配额耗尽）。\n"
                + (f"📌 **待执行任务**：`{task_preview}`\n" if task_preview else "")
                + "\n请选择：**继续使用当前模型重试**，或**切换到指定模型立即继续执行任务**（系统将自动无感接力上下文，无需 `/clear`）："
            ),
        },
    ]

    # Primary quick decision buttons
    primary_actions = []
    if recommended_model and recommended_model.lower() != err_model.lower():
        rec_label = recommended_model
        for c in (candidate_models or []):
            if isinstance(c, dict) and c.get("id") == recommended_model:
                rec_label = c.get("label") or recommended_model
                break
        primary_actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": f"⚡ 切换推荐模型 ({rec_label}) 并继续"},
            "type": "primary",
            "value": {
                "action": "capacity_choice_decision",
                "decision": "switch_and_continue",
                "target_model": recommended_model,
                "failed_model": err_model,
            },
        })

    primary_actions.append({
        "tag": "button",
        "text": {"tag": "plain_text", "content": f"🔄 继续当前模型 ({err_model}) 执行"},
        "type": "default" if primary_actions else "primary",
        "value": {
            "action": "capacity_choice_decision",
            "decision": "retry_current",
            "target_model": err_model,
            "failed_model": err_model,
        },
    })
    primary_actions.append({
        "tag": "button",
        "text": {"tag": "plain_text", "content": "⏹️ 暂不继续"},
        "type": "default",
        "value": {
            "action": "capacity_choice_decision",
            "decision": "cancel",
            "failed_model": err_model,
        },
    })
    elements.append({
        "tag": "action",
        "layout": "flow",
        "actions": primary_actions,
    })

    # Candidate model quick buttons & dropdown selector
    if candidate_models:
        elements.append({"tag": "hr"})
        elements.append({
            "tag": "markdown",
            "content": "🎛️ **或直接点击切换至以下模型并立即继续任务**：",
        })
        model_buttons = []
        select_options = []
        for item in candidate_models:
            if isinstance(item, dict):
                m_id = str(item.get("id") or "").strip()
                m_label = str(item.get("label") or m_id).strip()
                m_health = str(item.get("health") or "unknown")
            else:
                m_id, m_label = _parse_model_entry(str(item))
                m_health = "unknown"
            if not m_id or m_id.lower() == err_model.lower():
                continue

            if m_health == "healthy":
                btn_text = f"🟢 {m_label}"
            elif m_health == "unhealthy":
                btn_text = f"🔴 {m_label} (503拥堵)"
            else:
                btn_text = m_label

            is_rec = bool(recommended_model and m_id.lower() == recommended_model.lower())
            model_buttons.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": f"⭐ {btn_text}" if is_rec else btn_text},
                "type": "primary" if is_rec else ("danger" if m_health == "unhealthy" else "default"),
                "value": {
                    "action": "capacity_choice_decision",
                    "decision": "switch_and_continue",
                    "target_model": m_id,
                    "failed_model": err_model,
                },
            })
            select_options.append({
                "text": {"tag": "plain_text", "content": f"{btn_text} ({m_id})"},
                "value": m_id,
            })

        if model_buttons:
            elements.append({
                "tag": "action",
                "layout": "flow",
                "actions": model_buttons[:8],
            })

        if select_options:
            initial_opt = recommended_model if any(o["value"] == recommended_model for o in select_options) else select_options[0]["value"]
            elements.append({
                "tag": "form",
                "name": "capacity_model_select_form",
                "elements": [
                    {
                        "tag": "select_static",
                        "name": "capacity_target_model",
                        "initial_option": initial_opt,
                        "placeholder": {"tag": "plain_text", "content": "从下拉列表选择目标模型"},
                        "options": select_options[:20],
                    },
                    {
                        "tag": "column_set",
                        "flex_mode": "none",
                        "background_style": "default",
                        "columns": [
                            {
                                "tag": "column",
                                "width": "auto",
                                "elements": [
                                    {
                                        "tag": "button",
                                        "name": "capacity_form_submit_btn",
                                        "text": {"tag": "plain_text", "content": "✅ 切换所选模型并继续任务"},
                                        "type": "primary",
                                        "action_type": "form_submit",
                                        "value": {
                                            "action": "capacity_choice_decision",
                                            "decision": "switch_form_and_continue",
                                            "failed_model": err_model,
                                        },
                                    }
                                ],
                            }
                        ],
                    },
                ],
            })

    elements.append({"tag": "hr"})
    elements.append(create_footer())

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange",
            "title": {"content": "🚦 模型算力不足 · 请选择切换模型或继续执行", "tag": "plain_text"},
        },
        "elements": elements,
    }
