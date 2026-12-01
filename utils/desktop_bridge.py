"""Bidirectional bridge between Feishu Bot (ACP) and Antigravity 2.0 Desktop App.

Enables the compromise workflow on macOS (and Sidecar environments):
  1. Primary interaction stays on `agy acp --stdio` (preserving streaming cards, model switching,
     mid-turn steering, and Feishu interactive permission approvals).
  2. `/desktop` hands off current Feishu context + workspace to Antigravity Desktop GUI via
     `ConversationService` HTTP+JSON or `agentapi new-conversation` (plus `.agents/feishu_handoff.md`).
  3. `/pull` (or auto-pull when enabled) reads new turns from the linked Desktop conversation in
     `~/.gemini/antigravity/brain/<conv_id>/...` and injects a structured relay context back into
     the Feishu ACP session.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import config
from logger import log

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def resolve_desktop_ls_credentials() -> Tuple[str, str]:
    """Return (ls_address, csrf_token) for Antigravity Desktop ConversationService if available."""
    addr = (
        os.environ.get("FEISHU_DESKTOP_LS_ADDRESS", "").strip()
        or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    )
    csrf = (
        os.environ.get("FEISHU_DESKTOP_CSRF_TOKEN", "").strip()
        or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    )
    return addr, csrf


def find_agentapi_bin() -> Optional[str]:
    """Locate `agentapi` CLI injected into Antigravity Desktop Sidecars."""
    explicit = os.environ.get("ANTIGRAVITY_AGENTAPI_BIN", "").strip()
    if explicit and os.path.exists(explicit):
        return explicit
    return shutil.which("agentapi")


def _load_json_safe(path: str) -> Optional[Any]:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return json.load(f)
    except Exception:
        return None


def resolve_desktop_project_id(project_dir: str = "") -> str:
    """Best-effort resolution from physical workspace path to Antigravity Desktop `projectId`."""
    target_real = os.path.realpath(os.path.abspath(project_dir)) if project_dir and os.path.isdir(project_dir) else ""
    config_dir = config.get_antigravity_config_dir()
    desktop_home = config.get_antigravity_desktop_home()

    # 1. Inspect `~/.gemini/config/config.json` sidecar projectId entries
    cfg_data = _load_json_safe(os.path.join(config_dir, "config.json"))
    fallback_pid = ""
    if isinstance(cfg_data, dict):
        sidecars = cfg_data.get("sidecars")
        if isinstance(sidecars, dict):
            for sid_key in ("feishu-bridge/feishu-bot-desktop", "feishu-bridge/feishu-bot", "feishu-bot-desktop", "feishu-bot"):
                entry = sidecars.get(sid_key)
                if isinstance(entry, dict) and entry.get("projectId"):
                    fallback_pid = str(entry["projectId"]).strip()
                    break
            if not fallback_pid:
                for entry in sidecars.values():
                    if isinstance(entry, dict) and entry.get("projectId"):
                        fallback_pid = str(entry["projectId"]).strip()
                        break

    # 2. Inspect local desktop project registry files if present
    if target_real:
        for fname in ("projects.json", "workspaces.json"):
            pdata = _load_json_safe(os.path.join(desktop_home, fname))
            if isinstance(pdata, dict):
                items = pdata.get("projects") if isinstance(pdata.get("projects"), list) else list(pdata.values())
            elif isinstance(pdata, list):
                items = pdata
            else:
                items = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                p_uri = str(item.get("path") or item.get("workspacePath") or item.get("uri") or "").strip()
                if p_uri.startswith("file://"):
                    p_uri = p_uri[7:]
                if p_uri and os.path.isdir(p_uri) and os.path.realpath(p_uri) == target_real:
                    pid = str(item.get("id") or item.get("projectId") or "").strip()
                    if pid:
                        return pid

    # 3. Environment variable fallback
    env_pid = (
        os.environ.get("FEISHU_DESKTOP_PROJECT_ID", "").strip()
        or os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    )
    return env_pid or fallback_pid


def _read_recent_transcript_turns(transcript_path: str, *, since_ts: float = 0.0, max_turns: int = 6) -> List[Dict[str, Any]]:
    """Extract compact (role, text, ts) turns from a transcript.jsonl file."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return []
    try:
        fsize = os.path.getsize(transcript_path)
        with open(transcript_path, "rb") as bf:
            if fsize > 262144:
                bf.seek(fsize - 262144)
            raw_lines = bf.read().decode("utf-8", errors="ignore").splitlines()
    except Exception:
        return []

    turns: List[Dict[str, Any]] = []
    for raw in raw_lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        ev_type = str(obj.get("type") or "").upper()
        if ev_type not in ("USER_INPUT", "PLANNER_RESPONSE", "FINAL_RESPONSE"):
            continue
        content = str(obj.get("content") or obj.get("text") or "").strip()
        if not content:
            continue
        ts_val = 0.0
        raw_ts = obj.get("timestamp") or obj.get("ts") or obj.get("created_at")
        if isinstance(raw_ts, (int, float)):
            ts_val = float(raw_ts)
        elif isinstance(raw_ts, str) and raw_ts:
            try:
                from datetime import datetime
                ts_val = datetime.fromisoformat(raw_ts.replace("Z", "+00:00")).timestamp()
            except Exception:
                ts_val = 0.0
        if since_ts > 0 and ts_val > 0 and ts_val <= since_ts:
            continue
        role = "user" if ev_type == "USER_INPUT" else "assistant"
        clean = re.sub(r"\s+", " ", content).strip()
        turns.append({"role": role, "text": clean[:600], "ts": ts_val})

    return turns[-max_turns:]


