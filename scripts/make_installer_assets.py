"""Generate r14 installer branding images (Chinese, brand palette from resource/assets/logo-big.png).

Outputs (written into scripts/installer_assets, committed with the repo):
  * wizard_side.bmp   164x314 24-bit BMP: left side panel for Inno modern wizard pages
  * wizard_small.bmp   55x55 24-bit BMP: top-right small logo on wizard pages
  * UNINSTALL.ico      multi-size icon (also embedded into Setup, UNINSTALL.exe and the app exe)

Run:  python scripts/make_installer_assets.py
Requires Pillow (build-time only; not shipped to users).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "scripts" / "installer_assets"
LOGO = ROOT / "resource" / "assets" / "logo-big.png"

BG = (22, 25, 31)
BG2 = (33, 39, 48)
GREEN = (102, 188, 125)
GREEN_LIGHT = (132, 214, 152)
WHITE = (244, 247, 250)
TEXT = (214, 222, 232)
MUTED = (150, 161, 176)


def _font(names: list[str], size: int, index: int = 0):
    for name in names:
        p = Path(r"C:\Windows\Fonts") / name
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size, index=index)
            except Exception:
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    continue
    return ImageFont.load_default()


def _cjk(size: int, bold: bool = False):
    names = ["msyhbd.ttc", "msyh.ttc", "simhei.ttf", "NotoSansSC-VF.ttf"] if bold else ["msyh.ttc", "simhei.ttf", "NotoSansSC-VF.ttf"]
    return _font(names, size)


def _logo_mark(size: int) -> Image.Image:
    """The scissors mark from logo-big.png, corners rounded to transparency so it sits cleanly on dark panels."""
    im = Image.open(LOGO).convert("RGBA")
    # logo-big is a dark rounded plate over pure black; crop off the outer black corners a bit
    side = min(im.width, im.height)
    im = im.crop((0, 0, side, side)).resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    radius = max(2, int(size * 0.26))
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


def make_icon(path: Path) -> None:
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    base = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    # plate: green rounded square rim + dark inner mark for crisp small-size reading
    d = ImageDraw.Draw(base)
    d.rounded_rectangle([4, 4, 251, 251], radius=56, fill=GREEN + (255,))
    mark = _logo_mark(232)
    base.paste(mark, (12, 12), mark)
    base.save(path, format="ICO", sizes=[(s, s) for s in sizes])


def _gradient(w: int, h: int, top: tuple, bottom: tuple) -> Image.Image:
    im = Image.new("RGB", (w, h), top)
    px = im.load()
    for y in range(h):
        t = y / max(1, h - 1)
        col = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        for x in range(w):
            px[x, y] = col
    return im


def _overlay(base: Image.Image, draw_fn) -> Image.Image:
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(layer, "RGBA"))
    return Image.alpha_composite(base.convert("RGBA"), layer)


def make_side(path: Path) -> None:
    W, H = 164, 314
    im = _gradient(W, H, BG, BG2)

    # soft brand glow behind the logo + a faint bottom sheen (alpha-composited so it stays subtle)
    def _glow(d):
        d.ellipse([W // 2 - 66, 22, W // 2 + 66, 154], fill=(102, 188, 125, 30))
        d.ellipse([W // 2 - 48, 40, W // 2 + 48, 136], fill=(102, 188, 125, 34))
        d.ellipse([-60, H - 46, 74, H + 70], fill=(102, 188, 125, 22))

    im = _overlay(im, _glow)

    logo = _logo_mark(92)
    im.paste(logo, ((W - 92) // 2, 40), logo)

    d = ImageDraw.Draw(im, "RGBA")
    f_brand = _cjk(24, bold=True)
    text = "旧日字幕助手"
    tw = d.textlength(text, font=f_brand)
    d.text(((W - tw) / 2, 156), text, font=f_brand, fill=WHITE)
    f_sub = _font(["segoeuib.ttf", "segoeui.ttf"], 13)
    sub = "VideoCaptioner"
    sw = d.textlength(sub, font=f_sub)
    d.text(((W - sw) / 2, 190), sub, font=f_sub, fill=GREEN_LIGHT)

    # divider (on an overlay so alpha blends)
    def _divider(dd):
        dd.rounded_rectangle([W // 2 - 22, 216, W // 2 + 22, 218], radius=1, fill=(102, 188, 125, 220))

    im2 = _overlay(im, _divider)
    d = ImageDraw.Draw(im2, "RGBA")

    f_tag = _cjk(13, bold=True)
    tag = "转录 · 翻译 · 合成"
    tw = d.textlength(tag, font=f_tag)
    assert tw <= W - 16, ("tagline too wide", tw)
    d.text(((W - tw) / 2, 227), tag, font=f_tag, fill=TEXT)

    f_small = _cjk(11)
    for i, line in enumerate(("本地 AI 语音转录", "多引擎字幕翻译", "一键合成字幕视频")):
        y = 253 + i * 17
        lw = d.textlength(line, font=f_small)
        x = (W - (10 + lw)) // 2
        d.ellipse([x, y + 5, x + 5, y + 10], fill=GREEN)
        d.text((x + 11, y), line, font=f_small, fill=MUTED)

    d.rectangle([0, H - 5, W, H], fill=GREEN)
    im2.convert("RGB").save(path, format="BMP")


def make_small(path: Path) -> None:
    S = 55
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    pd = ImageDraw.Draw(im)
    pd.rounded_rectangle([0, 0, S - 1, S - 1], radius=13, fill=GREEN + (255,))
    mark = _logo_mark(S - 10)
    im.paste(mark, (5, 5), mark)
    im.convert("RGB").save(path, format="BMP")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    make_side(OUT / "wizard_side.bmp")
    make_small(OUT / "wizard_small.bmp")
    make_icon(OUT / "UNINSTALL.ico")
    # app icon lives with the other runtime assets and is also used by PyInstaller (VideoCaptioner.spec)
    make_icon(ROOT / "resource" / "assets" / "app.ico")
    for p in (OUT / "wizard_side.bmp", OUT / "wizard_small.bmp", OUT / "UNINSTALL.ico", ROOT / "resource" / "assets" / "app.ico"):
        print(f"{p.name}: {p.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
