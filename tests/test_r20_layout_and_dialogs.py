"""r20：GitHub 信息弹窗可点外部关闭 + 批量操作按钮文字固定（布局稳定）。

覆盖：
* GitHub 信息弹窗（MainWindow.onGithubDialog 的真实方法体，挂在轻量宿主上执行真实的 qfluentwidgets MessageBox）：
  - 点击弹窗外的遮罩区域（真实鼠标事件到 windowMask）→ 弹窗关闭，不打开浏览器、不打开打赏框；
  - 点「打赏作者」→ 关闭弹窗并打开打赏框（DonateDialog）；
  - 点「打开 GitHub」→ 打开仓库地址，不触发打赏；
  - 弹窗文案仍是 fork 署名 + 上游原仓库（不破坏 branding）。
* 批量操作按钮：
  - 勾选 0 / 1 / 2 / 全部 / 再清空，按钮文字恒为「批量操作」（不再拼「（已选 N）」），已选数量只在 tooltip；
  - 顶栏各控件（批量操作、全选、暂停处理、开始处理）在软件窗口中的 x 坐标与宽度在整个勾选变化过程中完全不变（布局稳定）；
  - 自动批量处理页同理。
"""

from __future__ import annotations

import os
import sys
import time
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


def _pump(seconds: float, until=None) -> bool:
    app = _qapp()
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until is not None and until()


@pytest.fixture
def isolated_appdata(tmp_path, monkeypatch):
    import videocaptioner.config as vc_config

    appdata = tmp_path / "appdata"
    appdata.mkdir(exist_ok=True)
    monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
    return appdata


# ============================================================ GitHub info dialog


class _DialogHost:
    """承载 MainWindow.onGithubDialog 真实方法体的轻量宿主（只需 tr / donateDialog / 作为 MessageBox 的 parent）。"""

    def __init__(self, window):
        self._window = window
        self.donate_calls = 0

    def tr(self, text):
        return text

    def donateDialog(self):
        self.donate_calls += 1
        return True


def _run_github_dialog(monkeypatch, action, *, repo_url="https://github.com/killServer0/VideoCaptioner"):
    """在真实模态 MessageBox 的 exec_() 中，用定时器对弹窗做真实鼠标/按钮操作。"""
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QWidget

    import videocaptioner.ui.view.main_window as mw

    opend = []
    monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opend.append(url.toString()))
    monkeypatch.setattr(mw, "GITHUB_REPO_URL", repo_url)
    _qapp()  # 必须先有 QApplication 才能创建 QWidget

    # MessageBox 的 parent 用真实顶层窗口；tr / donateDialog 由 _DialogHost 提供
    class Host(QWidget):
        def __init__(self):
            super().__init__()
            self.resize(1050, 800)
            self._dialog_host = _DialogHost(self)

        def tr(self, text):
            return text

        def donateDialog(self):
            self._dialog_host.donate_calls += 1
            return True

    host = Host()
    host.show()
    host.raise_()
    host.activateWindow()
    _pump(0.15)
    seen = {}
    created = {}

    def drive(dlg):
        seen["dlg"] = dlg
        seen["closable"] = dlg.isClosableOnMaskClicked()
        seen["title"] = dlg.titleLabel.text()
        seen["content"] = dlg.contentLabel.text()
        seen["yes"] = dlg.yesButton.text()
        seen["cancel"] = dlg.cancelButton.text()
        try:
            action(dlg)
        except Exception as e:  # noqa: BLE001
            seen["error"] = repr(e)

    RealMessageBox = mw.MessageBox

    class CapturingMessageBox(RealMessageBox):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created["dlg"] = self
            QTimer.singleShot(80, lambda: drive(self))

    monkeypatch.setattr(mw, "MessageBox", CapturingMessageBox)
    result = mw.MainWindow.onGithubDialog(host)
    _pump(0.25)
    for _ in range(40):
        if "dlg" in seen and dlg_closed(seen.get("dlg")):
            break
        _pump(0.05)
    return host, seen, opend, result


def dlg_closed(dlg) -> bool:
    try:
        return not dlg.isVisible()
    except Exception:  # noqa: BLE001
        return True


