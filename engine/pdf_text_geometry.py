"""
Isolated PDF Object Translation, Alignment & Inline Text Editing (PrintGuard Pro).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import fitz

from .pdf_analyzer import safe_save_pdf
from .pdf_overprint import tokenize_content_stream


def move_page_elements(
    input_path: str | Path,
    page_num: int,
    element_ids: List[str],
    dx_mm: float = 0.0,
    dy_mm: float = 0.0,
    align_mode: Optional[str] = None,
    safe_margin_mm: float = 3.0,
    output_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Translate or align selected elements (`vector`, `text`, `image`) on `page_num`
    in display millimeters without leaking graphics or text matrix state.
    """
    from .pdf_object_editor import (
        _TEXT_SHOW_OPS,
        _apply_stream_edits,
        _ensure_unshared_owner,
        _extract_editable_page_objects_internal,
        _fmt_num,
        _get_owner_stream_text,
        _parse_box_array,
        _write_owner_stream,
        pdf_user_to_display_matrix,
    )

    src = Path(input_path)
    out = Path(output_path) if output_path else src.with_name(f"{src.stem}_edited.pdf")
    if not element_ids:
        raise ValueError("Aucun élément sélectionné à déplacer.")

    doc = fitz.open(str(src))
    try:
        idx = max(0, min(doc.page_count - 1, page_num - 1))
        page = doc[idx]
        extracted = _extract_editable_page_objects_internal(doc, page_num=idx + 1, max_objects=2000)
        wanted = set(element_ids)
        targets = [el for el in extracted["_internal_elements"] if el["id"] in wanted]
        if not targets:
            raise ValueError("Élément(s) sélectionné(s) introuvable(s) sur cette page.")

        pdf_to_disp = pdf_user_to_display_matrix(doc, page)
        pt_per_mm = 72.0 / 25.4
        dx_disp_pt = float(dx_mm) * pt_per_mm
        dy_disp_pt = float(dy_mm) * pt_per_mm

        if align_mode:
            ux0 = min(float(el["bbox_pt"][0]) for el in targets)
            uy0 = min(float(el["bbox_pt"][1]) for el in targets)
            ux1 = max(float(el["bbox_pt"][2]) for el in targets)
            uy1 = max(float(el["bbox_pt"][3]) for el in targets)

            trim_pdf = _parse_box_array(doc, page.xref, "TrimBox")
            if trim_pdf is not None:
                trim_rect = fitz.Rect(*trim_pdf) * pdf_to_disp
            else:
                trim_rect = fitz.Rect(page.rect)

            safe_pt = max(0.0, float(safe_margin_mm)) * pt_per_mm
            dx_disp_pt = 0.0
            dy_disp_pt = 0.0
            mode_low = str(align_mode).strip().lower()

            if mode_low in ("center_h", "center"):
                dx_disp_pt = (trim_rect.x0 + trim_rect.x1) * 0.5 - (ux0 + ux1) * 0.5
            if mode_low in ("center_v", "center"):
                dy_disp_pt = (trim_rect.y0 + trim_rect.y1) * 0.5 - (uy0 + uy1) * 0.5
            if mode_low == "safe_inside":
                sx0 = trim_rect.x0 + safe_pt
                sy0 = trim_rect.y0 + safe_pt
                sx1 = trim_rect.x1 - safe_pt
                sy1 = trim_rect.y1 - safe_pt
                if sx1 >= sx0:
                    if ux0 < sx0:
                        dx_disp_pt = sx0 - ux0
                    elif ux1 > sx1:
                        dx_disp_pt = sx1 - ux1
                if sy1 >= sy0:
                    if uy0 < sy0:
                        dy_disp_pt = sy0 - uy0
                    elif uy1 > sy1:
                        dy_disp_pt = sy1 - uy1
            elif mode_low == "safe_left":
                dx_disp_pt = (trim_rect.x0 + safe_pt) - ux0
            elif mode_low == "safe_right":
                dx_disp_pt = (trim_rect.x1 - safe_pt) - ux1
            elif mode_low == "safe_top":
                dy_disp_pt = (trim_rect.y0 + safe_pt) - uy0
            elif mode_low == "safe_bottom":
                dy_disp_pt = (trim_rect.y1 - safe_pt) - uy1

        cloned_map: Dict[Tuple[int, int, int], int] = {}
        by_owner: Dict[int, List[Dict[str, Any]]] = {}
        for el in targets:
            eff_owner = _ensure_unshared_owner(doc, page, el, cloned_map)
            by_owner.setdefault(eff_owner, []).append(el)

        moved_count = 0
        for owner_xref, owner_els in by_owner.items():
            raw = _get_owner_stream_text(doc, page, owner_xref)
            ops = tokenize_content_stream(raw)
            edits: List[Tuple[int, int, str]] = []
            used_ranges: List[Tuple[int, int]] = []

            for el in owner_els:
                if el["type"] in ("vector", "image"):
                    if el["type"] == "vector" and el.get("has_clip"):
                        continue
                    op_s = el["op_start"]
                    op_e = el["op_end"]
                    if not (0 <= op_s < len(ops) and 0 <= op_e < len(ops)):
                        continue
                    sp = ops[op_s][2]
                    ep = ops[op_e][3]
                    if any(not (ep <= r0 or sp >= r1) for r0, r1 in used_ranges):
                        continue
                    ctm = fitz.Matrix(*el.get("_raw_ctm", [1, 0, 0, 1, 0, 0]))
                    total_mat = ctm * pdf_to_disp
                    if abs(total_mat.a * total_mat.d - total_mat.b * total_mat.c) < 1e-9:
                        continue
                    inv_mat = ~total_mat
                    d_loc = (fitz.Point(dx_disp_pt, dy_disp_pt) * inv_mat) - (fitz.Point(0.0, 0.0) * inv_mat)
                    used_ranges.append((sp, ep))
                    edits.append((sp, sp, f"q 1 0 0 1 {_fmt_num(d_loc.x)} {_fmt_num(d_loc.y)} cm\n"))
                    edits.append((ep, ep, "\nQ"))
                    moved_count += 1

                elif el["type"] == "text":
                    indices = [k for k in el.get("op_indices", [el["op_start"]]) if 0 <= k < len(ops)]
                    if not indices:
                        continue
                    op_first = indices[0]
                    op_last = indices[-1]
                    bt_idx = None
                    for k in range(op_first - 1, -1, -1):
                        if ops[k][0] == "BT":
                            bt_idx = k
                            break
                        if ops[k][0] == "ET":
                            break
                    et_idx = None
                    if bt_idx is not None:
                        for k in range(op_last + 1, len(ops)):
                            if ops[k][0] == "ET":
                                et_idx = k
                                break
                            if ops[k][0] == "BT":
                                break
                    bt_exclusive = False
                    if bt_idx is not None and et_idx is not None:
                        other_shows = [
                            k for k in range(bt_idx + 1, et_idx)
                            if ops[k][0] in _TEXT_SHOW_OPS and k not in indices
                        ]
                        bt_exclusive = len(other_shows) == 0

                    ctm = fitz.Matrix(*el.get("_raw_ctm", [1, 0, 0, 1, 0, 0]))
                    total_ctm = ctm * pdf_to_disp
                    if abs(total_ctm.a * total_ctm.d - total_ctm.b * total_ctm.c) < 1e-9:
                        continue
                    inv_ctm = ~total_ctm
                    d_ctm = (fitz.Point(dx_disp_pt, dy_disp_pt) * inv_ctm) - (fitz.Point(0.0, 0.0) * inv_ctm)

                    if bt_exclusive and bt_idx is not None and et_idx is not None:
                        sp = ops[bt_idx][2]
                        ep = ops[et_idx][3]
                        if any(not (ep <= r0 or sp >= r1) for r0, r1 in used_ranges):
                            continue
                        used_ranges.append((sp, ep))
                        edits.append((sp, sp, f"q 1 0 0 1 {_fmt_num(d_ctm.x)} {_fmt_num(d_ctm.y)} cm\n"))
                        edits.append((ep, ep, "\nQ"))
                    else:
                        sp = ops[op_first][2]
                        ep = ops[op_last][3]
                        if any(not (ep <= r0 or sp >= r1) for r0, r1 in used_ranges):
                            continue
                        used_ranges.append((sp, ep))
                        tm = el.get("_raw_tm", [1, 0, 0, 1, 0, 0])
                        tlm = el.get("_raw_tlm", tm)
                        tm_new = (tm[0], tm[1], tm[2], tm[3], tm[4] + d_ctm.x, tm[5] + d_ctm.y)
                        tm_cmd = " ".join(_fmt_num(v) for v in tm_new) + " Tm "
                        restore_cmd = " " + " ".join(_fmt_num(v) for v in tlm) + " Tm"
                        edits.append((sp, sp, tm_cmd))
                        edits.append((ep, ep, restore_cmd))
                    moved_count += 1

            if edits:
                new_stream = _apply_stream_edits(raw, edits)
                _write_owner_stream(doc, page, owner_xref, new_stream)

        saved_path = safe_save_pdf(doc, src, out, garbage=3)
        return {
            "output_path": str(saved_path),
            "moved_count": moved_count,
            "dx_mm": round(dx_disp_pt / pt_per_mm, 2),
            "dy_mm": round(dy_disp_pt / pt_per_mm, 2),
        }
    except Exception:
        doc.close()
        raise


