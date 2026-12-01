# Feishu Bot Desktop Bridge（macOS Antigravity 2.0 折中方案）

本插件用于将 `antigravity-feishu-bot` 作为 **Sidecar** 托管在 macOS 的 Antigravity 2.0 桌面端中，并与手机飞书端实现 **ACP 主力 + 双向接力（`/desktop` ↔ `/pull` / `/feishu`）**。

## 架构特点
- **飞书端体验零降级**：继续走 `agy acp --stdio`，完整保留流式打字机卡片、切模型、中途转向与飞书权限审批卡片。
- **任意项目秒切不受限**：`/project` 继续无缝切换本地任意目录。
- **桌面端随时接手**：在飞书发送 `/desktop` 即可将当前上下文转进 Antigravity 桌面端窗口；离开电脑时在桌面端发 `/feishu`，或在手机飞书发 `/pull`（或开启 `/desktop auto on`）拉回最新进展。

## macOS 快速安装

1. 在仓库根目录执行自动安装脚本（会自动检测 Homebrew / `agy` / Python venv、校验并安装桌面端插件、写入 `~/.gemini/config/config.json`）：
   ```bash
   python3 tools/install_macos_desktop.py
   ```
2. 重启或打开 **Antigravity 2.0** 桌面端即可自动拉起 Sidecar。
