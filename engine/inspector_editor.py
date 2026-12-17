"""
Inspector rendering & targeted editing helpers (PrintGuard Pro):
- Renders crisp page previews + TAC (ink coverage) heatmap overlays as PNG bytes.
- Applies targeted edits to a specific page (edit boxes in mm, clear annotations).
"""
from __future__ import annotations

from collections import OrderedDict
import io
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import fitz
import numpy as np
from PIL import Image
from pymupdf import mupdf

from .pdf_analyzer import MM_TO_PT, page_display_matrix, safe_save_pdf
from .pdf_overprint import (
    _parse_dict_name_entries,
    _resolve_subdict_str,
    extract_extgstate_overprint_map,
)

_SEP_CACHE_LOCK = threading.Lock()
_SEP_CACHE: "OrderedDict[Tuple[str, int, int, int], Dict[str, Any]]" = OrderedDict()
_MAX_SEP_CACHE = 6


def _page_uses_any_overprint(doc: fitz.Document, page: fitz.Page) -> bool:
    """Return True when `page` (or any nested Form XObject) declares OP or op overprint."""
    try:
        if mupdf.fz_page_uses_overprint(page.this):
            return True
    except Exception:
        pass

    visited: set[int] = set()
    queue = [page.xref]
    while queue:
        owner = queue.pop(0)
        if owner in visited:
            continue
        visited.add(owner)
        ext_map = extract_extgstate_overprint_map(doc, owner)
        if any(gs.get("OP") or gs.get("op") for gs in ext_map.values()):
            return True
        xo_str = _resolve_subdict_str(doc, owner, "XObject")
        if xo_str:
            for _, val in _parse_dict_name_entries(xo_str):
                parts = val.strip().split()
                if len(parts) == 3 and parts[2] == "R" and parts[0].isdigit():
                    xo_xref = int(parts[0])
                    if xo_xref not in visited:
                        try:
                            obj_str = doc.xref_object(xo_xref, compressed=True)
                            if "/Subtype /Form" in obj_str or "/Subtype/Form" in obj_str:
                                queue.append(xo_xref)
                        except Exception:
                            pass
    return False


def render_page_png_from_doc(
    doc: fitz.Document,
    page_num: int = 1,
    dpi: int = 130,
    tac_overlay: bool = False,
    tac_limit: float = 300.0,
) -> bytes:
    """
    Render a PDF page from an open `fitz.Document` to PNG bytes, simulating overprint
    when the page uses OP/op and optionally compositing a TAC ink-limit heatmap.
    """
    idx = max(0, min(doc.page_count - 1, page_num - 1))
    page = doc[idx]

    base: Optional[Image.Image] = None
    cmyk_arr: Optional[np.ndarray] = None
    cmyk_size: Optional[Tuple[int, int]] = None

    uses_overprint = _page_uses_any_overprint(doc, page)

    if uses_overprint:
        try:
            seps = mupdf.fz_page_separations(page.this) or mupdf.fz_new_separations(0)
            scale = float(dpi) / 72.0
            fz_pix = mupdf.fz_new_pixmap_from_page_with_separations(
                page.this,
                mupdf.FzMatrix(scale, 0, 0, scale, 0, 0),
                mupdf.fz_device_cmyk(),
                seps,
                0,
            )
            cmyk_pm = fitz.Pixmap(fz_pix)
            rgb_pm = fitz.Pixmap(fitz.csRGB, cmyk_pm)
            rgb_mode = "RGBA" if rgb_pm.n == 4 else "RGB"
            base = Image.frombytes(rgb_mode, [rgb_pm.width, rgb_pm.height], rgb_pm.samples).convert("RGBA")
            if tac_overlay and cmyk_pm.n >= 4:
                cmyk_arr = np.frombuffer(cmyk_pm.samples, dtype=np.uint8).reshape(
                    cmyk_pm.h, cmyk_pm.w, cmyk_pm.n
                )[:, :, :4]
                cmyk_size = (cmyk_pm.w, cmyk_pm.h)
        except Exception:
            base = None
            cmyk_arr = None
            cmyk_size = None

    if base is None:
        rgb_pix = page.get_pixmap(dpi=dpi, alpha=False)
        base = Image.frombytes("RGB", [rgb_pix.width, rgb_pix.height], rgb_pix.samples).convert("RGBA")

    if tac_overlay:
        if cmyk_arr is None or cmyk_size is None:
            cmyk_pix = page.get_pixmap(colorspace=fitz.csCMYK, dpi=dpi, alpha=False)
            cmyk_arr = np.frombuffer(cmyk_pix.samples, dtype=np.uint8).reshape(cmyk_pix.h, cmyk_pix.w, 4)
            cmyk_size = (cmyk_pix.w, cmyk_pix.h)
        tac = (cmyk_arr.astype(np.float32) * (100.0 / 255.0)).sum(axis=2)

        heat = np.zeros((cmyk_size[1], cmyk_size[0], 4), dtype=np.uint8)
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
    return out.getvalue()