class TestGithubDialogClosesOnMaskClick:
    def test_mask_click_closes_without_opening_browser_or_donate(self, monkeypatch):
        from PyQt5.QtCore import QPoint, Qt
        from PyQt5.QtTest import QTest

        def click_outside(dlg):
            # 卡片矩形之外、但仍属于窗口遮罩的点（左上角）
            card = dlg.widget.geometry()
            point = QPoint(6, 6)
            assert not card.contains(point), card
            # 真实点击：windowMask 铺满整个对话框，卡片之外的区域就是窗口外遮罩
            QTest.mouseClick(dlg.windowMask, Qt.LeftButton, Qt.NoModifier, point)

        host, seen, opend, _ = _run_github_dialog(monkeypatch, click_outside)
        try:
            assert "error" not in seen, seen
            assert seen["closable"] is True  # 与打赏弹窗一致：点外部可关闭
            assert seen["title"] == "GitHub信息"
            assert "打开 GitHub" in seen["yes"] and seen["cancel"] == "打赏作者"
            # 文案保留 fork / 上游署名
            assert "killServer0/VideoCaptioner" in seen["content"]
            assert "WEIFENG2333/VideoCaptioner" in seen["content"]
            assert "旧日" in seen["content"]
            # 弹窗已关闭（点击外部后 reject），且没有打开浏览器、没有打开打赏框
            assert dlg_closed(seen["dlg"]) is True
            assert opend == []
            assert host._dialog_host.donate_calls == 0
        finally:
            host.close()

    def test_click_inside_card_keeps_dialog_open(self, monkeypatch):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        seen = {}

        def click_inside(dlg):
            card = dlg.widget.geometry()
            center = card.center()
            QTest.mouseClick(dlg.windowMask, Qt.LeftButton, Qt.NoModifier, center)
            seen["still_visible_after_click"] = dlg.isVisible()
            # 验证完手动关闭，避免 exec 卡住
            QTest.mouseClick(dlg.cancelButton, Qt.LeftButton)

        host, seen2, opend, _ = _run_github_dialog(monkeypatch, click_inside)
        try:
            assert "error" not in seen2, seen2
            assert seen.get("still_visible_after_click") is True
            # 后续点的是「打赏作者」按钮 → 走打赏而不是打开浏览器
            assert opend == []
            assert host._dialog_host.donate_calls == 1
        finally:
            host.close()

    def test_donate_button_opens_donate_dialog_not_browser(self, monkeypatch):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        def click_cancel(dlg):
            QTest.mouseClick(dlg.cancelButton, Qt.LeftButton)

        host, seen, opend, _ = _run_github_dialog(monkeypatch, click_cancel)
        try:
            assert "error" not in seen, seen
            assert dlg_closed(seen["dlg"]) is True
            assert host._dialog_host.donate_calls == 1
            assert opend == []
        finally:
            host.close()

    def test_open_github_button_opens_fork_repo_not_donate(self, monkeypatch):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        def click_yes(dlg):
            QTest.mouseClick(dlg.yesButton, Qt.LeftButton)

        host, seen, opend, _ = _run_github_dialog(monkeypatch, click_yes)
        try:
            assert "error" not in seen, seen
            assert dlg_closed(seen["dlg"]) is True
            assert opend == ["https://github.com/killServer0/VideoCaptioner"]
            assert host._dialog_host.donate_calls == 0
        finally:
            host.close()

    def test_esc_still_closes_without_actions(self, monkeypatch):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        def press_esc(dlg):
            QTest.keyClick(dlg, Qt.Key_Escape)

        host, seen, opend, _ = _run_github_dialog(monkeypatch, press_esc)
        try:
            assert "error" not in seen, seen
            assert dlg_closed(seen["dlg"]) is True
            assert opend == [] and host._dialog_host.donate_calls == 0
        finally:
            host.close()


# ============================================================ stable batch button / layout


def _make_fakes():
    from PyQt5.QtCore import QThread, pyqtSignal

    from videocaptioner.core.utils.cancel import (
        TaskCancelledError,
        clear_cancel_event,
        raise_if_cancelled,
        set_cancel_event,
    )

    class Base(QThread):
        progress = pyqtSignal(int, str)
        error = pyqtSignal(str)

        def __init__(self, task):
            super().__init__()
            self.task = task
            self._cancel = None

        def set_cancel_event(self, ev):
            self._cancel = ev

        def run(self):
            set_cancel_event(self._cancel)
            try:
                for _ in range(300):
                    time.sleep(0.02)
                    raise_if_cancelled()
            except TaskCancelledError:
                pass
            finally:
                clear_cancel_event()

    class Stub(Base):
        finished = pyqtSignal(object)

        def run(self):
            try:
                for _ in range(600):
                    time.sleep(0.02)
                    raise_if_cancelled()
            except TaskCancelledError:
                pass
            finally:
                clear_cancel_event()

    return Stub


@pytest.fixture
def page(monkeypatch, isolated_appdata, tmp_path):
    import videocaptioner.ui.thread.batch_process_thread as bpt
    import videocaptioner.ui.view.auto_batch_interface as auto_mod
    import videocaptioner.ui.view.batch_process_interface as batch_mod
    from videocaptioner.ui.common.config import cfg

    _qapp()
    Stub = _make_fakes()
    monkeypatch.setattr(bpt, "TranscriptThread", Stub)
    monkeypatch.setattr(bpt, "SubtitleThread", Stub)
    monkeypatch.setattr(bpt, "VideoSynthesisThread", Stub)
    old = cfg.batch_max_concurrent.value
    made = []

    def make(kind):
        w = batch_mod.BatchProcessInterface() if kind == "batch" else auto_mod.AutoBatchInterface()
        w.resize(1180, 760)
        w.show()
        _pump(0.1)
        w.batch_thread._cancel_grace = 5.0
        w.batch_thread.enable_journal(False)
        w.batch_thread.enable_ledger(False)
        made.append((kind, w))
        return w

    yield make
    for kind, w in made:
        try:
            if kind == "auto":
                w.shutdown()
            else:
                w.close()
        except Exception:  # noqa: BLE001
            pass
    cfg.batch_max_concurrent.value = old


