"""
ISO 12647-2:2013 Color Profiles & ICC Conversion Engine (FOGRA51 / FOGRA52) for PrintGuard Pro.
- FOGRA51: PSO Coated v3 (Papier couché, TAC ≤ 300%)
- FOGRA52: PSO Uncoated v3 (Papier offset / non couché, TAC ≤ 300%)
"""
from __future__ import annotations

import io
import os
import sys
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import fitz
import numpy as np
from PIL import Image, ImageCms

from .platform_utils import get_data_dir

COLOR_PROFILES: Dict[str, Dict[str, Any]] = {
    "FOGRA51": {
        "id": "FOGRA51",
        "name": "PSO Coated v3 (FOGRA51)",
        "paper_label": "Papier couché",
        "output_condition": "PSO Coated v3 (FOGRA51) - Papier couche",
        "output_condition_identifier": "FOGRA51",
        "registry_name": "http://www.color.org",
        "max_tac": 300.0,
        "icc_filenames": ("PSOcoated_v3.icc", "PSO_Coated_v3.icc", "FOGRA51.icc"),
    },
    "FOGRA52": {
        "id": "FOGRA52",
        "name": "PSO Uncoated v3 (FOGRA52)",
        "paper_label": "Papier offset / non couché",
        "output_condition": "PSO Uncoated v3 (FOGRA52) - Papier offset non couche",
        "output_condition_identifier": "FOGRA52",
        "registry_name": "http://www.color.org",
        "max_tac": 300.0,
        "icc_filenames": ("PSOuncoated_v3_FOGRA52.icc", "PSO_Uncoated_v3_FOGRA52.icc", "FOGRA52.icc"),
    },
}

_ALIASES: Dict[str, str] = {
    "fogra51": "FOGRA51",
    "pso_coated_v3": "FOGRA51",
    "psocoated_v3": "FOGRA51",
    "coated": "FOGRA51",
    "papier_couche": "FOGRA51",
    "couche": "FOGRA51",
    "fogra52": "FOGRA52",
    "pso_uncoated_v3": "FOGRA52",
    "psouncoated_v3": "FOGRA52",
    "uncoated": "FOGRA52",
    "offset": "FOGRA52",
    "papier_offset": "FOGRA52",
    "non_couche": "FOGRA52",
}

