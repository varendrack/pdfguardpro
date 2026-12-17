"""
Barcode (1D) and QR Code (2D) Prepress Inspection & Correction Engine.

Detects vector and raster 1D barcodes & 2D QR codes, verifies:
  - Pure 100% Black (0/0/0/100 K, no RGB or rich CMYK black separation misregistration)
  - Overprint state for crisp trapping on colored backgrounds
  - Minimum effective resolution (>= 300 DPI) for raster barcodes
and fixes vector/raster barcodes to pure 100% K (with overprint on vectors).
"""
from __future__ import annotations

import zlib
from typing import Any, Dict, List, Optional

import fitz
import numpy as np


_PT_PER_MM = 72.0 / 25.4


def _is_raw_color_pure_black(raw_col: Optional[Dict[str, Any]]) -> bool:
    if not raw_col:
        return False
    mode = raw_col.get("mode", "Other")
    vals = raw_col.get("values") or []
    if mode == "CMYK" and len(vals) >= 4:
        return vals[0] <= 0.03 and vals[1] <= 0.03 and vals[2] <= 0.03 and vals[3] >= 0.92
    if mode == "Gray" and vals:
        return vals[0] <= 0.08
    if mode == "Spot":
        sname = (raw_col.get("spot_name") or "").lower()
        return "black" in sname or "noir" in sname
    return False