def _mk_media(tmp_path, count, sub):
    root = tmp_path / sub
    root.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(count):
        p = root / f"clip_{i:02d}.mp4"
        p.write_bytes(b"v")
        paths.append(str(p))
    return root, paths


def _top_geometry(w):
    """顶栏控件在页面坐标系里的 (x, width) —— 布局是否稳定就看这些数是否随勾选变化。"""
    geo = {}
    for name in ("batch_btn", "select_all_checkbox", "pause_btn", "start_all_btn", "clear_btn"):
        wd = getattr(w, name, None)
        if wd is None:
            continue
        tl = wd.mapTo(w, wd.rect().topLeft())
        geo[name] = (tl.x(), wd.width())
    return geo


class TestBatchButtonTextAndLayoutStable:
    def test_batch_button_never_appends_selected_count(self, page, tmp_path):
        w = page("batch")
        root, paths = _mk_media(tmp_path, 5, "batch_layout")
        w.add_files(paths)
        _pump(0.05)
        assert w.batch_btn.text() == "批量操作"
        assert w.checked_rows() == []

        def snapshot():
            return w.batch_btn.text(), w.batch_btn.width(), _top_geometry(w)

        base_text, base_w, base_geo = snapshot()
        # 逐个勾选 1 → 2 → 3 → 4 → 5（全选），每一步文字/宽度/顶栏几何都不变
        for i in range(5):
            w.set_row_checked(i, True)
            _qapp().processEvents()
            text, bw, geo = snapshot()
            assert text == "批量操作", (i, text)
            assert bw == base_w, (i, bw, base_w)
            assert geo == base_geo, (i, geo, base_geo)
            assert f"已勾选 {i + 1}" in w.batch_btn.toolTip()
        # 全选状态：按钮仍固定宽度，后面的全选/暂停/开始按钮没被推走
        assert w.select_all_checkbox.checkState() == 2  # Checked
        assert w.batch_btn.text() == "批量操作"
        # 取消全选 → 也稳定
        w.set_all_rows_checked(False)
        _qapp().processEvents()
        text, bw, geo = snapshot()
        assert text == "批量操作" and bw == base_w and geo == base_geo
        assert w.batch_btn.toolTip().startswith("先在任务表最左边勾选")

    def test_top_row_order_and_widths_do_not_shift_on_large_selection(self, page, tmp_path):
        w = page("batch")
        root, paths = _mk_media(tmp_path, 12, "batch_layout12")
        w.add_files(paths)
        _pump(0.05)
        top = w.layout().itemAt(0).layout()
        widgets = [top.itemAt(i).widget() for i in range(top.count())]
        i_batch = widgets.index(w.batch_btn)
        assert widgets[i_batch + 1] is w.select_all_checkbox  # 顺序固定：批量操作 紧挨 全选
        g0 = _top_geometry(w)
        w.set_all_rows_checked(True)
        w.on_task_completed(paths[0])  # 即便有已完成/已取消等混合状态
        w.cancel_task(paths[1])
        _pump(0.05)
        assert w.batch_btn.text() == "批量操作"
        g1 = _top_geometry(w)
        for name in ("batch_btn", "select_all_checkbox", "pause_btn", "start_all_btn", "clear_btn"):
            assert g0[name] == g1[name], (name, g0[name], g1[name])
        # 批量操作按钮右边界 + 间距 ≤ 全选按钮左边界（两控件不重叠，中间无空隙被挤压）
        bx, bw = g1["batch_btn"]
        ax, aw = g1["select_all_checkbox"]
        assert bx + bw <= ax <= bx + bw + 16

    def test_auto_page_batch_button_and_layout_stay_stable(self, page, tmp_path):
        w = page("auto")
        root, paths = _mk_media(tmp_path, 4, "auto_layout")
        w.add_folders([str(root)])
        _pump(0.3)
        assert w.task_table.rowCount() == 4
        assert w.batch_btn.text() == "批量操作"
        g0 = _top_geometry(w)
        w.set_all_rows_checked(True)
        _qapp().processEvents()
        assert w.batch_btn.text() == "批量操作"
        assert "已勾选 4" in w.batch_btn.toolTip()
        assert _top_geometry(w) == g0
        # 取消 2 个再检查
        w.clear_checked_rows()
        w.set_row_checked(0, True)
        w.set_row_checked(2, True)
        _qapp().processEvents()
        assert w.batch_btn.text() == "批量操作" and "已勾选 2" in w.batch_btn.toolTip()
        assert _top_geometry(w) == g0
        # 自动开始按钮也在同一条顶栏，不应因选中文案变化而移位
        auto_btn = w.auto_start_btn
        p0 = auto_btn.mapTo(w, auto_btn.rect().topLeft())
        w.set_all_rows_checked(True)
        _qapp().processEvents()
        p1 = auto_btn.mapTo(w, auto_btn.rect().topLeft())
        assert (p0.x(), p0.y()) == (p1.x(), p1.y())
