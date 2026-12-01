#!/usr/bin/env python3
"""Zero-dependency stdio MCP Server for Antigravity Desktop -> Feishu reply & file delivery."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional


def _locate_bot_root() -> str:
    env_dir = os.environ.get("FEISHU_BOT_DIR", "").strip()
    candidates: List[str] = []
    if env_dir:
        candidates.append(os.path.abspath(os.path.expanduser(env_dir)))
    here = os.path.dirname(os.path.abspath(__file__))
    # desktop_plugin/feishu-bridge/mcp -> repo root
    candidates.append(os.path.abspath(os.path.join(here, "..", "..", "..")))
    candidates.append(os.path.expanduser("~/antigravity-feishu-bot"))
    candidates.append(os.path.expanduser("~/github/antigravity-feishu-bot"))
    for c in candidates:
        if c and os.path.isfile(os.path.join(c, "send_to_feishu.py")):
            return c
    return ""


def _locate_python_for_bot(bot_root: str) -> str:
    for rel in ("venv/bin/python3", ".venv/bin/python3"):
        p = os.path.join(bot_root, rel)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return sys.executable or shutil.which("python3") or "python3"


def _run_send_cli(args: List[str]) -> Dict[str, Any]:
    bot_root = _locate_bot_root()
    if not bot_root:
        return {"ok": False, "text": "未找到 antigravity-feishu-bot/send_to_feishu.py，请检查 FEISHU_BOT_DIR。"}
    py_bin = _locate_python_for_bot(bot_root)
    script_path = os.path.join(bot_root, "send_to_feishu.py")
    env = os.environ.copy()
    if not env.get("FEISHU_ENV_FILE") and os.path.isfile(os.path.join(bot_root, ".env.desktop")):
        env["FEISHU_ENV_FILE"] = os.path.join(bot_root, ".env.desktop")
        env.setdefault("FEISHU_DB_PATH", os.path.join(bot_root, "antigravity_bot_desktop.db"))
    try:
        proc = subprocess.run(
            [py_bin, script_path, *args],
            cwd=bot_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return {"ok": proc.returncode == 0, "text": out or f"exit={proc.returncode}"}
    except Exception as exc:
        return {"ok": False, "text": f"调用 send_to_feishu.py 失败: {exc}"}


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "feishu_reply",
        "description": "将桌面端任务总结或进度卡片发送回关联的飞书会话（省略 chat_id 时自动发给最近活跃会话）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要推送到飞书的 Markdown/文本正文"},
                "title": {"type": "string", "description": "可选：卡片标题（如「桌面端同步」）"},
                "chat_id": {"type": "string", "description": "可选：目标飞书会话 ID（oc_xxx / ou_xxx）"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "feishu_send_file",
        "description": "将桌面端生成的本地文件/报告/压缩包/图片发送给飞书会话（禁止发送 .env 或密钥文件）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "待发送本地文件的绝对路径"},
                "caption": {"type": "string", "description": "可选：附带说明文字"},
                "chat_id": {"type": "string", "description": "可选：目标飞书会话 ID（省略则发给最近活跃会话）"},
            },
            "required": ["file_path"],
        },
    },
]


def handle_rpc_request(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    req_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}} if req_id is not None else None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": str(params.get("protocolVersion") or "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "feishu-bridge-mcp", "version": "1.0.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if name == "feishu_reply":
            text = str(arguments.get("text") or "").strip()
            if not text:
                res = {"ok": False, "text": "参数错误: text 不能为空"}
            else:
                cli_args = ["--text", text]
                if arguments.get("title"):
                    cli_args.extend(["--title", str(arguments["title"])])
                if arguments.get("chat_id"):
                    cli_args.append(str(arguments["chat_id"]))
                res = _run_send_cli(cli_args)
        elif name == "feishu_send_file":
            fp = str(arguments.get("file_path") or "").strip()
            if not fp:
                res = {"ok": False, "text": "参数错误: file_path 不能为空"}
            else:
                cli_args = [fp]
                if arguments.get("chat_id"):
                    cli_args.append(str(arguments["chat_id"]))
                if arguments.get("caption"):
                    cli_args.extend(["--caption", str(arguments["caption"])])
                res = _run_send_cli(cli_args)
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": res["text"]}],
                "isError": not bool(res["ok"]),
            },
        }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        if not isinstance(msg, dict):
            continue
        resp = handle_rpc_request(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
