"""r5 regression tests: donate dialog sizing/closing, collapsible-card header row layout,
faster-whisper program resolution, batch concurrency setting, hidden promo card."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_QT_APP = None


def _qapp():
    global _QT_APP
    if _QT_APP is None:
        pytest.importorskip("PyQt5")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication

        _QT_APP = QApplication.instance() or QApplication([])
    return _QT_APP


class TestDonateDialogR5:
    def test_mask_click_closes_and_close_button_exists(self):
        _qapp()
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.DonateDialog import DonateDialog

        host = QWidget()
        host.resize(1200, 900)
        dlg = DonateDialog(host)
        try:
            assert dlg.isClosableOnMaskClicked() is True
            assert dlg.cancelButton.text() == "关闭"
            assert not dlg.yesButton.isVisibleTo(dlg)
            assert dlg.cancelButton.isEnabled()
            pm = dlg.donateLabel.pixmap()
            assert pm is not None and not pm.isNull()
            assert pm.height() <= DonateDialog.IMAGE_MAX_HEIGHT + 2
        finally:
            host.close()

    def test_image_is_bounded_by_host_height(self):
        _qapp()
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.DonateDialog import DonateDialog

        host = QWidget()
        host.resize(1200, 520)
        dlg = DonateDialog(host)
        try:
            dlg._fit_to_available_height()
            pm = dlg.donateLabel.pixmap()
            # 520 高的宿主窗口下图片必须缩小，不能是 450 高的满尺寸
            assert pm.height() < DonateDialog.IMAGE_MAX_HEIGHT, pm.height()
            assert pm.height() >= DonateDialog.IMAGE_MIN_HEIGHT
        finally:
            host.close()


class TestCollapsibleHeaderR5:
    def test_header_widgets_live_in_header_container_row(self):
        _qapp()
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.OldDayChannelInfoCard import (
            HEADER_HEIGHT,
            OldDayChannelInfoCard,
        )

        host = QWidget()
        host.resize(1000, 800)
        card = OldDayChannelInfoCard(host)
        card.setGeometry(10, 10, 900, HEADER_HEIGHT)
        host.show()
        _qapp().processEvents()
        try:
            # 头部控件应在独立的 header 容器里（而不是直接被 CardWidget 固定高度策略居中/错位）
            assert card.header.parent() is card
            for w in (card.iconLabel, card.titleLabel, card.contentLabel, card.arrowButton):
                assert w.parent() is card.header, type(w).__name__
            assert card.header.height() == HEADER_HEIGHT
            assert card.header.y() == 0
            # collapsed 时图标、标题、提示、箭头都在头部行内（同一 y 带、x 递增）
            ys = [w.mapTo(card, w.rect().topLeft()).y() for w in (card.iconLabel, card.titleLabel, card.contentLabel, card.arrowButton)]
            xs = [w.mapTo(card, w.rect().topLeft()).x() for w in (card.iconLabel, card.titleLabel, card.contentLabel, card.arrowButton)]
            assert xs == sorted(xs)
            assert max(ys) - min(ys) < 20
            # 展开后头部控件位置不变（仍在顶部一行），正文出现在其下方
            card.setExpanded(True)
            _qapp().processEvents()
            assert card.header.y() == 0 and card.header.height() == HEADER_HEIGHT
            # r7：正文放在独立 body 容器里（容器在头部下方）；用卡片坐标验证不覆盖头部
            assert card.titleBody.mapTo(card, card.titleBody.rect().topLeft()).y() >= HEADER_HEIGHT
            for lab in card._body_widgets:
                assert lab.mapTo(card, lab.rect().topLeft()).y() >= HEADER_HEIGHT, lab.text()[:12]
            assert card.height() > 300
            card.setExpanded(False)
            assert card.height() == HEADER_HEIGHT
        finally:
            host.close()


class TestFasterWhisperResolution:
    def test_resolve_prefers_xxl_for_cuda_and_cpu_exe_for_cpu(self, monkeypatch, tmp_path):
        from videocaptioner.core.asr import faster_whisper as fw

        bin_dir = tmp_path / "bin"
        (bin_dir / "Faster-Whisper-XXL").mkdir(parents=True)
        xxl = bin_dir / "Faster-Whisper-XXL" / "faster-whisper-xxl.exe"
        xxl.write_text("x", encoding="utf-8")
        cpu = bin_dir / "faster-whisper.exe"
        cpu.write_text("x", encoding="utf-8")
        monkeypatch.setattr(fw, "BIN_PATH", bin_dir)
        monkeypatch.setattr(fw, "BUNDLED_BIN_PATH", tmp_path / "bundled_bin")
        # 模拟打包环境：PATH 里没有这两个目录
        monkeypatch.setenv("PATH", str(tmp_path / "empty_path"))
        assert fw.resolve_faster_whisper_program("faster-whisper-xxl.exe", "cuda") == str(xxl)
        assert fw.resolve_faster_whisper_program("faster-whisper-xxl.exe", "cpu") == str(cpu)
        assert fw.resolve_faster_whisper_program("faster-whisper-xxl.exe", "auto") == str(xxl)

    def test_resolve_cuda_without_xxl_returns_none(self, monkeypatch, tmp_path):
        from videocaptioner.core.asr import faster_whisper as fw

        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "faster-whisper.exe").write_text("x", encoding="utf-8")
        monkeypatch.setattr(fw, "BIN_PATH", bin_dir)
        monkeypatch.setattr(fw, "BUNDLED_BIN_PATH", tmp_path / "bundled_bin")
        monkeypatch.setenv("PATH", str(tmp_path / "empty_path"))
        assert fw.resolve_faster_whisper_program("faster-whisper-xxl.exe", "cuda") is None
        assert fw.resolve_faster_whisper_program("faster-whisper-xxl.exe", "cpu") == str(bin_dir / "faster-whisper.exe")

    def test_faster_whisper_asr_init_uses_resolved_path_not_path_env(self, monkeypatch, tmp_path):
        from videocaptioner.core.asr import faster_whisper as fw

        bin_dir = tmp_path / "bin"
        (bin_dir / "Faster-Whisper-XXL").mkdir(parents=True)
        xxl = bin_dir / "Faster-Whisper-XXL" / "faster-whisper-xxl.exe"
        xxl.write_text("x", encoding="utf-8")
        monkeypatch.setattr(fw, "BIN_PATH", bin_dir)
        monkeypatch.setattr(fw, "BUNDLED_BIN_PATH", tmp_path / "bundled_bin")
        monkeypatch.setenv("PATH", str(tmp_path / "empty_path"))
        wav = tmp_path / "a.wav"
        wav.write_bytes(b"RIFF" + b"\x00" * 100)
        asr = fw.FasterWhisperASR(
            audio_input=str(wav),
            faster_whisper_program="faster-whisper-xxl.exe",
            whisper_model="large-v3",
            model_dir=str(tmp_path),
            device="cuda",
        )
        assert asr.faster_whisper_program == str(xxl)
        assert asr.faster_whisper_program.startswith(str(bin_dir))

    def test_cuda_without_xxl_raises_clear_error(self, monkeypatch, tmp_path):
        from videocaptioner.core.asr import faster_whisper as fw

        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        monkeypatch.setattr(fw, "BIN_PATH", bin_dir)
        monkeypatch.setattr(fw, "BUNDLED_BIN_PATH", tmp_path / "bundled_bin")
        monkeypatch.setenv("PATH", str(tmp_path / "empty_path"))
        wav = tmp_path / "a.wav"
        wav.write_bytes(b"RIFF" + b"\x00" * 100)
        with pytest.raises(EnvironmentError) as ei:
            fw.FasterWhisperASR(audio_input=str(wav), faster_whisper_program="faster-whisper-xxl.exe", whisper_model="large-v3", model_dir=str(tmp_path), device="cuda")
        assert "faster-whisper-xxl 程序未找到" in str(ei.value)


class TestBatchConcurrencyAndPromo:
    def test_cfg_default_and_range(self):
        from videocaptioner.ui.common.config import Config

        c = Config()
        assert c.batch_max_concurrent.defaultValue == 1
        assert c.batch_max_concurrent.validator.min == 1
        # r6: 上限提升到 16（48GB 大显存卡可开 8 以上）
        assert c.batch_max_concurrent.validator.max == 16

    def test_batch_thread_reads_setting_and_clamps(self):
        from videocaptioner.ui.thread.batch_process_thread import BatchProcessThread

        t = BatchProcessThread()
        t.set_max_concurrent_tasks(3)
        assert t.max_concurrent_tasks == 3
        t.set_max_concurrent_tasks(0)
        assert t.max_concurrent_tasks == 1
        t.set_max_concurrent_tasks(99)
        assert t.max_concurrent_tasks == 16

    def test_setting_card_added_and_promo_card_never_shown(self):
        text = (ROOT / "videocaptioner" / "ui" / "view" / "setting_interface.py").read_text(encoding="utf-8")
        assert "self.batchConcurrencyCard = SpinBoxSettingCard" in text
        assert "self.llmGroup.addSettingCard(self.batchConcurrencyCard)" in text
        # 推广链接卡在任何提供商下都不再显示
        assert "self.openaiOfficialApiCard.setVisible(True)" not in text


class TestCliFasterWhisperChoice:
    def test_cli_accepts_faster_whisper_asr(self):
        text = (ROOT / "videocaptioner" / "cli" / "main.py").read_text(encoding="utf-8")
        assert '"faster-whisper"]' in text and text.count('"faster-whisper"]') >= 3
        cmd = (ROOT / "videocaptioner" / "cli" / "commands" / "transcribe.py").read_text(encoding="utf-8")
        assert 'faster_whisper_model_dir=_default_fw_model_dir()' in cmd
        assert 'faster_whisper_program=get(config, "transcribe.faster_whisper.program", "")' in cmd