def _get_icc_search_dirs() -> Tuple[Path, ...]:
    """Return ICC profile search directories for macOS, Windows, and PyInstaller bundles."""
    dirs: List[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        dirs.append(Path(getattr(sys, "_MEIPASS")) / "engine" / "icc_profiles")
    dirs.extend(
        [
            Path(__file__).resolve().parent / "icc_profiles",
            get_data_dir() / "icc_profiles",
        ]
    )
    if sys.platform == "win32":
        win_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        common_pf = os.environ.get("CommonProgramFiles", r"C:\Program Files\Common Files")
        common_pf86 = os.environ.get("CommonProgramFiles(x86)", r"C:\Program Files (x86)\Common Files")
        dirs.extend(
            [
                win_root / "System32" / "spool" / "drivers" / "color",
                Path(common_pf) / "Adobe" / "Color" / "Profiles" / "Recommended",
                Path(common_pf) / "Adobe" / "Color" / "Profiles",
                Path(common_pf86) / "Adobe" / "Color" / "Profiles" / "Recommended",
            ]
        )
    else:
        dirs.extend(
            [
                Path.home() / "Library" / "ColorSync" / "Profiles",
                Path("/Library/ColorSync/Profiles"),
                Path("/Library/Application Support/Adobe/Color/Profiles/Recommended"),
                Path("/Library/Application Support/Adobe/Color/Profiles"),
                Path("/System/Library/ColorSync/Profiles"),
            ]
        )
    return tuple(dirs)


_ICC_SEARCH_DIRS = _get_icc_search_dirs()

_TRANSFORM_LOCK = threading.Lock()
_RGB_TO_CMYK_TRANSFORMS: Dict[str, ImageCms.ImageCmsTransform] = {}
_CMYK_TO_CMYK_TRANSFORMS: Dict[Tuple[str, str], ImageCms.ImageCmsTransform] = {}


def normalize_profile_id(profile_id: str) -> str:
    """Normalize a user/API profile identifier to 'FOGRA51' or 'FOGRA52'."""
    key = str(profile_id or "").strip().lower().replace("-", "_").replace(" ", "_")
    if key in _ALIASES:
        return _ALIASES[key]
    upper = str(profile_id or "").strip().upper()
    if upper in COLOR_PROFILES:
        return upper
    raise ValueError(f"Profil colorimétrique inconnu : {profile_id!r} (attendu : FOGRA51 ou FOGRA52).")


def find_icc_profile_path(profile_id: str) -> Optional[Path]:
    """Locate a readable `.icc` file for FOGRA51 or FOGRA52 on the host."""
    pid = normalize_profile_id(profile_id)
    candidates = COLOR_PROFILES[pid]["icc_filenames"]
    for directory in _get_icc_search_dirs():
        if not directory.exists():
            continue
        for fname in candidates:
            candidate = directory / fname
            if candidate.is_file() and os.access(candidate, os.R_OK):
                return candidate
    return None


def _find_generic_cmyk_profile_path() -> Optional[Path]:
    """Locate a readable fallback CMYK ICC profile for untagged CMYK images."""
    for directory in _get_icc_search_dirs():
        if not directory.exists():
            continue
        for fname in ("Generic CMYK Profile.icc", "ISOcoated_v2_300_eci.icc", "CoatedFOGRA39.icc", "PSOcoated_v3.icc"):
            candidate = directory / fname
            if candidate.is_file() and os.access(candidate, os.R_OK):
                return candidate
    return None


def _clamp_cmyk_pil_tac(pil_cmyk: Image.Image, max_tac: float = 300.0) -> Image.Image:
    """Ensure every pixel in a PIL CMYK image obeys `C+M+Y+K <= max_tac`."""
    arr = np.asarray(pil_cmyk, dtype=np.float32).copy()
    pct = arr * (100.0 / 255.0)
    total = pct.sum(axis=2)
    mask = total > max_tac
    if not np.any(mask):
        return pil_cmyk

    k_pct = pct[:, :, 3]
    cmy_sum = pct[:, :, :3].sum(axis=2)
    allowed_cmy = np.maximum(0.0, max_tac - k_pct)
    ratio = np.ones_like(total)
    valid = mask & (cmy_sum > 0.01)
    ratio[valid] = np.minimum(1.0, allowed_cmy[valid] / cmy_sum[valid])
    for ch in range(3):
        pct[:, :, ch] *= ratio
    over_k = pct.sum(axis=2) > max_tac
    if np.any(over_k):
        scale_all = max_tac / pct.sum(axis=2)
        for ch in range(4):
            pct[:, :, ch] = np.where(over_k, pct[:, :, ch] * scale_all, pct[:, :, ch])
    out_arr = np.clip(pct * (255.0 / 100.0), 0, 255).astype(np.uint8)
    return Image.frombytes(
        "CMYK",
        (out_arr.shape[1], out_arr.shape[0]),
        np.ascontiguousarray(out_arr, dtype=np.uint8).tobytes(),
    )


def _get_rgb_to_cmyk_transform(profile_id: str) -> Optional[ImageCms.ImageCmsTransform]:
    pid = normalize_profile_id(profile_id)
    with _TRANSFORM_LOCK:
        if pid in _RGB_TO_CMYK_TRANSFORMS:
            return _RGB_TO_CMYK_TRANSFORMS[pid]
        icc_path = find_icc_profile_path(pid)
        if not icc_path:
            return None
        srgb = ImageCms.createProfile("sRGB")
        target = ImageCms.getOpenProfile(str(icc_path))
        flags = getattr(ImageCms, "Flags", None)
        bpc_flag = getattr(flags, "BLACKPOINTCOMPENSATION", 0) if flags else 0
        tr = ImageCms.buildTransform(
            srgb,
            target,
            "RGB",
            "CMYK",
            renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
            flags=bpc_flag,
        )
        _RGB_TO_CMYK_TRANSFORMS[pid] = tr
        return tr


def _fallback_rgb_to_cmyk_tuple(r: float, g: float, b: float, profile_id: Optional[str] = None) -> Tuple[float, float, float, float]:
    """Calibrated GCR RGB (0..1) -> CMYK (0..1) fallback when no ICC file is present."""
    r = max(0.0, min(1.0, r))
    g = max(0.0, min(1.0, g))
    b = max(0.0, min(1.0, b))
    if abs(r - g) < 0.02 and abs(g - b) < 0.02:
        k = 1.0 - (r + g + b) / 3.0
        return (0.0, 0.0, 0.0, round(k, 4))

    c = 1.0 - r
    m = 1.0 - g
    y = 1.0 - b
    k = min(c, m, y)
    if k >= 0.999:
        return (0.0, 0.0, 0.0, 1.0)

    # FOGRA52 (uncoated) uses stronger GCR & slightly softer chroma than FOGRA51 (coated)
    gcr_factor = 0.70
    max_tac_ratio = 3.0
    if profile_id == "FOGRA51":
        gcr_factor = 0.72
    elif profile_id == "FOGRA52":
        gcr_factor = 0.80

    gcr_k = k * gcr_factor
    denom = 1.0 - gcr_k
    c_out = max(0.0, min(1.0, (c - gcr_k) / denom))
    m_out = max(0.0, min(1.0, (m - gcr_k) / denom))
    y_out = max(0.0, min(1.0, (y - gcr_k) / denom))

    total = c_out + m_out + y_out + gcr_k
    if total > max_tac_ratio:
        cmy = c_out + m_out + y_out
        if cmy > 0.001:
            scale = max(0.0, (max_tac_ratio - gcr_k) / cmy)
            c_out *= scale
            m_out *= scale
            y_out *= scale

    return (round(c_out, 4), round(m_out, 4), round(y_out, 4), round(gcr_k, 4))


@lru_cache(maxsize=4096)
def _cached_icc_rgb_tuple(r8: int, g8: int, b8: int, pid: str) -> Optional[Tuple[float, float, float, float]]:
    tr = _get_rgb_to_cmyk_transform(pid)
    if tr is None:
        return None
    out = ImageCms.applyTransform(Image.new("RGB", (1, 1), (r8, g8, b8)), tr)
    c, m, y, k = out.getpixel((0, 0))
    return (round(c / 255.0, 4), round(m / 255.0, 4), round(y / 255.0, 4), round(k / 255.0, 4))


def rgb_tuple_to_cmyk(
    r: float,
    g: float,
    b: float,
    profile_id: Optional[str] = None,
) -> Tuple[float, float, float, float]:
    """
    Convert RGB (0..1) to CMYK (0..1), optionally targeting FOGRA51 or FOGRA52 ICC.
    Pure neutral grays/blacks stay pure K to preserve sharp typography.
    """
    r = max(0.0, min(1.0, r))
    g = max(0.0, min(1.0, g))
    b = max(0.0, min(1.0, b))
    if abs(r - g) < 0.02 and abs(g - b) < 0.02:
        k = 1.0 - (r + g + b) / 3.0
        return (0.0, 0.0, 0.0, round(k, 4))

    if profile_id:
        pid = normalize_profile_id(profile_id)
        r8 = int(round(r * 255))
        g8 = int(round(g * 255))
        b8 = int(round(b * 255))
        res = _cached_icc_rgb_tuple(r8, g8, b8, pid)
        if res is not None:
            return res
        return _fallback_rgb_to_cmyk_tuple(r, g, b, profile_id=pid)

    return _fallback_rgb_to_cmyk_tuple(r, g, b, profile_id=None)


def convert_pil_rgb_to_cmyk(pil_rgb: Image.Image, profile_id: str) -> Tuple[Image.Image, bool]:
    """Convert an RGB PIL image to CMYK using FOGRA51/FOGRA52 ICC (with TAC ≤ 300%)."""
    pid = normalize_profile_id(profile_id)
    max_tac = float(COLOR_PROFILES[pid]["max_tac"])
    if pil_rgb.mode != "RGB":
        pil_rgb = pil_rgb.convert("RGB")

    tr = _get_rgb_to_cmyk_transform(pid)
    if tr is not None:
        cmyk = ImageCms.applyTransform(pil_rgb, tr)
        return (_clamp_cmyk_pil_tac(cmyk, max_tac=max_tac), True)

    # Calibrated vectorized fallback when ICC files are unavailable
    arr = np.asarray(pil_rgb, dtype=np.float32) / 255.0
    c = 1.0 - arr[:, :, 0]
    m = 1.0 - arr[:, :, 1]
    y = 1.0 - arr[:, :, 2]
    k_raw = np.minimum(np.minimum(c, m), y)
    gcr_factor = 0.80 if pid == "FOGRA52" else 0.72
    k_out = k_raw * gcr_factor
    denom = np.maximum(1e-4, 1.0 - k_out)
    c_out = np.clip((c - k_out) / denom, 0.0, 1.0)
    m_out = np.clip((m - k_out) / denom, 0.0, 1.0)
    y_out = np.clip((y - k_out) / denom, 0.0, 1.0)
    out = np.stack([c_out, m_out, y_out, k_out], axis=2)
    out_u8 = np.ascontiguousarray(np.clip(out * 255.0, 0, 255).astype(np.uint8))
    cmyk = Image.frombytes("CMYK", (out_u8.shape[1], out_u8.shape[0]), out_u8.tobytes())
    return (_clamp_cmyk_pil_tac(cmyk, max_tac=max_tac), False)


def convert_pil_cmyk_to_profile(
    pil_cmyk: Image.Image,
    target_profile_id: str,
    source_icc_bytes: Optional[bytes] = None,
) -> Tuple[Image.Image, bool]:
    """
    Re-separate an existing CMYK PIL image into FOGRA51 or FOGRA52 via LittleCMS 2
    when source and target ICC profiles are available, always enforcing TAC ≤ 300%.
    """
    pid = normalize_profile_id(target_profile_id)
    max_tac = float(COLOR_PROFILES[pid]["max_tac"])
    if pil_cmyk.mode != "CMYK":
        pil_cmyk = pil_cmyk.convert("CMYK")

    target_path = find_icc_profile_path(pid)
    if not target_path:
        return (_clamp_cmyk_pil_tac(pil_cmyk, max_tac=max_tac), False)

    try:
        src_profile = None
        src_key = ""
        if source_icc_bytes:
            src_profile = ImageCms.ImageCmsProfile(io.BytesIO(source_icc_bytes))
        else:
            src_path = _find_generic_cmyk_profile_path()
            if src_path and src_path.resolve() != target_path.resolve():
                src_key = str(src_path.resolve())
                src_profile = ImageCms.getOpenProfile(str(src_path))
            elif src_path and src_path.resolve() == target_path.resolve():
                # Already on target space: just clamp TAC
                return (_clamp_cmyk_pil_tac(pil_cmyk, max_tac=max_tac), True)

        if src_profile is None:
            return (_clamp_cmyk_pil_tac(pil_cmyk, max_tac=max_tac), False)

        flags = getattr(ImageCms, "Flags", None)
        bpc_flag = getattr(flags, "BLACKPOINTCOMPENSATION", 0) if flags else 0
        if src_key:
            with _TRANSFORM_LOCK:
                tr = _CMYK_TO_CMYK_TRANSFORMS.get((src_key, pid))
                if tr is None:
                    tgt_profile = ImageCms.getOpenProfile(str(target_path))
                    tr = ImageCms.buildTransform(
                        src_profile,
                        tgt_profile,
                        "CMYK",
                        "CMYK",
                        renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
                        flags=bpc_flag,
                    )
                    _CMYK_TO_CMYK_TRANSFORMS[(src_key, pid)] = tr
        else:
            tgt_profile = ImageCms.getOpenProfile(str(target_path))
            tr = ImageCms.buildTransform(
                src_profile,
                tgt_profile,
                "CMYK",
                "CMYK",
                renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
                flags=bpc_flag,
            )

        converted = ImageCms.applyTransform(pil_cmyk, tr)
        return (_clamp_cmyk_pil_tac(converted, max_tac=max_tac), True)
    except Exception:
        return (_clamp_cmyk_pil_tac(pil_cmyk, max_tac=max_tac), False)


def _pdf_escape_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def embed_output_intent(doc: fitz.Document, profile_id: str) -> bool:
    """
    Embed a PDF/X OutputIntent dictionary (and ICC stream when available)
    in the PDF catalog for FOGRA51 or FOGRA52.
    """
    pid = normalize_profile_id(profile_id)
    spec = COLOR_PROFILES[pid]
    icc_path = find_icc_profile_path(pid)

    dest_ref = ""
    if icc_path:
        try:
            icc_bytes = icc_path.read_bytes()
            icc_xref = doc.get_new_xref()
            doc.update_object(icc_xref, "<< /N 4 /Alternate /DeviceCMYK >>")
            doc.update_stream(icc_xref, icc_bytes, compress=True)
            dest_ref = f"/DestOutputProfile {icc_xref} 0 R"
        except Exception:
            dest_ref = ""

    cond = _pdf_escape_str(spec["output_condition"])
    ident = _pdf_escape_str(spec["output_condition_identifier"])
    reg = _pdf_escape_str(spec["registry_name"])

    oi_xref = doc.get_new_xref()
    doc.update_object(
        oi_xref,
        f"<< /Type /OutputIntent /S /GTS_PDFX "
        f"/OutputCondition ({cond}) "
        f"/OutputConditionIdentifier ({ident}) "
        f"/RegistryName ({reg}) "
        f"/Info ({cond}) "
        f"{dest_ref} >>",
    )
    doc.xref_set_key(doc.pdf_catalog(), "OutputIntents", f"[{oi_xref} 0 R]")
    return bool(dest_ref)
