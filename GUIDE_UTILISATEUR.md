<p align="center">
  <img src="docs/assets/logo-printguard.svg" alt="PrintGuard Pro" width="128" />
</p>

<h1 align="center">Guide Utilisateur — PrintGuard Pro v1.4.1</h1>

<p align="center">
  <em>Version mise en page prête à imprimer ou diffuser : <a href="GUIDE_UTILISATEUR.pdf"><strong>GUIDE_UTILISATEUR.pdf</strong></a></em>
</p>

**PrintGuard Pro** est une suite complète de contrôle en amont (*Preflight*), de correction automatique par Listes d’Actions, d’inspection visuelle PDF (boîtes, séparations, loupe densitométrique, encrage TAC, édition isolée d’objets) et de traitement automatique par Hotfolders pour **Adobe Acrobat Pro 26.1** sur **macOS** (Intel `x86_64` et Apple Silicon `arm64`).

Il fonctionne également de manière autonome via son interface web locale **PrintGuard Studio** (`http://127.0.0.1:47821`), sans même avoir besoin d’ouvrir Adobe Acrobat.

> **Deux garanties fondamentales :**
> - **100 % sûr pour Adobe Acrobat :** aucune modification n’est apportée à `/Applications/Adobe Acrobat DC/Adobe Acrobat.app/` et aucun binaire C++ n’est injecté. Seul un script léger (`PrintGuardPro.js`) est installé dans le dossier utilisateur d’Acrobat, relié à un moteur local isolé.
> - **Vos originaux sont toujours préservés :** toute correction, édition de boîtes ou annotation génère un nouveau fichier dans `PrintGuard - Sortie` (`_fixed.pdf`, `_edited.pdf`, `_preflight_annotated.pdf`), sans jamais écraser le PDF source.

---

## Table des matières

