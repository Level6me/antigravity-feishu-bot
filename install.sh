#!/bin/bash

# ==========================================
# Antigravity Feishu Bot 跨平台一键部署脚本
# 支持自动检测 Antigravity CLI 版 / 桌面版 / 双版本共存，并严格区分服务名
# ==========================================

set -e

OS_NAME="$(uname -s)"
CLI_SERVICE_NAME="feishu-bot"
CLI_DAEMON_NAME="agy-daemon"
DESKTOP_PM2_NAME="feishu-bot-desktop"
DESKTOP_SIDECAR_ID="feishu-bridge/feishu-bot-desktop"

# --- Antigravity 版本检测（CLI 版 / 桌面版 / 双版本共存） ---
HAS_CLI=false
CLI_BIN=""
CLI_VER=""
HAS_DESKTOP=false
DESKTOP_TARGET=""
DETECTED_MODE="none"

detect_antigravity_editions() {
    HAS_CLI=false
    CLI_BIN=""
    CLI_VER=""
    HAS_DESKTOP=false
    DESKTOP_TARGET=""

    local cli_candidates=()
    if command -v agy >/dev/null 2>&1; then
        cli_candidates+=("$(command -v agy)")
    fi
    cli_candidates+=(
        "$HOME/.local/bin/agy"
        "/opt/homebrew/bin/agy"
        "/usr/local/bin/agy"
        "$HOME/.npm-global/bin/agy"
    )
    for c in "${cli_candidates[@]}"; do
        if [ -n "$c" ] && [ -x "$c" ]; then
            # 排除桌面端 .app 包内附带的二进制，以区分独立 CLI 版
            if [[ "$c" != *".app/Contents/"* ]]; then
                HAS_CLI=true
                CLI_BIN="$c"
                CLI_VER="$("$c" --version 2>/dev/null | head -n 1 || echo "unknown")"
                break
            fi
        fi
    done
    if [ "$HAS_CLI" = false ] && [ -d "${ANTIGRAVITY_HOME:-$HOME/.gemini/antigravity-cli}" ]; then
        HAS_CLI=true
        CLI_VER="data-dir-detected"
    fi

    local desktop_candidates=(
        "/Applications/Antigravity.app"
        "$HOME/Applications/Antigravity.app"
        "/opt/Antigravity"
        "/usr/share/antigravity"
    )
    for d in "${desktop_candidates[@]}"; do
        if [ -e "$d" ]; then
            HAS_DESKTOP=true
            DESKTOP_TARGET="$d"
            break
        fi
    done
    if [ "$HAS_DESKTOP" = false ] && command -v antigravity >/dev/null 2>&1; then
        local ag_bin
        ag_bin="$(command -v antigravity)"
        if [ -n "$ag_bin" ] && [ "$ag_bin" != "$CLI_BIN" ]; then
            HAS_DESKTOP=true
            DESKTOP_TARGET="$ag_bin"
        fi
    fi
    if [ "$HAS_DESKTOP" = false ] && [ -d "${ANTIGRAVITY_DESKTOP_HOME:-$HOME/.gemini/antigravity}" ]; then
        HAS_DESKTOP=true
        DESKTOP_TARGET="${ANTIGRAVITY_DESKTOP_HOME:-$HOME/.gemini/antigravity}"
    fi

    if [ "$HAS_CLI" = true ] && [ "$HAS_DESKTOP" = true ]; then
        DETECTED_MODE="both"
    elif [ "$HAS_DESKTOP" = true ]; then
        DETECTED_MODE="desktop"
    elif [ "$HAS_CLI" = true ]; then
        DETECTED_MODE="cli"
    else
        DETECTED_MODE="none"
    fi
}

