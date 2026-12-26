import os
from typing import List, Optional, Set

from PyQt5.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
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
    CheckBox,
    ComboBox,
    DropDownPushButton,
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
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.core.utils.platform_utils import open_folder
from videocaptioner.ui.thread.batch_process_thread import (
    BatchProcessThread,
    BatchTask,
)

logger = setup_logger("batch_process_interface")


class _TaskSelectionHeader(QHeaderView):
    """r19：任务表的行头 —— 把开头的纯序号换成「复选框 + 序号」。

    * 每一行：左边一个方形复选框（选中 = 主题色实心 + 白色对勾），右边是灰色序号（随删行自动重排，
      这里只按当前可视行号绘制，不保存到 QTableWidgetItem 的文本里，所以永远不会错位/残留旧号）；
    * 全选 / 取消全选由顶部控制行的「全选」复选框和「批量操作」菜单里的「全选」负责
      （行头视口从第一行开始，没有「表头格」可以安全放全选框；放在顶部控制行与表格左上方对齐可见）。

    说明：qfluentwidgets 的 TableBase 原先把 verticalHeader().sectionClicked 接到 selectRow，
    这里在自身 mousePressEvent 中自己处理点击并 accept 掉事件，不再触发默认的整行高亮选中；
    右键菜单 / 双击打开输出文件夹等原有交互不变。
    """

    # 注意：不能叫 selectionChanged —— QHeaderView 自带同名原生 Qt 信号，覆盖它会在 setVerticalHeader 时崩溃
    checkedRowsChanged = pyqtSignal()  # 任意勾选状态变化（含全选/反选/清空）

    CHECK_SIZE = 16
    CHECK_GAP = 4
    MIN_WIDTH = 54

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(Qt.Vertical, parent)
        self._checked: Set[int] = set()
        self._hover_row: int = -1
        self._in_layout_hack = False
        self.setSectionsClickable(True)
        self.setHighlightSections(False)
        self.setMouseTracking(True)
        self.setDefaultAlignment(Qt.AlignCenter)  # type: ignore
        self.setMinimumSectionSize(40)
        self.setDefaultSectionSize(40)
        self.setStyleSheet("QHeaderView { background: transparent; border: none; }")
        self.viewport().setMouseTracking(True)
        self.viewport().installEventFilter(self)
        self.sectionResized.connect(lambda *_: self._sync_offset())
        self.sectionCountChanged.connect(lambda *_: self._sync_offset())

    # ------------------------------------------------------------------ 宽度：始终够放下 复选框 + 两位数序号
    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        width = max(hint.width(), self._desired_width())
        return QSize(width, hint.height())

    def _desired_width(self) -> int:
        return max(self.MIN_WIDTH, self.CHECK_SIZE + self.CHECK_GAP + self._number_text_width() + 16)

    def _number_text_width(self) -> int:
        digits = max(2, len(str(max(1, self.count()))))
        return int(self.fontMetrics().horizontalAdvance("8" * digits))

    def _content_left(self) -> int:
        """把「复选框 + 序号」作为一个整体在表头宽度内居中，保证两位数/三位数不被截断。"""
        content = self.CHECK_SIZE + self.CHECK_GAP + self._number_text_width()
        return max(4, (self.width() - content) // 2)

    def _ensure_width(self) -> None:
        """让固定宽度的竖直表头跟着行数/字体加宽（序号从 9 变 10、到 99 变 100 时不被截断）。"""
        if self._in_layout_hack:
            return
        try:
            want = self._desired_width()
            if self.width() != want:
                self._in_layout_hack = True
                try:
                    self.setFixedWidth(want)
                finally:
                    self._in_layout_hack = False
        except Exception:  # noqa: BLE001
            pass

    def _sync_offset(self) -> None:
        self._ensure_width()

    # ------------------------------------------------------------------ 选择状态（行号集合）
    def checked_rows(self) -> Set[int]:
        return set(self._checked)

    def is_row_checked(self, row: int) -> bool:
        return row in self._checked

    def set_row_checked(self, row: int, checked: bool) -> None:
        if row < 0 or row >= self.count():
            return
        before = set(self._checked)
        if checked:
            self._checked.add(row)
        else:
            self._checked.discard(row)
        if before != self._checked:
            self.viewport().update()
            self.checkedRowsChanged.emit()

    def toggle_row(self, row: int) -> None:
        self.set_row_checked(row, row not in self._checked)

    def set_all_checked(self, checked: bool) -> None:
        before = set(self._checked)
        n = self.count()
        self._checked = set(range(n)) if checked else set()
        if before != self._checked:
            self.viewport().update()
            self.checkedRowsChanged.emit()

    def toggle_all(self) -> None:
        self.set_all_checked(len(self._checked) < self.count())

    def clear_checked(self) -> None:
        if self._checked:
            self._checked.clear()
            self.viewport().update()
            self.checkedRowsChanged.emit()

    def rows_removed(self, first: int, count: int, emit: bool = True) -> None:
        """删除 [first, first+count) 这些行后同步勾选集合（后面的行号前移）。"""
        if count <= 0:
            return
        new: Set[int] = set()
        for r in self._checked:
            if r < first:
                new.add(r)
            elif r >= first + count:
                new.add(r - count)
        changed = new != self._checked
        self._checked = new
        self.viewport().update()
        if changed and emit:
            self.checkedRowsChanged.emit()

    def reset_after_clear(self, emit: bool = True) -> None:
        changed = bool(self._checked)
        self._checked.clear()
        self.viewport().update()
        if changed and emit:
            self.checkedRowsChanged.emit()

    # ------------------------------------------------------------------ 几何
    def _row_check_rect(self, row: int) -> QRect:
        y = self.sectionViewportPosition(row)
        h = self.sectionSize(row)
        x = self._content_left()
        return QRect(x, y + (h - self.CHECK_SIZE) // 2, self.CHECK_SIZE, self.CHECK_SIZE)

    def _row_at(self, pos: QPoint) -> int:
        row = self.logicalIndexAt(QPoint(self.width() // 2, pos.y()))
        return row if row >= 0 else -1

    # ------------------------------------------------------------------ 绘制
    @staticmethod
    def _colors():
        try:
            from qfluentwidgets.common.style_sheet import isDarkTheme, themeColor

            dark = bool(isDarkTheme())
            accent = QColor(themeColor())
        except Exception:  # noqa: BLE001
            dark = True
            accent = QColor("#0E8F6E")
        if dark:
            text = QColor(160, 166, 174)
            border = QColor(255, 255, 255, 150)
            fill = QColor(255, 255, 255, 18)
            hover_bg = QColor(255, 255, 255, 18)
            sep = QColor(255, 255, 255, 22)
        else:
            text = QColor(100, 104, 110)
            border = QColor(0, 0, 0, 140)
            fill = QColor(0, 0, 0, 8)
            hover_bg = QColor(0, 0, 0, 12)
            sep = QColor(0, 0, 0, 24)
        return dark, accent, text, border, fill, hover_bg, sep

    def _draw_box(self, painter: QPainter, rect: QRect, state: int, accent: QColor, border: QColor, fill: QColor, hover: bool = False) -> None:
        """state: 0=未选 1=半选 2=选中"""
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(rect).adjusted(0.8, 0.8, -0.8, -0.8)
        if state == 0:
            pen = QPen(QColor(accent) if hover else border)
            pen.setWidthF(1.6 if hover else 1.3)
            painter.setPen(pen)
            painter.setBrush(QColor(fill) if not hover else QColor(accent.red(), accent.green(), accent.blue(), 38))
            painter.drawRoundedRect(r, 3.5, 3.5)
        else:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(accent))
            painter.drawRoundedRect(r, 3.5, 3.5)
            pen = QPen(QColor("#FFFFFF"))
            pen.setWidthF(1.9)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            painter.setPen(pen)
            cx, cy = rect.center().x() + 0.5, rect.center().y() + 0.5
            if state == 2:
                # 对勾：先短下撇，再长上挑（按 16px 方框的比例）
                s = rect.width() / 16.0
                p1 = (cx - 3.6 * s, cy + 0.2 * s)
                p2 = (cx - 1.0 * s, cy + 2.8 * s)
                p3 = (cx + 3.9 * s, cy - 2.9 * s)
                painter.drawLine(int(round(p1[0])), int(round(p1[1])), int(round(p2[0])), int(round(p2[1])))
                painter.drawLine(int(round(p2[0])), int(round(p2[1])), int(round(p3[0])), int(round(p3[1])))
            else:
                painter.drawLine(int(round(cx - 3.4)), int(round(cy)), int(round(cx + 3.4)), int(round(cy)))
        painter.restore()

    def paintSection(self, painter: QPainter, rect: QRect, logicalIndex: int) -> None:  # noqa: N802
        """完全自绘：背景透明；每行 = 复选框 + 序号。"""
        painter.save()
        dark, accent, text, border, fill, hover_bg, sep = self._colors()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setClipRect(rect)
        painter.fillRect(rect, Qt.transparent)
        # 行分隔线（很淡）
        painter.setPen(QPen(sep, 1))
        painter.drawLine(rect.left() + 4, rect.bottom(), rect.right() - 4, rect.bottom())
        hovered = logicalIndex == self._hover_row
        if hovered:
            painter.setPen(Qt.NoPen)
            painter.setBrush(hover_bg)
            painter.drawRoundedRect(QRectF(rect).adjusted(3, 3, -3, -3), 5, 5)
        box = self._row_check_rect(logicalIndex)
        state = 2 if logicalIndex in self._checked else 0
        self._draw_box(painter, box, state, accent, border, fill, hover=hovered)
        # 序号（灰色小号）
        painter.setPen(QPen(text))
        font = QFont(self.font())
        try:
            font.setPixelSize(12)
        except Exception:  # noqa: BLE001
            font.setPointSize(9)
        painter.setFont(font)
        num_left = box.right() + self.CHECK_GAP + 1
        num_rect = QRect(num_left, rect.top(), max(0, rect.right() - num_left - 2), rect.height())
        painter.drawText(num_rect, int(Qt.AlignLeft | Qt.AlignVCenter), str(logicalIndex + 1))
        painter.restore()

    # ------------------------------------------------------------------ 鼠标
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        try:
            if obj is self.viewport():
                et = event.type()
                if et == QEvent.MouseMove:
                    self._update_hover(event.pos())
                elif et == QEvent.Leave:
                    if self._hover_row != -1:
                        self._hover_row = -1
                        self.viewport().update()
                elif et == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                    self._handle_press(event.pos())
                    return True
                elif et == QEvent.MouseButtonPress and event.button() == Qt.RightButton:
                    # 右键：让外层表格弹出菜单（行头区域不算表格列，但保留原有右键菜单语义）
                    return False
        except Exception:  # noqa: BLE001
            return False
        return super().eventFilter(obj, event)

    def _update_hover(self, pos: QPoint) -> None:
        row = self._row_at(pos)
        if row != self._hover_row:
            self._hover_row = row
            self.setCursor(Qt.PointingHandCursor if row >= 0 else Qt.ArrowCursor)  # type: ignore
            self.viewport().update()

    def _handle_press(self, pos: QPoint) -> None:
        if self.count() == 0:
            return
        row = self._row_at(pos)
        if row >= 0:
            self.toggle_row(row)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._handle_press(event.pos())
            event.accept()
            return
        super().mousePressEvent(event)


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

        # r19：批量操作（对行头复选框勾选的任务生效：开始 / 取消 / 删除 / 清除记录）
        self.batch_btn = DropDownPushButton(self.tr("批量操作"), self, FIF.MENU)
        self.batch_btn.setObjectName("batchActionsButton")
        self.batch_btn.setToolTip(
            self.tr("先在任务表最左边勾选要处理的任务（可勾选顶部的「全选」或菜单里的「全选」），再在这里对所选任务执行开始、取消、删除或清除记录")
        )
        self.batch_menu = RoundMenu(parent=self)
        self.select_all_action = Action(FIF.CHECKBOX, self.tr("全选"))
        self.select_all_action.triggered.connect(lambda *_: self.toggle_select_all())
        self.batch_menu.addAction(self.select_all_action)
        self.batch_menu.addSeparator()
        self.start_selected_action = Action(FIF.PLAY, self.tr("开始所选"))
        self.start_selected_action.triggered.connect(lambda *_: self.start_selected_tasks())
        self.batch_menu.addAction(self.start_selected_action)
        self.cancel_selected_action = Action(FIF.CANCEL, self.tr("取消所选"))
        self.cancel_selected_action.triggered.connect(lambda *_: self.cancel_selected_tasks())
        self.batch_menu.addAction(self.cancel_selected_action)
        self.remove_selected_action = Action(FIF.DELETE, self.tr("删除所选（移出列表）"))
        self.remove_selected_action.triggered.connect(lambda *_: self.remove_selected_tasks())
        self.batch_menu.addAction(self.remove_selected_action)
        self.clear_records_selected_action = Action(FIF.BROOM, self.tr("清除所选记录"))
        self.clear_records_selected_action.triggered.connect(lambda *_: self.clear_selected_records())
        self.batch_menu.addAction(self.clear_records_selected_action)
        self.restore_ignored_action = Action(FIF.SYNC, self.tr("恢复已忽略的文件"))
        self.restore_ignored_action.triggered.connect(lambda *_: self.restore_ignored_files())
        self.restore_ignored_action.setVisible(False)
        self.batch_menu.addAction(self.restore_ignored_action)
        self.batch_btn.setMenu(self.batch_menu)
        # r19：顶部「全选」复选框（三态：未选 / 部分选中 / 全选）；与行头复选框及菜单里的全选保持同步
        self.select_all_checkbox = CheckBox(self.tr("全选"))
        self.select_all_checkbox.setObjectName("batchSelectAllCheckBox")
        self.select_all_checkbox.setTristate(True)
        self.select_all_checkbox.setCheckState(Qt.Unchecked)
        self.select_all_checkbox.setToolTip(self.tr("勾选 / 取消勾选列表里的全部任务（等价于「批量操作 → 全选」）"))
        self.select_all_checkbox.clicked.connect(lambda *_: self.toggle_select_all())

        # 添加到顶部布局
        top_layout.addWidget(self.task_type_combo)
        top_layout.addWidget(self.add_file_btn)
        top_layout.addWidget(self.clear_btn)
        top_layout.addWidget(self.batch_btn)
        top_layout.addWidget(self.select_all_checkbox)

        top_layout.addStretch()
        top_layout.addWidget(self.pause_btn)
        top_layout.addWidget(self.start_all_btn)

        # 创建任务表格
        self.task_table = TableWidget()
        self.task_table.setColumnCount(3)
        self.task_table.setHorizontalHeaderLabels(["文件名", "进度", "状态"])
        # r19：行头换成「复选框 + 序号」的自绘表头（全选在顶部「全选」复选框 / 批量操作菜单）
        self._selection_header = _TaskSelectionHeader(self.task_table)
        self.task_table.setVerticalHeader(self._selection_header)
        self._selection_header.checkedRowsChanged.connect(self._refresh_batch_ui)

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
        # r19：批量操作按钮的可用状态 / 文案
        self._refresh_batch_ui()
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
        # r22：处理状态变化（有任务在跑 ⇄ 空闲/已暂停）→ 通知托盘菜单「开始/暂停」
        try:
            self.batch_thread.processing_active.connect(self.on_processing_active_changed)
        except Exception:  # noqa: BLE001 - 极简替身线程没有该信号时忽略
            logger.debug("批量线程没有 processing_active 信号，跳过连接", exc_info=True)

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
        try:
            self._selection_header._ensure_width()
        except Exception:  # noqa: BLE001
            pass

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
        self._refresh_batch_ui()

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
            changed = status_item.text() != str(status)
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
            if changed:
                self._refresh_batch_ui()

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
        self._refresh_batch_ui()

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
        self._refresh_batch_ui()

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

    # ------------------------------------------------------------------ r22：托盘「开始 / 暂停」支持

    def on_processing_active_changed(self, active: bool):
        """调度器报告「有任务真的在跑 / 已停下」。刷新本页按钮文字并通知主窗口更新托盘菜单。"""
        self._refresh_pause_ui()
        hook = getattr(self, "_after_processing_active_changed", None)
        if callable(hook):
            try:
                hook(bool(active))
            except Exception:  # noqa: BLE001
                logger.exception("处理状态变化回调失败")

    def tray_toggle_supported(self) -> bool:
        """r22：本页能否被托盘菜单「开始 / 暂停」驱动（默认可以；子类可按需限制）。"""
        return True

    def tray_toggle(self) -> str:
        """r22：托盘菜单「开始 / 暂停」点击时对批量处理页执行的操作。

        * 有任务在跑 → 暂停（等同页面「暂停处理」；正在跑的任务在最近检查点停下，等待中的保持排队）；
        * 没有任务在跑但还有等待中/已暂停的任务 → 开始 / 继续处理（等同页面「开始处理/继续处理」）。
        返回实际结果：``"paused"`` / ``"started"`` / ``"disabled"`` / ``"none"``（没有可做的事）。
        """
        try:
            if not self.tray_toggle_supported():
                return "disabled"
            if self.batch_thread.has_active_work():
                return "paused" if self.pause_processing() else "none"
            waiting = 0
            for row in range(self.task_table.rowCount()):
                item = self.task_table.item(row, 2)
                if item is not None and item.text() in (
                    str(BatchTaskStatus.WAITING),
                    str(BatchTaskStatus.PAUSED),
                ):
                    waiting += 1
            if waiting == 0:
                # 没有等待中/已暂停的任务：让页面给出原有提示（无任务/无待处理任务），不静默无反应
                self.start_all_tasks()
                return "none"
            self.start_all_tasks()
            return "started"
        except Exception:  # noqa: BLE001 - 托盘点击不能把主程序带崩
            logger.exception("托盘「开始/暂停」执行失败")
            return "none"

    def pending_tray_items(self) -> tuple:
        """r22：本页还没处理完的任务 (file_path, 是否处理中/已暂停/等待中)。供退出更新前保存恢复清单。"""
        items = []
        for row in range(self.task_table.rowCount()):
            name_item = self.task_table.item(row, 0)
            status_item = self.task_table.item(row, 2)
            if name_item is None or status_item is None:
                continue
            text = status_item.text()
            if text in (
                str(BatchTaskStatus.WAITING),
                str(BatchTaskStatus.PAUSED),
                str(BatchTaskStatus.RUNNING),
            ) or text not in (
                str(BatchTaskStatus.COMPLETED),
                str(BatchTaskStatus.FAILED),
                str(BatchTaskStatus.CANCELLED),
            ):
                items.append(name_item.toolTip())
        return tuple(items)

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
        try:
            self._refresh_batch_ui()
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

    def _show_warning(self, title: str, content: str) -> None:
        try:
            InfoBar.warning(
                title=title,
                content=content,
                duration=INFOBAR_DURATION_WARNING,
                position=InfoBarPosition.TOP,
                parent=self,
            )
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== r19：勾选 + 批量操作
    #
    # 行头复选框（_TaskSelectionHeader）维护「被勾选的行号集合」；这里负责根据勾选执行
    # 开始所选 / 取消所选 / 删除所选（移出列表）/ 清除所选记录 / 全选（取消全选）。
    # 所有操作都只作用于被勾选的行，其它任务不受影响。

    def checked_rows(self) -> List[int]:
        """当前被勾选的行号（升序，只含仍存在的行）。"""
        header = getattr(self, "_selection_header", None)
        if header is None:
            return []
        n = self.task_table.rowCount()
        return sorted(r for r in header.checked_rows() if 0 <= r < n)

    def checked_file_paths(self) -> List[str]:
        """当前被勾选的任务文件路径（按表格顺序）。"""
        paths: List[str] = []
        for row in self.checked_rows():
            item = self.task_table.item(row, 0)
            if item is not None:
                paths.append(item.toolTip())
        return paths

    def set_row_checked(self, row: int, checked: bool) -> None:
        header = getattr(self, "_selection_header", None)
        if header is not None:
            header.set_row_checked(row, bool(checked))

    def set_all_rows_checked(self, checked: bool = True) -> None:
        header = getattr(self, "_selection_header", None)
        if header is not None:
            header.set_all_checked(bool(checked))

    def clear_checked_rows(self) -> None:
        header = getattr(self, "_selection_header", None)
        if header is not None:
            header.clear_checked()

    def toggle_select_all(self) -> None:
        """全选 / 取消全选（与顶部「全选」复选框等价）。"""
        header = getattr(self, "_selection_header", None)
        if header is None:
            return
        header.toggle_all()
        self._refresh_batch_ui()

    def _status_text(self, row: int) -> str:
        item = self.task_table.item(row, 2)
        return item.text() if item is not None else ""

    def _row_kind(self, row: int) -> str:
        """把状态列文字归类：wait / paused / active / cancelling / done。

        已知的终态只有 已完成 / 失败 / 已取消；其余不认识的状态文字（例如工作线程上报的中间进度文案）
        一律按「处理中」对待，这样取消/删除所选不会漏掉正在跑的任务。
        """
        status = self._status_text(row)
        if status == str(BatchTaskStatus.WAITING):
            return "wait"
        if status == str(BatchTaskStatus.PAUSED):
            return "paused"
        if status == self.tr("取消中…"):
            return "cancelling"
        if status in (
            str(BatchTaskStatus.COMPLETED),
            str(BatchTaskStatus.FAILED),
            str(BatchTaskStatus.CANCELLED),
        ):
            return "done"
        return "active"

    @staticmethod
    def _task_type_from_text(text: str) -> BatchTaskType:
        try:
            return BatchTaskType(text)
        except ValueError:
            return BatchTaskType.FULL_PROCESS

    def _remove_row(self, row: int) -> None:
        """删除一行并同步勾选集合（后面的行号前移、勾选跟着走）。"""
        if row < 0 or row >= self.task_table.rowCount():
            return
        header = getattr(self, "_selection_header", None)
        if header is not None:
            try:
                header.rows_removed(row, 1, emit=False)
            except Exception:  # noqa: BLE001
                pass
        self.task_table.removeRow(row)

    def _after_batch_action(self) -> None:
        """批量操作后的收尾（子类覆盖：刷新统计等）。"""
        self._refresh_batch_ui()
        hook = getattr(self, "_after_selection_action", None)
        if callable(hook):
            try:
                hook()
            except Exception:  # noqa: BLE001
                pass

    def _refresh_batch_ui(self, *_args) -> None:
        """按当前勾选情况刷新「批量操作」按钮 / 菜单项可用状态与文案。"""
        header = getattr(self, "_selection_header", None)
        btn = getattr(self, "batch_btn", None)
        if header is None or btn is None:
            return
        try:
            rows = self.checked_rows()
            n = len(rows)
            total = self.task_table.rowCount()
            # r20：按钮文字固定为「批量操作」（已选数量只放在 tooltip 里），
            # 否则文字变长会把右侧的「全选」等控件往后推，布局随勾选数抖动。
            btn.setText(self.tr("批量操作"))
            if n == 0:
                tip = self.tr("先在任务表最左边勾选要处理的任务（可勾选顶部的「全选」或菜单里的「全选」），再在这里对所选任务执行开始、取消、删除或清除记录")
            else:
                tip = self.tr(f"已勾选 {n} 个任务：可只对这些任务执行开始、取消、删除（移出列表）或清除记录")
            btn.setToolTip(tip)
            kinds = [self._row_kind(r) for r in rows]
            can_start = any(k in ("wait", "paused") for k in kinds)
            can_cancel = any(k in ("wait", "paused", "active") for k in kinds)
            self.start_selected_action.setEnabled(n > 0 and can_start)
            self.cancel_selected_action.setEnabled(n > 0 and can_cancel)
            self.remove_selected_action.setEnabled(n > 0)
            self.clear_records_selected_action.setEnabled(n > 0)
            self.select_all_action.setText(self.tr("取消全选") if (total > 0 and n >= total) else self.tr("全选"))
            checkbox = getattr(self, "select_all_checkbox", None)
            if checkbox is not None:
                checkbox.setEnabled(total > 0)
                checkbox.blockSignals(True)
                try:
                    if total == 0 or n == 0:
                        checkbox.setCheckState(Qt.Unchecked)
                    elif n >= total:
                        checkbox.setCheckState(Qt.Checked)
                    else:
                        checkbox.setCheckState(Qt.PartiallyChecked)
                finally:
                    checkbox.blockSignals(False)
            hidden = self._ignored_count()
            self.restore_ignored_action.setVisible(hidden > 0)
            self.restore_ignored_action.setEnabled(hidden > 0)
            if hidden > 0:
                self.restore_ignored_action.setText(self.tr(f"恢复已忽略的文件（{hidden} 个）"))
        except Exception:  # noqa: BLE001
            pass

    def _ignored_count(self) -> int:
        """自动批量处理页：被「删除所选」移出列表、之后不再自动加回的文件数（普通批量页为 0）。"""
        return 0

    def start_selected_tasks(self) -> int:
        """开始所选：只把勾选中仍处于「等待中 / 已暂停」的任务交给调度器。返回入队数量。"""
        rows = self.checked_rows()
        if not rows:
            self._show_warning(self.tr("未选择任务"), self.tr("请先在任务表最左边勾选要开始的任务"))
            return 0
        if getattr(self, "_paused", False) or self.batch_thread.is_paused:
            self._show_warning(
                self.tr("当前处于暂停状态"),
                self.tr("请先点击「继续处理」恢复，再开始所选任务（暂停期间不会派发任何任务）"),
            )
            return 0
        task_type = self._task_type_from_text(self.task_type_combo.currentText())
        started = 0
        for row in rows:
            if row >= self.task_table.rowCount():
                continue
            name_item = self.task_table.item(row, 0)
            if name_item is None:
                continue
            kind = self._row_kind(row)
            if kind not in ("wait", "paused"):
                continue
            file_path = name_item.toolTip()
            existing = self.batch_thread.current_tasks.get(file_path)
            if kind == "paused":
                # 已暂停：交给调度器把原任务对象重新放回等待队列（不触发取消/失败信号）
                task = self.batch_thread.current_tasks.get(file_path)
                requeued = False
                if task is not None and task.status == BatchTaskStatus.PAUSED:
                    try:
                        self.batch_thread._requeue_paused_task(task)
                        self.batch_thread._ensure_started()
                        requeued = True
                    except Exception:  # noqa: BLE001
                        logger.exception("重新排队已暂停任务失败：%s", file_path)
                if not requeued:
                    self.batch_thread.add_task(BatchTask(file_path, task_type))
                status_item = self.task_table.item(row, 2)
                if status_item is not None:
                    status_item.setText(str(BatchTaskStatus.WAITING))
                    status_item.setForeground(Qt.gray)  # type: ignore
                    status_item.setToolTip("")
                bar = self.task_table.cellWidget(row, 1)
                if bar is not None:
                    bar.setValue(0)
                started += 1
                continue
            if existing is not None and existing.status in (BatchTaskStatus.WAITING, BatchTaskStatus.RUNNING):
                continue  # 已在调度器队列里：不重复入队
            self.batch_thread.add_task(BatchTask(file_path, task_type))
            started += 1
        if started:
            self._show_pause_info(self.tr("开始所选"), self.tr(f"已开始处理所选中的 {started} 个任务（其它任务不受影响）"))
        else:
            self._show_warning(
                self.tr("没有可开始的任务"),
                self.tr("所选任务中没有「等待中」或「已暂停」的任务（处理中/已完成/失败/已取消的任务不能重复开始）"),
            )
        self._after_batch_action()
        return started

    def cancel_selected_tasks(self) -> int:
        """取消所选：只取消勾选中等待中 / 处理中 / 已暂停的任务（已完成等不受影响）。返回处理数量。"""
        rows = self.checked_rows()
        if not rows:
            self._show_warning(self.tr("未选择任务"), self.tr("请先在任务表最左边勾选要取消的任务"))
            return 0
        targets = []
        for row in rows:
            if row >= self.task_table.rowCount():
                continue
            item = self.task_table.item(row, 0)
            if item is None:
                continue
            if self._row_kind(row) in ("wait", "paused", "active"):
                targets.append(item.toolTip())
        for file_path in targets:
            self.cancel_task(file_path)
        if targets:
            self._show_pause_info(self.tr("取消所选"), self.tr(f"已对所选中的 {len(targets)} 个任务发出取消（运行中的会在下一个检查点停下）"))
        else:
            self._show_warning(
                self.tr("没有可取消的任务"),
                self.tr("所选任务中没有「等待中 / 处理中 / 已暂停」的任务"),
            )
        self._after_batch_action()
        return len(targets)

    def remove_selected_tasks(self) -> int:
        """删除所选（移出列表）：把勾选的行从任务表移除；仍在运行/排队的先取消再移除。

        只改任务列表，不删除磁盘上的任何文件、也不清除已处理记录（清除记录是另一个操作）。
        自动批量处理页会把移出的文件记为「已忽略」，之后定时扫描不会自动把它们加回来，
        可用「恢复已忽略的文件」恢复（见子类实现）。
        """
        rows = self.checked_rows()
        if not rows:
            self._show_warning(self.tr("未选择任务"), self.tr("请先在任务表最左边勾选要删除的任务"))
            return 0
        paths: List[str] = []
        cancelled = 0
        for row in rows:
            if row >= self.task_table.rowCount():
                continue
            item = self.task_table.item(row, 0)
            if item is None:
                continue
            path = item.toolTip()
            kind = self._row_kind(row)
            if kind in ("wait", "paused", "active", "cancelling"):
                try:
                    if kind != "cancelling":
                        self.batch_thread.stop_task(path)
                    cancelled += 1
                except Exception:  # noqa: BLE001
                    logger.exception("删除所选时停止任务失败：%s", path)
            paths.append(path)
        # 从下往上删行（行号不会互相影响；_remove_row 负责把勾选的后续行号前移）
        for row in sorted(rows, reverse=True):
            self._remove_row(row)
        try:
            self._on_rows_removed_manually(paths)
        except Exception:  # noqa: BLE001
            logger.exception("记录手动移除的任务失败")
        self._after_batch_action()
        msg = f"已从列表移除所选的 {len(paths)} 个任务（磁盘上的文件不受影响）"
        if cancelled:
            msg += f"；其中 {cancelled} 个未完成任务已同时取消"
        self._show_pause_info(self.tr("删除所选"), self.tr(msg))
        return len(paths)

    def _on_rows_removed_manually(self, paths: List[str]) -> None:
        """子类钩子：自动批量处理页把手动移出的文件记入忽略列表，避免下一次定时扫描又加回来。"""

    def _reset_completed_rows(self, rows: Optional[List[int]] = None) -> int:
        """把已完成的行重置为等待中（清除处理记录后让它们可重新开始）。返回重置数量。"""
        if rows is None:
            rows = list(range(self.task_table.rowCount()))
        reset = 0
        for row in rows:
            if row < 0 or row >= self.task_table.rowCount():
                continue
            status_item = self.task_table.item(row, 2)
            if status_item is None or status_item.text() != str(BatchTaskStatus.COMPLETED):
                continue
            status_item.setText(str(BatchTaskStatus.WAITING))
            status_item.setForeground(Qt.gray)  # type: ignore
            status_item.setToolTip(self.tr("处理记录已清除：等待重新处理"))
            bar = self.task_table.cellWidget(row, 1)
            if bar is not None:
                bar.setValue(0)
            reset += 1
        return reset

    def clear_selected_records(self) -> int:
        """清除所选记录：只删除勾选任务的「已处理记录」，并把它们重置为等待中以便重新处理。

        * 只影响被勾选的文件；其它文件的记录不变；
        * 不会删除磁盘上的视频或已生成的【旧日】成片；
        * 清除后扫描不再因为「旁边已有旧成片」而把它们自动当成已处理跳过（直到重新处理成功）。
        返回实际清除的记录条数。
        """
        rows = self.checked_rows()
        if not rows:
            self._show_warning(self.tr("未选择任务"), self.tr("请先在任务表最左边勾选要清除记录的任务"))
            return 0
        from videocaptioner.core.utils import processed_ledger as ledger

        paths: List[str] = []
        for row in rows:
            item = self.task_table.item(row, 0)
            if item is not None:
                paths.append(item.toolTip())
        try:
            removed = ledger.clear_processed_for(paths)
        except Exception:  # noqa: BLE001
            logger.exception("清除所选处理记录失败")
            removed = 0
        if not removed:
            self._show_warning(
                self.tr("没有可清除的记录"),
                self.tr("所选任务在已处理记录表里没有记录（只有成功处理过的任务才有记录）"),
            )
            self._refresh_batch_ui()
            return 0
        # 被清除记录的「已完成」行重置为等待中：可立刻用「开始所选」或「开始处理」重新处理
        reset = self._reset_completed_rows(rows)
        self._show_pause_info(
            self.tr("已清除所选记录"),
            self.tr(f"已清除 {removed} 条已处理记录；其中 {reset} 个已完成任务已重置为「等待中」，可重新开始处理"),
        )
        hook = getattr(self, "_after_records_cleared", None)
        if callable(hook):
            try:
                hook(paths)
            except Exception:  # noqa: BLE001
                logger.exception("清除记录后的收尾失败")
        self._after_batch_action()
        return removed

    def restore_ignored_files(self) -> int:
        """恢复被「删除所选」移出并忽略的文件（自动批量处理页实现；普通批量页无忽略列表）。"""
        return 0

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
        # r19：等待中/已暂停/重试等待中的任务 stop_task 会立即结算为已取消（信号可能稍后才到），
        # 这里直接刷新该行，保证「取消所选」立刻生效；运行中的保持「取消中…」等线程退出后的信号。
        try:
            text = status_item.text()
            cancellable = (
                text in (str(BatchTaskStatus.WAITING), str(BatchTaskStatus.PAUSED), self.tr("取消中…"))
                or text.startswith("正在重试")
                or text.startswith("出错，")
            )
            if cancellable:
                task = self.batch_thread.current_tasks.get(file_path)
                if task is None or task.status == BatchTaskStatus.CANCELLED:
                    self._apply_cancelled_row(row)
        except Exception:  # noqa: BLE001
            pass
        self._refresh_batch_ui()

    def _apply_cancelled_row(self, row: int) -> None:
        status_item = self.task_table.item(row, 2)
        if status_item is not None:
            status_item.setText(str(BatchTaskStatus.CANCELLED))
            status_item.setForeground(Qt.gray)  # type: ignore
            status_item.setToolTip("")
        progress_bar = self.task_table.cellWidget(row, 1)
        if progress_bar is not None:
            progress_bar.setValue(0)
        self._refresh_pause_ui()

    def clear_tasks(self):
        self.batch_thread.stop_all()
        self.task_table.setRowCount(0)
        header = getattr(self, "_selection_header", None)
        if header is not None:
            header.reset_after_clear(emit=False)
        # r18：清空列表后暂停状态一并解除
        self._paused = False
        self._refresh_pause_ui()
        self._refresh_batch_ui()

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
