"""
Generate the macOS AppIcon.icns for PrintGuard Pro Standalone.
Draws a crisp 1024x1024 dark indigo squircle with a geometric PG monogram,
registration mark accent, and 4 CMYK prepress dots, then runs `iconutil`.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Tuple

from PIL import Image, ImageDraw, ImageFilter

_CMYK_DOTS: List[Tuple[int, int, int, int]] = [
    (0, 174, 239, 255),   # Cyan
    (236, 0, 140, 255),   # Magenta
    (255, 242, 0, 255),   # Yellow
    (30, 41, 59, 255),    # Key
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


def _draw_pg_monogram(draw: ImageDraw.ImageDraw) -> None:
    """Draw a crisp, resolution-independent PG monogram using geometric primitives."""
    white = (248, 250, 252, 255)
    accent = (96, 165, 250, 255)
    bg_inner = (22, 42, 92, 255)

    # Letter P (left side)
    # Stem
    draw.rounded_rectangle([244, 286, 314, 674], radius=24, fill=white)
    # Bowl outer
    draw.rounded_rectangle([244, 286, 474, 510], radius=112, fill=white)
    # Bowl cutout
    draw.rounded_rectangle([314, 354, 404, 442], radius=44, fill=bg_inner)

    # Letter G (right side)
    g_box = [516, 286, 780, 674]
    draw.arc(g_box, start=38, end=322, fill=accent, width=68)
    # Horizontal bar of G
    draw.rounded_rectangle([646, 464, 780, 530], radius=22, fill=accent)
    # Vertical serif closure of G
    draw.rounded_rectangle([712, 464, 780, 616], radius=24, fill=accent)


def generate_app_icon_png(output_png: Path) -> Path:
    """Render the 1024x1024 master PNG icon."""
    size = 1024
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # macOS Big Sur+ squircle safe bounds (~100px padding)
    pad = 100
    box = [pad, pad, size - pad, size - pad]
    radius = 188

    # Drop shadow
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([pad, pad + 18, size - pad, size - pad + 18], radius=radius, fill=(2, 6, 23, 145))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=28))
    canvas.alpha_composite(shadow)

    # Rounded icon mask
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle(box, radius=radius, fill=255)

    grad = _make_vertical_gradient(
        (size, size),
        top_rgba=(30, 58, 138, 255),     # #1E3A8A
        bottom_rgba=(15, 23, 42, 255),   # #0F172A
    )
    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    tile.paste(grad, (0, 0), mask)

    # Subtle radial highlight at top
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([212, 60, 812, 460], fill=(96, 165, 250, 55))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=50))
    tile.alpha_composite(glow)
    # Re-clip to squircle mask
    clipped = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    clipped.paste(tile, (0, 0), mask)

    # Subtle crisp inner border
    bd = ImageDraw.Draw(clipped)
    bd.rounded_rectangle(
        [pad + 2, pad + 2, size - pad - 2, size - pad - 2],
        radius=radius - 2,
        outline=(147, 197, 253, 110),
        width=5,
    )

    # Prepress registration crosshair mark in top-left corner
    reg_cx, reg_cy = 238, 214
    reg_col = (147, 197, 253, 130)
    bd.ellipse([reg_cx - 22, reg_cy - 22, reg_cx + 22, reg_cy + 22], outline=reg_col, width=4)
    bd.line([(reg_cx - 32, reg_cy), (reg_cx + 32, reg_cy)], fill=reg_col, width=4)
    bd.line([(reg_cx, reg_cy - 32), (reg_cx, reg_cy + 32)], fill=reg_col, width=4)

    # PG monogram
    _draw_pg_monogram(bd)

    # Bottom CMYK prepress strip
    pill_box = [322, 744, 702, 834]
    bd.rounded_rectangle(pill_box, radius=45, fill=(15, 23, 42, 210), outline=(148, 163, 184, 75), width=3)
    dot_r = 22
    start_x = 392
    gap = 80
    dot_y = 789
    for idx, col in enumerate(_CMYK_DOTS):
        cx = start_x + idx * gap
        bd.ellipse(
            [cx - dot_r - 4, dot_y - dot_r - 4, cx + dot_r + 4, dot_y + dot_r + 4],
            fill=(255, 255, 255, 220),
        )
        bd.ellipse([cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r], fill=col)

    canvas.alpha_composite(clipped)
    output_png = Path(output_png)
    output_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(output_png), format="PNG")
    return output_png


def generate_icns(output_icns: Path) -> Path:
    """Create a multi-resolution `.icns` file from the generated PNG using `iconutil`."""
    output_icns = Path(output_icns)
    output_icns.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="pg_icon_") as tmp:
        tmp_dir = Path(tmp)
        master_png = tmp_dir / "master_1024.png"
        generate_app_icon_png(master_png)

        if sys.platform != "darwin" or not shutil.which("iconutil"):
            shutil.copy2(master_png, output_icns)
            return output_icns

        iconset_dir = tmp_dir / "AppIcon.iconset"
        iconset_dir.mkdir(parents=True, exist_ok=True)
        master_img = Image.open(master_png).convert("RGBA")

        sizes = [
            ("icon_16x16.png", 16),
            ("icon_16x16@2x.png", 32),
            ("icon_32x32.png", 32),
            ("icon_32x32@2x.png", 64),
            ("icon_128x128.png", 128),
            ("icon_128x128@2x.png", 256),
            ("icon_256x256.png", 256),
            ("icon_256x256@2x.png", 512),
            ("icon_512x512.png", 512),
            ("icon_512x512@2x.png", 1024),
        ]
        for filename, px in sizes:
            resized = master_img if px == 1024 else master_img.resize((px, px), Image.Resampling.LANCZOS)
            resized.save(str(iconset_dir / filename), format="PNG")

        res = subprocess.run(
            ["iconutil", "-c", "icns", str(iconset_dir), "-o", str(output_icns)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode != 0 or not output_icns.exists():
            raise RuntimeError(f"iconutil failed: {res.stderr or res.stdout}")
    return output_icns


def generate_ico(output_ico: Path) -> Path:
    """Create a multi-resolution Windows `.ico` file from the rendered 1024x1024 PNG."""
    output_ico = Path(output_ico)
    output_ico.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pg_ico_") as tmp:
        master_png = Path(tmp) / "master_1024.png"
        generate_app_icon_png(master_png)
        with Image.open(master_png) as im:
            im.convert("RGBA").save(
                str(output_ico),
                format="ICO",
                sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
            )
    return output_ico


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate PrintGuard Pro AppIcon (.icns / .ico / .png)")
    parser.add_argument("--out", required=True, type=Path, help="Destination .icns, .ico, or .png path")
    args = parser.parse_args()
    ext = args.out.suffix.lower()
    if ext == ".png":
        generate_app_icon_png(args.out)
    elif ext == ".ico":
        generate_ico(args.out)
    else:
        generate_icns(args.out)
    print(f"Generated icon: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