print_detection_summary() {
    echo "🔎 Antigravity 环境检测结果："
    if [ "$HAS_CLI" = true ]; then
        echo "   • CLI 版    : ✅ 已安装 (${CLI_BIN:-数据目录} | 版本: ${CLI_VER:-未知})"
    else
        echo "   • CLI 版    : ❌ 未检测到"
    fi
    if [ "$HAS_DESKTOP" = true ]; then
        echo "   • 桌面版    : ✅ 已安装 (${DESKTOP_TARGET})"
    else
        echo "   • 桌面版    : ❌ 未检测到"
    fi
    echo "   • 判定模式  : ${DETECTED_MODE}"
}

start_or_restart_pm2_service() {
    local svc_name="$1"
    local entry_py="$2"
    shift 2
    local env_pairs=("$@")
    local py_exec="venv/bin/python3"
    if [ -x "$py_exec" ]; then
        :
    else
        py_exec="python3"
    fi
    if pm2 describe "$svc_name" >/dev/null 2>&1; then
        env "${env_pairs[@]}" pm2 restart "$svc_name" --update-env
        echo "✅ PM2 服务已重启: $svc_name"
    else
        env "${env_pairs[@]}" pm2 start "$py_exec" --name "$svc_name" -- "$entry_py"
        echo "✅ PM2 服务已启动: $svc_name"
    fi
}

ensure_pm2_installed() {
    if command -v pm2 &> /dev/null; then
        return 0
    fi
    echo "⚠️ 未检测到 pm2，准备尝试自动安装 Node.js / npm / pm2..."
    if [ "$OS_NAME" = "Darwin" ]; then
        if ! command -v npm &> /dev/null; then
            if command -v brew &> /dev/null; then
                brew install node
            else
                echo "❌ 错误: 未检测到 npm 与 Homebrew，请先安装 Node.js 后重试。"
                return 1
            fi
        fi
        npm install -g pm2
    else
        if ! command -v npm &> /dev/null; then
            if command -v apt-get &> /dev/null; then
                sudo apt-get update
                sudo apt-get install -y nodejs npm
            else
                echo "❌ 错误: 未找到 apt-get，无法自动安装 nodejs 和 npm。请手动安装后重试。"
                return 1
            fi
        fi
        sudo npm install -g pm2
    fi
    if ! command -v pm2 &> /dev/null; then
        echo "❌ 错误: pm2 自动安装失败，请手动执行 npm install -g pm2"
        return 1
    fi
    echo "✅ pm2 自动安装成功。"
    return 0
}

deploy_cli_edition() {
    echo ""
    echo "🚀 [CLI 版部署] 服务名: ${CLI_SERVICE_NAME} + ${CLI_DAEMON_NAME}"
    ensure_pm2_installed || exit 1
    start_or_restart_pm2_service "$CLI_SERVICE_NAME" "main.py" "FEISHU_BOT_FLAVOR=cli"
    start_or_restart_pm2_service "$CLI_DAEMON_NAME" "agy_daemon.py" "FEISHU_BOT_FLAVOR=cli"
}

