"""
PrintGuard Pro Action Lists Engine.
Supports composable pipelines of automated prepress fixes on PDF files,
always outputting a safe copy (or explicit target) without corrupting originals.
Handles rotated pages, Form XObjects, SMask transparency preservation,
and hidden OCG layer stripping.
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import fitz
import numpy as np
from PIL import Image

from .color_profiles import (
    COLOR_PROFILES,
    convert_pil_cmyk_to_profile,
    convert_pil_rgb_to_cmyk,
    embed_output_intent,
    normalize_profile_id,
    rgb_tuple_to_cmyk,
)
from .pdf_analyzer import MM_TO_PT, page_display_matrix, safe_save_pdf
from .pdf_overprint import apply_black_overprint_to_document

BUILTIN_ACTION_LISTS: Dict[str, Dict[str, Any]] = {
    "prepare_fogra51_coated": {
        "id": "prepare_fogra51_coated",
        "name": "Préparer Papier Couché — FOGRA51 (PSO Coated v3)",
        "description": "Papier couché (ISO 12647-2) : fond perdu 3 mm, traits de coupe (hirondelles), conversion CMJN FOGRA51 (PSO Coated v3), noir texte 100% K en surimpression, TAC ≤ 300%, OutputIntent FOGRA51 et suppression calques masqués.",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0, "margin_mm": 10.0, "only_if_missing": True}},
            {"action": "convert_to_icc_profile", "params": {"profile": "FOGRA51", "convert_rgb": True, "convert_cmyk_images": True, "embed_output_intent": True}},
            {"action": "enforce_black_text", "params": {"threshold": 0.15}},
            {"action": "clamp_tac", "params": {"max_tac": 300.0}},
            {"action": "remove_hidden_layers", "params": {}},
            {"action": "add_crop_marks", "params": {"offset_mm": 3.0, "length_mm": 5.0, "stroke_pt": 0.25, "margin_mm": 2.0, "registration_color": True, "only_if_missing": True}},
        ],
    },
    "prepare_fogra52_uncoated": {
        "id": "prepare_fogra52_uncoated",
        "name": "Préparer Papier Offset / Non couché — FOGRA52 (PSO Uncoated v3)",
        "description": "Papier offset / non couché (ISO 12647-2) : fond perdu 3 mm, traits de coupe (hirondelles), conversion CMJN FOGRA52 (PSO Uncoated v3), noir texte 100% K en surimpression, TAC ≤ 300%, OutputIntent FOGRA52 et suppression calques masqués.",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0, "margin_mm": 10.0, "only_if_missing": True}},
            {"action": "convert_to_icc_profile", "params": {"profile": "FOGRA52", "convert_rgb": True, "convert_cmyk_images": True, "embed_output_intent": True}},
            {"action": "enforce_black_text", "params": {"threshold": 0.15}},
            {"action": "clamp_tac", "params": {"max_tac": 300.0}},
            {"action": "remove_hidden_layers", "params": {}},
            {"action": "add_crop_marks", "params": {"offset_mm": 3.0, "length_mm": 5.0, "stroke_pt": 0.25, "margin_mm": 2.0, "registration_color": True, "only_if_missing": True}},
        ],
    },
    "prepare_offset_print": {
        "id": "prepare_offset_print",
        "name": "Préparer pour Impression Offset (Tout-en-un)",
        "description": "Préserve les traits de coupe et fonds perdus existants (ou génère 3 mm si absents), convertit RVB→CMJN, force le texte noir en 100% K en surimpression.",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0, "margin_mm": 5.0, "only_if_missing": True}},
            {"action": "convert_rgb_to_cmyk", "params": {"convert_images": True, "convert_vectors": True}},
            {"action": "enforce_black_text", "params": {"threshold": 0.15}},
            {"action": "remove_hidden_layers", "params": {}},
        ],
    },
    "add_3mm_bleed_only": {
        "id": "add_3mm_bleed_only",
        "name": "Ajouter fond perdu 3 mm (Miroir bords)",
        "description": "Ajoute 3 mm de fond perdu vectoriel (effet miroir + prolongation automatique des formes biseautées selon leurs axes de fuite) et met à jour TrimBox & BleedBox.",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0, "mode": "mirror"}},
        ],
    },
    "add_3mm_bleed_stretch": {
        "id": "add_3mm_bleed_stretch",
        "name": "Ajouter fond perdu 3 mm (Étirement bords)",
        "description": "Prolonge les bords de la TrimBox sur 3 mm par étirement vectoriel (idéal pour formes en biseau et onglets près du bord).",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0, "mode": "stretch"}},
        ],
    },
    "add_crop_marks_only": {
        "id": "add_crop_marks_only",
        "name": "Ajouter traits de coupe (Hirondelles)",
        "description": "Ajoute les 8 traits de coupe vectoriels (hirondelles 5 mm, filet 0,25 pt, ton de repérage /All) à 3 mm hors TrimBox, en agrandissant la MediaBox si nécessaire.",
        "steps": [
            {"action": "add_crop_marks", "params": {"offset_mm": 3.0, "length_mm": 5.0, "stroke_pt": 0.25, "margin_mm": 2.0, "registration_color": True}},
        ],
    },
    "add_bleed_and_crop_marks": {
        "id": "add_bleed_and_crop_marks",
        "name": "Fond perdu 3 mm + Traits de coupe",
        "description": "Génère 3 mm de fond perdu miroir (si absent) puis trace les traits de coupe (hirondelles) hors fond perdu avec marge de MediaBox automatique.",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0, "margin_mm": 10.0, "only_if_missing": True}},
            {"action": "add_crop_marks", "params": {"offset_mm": 3.0, "length_mm": 5.0, "stroke_pt": 0.25, "margin_mm": 2.0, "registration_color": True}},
        ],
    },
    "convert_to_cmyk_and_pure_k": {
        "id": "convert_to_cmyk_and_pure_k",
        "name": "Convertir RVB → CMJN & Noir 100% K",
        "description": "Convertit les images et tracés/textes RVB en CMJN et bascule les textes noirs sombres en 0/0/0/100 K (surimpression).",
        "steps": [
            {"action": "convert_rgb_to_cmyk", "params": {"convert_images": True, "convert_vectors": True}},
            {"action": "enforce_black_text", "params": {"threshold": 0.15}},
        ],
    },
    "flatten_for_pdfx1a": {
        "id": "flatten_for_pdfx1a",
        "name": "Aplatir transparences & Optimiser 300 DPI",
        "description": "Aplatit les transparences complexes à 300 DPI CMJN pour compatibilité RIP ancienne génération / PDF/X-1a.",
        "steps": [
            {"action": "flatten_transparencies", "params": {"dpi": 300}},
        ],
    },
    "optimize_web_150dpi": {
        "id": "optimize_web_150dpi",
        "name": "Optimiser poids fichier (Images 150 DPI)",
        "description": "Rééchantillonne les images haute résolution à 150 DPI et supprime les calques masqués.",
        "steps": [
            {"action": "downsample_images", "params": {"target_dpi": 150, "trigger_dpi": 180}},
            {"action": "remove_hidden_layers", "params": {}},
        ],
    },
    "clamp_tac_300": {
        "id": "clamp_tac_300",
        "name": "Limiter le taux d'encrage (TAC ≤ 300%)",
        "description": "Réduit les zones CMJN dépassant 300% d'encrage total sur les images raster.",
        "steps": [
            {"action": "clamp_tac", "params": {"max_tac": 300.0}},
        ],
    },
    "fix_barcodes_only": {
        "id": "fix_barcodes_only",
        "name": "Passer Codes-barres & QR en 100 % Noir pur",
        "description": "Détecte les codes-barres 1D et QR codes vectoriels/images et les convertit en 0/0/0/100 K (+ surimpression).",
        "steps": [
            {"action": "fix_barcodes_pure_black", "params": {}},
        ],
    },
    "outline_fonts_only": {
        "id": "outline_fonts_only",
        "name": "Vectoriser toutes les polices",
        "description": "Convertit l'ensemble des textes du PDF en tracés vectoriels Bézier (supprime la dépendance aux polices).",
        "steps": [
            {"action": "outline_fonts", "params": {}},
        ],
    },
}

ACTION_CATALOG: List[Dict[str, Any]] = [
    {
        "action": "set_page_boxes",
        "label": "Définir TrimBox & BleedBox",
        "description": "Normalise MediaBox, TrimBox et BleedBox avec marge de fond perdu.",
        "default_params": {"bleed_mm": 3.0, "margin_mm": 5.0},
    },
    {
        "action": "add_bleed_mirror",
        "label": "Générer fond perdu (Miroir / Étirement)",
        "description": "Étend les bords de la TrimBox en vectoriel dans la BleedBox en prolongeant les formes biseautées selon leurs axes de fuite.",
        "default_params": {"bleed_mm": 3.0, "only_if_missing": False, "mode": "mirror", "follow_tangents": True},
    },
    {
        "action": "add_crop_marks",
        "label": "Ajouter traits de coupe (Hirondelles)",
        "description": "Trace les 8 traits de coupe vectoriels (hirondelles) aux coins de la TrimBox en couleur de repérage (/All) ou noir 100% K.",
        "default_params": {
            "offset_mm": 3.0,
            "length_mm": 5.0,
            "stroke_pt": 0.25,
            "margin_mm": 2.0,
            "registration_color": True,
        },
    },
    {
        "action": "convert_rgb_to_cmyk",
        "label": "Convertir RVB → CMJN",
        "description": "Convertit les images et opérateurs RVB du flux PDF en CMJN.",
        "default_params": {"convert_images": True, "convert_vectors": True, "profile": ""},
    },
    {
        "action": "convert_to_icc_profile",
        "label": "Convertir profil CMJN (FOGRA51 / FOGRA52)",
        "description": "Convertit images et vecteurs vers FOGRA51 (papier couché) ou FOGRA52 (papier offset/non couché) et intègre l'OutputIntent PDF/X.",
        "default_params": {"profile": "FOGRA51", "convert_rgb": True, "convert_cmyk_images": True, "embed_output_intent": True},
    },
    {
        "action": "enforce_black_text",
        "label": "Forcer texte noir 100% K + Surimpression",
        "description": "Remplace les noirs RVB / gris neutres foncés par 0/0/0/100 K et active la surimpression (OP/op/OPM 1).",
        "default_params": {"threshold": 0.15, "overprint_black": True},
    },
    {
        "action": "overprint_black",
        "label": "Surimpression du noir 100% K",
        "description": "Active la surimpression (OP/op + OPM 1) sur tous les textes et tracés noirs 100% K (sans modifier les autres couleurs).",
        "default_params": {"overprint_fill": True, "overprint_stroke": True, "min_k": 0.98},
    },
    {
        "action": "downsample_images",
        "label": "Rééchantillonner images (DPI)",
        "description": "Réduit les images dépassant trigger_dpi vers target_dpi.",
        "default_params": {"target_dpi": 300, "trigger_dpi": 360},
    },
    {
        "action": "clamp_tac",
        "label": "Limiter TAC (Encrage images)",
        "description": "Réduit C+M+Y+K des images CMJN dépassant max_tac %.",
        "default_params": {"max_tac": 300.0},
    },
    {
        "action": "scale_or_center_page",
        "label": "Mettre à l'échelle / Centrer (mm)",
        "description": "Adapte proportionnellement le contenu dans un format cible en mm (ex. A4 210×297).",
        "default_params": {"target_width_mm": 210.0, "target_height_mm": 297.0},
    },
    {
        "action": "remove_hidden_layers",
        "label": "Supprimer calques masqués (OCG)",
        "description": "Supprime le contenu des calques masqués du flux PDF.",
        "default_params": {},
    },
    {
        "action": "convert_spots_to_cmyk",
        "label": "Convertir Tons directs → CMJN",
        "description": "Convertit les encres Separation / Pantone en équivalent CMJN.",
        "default_params": {},
    },
    {
        "action": "rename_spot_color",
        "label": "Renommer un Ton direct",
        "description": "Renomme un ton direct dans les ressources PDF (ex. CutContour).",
        "default_params": {"old_name": "Spot1", "new_name": "CutContour"},
    },
    {
        "action": "flatten_transparencies",
        "label": "Aplatir transparences (CMJN)",
        "description": "Rastérise les pages avec transparences en CMJN haute résolution.",
        "default_params": {"dpi": 300},
    },
    {
        "action": "fix_barcodes_pure_black",
        "label": "Codes-barres / QR → 100% Noir pur + Surimpression",
        "description": "Convertit les codes-barres 1D et QR codes (vectoriels et images) en Noir 100% K pur avec surimpression.",
        "default_params": {},
    },
    {
        "action": "outline_fonts",
        "label": "Vectoriser les polices (Courbes)",
        "description": "Convertit les glyphes texte en tracés vectoriels Bézier tout en conservant colorimétrie et surimpression.",
        "default_params": {},
    },
]


def _rgb_to_cmyk_tuple(r: float, g: float, b: float, profile_id: Optional[str] = None) -> Tuple[float, float, float, float]:
    """Calibrated RGB (0..1) -> CMYK (0..1) conversion (optionally FOGRA51 / FOGRA52)."""
    return rgb_tuple_to_cmyk(r, g, b, profile_id=profile_id)


def _extract_image_icc_bytes(doc: fitz.Document, xref: int) -> Optional[bytes]:
    """Extract embedded ICC stream bytes if image `xref` uses an `/ICCBased` ColorSpace."""
    try:
        cs_type, cs_val = doc.xref_get_key(xref, "ColorSpace")
        text = cs_val or ""
        if cs_type == "xref":
            m = re.search(r"(\d+)\s+0\s+R", text)
            if m:
                text = doc.xref_object(int(m.group(1)), compressed=True)
        if "/ICCBased" in text:
            m = re.search(r"(\d+)\s+0\s+R", text)
            if m:
                icc_xref = int(m.group(1))
                if doc.xref_is_stream(icc_xref):
                    return doc.xref_stream(icc_xref)
    except Exception:
        pass
    return None


def _update_image_xref_cmyk_inplace(
    doc: fitz.Document,
    xref: int,
    cmyk_pil: Image.Image,
    quality: int = 95,
) -> None:
    """
    Update an existing image XObject stream in-place to DeviceCMYK JPEG
    while preserving any /SMask or /Mask transparency attached to `xref`.
    """
    buf = io.BytesIO()
    cmyk_pil.save(buf, format="JPEG", quality=quality)
    doc.update_stream(xref, buf.getvalue(), compress=False)
    doc.xref_set_key(xref, "ColorSpace", "/DeviceCMYK")
    doc.xref_set_key(xref, "Filter", "/DCTDecode")
    doc.xref_set_key(xref, "Decode", "[1 0 1 0 1 0 1 0]")
    doc.xref_set_key(xref, "DecodeParms", "null")
    doc.xref_set_key(xref, "BitsPerComponent", "8")
    doc.xref_set_key(xref, "Width", str(cmyk_pil.width))
    doc.xref_set_key(xref, "Height", str(cmyk_pil.height))


def _update_image_xref_resized_inplace(
    doc: fitz.Document,
    xref: int,
    pil_img: Image.Image,
    quality: int = 92,
) -> None:
    """Update an image XObject stream in-place with resized JPEG bytes."""
    buf = io.BytesIO()
    is_cmyk = pil_img.mode == "CMYK"
    is_gray = pil_img.mode == "L"
    if not (is_cmyk or is_gray):
        pil_img = pil_img.convert("RGB")
    pil_img.save(buf, format="JPEG", quality=quality)
    doc.update_stream(xref, buf.getvalue(), compress=False)
    doc.xref_set_key(xref, "Filter", "/DCTDecode")
    doc.xref_set_key(xref, "DecodeParms", "null")
    doc.xref_set_key(xref, "BitsPerComponent", "8")
    doc.xref_set_key(xref, "Width", str(pil_img.width))
    doc.xref_set_key(xref, "Height", str(pil_img.height))
    if is_cmyk:
        doc.xref_set_key(xref, "ColorSpace", "/DeviceCMYK")
        doc.xref_set_key(xref, "Decode", "[1 0 1 0 1 0 1 0]")
    elif is_gray:
        doc.xref_set_key(xref, "ColorSpace", "/DeviceGray")
        doc.xref_set_key(xref, "Decode", "null")
    else:
        doc.xref_set_key(xref, "ColorSpace", "/DeviceRGB")
        doc.xref_set_key(xref, "Decode", "null")


def _iter_all_content_and_form_xrefs(doc: fitz.Document) -> List[int]:
    """Return all page content stream xrefs and Form XObject stream xrefs in the PDF."""
    xrefs: List[int] = []
    seen: Set[int] = set()
    for i in range(doc.page_count):
        for c_xref in doc[i].get_contents():
            if c_xref not in seen:
                seen.add(c_xref)
                xrefs.append(c_xref)
    for xref in range(1, doc.xref_length()):
        if xref in seen:
            continue
        try:
            obj_str = doc.xref_object(xref, compressed=True)
            if ("/Subtype /Form" in obj_str or "/Subtype/Form" in obj_str) and doc.xref_is_stream(xref):
                seen.add(xref)
                xrefs.append(xref)
        except Exception:
            continue
    return xrefs


def _step_set_page_boxes(doc: fitz.Document, params: Dict[str, Any]) -> str:
    bleed_pt = float(params.get("bleed_mm", 3.0)) * MM_TO_PT
    margin_pt = max(float(params.get("margin_mm", 5.0)) * MM_TO_PT, bleed_pt)

    # Check if any page needs MediaBox expansion; otherwise update boxes in-place
    needs_rebuild = False
    for i in range(doc.page_count):
        src = doc[i]
        disp_mat = page_display_matrix(src)
        media_disp = src.mediabox * disp_mat
        trim_disp = src.trimbox * disp_mat
        avail_l = trim_disp.x0 - media_disp.x0
        avail_r = media_disp.x1 - trim_disp.x1
        avail_t = trim_disp.y0 - media_disp.y0
        avail_b = media_disp.y1 - trim_disp.y1
        if min(avail_l, avail_r, avail_t, avail_b) < (bleed_pt - 0.1):
            needs_rebuild = True
            break

    if not needs_rebuild:
        updated = 0
        for i in range(doc.page_count):
            src = doc[i]
            disp_mat = page_display_matrix(src)
            inv_mat = ~disp_mat
            media_disp = src.mediabox * disp_mat
            trim_disp = src.trimbox * disp_mat
            bleed_disp = src.bleedbox * disp_mat
            has_trim = doc.xref_get_key(src.xref, "TrimBox")[0] != "null"
            has_bleed = doc.xref_get_key(src.xref, "BleedBox")[0] != "null"

            if not has_trim:
                trim_pdf = (trim_disp * inv_mat) & src.mediabox
                if not trim_pdf.is_empty:
                    src.set_trimbox(trim_pdf)
                    updated += 1

            min_bleed = min(
                trim_disp.x0 - bleed_disp.x0,
                bleed_disp.x1 - trim_disp.x1,
                trim_disp.y0 - bleed_disp.y0,
                bleed_disp.y1 - trim_disp.y1,
            )
            if not has_bleed or min_bleed < (bleed_pt - 0.1):
                new_bleed_disp = fitz.Rect(
                    trim_disp.x0 - bleed_pt,
                    trim_disp.y0 - bleed_pt,
                    trim_disp.x1 + bleed_pt,
                    trim_disp.y1 + bleed_pt,
                ) & media_disp
                bleed_pdf = (new_bleed_disp * inv_mat) & src.mediabox
                if not bleed_pdf.is_empty:
                    src.set_bleedbox(bleed_pdf)
                    updated += 1

        return f"TrimBox & BleedBox ({params.get('bleed_mm', 3.0)} mm) vérifiées/mises à jour sans recadrage ({doc.page_count} page(s))."

    out = fitz.open()
    for i in range(doc.page_count):
        src = doc[i]
        disp_mat = page_display_matrix(src)
        trim_disp = src.trimbox * disp_mat
        avail_l = trim_disp.x0 - src.rect.x0
        avail_r = src.rect.x1 - trim_disp.x1
        avail_t = trim_disp.y0 - src.rect.y0
        avail_b = src.rect.y1 - trim_disp.y1

        pad_l = max(0.0, margin_pt - avail_l)
        pad_r = max(0.0, margin_pt - avail_r)
        pad_t = max(0.0, margin_pt - avail_t)
        pad_b = max(0.0, margin_pt - avail_b)

        new_w = src.rect.width + pad_l + pad_r
        new_h = src.rect.height + pad_t + pad_b
        page = out.new_page(width=new_w, height=new_h)
        full_target = fitz.Rect(pad_l, pad_t, pad_l + src.rect.width, pad_t + src.rect.height)
        page.show_pdf_page(full_target, doc, i, clip=src.rect)

        trim_target = fitz.Rect(
            trim_disp.x0 + pad_l,
            trim_disp.y0 + pad_t,
            trim_disp.x1 + pad_l,
            trim_disp.y1 + pad_t,
        )
        bleed_target = fitz.Rect(
            trim_target.x0 - bleed_pt,
            trim_target.y0 - bleed_pt,
            trim_target.x1 + bleed_pt,
            trim_target.y1 + bleed_pt,
        )
        page.set_trimbox(trim_target)
        page.set_bleedbox(bleed_target)
        page.set_cropbox(page.mediabox)

    _replace_doc(doc, out)
    return f"TrimBox & BleedBox ({params.get('bleed_mm', 3.0)} mm) normalisées sur {doc.page_count} page(s)."


def _detect_active_bleed_edges(
    src: fitz.Page,
    trim_disp: fitz.Rect,
    bleed_pt: float,
) -> Tuple[bool, bool, bool, bool]:
    """
    Detect which edges of `trim_disp` contain non-white artwork near the trim line
    so vector bleed strips are generated only where artwork touches the cut edge.
    """
    try:
        pix = src.get_pixmap(dpi=72, clip=trim_disp, alpha=False)
        if pix.width < 2 or pix.height < 2:
            return (True, True, True, True)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        px_per_pt = pix.width / max(1.0, trim_disp.width)
        band = max(2, int(round(min(bleed_pt, 2.0 * MM_TO_PT) * px_per_pt)))
        band_x = min(band, max(1, pix.width // 4))
        band_y = min(band, max(1, pix.height // 4))

        need_left = bool(np.min(arr[:, :band_x, :]) < 252)
        need_right = bool(np.min(arr[:, -band_x:, :]) < 252)
        need_top = bool(np.min(arr[:band_y, :, :]) < 252)
        need_bottom = bool(np.min(arr[-band_y:, :, :]) < 252)
        return (need_left, need_right, need_top, need_bottom)
    except Exception:
        return (True, True, True, True)


def _detect_edge_white_insets(
    src: fitz.Page,
    trim_disp: fitz.Rect,
    max_inset_pt: float = 2.5,
) -> Tuple[float, float, float, float]:
    """
    Detect sub-millimetre white micro-gaps along the TrimBox edges (typically
    0.2–1.5 pt export/clipping borders on full-bleed artwork over an opaque
    white background) so bleed generation starts cleanly inside the artwork.
    """
    try:
        probe_pt = min(max_inset_pt + 1.0, trim_disp.width * 0.1, trim_disp.height * 0.1)
        if probe_pt <= 0.2:
            return (0.0, 0.0, 0.0, 0.0)

        def _measure_strip(clip_rect: fitz.Rect, axis_mode: str) -> float:
            pix = src.get_pixmap(dpi=300, clip=clip_rect, alpha=False)
            if pix.width < 2 or pix.height < 2:
                return 0.0
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            nw = (arr[:, :, :3] < 248).any(axis=2)
            if axis_mode in ("left", "right"):
                ordered = nw if axis_mode == "left" else nw[:, ::-1]
                counts = ordered.sum(axis=0)
                edge_len = pix.height
                px_per_pt = pix.width / max(1e-3, clip_rect.width)
            else:
                ordered = nw if axis_mode == "top" else nw[::-1, :]
                counts = ordered.sum(axis=1)
                edge_len = pix.width
                px_per_pt = pix.height / max(1e-3, clip_rect.height)

            threshold = max(2, int(edge_len * 0.005))
            first_idx: Optional[int] = None
            for idx, cnt in enumerate(counts):
                if int(cnt) >= threshold:
                    first_idx = idx
                    break
            if first_idx is None or first_idx == 0:
                return 0.0
            gap_pt = first_idx / px_per_pt
            if 0.0 < gap_pt <= max_inset_pt:
                return min(max_inset_pt + 0.5, gap_pt + 0.35)
            return 0.0

        inset_l = _measure_strip(
            fitz.Rect(trim_disp.x0, trim_disp.y0, trim_disp.x0 + probe_pt, trim_disp.y1),
            "left",
        )
        inset_r = _measure_strip(
            fitz.Rect(trim_disp.x1 - probe_pt, trim_disp.y0, trim_disp.x1, trim_disp.y1),
            "right",
        )
        inset_t = _measure_strip(
            fitz.Rect(trim_disp.x0, trim_disp.y0, trim_disp.x1, trim_disp.y0 + probe_pt),
            "top",
        )
        inset_b = _measure_strip(
            fitz.Rect(trim_disp.x0, trim_disp.y1 - probe_pt, trim_disp.x1, trim_disp.y1),
            "bottom",
        )
        return (inset_l, inset_r, inset_t, inset_b)
    except Exception:
        return (0.0, 0.0, 0.0, 0.0)


def _normalize_drawing_segments(
    items: List[Any],
) -> List[Tuple[fitz.Point, fitz.Point, fitz.Point, fitz.Point]]:
    """
    Convert PyMuPDF drawing `items` into oriented segments `(p0, p1, tang_start, tang_end)`.
    """
    segs: List[Tuple[fitz.Point, fitz.Point, fitz.Point, fitz.Point]] = []
    for item in items:
        if not item:
            continue
        kind = item[0]
        if kind == "l" and len(item) >= 3:
            p0, p1 = fitz.Point(item[1]), fitz.Point(item[2])
            v = p1 - p0
            if abs(v) > 1e-4:
                segs.append((p0, p1, v, v))
        elif kind == "c" and len(item) >= 5:
            p0, p1, p2, p3 = (
                fitz.Point(item[1]),
                fitz.Point(item[2]),
                fitz.Point(item[3]),
                fitz.Point(item[4]),
            )
            t0 = p1 - p0
            if abs(t0) <= 1e-4:
                t0 = p2 - p0
            if abs(t0) <= 1e-4:
                t0 = p3 - p0
            t1 = p3 - p2
            if abs(t1) <= 1e-4:
                t1 = p3 - p1
            if abs(t1) <= 1e-4:
                t1 = p3 - p0
            if abs(t0) > 1e-4 and abs(t1) > 1e-4:
                segs.append((p0, p3, t0, t1))
        elif kind == "re" and len(item) >= 2:
            r = fitz.Rect(item[1])
            pts = [
                fitz.Point(r.x0, r.y0),
                fitz.Point(r.x1, r.y0),
                fitz.Point(r.x1, r.y1),
                fitz.Point(r.x0, r.y1),
            ]
            for idx in range(4):
                a, b = pts[idx], pts[(idx + 1) % 4]
                v = b - a
                if abs(v) > 1e-4:
                    segs.append((a, b, v, v))
        elif kind == "qu" and len(item) >= 2:
            q = fitz.Quad(item[1])
            pts = [q.ul, q.ur, q.lr, q.ll]
            for idx in range(4):
                a, b = pts[idx], pts[(idx + 1) % 4]
                v = b - a
                if abs(v) > 1e-4:
                    segs.append((a, b, v, v))
    return segs


def _sample_trim_rgb(
    arr: np.ndarray,
    trim_target: fitz.Rect,
    x_fitz: float,
    y_fitz: float,
) -> Optional[Tuple[float, float, float]]:
    """Sample normalized [0..1] RGB at `(x_fitz, y_fitz)` inside `arr` rendered on `trim_target`."""
    h, w = arr.shape[:2]
    if w <= 0 or h <= 0 or trim_target.width <= 0 or trim_target.height <= 0:
        return None
    px = int(round((x_fitz - trim_target.x0) * w / trim_target.width))
    py = int(round((y_fitz - trim_target.y0) * h / trim_target.height))
    if not (0 <= px < w and 0 <= py < h):
        return None
    rgb = arr[py, px]
    return (float(rgb[0]) / 255.0, float(rgb[1]) / 255.0, float(rgb[2]) / 255.0)


def _extract_edge_tangent_extensions(
    page: fitz.Page,
    trim_target: fitz.Rect,
    bleed_pt: float,
    new_h: float,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Detect filled vector shapes touching the TrimBox with non-zero edge slopes
    (e.g. slanted tabs/ribbons) and return vanishing-line trapezoid definitions
    in PDF bottom-up coordinates for each edge.
    """
    result: Dict[str, List[Dict[str, Any]]] = {"left": [], "right": [], "top": [], "bottom": []}
    try:
        pix = page.get_pixmap(dpi=72, clip=trim_target, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        drawings = page.get_drawings()
    except Exception:
        return result

    tx0, ty0, tx1, ty1 = trim_target.x0, trim_target.y0, trim_target.x1, trim_target.y1
    tol = 1.5
    max_slope = 2.5

    def _clamp_slope(val: float) -> float:
        return max(-max_slope, min(max_slope, val))

    for d in drawings:
        fill = d.get("fill")
        if fill is None or float(d.get("fill_opacity", 1.0)) <= 0.05:
            continue
        if len(fill) >= 3 and min(float(c) for c in fill[:3]) >= 0.97:
            continue
        fill_rgb = (float(fill[0]), float(fill[1]), float(fill[2]))

        segs = _normalize_drawing_segments(d.get("items") or [])
        if not segs:
            continue

        for edge in ("right", "left", "top", "bottom"):
            hits: List[Tuple[float, float]] = []
            for p0, p1, t0, t1 in segs:
                if edge in ("right", "left"):
                    x_edge = tx1 if edge == "right" else tx0
                    is_right = edge == "right"
                    # Arriving at edge from interior (or crossing outward)
                    if (is_right and p0.x < x_edge - 0.25 and p1.x >= x_edge - tol) or (
                        not is_right and p0.x > x_edge + 0.25 and p1.x <= x_edge + tol
                    ):
                        if (is_right and p1.x > x_edge + 0.05) or (not is_right and p1.x < x_edge - 0.05):
                            denom = p1.x - p0.x
                            if abs(denom) > 1e-4:
                                frac = (x_edge - p0.x) / denom
                                y_at = p0.y + frac * (p1.y - p0.y)
                            else:
                                y_at = p1.y
                        else:
                            y_at = p1.y
                        if abs(t1.x) > 1e-4:
                            hits.append((y_at, _clamp_slope(t1.y / t1.x)))
                    # Leaving edge into interior
                    elif (is_right and p1.x < x_edge - 0.25 and p0.x >= x_edge - tol) or (
                        not is_right and p1.x > x_edge + 0.25 and p0.x <= x_edge + tol
                    ):
                        if (is_right and p0.x > x_edge + 0.05) or (not is_right and p0.x < x_edge - 0.05):
                            denom = p1.x - p0.x
                            if abs(denom) > 1e-4:
                                frac = (x_edge - p0.x) / denom
                                y_at = p0.y + frac * (p1.y - p0.y)
                            else:
                                y_at = p0.y
                        else:
                            y_at = p0.y
                        if abs(t0.x) > 1e-4:
                            hits.append((y_at, _clamp_slope(t0.y / t0.x)))
                else:
                    y_edge = ty0 if edge == "top" else ty1
                    is_top = edge == "top"
                    if (is_top and p0.y > y_edge + 0.25 and p1.y <= y_edge + tol) or (
                        not is_top and p0.y < y_edge - 0.25 and p1.y >= y_edge - tol
                    ):
                        if (is_top and p1.y < y_edge - 0.05) or (not is_top and p1.y > y_edge + 0.05):
                            denom = p1.y - p0.y
                            if abs(denom) > 1e-4:
                                frac = (y_edge - p0.y) / denom
                                x_at = p0.x + frac * (p1.x - p0.x)
                            else:
                                x_at = p1.x
                        else:
                            x_at = p1.x
                        if abs(t1.y) > 1e-4:
                            hits.append((x_at, _clamp_slope(t1.x / t1.y)))
                    elif (is_top and p1.y > y_edge + 0.25 and p0.y <= y_edge + tol) or (
                        not is_top and p1.y < y_edge - 0.25 and p0.y >= y_edge - tol
                    ):
                        if (is_top and p0.y < y_edge - 0.05) or (not is_top and p0.y > y_edge + 0.05):
                            denom = p1.y - p0.y
                            if abs(denom) > 1e-4:
                                frac = (y_edge - p0.y) / denom
                                x_at = p0.x + frac * (p1.x - p0.x)
                            else:
                                x_at = p0.x
                        else:
                            x_at = p0.x
                        if abs(t0.y) > 1e-4:
                            hits.append((x_at, _clamp_slope(t0.x / t0.y)))

            if len(hits) < 2:
                continue
            lo_pos, slope_lo_fitz = min(hits, key=lambda h: h[0])
            hi_pos, slope_hi_fitz = max(hits, key=lambda h: h[0])
            if (hi_pos - lo_pos) < 3.0:
                continue
            if abs(slope_lo_fitz) <= 0.015 and abs(slope_hi_fitz) <= 0.015:
                continue

            # Clamp span within TrimBox bounds
            if edge in ("right", "left"):
                lo_pos = max(ty0, lo_pos)
                hi_pos = min(ty1, hi_pos)
            else:
                lo_pos = max(tx0, lo_pos)
                hi_pos = min(tx1, hi_pos)
            if (hi_pos - lo_pos) < 3.0:
                continue

            # Verify shape is actually the topmost visible artwork near the cut edge
            visible = False
            for frac in (0.25, 0.5, 0.75):
                pos = lo_pos + (hi_pos - lo_pos) * frac
                if edge == "right":
                    rgb = _sample_trim_rgb(arr, trim_target, tx1 - 1.5, pos)
                elif edge == "left":
                    rgb = _sample_trim_rgb(arr, trim_target, tx0 + 1.5, pos)
                elif edge == "top":
                    rgb = _sample_trim_rgb(arr, trim_target, pos, ty0 + 1.5)
                else:
                    rgb = _sample_trim_rgb(arr, trim_target, pos, ty1 - 1.5)
                if rgb is not None:
                    diff = max(abs(rgb[c] - fill_rgb[c]) for c in range(3))
                    if diff < 0.16:
                        visible = True
                        break
            if not visible:
                continue

            # Check if adjacent pixels just outside both ends along the edge are white
            adj_samples: List[Tuple[float, float, float]] = []
            for probe_pos, in_bounds in (
                (lo_pos - 2.5, lo_pos - 2.5 >= (ty0 + 0.5 if edge in ("right", "left") else tx0 + 0.5)),
                (hi_pos + 2.5, hi_pos + 2.5 <= (ty1 - 0.5 if edge in ("right", "left") else tx1 - 0.5)),
            ):
                if not in_bounds:
                    continue
                if edge == "right":
                    s_rgb = _sample_trim_rgb(arr, trim_target, tx1 - 1.0, probe_pos)
                elif edge == "left":
                    s_rgb = _sample_trim_rgb(arr, trim_target, tx0 + 1.0, probe_pos)
                elif edge == "top":
                    s_rgb = _sample_trim_rgb(arr, trim_target, probe_pos, ty0 + 1.0)
                else:
                    s_rgb = _sample_trim_rgb(arr, trim_target, probe_pos, ty1 - 1.0)
                if s_rgb is not None:
                    adj_samples.append(s_rgb)
            on_white_bg = bool(adj_samples) and all(min(c) >= 0.96 for c in adj_samples)

            # Convert fitz coords (y down) to PDF bottom-up coords (y up)
            if edge in ("right", "left"):
                # In fitz, lo_pos is TOP (smaller y), hi_pos is BOTTOM (larger y).
                # In PDF, y_hi_pdf > y_lo_pdf and slope_pdf = -slope_fitz.
                y_hi_pdf = new_h - lo_pos
                y_lo_pdf = new_h - hi_pos
                m_hi_pdf = -slope_lo_fitz
                m_lo_pdf = -slope_hi_fitz
                result[edge].append(
                    {
                        "lo": y_lo_pdf,
                        "hi": y_hi_pdf,
                        "m_lo": m_lo_pdf,
                        "m_hi": m_hi_pdf,
                        "on_white_bg": on_white_bg,
                    }
                )
            else:
                result[edge].append(
                    {
                        "lo": lo_pos,
                        "hi": hi_pos,
                        "m_lo": -slope_lo_fitz,
                        "m_hi": -slope_hi_fitz,
                        "on_white_bg": on_white_bg,
                    }
                )
    return result


def _subtract_intervals(
    total_lo: float,
    total_hi: float,
    holes: List[Tuple[float, float]],
) -> List[Tuple[float, float]]:
    """Return sorted disjoint sub-intervals of `[total_lo, total_hi]` outside `holes`."""
    if not holes:
        return [(total_lo, total_hi)]
    merged: List[Tuple[float, float]] = []
    for lo, hi in sorted(holes):
        a = max(total_lo, lo)
        b = min(total_hi, hi)
        if b - a <= 0.2:
            continue
        if merged and a <= merged[-1][1] + 0.1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    remaining: List[Tuple[float, float]] = []
    cursor = total_lo
    for a, b in merged:
        if a - cursor > 0.2:
            remaining.append((cursor, a))
        cursor = max(cursor, b)
    if total_hi - cursor > 0.2:
        remaining.append((cursor, total_hi))
    return remaining


def _build_tangent_extension_op(
    edge: str,
    ext: Dict[str, Any],
    trim_target: fitz.Rect,
    bleed_pt: float,
    eps: float,
    new_h: float,
    trim_form_name: str,
) -> Optional[str]:
    """
    Build a PDF vector operator extending a slanted shape along its vanishing lines
    into the bleed zone using the TrimBox Form XObject.
    """
    x0, x1 = trim_target.x0, trim_target.x1
    y0, y1 = new_h - trim_target.y1, new_h - trim_target.y0
    tw, th = trim_target.width, trim_target.height
    b = bleed_pt
    s = min(0.5, tw * 0.05, th * 0.05)
    if s <= 0.01:
        return None

    lo = float(ext["lo"])
    hi = float(ext["hi"])
    m_lo = float(ext["m_lo"])
    m_hi = float(ext["m_hi"])

    if edge == "right":
        src_lo_raw = lo - m_lo * s
        src_hi_raw = hi - m_hi * s
        span_s = src_hi_raw - src_lo_raw
        if span_s <= 0.4:
            return None
        inset = min(1.0, span_s * 0.15)
        src_lo = src_lo_raw + inset
        src_hi = src_hi_raw - inset

        p_in_hi = (x1 - eps, hi - m_hi * eps)
        q_hi = (x1 + b, hi + m_hi * b)
        q_lo = (x1 + b, lo + m_lo * b)
        p_in_lo = (x1 - eps, lo - m_lo * eps)

        dst_lo = min(p_in_lo[1], q_lo[1]) - 1.0
        dst_hi = max(p_in_hi[1], q_hi[1]) + 1.0
        kx = (b + eps) / s
        ky = (dst_hi - dst_lo) / (src_hi - src_lo)
        tx = x1 - eps - kx * (x1 - s)
        ty = dst_lo - ky * src_lo
        box_clip = f"{x1 - eps:.4f} {y0 - b:.4f} {b + eps:.4f} {(y1 - y0) + 2 * b:.4f} re W n"
        pts = (p_in_hi, q_hi, q_lo, p_in_lo)

    elif edge == "left":
        src_lo_raw = lo + m_lo * s
        src_hi_raw = hi + m_hi * s
        span_s = src_hi_raw - src_lo_raw
        if span_s <= 0.4:
            return None
        inset = min(1.0, span_s * 0.15)
        src_lo = src_lo_raw + inset
        src_hi = src_hi_raw - inset

        p_in_hi = (x0 + eps, hi + m_hi * eps)
        q_hi = (x0 - b, hi - m_hi * b)
        q_lo = (x0 - b, lo - m_lo * b)
        p_in_lo = (x0 + eps, lo + m_lo * eps)

        dst_lo = min(p_in_lo[1], q_lo[1]) - 1.0
        dst_hi = max(p_in_hi[1], q_hi[1]) + 1.0
        kx = (b + eps) / s
        ky = (dst_hi - dst_lo) / (src_hi - src_lo)
        tx = x0 - b - kx * x0
        ty = dst_lo - ky * src_lo
        box_clip = f"{x0 - b:.4f} {y0 - b:.4f} {b + eps:.4f} {(y1 - y0) + 2 * b:.4f} re W n"
        pts = (p_in_hi, q_hi, q_lo, p_in_lo)

    elif edge == "top":
        src_lo_raw = lo - m_lo * s
        src_hi_raw = hi - m_hi * s
        span_s = src_hi_raw - src_lo_raw
        if span_s <= 0.4:
            return None
        inset = min(1.0, span_s * 0.15)
        src_lo = src_lo_raw + inset
        src_hi = src_hi_raw - inset

        p_in_lo = (lo - m_lo * eps, y1 - eps)
        q_lo = (lo + m_lo * b, y1 + b)
        q_hi = (hi + m_hi * b, y1 + b)
        p_in_hi = (hi - m_hi * eps, y1 - eps)

        dst_lo = min(p_in_lo[0], q_lo[0]) - 1.0
        dst_hi = max(p_in_hi[0], q_hi[0]) + 1.0
        kx = (dst_hi - dst_lo) / (src_hi - src_lo)
        ky = (b + eps) / s
        tx = dst_lo - kx * src_lo
        ty = y1 - eps - ky * (y1 - s)
        box_clip = f"{x0 - b:.4f} {y1 - eps:.4f} {(x1 - x0) + 2 * b:.4f} {b + eps:.4f} re W n"
        pts = (p_in_lo, q_lo, q_hi, p_in_hi)

    else:  # bottom
        src_lo_raw = lo + m_lo * s
        src_hi_raw = hi + m_hi * s
        span_s = src_hi_raw - src_lo_raw
        if span_s <= 0.4:
            return None
        inset = min(1.0, span_s * 0.15)
        src_lo = src_lo_raw + inset
        src_hi = src_hi_raw - inset

        p_in_lo = (lo + m_lo * eps, y0 + eps)
        q_lo = (lo - m_lo * b, y0 - b)
        q_hi = (hi - m_hi * b, y0 - b)
        p_in_hi = (hi + m_hi * eps, y0 + eps)

        dst_lo = min(p_in_lo[0], q_lo[0]) - 1.0
        dst_hi = max(p_in_hi[0], q_hi[0]) + 1.0
        kx = (dst_hi - dst_lo) / (src_hi - src_lo)
        ky = (b + eps) / s
        tx = dst_lo - kx * src_lo
        ty = y0 - b - ky * y0
        box_clip = f"{x0 - b:.4f} {y0 - b:.4f} {(x1 - x0) + 2 * b:.4f} {b + eps:.4f} re W n"
        pts = (p_in_lo, q_lo, q_hi, p_in_hi)

    poly = (
        f"{pts[0][0]:.4f} {pts[0][1]:.4f} m "
        f"{pts[1][0]:.4f} {pts[1][1]:.4f} l "
        f"{pts[2][0]:.4f} {pts[2][1]:.4f} l "
        f"{pts[3][0]:.4f} {pts[3][1]:.4f} l h W n"
    )
    return (
        f"q {box_clip} {poly} "
        f"{kx:.6f} 0 0 {ky:.6f} {tx:.4f} {ty:.4f} cm /{trim_form_name} Do Q"
    )


def _step_add_bleed_mirror(doc: fitz.Document, params: Dict[str, Any]) -> str:
    bleed_mm = float(params.get("bleed_mm", 3.0))
    bleed_pt = bleed_mm * MM_TO_PT
    margin_pt = max(float(params.get("margin_mm", 5.0)) * MM_TO_PT, bleed_pt + 2.0)
    only_if_missing = bool(params.get("only_if_missing", False))
    follow_tangents = bool(params.get("follow_tangents", True))
    mode = str(params.get("mode", "mirror")).strip().lower()
    if mode not in ("mirror", "stretch"):
        mode = "mirror"

    page_needs_bleed: List[bool] = []
    for i in range(doc.page_count):
        src = doc[i]
        disp_mat = page_display_matrix(src)
        trim_disp = src.trimbox * disp_mat
        bleed_disp = src.bleedbox * disp_mat
        has_trim = doc.xref_get_key(src.xref, "TrimBox")[0] != "null"
        has_bleed = doc.xref_get_key(src.xref, "BleedBox")[0] != "null"
        min_bleed_pt = min(
            trim_disp.x0 - bleed_disp.x0,
            bleed_disp.x1 - trim_disp.x1,
            trim_disp.y0 - bleed_disp.y0,
            bleed_disp.y1 - trim_disp.y1,
        )
        already_ok = only_if_missing and has_trim and has_bleed and min_bleed_pt >= (bleed_pt - 0.5)
        page_needs_bleed.append(not already_ok)

    if not any(page_needs_bleed):
        return f"Fond perdu (≥ {bleed_mm} mm) et traits de coupe déjà présents et préservés sur {doc.page_count} page(s)."

    out = fitz.open()
    generated_count = 0
    preserved_count = 0
    for i in range(doc.page_count):
        if not page_needs_bleed[i]:
            out.insert_pdf(doc, from_page=i, to_page=i)
            preserved_count += 1
            continue

        generated_count += 1
        src = doc[i]
        disp_mat = page_display_matrix(src)
        trim_disp = src.trimbox * disp_mat
        tw, th = trim_disp.width, trim_disp.height

        avail_l = trim_disp.x0 - src.rect.x0
        avail_r = src.rect.x1 - trim_disp.x1
        avail_t = trim_disp.y0 - src.rect.y0
        avail_b = src.rect.y1 - trim_disp.y1

        pad_l = max(0.0, margin_pt - avail_l)
        pad_r = max(0.0, margin_pt - avail_r)
        pad_t = max(0.0, margin_pt - avail_t)
        pad_b = max(0.0, margin_pt - avail_b)

        new_w = src.rect.width + pad_l + pad_r
        new_h = src.rect.height + pad_t + pad_b
        page = out.new_page(width=new_w, height=new_h)

        trim_target = fitz.Rect(
            trim_disp.x0 + pad_l,
            trim_disp.y0 + pad_t,
            trim_disp.x1 + pad_l,
            trim_disp.y1 + pad_t,
        )
        bleed_rect = fitz.Rect(
            trim_target.x0 - bleed_pt,
            trim_target.y0 - bleed_pt,
            trim_target.x1 + bleed_pt,
            trim_target.y1 + bleed_pt,
        )

        # Handle rotated source pages cleanly: PyMuPDF show_pdf_page requires unrotated
        # clip coordinates and `rotate=-orig_rot` when `/Rotate != 0`.
        orig_rot = int(src.rotation or 0) % 360
        tmp_rot_doc: Optional[fitz.Document] = None
        if orig_rot:
            tmp_rot_doc = fitz.open()
            tmp_rot_doc.insert_pdf(doc, from_page=i, to_page=i)
            tmp_rot_doc[0].set_rotation(0)
            src_for_show = tmp_rot_doc
            src_page_idx = 0
            derot_mat = src.derotation_matrix
            clip_full = src.rect * derot_mat
            clip_trim = trim_disp * derot_mat
            show_rotate = -orig_rot
        else:
            src_for_show = doc
            src_page_idx = i
            clip_full = src.rect
            clip_trim = trim_disp
            show_rotate = 0

        try:
            # Layer 1 (bottom, optional): preserve existing marks strictly outside BleedBox (e.g. crop marks)
            has_outer_area = avail_l > 0.5 or avail_r > 0.5 or avail_t > 0.5 or avail_b > 0.5
            if has_outer_area:
                full_target = fitz.Rect(pad_l, pad_t, pad_l + src.rect.width, pad_t + src.rect.height)
                page.show_pdf_page(full_target, src_for_show, src_page_idx, rotate=show_rotate, clip=clip_full)
                outer_names = [x[1] for x in page.get_xobjects() if x[2] == 0]
                if outer_names and page.get_contents():
                    outer_name = outer_names[-1]
                    bx0, bx1 = bleed_rect.x0, bleed_rect.x1
                    by0, by1 = new_h - bleed_rect.y1, new_h - bleed_rect.y0
                    outer_stream = (
                        f"q\n"
                        f"0 0 {new_w:.4f} {new_h:.4f} re\n"
                        f"{bx0:.4f} {by0:.4f} {bx1 - bx0:.4f} {by1 - by0:.4f} re\n"
                        f"W* n\n"
                        f"/{outer_name} Do\n"
                        f"Q\n"
                    )
                    out.update_stream(page.get_contents()[-1], outer_stream.encode("latin1"))

            # Layer 3 (top): crisp vector TrimBox Form XObject (placed so PyMuPDF creates the XObject & content entry)
            top_xobjs_before = {x[1] for x in page.get_xobjects() if x[2] == 0}
            page.show_pdf_page(trim_target, src_for_show, src_page_idx, rotate=show_rotate, clip=clip_trim, overlay=True)
            top_xobjs_after = [x[1] for x in page.get_xobjects() if x[2] == 0]
            new_forms = [name for name in top_xobjs_after if name not in top_xobjs_before]
            trim_form_name = new_forms[-1] if new_forms else (top_xobjs_after[-1] if top_xobjs_after else None)
        finally:
            if tmp_rot_doc is not None:
                tmp_rot_doc.close()

        # Layer 2 (middle, strictly under TrimBox): 100% vector Form XObject bleed strips
        need_l, need_r, need_t, need_b = _detect_active_bleed_edges(src, trim_disp, bleed_pt)
        if need_l or need_r or need_t or need_b:
            raw_dl, raw_dr, raw_dt, raw_db = _detect_edge_white_insets(src, trim_disp)
        else:
            raw_dl, raw_dr, raw_dt, raw_db = (0.0, 0.0, 0.0, 0.0)
        d_l = raw_dl if need_l else 0.0
        d_r = raw_dr if need_r else 0.0
        d_t = raw_dt if need_t else 0.0
        d_b = raw_db if need_b else 0.0
        if d_l + d_r >= tw * 0.2:
            d_l = 0.0
            d_r = 0.0
        if d_t + d_b >= th * 0.2:
            d_t = 0.0
            d_b = 0.0

        tangent_exts = (
            _extract_edge_tangent_extensions(page, trim_target, bleed_pt, new_h)
            if (follow_tangents and trim_form_name and (need_l or need_r or need_t or need_b))
            else {"left": [], "right": [], "top": [], "bottom": []}
        )

        if trim_form_name and page.get_contents() and (need_l or need_r or need_t or need_b):
            x0, x1 = trim_target.x0, trim_target.x1
            y0, y1 = new_h - trim_target.y1, new_h - trim_target.y0
            sx0, sx1 = x0 + d_l, x1 - d_r
            sy0, sy1 = y0 + d_b, y1 - d_t
            b = bleed_pt
            eps = min(0.75, b * 0.25, tw * 0.1, th * 0.1)
            bleed_ops: List[str] = ["/PGBleed BMC"]

            def _edge_holes(edge_name: str) -> List[Tuple[float, float]]:
                holes: List[Tuple[float, float]] = []
                for ext in tangent_exts.get(edge_name, []):
                    if ext.get("on_white_bg"):
                        pad_lo = abs(float(ext.get("m_lo", 0.0))) * b + 1.5
                        pad_hi = abs(float(ext.get("m_hi", 0.0))) * b + 1.5
                        holes.append((float(ext["lo"]) - pad_lo, float(ext["hi"]) + pad_hi))
                return holes

            left_intervals = _subtract_intervals(sy0, sy1, _edge_holes("left")) if need_l else []
            right_intervals = _subtract_intervals(sy0, sy1, _edge_holes("right")) if need_r else []
            bottom_intervals = _subtract_intervals(sx0, sx1, _edge_holes("bottom")) if need_b else []
            top_intervals = _subtract_intervals(sx0, sx1, _edge_holes("top")) if need_t else []

            if mode == "stretch":
                s = min(0.5, (sx1 - sx0) * 0.05, (sy1 - sy0) * 0.05)
                if s > 0.01:
                    k_l = (b + d_l + eps) / s
                    k_r = (b + d_r + eps) / s
                    k_b = (b + d_b + eps) / s
                    k_t = (b + d_t + eps) / s
                    tx_l = x0 - b - k_l * sx0
                    tx_r = sx1 - eps - k_r * (sx1 - s)
                    ty_b = y0 - b - k_b * sy0
                    ty_t = sy1 - eps - k_t * (sy1 - s)
                    # Draw active corners first so edge strips stay seamless on top
                    if need_b and need_l:
                        bleed_ops.append(
                            f"q {x0 - b:.4f} {y0 - b:.4f} {b + d_l + eps:.4f} {b + d_b + eps:.4f} re W n "
                            f"{k_l:.6f} 0 0 {k_b:.6f} {tx_l:.4f} {ty_b:.4f} cm /{trim_form_name} Do Q"
                        )
                    if need_b and need_r:
                        bleed_ops.append(
                            f"q {sx1 - eps:.4f} {y0 - b:.4f} {b + d_r + eps:.4f} {b + d_b + eps:.4f} re W n "
                            f"{k_r:.6f} 0 0 {k_b:.6f} {tx_r:.4f} {ty_b:.4f} cm /{trim_form_name} Do Q"
                        )
                    if need_t and need_l:
                        bleed_ops.append(
                            f"q {x0 - b:.4f} {sy1 - eps:.4f} {b + d_l + eps:.4f} {b + d_t + eps:.4f} re W n "
                            f"{k_l:.6f} 0 0 {k_t:.6f} {tx_l:.4f} {ty_t:.4f} cm /{trim_form_name} Do Q"
                        )
                    if need_t and need_r:
                        bleed_ops.append(
                            f"q {sx1 - eps:.4f} {sy1 - eps:.4f} {b + d_r + eps:.4f} {b + d_t + eps:.4f} re W n "
                            f"{k_r:.6f} 0 0 {k_t:.6f} {tx_r:.4f} {ty_t:.4f} cm /{trim_form_name} Do Q"
                        )
                    for a, c_end in left_intervals:
                        bleed_ops.append(
                            f"q {x0 - b:.4f} {a:.4f} {b + d_l + eps:.4f} {c_end - a:.4f} re W n "
                            f"{k_l:.6f} 0 0 1 {tx_l:.4f} 0 cm /{trim_form_name} Do Q"
                        )
                    for a, c_end in right_intervals:
                        bleed_ops.append(
                            f"q {sx1 - eps:.4f} {a:.4f} {b + d_r + eps:.4f} {c_end - a:.4f} re W n "
                            f"{k_r:.6f} 0 0 1 {tx_r:.4f} 0 cm /{trim_form_name} Do Q"
                        )
                    for a, c_end in bottom_intervals:
                        bleed_ops.append(
                            f"q {a:.4f} {y0 - b:.4f} {c_end - a:.4f} {b + d_b + eps:.4f} re W n "
                            f"1 0 0 {k_b:.6f} 0 {ty_b:.4f} cm /{trim_form_name} Do Q"
                        )
                    for a, c_end in top_intervals:
                        bleed_ops.append(
                            f"q {a:.4f} {sy1 - eps:.4f} {c_end - a:.4f} {b + d_t + eps:.4f} re W n "
                            f"1 0 0 {k_t:.6f} 0 {ty_t:.4f} cm /{trim_form_name} Do Q"
                        )
            else:
                # Draw active corners first so edge strips cover inner overlap cleanly
                if need_b and need_l:
                    bleed_ops.append(
                        f"q {x0 - b:.4f} {y0 - b:.4f} {b + d_l + eps:.4f} {b + d_b + eps:.4f} re W n "
                        f"-1 0 0 -1 {2 * sx0 + eps:.4f} {2 * sy0 + eps:.4f} cm /{trim_form_name} Do Q"
                    )
                if need_b and need_r:
                    bleed_ops.append(
                        f"q {sx1 - eps:.4f} {y0 - b:.4f} {b + d_r + eps:.4f} {b + d_b + eps:.4f} re W n "
                        f"-1 0 0 -1 {2 * sx1 - eps:.4f} {2 * sy0 + eps:.4f} cm /{trim_form_name} Do Q"
                    )
                if need_t and need_l:
                    bleed_ops.append(
                        f"q {x0 - b:.4f} {sy1 - eps:.4f} {b + d_l + eps:.4f} {b + d_t + eps:.4f} re W n "
                        f"-1 0 0 -1 {2 * sx0 + eps:.4f} {2 * sy1 - eps:.4f} cm /{trim_form_name} Do Q"
                    )
                if need_t and need_r:
                    bleed_ops.append(
                        f"q {sx1 - eps:.4f} {sy1 - eps:.4f} {b + d_r + eps:.4f} {b + d_t + eps:.4f} re W n "
                        f"-1 0 0 -1 {2 * sx1 - eps:.4f} {2 * sy1 - eps:.4f} cm /{trim_form_name} Do Q"
                    )
                for a, c_end in left_intervals:
                    bleed_ops.append(
                        f"q {x0 - b:.4f} {a:.4f} {b + d_l + eps:.4f} {c_end - a:.4f} re W n "
                        f"-1 0 0 1 {2 * sx0 + eps:.4f} 0 cm /{trim_form_name} Do Q"
                    )
                for a, c_end in right_intervals:
                    bleed_ops.append(
                        f"q {sx1 - eps:.4f} {a:.4f} {b + d_r + eps:.4f} {c_end - a:.4f} re W n "
                        f"-1 0 0 1 {2 * sx1 - eps:.4f} 0 cm /{trim_form_name} Do Q"
                    )
                for a, c_end in bottom_intervals:
                    bleed_ops.append(
                        f"q {a:.4f} {y0 - b:.4f} {c_end - a:.4f} {b + d_b + eps:.4f} re W n "
                        f"1 0 0 -1 0 {2 * sy0 + eps:.4f} cm /{trim_form_name} Do Q"
                    )
                for a, c_end in top_intervals:
                    bleed_ops.append(
                        f"q {a:.4f} {sy1 - eps:.4f} {c_end - a:.4f} {b + d_t + eps:.4f} re W n "
                        f"1 0 0 -1 0 {2 * sy1 - eps:.4f} cm /{trim_form_name} Do Q"
                    )

            # Layer 2b: vanishing-line tangent extensions for slanted vector shapes
            for edge_name in ("left", "right", "bottom", "top"):
                for ext in tangent_exts.get(edge_name, []):
                    op = _build_tangent_extension_op(
                        edge_name,
                        ext,
                        trim_target,
                        bleed_pt,
                        eps,
                        new_h,
                        trim_form_name,
                    )
                    if op:
                        bleed_ops.append(op)

            bleed_ops.append("EMC")
            if len(bleed_ops) > 2:
                last_xref = page.get_contents()[-1]
                orig_stream = out.xref_stream(last_xref).decode("latin1")
                if d_l > 0.0 or d_r > 0.0 or d_t > 0.0 or d_b > 0.0:
                    orig_stream = (
                        f"q {sx0:.4f} {sy0:.4f} {sx1 - sx0:.4f} {sy1 - sy0:.4f} re W n\n"
                        f"{orig_stream}\nQ"
                    )
                combined_stream = "\n".join(bleed_ops) + "\n" + orig_stream
                out.update_stream(last_xref, combined_stream.encode("latin1"))

        page.set_trimbox(trim_target)
        page.set_bleedbox(bleed_rect)
        page.set_cropbox(page.mediabox)

    _replace_doc(doc, out)
    mode_label = "étirement vectoriel" if mode == "stretch" else "miroir vectoriel"
    return f"Fond perdu ({mode_label}, {bleed_mm} mm) généré sur {generated_count} page(s) ({preserved_count} préservée(s))."


def _register_colorspace(doc: fitz.Document, owner_xref: int, cs_name: str, cs_xref: int) -> None:
    """Safely register `/<cs_name> <cs_xref> 0 R` in `owner_xref`'s `/Resources/ColorSpace`."""
    rt, rv = doc.xref_get_key(owner_xref, "Resources")
    if rt == "xref":
        res_xref = int(rv.split()[0])
        ct, cv = doc.xref_get_key(res_xref, "ColorSpace")
        if ct == "xref":
            doc.xref_set_key(int(cv.split()[0]), cs_name, f"{cs_xref} 0 R")
        else:
            doc.xref_set_key(res_xref, f"ColorSpace/{cs_name}", f"{cs_xref} 0 R")
    else:
        ct, cv = doc.xref_get_key(owner_xref, "Resources/ColorSpace")
        if ct == "xref":
            doc.xref_set_key(int(cv.split()[0]), cs_name, f"{cs_xref} 0 R")
        else:
            doc.xref_set_key(owner_xref, f"Resources/ColorSpace/{cs_name}", f"{cs_xref} 0 R")


def _page_has_crop_marks(
    page: fitz.Page,
    trim_disp: fitz.Rect,
    bleed_disp: fitz.Rect,
) -> bool:
    """Return True if `page` already has margin space and visible marks strictly outside BleedBox."""
    avail_l = trim_disp.x0 - page.rect.x0
    avail_r = page.rect.x1 - trim_disp.x1
    avail_t = trim_disp.y0 - page.rect.y0
    avail_b = page.rect.y1 - trim_disp.y1
    if min(avail_l, avail_r, avail_t, avail_b) < 5.0 * MM_TO_PT:
        return False

    page_tol = fitz.Rect(
        page.rect.x0 - 1.0,
        page.rect.y0 - 1.0,
        page.rect.x1 + 1.0,
        page.rect.y1 + 1.0,
    )
    outer_count = 0
    for d in page.get_drawings():
        if d.get("type") not in ("s", "fs", "f"):
            continue
        r = fitz.Rect(d["rect"])
        if r.intersects(bleed_disp) or not page_tol.contains(r):
            continue
        if min(r.width, r.height) <= 2.0 and max(r.width, r.height) >= 2.0 * MM_TO_PT:
            outer_count += 1
            if outer_count >= 2:
                break
    if outer_count < 2:
        return False

    # Confirm marks actually render outside BleedBox (ignores unclipped Form XObject paths)
    pad = 1.5
    outer_bands = [
        fitz.Rect(page.rect.x0, page.rect.y0, bleed_disp.x0 - pad, page.rect.y1),
        fitz.Rect(bleed_disp.x1 + pad, page.rect.y0, page.rect.x1, page.rect.y1),
        fitz.Rect(page.rect.x0, page.rect.y0, page.rect.x1, bleed_disp.y0 - pad),
        fitz.Rect(page.rect.x0, bleed_disp.y1 + pad, page.rect.x1, page.rect.y1),
    ]
    visible_bands = 0
    for band in outer_bands:
        if band.width < 1.0 or band.height < 1.0:
            continue
        pix = page.get_pixmap(dpi=144, clip=band, alpha=False)
        if pix.width < 1 or pix.height < 1:
            continue
        arr = np.frombuffer(pix.samples, dtype=np.uint8)
        if int(arr.min()) < 245:
            visible_bands += 1
            if visible_bands >= 2:
                return True
    return False


def _step_add_crop_marks(doc: fitz.Document, params: Dict[str, Any]) -> str:
    offset_mm = max(0.0, float(params.get("offset_mm", 3.0)))
    length_mm = max(1.0, float(params.get("length_mm", 5.0)))
    stroke_pt = max(0.1, float(params.get("stroke_pt", 0.25)))
    margin_mm = max(0.0, float(params.get("margin_mm", 2.0)))
    registration_color = bool(params.get("registration_color", True))
    only_if_missing = bool(params.get("only_if_missing", False))

    offset_pt = offset_mm * MM_TO_PT
    length_pt = length_mm * MM_TO_PT
    min_avail_pt = (offset_mm + length_mm + 0.5) * MM_TO_PT
    needed_pt = (offset_mm + length_mm + margin_mm) * MM_TO_PT

    page_needs_marks: List[bool] = []
    needs_rebuild = False
    for i in range(doc.page_count):
        src = doc[i]
        disp_mat = page_display_matrix(src)
        trim_disp = src.trimbox * disp_mat
        bleed_disp = src.bleedbox * disp_mat
        has_marks = only_if_missing and _page_has_crop_marks(src, trim_disp, bleed_disp)
        page_needs_marks.append(not has_marks)
        if not has_marks:
            avail_l = trim_disp.x0 - src.rect.x0
            avail_r = src.rect.x1 - trim_disp.x1
            avail_t = trim_disp.y0 - src.rect.y0
            avail_b = src.rect.y1 - trim_disp.y1
            if min(avail_l, avail_r, avail_t, avail_b) < min_avail_pt:
                needs_rebuild = True

    if not any(page_needs_marks):
        return f"Traits de coupe déjà présents et préservés sur {doc.page_count} page(s)."

    if needs_rebuild:
        out = fitz.open()
        for i in range(doc.page_count):
            if not page_needs_marks[i]:
                out.insert_pdf(doc, from_page=i, to_page=i)
                continue
            src = doc[i]
            disp_mat = page_display_matrix(src)
            trim_disp = src.trimbox * disp_mat
            bleed_disp = src.bleedbox * disp_mat
            has_bleed = doc.xref_get_key(src.xref, "BleedBox")[0] != "null"

            avail_l = trim_disp.x0 - src.rect.x0
            avail_r = src.rect.x1 - trim_disp.x1
            avail_t = trim_disp.y0 - src.rect.y0
            avail_b = src.rect.y1 - trim_disp.y1

            pad_l = max(0.0, needed_pt - avail_l)
            pad_r = max(0.0, needed_pt - avail_r)
            pad_t = max(0.0, needed_pt - avail_t)
            pad_b = max(0.0, needed_pt - avail_b)

            new_w = src.rect.width + pad_l + pad_r
            new_h = src.rect.height + pad_t + pad_b
            page = out.new_page(width=new_w, height=new_h)
            full_target = fitz.Rect(pad_l, pad_t, pad_l + src.rect.width, pad_t + src.rect.height)
            page.show_pdf_page(full_target, doc, i, clip=src.rect)

            trim_target = fitz.Rect(
                trim_disp.x0 + pad_l,
                trim_disp.y0 + pad_t,
                trim_disp.x1 + pad_l,
                trim_disp.y1 + pad_t,
            )
            page.set_trimbox(trim_target)
            if has_bleed:
                bleed_target = fitz.Rect(
                    bleed_disp.x0 + pad_l,
                    bleed_disp.y0 + pad_t,
                    bleed_disp.x1 + pad_l,
                    bleed_disp.y1 + pad_t,
                )
                page.set_bleedbox(bleed_target)
            page.set_cropbox(page.mediabox)
        _replace_doc(doc, out)

    reg_cs_xref: Optional[int] = None
    if registration_color:
        reg_cs_xref = doc.get_new_xref()
        doc.update_object(
            reg_cs_xref,
            "[ /Separation /All /DeviceCMYK << /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [1 1 1 1] /N 1 >> ]",
        )

    added_count = 0
    for i in range(doc.page_count):
        if not page_needs_marks[i]:
            continue
        added_count += 1
        page = doc[i]
        trim_disp = page.trimbox * page_display_matrix(page)
        inv_tm = ~page.transformation_matrix

        segments_disp = [
            # Top-Left
            ((trim_disp.x0 - offset_pt - length_pt, trim_disp.y0), (trim_disp.x0 - offset_pt, trim_disp.y0)),
            ((trim_disp.x0, trim_disp.y0 - offset_pt - length_pt), (trim_disp.x0, trim_disp.y0 - offset_pt)),
            # Top-Right
            ((trim_disp.x1 + offset_pt, trim_disp.y0), (trim_disp.x1 + offset_pt + length_pt, trim_disp.y0)),
            ((trim_disp.x1, trim_disp.y0 - offset_pt - length_pt), (trim_disp.x1, trim_disp.y0 - offset_pt)),
            # Bottom-Left
            ((trim_disp.x0 - offset_pt - length_pt, trim_disp.y1), (trim_disp.x0 - offset_pt, trim_disp.y1)),
            ((trim_disp.x0, trim_disp.y1 + offset_pt), (trim_disp.x0, trim_disp.y1 + offset_pt + length_pt)),
            # Bottom-Right
            ((trim_disp.x1 + offset_pt, trim_disp.y1), (trim_disp.x1 + offset_pt + length_pt, trim_disp.y1)),
            ((trim_disp.x1, trim_disp.y1 + offset_pt), (trim_disp.x1, trim_disp.y1 + offset_pt + length_pt)),
        ]

        if reg_cs_xref is not None:
            _register_colorspace(doc, page.xref, "CS_PG_REG", reg_cs_xref)
            color_cmd = "/CS_PG_REG CS 1 SCN"
        else:
            color_cmd = "0 0 0 1 K"

        lines = [
            "q",
            f"{stroke_pt:.4f} w",
            "0 J",
            color_cmd,
        ]
        for (x1, y1), (x2, y2) in segments_disp:
            p1 = fitz.Point(x1, y1) * inv_tm
            p2 = fitz.Point(x2, y2) * inv_tm
            lines.append(f"{p1.x:.4f} {p1.y:.4f} m {p2.x:.4f} {p2.y:.4f} l S")
        lines.append("Q\n")

        page.wrap_contents()
        c_xrefs = page.get_contents()
        new_cx = doc.get_new_xref()
        doc.update_object(new_cx, "<<>>")
        doc.update_stream(new_cx, "\n".join(lines).encode("latin1"))
        doc.xref_set_key(
            page.xref,
            "Contents",
            "[" + " ".join(f"{cx} 0 R" for cx in [*c_xrefs, new_cx]) + "]",
        )

    preserved_count = doc.page_count - added_count
    color_label = "repérage /All" if registration_color else "noir 100% K"
    if preserved_count:
        return (
            f"Traits de coupe (hirondelles {length_mm} mm, décalage {offset_mm} mm, "
            f"{color_label}) ajoutés sur {added_count} page(s) ({preserved_count} préservée(s))."
        )
    return (
        f"Traits de coupe (hirondelles {length_mm} mm, décalage {offset_mm} mm, "
        f"{color_label}) ajoutés sur {doc.page_count} page(s)."
    )


def _step_convert_rgb_to_cmyk(doc: fitz.Document, params: Dict[str, Any]) -> str:
    convert_images = bool(params.get("convert_images", True))
    convert_vectors = bool(params.get("convert_vectors", True))
    raw_profile = str(params.get("profile", "") or "").strip()
    profile_id: Optional[str] = normalize_profile_id(raw_profile) if raw_profile else None
    img_converted = 0
    stream_ops_converted = 0

    if convert_images:
        # Collect SMask xrefs so we never treat an alpha mask as a color image
        smask_xrefs: Set[int] = set()
        for i in range(doc.page_count):
            for img in doc[i].get_images(full=True):
                if img[1] > 0:
                    smask_xrefs.add(img[1])

        seen_xrefs: Set[int] = set()
        for i in range(doc.page_count):
            page = doc[i]
            for img in page.get_image_info(xrefs=True):
                xref = int(img.get("xref", 0))
                cs_name = str(img.get("cs-name", "")).upper()
                if xref <= 0 or xref in seen_xrefs or xref in smask_xrefs:
                    continue
                if doc.xref_get_key(xref, "ImageMask")[1] == "true":
                    continue
                if "RGB" in cs_name or "LAB" in cs_name:
                    seen_xrefs.add(xref)
                    try:
                        pix = fitz.Pixmap(doc, xref)
                        if pix.alpha:
                            pix = fitz.Pixmap(fitz.csRGB, pix)
                        if pix.colorspace != fitz.csRGB:
                            pix = fitz.Pixmap(fitz.csRGB, pix)
                        pil_rgb = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                        if profile_id:
                            pil_cmyk, _ = convert_pil_rgb_to_cmyk(pil_rgb, profile_id)
                        else:
                            pil_cmyk = pil_rgb.convert("CMYK")
                        _update_image_xref_cmyk_inplace(doc, xref, pil_cmyk, quality=95)
                        img_converted += 1
                    except Exception:
                        continue

    if convert_vectors:
        for s_xref in _iter_all_content_and_form_xrefs(doc):
            try:
                raw = doc.xref_stream(s_xref).decode("latin1", errors="ignore")
                count_before = stream_ops_converted

                def _repl_rg(match: re.Match) -> str:
                    nonlocal stream_ops_converted
                    r, g, b = float(match.group(1)), float(match.group(2)), float(match.group(3))
                    op = match.group(4)
                    c, m, y, k = _rgb_to_cmyk_tuple(r, g, b, profile_id=profile_id)
                    new_op = "k" if op == "rg" else "K"
                    stream_ops_converted += 1
                    return f"{c} {m} {y} {k} {new_op}"

                # Replace outside PDF string literals (...)
                parts = re.split(r"(\((?:\\.|[^\\()])*\))", raw)
                for idx in range(0, len(parts), 2):
                    parts[idx] = re.sub(
                        r"(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(rg|RG)\b",
                        _repl_rg,
                        parts[idx],
                    )
                if stream_ops_converted > count_before:
                    doc.update_stream(s_xref, "".join(parts).encode("latin1"))
            except Exception:
                continue

    if profile_id:
        embed_output_intent(doc, profile_id)
        return f"Conversion RVB → CMJN ({profile_id}) terminée ({img_converted} image(s), {stream_ops_converted} opérateur(s) vectoriel/texte)."
    return f"Conversion RVB → CMJN terminée ({img_converted} image(s), {stream_ops_converted} opérateur(s) vectoriel/texte)."


def _step_convert_to_icc_profile(doc: fitz.Document, params: Dict[str, Any]) -> str:
    profile_id = normalize_profile_id(str(params.get("profile", "FOGRA51")))
    spec = COLOR_PROFILES[profile_id]
    convert_rgb = bool(params.get("convert_rgb", True))
    convert_cmyk_images = bool(params.get("convert_cmyk_images", True))
    do_embed_oi = bool(params.get("embed_output_intent", True))

    rgb_img_converted = 0
    cmyk_img_converted = 0
    stream_ops_converted = 0
    used_icc = False

    smask_xrefs: Set[int] = set()
    for i in range(doc.page_count):
        for img in doc[i].get_images(full=True):
            if img[1] > 0:
                smask_xrefs.add(img[1])

    seen_xrefs: Set[int] = set()
    for i in range(doc.page_count):
        page = doc[i]
        for img in page.get_image_info(xrefs=True):
            xref = int(img.get("xref", 0))
            cs_name = str(img.get("cs-name", "")).upper()
            if xref <= 0 or xref in seen_xrefs or xref in smask_xrefs:
                continue
            if doc.xref_get_key(xref, "ImageMask")[1] == "true":
                continue

            if convert_rgb and ("RGB" in cs_name or "LAB" in cs_name):
                seen_xrefs.add(xref)
                try:
                    pix = fitz.Pixmap(doc, xref)
                    if pix.alpha or pix.colorspace != fitz.csRGB:
                        pix = fitz.Pixmap(fitz.csRGB, pix)
                    pil_rgb = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    pil_cmyk, icc_ok = convert_pil_rgb_to_cmyk(pil_rgb, profile_id)
                    used_icc = used_icc or icc_ok
                    _update_image_xref_cmyk_inplace(doc, xref, pil_cmyk, quality=95)
                    rgb_img_converted += 1
                except Exception:
                    continue
            elif convert_cmyk_images and "CMYK" in cs_name:
                seen_xrefs.add(xref)
                try:
                    pix = fitz.Pixmap(doc, xref)
                    if pix.n != 4:
                        continue
                    src_icc = _extract_image_icc_bytes(doc, xref)
                    pil_cmyk = Image.frombytes("CMYK", [pix.width, pix.height], pix.samples)
                    new_cmyk, icc_ok = convert_pil_cmyk_to_profile(pil_cmyk, profile_id, source_icc_bytes=src_icc)
                    used_icc = used_icc or icc_ok
                    _update_image_xref_cmyk_inplace(doc, xref, new_cmyk, quality=95)
                    cmyk_img_converted += 1
                except Exception:
                    continue

    if convert_rgb:
        for s_xref in _iter_all_content_and_form_xrefs(doc):
            try:
                raw = doc.xref_stream(s_xref).decode("latin1", errors="ignore")
                count_before = stream_ops_converted

                def _repl_rg_icc(match: re.Match) -> str:
                    nonlocal stream_ops_converted
                    r, g, b = float(match.group(1)), float(match.group(2)), float(match.group(3))
                    op = match.group(4)
                    c, m, y, k = rgb_tuple_to_cmyk(r, g, b, profile_id=profile_id)
                    new_op = "k" if op == "rg" else "K"
                    stream_ops_converted += 1
                    return f"{c} {m} {y} {k} {new_op}"

                parts = re.split(r"(\((?:\\.|[^\\()])*\))", raw)
                for idx in range(0, len(parts), 2):
                    parts[idx] = re.sub(
                        r"(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(rg|RG)\b",
                        _repl_rg_icc,
                        parts[idx],
                    )
                if stream_ops_converted > count_before:
                    doc.update_stream(s_xref, "".join(parts).encode("latin1"))
            except Exception:
                continue

    icc_embedded = False
    if do_embed_oi:
        icc_embedded = embed_output_intent(doc, profile_id)

    mode_str = "ICC LittleCMS" if (used_icc or icc_embedded) else "GCR calibré"
    oi_str = f", OutputIntent {profile_id} intégré" if do_embed_oi else ""
    return (
        f"Profil {spec['name']} ({spec['paper_label']}, {mode_str}) appliqué : "
        f"{rgb_img_converted} image(s) RVB, {cmyk_img_converted} image(s) CMJN, "
        f"{stream_ops_converted} opérateur(s) vectoriel/texte{oi_str}."
    )


def _step_enforce_black_text(doc: fitz.Document, params: Dict[str, Any]) -> str:
    threshold = float(params.get("threshold", 0.15))
    fixed_ops = 0

    for s_xref in _iter_all_content_and_form_xrefs(doc):
        try:
            raw = doc.xref_stream(s_xref).decode("latin1", errors="ignore")
            parts = re.split(r"(\((?:\\.|[^\\()])*\))", raw)
            changed = False

            def _repl_rgb_black(match: re.Match) -> str:
                nonlocal fixed_ops, changed
                r, g, b = float(match.group(1)), float(match.group(2)), float(match.group(3))
                op = match.group(4)
                if max(r, g, b) <= threshold and max(abs(r - g), abs(g - b)) < 0.04:
                    fixed_ops += 1
                    changed = True
                    return f"0 0 0 1 {'k' if op == 'rg' else 'K'}"
                return match.group(0)

            def _repl_rich_cmyk(match: re.Match) -> str:
                nonlocal fixed_ops, changed
                c, m, y, k = float(match.group(1)), float(match.group(2)), float(match.group(3)), float(match.group(4))
                op = match.group(5)
                # Only convert balanced neutral rich blacks (never dark reds/blues/browns)
                if (
                    c > 0.25
                    and m > 0.25
                    and y > 0.25
                    and k > 0.35
                    and max(abs(c - m), abs(m - y), abs(c - y)) < 0.15
                ):
                    fixed_ops += 1
                    changed = True
                    return f"0 0 0 1 {op}"
                return match.group(0)

            for idx in range(0, len(parts), 2):
                seg = re.sub(
                    r"(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(rg|RG)\b",
                    _repl_rgb_black,
                    parts[idx],
                )
                seg = re.sub(
                    r"(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(k|K)\b",
                    _repl_rich_cmyk,
                    seg,
                )
                parts[idx] = seg

            if changed:
                doc.update_stream(s_xref, "".join(parts).encode("latin1"))
        except Exception:
            continue

    op_msg = ""
    if bool(params.get("overprint_black", True)):
        op_stats = apply_black_overprint_to_document(
            doc,
            overprint_fill=True,
            overprint_stroke=True,
        )
        op_msg = f" Surimpression activée ({op_stats['overprint_ops_added']} état(s) OP/op)."

    return f"Noir pur 100% K appliqué ({fixed_ops} opérateur(s) convertis).{op_msg}"


def _step_overprint_black(doc: fitz.Document, params: Dict[str, Any]) -> str:
    overprint_fill = bool(params.get("overprint_fill", True))
    overprint_stroke = bool(params.get("overprint_stroke", True))
    min_k = float(params.get("min_k", 0.98))
    stats = apply_black_overprint_to_document(
        doc,
        overprint_fill=overprint_fill,
        overprint_stroke=overprint_stroke,
        min_k=min_k,
    )
    return (
        f"Surimpression du noir 100% K activée : "
        f"{stats['overprint_ops_added']} opérateur(s) /ExtGState ajouté(s) sur {stats['streams_updated']} flux."
    )


def _step_downsample_images(doc: fitz.Document, params: Dict[str, Any]) -> str:
    target_dpi = float(params.get("target_dpi", 300))
    trigger_dpi = float(params.get("trigger_dpi", 360))
    resized = 0
    seen: Set[int] = set()

    for i in range(doc.page_count):
        page = doc[i]
        for img in page.get_image_info(xrefs=True):
            xref = int(img.get("xref", 0))
            if xref <= 0 or xref in seen:
                continue
            if doc.xref_get_key(xref, "ImageMask")[1] == "true":
                continue
            bbox = fitz.Rect(img.get("bbox", (0, 0, 0, 0)))
            pw, ph = int(img.get("width", 0)), int(img.get("height", 0))
            if bbox.width <= 0 or bbox.height <= 0 or pw <= 0 or ph <= 0:
                continue
            dpi_x = pw / (bbox.width / 72.0)
            dpi_y = ph / (bbox.height / 72.0)
            eff_dpi = min(dpi_x, dpi_y)
            if eff_dpi > trigger_dpi:
                seen.add(xref)
                scale = target_dpi / eff_dpi
                new_w = max(8, int(round(pw * scale)))
                new_h = max(8, int(round(ph * scale)))
                try:
                    pix = fitz.Pixmap(doc, xref)
                    mode = "CMYK" if pix.n == 4 else ("L" if pix.n == 1 else "RGB")
                    if pix.alpha:
                        pix = fitz.Pixmap(fitz.csRGB, pix)
                        mode = "RGB"
                    pil = Image.frombytes(mode, [pix.width, pix.height], pix.samples)
                    pil = pil.resize((new_w, new_h), Image.Resampling.LANCZOS)
                    _update_image_xref_resized_inplace(doc, xref, pil, quality=92)

                    # Keep attached SMask dimensions aligned with the resized image
                    smask_key = doc.xref_get_key(xref, "SMask")
                    if smask_key[0] == "xref":
                        sm_xref = int(smask_key[1].split()[0])
                        sm_pix = fitz.Pixmap(doc, sm_xref)
                        sm_pil = Image.frombytes("L", [sm_pix.width, sm_pix.height], sm_pix.samples)
                        sm_pil = sm_pil.resize((new_w, new_h), Image.Resampling.LANCZOS)
                        _update_image_xref_resized_inplace(doc, sm_xref, sm_pil, quality=92)

                    resized += 1
                except Exception:
                    continue
    return f"Rééchantillonnage à {int(target_dpi)} DPI : {resized} image(s) optimisée(s)."


def _step_clamp_tac(doc: fitz.Document, params: Dict[str, Any]) -> str:
    max_tac = float(params.get("max_tac", 300.0))
    clamped = 0
    seen: Set[int] = set()

    for i in range(doc.page_count):
        page = doc[i]
        for img in page.get_image_info(xrefs=True):
            xref = int(img.get("xref", 0))
            cs_name = str(img.get("cs-name", "")).upper()
            if xref <= 0 or xref in seen or "CMYK" not in cs_name:
                continue
            seen.add(xref)
            try:
                pix = fitz.Pixmap(doc, xref)
                if pix.n != 4:
                    continue
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 4).astype(np.float32)
                pct = arr * (100.0 / 255.0)
                total = pct.sum(axis=2)
                mask = total > max_tac
                if np.any(mask):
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
                    pil = Image.frombytes("CMYK", (pix.width, pix.height), out_arr.tobytes())
                    _update_image_xref_cmyk_inplace(doc, xref, pil, quality=95)
                    clamped += 1
            except Exception:
                continue
    return f"Limitation TAC ≤ {int(max_tac)}% appliquée sur {clamped} image(s) CMJN."


