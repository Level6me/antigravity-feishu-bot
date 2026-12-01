#!/bin/bash
set -euo pipefail

# Locate antigravity-feishu-bot root (env override > relative repo > common macOS/Linux paths)
BOT_ROOT="${FEISHU_BOT_DIR:-}"
if [ -z "$BOT_ROOT" ]; then
  SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
  CANDIDATE_REPO="$(cd "$SCRIPT_DIR/../../../.." 2>/dev/null && pwd || true)"
  if [ -f "$CANDIDATE_REPO/main.py" ]; then
    BOT_ROOT="$CANDIDATE_REPO"
  elif [ -f "$HOME/antigravity-feishu-bot/main.py" ]; then
    BOT_ROOT="$HOME/antigravity-feishu-bot"
  elif [ -f "$HOME/github/antigravity-feishu-bot/main.py" ]; then
    BOT_ROOT="$HOME/github/antigravity-feishu-bot"
  fi
fi

if [ -z "$BOT_ROOT" ] || [ ! -f "$BOT_ROOT/main.py" ]; then
  echo "[feishu-bot-desktop sidecar] ERROR: cannot locate antigravity-feishu-bot/main.py. Set FEISHU_BOT_DIR in sidecar env." >&2
  exit 1
fi

cd "$BOT_ROOT"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.npm-global/bin:$PATH"
export FEISHU_BOT_FLAVOR="${FEISHU_BOT_FLAVOR:-desktop}"

# Isolate desktop runtime env & DB automatically when .env.desktop exists (safe coexistence with feishu-bot-cli)
if [ -z "${FEISHU_ENV_FILE:-}" ] && [ -f "$BOT_ROOT/.env.desktop" ]; then
  export FEISHU_ENV_FILE="$BOT_ROOT/.env.desktop"
  export FEISHU_DB_PATH="${FEISHU_DB_PATH:-$BOT_ROOT/antigravity_bot_desktop.db}"
fi

if [ -x "$BOT_ROOT/venv/bin/python3" ]; then
  PY_BIN="$BOT_ROOT/venv/bin/python3"
elif [ -x "$BOT_ROOT/.venv/bin/python3" ]; then
  PY_BIN="$BOT_ROOT/.venv/bin/python3"
else
  PY_BIN="$(command -v python3)"
fi

exec "$PY_BIN" "$BOT_ROOT/main.py"
