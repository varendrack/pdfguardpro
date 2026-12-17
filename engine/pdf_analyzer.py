"""
Deep PDF Prepress Analyzer & Object Inspector (PrintGuard Pro engine).
Inspects page boxes (rotation & CropBox aware), bleeds, image effective DPI,
color spaces (including Form XObjects), spot colors, fonts, overprint/transparency,
hairlines, Total Area Coverage (TAC), and clickable objects.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import fitz
import numpy as np

from .pdf_overprint import (
    extract_colorspace_map,
    extract_extgstate_overprint_map,
    inspect_stream_overprint_state,
)

PT_TO_MM = 25.4 / 72.0
MM_TO_PT = 72.0 / 25.4


def pt_to_mm(val: float) -> float:
    return round(val * PT_TO_MM, 2)


def rect_to_mm(rect: fitz.Rect) -> Dict[str, float]:
    return {
        "x0": pt_to_mm(rect.x0),
        "y0": pt_to_mm(rect.y0),
        "x1": pt_to_mm(rect.x1),
        "y1": pt_to_mm(rect.y1),
        "width_mm": pt_to_mm(rect.width),
        "height_mm": pt_to_mm(rect.height),
    }


def rect_to_pt(rect: fitz.Rect) -> List[float]:
    return [round(rect.x0, 2), round(rect.y0, 2), round(rect.x1, 2), round(rect.y1, 2)]


def page_display_matrix(page: fitz.Page) -> fitz.Matrix:
    """
    Matrix transforming unrotated PDF box coordinates (MediaBox, TrimBox, BleedBox, ...)
    into MuPDF display space (`page.rect`), accounting for CropBox offset & page rotation.
    """
    crop = page.cropbox
    return fitz.Matrix(1, 0, 0, 1, -crop.x0, -crop.y0) * page.rotation_matrix


def safe_save_pdf(doc: fitz.Document, src: Path, out: Path, garbage: int = 3) -> Path:
    """Save `doc` to `out`, using an atomic temp file if `out` equals `src`."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.resolve() == src.resolve():
        tmp = out.with_name(f".{out.stem}.tmp.pdf")
        doc.save(str(tmp), garbage=garbage, deflate=True)
        doc.close()
        tmp.replace(out)
    else:
        doc.save(str(out), garbage=garbage, deflate=True)
        doc.close()
    return out


def _parse_pdf_box_presence(doc: fitz.Document, page: fitz.Page) -> Dict[str, bool]:
    """Check whether MediaBox, CropBox, TrimBox, BleedBox, ArtBox are explicitly declared."""
    result = {}
    for box_name in ("MediaBox", "CropBox", "TrimBox", "BleedBox", "ArtBox"):
        val = doc.xref_get_key(page.xref, box_name)
        result[box_name] = val[0] != "null"
    return result


def _strip_pdf_string_literals(stream: str) -> str:
    """Remove parenthesized PDF string literals (...) so text content isn't parsed as operators."""
    return re.sub(r"\((?:\\.|[^\\()])*\)", "()", stream)


def _scan_stream_colors_and_text(
    raw_stream: str,
    colorspaces_found: Set[str],
    has_rgb_text_out: List[bool],
    rich_black_text_out: List[bool],
) -> None:
    """Scan a PDF content stream (page or Form XObject) for color operators & text color modes."""
    clean = _strip_pdf_string_literals(raw_stream)

    if re.search(r"(?:^|\s)-?\d*\.?\d+\s+-?\d*\.?\d+\s+-?\d*\.?\d+\s+(?:rg|RG)\b", clean):
        colorspaces_found.add("DeviceRGB")
    if re.search(r"(?:^|\s)-?\d*\.?\d+\s+-?\d*\.?\d+\s+-?\d*\.?\d+\s+-?\d*\.?\d+\s+(?:k|K)\b", clean):
        colorspaces_found.add("DeviceCMYK")
    if re.search(r"(?:^|\s)-?\d*\.?\d+\s+(?:g|G)\b", clean):
        colorspaces_found.add("DeviceGray")
    if "/DeviceRGB" in clean:
        colorspaces_found.add("DeviceRGB")
    if "/DeviceCMYK" in clean:
        colorspaces_found.add("DeviceCMYK")
    if "/Lab" in clean:
        colorspaces_found.add("Lab")

    # Inspect BT ... ET blocks while tracking graphics state color across blocks
    # Split tokens/lines or track state transitions globally across the stream
    in_text = False
    cur_mode = "gray"  # "rgb" | "cmyk_pure_k" | "cmyk_rich" | "cmyk_color" | "gray"
    for line in clean.splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        if re.search(r"\bBT\b", line_s):
            in_text = True
        m_rg = re.search(r"(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(?:rg|RG)\b", line_s)
        if m_rg:
            r, g, b = float(m_rg.group(1)), float(m_rg.group(2)), float(m_rg.group(3))
            cur_mode = "rgb_dark" if max(r, g, b) < 0.15 else "rgb"
        m_k = re.search(r"(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(-?\d*\.?\d+)\s+(?:k|K)\b", line_s)
        if m_k:
            c, m, y, k = float(m_k.group(1)), float(m_k.group(2)), float(m_k.group(3)), float(m_k.group(4))
            if c < 0.02 and m < 0.02 and y < 0.02:
                cur_mode = "cmyk_pure_k"
            elif c > 0.25 and m > 0.25 and y > 0.25 and k > 0.35:
                cur_mode = "cmyk_rich"
            else:
                cur_mode = "cmyk_color"
        m_g = re.search(r"(-?\d*\.?\d+)\s+(?:g|G)\b", line_s)
        if m_g:
            cur_mode = "gray"

        if in_text and re.search(r"(?:\b(?:Tj|TJ)\b|\(\)\s*['\"])", line_s):
            if cur_mode in ("rgb", "rgb_dark"):
                has_rgb_text_out[0] = True
            if cur_mode in ("rgb_dark", "cmyk_rich"):
                rich_black_text_out[0] = True

        if re.search(r"\bET\b", line_s):
            in_text = False


