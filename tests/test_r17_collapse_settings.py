"""r17 tests: 「监听的文件夹 / 子文件夹层级 / 可识别后缀」整块收进可折叠面板。

需求：第一次进页面默认不折叠（展开）；之后每次进页面按上次离开时的状态决定折叠与否；
折叠后只剩一条标题行（带摘要），位于页面上方，下面是扫描到的待处理文件表（表格获得更多高度）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


def _qapp():
    global _APP
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    return _APP


@pytest.fixture
def isolated_appdata(tmp_path, monkeypatch):
    import videocaptioner.config as vc_config

    appdata = tmp_path / "appdata"
    appdata.mkdir(exist_ok=True)
    monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
    return appdata


def _make_page():
    _qapp()
    from PyQt5.QtWidgets import QApplication

    from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

    w = AutoBatchInterface()
    w.resize(1180, 760)
    w.show()
    QApplication.processEvents()
    return w


def _dispose(w):
    from PyQt5.QtWidgets import QApplication

    try:
        w.shutdown()
    except Exception:  # noqa: BLE001
        pass
    w.close()
    w.deleteLater()
    QApplication.processEvents()


def _tree(tmp_path):
    root = tmp_path / "watch"
    (root / "sub").mkdir(parents=True)
    for rel in ("a.mp4", "sub/b.mkv", "c.wav", "note.txt"):
        (root / rel).write_bytes(b"v")
    return root


class TestCollapseStatePersistence:
    def test_default_is_none_meaning_never_visited(self, isolated_appdata):
        from videocaptioner.core.utils import processed_ledger as ledger

        assert ledger.load_settings_collapsed() is None
        # 旧版本状态文件（没有该字段）也视为从未记录 → 首次进入默认展开
        p = ledger.state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"version": 1, "folders": [], "processed": {}}), encoding="utf-8")
        assert ledger.load_settings_collapsed() is None
        assert "settings_collapsed" in ledger.load_state()

    def test_save_and_reload_roundtrip(self, isolated_appdata):
        from videocaptioner.core.utils import processed_ledger as ledger

        assert ledger.save_settings_collapsed(True) is True
        assert ledger.load_settings_collapsed() is True
        assert ledger.save_settings_collapsed(False) is True
        assert ledger.load_settings_collapsed() is False
        # 写盘验证
        raw = json.loads(ledger.state_path().read_text(encoding="utf-8"))
        assert raw["settings_collapsed"] is False

    def test_non_bool_value_tolerated(self, isolated_appdata):
        from videocaptioner.core.utils import processed_ledger as ledger

        p = ledger.state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"settings_collapsed": "yes"}), encoding="utf-8")
        assert ledger.load_settings_collapsed() is None


class TestCollapseUI:
    def test_first_entry_is_expanded_by_default(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        w = _make_page()
        try:
            assert w.is_settings_collapsed() is False  # 第一次进页面：默认不折叠
            assert w.settings_header.isHidden() is False
            assert w.settings_body.isHidden() is False
            # 层级数字框 / 后缀标签与输入框都在展开的主体里可见（文件夹列表在无文件夹时按设计隐藏，显示一行空态提示）
            for child in (w.folder_empty_label, w.depth_spin, w.ext_edit, w.add_ext_btn, w.reset_ext_btn, w.ext_chip_host):
                assert child.isHidden() is False
            assert w.folder_list.isHidden() is True  # 还没有文件夹 → 只显示一行空态提示
            assert w.settings_body.isHidden() is False
            assert w.folder_title.text() == "监听的文件夹"
            assert w.settings_hint_label.text() == "收起"
            assert "子文件夹层级：无限层" in w.settings_summary_label.text()
            assert "可识别后缀 51 个" in w.settings_summary_label.text()
            # 首次进入（没有用户操作）不应主动写入折叠记录
            assert ledger.load_settings_collapsed() is None
        finally:
            _dispose(w)

    def test_click_header_collapses_and_shows_summary_row(self, isolated_appdata, tmp_path):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        from videocaptioner.core.utils import processed_ledger as ledger

        root = _tree(tmp_path)
        w = _make_page()
        try:
            w.add_folders([str(root)])
            assert w.task_table.rowCount() == 3
            assert w.is_settings_collapsed() is False
            y_expanded = w.task_table.y()
            h_expanded = w.task_table.height()

            QTest.mouseClick(w.settings_header, Qt.LeftButton, pos=w.settings_header.rect().center())
            _qapp().processEvents()

            assert w.is_settings_collapsed() is True
            assert w.settings_body.isHidden() is True  # 文件夹/层级/后缀整块隐藏
            assert w.settings_header.isHidden() is False  # 标题行常驻
            assert w.settings_hint_label.text() == "展开"
            # 折叠后的摘要：文件夹数 + 层级 + 后缀数量仍可见
            assert w.folder_count_label.text() == "1 个"
            assert "子文件夹层级：无限层" in w.settings_summary_label.text() and "51 个" in w.settings_summary_label.text()
            # 折叠后位于页面上方、下面是待处理文件表，表格获得更多高度
            assert w.folder_panel.y() < w.task_table.y()
            assert w.task_table.y() < y_expanded
            assert w.task_table.height() > h_expanded
            assert w.task_table.isHidden() is False and w.task_table.rowCount() == 3  # 待处理列表保留
            # 状态已即时落盘
            assert ledger.load_settings_collapsed() is True
        finally:
            _dispose(w)

    def test_second_entry_restores_collapsed_and_clicking_chevron_expands(self, isolated_appdata, tmp_path):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        from videocaptioner.core.utils import processed_ledger as ledger

        root = _tree(tmp_path)
        w1 = _make_page()
        try:
            w1.add_folders([str(root)])
            w1.toggle_settings()  # 收起
            assert w1.is_settings_collapsed() is True and ledger.load_settings_collapsed() is True
            w1.hide()  # 离开页面
            _qapp().processEvents()
        finally:
            _dispose(w1)

        # 「再次进入页面」：新实例读取上次离开时的状态 → 折叠
        w2 = _make_page()
        try:
            assert w2.is_settings_collapsed() is True
            assert w2.settings_body.isHidden() is True
            assert w2.settings_hint_label.text() == "展开"
            # 折叠状态下扫描照常：待处理文件出现在标题行下方的表里
            w2.scan_now()
            assert w2.task_table.rowCount() == 3
            assert w2.folder_panel.y() < w2.task_table.y()
            # 点 chevron 展开 → 写回 False
            QTest.mouseClick(w2.settings_chevron, Qt.LeftButton)
            _qapp().processEvents()
            assert w2.is_settings_collapsed() is False
            assert w2.settings_body.isHidden() is False
            assert w2.settings_hint_label.text() == "收起"
            assert ledger.load_settings_collapsed() is False
        finally:
            _dispose(w2)

        # 第三次进入：上次离开时是展开 → 保持展开
        w3 = _make_page()
        try:
            assert w3.is_settings_collapsed() is False and w3.settings_body.isHidden() is False
        finally:
            _dispose(w3)

    def test_hide_event_persists_last_state_seen(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        w = _make_page()
        try:
            # 模拟：面板被收起（未即时写盘）→ 离开页面时也要记住这个状态
            w.set_settings_collapsed(True, persist=False)
            assert ledger.load_settings_collapsed() is None
            w.hide()
            _qapp().processEvents()
            assert ledger.load_settings_collapsed() is True
        finally:
            _dispose(w)

    def test_signal_emitted_on_change_only(self, isolated_appdata):
        w = _make_page()
        try:
            events = []
            w.settingsCollapsedChanged.connect(events.append)
            w.set_settings_collapsed(True)
            w.set_settings_collapsed(True)  # 相同状态不重复发
            w.set_settings_collapsed(False)
            assert events == [True, False]
        finally:
            _dispose(w)

    def test_adding_folder_while_collapsed_auto_expands(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        root = _tree(tmp_path)
        w = _make_page()
        try:
            w.set_settings_collapsed(True)
            assert ledger.load_settings_collapsed() is True
            added = w.add_folders([str(root)])
            assert added == 1
            assert w.is_settings_collapsed() is False  # 自动展开，让用户看到新加的文件夹
            assert ledger.load_settings_collapsed() is False
            assert w.folder_list.count() == 1
        finally:
            _dispose(w)

    def test_collapsed_state_survives_refreshes_and_controls_still_work_when_expanded(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        root = _tree(tmp_path)
        w = _make_page()
        try:
            w.add_folders([str(root)])
            w.set_settings_collapsed(True)
            w.refresh_folder_list()
            w.refresh_extensions()
            w.refresh_stats()
            _qapp().processEvents()
            assert w.is_settings_collapsed() is True and w.settings_body.isHidden() is True
            # 折叠时定时扫描/手动扫描仍工作
            (root / "later.mp4").write_bytes(b"v")
            w.scan_now()
            assert "later.mp4" in [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]
            # 展开后层级/后缀控件照常生效
            w.set_settings_collapsed(False)
            w.depth_spin.setValue(1)
            assert ledger.load_depth() == 1 and "往下读 1 层" in w.settings_summary_label.text()
            w.on_remove_extension("mp4")
            assert "50 个" in w.settings_summary_label.text()
            # 层级=1 且去掉 mp4 后：mp4 被后缀过滤；「1 层」含第一层子目录 → sub/b.mkv（第 1 层）与 c.wav（根目录）留下
            rows = sorted(w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount()))
            assert rows == ["b.mkv", "c.wav"], rows
            w.set_settings_collapsed(True)
            assert "往下读 1 层" in w.settings_summary_label.text() and "50 个" in w.settings_summary_label.text()
        finally:
            _dispose(w)

    def test_layout_order_top_controls_panel_table_status(self, isolated_appdata):
        _qapp()
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        w = AutoBatchInterface()
        try:
            lay = w.layout()
            kinds = [type(lay.itemAt(i).widget() or lay.itemAt(i).layout()).__name__ for i in range(lay.count())]
            assert kinds == ["QHBoxLayout", "SimpleCardWidget", "TableWidget", "QWidget"], kinds
            # 面板是 index 1（顶部控制行之下、任务表之上）
            assert lay.itemAt(1).widget() is w.folder_panel and lay.itemAt(2).widget() is w.task_table
            # 标题行在面板内最上方；主体在标题行之下
            card_layout = w.folder_panel.layout()
            assert card_layout.itemAt(0).widget() is w.settings_header
            assert card_layout.itemAt(1).widget() is w.settings_body
        finally:
            _dispose(w)

    def test_first_run_default_independent_of_leftover_folder_and_suffix_settings(self, isolated_appdata, tmp_path):
        """有监听文件夹、删过后缀、设过层级 —— 只要从未折叠过，首次进入仍默认展开。"""
        from videocaptioner.core.utils import processed_ledger as ledger

        root = _tree(tmp_path)
        ledger.add_folder(str(root))
        ledger.set_depth(2)
        ledger.remove_extensions(["mp4"])
        w = _make_page()
        try:
            assert w.is_settings_collapsed() is False and w.settings_body.isHidden() is False
            assert "往下读 2 层" in w.settings_summary_label.text() and "50 个" in w.settings_summary_label.text()
        finally:
            _dispose(w)