def _cluster_rects_axis(
    items: List[Dict[str, Any]],
    vertical_bars: bool = True,
) -> List[List[Dict[str, Any]]]:
    """Group thin parallel bars matching vertical or horizontal barcode orientation."""
    filtered: List[Dict[str, Any]] = []
    for it in items:
        x0, y0, x1, y1 = it["bbox"]
        w = x1 - x0
        h = y1 - y0
        if w <= 0 or h <= 0:
            continue
        thick = w if vertical_bars else h
        length = h if vertical_bars else w
        if thick < 0.15 or thick > 8.5 or length < 10.0:
            continue
        if length / thick < 2.8:
            continue
        filtered.append({
            **it,
            "thick": thick,
            "length": length,
            "pos": (x0 + x1) * 0.5 if vertical_bars else (y0 + y1) * 0.5,
            "span0": y0 if vertical_bars else x0,
            "span1": y1 if vertical_bars else x1,
        })

    if len(filtered) < 15:
        return []

    filtered.sort(key=lambda r: r["pos"])
    clusters: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = [filtered[0]]

    for it in filtered[1:]:
        prev = cur[-1]
        med_len = sorted(x["length"] for x in cur)[len(cur) // 2]
        med_thick = sorted(x["thick"] for x in cur)[len(cur) // 2]
        overlap = min(prev["span1"], it["span1"]) - max(prev["span0"], it["span0"])
        gap = it["pos"] - prev["pos"] - (prev["thick"] + it["thick"]) * 0.5
        if overlap >= 0.65 * med_len and gap <= max(8.0, med_thick * 6.5) and abs(it["length"] - med_len) <= med_len * 0.45:
            cur.append(it)
        else:
            if len(cur) >= 15:
                clusters.append(cur)
            cur = [it]
    if len(cur) >= 15:
        clusters.append(cur)

    valid: List[List[Dict[str, Any]]] = []
    for cl in clusters:
        xs0 = min(r["bbox"][0] for r in cl)
        ys0 = min(r["bbox"][1] for r in cl)
        xs1 = max(r["bbox"][2] for r in cl)
        ys1 = max(r["bbox"][3] for r in cl)
        total_w = xs1 - xs0
        total_h = ys1 - ys0
        if 15.0 <= total_w <= 420.0 and 12.0 <= total_h <= 250.0:
            valid.append(cl)
    return valid


def _cluster_qr_squares(items: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Group small square-ish modules forming a compact 2D QR / DataMatrix block."""
    mods: List[Dict[str, Any]] = []
    for it in items:
        x0, y0, x1, y1 = it["bbox"]
        w = x1 - x0
        h = y1 - y0
        if 0.35 <= w <= 11.0 and 0.35 <= h <= 11.0 and 0.70 <= (w / h) <= 1.42:
            mods.append({
                **it,
                "w": w,
                "h": h,
                "cx": (x0 + x1) * 0.5,
                "cy": (y0 + y1) * 0.5,
                "area": w * h,
            })

    if len(mods) < 25:
        return []

    visited = [False] * len(mods)
    clusters: List[List[Dict[str, Any]]] = []

    for i in range(len(mods)):
        if visited[i]:
            continue
        seed = mods[i]
        max_dist = max(seed["w"], seed["h"]) * 4.5
        queue = [i]
        visited[i] = True
        comp: List[int] = []
        while queue:
            idx = queue.pop()
            comp.append(idx)
            a = mods[idx]
            for j in range(len(mods)):
                if visited[j]:
                    continue
                b = mods[j]
                if abs(a["cx"] - b["cx"]) <= max_dist and abs(a["cy"] - b["cy"]) <= max_dist:
                    visited[j] = True
                    queue.append(j)
        if len(comp) >= 25:
            cl = [mods[k] for k in comp]
            x0 = min(r["bbox"][0] for r in cl)
            y0 = min(r["bbox"][1] for r in cl)
            x1 = max(r["bbox"][2] for r in cl)
            y1 = max(r["bbox"][3] for r in cl)
            bw, bh = x1 - x0, y1 - y0
            if bw <= 0 or bh <= 0:
                continue
            aspect = bw / bh
            density = sum(r["area"] for r in cl) / (bw * bh)
            if 0.75 <= aspect <= 1.35 and 12.0 <= bw <= 220.0 and 0.14 <= density <= 0.88:
                clusters.append(cl)
    return clusters


def _has_qr_finder_pattern(bin_arr: np.ndarray) -> bool:
    """Check 2D boolean array (`True` = black) for 1:1:3:1:1 QR finder runs in >=2 corners."""
    h, w = bin_arr.shape
    if h < 21 or w < 21:
        return False

    def _row_has_11311(line: np.ndarray) -> bool:
        # Compute run lengths starting at black pixels
        changes = np.where(line[1:] != line[:-1])[0] + 1
        bounds = np.concatenate(([0], changes, [len(line)]))
        vals = line[bounds[:-1]]
        lens = np.diff(bounds)
        for k in range(len(lens) - 4):
            if not vals[k]:
                continue
            r0, r1, r2, r3, r4 = lens[k : k + 5]
            # Expected 1 : 1 : 3 : 1 : 1
            unit = (r0 + r1 + r2 + r3 + r4) / 7.0
            if unit < 1.0:
                continue
            if (
                0.5 * unit <= r0 <= 1.7 * unit
                and 0.5 * unit <= r1 <= 1.7 * unit
                and 2.1 * unit <= r2 <= 4.2 * unit
                and 0.5 * unit <= r3 <= 1.7 * unit
                and 0.5 * unit <= r4 <= 1.7 * unit
            ):
                return True
        return False

    qh = max(12, int(h * 0.45))
    qw = max(12, int(w * 0.45))
    corners = [
        bin_arr[:qh, :qw],
        bin_arr[:qh, w - qw :],
        bin_arr[h - qh :, :qw],
    ]
    hits = 0
    for q in corners:
        step = max(1, q.shape[0] // 24)
        if any(_row_has_11311(q[r]) for r in range(0, q.shape[0], step)):
            hits += 1
    return hits >= 2


def _analyze_raster_barcode(doc: fitz.Document, el: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    xref = int(el.get("xref") or 0)
    if xref <= 0 or el.get("is_mask"):
        return None
    x0, y0, x1, y1 = el["bbox_pt"]
    w_pt, h_pt = x1 - x0, y1 - y0
    if w_pt < 22.0 or h_pt < 18.0 or w_pt > 520.0 or h_pt > 520.0:
        return None

    pm = None
    try:
        pm = fitz.Pixmap(doc, xref)
        if pm.width < 32 or pm.height < 24 or pm.width > 4000 or pm.height > 4000:
            return None
        n_comp = pm.n - (1 if pm.alpha else 0)
        raw = np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width, pm.n)

        # Compute grayscale brightness 0 (black) .. 255 (white) and CMYK ink if native CMYK
        cs_name = pm.colorspace.name if pm.colorspace else ""
        is_cmyk = "CMYK" in cs_name.upper() or n_comp == 4
        if is_cmyk and n_comp >= 4:
            c = raw[:, :, 0].astype(np.float32) / 255.0
            m = raw[:, :, 1].astype(np.float32) / 255.0
            y = raw[:, :, 2].astype(np.float32) / 255.0
            k = raw[:, :, 3].astype(np.float32) / 255.0
            gray = ((1.0 - np.minimum(1.0, c * (1.0 - k) + k)) * 0.299
                    + (1.0 - np.minimum(1.0, m * (1.0 - k) + k)) * 0.587
                    + (1.0 - np.minimum(1.0, y * (1.0 - k) + k)) * 0.114) * 255.0
        elif n_comp >= 3:
            gray = (
                raw[:, :, 0].astype(np.float32) * 0.299
                + raw[:, :, 1].astype(np.float32) * 0.587
                + raw[:, :, 2].astype(np.float32) * 0.114
            )
        else:
            gray = raw[:, :, 0].astype(np.float32)

        bimodal_ratio = float(np.mean((gray < 70.0) | (gray > 185.0)))
        dark_mask = gray < 85.0
        dark_ratio = float(np.mean(dark_mask))
        light_ratio = float(np.mean(gray > 175.0))
        if bimodal_ratio < 0.72 or dark_ratio < 0.08 or light_ratio < 0.15:
            return None

        bin_arr = gray < 128.0
        kind: Optional[str] = None

        # Check QR 2D first on square-ish images
        if 0.80 <= (w_pt / h_pt) <= 1.25 and min(pm.width, pm.height) >= 35:
            if _has_qr_finder_pattern(bin_arr):
                kind = "qr_2d"

        # Check 1D barcode (vertical bars crossing horizontally or horizontal bars crossing vertically)
        if kind is None:
            h_band = bin_arr[int(pm.height * 0.32) : int(pm.height * 0.68), :]
            if h_band.shape[0] >= 6:
                prof_x = np.mean(h_band, axis=0) > 0.5
                transitions_x = int(np.sum(prof_x[1:] != prof_x[:-1]))
                std_y = float(np.mean(np.std(h_band.astype(np.float32), axis=0)))
                if transitions_x >= 24 and std_y < 0.16:
                    kind = "barcode_1d"

            if kind is None:
                v_band = bin_arr[:, int(pm.width * 0.32) : int(pm.width * 0.68)]
                if v_band.shape[1] >= 6:
                    prof_y = np.mean(v_band, axis=1) > 0.5
                    transitions_y = int(np.sum(prof_y[1:] != prof_y[:-1]))
                    std_x = float(np.mean(np.std(v_band.astype(np.float32), axis=1)))
                    if transitions_y >= 24 and std_x < 0.16:
                        kind = "barcode_1d"

        if kind is None:
            return None

        if is_cmyk and n_comp >= 4:
            # Dark pixels must be pure black (negligible C/M/Y)
            dk = np.any(dark_mask, axis=None)
            if dk:
                mean_c = float(np.mean(c[dark_mask]))
                mean_m = float(np.mean(m[dark_mask]))
                mean_y = float(np.mean(y[dark_mask]))
                mean_k = float(np.mean(k[dark_mask]))
                is_pure_black = mean_c <= 0.06 and mean_m <= 0.06 and mean_y <= 0.06 and mean_k >= 0.85
            else:
                is_pure_black = True
        elif n_comp == 1:
            is_pure_black = True
        else:
            # RGB barcode/QR is not valid CMYK pure black
            is_pure_black = False

        return {
            "page": int(el["id"].split("_")[0][1:]),
            "kind": kind,
            "source": "raster",
            "element_ids": [el["id"]],
            "xref": xref,
            "bbox_pt": el["bbox_pt"],
            "is_pure_black": is_pure_black,
            "is_overprint": bool(el.get("overprint_fill")),
            "effective_dpi": float(el.get("effective_dpi") or 0.0),
            "colorspace": el.get("colorspace") or cs_name or "Image",
        }
    except Exception:
        return None
    finally:
        pm = None


def detect_page_barcodes(doc: fitz.Document, page_num: int) -> List[Dict[str, Any]]:
    """
    Detect vector and raster 1D barcodes and 2D QR codes on `page_num`.
    """
    from engine.pdf_object_editor import _extract_editable_page_objects_internal

    extracted = _extract_editable_page_objects_internal(doc, page_num=page_num, max_objects=4000)
    internal_els = extracted["_internal_elements"]
    detected: List[Dict[str, Any]] = []

    # 1. Inspect individual vector bars/modules AND compound paths containing `_re_rects`
    single_rect_items: List[Dict[str, Any]] = []
    used_vec_ids: set = set()

    for el in internal_els:
        if el.get("type") != "vector" or el.get("has_clip"):
            continue
        is_black = _is_raw_color_pure_black(el.get("_raw_fill") if el.get("paint_kind") != "stroke" else el.get("_raw_stroke"))
        is_op = bool(el.get("overprint_fill") if el.get("paint_kind") != "stroke" else el.get("overprint_stroke"))
        re_rects = el.get("_re_rects") or []

        if len(re_rects) >= 15:
            # Compound vector path: inspect sub-rectangles inside this single vector element
            sub_items = [
                {
                    "bbox": rb,
                    "el_id": el["id"],
                    "is_pure_black": is_black,
                    "is_overprint": is_op,
                }
                for rb in re_rects
            ]
            v_clusters = _cluster_rects_axis(sub_items, True) or _cluster_rects_axis(sub_items, False)
            q_clusters = _cluster_qr_squares(sub_items) if not v_clusters else []
            for cl_kind, cl_list in (("barcode_1d", v_clusters), ("qr_2d", q_clusters)):
                for cl in cl_list:
                    bx0 = min(r["bbox"][0] for r in cl)
                    by0 = min(r["bbox"][1] for r in cl)
                    bx1 = max(r["bbox"][2] for r in cl)
                    by1 = max(r["bbox"][3] for r in cl)
                    used_vec_ids.add(el["id"])
                    detected.append({
                        "page": page_num,
                        "kind": cl_kind,
                        "source": "vector",
                        "element_ids": [el["id"]],
                        "xref": 0,
                        "bbox_pt": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
                        "is_pure_black": is_black,
                        "is_overprint": is_op,
                        "effective_dpi": None,
                        "colorspace": (el.get("fill") or el.get("stroke") or {}).get("mode", "CMYK"),
                    })
            continue

        if el.get("paint_kind") != "stroke":
            single_rect_items.append({
                "bbox": el["bbox_pt"],
                "el_id": el["id"],
                "is_pure_black": is_black,
                "is_overprint": is_op,
                "cs": (el.get("fill") or {}).get("mode", "Other"),
            })

    # Group separate bar elements
    for vbars in (_cluster_rects_axis(single_rect_items, True) + _cluster_rects_axis(single_rect_items, False)):
        eids = list(dict.fromkeys(r["el_id"] for r in vbars))
        if any(eid in used_vec_ids for eid in eids):
            continue
        used_vec_ids.update(eids)
        bx0 = min(r["bbox"][0] for r in vbars)
        by0 = min(r["bbox"][1] for r in vbars)
        bx1 = max(r["bbox"][2] for r in vbars)
        by1 = max(r["bbox"][3] for r in vbars)
        detected.append({
            "page": page_num,
            "kind": "barcode_1d",
            "source": "vector",
            "element_ids": eids,
            "xref": 0,
            "bbox_pt": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
            "is_pure_black": all(r["is_pure_black"] for r in vbars),
            "is_overprint": all(r["is_overprint"] for r in vbars),
            "effective_dpi": None,
            "colorspace": vbars[0]["cs"],
        })

    rem_items = [it for it in single_rect_items if it["el_id"] not in used_vec_ids]
    for qmod in _cluster_qr_squares(rem_items):
        eids = list(dict.fromkeys(r["el_id"] for r in qmod))
        used_vec_ids.update(eids)
        bx0 = min(r["bbox"][0] for r in qmod)
        by0 = min(r["bbox"][1] for r in qmod)
        bx1 = max(r["bbox"][2] for r in qmod)
        by1 = max(r["bbox"][3] for r in qmod)
        detected.append({
            "page": page_num,
            "kind": "qr_2d",
            "source": "vector",
            "element_ids": eids,
            "xref": 0,
            "bbox_pt": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
            "is_pure_black": all(r["is_pure_black"] for r in qmod),
            "is_overprint": all(r["is_overprint"] for r in qmod),
            "effective_dpi": None,
            "colorspace": qmod[0]["cs"],
        })

    # 2. Inspect raster images
    seen_xrefs: set = set()
    for el in internal_els:
        if el.get("type") != "image" or not el.get("xref"):
            continue
        xr = int(el["xref"])
        if xr in seen_xrefs:
            continue
        bc = _analyze_raster_barcode(doc, el)
        if bc:
            seen_xrefs.add(xr)
            detected.append(bc)

    return detected


def fix_document_barcodes_pure_black(doc: fitz.Document) -> Dict[str, Any]:
    """
    Convert all detected vector & raster 1D barcodes and QR codes in `doc`
    to pure 100% Black (0/0/0/100 K) and enable overprint on vector bars/modules.
    """
    from engine.pdf_object_editor import _apply_color_edits_to_doc

    fixed_vector = 0
    fixed_raster = 0
    pages_touched = 0
    fixed_xrefs: set = set()

    for pno in range(1, doc.page_count + 1):
        barcodes = detect_page_barcodes(doc, pno)
        if not barcodes:
            continue
        vec_ids_to_fix: List[str] = []
        touched_here = False

        for bc in barcodes:
            if bc["source"] == "vector":
                if not bc["is_pure_black"] or not bc["is_overprint"]:
                    vec_ids_to_fix.extend(bc["element_ids"])
                    fixed_vector += 1
                    touched_here = True
            elif bc["source"] == "raster":
                xref = int(bc.get("xref") or 0)
                if xref > 0 and not bc["is_pure_black"] and xref not in fixed_xrefs:
                    pm = None
                    try:
                        pm = fitz.Pixmap(doc, xref)
                        n_comp = pm.n - (1 if pm.alpha else 0)
                        raw = np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width, pm.n)
                        if n_comp >= 3:
                            gray = (
                                raw[:, :, 0].astype(np.float32) * 0.299
                                + raw[:, :, 1].astype(np.float32) * 0.587
                                + raw[:, :, 2].astype(np.float32) * 0.114
                            )
                        else:
                            gray = raw[:, :, 0].astype(np.float32)
                        k_chan = np.clip(255.0 - gray, 0.0, 255.0).astype(np.uint8)
                        zeros = np.zeros_like(k_chan)
                        cmyk_arr = np.stack([zeros, zeros, zeros, k_chan], axis=2)
                        compressed = zlib.compress(cmyk_arr.tobytes(), level=6)
                        doc.update_stream(xref, compressed, compress=False)
                        doc.xref_set_key(xref, "ColorSpace", "/DeviceCMYK")
                        doc.xref_set_key(xref, "Filter", "/FlateDecode")
                        doc.xref_set_key(xref, "Decode", "null")
                        doc.xref_set_key(xref, "DecodeParms", "null")
                        doc.xref_set_key(xref, "BitsPerComponent", "8")
                        doc.xref_set_key(xref, "Width", str(pm.width))
                        doc.xref_set_key(xref, "Height", str(pm.height))
                        fixed_xrefs.add(xref)
                        fixed_raster += 1
                        touched_here = True
                    finally:
                        pm = None

        if vec_ids_to_fix:
            dedup_ids = list(dict.fromkeys(vec_ids_to_fix))
            _apply_color_edits_to_doc(
                doc,
                page_num=pno,
                element_ids=dedup_ids,
                color_spec={
                    "target": "both",
                    "change_color": True,
                    "mode": "CMYK",
                    "cmyk": [0, 0, 0, 100],
                    "overprint_mode": "overprint",
                },
            )
        if touched_here:
            pages_touched += 1

    return {
        "fixed_vector_barcodes": fixed_vector,
        "fixed_raster_barcodes": fixed_raster,
        "pages_touched": pages_touched,
    }
