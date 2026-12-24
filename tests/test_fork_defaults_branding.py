"""Tests for round-2 fork changes: default-on subtitle auto-wrapping, default migration,
restored v1.3.3 switches and fork branding/links."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
VIDEOCAPTIONER = ROOT / "videocaptioner"
# Keep the QApplication alive for the whole module: if it is garbage-collected,
# qfluentwidgets ConfigItems created under it are deleted too (breaks later GUI tests).
_QT_APP = None


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
class TestDefaultOn:
    def test_gui_need_split_defaults_true(self):
        from videocaptioner.ui.common.config import Config

        assert Config().need_split.value is True

    def test_subtitle_config_default_need_split_true(self):
        from videocaptioner.core.entities import SubtitleConfig

        assert SubtitleConfig().need_split is True

    def test_transcribe_config_defaults(self):
        from videocaptioner.core.entities import TranscribeConfig

        cfg = TranscribeConfig()
        assert cfg.need_word_time_stamp is True
        assert cfg.use_asr_cache is True

    def test_cli_defaults(self):
        from videocaptioner.cli.config import DEFAULTS

        assert DEFAULTS["subtitle"]["split"] is True
        assert DEFAULTS["subtitle"]["split_type"] == "sentence"
        assert DEFAULTS["subtitle"]["remove_punctuation"] is True
        assert DEFAULTS["transcribe"]["use_asr_cache"] is True

    def test_transcribe_task_requests_word_timestamps_by_default(self):
        from videocaptioner.ui.task_factory import TaskFactory

        task = TaskFactory.create_transcribe_task("D:/tmp/demo.mp4", need_next_task=True)
        assert task.transcribe_config.need_word_time_stamp is True
        assert task.transcribe_config.use_asr_cache is True

    def test_subtitle_task_carries_split_by_default(self):
        from videocaptioner.ui.common.config import cfg
        from videocaptioner.ui.task_factory import TaskFactory

        saved = (cfg.need_split.value, cfg.need_optimize.value, cfg.need_translate.value)
        try:
            cfg.need_split.value = True
            cfg.need_optimize.value = False
            cfg.need_translate.value = False
            task = TaskFactory.create_subtitle_task(str(ROOT / "tests/fixtures/subtitle/sample_en.srt"))
            assert task.subtitle_config.need_split is True
            assert task.subtitle_config.split_type in ("sentence", "semantic")
        finally:
            cfg.need_split.value, cfg.need_optimize.value, cfg.need_translate.value = saved


# ---------------------------------------------------------------------------
# One-time migration for existing installations
# ---------------------------------------------------------------------------
class _Item:
    def __init__(self, value):
        self.value = value


class _DummyConfig:
    def __init__(self, need_split=True, revision=0, llm_service=None):
        from videocaptioner.core.entities import LLMServiceEnum

        self.need_split = _Item(need_split)
        self.fork_defaults_revision = _Item(revision)
        # 新装默认 = 旧日专用通道；老安装里保存的是 OpenAI 兼容
        self.llm_service = _Item(llm_service or LLMServiceEnum.OLD_DAY)

    def set(self, item, value):
        item.value = value


class TestMigration:
    def test_old_install_with_split_off_is_enabled_once(self):
        from videocaptioner.core.entities import LLMServiceEnum
        from videocaptioner.ui.common.config import FORK_DEFAULTS_REVISION, migrate_fork_defaults

        dummy = _DummyConfig(need_split=False, revision=0, llm_service=LLMServiceEnum.OPENAI)
        assert migrate_fork_defaults(dummy) is True
        assert dummy.need_split.value is True
        # 老安装的 OpenAI 兼容默认值也一并迁到新默认通道
        assert dummy.llm_service.value is LLMServiceEnum.OLD_DAY
        assert dummy.fork_defaults_revision.value == FORK_DEFAULTS_REVISION

    def test_migration_runs_only_once(self):
        from videocaptioner.core.entities import LLMServiceEnum
        from videocaptioner.ui.common.config import migrate_fork_defaults

        dummy = _DummyConfig(need_split=False, revision=0)
        assert migrate_fork_defaults(dummy) is True
        dummy.set(dummy.need_split, False)  # user turns it off after migration
        dummy.set(dummy.llm_service, LLMServiceEnum.OPENAI)  # user picks another provider later
        assert migrate_fork_defaults(dummy) is False
        assert dummy.need_split.value is False
        assert dummy.llm_service.value is LLMServiceEnum.OPENAI

    def test_explicit_other_provider_is_kept_on_migration(self):
        from videocaptioner.core.entities import LLMServiceEnum
        from videocaptioner.ui.common.config import migrate_fork_defaults

        dummy = _DummyConfig(need_split=True, revision=1, llm_service=LLMServiceEnum.DEEPSEEK)
        migrate_fork_defaults(dummy)
        assert dummy.llm_service.value is LLMServiceEnum.DEEPSEEK

    def test_new_install_defaults_to_old_day_first(self):
        from videocaptioner.core.entities import LLMServiceEnum
        from videocaptioner.ui.common.config import Config

        c = Config()
        assert c.llm_service.defaultValue is LLMServiceEnum.OLD_DAY
        assert list(LLMServiceEnum)[0] is LLMServiceEnum.OLD_DAY
        assert LLMServiceEnum.OLD_DAY.value == "旧日专用通道"

    def test_user_can_disable_after_marker(self):
        from videocaptioner.ui.common.config import FORK_DEFAULTS_REVISION, migrate_fork_defaults

        dummy = _DummyConfig(need_split=False, revision=FORK_DEFAULTS_REVISION)
        assert migrate_fork_defaults(dummy) is False
        assert dummy.need_split.value is False

    def test_fresh_install_gets_new_default_without_being_forced(self):
        from videocaptioner.ui.common.config import FORK_DEFAULTS_REVISION, migrate_fork_defaults

        dummy = _DummyConfig(need_split=True, revision=0)
        assert migrate_fork_defaults(dummy) is False
        assert dummy.need_split.value is True
        assert dummy.fork_defaults_revision.value == FORK_DEFAULTS_REVISION

    def test_gui_main_invokes_migration(self):
        text = (VIDEOCAPTIONER / "ui" / "main.py").read_text(encoding="utf-8")
        assert "migrate_fork_defaults()" in text


# ---------------------------------------------------------------------------
# Local rule-based auto-wrapping fallback (no LLM available)
# ---------------------------------------------------------------------------
class TestRuleBasedAutoWrap:
    def test_splitter_without_llm_wraps_and_assigns_timestamps(self):
        from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg
        from videocaptioner.core.split import split as split_mod
        from videocaptioner.core.split.split import SubtitleSplitter

        text = (
            "大家好今天我们带来的是一款字幕工具它可以把长句子自动拆成适合阅读的短句并放到对应的时间位置"
        )
        asr = ASRData([ASRDataSeg(text, 1000, 9000)])
        splitter = SubtitleSplitter(
            thread_num=1, model="gpt-4o-mini", max_word_count_cjk=18, max_word_count_english=12, use_llm=False
        )
        try:
            with patch.object(split_mod, "split_by_llm", side_effect=AssertionError("LLM must not be called")):
                out = splitter.split_subtitle(asr)
        finally:
            splitter.stop()
        segs = out.segments
        assert len(segs) > 1, "long sentence should be wrapped into several lines"
        assert "".join(s.text for s in segs).replace(" ", "") == text
        assert max(len(s.text) for s in segs) <= 20
        assert all(1000 <= s.start_time < s.end_time <= 9000 for s in segs)
        assert all(segs[i].start_time >= segs[i - 1].end_time for i in range(1, len(segs)))

    def test_splitter_default_use_llm_true(self):
        from videocaptioner.core.split.split import SubtitleSplitter

        s = SubtitleSplitter(thread_num=1, model="m")
        try:
            assert s.use_llm is True
        finally:
            s.stop()


class TestSubtitleThreadLlmJudgement:
    def test_split_only_is_not_hard_requiring_llm(self):
        from videocaptioner.core.entities import SubtitleConfig
        from videocaptioner.ui.thread.subtitle_thread import SubtitleThread

        cfg_split = SubtitleConfig(need_split=True, need_optimize=False, need_translate=False)
        assert SubtitleThread._llm_hard_required(cfg_split, None) is False
        assert SubtitleThread._llm_hard_required(SubtitleConfig(need_optimize=True), None) is True
        assert SubtitleThread._llm_hard_required(SubtitleConfig(need_optimize=False), None) is False

    def test_public_default_endpoint_is_not_treated_as_usable(self):
        from videocaptioner.core.entities import SubtitleConfig
        from videocaptioner.core.llm.public_service import (
            PUBLIC_API_KEY,
            PUBLIC_BASE_URL,
            PUBLIC_MODEL,
        )
        from videocaptioner.ui.thread.subtitle_thread import SubtitleThread

        public = SubtitleConfig(base_url=PUBLIC_BASE_URL, api_key=PUBLIC_API_KEY, llm_model=PUBLIC_MODEL, is_public_service=True)
        assert SubtitleThread._has_usable_llm(public) is False
        own = SubtitleConfig(base_url="https://api.deepseek.com/v1", api_key="sk-x", llm_model="deepseek-chat")
        assert SubtitleThread._has_usable_llm(own) is True
        assert SubtitleThread._has_usable_llm(SubtitleConfig()) is False

    def test_gui_thread_falls_back_to_rules_without_llm(self, tmp_path, monkeypatch):
        """Full GUI SubtitleThread run: split-only + no LLM -> wraps by local rules, no error."""
        pytest.importorskip("PyQt5")
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication

        from videocaptioner.core.asr.asr_data import ASRData
        from videocaptioner.core.entities import SubtitleConfig, SubtitleTask
        from videocaptioner.ui.thread import subtitle_thread as st_mod

        global _QT_APP
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        _QT_APP = app
        text = "大家好今天我们带来的是一款字幕工具它可以把长句子自动拆成适合阅读的短句"
        src = tmp_path / "in.srt"
        src.write_text("1\n00:00:01,000 --> 00:00:09,000\n" + text + "\n", encoding="utf-8")
        out = tmp_path / "out.srt"
        task = SubtitleTask(
            subtitle_path=str(src),
            output_path=str(out),
            subtitle_config=SubtitleConfig(
                need_split=True,
                need_optimize=False,
                need_translate=False,
                max_word_count_cjk=14,
                max_word_count_english=12,
                base_url="",
                api_key="",
                llm_model="gpt-4o-mini",
            ),
        )
        thread = st_mod.SubtitleThread(task)
        errors, finished = [], []
        thread.error.connect(errors.append)
        thread.finished.connect(lambda a, b: finished.append(b))
        with patch.object(st_mod.SubtitleThread, "_setup_llm_config", side_effect=AssertionError("LLM setup must not run")):
            thread.run()
        app.processEvents()
        assert errors == []
        assert finished == [str(out)]
        result = ASRData.from_subtitle_file(str(out))
        assert len(result.segments) > 1
        assert all(seg.start_time < seg.end_time for seg in result.segments)


# ---------------------------------------------------------------------------
# Restored v1.3.3 switches: use_asr_cache
# ---------------------------------------------------------------------------
class TestRestoredAsrCacheSwitch:
    def test_config_item_default_true(self):
        from videocaptioner.ui.common.config import Config

        assert Config().use_asr_cache.value is True

    def test_cli_transcribe_passes_use_asr_cache(self):
        text = (VIDEOCAPTIONER / "cli" / "commands" / "transcribe.py").read_text(encoding="utf-8")
        assert 'use_asr_cache=get(config, "transcribe.use_asr_cache", True)' in text

    def test_transcribe_factories_use_config_value(self):
        text = (VIDEOCAPTIONER / "core" / "asr" / "transcribe.py").read_text(encoding="utf-8")
        assert text.count('"use_cache": config.use_asr_cache') == 5
        assert '"use_cache": True' not in text

    def test_task_factory_passes_use_asr_cache(self):
        text = (VIDEOCAPTIONER / "ui" / "task_factory.py").read_text(encoding="utf-8")
        assert "use_asr_cache=cfg.use_asr_cache.value" in text

    def test_settings_page_exposes_asr_cache_and_split_switches(self):
        text = (VIDEOCAPTIONER / "ui" / "view" / "setting_interface.py").read_text(encoding="utf-8")
        assert "self.useAsrCacheCard" in text and "saveGroup.addSettingCard(self.useAsrCacheCard)" in text
        assert "self.subtitleSplitCard" in text and "translateGroup.addSettingCard(self.subtitleSplitCard)" in text
        assert "self.checkUpdateAtStartUpCard" in text and "aboutGroup.addSettingCard(self.checkUpdateAtStartUpCard)" in text


# ---------------------------------------------------------------------------
# Branding / links
# ---------------------------------------------------------------------------
class TestBrandingAndLinks:
    def test_config_links(self):
        import videocaptioner.config as c

        assert c.FORK_REPO_URL == "https://github.com/killServer0/VideoCaptioner"
        assert c.FORK_RELEASES_URL == "https://github.com/killServer0/VideoCaptioner/releases"
        assert c.GITHUB_REPO_URL == c.FORK_REPO_URL
        assert c.HELP_URL == c.FORK_REPO_URL
        assert c.FEEDBACK_URL == "https://github.com/killServer0/VideoCaptioner/issues"
        assert c.RELEASE_URL == c.FORK_RELEASES_URL
        assert c.FORK_MAINTAINER == "旧日"
        # original author attribution is kept in Settings → About
        assert c.AUTHOR == "Weifeng"
        assert c.UPSTREAM_REPO_URL == "https://github.com/WEIFENG2333/VideoCaptioner"

    def test_footer_says_by_maintainer_and_has_restored_donate_button(self):
        text = (VIDEOCAPTIONER / "ui" / "view" / "task_creation_interface.py").read_text(encoding="utf-8")
        assert "By {FORK_MAINTAINER}" in text
        assert "By Weifeng" not in text
        # r4：恢复打赏按钮（DonateDialog 单图）
        assert "self.donate_button = HyperlinkButton" in text
        assert "from videocaptioner.ui.components.DonateDialog import DonateDialog" in text
        assert "bottom_layout.addWidget(self.donate_button)" in text
        assert "self.donate_button.clicked.connect(self.show_donate_dialog)" in text
        assert "def show_donate_dialog(self):" in text

    def test_main_window_links_fork_and_has_donate_dialog(self):
        text = (VIDEOCAPTIONER / "ui" / "view" / "main_window.py").read_text(encoding="utf-8")
        # GitHub 对话框：取消按钮恢复为「打赏作者」并打开 DonateDialog（单张图片）
        assert "from videocaptioner.ui.components.DonateDialog import DonateDialog" in text
        assert 'w.cancelButton.setText(self.tr("打赏作者"))' in text
        # r8: MainWindow routes both entry points through donateDialog() -> DonateDialog(self)
        assert "donate_dialog = DonateDialog(self)" in text
        assert "donate_dialog.exec_()" in text
        assert "def donateDialog(self):" in text and "self.donateDialog()" in text
        assert "FORK_REPO_URL" in text and "UPSTREAM_REPO_URL" in text
        assert "GITHUB_REPO_URL" in text

    def test_settings_about_card_keeps_original_author_and_upstream(self):
        text = (VIDEOCAPTIONER / "ui" / "view" / "setting_interface.py").read_text(encoding="utf-8")
        assert "AUTHOR}（原作者）" in text and "FORK_MAINTAINER}（改版维护）" in text
        assert "UPSTREAM_REPO_URL" in text
        # Help / feedback / update cards take fork URLs from config constants
        assert "HELP_URL" in text and "FEEDBACK_URL" in text and "RELEASE_URL" in text
        # r7: "检查更新" no longer just opens the Releases web page in a browser; it runs a real
        # self-update (GitHub latest release -> download -> verify -> silent install). The manual
        # Releases link is still the fallback shown in the updater failure message.
        assert "webbrowser.open(RELEASE_URL)" not in text
        assert "fetch_latest_update" in text
        assert "UpdateDialog" in text
        from videocaptioner.config import RELEASE_URL as _rel

        assert _rel == "https://github.com/killServer0/VideoCaptioner/releases"

    def test_ass_header_keeps_original_attribution(self):
        # GPL-3.0: original copyright/notice in generated ASS files stays intact.
        text = (VIDEOCAPTIONER / "core" / "asr" / "asr_data.py").read_text(encoding="utf-8")
        assert "https://github.com/weifeng2333" in text
