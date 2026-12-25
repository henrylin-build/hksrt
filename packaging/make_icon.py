"""Generate the HKSRT macOS .icns application icon using Pillow + iconutil."""

from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def _load_bold_font(size: int) -> ImageFont.FreeTypeFont:
    candidates = [
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size, index=1 if path.endswith(".ttc") else 0)
            except Exception:
                try:
                    return ImageFont.truetype(path, size=size, index=0)
                except Exception:
                    continue
    return ImageFont.load_default()


def render_master_icon(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(size * 0.06)
    radius = int(size * 0.22)
    # Dark obsidian rounded squircle background
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(15, 19, 28, 255),
        outline=(245, 158, 11, 255),
        width=max(4, int(size * 0.022)),
    )

    # Subtle inner amber top accent bar (subtitle motif)
    bar_w = int(size * 0.56)
    bar_h = int(size * 0.055)
    bar_x0 = (size - bar_w) // 2
    bar_y0 = int(size * 0.74)
    draw.rounded_rectangle(
        [bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + bar_h],
        radius=bar_h // 2,
        fill=(245, 158, 11, 240),
    )
    sub_w = int(size * 0.36)
    sub_h = int(size * 0.036)
    sub_x0 = (size - sub_w) // 2
    sub_y0 = int(size * 0.825)
    draw.rounded_rectangle(
        [sub_x0, sub_y0, sub_x0 + sub_w, sub_y0 + sub_h],
        radius=sub_h // 2,
        fill=(253, 224, 71, 200),
    )

    # Crisp bold "HK" monogram centered above subtitle bars
    font = _load_bold_font(int(size * 0.38))
    text = "HK"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (size - tw) // 2 - bbox[0]
    ty = int(size * 0.42) - th // 2 - bbox[1]
    draw.text((tx, ty), text, font=font, fill=(255, 255, 255, 255))
    return img


def build_icns(output_icns: Path) -> Path:
    iconset = output_icns.with_suffix(".iconset")
    if iconset.exists():
        shutil.rmtree(iconset)

    master = render_master_icon(1024)
    sizes = [(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512), (1024, 1024)]
    master.save(output_icns, format="ICNS", sizes=sizes)
    return output_icns


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "HKSRT.icns"
    build_icns(out)
    print("Generated icon:", out)
