#!/usr/bin/env python3
"""One-step installer for running antigravity-feishu-bot on Antigravity 2.0 Desktop App."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

try:
    import config as _bot_config  # type: ignore
except Exception:
    _bot_config = None

SIDECAR_KEY = "feishu-bridge/feishu-bot-desktop"
LEGACY_SIDECAR_KEY = "feishu-bridge/feishu-bot"


def _get_antigravity_config_dir() -> str:
    if _bot_config is not None and hasattr(_bot_config, "get_antigravity_config_dir"):
        return _bot_config.get_antigravity_config_dir()
    raw = os.getenv("ANTIGRAVITY_CONFIG_DIR", "").strip()
    if raw:
        return os.path.abspath(os.path.expanduser(raw))
    return os.path.expanduser("~/.gemini/config")


def find_agy() -> str:
    if _bot_config is not None and hasattr(_bot_config, "find_antigravity_bin"):
        found = _bot_config.find_antigravity_bin()
        if found:
            return found
    for name in ("agy", "antigravity"):
        p = shutil.which(name)
        if p:
            return p
    return ""


def ensure_sidecar_config(config_dir: str, bot_dir: str, project_id: str = "", enable: bool = True) -> str:
    os.makedirs(config_dir, exist_ok=True)
    cfg_path = os.path.join(config_dir, "config.json")
    data = {}
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except Exception as exc:
            raise RuntimeError(f"无法解析现有 {cfg_path}: {exc}") from exc

    sidecars = data.setdefault("sidecars", {})
    if not isinstance(sidecars, dict):
        sidecars = {}
        data["sidecars"] = sidecars

    # Migrate legacy key if present
    legacy = sidecars.pop(LEGACY_SIDECAR_KEY, None)
    entry = sidecars.get(SIDECAR_KEY)
    if not isinstance(entry, dict):
        entry = legacy if isinstance(legacy, dict) else {}

    entry["enabled"] = bool(enable)
    env_map = entry.get("env") if isinstance(entry.get("env"), dict) else {}
    env_map["FEISHU_BOT_DIR"] = os.path.abspath(bot_dir)
    env_map["FEISHU_BOT_FLAVOR"] = "desktop"
    entry["env"] = env_map
    if project_id:
        entry["projectId"] = project_id
    sidecars[SIDECAR_KEY] = entry

    tmp_path = cfg_path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp_path, cfg_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return cfg_path


def sync_plugin_dir_fallback(plugin_dir: str, cfg_dir: str, enable: bool = True) -> str:
    """Ensure feishu-bridge plugin & sidecar files are installed under cfg_dir even when CLI `agy` is absent."""
    plugins_root = os.path.join(cfg_dir, "plugins", "feishu-bridge")
    if not enable:
        if os.path.isdir(plugins_root):
            shutil.rmtree(plugins_root, ignore_errors=True)
        return plugins_root
    os.makedirs(os.path.dirname(plugins_root), exist_ok=True)
    shutil.copytree(plugin_dir, plugins_root, dirs_exist_ok=True)
    copied_sh = os.path.join(plugins_root, "sidecars", "feishu-bot-desktop", "run_sidecar.sh")
    if os.path.isfile(copied_sh):
        os.chmod(copied_sh, 0o755)
    return plugins_root


def main():
    parser = argparse.ArgumentParser(description="安装并配置 Antigravity 2.0 桌面端 Feishu Bot Desktop Sidecar 插件")
    parser.add_argument("--project-id", default="", help="可选：Antigravity 桌面端默认 projectId")
    parser.add_argument("--disable", action="store_true", help="停用桌面端 Sidecar 配置")
    parser.add_argument("--dry-run", action="store_true", help="仅检查与校验插件，不写入本机配置")
    args = parser.parse_args()

    plugin_dir = os.path.join(BASE_DIR, "desktop_plugin", "feishu-bridge")
    sh_path = os.path.join(plugin_dir, "sidecars", "feishu-bot-desktop", "run_sidecar.sh")
    if os.path.isfile(sh_path):
        os.chmod(sh_path, 0o755)

    agy_bin = find_agy()
    print(f"[1/3] 仓库目录: {BASE_DIR}")
    print(f"[1/3] Antigravity CLI/App 引擎: {agy_bin or '未检测到独立 CLI（将使用目录直装模式注册桌面端插件）'}")

    cli_installed = False
    if agy_bin:
        val = subprocess.run(
            [agy_bin, "plugin", "validate", "--strict", plugin_dir],
            capture_output=True,
            text=True,
            timeout=20,
        )
        print(f"[2/3] plugin validate rc={val.returncode}")
        if val.stdout.strip():
            print(val.stdout.strip())
        if val.stderr.strip():
            print(val.stderr.strip())
        if val.returncode != 0:
            sys.exit(val.returncode)

        if not args.dry_run and not args.disable:
            inst = subprocess.run(
                [agy_bin, "plugin", "install", plugin_dir],
                capture_output=True,
                text=True,
                timeout=20,
            )
            print(f"[2/3] plugin install rc={inst.returncode}")
            if inst.stdout.strip():
                print(inst.stdout.strip())
            if inst.returncode == 0:
                cli_installed = True
            else:
                if inst.stderr.strip():
                    print(inst.stderr.strip(), file=sys.stderr)
                print("⚠️ agy plugin install 返回非零退出码，回退至目录直装同步。", file=sys.stderr)

    if args.dry_run:
        print("[3/3] --dry-run 模式：跳过写入 ~/.gemini/config/config.json")
        return

    cfg_dir = _get_antigravity_config_dir()
    if args.disable or not cli_installed:
        copied_dir = sync_plugin_dir_fallback(plugin_dir, cfg_dir, enable=(not args.disable))
        action_txt = "已清理插件目录" if args.disable else "已同步桌面端插件目录"
        print(f"[2/3] {action_txt}: {copied_dir}")

    cfg_path = ensure_sidecar_config(cfg_dir, BASE_DIR, project_id=args.project_id, enable=(not args.disable))
    state_label = "已停用" if args.disable else "已启用"
    print(f"[3/3] {state_label} 桌面端 Sidecar ({SIDECAR_KEY}): {cfg_path}")
    if not args.disable:
        print("✅ 完成！请打开或重启 Antigravity 2.0 桌面端以启动 feishu-bot-desktop Sidecar。")


if __name__ == "__main__":
    main()
