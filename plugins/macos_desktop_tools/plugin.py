"""macOS & Antigravity Desktop practical tools plugin.

Strictly isolated to macOS / Desktop flavor:
  - Background monitor (completion auto-push + low-disk alert) starts ONLY when
    `config.is_desktop_flavor()` is True; CLI deployments incur zero overhead.
  - macOS-native commands (`/screen`, `/clip`, `/focus`, `/awake`, `/macnotify`)
    verify `sys.platform == "darwin"` and enforce admin permission checks.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, Optional, Tuple

import config
from cards.common import create_footer, as_card_v2
from logger import log
from plugin_base import BasePlugin
from utils.auth import is_admin
from utils.mcp_manager import mask_sensitive_text


def send_macos_notification(title: str, body: str) -> Tuple[bool, str]:
    """Trigger a native macOS Notification Center banner via argv-safe osascript."""
    if sys.platform != "darwin":
        return False, "当前非 macOS 系统"
    clean_title = (title or "Antigravity 飞书助手").strip()[:100]
    clean_body = (body or "").strip()[:300]
    if not clean_body:
        return False, "通知内容不能为空"
    try:
        proc = subprocess.run(
            [
                "osascript",
                "-e", "on run argv",
                "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                "-e", "end run",
                "--",
                clean_title,
                clean_body,
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0:
            return True, "ok"
        return False, (proc.stderr or proc.stdout or "osascript 返回非零").strip()[:200]
    except Exception as exc:
        return False, str(exc)


def collect_mac_health_snapshot(*, disk_warn_pct: float = 92.0) -> Dict[str, Any]:
    """Collect host disk, memory, load, and Desktop LS reachability metrics."""
    disk_path = "/System/Volumes/Data" if os.path.exists("/System/Volumes/Data") else "/"
    disk_total_gb = 0.0
    disk_used_gb = 0.0
    disk_free_gb = 0.0
    disk_pct = 0.0
    try:
        du = shutil.disk_usage(disk_path)
        disk_total_gb = round(du.total / (1024 ** 3), 2)
        disk_used_gb = round(du.used / (1024 ** 3), 2)
        disk_free_gb = round(du.free / (1024 ** 3), 2)
        disk_pct = round((du.used / du.total) * 100.0, 2) if du.total > 0 else 0.0
    except Exception:
        pass

    mem_info = "未知"
    try:
        import psutil  # type: ignore
        vm = psutil.virtual_memory()
        mem_info = f"{vm.percent:.1f}%（可用 {vm.available / (1024 ** 3):.1f} GB / 共 {vm.total / (1024 ** 3):.1f} GB）"
    except Exception:
        pass

    load_str = "未知"
    try:
        la1, la5, la15 = os.getloadavg()
        load_str = f"{la1:.2f} / {la5:.2f} / {la15:.2f}"
    except Exception:
        pass

    ls_health = {"online": False, "ls_address": "", "sidecar_active": False}
    try:
        from utils.desktop_bridge import probe_desktop_ls_health
        ls_health = probe_desktop_ls_health(timeout=0.35)
    except Exception:
        pass

    return {
        "platform": sys.platform,
        "disk_path": disk_path,
        "disk_total_gb": disk_total_gb,
        "disk_used_gb": disk_used_gb,
        "disk_free_gb": disk_free_gb,
        "disk_pct": disk_pct,
        "disk_warning": disk_pct >= disk_warn_pct,
        "disk_warn_pct": disk_warn_pct,
        "memory": mem_info,
        "load_avg": load_str,
        "desktop_ls": ls_health,
    }


@as_card_v2
def build_mac_health_card(snap: Dict[str, Any], awake_active: bool = False) -> dict:
    """Build Feishu interactive card summarizing Mac & Desktop health."""
    disk_pct = float(snap.get("disk_pct") or 0.0)
    warn_pct = float(snap.get("disk_warn_pct") or 92.0)
    if disk_pct >= warn_pct:
        template = "red"
        disk_icon = "🔴"
    elif disk_pct >= 85.0:
        template = "orange"
        disk_icon = "🟡"
    else:
        template = "blue"
        disk_icon = "🟢"

    ls_info = snap.get("desktop_ls") if isinstance(snap.get("desktop_ls"), dict) else {}
    ls_addr = ls_info.get("ls_address") or ""
    ls_online = bool(ls_info.get("online"))
    app_running = bool(ls_info.get("app_running", ls_online))
    if ls_online:
        ls_text = f"🟢 在线 (`{ls_addr}`)"
    elif app_running:
        ls_text = "🟡 桌面端已启动（等待 LS 连接）"
    else:
        ls_text = f"🔴 未启动 (`{ls_addr}`)" if ls_addr else "⚪ 未启动"

    awake_text = "☕ 已开启防休眠 (`caffeinate`)" if awake_active else "⏸️ 未开启防休眠"
    body = (
        f"{disk_icon} **磁盘空间 (`{snap.get('disk_path', '/')}`)**: "
        f"**{disk_pct:.1f}%**（已用 {snap.get('disk_used_gb', 0)} GB / 共 {snap.get('disk_total_gb', 0)} GB，剩余 **{snap.get('disk_free_gb', 0)} GB**）\n"
        f"🧠 **内存占用**: {snap.get('memory', '未知')}\n"
        f"📈 **系统负载 (1/5/15m)**: `{snap.get('load_avg', '未知')}`\n"
        f"🖥️ **Desktop LS**: {ls_text}\n"
        f"🔋 **防休眠锁**: {awake_text}"
    )
    if snap.get("disk_warning"):
        body += f"\n\n⚠️ **低磁盘空间预警**：已超过 {warn_pct:.0f}% 阈值，建议及时清理构建缓存或旧日志。"

    health_actions = []
    if not ls_online and not app_running:
        health_actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🚀 启动 Antigravity"},
            "type": "primary",
            "value": {"action": "launch_desktop_app", "source": "machealth"},
        })
    health_actions.extend([
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "🔄 刷新健康状态"},
            "type": "default" if (not ls_online and not app_running) else "primary",
            "value": {"action": "user_choice", "choice": "/machealth", "label": "刷新健康状态"},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "📸 远程截屏"},
            "type": "default",
            "value": {"action": "user_choice", "choice": "/screen", "label": "远程截屏"},
        },
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "📊 查看配额"},
            "type": "default",
            "value": {"action": "user_choice", "choice": "/quota", "label": "查看配额"},
        },
    ])

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": template,
            "title": {"tag": "plain_text", "content": "🖥️ Mac 桌面宿主机健康看板"},
        },
        "elements": [
            {"tag": "markdown", "content": body},
            {"tag": "hr"},
            {
                "tag": "action",
                "layout": "flow",
                "actions": health_actions,
            },
            create_footer(),
        ],
    }


class MacOSDesktopToolsPlugin(BasePlugin):
    """Desktop-only macOS efficiency tools + completion auto-push + disk alert."""

    def __init__(self, plugin_dir: str, manifest: dict):
        super().__init__(plugin_dir, manifest)
        self._awake_proc: Optional[subprocess.Popen] = None
        self._awake_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None
        self._last_disk_alert_ts = 0.0
        self._disk_warn_pct = float(os.getenv("MACOS_DISK_WARN_PCT") or "92")

    def initialize(self):
        log.info(f"[Plugin:{self.plugin_id}] Initialized (desktop_flavor={config.is_desktop_flavor()}, platform={sys.platform}).")
        if config.is_desktop_flavor():
            self._start_desktop_monitor()

    def _start_desktop_monitor(self) -> None:
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._stop_event.clear()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            name="DesktopCompletionAndHealthMonitor",
            daemon=True,
        )
        self._monitor_thread.start()

    def _is_awake_running(self) -> bool:
        with self._awake_lock:
            if self._awake_proc is not None and self._awake_proc.poll() is None:
                return True
            self._awake_proc = None
            return False

    def _stop_awake(self) -> bool:
        with self._awake_lock:
            if self._awake_proc is not None and self._awake_proc.poll() is None:
                try:
                    self._awake_proc.terminate()
                    self._awake_proc.wait(timeout=2)
                except Exception:
                    try:
                        self._awake_proc.kill()
                    except Exception:
                        pass
                self._awake_proc = None
                return True
            self._awake_proc = None
            return False

    def _start_awake(self, duration_sec: int = 0) -> Tuple[bool, str]:
        if sys.platform != "darwin":
            return False, "防休眠 (`caffeinate`) 仅支持 macOS 系统。"
        caffeinate_bin = shutil.which("caffeinate") or "/usr/bin/caffeinate"
        if not os.path.exists(caffeinate_bin):
            return False, "未找到 `caffeinate` 系统工具。"
        self._stop_awake()
        cmd = [caffeinate_bin, "-dimsu"]
        if duration_sec > 0:
            cmd.extend(["-t", str(int(duration_sec))])
        try:
            with self._awake_lock:
                self._awake_proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
            dur_txt = f"（持续 {duration_sec // 60} 分钟）" if duration_sec >= 60 else (f"（持续 {duration_sec} 秒）" if duration_sec > 0 else "（持续直至 `/awake off`）")
            return True, f"☕ 已开启 macOS 防休眠锁{dur_txt}。"
        except Exception as exc:
            return False, f"启动 `caffeinate` 失败：{exc}"

    def _check_and_push_disk_alert(self, now_ts: Optional[float] = None) -> bool:
        """Check macOS disk usage and push rate-limited Feishu alert to admin if >= threshold."""
        if sys.platform != "darwin":
            return False
        ts = now_ts if now_ts is not None else time.time()
        # Rate-limit alerts to at most once every 6 hours
        if self._last_disk_alert_ts > 0 and (ts - self._last_disk_alert_ts) < 6 * 3600:
            return False
        snap = collect_mac_health_snapshot(disk_warn_pct=self._disk_warn_pct)
        if not snap.get("disk_warning"):
            return False
        try:
            from utils.auth import get_admin_chat_id
            admin_chat = get_admin_chat_id()
            if not admin_chat:
                return False
            card = build_mac_health_card(snap, awake_active=self._is_awake_running())
            self.send_card(admin_chat, card)
            self._last_disk_alert_ts = ts
            log.warning(f"[MacDesktopTools] Pushed low-disk alert ({snap['disk_pct']}%) to admin chat {admin_chat}")
            return True
        except Exception as exc:
            log.debug(f"[MacDesktopTools] Disk alert push failed: {exc}")
            return False

    def _poll_desktop_completions_once(self) -> int:
        """Scan chat sessions with desktop_notify enabled and push finished Desktop turns."""
        pushed = 0
        try:
            from database import load_sessions, save_session
            from utils.desktop_bridge import poll_desktop_completion_update

            sessions = load_sessions() or {}
            for chat_id, sdata in sessions.items():
                if not isinstance(sdata, dict):
                    continue
                if not sdata.get("desktop_notify"):
                    continue
                update = poll_desktop_completion_update(chat_id, sdata)
                if not update:
                    continue
                save_session(chat_id, sdata)
                card = {
                    "config": {"wide_screen_mode": True},
                    "header": {
                        "template": "green",
                        "title": {"tag": "plain_text", "content": "🖥️ Antigravity 桌面端任务完成回传"},
                    },
                    "elements": [
                        {
                            "tag": "markdown",
                            "content": (
                                f"• **桌面端会话**: `{update['desktop_conv_id']}`\n"
                                f"• **状态**: `{update['run_state']}`\n\n"
                                f"**最新结果摘要**：\n{update['summary_preview']}"
                            ),
                        },
                        {"tag": "hr"},
                        {
                            "tag": "action",
                            "layout": "flow",
                            "actions": [
                                {
                                    "tag": "button",
                                    "text": {"tag": "plain_text", "content": "🔄 拉回飞书继续 (/pull)"},
                                    "type": "primary",
                                    "value": {"action": "user_choice", "choice": "/pull", "label": "拉回飞书"},
                                },
                            ],
                        },
                        create_footer(),
                    ],
                }
                self.send_card(chat_id, card)
                pushed += 1
        except Exception as exc:
            log.debug(f"[MacDesktopTools] Completion poll error: {exc}")
        return pushed

    def _monitor_loop(self) -> None:
        last_disk_check = 0.0
        # Brief initial delay so startup settles before background checks
        if self._stop_event.wait(10.0):
            return
        while not self._stop_event.is_set():
            try:
                self._poll_desktop_completions_once()
                now_ts = time.time()
                if now_ts - last_disk_check >= 1800.0:
                    last_disk_check = now_ts
                    self._check_and_push_disk_alert(now_ts)
            except Exception as exc:
                log.debug(f"[MacDesktopTools] Monitor iteration error: {exc}")
            if self._stop_event.wait(20.0):
                break

    def on_service_restarting(self):
        self._stop_event.set()
        self._stop_awake()

    async def on_command(self, command: str, args: str, chat_id: str, message_id: str, session_data: dict) -> bool:
        cmd = command.lower().strip()
        if cmd not in ("/screen", "/clip", "/focus", "/awake", "/macnotify", "/machealth"):
            return False

        if not config.is_desktop_flavor():
            await self.send_reply_text_async(
                message_id,
                f"ℹ️ `{cmd}` 为 **Antigravity 桌面端专属指令**，当前机器人运行于 CLI 模式，暂未启用。",
            )
            return True

        if not is_admin(chat_id):
            await self.send_reply_text_async(message_id, f"🔒 `{cmd}` 仅管理员可用。")
            return True

        arg_s = (args or "").strip()

        if cmd == "/machealth":
            snap = await asyncio.to_thread(collect_mac_health_snapshot, disk_warn_pct=self._disk_warn_pct)
            card = build_mac_health_card(snap, awake_active=self._is_awake_running())
            await self.send_reply_card_async(message_id, card)
            return True

        if sys.platform != "darwin":
            await self.send_reply_text_async(message_id, f"ℹ️ `{cmd}` 仅支持 macOS 桌面端宿主机运行（当前平台：`{sys.platform}`）。")
            return True

        if cmd == "/screen":
            await self._handle_screen(arg_s, message_id)
            return True

        if cmd == "/clip":
            await self._handle_clip(arg_s, message_id)
            return True

        if cmd == "/focus":
            await self._handle_focus(arg_s, message_id, session_data)
            return True

        if cmd == "/awake":
            await self._handle_awake(arg_s, message_id)
            return True

        if cmd == "/macnotify":
            await self._handle_macnotify(arg_s, message_id)
            return True

        return False

    async def _handle_screen(self, args: str, message_id: str) -> None:
        mode = args.lower() if args else "full"
        fd, tmp_png = tempfile.mkstemp(prefix="feishu_mac_screen_", suffix=".png")
        os.close(fd)
        try:
            sc_bin = shutil.which("screencapture") or "/usr/sbin/screencapture"
            cmd = [sc_bin, "-x", tmp_png]
            if mode in ("app", "window", "antigravity"):
                # Best-effort capture Antigravity window region via osascript bounds
                try:
                    b_proc = await asyncio.to_thread(
                        subprocess.run,
                        [
                            "osascript",
                            "-e", 'tell application "System Events" to tell process "Antigravity" to get {position, size} of window 1',
                        ],
                        capture_output=True,
                        text=True,
                        timeout=4,
                    )
                    nums = re.findall(r"-?\d+", b_proc.stdout or "")
                    if b_proc.returncode == 0 and len(nums) >= 4:
                        x, y, w, h = nums[:4]
                        if int(w) > 50 and int(h) > 50:
                            cmd = [sc_bin, "-x", "-R", f"{x},{y},{w},{h}", tmp_png]
                except Exception:
                    pass

            proc = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=15)
            if proc.returncode != 0 or not os.path.isfile(tmp_png) or os.path.getsize(tmp_png) == 0:
                err_txt = (proc.stderr or proc.stdout or "screencapture 失败，请检查 macOS 屏幕录制权限").strip()[:240]
                await self.send_reply_text_async(message_id, f"❌ 远程截屏失败：{err_txt}")
                return

            from lark_client import send_local_file_as_reply
            ok = await asyncio.to_thread(send_local_file_as_reply, message_id, tmp_png)
            if not ok:
                await self.send_reply_text_async(message_id, "❌ 截屏成功，但上传发送至飞书失败。")
        except Exception as exc:
            await self.send_reply_text_async(message_id, f"❌ 远程截屏异常：{exc}")
        finally:
            if os.path.exists(tmp_png):
                try:
                    os.unlink(tmp_png)
                except OSError:
                    pass

    async def _handle_clip(self, args: str, message_id: str) -> None:
        low = args.lower()
        if not args or low in ("get", "read", "show"):
            try:
                proc = await asyncio.to_thread(subprocess.run, ["pbpaste"], capture_output=True, text=True, timeout=5)
                if proc.returncode != 0:
                    await self.send_reply_text_async(message_id, f"❌ 读取 Mac 剪贴板失败：{proc.stderr.strip()[:200]}")
                    return
                content = mask_sensitive_text(proc.stdout or "").strip()
                if not content:
                    await self.send_reply_text_async(message_id, "📋 当前 Mac 剪贴板为空。")
                    return
                preview = content[:3000] + ("\n…*(已截断)*" if len(content) > 3000 else "")
                await self.send_reply_text_async(message_id, f"📋 **Mac 当前剪贴板内容**（共 {len(content)} 字符）：\n```\n{preview}\n```")
            except Exception as exc:
                await self.send_reply_text_async(message_id, f"❌ 读取剪贴板异常：{exc}")
            return

        payload = args[4:].strip() if low.startswith("set ") else args
        try:
            proc = await asyncio.to_thread(
                subprocess.run, ["pbcopy"], input=payload, capture_output=True, text=True, timeout=5
            )
            if proc.returncode == 0:
                await self.send_reply_text_async(message_id, f"✅ 已写入 Mac 剪贴板（{len(payload)} 字符）。")
            else:
                await self.send_reply_text_async(message_id, f"❌ 写入 Mac 剪贴板失败：{proc.stderr.strip()[:200]}")
        except Exception as exc:
            await self.send_reply_text_async(message_id, f"❌ 写入剪贴板异常：{exc}")

    async def _handle_focus(self, args: str, message_id: str, session_data: dict) -> None:
        target = args.strip()
        cmd = ["open", "-a", "Antigravity"]
        label = "Antigravity"
        if target.lower() in ("project", "proj", "ws"):
            proj = str((session_data or {}).get("project") or "").strip()
            if proj and proj not in ("默认", "Default") and os.path.isdir(proj):
                cmd.append(proj)
                label = f"Antigravity ({os.path.basename(proj)})"
        elif target and os.path.exists(os.path.expanduser(target)):
            exp = os.path.abspath(os.path.expanduser(target))
            cmd.append(exp)
            label = f"Antigravity ({os.path.basename(exp)})"
        elif target:
            cmd = ["open", "-a", target]
            label = target

        try:
            proc = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=8)
            if proc.returncode == 0:
                await self.send_reply_text_async(message_id, f"🪟 已前置唤醒 macOS 窗口：**`{label}`**。")
            else:
                err_txt = (proc.stderr or proc.stdout or "唤醒失败").strip()[:200]
                await self.send_reply_text_async(message_id, f"❌ 唤醒窗口失败：{err_txt}")
        except Exception as exc:
            await self.send_reply_text_async(message_id, f"❌ 唤醒窗口异常：{exc}")

    async def _handle_awake(self, args: str, message_id: str) -> None:
        sub = args.lower().strip()
        if not sub or sub == "status":
            state = "☕ 运行中（防休眠已开启）" if self._is_awake_running() else "⏸️ 未开启"
            await self.send_reply_text_async(
                message_id,
                f"🔋 **macOS 防休眠状态**：{state}\n\n用法：`/awake on` | `/awake 60m` | `/awake off`",
            )
            return
        if sub in ("off", "stop", "0", "disable"):
            stopped = self._stop_awake()
            msg = "⏸️ 已释放 macOS 防休眠锁。" if stopped else "ℹ️ 当前未开启防休眠锁。"
            await self.send_reply_text_async(message_id, msg)
            return

        dur_sec = 0
        if sub not in ("on", "start", "1", "enable"):
            m = re.fullmatch(r"(\d+)\s*([smh]?)", sub)
            if not m:
                await self.send_reply_text_async(message_id, "❌ 无效参数，示例：`/awake on`、`/awake 60m`、`/awake 2h`、`/awake off`")
                return
            num = int(m.group(1))
            unit = m.group(2) or "m"
            dur_sec = num * (3600 if unit == "h" else (60 if unit == "m" else 1))
            dur_sec = min(dur_sec, 86400)

        _, msg = self._start_awake(duration_sec=dur_sec)
        await self.send_reply_text_async(message_id, msg)

    async def _handle_macnotify(self, args: str, message_id: str) -> None:
        if not args:
            await self.send_reply_text_async(message_id, "用法：`/macnotify 标题 | 通知内容` 或 `/macnotify 通知内容`")
            return
        if "|" in args or "｜" in args:
            parts = [p.strip() for p in re.split(r"[|｜]", args, maxsplit=1)]
            title, body = parts[0] or "Antigravity 飞书助手", parts[1] if len(parts) > 1 else ""
        else:
            title, body = "Antigravity 飞书助手", args
        ok, err = await asyncio.to_thread(send_macos_notification, title, body)
        if ok:
            await self.send_reply_text_async(message_id, f"🔔 已在 Mac 右上角弹出原生通知：**{title}** — {body[:120]}")
        else:
            await self.send_reply_text_async(message_id, f"❌ 发送 macOS 通知失败：{err}")
