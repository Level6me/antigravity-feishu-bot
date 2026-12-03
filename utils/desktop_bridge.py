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
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import config
from logger import log

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_RUNTIME_LOCK = threading.RLock()


def get_desktop_ls_runtime_path() -> str:
    """Return path to persisted Sidecar Desktop LS runtime metadata JSON."""
    exec_data_dir = os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR", "").strip()
    if exec_data_dir:
        return os.path.join(os.path.abspath(os.path.expanduser(exec_data_dir)), "feishu_ls_runtime.json")
    return os.path.join(config.get_antigravity_desktop_home(), "sidecar_data", "feishu_ls_runtime.json")


def persist_desktop_ls_runtime(ls_address: str, csrf_token: str, project_id: str = "") -> Optional[str]:
    """Atomically persist active Sidecar Desktop LS credentials with 0600 permissions."""
    addr = (ls_address or "").strip()
    csrf = (csrf_token or "").strip()
    if not addr and not csrf and not (project_id or "").strip():
        return None
    out_path = get_desktop_ls_runtime_path()
    tmp_path = out_path + ".tmp"
    payload = {
        "ls_address": addr,
        "csrf_token": csrf,
        "project_id": (project_id or "").strip(),
        "updated_at": time.time(),
    }
    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with _RUNTIME_LOCK:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
                f.write("\n")
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, out_path)
        return out_path
    except Exception as exc:
        log.debug(f"[DesktopBridge] Failed to persist desktop LS runtime metadata: {exc}")
        return None
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _load_desktop_ls_runtime() -> Dict[str, Any]:
    candidates = [
        get_desktop_ls_runtime_path(),
        os.path.join(config.get_antigravity_desktop_home(), "sidecar_data", "feishu_ls_runtime.json"),
    ]
    for path in candidates:
        data = _load_json_safe(path)
        if isinstance(data, dict) and (data.get("ls_address") or data.get("csrf_token")):
            return data
    return {}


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
    if not addr or not csrf:
        rt = _load_desktop_ls_runtime()
        addr = addr or str(rt.get("ls_address") or "").strip()
        csrf = csrf or str(rt.get("csrf_token") or "").strip()
    return addr, csrf


def find_desktop_app_path() -> Optional[str]:
    """Locate the Antigravity Desktop GUI application bundle or executable."""
    explicit = os.environ.get("ANTIGRAVITY_DESKTOP_APP", "").strip()
    if explicit:
        exp = os.path.abspath(os.path.expanduser(explicit))
        if os.path.exists(exp):
            return exp

    if sys.platform == "darwin":
        home = os.path.expanduser("~")
        for cand in (
            "/Applications/Antigravity.app",
            os.path.join(home, "Applications", "Antigravity.app"),
        ):
            if os.path.exists(cand):
                return cand
        return None

    if sys.platform.startswith("linux"):
        found = shutil.which("antigravity")
        if found and os.path.isfile(found):
            return found
    return None