deploy_desktop_edition() {
    local is_coexist="${1:-false}"
    echo ""
    echo "🖥️ [桌面版部署] Sidecar: ${DESKTOP_SIDECAR_ID} | PM2 备选: ${DESKTOP_PM2_NAME}"

    if [ "$is_coexist" = true ] && [ ! -f ".env.desktop" ]; then
        echo "------------------------------------------"
        echo "💡 检测到 CLI 版与桌面版双版本共存："
        echo "   • 如果希望两个版本【同时在线】，建议为桌面版配置独立的飞书机器人凭据 (.env.desktop + 独立数据库 antigravity_bot_desktop.db)。"
        echo "   • 若留空跳过，桌面版将共享 .env（请勿同时运行两个同 AppID 实例以免争抢飞书消息）。"
        read -p "是否为桌面版单独配置 .env.desktop？[y/N]: " setup_desktop_env
        if [[ "$setup_desktop_env" =~ ^[Yy]$ ]]; then
            configure_feishu_env_file ".env.desktop" "desktop" || true
        fi
    fi

    # 1. 注册 Antigravity 2.0 原生桌面端插件与 Sidecar (feishu-bridge/feishu-bot-desktop)
    local sidecar_ok=false
    if [ -f "tools/install_macos_desktop.py" ]; then
        echo "🧩 正在安装/校验 Antigravity 桌面端插件 (${DESKTOP_SIDECAR_ID})..."
        if venv/bin/python3 tools/install_macos_desktop.py || python3 tools/install_macos_desktop.py; then
            sidecar_ok=true
        else
            echo "⚠️ Antigravity 桌面端插件注册未完全成功，可回退使用 PM2 独立运行。"
        fi
    fi

    # 2. Sidecar 与 PM2 托管的 feishu-bot-desktop 属于同一实例的互斥启动方式，默认仅启用 Sidecar 以免双开抢消息
    local env_pairs=("FEISHU_BOT_FLAVOR=desktop")
    local work_dir
    work_dir="$(pwd)"
    if [ -f ".env.desktop" ]; then
        env_pairs+=("FEISHU_ENV_FILE=${work_dir}/.env.desktop" "FEISHU_DB_PATH=${work_dir}/antigravity_bot_desktop.db")
    fi

    if [ "$sidecar_ok" = true ]; then
        echo "ℹ️ Sidecar (${DESKTOP_SIDECAR_ID}) 与 PM2 (${DESKTOP_PM2_NAME}) 读取同一份桌面配置；请勿同时运行两者。"
        read -p "是否改为使用 PM2 独立启动 '${DESKTOP_PM2_NAME}'（不依赖打开桌面 App；若由 Sidecar 托管请直接回车跳过）？[y/N]: " start_desk_pm2
        if [[ "$start_desk_pm2" =~ ^[Yy]$ ]]; then
            ensure_pm2_installed || exit 1
            start_or_restart_pm2_service "$DESKTOP_PM2_NAME" "main.py" "${env_pairs[@]}"
        else
            echo "⏭️ 已跳过 PM2 '${DESKTOP_PM2_NAME}'，桌面版将由 Antigravity 2.0 Sidecar (${DESKTOP_SIDECAR_ID}) 独家托管。"
        fi
    else
        read -p "是否在 PM2 启动/重启桌面版后台服务 '${DESKTOP_PM2_NAME}'？[Y/n]: " start_desk_pm2
        if [[ ! "$start_desk_pm2" =~ ^[Nn]$ ]]; then
            ensure_pm2_installed || exit 1
            start_or_restart_pm2_service "$DESKTOP_PM2_NAME" "main.py" "${env_pairs[@]}"
        fi
    fi
}

# --- 快捷子命令：detect / update / uninstall ---
if [ "$1" == "detect" ]; then
    detect_antigravity_editions
    print_detection_summary
    exit 0
fi

if [ "$1" == "update" ]; then
    echo "=========================================="
    echo "    Antigravity Feishu Bot 一键升级脚本"
    echo "=========================================="
    echo "⬇️ 正在拉取最新代码..."
    git pull origin main || true

    if [ -d "venv" ]; then
        echo "📦 更新依赖..."
        source venv/bin/activate
        pip install -r requirements.txt || true
    fi

    echo "🚀 正在按现有服务名重启运行中的服务..."
    if command -v pm2 &> /dev/null; then
        for svc in "$CLI_SERVICE_NAME" "$CLI_DAEMON_NAME" "$DESKTOP_PM2_NAME"; do
            if pm2 describe "$svc" >/dev/null 2>&1; then
                pm2 restart "$svc" --update-env || true
                echo "   ↻ 已重启: $svc"
            fi
        done
        pm2 save || true
    else
        echo "⚠️ 未检测到 PM2，可能需要您手动重启服务。"
    fi

    detect_antigravity_editions
    if [ "$HAS_DESKTOP" = true ] && [ -f "tools/install_macos_desktop.py" ]; then
        echo "🧩 正在同步刷新桌面端插件 (${DESKTOP_SIDECAR_ID})..."
        venv/bin/python3 tools/install_macos_desktop.py || python3 tools/install_macos_desktop.py || true
    fi
    echo "✅ 升级并重启完成！"
    exit 0
