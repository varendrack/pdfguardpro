"""
Stream-level PDF Element Inspector & Isolated Editor (PrintGuard Pro).

Provides PitStop Pro-style interactive selection and editing on individual PDF objects:
1. Extract editable elements (vectors, text runs, raster images & masks) with exact
   display-space bounding boxes, native colorimetry (CMYK, RGB, Spot/Separation, Gray),
   and overprint/knockout state (`OP`/`op`/`OPM`).
2. Edit isolated element(s) colorimetry (convert color space, adjust tint/values, toggle
   Overprint / Knockout) without leaking graphics state to neighboring elements.
3. Delete isolated element(s) cleanly from page or Form XObject content streams without
   breaking `q`/`Q`, `BT`/`ET`, or clipping paths (`W`/`W*`).
"""
from __future__ import annotations

from collections import OrderedDict
import copy
import io
import math
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import fitz
import numpy as np
from PIL import Image

from .color_profiles import convert_pil_rgb_to_cmyk, rgb_tuple_to_cmyk
from .pdf_analyzer import rect_to_mm, rect_to_pt, safe_save_pdf
from .pdf_overprint import (
    _PG_PRESETS,
    _parse_dict_name_entries,
    _resolve_subdict_str,
    extract_extgstate_overprint_map,
    tokenize_content_stream,
)

_PAINT_OPS = {"f", "F", "f*", "S", "s", "B", "B*", "b", "b*", "Tj", "TJ", "'", '"', "Do", "sh", "BI"}
_PATH_CONSTRUCT_OPS = {"m", "l", "c", "v", "y", "h", "re"}
_FILL_PAINT_OPS = {"f", "F", "f*"}
_STROKE_PAINT_OPS = {"S", "s"}
_FILL_STROKE_PAINT_OPS = {"B", "B*", "b", "b*"}
_TEXT_SHOW_OPS = {"Tj", "TJ", "'", '"'}

_FILL_COLOR_OPS = {"rg", "k", "g", "cs", "sc", "scn"}
_STROKE_COLOR_OPS = {"RG", "K", "G", "CS", "SC", "SCN"}


def encode_pdf_name(name: str) -> str:
    """Encode a PDF name using `#XX` hex escapes for spaces, delimiters, `#`, and non-ASCII bytes."""
    out: List[str] = []
    for byte in name.encode("utf-8"):
        ch = chr(byte)
        if byte < 0x21 or byte > 0x7E or ch in "()<>[]{}/%#":
            out.append(f"#{byte:02X}")
        else:
            out.append(ch)
    return "".join(out)


def decode_pdf_name(pdf_name: str) -> str:
    """Decode `#XX` hex escapes in a PDF name."""
    raw = pdf_name[1:] if pdf_name.startswith("/") else pdf_name
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == "#" and i + 2 < n:
            hex_part = raw[i + 1 : i + 3]
            if re.fullmatch(r"[0-9A-Fa-f]{2}", hex_part):
                out.append(int(hex_part, 16))
                i += 3
                continue
        out.extend(raw[i].encode("latin1", errors="ignore"))
        i += 1
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return out.decode("latin1", errors="replace")


def _parse_box_array(doc: fitz.Document, page_xref: int, key: str) -> Optional[Tuple[float, float, float, float]]:
    try:
        bt, bv = doc.xref_get_key(page_xref, key)
        if bt == "xref":
            bv = doc.xref_object(int(bv.split()[0]), compressed=True)
        if not bv or bt == "null":
            return None
        nums = [float(x) for x in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)", bv)]
        if len(nums) >= 4:
            x0, x1 = min(nums[0], nums[2]), max(nums[0], nums[2])
            y0, y1 = min(nums[1], nums[3]), max(nums[1], nums[3])
            return (x0, y0, x1, y1)
    except Exception:
        pass
    return None


def pdf_user_to_display_matrix(doc: fitz.Document, page: fitz.Page) -> fitz.Matrix:
    """
    Transform raw PDF user-space coordinates into MuPDF display coordinates (`page.rect`),
    handling shifted MediaBox/CropBox origins and all page rotations (0, 90, 180, 270).
    """
    mb = _parse_box_array(doc, page.xref, "MediaBox") or (
        page.mediabox.x0,
        page.mediabox.y0,
        page.mediabox.x1,
        page.mediabox.y1,
    )
    cb = _parse_box_array(doc, page.xref, "CropBox")
    if cb is not None:
        cx0 = max(mb[0], cb[0])
        cy0 = max(mb[1], cb[1])
        cx1 = min(mb[2], cb[2])
        cy1 = min(mb[3], cb[3])
        if cx1 <= cx0 or cy1 <= cy0:
            cx0, cy0, cx1, cy1 = mb
    else:
        cx0, cy0, cx1, cy1 = mb
    return fitz.Matrix(1, 0, 0, -1, -cx0, cy1) * page.rotation_matrix


def register_resource(
    doc: fitz.Document,
    owner_xref: int,
    subdict: str,
    res_name: str,
    ref_value: str,
) -> None:
    """
    Safely register `/<res_name> <ref_value>` in `owner_xref`'s `/Resources/<subdict>`,
    resolving indirect `/Resources` and `/<subdict>` dictionaries first.
    """
    rt, rv = doc.xref_get_key(owner_xref, "Resources")
    if rt == "null":
        try:
            obj_str = doc.xref_object(owner_xref, compressed=True)
        except Exception:
            obj_str = ""
        if "/Subtype /Form" in obj_str or "/Subtype/Form" in obj_str:
            for p_idx in range(doc.page_count):
                register_resource(doc, doc[p_idx].xref, subdict, res_name, ref_value)
            return
        doc.xref_set_key(owner_xref, f"Resources/{subdict}/{res_name}", ref_value)
        return

    if rt == "xref":
        res_xref = int(rv.split()[0])
        st, sv = doc.xref_get_key(res_xref, subdict)
        if st == "xref":
            doc.xref_set_key(int(sv.split()[0]), res_name, ref_value)
        else:
            doc.xref_set_key(res_xref, f"{subdict}/{res_name}", ref_value)
    else:
        st, sv = doc.xref_get_key(owner_xref, f"Resources/{subdict}")
        if st == "xref":
            doc.xref_set_key(int(sv.split()[0]), res_name, ref_value)
        else:
            doc.xref_set_key(owner_xref, f"Resources/{subdict}/{res_name}", ref_value)


def _get_or_create_op_gs(
    doc: fitz.Document,
    owner_xref: int,
    op_stroke: bool,
    op_fill: bool,
    opm: int,
    cache: Dict[Tuple[int, bool, bool, int], str],
    xref_cache: Dict[Tuple[bool, bool, int], int],
) -> str:
    opm_norm = 1 if opm else 0
    cache_key = (owner_xref, bool(op_stroke), bool(op_fill), opm_norm)
    if cache_key in cache:
        return cache[cache_key]

    preset_key = (bool(op_stroke), bool(op_fill))
    base_name, base_dict = _PG_PRESETS[preset_key]
    if opm_norm == 1:
        gs_name = base_name
        gs_dict = base_dict
    else:
        gs_name = f"{base_name}_M0"
        gs_dict = f"<< /Type /ExtGState /OP {'true' if op_stroke else 'false'} /op {'true' if op_fill else 'false'} /OPM 0 >>"

    x_key = (bool(op_stroke), bool(op_fill), opm_norm)
    if x_key not in xref_cache:
        x = doc.get_new_xref()
        doc.update_object(x, gs_dict)
        xref_cache[x_key] = x
    register_resource(doc, owner_xref, "ExtGState", gs_name, f"{xref_cache[x_key]} 0 R")
    cache[cache_key] = gs_name
    return gs_name


def _parse_separation_alt_cmyk(doc: fitz.Document, sep_str: str, spot_name: str) -> List[float]:
    m_c1 = re.search(r"/C1\s*\[([^\]]+)\]", sep_str)
    if not m_c1:
        for ref_s in re.findall(r"(\d+)\s+0\s+R", sep_str):
            try:
                fn_obj = doc.xref_object(int(ref_s), compressed=True)
                m_c1 = re.search(r"/C1\s*\[([^\]]+)\]", fn_obj)
                if m_c1:
                    break
            except Exception:
                continue
    if m_c1:
        vals = [float(v) for v in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)", m_c1.group(1))]
        if len(vals) >= 4:
            return [round(max(0.0, min(1.0, v)), 4) for v in vals[:4]]
        if len(vals) == 3:
            c, m, y, k = rgb_tuple_to_cmyk(vals[0], vals[1], vals[2])
            return [round(c, 4), round(m, 4), round(y, 4), round(k, 4)]
        if len(vals) == 1:
            return [0.0, 0.0, 0.0, round(max(0.0, min(1.0, vals[0])), 4)]
    if spot_name == "All":
        return [1.0, 1.0, 1.0, 1.0]
    if spot_name.lower() in ("white", "blanc", "varnish", "vernis"):
        return [0.0, 0.0, 0.0, 0.0]
    return [0.0, 0.85, 0.85, 0.0]


def _classify_detailed_colorspace(doc: fitz.Document, cs_val: str) -> Dict[str, Any]:
    txt = cs_val.strip()
    raw_ref = txt
    m_ref = re.match(r"^(\d+)\s+0\s+R$", txt)
    if m_ref:
        try:
            txt = doc.xref_object(int(m_ref.group(1)), compressed=True)
        except Exception:
            return {"kind": "Other", "n_components": 1, "spot_name": None, "alt_cmyk": None, "raw_ref": raw_ref}

    if "/Separation" in txt:
        m_sp = re.search(r"/Separation\s*/([^\s/\[\]<>()]+)", txt)
        spot_name = decode_pdf_name(m_sp.group(1)) if m_sp else "Spot"
        alt_cmyk = _parse_separation_alt_cmyk(doc, txt, spot_name)
        return {
            "kind": "Spot",
            "n_components": 1,
            "spot_name": spot_name,
            "alt_cmyk": alt_cmyk,
            "raw_ref": raw_ref,
        }
    if "/DeviceCMYK" in txt:
        return {"kind": "CMYK", "n_components": 4, "spot_name": None, "alt_cmyk": None, "raw_ref": raw_ref}
    if "/DeviceRGB" in txt:
        return {"kind": "RGB", "n_components": 3, "spot_name": None, "alt_cmyk": None, "raw_ref": raw_ref}
    if "/DeviceGray" in txt:
        return {"kind": "Gray", "n_components": 1, "spot_name": None, "alt_cmyk": None, "raw_ref": raw_ref}
    if "/ICCBased" in txt:
        m_icc = re.search(r"(\d+)\s+0\s+R", txt)
        if m_icc:
            try:
                icc_obj = doc.xref_object(int(m_icc.group(1)), compressed=True)
                m_n = re.search(r"/N\s+(\d+)\b", icc_obj)
                if m_n:
                    n_ch = int(m_n.group(1))
                    kind = "CMYK" if n_ch == 4 else ("RGB" if n_ch == 3 else ("Gray" if n_ch == 1 else "Other"))
                    return {"kind": kind, "n_components": n_ch, "spot_name": None, "alt_cmyk": None, "raw_ref": raw_ref}
            except Exception:
                pass
    if "/DeviceN" in txt:
        return {"kind": "DeviceN", "n_components": 4, "spot_name": None, "alt_cmyk": None, "raw_ref": raw_ref}
    return {"kind": "Other", "n_components": 1, "spot_name": None, "alt_cmyk": None, "raw_ref": raw_ref}


def extract_detailed_colorspace_map(doc: fitz.Document, owner_xref: int) -> Dict[str, Dict[str, Any]]:
    """Resolve `/Resources/ColorSpace` entries to detailed color descriptors."""
    cs_str = _resolve_subdict_str(doc, owner_xref, "ColorSpace")
    if not cs_str:
        return {}
    return {name: _classify_detailed_colorspace(doc, val) for name, val in _parse_dict_name_entries(cs_str)}


def extract_detailed_extgstate_map(doc: fitz.Document, owner_xref: int) -> Dict[str, Dict[str, Any]]:
    """Resolve `/Resources/ExtGState` entries including OP/op/OPM and alpha/blend mode."""
    base_op = extract_extgstate_overprint_map(doc, owner_xref)
    gs_str = _resolve_subdict_str(doc, owner_xref, "ExtGState")
    if not gs_str:
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for name, val in _parse_dict_name_entries(gs_str):
        obj_str = val
        m_ref = re.match(r"^(\d+)\s+0\s+R$", val.strip())
        if m_ref:
            try:
                obj_str = doc.xref_object(int(m_ref.group(1)), compressed=True)
            except Exception:
                continue
        op_info = base_op.get(name, {"OP": None, "op": None, "OPM": None})
        m_ca = re.search(r"/ca\s+([+-]?(?:\d+\.?\d*|\.\d+))", obj_str)
        m_CA = re.search(r"/CA\s+([+-]?(?:\d+\.?\d*|\.\d+))", obj_str)
        m_bm = re.search(r"/BM\s*/([A-Za-z]+)", obj_str)
        result[name] = {
            "OP": op_info.get("OP"),
            "op": op_info.get("op"),
            "OPM": op_info.get("OPM"),
            "ca": float(m_ca.group(1)) if m_ca else None,
            "CA": float(m_CA.group(1)) if m_CA else None,
            "BM": m_bm.group(1) if m_bm else None,
        }
    return result


