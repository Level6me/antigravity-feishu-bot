"""Card builders: system."""

import os
import re
from datetime import datetime

from cards.common import create_footer, sanitize_feishu_markdown, as_card_v2, build_collapsible_panel

def build_no_update_card(current_version):
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "green",
            "title": {"content": "✅ 系统已是最新版本", "tag": "plain_text"}
        },
        "elements": [
            {
                "tag": "markdown",
                "content": f"**当前运行版本**：`{current_version}`\n\n🎉 经过全网云端探测，本地代码已与云端保持一致。"
            },
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🔄 强制重启重载服务"},
                        "type": "default",
                        "value": {"action": "user_choice", "choice": "/update confirm", "label": "强制重启重载服务"}
                    }
                ]
            },
            create_footer()
        ]
    }


def build_update_card(current_version, latest_version, changelog):
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange",
            "title": {"content": "🔄 系统 OTA 升级提醒", "tag": "plain_text"}
        },
        "elements": [
            {
                "tag": "markdown",
                "content": f"**当前版本**：`{current_version}`\n**发现新版本**：`{latest_version}`\n\n**更新日志 (Changelog)**：\n{changelog}\n\n<font color='red'>⚠️ 警告：执行升级将进行强制同步，会覆盖本地所有未提交的代码修改（您的 .env 配置和本地数据库不受影响）。</font>"
            },
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "确认并执行升级"},
                        "type": "primary",
                        "value": {"action": "user_choice", "choice": "/update confirm", "label": "确认并执行升级"}
                    }
                ]
            },
            create_footer()
        ]
    }


def build_welcome_card():
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "green",
            "title": {"content": "🎉 部署成功！欢迎使用 Antigravity 助手", "tag": "plain_text"}
        },
        "elements": [
            {
                "tag": "markdown",
                "content": "您好！我是您的 **Antigravity 智能编程与系统开发助理**。\n\n当您看到这条消息，说明您的飞书机器人已经**成功部署并激活绑定**！\n\n我可以读取并修改您电脑上的文件、直接执行终端命令、跨网检索知识，还能接收并分析您发送给我的 PDF 文件、语音或截图。\n\n期待与您的合作，让我们开始吧！"
            },
            {
                "tag": "hr"
            },
            {
                "tag": "markdown",
                "content": "💡 **快捷功能推荐** (点击下方按钮立即体验)："
            },
            {
                "tag": "action",
                "layout": "flow",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "📁 工作区项目"},
                        "type": "primary",
                        "value": {"action": "user_choice", "choice": "/project", "label": "工作区项目"}
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🤖 切换模型"},
                        "type": "default",
                        "value": {"action": "user_choice", "choice": "/model", "label": "切换模型"}
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🎭 查看帮助"},
                        "type": "default",
                        "value": {"action": "user_choice", "choice": "/help", "label": "查看帮助"}
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "🧹 清空上下文"},
                        "type": "default",
                        "confirm": {
                            "title": {"tag": "plain_text", "content": "确认清空当前对话上下文"},
                            "text": {"tag": "plain_text", "content": "清空后将开启全新对话，确定继续吗？"}
                        },
                        "value": {"action": "user_choice", "choice": "/clear", "label": "清空上下文"}
                    }
                ]
            },
            create_footer()
        ]
    }


def build_security_warning(blocked_command):
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "red",
            "title": {"content": "⚠️ 安全威胁拦截警告", "tag": "plain_text"}
        },
        "elements": [
            {
                "tag": "markdown",
                "content": f"🚨 **高危系统命令执行请求已被安全沙箱拦截！**\n\n您的输入中检测到了包含系统破坏性或高风险的黑名单特征指令，为了保护基座宿主系统的运行安全，已对该请求进行强行拦截与截断。\n\n**拦截的请求特征**：\n> `{blocked_command}`\n\n*(如果您确实有系统维护管理需求，请登录物理终端进行手动执行。)*"
            },
            create_footer()
        ]
    }