def _step_scale_or_center_page(doc: fitz.Document, params: Dict[str, Any]) -> str:
    tw_mm = float(params.get("target_width_mm", 210.0))
    th_mm = float(params.get("target_height_mm", 297.0))
    tw_pt = tw_mm * MM_TO_PT
    th_pt = th_mm * MM_TO_PT
    out = fitz.open()
    for i in range(doc.page_count):
        src = doc[i]
        page = out.new_page(width=tw_pt, height=th_pt)
        src_rect = src.trimbox * page_display_matrix(src)
        scale = min(tw_pt / src_rect.width, th_pt / src_rect.height)
        w = src_rect.width * scale
        h = src_rect.height * scale
        x0 = (tw_pt - w) / 2.0
        y0 = (th_pt - h) / 2.0
        target = fitz.Rect(x0, y0, x0 + w, y0 + h)
        page.show_pdf_page(target, doc, i, clip=src_rect)
        page.set_trimbox(page.mediabox)
    _replace_doc(doc, out)
    return f"Pages recentrées et adaptées au format {tw_mm}×{th_mm} mm."


def _strip_hidden_oc_blocks(stream_text: str, hidden_prop_names: Set[str]) -> Tuple[str, int]:
    """Remove balanced `/OC /Name BDC ... EMC` blocks for hidden layer resource names."""
    if not hidden_prop_names:
        return stream_text, 0
    lines = stream_text.splitlines(keepends=True)
    out_lines: List[str] = []
    skip_depth = 0
    removed = 0
    oc_pat = re.compile(r"/OC\s+/([^\s]+)\s+BDC\b")
    bdc_pat = re.compile(r"\bBDC\b")
    emc_pat = re.compile(r"\bEMC\b")

    for line in lines:
        if skip_depth == 0:
            m = oc_pat.search(line)
            if m and m.group(1) in hidden_prop_names:
                removed += 1
                skip_depth = 1 + max(0, len(bdc_pat.findall(line)) - 1) - len(emc_pat.findall(line))
                skip_depth = max(0, skip_depth)
                continue
            out_lines.append(line)
        else:
            skip_depth += len(bdc_pat.findall(line)) - len(emc_pat.findall(line))
            skip_depth = max(0, skip_depth)
    return "".join(out_lines), removed


