"""r15：自动批量处理页面。

与「批量处理」页面布局一致（任务类型 + 添加/清空 + 任务表 + 开始处理），放在其后（主窗口导航
在「批量处理」下方）。新增：

* 监听文件夹：可添加一个或多个文件夹（持久化到 ``APPDATA_PATH/auto_batch/state.json``）；
* 自动读取：定时扫描监听文件夹（以及每次添加文件夹 / 页面显示时立即扫描），把不在
  「已处理视频记录表」内、且文件名不带 ``【旧日】`` 前缀的视频自动加入任务表（等待中）；
* 已处理视频记录表：本页任务成功完成 → 记录（其它页面/单文件流程完成时也会记录；见
  ``processed_ledger``）。带记录表的删除/清空只影响记录表本身；
* 手动启动：默认只有点击「开始处理」才开始；
* 自动开始：位于「开始处理」左侧的开关按钮（默认关闭）。开启后，只要监听的文件夹里出现
  未处理视频（刚扫描加入或刚切换为开启时已有的等待任务），就自动开始处理，无需再点开始。

实现上继承 BatchProcessInterface 复用任务表、进度/状态更新、右键菜单、并发调度与取消逻辑；
本页的任务不写入崩溃续跑日志（避免普通批量页恢复时混入自动页的任务）。
"""

from __future__ import annotations

import os
import time
from typing import List, Optional

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QListWidgetItem,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    HyperlinkButton,
    InfoBar,
    InfoBarPosition,
    ListWidget,
    MessageBox,
    PushButton,
    StrongBodyLabel,
    TableWidget,
    TogglePushButton,
)
from qfluentwidgets import (
    FluentIcon as FIF,
)

from videocaptioner.core.constant import (
    INFOBAR_DURATION_INFO,
    INFOBAR_DURATION_SUCCESS,
    INFOBAR_DURATION_WARNING,
)
from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType
from videocaptioner.core.utils import processed_ledger as ledger
from videocaptioner.core.utils.auto_batch_scanner import (
    expected_output_path,
    find_unprocessed_videos,
)
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.ui.view.batch_process_interface import BatchProcessInterface

logger = setup_logger("auto_batch_interface")

# 自动扫描间隔（毫秒）；测试可直接调用 scan_now()
SCAN_INTERVAL_MS = 4000