def get_desktop_transcript_path(conv_id: str) -> str:
    return os.path.join(
        config.get_antigravity_desktop_home(),
        "brain",
        conv_id,
        ".system_generated",
        "logs",
        "transcript.jsonl",
    )


def _call_conversation_service(method: str, payload: Dict[str, Any], *, timeout: float = 8.0) -> Optional[Dict[str, Any]]:
    addr, csrf = resolve_desktop_ls_credentials()
    if not addr or not csrf:
        return None
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        parsed = json.loads(raw) if raw else {}
        return parsed if isinstance(parsed, dict) else {}
    except Exception as exc:
        log.warning(f"[DesktopBridge] ConversationService/{method} failed: {exc}")
        return None


def build_feishu_handoff_prompt(
    chat_id: str,
    session_data: Dict[str, Any],
    extra_instruction: str = "",
) -> str:
    """Build a concise, self-contained handoff prompt for Antigravity Desktop."""
    proj = str(session_data.get("project") or "默认").strip()
    valid_proj = proj if (proj not in ("默认", "Default", "") and os.path.isdir(proj)) else config.BASE_DIR
    cli_conv_id = str(session_data.get("conversation") or "").strip()
    model_name = str(session_data.get("model") or config.DEFAULT_MODEL)

    lines = [
        "[Feishu -> Antigravity Desktop 接力上下文]",
        f"- 来源飞书会话: `{chat_id}`",
        f"- 目标工作区目录: `{valid_proj}`",
        f"- 飞书侧模型: `{model_name}`",
    ]
    if cli_conv_id:
        lines.append(f"- 飞书侧 ACP 会话 ID: `{cli_conv_id}`")

    last_q = str(session_data.get("last_user_query") or "").strip()
    last_a = str(session_data.get("last_ai_summary") or "").strip()
    if last_q:
        lines.append(f"- 最近用户指令: {last_q[:300]}")
    if last_a:
        lines.append(f"- 最近 AI 结论: {last_a[:600]}")

    if cli_conv_id:
        cli_turns = _read_recent_transcript_turns(config.get_transcript_path(cli_conv_id), max_turns=4)
        if cli_turns:
            lines.append("- 最近交互轨迹:")
            for t in cli_turns:
                tag = "用户" if t["role"] == "user" else "助手"
                lines.append(f"  - [{tag}] {t['text'][:240]}")

    py_bin = sys.executable or "python3"
    send_script = os.path.join(config.BASE_DIR, "send_to_feishu.py")
    lines.extend([
        "",
        "【桌面端回传飞书指令】",
        f"- 完成后若需主动回传摘要给飞书，运行: `{py_bin} {send_script} --text \"<汇报内容>\" --title \"桌面端同步\" {chat_id}`",
        f"- 发送文件运行: `{py_bin} {send_script} \"<文件绝对路径>\" {chat_id}`",
    ])
    if extra_instruction.strip():
        lines.extend(["", f"【本次用户追加任务】\n{extra_instruction.strip()}"])
    else:
        lines.extend(["", "请确认以上上下文并在目标工作区中等待或继续推进当前任务。"])
    return "\n".join(lines)