def render_page_png(
    file_path: str | Path,
    page_num: int = 1,
    dpi: int = 130,
    tac_overlay: bool = False,
    tac_limit: float = 300.0,
) -> bytes:
    """Render a PDF page to PNG, optionally compositing a TAC ink-limit heatmap."""
    doc = fitz.open(str(file_path))
    try:
        return render_page_png_from_doc(
            doc,
            page_num=page_num,
            dpi=dpi,
            tac_overlay=tac_overlay,
            tac_limit=tac_limit,
        )
    finally:
        doc.close()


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


def _cmyk_to_hex(c: float, m: float, y: float, k: float) -> str:
    r = max(0, min(255, int(round((1.0 - c) * (1.0 - k) * 255.0))))
    g = max(0, min(255, int(round((1.0 - m) * (1.0 - k) * 255.0))))
    b = max(0, min(255, int(round((1.0 - y) * (1.0 - k) * 255.0))))
    return f"#{r:02x}{g:02x}{b:02x}"


def _resolve_page_spot_alt_cmyk(doc: fitz.Document, page: fitz.Page) -> Dict[str, List[float]]:
    from .pdf_object_editor import extract_detailed_colorspace_map

    out: Dict[str, List[float]] = {}
    visited: set[int] = set()
    queue = [page.xref]
    while queue:
        owner = queue.pop(0)
        if owner in visited:
            continue
        visited.add(owner)
        cs_map = extract_detailed_colorspace_map(doc, owner)
        for info in cs_map.values():
            if info.get("kind") == "Spot" and info.get("spot_name"):
                sname = info["spot_name"]
                if sname not in out and info.get("alt_cmyk"):
                    out[sname] = [float(x) for x in info["alt_cmyk"][:4]]
        xo_str = _resolve_subdict_str(doc, owner, "XObject")
        if xo_str:
            for _, val in _parse_dict_name_entries(xo_str):
                parts = val.strip().split()
                if len(parts) == 3 and parts[2] == "R" and parts[0].isdigit():
                    xo_xref = int(parts[0])
                    if xo_xref not in visited:
                        try:
                            obj_str = doc.xref_object(xo_xref, compressed=True)
                            if "/Subtype /Form" in obj_str or "/Subtype/Form" in obj_str:
                                queue.append(xo_xref)
                        except Exception:
                            pass
    return out


