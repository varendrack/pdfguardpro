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
from PIL import Image, ImageOps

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
        "description": "Papier couché (ISO 12647-2) : fond perdu 3 mm, conversion CMJN FOGRA51 (PSO Coated v3), noir texte 100% K en surimpression, TAC ≤ 300%, OutputIntent FOGRA51 et suppression calques masqués.",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0, "margin_mm": 5.0, "only_if_missing": True}},
            {"action": "convert_to_icc_profile", "params": {"profile": "FOGRA51", "convert_rgb": True, "convert_cmyk_images": True, "embed_output_intent": True}},
            {"action": "enforce_black_text", "params": {"threshold": 0.15}},
            {"action": "clamp_tac", "params": {"max_tac": 300.0}},
            {"action": "remove_hidden_layers", "params": {}},
        ],
    },
    "prepare_fogra52_uncoated": {
        "id": "prepare_fogra52_uncoated",
        "name": "Préparer Papier Offset / Non couché — FOGRA52 (PSO Uncoated v3)",
        "description": "Papier offset / non couché (ISO 12647-2) : fond perdu 3 mm, conversion CMJN FOGRA52 (PSO Uncoated v3), noir texte 100% K en surimpression, TAC ≤ 300%, OutputIntent FOGRA52 et suppression calques masqués.",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0, "margin_mm": 5.0, "only_if_missing": True}},
            {"action": "convert_to_icc_profile", "params": {"profile": "FOGRA52", "convert_rgb": True, "convert_cmyk_images": True, "embed_output_intent": True}},
            {"action": "enforce_black_text", "params": {"threshold": 0.15}},
            {"action": "clamp_tac", "params": {"max_tac": 300.0}},
            {"action": "remove_hidden_layers", "params": {}},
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
        "description": "Ajoute 3 mm de fond perdu autour du format fini par extension miroir et met à jour TrimBox & BleedBox.",
        "steps": [
            {"action": "add_bleed_mirror", "params": {"bleed_mm": 3.0}},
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
        "label": "Générer fond perdu (Miroir)",
        "description": "Étend les bords de la TrimBox par effet miroir dans la BleedBox.",
        "default_params": {"bleed_mm": 3.0, "only_if_missing": False},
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


def _step_add_bleed_mirror(doc: fitz.Document, params: Dict[str, Any]) -> str:
    bleed_mm = float(params.get("bleed_mm", 3.0))
    bleed_pt = bleed_mm * MM_TO_PT
    margin_pt = max(float(params.get("margin_mm", 5.0)) * MM_TO_PT, bleed_pt + 2.0)
    only_if_missing = bool(params.get("only_if_missing", False))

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

        # Layer 1 (bottom): full source page preserving all crop marks & marks outside BleedBox
        full_target = fitz.Rect(pad_l, pad_t, pad_l + src.rect.width, pad_t + src.rect.height)
        page.show_pdf_page(full_target, doc, i, clip=src.rect)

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

        # Layer 2 (middle): mirrored bleed raster strictly inside BleedBox
        pix = src.get_pixmap(dpi=300, clip=trim_disp, alpha=False)
        pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        px_per_pt = pix.width / tw if tw > 0 else (300.0 / 72.0)
        strip_px = max(4, int(round(bleed_pt * px_per_pt)))
        strip_px = min(strip_px, pil_img.width // 2, pil_img.height // 2)

        if strip_px >= 2:
            left_strip = ImageOps.mirror(pil_img.crop((0, 0, strip_px, pil_img.height)))
            right_strip = ImageOps.mirror(pil_img.crop((pil_img.width - strip_px, 0, pil_img.width, pil_img.height)))
            top_strip = ImageOps.flip(pil_img.crop((0, 0, pil_img.width, strip_px)))
            bot_strip = ImageOps.flip(pil_img.crop((0, pil_img.height - strip_px, pil_img.width, pil_img.height)))

            canvas = Image.new("RGB", (pil_img.width + 2 * strip_px, pil_img.height + 2 * strip_px), (255, 255, 255))
            canvas.paste(left_strip, (0, strip_px))
            canvas.paste(right_strip, (strip_px + pil_img.width, strip_px))
            canvas.paste(top_strip, (strip_px, 0))
            canvas.paste(bot_strip, (strip_px, strip_px + pil_img.height))
            canvas.paste(ImageOps.flip(left_strip.crop((0, 0, strip_px, strip_px))), (0, 0))
            canvas.paste(ImageOps.flip(right_strip.crop((0, 0, strip_px, strip_px))), (strip_px + pil_img.width, 0))
            canvas.paste(ImageOps.flip(left_strip.crop((0, pil_img.height - strip_px, strip_px, pil_img.height))), (0, strip_px + pil_img.height))
            canvas.paste(ImageOps.flip(right_strip.crop((0, pil_img.height - strip_px, strip_px, pil_img.height))), (strip_px + pil_img.width, strip_px + pil_img.height))

            buf = io.BytesIO()
            canvas.convert("CMYK").save(buf, format="JPEG", quality=95)
            page.insert_image(bleed_rect, stream=buf.getvalue(), overlay=True)

        # Layer 3 (top): crisp vector artwork inside TrimBox
        page.show_pdf_page(trim_target, doc, i, clip=trim_disp, overlay=True)
        page.set_trimbox(trim_target)
        page.set_bleedbox(bleed_rect)
        page.set_cropbox(page.mediabox)

    _replace_doc(doc, out)
    return f"Fond perdu miroir ({bleed_mm} mm) généré sur {generated_count} page(s) ({preserved_count} préservée(s))."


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


def _step_add_crop_marks(doc: fitz.Document, params: Dict[str, Any]) -> str:
    offset_mm = max(0.0, float(params.get("offset_mm", 3.0)))
    length_mm = max(1.0, float(params.get("length_mm", 5.0)))
    stroke_pt = max(0.1, float(params.get("stroke_pt", 0.25)))
    margin_mm = max(0.0, float(params.get("margin_mm", 2.0)))
    registration_color = bool(params.get("registration_color", True))

    offset_pt = offset_mm * MM_TO_PT
    length_pt = length_mm * MM_TO_PT
    min_avail_pt = (offset_mm + length_mm + 0.5) * MM_TO_PT
    needed_pt = (offset_mm + length_mm + margin_mm) * MM_TO_PT

    needs_rebuild = False
    for i in range(doc.page_count):
        src = doc[i]
        disp_mat = page_display_matrix(src)
        trim_disp = src.trimbox * disp_mat
        avail_l = trim_disp.x0 - src.rect.x0
        avail_r = src.rect.x1 - trim_disp.x1
        avail_t = trim_disp.y0 - src.rect.y0
        avail_b = src.rect.y1 - trim_disp.y1
        if min(avail_l, avail_r, avail_t, avail_b) < min_avail_pt:
            needs_rebuild = True
            break

    if needs_rebuild:
        out = fitz.open()
        for i in range(doc.page_count):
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

    for i in range(doc.page_count):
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

    color_label = "repérage /All" if registration_color else "noir 100% K"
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
    converted = 0
    for xref in range(1, doc.xref_length()):
        try:
            obj_str = doc.xref_object(xref, compressed=True)
            if "/Separation" in obj_str:
                converted += 1
        except Exception:
            continue
    if converted == 0:
        return "Aucun ton direct à convertir."
    return _step_flatten_transparencies(doc, {"dpi": 300}) + f" ({converted} séparation(s) convertie(s) en CMJN)."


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
