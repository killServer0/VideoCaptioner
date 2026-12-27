"""媒体系（ffprobe/ffmpeg）：探测、字幕烧录 + AV1 单遍转码、字幕 ASS/SRT 生成辅助。"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional

from ..utils.logger import setup_logger
from .models import ErrorKind, MediaFile, PipelineError, VideoEncodeResult
from .tool_finder import find_ffmpeg, find_ffprobe

logger = setup_logger("media_pipeline.media")

VIDEO_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".ts", ".m2ts", ".mts", ".webm",
    ".mpg", ".mpeg", ".rmvb", ".vob", ".f4v", ".3gp", ".ogm", ".rm", ".asf", ".dv", ".gxf", ".mxf", ".tod", ".ogv",
}
NON_VIDEO_EXTS = {".srt", ".ass", ".vtt", ".ssa", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".txt", ".nfo", ".url", ".ini", ".json", ".xml", ".pdf", ".exe", ".dll"}


def probe_video(path: Path, ffprobe: Optional[str] = None) -> MediaFile:
    """用 ffprobe 读取视频流；不是可播放视频（无视频流）返回空 codec 的 MediaFile。"""
    exe = ffprobe or find_ffprobe()
    info = MediaFile(path=str(path))
    if not exe or not path.is_file():
        # 退化：只用扩展名判断
        if path.suffix.lower() in VIDEO_EXTS:
            info.video_codec = "unknown"
        return info
    creation = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=creation, timeout=120,
        )
        data = json.loads(proc.stdout or "{}")
    except Exception:  # noqa: BLE001
        logger.warning("ffprobe 失败：%s", path)
        return info
    streams = data.get("streams") or []
    v = [s for s in streams if s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic") != 1]
    a = [s for s in streams if s.get("codec_type") == "audio"]
    fmt = data.get("format") or {}
    try:
        info.duration = float(fmt.get("duration") or 0)
    except ValueError:
        info.duration = 0.0
    info.has_audio = bool(a)
    if v:
        s = v[0]
        info.video_codec = str(s.get("codec_name") or "")
        info.width = int(s.get("width") or 0)
        info.height = int(s.get("height") or 0)
    return info


def discover_videos(root: Path, recursive: bool = True, ffprobe: Optional[str] = None) -> List[MediaFile]:
    """解压目录下找视频：扩展名白名单 + ffprobe 确认有真实视频流；跳过隐藏/临时文件。"""
    out: List[MediaFile] = []
    it = root.rglob("*") if recursive else root.iterdir()
    for p in sorted(it):
        if not p.is_file():
            continue
        if p.name.startswith(".") or p.name.endswith(".part") or p.name.endswith(".tmp"):
            continue
        if p.suffix.lower() in NON_VIDEO_EXTS:
            continue
        if p.suffix.lower() not in VIDEO_EXTS:
            continue
        mf = probe_video(p, ffprobe)
        if mf.video_codec:
            out.append(mf)
    out.sort(key=lambda m: (-m.height, m.path))
    return out


def ffmpeg_filter_escape(path: str) -> str:
    """ffmpeg ``-vf`` 滤镜图里一个选项值的**完整**转义（选项层 + 滤镜图层，两层规则不同）。

    实测（ffmpeg 8.1，Windows）：只做早期那套「反斜杠换斜杠、: → \\:、' → \\'」时，
    路径里只要带英文撇号（如 ``Bob's 视频``）libass 就找不到文件：filtergraph 解析器先把
    ``\\'`` 解成 ``'``，随后选项值解析又剥掉一层，libass 收到的是 ``Bobs_dir``。
    正确做法是两层各转一次：
    1. 选项层（滤镜自己解析 value）：``\\`` → ``/``、``:`` → ``\\:``、``'`` → ``\\'``；
    2. 滤镜图层（搞清选项边界）：对第 1 步结果里的 ``\\``、``'``、``[``、``]``、``,``、``;`` 再加一层反斜杠。
    返回值直接拼成 ``ass=<返回值>``（不需要再包单引号）。
    """
    s = str(path).replace("\\", "/")
    # 1) 选项层
    s = s.replace(":", r"\:").replace("'", r"\'")
    # 2) 滤镜图层
    s = s.replace("\\", r"\\").replace("'", r"\'").replace("[", r"\[").replace("]", r"\]")
    s = s.replace(",", r"\,").replace(";", r"\;")
    return s


def build_ass_filter(subtitle_ass: Path) -> str:
    """``-vf`` 的烧录字幕参数：``ass=<转义后的路径>``（不加外层引号，见 ffmpeg_filter_escape）。"""
    return "ass=" + ffmpeg_filter_escape(str(subtitle_ass))


def ass_force_style(style_name: str = "default") -> str:
    """取用户选择的 ASS 样式，转成 subtitles 滤镜的 force_style 字符串（字体/颜色/描边/边距）。"""
    from ..subtitle.style_manager import load_style

    style = load_style(style_name, mode="ass") if style_name else None
    if style is None:
        return ""
    def _ass_color(hex_color: str) -> str:
        h = (hex_color or "").lstrip("#")
        if len(h) == 8:  # rrggbbaa
            r, g, b, a = h[0:2], h[2:4], h[4:6], h[6:8]
            # ASS &HAABBGGRR
            alpha = 255 - int(a, 16)
            return f"&H{alpha:02X}{b}{g}{r}".upper()
        if len(h) == 6:
            r, g, b = h[0:2], h[2:4], h[4:6]
            return f"&H00{b}{g}{r}".upper()
        return "&H00FFFFFF"
    primary = _ass_color(style.primary_color)
    outline_col = _ass_color(style.outline_color)
    bold = -1 if style.bold else 0
    parts = [
        f"FontName={style.font_name}",
        f"FontSize={int(style.font_size)}",
        f"PrimaryColour={primary}",
        f"OutlineColour={outline_col}",
        f"Bold={bold}",
        f"Outline={style.outline_width}",
        f"Spacing={style.spacing}",
        f"MarginV={style.margin_bottom}",
        "Alignment=2",
    ]
    return ",".join(parts)


def build_av1_command(
    ffmpeg_exe: str,
    src: Path,
    dst: Path,
    *,
    encoder: str = "av1_nvenc",
    cq: int = 36,
    preset: str = "p7",
    tune: str = "hq",
    svtav1_crf: int = 32,
    svtav1_preset: int = 6,
    subtitle_ass: Optional[Path] = None,
    subtitle_style: str = "default",
    ten_bit: bool = False,
    duration: Optional[float] = None,
    progress_file: Optional[Path] = None,
    use_cuda_decode: bool = False,
) -> List[str]:
    """构造「烧录字幕 + AV1 编码」单遍 ffmpeg 命令。

    * 视频：``av1_nvenc``（RTX 40 系及以上）或回退 ``libsvtav1``（CPU）
    * 音频：``-c:a copy`` 优先；容器不兼容时由调用方回退转码（见 encode_to_av1）
    * 字幕：``ass`` 滤镜（等价于 subtitles 但直接按 ASS 渲染）；若只有 SRT 则用 subtitles 滤镜
    * 已经是 AV1 时由 encode_to_av1 提前跳过
    """
    cmd: List[str] = [ffmpeg_exe, "-hide_banner", "-y", "-loglevel", "error"]
    if use_cuda_decode and encoder == "av1_nvenc":
        cmd += ["-hwaccel", "cuda"]
    cmd += ["-i", str(src)]
    if encoder == "av1_nvenc":
        cmd += ["-map", "0:v:0", "-map", "0:a?"]
        # 注意：av1_nvenc 不接受 -profile:v main（ffmpeg 8.1 报 Unable to parse profile）；像素格式直接决定 profile
        cmd += ["-c:v", "av1_nvenc", "-preset", preset, "-tune", tune, "-rc", "vbr", "-cq", str(cq), "-b:v", "0"]
        cmd += ["-pix_fmt", "p010le" if ten_bit else "yuv420p"]
        if subtitle_ass is not None:
            # 字幕烧录：ass 滤镜直接吃 ASS 文件（自带样式）
            cmd += ["-vf", build_ass_filter(subtitle_ass)]
    else:
        cmd += ["-map", "0:v:0", "-map", "0:a?"]
        cmd += ["-c:v", "libsvtav1", "-preset", str(svtav1_preset), "-crf", str(svtav1_crf), "-pix_fmt", "yuv420p"]
        if subtitle_ass is not None:
            cmd += ["-vf", build_ass_filter(subtitle_ass)]
    cmd += ["-c:a", "copy", "-c:s", "copy"]
    if dst.suffix.lower() in (".mkv", ".part"):
        cmd += ["-f", "matroska"]
    cmd += ["-progress", "pipe:1", "-nostats", str(dst)]
    return cmd


def encode_to_av1(
    src: Path,
    dst: Path,
    *,
    subtitle_ass: Optional[Path] = None,
    cq: int = 36,
    preset: str = "p7",
    tune: str = "hq",
    svtav1_crf: int = 32,
    svtav1_preset: int = 6,
    encoder_preference: str = "auto",
    cancel: Callable[[], bool] = lambda: False,
    progress: Optional[Callable[[int, str], None]] = None,
    ffmpeg_exe: Optional[str] = None,
    probe_fn=probe_video,
) -> VideoEncodeResult:
    """执行转码：自动选编码器（av1_nvenc 首选，失败回退 libsvtav1），支持取消与进度。

    * ``encoder_preference``: ``auto`` | ``nvenc`` | ``svtav1``
    * 源本身已是 AV1（ffprobe 判定）→ 直接跳过并返回 skipped=True（不复制、不覆盖）。
    """
    exe = ffmpeg_exe or find_ffmpeg()
    if not exe:
        raise PipelineError("未找到 ffmpeg（请安装或在设置里指定）", ErrorKind.TOOL_MISSING)
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    mf = probe_fn(src)
    if (mf.video_codec or "").lower() in ("av1", "av01"):
        return VideoEncodeResult(output_path=str(src), encoder="skip", skipped=True, elapsed=0.0)
    duration = mf.duration
    t0 = time.monotonic()
    last = {"pct": -1, "msg": ""}

    def _run(encoder: str, audio_mode: str = "copy") -> bool:
        tmp_dst = dst.with_suffix(dst.suffix + ".part")
        if tmp_dst.exists():
            try:
                tmp_dst.unlink()
            except OSError:
                pass
        # .part 中间文件：build_av1_command 对 .part 后缀已强制 -f matroska（最终 .mkv 由 rename 得到）
        cmd = build_av1_command(
            exe, src, tmp_dst, encoder=encoder, cq=cq, preset=preset, tune=tune,
            svtav1_crf=svtav1_crf, svtav1_preset=svtav1_preset, subtitle_ass=subtitle_ass,
        )
        if audio_mode != "copy":
            idx = cmd.index("-c:a")
            cmd[idx + 1] = "aac"
            cmd.insert(idx + 2, "-b:a")
            cmd.insert(idx + 3, "192k")
        # 把 .part 的尾部扩展名还原成目标容器提示（-f matroska 已显式给定）
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", creationflags=creation)
        stderr_chunks: List[str] = []
        assert proc.stdout is not None and proc.stderr is not None

        def _drain_err():
            try:
                for line in proc.stderr:
                    stderr_chunks.append(line)
            except Exception:  # noqa: BLE001
                pass

        errt = threading.Thread(target=_drain_err, daemon=True)
        errt.start()
        cancelled = False
        try:
            for line in proc.stdout:
                line = line.strip()
                if cancel():
                    cancelled = True
                    break
                if line.startswith("out_time_ms="):
                    try:
                        us = int(line.split("=", 1)[1])
                        if duration and duration > 0 and progress:
                            pct = max(0, min(99, int(us / 1_000_000 * 100 / duration)))
                            if pct != last["pct"]:
                                last["pct"] = pct
                                progress(pct, f"{encoder} {pct}%")
                    except Exception:  # noqa: BLE001
                        pass
            if cancelled:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            proc.wait(timeout=20)
            errt.join(timeout=2)
        finally:
            if proc.poll() is None:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if cancelled:
            if tmp_dst.exists():
                try:
                    tmp_dst.unlink()
                except OSError:
                    pass
            raise PipelineError("已取消", ErrorKind.FAILED)
        err_text = "".join(stderr_chunks)
        if proc.returncode == 0 and tmp_dst.is_file() and tmp_dst.stat().st_size > 0:
            tmp_dst.replace(dst)
            return True
        # 失败：清理半成品，记录原因
        if tmp_dst.exists():
            try:
                tmp_dst.unlink()
            except OSError:
                pass
        # 只保留关键错误行，避免把整段逐帧报错塞进异常信息
        lines = [ln.strip() for ln in err_text.splitlines() if ln.strip()]
        key = [ln for ln in lines if any(k in ln.lower() for k in ("no capable devices", "cannot load", "unsupported", "unknown encoder", "unable to parse", "no space", "permission denied", "not found", "could not open", "invalid argument", "error opening", "cannot open", "failed", "error while opening"))]
        picked = "\n".join((key or lines)[:4])[-600:]
        last["msg"] = picked or f"exit {proc.returncode}"
        return False

    def _nvenc_unavailable(text: str) -> bool:
        """仅当失败原因是「本机不支持/没有可用的 AV1 硬件编码器」时才回退 CPU 编码。"""
        low = (text or "").lower()
        markers = ("no capable devices", "cannot load", "no nvenc", "not compiled", "unknown encoder", "driver does not support", "cannot init", "not supported")
        return any(m in low for m in markers)

    order = ["av1_nvenc", "libsvtav1"] if encoder_preference == "auto" else ([encoder_preference] if encoder_preference in ("av1_nvenc", "libsvtav1") else ["av1_nvenc", "libsvtav1"])
    reasons: List[str] = []
    for enc in order:
        if progress:
            progress(0, f"AV1 编码（{enc}）")
        ok = _run(enc, "copy")
        if ok:
            return VideoEncodeResult(output_path=str(dst), encoder=enc, skipped=False, elapsed=time.monotonic() - t0)
        reasons.append(f"{enc}: {last['msg']}")
        if enc == "av1_nvenc":
            logger.warning("av1_nvenc 不可用，回退 libsvtav1：%s", last["msg"][:200])
        # 硬件编码器不可用（无 capable devices / 未编译 / 驱动太旧）→ 才回退；
        # 其他失败（参数错误、磁盘满、路径问题）不回退，直接抛，避免把真问题盖成「回退后也失败」。
        if enc == "av1_nvenc" and not _nvenc_unavailable(last["msg"]):
            raise PipelineError(f"AV1 转码失败——av1_nvenc: {last['msg']}")
    raise PipelineError("AV1 转码失败——" + "；".join(reasons))


def make_output_name(src: Path, out_dir: Path, suffix: str = ".av1.mkv") -> Path:
    """成片命名：<stem>.av1.mkv；已存在则加 (2)..."""
    base = out_dir / (src.stem + suffix)
    n = 1
    while base.exists():
        n += 1
        base = out_dir / (f"{src.stem} ({n})" + suffix)
    return base


def build_subtitles_fallback(title: str = "") -> str:
    """没有字幕时的最小 ASS（仅用于避免空滤镜错误）。"""
    return "[Script Info]\nScriptType: v4.00+\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
