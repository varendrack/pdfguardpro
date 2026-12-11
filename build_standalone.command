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

ARCH="$(uname -m)"
DIST_DIR="$PROJECT_DIR/dist"
APP_BUNDLE="$DIST_DIR/PrintGuard Pro.app"
OUT_DMG="$DIST_DIR/PrintGuardPro-$VERSION-Standalone.dmg"
WORK_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/printguard-standalone.XXXXXX")"
DMG_STAGE="$WORK_ROOT/dmg_stage"

cleanup() {
  rm -rf "$WORK_ROOT"
}
trap cleanup EXIT

echo "============================================================"
echo "  Build Standalone PrintGuard Pro v$VERSION ($ARCH)"
echo "============================================================"
echo ""

# 1. Vérifier les outils macOS requis
for TOOL in swiftc iconutil hdiutil codesign; do
  if ! command -v "$TOOL" >/dev/null 2>&1; then
    echo "❌ Outil requis manquant : $TOOL (installez Xcode Command Line Tools : xcode-select --install)"
    exit 1
  fi
done

# 2. Sélectionner un interpréteur Python 3 avec PyInstaller + dépendances moteur
BUILD_PY=""
for CANDIDATE in \
  "$(command -v python3 || true)" \
  "$HOME/Library/Application Support/PrintGuardPro/venv/bin/python" \
  "$PROJECT_DIR/.build_venv/bin/python"; do
  if [[ -n "$CANDIDATE" && -x "$CANDIDATE" ]]; then
    if "$CANDIDATE" -c "import PyInstaller, fitz, PIL, numpy, flask, reportlab" >/dev/null 2>&1; then
      BUILD_PY="$CANDIDATE"
      break
    fi
  fi
done

if [[ -z "$BUILD_PY" ]]; then
  BASE_PY="$(command -v python3 || true)"
  if [[ -z "$BASE_PY" ]]; then
    echo "❌ Python 3 est requis pour compiler le moteur standalone."
    exit 1
  fi
  BUILD_VENV="$PROJECT_DIR/.build_venv"
  echo "📦 Préparation de l'environnement de build ($BUILD_VENV)..."
  if [[ ! -d "$BUILD_VENV" ]]; then
    "$BASE_PY" -m venv "$BUILD_VENV"
  fi
  "$BUILD_VENV/bin/pip" install --upgrade pip >/dev/null
  "$BUILD_VENV/bin/pip" install -r "$PROJECT_DIR/requirements.txt" pyinstaller
  BUILD_PY="$BUILD_VENV/bin/python"
fi

echo "🐍 Python de build : $BUILD_PY ($("$BUILD_PY" --version))"

# 3. Générer l'icône macOS AppIcon.icns
ICNS_PATH="$WORK_ROOT/AppIcon.icns"
echo "🎨 Génération de l'icône AppIcon.icns..."
"$BUILD_PY" "$PROJECT_DIR/standalone/generate_app_icon.py" --out "$ICNS_PATH"

# 4. Packager le moteur Python avec PyInstaller (--onedir)
PYI_DIST="$WORK_ROOT/pyi_dist"
PYI_WORK="$WORK_ROOT/pyi_work"
PYI_SPEC="$WORK_ROOT/pyi_spec"
mkdir -p "$PYI_DIST" "$PYI_WORK" "$PYI_SPEC"

PYI_ARGS=(
  -m PyInstaller
  --onedir
  --noconfirm
  --clean
  --name printguard_engine
  --distpath "$PYI_DIST"
  --workpath "$PYI_WORK"
  --specpath "$PYI_SPEC"
  --paths "$PROJECT_DIR"
  --add-data "$PROJECT_DIR/ui:ui"
  --collect-submodules engine
  --hidden-import fitz
  --hidden-import pymupdf
  --hidden-import PIL.ImageCms
  --hidden-import flask
  --hidden-import werkzeug
  --hidden-import jinja2
  --hidden-import numpy
  --hidden-import reportlab
  --exclude-module tkinter
  --exclude-module matplotlib
  --exclude-module pytest
  --exclude-module unittest
)

if [[ -d "$PROJECT_DIR/engine/icc_profiles" ]]; then
  PYI_ARGS+=(--add-data "$PROJECT_DIR/engine/icc_profiles:engine/icc_profiles")
fi

echo "⚙️  Packaging du moteur prépresse Python (PyInstaller --onedir)..."
"$BUILD_PY" "${PYI_ARGS[@]}" "$PROJECT_DIR/standalone/engine_entry.py" >/dev/null

ENGINE_BUNDLE_SRC="$PYI_DIST/printguard_engine"
if [[ ! -x "$ENGINE_BUNDLE_SRC/printguard_engine" ]]; then
  echo "❌ Échec du packaging PyInstaller : binaire introuvable dans $ENGINE_BUNDLE_SRC"
  exit 1
fi

# 5. Compiler le lanceur natif Swift (Cocoa + WKWebView)
NATIVE_BIN="$WORK_ROOT/PrintGuardPro"
echo "🛠️  Compilation de l'interface macOS native (Swift + WKWebView)..."
swiftc -O \
  -framework Cocoa \
  -framework WebKit \
  -framework UniformTypeIdentifiers \
  "$PROJECT_DIR/standalone/PrintGuardApp.swift" \
  -o "$NATIVE_BIN"