fi

if [ "$1" == "uninstall" ]; then
    echo "=========================================="
    echo "    Antigravity Feishu Bot 彻底卸载脚本"
    echo "=========================================="
    read -p "⚠️ 警告：此操作将彻底删除所有相关后台服务和项目源码文件。确定要继续卸载吗？[y/N]: " confirm_uninstall
    if [[ ! "$confirm_uninstall" =~ ^[Yy]$ ]]; then
        echo "✅ 已取消卸载操作。"
        exit 0
    fi

    echo "🛑 正在停止并清理所有区分命名的后台服务..."
    if command -v pm2 &> /dev/null; then
        for svc in "$CLI_SERVICE_NAME" "$CLI_DAEMON_NAME" "$DESKTOP_PM2_NAME"; do
            pm2 delete "$svc" >/dev/null 2>&1 || true
        done
        pm2 save || true
    else
        echo "⚠️ 未检测到 PM2，跳过服务清理。"
    fi

    if [ -f "tools/install_macos_desktop.py" ]; then
        if [ -x "venv/bin/python3" ]; then
            venv/bin/python3 tools/install_macos_desktop.py --disable >/dev/null 2>&1 || python3 tools/install_macos_desktop.py --disable >/dev/null 2>&1 || true
        else
            python3 tools/install_macos_desktop.py --disable >/dev/null 2>&1 || true
        fi
    fi
    echo "✅ 后台服务与桌面端 Sidecar 注册已停止并移除。"

    SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )"
    if [[ "$(basename "$SCRIPT_DIR")" == "antigravity-feishu-bot" ]]; then
        cd ..
        echo "🗑️ 正在彻底删除项目源码目录: $SCRIPT_DIR ..."
        rm -rf "$SCRIPT_DIR"
    elif [ -d "$SCRIPT_DIR/antigravity-feishu-bot" ]; then
        echo "🗑️ 正在彻底删除项目源码目录: $SCRIPT_DIR/antigravity-feishu-bot ..."
        rm -rf "$SCRIPT_DIR/antigravity-feishu-bot"
    fi

    if [ -f "install.sh" ]; then
        rm -f install.sh
    fi

    echo "ℹ️ 已停止并移除本项目注册的 PM2 服务 (${CLI_SERVICE_NAME}, ${CLI_DAEMON_NAME}, ${DESKTOP_PM2_NAME})。"
    echo "✅ 彻底卸载完成！"
    exit 0
fi

# --- 解析可选部署参数 (--mode auto|cli|desktop|both) ---
REQUESTED_MODE="auto"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode)
            REQUESTED_MODE="${2:-auto}"
            shift 2
            ;;
        --mode=*)
            REQUESTED_MODE="${1#*=}"
            shift
            ;;
        *)
            shift
            ;;
    esac
done

# --- 1. 欢迎与环境检测 ---
if [ "$EUID" -eq 0 ]; then
    echo "❌ 错误: 发现你正在使用 root 权限 (sudo) 运行此脚本！"
    echo "请使用普通用户运行 (./install.sh)。"
    exit 1
fi

echo "=========================================="
echo "    Antigravity Feishu Bot 一键部署脚本"
echo "    (支持 CLI / Desktop / 双版本共存)"
echo "=========================================="
echo ""

detect_antigravity_editions
print_detection_summary
echo ""

DEPLOY_MODE="$REQUESTED_MODE"
if [ "$DEPLOY_MODE" = "auto" ]; then
    DEPLOY_MODE="$DETECTED_MODE"
fi

if [ "$DEPLOY_MODE" = "none" ]; then
    echo "⚠️ 警告: 未检测到 Antigravity CLI 版或桌面版！"
    read -p "是否强制按 CLI 版继续部署？[y/N]: " force_deploy
    if [[ ! "$force_deploy" =~ ^[Yy]$ ]]; then
        exit 1
    fi
    DEPLOY_MODE="cli"
