import atexit
import os
import shutil
import sys

import psutil
from PyQt5.QtCore import QSize, QThread, QUrl
from PyQt5.QtGui import QDesktopServices, QIcon
from PyQt5.QtWidgets import QApplication
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets import (
    FluentWindow,
    InfoBar,
    InfoBarPosition,
    MessageBox,
    NavigationItemPosition,
    SplashScreen,
)

from videocaptioner.config import (
    ASSETS_PATH,
    FORK_MAINTAINER,
    FORK_REPO_URL,
    GITHUB_REPO_URL,
    UPSTREAM_REPO_URL,
)
from videocaptioner.core.constant import INFOBAR_DURATION_FOREVER
from videocaptioner.core.utils import job_journal
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.ui.common.config import cfg
from videocaptioner.ui.components.DonateDialog import DonateDialog
from videocaptioner.ui.components.tray_icon import create_tray
from videocaptioner.ui.thread.version_checker_thread import VersionChecker
from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface
from videocaptioner.ui.view.batch_process_interface import BatchProcessInterface
from videocaptioner.ui.view.home_interface import HomeInterface
from videocaptioner.ui.view.llm_logs_interface import LLMLogsInterface
from videocaptioner.ui.view.media_pipeline_interface import MediaPipelineInterface
from videocaptioner.ui.view.setting_interface import SettingInterface
from videocaptioner.ui.view.subtitle_style_interface import SubtitleStyleInterface

LOGO_PATH = ASSETS_PATH / "logo.png"


def _app_window_icon():
    """r16：主窗口 / 任务栏 / 标题栏统一使用的多尺寸应用图标（16..256 全档位，同一套像素来自 app.ico）。"""
    try:
        from scripts.make_app_icon import app_icon as _build

        icon = _build(ASSETS_PATH)
        if icon is not None and not icon.isNull():
            return icon
    except Exception:  # noqa: BLE001
        pass
    return QIcon(str(LOGO_PATH))


logger = setup_logger("main_window")


