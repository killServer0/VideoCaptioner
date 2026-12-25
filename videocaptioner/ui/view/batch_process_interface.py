import os

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont
from PyQt5.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    ComboBox,
    InfoBar,
    InfoBarPosition,
    ProgressBar,
    PushButton,
    RoundMenu,
    TableWidget,
)
from qfluentwidgets import (
    FluentIcon as FIF,
)

from videocaptioner.core.constant import (
    INFOBAR_DURATION_INFO,
    INFOBAR_DURATION_SUCCESS,
    INFOBAR_DURATION_WARNING,
)
from videocaptioner.core.entities import (
    BatchTaskStatus,
    BatchTaskType,
    SupportedAudioFormats,
    SupportedSubtitleFormats,
    SupportedVideoFormats,
)
from videocaptioner.core.utils.platform_utils import open_folder
from videocaptioner.ui.thread.batch_process_thread import (
    BatchProcessThread,
    BatchTask,
)


class BatchProcessInterface(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("batchProcessInterface")
        self.setWindowTitle(self.tr("批量处理"))
        self.setAcceptDrops(True)
        self.batch_thread = BatchProcessThread()
        # r7：打开任务日志，崩溃后主窗口据此恢复未完成的批量任务
        self.batch_thread.enable_journal(True)
        # r18：暂停状态（由本页的「暂停处理」按钮控制；暂停期间「开始处理」会转为恢复）
        self._paused = False

        self.init_ui()
        self.setup_connections()

    def init_ui(self):
        # 创建主布局
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(8)

        # 顶部控制区域
        top_layout = QHBoxLayout()
        top_layout.setSpacing(8)

        # 任务类型选择
        self.task_type_combo = ComboBox()
        self.task_type_combo.addItems([str(task_type) for task_type in BatchTaskType])
        self.task_type_combo.setCurrentText(str(BatchTaskType.FULL_PROCESS))

        # 任务类型说明
        self.task_type_descriptions = {
            str(BatchTaskType.TRANSCRIBE): self.tr("仅进行语音识别，生成字幕文件"),
            str(BatchTaskType.SUBTITLE): self.tr("对已有字幕进行分割、优化或翻译"),
            str(BatchTaskType.TRANS_SUB): self.tr("先转录再处理字幕，不合成视频"),
            str(BatchTaskType.FULL_PROCESS): self.tr("转录 → 字幕处理 → 合成视频"),
        }

        # 控制按钮
        self.add_file_btn = PushButton(self.tr("添加文件"), icon=FIF.ADD)
        self.start_all_btn = PushButton(self.tr("开始处理"), icon=FIF.PLAY)
        # r18：「暂停处理」——暂时停下当前所有正在批量处理的任务（不丢任务，可恢复继续）
        self.pause_btn = PushButton(self.tr("暂停处理"), icon=FIF.PAUSE)
        self.pause_btn.setObjectName("batchPauseButton")
        self.pause_btn.setToolTip(
            self.tr("暂停当前所有正在批量处理的任务：正在跑的任务在最近的检查点停下，等待中的任务保持排队；再次点击「开始处理」可继续")
        )
        self.clear_btn = PushButton(self.tr("清空列表"), icon=FIF.DELETE)

        # 添加到顶部布局
        top_layout.addWidget(self.task_type_combo)
        top_layout.addWidget(self.add_file_btn)
        top_layout.addWidget(self.clear_btn)

        top_layout.addStretch()
        top_layout.addWidget(self.pause_btn)
        top_layout.addWidget(self.start_all_btn)

        # 创建任务表格
        self.task_table = TableWidget()
        self.task_table.setColumnCount(3)
        self.task_table.setHorizontalHeaderLabels(["文件名", "进度", "状态"])

        # 设置表格样式
        self.task_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.task_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.task_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed)
        self.task_table.setColumnWidth(1, 250)  # 进度条列宽
        self.task_table.setColumnWidth(2, 160)  # 状态列宽

        # 设置行高
        self.task_table.verticalHeader().setDefaultSectionSize(40)  # 设置默认行高

        # 设置表格边框
        self.task_table.setBorderVisible(True)
        self.task_table.setBorderRadius(12)

        # 设置表格不可编辑
        self.task_table.setEditTriggers(QTableWidget.NoEditTriggers)

        # 设置表格大小策略
        self.task_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.task_table.setMinimumHeight(300)  # 设置最小高度

        # 连接双击信号
        self.task_table.doubleClicked.connect(self.on_table_double_clicked)

        # 添加到主布局
        main_layout.addLayout(top_layout)
        main_layout.addWidget(self.task_table)

        # 连接信号
        self.add_file_btn.clicked.connect(self.on_add_file_clicked)
        self.start_all_btn.clicked.connect(self.start_all_tasks)
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.clear_btn.clicked.connect(self.clear_tasks)
        self.task_type_combo.currentTextChanged.connect(self.on_task_type_changed)
        # r18：初始化「暂停处理」按钮状态
        self._refresh_pause_ui()

    def setup_connections(self):
        # 批处理线程信号连接（cross-thread：AutoConnection 会排队到主线程执行槽）
        self.batch_thread.task_progress.connect(self.update_task_progress)
        self.batch_thread.task_error.connect(self.on_task_error)
        self.batch_thread.task_completed.connect(self.on_task_completed)
        self.batch_thread.task_cancelled.connect(self.on_task_cancelled)
        self.batch_thread.task_paused.connect(self.on_task_paused)
        self.batch_thread.pause_changed.connect(self.on_pause_changed)
        self.batch_thread.concurrency_changed.connect(self.on_concurrency_changed)

        # 表格右键菜单
        self.task_table.setContextMenuPolicy(Qt.CustomContextMenu)  # type: ignore
        self.task_table.customContextMenuRequested.connect(self.show_context_menu)

    def on_add_file_clicked(self):
        task_type = self.task_type_combo.currentText()
        file_filter = ""
        if task_type in [
            BatchTaskType.TRANSCRIBE,
            BatchTaskType.TRANS_SUB,
            BatchTaskType.FULL_PROCESS,
        ]:
            # 获取所有支持的音视频格式
            audio_formats = [f"*.{fmt.value}" for fmt in SupportedAudioFormats]
            video_formats = [f"*.{fmt.value}" for fmt in SupportedVideoFormats]
            formats = audio_formats + video_formats
            file_filter = f"音视频文件 ({' '.join(formats)})"
        elif task_type == BatchTaskType.SUBTITLE:
            # 获取所有支持的字幕格式
            subtitle_formats = [f"*.{fmt.value}" for fmt in SupportedSubtitleFormats]
            file_filter = f"字幕文件 ({' '.join(subtitle_formats)})"

        files, _ = QFileDialog.getOpenFileNames(self, "选择文件", "", file_filter)
        if files:
            self.add_files(files)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        files = [url.toLocalFile() for url in event.mimeData().urls()]
        self.add_files(files)

    def add_files(self, file_paths):
        task_type = BatchTaskType(self.task_type_combo.currentText())

        # 展开文件夹为其中的文件（最多 3 层深度）
        max_depth = 3
        expanded = []
        for path in file_paths:
            if os.path.isdir(path):
                for root, dirs, files in os.walk(path):
                    depth = root.replace(path, "").count(os.sep)
                    if depth >= max_depth:
                        dirs.clear()
                        continue
                    expanded.extend(os.path.join(root, f) for f in files)
            else:
                expanded.append(path)
        file_paths = expanded

        # 检查文件是否存在并收集不存在的文件
        non_existent_files = []
        valid_files = []
        for file_path in file_paths:
            if not os.path.exists(file_path):
                non_existent_files.append(os.path.basename(file_path))
            else:
                valid_files.append(file_path)

        # 如果有不存在的文件，显示警告
        if non_existent_files:
            InfoBar.warning(
                title="文件不存在",
                content=f"以下文件不存在：\n{', '.join(non_existent_files)}",
                duration=INFOBAR_DURATION_WARNING,
                position=InfoBarPosition.TOP,
                parent=self,
            )

        # 如果没有有效文件，直接返回
        if not valid_files:
            return

        # 对有效文件按文件名排序
        valid_files.sort(key=lambda x: os.path.basename(x).lower())

        # 如果表格为空，自动检测文件类型并设置任务类型
        if self.task_table.rowCount() == 0 and self.task_type_combo.currentIndex() == 0:
            first_file = valid_files[0].lower()
            is_subtitle = any(
                first_file.endswith(f".{fmt.value}") for fmt in SupportedSubtitleFormats
            )
            if is_subtitle:
                self.task_type_combo.setCurrentText(str(BatchTaskType.SUBTITLE))
                task_type = BatchTaskType.SUBTITLE
            # elif is_media:
            #     self.task_type_combo.setCurrentText(str(BatchTaskType.FULL_PROCESS))
            #     task_type = BatchTaskType.FULL_PROCESS

        # 过滤文件类型
        valid_files = self.filter_files(valid_files, task_type)

        if not valid_files:
            InfoBar.warning(
                title="无效文件",
                content="请选择正确的文件类型",
                duration=INFOBAR_DURATION_WARNING,
                position=InfoBarPosition.TOP,
                parent=self,
            )
            return

        for file_path in valid_files:
            # 检查是否已存在相同任务
            exists = False
            for row in range(self.task_table.rowCount()):
                if self.task_table.item(row, 0).toolTip() == file_path:
                    exists = True
                    InfoBar.warning(
                        title="任务已存在",
                        content="任务已存在",
                        duration=INFOBAR_DURATION_WARNING,
                        position=InfoBarPosition.TOP_RIGHT,
                        parent=self,
                    )
                    break

            if not exists:
                self.add_task_to_table(file_path)

    def filter_files(self, file_paths, task_type: BatchTaskType):
        valid_extensions = {}

        # 根据任务类型设置有效的扩展名
        if task_type in [
            BatchTaskType.TRANSCRIBE,
            BatchTaskType.TRANS_SUB,
            BatchTaskType.FULL_PROCESS,
        ]:
            valid_extensions = {f".{fmt.value}" for fmt in SupportedAudioFormats} | {
                f".{fmt.value}" for fmt in SupportedVideoFormats
            }
        elif task_type == BatchTaskType.SUBTITLE:
            valid_extensions = {f".{fmt.value}" for fmt in SupportedSubtitleFormats}

        return [
            f
            for f in file_paths
            if any(f.lower().endswith(ext) for ext in valid_extensions)
        ]

    def add_task_to_table(self, file_path):
        row = self.task_table.rowCount()
        self.task_table.insertRow(row)

        # 文件名
        file_name = QTableWidgetItem(os.path.basename(file_path))
        file_name.setToolTip(file_path)
        self.task_table.setItem(row, 0, file_name)

        # 进度条
        progress_bar = ProgressBar()
        progress_bar.setRange(0, 100)
        progress_bar.setValue(0)
        progress_bar.setFixedHeight(18)
        self.task_table.setCellWidget(row, 1, progress_bar)

        # 状态
        status = QTableWidgetItem(str(BatchTaskStatus.WAITING))
        status.setTextAlignment(Qt.AlignCenter)  # type: ignore
        status.setForeground(Qt.gray)  # type: ignore  # 设置字体颜色为灰色
        font = QFont()
        font.setBold(True)
        status.setFont(font)
        self.task_table.setItem(row, 2, status)

    def restore_pending_jobs(self, jobs) -> int:
        """恢复上次异常退出时未完成的批量任务；返回成功恢复的数量。

        只恢复 running 状态的批量日志（等待中/处理中）；已完成的不会重复。
        能从字幕/合成阶段继续的，会把 resume_stage/payload 交给调度器跳过已完成阶段。
        """
        from videocaptioner.core.utils import job_journal
        from videocaptioner.ui.thread.batch_process_thread import BatchTask, BatchTaskType

        restored = 0
        for job in jobs:
            if getattr(job, "kind", "") != job_journal.KIND_BATCH:
                continue
            payload = dict(getattr(job, "payload", {}) or {})
            file_path = payload.get("file_path")
            task_type_text = payload.get("task_type")
            if not file_path or not task_type_text:
                continue
            try:
                task_type = BatchTaskType(task_type_text)
            except ValueError:
                job_journal.finish_job(job.id, "failed")
                continue
            if not os.path.exists(file_path):
                job_journal.finish_job(job.id, "failed")
                continue
            if self._find_row(file_path) >= 0:
                continue
            self.add_task_to_table(file_path)
            task = BatchTask(file_path, task_type)
            stage = getattr(job, "stage", "") or ""
            if stage in (job_journal.STAGE_SUBTITLE, job_journal.STAGE_SYNTHESIS):
                task.resume_stage = stage
                task.resume_payload = payload
            self.batch_thread.add_task(task)
            restored += 1
        return restored

    def show_context_menu(self, pos):
        row = self.task_table.rowAt(pos.y())
        if row < 0:
            return

        menu = RoundMenu(parent=self)
        file_path = self.task_table.item(row, 0).toolTip()
        status = self.task_table.item(row, 2).text()

        start_action = Action(FIF.PLAY, "开始")
        start_action.triggered.connect(lambda: self.start_task(file_path))
        menu.addAction(start_action)

        cancel_action = Action(FIF.CLOSE, "取消")
        cancel_action.triggered.connect(lambda: self.cancel_task(file_path))
        menu.addAction(cancel_action)

        menu.addSeparator()
        open_folder_action = Action(FIF.FOLDER, "打开输出文件夹")
        open_folder_action.triggered.connect(lambda: self.open_output_folder(file_path))
        menu.addAction(open_folder_action)

        if status != str(BatchTaskStatus.WAITING):
            start_action.setEnabled(False)
        # r18：等待中/处理中/已暂停的任务都可以取消（已完成、失败、已取消的不行）
        if status not in (str(BatchTaskStatus.WAITING), str(BatchTaskStatus.RUNNING), str(BatchTaskStatus.PAUSED)):
            cancel_action.setEnabled(False)

        menu.exec_(self.task_table.viewport().mapToGlobal(pos))

    def open_output_folder(self, file_path: str):
        # 根据任务类型和文件路径确定输出文件夹
        task_type = BatchTaskType(self.task_type_combo.currentText())
        file_dir = os.path.dirname(file_path)

        if task_type == BatchTaskType.FULL_PROCESS:
            # 对于全流程任务，输出在视频同目录下
            output_dir = file_dir
        else:
            # 其他任务输出在文件同目录下
            output_dir = file_dir

        open_folder(output_dir)

    def _find_row(self, file_path: str) -> int:
        for row in range(self.task_table.rowCount()):
            item = self.task_table.item(row, 0)
            if item is not None and item.toolTip() == file_path:
                return row
        return -1

    def update_task_progress(self, file_path: str, progress: int, status: str):
        row = self._find_row(file_path)
        if row < 0:
            return
        # 更新进度条
        progress_bar = self.task_table.cellWidget(row, 1)
        if progress_bar is not None:
            progress_bar.setValue(progress)
        status_item = self.task_table.item(row, 2)
        if status_item is not None:
            status_item.setText(status)
            # r13：报错后自动重试期间行仍属“处理中”，恢复蓝色；提示文案带重试次数与错误
            if str(status).startswith("正在重试") or str(status).startswith("出错，"):
                status_item.setForeground(QColor("#0078D4"))
                status_item.setToolTip(status)
            elif str(status) == str(BatchTaskStatus.RUNNING):
                # r18：新派发的任务恢复默认文字颜色（之前可能被置为暂停的橙色/取消的灰色）
                # 不覆盖 qfluentwidgets 主题颜色时用 palette 的 Text 色
                try:
                    status_item.setForeground(QColor("#000000") if self.palette().window().color().lightness() > 128 else QColor("#E6E6E6"))
                except Exception:  # noqa: BLE001
                    pass
                status_item.setToolTip("")

    def on_task_error(self, file_path: str, error: str):
        row = self._find_row(file_path)
        if row < 0:
            return
        status_item = self.task_table.item(row, 2)
        status_item.setText(str(BatchTaskStatus.FAILED))
        status_item.setToolTip(error)
        status_item.setForeground(QColor("#C42B1C"))
        # 失败不能继续显示满进度条（完整流程可能停在中间进度）
        progress_bar = self.task_table.cellWidget(row, 1)
        if progress_bar is not None and progress_bar.value() >= 100:
            progress_bar.setValue(0)

    def on_task_completed(self, file_path: str):
        row = self._find_row(file_path)
        if row < 0:
            return
        status_item = self.task_table.item(row, 2)
        status_item.setText(str(BatchTaskStatus.COMPLETED))
        status_item.setForeground(QColor("#13A10E"))
        # r13：重试后最终成功 → 清掉之前失败/重试的提示
        status_item.setToolTip("")
        progress_bar = self.task_table.cellWidget(row, 1)
        if progress_bar is not None:
            progress_bar.setValue(100)
        self._refresh_pause_ui()

    def on_task_cancelled(self, file_path: str):
        row = self._find_row(file_path)
        if row < 0:
            return
        status_item = self.task_table.item(row, 2)
        status_item.setText(str(BatchTaskStatus.CANCELLED))
        status_item.setForeground(Qt.gray)  # type: ignore
        progress_bar = self.task_table.cellWidget(row, 1)
        if progress_bar is not None:
            progress_bar.setValue(0)
        self._refresh_pause_ui()

    def on_task_paused(self, file_path: str):
        """r18：某个任务被暂停 —— 状态列显示「已暂停」，进度条保留暂停时的进度。"""
        row = self._find_row(file_path)
        if row < 0:
            return
        status_item = self.task_table.item(row, 2)
        if status_item is not None:
            status_item.setText(str(BatchTaskStatus.PAUSED))
            status_item.setForeground(QColor("#9A6700"))
            status_item.setToolTip(self.tr("已暂停：点击「开始处理」恢复后，该任务会重新排队并从头处理"))
        self._refresh_pause_ui()

    def on_pause_changed(self, paused: bool):
        """调度器暂停状态变化（pause_all / resume_all 发出）。"""
        self._paused = bool(paused)
        self._refresh_pause_ui()

    # ------------------------------------------------------------------ r18：暂停 / 恢复
    def is_pause_enabled(self) -> bool:
        """「暂停处理」按钮当前是否可用。子类（自动批量处理页）在自动开始开启时覆盖为不可用。"""
        return True

    def any_active_tasks(self) -> bool:
        """是否还有可被暂停的任务（运行中/等待中/已暂停）。"""
        for row in range(self.task_table.rowCount()):
            item = self.task_table.item(row, 2)
            if item is None:
                continue
            if item.text() in (
                str(BatchTaskStatus.RUNNING),
                str(BatchTaskStatus.WAITING),
                str(BatchTaskStatus.PAUSED),
                self.tr("暂停中…"),
            ):
                return True
        try:
            return bool(self.batch_thread.is_paused)
        except Exception:  # noqa: BLE001
            return False

    def _refresh_pause_ui(self) -> None:
        btn = getattr(self, "pause_btn", None)
        if btn is None:
            return
        try:
            enabled = self.is_pause_enabled()
            btn.setEnabled(enabled)
            paused = bool(getattr(self, "_paused", False))
            if paused:
                btn.setText(self.tr("已暂停"))
                btn.setToolTip(self.tr("任务已暂停。点击「开始处理」继续处理（会从暂停处重新排队）"))
            else:
                btn.setText(self.tr("暂停处理"))
                if not enabled:
                    btn.setToolTip(str(self._pause_disabled_reason()))
                else:
                    btn.setToolTip(
                        self.tr("暂停当前所有正在批量处理的任务：正在跑的任务在最近的检查点停下，等待中的任务保持排队；再次点击「开始处理」可继续")
                    )
            start_btn = getattr(self, "start_all_btn", None)
            if start_btn is not None:
                start_btn.setText(self.tr("继续处理") if paused else self.tr("开始处理"))
        except Exception:  # noqa: BLE001
            pass
        hook = getattr(self, "_after_pause_ui_refresh", None)
        if callable(hook):
            try:
                hook()
            except Exception:  # noqa: BLE001
                pass

    def _pause_disabled_reason(self) -> str:
        return self.tr("当前没有需要暂停的说明")

    def toggle_pause(self) -> None:
        """「暂停处理」按钮：暂停 → 全部停下并标记为已暂停；再次点击（或点「继续处理」）→ 恢复。"""
        if self._paused:
            self.resume_processing()
        else:
            self.pause_processing()

    def pause_processing(self) -> bool:
        """暂停当前页面的所有批量任务。返回是否执行了暂停。

        * 「暂停处理」不可用时（如自动批量处理页开启了自动开始）不做任何事；
        * 没有运行中/等待中的任务时提示并返回 False；
        * 暂停不是取消：任务不丢、不写失败/处理记录，恢复后继续。
        """
        if not self.is_pause_enabled():
            return False
        active = self._count_active_tasks()
        if active == 0 and not self.batch_thread.is_paused:
            self._show_pause_info(self.tr("没有可暂停的任务"), self.tr("当前没有正在处理或等待中的任务"))
            return False
        self._set_paused_local(True)
        try:
            self.batch_thread.pause_all()
        except Exception:  # noqa: BLE001
            self._set_paused_local(False)
            raise
        return True

    def resume_processing(self) -> bool:
        """恢复被暂停的任务：已暂停的任务重新排队，等待中的任务继续按并发上限派发。"""
        if not self.batch_thread.is_paused and not self._paused:
            return False
        self._set_paused_local(False)
        try:
            requeued = self.batch_thread.resume_all()
        except Exception:  # noqa: BLE001
            self._set_paused_local(True)
            raise
        extra = self._resume_waiting_rows()
        self._show_pause_info(
            self.tr("继续处理"),
            self.tr(f"已恢复处理：{requeued} 个被暂停的任务重新排队，{extra} 个等待中的任务开始处理"),
        )
        return True

    def _resume_waiting_rows(self) -> int:
        """恢复时把表里仍是「等待中」但还没交给调度器的行一并入队（相当于补点一次开始）。"""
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

    def _set_paused_local(self, paused: bool) -> None:
        self._paused = bool(paused)
        if not paused:
            # 恢复：把表里所有「已暂停」行改回「等待中」，与调度器重新入队对应
            for row in range(self.task_table.rowCount()):
                item = self.task_table.item(row, 2)
                if item is not None and item.text() == str(BatchTaskStatus.PAUSED):
                    item.setText(str(BatchTaskStatus.WAITING))
                    item.setForeground(Qt.gray)  # type: ignore
                    progress_bar = self.task_table.cellWidget(row, 1)
                    if progress_bar is not None:
                        progress_bar.setValue(0)
        else:
            # 暂停：尚在「等待中」的任务保持等待中（不再派发）；「处理中」的行稍后由 task_paused 信号改为已暂停
            pass
        self._refresh_pause_ui()

    def _count_active_tasks(self) -> int:
        n = 0
        for row in range(self.task_table.rowCount()):
            item = self.task_table.item(row, 2)
            if item is not None and item.text() in (str(BatchTaskStatus.RUNNING), str(BatchTaskStatus.WAITING)):
                n += 1
        try:
            n_sched = sum(
                1
                for t in self.batch_thread.current_tasks.values()
                if t.status in (BatchTaskStatus.RUNNING, BatchTaskStatus.WAITING)
            )
            n = max(n, n_sched)
        except Exception:  # noqa: BLE001
            pass
        return n

    def _show_pause_info(self, title: str, content: str) -> None:
        try:
            InfoBar.success(
                title=title,
                content=content,
                duration=INFOBAR_DURATION_SUCCESS,
                position=InfoBarPosition.TOP,
                parent=self,
            )
        except Exception:  # noqa: BLE001
            pass

    def on_concurrency_changed(self, value: int):
        # 并发数改了：只是显示一个轻提示（不打断正在跑的任务）
        if value > 1 and self.batch_thread.isRunning():
            InfoBar.info(
                title=self.tr("并发数已调整"),
                content=self.tr(f"同时运行的任务数：{value}（已在运行的任务不受影响）"),
                duration=INFOBAR_DURATION_INFO,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self,
            )

    def start_all_tasks(self):
        # r18：暂停状态下点「开始处理」= 恢复 （子类自动批量处理页有自己的实现，同样遵守）
        if self._paused:
            self.resume_processing()
            return
        # 检查是否有任务
        if self.task_table.rowCount() == 0:
            InfoBar.warning(
                title="无任务",
                content="请先添加需要处理的文件",
                duration=INFOBAR_DURATION_WARNING,
                position=InfoBarPosition.TOP,
                parent=self,
            )
            return

        # 检查是否有等待处理的任务
        waiting_tasks = 0
        for row in range(self.task_table.rowCount()):
            if self.task_table.item(row, 2).text() == str(BatchTaskStatus.WAITING):
                waiting_tasks += 1

        if waiting_tasks == 0:
            InfoBar.warning(
                title="无待处理任务",
                content="所有任务已经在处理或已完成",
                duration=INFOBAR_DURATION_WARNING,
                position=InfoBarPosition.TOP,
                parent=self,
            )
            return

        # 显示开始处理的提示
        # 开始处理任务前按设置刷新并发数（设置 → LLM 配置 → 批量处理并发数）
        concurrency = 1
        try:
            from videocaptioner.ui.common.config import cfg
            from videocaptioner.ui.thread.batch_process_thread import clamp_concurrency

            concurrency = clamp_concurrency(cfg.batch_max_concurrent.value)
            self.batch_thread.set_max_concurrent_tasks(concurrency)
        except Exception:
            pass
        InfoBar.success(
            title=self.tr("开始处理"),
            content=self.tr(f"开始处理 {waiting_tasks} 个任务（同时最多 {concurrency} 个）"),
            duration=INFOBAR_DURATION_SUCCESS,
            position=InfoBarPosition.TOP,
            parent=self,
        )
        # 开始处理任务
        for row in range(self.task_table.rowCount()):
            file_path = self.task_table.item(row, 0).toolTip()
            status = self.task_table.item(row, 2).text()
            if status == str(BatchTaskStatus.WAITING):
                task_type = BatchTaskType(self.task_type_combo.currentText())
                batch_task = BatchTask(file_path, task_type)
                self.batch_thread.add_task(batch_task)
        self._refresh_pause_ui()

    def start_task(self, file_path: str):
        # 显示开始处理的提示
        file_name = os.path.basename(file_path)
        InfoBar.success(
            title=self.tr("开始处理"),
            content=f"开始处理文件：{file_name}",
            duration=INFOBAR_DURATION_SUCCESS,
            position=InfoBarPosition.TOP,
            parent=self,
        )

        # 创建并添加单个任务（仅当该行仍是等待中，避免对已完成/运行中的任务重复入队）
        row = self._find_row(file_path)
        if row >= 0 and self.task_table.item(row, 2).text() != str(BatchTaskStatus.WAITING):
            return
        task_type = BatchTaskType(self.task_type_combo.currentText())
        batch_task = BatchTask(file_path, task_type)
        self.batch_thread.add_task(batch_task)

    def cancel_task(self, file_path: str):
        """取消单个任务：只停这一个，不影响其它任务。

        * 排队中（等待中）：立刻标记为已取消并从队列移除；
        * 运行中：发协作取消信号，工作线程在下一个检查点自行退出后状态变为「已取消」；
          期间状态栏显示「取消中…」，不会立刻把行删掉（避免信号迟到造成错位）。
        """
        row = self._find_row(file_path)
        if row < 0:
            self.batch_thread.stop_task(file_path)
            return
        status_item = self.task_table.item(row, 2)
        if status_item.text() == str(BatchTaskStatus.CANCELLED):
            return
        if status_item.text() == str(BatchTaskStatus.RUNNING):
            status_item.setText(self.tr("取消中…"))
        self.batch_thread.stop_task(file_path)

    def clear_tasks(self):
        self.batch_thread.stop_all()
        self.task_table.setRowCount(0)
        # r18：清空列表后暂停状态一并解除
        self._paused = False
        self._refresh_pause_ui()

    def on_task_type_changed(self, task_type: str):
        # 显示任务类型说明
        description = self.task_type_descriptions.get(task_type, "")
        if description:
            InfoBar.info(
                title=task_type,
                content=description,
                duration=INFOBAR_DURATION_INFO,
                position=InfoBarPosition.BOTTOM,
                parent=self,
            )
        # 清空当前任务列表
        self.clear_tasks()

    def closeEvent(self, event):
        self.batch_thread.stop_all()
        super().closeEvent(event)

    def on_table_double_clicked(self, index):
        """处理表格双击事件"""
        row = index.row()
        file_path = self.task_table.item(row, 0).toolTip()
        self.open_output_folder(file_path)
