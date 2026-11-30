#!/usr/bin/env python3
"""render.py: turn the cell dump of `rabble-tui --example shot` into a PNG, for the README.

Usage:  python3 -I shots/render.py CELLS.jsonl OUT.png

Input is one JSON object per terminal cell: {"x","y","ch","fg","bg"}, colours as [r,g,b] or null. A null
colour means "the terminal's default", which here is the palette's `bg` (foreground: `text`), read from
the Grimoire's palette data so no colour is typed in this file.

Geometry, all in pixels: one cell is CELL_W by CELL_H, which is a 10 pt monospace face at a 1:2 cell ratio
(close to kitty's 2.3), and the image is padded by PAD on every side.
"""
import json
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

PALETTE_FILE = Path(__file__).resolve().parents[3] / "RaBbLE-Grimoire" / "registry" / "palette" / "rabble.palette.json"
CELL_W, CELL_H, PAD, FONT_PX = 10, 20, 16, 16

# Monospace faces to try, in order; the first that has a glyph draws it. Adwaita Mono comes first because it
# has the octant glyphs (U+1CD00) the face is drawn with; the others cover text and ▰ ▱ ▸ if it lacks one.
FONT_FILES = (
    "/usr/share/fonts/adwaita-mono-fonts/AdwaitaMono-Regular.ttf",
    "/usr/share/fonts/jetbrains-mono-fonts/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono.ttf",
    "/usr/share/fonts/google-noto-vf/NotoSansMono[wght].ttf",
)


def palette_rgb(name):
    """Return the palette colour `name` as an (r, g, b) tuple."""
    hexval = json.loads(PALETTE_FILE.read_text())["colors"][name]["hex"].lstrip("#")
    return tuple(int(hexval[i:i + 2], 16) for i in (0, 2, 4))


def has_glyph(font, ch):
    """True if the font draws `ch` as something other than its missing-glyph box."""
    return font.getmask(ch).getbbox() is not None and font.getmask(ch) != font.getmask("￿")


def main(cells_path, out_path):
    cells = [json.loads(line) for line in Path(cells_path).read_text().splitlines() if line.strip()]
    cols = max(c["x"] for c in cells) + 1
    rows = max(c["y"] for c in cells) + 1
    default_bg, default_fg = palette_rgb("bg"), palette_rgb("text")
    fonts = [ImageFont.truetype(f, FONT_PX) for f in FONT_FILES if Path(f).exists()]

    image = Image.new("RGB", (cols * CELL_W + 2 * PAD, rows * CELL_H + 2 * PAD), default_bg)
    draw = ImageDraw.Draw(image)
    for cell in cells:
        left = PAD + cell["x"] * CELL_W
        top = PAD + cell["y"] * CELL_H
        if cell["bg"]:
            draw.rectangle([left, top, left + CELL_W - 1, top + CELL_H - 1], fill=tuple(cell["bg"]))
        ch = cell["ch"]
        if ch.strip():
            font = next((f for f in fonts if has_glyph(f, ch)), fonts[0])
            draw.text((left, top + 1), ch, font=font, fill=tuple(cell["fg"]) if cell["fg"] else default_fg)
    image.save(out_path, optimize=True)
    print(f"{out_path}: {image.size[0]}x{image.size[1]} px, {cols}x{rows} cells")


if __name__ == "__main__":
    main(*sys.argv[1:3])