def _write_handoff_markdown(project_dir: str, prompt_text: str) -> str:
    base_dir = project_dir if (project_dir and os.path.isdir(project_dir)) else config.BASE_DIR
    agents_dir = os.path.join(base_dir, ".agents")
    try:
        os.makedirs(agents_dir, exist_ok=True)
        out_path = os.path.join(agents_dir, "feishu_handoff.md")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(prompt_text + "\n")
        return out_path
    except Exception as exc:
        log.debug(f"[DesktopBridge] write handoff file failed: {exc}")
        return ""


def _snapshot_desktop_brain_mtimes() -> Dict[str, float]:
    brain_dir = os.path.join(config.get_antigravity_desktop_home(), "brain")
    if not os.path.isdir(brain_dir):
        return {}
    out: Dict[str, float] = {}
    try:
        for entry in os.listdir(brain_dir):
            tp = get_desktop_transcript_path(entry)
            if os.path.isfile(tp):
                out[entry] = os.path.getmtime(tp)
            else:
                p = os.path.join(brain_dir, entry)
                if os.path.isdir(p):
                    out[entry] = os.path.getmtime(p)
    except Exception:
        pass
    return out


def handoff_to_desktop(
    chat_id: str,
    session_data: Dict[str, Any],
    extra_instruction: str = "",
) -> Dict[str, Any]:
    """Hand off the current Feishu session to Antigravity Desktop App."""
    proj = str(session_data.get("project") or "默认").strip()
    valid_proj = proj if (proj not in ("默认", "Default", "") and os.path.isdir(proj)) else config.BASE_DIR
    prompt_text = build_feishu_handoff_prompt(chat_id, session_data, extra_instruction=extra_instruction)
    handoff_file = _write_handoff_markdown(valid_proj, prompt_text)
    project_id = resolve_desktop_project_id(valid_proj)
    title = f"Feishu: {os.path.basename(valid_proj) or 'Workspace'}"

    desktop_conv_id = ""
    transport = "local_file"

    # 1. Prefer Connect HTTP+JSON ConversationService when running in Antigravity LS env
    cs_payload: Dict[str, Any] = {
        "title": title,
        "tags": ["feishu-handoff"],
        "prompt": [{"text": prompt_text}],
    }
    if project_id:
        cs_payload["projectId"] = project_id
    cs_res = _call_conversation_service("CreateConversation", cs_payload)
    if isinstance(cs_res, dict):
        conv_obj = cs_res.get("conversation") if isinstance(cs_res.get("conversation"), dict) else cs_res
        cand_id = str(conv_obj.get("id") or conv_obj.get("conversationId") or "").strip()
        if cand_id:
            desktop_conv_id = cand_id
            transport = "conversation_service"

    # 2. Fallback to `agentapi new-conversation` CLI inside Sidecar
    if not desktop_conv_id:
        agentapi_bin = find_agentapi_bin()
        if agentapi_bin:
            before_snaps = _snapshot_desktop_brain_mtimes()
            try:
                proc = subprocess.run(
                    [agentapi_bin, "new-conversation", "--", prompt_text],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    cwd=valid_proj,
                )
                combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
                m_uuid = _UUID_RE.search(combined)
                if m_uuid:
                    desktop_conv_id = m_uuid.group(0)
                elif proc.returncode == 0:
                    after_snaps = _snapshot_desktop_brain_mtimes()
                    for cid, mt in sorted(after_snaps.items(), key=lambda x: x[1], reverse=True):
                        if cid not in before_snaps or mt > before_snaps[cid]:
                            desktop_conv_id = cid
                            break
                if proc.returncode == 0:
                    transport = "agentapi"
            except Exception as exc:
                log.warning(f"[DesktopBridge] agentapi new-conversation failed: {exc}")

    now_ts = time.time()
    link = session_data.get("desktop_handoff")
    if not isinstance(link, dict):
        link = {}
    link.update({
        "desktop_conv_id": desktop_conv_id or link.get("desktop_conv_id", ""),
        "project_id": project_id,
        "project_dir": valid_proj,
        "handed_off_at": now_ts,
        "last_pulled_ts": now_ts,
        "transport": transport,
        "handoff_file": handoff_file,
    })
    session_data["desktop_handoff"] = link

    return {
        "ok": True,
        "transport": transport,
        "desktop_conv_id": link["desktop_conv_id"],
        "project_id": project_id,
        "project_dir": valid_proj,
        "handoff_file": handoff_file,
        "prompt": prompt_text,
    }


