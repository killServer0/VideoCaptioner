"""Font discovery and loading utilities"""

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional, Union

from fontTools.ttLib import TTFont
from PIL import ImageFont

from videocaptioner.config import FONTS_PATH
from videocaptioner.core.utils.logger import setup_logger

FontType = Union[ImageFont.FreeTypeFont, ImageFont.ImageFont]

logger = setup_logger("subtitle.font")

# 常见「字体族名 → 系统字体文件名」别名表。
# Pillow 的 ImageFont.truetype(name, size) 只按「文件路径/文件名」找字体，不认字体族名：
# 直接传 "Microsoft YaHei" 一定失败（报 cannot open resource）。Windows 上字体文件叫
# msyh.ttc/simhei.ttf 等，所以这里把族名映射到文件名，再在系统字体目录里找。
_FONT_FILE_ALIASES: Dict[str, tuple] = {
    # Windows 中文
    "microsoft yahei": ("msyh.ttc", "msyh.ttf"),
    "微软雅黑": ("msyh.ttc", "msyh.ttf"),
    "microsoft yahei ui": ("msyh.ttc", "msyh.ttf"),
    "microsoft yahei bold": ("msyhbd.ttc", "msyhbd.ttf"),
    "microsoft yahei light": ("msyhl.ttc", "msyhl.ttf"),
    "simhei": ("simhei.ttf",),
    "黑体": ("simhei.ttf",),
    "simsun": ("simsun.ttc",),
    "宋体": ("simsun.ttc",),
    "nsimsun": ("simsun.ttc",),
    "新宋体": ("simsun.ttc",),
    "fangsong": ("simfang.ttf",),
    "仿宋": ("simfang.ttf",),
    "kaiti": ("simkai.ttf",),
    "楷体": ("simkai.ttf",),
    "dengxian": ("Deng.ttf",),
    "等线": ("Deng.ttf",),
    "youyuan": ("SIMYOU.TTF", "simyou.ttf"),
    "幼圆": ("SIMYOU.TTF", "simyou.ttf"),
    # Windows 西文
    "arial": ("arial.ttf",),
    "arial bold": ("arialbd.ttf",),
    "arial unicode ms": ("Arial Unicode.ttf", "ARIALUNI.TTF"),
    "segoe ui": ("segoeui.ttf",),
    "segoe ui bold": ("segoeuib.ttf",),
    "tahoma": ("tahoma.ttf",),
    "verdana": ("verdana.ttf",),
    "calibri": ("calibri.ttf",),
    "consolas": ("consola.ttf",),
    "courier new": ("cour.ttf",),
    "times new roman": ("times.ttf",),
    "georgia": ("georgia.ttf",),
    "cambria": ("cambria.ttc",),
    "comic sans ms": ("comic.ttf",),
    "impact": ("impact.ttf",),
    "trebuchet ms": ("trebuc.ttf",),
    "wingdings": ("wingding.ttf",),
    "mingliu": ("mingliu.ttc",),
    # macOS
    "pingfang sc": ("PingFang.ttc",),
    "hiragino sans gb": ("Hiragino Sans GB.ttc",),
    "heiti sc": ("STHeiti Light.ttc", "STHeiti Medium.ttc"),
    "songti sc": ("Songti.ttc",),
    "helvetica": ("Helvetica.ttc",),
    "helvetica neue": ("HelveticaNeue.ttc",),
    "sf pro display": ("SFNS.ttf",),
}


def _system_font_dirs() -> list:
    """本机系统字体目录（Windows / macOS / Linux，只返回存在且是目录的）。"""
    candidates = []
    if os.name == "nt":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        candidates.append(Path(windir) / "Fonts")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    elif sys.platform == "darwin":
        candidates += [
            Path("/System/Library/Fonts"),
            Path("/Library/Fonts"),
            Path.home() / "Library" / "Fonts",
        ]
    else:
        candidates += [
            Path("/usr/share/fonts"),
            Path("/usr/local/share/fonts"),
            Path.home() / ".fonts",
            Path.home() / ".local" / "share" / "fonts",
        ]
    return [d for d in candidates if d.is_dir()]


