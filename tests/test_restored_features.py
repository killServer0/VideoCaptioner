"""Tests for restored v1.3.3 behaviours: split type, punctuation switch, summary, styles."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from videocaptioner.core.asr.asr_data import ASRDataSeg
from videocaptioner.core.entities import SplitTypeEnum
from videocaptioner.core.split import split_by_llm as split_by_llm_module
from videocaptioner.core.split.split import SubtitleSplitter
from videocaptioner.core.split.split_by_llm import split_by_llm


class _FakeResponse:
    def __init__(self, content: str):
        message = SimpleNamespace(content=content)
        self.choices = [SimpleNamespace(message=message)]


class TestSplitType:
    def test_enum_values(self):
        assert SplitTypeEnum.SEMANTIC.value == "语义分段"
        assert SplitTypeEnum.SENTENCE.value == "句子分段"

    def test_invalid_split_type_rejected(self):
        with pytest.raises(ValueError):
            SubtitleSplitter(thread_num=1, model="m", split_type="invalid")
        # split_by_llm degrades to returning the original text on any failure
        assert split_by_llm("你好世界", model="m", split_type="invalid") == ["你好世界"]

    @pytest.mark.parametrize(
        ("split_type", "expected_prompt"),
        [("sentence", "分句专家"), ("semantic", "按语义断点拆分")],
    )
    def test_split_type_selects_prompt(self, split_type, expected_prompt):
        captured = {}

        def fake_call(messages, model, temperature=1, **kwargs):
            captured["system"] = messages[0]["content"]
            return _FakeResponse("你好<br>世界")

        with patch.object(split_by_llm_module, "call_llm", fake_call):
            result = split_by_llm("你好世界", model="m", split_type=split_type)
        assert result == ["你好", "世界"]
        assert expected_prompt in captured["system"]

    def test_default_split_type_is_sentence(self):
        captured = {}

        def fake_call(messages, model, temperature=1, **kwargs):
            captured["system"] = messages[0]["content"]
            return _FakeResponse("你好<br>世界")

        with patch.object(split_by_llm_module, "call_llm", fake_call):
            split_by_llm("你好世界", model="m")
        # sentence.md mentions 分句; semantic.md mentions 语义断点
        assert "分句" in captured["system"]

    def test_splitter_passes_split_type_to_llm(self):
        captured = {}
        splitter = SubtitleSplitter(thread_num=1, model="m", split_type="semantic")

        def fake_split_by_llm(**kwargs):
            captured.update(kwargs)
            return ["你好", "世界"]

        segs = [ASRDataSeg("你", 0, 100), ASRDataSeg("好", 100, 200), ASRDataSeg("世", 200, 300), ASRDataSeg("界", 300, 400)]
        with patch("videocaptioner.core.split.split.split_by_llm", fake_split_by_llm):
            out = splitter._process_by_llm(segs)
        assert captured["split_type"] == "semantic"
        assert captured["model"] == "m"
        assert out


class TestEntityFields:
    def test_subtitle_config_restored_fields(self):
        from videocaptioner.core.entities import SubtitleConfig

        cfg = SubtitleConfig()
        assert cfg.split_type == "sentence"
        assert cfg.need_remove_punctuation is False
        assert cfg.is_public_service is False


class TestSummary:
    def test_normalize_structured(self):
        from videocaptioner.core.analysis.summarizer import normalize_summary

        r = normalize_summary({"summary": " a talk ", "terms": {"entities": ["Tesla"], "keywords": ["AC"]}})
        assert r == {"summary": "a talk", "terms": {"entities": ["Tesla"], "keywords": ["AC"]}}

    def test_normalize_non_json_fallback(self):
        from videocaptioner.core.analysis.summarizer import normalize_summary

        r = normalize_summary(None, "plain summary text")
        assert r["summary"] == "plain summary text"
        assert r["terms"] == {"entities": [], "keywords": []}

    def test_summarizer_uses_prompt_and_model(self):
        from videocaptioner.core.analysis import summarizer as mod

        captured = {}

        def fake_call(messages, model, **kwargs):
            captured["messages"] = messages
            captured["model"] = model
            return _FakeResponse('{"summary": "关于特斯拉", "terms": {"entities": ["特斯拉"], "keywords": ["无线输电"]}}')

        s = mod.SubtitleSummarizer(model="gpt-x", max_chars=3000)
        with patch.object(mod, "call_llm", fake_call):
            result = s.summarize("字幕" * 5000)
        assert result["summary"] == "关于特斯拉"
        assert result["terms"]["entities"] == ["特斯拉"]
        assert captured["model"] == "gpt-x"
        assert "视频分析师" in captured["messages"][0]["content"]
        assert len(captured["messages"]) == 2
        # 3000 char cap
        assert len(captured["messages"][1]["content"]) <= 3000 + len("summarize the video content:\n")

    def test_summarizer_invalid_json_falls_back(self):
        from videocaptioner.core.analysis import summarizer as mod

        with patch.object(mod, "call_llm", lambda **kw: _FakeResponse("看起来像纯文本摘要")):
            result = mod.SubtitleSummarizer(model="m").summarize("hello")
        assert result["summary"].strip() != ""
        assert result["terms"] == {"entities": [], "keywords": []}

    def test_format_for_prompt(self):
        from videocaptioner.core.analysis.summarizer import format_summary_for_prompt

        text = format_summary_for_prompt({"summary": "S", "terms": {"entities": ["A", "B"], "keywords": ["k1"]}})
        assert "S" in text and "A、B" in text and "k1" in text
        assert format_summary_for_prompt({"summary": "", "terms": {}}) == ""


class TestRestoredStyles:
    def _dir(self):
        return Path(__file__).resolve().parents[1] / "resource" / "subtitle_style"

    def test_restored_styles_exist_and_load(self):
        from videocaptioner.core.subtitle.style_manager import list_styles, load_style

        names = {s.name for s in list_styles(self._dir())}
        assert {"default", "anime", "vertical", "经典绿字", "毕导科普风", "番剧可爱风"} <= names
        # v1.4.2 presets untouched
        default = load_style("default", self._dir(), mode="ass")
        assert default is not None and default.primary_color == "#ffffff" and default.font_name == "Noto Sans SC"
        # restored styles keep v1.3.3 parameters
        green = load_style("经典绿字", self._dir(), mode="ass")
        assert green.primary_color == "#65ff5a" and green.font_size == 42 and green.font_name == "Microsoft YaHei"
        bidao = load_style("毕导科普风", self._dir(), mode="ass")
        assert bidao.font_size == 44 and bidao.primary_color == "#f1e8e6"
        assert bidao.outline_color == "#060606"
        cute = load_style("番剧可爱风", self._dir(), mode="ass")
        assert cute.font_size == 46 and cute.outline_width == 2.6 and cute.outline_color == "#f59709"
        assert cute.secondary is not None and cute.secondary.font_size == 26

    def test_restored_style_renders_ass(self):
        from videocaptioner.core.subtitle.style_manager import load_style

        s = load_style("毕导科普风", self._dir(), mode="ass")
        ass = s.to_ass_string()
        assert "Microsoft YaHei" in ass and "&H00e6e8f1" in ass and "&H00060606" in ass