def is_desktop_app_running(timeout: float = 1.5) -> bool:
    """Detect whether the Antigravity Desktop GUI application process is currently running."""
    try:
        if sys.platform == "darwin":
            proc = subprocess.run(
                ["ps", "-axo", "comm,args"],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if proc.returncode != 0:
                return False
            for raw_line in (proc.stdout or "").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if "Antigravity.app/Contents/MacOS/" in line:
                    return True
                parts = line.split(None, 1)
                comm = os.path.basename(parts[0]) if parts else ""
                if comm == "Antigravity" and "Helper" not in line and "feishu-bot" not in line:
                    return True
            return False

        if sys.platform.startswith("linux"):
            proc = subprocess.run(
                ["ps", "-eo", "comm,args"],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if proc.returncode != 0:
                return False
            for raw_line in (proc.stdout or "").splitlines():
                line = raw_line.strip()
                if not line or "feishu-bot" in line or "language_server" in line:
                    continue
                parts = line.split(None, 1)
                comm = os.path.basename(parts[0]).lower() if parts else ""
                args_str = parts[1] if len(parts) > 1 else ""
                if comm == "antigravity" and "--type=" not in args_str:
                    return True
            return False
    except Exception as exc:
        log.debug(f"[DesktopBridge] Failed to detect desktop app process: {exc}")
    return False


def probe_desktop_ls_health(timeout: float = 0.35, *, check_app_process: bool = True) -> Dict[str, Any]:
    """Quick loopback TCP reachability check for Antigravity Desktop LS + GUI process status."""
    import socket

    addr, csrf = resolve_desktop_ls_credentials()
    sidecar_active = bool(os.environ.get("ANTIGRAVITY_EXECUTABLE_DATA_DIR", "").strip())
    result: Dict[str, Any] = {
        "online": False,
        "app_running": False,
        "ls_address": addr,
        "has_csrf": bool(csrf),
        "sidecar_active": sidecar_active,
    }
    if addr:
        clean = re.sub(r"^https?://", "", addr).split("/", 1)[0].strip()
        host, _, port_s = clean.rpartition(":")
        if port_s.isdigit():
            host = host.strip("[]") or "127.0.0.1"
            port = int(port_s)
            try:
                with socket.create_connection((host, port), timeout=timeout):
                    result["online"] = True
            except Exception:
                result["online"] = False

    if result["online"]:
        result["app_running"] = True
    elif check_app_process and config.is_desktop_flavor():
        result["app_running"] = is_desktop_app_running()
    return result


def launch_desktop_app(project_path: str = "", *, wait_ready_sec: float = 2.5) -> Dict[str, Any]:
    """Launch Antigravity Desktop GUI application when not running (or focus it if already active).

    Strictly active in Desktop flavor (`config.is_desktop_flavor()`).
    """
    if not config.is_desktop_flavor():
        return {
            "ok": False,
            "already_running": False,
            "started": False,
            "app_running": False,
            "ls_online": False,
            "app_path": "",
            "project_dir": "",
            "message": "",
            "reason": "仅在 Antigravity 桌面端模式下支持启动桌面端应用。",
        }

    valid_proj = ""
    raw_proj = (project_path or "").strip()
    if raw_proj and raw_proj not in ("默认", "Default"):
        cand_proj = os.path.abspath(os.path.expanduser(raw_proj))
        if os.path.isdir(cand_proj):
            valid_proj = cand_proj
            register_project_in_desktop(valid_proj)

    was_running = is_desktop_app_running()
    app_path = find_desktop_app_path()

    if sys.platform == "darwin":
        app_target = app_path if app_path else "Antigravity"
        cmd = ["open", "-a", app_target]
        if valid_proj:
            cmd.append(valid_proj)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "open -a Antigravity 启动失败").strip()[:240]
                return {
                    "ok": False,
                    "already_running": was_running,
                    "started": False,
                    "app_running": was_running,
                    "ls_online": False,
                    "app_path": app_target,
                    "project_dir": valid_proj,
                    "message": "",
                    "reason": f"启动桌面端 Antigravity 失败：{err}",
                }
        except Exception as exc:
            return {
                "ok": False,
                "already_running": was_running,
                "started": False,
                "app_running": was_running,
                "ls_online": False,
                "app_path": app_target,
                "project_dir": valid_proj,
                "message": "",
                "reason": f"启动桌面端 Antigravity 异常：{exc}",
            }
    elif sys.platform.startswith("linux"):
        if not app_path:
            return {
                "ok": False,
                "already_running": was_running,
                "started": False,
                "app_running": was_running,
                "ls_online": False,
                "app_path": "",
                "project_dir": valid_proj,
                "message": "",
                "reason": "未找到 Antigravity 桌面端可执行程序（可设置环境变量 `ANTIGRAVITY_DESKTOP_APP`）。",
            }
        cmd = [app_path] + ([valid_proj] if valid_proj else [])
        try:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as exc:
            return {
                "ok": False,
                "already_running": was_running,
                "started": False,
                "app_running": was_running,
                "ls_online": False,
                "app_path": app_path,
                "project_dir": valid_proj,
                "message": "",
                "reason": f"启动桌面端 Antigravity 异常：{exc}",
            }
    else:
        return {
            "ok": False,
            "already_running": was_running,
            "started": False,
            "app_running": was_running,
            "ls_online": False,
            "app_path": app_path or "",
            "project_dir": valid_proj,
            "message": "",
            "reason": f"当前宿主机平台（`{sys.platform}`）暂不支持一键启动桌面端 Antigravity。",
        }

    app_running = was_running
    ls_online = False
    deadline = time.monotonic() + max(0.0, float(wait_ready_sec or 0.0))
    if not was_running and wait_ready_sec > 0:
        while time.monotonic() < deadline:
            time.sleep(0.35)
            if not app_running:
                app_running = is_desktop_app_running(timeout=1.0)
            if app_running:
                ls_online = bool(probe_desktop_ls_health(timeout=0.25, check_app_process=False).get("online"))
                break
    else:
        app_running = is_desktop_app_running(timeout=1.0) or was_running
        ls_online = bool(probe_desktop_ls_health(timeout=0.25, check_app_process=False).get("online"))

    proj_suffix = f"（已打开工作区 `{os.path.basename(valid_proj) or valid_proj}`）" if valid_proj else ""
    if was_running:
        msg = f"Antigravity 桌面端已在运行中，已前置唤醒窗口{proj_suffix}。"
    elif ls_online:
        msg = f"已启动 Antigravity 桌面端并连接就绪{proj_suffix}。"
    elif app_running:
        msg = f"已启动 Antigravity 桌面端{proj_suffix}（后台服务初始化中，稍后点击刷新即可同步）。"
    else:
        msg = f"已下发 Antigravity 桌面端启动指令{proj_suffix}，正在拉起应用窗口。"

    log.info(f"[DesktopBridge] launch_desktop_app: was_running={was_running}, app_running={app_running}, ls_online={ls_online}, target={app_path or 'Antigravity'}")
    return {
        "ok": True,
        "already_running": was_running,
        "started": not was_running,
        "app_running": app_running,
        "ls_online": ls_online,
        "app_path": app_path or "Antigravity",
        "project_dir": valid_proj,
        "message": msg,
        "reason": "",
    }


def find_agentapi_bin() -> Optional[str]:
    """Locate `agentapi` CLI injected into Antigravity Desktop Sidecars."""
    explicit = os.environ.get("ANTIGRAVITY_AGENTAPI_BIN", "").strip()
    if explicit and os.path.exists(explicit):
        return explicit
    found = shutil.which("agentapi")
    if found:
        return found
    if sys.platform == "darwin":
        home = os.path.expanduser("~")
        for cand in (
            "/Applications/Antigravity.app/Contents/Resources/app/bin/agentapi",
            os.path.join(home, "Applications/Antigravity.app/Contents/Resources/app/bin/agentapi"),
        ):
            if os.path.exists(cand):
                return cand
    return None


def _load_json_safe(path: str) -> Optional[Any]:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return json.load(f)
    except Exception as exc:
        log.debug(f"[DesktopBridge] Failed to parse JSON from {path}: {exc}")
        return None


def _decode_file_uri(raw_uri: str) -> str:
    uri = (raw_uri or "").strip()
    if not uri:
        return ""
    if uri.startswith("file://"):
        parsed = urllib.parse.urlparse(uri)
        return urllib.parse.unquote(parsed.path or uri[7:])
    return uri


_RESOURCE_URI_KEYS = (
    "folderUri",
    "folder_uri",
    "uri",
    "path",
    "workspacePath",
    "workspace_path",
    "directoryUri",
    "directory_uri",
    "directoryPath",
    "directory_path",
    "workspaceFolderAbsoluteUri",
    "workspace_folder_absolute_uri",
    "rootPath",
    "root_path",
)


def _collect_uris_from_resource_dict(obj: Any, out: List[str], depth: int = 0) -> None:
    """Recursively extract folder URI/path strings from a ProjectResource entry (supports protobuf `oneof` wrappers like `gitFolder.folderUri`)."""
    if not isinstance(obj, dict) or depth > 3:
        return
    matched_here = False
    for rk in _RESOURCE_URI_KEYS:
        val = obj.get(rk)
        if isinstance(val, str) and val.strip():
            out.append(val.strip())
            matched_here = True
            break
    if matched_here:
        return
    for v in obj.values():
        if isinstance(v, dict):
            _collect_uris_from_resource_dict(v, out, depth + 1)
        elif isinstance(v, list):
            for sub in v:
                if isinstance(sub, dict):
                    _collect_uris_from_resource_dict(sub, out, depth + 1)


def _extract_project_paths_from_entry(item: Any) -> List[str]:
    """Extract normalized folder paths from Antigravity 2.0 `projectResources.resources[]` (including nested `gitFolder.folderUri`) or legacy keys."""
    if not isinstance(item, dict):
        return []
    raw_uris: List[str] = []

    # 1. Official Antigravity 2.0 schema: ~/.gemini/config/projects/<uuid>.json
    #    e.g. projectResources.resources[].gitFolder.folderUri / localFolder.folderUri / folderUri
    pr = item.get("projectResources")
    if not isinstance(pr, dict):
        pr = item.get("project_resources")
    if isinstance(pr, dict):
        resources = pr.get("resources")
        if isinstance(resources, list):
            for res in resources:
                _collect_uris_from_resource_dict(res, raw_uris)

    # 2. Legacy / flat schema keys
    for fk in _RESOURCE_URI_KEYS:
        val = item.get(fk)
        if isinstance(val, str) and val.strip():
            raw_uris.append(val.strip())

    paths: List[str] = []
    for raw in raw_uris:
        decoded = _decode_file_uri(raw)
        if not decoded:
            continue
        abs_p = os.path.abspath(os.path.expanduser(decoded))
        if abs_p not in paths:
            paths.append(abs_p)
    return paths


def list_desktop_projects() -> List[Dict[str, Any]]:
    """Discover projects registered in Antigravity Desktop (`~/.gemini/config/projects/*.json`, `projects.json`, `workspaces.json`)."""
    desktop_home = config.get_antigravity_desktop_home()
    config_dir = config.get_antigravity_config_dir()
    found: List[Dict[str, Any]] = []
    seen_real: set[str] = set()

    def _collect_item(item: Any, source_file: str = "") -> None:
        if not isinstance(item, dict):
            return
        pid = str(item.get("id") or item.get("projectId") or "").strip()
        for p_path in _extract_project_paths_from_entry(item):
            if not os.path.isdir(p_path):
                continue
            real_p = os.path.realpath(p_path)
            if real_p in seen_real:
                continue
            seen_real.add(real_p)
            name = str(item.get("name") or item.get("displayName") or os.path.basename(p_path) or p_path).strip()
            found.append({
                "id": pid,
                "name": name,
                "path": p_path,
                "real_path": real_p,
                "source_file": source_file,
            })

    # 1. Official Antigravity 2.0 per-project JSON files: ~/.gemini/config/projects/<uuid>.json
    cfg_projects_dir = os.path.join(config_dir, "projects")
    if os.path.isdir(cfg_projects_dir):
        try:
            for entry in sorted(os.listdir(cfg_projects_dir)):
                if not entry.endswith(".json"):
                    continue
                fp = os.path.join(cfg_projects_dir, entry)
                pdata = _load_json_safe(fp)
                if isinstance(pdata, dict):
                    _collect_item(pdata, source_file=fp)
        except Exception:
            pass

    # 2. Legacy / desktop home registry files
    for fname in ("projects.json", "workspaces.json"):
        fp = os.path.join(desktop_home, fname)
        pdata = _load_json_safe(fp)
        if isinstance(pdata, dict):
            items = pdata.get("projects") if isinstance(pdata.get("projects"), list) else (
                pdata.get("workspaces") if isinstance(pdata.get("workspaces"), list) else list(pdata.values())
            )
        elif isinstance(pdata, list):
            items = pdata
        else:
            items = []
        for it in items:
            _collect_item(it, source_file=fp)

    return found


_COMMON_CODE_ROOT_NAMES = (
    "github",
    "GitHub",
    "Projects",
    "projects",
    "workspace",
    "Workspace",
    "code",
    "Code",
    "dev",
    "src",
)

_PROJECT_MARKER_NAMES = (
    ".git",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "Cargo.toml",
    "go.mod",
    "CMakeLists.txt",
    "Makefile",
    "pom.xml",
    "build.gradle",
    "pubspec.yaml",
    "platformio.ini",
    "README.md",
)

_NOISE_HOME_SUBDIRS = frozenset({
    "Desktop",
    "Downloads",
    "Documents",
    "Movies",
    "Music",
    "Pictures",
    "Public",
    "Library",
    "Applications",
})

_IGNORED_SCAN_DIR_NAMES = frozenset({
    "venv",
    ".venv",
    "node_modules",
    "__pycache__",
    "downloads",
    "logs",
    "backups",
})


def _path_identity_key(path: str) -> Any:
    """Return a filesystem-level unique key (dev, inode) so case-insensitive APFS aliases
    (e.g. `~/github` vs `~/GitHub`) and symlinks are reliably deduplicated."""
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino)
    except Exception:
        return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(path))))


