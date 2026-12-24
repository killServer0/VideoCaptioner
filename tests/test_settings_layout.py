"""Regression test: settings page cards must be added via SettingCardGroup.addSettingCard
(ExpandLayout), never via group.layout().addWidget, otherwise cards overlap."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_no_direct_layout_insertion_in_settings_page():
    text = (ROOT / "videocaptioner" / "ui" / "view" / "setting_interface.py").read_text(encoding="utf-8")
    # SettingCardGroup uses an ExpandLayout that only tracks widgets added via addSettingCard;
    # QVBoxLayout.addWidget bypasses it and makes cards overlap.
    offenders = re.findall(r"^\s*self\.\w+Group\.layout\(\)\.add(?:Widget|Layout)\(", text, re.M)
    assert offenders == [], f"use addSettingCard instead of {offenders}"


@pytest.mark.skipif(os.name != "nt" and os.environ.get("QT_QPA_PLATFORM") != "offscreen", reason="needs Qt offscreen")
class TestSettingsCardsDoNotOverlap:
    @pytest.fixture(scope="class")
    def app(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        pytest.importorskip("PyQt5")
        from PyQt5.QtWidgets import QApplication

        return QApplication.instance() or QApplication([])

    def test_transcribe_and_llm_cards_do_not_overlap(self, app, tmp_path):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.ui.view.setting_interface as si_mod
        from videocaptioner.core.entities import LLMServiceEnum

        host = QWidget()
        si = si_mod.SettingInterface(host)
        si.resize(1000, 900)
        si.show()
        QTest.qWait(300)
        app.processEvents()

        # transcribe: 转录模型 + 转录前询问源语言 must be stacked, not overlapped
        transcribe = si.transcribeGroup
        assert si.askLanguageDialogCard in transcribe.cardLayout._ExpandLayout__widgets
        for card in (si.transcribeModelCard, si.askLanguageDialogCard):
            assert card in transcribe.cardLayout._ExpandLayout__widgets

        si.llmServiceCard.comboBox.setCurrentText(LLMServiceEnum.PUBLIC.value)
        QTest.qWait(200)
        app.processEvents()
        for group_name in ("transcribeGroup", "llmGroup", "saveGroup", "aboutGroup", "translateGroup"):
            group = getattr(si, group_name)
            direct = [
                w
                for w in group.children()
                if isinstance(w, QWidget) and w.isVisibleTo(group) and w.height() > 0 and w.width() > 100
            ]
            rows = sorted(((w.geometry().y(), w.geometry().height(), type(w).__name__) for w in direct), key=lambda r: r[0])
            for i in range(1, len(rows)):
                prev_bottom = rows[i - 1][0] + rows[i - 1][1]
                assert rows[i][0] >= prev_bottom, f"{group_name}: {rows[i - 1]} overlaps {rows[i]}"
        host.close()
