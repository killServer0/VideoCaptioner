"""r15：全新应用图标（矢量风格，Pillow 超采样绘制）。

设计：翡翠绿渐变圆角方块 + 白色胶片框（上下齿孔）+ 居中播放三角（镂空露出渐变），
表达「视频剪辑 / 字幕合成」；16px 小尺寸下仍是高对比的白色场记 + 播放符号。

统一产出（全部由同一个 render_icon 渲染，保证各处图标完全一致）：
  * resource/assets/logo-big.png   1000x1000  （品牌母版）
  * resource/assets/logo.png        256x256   （主界面 / 打赏弹窗 / 播放器 / 托盘运行时图标）
  * resource/assets/app.ico         多尺寸 ICO（PyInstaller 嵌入 GUI exe、卸载显示图标）
  * docs/public/logo.png、docs/images/logo.png（文档站同步）
安装器/向导图/UNINSTALL.ico 由 scripts/make_installer_assets.py 调用本模块生成。

r16（任务栏图标修复）：每个尺寸都单独渲染（不再从 256 缩小），小尺寸做专用加粗/提亮，
并以 **32 位 BMP/DIB**（而非 PNG 压缩）写入 ICO —— Windows 任务栏 / 资源管理器对
PNG-in-ICO 的缩放与缓存不合规，之前 16~48px 实为 256 PNG 再缩小，任务栏/标题栏看起来仍是糊的旧图；
同时导出 tiled 版本（logo-256/64/48/32/24/20/16.png）供 QIcon 逐尺寸取用。

Run:  python scripts/make_app_icon.py
Requires Pillow only (build-time only).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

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


def render_icon(size: int = 1024, rounded: bool = True, for_small: bool = False) -> Image.Image:
    """渲染任意尺寸的 RGBA 应用图标（超采样 2048 后 LANCZOS 缩小）。

    rounded=False 时铺满整个方形（无透明圆角），用于 Inno 的 24 位小向导图等不透明场合。
    for_small=True 时：对 ≤32px 的小尺寸加重胶片框/播放三角的笔画并略提亮底色（r16，任务栏/标题栏更清晰）。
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

    if for_small and size <= 48:
        # r16：小尺寸增强 —— 提高白图形对比与底色饱和度，保证任务栏 24/32px 一眼可辨
        k = size / 1024.0
        scale = {16: 1.34, 20: 1.30, 24: 1.24, 32: 1.16, 40: 1.08, 48: 1.04}.get(int(size), 1.0)
        # 对超采样画布重新绘制一版更粗的 glyph 再合成（避免模糊放大）
        if scale > 1.0:
            thick = _glyph_mask_small(canvas, scale)
            out2 = Image.alpha_composite(base, shifted)
            w2 = Image.new("RGBA", (canvas, canvas), _WHITE)
            w2.putalpha(thick)
            out = Image.alpha_composite(out2, w2)
            if rounded:
                out = Image.alpha_composite(out, rim)
        _ = k
        # 轻微提亮与增饱和（对整体）
        rgb = out.convert("RGB")
        rgb = ImageEnhance.Color(rgb).enhance(1.08)
        rgb = ImageEnhance.Brightness(rgb).enhance(1.06)
        r2, g2, b2 = rgb.split()
        out = Image.merge("RGBA", (r2, g2, b2, out.split()[3]))

    if size != canvas:
        out = out.resize((size, size), Image.Resampling.LANCZOS)
    return out


def _glyph_mask_small(n: int, scale: float) -> Image.Image:
    """r16：≤48px 用的加粗版白图形（胶片框 + 齿孔 + 播放三角整体放大 scale 倍画在超采样画布上）。"""
    k = n / 1024.0
    layer = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(layer)
    cx = cy = 512 * k  # 中心
    pad = 0.0
    size = 1024 * k * scale
    left = cx - size / 2
    top = cy - size / 2
    # 把 1024 设计稿坐标映射到放大的方框内
    def X(v: float) -> float:
        return left + (v / 1024.0) * size

    def Y(v: float) -> float:
        return top + (v / 1024.0) * size

    d.rounded_rectangle([X(196), Y(214), X(828), Y(810)], radius=118 / 1024 * size, fill=255)
    hw, hh = 56 / 1024 * size, 46 / 1024 * size
    pitch = (56 + 38) / 1024 * size
    for i in range(5):
        x = X(296) + i * pitch
        for y in (Y(246), Y(734)):
            d.rounded_rectangle([x, y, x + hw, y + hh], radius=15 / 1024 * size, fill=0)
    d.polygon([(X(432), Y(372)), (X(432), Y(652)), (X(666), Y(512))], fill=0)
    _ = pad
    return layer


