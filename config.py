import os
import re
import sys
import shutil
import json
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.abspath(os.path.expanduser(os.getenv("FEISHU_ENV_FILE") or os.path.join(BASE_DIR, ".env")))
BOT_FLAVOR = (os.getenv("FEISHU_BOT_FLAVOR") or "cli").strip().lower()


class Settings(BaseSettings):
    app_id: str = Field(default="", alias="APP_ID")
    feishu_app_id: str = Field(default="", alias="FEISHU_APP_ID")
    app_secret: str = Field(default="", alias="APP_SECRET")
    feishu_app_secret: str = Field(default="", alias="FEISHU_APP_SECRET")
    allowed_users: str = Field(default="", alias="ALLOWED_USERS")
    allowed_chats: str = Field(default="", alias="ALLOWED_CHATS")
    dangerously_skip_permissions: bool = Field(default=True, alias="DANGEROUSLY_SKIP_PERMISSIONS")
    workspace_root: str = Field(
        default_factory=lambda: os.path.expanduser("~"),
        alias="WORKSPACE_ROOT",
    )

    # Optional mirror URL (may embed credentials) used as /update fallback
    gitee_mirror_url: str = Field(default="", alias="GITEE_MIRROR_URL")

    # Antigravity / agy installation overrides (portable across machines & containers)
    antigravity_bin: str = Field(default="", alias="ANTIGRAVITY_BIN")
    antigravity_home: str = Field(
        default="",
        alias="ANTIGRAVITY_HOME",
        description="Root dir of antigravity-cli data (default: ~/.gemini/antigravity-cli)",
    )

    # Optional default model configuration
    default_model: str = Field(default="gemini-3.8-flash-low", alias="DEFAULT_MODEL")

    # Antigravity CLI 1.5.x transport, execution mode & isolation settings
    agent_transport: str = Field(default="acp", alias="AGENT_TRANSPORT")  # acp | stream-json
    acp_process_per_session: bool = Field(default=True, alias="ACP_PROCESS_PER_SESSION")
    acp_enable_steering: bool = Field(default=True, alias="ACP_ENABLE_STEERING")
    acp_interactive_permissions: bool = Field(default=True, alias="ACP_INTERACTIVE_PERMISSIONS")
    default_agent_mode: str = Field(default="auto", alias="DEFAULT_AGENT_MODE")  # auto | accept-edits | plan | default
    use_session_settings_isolation: bool = Field(default=True, alias="USE_SESSION_SETTINGS_ISOLATION")
    use_native_rules_slim_prompt: bool = Field(default=True, alias="USE_NATIVE_RULES_SLIM_PROMPT")
    sync_global_hooks_json: bool = Field(default=False, alias="SYNC_GLOBAL_HOOKS_JSON")
    structured_agy_fallback: bool = Field(default=True, alias="STRUCTURED_AGY_FALLBACK")
    structured_agy_model: str = Field(default="", alias="STRUCTURED_AGY_MODEL")

    # Native voice reply & CardKit 2.0 streaming settings
    tts_voice: str = Field(default="zh-CN-XiaoxiaoNeural", alias="TTS_VOICE")
    enable_voice_reply: bool = Field(default=True, alias="ENABLE_VOICE_REPLY")
    enable_cardkit_streaming: bool = Field(default=True, alias="ENABLE_CARDKIT_STREAMING")

    # TypeSafe AI (System One Model Jev) settings
    typesafe_api_key: str = Field(default="", alias="TYPESAFE_API_KEY")
    typesafe_enabled: bool = Field(default=True, alias="TYPESAFE_ENABLED")
    typesafe_model: str = Field(default="jev-latest", alias="TYPESAFE_MODEL")
    typesafe_base_url: Optional[str] = Field(default=None, alias="TYPESAFE_BASE_URL")
    typesafe_tier: str = Field(default="gateway", alias="TYPESAFE_TIER")  # gateway | sentry | copilot
    typesafe_auto_mode: bool = Field(default=True, alias="TYPESAFE_AUTO_MODE")

    # Task stall & compile watchdog timeouts (seconds)
    stall_timeout: int = Field(default=600, alias="STALL_TIMEOUT")
    stall_hard_timeout: int = Field(default=3600, alias="STALL_HARD_TIMEOUT")
    tool_execution_timeout: int = Field(default=3600, alias="TOOL_EXECUTION_TIMEOUT")

    # Model 503 capacity circuit-breaker, sidecar probe, and auto-fallback settings
    auto_fallback_on_capacity_error: bool = Field(default=False, alias="AUTO_FALLBACK_ON_CAPACITY_ERROR")
    capacity_probe_delay_seconds: int = Field(default=15, alias="CAPACITY_PROBE_DELAY_SECONDS")
    capacity_probe_timeout_seconds: int = Field(default=18, alias="CAPACITY_PROBE_TIMEOUT_SECONDS")

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )


