$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

# 1. Lire __version__ et GITHUB_REPO dans engine/__init__.py
$InitContent = Get-Content -Raw -Path (Join-Path $ProjectDir "engine\__init__.py")
$VersionMatch = [regex]::Match($InitContent, '__version__\s*=\s*"([^"]+)"')
if (-not $VersionMatch.Success) {
    throw "Impossible de lire __version__ dans engine/__init__.py"
}
$Version = $VersionMatch.Groups[1].Value

$RepoMatch = [regex]::Match($InitContent, 'GITHUB_REPO\s*=\s*"([^"]+)"')
$GithubRepo = if ($RepoMatch.Success) { $RepoMatch.Groups[1].Value } else { "varendrack/pdfguardpro" }

Write-Host "============================================================"
Write-Host "  Build Windows 64 bits PrintGuard Pro v$Version"
Write-Host "============================================================"
Write-Host ""

# 2. Trouver Python 3 64 bits
$PythonExe = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    try {
        $ArchOut = & py -3 -c "import platform; print(platform.architecture()[0])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ArchOut.Trim() -eq "64bit") {
            $PythonExe = (& py -3 -c "import sys; print(sys.executable)").Trim()
        }
    } catch {}
}
if (-not $PythonExe -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $ArchOut = & python -c "import platform; print(platform.architecture()[0])" 2>$null
    if ($LASTEXITCODE -eq 0 -and $ArchOut.Trim() -eq "64bit") {
        $PythonExe = (& python -c "import sys; print(sys.executable)").Trim()
    }
}
if (-not $PythonExe) {
    throw "Python 3 64 bits est requis sur Windows."
}

$BuildVenv = Join-Path $ProjectDir ".build_venv_win64"
$VenvPy = Join-Path $BuildVenv "Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Write-Host "Création de l'environnement de build Windows 64 bits ($BuildVenv)..."
    & $PythonExe -m venv $BuildVenv
}

Write-Host "Installation / vérification des dépendances Windows..."
& $VenvPy -m pip install --upgrade pip | Out-Null
& $VenvPy -m pip install -r (Join-Path $ProjectDir "requirements-windows.txt")

$DistDir = Join-Path $ProjectDir "dist"
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

# 3. Générer AppIcon.ico
$IconPath = Join-Path $DistDir "AppIcon.ico"
Write-Host "Génération de l'icône Windows AppIcon.ico..."
& $VenvPy (Join-Path $ProjectDir "standalone\generate_app_icon.py") --out $IconPath

# 4. Compiler avec PyInstaller (--onedir --windowed)
$WorkRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("pg_win_build_" + [System.Guid]::NewGuid().ToString("N").Substring(0, 8))
$PyiWork = Join-Path $WorkRoot "work"
$PyiSpec = Join-Path $WorkRoot "spec"
New-Item -ItemType Directory -Force -Path $PyiWork, $PyiSpec | Out-Null

$AppOutDir = Join-Path $DistDir "PrintGuard Pro"
if (Test-Path $AppOutDir) {
    Remove-Item -Recurse -Force $AppOutDir
}

$PyiArgs = @(
    "-m", "PyInstaller",
    "--onedir",
    "--noconfirm",
    "--clean",
    "--windowed",
    "--name", "PrintGuard Pro",
    "--icon", $IconPath,
    "--distpath", $DistDir,
    "--workpath", $PyiWork,
    "--specpath", $PyiSpec,
    "--paths", $ProjectDir,
    "--add-data", "$ProjectDir\ui;ui",
    "--collect-submodules", "engine",
    "--collect-all", "webview",
    "--hidden-import", "fitz",
    "--hidden-import", "pymupdf",
    "--hidden-import", "PIL.ImageCms",
    "--hidden-import", "flask",
    "--hidden-import", "werkzeug",
    "--hidden-import", "jinja2",
    "--hidden-import", "numpy",
    "--hidden-import", "reportlab",
    "--hidden-import", "certifi",
    "--exclude-module", "tkinter",
    "--exclude-module", "matplotlib",
    "--exclude-module", "pytest",
    "--exclude-module", "unittest"
)

$IccDir = Join-Path $ProjectDir "engine\icc_profiles"
if (Test-Path $IccDir) {
    $PyiArgs += @("--add-data", "$IccDir;engine\icc_profiles")
}

$PyiArgs += (Join-Path $ProjectDir "standalone\windows_app.py")

Write-Host "Packaging PyInstaller Windows 64 bits..."
& $VenvPy @PyiArgs
if ($LASTEXITCODE -ne 0) {
    throw "Échec de PyInstaller (code $LASTEXITCODE)."
}

$ExePath = Join-Path $AppOutDir "PrintGuard Pro.exe"
if (-not (Test-Path $ExePath)) {
    throw "Exécutable introuvable : $ExePath"
}

