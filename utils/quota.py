"""Quota fetching utilities (cross-platform).

Port discovery order:
    1. ANTIGRAVITY_LSP_PORT env var
    2. heartbeat file <ANTIGRAVITY_HOME>/lsp_port
    3. Linux: /proc scan for the agy process listen port
    4. macOS/Linux: lsof LISTEN scan filtered by agy process

TLS is verified by default. To allow self-signed local LSP certs set
ANTIGRAVITY_QUOTA_INSECURE=true (Google API still verifies certs).
"""

import asyncio
from datetime import datetime, timezone
import glob
import json
import os
import re
import ssl
import subprocess
import threading
import time
from typing import Optional
import urllib.request

from config import (
    get_antigravity_home,
    get_antigravity_homes_ordered,
    get_oauth_token_path,
    get_oauth_token_paths,
    is_desktop_flavor,
)
from logger import log

_CACHE_LOCK = threading.RLock()
_PORT_CACHE = None  # (timestamp, port)
_PORT_CACHE_TTL = 300
_AGY_VERSION_CACHE = None
_LSP_FAST_HINT = {"port": None, "scheme": "https", "csrf": None, "ts": 0.0}
_QUOTA_RESULT_CACHE = {"ts": 0.0, "data": None}
_QUOTA_RESULT_CACHE_TTL = 20.0
_LSP_ACCOUNT_EMAIL_CACHE = {"email": "", "ts": 0.0}
_CSRF_ARG_RE = re.compile(r"--csrf[_-]token(?:=|\s+)([^\s]+)")


def get_cached_lsp_account_email() -> str:
    """Return account email cached from Desktop/Local LS GetUserStatus if available."""
    with _CACHE_LOCK:
        return str(_LSP_ACCOUNT_EMAIL_CACHE.get("email") or "")


def get_agy_version() -> str:
    """Get the current Antigravity CLI version dynamically with fallback."""
    global _AGY_VERSION_CACHE
    if _AGY_VERSION_CACHE:
        return _AGY_VERSION_CACHE

    try:
        from config import find_antigravity_cli_bin
        bin_path = find_antigravity_cli_bin()
        if bin_path:
            out = subprocess.check_output([bin_path, "--version"], text=True, timeout=2).strip()
            if out:
                _AGY_VERSION_CACHE = out
                return _AGY_VERSION_CACHE
    except Exception:
        pass

    ls_ver = os.environ.get("ANTIGRAVITY_LS_VERSION", "").strip()
    if ls_ver:
        if ls_ver.startswith("cli-"):
            ls_ver = ls_ver[4:]
        _AGY_VERSION_CACHE = ls_ver
        return _AGY_VERSION_CACHE

    _AGY_VERSION_CACHE = "1.4.9"
    return _AGY_VERSION_CACHE


