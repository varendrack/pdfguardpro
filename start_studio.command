#!/bin/zsh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_SERVER="$HOME/Library/Application Support/PrintGuardPro/app/server.py"
VENV_PY="$HOME/Library/Application Support/PrintGuardPro/venv/bin/python"
URL="http://127.0.0.1:47821"

TARGET_SERVER="$PROJECT_DIR/server.py"
if [[ -f "$APP_SERVER" ]]; then
  TARGET_SERVER="$APP_SERVER"
fi

if ! curl -fsS "$URL/api/health" >/dev/null 2>&1; then
  echo "🚀 Démarrage du moteur PrintGuard Pro..."
  if [[ -x "$VENV_PY" ]]; then
    nohup "$VENV_PY" "$TARGET_SERVER" >/tmp/printguardpro.log 2>&1 &
  else
    nohup python3 "$TARGET_SERVER" >/tmp/printguardpro.log 2>&1 &
  fi
  sleep 1.5
fi

echo "🌐 Ouverture de PrintGuard Studio : $URL"
open "$URL"
