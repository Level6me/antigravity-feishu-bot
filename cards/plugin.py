"""Plugin management card builder with multi-tab support for antigravity-feishu-bot."""

from datetime import datetime
from cards.common import create_footer, as_card_v2
from plugin_store import load_plugin_sources


FEATURED_REMOTE_PLUGINS = [
    {
        "id": "server_health",
        "name": "🖥️ 服务器巡检与健康报告",
        "author": "Antigravity",
        "repo_url": "https://github.com/Level6me/feishu-bot-plugin",
        "description": "监控 CPU 负载、内存率、磁盘余量，发送 /sysinfo 即可查看"
    },
    {
        "id": "cron_scheduler",
        "name": "⏱️ 计划任务与定时调度",
        "author": "Antigravity",
        "repo_url": "https://github.com/Level6me/feishu-bot-plugin",
        "description": "基于 Cron 表达式与秒级倒计时的后台定时任务与巡检调度中心"
    },
    {
        "id": "ai_memory",
        "name": "🧠 AI 长期记忆管理",
        "author": "Antigravity",
        "repo_url": "https://github.com/Level6me/feishu-bot-plugin",
        "description": "管理个人的长期对话偏好与全局 AI 记忆库，并在大模型对话前自动注入"
    },
    {
        "id": "notes_manager",
        "name": "📝 备忘录与随手记",
        "author": "Antigravity",
        "repo_url": "https://github.com/Level6me/feishu-bot-plugin",
        "description": "随时快速记录、列出与管理个人的随手记、灵感与工作备忘条目"
    },
    {
        "id": "system_updater",
        "name": "🔄 系统在线热更新",
        "author": "Antigravity",
        "repo_url": "https://github.com/Level6me/feishu-bot-plugin",
        "description": "检查并拉取 Git 云端最新代码版本，一键自动构建热重启机器人引擎"
    },
    {
        "id": "home_assistant",
        "name": "🏠 Home Assistant 全屋智能联动",
        "author": "Antigravity",
        "repo_url": "https://github.com/Level6me/feishu-bot-plugin",
        "description": "全屋 14 区域智能设备联动、实时状态卡片与 Jev 秒级意图调度"
    }
]