def write_ico(path: Path) -> None:
    """多尺寸 ICO（16..256），每个尺寸单独渲染（r16）。

    r16：Windows 任务栏 / 标题栏 / 资源管理器读取 exe 的图标资源时，对 ICO 里的 PNG 压缩条目
    （Vista+ PNG-in-ICO）支持不一致，且我们之前的 ICO 实际是「256 一张 PNG 再缩小」——
    小尺寸发糊。现在每个尺寸都由 2048 超采样独立渲染并针对该尺寸加粗/提亮，以 32 位
    BMP/DIB（BITMAPINFOHEADER + BGRA + AND mask）写入，16~256 全档原生绘制。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = []
    for s in ICON_SIZES:
        img = render_icon(s, rounded=True, for_small=True)
        entries.append((s, img))
    _write_dib_ico(path, entries)


def write_runtime_icons(assets_dir: Path) -> list[Path]:
    """r16：给运行时 QIcon 导出一组逐档位 PNG（logo-<size>.png）+ logo.ico（多尺寸 DIB）。

    Windows 任务栏/标题栏按钮通常取 16/20/24/32/48px，QIcon 若只有 256px 一张 PNG 会自己缩小；
    这里把每个档位单独渲染好的图交给 QIcon，和 exe 的 ICO 资源是同一套像素。
    """
    written: list[Path] = []
    for s in (256, 128, 64, 48, 40, 32, 24, 20, 16):
        p = assets_dir / f"logo-{s}.png"
        render_icon(s, rounded=True, for_small=(s <= 48)).save(p, optimize=True)
        written.append(p)
    ico = assets_dir / "logo.ico"
    _write_dib_ico(ico, [(s, render_icon(s, rounded=True, for_small=(s <= 48))) for s in ICON_SIZES])
    written.append(ico)
    return written


def app_icon(assets_dir=None):
    """r16：返回包含全部档位（16..256）的应用 QIcon —— 任务栏/标题栏/托盘统一用它。

    优先读 ``resource/assets/logo.ico``（多尺寸 ICO，QIcon 会按目标 DPI/尺寸挑对应档位），
    再叠加逐档位 PNG（logo-<size>.png）与主 logo.png，保证任何读取路径下都是新图标而非
    单张 256 缩小后的模糊图。文件缺失时退回 QIcon(logo.png)；PyQt5 不可用（纯逻辑测试）返回 None。
    """
    try:
        from PyQt5.QtGui import QIcon
    except Exception:  # noqa: BLE001
        return None
    assets = Path(assets_dir) if assets_dir is not None else ROOT / "resource" / "assets"
    if not (assets / "logo.png").is_file():
        assets = ASSETS
    icon = QIcon()
    added = False
    ico = assets / "logo.ico"
    if ico.is_file():
        icon.addFile(str(ico))
        added = True
    for s in (256, 128, 64, 48, 40, 32, 24, 20, 16):
        p = assets / f"logo-{s}.png"
        if p.is_file():
            icon.addFile(str(p))
            added = True
    if not added and (assets / "logo.png").is_file():
        icon.addFile(str(assets / "logo.png"))
    return icon


def _dib_bytes(img: Image.Image) -> bytes:
    """RGBA → ICO 内的 32 位 BMP/DIB 资源（自下而上 BGRA + AND 掩码，1bpp）。"""
    import struct

    s = img.width
    rgba = img.convert("RGBA")
    px = rgba.load()
    # BITMAPINFOHEADER：高度写 2*s（XOR + AND 两份位图），其余为标准字段
    header = struct.pack(
        "<IiiHHIIiiII", 40, s, s * 2, 1, 32, 0, s * s * 4, 0, 0, 0, 0
    )
    xor = bytearray(s * s * 4)
    and_row = ((s + 31) // 32) * 4
    mask = bytearray(and_row * s)
    for y in range(s):
        src_y = s - 1 - y  # 自下而上
        for x in range(s):
            r, g, b, a = px[x, src_y]
            o = (y * s + x) * 4
            xor[o] = b
            xor[o + 1] = g
            xor[o + 2] = r
            xor[o + 3] = a
            if a == 0:
                mask[y * and_row + (x // 8)] |= 0x80 >> (x % 8)
    return header + bytes(xor) + bytes(mask)


def _write_dib_ico(path: Path, entries: list) -> None:
    import struct

    blobs = [(s, _dib_bytes(img)) for s, img in entries]
    header = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    dir_entries = bytearray()
    data = bytearray()
    for s, blob in blobs:
        w = 0 if s >= 256 else s
        dir_entries += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(blob), offset)
        data += blob
        offset += len(blob)
    path.write_bytes(header + bytes(dir_entries) + bytes(data))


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
    written.extend(write_runtime_icons(assets))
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
