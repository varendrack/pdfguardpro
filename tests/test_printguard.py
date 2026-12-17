"""
Automated end-to-end tests for PrintGuard Pro prepress engine, Action Lists,
annotated reports, inspector rendering, edge cases (rotation, SMask, OCG,
color fidelity, crop-mark preservation, CORS origin guard), PIN hardware-bound
activation, and Flask API.
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import fitz
import numpy as np
import pymupdf
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from unittest.mock import patch

from engine import __version__, color_profiles
from engine.action_lists import BUILTIN_ACTION_LISTS, run_action_list
from engine.hotfolder import HotfolderManager
from engine.hotfolder_icons import (
    DESKTOP_INPUT_NAME,
    DESKTOP_OUTPUT_NAME,
    generate_folder_icon_png,
    setup_hotfolder_desktop,
)
from engine.inspector_editor import render_page_png, update_page_boxes_mm
from engine.pdf_analyzer import analyze_pdf
from engine.pdf_object_editor import (
    delete_page_elements,
    edit_page_elements_color,
    extract_editable_page_objects,
    register_resource,
)
from engine.pin_auth import PinAuthManager, save_pin_config
from engine.preflight_profiles import BUILTIN_PROFILES
from engine.report_generator import create_annotated_pdf, create_html_report
from engine.updater import UpdateManager, is_newer_version, is_trusted_github_url, parse_version
import server


def _create_defective_pdf(path: Path) -> Path:
    """Create an A4 PDF with intentional prepress defects for verification."""
    doc = fitz.open()
    page = doc.new_page(width=595.28, height=841.89)

    img = Image.new("RGB", (200, 200), (220, 40, 60))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    page.insert_image(fitz.Rect(0, 0, 200, 200), stream=buf.getvalue())

    page.draw_rect(fitz.Rect(0, 220, 300, 350), color=(0.1, 0.2, 0.9), width=0.1)
    page.insert_text((40, 400), "Texte noir RVB 10pt test", fontsize=10, color=(0.02, 0.02, 0.02))
    page.insert_text((40, 430), "Titre couleur RVB", fontsize=16, color=(0.9, 0.1, 0.1))

    doc.save(str(path))
    doc.close()
    return path


class TestPrintGuardPro(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp_dir.name)
        self.sample_pdf = _create_defective_pdf(self.work / "flyer_defective.pdf")

        # Configure an isolated temporary PinAuthManager unlocked for API tests
        self._orig_auth = server.AUTH
        self._orig_hotfolder = server.HOTFOLDER
        self._orig_updater = server.UPDATER
        self.pin_cfg = self.work / "pin_config.json"
        self.act_file = self.work / "activation.json"
        save_pin_config(self.pin_cfg, "123456")
        server.AUTH = PinAuthManager(self.pin_cfg, self.act_file, machine_uuid_fn=lambda: "TEST-MAC-UUID-001")
        server.AUTH.unlock("123456")
        server.HOTFOLDER = HotfolderManager(
            root_dir=self.work / "hotfolder",
            profiles_dir=self.work / "profiles",
            actions_dir=self.work / "actions",
            desktop_dir=self.work / "desktop",
            auth_check_fn=lambda: server.AUTH.is_activated(),
            notify_fn=lambda *args: None,
        )
        server.UPDATER = UpdateManager(
            current_version="1.1.0",
            github_repo="varendrack/pdfguardpro",
            cache_path=self.work / "update_cache.json",
            downloads_dir=self.work / "updates",
            fetch_json_fn=lambda url, timeout=8: (404, {}),
        )

    def tearDown(self) -> None:
        server.HOTFOLDER.stop()
        server.UPDATER = self._orig_updater
        server.HOTFOLDER = self._orig_hotfolder
        server.AUTH = self._orig_auth
        self.tmp_dir.cleanup()

    def test_preflight_detects_defects(self) -> None:
        analysis = analyze_pdf(self.sample_pdf, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertEqual(analysis["status"], "FAILED")
        codes = {i["code"] for i in analysis["issues"]}
        self.assertIn("MISSING_TRIMBOX", codes)
        self.assertIn("LOW_DPI_CRITICAL", codes)
        self.assertIn("RGB_IMAGE", codes)
        self.assertIn("HAIRLINE_STROKE", codes)
        self.assertIn("RGB_TEXT_OR_VECTOR", codes)
        self.assertEqual(len(analysis["pages"]), 1)
        self.assertGreater(len(analysis["pages"][0]["objects"]), 0)

    def test_action_list_prepare_offset_fixes_boxes_bleed_and_cmyk(self) -> None:
        steps = BUILTIN_ACTION_LISTS["prepare_offset_print"]["steps"]
        fixed_path = self.work / "flyer_fixed.pdf"
        res = run_action_list(self.sample_pdf, steps=steps, output_path=fixed_path)
        self.assertTrue(fixed_path.exists())
        self.assertEqual(res["steps_executed"], len(steps))

        post = analyze_pdf(fixed_path, BUILTIN_PROFILES["offset_cmyk_300"])
        page0 = post["pages"][0]
        self.assertTrue(page0["boxes_declared"]["TrimBox"])
        self.assertTrue(page0["boxes_declared"]["BleedBox"])
        self.assertGreaterEqual(page0["bleed_margins_mm"]["left"], 2.9)
        self.assertGreaterEqual(page0["bleed_margins_mm"]["right"], 2.9)

        codes_after = {i["code"] for i in post["issues"]}
        self.assertNotIn("MISSING_TRIMBOX", codes_after)
        self.assertNotIn("INSUFFICIENT_BLEEDBOX", codes_after)
        self.assertNotIn("RGB_IMAGE", codes_after)
        self.assertNotIn("RGB_TEXT_OR_VECTOR", codes_after)

    def test_prepare_offset_preserves_existing_bleed_and_crop_marks(self) -> None:
        print_pdf = self.work / "print_with_marks.pdf"
        doc = fitz.open()
        p = doc.new_page(width=468, height=642)
        p.set_trimbox(fitz.Rect(24, 24, 444, 618))
        p.set_bleedbox(fitz.Rect(9.8, 9.8, 458.2, 632.2))
        p.draw_line(fitz.Point(0, 24), fitz.Point(9, 24), color=(0, 0, 0), width=0.5)
        p.draw_line(fitz.Point(24, 0), fitz.Point(24, 9), color=(0, 0, 0), width=0.5)
        p.draw_line(fitz.Point(459, 618), fitz.Point(468, 618), color=(0, 0, 0), width=0.5)
        p.draw_rect(fitz.Rect(40, 40, 200, 200), fill=(0.1, 0.5, 0.8))
        doc.save(str(print_pdf))
        doc.close()

        fixed = self.work / "print_with_marks_fixed.pdf"
        run_action_list(
            print_pdf,
            steps=BUILTIN_ACTION_LISTS["prepare_offset_print"]["steps"],
            output_path=fixed,
        )
        d_out = fitz.open(str(fixed))
        p_out = d_out[0]
        self.assertAlmostEqual(p_out.mediabox.width, 468.0, delta=0.1)
        self.assertAlmostEqual(p_out.mediabox.height, 642.0, delta=0.1)
        self.assertAlmostEqual(p_out.trimbox.width, 420.0, delta=0.1)
        self.assertAlmostEqual(p_out.bleedbox.x0, 9.8, delta=0.2)
        outer_marks = [
            d for d in p_out.get_drawings()
            if d["rect"].x0 < 9.5 or d["rect"].y0 < 9.5 or d["rect"].x1 > 458.5
        ]
        self.assertGreaterEqual(len(outer_marks), 3)
        d_out.close()

    def test_prepare_offset_keeps_crop_marks_when_bleedbox_missing(self) -> None:
        no_bleed_pdf = self.work / "marks_no_bleedbox.pdf"
        doc = fitz.open()
        p = doc.new_page(width=468, height=642)
        p.set_trimbox(fitz.Rect(24, 24, 444, 618))
        p.draw_line(fitz.Point(0, 24), fitz.Point(12, 24), color=(0, 0, 0), width=0.5)
        p.draw_line(fitz.Point(24, 0), fitz.Point(24, 12), color=(0, 0, 0), width=0.5)
        p.draw_rect(fitz.Rect(24, 24, 444, 618), fill=(0.05, 0.6, 0.5))
        doc.save(str(no_bleed_pdf))
        doc.close()

        fixed = self.work / "marks_no_bleedbox_fixed.pdf"
        run_action_list(
            no_bleed_pdf,
            steps=BUILTIN_ACTION_LISTS["prepare_offset_print"]["steps"],
            output_path=fixed,
        )
        d_out = fitz.open(str(fixed))
        p_out = d_out[0]
        self.assertGreaterEqual(p_out.mediabox.width, 468.0)
        self.assertGreaterEqual(p_out.mediabox.height, 642.0)
        post = analyze_pdf(fixed, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertGreaterEqual(post["pages"][0]["bleed_margins_mm"]["left"], 2.9)
        outer_marks = [
            d for d in p_out.get_drawings()
            if d["rect"].x0 < 14.0 or d["rect"].y0 < 14.0
        ]
        self.assertGreaterEqual(len(outer_marks), 2)
        d_out.close()

    def test_annotated_pdf_and_html_report(self) -> None:
        analysis = analyze_pdf(self.sample_pdf, BUILTIN_PROFILES["offset_cmyk_300"])
        ann_pdf = create_annotated_pdf(self.sample_pdf, analysis, self.work / "ann.pdf")
        self.assertTrue(ann_pdf.exists())
        doc = fitz.open(str(ann_pdf))
        annots = list(doc[0].annots() or [])
        self.assertGreater(len(annots), 0)
        self.assertTrue(str(annots[0].info.get("title", "")).startswith("PrintGuard Pro"))
        doc.close()

        html_out = create_html_report(analysis, self.work / "report.html")
        self.assertTrue(html_out.exists())
        self.assertIn("PrintGuard Pro", html_out.read_text(encoding="utf-8"))

    def test_inspector_render_and_rotated_box_edit(self) -> None:
        rot_pdf = self.work / "rotated90.pdf"
        doc = fitz.open()
        p = doc.new_page(width=620, height=867)
        p.set_trimbox(fitz.Rect(20, 20, 600, 847))
        p.set_bleedbox(fitz.Rect(10, 10, 610, 857))
        p.set_rotation(90)
        p.draw_rect(fitz.Rect(40, 40, 200, 140), color=(0, 0, 1), width=1.0)
        doc.save(str(rot_pdf))
        doc.close()

        analysis = analyze_pdf(rot_pdf, BUILTIN_PROFILES["offset_cmyk_300"])
        p0 = analysis["pages"][0]
        self.assertEqual(p0["display_rect_pt"], [0.0, 0.0, 867.0, 620.0])
        self.assertGreater(p0["boxes_mm"]["TrimBox"]["width_mm"], p0["boxes_mm"]["TrimBox"]["height_mm"])

        png = render_page_png(rot_pdf, page_num=1, dpi=96, tac_overlay=True)
        self.assertTrue(png.startswith(b"\x89PNG"))

        edited = update_page_boxes_mm(
            rot_pdf,
            page_num=1,
            trim_mm={"x0": 5, "y0": 5, "width_mm": 250, "height_mm": 180},
            bleed_margin_mm=3.0,
            output_path=self.work / "rot_edited.pdf",
        )
        post = analyze_pdf(edited, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertAlmostEqual(post["pages"][0]["boxes_mm"]["TrimBox"]["width_mm"], 250.0, delta=0.5)

    def test_smask_preserved_on_cmyk_and_downsample(self) -> None:
        alpha_pdf = self.work / "alpha_logo.pdf"
        rgba = Image.new("RGBA", (800, 800), (220, 40, 60, 128))
        buf = io.BytesIO()
        rgba.save(buf, format="PNG")
        doc = fitz.open()
        p = doc.new_page(width=200, height=200)
        p.insert_image(fitz.Rect(20, 20, 120, 120), stream=buf.getvalue())
        doc.save(str(alpha_pdf))
        doc.close()

        out_pdf = self.work / "alpha_cmyk_downsampled.pdf"
        run_action_list(
            alpha_pdf,
            steps=[
                {"action": "convert_rgb_to_cmyk", "params": {"convert_images": True, "convert_vectors": True}},
                {"action": "downsample_images", "params": {"target_dpi": 300, "trigger_dpi": 350}},
            ],
            output_path=out_pdf,
        )
        d2 = fitz.open(str(out_pdf))
        info = d2[0].get_image_info(xrefs=True)[0]
        self.assertIn("CMYK", info["cs-name"].upper())
        self.assertTrue(info["has-mask"])
        pix = d2[0].get_pixmap(alpha=True)
        self.assertLess(pix.pixel(70, 70)[3], 180)
        d2.close()

    def test_hidden_ocg_removal_and_cmyk_maroon_safety(self) -> None:
        ocg_pdf = self.work / "ocg_and_color.pdf"
        doc = fitz.open()
        oc_hidden = doc.add_ocg("GuideHidden", on=False)
        p = doc.new_page(width=300, height=300)
        p.draw_rect(fitz.Rect(10, 10, 80, 80), color=(1, 0, 0), oc=oc_hidden)
        doc.save(str(ocg_pdf))
        doc.close()

        d2 = fitz.open(str(ocg_pdf))
        c_xref = d2[0].get_contents()[0]
        raw = d2.xref_stream(c_xref).decode("latin1")
        raw += "\n0.55 0.9 0.9 0.6 k\n0.7 0.68 0.68 0.9 k\n"
        d2.update_stream(c_xref, raw.encode("latin1"))
        ocg_pdf2 = self.work / "ocg_and_color_v2.pdf"
        d2.save(str(ocg_pdf2))
        d2.close()

        out_pdf = self.work / "ocg_cleaned.pdf"
        run_action_list(
            ocg_pdf2,
            steps=[
                {"action": "remove_hidden_layers", "params": {}},
                {"action": "enforce_black_text", "params": {"threshold": 0.15}},
            ],
            output_path=out_pdf,
        )
        d3 = fitz.open(str(out_pdf))
        self.assertEqual(d3.get_ocgs(), {})
        cleaned_stream = d3[0].read_contents().decode("latin1")
        self.assertNotIn("/OC /MC0 BDC", cleaned_stream)
        self.assertIn("0.55 0.9 0.9 0.6 k", cleaned_stream)
        self.assertIn("0 0 0 1 k", cleaned_stream)
        d3.close()

    def test_cmyk_text_not_falsely_flagged_as_rgb(self) -> None:
        mixed_pdf = self.work / "mixed_cmyk_text_rgb_img.pdf"
        doc = fitz.open()
        p = doc.new_page(width=300, height=300)
        img = Image.new("RGB", (300, 300), (10, 120, 200))
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        p.insert_image(fitz.Rect(10, 10, 80, 80), stream=buf.getvalue())
        doc.save(str(mixed_pdf))
        doc.close()

        d2 = fitz.open(str(mixed_pdf))
        p2 = d2[0]
        p2.insert_text((20, 150), "Cyan CMJN", fontsize=12)
        c_xref = p2.get_contents()[-1]
        s = d2.xref_stream(c_xref).decode("latin1").replace("0 g", "1 0 0 0 k")
        d2.update_stream(c_xref, s.encode("latin1"))
        mixed_pdf2 = self.work / "mixed_cmyk_text_rgb_img_v2.pdf"
        d2.save(str(mixed_pdf2))
        d2.close()

        analysis = analyze_pdf(mixed_pdf2, BUILTIN_PROFILES["offset_cmyk_300"])
        codes = [i["code"] for i in analysis["issues"]]
        self.assertIn("RGB_IMAGE", codes)
        self.assertNotIn("RGB_TEXT_OR_VECTOR", codes)

    def test_clamp_tac_and_flatten(self) -> None:
        high_tac_pdf = self.work / "high_tac.pdf"
        cmyk_img = Image.new("CMYK", (120, 120), (255, 255, 255, 255))
        buf = io.BytesIO()
        cmyk_img.save(buf, format="JPEG", quality=95)
        doc = fitz.open()
        p = doc.new_page(width=300, height=300)
        p.insert_image(fitz.Rect(20, 20, 140, 140), stream=buf.getvalue())
        doc.save(str(high_tac_pdf))
        doc.close()

        pre = analyze_pdf(high_tac_pdf, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertGreater(pre["pages"][0]["tac"]["max_tac_percent"], 320.0)

        clamped_pdf = self.work / "clamped.pdf"
        run_action_list(
            high_tac_pdf,
            steps=[{"action": "clamp_tac", "params": {"max_tac": 280.0}}],
            output_path=clamped_pdf,
        )
        post = analyze_pdf(clamped_pdf, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertLessEqual(post["pages"][0]["tac"]["max_tac_percent"], 295.0)

        flat_pdf = self.work / "flat.pdf"
        run_action_list(
            high_tac_pdf,
            steps=[{"action": "flatten_transparencies", "params": {"dpi": 150}}],
            output_path=flat_pdf,
        )
        self.assertTrue(flat_pdf.exists())

        res_same = run_action_list(
            flat_pdf,
            steps=[{"action": "set_page_boxes", "params": {"bleed_mm": 3.0, "margin_mm": 5.0}}],
            output_path=flat_pdf,
        )
        self.assertEqual(res_same["steps_executed"], 1)

    def test_flask_api_and_origin_security(self) -> None:
        client = server.app.test_client()
        r_health = client.get("/api/health")
        self.assertEqual(r_health.status_code, 200)
        self.assertEqual(r_health.get_json()["app_name"], "PrintGuard Pro")
        self.assertEqual(
            client.get("/api/health", headers={"Origin": "https://evil.example"}).status_code,
            403,
        )
        self.assertEqual(
            client.get("/api/health", headers={"Origin": "http://127.0.0.1:47821"}).status_code,
            200,
        )
        self.assertEqual(client.get("/api/profiles").status_code, 200)
        self.assertEqual(client.get("/api/action-lists").status_code, 200)

        r_ana = client.post(
            "/api/analyze",
            json={"path": str(self.sample_pdf), "profile_id": "offset_cmyk_300"},
        )
        self.assertEqual(r_ana.status_code, 200)
        self.assertEqual(r_ana.get_json()["status"], "FAILED")

        r_img = client.get(f"/api/page-image?path={self.sample_pdf}&page=1&dpi=72&tac=1")
        self.assertEqual(r_img.status_code, 200)
        self.assertEqual(r_img.mimetype, "image/png")

        r_fix = client.post(
            "/api/run-action-list",
            json={
                "path": str(self.sample_pdf),
                "action_list_id": "convert_to_cmyk_and_pure_k",
                "output_path": str(self.work / "api_fixed.pdf"),
            },
        )
        self.assertEqual(r_fix.status_code, 200)
        self.assertTrue(Path(r_fix.get_json()["output_path"]).exists())

    def test_upload_state_isolation_acrobat_sync_and_page_objects(self) -> None:
        client = server.app.test_client()
        orig_uploads = server.UPLOADS_DIR
        server.UPLOADS_DIR = self.work / "uploads"
        try:
            client.post("/api/analyze", json={"path": str(self.sample_pdf), "profile_id": "offset_cmyk_300"})
            sync_before = client.get("/api/health").get_json()["acrobat_sync_ts"]

            doc12 = fitz.open()
            for idx in range(12):
                p = doc12.new_page(width=200, height=200)
                p.insert_text((20, 40), f"Page {idx + 1}")
            pdf12 = self.work / "multi12.pdf"
            doc12.save(str(pdf12))
            doc12.close()

            with open(pdf12, "rb") as fh:
                r_up = client.post("/api/upload-pdf", data={"file": (fh, "multi12.pdf")})
            self.assertEqual(r_up.status_code, 200)
            st_after_up = client.get("/api/state").get_json()
            self.assertIsNone(st_after_up["last_analysis"])
            self.assertEqual(st_after_up["acrobat_sync_ts"], sync_before)

            ana12 = client.post(
                "/api/analyze",
                json={"path": r_up.get_json()["path"], "profile_id": "offset_cmyk_300"},
            ).get_json()
            self.assertFalse(ana12["pages"][0]["objects_deferred"])
            self.assertTrue(ana12["pages"][11]["objects_deferred"])
            self.assertEqual(ana12["pages"][11]["objects"], [])

            r_objs = client.get(f"/api/page-objects?path={r_up.get_json()['path']}&page=12")
            self.assertEqual(r_objs.status_code, 200)
            self.assertGreater(len(r_objs.get_json()["objects"]), 0)

            r_unreadable = client.post(
                "/api/acrobat/sync",
                json={"path": str(self.work / "nonexistent_tcc.pdf"), "action": "open_studio", "open_browser": False},
            )
            self.assertEqual(r_unreadable.status_code, 200)
            self.assertTrue(r_unreadable.get_json()["needs_copy"])

            r_sync = client.post(
                "/api/acrobat/sync",
                json={"path": str(pdf12), "action": "open_studio", "current_page": 3, "open_browser": False},
            )
            self.assertEqual(r_sync.status_code, 200)
            self.assertTrue(r_sync.get_json()["queued"])
            st_after_sync = client.get("/api/state").get_json()
            self.assertGreater(st_after_sync["acrobat_sync_ts"], sync_before)
            self.assertEqual(st_after_sync["acrobat_page"], 3)
            self.assertIsNone(st_after_sync["last_analysis"])

            raw_pdf_bytes = self.sample_pdf.read_bytes()
            r_up_bin = client.post(
                "/api/acrobat/upload?filename=streamed_doc.pdf&action=open_studio&open_browser=0&current_page=2",
                data=raw_pdf_bytes,
                content_type="application/pdf",
            )
            self.assertEqual(r_up_bin.status_code, 200)
            up_bin_json = r_up_bin.get_json()
            self.assertTrue(up_bin_json["queued"])
            self.assertTrue(Path(up_bin_json["path"]).exists())
            st_after_bin = client.get("/api/state").get_json()
            self.assertEqual(st_after_bin["acrobat_page"], 2)
            self.assertGreater(st_after_bin["acrobat_sync_ts"], st_after_sync["acrobat_sync_ts"])

            r_up_ann = client.post(
                "/api/acrobat/upload?filename=streamed_ann.pdf&action=annotate&open_in_acrobat=0",
                data=raw_pdf_bytes,
                content_type="application/pdf",
            )
            self.assertEqual(r_up_ann.status_code, 200)
            ann_json = r_up_ann.get_json()
            self.assertGreater(ann_json["errors"], 0)
            self.assertTrue(Path(ann_json["annotated_path"]).exists())

            r_bad_bin = client.post(
                "/api/acrobat/upload?filename=bad.pdf",
                data=b"not a pdf",
                content_type="application/pdf",
            )
            self.assertEqual(r_bad_bin.status_code, 400)
        finally:
            server.UPLOADS_DIR = orig_uploads

    def test_pin_auth_unconfigured_lockout_hardware_binding_and_relock(self) -> None:
        client = server.app.test_client()

        # 1. Unconfigured PIN blocks /api/analyze with 401 and pin_configured=false
        unconf_cfg = self.work / "missing_pin.json"
        unconf_act = self.work / "missing_act.json"
        server.AUTH = PinAuthManager(unconf_cfg, unconf_act, machine_uuid_fn=lambda: "MAC-A")
        r_unconf = client.post("/api/analyze", json={"path": str(self.sample_pdf)})
        self.assertEqual(r_unconf.status_code, 401)
        self.assertFalse(r_unconf.get_json()["pin_configured"])

        # 2. Configured PIN blocks /api/analyze & /api/acrobat/upload until unlocked
        cfg_b = self.work / "pin_b.json"
        act_b = self.work / "act_b.json"
        save_pin_config(cfg_b, "778899")
        server.AUTH = PinAuthManager(cfg_b, act_b, machine_uuid_fn=lambda: "MAC-A")

        self.assertEqual(client.post("/api/analyze", json={"path": str(self.sample_pdf)}).status_code, 401)
        self.assertEqual(
            client.post(
                "/api/acrobat/upload?filename=test.pdf",
                data=self.sample_pdf.read_bytes(),
                content_type="application/pdf",
            ).status_code,
            401,
        )

        # 3. Wrong PIN fails and triggers cooldown (429) on 5th consecutive failure
        for _ in range(4):
            r_bad = client.post("/api/auth/unlock", json={"pin": "000000"})
            self.assertEqual(r_bad.status_code, 401)
        r_lockout = client.post("/api/auth/unlock", json={"pin": "000000"})
        self.assertEqual(r_lockout.status_code, 429)
        self.assertGreater(r_lockout.get_json()["cooldown_seconds"], 0)

        # 4. Correct PIN unlocks (resetting lockout window for test verification)
        server.AUTH._lockout_until = 0.0
        r_ok = client.post("/api/auth/unlock", json={"pin": "778899"})
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(act_b.exists())
        self.assertEqual(
            client.post("/api/analyze", json={"path": str(self.sample_pdf)}).status_code,
            200,
        )

        # 5. Copying activation.json to another Mac UUID immediately invalidates activation
        other_mac_auth = PinAuthManager(cfg_b, act_b, machine_uuid_fn=lambda: "MAC-B-STOLEN")
        self.assertFalse(other_mac_auth.is_activated())

        # 6. POST /api/auth/lock revokes activation (401 again)
        r_lock = client.post("/api/auth/lock")
        self.assertEqual(r_lock.status_code, 200)
        self.assertEqual(client.post("/api/analyze", json={"path": str(self.sample_pdf)}).status_code, 401)

    def test_progress_callbacks_and_api_progress_endpoint(self) -> None:
        analyze_events = []
        analyze_pdf(
            self.sample_pdf,
            BUILTIN_PROFILES["offset_cmyk_300"],
            progress_cb=analyze_events.append,
        )
        analyze_stages = [e["stage"] for e in analyze_events]
        self.assertEqual(analyze_stages[0], "reading")
        self.assertIn("analyzing", analyze_stages)
        self.assertEqual(analyze_stages[-1], "finalizing")
        analyzing_ev = next(e for e in analyze_events if e["stage"] == "analyzing")
        self.assertEqual(analyzing_ev["page"], 1)
        self.assertEqual(analyzing_ev["total_pages"], 1)

        steps = BUILTIN_ACTION_LISTS["prepare_offset_print"]["steps"]
        fix_events = []
        fixed_out = self.work / "progress_fixed.pdf"
        run_action_list(
            self.sample_pdf,
            steps=steps,
            output_path=fixed_out,
            progress_cb=fix_events.append,
        )
        fix_stages = [e["stage"] for e in fix_events]
        self.assertEqual(fix_stages[0], "opening")
        fixing_events = [e for e in fix_events if e["stage"] == "fixing"]
        self.assertEqual([e["step_index"] for e in fixing_events], list(range(len(steps))))
        self.assertEqual(fix_stages[-2:], ["saving", "saved"])

        client = server.app.test_client()

        r_an = client.post(
            "/api/analyze",
            json={
                "path": str(self.sample_pdf),
                "profile_id": "offset_cmyk_300",
                "job_id": "test-analyze-1",
            },
        )
        self.assertEqual(r_an.status_code, 200)
        r_prog_an = client.get("/api/progress?job_id=test-analyze-1")
        self.assertEqual(r_prog_an.status_code, 200)
        prog_an = r_prog_an.get_json()
        self.assertFalse(prog_an["active"])
        self.assertEqual(prog_an["stage"], "done")
        self.assertEqual(prog_an["percent"], 100)

        r_fix = client.post(
            "/api/run-action-list",
            json={
                "path": str(self.sample_pdf),
                "action_list_id": "prepare_offset_print",
                "output_path": str(self.work / "api_progress_fixed.pdf"),
                "profile_id": "offset_cmyk_300",
                "job_id": "test-fix-1",
            },
        )
        self.assertEqual(r_fix.status_code, 200)
        r_prog_fix = client.get("/api/progress?job_id=test-fix-1")
        self.assertEqual(r_prog_fix.status_code, 200)
        prog_fix = r_prog_fix.get_json()
        self.assertFalse(prog_fix["active"])
        self.assertEqual(prog_fix["stage"], "done")
        self.assertEqual(prog_fix["percent"], 100)

        r_index = client.get("/")
        self.assertEqual(r_index.status_code, 200)
        html = r_index.get_data(as_text=True)
        r_index.close()
        self.assertIn('id="operation-loader"', html)
        self.assertIn('id="page-render-loader"', html)
        self.assertIn('id="tab-hotfolder"', html)

    def test_hotfolder_icons_and_desktop_symlinks(self) -> None:
        icon_in = generate_folder_icon_png("depot", self.work / "depot_icon.png")
        icon_out = generate_folder_icon_png("sortie", self.work / "sortie_icon.png")
        self.assertTrue(icon_in.exists())
        self.assertTrue(icon_out.exists())
        with Image.open(icon_in) as im_in, Image.open(icon_out) as im_out:
            self.assertEqual(im_in.size, (512, 512))
            self.assertEqual(im_out.size, (512, 512))
            self.assertGreater(im_in.getbbox()[2], 100)
            self.assertGreater(im_out.getbbox()[2], 100)

        fake_desktop = self.work / "FakeDesktop"
        fake_desktop.mkdir()
        res = setup_hotfolder_desktop(self.work / "hf_root", desktop_dir=fake_desktop, apply_icons=False)
        self.assertTrue(res["desktop_links_ok"])
        if sys.platform == "win32":
            self.assertTrue((fake_desktop / f"{DESKTOP_INPUT_NAME}.lnk").exists())
            self.assertTrue((fake_desktop / f"{DESKTOP_OUTPUT_NAME}.lnk").exists())
        else:
            link_in = fake_desktop / DESKTOP_INPUT_NAME
            link_out = fake_desktop / DESKTOP_OUTPUT_NAME
            self.assertTrue(link_in.is_symlink())
            self.assertTrue(link_out.is_symlink())
            self.assertEqual(link_in.resolve(), (self.work / "hf_root" / "Depot").resolve())
            self.assertEqual(link_out.resolve(), (self.work / "hf_root" / "Sortie").resolve())

        # Existing real non-symlink folder must never be deleted or overwritten
        fake_desktop_2 = self.work / "FakeDesktop2"
        fake_desktop_2.mkdir()
        existing_real = fake_desktop_2 / DESKTOP_INPUT_NAME
        existing_real.mkdir()
        sentinel = existing_real / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")
        res2 = setup_hotfolder_desktop(self.work / "hf_root2", desktop_dir=fake_desktop_2, apply_icons=False)
        if sys.platform != "win32":
            self.assertFalse(res2["desktop_links_ok"])
        self.assertTrue(sentinel.exists())

    def test_hotfolder_auto_processing_archive_and_error_handling(self) -> None:
        hf = server.HOTFOLDER
        # Ignored metadata files inside Depot
        (hf.input_dir / ".DS_Store").write_bytes(b"junk")
        if sys.platform != "win32":
            (hf.input_dir / "Icon\r").write_bytes(b"icon")
        else:
            (hf.input_dir / "desktop.ini").write_bytes(b"[.ShellClassInfo]\r\n")

        # Copy defective PDF into Depot
        drop1 = hf.input_dir / "brochure.pdf"
        drop1.write_bytes(self.sample_pdf.read_bytes())

        # Locked state must skip processing
        server.AUTH.lock()
        self.assertEqual(hf.scan_once(require_stability=False), [])
        self.assertTrue(drop1.exists())
        server.AUTH.unlock("123456")

        # First stability pass records file without immediate processing
        self.assertEqual(hf.scan_once(require_stability=True), [])
        self.assertTrue(drop1.exists())

        # Second stability pass sees identical size/mtime and processes file
        records = hf.scan_once(require_stability=True)
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertNotEqual(rec["status"], "ERROR")
        out_pdf = Path(rec["output_path"])
        self.assertTrue(out_pdf.exists())
        self.assertEqual(out_pdf.parent.resolve(), hf.output_dir.resolve())
        self.assertEqual(out_pdf.name, "brochure_fixed.pdf")
        self.assertFalse(drop1.exists())
        self.assertTrue(Path(rec["archived_path"]).exists())

        # Re-dropping same filename creates _fixed_2.pdf (no overwrite, no _fixed_fixed)
        drop2 = hf.input_dir / "brochure_fixed.pdf"
        drop2.write_bytes(self.sample_pdf.read_bytes())
        rec2 = hf.scan_once(require_stability=False)[0]
        self.assertEqual(Path(rec2["output_path"]).name, "brochure_fixed_2.pdf")

        # Corrupt PDF goes to Sortie/Erreurs with error report
        bad_pdf = hf.input_dir / "corrupt.pdf"
        bad_pdf.write_bytes(b"NOT_A_PDF_FILE")
        rec_err = hf.scan_once(require_stability=False)[0]
        self.assertEqual(rec_err["status"], "ERROR")
        self.assertFalse(bad_pdf.exists())
        self.assertTrue((hf.errors_dir / "corrupt.pdf").exists())
        self.assertTrue((hf.errors_dir / "corrupt_erreur.txt").exists())

    def test_hotfolder_api_endpoints_and_default_output_routing(self) -> None:
        client = server.app.test_client()

        r_st = client.get("/api/hotfolder/status")
        self.assertEqual(r_st.status_code, 200)
        st_json = r_st.get_json()
        self.assertTrue(st_json["enabled"])
        self.assertEqual(Path(st_json["output_dir"]).resolve(), server.HOTFOLDER.output_dir.resolve())

        r_cfg = client.post(
            "/api/hotfolder/config",
            json={"enabled": False, "generate_html_report": True, "action_list_id": "convert_to_cmyk_and_pure_k"},
        )
        self.assertEqual(r_cfg.status_code, 200)
        cfg_json = r_cfg.get_json()
        self.assertFalse(cfg_json["enabled"])
        self.assertTrue(cfg_json["config"]["generate_html_report"])
        self.assertEqual(cfg_json["config"]["action_list_id"], "convert_to_cmyk_and_pure_k")

        # Default /api/run-action-list without explicit output_path writes into Hotfolder Sortie
        r_fix = client.post(
            "/api/run-action-list",
            json={"path": str(self.sample_pdf), "action_list_id": "convert_to_cmyk_and_pure_k"},
        )
        self.assertEqual(r_fix.status_code, 200)
        fixed_out = Path(r_fix.get_json()["output_path"])
        self.assertTrue(fixed_out.exists())
        self.assertEqual(fixed_out.parent.resolve(), server.HOTFOLDER.output_dir.resolve())

        r_clr = client.post("/api/hotfolder/clear-history")
        self.assertEqual(r_clr.status_code, 200)
        self.assertEqual(client.get("/api/hotfolder/status").get_json()["history"], [])

    def test_semver_comparison_and_update_manager(self) -> None:
        self.assertEqual(parse_version("v1.2.0"), ((1, 2, 0), False))
        self.assertEqual(parse_version("1.2.0-beta.1"), ((1, 2, 0), True))
        self.assertTrue(is_newer_version("1.2.0", "1.1.0"))
        self.assertTrue(is_newer_version("v1.10.0", "1.2.0"))
        self.assertTrue(is_newer_version("1.2.0", "1.2.0-beta.1"))
        self.assertFalse(is_newer_version("v1.1.0", "1.1.0"))
        self.assertFalse(is_newer_version("1.0.9", "1.1.0"))

        self.assertTrue(is_trusted_github_url("https://github.com/varendrack/pdfguardpro/releases/tag/v1.2.0"))
        self.assertTrue(is_trusted_github_url("https://objects.githubusercontent.com/github-production-release-asset-123/file.dmg"))
        self.assertFalse(is_trusted_github_url("http://github.com/varendrack/pdfguardpro/releases/tag/v1.2.0"))
        self.assertFalse(is_trusted_github_url("https://evil.example.com/PrintGuardPro.dmg"))

        calls = {"count": 0, "opened": []}

        def fake_fetch(url: str, timeout: int = 8):
            calls["count"] += 1
            return (
                200,
                {
                    "tag_name": "v1.2.0",
                    "name": "PrintGuard Pro v1.2.0",
                    "body": "Nouveautés prépresse",
                    "html_url": "https://github.com/varendrack/pdfguardpro/releases/tag/v1.2.0",
                    "published_at": "2026-12-10T10:00:00Z",
                    "assets": [
                        {
                            "name": "PrintGuardPro-1.2.0.dmg",
                            "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.2.0/PrintGuardPro-1.2.0.dmg",
                            "size": 123456,
                        }
                    ],
                },
            )

        def fake_download(url: str, dest: Path, timeout: int = 120) -> Path:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"FAKE_DMG")
            return dest

        mgr = UpdateManager(
            current_version="1.1.0",
            github_repo="varendrack/pdfguardpro",
            target_platform="macos",
            cache_path=self.work / "upd_cache.json",
            downloads_dir=self.work / "upd_dl",
            fetch_json_fn=fake_fetch,
            download_file_fn=fake_download,
            open_path_fn=lambda p: calls["opened"].append(p) or True,
        )

        res1 = mgr.check_for_updates(force=False)
        self.assertTrue(res1["ok"])
        self.assertTrue(res1["update_available"])
        self.assertEqual(res1["status"], "update_available")
        self.assertEqual(res1["latest_version"], "1.2.0")
        self.assertFalse(res1["from_cache"])
        self.assertEqual(calls["count"], 1)

        res_cached = mgr.check_for_updates(force=False)
        self.assertTrue(res_cached["from_cache"])
        self.assertEqual(calls["count"], 1)

        res_forced = mgr.check_for_updates(force=True)
        self.assertFalse(res_forced["from_cache"])
        self.assertEqual(calls["count"], 2)

        dl = mgr.download_and_open_dmg(open_after=True)
        self.assertTrue(dl["ok"])
        self.assertTrue(dl["opened"])
        self.assertTrue(Path(dl["dmg_path"]).exists())
        self.assertEqual(len(calls["opened"]), 1)

        # Reject untrusted download URL
        mgr._cache["dmg_download_url"] = "https://evil.example/payload.dmg"
        with self.assertRaises(ValueError):
            mgr.download_and_open_dmg(open_after=False)

        # 404 -> no_release
        mgr_404 = UpdateManager(
            current_version="1.1.0",
            github_repo="varendrack/pdfguardpro",
            fetch_json_fn=lambda u, t=8: (404, {}),
        )
        r404 = mgr_404.check_for_updates(force=True)
        self.assertTrue(r404["ok"])
        self.assertEqual(r404["status"], "no_release")
        self.assertFalse(r404["update_available"])

        # Network exception -> error
        def fail_fetch(u: str, t: int = 8):
            raise RuntimeError("Network down")

        mgr_err = UpdateManager(
            current_version="1.1.0",
            github_repo="varendrack/pdfguardpro",
            fetch_json_fn=fail_fetch,
        )
        rerr = mgr_err.check_for_updates(force=True)
        self.assertFalse(rerr["ok"])
        self.assertEqual(rerr["status"], "error")

    def test_update_api_endpoints(self) -> None:
        client = server.app.test_client()
        r_health = client.get("/api/health").get_json()
        self.assertEqual(r_health["version"], __version__)
        self.assertEqual(r_health["github_repo"], "varendrack/pdfguardpro")

        # Mock update available in server.UPDATER
        server.UPDATER = UpdateManager(
            current_version="1.1.0",
            github_repo="varendrack/pdfguardpro",
            target_platform="macos",
            cache_path=self.work / "srv_upd_cache.json",
            downloads_dir=self.work / "srv_upd_dl",
            fetch_json_fn=lambda u, t=8: (
                200,
                {
                    "tag_name": "v1.3.0",
                    "name": "v1.3.0",
                    "body": "Améliorations",
                    "html_url": "https://github.com/varendrack/pdfguardpro/releases/tag/v1.3.0",
                    "assets": [
                        {
                            "name": "PrintGuardPro-1.3.0.dmg",
                            "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.3.0/PrintGuardPro-1.3.0.dmg",
                        }
                    ],
                },
            ),
            download_file_fn=lambda u, dest, t=120: dest.parent.mkdir(parents=True, exist_ok=True) or dest.write_bytes(b"DMG") and dest,
            open_path_fn=lambda p: True,
        )

        r_chk = client.get("/api/update/check?force=1")
        self.assertEqual(r_chk.status_code, 200)
        self.assertTrue(r_chk.get_json()["update_available"])

        r_dl = client.post("/api/update/download", json={"open_after": False})
        self.assertEqual(r_dl.status_code, 200)
        self.assertTrue(Path(r_dl.get_json()["dmg_path"]).exists())

        # Locked state blocks update endpoints with 401
        server.AUTH.lock()
        self.assertEqual(client.get("/api/update/check").status_code, 401)
        self.assertEqual(client.post("/api/update/download", json={}).status_code, 401)

        # Verify set_pin.command has a clean shebang
        first_line = (ROOT / "set_pin.command").read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(first_line, "#!/bin/zsh")

    def test_prepare_fogra51_coated_fixes_colors_bleed_and_output_intent(self) -> None:
        from engine.pdf_analyzer import page_display_matrix

        steps = BUILTIN_ACTION_LISTS["prepare_fogra51_coated"]["steps"]
        fixed_path = self.work / "flyer_fogra51.pdf"
        res = run_action_list(self.sample_pdf, steps=steps, output_path=fixed_path)
        self.assertTrue(fixed_path.exists())
        self.assertEqual(res["steps_executed"], len(steps))

        post = analyze_pdf(fixed_path, BUILTIN_PROFILES["pdfx_4"])
        self.assertTrue(post["document"]["has_output_intent"])
        self.assertEqual(post["document"]["output_intent"], "FOGRA51")
        codes_after = {i["code"] for i in post["issues"]}
        self.assertNotIn("MISSING_OUTPUT_INTENT", codes_after)
        self.assertNotIn("MISSING_TRIMBOX", codes_after)
        self.assertNotIn("INSUFFICIENT_BLEEDBOX", codes_after)
        self.assertNotIn("RGB_IMAGE", codes_after)
        self.assertNotIn("RGB_TEXT_OR_VECTOR", codes_after)
        self.assertLessEqual(post["pages"][0]["tac"]["max_tac_percent"], 300.5)

        d_out = fitz.open(str(fixed_path))
        p_out = d_out[0]
        bleed_disp = p_out.bleedbox * page_display_matrix(p_out)
        crop_strokes = [
            d for d in p_out.get_drawings()
            if d.get("type") == "s"
            and d.get("width") is not None
            and abs(float(d["width"]) - 0.25) < 0.02
            and not fitz.Rect(d["rect"]).intersects(bleed_disp)
        ]
        self.assertEqual(len(crop_strokes), 8)
        has_reg_sep = any(
            "/Separation /All" in d_out.xref_object(x, compressed=False)
            for x in range(1, d_out.xref_length())
        )
        self.assertTrue(has_reg_sep)
        d_out.close()

    def test_prepare_fogra52_uncoated_produces_distinct_separation_and_caps_tac(self) -> None:
        from engine.pdf_analyzer import page_display_matrix

        # Build a PDF with rich CMYK (>330% TAC) + RGB artwork
        src = self.work / "mix_fogra52.pdf"
        doc = fitz.open()
        p = doc.new_page(width=420, height=595)
        cmyk_dense = Image.new("CMYK", (120, 120), (240, 230, 220, 230))
        buf_c = io.BytesIO()
        cmyk_dense.save(buf_c, format="JPEG", quality=95)
        p.insert_image(fitz.Rect(20, 20, 160, 160), stream=buf_c.getvalue())
        rgb_img = Image.new("RGB", (120, 120), (30, 90, 200))
        buf_r = io.BytesIO()
        rgb_img.save(buf_r, format="JPEG", quality=95)
        p.insert_image(fitz.Rect(180, 20, 320, 160), stream=buf_r.getvalue())
        p.insert_text((20, 220), "Texte offset non couché", fontsize=12, color=(0.05, 0.25, 0.75))
        doc.save(str(src))
        doc.close()

        out_51 = self.work / "out_51.pdf"
        out_52 = self.work / "out_52.pdf"
        run_action_list(src, steps=BUILTIN_ACTION_LISTS["prepare_fogra51_coated"]["steps"], output_path=out_51)
        run_action_list(src, steps=BUILTIN_ACTION_LISTS["prepare_fogra52_uncoated"]["steps"], output_path=out_52)

        post52 = analyze_pdf(out_52, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertTrue(post52["document"]["has_output_intent"])
        self.assertEqual(post52["document"]["output_intent"], "FOGRA52")
        self.assertLessEqual(post52["pages"][0]["tac"]["max_tac_percent"], 300.5)
        codes52 = {i["code"] for i in post52["issues"]}
        self.assertNotIn("RGB_IMAGE", codes52)
        self.assertNotIn("RGB_TEXT_OR_VECTOR", codes52)

        d52 = fitz.open(str(out_52))
        p52 = d52[0]
        bleed52 = p52.bleedbox * page_display_matrix(p52)
        crop52 = [
            d for d in p52.get_drawings()
            if d.get("type") == "s"
            and d.get("width") is not None
            and abs(float(d["width"]) - 0.25) < 0.02
            and not fitz.Rect(d["rect"]).intersects(bleed52)
        ]
        self.assertEqual(len(crop52), 8)
        has_reg_sep_52 = any(
            "/Separation /All" in d52.xref_object(x, compressed=False)
            for x in range(1, d52.xref_length())
        )
        self.assertTrue(has_reg_sep_52)
        d52.close()

        # Verify FOGRA51 vs FOGRA52 produce different CMYK pixel values for the same RGB blue
        c51 = color_profiles.rgb_tuple_to_cmyk(30 / 255.0, 90 / 255.0, 200 / 255.0, profile_id="FOGRA51")
        c52 = color_profiles.rgb_tuple_to_cmyk(30 / 255.0, 90 / 255.0, 200 / 255.0, profile_id="FOGRA52")
        self.assertNotEqual(c51, c52)

    def test_bleed_mirror_eliminates_micro_white_seam_and_fogra_preserves_existing_marks(self) -> None:
        from engine.pdf_analyzer import page_display_matrix

        # Source PDF with opaque white page background and dark blue artwork inset 1.3 pt left & 0.8 pt top
        src = self.work / "micro_white_seam.pdf"
        doc = fitz.open()
        p = doc.new_page(width=240, height=180)
        p.draw_rect(fitz.Rect(0, 0, 240, 180), fill=(1.0, 1.0, 1.0))
        p.draw_rect(fitz.Rect(1.3, 0.8, 240.0, 120.0), fill=(0.15, 0.35, 0.72))
        doc.save(str(src))
        doc.close()

        for list_id in ("prepare_fogra51_coated", "prepare_fogra52_uncoated"):
            out_pdf = self.work / f"seam_{list_id}.pdf"
            run_action_list(src, steps=BUILTIN_ACTION_LISTS[list_id]["steps"], output_path=out_pdf)

            d_out = fitz.open(str(out_pdf))
            p_out = d_out[0]
            trim_d = p_out.trimbox * page_display_matrix(p_out)
            bleed_d = p_out.bleedbox * page_display_matrix(p_out)

            # Check horizontal seam across left bleed -> inside trim (avoiding top/bottom corners)
            clip_left = fitz.Rect(bleed_d.x0 + 0.5, trim_d.y0 + 10.0, trim_d.x0 + 4.0, trim_d.y0 + 60.0)
            pix_l = p_out.get_pixmap(dpi=144, clip=clip_left, alpha=False)
            arr_l = np.frombuffer(pix_l.samples, dtype=np.uint8).reshape(pix_l.h, pix_l.w, 3)
            col_means = arr_l.mean(axis=(0, 2))
            self.assertLess(float(col_means.max()), 220.0, f"White vertical seam detected in {list_id}: {col_means}")

            # Check vertical seam across top bleed -> inside trim
            clip_top = fitz.Rect(trim_d.x0 + 10.0, bleed_d.y0 + 0.5, trim_d.x0 + 100.0, trim_d.y0 + 4.0)
            pix_t = p_out.get_pixmap(dpi=144, clip=clip_top, alpha=False)
            arr_t = np.frombuffer(pix_t.samples, dtype=np.uint8).reshape(pix_t.h, pix_t.w, 3)
            row_means = arr_t.mean(axis=(1, 2))
            self.assertLess(float(row_means.max()), 220.0, f"White horizontal seam detected in {list_id}: {row_means}")

            crop_strokes = [
                d for d in p_out.get_drawings()
                if d.get("type") == "s"
                and d.get("width") is not None
                and abs(float(d["width"]) - 0.25) < 0.02
                and not fitz.Rect(d["rect"]).intersects(bleed_d)
            ]
            self.assertEqual(len(crop_strokes), 8)
            orig_size = (p_out.rect.width, p_out.rect.height)
            d_out.close()

            # Re-running FOGRA51 on a PDF that already has bleed + crop marks must preserve exact 8 marks and MediaBox
            if list_id == "prepare_fogra51_coated":
                out_twice = self.work / "seam_twice.pdf"
                run_action_list(out_pdf, steps=BUILTIN_ACTION_LISTS["prepare_fogra51_coated"]["steps"], output_path=out_twice)
                d2 = fitz.open(str(out_twice))
                p2 = d2[0]
                bleed2 = p2.bleedbox * page_display_matrix(p2)
                self.assertAlmostEqual(p2.rect.width, orig_size[0], delta=0.1)
                self.assertAlmostEqual(p2.rect.height, orig_size[1], delta=0.1)
                crop2 = [
                    d for d in p2.get_drawings()
                    if d.get("type") == "s"
                    and d.get("width") is not None
                    and abs(float(d["width"]) - 0.25) < 0.02
                    and not fitz.Rect(d["rect"]).intersects(bleed2)
                ]
                self.assertEqual(len(crop2), 8)
                d2.close()

    def test_convert_to_icc_profile_fallback_without_icc_files(self) -> None:
        out_fb = self.work / "fallback_52.pdf"
        with patch.object(color_profiles, "find_icc_profile_path", return_value=None):
            color_profiles._cached_icc_rgb_tuple.cache_clear()
            with color_profiles._TRANSFORM_LOCK:
                color_profiles._RGB_TO_CMYK_TRANSFORMS.clear()
            res = run_action_list(
                self.sample_pdf,
                steps=[
                    {"action": "convert_to_icc_profile", "params": {"profile": "FOGRA52", "convert_rgb": True, "convert_cmyk_images": True, "embed_output_intent": True}},
                ],
                output_path=out_fb,
            )
            self.assertEqual(res["steps_executed"], 1)
            self.assertIn("GCR calibré", res["logs"][0]["message"])

        post = analyze_pdf(out_fb, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertTrue(post["document"]["has_output_intent"])
        self.assertEqual(post["document"]["output_intent"], "FOGRA52")
        codes = {i["code"] for i in post["issues"]}
        self.assertNotIn("RGB_IMAGE", codes)
        self.assertNotIn("RGB_TEXT_OR_VECTOR", codes)

    def test_acrobat_sync_fix_fogra51_and_fogra52(self) -> None:
        client = server.app.test_client()
        orig_hotfolder_out = server.HOTFOLDER.output_dir
        try:
            server.HOTFOLDER.output_dir = self.work / "hf_out"
            for action, expected_oi in (("fix_fogra51", "FOGRA51"), ("fix_fogra52", "FOGRA52")):
                r = client.post(
                    "/api/acrobat/sync",
                    json={"path": str(self.sample_pdf), "action": action, "open_in_acrobat": False},
                )
                self.assertEqual(r.status_code, 200)
                data = r.get_json()
                self.assertTrue(data["ok"])
                fixed = Path(data["fixed_path"])
                self.assertTrue(fixed.exists())
                post = analyze_pdf(fixed, BUILTIN_PROFILES["pdfx_4"])
                self.assertEqual(post["document"]["output_intent"], expected_oi)
        finally:
            server.HOTFOLDER.output_dir = orig_hotfolder_out

    def test_acrobat_async_jobs_progress_and_cancel(self) -> None:
        client = server.app.test_client()
        orig_hotfolder_out = server.HOTFOLDER.output_dir
        orig_uploads = server.UPLOADS_DIR
        server.HOTFOLDER.output_dir = self.work / "hf_out_async"
        server.UPLOADS_DIR = self.work / "uploads_async"

        def _poll_until_done(job_id: str, start_seq: int = 0, timeout: float = 15.0) -> dict:
            deadline = time.monotonic() + timeout
            last = {}
            seq = start_seq
            while time.monotonic() < deadline:
                r = client.get(f"/api/acrobat/job/{job_id}?wait=0.3&after_seq={seq}")
                self.assertEqual(r.status_code, 200)
                self.assertIn("no-store", r.headers.get("Cache-Control", ""))
                last = r.get_json()
                self.assertTrue(last["ok"])
                seq = max(seq, int(last.get("seq", 0)))
                if last.get("done"):
                    self.assertGreater(seq, 1)
                    return last
            self.fail(f"Async job {job_id} did not finish within {timeout}s (last={last})")

        try:
            raw_pdf_bytes = self.sample_pdf.read_bytes()

            # 1. Async upload fix_fogra51
            r_up = client.post(
                "/api/acrobat/upload?filename=async_f51.pdf&action=fix_fogra51&async=1&open_in_acrobat=0",
                data=raw_pdf_bytes,
                content_type="application/pdf",
            )
            self.assertEqual(r_up.status_code, 200)
            up_data = r_up.get_json()
            self.assertTrue(up_data["accepted"])
            self.assertTrue(up_data["job_id"])
            self.assertGreaterEqual(up_data["seq"], 1)
            job_f51 = _poll_until_done(up_data["job_id"], start_seq=up_data["seq"])
            self.assertEqual(job_f51["percent"], 100)
            self.assertTrue(job_f51["result"]["ok"])
            fixed_f51 = Path(job_f51["result"]["fixed_path"])
            self.assertTrue(fixed_f51.exists())
            self.assertEqual(
                analyze_pdf(fixed_f51, BUILTIN_PROFILES["pdfx_4"])["document"]["output_intent"],
                "FOGRA51",
            )

            # 2. Async sync fix_fogra52
            r_sync = client.post(
                "/api/acrobat/sync",
                json={
                    "path": str(self.sample_pdf),
                    "action": "fix_fogra52",
                    "async": True,
                    "open_in_acrobat": False,
                },
            )
            self.assertEqual(r_sync.status_code, 200)
            sync_data = r_sync.get_json()
            self.assertTrue(sync_data["accepted"])
            job_f52 = _poll_until_done(sync_data["job_id"])
            self.assertEqual(job_f52["percent"], 100)
            fixed_f52 = Path(job_f52["result"]["fixed_path"])
            self.assertTrue(fixed_f52.exists())
            self.assertEqual(
                analyze_pdf(fixed_f52, BUILTIN_PROFILES["pdfx_4"])["document"]["output_intent"],
                "FOGRA52",
            )

            # 3. Async upload annotate
            r_ann = client.post(
                "/api/acrobat/upload?filename=async_ann.pdf&action=annotate&async=1&open_in_acrobat=0",
                data=raw_pdf_bytes,
                content_type="application/pdf",
            )
            self.assertEqual(r_ann.status_code, 200)
            ann_start = r_ann.get_json()
            self.assertTrue(ann_start["accepted"])
            job_ann = _poll_until_done(ann_start["job_id"])
            self.assertEqual(job_ann["percent"], 100)
            self.assertTrue(Path(job_ann["result"]["annotated_path"]).exists())

            # 4. Cancel endpoint & 404 for unknown job
            r_cancel_start = client.post(
                "/api/acrobat/sync",
                json={
                    "path": str(self.sample_pdf),
                    "action": "fix_fogra51",
                    "async": True,
                    "open_in_acrobat": False,
                },
            )
            self.assertEqual(r_cancel_start.status_code, 200)
            cancel_job_id = r_cancel_start.get_json()["job_id"]
            r_cancel = client.post(f"/api/acrobat/job/{cancel_job_id}/cancel")
            self.assertEqual(r_cancel.status_code, 200)
            self.assertTrue(r_cancel.get_json()["cancelled"])
            job_cancelled = _poll_until_done(cancel_job_id)
            self.assertTrue(job_cancelled["done"])

            r_missing = client.get("/api/acrobat/job/nonexistent_job_id")
            self.assertEqual(r_missing.status_code, 404)
        finally:
            server.HOTFOLDER.output_dir = orig_hotfolder_out
            server.UPLOADS_DIR = orig_uploads

    def _render_overprint_cmyk_sep(self, page: fitz.Page, dpi: int = 144) -> np.ndarray:
        """Render `page` with MuPDF separation simulation (overprint enabled)."""
        scale = dpi / 72.0
        w = max(1, int(round(page.rect.width * scale)))
        h = max(1, int(round(page.rect.height * scale)))
        mat = pymupdf.mupdf.FzMatrix(scale, 0, 0, scale, 0, 0)
        seps = pymupdf.mupdf.fz_new_separations(1)
        cmyk_cs = pymupdf.mupdf.fz_device_cmyk()
        pix = pymupdf.mupdf.fz_new_pixmap(cmyk_cs, w, h, seps, 0)
        pymupdf.mupdf.fz_clear_pixmap_with_value(pix, 0)
        dev = pymupdf.mupdf.fz_new_draw_device(pymupdf.mupdf.FzMatrix(), pix)
        pymupdf.mupdf.fz_run_page(page.this, dev, mat, pymupdf.mupdf.FzCookie())
        pymupdf.mupdf.fz_close_device(dev)
        p_wrap = fitz.Pixmap(pix)
        return np.frombuffer(p_wrap.samples, dtype=np.uint8).reshape(p_wrap.h, p_wrap.w, p_wrap.n)

    def test_black_overprint_indesign_style_and_separation_check(self) -> None:
        # Build an InDesign-style PDF with:
        # - multiple /Contents streams
        # - /GS0 (/OP false /op false /OPM 1) placed AFTER color operator
        # - colored background 0.6 0 0.2 0 k
        # - rich black text + 100% K rectangle/text over the colored background
        # - white block 0 0 0 0 k over the colored background (must stay knockout!)
        # - black stroke 0 0 0 1 K
        src_pdf = self.work / "indesign_overprint.pdf"
        doc = fitz.open()
        page = doc.new_page(width=400, height=400)
        gs_xref = doc.get_new_xref()
        doc.update_object(gs_xref, "<< /Type /ExtGState /OP false /op false /OPM 1 >>")
        res_x = int(doc.xref_get_key(page.xref, "Resources")[1].split()[0])
        doc.xref_set_key(res_x, "ExtGState/GS0", f"{gs_xref} 0 R")

        font_xref = doc.get_new_xref()
        doc.update_object(font_xref, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        doc.xref_set_key(res_x, "Font/F0", f"{font_xref} 0 R")

        c1 = doc.get_new_xref()
        doc.update_object(c1, "<<>>")
        doc.update_stream(
            c1,
            (
                "0.6 0 0.2 0 k\n"
                "40 40 320 320 re f\n"
                "0.76 0.89 0.9 1 k\n"
                "/GS0 gs\n"
                "BT /F0 16 Tf 60 280 Td (Noir quadri sur fond) Tj ET\n"
            ).encode("latin1"),
        )
        c2 = doc.get_new_xref()
        doc.update_object(c2, "<<>>")
        doc.update_stream(
            c2,
            (
                "0 0 0 1 k\n"
                "80 120 80 80 re f\n"
                "0 0 0 0 k\n"
                "220 120 80 80 re f\n"
                "0 0 0 1 K 2 w 60 60 m 340 60 l S\n"
            ).encode("latin1"),
        )
        doc.xref_set_key(page.xref, "Contents", f"[{c1} 0 R {c2} 0 R]")
        doc.save(str(src_pdf))
        doc.close()

        # 1. Verify preflight detects BLACK_TEXT_KNOCKOUT on a 100% K knockout version
        ko_100k = self.work / "ko_100k.pdf"
        run_action_list(
            src_pdf,
            steps=[{"action": "enforce_black_text", "params": {"threshold": 0.15, "overprint_black": False}}],
            output_path=ko_100k,
        )
        pre_ko = analyze_pdf(ko_100k, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertIn("BLACK_TEXT_KNOCKOUT", {i["code"] for i in pre_ko["issues"]})

        # 2. Standalone overprint_black fixes knockout -> PASSED & real separation check
        fixed_op = self.work / "fixed_overprint_only.pdf"
        run_action_list(
            ko_100k,
            steps=[{"action": "overprint_black", "params": {"overprint_fill": True, "overprint_stroke": True}}],
            output_path=fixed_op,
        )
        post_op = analyze_pdf(fixed_op, BUILTIN_PROFILES["offset_cmyk_300"])
        codes_op = {i["code"] for i in post_op["issues"]}
        self.assertNotIn("BLACK_TEXT_KNOCKOUT", codes_op)
        self.assertNotIn("WHITE_OVERPRINT", codes_op)
        self.assertTrue(post_op["pages"][0]["resources"]["has_overprint"])
        self.assertFalse(post_op["pages"][0]["resources"]["white_overprint_suspected"])

        # 3. Full prepare_offset_print (adds bleed -> Form XObject + converts rich black -> 100% K + overprint)
        fixed_full = self.work / "fixed_full_offset.pdf"
        run_action_list(
            src_pdf,
            steps=BUILTIN_ACTION_LISTS["prepare_offset_print"]["steps"],
            output_path=fixed_full,
        )
        post_full = analyze_pdf(fixed_full, BUILTIN_PROFILES["offset_cmyk_300"])
        codes_full = {i["code"] for i in post_full["issues"]}
        self.assertNotIn("BLACK_TEXT_KNOCKOUT", codes_full)
        self.assertNotIn("WHITE_OVERPRINT", codes_full)
        self.assertNotIn("DARK_RGB_OR_RICH_BLACK_TEXT", codes_full)
        self.assertNotIn("RGB_TEXT_OR_VECTOR", codes_full)
        self.assertNotIn("INSUFFICIENT_BLEEDBOX", codes_full)
        self.assertNotIn("EXCESSIVE_TAC", codes_full)
        self.assertTrue(post_full["pages"][0]["resources"]["has_overprint"])
        self.assertFalse(post_full["pages"][0]["resources"]["white_overprint_suspected"])

        # Real RIP separation render check on fixed_op (exact coordinates 400x400 @ 72 DPI)
        d_sep = fitz.open(str(fixed_op))
        arr = self._render_overprint_cmyk_sep(d_sep[0], dpi=72)
        d_sep.close()
        # Note: PDF y=0 is bottom; MuPDF image y=0 is top.
        # Background 0.6 0 0.2 0 k at (50, 50) top-left -> y_pdf=350 -> C≈153, Y≈51
        bg_px = arr[50, 50]
        self.assertGreater(int(bg_px[0]), 120)
        self.assertGreater(int(bg_px[2]), 35)
        self.assertEqual(int(bg_px[3]), 0)
        # 100% K rect at PDF x=80..160, y=120..200 -> image y=200..280, x=80..160 -> center (240, 120)
        blk_px = arr[240, 120]
        self.assertGreater(int(blk_px[0]), 120, f"Cyan knocked out under overprint black: {blk_px}")
        self.assertGreater(int(blk_px[2]), 35, f"Yellow knocked out under overprint black: {blk_px}")
        self.assertGreater(int(blk_px[3]), 200)
        # White rect at PDF x=220..300, y=120..200 -> center (240, 260) must remain KNOCKOUT
        wht_px = arr[240, 260]
        self.assertEqual(wht_px[:4].tolist(), [0, 0, 0, 0])

        # Also check prepare_offset_print output has overprint pixels (C>120, Y>35, K>200) in text/rect area
        d_full = fitz.open(str(fixed_full))
        arr_full = self._render_overprint_cmyk_sep(d_full[0], dpi=144)
        d_full.close()
        overprint_pixels = np.count_nonzero(
            (arr_full[:, :, 0] > 120) & (arr_full[:, :, 2] > 35) & (arr_full[:, :, 3] > 200)
        )
        self.assertGreater(overprint_pixels, 100)

    def test_overprint_black_idempotent_and_preserves_spot_overprint(self) -> None:
        src = self.work / "spot_and_black.pdf"
        doc = fitz.open()
        page = doc.new_page(width=300, height=300)
        gs_spot = doc.get_new_xref()
        doc.update_object(gs_spot, "<< /Type /ExtGState /OP true /op true /OPM 1 >>")
        res_x = int(doc.xref_get_key(page.xref, "Resources")[1].split()[0])
        doc.xref_set_key(res_x, "ExtGState/GS_SPOT", f"{gs_spot} 0 R")
        cs_xref = doc.get_new_xref()
        doc.update_object(cs_xref, "[ /Separation /Varnish /DeviceCMYK << /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [0 1 0 0] /N 1 >> ]")
        doc.xref_set_key(res_x, "ColorSpace/CS_VARNISH", f"{cs_xref} 0 R")

        c_xref = doc.get_new_xref()
        doc.update_object(c_xref, "<<>>")
        doc.update_stream(
            c_xref,
            (
                "/GS_SPOT gs\n"
                "/CS_VARNISH cs 1 scn\n"
                "10 10 100 100 re f\n"
                "0 0 0 1 k\n"
                "20 20 50 50 re f\n"
            ).encode("latin1"),
        )
        doc.xref_set_key(page.xref, "Contents", f"{c_xref} 0 R")
        doc.save(str(src))
        doc.close()

        pass1 = self.work / "pass1.pdf"
        pass2 = self.work / "pass2.pdf"
        res1 = run_action_list(src, steps=[{"action": "overprint_black", "params": {}}], output_path=pass1)
        res2 = run_action_list(pass1, steps=[{"action": "overprint_black", "params": {}}], output_path=pass2)

        self.assertIn("0 opérateur(s)", res2["logs"][0]["message"])
        d1 = fitz.open(str(pass1))
        s1 = d1[0].read_contents().decode("latin1")
        d1.close()
        d2 = fitz.open(str(pass2))
        s2 = d2[0].read_contents().decode("latin1")
        d2.close()
        self.assertEqual(s1, s2)
        self.assertIn("/GS_SPOT gs", s1)
        self.assertNotIn("/PG_OP00 gs", s1)

    def test_add_crop_marks_registration_and_bleed_combo(self) -> None:
        from engine.pdf_analyzer import MM_TO_PT, page_display_matrix

        # 1. Business-card PDF with no margins (MediaBox == TrimBox = 240 x 156 pt)
        card_pdf = self.work / "card_no_margin.pdf"
        doc = fitz.open()
        p = doc.new_page(width=240, height=156)
        p.draw_rect(fitz.Rect(0, 0, 240, 156), fill=(0.2, 0.5, 0.8))
        doc.save(str(card_pdf))
        doc.close()

        fixed_card = self.work / "card_bleed_and_marks.pdf"
        res = run_action_list(
            card_pdf,
            steps=BUILTIN_ACTION_LISTS["add_bleed_and_crop_marks"]["steps"],
            output_path=fixed_card,
        )
        self.assertEqual(res["steps_executed"], 2)

        d_out = fitz.open(str(fixed_card))
        p_out = d_out[0]
        trim_disp = p_out.trimbox * page_display_matrix(p_out)
        bleed_disp = p_out.bleedbox * page_display_matrix(p_out)
        self.assertAlmostEqual(trim_disp.width, 240.0, delta=0.2)
        self.assertAlmostEqual(trim_disp.height, 156.0, delta=0.2)
        self.assertGreater(p_out.rect.width, bleed_disp.width + 10.0)
        self.assertGreater(p_out.rect.height, bleed_disp.height + 10.0)

        # Verify 8 crop mark lines strictly outside BleedBox with 0.25 pt stroke
        drawings = p_out.get_drawings()
        crop_strokes = [
            d for d in drawings
            if d.get("type") == "s"
            and d.get("width") is not None
            and abs(float(d["width"]) - 0.25) < 0.02
            and not fitz.Rect(d["rect"]).intersects(bleed_disp)
        ]
        self.assertEqual(len(crop_strokes), 8)

        # Verify /Separation /All registration colorspace exists in PDF xrefs
        has_reg_sep = any(
            "/Separation /All" in d_out.xref_object(x, compressed=False)
            for x in range(1, d_out.xref_length())
        )
        self.assertTrue(has_reg_sep)
        d_out.close()

        post = analyze_pdf(fixed_card, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertGreaterEqual(post["pages"][0]["bleed_margins_mm"]["left"], 2.9)
        codes = {i["code"] for i in post["issues"]}
        self.assertNotIn("HAIRLINE_STROKE", codes)
        self.assertNotIn("EXCESSIVE_TAC", codes)
        self.assertNotIn("SPOT_COLORS_FORBIDDEN", codes)

        # 2. Rotated 90 deg page with sufficient existing margins -> no MediaBox rebuild, exact corner marks
        rot_pdf = self.work / "rot90_margins.pdf"
        doc_r = fitz.open()
        pr = doc_r.new_page(width=400, height=500)
        pr.set_trimbox(fitz.Rect(40, 40, 360, 460))
        pr.set_rotation(90)
        doc_r.save(str(rot_pdf))
        doc_r.close()

        fixed_rot = self.work / "rot90_marks.pdf"
        run_action_list(
            rot_pdf,
            steps=[{
                "action": "add_crop_marks",
                "params": {"offset_mm": 3.0, "length_mm": 5.0, "stroke_pt": 0.25, "margin_mm": 2.0, "registration_color": False},
            }],
            output_path=fixed_rot,
        )
        dr = fitz.open(str(fixed_rot))
        pr_out = dr[0]
        self.assertAlmostEqual(pr_out.rect.width, 500.0, delta=0.1)
        self.assertAlmostEqual(pr_out.rect.height, 400.0, delta=0.1)
        t_disp = pr_out.trimbox * page_display_matrix(pr_out)
        off_pt = 3.0 * MM_TO_PT
        len_pt = 5.0 * MM_TO_PT
        marks = [
            d for d in pr_out.get_drawings()
            if d.get("type") == "s" and d.get("width") is not None and abs(float(d["width"]) - 0.25) < 0.02
        ]
        self.assertEqual(len(marks), 8)
        # Top-left horizontal mark should end at t_disp.x0 - off_pt and start at t_disp.x0 - off_pt - len_pt
        tl_horiz = [
            m for m in marks
            if abs(m["rect"].y0 - t_disp.y0) < 0.5 and abs(m["rect"].x1 - (t_disp.x0 - off_pt)) < 0.5
        ]
        self.assertEqual(len(tl_horiz), 1)
        self.assertAlmostEqual(tl_horiz[0]["rect"].x0, t_disp.x0 - off_pt - len_pt, delta=0.5)
        dr.close()

    def test_standalone_pin_setup_fallback_and_api_endpoints(self) -> None:
        client = server.app.test_client()

        # 1. Fallback PIN config path allows unlocking if primary path is absent
        primary_pin = self.work / "primary_pin.json"
        fallback_pin = self.work / "fallback_pin.json"
        act_path = self.work / "standalone_act.json"
        save_pin_config(fallback_pin, "654321")
        mgr_fb = PinAuthManager(
            primary_pin,
            act_path,
            machine_uuid_fn=lambda: "MAC-STANDALONE-1",
            fallback_pin_config_paths=[fallback_pin],
        )
        self.assertTrue(mgr_fb.is_pin_configured())
        self.assertFalse(mgr_fb.is_activated())
        res_ok = mgr_fb.unlock("654321")
        self.assertTrue(res_ok["ok"])
        self.assertTrue(mgr_fb.is_activated())

        # 2. setup_initial_pin works once on unconfigured manager, rejects invalid lengths, and refuses overwrite (403)
        fresh_pin = self.work / "fresh_pin.json"
        fresh_act = self.work / "fresh_act.json"
        server.AUTH = PinAuthManager(fresh_pin, fresh_act, machine_uuid_fn=lambda: "MAC-STANDALONE-2")

        r_short = client.post("/api/auth/setup-pin", json={"pin": "12"})
        self.assertEqual(r_short.status_code, 400)
        self.assertFalse(server.AUTH.is_pin_configured())

        r_setup = client.post("/api/auth/setup-pin", json={"pin": "987654"})
        self.assertEqual(r_setup.status_code, 200)
        self.assertTrue(r_setup.get_json()["ok"])
        self.assertTrue(r_setup.get_json()["activated"])
        self.assertTrue(fresh_pin.exists())
        self.assertTrue(fresh_act.exists())

        r_repeat = client.post("/api/auth/setup-pin", json={"pin": "111111"})
        self.assertEqual(r_repeat.status_code, 403)

        # 3. /api/health reports standalone + viewer fields
        with patch.object(server, "IS_STANDALONE", True), patch.object(server, "is_acrobat_installed", return_value=False):
            r_health = client.get("/api/health").get_json()
            self.assertTrue(r_health["standalone"])
            self.assertFalse(r_health["acrobat_installed"])
            expected_viewer = "Lecteur PDF Windows" if sys.platform == "win32" else "Aperçu"
            self.assertEqual(r_health["external_viewer_name"], expected_viewer)

        # 4. /api/open-local-pdf & /api/reveal-in-finder
        r_open = client.post("/api/open-local-pdf", json={"path": str(self.sample_pdf)})
        self.assertEqual(r_open.status_code, 200)
        self.assertEqual(r_open.get_json()["path"], str(self.sample_pdf))
        st = client.get("/api/state").get_json()
        self.assertEqual(st["active_pdf"], str(self.sample_pdf))

        bad_txt = self.work / "not_a_pdf.txt"
        bad_txt.write_text("hello", encoding="utf-8")
        self.assertEqual(client.post("/api/open-local-pdf", json={"path": str(bad_txt)}).status_code, 400)

        with patch.object(server.subprocess, "Popen") as mock_popen:
            r_rev = client.post("/api/reveal-in-finder", json={"path": str(self.sample_pdf)})
            self.assertEqual(r_rev.status_code, 200)
            if sys.platform == "win32":
                mock_popen.assert_called_once_with(
                    ["explorer", f"/select,{os.path.normpath(str(self.sample_pdf))}"]
                )
            else:
                mock_popen.assert_called_once_with(["open", "-R", str(self.sample_pdf)])

    def test_open_pdf_external_preview_fallback(self) -> None:
        from engine import platform_utils

        with patch.object(platform_utils.sys, "platform", "darwin"), patch.object(
            server.sys, "platform", "darwin"
        ), patch.object(server, "_find_acrobat_app", return_value=None), patch.object(
            server.subprocess, "Popen"
        ) as mock_popen:
            res = server.open_pdf_external(self.sample_pdf, prefer_acrobat=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["viewer"], "Aperçu")
            mock_popen.assert_called_once_with(["open", "-a", "Preview", str(self.sample_pdf)])

    def test_updater_prefers_standalone_dmg_when_enabled(self) -> None:
        release_payload = (
            200,
            {
                "tag_name": "v1.3.0",
                "name": "v1.3.0",
                "body": "Release notes",
                "html_url": "https://github.com/varendrack/pdfguardpro/releases/tag/v1.3.0",
                "assets": [
                    {
                        "name": "PrintGuardPro-1.3.0.dmg",
                        "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.3.0/PrintGuardPro-1.3.0.dmg",
                    },
                    {
                        "name": "PrintGuardPro-1.3.0-Standalone.dmg",
                        "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.3.0/PrintGuardPro-1.3.0-Standalone.dmg",
                    },
                ],
            },
        )
        upd_acro = UpdateManager(
            current_version="1.2.1",
            github_repo="varendrack/pdfguardpro",
            prefer_standalone=False,
            target_platform="macos",
            fetch_json_fn=lambda u, t=8: release_payload,
        )
        upd_std = UpdateManager(
            current_version="1.2.1",
            github_repo="varendrack/pdfguardpro",
            prefer_standalone=True,
            target_platform="macos",
            fetch_json_fn=lambda u, t=8: release_payload,
        )
        self.assertEqual(upd_acro.check_for_updates(force=True)["dmg_name"], "PrintGuardPro-1.3.0.dmg")
        self.assertEqual(upd_std.check_for_updates(force=True)["dmg_name"], "PrintGuardPro-1.3.0-Standalone.dmg")

    def test_updater_selects_macos_standalone_by_architecture(self) -> None:
        release_payload_arch = (
            200,
            {
                "tag_name": "v1.4.0",
                "name": "v1.4.0",
                "body": "Multi-arch macOS",
                "html_url": "https://github.com/varendrack/pdfguardpro/releases/tag/v1.4.0",
                "assets": [
                    {
                        "name": "PrintGuardPro-1.4.0.dmg",
                        "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.4.0/PrintGuardPro-1.4.0.dmg",
                    },
                    {
                        "name": "PrintGuardPro-1.4.0-Standalone-arm64.dmg",
                        "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.4.0/PrintGuardPro-1.4.0-Standalone-arm64.dmg",
                    },
                    {
                        "name": "PrintGuardPro-1.4.0-Standalone.dmg",
                        "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.4.0/PrintGuardPro-1.4.0-Standalone.dmg",
                    },
                ],
            },
        )
        upd_arm = UpdateManager(
            current_version="1.3.0",
            github_repo="varendrack/pdfguardpro",
            prefer_standalone=True,
            target_platform="macos",
            fetch_json_fn=lambda u, t=8: release_payload_arch,
        )
        with patch("engine.updater.platform.machine", return_value="arm64"):
            self.assertEqual(
                upd_arm.check_for_updates(force=True)["dmg_name"],
                "PrintGuardPro-1.4.0-Standalone-arm64.dmg",
            )
        with patch("engine.updater.platform.machine", return_value="x86_64"):
            self.assertEqual(
                upd_arm.check_for_updates(force=True)["dmg_name"],
                "PrintGuardPro-1.4.0-Standalone.dmg",
            )

    def test_hotfolder_file_lock_prevents_concurrent_watchers(self) -> None:
        hf_root = self.work / "shared_hf"
        hf1 = HotfolderManager(
            root_dir=hf_root,
            profiles_dir=self.work / "p1",
            actions_dir=self.work / "a1",
            desktop_dir=self.work / "d1",
            notify_fn=lambda *args: None,
        )
        hf2 = HotfolderManager(
            root_dir=hf_root,
            profiles_dir=self.work / "p1",
            actions_dir=self.work / "a1",
            desktop_dir=self.work / "d1",
            notify_fn=lambda *args: None,
        )
        try:
            hf1.start()
            hf2.start()
            self.assertTrue(hf1.is_running())
            self.assertTrue(hf2._external_watcher)
            st2 = hf2.get_status()
            self.assertTrue(st2["running"])
            self.assertTrue(st2["external_watcher"])
        finally:
            hf2.stop()
            hf1.stop()

    def test_standalone_icon_generator(self) -> None:
        from standalone.generate_app_icon import generate_app_icon_png, generate_ico

        out_png = self.work / "AppIcon.png"
        generate_app_icon_png(out_png)
        self.assertTrue(out_png.exists())
        with Image.open(out_png) as im:
            self.assertEqual(im.size, (1024, 1024))

        out_ico = self.work / "AppIcon.ico"
        generate_ico(out_ico)
        self.assertTrue(out_ico.exists())
        with Image.open(out_ico) as ico:
            self.assertEqual(ico.format, "ICO")

    def test_windows_platform_utils_and_server_fallbacks(self) -> None:
        from engine import platform_utils

        with patch.object(platform_utils.sys, "platform", "win32"), patch.dict(
            platform_utils.os.environ,
            {"LOCALAPPDATA": "/tmp/win_localappdata"},
            clear=False,
        ):
            data_dir = platform_utils.get_data_dir()
            self.assertEqual(str(data_dir).replace("\\", "/"), "/tmp/win_localappdata/PrintGuardPro")

            resolved = platform_utils.resolve_pdf_path("/C/Users/studio/Desktop/flyer.pdf")
            self.assertEqual(str(resolved).replace("\\", "/"), "C:/Users/studio/Desktop/flyer.pdf")

            self.assertEqual(platform_utils.get_external_viewer_name(False), "Lecteur PDF Windows")
            self.assertEqual(platform_utils.get_file_manager_name(), "Explorateur Windows")

            fake_popen_calls = []

            def fake_popen(cmd, **kwargs):
                fake_popen_calls.append((cmd, kwargs))

            platform_utils.reveal_in_file_manager(self.sample_pdf, popen_fn=fake_popen)
            self.assertEqual(fake_popen_calls[0][0][0], "explorer")
            self.assertTrue(fake_popen_calls[0][0][1].startswith("/select,"))

        # Test find_acrobat_app() on Windows with mocked ProgramFiles directory
        fake_pf = self.work / "ProgramFiles"
        fake_acro = fake_pf / "Adobe" / "Acrobat DC" / "Acrobat" / "Acrobat.exe"
        fake_acro.parent.mkdir(parents=True, exist_ok=True)
        fake_acro.write_bytes(b"MZ")
        with patch.object(platform_utils.sys, "platform", "win32"), patch.dict(
            platform_utils.os.environ,
            {"ProgramFiles": str(fake_pf), "ProgramFiles(x86)": str(self.work / "MissingPF86")},
            clear=False,
        ):
            self.assertEqual(platform_utils.find_acrobat_app(), fake_acro)

        # Test server.open_pdf_external() Windows fallback without Acrobat
        with patch.object(platform_utils.sys, "platform", "win32"), patch.object(
            server, "_find_acrobat_app", return_value=None
        ), patch.object(server, "open_path_in_os", return_value=True) as mock_open:
            res = server.open_pdf_external(self.sample_pdf, prefer_acrobat=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["viewer"], "Lecteur PDF Windows")
            mock_open.assert_called_once()

    def test_updater_selects_windows_assets(self) -> None:
        release_payload = (
            200,
            {
                "tag_name": "v1.4.0",
                "name": "v1.4.0",
                "body": "Windows + macOS",
                "html_url": "https://github.com/varendrack/pdfguardpro/releases/tag/v1.4.0",
                "assets": [
                    {
                        "name": "PrintGuardPro-1.4.0.dmg",
                        "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.4.0/PrintGuardPro-1.4.0.dmg",
                    },
                    {
                        "name": "PrintGuardPro-1.4.0-Win64-Portable.zip",
                        "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.4.0/PrintGuardPro-1.4.0-Win64-Portable.zip",
                    },
                    {
                        "name": "PrintGuardPro-1.4.0-Win64-Setup.exe",
                        "browser_download_url": "https://github.com/varendrack/pdfguardpro/releases/download/v1.4.0/PrintGuardPro-1.4.0-Win64-Setup.exe",
                    },
                ],
            },
        )
        upd_win = UpdateManager(
            current_version="1.2.1",
            github_repo="varendrack/pdfguardpro",
            target_platform="windows",
            fetch_json_fn=lambda u, t=8: release_payload,
        )
        info = upd_win.check_for_updates(force=True)
        self.assertTrue(info["update_available"])
        self.assertEqual(info["dmg_name"], "PrintGuardPro-1.4.0-Win64-Setup.exe")
        self.assertEqual(info["asset_name"], "PrintGuardPro-1.4.0-Win64-Setup.exe")

    def test_windows_app_helpers(self) -> None:
        from standalone import windows_app

        port = windows_app.find_available_port(preferred=47981, fallback_end=47990)
        self.assertGreaterEqual(port, 1024)

        self.assertEqual(windows_app.extract_cli_pdf_arg(["--flag", str(self.sample_pdf)]), self.sample_pdf.resolve())
        txt_file = self.work / "note.txt"
        txt_file.write_text("abc", encoding="utf-8")
        self.assertIsNone(windows_app.extract_cli_pdf_arg([str(txt_file)]))

        fake_edge = self.work / "msedge.exe"
        fake_edge.write_bytes(b"MZ")
        self.assertEqual(windows_app.find_browser_app_exe([self.work / "missing.exe", fake_edge]), fake_edge)

    def test_vector_mirror_and_stretch_bleed_zero_seam_exact_cmyk(self) -> None:
        from engine.pdf_analyzer import MM_TO_PT, inspect_page_objects, page_display_matrix

        # Create a CMYK PDF mimicking a brochure page with a slanted terracotta tab on the right edge
        # and a CMYK image in the center (left/top/bottom edges remain white).
        src_pdf = self.work / "slanted_tab_cmyk.pdf"
        doc = fitz.open()
        p = doc.new_page(width=420, height=595)
        shape = p.new_shape()
        shape.draw_polyline(
            [
                fitz.Point(360, 260),
                fitz.Point(420, 245),
                fitz.Point(420, 345),
                fitz.Point(360, 330),
            ]
        )
        shape.finish(color=None, fill=(0.05, 0.68, 0.78, 0.02), closePath=True)
        shape.commit()

        cmyk_img = Image.new("CMYK", (150, 150), (40, 20, 10, 5))
        ibuf = io.BytesIO()
        cmyk_img.save(ibuf, format="JPEG", quality=95)
        p.insert_image(fitz.Rect(80, 100, 200, 220), stream=ibuf.getvalue())
        doc.save(str(src_pdf))
        doc.close()

        for mode, recipe_id in (("mirror", "add_3mm_bleed_only"), ("stretch", "add_3mm_bleed_stretch")):
            out_pdf = self.work / f"out_{mode}.pdf"
            run_action_list(src_pdf, steps=BUILTIN_ACTION_LISTS[recipe_id]["steps"], output_path=out_pdf)

            d_out = fitz.open(str(out_pdf))
            p_out = d_out[0]
            # 100% vector bleed: must NOT inject any new raster JPEG image (only the original 1 image xref exists)
            self.assertEqual(len(p_out.get_images(full=True)), 1)

            trim_disp = p_out.trimbox * page_display_matrix(p_out)
            bleed_pt = 3.0 * MM_TO_PT

            for dpi in (72, 96, 130, 300):
                pix = p_out.get_pixmap(dpi=dpi, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, 3)
                y_mid = int(round(((trim_disp.y0 + 295.0) * dpi) / 72.0))
                x_trim = int(round((trim_disp.x1 * dpi) / 72.0))

                # Interior orange pixel (inside trim), seam pixel, and bleed pixel (2 mm outside trim)
                interior = arr[y_mid, x_trim - max(4, int(round(3 * dpi / 72.0)))]
                bleed_px = arr[y_mid, x_trim + max(2, int(round(4 * dpi / 72.0)))]
                row_across_seam = arr[y_mid, x_trim - 4 : x_trim + max(3, int(round(6 * dpi / 72.0)))]
                max_diff = int(np.abs(row_across_seam.astype(int) - interior.astype(int)).max())
                self.assertEqual(
                    max_diff,
                    0,
                    f"Seam or color drift detected in {mode} at {dpi} DPI: interior={interior}, bleed={bleed_px}, max_diff={max_diff}",
                )

                # In stretch mode, verify the bleed extends straight horizontally at the top corner (y=247..248)
                if mode == "stretch":
                    y_top_corner = int(round(((trim_disp.y0 + 247.0) * dpi) / 72.0))
                    self.assertEqual(arr[y_top_corner, x_trim + max(2, int(round(5 * dpi / 72.0)))].tolist(), interior.tolist())

                # White edges (left, top, bottom) remain purely white outside TrimBox
                x_left_bleed = int(round(((trim_disp.x0 - bleed_pt * 0.5) * dpi) / 72.0))
                self.assertEqual(arr[y_mid, x_left_bleed].tolist(), [255, 255, 255])

            d_out.close()

            post = analyze_pdf(out_pdf, BUILTIN_PROFILES["offset_cmyk_300"])
            self.assertEqual(post["pages"][0]["counts"]["images"], 1)
            codes = {i["code"] for i in post["issues"]}
            self.assertNotIn("INSUFFICIENT_BLEEDBOX", codes)
            self.assertNotIn("ELEMENT_STOPS_AT_TRIM", codes)
            self.assertNotIn("NON_PROPORTIONAL_SCALE", codes)
            objs = inspect_page_objects(out_pdf, 1)
            self.assertEqual(sum(1 for o in objs if o["type"] == "image"), 1)

        # Also verify rotated 90 deg page with edge artwork in DISPLAY right edge
        rot_src = self.work / "rot90_bleed_src.pdf"
        dr = fitz.open()
        pr = dr.new_page(width=595, height=420)
        pr.set_rotation(90)
        sh = pr.new_shape()
        sh.draw_rect(fitz.Rect(360, 250, 420, 350) * pr.derotation_matrix)
        sh.finish(color=None, fill=(0.05, 0.68, 0.78, 0.02))
        sh.commit()
        dr.save(str(rot_src))
        dr.close()

        rot_out = self.work / "rot90_bleed_out.pdf"
        run_action_list(rot_src, steps=BUILTIN_ACTION_LISTS["add_3mm_bleed_only"]["steps"], output_path=rot_out)
        dro = fitz.open(str(rot_out))
        pro = dro[0]
        t_disp = pro.trimbox * page_display_matrix(pro)
        pix_r = pro.get_pixmap(dpi=144, alpha=False)
        arr_r = np.frombuffer(pix_r.samples, dtype=np.uint8).reshape(pix_r.h, pix_r.w, 3)
        y_r = int(round((t_disp.y0 + 300.0) * 144.0 / 72.0))
        x_r = int(round(t_disp.x1 * 144.0 / 72.0))
        self.assertEqual(arr_r[y_r, x_r - 8].tolist(), arr_r[y_r, x_r].tolist())
        self.assertEqual(arr_r[y_r, x_r - 8].tolist(), arr_r[y_r, x_r + 8].tolist())
        self.assertNotEqual(arr_r[y_r, x_r - 8].tolist(), [255, 255, 255])
        dro.close()

    def test_bleed_follows_slanted_vanishing_lines(self) -> None:
        from engine.pdf_analyzer import page_display_matrix

        # 1. Expanding slanted tab on the right edge (default mirror mode must follow vanishing lines, NOT shrink)
        src_exp = self.work / "expanding_tab.pdf"
        doc = fitz.open()
        p = doc.new_page(width=420, height=595)
        sh = p.new_shape()
        sh.draw_polyline(
            [
                fitz.Point(340, 265),
                fitz.Point(420, 245),
                fitz.Point(420, 345),
                fitz.Point(340, 325),
            ]
        )
        sh.finish(color=None, fill=(0.05, 0.68, 0.78, 0.02), closePath=True)
        sh.commit()
        doc.save(str(src_exp))
        doc.close()

        out_exp = self.work / "expanding_tab_bleed.pdf"
        run_action_list(src_exp, steps=BUILTIN_ACTION_LISTS["add_3mm_bleed_only"]["steps"], output_path=out_exp)
        d_exp = fitz.open(str(out_exp))
        p_exp = d_exp[0]
        t_disp = p_exp.trimbox * page_display_matrix(p_exp)
        pix = p_exp.get_pixmap(dpi=300, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, 3)

        # Measure orange height at trim edge vs +8 pt into bleed (slope 0.25 each side -> grows from 100pt to 104pt)
        px_trim = int(round(t_disp.x1 * 300.0 / 72.0))
        px_bleed = int(round((t_disp.x1 + 8.0) * 300.0 / 72.0))
        ys_trim = np.where((arr[:, px_trim, 0] > 200) & (arr[:, px_trim, 1] < 140))[0]
        ys_bleed = np.where((arr[:, px_bleed, 0] > 200) & (arr[:, px_bleed, 1] < 140))[0]
        h_trim_pt = (ys_trim.max() - ys_trim.min()) * 72.0 / 300.0
        h_bleed_pt = (ys_bleed.max() - ys_bleed.min()) * 72.0 / 300.0
        self.assertGreater(h_bleed_pt, h_trim_pt + 2.5)
        self.assertLessEqual(abs(h_bleed_pt - 104.0), 1.0)
        d_exp.close()

        # 2. Shrinking slanted tab on white background: must keep shrinking with zero mirror halo outside
        src_shr = self.work / "shrinking_tab.pdf"
        doc2 = fitz.open()
        p2 = doc2.new_page(width=420, height=595)
        sh2 = p2.new_shape()
        sh2.draw_polyline(
            [
                fitz.Point(340, 225),
                fitz.Point(420, 245),
                fitz.Point(420, 345),
                fitz.Point(340, 365),
            ]
        )
        sh2.finish(color=None, fill=(0.05, 0.68, 0.78, 0.02), closePath=True)
        sh2.commit()
        doc2.save(str(src_shr))
        doc2.close()

        out_shr = self.work / "shrinking_tab_bleed.pdf"
        run_action_list(src_shr, steps=BUILTIN_ACTION_LISTS["add_3mm_bleed_only"]["steps"], output_path=out_shr)
        d_shr = fitz.open(str(out_shr))
        p_shr = d_shr[0]
        t_shr = p_shr.trimbox * page_display_matrix(p_shr)
        pix2 = p_shr.get_pixmap(dpi=300, alpha=False)
        arr2 = np.frombuffer(pix2.samples, dtype=np.uint8).reshape(pix2.h, pix2.w, 3)

        px2_bleed = int(round((t_shr.x1 + 8.0) * 300.0 / 72.0))
        ys2_bleed = np.where((arr2[:, px2_bleed, 0] > 200) & (arr2[:, px2_bleed, 1] < 140))[0]
        h2_bleed_pt = (ys2_bleed.max() - ys2_bleed.min()) * 72.0 / 300.0
        self.assertLess(h2_bleed_pt, 97.5)
        self.assertLessEqual(abs(h2_bleed_pt - 96.0), 1.0)
        # Pixels just above (y=244) and below (y=346) the shrunk tab must stay pure white
        y_above = int(round((t_shr.y0 + 244.0) * 300.0 / 72.0))
        y_below = int(round((t_shr.y0 + 346.0) * 300.0 / 72.0))
        self.assertEqual(arr2[y_above, px2_bleed].tolist(), [255, 255, 255])
        self.assertEqual(arr2[y_below, px2_bleed].tolist(), [255, 255, 255])
        d_shr.close()

        # 3. Slanted shapes on left, top, and bottom edges
        src_all = self.work / "all_edges_slanted.pdf"
        doc3 = fitz.open()
        p3 = doc3.new_page(width=420, height=595)
        for pts in (
            # Left edge expanding outward (slope 0.25 each side: height 80 at x=0 -> 84 at x=-8)
            [fitz.Point(80, 220), fitz.Point(0, 200), fitz.Point(0, 280), fitz.Point(80, 260)],
            # Top edge expanding outward (width 80 at y=0 -> 84 at y=-8)
            [fitz.Point(180, 80), fitz.Point(160, 0), fitz.Point(240, 0), fitz.Point(220, 80)],
            # Bottom edge expanding outward (width 80 at y=595 -> 84 at y=603)
            [fitz.Point(180, 515), fitz.Point(160, 595), fitz.Point(240, 595), fitz.Point(220, 515)],
        ):
            s3 = p3.new_shape()
            s3.draw_polyline(pts)
            s3.finish(color=None, fill=(0.1, 0.7, 0.6, 0.0), closePath=True)
            s3.commit()
        doc3.save(str(src_all))
        doc3.close()

        out_all = self.work / "all_edges_slanted_bleed.pdf"
        run_action_list(src_all, steps=BUILTIN_ACTION_LISTS["add_3mm_bleed_only"]["steps"], output_path=out_all)
        da = fitz.open(str(out_all))
        pa = da[0]
        ta = pa.trimbox * page_display_matrix(pa)
        pix3 = pa.get_pixmap(dpi=300, alpha=False)
        arr3 = np.frombuffer(pix3.samples, dtype=np.uint8).reshape(pix3.h, pix3.w, 3)

        # Left bleed at -8pt: y in [198..282] -> height ~ 84pt
        px_l = int(round((ta.x0 - 8.0) * 300.0 / 72.0))
        ys_l = np.where((arr3[:, px_l, 0] > 180) & (arr3[:, px_l, 1] < 140))[0]
        self.assertGreater((ys_l.max() - ys_l.min()) * 72.0 / 300.0, 82.5)

        # Top bleed at -8pt: x in [158..242] -> width ~ 84pt
        py_t = int(round((ta.y0 - 8.0) * 300.0 / 72.0))
        xs_t = np.where((arr3[py_t, :, 0] > 180) & (arr3[py_t, :, 1] < 140))[0]
        self.assertGreater((xs_t.max() - xs_t.min()) * 72.0 / 300.0, 82.5)

        # Bottom bleed at +8pt: x in [158..242] -> width ~ 84pt
        py_b = int(round((ta.y1 + 8.0) * 300.0 / 72.0))
        xs_b = np.where((arr3[py_b, :, 0] > 180) & (arr3[py_b, :, 1] < 140))[0]
        self.assertGreater((xs_b.max() - xs_b.min()) * 72.0 / 300.0, 82.5)
        da.close()

    def test_object_editor_extracts_native_colors_overprint_and_rotated_bbox(self) -> None:
        pdf_path = self.work / "extract_multi.pdf"
        doc = fitz.open()
        # Page 1: CMYK vector, RGB text, Spot PANTONE 485 C 60% with overprint, RGB raster image
        p1 = doc.new_page(width=300, height=300)
        cs_xref = doc.get_new_xref()
        doc.update_object(
            cs_xref,
            "[ /Separation /PANTONE#20485#20C /DeviceCMYK << /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [0 0.95 1 0] /N 1 >> ]",
        )
        gs_xref = doc.get_new_xref()
        doc.update_object(gs_xref, "<< /Type /ExtGState /OP true /op true /OPM 1 >>")
        register_resource(doc, p1.xref, "ColorSpace", "PGSpot1", f"{cs_xref} 0 R")
        register_resource(doc, p1.xref, "ExtGState", "PG_OP11", f"{gs_xref} 0 R")

        # Insert image first (gets xref)
        img = Image.new("RGB", (20, 20), (10, 120, 220))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=95)
        p1.insert_image(fitz.Rect(20, 200, 80, 260), stream=buf.getvalue())
        img_name_match = doc.xref_object(p1.xref, compressed=True)
        # Append explicit vector/text/spot ops to page 1 stream
        p1.draw_rect(fitz.Rect(20, 20, 100, 70), color=None, fill=(0.0, 1.0, 0.5, 0.0))
        p1.insert_text((20, 110), "Titre RVB", fontsize=14, color=(0.8, 0.2, 0.1))
        c_xref = doc.get_new_xref()
        doc.update_object(c_xref, "<<>>")
        doc.update_stream(c_xref, b"\nq\n/PGSpot1 cs 0.6 scn /PG_OP11 gs\n120 200 70 60 re f\nQ\n")
        existing_contents = p1.get_contents()
        refs = " ".join(f"{cx} 0 R" for cx in existing_contents) + f" {c_xref} 0 R"
        doc.xref_set_key(p1.xref, "Contents", f"[{refs}]")

        # Page 2: 90 deg rotation + shifted CropBox [5, 10, 195, 290] + green rect
        p2 = doc.new_page(width=200, height=300)
        p2.draw_rect(fitz.Rect(10, 20, 110, 80), color=None, fill=(0.0, 1.0, 0.0))
        p2.set_cropbox(fitz.Rect(5, 10, 195, 290))
        p2.set_rotation(90)
        doc.save(str(pdf_path))
        doc.close()

        res1 = extract_editable_page_objects(pdf_path, 1)
        els1 = res1["elements"]
        self.assertGreaterEqual(len(els1), 4)
        self.assertTrue(any(s["name"] == "PANTONE 485 C" for s in res1["spot_colors"]))

        cmyk_vec = next(e for e in els1 if e["type"] == "vector" and e["fill"] and e["fill"]["mode"] == "CMYK")
        self.assertEqual(cmyk_vec["fill"]["cmyk_pct"], [0.0, 100.0, 50.0, 0.0])

        rgb_txt = next(e for e in els1 if e["type"] == "text" and "Titre RVB" in e["text"])
        self.assertEqual(rgb_txt["fill"]["mode"], "RGB")
        self.assertEqual(rgb_txt["fill"]["rgb_255"], [204, 51, 26])

        spot_vec = next(e for e in els1 if e["type"] == "vector" and e["fill"] and e["fill"]["mode"] == "Spot")
        self.assertEqual(spot_vec["fill"]["spot_name"], "PANTONE 485 C")
        self.assertAlmostEqual(spot_vec["fill"]["tint_pct"], 60.0, delta=0.5)
        self.assertTrue(spot_vec["overprint_fill"])

        img_el = next(e for e in els1 if e["type"] == "image")
        self.assertIn("RGB", img_el["colorspace"])

        # Page 2 rotated bbox check against rendered pixels
        res2 = extract_editable_page_objects(pdf_path, 2)
        vec2 = next(e for e in res2["elements"] if e["type"] == "vector")
        d_check = fitz.open(str(pdf_path))
        pix2 = d_check[1].get_pixmap(dpi=72, alpha=False)
        arr2 = np.frombuffer(pix2.samples, dtype=np.uint8).reshape(pix2.h, pix2.w, 3)
        ys, xs = np.where((arr2[:, :, 1] > 200) & (arr2[:, :, 0] < 50))
        d_check.close()
        self.assertAlmostEqual(vec2["bbox_pt"][0], float(xs.min()), delta=2.0)
        self.assertAlmostEqual(vec2["bbox_pt"][1], float(ys.min()), delta=2.0)
        self.assertAlmostEqual(vec2["bbox_pt"][2], float(xs.max() + 1), delta=2.0)
        self.assertAlmostEqual(vec2["bbox_pt"][3], float(ys.max() + 1), delta=2.0)

    def test_object_editor_isolated_colorimetry_and_overprint_no_leak(self) -> None:
        src = self.work / "shared_rgb_state.pdf"
        doc = fitz.open()
        p = doc.new_page(width=300, height=300)
        cx = doc.get_new_xref()
        doc.update_object(cx, "<<>>")
        # Both rects share a single `0.1 0.2 0.9 rg` operator without `q/Q` isolation!
        stream = (
            b"0.1 0.2 0.9 rg\n"
            b"20 200 80 60 re f\n"
            b"140 200 80 60 re f\n"
            b"BT /F1 14 Tf 20 120 Td (Hello RGB) Tj ET\n"
        )
        doc.update_stream(cx, stream)
        doc.xref_set_key(p.xref, "Contents", f"{cx} 0 R")
        f_xref = doc.get_new_xref()
        doc.update_object(f_xref, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        register_resource(doc, p.xref, "Font", "F1", f"{f_xref} 0 R")
        doc.save(str(src))
        doc.close()

        objs = extract_editable_page_objects(src, 1)["elements"]
        rects = sorted([e for e in objs if e["type"] == "vector"], key=lambda e: e["bbox_pt"][0])
        txt = next(e for e in objs if e["type"] == "text")
        self.assertEqual(len(rects), 2)

        # 1. Edit ONLY Rect 1 -> CMJN (0, 100, 100, 0) + Surimpression
        out1 = self.work / "iso_step1.pdf"
        edit_page_elements_color(
            src,
            1,
            [rects[0]["id"]],
            {"target": "fill", "change_color": True, "mode": "CMYK", "cmyk": [0, 100, 100, 0], "overprint_mode": "overprint"},
            output_path=out1,
        )
        objs1 = extract_editable_page_objects(out1, 1)["elements"]
        rects1 = sorted([e for e in objs1 if e["type"] == "vector"], key=lambda e: e["bbox_pt"][0])
        self.assertEqual(rects1[0]["fill"]["mode"], "CMYK")
        self.assertEqual(rects1[0]["fill"]["cmyk_pct"], [0.0, 100.0, 100.0, 0.0])
        self.assertTrue(rects1[0]["overprint_fill"])
        self.assertEqual(rects1[0]["opm"], 1)
        # Rect 2 MUST stay original RGB & knockout!
        self.assertEqual(rects1[1]["fill"]["mode"], "RGB")
        self.assertEqual(rects1[1]["fill"]["rgb_255"], [26, 51, 230])
        self.assertFalse(rects1[1]["overprint_fill"])

        # 2. Edit Rect 2 -> Ton direct CutContour 50% + Surimpression
        out2 = self.work / "iso_step2.pdf"
        edit_page_elements_color(
            out1,
            1,
            [rects1[1]["id"]],
            {
                "target": "fill",
                "change_color": True,
                "mode": "Spot",
                "spot_name": "CutContour",
                "tint": 50,
                "alt_cmyk": [0, 100, 0, 0],
                "overprint_mode": "overprint",
            },
            output_path=out2,
        )
        ana2 = analyze_pdf(out2, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertIn("CutContour", ana2["summary"]["spot_colors"])
        objs2 = extract_editable_page_objects(out2, 1)["elements"]
        rects2 = sorted([e for e in objs2 if e["type"] == "vector"], key=lambda e: e["bbox_pt"][0])
        self.assertEqual(rects2[1]["fill"]["mode"], "Spot")
        self.assertEqual(rects2[1]["fill"]["spot_name"], "CutContour")
        self.assertAlmostEqual(rects2[1]["fill"]["tint_pct"], 50.0, delta=0.5)
        self.assertTrue(rects2[1]["overprint_fill"])

        # 3. Edit RGB text -> CMJN 100% K + Surimpression (should clear RGB_TEXT_OR_VECTOR)
        txt2 = next(e for e in objs2 if e["type"] == "text")
        out3 = self.work / "iso_step3.pdf"
        edit_page_elements_color(
            out2,
            1,
            [txt2["id"]],
            {"target": "fill", "change_color": True, "mode": "CMYK", "cmyk": [0, 0, 0, 100], "overprint_mode": "overprint"},
            output_path=out3,
        )
        ana3 = analyze_pdf(out3, BUILTIN_PROFILES["offset_cmyk_300"])
        codes3 = {i["code"] for i in ana3["issues"]}
        self.assertNotIn("RGB_TEXT_OR_VECTOR", codes3)

        # 4. Toggle Rect 1 back to Défonce (knockout) without changing color
        objs3 = extract_editable_page_objects(out3, 1)["elements"]
        rects3 = sorted([e for e in objs3 if e["type"] == "vector"], key=lambda e: e["bbox_pt"][0])
        out4 = self.work / "iso_step4.pdf"
        edit_page_elements_color(
            out3,
            1,
            [rects3[0]["id"]],
            {"target": "fill", "change_color": False, "overprint_mode": "knockout"},
            output_path=out4,
        )
        objs4 = extract_editable_page_objects(out4, 1)["elements"]
        rects4 = sorted([e for e in objs4 if e["type"] == "vector"], key=lambda e: e["bbox_pt"][0])
        self.assertFalse(rects4[0]["overprint_fill"])
        self.assertEqual(rects4[0]["fill"]["mode"], "CMYK")
        self.assertTrue(rects4[1]["overprint_fill"])

        # 5. Convert Rect 1 to RGB (20, 180, 90) and verify rendered pixels
        out5 = self.work / "iso_step5.pdf"
        edit_page_elements_color(
            out4,
            1,
            [rects4[0]["id"]],
            {"target": "fill", "change_color": True, "mode": "RGB", "rgb": [20, 180, 90], "overprint_mode": "unchanged"},
            output_path=out5,
        )
        objs5 = extract_editable_page_objects(out5, 1)["elements"]
        rects5 = sorted([e for e in objs5 if e["type"] == "vector"], key=lambda e: e["bbox_pt"][0])
        self.assertEqual(rects5[0]["fill"]["mode"], "RGB")
        self.assertEqual(rects5[0]["fill"]["rgb_255"], [20, 180, 90])
        d5 = fitz.open(str(out5))
        px = d5[0].get_pixmap(dpi=72, alpha=False).pixel(60, 70)
        d5.close()
        self.assertGreater(px[1], px[0] + 80)
        self.assertGreater(px[1], px[2] + 40)

    def test_object_editor_image_color_conversion_and_shared_clone(self) -> None:
        src = self.work / "shared_img_smask.pdf"
        rgba = Image.new("RGBA", (30, 30), (200, 40, 40, 160))
        buf = io.BytesIO()
        rgba.save(buf, format="PNG")
        doc = fitz.open()
        p = doc.new_page(width=300, height=300)
        p.insert_image(fitz.Rect(20, 20, 100, 100), stream=buf.getvalue())
        img_xref = p.get_image_info(xrefs=True)[0]["xref"]
        # Place the SAME image XObject xref a second time
        p.insert_image(fitz.Rect(150, 20, 230, 100), xref=img_xref)
        doc.save(str(src))
        doc.close()

        objs = extract_editable_page_objects(src, 1)["elements"]
        imgs = sorted([e for e in objs if e["type"] == "image"], key=lambda e: e["bbox_pt"][0])
        self.assertEqual(len(imgs), 2)
        self.assertEqual(imgs[0]["xref"], imgs[1]["xref"])

        # Convert ONLY placement 1 to Spot PANTONE 300 C
        out1 = self.work / "img_spot_clone.pdf"
        edit_page_elements_color(
            src,
            1,
            [imgs[0]["id"]],
            {
                "change_color": True,
                "mode": "Spot",
                "spot_name": "PANTONE 300 C",
                "tint": 80,
                "alt_cmyk": [100, 44, 0, 0],
                "overprint_mode": "unchanged",
            },
            output_path=out1,
        )
        ana1 = analyze_pdf(out1, BUILTIN_PROFILES["offset_cmyk_300"])
        self.assertIn("PANTONE 300 C", ana1["summary"]["spot_colors"])

        objs1 = extract_editable_page_objects(out1, 1)["elements"]
        imgs1 = sorted([e for e in objs1 if e["type"] == "image"], key=lambda e: e["bbox_pt"][0])
        self.assertEqual(len(imgs1), 2)
        self.assertIn("PANTONE 300 C", imgs1[0]["colorspace"])
        self.assertIn("RGB", imgs1[1]["colorspace"])
        self.assertNotEqual(imgs1[0]["xref"], imgs1[1]["xref"])

        # Verify /SMask preserved on cloned Spot image
        d1 = fitz.open(str(out1))
        sm_t, _ = d1.xref_get_key(imgs1[0]["xref"], "SMask")
        self.assertNotEqual(sm_t, "null")
        d1.close()

        # Convert placement 2 to CMYK and verify /SMask preserved
        out2 = self.work / "img_cmyk_clone.pdf"
        edit_page_elements_color(
            out1,
            1,
            [imgs1[1]["id"]],
            {"change_color": True, "mode": "CMYK", "overprint_mode": "unchanged"},
            output_path=out2,
        )
        objs2 = extract_editable_page_objects(out2, 1)["elements"]
        imgs2 = sorted([e for e in objs2 if e["type"] == "image"], key=lambda e: e["bbox_pt"][0])
        self.assertEqual(imgs2[1]["colorspace"], "DeviceCMYK")
        d2 = fitz.open(str(out2))
        sm_t2, _ = d2.xref_get_key(imgs2[1]["xref"], "SMask")
        self.assertNotEqual(sm_t2, "null")
        d2.close()

    def test_object_editor_delete_vector_text_image_and_preserve_clip(self) -> None:
        src = self.work / "delete_targets.pdf"
        doc = fitz.open()
        p = doc.new_page(width=400, height=400)

        # Create an image and a Form XObject
        im = Image.new("RGB", (16, 16), (30, 80, 200))
        b = io.BytesIO()
        im.save(b, format="JPEG", quality=90)
        p.insert_image(fitz.Rect(20, 260, 80, 320), stream=b.getvalue())
        im_xref = p.get_image_info(xrefs=True)[0]["xref"]
        p.insert_image(fitz.Rect(120, 260, 180, 320), xref=im_xref)

        form_xref = doc.get_new_xref()
        doc.update_object(form_xref, "<< /Type /XObject /Subtype /Form /BBox [0 0 100 100] >>")
        doc.update_stream(form_xref, b"0 0 1 0 k 10 10 40 40 re f\n")
        register_resource(doc, p.xref, "XObject", "Fm1", f"{form_xref} 0 R")

        f_xref = doc.get_new_xref()
        doc.update_object(f_xref, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        register_resource(doc, p.xref, "Font", "F1", f"{f_xref} 0 R")

        im_res = p.get_image_info(xrefs=True)
        # Find existing image XObject name(s) from page Resources
        xo_entries = dict()
        rt, rv = doc.xref_get_key(p.xref, "Resources/XObject")
        if rt == "null" and doc.xref_get_key(p.xref, "Resources")[0] == "xref":
            res_x = int(doc.xref_get_key(p.xref, "Resources")[1].split()[0])
            _, rv = doc.xref_get_key(res_x, "XObject")
        # Append a deterministic stream after images
        c_xref = doc.get_new_xref()
        doc.update_object(c_xref, "<<>>")
        extra_stream = (
            b"\n"
            # Vector 1 with interleaved `0 1 0 rg` that Vector 2 inherits!
            b"20 330 60 40 re 0 1 0 rg f\n"
            b"100 330 60 40 re f\n"
            # Clipped-and-painted vector (`W f`) followed by an inner blue rect
            b"q 200 300 80 80 re W f 0 0 1 rg 210 310 60 60 re f Q\n"
            # Multi-line text inside one BT..ET
            b"BT /F1 14 Tf 20 200 Td (Line A) Tj 0 -20 Td (Line B) Tj ET\n"
            # Form XObject vector
            b"q 1 0 0 1 250 50 cm /Fm1 Do Q\n"
        )
        doc.update_stream(c_xref, extra_stream)
        c_list = p.get_contents()
        refs = " ".join(f"{cx} 0 R" for cx in c_list) + f" {c_xref} 0 R"
        doc.xref_set_key(p.xref, "Contents", f"[{refs}]")
        doc.save(str(src))
        doc.close()

        objs = extract_editable_page_objects(src, 1)["elements"]
        vec_green1 = next(e for e in objs if e["type"] == "vector" and abs(e["bbox_pt"][0] - 20) < 2 and abs(e["bbox_pt"][2] - 80) < 2)
        vec_clip = next(e for e in objs if e["type"] == "vector" and e.get("has_clip"))
        txt_a = next(e for e in objs if e["type"] == "text" and "Line A" in e["text"])
        imgs = sorted([e for e in objs if e["type"] == "image"], key=lambda e: e["bbox_pt"][0])
        form_vec = next(e for e in objs if e["type"] == "vector" and e["is_form"])

        out = self.work / "deleted_ok.pdf"
        res = delete_page_elements(
            src,
            1,
            [vec_green1["id"], vec_clip["id"], txt_a["id"], imgs[0]["id"], form_vec["id"]],
            output_path=out,
        )
        self.assertEqual(res["deleted_count"], 5)

        d_out = fitz.open(str(out))
        p_out = d_out[0]
        full_txt = p_out.get_text()
        self.assertNotIn("Line A", full_txt)
        self.assertIn("Line B", full_txt)

        # Second green rect (x in 100..160) must still render green!
        pix = p_out.get_pixmap(dpi=72, alpha=False)
        px_v2 = pix.pixel(130, 50)
        self.assertGreater(px_v2[1], 200)
        self.assertLess(px_v2[0], 30)
        # First green rect area (x in 20..80) must be white
        px_v1 = pix.pixel(50, 50)
        self.assertEqual(px_v1, (255, 255, 255))
        # Inner blue rect inside clip (210..270, y_pdf 310..370 -> y_disp 30..90) must stay blue, outer clip region white
        px_inner = pix.pixel(240, 60)
        self.assertGreater(px_inner[2], 200)
        px_clip_outer = pix.pixel(204, 24)
        self.assertEqual(px_clip_outer, (255, 255, 255))
        d_out.close()

        objs_after = extract_editable_page_objects(out, 1)["elements"]
        self.assertEqual(sum(1 for e in objs_after if e["type"] == "image"), 1)
        self.assertFalse(any(e.get("is_form") for e in objs_after))

    def test_inspector_element_api_endpoints_and_undo(self) -> None:
        client = server.app.test_client()
        with open(self.sample_pdf, "rb") as fh:
            r_up = client.post("/api/upload-pdf", data={"file": (fh, "sample_api.pdf")}, content_type="multipart/form-data")
        self.assertEqual(r_up.status_code, 200)
        orig_path = r_up.get_json()["path"]

        r_el = client.get(f"/api/inspector/elements?path={orig_path}&page=1")
        self.assertEqual(r_el.status_code, 200)
        els = r_el.get_json()["elements"]
        self.assertGreater(len(els), 2)

        vec = next(e for e in els if e["type"] == "vector")
        r_edit = client.post(
            "/api/inspector/edit-element-color",
            json={
                "path": orig_path,
                "page": 1,
                "element_ids": [vec["id"]],
                "color_spec": {
                    "target": "auto",
                    "change_color": True,
                    "mode": "CMYK",
                    "cmyk": [0, 100, 100, 0],
                    "overprint_mode": "overprint",
                },
            },
        )
        self.assertEqual(r_edit.status_code, 200)
        d_edit = r_edit.get_json()
        self.assertEqual(d_edit["updated_count"], 1)
        edited_path = d_edit["output_path"]
        self.assertIn("elements", d_edit["elements"])
        self.assertIn("analysis", d_edit)

        txt = next(e for e in d_edit["elements"]["elements"] if e["type"] == "text")
        r_del = client.post(
            "/api/inspector/delete-elements",
            json={"path": edited_path, "page": 1, "element_ids": [txt["id"]]},
        )
        self.assertEqual(r_del.status_code, 200)
        d_del = r_del.get_json()
        self.assertEqual(d_del["deleted_count"], 1)
        self.assertLess(len(d_del["elements"]["elements"]), len(d_edit["elements"]["elements"]))

        # Undo back to original uploaded PDF
        r_undo = client.post("/api/inspector/restore-pdf", json={"path": orig_path, "page": 1})
        self.assertEqual(r_undo.status_code, 200)
        d_undo = r_undo.get_json()
        self.assertEqual(d_undo["output_path"], orig_path)
        self.assertEqual(len(d_undo["elements"]["elements"]), len(els))

    def test_live_color_and_overprint_preview_endpoint_non_destructive(self) -> None:
        src = self.work / "preview_op_test.pdf"
        doc = fitz.open()
        p = doc.new_page(width=200, height=200)
        cx = doc.get_new_xref()
        doc.update_object(cx, "<<>>")
        # Yellow background + Cyan square on top (knockout by default)
        doc.update_stream(cx, b"0 0 1 0 k 0 0 200 200 re f\n1 0 0 0 k 50 50 100 100 re f\n")
        doc.xref_set_key(p.xref, "Contents", f"{cx} 0 R")
        doc.save(str(src))
        doc.close()

        raw_before = src.read_bytes()
        els = extract_editable_page_objects(src, 1)["elements"]
        cyan_sq = next(e for e in els if abs(e["bbox_pt"][0] - 50.0) < 2.0)

        client = server.app.test_client()
        with server.STATE_LOCK:
            server.STATE["active_pdf"] = str(src)

        # 1. Preview Magenta color change without applying
        r_mag = client.post(
            "/api/inspector/preview-element-color",
            json={
                "path": str(src),
                "page": 1,
                "dpi": 72,
                "element_ids": [cyan_sq["id"]],
                "color_spec": {
                    "target": "fill",
                    "change_color": True,
                    "mode": "CMYK",
                    "cmyk": [0, 100, 0, 0],
                    "overprint_mode": "unchanged",
                },
            },
        )
        self.assertEqual(r_mag.status_code, 200)
        self.assertEqual(r_mag.mimetype, "image/png")
        im_mag = Image.open(io.BytesIO(r_mag.data))
        px_mag = im_mag.getpixel((100, 100))
        self.assertGreater(px_mag[0], 180)
        self.assertGreater(px_mag[2], 100)
        self.assertLess(px_mag[1], 80)

        # 2. Preview Overprint ONLY (change_color=False) -> Cyan over Yellow renders GREEN!
        r_op = client.post(
            "/api/inspector/preview-element-color",
            json={
                "path": str(src),
                "page": 1,
                "dpi": 72,
                "element_ids": [cyan_sq["id"]],
                "color_spec": {
                    "target": "fill",
                    "change_color": False,
                    "overprint_mode": "overprint",
                },
            },
        )
        self.assertEqual(r_op.status_code, 200)
        im_op = Image.open(io.BytesIO(r_op.data))
        px_op = im_op.getpixel((100, 100))
        self.assertGreater(px_op[1], 130)
        self.assertLess(px_op[0], 40)
        self.assertLess(px_op[2], 120)

        # 3. Preview Knockout -> Cyan stays CYAN
        r_ko = client.post(
            "/api/inspector/preview-element-color",
            json={
                "path": str(src),
                "page": 1,
                "dpi": 72,
                "element_ids": [cyan_sq["id"]],
                "color_spec": {
                    "target": "fill",
                    "change_color": False,
                    "overprint_mode": "knockout",
                },
            },
        )
        self.assertEqual(r_ko.status_code, 200)
        im_ko = Image.open(io.BytesIO(r_ko.data))
        px_ko = im_ko.getpixel((100, 100))
        self.assertGreater(px_ko[2], 180)

        # Source PDF on disk and server STATE must be completely untouched
        self.assertEqual(src.read_bytes(), raw_before)
        with server.STATE_LOCK:
            self.assertEqual(server.STATE["active_pdf"], str(src))

    def test_separations_plates_and_ink_probe_api(self) -> None:
        from PIL import Image
        import io
        import numpy as np
        from engine.pdf_object_editor import register_resource

        src = Path(self.tmp_dir.name) / "sep_probe.pdf"
        doc = fitz.open()
        page = doc.new_page(width=200, height=200)
        cs_xref = doc.get_new_xref()
        doc.update_object(
            cs_xref,
            "[ /Separation /PANTONE#20485#20C /DeviceCMYK << /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [0 0.95 1 0] /N 1 >> ]",
        )
        register_resource(doc, page.xref, "ColorSpace", "CSp485", f"{cs_xref} 0 R")
        stream = (
            b"q 0.80 0.20 0.00 0.10 k 20 110 70 70 re f Q\n"
            b"q /CSp485 cs 0.90 scn 110 20 70 70 re f Q\n"
        )
        cont_xref = doc.get_new_xref()
        doc.update_object(cont_xref, "<<>>")
        doc.update_stream(cont_xref, stream)
        doc.xref_set_key(page.xref, "Contents", f"{cont_xref} 0 R")
        doc.save(src)
        doc.close()

        client = server.app.test_client()
        r_sep = client.get("/api/inspector/separations", query_string={"path": str(src), "page": 1})
        self.assertEqual(r_sep.status_code, 200)
        sep_data = r_sep.get_json()
        plates = sep_data["plates"]
        plate_ids = [p["id"] for p in plates]
        self.assertTrue({"C", "M", "Y", "K"}.issubset(set(plate_ids)))
        spot_plates = [p for p in plates if p["kind"] == "spot" and "PANTONE 485 C" in p["name"]]
        self.assertEqual(len(spot_plates), 1)
        self.assertGreater(spot_plates[0]["max_pct"], 70.0)

        # Probe CMYK rectangle (PDF y 110..180 -> top-down y 20..90)
        r_p1 = client.get("/api/inspector/ink-probe", query_string={"path": str(src), "page": 1, "x_pt": 55, "y_pt": 55})
        self.assertEqual(r_p1.status_code, 200)
        p1 = r_p1.get_json()
        self.assertGreater(p1["cmyk"]["C"], 70.0)
        self.assertGreater(p1["cmyk"]["M"], 12.0)
        self.assertGreater(p1["cmyk"]["K"], 5.0)
        self.assertGreater(p1["tac_pct"], 95.0)

        # Probe Spot rectangle (PDF y 20..90 -> top-down y 110..180)
        r_p2 = client.get("/api/inspector/ink-probe", query_string={"path": str(src), "page": 1, "x_pt": 145, "y_pt": 145})
        self.assertEqual(r_p2.status_code, 200)
        p2 = r_p2.get_json()
        matched_spots = [s for s in p2["spots"] if "PANTONE 485 C" in s["name"]]
        self.assertEqual(len(matched_spots), 1)
        self.assertGreater(matched_spots[0]["pct"], 80.0)

        # Compare all plates vs isolated Cyan plate film view
        r_all = client.get("/api/page-image", query_string={"path": str(src), "page": 1, "dpi": 72})
        r_cyan = client.get(
            "/api/page-image",
            query_string={"path": str(src), "page": 1, "dpi": 72, "plates": "C", "plate_gray": "1"},
        )
        self.assertEqual(r_all.status_code, 200)
        self.assertEqual(r_cyan.status_code, 200)
        arr_all = np.asarray(Image.open(io.BytesIO(r_all.data)).convert("RGB"))
        arr_cyan = np.asarray(Image.open(io.BytesIO(r_cyan.data)).convert("RGB"))
        self.assertTrue(np.any(arr_all != arr_cyan))
        # Spot region on Cyan-only plate must remain blank white (> 245)
        self.assertGreater(int(arr_cyan[145, 145].min()), 245)

    def test_select_similar_and_isolated_stroke_width_edit(self) -> None:
        from engine.pdf_object_editor import (
            edit_page_elements_color,
            extract_editable_page_objects,
            find_similar_element_ids,
            register_resource,
        )

        src = Path(self.tmp_dir.name) / "similar_stroke.pdf"
        out = Path(self.tmp_dir.name) / "similar_stroke_out.pdf"
        doc = fitz.open()
        page = doc.new_page(width=300, height=300)
        f_helv = doc.get_new_xref()
        doc.update_object(f_helv, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        f_times = doc.get_new_xref()
        doc.update_object(f_times, "<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>")
        register_resource(doc, page.xref, "Font", "F1", f"{f_helv} 0 R")
        register_resource(doc, page.xref, "Font", "F2", f"{f_times} 0 R")

        stream = (
            b"q 0.2 w 1 0 0 RG 1 0 0 rg 20 220 50 40 re B Q\n"
            b"q 1.5 w 1 0 0 RG 1 0 0 rg 90 220 50 40 re B Q\n"
            b"q 0.15 w 0 0 1 RG 160 220 50 40 re S Q\n"
            b"BT /F1 12 Tf 0 0 0 1 k 20 150 Td (Helv One) Tj ET\n"
            b"BT /F1 12 Tf 0 0 0 1 k 20 120 Td (Helv Two) Tj ET\n"
            b"BT /F2 12 Tf 0 0 0 1 k 20 90 Td (Times One) Tj ET\n"
        )
        cont_xref = doc.get_new_xref()
        doc.update_object(cont_xref, "<<>>")
        doc.update_stream(cont_xref, stream)
        doc.xref_set_key(page.xref, "Contents", f"{cont_xref} 0 R")
        doc.save(src)
        doc.close()

        extracted = extract_editable_page_objects(src, 1)
        els = extracted["elements"]
        vecs = sorted([e for e in els if e["type"] == "vector"], key=lambda e: e["bbox_pt"][0])
        self.assertEqual(len(vecs), 3)
        red1, red2, blue_vec = vecs
        texts = {e["text"]: e for e in els if e["type"] == "text"}

        sim_color = find_similar_element_ids(els, red1["id"], "color")
        self.assertEqual(set(sim_color), {red1["id"], red2["id"]})

        sim_cs = find_similar_element_ids(els, red1["id"], "colorspace")
        self.assertEqual(set(sim_cs), {red1["id"], red2["id"], blue_vec["id"]})

        sim_hair = find_similar_element_ids(els, red1["id"], "hairline")
        self.assertEqual(set(sim_hair), {red1["id"], blue_vec["id"]})

        sim_font = find_similar_element_ids(els, texts["Helv One"]["id"], "font")
        self.assertEqual(set(sim_font), {texts["Helv One"]["id"], texts["Helv Two"]["id"]})

        # Isolated stroke width edit ONLY on red1
        res = edit_page_elements_color(
            src,
            page_num=1,
            element_ids=[red1["id"]],
            color_spec={
                "target": "stroke",
                "change_color": False,
                "overprint_mode": "unchanged",
                "stroke_width_pt": 3.5,
            },
            output_path=out,
        )
        self.assertEqual(res["updated_count"], 1)
        after = extract_editable_page_objects(out, 1)["elements"]
        after_vecs = sorted([e for e in after if e["type"] == "vector"], key=lambda e: e["bbox_pt"][0])
        self.assertAlmostEqual(after_vecs[0]["stroke_pt"], 3.5, places=2)
        self.assertAlmostEqual(after_vecs[1]["stroke_pt"], 1.5, places=2)
        self.assertAlmostEqual(after_vecs[2]["stroke_pt"], 0.15, places=2)

    def test_vector_spot_to_cmyk_preserves_vectors_text_and_crop_marks(self) -> None:
        from engine.pdf_object_editor import register_resource

        src = Path(self.tmp_dir.name) / "spot_vector_src.pdf"
        out = Path(self.tmp_dir.name) / "spot_vector_out.pdf"
        doc = fitz.open()
        page = doc.new_page(width=220, height=220)
        page.set_trimbox(fitz.Rect(10, 10, 210, 210))

        cs_spot = doc.get_new_xref()
        doc.update_object(
            cs_spot,
            "[ /Separation /PANTONE#20185#20C /DeviceCMYK << /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [0 0.91 0.76 0] /N 1 >> ]",
        )
        cs_all = doc.get_new_xref()
        doc.update_object(
            cs_all,
            "[ /Separation /All /DeviceCMYK << /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [1 1 1 1] /N 1 >> ]",
        )
        f_helv = doc.get_new_xref()
        doc.update_object(f_helv, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        register_resource(doc, page.xref, "ColorSpace", "CSspot", f"{cs_spot} 0 R")
        register_resource(doc, page.xref, "ColorSpace", "CSall", f"{cs_all} 0 R")
        register_resource(doc, page.xref, "Font", "F1", f"{f_helv} 0 R")

        stream = (
            b"q /CSspot cs 1 scn 40 120 80 50 re f Q\n"
            b"BT /F1 14 Tf /CSspot cs 0.8 scn 40 80 Td (SPOT VECTOR TEXT) Tj ET\n"
            b"q 0.25 w /CSall CS 1 SCN 5 10 m 5 20 l S Q\n"
        )
        cont_xref = doc.get_new_xref()
        doc.update_object(cont_xref, "<<>>")
        doc.update_stream(cont_xref, stream)
        doc.xref_set_key(page.xref, "Contents", f"{cont_xref} 0 R")
        doc.save(src)
        doc.close()

        result = run_action_list(
            src,
            steps=[{"action": "convert_spots_to_cmyk", "params": {}}],
            output_path=out,
        )
        self.assertTrue(out.exists())
        self.assertIn("vectoriel", " ".join(l["message"] for l in result["logs"]).lower())

        out_doc = fitz.open(out)
        try:
            out_page = out_doc[0]
            self.assertIn("SPOT VECTOR TEXT", out_page.get_text())
            self.assertGreaterEqual(len(out_page.get_drawings()), 2)
            self.assertEqual(len(out_page.get_images()), 0)
            cs_spot_t, _ = out_doc.xref_get_key(out_page.xref, "Resources/ColorSpace/CSspot")
            self.assertEqual(cs_spot_t, "null")
            res_cs = out_doc.xref_get_key(out_page.xref, "Resources/ColorSpace")[1]
            self.assertIn("CSall", res_cs)
            combined_stream = b"\n".join(out_doc.xref_stream(x) for x in out_page.get_contents())
            self.assertIn(b"k", combined_stream)
            self.assertIn(b"/CSall", combined_stream)
        finally:
            out_doc.close()

        from engine.inspector_editor import get_page_separations_info
        seps_after = get_page_separations_info(out, page_num=1)["plates"]
        self.assertFalse(any("PANTONE 185 C" in p["name"] for p in seps_after))

    def test_multi_hotfolder_and_status_routing_api(self) -> None:
        import shutil
        client = server.app.test_client()

        r_add = client.post(
            "/api/hotfolder/folders",
            json={
                "name": "ClientUrgent",
                "action_list_id": "add_crop_marks_only",
                "profile_id": "offset_cmyk_300",
                "route_by_status": True,
                "enabled": True,
            },
        )
        self.assertEqual(r_add.status_code, 200)
        folder = r_add.get_json()["folder"]
        fid = folder["id"]
        self.assertTrue(Path(folder["input_dir"]).is_dir())
        self.assertTrue(Path(folder["output_dir"]).is_dir())

        r_upd = client.post(
            f"/api/hotfolder/folders/{fid}",
            json={"name": "ClientUrgentV2", "route_by_status": True},
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertEqual(r_upd.get_json()["folder"]["name"], "ClientUrgentV2")

        # 1) Defective PDF still fails offset_coated_300 after add_crop_marks -> Sortie/Erreurs
        bad_drop = Path(folder["input_dir"]) / "bad_job.pdf"
        shutil.copy2(self.sample_pdf, bad_drop)
        entries_bad = server.HOTFOLDER.scan_once(require_stability=False)
        self.assertEqual(len(entries_bad), 1)
        self.assertEqual(entries_bad[0]["folder_id"], fid)
        self.assertEqual(entries_bad[0]["route_folder"], "Erreurs")
        self.assertEqual(
            Path(entries_bad[0]["output_path"]).parent.resolve(),
            (Path(folder["output_dir"]) / "Erreurs").resolve(),
        )
        self.assertTrue(Path(entries_bad[0]["output_path"]).exists())

        # 2) Clean CMYK 300dpi A4 PDF with bleed -> Sortie/Conformes
        clean_pdf = Path(self.tmp_dir.name) / "clean_ok.pdf"
        cdoc = fitz.open()
        w_pt, h_pt = 216 * 72.0 / 25.4, 303 * 72.0 / 25.4
        cpage = cdoc.new_page(width=w_pt, height=h_pt)
        mb = cpage.mediabox
        m = 3.0 * 72.0 / 25.4
        cpage.set_trimbox(fitz.Rect(mb.x0 + m, mb.y0 + m, mb.x1 - m, mb.y1 - m))
        cpage.set_bleedbox(mb)
        cpage.draw_rect(mb, fill=(0.5, 0.0, 0.0, 0.0), color=None)
        cdoc.save(clean_pdf)
        cdoc.close()

        clean_drop = Path(folder["input_dir"]) / "clean_job.pdf"
        shutil.copy2(clean_pdf, clean_drop)
        entries_ok = server.HOTFOLDER.scan_once(require_stability=False)
        self.assertEqual(len(entries_ok), 1)
        self.assertEqual(entries_ok[0]["route_folder"], "Conformes")
        self.assertEqual(
            Path(entries_ok[0]["output_path"]).parent.resolve(),
            (Path(folder["output_dir"]) / "Conformes").resolve(),
        )

        r_del = client.delete(f"/api/hotfolder/folders/{fid}")
        self.assertEqual(r_del.status_code, 200)
        st_after = client.get("/api/hotfolder/status").get_json()
        self.assertFalse(any(f["id"] == fid for f in st_after.get("folders", [])))

    def test_move_align_elements_and_safe_margin_check(self) -> None:
        from engine.pdf_object_editor import extract_editable_page_objects, register_resource

        src = Path(self.tmp_dir.name) / "safe_move.pdf"
        doc = fitz.open()
        page = doc.new_page(width=200, height=200)
        page.set_trimbox(fitz.Rect(10, 10, 190, 190))
        page.set_bleedbox(page.mediabox)
        f_helv = doc.get_new_xref()
        doc.update_object(f_helv, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        register_resource(doc, page.xref, "Font", "F1", f"{f_helv} 0 R")

        # Text too close to left TrimBox edge (x=12.5 inside Trim x0=10 -> 0.88 mm < 3 mm)
        # Plus an adjacent CMYK vector box that must stay unmoved when moving the text
        stream = (
            b"BT /F1 12 Tf 0 0 0 1 k 12.5 160 Td (Trop proche) Tj ET\n"
            b"q 0 0.8 0 0 k 80 60 40 40 re f Q\n"
        )
        cx = doc.get_new_xref()
        doc.update_object(cx, "<<>>")
        doc.update_stream(cx, stream)
        doc.xref_set_key(page.xref, "Contents", f"{cx} 0 R")
        doc.save(src)
        doc.close()

        prof = BUILTIN_PROFILES["offset_cmyk_300"]
        rep_before = analyze_pdf(src, prof, include_objects=False)
        safe_issues = [i for i in rep_before["issues"] if i["code"] == "SAFE_MARGIN_VIOLATION"]
        self.assertGreaterEqual(len(safe_issues), 1)

        els_before = extract_editable_page_objects(src, 1)["elements"]
        txt_el = next(e for e in els_before if e["type"] == "text")
        vec_el = next(e for e in els_before if e["type"] == "vector")
        vec_bbox_before = list(vec_el["bbox_pt"])

        client = server.app.test_client()
        r_safe = client.post(
            "/api/inspector/move-elements",
            json={
                "path": str(src),
                "page": 1,
                "profile_id": "offset_cmyk_300",
                "element_ids": [txt_el["id"]],
                "align_mode": "safe_inside",
                "safe_margin_mm": 3.0,
            },
        )
        self.assertEqual(r_safe.status_code, 200)
        d_safe = r_safe.get_json()
        self.assertEqual(d_safe["moved_count"], 1)
        self.assertGreater(d_safe["dx_mm"], 1.5)
        self.assertEqual(
            [i for i in d_safe["analysis"]["issues"] if i["code"] == "SAFE_MARGIN_VIOLATION"],
            [],
        )

        # Adjacent vector must not have moved
        els_mid = d_safe["elements"]["elements"]
        vec_mid = next(e for e in els_mid if e["type"] == "vector")
        for a, b in zip(vec_bbox_before, vec_mid["bbox_pt"]):
            self.assertAlmostEqual(a, b, places=1)

        # Explicit delta move in mm on the vector element
        r_delta = client.post(
            "/api/inspector/move-elements",
            json={
                "path": d_safe["output_path"],
                "page": 1,
                "profile_id": "offset_cmyk_300",
                "element_ids": [vec_mid["id"]],
                "dx_mm": 5.0,
                "dy_mm": -3.0,
            },
        )
        self.assertEqual(r_delta.status_code, 200)
        d_delta = r_delta.get_json()
        vec_after = next(e for e in d_delta["elements"]["elements"] if e["type"] == "vector")
        pt_dx = 5.0 * 72.0 / 25.4
        pt_dy = -3.0 * 72.0 / 25.4
        self.assertAlmostEqual(vec_after["bbox_pt"][0] - vec_mid["bbox_pt"][0], pt_dx, delta=0.5)
        self.assertAlmostEqual(vec_after["bbox_pt"][1] - vec_mid["bbox_pt"][1], pt_dy, delta=0.5)

    def test_barcode_and_qr_detection_and_pure_black_fix(self) -> None:
        from PIL import Image
        import io
        import numpy as np
        from engine.barcode_checker import detect_page_barcodes

        src = Path(self.tmp_dir.name) / "barcodes_rgb.pdf"
        out = Path(self.tmp_dir.name) / "barcodes_fixed.pdf"
        doc = fitz.open()
        page = doc.new_page(width=320, height=260)
        page.set_trimbox(fitz.Rect(15, 15, 305, 245))
        page.set_bleedbox(page.mediabox)

        # 1) RGB vector 1D barcode (20 thin vertical bars)
        bar_cmds = [b"q 0 0 0 rg"]
        for k in range(20):
            bx = 30 + k * 4.0
            bw = 1.6 if (k % 2 == 0) else 2.4
            bar_cmds.append(f"{bx} 170 {bw} 45 re f".encode("latin1"))
        bar_cmds.append(b"Q\n")
        cx = doc.get_new_xref()
        doc.update_object(cx, "<<>>")
        doc.update_stream(cx, b"\n".join(bar_cmds))
        doc.xref_set_key(page.xref, "Contents", f"{cx} 0 R")

        # 2) RGB raster 21x21 QR code with genuine 1:1:3:1:1 corner finder patterns
        qr = np.zeros((21, 21), dtype=np.uint8)
        def _finder(r0: int, c0: int) -> None:
            qr[r0 : r0 + 7, c0 : c0 + 7] = 1
            qr[r0 + 1 : r0 + 6, c0 + 1 : c0 + 6] = 0
            qr[r0 + 2 : r0 + 5, c0 + 2 : c0 + 5] = 1
        _finder(0, 0)
        _finder(0, 14)
        _finder(14, 0)
        for idx_t in range(8, 13):
            qr[6, idx_t] = 1 if idx_t % 2 == 0 else 0
            qr[idx_t, 6] = 1 if idx_t % 2 == 0 else 0
        qr[9:19, 9:19] = ((np.indices((10, 10)).sum(axis=0)) % 2 == 0).astype(np.uint8)
        qr_big = np.repeat(np.repeat(np.where(qr > 0, 0, 255).astype(np.uint8), 4, axis=0), 4, axis=1)
        rgb_qr = np.stack([qr_big, qr_big, qr_big], axis=2)
        buf = io.BytesIO()
        Image.fromarray(rgb_qr).save(buf, format="PNG")
        page.insert_image(fitz.Rect(160, 40, 244, 124), stream=buf.getvalue())

        doc.save(src)
        doc.close()

        prof = BUILTIN_PROFILES["offset_cmyk_300"]
        rep_before = analyze_pdf(src, prof, include_objects=False)
        bc_errors = [i for i in rep_before["issues"] if i["code"] == "BARCODE_NOT_PURE_BLACK"]
        self.assertEqual(len(bc_errors), 2)

        result = run_action_list(
            src,
            steps=[{"action": "fix_barcodes_pure_black", "params": {}}],
            output_path=out,
        )
        self.assertTrue(out.exists())

        out_doc = fitz.open(out)
        try:
            detected_after = detect_page_barcodes(out_doc, 1)
            self.assertEqual(len(detected_after), 2)
            for bc in detected_after:
                self.assertTrue(bc["is_pure_black"], f"Barcode not pure black after fix: {bc}")
                if bc["source"] == "vector":
                    self.assertTrue(bc["is_overprint"])
        finally:
            out_doc.close()

        rep_after = analyze_pdf(out, prof, include_objects=False)
        self.assertEqual(
            [i for i in rep_after["issues"] if i["code"] in ("BARCODE_NOT_PURE_BLACK", "BARCODE_KNOCKOUT")],
            [],
        )

    def test_inline_text_edit_and_outline_fonts_vectorization(self) -> None:
        from engine.pdf_object_editor import extract_editable_page_objects, register_resource

        src = Path(self.tmp_dir.name) / "text_edit_outline.pdf"
        out_outline = Path(self.tmp_dir.name) / "text_outlined.pdf"
        doc = fitz.open()
        page = doc.new_page(width=260, height=180)
        page.set_trimbox(fitz.Rect(10, 10, 250, 170))
        page.set_bleedbox(page.mediabox)

        f_helv = doc.get_new_xref()
        doc.update_object(f_helv, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        cs_spot = doc.get_new_xref()
        doc.update_object(
            cs_spot,
            "[ /Separation /PANTONE#20485#20C /DeviceCMYK << /FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [0 0.95 1 0] /N 1 >> ]",
        )
        register_resource(doc, page.xref, "Font", "F1", f"{f_helv} 0 R")
        register_resource(doc, page.xref, "ColorSpace", "CSspot", f"{cs_spot} 0 R")

        stream = (
            b"BT /F1 16 Tf 0 0.8 0.8 0 k 30 120 Td (Prix 19 EUR) Tj ET\n"
            b"BT /F1 16 Tf /CSspot cs 1 scn 30 70 Td (PROMO) Tj ET\n"
        )
        cx = doc.get_new_xref()
        doc.update_object(cx, "<<>>")
        doc.update_stream(cx, stream)
        doc.xref_set_key(page.xref, "Contents", f"{cx} 0 R")
        doc.save(src)
        doc.close()

        els = extract_editable_page_objects(src, 1)["elements"]
        prix_el = next(e for e in els if e["type"] == "text" and "Prix 19" in e["text"])

        client = server.app.test_client()
        r_ed = client.post(
            "/api/inspector/edit-element-text",
            json={
                "path": str(src),
                "page": 1,
                "profile_id": "offset_cmyk_300",
                "element_id": prix_el["id"],
                "new_text": "Prix 24 EUR",
            },
        )
        self.assertEqual(r_ed.status_code, 200)
        d_ed = r_ed.get_json()
        self.assertEqual(d_ed["font_mode"], "preserved")
        edited_pdf = Path(d_ed["output_path"])

        ed_doc = fitz.open(edited_pdf)
        try:
            txt_after = ed_doc[0].get_text()
            self.assertIn("Prix 24 EUR", txt_after)
            self.assertIn("PROMO", txt_after)
            self.assertNotIn("Prix 19 EUR", txt_after)
        finally:
            ed_doc.close()

        # Now outline all fonts to crisp Bezier vector paths
        run_action_list(
            edited_pdf,
            steps=[{"action": "outline_fonts", "params": {}}],
            output_path=out_outline,
        )
        self.assertTrue(out_outline.exists())
        o_doc = fitz.open(out_outline)
        try:
            o_page = o_doc[0]
            self.assertEqual(o_page.get_text().strip(), "")
            self.assertEqual(o_page.get_fonts(), [])
            self.assertGreaterEqual(len(o_page.get_drawings()), 10)
            # Spot color for PROMO must still be preserved in the outlined streams
            combined = b"\n".join(o_doc.xref_stream(x) for x in o_page.get_contents())
            self.assertIn(b"/CSspot", combined)
        finally:
            o_doc.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