@as_card_v2
def build_plugin_panel_card(plugin_list: list, active_tab: str = "installed", active_form: str = "", notice: str = "") -> dict:
    """Build interactive card displaying installed plugins or plugin store sources with inline forms."""
    is_installed = active_tab == "installed"
    elements = [
        {
            "tag": "column_set",
            "flex_mode": "bisect",
            "horizontal_spacing": "small",
            "columns": [
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "elements": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": f"已安装({len(plugin_list)})"},
                            "type": "primary" if is_installed else "default",
                            "size": "small",
                            "width": "fill",
                            "value": {"action": "switch_plugin_tab", "tab": "installed"}
                        }
                    ],
                },
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "elements": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "🏪 插件商店"},
                            "type": "primary" if not is_installed else "default",
                            "size": "small",
                            "width": "fill",
                            "value": {"action": "switch_plugin_tab", "tab": "sources"}
                        }
                    ],
                },
            ],
        },
    ]
    if notice:
        elements.append({"tag": "markdown", "content": f"💡 {notice}"})
    elements.append({"tag": "hr"})

    if is_installed:
        if not plugin_list:
            elements.append({
                "tag": "markdown",
                "content": "⚠️ *暂无已安装插件，可切换到「🏪 插件商店」或展开下方 URL 安装。*"
            })
        else:
            for p in plugin_list:
                pid = p.get("id", "")
                name = p.get("name", pid)
                version = p.get("version", "1.0.0")
                cmds = p.get("commands", [])
                cmd_str = ", ".join([f"`{c}`" for c in cmds]) if cmds else "无专属指令"
                enabled = p.get("enabled", True)
                status_tag = "🟢 启用" if enabled else "⚪ 禁用"

                elements.append({
                    "tag": "markdown",
                    "content": f"**{name}** (`{pid}` v{version}) · {status_tag}\n"
                               f"<font color='grey'>指令：{cmd_str}</font>"
                })
                elements.append({
                    "tag": "column_set",
                    "flex_mode": "bisect",
                    "horizontal_spacing": "small",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "elements": [
                                {
                                    "tag": "button",
                                    "text": {"tag": "plain_text", "content": "🔄 更新"},
                                    "type": "default",
                                    "size": "small",
                                    "width": "fill",
                                    "value": {"action": "update_plugin", "plugin_id": pid}
                                }
                            ],
                        },
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "elements": [
                                {
                                    "tag": "button",
                                    "text": {"tag": "plain_text", "content": "🗑️ 卸载"},
                                    "type": "danger",
                                    "size": "small",
                                    "width": "fill",
                                    "confirm": {
                                        "title": {"tag": "plain_text", "content": "确认卸载插件"},
                                        "text": {"tag": "plain_text", "content": f"确定要卸载插件「{name}」吗？"}
                                    },
                                    "value": {"action": "uninstall_plugin", "plugin_id": pid}
                                }
                            ],
                        },
                    ],
                })
                elements.append({"tag": "hr"})

        elements.append({
            "tag": "column_set",
            "flex_mode": "bisect",
            "horizontal_spacing": "small",
            "columns": [
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "elements": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "🔼 收起安装" if active_form == "install" else "📥 URL 安装"},
                            "type": "primary" if active_form != "install" else "default",
                            "size": "small",
                            "width": "fill",
                            "value": {"action": "toggle_plugin_form", "tab": "installed", "form": "" if active_form == "install" else "install"}
                        }
                    ],
                },
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "elements": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "🔄 热重载"},
                            "type": "default",
                            "size": "small",
                            "width": "fill",
                            "value": {"action": "reload_plugins"}
                        }
                    ],
                },
            ],
        })

        if active_form == "install":
            elements.append({
                "tag": "form",
                "name": "plugin_gh_install_form",
                "elements": [
                    {
                        "tag": "input",
                        "name": "plugin_repo_url",
                        "label": {"tag": "plain_text", "content": "GitHub 插件仓库 URL 或 owner/repo"},
                        "placeholder": {"tag": "plain_text", "content": "例如：https://github.com/owner/my-feishu-plugin.git"},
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
                                        "name": "plugin_install_btn",
                                        "text": {"tag": "plain_text", "content": "⬇️ 立即克隆安装"},
                                        "type": "primary",
                                        "action_type": "form_submit",
                                        "value": {"action": "plugin_install_submit"},
                                    }
                                ],
                            }
                        ],
                    },
                ],
            })

    else:
        sources = load_plugin_sources()
        elements.append({
            "tag": "markdown",
            "content": "**🏪 插件源与商店**\n• **当前插件源仓库**：`https://github.com/Level6me/feishu-bot-plugin`"
        })
        elements.append({"tag": "hr"})

        from plugin_store import fetch_remote_store_plugins
        remote_plugins = fetch_remote_store_plugins(force_refresh=False) or FEATURED_REMOTE_PLUGINS

        elements.append({
            "tag": "markdown",
            "content": f"**🌟 在线插件扩展库 (共 {len(remote_plugins)} 个插件)**"
        })

        installed_ids = {p.get("id") for p in plugin_list}

        for rem in remote_plugins:
            r_id = rem["id"]
            r_name = rem.get("name", r_id)
            r_url = rem.get("repo_url", "https://github.com/Level6me/feishu-bot-plugin")
            r_desc = rem.get("description", "")
            is_installed_rem = r_id in installed_ids

            btn_text = "卸载" if is_installed_rem else "安装"
            btn_type = "danger" if is_installed_rem else "primary"
            action_dict = {"action": "uninstall_plugin", "plugin_id": r_id} if is_installed_rem else {"action": "install_github_repo", "repo_url": r_url, "plugin_id": r_id}

            elements.append({
                "tag": "column_set",
                "flex_mode": "none",
                "background_style": "default",
                "columns": [
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 4,
                        "elements": [
                            {
                                "tag": "markdown",
                                "content": f"**{r_name}** (`{r_id}`)\n{r_desc}"
                            }
                        ]
                    },
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "vertical_align": "center",
                        "elements": [
                            {
                                "tag": "button",
                                "text": {"tag": "plain_text", "content": btn_text},
                                "type": btn_type,
                                "value": action_dict
                            }
                        ]
                    }
                ]
            })
            elements.append({"tag": "hr"})

        elements.append({
            "tag": "action",
            "layout": "flow",
            "actions": [
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "🔄 刷新插件列表"},
                    "type": "primary",
                    "value": {"action": "refresh_store_plugins"}
                },
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "🔼 收起插件源表单" if active_form == "source" else "➕ 添加 GitHub 插件源"},
                    "type": "default",
                    "value": {"action": "toggle_plugin_form", "tab": "sources", "form": "" if active_form == "source" else "source"}
                }
            ]
        })

        if active_form == "source":
            elements.append({
                "tag": "form",
                "name": "plugin_add_source_form",
                "elements": [
                    {
                        "tag": "input",
                        "name": "source_name",
                        "label": {"tag": "plain_text", "content": "插件源名称"},
                        "placeholder": {"tag": "plain_text", "content": "例如：开源社区插件集"},
                    },
                    {
                        "tag": "input",
                        "name": "source_url",
                        "label": {"tag": "plain_text", "content": "GitHub 仓库 URL"},
                        "placeholder": {"tag": "plain_text", "content": "https://github.com/org/plugins-repo"},
                    },
                    {
                        "tag": "input",
                        "name": "source_desc",
                        "label": {"tag": "plain_text", "content": "备注说明（选填）"},
                        "placeholder": {"tag": "plain_text", "content": "可选描述"},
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
                                        "name": "plugin_src_submit",
                                        "text": {"tag": "plain_text", "content": "✅ 保存插件源"},
                                        "type": "primary",
                                        "action_type": "form_submit",
                                        "value": {"action": "plugin_source_submit"},
                                    }
                                ],
                            }
                        ],
                    },
                ],
            })

    elements.append(create_footer())

    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {
                "tag": "plain_text",
                "content": "🧩 机器人插件中心与应用商店"
            },
            "template": "indigo"
        },
        "elements": elements
    }
    return card
