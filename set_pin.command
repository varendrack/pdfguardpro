#!/bin/zsh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_SUPPORT_DIR="$HOME/Library/Application Support/PrintGuardPro"
PIN_CONFIG_SRC="$PROJECT_DIR/engine/pin_config.json"
PIN_CONFIG_APP="$APP_SUPPORT_DIR/app/engine/pin_config.json"
PIN_CONFIG_STANDALONE="$APP_SUPPORT_DIR/pin_config.json"
ACTIVATION_FILE="$APP_SUPPORT_DIR/activation.json"

echo "============================================================"
echo "  PrintGuard Pro — Configuration du code PIN d'activation"
echo "============================================================"
echo ""

# Vérifier si le dossier source est en lecture seule (ex. depuis un .dmg monté)
WRITABLE_SRC=0
if [[ -w "$PROJECT_DIR/engine" ]]; then
  WRITABLE_SRC=1
elif [[ ! -d "$APP_SUPPORT_DIR/app/engine" ]]; then
  echo "❌ PrintGuard Pro n'est pas encore installé sur ce Mac."
  echo "   Double-cliquez d'abord sur 'install.command', puis relancez 'set_pin.command'."
  exit 1
fi

# Lire le PIN sans l'afficher à l'écran ni le passer en argument de ligne de commande
printf "Entrez votre nouveau code PIN (4 à 32 caractères) : "
stty -echo
read -r PIN1
stty echo
printf "\n"

if [[ ${#PIN1} -lt 4 || ${#PIN1} -gt 32 ]]; then
  echo "❌ Le code PIN doit contenir entre 4 et 32 caractères."
  exit 1
fi

printf "Confirmez votre code PIN : "
stty -echo
read -r PIN2
stty echo
printf "\n"

if [[ "$PIN1" != "$PIN2" ]]; then
  echo "❌ Les deux codes PIN ne correspondent pas."
  exit 1
fi

PYTHON_BIN="$APP_SUPPORT_DIR/venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

if [[ "$WRITABLE_SRC" -eq 1 ]]; then
  printf "%s\n" "$PIN1" | "$PYTHON_BIN" "$PROJECT_DIR/engine/pin_auth.py" --set-pin-stdin "$PIN_CONFIG_SRC"
  chmod 600 "$PIN_CONFIG_SRC"
  echo "✅ PIN haché (PBKDF2-SHA256) enregistré dans : $PIN_CONFIG_SRC"

  mkdir -p "$APP_SUPPORT_DIR"
  cp "$PIN_CONFIG_SRC" "$PIN_CONFIG_STANDALONE"
  chmod 600 "$PIN_CONFIG_STANDALONE"

  if [[ -d "$APP_SUPPORT_DIR/app/engine" ]]; then
    cp "$PIN_CONFIG_SRC" "$PIN_CONFIG_APP"
    chmod 600 "$PIN_CONFIG_APP"
  fi
else
  printf "%s\n" "$PIN1" | "$PYTHON_BIN" "$APP_SUPPORT_DIR/app/engine/pin_auth.py" --set-pin-stdin "$PIN_CONFIG_APP"
  chmod 600 "$PIN_CONFIG_APP"
  mkdir -p "$APP_SUPPORT_DIR"
  cp "$PIN_CONFIG_APP" "$PIN_CONFIG_STANDALONE"
  chmod 600 "$PIN_CONFIG_STANDALONE"
  echo "✅ PIN haché (PBKDF2-SHA256) enregistré dans : $PIN_CONFIG_APP"
fi

if [[ -d "$APP_SUPPORT_DIR/app/engine" ]]; then
  rm -f "$ACTIVATION_FILE"
  launchctl kickstart -k "gui/$(id -u)/com.printguardpro.engine" >/dev/null 2>&1 || true
  echo "✅ Service PrintGuard Pro mis à jour et prêt pour activation avec le nouveau PIN."
fi

unset PIN1 PIN2
echo ""
echo "🎉 Configuration terminée !"
