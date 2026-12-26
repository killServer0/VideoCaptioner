"""r16：自动批量处理页面 —— 重新设计的布局 + 可配置文件夹层级与可识别后缀。

页面结构（自上而下，紧凑、层级清晰）：

1. **顶部控制行**：任务类型下拉 ｜ 添加文件夹 ｜ 移除所选 ｜ 清空列表 ……… 「自动开始」开关 ｜ 「开始处理」（主要按钮）
2. **监听文件夹卡片**（提示框样式）：
   * 卡片标题行：文件夹图标 + 「监听的文件夹」+ 数量徽标；右侧「设置」提示（读几层、识别哪些后缀）
   * 卡片正文：一行一个已添加的文件夹（最多显示 3 行、可滚动），空态显示一行浅色提示文字
     （「还没有监听文件夹 —— 点击上方「添加文件夹」…」），不再用一大块空白占位。
   * **读取范围设置行**（卡片底部、文件夹列表下方）：
     - 「子文件夹层级」`SpinBox`（0 = 无限层，默认 0；可改为 1、2、3…99），旁边浅色说明「0 = 无限层」
     - 「可识别后缀」：一行可删除的标签（chip）流式布局（PillPushButton，点 × 即删）+ 输入框 + 「添加」
       + 「恢复默认」；删除某个后缀（如 mp4）后扫描文件夹时不再把该后缀的视频加入本页。
3. **任务表**：与「批量处理」页同一套三列表格（文件名 / 进度 / 状态），占满剩余高度。
4. **底部状态栏**：统计（监听 x 个 · 列表 n 个（等待 w）· 已处理记录 m 条 · 自动开始 开/关）+ 「查看处理记录」「清空处理记录」。

功能（r15 已有，r16 保持并适配新布局）：
* 自动读取监听文件夹中「不在记录表内、文件名不以【旧日】开头」的可识别媒体文件；
* 默认手动开始（自动开始开关默认关闭，位于「开始处理」左侧紧邻）；
* 成功后记入已处理视频记录表（auto/batch/single）。

r16 规则变化（用户需求）：
* **层级**：默认无限层（0）；设置 N>0 时只往下读 N 层子文件夹。修改后立即重新扫描，已不在范围内
  且仍在「等待中」的表格行会被移出（运行中/已完成的保留显示）；
* **后缀**：默认视频+音频全集；后缀标签可点 × 删除、可手动输入添加（自动规范化为小写无点）、可恢复默认。
  删除/新增后立即重新扫描：被移除后缀的「等待中」行移出列表、被新加后缀的文件自动补入列表。
  若用户把后缀全部删光：扫描不读任何文件（列表里已有的等待行也会被清出，直到重新添加后缀）。
"""

from __future__ import annotations

import os
import time
from typing import Dict, List, Optional

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QListWidgetItem,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FlowLayout,
    HyperlinkButton,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    MessageBox,
    PillPushButton,
    PrimaryPushButton,
    PushButton,
    SimpleCardWidget,
    SpinBox,
    StrongBodyLabel,
    TableWidget,
    TogglePushButton,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from videocaptioner.core.constant import (
    INFOBAR_DURATION_INFO,
    INFOBAR_DURATION_SUCCESS,
    INFOBAR_DURATION_WARNING,
)
from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType
from videocaptioner.core.utils import processed_ledger as ledger
from videocaptioner.core.utils.auto_batch_scanner import (
    DEFAULT_MEDIA_EXTENSIONS,
    expected_output_path,
    find_unprocessed_videos,
    is_valid_extension,
    normalize_extension,
)
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.ui.view.batch_process_interface import BatchProcessInterface

logger = setup_logger("auto_batch_interface")

# 自动扫描间隔（毫秒）；测试可直接调用 scan_now()
SCAN_INTERVAL_MS = 4000
MAX_FOLDER_LINES = 3
DEPTH_SPIN_MAX = 99

# 界面配色（暗/亮主题各一套，避免写死一个颜色在另一主题下看不清）
_PALETTE = {
    "dark": {
        "card_bg": "rgba(255, 255, 255, 0.045)",
        "card_border": "rgba(255, 255, 255, 0.085)",
        "title": "rgb(236, 240, 244)",
        "text": "rgb(214, 222, 232)",
        "muted": "rgb(158, 170, 180)",
        "hint": "rgba(190, 202, 214, 0.55)",
        "chip_bg": "rgba(36, 192, 134, 0.16)",
        "chip_border": "rgba(36, 192, 134, 0.42)",
        "chip_text": "rgb(190, 245, 220)",
        "divider": "rgba(255, 255, 255, 0.07)",
        "accent": "rgb(64, 220, 160)",
        "input_bg": "rgba(255, 255, 255, 0.07)",
        "input_border": "rgba(255, 255, 255, 0.14)",
    },
    "light": {
        "card_bg": "rgba(30, 160, 110, 0.055)",
        "card_border": "rgba(16, 130, 95, 0.22)",
        "title": "rgb(22, 34, 32)",
        "text": "rgb(36, 52, 50)",
        "muted": "rgb(86, 104, 102)",
        "hint": "rgba(60, 82, 80, 0.55)",
        "chip_bg": "rgba(16, 150, 102, 0.12)",
        "chip_border": "rgba(16, 130, 95, 0.38)",
        "chip_text": "rgb(8, 96, 68)",
        "divider": "rgba(0, 0, 0, 0.07)",
        "accent": "rgb(8, 132, 92)",
        "input_bg": "rgba(255, 255, 255, 0.85)",
        "input_border": "rgba(0, 0, 0, 0.16)",
    },
}


def _palette() -> Dict[str, str]:
    try:
        from qfluentwidgets.common.style_sheet import isDarkTheme

        return _PALETTE["dark" if isDarkTheme() else "light"]
    except Exception:  # noqa: BLE001
        return _PALETTE["dark"]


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
            self.tr(f"共 {len(records)} 条已处理记录（自动批量处理会跳过这些文件以及文件名以【旧日】开头的成片）"),
            self,
        )
        layout.addWidget(title)

        table = TableWidget(self)
        table.setColumnCount(4)
        table.setHorizontalHeaderLabels([self.tr("文件名"), self.tr("处理时间"), self.tr("来源"), self.tr("输出")])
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


class _SafeFlowLayout(FlowLayout):
    """r18：qfluentwidgets 的 FlowLayout.eventFilter 在控件销毁/重建过程中访问已失效的 _items 会抛
    AttributeError（销毁阶段的父控件事件触发）。这里吞掉该异常，布局行为不变。"""

    def eventFilter(self, obj, event):  # noqa: N802
        try:
            return super().eventFilter(obj, event)
        except AttributeError:
            return False
        except RuntimeError:
            # wrapped C/C++ object already deleted
            return False