def _step_remove_hidden_layers(doc: fitz.Document, params: Dict[str, Any]) -> str:
    ocgs = doc.get_ocgs() or {}
    hidden_xrefs = {xref for xref, info in ocgs.items() if not info.get("on", True)}
    if not hidden_xrefs:
        return "Aucun calque masqué trouvé."

    removed_blocks = 0
    for i in range(doc.page_count):
        page = doc[i]
        props_key = doc.xref_get_key(page.xref, "Resources/Properties")
        props_str = ""
        if props_key[0] == "xref":
            props_str = doc.xref_object(int(props_key[1].split()[0]), compressed=True)
        elif props_key[0] == "dict":
            props_str = props_key[1]

        hidden_names: Set[str] = set()
        for name, ref_num in re.findall(r"/([^\s/<>\[\]]+)\s+(\d+)\s+0\s+R", props_str):
            if int(ref_num) in hidden_xrefs:
                hidden_names.add(name)

        if hidden_names:
            for c_xref in page.get_contents():
                try:
                    raw = doc.xref_stream(c_xref).decode("latin1", errors="ignore")
                    cleaned, cnt = _strip_hidden_oc_blocks(raw, hidden_names)
                    if cnt > 0:
                        doc.update_stream(c_xref, cleaned.encode("latin1"))
                        removed_blocks += cnt
                except Exception:
                    continue

    # Remove hidden OCGs from Catalog/OCProperties so Acrobat no longer lists them
    cat_xref = doc.pdf_catalog()
    cat_str = doc.xref_object(cat_xref, compressed=True)
    for hx in hidden_xrefs:
        cat_str = re.sub(rf"\b{hx}\s+0\s+R\b", "", cat_str)
    try:
        doc.update_object(cat_xref, cat_str)
    except Exception:
        pass

    return f"{len(hidden_xrefs)} calque(s) masqué(s) supprimé(s) ({removed_blocks} bloc(s) retiré(s))."


