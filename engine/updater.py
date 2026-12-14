"""
GitHub Releases Update Checker & Safe .dmg Downloader (PrintGuard Pro).
Checks https://api.github.com/repos/varendrack/pdfguardpro/releases/latest
using Python stdlib only, caches results, and downloads verified .dmg assets.
"""
from __future__ import annotations

import json
import platform
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

from . import GITHUB_REPO, __version__
from .platform_utils import open_path_in_os


def parse_version(raw: str) -> Tuple[Tuple[int, ...], bool]:
    """
    Parse a version string (e.g. 'v1.2.0', '1.2.0-beta.1') into
    ((major, minor, ...), is_prerelease).
    """
    text = str(raw or "").strip()
    if text.startswith(("v", "V")):
        text = text[1:].strip()
    if not text:
        return ((), False)

    # Split build metadata (+) and prerelease (-)
    core_and_pre = text.split("+", 1)[0]
    if "-" in core_and_pre:
        core_part, pre_part = core_and_pre.split("-", 1)
        is_pre = bool(pre_part.strip())
    else:
        core_part = core_and_pre
        is_pre = False

    nums: list[int] = []
    for seg in core_part.split("."):
        m = re.match(r"^(\d+)", seg.strip())
        if not m:
            break
        nums.append(int(m.group(1)))
    return (tuple(nums), is_pre)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if `latest` represents a strictly newer version than `current`."""
    latest_nums, latest_pre = parse_version(latest)
    curr_nums, curr_pre = parse_version(current)
    if not latest_nums or not curr_nums:
        return False

    max_len = max(len(latest_nums), len(curr_nums))
    l_pad = latest_nums + (0,) * (max_len - len(latest_nums))
    c_pad = curr_nums + (0,) * (max_len - len(curr_nums))
    if l_pad != c_pad:
        return l_pad > c_pad
    # Same numeric core: final release is newer than prerelease
    return curr_pre and not latest_pre


def is_trusted_github_url(url: str, github_repo: str = GITHUB_REPO) -> bool:
    """Allow only HTTPS URLs hosted on GitHub release domains for `github_repo`."""
    if not url or not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host == "github.com":
        prefix = f"/{github_repo.strip('/').lower()}/"
        return parsed.path.lower().startswith(prefix)
    return host in ("objects.githubusercontent.com", "release-assets.githubusercontent.com")


def _build_ssl_context() -> ssl.SSLContext:
    """Return a verified SSL context (using system/certifi CA bundle if available)."""
    try:
        return ssl.create_default_context()
    except Exception:
        try:
            import certifi  # type: ignore

            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return ssl.create_default_context()


def _default_fetch_json(url: str, timeout: int = 8) -> Tuple[int, Dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"PrintGuardPro/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return (int(resp.status), json.loads(body))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return (404, {})
        raise RuntimeError(f"Erreur GitHub HTTP {exc.code}") from exc


def _default_download_file(url: str, dest: Path, timeout: int = 120) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"PrintGuardPro/{__version__}"},
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
        with open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                fh.write(chunk)
    tmp.replace(dest)
    return dest


def _default_open_path(path: Path) -> bool:
    return open_path_in_os(path, popen_fn=subprocess.Popen)


class UpdateManager:
    """Thread-safe manager checking GitHub Releases and downloading `.dmg` installers."""

    def __init__(
        self,
        current_version: str = __version__,
        github_repo: str = GITHUB_REPO,
        cache_path: Optional[Path] = None,
        downloads_dir: Optional[Path] = None,
        cache_ttl_sec: int = 3600,
        fetch_json_fn: Optional[Callable[[str, int], Tuple[int, Dict[str, Any]]]] = None,
        download_file_fn: Optional[Callable[[str, Path, int], Path]] = None,
        open_path_fn: Optional[Callable[[Path], bool]] = None,
        prefer_standalone: bool = False,
        target_platform: Optional[str] = None,
    ) -> None:
        self.current_version = str(current_version)
        self.github_repo = str(github_repo).strip("/")
        self.cache_path = Path(cache_path) if cache_path else None
        self.downloads_dir = Path(downloads_dir) if downloads_dir else (Path.home() / "Downloads")
        self.cache_ttl_sec = int(cache_ttl_sec)
        self.prefer_standalone = bool(prefer_standalone)
        self.target_platform = (
            str(target_platform).strip().lower()
            if target_platform
            else ("windows" if sys.platform == "win32" else "macos")
        )
        self._fetch_json_fn = fetch_json_fn or _default_fetch_json
        self._download_file_fn = download_file_fn or _default_download_file
        self._open_path_fn = open_path_fn or _default_open_path
        self._lock = threading.Lock()
        self._cache: Optional[Dict[str, Any]] = self._load_cache()

    @property
    def releases_page_url(self) -> str:
        return f"https://github.com/{self.github_repo}/releases"

    @property
    def latest_api_url(self) -> str:
        return f"https://api.github.com/repos/{self.github_repo}/releases/latest"

    def _load_cache(self) -> Optional[Dict[str, Any]]:
        if not self.cache_path or not self.cache_path.exists():
            return None
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return None

    def _save_cache(self, data: Dict[str, Any]) -> None:
        self._cache = dict(data)
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def check_for_updates(self, force: bool = False) -> Dict[str, Any]:
        with self._lock:
            cached = dict(self._cache) if self._cache else None

        now = time.time()
        if (
            not force
            and cached
            and cached.get("current_version") == self.current_version
            and cached.get("github_repo") == self.github_repo
            and bool(cached.get("prefer_standalone", False)) == self.prefer_standalone
            and cached.get("target_platform", "macos") == self.target_platform
            and cached.get("status") in ("update_available", "up_to_date", "no_release")
            and (now - float(cached.get("checked_at", 0))) < self.cache_ttl_sec
        ):
            cached["from_cache"] = True
            return cached

        try:
            status_code, payload = self._fetch_json_fn(self.latest_api_url, 8)
            if status_code == 404:
                result = {
                    "ok": True,
                    "status": "no_release",
                    "update_available": False,
                    "current_version": self.current_version,
                    "latest_version": None,
                    "release_name": None,
                    "release_notes": "",
                    "release_url": self.releases_page_url,
                    "published_at": None,
                    "dmg_name": None,
                    "dmg_download_url": None,
                    "dmg_size_bytes": None,
                    "github_repo": self.github_repo,
                    "checked_at": now,
                    "from_cache": False,
                    "message": "Aucune release publiée sur GitHub pour le moment.",
                    "error": None,
                }
                with self._lock:
                    self._save_cache(result)
                return dict(result)

            raw_tag = str(payload.get("tag_name") or "").strip()
            latest_ver = raw_tag[1:].strip() if raw_tag.startswith(("v", "V")) else raw_tag
            release_url = str(payload.get("html_url") or self.releases_page_url)
            if not is_trusted_github_url(release_url, self.github_repo):
                release_url = self.releases_page_url

            selected_asset: Optional[Dict[str, Any]] = None
            if self.target_platform == "windows":
                win_candidates = []
                for asset in payload.get("assets") or []:
                    name = str(asset.get("name") or "")
                    dl_url = str(asset.get("browser_download_url") or "")
                    lower = name.lower()
                    if (lower.endswith(".exe") or lower.endswith(".zip")) and is_trusted_github_url(
                        dl_url, self.github_repo
                    ):
                        win_candidates.append(asset)
                if win_candidates:
                    selected_asset = (
                        next(
                            (
                                a
                                for a in win_candidates
                                if a.get("name", "").lower().endswith(".exe")
                                and ("setup" in a.get("name", "").lower() or "win" in a.get("name", "").lower())
                            ),
                            None,
                        )
                        or next(
                            (
                                a
                                for a in win_candidates
                                if a.get("name", "").lower().endswith(".zip")
                                and "win" in a.get("name", "").lower()
                            ),
                            None,
                        )
                        or win_candidates[0]
                    )
            else:
                dmg_candidates = []
                for asset in payload.get("assets") or []:
                    name = str(asset.get("name") or "")
                    dl_url = str(asset.get("browser_download_url") or "")
                    if name.lower().endswith(".dmg") and is_trusted_github_url(dl_url, self.github_repo):
                        dmg_candidates.append(asset)

                if dmg_candidates:
                    if self.prefer_standalone:
                        standalone_dmgs = [
                            a for a in dmg_candidates if "standalone" in str(a.get("name") or "").lower()
                        ]
                        if standalone_dmgs:
                            machine = platform.machine().lower()
                            is_arm = machine in ("arm64", "aarch64")
                            arch_tokens = ("arm64", "aarch64") if is_arm else ("x86_64", "intel", "amd64")
                            other_tokens = ("x86_64", "intel", "amd64") if is_arm else ("arm64", "aarch64")
                            selected_asset = (
                                next(
                                    (
                                        a
                                        for a in standalone_dmgs
                                        if any(tok in str(a.get("name") or "").lower() for tok in arch_tokens)
                                    ),
                                    None,
                                )
                                or next(
                                    (
                                        a
                                        for a in standalone_dmgs
                                        if not any(tok in str(a.get("name") or "").lower() for tok in other_tokens)
                                    ),
                                    None,
                                )
                                or standalone_dmgs[0]
                            )
                        else:
                            selected_asset = dmg_candidates[0]
                    else:
                        selected_asset = next(
                            (a for a in dmg_candidates if "standalone" not in str(a.get("name") or "").lower()),
                            dmg_candidates[0],
                        )

            update_avail = is_newer_version(raw_tag, self.current_version)
            result = {
                "ok": True,
                "status": "update_available" if update_avail else "up_to_date",
                "update_available": update_avail,
                "prefer_standalone": self.prefer_standalone,
                "target_platform": self.target_platform,
                "current_version": self.current_version,
                "latest_version": latest_ver or raw_tag or None,
                "latest_tag": raw_tag or None,
                "release_name": str(payload.get("name") or raw_tag or ""),
                "release_notes": str(payload.get("body") or ""),
                "release_url": release_url,
                "published_at": payload.get("published_at"),
                "dmg_name": str(selected_asset.get("name")) if selected_asset else None,
                "dmg_download_url": str(selected_asset.get("browser_download_url")) if selected_asset else None,
                "dmg_size_bytes": selected_asset.get("size") if selected_asset else None,
                "asset_name": str(selected_asset.get("name")) if selected_asset else None,
                "asset_download_url": str(selected_asset.get("browser_download_url")) if selected_asset else None,
                "github_repo": self.github_repo,
                "checked_at": now,
                "from_cache": False,
                "message": (
                    f"Nouvelle version v{latest_ver or raw_tag} disponible sur GitHub."
                    if update_avail
                    else f"Vous utilisez déjà la dernière version (v{self.current_version})."
                ),
                "error": None,
            }
            with self._lock:
                self._save_cache(result)
            return dict(result)
        except Exception as exc:
            return {
                "ok": False,
                "status": "error",
                "update_available": False,
                "current_version": self.current_version,
                "latest_version": None,
                "release_name": None,
                "release_notes": "",
                "release_url": self.releases_page_url,
                "published_at": None,
                "dmg_name": None,
                "dmg_download_url": None,
                "dmg_size_bytes": None,
                "github_repo": self.github_repo,
                "checked_at": now,
                "from_cache": False,
                "message": "Impossible de vérifier les mises à jour sur GitHub.",
                "error": str(exc),
            }

    def download_and_open_dmg(self, open_after: bool = True) -> Dict[str, Any]:
        with self._lock:
            cached = dict(self._cache) if self._cache else None

        info = cached if (cached and cached.get("dmg_download_url")) else self.check_for_updates(force=True)
        dl_url = info.get("dmg_download_url")
        default_ext = ".exe" if self.target_platform == "windows" else ".dmg"
        dmg_name = info.get("dmg_name") or f"PrintGuardPro-{info.get('latest_version') or 'latest'}{default_ext}"
        if not dl_url:
            raise ValueError("Aucun installeur compatible disponible dans la dernière release GitHub.")
        if not is_trusted_github_url(dl_url, self.github_repo):
            raise ValueError("URL de téléchargement GitHub non autorisée.")

        safe_name = Path(str(dmg_name)).name
        if not safe_name.lower().endswith((".dmg", ".exe", ".zip")):
            safe_name += default_ext

        dest = self.downloads_dir / safe_name
        downloaded = Path(self._download_file_fn(dl_url, dest, 120))
        opened = False
        if open_after:
            opened = bool(self._open_path_fn(downloaded))

        note = (
            "Exécutez l'installeur Windows téléchargé (ou extrayez l'archive ZIP) pour mettre à jour PrintGuard Pro."
            if self.target_platform == "windows"
            else "Double-cliquez sur install.command puis set_pin.command pour initialiser le code PIN après la mise à jour."
        )
        return {
            "ok": True,
            "dmg_path": str(downloaded),
            "dmg_name": safe_name,
            "opened": opened,
            "version": info.get("latest_version"),
            "note": note,
        }
