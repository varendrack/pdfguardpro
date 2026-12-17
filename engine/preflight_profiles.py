"""
Built-in and custom Preflight Profiles (PrintGuard Pro).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

BUILTIN_PROFILES: Dict[str, Dict[str, Any]] = {
    "offset_cmyk_300": {
        "id": "offset_cmyk_300",
        "name": "Offset / Imprimerie CMJN (Standard)",
        "description": "Contrôle strict pour impression offset : CMJN, 300 DPI min, fond perdu 3 mm, polices incorporées, TAC ≤ 300%.",
        "rules": {
            "require_trimbox": True,
            "require_bleedbox": True,
            "min_bleed_mm": 3.0,
            "min_image_dpi_color": 300,
            "warn_image_dpi_color": 250,
            "min_image_dpi_1bit": 600,
            "allow_rgb": False,
            "allow_lab": False,
            "allow_spot_colors": True,
            "max_spot_colors": 4,
            "require_fonts_embedded": True,
            "allow_type3_fonts": False,
            "min_text_pt": 5.0,
            "flag_rich_black_small_text": True,
            "rich_black_max_pt": 14.0,
            "max_tac_percent": 300.0,
            "allow_transparency": True,
            "check_hairlines": True,
            "min_stroke_pt": 0.25,
            "check_white_overprint": True,
            "check_black_overprint": True,
            "safe_margin_mm": 3.0,
            "check_barcodes": True,
            "require_pdfx": False,
        },
    },
    "pdfx_1a": {
        "id": "pdfx_1a",
        "name": "PDF/X-1a:2001 Strict",
        "description": "Norme PDF/X-1a : uniquement CMJN / Tons directs, aucune transparence, OutputIntent requis, 300 DPI.",
        "rules": {
            "require_trimbox": True,
            "require_bleedbox": True,
            "min_bleed_mm": 3.0,
            "min_image_dpi_color": 300,
            "warn_image_dpi_color": 250,
            "min_image_dpi_1bit": 600,
            "allow_rgb": False,
            "allow_lab": False,
            "allow_spot_colors": True,
            "max_spot_colors": 4,
            "require_fonts_embedded": True,
            "allow_type3_fonts": False,
            "min_text_pt": 5.0,
            "flag_rich_black_small_text": True,
            "rich_black_max_pt": 14.0,
            "max_tac_percent": 300.0,
            "allow_transparency": False,
            "check_hairlines": True,
            "min_stroke_pt": 0.25,
            "check_white_overprint": True,
            "check_black_overprint": True,
            "safe_margin_mm": 3.0,
            "check_barcodes": True,
            "require_pdfx": True,
        },
    },
    "pdfx_4": {
        "id": "pdfx_4",
        "name": "PDF/X-4:2010 (Transparences autorisées)",
        "description": "Norme PDF/X-4 moderne : CMJN/ICC/Tons directs, transparences natives autorisées, OutputIntent recommandé.",
        "rules": {
            "require_trimbox": True,
            "require_bleedbox": True,
            "min_bleed_mm": 3.0,
            "min_image_dpi_color": 300,
            "warn_image_dpi_color": 220,
            "min_image_dpi_1bit": 600,
            "allow_rgb": False,
            "allow_lab": True,
            "allow_spot_colors": True,
            "max_spot_colors": 6,
            "require_fonts_embedded": True,
            "allow_type3_fonts": False,
            "min_text_pt": 4.5,
            "flag_rich_black_small_text": True,
            "rich_black_max_pt": 12.0,
            "max_tac_percent": 320.0,
            "allow_transparency": True,
            "check_hairlines": True,
            "min_stroke_pt": 0.2,
            "check_white_overprint": True,
            "check_black_overprint": True,
            "safe_margin_mm": 3.0,
            "check_barcodes": True,
            "require_pdfx": True,
        },
    },
    "large_format": {
        "id": "large_format",
        "name": "Grand Format / Signalétique (150 DPI)",
        "description": "Optimisé bâches, roll-up, PLV : 150 DPI mini, fond perdu 5 mm, tons directs autorisés.",
        "rules": {
            "require_trimbox": True,
            "require_bleedbox": True,
            "min_bleed_mm": 5.0,
            "min_image_dpi_color": 150,
            "warn_image_dpi_color": 120,
            "min_image_dpi_1bit": 300,
            "allow_rgb": True,
            "allow_lab": True,
            "allow_spot_colors": True,
            "max_spot_colors": 8,
            "require_fonts_embedded": True,
            "allow_type3_fonts": False,
            "min_text_pt": 6.0,
            "flag_rich_black_small_text": False,
            "rich_black_max_pt": 12.0,
            "max_tac_percent": 320.0,
            "allow_transparency": True,
            "check_hairlines": True,
            "min_stroke_pt": 0.5,
            "check_white_overprint": True,
            "check_black_overprint": False,
            "safe_margin_mm": 5.0,
            "check_barcodes": True,
            "require_pdfx": False,
        },
    },
    "digital_web": {
        "id": "digital_web",
        "name": "Numérique / Écran RVB",
        "description": "Contrôle rapide pour diffusion web : polices incorporées, 96 DPI min, RVB autorisé.",
        "rules": {
            "require_trimbox": False,
            "require_bleedbox": False,
            "min_bleed_mm": 0.0,
            "min_image_dpi_color": 96,
            "warn_image_dpi_color": 72,
            "min_image_dpi_1bit": 150,
            "allow_rgb": True,
            "allow_lab": True,
            "allow_spot_colors": True,
            "max_spot_colors": 99,
            "require_fonts_embedded": True,
            "allow_type3_fonts": False,
            "min_text_pt": 4.0,
            "flag_rich_black_small_text": False,
            "rich_black_max_pt": 12.0,
            "max_tac_percent": 400.0,
            "allow_transparency": True,
            "check_hairlines": False,
            "min_stroke_pt": 0.1,
            "check_white_overprint": False,
            "check_black_overprint": False,
            "safe_margin_mm": 0.0,
            "check_barcodes": False,
            "require_pdfx": False,
        },
    },
}


def load_profiles(custom_dir: Path | None = None) -> Dict[str, Dict[str, Any]]:
    """Return built-in profiles merged with any custom JSON profiles."""
    profiles = {k: json.loads(json.dumps(v)) for k, v in BUILTIN_PROFILES.items()}
    if custom_dir and custom_dir.exists():
        for file in sorted(custom_dir.glob("*.json")):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                pid = data.get("id") or file.stem
                data["id"] = pid
                data["custom"] = True
                profiles[pid] = data
            except Exception:
                continue
    return profiles


def save_custom_profile(custom_dir: Path, profile: Dict[str, Any]) -> Dict[str, Any]:
    """Persist a custom preflight profile to disk."""
    custom_dir.mkdir(parents=True, exist_ok=True)
    pid = profile.get("id") or "custom_profile"
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in pid)
    profile = {**profile, "id": safe_id, "custom": True}
    target = custom_dir / f"{safe_id}.json"
    target.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
    return profile