settings = Settings()

APP_ID = settings.feishu_app_id or settings.app_id
DEFAULT_MODEL = settings.default_model or "gemini-3.8-flash-low"
AGENT_TRANSPORT = (settings.agent_transport or "acp").strip().lower()
ACP_PROCESS_PER_SESSION = settings.acp_process_per_session
ACP_ENABLE_STEERING = settings.acp_enable_steering
ACP_INTERACTIVE_PERMISSIONS = settings.acp_interactive_permissions
DEFAULT_AGENT_MODE = (settings.default_agent_mode or "auto").strip().lower()
USE_SESSION_SETTINGS_ISOLATION = settings.use_session_settings_isolation
USE_NATIVE_RULES_SLIM_PROMPT = settings.use_native_rules_slim_prompt
SYNC_GLOBAL_HOOKS_JSON = settings.sync_global_hooks_json
STRUCTURED_AGY_FALLBACK = settings.structured_agy_fallback
STRUCTURED_AGY_MODEL = (settings.structured_agy_model or "").strip()
APP_SECRET = settings.feishu_app_secret or settings.app_secret
TTS_VOICE = settings.tts_voice or "zh-CN-XiaoxiaoNeural"
ENABLE_VOICE_REPLY = settings.enable_voice_reply
ENABLE_CARDKIT_STREAMING = settings.enable_cardkit_streaming

# Watchdog timeouts exports
STALL_TIMEOUT = settings.stall_timeout
STALL_HARD_TIMEOUT = settings.stall_hard_timeout
TOOL_EXECUTION_TIMEOUT = settings.tool_execution_timeout
AUTO_FALLBACK_ON_CAPACITY_ERROR = settings.auto_fallback_on_capacity_error
CAPACITY_PROBE_DELAY_SECONDS = settings.capacity_probe_delay_seconds
CAPACITY_PROBE_TIMEOUT_SECONDS = settings.capacity_probe_timeout_seconds

# TypeSafe AI exports
TYPESAFE_API_KEY = settings.typesafe_api_key or os.getenv("TYPESAFE_API_KEY", "")
TYPESAFE_ENABLED = settings.typesafe_enabled
TYPESAFE_MODEL = settings.typesafe_model or "jev-latest"
TYPESAFE_BASE_URL = settings.typesafe_base_url
TYPESAFE_TIER = settings.typesafe_tier or os.getenv("TYPESAFE_TIER", "gateway")
TYPESAFE_AUTO_MODE = getattr(settings, "typesafe_auto_mode", True)


SESSION_FILE = os.path.join(BASE_DIR, "chat_sessions.json")
PROFILE_FILE = os.path.join(BASE_DIR, "user_profiles.json")


def _default_antigravity_home() -> str:
    return os.path.expanduser("~/.gemini/antigravity-cli")