def extract_xobject_details_map(doc: fitz.Document, owner_xref: int) -> Dict[str, Dict[str, Any]]:
    """Resolve `/Resources/XObject` entries into Form, Image, or ImageMask metadata."""
    xo_str = _resolve_subdict_str(doc, owner_xref, "XObject")
    if not xo_str:
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for name, val in _parse_dict_name_entries(xo_str):
        m_ref = re.match(r"^(\d+)\s+0\s+R$", val.strip())
        if not m_ref:
            continue
        xref = int(m_ref.group(1))
        try:
            obj_str = doc.xref_object(xref, compressed=True)
        except Exception:
            continue
        if "/Subtype /Form" in obj_str or "/Subtype/Form" in obj_str:
            mat = fitz.Matrix(1, 0, 0, 1, 0, 0)
            m_mat = re.search(r"/Matrix\s*\[([^\]]+)\]", obj_str)
            if m_mat:
                nums = [float(x) for x in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)", m_mat.group(1))]
                if len(nums) >= 6:
                    mat = fitz.Matrix(*nums[:6])
            result[name] = {"kind": "Form", "xref": xref, "matrix": mat}
        elif "/Subtype /Image" in obj_str or "/Subtype/Image" in obj_str:
            is_mask = bool(re.search(r"/ImageMask\s+true\b", obj_str))
            m_w = re.search(r"/Width\s+(\d+)", obj_str)
            m_h = re.search(r"/Height\s+(\d+)", obj_str)
            m_bpc = re.search(r"/BitsPerComponent\s+(\d+)", obj_str)
            cs_type, cs_val = doc.xref_get_key(xref, "ColorSpace")
            cs_info = _classify_detailed_colorspace(doc, cs_val or "") if cs_type != "null" else {
                "kind": "Gray" if is_mask else "Other",
                "n_components": 1,
                "spot_name": None,
                "alt_cmyk": None,
            }
            result[name] = {
                "kind": "ImageMask" if is_mask else "Image",
                "xref": xref,
                "width": int(m_w.group(1)) if m_w else 0,
                "height": int(m_h.group(1)) if m_h else 0,
                "bpc": int(m_bpc.group(1)) if m_bpc else (1 if is_mask else 8),
                "cs_info": cs_info,
            }
    return result


def _get_or_create_spot_cs(
    doc: fitz.Document,
    owner_xref: int,
    spot_name: str,
    alt_cmyk: List[float],
    existing_cs_map: Dict[str, Dict[str, Any]],
    cache: Dict[Tuple[int, str, Tuple[float, ...]], str],
) -> Tuple[str, int]:
    clean_name = (spot_name or "Spot").strip() or "Spot"
    norm_alt = [round(max(0.0, min(1.0, float(v))), 4) for v in (alt_cmyk or [0.0, 0.85, 0.85, 0.0])[:4]]
    while len(norm_alt) < 4:
        norm_alt.append(0.0)
    if clean_name == "All":
        norm_alt = [1.0, 1.0, 1.0, 1.0]

    for res_name, info in existing_cs_map.items():
        if info.get("kind") == "Spot" and info.get("spot_name") == clean_name:
            ex_alt = info.get("alt_cmyk") or [0.0, 0.0, 0.0, 1.0]
            if all(abs(ex_alt[i] - norm_alt[i]) <= 0.02 for i in range(4)):
                m_ref = re.match(r"^(\d+)\s+0\s+R$", str(info.get("raw_ref", "")).strip())
                if m_ref:
                    return res_name, int(m_ref.group(1))

    c_key = (owner_xref, clean_name, tuple(norm_alt))
    if c_key in cache:
        res_name = cache[c_key]
        info = existing_cs_map.get(res_name, {})
        m_ref = re.match(r"^(\d+)\s+0\s+R$", str(info.get("raw_ref", "")).strip())
        if m_ref:
            return res_name, int(m_ref.group(1))

    cs_xref = doc.get_new_xref()
    enc_name = encode_pdf_name(clean_name)
    c1_str = " ".join(_fmt_num(v) for v in norm_alt)
    doc.update_object(
        cs_xref,
        f"[ /Separation /{enc_name} /DeviceCMYK << /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [{c1_str}] /N 1 >> ]",
    )

    used_names = set(existing_cs_map.keys())
    idx = 1
    while f"PGSpot_{idx}" in used_names:
        idx += 1
    res_name = f"PGSpot_{idx}"
    ref_str = f"{cs_xref} 0 R"
    register_resource(doc, owner_xref, "ColorSpace", res_name, ref_str)
    existing_cs_map[res_name] = {
        "kind": "Spot",
        "n_components": 1,
        "spot_name": clean_name,
        "alt_cmyk": norm_alt,
        "raw_ref": ref_str,
    }
    cache[c_key] = res_name
    return res_name, cs_xref


def cmyk01_to_rgb01(c: float, m: float, y: float, k: float) -> Tuple[float, float, float]:
    r = (1.0 - max(0.0, min(1.0, c))) * (1.0 - max(0.0, min(1.0, k)))
    g = (1.0 - max(0.0, min(1.0, m))) * (1.0 - max(0.0, min(1.0, k)))
    b = (1.0 - max(0.0, min(1.0, y))) * (1.0 - max(0.0, min(1.0, k)))
    return (round(r, 4), round(g, 4), round(b, 4))


def rgb01_to_hex(r: float, g: float, b: float) -> str:
    ri = max(0, min(255, int(round(r * 255))))
    gi = max(0, min(255, int(round(g * 255))))
    bi = max(0, min(255, int(round(b * 255))))
    return f"#{ri:02x}{gi:02x}{bi:02x}"


def _fmt_num(val: float) -> str:
    v = round(float(val), 4)
    if abs(v) < 1e-5:
        return "0"
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s or "0"