- [1. Prérequis et compatibilité](#1-prérequis-et-compatibilité)
- [2. Installation via l’image disque DMG et première activation](#2-installation-via-limage-disque-dmg-et-première-activation)
- [3. Choisir son mode de travail](#3-choisir-son-mode-de-travail)
- [4. Utiliser PrintGuard Pro depuis Adobe Acrobat Pro](#4-utiliser-printguard-pro-depuis-adobe-acrobat-pro)
- [5. Maîtriser PrintGuard Studio](#5-maîtriser-printguard-studio)
  - [5.1 Barre supérieure et chargement d’un PDF](#51-barre-supérieure-et-chargement-dun-pdf)
  - [5.2 Onglet Contrôle (Preflight)](#52-onglet-contrôle-preflight)
  - [5.3 Onglet Actions (Listes d’Actions)](#53-onglet-actions-listes-dactions)
  - [5.4 Onglet Encres](#54-onglet-encres)
  - [5.5 Aperçu central, outils interactifs, comparateur et raccourcis clavier](#55-aperçu-central-outils-interactifs-comparateur-et-raccourcis-clavier)
  - [5.6 Inspecteur de droite (TAC, Séparations, Boîtes PDF et Édition d’objets)](#56-inspecteur-de-droite-tac-séparations-boîtes-pdf-et-édition-dobjets)
- [6. Automatisation par Hotfolder (Dossiers Bureau)](#6-automatisation-par-hotfolder-dossiers-bureau)
- [7. Rapports de contrôle et fichiers générés](#7-rapports-de-contrôle-et-fichiers-générés)
- [8. Gestion du code PIN, sécurité et mises à jour](#8-gestion-du-code-pin-sécurité-et-mises-à-jour)
- [9. Désinstallation](#9-désinstallation)
- [10. Dépannage et emplacements techniques](#10-dépannage-et-emplacements-techniques)

---

## 1. Prérequis et compatibilité

- **Système d’exploitation :** macOS (architecture Intel `x86_64` ou Apple Silicon `arm64`).
- **Python 3 :** requis pour le moteur prépresse. S’il est absent, macOS propose d’installer les outils en ligne de commande (`xcode-select --install`).
- **Adobe Acrobat Pro 26.1 :** nécessaire uniquement pour utiliser le menu *PrintGuard Pro* directement dans Acrobat et ouvrir automatiquement les PDF corrigés ou annotés.
- **Navigateur web moderne :** Safari, Chrome, Edge ou Firefox pour utiliser **PrintGuard Studio** sur `http://127.0.0.1:47821`.

---

## 2. Installation via l’image disque DMG et première activation

### Étape 1 — Monter le `.dmg` et lancer l’installation

1. Téléchargez **`PrintGuardPro-1.3.0.dmg`** (depuis GitHub Releases ou fourni par votre administrateur) puis double-cliquez dessus pour monter le volume **`PrintGuard Pro 1.3.0`**.
2. Dans la fenêtre du volume `.dmg` ouvert, double-cliquez sur **`install.command`**.
   > **Astuce macOS (Gatekeeper) :** si macOS bloque le premier lancement d’un fichier `.command`, faites un **clic droit → Ouvrir** sur le fichier, puis confirmez l’ouverture.
3. L’installeur effectue automatiquement :
   - la création d’un environnement Python isolé dans `~/Library/Application Support/PrintGuardPro/venv` ;
   - le déploiement du moteur dans `~/Library/Application Support/PrintGuardPro/app/` ;
   - la copie du bridge Acrobat `PrintGuardPro.js` dans `~/Library/Application Support/Adobe/Acrobat/DC/JavaScripts/` ;
   - la création des raccourcis **`PrintGuard - Dépôt`** et **`PrintGuard - Sortie`** avec leurs icônes personnalisées sur votre **Bureau** ;
   - le démarrage du service local en tâche de fond (`com.printguardpro.engine`) sur `http://127.0.0.1:47821`.

### Étape 2 — Définir le code PIN administrateur

1. Toujours depuis le volume `.dmg` monté, double-cliquez sur **`set_pin.command`** *(impérativement après `install.command`, le volume `.dmg` étant en lecture seule et livré sans PIN)*.
2. Saisissez votre code PIN secret (**4 à 32 caractères** — la saisie reste masquée à l’écran), puis confirmez-le.
3. Le code PIN est haché localement en **PBKDF2-HMAC-SHA256** (200 000 itérations) dans `pin_config.json` (permissions `0600`) et n’est jamais stocké en clair.
4. Une fois terminé, vous pouvez **éjecter le volume `.dmg`**.

### Étape 3 — Redémarrer Adobe Acrobat Pro

Quittez complètement **Adobe Acrobat Pro 26.1** (`Cmd+Q`), puis rouvrez-le afin que le menu **PrintGuard Pro** soit chargé.

### Étape 4 — Activer ce Mac (première utilisation)

Lors de la première action depuis Acrobat ou à la première ouverture de **PrintGuard Studio**, un écran d’activation vous demande votre code PIN :

- Saisissez le code PIN défini à l’étape 2.
- Une fois validé, un jeton d’activation HMAC est lié à l’identifiant matériel (`IOPlatformUUID`) de ce Mac : **le PIN ne vous sera plus redemandé** sur ce poste.
- Une copie des fichiers vers un autre Mac restera verrouillée tant que le PIN n’y aura pas été saisi.
- **Protection anti-bruteforce :** après **5 tentatives erronées**, un verrouillage temporaire progressif s’applique (30 secondes au premier palier, puis doublement à chaque nouvelle série de 5 échecs).

---

## 3. Choisir son mode de travail

PrintGuard Pro propose trois modes complémentaires utilisant le même moteur prépresse :

| Mode | Idéal pour… | Comment y accéder |
| :--- | :--- | :--- |
| **Adobe Acrobat Pro** | Contrôler, annoter ou corriger en un clic le PDF déjà ouvert à l’écran. | Menu **Modules externes (Extensions) → PrintGuard Pro** *(ou **Édition → PrintGuard Pro** en vue classique)* |
| **PrintGuard Studio** | Inspecter visuellement les pages, afficher la carte d’encrage TAC, ajuster les boîtes en mm, composer des recettes sur mesure et piloter le Hotfolder. | Double-cliquer sur **`start_studio.command`** ou ouvrir `http://127.0.0.1:47821` |
| **Hotfolder Bureau** | Traiter des lots de PDF en arrière-plan sans ouvrir d’interface. | Glisser-déposer vos PDF dans **`PrintGuard - Dépôt`** sur le Bureau |

---

## 4. Utiliser PrintGuard Pro depuis Adobe Acrobat Pro

Dans Adobe Acrobat Pro 26.1, ouvrez le menu :
- **Nouvelle interface Acrobat :** **Modules externes (Extensions) → PrintGuard Pro**
- **Interface classique :** **Édition → PrintGuard Pro**

Vous y disposez de **6 commandes** :

1. **`1. Analyser ce PDF dans PrintGuard Studio`**  
   Envoie le document actif vers PrintGuard Studio, lance l’analyse prépresse et ouvre l’interface web directement sur la page en cours.
2. **`2. Contrôle Offset & Rapport annoté dans Acrobat`**  
   Exécute le contrôle *Offset / Imprimerie CMJN (Standard)*, affiche un résumé du nombre d’erreurs critiques et d’avertissements, génère un fichier `_preflight_annotated.pdf` dans `PrintGuard - Sortie` et l’ouvre dans Acrobat avec les commentaires placés aux coordonnées exactes.
3. **`3. Préparer Papier Couché — FOGRA51 (Bleed 3mm + CMJN)`**  
   Prépare le document pour **papier couché** (ISO 12647-2 *PSO Coated v3*) : fond perdu 3 mm préservé ou généré, conversion CMJN `FOGRA51`, noir texte 100 % K **en surimpression (`OP`/`op` + `OPM 1`)**, TAC ≤ 300 %, intégration de l’`OutputIntent FOGRA51` et suppression des calques masqués, puis ouvre `_fixed.pdf` dans Acrobat.
4. **`4. Préparer Papier Offset — FOGRA52 (Bleed 3mm + CMJN)`**  
   Prépare le document pour **papier offset / non couché** (ISO 12647-2 *PSO Uncoated v3*) : fond perdu 3 mm préservé ou généré, conversion CMJN `FOGRA52`, noir texte 100 % K **en surimpression (`OP`/`op` + `OPM 1`)**, TAC ≤ 300 %, intégration de l’`OutputIntent FOGRA52` et suppression des calques masqués, puis ouvre `_fixed.pdf` dans Acrobat.
5. **`5. Inspecter Boîtes de la page active (mm)`**  
   Affiche instantanément une boîte de dialogue Acrobat indiquant les dimensions en millimètres de `Media`, `Crop`, `Trim`, `Bleed` et `Art` pour la page active.
6. **`6. Ouvrir PrintGuard Studio (sans PDF)`**  
   Ouvre `http://127.0.0.1:47821` dans votre navigateur par défaut.

> **Bon à savoir :**
> - Enregistrez votre PDF sur disque avant de lancer les commandes 1 à 4. Si le document comporte des modifications non enregistrées dans Acrobat, un avertissement vous indique que l’analyse portera sur la dernière version enregistrée sur disque.
> - Si une boîte de dialogue signale une erreur `NotAllowedError`, consultez la section [Dépannage](#10-dépannage-et-emplacements-techniques) pour autoriser `http://127.0.0.1` dans les préférences de sécurité d’Acrobat.

---

## 5. Maîtriser PrintGuard Studio

Pour ouvrir le Studio à tout moment, double-cliquez sur **`start_studio.command`** (dans le `.dmg`), choisissez la commande n° 6 dans Acrobat ou ouvrez `http://127.0.0.1:47821` dans votre navigateur.

### 5.1 Barre supérieure et chargement d’un PDF

En haut de l’écran, la barre d’outils regroupe :
- **Chargement de document :**
  - **`📂 Ouvrir`** : ouvre le sélecteur de fichiers natif macOS pour choisir un PDF sur votre Mac.
  - **`⬆️ Importer`** : importe un PDF directement depuis le navigateur.
  - **Glisser-déposer :** déposez un fichier PDF n’importe où sur la zone d’aperçu centrale.
  - Le nom du document actif apparaît dans la pilule à droite de ces boutons.
- **Indicateur de progression (`1 Charger › 2 Contrôler › 3 Valider`) :** suit l’état d’avancement du contrôle prépresse.
- **Actions rapides à droite :**
  - Badge **`⬆️ Mise à jour`** *(visible uniquement lorsqu’une version plus récente est disponible sur GitHub)*.
  - Indicateur d’état (`Prêt`, `À jour`, `Correction…`, `Synchronisé`, etc.).
  - **`↗️ Ouvrir dans Acrobat`** : ouvre le document actif (original ou version corrigée) directement dans Adobe Acrobat Pro.
  - Menu **`Exporter ▾`** :
    - **`💬 Annoter & Ouvrir dans Acrobat`** : génère le PDF annoté (`_preflight_annotated.pdf`) et l’ouvre dans Acrobat.
    - **`📄 Rapport HTML imprimable`** : ouvre une fiche de contrôle HTML prête à imprimer ou enregistrer en PDF.
    - **`🔄 Vérifier les mises à jour`** : interroge GitHub Releases immédiatement.
    - **`🔒 Verrouiller ce Mac`** : révoque l’activation locale et reverrouille l’application par code PIN.

---

### 5.2 Onglet Contrôle (Preflight)

1. Sélectionnez un **profil de contrôle** dans la liste déroulante.
2. Cliquez sur **`Contrôler`** pour lancer (ou relancer) l’analyse.

#### Profils de contrôle intégrés

| Profil | Résolution images | Fond perdu min. | Espaces couleur | Tons directs | Texte / Filets | TAC max | Transparences & Norme |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Offset / Imprimerie CMJN (Standard)** | ≥ 300 DPI *(alerte < 250)* · 1-bit ≥ 600 DPI | **3,0 mm** *(TrimBox & BleedBox requis)* | RVB & Lab interdits | Autorisés (max 4) | Texte ≥ 5 pt · Noir riche ≤ 14 pt signalé · Filets ≥ 0,25 pt | **300 %** | Transparences autorisées · PDF/X non exigé |
| **PDF/X-1a:2001 Strict** | ≥ 300 DPI *(alerte < 250)* · 1-bit ≥ 600 DPI | **3,0 mm** *(TrimBox & BleedBox requis)* | RVB & Lab interdits | Autorisés (max 4) | Texte ≥ 5 pt · Noir riche ≤ 14 pt signalé · Filets ≥ 0,25 pt | **300 %** | **Transparences interdites** · OutputIntent / PDF/X requis |
| **PDF/X-4:2010 (Transparences autorisées)** | ≥ 300 DPI *(alerte < 220)* · 1-bit ≥ 600 DPI | **3,0 mm** *(TrimBox & BleedBox requis)* | RVB interdit · **Lab autorisé** | Autorisés (max 6) | Texte ≥ 4,5 pt · Noir riche ≤ 12 pt signalé · Filets ≥ 0,2 pt | **320 %** | Transparences autorisées · OutputIntent / PDF/X requis |
| **Grand Format / Signalétique (150 DPI)** | ≥ 150 DPI *(alerte < 120)* · 1-bit ≥ 300 DPI | **5,0 mm** *(TrimBox & BleedBox requis)* | RVB & Lab autorisés | Autorisés (max 8) | Texte ≥ 6 pt · Filets ≥ 0,5 pt | **320 %** | Transparences autorisées · PDF/X non exigé |
| **Numérique / Écran RVB** | ≥ 96 DPI *(alerte < 72)* · 1-bit ≥ 150 DPI | Non requis (`0 mm`) | RVB & Lab autorisés | Autorisés (max 99) | Texte ≥ 4 pt · Filets non vérifiés | 400 % | Transparences autorisées · PDF/X non exigé |

*(Des profils JSON personnalisés peuvent également être enregistrés via l’API dans `~/Library/Application Support/PrintGuardPro/profiles/`.)*

#### Points vérifiés par l’analyseur

- **Boîtes, fond perdu et Zone tranquille :** présence de `TrimBox` et `BleedBox`, marge de fond perdu déclarée, détection d’éléments stoppant au bord de coupe et **Zone tranquille (*Safe Margin*)** signalant les textes trop proches du massicot (`< 3 mm` en Offset / PDF/X, `< 5 mm` en Grand Format).
- **Codes-barres 1D & QR codes :** détection automatique des codes-barres et QR codes (vectoriels ou images), vérification qu’ils sont bien en **100 % Noir pur (`0/0/0/100 K`)** *(et en surimpression pour les vectoriels)* ainsi que de leur résolution (`≥ 300 DPI`), avec correction automatique en un clic.
- **Images :** résolution effective réelle (DPI), images bitmap 1-bit sous le seuil, déformation non proportionnelle (`DPI X ≠ DPI Y`).
- **Colorimétrie :** images et tracés/textes en `DeviceRGB` ou `Lab`, présence et nombre de tons directs (*Pantone / Separation*).
- **Polices et typographie :** polices non incorporées, polices Type 3, texte très petit, petit texte noir en RVB ou noir quadri (au lieu de 100 % K), **texte noir 100 % K en défonce sur fond coloré (`BLACK_TEXT_KNOCKOUT`)** *(actif sur Offset CMJN, PDF/X-1a et PDF/X-4)*.
- **Tracés, surimpression et calques :** filets trop fins (*hairlines*), surimpression blanche (`OP`/`op` avec du blanc évaluée selon l’état graphique actif — zéro faux positif lorsque le noir surimprime), transparences ou modes de fusion, calques masqués (OCG), absence d’`OutputIntent` / identifiant PDF/X.
- **Encrage maximal (TAC) :** calcul par rendu CMJN de la page (limité à la `BleedBox` lorsqu’elle est déclarée, afin d’exclure les traits de coupe `/Separation /All` hors fond perdu et éviter tout faux positif `EXCESSIVE_TAC`) et détection des zones dépassant la limite du profil.

#### Exploiter les résultats

- **Bandeau de verdict :** affiche immédiatement l’état global (`✅ Prêt pour l'impression`, `⚠️ À vérifier avant impression` ou `🛑 Corrections requises`) avec le décompte des **erreurs** et **alertes**. Si des anomalies sont réparables automatiquement, le bouton **`⚡ Corriger automatiquement (Offset)`** apparaît directement dans le bandeau.
- **Filtres :** filtrez par **`Tout`**, **`Erreurs`** ou **`Alertes`**, et cochez **`Page active`** pour n’afficher que les anomalies de la page affichée.
- **Groupes par catégorie :** cliquez sur l’en-tête d’une catégorie pour la déplier/replier (les 30 premiers éléments sont affichés par défaut avec un bouton *Afficher tout* si besoin).
- **Localisation et correction ciblée :** cliquez sur une carte d’anomalie pour basculer automatiquement sur sa page et la surligner dans l’aperçu. Lorsqu’une correction directe existe, un bouton **`⚡ Corriger`** figure sur la carte.

![PrintGuard Studio — Contrôle Preflight](docs/assets/screen_preflight.png)

---

### 5.3 Onglet Actions (Listes d’Actions)

Les Listes d’Actions exécutent des chaînes de corrections automatiques et enregistrent toujours le résultat dans **`PrintGuard - Sortie`** (`_fixed.pdf`), puis relancent un re-contrôle avec le profil sélectionné.

#### Recettes prêtes à l’emploi (1 clic)

Chaque carte propose **`⚡ Exécuter`** *(traite et affiche dans le Studio)* et **`+ Acrobat`** *(traite et ouvre le PDF corrigé dans Acrobat)* :

> **Profils colorimétriques FOGRA51 & FOGRA52 (ISO 12647-2:2013) :**
> - **`FOGRA51` (*PSO Coated v3*)** pour **papier couché** (brillant / mat) ;
> - **`FOGRA52` (*PSO Uncoated v3*)** pour **papier offset / non couché** (absorption d’encre plus forte).
> Les deux utilisent LittleCMS 2 avec les profils ICC officiels (`PSOcoated_v3.icc` / `PSOuncoated_v3_FOGRA52.icc`), plafonnent le TAC à **300 %** et intègrent l’`OutputIntent` PDF/X correspondant dans le fichier généré.

> **Surimpression du noir 100 % K & Traits de coupe (`/All`) :**
> - **Surimpression du noir (`OP`/`op` + `OPM 1`) :** tout texte ou tracé noir pur 100 % K posé sur un fond coloré doit surimprimer afin d’éviter les liserés blancs au repérage presse. PrintGuard Pro active automatiquement `OP`/`op` + `OPM 1` sur le noir 100 % K (y compris sur les exports InDesign avec `/GS0 gs`) tout en laissant le blanc et les autres couleurs en défonce.
> - **Traits de coupe en ton de repérage (`/Separation /All`) :** les hirondelles sont tracées à `3 mm` hors `TrimBox` (longueur `5 mm`, filet `0,25 pt`) en couleur de repérage `/All` à 100 % afin d’apparaître sur toutes les plaques CMJN et tons directs, avec agrandissement automatique de la `MediaBox` si nécessaire.

1. **Préparer Papier Couché — FOGRA51 (PSO Coated v3)**  
   Fond perdu 3 mm (préservé ou miroir), conversion CMJN `FOGRA51` (images RVB/CMJN & vecteurs), noir texte 100 % K **en surimpression**, TAC ≤ 300 %, `OutputIntent FOGRA51` et suppression des calques masqués.
2. **Préparer Papier Offset / Non couché — FOGRA52 (PSO Uncoated v3)**  
   Fond perdu 3 mm (préservé ou miroir), conversion CMJN `FOGRA52` adaptée au papier offset / non couché, noir texte 100 % K **en surimpression**, TAC ≤ 300 %, `OutputIntent FOGRA52` et suppression des calques masqués.
3. **Préparer pour Impression Offset (Tout-en-un)**  
   Préserve automatiquement les traits de coupe et fonds perdus existants s’ils atteignent au moins 3 mm (ou génère 3 mm par extension miroir si absents), convertit RVB → CMJN générique, force les textes noirs en 100 % K **et active leur surimpression**, puis supprime les calques masqués.
4. **Ajouter fond perdu 3 mm (Miroir bords)**  
   Étend les bords de la `TrimBox` de 3 mm par effet miroir et met à jour `TrimBox` & `BleedBox`.
5. **Ajouter traits de coupe (Hirondelles)** (`add_crop_marks_only`)  
   Trace les 8 traits de coupe vectoriels aux 4 coins de la `TrimBox` (longueur `5 mm`, décalage `3 mm`, filet `0,25 pt`, ton de repérage `/Separation /All` ou noir 100 % K) en agrandissant la `MediaBox` si nécessaire.
6. **Fond perdu 3 mm + Traits de coupe** (`add_bleed_and_crop_marks`)  
   Génère 3 mm de fond perdu miroir (si absent) puis trace les hirondelles hors fond perdu avec marge de `MediaBox` automatique.
7. **Convertir RVB → CMJN & Noir 100% K**  
   Convertit les images, vecteurs et textes RVB en CMJN (conversion GCR), bascule les textes noirs sombres en `0/0/0/100 K` **et active la surimpression du noir**.
8. **Aplatir transparences & Optimiser 300 DPI**  
   Rastérise les pages en CMJN à 300 DPI pour une compatibilité maximale avec les RIP anciens et PDF/X-1a.
9. **Optimiser poids fichier (Images 150 DPI)**  
   Rééchantillonne les images haute résolution (> 180 DPI) à 150 DPI et supprime les calques masqués.
11. **Passer Codes-barres & QR en 100 % Noir pur** (`fix_barcodes_only`)  
    Détecte les codes-barres 1D et QR codes (vectoriels ou images) et les convertit en `0/0/0/100 K` pur avec surimpression sur les barres/modules vectoriels.
12. **Vectoriser toutes les polices** (`outline_fonts_only`)  
    Convertit tous les textes du PDF en tracés vectoriels Bézier tout en préservant leur colorimétrie (`CMJN`, `Pantone`, `RVB`) et leur surimpression, et supprime les polices embarquées.

#### Composer une liste d’actions personnalisée

Dépliez **« Composer une liste d’actions personnalisée »** pour assembler votre propre enchaînement :
1. Choisissez une action dans la liste déroulante et cliquez sur **`+ Ajouter`**.
2. Répétez pour chaque étape souhaitée (les boutons de tri/suppression permettent d’ajuster la liste).
3. *(Optionnel)* Saisissez un nom et cliquez sur **`💾`** pour enregistrer la recette dans vos Listes d’Actions réutilisables (utilisable aussi dans le Hotfolder).
4. Cliquez sur **`▶ Exécuter les étapes`** pour lancer le pipeline sur le PDF actif, ou sur **`✕`** pour vider le constructeur.

![PrintGuard Studio — Listes d’Actions](docs/assets/screen_actions.png)

**Catalogue des 16 étapes disponibles :**

| Action | Rôle et paramètres par défaut |
| :--- | :--- |
| **Définir TrimBox & BleedBox** (`set_page_boxes`) | Normalise `MediaBox`, `TrimBox` et `BleedBox` (`bleed_mm: 3.0`, `margin_mm: 5.0`). |
| **Générer fond perdu (Miroir)** (`add_bleed_mirror`) | Étend les bords de la `TrimBox` par effet miroir dans la `BleedBox` (`bleed_mm: 3.0`). |
| **Ajouter traits de coupe (Hirondelles)** (`add_crop_marks`) | Trace les 8 traits de coupe vectoriels aux coins de la `TrimBox` (`offset_mm: 3.0`, `length_mm: 5.0`, `stroke_pt: 0.25`, `margin_mm: 2.0`, `registration_color: True`). |
| **Convertir RVB → CMJN** (`convert_rgb_to_cmyk`) | Convertit les images et opérateurs RVB en CMJN en préservant les masques de transparence (`SMask`), avec choix optionnel de profil (`FOGRA51` / `FOGRA52`). |
| **Convertir profil CMJN (FOGRA51 / FOGRA52)** (`convert_to_icc_profile`) | Convertit images RVB/CMJN et vecteurs vers `FOGRA51` (papier couché) ou `FOGRA52` (papier offset/non couché) et intègre l’`OutputIntent` PDF/X. |
| **Forcer texte noir 100% K + Surimpression** (`enforce_black_text`) | Remplace les noirs RVB / gris neutres foncés et noirs riches neutres par `0 0 0 1` (`100 % K`) et active la surimpression (`OP`/`op` + `OPM 1`). |
| **Surimpression du noir 100% K** (`overprint_black`) | Active `OP`/`op` + `OPM 1` sur les textes et tracés déjà en noir 100 % K sans modifier les autres couleurs (`overprint_fill: True`, `overprint_stroke: True`, `min_k: 0.98`). |
| **Rééchantillonner images (DPI)** (`downsample_images`) | Réduit les images dépassant `trigger_dpi` (360 DPI) vers `target_dpi` (300 DPI). |
| **Limiter TAC (Encrage images)** (`clamp_tac`) | Plafonne `C+M+J+N` des images CMJN à `max_tac` (300 %). |
| **Mettre à l'échelle / Centrer (mm)** (`scale_or_center_page`) | Adapte proportionnellement le contenu dans un format cible en mm (défaut A4 `210 × 297 mm`). |
| **Supprimer calques masqués (OCG)** (`remove_hidden_layers`) | Supprime du flux PDF le contenu des calques actuellement masqués. |
| **Convertir Tons directs → CMJN** (`convert_spots_to_cmyk`) | Convertit **100 % en vectoriel** les tracés, textes et images *Separation / Pantone* en CMJN sans rastériser la page, préserve les masques `/SMask` et conserve les traits de coupe `/Separation /All`. |
| **Renommer un Ton direct** (`rename_spot_color`) | Renomme un ton direct dans les ressources PDF (ex. `Spot1` → `CutContour`). |
| **Aplatir transparences (CMJN)** (`flatten_transparencies`) | Aplatit les pages avec transparences en CMJN haute résolution (`dpi: 300`). |
| **Codes-barres / QR → 100% Noir pur + Surimpression** (`fix_barcodes_pure_black`) | Détecte et convertit les codes-barres 1D et QR codes vectoriels/images en noir pur `0/0/0/100 K` (+ surimpression). |
| **Vectoriser les polices (Courbes)** (`outline_fonts`) | Convertit les glyphes texte en tracés vectoriels Bézier en conservant leur colorimétrie et surimpression natives. |

---

### 5.4 Onglet Encres

L’onglet **Encres** dresse l’inventaire technique du document actif :
- **Tons directs / Pantone :** nom exact de chaque séparation détectée.
- **Polices du document :** nom de chaque police, format (`TrueType`, `Type1`, `Type0`, etc.), statut d’incorporation (`✅ Incorporée` ou `❌ NON incorporée`) et liste des pages où elle est utilisée.

---

### 5.5 Aperçu central, outils interactifs, comparateur et raccourcis clavier

Au-dessus de la zone de prévisualisation, la légende indique les repères affichés :
- **Vert (`TrimBox`) :** format fini après massicotage.
- **Rouge pointillé (`BleedBox`) :** zone de fond perdu.
- **Turquoise pointillé (`Zone sûre`) :** marge de sécurité intérieure (*Safe Margin*, défaut `3 mm` ou `5 mm` selon profil).
- **Bleu (`MediaBox`) :** format brut de la page PDF.
- **Rose / Orange (`Anomalie`) :** zone d’une erreur ou alerte détectée.

Juste sous la légende, la **barre d’outils d’inspection et de sélection** propose :
- **`↖️ Sélection` (`V`) :** survolez et cliquez sur n’importe quel texte, tracé vectoriel ou image pour l’inspecter et l’éditer. Maintenez `Maj` pour ajouter/retirer des éléments. En cas d’objets superposés, des puces **Sous le curseur** permettent de choisir précisément l’objet ciblé.
- **`⬚ Zone` (`M`) :** tracez un rectangle sur la page pour sélectionner d’un coup tous les éléments interceptés.
- **Loupe / Pipette (`I`) :** transforme le curseur en **loupe circulaire grossissante (×4) avec mire de visée bicolore** et anneau colorimétrique. Un panneau flottant affiche en direct les coordonnées en points (`pt`), le pourcentage exact de chaque séparation **`C / M / J / N`**, les **tons directs** actifs et le **TAC total %** (avec alerte si le seuil du profil est dépassé).
- **`✋ Aperçu` :** navigation pure sans sélection d’objet.
- **Filtres de type :** **`Tous`**, **`Textes`**, **`Vecteurs`**, **`Images`** pour restreindre la sélection sur la page.
- **`◧ Avant / Après` :** après toute correction automatique, édition de boîtes, modification colorimétrique ou suppression, active un **comparateur visuel à rideau glissable** permettant de vérifier instantanément la page avant et après modification *(désactivé automatiquement lors d’un `Annuler` vers le fichier d’origine ou à l’ouverture d’un nouveau PDF)*.
- **`🗑️ Supprimer` (`Suppr`)** et **`↩️ Annuler` (`⌘Z` / `Ctrl+Z`) :** supprime les éléments sélectionnés du flux PDF ou restaure l’état précédent.

Le **dock flottant** en bas de l’aperçu permet de :
- naviguer entre les pages (`◀` / `▶`) ;
- ajuster le zoom (`−`, `+`, **`Ajuster`**) ;
- activer ou masquer les surcouches :
  - **`Boîtes`** : affiche `MediaBox`, `BleedBox` et `TrimBox`.
  - **`Zone sûre`** : affiche le cadre pointillé de la marge de sécurité intérieure (`3 mm` / `5 mm`).
  - **`Anomalies`** : encadre les anomalies de la page active.
  - **`Objets`** : surligne les contours de tous les objets sélectionnables sur la page.
  - **`TAC`** : superpose la **carte thermique d’encrage** sur l’aperçu (orange/ambre entre `seuil − 30 %` et `seuil`, rouge vif au-dessus du seuil du profil, par défaut `300 %`).

![PrintGuard Studio — Carte thermique TAC et Inspecteur](docs/assets/screen_tac_inspector.png)

#### Raccourcis clavier dans PrintGuard Studio

| Touche | Action |
| :--- | :--- |
| `V` | Outil **Sélection** d’élément isolé |
| `M` | Outil **Sélection par zone** (rectangle) |
| `I` | Outil **Loupe / Pipette densitométrique** |
| `Suppr` / `Retour arrière` | Supprimer les éléments sélectionnés |
| `⌘ + Z` / `Ctrl + Z` | Annuler la dernière édition d’élément |
| `←` / `→` | Page précédente / Page suivante |
| `+` ou `=` | Zoom avant |
| `-` | Zoom arrière |
| `0` | Ajuster la page à l’écran |
| `B` | Afficher / masquer les boîtes PDF |
| `T` | Afficher / masquer la carte thermique d’encrage (TAC) |
| `Échap` | Fermer le menu `Exporter ▾` ou effacer la sélection active |

*(Les raccourcis de navigation sont automatiquement désactivés lorsque vous saisissez du texte dans un champ ou dans la fenêtre PIN.)*

---

### 5.6 Inspecteur de droite (TAC, Séparations, Boîtes PDF et Édition d’objets)

Le panneau de droite regroupe l’inspection et l’édition précise de la **page active** :

1. **Page & Encrage (TAC) :**
   - Jauge visuelle d’encrage maximal avec repère de la limite `300 %` (vert ≤ 270 %, orange > 270 %, rouge > 300 %).
   - Statistiques détaillées : TAC moyen, pourcentage de la surface dépassant la limite, espaces couleur présents, présence de transparences et état de la surimpression.
2. **Plaques / Séparations :**
   - Liste toutes les plaques détectées sur la page (**Cyan**, **Magenta**, **Jaune**, **Noir (K)** et chaque **Ton direct / Pantone**) avec pastille colorée et couverture maximale (`max %`).
   - Décochez une plaque pour simuler l’impression sans cette encre, cliquez sur **`Solo`** pour isoler une plaque unique, activez **`Vue film N&B`** pour contrôler le séparatif en niveaux de gris façon film de photogravure, ou cliquez sur **`Toutes`** pour tout réafficher.
3. **Boîtes PDF (mm) & Ajustement manuel :**
   - Résumé des dimensions de `MediaBox`, `TrimBox` et des marges de fond perdu (`G`, `D`, `H`, `B` en mm).
   - Dépliez **« Ajuster les boîtes manuellement »** pour saisir directement en millimètres : `Trim X`, `Trim Y`, `Largeur`, `Hauteur` et `Marge fond perdu` (défaut `3.0 mm`), puis cliquez sur **`✂️ Appliquer sur cette page`**. Le résultat est enregistré dans un nouveau PDF (`_edited.pdf`) dans `PrintGuard - Sortie`.
4. **Objet sélectionné & Édition isolée :**
   - Affiche les propriétés de l’élément ou de la sélection multiple (position/dimensions en mm, texte, police/corps, résolution image, espace natif, contour, surimpression/défonce).
   - **Sélectionner similaires :** sélectionne en un clic les objets de la page partageant les mêmes attributs (**`Même couleur`**, **`Même espace`**, **`Filets fins`** `≤ 0,25 pt` ou **`Même police`**).
   - **Édition rapide de texte :** lorsqu’un texte isolé est sélectionné, saisissez directement le nouveau texte dans **`Modifier le texte`** puis cliquez sur **`✏️`** (conserve automatiquement la police d’origine sur les polices standard ASCII ou bascule proprement en préservant position, taille, couleur et surimpression).
   - **Positionnement & Alignement (`mm`) :** décalez la sélection en millimètres (`ΔX`, `ΔY`, flèches rapides **`← 1` / `→ 1` / `↑ 1` / `↓ 1`**) ou alignez-la en un clic sur la `TrimBox` (**`Centrer H`**, **`Centrer V`**, **`Zone sûre`**).
   - **Colorimétrie isolée :** cochez **`Modifier la couleur`**, choisissez la **Cible** (`Fond`, `Contour`, `Les deux`) et convertissez l’élément en **CMJN**, **RVB**, **Ton direct** (nom Pantone/Spot, teinte `%` et équivalent CMJN) ou **Gris**, sans aucune fuite vers les objets voisins.
   - **Surimpression / Défonce :** basculez l’élément en **`Défonce`**, **`Surimpression`** (`OP`/`op` + `OPM 1`) ou **`Inchangé`**.
   - **Épaisseur de filet :** pour les tracés vectoriels, cochez **`Épaisseur filet`** et ajustez l’épaisseur en `pt` de façon isolée.
   - **Aperçu direct (`👁️`) :** activé par défaut, prévisualise en temps réel sur l’image centrale le rendu exact de vos réglages (couleur, surimpression, épaisseur de filet) avant même d’enregistrer. Le bouton **`↺`** réinitialise vos curseurs et l’aperçu.
   - Cliquez sur **`🎨 Appliquer`** pour générer le nouveau PDF (`_edited.pdf`) ou sur **`🗑️`** pour supprimer la sélection (annulable avec **`↩️ Annuler`**).

---

## 6. Automatisation par Hotfolder (Dossiers Bureau)

Dès l’installation, PrintGuard Pro crée deux raccourcis sur votre **Bureau** :
- **`PrintGuard - Dépôt`** *(icône bleue avec flèche entrante)* : dossier surveillé en permanence par le service d’arrière-plan.
- **`PrintGuard - Sortie`** *(icône verte avec coche de validation)* : dossier où arrivent tous vos PDF corrigés et rapports.

<p align="center">
  <img src="docs/assets/icon-depot.png" alt="PrintGuard - Dépôt" width="84" />
  &nbsp;&nbsp;➜&nbsp;&nbsp;
  <img src="docs/assets/icon-sortie.png" alt="PrintGuard - Sortie" width="84" />
</p>

![PrintGuard Studio — Configuration Hotfolder](docs/assets/screen_hotfolder.png)

### Fonctionnement automatique pas à pas

1. Glissez-déposez un ou plusieurs PDF dans **`PrintGuard - Dépôt`** sur votre Bureau.
2. Le moteur attend que la copie soit totalement terminée et vérifie l’en-tête `%PDF-` du fichier.
3. Il applique la **Recette** configurée (par défaut : *Préparer pour Impression Offset (Tout-en-un)*), puis effectue un re-contrôle selon le **Profil** sélectionné (par défaut : *Offset / Imprimerie CMJN (Standard)*).
4. Le PDF corrigé est enregistré dans **`PrintGuard - Sortie`** sous le nom `<nom>_fixed.pdf` *(les suffixes `_fixed` / `_edited` déjà présents ne sont pas empilés, et un suffixe `_2`, `_3`… évite toute collision si un fichier homonyme existe déjà)*.
5. Le PDF original est **archivé automatiquement** (horodaté) dans `~/Library/Application Support/PrintGuardPro/hotfolder/Archives/` afin de n’être ni perdu ni retraité en boucle.
6. Une notification macOS vous indique le statut (`PASSED`, `WARNING`, `FAILED`) et le nombre d’erreurs/alertes restantes.
7. **En cas de fichier corrompu ou illisible :** il est isolé dans **`PrintGuard - Sortie/Erreurs/`** accompagné d’un fichier texte `<nom>_erreur.txt` détaillant la cause.

### Configurer le Hotfolder dans PrintGuard Studio

Ouvrez l’onglet **`Hotfolder`** dans la colonne de gauche pour :
- **Activer ou mettre en pause** la surveillance automatique via l’interrupteur **`Actif`**.
- **Ouvrir rapidement les dossiers** dans le Finder (**`📥 Dépôt`**, **`📤 Sortie`**) ou recréer/réparer les raccourcis et icônes du Bureau (**`🖥️ Icônes`**).
- **Choisir le traitement automatique :**
  - *Recette appliquée à l’arrivée* (toutes les recettes intégrées et personnalisées) ;
  - *Profil de re-contrôle* ;
  - Options : **`Rapport HTML`**, **`PDF annoté`**, **`Ouvrir Acrobat`** (ouvre automatiquement chaque PDF produit dans Acrobat), **`Notifications`** (alertes macOS) et **`Trier Sortie (Conformes / Alertes / Erreurs)`** *(classe automatiquement les fichiers traités dans `Sortie/Conformes/`, `Sortie/Alertes/` ou `Sortie/Erreurs/` selon le résultat du re-contrôle)*.
- **Multi-Hotfolders (dossiers supplémentaires) :**
  - Dépliez **« Multi-Hotfolders (dossiers supplémentaires) »** pour créer autant de files de dépôt dédiées que nécessaire (ex. un hotfolder *Client Urgent*, un *FOGRA52*, un *Web 150 DPI*), chacune avec son nom, sa recette, son profil, son option de tri par statut, ses propres boutons **Actif**, **Dépôt**, **Sortie** et **Supprimer** (`~/Library/Application Support/PrintGuardPro/hotfolder/custom/<id>/`).
- **Consulter l’historique récent :** liste des 50 derniers traitements (dossier source, dossier de routage, statut, durée, recette appliquée) avec bouton **`Effacer`**.

> **Note de sécurité :** lorsque PrintGuard Pro est verrouillé (code PIN non encore saisi sur ce Mac), le Hotfolder suspend le traitement automatique jusqu’au déverrouillage.

---

## 7. Rapports de contrôle et fichiers générés

### PDF annoté natif Acrobat (`_preflight_annotated.pdf`)
- Généré via **`Exporter ▾ → 💬 Annoter & Ouvrir dans Acrobat`**, depuis Acrobat (commande n° 2) ou via l’option *PDF annoté* du Hotfolder.
- Chaque erreur ou alerte est convertie en annotation native positionnée aux coordonnées exactes de l’élément concerné dans le panneau **Commentaires** d’Adobe Acrobat Pro.

### Rapport HTML imprimable (`_preflight_report.html`)
- Généré via **`Exporter ▾ → 📄 Rapport HTML imprimable`** ou via l’option *Rapport HTML* du Hotfolder.
- Présente la fiche complète du document (statut global, résumé des boîtes, encrage, polices, tons directs et liste détaillée des anomalies), prête pour impression ou export PDF depuis le navigateur (`Cmd+P`).

### Emplacement par défaut des fichiers générés
Toutes les sorties générées par le Studio, Acrobat ou le Hotfolder principal sont centralisées dans **`PrintGuard - Sortie`** (`~/Library/Application Support/PrintGuardPro/hotfolder/Sortie/`, ou dans les sous-dossiers `Conformes/`, `Alertes/` et `Erreurs/` lorsque l’option de tri par statut est activée) :
- `<nom>_fixed.pdf` : PDF corrigé par une Liste d’Actions.
- `<nom>_edited.pdf` : PDF dont les boîtes (`TrimBox` / `BleedBox`) ou des éléments individuels (colorimétrie, surimpression, épaisseur de filet, suppression) ont été modifiés dans l’inspecteur.
- `<nom>_preflight_annotated.pdf` : PDF avec annotations de contrôle en amont.
- `<nom>_preflight_report.html` : rapport HTML imprimable.

---

## 8. Gestion du code PIN, sécurité et mises à jour

### Modifier votre code PIN
Double-cliquez sur **`set_pin.command`** à tout moment. Le script enregistre le nouveau PIN haché, révoque l’activation courante et redémarre le service local pour prise en compte immédiate.

### Verrouiller manuellement le poste
Dans PrintGuard Studio, cliquez sur **`Exporter ▾ → 🔒 Verrouiller ce Mac`** et confirmez. L’accès au Studio, aux appels Acrobat et au traitement Hotfolder est immédiatement bloqué jusqu’à la prochaine saisie du code PIN.

### Vérifier et installer les mises à jour
- **Dépôt officiel :** `https://github.com/varendrack/pdfguardpro`
- Au démarrage, PrintGuard Studio vérifie automatiquement si une release plus récente est publiée sur GitHub (avec mise en cache d’une heure).
- Vous pouvez aussi déclencher une vérification manuelle via **`Exporter ▾ → 🔄 Vérifier les mises à jour`** ou en cliquant sur le badge **`⬆️ Mise à jour`** dans la barre supérieure.
- Dans la fenêtre de mise à jour, cliquez sur **`⬇️ Télécharger et ouvrir le .dmg`** pour télécharger l’installeur dans `~/Library/Application Support/PrintGuardPro/updates/` et l’ouvrir.
- **Rappel après mise à jour depuis un `.dmg` :** les paquets `.dmg` étant distribués sans fichier `pin_config.json`, `install.command` révoque l’activation précédente. Après avoir exécuté **`install.command`**, pensez à relancer **`set_pin.command`** pour initialiser votre code PIN administrateur.

---

## 9. Désinstallation

Pour supprimer proprement PrintGuard Pro de votre Mac :

1. Montez l’image disque `.dmg` et double-cliquez sur **`uninstall.command`**.
2. Le script supprime :
   - le service d’arrière-plan `com.printguardpro.engine` ;
   - le script bridge `PrintGuardPro.js` dans Acrobat ;
   - les raccourcis Bureau `PrintGuard - Dépôt` et `PrintGuard - Sortie` ;
   - le dossier isolé `~/Library/Application Support/PrintGuardPro/`.
3. Redémarrez Adobe Acrobat Pro (`Cmd+Q`) pour rafraîchir les menus. Acrobat Pro 26.1 retrouve exactement son état d’origine.

---

## 10. Dépannage et emplacements techniques

### Problèmes fréquents

| Symptôme | Cause probable et solution |
| :--- | :--- |
| **Le menu *PrintGuard Pro* n’apparaît pas dans Acrobat** | Quittez complètement Acrobat (`Cmd+Q`) puis relancez-le. Cherchez sous **Modules externes (Extensions) → PrintGuard Pro** *(nouvelle interface)* ou **Édition → PrintGuard Pro** *(interface classique)*. Vérifiez que `PrintGuardPro.js` est bien présent dans `~/Library/Application Support/Adobe/Acrobat/DC/JavaScripts/`. |
| **Erreur `NotAllowedError` dans Acrobat** | Dans Acrobat, ouvrez **Préférences → Sécurité (renforcée)** et autorisez `http://127.0.0.1` (ou ajoutez le dossier du document aux emplacements approuvés). |
| **« Le moteur local PrintGuard Pro (127.0.0.1:47821) ne répond pas »** | Double-cliquez sur **`start_studio.command`** (ou relancez **`install.command`**). En cas d’échec persistant, consultez le journal `~/Library/Application Support/PrintGuardPro/engine.err.log`. |
| **macOS bloque l’accès direct à un dossier protégé** | Importez le PDF par glisser-déposer dans **PrintGuard Studio** ou déposez-le dans **`PrintGuard - Dépôt`** sur le Bureau. |
| **Les dossiers `PrintGuard - Dépôt` / `Sortie` ont disparu du Bureau** | Dans PrintGuard Studio, onglet **Hotfolder**, cliquez sur le bouton **`🖥️ Icônes`** (ou relancez `install.command`). |
| **Code PIN oublié** | Lancez **`set_pin.command`** pour définir un nouveau code PIN et réactiver le Mac. |
| **Message « Trop de tentatives. Réessayez dans X s. »** | La protection anti-bruteforce s’est déclenchée après 5 codes erronés. Attendez la fin du délai affiché avant de réessayer. |

### Emplacements techniques sur macOS

| Élément | Chemin |
| :--- | :--- |
| **Application & moteur déployés** | `~/Library/Application Support/PrintGuardPro/app/` |
| **Environnement Python isolé** | `~/Library/Application Support/PrintGuardPro/venv/` |
| **Configuration du code PIN (haché)** | `~/Library/Application Support/PrintGuardPro/app/engine/pin_config.json` |
| **Jeton d’activation matériel** | `~/Library/Application Support/PrintGuardPro/activation.json` |
| **Dossiers Hotfolder (Dépôt / Sortie / Archives)** | `~/Library/Application Support/PrintGuardPro/hotfolder/` |
| **Raccourcis Bureau** | `~/Desktop/PrintGuard - Dépôt` et `~/Desktop/PrintGuard - Sortie` |
| **Profils & Listes d’Actions personnalisés** | `~/Library/Application Support/PrintGuardPro/profiles/` et `action_lists/` |
| **Journaux du service** | `~/Library/Application Support/PrintGuardPro/engine.log` et `engine.err.log` |
| **Service LaunchAgent** | `~/Library/LaunchAgents/com.printguardpro.engine.plist` |
| **Script bridge Adobe Acrobat** | `~/Library/Application Support/Adobe/Acrobat/DC/JavaScripts/PrintGuardPro.js` |