elif [ "$DEPLOY_MODE" = "both" ]; then
    echo "🔀 检测到本机同时安装了【CLI 版】和【桌面版】，将按以下独立服务名共存部署："
    echo "   • CLI 版    -> PM2: ${CLI_SERVICE_NAME} + ${CLI_DAEMON_NAME}"
    echo "   • 桌面版    -> Sidecar: ${DESKTOP_SIDECAR_ID} / PM2: ${DESKTOP_PM2_NAME}"
    read -p "请选择部署范围 [1=双版本同时部署(默认) / 2=仅CLI版 / 3=仅桌面版]: " mode_choice
    case "$mode_choice" in
        2) DEPLOY_MODE="cli" ;;
        3) DEPLOY_MODE="desktop" ;;
        *) DEPLOY_MODE="both" ;;
    esac
else
    read -p "即将按【${DEPLOY_MODE}】模式自动部署飞书机器人，确定要继续吗？[Y/n]: " confirm_install
    if [[ "$confirm_install" =~ ^[Nn]$ ]]; then
        echo "✅ 已取消部署操作。"
        exit 0
    fi
fi

PYTHON_BIN=""

is_python_ge_310() {
    local py="$1"
    [ -n "$py" ] && [ -x "$py" ] && "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

resolve_python310_plus() {
    PYTHON_BIN=""
    local candidates=()
    if [ -n "${POSTER_PYTHON_BIN:-}" ]; then
        candidates+=("$POSTER_PYTHON_BIN")
    fi
    for cmd in python3.12 python3.11 python3.13 python3.10 python3; do
        if command -v "$cmd" >/dev/null 2>&1; then
            candidates+=("$(command -v "$cmd")")
        fi
    done
    candidates+=(
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3.11"
        "/opt/homebrew/bin/python3.13"
        "/opt/homebrew/bin/python3"
        "/opt/homebrew/opt/python@3.12/bin/python3.12"
        "/opt/homebrew/opt/python@3.11/bin/python3.11"
        "/opt/homebrew/opt/python@3.13/bin/python3.13"
        "/usr/local/bin/python3.12"
        "/usr/local/bin/python3.11"
        "/usr/local/bin/python3.13"
        "/usr/local/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.10/bin/python3"
        "$HOME/.pyenv/shims/python3"
        "$HOME/miniconda3/bin/python3"
        "$HOME/anaconda3/bin/python3"
        "/opt/anaconda3/bin/python3"
    )
    for c in "${candidates[@]}"; do
        if is_python_ge_310 "$c"; then
            PYTHON_BIN="$c"
            return 0
        fi
    done
    return 1
}

if ! resolve_python310_plus; then
    echo "⚠️ 未检测到 Python 3.10+（macOS 系统自带 /usr/bin/python3 通常为 3.9，无法安装 pydantic/typesafe-sdk 等依赖）。"
    if [ "$OS_NAME" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
        echo "⬇️ 正在通过 Homebrew 自动安装 python@3.12..."
        brew install python@3.12
        resolve_python310_plus || true
    elif [ "$OS_NAME" != "Darwin" ] && command -v apt-get >/dev/null 2>&1; then
        echo "⬇️ 正在尝试通过 apt-get 安装 Python 3.12..."
        sudo apt-get update && sudo apt-get install -y python3.12 python3.12-venv || true
        resolve_python310_plus || true
    fi
fi

if [ -z "$PYTHON_BIN" ]; then
    echo "❌ 错误: 未检测到 Python 3.10+。请先安装 Python 3.10/3.11/3.12（macOS 推荐: brew install python@3.12）后重试。"
    exit 1
fi
echo "🐍 使用 Python: $PYTHON_BIN ($("$PYTHON_BIN" --version 2>&1))"

# --- 2. 源码获取与更新 ---
REPO_URL="https://github.com/Level6me/antigravity-feishu-bot.git"
if [ ! -f "main.py" ]; then
    echo "⚠️ 未在当前目录检测到核心文件 (main.py)，准备克隆或更新代码仓库..."
    if [ ! -d "antigravity-feishu-bot" ]; then
        echo "⬇️ 正在从 GitHub 克隆项目..."
        git clone "$REPO_URL"
    fi
    cd antigravity-feishu-bot
    echo "⬇️ 正在拉取最新代码..."
    git pull origin main
else
    echo "✅ 当前目录已是项目源码根目录。"
    echo "⬇️ 尝试拉取最新代码..."
    git pull origin main || true
fi
echo ""

configure_feishu_env_file() {
    local target_env="$1"
    local flavor="${2:-}"
    local py_cmd="${PYTHON_BIN:-python3}"
    if [ -x "venv/bin/python3" ] && is_python_ge_310 "venv/bin/python3"; then
        py_cmd="venv/bin/python3"
    fi

    echo "------------------------------------------"
    echo "🤖 请选择飞书机器人配置方式 (${target_env}):"
    echo "   1) 📱 飞书扫码一键自动创建并配置机器人（推荐，自动生成 App ID/Secret 并开启机器人能力）"
    echo "   2) ⌨️  手动输入已有的 FEISHU_APP_ID 和 FEISHU_APP_SECRET"
    read -p "请选择 [1/2，默认 1]: " cfg_choice

    if [ "$cfg_choice" != "2" ] && [ -f "tools/feishu_qr_onboard.py" ]; then
        read -p "选择平台 [1=国内飞书 Feishu(默认) / 2=海外 Lark]: " dom_choice
        local domain_arg="feishu"
        if [ "$dom_choice" = "2" ]; then
            domain_arg="lark"
        fi
        local flavor_args=()
        if [ -n "$flavor" ]; then
            flavor_args=("--flavor" "$flavor")
        fi
        if "$py_cmd" tools/feishu_qr_onboard.py --env-file "$target_env" --domain "$domain_arg" "${flavor_args[@]}"; then
            return 0
        fi
        echo "⚠️ 扫码配置未完成，自动切换为手动输入模式："
    fi

    echo "请输入飞书应用的配置信息 (可在飞书开发者后台获取):"
    read -p "👉 FEISHU_APP_ID (例: cli_a4...): " app_id
    read -p "👉 FEISHU_APP_SECRET: " app_secret

    if [ -z "$app_id" ] || [ -z "$app_secret" ]; then
        echo "❌ APP_ID 或 APP_SECRET 不能为空。"
        return 1
    fi

    echo "FEISHU_APP_ID=$app_id" > "$target_env"
    echo "FEISHU_APP_SECRET=$app_secret" >> "$target_env"
    if [ -n "$flavor" ]; then
        echo "FEISHU_BOT_FLAVOR=$flavor" >> "$target_env"
    fi
    chmod 600 "$target_env" 2>/dev/null || true
    echo "✅ ${target_env} 配置文件已成功生成。"
    return 0
}

# --- 3. 交互式 / 扫码配置飞书机器人凭据（零外部依赖，先配凭证再装依赖） ---
configure_env=true
if [ -f .env ]; then
    read -p "✅ 检测到已存在 .env 配置文件，是否沿用现有配置继续之前的部署？（输入 n 则重新配置）[Y/n]: " reuse_env
    if [[ ! "$reuse_env" =~ ^[Nn]$ ]]; then
        configure_env=false
        echo "⏭️ 沿用现有 .env 配置文件，继续后续部署。"
    else
        echo "🔄 将重新配置 .env 配置文件。"
    fi
fi

if [ "$configure_env" = true ]; then
    configure_feishu_env_file ".env" || exit 1
fi
echo ""

# --- 4. 配置虚拟环境与依赖（含多镜像源自动回退） ---
echo "📦 开始配置 Python 虚拟环境并安装依赖..."
if [ -d "venv" ] && ! is_python_ge_310 "venv/bin/python3"; then
    echo "⚠️ 检测到已有 venv 使用的是低于 3.10 的 Python，正在自动重建为 ${PYTHON_BIN}..."
    rm -rf venv
fi
if [ ! -d "venv" ]; then
    if ! "$PYTHON_BIN" -m venv venv; then
        if [ "$OS_NAME" != "Darwin" ] && command -v apt-get &> /dev/null; then
            sudo apt-get update
            sudo apt-get install -y python3-venv python3.12-venv || true
            "$PYTHON_BIN" -m venv venv || { echo "❌ 创建 venv 失败"; exit 1; }
        else
            echo "❌ 错误: 无法创建 Python 虚拟环境，请手动检查 ${PYTHON_BIN} -m venv。"
            exit 1
        fi
    fi
    echo "✅ 虚拟环境 (venv) 创建成功。"
else
    echo "✅ 虚拟环境 (venv) 已存在。"
fi

source venv/bin/activate

install_pip_requirements() {
    local req_args=()
    if [ -f requirements.txt ]; then
        req_args=(-r requirements.txt)
    else
        req_args=(lark-oapi qrcode pydantic pydantic-settings aiosqlite)
    fi

    # 尝试默认 pip 源；失败后自动切换官方 PyPI、清华源、阿里云源（忽略可能不可达的本地 pip.conf 源或坏代理）
    if pip install "${req_args[@]}"; then
        return 0
    fi
    echo "⚠️ 默认 pip 源安装失败，正在自动切换备用镜像源重试..."
    for mirror in \
        "https://pypi.org/simple" \
        "https://pypi.tuna.tsinghua.edu.cn/simple" \
        "https://mirrors.aliyun.com/pypi/simple"; do
        echo "🔄 尝试使用镜像源: ${mirror}"
        if env -u PIP_INDEX_URL -u PIP_EXTRA_INDEX_URL PIP_CONFIG_FILE=/dev/null pip install --retries 2 --timeout 20 -i "$mirror" "${req_args[@]}"; then
            return 0
        fi
    done

    echo "❌ 所有镜像源均安装失败。常见排查："
    echo "   1) 检查当前终端是否设置了无效的 http_proxy / https_proxy；"
    echo "   2) 若为 macOS Python.org 安装包，请先运行 /Applications/Python\\ 3.*/Install\\ Certificates.command。"
    return 1
}

pip install --upgrade pip || true
install_pip_requirements || exit 1
echo "✅ 依赖安装完成。"
echo ""

# --- 5. 按版本启动并区分服务名 ---
echo "🚀 开始按模式 [${DEPLOY_MODE}] 部署服务..."
case "$DEPLOY_MODE" in
    cli)
        deploy_cli_edition
        ;;
    desktop)
        deploy_desktop_edition "false"
        ;;
    both)
        deploy_cli_edition
        deploy_desktop_edition "true"
        ;;
