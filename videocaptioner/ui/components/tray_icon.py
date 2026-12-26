"""r7：系统托盘图标。

关闭主窗口后程序不退出，而是隐藏到系统托盘继续处理任务；托盘菜单：
  * 显示主窗口
  * 开始 / 暂停（r22：有任务在跑时显示「暂停」，没有任务在跑时显示「开始」）
  * 退出 VideoCaptioner（真正结束程序）
双击/单击托盘图标 → 显示主窗口。
r22：悬停提示只显示软件名称（不再附带「关闭窗口后仍在此运行…」的长说明）。
"""

from __future__ import annotations

import time
from typing import Optional

from PyQt5.QtCore import QObject, QSize, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QAction, QApplication, QMenu, QSystemTrayIcon

from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("tray_icon")


class TrayIcon(QSystemTrayIcon):
    """应用托盘：signal showRequested / toggleRequested / quitRequested。"""

    showRequested = pyqtSignal()
    toggleRequested = pyqtSignal()
    quitRequested = pyqtSignal()

    def __init__(self, icon_path: str = "", parent: Optional[QObject] = None):
        icon = _build_icon(icon_path)
        super().__init__(icon, parent)
        self._last_notify: dict[str, float] = {}
        self._paused_hint = ""
        self._processing_running = False

        self.menu = QMenu()
        self.showAction = QAction(self.tr("显示主窗口"), self)
        # r22：托盘右键菜单里的「开始 / 暂停」——文字随处理状态切换（set_processing_running）
        self.toggleAction = QAction(self.tr("开始"), self)
        self.quitAction = QAction(self.tr("退出 VideoCaptioner"), self)
        self.menu.addAction(self.showAction)
        self.menu.addAction(self.toggleAction)
        self.menu.addSeparator()
        self.menu.addAction(self.quitAction)
        self.setContextMenu(self.menu)

        self.showAction.triggered.connect(self.showRequested.emit)
        self.toggleAction.triggered.connect(self.toggleRequested.emit)
        self.quitAction.triggered.connect(self.quitRequested.emit)
        self.activated.connect(self._on_activated)
        # r22：托盘悬停只显示软件名称，不再附带操作说明
        self.setToolTip(self.tr("VideoCaptioner"))
        # r25：正在进行的更新下载框（若用户点开过）。托盘「退出」时若它还在下载，需要先取消并等线程退出，
        # 否则 QThread 随进程析构会触发 Qt abort（崩溃）。
        self._update_dialog = None

    def register_update_dialog(self, dialog) -> None:
        """r25：记录当前打开的更新框（由 UpdateDialog 自己调用；关闭/销毁时自动清空）。"""
        self._update_dialog = dialog

    def unregister_update_dialog(self, dialog) -> None:
        if self._update_dialog is dialog:
            self._update_dialog = None

    def cancel_pending_update_download(self) -> None:
        """r25：退出前调用 —— 若更新框的下载/安装线程还在运行，取消并等待它结束（最多 8 秒，超时兜底终止）。"""
        dlg = self._update_dialog
        if dlg is None:
            return
        try:
            worker = getattr(dlg, "_worker", None)
            if worker is None or not worker.isRunning():
                return
            logger.info("托盘退出：取消正在进行的更新下载并等待下载线程退出")
            try:
                worker.cancel()
            except Exception:  # noqa: BLE001
                pass
            finished = False
            try:
                finished = bool(worker.wait(8000))
            except Exception:  # noqa: BLE001
                finished = False
            if not finished:
                logger.warning("更新下载线程未在 8 秒内退出，强制终止以免进程退出时崩溃")
                try:
                    worker.terminate()
                    worker.wait(2000)
                except Exception:  # noqa: BLE001
                    logger.exception("终止更新下载线程失败")
        except Exception:  # noqa: BLE001
            logger.exception("退出前取消更新下载失败")

    def _on_activated(self, reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self.showRequested.emit()

    def set_paused_hint(self, text: str) -> None:
        self._paused_hint = text or ""

    @property
    def processing_running(self) -> bool:
        return bool(self._processing_running)

    def set_processing_running(self, running: bool) -> None:
        """r22：有任务正在处理 → 菜单项显示「暂停」；没有任务在跑（空闲或已暂停）→ 显示「开始」。"""
        running = bool(running)
        changed = running != self._processing_running
        self._processing_running = running
        text = self.tr("暂停") if running else self.tr("开始")
        if self.toggleAction.text() != text:
            self.toggleAction.setText(text)
        tip = (
            self.tr("暂停当前正在处理的批量任务（等待中的任务保持排队，可用「开始」继续）")
            if running
            else self.tr("开始处理等待中的任务（含已暂停的任务）")
        )
        if self.toggleAction.toolTip() != tip:
            self.toggleAction.setToolTip(tip)
        if changed or self.toggleAction.icon().isNull():
            try:
                from qfluentwidgets import FluentIcon as FIF

                self.toggleAction.setIcon((FIF.PAUSE if running else FIF.PLAY).icon())
                self.toggleAction.setProperty("state", "pause" if running else "start")
            except Exception:  # noqa: BLE001 - 图标只是装饰，失败不影响文字/功能
                pass

    def notify(self, title: str, message: str, duration_ms: int = 4000) -> None:
        """气泡通知；同一个标题 30 秒内不重复弹。"""
        now = time.monotonic()
        last = self._last_notify.get(title)
        if last is not None and now - last < 30.0:
            return
        self._last_notify[title] = now
        try:
            self.showMessage(title, message, QSystemTrayIcon.Information, duration_ms)
        except Exception:  # noqa: BLE001
            logger.exception("托盘气泡通知失败")


def _build_icon(icon_path: str) -> QIcon:
    """r16：用逐档位渲染的图标（logo.ico + logo-<size>.png，10 档）替代单张 256 PNG 缩小。

    传入的 icon_path 若在 ``resource/assets`` 目录内，优先加载同目录的 logo.ico 与 logo-<size>.png
    （与 exe 内嵌 ICO 同一套像素，任务栏/托盘小尺寸更清晰）；找不到则退回 QIcon(icon_path)。
    """
    if not icon_path:
        return QIcon()
    try:
        from pathlib import Path

        assets = Path(icon_path).resolve().parent
        icon = QIcon()
        added = False
        ico = assets / "logo.ico"
        if ico.is_file():
            icon.addFile(str(ico))
            added = True
        for s in (256, 128, 64, 48, 40, 32, 24, 20, 16):
            p = assets / f"logo-{s}.png"
            if p.is_file():
                icon.addFile(str(p))
                added = True
        if added and not icon.isNull():
            return icon
    except Exception:  # noqa: BLE001
        logger.exception("加载多尺寸托盘图标失败，退回单文件 QIcon")
    return QIcon(icon_path)


def create_tray(app: Optional[QApplication], icon_path: str) -> Optional[TrayIcon]:
    """创建并显示托盘图标；系统不支持托盘时返回 None（不抛异常）。"""
    try:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            logger.info("系统托盘不可用，跳过创建")
            return None
        tray = TrayIcon(icon_path, app)
        tray.show()
        return tray
    except Exception:  # noqa: BLE001
        logger.exception("创建系统托盘失败")
        return None


__all__ = ["TrayIcon", "create_tray", "QSize"]
