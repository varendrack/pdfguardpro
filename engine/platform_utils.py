"""
Cross-platform OS helpers for PrintGuard Pro (macOS & Windows 64-bit).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Union


def is_windows() -> bool:
    """Return True when running on Windows."""
    return sys.platform == "win32"


def is_macos() -> bool:
    """Return True when running on macOS."""
    return sys.platform == "darwin"


def get_data_dir() -> Path:
    """Return the per-user PrintGuard Pro application data directory."""
    if is_windows():
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / "PrintGuardPro"
    if is_macos():
        return Path.home() / "Library" / "Application Support" / "PrintGuardPro"
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else (Path.home() / ".local" / "share")
    return base / "PrintGuardPro"


def get_desktop_dir() -> Path:
    """Return the user's Desktop directory, handling Windows OneDrive Desktop redirection."""
    if is_windows():
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                raw_desktop, _ = winreg.QueryValueEx(key, "Desktop")
                expanded = os.path.expandvars(str(raw_desktop))
                if expanded:
                    return Path(expanded)
        except Exception:
            pass
    return Path.home() / "Desktop"


def subprocess_no_window_kwargs() -> Dict[str, Any]:
    """Hide transient PowerShell/cmd console windows when launched from GUI apps on Windows."""
    if is_windows():
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def find_acrobat_app() -> Optional[Path]:
    """Return the Adobe Acrobat Pro executable/bundle path if installed."""
    if is_windows():
        env_dirs = [
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        ]
        for base in env_dirs:
            if not base:
                continue
            for rel in (
                ("Adobe", "Acrobat DC", "Acrobat", "Acrobat.exe"),
                ("Adobe", "Acrobat", "Acrobat", "Acrobat.exe"),
            ):
                candidate = Path(base).joinpath(*rel)
                if candidate.exists():
                    return candidate
        try:
            import winreg  # type: ignore

            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(
                        root,
                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Acrobat.exe",
                    ) as key:
                        val, _ = winreg.QueryValueEx(key, "")
                        if val and Path(str(val)).exists():
                            return Path(str(val))
                except OSError:
                    continue
        except Exception:
            pass
        return None

    if is_macos():
        for candidate in (
            Path("/Applications/Adobe Acrobat DC/Adobe Acrobat.app"),
            Path("/Applications/Adobe Acrobat.app"),
        ):
            if candidate.exists():
                return candidate
    return None


def get_external_viewer_name(acrobat_installed: bool) -> str:
    """Return the human-readable name of the external PDF viewer."""
    if acrobat_installed:
        return "Adobe Acrobat"
    if is_macos():
        return "Aperçu"
    if is_windows():
        return "Lecteur PDF Windows"
    return "Lecteur système"


def get_file_manager_name() -> str:
    """Return the human-readable file manager name for UI labels."""
    if is_windows():
        return "Explorateur Windows"
    if is_macos():
        return "Finder"
    return "Gestionnaire de fichiers"


def open_path_in_os(
    target: Union[Path, str],
    popen_fn: Callable[..., Any] = subprocess.Popen,
) -> bool:
    """Open a file, folder, or URL with the OS default handler."""
    target_str = str(target)
    try:
        if is_windows():
            if popen_fn is subprocess.Popen and hasattr(os, "startfile"):
                os.startfile(target_str)  # type: ignore[attr-defined]
            else:
                popen_fn(["cmd", "/c", "start", "", target_str], **subprocess_no_window_kwargs())
            return True
        if is_macos():
            popen_fn(["open", target_str])
            return True
        popen_fn(["xdg-open", target_str])
        return True
    except Exception:
        return False


def reveal_in_file_manager(
    target: Path,
    popen_fn: Callable[..., Any] = subprocess.Popen,
) -> bool:
    """Reveal a file in Finder (macOS) or Windows Explorer."""
    try:
        if is_windows():
            norm = os.path.normpath(str(target))
            popen_fn(["explorer", f"/select,{norm}"])
            return True
        if is_macos():
            popen_fn(["open", "-R", str(target)])
            return True
        popen_fn(["xdg-open", str(target.parent)])
        return True
    except Exception:
        return False


def browse_pdf_dialog(timeout: int = 60) -> Optional[Path]:
    """Open a native OS file picker filtered on PDF files."""
    if is_macos():
        res = subprocess.run(
            [
                "osascript",
                "-e",
                'POSIX path of (choose file of type {"com.adobe.pdf", "pdf"} with prompt "Sélectionnez un fichier PDF à contrôler")',
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        return Path(res.stdout.strip())

    if is_windows():
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = New-Object System.Windows.Forms.OpenFileDialog; "
            "$dlg.Title = 'Sélectionnez un fichier PDF à contrôler'; "
            "$dlg.Filter = 'Fichiers PDF (*.pdf)|*.pdf'; "
            "$dlg.Multiselect = $false; "
            "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $dlg.FileName }"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=timeout,
            **subprocess_no_window_kwargs(),
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        return Path(res.stdout.strip())

    return None


def resolve_pdf_path(raw_path: str) -> Path:
    """
    Convert an Acrobat DIPath or OS path into a valid local filesystem Path
    on macOS (`/Macintosh HD/Users/...`) and Windows (`/C/Users/...`, `C:\\...`).
    """
    p = str(raw_path or "").strip()
    if not p:
        return Path("")

    # Windows Acrobat DIPath form: /C/Users/... -> C:/Users/...
    m_win_di = re.match(r"^/([A-Za-z])/(.*)$", p)
    if m_win_di:
        drive, rest = m_win_di.group(1).upper(), m_win_di.group(2)
        win_candidate = Path(f"{drive}:/{rest}")
        if is_windows() or win_candidate.exists():
            return win_candidate

    candidate = Path(p)
    if candidate.exists():
        return candidate

    if not is_windows() and p.startswith("/"):
        parts = p.split("/", 2)
        if len(parts) == 3:
            stripped = Path("/" + parts[2])
            if stripped.exists():
                return stripped
        vol_candidate = Path("/Volumes" + p)
        if vol_candidate.exists():
            return vol_candidate

    return candidate
