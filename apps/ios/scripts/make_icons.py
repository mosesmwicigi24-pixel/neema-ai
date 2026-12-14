#!/usr/bin/env python3
"""Renders the apps' icons from Neema's favicon (apps/web/src/app/favicon.ico:
the white and orange speech bubbles with the smile, on indigo #210280), so the
icon a phone shows on install is the one the dashboard's tab shows (owner,
2026-12-14: "make the icon that shows when you install be the favicon").

The favicon is 256 px, so it is not simply enlarged: each colour's area is
traced from it, enlarged smoothly and given a sharp anti-aliased edge, which
keeps the three flat colours crisp at 1024 px.

  iOS   NeemaApp/Assets.xcassets/AppIcon.appiconset/icon-1024.png   opaque 1024 × 1024
        NeemaApp/Assets.xcassets/LaunchIcon.imageset/launch@2x.png  240 × 240, a rounded square on transparency
        NeemaApp/Assets.xcassets/LaunchIcon.imageset/launch@3x.png  360 × 360
  Android app/src/main/res/drawable-nodpi/ic_launcher_foreground.png  432 × 432 (108 dp), the bubbles on transparency
          app/src/main/res/drawable-nodpi/ic_launcher_monochrome.png  432 × 432, a one-colour silhouette for themed icons
          (the adaptive icon's background is @color/neema_icon_indigo)

Needs Pillow: `python3 apps/ios/scripts/make_icons.py`.
"""
import os

from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
FAVICON = os.path.join(ROOT, "apps", "web", "src", "app", "favicon.ico")
ASSETS = os.path.join(ROOT, "apps", "ios", "NeemaApp", "Assets.xcassets")
ANDROID_RES = os.path.join(ROOT, "apps", "android", "app", "src", "main", "res", "drawable-nodpi")

INDIGO = (33, 2, 128)
WHITE = (253, 253, 253)
ORANGE = (252, 99, 1)
PALETTE = (INDIGO, WHITE, ORANGE)


def _dist(p, c):
    return sum((p[k] - c[k]) ** 2 for k in range(3)) ** 0.5


def _mask(src: Image.Image, colour, size: int) -> Image.Image:
    """Where `colour` is, at `size` px, with a crisp anti-aliased edge."""
    w, h = src.size
    px = src.load()
    others = [c for c in PALETTE if c != colour]
    m = Image.new("L", (w, h))
    mp = m.load()
    for y in range(h):
        for x in range(w):
            p = px[x, y]
            d = _dist(p, colour)
            do = min(_dist(p, c) for c in others)
            mp[x, y] = int(255 * do / (d + do)) if d + do else 0
    big = m.resize((size, size), Image.BICUBIC).filter(ImageFilter.GaussianBlur(size / 850))
    return big.point(lambda v: 0 if v < 100 else 255 if v > 156 else int((v - 100) * 255 / 56))


def masks(size: int):
    src = Image.open(FAVICON).convert("RGB")
    return _mask(src, ORANGE, size), _mask(src, WHITE, size)


def icon(size: int) -> Image.Image:
    """The favicon, opaque, at `size` px."""
    orange, white = masks(size)
    out = Image.new("RGB", (size, size), INDIGO)
    out.paste(ORANGE, (0, 0), orange)
    out.paste(WHITE, (0, 0), white)
    return out


def rounded(img: Image.Image, radius_frac: float = 0.2237) -> Image.Image:
    size = img.size[0]
    m = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size * 4 - 1, size * 4 - 1), radius=int(size * 4 * radius_frac), fill=255)
    out = img.convert("RGBA")
    out.putalpha(m.resize((size, size), Image.LANCZOS))
    return out


def android_layers(canvas: int = 432):
    """The adaptive icon's foreground and monochrome layers: the favicon's
    bubbles without their indigo, scaled so the favicon's square fills the
    72 dp a launcher shows of the 108 dp canvas (its marks stay well inside
    the 66 dp safe zone)."""
    inner = canvas * 72 // 108
    orange, white = masks(inner)
    fg = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    fg.paste(ORANGE + (255,), (0, 0), orange)
    fg.paste(WHITE + (255,), (0, 0), white)
    mono_alpha = Image.new("L", (inner, inner), 0)
    mono_alpha.paste(255, (0, 0), orange)
    mono_alpha.paste(255, (0, 0), white)
    mono = Image.new("RGBA", (inner, inner), (255, 255, 255, 0))
    mono.putalpha(mono_alpha)
    off = (canvas - inner) // 2
    out_fg = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    out_fg.paste(fg, (off, off), fg)
    out_mono = Image.new("RGBA", (canvas, canvas), (255, 255, 255, 0))
    out_mono.paste(mono, (off, off), mono)
    return out_fg, out_mono


def main():
    app_icon = icon(1024)
    app_icon.save(os.path.join(ASSETS, "AppIcon.appiconset", "icon-1024.png"), optimize=True)
    for scale, px in (("2x", 240), ("3x", 360)):
        rounded(app_icon.resize((px, px), Image.LANCZOS)).save(
            os.path.join(ASSETS, "LaunchIcon.imageset", f"launch@{scale}.png"), optimize=True)
    os.makedirs(ANDROID_RES, exist_ok=True)
    fg, mono = android_layers()
    fg.save(os.path.join(ANDROID_RES, "ic_launcher_foreground.png"), optimize=True)
    mono.save(os.path.join(ANDROID_RES, "ic_launcher_monochrome.png"), optimize=True)
    print("icons rendered from", os.path.relpath(FAVICON, ROOT))


if __name__ == "__main__":
    main()