def build_acp_permission_card(perm_token: str, params: dict):
    """Build Feishu interactive approval card for ACP `session/request_permission`."""
    tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
    title = str(tool_call.get("title") or params.get("title") or tool_call.get("name") or "工具执行权限请求")
    kind = str(tool_call.get("kind") or "")
    raw_input = tool_call.get("rawInput") or params.get("rawInput") or {}
    if isinstance(raw_input, dict):
        preview_items = []
        for k, v in list(raw_input.items())[:5]:
            v_str = str(v).replace("\n", " ")
            if len(v_str) > 120:
                v_str = v_str[:120] + "..."
            preview_items.append(f"- `{k}`: `{v_str}`")
        preview_md = "\n".join(preview_items) if preview_items else "_无额外参数_"
    else:
        preview_md = f"`{str(raw_input)[:200]}`"

    options = params.get("options") or []
    actions = []
    for opt in options[:4]:
        opt_id = str(opt.get("optionId") or "")
        opt_name = str(opt.get("name") or opt_id or "确认")
        opt_kind = str(opt.get("kind") or "").lower()
        btn_type = "primary" if "allow" in opt_kind else ("danger" if "reject" in opt_kind else "default")
        actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": opt_name[:24]},
            "type": btn_type,
            "value": {
                "action": "acp_permission_decision",
                "perm_token": perm_token,
                "option_id": opt_id,
                "label": opt_name[:32],
                "title": title[:60],
            },
        })

    if not actions:
        actions = [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "✅ 允许"},
                "type": "primary",
                "value": {"action": "acp_permission_decision", "perm_token": perm_token, "option_id": "allow", "label": "允许", "title": title[:60]},
            },
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "❌ 拒绝"},
                "type": "danger",
                "value": {"action": "acp_permission_decision", "perm_token": perm_token, "option_id": "reject", "label": "拒绝", "title": title[:60]},
            },
        ]

    header_sub = f" (`{kind}`)" if kind else ""
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange",
            "title": {"content": "🔐 ACP 交互式权限审批", "tag": "plain_text"},
        },
        "elements": [
            {
                "tag": "markdown",
                "content": f"**待审批操作**：{title}{header_sub}\n\n**参数详情**：\n{preview_md}\n\n*请在 3 分钟内点击下方按钮做出决定，超时将自动安全拒绝。*",
            },
            {"tag": "action", "layout": "flow", "actions": actions},
            create_footer(),
        ],
    }


def build_acp_permission_result_card(title: str, chosen_label: str):
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "green",
            "title": {"content": "✅ ACP 权限审批已处理", "tag": "plain_text"},
        },
        "elements": [
            {
                "tag": "markdown",
                "content": f"**操作**：{title}\n**已选择**：**{chosen_label}**\n\n已回传给 Antigravity ACP 会话继续执行。",
            },
            create_footer(),
        ],
    }


_HELP_STATIC_COMMANDS = {
    "/model", "/card", "/menu", "/context", "/memory", "/brain", "/clear",
    "/project", "/adddir", "/add-dir", "/mode", "/note", "/notes", "/cron",
    "/schedule", "/quota", "/status", "/steer", "/plugin", "/plugins",
    "/pluginreload", "/mcp", "/agyplugin", "/skills", "/skill", "/stop", "/s1", "/sys1", "/system1",
    "/ping", "/update", "/help", "/user", "/auth", "/transport", "/perm", "/perms",
    "/job", "/desktop", "/launch", "/startdesktop", "/pull", "/pull-desktop",
    "/screen", "/clip", "/focus", "/awake", "/macnotify", "/machealth", "/git",
}


