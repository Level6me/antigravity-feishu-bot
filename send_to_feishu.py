#!/usr/bin/env python3
"""通过飞书 Lark API 将本地文件或文本/卡片消息发送到指定飞书会话（默认最近活跃会话）。

用法：
    python3 send_to_feishu.py <file_path> [chat_id] [--caption "说明文字"]
    python3 send_to_feishu.py --text "进度更新..." [chat_id] [--title "桌面端同步"]

示例：
    python3 send_to_feishu.py docs/README.md
    python3 send_to_feishu.py report.pdf oc_xxxx --caption "这是导出的验收报告"
    python3 send_to_feishu.py speech.opus oc_xxxx
    python3 send_to_feishu.py --text "已完成登录重构，请查收" --title "Antigravity 桌面端同步" oc_xxxx

chat_id 省略时自动取数据库中最近活跃的会话。
"""

import os
import sys
import argparse
from contextlib import closing

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database import get_db
from lark_client import send_card_to_chat_sdk, send_local_file_to_chat, send_text_to_chat_sdk
from multimodal import is_sensitive_upload_path, MAX_FILE_UPLOAD_BYTES


def resolve_default_chat_id():
    """返回最近活跃会话 chat_id：优先 auth_sessions，回退 chat_sessions。"""
    try:
        with closing(get_db()) as conn:
            row = conn.execute(
                "SELECT chat_id FROM auth_sessions ORDER BY last_request_at DESC LIMIT 1"
            ).fetchone()
            if row and row[0]:
                return row[0]
            row = conn.execute("SELECT chat_id FROM chat_sessions LIMIT 1").fetchone()
            return row[0] if row else None
    except Exception as e:
        print(f"[send_to_feishu] 读取默认会话失败: {e}", file=sys.stderr)
        return None


def send_file(file_path, chat_id=None, caption=None):
    """发送本地文件到会话；chat_id 省略时自动定位最近活跃会话。
    返回 (ok, message)。
    """
    abs_path = os.path.abspath(os.path.expanduser(file_path))
    if not os.path.isfile(abs_path):
        return False, f"文件不存在或不是普通文件: {abs_path}"
    if is_sensitive_upload_path(abs_path):
        return False, f"出于安全策略禁止发送敏感/凭证文件: {abs_path}"
    file_size = os.path.getsize(abs_path)
    if file_size <= 0:
        return False, f"文件为空 (0 字节)，飞书不支持上传空文件: {abs_path}"
    if file_size > MAX_FILE_UPLOAD_BYTES:
        return False, f"文件超过飞书 30MB 单文件上限 ({file_size / (1024 * 1024):.1f} MB): {abs_path}"

    chat_id = chat_id or resolve_default_chat_id()
    if not chat_id:
        return False, "未找到目标会话，请显式传入 chat_id"

    ok = send_local_file_to_chat(chat_id, abs_path, caption=caption)
    if ok:
        return True, f"✅ 已通过 Lark API 成功发送文件: {abs_path} -> {chat_id}"
    return False, f"❌ 发送失败: {abs_path} -> {chat_id}"


def send_message(text, chat_id=None, title=None):
    """发送文本或卡片消息到飞书会话（供 Antigravity 桌面端回传进度）。"""
    clean_text = (text or "").strip()
    if not clean_text:
        return False, "消息正文不能为空"
    chat_id = chat_id or resolve_default_chat_id()
    if not chat_id:
        return False, "未找到目标会话，请显式传入 chat_id"

    if title:
        card = {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": str(title).strip()[:120]},
                "template": "indigo",
            },
            "elements": [{"tag": "markdown", "content": clean_text[:12000]}],
        }
        ok = send_card_to_chat_sdk(chat_id, card)
    else:
        ok = send_text_to_chat_sdk(chat_id, clean_text)

    if ok:
        return True, f"✅ 已通过 Lark API 成功推送消息 -> {chat_id}"
    return False, f"❌ 消息推送失败 -> {chat_id}"


def main():
    parser = argparse.ArgumentParser(description="使用飞书 Lark API 发送本地文件、语音或文本/卡片到飞书会话")
    parser.add_argument("target", nargs="?", default=None, help="本地文件路径；若传 --text 则此位置可传 chat_id 或省略")
    parser.add_argument("chat_id", nargs="?", default=None, help="目标会话 ID（省略则自动使用最近活跃会话）")
    parser.add_argument("--caption", default=None, help="可选：文件附带说明文字")
    parser.add_argument("--text", default=None, help="发送纯文本或 Markdown 卡片内容（无需上传文件）")
    parser.add_argument("--title", default=None, help="配合 --text 使用，指定卡片标题")
    args = parser.parse_args()

    if args.text is not None:
        target_chat = args.chat_id or (
            args.target if (args.target and args.target.startswith(("oc_", "ou_", "on_"))) else None
        )
        ok, msg = send_message(args.text, target_chat, title=args.title)
    else:
        if not args.target:
            parser.error("发送文件时必须提供文件路径 target（发送文本请使用 --text）")
        ok, msg = send_file(args.target, args.chat_id, args.caption)
    print(f"[send_to_feishu] {msg}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