@lru_cache(maxsize=1)
def _windows_registered_fonts() -> Dict[str, str]:
    """从 Windows 注册表读取字体族名 → 字体文件路径映射（含中文族名与 '&' 分隔的多族名）。"""
    mapping: Dict[str, str] = {}
    if os.name != "nt":
        return mapping
    try:
        import winreg

        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
        )
    except Exception:
        return mapping
    try:
        i = 0
        while True:
            try:
                name, value, _ = winreg.EnumValue(key, i)
            except OSError:
                break
            i += 1
            if not isinstance(name, str) or not isinstance(value, str) or not value.strip():
                continue
            full = Path(value)
            if not full.is_absolute():
                full = fonts_dir / value
            # 注册表名形如 "Microsoft YaHei & Microsoft YaHei UI & Microsoft YaHei UI Light (TrueType)"
            base = name
            for suffix in (" (TrueType)", " (OpenType)", " (All Res)"):
                if base.endswith(suffix):
                    base = base[: -len(suffix)]
            for family in base.split("&"):
                family = family.strip().lower()
                if family and family not in mapping and full.is_file():
                    mapping[family] = str(full)
    finally:
        try:
            key.Close()
        except Exception:
            pass
    return mapping


def resolve_font_path(font_name: str) -> Optional[str]:
    """把 ASS 里的字体名/字体族名解析成本机可用的字体文件路径；找不到返回 None。

    顺序：本身是存在的文件路径 → 常见字体族别名（映射到系统字体目录里的文件名）→
    Windows 注册表族名映射 → 把 font_name 当文件名在各系统字体目录里试常见后缀。
    """
    name = (font_name or "").strip().strip('"').strip("'")
    if not name:
        return None
    try:
        if Path(name).is_file():
            return name
    except OSError:
        pass
    lower = name.lower()
    # 去掉样式后缀（如 'Arial Bold Italic' 之类不做拆分；但带 @ 的竖排前缀去掉）
    lookup = lower.lstrip("@")

    for alias in _FONT_FILE_ALIASES.get(lookup, ()):
        for d in _system_font_dirs():
            candidate = d / alias
            if candidate.is_file():
                return str(candidate)
            # 大小写不敏感匹配（Linux 上文件名大小写敏感，Windows/mac 不敏感）
            try:
                for entry in d.iterdir():
                    if entry.is_file() and entry.name.lower() == alias.lower():
                        return str(entry)
            except OSError:
                continue

    registered = _windows_registered_fonts()
    if lookup in registered:
        return registered[lookup]

    for d in _system_font_dirs():
        for ext in (".ttf", ".ttc", ".otf", ".otc"):
            candidate = d / f"{name}{ext}"
            if candidate.is_file():
                return str(candidate)
    return None


def _load_truetype(font_or_path: str, size: int):
    """Try ImageFont.truetype; return None on failure."""
    try:
        return ImageFont.truetype(font_or_path, size)
    except Exception:
        return None


def _get_font_family_name(font_path: Path, font_index: int = 0) -> Optional[str]:
    """Extract font family name from font file (cross-platform)"""
    try:
        font = TTFont(str(font_path), fontNumber=font_index)
        name_table = font.get("name")
        if not name_table:
            return None

        # nameID 16: Typographic Family (preferred)
        # nameID 1: Font Family (fallback)
        for name_id in [16, 1]:
            for record in name_table.names:
                if record.nameID == name_id and record.platformID == 3:
                    try:
                        family_name = record.toUnicode()
                        return family_name.split(",")[0].strip()
                    except Exception:
                        continue

        for name_id in [16, 1]:
            for record in name_table.names:
                if record.nameID == name_id:
                    try:
                        family_name = record.toUnicode()
                        return family_name.split(",")[0].strip()
                    except Exception:
                        continue

        return None
    except Exception as e:
        logger.debug(f"Failed to parse font {font_path.name} (index={font_index}): {e}")
        return None


@lru_cache(maxsize=1)
def get_builtin_fonts() -> tuple[Dict[str, str], ...]:
    """Get built-in fonts list with actual family names"""
    builtin_fonts = []

    if FONTS_PATH.exists():
        for font_file in FONTS_PATH.glob("*.[ot]tf*"):
            family_name = _get_font_family_name(font_file)
            if family_name:
                builtin_fonts.append({"name": family_name, "path": str(font_file)})
                logger.debug(f"Built-in font: {font_file.name} -> {family_name}")
            else:
                display_name = font_file.stem
                builtin_fonts.append({"name": display_name, "path": str(font_file)})
                logger.debug(
                    f"Cannot get family name for {font_file.name}, using filename"
                )

    return tuple(builtin_fonts)


