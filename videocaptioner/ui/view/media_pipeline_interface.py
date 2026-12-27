"""网盘链接 → 自动下载/解压 → 字幕 → AV1 —— 新页面（r25 初版）。

页面结构（自上而下）：
1. 标题 + 说明
2. 链接输入框（多行，可粘贴多条链接/分享口令）
3. 选项行：下载目录（选择）、下载方式（自动/官方CLI/第三方/官方GUI）、
   ASR 与字幕选项（启用字幕、LLM 优化/翻译、字幕样式）、AV1 选项（cq、编码器自动硬件优先）、
   完成后动作（打开解压目录 / 打开成片）
4. 按钮行：开始处理 / 停止；账号登录（夸克 Cookie 输入）
5. 任务表：链接（平台+ID）、状态、进度、消息
6. 底部：依赖状态提示（ffmpeg / 7z / bdpan / Cookie）
"""

from __future__ import annotations

import os
from typing import Dict, Optional

from PyQt5.QtCore import QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBoxBase,
    PlainTextEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SpinBox,
    SubtitleLabel,
    TableWidget,
    ToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from videocaptioner.core.media_pipeline.link_parse import parse_links
from videocaptioner.core.media_pipeline.models import (
    PipelineSettings,
    PipelineStatus,
)
from videocaptioner.core.media_pipeline.secrets import QUARK_COOKIE, protection_scheme, set_secret
from videocaptioner.core.media_pipeline.tool_finder import tool_report
from videocaptioner.ui.thread.media_pipeline_thread import MediaPipelineThread

DOWNLOAD_METHODS = [
    ("自动（推荐：官方CLI → 第三方 → 官方GUI）", "auto"),
    ("百度官方 CLI bdpan（OAuth）", "official"),
    ("第三方（百度 BaiduPCS-Go / 夸克 Cookie 接口）", "third_party"),
    ("官方 GUI 回退（打开链接，手动下完点继续）", "official_gui"),
]

COL_LINK, COL_STATUS, COL_PROGRESS, COL_MESSAGE = range(4)