def _step_convert_spots_to_cmyk(doc: fitz.Document, params: Dict[str, Any]) -> str:
    from .pdf_object_editor import convert_document_spots_to_cmyk

    spot_names = params.get("spot_names")
    if isinstance(spot_names, str):
        spot_names = [s.strip() for s in spot_names.split(",") if s.strip()]
    res = convert_document_spots_to_cmyk(doc, spot_names=spot_names)
    if not res["spots_converted"]:
        return "Aucun ton direct à convertir."
    spots_str = ", ".join(res["spots_converted"])
    return (
        f"{len(res['spots_converted'])} ton(s) direct(s) converti(s) en CMJN vectoriel "
        f"({spots_str} · {res['ops_converted']} opérateur(s), {res['images_converted']} image(s))."
    )


def _step_rename_spot_color(doc: fitz.Document, params: Dict[str, Any]) -> str:
    old_name = str(params.get("old_name", "")).strip()
    new_name = str(params.get("new_name", "")).strip()
    if not old_name or not new_name:
        return "Nom de ton direct source ou cible manquant."
    old_pdf = old_name.replace(" ", "#20")
    new_pdf = new_name.replace(" ", "#20")
    renamed = 0
    for xref in range(1, doc.xref_length()):
        try:
            obj_str = doc.xref_object(xref, compressed=True)
            if f"/Separation /{old_pdf}" in obj_str or f"/Separation/{old_pdf}" in obj_str:
                updated = obj_str.replace(f"/Separation /{old_pdf}", f"/Separation /{new_pdf}").replace(
                    f"/Separation/{old_pdf}", f"/Separation /{new_pdf}"
                )
                doc.update_object(xref, updated)
                renamed += 1
        except Exception:
            continue
    return f"Ton direct « {old_name} » renommé en « {new_name} » ({renamed} occurrence(s))."