# 5. Contrôle de sécurité strict : aucun pin_config.json dans dist\PrintGuard Pro
$PinLeaks = Get-ChildItem -Path $AppOutDir -Recurse -Filter "pin_config.json" -ErrorAction SilentlyContinue
if ($PinLeaks) {
    throw "ERREUR CRITIQUE : pin_config.json détecté dans $AppOutDir !"
}

# 6. Smoke test du binaire gelé (--engine-only)
Write-Host "Test de fumée du binaire Windows gelé sur 127.0.0.1:47899..."
$env:PRINTGUARD_PORT = "47899"
$env:PRINTGUARD_STANDALONE = "1"
$Proc = Start-Process -FilePath $ExePath -ArgumentList "--engine-only" -PassThru -WindowStyle Hidden
try {
    $HealthOk = $false
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 300
        try {
            $Resp = Invoke-RestMethod -Uri "http://127.0.0.1:47899/api/health" -TimeoutSec 2
            if ($Resp.ok -eq $true -and $Resp.standalone -eq $true -and $Resp.platform -eq "windows") {
                $HealthOk = $true
                break
            }
        } catch {}
    }
    if (-not $HealthOk) {
        throw "Le test de fumée /api/health sur Windows a échoué."
    }
    Write-Host "Smoke-test OK : version=$($Resp.version), platform=$($Resp.platform), standalone=$($Resp.standalone)"
} finally {
    if ($Proc -and -not $Proc.HasExited) {
        Stop-Process -Id $Proc.Id -Force -ErrorAction SilentlyContinue
    }
    Remove-Item Env:\PRINTGUARD_PORT -ErrorAction SilentlyContinue
    Remove-Item Env:\PRINTGUARD_STANDALONE -ErrorAction SilentlyContinue
}

# 7. Créer l'archive ZIP Portable
$ZipStage = Join-Path $WorkRoot "zip_stage"
New-Item -ItemType Directory -Force -Path $ZipStage | Out-Null
Copy-Item -Recurse -Force $AppOutDir (Join-Path $ZipStage "PrintGuard Pro")
$ReadmeWin = @"
PrintGuard Pro v$Version — Edition Standalone Windows 64 bits
=============================================================

1. Démarrage portable
   Extrayez ce dossier puis double-cliquez sur :
   PrintGuard Pro\PrintGuard Pro.exe

2. Premier lancement
   - Créez votre code PIN secret directement dans la fenêtre PrintGuard Pro
     pour activer ce PC.
   - Si Adobe Acrobat Pro n'est pas installé sur le PC, l'ouverture externe
     utilise automatiquement le lecteur PDF par défaut de Windows.
   - Les dossiers Hotfolder peuvent être créés sur votre Bureau Windows
     depuis l'onglet Hotfolder.
"@
Set-Content -Path (Join-Path $ZipStage "LISEZ-MOI.txt") -Value $ReadmeWin -Encoding UTF8

$OutZip = Join-Path $DistDir "PrintGuardPro-$Version-Win64-Portable.zip"
if (Test-Path $OutZip) {
    Remove-Item -Force $OutZip
}
Compress-Archive -Path (Join-Path $ZipStage "*") -DestinationPath $OutZip -CompressionLevel Optimal

# 8. Compiler l'installateur Inno Setup (si ISCC.exe est disponible)
$IsccCandidates = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
)
$IsccExe = $IsccCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $IsccExe) {
    $CmdIscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($CmdIscc) { $IsccExe = $CmdIscc.Source }
}

$OutSetup = Join-Path $DistDir "PrintGuardPro-$Version-Win64-Setup.exe"
if ($IsccExe) {
    Write-Host "Compilation de l'installateur Inno Setup ($IsccExe)..."
    & $IsccExe "/DMyAppVersion=$Version" (Join-Path $ProjectDir "standalone\windows\PrintGuardPro.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "Échec Inno Setup (code $LASTEXITCODE)."
    }
} else {
    Write-Host "Inno Setup 6 (ISCC.exe) non trouvé : seul le ZIP portable a été généré."
}

Remove-Item -Recurse -Force $WorkRoot -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "ZIP Portable : $OutZip ($([math]::Round((Get-Item $OutZip).Length / 1MB, 1)) Mo)"
Write-Host "SHA-256 ZIP  : $((Get-FileHash $OutZip -Algorithm SHA256).Hash.ToLower())"
if (Test-Path $OutSetup) {
    Write-Host "Setup.exe    : $OutSetup ($([math]::Round((Get-Item $OutSetup).Length / 1MB, 1)) Mo)"
    Write-Host "SHA-256 EXE  : $((Get-FileHash $OutSetup -Algorithm SHA256).Hash.ToLower())"
}
Write-Host "Release URL  : https://github.com/$GithubRepo/releases/new"