class QuarkCookieDialog(MessageBoxBase):
    """粘贴夸克浏览器 Cookie（等同登录态）：本地加密保存。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.titleLabel = SubtitleLabel("夸克网盘账号（Cookie）", self)
        self.viewLayout.addWidget(self.titleLabel)
        tip = BodyLabel(
            "夸克第三方下载需要浏览器里已登录网盘的完整 Cookie。\n"
            "获取方法：浏览器登录 pan.quark.cn → F12 → Network → 任意一个 drive-pc.quark.cn 请求 → "
            "复制请求头 Cookie 整行。\n"
            "Cookie 等同账号登录态，只保存在本机（Windows DPAPI 按当前用户加密）。",
            self,
        )
        tip.setWordWrap(True)
        self.viewLayout.addWidget(tip)
        self.edit = PlainTextEdit(self)
        self.edit.setPlaceholderText("粘贴 Cookie …")
        self.edit.setMinimumHeight(110)
        self.viewLayout.addWidget(self.edit)
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(560)

    def validate(self) -> bool:
        self._value = self.edit.toPlainText().strip()
        return bool(self._value)


class ArchivePasswordDialog(MessageBoxBase):
    """解压码输入框：默认遮罩，回车/确定提交；最多重试由上层处理。"""

    def __init__(self, path_name: str, parent=None):
        super().__init__(parent)
        self.titleLabel = SubtitleLabel("需要解压码", self)
        self.viewLayout.addWidget(self.titleLabel)
        msg = BodyLabel(f"压缩包已加密：{path_name}\n请输入解压码：", self)
        msg.setWordWrap(True)
        self.viewLayout.addWidget(msg)
        self.edit = LineEdit(self)
        self.edit.setPlaceholderText("解压码")
        self.viewLayout.addWidget(self.edit)
        self.yesButton.setText("解压")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(420)

    def validate(self) -> bool:
        return True


class MediaPipelineInterface(QWidget):
    """网盘流水线页面（导航项：网盘流水线）。"""

    # 供测试/外部观察
    tasksChanged = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("mediaPipelineInterface")
        self.setWindowTitle(self.tr("网盘流水线"))
        self._thread: Optional[MediaPipelineThread] = None
        self._rows: Dict[str, int] = {}
        self._progress_bars: Dict[str, ProgressBar] = {}
        self._settings_saved = self._load_cfg()
        self._setup_ui()
        self._refresh_environment_hint()

    # ------------------------------------------------------------------ 页面自身小配置（独立 JSON，不动 settings.json 的全局 Config）
    @staticmethod
    def _ui_settings_path():
        from videocaptioner.config import APPDATA_PATH

        return APPDATA_PATH / "media_pipeline" / "ui_settings.json"

    def _load_cfg(self) -> dict:
        import json

        try:
            p = self._ui_settings_path()
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:  # noqa: BLE001
            pass
        return {}

    def _save_cfg(self) -> None:
        import json

        data = {
            "download_dir": self.dir_edit.text().strip(),
            "download_method": DOWNLOAD_METHODS[self.method_combo.currentIndex()][1],
            "av1_cq": int(self.cq_spin.value()),
            "open_extract_dir": self.open_extract_check.isChecked(),
            "open_result_file": self.open_result_check.isChecked(),
        }
        try:
            p = self._ui_settings_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(p)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ UI
    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = SubtitleLabel(self.tr("网盘流水线"), self)
        header.addWidget(title)
        header.addStretch()
        # 说明按钮放在页面顶部（标题右侧），点开是完整使用说明：两个网盘的登录、怎么用、这页能干什么
        self.help_btn = PushButton(FIF.HELP, self.tr("说明"), self)
        self.help_btn.setToolTip("打开使用说明：百度/夸克账号登录、页面用法与主要功能")
        self.help_btn.clicked.connect(self.onShowHelp)
        header.addWidget(self.help_btn)
        self.login_btn = PushButton(FIF.FINGERPRINT, self.tr("夸克账号登录"), self)
        self.login_btn.clicked.connect(self.onQuarkLogin)
        header.addWidget(self.login_btn)
        root.addLayout(header)

        hint = CaptionLabel(
            self.tr("粘贴百度网盘 / 夸克网盘分享链接（可多条、可带提取码或整段分享口令）→ 自动下载 → 解压（假后缀/密码包/分卷/嵌套）→ 找视频 → 字幕 → 烧录并转 AV1。"),
            self,
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.links_edit = PlainTextEdit(self)
        self.links_edit.setMinimumHeight(96)
        self.links_edit.setPlaceholderText(
            "例如：\nhttps://pan.baidu.com/s/1xxxxxxxx?pwd=abcd\nhttps://pan.quark.cn/s/abcdef123456 提取码：wxyz"
        )
        root.addWidget(self.links_edit)

        # 选项行 1：目录 + 下载方式 + AV1 cq
        opt1 = QHBoxLayout()
        opt1.setSpacing(8)
        opt1.addWidget(BodyLabel("保存到：", self))
        self.dir_edit = LineEdit(self)
        self.dir_edit.setPlaceholderText("选择或输入一个下载目录")
        self.dir_edit.setText(str(self._settings_saved.get("download_dir") or ""))
        opt1.addWidget(self.dir_edit, 1)
        self.dir_btn = ToolButton(FIF.FOLDER, self)
        self.dir_btn.clicked.connect(self._choose_dir)
        opt1.addWidget(self.dir_btn)
        opt1.addWidget(BodyLabel("下载方式：", self))
        self.method_combo = ComboBox(self)
        for label, _ in DOWNLOAD_METHODS:
            self.method_combo.addItem(label)
        saved_method = str(self._settings_saved.get("download_method") or "auto")
        idx = next((i for i, (_, k) in enumerate(DOWNLOAD_METHODS) if k == saved_method), 0)
        self.method_combo.setCurrentIndex(idx)
        opt1.addWidget(self.method_combo, 1)
        root.addLayout(opt1)

        # 选项行 2：字幕选项 + AV1参数
        opt2 = QHBoxLayout()
        opt2.setSpacing(8)
        self.subtitle_check = CheckBox("生成字幕并烧录", self)
        self.subtitle_check.setChecked(True)
        opt2.addWidget(self.subtitle_check)
        self.llm_check = CheckBox("LLM 优化/翻译（跟随设置页）", self)
        self.llm_check.setChecked(False)
        opt2.addWidget(self.llm_check)
        self.open_extract_check = CheckBox("解压后打开目录", self)
        self.open_extract_check.setChecked(bool(self._settings_saved.get("open_extract_dir", True)))
        opt2.addWidget(self.open_extract_check)
        self.open_result_check = CheckBox("完成后打开成片", self)
        self.open_result_check.setChecked(bool(self._settings_saved.get("open_result_file", False)))
        opt2.addWidget(self.open_result_check)
        opt2.addStretch()
        opt2.addWidget(BodyLabel("AV1 CQ：", self))
        self.cq_spin = SpinBox(self)
        self.cq_spin.setRange(1, 51)
        self.cq_spin.setValue(int(self._settings_saved.get("av1_cq", 36)))
        self.cq_spin.setToolTip("NVENC 恒定质量 cq：越小画质越高文件越大（建议 30–38，36 肉眼无损常用）")
        opt2.addWidget(self.cq_spin)
        root.addLayout(opt2)

        # 按钮行
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.start_btn = PrimaryPushButton(FIF.PLAY, self.tr("开始处理"), self)
        self.start_btn.clicked.connect(self.on_start)
        btn_row.addWidget(self.start_btn)
        self.stop_btn = PushButton(FIF.PAUSE, self.tr("停止"), self)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.on_stop)
        btn_row.addWidget(self.stop_btn)
        self.clear_btn = PushButton(FIF.BROOM, self.tr("清空列表"), self)
        self.clear_btn.clicked.connect(self.on_clear)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch()
        root.addLayout(btn_row)

        # 依赖状态单独一行（放在按钮行里会被右侧挤到截断，见 r25 真窗口截图 gui_empty_page）
        self.env_label = CaptionLabel("", self)
        self.env_label.setWordWrap(True)
        root.addWidget(self.env_label)

        # 任务表
        self.table = TableWidget(self)
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["链接", "状态", "进度", "消息"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(COL_LINK, QHeaderView.Interactive)
        hdr.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(COL_PROGRESS, QHeaderView.Fixed)
        hdr.setSectionResizeMode(COL_MESSAGE, QHeaderView.Stretch)
        self.table.setColumnWidth(COL_LINK, 360)
        self.table.setColumnWidth(COL_PROGRESS, 120)
        root.addWidget(self.table, 1)

        footer = CaptionLabel(
            self.tr("提示：百度走 官方CLI bdpan → 第三方 BaiduPCS-Go → 官方GUI回退；夸克走第三方 Cookie 接口（SVIP 可满速）。遇到加密压缩包会弹窗输入解压码。"),
            self,
        )
        footer.setWordWrap(True)
        root.addWidget(footer)

    # ------------------------------------------------------------------ 交互
    def _choose_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择保存目录", self.dir_edit.text().strip() or os.path.expanduser("~"))
        if d:
            self.dir_edit.setText(os.path.normpath(d))

    def _refresh_environment_hint(self) -> None:
        rep = tool_report()
        missing = []
        if not rep.get("ffmpeg"):
            missing.append("ffmpeg")
        if not rep.get("7z"):
            missing.append("7-Zip")
        parts = ["ffmpeg ✓" if rep.get("ffmpeg") else "ffmpeg ✗", "7z ✓" if rep.get("7z") else "7z ✗"]
        parts.append("bdpan ✓" if rep.get("bdpan") else "bdpan ✗(百度官方CLI未装→第三方/回退)")
        parts.append(f"Cookie保护:{protection_scheme()}")
        text = "依赖：" + " · ".join(parts)
        if missing:
            text += f"  ⚠ 缺少 {', '.join(missing)}"
        self.env_label.setText(text)

    def onQuarkLogin(self) -> None:
        dlg = QuarkCookieDialog(self)
        if dlg.exec():
            val = getattr(dlg, "_value", "").strip()
            if val:
                strong = set_secret(QUARK_COOKIE, val)
                InfoBar.success(title="已保存", content="夸克 Cookie 已保存（" + ("DPAPI 加密" if strong else "本机混淆存储") + "）", parent=self, position=InfoBarPosition.TOP, duration=2500)
                self._refresh_environment_hint()

    # ------------------------------------------------------------------ 说明
    def onShowHelp(self) -> None:
        """打开「说明」对话框（页面顶部按钮）：两个网盘的登录、页面用法、主要功能。"""
        from videocaptioner.ui.components.PipelineHelpDialog import PipelineHelpDialog

        self.help_dialog = PipelineHelpDialog(self)
        self.help_dialog.exec()


    def _is_running(self) -> bool:
        return self._thread is not None and self._thread.is_running()

    def on_start(self) -> None:
        if self._is_running():
            InfoBar.warning(title="", content="已有任务在进行", parent=self, position=InfoBarPosition.TOP, duration=1800)
            return
        text = self.links_edit.toPlainText()
        links = parse_links(text)
        if not links:
            InfoBar.warning(title="", content="没有识别到百度网盘/夸克网盘分享链接", parent=self, position=InfoBarPosition.TOP, duration=2500)
            return
        if not self.dir_edit.text().strip():
            InfoBar.warning(title="", content="请先选择保存目录", parent=self, position=InfoBarPosition.TOP, duration=2500)
            return
        # 清掉上一轮已完成/失败的行，避免重复；保留仍在跑的（这里已确认没在跑）
        self.table.setRowCount(0)
        self._rows.clear()
        self._progress_bars.clear()
        settings = self._build_settings()
        self._save_cfg()
        self._thread = MediaPipelineThread(self)
        self._thread.event.connect(self._on_event)
        self._thread.passwordRequest.connect(self._on_password_request)
        tasks = self._thread.start_tasks(links, settings)
        # 最多保留前 40 行在表格里，避免一次粘贴几百条把界面拖慢
        for t in tasks[:40]:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._rows[t.id] = row
            self.table.setItem(row, COL_LINK, QTableWidgetItem(f"{t.link.netdisk.label} {t.link.share_id}"))
            self.table.setItem(row, COL_STATUS, QTableWidgetItem(str(PipelineStatus.WAITING)))
            bar = ProgressBar(self)
            bar.setValue(0)
            self._progress_bars[t.id] = bar
            self.table.setCellWidget(row, COL_PROGRESS, bar)
            self.table.setItem(row, COL_MESSAGE, QTableWidgetItem("等待中…"))
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.tasksChanged.emit()

    def _build_settings(self) -> PipelineSettings:
        s = PipelineSettings()
        s.download_dir = self.dir_edit.text().strip()
        s.download_method = DOWNLOAD_METHODS[self.method_combo.currentIndex()][1]
        s.subtitle_enable = self.subtitle_check.isChecked()
        s.subtitle_need_llm = self.llm_check.isChecked()
        s.av1_cq = int(self.cq_spin.value())
        s.open_extract_dir = self.open_extract_check.isChecked()
        s.open_result_file = self.open_result_check.isChecked()
        try:
            from videocaptioner.ui.common.config import cfg

            s.subtitle_style = str(cfg.subtitle_style_name.value or "default")
            s.subtitle_layout = cfg.subtitle_layout.value.value if hasattr(cfg.subtitle_layout.value, "value") else "原文在上"
            # 勾了「LLM 优化/翻译」时，具体做哪些跟随设置页（NeedOptimize / NeedTranslate）
            if s.subtitle_need_llm:
                s.subtitle_optimize = bool(cfg.need_optimize.value)
                s.subtitle_translate = bool(cfg.need_translate.value)
        except Exception:  # noqa: BLE001
            pass
        return s

    def on_stop(self) -> None:
        if self._thread is not None:
            self._thread.stop()
            InfoBar.info(title="", content="正在停止（等待当前步骤结束）…", parent=self, position=InfoBarPosition.TOP, duration=1800)

    def on_clear(self) -> None:
        if self._is_running():
            InfoBar.warning(title="", content="任务进行中，先停止再清空", parent=self, position=InfoBarPosition.TOP, duration=1800)
            return
        self.table.setRowCount(0)
        self._rows.clear()
        self._progress_bars.clear()

    # ------------------------------------------------------------------ 事件
    def _on_event(self, ev: dict) -> None:
        etype = ev.get("type")
        tid = ev.get("id")
        row = self._rows.get(tid)
        if row is None:
            return
        if etype == "task_update":
            st = ev.get("status")
            self.table.setItem(row, COL_STATUS, QTableWidgetItem(str(st)))
            bar = self._progress_bars.get(tid)
            if bar is not None:
                bar.setValue(int(ev.get("progress", 0)))
            self.table.setItem(row, COL_MESSAGE, QTableWidgetItem(str(ev.get("message", ""))))
        elif etype == "task_log":
            pass
        elif etype == "task_done":
            ok = ev.get("ok")
            if ok:
                msg = "完成"
            elif ev.get("cancelled"):
                msg = "已取消"
            else:
                msg = "失败：" + str(ev.get("error", ""))[:200]
            self.table.setItem(row, COL_MESSAGE, QTableWidgetItem(msg))
            # 全部结束恢复按钮
            QTimer.singleShot(50, self._after_done)
        self.tasksChanged.emit()

    def _after_done(self) -> None:
        if not self._is_running():
            self.start_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)

    def _on_password_request(self, task_id: str, path: str, header_enc: bool, box: object) -> None:
        dlg = ArchivePasswordDialog(os.path.basename(path), self)
        value: Optional[str] = None
        if dlg.exec():
            t = getattr(dlg, "edit", None)
            value = t.text().strip() if t is not None else ""
        # 通过线程对象释放等待
        if self._thread is not None:
            self._thread.release_password(task_id, value)

    def shutdown(self) -> None:
        """应用退出时停掉流水线（由主窗口托盘退出调用）。"""
        try:
            if self._thread is not None:
                self._thread.stop()
        except Exception:  # noqa: BLE001
            pass