esac

if command -v pm2 &> /dev/null; then
    echo ""
    echo "💾 正在保存 PM2 进程列表..."
    pm2 save || true
    echo "⚙️  正在配置系统开机自启..."
    STARTUP_CMD=$(pm2 startup 2>/dev/null | grep -E 'sudo|launchctl' | head -n 1 || true)
    if [ -n "$STARTUP_CMD" ]; then
        echo "ℹ️ 如需开机自启，可执行或授权以下命令："
        echo "   $STARTUP_CMD"
        if [ "$OS_NAME" != "Darwin" ]; then
            eval "$STARTUP_CMD" || true
        fi
    fi
fi

echo ""
echo "🎉 部署完成！服务命名与查看命令："
if [ "$DEPLOY_MODE" = "cli" ] || [ "$DEPLOY_MODE" = "both" ]; then
    echo "   • CLI 版日志 : pm2 logs ${CLI_SERVICE_NAME}  (守护: ${CLI_DAEMON_NAME})"
fi
if [ "$DEPLOY_MODE" = "desktop" ] || [ "$DEPLOY_MODE" = "both" ]; then
    echo "   • 桌面版托管 : Antigravity 2.0 Sidecar [${DESKTOP_SIDECAR_ID}] / PM2 [${DESKTOP_PM2_NAME}]"
fi
