#!/bin/zsh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_SUPPORT_DIR="$HOME/Library/Application Support/PrintGuardPro"
APP_CODE_DIR="$APP_SUPPORT_DIR/app"
ACROBAT_JS_DIR="$HOME/Library/Application Support/Adobe/Acrobat/DC/JavaScripts"
LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$LAUNCH_AGENTS_DIR/com.printguardpro.engine.plist"
VENV_DIR="$APP_SUPPORT_DIR/venv"

# Nettoyage éventuel de l'ancien nom (PitStopOpen) pour éviter doublons ou conflits de port
OLD_PLIST="$LAUNCH_AGENTS_DIR/com.pitstopopen.engine.plist"
OLD_APP_DIR="$HOME/Library/Application Support/PitStopOpen"
OLD_JS="$ACROBAT_JS_DIR/PitStopOpen.js"
APP_VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$PROJECT_DIR/engine/__init__.py" | head -n 1)"
APP_VERSION="${APP_VERSION:-1.2.1}"

echo "============================================================"
echo "  Installation de PrintGuard Pro v$APP_VERSION"
echo "  Architecture : $(uname -m) | Zéro modification d'Acrobat.app"
echo "============================================================"
echo ""

# 1. Vérifier Python 3
PYTHON_BIN="$(command -v python3 || true)"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "❌ Python 3 est requis. Installez Xcode Command Line Tools (xcode-select --install) ou Python 3."
  exit 1
fi
echo "✅ Python détecté : $($PYTHON_BIN --version) ($(uname -m))"

# 2. Arrêter toute instance précédente (PrintGuardPro ou ancien PitStopOpen)
launchctl bootout "gui/$(id -u)" "$PLIST_PATH" >/dev/null 2>&1 || launchctl unload "$PLIST_PATH" >/dev/null 2>&1 || true
launchctl bootout "gui/$(id -u)" "$OLD_PLIST" >/dev/null 2>&1 || launchctl unload "$OLD_PLIST" >/dev/null 2>&1 || true
rm -f "$OLD_PLIST" "$OLD_JS"
rm -rf "$OLD_APP_DIR"
pkill -f "$PROJECT_DIR/server.py" >/dev/null 2>&1 || true
pkill -f "$APP_CODE_DIR/server.py" >/dev/null 2>&1 || true
pkill -f "PitStopOpen.*server.py" >/dev/null 2>&1 || true

# 3. Créer le dossier isolé dans ~/Library/Application Support/PrintGuardPro
mkdir -p "$APP_SUPPORT_DIR" "$APP_SUPPORT_DIR/profiles" "$APP_SUPPORT_DIR/action_lists" "$APP_SUPPORT_DIR/workspace" "$APP_SUPPORT_DIR/hotfolder/Depot" "$APP_SUPPORT_DIR/hotfolder/Sortie" "$APP_SUPPORT_DIR/hotfolder/Archives"

# 4. Copier l'application dans Application Support (évite le blocage macOS TCC sur ~/Desktop pour launchd)
rm -rf "$APP_CODE_DIR"
mkdir -p "$APP_CODE_DIR"
cp "$PROJECT_DIR/server.py" "$APP_CODE_DIR/server.py"
cp -R "$PROJECT_DIR/engine" "$APP_CODE_DIR/engine"
cp -R "$PROJECT_DIR/ui" "$APP_CODE_DIR/ui"
rm -rf "$APP_CODE_DIR/engine/__pycache__"
if [[ -f "$APP_CODE_DIR/engine/pin_config.json" ]]; then
  chmod 600 "$APP_CODE_DIR/engine/pin_config.json"
else
  # Paquet livré sans PIN (ex. mise à jour .dmg) : révoquer l'activation précédente
  # afin d'imposer l'initialisation d'un PIN par l'administrateur.
  rm -f "$APP_SUPPORT_DIR/activation.json"
fi
echo "✅ Moteur déployé dans : $APP_CODE_DIR"

# 5. Créer un environnement virtuel Python isolé
if [[ ! -d "$VENV_DIR" ]]; then
  echo "📦 Création de l'environnement virtuel isolé ($VENV_DIR)..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

