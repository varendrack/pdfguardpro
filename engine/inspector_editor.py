"""
Inspector rendering & targeted editing helpers (PrintGuard Pro):
- Renders crisp page previews + TAC (ink coverage) heatmap overlays as PNG bytes.
- Applies targeted edits to a specific page (edit boxes in mm, clear annotations).
"""
from __future__ import annotations

import io
from pathlib import Path
from typing import Dict, Optional

import fitz
import numpy as np
from PIL import Image

from .pdf_analyzer import MM_TO_PT, page_display_matrix, safe_save_pdf


def render_page_png(
    file_path: str | Path,
    page_num: int = 1,
    dpi: int = 130,
    tac_overlay: bool = False,
    tac_limit: float = 300.0,
) -> bytes:
    """Render a PDF page to PNG, optionally compositing a TAC ink-limit heatmap."""
    doc = fitz.open(str(file_path))
    idx = max(0, min(doc.page_count - 1, page_num - 1))
    page = doc[idx]

    rgb_pix = page.get_pixmap(dpi=dpi, alpha=False)
    base = Image.frombytes("RGB", [rgb_pix.width, rgb_pix.height], rgb_pix.samples).convert("RGBA")

    if tac_overlay:
        cmyk_pix = page.get_pixmap(colorspace=fitz.csCMYK, dpi=dpi, alpha=False)
        arr = np.frombuffer(cmyk_pix.samples, dtype=np.uint8).reshape(cmyk_pix.h, cmyk_pix.w, 4)
        tac = (arr.astype(np.float32) * (100.0 / 255.0)).sum(axis=2)

        heat = np.zeros((cmyk_pix.h, cmyk_pix.w, 4), dtype=np.uint8)
        warn_mask = (tac > (tac_limit - 30.0)) & (tac <= tac_limit)
        crit_mask = tac > tac_limit
        heat[warn_mask] = [245, 158, 11, 130]
        heat[crit_mask] = [239, 68, 68, 185]

        heat_img = Image.fromarray(heat)
        if heat_img.size != base.size:
            heat_img = heat_img.resize(base.size, Image.Resampling.NEAREST)
        base = Image.alpha_composite(base, heat_img)

    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG")
    doc.close()
    return out.getvalue()


def update_page_boxes_mm(
    input_path: str | Path,
    page_num: int,
    trim_mm: Optional[Dict[str, float]] = None,
    bleed_margin_mm: Optional[float] = None,
    output_path: Optional[str | Path] = None,
) -> Path:
    """Edit TrimBox & BleedBox on a specific page (display coordinates in mm) safely into output_path."""
    src = Path(input_path)
    out = Path(output_path) if output_path else src.with_name(f"{src.stem}_edited.pdf")
    doc = fitz.open(str(src))
    idx = max(0, min(doc.page_count - 1, page_num - 1))
    page = doc[idx]

    disp_mat = page_display_matrix(page)
    inv_mat = ~disp_mat
    mediabox = page.mediabox
    trim_disp = page.trimbox * disp_mat

    if trim_mm:
        x0 = float(trim_mm.get("x0", 0)) * MM_TO_PT
        y0 = float(trim_mm.get("y0", 0)) * MM_TO_PT
        w = float(trim_mm.get("width_mm", trim_disp.width / MM_TO_PT)) * MM_TO_PT
        h = float(trim_mm.get("height_mm", trim_disp.height / MM_TO_PT)) * MM_TO_PT
        trim_disp = fitz.Rect(x0, y0, x0 + w, y0 + h) & page.rect
        trim_pdf = (trim_disp * inv_mat) & mediabox
        if not trim_pdf.is_empty:
            page.set_trimbox(trim_pdf)

    if bleed_margin_mm is not None:
        b_pt = float(bleed_margin_mm) * MM_TO_PT
        bleed_disp = fitz.Rect(
            trim_disp.x0 - b_pt,
            trim_disp.y0 - b_pt,
            trim_disp.x1 + b_pt,
            trim_disp.y1 + b_pt,
        ) & page.rect
        bleed_pdf = (bleed_disp * inv_mat) & mediabox
        if not bleed_pdf.is_empty:
            page.set_bleedbox(bleed_pdf)

    return safe_save_pdf(doc, src, out, garbage=3)


def clear_preflight_annotations(
    input_path: str | Path,
    output_path: Optional[str | Path] = None,
) -> Path:
    """Remove PrintGuard Pro preflight annotations from a PDF."""
    src = Path(input_path)
    out = Path(output_path) if output_path else src.with_name(f"{src.stem}_clean.pdf")
    doc = fitz.open(str(src))
    for page in doc:
        for annot in list(page.annots() or []):
            info = annot.info or {}
            if str(info.get("title", "")).startswith("PrintGuard Pro"):
                page.delete_annot(annot)
    return safe_save_pdf(doc, src, out, garbage=3)
