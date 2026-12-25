"""r15：全新应用图标（矢量风格，Pillow 超采样绘制）。

设计：翡翠绿渐变圆角方块 + 白色胶片框（上下齿孔）+ 居中播放三角（镂空露出渐变），
表达「视频剪辑 / 字幕合成」；16px 小尺寸下仍是高对比的白色场记 + 播放符号。

统一产出（全部由同一个 render_icon 渲染，保证各处图标完全一致）：
  * resource/assets/logo-big.png   1000x1000  （品牌母版）
  * resource/assets/logo.png        256x256   （主界面 / 打赏弹窗 / 播放器 / 托盘运行时图标）
  * resource/assets/app.ico         多尺寸 ICO（PyInstaller 嵌入 GUI exe、卸载显示图标）
  * docs/public/logo.png、docs/images/logo.png（文档站同步）
安装器/向导图/UNINSTALL.ico 由 scripts/make_installer_assets.py 调用本模块生成。

Run:  python scripts/make_app_icon.py
Requires Pillow + numpy (build-time only).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "resource" / "assets"
ICON_SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]

# 渐变控制点：深青绿（左上）→ 翡翠绿（中）→ 明亮薄荷（右下）
_STOPS = [
    (0.0, (7, 58, 52)),
    (0.48, (12, 122, 96)),
    (1.0, (24, 176, 124)),
]
_WHITE = (255, 255, 255, 255)


def _interp(t: float, ch: int) -> float:
    for (t0, c0), (t1, c1) in zip(_STOPS, _STOPS[1:]):
        if t <= t1:
            f = (t - t0) / (t1 - t0)
            return c0[ch] + (c1[ch] - c0[ch]) * f
    return float(_STOPS[-1][1][ch])


def _gradient(n: int) -> Image.Image:
    """对角渐变 + 左上柔光（在 256 网格上计算再放大，纯 Pillow，无 numpy 依赖）。"""
    g = 256
    small = Image.new("RGBA", (g, g))
    px = small.load()
    gx, gy = g * 0.27, g * 0.20
    gr = g * 0.62
    for y in range(g):
        for x in range(g):
            t = (x + y) / (2.0 * (g - 1))
            d = ((x - gx) ** 2 + (y - gy) ** 2) ** 0.5 / gr
            glow = max(0.0, 1.0 - d) ** 2 * 0.20
            r, gg, b = (int(_interp(t, ch)) for ch in range(3))
            r = int(r + (255 - r) * glow)
            gg = int(gg + (255 - gg) * glow)
            b = int(b + (255 - b) * glow)
            px[x, y] = (max(0, min(255, r)), max(0, min(255, gg)), max(0, min(255, b)), 255)
    return small.resize((n, n), Image.Resampling.BICUBIC)


def _glyph_mask(n: int) -> Image.Image:
    """白色图形的蒙版：圆角胶片框（上下各 5 个齿孔）+ 镂空播放三角。坐标按 1024 设计稿缩放。"""
    k = n / 1024.0
    layer = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(layer)
    # 胶片框本体
    d.rounded_rectangle([196 * k, 214 * k, 828 * k, 810 * k], radius=118 * k, fill=255)
    # 上下齿孔（镂空）
    hw, hh = 56 * k, 46 * k
    pitch = (56 + 38) * k
    for i in range(5):
        x = 296 * k + i * pitch
        for y in (246 * k, 734 * k):
            d.rounded_rectangle([x, y, x + hw, y + hh], radius=15 * k, fill=0)
    # 播放三角（镂空；几何重心 ≈ 画面中心）
    d.polygon([(432 * k, 372 * k), (432 * k, 652 * k), (666 * k, 512 * k)], fill=0)
    return layer


def render_icon(size: int = 1024, rounded: bool = True) -> Image.Image:
    """渲染任意尺寸的 RGBA 应用图标（超采样 2048 后 LANCZOS 缩小）。

    rounded=False 时铺满整个方形（无透明圆角），用于 Inno 的 24 位小向导图等不透明场合。
    """
    canvas = 2048
    base = _gradient(canvas)
    tile = Image.new("L", (canvas, canvas), 255 if not rounded else 0)
    if rounded:
        ImageDraw.Draw(tile).rounded_rectangle(
            [0, 0, canvas - 1, canvas - 1], radius=int(232 * canvas / 1024), fill=255
        )
    r, g, b, _ = base.split()
    base = Image.merge("RGBA", (r, g, b, ImageChops.multiply(Image.new("L", (canvas, canvas), 255), tile)))

    glyph = _glyph_mask(canvas)

    # 图形轻微投影（仅落在方块内部）
    shadow = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    shadow.putalpha(glyph.point(lambda v: int(v * 0.30)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=16 * canvas / 1024))
    shifted = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    shifted.paste(shadow, (0, int(14 * canvas / 1024)))
    sr, sg, sb, sa = shifted.split()
    shifted = Image.merge("RGBA", (sr, sg, sb, ImageChops.multiply(sa, tile)))
    out = Image.alpha_composite(base, shifted)

    white = Image.new("RGBA", (canvas, canvas), _WHITE)
    white.putalpha(glyph)
    out = Image.alpha_composite(out, white)

    # 顶部内侧高光描边
    if rounded:
        rim = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
        inset = int(8 * canvas / 1024)
        ImageDraw.Draw(rim).rounded_rectangle(
            [inset, inset, canvas - 1 - inset, canvas - 1 - inset],
            radius=int(225 * canvas / 1024),
            outline=(255, 255, 255, 48),
            width=int(6 * canvas / 1024),
        )
        out = Image.alpha_composite(out, rim)

    if size != canvas:
        out = out.resize((size, size), Image.Resampling.LANCZOS)
    return out


def write_ico(path: Path) -> None:
    """多尺寸 ICO（16..256），全部由同一图标渲染。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    base = render_icon(256)
    base.save(path, format="ICO", sizes=[(s, s) for s in ICON_SIZES])


def write_app_assets(root: Path = ROOT) -> list[Path]:
    """写入运行时资源里的 logo / app.ico，并同步文档站副本。返回写出的文件列表。"""
    assets = root / "resource" / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    big = assets / "logo-big.png"
    render_icon(1000).save(big, optimize=True)
    written.append(big)
    logo = assets / "logo.png"
    render_icon(256).save(logo, optimize=True)
    written.append(logo)
    ico = assets / "app.ico"
    write_ico(ico)
    written.append(ico)
    for rel in ("docs/public/logo.png", "docs/images/logo.png"):
        copy = root / rel
        if copy.parent.is_dir():
            copy.write_bytes(logo.read_bytes())
            written.append(copy)
    return written


def main() -> int:
    for p in write_app_assets(ROOT):
        print(f"{p.relative_to(ROOT)}: {p.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
