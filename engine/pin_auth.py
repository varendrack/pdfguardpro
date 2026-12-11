"""
PrintGuard Pro — Hardware-bound PIN activation & anti-bruteforce protection.
Uses PBKDF2-HMAC-SHA256 for PIN verification and HMAC-SHA256 bound to the
macOS IOPlatformUUID for first-use per-Mac activation.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PBKDF2_ITERATIONS = 200_000
MAX_FAILED_ATTEMPTS = 5
BASE_LOCKOUT_SECONDS = 30


def get_machine_uuid() -> str:
    """Return the hardware machine UUID (macOS IOPlatformUUID or Windows MachineGuid)."""
    if sys.platform == "win32":
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                if val and str(val).strip():
                    return str(val).strip()
        except Exception:
            pass
        try:
            res = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-ItemProperty -Path 'HKLM:\\SOFTWARE\\Microsoft\\Cryptography' -Name MachineGuid).MachineGuid",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except Exception:
            pass
        return str(uuid.getnode())

    try:
        res = subprocess.run(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout:
            m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', res.stdout)
            if m:
                return m.group(1).strip()
    except Exception:
        pass
    return str(uuid.getnode())


def hash_pin(pin: str, salt_hex: Optional[str] = None) -> Dict[str, Any]:
    """Derive a PBKDF2-HMAC-SHA256 hash dictionary for `pin`."""
    if not (4 <= len(pin) <= 32):
        raise ValueError("Le code PIN doit contenir entre 4 et 32 caractères.")
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return {
        "algorithm": "pbkdf2_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": salt.hex(),
        "pin_hash": dk.hex(),
    }


def save_pin_config(config_path: Path, pin: str) -> Dict[str, Any]:
    """Hash `pin` and persist `pin_config.json` with strict 0600 permissions."""
    cfg = hash_pin(pin)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    try:
        os.chmod(config_path, 0o600)
    except OSError:
        pass
    return cfg


def load_pin_config(config_path: Path) -> Optional[Dict[str, Any]]:
    """Load `pin_config.json` if present and valid."""
    if not config_path.exists():
        return None
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        if data.get("salt") and data.get("pin_hash"):
            return data
    except Exception:
        return None
    return None


class PinAuthManager:
    """Thread-safe manager for per-Mac PIN activation and progressive anti-bruteforce."""

    def __init__(
        self,
        pin_config_path: Path,
        activation_path: Path,
        machine_uuid_fn: Callable[[], str] = get_machine_uuid,
        fallback_pin_config_paths: Optional[List[Path]] = None,
    ) -> None:
        self.pin_config_path = Path(pin_config_path)
        self.activation_path = Path(activation_path)
        self.machine_uuid_fn = machine_uuid_fn
        self.fallback_pin_config_paths = [Path(p) for p in (fallback_pin_config_paths or [])]
        self._lock = threading.Lock()
        self._failed_attempts = 0
        self._lockout_until = 0.0

    def _load_effective_pin_config(self) -> Optional[Dict[str, Any]]:
        """Load the primary PIN config or the first valid fallback PIN config."""
        for candidate in [self.pin_config_path, *self.fallback_pin_config_paths]:
            cfg = load_pin_config(candidate)
            if cfg is not None:
                return cfg
        return None

    @staticmethod
    def _compute_activation_token(machine_uuid: str, pin_hash: str, salt: str) -> str:
        msg = f"{machine_uuid}:{salt}:PrintGuardPro-v1".encode("utf-8")
        return hmac.new(bytes.fromhex(pin_hash), msg, hashlib.sha256).hexdigest()

    def is_pin_configured(self) -> bool:
        return self._load_effective_pin_config() is not None

    def is_activated(self) -> bool:
        cfg = self._load_effective_pin_config()
        if not cfg or not self.activation_path.exists():
            return False
        try:
            act = json.loads(self.activation_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        machine_uuid = self.machine_uuid_fn()
        expected = self._compute_activation_token(machine_uuid, cfg["pin_hash"], cfg["salt"])
        stored_uuid = str(act.get("machine_uuid", ""))
        stored_token = str(act.get("token", ""))
        return hmac.compare_digest(stored_uuid, machine_uuid) and hmac.compare_digest(stored_token, expected)

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            cooldown = max(0, int(round(self._lockout_until - now)))
            configured = self.is_pin_configured()
            activated = self.is_activated() if configured else False
            return {
                "pin_configured": configured,
                "activated": activated,
                "locked": not activated,
                "cooldown_seconds": cooldown,
                "failed_attempts": self._failed_attempts,
            }

    def unlock(self, pin: str) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            if now < self._lockout_until:
                remaining = max(1, int(round(self._lockout_until - now)))
                return {
                    "ok": False,
                    "locked": True,
                    "pin_configured": self.is_pin_configured(),
                    "cooldown_seconds": remaining,
                    "status_code": 429,
                    "error": f"Trop de tentatives. Réessayez dans {remaining} s.",
                }

            cfg = self._load_effective_pin_config()
            if not cfg:
                return {
                    "ok": False,
                    "locked": True,
                    "pin_configured": False,
                    "cooldown_seconds": 0,
                    "status_code": 401,
                    "error": "Aucun code PIN configuré. Lancez set_pin.command pour définir votre PIN.",
                }

            if not isinstance(pin, str) or not (4 <= len(pin) <= 32):
                self._failed_attempts += 1
                return self._failure_response()

            derived = hashlib.pbkdf2_hmac(
                "sha256",
                pin.encode("utf-8"),
                bytes.fromhex(cfg["salt"]),
                int(cfg.get("iterations", PBKDF2_ITERATIONS)),
            ).hex()

            if not hmac.compare_digest(derived, cfg["pin_hash"]):
                self._failed_attempts += 1
                return self._failure_response()

            # Success: bind activation token to this Mac's hardware UUID
            self._failed_attempts = 0
            self._lockout_until = 0.0
            self._write_activation_file(cfg)
            return {
                "ok": True,
                "activated": True,
                "locked": False,
                "pin_configured": True,
                "cooldown_seconds": 0,
                "status_code": 200,
            }

    def _write_activation_file(self, cfg: Dict[str, Any]) -> None:
        machine_uuid = self.machine_uuid_fn()
        token = self._compute_activation_token(machine_uuid, cfg["pin_hash"], cfg["salt"])
        self.activation_path.parent.mkdir(parents=True, exist_ok=True)
        self.activation_path.write_text(
            json.dumps(
                {
                    "machine_uuid": machine_uuid,
                    "token": token,
                    "activated_at": int(time.time()),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        try:
            os.chmod(self.activation_path, 0o600)
        except OSError:
            pass

    def setup_initial_pin(self, pin: str) -> Dict[str, Any]:
        """Configure the initial PIN once when none exists yet, and activate this Mac."""
        with self._lock:
            if self.is_pin_configured():
                return {
                    "ok": False,
                    "locked": not self.is_activated(),
                    "pin_configured": True,
                    "status_code": 403,
                    "error": "Un code PIN est déjà configuré. Utilisez set_pin.command pour le modifier.",
                }
            if not isinstance(pin, str) or not (4 <= len(pin) <= 32):
                return {
                    "ok": False,
                    "locked": True,
                    "pin_configured": False,
                    "status_code": 400,
                    "error": "Le code PIN doit contenir entre 4 et 32 caractères.",
                }
            cfg = save_pin_config(self.pin_config_path, pin)
            self._failed_attempts = 0
            self._lockout_until = 0.0
            self._write_activation_file(cfg)
            return {
                "ok": True,
                "activated": True,
                "locked": False,
                "pin_configured": True,
                "cooldown_seconds": 0,
                "status_code": 200,
            }

    def _failure_response(self) -> Dict[str, Any]:
        cooldown = 0
        if self._failed_attempts >= MAX_FAILED_ATTEMPTS and self._failed_attempts % MAX_FAILED_ATTEMPTS == 0:
            exponent = (self._failed_attempts // MAX_FAILED_ATTEMPTS) - 1
            cooldown = BASE_LOCKOUT_SECONDS * (2 ** min(exponent, 5))
            self._lockout_until = time.time() + cooldown
            return {
                "ok": False,
                "locked": True,
                "pin_configured": True,
                "cooldown_seconds": cooldown,
                "status_code": 429,
                "error": f"Code PIN incorrect. Verrouillage temporaire de {cooldown} s.",
            }
        return {
            "ok": False,
            "locked": True,
            "pin_configured": True,
            "cooldown_seconds": 0,
            "status_code": 401,
            "error": "Code PIN incorrect.",
        }

    def lock(self) -> None:
        with self._lock:
            if self.activation_path.exists():
                self.activation_path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="PrintGuard Pro PIN configurator")
    parser.add_argument("--set-pin-stdin", type=Path, help="Read PIN from stdin and save to config path")
    args = parser.parse_args()
    if args.set_pin_stdin:
        pin = sys.stdin.readline().rstrip("\r\n")
        save_pin_config(args.set_pin_stdin, pin)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
