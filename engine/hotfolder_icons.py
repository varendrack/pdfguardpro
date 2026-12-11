"""
macOS Hotfolder Icon Generator & Desktop Integration (PrintGuard Pro).
Generates expressive 512x512 folder icons for `PrintGuard - Dépôt` (input) and
`PrintGuard - Sortie` (output), applies them to the underlying Application Support
folders via AppKit NSWorkspace, and creates Desktop symlinks for Finder access
without exposing launchd to macOS TCC Desktop permission blocks.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter

from .platform_utils import get_data_dir, get_desktop_dir, subprocess_no_window_kwargs

DESKTOP_INPUT_NAME = "PrintGuard - Dépôt"
DESKTOP_OUTPUT_NAME = "PrintGuard - Sortie"

_PALETTES: Dict[str, Dict[str, Tuple[int, int, int, int]]] = {
    "depot": {
        "back": (29, 78, 216, 255),       # #1D4ED8
        "top": (59, 130, 246, 255),       # #3B82F6
        "bottom": (30, 64, 175, 255),     # #1E40AF
        "highlight": (147, 197, 253, 180),
        "glyph": (255, 255, 255, 245),
        "badge_fg": (29, 78, 216, 255),
    },
    "sortie": {
        "back": (4, 120, 87, 255),        # #047857
        "top": (16, 185, 129, 255),       # #10B981
        "bottom": (4, 120, 87, 255),      # #047857
        "highlight": (167, 243, 208, 180),
        "glyph": (255, 255, 255, 245),
        "badge_fg": (4, 120, 87, 255),
    },
}

_CMYK_DOTS: List[Tuple[int, int, int, int]] = [
    (0, 174, 239, 255),   # Cyan #00AEEF
    (236, 0, 140, 255),   # Magenta #EC008C
    (255, 242, 0, 255),   # Yellow #FFF200
    (30, 41, 59, 255),    # Key #1E293B
]


def _make_vertical_gradient(
    size: Tuple[int, int],
    top_rgba: Tuple[int, int, int, int],
    bottom_rgba: Tuple[int, int, int, int],
) -> Image.Image:
    w, h = size
    grad = Image.new("RGBA", (1, h))
    px = grad.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = tuple(
            int(round(top_rgba[c] + (bottom_rgba[c] - top_rgba[c]) * t))
            for c in range(4)
        )
    return grad.resize((w, h), Image.Resampling.BILINEAR)


def _draw_depot_glyph(draw: ImageDraw.ImageDraw, cx: int, cy: int, color: Tuple[int, int, int, int]) -> None:
    """Draw a bold downward drop-in arrow pointing into an open inbox tray."""
    # Downward arrow shaft
    shaft_w = 56
    shaft_top = cy - 125
    shaft_bot = cy + 20
    draw.rounded_rectangle(
        [cx - shaft_w // 2, shaft_top, cx + shaft_w // 2, shaft_bot],
        radius=16,
        fill=color,
    )
    # Arrowhead
    head_half_w = 110
    head_top = cy - 10
    head_tip = cy + 100
    draw.polygon(
        [(cx - head_half_w, head_top), (cx + head_half_w, head_top), (cx, head_tip)],
        fill=color,
    )
    # Open inbox tray below arrow
    tray_left = cx - 155
    tray_right = cx + 155
    tray_top = cy + 75
    tray_bot = cy + 160
    stroke = 34
    # Left wall
    draw.rounded_rectangle([tray_left, tray_top, tray_left + stroke, tray_bot], radius=14, fill=color)
    # Right wall
    draw.rounded_rectangle([tray_right - stroke, tray_top, tray_right, tray_bot], radius=14, fill=color)
    # Bottom bar
    draw.rounded_rectangle([tray_left, tray_bot - stroke, tray_right, tray_bot], radius=14, fill=color)


def _draw_sortie_glyph(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    circle_color: Tuple[int, int, int, int],
    check_color: Tuple[int, int, int, int],
) -> None:
    """Draw a bold circular badge with a crisp prepress approval checkmark."""
    r = 148
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=circle_color)
    # Crisp checkmark inside badge
    pts = [
        (cx - 72, cy + 6),
        (cx - 20, cy + 58),
        (cx + 78, cy - 52),
    ]
    draw.line(pts, fill=check_color, width=36, joint="curve")
    # Rounded end caps on checkmark ends
    cap_r = 17
    for px, py in (pts[0], pts[1], pts[2]):
        draw.ellipse([px - cap_r, py - cap_r, px + cap_r, py + cap_r], fill=check_color)


def generate_folder_icon_png(kind: str, output_png: Path) -> Path:
    """
    Generate an expressive 512x512 RGBA folder icon PNG (`kind` in {'depot', 'sortie'}).
    Rendered at 1024x1024 and downsampled with LANCZOS for crisp edges.
    """
    if kind not in _PALETTES:
        raise ValueError(f"Unsupported icon kind: {kind!r}")
    pal = _PALETTES[kind]

    size = 1024
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 1. Soft drop shadow beneath folder
    shadow_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    sd.rounded_rectangle([74, 214, 950, 882], radius=68, fill=(0, 0, 0, 120))
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=24))
    canvas.alpha_composite(shadow_layer)

    # 2. Back plate + top-left macOS folder tab
    back_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(back_layer)
    bd.rounded_rectangle([74, 152, 430, 320], radius=44, fill=pal["back"])
    bd.rounded_rectangle([74, 206, 950, 868], radius=64, fill=pal["back"])
    canvas.alpha_composite(back_layer)

    # 3. Subtle white document edge peeking out between back plate and front flap
    paper_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    pd = ImageDraw.Draw(paper_layer)
    pd.rounded_rectangle([118, 232, 906, 360], radius=24, fill=(248, 250, 252, 230))
    canvas.alpha_composite(paper_layer)

    # 4. Front flap with vertical gradient and rounded mask
    flap_rect = (74, 266, 950, 868)
    flap_w = flap_rect[2] - flap_rect[0]
    flap_h = flap_rect[3] - flap_rect[1]
    grad = _make_vertical_gradient((flap_w, flap_h), pal["top"], pal["bottom"])
    mask = Image.new("L", (flap_w, flap_h), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, flap_w, flap_h], radius=64, fill=255)
    flap_img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    flap_img.paste(grad, (flap_rect[0], flap_rect[1]), mask)
    canvas.alpha_composite(flap_img)

    # 5. Subtle top highlight stroke along front flap
    hi_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi_layer)
    hd.rounded_rectangle(
        [76, 268, 948, 866],
        radius=62,
        outline=pal["highlight"],
        width=5,
    )
    canvas.alpha_composite(hi_layer)

    # 6. Center expressive emblem
    fg_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fg_layer)
    cx = size // 2
    cy = 562
    if kind == "depot":
        _draw_depot_glyph(fd, cx, cy, pal["glyph"])
    else:
        _draw_sortie_glyph(fd, cx, cy, pal["glyph"], pal["badge_fg"])

    # 7. Neat 4-dot CMYK prepress strip in bottom-right corner of the flap
    dot_r = 16
    dot_gap = 42
    start_x = 762
    dot_y = 812
    for idx, cmyk_col in enumerate(_CMYK_DOTS):
        dx = start_x + idx * dot_gap
        fd.ellipse(
            [dx - dot_r - 3, dot_y - dot_r - 3, dx + dot_r + 3, dot_y + dot_r + 3],
            fill=(255, 255, 255, 215),
        )
        fd.ellipse(
            [dx - dot_r, dot_y - dot_r, dx + dot_r, dot_y + dot_r],
            fill=cmyk_col,
        )

    canvas.alpha_composite(fg_layer)

    final_img = canvas.resize((512, 512), Image.Resampling.LANCZOS)
    output_png = Path(output_png)
    output_png.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(str(output_png), format="PNG")
    return output_png


def apply_macos_folder_icon(folder_path: Path, png_path: Path) -> bool:
    """Apply a PNG image as a custom Finder folder icon via AppKit NSWorkspace (JXA)."""
    if sys.platform != "darwin":
        return False
    folder_path = Path(folder_path)
    png_path = Path(png_path)
    if not folder_path.exists() or not png_path.exists():
        return False

    jxa_script = (
        "ObjC.import('AppKit');"
        "ObjC.import('Foundation');"
        "function run(argv) {"
        "  var img = $.NSImage.alloc.initWithContentsOfFile(argv[0]);"
        "  if (!img) return 'ERR_IMG';"
        "  var ok = $.NSWorkspace.sharedWorkspace.setIconForFileOptions(img, argv[1], 0);"
        "  if (ok) { $.NSWorkspace.sharedWorkspace.noteFileSystemChanged(argv[1]); }"
        "  return ok ? 'OK' : 'ERR_SET';"
        "}"
    )
    try:
        res = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", jxa_script, "--", str(png_path), str(folder_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return res.returncode == 0 and "OK" in (res.stdout or "")
    except Exception:
        return False


def _notify_finder_changed(path: Path) -> None:
    if sys.platform != "darwin":
        return
    try:
        subprocess.run(
            [
                "osascript",
                "-l",
                "JavaScript",
                "-e",
                "ObjC.import('AppKit'); function run(argv) { $.NSWorkspace.sharedWorkspace.noteFileSystemChanged(argv[0]); return 'OK'; }",
                "--",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        pass


def generate_folder_icon_ico(kind: str, output_ico: Path) -> Path:
    """Generate a multi-size Windows .ico folder icon from the rendered PNG."""
    output_ico = Path(output_ico)
    png_tmp = output_ico.with_suffix(".png")
    if not png_tmp.exists():
        generate_folder_icon_png(kind, png_tmp)
    output_ico.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(png_tmp) as im:
        im.convert("RGBA").save(
            str(output_ico),
            format="ICO",
            sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
        )
    return output_ico


def _create_windows_shortcut(lnk_path: Path, target_dir: Path, icon_ico: Path, description: str) -> bool:
    """Create a Windows Explorer `.lnk` shortcut with a custom `.ico` icon."""
    if sys.platform != "win32":
        return False
    import os as _os

    ps = (
        "$sh = New-Object -ComObject WScript.Shell; "
        "$sc = $sh.CreateShortcut($env:PG_LNK_PATH); "
        "$sc.TargetPath = $env:PG_LNK_TARGET; "
        "$sc.WorkingDirectory = $env:PG_LNK_TARGET; "
        "$sc.IconLocation = $env:PG_LNK_ICON; "
        "$sc.Description = $env:PG_LNK_DESC; "
        "$sc.Save()"
    )
    env = dict(_os.environ)
    env["PG_LNK_PATH"] = str(lnk_path)
    env["PG_LNK_TARGET"] = str(target_dir)
    env["PG_LNK_ICON"] = f"{icon_ico},0"
    env["PG_LNK_DESC"] = description
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            **subprocess_no_window_kwargs(),
        )
        return res.returncode == 0 and lnk_path.exists()
    except Exception:
        return False


def _apply_windows_folder_desktop_ini(folder_path: Path, icon_ico: Path) -> bool:
    """Write `desktop.ini` inside a Windows folder to customize its Explorer icon."""
    if sys.platform != "win32":
        return False
    try:
        ini = folder_path / "desktop.ini"
        ini.write_text(
            f"[.ShellClassInfo]\r\nIconResource={icon_ico},0\r\n",
            encoding="utf-8",
        )
        subprocess.run(
            ["attrib", "+s", "+h", str(ini)],
            capture_output=True,
            **subprocess_no_window_kwargs(),
        )
        subprocess.run(
            ["attrib", "+r", str(folder_path)],
            capture_output=True,
            **subprocess_no_window_kwargs(),
        )
        return True
    except Exception:
        return False


def setup_hotfolder_desktop(
    hotfolder_root: Path,
    desktop_dir: Optional[Path] = None,
    apply_icons: bool = True,
) -> Dict[str, Any]:
    """
    Create hotfolder directories (`Depot`, `Sortie`, `Archives`, `icons`),
    generate and apply custom folder icons, and create Desktop links
    `PrintGuard - Dépôt` and `PrintGuard - Sortie`.
    """
    root = Path(hotfolder_root)
    input_dir = root / "Depot"
    output_dir = root / "Sortie"
    archive_dir = root / "Archives"
    icons_dir = root / "icons"

    for d in (input_dir, output_dir, archive_dir, icons_dir):
        d.mkdir(parents=True, exist_ok=True)

    depot_png = generate_folder_icon_png("depot", icons_dir / "depot_icon.png")
    sortie_png = generate_folder_icon_png("sortie", icons_dir / "sortie_icon.png")

    warnings: List[str] = []
    icons_applied = False
    desk = Path(desktop_dir) if desktop_dir is not None else get_desktop_dir()

    if sys.platform == "win32":
        depot_ico = generate_folder_icon_ico("depot", icons_dir / "depot_icon.ico")
        sortie_ico = generate_folder_icon_ico("sortie", icons_dir / "sortie_icon.ico")
        if apply_icons:
            ok_in = _apply_windows_folder_desktop_ini(input_dir, depot_ico)
            ok_out = _apply_windows_folder_desktop_ini(output_dir, sortie_ico)
            icons_applied = bool(ok_in and ok_out)

        desk.mkdir(parents=True, exist_ok=True)
        desktop_input = desk / f"{DESKTOP_INPUT_NAME}.lnk"
        desktop_output = desk / f"{DESKTOP_OUTPUT_NAME}.lnk"
        links_ok = True
        for lnk_path, target_dir, ico_path, desc in (
            (desktop_input, input_dir, depot_ico, "Dossier Dépôt PrintGuard Pro"),
            (desktop_output, output_dir, sortie_ico, "Dossier Sortie PrintGuard Pro"),
        ):
            if not _create_windows_shortcut(lnk_path, target_dir, ico_path, desc):
                links_ok = False
                warnings.append(f"Impossible de créer le raccourci Bureau Windows : {lnk_path.name}")

        return {
            "ok": links_ok,
            "input_dir": str(input_dir),
            "output_dir": str(output_dir),
            "archive_dir": str(archive_dir),
            "desktop_input": str(desktop_input),
            "desktop_output": str(desktop_output),
            "desktop_links_ok": links_ok,
            "icons_applied": icons_applied,
            "warnings": warnings,
        }

    if apply_icons and sys.platform == "darwin":
        ok_in = apply_macos_folder_icon(input_dir, depot_png)
        ok_out = apply_macos_folder_icon(output_dir, sortie_png)
        icons_applied = bool(ok_in and ok_out)
        if not icons_applied:
            warnings.append("Les icônes macOS personnalisées n'ont pas pu être appliquées automatiquement.")

    desktop_input = desk / DESKTOP_INPUT_NAME
    desktop_output = desk / DESKTOP_OUTPUT_NAME
    links_ok = True

    for link_path, target_dir in ((desktop_input, input_dir), (desktop_output, output_dir)):
        try:
            if link_path.is_symlink():
                link_path.unlink()
                link_path.symlink_to(target_dir)
            elif link_path.exists():
                links_ok = False
                warnings.append(
                    f"« {link_path.name} » existe déjà sur le Bureau et n'est pas un lien PrintGuard Pro."
                )
            else:
                link_path.symlink_to(target_dir)
        except PermissionError:
            links_ok = False
            warnings.append(
                "Permission macOS refusée pour écrire sur le Bureau. "
                "Autorisez PrintGuard Pro dans Réglages Système → Confidentialité et sécurité → Fichiers et dossiers, "
                "ou lancez './install.command' dans le Terminal."
            )
        except OSError as exc:
            links_ok = False
            warnings.append(f"Impossible de créer le raccourci Bureau {link_path.name} : {exc}")

    if apply_icons and links_ok and sys.platform == "darwin":
        _notify_finder_changed(desk)

    return {
        "ok": links_ok,
        "input_dir": str(input_dir),
        "output_dir": str(output_dir),
        "archive_dir": str(archive_dir),
        "desktop_input": str(desktop_input),
        "desktop_output": str(desktop_output),
        "desktop_links_ok": links_ok,
        "icons_applied": icons_applied,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="PrintGuard Pro Hotfolder Icons & Desktop Setup")
    parser.add_argument("--setup", action="store_true", help="Create hotfolder dirs, icons, and Desktop links.")
    parser.add_argument(
        "--root",
        default=str(get_data_dir() / "hotfolder"),
        help="Hotfolder root directory.",
    )
    parser.add_argument(
        "--desktop",
        default=str(get_desktop_dir()),
        help="Desktop directory path.",
    )
    args = parser.parse_args()

    if args.setup:
        res = setup_hotfolder_desktop(Path(args.root), desktop_dir=Path(args.desktop), apply_icons=True)
        for warn in res.get("warnings", []):
            print(f"⚠️  {warn}", file=sys.stderr)
        print(f"✅ Dépôt  : {res['desktop_input']} -> {res['input_dir']}")
        print(f"✅ Sortie : {res['desktop_output']} -> {res['output_dir']}")
        return 0 if res.get("desktop_links_ok") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
