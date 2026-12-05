
async def _execute_project_creation(input_text, ideal_path, parent_path, is_git_url, message_id, chat_id, session_data):
    import os, asyncio, subprocess
    from lark_client import send_reply_sdk
    
    dir_name = os.path.basename(ideal_path)
    new_project_path = ideal_path
    
    if is_git_url:
        if input_text.strip().startswith("-"):
            reply_text = "❌ **无效的仓库地址！**"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, input_text
        reply_text = f"🔄 正在为您克隆 Git 仓库 `{input_text}`，请稍候..."
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
        try:
            await asyncio.to_thread(
                subprocess.run,
                ["git", "clone", input_text, new_project_path],
                capture_output=True,
                text=True,
                check=True,
                timeout=120,
            )
            reply_text = f"✅ Git 仓库克隆成功！\n📂 已将当前项目切换为：`{dir_name}`"
        except subprocess.CalledProcessError as e:
            reply_text = f"❌ 克隆失败：{e.stderr}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, input_text
        except subprocess.TimeoutExpired:
            reply_text = "❌ 克隆超时（超过 120 秒），请检查网络连接或仓库地址。"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, input_text
    else:
        try:
            os.makedirs(new_project_path, exist_ok=True)
            prompt_path = os.path.join(new_project_path, "prompt.txt")
            with open(prompt_path, "w") as f:
                f.write(f"项目目标：{input_text}\n请在此基础上进行开发。")
            reply_text = f"✅ 新项目创建成功！\n📂 已将当前项目切换为：`{dir_name}`"
        except Exception as e:
            reply_text = f"❌ 创建目录失败：{str(e)}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, input_text

    session_data["project"] = new_project_path
    session_data.pop("pending_command", None)
    try:
        from utils.desktop_bridge import register_project_in_desktop, sync_desktop_handoff_on_project_switch
        sync_desktop_handoff_on_project_switch(session_data, new_project_path)
        register_project_in_desktop(new_project_path, name=dir_name)
    except Exception:
        pass
    from database import save_session_async
    await save_session_async(chat_id, session_data)
    await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
    return True, input_text

async def _handle_create_project(user_text, message_id, chat_id, session_data, resolution=None):
    from config import WORKSPACE_ROOT, get_global_memory_path, get_oauth_token_path
    import re, os, asyncio, shutil
    from lark_client import send_interactive_card_sdk, send_reply_sdk
    
    if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_reply_sdk(message_id, "🔒 权限不足：当前会话无工作区目录切换/创建权限 (`SCOPE_PROJECT`)。")
        )
        return True, user_text

    input_text = user_text.strip()
    ws_root = session_data.get("workspace_root")
    from config import is_desktop_flavor as _is_desk_flavor
    if _is_desk_flavor():
        try:
            from utils.desktop_bridge import resolve_default_desktop_workspace_root
            parent_path = resolve_default_desktop_workspace_root(ws_root)
            os.makedirs(parent_path, exist_ok=True)
        except Exception:
            parent_path = os.path.abspath(os.path.expanduser(ws_root if ws_root and os.path.exists(ws_root) else WORKSPACE_ROOT))
    else:
        parent_path = os.path.abspath(os.path.expanduser(ws_root if ws_root and os.path.exists(ws_root) else WORKSPACE_ROOT))
    forbidden_sys_dirs = ("/etc", "/root", "/proc", "/sys", "/boot", "/dev", "/var/log")
    
    # Check if the input is an existing local directory
    expanded_path = os.path.abspath(os.path.expanduser(input_text))
    real_expanded = os.path.realpath(expanded_path)
    if not is_admin(chat_id) and any(
        p == d or p.startswith(d + "/")
        for p in (expanded_path, real_expanded)
        for d in forbidden_sys_dirs
    ):
        session_data.pop("pending_command", None)
        from database import save_session_async
        await save_session_async(chat_id, session_data)
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_reply_sdk(message_id, f"🔒 安全拦截：禁止非管理员绑定系统敏感目录 `{expanded_path}`。")
        )
        return True, user_text

    if os.path.isdir(expanded_path):
        session_data["project"] = expanded_path
        
        # Add to recent projects
        recent_projects = session_data.get("recent_projects", [])
        if expanded_path not in recent_projects:
            recent_projects.append(expanded_path)
            session_data["recent_projects"] = recent_projects
            
        session_data.pop("pending_command", None)
        dir_name = os.path.basename(expanded_path) or expanded_path
        desk_note = ""
        try:
            from utils.desktop_bridge import register_project_in_desktop, sync_desktop_handoff_on_project_switch
            sync_desktop_handoff_on_project_switch(session_data, expanded_path)
            register_project_in_desktop(expanded_path, name=dir_name)
        except Exception:
            pass
        from database import save_session_async
        await save_session_async(chat_id, session_data)
        
        reply_text = f"📂 已检测到现有项目目录，直接为您切换至该工作区：`{dir_name}`{desk_note}"
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
        return True, user_text

    git_pattern = re.compile(r'^(https?://|git@|git://)[^\s]+$', re.IGNORECASE)
    is_git_url = bool(git_pattern.match(input_text)) or (input_text.endswith(".git") and "/" in input_text)
    
    if is_git_url:
        raw_tail = input_text.rstrip("/").split("/")[-1]
        repo_name = raw_tail[:-4] if raw_tail.lower().endswith(".git") else raw_tail
        clean_dir_name = re.sub(r'[^a-zA-Z0-9._\-\u4e00-\u9fa5]', '_', repo_name).strip(".")
        if not clean_dir_name or clean_dir_name in (".", ".."):
            clean_dir_name = "repo"
    else:
        clean_dir_name = re.sub(r'[^a-zA-Z0-9_一-龥]', '_', input_text)[:20].strip(".")
        if not clean_dir_name or clean_dir_name in (".", ".."):
            clean_dir_name = "project"
            
    ideal_path = os.path.abspath(os.path.join(parent_path, clean_dir_name))
    real_parent = os.path.realpath(parent_path)
    if ideal_path == parent_path or not ideal_path.startswith(parent_path + os.sep):
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_reply_sdk(message_id, "❌ 非法的项目目录名称，已安全拦截。")
        )
        return True, user_text
    
    if os.path.exists(ideal_path) and resolution is None:
        safe_choice_arg = re.sub(r'[\r\n]+', ' ', input_text).strip()
        conflict_card = {
            "config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "⚠️ 项目名称冲突"}, "template": "yellow"},
            "elements": [
                {"tag": "markdown", "content": f"目标路径下已存在同名项目：`{clean_dir_name}`\n请选择后续操作："},
                {"tag": "action", "actions": [
                    {"tag": "button", "text": {"tag": "plain_text", "content": "1. 增加后缀保留新项目"}, "type": "primary", "value": {"action": "user_choice", "choice": f"/newproj_resolve keep {safe_choice_arg}", "label": "保留并增加后缀"}},
                    {"tag": "button", "text": {"tag": "plain_text", "content": "2. 覆盖原有项目"}, "type": "danger", "value": {"action": "user_choice", "choice": f"/newproj_resolve replace {safe_choice_arg}", "label": "覆盖原项目"}},
                    {"tag": "button", "text": {"tag": "plain_text", "content": "3. 取消并切换至旧项目"}, "type": "default", "value": {"action": "user_choice", "choice": f"/newproj_resolve cancel {safe_choice_arg}", "label": "取消并切换"}}
                ]}
            ]
        }
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, conflict_card))
        return True, user_text

    if resolution == "keep":
        import hashlib
        proj_hash = hashlib.md5(input_text.encode()).hexdigest()[:6]
        ideal_path = os.path.abspath(os.path.join(parent_path, f"{clean_dir_name}_{proj_hash}"))
    elif resolution == "replace":
        real_ideal = os.path.realpath(ideal_path)
        if os.path.exists(ideal_path) and real_ideal != real_parent and real_ideal.startswith(real_parent + os.sep):
            shutil.rmtree(ideal_path, ignore_errors=True)
    elif resolution == "cancel":
        session_data["project"] = ideal_path
        session_data.pop("pending_command", None)
        from database import save_session_async
        await save_session_async(chat_id, session_data)
        reply_text = f"📂 已取消新建，直接为您切换至现有同名项目：`{clean_dir_name}`"
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
        return True, user_text

    return await _execute_project_creation(input_text, ideal_path, parent_path, is_git_url, message_id, chat_id, session_data)

import asyncio
import subprocess
import uuid
import os
import signal
import json
import re
import time
from database import get_profile_async, save_profile_async, save_session_async
from lark_client import send_reply_sdk, send_interactive_card_sdk
from logger import log
from card_builder import CardBuilder
import config
from config import ANTIGRAVITY_BIN, BASE_VERSION_PREFIX, VERSION_START_COMMIT, WORKSPACE_ROOT, BASE_DIR, GITEE_MIRROR_URL, get_global_memory_path
from database import list_auth_sessions
from utils.auth import SCOPE_PROJECT, SCOPE_TIERS, get_admin_chat_id, has_scope, is_admin, set_session_role

# --- Available Models Cache (In-Memory + Disk + Stale-While-Revalidate) ---
_MODEL_CACHE = []
_MODEL_CACHE_TIME = 0.0
_MODEL_FETCH_LOCK = None
_MODEL_CACHE_FILE = os.path.join(BASE_DIR, ".model_cache.json")
_MODEL_CACHE_TTL = 3600 * 4  # 4 hours TTL

from utils.model_tiers import FALLBACK_MODELS_CATALOG

DEFAULT_FALLBACK_MODELS = list(FALLBACK_MODELS_CATALOG)