def _step_flatten_transparencies(doc: fitz.Document, params: Dict[str, Any]) -> str:
    dpi = int(params.get("dpi", 300))
    out = fitz.open()
    for i in range(doc.page_count):
        src = doc[i]
        disp_mat = page_display_matrix(src)
        pix = src.get_pixmap(colorspace=fitz.csCMYK, dpi=dpi, alpha=False)
        pil = Image.frombytes("CMYK", [pix.width, pix.height], pix.samples)
        buf = io.BytesIO()
        pil.save(buf, format="JPEG", quality=95)
        page = out.new_page(width=src.rect.width, height=src.rect.height)
        page.insert_image(page.rect, stream=buf.getvalue())
        try:
            trim_d = (src.trimbox * disp_mat) & page.mediabox
            bleed_d = (src.bleedbox * disp_mat) & page.mediabox
            if not trim_d.is_empty:
                page.set_trimbox(trim_d)
            if not bleed_d.is_empty:
                page.set_bleedbox(bleed_d)
        except Exception:
            pass
    _replace_doc(doc, out)
    return f"Aplatissement CMJN ({dpi} DPI) effectué sur {doc.page_count} page(s)."


def _step_fix_barcodes_pure_black(doc: fitz.Document, params: Dict[str, Any]) -> str:
    from engine.barcode_checker import fix_document_barcodes_pure_black

    res = fix_document_barcodes_pure_black(doc)
    total = res["fixed_vector_barcodes"] + res["fixed_raster_barcodes"]
    if total == 0:
        return "Aucun code-barres ou QR à corriger (déjà conforme ou absent)."
    return (
        f"{total} code(s)-barres / QR converti(s) en 100 % Noir pur (+ surimpression) "
        f"({res['fixed_vector_barcodes']} vectoriel(s), {res['fixed_raster_barcodes']} image(s))."
    )