def _is_noise_workspace_path(path: str) -> bool:
    if not path or not os.path.isdir(path):
        return True
    try:
        real_p = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
        home_real = os.path.realpath(os.path.expanduser("~"))
    except Exception:
        return True
    if real_p in ("/", home_real):
        return True
    if os.path.dirname(real_p) == home_real and os.path.basename(real_p) in _NOISE_HOME_SUBDIRS:
        return True
    if real_p.startswith(home_real + "/"):
        return False
    blocked_prefixes = (
        "/tmp",
        "/private/tmp",
        "/var/folders",
        "/private/var/folders",
        "/System",
        "/Applications",
        "/Library",
        "/usr",
        "/etc",
        "/opt",
        "/proc",
        "/sys",
    )
    for pref in blocked_prefixes:
        if real_p == pref or real_p.startswith(pref + "/"):
            return True
    return False


def _looks_like_code_project(path: str) -> bool:
    if not path or not os.path.isdir(path):
        return False
    for marker in _PROJECT_MARKER_NAMES:
        if os.path.exists(os.path.join(path, marker)):
            return True
    try:
        for entry in os.listdir(path):
            if entry.endswith((".xcodeproj", ".xcworkspace", ".sln")):
                return True
    except Exception:
        pass
    return False


def get_desktop_scratch_dir() -> str:
    """Return Antigravity 2.0 Desktop's official default scratch/project root (`~/.gemini/antigravity/scratch`)."""
    return os.path.join(config.get_antigravity_desktop_home(), "scratch")


def _get_desktop_app_storage_path() -> str:
    override = os.getenv("ANTIGRAVITY_APP_STORAGE_PATH", "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Antigravity/app_storage.json")
    return os.path.expanduser("~/.config/Antigravity/app_storage.json")


def get_desktop_active_project_path() -> str:
    """Return the local directory path of the currently selected Antigravity Desktop project, if any."""
    if not config.is_desktop_flavor():
        return ""
    storage = _load_json_safe(_get_desktop_app_storage_path())
    if not isinstance(storage, dict):
        return ""
    selected_id = str(storage.get("new-convo-last-selected-project") or "").strip()
    if not selected_id or selected_id in ("outside-of-project", "default-cli-project"):
        return ""
    for dp in list_desktop_projects():
        if dp.get("id") == selected_id and dp.get("path") and os.path.isdir(dp["path"]):
            return dp["path"]
    return ""


def resolve_default_desktop_workspace_root(workspace_root: Optional[str] = None) -> str:
    """Resolve the default project root directory for Desktop mode.

    Priority:
      1. Explicit user-configured `workspace_root` (session override)
      2. Explicit `WORKSPACE_ROOT` environment variable
      3. Antigravity 2.0 Desktop's official project/scratch directory (`~/.gemini/antigravity/scratch`)
         so projects created in Feishu and Desktop live in the exact same directory.
      4. Fallback to common code directory (`~/github`, `~/Projects`, ...) or `config.WORKSPACE_ROOT`.
    """
    if workspace_root and str(workspace_root).strip():
        cand = os.path.abspath(os.path.expanduser(str(workspace_root).strip()))
        if os.path.isdir(cand):
            return cand
    env_ws = os.getenv("WORKSPACE_ROOT", "").strip()
    if env_ws:
        cand = os.path.abspath(os.path.expanduser(env_ws))
        if os.path.isdir(cand):
            return cand
    if config.is_desktop_flavor():
        scratch_dir = get_desktop_scratch_dir()
        desktop_home = config.get_antigravity_desktop_home()
        if os.path.isdir(scratch_dir) or os.path.isdir(desktop_home):
            return scratch_dir
        home_dir = os.path.abspath(os.path.expanduser("~"))
        for name in _COMMON_CODE_ROOT_NAMES:
            cand = os.path.join(home_dir, name)
            if os.path.isdir(cand):
                return cand
    return os.path.abspath(os.path.expanduser(config.WORKSPACE_ROOT))


