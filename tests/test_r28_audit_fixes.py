"""r28 审计修复的回归测试（守用户可感知的行为，不测内部实现细节）。

覆盖 5 个实测出来的 bug：

1. 多分卷压缩包（a.zip.001 / a.7z.001 …）解压失败——首卷被当「假后缀」改名，7z 找不到后续卷；
2. 夸克分享链接里带 ``-`` / ``_`` 时分享 ID 被截断，下载到错误 ID；
3. 流水线勾选「LLM 优化/翻译」直接抛 ValueError（split_type 传了中文枚举值）；
4. 视频/字幕路径里带英文撇号（Bob's 视频）时烧录字幕失败；
5. 「清除缓存」永远清不掉应用自己的 SQLite 缓存（关句柄把 mtime 刷成“现在”，被判成刚写入）。

另含工具查找优先级（环境变量 > PATH）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _have_7z() -> bool:
    from videocaptioner.core.media_pipeline.tool_finder import find_7z

    try:
        return bool(find_7z())
    except Exception:  # noqa: BLE001
        return False


def _have_ffmpeg() -> bool:
    from videocaptioner.core.media_pipeline.tool_finder import find_ffmpeg

    try:
        return bool(find_ffmpeg())
    except Exception:  # noqa: BLE001
        return False


needs_7z = pytest.mark.skipif(not _have_7z(), reason="需要 7-Zip")
needs_ffmpeg = pytest.mark.skipif(not _have_ffmpeg(), reason="需要 ffmpeg")


# ============================================================================ 1. 分卷压缩包
@needs_7z
class TestVolumeArchives:
    """用户从网盘下回来的多分卷包（.001/.002…）必须能正常解压。"""

    def _make_7z_volumes(self, tmp_path: Path, password: str = "", header_enc: bool = False) -> list[Path]:
        from videocaptioner.core.media_pipeline.tool_finder import find_7z

        payload = tmp_path / "payload.bin"
        payload.write_bytes(os.urandom(300_000))
        archive = tmp_path / "pack.7z"
        args = [find_7z(), "a", "-t7z", "-mx0", "-v100k"]
        if password:
            args.append(f"-p{password}")
            if header_enc:
                args.append("-mhe=on")
        subprocess.run(args + [str(archive), str(payload)], capture_output=True, check=True)
        return sorted(p for p in tmp_path.glob("pack.7z.*") if p.suffix.lstrip(".").isdigit())

    def test_plain_7z_volumes_extract(self, tmp_path):
        from videocaptioner.core.media_pipeline import archive as A

        vols = self._make_7z_volumes(tmp_path)
        assert len(vols) >= 2
        work = tmp_path / "work"
        work.mkdir()
        # 只把首卷交给流水线（后续卷由 7z 自己按文件名找）
        first = work / vols[0].name
        shutil.copy2(vols[0], first)
        for v in vols[1:]:
            shutil.copy2(v, work / v.name)
        assert not A.is_volume_part(first)  # 首卷不是「跳过项」
        info = A.extract_recursive([first], tmp_path / "out", lambda p, h: None)
        assert any(Path(f).name == "payload.bin" for f in info.extracted_files)
        assert first.exists()  # 首卷不能被改名（改名后 7z 找不到 .002）
        assert Path(info.renamed_to) == Path("")

    def test_encrypted_zip_volumes_need_password_and_extract(self, tmp_path):
        from videocaptioner.core.media_pipeline import archive as A
        from videocaptioner.core.media_pipeline.tool_finder import find_7z

        payload = tmp_path / "secret.bin"
        payload.write_bytes(os.urandom(260_000))
        archive = tmp_path / "enc.zip"
        subprocess.run(
            [find_7z(), "a", "-tzip", "-mx0", "-v100k", "-pSECRET", str(archive), str(payload)],
            capture_output=True,
            check=True,
        )
        vols = sorted(p for p in tmp_path.glob("enc.zip.*") if p.suffix.lstrip(".").isdigit())
        assert len(vols) >= 2
        work = tmp_path / "work"
        work.mkdir()
        for v in vols:
            shutil.copy2(v, work / v.name)
        asked = []

        def password_for(path, header_enc):
            asked.append(Path(path).name)
            return "SECRET"

        info = A.extract_recursive([work / vols[0].name], tmp_path / "out", password_for)
        assert any(Path(f).name == "secret.bin" for f in info.extracted_files)
        assert asked == [vols[0].name]  # 口令一次就对，不该反复追问

    def test_missing_later_volume_says_volumes_incomplete(self, tmp_path):
        """少下了一卷时：必须给出「分卷不完整」的可操作提示，而不是骗用户口令错。"""
        from videocaptioner.core.media_pipeline import archive as A
        from videocaptioner.core.media_pipeline.models import PipelineError

        vols = self._make_7z_volumes(tmp_path)
        work = tmp_path / "work"
        work.mkdir()
        shutil.copy2(vols[0], work / vols[0].name)  # 故意只放首卷
        asked = []
        with pytest.raises(PipelineError) as ei:
            A.extract_recursive([work / vols[0].name], tmp_path / "out", lambda p, h: (asked.append(p), "")[1])
        assert "分卷不完整" in ei.value.message
        assert asked == []  # 不是口令问题，不该弹口令框

    def test_fake_suffix_mp4_still_renamed(self, tmp_path):
        """普通假后缀（.mp4 实为 zip）仍要按魔数改名解压——修分卷时不能把这条弄坏。"""
        from videocaptioner.core.media_pipeline import archive as A

        real = tmp_path / "pack.zip"
        with zipfile.ZipFile(real, "w") as z:
            z.writestr("inside/video.mp4", b"fake mp4 data")
        fake = tmp_path / "looks_like.mp4"
        real.rename(fake)
        info = A.extract_recursive([fake], tmp_path / "out", lambda p, h: None)
        assert Path(info.renamed_to).suffix == ".zip"
        assert any(p.endswith("video.mp4") for p in info.extracted_files)


# ============================================================================ 2. 夸克链接
class TestQuarkLinkChars:
    """夸克分享 ID 里带 - 和 _ 时不能被截断。"""

    def test_dash_and_underscore_preserved(self):
        from videocaptioner.core.media_pipeline.link_parse import parse_links

        ln = parse_links("https://pan.quark.cn/s/f2c1e3d4-5b6a-4c7d-9e0f-1a2b3c4d5e6f")[0]
        assert ln.netdisk.value == "quark"
        assert ln.share_id == "f2c1e3d4-5b6a-4c7d-9e0f-1a2b3c4d5e6f"
        assert parse_links("pan.quark.cn/s/abc_def-123")[0].share_id == "abc_def-123"
        # 查询参数/后续文字不能被吞进 ID
        assert parse_links("https://pan.quark.cn/s/abc_def-123?pwd=ab12 提取码: ab12")[0].share_id == "abc_def-123"
        assert parse_links("https://pan.quark.cn/s/abc_def-123?pwd=ab12")[0].pwd == "ab12"

    def test_baidu_ids_unchanged(self):
        from videocaptioner.core.media_pipeline.link_parse import parse_links

        assert parse_links("https://pan.baidu.com/s/1XyZ_123-9?pwd=q1w2")[0].share_id == "1XyZ_123-9"


# ============================================================================ 3. LLM 断句/翻译分支
class TestPipelineLlmBranch:
    """勾选「LLM 优化/翻译」时流水线不能因 split_type 立刻崩。"""

    @pytest.fixture(autouse=True)
    def _isolate_appdata(self, tmp_path, monkeypatch):
        """隔离 user data：cfg 会读 settings.json / 写日志，不能碰本机真实 AppData。"""
        import videocaptioner.config as vc_config

        appdata = tmp_path / "appdata"
        (appdata / "cache").mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("VIDEOCAPTIONER_APPDATA", str(appdata))
        monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
        monkeypatch.setattr(vc_config, "CACHE_PATH", appdata / "cache")

    def _opts(self, **kw):
        from videocaptioner.core.media_pipeline.subtitle_runner import SubtitleOptions

        return SubtitleOptions(**kw)

    def _data(self):
        from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg

        return ASRData([
            ASRDataSeg("今天天气很好我们出去玩吧", 0, 1500),
            ASRDataSeg("明天可能会下雨", 1500, 2600),
        ])

    def test_split_type_mapping_accepts_chinese_enum_values(self):
        from videocaptioner.core.entities import SplitTypeEnum
        from videocaptioner.core.media_pipeline.subtitle_runner import _split_type_for_llm

        assert _split_type_for_llm(SplitTypeEnum.SENTENCE) == "sentence"
        assert _split_type_for_llm(SplitTypeEnum.SEMANTIC) == "semantic"
        assert _split_type_for_llm("句子分段") == "sentence"
        assert _split_type_for_llm("语义分段") == "semantic"
        assert _split_type_for_llm(None) == "sentence"

    def test_optimize_with_llm_runs_with_configured_split_type(self, monkeypatch):
        """实测崩溃点：SubtitleSplitter(split_type='句子分段') → ValueError。"""
        import videocaptioner.core.optimize.optimize as OPT
        import videocaptioner.core.split.split as SPLIT
        from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg
        from videocaptioner.core.entities import SplitTypeEnum
        from videocaptioner.core.media_pipeline import subtitle_runner as SR
        from videocaptioner.ui.common.config import cfg

        seen = {}

        def fake_split_by_llm(text, model, max_word_count_cjk=28, max_word_count_english=20, split_type="sentence"):
            seen["split_type"] = split_type
            return ["今天天气很好", "我们出去玩吧", "明天可能会下雨"]

        def fake_optimize(self, subtitle_data):
            return ASRData([ASRDataSeg(s.text + "！", s.start_time, s.end_time) for s in subtitle_data.segments])

        monkeypatch.setattr(SPLIT, "split_by_llm", fake_split_by_llm)
        monkeypatch.setattr(OPT.SubtitleOptimizer, "optimize_subtitle", fake_optimize)
        monkeypatch.setattr(cfg.split_type, "value", SplitTypeEnum.SEMANTIC)
        monkeypatch.setattr(
            "videocaptioner.ui.task_factory.TaskFactory.resolve_llm_settings",
            classmethod(lambda cls: {"base_url": "http://127.0.0.1:9/v1", "api_key": "k", "llm_model": "m", "thread_num": 2, "batch_size": 5}),
        )
        out = SR._wrap_and_style(self._data(), self._opts(use_llm=True, optimize=True))
        assert seen["split_type"] == "semantic"
        assert all(s.text.endswith("！") for s in out.segments)

    def test_translate_with_bing_translator_runs(self, monkeypatch):
        import videocaptioner.core.split.split as SPLIT
        from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg
        from videocaptioner.core.entities import TranslatorServiceEnum
        from videocaptioner.core.media_pipeline import subtitle_runner as SR
        from videocaptioner.ui.common.config import cfg

        # LLM 断句的输出必须能对齐回原文（SubtitleSplitter 按原文匹配），否则分段全丢
        monkeypatch.setattr(SPLIT, "split_by_llm", lambda text, model, **kw: ["今天天气很好", "我们出去玩吧", "明天可能会下雨"])
        monkeypatch.setattr(cfg.translator_service, "value", TranslatorServiceEnum.BING)
        monkeypatch.setattr(
            "videocaptioner.ui.task_factory.TaskFactory.resolve_llm_settings",
            classmethod(lambda cls: {"base_url": "http://127.0.0.1:9/v1", "api_key": "k", "llm_model": "m", "thread_num": 2, "batch_size": 5}),
        )
        got = {}

        class _FakeTranslator:
            def translate_subtitle(self, data):
                got["segs"] = len(data.segments)
                return ASRData([
                    ASRDataSeg(s.text, s.start_time, s.end_time, translated_text="T:" + s.text) for s in data.segments
                ])

        monkeypatch.setattr(
            "videocaptioner.ui.thread.subtitle_thread.create_translator_from_config",
            lambda config, custom_prompt="", callback=None: _FakeTranslator(),
        )
        out = SR._wrap_and_style(self._data(), self._opts(use_llm=True, translate=True))
        assert got["segs"] >= 1
        # 翻译结果写回 segment（GUI 用 translated_text 渲染双语字幕）
        assert any(s.translated_text and s.translated_text.startswith("T:") for s in out.segments)

    def test_llm_not_configured_says_so(self, monkeypatch):
        from videocaptioner.core.media_pipeline import subtitle_runner as SR
        from videocaptioner.core.media_pipeline.models import PipelineError

        monkeypatch.setattr(
            "videocaptioner.ui.task_factory.TaskFactory.resolve_llm_settings",
            classmethod(lambda cls: {"base_url": "", "api_key": "", "llm_model": "", "thread_num": 1, "batch_size": 10}),
        )
        with pytest.raises(PipelineError) as ei:
            SR._wrap_and_style(self._data(), self._opts(use_llm=True, optimize=True))
        assert "未配置" in ei.value.message

    def test_plain_path_never_calls_llm(self, monkeypatch):
        import videocaptioner.core.split.split as SPLIT
        from videocaptioner.core.media_pipeline import subtitle_runner as SR

        def boom(*a, **kw):
            raise AssertionError("未勾选 LLM 时不应调用 LLM 断句")

        monkeypatch.setattr(SPLIT, "split_by_llm", boom)
        out = SR._wrap_and_style(self._data(), self._opts(use_llm=False, optimize=True))
        # 本地规则断句：完整保留文本，不丢内容
        assert len(out.segments) >= 1
        assert "".join(s.text for s in out.segments).replace("，", "").replace(",", "") == "今天天气很好我们出去玩吧明天可能会下雨"


# ============================================================================ 4. 字幕烧录路径
@needs_ffmpeg
class TestBurnInPaths:
    """路径里带撇号/空格/中文时，烧录字幕仍要成功（libass 找不到文件是最常见的失败）。"""

    MINI_ASS = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 240\n"
        "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H000000FF,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:01.50,Default,,0,0,0,,Hello 字幕测试\n"
    )

    def _ffmpeg(self) -> str:
        from videocaptioner.core.media_pipeline.tool_finder import find_ffmpeg

        return find_ffmpeg()

    def _video(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [self._ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", "testsrc=size=320x240:rate=24:duration=1.0", "-c:v", "libx264", "-preset", "ultrafast",
             "-pix_fmt", "yuv420p", str(path)],
            capture_output=True,
            check=True,
        )
        return path

    def test_burn_in_with_apostrophe_and_spaces(self, tmp_path):
        from videocaptioner.core.media_pipeline import media as M

        src_dir = tmp_path / "下载 目录" / "Bob's 剧集"
        video = self._video(src_dir / "我的 视频 01.mp4")
        ass = src_dir / "我的 视频 01.ass"
        ass.write_text(self.MINI_ASS, encoding="utf-8")
        dst = tmp_path / "out" / "我的 视频 01.av1.mkv"
        dst.parent.mkdir()
        res = M.encode_to_av1(video, dst, subtitle_ass=ass, encoder_preference="libsvtav1", svtav1_preset=12, svtav1_crf=45)
        assert res.encoder == "libsvtav1"
        assert dst.is_file() and dst.stat().st_size > 1000

    def test_burn_in_with_filter_metacharacters(self, tmp_path):
        from videocaptioner.core.media_pipeline import media as M

        video = self._video(tmp_path / "clip.mp4")
        ass = tmp_path / "a,b;c[d] 字幕.ass"
        ass.write_text(self.MINI_ASS, encoding="utf-8")
        dst = tmp_path / "o.mkv"
        res = M.encode_to_av1(video, dst, subtitle_ass=ass, encoder_preference="libsvtav1", svtav1_preset=12, svtav1_crf=45)
        assert res.encoder == "libsvtav1" and dst.is_file()

    def test_command_has_no_outer_quotes_and_no_shell_metachars(self, tmp_path):
        """-vf 的值本身会被 ffmpeg 解析：不能再套单引号（库函数返回的就是最终值）。"""
        from videocaptioner.core.media_pipeline.media import build_av1_command

        cmd = build_av1_command("ffmpeg.exe", Path("in.mp4"), Path("out.mkv"), encoder="libsvtav1",
                                subtitle_ass=Path("D:/a b/Bob's 视频.ass"))
        vf = cmd[cmd.index("-vf") + 1]
        assert vf.startswith("ass=") and "'" not in vf.split("ass=", 1)[1].replace("\\'", "")


# ============================================================================ 5. 清除缓存
def _specs_in(cache_root: Path):
    """把真实缓存对象指到临时目录（cfg 已隔离；这里避免测试碰本机真实 AppData）。"""
    from diskcache import Cache

    return (
        ("llm_translation", Cache(str(cache_root / "llm_translation")), {}),
        ("asr_results", Cache(str(cache_root / "asr_results"), tag_index=True), {"tag_index": True}),
        ("tts_audio", Cache(str(cache_root / "tts_audio")), {}),
        ("translate_results", Cache(str(cache_root / "translate_results")), {}),
        ("version_state", Cache(str(cache_root / "version_state")), {}),
    )


class TestFreshCacheCleanable:
    """应用自己的 SQLite 缓存（关句柄会把 cache.db 的 mtime 刷成“现在”）必须能被清掉。"""

    def _env(self, tmp_path: Path):
        appdata = tmp_path / "appdata"
        temp = tmp_path / "temp"
        (appdata / "cache").mkdir(parents=True)
        temp.mkdir()
        return appdata, temp

    def _age(self, root: Path, seconds: int = 3600) -> None:
        old = time.time() - seconds
        for p in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            try:
                os.utime(p, (old, old))
            except OSError:
                pass
        os.utime(root, (old, old))

    def test_just_closed_cache_is_still_clearable(self, tmp_path, monkeypatch):
        """实测流程：启动时开着连接 → 用户点清除 → GUI 关句柄 → worker 清理。

        关闭会刷新 cache.db 的 mtime，旧逻辑因此判「最近 2 分钟仍在写入」而永远跳过。
        """
        from videocaptioner.core.utils import cache as cache_mod
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = self._env(tmp_path)
        specs = _specs_in(appdata / "cache")
        monkeypatch.setattr(cache_mod, "_CACHE_SPECS", specs)
        asr = specs[1][1]
        asr.set("k", b"x" * 2000)
        self._age(appdata / "cache" / "asr_results")
        scan = C.scan_cache(appdata_path=appdata, temp_dir=temp, updating=False, referenced_paths=[])
        asr_item = [i for i in scan.items if i.kind == C.KIND_APP_CACHE and "asr_results" in i.label]
        assert asr_item and not asr_item[0].skip_reason  # 识别完一小时没动 → 可清理
        # 模拟「清除缓存」对话框：先关句柄，再在 worker 线程里清理
        cache_mod._remember_mtimes_before_close()
        asr.close()
        bin_dir = tmp_path / "recycle_bin"

        def recycle(paths):
            # 模拟回收站：把目录整体移走（clear_cache 以“原路径是否还在”判定是否移走成功）
            bin_dir.mkdir(parents=True, exist_ok=True)
            for p in paths:
                shutil.move(str(p), str(bin_dir / Path(p).name))
            return True

        result = C.clear_cache(
            appdata_path=appdata, temp_dir=temp, updating=False, referenced_paths=[],
            cache_hooks=None, recycle_fn=recycle,
        )
        assert any(i.kind == C.KIND_APP_CACHE and "asr_results" in i.label for i in result.removed)
        assert not (appdata / "cache" / "asr_results").exists()
        assert (bin_dir / "asr_results" / "cache.db").is_file()  # 进了回收站，可还原

    def test_cache_really_written_recently_is_protected(self, tmp_path, monkeypatch):
        """刚真的写过数据（2 分钟内）的缓存仍要保护，不能因为修复把保护一起取消。"""
        from videocaptioner.core.utils import cache as cache_mod
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = self._env(tmp_path)
        specs = _specs_in(appdata / "cache")
        monkeypatch.setattr(cache_mod, "_CACHE_SPECS", specs)
        asr = specs[1][1]
        asr.set("fresh", b"y" * 2000)  # 刚写完，WAL 里有未合并数据
        cache_mod._remember_mtimes_before_close()
        asr.close()  # close 会把数据合并进 cache.db → mtime 是“刚刚”，但那确实是刚写入的数据
        result = C.clear_cache(
            appdata_path=appdata, temp_dir=temp, updating=False, referenced_paths=[],
            cache_hooks=None, recycle_fn=lambda paths: True,
        )
        assert not any(i.kind == C.KIND_APP_CACHE for i in result.removed)
        assert (appdata / "cache" / "asr_results" / "cache.db").exists()

    def test_reopened_cache_works_after_clear(self, tmp_path):
        """清理后重新打开句柄，读写照常（用户感知：清完还能继续用，不丢功能）。"""
        from videocaptioner.core.utils import cache as cache_mod

        appdata, _temp = self._env(tmp_path)
        cache = cache_mod.Cache(str(appdata / "cache" / "asr_results"))
        cache.set("a", b"1")
        cache_mod._remember_mtimes_before_close()
        cache.close()
        shutil.move(str(appdata / "cache" / "asr_results"), str(tmp_path / "bin" / "asr_results"))
        fresh = cache_mod.Cache(str(appdata / "cache" / "asr_results"))
        assert fresh.get("a") is None
        fresh.set("b", b"2")
        assert fresh.get("b") == b"2"
        fresh.close()


# ============================================================================ 6. 工具查找
class TestToolFinderPriority:
    def test_env_var_beats_path(self, tmp_path, monkeypatch):
        """用户用设置/环境变量指定的 7z/ffmpeg 必须优先于 PATH 里那一份。"""
        from videocaptioner.core.media_pipeline import tool_finder as T

        fake_7z = tmp_path / "custom7z.exe"
        fake_7z.write_bytes(b"x")
        fake_ff = tmp_path / "customffmpeg.exe"
        fake_ff.write_bytes(b"x")
        monkeypatch.setattr(shutil, "which", lambda name: rf"C:\PATH\tool\{name}")
        monkeypatch.setattr(T, "_windows_candidates", lambda exe: [])
        monkeypatch.setenv("VIDEOCAPTIONER_7Z_PATH", str(fake_7z))
        monkeypatch.setenv("VIDEOCAPTIONER_FFMPEG_PATH", str(fake_ff))
        assert T.find_7z() == str(fake_7z)
        assert T.find_ffmpeg() == str(fake_ff)

    def test_invalid_env_falls_back_to_path(self, tmp_path, monkeypatch):
        from videocaptioner.core.media_pipeline import tool_finder as T

        monkeypatch.setattr(shutil, "which", lambda name: rf"C:\PATH\tool\{name}")
        monkeypatch.setattr(T, "_windows_candidates", lambda exe: [])
        monkeypatch.setenv("VIDEOCAPTIONER_7Z_PATH", str(tmp_path / "not_exist.exe"))
        assert Path(T.find_7z()).name in ("7z", "7z.exe")