def _get_page_separation_stack(
    file_path: str | Path,
    page_num: int = 1,
    dpi: int = 96,
) -> Dict[str, Any]:
    """
    Render page into a multi-channel `(H, W, 4 + n_spots)` uint8 array where channels
    0..3 are C, M, Y, K and 4.. are individual Separation spot plates, cached by file mtime.
    """
    src = Path(file_path).resolve()
    try:
        mtime_ns = src.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    cache_key = (str(src), mtime_ns, int(page_num), int(dpi))
    with _SEP_CACHE_LOCK:
        hit = _SEP_CACHE.get(cache_key)
        if hit is not None:
            _SEP_CACHE.move_to_end(cache_key)
            return hit

    doc = fitz.open(str(src))
    try:
        idx = max(0, min(doc.page_count - 1, page_num - 1))
        page = doc[idx]
        page_rect = page.rect
        spot_alts = _resolve_page_spot_alt_cmyk(doc, page)

        seps = mupdf.fz_page_separations(page.this)
        if seps is None:
            seps = mupdf.fz_new_separations(0)
        n_seps = int(mupdf.fz_count_separations(seps))
        spot_names: List[str] = []
        for i in range(n_seps):
            raw_name = mupdf.fz_separation_name(seps, i)
            sname = raw_name.decode("utf-8", errors="replace") if isinstance(raw_name, bytes) else str(raw_name)
            spot_names.append(sname)
            mupdf.fz_set_separation_behavior(seps, i, mupdf.FZ_SEPARATION_SPOT)

        scale = float(dpi) / 72.0
        fz_pix = mupdf.fz_new_pixmap_from_page_with_separations(
            page.this,
            mupdf.FzMatrix(scale, 0, 0, scale, 0, 0),
            mupdf.fz_device_cmyk(),
            seps,
            0,
        )
        w, h, n_ch, stride = fz_pix.w(), fz_pix.h(), fz_pix.n(), fz_pix.stride()
        mv = fz_pix.fz_pixmap_samples_memoryview()
        raw_buf = np.frombuffer(mv, dtype=np.uint8)
        if stride == w * n_ch:
            arr = raw_buf.reshape(h, w, n_ch)[:, :, : 4 + n_seps].copy()
        else:
            arr = raw_buf.reshape(h, stride)[:, : w * n_ch].reshape(h, w, n_ch)[:, :, : 4 + n_seps].copy()

        process_specs = [
            ("C", "Cyan", [1.0, 0.0, 0.0, 0.0], "#06b6d4"),
            ("M", "Magenta", [0.0, 1.0, 0.0, 0.0], "#ec4899"),
            ("Y", "Jaune", [0.0, 0.0, 1.0, 0.0], "#eab308"),
            ("K", "Noir (K)", [0.0, 0.0, 0.0, 1.0], "#1f2937"),
        ]
        plates: List[Dict[str, Any]] = []
        for ch_idx, (pid, label, alt, swatch) in enumerate(process_specs):
            ch_arr = arr[:, :, ch_idx] if ch_idx < arr.shape[2] else np.zeros((h, w), dtype=np.uint8)
            max_pct = round(float(ch_arr.max()) * 100.0 / 255.0, 1) if ch_arr.size else 0.0
            mean_pct = round(float(ch_arr.mean()) * 100.0 / 255.0, 1) if ch_arr.size else 0.0
            plates.append(
                {
                    "id": pid,
                    "name": label,
                    "kind": "process",
                    "channel_idx": ch_idx,
                    "alt_cmyk": alt,
                    "swatch_hex": swatch,
                    "max_pct": max_pct,
                    "mean_pct": mean_pct,
                    "used": max_pct > 0.0,
                }
            )

        for i, sname in enumerate(spot_names):
            ch_idx = 4 + i
            if ch_idx >= arr.shape[2]:
                continue
            alt = spot_alts.get(sname)
            if alt is None:
                alt = [1.0, 1.0, 1.0, 1.0] if sname == "All" else [0.0, 0.85, 0.85, 0.0]
            ch_arr = arr[:, :, ch_idx]
            max_pct = round(float(ch_arr.max()) * 100.0 / 255.0, 1) if ch_arr.size else 0.0
            mean_pct = round(float(ch_arr.mean()) * 100.0 / 255.0, 1) if ch_arr.size else 0.0
            plates.append(
                {
                    "id": f"spot:{sname}",
                    "name": sname,
                    "kind": "spot",
                    "channel_idx": ch_idx,
                    "alt_cmyk": alt,
                    "swatch_hex": _cmyk_to_hex(*alt),
                    "max_pct": max_pct,
                    "mean_pct": mean_pct,
                    "used": max_pct > 0.0,
                }
            )

        entry = {
            "page": idx + 1,
            "rect_pt": [float(page_rect.x0), float(page_rect.y0), float(page_rect.x1), float(page_rect.y1)],
            "width": w,
            "height": h,
            "arr": arr,
            "plates": plates,
        }
        with _SEP_CACHE_LOCK:
            _SEP_CACHE[cache_key] = entry
            _SEP_CACHE.move_to_end(cache_key)
            while len(_SEP_CACHE) > _MAX_SEP_CACHE:
                _SEP_CACHE.popitem(last=False)
        return entry
    finally:
        doc.close()


def get_page_separations_info(file_path: str | Path, page_num: int = 1, dpi: int = 96) -> Dict[str, Any]:
    """Return process (CMYK) and Spot separation plates metadata for `page_num`."""
    stack = _get_page_separation_stack(file_path, page_num=page_num, dpi=dpi)
    return {
        "page": stack["page"],
        "plates": [dict(p) for p in stack["plates"]],
    }


def probe_page_ink_at_pt(
    file_path: str | Path,
    page_num: int,
    x_pt: float,
    y_pt: float,
    dpi: int = 96,
) -> Dict[str, Any]:
    """Sample exact C/M/Y/K + Spot ink percentages and TAC% at display point `(x_pt, y_pt)`."""
    stack = _get_page_separation_stack(file_path, page_num=page_num, dpi=dpi)
    rx0, ry0, rx1, ry1 = stack["rect_pt"]
    rw = max(1.0, rx1 - rx0)
    rh = max(1.0, ry1 - ry0)
    w, h = stack["width"], stack["height"]
    px = max(0, min(w - 1, int(((float(x_pt) - rx0) / rw) * w)))
    py = max(0, min(h - 1, int(((float(y_pt) - ry0) / rh) * h)))
    pix_vals = stack["arr"][py, px]

    cmyk_pct = {
        "C": round(float(pix_vals[0]) * 100.0 / 255.0, 1),
        "M": round(float(pix_vals[1]) * 100.0 / 255.0, 1),
        "Y": round(float(pix_vals[2]) * 100.0 / 255.0, 1),
        "K": round(float(pix_vals[3]) * 100.0 / 255.0, 1),
    }
    c_inv = 1.0 - (float(pix_vals[0]) / 255.0)
    m_inv = 1.0 - (float(pix_vals[1]) / 255.0)
    y_inv = 1.0 - (float(pix_vals[2]) / 255.0)
    k_inv = 1.0 - (float(pix_vals[3]) / 255.0)

    spots_out: List[Dict[str, Any]] = []
    spot_sum = 0.0
    for pl in stack["plates"]:
        if pl["kind"] != "spot":
            continue
        ch = pl["channel_idx"]
        t = float(pix_vals[ch]) / 255.0
        pct = round(t * 100.0, 1)
        spot_sum += pct
        ac, am, ay, ak = pl["alt_cmyk"]
        c_inv *= 1.0 - t * ac
        m_inv *= 1.0 - t * am
        y_inv *= 1.0 - t * ay
        k_inv *= 1.0 - t * ak
        spots_out.append(
            {
                "id": pl["id"],
                "name": pl["name"],
                "pct": pct,
                "swatch_hex": pl["swatch_hex"],
            }
        )

    tac_pct = round(cmyk_pct["C"] + cmyk_pct["M"] + cmyk_pct["Y"] + cmyk_pct["K"] + spot_sum, 1)
    preview_hex = _cmyk_to_hex(1.0 - c_inv, 1.0 - m_inv, 1.0 - y_inv, 1.0 - k_inv)
    return {
        "x_pt": round(float(x_pt), 2),
        "y_pt": round(float(y_pt), 2),
        "cmyk": cmyk_pct,
        "spots": spots_out,
        "tac_pct": tac_pct,
        "preview_hex": preview_hex,
    }