class _ClickableHeader(QWidget):
    """r17：折叠面板的可点击标题栏 —— 单击文字/空白处发出 clicked（内部子按钮自行处理点击）。"""

    clicked = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)  # type: ignore
        self.setObjectName("autoBatchSettingsHeader")

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        try:
            if event.button() == Qt.LeftButton and self.rect().contains(event.pos()):
                self.clicked.emit()
        except Exception:  # noqa: BLE001
            pass
        super().mouseReleaseEvent(event)


class AutoBatchInterface(BatchProcessInterface):
    """自动批量处理：监听文件夹 → 自动读取未处理媒体 → 手动或自动开始。"""

    # 供测试/外部观察设置变化（r16）
    settingsChanged = pyqtSignal()
    # r17：监听文件夹/层级/后缀的折叠面板展开或收起时发出（携带 collapsed: bool）
    settingsCollapsedChanged = pyqtSignal(bool)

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
        # r16：后缀标签与添加输入框
        self._ext_chips: List[PillPushButton] = []
        self._ext_flow: Optional[FlowLayout] = None
        self._rebuilding_chips = False
        # r17：折叠设置面板 —— 第一次进入页面（state 里没有记录）默认展开；之后按上次离开时的状态
        saved_collapsed = ledger.load_settings_collapsed()
        self._settings_collapsed: bool = bool(saved_collapsed) if saved_collapsed is not None else False
        self._restructure_ui()
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(self._scan_interval_ms)
        self._scan_timer.timeout.connect(self._on_scan_timer)
        self._scan_timer.start()
        self.refresh_folder_list()
        self.refresh_stats()
        # 启动后立即读一次（已保存的监听文件夹里若有未处理视频，直接列出来；自动开关默认关闭）
        QTimer.singleShot(0, self.scan_now)
        try:
            from qfluentwidgets.common.config import qconfig

            qconfig.themeChanged.connect(self._on_theme_changed)
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== 布局重建（r16）
    def _restructure_ui(self) -> None:
        """在批量处理页布局基础上重排：顶部控制行 + 监听文件夹卡片（含设置行）+ 任务表 + 底部状态栏。"""
        root_layout: QVBoxLayout = self.layout()  # type: ignore[assignment]
        root_layout.setContentsMargins(20, 18, 20, 16)
        root_layout.setSpacing(12)

        top_layout: QHBoxLayout = root_layout.itemAt(0).layout()  # type: ignore[assignment]
        top_layout.setSpacing(8)

        # ---- 1) 顶部控制行 ----
        # r18：基类 init_ui 已经放过一个「暂停处理」按钮；本页会重建自己的（带自动开始联动规则），先移除继承来的
        inherited_pause = getattr(self, "pause_btn", None)
        if inherited_pause is not None:
            try:
                top_layout.removeWidget(inherited_pause)
                inherited_pause.hide()
                inherited_pause.setParent(None)
                inherited_pause.deleteLater()
            except Exception:  # noqa: BLE001
                pass
            self.pause_btn = None  # type: ignore[assignment]
        # 「添加文件」→「添加文件夹」
        try:
            self.add_file_btn.clicked.disconnect()
        except Exception:  # noqa: BLE001
            pass
        self.add_file_btn.setText(self.tr("添加文件夹"))
        self.add_file_btn.setIcon(FIF.FOLDER_ADD)
        self.add_file_btn.setToolTip(self.tr("选择一个或多个要监听的文件夹（可重复点击添加多个）"))
        self.add_file_btn.clicked.connect(self.on_add_folder_clicked)

        self.remove_folder_btn = PushButton(self.tr("移除所选"), icon=FIF.REMOVE)
        self.remove_folder_btn.setToolTip(self.tr("不再监听文件夹列表中选中的文件夹（其等待中的任务会一并移出）"))
        self.remove_folder_btn.clicked.connect(self.on_remove_folder_clicked)
        top_layout.insertWidget(top_layout.indexOf(self.add_file_btn) + 1, self.remove_folder_btn)
        # r19：批量操作按钮（继承自基类）紧跟在「清空列表」之后 —— 任务表行头带复选框，可只对勾选的任务操作
        batch_btn = getattr(self, "batch_btn", None)
        if batch_btn is not None:
            top_layout.removeWidget(batch_btn)
            top_layout.insertWidget(top_layout.indexOf(self.clear_btn) + 1, batch_btn)

        self.clear_btn.setIcon(FIF.BROOM)
        self.clear_btn.setToolTip(self.tr("停止并清空当前任务列表（不影响监听文件夹、设置与处理记录）。只想移除部分任务请用「批量操作 → 删除所选」"))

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

        # r18：「暂停处理」——紧挨在「开始处理」左边；自动开始打开期间不可用（自动开始负责接管），
        # 其它情况（包括自动开始添加进列表的任务在自动开始关闭后）都能把所有正在批量处理的任务停下。
        self.pause_btn = PushButton(self.tr("暂停处理"), icon=FIF.PAUSE)
        self.pause_btn.setObjectName("autoBatchPauseButton")
        self.pause_btn.setToolTip(
            self.tr("暂停当前所有正在批量处理的任务：正在跑的任务在最近的检查点停下，等待中的任务保持排队；再次点击「开始处理」可继续")
        )
        self.pause_btn.clicked.connect(self.toggle_pause)
        pause_index = top_layout.indexOf(self.auto_start_btn)
        top_layout.insertWidget(pause_index + 1, self.pause_btn)

        # 「开始处理」作为主操作：换成 qfluentwidgets 的强调按钮（跟随主题色，文字/图标对比度由组件保证）
        try:
            old_btn = self.start_all_btn
            start_index = top_layout.indexOf(old_btn)
            # 用 replaceWidget 原子替换（removeWidget 之后旧按钮仍会以未托管控件停留原位，遮挡新按钮）
            primary_btn = PrimaryPushButton(self.tr("开始处理"), self, FIF.PLAY)
            primary_btn.setObjectName("autoBatchStartButton")
            primary_btn.setToolTip(self.tr("按当前任务类型处理列表里所有等待中的视频"))
            old_btn.hide()
            top_layout.replaceWidget(old_btn, primary_btn)
            old_btn.setParent(None)
            old_btn.deleteLater()
            primary_btn.clicked.connect(self.start_all_tasks)
            self.start_all_btn = primary_btn
            _ = start_index
        except Exception:  # noqa: BLE001
            logger.exception("创建主操作按钮失败，回退为普通按钮")
            try:
                self.start_all_btn.setStyleSheet(
                    "PushButton { background-color: rgb(14, 136, 104); color: white; font-weight: 600; }"
                )
            except Exception:  # noqa: BLE001
                pass

        # ---- 2) 监听文件夹 + 读取设置（r17：整体放进可折叠面板；折叠后只剩一条标题行） ----
        self.folder_panel = SimpleCardWidget(self)
        self.folder_panel.setObjectName("autoBatchFolderPanel")
        self.folder_panel.setBorderRadius(10)
        self.folder_panel.setAcceptDrops(False)
        card_layout = QVBoxLayout(self.folder_panel)
        card_layout.setContentsMargins(16, 10, 16, 10)
        card_layout.setSpacing(8)

        # 2a) 面板标题栏（始终可见、整行可点击）：[⌄] 监听文件夹与读取设置  [2 个]  子文件夹层级：无限层 · 可识别后缀 51 个 …… 收起
        self.settings_header = _ClickableHeader(self.folder_panel)
        head_row = QHBoxLayout(self.settings_header)
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(8)

        self.settings_chevron = TransparentToolButton(FIF.CHEVRON_DOWN_MED, self.settings_header)
        self.settings_chevron.setObjectName("autoBatchSettingsChevron")
        self.settings_chevron.setFixedSize(24, 24)
        self.settings_chevron.setFocusPolicy(Qt.NoFocus)  # type: ignore
        self.settings_chevron.setStyleSheet("border: none; background: transparent;")
        self.settings_chevron.clicked.connect(self.toggle_settings)
        head_row.addWidget(self.settings_chevron, 0, Qt.AlignVCenter)  # type: ignore

        self.folder_title_icon = TransparentToolButton(FIF.FOLDER, self.settings_header)
        self.folder_title_icon.setFixedSize(22, 22)
        self.folder_title_icon.setStyleSheet("border: none; background: transparent;")
        self.folder_title_icon.setFocusPolicy(Qt.NoFocus)  # type: ignore
        self.folder_title_icon.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        head_row.addWidget(self.folder_title_icon, 0, Qt.AlignVCenter)  # type: ignore

        self.folder_title = StrongBodyLabel(self.tr("监听的文件夹"), self.settings_header)
        self.folder_title.setObjectName("autoBatchFolderTitle")
        self.folder_title.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        head_row.addWidget(self.folder_title, 0, Qt.AlignVCenter)  # type: ignore

        self.folder_count_label = CaptionLabel(self.tr("0 个"), self.settings_header)
        self.folder_count_label.setObjectName("autoBatchFolderCount")
        self.folder_count_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        head_row.addWidget(self.folder_count_label, 0, Qt.AlignVCenter)  # type: ignore

        self.settings_summary_label = CaptionLabel("", self.settings_header)
        self.settings_summary_label.setObjectName("autoBatchSettingsSummary")
        self.settings_summary_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        head_row.addWidget(self.settings_summary_label, 0, Qt.AlignVCenter)  # type: ignore

        head_row.addStretch(1)

        self.settings_hint_label = CaptionLabel(self.tr("收起"), self.settings_header)
        self.settings_hint_label.setObjectName("autoBatchSettingsHint")
        self.settings_hint_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        head_row.addWidget(self.settings_hint_label, 0, Qt.AlignVCenter)  # type: ignore

        card_layout.addWidget(self.settings_header)
        self.settings_header.clicked.connect(self.toggle_settings)

        # 2b) 可折叠主体：监听文件夹列表 / 空态 / 子文件夹层级 / 可识别后缀标签 / 添加后缀
        self.settings_body = QWidget(self.folder_panel)
        self.settings_body.setObjectName("autoBatchSettingsBody")
        body_layout = QVBoxLayout(self.settings_body)
        body_layout.setContentsMargins(32, 2, 0, 2)  # 左缩进 32px：与标题文字对齐（让出 chevron 的宽度）
        body_layout.setSpacing(8)
        card_layout.addWidget(self.settings_body)

        # 文件夹列表（紧凑：最多显示 3 行）
        self.folder_list = ListWidget(self.settings_body)
        self.folder_list.setObjectName("autoBatchFolderList")
        self.folder_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.folder_list.setToolTip(self.tr("自动读取这些文件夹中的未处理视频；可多选后点「移除所选」"))
        self.folder_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # type: ignore
        self.folder_list.setFixedHeight(36 * MAX_FOLDER_LINES + 8)
        self.folder_list.setStyleSheet("ListWidget { background: transparent; border: none; }")
        body_layout.addWidget(self.folder_list)
        # 空态提示（有文件夹时隐藏）
        self.folder_empty_label = CaptionLabel(
            self.tr("还没有监听文件夹 —— 点击上方「添加文件夹」选择一个或多个文件夹（也可以直接把文件夹拖进这个页面）。"),
            self.settings_body,
        )
        self.folder_empty_label.setObjectName("autoBatchFolderEmpty")
        self.folder_empty_label.setWordWrap(True)
        body_layout.addWidget(self.folder_empty_label)

        # 细分隔线
        self.folder_divider = QFrame(self.settings_body)
        self.folder_divider.setObjectName("autoBatchDivider")
        self.folder_divider.setFrameShape(QFrame.HLine)
        self.folder_divider.setFixedHeight(1)
        body_layout.addWidget(self.folder_divider)

        # 读取范围设置行：子文件夹层级 + 可识别后缀
        settings_row = QHBoxLayout()
        settings_row.setSpacing(6)

        self.depth_caption = CaptionLabel(self.tr("子文件夹层级"), self.settings_body)
        self.depth_caption.setObjectName("autoBatchMutedCaption")
        settings_row.addWidget(self.depth_caption, 0, Qt.AlignVCenter)  # type: ignore

        self.depth_spin = SpinBox(self.settings_body)
        self.depth_spin.setObjectName("autoBatchDepthSpin")
        self.depth_spin.setRange(0, DEPTH_SPIN_MAX)
        self.depth_spin.setValue(int(ledger.load_depth() or 0))
        self.depth_spin.setFixedWidth(96)
        self.depth_spin.setToolTip(
            self.tr(
                "选择文件夹后往下读几层子文件夹：\n"
                "  0 = 无限层（默认，所有嵌套子文件夹都读）\n"
                "  1 = 只读根目录 + 第一层子文件夹\n"
                "  2 = 再多读一层 …… 以此类推（最大 99）"
            )
        )
        settings_row.addWidget(self.depth_spin, 0, Qt.AlignVCenter)  # type: ignore

        self.depth_hint = CaptionLabel("", self.settings_body)
        self.depth_hint.setObjectName("autoBatchHintText")
        settings_row.addWidget(self.depth_hint, 0, Qt.AlignVCenter)  # type: ignore

        settings_row.addSpacing(14)

        self.ext_caption = CaptionLabel(self.tr("可识别后缀"), self.settings_body)
        self.ext_caption.setObjectName("autoBatchMutedCaption")
        settings_row.addWidget(self.ext_caption, 0, Qt.AlignVCenter)  # type: ignore
        self._settings_row = settings_row
        body_layout.addLayout(settings_row)

        # 标签流容器（可换行）
        self.ext_chip_host = QWidget(self.settings_body)
        self.ext_chip_host.setObjectName("autoBatchExtChipHost")
        self._ext_flow = _SafeFlowLayout(self.ext_chip_host, needAni=False, isTight=True)
        self._ext_flow.setContentsMargins(0, 0, 0, 0)
        self._ext_flow.setHorizontalSpacing(6)
        self._ext_flow.setVerticalSpacing(6)
        body_layout.addWidget(self.ext_chip_host)

        # 添加后缀输入行
        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        add_row.addWidget(BodyLabel(self.tr("添加后缀"), self.settings_body), 0, Qt.AlignVCenter)  # type: ignore
        self.ext_edit = LineEdit(self.settings_body)
        self.ext_edit.setObjectName("autoBatchExtEdit")
        self.ext_edit.setPlaceholderText(self.tr("输入后缀，如 mkv、mp3、ts（多个用空格或逗号分隔）"))
        self.ext_edit.setClearButtonEnabled(True)
        self.ext_edit.setFixedWidth(360)
        self.ext_edit.returnPressed.connect(self.on_add_extension_clicked)
        add_row.addWidget(self.ext_edit, 0, Qt.AlignVCenter)  # type: ignore
        self.add_ext_btn = PushButton(self.tr("添加"), icon=FIF.ADD, parent=self.settings_body)
        self.add_ext_btn.setObjectName("autoBatchAddExtBtn")
        self.add_ext_btn.clicked.connect(self.on_add_extension_clicked)
        add_row.addWidget(self.add_ext_btn, 0, Qt.AlignVCenter)  # type: ignore
        self.reset_ext_btn = HyperlinkButton(url="", text=self.tr("恢复默认后缀"), parent=self.settings_body)
        self.reset_ext_btn.setObjectName("autoBatchResetExtBtn")
        self.reset_ext_btn.clicked.connect(self.on_reset_extensions_clicked)
        add_row.addWidget(self.reset_ext_btn, 0, Qt.AlignVCenter)  # type: ignore
        add_row.addStretch(1)
        body_layout.addLayout(add_row)

        # 把可折叠面板插在顶部控制行与任务表之间（index 1）
        root_layout.insertWidget(1, self.folder_panel)

        # ---- 3) 底部统计 / 记录表入口 ----
        self.status_bar = QWidget(self)
        self.status_bar.setObjectName("autoBatchStatusBar")
        status_layout = QHBoxLayout(self.status_bar)
        status_layout.setContentsMargins(4, 0, 4, 0)
        status_layout.setSpacing(10)
        self.stats_label = CaptionLabel(self.tr("尚未添加监听文件夹"), self.status_bar)
        self.stats_label.setObjectName("autoBatchStats")
        status_layout.addWidget(self.stats_label, 0, Qt.AlignVCenter)  # type: ignore
        status_layout.addStretch(1)
        self.records_button = HyperlinkButton(url="", text=self.tr("查看处理记录"), parent=self.status_bar)
        self.records_button.clicked.connect(self.on_view_records_clicked)
        status_layout.addWidget(self.records_button, 0, Qt.AlignVCenter)  # type: ignore
        self.clear_records_button = HyperlinkButton(url="", text=self.tr("清空处理记录"), parent=self.status_bar)
        self.clear_records_button.clicked.connect(self.on_clear_records_clicked)
        status_layout.addWidget(self.clear_records_button, 0, Qt.AlignVCenter)  # type: ignore
        root_layout.addWidget(self.status_bar)

        # 信号
        self.depth_spin.valueChanged.connect(self.on_depth_changed)
        self._apply_style()
        self._update_depth_hint()
        # r16：按当前设置（默认=内置视频+音频全集）生成后缀标签
        self.refresh_extensions()
        # r17：应用折叠状态（首次进入默认展开；有记录则按上次离开时的状态）
        self._apply_collapsed_state(persist=False)

    # ================================================================== r18：暂停处理
    def is_pause_enabled(self) -> bool:
        """r18：「暂停处理」可用性 —— 自动开始开启时不可用（自动开始接管调度）；其他情况都可用。"""
        try:
            return not (hasattr(self, "auto_start_btn") and self.auto_start_btn.isChecked())
        except Exception:  # noqa: BLE001
            return True

    def _pause_disabled_reason(self) -> str:
        return self.tr("「自动开始」开启期间由自动开始管理任务，暂停处理不可用；关闭自动开始后即可暂停")

    def _resume_waiting_rows(self) -> int:
        """r18：恢复时把仍是「等待中」但尚未入队的行一并交给调度器（自动开始开启期间不处理）。"""
        if self.auto_start_btn.isChecked():
            return 0
        try:
            return self._enqueue_waiting(self._apply_concurrency())
        except Exception:  # noqa: BLE001
            logger.exception("恢复时入队等待任务失败")
            return 0

    def _after_pause_ui_refresh(self) -> None:
        """暂停/恢复后同步本页的状态栏 / 设置摘要。"""
        try:
            self.refresh_stats()
        except Exception:  # noqa: BLE001
            pass

    def on_pause_changed(self, paused: bool) -> None:
        super().on_pause_changed(paused)
        try:
            self.refresh_stats()
        except Exception:  # noqa: BLE001
            pass

    # r22：托盘菜单「开始 / 暂停」在自动批量处理页上的规则：
    # 与页面「暂停处理」按钮不同——托盘是用户明确点「暂停」，所以自动开始开启且确实有任务在跑时，
    # 先把「自动开始」关掉（页面上的开关同步变为关，之后可在页面重新打开），再暂停全部任务；
    # 否则和基类一样：有任务在跑 → 暂停；没有任务在跑但有等待/已暂停任务 → 开始/继续。
    def tray_toggle(self) -> str:
        try:
            if self.auto_start_btn.isChecked() and self.batch_thread.has_active_work():
                self.auto_start_btn.setChecked(False)  # 触发 on_auto_start_toggled(False)：只刷新状态，不恢复任务
        except Exception:  # noqa: BLE001
            logger.debug("关闭自动开始以暂停任务失败", exc_info=True)
        return super().tray_toggle()

    def _after_processing_active_changed(self, active: bool) -> None:
        try:
            self.refresh_stats()
        except Exception:  # noqa: BLE001
            pass

    # r18：单独取消一个「已暂停」的任务时，调度器把它结算为 CANCELLED 后会发 task_cancelled；
    # 此时状态列显示的仍是「已暂停」，基类槽只改文字不会刷新本页的统计（等待数/暂停提示里仍算着它）。
    def on_task_cancelled(self, file_path: str) -> None:
        super().on_task_cancelled(file_path)
        try:
            self.refresh_stats()
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== r19：勾选 / 批量操作（自动批量处理页）
    def _after_selection_action(self) -> None:
        try:
            self.refresh_stats()
        except Exception:  # noqa: BLE001
            pass

    def _ignored_count(self) -> int:
        try:
            return len(ledger.load_ignored())
        except Exception:  # noqa: BLE001
            return 0

    def _on_rows_removed_manually(self, paths: List[str]) -> None:
        """把「删除所选」移出列表的文件记入忽略列表：定时扫描不会再自动把它们加回来（文件本身不删）。"""
        if not paths:
            return
        try:
            ledger.ignore_paths(paths)
        except Exception:  # noqa: BLE001
            logger.exception("记录已忽略文件失败")

    def _after_records_cleared(self, paths: List[str]) -> None:
        """清除所选记录后：解除这些文件的忽略状态（清除记录意味着要重新处理）。"""
        if not paths:
            return
        try:
            ledger.unignore_paths(paths)
        except Exception:  # noqa: BLE001
            logger.exception("解除忽略状态失败")

    def restore_ignored_files(self) -> int:
        """恢复被「删除所选」移出并忽略的文件：清空忽略列表并立即扫描，让它们重新出现在列表里。"""
        try:
            removed = ledger.clear_ignored()
        except Exception:  # noqa: BLE001
            logger.exception("清空忽略列表失败")
            removed = 0
        added = self.scan_now() if removed else []
        if removed:
            self._show_info("已恢复忽略的文件", f"已恢复 {removed} 个文件，其中 {len(added)} 个重新加入任务列表")
        self._after_batch_action()
        return removed

    # ================================================================== r17：折叠面板
    def is_settings_collapsed(self) -> bool:
        """当前「监听文件夹与读取设置」面板是否处于折叠（收起）状态。"""
        return bool(self._settings_collapsed)

    def set_settings_collapsed(self, collapsed: bool, persist: bool = True) -> None:
        """设置折叠状态：True = 折叠成一条标题行；False = 展开显示文件夹/层级/后缀设置。

        persist=True 时立即写入状态文件（下次进入页面按此恢复）。
        """
        collapsed = bool(collapsed)
        changed = collapsed != bool(self._settings_collapsed)
        self._settings_collapsed = collapsed
        self._apply_collapsed_state(persist=persist)
        if changed:
            try:
                self.settingsCollapsedChanged.emit(collapsed)
            except Exception:  # noqa: BLE001
                pass

    def toggle_settings(self) -> None:
        """在展开 / 收起之间切换（点击标题栏、chevron 或「收起/展开」提示都会调用）。"""
        self.set_settings_collapsed(not self.is_settings_collapsed(), persist=True)

    def _apply_collapsed_state(self, persist: bool = True) -> None:
        collapsed = bool(self._settings_collapsed)
        try:
            self.settings_body.setVisible(not collapsed)
        except Exception:  # noqa: BLE001
            logger.exception("切换设置面板可见性失败")
        try:
            self.settings_chevron.setIcon(FIF.CHEVRON_RIGHT_MED if collapsed else FIF.CHEVRON_DOWN_MED)
            tip = self.tr("展开：监听文件夹、子文件夹层级与后缀设置") if collapsed else self.tr("收起：只看待处理文件列表")
            self.settings_chevron.setToolTip(tip)
            self.settings_header.setToolTip(tip)
            self.settings_hint_label.setText(self.tr("展开") if collapsed else self.tr("收起"))
        except Exception:  # noqa: BLE001
            logger.exception("更新折叠图标/提示失败")
        self._update_settings_summary()
        # 让卡片按新内容的 sizeHint 收缩/伸展（折叠后只剩标题行）
        try:
            self.folder_panel.adjustSize()
            self.folder_panel.updateGeometry()
            self.updateGeometry()
        except Exception:  # noqa: BLE001
            pass
        if persist:
            try:
                ledger.save_settings_collapsed(collapsed)
            except Exception:  # noqa: BLE001
                logger.exception("保存折叠状态失败")

    def _update_settings_summary(self) -> None:
        """标题行里的常驻摘要：即使折叠也能一眼看到层级与后缀数量。"""
        if not hasattr(self, "settings_summary_label"):
            return
        try:
            depth = int(ledger.load_depth() or 0)
            exts = ledger.load_extensions()
        except Exception:  # noqa: BLE001
            depth, exts = 0, []
        dep = self.tr("无限层") if depth <= 0 else self.tr(f"往下读 {depth} 层")
        try:
            self.settings_summary_label.setText(self.tr(f"子文件夹层级：{dep} · 可识别后缀 {len(exts)} 个"))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 主题样式
    def _on_theme_changed(self, *_args) -> None:
        self._apply_style()
        self.refresh_extensions()

    def _apply_style(self) -> None:
        p = _palette()
        self.folder_panel.setStyleSheet(
            f"""
            SimpleCardWidget#autoBatchFolderPanel {{
                background-color: {p['card_bg']};
                border: 1px solid {p['card_border']};
                border-radius: 10px;
            }}
            """
        )
        self.folder_title.setStyleSheet(f"color: {p['title']}; font-size: 14px; font-weight: 600;")
        self.folder_count_label.setStyleSheet(f"color: {p['muted']}; font-size: 11px;")
        self.folder_empty_label.setStyleSheet(f"color: {p['hint']}; font-size: 12px;")
        self.folder_divider.setStyleSheet(f"background-color: {p['divider']}; border: none;")
        for label in (self.depth_caption, self.ext_caption):
            label.setStyleSheet(f"color: {p['muted']}; font-size: 12px;")
        self.depth_hint.setStyleSheet(f"color: {p['hint']}; font-size: 11px;")
        self.folder_list.setStyleSheet(
            f"ListWidget {{ background: transparent; border: none; color: {p['text']}; }}"
            f"ListWidget::item {{ color: {p['text']}; padding: 5px 8px; border-radius: 6px; }}"
            f"ListWidget::item:selected {{ background-color: {p['chip_bg']}; color: {p['title']}; }}"
        )
        if hasattr(self, "ext_edit"):
            self.ext_edit.setStyleSheet(
                f"LineEdit {{ color: {p['text']}; background-color: {p['input_bg']}; "
                f"border: 1px solid {p['input_border']}; border-radius: 6px; padding: 4px 10px; font-size: 12px; }}"
                f"LineEdit:hover {{ border: 1px solid {p['chip_border']}; }}"
            )
            self.ext_edit.setFixedHeight(31)
        # SpinBox：qfluentwidgets 的 SpinBox 内部是一个 QLineEdit，直接用样式表给背景/文字着色
        if hasattr(self, "depth_spin"):
            self.depth_spin.setStyleSheet(
                f"SpinBox {{ color: {p['title']}; background-color: {p['input_bg']}; "
                f"border: 1px solid {p['input_border']}; border-radius: 6px; font-size: 13px; font-weight: 600; "
                f"padding: 0px 34px 0 10px; }}"
            )
            try:
                inner = self.depth_spin.lineEdit()
                if inner is not None:
                    inner.setStyleSheet(
                        f"QLineEdit {{ color: {p['title']}; background: transparent; border: none; "
                        f"font-size: 13px; font-weight: 600; selection-background-color: {p['chip_border']}; }}"
                    )
                    inner.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)  # type: ignore
            except Exception:  # noqa: BLE001
                pass
        for chip in getattr(self, "_ext_chips", []):
            chip.setStyleSheet(self._chip_style(p))
        # r17：折叠面板标题栏的摘要 / 展开收起提示
        if hasattr(self, "settings_summary_label"):
            self.settings_summary_label.setStyleSheet(f"color: {p['muted']}; font-size: 12px;")
        if hasattr(self, "settings_hint_label"):
            self.settings_hint_label.setStyleSheet(f"color: {p['accent']}; font-size: 12px; font-weight: 600;")
        if hasattr(self, "settings_header"):
            self.settings_header.setStyleSheet("background: transparent;")

    @staticmethod
    def _chip_style(p: Dict[str, str]) -> str:
        return (
            f"PushButton {{ background-color: {p['chip_bg']}; color: {p['chip_text']}; "
            f"border: 1px solid {p['chip_border']}; border-radius: 12px; padding: 3px 10px; "
            f"font-size: 12px; font-weight: 600; }}"
            f"PushButton:hover {{ background-color: rgba(36, 192, 134, 0.30); }}"
        )

    # ------------------------------------------------------------------ 文件夹管理
    def on_add_folder_clicked(self) -> None:
        # r17：面板是折叠的 → 先展开，否则文件选择框选完看不到新加的文件夹
        if self.is_settings_collapsed():
            self.set_settings_collapsed(False, persist=True)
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
            if self.is_settings_collapsed():
                self.set_settings_collapsed(False, persist=True)
            self.refresh_folder_list()
            self.scan_now()
            self._show_info("已添加监听文件夹", f"新增 {added} 个文件夹，正在自动读取未处理的视频")
        return added

    def on_remove_folder_clicked(self) -> None:
        items = self.folder_list.selectedItems()
        if not items:
            self._show_warning("未选择文件夹", "请先在监听文件夹列表中选中要移除的文件夹")
            return
        for item in items:
            folder = item.data(Qt.UserRole) or item.text()
            self.remove_folder(folder, scan=False)
        self.scan_now()

    def remove_folder(self, folder: str, scan: bool = True) -> bool:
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
                try:
                    # r19：这些行可能已在调度器队列里等待（并发上限排队），移除文件夹时一并取消
                    self.batch_thread.stop_task(path)
                except Exception:  # noqa: BLE001
                    logger.exception("移除文件夹时取消等待任务失败：%s", path)
                self._remove_row(row)
        self.refresh_folder_list()
        self.refresh_stats()
        self._refresh_batch_ui()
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
            item.setSizeHint(item.sizeHint().expandedTo(item.sizeHint()))
            self.folder_list.addItem(item)
        n = len(folders)
        self.folder_title.setText(self.tr("监听的文件夹"))
        self.folder_count_label.setText(self.tr(f"{n} 个"))
        self.folder_list.setVisible(n > 0)
        self.folder_empty_label.setVisible(n == 0)
        # 卡片高度随行数收缩：1 个文件夹只占一行（36px），不再留大块空白
        rows = max(1, min(n, MAX_FOLDER_LINES))
        self.folder_list.setFixedHeight(36 * rows + 8)
        self._update_settings_summary()

    # ================================================================== r16：层级
    def _update_depth_hint(self) -> None:
        depth = int(self.depth_spin.value())
        self.depth_hint.setText(
            self.tr("0 = 无限层（默认：读取所有嵌套子文件夹）") if depth == 0 else self.tr(f"层（当前往下读 {depth} 层；0 = 无限层）")
        )

    def on_depth_changed(self, value: int) -> None:
        """层级 SpinBox 变化：保存 → 立即重扫（超出新层级的等待行会被移出列表）。"""
        self._update_depth_hint()
        ledger.set_depth(int(value))
        self._rescan_after_settings_change()
        self.settingsChanged.emit()

    def set_depth(self, depth: int) -> int:
        """程序化设置层级（测试/外部调用）：等价于用户拖动 SpinBox。"""
        value = int(depth)
        if self.depth_spin.value() != value:
            self.depth_spin.setValue(value)  # 触发 on_depth_changed
        else:
            self.on_depth_changed(value)
        return int(ledger.load_depth())

    # ================================================================== r16：后缀
    def _parse_extension_input(self, text: str) -> List[str]:
        """把输入框内容拆成候选后缀列表（支持空格/逗号/分号/中文逗号分隔、带不带点都行）。"""
        raw = str(text or "").replace(",", " ").replace("，", " ").replace(";", " ").replace("；", " ").replace("、", " ")
        return [tok for tok in raw.split() if tok.strip()]

    def refresh_extensions(self) -> None:
        """按当前设置重建后缀标签（保留滚动/焦点行为；不触发扫描）。"""
        if self._ext_flow is None:
            return
        self._rebuilding_chips = True
        old_chips = list(getattr(self, "_ext_chips", []))
        # r18：qfluentwidgets FlowLayout 的父控件装了 eventFilter 监听子控件 ParentChange（发通知时 layout 的 _items
        # 还留着已删掉的条目会导致 AttributeError/崩溃）。重建前先摘掉这个过滤器，清完再装回去。
        safe_parent = False
        try:
            self.ext_chip_host.removeEventFilter(self._ext_flow)
            safe_parent = True
        except Exception:  # noqa: BLE001
            pass
        # 先逐个从布局里摘掉（takeAt 会同步维护 _items），再销毁控件
        for old in old_chips:
            try:
                self._ext_flow.removeWidget(old)
            except Exception:  # noqa: BLE001
                try:
                    for i in range(self._ext_flow.count() - 1, -1, -1):
                        if self._ext_flow.itemAt(i).widget() is old:
                            self._ext_flow.takeAt(i)
                            break
                except Exception:  # noqa: BLE001
                    pass
            try:
                old.hide()
                old.setParent(None)
                old.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self._ext_chips = []
        if safe_parent:
            try:
                self.ext_chip_host.installEventFilter(self._ext_flow)
                self._ext_flow._wParent = self.ext_chip_host  # type: ignore[attr-defined]
                self._ext_flow._isInstalledEventFilter = True  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        try:
            p = _palette()
            style = self._chip_style(p)
            exts = ledger.load_extensions()
            for ext in exts:
                chip = PillPushButton(f"{ext}  ×", self.ext_chip_host)
                chip.setObjectName(f"autoBatchExtChip_{ext}")
                chip.setCheckable(False)
                chip.setFocusPolicy(Qt.NoFocus)  # type: ignore
                chip.setToolTip(self.tr(f"可识别后缀：.{ext} —— 点击移除（扫描文件夹时不再读取 .{ext} 文件）"))
                chip.setStyleSheet(style)
                chip.setCursor(Qt.PointingHandCursor)  # type: ignore
                chip.clicked.connect(lambda _checked=False, e=ext: self.on_remove_extension(e))
                self._ext_flow.addWidget(chip)
                self._ext_chips.append(chip)
            # 让标签流重新布局（FlowLayout 的 _doLayout 为 qt 实现内部接口；失败也不影响功能）
            try:
                self._ext_flow._doLayout(self.ext_chip_host.rect(), True)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            self.ext_chip_host.adjustSize()
            self.ext_chip_host.updateGeometry()
        finally:
            self._rebuilding_chips = False
        self._update_extensions_caption()

    def _update_extensions_caption(self) -> None:
        try:
            exts = ledger.load_extensions()
        except Exception:  # noqa: BLE001
            exts = []
        if exts:
            self.ext_caption.setText(self.tr(f"可识别后缀（{len(exts)} 个，点标签上的 × 可移除）"))
        else:
            self.ext_caption.setText(self.tr("可识别后缀（0 个 —— 当前不会读取任何文件，请添加至少一个后缀）"))
        self._update_settings_summary()

    def _validate_new_extensions(self, tokens: List[str]) -> tuple:
        """返回 (规范化后的合法新后缀, 非法输入列表, 已存在的列表)。"""
        good: List[str] = []
        bad: List[str] = []
        existing = set(ledger.load_extensions())
        already: List[str] = []
        for tok in tokens:
            e = normalize_extension(tok)
            if not is_valid_extension(e):
                bad.append(tok)
            elif e in existing:
                already.append(e)
            elif e not in good:
                good.append(e)
        return good, bad, already

    def on_add_extension_clicked(self) -> None:
        text = self.ext_edit.text()
        tokens = self._parse_extension_input(text)
        if not tokens:
            self._show_warning("没有输入后缀", "请先在输入框里填写要添加的后缀，例如 mp4、wav、ts")
            return
        good, bad, already = self._validate_new_extensions(tokens)
        if bad:
            self._show_warning(
                "后缀格式不对",
                "后缀只能由字母/数字组成（如 mp4、m2ts、wav），下面这些没有被添加：" + "、".join(bad[:5]),
            )
        if already:
            self._show_info("后缀已存在", "这些后缀本来就在列表里：" + "、".join(already[:8]))
        if good:
            ledger.add_extensions(good)
            self.ext_edit.clear()
            self.refresh_extensions()
            self._rescan_after_settings_change()
            self.settingsChanged.emit()
            self._show_success("已添加后缀", "新识别后缀：" + "、".join(good))
        elif not bad and already:
            pass

    def on_remove_extension(self, ext: str) -> None:
        ext = normalize_extension(ext)
        before = ledger.load_extensions()
        if ext not in before:
            return
        after = ledger.remove_extensions([ext])
        self.refresh_extensions()
        self._rescan_after_settings_change()
        self.settingsChanged.emit()
        self._show_info(
            "已移除后缀",
            f"扫描文件夹时不再读取 .{ext} 文件（剩余 {len(after)} 个可识别后缀）",
        )

    def on_reset_extensions_clicked(self) -> None:
        ledger.reset_extensions()
        self.refresh_extensions()
        self._rescan_after_settings_change()
        self.settingsChanged.emit()
        self._show_success("已恢复默认后缀", f"已恢复内置的 {len(DEFAULT_MEDIA_EXTENSIONS)} 个视频/音频后缀")
        # 清掉用户在输入框里残留的非法内容，避免误解
        self.ext_edit.clear()

    def _rescan_after_settings_change(self) -> None:
        """层级或后缀改动后：先把不再匹配的等待行移出列表，再立即扫描补入新匹配的。"""
        try:
            self.drop_out_of_scope_waiting()
        except Exception:  # noqa: BLE001
            logger.exception("按新设置清理等待行失败")
        try:
            self.scan_now()
        except Exception:  # noqa: BLE001
            logger.exception("按新设置重新扫描失败")

    def drop_out_of_scope_waiting(self) -> int:
        """把「等待中」但已不符合当前层级/后缀设置的表格行移出列表；返回移出数量。

        只动等待中的行：运行中/已完成/失败/取消的保留（它们已经开始或结束，不受设置回溯影响）。
        """
        exts = ledger.load_extensions()
        depth = ledger.load_depth()
        folders = ledger.load_folders()
        removable: List[str] = []
        for row in range(self.task_table.rowCount()):
            status_item = self.task_table.item(row, 2)
            name_item = self.task_table.item(row, 0)
            if status_item is None or name_item is None:
                continue
            if status_item.text() != str(BatchTaskStatus.WAITING):
                continue
            path = name_item.toolTip()
            if not self._path_in_scope(path, exts, depth, folders):
                removable.append(path)
        for path in removable:
            row = self._find_row(path)
            if row >= 0:
                try:
                    # r19：已在调度器队列里等待的任务一并取消，避免移出行后仍在后台跑
                    self.batch_thread.stop_task(path)
                except Exception:  # noqa: BLE001
                    logger.exception("移出范围外等待任务失败：%s", path)
                self._remove_row(row)
        if removable:
            logger.info("读取设置变更：%d 个等待中的文件已不在范围内，移出列表", len(removable))
            self._refresh_batch_ui()
        return len(removable)

    @staticmethod
    def _path_in_scope(path: str, exts: List[str], depth: int, folders: List[str]) -> bool:
        """文件是否仍属于当前监听范围（某监听文件夹内、层级内、后缀被识别）。"""
        from videocaptioner.core.utils.auto_batch_scanner import is_recognized_media

        if not is_recognized_media(path, exts):
            return False
        try:
            p = os.path.normcase(os.path.abspath(path))
            for folder in folders:
                f = os.path.normcase(os.path.abspath(folder))
                if p == f or not p.startswith(f.rstrip("\\/") + os.sep):
                    continue
                rel = os.path.relpath(os.path.abspath(path), os.path.abspath(folder))
                levels = rel.count(os.sep)  # 根目录文件=0，第一层子目录=1…
                if depth <= 0 or levels <= depth:
                    return True
        except Exception:  # noqa: BLE001
            return False
        return False

    # ================================================================== 自动读取
    def _on_scan_timer(self) -> None:
        try:
            self.scan_now()
        except Exception:  # noqa: BLE001
            logger.exception("自动批量处理定时扫描失败")

    def scan_now(self) -> List[str]:
        """扫描全部监听文件夹（按当前层级与后缀设置），把未处理文件加入任务表；返回本次新加入的路径。

        若「自动开始」已开启，扫描后还有等待中的任务会自动开始处理。
        """
        self._last_scan_at = time.monotonic()
        # r19：等待中的文件如果已经从磁盘消失（被移走/改名/所在磁盘暂时不可用），把它移出列表并取消
        # 调度器里的排队项，避免之后派发时才发现文件不存在而失败；文件恢复后下次扫描会重新列出。
        for row in range(self.task_table.rowCount() - 1, -1, -1):
            status_item = self.task_table.item(row, 2)
            name_item = self.task_table.item(row, 0)
            if status_item is None or name_item is None:
                continue
            if status_item.text() != str(BatchTaskStatus.WAITING):
                continue
            path = name_item.toolTip()
            if path and not os.path.isfile(path):
                try:
                    self.batch_thread.stop_task(path)
                except Exception:  # noqa: BLE001
                    logger.exception("取消已消失文件对应的等待任务失败：%s", path)
                self._remove_row(row)
                logger.info("等待中的文件已不存在，移出任务列表：%s", path)
        processed = ledger.processed_keys()
        ignored = ledger.ignored_keys()
        reprocess = ledger.reprocess_keys()
        exts = ledger.load_extensions()
        depth = ledger.load_depth()
        added: List[str] = []
        for folder in ledger.load_folders():
            try:
                candidates = find_unprocessed_videos(
                    folder, processed, extensions=exts, max_depth=depth, ignored_keys=ignored
                )
            except Exception:  # noqa: BLE001
                logger.exception("扫描文件夹失败：%s", folder)
                continue
            for path in candidates:
                if self._find_row(path) >= 0:
                    continue
                # 历史遗留：视频之前已被处理过（【旧日】成片就在旁边）但不在记录表 → 补登记并跳过
                # r19：用户明确清除了该文件的记录（要求重新处理）时不补登记，直接当作未处理视频加入。
                try:
                    if ledger.normalize_key(path) not in reprocess:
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

        if getattr(self, "_paused", False) or self.batch_thread.is_paused:
            return 0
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
        """手动点击「开始处理」（暂停状态下为「继续处理」）：与批量处理页相同的反馈与入队逻辑。"""
        # r18：暂停状态下点「开始处理/继续处理」= 恢复（重新排队已暂停任务 + 继续派发等待中的任务）
        if getattr(self, "_paused", False) or self.batch_thread.is_paused:
            self.resume_processing()
            return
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
        # r18：自动开始开启 → 「暂停处理」不可用；关闭 → 恢复可用（此后可暂停包括自动开始加进来的任务）
        if checked and (getattr(self, "_paused", False) or self.batch_thread.is_paused):
            # 之前处于暂停状态：打开自动开始 = 交给自动开始接管，先把已暂停/等待的任务恢复
            self._set_paused_local(False)
            try:
                self.batch_thread.resume_all()
            except Exception:  # noqa: BLE001
                logger.exception("打开自动开始时恢复暂停任务失败")
        self.refresh_stats()
        self._refresh_pause_ui()
        if checked:
            # 打开开关时立即重扫一次：文件夹下只要还有未处理视频就开始
            self.scan_now()
            self._auto_start_waiting()

    def _auto_start_waiting(self, announce: bool = True) -> int:
        """自动开始：只有在开关开启且确实有等待任务时才入队并发提示（不会空扫描时反复提示）。"""
        if not self.auto_start_btn.isChecked():
            return 0
        if getattr(self, "_paused", False) or self.batch_thread.is_paused:
            # r18：暂停期间不自动入队/派发；恢复由「开始处理」统一处理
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
        if announce:
            self._show_success(
                "自动开始处理",
                f"发现 {len(pending_paths)} 个未处理视频，自动开始处理（同时最多 {concurrency} 个）",
            )
        return self._enqueue_waiting(concurrency)

    # ------------------------------------------------------------------ 记录表联动
    def on_task_completed(self, file_path: str) -> None:
        super().on_task_completed(file_path)
        self.refresh_stats()
        # r19：自动开始开启时，一个任务完成后立即补派下一个等待中的任务（不必等最多 4 秒后的下一次定时扫描）
        try:
            if self.auto_start_btn.isChecked():
                self._auto_start_waiting(announce=False)
        except Exception:  # noqa: BLE001
            logger.exception("任务完成后自动开始下一批失败")

    def on_task_error(self, file_path: str, error: str) -> None:
        super().on_task_error(file_path, error)
        # r19：错误处理只刷新本页统计（等待数/自动开始状态）
        try:
            self.refresh_stats()
        except Exception:  # noqa: BLE001
            pass

    def refresh_stats(self) -> None:
        try:
            folders = len(ledger.load_folders())
            records = ledger.processed_count()
        except Exception:  # noqa: BLE001
            folders, records = 0, 0
        waiting = self._waiting_count() if hasattr(self, "task_table") else 0
        queued = self.task_table.rowCount() if hasattr(self, "task_table") else 0
        auto = "开" if hasattr(self, "auto_start_btn") and self.auto_start_btn.isChecked() else "关"
        paused_flag = ""
        try:
            if getattr(self, "_paused", False) or self.batch_thread.is_paused:
                paused_flag = " · 已暂停（点「继续处理」恢复）"
        except Exception:  # noqa: BLE001
            pass
        text = self.tr(
            f"监听文件夹 {folders} 个 · 列表 {queued} 个视频（等待 {waiting}）· 已处理记录 {records} 条 · 自动开始：{auto} {paused_flag}".rstrip()
        )
        if hasattr(self, "stats_label"):
            self.stats_label.setText(text)
        try:
            self.records_button.setText(self.tr(f"查看处理记录（{records}）"))
        except Exception:  # noqa: BLE001
            pass
        self._update_settings_summary()

    def on_view_records_clicked(self) -> None:
        try:
            dlg = ProcessedRecordsDialog(self.window())
            dlg.exec_()
        except Exception:  # noqa: BLE001
            logger.exception("打开处理记录表失败")

    def on_clear_records_clicked(self) -> int:
        """清空全部已处理记录（保留原有确认框）。返回清掉的记录条数（取消/为空时为 0）。"""
        count = ledger.processed_count()
        if count == 0:
            self._show_info("处理记录为空", "当前没有已处理视频记录")
            return 0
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
                return 0
        except Exception:  # noqa: BLE001
            logger.exception("显示清空记录确认框失败")
        # r19：清空记录 = 这些原片重新当作未处理视频；同时解除「删除所选」留下的忽略标记，
        # 否则被忽略的文件即使记录清空了也不会重新出现在任务表里（与确认框的说明不符）。
        cleared_ignored = ledger.clear_ignored()
        removed = ledger.clear_processed()
        # 列表里已经显示为「已完成」的行同样重置为等待中，可立即重新处理（与「清除所选记录」一致）
        reset = self._reset_completed_rows()
        self.refresh_stats()
        self._show_info(
            "处理记录已清空",
            f"已清空 {removed} 条记录"
            + (f"，并恢复 {cleared_ignored} 个之前忽略的文件" if cleared_ignored else "")
            + (f"，{reset} 个已完成任务已重置为等待中" if reset else ""),
        )
        # 立即重扫：把原片重新列入任务表（之前被忽略的也一并列出）。自动开始开启时新列出的任务照常由自动开始接管。
        try:
            self.scan_now()
            self._refresh_batch_ui()
        except Exception:  # noqa: BLE001
            logger.exception("清空处理记录后重新扫描失败")
        return removed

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

    def hideEvent(self, event) -> None:  # noqa: N802
        """r17：离开页面（切换页面 / 最小化到托盘 / 关闭）时，记住此刻的设置面板折叠状态，下次进入照此恢复。"""
        try:
            if hasattr(self, "settings_body"):
                ledger.save_settings_collapsed(bool(getattr(self, "_settings_collapsed", False)))
        except Exception:  # noqa: BLE001
            logger.exception("离开页面时保存折叠状态失败")
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            if self._scan_timer is not None:
                self._scan_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
