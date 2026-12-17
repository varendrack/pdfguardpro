# PrintGuard Pro v1.4.2 — Suite Prépresse pour Adobe Acrobat Pro (macOS 26.1) & Standalone (macOS / Windows 64 bits)

**PrintGuard Pro** est une suite complète de contrôle en amont (*Preflight*), de Listes d’Actions prépresse et d’inspection PDF pour **Adobe Acrobat Pro 26.1** (macOS Intel `x86_64` et Apple Silicon `arm64`), conçue **sans aucun risque de dégrader le logiciel Adobe** et protégée par **code PIN d’activation**.

## Pourquoi c’est 100 % sûr pour Adobe Acrobat ?
- **Aucune modification** du bundle `/Applications/Adobe Acrobat DC/Adobe Acrobat.app/`.
- **Aucun binaire C++** injecté dans le processus d’Acrobat (zéro risque de crash ou de blocage par le mode *Plugins certifiés*).
- Un unique script léger (`PrintGuardPro.js`) est déposé dans `~/Library/Application Support/Adobe/Acrobat/DC/JavaScripts/`.
- Le moteur prépresse tourne dans un processus local isolé (`127.0.0.1:47821`) avec son propre environnement Python.

---

## Protection par code PIN (Activation unique par Mac)
1. **Définir votre code PIN secret** : double-cliquez sur **`set_pin.command`** (ou lancez `./set_pin.command`).
   - Le PIN est haché localement en **PBKDF2-HMAC-SHA256** (200 000 itérations) dans `engine/pin_config.json` (jamais stocké en clair).
   - Verrouillage progressif anti-bruteforce après 5 tentatives erronées.
2. **Premier usage sur un Mac** : Acrobat ou **PrintGuard Studio** (`http://127.0.0.1:47821`) demande votre code PIN. Une fois saisi, un jeton d’activation HMAC est lié à l’identifiant matériel (`IOPlatformUUID`) de ce Mac : il ne sera plus redemandé, et une copie du dossier vers un autre Mac restera verrouillée.
3. Vous pouvez reverrouiller manuellement le poste à tout moment via le bouton **🔒 Verrouiller** dans le Studio.

---

## Installation & Désinstallation en 1 clic

### Installer
1. Double-cliquez sur **`install.command`** (ou dans le Terminal : `./install.command`) :
   - Crée un environnement Python isolé dans `~/Library/Application Support/PrintGuardPro/venv` et déploie le moteur dans `~/Library/Application Support/PrintGuardPro/app/`.
   - Copie `acrobat_plugin/PrintGuardPro.js` dans `~/Library/Application Support/Adobe/Acrobat/DC/JavaScripts/`.
   - Active le service local en tâche de fond (`com.printguardpro.engine`) sur `http://127.0.0.1:47821`.
2. Double-cliquez sur **`set_pin.command`** pour définir votre code PIN personnel.
3. Quittez complètement **Adobe Acrobat Pro 26.1** (`Cmd+Q`) puis rouvrez-le :
   - **Nouvelle interface Acrobat** : menu **Modules externes (Extensions) → PrintGuard Pro**
   - **Interface classique** : menu **Édition → PrintGuard Pro**

### Désinstaller
Double-cliquez sur **`uninstall.command`** (ou `./uninstall.command`) :
- Arrête le service local, supprime `PrintGuardPro.js` et `~/Library/Application Support/PrintGuardPro/`.
- Adobe Acrobat Pro 26.1 retrouve exactement son état d’origine.

### Mode autonome (sans ouvrir Acrobat)
Double-cliquez sur **`start_studio.command`** pour ouvrir directement l’interface Studio dans votre navigateur.

---

## Version Standalone (`PrintGuard Pro.app` — sans Acrobat ni Python)

Une édition 100 % autonome est disponible sous forme d’application macOS native **`PrintGuard Pro.app`** (fenêtre dédiée `WKWebView`, icône Dock, glisser-déposer de PDF et moteur prépresse Python embarqué) :

