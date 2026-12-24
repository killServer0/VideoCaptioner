"""r8 tests: DonateDialog is now a draggable in-window modal overlay.

Covers:
* default centered inside the software window (overlay covers the whole top-level window rect)
* dragging by pressing anywhere on the card (card body or a child label) moves it to any position inside
  the software window; position is clamped to the window bounds (cannot be dragged out of the window)
* window resize/move while open: overlay follows; card stays centered if not moved by user, else clamped
* closes by: clicking outside the card (mask, still inside software window) / 「关闭」 button / Esc
* clicking inside the card or releasing a drag outside the card does NOT close it
* r4/r5 compatibility: single donate image only, image height bounded by host height, yesButton hidden,
  cancelButton is 「关闭」, isClosableOnMaskClicked() is True
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_APP = None


def _qapp():
    global _APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    return _APP


def _send(widget, etype, local, global_pos, button, buttons):
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QApplication

    QApplication.sendEvent(widget, QMouseEvent(etype, local, global_pos, button, buttons, Qt.NoModifier))


def _drag(widget, dialog, start_global, dx, dy, steps=5):
    from PyQt5.QtCore import QEvent, QPoint, Qt

    app = _qapp()
    l0 = widget.mapFromGlobal(start_global)
    _send(widget, QEvent.MouseButtonPress, l0, start_global, Qt.LeftButton, Qt.LeftButton)
    for k in range(1, steps + 1):
        gp = start_global + QPoint(int(dx * k / steps), int(dy * k / steps))
        _send(widget, QEvent.MouseMove, widget.mapFromGlobal(gp), gp, Qt.NoButton, Qt.LeftButton)
        app.processEvents()
    gp = start_global + QPoint(dx, dy)
    _send(widget, QEvent.MouseButtonRelease, widget.mapFromGlobal(gp), gp, Qt.LeftButton, Qt.NoButton)
    app.processEvents()


class _Host:
    """A top-level software window (like MainWindow) with a child page (like TaskCreationInterface)."""

    def __init__(self, w=1120, h=820):
        _qapp()  # QApplication must exist before any QWidget is constructed
        from PyQt5.QtWidgets import QWidget

        self.window = QWidget()
        self.window.setWindowTitle("r8 host")
        self.window.resize(w, h)
        self.page = QWidget(self.window)
        self.page.setGeometry(0, 40, w, h - 40)
        self.window.show()
        _qapp().processEvents()

    def close(self):
        self.window.close()


def _open_dialog(host, **kw):
    from videocaptioner.ui.components.DonateDialog import DonateDialog

    dlg = DonateDialog(host.page, **kw) if kw else DonateDialog(host.page)
    dlg.show()
    from PyQt5.QtTest import QTest

    QTest.qWait(150)
    _qapp().processEvents()
    return dlg


class TestOverlayGeometry:
    def test_overlay_covers_whole_software_window_and_card_is_centered(self):
        from PyQt5.QtCore import QPoint

        from videocaptioner.ui.components.DonateDialog import DonateDialog

        host = _Host()
        dlg = _open_dialog(host)
        try:
            g = dlg.geometry()
            tl = host.window.mapToGlobal(QPoint(0, 0))
            assert g.topLeft() == tl
            assert g.width() == host.window.width() and g.height() == host.window.height()
            c = dlg.cardRect()
            assert c.width() == DonateDialog.CARD_WIDTH or c.width() >= DonateDialog.CARD_WIDTH
            assert abs((c.x() + c.width() / 2) - dlg.width() / 2) <= 1.5
            assert abs((c.y() + c.height() / 2) - dlg.height() / 2) <= 1.5
            assert c.x() >= 0 and c.y() >= 0 and c.x() + c.width() <= dlg.width() and c.y() + c.height() <= dlg.height()
            # frameless translucent overlay, modal
            from PyQt5.QtCore import Qt

            assert dlg.isModal()
            assert bool(dlg.windowFlags() & Qt.FramelessWindowHint)
            assert dlg.testAttribute(Qt.WA_TranslucentBackground)
        finally:
            dlg.close()
            host.close()

    def test_overlay_is_parent_window_independent_of_page_offset(self):
        """Parent page starts at y=40: overlay must still start at the window top (not at page origin)."""
        host = _Host()
        dlg = _open_dialog(host)
        try:
            from PyQt5.QtCore import QPoint

            assert dlg.geometry().topLeft() == host.window.mapToGlobal(QPoint(0, 0))
            assert host.page.mapToGlobal(QPoint(0, 0)).y() == host.window.mapToGlobal(QPoint(0, 0)).y() + 40
        finally:
            dlg.close()
            host.close()


class TestDrag:
    def test_drag_from_card_body_moves_card(self):
        from PyQt5.QtCore import QPoint

        host = _Host()
        dlg = _open_dialog(host)
        try:
            c0 = dlg.cardRect()
            gp = dlg.card.mapToGlobal(QPoint(6, 220))
            _drag(dlg, dlg, gp, -180, -110)
            c1 = dlg.cardRect()
            exp_y = max(0, c0.y() - 110)
            assert c1.x() == c0.x() - 180 and c1.y() == exp_y, (c0.getRect(), c1.getRect())
            assert dlg.isVisible()
        finally:
            dlg.close()
            host.close()

    def test_drag_from_child_label_and_image_moves_card(self):
        from PyQt5.QtCore import QPoint

        host = _Host()
        dlg = _open_dialog(host)
        try:
            c0 = dlg.cardRect()
            gp = dlg.descLabel.mapToGlobal(QPoint(20, 6))
            _drag(dlg, dlg, gp, 90, 60)
            c1 = dlg.cardRect()
            assert (c1.x() - c0.x(), c1.y() - c0.y()) == (90, 60)
            gp2 = dlg.donateLabel.mapToGlobal(QPoint(20, 20))
            _drag(dlg, dlg, gp2, -70, 30)
            c2 = dlg.cardRect()
            assert (c2.x() - c1.x(), c2.y() - c1.y()) == (-70, 30)
            assert dlg.isVisible()
        finally:
            dlg.close()
            host.close()

    def test_drag_is_clamped_to_software_window(self):
        from PyQt5.QtCore import QPoint

        host = _Host()
        dlg = _open_dialog(host)
        try:
            gp = dlg.card.mapToGlobal(QPoint(6, 6))
            _drag(dlg, dlg, gp, -5000, -5000)
            c = dlg.cardRect()
            assert (c.x(), c.y()) == (0, 0)
            gp = dlg.card.mapToGlobal(QPoint(6, 6))
            _drag(dlg, dlg, gp, 9000, 9000)
            c = dlg.cardRect()
            assert c.x() + c.width() == dlg.width() and c.y() + c.height() == dlg.height()
            assert c.x() > 0 and c.y() > 0
        finally:
            dlg.close()
            host.close()

    def test_drag_release_outside_card_does_not_close(self):
        from PyQt5.QtCore import QEvent, QPoint, Qt

        host = _Host()
        dlg = _open_dialog(host)
        try:
            gp0 = dlg.card.mapToGlobal(QPoint(10, 10))
            _send(dlg, QEvent.MouseButtonPress, gp0 - dlg.mapToGlobal(QPoint(0, 0)), gp0, Qt.LeftButton, Qt.LeftButton)
            far = gp0 + QPoint(-300, -150)
            _send(dlg, QEvent.MouseMove, far - dlg.mapToGlobal(QPoint(0, 0)), far, Qt.NoButton, Qt.LeftButton)
            far2 = gp0 + QPoint(-600, -400)  # now outside the card
            _send(dlg, QEvent.MouseMove, far2 - dlg.mapToGlobal(QPoint(0, 0)), far2, Qt.NoButton, Qt.LeftButton)
            _send(dlg, QEvent.MouseButtonRelease, far2 - dlg.mapToGlobal(QPoint(0, 0)), far2, Qt.LeftButton, Qt.NoButton)
            _qapp().processEvents()
            assert dlg.isVisible()
        finally:
            dlg.close()
            host.close()


class TestWindowFollow:
    def test_resize_and_move_while_open_recenter_or_clamp(self):
        from PyQt5.QtCore import QPoint
        from PyQt5.QtTest import QTest

        host = _Host()
        dlg = _open_dialog(host)
        try:
            # not moved by user → host resize re-centers
            host.window.resize(900, 700)
            QTest.qWait(200)
            _qapp().processEvents()
            g = dlg.geometry()
            tl = host.window.mapToGlobal(QPoint(0, 0))
            assert g.topLeft() == tl and g.width() == 900 and g.height() == 700
            c = dlg.cardRect()
            assert abs((c.x() + c.width() / 2) - dlg.width() / 2) <= 1.5
            assert abs((c.y() + c.height() / 2) - dlg.height() / 2) <= 1.5

            # move host window → overlay follows
            host.window.move(tl.x() + 50, tl.y() + 30)
            QTest.qWait(150)
            _qapp().processEvents()
            assert dlg.geometry().topLeft() == host.window.mapToGlobal(QPoint(0, 0))

            # user drags near bottom-right, then host shrinks → card clamped inside overlay
            gp = dlg.card.mapToGlobal(QPoint(8, 8))
            _drag(dlg, dlg, gp, 9000, 9000)
            host.window.resize(760, 640)
            QTest.qWait(250)
            _qapp().processEvents()
            c = dlg.cardRect()
            assert c.x() >= 0 and c.y() >= 0 and c.x() + c.width() <= dlg.width() and c.y() + c.height() <= dlg.height()
            assert dlg.geometry().width() == 760 and dlg.geometry().height() == 640
        finally:
            dlg.close()
            host.close()


class TestClosing:
    def test_click_outside_card_closes(self):
        from PyQt5.QtCore import QEvent, QPoint, Qt
        from PyQt5.QtTest import QTest

        host = _Host()
        dlg = _open_dialog(host)
        try:
            c = dlg.cardRect()
            outside = QPoint(6, 6)
            assert not c.contains(outside)
            _send(dlg, QEvent.MouseButtonPress, outside, dlg.mapToGlobal(outside), Qt.LeftButton, Qt.LeftButton)
            _send(dlg, QEvent.MouseButtonRelease, outside, dlg.mapToGlobal(outside), Qt.LeftButton, Qt.NoButton)
            QTest.qWait(60)
            assert not dlg.isVisible()
            assert dlg.result() == 0  # Rejected
        finally:
            host.close()

    def test_click_inside_card_keeps_open(self):
        from PyQt5.QtCore import QEvent, QPoint, Qt

        host = _Host()
        dlg = _open_dialog(host)
        try:
            ins = dlg.descLabel.mapToGlobal(QPoint(8, 5)) - dlg.mapToGlobal(QPoint(0, 0))
            assert dlg.cardRect().contains(ins)
            _send(dlg, QEvent.MouseButtonPress, ins, dlg.mapToGlobal(ins), Qt.LeftButton, Qt.LeftButton)
            _send(dlg, QEvent.MouseButtonRelease, ins, dlg.mapToGlobal(ins), Qt.LeftButton, Qt.NoButton)
            _qapp().processEvents()
            assert dlg.isVisible()
        finally:
            dlg.close()
            host.close()

    def test_close_button_and_esc_close(self):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        host = _Host()
        dlg = _open_dialog(host)
        try:
            dlg.closeButton.click()
            QTest.qWait(60)
            assert not dlg.isVisible()
            assert dlg.cancelButton is dlg.closeButton and dlg.cancelButton.text() == "关闭"
            assert dlg.yesButton.isHidden()

            dlg2 = _open_dialog(host)
            QTest.keyClick(dlg2, Qt.Key_Escape)
            QTest.qWait(60)
            assert not dlg2.isVisible()
        finally:
            host.close()

    def test_mask_closability_flag_is_respected(self):
        from PyQt5.QtCore import QEvent, QPoint, Qt
        from PyQt5.QtTest import QTest

        host = _Host()
        dlg = _open_dialog(host)
        try:
            assert dlg.isClosableOnMaskClicked() is True
            dlg.setClosableOnMaskClicked(False)
            pt = QPoint(6, 6)
            _send(dlg, QEvent.MouseButtonPress, pt, dlg.mapToGlobal(pt), Qt.LeftButton, Qt.LeftButton)
            _send(dlg, QEvent.MouseButtonRelease, pt, dlg.mapToGlobal(pt), Qt.LeftButton, Qt.NoButton)
            QTest.qWait(50)
            assert dlg.isVisible()
            dlg.setClosableOnMaskClicked(True)
            _send(dlg, QEvent.MouseButtonPress, pt, dlg.mapToGlobal(pt), Qt.LeftButton, Qt.LeftButton)
            _send(dlg, QEvent.MouseButtonRelease, pt, dlg.mapToGlobal(pt), Qt.LeftButton, Qt.NoButton)
            QTest.qWait(50)
            assert not dlg.isVisible()
            assert dlg.isDraggable() is True
        finally:
            dlg.close()
            host.close()


class TestCompatibilityAndImageFit:
    def test_small_host_height_shrinks_image_and_card_fits(self):
        from PyQt5.QtTest import QTest

        from videocaptioner.ui.components.DonateDialog import DonateDialog

        host = _Host(1200, 520)
        dlg = _open_dialog(host)
        try:
            QTest.qWait(100)
            _qapp().processEvents()
            dlg._fit_to_available_height()
            pm = dlg.donateLabel.pixmap()
            assert pm is not None and not pm.isNull()
            assert pm.height() < DonateDialog.IMAGE_MAX_HEIGHT
            assert pm.height() >= DonateDialog.IMAGE_MIN_HEIGHT
            c = dlg.cardRect()
            assert c.height() <= dlg.height(), (c.height(), dlg.height())
        finally:
            dlg.close()
            host.close()

    def test_click_handlers_wired_in_pages(self):
        tc = (ROOT / "videocaptioner" / "ui" / "view" / "task_creation_interface.py").read_text(encoding="utf-8")
        assert "self.donate_button.clicked.connect(self.show_donate_dialog)" in tc
        # r8: dialog parented to the software window (top-level), not the page
        assert "donate_dialog = DonateDialog(self.window())" in tc
        mw = (ROOT / "videocaptioner" / "ui" / "view" / "main_window.py").read_text(encoding="utf-8")
        assert "def donateDialog(self):" in mw and "donate_dialog = DonateDialog(self)" in mw
        assert "self.donateDialog()" in mw