def _step_outline_fonts(doc: fitz.Document, params: Dict[str, Any]) -> str:
    from engine.pdf_object_editor import outline_document_fonts

    res = outline_document_fonts(doc)
    if res["glyphs_outlined"] == 0:
        return "Aucun texte actif à vectoriser dans le document."
    return (
        f"{res['glyphs_outlined']} glyphe(s) vectorisé(s) en tracés Bézier sur "
        f"{res['pages_outlined']} page(s) (polices supprimées)."
    )


def _replace_doc(target: fitz.Document, source: fitz.Document) -> None:
    """Replace all pages of `target` with pages from `source` in-memory."""
    while target.page_count > 0:
        target.delete_page(0)
    target.insert_pdf(source)
    source.close()


STEP_HANDLERS: Dict[str, Callable[[fitz.Document, Dict[str, Any]], str]] = {
    "set_page_boxes": _step_set_page_boxes,
    "add_bleed_mirror": _step_add_bleed_mirror,
    "add_crop_marks": _step_add_crop_marks,
    "convert_rgb_to_cmyk": _step_convert_rgb_to_cmyk,
    "convert_to_icc_profile": _step_convert_to_icc_profile,
    "enforce_black_text": _step_enforce_black_text,
    "overprint_black": _step_overprint_black,
    "downsample_images": _step_downsample_images,
    "clamp_tac": _step_clamp_tac,
    "scale_or_center_page": _step_scale_or_center_page,
    "remove_hidden_layers": _step_remove_hidden_layers,
    "convert_spots_to_cmyk": _step_convert_spots_to_cmyk,
    "rename_spot_color": _step_rename_spot_color,
    "flatten_transparencies": _step_flatten_transparencies,
    "fix_barcodes_pure_black": _step_fix_barcodes_pure_black,
    "outline_fonts": _step_outline_fonts,
}


