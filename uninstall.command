#!/bin/zsh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_SUPPORT_DIR="$HOME/Library/Application Support/PrintGuardPro"
ACROBAT_JS_DIR="$HOME/Library/Application Support/Adobe/Acrobat/DC/JavaScripts"
PLIST_PATH="$HOME/Library/LaunchAgents/com.printguardpro.engine.plist"
OLD_PLIST="$HOME/Library/LaunchAgents/com.pitstopopen.engine.plist"
OLD_APP_DIR="$HOME/Library/Application Support/PitStopOpen"

echo "============================================================"
echo "  Désinstallation complète de PrintGuard Pro"
echo "============================================================"
echo ""

# 1. Arrêter et supprimer les LaunchAgents
for P in "$PLIST_PATH" "$OLD_PLIST"; do
  if [[ -f "$P" ]]; then
    launchctl bootout "gui/$(id -u)" "$P" >/dev/null 2>&1 || launchctl unload "$P" >/dev/null 2>&1 || true
    rm -f "$P"
    echo "✅ Service local arrêté et supprimé : $P"
  fi
done

# 2. Tuer tout processus résiduel éventuel
pkill -f "$PROJECT_DIR/server.py" >/dev/null 2>&1 || true
pkill -f "$APP_SUPPORT_DIR/app/server.py" >/dev/null 2>&1 || true
pkill -f "PrintGuardPro.*server.py" >/dev/null 2>&1 || true
pkill -f "PitStopOpen.*server.py" >/dev/null 2>&1 || true

# 3. Supprimer les bridges JS dans Acrobat DC
for JS in "$ACROBAT_JS_DIR/PrintGuardPro.js" "$ACROBAT_JS_DIR/PitStopOpen.js"; do
  if [[ -f "$JS" ]]; then
    rm -f "$JS"
    echo "✅ Bridge Acrobat supprimé : $JS"
  fi
done

# 4. Supprimer les raccourcis Hotfolder du Bureau (uniquement si ce sont bien des liens PrintGuardPro)
for LINK in "$HOME/Desktop/PrintGuard - Dépôt" "$HOME/Desktop/PrintGuard - Sortie"; do
  if [[ -L "$LINK" ]]; then
    TARGET="$(readlink "$LINK" || true)"
    if [[ "$TARGET" == *"PrintGuardPro"* ]]; then
      rm -f "$LINK"
      echo "✅ Raccourci Bureau supprimé : $LINK"
    fi
  fi
done

# 5. Supprimer les données isolées et le venv
for D in "$APP_SUPPORT_DIR" "$OLD_APP_DIR"; do
  if [[ -d "$D" ]]; then
    rm -rf "$D"
    echo "✅ Dossier applicatif supprimé : $D"
  fi
done

echo ""
echo "🎉 PrintGuard Pro a été désinstallé proprement."
echo "   Adobe Acrobat Pro 26.1 n'a subi aucune modification."
echo "   Redémarrez Acrobat si nécessaire pour rafraîchir les menus."