def _discover_latest_desktop_conversation(since_ts: float = 0.0) -> str:
    snaps = _snapshot_desktop_brain_mtimes()
    if not snaps:
        return ""
    for cid, mt in sorted(snaps.items(), key=lambda x: x[1], reverse=True):
        if since_ts <= 0 or mt > since_ts:
            return cid
    return ""


def pull_from_desktop(
    chat_id: str,
    session_data: Dict[str, Any],
    *,
    only_if_newer: bool = False,
    max_turns: int = 6,
) -> Dict[str, Any]:
    """Pull latest Desktop conversation progress back into Feishu's `_relay_handoff_context`."""
    link = session_data.get("desktop_handoff") if isinstance(session_data.get("desktop_handoff"), dict) else {}
    desktop_conv_id = str(link.get("desktop_conv_id") or "").strip()
    last_pulled_ts = float(link.get("last_pulled_ts") or 0.0)

    if not desktop_conv_id:
        desktop_conv_id = _discover_latest_desktop_conversation(since_ts=last_pulled_ts if only_if_newer else 0.0)
    if not desktop_conv_id:
        return {"ok": False, "has_updates": False, "reason": "未找到关联的 Antigravity 桌面端会话"}

    tp = get_desktop_transcript_path(desktop_conv_id)
    tp_mtime = os.path.getmtime(tp) if os.path.isfile(tp) else 0.0

    cs_info = _call_conversation_service("GetConversation", {"conversationId": desktop_conv_id})
    cs_state = cs_info.get("state") if isinstance(cs_info, dict) and isinstance(cs_info.get("state"), dict) else {}
    cs_summary = str(cs_state.get("summary") or "").strip()
    cs_run_state = str(cs_state.get("runState") or "").strip()

    if only_if_newer and tp_mtime <= last_pulled_ts and not cs_summary:
        return {"ok": True, "has_updates": False, "desktop_conv_id": desktop_conv_id}

    turns = _read_recent_transcript_turns(tp, since_ts=last_pulled_ts if only_if_newer else 0.0, max_turns=max_turns)
    if only_if_newer and not turns:
        return {"ok": True, "has_updates": False, "desktop_conv_id": desktop_conv_id}

    if not turns and not cs_summary:
        return {
            "ok": False,
            "has_updates": False,
            "desktop_conv_id": desktop_conv_id,
            "reason": "桌面端会话暂无新增对话记录",
        }

    block_lines = [
        "[Antigravity Desktop -> Feishu 接力同步]",
        f"- 桌面端会话 ID: `{desktop_conv_id}`",
    ]
    if cs_run_state:
        block_lines.append(f"- 桌面端运行状态: `{cs_run_state}`")
    if cs_summary:
        block_lines.append(f"- 桌面端摘要: {cs_summary[:400]}")
    if turns:
        block_lines.append("- 桌面端最新对话轨迹:")
        for t in turns:
            tag = "用户" if t["role"] == "user" else "桌面端AI"
            block_lines.append(f"  - [{tag}] {t['text'][:360]}")

    handoff_context = "\n".join(block_lines)
    session_data["_relay_handoff_context"] = handoff_context

    max_turn_ts = max((float(t.get("ts") or 0.0) for t in turns), default=0.0)
    now_ts = max(time.time(), tp_mtime, max_turn_ts)
    if not isinstance(session_data.get("desktop_handoff"), dict):
        session_data["desktop_handoff"] = {}
    session_data["desktop_handoff"]["desktop_conv_id"] = desktop_conv_id
    session_data["desktop_handoff"]["last_pulled_ts"] = now_ts

    preview = ""
    for t in reversed(turns):
        if t["role"] == "assistant":
            preview = t["text"][:300]
            break
    if not preview:
        preview = cs_summary[:300] or (turns[-1]["text"][:300] if turns else "")

    return {
        "ok": True,
        "has_updates": True,
        "desktop_conv_id": desktop_conv_id,
        "run_state": cs_run_state,
        "turns_count": len(turns),
        "summary_preview": preview,
        "handoff_context": handoff_context,
    }