# 6. Assembler PrintGuard Pro.app
echo "📦 Assemblage de $APP_BUNDLE..."
mkdir -p "$DIST_DIR"
rm -rf "$APP_BUNDLE"
mkdir -p \
  "$APP_BUNDLE/Contents/MacOS" \
  "$APP_BUNDLE/Contents/Resources/engine"

cp "$NATIVE_BIN" "$APP_BUNDLE/Contents/MacOS/PrintGuardPro"
chmod +x "$APP_BUNDLE/Contents/MacOS/PrintGuardPro"
cp "$ICNS_PATH" "$APP_BUNDLE/Contents/Resources/AppIcon.icns"
cp -R "$ENGINE_BUNDLE_SRC/"* "$APP_BUNDLE/Contents/Resources/engine/"

cat > "$APP_BUNDLE/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>fr</string>
  <key>CFBundleDisplayName</key>
  <string>PrintGuard Pro</string>
  <key>CFBundleExecutable</key>
  <string>PrintGuardPro</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>com.printguardpro.standalone</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>PrintGuard Pro</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>$VERSION</string>
  <key>CFBundleVersion</key>
  <string>$VERSION</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeName</key>
      <string>Document PDF</string>
      <key>CFBundleTypeRole</key>
      <string>Editor</string>
      <key>LSHandlerRank</key>
      <string>Alternate</string>
      <key>LSItemContentTypes</key>
      <array>
        <string>com.adobe.pdf</string>
      </array>
      <key>CFBundleTypeExtensions</key>
      <array>
        <string>pdf</string>
      </array>
    </dict>
  </array>
</dict>
</plist>
EOF

# 7. Sécurité stricte : vérifier qu'aucun pin_config.json n'est embarqué dans le .app
PIN_LEAKS="$(find "$APP_BUNDLE" -name "pin_config.json" 2>/dev/null || true)"
if [[ -n "$PIN_LEAKS" ]]; then
  echo "❌ ERREUR CRITIQUE : pin_config.json détecté dans le bundle .app !"
  echo "$PIN_LEAKS"
  exit 1
fi

# 8. Signature ad-hoc et vérification
echo "🔏 Signature ad-hoc de PrintGuard Pro.app..."
codesign --force --deep --sign - "$APP_BUNDLE"
codesign --verify --deep --strict "$APP_BUNDLE"

# 9. Créer le .dmg Standalone
echo "💿 Création de l'image disque $OUT_DMG..."
mkdir -p "$DMG_STAGE"
cp -R "$APP_BUNDLE" "$DMG_STAGE/PrintGuard Pro.app"
ln -s /Applications "$DMG_STAGE/Applications"

cat > "$DMG_STAGE/LISEZ-MOI.txt" <<EOF
PrintGuard Pro v$VERSION — Edition Standalone ($ARCH)
==========================================================

1. Installation
   Glissez « PrintGuard Pro.app » vers le dossier « Applications ».
   Aucun Python, pip ou Adobe Acrobat n'est requis sur ce Mac.

2. Premier lancement
   - Au premier démarrage, créez votre code PIN secret directement
     dans la fenêtre PrintGuard Pro pour activer ce Mac.
   - Si macOS affiche une alerte Gatekeeper (application non notariée),
     faites Clic droit -> Ouvrir la première fois (ou Réglages Système ->
     Confidentialité et sécurité -> Ouvrir quand même).

3. Utilisation
   - Glissez-déposez un PDF dans la fenêtre ou sur l'icône du Dock.
   - Les dossiers Hotfolder « PrintGuard - Dépôt » et « PrintGuard - Sortie »
     peuvent être créés sur le Bureau depuis l'onglet Hotfolder.
   - Si Adobe Acrobat Pro n'est pas installé, l'ouverture externe
     bascule automatiquement sur Aperçu macOS.
EOF

rm -f "$OUT_DMG"
hdiutil create \
  -volname "PrintGuard Pro $VERSION Standalone" \
  -srcfolder "$DMG_STAGE" \
  -ov \
  -format UDZO \
  "$OUT_DMG" >/dev/null

APP_SIZE="$(du -sh "$APP_BUNDLE" | awk '{print $1}')"
DMG_SIZE="$(du -h "$OUT_DMG" | awk '{print $1}')"
DMG_SHA="$(shasum -a 256 "$OUT_DMG" | awk '{print $1}')"

echo ""
echo "✅ Application générée : $APP_BUNDLE ($APP_SIZE)"
echo "✅ DMG Standalone      : $OUT_DMG ($DMG_SIZE)"
echo "🔒 Vérifié sans code PIN (aucun pin_config.json embarqué) et signé (codesign --strict)."
echo "🖥️  Architecture       : $ARCH"
echo "🔑 SHA-256 DMG         : $DMG_SHA"
echo ""
echo "👉 Pour publier sur GitHub Releases :"
echo "   1. Allez sur https://github.com/$GITHUB_REPO/releases/new"
echo "   2. Tag : v$VERSION  |  Joignez : $OUT_DMG"