def _inspect_resources_dict(
    doc: fitz.Document,
    res_obj_str: str,
    spot_colors: List[str],
    colorspaces_found: Set[str],
    blend_modes: Set[str],
    flags: Dict[str, bool],
    visited_xrefs: Set[int],
    has_rgb_text_out: List[bool],
    rich_black_text_out: List[bool],
    white_overprint_out: List[bool],
    knockout_black_text_out: List[bool],
    fallback_ext_map: Optional[Dict[str, Dict[str, Any]]] = None,
    fallback_cs_map: Optional[Dict[str, str]] = None,
) -> None:
    """Recursively inspect a PDF Resources dict and referenced Form XObjects."""
    for sp in re.findall(r"/Separation\s*/([^\s/\[\]<>()]+)", res_obj_str):
        decoded = sp.replace("#20", " ").replace("#23", "#")
        if decoded not in spot_colors and decoded not in ("All", "None"):
            spot_colors.append(decoded)
        colorspaces_found.add("Separation")

    # Follow indirect ColorSpace references
    for ref_num_str in re.findall(r"(\d+)\s+0\s+R", res_obj_str):
        ref_num = int(ref_num_str)
        if ref_num in visited_xrefs:
            continue
        visited_xrefs.add(ref_num)
        try:
            obj_str = doc.xref_object(ref_num, compressed=True)
        except Exception:
            continue

        if "/Separation" in obj_str:
            colorspaces_found.add("Separation")
            for sp in re.findall(r"/Separation\s*/([^\s/\[\]<>()]+)", obj_str):
                decoded = sp.replace("#20", " ").replace("#23", "#")
                if decoded not in spot_colors and decoded not in ("All", "None"):
                    spot_colors.append(decoded)
        if "/DeviceN" in obj_str:
            colorspaces_found.add("DeviceN")
        if "/ICCBased" in obj_str:
            colorspaces_found.add("ICCBased")
        if "/Lab" in obj_str:
            colorspaces_found.add("Lab")
        if re.search(r"/(?:ca|CA)\s+(?:0?\.\d+|0)\b", obj_str):
            flags["has_transparency"] = True
        for bm in re.findall(r"/BM\s*/([A-Za-z]+)", obj_str):
            if bm != "Normal":
                flags["has_transparency"] = True
                blend_modes.add(bm)
        if "/SMask" in obj_str and "/SMask /None" not in obj_str:
            flags["has_transparency"] = True
        if re.search(r"/(?:OP|op)\s+true\b", obj_str):
            flags["has_overprint"] = True

        # Recurse into Form XObjects & nested Resource dictionaries
        if "/Subtype /Form" in obj_str or "/Subtype/Form" in obj_str:
            try:
                form_stream = doc.xref_stream(ref_num).decode("latin1", errors="ignore")
                _scan_stream_colors_and_text(
                    form_stream,
                    colorspaces_found,
                    has_rgb_text_out,
                    rich_black_text_out,
                )
                form_ext_map = extract_extgstate_overprint_map(doc, ref_num) or (fallback_ext_map or {})
                form_cs_map = extract_colorspace_map(doc, ref_num) or (fallback_cs_map or {})
                op_state = inspect_stream_overprint_state(form_stream, form_ext_map, form_cs_map)
                if op_state["has_active_overprint"]:
                    flags["has_overprint"] = True
                if op_state["white_overprint"]:
                    white_overprint_out[0] = True
                if op_state["has_knockout_black_text"]:
                    knockout_black_text_out[0] = True
            except Exception:
                pass
            if "/Resources" in obj_str:
                _inspect_resources_dict(
                    doc,
                    obj_str,
                    spot_colors,
                    colorspaces_found,
                    blend_modes,
                    flags,
                    visited_xrefs,
                    has_rgb_text_out,
                    rich_black_text_out,
                    white_overprint_out,
                    knockout_black_text_out,
                    fallback_ext_map=fallback_ext_map,
                    fallback_cs_map=fallback_cs_map,
                )
        elif "/ColorSpace" in obj_str or "/ExtGState" in obj_str or "/XObject" in obj_str:
            _inspect_resources_dict(
                doc,
                obj_str,
                spot_colors,
                colorspaces_found,
                blend_modes,
                flags,
                visited_xrefs,
                has_rgb_text_out,
                rich_black_text_out,
                white_overprint_out,
                knockout_black_text_out,
                fallback_ext_map=fallback_ext_map,
                fallback_cs_map=fallback_cs_map,
            )


def _inspect_page_resources(doc: fitz.Document, page: fitz.Page) -> Dict[str, Any]:
    """
    Inspect page Resources, Form XObjects, and content stream for PDF color spaces,
    Spot colors, overprint (OP/op), blend modes (BM), and alpha (ca/CA).
    """
    spot_colors: List[str] = []
    colorspaces_found: Set[str] = set()
    blend_modes: Set[str] = set()
    flags = {"has_transparency": False, "has_overprint": False}
    visited_xrefs: Set[int] = set()
    has_rgb_text_out = [False]
    rich_black_text_out = [False]
    white_overprint_out = [False]
    knockout_black_text_out = [False]

    page_ext_map = extract_extgstate_overprint_map(doc, page.xref)
    page_cs_map = extract_colorspace_map(doc, page.xref)

    res_key = doc.xref_get_key(page.xref, "Resources")
    res_str = ""
    if res_key[0] == "xref":
        res_xref = int(res_key[1].split()[0])
        visited_xrefs.add(res_xref)
        res_str = doc.xref_object(res_xref, compressed=True)
    elif res_key[0] == "dict":
        res_str = res_key[1]

    if res_str:
        _inspect_resources_dict(
            doc,
            res_str,
            spot_colors,
            colorspaces_found,
            blend_modes,
            flags,
            visited_xrefs,
            has_rgb_text_out,
            rich_black_text_out,
            white_overprint_out,
            knockout_black_text_out,
            fallback_ext_map=page_ext_map,
            fallback_cs_map=page_cs_map,
        )

    try:
        stream = page.read_contents().decode("latin1", errors="ignore")
    except Exception:
        stream = ""

    _scan_stream_colors_and_text(
        stream,
        colorspaces_found,
        has_rgb_text_out,
        rich_black_text_out,
    )
    page_op_state = inspect_stream_overprint_state(stream, page_ext_map, page_cs_map)
    if page_op_state["has_active_overprint"]:
        flags["has_overprint"] = True
    if page_op_state["white_overprint"]:
        white_overprint_out[0] = True
    if page_op_state["has_knockout_black_text"]:
        knockout_black_text_out[0] = True

    return {
        "spot_colors": spot_colors,
        "colorspaces": sorted(colorspaces_found),
        "has_transparency": flags["has_transparency"],
        "blend_modes": sorted(blend_modes),
        "has_overprint": flags["has_overprint"],
        "white_overprint_suspected": white_overprint_out[0],
        "has_rgb_text": has_rgb_text_out[0],
        "has_rich_black_text": rich_black_text_out[0],
        "has_knockout_black_text": knockout_black_text_out[0],
    }