class MainWindow(FluentWindow):
    def __init__(self, resume_job_id=None):
        super().__init__()
        self._force_quit = False
        self._resume_job_id = resume_job_id
        self.trayIcon = None
        self._processing_running = False
        # r7：标记本次启动（clean_exit=False），异常退出后下次启动据此续跑
        try:
            job_journal.mark_app_start()
        except Exception:  # noqa: BLE001
            logger.exception("写入启动标记失败")
        self.initWindow()

        # 创建子界面
        self.homeInterface = HomeInterface(self)
        self.settingInterface = SettingInterface(self)
        self.subtitleStyleInterface = SubtitleStyleInterface(self)
        self.batchProcessInterface = BatchProcessInterface(self)
        # r15：自动批量处理（布局同批量处理；位于其下方；成功任务记入已处理视频记录表）
        self.autoBatchInterface = AutoBatchInterface(self)
        try:
            self.batchProcessInterface.batch_thread.enable_ledger(True, "batch")
        except Exception:  # noqa: BLE001
            logger.exception("开启批量处理处理记录失败")
        self.llmLogsInterface = LLMLogsInterface(self)
        # r25：网盘流水线（网盘链接 → 下载/解压 → 字幕 → AV1），独立页面
        self.mediaPipelineInterface = MediaPipelineInterface(self)

        # 初始化版本检查器
        self.versionChecker = VersionChecker()
        self.versionChecker.newVersionAvailable.connect(self.onNewVersion)
        self.versionChecker.announcementAvailable.connect(self.onAnnouncement)

        # 仅在用户开启“启动时检查更新”时联网检查；之前的实现无论开关如何都会在启动时请求。
        if cfg.get(cfg.checkUpdateAtStartUp):
            self.versionThread = QThread()
            self.versionChecker.moveToThread(self.versionThread)
            self.versionThread.started.connect(self.versionChecker.perform_check)
            self.versionThread.start()

        # 初始化导航界面
        self.initNavigation()
        self._initTray()
        self.splashScreen.finish()

        # 检查系统依赖
        self._check_ffmpeg()

        # r7：上次异常退出（崩溃）留下的未完成任务 → 自动恢复并继续
        # 延后到事件循环启动后再恢复（此时各页面线程/信号才能正常排队派发）
        from PyQt5.QtCore import QTimer

        QTimer.singleShot(0, self._restore_pending_jobs)

        # 注册退出处理， 清理进程
        atexit.register(self.stop)

    # ---------------- r7：系统托盘 / 崩溃续跑 ----------------

    def donateDialog(self):
        """r8：创建打赏弹窗（窗口内可拖动浮层，默认在软件窗口正中）。"""
        donate_dialog = DonateDialog(self)
        donate_dialog.exec_()

    def _initTray(self):
        """创建系统托盘：关闭窗口只隐藏到托盘，托盘菜单「退出」才真正结束程序。"""
        try:
            tray = create_tray(QApplication.instance(), str(LOGO_PATH))
        except Exception:  # noqa: BLE001
            logger.exception("初始化系统托盘失败")
            tray = None
        self.trayIcon = tray
        if tray is not None:
            tray.showRequested.connect(self._show_from_tray)
            tray.quitRequested.connect(self.quit_from_tray)
            # r22：托盘右键菜单「开始 / 暂停」；初始无任务在跑 → 显示「开始」
            tray.toggleRequested.connect(self.on_tray_toggle)
            tray.set_processing_running(False)
            # 关了窗口也不退出：任务继续在后台跑
            QApplication.setQuitOnLastWindowClosed(False)
        # r22：两个批量页的调度器「有任务在跑 ⇄ 停下」→ 同步托盘菜单文字
        for page_name in ("batchProcessInterface", "autoBatchInterface"):
            page = getattr(self, page_name, None)
            if page is None:
                continue
            try:
                page.batch_thread.processing_active.connect(self.on_processing_active_changed)
            except Exception:  # noqa: BLE001
                logger.debug("页面 %s 的批量线程不支持 processing_active", page_name, exc_info=True)

    # ---------------- r22：托盘「开始 / 暂停」与处理状态 ----------------

    def on_processing_active_changed(self, _active: bool = False) -> None:
        """任一批量页报告处理状态变化 → 重新计算「现在有没有任务在跑」并刷新托盘菜单项文字/图标。"""
        try:
            self._refresh_tray_processing_action()
        except Exception:  # noqa: BLE001
            logger.exception("刷新托盘处理按钮失败")

    def _any_processing_running(self) -> bool:
        """当前是否有任务真的在跑（批量处理页或自动批量处理页的调度器）。"""
        for page_name in ("batchProcessInterface", "autoBatchInterface"):
            page = getattr(self, page_name, None)
            if page is None:
                continue
            try:
                if page.batch_thread.has_active_work():
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _refresh_tray_processing_action(self) -> None:
        running = self._any_processing_running()
        self._processing_running = running
        tray = getattr(self, "trayIcon", None)
        if tray is not None:
            try:
                tray.set_processing_running(running)
            except Exception:  # noqa: BLE001
                logger.debug("更新托盘菜单项失败", exc_info=True)

    def on_tray_toggle(self) -> None:
        """托盘右键菜单「开始 / 暂停」。

        * 有任务在跑 → 交给正在跑的那个页面暂停（暂停不是取消：等待中的保持排队，已暂停的可继续）；
        * 没有任务在跑 → 先看自动批量处理页（它受「自动开始」约束），再看批量处理页；
          哪一页有等待中/已暂停的任务就由哪一页开始/继续。
        """
        pages = [p for p in (getattr(self, "autoBatchInterface", None), getattr(self, "batchProcessInterface", None)) if p is not None]
        running_pages = []
        for page in pages:
            try:
                if page.batch_thread.has_active_work():
                    running_pages.append(page)
            except Exception:  # noqa: BLE001
                pass
        if running_pages:
            for page in running_pages:
                try:
                    page.tray_toggle()  # 各自 pause_processing()
                except Exception:  # noqa: BLE001
                    logger.exception("托盘暂停任务失败")
            self._refresh_tray_processing_action()
            return
        # 没有在跑的任务：优先交给有等待任务的页面开始/继续
        ordered = []
        for page in pages:
            if not getattr(page, "tray_toggle_supported", lambda: True)():
                continue
            ordered.append(page)
        # 有等待/已暂停任务的页面排在前面
        def _waiting(page) -> int:
            try:
                n = 0
                for row in range(page.task_table.rowCount()):
                    item = page.task_table.item(row, 2)
                    if item is not None and item.text() in ("等待中", "已暂停"):
                        n += 1
                return n
            except Exception:  # noqa: BLE001
                return 0

        ordered.sort(key=lambda p: -_waiting(p))
        started_any = False
        for page in ordered:
            if _waiting(page) <= 0:
                continue
            try:
                result = page.tray_toggle()
            except Exception:  # noqa: BLE001
                logger.exception("托盘开始任务失败")
                continue
            if result in ("started", "paused"):
                started_any = True
                break
        self._refresh_tray_processing_action()
        if not started_any:
            # 没有可开始的任务：切到批量处理页给出原有提示（无任务/无待处理任务），不让用户觉得点了没反应
            batch = getattr(self, "batchProcessInterface", None)
            if batch is not None:
                try:
                    self.switchTo(batch)
                    batch.start_all_tasks()
                except Exception:  # noqa: BLE001
                    logger.exception("托盘开始提示失败")

    def _show_from_tray(self):
        try:
            self.showNormal()
            self.raise_()
            self.activateWindow()
        except Exception:  # noqa: BLE001
            logger.exception("从托盘恢复主窗口失败")

    def quit_from_tray(self):
        """托盘菜单「退出」：真正结束——停任务、写正常退出标记、隐藏托盘并退出。"""
        if self._force_quit:
            return
        # r22：如果是「自动更新」触发的退出，在停任务之前先记下还没处理完的批量任务，
        # 新版本重启后由 _restore_pending_jobs 恢复到列表并提示用户继续。
        if getattr(self, "_exit_for_update_started", False) and not getattr(self, "_update_resume_saved", False):
            self._update_resume_saved = True
            try:
                self._save_update_resume_snapshot()
            except Exception:  # noqa: BLE001
                logger.exception("保存更新恢复快照失败")
        # r25：若更新框正在下载（用户没等它完成就点了托盘「退出」/ 系统注销），先取消并等下载线程退出：
        # 否则 QThread 随进程析构会触发 Qt abort。正常「安装助手已就绪」的退出此时线程已结束，这里是空操作。
        try:
            tray = getattr(self, "trayIcon", None)
            if tray is not None and hasattr(tray, "cancel_pending_update_download"):
                tray.cancel_pending_update_download()
        except Exception:  # noqa: BLE001
            logger.exception("退出前取消更新下载失败")
        self._force_quit = True
        logger.info("托盘退出：正在停止任务并退出")
        try:
            if self.trayIcon is not None:
                self.trayIcon.hide()
        except Exception:  # noqa: BLE001
            logger.exception("隐藏托盘图标失败")
        try:
            self.batchProcessInterface.batch_thread.stop_all()
        except Exception:  # noqa: BLE001
            logger.exception("退出时停止批量任务失败")
        try:
            self.autoBatchInterface.shutdown()
        except Exception:  # noqa: BLE001
            logger.exception("退出时停止自动批量任务失败")
        try:
            self.mediaPipelineInterface.shutdown()
        except Exception:  # noqa: BLE001
            logger.exception("退出时停止网盘流水线任务失败")
        try:
            self.homeInterface.close()
        except Exception:  # noqa: BLE001
            logger.exception("退出时停止主界面任务失败")
        try:
            # r10：CLI 与 GUI 共用任务日志——托盘退出只取消 GUI 自己的任务，不碰正在跑的 CLI 任务
            job_journal.reset_all_running_jobs(
                "cancelled", kinds=[job_journal.KIND_SINGLE, job_journal.KIND_BATCH]
            )
            job_journal.mark_clean_exit()
        except Exception:  # noqa: BLE001
            logger.exception("写入退出日志失败")
        try:
            self.close()
        except Exception:  # noqa: BLE001
            logger.exception("关闭主窗口失败")
        QApplication.quit()

    # ---------------- r19：应用内自动更新成功后的退出 ----------------

    def request_exit_for_update(self, message: str = "") -> None:
        """自动更新已下载/校验并启动了后台安装等待器（或便携解压助手）→ 真正退出当前进程。

        安装器（静默模式）与便携解压都需要旧进程先消失，等待器随后安装并重新启动新版本。
        与托盘「退出」共用同一套清理：隐藏托盘、取消任务、结算任务日志、写正常退出标记、关窗并退出。
        正常退出（退出码 0 + clean_exit）后崩溃看门狗自行结束，不会把这次退出误判为崩溃去续跑旧版本。
        """
        if getattr(self, "_exit_for_update_started", False):
            return
        self._exit_for_update_started = True
        logger.info("自动更新：安装助手已就绪，正在退出当前版本以完成覆盖安装（%s）", message or "")
        try:
            busy, detail = self.update_busy_state()
            if busy:
                # 走到这里说明后台等待器已经启动、更新包也已校验：退出不可取消，只能如实记录将中断什么
                logger.warning(
                    "自动更新：退出时仍有任务/下载在进行（%s）——将暂停保存并在新版本启动后恢复",
                    detail.replace("\n", " ")[:300],
                )
        except Exception:  # noqa: BLE001
            pass
        self.quit_from_tray()

    def _save_update_resume_snapshot(self) -> int:
        """r22：更新退出前把两个批量页里还没处理完的任务（处理中/等待中/已暂停）写进恢复快照。"""
        pages = []
        for page_name, source in (("batchProcessInterface", "batch"), ("autoBatchInterface", "auto")):
            page = getattr(self, page_name, None)
            if page is None:
                continue
            try:
                paths = list(page.pending_tray_items())
            except Exception:  # noqa: BLE001
                logger.debug("读取 %s 未完成任务失败", page_name, exc_info=True)
                continue
            if not paths:
                continue
            try:
                batch_type = page.task_type_combo.currentText()
            except Exception:  # noqa: BLE001
                batch_type = ""
            pages.append({"source": source, "paths": paths, "batch_type": batch_type})
        saved = job_journal.save_update_resume(pages)
        total = sum(len(p["paths"]) for p in pages)
        if saved:
            logger.info("自动更新：已保存恢复快照（%d 个未完成任务）→ 新版本启动后会恢复到列表", total)
        else:
            logger.info("自动更新：没有未完成的批量任务，无需恢复快照")
        return total if saved else 0

    def update_busy_state(self) -> tuple:
        """r22：此刻关闭更新窗口/退出更新会发生什么。

        返回 ``(busy: int, detail: str)``：busy=0 没有正在进行的任务或下载；busy=1 有任务正在处理；
        busy=2 正在下载更新；busy=3 两者都有。detail 是给用户看的中文说明（含具体任务数）。
        """
        running = self._any_processing_running() if (hasattr(self, "batchProcessInterface") or hasattr(self, "autoBatchInterface")) else False
        downloading = False
        try:
            from videocaptioner.core.update import updater as _U

            downloading = bool(_U.is_downloading_update())
        except Exception:  # noqa: BLE001
            downloading = False
        # 更新对话框自己的下载线程也在忙（updater 计数在 read 循环里才置位，这里补上「刚点立即更新」的间隙）
        dialog_busy = False
        try:
            from PyQt5.QtWidgets import QApplication

            for w in QApplication.topLevelWidgets():
                if getattr(w, "_updated", None) is True or not hasattr(w, "report_busy"):
                    continue
                if str(getattr(w, "windowTitle", lambda: "")()) != "发现新版本":
                    continue
                b, _ = w.report_busy()
                if b:
                    dialog_busy = True
        except Exception:  # noqa: BLE001
            dialog_busy = False
        downloading = downloading or dialog_busy
        n_tasks = 0
        for page_name in ("batchProcessInterface", "autoBatchInterface"):
            page = getattr(self, page_name, None)
            if page is None:
                continue
            try:
                for t in page.batch_thread.current_tasks.values():
                    if str(getattr(t, "status", "")) in ("处理中", "等待中", "已暂停"):
                        n_tasks += 1
            except Exception:  # noqa: BLE001
                pass
        busy = (1 if running else 0) + (2 if downloading else 0)
        parts = []
        if downloading:
            parts.append(self.tr("正在下载更新包。"))
        if running:
            if n_tasks:
                parts.append(self.tr(f"当前有 {n_tasks} 个任务正在处理（含排队/已暂停）。"))
            else:
                parts.append(self.tr("当前有任务正在处理。"))
        detail = "\n".join(parts)
        if busy:
            if downloading and running:
                detail += self.tr("\n点「立即更新」：等待下载/校验完成后直接进入安装；处理中的任务会在最近检查点暂停并保存，新版本启动后恢复到列表。")
            elif running:
                detail += self.tr("\n点「立即更新」：先下载并校验，随后暂停任务、保存并在新版本启动后恢复；也可以在任务空闲时再更新。")
            else:
                detail += self.tr("\n更新下载期间请勿关闭程序；下载完成后会提示。")
        return busy, detail

    def _restore_update_resume(self) -> None:
        """r22：应用内更新后首次启动 —— 把更新前没处理完的批量任务恢复到各自列表（不自动开跑），并提示。"""
        snap = job_journal.load_update_resume()
        if not snap:
            return
        pages = snap.get("pages") or []
        self._update_resume_pending = snap
        restored = 0
        rows = []
        for page in pages:
            source = page.get("source")
            paths = [p for p in page.get("paths") or [] if os.path.isfile(p)]
            missing = len(page.get("paths") or []) - len(paths)
            if source == "auto":
                page_obj = getattr(self, "autoBatchInterface", None)
                if page_obj is None:
                    continue
                try:
                    added = 0
                    for p in paths:
                        if page_obj._find_row(p) < 0:
                            page_obj.add_task_to_table(p)
                            added += 1
                    if added:
                        try:
                            page_obj.refresh_stats()
                        except Exception:  # noqa: BLE001
                            pass
                    # r24：新版本启动时自动批量页的 scan_now 可能已经先把同一批文件重新扫进列表（行已存在），
                    # 这些任务同样算「更新后仍在列表里」，否则 added=0 会让提示整段消失（r22 真机实测到的静默）。
                    present = sum(1 for p in paths if page_obj._find_row(p) >= 0)
                    restored += present
                    if present or missing:
                        rows.append(f"自动批量处理：{present} 个任务仍在列表" + (f"（{missing} 个文件已不在磁盘，已跳过）" if missing else ""))
                except Exception:  # noqa: BLE001
                    logger.exception("恢复自动批量任务失败")
            elif source == "batch":
                page_obj = getattr(self, "batchProcessInterface", None)
                if page_obj is None:
                    continue
                try:
                    want_type = str(page.get("batch_type") or "").strip()
                    if want_type and page_obj.task_type_combo.currentText() != want_type:
                        page_obj.task_type_combo.blockSignals(True)
                        try:
                            page_obj.task_type_combo.setCurrentText(want_type)
                        finally:
                            page_obj.task_type_combo.blockSignals(False)
                    added = 0
                    for p in paths:
                        if page_obj._find_row(p) < 0:
                            page_obj.add_task_to_table(p)
                            added += 1
                    present = sum(1 for p in paths if page_obj._find_row(p) >= 0)
                    restored += present
                    if present or missing:
                        rows.append(f"批量处理：{present} 个任务仍在列表" + (f"（{missing} 个文件已不在磁盘，已跳过）" if missing else ""))
                except Exception:  # noqa: BLE001
                    logger.exception("恢复批量任务失败")
        try:
            job_journal.clear_update_resume()
        except Exception:  # noqa: BLE001
            logger.debug("清除更新恢复快照失败", exc_info=True)
        if not restored:
            return
        self._update_resume_pending = dict(snap, restored=restored)
        logger.info("更新后已把 %d 个未完成任务恢复到列表（等待手动继续或自动开始）", restored)
        try:
            target = None
            for page in pages:
                if page.get("source") == "batch":
                    target = getattr(self, "batchProcessInterface", None)
                elif page.get("source") == "auto":
                    target = getattr(self, "autoBatchInterface", None)
            if target is not None:
                self.switchTo(target)
            InfoBar.success(
                title=self.tr("已恢复更新前的任务"),
                content=self.tr(
                    f"更新前有 {restored} 个任务尚未处理完，已恢复到任务列表（尚未自动开始；点「开始处理」或托盘右键「开始」继续）。"
                ),
                duration=INFOBAR_DURATION_FOREVER,
                position=InfoBarPosition.TOP,
                parent=self,
            )
        except Exception:  # noqa: BLE001
            logger.exception("显示更新恢复提示失败")

    def _show_update_dialog(self, info) -> bool:
        """r19：启动检查更新与设置页「检查更新」共用：弹出应用内更新框，成功后退出并安装。"""
        from videocaptioner.core.update import updater
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        source_mode = bool(updater.is_source_checkout() and not getattr(sys, "frozen", False))
        probe = getattr(self, "update_busy_state", None)
        busy_detail = ""
        try:
            if callable(probe):
                _, busy_detail = probe()
        except Exception:  # noqa: BLE001
            busy_detail = ""
        try:
            updated = UpdateDialog.show_for(
                info,
                parent=self,
                source_mode=source_mode,
                exit_callback=self.request_exit_for_update,
                busy_probe=probe if callable(probe) else None,
                hint=busy_detail,
            )
        except Exception:  # noqa: BLE001
            logger.exception("显示更新对话框失败")
            return False
        if updated and source_mode:
            InfoBar.success(
                title=self.tr("源码已更新"),
                content=self.tr("已拉取最新 master，重启应用后生效；如未生效请检查依赖是否需要重新安装。"),
                duration=INFOBAR_DURATION_FOREVER,
                position=InfoBarPosition.TOP,
                parent=self,
            )
        return bool(updated)

    def _restore_pending_jobs(self):
        """读取任务日志：崩溃/异常退出留下的未完成任务自动重新入队并继续。"""
        if os.environ.get("VIDEOCAPTIONER_SMOKE_EXIT_MS", "").strip():
            # 打包冒烟测试只验证窗口能起能退，不碰用户真实任务
            return
        # r22：应用内更新前的任务恢复（不自动开跑；先处理它，避免和崩溃续跑重复入队同一任务）
        try:
            self._restore_update_resume()
        except Exception:  # noqa: BLE001
            logger.exception("恢复更新前任务失败")
        if getattr(self, "_update_resume_pending", None):
            return
        try:
            # r10：CLI 与 GUI 共用任务日志——GUI 只恢复自己的 single/batch 任务，CLI 任务交给 CLI 看门狗
            pending = job_journal.pending_jobs(
                kinds=[job_journal.KIND_SINGLE, job_journal.KIND_BATCH]
            )
        except Exception:  # noqa: BLE001
            logger.exception("读取任务日志失败")
            return
        if not pending:
            return
        if self._resume_job_id:
            pending.sort(key=lambda job: 0 if job.id == self._resume_job_id else 1)
        restored = 0
        restored_single = False
        restored_batch = False
        for job in pending:
            try:
                if job.kind == job_journal.KIND_BATCH:
                    count = self.batchProcessInterface.restore_pending_jobs([job])
                    restored += count
                    restored_batch = restored_batch or count > 0
                elif job.kind == job_journal.KIND_SINGLE:
                    if self.homeInterface.resume_job(job):
                        restored += 1
                        restored_single = True
                else:
                    job_journal.finish_job(job.id, "cancelled")
            except Exception:  # noqa: BLE001
                logger.exception("恢复未完成任务失败: %s", job.id)
        if restored:
            logger.info("已自动恢复 %d 个未完成任务（上次异常退出）", restored)
            try:
                target = self.homeInterface if restored_single else self.batchProcessInterface
                self.switchTo(target)
                InfoBar.success(
                    title=self.tr("已自动恢复未完成任务"),
                    content=self.tr(f"检测到上次异常退出，已自动继续 {restored} 个任务"),
                    duration=8000,
                    position=InfoBarPosition.TOP,
                    parent=self,
                )
            except Exception:  # noqa: BLE001
                logger.exception("显示恢复提示失败")

    def initNavigation(self):
        """初始化导航栏"""
        # 添加导航项
        self.addSubInterface(self.homeInterface, FIF.HOME, self.tr("主页"))
        self.addSubInterface(self.batchProcessInterface, FIF.VIDEO, self.tr("批量处理"))
        self.addSubInterface(self.autoBatchInterface, FIF.SYNC, self.tr("自动批量处理"))
        self.addSubInterface(self.subtitleStyleInterface, FIF.FONT, self.tr("字幕样式"))
        self.addSubInterface(self.llmLogsInterface, FIF.HISTORY, self.tr("请求日志"))
        # r25：网盘流水线（放在「请求日志」之后，保持 r15 断言「自动批量处理紧跟批量处理、其后 400 字符内出现字幕样式」不变）
        self.addSubInterface(self.mediaPipelineInterface, FIF.CLOUD_DOWNLOAD, self.tr("网盘流水线"))

        self.navigationInterface.addSeparator()

        # 在底部添加自定义小部件
        self.navigationInterface.addItem(
            routeKey="avatar",
            text="GitHub",
            icon=FIF.GITHUB,
            onClick=self.onGithubDialog,
            position=NavigationItemPosition.BOTTOM,
        )
        self.addSubInterface(
            self.settingInterface,
            FIF.SETTING,
            self.tr("Settings"),
            NavigationItemPosition.BOTTOM,
        )

        # 设置默认界面
        self.switchTo(self.homeInterface)

    def switchTo(self, interface):
        if interface.windowTitle():
            self.setWindowTitle(interface.windowTitle())
        else:
            self.setWindowTitle(self.tr("旧日字幕助手 -- VideoCaptioner"))
        self.stackedWidget.setCurrentWidget(interface, popOut=False)

    def initWindow(self):
        """初始化窗口"""
        self.resize(1050, 800)
        self.setMinimumWidth(700)
        # r16：任务栏/标题栏图标用全部档位（logo.ico + logo-<size>.png），不再用单张 256 PNG 让系统缩小
        self.setWindowIcon(_app_window_icon())
        self.setWindowTitle(self.tr("旧日字幕助手 -- VideoCaptioner"))

        # r29：右上角（最小化/最大化/关闭左边）加问号按钮 = 反馈入口（与设置页「提供反馈」同一流程）
        try:
            from videocaptioner.ui.components.FeedbackDialog import attach_feedback_button

            self.feedbackButton = attach_feedback_button(self)
        except Exception:  # noqa: BLE001
            logger.exception("安装标题栏反馈按钮失败")

        self.setMicaEffectEnabled(cfg.get(cfg.micaEnabled))

        # 创建启动画面
        self.splashScreen = SplashScreen(self.windowIcon(), self)
        self.splashScreen.setIconSize(QSize(106, 106))
        self.splashScreen.raise_()

        # 设置窗口位置, 居中
        desktop = QApplication.desktop().availableGeometry()
        w, h = desktop.width(), desktop.height()
        self.move(w // 2 - self.width() // 2, h // 2 - self.height() // 2)

        self.show()
        QApplication.processEvents()

    def onGithubDialog(self):
        """打开GitHub"""
        w = MessageBox(
            self.tr("GitHub信息"),
            self.tr(
                "VideoCaptioner 原项目由 Weifeng（WEIFENG2333）独立开发，遵循 GPL-3.0 开源协议，项目托管在 GitHub 上，欢迎 Star 和 Fork。\n\n"
                f"本改版由 {FORK_MAINTAINER} 在原作者基础上二次开发维护（恢复公益模型入口、字幕默认自动换行/时间戳、单文件安装包等），遇到问题或 BUG 欢迎在本仓库提交 Issue。\n\n"
                f"本仓库（改版）：{FORK_REPO_URL}\n"
                f"原作者上游仓库：{UPSTREAM_REPO_URL}"
            ),
            self,
        )
        w.yesButton.setText(self.tr("打开 GitHub"))
        w.cancelButton.setText(self.tr("打赏作者"))
        # r20：与打赏弹窗一致 —— 点击弹窗外的遮罩区域也能关闭（此时不打开浏览器、也不打开打赏）
        w.setClosableOnMaskClicked(True)
        donate_requested = {"clicked": False}
        w.cancelButton.clicked.connect(lambda *_: donate_requested.__setitem__("clicked", True))
        if w.exec():
            QDesktopServices.openUrl(QUrl(GITHUB_REPO_URL))
        elif donate_requested["clicked"]:
            # 点击「打赏作者」时打开打赏对话框（单张打赏图片）
            self.donateDialog()

    def onNewVersion(self, version, update_required, update_info, download_url):
        """新版本提示（r19）。

        启动时检查已改为请求 fork 的 GitHub Releases：发现新版本时点「立即更新」直接走应用内更新
        （UpdateDialog：下载 → 校验 → 退出后静默安装 → 自动重启），不再只是打开浏览器。
        上游公告里的 ``update_required`` 在 fork 构建里一律忽略（不灰掉/禁用任何页面）。
        """
        info = getattr(self.versionChecker, "latest_update_info", None)
        notes = str(update_info or "").strip()
        if len(notes) > 600:
            notes = notes[:600] + "\n…"
        content = f"当前版本 {getattr(self.versionChecker, 'current_version', '')} → 新版本 {version}\n\n{notes or '（该版本没有填写更新说明）'}"
        # r22：启动时若此刻已有任务在跑（例如刚自动恢复的续跑任务），先把「更新会暂停并保存任务」说清楚
        try:
            probe = getattr(self, "update_busy_state", None)
            busy, detail = probe() if callable(probe) else (0, "")
            if busy and detail:
                content += "\n\n" + detail
        except Exception:  # noqa: BLE001
            pass
        w = MessageBox("发现新版本", content, self)
        w.yesButton.setText("立即更新")
        w.cancelButton.setText("稍后再说")
        if not w.exec():
            return
        if info is not None and str(getattr(info, "version", "")) == str(version):
            self._show_update_dialog(info)
        else:
            # 没有可用的应用内更新信息（例如由旧调用方直接触发）：退回打开 fork 的 Releases 页面
            QDesktopServices.openUrl(QUrl(download_url or GITHUB_REPO_URL))

    def onAnnouncement(self, content):
        """显示公告"""
        w = MessageBox("公告", content, self)
        w.yesButton.setText("我知道了")
        w.cancelButton.hide()
        w.exec()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "splashScreen"):
            self.splashScreen.resize(self.size())

    def closeEvent(self, event):
        # r7：点窗口右上角关闭 → 隐藏到系统托盘，程序与任务继续在后台运行；
        # 只有托盘菜单「退出」（quit_from_tray → _force_quit=True）或系统注销时才真正关闭。
        saving_session = False
        try:
            saving = getattr(QApplication, "isSavingSession", None)
            saving_session = bool(saving()) if callable(saving) else False
        except Exception:  # noqa: BLE001
            saving_session = False
        if (
            not self._force_quit
            and not saving_session
            and self.trayIcon is not None
            and self.trayIcon.isVisible()
        ):
            event.ignore()
            self.hide()
            try:
                self.trayIcon.notify(
                    self.tr("VideoCaptioner 仍在后台运行"),
                    self.tr(
                        "窗口已收起到系统托盘，正在处理的任务会继续执行。"
                        "右键托盘图标选择「退出 VideoCaptioner」才会真正关闭。"
                    ),
                )
            except Exception:  # noqa: BLE001
                logger.exception("托盘提示失败")
            return
        try:
            job_journal.mark_clean_exit()
        except Exception:  # noqa: BLE001
            logger.exception("写入正常退出标记失败")
        super().closeEvent(event)

        # 强制退出应用程序
        QApplication.quit()

        # 确保所有线程和进程都被终止 要是一些错误退出就不会处理了。
        # import os
        # os._exit(0)

    def stop(self):
        # 找到 FFmpeg 进程并关闭
        process = psutil.Process(os.getpid())
        # r19：更新助手（安装等待器 / 便携解压脚本）必须活到旧进程退出之后，不能在这里被当成子进程杀掉
        protected = set()
        try:
            from videocaptioner.core.update import updater as _updater

            protected = set(_updater.update_helper_pids())
        except Exception:  # noqa: BLE001
            protected = set()
        for pid in list(protected):
            try:
                protected.update(c.pid for c in psutil.Process(pid).children(recursive=True))
            except psutil.NoSuchProcess:
                # 助手已退出：不再保护该 PID（避免 PID 被复用后误跳过真正需要清理的子进程）
                protected.discard(pid)
            except Exception:  # noqa: BLE001
                pass
        for child in process.children(recursive=True):
            if child.pid in protected:
                continue
            try:
                child.kill()
            except Exception:  # noqa: BLE001
                pass

    def _check_ffmpeg(self):
        """检查 FFmpeg 是否已安装"""
        if shutil.which("ffmpeg") is None:
            InfoBar.warning(
                self.tr("FFmpeg 未安装"),
                self.tr("软件处理音视频文件时需要 FFmpeg，请先安装"),
                duration=INFOBAR_DURATION_FOREVER,
                position=InfoBarPosition.BOTTOM,
                parent=self,
            )
