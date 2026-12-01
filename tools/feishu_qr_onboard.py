#!/usr/bin/env python3
"""Feishu / Lark Open Platform QR-code onboarding CLI.

Uses the official `https://accounts.feishu.cn/oauth/v1/app/registration` flow
(`action=init` -> `action=begin` -> terminal QR code -> `action=poll`) to create
a Feishu bot app with Bot capability enabled and obtain `FEISHU_APP_ID` / `FEISHU_APP_SECRET`
automatically without manual Developer Console clicking.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Optional, Tuple

REGISTRATION_ENDPOINTS = {
    "feishu": "https://accounts.feishu.cn/oauth/v1/app/registration",
    "lark": "https://accounts.larksuite.com/oauth/v1/app/registration",
}


def _post_form(url: str, params: Dict[str, str], *, timeout: float = 10.0) -> Tuple[int, Dict[str, Any]]:
    body = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return int(resp.status), json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="ignore") if exc.fp else ""
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            data = {"error": raw or f"http_{exc.code}"}
        return int(exc.code), data


def render_qr_terminal(url: str) -> str:
    """Render a compact Unicode half-block QR code for terminal display."""
    try:
        import qrcode  # type: ignore

        qr = qrcode.QRCode(border=2)
        qr.add_data(url)
        qr.make(fit=True)
        matrix = qr.get_matrix()
        rows = len(matrix)
        lines = []
        # Pair 2 vertical modules per terminal row using Unicode half-blocks
        for r in range(0, rows, 2):
            row_chars = []
            top_row = matrix[r]
            bot_row = matrix[r + 1] if r + 1 < rows else [False] * len(top_row)
            for top, bot in zip(top_row, bot_row):
                if top and bot:
                    row_chars.append(" ")
                elif top and not bot:
                    row_chars.append("▄")
                elif not top and bot:
                    row_chars.append("▀")
                else:
                    row_chars.append("█")
            lines.append("".join(row_chars))
        return "\n".join(lines)
    except Exception:
        pass

    qrencode_bin = shutil.which("qrencode")
    if qrencode_bin:
        try:
            proc = subprocess.run(
                [qrencode_bin, "-t", "ANSIUTF8", "-m", "1", url],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.rstrip()
        except Exception:
            pass
    return ""


def write_env_credentials(env_path: str, app_id: str, app_secret: str, *, flavor: str = "") -> str:
    """Safely upsert FEISHU_APP_ID / FEISHU_APP_SECRET into an env file atomically."""
    abs_path = os.path.abspath(os.path.expanduser(env_path))
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    existing_lines = []
    if os.path.isfile(abs_path):
        with open(abs_path, "r", encoding="utf-8", errors="ignore") as f:
            existing_lines = f.read().splitlines()

    updates = {
        "FEISHU_APP_ID": app_id.strip(),
        "FEISHU_APP_SECRET": app_secret.strip(),
    }
    if flavor:
        updates["FEISHU_BOT_FLAVOR"] = flavor.strip()

    seen = set()
    out_lines = []
    for line in existing_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in updates:
                out_lines.append(f"{k}={updates[k]}")
                seen.add(k)
                continue
        out_lines.append(line)

    for k, v in updates.items():
        if k not in seen:
            out_lines.append(f"{k}={v}")

    tmp_path = abs_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines) + "\n")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, abs_path)
    return abs_path


def run_qr_registration(
    *,
    domain: str = "feishu",
    timeout_seconds: int = 300,
    post_fn: Callable[[str, Dict[str, str]], Tuple[int, Dict[str, Any]]] = _post_form,
    sleep_fn: Callable[[float], None] = time.sleep,
    qr_printer: Optional[Callable[[str, str, str], None]] = None,
) -> Dict[str, str]:
    """Execute init -> begin -> poll against Feishu/Lark app registration endpoint."""
    endpoint = REGISTRATION_ENDPOINTS.get(domain.lower(), REGISTRATION_ENDPOINTS["feishu"])

    st1, init_data = post_fn(endpoint, {"action": "init"})
    if st1 != 200 or not init_data.get("nonce"):
        raise RuntimeError(f"初始化扫码会话失败 (HTTP {st1}): {init_data.get('error') or init_data}")

    st2, begin_data = post_fn(
        endpoint,
        {
            "action": "begin",
            "nonce": str(init_data["nonce"]),
            "archetype": "PersonalAgent",
            "auth_method": "client_secret",
            "request_user_info": "open_id",
        },
    )
    device_code = str(begin_data.get("device_code") or "").strip()
    verify_url = str(begin_data.get("verification_uri_complete") or begin_data.get("verification_uri") or "").strip()
    user_code = str(begin_data.get("user_code") or "").strip()
    if st2 != 200 or not device_code or not verify_url:
        raise RuntimeError(f"获取扫码链接失败 (HTTP {st2}): {begin_data.get('error') or begin_data}")

    if qr_printer is not None:
        qr_printer(verify_url, user_code, domain)
    else:
        qr_art = render_qr_terminal(verify_url)
        print("\n==========================================")
        print("📱 请使用手机「飞书」App 扫描下方二维码一键创建并配置机器人：")
        print("==========================================")
        if qr_art:
            print(qr_art)
        else:
            print("（当前终端未安装 qrcode，可直接复制下方链接到飞书或浏览器打开）")
        print(f"\n🔗 授权链接: {verify_url}")
        if user_code:
            print(f"🔑 确认码: {user_code}")
        print(f"⏳ 等待手机端扫码确认（超时 {timeout_seconds} 秒，按 Ctrl+C 可取消）...\n")

    interval = max(2, int(begin_data.get("interval") or 5))
    expires_in = int(begin_data.get("expires_in") or timeout_seconds)
    deadline = time.monotonic() + min(timeout_seconds, expires_in)

    while time.monotonic() < deadline:
        sleep_fn(interval)
        st3, poll_data = post_fn(
            endpoint,
            {"action": "poll", "device_code": device_code},
        )
        if st3 == 200 and poll_data.get("client_id") and poll_data.get("client_secret"):
            user_info = poll_data.get("user_info") if isinstance(poll_data.get("user_info"), dict) else {}
            return {
                "app_id": str(poll_data["client_id"]).strip(),
                "app_secret": str(poll_data["client_secret"]).strip(),
                "open_id": str(user_info.get("open_id") or "").strip(),
            }

        err = str(poll_data.get("error") or "").strip()
        if err == "authorization_pending":
            continue
        if err == "slow_down":
            interval += 5
            continue
        if err in ("access_denied", "expired_token"):
            raise RuntimeError(f"扫码授权未完成: {err}")
        if st3 >= 500:
            continue
        if err:
            raise RuntimeError(f"扫码轮询返回错误 (HTTP {st3}): {err}")

    raise TimeoutError("等待飞书扫码超时，请重试或改为手动输入 App ID / App Secret。")


def main() -> int:
    parser = argparse.ArgumentParser(description="飞书开放平台扫码一键创建并配置机器人凭据")
    parser.add_argument("--env-file", default=".env", help="写入凭据的目标 .env 文件路径")
    parser.add_argument("--domain", choices=["feishu", "lark"], default="feishu", help="平台版本：feishu(国内) 或 lark(海外)")
    parser.add_argument("--flavor", default="", help="可选：写入 FEISHU_BOT_FLAVOR (cli|desktop)")
    parser.add_argument("--timeout", type=int, default=300, help="等待扫码确认的超时秒数")
    args = parser.parse_args()

    try:
        creds = run_qr_registration(domain=args.domain, timeout_seconds=args.timeout)
        saved = write_env_credentials(
            args.env_file,
            creds["app_id"],
            creds["app_secret"],
            flavor=args.flavor,
        )
        masked_id = creds["app_id"][:8] + "…" if len(creds["app_id"]) > 8 else creds["app_id"]
        print(f"✅ 飞书机器人创建并授权成功！App ID: {masked_id}")
        print(f"✅ 已安全写入配置文件: {saved}")
        return 0
    except KeyboardInterrupt:
        print("\n⚠️ 已取消飞书扫码配置。")
        return 130
    except Exception as exc:
        print(f"❌ 飞书扫码配置失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