def _compute_tac_stats(
    page: fitz.Page,
    max_tac_limit: float = 300.0,
    dpi: int = 72,
    clip_rect: Optional[fitz.Rect] = None,
) -> Dict[str, Any]:
    """
    Render the page in CMYK at `dpi` and compute Total Area Coverage
    (TAC = C + M + Y + K in 0..400%).
    """
    try:
        ref_rect = clip_rect if (clip_rect is not None and not clip_rect.is_empty) else page.rect
        pix = page.get_pixmap(colorspace=fitz.csCMYK, dpi=dpi, clip=clip_rect, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, 4)
        tac = (arr.astype(np.float32) * (100.0 / 255.0)).sum(axis=2)
        max_tac = float(np.max(tac)) if tac.size else 0.0
        mean_tac = float(np.mean(tac)) if tac.size else 0.0
        over_mask = tac > max_tac_limit
        over_pixels = int(np.count_nonzero(over_mask))
        over_ratio = round((over_pixels / tac.size) * 100.0, 2) if tac.size else 0.0

        hotspot_bbox_pt: Optional[List[float]] = None
        if over_pixels > 0:
            ys, xs = np.where(over_mask)
            scale_x = ref_rect.width / float(pix.w)
            scale_y = ref_rect.height / float(pix.h)
            hotspot_bbox_pt = [
                round(float(xs.min()) * scale_x + ref_rect.x0, 2),
                round(float(ys.min()) * scale_y + ref_rect.y0, 2),
                round(float(xs.max() + 1) * scale_x + ref_rect.x0, 2),
                round(float(ys.max() + 1) * scale_y + ref_rect.y0, 2),
            ]

        return {
            "max_tac_percent": round(max_tac, 1),
            "mean_tac_percent": round(mean_tac, 1),
            "over_limit_percent": over_ratio,
            "hotspot_bbox_pt": hotspot_bbox_pt,
        }
    except Exception as exc:
        return {
            "max_tac_percent": 0.0,
            "mean_tac_percent": 0.0,
            "over_limit_percent": 0.0,
            "hotspot_bbox_pt": None,
            "error": str(exc),
        }


def _color_int_to_rgb01(color_int: int) -> Tuple[float, float, float]:
    r = ((color_int >> 16) & 255) / 255.0
    g = ((color_int >> 8) & 255) / 255.0
    b = (color_int & 255) / 255.0
    return (round(r, 3), round(g, 3), round(b, 3))


def _is_neutral_gray_rgb(rgb: Tuple[float, float, float], tol: float = 0.02) -> bool:
    return abs(rgb[0] - rgb[1]) <= tol and abs(rgb[1] - rgb[2]) <= tol


def _inspect_document_metadata(doc: fitz.Document, file_path: Path) -> Dict[str, Any]:
    """Extract PDF header version, PDF/X OutputIntents, OCG layers, and metadata."""
    meta = doc.metadata or {}
    raw_catalog = doc.xref_object(doc.pdf_catalog(), compressed=True)
    has_output_intent = "/OutputIntents" in raw_catalog
    output_intent_id = None
    if has_output_intent:
        try:
            oi_type, oi_val = doc.xref_get_key(doc.pdf_catalog(), "OutputIntents")
            m_ref = re.search(r"(\d+)\s+0\s+R", oi_val or "")
            if m_ref:
                oi_str = doc.xref_object(int(m_ref.group(1)), compressed=True)
                m_ident = re.search(r"/OutputConditionIdentifier\s*\(([^)]+)\)", oi_str)
                if m_ident:
                    output_intent_id = m_ident.group(1).strip()
        except Exception:
            output_intent_id = None
    pdfx_version = ""
    try:
        xmp = doc.get_xml_metadata() or ""
        m = re.search(r"GTS_PDFXVersion[^>]*>([^<]+)<", xmp)
        if m:
            pdfx_version = m.group(1).strip()
    except Exception:
        pass
    if not pdfx_version and "GTS_PDFX" in raw_catalog:
        pdfx_version = "PDF/X (Catalog)"

    ocgs = doc.get_ocgs() or {}
    layers = [
        {"xref": xref, "name": info.get("name", f"Layer {xref}"), "on": bool(info.get("on", True))}
        for xref, info in ocgs.items()
    ]

    return {
        "file_name": file_path.name,
        "file_path": str(file_path),
        "file_size_bytes": file_path.stat().st_size if file_path.exists() else 0,
        "page_count": doc.page_count,
        "is_encrypted": doc.is_encrypted,
        "pdf_version": meta.get("format", "PDF"),
        "creator": meta.get("creator", ""),
        "producer": meta.get("producer", ""),
        "title": meta.get("title", ""),
        "has_output_intent": has_output_intent,
        "output_intent": output_intent_id,
        "pdfx_version": pdfx_version,
        "layers": layers,
    }


def _extract_image_entry(img: Dict[str, Any], page_num: int, idx_img: int) -> Dict[str, Any]:
    bbox = fitz.Rect(img.get("bbox", (0, 0, 0, 0)))
    pw = int(img.get("width", 0))
    ph = int(img.get("height", 0))
    bpc = int(img.get("bpc", 8))
    cs_name = str(img.get("cs-name", "Unknown"))
    xref = int(img.get("xref", 0))

    w_in = bbox.width / 72.0 if bbox.width > 0 else 0.0
    h_in = bbox.height / 72.0 if bbox.height > 0 else 0.0
    dpi_x = round(pw / w_in, 1) if w_in > 0 else 0.0
    dpi_y = round(ph / h_in, 1) if h_in > 0 else 0.0
    eff_dpi = round(min(dpi_x, dpi_y), 1) if (dpi_x > 0 and dpi_y > 0) else 0.0

    return {
        "id": f"p{page_num}_img_{idx_img + 1}",
        "type": "image",
        "xref": xref,
        "pixels": f"{pw}×{ph}",
        "bpc": bpc,
        "colorspace": cs_name,
        "dpi_x": dpi_x,
        "dpi_y": dpi_y,
        "effective_dpi": eff_dpi,
        "bbox_pt": rect_to_pt(bbox),
        "bbox_mm": rect_to_mm(bbox),
    }


def _extract_vector_entry(d: Dict[str, Any], page_num: int, idx_d: int) -> Dict[str, Any]:
    rect = fitz.Rect(d.get("rect", (0, 0, 0, 0)))
    width_pt = d.get("width")
    return {
        "id": f"p{page_num}_vec_{idx_d + 1}",
        "type": "vector",
        "draw_type": d.get("type", ""),
        "stroke_pt": round(float(width_pt), 3) if width_pt is not None else None,
        "fill_rgb": d.get("fill"),
        "stroke_rgb": d.get("color"),
        "fill_opacity": d.get("fill_opacity", 1.0),
        "stroke_opacity": d.get("stroke_opacity", 1.0),
        "bbox_pt": rect_to_pt(rect),
        "bbox_mm": rect_to_mm(rect),
    }


def _is_strictly_outside_trim(rect: fitz.Rect, trimbox_disp: fitz.Rect, has_trimbox: bool) -> bool:
    """Return True when `rect` lies strictly outside `trimbox_disp` (<= 1 pt overlap)."""
    if not has_trimbox:
        return False
    inter = rect & trimbox_disp
    return inter.is_empty or inter.width <= 1.0 or inter.height <= 1.0


