---
name: feishu
description: >-
  将 Antigravity 桌面端当前会话的结论、修改文件清单或产物文件回传同步到飞书会话。
  当用户在桌面端输入 /feishu、要求「同步回飞书」或结束由飞书接力来的任务时使用。
---

# 同步桌面端进展回飞书

1. 如果当前工作区存在 `.agents/feishu_handoff.md`，先读取其中的「来源飞书会话（`chat_id`）」与回传 CLI 路径。
2. 凝练总结本次在桌面端完成的改动、关键结论与验证结果（简体中文）。
3. 优先调用 MCP 工具 `feishu_reply` / `feishu_send_file` 回传摘要或文件；若当前会话未挂载 MCP 工具，再使用 `run_command` 调用 `send_to_feishu.py`：
   ```bash
   python3 <FEISHU_BOT_DIR>/send_to_feishu.py --text "<简体中文摘要>" --title "桌面端同步" [chat_id]
   ```
   （若省略 `[chat_id]`，脚本会自动发送给最近活跃的飞书会话。）
4. 如需把生成的文件/报告一并发送给飞书，追加执行：
   ```bash
   python3 <FEISHU_BOT_DIR>/send_to_feishu.py "<文件绝对路径>" [chat_id]
   ```
5. 严禁在推送正文中打印任何 API Token、密码或私钥。
