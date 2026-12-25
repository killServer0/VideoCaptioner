"""process command — full pipeline: transcribe → optimize → translate → synthesize/dub."""

from argparse import Namespace
from pathlib import Path

from videocaptioner.cli import exit_codes as EXIT
from videocaptioner.cli import output
from videocaptioner.cli.config import get
from videocaptioner.cli.validators import resolve_subtitle_stages
from videocaptioner.core.utils import job_journal


def run(args: Namespace, config: dict) -> int:
    input_path = args.input
    verbose = getattr(args, "verbose", False)
    quiet = getattr(args, "quiet", False)

    no_optimize = not get(config, "subtitle.optimize", True)
    no_translate = not get(config, "subtitle.translate", False)
    no_split = not get(config, "subtitle.split", True)
    no_synthesize = getattr(args, "no_synthesize", False)
    # r11：GUI「需要合成视频」(Video.NeedVideo) 关闭时只产出字幕/配音，不合成新视频
    if not get(config, "synthesize.need_video", True):
        no_synthesize = True
    do_dub = getattr(args, "dub", False) or getattr(args, "dub_only", False)
    if getattr(args, "dub_only", False):
        no_synthesize = True

    # If user specified --translator or --target-language, enable translation
    if getattr(args, "translator", None) or getattr(args, "target_language", None):
        no_translate = False

    # URL input not yet supported
    is_url = input_path.startswith("http://") or input_path.startswith("https://")
    if is_url:
        output.error("URL input is not yet supported in the process pipeline")
        output.hint("Download first: videocaptioner download <url>")
        output.hint("Then: videocaptioner process <downloaded_file>")
        return EXIT.GENERAL_ERROR

    # Validate input file first (before expensive pre-flight checks)
    path = Path(input_path)
    if not path.exists():
        output.error(f"Input file not found: {path}")
        return EXIT.FILE_NOT_FOUND

    # Auto-detect audio files and skip synthesis
    audio_extensions = {"mp3", "wav", "flac", "m4a", "ogg", "opus", "aac", "wma"}
    is_audio_input = path.suffix.lstrip(".").lower() in audio_extensions
    if is_audio_input and not no_synthesize:
        no_synthesize = True
        if not quiet:
            output.info("Audio file detected, skipping video synthesis")

    # Free translators work without an LLM. When no LLM API key is configured,
    # resolve the effective stages first so validation and execution both skip
    # the LLM-only stages.
    stages = resolve_subtitle_stages(config, translate=not no_translate)
    if stages.skipped_llm:
        # Pass the effective stages on to the nested subtitle command without
        # mutating the caller's config (avoids a second warning there).
        config = {
            **config,
            "subtitle": {
                **config.get("subtitle", {}),
                "optimize": stages.optimize,
                "split": stages.split,
                "translate": stages.translate,
            },
        }

    # Pre-flight validation
    from videocaptioner.cli.validators import (
        skipped_llm_stage_warning,
        validate_dubbing,
        validate_process,
    )
    if not validate_process(config, no_synthesize=no_synthesize):
        return EXIT.USAGE_ERROR
    if do_dub and not validate_dubbing(
        config,
        needs_video=path.suffix.lstrip(".").lower() not in audio_extensions,
        rewrite=bool(get(config, "dubbing.rewrite_too_long", False)),
    ):
        return EXIT.USAGE_ERROR

    if stages.skipped_llm:
        output.warn(
            skipped_llm_stage_warning(
                get(config, "translate.service", "bing"), stages.skipped_llm
            )
        )
    no_optimize = not stages.optimize
    no_split = not stages.split
    no_translate = not stages.translate

    out_arg = getattr(args, "output", None)
    if out_arg:
        out_path = Path(out_arg)
        # If it looks like a file path (has extension), use its parent as dir
        out_dir = out_path.parent if out_path.suffix else out_path
    else:
        out_dir = path.parent

    total_steps = 2 + (0 if no_synthesize else 1) + (1 if do_dub else 0)
    current_step = 1
    final_output_path = _resolve_final_output_path(out_arg, out_dir, path, do_dub, no_synthesize, is_audio_input)
    dubbed_video_path: str | None = None

    # r10：崩溃重启后从记录阶段继续——已完成阶段（且产物落盘存在）跳过，当前阶段照旧执行（ffmpeg -y 覆盖半截输出）
    from videocaptioner.cli import recovery as cli_recovery

    r_stage = cli_recovery.resume_stage(getattr(args, "resume_job", None)) or ""
    r_payload = cli_recovery.resume_payload(getattr(args, "resume_job", None)) or {}
    # 流水线阶段：transcribe(0) → subtitle(1) → dub / synthesis(2)。stage 记录「正在进行的阶段」，
    # 完成后推进到下一阶段；重启时 rank ≥ 下一阶段才跳过已完成阶段。
    _STAGE_ORDER = {
        job_journal.STAGE_TRANSCRIBE: 0,
        job_journal.STAGE_SUBTITLE: 1,
        "dub": 2,
        job_journal.STAGE_SYNTHESIS: 2,
        "dub_done": 3,
    }
    r_rank = _STAGE_ORDER.get(r_stage, -1)
    subtitle_path = str(out_dir / f"{path.stem}.srt")
    processed_path = str(out_dir / f"{path.stem}_processed.srt")

    def _nonempty(path_str: object) -> bool:
        try:
            p = Path(str(path_str or ""))
            return p.is_file() and p.stat().st_size > 0
        except OSError:
            return False

    # Step 1: Transcribe
    skip_transcribe = False
    if r_rank >= _STAGE_ORDER[job_journal.STAGE_SUBTITLE]:
        recorded = r_payload.get("transcript_path") or (
            r_payload.get("output_path") if r_stage == job_journal.STAGE_SUBTITLE else ""
        )
        if _nonempty(recorded):
            subtitle_path = str(recorded)
            skip_transcribe = True
            if not quiet:
                output.info(f"Resume: skipping transcribe (transcript exists: {subtitle_path})")
    if skip_transcribe:
        current_step += 1
    else:
        if not quiet:
            output.info(f"Step {current_step}/{total_steps}: Transcribing...")
        # Word timestamps are useful for semantic splitting/optimization, but bad for
        # direct dubbing because they create word-level TTS fragments.
        need_word_ts = not (no_optimize and no_split)
        tr_args = Namespace(
            input=str(path), output=subtitle_path, format="srt", word_timestamps=need_word_ts,
            verbose=verbose, quiet=quiet, config=getattr(args, "config", None),
            asr=getattr(args, "asr", None), language=getattr(args, "language", None),
            fw_model=None, fw_device=None, fw_vad_method=None, fw_vad_threshold=None,
            fw_voice_extraction=False, fw_prompt=None,
            whisper_api_key=getattr(args, "whisper_api_key", None),
            whisper_api_base=getattr(args, "whisper_api_base", None),
            whisper_model=None, whisper_prompt=None,
        )
        from videocaptioner.cli.commands.transcribe import run as transcribe_run
        ret = transcribe_run(tr_args, config)
        if ret != 0:
            return ret
        cli_recovery.update_stage(job_journal.STAGE_SUBTITLE, transcript_path=subtitle_path)
        current_step += 1

    # Step 2: Subtitle (optimize + translate)
    skip_subtitle = False
    if r_rank >= _STAGE_ORDER[job_journal.STAGE_SYNTHESIS]:
        recorded = r_payload.get("processed_path") or subtitle_path
        if _nonempty(recorded):
            subtitle_path = str(recorded)
            skip_subtitle = True
            if not quiet:
                output.info(f"Resume: skipping subtitle processing (exists: {subtitle_path})")
    if skip_subtitle:
        current_step += 1
    elif not no_optimize or not no_translate:
        if not quiet:
            output.info(f"Step {current_step}/{total_steps}: Processing subtitles...")

        sub_args = Namespace(
            input=subtitle_path, output=processed_path,
            format=get(config, "output.format", "srt"),
            no_optimize=no_optimize, no_translate=no_translate, no_split=no_split,
            verbose=verbose, quiet=quiet, config=getattr(args, "config", None),
            api_key=getattr(args, "api_key", None),
            api_base=getattr(args, "api_base", None),
            model=getattr(args, "model", None),
            translator=getattr(args, "translator", None),
            target_language=getattr(args, "target_language", None),
            reflect=getattr(args, "reflect", False),
            max_cjk=None, max_english=None,
            prompt=getattr(args, "prompt", None),
            prompt_file=getattr(args, "prompt_file", None),
            thread_num=getattr(args, "thread_num", None),
            batch_size=getattr(args, "batch_size", None),
            layout=getattr(args, "layout", None),
        )
        from videocaptioner.cli.commands.subtitle import run as subtitle_run
        ret = subtitle_run(sub_args, config)
        if ret != 0:
            return ret
        subtitle_path = processed_path
        cli_recovery.update_stage(job_journal.STAGE_SYNTHESIS, processed_path=processed_path)
    else:
        if not quiet:
            output.info(f"Step {current_step}/{total_steps}: Skipped (optimization and translation disabled)")
    current_step += 1

    # Step 3: Dub
    # r10：若崩溃发生在 dub 完成之后（payload 记录了 dubbed_video/dubbed_audio 且文件存在），跳过 dub 直接合成
    if do_dub and r_rank >= _STAGE_ORDER["dub_done"] and ("dubbed_video" in r_payload or "dubbed_audio" in r_payload):
        recorded_dub = str(r_payload.get("dubbed_video") or r_payload.get("dubbed_audio") or "")
        if _nonempty(recorded_dub):
            if r_payload.get("dubbed_video"):
                dubbed_video_path = str(r_payload["dubbed_video"])
            if not quiet:
                output.info(f"Resume: skipping dub (exists: {recorded_dub})")
            do_dub = False
    if do_dub:
        if not quiet:
            output.info(f"Step {current_step}/{total_steps}: Dubbing...")

        is_audio = path.suffix.lstrip(".").lower() in audio_extensions
        if not no_translate:
            layout_for_dub = getattr(args, "layout", None) or get(config, "synthesize.layout", "target-above")
            text_track = "second" if layout_for_dub == "source-above" else "first"
        else:
            text_track = "first"
        dub_audio_path = str(out_dir / f"{path.stem}_dubbed.wav")
        if is_audio:
            dub_video_path = None
        elif no_synthesize:
            dub_video_path = final_output_path
        else:
            dub_video_path = str(out_dir / f"{path.stem}_dubbed{path.suffix}")
        dub_args = Namespace(
            subtitle=subtitle_path,
            video=None if is_audio else str(path),
            output=dub_video_path or dub_audio_path,
            audio_output=dub_audio_path,
            dub_preset=getattr(args, "dub_preset", None),
            provider=getattr(args, "dub_provider", None),
            tts_api_key=getattr(args, "tts_api_key", None),
            tts_api_base=getattr(args, "tts_api_base", None),
            tts_model=getattr(args, "tts_model", None),
            voice=getattr(args, "voice", None),
            style_prompt=getattr(args, "style_prompt", None),
            tts_workers=getattr(args, "tts_workers", None),
            timing=getattr(args, "timing", None),
            audio_mode=getattr(args, "audio_mode", None),
            sample_rate=None,
            speed=None,
            gain=None,
            speaker_voice=getattr(args, "speaker_voice", []),
            speaker_style=getattr(args, "speaker_style", []),
            speaker_clone=getattr(args, "speaker_clone", []),
            clone_audio=getattr(args, "clone_audio", None),
            clone_text=getattr(args, "clone_text", None),
            text_track=text_track,
            fit_mode=getattr(args, "fit_mode", None),
            max_speed=getattr(args, "max_speed", None),
            target_padding_ms=None,
            rewrite_too_long=getattr(args, "rewrite_too_long", False),
            rewrite_threshold=None,
            mix_original_audio=getattr(args, "mix_original_audio", False),
            original_audio_volume=None,
            dubbed_audio_volume=None,
            api_key=getattr(args, "api_key", None),
            api_base=getattr(args, "api_base", None),
            model=getattr(args, "model", None),
            verbose=verbose,
            quiet=quiet,
            config=getattr(args, "config", None),
        )
        from videocaptioner.cli.commands.dub import run as dub_run
        ret = dub_run(dub_args, config)
        if ret != 0:
            return ret
        dubbed_video_path = dub_video_path
        try:
            cli_recovery.update_stage(
                "dub_done", dubbed_video=dub_video_path or "", dubbed_audio=dub_audio_path
            )
        except Exception:  # noqa: BLE001
            pass
        current_step += 1

    # Step 4: Synthesize
    if not no_synthesize:
        if not quiet:
            output.info(f"Step {current_step}/{total_steps}: Synthesizing video...")

        synth_video = dubbed_video_path or str(path)
        syn_args = Namespace(
            video=synth_video, subtitle=subtitle_path,
            output=final_output_path,
            subtitle_mode=getattr(args, "subtitle_mode", None),
            quality=getattr(args, "quality", None),
            style=None, layout=getattr(args, "layout", None),
            format=None, verbose=verbose, quiet=quiet,
            config=getattr(args, "config", None),
        )
        from videocaptioner.cli.commands.synthesize import run as synthesize_run
        ret = synthesize_run(syn_args, config)
        if ret != 0:
            return ret
    else:
        if not quiet and not getattr(args, "dub_only", False):
            output.info(f"Step {current_step}/{total_steps}: Skipped (synthesis disabled)")

    if not quiet:
        output.success("Pipeline complete!")
    return EXIT.SUCCESS


def _resolve_final_output_path(
    output_arg: str | None,
    out_dir: Path,
    input_path: Path,
    do_dub: bool,
    no_synthesize: bool,
    is_audio: bool,
) -> str:
    if output_arg:
        out_path = Path(output_arg)
        if out_path.suffix:
            return str(out_path)
    suffix = ".wav" if is_audio and do_dub else input_path.suffix
    if do_dub and no_synthesize:
        return str(out_dir / f"{input_path.stem}_dubbed{suffix}")
    if do_dub:
        return str(out_dir / f"{input_path.stem}_dubbed_captioned{suffix}")
    return str(out_dir / f"{input_path.stem}_captioned{suffix}")