def render_separations_png(
    file_path: str | Path,
    page_num: int = 1,
    dpi: int = 130,
    enabled_plates: Optional[List[str]] = None,
    plate_gray: bool = False,
    tac_overlay: bool = False,
    tac_limit: float = 300.0,
) -> bytes:
    """Render composite PNG using only the selected process/spot separation plates."""
    stack = _get_page_separation_stack(file_path, page_num=page_num, dpi=dpi)
    arr = stack["arr"]
    h, w = stack["height"], stack["width"]
    enabled_set = set(enabled_plates) if enabled_plates is not None else {p["id"] for p in stack["plates"]}

    active_plates = [p for p in stack["plates"] if p["id"] in enabled_set]
    active_tac = np.zeros((h, w), dtype=np.float32)
    for pl in active_plates:
        active_tac += arr[:, :, pl["channel_idx"]].astype(np.float32) * (100.0 / 255.0)

    if plate_gray:
        sum_ink = np.zeros((h, w), dtype=np.float32)
        for pl in active_plates:
            sum_ink += arr[:, :, pl["channel_idx"]].astype(np.float32)
        gray = (255.0 - np.clip(sum_ink, 0.0, 255.0)).astype(np.uint8)
        rgb = np.stack([gray, gray, gray], axis=2)
    else:
        c_inv = np.ones((h, w), dtype=np.float32)
        m_inv = np.ones((h, w), dtype=np.float32)
        y_inv = np.ones((h, w), dtype=np.float32)
        k_inv = np.ones((h, w), dtype=np.float32)

        if "C" in enabled_set:
            c_inv -= arr[:, :, 0].astype(np.float32) / 255.0
        if "M" in enabled_set:
            m_inv -= arr[:, :, 1].astype(np.float32) / 255.0
        if "Y" in enabled_set:
            y_inv -= arr[:, :, 2].astype(np.float32) / 255.0
        if "K" in enabled_set:
            k_inv -= arr[:, :, 3].astype(np.float32) / 255.0

        for pl in active_plates:
            if pl["kind"] != "spot":
                continue
            t = arr[:, :, pl["channel_idx"]].astype(np.float32) / 255.0
            ac, am, ay, ak = pl["alt_cmyk"]
            if ac > 0:
                c_inv *= 1.0 - t * ac
            if am > 0:
                m_inv *= 1.0 - t * am
            if ay > 0:
                y_inv *= 1.0 - t * ay
            if ak > 0:
                k_inv *= 1.0 - t * ak

        r = np.clip(c_inv * k_inv * 255.0, 0.0, 255.0).astype(np.uint8)
        g = np.clip(m_inv * k_inv * 255.0, 0.0, 255.0).astype(np.uint8)
        b = np.clip(y_inv * k_inv * 255.0, 0.0, 255.0).astype(np.uint8)
        rgb = np.stack([r, g, b], axis=2)

    base = Image.fromarray(rgb).convert("RGBA")
    if tac_overlay:
        heat = np.zeros((h, w, 4), dtype=np.uint8)
        warn_mask = (active_tac > (tac_limit - 30.0)) & (active_tac <= tac_limit)
        crit_mask = active_tac > tac_limit
        heat[warn_mask] = [245, 158, 11, 130]
        heat[crit_mask] = [239, 68, 68, 185]
        base = Image.alpha_composite(base, Image.fromarray(heat))

    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG")
    return out.getvalue()