def _get_csrf_tokens() -> list[str]:
    """Collect deduplicated candidate CSRF tokens from env, Desktop LS runtime, and running LS processes."""
    tokens: list[str] = []

    def _add(val: Optional[str]) -> None:
        clean = (val or "").strip()
        if clean and clean not in tokens:
            tokens.append(clean)

    # 1. Environment variables (including preserved Sidecar Desktop token)
    _add(os.environ.get("ANTIGRAVITY_CSRF_TOKEN", ""))
    _add(os.environ.get("FEISHU_DESKTOP_CSRF_TOKEN", ""))

    # 1b. Persisted Sidecar Desktop LS runtime metadata file (when running outside Sidecar process)
    try:
        from utils.desktop_bridge import resolve_desktop_ls_credentials
        _, rt_csrf = resolve_desktop_ls_credentials()
        _add(rt_csrf)
    except Exception:
        pass

    # 2. Inspect /proc/<pid> for running agy / language_server process
    if os.path.isdir("/proc"):
        try:
            for pid_dir in os.listdir("/proc"):
                if not pid_dir.isdigit():
                    continue
                try:
                    with open(f"/proc/{pid_dir}/cmdline", "rb") as f:
                        raw = f.read()
                    parts = [p.decode("utf-8", errors="ignore") for p in raw.split(b"\x00") if p]
                    if not parts:
                        continue
                    exe = os.path.basename(parts[0]).lower()
                    if not (exe in ("agy", "antigravity") or exe.startswith(("language_server", "antigrav"))):
                        continue
                    joined_cmd = " ".join(parts)
                    m_arg = _CSRF_ARG_RE.search(joined_cmd)
                    if m_arg:
                        _add(m_arg.group(1))
                    with open(f"/proc/{pid_dir}/environ", "rb") as ef:
                        env_items = ef.read().split(b"\x00")
                    for item in env_items:
                        if item.startswith(b"ANTIGRAVITY_CSRF_TOKEN="):
                            _add(item.split(b"=", 1)[1].decode("utf-8", errors="ignore"))
                except Exception:
                    continue
        except Exception:
            pass
    else:
        # macOS fallback: inspect agy / antigravity / language_server env & CLI flags via `ps eww`
        try:
            out = subprocess.check_output(
                ["ps", "eww", "-axo", "comm=,command="],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
            for line in out.splitlines():
                low = line.lower()
                if "agy" not in low and "antigravity" not in low and "language_server" not in low:
                    continue
                m_env = re.search(r"ANTIGRAVITY_CSRF_TOKEN=([^\s]+)", line)
                if m_env:
                    _add(m_env.group(1))
                m_arg = _CSRF_ARG_RE.search(line)
                if m_arg:
                    _add(m_arg.group(1))
        except Exception:
            pass

    return tokens


def _get_csrf_token() -> Optional[str]:
    """Retrieve primary CSRF token for the local language server if available."""
    toks = _get_csrf_tokens()
    return toks[0] if toks else None


def _ssl_context(insecure_allowed=True):
    """Default: verify certificates. Opt-out only via explicit env flag."""
    flag = os.environ.get("ANTIGRAVITY_QUOTA_INSECURE", "").strip().lower()
    if insecure_allowed and flag in ("1", "true", "yes", "on"):
        log.warning("[quota] TLS verification disabled (ANTIGRAVITY_QUOTA_INSECURE=true)")
        return ssl._create_unverified_context()
    return ssl.create_default_context()


def _load_listening_socket_inodes() -> dict[str, int]:
    """Single-pass parse of /proc/net/tcp and /proc/net/tcp6 LISTEN sockets (state 0A) -> {inode: port}."""
    inode_to_port: dict[str, int] = {}
    for tcp_file in ("/proc/net/tcp", "/proc/net/tcp6"):
        if not os.path.exists(tcp_file):
            continue
        try:
            with open(tcp_file, "r", encoding="utf-8", errors="ignore") as tcp_f:
                for tcp_line in tcp_f:
                    tcp_parts = tcp_line.strip().split()
                    if len(tcp_parts) >= 10 and tcp_parts[3] == "0A":
                        inode = tcp_parts[9]
                        hex_port = tcp_parts[1].rsplit(":", 1)[-1]
                        inode_to_port[inode] = int(hex_port, 16)
        except Exception:
            continue
    return inode_to_port


def _discover_linux_proc():
    """Scan /proc for agy processes and collect their listen ports in a single O(N) pass."""
    candidate_ports = set()
    if not os.path.isdir("/proc"):
        return candidate_ports
    inode_to_port = _load_listening_socket_inodes()
    if not inode_to_port:
        return candidate_ports
    try:
        for pid_dir in os.listdir("/proc"):
            if not pid_dir.isdigit():
                continue
            try:
                with open(f"/proc/{pid_dir}/cmdline", "rb") as f:
                    raw = f.read()
                parts = [p.decode("utf-8", errors="ignore") for p in raw.split(b"\x00") if p]
                if not parts:
                    continue
                # Ensure the executable itself is agy or antigravity (not python/sh wrapper)
                exe = os.path.basename(parts[0])
                if exe not in ("agy", "antigravity"):
                    continue

                # Opportunistically cache CSRF token from the same agy process without a second /proc scan
                if not _LSP_FAST_HINT.get("csrf"):
                    try:
                        with open(f"/proc/{pid_dir}/environ", "rb") as ef:
                            for item in ef.read().split(b"\x00"):
                                if item.startswith(b"ANTIGRAVITY_CSRF_TOKEN="):
                                    val = item.split(b"=", 1)[1].decode("utf-8", errors="ignore").strip()
                                    if val:
                                        _LSP_FAST_HINT["csrf"] = val
                                        break
                    except Exception:
                        pass

                fd_dir = f"/proc/{pid_dir}/fd"
                if not os.path.isdir(fd_dir):
                    continue
                for fd in os.listdir(fd_dir):
                    try:
                        link = os.readlink(f"{fd_dir}/{fd}")
                        if "socket:[" not in link:
                            continue
                        inode = link.split("[", 1)[1].rstrip("]")
                        matched_port = inode_to_port.get(inode)
                        if matched_port is not None:
                            candidate_ports.add(matched_port)
                    except Exception:
                        continue
            except Exception:
                continue
    except Exception as e:
        log.warning(f"[quota] /proc scan error: {e}")
    return candidate_ports


def _discover_lsof():
    """Fallback: lsof LISTEN scan filtered by agy / language_server process names (macOS/Linux)."""
    candidate_ports = set()
    try:
        out = subprocess.check_output(
            ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"],
            text=True,
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 9:
                comm = parts[0].lower()
                if not (
                    comm in ("agy", "antigravity")
                    or comm.startswith(("antigrav", "language_"))
                ):
                    continue
                m = re.search(r"127\.0\.0\.1:(\d+)|localhost:(\d+)|\[::1\]:(\d+)", parts[8])
                if m:
                    port = int(m.group(1) or m.group(2) or m.group(3))
                    candidate_ports.add(port)
    except Exception as e:
        log.warning(f"[quota] lsof scan error: {e}")
    return candidate_ports


def _parse_addr_scheme_port(raw_addr: str) -> tuple[Optional[str], Optional[int]]:
    addr = (raw_addr or "").strip()
    if not addr:
        return None, None
    scheme = None
    if addr.startswith("https://"):
        scheme = "https"
        addr = addr[len("https://"):]
    elif addr.startswith("http://"):
        scheme = "http"
        addr = addr[len("http://"):]
    addr = addr.split("/", 1)[0].strip()
    parts = addr.rsplit(":", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return scheme, int(parts[1])
    return scheme, None


def discover_lsp_candidates() -> list[dict]:
    """Discover ordered candidate local LSP endpoints as dicts: {port, scheme, csrf, source}."""
    candidates: list[dict] = []
    seen_ports: set[int] = set()

    def _add(port: Optional[int], scheme: Optional[str] = None, csrf: Optional[str] = None, source: str = "") -> None:
        if port is None or port <= 0 or port in seen_ports:
            return
        seen_ports.add(port)
        candidates.append({"port": port, "scheme": scheme, "csrf": (csrf or "").strip() or None, "source": source})

    # 0. Cached healthy port first (fast path)
    now = time.time()
    with _CACHE_LOCK:
        if _PORT_CACHE and now - _PORT_CACHE[0] < _PORT_CACHE_TTL and _PORT_CACHE[1]:
            hint_scheme = _LSP_FAST_HINT.get("scheme") if _LSP_FAST_HINT.get("port") == _PORT_CACHE[1] else None
            hint_csrf = _LSP_FAST_HINT.get("csrf") if _LSP_FAST_HINT.get("port") == _PORT_CACHE[1] else None
            _add(_PORT_CACHE[1], scheme=hint_scheme, csrf=hint_csrf, source="cache")

    # 1. Explicit env override or Sidecar Desktop LS address
    env_addr = (
        os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        or os.environ.get("FEISHU_DESKTOP_LS_ADDRESS", "").strip()
    )
    env_csrf = (
        os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        or os.environ.get("FEISHU_DESKTOP_CSRF_TOKEN", "").strip()
    )
    if env_addr:
        sch, prt = _parse_addr_scheme_port(env_addr)
        _add(prt, scheme=sch or ("http" if is_desktop_flavor() else None), csrf=env_csrf, source="env_ls_address")

    # 1b. Persisted Sidecar Desktop LS runtime metadata
    try:
        from utils.desktop_bridge import resolve_desktop_ls_credentials
        rt_addr, rt_csrf = resolve_desktop_ls_credentials()
        if rt_addr:
            sch, prt = _parse_addr_scheme_port(rt_addr)
            _add(prt, scheme=sch or "http", csrf=rt_csrf, source="desktop_runtime")
    except Exception:
        pass

    env_port = os.environ.get("ANTIGRAVITY_LSP_PORT", "").strip()
    if env_port.isdigit():
        _add(int(env_port), csrf=env_csrf, source="env_lsp_port")

    # 2. Heartbeat files across active Antigravity homes (Desktop + CLI when in desktop flavor)
    for home_dir in get_antigravity_homes_ordered():
        heartbeat = os.path.join(home_dir, "lsp_port")
        if os.path.exists(heartbeat):
            try:
                with open(heartbeat, "r", encoding="utf-8") as f:
                    p = f.read().strip()
                if p.isdigit():
                    _add(int(p), source="heartbeat")
            except Exception as e:
                log.warning(f"[quota] heartbeat read error ({heartbeat}): {e}")

    # 3. Linux /proc scan (strictly filtered to agy/antigravity executables)
    for p in sorted(_discover_linux_proc()):
        _add(p, source="linux_proc")

    # 4. lsof fallback (macOS/Linux — include ALL listening candidate ports, not just min(ports))
    if not candidates or is_desktop_flavor() or not os.path.isdir("/proc"):
        for p in sorted(_discover_lsof()):
            _add(p, source="lsof")

    return candidates


def discover_lsp_port():
    """Discover the primary local agy LSP port, cached for 5 minutes."""
    global _PORT_CACHE
    now = time.time()
    with _CACHE_LOCK:
        if _PORT_CACHE and now - _PORT_CACHE[0] < _PORT_CACHE_TTL:
            return _PORT_CACHE[1]

    cands = discover_lsp_candidates()
    port = cands[0]["port"] if cands else None
    with _CACHE_LOCK:
        _PORT_CACHE = (now, port)
    return port


def _normalize_quota_response(data) -> Optional[dict]:
    """Normalize quota payload from CLI LSP, Desktop Connect LS, or GetUserStatus into standard groups schema."""
    if not isinstance(data, dict):
        return None

    # Format 1: Standard `{"response": {"groups": [...]}}`
    resp = data.get("response")
    if isinstance(resp, dict) and isinstance(resp.get("groups"), list) and len(resp["groups"]) > 0:
        return data

    # Format 2: Unwrapped Connect JSON `{"groups": [...]}`
    if isinstance(data.get("groups"), list) and len(data["groups"]) > 0:
        return {"response": data}

    # Format 3: Desktop/Codeium LS `GetUserStatus` -> `{"userStatus": {...}}`
    user_status = data.get("userStatus")
    if isinstance(user_status, dict):
        email = str(user_status.get("email") or "").strip()
        if email:
            with _CACHE_LOCK:
                _LSP_ACCOUNT_EMAIL_CACHE["email"] = email
                _LSP_ACCOUNT_EMAIL_CACHE["ts"] = time.time()

        cascade_cfg = user_status.get("cascadeModelConfigData")
        configs = cascade_cfg.get("clientModelConfigs") if isinstance(cascade_cfg, dict) else None
        if isinstance(configs, list) and configs:
            grouped: dict[str, list[dict]] = {}
            for cfg in configs:
                if not isinstance(cfg, dict):
                    continue
                qinfo = cfg.get("quotaInfo")
                if not isinstance(qinfo, dict) or "remainingFraction" not in qinfo:
                    continue
                label = str(cfg.get("label") or "").strip()
                if not label:
                    moa = cfg.get("modelOrAlias")
                    if isinstance(moa, dict):
                        label = str(moa.get("model") or moa.get("alias") or "").strip()
                if not label:
                    label = "Model"
                low = label.lower()
                if "argon" in low:
                    gname = "Argon"
                elif "gemini" in low:
                    gname = "Gemini"
                elif any(k in low for k in ("claude", "gpt", "opus", "sonnet", "o1", "o3", "o4")):
                    gname = "Claude / 3P"
                else:
                    gname = "Antigravity"
                try:
                    rem = float(qinfo.get("remainingFraction", 0.0))
                except Exception:
                    continue
                bucket = {
                    "displayName": label,
                    "remainingFraction": rem,
                }
                if qinfo.get("resetTime"):
                    bucket["resetTime"] = str(qinfo["resetTime"])
                grouped.setdefault(gname, []).append(bucket)

            if grouped:
                groups = [{"displayName": gn, "buckets": bs} for gn, bs in grouped.items()]
                return {"response": {"groups": groups}}

    return None


def _probe_lsp(port, *, csrf_candidates: Optional[list[str]] = None, scheme_hint: Optional[str] = None):
    """Query local CLI/Desktop LSP Connect endpoints for quota summary."""
    try:
        metadata_payload = b'{"metadata": {"ideName": "antigravity", "extensionName": "antigravity"}}'
        now = time.time()

        tokens_to_try: list[Optional[str]] = []
        if csrf_candidates:
            for t in csrf_candidates:
                if t and t not in tokens_to_try:
                    tokens_to_try.append(t)
        hint_csrf = _LSP_FAST_HINT["csrf"] if (_LSP_FAST_HINT.get("csrf") and now - _LSP_FAST_HINT.get("ts", 0) < 300) else None
        if hint_csrf and hint_csrf not in tokens_to_try:
            tokens_to_try.insert(0, hint_csrf)
        if not tokens_to_try:
            for t in _get_csrf_tokens():
                if t not in tokens_to_try:
                    tokens_to_try.append(t)
        if not tokens_to_try:
            tokens_to_try.append(None)

        local_ctx = ssl._create_unverified_context()
        if scheme_hint in ("http", "https"):
            preferred = scheme_hint
        elif _LSP_FAST_HINT.get("port") == port and _LSP_FAST_HINT.get("scheme") in ("http", "https"):
            preferred = _LSP_FAST_HINT["scheme"]
        elif is_desktop_flavor():
            preferred = "http"
        else:
            preferred = "https"
        schemes = (preferred, "http" if preferred == "https" else "https")

        rpc_paths = (
            "exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary",
            "exa.language_server_pb.LanguageServerService/GetUserStatus",
        )

        for scheme in schemes:
            ctx = local_ctx if scheme == "https" else None
            scheme_conn_refused = False
            for csrf in tokens_to_try[:3]:
                headers = {
                    "Content-Type": "application/json",
                    "Connect-Protocol-Version": "1",
                }
                if csrf:
                    headers["x-codeium-csrf-token"] = csrf
                    headers["x-antigravity-csrf-token"] = csrf

                for rpc_path in rpc_paths:
                    try:
                        url = f"{scheme}://127.0.0.1:{port}/{rpc_path}"
                        req = urllib.request.Request(
                            url,
                            data=metadata_payload,
                            headers=headers,
                            method="POST",
                        )
                        with urllib.request.urlopen(req, context=ctx, timeout=2.5) as response:
                            raw_data = json.loads(response.read().decode())
                            normalized = _normalize_quota_response(raw_data)
                            if normalized:
                                _LSP_FAST_HINT["port"] = port
                                _LSP_FAST_HINT["scheme"] = scheme
                                _LSP_FAST_HINT["csrf"] = csrf
                                _LSP_FAST_HINT["ts"] = now
                                return normalized
                    except Exception as exc:
                        err_s = str(exc).lower()
                        if any(k in err_s for k in ("connection refused", "wrong version number", "eof occurred", "timed out")):
                            scheme_conn_refused = True
                            break
                        continue
                if scheme_conn_refused:
                    break
    except Exception as e:
        log.warning(f"[quota] LSP probe on port {port} failed: {e}")
    return None


def _fetch_remote_fallback():
    """Fallback: use the local OAuth token against the Google quota API."""
    desktop_mode = is_desktop_flavor()
    token_paths = get_oauth_token_paths() if desktop_mode else [get_oauth_token_path()]
    for token_path in token_paths:
        if not token_path or not os.path.exists(token_path):
            continue
        try:
            with open(token_path, "r", encoding="utf-8") as f:
                token_info = json.load(f)
            if not isinstance(token_info, dict):
                continue
            tok_obj = token_info.get("token") if isinstance(token_info.get("token"), dict) else token_info
            access_token = str((tok_obj or {}).get("access_token") or "").strip()
            if not access_token:
                continue
            log.info(f"[quota] remote fallback using token {access_token[:6]}... ({os.path.basename(os.path.dirname(token_path))})")
            url = "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary"
            surface = "desktop" if desktop_mode else "cli"
            user_agent = f"antigravity/{surface}/{get_agy_version()}"
            req = urllib.request.Request(
                url,
                data=b'{"project":"high-battery-8d2jw"}',
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                    "User-Agent": user_agent,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, context=_ssl_context(insecure_allowed=False), timeout=8) as response:
                api_data = json.loads(response.read().decode())
                if isinstance(api_data, dict):
                    return {"response": api_data}
        except Exception as e:
            log.error(f"[quota] remote fallback failed ({token_path}): {e}")
    return None


def _merge_quota_responses(primary, secondary):
    """Merge primary and secondary quota summaries so no model group is lost."""
    if not primary:
        return secondary
    if not secondary:
        return primary

    p_groups = primary.get("response", {}).get("groups", [])
    s_groups = secondary.get("response", {}).get("groups", [])

    p_names = {g.get("displayName") for g in p_groups if isinstance(g, dict)}
    merged = list(p_groups)
    for g in s_groups:
        if isinstance(g, dict) and g.get("displayName") not in p_names:
            merged.append(g)

    result = dict(primary)
    result["response"] = dict(primary.get("response", {}))
    result["response"]["groups"] = merged
    return result


def get_cached_quota_snapshot(max_age: float = 120.0) -> Optional[dict]:
    """Return in-memory cached quota dict without any I/O if fresher than max_age seconds."""
    with _CACHE_LOCK:
        cached = _QUOTA_RESULT_CACHE.get("data")
        ts = float(_QUOTA_RESULT_CACHE.get("ts") or 0.0)
    if cached and (time.time() - ts) <= max_age:
        return cached
    return None


def get_group_min_remaining_pct(quota_data: Optional[dict], model_hint: str) -> Optional[float]:
    """Return minimum remaining quota percentage (0.0~100.0) for a model family, or None if unavailable."""
    target_groups = _find_target_quota_groups(quota_data, model_hint)
    if not target_groups:
        return None
    pcts = []
    for g in target_groups:
        for b in (g.get("buckets") or []):
            if isinstance(b, dict) and "remainingFraction" in b:
                try:
                    pcts.append(round(float(b["remainingFraction"]) * 100.0, 1))
                except Exception:
                    pass
    return min(pcts) if pcts else None


def fetch_quota(force_refresh: bool = False):
    """Return quota data dict (or None). Uses local LSP first, remote fallback, and merges if needed.
    Preserves port/version/CSRF warm caches even on force_refresh=True (no destructive module reload).
    """
    global _PORT_CACHE
    now = time.time()
    with _CACHE_LOCK:
        if not force_refresh and _QUOTA_RESULT_CACHE["data"] and (now - _QUOTA_RESULT_CACHE["ts"]) < _QUOTA_RESULT_CACHE_TTL:
            return _QUOTA_RESULT_CACHE["data"]

    local_data = None
    if force_refresh:
        with _CACHE_LOCK:
            _PORT_CACHE = None

    candidates = discover_lsp_candidates()
    all_csrf = _get_csrf_tokens()
    matched_port = None
    for cand in candidates[:8]:
        port = cand["port"]
        csrf_list = []
        if cand.get("csrf"):
            csrf_list.append(cand["csrf"])
        for t in all_csrf:
            if t not in csrf_list:
                csrf_list.append(t)
        probed = _probe_lsp(port, csrf_candidates=csrf_list or None, scheme_hint=cand.get("scheme"))
        if probed and "response" in probed:
            local_data = probed
            matched_port = port
            break

    if local_data and "response" in local_data:
        with _CACHE_LOCK:
            if matched_port is not None:
                _PORT_CACHE = (time.time(), matched_port)
        groups = local_data["response"].get("groups", [])
        has_argon = any("argon" in g.get("displayName", "").lower() for g in groups if isinstance(g, dict))
        # If local probe returned Gemini, 3P, and Argon groups, it is complete
        if len(groups) >= 3 or (len(groups) >= 2 and has_argon):
            with _CACHE_LOCK:
                _QUOTA_RESULT_CACHE["data"] = local_data
                _QUOTA_RESULT_CACHE["ts"] = time.time()
            return local_data
    else:
        with _CACHE_LOCK:
            _PORT_CACHE = None

    remote_data = _fetch_remote_fallback()
    if not local_data:
        final_res = remote_data
    elif not remote_data:
        final_res = local_data
    else:
        final_res = _merge_quota_responses(local_data, remote_data)

    if final_res:
        with _CACHE_LOCK:
            _QUOTA_RESULT_CACHE["data"] = final_res
            _QUOTA_RESULT_CACHE["ts"] = time.time()
    return final_res


def format_duration(seconds: int) -> str:
    """Format duration in seconds to Antigravity style 'XhXmXs' (e.g. 1h50m17s, 4h40m18s)."""
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)

    parts = []
    if days > 0:
        parts.append(f"{days}d")
    if hours > 0:
        parts.append(f"{hours}h")
    elif days > 0:
        parts.append("0h")
    if minutes > 0:
        parts.append(f"{minutes}m")
    elif hours > 0 or days > 0:
        parts.append("0m")
    parts.append(f"{secs}s")
    return "".join(parts)


def _find_target_quota_groups(quota_data: Optional[dict], model_name: str = "") -> list:
    """Resolve matching quota groups for the given model name."""
    if not quota_data or "response" not in quota_data or "groups" not in quota_data["response"]:
        return []

    from config import DEFAULT_MODEL
    effective_model = model_name
    if not effective_model or effective_model in ("Default", "默认"):
        effective_model = DEFAULT_MODEL

    groups = quota_data["response"].get("groups", [])
    model_lower = (effective_model or "").lower()

    target_groups = []
    for g in groups:
        if not isinstance(g, dict):
            continue
        d_name = g.get("displayName", "").lower()
        desc = g.get("description", "").lower()
        if "argon" in model_lower:
            if "argon" in d_name or "argon" in desc:
                target_groups.append(g)
        elif "gemini" in model_lower:
            if ("gemini" in d_name or "gemini" in desc) and "argon" not in d_name:
                target_groups.append(g)
        elif any(k in model_lower for k in ["claude", "gpt", "3p"]):
            if any(k in d_name or k in desc for k in ["claude", "gpt", "3p"]):
                target_groups.append(g)

    return target_groups


def get_reset_duration_for_model(quota_data: Optional[dict], model_name: str = "") -> Optional[str]:
    """Calculate soonest reset duration string for the given model from quota data."""
    if not quota_data or "response" not in quota_data or "groups" not in quota_data["response"]:
        return None

    groups = quota_data["response"].get("groups", [])
    target_groups = _find_target_quota_groups(quota_data, model_name)

    if not target_groups:
        # Default to Gemini group if not specifically requested Claude/GPT
        target_groups = [g for g in groups if "gemini" in g.get("displayName", "").lower()] or groups

    now_utc = datetime.now(timezone.utc)
    soonest_seconds = None

    # Priority 1: buckets that are exhausted (remainingFraction <= 0.05)
    exhausted_buckets = []
    for g in target_groups:
        for b in g.get("buckets", []):
            if b.get("remainingFraction", 1.0) <= 0.05:
                exhausted_buckets.append(b)

    candidates = exhausted_buckets if exhausted_buckets else [b for g in target_groups for b in g.get("buckets", [])]

    for b in candidates:
        reset_time_str = b.get("resetTime")
        if reset_time_str:
            try:
                dt = datetime.fromisoformat(reset_time_str.replace("Z", "+00:00"))
                diff = int((dt - now_utc).total_seconds())
                if diff > 0:
                    if soonest_seconds is None or diff < soonest_seconds:
                        soonest_seconds = diff
            except Exception:
                pass

    if soonest_seconds is not None and soonest_seconds > 0:
        return format_duration(soonest_seconds)
    return None


def is_quota_error(text: str) -> bool:
    """Check if the text represents a quota exhaustion error."""
    if not text:
        return False
    lower = text.lower()
    quota_signatures = [
        "individual quota reached",
        "resource_exhausted",
        "quota reached",
        "quota exceeded",
        "exceeded your current quota",
        "rate limit exceeded",
    ]
    return any(sig in lower for sig in quota_signatures)


def extract_quota_duration_from_text(text: str) -> Optional[str]:
    """Extract 'Resets in X' from raw error text."""
    if not text:
        return None
    m = re.search(r'Resets in\s+([0-9a-zA-Z]+)', text, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return None


def check_latest_agy_log_for_quota_error(max_lines: int = 50) -> Optional[str]:
    """Scan the tail of the latest agy / desktop log file for quota errors."""
    try:
        files = []
        for home_dir in get_antigravity_homes_ordered():
            log_dir = os.path.join(home_dir, "log")
            if os.path.isdir(log_dir):
                files.extend(glob.glob(os.path.join(log_dir, "*.log")))
        if not files:
            return None
        latest_file = max(files, key=os.path.getmtime)
        if time.time() - os.path.getmtime(latest_file) > 120:
            return None
        with open(latest_file, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
            for line in reversed(lines[-max_lines:]):
                if is_quota_error(line):
                    return line.strip()
    except Exception as e:
        log.warning(f"[quota] Failed to check latest agy log: {e}")
    return None


async def is_model_quota_healthy(model_name: str = "", min_fraction: float = 0.01) -> Optional[bool]:
    """Return True if all quota buckets for model_name are above min_fraction, False if exhausted, None if unknown."""
    try:
        quota_data = await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(None, fetch_quota),
            timeout=5.0,
        )
        target_groups = _find_target_quota_groups(quota_data, model_name)
        if not target_groups:
            return None
        buckets = [b for g in target_groups for b in g.get("buckets", []) if isinstance(b, dict)]
        if not buckets:
            return None
        return all(float(b.get("remainingFraction", 1.0)) > min_fraction for b in buckets)
    except Exception as e:
        log.warning(f"[quota] is_model_quota_healthy error for {model_name}: {e}")
        return None


async def detect_and_format_quota_error(raw_text: str = "", model: str = "") -> Optional[str]:
    """Detect if quota is exhausted and format standard Antigravity message.
    Returns: '⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 1h50m17s.'
    or None if not a quota error.
    """
    text_to_check = raw_text or ""
    quota_detected = is_quota_error(text_to_check)
    extracted_duration = extract_quota_duration_from_text(text_to_check)

    # If duration not found yet, check latest agy log file
    if not extracted_duration:
        log_line = check_latest_agy_log_for_quota_error()
        if log_line:
            quota_detected = True
            extracted_duration = extract_quota_duration_from_text(log_line)

    # If still not detected or no duration, check live quota API
    if not quota_detected:
        try:
            quota_data = await asyncio.get_running_loop().run_in_executor(None, fetch_quota)
            for g in _find_target_quota_groups(quota_data, model):
                for b in g.get("buckets", []):
                    if b.get("remainingFraction", 1.0) <= 0.0:
                        quota_detected = True
                        break
        except Exception as e:
            log.warning(f"[quota] API check error: {e}")

    if not quota_detected:
        return None

    # If duration is still missing, calculate it from quota API
    if not extracted_duration:
        try:
            quota_data = await asyncio.get_running_loop().run_in_executor(None, fetch_quota)
            extracted_duration = get_reset_duration_for_model(quota_data, model)
        except Exception as e:
            log.warning(f"[quota] duration calculation error: {e}")

    if extracted_duration:
        return f"⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in {extracted_duration}."
    return "⚠ Individual quota reached. Please upgrade your subscription to increase your limits."