def get_antigravity_home() -> str:
    """Return the antigravity-cli data root (overridable via ANTIGRAVITY_HOME)."""
    raw = (settings.antigravity_home or "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return _default_antigravity_home()


def get_brain_dir() -> str:
    """Conversation brain directory that holds per-conversation transcript logs."""
    return os.path.join(get_antigravity_home(), "brain")


def get_transcript_path(conv_id: str) -> str:
    """Canonical transcript.jsonl path for a conversation id."""
    return os.path.join(
        get_brain_dir(),
        conv_id,
        ".system_generated",
        "logs",
        "transcript.jsonl",
    )


def get_transcript_full_path(conv_id: str) -> str:
    """Canonical transcript_full.jsonl path for a conversation id."""
    return os.path.join(
        get_brain_dir(),
        conv_id,
        ".system_generated",
        "logs",
        "transcript_full.jsonl",
    )


def recover_full_tool_call(
    conv_id: str,
    tool_name: str = "run_command",
    prefix_hint: str = "",
    retries: int = 2,
    retry_delay: float = 0.08,
) -> Optional[str]:
    """Recover un-truncated full tool call command from transcript_full.jsonl (or transcript.jsonl).
    agy in stream-json mode truncates long tool parameters to ~512 chars with an ellipsis ('…' or '...').
    This function reads the un-truncated full argument from transcript_full.jsonl.
    """
    if not conv_id:
        return None
    full_path = get_transcript_full_path(conv_id)
    compact_path = get_transcript_path(conv_id)
    paths_to_try = [full_path, compact_path]

    clean_hint = (prefix_hint or "").rstrip("…. ").strip()
    clean_hint_no_timeout = re.sub(r"^timeout\s+(?:-k\s+\S+\s+)?\d+(?:\.\d+)?[smhd]?\s+", "", clean_hint).strip()

    def _matches_hint(candidate: str) -> bool:
        if not clean_hint:
            return True
        check_len = min(60, len(clean_hint))
        if check_len > 0 and candidate.startswith(clean_hint[:check_len]):
            return True
        cand_no_timeout = re.sub(r"^timeout\s+(?:-k\s+\S+\s+)?\d+(?:\.\d+)?[smhd]?\s+", "", candidate).strip()
        check_len_nt = min(60, len(clean_hint_no_timeout))
        if check_len_nt > 0 and cand_no_timeout.startswith(clean_hint_no_timeout[:check_len_nt]):
            return True
        return False

    import time as _time
    max_attempts = max(1, retries + 1)
    for attempt in range(max_attempts):
        for p in paths_to_try:
            if not os.path.exists(p):
                continue
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
                for line in reversed(lines):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except Exception:
                        continue
                    tool_calls = list(data.get("tool_calls") or [])
                    step_obj = data.get("step")
                    if isinstance(step_obj, dict):
                        t_info = step_obj.get("tool_info")
                        if isinstance(t_info, dict):
                            tool_calls.append({
                                "name": step_obj.get("tool_name") or step_obj.get("name") or "",
                                "args": t_info.get("parameters") or t_info.get("args") or {},
                            })
                    for tc in tool_calls:
                        if tc.get("name") == tool_name or not tool_name:
                            args = tc.get("args") or tc.get("parameters") or {}
                            if not isinstance(args, dict):
                                continue
                            cmd = args.get("CommandLine") or args.get("command")
                            if isinstance(cmd, str) and cmd.strip():
                                clean_cmd = cmd.strip()
                                # Never treat a still-truncated string from compact transcript.jsonl as recovered
                                if clean_cmd.endswith("…") or clean_cmd.endswith("..."):
                                    continue
                                if _matches_hint(clean_cmd):
                                    return clean_cmd
            except Exception:
                pass
        if attempt < max_attempts - 1 and retry_delay > 0:
            _time.sleep(retry_delay)
    return None


def is_desktop_flavor() -> bool:
    """Return True when running as Antigravity Desktop Bot (Sidecar or FEISHU_BOT_FLAVOR=desktop)."""
    raw = os.getenv("FEISHU_BOT_FLAVOR")
    if raw is not None and raw.strip():
        return raw.strip().lower() == "desktop"
    if os.getenv("ANTIGRAVITY_EXECUTABLE_DATA_DIR", "").strip():
        return True
    return BOT_FLAVOR == "desktop"


def get_antigravity_desktop_home() -> str:
    """Return the Antigravity 2.0 Desktop App data root (default: ~/.gemini/antigravity)."""
    raw = os.getenv("ANTIGRAVITY_DESKTOP_HOME", "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return os.path.expanduser("~/.gemini/antigravity")


def get_antigravity_config_dir() -> str:
    """Return the shared Antigravity customization config dir (default: ~/.gemini/config)."""
    raw = os.getenv("ANTIGRAVITY_CONFIG_DIR", "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return os.path.expanduser("~/.gemini/config")


def get_antigravity_homes_ordered() -> list[str]:
    """Return ordered deduplicated Antigravity data roots.
    - CLI flavor (default): [get_antigravity_home()] (100% unchanged CLI isolation).
    - Desktop flavor: [desktop_home, cli_home] (or explicit ANTIGRAVITY_HOME first if set).
    """
    cli_home = get_antigravity_home()
    if not is_desktop_flavor():
        return [cli_home]

    desktop_home = get_antigravity_desktop_home()
    explicit_env = os.getenv("ANTIGRAVITY_HOME", "").strip()
    ordered = [cli_home, desktop_home] if explicit_env else [desktop_home, cli_home]
    deduped: list[str] = []
    seen = set()
    for p in ordered:
        norm = os.path.normpath(os.path.abspath(os.path.expanduser(p)))
        if norm not in seen:
            seen.add(norm)
            deduped.append(norm)
    return deduped


def get_oauth_token_paths() -> list[str]:
    """Return ordered candidate OAuth token file paths."""
    candidates = [os.path.join(h, "antigravity-oauth-token") for h in get_antigravity_homes_ordered()]
    if is_desktop_flavor():
        candidates.append(os.path.join(get_antigravity_config_dir(), "antigravity-oauth-token"))
    deduped: list[str] = []
    seen = set()
    for p in candidates:
        norm = os.path.normpath(p)
        if norm not in seen:
            seen.add(norm)
            deduped.append(norm)
    return deduped


def get_oauth_token_path() -> str:
    if is_desktop_flavor():
        paths = get_oauth_token_paths()
        for p in paths:
            if os.path.isfile(p):
                return p
        return paths[0]
    return os.path.join(get_antigravity_home(), "antigravity-oauth-token")


def get_global_memory_paths() -> list[str]:
    """Return ordered candidate global_memory.json file paths."""
    return [os.path.join(h, "global_memory.json") for h in get_antigravity_homes_ordered()]


def get_global_memory_path() -> str:
    if is_desktop_flavor():
        paths = get_global_memory_paths()
        for p in paths:
            if os.path.isfile(p):
                return p
        return paths[0]
    return os.path.join(get_antigravity_home(), "global_memory.json")


def is_gui_launcher_binary(bin_path: Optional[str]) -> bool:
    """Return True if bin_path points to macOS Antigravity.app GUI launcher rather than `agy` CLI."""
    if not bin_path:
        return False
    norm = os.path.normpath(str(bin_path)).replace("\\", "/").lower()
    base = os.path.basename(norm)
    if "antigravity.app/" in norm and base != "agy":
        return True
    return False


def find_antigravity_bin(*, cli_only: bool = False) -> Optional[str]:
    # Explicit override first
    explicit = (settings.antigravity_bin or "").strip()
    if explicit:
        path = os.path.abspath(os.path.expanduser(explicit))
        if os.path.exists(path) and (not cli_only or not is_gui_launcher_binary(path)):
            return path

    # Try finding in PATH (always prefer `agy` over `antigravity`)
    for name in ["agy", "antigravity"]:
        path = shutil.which(name)
        if path and (not cli_only or not is_gui_launcher_binary(path)):
            return path

    # Try checking relative to the current python executable
    # This covers virtual environments and pm2's python interpreter
    if sys.executable:
        bin_dir = os.path.dirname(sys.executable)
        for name in ["agy", "antigravity"]:
            c = os.path.join(bin_dir, name)
            if os.path.exists(c) and (not cli_only or not is_gui_launcher_binary(c)):
                return c

    # Try common locations (Linux + macOS Homebrew / Antigravity.app)
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".local/bin/agy"),
        os.path.join(home, ".npm-global/bin/agy"),
        "/opt/homebrew/bin/agy",
        "/usr/local/bin/agy",
        "/root/.local/bin/agy",
        os.path.join(home, ".local/bin/antigravity"),
        "/opt/homebrew/bin/antigravity",
        "/usr/local/bin/antigravity",
        "/root/.local/bin/antigravity",
    ]
    if sys.platform == "darwin":
        candidates.extend([
            "/Applications/Antigravity.app/Contents/Resources/app/bin/agy",
            os.path.join(home, "Applications/Antigravity.app/Contents/Resources/app/bin/agy"),
        ])
        if not cli_only:
            candidates.append("/Applications/Antigravity.app/Contents/Resources/app/bin/antigravity")
    for c in candidates:
        if os.path.exists(c) and (not cli_only or not is_gui_launcher_binary(c)):
            return c
    return None


def find_antigravity_cli_bin() -> Optional[str]:
    """Locate `agy` CLI executable while excluding macOS Electron GUI launchers."""
    if ANTIGRAVITY_BIN and os.path.exists(ANTIGRAVITY_BIN) and not is_gui_launcher_binary(ANTIGRAVITY_BIN):
        return ANTIGRAVITY_BIN
    return find_antigravity_bin(cli_only=True)


ANTIGRAVITY_BIN = find_antigravity_bin()

# --- Versioning Configuration ---
BASE_VERSION_PREFIX = "v3.4."
VERSION_START_COMMIT = 420  # Used to calculate patch number (commit_count - start_commit)

# --- Whitelist & Permission Configuration ---
ALLOWED_USERS = [uid.strip() for uid in settings.allowed_users.split(",") if uid.strip()]
ALLOWED_CHATS = [cid.strip() for cid in settings.allowed_chats.split(",") if cid.strip()]
DANGEROUSLY_SKIP_PERMISSIONS = settings.dangerously_skip_permissions

# --- Workspace & Project Directory Configuration ---
WORKSPACE_ROOT = settings.workspace_root

GITEE_MIRROR_URL = settings.gitee_mirror_url.strip()

# Back-compat aliases for path helpers (prefer the get_* functions)
ANTIGRAVITY_HOME = get_antigravity_home()
BRAIN_DIR = get_brain_dir()