@as_card_v2
def build_help_card(is_admin_user: bool = False, plugins=None, active_tab: str = "all"):
    if plugins is None:
        try:
            from plugin_manager import plugin_manager
            plugins = plugin_manager.get_plugin_list()
        except Exception:
            plugins = []

    valid_tabs = {"all", "common", "project", "eco", "admin"}
    tab = active_tab if active_tab in valid_tabs else "all"
    if tab == "admin" and not is_admin_user:
        tab = "all"

    tab_defs = [
        ("all", "全览"),
        ("common", "常用"),
        ("project", "工程"),
        ("eco", "生态"),
    ]
    if is_admin_user:
        tab_defs.append(("admin", "管理"))

    tab_cols = [
        {
            "tag": "column",
            "width": "weighted",
            "weight": 1,
            "elements": [
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": label},
                    "type": "primary" if tab == t_key else "default",
                    "size": "small",
                    "width": "fill",
                    "value": {"action": "help_switch_tab", "tab": t_key},
                }
            ],
        }
        for t_key, label in tab_defs
    ]

    try:
        import config as _cfg
        desktop_mode = _cfg.is_desktop_flavor()
    except Exception:
        desktop_mode = False

    elements = [
        {
            "tag": "column_set",
            "flex_mode": "none",
            "horizontal_spacing": "small",
            "columns": tab_cols,
        },
    ]

    if tab in ("all", "common"):
        elements.extend([
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": (
                    "🎛️ **模型与记忆控制：**\n"
                    "• `/model` : 弹出大模型矩阵控制台（支持推理档位、配额余量与执行模式热切）\n"
                    "• `/context` : 查看对话上下文 Token 占用统计与容量看板\n"
                    "• `/memory` : 查看与管理您的个人偏好设定（支持卡片内联新增与擦除）\n"
                    "• `/brain` : 查看 Antigravity 全局跨会话记忆库\n"
                    "• `/clear` : 彻底清空当前会话的上下文记忆，重新开始"
                ),
            },
        ])

    if tab in ("all", "project"):
        elements.extend([
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": (
                    "📁 **项目与工作区工程：**\n"
                    "• `/project` : 弹出项目管理器（支持内联新建/克隆项目、设根目录、置顶切换与翻页）\n"
                    "• `/git [status|diff|branch|log|pull|push|commit <说明>|checkout <分支>|stash]` : 打开 Git 交互控制台（支持 Pull/Push 实时 `□■` 进度条、分支/历史/折叠提交表单与 AI 写提交、审变更、解冲突）\n"
                    "• `/adddir [add|remove|clear|路径]` : 挂载/管理额外工作区目录（多仓库协同 `--add-dir`）\n"
                    f"• `/mode [auto|accept-edits|plan]` : 切换{'后台 ACP' if desktop_mode else 'CLI'} 执行模式（支持 ACP 原地热切换）\n"
                    "• `/note` : 记事本看板（支持内联添加、原卡展开详情、删除与清空）\n"
                    "• `/cron`（或 `/schedule`）: 定时任务与周期 AI 巡检调度中心（支持可视化表单创建）\n"
                    "• `/quota` : 查询 Google AI Pro 套餐官方剩余额度看板\n"
                    "• `/status` : 秒级查看机器人 CPU/内存/温池会话与 Git 状态"
                ),
            },
        ])

    if tab in ("all", "eco"):
        desktop_eco_lines = (
            "• `/job [start|handoff|list|search|bind|send|tree|cron|status|任务]` : 打开 Antigravity 桌面端会话与上下文总控面板（`start` 一键启动桌面端）\n"
            "• `/launch` : 未启动时一键启动桌面端 Antigravity\n"
            "• `/pull`（或 `/pull-desktop`）: 从关联的桌面端会话拉回最新对话与进展到飞书\n"
            if desktop_mode
            else ""
        )
        elements.extend([
            {"tag": "hr"},
            {
                "tag": "markdown",
                "content": (
                    "⚡ **系统管理、ACP 与生态扩展：**\n"
                    f"{desktop_eco_lines}"
                    "• `/steer <追加内容>` : 向运行中的 ACP 会话排队追加指令（当前回合结束后自动续跑，无需 `/stop`）\n"
                    "• `/plugin [reload]` : 管理**机器人扩展插件**（查看、GitHub 安装与热重载）\n"
                    "• `/skills [list|add|search|use|unuse|enable|disable|install ...]` : 弹出 Antigravity Skills 技能管理中心\n"
                    f"• `/agyplugin [list|install|validate|enable|disable|uninstall|import ...]` : 弹出 {'Antigravity 原生' if desktop_mode else '`agy` 原生 CLI'} 插件管理中心\n"
                    f"• `/mcp [list|enable|disable|remove|add ...]` : 弹出 {'Antigravity 原生' if desktop_mode else '`agy` 原生'} MCP 服务管理中心\n"
                    "• `/stop` : 中止当前会话中正在执行的后台任务\n"
                    "• `/s1` : 打开 System One 决策网关控制台（支持表单无痕配置凭据）\n"
                    "• `/ping` : 检测机器人在线状态与响应连通性\n"
                    "• `/update` : 检查并更新机器人服务至最新版本\n"
                    "• `/help` : 显示此帮助卡片"
                ),
            },
        ])

        if desktop_mode:
            elements.append({"tag": "hr"})
            elements.append({
                "tag": "markdown",
                "content": (
                    "🍎 **macOS 桌面端专属提效工具：**\n"
                    "• `/screen [full|app]` : 远程抓取 Mac 全屏或 Antigravity 窗口截图直传飞书\n"
                    "• `/clip [get|set <内容>]` : Mac 剪贴板双向桥接（自动脱敏敏感凭据）\n"
                    "• `/focus [project|应用名]` : 一键前置唤醒 Antigravity 桌面端窗口\n"
                    "• `/awake [on|60m|off|status]` : 长任务防休眠锁（`caffeinate`）\n"
                    "• `/macnotify <标题> | <内容>` : 触发 Mac 系统原生通知横幅\n"
                    "• `/machealth` : Mac 磁盘/内存/负载健康看板（超过 92% 自动低磁盘预警）"
                ),
            })

        # 动态渲染已启用的第三方/硬件扩展插件命令（自动去重内置核心指令）
        dynamic_plugin_lines = []
        for p in (plugins or []):
            if not isinstance(p, dict) or not p.get("enabled", True):
                continue
            raw_cmds = p.get("commands") or []
            extra_cmds = [
                c.strip()
                for c in raw_cmds
                if isinstance(c, str) and c.strip() and c.strip().lower() not in _HELP_STATIC_COMMANDS
            ]
            if not extra_cmds:
                continue
            cmd_str = " ".join(f"`{c}`" for c in extra_cmds)
            p_name = p.get("name") or p.get("id") or "扩展插件"
            dynamic_plugin_lines.append(f"• {cmd_str} : {p_name}")

        if dynamic_plugin_lines:
            elements.append({"tag": "hr"})
            elements.append({
                "tag": "markdown",
                "content": "🧩 **已加载扩展插件指令：**\n" + "\n".join(dynamic_plugin_lines),
            })

    if is_admin_user and tab in ("all", "admin"):
        elements.append({"tag": "hr"})
        elements.append({
            "tag": "markdown",
            "content": (
                "🔐 **管理员专属指令：**\n"
                "• `/perm` : 一键体检飞书机器人所需的应用权限开通状态（支持热激活与直达配置后台）\n"
                "• `/user [grant|revoke|ban|unban]` : 管理多会话用户授权与权限分级\n"
                "• `/auth` : 查看当前会话授权状态\n"
                "• `/transport [acp|stream-json]` : 查看或切换底层会话传输引擎（默认 ACP）\n"
                "• `/pluginreload` : 一键热重载机器人插件与命令模块"
            ),
        })

    launch_row = None
    if desktop_mode:
        try:
            from utils.desktop_bridge import is_desktop_app_running
            if not is_desktop_app_running():
                launch_row = {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "horizontal_spacing": "small",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "elements": [
                                {
                                    "tag": "button",
                                    "text": {"tag": "plain_text", "content": "🚀 启动 Antigravity"},
                                    "type": "primary",
                                    "size": "small",
                                    "width": "fill",
                                    "value": {"action": "launch_desktop_app", "source": "help", "tab": tab},
                                }
                            ],
                        }
                    ],
                }
        except Exception:
            pass

    def _qbtn(label, value, btn_type="default", confirm=None):
        b = {
            "tag": "button",
            "text": {"tag": "plain_text", "content": label},
            "type": btn_type,
            "size": "small",
            "width": "fill",
            "value": value,
        }
        if confirm:
            b["confirm"] = confirm
        return {"tag": "column", "width": "weighted", "weight": 1, "elements": [b]}

    quick_row_1 = {
        "tag": "column_set",
        "flex_mode": "trisect",
        "horizontal_spacing": "small",
        "columns": [
            _qbtn("📁 项目", {"action": "user_choice", "choice": "/project", "label": "项目管理"}, "default" if launch_row else "primary"),
            _qbtn("🌿 Git", {"action": "user_choice", "choice": "/git", "label": "Git 控制台"}),
            _qbtn("🤖 模型", {"action": "user_choice", "choice": "/model", "label": "切换模型"}),
        ],
    }
    quick_row_2 = {
        "tag": "column_set",
        "flex_mode": "trisect",
        "horizontal_spacing": "small",
        "columns": [
            _qbtn("⏱️ 任务", {"action": "open_cron_panel"}),
            _qbtn("🧠 记忆", {"action": "user_choice", "choice": "/memory", "label": "偏好记忆"}),
            _qbtn("📝 记事", {"action": "user_choice", "choice": "/note", "label": "记事本"}),
        ],
    }
    clear_row = {
        "tag": "column_set",
        "flex_mode": "none",
        "horizontal_spacing": "small",
        "columns": [
            _qbtn(
                "🧹 清空当前对话上下文",
                {"action": "user_choice", "choice": "/clear", "label": "清空上下文"},
                btn_type="danger",
                confirm={
                    "title": {"tag": "plain_text", "content": "确认清空当前对话上下文"},
                    "text": {"tag": "plain_text", "content": "清空后将开启全新对话（项目长效记忆不受影响），确定继续吗？"},
                },
            ),
        ],
    }

    elements.append({"tag": "hr"})
    if launch_row:
        elements.append(launch_row)
    elements.extend([quick_row_1, quick_row_2, clear_row])

    elements.append(create_footer())

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {"content": "💡 Antigravity 帮助与控制大厅", "tag": "plain_text"}
        },
        "elements": elements
    }


