"""
PrintGuard Pro Hotfolder Watcher & Automatic Prepress Processor.
Watches `Depot/` for incoming PDFs, applies the configured Action List + Preflight
profile, writes corrected PDFs (and optional reports) into `Sortie/`, archives
originals into `Archives/`, and quarantines failed files into `Sortie/Erreurs/`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, IO, List, Optional, Set, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover
    msvcrt = None  # type: ignore[assignment]

from .action_lists import load_action_lists, run_action_list
from .hotfolder_icons import DESKTOP_INPUT_NAME, DESKTOP_OUTPUT_NAME
from .pdf_analyzer import analyze_pdf
from .platform_utils import get_desktop_dir, subprocess_no_window_kwargs
from .preflight_profiles import load_profiles
from .report_generator import create_annotated_pdf, create_html_report

DEFAULT_HOTFOLDER_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "action_list_id": "prepare_offset_print",
    "profile_id": "offset_cmyk_300",
    "route_by_status": False,
    "generate_html_report": False,
    "generate_annotated_pdf": False,
    "open_in_acrobat": False,
    "notify_macos": True,
    "poll_interval_sec": 1.5,
    "archive_originals": True,
    "folders": [],
}

MAX_HISTORY_ITEMS = 50


def build_output_pdf_path(output_dir: Path, source_name: str, suffix: str = "_fixed") -> Path:
    """
    Build a unique output PDF path in `output_dir`, stripping redundant `_fixed` /
    `_edited` suffixes and deduplicating collisions (`_2`, `_3`, ...).
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(source_name).stem or "document"
    while stem.endswith("_fixed") or stem.endswith("_edited"):
        if stem.endswith("_fixed") and len(stem) > len("_fixed"):
            stem = stem[: -len("_fixed")]
        elif stem.endswith("_edited") and len(stem) > len("_edited"):
            stem = stem[: -len("_edited")]
        else:
            break

    candidate = out_dir / f"{stem}{suffix}.pdf"
    idx = 2
    while candidate.exists():
        candidate = out_dir / f"{stem}{suffix}_{idx}.pdf"
        idx += 1
    return candidate