- **Zéro prérequis sur le Mac cible** : aucun Python, `pip` ni Adobe Acrobat Pro n’est nécessaire.
- **Premier lancement** : si aucun code PIN n’existe encore, l’application vous propose directement de créer votre code PIN secret dans la fenêtre (lié à l’identifiant matériel du Mac). Si l’édition Acrobat est déjà configurée sur le même Mac, le code PIN et les Hotfolders sont partagés automatiquement.
- **Ouverture externe sans Acrobat** : si Adobe Acrobat Pro n’est pas installé, les actions « Ouvrir » et « PDF annoté » basculent automatiquement sur **Aperçu macOS** et le Finder.
- **Glisser-déposer** : déposez vos PDF directement dans la fenêtre ou sur l’icône `PrintGuard Pro.app` dans le Dock.
- **Générer l’application et le `.dmg` Standalone** : lancez **`./build_standalone.command`** pour compiler `dist/PrintGuard Pro.app` (signé et garanti sans `pin_config.json`) et produire `dist/PrintGuardPro-<version>-Standalone.dmg`.

---

## Version Windows 64 bits (`PrintGuard Pro.exe` — Portable & Installateur)

Une édition **Windows 64 bits (x64)** autonome est incluse avec fenêtre dédiée **Edge WebView2** (`pywebview`, avec repli automatique sur Edge/Chrome en mode `--app=`) et moteur prépresse embarqué :

- **Zéro prérequis sur le PC cible** : aucun Python, `pip` ni Adobe Acrobat Pro n’est requis.
- **Premier lancement** : si aucun code PIN n’existe dans `%LOCALAPPDATA%\PrintGuardPro`, l’application vous propose de créer votre code PIN secret directement dans la fenêtre (lié au `MachineGuid` du PC).
- **Repli sans Acrobat & Explorateur Windows** : si Adobe Acrobat Pro n’est pas installé sur le PC, l’ouverture externe utilise le lecteur PDF par défaut de Windows et la révélation de fichier ouvre l’Explorateur Windows.
- **Hotfolders Bureau Windows** : l’onglet Hotfolder crée les raccourcis `.lnk` avec icônes personnalisées `.ico` sur le Bureau Windows (y compris si le Bureau est redirigé vers OneDrive).
- **Compiler sur un PC Windows 64 bits** : double-cliquez sur **`build_windows.bat`** (ou lancez `powershell -NoProfile -ExecutionPolicy Bypass -File build_windows.ps1`) pour produire :
  - `dist\PrintGuardPro-<version>-Win64-Portable.zip`
  - `dist\PrintGuardPro-<version>-Win64-Setup.exe` *(si Inno Setup 6 est installé)*
- **Compilation automatique via GitHub Actions** : le workflow [`.github/workflows/build-windows.yml`](.github/workflows/build-windows.yml) compile et teste automatiquement la version Windows 64 bits sur `windows-latest` et publie les deux paquets sur GitHub Releases lors des tags `v*`.

---

## Mises à jour GitHub & Création du `.dmg`
- **Dépôt GitHub officiel** : `https://github.com/varendrack/pdfguardpro`
- **Contrôle de version intégré** : PrintGuard Studio vérifie automatiquement la dernière release GitHub au démarrage (et via **Exporter ▾ → Vérifier les mises à jour**). Lorsqu'une nouvelle version est disponible, une fenêtre propose de télécharger et d'ouvrir directement le nouveau `.dmg`.
- **Politique de sécurité PIN** : chaque `.dmg` est généré **sans `engine/pin_config.json`**. À chaque installation ou mise à jour depuis un `.dmg`, `install.command` révoque l'ancienne activation afin que l'administrateur initialise un code PIN via **`set_pin.command`**.
- **Générer le `.dmg` de distribution** : lancez **`./build_dmg.command`** pour produire `dist/PrintGuardPro-<version>.dmg` prêt à être uploadé dans GitHub Releases (tag `v<version>`).

---

## Fonctionnement en Hotfolder (Dossiers Dépôt & Sortie sur le Bureau)
Lors de l’installation (`install.command`), deux dossiers avec icônes personnalisées sont ajoutés sur votre **Bureau** :
- **`PrintGuard - Dépôt`** *(icône bleue avec flèche entrante)* : glissez-déposez vos PDF à traiter dans ce dossier.
- **`PrintGuard - Sortie`** *(icône verte avec coche de validation)* : récupérez vos PDF corrigés (`_fixed.pdf`, `_edited.pdf`, `_preflight_annotated.pdf` et rapports HTML).

