"""r11 体检修复的回归测试：GUI 设置继承遗漏、运行期开关、DeepLX、FasterWhisper 校验、坏设置容错、环境变量恢复。"""

from __future__ import annotations

import json
import os
from argparse import Namespace
from pathlib import Path

import pytest


class TestGuiSettingsAudit:
    def test_cache_and_need_video_mapped(self):
        from videocaptioner.cli.gui_settings import map_gui_settings

        out = map_gui_settings(
            {
                "Cache": {"CacheEnabled": False},
                "Video": {"NeedVideo": False, "UseSubtitleStyle": False},
            }
        )
        assert out["cache"]["enabled"] is False
        assert out["synthesize"]["need_video"] is False
        assert out["synthesize"]["use_style"] is False

    def test_use_style_false_ignores_preset_and_rounded_card(self):
        from videocaptioner.cli.gui_settings import map_gui_settings

        out = map_gui_settings(
            {
                "Video": {"UseSubtitleStyle": False},
                "SubtitleStyle": {"RenderMode": "圆角背景", "StyleName": "anime"},
                "RoundedBgStyle": {
                    "FontName": "Noto Sans SC",
                    "FontSize": 40,
                    "BgColor": "#000000",
                    "TextColor": "#FFFFFF",
                    "CornerRadius": 20,
                    "PaddingH": 10,
                    "PaddingV": 10,
                    "MarginBottom": 10,
                    "LineSpacing": 5,
                    "LetterSpacing": 1,
                },
            }
        )
        syn = out["synthesize"]
        assert syn["use_style"] is False
        assert "style" not in syn and "style_override" not in syn

    def test_use_style_true_maps_preset_and_rounded_card(self):
        from videocaptioner.cli.gui_settings import map_gui_settings

        out = map_gui_settings(
            {
                "Video": {"UseSubtitleStyle": True},
                "SubtitleStyle": {"RenderMode": "圆角背景", "StyleName": "anime"},
                "RoundedBgStyle": {
                    "FontName": "My Font",
                    "FontSize": 44,
                    "BgColor": "#101010",
                    "TextColor": "#EEEEEE",
                    "CornerRadius": 9,
                    "PaddingH": 12,
                    "PaddingV": 8,
                    "MarginBottom": 20,
                    "LineSpacing": 4,
                    "LetterSpacing": 2,
                },
            }
        )
        syn = out["synthesize"]
        assert syn["use_style"] is True
        assert syn["style"] == "anime"
        ov = json.loads(syn["style_override"])
        assert ov == {
            "font_name": "My Font",
            "font_size": 44,
            "text_color": "#EEEEEE",
            "bg_color": "#101010",
            "corner_radius": 9,
            "padding_h": 12,
            "padding_v": 8,
            "margin_bottom": 20,
            "line_spacing": 4,
            "letter_spacing": 2,
        }

    def test_corrupt_gui_field_types_do_not_crash(self):
        from videocaptioner.cli.gui_settings import map_gui_settings

        out = map_gui_settings(
            {
                "Translate": {"ThreadNum": "abc", "BatchSize": None, "NeedReflectTranslate": False},
                "Subtitle": {"MaxWordCountCJK": "oops", "MaxWordCountEnglish": 17, "NeedOptimize": False},
                "FasterWhisper": {"VadThreshold": "not-a-number"},
                "Video": {"NeedVideo": "false", "UseSubtitleStyle": True},
                "SubtitleStyle": {"RenderMode": "圆角背景"},
                "RoundedBgStyle": {
                    "FontSize": "bad",
                    "CornerRadius": 15,
                },
            }
        )
        assert "thread_num" not in out["subtitle"] and "batch_size" not in out["subtitle"]
        assert out["subtitle"]["max_word_count_english"] == 17
        assert "max_word_count_cjk" not in out["subtitle"]
        assert "vad_threshold" not in out.get("transcribe", {}).get("faster_whisper", {})
        assert json.loads(out["synthesize"]["style_override"])["corner_radius"] == 15
        # 字符串 "false" 不能当 True（GUI 正常存 bool，但坏文件也应尽量安全）
        assert out["synthesize"]["need_video"] is False

    def test_build_config_survives_corrupt_fields(self, monkeypatch, tmp_path):
        from videocaptioner.cli.config import build_config, get

        p = tmp_path / "settings.json"
        p.write_text(
            json.dumps(
                {
                    "Translate": {"ThreadNum": "bad", "BatchSize": {}},
                    "Subtitle": {"MaxWordCountCJK": []},
                    "FasterWhisper": {"VadThreshold": "x"},
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("VIDEOCAPTIONER_GUI_SETTINGS", str(p))
        monkeypatch.setenv("VIDEOCAPTIONER_NO_GUI_SETTINGS", "")
        cfg = build_config(config_path=tmp_path / "none.toml")
        assert get(cfg, "subtitle.thread_num") == 4
        assert get(cfg, "subtitle.max_word_count_cjk") == 18
        assert get(cfg, "transcribe.faster_whisper.vad_threshold") == 0.5


class TestRuntimeSwitches:
    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch):
        for k in (
            "VIDEOCAPTIONER_GUI_SETTINGS",
            "VIDEOCAPTIONER_NO_GUI_SETTINGS",
            "VIDEOCAPTIONER_CACHE_ENABLED",
            "VIDEOCAPTIONER_SYNTHESIZE_NEED_VIDEO",
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "OPENAI_MODEL",
            "VIDEOCAPTIONER_LLM_API_KEY",
            "VIDEOCAPTIONER_LLM_API_BASE",
            "VIDEOCAPTIONER_LLM_MODEL",
            "VIDEOCAPTIONER_LLM_SERVICE",
            "VIDEOCAPTIONER_OLD_DAY_API_KEY",
            "VIDEOCAPTIONER_OLD_DAY_API_BASE",
            "VIDEOCAPTIONER_OLD_DAY_MODEL",
        ):
            monkeypatch.delenv(k, raising=False)

    def test_cache_switch_applied_at_runtime(self, monkeypatch, tmp_path):
        from videocaptioner.cli.main import _load_config
        from videocaptioner.core.utils import cache

        p = tmp_path / "settings.json"
        p.write_text(json.dumps({"Cache": {"CacheEnabled": False}}), encoding="utf-8")
        monkeypatch.setenv("VIDEOCAPTIONER_GUI_SETTINGS", str(p))
        monkeypatch.setenv("VIDEOCAPTIONER_NO_GUI_SETTINGS", "")
        previous = cache.is_cache_enabled()
        try:
            cfg = _load_config(Namespace(config=None))
            assert cfg["cache"]["enabled"] is False
            assert cache.is_cache_enabled() is False

            p.write_text(json.dumps({"Cache": {"CacheEnabled": True}}), encoding="utf-8")
            cfg2 = _load_config(Namespace(config=None))
            assert cfg2["cache"]["enabled"] is True
            assert cache.is_cache_enabled() is True
        finally:
            if previous:
                cache.enable_cache()
            else:
                cache.disable_cache()

    def test_need_video_env_override(self, monkeypatch, tmp_path):
        from videocaptioner.cli.config import build_config, get

        monkeypatch.setenv("VIDEOCAPTIONER_SYNTHESIZE_NEED_VIDEO", "false")
        cfg = build_config(config_path=tmp_path / "none.toml")
        assert get(cfg, "synthesize.need_video") is False

    def test_process_honors_need_video_false(self, monkeypatch, tmp_path):
        from videocaptioner.cli.commands import process as process_module

        calls = {"transcribe": 0, "subtitle": 0, "synthesize": 0}

        def fake_transcribe(args, config):
            calls["transcribe"] += 1
            Path(args.output).write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
            return 0

        def fake_subtitle(args, config):
            calls["subtitle"] += 1
            Path(args.output).write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
            return 0

        def fake_synthesize(args, config):
            calls["synthesize"] += 1
            return 0

        monkeypatch.setattr("videocaptioner.cli.commands.transcribe.run", fake_transcribe)
        monkeypatch.setattr("videocaptioner.cli.commands.subtitle.run", fake_subtitle)
        monkeypatch.setattr("videocaptioner.cli.commands.synthesize.run", fake_synthesize)
        monkeypatch.setattr(process_module, "job_journal", _FakeJournal())

        video = tmp_path / "in.mp4"
        video.write_bytes(b"\x00" * 64)
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        args = Namespace(
            input=str(video), output=str(out_dir), translator=None, target_language=None,
            no_translate=False, no_optimize=False, no_split=False, no_synthesize=False,
            dub=False, dub_only=False, config=None, asr="bijian", language="en",
            verbose=False, quiet=True, whisper_api_key=None, whisper_api_base=None, resume_job=None,
        )
        config = {
            "llm": {"api_key": "sk-test", "api_base": "https://example.invalid/v1", "model": "gpt-4o-mini", "service": "openai"},
            "transcribe": {"asr": "bijian"},
            "subtitle": {
                "optimize": True, "split": True, "translate": False, "thread_num": 1,
                "batch_size": 2, "max_word_count_cjk": 30, "max_word_count_english": 20,
                "split_type": "sentence", "remove_punctuation": True,
            },
            "translate": {"service": "bing", "target_language": "zh-Hans", "reflect": False},
            "synthesize": {
                "subtitle_mode": "hard", "quality": "low", "layout": "target-above",
                "render_mode": "ass", "need_video": False, "use_style": True,
            },
        }
        rc = process_module.run(args, config)
        assert rc == 0
        assert calls == {"transcribe": 1, "subtitle": 1, "synthesize": 0}
        assert not any(out_dir.glob("*_captioned*")) and not any(out_dir.glob("*_subtitled*"))


class _FakeJournal:
    STAGE_TRANSCRIBE = "transcribe"
    STAGE_SUBTITLE = "subtitle"
    STAGE_SYNTHESIS = "synthesis"


class TestStyleDefaultsAndOverrides:
    def test_synthesize_resolve_style_use_style_false_returns_core_defaults(self):
        from videocaptioner.cli.commands.synthesize import _resolve_style

        config = {"synthesize": {"use_style": False, "render_mode": "rounded", "style": "default", "style_override": ""}}
        mode, ass_style, rounded_style, font_file, style = _resolve_style(config, verbose=False)
        assert mode == "rounded" and ass_style == "" and rounded_style is None and font_file is None and style is None

        config["synthesize"]["render_mode"] = "ass"
        mode2, ass_style2, rounded_style2, _, _ = _resolve_style(config, verbose=False)
        assert mode2 == "ass" and ass_style2 == "" and rounded_style2 is None

    def test_synthesize_explicit_style_override_still_applies(self):
        from videocaptioner.cli.commands.synthesize import _resolve_style

        config = {"synthesize": {"use_style": False, "render_mode": "rounded", "style": "default", "style_override": json.dumps({"font_size": 66})}}
        mode, _, rounded_style, _, _ = _resolve_style(config, verbose=False)
        assert mode == "rounded" and rounded_style and rounded_style["font_size"] == 66

    def test_explicit_cli_style_flags_reenable_use_style(self):
        from videocaptioner.cli.main import _build_cli_overrides, build_parser

        args = build_parser().parse_args(["synthesize", "v.mp4", "-s", "s.srt", "--style", "anime"])
        overrides = _build_cli_overrides(args)
        assert overrides["synthesize"]["use_style"] is True


class TestDeepLX:
    def test_validate_subtitle_free_for_deeplx_without_llm_key(self):
        from videocaptioner.cli.validators import resolve_subtitle_stages, validate_subtitle

        config = {
            "llm": {"api_key": ""},
            "subtitle": {"optimize": True, "split": True, "translate": True},
            "translate": {"service": "deeplx"},
        }
        stages = resolve_subtitle_stages(config)
        assert stages.optimize is False and stages.split is False and stages.translate is True
        assert stages.skipped_llm == ("optimization", "split")
        assert validate_subtitle(config) is True

    def test_subtitle_deeplx_uses_deeplx_translator_and_endpoint(self, monkeypatch, tmp_path):
        from videocaptioner.cli.commands.subtitle import run
        from videocaptioner.core.translate import TranslatorType

        captured = {}

        class FakeTranslator:
            def translate_subtitle(self, asr_data):
                for seg in asr_data.segments:
                    seg.translated_text = "你好"
                return asr_data

        def fake_create(**kwargs):
            captured["type"] = kwargs.get("translator_type")
            captured["endpoint"] = os.environ.get("DEEPLX_ENDPOINT")
            return FakeTranslator()

        monkeypatch.setattr("videocaptioner.core.translate.factory.TranslatorFactory.create_translator", fake_create)
        monkeypatch.delenv("DEEPLX_ENDPOINT", raising=False)

        srt = tmp_path / "in.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
        args_namespace = Namespace(
            input=str(srt), output=str(tmp_path / "out.srt"), quiet=True, verbose=False,
            translator="deeplx", target_language=None, no_translate=False,
            no_optimize=True, no_split=True, prompt=None, prompt_file=None, layout=None,
        )
        config = {
            "llm": {"api_key": "", "api_base": "", "model": ""},
            "subtitle": {"optimize": False, "split": False, "translate": True, "thread_num": 1, "batch_size": 5},
            "translate": {"service": "deeplx", "target_language": "zh-Hans", "reflect": False, "deeplx_endpoint": ""},
        }
        rc = run(args_namespace, config)
        assert rc == 0
        assert captured["type"] is TranslatorType.DEEPLX
        assert captured["endpoint"] in (None, "https://api.deeplx.org/translate")
        assert captured["endpoint"] != ""
        assert "DEEPLX_ENDPOINT" not in os.environ

        captured.clear()
        monkeypatch.setenv("DEEPLX_ENDPOINT", "https://old.example/translate")
        config["translate"]["deeplx_endpoint"] = "https://my.deeplx.example/translate"
        srt2 = tmp_path / "in2.srt"
        srt2.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
        args_namespace.input = str(srt2)
        args_namespace.output = str(tmp_path / "out2.srt")
        rc2 = run(args_namespace, config)
        assert rc2 == 0
        assert captured["endpoint"] == "https://my.deeplx.example/translate"
        # 命令结束后恢复原环境，不泄漏给后续调用
        assert os.environ.get("DEEPLX_ENDPOINT") == "https://old.example/translate"


class TestFasterWhisperValidator:
    def _patch_dirs(self, monkeypatch, tmp_path, appbin, bundled):
        from videocaptioner.cli import validators
        from videocaptioner.core.asr import faster_whisper as fw

        monkeypatch.setattr(fw, "BIN_PATH", appbin)
        monkeypatch.setattr(fw, "BUNDLED_BIN_PATH", bundled)
        monkeypatch.setattr(validators.shutil, "which", lambda *args, **kwargs: None)

    def test_finds_exe_in_appdata_bin_without_path(self, monkeypatch, tmp_path):
        from videocaptioner.cli.validators import validate_transcribe

        appbin = tmp_path / "appbin"
        xxl = appbin / "Faster-Whisper-XXL"
        xxl.mkdir(parents=True)
        (xxl / "faster-whisper-xxl.exe").write_bytes(b"MZ")
        bundled = tmp_path / "bundled"
        bundled.mkdir()
        self._patch_dirs(monkeypatch, tmp_path, appbin, bundled)
        config = {"transcribe": {"asr": "faster-whisper", "faster_whisper": {"program": "faster-whisper-xxl.exe", "device": "cuda"}}}
        assert validate_transcribe(config) is True

    def test_finds_explicit_absolute_program_path(self, monkeypatch, tmp_path):
        from videocaptioner.cli.validators import validate_transcribe

        exe = tmp_path / "custom-faster-whisper.exe"
        exe.write_bytes(b"MZ")
        self._patch_dirs(monkeypatch, tmp_path, tmp_path / "none1", tmp_path / "none2")
        config = {"transcribe": {"asr": "faster-whisper", "faster_whisper": {"program": str(exe), "device": "cpu"}}}
        assert validate_transcribe(config) is True

    def test_missing_exe_still_fails(self, monkeypatch, tmp_path):
        from videocaptioner.cli.validators import validate_transcribe

        empty1 = tmp_path / "empty1"
        empty1.mkdir()
        empty2 = tmp_path / "empty2"
        empty2.mkdir()
        self._patch_dirs(monkeypatch, tmp_path, empty1, empty2)
        config = {"transcribe": {"asr": "faster-whisper", "faster_whisper": {"program": "faster-whisper-xxl.exe", "device": "cuda"}}}
        assert validate_transcribe(config) is False


class TestCliExplicitOverrides:
    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch):
        for k in (
            "VIDEOCAPTIONER_GUI_SETTINGS", "VIDEOCAPTIONER_NO_GUI_SETTINGS",
            "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL",
            "VIDEOCAPTIONER_LLM_API_KEY", "VIDEOCAPTIONER_LLM_API_BASE",
            "VIDEOCAPTIONER_LLM_MODEL", "VIDEOCAPTIONER_LLM_SERVICE",
        ):
            monkeypatch.delenv(k, raising=False)

    def _write_gui(self, tmp_path, monkeypatch, llm):
        p = tmp_path / "settings.json"
        p.write_text(json.dumps({"LLM": llm}, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setenv("VIDEOCAPTIONER_GUI_SETTINGS", str(p))
        monkeypatch.setenv("VIDEOCAPTIONER_NO_GUI_SETTINGS", "")
        return p

    def test_cli_api_overrides_beat_gui_old_day_resolver(self, monkeypatch, tmp_path):
        from videocaptioner.cli.config import build_config

        self._write_gui(tmp_path, monkeypatch, {
            "LLMService": "旧日专用通道",
            "OldDay_API_Base": "http://127.0.0.1:8326/v1",
            "OldDay_API_Key": "sk-gui-oldday",
            "OldDay_Model": "gui-oldday-model",
        })
        cfg = build_config(config_path=tmp_path / "none.toml")
        assert cfg["llm"]["api_key"] == "sk-gui-oldday"

        cfg_cli = build_config(
            config_path=tmp_path / "none.toml",
            cli_overrides={"llm": {"api_key": "sk-cli", "api_base": "https://custom.example/v1", "model": "cli-model"}},
        )
        assert cfg_cli["llm"]["api_key"] == "sk-cli"
        assert cfg_cli["llm"]["api_base"] == "https://custom.example/v1"
        assert cfg_cli["llm"]["model"] == "cli-model"

    def test_cli_api_overrides_beat_gui_public_resolver(self, monkeypatch, tmp_path):
        from videocaptioner.cli.config import build_config

        self._write_gui(tmp_path, monkeypatch, {
            "LLMService": "软件公益模型",
            "Public_API_Base": "https://ddg.bkfeng.top/v1",
            "Public_API_Key": "public-key",
            "Public_Model": "public-model",
        })
        cfg = build_config(config_path=tmp_path / "none.toml")
        assert cfg["llm"]["_public_effective"] is True
        cfg_cli = build_config(
            config_path=tmp_path / "none.toml",
            cli_overrides={"llm": {"api_key": "sk-cli", "api_base": "https://custom.example/v1", "model": "cli-model"}},
        )
        assert cfg_cli["llm"]["api_key"] == "sk-cli"
        assert cfg_cli["llm"]["api_base"] == "https://custom.example/v1"
        assert cfg_cli["llm"]["model"] == "cli-model"
        assert cfg_cli["llm"]["_public_effective"] is False

    def test_build_cli_overrides_carries_api_key_base_model(self):
        from videocaptioner.cli.main import _build_cli_overrides, build_parser

        args = build_parser().parse_args(
            ["subtitle", "in.srt", "--api-key", "sk-cli", "--api-base", "https://custom.example/v1", "--model", "m"]
        )
        overrides = _build_cli_overrides(args)
        assert overrides["llm"] == {"api_key": "sk-cli", "api_base": "https://custom.example/v1", "model": "m"}


class TestEnvGuard:
    def test_env_restored_after_success_and_exception(self, monkeypatch):
        from videocaptioner.cli.env_guard import restore_env_after_run

        monkeypatch.setenv("OPENAI_API_KEY", "old-key")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://old.example/v1")
        monkeypatch.delenv("DEEPLX_ENDPOINT", raising=False)

        @restore_env_after_run
        def ok():
            os.environ["OPENAI_API_KEY"] = "new-key"
            os.environ["DEEPLX_ENDPOINT"] = "https://temp.example"
            return 7

        assert ok() == 7
        assert os.environ["OPENAI_API_KEY"] == "old-key"
        assert "DEEPLX_ENDPOINT" not in os.environ

        @restore_env_after_run
        def boom():
            os.environ["OPENAI_BASE_URL"] = "https://new.example/v1"
            raise RuntimeError("x")

        with pytest.raises(RuntimeError):
            boom()
        assert os.environ["OPENAI_BASE_URL"] == "https://old.example/v1"

    def test_transcribe_env_does_not_leak(self, monkeypatch, tmp_path):
        from videocaptioner.cli.commands import transcribe as transcribe_module

        # 只走到写环境变量之后立刻在别处返回，验证装饰器在早退时也恢复
        monkeypatch.setenv("OPENAI_API_KEY", "old-key")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://old.example/v1")
        video = tmp_path / "missing.mp4"
        args = Namespace(input=str(video), output=None, verbose=False, quiet=True, word_timestamps=False)
        config = {"whisper_api": {"api_key": "new-key", "api_base": "https://new.example/v1"}, "transcribe": {"asr": "whisper-api"}}
        rc = transcribe_module.run(args, config)
        assert rc != 0
        assert os.environ["OPENAI_API_KEY"] == "old-key"
        assert os.environ["OPENAI_BASE_URL"] == "https://old.example/v1"


def test_defaults_include_new_r11_keys():
    from videocaptioner.cli.config import DEFAULTS

    assert DEFAULTS["cache"]["enabled"] is True
    assert DEFAULTS["synthesize"]["need_video"] is True
    assert DEFAULTS["synthesize"]["use_style"] is True
    assert DEFAULTS["synthesize"]["style_override"] == ""
    assert DEFAULTS["subtitle"]["custom_prompt"] == ""
    assert DEFAULTS["transcribe"]["faster_whisper"]["program"] == "faster-whisper-xxl.exe"
    assert DEFAULTS["transcribe"]["faster_whisper"]["model_dir"] == ""
    assert DEFAULTS["transcribe"]["faster_whisper"]["one_word"] is True