def _pick_std_font_name(font_name: str) -> str:
    low = (font_name or "").lower()
    bold = any(k in low for k in ("bold", "black", "heavy", "demi", "semibold", "medium"))
    italic = any(k in low for k in ("italic", "oblique", "slant"))
    if any(k in low for k in ("cour", "mono", "consola", "menlo", "code")):
        return "cobi" if (bold and italic) else "cobo" if bold else "coit" if italic else "cour"
    if any(k in low for k in ("times", "serif", "garamond", "georgia", "palatino", "minion", "tiro")):
        return "tibi" if (bold and italic) else "tibo" if bold else "tiit" if italic else "tiro"
    return "hebi" if (bold and italic) else "hebo" if bold else "heit" if italic else "helv"


def _escape_pdf_literal_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def edit_page_text_element(
    input_path: str | Path,
    page_num: int,
    element_id: str,
    new_text: str,
    output_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Edit the text content of a single isolated text element on `page_num`.
    Patches the native `Tj` operator directly when the font uses a standard ASCII encoding;
    otherwise replaces the old operator cleanly and renders the replacement at exact position,
    font size, color space (CMYK/RGB/Gray), and overprint state.
    """
    from .pdf_object_editor import (
        _apply_stream_edits,
        _default_color_state,
        _ensure_unshared_owner,
        _extract_editable_page_objects_internal,
        _get_or_create_op_gs,
        _get_owner_stream_text,
        _write_owner_stream,
    )

    src = Path(input_path)
    out = Path(output_path) if output_path else src.with_name(f"{src.stem}_edited.pdf")
    if new_text is None or not str(new_text).strip():
        raise ValueError("Le texte de remplacement ne peut pas être vide.")
    text_str = str(new_text)

    doc = fitz.open(str(src))
    try:
        idx = max(0, min(doc.page_count - 1, page_num - 1))
        page = doc[idx]
        extracted = _extract_editable_page_objects_internal(doc, page_num=idx + 1, max_objects=2000)
        targets = [el for el in extracted["_internal_elements"] if el["id"] == element_id]
        if not targets:
            raise ValueError("Élément texte introuvable sur cette page.")
        target = targets[0]
        if target.get("type") != "text":
            raise ValueError("L'élément sélectionné n'est pas un texte.")

        old_text = target.get("text", "")
        cloned_map: Dict[Tuple[int, int, int], int] = {}
        owner_xref = _ensure_unshared_owner(doc, page, target, cloned_map)
        raw = _get_owner_stream_text(doc, page, owner_xref)
        ops = tokenize_content_stream(raw)
        indices = [k for k in target.get("op_indices", [target["op_start"]]) if 0 <= k < len(ops)]
        if not indices:
            raise ValueError("Opérateur texte introuvable dans le flux PDF.")

        font_res = target.get("_raw_font_res", "")
        is_ascii = all(32 <= ord(c) < 127 for c in text_str)
        can_patch_direct = False
        if len(indices) == 1 and ops[indices[0]][0] == "Tj" and is_ascii and font_res:
            try:
                rt, rv = doc.xref_get_key(owner_xref, f"Resources/Font/{font_res}")
                if rt == "null" and owner_xref != page.xref:
                    rt, rv = doc.xref_get_key(page.xref, f"Resources/Font/{font_res}")
                if rt == "xref":
                    fx = int(rv.split()[0])
                    f_obj = doc.xref_object(fx, compressed=True)
                    is_type0 = "/Subtype /Type0" in f_obj or "/Subtype/Type0" in f_obj
                    has_diff = "/Differences" in f_obj
                    if not is_type0 and not has_diff:
                        if any(bf in f_obj for bf in ("Helvetica", "Times", "Courier", "Arial")):
                            can_patch_direct = True
                        elif old_text and all(c in old_text for c in text_str if c != " "):
                            can_patch_direct = True
            except Exception:
                can_patch_direct = False

        if can_patch_direct:
            _, _, sp, ep = ops[indices[0]]
            new_cmd = f"({_escape_pdf_literal_str(text_str)}) Tj"
            new_stream = _apply_stream_edits(raw, [(sp, ep, new_cmd)])
            _write_owner_stream(doc, page, owner_xref, new_stream)
            font_mode = "preserved"
        else:
            edits: List[Tuple[int, int, str]] = []
            for k in indices:
                op_name, _, sp, ep = ops[k]
                if op_name in ("Tj", "TJ"):
                    edits.append((sp, ep, ""))
                elif op_name in ("'", '"'):
                    edits.append((sp, ep, "T*"))
            new_stream = _apply_stream_edits(raw, edits)
            _write_owner_stream(doc, page, owner_xref, new_stream)

            raw_col = target.get("_raw_fill") or _default_color_state()
            mode = raw_col.get("mode", "CMYK")
            vals = raw_col.get("values") or [0.0, 0.0, 0.0, 1.0]
            if mode == "CMYK" and len(vals) >= 4:
                color_arg: Any = tuple(max(0.0, min(1.0, float(v))) for v in vals[:4])
            elif mode == "Spot":
                tint = float(vals[0]) if vals else 1.0
                alt = raw_col.get("alt_cmyk") or [0.0, 0.0, 0.0, 1.0]
                color_arg = tuple(max(0.0, min(1.0, float(c) * tint)) for c in alt[:4])
            elif mode == "RGB" and len(vals) >= 3:
                color_arg = tuple(max(0.0, min(1.0, float(v))) for v in vals[:3])
            elif mode == "Gray" and vals:
                color_arg = (max(0.0, min(1.0, float(vals[0]))),)
            else:
                color_arg = (0.0, 0.0, 0.0, 1.0)

            ox, oy = target.get("_origin_disp", [target["bbox_pt"][0], target["bbox_pt"][3]])
            fontsize = max(2.0, float(target.get("size_pt") or 10.0))
            std_font = _pick_std_font_name(target.get("font", ""))
            op_fill = bool(target.get("overprint_fill"))
            op_stroke = bool(target.get("overprint_stroke"))
            gs_name = (
                _get_or_create_op_gs(doc, page.xref, op_stroke, op_fill, 1, {}, {})
                if (op_fill or op_stroke)
                else None
            )

            c_before = len(page.get_contents())
            page.insert_text(
                fitz.Point(float(ox), float(oy)),
                text_str,
                fontsize=fontsize,
                fontname=std_font,
                color=color_arg,
            )
            if gs_name:
                c_after = page.get_contents()
                if len(c_after) > c_before:
                    new_cx = c_after[-1]
                    s_txt = doc.xref_stream(new_cx).decode("latin1", errors="ignore")
                    doc.update_stream(new_cx, f"q /{gs_name} gs\n{s_txt}\nQ\n".encode("latin1"))
            font_mode = "substituted"

        saved_path = safe_save_pdf(doc, src, out, garbage=3)
        return {
            "output_path": str(saved_path),
            "updated": True,
            "font_mode": font_mode,
            "old_text": old_text,
            "new_text": text_str,
        }
    except Exception:
        doc.close()
        raise
