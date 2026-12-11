"""
PDF Overprint Engine (ISO 32000-1 compliant OP/op + OPM 1) for PrintGuard Pro.
Handles:
- Content stream tokenization (strings, hex, nested dicts/arrays, inline images BI..ID..EI)
- Indirect Resources / ExtGState / ColorSpace / XObject resolution
- Accurate overprint & white-overprint & knockout-black-text inspection
- Automatic 100% K black overprint injection with q/Q stack tracking and Do/sh isolation
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

import fitz

_WHITESPACE = set(" \t\r\n\x00\x0c")
_DELIMITERS = set("()<>[]{}/%")

# Canonical ExtGState presets (explicit /OP, /op, and /OPM 1 per ISO 32000-1 Table 58)
_PG_PRESETS: Dict[Tuple[bool, bool], Tuple[str, str]] = {
    (False, False): ("PG_OP00", "<< /Type /ExtGState /OP false /op false /OPM 1 >>"),
    (False, True): ("PG_OP01", "<< /Type /ExtGState /OP false /op true /OPM 1 >>"),
    (True, False): ("PG_OP10", "<< /Type /ExtGState /OP true /op false /OPM 1 >>"),
    (True, True): ("PG_OP11", "<< /Type /ExtGState /OP true /op true /OPM 1 >>"),
}

_TEXT_PAINT_OPS = {"Tj", "TJ", "'", '"'}
_FILL_PAINT_OPS = {"f", "F", "f*"}
_STROKE_PAINT_OPS = {"S", "s"}
_FILL_STROKE_PAINT_OPS = {"B", "B*", "b", "b*"}


def _skip_ws_and_comments(s: str, pos: int, n: int) -> int:
    while pos < n:
        ch = s[pos]
        if ch in _WHITESPACE:
            pos += 1
        elif ch == "%":
            nl = s.find("\n", pos)
            cr = s.find("\r", pos)
            if nl == -1 and cr == -1:
                return n
            if nl == -1:
                pos = cr + 1
            elif cr == -1:
                pos = nl + 1
            else:
                pos = min(nl, cr) + 1
        else:
            break
    return pos


def _read_literal_string(s: str, pos: int, n: int) -> Tuple[str, int]:
    start = pos
    pos += 1  # skip '('
    depth = 1
    while pos < n and depth > 0:
        ch = s[pos]
        if ch == "\\":
            pos += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        pos += 1
    return s[start:pos], pos


def _read_angle_token(s: str, pos: int, n: int) -> Tuple[Tuple[str, str], int]:
    if pos + 1 < n and s[pos + 1] == "<":
        start = pos
        pos += 2
        depth = 1
        while pos < n and depth > 0:
            ch = s[pos]
            if ch == "(":
                _, pos = _read_literal_string(s, pos, n)
                continue
            if ch == "<" and pos + 1 < n and s[pos + 1] == "<":
                depth += 1
                pos += 2
                continue
            if ch == ">" and pos + 1 < n and s[pos + 1] == ">":
                depth -= 1
                pos += 2
                continue
            pos += 1
        return ("dict", s[start:pos]), pos
    start = pos
    end = s.find(">", pos + 1)
    if end == -1:
        return ("hex", s[pos:]), n
    return ("hex", s[start : end + 1]), end + 1


def _read_array_token(s: str, pos: int, n: int) -> Tuple[Tuple[str, str], int]:
    start = pos
    pos += 1
    depth = 1
    while pos < n and depth > 0:
        ch = s[pos]
        if ch == "(":
            _, pos = _read_literal_string(s, pos, n)
            continue
        if ch == "%":
            nl = s.find("\n", pos)
            pos = n if nl == -1 else nl + 1
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        pos += 1
    return ("array", s[start:pos]), pos


def _read_name_token(s: str, pos: int, n: int) -> Tuple[Tuple[str, str], int]:
    start = pos
    pos += 1
    while pos < n and s[pos] not in _WHITESPACE and s[pos] not in _DELIMITERS:
        pos += 1
    return ("name", s[start:pos]), pos


def _read_word_token(s: str, pos: int, n: int) -> Tuple[Tuple[str, str], int]:
    start = pos
    while pos < n and s[pos] not in _WHITESPACE and s[pos] not in _DELIMITERS:
        pos += 1
    word = s[start:pos]
    if word in ("true", "false"):
        return ("bool", word), pos
    if word == "null":
        return ("null", word), pos
    if re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)", word):
        return ("num", word), pos
    return ("op", word), pos


def _skip_inline_image(s: str, pos: int, n: int) -> int:
    """Skip from after `BI` through `ID <binary> EI` safely."""
    cur = pos
    while cur < n:
        cur = _skip_ws_and_comments(s, cur, n)
        if cur >= n:
            return n
        ch = s[cur]
        if ch == "(":
            _, cur = _read_literal_string(s, cur, n)
        elif ch == "<":
            _, cur = _read_angle_token(s, cur, n)
        elif ch == "[":
            _, cur = _read_array_token(s, cur, n)
        elif ch == "/":
            _, cur = _read_name_token(s, cur, n)
        else:
            tok, next_cur = _read_word_token(s, cur, n)
            cur = next_cur
            if tok == ("op", "ID"):
                # One single whitespace byte separates ID from binary data
                if cur < n and s[cur] in _WHITESPACE:
                    cur += 1
                # Find EI preceded by whitespace/delimiter and followed by whitespace/delimiter/EOF
                search_from = cur
                while True:
                    idx = s.find("EI", search_from)
                    if idx == -1:
                        return n
                    before_ok = idx == cur or s[idx - 1] in _WHITESPACE
                    after_idx = idx + 2
                    after_ok = after_idx >= n or s[after_idx] in _WHITESPACE or s[after_idx] in _DELIMITERS
                    if before_ok and after_ok:
                        return after_idx
                    search_from = idx + 2
    return n


def tokenize_content_stream(stream_text: str) -> List[Tuple[str, List[Tuple[str, str]], int, int]]:
    """
    Tokenize a PDF content stream (latin1 decoded) into `(op_name, operands, start_pos, end_pos)`.
    `start_pos..end_pos` spans from the first operand (or the operator itself if no operands)
    through the end of the operator token, preserving exact offsets for targeted rewriting.
    """
    ops: List[Tuple[str, List[Tuple[str, str]], int, int]] = []
    n = len(stream_text)
    pos = 0
    operands: List[Tuple[str, str]] = []
    op_start: Optional[int] = None

    while pos < n:
        pos = _skip_ws_and_comments(stream_text, pos, n)
        if pos >= n:
            break
        tok_start = pos
        ch = stream_text[pos]
        if ch == "(":
            lit, pos = _read_literal_string(stream_text, pos, n)
            if op_start is None:
                op_start = tok_start
            operands.append(("str", lit))
        elif ch == "<":
            tok, pos = _read_angle_token(stream_text, pos, n)
            if op_start is None:
                op_start = tok_start
            operands.append(tok)
        elif ch == "[":
            tok, pos = _read_array_token(stream_text, pos, n)
            if op_start is None:
                op_start = tok_start
            operands.append(tok)
        elif ch == "/":
            tok, pos = _read_name_token(stream_text, pos, n)
            if op_start is None:
                op_start = tok_start
            operands.append(tok)
        elif ch in ("]", ")", ">"):
            pos += 1
        else:
            tok, pos = _read_word_token(stream_text, pos, n)
            if tok[0] != "op":
                if op_start is None:
                    op_start = tok_start
                operands.append(tok)
            else:
                op_name = tok[1]
                start_offset = tok_start if op_start is None else op_start
                if op_name == "BI":
                    end_offset = _skip_inline_image(stream_text, pos, n)
                    ops.append(("BI", operands, start_offset, end_offset))
                    pos = end_offset
                else:
                    ops.append((op_name, operands, start_offset, pos))
                operands = []
                op_start = None
    return ops


def _resolve_subdict_str(doc: fitz.Document, owner_xref: int, subkey: str) -> str:
    """Resolve `Resources/<subkey>` on `owner_xref` whether inline or indirect."""
    try:
        rt, rv = doc.xref_get_key(owner_xref, "Resources")
        if rt == "xref":
            res_xref = int(rv.split()[0])
            st, sv = doc.xref_get_key(res_xref, subkey)
        elif rt == "dict":
            st, sv = doc.xref_get_key(owner_xref, f"Resources/{subkey}")
        else:
            return ""
        if st == "xref":
            return doc.xref_object(int(sv.split()[0]), compressed=True)
        if st == "dict":
            return sv
    except Exception:
        pass
    return ""


def _parse_dict_name_entries(dict_str: str) -> List[Tuple[str, str]]:
    """Extract top-level `/Name <value>` entries from a PDF dictionary string."""
    entries: List[Tuple[str, str]] = []
    s = dict_str.strip()
    if s.startswith("<<"):
        s = s[2:]
    if s.endswith(">>"):
        s = s[:-2]
    n = len(s)
    pos = 0
    while pos < n:
        pos = _skip_ws_and_comments(s, pos, n)
        if pos >= n:
            break
        if s[pos] != "/":
            pos += 1
            continue
        (_, name_tok), pos = _read_name_token(s, pos, n)
        key_name = name_tok[1:]
        pos = _skip_ws_and_comments(s, pos, n)
        if pos >= n:
            break
        val_start = pos
        ch = s[pos]
        if ch == "<":
            _, pos = _read_angle_token(s, pos, n)
            entries.append((key_name, s[val_start:pos]))
        elif ch == "[":
            _, pos = _read_array_token(s, pos, n)
            entries.append((key_name, s[val_start:pos]))
        elif ch == "/":
            _, pos = _read_name_token(s, pos, n)
            entries.append((key_name, s[val_start:pos]))
        elif ch == "(":
            _, pos = _read_literal_string(s, pos, n)
            entries.append((key_name, s[val_start:pos]))
        else:
            # Might be `12 0 R` or a scalar
            m_ref = re.match(r"(\d+\s+\d+\s+R)\b", s[pos:])
            if m_ref:
                pos += len(m_ref.group(1))
                entries.append((key_name, m_ref.group(1)))
            else:
                _, pos = _read_word_token(s, pos, n)
                entries.append((key_name, s[val_start:pos]))
    return entries


def extract_extgstate_overprint_map(doc: fitz.Document, owner_xref: int) -> Dict[str, Dict[str, Any]]:
    """
    Read `/Resources/ExtGState` for `owner_xref` (Page or Form XObject) and return:
    `{gs_name: {"OP": Optional[bool], "op": Optional[bool], "OPM": Optional[int]}}`.
    Implements ISO 32000-1 Table 58 inheritance (`op` defaults to `OP` when `OP` is set and `op` omitted).
    """
    gs_dict_str = _resolve_subdict_str(doc, owner_xref, "ExtGState")
    if not gs_dict_str:
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for name, val in _parse_dict_name_entries(gs_dict_str):
        obj_str = val
        m_ref = re.match(r"^(\d+)\s+0\s+R$", val.strip())
        if m_ref:
            try:
                obj_str = doc.xref_object(int(m_ref.group(1)), compressed=True)
            except Exception:
                continue
        m_op_stroke = re.search(r"/OP\s+(true|false)\b", obj_str)
        m_op_fill = re.search(r"/op\s+(true|false)\b", obj_str)
        m_opm = re.search(r"/OPM\s+(\d+)\b", obj_str)

        op_stroke: Optional[bool] = (m_op_stroke.group(1) == "true") if m_op_stroke else None
        op_fill: Optional[bool] = (m_op_fill.group(1) == "true") if m_op_fill else None
        if op_fill is None and op_stroke is not None:
            op_fill = op_stroke
        opm: Optional[int] = int(m_opm.group(1)) if m_opm else None
        result[name] = {"OP": op_stroke, "op": op_fill, "OPM": opm}
    return result


def _classify_colorspace_desc(doc: fitz.Document, cs_val: str) -> str:
    txt = cs_val.strip()
    m_ref = re.match(r"^(\d+)\s+0\s+R$", txt)
    if m_ref:
        try:
            txt = doc.xref_object(int(m_ref.group(1)), compressed=True)
        except Exception:
            return "Other"
    if "/DeviceCMYK" in txt:
        return "DeviceCMYK"
    if "/DeviceGray" in txt:
        return "DeviceGray"
    if "/DeviceRGB" in txt:
        return "DeviceRGB"
    if "/Separation" in txt:
        if re.search(r"/Separation\s*/Black\b", txt):
            return "Separation:Black"
        return "Other"
    if "/ICCBased" in txt:
        m_icc = re.search(r"(\d+)\s+0\s+R", txt)
        if m_icc:
            try:
                icc_obj = doc.xref_object(int(m_icc.group(1)), compressed=True)
                m_n = re.search(r"/N\s+(\d+)\b", icc_obj)
                if m_n:
                    n_ch = int(m_n.group(1))
                    if n_ch == 4:
                        return "DeviceCMYK"
                    if n_ch == 1:
                        return "DeviceGray"
                    if n_ch == 3:
                        return "DeviceRGB"
            except Exception:
                pass
    return "Other"


def extract_colorspace_map(doc: fitz.Document, owner_xref: int) -> Dict[str, str]:
    """Classify `/Resources/ColorSpace` entries into DeviceCMYK / DeviceGray / DeviceRGB / Separation:Black / Other."""
    cs_str = _resolve_subdict_str(doc, owner_xref, "ColorSpace")
    if not cs_str:
        return {}
    return {name: _classify_colorspace_desc(doc, val) for name, val in _parse_dict_name_entries(cs_str)}


def extract_xobject_kind_map(doc: fitz.Document, owner_xref: int) -> Dict[str, str]:
    """Classify `/Resources/XObject` entries into ImageMask / Image / Form / Other."""
    xo_str = _resolve_subdict_str(doc, owner_xref, "XObject")
    if not xo_str:
        return {}
    result: Dict[str, str] = {}
    for name, val in _parse_dict_name_entries(xo_str):
        m_ref = re.match(r"^(\d+)\s+0\s+R$", val.strip())
        if not m_ref:
            result[name] = "Other"
            continue
        try:
            obj = doc.xref_object(int(m_ref.group(1)), compressed=True)
            if "/Subtype /Form" in obj or "/Subtype/Form" in obj:
                result[name] = "Form"
            elif "/Subtype /Image" in obj or "/Subtype/Image" in obj:
                if re.search(r"/ImageMask\s+true\b", obj):
                    result[name] = "ImageMask"
                else:
                    result[name] = "Image"
            else:
                result[name] = "Other"
        except Exception:
            result[name] = "Other"
    return result


def register_extgstate(doc: fitz.Document, owner_xref: int, gs_name: str, gs_xref: int) -> None:
    """
    Safely register `/<gs_name> <gs_xref> 0 R` in `owner_xref`'s `/Resources/ExtGState`,
    resolving indirect `/Resources` or `/ExtGState` dictionaries first so PyMuPDF never raises
    `path to '...' has indirects`.
    If `owner_xref` is a Form XObject without `/Resources`, register on pages instead so
    Form resource inheritance is preserved.
    """
    rt, rv = doc.xref_get_key(owner_xref, "Resources")
    if rt == "null":
        try:
            obj_str = doc.xref_object(owner_xref, compressed=True)
        except Exception:
            obj_str = ""
        if "/Subtype /Form" in obj_str or "/Subtype/Form" in obj_str:
            for p_idx in range(doc.page_count):
                register_extgstate(doc, doc[p_idx].xref, gs_name, gs_xref)
            return
        doc.xref_set_key(owner_xref, f"Resources/ExtGState/{gs_name}", f"{gs_xref} 0 R")
        return

    if rt == "xref":
        res_xref = int(rv.split()[0])
        et, ev = doc.xref_get_key(res_xref, "ExtGState")
        if et == "xref":
            doc.xref_set_key(int(ev.split()[0]), gs_name, f"{gs_xref} 0 R")
        else:
            doc.xref_set_key(res_xref, f"ExtGState/{gs_name}", f"{gs_xref} 0 R")
    else:
        et, ev = doc.xref_get_key(owner_xref, "Resources/ExtGState")
        if et == "xref":
            doc.xref_set_key(int(ev.split()[0]), gs_name, f"{gs_xref} 0 R")
        else:
            doc.xref_set_key(owner_xref, f"Resources/ExtGState/{gs_name}", f"{gs_xref} 0 R")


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


def _resolve_cs_name(name: str, cs_map: Dict[str, str]) -> str:
    if name in ("DeviceCMYK", "DeviceGray", "DeviceRGB"):
        return name
    return cs_map.get(name, "Other")


def _is_cmyk_black(c: float, m: float, y: float, k: float, min_k: float) -> bool:
    return c <= 0.01 and m <= 0.01 and y <= 0.01 and k >= min_k


def _is_cmyk_white(c: float, m: float, y: float, k: float) -> bool:
    return c <= 0.01 and m <= 0.01 and y <= 0.01 and k <= 0.01


def _is_gray_black(g: float) -> bool:
    return g <= 0.02


def _is_gray_white(g: float) -> bool:
    return g >= 0.99


def _is_rgb_white(r: float, g: float, b: float) -> bool:
    return r >= 0.99 and g >= 0.99 and b >= 0.99


def inspect_stream_overprint_state(
    raw_stream: str,
    extgstate_map: Dict[str, Dict[str, Any]],
    colorspace_map: Dict[str, str],
) -> Dict[str, bool]:
    """
    Inspect a content stream with graphics state tracking (`q`/`Q`, `gs`, color operators)
    and return `has_active_overprint`, `white_overprint`, and `has_knockout_black_text`.
    """
    ops = tokenize_content_stream(raw_stream)
    state: Dict[str, Any] = {
        "op_fill": False,
        "op_stroke": False,
        "opm": 0,
        "fill_cs": "DeviceGray",
        "stroke_cs": "DeviceGray",
        "fill_is_black": True,  # PDF default fill color is black (0 g)
        "stroke_is_black": True,
        "fill_is_white": False,
        "stroke_is_white": False,
    }
    stack: List[Dict[str, Any]] = []

    has_active_overprint = False
    white_overprint = False
    has_knockout_black_text = False

    def _effective_op(op_flag: bool, cs_name: str, opm_val: int) -> bool:
        if not op_flag:
            return False
        if cs_name == "DeviceCMYK":
            return opm_val == 1
        return True

    for op_name, operands, _, _ in ops:
        if op_name == "q":
            stack.append(dict(state))
        elif op_name == "Q":
            if stack:
                state = stack.pop()
        elif op_name == "gs" and operands and operands[0][0] == "name":
            gs_key = operands[0][1][1:]
            gs = extgstate_map.get(gs_key)
            if gs:
                if gs.get("OP") is not None:
                    state["op_stroke"] = bool(gs["OP"])
                if gs.get("op") is not None:
                    state["op_fill"] = bool(gs["op"])
                if gs.get("OPM") is not None:
                    state["opm"] = int(gs["OPM"])
        elif op_name == "cs" and operands and operands[0][0] == "name":
            state["fill_cs"] = _resolve_cs_name(operands[0][1][1:], colorspace_map)
            state["fill_is_black"] = False
            state["fill_is_white"] = False
        elif op_name == "CS" and operands and operands[0][0] == "name":
            state["stroke_cs"] = _resolve_cs_name(operands[0][1][1:], colorspace_map)
            state["stroke_is_black"] = False
            state["stroke_is_white"] = False
        elif op_name in ("k", "K"):
            vals = _nums(operands)
            if vals and len(vals) == 4:
                c, m, y, k = vals
                is_blk = _is_cmyk_black(c, m, y, k, min_k=0.98)
                is_wht = _is_cmyk_white(c, m, y, k)
                if op_name == "k":
                    state["fill_cs"] = "DeviceCMYK"
                    state["fill_is_black"] = is_blk
                    state["fill_is_white"] = is_wht
                else:
                    state["stroke_cs"] = "DeviceCMYK"
                    state["stroke_is_black"] = is_blk
                    state["stroke_is_white"] = is_wht
        elif op_name in ("g", "G"):
            vals = _nums(operands)
            if vals and len(vals) == 1:
                g = vals[0]
                is_blk = _is_gray_black(g)
                is_wht = _is_gray_white(g)
                if op_name == "g":
                    state["fill_cs"] = "DeviceGray"
                    state["fill_is_black"] = is_blk
                    state["fill_is_white"] = is_wht
                else:
                    state["stroke_cs"] = "DeviceGray"
                    state["stroke_is_black"] = is_blk
                    state["stroke_is_white"] = is_wht
        elif op_name in ("rg", "RG"):
            vals = _nums(operands)
            if vals and len(vals) == 3:
                r, g, b = vals
                is_wht = _is_rgb_white(r, g, b)
                if op_name == "rg":
                    state["fill_cs"] = "DeviceRGB"
                    state["fill_is_black"] = False
                    state["fill_is_white"] = is_wht
                else:
                    state["stroke_cs"] = "DeviceRGB"
                    state["stroke_is_black"] = False
                    state["stroke_is_white"] = is_wht
        elif op_name in ("sc", "scn", "SC", "SCN"):
            is_fill = op_name in ("sc", "scn")
            cs = state["fill_cs"] if is_fill else state["stroke_cs"]
            vals = _nums([o for o in operands if o[0] == "num"])
            is_blk = False
            is_wht = False
            if vals is not None:
                if cs == "DeviceCMYK" and len(vals) == 4:
                    is_blk = _is_cmyk_black(*vals, min_k=0.98)
                    is_wht = _is_cmyk_white(*vals)
                elif cs == "DeviceGray" and len(vals) == 1:
                    is_blk = _is_gray_black(vals[0])
                    is_wht = _is_gray_white(vals[0])
                elif cs == "DeviceRGB" and len(vals) == 3:
                    is_wht = _is_rgb_white(*vals)
                elif cs == "Separation:Black" and len(vals) == 1:
                    is_blk = vals[0] >= 0.98
                    is_wht = vals[0] <= 0.01
            if is_fill:
                state["fill_is_black"] = is_blk
                state["fill_is_white"] = is_wht
            else:
                state["stroke_is_black"] = is_blk
                state["stroke_is_white"] = is_wht
        elif op_name in _TEXT_PAINT_OPS:
            if state["op_fill"] or state["op_stroke"]:
                has_active_overprint = True
            if state["fill_is_white"] and state["op_fill"]:
                white_overprint = True
            if state["fill_is_black"] and not _effective_op(state["op_fill"], state["fill_cs"], state["opm"]):
                has_knockout_black_text = True
        elif op_name in _FILL_PAINT_OPS:
            if state["op_fill"]:
                has_active_overprint = True
            if state["fill_is_white"] and state["op_fill"]:
                white_overprint = True
        elif op_name in _STROKE_PAINT_OPS:
            if state["op_stroke"]:
                has_active_overprint = True
            if state["stroke_is_white"] and state["op_stroke"]:
                white_overprint = True
        elif op_name in _FILL_STROKE_PAINT_OPS:
            if state["op_fill"] or state["op_stroke"]:
                has_active_overprint = True
            if (state["fill_is_white"] and state["op_fill"]) or (state["stroke_is_white"] and state["op_stroke"]):
                white_overprint = True

    return {
        "has_active_overprint": has_active_overprint,
        "white_overprint": white_overprint,
        "has_knockout_black_text": has_knockout_black_text,
    }


def _rewrite_stream_black_overprint(
    raw_stream: str,
    extgstate_map: Dict[str, Dict[str, Any]],
    colorspace_map: Dict[str, str],
    xobject_map: Dict[str, str],
    overprint_fill: bool,
    overprint_stroke: bool,
    min_k: float,
    convert_gray_black_to_cmyk: bool,
) -> Tuple[str, Set[Tuple[bool, bool]], int, int]:
    """
    Rewrite a single content stream to enforce overprint on 100% black fill/stroke
    without altering non-black objects, existing deliberate overprints, or image/Form Do calls.
    Returns `(new_stream, used_presets, overprint_ops_added, gray_converted)`.
    """
    ops = tokenize_content_stream(raw_stream)
    if not ops:
        return raw_stream, set(), 0, 0

    state: Dict[str, Any] = {
        "base_op_fill": False,
        "base_op_stroke": False,
        "base_opm": 0,
        "actual_op_fill": False,
        "actual_op_stroke": False,
        "actual_opm": 0,
        "fill_cs": "DeviceGray",
        "stroke_cs": "DeviceGray",
        "fill_is_black": True,
        "stroke_is_black": True,
        "fill_is_default_black": True,
        "stroke_is_default_black": True,
    }
    stack: List[Dict[str, Any]] = []
    edits: List[Tuple[int, int, str]] = []
    used_presets: Set[Tuple[bool, bool]] = set()
    overprint_ops_added = 0
    gray_converted = 0

    def _desired(st: Dict[str, Any]) -> Tuple[bool, bool]:
        want_fill = True if (overprint_fill and st["fill_is_black"]) else st["base_op_fill"]
        want_stroke = True if (overprint_stroke and st["stroke_is_black"]) else st["base_op_stroke"]
        return want_stroke, want_fill

    def _needs_sync(st: Dict[str, Any], target_stroke: bool, target_fill: bool) -> bool:
        if st["actual_op_stroke"] != target_stroke or st["actual_op_fill"] != target_fill:
            return True
        if (target_stroke or target_fill) and st["actual_opm"] != 1:
            return True
        return False

    def _gs_cmd(target_stroke: bool, target_fill: bool) -> str:
        nonlocal overprint_ops_added
        preset_key = (target_stroke, target_fill)
        used_presets.add(preset_key)
        gs_name, _ = _PG_PRESETS[preset_key]
        overprint_ops_added += 1
        return f"/{gs_name} gs"

    def _sync_to(st: Dict[str, Any], target_stroke: bool, target_fill: bool) -> str:
        if not _needs_sync(st, target_stroke, target_fill):
            return ""
        cmd = _gs_cmd(target_stroke, target_fill)
        st["actual_op_stroke"] = target_stroke
        st["actual_op_fill"] = target_fill
        st["actual_opm"] = 1
        return cmd

    for op_name, operands, start_pos, end_pos in ops:
        if op_name == "q":
            stack.append(dict(state))
        elif op_name == "Q":
            if stack:
                state = stack.pop()
        elif op_name == "gs" and operands and operands[0][0] == "name":
            gs_key = operands[0][1][1:]
            gs = extgstate_map.get(gs_key)
            if gs:
                if gs.get("OP") is not None:
                    state["base_op_stroke"] = bool(gs["OP"])
                    state["actual_op_stroke"] = bool(gs["OP"])
                if gs.get("op") is not None:
                    state["base_op_fill"] = bool(gs["op"])
                    state["actual_op_fill"] = bool(gs["op"])
                if gs.get("OPM") is not None:
                    state["base_opm"] = int(gs["OPM"])
                    state["actual_opm"] = int(gs["OPM"])
            # Crucial for InDesign exports: `/GS0 gs` often comes AFTER `0 0 0 1 k` and resets /op false.
            # Re-apply desired overprint immediately after `/GS0 gs` without editing `/GS0` itself.
            want_s, want_f = _desired(state)
            sync = _sync_to(state, want_s, want_f)
            if sync:
                edits.append((end_pos, end_pos, f"\n{sync}"))

        elif op_name == "cs" and operands and operands[0][0] == "name":
            state["fill_cs"] = _resolve_cs_name(operands[0][1][1:], colorspace_map)
            state["fill_is_black"] = False
            state["fill_is_default_black"] = False
            want_s, want_f = _desired(state)
            sync = _sync_to(state, want_s, want_f)
            if sync:
                edits.append((end_pos, end_pos, f"\n{sync}"))

        elif op_name == "CS" and operands and operands[0][0] == "name":
            state["stroke_cs"] = _resolve_cs_name(operands[0][1][1:], colorspace_map)
            state["stroke_is_black"] = False
            state["stroke_is_default_black"] = False
            want_s, want_f = _desired(state)
            sync = _sync_to(state, want_s, want_f)
            if sync:
                edits.append((end_pos, end_pos, f"\n{sync}"))

        elif op_name in ("k", "K"):
            vals = _nums(operands)
            if vals and len(vals) == 4:
                is_blk = _is_cmyk_black(*vals, min_k=min_k)
                if op_name == "k":
                    state["fill_cs"] = "DeviceCMYK"
                    state["fill_is_black"] = is_blk
                    state["fill_is_default_black"] = False
                else:
                    state["stroke_cs"] = "DeviceCMYK"
                    state["stroke_is_black"] = is_blk
                    state["stroke_is_default_black"] = False
                want_s, want_f = _desired(state)
                sync = _sync_to(state, want_s, want_f)
                if sync:
                    edits.append((end_pos, end_pos, f"\n{sync}"))

        elif op_name in ("g", "G"):
            vals = _nums(operands)
            if vals and len(vals) == 1:
                is_blk = _is_gray_black(vals[0])
                is_fill = op_name == "g"
                if is_fill:
                    state["fill_is_black"] = is_blk
                    state["fill_is_default_black"] = False
                else:
                    state["stroke_is_black"] = is_blk
                    state["stroke_is_default_black"] = False

                replacement_prefix = ""
                if is_blk and convert_gray_black_to_cmyk:
                    new_col = "0 0 0 1 k" if is_fill else "0 0 0 1 K"
                    replacement_prefix = new_col
                    gray_converted += 1
                    if is_fill:
                        state["fill_cs"] = "DeviceCMYK"
                    else:
                        state["stroke_cs"] = "DeviceCMYK"
                else:
                    if is_fill:
                        state["fill_cs"] = "DeviceGray"
                    else:
                        state["stroke_cs"] = "DeviceGray"

                want_s, want_f = _desired(state)
                sync = _sync_to(state, want_s, want_f)
                if replacement_prefix and sync:
                    edits.append((start_pos, end_pos, f"{replacement_prefix}\n{sync}"))
                elif replacement_prefix:
                    edits.append((start_pos, end_pos, replacement_prefix))
                elif sync:
                    edits.append((end_pos, end_pos, f"\n{sync}"))

        elif op_name in ("rg", "RG"):
            if op_name == "rg":
                state["fill_cs"] = "DeviceRGB"
                state["fill_is_black"] = False
                state["fill_is_default_black"] = False
            else:
                state["stroke_cs"] = "DeviceRGB"
                state["stroke_is_black"] = False
                state["stroke_is_default_black"] = False
            want_s, want_f = _desired(state)
            sync = _sync_to(state, want_s, want_f)
            if sync:
                edits.append((end_pos, end_pos, f"\n{sync}"))

        elif op_name in ("sc", "scn", "SC", "SCN"):
            is_fill = op_name in ("sc", "scn")
            cs = state["fill_cs"] if is_fill else state["stroke_cs"]
            vals = _nums([o for o in operands if o[0] == "num"])
            is_blk = False
            if vals is not None:
                if cs == "DeviceCMYK" and len(vals) == 4:
                    is_blk = _is_cmyk_black(*vals, min_k=min_k)
                elif cs == "DeviceGray" and len(vals) == 1:
                    is_blk = _is_gray_black(vals[0])
                elif cs == "Separation:Black" and len(vals) == 1:
                    is_blk = vals[0] >= min_k
            if is_fill:
                state["fill_is_black"] = is_blk
                state["fill_is_default_black"] = False
            else:
                state["stroke_is_black"] = is_blk
                state["stroke_is_default_black"] = False
            want_s, want_f = _desired(state)
            sync = _sync_to(state, want_s, want_f)
            if sync:
                edits.append((end_pos, end_pos, f"\n{sync}"))

        elif op_name in _TEXT_PAINT_OPS and overprint_fill and state["fill_is_black"]:
            # Ensure default black (no explicit color operator yet) gets 0 0 0 1 k + PG_OP01
            pre_cmds: List[str] = []
            if state["fill_is_default_black"] and convert_gray_black_to_cmyk:
                pre_cmds.append("0 0 0 1 k")
                state["fill_cs"] = "DeviceCMYK"
                state["fill_is_default_black"] = False
                gray_converted += 1
            want_s, want_f = _desired(state)
            sync = _sync_to(state, want_s, want_f)
            if sync:
                pre_cmds.append(sync)
            if pre_cmds:
                edits.append((start_pos, start_pos, "\n".join(pre_cmds) + "\n"))

        elif op_name in ("Do", "sh"):
            # Never leak injected black-overprint into raster images, nested Form XObjects, or shadings
            should_isolate = True
            if op_name == "Do" and operands and operands[0][0] == "name":
                xo_name = operands[0][1][1:]
                if xobject_map.get(xo_name) == "ImageMask":
                    should_isolate = False
            if should_isolate:
                cur_s, cur_f, cur_opm = state["actual_op_stroke"], state["actual_op_fill"], state["actual_opm"]
                base_s, base_f = state["base_op_stroke"], state["base_op_fill"]
                if cur_s != base_s or cur_f != base_f:
                    restore_cmd = _gs_cmd(base_s, base_f)
                    reapply_cmd = _gs_cmd(cur_s, cur_f)
                    state["actual_op_stroke"] = cur_s
                    state["actual_op_fill"] = cur_f
                    state["actual_opm"] = cur_opm
                    edits.append((start_pos, start_pos, f"{restore_cmd}\n"))
                    edits.append((end_pos, end_pos, f"\n{reapply_cmd}"))

    if not edits:
        return raw_stream, set(), 0, 0

    edits.sort(key=lambda e: (e[0], e[1]))
    chunks: List[str] = []
    cursor = 0
    for s_idx, e_idx, repl in edits:
        chunks.append(raw_stream[cursor:s_idx])
        chunks.append(repl)
        cursor = e_idx
    chunks.append(raw_stream[cursor:])
    return "".join(chunks), used_presets, overprint_ops_added, gray_converted


def _collect_owner_targets(doc: fitz.Document) -> List[Tuple[str, int]]:
    """Return all `(kind, xref)` stream owners: pages first, then Form XObjects."""
    targets: List[Tuple[str, int]] = [("page", doc[i].xref) for i in range(doc.page_count)]
    seen_forms: Set[int] = set()
    for xref in range(1, doc.xref_length()):
        if xref in seen_forms:
            continue
        try:
            obj_str = doc.xref_object(xref, compressed=True)
            if ("/Subtype /Form" in obj_str or "/Subtype/Form" in obj_str) and doc.xref_is_stream(xref):
                seen_forms.add(xref)
                targets.append(("form", xref))
        except Exception:
            continue
    return targets


def apply_black_overprint_to_document(
    doc: fitz.Document,
    overprint_fill: bool = True,
    overprint_stroke: bool = True,
    min_k: float = 0.98,
    convert_gray_black_to_cmyk: bool = True,
) -> Dict[str, int]:
    """
    Enable CMYK overprint (`OP`/`op` + `OPM 1`) on 100% black fill and/or stroke
    across all pages and Form XObjects in `doc`.
    """
    if not overprint_fill and not overprint_stroke:
        return {"streams_updated": 0, "overprint_ops_added": 0, "gray_converted": 0}

    preset_xrefs: Dict[Tuple[bool, bool], int] = {}

    def _get_or_create_preset_xref(key: Tuple[bool, bool]) -> int:
        if key not in preset_xrefs:
            x = doc.get_new_xref()
            doc.update_object(x, _PG_PRESETS[key][1])
            preset_xrefs[key] = x
        return preset_xrefs[key]

    streams_updated = 0
    total_ops_added = 0
    total_gray_conv = 0

    for page_idx in range(doc.page_count):
        page = doc[page_idx]
        c_xrefs = page.get_contents()
        if not c_xrefs:
            continue
        try:
            raw_parts = [doc.xref_stream(cx).decode("latin1", errors="ignore") for cx in c_xrefs]
            combined = "\n".join(raw_parts)
        except Exception:
            continue

        ext_map = extract_extgstate_overprint_map(doc, page.xref)
        cs_map = extract_colorspace_map(doc, page.xref)
        xo_map = extract_xobject_kind_map(doc, page.xref)

        new_stream, used_presets, ops_added, gray_conv = _rewrite_stream_black_overprint(
            combined,
            ext_map,
            cs_map,
            xo_map,
            overprint_fill=overprint_fill,
            overprint_stroke=overprint_stroke,
            min_k=min_k,
            convert_gray_black_to_cmyk=convert_gray_black_to_cmyk,
        )
        if used_presets or gray_conv > 0 or new_stream != combined:
            for key in sorted(used_presets):
                gs_name, _ = _PG_PRESETS[key]
                register_extgstate(doc, page.xref, gs_name, _get_or_create_preset_xref(key))
            if len(c_xrefs) == 1:
                doc.update_stream(c_xrefs[0], new_stream.encode("latin1"))
            else:
                new_cx = doc.get_new_xref()
                doc.update_object(new_cx, "<<>>")
                doc.update_stream(new_cx, new_stream.encode("latin1"))
                doc.xref_set_key(page.xref, "Contents", f"{new_cx} 0 R")
            streams_updated += 1
            total_ops_added += ops_added
            total_gray_conv += gray_conv

    for kind, form_xref in _collect_owner_targets(doc):
        if kind != "form":
            continue
        try:
            raw = doc.xref_stream(form_xref).decode("latin1", errors="ignore")
        except Exception:
            continue

        ext_map = extract_extgstate_overprint_map(doc, form_xref)
        cs_map = extract_colorspace_map(doc, form_xref)
        xo_map = extract_xobject_kind_map(doc, form_xref)

        new_stream, used_presets, ops_added, gray_conv = _rewrite_stream_black_overprint(
            raw,
            ext_map,
            cs_map,
            xo_map,
            overprint_fill=overprint_fill,
            overprint_stroke=overprint_stroke,
            min_k=min_k,
            convert_gray_black_to_cmyk=convert_gray_black_to_cmyk,
        )
        if used_presets or gray_conv > 0 or new_stream != raw:
            for key in sorted(used_presets):
                gs_name, _ = _PG_PRESETS[key]
                register_extgstate(doc, form_xref, gs_name, _get_or_create_preset_xref(key))
            doc.update_stream(form_xref, new_stream.encode("latin1"))
            streams_updated += 1
            total_ops_added += ops_added
            total_gray_conv += gray_conv

    return {
        "streams_updated": streams_updated,
        "overprint_ops_added": total_ops_added,
        "gray_converted": total_gray_conv,
    }