@as_card_v2
def build_status_card(cpu, mem_mb, uptime_str, status, restarts, err_logs="", git_status="未知", bot_stats=None):
    status_emoji = "🟢" if status == "online" else "🔴"
    if not bot_stats:
        bot_stats = {"total_requests": 0, "success_requests": 0, "failed_requests": 0}

    warm_sessions = bot_stats.get("warm_sessions")
    load_avg = bot_stats.get("load_avg", "")
    warm_line = f"\n- **活跃温池**：{warm_sessions} 个" if warm_sessions is not None else ""
    load_line = f"\n- **负载**：`{load_avg}`" if load_avg else ""

    desktop_block = ""
    show_launch_desktop_btn = False
    if bot_stats.get("bot_flavor") == "desktop":
        d_ls = bot_stats.get("desktop_ls") if isinstance(bot_stats.get("desktop_ls"), dict) else {}
        ls_addr = d_ls.get("ls_address") or ""
        ls_online = bool(d_ls.get("online"))
        app_running = bool(d_ls.get("app_running", ls_online))
        if ls_online:
            ls_line = "🟢 在线"
        elif app_running:
            ls_line = "🟡 已启动（连接中）"
        elif ls_addr:
            ls_line = "🔴 未启动"
            show_launch_desktop_btn = True
        else:
            ls_line = "⚪ 未启动"
            show_launch_desktop_btn = True
        desktop_block = f" · **桌面端连接**：{ls_line}"

    elements = [
        {
            "tag": "markdown",
            "content": f"**状态**：{status_emoji} {status.upper()}{desktop_block}\n**运行**：{uptime_str} · **重启**：{restarts} 次"
        },
        {"tag": "hr"},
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
                            "tag": "markdown",
                            "content": (
                                f"**📈 请求统计**\n"
                                f"- 总计：{bot_stats.get('total_requests', 0)}（成功 {bot_stats.get('success_requests', 0)} / 异常 {bot_stats.get('failed_requests', 0)}）\n"
                                f"- Tokens：{bot_stats.get('total_tokens', 0):,}"
                            ),
                        }
                    ],
                },
                {
                    "tag": "column",
                    "width": "weighted",
                    "weight": 1,
                    "elements": [
                        {
                            "tag": "markdown",
                            "content": f"**💻 资源占用**\n- CPU：{cpu}% · 内存：{mem_mb} MB{warm_line}{load_line}",
                        }
                    ],
                },
            ],
        },
        {
            "tag": "markdown",
            "content": f"**🌿 代码库 (Git)**\n{git_status}",
        },
    ]
    if err_logs and str(err_logs).strip():
        safe_err = sanitize_feishu_markdown(str(err_logs).strip()[-1800:])
        elements.append(
            build_collapsible_panel(
                "🚨 **最近异常日志（点击展开）**",
                [{"tag": "markdown", "content": f"```\n{safe_err}\n```"}],
                expanded=False,
            )
        )

    def _sbtn(label, value, btn_type="default"):
        return {
            "tag": "column",
            "width": "weighted",
            "weight": 1,
            "elements": [
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": label},
                    "type": btn_type,
                    "size": "small",
                    "width": "fill",
                    "value": value,
                }
            ],
        }

    elements.append({"tag": "hr"})
    if show_launch_desktop_btn:
        elements.append({
            "tag": "column_set",
            "flex_mode": "none",
            "horizontal_spacing": "small",
            "columns": [_sbtn("🚀 启动 Antigravity", {"action": "launch_desktop_app", "source": "status"}, "primary")],
        })
    elements.append({
        "tag": "column_set",
        "flex_mode": "bisect",
        "horizontal_spacing": "small",
        "columns": [
            _sbtn("🔄 秒级刷新", {"action": "refresh_status", "fetch_remote": False}, "default" if show_launch_desktop_btn else "primary"),
            _sbtn("🔍 检查远端更新", {"action": "refresh_status", "fetch_remote": True}),
        ],
    })
    elements.append({
        "tag": "column_set",
        "flex_mode": "bisect",
        "horizontal_spacing": "small",
        "columns": [
            _sbtn("🔐 权限体检", {"action": "user_choice", "choice": "/perm", "label": "权限体检"}),
            _sbtn("📊 查看配额", {"action": "user_choice", "choice": "/quota", "label": "查看配额"}),
        ],
    })
    elements.append(create_footer())

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {"content": "📊 服务器运行状态", "tag": "plain_text"}
        },
        "elements": elements
    }
