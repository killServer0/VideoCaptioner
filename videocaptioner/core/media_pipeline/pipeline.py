"""单条链接的串行流水线（纯逻辑；由 task_runner 的线程调用）。

流程（Q6=A；Q11/Q12 结论）：
    下载（降级链） → 归档整理到 <下载目录>/<链接名>/ → 解压（假后缀改名 / 加密弹口令 /
    分卷与嵌套递归） → [可选打开解压目录] → 找视频 → 转写/字幕 → 烧录+AV1 单遍转码 →
    [可选打开成片]。每一步通过回调向 UI 汇报（状态、百分比、消息）。
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

from ..utils.logger import setup_logger
from . import archive as archive_mod
from . import media as media_mod
from .link_parse import ParsedLink
from .models import (
    ArchiveInfo,
    ErrorKind,
    MediaFile,
    PipelineError,
    PipelineSettings,
    PipelineStatus,
    SubtitleOutcome,
    VideoEncodeResult,
    sanitize_dir_name,
)
from .netdisk import AttemptLog, DownloadChain
from .subtitle_runner import SubtitleOptions

logger = setup_logger("media_pipeline.pipeline")


@dataclass
class PipelineCallbacks:
    """UI 回调集合：全部可选。"""

    on_status: Callable[[PipelineStatus, str], None] = lambda status, msg: None
    on_progress: Callable[[int, str], None] = lambda pct, msg: None
    on_log: Callable[[str], None] = lambda line: None
    ask_password: Callable[[Path, bool], Optional[str]] = lambda path, header_enc: None
    on_stage: Callable[[str, dict], None] = lambda stage, info: None


@dataclass
class PipelineResult:
    ok: bool
    link_dir: str = ""
    downloaded: List[str] = field(default_factory=list)
    archive: Optional[ArchiveInfo] = None
    videos: List[str] = field(default_factory=list)
    subtitles: List[SubtitleOutcome] = field(default_factory=list)
    outputs: List[VideoEncodeResult] = field(default_factory=list)
    skipped_reason: str = ""
    message: str = ""


class _StageCancel:
    def __init__(self, event: Optional[threading.Event]):
        self.event = event

    def __call__(self) -> bool:
        return bool(self.event is not None and self.event.is_set())


def _unique_dir(base: Path, name: str) -> Path:
    target = base / name
    n = 1
    while target.exists():
        n += 1
        target = base / f"{name}_{n}"
    target.mkdir(parents=True, exist_ok=False)
    return target


def run_pipeline(
    link: ParsedLink,
    settings: PipelineSettings,
    chain: DownloadChain,
    callbacks: Optional[PipelineCallbacks] = None,
    cancel_event: Optional[threading.Event] = None,
    *,
    probe_fn=None,
    discover_fn=None,
    subtitle_fn=None,
    encode_fn=None,
    open_dir_fn=None,
    open_file_fn=None,
) -> PipelineResult:
    """执行一条链接的完整流水线；失败抛 PipelineError（已分类）。

    ``*_fn`` 为 None 时在调用时解析模块函数（便于测试 monkeypatch）。
    """
    probe_fn = probe_fn or media_mod.probe_video
    discover_fn = discover_fn or media_mod.discover_videos
    encode_fn = encode_fn or media_mod.encode_to_av1
    cb = callbacks or PipelineCallbacks()
    canc = _StageCancel(cancel_event)

    def _check_cancel() -> None:
        if canc():
            raise PipelineError("已取消", ErrorKind.FAILED)

    def status(st: PipelineStatus, msg: str = "") -> None:
        cb.on_status(st, msg)

    def log(line: str) -> None:
        cb.on_log(line)

    if not settings.download_dir:
        raise PipelineError("未设置下载目录")
    root = Path(settings.download_dir).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    # 目录名：标题优先，没有就 share_id
    title = getattr(link, "title", "") or ""
    link_dir_name = sanitize_dir_name(title or link.share_id)
    link_dir = _unique_dir(root, link_dir_name)
    result = PipelineResult(ok=False, link_dir=str(link_dir))

    # ---------- 1) 下载 ----------
    _check_cancel()
    status(PipelineStatus.DOWNLOADING, f"正在下载 {link.netdisk.label} {link.share_id}")
    raw_dir = link_dir / ".download"
    raw_dir.mkdir(parents=True, exist_ok=True)
    attempts: List[AttemptLog] = []
    try:
        files, attempts = chain.run(link, raw_dir, password=None, progress=cb.on_progress, cancel=canc)
    except PipelineError as exc:
        raise PipelineError(exc.message, exc.kind) from exc
    for a in attempts:
        log(f"下载尝试：{a.name} → {'成功' if a.ok else '失败'}（{a.message}）")
    # 把下载内容移动到链接目录顶层（跳过 .download 本身）
    moved: List[Path] = []
    for entry in sorted(raw_dir.iterdir()):
        target = link_dir / entry.name
        n = 1
        while target.exists():
            n += 1
            target = link_dir / f"{entry.stem}_{n}{entry.suffix}" if entry.is_file() else link_dir / f"{entry.name}_{n}"
        try:
            entry.rename(target)
        except OSError:
            import shutil

            shutil.move(str(entry), str(target))
        moved.append(target)
    try:
        raw_dir.rmdir()
    except OSError:
        pass
    if not moved:
        raise PipelineError("下载完成但目录里没有文件")
    result.downloaded = [str(p) for p in moved]
    cb.on_stage("downloaded", {"files": result.downloaded, "attempts": [a.__dict__ for a in attempts]})
    log(f"下载完成：{len(moved)} 个顶层条目 → {link_dir}")
    cb.on_progress(100, "下载完成")

    # ---------- 2) 解压 ----------
    _check_cancel()
    # 下载中/未下完标记（官方客户端下载中会留下 .baiduyun.p.downloading / .downloading 等）
    incomplete_markers = (".baiduyun.p.downloading", ".baiduyun.downloading", ".downloading", ".crdownload")
    for p in moved:
        if p.is_file() and any(p.name.lower().endswith(m) or m in p.name.lower() for m in incomplete_markers):
            raise PipelineError(f"下载未完成（仍是临时文件）：{p.name}；请在官方客户端把文件下载完后再试")
    top_files = [p for p in moved if p.is_file()]
    # 下载常见形态：压缩包在单层文件夹里；把这种单层文件夹里的压缩包也当候选
    candidate_archives: List[Path] = []
    for p in top_files:
        if archive_mod.looks_like_archive(p):
            candidate_archives.append(p)
    # 若只有单层目录：往里看一层（分卷包常被一起放进文件夹）
    standalone_dirs = [p for p in moved if p.is_dir()]
    work_root = link_dir
    if candidate_archives:
        status(PipelineStatus.EXTRACTING, "正在解压…")
        cb.on_progress(0, "解压中…")

        def password_for(path: Path, header_enc: bool) -> Optional[str]:
            status(PipelineStatus.NEED_PASSWORD, f"需要解压码：{path.name}")
            pwd = cb.ask_password(path, header_enc)
            status(PipelineStatus.EXTRACTING, "正在解压…")
            return pwd

        info = archive_mod.extract_recursive(candidate_archives, link_dir / "_extracted", password_for)
        result.archive = info
        if info.renamed_to:
            log(f"检测到假后缀压缩包：{Path(info.renamed_from).name} → 实际格式已改名 {Path(info.renamed_to).name}")
        log(f"解压完成：{len(info.extracted_files)} 个文件，{info.archives_seen} 个压缩包，最大层级 {info.layers}")
        work_root = Path(info.extracted_dir)
        cb.on_stage("extracted", {"dir": str(work_root), "files": info.extracted_files, "renamed_to": info.renamed_to})
        if settings.open_extract_dir:
            try:
                opener = open_dir_fn or (lambda d: os.startfile(str(d)) if os.name == "nt" else None)  # type: ignore[attr-defined]
                opener(str(work_root))
            except Exception:  # noqa: BLE001
                log("（打开解压目录失败，可手动打开）")
        cb.on_progress(100, "解压完成")
    elif standalone_dirs and all(p.is_dir() for p in moved):
        # 下载的是文件夹（客户端常见）：递归找里面的压缩包再处理
        inner_archives = [p for d in standalone_dirs for p in d.rglob("*") if p.is_file() and archive_mod.looks_like_archive(p) and not archive_mod.is_volume_part(p)]
        if inner_archives:
            status(PipelineStatus.EXTRACTING, "正在解压…")
            info = archive_mod.extract_recursive(inner_archives, link_dir / "_extracted", lambda path, he: cb.ask_password(path, he))
            result.archive = info
            work_root = Path(info.extracted_dir)
            cb.on_stage("extracted", {"dir": str(work_root), "files": info.extracted_files})

    # ---------- 3) 找视频 ----------
    _check_cancel()
    videos: List[MediaFile] = []
    seen = set()
    # 在链接目录（含解压产物）里找视频
    for mf in discover_fn(link_dir, ffprobe=None):
        real = str(Path(mf.path).resolve())
        if real in seen:
            continue
        # 跳过仍被视作分卷/嵌套压缩包的原始文件（它们不是视频）
        if archive_mod.looks_like_archive(Path(mf.path)):
            continue
        # 跳过解压产物目录里的压缩包留下的假视频（例如压缩包改名的 .mp4，已解压过）
        if str(work_root.resolve()) in real and archive_mod.detect_format(Path(mf.path)) is not None:
            continue
        seen.add(real)
        videos.append(mf)
    result.videos = [v.path for v in videos]
    cb.on_stage("videos", {"videos": result.videos})
    if not videos:
        status(PipelineStatus.COMPLETED, "没有找到视频，流程结束")
        result.ok = True
        result.message = "没有找到视频"
        cb.on_stage("done", {"reason": "no_video"})
        return result
    log(f"找到 {len(videos)} 个视频：{', '.join(Path(v.path).name for v in videos[:5])}{'…' if len(videos) > 5 else ''}")

    # ---------- 4) 字幕 + 5) AV1 单遍编码 ----------
    from .subtitle_runner import generate_subtitles

    sub_fn = subtitle_fn or generate_subtitles
    out_dir = (link_dir / "AV1") if settings.keep_av1_in_subdir else link_dir
    sub_options = SubtitleOptions(
        style_name=settings.subtitle_style,
        language=settings.subtitle_language,
        layout=settings.subtitle_layout,
        use_llm=settings.subtitle_need_llm,
        optimize=settings.subtitle_optimize,
        translate=settings.subtitle_translate,
    )
    for vi, mf in enumerate(videos, 1):
        _check_cancel()
        vpath = Path(mf.path)
        prefix = f"[{vi}/{len(videos)}] {vpath.name}"
        outcome: Optional[SubtitleOutcome] = None
        ass_path: Optional[Path] = None
        if settings.subtitle_enable:
            status(PipelineStatus.TRANSCRIBING, f"{prefix}：生成字幕")
            try:
                outcome = sub_fn(
                    vpath,
                    sub_options,
                    progress=lambda pct, msg: cb.on_progress(pct, f"{prefix}：{msg}"),
                    cancel=cancel_event,
                )
            except PipelineError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception("字幕生成失败")
                raise PipelineError(f"{prefix}：字幕生成失败：{exc}") from exc
            result.subtitles.append(outcome)
            if outcome.ass_path and Path(outcome.ass_path).is_file():
                ass_path = Path(outcome.ass_path)
            log(f"{prefix}：字幕 {outcome.segments} 条 → {outcome.srt_path}")
            cb.on_stage("subtitles", {"srt": outcome.srt_path, "ass": outcome.ass_path, "segments": outcome.segments})
        # 编码（跳过本身是 AV1 的）
        _check_cancel()
        if settings.skip_if_av1 and (mf.video_codec or "").lower() in ("av1", "av01"):
            log(f"{prefix}：源已是 AV1，跳过转码")
            result.outputs.append(VideoEncodeResult(output_path=str(vpath), encoder="skip", skipped=True))
            continue
        status(PipelineStatus.ENCODING, f"{prefix}：烧录字幕并转 AV1（硬件优先，不可用回退 CPU）")
        out_dir.mkdir(parents=True, exist_ok=True)
        dst = media_mod.make_output_name(vpath, out_dir, ".av1.mkv")
        try:
            enc = encode_fn(
                vpath, dst,
                subtitle_ass=ass_path,
                cq=settings.av1_cq, preset=settings.av1_preset, tune=settings.av1_tune,
                svtav1_crf=settings.svtav1_crf, svtav1_preset=settings.svtav1_preset,
                cancel=canc,
                progress=lambda pct, msg: cb.on_progress(pct, f"{prefix}：{msg}"),
            )
        except PipelineError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("AV1 转码失败")
            raise PipelineError(f"{prefix}：AV1 转码失败：{exc}") from exc
        result.outputs.append(enc)
        log(f"{prefix}：AV1 完成（{enc.encoder}，{enc.elapsed:.1f}s）→ {enc.output_path}")
        cb.on_stage("encoded", {"output": enc.output_path, "encoder": enc.encoder, "skipped": enc.skipped})

    result.ok = True
    status(PipelineStatus.COMPLETED, "全部完成")
    if settings.open_result_file:
        for enc in result.outputs:
            if not enc.skipped and Path(enc.output_path).is_file():
                try:
                    opener = open_file_fn or (lambda p: os.startfile(p) if os.name == "nt" else None)  # type: ignore[attr-defined]
                    opener(enc.output_path)
                except Exception:  # noqa: BLE001
                    log("（打开成片失败，可手动打开）")
                break
    cb.on_stage("done", {"outputs": [o.output_path for o in result.outputs]})
    return result