### Fonctionnement automatique
1. Dès qu’un PDF est déposé dans **`PrintGuard - Dépôt`**, le service d’arrière-plan attend que la copie soit terminée puis exécute la recette et le profil configurés (par défaut : *Préparer pour Impression Offset* + contrôle *Offset CMJN 300 DPI*).
2. Le PDF corrigé est enregistré dans **`PrintGuard - Sortie`** (sans collision de nom) et une notification macOS vous prévient.
3. Le PDF original est archivé dans `~/Library/Application Support/PrintGuardPro/hotfolder/Archives/` pour ne jamais être perdu ni retraité en boucle.
4. En cas de fichier corrompu, il est isolé dans `PrintGuard - Sortie/Erreurs/` avec un fichier `_erreur.txt`. Si l’option **Trier Sortie (Conformes / Alertes / Erreurs)** est cochée, chaque PDF traité est automatiquement classé dans le sous-dossier correspondant à son statut final.
5. L’onglet **Hotfolder** dans PrintGuard Studio permet de mettre en pause, choisir la recette automatique, activer les rapports HTML/PDF annotés, créer des **Multi-Hotfolders** personnalisés (avec recette/profil dédiés) et consulter l’historique.

---

## Fonctionnalités incluses
1. **Preflight (Contrôle en amont)** :
   - Profils intégrés : *Offset CMJN 300 DPI*, *PDF/X-1a Strict*, *PDF/X-4*, *Grand Format 150 DPI*, *Numérique RVB* (+ profils personnalisés).
   - Détection : Boîtes PDF (`MediaBox`, `CropBox`, `TrimBox`, `BleedBox`, `ArtBox`), fond perdu insuffisant ou éléments stoppant au bord de coupe, **Zone tranquille (*Safe Margin*)**, **Codes-barres 1D & QR codes** (non noir pur, défonce, DPI < 300), DPI effectif réel des images, espaces couleur (RVB / Lab / Tons directs), polices non incorporées / Type 3, petit texte noir RVB/quadri, filets fins (*hairlines*), surimpression blanche, transparences, et **Taux d’encrage maximal (TAC)** via rendu CMJN.
2. **Rapports visuels** :
   - **PDF annoté natif Acrobat** (`_preflight_annotated.pdf`) : chaque erreur est placée aux coordonnées exactes dans Acrobat (*Commentaires*).
   - **Rapport HTML imprimable** (`_preflight_report.html`).
3. **Listes d’Actions (Action Lists)** :
   - Préparation Offset / FOGRA51 / FOGRA52 (préserve automatiquement les traits de coupe et fonds perdus existants, ou génère 3 mm si absents), conversion RVB → CMJN, noir pur 100 % K + surimpression, limitation TAC ≤ 300 %, rééchantillonnage DPI, mise à l’échelle/centrage en mm, calques masqués, **conversion Tons directs → CMJN 100 % vectorielle** (en préservant `/All` et `/SMask`), **conversion Codes-barres & QR en 100 % Noir pur**, **vectorisation des polices en courbes Bézier**, aplatissement CMJN.
4. **Inspecteur d’objets, Séparations, Loupe & Comparateur** :
   - **Loupe densitométrique ×4 avec mire de visée (`I`)** : mesure en direct `C/M/J/N`, tons directs et `TAC%`.
   - **Visionneuse de plaques / séparations** : activation individuelle, mode **Solo** et **Vue film N&B**.
   - **Édition isolée d’éléments (`V` / `M`)** : sélection unitaire, par zone ou par attributs similaires (*Même couleur, Même espace, Filets fins, Même police*) ; **édition rapide du texte**, **déplacement en mm & alignement (`Centrer H/V`, `Zone sûre`)**, modification sans fuite d’état de la colorimétrie (CMJN / RVB / Ton direct / Gris), surimpression/défonce et épaisseur de filet, avec **Aperçu direct** non destructif, **Suppression (`Suppr`)** et **Annuler (`⌘Z`)**.
   - **Comparateur visuel `Avant / Après`** à rideau glissable, repère **Zone sûre**, carte thermique **TAC** et édition des dimensions `TrimBox` et `BleedBox` en mm.
