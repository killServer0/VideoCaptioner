"""Generate installer branding images (r15: new film-strip / play app icon, brand palette).

Outputs (written into scripts/installer_assets and resource/assets, committed with the repo):
  * wizard_side.bmp   164x314 24-bit BMP: left side panel for Inno modern wizard pages
  * wizard_small.bmp   55x55 24-bit BMP: top-right small logo on wizard pages
  * UNINSTALL.ico      multi-size icon (also embedded into Setup and UNINSTALL.exe)
  * resource/assets/app.ico, logo.png, logo-big.png  (via scripts/make_app_icon.py)

Run:  python scripts/make_installer_assets.py
Requires Pillow (build-time only; not shipped to users).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import make_app_icon  # noqa: E402

OUT = ROOT / "scripts" / "installer_assets"

BG = (20, 26, 28)
BG2 = (26, 45, 40)
GREEN = (36, 192, 134)
GREEN_LIGHT = (128, 232, 188)
WHITE = (244, 247, 250)
TEXT = (214, 222, 232)
MUTED = (150, 165, 172)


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
    """新应用图标（胶片 + 播放）的透明圆角版本，用于深色面板。"""
    return make_app_icon.render_icon(size, rounded=True)


def make_icon(path: Path) -> None:
    make_app_icon.write_ico(path)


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
        d.ellipse([W // 2 - 66, 22, W // 2 + 66, 154], fill=(36, 192, 134, 30))
        d.ellipse([W // 2 - 48, 40, W // 2 + 48, 136], fill=(36, 192, 134, 34))
        d.ellipse([-60, H - 46, 74, H + 70], fill=(36, 192, 134, 22))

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
        dd.rounded_rectangle([W // 2 - 22, 216, W // 2 + 22, 218], radius=1, fill=(36, 192, 134, 220))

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
    # Inno 的 24 位小向导图不支持透明：用铺满方形的图标，四角是渐变底色，不会出现黑角
    im = make_app_icon.render_icon(S, rounded=False).convert("RGB")
    im.save(path, format="BMP")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    make_icon(OUT / "UNINSTALL.ico")
    # 运行时资源（logo-big.png / logo.png / app.ico）与文档站副本一起重生成
    written = make_app_icon.write_app_assets(ROOT)
    make_side(OUT / "wizard_side.bmp")
    make_small(OUT / "wizard_small.bmp")
    for p in (OUT / "wizard_side.bmp", OUT / "wizard_small.bmp", OUT / "UNINSTALL.ico", *written):
        print(f"{p.relative_to(ROOT)}: {p.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
