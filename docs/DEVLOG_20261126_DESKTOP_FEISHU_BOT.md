# 开发日志：Antigravity 桌面端（macOS App）飞书机器人兼容性调研与架构方案

- **日期**：2026-11-26
- **来源会话**：`3b881cff-6d78-41d4-a9fa-e735b392f309`
- **关联项目**：`/home/ubuntu/antigravity-feishu-bot`（当前基线提交：`2bfa633`）
- **当前状态**：架构调研与方案定型完成，待在 macOS Antigravity 桌面端实测验证 2 项接口细节后启动 MVP 开发。

---

## 一、背景与需求明确

1. **初始问题**：评估当前 `antigravity-feishu-bot` 项目是否兼容 Antigravity macOS 桌面端（Antigravity 2.0 App / Antigravity IDE）。
2. **明确目标**：并非将飞书机器人本身套壳为独立桌面应用，而是**专门面向官方 Antigravity 桌面端（特别是 macOS App）开发一套原生适配的飞书机器人**——用户在手机飞书发送消息，直接驱动 Mac 上运行的 Antigravity 桌面端创建/续聊真实会话（在桌面端左侧栏实时可见），并将执行进度与最终结果回传到飞书。

---

## 二、当前项目与 Antigravity 桌面端的兼容性评估

### 1. 为什么当前 CLI 版机器人不能直接驱动桌面端 GUI
- 当前项目核心引擎（`acp_client.py` / `session_pool.py` / `executor.py`）依赖 `agy` CLI 提供的 `agy acp --stdio`（JSON-RPC 长连接）与 `agy --output-format stream-json` 子进程协议，数据目录默认为 `~/.gemini/antigravity-cli/`。
- 官方 Antigravity 桌面端（Electron App / IDE）是独立客户端，数据目录在 `~/.gemini/antigravity/`（含 `brain/<uuid>/`、`conversations/<uuid>.db`、`annotations/` 等），不通过 `agy acp --stdio` 直接暴露 GUI 会话。
- 两者互通部分：工作区级 `.agents/`（Rules / Skills / Plugins）以及部分 MCP 配置可共享。

### 2. 若在 macOS 上运行当前 CLI 版机器人需补齐的轻量适配（备查）
- `config.py`：`find_antigravity_bin()` 补充 Apple Silicon Homebrew 路径 `/opt/homebrew/bin/agy`。
- `executor.py`：无 `/proc` 时的 `ps -eo` 降级分支需区分 `sys.platform == "darwin"`，适配 BSD `ps` 参数（当前 `wchan:20` / `cputime` 为 GNU 语法）。
- `commands.py` / `math_decision_model.py`：`/status` 指标与 IO 活性强依赖 `/proc/self/stat`、`/proc/uptime`、`/proc/<pid>/io`，macOS 下需补 `resource` / `sysctl` / `ps` 降级。
- `install.sh`：面向 Linux/systemd，macOS 需改为 `venv` + `pm2` 或 `launchd`。

---

## 三、官方 Antigravity 桌面端原生飞书机器人架构方案（已定型）

基于官方最新文档（`https://antigravity.google/docs/sidecars.md`、`plugins.md`、`hooks.md` 及内置 `conversations` Skill），Antigravity 桌面端已原生提供 **Plugin + Sidecar + `agentapi` + Lifecycle Hooks** 完整扩展闭环，**无需依赖 `agy` CLI**：

```text
手机飞书 ◀──(WebSocket 长连接 / CardKit)──▶ Sidecar 后台进程 (随桌面端自启/自愈)
                                                │
                 下行：创建/续聊会话             │             上行：结果与进度回传
                 agentapi new-conversation      ▼             Stop/PostInvocation Hook
                 agentapi send-message   [Antigravity 桌面端]   + brain/<id>/ 轨迹监听
```

### 核心组件设计

1. **托管常驻进程：Sidecar（专属于 Antigravity App）**
   - 配置路径：`~/.gemini/config/sidecars/<sidecar-id>/sidecar.json` 或插件内 `~/.gemini/config/plugins/<pluginName>/sidecars/<sidecar-id>/sidecar.json`。
   - 启用配置：在 `~/.gemini/config/config.json` 中声明 `"enabled": true` 并绑定 `"projectId"`。
   - 生命周期由 Antigravity 桌面端全自动托管（`restart_policy: "always"`），持久化目录由环境变量 `$ANTIGRAVITY_EXECUTABLE_DATA_DIR` 提供，日志自动输出至 `~/.gemini/antigravity/sidecar_data/<sidecarId>/logs/`，`agentapi` 调用事件落盘在 `events/`。