def _open_page_without_pgbleed(
    doc: fitz.Document,
    page: fitz.Page,
    page_idx: int,
) -> Tuple[fitz.Page, Optional[fitz.Document], bool]:
    """
    If `page` contains `/PGBleed BMC ... EMC` vector bleed strips, return a transient
    single-page document copy with those strips removed so image/vector/text object
    inspection does not duplicate or distort objects inside the TrimBox.
    """
    try:
        raw_contents = page.read_contents()
    except Exception:
        return (page, None, False)
    if b"/PGBleed BMC" not in raw_contents:
        return (page, None, False)

    tmp_doc = fitz.open()
    try:
        tmp_doc.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
        tp = tmp_doc[0]
        for cx in tp.get_contents():
            raw = tmp_doc.xref_stream(cx)
            if b"/PGBleed BMC" in raw:
                cleaned = re.sub(rb"/PGBleed BMC[\s\S]*?\bEMC\b", b"", raw)
                tmp_doc.update_stream(cx, cleaned)
        return (tp, tmp_doc, True)
    except Exception:
        tmp_doc.close()
        return (page, None, True)


def inspect_page_objects(file_path: str | Path, page_num: int) -> List[Dict[str, Any]]:
    """Extract clickable images, text spans (up to 250), and vectors (up to 250) for one page."""
    doc = fitz.open(str(file_path))
    tmp_doc: Optional[fitz.Document] = None
    try:
        idx = max(0, min(doc.page_count - 1, page_num - 1))
        actual_page_num = idx + 1
        page = doc[idx]
        box_presence = _parse_pdf_box_presence(doc, page)
        trimbox_disp = page.trimbox * page_display_matrix(page)
        has_trim = bool(box_presence["TrimBox"])

        inspect_page, tmp_doc, _ = _open_page_without_pgbleed(doc, page, idx)

        images = [
            _extract_image_entry(img, actual_page_num, i)
            for i, img in enumerate(inspect_page.get_image_info(xrefs=True))
            if not _is_strictly_outside_trim(
                fitz.Rect(img.get("bbox", (0, 0, 0, 0))),
                trimbox_disp,
                has_trim,
            )
        ]

        texts: List[Dict[str, Any]] = []
        text_dict = inspect_page.get_text("dict")
        for blk in text_dict.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for line in blk.get("lines", []):
                for span in line.get("spans", []):
                    txt = span.get("text", "").strip()
                    if not txt:
                        continue
                    if len(texts) >= 250:
                        break
                    bbox = fitz.Rect(span.get("bbox", (0, 0, 0, 0)))
                    texts.append(
                        {
                            "id": f"p{actual_page_num}_txt_{len(texts) + 1}",
                            "type": "text",
                            "text": txt[:80],
                            "font": span.get("font", ""),
                            "size_pt": round(float(span.get("size", 0.0)), 2),
                            "rgb_preview": _color_int_to_rgb01(int(span.get("color", 0))),
                            "alpha": span.get("alpha", 255),
                            "bbox_pt": rect_to_pt(bbox),
                            "bbox_mm": rect_to_mm(bbox),
                        }
                    )
                if len(texts) >= 250:
                    break
            if len(texts) >= 250:
                break

        vectors = [
            _extract_vector_entry(d, actual_page_num, i)
            for i, d in enumerate(inspect_page.get_drawings())
            if not _is_strictly_outside_trim(
                fitz.Rect(d.get("rect", (0, 0, 0, 0))),
                trimbox_disp,
                has_trim,
            )
        ][:250]
        return images + texts + vectors
    finally:
        if tmp_doc is not None:
            tmp_doc.close()
        doc.close()