def load_action_lists(custom_dir: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    lists = {k: json.loads(json.dumps(v)) for k, v in BUILTIN_ACTION_LISTS.items()}
    if custom_dir and custom_dir.exists():
        for file in sorted(custom_dir.glob("*.json")):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                aid = data.get("id") or file.stem
                data["id"] = aid
                data["custom"] = True
                lists[aid] = data
            except Exception:
                continue
    return lists


def save_custom_action_list(custom_dir: Path, action_list: Dict[str, Any]) -> Dict[str, Any]:
    custom_dir.mkdir(parents=True, exist_ok=True)
    aid = action_list.get("id") or "custom_action_list"
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in aid)
    saved = {**action_list, "id": safe_id, "custom": True}
    (custom_dir / f"{safe_id}.json").write_text(json.dumps(saved, indent=2, ensure_ascii=False), encoding="utf-8")
    return saved


STEP_PROGRESS_LABELS: Dict[str, str] = {
    **{c["action"]: c["label"] for c in ACTION_CATALOG},
    "add_bleed_mirror": "Génération du fond perdu (Miroir)",
    "add_crop_marks": "Ajout des traits de coupe (Hirondelles)",
    "convert_rgb_to_cmyk": "Conversion RVB → CMJN",
    "convert_to_icc_profile": "Conversion profil ICC (FOGRA51 / FOGRA52)",
    "enforce_black_text": "Passage du noir en 100% K et surimpression",
    "overprint_black": "Activation de la surimpression du noir 100% K",
    "remove_hidden_layers": "Suppression des calques masqués (OCG)",
}


