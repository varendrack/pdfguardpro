"""
Windows 64-bit Standalone Application Entrypoint for PrintGuard Pro.
Embeds the Flask/Prepress engine on localhost and displays PrintGuard Studio
inside a native Edge WebView2 window (`pywebview`), with automatic fallback
to Edge/Chrome `--app=` window mode if WebView2 is unavailable.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Iterable, Optional, Sequence

os.environ["PRINTGUARD_STANDALONE"] = "1"

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import DEFAULT_PORT  # noqa: E402
from engine.platform_utils import get_data_dir, is_windows  # noqa: E402


def _setup_windowed_stdio_logs() -> Optional[Path]:
    """Redirect stdout/stderr when frozen with `--windowed` (`None` streams on Windows)."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    log_dir = get_data_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "standalone_engine.log"
    fh = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = fh  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = fh  # type: ignore[assignment]
    return log_path


def _set_windows_app_user_model_id(app_id: str = "PrintGuardPro.Standalone") -> None:
    if not is_windows():
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)  # type: ignore[attr-defined]
    except Exception:
        pass


def _can_bind_local_port(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def find_available_port(preferred: int = DEFAULT_PORT, fallback_end: int = DEFAULT_PORT + 20) -> int:
    """Find a free local TCP port, starting with `preferred`."""
    if _can_bind_local_port(preferred):
        return preferred
    for port in range(preferred + 1, fallback_end + 1):
        if _can_bind_local_port(port):
            return port
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def extract_cli_pdf_arg(argv: Sequence[str]) -> Optional[Path]:
    """Return the first existing PDF path passed via CLI or Explorer drag-and-drop."""
    for raw in argv:
        if not raw or raw.startswith("-"):
            continue
        p = Path(raw).expanduser()
        if p.exists() and p.is_file() and p.suffix.lower() == ".pdf":
            return p.resolve()
    return None


def find_browser_app_exe(candidates: Optional[Iterable[Path]] = None) -> Optional[Path]:
    """Locate Microsoft Edge or Google Chrome for `--app=` fallback mode on Windows."""
    if candidates is not None:
        for c in candidates:
            if Path(c).exists():
                return Path(c)
        return None

    roots = [
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    rel_paths = (
        ("Microsoft", "Edge", "Application", "msedge.exe"),
        ("Google", "Chrome", "Application", "chrome.exe"),
    )
    for base in roots:
        if not base:
            continue
        for rel in rel_paths:
            candidate = Path(base).joinpath(*rel)
            if candidate.exists():
                return candidate
    return None


def wait_for_health(port: int, timeout_sec: float = 20.0) -> bool:
    """Poll `/api/health` until the embedded Flask server responds."""
    url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


def _launch_webview2(url: str, initial_pdf: Optional[Path]) -> bool:
    """Open PrintGuard Studio inside an Edge WebView2 window via pywebview."""
    try:
        import webview  # type: ignore
    except Exception:
        return False

    class WindowsJsApi:
        def __init__(self) -> None:
            self.window = None

        def browse_pdf(self) -> Optional[str]:
            if self.window is None:
                return None
            result = self.window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=("Fichiers PDF (*.pdf)",),
            )
            if isinstance(result, (list, tuple)) and result:
                return str(result[0])
            if isinstance(result, str) and result:
                return result
            return None

    api = WindowsJsApi()
    win = webview.create_window(
        "PrintGuard Pro",
        url,
        width=1360,
        height=880,
        min_size=(1024, 680),
        background_color="#0d1017",
        js_api=api,
    )
    api.window = win

    if initial_pdf is not None:
        pdf_json = json.dumps(str(initial_pdf))

        def _on_loaded() -> None:
            try:
                win.evaluate_js(
                    f"if (window.printguardHandleExternalPdf) {{ window.printguardHandleExternalPdf({pdf_json}); }}"
                )
            except Exception:
                pass

        win.events.loaded += _on_loaded

    try:
        webview.start(gui="edgechromium", debug=False)
        return True
    except Exception:
        return False


def _launch_browser_app_fallback(url: str, initial_pdf: Optional[Path]) -> None:
    """Fallback when WebView2 is absent: open Edge/Chrome in dedicated app window."""
    if initial_pdf is not None:
        try:
            import server

            with server.STATE_LOCK:
                server.STATE["active_pdf"] = str(initial_pdf)
                server.STATE["last_analysis"] = None
                server.STATE["acrobat_page"] = 1
                server.STATE["acrobat_sync_ts"] = time.time()
        except Exception:
            pass

    exe = find_browser_app_exe()
    if exe is not None:
        profile_dir = get_data_dir() / "browser_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            [
                str(exe),
                f"--app={url}",
                "--window-size=1360,880",
                f"--user-data-dir={profile_dir}",
            ]
        )
        proc.wait()
        return

    webbrowser.open(url)
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    _setup_windowed_stdio_logs()
    _set_windows_app_user_model_id()

    if "--engine-only" in args:
        import server

        server.run_server()
        return 0

    import server
    from werkzeug.serving import make_server

    raw_port = os.environ.get("PRINTGUARD_PORT", "").strip()
    port = int(raw_port) if raw_port.isdigit() else find_available_port()
    os.environ["PRINTGUARD_PORT"] = str(port)

    initial_pdf = extract_cli_pdf_arg(args)
    httpd = make_server("127.0.0.1", port, server.app, threaded=True)
    server.HOTFOLDER.start()
    srv_thread = threading.Thread(target=httpd.serve_forever, name="PrintGuardHttpd", daemon=True)
    srv_thread.start()

    try:
        wait_for_health(port, timeout_sec=20.0)
        url = f"http://127.0.0.1:{port}/"
        if not _launch_webview2(url, initial_pdf):
            _launch_browser_app_fallback(url, initial_pdf)
    finally:
        try:
            server.HOTFOLDER.stop()
        except Exception:
            pass
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception:
            pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