def discover_desktop_candidate_projects(
    exclude_real_paths: Optional[set] = None,
    workspace_root: Optional[str] = None,
    limit: int = 48,
) -> List[Dict[str, Any]]:
    """Discover unregistered high-signal local projects for one-click import into Antigravity Desktop.

    Strictly active in Desktop flavor (`config.is_desktop_flavor()`); CLI mode always returns `[]`.
    Sources (in priority order):
      0. Projects inside Antigravity Desktop's official scratch/project root (`~/.gemini/antigravity/scratch/*`)
      1. Recent concrete workspaces in `~/.gemini/antigravity/conversation_summaries.db`
      2. Code repositories inside clean code roots (non-home `workspace_root`, `~/github`, `~/Projects`, etc.)
         NEVER scans `~` directly, so `Desktop`/`Downloads`/`Documents` are excluded.
    """
    if not config.is_desktop_flavor():
        return []

    import sqlite3

    excluded = set(exclude_real_paths or ())
    seen_real: set[str] = set(excluded)
    seen_ids: set[Any] = {_path_identity_key(p) for p in excluded if p}
    candidates: List[Dict[str, Any]] = []

    # 0. Antigravity Desktop default scratch/project root subdirectories (~/.gemini/antigravity/scratch/*)
    scratch_dir = get_desktop_scratch_dir()
    if os.path.isdir(scratch_dir):
        scratch_entries: List[Tuple[float, Dict[str, Any]]] = []
        try:
            for entry in os.listdir(scratch_dir):
                if entry.startswith(".") or entry in _IGNORED_SCAN_DIR_NAMES:
                    continue
                full_p = os.path.join(scratch_dir, entry)
                if not os.path.isdir(full_p):
                    continue
                real_p = os.path.realpath(full_p)
                pid_key = _path_identity_key(full_p)
                if real_p in seen_real or pid_key in seen_ids:
                    continue
                seen_real.add(real_p)
                seen_ids.add(pid_key)
                try:
                    mtime = os.path.getmtime(full_p)
                except Exception:
                    mtime = 0.0
                scratch_entries.append((
                    mtime,
                    {
                        "name": entry,
                        "path": full_p,
                        "real_path": real_p,
                        "source": "desktop_scratch",
                    },
                ))
        except Exception:
            pass
        scratch_entries.sort(key=lambda item: (-item[0], item[1]["name"].lower()))
        for _, info in scratch_entries:
            candidates.append(info)
            if len(candidates) >= limit:
                return candidates

    # 1. Recent concrete workspaces from Antigravity Desktop conversation_summaries.db
    db_path = os.path.join(config.get_antigravity_desktop_home(), "conversation_summaries.db")
    if os.path.isfile(db_path):
        conn = None
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
            cur = conn.execute(
                "SELECT workspace_uris FROM conversation_summaries "
                "WHERE workspace_uris IS NOT NULL AND workspace_uris != '' "
                "ORDER BY last_modified_time DESC LIMIT 60"
            )
            for (raw_uris,) in cur.fetchall():
                if not raw_uris:
                    continue
                uri_list: List[str] = []
                if isinstance(raw_uris, str):
                    s = raw_uris.strip()
                    if s.startswith("["):
                        try:
                            parsed = json.loads(s)
                            if isinstance(parsed, list):
                                uri_list = [str(x) for x in parsed if x]
                        except Exception:
                            uri_list = [s]
                    else:
                        uri_list = [s]
                for u in uri_list:
                    decoded = _decode_file_uri(u)
                    if not decoded:
                        continue
                    abs_p = os.path.abspath(os.path.expanduser(decoded))
                    if _is_noise_workspace_path(abs_p):
                        continue
                    real_p = os.path.realpath(abs_p)
                    pid_key = _path_identity_key(abs_p)
                    if real_p in seen_real or pid_key in seen_ids:
                        continue
                    seen_real.add(real_p)
                    seen_ids.add(pid_key)
                    candidates.append({
                        "name": os.path.basename(abs_p) or abs_p,
                        "path": abs_p,
                        "real_path": real_p,
                        "source": "desktop_history",
                    })
                    if len(candidates) >= limit:
                        return candidates
        except Exception as exc:
            log.debug(f"[DesktopBridge] Failed to read desktop conversation workspaces: {exc}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    # 2. Local code repositories under clean code roots (never scan `~` directly)
    home_dir = os.path.abspath(os.path.expanduser("~"))
    home_real = os.path.realpath(home_dir)
    home_id = _path_identity_key(home_dir)
    code_roots: List[str] = []
    seen_roots: set[Any] = set()

    def _add_code_root(r: str) -> None:
        if not r:
            return
        abs_r = os.path.abspath(os.path.expanduser(r))
        if not os.path.isdir(abs_r):
            return
        real_r = os.path.realpath(abs_r)
        rid = _path_identity_key(abs_r)
        if real_r in ("/", home_real) or rid == home_id or rid in seen_roots:
            return
        seen_roots.add(rid)
        code_roots.append(abs_r)

    if workspace_root:
        _add_code_root(str(workspace_root))
    for sub in _COMMON_CODE_ROOT_NAMES:
        _add_code_root(os.path.join(home_dir, sub))

    repo_entries: List[Tuple[float, Dict[str, Any]]] = []
    for root_dir in code_roots:
        try:
            names = os.listdir(root_dir)
        except Exception:
            continue
        for entry in names:
            if entry.startswith(".") or entry in _IGNORED_SCAN_DIR_NAMES:
                continue
            full_p = os.path.join(root_dir, entry)
            if not os.path.isdir(full_p) or _is_noise_workspace_path(full_p):
                continue
            if not _looks_like_code_project(full_p):
                continue
            real_p = os.path.realpath(full_p)
            pid_key = _path_identity_key(full_p)
            if real_p in seen_real or pid_key in seen_ids:
                continue
            seen_real.add(real_p)
            seen_ids.add(pid_key)
            try:
                mtime = os.path.getmtime(full_p)
            except Exception:
                mtime = 0.0
            repo_entries.append((
                mtime,
                {
                    "name": entry,
                    "path": full_p,
                    "real_path": real_p,
                    "source": "local_repo",
                },
            ))

    repo_entries.sort(key=lambda item: (-item[0], item[1]["name"].lower()))
    for _, info in repo_entries:
        candidates.append(info)
        if len(candidates) >= limit:
            break

    return candidates


def register_project_in_desktop(project_path: str, name: str = "") -> Dict[str, Any]:
    """Idempotently register a local project directory into Antigravity 2.0 Desktop (`~/.gemini/config/projects/<uuid>.json`).

    Strictly active only in Desktop flavor (`config.is_desktop_flavor()`); CLI mode is untouched.
    """
    if not config.is_desktop_flavor():
        return {"ok": False, "skipped": True, "reason": "cli_flavor"}

    raw_p = (project_path or "").strip()
    if not raw_p or raw_p in ("默认", "Default", "/"):
        return {"ok": False, "skipped": True, "reason": "invalid_path"}
    abs_p = os.path.abspath(os.path.expanduser(raw_p))
    if not os.path.isdir(abs_p):
        return {"ok": False, "skipped": False, "reason": f"目录不存在：{abs_p}"}
    real_p = os.path.realpath(abs_p)

    # Check if already registered in Desktop (idempotent)
    for existing in list_desktop_projects():
        if existing.get("real_path") == real_p:
            return {
                "ok": True,
                "created": False,
                "id": existing.get("id") or "",
                "name": existing.get("name") or os.path.basename(abs_p),
                "path": existing.get("path") or abs_p,
                "file": existing.get("source_file") or "",
            }

    import tempfile
    import uuid

    proj_id = str(uuid.uuid4())
    proj_name = (name or os.path.basename(abs_p) or "Project").strip()
    folder_uri = "file://" + urllib.parse.quote(abs_p, safe="/")
    payload = {
        "id": proj_id,
        "name": proj_name,
        "projectResources": {
            "resources": [
                {
                    "gitFolder": {
                        "folderUri": folder_uri,
                    }
                }
            ]
        },
        "permissionGrants": {
            "v2Migrated": True,
        },
    }

    projects_dir = os.path.join(config.get_antigravity_config_dir(), "projects")
    out_path = os.path.join(projects_dir, f"{proj_id}.json")
    try:
        os.makedirs(projects_dir, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".proj_", suffix=".json", dir=projects_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, out_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        log.info(f"[DesktopBridge] Registered Feishu project into Antigravity Desktop: {proj_name} ({proj_id}) -> {abs_p}")
        return {
            "ok": True,
            "created": True,
            "id": proj_id,
            "name": proj_name,
            "path": abs_p,
            "file": out_path,
        }
    except Exception as exc:
        log.warning(f"[DesktopBridge] Failed to register project in Desktop ({abs_p}): {exc}")
        return {"ok": False, "created": False, "reason": str(exc)}


def sync_desktop_handoff_on_project_switch(session_data: Dict[str, Any], new_project_path: str) -> bool:
    """Clear stale `desktop_handoff` binding if user switched `/project` to a different workspace.
    Returns True if a cross-project desktop binding was automatically unlinked."""
    if not isinstance(session_data, dict):
        return False
    link = session_data.get("desktop_handoff")
    if not isinstance(link, dict) or not link:
        return False
    old_dir = str(link.get("project_dir") or "").strip()
    new_dir = str(new_project_path or "").strip()
    if not old_dir or not new_dir or new_dir in ("默认", "Default"):
        return False
    try:
        old_real = os.path.realpath(os.path.abspath(os.path.expanduser(old_dir)))
        new_real = os.path.realpath(os.path.abspath(os.path.expanduser(new_dir)))
    except Exception:
        old_real, new_real = old_dir, new_dir
    if old_real != new_real:
        session_data.pop("desktop_handoff", None)
        return True
    return False


def open_project_in_desktop_app(project_path: str) -> Tuple[bool, str]:
    """Ensure project is registered in Antigravity Desktop and open it inside macOS Antigravity.app."""
    if not config.is_desktop_flavor():
        return False, "仅在 Antigravity 桌面端模式下支持在桌面端打开项目。"
    target = os.path.abspath(os.path.expanduser((project_path or "").strip()))
    if not target or not os.path.isdir(target):
        return False, f"项目目录不存在：`{target}`"
    # Ensure it appears in Antigravity Desktop project list
    register_project_in_desktop(target)
    if sys.platform != "darwin":
        return False, f"已同步注册项目配置；当前宿主机非 macOS（`{sys.platform}`），无法调用 `open -a Antigravity`。"
    try:
        proc = subprocess.run(
            ["open", "-a", "Antigravity", target],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if proc.returncode == 0:
            return True, f"已在 Antigravity 桌面端打开并同步：`{os.path.basename(target) or target}`"
        err = (proc.stderr or proc.stdout or "open 命令失败").strip()[:200]
        return False, f"在桌面端打开失败：{err}"
    except Exception as exc:
        return False, f"在桌面端打开异常：{exc}"


def resolve_desktop_project_id(project_dir: str = "") -> str:
    """Best-effort resolution from physical workspace path to Antigravity Desktop `projectId`."""
    target_real = os.path.realpath(os.path.abspath(project_dir)) if project_dir and os.path.isdir(project_dir) else ""
    config_dir = config.get_antigravity_config_dir()

    # 1. Inspect local desktop project registry files (official ~/.gemini/config/projects/*.json + legacy)
    if target_real:
        for dp in list_desktop_projects():
            if dp.get("real_path") == target_real and dp.get("id"):
                return str(dp["id"]).strip()

    # 2. Inspect `~/.gemini/config/config.json` sidecar projectId entries (only fallback when target_real unspecified)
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

    # 3. Environment variable / runtime metadata fallback
    rt_pid = str(_load_desktop_ls_runtime().get("project_id") or "").strip()
    env_pid = (
        os.environ.get("FEISHU_DESKTOP_PROJECT_ID", "").strip()
        or os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
        or rt_pid
    )
    if env_pid:
        return env_pid
    return fallback_pid if not target_real else ""


def _normalize_epoch_seconds(raw_ts: Any) -> float:
    """Normalize numeric (sec/ms) or ISO timestamp values into epoch seconds."""
    if isinstance(raw_ts, (int, float)):
        val = float(raw_ts)
        if val > 1e12:
            val /= 1000.0
        return val
    if isinstance(raw_ts, str) and raw_ts.strip():
        s = raw_ts.strip()
        try:
            num = float(s)
            return num / 1000.0 if num > 1e12 else num
        except ValueError:
            pass
        try:
            from datetime import datetime
            return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        except Exception:
            return 0.0
    return 0.0


def _read_recent_transcript_turns(
    transcript_path: str,
    *,
    since_ts: float = 0.0,
    max_turns: int = 6,
    since_offset: int = 0,
    return_meta: bool = False,
    max_chars_per_turn: int = 600,
) -> Any:
    """Extract compact (role, text, ts) turns from a transcript.jsonl file.

    Supports incremental byte-offset reading when `since_offset > 0` to avoid O(N) re-parsing
    and 256KB tail truncation. Preserves list return unless `return_meta=True`.
    """
    empty_meta = {"turns": [], "new_offset": since_offset}
    if not transcript_path or not os.path.isfile(transcript_path):
        return empty_meta if return_meta else []
    try:
        fsize = os.path.getsize(transcript_path)
        sought_mid_file = False
        read_start = 0
        if since_offset > 0 and fsize >= since_offset:
            read_start = since_offset
        elif fsize > 262144:
            read_start = fsize - 262144
            sought_mid_file = True

        with open(transcript_path, "rb") as bf:
            if read_start > 0:
                bf.seek(read_start)
            raw_bytes = bf.read()
            new_offset = read_start + len(raw_bytes)
        raw_lines = raw_bytes.decode("utf-8", errors="ignore").splitlines()
        if sought_mid_file and raw_lines:
            # Drop potentially partial leading line when seeking arbitrarily into large log tail
            raw_lines = raw_lines[1:]
    except Exception as exc:
        log.debug(f"[DesktopBridge] Failed to read transcript {transcript_path}: {exc}")
        return empty_meta if return_meta else []

    norm_since = _normalize_epoch_seconds(since_ts) if since_ts else 0.0
    using_offset = since_offset > 0 and read_start == since_offset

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
        raw_role = str(obj.get("role") or "").lower()
        if ev_type in ("USER_INPUT", "PLANNER_RESPONSE", "FINAL_RESPONSE"):
            role = "user" if ev_type == "USER_INPUT" else "assistant"
        elif raw_role in ("user", "assistant", "model"):
            role = "user" if raw_role == "user" else "assistant"
        else:
            continue
        content = str(obj.get("content") or obj.get("text") or "").strip()
        if not content:
            continue
        ts_val = _normalize_epoch_seconds(obj.get("timestamp") or obj.get("ts") or obj.get("created_at"))
        if norm_since > 0:
            if ts_val > 0 and ts_val <= norm_since:
                continue
            if ts_val <= 0 and not using_offset:
                continue
        clean = re.sub(r"\s+", " ", content).strip()
        turns.append({"role": role, "text": clean[:max(100, int(max_chars_per_turn))], "ts": ts_val})

    selected = turns[-max_turns:]
    if return_meta:
        return {"turns": selected, "new_offset": new_offset}
    return selected


def get_desktop_transcript_path(conv_id: str) -> str:
    return os.path.join(
        config.get_antigravity_desktop_home(),
        "brain",
        conv_id,
        ".system_generated",
        "logs",
        "transcript.jsonl",
    )


def get_desktop_best_transcript_path(conv_id: str) -> str:
    """Prefer untruncated `transcript_full.jsonl` for a Desktop conversation, falling back to `transcript.jsonl`."""
    base_dir = os.path.join(
        config.get_antigravity_desktop_home(),
        "brain",
        conv_id,
        ".system_generated",
        "logs",
    )
    full_tp = os.path.join(base_dir, "transcript_full.jsonl")
    if os.path.isfile(full_tp):
        return full_tp
    return os.path.join(base_dir, "transcript.jsonl")


def _post_conversation_service(
    addr: str,
    csrf: str,
    method: str,
    data: bytes,
    *,
    timeout: float = 8.0,
) -> Tuple[Optional[Dict[str, Any]], Optional[Exception]]:
    if addr.startswith(("http://", "https://")):
        urls = [f"{addr.rstrip('/')}/product.v1.ConversationService/{method}"]
    else:
        urls = [
            f"http://{addr}/product.v1.ConversationService/{method}",
            f"https://{addr}/product.v1.ConversationService/{method}",
        ]
    last_exc: Optional[Exception] = None
    for url in urls:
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
            if url.startswith("https://"):
                ctx = ssl._create_unverified_context()
                try:
                    resp_ctx = urllib.request.urlopen(req, context=ctx, timeout=timeout)
                except TypeError:
                    resp_ctx = urllib.request.urlopen(req, timeout=timeout)
            else:
                resp_ctx = urllib.request.urlopen(req, timeout=timeout)
            with resp_ctx as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            parsed = json.loads(raw) if raw else {}
            return (parsed if isinstance(parsed, dict) else {}), None
        except Exception as exc:
            last_exc = exc
            continue
    return None, last_exc


def _call_conversation_service(method: str, payload: Dict[str, Any], *, timeout: float = 8.0) -> Optional[Dict[str, Any]]:
    addr, csrf = resolve_desktop_ls_credentials()
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_exc: Optional[Exception] = None

    if addr and csrf:
        res, last_exc = _post_conversation_service(addr, csrf, method, data, timeout=timeout)
        if res is not None:
            return res

    # Fallback when persisted runtime port became stale after Desktop restart (no explicit env override)
    has_explicit_env = bool(
        os.environ.get("FEISHU_DESKTOP_LS_ADDRESS", "").strip()
        or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    )
    if not has_explicit_env and config.is_desktop_flavor():
        try:
            from utils.quota import _get_csrf_tokens, discover_lsp_candidates
            live_tokens = _get_csrf_tokens()
            if csrf and csrf not in live_tokens:
                live_tokens.append(csrf)
            for cand in discover_lsp_candidates()[:5]:
                c_addr = f"127.0.0.1:{cand['port']}"
                if addr and c_addr == re.sub(r"^https?://", "", addr).split("/", 1)[0].strip():
                    continue
                for tok in live_tokens[:2]:
                    res, exc = _post_conversation_service(c_addr, tok, method, data, timeout=min(timeout, 3.0))
                    if res is not None:
                        persist_desktop_ls_runtime(c_addr, tok)
                        return res
                    last_exc = exc
        except Exception:
            pass

    if last_exc is not None:
        log.warning(f"[DesktopBridge] ConversationService/{method} failed: {last_exc}")
    return None


def _clean_handoff_turn_text(role: str, text: str) -> str:
    """Strip internal Feishu bot system wrappers from user turns so Desktop AI sees clean dialogue."""
    s = (text or "").strip()
    if not s:
        return ""
    if role == "user":
        for marker in ("[User's Message:]", "[User's Message]"):
            if marker in s:
                s = s.split(marker, 1)[1].strip()
                break
        if s.startswith("[S1 ") or s.startswith("[System Active Project Context]"):
            lines = [ln for ln in s.splitlines() if not ln.strip().startswith(("[S1 ", "[Feishu File Rule:", "[TASK_PLAN Rule:", "[Memory Guard:", "[Recalled Episodic Memory", "[User's Relevant Notes", "  - ⛔", "  - [20", "- github令牌"))]
            cleaned = "\n".join(lines).strip()
            if cleaned:
                s = cleaned
    return s


def build_feishu_handoff_prompt(
    chat_id: str,
    session_data: Dict[str, Any],
    extra_instruction: str = "",
) -> str:
    """Build a rich, seamless handoff prompt for Antigravity Desktop with memory capsule, preferences, and recent turns."""
    proj = str(session_data.get("project") or "默认").strip()
    valid_proj = proj if (proj not in ("默认", "Default", "") and os.path.isdir(proj)) else config.BASE_DIR
    cli_conv_id = str(session_data.get("conversation") or "").strip()
    model_name = str(session_data.get("model") or config.DEFAULT_MODEL)

    # Resolve best transcript path (prefer transcript_full.jsonl for untruncated replies)
    cli_transcript = ""
    if cli_conv_id:
        search_homes: List[str] = []
        for h in (config.get_antigravity_home(), config.get_antigravity_desktop_home()):
            if h and h not in search_homes:
                search_homes.append(h)
        for home in search_homes:
            for fname in ("transcript_full.jsonl", "transcript.jsonl"):
                cand = os.path.join(home, "brain", cli_conv_id, ".system_generated", "logs", fname)
                if os.path.isfile(cand):
                    cli_transcript = cand
                    break
            if cli_transcript:
                break
        if not cli_transcript:
            compact_tp = config.get_transcript_path(cli_conv_id)
            if compact_tp and os.path.isfile(compact_tp):
                cli_transcript = compact_tp

    lines = [
        "[Feishu -> Antigravity Desktop 无缝续接上下文]",
        f"- 来源飞书会话: `{chat_id}`",
        f"- 目标工作区目录: `{valid_proj}`",
        f"- 飞书侧模型: `{model_name}`",
    ]
    if cli_conv_id:
        lines.append(f"- 飞书侧原会话 ID: `{cli_conv_id}`")
    if cli_transcript:
        lines.append(f"- 飞书完整历史日志（需要追溯更早细节时可直接读取）: `{cli_transcript}`")

    # 1. User long-term preferences (/memory)
    memories = session_data.get("memories")
    if isinstance(memories, list) and memories:
        safe_mems = [str(m).strip() for m in memories if str(m).strip()][:12]
        if safe_mems:
            lines.append("")
            lines.append("【用户长期偏好】")
            for m in safe_mems:
                lines.append(f"- {m[:160]}")

    # 2. Project long-horizon memory capsule (PROJECT_STATE.md: goal, facts, dead ends, decisions, recent tasks)
    capsule_md = ""
    try:
        from agent_memory.store import read_project_capsule
        capsule_md = (read_project_capsule(valid_proj) or "").strip()
    except Exception as exc:
        log.debug(f"[DesktopBridge] Failed reading project memory capsule for handoff: {exc}")
    if capsule_md:
        lines.append("")
        lines.append("【项目长效记忆与任务进展】")
        if len(capsule_md) > 3500:
            lines.append(capsule_md[:3500] + "\n...（完整胶囊见工作区记忆库）")
        else:
            lines.append(capsule_md)

    # 3. Recent full dialogue turns (up to 10 turns, 800 chars each)
    cli_turns = (
        _read_recent_transcript_turns(cli_transcript, max_turns=10, max_chars_per_turn=1200)
        if cli_transcript
        else []
    )
    if cli_turns:
        lines.append("")
        lines.append(f"【飞书近期完整对话记录（最近 {len(cli_turns)} 条）】")
        for idx, t in enumerate(cli_turns, 1):
            role = str(t.get("role") or "assistant")
            tag = "用户" if role == "user" else "助手"
            body = _clean_handoff_turn_text(role, str(t.get("text") or ""))
            if not body:
                continue
            if len(body) > 800:
                body = body[:800] + "…（已截断）"
            lines.append(f"{idx}. [{tag}] {body}")
    else:
        last_q = str(session_data.get("last_user_query") or "").strip()
        last_a = str(session_data.get("last_ai_summary") or "").strip()
        if last_q or last_a:
            lines.append("")
            lines.append("【飞书最近一轮对话】")
            if last_q:
                lines.append(f"- [用户] {last_q[:600]}")
            if last_a:
                lines.append(f"- [助手] {last_a[:1200]}")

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
        lines.extend([
            "",
            "请完整承接上述飞书对话历史、项目记忆与当前任务进度（不要重复已完成的探查），先用 2~3 句话确认你已了解上下文与当前状态，然后等待用户指示或继续推进。",
        ])

    full_prompt = "\n".join(lines)
    if len(full_prompt) > 12000:
        handoff_hint = os.path.join(valid_proj, ".agents", "feishu_handoff.md")
        full_prompt = full_prompt[:11600] + f"\n\n...（完整未截断上下文已保存在 `{handoff_hint}`，可按需读取）"
    return full_prompt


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
    except Exception as exc:
        log.debug(f"[DesktopBridge] snapshot brain mtimes failed: {exc}")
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
    prev_proj = str(link.get("project_dir") or "").strip()
    same_proj = bool(prev_proj and os.path.realpath(prev_proj) == os.path.realpath(valid_proj))
    final_conv_id = desktop_conv_id or (link.get("desktop_conv_id", "") if same_proj else "")
    conv_changed = bool(final_conv_id != link.get("desktop_conv_id", ""))
    tp = get_desktop_transcript_path(final_conv_id) if final_conv_id else ""
    init_offset = os.path.getsize(tp) if (tp and os.path.isfile(tp) and conv_changed) else int(link.get("last_pulled_offset") or 0) if same_proj and not conv_changed else 0
    link.update({
        "desktop_conv_id": final_conv_id,
        "project_id": project_id,
        "project_dir": valid_proj,
        "handed_off_at": now_ts,
        "last_pulled_ts": now_ts,
        "last_pulled_offset": init_offset,
        "last_pulled_path": tp,
        "last_pulled_summary": "" if conv_changed else str(link.get("last_pulled_summary") or ""),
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
    max_turns: int = 10,
) -> Dict[str, Any]:
    """Pull latest Desktop conversation progress back into Feishu's `_relay_handoff_context`."""
    link = session_data.get("desktop_handoff") if isinstance(session_data.get("desktop_handoff"), dict) else {}
    desktop_conv_id = str(link.get("desktop_conv_id") or "").strip()
    last_pulled_ts = _normalize_epoch_seconds(link.get("last_pulled_ts") or 0.0)
    last_summary = str(link.get("last_pulled_summary") or "").strip()

    if not desktop_conv_id and not only_if_newer:
        desktop_conv_id = _discover_latest_desktop_conversation(since_ts=0.0)
    if not desktop_conv_id:
        return {"ok": False, "has_updates": False, "reason": "未找到关联的 Antigravity 桌面端会话"}

    tp = get_desktop_best_transcript_path(desktop_conv_id)
    tp_exists = os.path.isfile(tp)
    tp_mtime = os.path.getmtime(tp) if tp_exists else 0.0
    tp_size = os.path.getsize(tp) if tp_exists else 0
    prev_offset = int(link.get("last_pulled_offset") or 0) if link.get("last_pulled_path") == tp else 0

    cs_info = _call_conversation_service("GetConversation", {"conversationId": desktop_conv_id})
    cs_state = cs_info.get("state") if isinstance(cs_info, dict) and isinstance(cs_info.get("state"), dict) else {}
    cs_summary = str(cs_state.get("summary") or "").strip()
    cs_run_state = str(cs_state.get("runState") or "").strip()
    summary_changed = bool(cs_summary and cs_summary != last_summary)

    if only_if_newer and tp_mtime <= last_pulled_ts and tp_size <= prev_offset and not summary_changed:
        return {"ok": True, "has_updates": False, "desktop_conv_id": desktop_conv_id}

    meta = _read_recent_transcript_turns(
        tp,
        since_ts=last_pulled_ts if only_if_newer else 0.0,
        max_turns=max_turns,
        since_offset=prev_offset if only_if_newer else 0,
        return_meta=True,
        max_chars_per_turn=1000,
    )
    turns = meta["turns"]
    new_offset = int(meta.get("new_offset") or tp_size)

    if only_if_newer and not turns and not summary_changed:
        return {"ok": True, "has_updates": False, "desktop_conv_id": desktop_conv_id}

    if not turns and not cs_summary:
        return {
            "ok": False,
            "has_updates": False,
            "desktop_conv_id": desktop_conv_id,
            "reason": "桌面端会话暂无新增对话记录",
        }

    block_lines = [
        "[Antigravity Desktop -> Feishu 无缝拉回上下文]",
        f"- 桌面端会话 ID: `{desktop_conv_id}`",
    ]
    if tp_exists:
        block_lines.append(f"- 桌面端完整历史日志（需要追溯更早细节时可直接读取）: `{tp}`")
    if cs_run_state:
        block_lines.append(f"- 桌面端运行状态: `{cs_run_state}`")
    if cs_summary:
        block_lines.append(f"- 桌面端摘要: {cs_summary[:600]}")
    if turns:
        block_lines.append(f"- 桌面端近期对话记录（最近 {len(turns)} 条）:")
        for idx, t in enumerate(turns, 1):
            tag = "用户" if t["role"] == "user" else "桌面端AI"
            body = str(t.get("text") or "").strip()
            if len(body) > 800:
                body = body[:800] + "…（已截断）"
            block_lines.append(f"  {idx}. [{tag}] {body}")
    block_lines.append("请直接承接以上桌面端对话上下文与任务进展继续回复或执行，无需重复已完成的探查。")

    handoff_context = "\n".join(block_lines)
    if len(handoff_context) > 10000:
        handoff_context = handoff_context[:9800] + (f"\n...（完整记录见 `{tp}`）" if tp_exists else "\n...（已截断）")
    session_data["_relay_handoff_context"] = handoff_context

    max_turn_ts = max((_normalize_epoch_seconds(t.get("ts") or 0.0) for t in turns), default=0.0)
    now_ts = max(time.time(), tp_mtime, min(max_turn_ts, time.time() + 60.0))
    if not isinstance(session_data.get("desktop_handoff"), dict):
        session_data["desktop_handoff"] = {}
    session_data["desktop_handoff"]["desktop_conv_id"] = desktop_conv_id
    session_data["desktop_handoff"]["last_pulled_ts"] = now_ts
    session_data["desktop_handoff"]["last_pulled_offset"] = new_offset
    session_data["desktop_handoff"]["last_pulled_path"] = tp
    if cs_summary:
        session_data["desktop_handoff"]["last_pulled_summary"] = cs_summary

    preview = ""
    last_user_q = ""
    for t in reversed(turns):
        if not preview and t["role"] == "assistant":
            preview = t["text"][:600]
        if not last_user_q and t["role"] == "user":
            last_user_q = t["text"][:200]
        if preview and last_user_q:
            break
    if not preview:
        preview = cs_summary[:600] or (turns[-1]["text"][:600] if turns else "")

    conv_title = str(cs_state.get("title") or "").strip()

    return {
        "ok": True,
        "has_updates": True,
        "desktop_conv_id": desktop_conv_id,
        "title": conv_title,
        "run_state": cs_run_state,
        "turns_count": len(turns),
        "last_user_prompt": last_user_q,
        "summary_preview": preview,
        "handoff_context": handoff_context,
    }


def _extract_desktop_conv_preview(conv_id: str) -> Tuple[str, float]:
    """Return (short_preview, mtime) from a local desktop brain transcript."""
    tp = get_desktop_transcript_path(conv_id)
    if not os.path.isfile(tp):
        bdir = os.path.join(config.get_antigravity_desktop_home(), "brain", conv_id)
        return ("", os.path.getmtime(bdir) if os.path.isdir(bdir) else 0.0)
    mt = os.path.getmtime(tp)
    turns = _read_recent_transcript_turns(tp, max_turns=2)
    if turns:
        last_txt = turns[-1].get("text") or ""
        return (last_txt[:120], mt)
    return ("", mt)


def list_desktop_conversations(
    *,
    project_id: str = "",
    limit: int = 15,
    include_children: bool = False,
) -> List[Dict[str, Any]]:
    """List Antigravity Desktop conversations via ConversationService with local brain/ fallback."""
    payload: Dict[str, Any] = {"pageSize": max(1, min(limit, 50)), "includeArchived": False}
    if project_id:
        payload["projectId"] = project_id
    if not include_children:
        payload["parentConversationId"] = ""

    cs_res = _call_conversation_service("ListConversations", payload, timeout=4.0)
    results: List[Dict[str, Any]] = []
    seen_ids = set()

    if isinstance(cs_res, dict) and isinstance(cs_res.get("conversations"), list):
        for conv in cs_res["conversations"]:
            if not isinstance(conv, dict):
                continue
            cid = str(conv.get("id") or "").strip()
            if not cid or cid in seen_ids:
                continue
            seen_ids.add(cid)
            ann = conv.get("annotations") if isinstance(conv.get("annotations"), dict) else {}
            meta = conv.get("metadata") if isinstance(conv.get("metadata"), dict) else {}
            state = conv.get("state") if isinstance(conv.get("state"), dict) else {}
            title = str(ann.get("title") or state.get("summary") or "").strip()
            results.append({
                "id": cid,
                "title": title[:100] or "(未命名会话)",
                "run_state": str(state.get("runState") or "RUN_STATE_IDLE"),
                "update_time": str(state.get("updateTime") or meta.get("createTime") or ""),
                "parent_id": str(meta.get("parentConversationId") or "").strip(),
                "root_id": str(meta.get("rootConversationId") or "").strip(),
                "project_id": str(meta.get("projectId") or "").strip(),
                "tags": list(ann.get("tags") or meta.get("tags") or []),
                "source": "conversation_service",
            })

    if not results:
        snaps = _snapshot_desktop_brain_mtimes()
        for cid, mt in sorted(snaps.items(), key=lambda x: x[1], reverse=True)[:limit]:
            if cid in seen_ids:
                continue
            seen_ids.add(cid)
            preview, _ = _extract_desktop_conv_preview(cid)
            results.append({
                "id": cid,
                "title": preview[:100] or f"本地会话 {cid[:8]}",
                "run_state": "UNKNOWN",
                "update_time": time.strftime("%Y-%m-%d %H:%M", time.localtime(mt)) if mt > 0 else "",
                "parent_id": "",
                "root_id": "",
                "project_id": "",
                "tags": [],
                "source": "local_brain",
            })
    return results[:limit]


def bind_desktop_conversation(session_data: Dict[str, Any], conv_id_or_prefix: str) -> Dict[str, Any]:
    """Bind an existing Desktop conversation (exact ID or unique prefix) to current Feishu session."""
    target = (conv_id_or_prefix or "").strip()
    if not target:
        return {"ok": False, "reason": "请提供桌面端会话 ID（或前 6~8 位前缀）"}

    resolved = ""
    convs = list_desktop_conversations(limit=50, include_children=True)
    exact = [c["id"] for c in convs if c["id"].lower() == target.lower()]
    if exact:
        resolved = exact[0]
    else:
        pref = [c["id"] for c in convs if c["id"].lower().startswith(target.lower())]
        if len(pref) == 1:
            resolved = pref[0]
        elif len(pref) > 1:
            return {"ok": False, "reason": f"前缀 `{target}` 匹配到 {len(pref)} 个会话，请提供更长前缀"}
        elif _UUID_RE.fullmatch(target):
            resolved = target

    if not resolved:
        return {"ok": False, "reason": f"未在桌面端找到会话 `{target}`"}

    tp = get_desktop_transcript_path(resolved)
    cur_size = os.path.getsize(tp) if os.path.isfile(tp) else 0
    link = session_data.get("desktop_handoff") if isinstance(session_data.get("desktop_handoff"), dict) else {}
    link.update({
        "desktop_conv_id": resolved,
        "last_pulled_ts": time.time(),
        "last_pulled_offset": cur_size,
        "last_pulled_path": tp,
        "last_notified_offset": cur_size,
        "transport": "bound",
    })
    session_data["desktop_handoff"] = link
    return {"ok": True, "desktop_conv_id": resolved, "transcript_exists": os.path.isfile(tp)}


def continue_desktop_conversation(
    chat_id: str,
    session_data: Dict[str, Any],
    prompt_text: str,
) -> Dict[str, Any]:
    """Continue working in the linked Desktop conversation (or inject linked follow-up)."""
    text = (prompt_text or "").strip()
    if not text:
        return {"ok": False, "reason": "追加内容不能为空"}

    link = session_data.get("desktop_handoff") if isinstance(session_data.get("desktop_handoff"), dict) else {}
    desktop_conv_id = str(link.get("desktop_conv_id") or "").strip()

    # Try direct follow-up message RPC if Desktop LS exposes SendMessage/SubmitPrompt
    if desktop_conv_id:
        for rpc_name in ("SendMessage", "SubmitPrompt"):
            rpc_res = _call_conversation_service(
                rpc_name,
                {"conversationId": desktop_conv_id, "prompt": [{"text": text}]},
                timeout=4.0,
            )
            if isinstance(rpc_res, dict) and not rpc_res.get("code"):
                return {
                    "ok": True,
                    "transport": f"conversation_service:{rpc_name}",
                    "desktop_conv_id": desktop_conv_id,
                }

    # Seamless fallback: create a linked continuation conversation referencing prior desktop_conv_id
    prefix = f"[续接桌面端会话 `{desktop_conv_id}`]\n" if desktop_conv_id else ""
    return handoff_to_desktop(chat_id, session_data, extra_instruction=f"{prefix}{text}")


def search_desktop_conversations(query: str, *, limit: int = 8) -> List[Dict[str, Any]]:
    """Fast full-text search across Antigravity Desktop conversation titles and transcripts."""
    q = (query or "").strip()
    if not q:
        return []
    q_low = q.lower()
    hits: List[Dict[str, Any]] = []
    seen_cids = set()

    # 1. Check live ConversationService titles/summaries first
    for conv in list_desktop_conversations(limit=50, include_children=True):
        title = str(conv.get("title") or "")
        if q_low in title.lower():
            seen_cids.add(conv["id"])
            hits.append({
                "conv_id": conv["id"],
                "title": title[:80],
                "role": "title",
                "snippet": title[:180],
                "mtime": time.time(),
            })

    # 2. Fast filesystem scan over desktop brain transcripts (most recent first)
    snaps = _snapshot_desktop_brain_mtimes()
    for cid, mt in sorted(snaps.items(), key=lambda x: x[1], reverse=True)[:80]:
        if len(hits) >= limit:
            break
        if cid in seen_cids:
            continue
        tp = get_desktop_transcript_path(cid)
        if not os.path.isfile(tp):
            continue
        try:
            fsize = os.path.getsize(tp)
            read_start = max(0, fsize - 512 * 1024)
            with open(tp, "rb") as bf:
                if read_start > 0:
                    bf.seek(read_start)
                raw_text = bf.read().decode("utf-8", errors="ignore")
            if q_low not in raw_text.lower():
                continue
            for raw_line in reversed(raw_text.splitlines()):
                if q_low not in raw_line.lower():
                    continue
                try:
                    obj = json.loads(raw_line)
                except Exception:
                    continue
                ev_type = str(obj.get("type") or "").upper()
                if ev_type not in ("USER_INPUT", "PLANNER_RESPONSE", "FINAL_RESPONSE"):
                    continue
                content = str(obj.get("content") or obj.get("text") or "").strip()
                pos = content.lower().find(q_low)
                if pos < 0:
                    continue
                s_idx = max(0, pos - 40)
                e_idx = min(len(content), pos + len(q) + 100)
                snippet = re.sub(r"\s+", " ", content[s_idx:e_idx]).strip()
                if s_idx > 0:
                    snippet = "…" + snippet
                if e_idx < len(content):
                    snippet = snippet + "…"
                seen_cids.add(cid)
                hits.append({
                    "conv_id": cid,
                    "title": f"会话 {cid[:8]}",
                    "role": "用户" if ev_type == "USER_INPUT" else "AI",
                    "snippet": snippet,
                    "mtime": mt,
                })
                break
        except Exception:
            continue

    return hits[:limit]


def get_desktop_agent_tree(*, limit: int = 30) -> Dict[str, Any]:
    """Return parent-child Desktop conversation tree and live run-state summary."""
    convs = list_desktop_conversations(limit=limit, include_children=True)
    by_id = {c["id"]: c for c in convs}
    children_map: Dict[str, List[Dict[str, Any]]] = {}
    roots: List[Dict[str, Any]] = []

    for c in convs:
        pid = c.get("parent_id") or ""
        if pid and pid in by_id:
            children_map.setdefault(pid, []).append(c)
        else:
            roots.append(c)

    running_cnt = sum(1 for c in convs if c.get("run_state") == "RUN_STATE_RUNNING")
    return {
        "roots": roots,
        "children_map": children_map,
        "total_count": len(convs),
        "running_count": running_cnt,
    }


def poll_desktop_completion_update(chat_id: str, session_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Detect finished Desktop turns for auto-push notification back to Feishu."""
    if not isinstance(session_data, dict):
        return None
    if not (session_data.get("desktop_notify") or session_data.get("desktop_auto_pull")):
        return None
    link = session_data.get("desktop_handoff")
    if not isinstance(link, dict):
        return None
    desktop_conv_id = str(link.get("desktop_conv_id") or "").strip()
    if not desktop_conv_id:
        return None

    tp = get_desktop_transcript_path(desktop_conv_id)
    tp_exists = os.path.isfile(tp)
    tp_size = os.path.getsize(tp) if tp_exists else 0
    prev_notified = int(link.get("last_notified_offset") or link.get("last_pulled_offset") or 0)
    prev_state = str(link.get("last_run_state") or "")

    cs_info = _call_conversation_service("GetConversation", {"conversationId": desktop_conv_id}, timeout=3.0)
    cs_state = cs_info.get("state") if isinstance(cs_info, dict) and isinstance(cs_info.get("state"), dict) else {}
    cur_state = str(cs_state.get("runState") or "")
    cs_summary = str(cs_state.get("summary") or "").strip()
    link["last_run_state"] = cur_state

    # Still actively running -> wait until idle before notifying
    if cur_state == "RUN_STATE_RUNNING":
        return None

    transitioned_to_idle = (prev_state == "RUN_STATE_RUNNING" and cur_state == "RUN_STATE_IDLE")
    has_new_bytes = tp_exists and tp_size > prev_notified
    if not transitioned_to_idle and not has_new_bytes:
        return None

    meta = _read_recent_transcript_turns(tp, max_turns=4, since_offset=prev_notified, return_meta=True)
    turns = meta["turns"]
    assistant_turns = [t for t in turns if t.get("role") == "assistant"]
    if not assistant_turns and not (transitioned_to_idle and cs_summary):
        if tp_size > prev_notified:
            link["last_notified_offset"] = int(meta.get("new_offset") or tp_size)
        return None

    link["last_notified_offset"] = int(meta.get("new_offset") or tp_size)
    preview = assistant_turns[-1]["text"][:500] if assistant_turns else cs_summary[:500]
    return {
        "chat_id": chat_id,
        "desktop_conv_id": desktop_conv_id,
        "run_state": cur_state or "RUN_STATE_IDLE",
        "turns_count": len(turns),
        "summary_preview": preview,
    }


def list_desktop_native_schedules() -> List[Dict[str, Any]]:
    """Best-effort discovery of Antigravity Desktop native scheduled tasks."""
    desktop_home = config.get_antigravity_desktop_home()
    cfg_dir = config.get_antigravity_config_dir()
    candidates = [
        os.path.join(desktop_home, "schedules.json"),
        os.path.join(desktop_home, "sidecar_data", "schedules.json"),
        os.path.join(desktop_home, "sidecar_data", "schedule", "schedules.json"),
        os.path.join(cfg_dir, "schedules.json"),
    ]
    tasks: List[Dict[str, Any]] = []
    seen = set()
    for p in candidates:
        data = _load_json_safe(p)
        if not data:
            continue
        raw_items = data.get("schedules") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if not isinstance(raw_items, list):
            continue
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            tid = str(item.get("id") or item.get("name") or "").strip()
            key = (tid, str(item.get("cron") or item.get("cronExpression") or ""))
            if key in seen:
                continue
            seen.add(key)
            tasks.append({
                "id": tid or "unnamed",
                "name": str(item.get("name") or item.get("title") or tid or "桌面定时任务"),
                "cron": str(item.get("cron") or item.get("cronExpression") or item.get("schedule") or ""),
                "enabled": bool(item.get("enabled", True)),
                "prompt": str(item.get("prompt") or "")[:140],
                "source": p,
            })
    return tasks


_DESKTOP_CTX_CACHE: Dict[str, Tuple[float, int, Dict[str, Any]]] = {}


def _estimate_tokens_fast(text: str) -> int:
    if not text:
        return 0
    byte_len = len(text.encode("utf-8", errors="ignore"))
    char_len = len(text)
    non_ascii = max(0, (byte_len - char_len) // 2)
    ascii_chars = max(0, char_len - non_ascii)
    return max(1, int(non_ascii * 1.2 + ascii_chars * 0.28))


def get_desktop_conversation_context_stats(conv_id: str, *, max_tokens: int = 1_000_000) -> Optional[Dict[str, Any]]:
    """Fast local estimation of context window usage for a Desktop conversation ID.

    Reads `brain/<conv_id>/.system_generated/logs/transcript.jsonl` (cached by mtime+size),
    with a lightweight fallback to `conversations/<conv_id>.pb` size estimation when no
    transcript log exists yet.
    """
    cid = (conv_id or "").strip()
    if not cid or "/" in cid or "\\" in cid or ".." in cid:
        return None

    win_max = max(1, int(max_tokens or 1_000_000))
    homes: List[str] = []
    for h in (config.get_antigravity_desktop_home(), config.get_antigravity_home()):
        if h and h not in homes:
            homes.append(h)

    # 1. Prefer transcript.jsonl / transcript_full.jsonl
    transcript_path = ""
    for home in homes:
        for fname in ("transcript.jsonl", "transcript_full.jsonl"):
            cand = os.path.join(home, "brain", cid, ".system_generated", "logs", fname)
            if os.path.isfile(cand):
                transcript_path = cand
                break
        if transcript_path:
            break

    if transcript_path:
        try:
            st = os.stat(transcript_path)
            cache_key = f"tr:{transcript_path}:{win_max}"
            cached = _DESKTOP_CTX_CACHE.get(cache_key)
            if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
                return dict(cached[2])

            user_tok = 0
            agent_tok = 0
            tool_tok = 0
            steps = 0
            with open(transcript_path, "r", encoding="utf-8", errors="ignore") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line:
                        continue
                    steps += 1
                    try:
                        obj = json.loads(line)
                    except Exception:
                        agent_tok += _estimate_tokens_fast(line)
                        continue
                    if not isinstance(obj, dict):
                        continue
                    role = str(obj.get("role") or obj.get("type") or "").lower()
                    content = obj.get("content") or obj.get("text") or obj.get("message") or ""
                    if not isinstance(content, str):
                        content = json.dumps(content, ensure_ascii=False)
                    tok = _estimate_tokens_fast(content)
                    if "user" in role:
                        user_tok += tok
                    elif "tool" in role or "function" in role:
                        tool_tok += tok
                    else:
                        agent_tok += tok

            total_tok = user_tok + agent_tok + tool_tok
            pct = round(min(100.0, (total_tok / win_max) * 100.0), 1)
            res = {
                "conv_id": cid,
                "total_tokens": total_tok,
                "max_tokens": win_max,
                "total_pct": pct,
                "user_tokens": user_tok,
                "agent_tokens": agent_tok,
                "tool_tokens": tool_tok,
                "steps_count": steps,
                "source": "transcript",
            }
            if len(_DESKTOP_CTX_CACHE) > 256:
                _DESKTOP_CTX_CACHE.clear()
            _DESKTOP_CTX_CACHE[cache_key] = (st.st_mtime, st.st_size, res)
            return dict(res)
        except Exception as exc:
            log.debug(f"[DesktopBridge] Failed reading transcript stats for {cid}: {exc}")

    # 2. Lightweight fallback: conversations/<cid>.pb size estimation
    for home in homes:
        pb_path = os.path.join(home, "conversations", f"{cid}.pb")
        if os.path.isfile(pb_path):
            try:
                st = os.stat(pb_path)
                if st.st_size <= 0:
                    return None
                est_tok = max(1, int(st.st_size / 4.2))
                pct = round(min(100.0, (est_tok / win_max) * 100.0), 1)
                return {
                    "conv_id": cid,
                    "total_tokens": est_tok,
                    "max_tokens": win_max,
                    "total_pct": pct,
                    "user_tokens": 0,
                    "agent_tokens": 0,
                    "tool_tokens": 0,
                    "steps_count": 0,
                    "source": "pb_est",
                }
            except Exception:
                return None

    return None
