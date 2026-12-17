#!/bin/zsh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$PROJECT_DIR/engine/__init__.py" | head -n 1)"
if [[ -z "$VERSION" ]]; then
  echo "❌ Impossible de lire __version__ dans engine/__init__.py"
  exit 1
fi

GITHUB_REPO="$(sed -n 's/^GITHUB_REPO = "\(.*\)"/\1/p' "$PROJECT_DIR/engine/__init__.py" | head -n 1)"
GITHUB_REPO="${GITHUB_REPO:-varendrack/pdfguardpro}"

DIST_DIR="$PROJECT_DIR/dist"
OUT_DMG="$DIST_DIR/PrintGuardPro-$VERSION.dmg"
STAGE_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/printguard-dmg.XXXXXX")"
STAGE_DIR="$STAGE_ROOT/PrintGuard Pro $VERSION"

cleanup() {
  rm -rf "$STAGE_ROOT"
}
trap cleanup EXIT

echo "============================================================"
echo "  Création du paquet .dmg PrintGuard Pro v$VERSION"
echo "============================================================"
echo ""

mkdir -p "$DIST_DIR" "$STAGE_DIR/acrobat_plugin" "$STAGE_DIR/engine" "$STAGE_DIR/ui"

# Copier uniquement les fichiers de distribution (sans cache, sans tests, sans pin_config.json)
cp "$PROJECT_DIR/server.py" "$STAGE_DIR/server.py"
cp "$PROJECT_DIR/requirements.txt" "$STAGE_DIR/requirements.txt"
cp "$PROJECT_DIR/README.md" "$STAGE_DIR/README.md"
cp "$PROJECT_DIR/install.command" "$STAGE_DIR/install.command"
cp "$PROJECT_DIR/set_pin.command" "$STAGE_DIR/set_pin.command"
cp "$PROJECT_DIR/start_studio.command" "$STAGE_DIR/start_studio.command"
cp "$PROJECT_DIR/uninstall.command" "$STAGE_DIR/uninstall.command"
cp "$PROJECT_DIR/acrobat_plugin/PrintGuardPro.js" "$STAGE_DIR/acrobat_plugin/PrintGuardPro.js"
cp -R "$PROJECT_DIR/ui/"* "$STAGE_DIR/ui/"

for pyfile in "$PROJECT_DIR/engine/"*.py; do
  cp "$pyfile" "$STAGE_DIR/engine/"
done

if [[ -d "$PROJECT_DIR/engine/icc_profiles" ]]; then
  mkdir -p "$STAGE_DIR/engine/icc_profiles"
  cp "$PROJECT_DIR/engine/icc_profiles/"*.icc "$STAGE_DIR/engine/icc_profiles/" 2>/dev/null || true
fi

# Sécurité stricte : ne jamais embarquer pin_config.json dans le .dmg
rm -f "$STAGE_DIR/engine/pin_config.json"
rm -rf "$STAGE_DIR/engine/__pycache__" "$STAGE_DIR/.DS_Store"

if [[ -e "$STAGE_DIR/engine/pin_config.json" ]]; then
  echo "❌ ERREUR CRITIQUE : engine/pin_config.json ne doit jamais être inclus dans le .dmg !"
  exit 1
fi

chmod +x "$STAGE_DIR/install.command" "$STAGE_DIR/set_pin.command" "$STAGE_DIR/start_studio.command" "$STAGE_DIR/uninstall.command"

rm -f "$OUT_DMG"
hdiutil create \
  -volname "PrintGuard Pro $VERSION" \
  -srcfolder "$STAGE_DIR" \
  -ov \
  -format UDZO \
  "$OUT_DMG" >/dev/null

DMG_SIZE="$(du -h "$OUT_DMG" | awk '{print $1}')"
DMG_SHA="$(shasum -a 256 "$OUT_DMG" | awk '{print $1}')"

echo "✅ DMG généré : $OUT_DMG ($DMG_SIZE)"
echo "🔒 Vérifié sans code PIN (pin_config.json exclu)."
echo "🔑 SHA-256 : $DMG_SHA"
echo ""
echo "👉 Pour publier sur GitHub Releases :"
echo "   1. Allez sur https://github.com/$GITHUB_REPO/releases/new"
echo "   2. Tag : v$VERSION  |  Titre : PrintGuard Pro v$VERSION"
echo "   3. Joignez le fichier : $OUT_DMG"