class ProcessedRecordsDialog(QDialog):
    """已处理视频记录表查看窗口（只读）。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("已处理视频记录表"))
        self.resize(820, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        records = list(ledger.load_processed().values())
        records.sort(key=lambda r: str(r.get("processed_at") or ""), reverse=True)
        title = StrongBodyLabel(
            self.tr(f"共 {len(records)} 条已处理记录（自动批量处理会跳过这些视频以及文件名以【旧日】开头的成片）"),
            self,
        )
        layout.addWidget(title)

        table = TableWidget(self)
        table.setColumnCount(4)
        table.setHorizontalHeaderLabels(
            [self.tr("文件名"), self.tr("处理时间"), self.tr("来源"), self.tr("输出")]
        )
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.verticalHeader().setDefaultSectionSize(34)
        table.setBorderVisible(True)
        table.setBorderRadius(8)
        table.setRowCount(len(records))
        source_names = {"auto": "自动批量处理", "batch": "批量处理", "single": "单文件流程", "detected": "已有成片"}
        for row, rec in enumerate(records):
            name_item = QTableWidgetItem(str(rec.get("name") or ""))
            name_item.setToolTip(str(rec.get("path") or ""))
            table.setItem(row, 0, name_item)
            table.setItem(row, 1, QTableWidgetItem(str(rec.get("processed_at") or "").replace("T", " ")))
            table.setItem(row, 2, QTableWidgetItem(source_names.get(str(rec.get("source")), str(rec.get("source") or ""))))
            out_item = QTableWidgetItem(str(rec.get("output") or ""))
            out_item.setToolTip(str(rec.get("output") or ""))
            table.setItem(row, 3, out_item)
        layout.addWidget(table, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        close_btn = PushButton(self.tr("关闭"), self)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)


class AutoBatchInterface(BatchProcessInterface):
    """自动批量处理：监听文件夹 → 自动读取未处理视频 → 手动或自动开始。"""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("autoBatchInterface")
        self.setWindowTitle(self.tr("自动批量处理"))
        # 自动页任务不写崩溃续跑日志：恢复逻辑只认普通批量页
        self.batch_thread.enable_journal(False)
        # r15：成功完成的任务写入「已处理视频记录表」（来源记为自动批量处理）
        self.batch_thread.enable_ledger(True, "auto")
        self._ledger_source = "auto"
        self._scan_interval_ms = SCAN_INTERVAL_MS
        self._scan_timer: Optional[QTimer] = None
        self._last_scan_at: float = 0.0
        self._restructure_ui()
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(self._scan_interval_ms)
        self._scan_timer.timeout.connect(self._on_scan_timer)
        self._scan_timer.start()
        self.refresh_folder_list()
        self.refresh_stats()
        # 启动后立即读一次（已保存的监听文件夹里若有未处理视频，直接列出来；自动开关默认关闭）
        QTimer.singleShot(0, self.scan_now)

    # ------------------------------------------------------------------ UI
    def _restructure_ui(self) -> None:
        """在批量处理页布局基础上：添加文件夹按钮、监听文件夹列表、自动开始开关、底部统计栏。"""
        # 0 号元素是顶部控制行（QHBoxLayout）
        top_layout: QHBoxLayout = self.layout().itemAt(0).layout()  # type: ignore[assignment]

        # 「添加文件」→「添加文件夹」
        try:
            self.add_file_btn.clicked.disconnect()
        except Exception:  # noqa: BLE001
            pass
        self.add_file_btn.setText(self.tr("添加文件夹"))
        self.add_file_btn.setIcon(FIF.FOLDER_ADD)
        self.add_file_btn.setToolTip(self.tr("选择一个或多个要监听的文件夹（可重复点击添加多个）"))
        self.add_file_btn.clicked.connect(self.on_add_folder_clicked)

        self.remove_folder_btn = PushButton(self.tr("移除所选文件夹"), icon=FIF.REMOVE)
        self.remove_folder_btn.setToolTip(self.tr("不再监听文件夹列表中选中的文件夹（其等待中的任务会一并移出）"))
        self.remove_folder_btn.clicked.connect(self.on_remove_folder_clicked)
        # 放在「添加文件夹」右侧
        top_layout.insertWidget(top_layout.indexOf(self.add_file_btn) + 1, self.remove_folder_btn)

        self.auto_start_btn = TogglePushButton(self.tr("自动开始"), icon=FIF.SYNC)
        self.auto_start_btn.setCheckable(True)
        self.auto_start_btn.setChecked(False)  # 默认关闭
        self.auto_start_btn.setToolTip(
            self.tr(
                "默认关闭：新发现的视频只加入列表，等你点击「开始处理」后才处理。\n"
                "开启后：只要监听文件夹里发现未处理视频，就自动开始处理（不再需要点开始）。"
            )
        )
        start_index = top_layout.indexOf(self.start_all_btn)
        top_layout.insertWidget(max(0, start_index), self.auto_start_btn)
        self.auto_start_btn.toggled.connect(self.on_auto_start_toggled)

        # 监听文件夹列表（顶部控制行与任务表之间）
        self.folder_panel = QWidget(self)
        self.folder_panel.setObjectName("autoBatchFolderPanel")
        folder_layout = QVBoxLayout(self.folder_panel)
        folder_layout.setContentsMargins(0, 0, 0, 0)
        folder_layout.setSpacing(4)
        self.folder_title = CaptionLabel(self.tr("监听的文件夹"), self.folder_panel)
        folder_layout.addWidget(self.folder_title)
        self.folder_list = ListWidget(self.folder_panel)
        self.folder_list.setFixedHeight(74)
        self.folder_list.setSelectionMode(QAbstractItemView.SingleSelection if hasattr(QAbstractItemView, "SingleSelection") else QAbstractItemView.ExtendedSelection)
        self.folder_list.setToolTip(self.tr("自动读取这些文件夹中的未处理视频（含子文件夹，最多 6 层）"))
        folder_layout.addWidget(self.folder_list)
        self.layout().insertWidget(1, self.folder_panel)

        # 底部统计 / 记录表入口（在任务表之后）
        self.status_bar = QWidget(self)
        self.status_bar.setObjectName("autoBatchStatusBar")
        status_layout = QHBoxLayout(self.status_bar)
        status_layout.setContentsMargins(4, 2, 4, 0)
        status_layout.setSpacing(12)
        self.stats_label = CaptionLabel(self.tr("尚未添加监听文件夹"), self.status_bar)
        status_layout.addWidget(self.stats_label, 0)
        status_layout.addStretch(1)
        self.records_button = HyperlinkButton(url="", text=self.tr("查看处理记录"), parent=self.status_bar)
        self.records_button.clicked.connect(self.on_view_records_clicked)
        status_layout.addWidget(self.records_button, 0, Qt.AlignVCenter)  # type: ignore
        self.clear_records_button = HyperlinkButton(url="", text=self.tr("清空处理记录"), parent=self.status_bar)
        self.clear_records_button.clicked.connect(self.on_clear_records_clicked)
        status_layout.addWidget(self.clear_records_button, 0, Qt.AlignVCenter)  # type: ignore
        self.layout().addWidget(self.status_bar)

    # ------------------------------------------------------------------ 文件夹管理
    def on_add_folder_clicked(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, self.tr("选择要监听的文件夹"))
        if folder:
            self.add_folders([folder])

    def add_folders(self, folders: List[str]) -> int:
        """添加一个或多个监听文件夹（忽略不存在/重复项），返回新加入的数量。自动扫描一次。"""
        added = 0
        for folder in folders:
            if not folder:
                continue
            if not os.path.isdir(folder):
                continue
            if ledger.add_folder(folder):
                added += 1
        if added:
            self.refresh_folder_list()
            self.scan_now()
            self._show_info(
                "已添加监听文件夹",
                f"新增 {added} 个文件夹，正在自动读取未处理的视频",
            )
        return added

    def on_remove_folder_clicked(self) -> None:
        items = self.folder_list.selectedItems()
        if not items:
            self._show_warning("未选择文件夹", "请先在监听文件夹列表中选中要移除的文件夹")
            return
        folder = items[0].data(Qt.UserRole) or items[0].text()
        self.remove_folder(folder)

    def remove_folder(self, folder: str) -> bool:
        if not ledger.remove_folder(folder):
            return False
        # 该文件夹下仍在「等待中」的任务移出列表（运行中/已完成的保留显示）
        removed_rows = []
        for row in range(self.task_table.rowCount()):
            status_item = self.task_table.item(row, 2)
            path_item = self.task_table.item(row, 0)
            if status_item is None or path_item is None:
                continue
            path = path_item.toolTip()
            if status_item.text() == str(BatchTaskStatus.WAITING) and self._is_under_folder(path, folder):
                removed_rows.append(path)
        for path in removed_rows:
            row = self._find_row(path)
            if row >= 0:
                self.task_table.removeRow(row)
        self.refresh_folder_list()
        self.refresh_stats()
        return True

    @staticmethod
    def _is_under_folder(path: str, folder: str) -> bool:
        try:
            p = os.path.normcase(os.path.abspath(path))
            f = os.path.normcase(os.path.abspath(folder))
            return p == f or p.startswith(f.rstrip("\\/") + os.sep)
        except Exception:  # noqa: BLE001
            return False

    def refresh_folder_list(self) -> None:
        folders = ledger.load_folders()
        self.folder_list.clear()
        for folder in folders:
            item = QListWidgetItem(folder)
            item.setToolTip(folder)
            item.setData(Qt.UserRole, folder)
            self.folder_list.addItem(item)
        if hasattr(self, "folder_title"):
            self.folder_title.setText(self.tr(f"监听的文件夹（{len(folders)} 个，自动读取其中未处理的视频）"))
        # 空列表的占位文字由上方 folder_title 的文案承担（ListWidget 没有 placeholderText）
        if not folders and hasattr(self, "folder_title"):
            self.folder_title.setText(
                self.tr("还没有监听文件夹：点击「添加文件夹」选择一个或多个要监听的文件夹")
            )

    # ------------------------------------------------------------------ 自动读取
    def _on_scan_timer(self) -> None:
        try:
            self.scan_now()
        except Exception:  # noqa: BLE001
            logger.exception("自动批量处理定时扫描失败")

    def scan_now(self) -> List[str]:
        """扫描全部监听文件夹，把未处理视频加入任务表；返回本次新加入的路径列表。

        若「自动开始」已开启，扫描后还有等待中的任务会自动开始处理。
        """
        self._last_scan_at = time.monotonic()
        processed = ledger.processed_keys()
        added: List[str] = []
        for folder in ledger.load_folders():
            try:
                candidates = find_unprocessed_videos(folder, processed)
            except Exception:  # noqa: BLE001
                logger.exception("扫描文件夹失败：%s", folder)
                continue
            for path in candidates:
                if self._find_row(path) >= 0:
                    continue
                # 历史遗留：视频之前已被处理过（【旧日】成片就在旁边）但不在记录表 → 补登记并跳过
                try:
                    out = expected_output_path(path)
                    if os.path.isfile(out):
                        ledger.mark_processed(path, output_path=out, source="detected")
                        processed.add(ledger.normalize_key(path))
                        continue
                except Exception:  # noqa: BLE001
                    pass
                self.add_task_to_table(path)
                added.append(path)
        if added:
            logger.info("自动读取到 %d 个未处理视频", len(added))
        self.refresh_stats()
        if self.auto_start_btn.isChecked():
            self._auto_start_waiting()
        return added

    def _waiting_count(self) -> int:
        n = 0
        for row in range(self.task_table.rowCount()):
            item = self.task_table.item(row, 2)
            if item is not None and item.text() == str(BatchTaskStatus.WAITING):
                n += 1
        return n

    # ------------------------------------------------------------------ 开始处理 / 自动开始
    def _apply_concurrency(self) -> int:
        concurrency = 1
        try:
            from videocaptioner.ui.common.config import cfg
            from videocaptioner.ui.thread.batch_process_thread import clamp_concurrency

            concurrency = clamp_concurrency(cfg.batch_max_concurrent.value)
            self.batch_thread.set_max_concurrent_tasks(concurrency)
        except Exception:  # noqa: BLE001
            pass
        return concurrency

    def _enqueue_waiting(self, concurrency: int) -> int:
        """把表中所有等待中的任务交给调度器（已在本页队列里等待/运行的跳过）。返回新入队数量。"""
        from videocaptioner.ui.thread.batch_process_thread import BatchTask

        task_type_text = self.task_type_combo.currentText()
        try:
            task_type = BatchTaskType(task_type_text)
        except ValueError:
            task_type = BatchTaskType.FULL_PROCESS
        enqueued = 0
        for row in range(self.task_table.rowCount()):
            name_item = self.task_table.item(row, 0)
            status_item = self.task_table.item(row, 2)
            if name_item is None or status_item is None:
                continue
            if status_item.text() != str(BatchTaskStatus.WAITING):
                continue
            file_path = name_item.toolTip()
            existing = self.batch_thread.current_tasks.get(file_path)
            if existing is not None and existing.status in (BatchTaskStatus.WAITING, BatchTaskStatus.RUNNING):
                continue
            self.batch_thread.add_task(BatchTask(file_path, task_type))
            enqueued += 1
        return enqueued

    def start_all_tasks(self) -> None:
        """手动点击「开始处理」：与批量处理页相同的反馈与入队逻辑。"""
        if self.task_table.rowCount() == 0:
            self._show_warning("无任务", "请先添加监听文件夹，等待自动读取到未处理的视频")
            return
        waiting = self._waiting_count()
        if waiting == 0:
            self._show_warning("无待处理任务", "所有任务已经在处理或已完成")
            return
        concurrency = self._apply_concurrency()
        self._show_success(
            "开始处理",
            f"开始处理 {waiting} 个任务（同时最多 {concurrency} 个）",
        )
        self._enqueue_waiting(concurrency)

    def on_auto_start_toggled(self, checked: bool) -> None:
        self.refresh_stats()
        if checked:
            # 打开开关时立即重扫一次：文件夹下只要还有未处理视频就开始
            self.scan_now()
            self._auto_start_waiting()

    def _auto_start_waiting(self) -> int:
        """自动开始：只有在开关开启且确实有等待任务时才入队并发提示（不会空扫描时反复提示）。"""
        if not self.auto_start_btn.isChecked():
            return 0
        waiting = self._waiting_count()
        if waiting == 0:
            return 0
        # 是否真的有需要新入队的任务（避免每次定时扫描都重复提示）
        from videocaptioner.ui.thread.batch_process_thread import BatchTask  # noqa: F401

        pending_paths = []
        for row in range(self.task_table.rowCount()):
            status_item = self.task_table.item(row, 2)
            name_item = self.task_table.item(row, 0)
            if status_item is None or name_item is None or status_item.text() != str(BatchTaskStatus.WAITING):
                continue
            path = name_item.toolTip()
            existing = self.batch_thread.current_tasks.get(path)
            if existing is not None and existing.status in (BatchTaskStatus.WAITING, BatchTaskStatus.RUNNING):
                continue
            pending_paths.append(path)
        if not pending_paths:
            return 0
        concurrency = self._apply_concurrency()
        self._show_success(
            "自动开始处理",
            f"发现 {len(pending_paths)} 个未处理视频，自动开始处理（同时最多 {concurrency} 个）",
        )
        return self._enqueue_waiting(concurrency)

    # ------------------------------------------------------------------ 记录表联动
    def on_task_completed(self, file_path: str) -> None:
        super().on_task_completed(file_path)
        self.refresh_stats()

    def refresh_stats(self) -> None:
        try:
            folders = len(ledger.load_folders())
            records = ledger.processed_count()
        except Exception:  # noqa: BLE001
            folders, records = 0, 0
        waiting = self._waiting_count() if hasattr(self, "task_table") else 0
        queued = self.task_table.rowCount() if hasattr(self, "task_table") else 0
        auto = "开" if hasattr(self, "auto_start_btn") and self.auto_start_btn.isChecked() else "关"
        text = self.tr(
            f"监听文件夹 {folders} 个 · 列表 {queued} 个视频（等待 {waiting}）· 已处理记录 {records} 条 · 自动开始：{auto}"
        )
        if hasattr(self, "stats_label"):
            self.stats_label.setText(text)
        try:
            self.records_button.setText(self.tr(f"查看处理记录（{records}）"))
        except Exception:  # noqa: BLE001
            pass

    def on_view_records_clicked(self) -> None:
        try:
            dlg = ProcessedRecordsDialog(self.window())
            dlg.exec_()
        except Exception:  # noqa: BLE001
            logger.exception("打开处理记录表失败")

    def on_clear_records_clicked(self) -> None:
        count = ledger.processed_count()
        if count == 0:
            self._show_info("处理记录为空", "当前没有已处理视频记录")
            return
        try:
            box = MessageBox(
                self.tr("清空处理记录"),
                self.tr(
                    f"确定清空 {count} 条已处理视频记录吗？\n\n"
                    "清空后，监听文件夹里那些文件名不带【旧日】前缀的原始视频会被当作未处理视频再次列出/处理。\n"
                    "（已经生成的【旧日】成片不受影响；仅清空记录表本身）"
                ),
                self.window(),
            )
            if not box.exec():
                return
        except Exception:  # noqa: BLE001
            logger.exception("显示清空记录确认框失败")
        removed = ledger.clear_processed()
        self.refresh_stats()
        self._show_info("处理记录已清空", f"已清空 {removed} 条记录")

    # ------------------------------------------------------------------ 生命周期 / 提示 / 事件
    def _show_info(self, title: str, content: str) -> None:
        InfoBar.info(
            title=title, content=content, duration=INFOBAR_DURATION_INFO,
            position=InfoBarPosition.TOP_RIGHT, parent=self,
        )

    def _show_success(self, title: str, content: str) -> None:
        InfoBar.success(
            title=title, content=content, duration=INFOBAR_DURATION_SUCCESS,
            position=InfoBarPosition.TOP, parent=self,
        )

    def _show_warning(self, title: str, content: str) -> None:
        InfoBar.warning(
            title=title, content=content, duration=INFOBAR_DURATION_WARNING,
            position=InfoBarPosition.TOP, parent=self,
        )

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        """拖入文件夹 → 添加为监听文件夹；拖入视频文件 → 添加其所在文件夹。"""
        folders: List[str] = []
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if os.path.isdir(local):
                folders.append(local)
            elif os.path.isfile(local):
                folders.append(os.path.dirname(local))
        if folders:
            self.add_folders(folders)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        try:
            if self._scan_timer is not None and not self._scan_timer.isActive():
                self._scan_timer.start()
            QTimer.singleShot(0, self._scan_on_show)
        except Exception:  # noqa: BLE001
            logger.exception("自动批量处理页面显示时扫描失败")

    def _scan_on_show(self) -> None:
        try:
            if hasattr(self, "task_table") and self.task_table is not None:
                self.scan_now()
        except Exception:  # noqa: BLE001
            logger.exception("自动批量处理页面显示扫描失败")

    def shutdown(self) -> None:
        """应用退出时停掉定时扫描与任务（由主窗口托盘退出 / closeEvent 调用）。"""
        try:
            if self._scan_timer is not None:
                self._scan_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.batch_thread.stop_all()
        except Exception:  # noqa: BLE001
            logger.exception("停止自动批量处理任务失败")

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            if self._scan_timer is not None:
                self._scan_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
