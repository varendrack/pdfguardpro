"""
Vector Font Outlining (Convert Text to Bézier Curves) Engine (PrintGuard Pro).
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Set, Tuple

import fitz

from .pdf_overprint import tokenize_content_stream


def _parse_svg_transform(transform_str: Optional[str]) -> fitz.Matrix:
    """Parse SVG `transform` attribute (`matrix`, `translate`, `scale`, `rotate`) into `fitz.Matrix`."""
    mat = fitz.Matrix(1, 0, 0, 1, 0, 0)
    if not transform_str:
        return mat
    for fn, args_str in re.findall(r"(matrix|translate|scale|rotate)\s*\(([^)]+)\)", transform_str):
        nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", args_str)]
        if fn == "matrix" and len(nums) >= 6:
            m = fitz.Matrix(nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif fn == "translate" and len(nums) >= 1:
            m = fitz.Matrix(1, 0, 0, 1, nums[0], nums[1] if len(nums) > 1 else 0.0)
        elif fn == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) > 1 else sx
            m = fitz.Matrix(sx, 0, 0, sy, 0, 0)
        elif fn == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            c_a, s_a = math.cos(rad), math.sin(rad)
            m = fitz.Matrix(c_a, s_a, -s_a, c_a, 0, 0)
        else:
            continue
        mat = m * mat
    return mat


def _svg_d_to_pdf_cmds(d_str: str, mat: fitz.Matrix) -> str:
    """Convert an SVG path `d` string into transformed PDF vector path construction operators."""
    from .pdf_object_editor import _fmt_num

    tokens = re.findall(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d_str)
    if not tokens:
        return ""
    out: List[str] = []
    idx = 0
    cmd = ""
    cx = cy = 0.0
    sx = sy = 0.0
    last_ctrl_x = last_ctrl_y = 0.0
    prev_cmd = ""

    def _pt(px: float, py: float) -> str:
        p = fitz.Point(px, py) * mat
        return f"{_fmt_num(p.x)} {_fmt_num(p.y)}"

    def _is_num(pos: int) -> bool:
        return pos < len(tokens) and not tokens[pos].isalpha()

    while idx < len(tokens):
        if tokens[idx].isalpha():
            cmd = tokens[idx]
            idx += 1
            if cmd in ("Z", "z"):
                out.append("h")
                cx, cy = sx, sy
                prev_cmd = cmd
                continue
        if not cmd:
            break

        if cmd in ("M", "m"):
            first = True
            while _is_num(idx):
                nx = float(tokens[idx])
                ny = float(tokens[idx + 1])
                idx += 2
                if cmd == "m":
                    nx += cx
                    ny += cy
                cx, cy = nx, ny
                if first:
                    sx, sy = cx, cy
                    out.append(f"{_pt(cx, cy)} m")
                    first = False
                else:
                    out.append(f"{_pt(cx, cy)} l")
            prev_cmd = cmd
            cmd = "L" if cmd == "M" else "l"
        elif cmd in ("L", "l"):
            while _is_num(idx):
                nx = float(tokens[idx])
                ny = float(tokens[idx + 1])
                idx += 2
                if cmd == "l":
                    nx += cx
                    ny += cy
                cx, cy = nx, ny
                out.append(f"{_pt(cx, cy)} l")
            prev_cmd = cmd
        elif cmd in ("H", "h"):
            while _is_num(idx):
                nx = float(tokens[idx])
                idx += 1
                if cmd == "h":
                    nx += cx
                cx = nx
                out.append(f"{_pt(cx, cy)} l")
            prev_cmd = cmd
        elif cmd in ("V", "v"):
            while _is_num(idx):
                ny = float(tokens[idx])
                idx += 1
                if cmd == "v":
                    ny += cy
                cy = ny
                out.append(f"{_pt(cx, cy)} l")
            prev_cmd = cmd
        elif cmd in ("C", "c"):
            while _is_num(idx):
                x1, y1 = float(tokens[idx]), float(tokens[idx + 1])
                x2, y2 = float(tokens[idx + 2]), float(tokens[idx + 3])
                x3, y3 = float(tokens[idx + 4]), float(tokens[idx + 5])
                idx += 6
                if cmd == "c":
                    x1, y1 = cx + x1, cy + y1
                    x2, y2 = cx + x2, cy + y2
                    x3, y3 = cx + x3, cy + y3
                out.append(f"{_pt(x1, y1)} {_pt(x2, y2)} {_pt(x3, y3)} c")
                last_ctrl_x, last_ctrl_y = x2, y2
                cx, cy = x3, y3
            prev_cmd = cmd
        elif cmd in ("S", "s"):
            while _is_num(idx):
                x2, y2 = float(tokens[idx]), float(tokens[idx + 1])
                x3, y3 = float(tokens[idx + 2]), float(tokens[idx + 3])
                idx += 4
                if prev_cmd in ("C", "c", "S", "s"):
                    x1, y1 = 2 * cx - last_ctrl_x, 2 * cy - last_ctrl_y
                else:
                    x1, y1 = cx, cy
                if cmd == "s":
                    x2, y2 = cx + x2, cy + y2
                    x3, y3 = cx + x3, cy + y3
                out.append(f"{_pt(x1, y1)} {_pt(x2, y2)} {_pt(x3, y3)} c")
                last_ctrl_x, last_ctrl_y = x2, y2
                cx, cy = x3, y3
                prev_cmd = cmd
        elif cmd in ("Q", "q"):
            while _is_num(idx):
                qx, qy = float(tokens[idx]), float(tokens[idx + 1])
                x, y = float(tokens[idx + 2]), float(tokens[idx + 3])
                idx += 4
                if cmd == "q":
                    qx, qy = cx + qx, cy + qy
                    x, y = cx + x, cy + y
                c1x = cx + (2.0 / 3.0) * (qx - cx)
                c1y = cy + (2.0 / 3.0) * (qy - cy)
                c2x = x + (2.0 / 3.0) * (qx - x)
                c2y = y + (2.0 / 3.0) * (qy - y)
                out.append(f"{_pt(c1x, c1y)} {_pt(c2x, c2y)} {_pt(x, y)} c")
                last_ctrl_x, last_ctrl_y = qx, qy
                cx, cy = x, y
            prev_cmd = cmd
        elif cmd in ("T", "t"):
            while _is_num(idx):
                x, y = float(tokens[idx]), float(tokens[idx + 1])
                idx += 2
                if prev_cmd in ("Q", "q", "T", "t"):
                    qx, qy = 2 * cx - last_ctrl_x, 2 * cy - last_ctrl_y
                else:
                    qx, qy = cx, cy
                if cmd == "t":
                    x, y = cx + x, cy + y
                c1x = cx + (2.0 / 3.0) * (qx - cx)
                c1y = cy + (2.0 / 3.0) * (qy - cy)
                c2x = x + (2.0 / 3.0) * (qx - x)
                c2y = y + (2.0 / 3.0) * (qy - y)
                out.append(f"{_pt(c1x, c1y)} {_pt(c2x, c2y)} {_pt(x, y)} c")
                last_ctrl_x, last_ctrl_y = qx, qy
                cx, cy = x, y
                prev_cmd = cmd
        else:
            idx += 1
    return " ".join(out)


def outline_document_fonts(
    doc: fitz.Document,
    pages: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """
    Convert all live text glyphs on selected pages into pure PDF vector Bézier outlines,
    preserving native CMYK / Spot / Overprint color states and removing embedded Font objects.
    """
    from .pdf_object_editor import (
        _apply_stream_edits,
        _default_color_state,
        _extract_editable_page_objects_internal,
        _fmt_num,
        _get_or_create_op_gs,
        _get_or_create_spot_cs,
        _get_owner_stream_text,
        _write_owner_stream,
        extract_detailed_colorspace_map,
        extract_xobject_details_map,
        pdf_user_to_display_matrix,
    )

    target_pages = pages if pages is not None else list(range(1, doc.page_count + 1))
    pages_outlined = 0
    glyphs_outlined = 0
    spot_cs_cache: Dict[Tuple[int, str, Tuple[float, ...]], str] = {}
    op_gs_cache: Dict[Tuple[int, bool, bool, int], str] = {}
    op_gs_xref_cache: Dict[Tuple[bool, bool, int], int] = {}

    def _strip_text_ops_in_owner(page_obj: fitz.Page, owner_xref: int, visited: Set[int], depth: int) -> None:
        if depth > 8 or owner_xref in visited:
            return
        visited.add(owner_xref)
        xo_map = extract_xobject_details_map(doc, owner_xref)
        for xo in xo_map.values():
            if xo.get("kind") == "Form":
                _strip_text_ops_in_owner(page_obj, xo["xref"], visited, depth + 1)

        raw = _get_owner_stream_text(doc, page_obj, owner_xref)
        if not raw.strip():
            return
        ops = tokenize_content_stream(raw)
        edits: List[Tuple[int, int, str]] = []
        for op_name, _, sp, ep in ops:
            if op_name in ("Tj", "TJ"):
                edits.append((sp, ep, ""))
            elif op_name in ("'", '"'):
                edits.append((sp, ep, "T*"))
        if edits:
            new_stream = _apply_stream_edits(raw, edits)
            _write_owner_stream(doc, page_obj, owner_xref, new_stream)

        try:
            rt, rv = doc.xref_get_key(owner_xref, "Resources")
            if rt == "xref":
                doc.xref_set_key(int(rv.split()[0]), "Font", "null")
            elif rt == "dict":
                doc.xref_set_key(owner_xref, "Resources/Font", "null")
        except Exception:
            pass

    for pno in target_pages:
        if pno < 1 or pno > doc.page_count:
            continue
        page = doc[pno - 1]
        svg_str = page.get_svg_image(text_as_path=True)
        root = ET.fromstring(svg_str)

        defs_paths: Dict[str, str] = {}
        for el in root.iter():
            tag = el.tag.split("}")[-1]
            if tag == "path":
                pid = el.attrib.get("id")
                d_val = el.attrib.get("d")
                if pid and d_val:
                    defs_paths[pid] = d_val

        extracted = _extract_editable_page_objects_internal(doc, page_num=pno, max_objects=5000)
        text_els = [e for e in extracted["_internal_elements"] if e.get("type") == "text"]
        page_cs_map = extract_detailed_colorspace_map(doc, page.xref)

        inv_pdf_to_disp = ~pdf_user_to_display_matrix(doc, page)
        outline_chunks: List[str] = []
        page_glyphs = 0

        def _match_text_el(gx: float, gy: float) -> Optional[Dict[str, Any]]:
            best_el = None
            best_d2 = 1e12
            for tel in text_els:
                bx0, by0, bx1, by1 = tel["bbox_pt"]
                if bx0 - 12 <= gx <= bx1 + 12 and by0 - 12 <= gy <= by1 + 12:
                    cx_b = (bx0 + bx1) * 0.5
                    cy_b = (by0 + by1) * 0.5
                    d2 = (gx - cx_b) ** 2 + (gy - cy_b) ** 2
                    if bx0 <= gx <= bx1 and by0 <= gy <= by1:
                        d2 *= 0.25
                    if d2 < best_d2:
                        best_d2 = d2
                        best_el = tel
            return best_el

        def _color_prefix_for_glyph(matched_el: Optional[Dict[str, Any]], fill_hex: str) -> str:
            parts: List[str] = []
            if matched_el is not None:
                op_f = bool(matched_el.get("overprint_fill"))
                op_s = bool(matched_el.get("overprint_stroke"))
                opm = int(matched_el.get("opm", 0))
                if op_f or op_s:
                    gs_n = _get_or_create_op_gs(
                        doc, page.xref, op_s, op_f, opm, op_gs_cache, op_gs_xref_cache
                    )
                    parts.append(f"/{gs_n} gs")
                raw_fill = matched_el.get("_raw_fill") or _default_color_state()
                mode = raw_fill.get("mode", "CMYK")
                vals = raw_fill.get("values") or [0.0, 0.0, 0.0, 1.0]
                if mode == "Spot" and raw_fill.get("spot_name"):
                    sname = raw_fill["spot_name"]
                    alt = raw_fill.get("alt_cmyk") or [0.0, 0.0, 0.0, 1.0]
                    cs_res, _ = _get_or_create_spot_cs(
                        doc, page.xref, sname, alt, page_cs_map, spot_cs_cache
                    )
                    tint = vals[0] if vals else 1.0
                    parts.append(f"/{cs_res} cs {_fmt_num(tint)} scn")
                elif mode == "CMYK" and len(vals) >= 4:
                    parts.append(" ".join(_fmt_num(v) for v in vals[:4]) + " k")
                elif mode == "RGB" and len(vals) >= 3:
                    parts.append(" ".join(_fmt_num(v) for v in vals[:3]) + " rg")
                elif mode == "Gray" and vals:
                    parts.append(f"{_fmt_num(vals[0])} g")
                return " ".join(parts)

            hx = (fill_hex or "#000000").strip()
            if hx.startswith("#") and len(hx) == 7:
                r = int(hx[1:3], 16) / 255.0
                g = int(hx[3:5], 16) / 255.0
                b = int(hx[5:7], 16) / 255.0
                if abs(r - g) < 0.02 and abs(g - b) < 0.02:
                    return f"{_fmt_num(r)} g"
                return f"{_fmt_num(r)} {_fmt_num(g)} {_fmt_num(b)} rg"
            return "0 0 0 1 k"

        def _walk_svg(node: ET.Element, parent_mat: fitz.Matrix, parent_fill: str) -> None:
            nonlocal page_glyphs
            tag = node.tag.split("}")[-1]
            if tag == "defs":
                return
            node_mat = _parse_svg_transform(node.attrib.get("transform")) * parent_mat
            node_fill = node.attrib.get("fill") or parent_fill
            if tag == "use":
                href = ""
                for ak, av in node.attrib.items():
                    if ak.endswith("href"):
                        href = av
                        break
                if href.startswith("#"):
                    d_str = defs_paths.get(href[1:])
                    if d_str:
                        m_pdf = node_mat * inv_pdf_to_disp
                        pdf_cmds = _svg_d_to_pdf_cmds(d_str, m_pdf)
                        if pdf_cmds:
                            matched = _match_text_el(node_mat.e, node_mat.f)
                            col_cmd = _color_prefix_for_glyph(matched, node_fill)
                            outline_chunks.append(f"q\n{col_cmd}\n{pdf_cmds} f\nQ\n")
                            page_glyphs += 1
            for child in node:
                _walk_svg(child, node_mat, node_fill)

        _walk_svg(root, fitz.Matrix(1, 0, 0, 1, 0, 0), "#000000")

        if page_glyphs > 0:
            _strip_text_ops_in_owner(page, page.xref, set(), 0)
            out_xref = doc.get_new_xref()
            doc.update_object(out_xref, "<<>>")
            doc.update_stream(out_xref, "".join(outline_chunks).encode("latin1"))
            cur_contents = page.get_contents()
            new_contents_arr = " ".join(f"{cx} 0 R" for cx in [*cur_contents, out_xref])
            doc.xref_set_key(page.xref, "Contents", f"[ {new_contents_arr} ]")
            pages_outlined += 1
            glyphs_outlined += page_glyphs

    return {
        "pages_outlined": pages_outlined,
        "glyphs_outlined": glyphs_outlined,
    }