def analyze_pdf(
    file_path: str | Path,
    profile: Dict[str, Any],
    include_objects: bool = True,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """
    Run full prepress preflight + object inspection on a PDF file.
    """
    def emit(payload: Dict[str, Any]) -> None:
        if progress_cb:
            try:
                progress_cb(payload)
            except Exception:
                pass

    path = Path(file_path)
    doc = fitz.open(str(path))
    emit(
        {
            "stage": "reading",
            "label": "Lecture des métadonnées et structure PDF…",
            "detail": f"{doc.page_count} page(s) détectée(s)",
            "page": 0,
            "total_pages": doc.page_count,
            "percent": 6,
        }
    )
    rules = profile.get("rules", {})

    issues: List[Dict[str, Any]] = []
    pages_summary: List[Dict[str, Any]] = []
    all_spot_colors: Set[str] = set()
    all_fonts: Dict[str, Dict[str, Any]] = {}
    doc_meta = _inspect_document_metadata(doc, path)

    def add_issue(
        severity: str,
        category: str,
        code: str,
        message: str,
        page_num: Optional[int] = None,
        bbox_pt: Optional[List[float]] = None,
        details: Optional[Dict[str, Any]] = None,
        fixable: bool = False,
        suggested_action: Optional[str] = None,
    ) -> None:
        issues.append(
            {
                "id": f"iss_{len(issues) + 1}",
                "severity": severity,
                "category": category,
                "code": code,
                "message": message,
                "page": page_num,
                "bbox_pt": bbox_pt,
                "details": details or {},
                "fixable": fixable,
                "suggested_action": suggested_action,
            }
        )

    if rules.get("require_pdfx") and not (doc_meta["has_output_intent"] or doc_meta["pdfx_version"]):
        add_issue(
            "error",
            "Norme PDF/X",
            "MISSING_OUTPUT_INTENT",
            "Aucun OutputIntent ICC ou identifiant PDF/X détecté dans le document.",
            fixable=True,
            suggested_action="convert_rgb_to_cmyk",
        )

    if doc_meta["layers"]:
        hidden = [l["name"] for l in doc_meta["layers"] if not l["on"]]
        if hidden:
            add_issue(
                "warning",
                "Calques (OCG)",
                "HIDDEN_LAYERS",
                f"Calques masqués détectés : {', '.join(hidden)}. Ils peuvent être imprimés ou ignorés selon le RIP.",
                fixable=True,
                suggested_action="remove_hidden_layers",
            )

    min_bleed_mm = float(rules.get("min_bleed_mm", 3.0))
    min_dpi_color = float(rules.get("min_image_dpi_color", 300))
    warn_dpi_color = float(rules.get("warn_image_dpi_color", 250))
    min_dpi_1bit = float(rules.get("min_image_dpi_1bit", 600))
    max_tac = float(rules.get("max_tac_percent", 300.0))

    tac_dpi = 36 if doc.page_count > 20 else 72

    for page_idx in range(doc.page_count):
        page_num = page_idx + 1
        pct = 10 + int(82 * (page_idx / max(1, doc.page_count)))
        emit(
            {
                "stage": "analyzing",
                "label": f"Analyse prépresse — page {page_num} / {doc.page_count}",
                "detail": "Boîtes, polices, images DPI, colorimétrie & encrage (TAC)…",
                "page": page_num,
                "total_pages": doc.page_count,
                "percent": pct,
            }
        )
        page = doc[page_idx]
        collect_objs = include_objects and (doc.page_count <= 10 or page_num <= 10)
        box_presence = _parse_pdf_box_presence(doc, page)
        disp_mat = page_display_matrix(page)

        mediabox = page.mediabox
        cropbox = page.cropbox
        trimbox = page.trimbox
        bleedbox = page.bleedbox
        artbox = page.artbox

        # Display-space boxes (aligned with page.rect, pixmaps, drawings, text, annotations)
        mediabox_disp = mediabox * disp_mat
        trimbox_disp = trimbox * disp_mat
        bleedbox_disp = bleedbox * disp_mat

        # 1. Page Boxes & Bleed checks
        if rules.get("require_trimbox") and not box_presence["TrimBox"]:
            add_issue(
                "error",
                "Boîtes & Format",
                "MISSING_TRIMBOX",
                f"Page {page_num} : TrimBox absente (format fini non défini).",
                page_num=page_num,
                bbox_pt=rect_to_pt(mediabox_disp),
                fixable=True,
                suggested_action="set_page_boxes",
            )

        if rules.get("require_bleedbox") and not box_presence["BleedBox"]:
            add_issue(
                "warning" if box_presence["TrimBox"] else "error",
                "Boîtes & Format",
                "MISSING_BLEEDBOX",
                f"Page {page_num} : BleedBox absente (zone de fond perdu non déclarée).",
                page_num=page_num,
                bbox_pt=rect_to_pt(trimbox_disp),
                fixable=True,
                suggested_action="set_page_boxes",
            )

        bleed_left_mm = pt_to_mm(trimbox_disp.x0 - bleedbox_disp.x0)
        bleed_right_mm = pt_to_mm(bleedbox_disp.x1 - trimbox_disp.x1)
        bleed_top_mm = pt_to_mm(trimbox_disp.y0 - bleedbox_disp.y0)
        bleed_bottom_mm = pt_to_mm(bleedbox_disp.y1 - trimbox_disp.y1)
        min_declared_bleed = min(bleed_left_mm, bleed_right_mm, bleed_top_mm, bleed_bottom_mm)

        if min_bleed_mm > 0 and min_declared_bleed < (min_bleed_mm - 0.1):
            add_issue(
                "error",
                "Fond perdu (Bleed)",
                "INSUFFICIENT_BLEEDBOX",
                f"Page {page_num} : Fond perdu insuffisant ({min_declared_bleed} mm min alors que {min_bleed_mm} mm requis).",
                page_num=page_num,
                bbox_pt=rect_to_pt(trimbox_disp),
                details={
                    "left_mm": bleed_left_mm,
                    "right_mm": bleed_right_mm,
                    "top_mm": bleed_top_mm,
                    "bottom_mm": bleed_bottom_mm,
                },
                fixable=True,
                suggested_action="add_bleed_mirror",
            )

        # 2. Resources: Colorspaces, Spots, Transparency, Overprint
        res_info = _inspect_page_resources(doc, page)
        for sp in res_info["spot_colors"]:
            all_spot_colors.add(sp)

        if not rules.get("allow_transparency", True) and res_info["has_transparency"]:
            add_issue(
                "error",
                "Transparences",
                "TRANSPARENCY_FORBIDDEN",
                f"Page {page_num} : Transparence ou mode de fusion détecté ({', '.join(res_info['blend_modes']) or 'Alpha/SMask'}), interdit par ce profil.",
                page_num=page_num,
                fixable=True,
                suggested_action="flatten_transparencies",
            )

        if rules.get("check_white_overprint") and res_info["white_overprint_suspected"]:
            add_issue(
                "error",
                "Surimpression",
                "WHITE_OVERPRINT",
                f"Page {page_num} : Surimpression (OP/op) active avec du blanc détectée — risque de disparition à l'impression !",
                page_num=page_num,
                fixable=False,
            )

        # Extract images, text, and drawings from a /PGBleed-stripped view so bleed echoes
        # never duplicate or distort objects inside the TrimBox.
        inspect_page, tmp_bleed_doc, has_pgbleed = _open_page_without_pgbleed(doc, page, page_idx)
        has_trim = bool(box_presence["TrimBox"])
        try:
            raw_img_infos = inspect_page.get_image_info(xrefs=True)
            raw_text_dict = inspect_page.get_text("dict")
            raw_drawings = inspect_page.get_drawings()
        finally:
            if tmp_bleed_doc is not None:
                tmp_bleed_doc.close()

        # 3. Images & Effective DPI
        page_images: List[Dict[str, Any]] = []
        for idx_img, img in enumerate(raw_img_infos):
            bbox = fitz.Rect(img.get("bbox", (0, 0, 0, 0)))
            if _is_strictly_outside_trim(bbox, trimbox_disp, has_trim):
                continue
            pw = int(img.get("width", 0))
            ph = int(img.get("height", 0))
            bpc = int(img.get("bpc", 8))
            cs_name = str(img.get("cs-name", "Unknown"))
            xref = int(img.get("xref", 0))

            w_in = bbox.width / 72.0 if bbox.width > 0 else 0.0
            h_in = bbox.height / 72.0 if bbox.height > 0 else 0.0
            dpi_x = round(pw / w_in, 1) if w_in > 0 else 0.0
            dpi_y = round(ph / h_in, 1) if h_in > 0 else 0.0
            eff_dpi = round(min(dpi_x, dpi_y), 1) if (dpi_x > 0 and dpi_y > 0) else 0.0

            is_1bit = bpc == 1
            is_rgb_img = "RGB" in cs_name.upper()
            is_lab_img = "LAB" in cs_name.upper()

            img_entry = {
                "id": f"p{page_num}_img_{idx_img + 1}",
                "type": "image",
                "xref": xref,
                "pixels": f"{pw}×{ph}",
                "bpc": bpc,
                "colorspace": cs_name,
                "dpi_x": dpi_x,
                "dpi_y": dpi_y,
                "effective_dpi": eff_dpi,
                "bbox_pt": rect_to_pt(bbox),
                "bbox_mm": rect_to_mm(bbox),
            }
            page_images.append(img_entry)

            if eff_dpi > 0:
                if is_1bit and eff_dpi < min_dpi_1bit:
                    add_issue(
                        "warning",
                        "Résolution Images",
                        "LOW_DPI_1BIT",
                        f"Page {page_num} : Image bitmap 1-bit à {eff_dpi} DPI (recommandé ≥ {int(min_dpi_1bit)} DPI).",
                        page_num=page_num,
                        bbox_pt=rect_to_pt(bbox),
                        details=img_entry,
                    )
                elif not is_1bit and eff_dpi < warn_dpi_color:
                    add_issue(
                        "error",
                        "Résolution Images",
                        "LOW_DPI_CRITICAL",
                        f"Page {page_num} : Image basse résolution à {eff_dpi} DPI ({pw}×{ph} px, min {int(min_dpi_color)} DPI).",
                        page_num=page_num,
                        bbox_pt=rect_to_pt(bbox),
                        details=img_entry,
                    )
                elif not is_1bit and eff_dpi < min_dpi_color:
                    add_issue(
                        "warning",
                        "Résolution Images",
                        "LOW_DPI_WARNING",
                        f"Page {page_num} : Image limite à {eff_dpi} DPI (idéal ≥ {int(min_dpi_color)} DPI).",
                        page_num=page_num,
                        bbox_pt=rect_to_pt(bbox),
                        details=img_entry,
                    )

            if dpi_x > 0 and dpi_y > 0 and max(dpi_x, dpi_y) / min(dpi_x, dpi_y) > 1.25:
                add_issue(
                    "warning",
                    "Géométrie Images",
                    "NON_PROPORTIONAL_SCALE",
                    f"Page {page_num} : Image déformée ({dpi_x}×{dpi_y} DPI).",
                    page_num=page_num,
                    bbox_pt=rect_to_pt(bbox),
                    details=img_entry,
                )

            if is_rgb_img and not rules.get("allow_rgb", False):
                add_issue(
                    "error",
                    "Colorimétrie",
                    "RGB_IMAGE",
                    f"Page {page_num} : Image en espace {cs_name} détectée (CMJN requis).",
                    page_num=page_num,
                    bbox_pt=rect_to_pt(bbox),
                    details=img_entry,
                    fixable=True,
                    suggested_action="convert_rgb_to_cmyk",
                )

            if is_lab_img and not rules.get("allow_lab", False):
                add_issue(
                    "warning",
                    "Colorimétrie",
                    "LAB_IMAGE",
                    f"Page {page_num} : Image en espace Lab détectée.",
                    page_num=page_num,
                    bbox_pt=rect_to_pt(bbox),
                    details=img_entry,
                    fixable=True,
                    suggested_action="convert_rgb_to_cmyk",
                )

        # 4. Fonts
        fonts = page.get_fonts(full=True)
        page_font_names: List[str] = []
        for f in fonts:
            f_xref, ext, f_type, basefont, name, encoding = f[:6]
            clean_name = basefont or name or f"Font_{f_xref}"
            page_font_names.append(clean_name)
            embedded = False
            try:
                _, _, _, content = doc.extract_font(f_xref)
                embedded = bool(content)
            except Exception:
                embedded = False

            if clean_name not in all_fonts:
                all_fonts[clean_name] = {
                    "name": clean_name,
                    "type": f_type,
                    "encoding": encoding,
                    "embedded": embedded,
                    "pages": [page_num],
                }
            elif page_num not in all_fonts[clean_name]["pages"]:
                all_fonts[clean_name]["pages"].append(page_num)

            if rules.get("require_fonts_embedded", True) and not embedded and f_type != "Type3":
                add_issue(
                    "error",
                    "Polices",
                    "FONT_NOT_EMBEDDED",
                    f"Page {page_num} : Police non incorporée « {clean_name} » ({f_type}).",
                    page_num=page_num,
                    fixable=True,
                    suggested_action="outline_fonts",
                )
            if not rules.get("allow_type3_fonts", False) and f_type == "Type3":
                add_issue(
                    "warning",
                    "Polices",
                    "TYPE3_FONT",
                    f"Page {page_num} : Police Type 3 détectée « {clean_name} » (risque de rastérisation au RIP).",
                    page_num=page_num,
                    fixable=True,
                    suggested_action="outline_fonts",
                )

        # 5. Text spans & Objects
        page_texts: List[Dict[str, Any]] = []
        text_span_count = 0
        text_dict = raw_text_dict
        rich_black_flagged = 0
        rgb_text_flagged = 0
        tiny_text_flagged = 0
        safe_margin_flagged = 0
        safe_margin_mm = float(rules.get("safe_margin_mm", 0.0))
        safe_margin_pt = safe_margin_mm * 72.0 / 25.4
        min_text_pt = float(rules.get("min_text_pt", 5.0))
        rich_black_max_pt = float(rules.get("rich_black_max_pt", 14.0))

        for blk in text_dict.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for line in blk.get("lines", []):
                for span in line.get("spans", []):
                    txt = span.get("text", "").strip()
                    if not txt:
                        continue
                    text_span_count += 1
                    size_pt = round(float(span.get("size", 0.0)), 2)
                    rgb = _color_int_to_rgb01(int(span.get("color", 0)))
                    bbox = fitz.Rect(span.get("bbox", (0, 0, 0, 0)))

                    if (
                        has_trim
                        and safe_margin_mm > 0
                        and safe_margin_flagged < 5
                        and bbox.width > 0
                        and bbox.height > 0
                        and bbox.x0 >= trimbox_disp.x0 - 0.5
                        and bbox.y0 >= trimbox_disp.y0 - 0.5
                        and bbox.x1 <= trimbox_disp.x1 + 0.5
                        and bbox.y1 <= trimbox_disp.y1 + 0.5
                    ):
                        min_edge_pt = min(
                            bbox.x0 - trimbox_disp.x0,
                            trimbox_disp.x1 - bbox.x1,
                            bbox.y0 - trimbox_disp.y0,
                            trimbox_disp.y1 - bbox.y1,
                        )
                        if min_edge_pt < (safe_margin_pt - 0.5):
                            safe_margin_flagged += 1
                            add_issue(
                                "warning",
                                "Zone tranquille",
                                "SAFE_MARGIN_VIOLATION",
                                f"Page {page_num} : Texte trop proche du bord de coupe ({pt_to_mm(min_edge_pt)} mm < {safe_margin_mm} mm) : « {txt[:28]} ».",
                                page_num=page_num,
                                bbox_pt=rect_to_pt(bbox),
                                details={"margin_mm": pt_to_mm(min_edge_pt), "required_mm": safe_margin_mm},
                            )

                    if collect_objs and len(page_texts) < 250:
                        page_texts.append(
                            {
                                "id": f"p{page_num}_txt_{len(page_texts) + 1}",
                                "type": "text",
                                "text": txt[:80],
                                "font": span.get("font", ""),
                                "size_pt": size_pt,
                                "rgb_preview": rgb,
                                "alpha": span.get("alpha", 255),
                                "bbox_pt": rect_to_pt(bbox),
                                "bbox_mm": rect_to_mm(bbox),
                            }
                        )

                    if size_pt > 0 and size_pt < min_text_pt and tiny_text_flagged < 5:
                        tiny_text_flagged += 1
                        add_issue(
                            "warning",
                            "Typographie",
                            "TINY_TEXT",
                            f"Page {page_num} : Texte très petit ({size_pt} pt < {min_text_pt} pt) : « {txt[:30]} ».",
                            page_num=page_num,
                            bbox_pt=rect_to_pt(bbox),
                        )

                    if (
                        not rules.get("allow_rgb", False)
                        and res_info["has_rgb_text"]
                        and not _is_neutral_gray_rgb(rgb)
                        and rgb_text_flagged < 5
                    ):
                        rgb_text_flagged += 1
                        add_issue(
                            "error",
                            "Colorimétrie",
                            "RGB_TEXT_OR_VECTOR",
                            f"Page {page_num} : Texte en espace RVB détecté (« {txt[:25]} »).",
                            page_num=page_num,
                            bbox_pt=rect_to_pt(bbox),
                            fixable=True,
                            suggested_action="convert_rgb_to_cmyk",
                        )

                    if (
                        rules.get("flag_rich_black_small_text", True)
                        and size_pt <= rich_black_max_pt
                        and max(rgb) < 0.15
                        and (res_info["has_rgb_text"] or res_info["has_rich_black_text"])
                        and rich_black_flagged < 5
                    ):
                        rich_black_flagged += 1
                        add_issue(
                            "warning",
                            "Noir & Surimpression",
                            "DARK_RGB_OR_RICH_BLACK_TEXT",
                            f"Page {page_num} : Petit texte noir ({size_pt} pt) en RVB ou noir quadri au lieu de 100% K.",
                            page_num=page_num,
                            bbox_pt=rect_to_pt(bbox),
                            fixable=True,
                            suggested_action="enforce_black_text",
                        )

        # 6. Vector drawings & Hairlines
        page_vectors: List[Dict[str, Any]] = []
        hairline_count = 0
        min_stroke_pt = float(rules.get("min_stroke_pt", 0.25))
        drawings = [
            d
            for d in raw_drawings
            if not _is_strictly_outside_trim(
                fitz.Rect(d.get("rect", (0, 0, 0, 0))),
                trimbox_disp,
                has_trim,
            )
        ]
        for idx_d, d in enumerate(drawings):
            rect = fitz.Rect(d.get("rect", (0, 0, 0, 0)))
            width_pt = d.get("width")
            if len(page_vectors) < 250:
                page_vectors.append(_extract_vector_entry(d, page_num, idx_d))

            if (
                rules.get("check_hairlines", True)
                and width_pt is not None
                and 0 < float(width_pt) < min_stroke_pt
                and hairline_count < 5
            ):
                hairline_count += 1
                add_issue(
                    "warning",
                    "Tracé & Filets",
                    "HAIRLINE_STROKE",
                    f"Page {page_num} : Filet trop fin ({round(float(width_pt), 3)} pt < {min_stroke_pt} pt).",
                    page_num=page_num,
                    bbox_pt=rect_to_pt(rect),
                )

        # 6b. Black text in knockout over colored background
        if rules.get("check_black_overprint", False) and res_info.get("has_knockout_black_text"):
            colored_rects = [
                fitz.Rect(d["rect"])
                for d in drawings
                if d.get("fill") is not None and min(d["fill"]) < 0.96
            ]
            ko_flagged = 0
            lowres_cmyk: Optional[Tuple[np.ndarray, float, float]] = None
            for blk in text_dict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for line in blk.get("lines", []):
                    for span in line.get("spans", []):
                        txt = span.get("text", "").strip()
                        if not txt:
                            continue
                        rgb = _color_int_to_rgb01(int(span.get("color", 0)))
                        if not (max(rgb) <= 0.18 and (max(rgb) - min(rgb)) <= 0.04):
                            continue
                        bbox = fitz.Rect(span.get("bbox", (0, 0, 0, 0)))
                        on_color_bg = any(r.intersects(bbox) for r in colored_rects)
                        if not on_color_bg and page_images:
                            if lowres_cmyk is None:
                                try:
                                    lpix = page.get_pixmap(colorspace=fitz.csCMYK, dpi=72, alpha=False)
                                    larr = np.frombuffer(lpix.samples, dtype=np.uint8).reshape(lpix.h, lpix.w, 4)
                                    sx = lpix.w / max(1.0, page.rect.width)
                                    sy = lpix.h / max(1.0, page.rect.height)
                                    lowres_cmyk = (larr, sx, sy)
                                except Exception:
                                    lowres_cmyk = None
                            if lowres_cmyk is not None:
                                larr, sx, sy = lowres_cmyk
                                x0 = max(0, int((bbox.x0 - page.rect.x0) * sx) - 1)
                                x1 = min(larr.shape[1], int((bbox.x1 - page.rect.x0) * sx) + 2)
                                y0 = max(0, int((bbox.y0 - page.rect.y0) * sy) - 1)
                                y1 = min(larr.shape[0], int((bbox.y1 - page.rect.y0) * sy) + 2)
                                if x1 > x0 and y1 > y0:
                                    patch = larr[y0:y1, x0:x1]
                                    bg_mask = (np.max(patch[:, :, :3], axis=2) > 12) & (patch[:, :, 3] < 200)
                                    if np.any(bg_mask):
                                        on_color_bg = True
                        if on_color_bg:
                            ko_flagged += 1
                            add_issue(
                                "warning",
                                "Noir & Surimpression",
                                "BLACK_TEXT_KNOCKOUT",
                                f"Page {page_num} : Texte noir sur fond coloré en défonce (surimpression désactivée) : « {txt[:25]} ».",
                                page_num=page_num,
                                bbox_pt=rect_to_pt(bbox),
                                fixable=True,
                                suggested_action="overprint_black",
                            )
                            if ko_flagged >= 5:
                                break
                    if ko_flagged >= 5:
                        break
                if ko_flagged >= 5:
                    break

        # Page-level DeviceRGB vector check if RGB exists in stream without RGB images/text already catching it
        if (
            not rules.get("allow_rgb", False)
            and "DeviceRGB" in res_info["colorspaces"]
            and not any(i["code"] in ("RGB_IMAGE", "RGB_TEXT_OR_VECTOR") and i["page"] == page_num for i in issues)
        ):
            add_issue(
                "error",
                "Colorimétrie",
                "RGB_TEXT_OR_VECTOR",
                f"Page {page_num} : Objets vectoriels en espace DeviceRGB détectés (CMJN requis).",
                page_num=page_num,
                bbox_pt=rect_to_pt(page.rect),
                fixable=True,
                suggested_action="convert_rgb_to_cmyk",
            )

        # 7. Bleed content check in display coordinates
        has_generated_bleed = (
            has_pgbleed
            and box_presence["BleedBox"]
            and (min_bleed_mm <= 0 or min_declared_bleed >= (min_bleed_mm - 0.1))
        )
        trim_edge_tol = 2.0  # pt (~0.7 mm)
        near_trim_no_bleed = 0
        if not has_generated_bleed:
            for obj_list in (page_images, page_vectors):
                for obj in obj_list:
                    b = fitz.Rect(obj["bbox_pt"])
                    touches_trim = (
                        abs(b.x0 - trimbox_disp.x0) < trim_edge_tol
                        or abs(b.x1 - trimbox_disp.x1) < trim_edge_tol
                        or abs(b.y0 - trimbox_disp.y0) < trim_edge_tol
                        or abs(b.y1 - trimbox_disp.y1) < trim_edge_tol
                    )
                    extends_beyond_trim = (
                        b.x0 < trimbox_disp.x0 - 3.0
                        or b.x1 > trimbox_disp.x1 + 3.0
                        or b.y0 < trimbox_disp.y0 - 3.0
                        or b.y1 > trimbox_disp.y1 + 3.0
                    )
                    if touches_trim and not extends_beyond_trim and near_trim_no_bleed < 3:
                        near_trim_no_bleed += 1
                        add_issue(
                            "warning",
                            "Fond perdu (Bleed)",
                            "ELEMENT_STOPS_AT_TRIM",
                            f"Page {page_num} : Un élément touche le bord de coupe (TrimBox) sans déborder dans le fond perdu.",
                            page_num=page_num,
                            bbox_pt=obj["bbox_pt"],
                            fixable=True,
                            suggested_action="add_bleed_mirror",
                        )

        # 8. Total Area Coverage (TAC) — exclude registration marks outside BleedBox when declared
        tac_clip = None
        if box_presence["BleedBox"]:
            bleed_clip = bleedbox_disp & page.rect
            if not bleed_clip.is_empty and (
                bleed_clip.width < page.rect.width - 1.0 or bleed_clip.height < page.rect.height - 1.0
            ):
                tac_clip = bleed_clip
        tac_stats = _compute_tac_stats(page, max_tac_limit=max_tac, dpi=tac_dpi, clip_rect=tac_clip)
        if tac_stats["max_tac_percent"] > max_tac and tac_stats["over_limit_percent"] > 0.05:
            add_issue(
                "error" if tac_stats["max_tac_percent"] > (max_tac + 20) else "warning",
                "Encrage (TAC)",
                "EXCESSIVE_TAC",
                f"Page {page_num} : Taux d'encrage maximal {tac_stats['max_tac_percent']}% (limite {int(max_tac)}%, {tac_stats['over_limit_percent']}% de la page).",
                page_num=page_num,
                bbox_pt=tac_stats["hotspot_bbox_pt"],
                details=tac_stats,
            )

        max_spots = int(rules.get("max_spot_colors", 4))
        if not rules.get("allow_spot_colors", True) and res_info["spot_colors"]:
            add_issue(
                "error",
                "Tons directs",
                "SPOT_COLORS_FORBIDDEN",
                f"Page {page_num} : Tons directs interdits détectés : {', '.join(res_info['spot_colors'])}.",
                page_num=page_num,
                fixable=True,
                suggested_action="convert_spots_to_cmyk",
            )
        elif len(res_info["spot_colors"]) > max_spots:
            add_issue(
                "warning",
                "Tons directs",
                "TOO_MANY_SPOTS",
                f"Page {page_num} : {len(res_info['spot_colors'])} tons directs (max {max_spots}).",
                page_num=page_num,
            )

        page_barcodes: List[Dict[str, Any]] = []
        if rules.get("check_barcodes") and (raw_drawings or raw_img_infos):
            try:
                from engine.barcode_checker import detect_page_barcodes
                page_barcodes = detect_page_barcodes(doc, page_num)
                for bc in page_barcodes:
                    bc_label = "QR code" if bc["kind"] == "qr_2d" else "Code-barres 1D"
                    if not bc["is_pure_black"]:
                        add_issue(
                            "error",
                            "Codes-barres & QR",
                            "BARCODE_NOT_PURE_BLACK",
                            f"Page {page_num} : {bc_label} ({bc['colorspace']}) non composé en 100 % Noir pur — risque de décalage au repérage.",
                            page_num=page_num,
                            bbox_pt=bc["bbox_pt"],
                            fixable=True,
                            suggested_action="fix_barcodes_pure_black",
                        )
                    elif bc["source"] == "vector" and not bc["is_overprint"]:
                        add_issue(
                            "warning",
                            "Codes-barres & QR",
                            "BARCODE_KNOCKOUT",
                            f"Page {page_num} : {bc_label} vectoriel en défonce (sans surimpression du noir).",
                            page_num=page_num,
                            bbox_pt=bc["bbox_pt"],
                            fixable=True,
                            suggested_action="fix_barcodes_pure_black",
                        )
                    if bc["source"] == "raster" and bc.get("effective_dpi") and float(bc["effective_dpi"]) < 300.0:
                        add_issue(
                            "warning",
                            "Codes-barres & QR",
                            "BARCODE_LOW_RES",
                            f"Page {page_num} : {bc_label} image à {bc['effective_dpi']} DPI (< 300 DPI).",
                            page_num=page_num,
                            bbox_pt=bc["bbox_pt"],
                        )
            except Exception:
                page_barcodes = []

        pages_summary.append(
            {
                "page": page_num,
                "safe_margin_mm": safe_margin_mm,
                "barcodes": page_barcodes,
                "rotation": page.rotation,
                "display_rect_pt": rect_to_pt(page.rect),
                "boxes_declared": box_presence,
                "boxes_mm": {
                    "MediaBox": rect_to_mm(mediabox_disp),
                    "CropBox": rect_to_mm(cropbox * disp_mat),
                    "TrimBox": rect_to_mm(trimbox_disp),
                    "BleedBox": rect_to_mm(bleedbox_disp),
                    "ArtBox": rect_to_mm(artbox * disp_mat),
                },
                "boxes_pt": {
                    "MediaBox": rect_to_pt(mediabox_disp),
                    "CropBox": rect_to_pt(cropbox * disp_mat),
                    "TrimBox": rect_to_pt(trimbox_disp),
                    "BleedBox": rect_to_pt(bleedbox_disp),
                    "ArtBox": rect_to_pt(artbox * disp_mat),
                },
                "bleed_margins_mm": {
                    "left": bleed_left_mm,
                    "right": bleed_right_mm,
                    "top": bleed_top_mm,
                    "bottom": bleed_bottom_mm,
                },
                "resources": {
                    "spot_colors": res_info["spot_colors"],
                    "colorspaces": res_info["colorspaces"],
                    "has_transparency": res_info["has_transparency"],
                    "blend_modes": res_info["blend_modes"],
                    "has_overprint": res_info["has_overprint"],
                    "white_overprint_suspected": res_info["white_overprint_suspected"],
                    "has_knockout_black_text": res_info["has_knockout_black_text"],
                },
                "tac": tac_stats,
                "counts": {
                    "images": len(page_images),
                    "texts": text_span_count,
                    "vectors": len(drawings),
                    "fonts": len(page_font_names),
                },
                "objects": (page_images + page_texts + page_vectors) if collect_objs else [],
                "objects_deferred": bool(include_objects and not collect_objs),
            }
        )

    emit(
        {
            "stage": "finalizing",
            "label": "Consolidation du rapport prépresse…",
            "detail": f"{len(issues)} point(s) relevé(s)",
            "page": doc.page_count,
            "total_pages": doc.page_count,
            "percent": 96,
        }
    )
    doc.close()

    errors_count = sum(1 for i in issues if i["severity"] == "error")
    warnings_count = sum(1 for i in issues if i["severity"] == "warning")
    info_count = sum(1 for i in issues if i["severity"] == "info")
    status = "FAILED" if errors_count > 0 else ("WARNING" if warnings_count > 0 else "PASSED")

    return {
        "status": status,
        "profile": {"id": profile.get("id"), "name": profile.get("name")},
        "document": doc_meta,
        "summary": {
            "errors": errors_count,
            "warnings": warnings_count,
            "info": info_count,
            "spot_colors": sorted(all_spot_colors),
            "fonts": list(all_fonts.values()),
        },
        "issues": issues,
        "pages": pages_summary,
    }
