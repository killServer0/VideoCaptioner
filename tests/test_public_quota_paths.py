"""Regression tests for PUBLIC quota metering on GUI/CLI code paths (mock LLM)."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def isolated_usage(tmp_path, monkeypatch):
    from videocaptioner.core.llm import public_service
    from videocaptioner.ui.common.config import cfg

    # Point the store's default directory at a temp dir; subtitle_thread binds
    # ``default_usage_store`` by name, so patching the function would not reach it.
    monkeypatch.setattr(public_service, "APPDATA_PATH", tmp_path)
    store = public_service.default_usage_store()
    assert store.path == tmp_path / "public_usage.json"
    return store, cfg


@pytest.fixture(scope="module", autouse=True)
def _qt_app():
    """One persistent QApplication so deferred queued slots from one GUI test cannot
    be delivered later inside another GUI test."""
    pytest.importorskip("PyQt5")
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    for _ in range(5):
        app.processEvents()


class TestCliQuotaMetering:
    def test_noop_public_split_does_not_consume_quota(self, isolated_usage, tmp_path, monkeypatch):
        """Sentence-level SRT + optimize disabled + free translation => PUBLIC split doesn't run (no LLM stage, no charge)."""
        from videocaptioner.cli.main import main

        store, _cfg = isolated_usage
        monkeypatch.setenv("VIDEOCAPTIONER_PUBLIC_DAILY_LIMIT", "2")
        srt = tmp_path / "in.srt"
        # Two multi-word lines: ASRData.is_word_timestamp() is False for sentence-level SRTs
        # (a single one-word cue would be misclassified as word-level).
        srt.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nHello world friends\n2\n00:00:01,200 --> 00:00:02,000\nThis is a sentence\n",
            encoding="utf-8",
        )
        empty = tmp_path / "c.toml"
        empty.write_text("", encoding="utf-8")

        class FakeTranslator:
            def translate_subtitle(self, data):
                for seg in data.segments:
                    seg.translated_text = "ZH:" + seg.text
                return data

        # Split only runs for word-level subtitles; this SRT is sentence-level, so
        # --llm-service public must not be charged even though split is enabled.
        with (
            patch("videocaptioner.core.llm.call_llm", side_effect=AssertionError("no LLM call expected")),
            patch("videocaptioner.core.translate.factory.TranslatorFactory.create_translator", lambda **kw: FakeTranslator()),
        ):
            rc = main(["subtitle", str(srt), "--llm-service", "public", "--no-optimize", "--translator", "bing", "--target-language", "zh-Hans", "--config", str(empty), "-o", str(tmp_path / "o.srt"), "-q"])
        assert rc == 0
        assert store.used_today() == 0

    def test_llm_translation_consumes_and_enforces_limit(self, isolated_usage, tmp_path, monkeypatch):
        from videocaptioner.cli.main import main

        store, _cfg = isolated_usage
        monkeypatch.setenv("VIDEOCAPTIONER_PUBLIC_DAILY_LIMIT", "2")

        class FakeTranslator:
            def translate_subtitle(self, data):
                for seg in data.segments:
                    seg.translated_text = "ZH:" + seg.text
                return data

        srt = tmp_path / "in.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
        empty = tmp_path / "c.toml"
        empty.write_text("", encoding="utf-8")
        with patch("videocaptioner.core.translate.factory.TranslatorFactory.create_translator", lambda **kw: FakeTranslator()):
            r1 = main(["subtitle", str(srt), "--translator", "llm", "--llm-service", "public", "--target-language", "en", "--config", str(empty), "-o", str(tmp_path / "a.srt"), "-q"])
            r2 = main(["subtitle", str(srt), "--translator", "llm", "--llm-service", "public", "--target-language", "en", "--config", str(empty), "-o", str(tmp_path / "b.srt"), "-q"])
            r3 = main(["subtitle", str(srt), "--translator", "llm", "--llm-service", "public", "--target-language", "en", "--config", str(empty), "-o", str(tmp_path / "c.srt"), "-q"])
        assert (r1, r2) == (0, 0)
        assert r3 == 2
        assert store.used_today() == 2
        assert not (tmp_path / "c.srt").exists()


class TestGuiQuotaMetering:
    def test_preflight_blocks_before_llm_probe(self, isolated_usage):
        from videocaptioner.core.entities import SubtitleConfig, SubtitleTask, TranslatorServiceEnum
        from videocaptioner.ui.thread import subtitle_thread as st_mod

        store, cfg = isolated_usage
        cfg.public_daily_limit.value = 30
        store._write(store.today(), 30)
        import tempfile

        task = SubtitleTask(
            subtitle_path=str(ROOT / "tests/fixtures/subtitle/sample_en.srt"),
            output_path=str(Path(tempfile.gettempdir()) / "vc_quota_test_out.srt"),
            subtitle_config=SubtitleConfig(
                base_url="https://ddg.bkfeng.top/v1",
                api_key="please-do-not-use-for-personal-purposes",
                llm_model="gpt-4o-mini",
                need_optimize=True,
                is_public_service=True,
                translator_service=TranslatorServiceEnum.BING,
            ),
        )
        thread = st_mod.SubtitleThread(task)
        errors = []
        thread.error.connect(errors.append)
        with patch.object(st_mod, "check_llm_connection", side_effect=AssertionError("probe must not run when quota exhausted")):
            thread.run()
        assert errors and "额度已用完" in errors[0]
        assert store.used_today() == 30
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            for _ in range(10):
                app.processEvents()

    def test_retranslate_thread_meters_quota(self, isolated_usage):
        """Selected-row retranslation through RetranslateThread consumes PUBLIC quota and stops at the limit."""
        from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg
        from videocaptioner.core.entities import SubtitleConfig, TranslatorServiceEnum
        from videocaptioner.core.translate.types import TargetLanguage
        from videocaptioner.ui.thread import subtitle_thread as st_mod

        store, cfg = isolated_usage
        cfg.public_daily_limit.value = 1
        store._write(store.today(), 0)

        class FakeT:
            def translate_subtitle(self, data):
                for seg in data.segments:
                    seg.translated_text = "ZH:" + seg.text
                return data

        rc = SubtitleConfig(
            base_url="https://ddg.bkfeng.top/v1",
            api_key="please-do-not-use-for-personal-purposes",
            llm_model="gpt-4o-mini",
            translator_service=TranslatorServiceEnum.OPENAI,
            target_language=TargetLanguage.SIMPLIFIED_CHINESE,
            is_public_service=True,
        )
        selected = ASRData([ASRDataSeg("Hello", 0, 1000)]).to_json()
        with patch.object(st_mod, "create_translator_from_config", lambda *a, **k: FakeT()):
            # 1st call: consumes the only unit and succeeds.
            rt = st_mod.RetranslateThread(selected, rc, "x.srt")
            done, errs = [], []
            rt.finished.connect(done.append)
            rt.error.connect(errs.append)
            rt.run()
            assert errs == []
            assert len(done) == 1 and "Hello" in str(done[0].values())
            assert store.used_today() == 1
            # 2nd call: quota exhausted -> refused before any translation.
            rt2 = st_mod.RetranslateThread(selected, rc, "x.srt")
            done2, errs2 = [], []
            rt2.finished.connect(done2.append)
            rt2.error.connect(errs2.append)
            rt2.run()
        assert done2 == []
        assert errs2 and "额度已用完" in errs2[0]
        assert store.used_today() == 1