def _unique_dest_path(dest_dir: Path, filename: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    p = Path(filename)
    candidate = dest_dir / p.name
    idx = 2
    while candidate.exists():
        candidate = dest_dir / f"{p.stem}_{idx}{p.suffix}"
        idx += 1
    return candidate


def send_macos_notification(title: str, subtitle: str, message: str) -> None:
    """Display a non-blocking OS notification alert (macOS Notification Center / Windows Balloon)."""
    if sys.platform == "darwin":
        try:
            jxa = (
                "function run(argv) {"
                "  var app = Application.currentApplication();"
                "  app.includeStandardAdditions = true;"
                "  app.displayNotification(argv[2], { withTitle: argv[0], subtitle: argv[1] });"
                "}"
            )
            subprocess.Popen(
                ["osascript", "-l", "JavaScript", "-e", jxa, "--", title, subtitle, message],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
        return

    if sys.platform == "win32":
        try:
            safe_title = f"{title} — {subtitle}" if subtitle else title
            ps = (
                "$t = $env:PG_NOTIF_TITLE; $m = $env:PG_NOTIF_MSG; "
                "Add-Type -AssemblyName System.Windows.Forms; "
                "Add-Type -AssemblyName System.Drawing; "
                "$n = New-Object System.Windows.Forms.NotifyIcon; "
                "$n.Icon = [System.Drawing.SystemIcons]::Information; "
                "$n.Visible = $true; "
                "$n.ShowBalloonTip(4000, $t, $m, [System.Windows.Forms.ToolTipIcon]::Info); "
                "Start-Sleep -Seconds 5; "
                "$n.Dispose()"
            )
            import os as _os

            env = dict(_os.environ)
            env["PG_NOTIF_TITLE"] = str(safe_title)
            env["PG_NOTIF_MSG"] = str(message)
            subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **subprocess_no_window_kwargs(),
            )
        except Exception:
            pass


send_os_notification = send_macos_notification


class HotfolderManager:
    """Thread-safe background watcher and processor for PrintGuard Pro Hotfolders."""

    def __init__(
        self,
        root_dir: Path,
        profiles_dir: Path,
        actions_dir: Path,
        desktop_dir: Optional[Path] = None,
        auth_check_fn: Optional[Callable[[], bool]] = None,
        open_in_acrobat_fn: Optional[Callable[[Path], bool]] = None,
        notify_fn: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.profiles_dir = Path(profiles_dir)
        self.actions_dir = Path(actions_dir)
        self.desktop_dir = Path(desktop_dir) if desktop_dir is not None else get_desktop_dir()
        self.auth_check_fn = auth_check_fn
        self.open_in_acrobat_fn = open_in_acrobat_fn
        self.notify_fn = notify_fn or send_macos_notification

        self.input_dir = self.root_dir / "Depot"
        self.output_dir = self.root_dir / "Sortie"
        self.archive_dir = self.root_dir / "Archives"
        self.errors_dir = self.output_dir / "Erreurs"
        self.config_path = self.root_dir / "config.json"
        self.history_path = self.root_dir / "history.json"

        self.input_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._pending: Dict[Path, Tuple[int, int, float]] = {}
        self._in_progress: Set[Path] = set()
        self._current_job: Optional[Dict[str, Any]] = None
        self._last_event_ts: float = 0.0
        self._lock_fh: Optional[IO[str]] = None
        self._external_watcher: bool = False
        self.watcher_lock_path = self.root_dir / ".watcher.lock"

        self._config: Dict[str, Any] = self._load_config()
        self._history: List[Dict[str, Any]] = self._load_history()

    @property
    def last_event_ts(self) -> float:
        with self._lock:
            return self._last_event_ts

    @property
    def current_job(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return dict(self._current_job) if self._current_job else None

    def is_running(self) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive() and not self._stop_event.is_set():
                return True
            if self._external_watcher:
                return self._is_external_lock_held()
            return False

    def _acquire_watcher_lock(self) -> bool:
        """Acquire a non-blocking exclusive lock so only one process watches Depot/."""
        if fcntl is None and msvcrt is None:
            return True
        if self._lock_fh is not None:
            return True
        self.root_dir.mkdir(parents=True, exist_ok=True)
        fh = open(self.watcher_lock_path, "a+", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif msvcrt is not None:
                fh.seek(0, 2)
                if fh.tell() == 0:
                    fh.write("1")
                    fh.flush()
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            self._lock_fh = fh
            self._external_watcher = False
            return True
        except OSError:
            fh.close()
            return False

    def _release_watcher_lock(self) -> None:
        if self._lock_fh is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                self._lock_fh.seek(0)
                msvcrt.locking(self._lock_fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            self._lock_fh.close()
        except OSError:
            pass
        self._lock_fh = None

    def _is_external_lock_held(self) -> bool:
        """Check whether another PrintGuard Pro process currently holds `.watcher.lock`."""
        if (fcntl is None and msvcrt is None) or not self.watcher_lock_path.exists():
            return False
        try:
            fh = open(self.watcher_lock_path, "a+", encoding="utf-8")
        except OSError:
            return False
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                fh.seek(0, 2)
                if fh.tell() == 0:
                    fh.write("1")
                    fh.flush()
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            fh.close()
            return False
        except OSError:
            fh.close()
            return True

    def _load_config(self) -> Dict[str, Any]:
        cfg = dict(DEFAULT_HOTFOLDER_CONFIG)
        cfg["folders"] = []
        if self.config_path.exists():
            try:
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
                    if not isinstance(cfg.get("folders"), list):
                        cfg["folders"] = []
            except Exception:
                pass
        return cfg

    def _save_config(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(self._config, indent=2, ensure_ascii=False), encoding="utf-8")

    def _load_history(self) -> List[Dict[str, Any]]:
        if self.history_path.exists():
            try:
                loaded = json.loads(self.history_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    return loaded[:MAX_HISTORY_ITEMS]
            except Exception:
                pass
        return []

    def _save_history(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.history_path.write_text(
            json.dumps(self._history[:MAX_HISTORY_ITEMS], indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def get_config(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._config)

    def update_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        bool_keys = (
            "enabled",
            "route_by_status",
            "generate_html_report",
            "generate_annotated_pdf",
            "open_in_acrobat",
            "notify_macos",
            "archive_originals",
        )
        str_keys = ("action_list_id", "profile_id")
        with self._lock:
            for k in bool_keys:
                if k in patch:
                    self._config[k] = bool(patch[k])
            for k in str_keys:
                if k in patch and isinstance(patch[k], str) and patch[k].strip():
                    self._config[k] = patch[k].strip()
            if "poll_interval_sec" in patch:
                try:
                    self._config["poll_interval_sec"] = max(0.5, min(10.0, float(patch["poll_interval_sec"])))
                except (TypeError, ValueError):
                    pass
            self._save_config()
            self._last_event_ts = time.time()
            return dict(self._config)

    def _build_default_folder_dict(self) -> Dict[str, Any]:
        return {
            "id": "default",
            "name": "Bureau (Principal)",
            "is_default": True,
            "enabled": bool(self._config.get("enabled", True)),
            "input_dir": str(self.input_dir),
            "output_dir": str(self.output_dir),
            "archive_dir": str(self.archive_dir),
            "action_list_id": str(self._config.get("action_list_id", "prepare_offset_print")),
            "profile_id": str(self._config.get("profile_id", "offset_cmyk_300")),
            "route_by_status": bool(self._config.get("route_by_status", False)),
            "generate_html_report": bool(self._config.get("generate_html_report", False)),
            "generate_annotated_pdf": bool(self._config.get("generate_annotated_pdf", False)),
            "open_in_acrobat": bool(self._config.get("open_in_acrobat", False)),
            "notify_macos": bool(self._config.get("notify_macos", True)),
            "archive_originals": bool(self._config.get("archive_originals", True)),
        }

    def list_folders(self) -> List[Dict[str, Any]]:
        with self._lock:
            folders = [self._build_default_folder_dict()]
            for item in self._config.get("folders", []):
                if isinstance(item, dict) and item.get("id"):
                    folders.append(dict(item))
            return folders

    def get_folder(self, folder_id: str) -> Optional[Dict[str, Any]]:
        for f in self.list_folders():
            if f.get("id") == folder_id:
                return f
        return None

    def add_folder(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        name = str(spec.get("name") or "").strip()
        if not name:
            raise ValueError("Le nom du hotfolder est requis.")
        slug_base = "".join(c.lower() if c.isalnum() else "_" for c in name).strip("_") or "hotfolder"
        with self._lock:
            existing_ids = {"default"} | {str(f.get("id")) for f in self._config.get("folders", [])}
            fid = slug_base
            idx = 2
            while fid in existing_ids:
                fid = f"{slug_base}_{idx}"
                idx += 1

            base_dir = self.root_dir / "custom" / fid
            in_dir = Path(spec["input_dir"]) if spec.get("input_dir") else (base_dir / "Depot")
            out_dir = Path(spec["output_dir"]) if spec.get("output_dir") else (base_dir / "Sortie")
            arch_dir = Path(spec["archive_dir"]) if spec.get("archive_dir") else (base_dir / "Archives")
            in_dir.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            arch_dir.mkdir(parents=True, exist_ok=True)

            entry: Dict[str, Any] = {
                "id": fid,
                "name": name,
                "is_default": False,
                "enabled": bool(spec.get("enabled", True)),
                "input_dir": str(in_dir),
                "output_dir": str(out_dir),
                "archive_dir": str(arch_dir),
                "action_list_id": str(spec.get("action_list_id") or self._config.get("action_list_id", "prepare_offset_print")),
                "profile_id": str(spec.get("profile_id") or self._config.get("profile_id", "offset_cmyk_300")),
                "route_by_status": bool(spec.get("route_by_status", True)),
                "generate_html_report": bool(spec.get("generate_html_report", False)),
                "generate_annotated_pdf": bool(spec.get("generate_annotated_pdf", False)),
                "open_in_acrobat": bool(spec.get("open_in_acrobat", False)),
                "notify_macos": bool(spec.get("notify_macos", True)),
                "archive_originals": bool(spec.get("archive_originals", True)),
            }
            self._config.setdefault("folders", []).append(entry)
            self._save_config()
            self._last_event_ts = time.time()
            return dict(entry)

    def update_folder(self, folder_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        if folder_id == "default":
            self.update_config(patch)
            return self.get_folder("default")  # type: ignore[return-value]
        bool_keys = (
            "enabled",
            "route_by_status",
            "generate_html_report",
            "generate_annotated_pdf",
            "open_in_acrobat",
            "notify_macos",
            "archive_originals",
        )
        str_keys = ("name", "action_list_id", "profile_id")
        with self._lock:
            for item in self._config.get("folders", []):
                if item.get("id") == folder_id:
                    for k in bool_keys:
                        if k in patch:
                            item[k] = bool(patch[k])
                    for k in str_keys:
                        if k in patch and isinstance(patch[k], str) and patch[k].strip():
                            item[k] = patch[k].strip()
                    self._save_config()
                    self._last_event_ts = time.time()
                    return dict(item)
        raise ValueError(f"Hotfolder introuvable : {folder_id}")

    def delete_folder(self, folder_id: str) -> bool:
        if folder_id == "default":
            raise ValueError("Le hotfolder principal ne peut pas être supprimé.")
        with self._lock:
            folders = self._config.get("folders", [])
            next_folders = [f for f in folders if f.get("id") != folder_id]
            if len(next_folders) == len(folders):
                return False
            self._config["folders"] = next_folders
            self._save_config()
            self._last_event_ts = time.time()
            return True

    def _check_desktop_links(self) -> Tuple[Path, Path, bool]:
        if sys.platform == "win32":
            desk_in = self.desktop_dir / f"{DESKTOP_INPUT_NAME}.lnk"
            desk_out = self.desktop_dir / f"{DESKTOP_OUTPUT_NAME}.lnk"
            return desk_in, desk_out, bool(desk_in.exists() and desk_out.exists())
        desk_in = self.desktop_dir / DESKTOP_INPUT_NAME
        desk_out = self.desktop_dir / DESKTOP_OUTPUT_NAME
        try:
            ok_in = desk_in.is_symlink() and desk_in.resolve() == self.input_dir.resolve()
            ok_out = desk_out.is_symlink() and desk_out.resolve() == self.output_dir.resolve()
            return desk_in, desk_out, bool(ok_in and ok_out)
        except Exception:
            return desk_in, desk_out, False

    def get_status(self) -> Dict[str, Any]:
        locked = bool(self.auth_check_fn and not self.auth_check_fn())
        desk_in, desk_out, links_ok = self._check_desktop_links()
        with self._lock:
            local_running = bool(self._thread and self._thread.is_alive() and not self._stop_event.is_set())
            external_running = False
            if not local_running and self._external_watcher:
                self._config = self._load_config()
                self._history = self._load_history()
                external_running = self._is_external_lock_held()
                if not external_running:
                    self._external_watcher = False
            return {
                "enabled": bool(self._config.get("enabled", True)),
                "running": local_running or external_running,
                "external_watcher": external_running,
                "locked": locked,
                "config": dict(self._config),
                "input_dir": str(self.input_dir),
                "output_dir": str(self.output_dir),
                "archive_dir": str(self.archive_dir),
                "desktop_input": str(desk_in),
                "desktop_output": str(desk_out),
                "desktop_links_ok": links_ok,
                "current_job": dict(self._current_job) if self._current_job else None,
                "pending_count": len(self._pending),
                "last_event_ts": self._last_event_ts,
                "folders": [self._build_default_folder_dict()] + [dict(f) for f in self._config.get("folders", []) if isinstance(f, dict)],
                "history": list(self._history),
            }

    def clear_history(self) -> None:
        with self._lock:
            self._history = []
            self._save_history()
            self._last_event_ts = time.time()

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            if not self._acquire_watcher_lock():
                self._external_watcher = True
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._watch_loop,
                name="PrintGuardHotfolder",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        with self._lock:
            t = self._thread
        if t and t.is_alive():
            t.join(timeout=timeout)
        with self._lock:
            self._release_watcher_lock()
            self._external_watcher = False

    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.scan_once(require_stability=True)
            except Exception:
                pass
            interval = float(self.get_config().get("poll_interval_sec", 1.5))
            self._stop_event.wait(timeout=max(0.5, interval))

    @staticmethod
    def _has_pdf_header(pdf_path: Path) -> bool:
        try:
            with open(pdf_path, "rb") as fh:
                return fh.read(5) == b"%PDF-"
        except OSError:
            return False

    def scan_once(self, require_stability: bool = True) -> List[Dict[str, Any]]:
        """Scan all enabled hotfolder `input_dir` directories once and process ready PDF files."""
        if self.auth_check_fn and not self.auth_check_fn():
            return []

        folders = [f for f in self.list_folders() if f.get("enabled", True)]
        if not folders:
            return []

        now = time.time()
        all_candidates: Set[Path] = set()
        ready_jobs: List[Tuple[Path, Dict[str, Any]]] = []
        folder_entries: List[Tuple[Dict[str, Any], List[Path]]] = []

        for folder in folders:
            in_dir = Path(folder["input_dir"])
            if not in_dir.exists():
                continue
            try:
                entries = sorted(in_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            valid_entries: List[Path] = []
            for entry in entries:
                name = entry.name
                # Ignore macOS metadata (Icon\r, .DS_Store), partial downloads, symlinks, and subdirectories
                if name.startswith(".") or name.startswith("Icon"):
                    continue
                if entry.is_symlink() or not entry.is_file():
                    continue
                if entry.suffix.lower() != ".pdf":
                    continue
                all_candidates.add(entry)
                valid_entries.append(entry)
            folder_entries.append((folder, valid_entries))

        with self._lock:
            # Prune files that disappeared before processing
            for old_path in list(self._pending.keys()):
                if old_path not in all_candidates:
                    self._pending.pop(old_path, None)

            for folder, valid_entries in folder_entries:
                for path in valid_entries:
                    if path in self._in_progress:
                        continue
                    if not require_stability:
                        self._pending.pop(path, None)
                        self._in_progress.add(path)
                        ready_jobs.append((path, folder))
                        continue

                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    sig = (st.st_size, st.st_mtime_ns)
                    prev = self._pending.get(path)
                    if prev is None:
                        self._pending[path] = (sig[0], sig[1], now)
                        continue

                    prev_size, prev_mtime, first_seen = prev
                    if sig[0] <= 0 or (sig[0], sig[1]) != (prev_size, prev_mtime):
                        self._pending[path] = (sig[0], sig[1], first_seen)
                        continue

                    if not self._has_pdf_header(path) and (now - first_seen) < 10.0:
                        continue

                    self._pending.pop(path, None)
                    self._in_progress.add(path)
                    ready_jobs.append((path, folder))

        results: List[Dict[str, Any]] = []
        for pdf_path, folder in ready_jobs:
            try:
                results.append(self.process_file(pdf_path, folder_cfg=folder))
            finally:
                with self._lock:
                    self._in_progress.discard(pdf_path)
        return results

    def _record_history(self, entry: Dict[str, Any]) -> None:
        with self._lock:
            self._history.insert(0, entry)
            self._history = self._history[:MAX_HISTORY_ITEMS]
            self._save_history()
            self._current_job = None
            self._last_event_ts = time.time()

    def process_file(self, pdf_path: Path, folder_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Process a single PDF from a hotfolder `input_dir` and return its history record."""
        pdf_path = Path(pdf_path)
        cfg = dict(folder_cfg) if folder_cfg is not None else (self.get_folder("default") or self.get_config())
        folder_id = str(cfg.get("id") or "default")
        folder_name = str(cfg.get("name") or "Bureau (Principal)")
        output_dir = Path(cfg.get("output_dir") or self.output_dir)
        archive_dir = Path(cfg.get("archive_dir") or self.archive_dir)
        errors_dir = output_dir / "Erreurs"
        output_dir.mkdir(parents=True, exist_ok=True)
        archive_dir.mkdir(parents=True, exist_ok=True)

        started_at = time.time()
        ts_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        job_id = f"hf-{int(started_at * 1000)}"

        with self._lock:
            self._current_job = {
                "id": job_id,
                "folder_id": folder_id,
                "folder_name": folder_name,
                "file_name": pdf_path.name,
                "started_at": ts_iso,
                "stage": "processing",
            }
            self._last_event_ts = time.time()

        try:
            if not pdf_path.exists() or not self._has_pdf_header(pdf_path):
                raise ValueError("Fichier PDF invalide ou incomplet.")

            all_lists = load_action_lists(self.actions_dir)
            al_id = cfg.get("action_list_id", "prepare_offset_print")
            action_list = all_lists.get(al_id) or all_lists["prepare_offset_print"]

            all_profiles = load_profiles(self.profiles_dir)
            prof_id = cfg.get("profile_id", "offset_cmyk_300")
            profile = all_profiles.get(prof_id) or next(iter(all_profiles.values()))

            out_pdf = build_output_pdf_path(output_dir, pdf_path.name, suffix="_fixed")
            action_res = run_action_list(pdf_path, steps=action_list["steps"], output_path=out_pdf)

            analysis = analyze_pdf(out_pdf, profile=profile, include_objects=False)
            status = analysis.get("status", "UNKNOWN")
            summary = analysis.get("summary", {})
            errors = int(summary.get("errors", 0))
            warnings = int(summary.get("warnings", 0))

            route_sub: Optional[str] = None
            dest_dir = output_dir
            if cfg.get("route_by_status"):
                route_sub = "Conformes" if status == "PASSED" else ("Alertes" if status == "WARNING" else "Erreurs")
                dest_dir = output_dir / route_sub
                dest_dir.mkdir(parents=True, exist_ok=True)
                routed_pdf = _unique_dest_path(dest_dir, out_pdf.name)
                shutil.move(str(out_pdf), str(routed_pdf))
                out_pdf = routed_pdf

            html_path: Optional[Path] = None
            if cfg.get("generate_html_report"):
                html_path = out_pdf.with_name(f"{out_pdf.stem}_preflight_report.html")
                create_html_report(analysis, html_path)

            annotated_path: Optional[Path] = None
            if cfg.get("generate_annotated_pdf"):
                annotated_path = create_annotated_pdf(
                    out_pdf,
                    analysis,
                    output_path=out_pdf.with_name(f"{out_pdf.stem}_preflight_annotated.pdf"),
                )

            archived_path: Optional[Path] = None
            if cfg.get("archive_originals", True):
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                archived_path = _unique_dest_path(archive_dir, f"{stamp}_{pdf_path.name}")
                shutil.move(str(pdf_path), str(archived_path))
            else:
                pdf_path.unlink(missing_ok=True)

            if cfg.get("open_in_acrobat") and self.open_in_acrobat_fn:
                try:
                    self.open_in_acrobat_fn(out_pdf)
                except Exception:
                    pass

            if cfg.get("notify_macos", True) and self.notify_fn:
                dest_lbl = f"Sortie/{route_sub}" if route_sub else "Sortie"
                self.notify_fn(
                    f"PrintGuard Pro — {folder_name}",
                    out_pdf.name,
                    f"Prêt dans {dest_lbl} ({status} · {errors} err, {warnings} alertes)",
                )

            record = {
                "id": job_id,
                "folder_id": folder_id,
                "folder_name": folder_name,
                "route_folder": route_sub,
                "source_name": pdf_path.name,
                "output_name": out_pdf.name,
                "output_path": str(out_pdf),
                "archived_path": str(archived_path) if archived_path else None,
                "html_report_path": str(html_path) if html_path else None,
                "annotated_path": str(annotated_path) if annotated_path else None,
                "action_list_id": action_list["id"],
                "action_list_name": action_list.get("name", action_list["id"]),
                "profile_id": profile["id"],
                "status": status,
                "errors": errors,
                "warnings": warnings,
                "steps_executed": action_res.get("steps_executed", len(action_list["steps"])),
                "duration_sec": round(time.time() - started_at, 2),
                "timestamp": ts_iso,
                "error_message": None,
            }
            self._record_history(record)
            return record

        except Exception as exc:
            err_msg = str(exc)
            moved_err: Optional[Path] = None
            if pdf_path.exists():
                try:
                    moved_err = _unique_dest_path(errors_dir, pdf_path.name)
                    shutil.move(str(pdf_path), str(moved_err))
                except Exception:
                    moved_err = pdf_path

            try:
                errors_dir.mkdir(parents=True, exist_ok=True)
                err_txt = _unique_dest_path(errors_dir, f"{pdf_path.stem}_erreur.txt")
                err_txt.write_text(
                    f"Date : {ts_iso}\nHotfolder : {folder_name}\nFichier : {pdf_path.name}\nErreur : {err_msg}\n",
                    encoding="utf-8",
                )
            except Exception:
                pass

            if cfg.get("notify_macos", True) and self.notify_fn:
                self.notify_fn(
                    f"PrintGuard Pro — Erreur {folder_name}",
                    pdf_path.name,
                    f"Déplacé vers Sortie/Erreurs : {err_msg[:90]}",
                )

            record = {
                "id": job_id,
                "folder_id": folder_id,
                "folder_name": folder_name,
                "route_folder": "Erreurs",
                "source_name": pdf_path.name,
                "output_name": moved_err.name if moved_err else pdf_path.name,
                "output_path": str(moved_err) if moved_err else None,
                "archived_path": None,
                "html_report_path": None,
                "annotated_path": None,
                "action_list_id": cfg.get("action_list_id", "prepare_offset_print"),
                "profile_id": cfg.get("profile_id", "offset_cmyk_300"),
                "status": "ERROR",
                "errors": 1,
                "warnings": 0,
                "steps_executed": 0,
                "duration_sec": round(time.time() - started_at, 2),
                "timestamp": ts_iso,
                "error_message": err_msg,
            }
            self._record_history(record)
            return record
