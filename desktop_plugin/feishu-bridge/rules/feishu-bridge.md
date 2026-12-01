---
trigger: always_on
description: Rules for Antigravity Desktop sessions handed off from Feishu Bot
---

# Feishu Desktop Handoff Rule

- 如果会话以 `[Feishu -> Antigravity Desktop 接力上下文]` 开头，或工作区存在 `.agents/feishu_handoff.md`：
  1. 优先在提示中指定的「目标工作区目录」内开展工作。
  2. 完成后若用户要求回传结果，或需要通知手机端用户，优先调用 MCP 工具 `feishu_reply` / `feishu_send_file`（或运行接力提示中给出的 `send_to_feishu.py --text` 命令）将简体中文摘要推回对应飞书会话。
  3. 严禁泄露 `.env`、API Token、SSH 密码或私钥。
