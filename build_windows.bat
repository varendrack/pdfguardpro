@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_windows.ps1"
if errorlevel 1 (
  echo.
  echo [ERREUR] La compilation Windows a echoue.
  pause
  exit /b 1
)
echo.
echo Termine avec succes.
pause
