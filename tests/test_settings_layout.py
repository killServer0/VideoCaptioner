"""Regression tests for the settings page layout.

qfluentwidgets' ``SettingCardGroup`` lays its cards out with ``ExpandLayout``
(``cardLayout``), which only positions widgets added through ``addSettingCard()``.
A card pushed with ``self.<group>.layout().addWidget(...)`` bypasses that layout
and is drawn on top of its neighbour (this regressed 转录配置 and the PUBLIC LLM
group before).  Two guards:
* static: the settings page must never call ``group.layout().addWidget``;
* runtime: render the real SettingInterface offscreen and assert the cards in
  each group stack vertically without overlap.  The runtime probe runs in a
  fresh subprocess so it is independent of whatever QApplication other test
  modules created earlier in the same pytest process.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_PROBE = textwrap.dedent(
    r"""
    import os, sys, tempfile, pathlib
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    root = sys.argv[1]
    sys.path.insert(0, root)
    iso = pathlib.Path(tempfile.mkdtemp(prefix="vc_layprobe_"))
    import videocaptioner.config as C
    C.APPDATA_PATH = iso
    C.SETTINGS_PATH = iso / "settings.json"  # never touch the developer's real settings.json
    from videocaptioner.core.utils.cache import disable_cache
    disable_cache()
    from PyQt5.QtWidgets import QApplication, QWidget
    from PyQt5.QtTest import QTest
    app = QApplication([])
    from videocaptioner.ui.view.setting_interface import SettingInterface
    from videocaptioner.core.entities import LLMServiceEnum
    host = QWidget()
    si = SettingInterface(host)
    si.resize(1000, 900)
    si.show()
    QTest.qWait(300)
    app.processEvents()

    def check(tag):
        bad = []
        for gname in ("transcribeGroup", "llmGroup", "saveGroup", "aboutGroup", "translateGroup"):
            group = getattr(si, gname)
            direct = [
                w for w in group.children()
                if isinstance(w, QWidget) and w.isVisibleTo(group) and w.height() > 0 and w.width() > 100
            ]
            rows = sorted((w.geometry().y(), w.geometry().height(), type(w).__name__) for w in direct)
            for i in range(1, len(rows)):
                if rows[i][0] < rows[i - 1][0] + rows[i - 1][1]:
                    bad.append((gname, rows[i - 1], rows[i]))
        if bad:
            print("OVERLAP", tag, bad)
            sys.exit(3)

    check("default")
    si.llmServiceCard.comboBox.setCurrentText(LLMServiceEnum.PUBLIC.value)
    QTest.qWait(200)
    app.processEvents()
    check("PUBLIC")
    si.llmServiceCard.comboBox.setCurrentText(LLMServiceEnum.OLD_DAY.value)
    QTest.qWait(200)
    app.processEvents()
    check("OLD_DAY")
    # r4: the info card is a collapsible card (header 70px, action button inside the header).
    info = si.oldDayInfoCard
    grp = si.llmGroup
    assert info.isVisibleTo(grp)
    tracked = grp.cardLayout._ExpandLayout__widgets
    assert info in tracked
    assert info.is_expanded is False and info.height() == 70
    assert si.oldDayFetchButton.isVisibleTo(info)
    # collapsed by default: body labels hidden
    assert not any(l.isVisibleTo(info) for l in info._body_widgets)
    # expand → body labels visible, span the card's inner width, and following card is pushed down without overlap
    info.setExpanded(True)
    QTest.qWait(60)
    app.processEvents()
    assert info.height() > 300
    for lab in info._body_widgets:
        assert lab.isVisibleTo(info), lab.text()[:12]
        assert lab.width() >= info.width() - 40, (lab.text()[:10], lab.width(), info.width())
    check("OLD_DAY expanded")
    # collapse again → back to 70 and no overlap
    info.setExpanded(False)
    QTest.qWait(60)
    app.processEvents()
    assert info.height() == 70
    check("OLD_DAY collapsed again")
    print("probe-ok", tracked.index(info), info.height())
    """
)


def test_no_direct_layout_insertion_in_settings_page():
    text = (ROOT / "videocaptioner" / "ui" / "view" / "setting_interface.py").read_text(encoding="utf-8")
    # SettingCardGroup uses an ExpandLayout that only tracks widgets added via addSettingCard;
    # QVBoxLayout.addWidget bypasses it and makes cards overlap.
    offenders = re.findall(r"^\s*self\.\w+Group\.layout\(\)\.add(?:Widget|Layout)\(", text, re.M)
    assert offenders == [], f"use addSettingCard instead of {offenders}"


def test_real_settings_page_cards_do_not_overlap():
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _PROBE, str(ROOT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        env=env,
    )
    assert proc.returncode == 0, f"layout probe failed ({proc.returncode}):\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
    assert "probe-ok" in proc.stdout


def test_old_day_info_card_is_registered_in_llm_group_via_add_setting_card():
    text = (ROOT / "videocaptioner" / "ui" / "view" / "setting_interface.py").read_text(encoding="utf-8")
    assert "self.oldDayInfoCard" in text and "self.oldDayFetchButton" in text
    assert "OLD_DAY" in text and "旧日专用通道" in text
    # Registered with addSettingCard (not raw layout)
    assert "self.llmGroup.addSettingCard(card)" in text