def format_color_descriptor(color_state: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Build a UI/API-friendly color descriptor from an internal color-state dict."""
    if not color_state:
        return None
    mode = color_state.get("mode", "Gray")
    vals = [float(v) for v in color_state.get("values", [0.0])]
    if mode == "CMYK":
        while len(vals) < 4:
            vals.append(0.0)
        c, m, y, k = [max(0.0, min(1.0, v)) for v in vals[:4]]
        cmyk_pct = [round(c * 100.0, 1), round(m * 100.0, 1), round(y * 100.0, 1), round(k * 100.0, 1)]
        r, g, b = cmyk01_to_rgb01(c, m, y, k)
        return {
            "mode": "CMYK",
            "values": [c, m, y, k],
            "cmyk_pct": cmyk_pct,
            "tac_pct": round(sum(cmyk_pct), 1),
            "preview_hex": rgb01_to_hex(r, g, b),
            "label": f"CMJN {int(round(cmyk_pct[0]))}/{int(round(cmyk_pct[1]))}/{int(round(cmyk_pct[2]))}/{int(round(cmyk_pct[3]))}",
        }
    if mode == "RGB":
        while len(vals) < 3:
            vals.append(0.0)
        r, g, b = [max(0.0, min(1.0, v)) for v in vals[:3]]
        rgb_255 = [int(round(r * 255)), int(round(g * 255)), int(round(b * 255))]
        return {
            "mode": "RGB",
            "values": [r, g, b],
            "rgb_255": rgb_255,
            "preview_hex": rgb01_to_hex(r, g, b),
            "label": f"RVB {rgb_255[0]}, {rgb_255[1]}, {rgb_255[2]}",
        }
    if mode == "Spot":
        tint = max(0.0, min(1.0, vals[0] if vals else 1.0))
        spot_name = str(color_state.get("spot_name") or "Spot")
        alt = [float(v) for v in (color_state.get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0])[:4]]
        while len(alt) < 4:
            alt.append(0.0)
        eff = [v * tint for v in alt]
        r, g, b = cmyk01_to_rgb01(*eff)
        tint_pct = round(tint * 100.0, 1)
        alt_pct = [round(v * 100.0, 1) for v in alt]
        return {
            "mode": "Spot",
            "values": [tint],
            "spot_name": spot_name,
            "tint_pct": tint_pct,
            "alt_cmyk_pct": alt_pct,
            "tac_pct": round(sum(alt_pct) * tint, 1),
            "preview_hex": rgb01_to_hex(r, g, b),
            "label": f"{spot_name} ({int(round(tint_pct))}%)",
        }
    # Gray / Other
    g_val = max(0.0, min(1.0, vals[0] if vals else 0.0))
    ink_pct = round((1.0 - g_val) * 100.0, 1)
    return {
        "mode": "Gray",
        "values": [g_val],
        "gray_pct": ink_pct,
        "tac_pct": ink_pct,
        "preview_hex": rgb01_to_hex(g_val, g_val, g_val),
        "label": f"Gris {int(round(ink_pct))}% noir",
    }


def _nums(operands: List[Tuple[str, str]]) -> Optional[List[float]]:
    out: List[float] = []
    for kind, val in operands:
        if kind != "num":
            return None
        try:
            out.append(float(val))
        except ValueError:
            return None
    return out


def _decode_pdf_string_token(tok_kind: str, tok_val: str) -> str:
    if tok_kind == "str":
        s = tok_val[1:-1] if len(tok_val) >= 2 else tok_val
        out: List[str] = []
        i = 0
        while i < len(s):
            if s[i] == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                esc = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "(": "(", ")": ")", "\\": "\\"}
                if nxt in esc:
                    out.append(esc[nxt])
                    i += 2
                    continue
                m_oct = re.match(r"([0-7]{1,3})", s[i + 1 :])
                if m_oct:
                    out.append(chr(int(m_oct.group(1), 8)))
                    i += 1 + len(m_oct.group(1))
                    continue
                out.append(nxt)
                i += 2
            else:
                out.append(s[i])
                i += 1
        return "".join(out)
    if tok_kind == "hex":
        hx = re.sub(r"[^0-9A-Fa-f]", "", tok_val)
        if len(hx) % 2 == 1:
            hx += "0"
        try:
            raw = bytes.fromhex(hx)
            if len(raw) >= 2 and len(raw) % 2 == 0 and raw[0] == 0:
                return raw.decode("utf-16-be", errors="ignore")
            return raw.decode("latin1", errors="ignore")
        except Exception:
            return ""
    return ""


def _extract_raw_text_from_operands(op_name: str, operands: List[Tuple[str, str]]) -> str:
    if op_name == "Tj" and operands:
        return _decode_pdf_string_token(*operands[0])
    if op_name == "'" and operands:
        return _decode_pdf_string_token(*operands[0])
    if op_name == '"' and len(operands) >= 3:
        return _decode_pdf_string_token(*operands[2])
    if op_name == "TJ" and operands and operands[0][0] == "array":
        arr = operands[0][1]
        parts: List[str] = []
        i = 0
        n = len(arr)
        while i < n:
            if arr[i] == "(":
                depth = 1
                j = i + 1
                while j < n and depth > 0:
                    if arr[j] == "\\":
                        j += 2
                        continue
                    if arr[j] == "(":
                        depth += 1
                    elif arr[j] == ")":
                        depth -= 1
                    j += 1
                parts.append(_decode_pdf_string_token("str", arr[i:j]))
                i = j
            elif arr[i] == "<":
                j = arr.find(">", i + 1)
                if j == -1:
                    break
                parts.append(_decode_pdf_string_token("hex", arr[i : j + 1]))
                i = j + 1
            else:
                i += 1
        return "".join(parts)
    return ""


def _collect_mupdf_text_spans(page: fitz.Page) -> List[Dict[str, Any]]:
    rot_mat = page.rotation_matrix if page.rotation else fitz.Matrix(1, 0, 0, 1, 0, 0)
    spans_out: List[Dict[str, Any]] = []
    try:
        td = page.get_text("dict")
    except Exception:
        return spans_out
    for blk in td.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for line in blk.get("lines", []):
            for sp in line.get("spans", []):
                txt = sp.get("text", "")
                if not txt.strip():
                    continue
                bbox = fitz.Rect(sp.get("bbox", (0, 0, 0, 0))) * rot_mat
                origin = fitz.Point(sp.get("origin", (bbox.x0, bbox.y1))) * rot_mat
                spans_out.append(
                    {
                        "text": txt,
                        "font": sp.get("font", ""),
                        "size": float(sp.get("size", 10.0)),
                        "origin": origin,
                        "bbox": bbox,
                        "used": False,
                    }
                )
    return spans_out


def _match_mupdf_span(
    spans: List[Dict[str, Any]],
    origin_disp: fitz.Point,
    eff_size: float,
    raw_txt: str,
) -> Optional[Dict[str, Any]]:
    tol = max(5.0, eff_size * 0.75)
    best: Optional[Dict[str, Any]] = None
    best_score = float("inf")
    clean_raw = raw_txt.strip()
    for sp in spans:
        dx = sp["origin"].x - origin_disp.x
        dy = sp["origin"].y - origin_disp.y
        dist = math.hypot(dx, dy)
        if dist <= tol or sp["bbox"].contains(origin_disp):
            score = dist + (0.0 if not sp["used"] else 50.0)
            if clean_raw and clean_raw in sp["text"]:
                score -= 2.0
            if score < best_score:
                best_score = score
                best = sp
    if best is not None:
        best["used"] = True
    return best


def _default_color_state() -> Dict[str, Any]:
    return {"mode": "Gray", "cs_res_name": "DeviceGray", "values": [0.0], "spot_name": None, "alt_cmyk": None}


def _clone_gstate(st: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(st)
    out["ctm"] = fitz.Matrix(st["ctm"])
    out["fill"] = dict(st["fill"])
    out["fill"]["values"] = list(st["fill"]["values"])
    if st["fill"].get("alt_cmyk"):
        out["fill"]["alt_cmyk"] = list(st["fill"]["alt_cmyk"])
    out["stroke"] = dict(st["stroke"])
    out["stroke"]["values"] = list(st["stroke"]["values"])
    if st["stroke"].get("alt_cmyk"):
        out["stroke"]["alt_cmyk"] = list(st["stroke"]["alt_cmyk"])
    out["tm"] = fitz.Matrix(st["tm"])
    out["tlm"] = fitz.Matrix(st["tlm"])
    return out


def _colors_equal(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    if a.get("mode") != b.get("mode") or a.get("spot_name") != b.get("spot_name"):
        return False
    va, vb = a.get("values", []), b.get("values", [])
    if len(va) != len(vb):
        return False
    return all(abs(x - y) < 1e-3 for x, y in zip(va, vb))


_ELEMENTS_CACHE_LOCK = threading.Lock()
_ELEMENTS_CACHE: OrderedDict = OrderedDict()
_ELEMENTS_CACHE_MAX = 8


def extract_editable_page_objects(
    source: str | Path | fitz.Document,
    page_num: int = 1,
    max_objects: int = 800,
) -> Dict[str, Any]:
    """
    Parse page & nested Form XObject content streams into editable elements with
    exact display-space bounding boxes, native colorimetry, and overprint state.
    Uses a file mtime/size-keyed LRU cache for path inputs.
    """
    cache_key = None
    if isinstance(source, (str, Path)):
        try:
            p = Path(source).resolve()
            st = p.stat()
            cache_key = (str(p), st.st_mtime_ns, st.st_size, int(page_num), int(max_objects))
            with _ELEMENTS_CACHE_LOCK:
                cached = _ELEMENTS_CACHE.get(cache_key)
                if cached is not None:
                    _ELEMENTS_CACHE.move_to_end(cache_key)
                    return copy.deepcopy(cached)
        except OSError:
            cache_key = None

    res = _extract_editable_page_objects_internal(source, page_num=page_num, max_objects=max_objects)
    res.pop("_internal_elements", None)
    if cache_key is not None:
        with _ELEMENTS_CACHE_LOCK:
            _ELEMENTS_CACHE[cache_key] = copy.deepcopy(res)
            _ELEMENTS_CACHE.move_to_end(cache_key)
            while len(_ELEMENTS_CACHE) > _ELEMENTS_CACHE_MAX:
                _ELEMENTS_CACHE.popitem(last=False)
    return res


def _extract_editable_page_objects_internal(
    source: str | Path | fitz.Document,
    page_num: int = 1,
    max_objects: int = 800,
) -> Dict[str, Any]:
    owns_doc = not isinstance(source, fitz.Document)
    doc = fitz.open(str(source)) if owns_doc else source
    try:
        idx = max(0, min(doc.page_count - 1, page_num - 1))
        actual_page = idx + 1
        page = doc[idx]
        pdf_to_disp = pdf_user_to_display_matrix(doc, page)
        spans = _collect_mupdf_text_spans(page)

        elements: List[Dict[str, Any]] = []
        spot_registry: Dict[str, Dict[str, Any]] = {}

        def _record_spots(cs_map: Dict[str, Dict[str, Any]]) -> None:
            for info in cs_map.values():
                if info.get("kind") == "Spot" and info.get("spot_name"):
                    sname = info["spot_name"]
                    if sname not in spot_registry and sname != "None":
                        alt = info.get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                        r, g, b = cmyk01_to_rgb01(*alt)
                        spot_registry[sname] = {
                            "name": sname,
                            "alt_cmyk_pct": [round(v * 100.0, 1) for v in alt],
                            "preview_hex": rgb01_to_hex(r, g, b),
                        }

        def _walk_stream(
            raw_stream: str,
            owner_xref: int,
            is_form: bool,
            do_chain: List[Dict[str, Any]],
            init_state: Optional[Dict[str, Any]],
            visited_forms: Set[int],
            depth: int,
        ) -> None:
            if depth > 8:
                return
            cs_map = extract_detailed_colorspace_map(doc, owner_xref)
            ext_map = extract_detailed_extgstate_map(doc, owner_xref)
            xo_map = extract_xobject_details_map(doc, owner_xref)
            _record_spots(cs_map)

            if not cs_map and is_form:
                cs_map = extract_detailed_colorspace_map(doc, page.xref)
            if not ext_map and is_form:
                ext_map = extract_detailed_extgstate_map(doc, page.xref)
            if not xo_map and is_form:
                xo_map = extract_xobject_details_map(doc, page.xref)

            ops = tokenize_content_stream(raw_stream)
            if init_state is None:
                st: Dict[str, Any] = {
                    "ctm": fitz.Matrix(1, 0, 0, 1, 0, 0),
                    "fill": _default_color_state(),
                    "stroke": _default_color_state(),
                    "op_fill": False,
                    "op_stroke": False,
                    "opm": 0,
                    "fill_alpha": 1.0,
                    "stroke_alpha": 1.0,
                    "line_width": 1.0,
                    "in_text": False,
                    "tm": fitz.Matrix(1, 0, 0, 1, 0, 0),
                    "tlm": fitz.Matrix(1, 0, 0, 1, 0, 0),
                    "font_res": "",
                    "font_size": 12.0,
                    "tl": 0.0,
                    "tz": 100.0,
                    "tr": 0,
                }
            else:
                st = _clone_gstate(init_state)

            stack: List[Dict[str, Any]] = []
            path_pts: List[Tuple[float, float]] = []
            path_re_rects: List[Tuple[float, float, float, float]] = []
            cur_pt: Optional[Tuple[float, float]] = None
            path_start_idx: Optional[int] = None
            path_has_clip = False
            pgbleed_depth = 0
            pending_text_el: Optional[Dict[str, Any]] = None

            def _flush_pending_text() -> None:
                nonlocal pending_text_el
                if pending_text_el is not None:
                    elements.append(pending_text_el)
                    pending_text_el = None

            def _apply_cs(is_fill: bool, res_name: str) -> None:
                key = "fill" if is_fill else "stroke"
                if res_name in ("DeviceCMYK", "DeviceRGB", "DeviceGray"):
                    mode = res_name.replace("Device", "")
                    default_vals = [0.0, 0.0, 0.0, 1.0] if mode == "CMYK" else ([0.0, 0.0, 0.0] if mode == "RGB" else [0.0])
                    st[key] = {
                        "mode": mode,
                        "cs_res_name": res_name,
                        "values": default_vals,
                        "spot_name": None,
                        "alt_cmyk": None,
                    }
                    return
                info = cs_map.get(res_name)
                if info:
                    kind = info["kind"]
                    if kind == "Spot":
                        vals = [1.0]
                    elif kind == "CMYK":
                        vals = [0.0, 0.0, 0.0, 1.0]
                    elif kind == "RGB":
                        vals = [0.0, 0.0, 0.0]
                    else:
                        vals = [0.0] * max(1, int(info.get("n_components", 1)))
                    st[key] = {
                        "mode": kind,
                        "cs_res_name": res_name,
                        "values": vals,
                        "spot_name": info.get("spot_name"),
                        "alt_cmyk": list(info["alt_cmyk"]) if info.get("alt_cmyk") else None,
                    }
                else:
                    st[key] = {
                        "mode": "Other",
                        "cs_res_name": res_name,
                        "values": [0.0],
                        "spot_name": None,
                        "alt_cmyk": None,
                    }

            def _apply_sc(is_fill: bool, operands: List[Tuple[str, str]]) -> None:
                key = "fill" if is_fill else "stroke"
                vals = _nums([o for o in operands if o[0] == "num"])
                if vals is None:
                    return
                st[key]["values"] = list(vals)

            for op_idx, (op_name, operands, _, _) in enumerate(ops):
                if pgbleed_depth > 0:
                    if op_name in ("BMC", "BDC"):
                        pgbleed_depth += 1
                    elif op_name == "EMC":
                        pgbleed_depth -= 1
                    continue

                if op_name in ("BMC", "BDC") and operands and operands[0] == ("name", "/PGBleed"):
                    _flush_pending_text()
                    pgbleed_depth = 1
                    continue

                if op_name == "q":
                    _flush_pending_text()
                    stack.append(_clone_gstate(st))
                elif op_name == "Q":
                    _flush_pending_text()
                    if stack:
                        st = stack.pop()
                elif op_name == "cm":
                    vals = _nums(operands)
                    if vals and len(vals) == 6:
                        st["ctm"] = fitz.Matrix(*vals) * st["ctm"]
                elif op_name == "w":
                    vals = _nums(operands)
                    if vals and len(vals) == 1:
                        st["line_width"] = float(vals[0])
                elif op_name == "gs" and operands and operands[0][0] == "name":
                    gs_key = operands[0][1][1:]
                    gs = ext_map.get(gs_key)
                    if gs:
                        if gs.get("OP") is not None:
                            st["op_stroke"] = bool(gs["OP"])
                        if gs.get("op") is not None:
                            st["op_fill"] = bool(gs["op"])
                        if gs.get("OPM") is not None:
                            st["opm"] = int(gs["OPM"])
                        if gs.get("ca") is not None:
                            st["fill_alpha"] = float(gs["ca"])
                        if gs.get("CA") is not None:
                            st["stroke_alpha"] = float(gs["CA"])
                elif op_name == "cs" and operands and operands[0][0] == "name":
                    _apply_cs(True, operands[0][1][1:])
                elif op_name == "CS" and operands and operands[0][0] == "name":
                    _apply_cs(False, operands[0][1][1:])
                elif op_name in ("k", "K"):
                    vals = _nums(operands)
                    if vals and len(vals) == 4:
                        key = "fill" if op_name == "k" else "stroke"
                        st[key] = {
                            "mode": "CMYK",
                            "cs_res_name": "DeviceCMYK",
                            "values": list(vals),
                            "spot_name": None,
                            "alt_cmyk": None,
                        }
                elif op_name in ("rg", "RG"):
                    vals = _nums(operands)
                    if vals and len(vals) == 3:
                        key = "fill" if op_name == "rg" else "stroke"
                        st[key] = {
                            "mode": "RGB",
                            "cs_res_name": "DeviceRGB",
                            "values": list(vals),
                            "spot_name": None,
                            "alt_cmyk": None,
                        }
                elif op_name in ("g", "G"):
                    vals = _nums(operands)
                    if vals and len(vals) == 1:
                        key = "fill" if op_name == "g" else "stroke"
                        st[key] = {
                            "mode": "Gray",
                            "cs_res_name": "DeviceGray",
                            "values": list(vals),
                            "spot_name": None,
                            "alt_cmyk": None,
                        }
                elif op_name in ("sc", "scn", "SC", "SCN"):
                    _apply_sc(op_name in ("sc", "scn"), operands)

                # Path construction
                elif op_name in _PATH_CONSTRUCT_OPS:
                    _flush_pending_text()
                    if path_start_idx is None:
                        path_start_idx = op_idx
                    vals = _nums(operands)
                    if op_name in ("m", "l") and vals and len(vals) == 2:
                        pt = (vals[0], vals[1])
                        path_pts.append(pt)
                        cur_pt = pt
                    elif op_name == "c" and vals and len(vals) == 6:
                        path_pts.extend([(vals[0], vals[1]), (vals[2], vals[3]), (vals[4], vals[5])])
                        cur_pt = (vals[4], vals[5])
                    elif op_name in ("v", "y") and vals and len(vals) == 4:
                        if cur_pt:
                            path_pts.append(cur_pt)
                        path_pts.extend([(vals[0], vals[1]), (vals[2], vals[3])])
                        cur_pt = (vals[2], vals[3])
                    elif op_name == "re" and vals and len(vals) == 4:
                        x, y, rw, rh = vals
                        path_pts.extend([(x, y), (x + rw, y), (x + rw, y + rh), (x, y + rh)])
                        path_re_rects.append((x, y, x + rw, y + rh))
                        cur_pt = (x, y)
                elif op_name in ("W", "W*"):
                    path_has_clip = True
                elif op_name == "n":
                    path_pts = []
                    path_re_rects = []
                    cur_pt = None
                    path_start_idx = None
                    path_has_clip = False

                # Path painting
                elif op_name in (_FILL_PAINT_OPS | _STROKE_PAINT_OPS | _FILL_STROKE_PAINT_OPS):
                    _flush_pending_text()
                    if path_pts and len(elements) < max_objects:
                        total_mat = st["ctm"] * pdf_to_disp
                        tpts = [fitz.Point(px, py) * total_mat for px, py in path_pts]
                        xs = [p.x for p in tpts]
                        ys = [p.y for p in tpts]
                        bbox = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
                        if op_name in (_STROKE_PAINT_OPS | _FILL_STROKE_PAINT_OPS):
                            scale = max(math.hypot(total_mat.a, total_mat.b), math.hypot(total_mat.c, total_mat.d), 1.0)
                            pad = max(0.5, (st["line_width"] * scale) * 0.5)
                            bbox = fitz.Rect(bbox.x0 - pad, bbox.y0 - pad, bbox.x1 + pad, bbox.y1 + pad)
                        if op_name in _FILL_PAINT_OPS:
                            paint_kind = "fill"
                        elif op_name in _STROKE_PAINT_OPS:
                            paint_kind = "stroke"
                        else:
                            paint_kind = "fill_stroke"

                        disp_re_rects: List[List[float]] = []
                        if path_re_rects and len(path_re_rects) <= 4000:
                            for rx0, ry0, rx1, ry1 in path_re_rects:
                                rpts = [fitz.Point(px, py) * total_mat for px, py in ((rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1))]
                                disp_re_rects.append([
                                    round(min(p.x for p in rpts), 3),
                                    round(min(p.y for p in rpts), 3),
                                    round(max(p.x for p in rpts), 3),
                                    round(max(p.y for p in rpts), 3),
                                ])

                        el_idx = len(elements) + 1
                        op_s = path_start_idx if path_start_idx is not None else op_idx
                        elements.append(
                            {
                                "id": f"p{actual_page}_e{el_idx}_{owner_xref}_{op_s}_{op_idx}",
                                "type": "vector",
                                "owner_xref": owner_xref,
                                "is_form": is_form,
                                "do_chain": [dict(d) for d in do_chain],
                                "op_start": op_s,
                                "op_end": op_idx,
                                "op_indices": [op_idx],
                                "paint_op": op_name,
                                "paint_kind": paint_kind,
                                "has_clip": path_has_clip,
                                "stroke_pt": round(st["line_width"], 3) if paint_kind != "fill" else None,
                                "_raw_line_width": float(st["line_width"]),
                                "_raw_ctm": [st["ctm"].a, st["ctm"].b, st["ctm"].c, st["ctm"].d, st["ctm"].e, st["ctm"].f],
                                "_re_rects": disp_re_rects,
                                "fill": format_color_descriptor(st["fill"]) if paint_kind != "stroke" else None,
                                "stroke": format_color_descriptor(st["stroke"]) if paint_kind != "fill" else None,
                                "_raw_fill": copy.deepcopy(st["fill"]),
                                "_raw_stroke": copy.deepcopy(st["stroke"]),
                                "overprint_fill": bool(st["op_fill"]),
                                "overprint_stroke": bool(st["op_stroke"]),
                                "opm": int(st["opm"]),
                                "fill_opacity": round(st["fill_alpha"], 3),
                                "stroke_opacity": round(st["stroke_alpha"], 3),
                                "bbox_pt": rect_to_pt(bbox),
                                "bbox_mm": rect_to_mm(bbox),
                            }
                        )
                    path_pts = []
                    path_re_rects = []
                    cur_pt = None
                    path_start_idx = None
                    path_has_clip = False

                # Text object & operators
                elif op_name == "BT":
                    _flush_pending_text()
                    st["in_text"] = True
                    st["tm"] = fitz.Matrix(1, 0, 0, 1, 0, 0)
                    st["tlm"] = fitz.Matrix(1, 0, 0, 1, 0, 0)
                elif op_name == "ET":
                    _flush_pending_text()
                    st["in_text"] = False
                elif op_name == "Tf" and len(operands) >= 2:
                    if operands[0][0] == "name":
                        st["font_res"] = operands[0][1][1:]
                    vals = _nums([operands[1]])
                    if vals:
                        st["font_size"] = abs(vals[0])
                elif op_name == "TL":
                    vals = _nums(operands)
                    if vals:
                        st["tl"] = vals[0]
                elif op_name == "Tz":
                    vals = _nums(operands)
                    if vals:
                        st["tz"] = vals[0]
                elif op_name == "Tr":
                    vals = _nums(operands)
                    if vals:
                        st["tr"] = int(vals[0])
                elif op_name in ("Td", "TD"):
                    vals = _nums(operands)
                    if vals and len(vals) == 2:
                        tx, ty = vals
                        if op_name == "TD":
                            st["tl"] = -ty
                        st["tlm"] = fitz.Matrix(1, 0, 0, 1, tx, ty) * st["tlm"]
                        st["tm"] = fitz.Matrix(st["tlm"])
                elif op_name == "Tm":
                    vals = _nums(operands)
                    if vals and len(vals) == 6:
                        st["tm"] = fitz.Matrix(*vals)
                        st["tlm"] = fitz.Matrix(*vals)
                elif op_name == "T*":
                    st["tlm"] = fitz.Matrix(1, 0, 0, 1, 0, -st["tl"]) * st["tlm"]
                    st["tm"] = fitz.Matrix(st["tlm"])
                elif op_name in _TEXT_SHOW_OPS and len(elements) < max_objects:
                    if op_name in ("'", '"'):
                        st["tlm"] = fitz.Matrix(1, 0, 0, 1, 0, -st["tl"]) * st["tlm"]
                        st["tm"] = fitz.Matrix(st["tlm"])
                    total_mat = st["tm"] * st["ctm"] * pdf_to_disp
                    origin_disp = fitz.Point(0, 0) * total_mat
                    tm_scale = max(math.hypot(st["tm"].a, st["tm"].b), math.hypot(st["tm"].c, st["tm"].d), 1.0)
                    ctm_scale = max(math.hypot(st["ctm"].a, st["ctm"].b), math.hypot(st["ctm"].c, st["ctm"].d), 1.0)
                    eff_size = max(1.0, st["font_size"] * tm_scale * ctm_scale)
                    raw_txt = _extract_raw_text_from_operands(op_name, operands)
                    matched = _match_mupdf_span(spans, origin_disp, eff_size, raw_txt)
                    if matched is not None:
                        bbox = fitz.Rect(matched["bbox"])
                        disp_txt = matched["text"]
                        font_name = matched["font"] or st["font_res"]
                        size_pt = round(matched["size"], 2)
                    else:
                        est_w = max(eff_size * 0.6, len(raw_txt.strip()) * eff_size * 0.52)
                        bbox = fitz.Rect(
                            origin_disp.x,
                            origin_disp.y - eff_size * 0.85,
                            origin_disp.x + est_w,
                            origin_disp.y + eff_size * 0.25,
                        )
                        disp_txt = raw_txt
                        font_name = st["font_res"]
                        size_pt = round(eff_size, 2)

                    if disp_txt.strip():
                        tr = int(st["tr"])
                        uses_fill = tr in (0, 2, 4, 6)
                        uses_stroke = tr in (1, 2, 5, 6)
                        can_merge = (
                            pending_text_el is not None
                            and pending_text_el["owner_xref"] == owner_xref
                            and pending_text_el["font"] == font_name
                            and abs(pending_text_el["size_pt"] - size_pt) <= 0.5
                            and pending_text_el["text_render_mode"] == tr
                            and pending_text_el["overprint_fill"] == bool(st["op_fill"])
                            and pending_text_el["overprint_stroke"] == bool(st["op_stroke"])
                            and _colors_equal(pending_text_el["_raw_fill"], st["fill"])
                            and _colors_equal(pending_text_el["_raw_stroke"], st["stroke"])
                            and abs(pending_text_el["_origin_y"] - origin_disp.y) <= 2.0
                            and (bbox.x0 - pending_text_el["bbox_pt"][2]) <= eff_size * 1.2
                            and (bbox.x0 - pending_text_el["bbox_pt"][0]) >= -eff_size * 0.5
                        )
                        if can_merge and pending_text_el is not None:
                            merged_rect = fitz.Rect(pending_text_el["bbox_pt"]) | bbox
                            gap = bbox.x0 - pending_text_el["bbox_pt"][2]
                            sep = " " if gap > eff_size * 0.18 and not pending_text_el["text"].endswith(" ") else ""
                            pending_text_el["text"] = (pending_text_el["text"] + sep + disp_txt.strip())[:120]
                            pending_text_el["op_indices"].append(op_idx)
                            pending_text_el["op_end"] = op_idx
                            pending_text_el["bbox_pt"] = rect_to_pt(merged_rect)
                            pending_text_el["bbox_mm"] = rect_to_mm(merged_rect)
                            # Keep deterministic id tied to first..last op
                            parts = pending_text_el["id"].split("_")
                            parts[-1] = str(op_idx)
                            pending_text_el["id"] = "_".join(parts)
                        else:
                            _flush_pending_text()
                            el_idx = len(elements) + 1
                            pending_text_el = {
                                "id": f"p{actual_page}_e{el_idx}_{owner_xref}_{op_idx}_{op_idx}",
                                "type": "text",
                                "owner_xref": owner_xref,
                                "is_form": is_form,
                                "do_chain": [dict(d) for d in do_chain],
                                "op_start": op_idx,
                                "op_end": op_idx,
                                "op_indices": [op_idx],
                                "text": disp_txt.strip()[:120],
                                "font": font_name,
                                "size_pt": size_pt,
                                "text_render_mode": tr,
                                "fill": format_color_descriptor(st["fill"]) if uses_fill else None,
                                "stroke": format_color_descriptor(st["stroke"]) if uses_stroke else None,
                                "_raw_fill": copy.deepcopy(st["fill"]),
                                "_raw_stroke": copy.deepcopy(st["stroke"]),
                                "_raw_line_width": float(st["line_width"]),
                                "overprint_fill": bool(st["op_fill"]),
                                "overprint_stroke": bool(st["op_stroke"]),
                                "opm": int(st["opm"]),
                                "fill_opacity": round(st["fill_alpha"], 3),
                                "stroke_opacity": round(st["stroke_alpha"], 3),
                                "bbox_pt": rect_to_pt(bbox),
                                "bbox_mm": rect_to_mm(bbox),
                                "_raw_ctm": [st["ctm"].a, st["ctm"].b, st["ctm"].c, st["ctm"].d, st["ctm"].e, st["ctm"].f],
                                "_raw_tm": [st["tm"].a, st["tm"].b, st["tm"].c, st["tm"].d, st["tm"].e, st["tm"].f],
                                "_raw_tlm": [st["tlm"].a, st["tlm"].b, st["tlm"].c, st["tlm"].d, st["tlm"].e, st["tlm"].f],
                                "_raw_font_res": st["font_res"],
                                "_raw_font_size": float(st["font_size"]),
                                "_origin_disp": [round(origin_disp.x, 3), round(origin_disp.y, 3)],
                                "_origin_y": origin_disp.y,
                            }

                # XObjects (`Do`) and Inline Images (`BI`)
                elif op_name == "Do" and operands and operands[0][0] == "name":
                    _flush_pending_text()
                    xo_name = operands[0][1][1:]
                    xo = xo_map.get(xo_name)
                    if not xo:
                        continue
                    kind = xo["kind"]
                    if kind == "Form":
                        form_xref = xo["xref"]
                        if form_xref in visited_forms:
                            continue
                        try:
                            form_raw = doc.xref_stream(form_xref).decode("latin1", errors="ignore")
                        except Exception:
                            continue
                        child_state = _clone_gstate(st)
                        child_state["ctm"] = xo["matrix"] * st["ctm"]
                        child_chain = do_chain + [
                            {"parent_xref": owner_xref, "op_idx": op_idx, "xo_name": xo_name, "form_xref": form_xref}
                        ]
                        _walk_stream(
                            form_raw,
                            form_xref,
                            True,
                            child_chain,
                            child_state,
                            visited_forms | {form_xref},
                            depth + 1,
                        )
                    elif kind in ("Image", "ImageMask") and len(elements) < max_objects:
                        total_mat = st["ctm"] * pdf_to_disp
                        corners = [fitz.Point(u, v) * total_mat for u, v in ((0, 0), (1, 0), (1, 1), (0, 1))]
                        bbox = fitz.Rect(
                            min(p.x for p in corners),
                            min(p.y for p in corners),
                            max(p.x for p in corners),
                            max(p.y for p in corners),
                        )
                        pw, ph = xo.get("width", 0), xo.get("height", 0)
                        w_in = bbox.width / 72.0 if bbox.width > 0 else 0.0
                        h_in = bbox.height / 72.0 if bbox.height > 0 else 0.0
                        dpi_x = round(pw / w_in, 1) if w_in > 0 else 0.0
                        dpi_y = round(ph / h_in, 1) if h_in > 0 else 0.0
                        eff_dpi = round(min(dpi_x, dpi_y), 1) if (dpi_x > 0 and dpi_y > 0) else 0.0
                        is_mask = kind == "ImageMask"
                        cs_info = xo.get("cs_info", {})
                        if is_mask:
                            fill_desc = format_color_descriptor(st["fill"])
                            raw_fill_info = copy.deepcopy(st["fill"])
                            cs_label = f"ImageMask ({fill_desc['mode'] if fill_desc else 'Gray'})"
                        else:
                            cs_kind = cs_info.get("kind", "Other")
                            if cs_kind == "Spot":
                                raw_fill_info = {
                                    "mode": "Spot",
                                    "cs_res_name": "",
                                    "values": [1.0],
                                    "spot_name": cs_info.get("spot_name"),
                                    "alt_cmyk": cs_info.get("alt_cmyk"),
                                }
                                cs_label = f"Separation ({cs_info.get('spot_name')})"
                            elif cs_kind == "CMYK":
                                raw_fill_info = {"mode": "CMYK", "cs_res_name": "DeviceCMYK", "values": [0.0, 0.0, 0.0, 0.0]}
                                cs_label = "DeviceCMYK"
                            elif cs_kind == "RGB":
                                raw_fill_info = {"mode": "RGB", "cs_res_name": "DeviceRGB", "values": [0.5, 0.5, 0.5]}
                                cs_label = "DeviceRGB"
                            else:
                                raw_fill_info = {"mode": "Gray", "cs_res_name": "DeviceGray", "values": [0.5]}
                                cs_label = "DeviceGray" if cs_kind == "Gray" else cs_kind
                            fill_desc = format_color_descriptor(raw_fill_info)

                        el_idx = len(elements) + 1
                        elements.append(
                            {
                                "id": f"p{actual_page}_e{el_idx}_{owner_xref}_{op_idx}_{op_idx}",
                                "type": "image",
                                "owner_xref": owner_xref,
                                "is_form": is_form,
                                "do_chain": [dict(d) for d in do_chain],
                                "op_start": op_idx,
                                "op_end": op_idx,
                                "op_indices": [op_idx],
                                "xref": xo["xref"],
                                "xo_name": xo_name,
                                "is_mask": is_mask,
                                "is_inline": False,
                                "pixels": f"{pw}×{ph}",
                                "bpc": xo.get("bpc", 8),
                                "colorspace": cs_label,
                                "dpi_x": dpi_x,
                                "dpi_y": dpi_y,
                                "effective_dpi": eff_dpi,
                                "fill": fill_desc,
                                "stroke": None,
                                "_raw_fill": raw_fill_info,
                                "_raw_stroke": _default_color_state(),
                                "_raw_ctm": [st["ctm"].a, st["ctm"].b, st["ctm"].c, st["ctm"].d, st["ctm"].e, st["ctm"].f],
                                "overprint_fill": bool(st["op_fill"]),
                                "overprint_stroke": bool(st["op_stroke"]),
                                "opm": int(st["opm"]),
                                "fill_opacity": round(st["fill_alpha"], 3),
                                "bbox_pt": rect_to_pt(bbox),
                                "bbox_mm": rect_to_mm(bbox),
                            }
                        )
                elif op_name == "BI" and len(elements) < max_objects:
                    _flush_pending_text()
                    total_mat = st["ctm"] * pdf_to_disp
                    corners = [fitz.Point(u, v) * total_mat for u, v in ((0, 0), (1, 0), (1, 1), (0, 1))]
                    bbox = fitz.Rect(
                        min(p.x for p in corners),
                        min(p.y for p in corners),
                        max(p.x for p in corners),
                        max(p.y for p in corners),
                    )
                    el_idx = len(elements) + 1
                    elements.append(
                        {
                            "id": f"p{actual_page}_e{el_idx}_{owner_xref}_{op_idx}_{op_idx}",
                            "type": "image",
                            "owner_xref": owner_xref,
                            "is_form": is_form,
                            "do_chain": [dict(d) for d in do_chain],
                            "op_start": op_idx,
                            "op_end": op_idx,
                            "op_indices": [op_idx],
                            "xref": 0,
                            "xo_name": "",
                            "is_mask": False,
                            "is_inline": True,
                            "pixels": "Inline",
                            "bpc": 8,
                            "colorspace": "Inline",
                            "dpi_x": 0.0,
                            "dpi_y": 0.0,
                            "effective_dpi": 0.0,
                            "fill": None,
                            "stroke": None,
                            "_raw_fill": _default_color_state(),
                            "_raw_stroke": _default_color_state(),
                            "_raw_ctm": [st["ctm"].a, st["ctm"].b, st["ctm"].c, st["ctm"].d, st["ctm"].e, st["ctm"].f],
                            "overprint_fill": bool(st["op_fill"]),
                            "overprint_stroke": bool(st["op_stroke"]),
                            "opm": int(st["opm"]),
                            "fill_opacity": round(st["fill_alpha"], 3),
                            "bbox_pt": rect_to_pt(bbox),
                            "bbox_mm": rect_to_mm(bbox),
                        }
                    )

            _flush_pending_text()

        c_xrefs = page.get_contents()
        if c_xrefs:
            raw_parts = [doc.xref_stream(cx).decode("latin1", errors="ignore") for cx in c_xrefs]
            combined = "\n".join(raw_parts)
            _walk_stream(combined, page.xref, False, [], None, set(), 0)

        # Strip internal fields before returning API payload
        public_elements: List[Dict[str, Any]] = []
        for el in elements[:max_objects]:
            clean = {k: v for k, v in el.items() if not k.startswith("_")}
            public_elements.append(clean)

        return {
            "page": actual_page,
            "display_rect_pt": rect_to_pt(page.rect),
            "elements": public_elements,
            "spot_colors": list(spot_registry.values()),
            "_internal_elements": elements[:max_objects],
        }
    finally:
        if owns_doc:
            doc.close()


def _get_owner_stream_text(doc: fitz.Document, page: fitz.Page, owner_xref: int) -> str:
    if owner_xref == page.xref:
        c_xrefs = page.get_contents()
        return "\n".join(doc.xref_stream(cx).decode("latin1", errors="ignore") for cx in c_xrefs)
    return doc.xref_stream(owner_xref).decode("latin1", errors="ignore")


def _write_owner_stream(doc: fitz.Document, page: fitz.Page, owner_xref: int, new_stream: str) -> None:
    encoded = new_stream.encode("latin1")
    if owner_xref == page.xref:
        c_xrefs = page.get_contents()
        if len(c_xrefs) == 1:
            doc.update_stream(c_xrefs[0], encoded)
        else:
            new_cx = doc.get_new_xref()
            doc.update_object(new_cx, "<<>>")
            doc.update_stream(new_cx, encoded)
            doc.xref_set_key(page.xref, "Contents", f"{new_cx} 0 R")
    else:
        doc.update_stream(owner_xref, encoded)


def _count_xobject_references(doc: fitz.Document, target_xref: int) -> int:
    """Count total `/Resources/XObject` and `Do` references to `target_xref` across the document."""
    count = 0
    ref_pattern = re.compile(rf"\b{target_xref}\s+0\s+R\b")
    owners: List[int] = [doc[i].xref for i in range(doc.page_count)]
    for x in range(1, doc.xref_length()):
        try:
            obj = doc.xref_object(x, compressed=True)
            if ("/Subtype /Form" in obj or "/Subtype/Form" in obj) and doc.xref_is_stream(x):
                owners.append(x)
        except Exception:
            continue

    for owner in owners:
        xo_str = _resolve_subdict_str(doc, owner, "XObject")
        if not xo_str:
            continue
        matching_names = [name for name, val in _parse_dict_name_entries(xo_str) if ref_pattern.match(val.strip())]
        if not matching_names:
            continue
        try:
            if owner in [doc[i].xref for i in range(doc.page_count)]:
                p_obj = next(doc[i] for i in range(doc.page_count) if doc[i].xref == owner)
                stream = "\n".join(doc.xref_stream(cx).decode("latin1", errors="ignore") for cx in p_obj.get_contents())
            else:
                stream = doc.xref_stream(owner).decode("latin1", errors="ignore")
            ops = tokenize_content_stream(stream)
            do_hits = sum(
                1
                for op_name, operands, _, _ in ops
                if op_name == "Do" and operands and operands[0][0] == "name" and operands[0][1][1:] in matching_names
            )
            count += max(do_hits, len(matching_names))
        except Exception:
            count += len(matching_names)
    return count


def _clone_stream_xobject(doc: fitz.Document, src_xref: int) -> int:
    """Clone an XObject (Form or Image, preserving /SMask & /ColorSpace refs) to a new xref."""
    new_xref = doc.get_new_xref()
    src_obj = doc.xref_object(src_xref, compressed=True)
    # Strip stream-specific length/filter keys that update_stream will manage
    cleaned = re.sub(r"/Length\s+\d+(?:\s+\d+\s+R)?", "", src_obj)
    cleaned = re.sub(r"/Filter\s+(?:/\S+|\[[^\]]*\])", "", cleaned)
    cleaned = re.sub(r"/DecodeParms\s+(?:<<[\s\S]*?>>|\[[^\]]*\]|null)", "", cleaned)
    doc.update_object(new_xref, cleaned)
    raw_bytes = doc.xref_stream(src_xref)
    doc.update_stream(new_xref, raw_bytes, compress=True)
    return new_xref


def _ensure_unshared_owner(
    doc: fitz.Document,
    page: fitz.Page,
    el: Dict[str, Any],
    cloned_map: Dict[Tuple[int, int, int], int],
) -> int:
    """
    If `el` lives inside a Form XObject (or nested Form chain) referenced multiple times,
    clone shared Form XObject(s) outer-to-inner and rewrite only that `Do` path so edits
    stay isolated to this element instance.
    """
    owner_xref = el["owner_xref"]
    chain = el.get("do_chain") or []
    if owner_xref == page.xref or not chain:
        return owner_xref

    curr_parent = page.xref
    for link in chain:
        form_xref = link["form_xref"]
        op_idx = link["op_idx"]
        key = (curr_parent, op_idx, form_xref)
        if key in cloned_map:
            curr_parent = cloned_map[key]
            continue
        if _count_xobject_references(doc, form_xref) > 1:
            new_form_xref = _clone_stream_xobject(doc, form_xref)
            new_xo_name = f"PGFm_{new_form_xref}"
            register_resource(doc, curr_parent, "XObject", new_xo_name, f"{new_form_xref} 0 R")
            parent_stream = _get_owner_stream_text(doc, page, curr_parent)
            p_ops = tokenize_content_stream(parent_stream)
            if 0 <= op_idx < len(p_ops) and p_ops[op_idx][0] == "Do":
                _, _, s_pos, e_pos = p_ops[op_idx]
                updated_parent = parent_stream[:s_pos] + f"/{new_xo_name} Do" + parent_stream[e_pos:]
                _write_owner_stream(doc, page, curr_parent, updated_parent)
            cloned_map[key] = new_form_xref
            curr_parent = new_form_xref
        else:
            curr_parent = form_xref
    return curr_parent


def _apply_stream_edits(raw_stream: str, edits: List[Tuple[int, int, str]]) -> str:
    if not edits:
        return raw_stream
    edits_sorted = sorted(edits, key=lambda e: (e[0], e[1]))
    # Merge identical-offset insertions and reject overlaps safely
    merged: List[Tuple[int, int, str]] = []
    for s_pos, e_pos, repl in edits_sorted:
        if merged and s_pos < merged[-1][1]:
            if s_pos == e_pos == merged[-1][0] == merged[-1][1]:
                prev_s, prev_e, prev_r = merged[-1]
                merged[-1] = (prev_s, prev_e, f"{prev_r}\n{repl}".strip("\n"))
                continue
            continue
        merged.append((s_pos, e_pos, repl))

    chunks: List[str] = []
    cursor = 0
    for s_pos, e_pos, repl in merged:
        chunks.append(raw_stream[cursor:s_pos])
        chunks.append(repl)
        cursor = e_pos
    chunks.append(raw_stream[cursor:])
    return "".join(chunks)


def delete_page_elements(
    input_path: str | Path,
    page_num: int,
    element_ids: List[str],
    output_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Delete selected elements (`vector`, `text`, `image`) cleanly from `page_num`
    without breaking `q/Q`, `BT/ET`, clipping paths (`W/W*`), or adjacent state.
    """
    src = Path(input_path)
    out = Path(output_path) if output_path else src.with_name(f"{src.stem}_edited.pdf")
    if not element_ids:
        raise ValueError("Aucun élément sélectionné à supprimer.")

    doc = fitz.open(str(src))
    try:
        idx = max(0, min(doc.page_count - 1, page_num - 1))
        page = doc[idx]
        extracted = _extract_editable_page_objects_internal(doc, page_num=idx + 1, max_objects=2000)
        wanted = set(element_ids)
        targets = [el for el in extracted["_internal_elements"] if el["id"] in wanted]
        if not targets:
            raise ValueError("Élément(s) sélectionné(s) introuvable(s) sur cette page.")

        cloned_map: Dict[Tuple[int, int, int], int] = {}
        by_owner: Dict[int, List[Dict[str, Any]]] = {}
        for el in targets:
            eff_owner = _ensure_unshared_owner(doc, page, el, cloned_map)
            by_owner.setdefault(eff_owner, []).append(el)

        for owner_xref, owner_els in by_owner.items():
            raw = _get_owner_stream_text(doc, page, owner_xref)
            ops = tokenize_content_stream(raw)
            edits: List[Tuple[int, int, str]] = []
            seen_ops: Set[int] = set()

            for el in owner_els:
                if el["type"] == "vector":
                    op_s = el["op_start"]
                    op_e = el["op_end"]
                    if el.get("has_clip"):
                        if op_e not in seen_ops and 0 <= op_e < len(ops):
                            seen_ops.add(op_e)
                            _, _, sp, ep = ops[op_e]
                            edits.append((sp, ep, "n"))
                    else:
                        for k in range(op_s, op_e):
                            if k not in seen_ops and 0 <= k < len(ops) and ops[k][0] in _PATH_CONSTRUCT_OPS:
                                seen_ops.add(k)
                                _, _, sp, ep = ops[k]
                                edits.append((sp, ep, ""))
                        if op_e not in seen_ops and 0 <= op_e < len(ops):
                            seen_ops.add(op_e)
                            _, _, sp, ep = ops[op_e]
                            edits.append((sp, ep, ""))
                elif el["type"] == "text":
                    for k in el.get("op_indices", [el["op_start"]]):
                        if k in seen_ops or not (0 <= k < len(ops)):
                            continue
                        seen_ops.add(k)
                        op_name, operands, sp, ep = ops[k]
                        if op_name in ("Tj", "TJ"):
                            edits.append((sp, ep, ""))
                        elif op_name == "'":
                            edits.append((sp, ep, "T*"))
                        elif op_name == '"':
                            if len(operands) >= 2:
                                edits.append((sp, ep, f"{operands[0][1]} Tw {operands[1][1]} Tc T*"))
                            else:
                                edits.append((sp, ep, "T*"))
                elif el["type"] == "image":
                    k = el["op_start"]
                    if k not in seen_ops and 0 <= k < len(ops):
                        seen_ops.add(k)
                        _, _, sp, ep = ops[k]
                        edits.append((sp, ep, ""))

            new_stream = _apply_stream_edits(raw, edits)
            _write_owner_stream(doc, page, owner_xref, new_stream)

        saved_path = safe_save_pdf(doc, src, out, garbage=3)
        return {
            "output_path": str(saved_path),
            "deleted_count": len(targets),
            "deleted_ids": [el["id"] for el in targets],
        }
    except Exception:
        doc.close()
        raise


def _parse_color_spec(color_spec: Dict[str, Any]) -> Dict[str, Any]:
    target = str(color_spec.get("target") or "auto").lower()
    if target not in ("auto", "fill", "stroke", "both"):
        target = "auto"
    change_color = bool(color_spec.get("change_color", True))
    mode = str(color_spec.get("mode") or "CMYK")
    if mode not in ("CMYK", "RGB", "Spot", "Gray"):
        mode = "CMYK"

    raw_cmyk = color_spec.get("cmyk") or [0.0, 0.0, 0.0, 100.0]
    cmyk01 = [max(0.0, min(1.0, float(v) / 100.0)) for v in raw_cmyk[:4]]
    while len(cmyk01) < 4:
        cmyk01.append(0.0)

    raw_rgb = color_spec.get("rgb") or [0, 0, 0]
    rgb01 = [max(0.0, min(1.0, float(v) / 255.0)) for v in raw_rgb[:3]]
    while len(rgb01) < 3:
        rgb01.append(0.0)

    spot_name = str(color_spec.get("spot_name") or "CutContour").strip() or "CutContour"
    tint01 = max(0.0, min(1.0, float(color_spec.get("tint", 100.0)) / 100.0))
    raw_alt = color_spec.get("alt_cmyk") or [0.0, 100.0, 0.0, 0.0]
    alt01 = [max(0.0, min(1.0, float(v) / 100.0)) for v in raw_alt[:4]]
    while len(alt01) < 4:
        alt01.append(0.0)

    gray_ink_pct = max(0.0, min(100.0, float(color_spec.get("gray", 100.0))))
    gray01 = max(0.0, min(1.0, 1.0 - (gray_ink_pct / 100.0)))

    op_mode = str(color_spec.get("overprint_mode") or "unchanged").lower()
    if op_mode not in ("unchanged", "overprint", "knockout"):
        op_mode = "unchanged"

    raw_sw = color_spec.get("stroke_width_pt")
    stroke_width_pt: Optional[float] = None
    if raw_sw is not None and raw_sw != "":
        try:
            sw_val = float(raw_sw)
            if sw_val > 0:
                stroke_width_pt = round(sw_val, 4)
        except (TypeError, ValueError):
            stroke_width_pt = None

    return {
        "target": target,
        "change_color": change_color,
        "mode": mode,
        "cmyk01": cmyk01,
        "rgb01": rgb01,
        "spot_name": spot_name,
        "tint01": tint01,
        "alt01": alt01,
        "gray01": gray01,
        "op_mode": op_mode,
        "stroke_width_pt": stroke_width_pt,
    }


def _build_color_cmd(
    doc: fitz.Document,
    owner_xref: int,
    is_fill: bool,
    spec: Dict[str, Any],
    cs_map: Dict[str, Dict[str, Any]],
    spot_cache: Dict[Tuple[int, str, Tuple[float, ...]], str],
) -> str:
    mode = spec["mode"]
    if mode == "CMYK":
        op = "k" if is_fill else "K"
        return " ".join(_fmt_num(v) for v in spec["cmyk01"]) + f" {op}"
    if mode == "RGB":
        op = "rg" if is_fill else "RG"
        return " ".join(_fmt_num(v) for v in spec["rgb01"]) + f" {op}"
    if mode == "Gray":
        op = "g" if is_fill else "G"
        return f"{_fmt_num(spec['gray01'])} {op}"
    # Spot
    cs_res, _ = _get_or_create_spot_cs(doc, owner_xref, spec["spot_name"], spec["alt01"], cs_map, spot_cache)
    cs_op = "cs" if is_fill else "CS"
    sc_op = "scn" if is_fill else "SCN"
    return f"/{cs_res} {cs_op} {_fmt_num(spec['tint01'])} {sc_op}"


def _build_restore_color_cmd(prev_state: Dict[str, Any], is_fill: bool) -> str:
    mode = prev_state.get("mode", "Gray")
    vals = prev_state.get("values") or [0.0]
    cs_res = prev_state.get("cs_res_name") or ""
    if mode == "CMYK" and len(vals) >= 4:
        op = "k" if is_fill else "K"
        return " ".join(_fmt_num(v) for v in vals[:4]) + f" {op}"
    if mode == "RGB" and len(vals) >= 3:
        op = "rg" if is_fill else "RG"
        return " ".join(_fmt_num(v) for v in vals[:3]) + f" {op}"
    if mode == "Gray" and len(vals) >= 1:
        op = "g" if is_fill else "G"
        return f"{_fmt_num(vals[0])} {op}"
    if cs_res:
        cs_op = "cs" if is_fill else "CS"
        sc_op = "scn" if is_fill else "SCN"
        v_str = " ".join(_fmt_num(v) for v in vals)
        return f"/{cs_res} {cs_op} {v_str} {sc_op}".strip()
    op = "g" if is_fill else "G"
    return f"0 {op}"


def _needs_color_restore_after(
    ops: List[Tuple[str, List[Tuple[str, str]], int, int]],
    after_idx: int,
    is_fill: bool,
) -> bool:
    """Check whether any subsequent paint op in the current `q`/`Q` scope reads this color channel before it is reset."""
    depth = 0
    for k in range(after_idx, len(ops)):
        op_name = ops[k][0]
        if op_name == "q":
            depth += 1
        elif op_name == "Q":
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0:
            if is_fill:
                if op_name in ("rg", "k", "g", "sc", "scn"):
                    return False
                if op_name in (_FILL_PAINT_OPS | _FILL_STROKE_PAINT_OPS | _TEXT_SHOW_OPS | {"Do"}):
                    return True
            else:
                if op_name in ("RG", "K", "G", "SC", "SCN"):
                    return False
                if op_name in (_STROKE_PAINT_OPS | _FILL_STROKE_PAINT_OPS | _TEXT_SHOW_OPS | {"Do"}):
                    return True
    return False


def _needs_overprint_restore_after(
    ops: List[Tuple[str, List[Tuple[str, str]], int, int]],
    after_idx: int,
) -> bool:
    """Check whether any subsequent paint op in the current `q`/`Q` scope inherits overprint before another `gs`."""
    depth = 0
    for k in range(after_idx, len(ops)):
        op_name = ops[k][0]
        if op_name == "q":
            depth += 1
        elif op_name == "Q":
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0:
            if op_name == "gs":
                return False
            if op_name in _PAINT_OPS:
                return True
    return False


def _needs_line_width_restore_after(
    ops: List[Tuple[str, List[Tuple[str, str]], int, int]],
    after_idx: int,
) -> bool:
    """Check whether any subsequent stroked paint op in the current `q`/`Q` scope reads `w` before another `w`."""
    depth = 0
    for k in range(after_idx, len(ops)):
        op_name = ops[k][0]
        if op_name == "q":
            depth += 1
        elif op_name == "Q":
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0:
            if op_name == "w":
                return False
            if op_name in (_STROKE_PAINT_OPS | _FILL_STROKE_PAINT_OPS | _TEXT_SHOW_OPS):
                return True
    return False


def _is_pg_overprint_gs_op(operands: List[Tuple[str, str]]) -> bool:
    if not operands or operands[0][0] != "name":
        return False
    name = operands[0][1][1:]
    return name.startswith("PG_OP")


def _create_cloned_image_shell(doc: fitz.Document, src_img_xref: int) -> int:
    """Create a fresh Image XObject xref preserving any `/SMask` or `/Mask` transparency keys."""
    dst_xref = doc.get_new_xref()
    doc.update_object(dst_xref, "<< /Type /XObject /Subtype /Image >>")
    for mask_key in ("SMask", "Mask"):
        try:
            mt, mv = doc.xref_get_key(src_img_xref, mask_key)
            if mt != "null" and mv:
                doc.xref_set_key(dst_xref, mask_key, mv)
        except Exception:
            pass
    return dst_xref


def _convert_raster_image_xref(
    doc: fitz.Document,
    owner_xref: int,
    src_img_xref: int,
    dst_img_xref: int,
    spec: Dict[str, Any],
    cs_map: Dict[str, Dict[str, Any]],
    spot_cache: Dict[Tuple[int, str, Tuple[float, ...]], str],
) -> None:
    """Read pixels from `src_img_xref` and write CMYK, RGB, Gray, or Spot Separation into `dst_img_xref`."""
    pm = fitz.Pixmap(doc, src_img_xref)
    try:
        mode = spec["mode"]
        if mode == "CMYK":
            if pm.colorspace is None or pm.colorspace.n != 4:
                pm_rgb = fitz.Pixmap(fitz.csRGB, pm) if (pm.colorspace is None or pm.colorspace.n != 3) else pm
                pil_rgb = Image.frombytes("RGB", [pm_rgb.width, pm_rgb.height], pm_rgb.samples)
                if pm_rgb is not pm:
                    pm_rgb = None
                cmyk_pil, _ = convert_pil_rgb_to_cmyk(pil_rgb, "FOGRA51")
            else:
                cmyk_pil = Image.frombytes("CMYK", [pm.width, pm.height], pm.samples)
            buf = io.BytesIO()
            cmyk_pil.save(buf, format="JPEG", quality=95)
            doc.update_stream(dst_img_xref, buf.getvalue(), compress=False)
            doc.xref_set_key(dst_img_xref, "ColorSpace", "/DeviceCMYK")
            doc.xref_set_key(dst_img_xref, "Filter", "/DCTDecode")
            doc.xref_set_key(dst_img_xref, "Decode", "[1 0 1 0 1 0 1 0]")
            doc.xref_set_key(dst_img_xref, "DecodeParms", "null")
            doc.xref_set_key(dst_img_xref, "BitsPerComponent", "8")
            doc.xref_set_key(dst_img_xref, "Width", str(cmyk_pil.width))
            doc.xref_set_key(dst_img_xref, "Height", str(cmyk_pil.height))
        elif mode == "RGB":
            pm_rgb = fitz.Pixmap(fitz.csRGB, pm) if (pm.colorspace is None or pm.colorspace.n != 3) else pm
            pil_rgb = Image.frombytes("RGB", [pm_rgb.width, pm_rgb.height], pm_rgb.samples)
            buf = io.BytesIO()
            pil_rgb.save(buf, format="JPEG", quality=95)
            doc.update_stream(dst_img_xref, buf.getvalue(), compress=False)
            doc.xref_set_key(dst_img_xref, "ColorSpace", "/DeviceRGB")
            doc.xref_set_key(dst_img_xref, "Filter", "/DCTDecode")
            doc.xref_set_key(dst_img_xref, "Decode", "null")
            doc.xref_set_key(dst_img_xref, "DecodeParms", "null")
            doc.xref_set_key(dst_img_xref, "BitsPerComponent", "8")
            doc.xref_set_key(dst_img_xref, "Width", str(pil_rgb.width))
            doc.xref_set_key(dst_img_xref, "Height", str(pil_rgb.height))
        elif mode == "Gray":
            pm_gray = fitz.Pixmap(fitz.csGRAY, pm) if (pm.colorspace is None or pm.colorspace.n != 1) else pm
            pil_gray = Image.frombytes("L", [pm_gray.width, pm_gray.height], pm_gray.samples)
            buf = io.BytesIO()
            pil_gray.save(buf, format="JPEG", quality=95)
            doc.update_stream(dst_img_xref, buf.getvalue(), compress=False)
            doc.xref_set_key(dst_img_xref, "ColorSpace", "/DeviceGray")
            doc.xref_set_key(dst_img_xref, "Filter", "/DCTDecode")
            doc.xref_set_key(dst_img_xref, "Decode", "null")
            doc.xref_set_key(dst_img_xref, "DecodeParms", "null")
            doc.xref_set_key(dst_img_xref, "BitsPerComponent", "8")
            doc.xref_set_key(dst_img_xref, "Width", str(pil_gray.width))
            doc.xref_set_key(dst_img_xref, "Height", str(pil_gray.height))
        else:  # Spot
            pm_gray = fitz.Pixmap(fitz.csGRAY, pm) if (pm.colorspace is None or pm.colorspace.n != 1) else pm
            lum = np.frombuffer(pm_gray.samples, dtype=np.uint8).reshape(pm_gray.height, pm_gray.width)
            ink = np.clip((255.0 - lum.astype(np.float32)) * spec["tint01"], 0.0, 255.0).astype(np.uint8)
            _, sep_xref = _get_or_create_spot_cs(
                doc, owner_xref, spec["spot_name"], spec["alt01"], cs_map, spot_cache
            )
            doc.xref_set_key(dst_img_xref, "Filter", "null")
            doc.xref_set_key(dst_img_xref, "Decode", "null")
            doc.xref_set_key(dst_img_xref, "DecodeParms", "null")
            doc.update_stream(dst_img_xref, ink.tobytes(), compress=True)
            doc.xref_set_key(dst_img_xref, "ColorSpace", f"{sep_xref} 0 R")
            doc.xref_set_key(dst_img_xref, "BitsPerComponent", "8")
            doc.xref_set_key(dst_img_xref, "Width", str(pm_gray.width))
            doc.xref_set_key(dst_img_xref, "Height", str(pm_gray.height))
    finally:
        pm = None


def _apply_color_edits_to_doc(
    doc: fitz.Document,
    page_num: int,
    element_ids: List[str],
    color_spec: Dict[str, Any],
) -> Dict[str, Any]:
    """Apply colorimetry and/or overprint edits in-memory on `doc` without saving to disk."""
    if not element_ids:
        raise ValueError("Aucun élément sélectionné à modifier.")
    spec = _parse_color_spec(color_spec)
    if not spec["change_color"] and spec["op_mode"] == "unchanged" and spec["stroke_width_pt"] is None:
        raise ValueError("Aucune modification colorimétrique, de filet ou de surimpression demandée.")

    idx = max(0, min(doc.page_count - 1, page_num - 1))
    page = doc[idx]
    extracted = _extract_editable_page_objects_internal(doc, page_num=idx + 1, max_objects=2000)
    wanted = set(element_ids)
    targets = [el for el in extracted["_internal_elements"] if el["id"] in wanted]
    if not targets:
        raise ValueError("Élément(s) sélectionné(s) introuvable(s) sur cette page.")

    cloned_forms: Dict[Tuple[int, int, int], int] = {}
    by_owner: Dict[int, List[Dict[str, Any]]] = {}
    for el in targets:
        eff_owner = _ensure_unshared_owner(doc, page, el, cloned_forms)
        by_owner.setdefault(eff_owner, []).append(el)

    gs_cache: Dict[Tuple[int, bool, bool, int], str] = {}
    gs_xref_cache: Dict[Tuple[bool, bool, int], int] = {}
    spot_cache: Dict[Tuple[int, str, Tuple[float, ...]], str] = {}

    for owner_xref, owner_els in by_owner.items():
        raw = _get_owner_stream_text(doc, page, owner_xref)
        ops = tokenize_content_stream(raw)
        cs_map = extract_detailed_colorspace_map(doc, owner_xref)
        if not cs_map and owner_xref != page.xref:
            cs_map = extract_detailed_colorspace_map(doc, page.xref)
        edits: List[Tuple[int, int, str]] = []
        removed_op_indices: Set[int] = set()

        for el in owner_els:
            el_type = el["type"]
            if el_type == "image" and not el.get("is_mask"):
                op_idx = el["op_start"]
                if not (0 <= op_idx < len(ops)):
                    continue
                img_xref = int(el.get("xref", 0))
                if spec["change_color"] and img_xref > 0 and not el.get("is_inline"):
                    target_img_xref = img_xref
                    if _count_xobject_references(doc, img_xref) > 1:
                        target_img_xref = _create_cloned_image_shell(doc, img_xref)
                        new_im_name = f"PGIm_{target_img_xref}"
                        register_resource(doc, owner_xref, "XObject", new_im_name, f"{target_img_xref} 0 R")
                        _, _, sp, ep = ops[op_idx]
                        edits.append((sp, ep, f"/{new_im_name} Do"))
                    _convert_raster_image_xref(
                        doc, owner_xref, img_xref, target_img_xref, spec, cs_map, spot_cache
                    )

                if spec["op_mode"] != "unchanged":
                    want_op = spec["op_mode"] == "overprint"
                    gs_name = _get_or_create_op_gs(
                        doc, owner_xref, want_op, want_op, 1, gs_cache, gs_xref_cache
                    )
                    _, _, sp, ep = ops[op_idx]
                    edits.append((sp, sp, f"/{gs_name} gs\n"))
                    if _needs_overprint_restore_after(ops, op_idx + 1):
                        rest_gs = _get_or_create_op_gs(
                            doc,
                            owner_xref,
                            el["overprint_stroke"],
                            el["overprint_fill"],
                            el["opm"],
                            gs_cache,
                            gs_xref_cache,
                        )
                        edits.append((ep, ep, f"\n/{rest_gs} gs"))
                continue

            # Vector, Text, or ImageMask: stream-level color & overprint isolation
            if el_type == "vector":
                pk = el["paint_kind"]
                if spec["target"] == "auto":
                    do_fill = pk in ("fill", "fill_stroke")
                    do_stroke = pk == "stroke"
                elif spec["target"] == "fill":
                    do_fill, do_stroke = True, False
                elif spec["target"] == "stroke":
                    do_fill, do_stroke = False, True
                else:
                    do_fill, do_stroke = True, True
                inject_idx = el["op_end"]
                after_idx = el["op_end"] + 1
                restore_pos = ops[el["op_end"]][3]
            elif el_type == "text":
                tr = int(el.get("text_render_mode", 0))
                if spec["target"] == "auto":
                    do_fill = tr in (0, 2, 4, 6)
                    do_stroke = tr in (1, 5)
                elif spec["target"] == "fill":
                    do_fill, do_stroke = True, False
                elif spec["target"] == "stroke":
                    do_fill, do_stroke = False, True
                else:
                    do_fill, do_stroke = True, True
                op_indices = el.get("op_indices", [el["op_start"]])
                inject_idx = op_indices[0]
                after_idx = op_indices[-1] + 1
                restore_pos = ops[op_indices[-1]][3]
            else:  # ImageMask
                do_fill, do_stroke = True, False
                inject_idx = el["op_start"]
                after_idx = el["op_start"] + 1
                restore_pos = ops[el["op_start"]][3]

            if not (0 <= inject_idx < len(ops)):
                continue

            # Backward dead-op cleanup between previous paint/q/Q/ET and inject_idx
            drop_fill = spec["change_color"] and do_fill
            drop_stroke = spec["change_color"] and do_stroke
            drop_dead_paired_stroke = (
                el_type == "text"
                and int(el.get("text_render_mode", 0)) == 0
                and drop_fill
                and not drop_stroke
                and not _needs_color_restore_after(ops, after_idx, False)
            )
            for k in range(inject_idx - 1, -1, -1):
                prev_op, prev_operands, p_sp, p_ep = ops[k]
                if prev_op in _PAINT_OPS or prev_op in ("q", "Q", "ET"):
                    break
                if k in removed_op_indices:
                    continue
                if drop_fill and prev_op in _FILL_COLOR_OPS:
                    removed_op_indices.add(k)
                    edits.append((p_sp, p_ep, ""))
                elif (drop_stroke or drop_dead_paired_stroke) and prev_op in _STROKE_COLOR_OPS:
                    removed_op_indices.add(k)
                    edits.append((p_sp, p_ep, ""))
                elif spec["op_mode"] != "unchanged" and prev_op == "gs" and _is_pg_overprint_gs_op(prev_operands):
                    removed_op_indices.add(k)
                    edits.append((p_sp, p_ep, ""))
                elif spec["stroke_width_pt"] is not None and el_type in ("vector", "text") and prev_op == "w":
                    removed_op_indices.add(k)
                    edits.append((p_sp, p_ep, ""))

            pre_cmds: List[str] = []
            post_cmds: List[str] = []

            if spec["stroke_width_pt"] is not None and el_type in ("vector", "text"):
                pre_cmds.append(f"{_fmt_num(spec['stroke_width_pt'])} w")
                if _needs_line_width_restore_after(ops, after_idx):
                    prev_lw = float(el.get("_raw_line_width") or el.get("stroke_pt") or 1.0)
                    post_cmds.append(f"{_fmt_num(prev_lw)} w")

            if spec["change_color"]:
                if do_fill:
                    pre_cmds.append(_build_color_cmd(doc, owner_xref, True, spec, cs_map, spot_cache))
                    if _needs_color_restore_after(ops, after_idx, True):
                        post_cmds.append(_build_restore_color_cmd(el["_raw_fill"], True))
                if do_stroke:
                    pre_cmds.append(_build_color_cmd(doc, owner_xref, False, spec, cs_map, spot_cache))
                    if _needs_color_restore_after(ops, after_idx, False):
                        post_cmds.append(_build_restore_color_cmd(el["_raw_stroke"], False))

            if spec["op_mode"] != "unchanged":
                want_op = spec["op_mode"] == "overprint"
                new_op_f = want_op if do_fill else el["overprint_fill"]
                new_op_s = want_op if do_stroke else el["overprint_stroke"]
                gs_name = _get_or_create_op_gs(doc, owner_xref, new_op_s, new_op_f, 1, gs_cache, gs_xref_cache)
                pre_cmds.append(f"/{gs_name} gs")
                if _needs_overprint_restore_after(ops, after_idx):
                    rest_gs = _get_or_create_op_gs(
                        doc,
                        owner_xref,
                        el["overprint_stroke"],
                        el["overprint_fill"],
                        el["opm"],
                        gs_cache,
                        gs_xref_cache,
                    )
                    post_cmds.append(f"/{rest_gs} gs")

            inject_pos = ops[inject_idx][2]
            if pre_cmds:
                edits.append((inject_pos, inject_pos, "\n".join(pre_cmds) + "\n"))
            if post_cmds:
                edits.append((restore_pos, restore_pos, "\n" + "\n".join(post_cmds)))

        new_stream = _apply_stream_edits(raw, edits)
        _write_owner_stream(doc, page, owner_xref, new_stream)

    return {
        "updated_count": len(targets),
        "updated_bboxes": [el["bbox_pt"] for el in targets],
    }


def edit_page_elements_color(
    input_path: str | Path,
    page_num: int,
    element_ids: List[str],
    color_spec: Dict[str, Any],
    output_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """
    Modify colorimetry (color space, tint/values) and/or overprint/knockout state
    on isolated selected elements on `page_num` without leaking to neighboring objects.
    """
    src = Path(input_path)
    out = Path(output_path) if output_path else src.with_name(f"{src.stem}_edited.pdf")
    doc = fitz.open(str(src))
    try:
        res = _apply_color_edits_to_doc(doc, page_num, element_ids, color_spec)
        saved_path = safe_save_pdf(doc, src, out, garbage=3)
        return {
            "output_path": str(saved_path),
            "updated_count": res["updated_count"],
            "updated_bboxes": res["updated_bboxes"],
        }
    except Exception:
        doc.close()
        raise


def render_color_edit_preview_png(
    input_path: str | Path,
    page_num: int,
    element_ids: List[str],
    color_spec: Dict[str, Any],
    dpi: int = 130,
    tac_overlay: bool = False,
    tac_limit: float = 300.0,
) -> bytes:
    """
    Apply colorimetry/overprint edits purely in memory (zero disk writes) and render
    the resulting page PNG with overprint simulation.
    """
    from .inspector_editor import render_page_png_from_doc

    doc = fitz.open(str(input_path))
    preview_doc: Optional[fitz.Document] = None
    try:
        spec = _parse_color_spec(color_spec)
        if spec["change_color"] or spec["op_mode"] != "unchanged" or spec["stroke_width_pt"] is not None:
            _apply_color_edits_to_doc(doc, page_num, element_ids, color_spec)
            pdf_bytes = doc.tobytes(garbage=0, deflate=False)
            preview_doc = fitz.open("pdf", pdf_bytes)
            return render_page_png_from_doc(
                preview_doc,
                page_num=page_num,
                dpi=dpi,
                tac_overlay=tac_overlay,
                tac_limit=tac_limit,
            )
        return render_page_png_from_doc(
            doc,
            page_num=page_num,
            dpi=dpi,
            tac_overlay=tac_overlay,
            tac_limit=tac_limit,
        )
    finally:
        if preview_doc is not None:
            preview_doc.close()
        doc.close()


def _primary_color_desc(el: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return el.get("fill") or el.get("stroke")


def _color_descs_match(a: Optional[Dict[str, Any]], b: Optional[Dict[str, Any]]) -> bool:
    if not a or not b:
        return False
    mode = a.get("mode")
    if mode != b.get("mode"):
        return False
    if mode == "CMYK":
        va, vb = a.get("cmyk_pct") or [], b.get("cmyk_pct") or []
        return len(va) == 4 and len(vb) == 4 and all(abs(x - y) <= 2.0 for x, y in zip(va, vb))
    if mode == "RGB":
        va, vb = a.get("rgb_255") or [], b.get("rgb_255") or []
        return len(va) == 3 and len(vb) == 3 and all(abs(x - y) <= 6 for x, y in zip(va, vb))
    if mode == "Spot":
        if a.get("spot_name") != b.get("spot_name"):
            return False
        return abs(float(a.get("tint_pct", 100.0)) - float(b.get("tint_pct", 100.0))) <= 2.0
    if mode == "Gray":
        return abs(float(a.get("gray_pct", 0.0)) - float(b.get("gray_pct", 0.0))) <= 2.0
    return False


def find_similar_element_ids(
    elements: List[Dict[str, Any]],
    seed_id: str,
    criteria: str = "color",
) -> List[str]:
    """
    Find elements matching `seed_id` by `criteria`:
    - `color`: same color mode & values within tolerance
    - `colorspace`: same native color mode (CMYK / RGB / Spot / Gray)
    - `hairline`: thin strokes (< 0.25 pt) or matching stroke width
    - `font`: matching font family/name
    """
    seed = next((el for el in elements if el.get("id") == seed_id), None)
    if seed is None:
        return []
    crit = (criteria or "color").lower()
    if crit == "color":
        seed_col = _primary_color_desc(seed)
        if not seed_col:
            return [seed_id]
        return [
            el["id"]
            for el in elements
            if _color_descs_match(seed_col, el.get("fill")) or _color_descs_match(seed_col, el.get("stroke"))
        ]
    if crit == "colorspace":
        seed_col = _primary_color_desc(seed)
        if not seed_col:
            return [seed_id]
        seed_mode = seed_col.get("mode")
        return [
            el["id"]
            for el in elements
            if (el.get("fill") and el["fill"].get("mode") == seed_mode)
            or (el.get("stroke") and el["stroke"].get("mode") == seed_mode)
        ]
    if crit == "hairline":
        seed_sw = seed.get("stroke_pt")
        if seed_sw is not None and float(seed_sw) < 0.25:
            return [
                el["id"]
                for el in elements
                if el.get("type") == "vector" and el.get("stroke_pt") is not None and float(el["stroke_pt"]) < 0.25
            ]
        if seed_sw is not None:
            sw = float(seed_sw)
            return [
                el["id"]
                for el in elements
                if el.get("type") == "vector"
                and el.get("stroke_pt") is not None
                and abs(float(el["stroke_pt"]) - sw) <= 0.05
            ]
        return [seed_id]
    if crit == "font":
        seed_font = seed.get("font")
        if not seed_font:
            return [seed_id]
        return [el["id"] for el in elements if el.get("type") == "text" and el.get("font") == seed_font]
    return [seed_id]


def _remove_resource_key(doc: fitz.Document, owner_xref: int, subdict: str, res_name: str) -> None:
    """Safely remove `/<res_name>` from `owner_xref`'s `/Resources/<subdict>`."""
    try:
        rt, rv = doc.xref_get_key(owner_xref, "Resources")
        if rt == "xref":
            res_xref = int(rv.split()[0])
            st, sv = doc.xref_get_key(res_xref, subdict)
            if st == "xref":
                doc.xref_set_key(int(sv.split()[0]), res_name, "null")
            elif st == "dict":
                doc.xref_set_key(res_xref, f"{subdict}/{res_name}", "null")
        elif rt == "dict":
            st, sv = doc.xref_get_key(owner_xref, f"Resources/{subdict}")
            if st == "xref":
                doc.xref_set_key(int(sv.split()[0]), res_name, "null")
            elif st == "dict":
                doc.xref_set_key(owner_xref, f"Resources/{subdict}/{res_name}", "null")
    except Exception:
        pass


def convert_document_spots_to_cmyk(
    doc: fitz.Document,
    spot_names: Optional[List[str]] = None,
    include_registration: bool = False,
) -> Dict[str, Any]:
    """
    Convert Separation spot colors across all pages, Form XObjects, and Spot raster images
    to DeviceCMYK while keeping all vectors, text, TrimBox/BleedBox, and `/All` marks 100% vector.
    """
    from .pdf_overprint import _collect_owner_targets

    filter_names = {s.strip() for s in spot_names if s and s.strip()} if spot_names else None

    def _is_target_spot(cs_info: Optional[Dict[str, Any]]) -> bool:
        if not cs_info or cs_info.get("kind") != "Spot":
            return False
        sname = cs_info.get("spot_name") or ""
        if not sname or sname == "None":
            return False
        if sname == "All" and not include_registration and not (filter_names and "All" in filter_names):
            return False
        if filter_names is not None and sname not in filter_names:
            return False
        return True

    page_cs_fallback: Dict[str, Dict[str, Any]] = {}
    for p_idx in range(doc.page_count):
        page_cs_fallback.update(extract_detailed_colorspace_map(doc, doc[p_idx].xref))

    streams_updated = 0
    ops_converted = 0
    images_converted = 0
    spots_converted: Set[str] = set()

    for kind, owner_xref in _collect_owner_targets(doc):
        cs_map = extract_detailed_colorspace_map(doc, owner_xref)
        if not cs_map and kind == "form":
            cs_map = page_cs_fallback
        target_res = {rname: info for rname, info in cs_map.items() if _is_target_spot(info)}
        if not target_res:
            continue

        xo_map = extract_xobject_details_map(doc, owner_xref)
        if kind == "page":
            page_obj = next(doc[i] for i in range(doc.page_count) if doc[i].xref == owner_xref)
            c_xrefs = page_obj.get_contents()
            if not c_xrefs:
                continue
            raw = "\n".join(doc.xref_stream(cx).decode("latin1", errors="ignore") for cx in c_xrefs)
        else:
            raw = doc.xref_stream(owner_xref).decode("latin1", errors="ignore")

        ops = tokenize_content_stream(raw)
        if not ops:
            continue

        st: Dict[str, Any] = {
            "fill_spot": None,
            "fill_emitted": False,
            "stroke_spot": None,
            "stroke_emitted": False,
        }
        stack: List[Dict[str, Any]] = []
        edits: List[Tuple[int, int, str]] = []
        converted_res_here: Set[str] = set()

        for op_name, operands, sp, ep in ops:
            if op_name == "q":
                stack.append(dict(st))
            elif op_name == "Q":
                if stack:
                    st = stack.pop()
            elif op_name == "cs" and operands and operands[0][0] == "name":
                rname = operands[0][1][1:]
                if rname in target_res:
                    st["fill_spot"] = target_res[rname]
                    st["fill_emitted"] = False
                    edits.append((sp, ep, ""))
                    converted_res_here.add(rname)
                    spots_converted.add(target_res[rname]["spot_name"])
                    ops_converted += 1
                else:
                    st["fill_spot"] = None
                    st["fill_emitted"] = False
            elif op_name == "CS" and operands and operands[0][0] == "name":
                rname = operands[0][1][1:]
                if rname in target_res:
                    st["stroke_spot"] = target_res[rname]
                    st["stroke_emitted"] = False
                    edits.append((sp, ep, ""))
                    converted_res_here.add(rname)
                    spots_converted.add(target_res[rname]["spot_name"])
                    ops_converted += 1
                else:
                    st["stroke_spot"] = None
                    st["stroke_emitted"] = False
            elif op_name in ("k", "rg", "g"):
                st["fill_spot"] = None
                st["fill_emitted"] = False
            elif op_name in ("K", "RG", "G"):
                st["stroke_spot"] = None
                st["stroke_emitted"] = False
            elif op_name in ("sc", "scn") and st["fill_spot"] is not None:
                vals = _nums([o for o in operands if o[0] == "num"])
                t = max(0.0, min(1.0, vals[0])) if vals else 1.0
                alt = st["fill_spot"].get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                cmd = " ".join(_fmt_num(c * t) for c in alt[:4]) + " k"
                edits.append((sp, ep, cmd))
                st["fill_emitted"] = True
                ops_converted += 1
            elif op_name in ("SC", "SCN") and st["stroke_spot"] is not None:
                vals = _nums([o for o in operands if o[0] == "num"])
                t = max(0.0, min(1.0, vals[0])) if vals else 1.0
                alt = st["stroke_spot"].get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                cmd = " ".join(_fmt_num(c * t) for c in alt[:4]) + " K"
                edits.append((sp, ep, cmd))
                st["stroke_emitted"] = True
                ops_converted += 1
            elif op_name in _FILL_PAINT_OPS:
                if st["fill_spot"] is not None and not st["fill_emitted"]:
                    alt = st["fill_spot"].get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                    edits.append((sp, sp, " ".join(_fmt_num(c) for c in alt[:4]) + " k\n"))
                    st["fill_emitted"] = True
            elif op_name in _STROKE_PAINT_OPS:
                if st["stroke_spot"] is not None and not st["stroke_emitted"]:
                    alt = st["stroke_spot"].get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                    edits.append((sp, sp, " ".join(_fmt_num(c) for c in alt[:4]) + " K\n"))
                    st["stroke_emitted"] = True
            elif op_name in (_FILL_STROKE_PAINT_OPS | _TEXT_SHOW_OPS):
                pre: List[str] = []
                if st["fill_spot"] is not None and not st["fill_emitted"]:
                    alt = st["fill_spot"].get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                    pre.append(" ".join(_fmt_num(c) for c in alt[:4]) + " k")
                    st["fill_emitted"] = True
                if st["stroke_spot"] is not None and not st["stroke_emitted"]:
                    alt = st["stroke_spot"].get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                    pre.append(" ".join(_fmt_num(c) for c in alt[:4]) + " K")
                    st["stroke_emitted"] = True
                if pre:
                    edits.append((sp, sp, "\n".join(pre) + "\n"))
            elif op_name == "Do" and operands and operands[0][0] == "name":
                xo_name = operands[0][1][1:]
                xo = xo_map.get(xo_name)
                if xo and xo.get("kind") == "ImageMask" and st["fill_spot"] is not None and not st["fill_emitted"]:
                    alt = st["fill_spot"].get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                    edits.append((sp, sp, " ".join(_fmt_num(c) for c in alt[:4]) + " k\n"))
                    st["fill_emitted"] = True

        if edits:
            new_stream = _apply_stream_edits(raw, edits)
            if kind == "page":
                page_obj = next(doc[i] for i in range(doc.page_count) if doc[i].xref == owner_xref)
                _write_owner_stream(doc, page_obj, owner_xref, new_stream)
            else:
                doc.update_stream(owner_xref, new_stream.encode("latin1"))
            streams_updated += 1

        for rname in converted_res_here:
            _remove_resource_key(doc, owner_xref, "ColorSpace", rname)

    # Convert Spot raster Image XObjects to DeviceCMYK JPEG (preserving /SMask)
    for img_xref in range(1, doc.xref_length()):
        try:
            obj_str = doc.xref_object(img_xref, compressed=True)
            if not (("/Subtype /Image" in obj_str or "/Subtype/Image" in obj_str) and doc.xref_is_stream(img_xref)):
                continue
            cs_type, cs_val = doc.xref_get_key(img_xref, "ColorSpace")
            if cs_type == "null" or not cs_val:
                continue
            cs_info = _classify_detailed_colorspace(doc, cs_val)
            if not _is_target_spot(cs_info):
                continue
            pm = fitz.Pixmap(doc, img_xref)
            try:
                ink = np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width).astype(np.float32) / 255.0
                alt = cs_info.get("alt_cmyk") or [0.0, 0.85, 0.85, 0.0]
                cmyk_arr = np.stack(
                    [
                        np.clip(ink * alt[0] * 255.0, 0.0, 255.0),
                        np.clip(ink * alt[1] * 255.0, 0.0, 255.0),
                        np.clip(ink * alt[2] * 255.0, 0.0, 255.0),
                        np.clip(ink * alt[3] * 255.0, 0.0, 255.0),
                    ],
                    axis=2,
                ).astype(np.uint8)
                cmyk_pil = Image.frombytes(
                    "CMYK",
                    (cmyk_arr.shape[1], cmyk_arr.shape[0]),
                    np.ascontiguousarray(cmyk_arr, dtype=np.uint8).tobytes(),
                )
                buf = io.BytesIO()
                cmyk_pil.save(buf, format="JPEG", quality=95)
                doc.update_stream(img_xref, buf.getvalue(), compress=False)
                doc.xref_set_key(img_xref, "ColorSpace", "/DeviceCMYK")
                doc.xref_set_key(img_xref, "Filter", "/DCTDecode")
                doc.xref_set_key(img_xref, "Decode", "[1 0 1 0 1 0 1 0]")
                doc.xref_set_key(img_xref, "DecodeParms", "null")
                doc.xref_set_key(img_xref, "BitsPerComponent", "8")
                doc.xref_set_key(img_xref, "Width", str(cmyk_pil.width))
                doc.xref_set_key(img_xref, "Height", str(cmyk_pil.height))
                spots_converted.add(cs_info["spot_name"])
                images_converted += 1
            finally:
                pm = None
        except Exception:
            continue

    return {
        "streams_updated": streams_updated,
        "ops_converted": ops_converted,
        "images_converted": images_converted,
        "spots_converted": sorted(spots_converted),
    }


# Modular re-exports for backwards compatibility
from .font_outliner import outline_document_fonts  # noqa: E402,F401
from .pdf_text_geometry import edit_page_text_element, move_page_elements  # noqa: E402,F401
