"""
PrintGuard Pro Local Prepress Server (127.0.0.1:47821).
Bridges Adobe Acrobat Pro 26.1 (Folder-Level JS) with the Python Prepress Engine
and serves the interactive PrintGuard Studio Web UI.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import fitz
from flask import Flask, Response, jsonify, request, send_from_directory

from engine import DEFAULT_PORT, GITHUB_RELEASES_URL, GITHUB_REPO, __version__
from engine.action_lists import (
    ACTION_CATALOG,
    load_action_lists,
    run_action_list,
    save_custom_action_list,
)
from engine.hotfolder import HotfolderManager, build_output_pdf_path
from engine.hotfolder_icons import setup_hotfolder_desktop
from engine.inspector_editor import (
    get_page_separations_info,
    probe_page_ink_at_pt,
    render_page_png,
    render_separations_png,
    update_page_boxes_mm,
)
from engine.pdf_analyzer import analyze_pdf, inspect_page_objects
from engine.pdf_object_editor import (
    delete_page_elements,
    edit_page_elements_color,
    edit_page_text_element,
    extract_editable_page_objects,
    move_page_elements,
    render_color_edit_preview_png,
)
from engine.pin_auth import PinAuthManager
from engine.platform_utils import (
    browse_pdf_dialog,
    find_acrobat_app,
    get_data_dir,
    get_external_viewer_name,
    get_file_manager_name,
    is_macos,
    is_windows,
    open_path_in_os,
    resolve_pdf_path,
    reveal_in_file_manager,
)
from engine.preflight_profiles import load_profiles, save_custom_profile
from engine.report_generator import create_annotated_pdf, create_html_report
from engine.updater import UpdateManager, is_trusted_github_url

IS_FROZEN = bool(getattr(sys, "frozen", False))
IS_STANDALONE = IS_FROZEN or os.environ.get("PRINTGUARD_STANDALONE", "").strip().lower() in ("1", "true", "yes")
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
BASE_DIR = Path(__file__).resolve().parent
UI_DIR = BUNDLE_DIR / "ui"
DATA_DIR = get_data_dir()
PROFILES_DIR = DATA_DIR / "profiles"
ACTIONS_DIR = DATA_DIR / "action_lists"
UPLOADS_DIR = DATA_DIR / "workspace"
HOTFOLDER_DIR = DATA_DIR / "hotfolder"
if IS_STANDALONE:
    PIN_CONFIG_PATH = DATA_DIR / "pin_config.json"
    PIN_FALLBACK_PATHS: List[Path] = [DATA_DIR / "app" / "engine" / "pin_config.json"]
else:
    PIN_CONFIG_PATH = BASE_DIR / "engine" / "pin_config.json"
    PIN_FALLBACK_PATHS = [DATA_DIR / "pin_config.json"]
ACTIVATION_PATH = DATA_DIR / "activation.json"
AUTH = PinAuthManager(
    PIN_CONFIG_PATH,
    ACTIVATION_PATH,
    fallback_pin_config_paths=PIN_FALLBACK_PATHS,
)
UPDATER = UpdateManager(
    current_version=__version__,
    github_repo=GITHUB_REPO,
    cache_path=DATA_DIR / "update_cache.json",
    downloads_dir=DATA_DIR / "updates",
    prefer_standalone=IS_STANDALONE,
)

app = Flask(__name__, static_folder=str(UI_DIR), static_url_path="")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

STATE_LOCK = threading.Lock()
STATE: Dict[str, Any] = {
    "active_pdf": None,
    "last_analysis": None,
    "acrobat_sync_ts": 0.0,
    "acrobat_page": 1,
}

PROGRESS_LOCK = threading.Lock()
PROGRESS_JOBS: Dict[str, Dict[str, Any]] = {}
LATEST_JOB_ID: Optional[str] = None
MAX_PROGRESS_JOBS = 20

ACROBAT_JOBS_COND = threading.Condition()
ACROBAT_JOBS_LOCK = ACROBAT_JOBS_COND
ACROBAT_JOBS: Dict[str, Dict[str, Any]] = {}
MAX_ACROBAT_JOBS = 30


def _acrobat_action_title(action: str) -> str:
    titles = {
        "fix_fogra51": "Papier Couché (FOGRA51)",
        "fix_fogra52": "Papier Offset (FOGRA52)",
        "fix_offset": "Préparation Offset",
        "annotate": "Contrôle Offset & Rapport annoté",
        "open_studio": "Ouverture dans PrintGuard Studio",
    }
    return titles.get(action, "Traitement PrintGuard Pro")


def _create_acrobat_job(action: str, filename: str) -> str:
    job_id = f"acrobat_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    now = time.time()
    title = _acrobat_action_title(action)
    label = f"{title} — Démarrage…"
    with ACROBAT_JOBS_COND:
        ACROBAT_JOBS[job_id] = {
            "job_id": job_id,
            "seq": 1,
            "action": action,
            "filename": filename,
            "done": False,
            "cancelled": False,
            "active": True,
            "stage": "queued",
            "label": label,
            "detail": filename,
            "percent": 10,
            "result": None,
            "error": None,
            "status_code": 200,
            "created_at": now,
            "updated_at": now,
        }
        if len(ACROBAT_JOBS) > MAX_ACROBAT_JOBS:
            finished_keys = [k for k, v in ACROBAT_JOBS.items() if k != job_id and v.get("done")]
            pool = finished_keys if finished_keys else [k for k in ACROBAT_JOBS.keys() if k != job_id]
            if pool:
                oldest_key = min(pool, key=lambda k: ACROBAT_JOBS[k].get("updated_at", 0.0))
                ACROBAT_JOBS.pop(oldest_key, None)
        ACROBAT_JOBS_COND.notify_all()
    _set_job_progress(
        job_id,
        active=True,
        workflow="acrobat",
        stage="queued",
        label=label,
        detail=filename,
        percent=10,
    )
    return job_id


def _update_acrobat_job(job_id: Optional[str], **fields: Any) -> None:
    if not job_id:
        return
    with ACROBAT_JOBS_COND:
        entry = ACROBAT_JOBS.get(job_id)
        if entry is None:
            return
        entry.update(fields)
        entry["seq"] = int(entry.get("seq", 0)) + 1
        entry["updated_at"] = time.time()
        progress_fields = {
            k: entry[k]
            for k in ("active", "stage", "label", "detail", "percent")
            if k in entry
        }
        ACROBAT_JOBS_COND.notify_all()
    _set_job_progress(job_id, workflow="acrobat", **progress_fields)


def _is_acrobat_job_cancelled(job_id: Optional[str]) -> bool:
    if not job_id:
        return False
    with ACROBAT_JOBS_COND:
        return bool(ACROBAT_JOBS.get(job_id, {}).get("cancelled", False))


def _set_job_progress(job_id: Optional[str], **fields: Any) -> None:
    """Thread-safe progress update for long-running analyze/fix jobs."""
    global LATEST_JOB_ID
    key = str(job_id or "default")
    with PROGRESS_LOCK:
        entry = PROGRESS_JOBS.get(key, {"job_id": key}).copy()
        entry.update(fields)
        entry["job_id"] = key
        entry["updated_at"] = time.time()
        PROGRESS_JOBS[key] = entry
        LATEST_JOB_ID = key
        if len(PROGRESS_JOBS) > MAX_PROGRESS_JOBS:
            oldest_key = min(
                PROGRESS_JOBS.keys(),
                key=lambda k: PROGRESS_JOBS[k].get("updated_at", 0.0),
            )
            if oldest_key != key:
                PROGRESS_JOBS.pop(oldest_key, None)


def _can_read_file(path: Path) -> bool:
    """Return True if the server process has OS permission to open and read `path`."""
    try:
        with open(path, "rb"):
            return True
    except (PermissionError, OSError):
        return False


def resolve_macos_pdf_path(raw_path: str) -> Path:
    """
    Convert an Adobe Acrobat DIPath (macOS or Windows) or OS path into a local Path.
    """
    return resolve_pdf_path(raw_path)


def _find_acrobat_app() -> Optional[Path]:
    """Return the Adobe Acrobat Pro executable/bundle path if installed."""
    return find_acrobat_app()


def is_acrobat_installed() -> bool:
    """Return True if Adobe Acrobat Pro appears installed on this computer."""
    return _find_acrobat_app() is not None


def open_pdf_external(pdf_path: Path, prefer_acrobat: bool = True) -> Dict[str, Any]:
    """Open a PDF in Adobe Acrobat Pro if available, otherwise fall back to the OS PDF viewer."""
    acrobat_app = _find_acrobat_app() if prefer_acrobat else None
    try:
        if acrobat_app is not None:
            if is_windows():
                subprocess.Popen([str(acrobat_app), str(pdf_path)])
            else:
                subprocess.Popen(["open", "-a", str(acrobat_app), str(pdf_path)])
            return {"ok": True, "viewer": "Adobe Acrobat"}
        if is_windows():
            ok = open_path_in_os(pdf_path, popen_fn=subprocess.Popen)
            return {"ok": ok, "viewer": "Lecteur PDF Windows"}
        if sys.platform == "darwin":
            try:
                subprocess.Popen(["open", "-a", "Preview", str(pdf_path)])
            except Exception:
                subprocess.Popen(["open", str(pdf_path)])
            return {"ok": True, "viewer": "Aperçu"}
        ok = open_path_in_os(pdf_path, popen_fn=subprocess.Popen)
        return {"ok": ok, "viewer": "Lecteur système"}
    except Exception:
        return {"ok": False, "viewer": get_external_viewer_name(acrobat_app is not None)}


def open_in_acrobat_app(pdf_path: Path) -> bool:
    """Open a PDF safely in Adobe Acrobat Pro (or Preview fallback) without modifying any .app bundle."""
    return bool(open_pdf_external(pdf_path, prefer_acrobat=True).get("ok"))


HOTFOLDER = HotfolderManager(
    root_dir=HOTFOLDER_DIR,
    profiles_dir=PROFILES_DIR,
    actions_dir=ACTIONS_DIR,
    auth_check_fn=lambda: AUTH.is_activated(),
    open_in_acrobat_fn=open_in_acrobat_app,
)


def _resolve_default_output_path(pdf_path: Path, suffix: str) -> Path:
    """Route default corrected/annotated outputs into the Hotfolder Sortie directory."""
    return build_output_pdf_path(HOTFOLDER.output_dir, pdf_path.name, suffix=suffix)


def _current_port() -> int:
    try:
        return int(os.environ.get("PRINTGUARD_PORT", DEFAULT_PORT))
    except (TypeError, ValueError):
        return DEFAULT_PORT


def _allowed_origin(origin: str) -> bool:
    port = _current_port()
    return origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")


@app.before_request
def check_local_origin_and_auth() -> Any:
    """Block cross-origin browser requests and enforce per-Mac PIN activation."""
    origin = request.headers.get("Origin")
    if origin and not _allowed_origin(origin):
        return jsonify({"error": "Origine cross-site non autorisée."}), 403
    if request.method == "OPTIONS":
        return None
    if request.path.startswith("/api/") and not (
        request.path == "/api/health" or request.path.startswith("/api/auth/")
    ):
        if not AUTH.is_activated():
            return (
                jsonify(
                    {
                        "error": "Activation par code PIN requise.",
                        "locked": True,
                        "pin_configured": AUTH.is_pin_configured(),
                    }
                ),
                401,
            )
    return None


@app.after_request
def add_local_cors_headers(resp: Response) -> Response:
    origin = request.headers.get("Origin")
    if origin and _allowed_origin(origin):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET,POST,DELETE,OPTIONS"
    if request.path == "/" or request.path.endswith((".html", ".js", ".css")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/")
def index() -> Any:
    return send_from_directory(str(UI_DIR), "index.html")


@app.route("/api/health", methods=["GET"])
def health() -> Any:
    auth_st = AUTH.get_status()
    acrobat_ok = is_acrobat_installed()
    platform_name = "windows" if is_windows() else ("macos" if is_macos() else sys.platform)
    with STATE_LOCK:
        return jsonify(
            {
                "ok": True,
                "app_name": "PrintGuard Pro",
                "version": __version__,
                "github_repo": GITHUB_REPO,
                "standalone": IS_STANDALONE,
                "platform": platform_name,
                "acrobat_installed": acrobat_ok,
                "external_viewer_name": get_external_viewer_name(acrobat_ok),
                "file_manager_name": get_file_manager_name(),
                "pin_configured": auth_st["pin_configured"],
                "activated": auth_st["activated"],
                "locked": auth_st["locked"],
                "active_pdf": STATE["active_pdf"],
                "acrobat_page": STATE["acrobat_page"],
                "acrobat_sync_ts": STATE["acrobat_sync_ts"],
                "last_sync_ts": STATE["acrobat_sync_ts"],
                "hotfolder_enabled": HOTFOLDER.get_config().get("enabled", True),
                "hotfolder_running": HOTFOLDER.is_running(),
                "hotfolder_last_ts": HOTFOLDER.last_event_ts,
                "hotfolder_current_job": HOTFOLDER.current_job,
                "ui_url": f"http://127.0.0.1:{_current_port()}",
            }
        )


@app.route("/api/auth/status", methods=["GET"])
def auth_status() -> Any:
    st = AUTH.get_status()
    st["standalone"] = IS_STANDALONE
    st["platform"] = "windows" if is_windows() else ("macos" if is_macos() else sys.platform)
    return jsonify(st)


@app.route("/api/auth/setup-pin", methods=["POST"])
def auth_setup_pin() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    pin = str(payload.get("pin", ""))
    res = AUTH.setup_initial_pin(pin)
    status_code = int(res.pop("status_code", 200 if res.get("ok") else 400))
    res["standalone"] = IS_STANDALONE
    return jsonify(res), status_code


@app.route("/api/auth/unlock", methods=["POST"])
def auth_unlock() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    pin = str(payload.get("pin", ""))
    res = AUTH.unlock(pin)
    status_code = int(res.pop("status_code", 200 if res.get("ok") else 401))
    return jsonify(res), status_code


@app.route("/api/auth/lock", methods=["POST"])
def auth_lock() -> Any:
    AUTH.lock()
    return jsonify({"ok": True, "locked": True})


@app.route("/api/state", methods=["GET"])
def get_state() -> Any:
    with STATE_LOCK:
        return jsonify(
            {
                "active_pdf": STATE["active_pdf"],
                "acrobat_page": STATE["acrobat_page"],
                "acrobat_sync_ts": STATE["acrobat_sync_ts"],
                "last_sync_ts": STATE["acrobat_sync_ts"],
                "last_analysis": STATE["last_analysis"],
            }
        )


@app.route("/api/progress", methods=["GET"])
def get_progress() -> Any:
    job_id = request.args.get("job_id")
    with PROGRESS_LOCK:
        key = job_id or LATEST_JOB_ID
        data = PROGRESS_JOBS.get(key) if key else None
        if data:
            return jsonify(dict(data))
    return jsonify({"active": False, "stage": "idle", "percent": 0})


@app.route("/api/profiles", methods=["GET", "POST"])
def profiles_endpoint() -> Any:
    if request.method == "GET":
        return jsonify({"profiles": list(load_profiles(PROFILES_DIR).values())})
    payload = request.get_json(force=True, silent=True) or {}
    saved = save_custom_profile(PROFILES_DIR, payload)
    return jsonify({"profile": saved})


@app.route("/api/action-lists", methods=["GET", "POST"])
def action_lists_endpoint() -> Any:
    if request.method == "GET":
        return jsonify(
            {
                "action_lists": list(load_action_lists(ACTIONS_DIR).values()),
                "catalog": ACTION_CATALOG,
            }
        )
    payload = request.get_json(force=True, silent=True) or {}
    saved = save_custom_action_list(ACTIONS_DIR, payload)
    return jsonify({"action_list": saved})


@app.route("/api/browse-pdf", methods=["POST"])
def browse_pdf() -> Any:
    """Open native OS file chooser so the user can pick any local PDF."""
    try:
        chosen = browse_pdf_dialog(timeout=60)
        if chosen is None:
            return jsonify({"cancelled": True})
        if not chosen.exists():
            return jsonify({"error": "Fichier introuvable."}), 404
        with STATE_LOCK:
            STATE["active_pdf"] = str(chosen)
            STATE["last_analysis"] = None
        return jsonify({"path": str(chosen)})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/upload-pdf", methods=["POST"])
def upload_pdf() -> Any:
    if "file" not in request.files:
        return jsonify({"error": "Aucun fichier reçu."}), 400
    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "Nom de fichier vide."}), 400
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = Path(f.filename).name
    target = UPLOADS_DIR / safe_name
    f.save(str(target))
    with STATE_LOCK:
        STATE["active_pdf"] = str(target)
        STATE["last_analysis"] = None
    return jsonify({"path": str(target)})


@app.route("/api/analyze", methods=["POST"])
def analyze_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    job_id = payload.get("job_id")
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun fichier PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": f"PDF introuvable : {pdf_path}"}), 404

    profile_id = payload.get("profile_id", "offset_cmyk_300")
    profiles = load_profiles(PROFILES_DIR)
    profile = profiles.get(profile_id) or next(iter(profiles.values()))

    _set_job_progress(
        job_id,
        active=True,
        workflow="analyze",
        stage="reading",
        label="Lecture du document PDF…",
        detail=pdf_path.name,
        percent=4,
    )
    try:
        analysis = analyze_pdf(
            pdf_path,
            profile=profile,
            include_objects=True,
            progress_cb=lambda ev: _set_job_progress(
                job_id,
                active=True,
                workflow="analyze",
                **ev,
            ),
        )
        with STATE_LOCK:
            STATE["active_pdf"] = str(pdf_path)
            STATE["last_analysis"] = analysis
        _set_job_progress(
            job_id,
            active=False,
            workflow="analyze",
            stage="done",
            label="Analyse terminée",
            detail=pdf_path.name,
            percent=100,
        )
        return jsonify(analysis)
    except Exception as exc:
        _set_job_progress(
            job_id,
            active=False,
            workflow="analyze",
            stage="error",
            label="Erreur lors de l'analyse",
            detail=str(exc),
        )
        raise


@app.route("/api/page-objects", methods=["GET"])
def page_objects_endpoint() -> Any:
    with STATE_LOCK:
        raw_path = request.args.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404
    page_num = int(request.args.get("page", 1))
    objects = inspect_page_objects(pdf_path, page_num)
    return jsonify({"page": page_num, "objects": objects})


@app.route("/api/page-image", methods=["GET"])
def page_image() -> Any:
    with STATE_LOCK:
        raw_path = request.args.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404

    page_num = int(request.args.get("page", 1))
    dpi = max(72, min(250, int(request.args.get("dpi", 130))))
    tac_overlay = request.args.get("tac", "0") == "1"
    tac_limit = float(request.args.get("tac_limit", 300.0))
    plates_arg = request.args.get("plates")
    plate_gray = request.args.get("plate_gray", "0") == "1"

    if plates_arg is not None:
        enabled_plates = [p for p in plates_arg.split(",") if p]
        png_bytes = render_separations_png(
            pdf_path,
            page_num=page_num,
            dpi=dpi,
            enabled_plates=enabled_plates,
            plate_gray=plate_gray,
            tac_overlay=tac_overlay,
            tac_limit=tac_limit,
        )
    else:
        png_bytes = render_page_png(
            pdf_path,
            page_num=page_num,
            dpi=dpi,
            tac_overlay=tac_overlay,
            tac_limit=tac_limit,
        )
    return Response(png_bytes, mimetype="image/png")


@app.route("/api/run-action-list", methods=["POST"])
def run_action_list_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    job_id = payload.get("job_id")
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun fichier PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": f"PDF introuvable : {pdf_path}"}), 404

    steps = payload.get("steps")
    if not steps:
        action_list_id = payload.get("action_list_id", "prepare_offset_print")
        all_lists = load_action_lists(ACTIONS_DIR)
        al = all_lists.get(action_list_id)
        if not al:
            return jsonify({"error": f"Liste d'actions introuvable : {action_list_id}"}), 404
        steps = al["steps"]

    output_path = payload.get("output_path") or str(_resolve_default_output_path(pdf_path, "_fixed"))
    _set_job_progress(
        job_id,
        active=True,
        workflow="fix",
        stage="opening",
        label="Ouverture du PDF pour correction…",
        detail=pdf_path.name,
        step_index=0,
        total_steps=len(steps),
        percent=4,
    )

    def on_fix_progress(ev: Dict[str, Any]) -> None:
        raw_pct = float(ev.get("percent", 0))
        scaled = 5 + int((raw_pct / 100.0) * 63)
        _set_job_progress(
            job_id,
            active=True,
            workflow="fix",
            stage=ev.get("stage", "fixing"),
            action=ev.get("action"),
            label=ev.get("label", "Correction en cours…"),
            detail=ev.get("detail", ""),
            step_index=ev.get("step_index", 0),
            total_steps=ev.get("total_steps", len(steps)),
            percent=min(68, scaled),
        )

    def on_recheck_progress(ev: Dict[str, Any]) -> None:
        raw_pct = float(ev.get("percent", 0))
        scaled = 72 + int((raw_pct / 100.0) * 24)
        page = ev.get("page", 0)
        total_pages = ev.get("total_pages", 0)
        if ev.get("stage") == "analyzing" and total_pages:
            lbl = f"Re-contrôle prépresse — page {page} / {total_pages}"
        else:
            lbl = ev.get("label", "Re-contrôle prépresse…")
        _set_job_progress(
            job_id,
            active=True,
            workflow="fix",
            stage="reanalyzing",
            label=lbl,
            detail=ev.get("detail", ""),
            step_index=len(steps),
            total_steps=len(steps),
            page=page,
            total_pages=total_pages,
            percent=min(96, scaled),
        )

    try:
        result = run_action_list(
            pdf_path,
            steps=steps,
            output_path=output_path,
            progress_cb=on_fix_progress,
        )

        profile_id = payload.get("profile_id", "offset_cmyk_300")
        profile = load_profiles(PROFILES_DIR).get(profile_id)
        if profile:
            _set_job_progress(
                job_id,
                active=True,
                workflow="fix",
                stage="reanalyzing",
                label="Re-contrôle prépresse du PDF corrigé…",
                detail=Path(result["output_path"]).name,
                step_index=len(steps),
                total_steps=len(steps),
                percent=72,
            )
            new_analysis = analyze_pdf(
                result["output_path"],
                profile=profile,
                include_objects=True,
                progress_cb=on_recheck_progress,
            )
            result["analysis"] = new_analysis
            with STATE_LOCK:
                STATE["active_pdf"] = result["output_path"]
                STATE["last_analysis"] = new_analysis

        if payload.get("open_in_acrobat"):
            open_in_acrobat_app(Path(result["output_path"]))

        _set_job_progress(
            job_id,
            active=False,
            workflow="fix",
            stage="done",
            label="Correction terminée",
            detail=Path(result["output_path"]).name,
            step_index=len(steps),
            total_steps=len(steps),
            percent=100,
        )
        return jsonify(result)
    except Exception as exc:
        _set_job_progress(
            job_id,
            active=False,
            workflow="fix",
            stage="error",
            label="Erreur lors de la correction",
            detail=str(exc),
        )
        raise


@app.route("/api/annotate-pdf", methods=["POST"])
def annotate_pdf_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun fichier PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": f"PDF introuvable : {pdf_path}"}), 404

    profile_id = payload.get("profile_id", "offset_cmyk_300")
    profile = load_profiles(PROFILES_DIR).get(profile_id) or next(iter(load_profiles(PROFILES_DIR).values()))
    analysis = analyze_pdf(pdf_path, profile=profile, include_objects=False)
    out_annotated = _resolve_default_output_path(pdf_path, "_preflight_annotated")
    annotated = create_annotated_pdf(pdf_path, analysis, output_path=out_annotated)

    if payload.get("open_in_acrobat"):
        open_in_acrobat_app(annotated)

    return jsonify(
        {
            "annotated_path": str(annotated),
            "errors": analysis["summary"]["errors"],
            "warnings": analysis["summary"]["warnings"],
        }
    )


@app.route("/api/export-html", methods=["POST"])
def export_html_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun fichier PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404

    profile_id = payload.get("profile_id", "offset_cmyk_300")
    profile = load_profiles(PROFILES_DIR).get(profile_id) or next(iter(load_profiles(PROFILES_DIR).values()))
    analysis = analyze_pdf(pdf_path, profile=profile, include_objects=False)
    HOTFOLDER.output_dir.mkdir(parents=True, exist_ok=True)
    out_html = HOTFOLDER.output_dir / f"{pdf_path.stem}_preflight_report.html"
    create_html_report(analysis, out_html)
    if payload.get("open_browser", True):
        open_path_in_os(out_html, popen_fn=subprocess.Popen)
    return jsonify({"html_path": str(out_html)})


@app.route("/api/inspector/update-boxes", methods=["POST"])
def inspector_update_boxes() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    job_id = payload.get("job_id")
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404

    page_num = int(payload.get("page", 1))
    trim_mm = payload.get("trim_mm")
    bleed_margin_mm = payload.get("bleed_margin_mm")

    _set_job_progress(
        job_id,
        active=True,
        workflow="fix",
        stage="saving",
        label=f"Mise à jour des boîtes (page {page_num})…",
        detail=pdf_path.name,
        step_index=0,
        total_steps=1,
        percent=35,
    )
    try:
        out_pdf = update_page_boxes_mm(
            pdf_path,
            page_num=page_num,
            trim_mm=trim_mm,
            bleed_margin_mm=bleed_margin_mm,
            output_path=_resolve_default_output_path(pdf_path, "_edited"),
        )
        profile_id = payload.get("profile_id", "offset_cmyk_300")
        profile = load_profiles(PROFILES_DIR).get(profile_id) or next(iter(load_profiles(PROFILES_DIR).values()))
        _set_job_progress(
            job_id,
            active=True,
            workflow="fix",
            stage="reanalyzing",
            label="Re-contrôle prépresse après ajustement…",
            detail=out_pdf.name,
            step_index=1,
            total_steps=1,
            percent=70,
        )
        new_analysis = analyze_pdf(
            out_pdf,
            profile=profile,
            include_objects=True,
            progress_cb=lambda ev: _set_job_progress(
                job_id,
                active=True,
                workflow="fix",
                stage="reanalyzing",
                label=ev.get("label", "Re-contrôle prépresse…"),
                detail=ev.get("detail", ""),
                step_index=1,
                total_steps=1,
                percent=min(96, 70 + int((float(ev.get("percent", 0)) / 100.0) * 26)),
            ),
        )
        with STATE_LOCK:
            STATE["active_pdf"] = str(out_pdf)
            STATE["last_analysis"] = new_analysis
        _set_job_progress(
            job_id,
            active=False,
            workflow="fix",
            stage="done",
            label="Boîtes mises à jour",
            detail=out_pdf.name,
            percent=100,
        )
        return jsonify({"output_path": str(out_pdf), "analysis": new_analysis})
    except Exception as exc:
        _set_job_progress(
            job_id,
            active=False,
            workflow="fix",
            stage="error",
            label="Erreur lors de la mise à jour",
            detail=str(exc),
        )
        raise


def _reanalyze_and_extract_elements(
    pdf_path: Path,
    page_num: int,
    profile_id: str,
    job_id: Optional[str],
    done_label: str,
) -> Dict[str, Any]:
    """Re-run preflight + editable element extraction after an inspector edit and update STATE."""
    profiles = load_profiles(PROFILES_DIR)
    profile = profiles.get(profile_id) or next(iter(profiles.values()))
    _set_job_progress(
        job_id,
        active=True,
        workflow="fix",
        stage="reanalyzing",
        label="Re-contrôle prépresse après modification…",
        detail=pdf_path.name,
        step_index=1,
        total_steps=1,
        percent=70,
    )
    new_analysis = analyze_pdf(
        pdf_path,
        profile=profile,
        include_objects=True,
        progress_cb=lambda ev: _set_job_progress(
            job_id,
            active=True,
            workflow="fix",
            stage="reanalyzing",
            label=ev.get("label", "Re-contrôle prépresse…"),
            detail=ev.get("detail", ""),
            step_index=1,
            total_steps=1,
            percent=min(96, 70 + int((float(ev.get("percent", 0)) / 100.0) * 26)),
        ),
    )
    elements_data = extract_editable_page_objects(pdf_path, page_num)
    with STATE_LOCK:
        STATE["active_pdf"] = str(pdf_path)
        STATE["last_analysis"] = new_analysis
    _set_job_progress(
        job_id,
        active=False,
        workflow="fix",
        stage="done",
        label=done_label,
        detail=pdf_path.name,
        percent=100,
    )
    return {"analysis": new_analysis, "elements": elements_data}


@app.route("/api/inspector/elements", methods=["GET"])
def inspector_elements_endpoint() -> Any:
    with STATE_LOCK:
        raw_path = request.args.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404
    page_num = int(request.args.get("page", 1))
    return jsonify(extract_editable_page_objects(pdf_path, page_num))


@app.route("/api/inspector/separations", methods=["GET"])
def inspector_separations_endpoint() -> Any:
    with STATE_LOCK:
        raw_path = request.args.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404
    page_num = int(request.args.get("page", 1))
    return jsonify(get_page_separations_info(pdf_path, page_num=page_num))


@app.route("/api/inspector/ink-probe", methods=["GET"])
def inspector_ink_probe_endpoint() -> Any:
    with STATE_LOCK:
        raw_path = request.args.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404
    page_num = int(request.args.get("page", 1))
    try:
        raw_x = request.args.get("x")
        if raw_x is None:
            raw_x = request.args.get("x_pt")
        raw_y = request.args.get("y")
        if raw_y is None:
            raw_y = request.args.get("y_pt")
        x_pt = float(raw_x if raw_x is not None else 0.0)
        y_pt = float(raw_y if raw_y is not None else 0.0)
    except (TypeError, ValueError):
        return jsonify({"error": "Coordonnées invalides."}), 400
    return jsonify(probe_page_ink_at_pt(pdf_path, page_num=page_num, x_pt=x_pt, y_pt=y_pt))


@app.route("/api/inspector/preview-element-color", methods=["POST"])
def inspector_preview_element_color() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404

    element_ids = payload.get("element_ids")
    color_spec = payload.get("color_spec")
    if not isinstance(element_ids, list) or not element_ids:
        return jsonify({"error": "Aucun élément sélectionné."}), 400
    if not isinstance(color_spec, dict):
        return jsonify({"error": "Paramètres colorimétriques invalides."}), 400

    page_num = int(payload.get("page", 1))
    dpi = max(72, min(200, int(payload.get("dpi", 130))))
    tac_overlay = bool(payload.get("tac", False))
    tac_limit = float(payload.get("tac_limit", 300.0))

    try:
        png_bytes = render_color_edit_preview_png(
            pdf_path,
            page_num=page_num,
            element_ids=[str(eid) for eid in element_ids],
            color_spec=color_spec,
            dpi=dpi,
            tac_overlay=tac_overlay,
            tac_limit=tac_limit,
        )
        resp = Response(png_bytes, mimetype="image/png")
        resp.headers["Cache-Control"] = "no-store"
        return resp
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/inspector/edit-element-color", methods=["POST"])
def inspector_edit_element_color() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    job_id = payload.get("job_id")
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404

    element_ids = payload.get("element_ids")
    color_spec = payload.get("color_spec")
    if not isinstance(element_ids, list) or not element_ids:
        return jsonify({"error": "Aucun élément sélectionné."}), 400
    if not isinstance(color_spec, dict):
        return jsonify({"error": "Paramètres colorimétriques invalides."}), 400

    page_num = int(payload.get("page", 1))
    profile_id = payload.get("profile_id", "offset_cmyk_300")
    _set_job_progress(
        job_id,
        active=True,
        workflow="fix",
        stage="saving",
        label=f"Modification colorimétrique ({len(element_ids)} élément(s))…",
        detail=pdf_path.name,
        step_index=0,
        total_steps=1,
        percent=35,
    )
    try:
        res = edit_page_elements_color(
            pdf_path,
            page_num=page_num,
            element_ids=[str(eid) for eid in element_ids],
            color_spec=color_spec,
            output_path=_resolve_default_output_path(pdf_path, "_edited"),
        )
        out_pdf = Path(res["output_path"])
        post = _reanalyze_and_extract_elements(out_pdf, page_num, profile_id, job_id, "Colorimétrie appliquée")
        return jsonify(
            {
                "output_path": str(out_pdf),
                "updated_count": res["updated_count"],
                "updated_bboxes": res["updated_bboxes"],
                "analysis": post["analysis"],
                "elements": post["elements"],
            }
        )
    except ValueError as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Modification impossible", detail=str(exc))
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Erreur colorimétrique", detail=str(exc))
        raise


@app.route("/api/inspector/delete-elements", methods=["POST"])
def inspector_delete_elements() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    job_id = payload.get("job_id")
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404

    element_ids = payload.get("element_ids")
    if not isinstance(element_ids, list) or not element_ids:
        return jsonify({"error": "Aucun élément sélectionné à supprimer."}), 400

    page_num = int(payload.get("page", 1))
    profile_id = payload.get("profile_id", "offset_cmyk_300")
    _set_job_progress(
        job_id,
        active=True,
        workflow="fix",
        stage="saving",
        label=f"Suppression de {len(element_ids)} élément(s) (page {page_num})…",
        detail=pdf_path.name,
        step_index=0,
        total_steps=1,
        percent=35,
    )
    try:
        res = delete_page_elements(
            pdf_path,
            page_num=page_num,
            element_ids=[str(eid) for eid in element_ids],
            output_path=_resolve_default_output_path(pdf_path, "_edited"),
        )
        out_pdf = Path(res["output_path"])
        post = _reanalyze_and_extract_elements(out_pdf, page_num, profile_id, job_id, "Élément(s) supprimé(s)")
        return jsonify(
            {
                "output_path": str(out_pdf),
                "deleted_count": res["deleted_count"],
                "deleted_ids": res["deleted_ids"],
                "analysis": post["analysis"],
                "elements": post["elements"],
            }
        )
    except ValueError as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Suppression impossible", detail=str(exc))
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Erreur lors de la suppression", detail=str(exc))
        raise


def _resolve_inspector_pdf_input(payload: Dict[str, Any]) -> tuple:
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return None, (jsonify({"error": "Aucun PDF actif."}), 400)
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return None, (jsonify({"error": "PDF introuvable."}), 404)
    return pdf_path, None


@app.route("/api/inspector/move-elements", methods=["POST"])
def inspector_move_elements() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    job_id = payload.get("job_id")
    pdf_path, err_resp = _resolve_inspector_pdf_input(payload)
    if err_resp is not None:
        return err_resp
    element_ids = payload.get("element_ids")
    if not isinstance(element_ids, list) or not element_ids:
        return jsonify({"error": "Aucun élément sélectionné à déplacer."}), 400

    page_num = int(payload.get("page", 1))
    profile_id = payload.get("profile_id", "offset_cmyk_300")
    dx_mm = float(payload.get("dx_mm", 0.0) or 0.0)
    dy_mm = float(payload.get("dy_mm", 0.0) or 0.0)
    align_mode = payload.get("align_mode")
    safe_margin_mm = float(payload.get("safe_margin_mm", 3.0) or 3.0)

    _set_job_progress(
        job_id,
        active=True,
        workflow="fix",
        stage="saving",
        label=f"Déplacement / alignement de {len(element_ids)} élément(s)…",
        detail=pdf_path.name,
        step_index=0,
        total_steps=1,
        percent=35,
    )
    try:
        res = move_page_elements(
            pdf_path,
            page_num=page_num,
            element_ids=[str(eid) for eid in element_ids],
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            align_mode=str(align_mode) if align_mode else None,
            safe_margin_mm=safe_margin_mm,
            output_path=_resolve_default_output_path(pdf_path, "_edited"),
        )
        out_pdf = Path(res["output_path"])
        post = _reanalyze_and_extract_elements(out_pdf, page_num, profile_id, job_id, "Élément(s) déplacé(s)")
        return jsonify(
            {
                "output_path": str(out_pdf),
                "moved_count": res["moved_count"],
                "dx_mm": res["dx_mm"],
                "dy_mm": res["dy_mm"],
                "analysis": post["analysis"],
                "elements": post["elements"],
            }
        )
    except ValueError as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Déplacement impossible", detail=str(exc))
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Erreur de déplacement", detail=str(exc))
        raise


@app.route("/api/inspector/edit-element-text", methods=["POST"])
def inspector_edit_element_text() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    job_id = payload.get("job_id")
    pdf_path, err_resp = _resolve_inspector_pdf_input(payload)
    if err_resp is not None:
        return err_resp
    element_id = str(payload.get("element_id") or "").strip()
    new_text = payload.get("new_text")
    if not element_id:
        return jsonify({"error": "Aucun élément texte sélectionné."}), 400
    if new_text is None or not str(new_text).strip():
        return jsonify({"error": "Le texte de remplacement ne peut pas être vide."}), 400

    page_num = int(payload.get("page", 1))
    profile_id = payload.get("profile_id", "offset_cmyk_300")
    _set_job_progress(
        job_id,
        active=True,
        workflow="fix",
        stage="saving",
        label=f"Modification du texte (page {page_num})…",
        detail=pdf_path.name,
        step_index=0,
        total_steps=1,
        percent=35,
    )
    try:
        res = edit_page_text_element(
            pdf_path,
            page_num=page_num,
            element_id=element_id,
            new_text=str(new_text),
            output_path=_resolve_default_output_path(pdf_path, "_edited"),
        )
        out_pdf = Path(res["output_path"])
        post = _reanalyze_and_extract_elements(out_pdf, page_num, profile_id, job_id, "Texte modifié")
        return jsonify(
            {
                "output_path": str(out_pdf),
                "updated": res["updated"],
                "font_mode": res["font_mode"],
                "old_text": res["old_text"],
                "new_text": res["new_text"],
                "analysis": post["analysis"],
                "elements": post["elements"],
            }
        )
    except ValueError as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Édition texte impossible", detail=str(exc))
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Erreur d'édition texte", detail=str(exc))
        raise


@app.route("/api/inspector/restore-pdf", methods=["POST"])
def inspector_restore_pdf() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    job_id = payload.get("job_id")
    raw_path = str(payload.get("path") or "").strip()
    if not raw_path:
        return jsonify({"error": "Chemin PDF manquant."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists() or not pdf_path.is_file():
        return jsonify({"error": f"PDF introuvable : {pdf_path}"}), 404
    if not _can_read_file(pdf_path):
        return jsonify({"error": f"Accès refusé au fichier : {pdf_path}"}), 403

    page_num = int(payload.get("page", 1))
    profile_id = payload.get("profile_id", "offset_cmyk_300")
    try:
        post = _reanalyze_and_extract_elements(pdf_path, page_num, profile_id, job_id, "Version restaurée")
        return jsonify(
            {
                "output_path": str(pdf_path),
                "analysis": post["analysis"],
                "elements": post["elements"],
            }
        )
    except Exception as exc:
        _set_job_progress(job_id, active=False, workflow="fix", stage="error", label="Erreur de restauration", detail=str(exc))
        raise


@app.route("/api/open-local-pdf", methods=["POST"])
def open_local_pdf_endpoint() -> Any:
    """Select an existing local PDF (from native Open panel or Dock drag-and-drop)."""
    payload = request.get_json(force=True, silent=True) or {}
    raw_path = str(payload.get("path") or "").strip()
    if not raw_path:
        return jsonify({"error": "Chemin PDF manquant."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists() or not pdf_path.is_file():
        return jsonify({"error": f"PDF introuvable : {pdf_path}"}), 404
    if not _can_read_file(pdf_path):
        return jsonify({"error": f"Accès refusé au fichier : {pdf_path}"}), 403
    is_pdf_ext = pdf_path.suffix.lower() == ".pdf"
    has_pdf_header = False
    try:
        with open(pdf_path, "rb") as fh:
            has_pdf_header = fh.read(5) == b"%PDF-"
    except OSError:
        has_pdf_header = False
    if not is_pdf_ext and not has_pdf_header:
        return jsonify({"error": "Le fichier sélectionné n'est pas un PDF valide."}), 400
    with STATE_LOCK:
        STATE["active_pdf"] = str(pdf_path)
        STATE["last_analysis"] = None
        STATE["acrobat_page"] = 1
        STATE["acrobat_sync_ts"] = time.time()
    return jsonify({"ok": True, "path": str(pdf_path)})


@app.route("/api/reveal-in-finder", methods=["POST"])
def reveal_in_finder_endpoint() -> Any:
    """Reveal the active or specified PDF file in Finder or Windows Explorer."""
    payload = request.get_json(force=True, silent=True) or {}
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(str(raw_path))
    if not pdf_path.exists():
        return jsonify({"error": "Fichier introuvable."}), 404
    reveal_in_file_manager(pdf_path, popen_fn=subprocess.Popen)
    return jsonify({"ok": True, "path": str(pdf_path)})


@app.route("/api/open-in-acrobat", methods=["POST"])
def open_in_acrobat_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    with STATE_LOCK:
        raw_path = payload.get("path") or STATE.get("active_pdf")
    if not raw_path:
        return jsonify({"error": "Aucun PDF actif."}), 400
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not pdf_path.exists():
        return jsonify({"error": "PDF introuvable."}), 404
    res = open_pdf_external(pdf_path, prefer_acrobat=True)
    return jsonify({"opened": bool(res.get("ok")), "viewer": res.get("viewer"), "path": str(pdf_path)})


def _execute_acrobat_sync_for_path(
    pdf_path: Path,
    action: str,
    profile_id: str,
    current_page: int,
    open_in_acrobat: bool = True,
    open_browser: bool = True,
    job_id: Optional[str] = None,
) -> tuple[Dict[str, Any], int]:
    """Shared handler for Acrobat sync once a readable `pdf_path` is available."""
    if action == "open_studio":
        with STATE_LOCK:
            STATE["active_pdf"] = str(pdf_path)
            STATE["acrobat_page"] = current_page
            STATE["last_analysis"] = None
            STATE["acrobat_sync_ts"] = time.time()
        studio_url = f"http://127.0.0.1:{_current_port()}"
        if open_browser:
            open_path_in_os(studio_url, popen_fn=subprocess.Popen)
        return (
            {
                "ok": True,
                "queued": True,
                "path": str(pdf_path),
                "studio_url": studio_url,
            },
            200,
        )

    title = _acrobat_action_title(action)
    is_fix = action in ("fix_offset", "fix_fogra51", "fix_fogra52")
    profile = load_profiles(PROFILES_DIR).get(profile_id) or next(iter(load_profiles(PROFILES_DIR).values()))

    def on_initial_analysis(ev: Dict[str, Any]) -> None:
        raw_pct = float(ev.get("percent", 0))
        pct = (10 + int((raw_pct / 100.0) * 18)) if is_fix else (12 + int((raw_pct / 100.0) * 60))
        if ev.get("stage") == "analyzing" and ev.get("total_pages"):
            lbl = f"{title} — Analyse page {ev.get('page', 0)}/{ev.get('total_pages')}"
        else:
            lbl = f"{title} — {ev.get('label', 'Analyse en cours…')}"
        _update_acrobat_job(
            job_id,
            active=True,
            stage="analyzing",
            label=lbl,
            detail=ev.get("detail", ""),
            percent=pct,
        )

    try:
        analysis = analyze_pdf(
            pdf_path,
            profile=profile,
            include_objects=True,
            progress_cb=on_initial_analysis if job_id else None,
        )
    except (PermissionError, OSError, fitz.FileDataError) as exc:
        if isinstance(exc, PermissionError) or "Operation not permitted" in str(exc):
            return (
                {
                    "ok": False,
                    "needs_copy": True,
                    "workspace_posix": str(UPLOADS_DIR),
                },
                200,
            )
        return {"error": str(exc)}, 500

    if _is_acrobat_job_cancelled(job_id):
        return {"ok": False, "cancelled": True}, 200

    with STATE_LOCK:
        STATE["active_pdf"] = str(pdf_path)
        STATE["acrobat_page"] = current_page
        STATE["acrobat_sync_ts"] = time.time()
        STATE["last_analysis"] = analysis

    resp: Dict[str, Any] = {
        "ok": True,
        "path": str(pdf_path),
        "status": analysis["status"],
        "errors": analysis["summary"]["errors"],
        "warnings": analysis["summary"]["warnings"],
        "studio_url": f"http://127.0.0.1:{_current_port()}",
    }

    if action == "annotate":
        _update_acrobat_job(
            job_id,
            active=True,
            stage="annotating",
            label=f"{title} — Génération du PDF annoté…",
            detail=pdf_path.name,
            percent=78,
        )
        out_ann = _resolve_default_output_path(pdf_path, "_preflight_annotated")
        annotated = create_annotated_pdf(pdf_path, analysis, output_path=out_ann)
        resp["annotated_path"] = str(annotated)
        if _is_acrobat_job_cancelled(job_id):
            return {"ok": False, "cancelled": True}, 200
        _update_acrobat_job(
            job_id,
            active=True,
            stage="finalizing",
            label=f"{title} — Finalisation…",
            detail=annotated.name,
            percent=96,
        )
        if open_in_acrobat:
            open_in_acrobat_app(annotated)
    elif action in ("fix_offset", "fix_fogra51", "fix_fogra52"):
        al_map = {
            "fix_offset": "prepare_offset_print",
            "fix_fogra51": "prepare_fogra51_coated",
            "fix_fogra52": "prepare_fogra52_uncoated",
        }
        al = load_action_lists(ACTIONS_DIR)[al_map[action]]
        out_fixed = _resolve_default_output_path(pdf_path, "_fixed")

        def on_fix_progress(ev: Dict[str, Any]) -> None:
            raw_pct = float(ev.get("percent", 0))
            pct = 30 + int((raw_pct / 100.0) * 46)
            _update_acrobat_job(
                job_id,
                active=True,
                stage=ev.get("stage", "fixing"),
                label=f"{title} — {ev.get('label', 'Correction en cours…')}",
                detail=ev.get("detail", ""),
                percent=min(76, pct),
            )

        fixed = run_action_list(
            pdf_path,
            steps=al["steps"],
            output_path=out_fixed,
            progress_cb=on_fix_progress if job_id else None,
        )
        resp["fixed_path"] = fixed["output_path"]
        if _is_acrobat_job_cancelled(job_id):
            return {"ok": False, "cancelled": True}, 200

        def on_recheck_progress(ev: Dict[str, Any]) -> None:
            raw_pct = float(ev.get("percent", 0))
            pct = 78 + int((raw_pct / 100.0) * 18)
            if ev.get("stage") == "analyzing" and ev.get("total_pages"):
                lbl = f"{title} — Re-contrôle page {ev.get('page', 0)}/{ev.get('total_pages')}"
            else:
                lbl = f"{title} — Re-contrôle prépresse…"
            _update_acrobat_job(
                job_id,
                active=True,
                stage="reanalyzing",
                label=lbl,
                detail=ev.get("detail", ""),
                percent=min(96, pct),
            )

        new_analysis = analyze_pdf(
            fixed["output_path"],
            profile=profile,
            include_objects=True,
            progress_cb=on_recheck_progress if job_id else None,
        )
        with STATE_LOCK:
            STATE["active_pdf"] = fixed["output_path"]
            STATE["last_analysis"] = new_analysis
            STATE["acrobat_sync_ts"] = time.time()
        if _is_acrobat_job_cancelled(job_id):
            return {"ok": False, "cancelled": True}, 200
        _update_acrobat_job(
            job_id,
            active=True,
            stage="finalizing",
            label=f"{title} — Finalisation…",
            detail=Path(fixed["output_path"]).name,
            percent=98,
        )
        if open_in_acrobat:
            open_in_acrobat_app(Path(fixed["output_path"]))

    return resp, 200


def _process_acrobat_sync_for_path(
    pdf_path: Path,
    action: str,
    profile_id: str,
    current_page: int,
    open_in_acrobat: bool = True,
    open_browser: bool = True,
) -> Any:
    """Synchronous Flask response wrapper around `_execute_acrobat_sync_for_path`."""
    data, status_code = _execute_acrobat_sync_for_path(
        pdf_path,
        action=action,
        profile_id=profile_id,
        current_page=current_page,
        open_in_acrobat=open_in_acrobat,
        open_browser=open_browser,
    )
    return jsonify(data), status_code


def _start_acrobat_async_job(
    pdf_path: Path,
    action: str,
    profile_id: str,
    current_page: int,
    open_in_acrobat: bool = True,
    open_browser: bool = True,
) -> Dict[str, Any]:
    """Launch an Acrobat sync/fix action in a background thread and return job metadata."""
    job_id = _create_acrobat_job(action, pdf_path.name)
    title = _acrobat_action_title(action)

    def _worker() -> None:
        try:
            data, status_code = _execute_acrobat_sync_for_path(
                pdf_path,
                action=action,
                profile_id=profile_id,
                current_page=current_page,
                open_in_acrobat=open_in_acrobat,
                open_browser=open_browser,
                job_id=job_id,
            )
            if _is_acrobat_job_cancelled(job_id) or data.get("cancelled"):
                _update_acrobat_job(
                    job_id,
                    done=True,
                    active=False,
                    cancelled=True,
                    stage="cancelled",
                    label="Opération annulée",
                    result=data,
                    status_code=status_code,
                )
            elif status_code >= 400 or data.get("error"):
                _update_acrobat_job(
                    job_id,
                    done=True,
                    active=False,
                    stage="error",
                    label=f"{title} — Erreur",
                    error=data.get("error") or "Erreur interne.",
                    result=data,
                    status_code=status_code,
                )
            else:
                _update_acrobat_job(
                    job_id,
                    done=True,
                    active=False,
                    stage="done",
                    percent=100,
                    label=f"{title} — Terminé",
                    result=data,
                    status_code=status_code,
                )
        except Exception as exc:
            _update_acrobat_job(
                job_id,
                done=True,
                active=False,
                stage="error",
                label=f"{title} — Erreur",
                error=str(exc),
                status_code=500,
            )

    threading.Thread(target=_worker, name=f"AcrobatJob-{job_id}", daemon=True).start()
    return {
        "ok": True,
        "accepted": True,
        "job_id": job_id,
        "seq": 1,
        "action": action,
        "stage": "queued",
        "label": f"{title} — Démarrage…",
        "detail": pdf_path.name,
        "percent": 10,
    }


@app.route("/api/acrobat/job/<job_id>", methods=["GET"])
def acrobat_job_status(job_id: str) -> Any:
    try:
        wait_sec = float(request.args.get("wait", "0") or 0.0)
    except (TypeError, ValueError):
        wait_sec = 0.0
    wait_sec = max(0.0, min(2.0, wait_sec))

    try:
        after_seq = int(request.args.get("after_seq", "0") or 0)
    except (TypeError, ValueError):
        after_seq = 0

    with ACROBAT_JOBS_COND:
        job = ACROBAT_JOBS.get(job_id)
        if not job:
            return jsonify({"ok": False, "error": "Tâche introuvable."}), 404
        if (
            wait_sec > 0.0
            and not job.get("done")
            and not job.get("cancelled")
            and int(job.get("seq", 0)) <= after_seq
        ):
            deadline = time.monotonic() + wait_sec
            while (
                not job.get("done")
                and not job.get("cancelled")
                and int(job.get("seq", 0)) <= after_seq
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    break
                ACROBAT_JOBS_COND.wait(timeout=remaining)
                job = ACROBAT_JOBS.get(job_id)
                if not job:
                    return jsonify({"ok": False, "error": "Tâche introuvable."}), 404
        snapshot = dict(job)
    snapshot["ok"] = True
    resp = jsonify(snapshot)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp


@app.route("/api/acrobat/job/<job_id>/cancel", methods=["POST"])
def acrobat_job_cancel(job_id: str) -> Any:
    with ACROBAT_JOBS_COND:
        job = ACROBAT_JOBS.get(job_id)
        if not job:
            return jsonify({"ok": False, "error": "Tâche introuvable."}), 404
        if not job.get("done"):
            job["cancelled"] = True
            job["active"] = False
            job["stage"] = "cancelled"
            job["label"] = "Annulation en cours…"
            job["seq"] = int(job.get("seq", 0)) + 1
            job["updated_at"] = time.time()
            ACROBAT_JOBS_COND.notify_all()
    return jsonify({"ok": True, "cancelled": True, "job_id": job_id})


@app.route("/api/acrobat/upload", methods=["POST"])
def acrobat_upload() -> Any:
    """
    Receive raw binary PDF bytes streamed directly from Acrobat via
    `util.readFileIntoStream(...)` + `Net.HTTP.request(...)`, avoiding macOS TCC
    and Acrobat Safe Path blocks.
    """
    raw_bytes = request.get_data()
    if not raw_bytes or not raw_bytes.startswith(b"%PDF"):
        return jsonify({"error": "Flux PDF binaire invalide ou vide."}), 400

    raw_name = request.args.get("filename", "acrobat_document.pdf")
    safe_name = Path(raw_name).name or "acrobat_document.pdf"
    if not safe_name.lower().endswith(".pdf"):
        safe_name += ".pdf"

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    target = UPLOADS_DIR / safe_name
    target.write_bytes(raw_bytes)

    action = request.args.get("action", "open_studio")
    profile_id = request.args.get("profile_id", "offset_cmyk_300")
    current_page = int(request.args.get("current_page", 1))
    open_in_acrobat = request.args.get("open_in_acrobat", "1") != "0"
    open_browser = request.args.get("open_browser", "1") != "0"
    async_mode = request.args.get("async", "0").strip().lower() in ("1", "true", "yes")

    if async_mode and action != "open_studio":
        return jsonify(
            _start_acrobat_async_job(
                target,
                action=action,
                profile_id=profile_id,
                current_page=current_page,
                open_in_acrobat=open_in_acrobat,
                open_browser=open_browser,
            )
        )

    return _process_acrobat_sync_for_path(
        target,
        action=action,
        profile_id=profile_id,
        current_page=current_page,
        open_in_acrobat=open_in_acrobat,
        open_browser=open_browser,
    )


@app.route("/api/acrobat/sync", methods=["POST"])
def acrobat_sync() -> Any:
    """
    Endpoint called directly by `PrintGuardPro.js` running inside Adobe Acrobat Pro 26.1.
    """
    payload = request.get_json(force=True, silent=True) or {}
    raw_path = payload.get("path", "")
    if not raw_path:
        return jsonify({"error": "Le document Acrobat doit d'abord être enregistré sur disque."}), 400

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    pdf_path = resolve_macos_pdf_path(raw_path)
    if not _can_read_file(pdf_path):
        return jsonify(
            {
                "ok": False,
                "needs_copy": True,
                "workspace_posix": str(UPLOADS_DIR),
            }
        )

    action = payload.get("action", "open_studio")
    profile_id = payload.get("profile_id", "offset_cmyk_300")
    current_page = int(payload.get("current_page", 1))
    open_in_acrobat = bool(payload.get("open_in_acrobat", True))
    open_browser = bool(payload.get("open_browser", True))
    async_mode = bool(payload.get("async", False))

    if async_mode and action != "open_studio":
        return jsonify(
            _start_acrobat_async_job(
                pdf_path,
                action=action,
                profile_id=profile_id,
                current_page=current_page,
                open_in_acrobat=open_in_acrobat,
                open_browser=open_browser,
            )
        )

    return _process_acrobat_sync_for_path(
        pdf_path,
        action=action,
        profile_id=profile_id,
        current_page=current_page,
        open_in_acrobat=open_in_acrobat,
        open_browser=open_browser,
    )


@app.route("/api/hotfolder/status", methods=["GET"])
def hotfolder_status_endpoint() -> Any:
    return jsonify(HOTFOLDER.get_status())


@app.route("/api/hotfolder/config", methods=["POST"])
def hotfolder_config_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    if "action_list_id" in payload:
        al_id = str(payload["action_list_id"]).strip()
        if al_id not in load_action_lists(ACTIONS_DIR):
            return jsonify({"error": f"Liste d'actions introuvable : {al_id}"}), 400
    if "profile_id" in payload:
        prof_id = str(payload["profile_id"]).strip()
        if prof_id not in load_profiles(PROFILES_DIR):
            return jsonify({"error": f"Profil introuvable : {prof_id}"}), 400
    HOTFOLDER.update_config(payload)
    return jsonify(HOTFOLDER.get_status())


@app.route("/api/hotfolder/setup-desktop", methods=["POST"])
def hotfolder_setup_desktop_endpoint() -> Any:
    res = setup_hotfolder_desktop(HOTFOLDER.root_dir, desktop_dir=HOTFOLDER.desktop_dir, apply_icons=True)
    return jsonify(res)


@app.route("/api/hotfolder/open", methods=["POST"])
def hotfolder_open_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    target = str(payload.get("target", "output")).strip()
    folder_id = str(payload.get("folder_id") or "default").strip()
    folder = HOTFOLDER.get_folder(folder_id) or HOTFOLDER.get_folder("default")
    in_dir = Path(folder["input_dir"]) if folder else HOTFOLDER.input_dir
    out_dir = Path(folder["output_dir"]) if folder else HOTFOLDER.output_dir
    arch_dir = Path(folder["archive_dir"]) if folder else HOTFOLDER.archive_dir

    if target == "input":
        in_dir.mkdir(parents=True, exist_ok=True)
        open_path_in_os(in_dir, popen_fn=subprocess.Popen)
        return jsonify({"ok": True, "opened": str(in_dir)})
    if target == "output":
        out_dir.mkdir(parents=True, exist_ok=True)
        open_path_in_os(out_dir, popen_fn=subprocess.Popen)
        return jsonify({"ok": True, "opened": str(out_dir)})
    if target == "archive":
        arch_dir.mkdir(parents=True, exist_ok=True)
        open_path_in_os(arch_dir, popen_fn=subprocess.Popen)
        return jsonify({"ok": True, "opened": str(arch_dir)})
    if target == "file":
        raw_path = str(payload.get("path", "")).strip()
        if not raw_path:
            return jsonify({"error": "Chemin de fichier manquant."}), 400
        file_path = resolve_macos_pdf_path(raw_path).resolve()
        if not file_path.exists():
            return jsonify({"error": "Fichier introuvable."}), 404
        with STATE_LOCK:
            active_pdf = STATE.get("active_pdf")
        folder_roots = [Path(f["output_dir"]).resolve() for f in HOTFOLDER.list_folders()] + [
            Path(f["archive_dir"]).resolve() for f in HOTFOLDER.list_folders()
        ]
        allowed_roots = [HOTFOLDER.root_dir.resolve(), UPLOADS_DIR.resolve(), *folder_roots]
        is_allowed = any(
            file_path == root or root in file_path.parents
            for root in allowed_roots
        ) or (active_pdf and file_path == Path(active_pdf).resolve())
        if not is_allowed:
            return jsonify({"error": "Chemin non autorisé."}), 403
        reveal_in_file_manager(file_path, popen_fn=subprocess.Popen)
        return jsonify({"ok": True, "opened": str(file_path)})
    return jsonify({"error": f"Cible inconnue : {target}"}), 400


@app.route("/api/hotfolder/folders", methods=["POST"])
def hotfolder_add_folder_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    if "action_list_id" in payload:
        al_id = str(payload["action_list_id"]).strip()
        if al_id not in load_action_lists(ACTIONS_DIR):
            return jsonify({"error": f"Liste d'actions introuvable : {al_id}"}), 400
    if "profile_id" in payload:
        prof_id = str(payload["profile_id"]).strip()
        if prof_id not in load_profiles(PROFILES_DIR):
            return jsonify({"error": f"Profil introuvable : {prof_id}"}), 400
    try:
        created = HOTFOLDER.add_folder(payload)
        st = HOTFOLDER.get_status()
        st["folder"] = created
        return jsonify(st)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/hotfolder/folders/<folder_id>", methods=["POST", "DELETE"])
def hotfolder_folder_item_endpoint(folder_id: str) -> Any:
    if request.method == "DELETE":
        try:
            removed = HOTFOLDER.delete_folder(folder_id)
            if not removed:
                return jsonify({"error": "Hotfolder introuvable."}), 404
            return jsonify(HOTFOLDER.get_status())
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    payload = request.get_json(force=True, silent=True) or {}
    if "action_list_id" in payload:
        al_id = str(payload["action_list_id"]).strip()
        if al_id not in load_action_lists(ACTIONS_DIR):
            return jsonify({"error": f"Liste d'actions introuvable : {al_id}"}), 400
    if "profile_id" in payload:
        prof_id = str(payload["profile_id"]).strip()
        if prof_id not in load_profiles(PROFILES_DIR):
            return jsonify({"error": f"Profil introuvable : {prof_id}"}), 400
    try:
        updated = HOTFOLDER.update_folder(folder_id, payload)
        st = HOTFOLDER.get_status()
        st["folder"] = updated
        return jsonify(st)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/hotfolder/clear-history", methods=["POST"])
def hotfolder_clear_history_endpoint() -> Any:
    HOTFOLDER.clear_history()
    return jsonify({"ok": True})


@app.route("/api/update/check", methods=["GET"])
def update_check_endpoint() -> Any:
    force = request.args.get("force", "0") == "1"
    return jsonify(UPDATER.check_for_updates(force=force))


@app.route("/api/update/download", methods=["POST"])
def update_download_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    open_after = bool(payload.get("open_after", True))
    try:
        res = UPDATER.download_and_open_dmg(open_after=open_after)
        return jsonify(res)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/update/open-release", methods=["POST"])
def update_open_release_endpoint() -> Any:
    payload = request.get_json(force=True, silent=True) or {}
    cached = UPDATER.check_for_updates(force=False)
    url = str(payload.get("url") or cached.get("release_url") or GITHUB_RELEASES_URL).strip()
    if not is_trusted_github_url(url, GITHUB_REPO):
        return jsonify({"ok": False, "error": "URL GitHub non autorisée."}), 400
    open_path_in_os(url, popen_fn=subprocess.Popen)
    return jsonify({"ok": True, "url": url})


def _is_parent_alive(parent_pid: int) -> bool:
    if is_windows():
        try:
            import ctypes

            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, parent_pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(parent_pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def start_parent_watchdog() -> None:
    """Exit cleanly if the native standalone wrapper process terminates unexpectedly."""
    raw_pid = os.environ.get("PRINTGUARD_PARENT_PID", "").strip()
    if not raw_pid:
        return
    try:
        parent_pid = int(raw_pid)
    except ValueError:
        return
    if parent_pid <= 1:
        return

    def _watch() -> None:
        while True:
            time.sleep(2.0)
            if not _is_parent_alive(parent_pid):
                try:
                    HOTFOLDER.stop()
                except Exception:
                    pass
                os._exit(0)

    t = threading.Thread(target=_watch, name="PrintGuardParentWatchdog", daemon=True)
    t.start()


def run_server() -> None:
    port = _current_port()
    start_parent_watchdog()
    HOTFOLDER.start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    run_server()