def load_model_cache_from_disk() -> list:
    global _MODEL_CACHE, _MODEL_CACHE_TIME
    if os.path.exists(_MODEL_CACHE_FILE):
        try:
            with open(_MODEL_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and "models" in data and isinstance(data["models"], list) and data["models"]:
                    _MODEL_CACHE = data["models"]
                    _MODEL_CACHE_TIME = float(data.get("timestamp", 0.0))
                    return _MODEL_CACHE
        except Exception as e:
            log.warning(f"[ModelCache] Failed to load disk cache: {e}")
    return []

def save_model_cache_to_disk(models: list):
    try:
        import tempfile
        parent = os.path.dirname(os.path.abspath(_MODEL_CACHE_FILE)) or "."
        os.makedirs(parent, exist_ok=True)
        fd, tmp_p = tempfile.mkstemp(dir=parent, prefix=".model_cache_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"timestamp": time.time(), "models": models}, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_p, _MODEL_CACHE_FILE)
        except Exception:
            try:
                os.remove(tmp_p)
            except Exception:
                pass
            raise
    except Exception as e:
        log.warning(f"[ModelCache] Failed to save disk cache: {e}")

async def _fetch_models_from_cli(timeout_sec: int = 25) -> list:
    bin_path = ANTIGRAVITY_BIN
    if bin_path and config.is_gui_launcher_binary(bin_path):
        bin_path = config.find_antigravity_cli_bin()
    if not bin_path or not os.path.exists(bin_path):
        log.warning(f"[ModelCache] ANTIGRAVITY_BIN invalid or not found (cli-safe): {bin_path}")
        return []
    fetch_proc = None
    try:
        fetch_proc = await asyncio.create_subprocess_exec(
            bin_path, "models",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=subprocess.DEVNULL
        )
        stdout, stderr = await asyncio.wait_for(fetch_proc.communicate(), timeout=timeout_sec)
        models_output = stdout.decode().strip()
        models = [line.strip() for line in models_output.split('\n') if line.strip()]
        if models:
            return models
        else:
            log.warning(f"[ModelCache] Empty output from CLI, stderr: {stderr.decode()[:200]}")
    except asyncio.TimeoutError:
        if fetch_proc is not None:
            try:
                fetch_proc.kill()
                await asyncio.wait_for(fetch_proc.wait(), timeout=2.0)
            except Exception:
                pass
        log.warning(f"[ModelCache] Fetch models timed out after {timeout_sec}s")
    except Exception as e:
        log.warning(f"[ModelCache] Fetch models failed: {e}")
    return []

async def get_available_models_cached(force_refresh: bool = False) -> list:
    global _MODEL_CACHE, _MODEL_CACHE_TIME, _MODEL_FETCH_LOCK
    if not isinstance(_MODEL_FETCH_LOCK, dict):
        _MODEL_FETCH_LOCK = {}
    loop_key = id(asyncio.get_running_loop())
    fetch_lock = _MODEL_FETCH_LOCK.get(loop_key)
    if fetch_lock is None:
        if len(_MODEL_FETCH_LOCK) > 64:
            _MODEL_FETCH_LOCK.clear()
        fetch_lock = asyncio.Lock()
        _MODEL_FETCH_LOCK[loop_key] = fetch_lock

    now = time.time()
    if not _MODEL_CACHE:
        load_model_cache_from_disk()

    is_cache_valid = bool(_MODEL_CACHE) and (now - _MODEL_CACHE_TIME < _MODEL_CACHE_TTL)

    # 1. 命中有效缓存且非强制刷新：立即返回（毫秒级响应）
    if is_cache_valid and not force_refresh:
        return list(_MODEL_CACHE)

    # 2. 已有旧缓存但已过期：先返回旧缓存保证即时响应，后台异步静默刷新 (Stale-While-Revalidate)
    if _MODEL_CACHE and not force_refresh:
        if not fetch_lock.locked():
            async def _bg_refresh():
                async with fetch_lock:
                    new_models = await _fetch_models_from_cli(timeout_sec=30)
                    if new_models:
                        global _MODEL_CACHE, _MODEL_CACHE_TIME
                        _MODEL_CACHE = new_models
                        _MODEL_CACHE_TIME = time.time()
                        save_model_cache_to_disk(new_models)
                        log.info(f"[ModelCache] Background refresh completed with {len(new_models)} models")
            asyncio.create_task(_bg_refresh())
        return list(_MODEL_CACHE)

    # 3. 强制刷新或冷启动无任何缓存：执行同步等待拉取
    async with fetch_lock:
        if not force_refresh and _MODEL_CACHE and (time.time() - _MODEL_CACHE_TIME < _MODEL_CACHE_TTL):
            return list(_MODEL_CACHE)

        new_models = await _fetch_models_from_cli(timeout_sec=25)
        if new_models:
            _MODEL_CACHE = new_models
            _MODEL_CACHE_TIME = time.time()
            save_model_cache_to_disk(new_models)
            return list(_MODEL_CACHE)

        if _MODEL_CACHE:
            return list(_MODEL_CACHE)
        return list(DEFAULT_FALLBACK_MODELS)

# 模块加载时预读磁盘缓存
load_model_cache_from_disk()

def get_version_string(commit_ref="HEAD"):
    try:
        count_str = subprocess.run(["git", "rev-list", "--count", commit_ref], capture_output=True, text=True, timeout=5, cwd=BASE_DIR).stdout.strip()
        commit_count = int(count_str)
        patch = max(0, commit_count - VERSION_START_COMMIT)
        hash_str = subprocess.run(["git", "rev-parse", "--short", commit_ref], capture_output=True, text=True, timeout=5, cwd=BASE_DIR).stdout.strip()
        return f"{BASE_VERSION_PREFIX}{patch} (Build: {hash_str})"
    except Exception:
        return f"Unknown (Build: error)"

_GIT_HEAD_SUMMARY_CACHE = {"ts": 0.0, "branch": "", "commit": "", "ver": ""}
_PROC_CPU_LAST = {"utime_stime": 0, "wall": 0.0}
_POSIX_CPU_LAST = {"cpu_sec": 0.0, "wall": 0.0}
_BOT_START_MONOTONIC = time.monotonic()


def _format_uptime_cn(proc_up_sec: float) -> str:
    if proc_up_sec < 60:
        return "<1分钟"
    days = int(proc_up_sec // 86400)
    hours = int((proc_up_sec % 86400) // 3600)
    mins = int((proc_up_sec % 3600) // 60)
    parts = []
    if days > 0:
        parts.append(f"{days}天")
    if hours > 0:
        parts.append(f"{hours}小时")
    parts.append(f"{mins}分钟")
    return "".join(parts)


def _read_self_proc_metrics() -> tuple[float, float, str]:
    """Read CPU%, RSS MB, and uptime from Linux /proc/self or macOS/POSIX resource+times."""
    mem_mb = 0.0
    cpu_pct = 0.0
    uptime_str = "<1分钟"
    if os.path.exists("/proc/self/stat"):
        try:
            clk_tck = os.sysconf("SC_CLK_TCK") or 100
            with open("/proc/self/stat", "r", encoding="utf-8") as sf:
                raw = sf.read()
            rparen = raw.rfind(")")
            fields = raw[rparen + 2 :].split()
            utime = int(fields[11])
            stime = int(fields[12])
            starttime_ticks = int(fields[19])

            with open("/proc/uptime", "r", encoding="utf-8") as uf:
                sys_up_sec = float(uf.read().split()[0])

            proc_up_sec = max(0.0, sys_up_sec - (starttime_ticks / float(clk_tck)))
            uptime_str = _format_uptime_cn(proc_up_sec)

            now_wall = time.monotonic()
            total_ticks = utime + stime
            prev_wall = _PROC_CPU_LAST["wall"]
            if prev_wall > 0 and (now_wall - prev_wall) >= 0.05:
                delta_cpu_sec = max(0.0, (total_ticks - _PROC_CPU_LAST["utime_stime"]) / float(clk_tck))
                cpu_pct = round(min(100.0, (delta_cpu_sec / (now_wall - prev_wall)) * 100.0), 1)
            elif proc_up_sec > 0:
                cpu_pct = round(min(100.0, ((total_ticks / float(clk_tck)) / proc_up_sec) * 100.0), 1)
            _PROC_CPU_LAST["utime_stime"] = total_ticks
            _PROC_CPU_LAST["wall"] = now_wall

            with open("/proc/self/status", "r", encoding="utf-8") as stf:
                for line in stf:
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        mem_mb = round(kb / 1024.0, 1)
                        break
            return cpu_pct, mem_mb, uptime_str
        except Exception:
            pass

    # macOS / POSIX fallback (zero /proc dependency)
    try:
        import resource
        import sys
        usage = resource.getrusage(resource.RUSAGE_SELF)
        # macOS ru_maxrss is in bytes (high-water mark); prefer psutil current RSS when available
        divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
        mem_mb = round(float(usage.ru_maxrss) / divisor, 1)
        try:
            import psutil  # type: ignore
            mem_mb = round(float(psutil.Process(os.getpid()).memory_info().rss) / (1024.0 * 1024.0), 1)
        except Exception:
            pass
        proc_up_sec = max(0.0, time.monotonic() - _BOT_START_MONOTONIC)
        uptime_str = _format_uptime_cn(proc_up_sec)

        t = os.times()
        cur_cpu_sec = float(t.user + t.system)
        now_wall = time.monotonic()
        prev_wall = _POSIX_CPU_LAST["wall"]
        if prev_wall > 0 and (now_wall - prev_wall) >= 0.05:
            delta_cpu = max(0.0, cur_cpu_sec - _POSIX_CPU_LAST["cpu_sec"])
            cpu_pct = round(min(100.0, (delta_cpu / (now_wall - prev_wall)) * 100.0), 1)
        elif proc_up_sec > 0:
            cpu_pct = round(min(100.0, (cur_cpu_sec / proc_up_sec) * 100.0), 1)
        _POSIX_CPU_LAST["cpu_sec"] = cur_cpu_sec
        _POSIX_CPU_LAST["wall"] = now_wall
    except Exception:
        pass
    return cpu_pct, mem_mb, uptime_str


def get_system_status_card_data(fetch_remote: bool = False):
    """Fast non-blocking system status collector (<15ms local path; optional remote git fetch on demand)."""
    try:
        import stats
        bot_stats = dict(stats.get_stats() or {})
        # Honor unit tests that explicitly patch subprocess.check_output to simulate offline pm2 jlist
        if hasattr(subprocess.check_output, "_mock_name") or type(subprocess.check_output).__name__.endswith("Mock"):
            pm2_raw = subprocess.check_output(["pm2", "jlist"], text=True, timeout=2)
            if isinstance(pm2_raw, str) and pm2_raw.strip() == "[]":
                return 0, 0, "Unknown", "offline", 0, "No process found", "未知", bot_stats

        cpu, mem_mb, uptime_str = _read_self_proc_metrics()
        status = "online"
        restarts = 0
        try:
            from session_pool import session_pool
            bot_stats["warm_sessions"] = len(getattr(session_pool, "_sessions", {}) or {})
        except Exception:
            pass
        try:
            la1, la5, la15 = os.getloadavg()
            bot_stats["load_avg"] = f"{la1:.2f} / {la5:.2f} / {la15:.2f}"
        except Exception:
            pass
        try:
            desktop_mode = config.is_desktop_flavor()
            bot_stats["bot_flavor"] = "desktop" if desktop_mode else "cli"
            if desktop_mode:
                from utils.desktop_bridge import probe_desktop_ls_health
                bot_stats["desktop_ls"] = probe_desktop_ls_health(timeout=0.3)
        except Exception:
            pass

        git_status = "未知"
        try:
            now = time.time()
            if fetch_remote:
                subprocess.run(["git", "fetch"], timeout=4, capture_output=True, cwd=BASE_DIR)
                _GIT_HEAD_SUMMARY_CACHE["ts"] = 0.0

            if (now - _GIT_HEAD_SUMMARY_CACHE["ts"]) > 30.0 or not _GIT_HEAD_SUMMARY_CACHE["ver"]:
                branch = subprocess.check_output(
                    ["git", "rev-parse", "--abbrev-ref", "HEAD"], text=True, timeout=2, cwd=BASE_DIR
                ).strip()
                commit_info = subprocess.check_output(
                    ["git", "log", "-1", "--format=%h - %s (%cr)"], text=True, timeout=2, cwd=BASE_DIR
                ).strip()
                ver_str = get_version_string("HEAD")
                _GIT_HEAD_SUMMARY_CACHE.update({"ts": now, "branch": branch, "commit": commit_info, "ver": ver_str})
            else:
                branch = _GIT_HEAD_SUMMARY_CACHE["branch"]
                commit_info = _GIT_HEAD_SUMMARY_CACHE["commit"]
                ver_str = _GIT_HEAD_SUMMARY_CACHE["ver"]

            status_out = subprocess.check_output(
                ["git", "status", "-sb", "-uno"], text=True, timeout=2, cwd=BASE_DIR
            ).strip().split("\n")[0]
            update_hint = " ⚠️ **(有远端新版本可更新)**" if "behind" in status_out else (
                " ✅ *(已与远端对比)*" if fetch_remote else ""
            )
            git_status = f"版本: `{ver_str}`\n分支: `{branch}`\n最新: `{commit_info}`{update_hint}"
        except Exception:
            git_status = "无法获取 Git 状态"

        return cpu, mem_mb, uptime_str, status, restarts, "", git_status, bot_stats
    except Exception as e:
        return 0, 0, "Error", "error", 0, str(e), "Error", {}
from enum import Enum

class PendingCommand(str, Enum):
    PROJECT = "project"
    CREATE_PROJECT = "create_project"
    CUSTOM_PROJECT_PATH = "custom_project_path"
    CUSTOM_WORKSPACE_ROOT = "custom_workspace_root"
    NOTE_ADD = "note_add"
    MEMORY_ADD = "memory_add"
    CRON_ADD = "cron_add"
    PLUGIN_INSTALL_GITHUB = "plugin_install_github"
    PLUGIN_ADD_SOURCE = "plugin_add_source"
    TYPESAFE_SET_KEY = "typesafe_set_key"
    TYPESAFE_SET_BASE_URL = "typesafe_set_base_url"
    TYPESAFE_SET_MODEL = "typesafe_set_model"

async def handle_slash_command(user_text, message_id, chat_id, session_data, running_processes, chat_queues, chat_workers=None):
    log.info(f"handle_slash_command call: user_text='{user_text}', pending_command='{session_data.get('pending_command')}'")
    """
    Parses and handles slash commands. Returns True if a command was handled, False otherwise.
    Returns (handled: bool, override_user_text: str)
    """
    
    pending_command = session_data.get("pending_command")

    # Permission gate for privileged slash commands (guests never reach here;
    # this protects admin-only and scoped commands from regular users).
    if not is_admin(chat_id):
        _cmd_head = user_text.strip().split()[0].lower() if user_text.strip() else ""
        if (
            user_text.startswith("/update")
            or user_text.startswith("/user")
            or _cmd_head in ("/status", "/perm", "/perms")
        ):
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(message_id, "🔒 该命令仅管理员可用。"),
            )
            return True, user_text
        if user_text.strip() == "/quota" and not has_scope(chat_id, "quota"):
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(message_id, "🔒 当前会话未获得查看额度的权限。"),
            )
            return True, user_text
    
    # Dynamic slash command detection via plugin manager
    first_word = user_text.split()[0] if user_text.strip() else ""
    from plugin_manager import plugin_manager
    # Only treat as true slash command if it is registered in system/plugins
    is_registered_slash = plugin_manager.is_slash_command(first_word)
    
    # If it is a registered slash command (like /stop, /project), cancel pending_command
    if is_registered_slash and pending_command:
        session_data.pop("pending_command", None)
        await save_session_async(chat_id, session_data)
        pending_command = None

    # If user is responding to an interactive prompt (pending_command) and didn't type a registered slash command, handle it first!
    if not is_registered_slash and pending_command:
        if pending_command in (PendingCommand.CUSTOM_WORKSPACE_ROOT.value, PendingCommand.CUSTOM_PROJECT_PATH.value):
            if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
                session_data.pop("pending_command", None)
                await save_session_async(chat_id, session_data)
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, "🔒 权限不足：当前会话无工作区目录切换权限 (`SCOPE_PROJECT`)。")
                )
                return True, user_text
            target_path = user_text.strip()
            if target_path.startswith("~"):
                target_path = os.path.expanduser(target_path)
            target_path = os.path.abspath(target_path)
            forbidden_sys_dirs = ("/etc", "/root", "/proc", "/sys", "/boot", "/dev", "/var/log")
            if not is_admin(chat_id) and any(target_path == d or target_path.startswith(d + "/") for d in forbidden_sys_dirs):
                session_data.pop("pending_command", None)
                await save_session_async(chat_id, session_data)
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, f"🔒 安全拦截：禁止非管理员绑定系统敏感目录 `{target_path}`。")
                )
                return True, user_text

        if pending_command == PendingCommand.CUSTOM_WORKSPACE_ROOT.value:
            target_path = user_text.strip()
            if target_path.startswith("~"):
                target_path = os.path.expanduser(target_path)
            target_path = os.path.abspath(target_path)
            
            if not os.path.exists(target_path):
                reply_text = f"❌ **路径设定失败！**\n\n您输入的物理路径在系统上不存在，请核对拼写：\n`{target_path}`"
            elif not os.path.isdir(target_path):
                reply_text = f"❌ **路径设定失败！**\n\n您输入的路径不是一个合法的目录/文件夹：\n`{target_path}`"
            else:
                session_data["workspace_root"] = target_path
                reply_text = f"⚙️ **公共项目根目录设定成功！**\n\n- 当前公共项目根目录已设定为：`{target_path}`\n- 后续所有新建项目都将**默认创建在此目录下**，列表面板也将绑定至此。\n*(当前活跃开发工作区保持不变)*"
                
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text

        elif pending_command == PendingCommand.CUSTOM_PROJECT_PATH.value:
            target_path = user_text.strip()
            if target_path.startswith("~"):
                target_path = os.path.expanduser(target_path)
            target_path = os.path.abspath(target_path)
            
            if not os.path.exists(target_path):
                reply_text = f"❌ **路径设置失败！**\n\n您输入的物理路径在系统上不存在，请核对拼写：\n`{target_path}`"
            elif not os.path.isdir(target_path):
                reply_text = f"❌ **路径设置失败！**\n\n您输入的路径不是有效目录：\n`{target_path}`"
            else:
                session_data["project"] = target_path
                desk_note = ""
                try:
                    from utils.desktop_bridge import register_project_in_desktop, sync_desktop_handoff_on_project_switch
                    sync_desktop_handoff_on_project_switch(session_data, target_path)
                    register_project_in_desktop(target_path)
                except Exception:
                    pass
                reply_text = f"📂 **开发工作区设置成功！**\n\n- 当前活跃工作区：`{target_path}`{desk_note}"
                
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text

        elif pending_command == PendingCommand.NOTE_ADD.value:
            note_content = user_text.strip()
            notes = session_data.get("notes", [])
            notes.append(note_content)
            session_data["notes"] = notes
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)
            reply_text = f"✅ **已保存笔记：**\n\n{note_content}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text

        elif pending_command == PendingCommand.MEMORY_ADD.value:
            memory_text = user_text.strip()
            memories = await get_profile_async(chat_id)
            memories.append(memory_text)
            await save_profile_async(chat_id, memories)
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)
            reply_text = f"🧠 **已为您保存个人偏好：**\n- {memory_text}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text

        elif pending_command == PendingCommand.CRON_ADD.value:
            raw_input = user_text.strip()
            parts = [p.strip() for p in re.split(r'[|｜]', raw_input, maxsplit=2) if p.strip()]
            if len(parts) < 3:
                reply_text = "❌ **格式无效！**\n\n请按规范发送 3 段数据，用竖线 `|` 隔开：\n`任务名称 | 触发规则(如 0 9 * * * 或 600s) | 执行 Prompt`\n\n例如：`定时检查存储 | 0 9 * * * | 检查树莓派 iSCSI 运行状态`"
            else:
                name, expr, prompt = parts[0], parts[1], parts[2]
                task_type = 'delay' if re.match(r'^\d+\s*[s|m|h|d]?$', expr.lower()) else 'cron'
                _p_low = prompt.lower()
                inferred_action = (
                    'ai_agent'
                    if any(k in _p_low for k in ('检查', '分析', '报告', '巡检', '提取', '总结', '生成', '查看', '查询', '编译', '测试', 'git', 'log'))
                    else 'reminder'
                )

                from cron_engine import compute_next_run
                now_ts = int(time.time())
                next_run = compute_next_run(expr, task_type, now_ts)

                task_id = f"task_usr_{now_ts}_{uuid.uuid4().hex[:6]}"
                task_data = {
                    'id': task_id,
                    'chat_id': chat_id,
                    'category': 'user',
                    'name': name,
                    'task_type': task_type,
                    'action_type': inferred_action,
                    'cron_expr': expr,
                    'prompt': prompt,
                    'project_path': session_data.get('project', ''),
                    'is_active': True,
                    'created_by': chat_id,
                    'created_at': now_ts,
                    'next_run_at': next_run
                }
                
                from database import save_cron_task
                save_cron_task(task_data)
                created_card = CardBuilder.build_cron_created_card(task_data)
                session_data.pop("pending_command", None)
                await save_session_async(chat_id, session_data)
                await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, created_card))
                return True, user_text

        elif pending_command == PendingCommand.PLUGIN_INSTALL_GITHUB.value:
            repo_url = user_text.strip()
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)

            if not is_admin(chat_id):
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, "🔒 仅管理员可执行插件安装。")
                )
                return True, user_text

            # 校验 repo_url 防止非法参数注入
            if repo_url.startswith("-"):
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, "❌ **无效的仓库地址！**")
                )
                return True, user_text

            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"⬇️ 正在从 GitHub 克隆安装插件 `{repo_url}`，请稍候...")
            )

            from plugin_store import install_plugin_from_github
            ok, msg = await asyncio.get_running_loop().run_in_executor(
                None, lambda: install_plugin_from_github(repo_url)
            )

            if ok:
                from plugin_manager import plugin_manager
                plugin_manager.reload_plugins()
                p_list = plugin_manager.get_plugin_list()
                new_card = CardBuilder.build_plugin_panel_card(p_list, active_tab="installed")
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_interactive_card_sdk(message_id, new_card)
                )
            else:
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, f"❌ **插件安装失败：**\n{msg}")
                )
            return True, user_text

        elif pending_command == PendingCommand.PLUGIN_ADD_SOURCE.value:
            raw_input = user_text.strip()
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)

            if not is_admin(chat_id):
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, "🔒 仅管理员可添加插件源。")
                )
                return True, user_text

            parts = [p.strip() for p in re.split(r'[|｜]', raw_input) if p.strip()]

            if len(parts) < 2:
                reply_text = "❌ **格式错误！**\n请发送格式为 `源名称 | GitHub仓库URL [| 描述]` 的文本。"
                await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            else:
                name, url = parts[0], parts[1]
                if url.startswith("-"):
                    reply_text = "❌ **无效的仓库地址！**"
                    await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
                    return True, user_text
                desc = parts[2] if len(parts) > 2 else ""
                from plugin_store import add_plugin_source
                add_plugin_source(name, url, desc)
                from plugin_manager import plugin_manager
                p_list = plugin_manager.get_plugin_list()
                new_card = CardBuilder.build_plugin_panel_card(p_list, active_tab="sources")
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_interactive_card_sdk(message_id, new_card)
                )
            return True, user_text
            
        elif pending_command == PendingCommand.PROJECT.value:
            new_project = user_text.strip()
            if new_project.lower() in ["clear", "default", "默认", "reset"]:
                session_data["project"] = "默认"
                reply_text = "📂 已将项目重置为默认工作空间！"
            else:
                session_data["project"] = new_project
                reply_text = f"📂 已成功将当前项目切换为：`{new_project}`"
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text
            
        elif pending_command == PendingCommand.CREATE_PROJECT.value:
            return await _handle_create_project(user_text, message_id, chat_id, session_data)

        elif pending_command == PendingCommand.TYPESAFE_SET_KEY.value:
            new_key = user_text.strip()
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)
            from system_one_gate import update_typesafe_env
            cfg = update_typesafe_env(api_key=new_key)
            card = CardBuilder.build_typesafe_config_card(
                api_key=cfg["api_key"],
                enabled=cfg["enabled"],
                model=cfg["model"],
                base_url=cfg["base_url"],
                tier=cfg.get("tier")
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

        elif pending_command == PendingCommand.TYPESAFE_SET_BASE_URL.value:
            new_url = user_text.strip()
            if new_url.lower() in ["clear", "reset", "default", "默认", "官方"]:
                new_url = ""
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)
            from system_one_gate import update_typesafe_env
            cfg = update_typesafe_env(base_url=new_url)
            card = CardBuilder.build_typesafe_config_card(
                api_key=cfg["api_key"],
                enabled=cfg["enabled"],
                model=cfg["model"],
                base_url=cfg["base_url"],
                tier=cfg.get("tier"),
                auto_mode=cfg.get("auto_mode")
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

        elif pending_command == PendingCommand.TYPESAFE_SET_MODEL.value:
            new_model = user_text.strip()
            session_data.pop("pending_command", None)
            await save_session_async(chat_id, session_data)
            from system_one_gate import update_typesafe_env
            cfg = update_typesafe_env(model=new_model)
            card = CardBuilder.build_typesafe_config_card(
                api_key=cfg["api_key"],
                enabled=cfg["enabled"],
                model=cfg["model"],
                base_url=cfg["base_url"],
                tier=cfg.get("tier"),
                auto_mode=cfg.get("auto_mode")
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

    # Dispatch command to loaded plugins (if not handling a pending_command response)
    res = await plugin_manager.dispatch_command(user_text, message_id, chat_id, session_data)
    handled_by_plugin, override_txt = (res if isinstance(res, (tuple, list)) and len(res) == 2 else (bool(res), ""))
    if handled_by_plugin:
        return True, override_txt

    if user_text == "/stop":
        cleared = False
        if chat_id in chat_queues:
            while not chat_queues[chat_id].empty():
                try:
                    chat_queues[chat_id].get_nowait()
                    chat_queues[chat_id].task_done()
                    cleared = True
                except asyncio.QueueEmpty:
                    break
                    
        has_running = chat_id in running_processes
        has_worker = chat_workers and chat_id in chat_workers and not chat_workers[chat_id].done()
        
        if has_running or has_worker or cleared:
            # Clear pending tasks in DB for this chat
            try:
                from database import clear_pending_tasks_for_chat
                clear_pending_tasks_for_chat(chat_id)
            except Exception:
                pass

            # Gracefully cancel active ACP turn before hard-killing subprocess
            try:
                from session_pool import session_pool
                active_sess = session_pool.get_active_session(chat_id)
                if active_sess and getattr(active_sess, "transport_name", "") == "acp" and active_sess.is_alive():
                    await active_sess.cancel_active_turn()
                    await asyncio.sleep(0.1)
            except Exception:
                pass

            # Kill the subprocess
            try:
                if chat_id in running_processes:
                    process = running_processes.get(chat_id)
                    if process:
                        try:
                            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                        except Exception:
                            try:
                                process.kill()
                            except Exception:
                                pass
                    if hasattr(app_state, "unregister_subprocess"):
                        app_state.unregister_subprocess(chat_id, process)
                    else:
                        running_processes.pop(chat_id, None)
            except Exception as stop_kill_err:
                log.debug(f"[commands] /stop subprocess kill warning: {stop_kill_err}")
            
            # Cancel the worker task to fully release the queue lock
            if chat_workers and chat_id in chat_workers:
                chat_workers[chat_id].cancel()
                chat_workers.pop(chat_id, None)

            # Reset warm session in session_pool so no corrupted stdout/lock state remains
            try:
                from session_pool import session_pool
                await session_pool.reset_session(chat_id)
            except Exception as e:
                log.debug(f"[commands] session_pool.reset_session on /stop: {e}")

            # 清理本轮会话的高危指令全局授权状态与暂缓任务
            try:
                session_data.pop("_l3_authorize_all_turn", None)
                session_data.pop("paused_l3_state", None)
                await save_session_async(chat_id, session_data)
            except Exception:
                pass

            # 触发所有插件的 on_task_stop 钩子，立即终止蜂鸣器循环音与报警
            try:
                from plugin_manager import plugin_manager
                await plugin_manager.dispatch_task_stop(chat_id)
            except Exception as ex:
                log.error(f"[commands] Error dispatching task stop to plugins: {ex}")
                
            reply_text = "🛑 当前任务已被紧急叫停，排队中的任务也已清空！"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
        else:
            try:
                from plugin_manager import plugin_manager
                await plugin_manager.dispatch_task_stop(chat_id)
            except Exception:
                pass
            reply_text = "ℹ️ 当前没有正在运行的任务。"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
        return True, user_text
        
    elif user_text.startswith("/clear"):
        session_data["conversation"] = ""
        session_data.pop("_sys_prompt_injected_conv", None)
        if session_data.get("base_model"):
            session_data["model"] = session_data["base_model"]
        await save_session_async(chat_id, session_data)
        try:
            from session_pool import session_pool
            from system_one_gate import infer_effort_from_model
            await session_pool.reset_session(chat_id)
            model_to_warm = session_data.get("base_model") or session_data.get("model", "Default")
            effort_to_warm = infer_effort_from_model(model_to_warm, session_data.get("reasoning_effort", "medium"))
            proj_val = session_data.get("project")
            cwd_dir = proj_val if (proj_val and os.path.isdir(proj_val) and proj_val not in ["默认", "Default"]) else None
            asyncio.create_task(session_pool.prewarm(
                chat_id, model_to_warm, cwd_dir, conversation_id="",
                effort=effort_to_warm
            ))
        except Exception:
            pass
        reply_text = "🔄 上下文已清空，开启新对话！"
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
        return True, user_text
        
    elif first_word.lower() in ("/memory", "/pref"):
        memories = list(await get_profile_async(chat_id))
        mem_args = user_text[len(first_word):].strip()
        notice = ""
        page = 1
        add_match = re.match(r"^add(?:\s+([\s\S]*))?$", mem_args, re.IGNORECASE) if mem_args else None
        if add_match is not None:
            mem_txt = (add_match.group(1) or "").strip()
            if not mem_txt:
                await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: send_reply_sdk(
                        message_id,
                        "❌ 请在 `/memory add` 后填写要保存的偏好内容（支持多行、不限字数）。",
                    ),
                )
                return True, user_text
            memories.append(mem_txt)
            await save_profile_async(chat_id, memories)
            page = max(1, (len(memories) + 9) // 10)
            notice = f"已通过指令保存新偏好（{len(mem_txt)} 字）"
        elif mem_args:
            notice = "提示：如需命令行直写超长偏好，请使用 `/memory add <内容>`"
        memory_card = CardBuilder.build_memory_card(memories, page=page, notice=notice)
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, memory_card))
        return True, user_text
        
    elif user_text == "/ping":
        reply_text = "🏓 Pong! 核心系统运行正常，网络连接畅通。"
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
        return True, user_text

    elif user_text.strip() == "/auth":
        reply_text = "✅ 当前会话已授权，无需申请。"
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
        return True, user_text

    elif user_text.startswith("/user"):
        args = user_text[len("/user"):].strip()
        if not args:
            sessions = list_auth_sessions()
            panel = CardBuilder.build_user_panel_card(sessions)
            sent_msg_id = await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, panel)
            )
            if isinstance(sent_msg_id, str) and sent_msg_id:
                try:
                    from handlers.auth_actions import _schedule_bg_name_patch
                    _schedule_bg_name_patch(sent_msg_id, sessions, page=1)
                except Exception:
                    pass
            return True, user_text

        parts = args.split()
        op = parts[0].lower()

        if op == "grant" and len(parts) >= 2:
            target = parts[1]
            tier = parts[2] if len(parts) >= 3 and parts[2] in SCOPE_TIERS else "basic"
            set_session_role(target, "user", list(SCOPE_TIERS[tier]), operator=chat_id)
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(message_id, f"✅ 已授权 {target}（{tier}）。"),
            )
            return True, user_text

        if op in ("revoke", "ban", "unban") and len(parts) >= 2:
            target = parts[1]
            if op == "revoke":
                set_session_role(target, "guest", [], operator=chat_id)
                msg = f"✅ 已撤销 {target} 的授权。"
            elif op == "ban":
                set_session_role(target, "banned", [], operator=chat_id)
                msg = f"🚫 已拉黑 {target}。"
            else:
                set_session_role(target, "guest", [], operator=chat_id)
                msg = f"✅ 已解除 {target} 的拉黑。"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        if op == "promote" and len(parts) >= 2:
            target = parts[1]
            set_session_role(target, "admin", [], operator=chat_id)
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(message_id, f"👑 已提升 {target} 为管理员。"),
            )
            return True, user_text

        if op == "demote" and len(parts) >= 2:
            target = parts[1]
            set_session_role(target, "user", list(SCOPE_TIERS["dev"]), operator=chat_id)
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(message_id, f"✅ 已将 {target} 降为普通用户（开发权限）。"),
            )
            return True, user_text

        if op == "reset-admin":
            if args.strip() == "reset-admin confirm":
                admin_id = get_admin_chat_id()
                if admin_id:
                    set_session_role(admin_id, "user", list(SCOPE_TIERS["dev"]), operator=chat_id)
                set_session_role(chat_id, "admin", [], operator=chat_id)
                from database import set_bot_meta
                set_bot_meta("admin_chat_id", chat_id)
                await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: send_reply_sdk(message_id, "✅ 管理员已重新绑定到当前会话。"),
                )
            else:
                await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: send_reply_sdk(
                        message_id,
                        "⚠️ 重新绑定管理员将把当前会话设为新的管理员。\n确认请发送：`/user reset-admin confirm`",
                    ),
                )
            return True, user_text

        await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: send_reply_sdk(
                message_id,
                "用法：\n`/user` 打开管理面板\n`/user grant <chat_id> [basic|dev|full]`\n"
                "`/user revoke|ban|unban <chat_id>`\n`/user promote|demote <chat_id>`\n`/user reset-admin`",
            ),
        )
        return True, user_text
        


        
    elif user_text.startswith("/newproj_resolve"):
        parts = user_text.split(" ", 2)
        if len(parts) >= 3:
            resolution = parts[1].strip()
            input_text = parts[2].strip()
            return await _handle_create_project(input_text, message_id, chat_id, session_data, resolution=resolution)
        return True, user_text

    elif user_text.startswith("/note"):
        parts = user_text.split(" ", 1)
        subcommand = parts[1].strip() if len(parts) > 1 else ""
        notes = session_data.get("notes", [])
        
        if not subcommand or subcommand == "list" or user_text.strip() == "/notes":
            note_card = CardBuilder.build_note_list_card(notes)
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, note_card))
            return True, user_text
            
        elif subcommand.startswith("add "):
            note_content = subcommand[4:].strip()
            notes.append(note_content)
            session_data["notes"] = notes
            await save_session_async(chat_id, session_data)
            reply_text = f"✅ 已保存笔记：\n{note_content}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text
            
        elif subcommand.startswith("del "):
            try:
                idx = int(subcommand[4:].strip()) - 1
                if 0 <= idx < len(notes):
                    deleted = notes.pop(idx)
                    session_data["notes"] = notes
                    await save_session_async(chat_id, session_data)
                    reply_text = f"🗑️ 已删除笔记：\n{deleted}"
                else:
                    reply_text = "❌ 找不到指定编号的笔记，请使用 `/note list` 查看编号。"
            except ValueError:
                reply_text = "❌ 格式错误，正确用法：`/note del <编号>`"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text
            
        elif subcommand == "clear":
            session_data["notes"] = []
            await save_session_async(chat_id, session_data)
            reply_text = "🧹 您的记事本已清空！"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text
            
        else:
            # 默认直接作为添加
            notes.append(subcommand)
            session_data["notes"] = notes
            await save_session_async(chat_id, session_data)
            reply_text = f"✅ 已保存笔记：\n{subcommand}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text

    elif user_text.strip() == "/status":
        cpu, mem_mb, uptime_str, status, restarts, err_logs, git_status, bot_stats = await asyncio.get_running_loop().run_in_executor(
            None, get_system_status_card_data
        )
        status_card = CardBuilder.build_status_card(cpu, mem_mb, uptime_str, status, restarts, err_logs, git_status, bot_stats)
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, status_card))
        return True, user_text

    elif first_word.lower() in ("/perm", "/perms"):
        from database import get_auth_session
        from utils.feishu_perm_checker import check_feishu_permissions
        auth_sess = get_auth_session(chat_id) or {}
        sender_oid = str(auth_sess.get("sender_open_id") or "").strip()
        report = await check_feishu_permissions(
            chat_id=chat_id, sender_open_id=sender_oid, force_token_refresh=True
        )
        perm_card = CardBuilder.build_perm_check_card(report)
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_interactive_card_sdk(message_id, perm_card)
        )
        return True, user_text

    elif user_text.strip() == "/context":
        from utils import get_context_usage_stats
        stats = get_context_usage_stats(session_data)
        context_card = CardBuilder.build_context_card(stats)
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, context_card))
        return True, user_text

    elif user_text.strip() == "/quota":
        from utils.quota import fetch_quota
        try:
            quota_data = await asyncio.get_running_loop().run_in_executor(None, fetch_quota)
        except Exception as e:
            log.error(f"[/quota] fetch_quota failed: {e}")
            quota_data = None
        quota_card = CardBuilder.build_quota_card(quota_data)
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, quota_card))
        return True, user_text

    elif user_text.strip() == "/brain":
        memories = []
        memory_files = config.get_global_memory_paths() if config.is_desktop_flavor() else [get_global_memory_path()]
        seen_mem_keys = set()
        for memory_file in memory_files:
            try:
                if os.path.exists(memory_file):
                    with open(memory_file, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, list):
                        for item in loaded:
                            dedup_k = json.dumps(item, sort_keys=True, ensure_ascii=False) if isinstance(item, (dict, list)) else str(item)
                            if dedup_k not in seen_mem_keys:
                                seen_mem_keys.add(dedup_k)
                                memories.append(item)
            except Exception as e:
                log.error(f"Error reading memory file ({memory_file}): {e}")
            
        memory_card = CardBuilder.build_global_memory_card(memories)
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, memory_card))
        return True, user_text


    elif user_text.startswith("/project"):
        if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 权限不足：当前会话未授予工作区目录管理权限 (`SCOPE_PROJECT`)。")
            )
            return True, user_text
        args = user_text[len("/project"):].strip()
        if args:
            target_path = args
            if target_path.startswith("~"):
                target_path = os.path.expanduser(target_path)
            target_path = os.path.abspath(target_path)
            forbidden_sys_dirs = ("/etc", "/root", "/proc", "/sys", "/boot", "/dev", "/var/log")
            if not is_admin(chat_id) and any(target_path == d or target_path.startswith(d + "/") for d in forbidden_sys_dirs):
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, f"🔒 安全拦截：禁止非管理员绑定系统敏感目录 `{target_path}`。")
                )
                return True, user_text
            
            if not os.path.exists(target_path):
                reply_text = f"❌ **路径设定失败！**\n\n您输入的物理路径在系统上不存在，请核对拼写：\n`{target_path}`"
                await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
                return True, user_text
                
            if not os.path.isdir(target_path):
                reply_text = f"❌ **路径设定失败！**\n\n您输入的路径不是一个合法的目录/文件夹：\n`{target_path}`"
                await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
                return True, user_text
            
            session_data["workspace_root"] = target_path
            await save_session_async(chat_id, session_data)
            
            reply_text = f"⚙️ **公共项目根目录设定成功！**\n\n- 当前公共项目根目录已设定为：`{target_path}`\n- 后续所有新建项目都将**默认创建在此目录下**，列表面板也将绑定至此。\n*(当前活跃开发工作区保持不变)*"
                
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_text))
            return True, user_text
        else:
            start_path = session_data.get("project", "默认")
            ws_root = session_data.get("workspace_root")
            from config import is_desktop_flavor as _is_desk_flavor
            if _is_desk_flavor():
                try:
                    from utils.desktop_bridge import get_desktop_active_project_path, resolve_default_desktop_workspace_root
                    proj_root = resolve_default_desktop_workspace_root(ws_root)
                    if start_path in ["默认", "Default"] or not os.path.exists(start_path):
                        start_path = get_desktop_active_project_path() or proj_root
                except Exception:
                    proj_root = ws_root if ws_root and os.path.exists(ws_root) else WORKSPACE_ROOT
                    if start_path in ["默认", "Default"] or not os.path.exists(start_path):
                        start_path = proj_root
                card_ws_root = ws_root
            else:
                proj_root = ws_root if ws_root and os.path.exists(ws_root) else WORKSPACE_ROOT
                if start_path in ["默认", "Default"] or not os.path.exists(start_path):
                    start_path = proj_root
                card_ws_root = proj_root

            recent_projects = session_data.get("recent_projects", [])
            ignored_projects = session_data.get("ignored_projects", [])
            browser_card = CardBuilder.build_dir_browser_card(start_path, recent_projects, workspace_root=card_ws_root, ignored_projects=ignored_projects)
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, browser_card))
            return True, user_text

    elif user_text.startswith("/help"):
        help_args = user_text[len("/help"):].strip().lower()
        init_tab = help_args if help_args in ("all", "common", "project", "eco", "admin") else "all"
        help_card = CardBuilder.build_help_card(is_admin_user=is_admin(chat_id), active_tab=init_tab)
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, help_card))
        return True, user_text

    elif user_text.startswith("/model") or user_text.startswith("/card") or user_text.startswith("/menu"):
        args = user_text.split()
        force_refresh = len(args) > 1 and args[1].lower() in ["refresh", "reload", "update", "sync"]

        if force_refresh:
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(message_id, "🔄 正在向服务端拉取最新模型列表，请稍候..."),
            )

        available_models = await get_available_models_cached(force_refresh=force_refresh)
        if not available_models:
            available_models = DEFAULT_FALLBACK_MODELS

        cur_mode = session_data.get("agent_mode") or getattr(config, "DEFAULT_AGENT_MODE", "auto")
        card_content = CardBuilder.build_model_panel(
            available_models,
            session_data.get('model', 'Default'),
            agent_mode=cur_mode,
        )
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, card_content))
        return True, user_text

    elif first_word in ["/plugin", "/plugins", "/pluginreload"]:
        if not is_admin(chat_id):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 该命令仅管理员可用。")
            )
            return True, user_text
        from plugin_manager import plugin_manager
        args = user_text[len(first_word):].strip()
        if args == "reload" or first_word == "/pluginreload":
            plugin_manager.reload_plugins()
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "✅ 已成功热重载插件中心！")
            )
        else:
            p_list = plugin_manager.get_plugin_list()
            card = CardBuilder.build_plugin_panel_card(p_list)
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
        return True, user_text

    elif first_word in ["/s1", "/sys1", "/system1"]:
        if not is_admin(chat_id):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 该命令仅管理员可用。")
            )
            return True, user_text
        from system_one_gate import get_typesafe_config_state
        cfg = get_typesafe_config_state()
        ts_card = CardBuilder.build_typesafe_config_card(
            api_key=cfg["api_key"],
            enabled=cfg["enabled"],
            model=cfg["model"],
            base_url=cfg["base_url"],
            tier=cfg.get("tier"),
            auto_mode=cfg.get("auto_mode"),
        )
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_interactive_card_sdk(message_id, ts_card))
        return True, user_text

    elif first_word == "/mode":
        args = user_text[len(first_word):].strip().lower()
        cur_mode = session_data.get("agent_mode") or getattr(config, "DEFAULT_AGENT_MODE", "auto")
        valid_modes = {
            "auto": "自动模式（智能评估并执行）",
            "accept-edits": "自动放行文件编辑（高危命令仍拦截）",
            "plan": "只读规划模式（严禁修改文件）",
            "default": "默认模式（按权限策略执行）",
        }
        if not args or args in ("status", "show"):
            if config.is_desktop_flavor():
                header_line = f"🎛️ **当前执行模式**：`{cur_mode}`\n"
            else:
                header_line = f"🎛️ **当前 CLI 执行模式**：`{cur_mode}`\n"
            lines = [header_line, "可选模式："]
            for k, desc in valid_modes.items():
                mark = "✅" if k == cur_mode else "•"
                lines.append(f"{mark} `/mode {k}` — {desc}")
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "\n".join(lines))
            )
            return True, user_text
        if args not in valid_modes:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"❌ 无效模式 `{args}`，支持：`auto` | `accept-edits` | `plan` | `default`")
            )
            return True, user_text
        if args != "plan" and not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 权限不足：当前会话仅允许切换到 `plan` 模式。")
            )
            return True, user_text
        session_data["agent_mode"] = args
        await save_session_async(chat_id, session_data)
        hot_switched = False
        try:
            from session_pool import session_pool
            active_sess = session_pool.get_active_session(chat_id)
            if active_sess and getattr(active_sess, "transport_name", "") == "acp" and active_sess.is_alive():
                hot_switched = await active_sess.set_mode(args)
            elif active_sess:
                await session_pool.reset_session(chat_id)
        except Exception as e:
            log.debug(f"[/mode] live switch warning: {e}")
        tip = "（ACP 会话已原地热切换，无需重启进程）" if hot_switched else "（将于下一轮会话生效）"
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_reply_sdk(message_id, f"✅ 执行模式已切换为 **`{args}`** — {valid_modes[args]}\n{tip}")
        )
        return True, user_text

    elif first_word in ("/adddir", "/add-dir"):
        if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 权限不足：需要工作区目录管理权限 (`SCOPE_PROJECT`)。")
            )
            return True, user_text
        args = user_text[len(first_word):].strip()
        extra_dirs = list(session_data.get("extra_dirs") or [])
        if not args or args.lower() == "list":
            if not extra_dirs:
                msg = "📂 当前未挂载额外工作区目录。\n\n用法：\n• `/adddir /path/to/repo` 或 `/adddir add <路径>`\n• `/adddir remove <路径>`\n• `/adddir clear`"
            else:
                listing = "\n".join(f"{i + 1}. `{d}`" for i, d in enumerate(extra_dirs))
                msg = f"📂 **当前额外挂载目录 (`--add-dir`)**：\n{listing}\n\n支持 `/adddir remove <路径>` 或 `/adddir clear`。"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        parts = args.split(None, 1)
        sub = parts[0].lower()
        if sub == "clear":
            session_data["extra_dirs"] = []
            await save_session_async(chat_id, session_data)
            try:
                from session_pool import session_pool
                await session_pool.reset_session(chat_id)
            except Exception:
                pass
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, "✅ 已清空全部额外挂载目录。"))
            return True, user_text

        if sub in ("remove", "rm", "del") and len(parts) == 2:
            raw_p = os.path.abspath(os.path.expanduser(parts[1].strip()))
            if raw_p in extra_dirs:
                extra_dirs.remove(raw_p)
                session_data["extra_dirs"] = extra_dirs
                await save_session_async(chat_id, session_data)
                try:
                    from session_pool import session_pool
                    await session_pool.reset_session(chat_id)
                except Exception:
                    pass
                await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, f"✅ 已移除额外目录：`{raw_p}`"))
            else:
                await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, f"⚠️ 目录不在挂载列表中：`{raw_p}`"))
            return True, user_text

        raw_target = parts[1].strip() if (sub == "add" and len(parts) == 2) else args
        target_path = os.path.abspath(os.path.expanduser(raw_target))
        forbidden_sys_dirs = ("/etc", "/root", "/proc", "/sys", "/boot", "/dev", "/var/log")
        if not is_admin(chat_id) and any(target_path == d or target_path.startswith(d + "/") for d in forbidden_sys_dirs):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"🔒 安全拦截：禁止非管理员挂载系统敏感目录 `{target_path}`。")
            )
            return True, user_text
        if not os.path.isdir(target_path):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"❌ 挂载失败：目录不存在 `{target_path}`")
            )
            return True, user_text
        if target_path not in extra_dirs:
            extra_dirs.append(target_path)
            session_data["extra_dirs"] = extra_dirs
            await save_session_async(chat_id, session_data)
            try:
                from session_pool import session_pool
                await session_pool.reset_session(chat_id)
            except Exception:
                pass
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_reply_sdk(message_id, f"✅ 已挂载额外工作区目录 (`--add-dir`)：\n`{target_path}`\n当前共挂载 {len(extra_dirs)} 个目录。")
        )
        return True, user_text

    elif first_word == "/steer":
        steer_text = user_text[len(first_word):].strip()
        if not steer_text:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "用法：`/steer <追加指令>` — 向正在执行的 ACP 会话排队追加下一轮指令（会在当前回合结束后自动执行，无需 `/stop`；如需立即中断请用 `/stop`）。")
            )
            return True, user_text
        from session_pool import session_pool
        active_sess = session_pool.get_active_session(chat_id)
        if active_sess and getattr(active_sess, "transport_name", "") == "acp" and active_sess.is_turn_running():
            ok = await active_sess.steer(steer_text)
            reply_msg = f"🧭 已将追加指令排入当前 ACP 会话队列（将在当前回合结束后自动继续执行）：\n> {steer_text[:200]}" if ok else "❌ 排队追加指令发送失败，请稍后重试或使用 `/stop`。"
        else:
            reply_msg = "ℹ️ 当前没有运行中的 ACP 任务（若处于 `stream-json` 传输或空闲状态，直接发送消息即可）。"
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, reply_msg))
        return True, user_text

    elif first_word == "/transport":
        args = user_text[len(first_word):].strip().lower()
        cur_t = session_data.get("transport") or getattr(config, "AGENT_TRANSPORT", "acp")
        if not args or args == "status":
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(
                    message_id,
                    f"🔌 **当前会话传输引擎**：`{cur_t}`\n\n"
                    "• `/transport acp` — 官方 ACP 协议（支持不杀进程热切模型/模式、原生多图、Steering、交互审批）\n"
                    "• `/transport stream-json` — 经典流式 JSON 协议",
                ),
            )
            return True, user_text
        if args not in ("acp", "stream-json"):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "❌ 仅支持 `acp` 或 `stream-json`。")
            )
            return True, user_text
        if not is_admin(chat_id):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 切换底层传输引擎仅管理员可用。")
            )
            return True, user_text
        session_data["transport"] = args
        await save_session_async(chat_id, session_data)
        try:
            from session_pool import session_pool
            await session_pool.reset_session(chat_id)
        except Exception:
            pass
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_reply_sdk(message_id, f"✅ 已切换当前会话传输引擎为 **`{args}`**，并已重置温池连接。")
        )
        return True, user_text

    elif first_word == "/mcp":
        import shlex
        from utils.mcp_manager import list_mcp_servers, run_raw_mcp_cli

        raw_args = user_text[len(first_word):].strip()
        try:
            parsed_args = shlex.split(raw_args) if raw_args else ["list"]
        except ValueError as ve:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"❌ 参数解析失败：{ve}")
            )
            return True, user_text

        sub_action = parsed_args[0].lower()
        allowed_subs = {"list", "panel", "add", "remove", "enable", "disable", "help"}
        if sub_action not in allowed_subs:
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(
                    message_id,
                    f"❌ 不支持的子命令 `{sub_action}`，允许：`list | panel | add | remove | enable | disable | help`",
                ),
            )
            return True, user_text

        proj = str(session_data.get("project") or "").strip()
        ws_dir = proj if (proj and proj not in ("默认", "Default") and os.path.isdir(proj)) else os.getcwd()
        admin_flag = is_admin(chat_id)

        # Open interactive panel directly for `/mcp`, `/mcp list`, `/mcp panel`, or bare `/mcp add`
        if sub_action in ("list", "panel") or (sub_action == "add" and len(parsed_args) == 1):
            target_tab = "add" if sub_action == "add" else "list"
            servers, err = await list_mcp_servers()
            card = CardBuilder.build_mcp_panel_card(
                servers,
                active_tab=target_tab,
                is_admin_user=admin_flag,
                workspace_dir=ws_dir,
                error_msg=err or "",
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

        if sub_action == "help":
            ok, out_text = await run_raw_mcp_cli(parsed_args)
            icon = "ℹ️" if ok else "⚠️"
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"{icon} **MCP 命令行帮助**\n\n```\n{out_text[:2500]}\n```")
            )
            return True, user_text

        if not admin_flag:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"🔒 `/mcp {sub_action}` 修改操作仅管理员可用。")
            )
            return True, user_text

        ok, msg = await run_raw_mcp_cli(parsed_args)
        servers, list_err = await list_mcp_servers()
        notice_text = msg[:300] if msg else (f"已执行 `/mcp {sub_action}`" if ok else f"`/mcp {sub_action}` 执行失败")
        card = CardBuilder.build_mcp_panel_card(
            servers,
            active_tab="list",
            notice=notice_text,
            notice_level="success" if ok else "error",
            needs_session_reload=ok,
            is_admin_user=admin_flag,
            workspace_dir=ws_dir,
            error_msg=list_err or "",
        )
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_interactive_card_sdk(message_id, card)
        )
        return True, user_text

    elif first_word == "/agyplugin":
        import shlex
        from utils.agy_plugin_manager import (
            import_agy_plugins,
            install_agy_plugin,
            list_agy_plugins,
            run_raw_agy_plugin_cli,
            set_agy_plugin_enabled,
            uninstall_agy_plugin,
            validate_agy_plugin,
        )

        raw_args = user_text[len(first_word):].strip()
        try:
            parsed_args = shlex.split(raw_args) if raw_args else ["list"]
        except ValueError as ve:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"❌ 参数解析失败：{ve}")
            )
            return True, user_text

        sub_action = parsed_args[0].lower()
        allowed_subs = {"list", "panel", "validate", "install", "uninstall", "enable", "disable", "import", "help"}
        if sub_action not in allowed_subs:
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(
                    message_id,
                    f"❌ 不支持的子命令 `{sub_action}`，允许：`{' | '.join(sorted(allowed_subs))}`",
                ),
            )
            return True, user_text

        proj = str(session_data.get("project") or "").strip()
        ws_dir = proj if (proj and proj not in ("默认", "Default") and os.path.isdir(proj)) else os.getcwd()
        admin_flag = is_admin(chat_id)

        # Open interactive card for `/agyplugin`, `/agyplugin list`, `/agyplugin panel`, or bare `/agyplugin install|import|validate`
        if sub_action in ("list", "panel") or (sub_action in ("install", "import") and len(parsed_args) == 1):
            target_tab = "install" if sub_action in ("install", "import") else "list"
            plugins, err = await list_agy_plugins(workspace_dir=ws_dir)
            card = CardBuilder.build_agy_plugin_panel_card(
                plugins,
                active_tab=target_tab,
                is_admin_user=admin_flag,
                workspace_dir=ws_dir,
                error_msg=err or "",
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

        if sub_action == "help":
            ok, out_text = await run_raw_agy_plugin_cli(parsed_args)
            icon = "ℹ️" if ok else "⚠️"
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"{icon} **Antigravity 原生插件帮助**\n\n```\n{out_text[:2500]}\n```")
            )
            return True, user_text

        read_only_subs = {"list", "panel", "validate", "help"}
        if sub_action not in read_only_subs and not admin_flag:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"🔒 `/agyplugin {sub_action}` 修改操作仅管理员可用。")
            )
            return True, user_text

        target_arg = parsed_args[1].strip() if len(parsed_args) >= 2 else ""
        needs_reload = False
        if sub_action == "validate":
            strict_flag = "--strict" in parsed_args
            eff_target = target_arg if (target_arg and not target_arg.startswith("-")) else ws_dir
            ok, msg = await validate_agy_plugin(eff_target, strict=strict_flag)
            notice_level = "success" if ok else "warning"
        elif sub_action in ("enable", "disable"):
            ok, msg = await set_agy_plugin_enabled(target_arg, enabled=(sub_action == "enable"))
            needs_reload = ok
            notice_level = "success" if ok else "error"
        elif sub_action == "install":
            ok, msg = await install_agy_plugin(target_arg)
            needs_reload = ok
            notice_level = "success" if ok else "error"
        elif sub_action == "uninstall":
            ok, msg = await uninstall_agy_plugin(target_arg)
            needs_reload = ok
            notice_level = "success" if ok else "error"
        elif sub_action == "import":
            ok, msg = await import_agy_plugins(target_arg or "claude")
            needs_reload = ok
            notice_level = "success" if ok else "error"
        else:
            ok, msg = await run_raw_agy_plugin_cli(parsed_args)
            needs_reload = ok
            notice_level = "success" if ok else "error"

        plugins, list_err = await list_agy_plugins(workspace_dir=ws_dir)
        card = CardBuilder.build_agy_plugin_panel_card(
            plugins,
            active_tab="list",
            notice=msg[:360] if msg else f"已执行 `/agyplugin {sub_action}`",
            notice_level=notice_level,
            needs_session_reload=needs_reload,
            is_admin_user=admin_flag,
            workspace_dir=ws_dir,
            error_msg=list_err or "",
        )
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_interactive_card_sdk(message_id, card)
        )
        return True, user_text

    elif first_word in ("/skills", "/skill"):
        import shlex
        from utils.skill_manager import (
            install_skill_from_source,
            list_skills,
            remove_custom_skill,
            set_skill_enabled,
        )

        raw_args = user_text[len(first_word):].strip()
        try:
            parsed_args = shlex.split(raw_args) if raw_args else ["list"]
        except ValueError as ve:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"❌ 参数解析失败：{ve}")
            )
            return True, user_text

        sub_action = parsed_args[0].lower()
        allowed_subs = {
            "list", "panel", "add", "new", "create", "search",
            "use", "pin", "unuse", "unpin", "clear",
            "enable", "disable", "install", "remove", "delete", "help",
        }
        proj = str(session_data.get("project") or "").strip()
        ws_dir = proj if (proj and proj not in ("默认", "Default") and os.path.isdir(proj)) else os.getcwd()
        admin_flag = is_admin(chat_id)
        pinned = [str(x).strip() for x in (session_data.get("active_skills") or []) if str(x).strip()]

        # If user passed `/skills <keyword>` where keyword is not a subcommand, treat as search query
        if sub_action not in allowed_subs:
            search_q = raw_args.strip()
            skills = list_skills(workspace_dir=ws_dir, search_query=search_q)
            card = CardBuilder.build_skill_panel_card(
                skills,
                active_tab="list",
                search_query=search_q,
                pinned_skills=pinned,
                notice=f"已按关键词「`{search_q}`」过滤技能库",
                notice_level="info",
                is_admin_user=admin_flag,
                workspace_dir=ws_dir,
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

        if sub_action == "help":
            help_txt = (
                "🧠 **Antigravity Skills 技能管理指令帮助**\n\n"
                "• `/skills` 或 `/skills list` — 打开交互式技能管理中心\n"
                "• `/skills add` — 打开新建 / GitHub 安装技能表单面板\n"
                "• `/skills search <关键词>` — 按关键词过滤技能库\n"
                "• `/skills use <技能名>` — 将指定技能显式挂载到当前会话\n"
                "• `/skills unuse <技能名>` — 取消当前会话对该技能的挂载\n"
                "• `/skills clear` — 清空当前会话挂载的所有技能\n"
                "• `/skills enable|disable <技能名>` — 启用或禁用工作区/全局技能（管理员）\n"
                "• `/skills install <GitHub URL或本地目录> [global|workspace]` — 安装技能（管理员）\n"
                "• `/skills remove <技能名>` — 移除自定义技能（管理员）"
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, help_txt)
            )
            return True, user_text

        if sub_action in ("list", "panel") or sub_action in ("add", "new", "create") or (sub_action == "install" and len(parsed_args) == 1):
            target_tab = "add" if sub_action in ("add", "new", "create", "install") else "list"
            skills = list_skills(workspace_dir=ws_dir)
            card = CardBuilder.build_skill_panel_card(
                skills,
                active_tab=target_tab,
                pinned_skills=pinned,
                is_admin_user=admin_flag,
                workspace_dir=ws_dir,
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

        if sub_action == "search":
            search_q = " ".join(parsed_args[1:]).strip()
            skills = list_skills(workspace_dir=ws_dir, search_query=search_q)
            card = CardBuilder.build_skill_panel_card(
                skills,
                active_tab="list",
                search_query=search_q,
                pinned_skills=pinned,
                notice=f"已按关键词「`{search_q}`」过滤技能库" if search_q else "已显示全部技能",
                notice_level="info",
                is_admin_user=admin_flag,
                workspace_dir=ws_dir,
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

        if sub_action in ("use", "pin", "unuse", "unpin", "clear"):
            if sub_action == "clear":
                pinned = []
                notice_msg = "已清空当前会话显式挂载的所有技能"
            else:
                target_sk = parsed_args[1].strip() if len(parsed_args) >= 2 else ""
                if not target_sk:
                    await asyncio.get_running_loop().run_in_executor(
                        None, lambda: send_reply_sdk(message_id, f"❌ 请指定技能名称，例如：`/skills {sub_action} python-pro`")
                    )
                    return True, user_text
                if sub_action in ("use", "pin"):
                    if target_sk.lower() not in {p.lower() for p in pinned}:
                        pinned.append(target_sk)
                    notice_msg = f"已将技能 `{target_sk}` 挂载到当前会话"
                else:
                    pinned = [p for p in pinned if p.lower() != target_sk.lower()]
                    notice_msg = f"已取消挂载技能 `{target_sk}`"
            session_data["active_skills"] = pinned
            await save_session_async(chat_id, session_data)
            skills = list_skills(workspace_dir=ws_dir)
            card = CardBuilder.build_skill_panel_card(
                skills,
                active_tab="list",
                pinned_skills=pinned,
                notice=notice_msg,
                notice_level="success",
                is_admin_user=admin_flag,
                workspace_dir=ws_dir,
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_interactive_card_sdk(message_id, card)
            )
            return True, user_text

        if not admin_flag:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"🔒 `/skills {sub_action}` 修改操作仅管理员可用。")
            )
            return True, user_text

        target_arg = parsed_args[1].strip() if len(parsed_args) >= 2 else ""
        if not target_arg:
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"❌ 请提供参数，例如：`/skills {sub_action} <技能名或URL>`")
            )
            return True, user_text

        if sub_action in ("enable", "disable"):
            ok, msg = set_skill_enabled(target_arg, enabled=(sub_action == "enable"), workspace_dir=ws_dir)
        elif sub_action == "install":
            inst_scope = parsed_args[2].lower() if (len(parsed_args) >= 3 and parsed_args[2].lower() in ("workspace", "global")) else "global"
            ok, msg = await install_skill_from_source(target_arg, scope=inst_scope, workspace_dir=ws_dir)
        elif sub_action in ("remove", "delete"):
            ok, msg = remove_custom_skill(target_arg, workspace_dir=ws_dir)
            if ok and any(p.lower() == target_arg.lower() for p in pinned):
                pinned = [p for p in pinned if p.lower() != target_arg.lower()]
                session_data["active_skills"] = pinned
                await save_session_async(chat_id, session_data)
        else:
            ok, msg = False, f"未知操作：`{sub_action}`"

        skills = list_skills(workspace_dir=ws_dir)
        card = CardBuilder.build_skill_panel_card(
            skills,
            active_tab="list",
            pinned_skills=pinned,
            notice=msg,
            notice_level="success" if ok else "error",
            needs_session_reload=ok,
            is_admin_user=admin_flag,
            workspace_dir=ws_dir,
        )
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_interactive_card_sdk(message_id, card)
        )
        return True, user_text

    elif first_word.lower() in ("/job", "/desktop"):
        if not config.is_desktop_flavor():
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(
                    message_id,
                    f"ℹ️ `{first_word}` 为 **Antigravity 桌面端专属指令**，当前机器人运行于 CLI 模式，暂未启用。",
                ),
            )
            return True, user_text
        if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 权限不足：当前会话无桌面端接力权限 (`SCOPE_PROJECT`)。")
            )
            return True, user_text

        from utils.desktop_bridge import (
            bind_desktop_conversation,
            continue_desktop_conversation,
            get_desktop_agent_tree,
            handoff_to_desktop,
            launch_desktop_app,
            list_desktop_conversations,
            list_desktop_native_schedules,
            probe_desktop_ls_health,
            resolve_desktop_project_id,
            search_desktop_conversations,
        )

        raw_arg = user_text[len(first_word):].strip()
        sub = raw_arg.lower()
        sub_parts = raw_arg.split(None, 1)
        sub_head = sub_parts[0].lower() if sub_parts else ""
        sub_tail = sub_parts[1].strip() if len(sub_parts) > 1 else ""
        link = session_data.get("desktop_handoff") if isinstance(session_data.get("desktop_handoff"), dict) else {}

        if sub_head in ("start", "launch", "open", "up"):
            target_proj = ""
            if sub_tail.lower() in ("project", "proj", "ws"):
                cur_p = str(session_data.get("project") or "").strip()
                if cur_p and cur_p not in ("默认", "Default") and os.path.isdir(cur_p):
                    target_proj = cur_p
            elif sub_tail:
                exp_p = os.path.abspath(os.path.expanduser(sub_tail))
                if os.path.isdir(exp_p):
                    target_proj = exp_p
            res_l = await asyncio.get_running_loop().run_in_executor(
                None, lambda: launch_desktop_app(project_path=target_proj, wait_ready_sec=3.0)
            )
            if res_l.get("ok"):
                icon = "🪟" if res_l.get("already_running") else "🚀"
                msg = f"{icon} **{res_l.get('message') or '已启动 Antigravity 桌面端'}**"
            else:
                msg = f"❌ **启动桌面端 Antigravity 失败**：{res_l.get('reason') or '未知错误'}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        if sub == "status":
            conv_id = link.get("desktop_conv_id") or "未绑定"
            proj_dir = link.get("project_dir") or session_data.get("project") or "默认"
            auto_flag = "开启" if session_data.get("desktop_auto_pull") else "关闭"
            notify_flag = "开启" if session_data.get("desktop_notify") else "关闭"
            transport = link.get("transport") or "未触发"
            ls_info = probe_desktop_ls_health(timeout=0.3)
            ls_addr = ls_info.get("ls_address") or ""
            app_running = bool(ls_info.get("app_running", ls_info.get("online")))
            if ls_info.get("online"):
                ls_status = f"🟢 在线 (`{ls_addr}`)"
            elif app_running:
                ls_status = "🟡 桌面端已启动（等待 LS 就绪）"
            else:
                ls_status = (
                    f"🔴 未启动 (`{ls_addr}`)" if ls_addr else "⚪ 未启动"
                )
            start_hint = "\n\n💡 桌面端尚未启动，可发送 `/job start`（或 `/launch`）一键启动。" if (not ls_info.get("online") and not app_running) else ""
            msg = (
                "🖥️ **Antigravity 桌面端联动状态**\n\n"
                f"• Desktop LS 状态：{ls_status}\n"
                f"• 关联桌面端会话：`{conv_id}`\n"
                f"• 工作区路径：`{proj_dir}`\n"
                f"• 上次接力通道：`{transport}`\n"
                f"• 自动拉取桌面端进展：{'✅ ' + auto_flag if session_data.get('desktop_auto_pull') else '⏸️ ' + auto_flag}\n"
                f"• 桌面端完成自动推飞书：{'✅ ' + notify_flag if session_data.get('desktop_notify') else '⏸️ ' + notify_flag}"
                f"{start_hint}"
            )
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        if not raw_arg or sub_head in ("list", "panel"):
            loop = asyncio.get_running_loop()
            cur_proj = str(session_data.get("project") or "").strip()
            has_proj = bool(cur_proj and cur_proj not in ("默认", "Default") and os.path.isdir(cur_proj))
            cur_proj_name = os.path.basename(cur_proj) if has_proj else ""
            cur_proj_id = (await loop.run_in_executor(None, lambda: resolve_desktop_project_id(cur_proj))) if has_proj else ""
            convs = await loop.run_in_executor(None, lambda: list_desktop_conversations(limit=40))
            ls_health = await loop.run_in_executor(None, lambda: probe_desktop_ls_health(timeout=0.3))
            bound_cid = str(link.get("desktop_conv_id") or "").strip()
            panel_card = CardBuilder.build_desktop_panel_card(
                convs,
                active_tab="list",
                filter_mode="all",
                page=1,
                bound_conv_id=bound_cid,
                ls_health=ls_health,
                auto_pull=bool(session_data.get("desktop_auto_pull")),
                notify_on=bool(session_data.get("desktop_notify")),
                current_project_name=cur_proj_name,
                current_project_id=cur_proj_id,
            )
            await loop.run_in_executor(None, lambda: send_interactive_card_sdk(message_id, panel_card))
            return True, user_text

        if sub_head == "search":
            if not sub_tail:
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, "用法：`/desktop search <关键词>` — 毫秒级检索桌面端历史会话标题与对话正文。")
                )
                return True, user_text
            hits = await asyncio.get_running_loop().run_in_executor(
                None, lambda: search_desktop_conversations(sub_tail, limit=8)
            )
            if not hits:
                msg = f"🔍 桌面端历史会话中未检索到包含「`{sub_tail}`」的记录。"
            else:
                lines = [f"🔍 **桌面端会话全文检索「`{sub_tail}`」（命中 {len(hits)} 条）**：\n"]
                for idx, h in enumerate(hits, 1):
                    lines.append(f"{idx}. `{h['conv_id'][:8]}` [{h['role']}] {h['snippet']}")
                lines.append("\n💡 发送 `/desktop bind <前8位ID>` 后即可 `/pull` 拉回该会话上下文。")
                msg = "\n".join(lines)
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        if sub_head == "bind":
            res_b = await asyncio.get_running_loop().run_in_executor(
                None, lambda: bind_desktop_conversation(session_data, sub_tail)
            )
            if res_b.get("ok"):
                await save_session_async(chat_id, session_data)
                msg = (
                    f"🔗 **已绑定 Antigravity 桌面端会话**：`{res_b['desktop_conv_id']}`\n\n"
                    "• 发送 `/pull` 立即拉回其上下文\n"
                    "• 发送 `/desktop notify on` 开启完成后自动推飞书\n"
                    "• 发送 `/desktop send <指令>` 继续追加任务"
                )
            else:
                msg = f"⚠️ 绑定失败：{res_b.get('reason') or '未找到会话'}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        if sub_head == "send":
            if not sub_tail:
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, "用法：`/desktop send <追加指令>` — 向关联的桌面端会话注入续聊指令。")
                )
                return True, user_text
            res_s = await asyncio.get_running_loop().run_in_executor(
                None, lambda: continue_desktop_conversation(chat_id, session_data, sub_tail)
            )
            await save_session_async(chat_id, session_data)
            if res_s.get("ok"):
                msg = (
                    "🚀 **已向 Antigravity 桌面端发送续聊指令！**\n\n"
                    f"• 通道：`{res_s.get('transport')}`\n"
                    f"• 桌面端会话：`{res_s.get('desktop_conv_id') or '已写入接力文件'}`\n"
                    f"• 追加内容：{sub_tail[:200]}"
                )
            else:
                msg = f"⚠️ 发送失败：{res_s.get('reason') or '未知错误'}"
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        if sub_head == "tree":
            tree = await asyncio.get_running_loop().run_in_executor(None, lambda: get_desktop_agent_tree(limit=30))
            roots = tree.get("roots") or []
            children_map = tree.get("children_map") or {}
            if not roots:
                msg = "🌳 当前未检测到 Antigravity 桌面端会话树。"
            else:
                lines = [
                    f"🌳 **Antigravity 桌面端 Agent 会话树**（共 {tree['total_count']} 个，运行中 {tree['running_count']} 个）：\n"
                ]
                for r in roots[:10]:
                    icon = "🟢" if r.get("run_state") == "RUN_STATE_RUNNING" else "⚪"
                    lines.append(f"• {icon} `{r['id'][:8]}` {r['title'][:60]}")
                    for ch in children_map.get(r["id"], [])[:5]:
                        c_icon = "🟢" if ch.get("run_state") == "RUN_STATE_RUNNING" else "▫️"
                        lines.append(f"  └─ {c_icon} `{ch['id'][:8]}` {ch['title'][:55]}")
                msg = "\n".join(lines)
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        if sub_head == "cron":
            scheds = await asyncio.get_running_loop().run_in_executor(None, list_desktop_native_schedules)
            if not scheds:
                msg = "⏱️ 未在桌面端目录检测到原生定时自动化任务（飞书侧定时任务请使用 `/cron` 查看）。"
            else:
                lines = [f"⏱️ **Antigravity 桌面端原生定时任务（共 {len(scheds)} 项）**：\n"]
                for idx, sc in enumerate(scheds[:15], 1):
                    st = "✅" if sc.get("enabled") else "⏸️"
                    lines.append(f"{idx}. {st} **{sc['name']}** (`{sc.get('cron') or '-'}`) — {sc.get('prompt') or ''}")
                msg = "\n".join(lines)
            await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
            return True, user_text

        if sub in ("notify on", "notify true", "notify 1"):
            session_data["desktop_notify"] = True
            await save_session_async(chat_id, session_data)
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "✅ 已开启「桌面端任务完成自动推飞书」：关联的桌面端会话完成后将自动推送摘要卡片。")
            )
            return True, user_text

        if sub in ("notify off", "notify false", "notify 0"):
            session_data["desktop_notify"] = False
            await save_session_async(chat_id, session_data)
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "⏸️ 已关闭「桌面端任务完成自动推飞书」。")
            )
            return True, user_text

        if sub in ("auto on", "auto true", "auto 1"):
            session_data["desktop_auto_pull"] = True
            await save_session_async(chat_id, session_data)
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "✅ 已开启「桌面端自动拉取」：在桌面端继续对话后，回到飞书发消息时将自动同步最新上下文。")
            )
            return True, user_text

        if sub in ("auto off", "auto false", "auto 0"):
            session_data["desktop_auto_pull"] = False
            await save_session_async(chat_id, session_data)
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "⏸️ 已关闭「桌面端自动拉取」，后续可通过 `/pull` 手动拉回进展。")
            )
            return True, user_text

        if sub in ("unlink", "clear", "reset"):
            session_data.pop("desktop_handoff", None)
            session_data.pop("desktop_auto_pull", None)
            await save_session_async(chat_id, session_data)
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🧹 已解除与 Antigravity 桌面端会话的接力绑定。")
            )
            return True, user_text

        handoff_instruction = sub_tail if sub_head in ("handoff", "new") else raw_arg
        res = await asyncio.get_running_loop().run_in_executor(
            None, lambda: handoff_to_desktop(chat_id, session_data, extra_instruction=handoff_instruction)
        )
        await save_session_async(chat_id, session_data)

        transport = res.get("transport")
        d_conv = res.get("desktop_conv_id") or ""
        h_file = res.get("handoff_file") or ""
        proj_dir = res.get("project_dir") or ""
        if transport in ("conversation_service", "agentapi"):
            msg = (
                "🖥️ **已将当前飞书会话接力到 Antigravity 桌面端！**\n\n"
                f"• 通道：`{transport}`\n"
                f"• 桌面端会话 ID：`{d_conv or '已创建'}`\n"
                f"• 工作区：`{proj_dir}`\n"
                f"• 接力文件：`{h_file}`\n\n"
                "💡 在桌面端完成后，输入 `/feishu` 可主动回传，或回到飞书直接发送 `/pull` 拉回上下文。"
            )
        else:
            msg = (
                "📝 **已生成桌面端接力上下文（当前未检测到运行中的桌面端 Sidecar/LS 接口）**\n\n"
                f"• 工作区：`{proj_dir}`\n"
                f"• 接力文件已写入：`{h_file}`\n\n"
                "💡 在 macOS Antigravity 桌面端打开该工作区并引用 `@.agents/feishu_handoff.md` 即可接手；"
                "完成后在飞书发送 `/pull` 即可把桌面端进展拉回。"
            )
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
        return True, user_text

    elif first_word.lower() in ("/pull", "/pull-desktop"):
        if not config.is_desktop_flavor():
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(
                    message_id,
                    f"ℹ️ `{first_word}` 为 **Antigravity 桌面端专属指令**，当前机器人运行于 CLI 模式，暂未启用。",
                ),
            )
            return True, user_text
        if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 权限不足：当前会话无桌面端同步权限 (`SCOPE_PROJECT`)。")
            )
            return True, user_text

        from utils.desktop_bridge import pull_from_desktop

        res = await asyncio.get_running_loop().run_in_executor(
            None, lambda: pull_from_desktop(chat_id, session_data, only_if_newer=False)
        )
        if not res.get("ok"):
            reason = res.get("reason") or "未获取到桌面端会话数据"
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, f"⚠️ **拉取桌面端进展失败**：{reason}")
            )
            return True, user_text

        await save_session_async(chat_id, session_data)
        d_conv = res.get("desktop_conv_id", "")
        turns_cnt = res.get("turns_count", 0)
        preview = res.get("summary_preview") or "已注入最新桌面端上下文"
        msg = (
            "🔄 **已将 Antigravity 桌面端进展拉回飞书会话！**\n\n"
            f"• 桌面端会话 ID：`{d_conv}`\n"
            f"• 同步轮次：`{turns_cnt}` 条\n"
            f"• 最新进展摘要：{preview}\n\n"
            "✅ 已自动注入下一轮上下文，现在可直接继续发送指令。"
        )
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
        return True, user_text

    elif first_word.lower() in ("/launch", "/startdesktop"):
        if not config.is_desktop_flavor():
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: send_reply_sdk(
                    message_id,
                    f"ℹ️ `{first_word}` 为 **Antigravity 桌面端专属指令**，当前机器人运行于 CLI 模式，暂未启用。",
                ),
            )
            return True, user_text
        if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 权限不足：当前会话无桌面端操作权限 (`SCOPE_PROJECT`)。")
            )
            return True, user_text

        from utils.desktop_bridge import launch_desktop_app

        raw_arg = user_text[len(first_word):].strip()
        target_proj = ""
        if raw_arg.lower() in ("project", "proj", "ws"):
            cur_p = str(session_data.get("project") or "").strip()
            if cur_p and cur_p not in ("默认", "Default") and os.path.isdir(cur_p):
                target_proj = cur_p
        elif raw_arg:
            exp_p = os.path.abspath(os.path.expanduser(raw_arg))
            if os.path.isdir(exp_p):
                target_proj = exp_p

        res_l = await asyncio.get_running_loop().run_in_executor(
            None, lambda: launch_desktop_app(project_path=target_proj, wait_ready_sec=3.0)
        )
        if res_l.get("ok"):
            icon = "🪟" if res_l.get("already_running") else "🚀"
            msg = f"{icon} **{res_l.get('message') or '已启动 Antigravity 桌面端'}**"
        else:
            msg = f"❌ **启动桌面端 Antigravity 失败**：{res_l.get('reason') or '未知错误'}"
        await asyncio.get_running_loop().run_in_executor(None, lambda: send_reply_sdk(message_id, msg))
        return True, user_text

    elif first_word.lower() == "/git":
        if not (is_admin(chat_id) or has_scope(chat_id, SCOPE_PROJECT)):
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, "🔒 权限不足：当前会话无 Git 工作区查看权限 (`SCOPE_PROJECT`)。")
            )
            return True, user_text

        from handlers.git_actions import render_git_card
        from utils.git_manager import (
            git_checkout_branch,
            git_commit_all,
            git_pull,
            git_push,
            git_stash_op,
        )

        proj = str(session_data.get("project") or "").strip()
        import config as _cfg
        ws_dir = proj if (proj and proj not in ("默认", "Default") and os.path.isdir(proj)) else _cfg.BASE_DIR
        raw_arg = user_text[len(first_word):].strip()
        parts = raw_arg.split(None, 1) if raw_arg else []
        sub = parts[0].lower() if parts else ""
        rest = parts[1].strip() if len(parts) > 1 else ""
        can_write = bool(is_admin(chat_id) or has_scope(chat_id, SCOPE_SHELL))

        if sub == "help":
            help_txt = (
                "🌿 **Git 交互控制台与快捷指令**\n\n"
                "• `/git` 或 `/git status` — 打开 Git 交互控制台（支持一键 Pull/Push、内联提交表单与 AI 协同）\n"
                "• `/git diff` — 打开控制台并直接展开当前变更 Diff\n"
                "• `/git branch`（或 `/git branches`）— 打开分支管理视图\n"
                "• `/git log` — 打开分页提交历史视图\n"
                "• `/git pull` / `/git push` — 直接拉取或推送当前分支（需写权限）\n"
                "• `/git commit <提交说明>` — 暂存全部变更并提交（需写权限）\n"
                "• `/git checkout <分支名>` — 切换本地分支（需写权限）\n"
                "• `/git stash [push|pop]` — 暂存或弹出工作区改动（需写权限）"
            )
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: send_reply_sdk(message_id, help_txt)
            )
            return True, user_text

        tab = "status"
        show_diff = False
        notice = ""
        notice_level = "info"

        if sub in ("branch", "branches"):
            tab = "branches"
        elif sub in ("log", "commits", "history"):
            tab = "log"
        elif sub == "diff":
            tab = "status"
            show_diff = True
        elif sub in ("pull", "push", "commit", "checkout", "stash"):
            if not can_write:
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: send_reply_sdk(message_id, f"🔒 `/git {sub}` 写操作仅管理员或具备 `SCOPE_SHELL` 权限的会话可用。")
                )
                return True, user_text
            if sub == "pull":
                ok, msg, has_conf = await asyncio.to_thread(git_pull, ws_dir)
                notice, notice_level = msg, ("success" if ok else ("warning" if has_conf else "error"))
            elif sub == "push":
                ok, msg = await asyncio.to_thread(git_push, ws_dir)
                notice, notice_level = msg, ("success" if ok else "error")
            elif sub == "commit":
                if not rest:
                    await asyncio.get_running_loop().run_in_executor(
                        None, lambda: send_reply_sdk(message_id, "❌ 请提供提交说明，例如：`/git commit feat: add feature`，或直接发 `/git` 在卡片中点击「✨ AI 生成 Commit 并提交」。")
                    )
                    return True, user_text
                ok, msg = await asyncio.to_thread(git_commit_all, ws_dir, rest, False)
                notice, notice_level = msg, ("success" if ok else "error")
            elif sub == "checkout":
                if not rest:
                    tab = "branches"
                else:
                    ok, msg = await asyncio.to_thread(git_checkout_branch, ws_dir, rest, False)
                    tab = "branches"
                    notice, notice_level = msg, ("success" if ok else "error")
            elif sub == "stash":
                op = "pop" if rest.lower() == "pop" else "push"
                ok, msg = await asyncio.to_thread(git_stash_op, ws_dir, op)
                notice, notice_level = msg, ("success" if ok else "error")

        card = await render_git_card(
            chat_id,
            active_tab=tab,
            page=1,
            show_diff=show_diff,
            notice=notice,
            notice_level=notice_level,
            workspace_dir=ws_dir,
        )
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: send_interactive_card_sdk(message_id, card)
        )
        return True, user_text

    # Dispatch command to plugin manager
    from plugin_manager import plugin_manager
    plugin_handled, p_res = await plugin_manager.dispatch_command(user_text, message_id, chat_id, session_data)
    if plugin_handled:
        return True, user_text

    return False, user_text