@lru_cache(maxsize=64)
def get_font(size: int, font_name: str = "") -> FontType:
    """Get font object (built-in fonts first, then system fonts)"""
    if font_name:
        builtin_fonts = get_builtin_fonts()
        for builtin in builtin_fonts:
            if builtin["name"] == font_name:
                try:
                    font = ImageFont.truetype(builtin["path"], size)
                    logger.debug(f"Loaded built-in font: '{font_name}'")
                    return font
                except Exception as e:
                    logger.warning(f"Failed to load built-in font: {e}")
                    break

        # 系统字体：Pillow 只认文件路径/文件名，不认族名（"Microsoft YaHei" 直接传必失败）。
        # 先把字体族名解析成本机字体文件（别名表 / Windows 注册表 / 系统字体目录），再加载。
        resolved = resolve_font_path(font_name)
        if resolved:
            try:
                font = ImageFont.truetype(resolved, size)
                logger.debug(f"Loaded system font: '{font_name}' -> {resolved}")
                return font
            except Exception as e:
                logger.debug(f"Resolved font file failed for '{font_name}' ({resolved}): {e}")

        # 退一步：某些平台/字体 Pillow 也许能直接按名打开
        try:
            font = ImageFont.truetype(font_name, size)
            logger.debug(f"Loaded system font: '{font_name}'")
            return font
        except (OSError, IOError):
            logger.warning(
                f"Cannot load font '{font_name}' (not built-in, not resolvable to a system font file), using fallback"
            )

    fallback_fonts = [f["name"] for f in get_builtin_fonts()]
    fallback_fonts.extend(
        [
            "PingFang SC",
            "Hiragino Sans GB",
            "Microsoft YaHei",
            "SimHei",
            "Arial Unicode MS",
            "Arial",
            "Helvetica",
            "Noto Sans SC",
            "WenQuanYi Micro Hei",
            "DejaVu Sans",
        ]
    )

    for fallback in fallback_fonts:
        # 内置字体（随包携带）走内置文件路径；其它族名走系统字体解析
        builtin_path = next((f["path"] for f in get_builtin_fonts() if f["name"] == fallback), None)
        resolved = builtin_path or resolve_font_path(fallback)
        try:
            font = ImageFont.truetype(resolved or fallback, size)
            logger.debug(f"Using fallback font: '{fallback}' ({font.getname()})")
            return font
        except Exception:
            continue

    logger.warning("All fallback fonts failed, using default")
    return ImageFont.load_default()


@lru_cache(maxsize=128)
def get_ass_to_pil_ratio(font_name: str) -> float:
    """
    Get ASS to PIL font size conversion ratio

    ASS uses Windows line height (usWinAscent + usWinDescent),
    PIL uses em square (unitsPerEm).

    For Noto Sans SC: ratio = 1.448
    This means: PIL_size = ASS_size / 1.448

    Returns:
        Conversion ratio (typically 1.4-1.5 for CJK fonts)
    """
    # Find font file
    font_path = None
    for ext in [".ttf", ".otf", ".ttc"]:
        candidates = list(FONTS_PATH.glob(f"**/{font_name}*{ext}"))
        if candidates:
            font_path = candidates[0]
            break

    if not font_path:
        candidates = list(FONTS_PATH.glob(f"**/*{font_name}*"))
        if candidates:
            font_path = candidates[0]

    # 内置字体里没有（如 "Microsoft YaHei" / "Arial"）：再按系统字体解析一次，
    # 用真实字体文件的 usWinAscent/usWinDescent 度量，ratio 才准确。
    if not font_path:
        resolved = resolve_font_path(font_name)
        if resolved:
            font_path = Path(resolved)

    # Default ratio for most CJK fonts
    if not font_path:
        logger.debug(f"Font file not found: {font_name}, using default ratio 1.448")
        return 1.448

    try:
        # .ttc 是字体集合，需要指定 fontNumber（0 = 第一个字体，如 msyh.ttc → Microsoft YaHei）
        font = TTFont(str(font_path), fontNumber=0)
        units_per_em = font["head"].unitsPerEm  # type: ignore
        win_ascent = font["OS/2"].usWinAscent  # type: ignore
        win_descent = font["OS/2"].usWinDescent  # type: ignore
        ratio = (win_ascent + win_descent) / units_per_em
        logger.debug(f"Font metrics for {font_name}: ratio={ratio:.3f}")
        return ratio
    except Exception as e:
        logger.warning(f"Failed to read font metrics for {font_name}: {e}")
        return 1.448


def clear_font_cache():
    """Clear font cache"""
    get_builtin_fonts.cache_clear()
    get_font.cache_clear()
    get_ass_to_pil_ratio.cache_clear()
    logger.debug("Font cache cleared")