def run_action_list(
    input_path: str | Path,
    steps: List[Dict[str, Any]],
    output_path: Optional[str | Path] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """
    Execute an ordered list of Action List steps on `input_path` and write to `output_path`.
    Never overwrites input_path unless output_path == input_path explicitly.
    """
    def emit(payload: Dict[str, Any]) -> None:
        if progress_cb:
            try:
                progress_cb(payload)
            except Exception:
                pass

    src = Path(input_path)
    out_path = Path(output_path) if output_path else src.with_name(f"{src.stem}_fixed.pdf")

    doc = fitz.open(str(src))
    total_steps = len(steps)
    emit(
        {
            "stage": "opening",
            "label": "Ouverture du PDF source…",
            "detail": f"{doc.page_count} page(s)",
            "step_index": 0,
            "total_steps": total_steps,
            "percent": 5,
        }
    )
    logs: List[Dict[str, Any]] = []

    for idx, step in enumerate(steps):
        action_name = step.get("action", "")
        params = step.get("params", {}) or {}
        step_label = STEP_PROGRESS_LABELS.get(action_name, action_name)
        pct = 10 + int(75 * (idx / max(1, total_steps)))
        emit(
            {
                "stage": "fixing",
                "action": action_name,
                "label": step_label,
                "detail": f"Étape {idx + 1} / {max(1, total_steps)} sur {doc.page_count} page(s)…",
                "step_index": idx,
                "total_steps": total_steps,
                "percent": pct,
            }
        )
        handler = STEP_HANDLERS.get(action_name)
        if not handler:
            logs.append({"step": idx + 1, "action": action_name, "status": "skipped", "message": "Action inconnue."})
            continue
        msg = handler(doc, params)
        logs.append({"step": idx + 1, "action": action_name, "status": "done", "message": msg})

    emit(
        {
            "stage": "saving",
            "label": "Enregistrement du PDF corrigé…",
            "detail": out_path.name,
            "step_index": total_steps,
            "total_steps": total_steps,
            "percent": 92,
        }
    )
    safe_save_pdf(doc, src, out_path, garbage=4)
    emit(
        {
            "stage": "saved",
            "label": "PDF corrigé enregistré",
            "detail": out_path.name,
            "step_index": total_steps,
            "total_steps": total_steps,
            "percent": 100,
        }
    )

    return {
        "input_path": str(src),
        "output_path": str(out_path),
        "steps_executed": len(logs),
        "logs": logs,
    }
