"""自动更新对话框（r7 引入，r19 修正安装/退出流程）。

流程（后台线程，不阻塞 UI）：
  1. 下载最新安装包（进度条 + 百分比）；
  2. 校验（下载环节已做大小/HTML/sha256 校验）；
  3. 安装（r19）：
     * Windows 安装版：注册一个独立等待器，等当前进程（和看门狗）退出后静默运行 Setup.exe
       （安装器在程序仍在运行时拒绝静默覆盖），装完由等待器启动新版本；随后调用方让主窗口真正退出；
     * 便携 zip：等当前进程退出后解压到临时目录、把内层 VideoCaptioner\\ 的内容覆盖到程序目录并重启；
     * 源码 checkout：git fetch + merge --ff-only origin/master（不需要退出）。

只有安装版/便携版需要退出当前程序；``UpdateDialog.show_for`` 返回 True 且非源码模式时，调用方
（设置页检查更新 / 启动时新版本提示）应调用主窗口的 ``request_exit_for_update()``。

r32：下载中「立即更新」变为「暂停下载」（保留 .dlpart 与 .dlpart.json 续传进度，下次打开更新框自动接着下）；
暂停/失败后按钮是「继续下载（从 x%）」或「立即更新」。窗口打开时若检测到已有续传进度，进度条直接显示已下载比例。
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from videocaptioner.config import VERSION
from videocaptioner.core.update import updater as U
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("update_dialog")


class _UpdateWorker(QThread):
    progress = pyqtSignal(int, str)
    busy = pyqtSignal(bool)  # r22：开始/结束下载安装（界面据此锁住「稍后/关闭」，避免下载中被关掉）
    done = pyqtSignal(bool, str)

    def __init__(self, info, downloader=None, installer=None, parent=None, source_mode: bool = False):
        super().__init__(parent)
        self.info = info
        self._downloader = downloader
        self._installer = installer
        self._source_mode = bool(source_mode)
        self._cancel = threading.Event()
        self._needs_restart = False

    def cancel(self) -> None:
        self._cancel.set()

    def can_pause(self) -> bool:
        """r32：真实下载器（未注入自定义 downloader、非源码模式）支持「暂停后保留断点」。"""
        return self._downloader is None and not self._source_mode

    def cancel_and_wait(self, timeout_ms: int = 8000) -> bool:
        """r25：请求取消并等待工作线程真正退出（用于托盘退出清理）。返回线程是否已结束。"""
        self._cancel.set()
        try:
            if not self.isRunning():
                return True
            return bool(self.wait(int(timeout_ms)))
        except Exception:  # noqa: BLE001
            return False

    def run(self) -> None:
        info = self.info
        self.busy.emit(True)
        try:
            # ---------- 源码 checkout：直接 git ff-only ----------
            if self._source_mode:
                ok, message = U.update_from_source(
                    progress=lambda p, m: self.progress.emit(p, m)
                )
                self.done.emit(ok, message)
                return

            # ---------- 下载 ----------
            dest_dir = U.release_download_dir()
            downloader = self._downloader or U.download_update
            path = downloader(
                info,
                dest_dir,
                progress=lambda p, m: self.progress.emit(p, m),
                cancel=self._cancel.is_set,
            )
            if self._cancel.is_set():
                self.done.emit(False, "已取消")
                return

            # ---------- 安装 ----------
            self.progress.emit(100, "下载完成，正在安装…")
            installer = self._installer or self._default_installer
            self._needs_restart = False
            message = installer(Path(path))
            if self._installer is not None and not self._source_mode:
                # 注入的安装器（测试/自定义）成功返回即视为已完成安装步骤，需要退出让外部助手接管
                self._needs_restart = True
            self.done.emit(True, message or "安装程序已启动，正在重启到新版本…")
        except Exception as e:  # noqa: BLE001
            logger.exception("自动更新失败")
            self.done.emit(False, str(e))
        finally:
            self.busy.emit(False)

    def _default_installer(self, path: Path) -> str:
        info = self.info
        name = info.asset_name.lower()
        if name.endswith(".exe"):
            # r19：不能在这里直接启动 Setup —— 本进程还在运行，静默安装会被安装器的运行检测中止。
            # 先启动独立等待器（等本进程与看门狗退出后再静默安装并重启），然后由调用方让应用退出。
            relaunch = U._find_installed_exe()
            if relaunch is None and getattr(sys, "frozen", False):
                relaunch = Path(sys.executable)
            U.install_installer_after_exit(path, os.getpid(), relaunch_exe=relaunch)
            self._needs_restart = True
            return "更新包已就绪：正在退出当前版本，退出后会自动静默安装并重启到新版本…"
        if name.endswith(".zip"):
            app_exe = U._find_installed_exe()
            if app_exe is None:
                return f"已下载到 {path}，请手动解压覆盖到程序目录"
            U.install_portable_zip(path, app_exe.parent, str(app_exe), os.getpid())
            self._needs_restart = True
            return "更新包已就绪：正在退出当前版本，退出后会自动解压覆盖并重启到新版本…"
        return f"已下载到 {path}"


class UpdateDialog(QDialog):
    """显示当前版本 / 最新版本 / 更新说明，并执行下载 + 安装。"""

    def __init__(self, info, parent=None, source_mode: bool = False,
                 downloader: Optional[Callable] = None, installer: Optional[Callable] = None,
                 exit_callback: Optional[Callable[[str], None]] = None,
                 busy_probe: Optional[Callable[[], tuple]] = None, hint: str = ""):
        super().__init__(parent)
        self.info = info
        self._source_mode = bool(source_mode)
        self._downloader = downloader
        self._installer = installer
        # r19：UpdateDialog 自身不知道主窗口；由创建者注入「成功后让应用真正退出」的回调
        # （通常为 MainWindow.request_exit_for_update）。不注入（独立使用/旧测试）时只 accept()。
        self._exit_callback = exit_callback
        # r22：可选回调 → 返回 (busy:int, detail:str)，表示此刻是否有任务/下载正在进行（关闭前先确认）
        self._busy_probe = busy_probe
        self._confirmed_close = False
        self._worker: Optional[_UpdateWorker] = None
        self._updated = False
        self._exit_requested = False
        self._current_version = VERSION
        # r32：续传状态（已有 .dlpart + .dlpart.json 时，打开即显示「继续下载」与已下载进度）
        self._paused = False
        self._pause_owner = False
        self._resume_pct = 0
        self._close_after_pause = False
        if not self._source_mode and self._downloader is None:
            try:
                self._resume_pct = U.resume_progress(info)
            except Exception:  # noqa: BLE001
                self._resume_pct = 0
        # r25：登记到主窗口托盘。托盘「退出」时若下载线程还在跑，先取消并等待它退出（否则 QThread 随进程析构 abort）。
        self._tray_ref = None
        try:
            tray = getattr(parent, "trayIcon", None)
            if tray is not None and hasattr(tray, "register_update_dialog"):
                tray.register_update_dialog(self)
                self._tray_ref = tray
        except Exception:  # noqa: BLE001
            logger.debug("登记更新框到托盘失败", exc_info=True)

        self.setWindowTitle(self.tr("发现新版本"))
        self.setModal(True)
        self.resize(620, 520)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 14)
        root.setSpacing(10)

        title = QLabel(
            self.tr(f"当前版本 v{self._current_version}  →  最新版本 v{info.version}"), self
        )
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        root.addWidget(title)

        meta_parts = []
        if getattr(info, "published_at", ""):
            meta_parts.append(self.tr(f"发布于 {info.published_at[:10]}"))
        if getattr(info, "asset_name", ""):
            size = getattr(info, "asset_size", 0) or 0
            if size:
                meta_parts.append(f"{info.asset_name}（{size / 1024 / 1024:.1f} MB）")
            else:
                meta_parts.append(info.asset_name)
        if getattr(info, "sha256", ""):
            meta_parts.append(self.tr("带 sha256 校验"))
        if meta_parts:
            sub = QLabel(" · ".join(meta_parts), self)
            sub.setStyleSheet("color: #888888; font-size: 12px;")
            root.addWidget(sub)

        self.notesEdit = QTextBrowser(self)
        self.notesEdit.setOpenExternalLinks(True)
        self.notesEdit.setPlainText(getattr(info, "notes", "") or self.tr("（该版本没有填写更新说明）"))
        self.notesEdit.setMinimumHeight(220)
        root.addWidget(self.notesEdit, 1)

        self.progressBar = QProgressBar(self)
        self.progressBar.setRange(0, 100)
        self.progressBar.setValue(0)
        root.addWidget(self.progressBar)
        # r22：说明文字（何时退出、任务怎么处理）——默认空；由调用方/预检结果填入
        self.hintLabel = QLabel(self)
        self.hintLabel.setWordWrap(True)
        self.hintLabel.setStyleSheet("color: #888888; font-size: 12px;")
        self.hintLabel.setVisible(False)
        root.addWidget(self.hintLabel)
        self.set_hint(hint)

        bottom = QHBoxLayout()
        self.statusLabel = QLabel(self.tr("点击「立即更新」开始下载"), self)
        self.statusLabel.setStyleSheet("color: #888888; font-size: 12px;")
        bottom.addWidget(self.statusLabel, 1)
        self.updateButton = QPushButton(
            self.tr("从源码更新（git）") if self._source_mode else self._idle_button_text(), self
        )
        self.updateButton.setDefault(True)
        self.laterButton = QPushButton(self.tr("稍后"), self)
        self.cancelButton = QPushButton(self.tr("取消下载"), self)
        self.cancelButton.setVisible(False)
        bottom.addWidget(self.laterButton)
        bottom.addWidget(self.cancelButton)
        bottom.addWidget(self.updateButton)
        root.addLayout(bottom)

        if self._resume_pct > 0 and not self._source_mode:
            self.progressBar.setValue(self._resume_pct)
            self.statusLabel.setText(self.tr(f"上次已下载 {self._resume_pct}%，点「继续下载」接着下（不重新开始）"))
        self.updateButton.clicked.connect(self._on_update_button_clicked)
        self.laterButton.clicked.connect(self.reject)
        self.cancelButton.clicked.connect(self._cancel_download)

    # ------------------------------------------------------------------ r32 文案/暂停续传
    def _idle_button_text(self) -> str:
        if self._source_mode:
            return self.tr("从源码更新（git）")
        if self._resume_pct > 0:
            return self.tr(f"继续下载（从 {self._resume_pct}%）")
        return self.tr("立即更新")

    def _on_update_button_clicked(self) -> None:
        """r32：下载中 = 暂停（保留断点）；空闲/暂停后 = 开始或继续下载。"""
        if self._worker is None or not self._worker.isRunning():
            self.start_update()
            return
        if not self._worker.can_pause():
            return  # 自定义 downloader（测试注入）/ 源码模式：没有暂停语义，按旧行为忽略
        self._pause_download()

    # ------------------------------------------------------------------
    def start_update(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._paused = False
        self._pause_owner = False
        if self._resume_pct <= 0 and self._downloader is None and not self._source_mode:
            # 可能在更新框打开后才出现进度（上次暂停/失败后再次点立即更新）→ 重新看一眼
            try:
                self._resume_pct = U.resume_progress(self.info)
            except Exception:  # noqa: BLE001
                self._resume_pct = 0
        self.laterButton.setEnabled(False)
        self.cancelButton.setVisible(False)
        if self._resume_pct > 0 and not self._source_mode:
            self.progressBar.setValue(self._resume_pct)
            self.statusLabel.setText(self.tr(f"正在从 {self._resume_pct}% 继续下载…"))
        else:
            self.progressBar.setValue(0)
            self.statusLabel.setText(self.tr("正在准备更新…"))
        self.updateButton.setEnabled(True)
        if self._downloader is None and not self._source_mode:
            self.updateButton.setText(self.tr("暂停下载"))
            self.updateButton.setToolTip(self.tr("暂停后已下载的部分会保留，下次打开更新或点「继续下载」接着下"))
        else:
            self.updateButton.setEnabled(False)

        self._worker = _UpdateWorker(
            self.info,
            downloader=self._downloader,
            installer=self._installer,
            parent=self,
            source_mode=self._source_mode,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._on_done)
        self._worker.busy.connect(self._on_worker_busy)
        self._worker.start()

    def _pause_download(self) -> None:
        """r32：暂停当前下载（取消网络请求，状态落盘）；完成后按钮显示「继续下载（从 x%）」。"""
        if self._worker is None or not self._worker.isRunning():
            return
        self._paused = True
        self._pause_owner = True
        self.updateButton.setEnabled(False)
        self.updateButton.setText(self.tr("正在暂停…"))
        self.statusLabel.setText(self.tr("正在暂停下载（已下载的部分会保留）…"))
        self._worker.cancel()

    def _cancel_download(self) -> None:
        """「取消下载」按钮：与暂停等价（保留已下载进度，不丢包）。"""
        if self._worker is not None and not self._worker.can_pause():
            self._worker.cancel()
            self.statusLabel.setText(self.tr("正在取消…"))
            return
        self._pause_download()

    def set_hint(self, text: str) -> None:
        """r22：在更新框里显示一行说明（例如「当前有任务在运行 → 更新时会先暂停并保存，重开后恢复」）。"""
        text = str(text or "").strip()
        try:
            self.hintLabel.setText(text)
            self.hintLabel.setVisible(bool(text))
        except Exception:  # noqa: BLE001
            pass

    def _on_worker_busy(self, busy: bool) -> None:
        """r22：下载/安装进行中禁止关闭或点「稍后」——否则 QThread 仍在运行就退出会崩，更新也会半途而废。"""
        try:
            running = bool(busy)
            if running:
                # 用户主动点了立即更新：之后不再询问「是否关闭」
                self._confirmed_close = True
            self._busy = running
            self.laterButton.setEnabled(not running)
            if running and self._downloader is not None:
                self.statusLabel.setText(self.tr("正在下载更新，请稍候（下载期间不能关闭此窗口）…"))
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, event):  # noqa: N802 - Qt 命名
        """r22：下载/安装进行中，标题栏 × 与 Alt+F4 同样忽略（等 done 之后窗口会自己 accept 关闭）。
        r32：若下载器支持暂停（真实下载），关闭 = 暂停：保留断点、停线程后关闭。"""
        if self._worker is not None and self._worker.isRunning() and not self._updated:
            try:
                if self._worker.can_pause():
                    self._pause_download()
                    self._close_after_pause = True
                    event.ignore()
                    return
                event.ignore()
                self.statusLabel.setText(self.tr("正在下载更新，请稍候（下载期间不能关闭此窗口）…"))
                return
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(event)

    def _on_progress(self, percent: int, message: str) -> None:
        self.progressBar.setValue(max(0, min(100, int(percent))))
        self.statusLabel.setText(message)
        if 0 < percent < 100:
            self._resume_pct = max(self._resume_pct, int(percent))

    def report_busy(self) -> tuple:
        """r22：供主窗口的 update_busy_state() 汇总 —— 本对话框自己的下载/安装线程是否在忙。"""
        running = bool(getattr(self, "_busy", False)) or bool(self._worker is not None and self._worker.isRunning())
        if running and not self._updated:
            return 1, "正在下载/准备更新包…"
        return 0, ""

    def _on_restart_requested(self, message: str) -> None:
        """r19：后台线程已完成下载/校验并注册了安装等待器（或已走完自定义安装步骤）→ 让应用真正退出。

        退出动作通过注入的回调完成（默认由主窗口提供，停任务 → 写正常退出标记 → 关托盘/窗口 → quit）。
        没有注入回调时只记录状态，等 ``_on_done(True)`` 的 accept() 关闭对话框（独立使用场景）。
        """
        if self._exit_requested:
            return
        self._exit_requested = True
        cb = self._exit_callback
        if callable(cb):
            try:
                cb(message)
            except Exception:  # noqa: BLE001
                logger.exception("退出以安装更新失败")
                self._exit_requested = False

    def _on_done(self, ok: bool, message: str) -> None:
        self.cancelButton.setVisible(False)
        # 工作线程发完 done 就结束；这里等它真正退出，避免对话框/程序退出时 QThread 仍在析构
        try:
            if self._worker is not None and self._worker is not QThread.currentThread():
                self._worker.wait(2000)
        except Exception:  # noqa: BLE001
            pass
        if ok:
            needs_restart = bool(getattr(self._worker, "_needs_restart", False)) or self._exit_requested
            self._updated = True
            self.statusLabel.setText(message)
            self.progressBar.setValue(100)
            # 不在此处弹模态 QMessageBox（阻塞 exec_() 导致调用方卡住、离屏测试里还会弹第二个事件循环）；
            # 状态文字 + 调用方 InfoBar 已经足够，随后 accept() 关闭对话框。
            self.accept()
            # r19：安装版 / 便携 zip 更新成功 —— 由注入的回调让应用真正退出，后台等待器随后安装并重启。
            # 放在 accept() 之后：关闭模态对话框回到调用方事件循环，再执行退出清理（停任务、托盘、quit）。
            if needs_restart:
                self._on_restart_requested(message)
        elif (self._paused or getattr(self, "_pause_owner", False)):
            # r32：用户暂停（或关闭窗口触发暂停）—— 进度已落盘，按钮变「继续下载（从 x%）」。
            # 不管 done 带回来的是「已取消」还是暂停瞬间恰好发生的其它错误文案，都按暂停收尾（不误报失败）；
            # _pause_owner 在 done 后清掉，之后真正的失败仍走失败分支。
            self._paused = False
            self._pause_owner = False
            try:
                pct = U.resume_progress(self.info) if self._downloader is None and not self._source_mode else 0
            except Exception:  # noqa: BLE001
                pct = 0
            if pct <= 0:
                pct = min(99, self._resume_pct)
            self._resume_pct = pct
            self.progressBar.setValue(pct)
            self.updateButton.setEnabled(True)
            self.updateButton.setText(self.tr(f"继续下载（从 {pct}%）") if pct > 0 else self.tr("立即更新"))
            self.laterButton.setEnabled(True)
            self._confirmed_close = False
            self.statusLabel.setText(
                self.tr(f"已暂停下载（已下载 {pct}%）。点「继续下载」接着下，不会重新开始；也可以稍后回来继续。")
                if pct > 0 else self.tr("已暂停下载（尚未开始下载）。点「立即更新」重新开始。")
            )
            if self._close_after_pause:
                from PyQt5.QtCore import QTimer

                QTimer.singleShot(0, self.close)
        else:
            self.statusLabel.setText(self.tr("更新失败：") + message)
            self.updateButton.setEnabled(True)
            self.laterButton.setEnabled(True)
            self._confirmed_close = False
            # r32：失败但已有可续传的进度 → 按钮提示「继续下载（从 x%）」；否则维持「立即更新」
            try:
                pct = U.resume_progress(self.info) if self._downloader is None and not self._source_mode else 0
            except Exception:  # noqa: BLE001
                pct = 0
            if pct > 0:
                self._resume_pct = max(self._resume_pct, pct)
                self.updateButton.setText(self.tr(f"继续下载（从 {pct}%）"))
            from qfluentwidgets import InfoBar, InfoBarPosition

            try:
                InfoBar.error(
                    title=self.tr("自动更新失败"),
                    content=message,
                    duration=6000,
                    position=InfoBarPosition.TOP,
                    parent=self,
                )
            except Exception:  # noqa: BLE001
                pass

    def reject(self) -> None:  # noqa: D401
        if self._worker is not None and self._worker.isRunning() and not self._updated:
            if self._worker.can_pause():
                # r32：真实下载中按 Esc/关闭 = 暂停下载并关窗（进度落盘，下次继续）
                self._pause_download()
                self._close_after_pause = True
                return
            # r22：下载/安装进行中不允许关闭（Esc / 关闭按钮 / 点外部都无效）——只能等它完成或失败；
            # 半途强退会杀掉工作线程并留下不完整文件，也容易让用户以为更新已取消但助手已经启动。
            self.statusLabel.setText(self.tr("正在下载/准备更新，请等待完成…"))
            return
        if self._close_after_pause:
            # 暂停完成后的自动关闭：用户已经明确要关窗，不再弹「任务正在运行」确认
            self._close_after_pause = False
            super().reject()
            return
        # r22：尚未开始更新、且此刻有任务在跑/下载在进行 → 先向用户确认（由 busy_probe 提供状态）
        if not self._updated and not self._confirmed_close and self._busy_probe is not None:
            busy, detail = (0, "")
            try:
                busy, detail = self._busy_probe()
            except Exception:  # noqa: BLE001
                busy, detail = 0, ""
            if busy:
                text = detail or self.tr("当前有任务正在处理。")
                text += self.tr(
                    "\n\n现在关闭更新窗口：任务会继续运行，更新不会进行。\n"
                    "（想升级：稍后回来点「立即更新」，更新前会自动暂停并保存任务，重开后恢复。）"
                )
                from PyQt5.QtWidgets import QMessageBox

                box = QMessageBox(self)
                box.setIcon(QMessageBox.Question)
                box.setWindowTitle(self.tr("任务正在运行"))
                box.setText(text)
                close_btn = box.addButton(self.tr("关闭更新窗口"), QMessageBox.RejectRole)
                box.addButton(self.tr("返回"), QMessageBox.AcceptRole)
                box.setDefaultButton(box.buttons()[1])
                box.exec_()
                if box.clickedButton() is not close_btn:
                    return  # 返回更新框，任务与更新计划都不受影响
        super().reject()

    @classmethod
    def show_for(cls, info, parent=None, source_mode: bool = False, exit_callback: Optional[Callable[[str], None]] = None, busy_probe=None, hint: str = "") -> bool:
        """模态展示更新框；用户完成更新流程返回 True。"""
        dlg = cls(info, parent=parent, source_mode=source_mode, exit_callback=exit_callback, busy_probe=busy_probe, hint=hint)
        dlg.exec_()
        return dlg._updated

    @property
    def needs_app_exit(self) -> bool:
        """r19：安装版 / 便携 zip 更新成功后需要退出当前进程，等后台等待器完成安装并重启。"""
        return bool(self._updated) and not self._source_mode

    def done(self, r: int) -> None:
        """r25：对话框结束（accept/reject/关闭）时从托盘注销自己。"""
        tray = getattr(self, "_tray_ref", None)
        if tray is not None:
            try:
                tray.unregister_update_dialog(self)
            except Exception:  # noqa: BLE001
                pass
            self._tray_ref = None
        super().done(r)