2. **飞书 → 桌面端（下行驱动与多轮续聊）：内置 `agentapi` + `ConversationService`**
   - Sidecar 的 `PATH` 自动包含 `agentapi`：
     - 新开会话：`agentapi new-conversation "<prompt>"`（在桌面端左侧栏直接生成真实会话）。
     - 多轮续聊：`agentapi send-message <conversation_id> "<prompt>"`（Sidecar 持久化 `feishu_chat_id ↔ conversation_id` 映射实现多轮上下文绑定）。
   - 辅助管理：可结合桌面端语言服务的 Connect HTTP+JSON 接口 `http://$ANTIGRAVITY_LS_ADDRESS/product.v1.ConversationService/<Method>`（带 `x-antigravity-csrf-token`）实现 `ListConversations`、`GetConversation`（含 `RUN_STATE_IDLE` / `RUN_STATE_RUNNING` / `RUN_STATE_CANCELLING`）、`UpdateConversation`、`DeleteConversation`。

3. **桌面端 → 飞书（上行回传与交互）：Lifecycle Hooks + 轨迹监听**
   - **完工回传**：通过 `Stop` / `PostInvocation` Hook（`hooks.json`）在每轮结束时自动回调 Sidecar 本地 HTTP 端口或直接推送飞书卡片。
   - **过程流式同步（增强）**：监听 `~/.gemini/antigravity/brain/<conversation_id>/` 下的轨迹增量变化，实时更新飞书卡片进度。
   - **敏感操作远程审批（进阶）**：利用 `PreToolUse` Hook 向飞书发送确认卡片，手机点同意后再放行。

4. **主动发文件/图表：内置 `Skill` / `MCP Server`**
   - 打包轻量 `Skill` 或本地 `MCP` 工具（如 `feishu_send_file`），桌面端 Agent 生成报告、截图、压缩包后直接推送到对应飞书会话。

---

## 四、建议的最小插件工程结构

```text
~/.gemini/config/plugins/feishu-desktop-bot/
├── .antigravity-plugin/plugin.json   # 插件清单（声明 hooks / skills / mcp / 配置变量）
├── sidecars/feishu-bridge/
│   ├── sidecar.json                  # 桌面端托管的飞书长连接桥接进程
│   ├── bridge.py                     # 收飞书消息 → 调 agentapi；收 Hook 回调 → 发飞书卡片
│   └── lark_client.py                # 复用当前项目的飞书长连接与 CardKit 客户端
├── hooks.json                        # Stop / PostInvocation 完工回调（可选 PreToolUse 审批）
└── skills/feishu-deliver/SKILL.md    # 指导桌面端 Agent 主动向飞书投递文件
```

### 参考配置片段

`sidecar.json`：
```json
{
  "display_name": "Feishu Bot Bridge",
  "description": "连接飞书与 Antigravity 桌面端会话",
  "command": "python3",
  "args": ["bridge.py"],
  "restart_policy": "always",
  "env": {
    "FEISHU_APP_ID": "${FEISHU_APP_ID}",
    "FEISHU_APP_SECRET": "${FEISHU_APP_SECRET}"
  }
}
```

`~/.gemini/config/config.json`：
```json
{
  "sidecars": {
    "feishu-desktop-bot/feishu-bridge": {
      "enabled": true,
      "projectId": "<桌面端项目ID>"
    }
  }
}
```

---

## 五、当前项目可复用资产清单

- **可直接复用（约 70% 代码）**：
  - `lark_client.py`：飞书 WebSocket 长连接、CardKit 流式卡片、图文/文件收发。
  - `cards/`：状态卡片、交互按钮、模型/会话列表模板。
  - `send_to_feishu.py`：飞书主动文件投递工具。
  - 白名单校验与多模态附件处理逻辑。
- **需新写的执行桥接层**：
  - 用轻量 `DesktopBridge` 替代原 `acp_client.py` / `session_pool.py` / `executor.py`，封装 `agentapi` 调用、`chat_id ↔ conversation_id` 状态存储与 Hook 本地回调服务。

---

## 六、后续继续开发待办清单（Next Steps）

1. **[实测 1]** 在 macOS Antigravity 桌面端运行一次测试 Sidecar，确认 `agentapi new-conversation` 返回 `conversation_id` 的精确来源与格式（stdout 文本 vs `~/.gemini/antigravity/sidecar_data/<id>/events/` JSON）。
2. **[实测 2]** 验证桌面端 `Stop` / `PostInvocation` Hook 通过 `stdin` 传入的 JSON 字段，确认是否直接包含本轮最终回复正文与 `conversation_id`，或需从 `~/.gemini/antigravity/brain/<id>/` / `conversations/<id>.db` 读取。
3. **[MVP 开发]** 初始化 `feishu-desktop-bot` 插件仓库骨架，实现：
   - 飞书收消息 → `agentapi new-conversation` / `send-message` 路由；
   - 桌面端完成回复 → Hook 回调 Sidecar → 飞书卡片回传；
   - 基础斜杠命令（`/new` 新开会话、`/list` 列出桌面端会话、`/bind <id>` 绑定已有桌面端会话）。
4. **[增强迭代]** 接入轨迹实时进度刷卡、文件主动投递 Skill 与 `PreToolUse` 飞书远程审批。