echo "📥 Vérification / installation des dépendances Python..."
if "$VENV_DIR/bin/python" -c "import fitz, PIL, numpy, flask" 2>/dev/null; then
  echo "✅ Dépendances déjà présentes dans le venv."
else
  if "$VENV_DIR/bin/pip" install --upgrade pip >/dev/null 2>&1 && "$VENV_DIR/bin/pip" install -r "$PROJECT_DIR/requirements.txt"; then
    echo "✅ Dépendances installées dans le venv."
  else
    echo "⚠️ Installation réseau indisponible, création du venv avec --system-site-packages..."
    rm -rf "$VENV_DIR"
    "$PYTHON_BIN" -m venv --system-site-packages "$VENV_DIR"
    "$VENV_DIR/bin/python" -c "import fitz, PIL, numpy, flask" || {
      echo "❌ Dépendances manquantes (PyMuPDF, Pillow, numpy, Flask)."
      exit 1
    }
    echo "✅ Environnement configuré avec les paquets système."
  fi
fi

# 5b. Créer les icônes Hotfolder et les raccourcis sur le Bureau
echo "📁 Configuration des Hotfolders sur le Bureau..."
"$VENV_DIR/bin/python" "$APP_CODE_DIR/engine/hotfolder_icons.py" --setup --root "$APP_SUPPORT_DIR/hotfolder" --desktop "$HOME/Desktop" || true

# 6. Installer uniquement le bridge JS utilisateur dans Acrobat DC (jamais dans Acrobat.app)
mkdir -p "$ACROBAT_JS_DIR"
cp "$PROJECT_DIR/acrobat_plugin/PrintGuardPro.js" "$ACROBAT_JS_DIR/PrintGuardPro.js"
echo "✅ Bridge installé dans : $ACROBAT_JS_DIR/PrintGuardPro.js"

# 7. Installer le service local automatique (LaunchAgent utilisateur)
mkdir -p "$LAUNCH_AGENTS_DIR"
cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.printguardpro.engine</string>
  <key>ProgramArguments</key>
  <array>
    <string>$VENV_DIR/bin/python</string>
    <string>$APP_CODE_DIR/server.py</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$APP_CODE_DIR</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$APP_SUPPORT_DIR/engine.log</string>
  <key>StandardErrorPath</key>
  <string>$APP_SUPPORT_DIR/engine.err.log</string>
</dict>
</plist>
EOF

launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH" >/dev/null 2>&1 || launchctl load "$PLIST_PATH"

# 8. Vérifier que le service répond bien sur http://127.0.0.1:47821
SERVER_OK=0
for i in {1..30}; do
  if curl -fsS "http://127.0.0.1:47821/api/health" >/dev/null 2>&1; then
    SERVER_OK=1
    break
  fi
  sleep 0.5
done

if [[ "$SERVER_OK" -ne 1 ]]; then
  echo "❌ Le service local ne répond pas sur http://127.0.0.1:47821."
  echo "--- Dernières lignes de $APP_SUPPORT_DIR/engine.err.log ---"
  tail -n 20 "$APP_SUPPORT_DIR/engine.err.log" 2>/dev/null || true
  exit 1
fi
echo "✅ Service local démarré et vérifié sur http://127.0.0.1:47821"

if [[ ! -f "$APP_CODE_DIR/engine/pin_config.json" ]]; then
  echo ""
  echo "🔐 IMPORTANT — Initialisation du code PIN requise :"
  echo "   Ce paquet est livré sans code PIN (sécurité mise à jour)."
  echo "   Double-cliquez maintenant sur 'set_pin.command' (ou lancez ./set_pin.command)"
  echo "   pour initialiser le code PIN administrateur avant utilisation."
fi

echo ""
echo "🎉 Installation terminée avec succès !"
echo "👉 Hotfolders sur votre Bureau :"
echo "   - PrintGuard - Dépôt  (déposez vos PDF à corriger)"
echo "   - PrintGuard - Sortie (récupérez vos PDF corrigés)"
echo "👉 Quittez complètement Adobe Acrobat Pro 26.1 (Cmd+Q) et rouvrez-le :"
echo "   - Nouvelle interface Acrobat : Modules externes (Extensions) → PrintGuard Pro"
echo "   - Interface classique : Édition → PrintGuard Pro"
echo "👉 Studio web direct : http://127.0.0.1:47821"
