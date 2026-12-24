from typing import List, Optional, Union

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QCompleter
from qfluentwidgets import EditableComboBox, SettingCard
from qfluentwidgets.common.config import ConfigItem, qconfig


class EditComboBoxSettingCard(SettingCard):
    """可编辑的下拉框设置卡片"""

    currentTextChanged = pyqtSignal(str)

    def __init__(
        self,
        configItem: ConfigItem,
        icon: Union[str, QIcon],
        title: str,
        content: Optional[str] = None,
        items: Optional[List[str]] = None,
        parent=None,
        enable_picker: bool = False,
        provider: str = "",
    ):
        super().__init__(icon, title, content, parent)

        self.configItem = configItem
        self.items = items or []
        self._provider = provider or ""

        # 创建可编辑的组合框
        self.comboBox = EditableComboBox(self)
        for item in self.items:
            self.comboBox.addItem(item)

        # 设置搜索功能
        self._setupCompleter()

        # 设置布局
        self.hBoxLayout.addWidget(self.comboBox, 1, Qt.AlignRight)  # type: ignore
        self.hBoxLayout.addSpacing(16)

        # 设置最小宽度
        self.comboBox.setMinimumWidth(280)

        # 设置初始值
        self.setValue(qconfig.get(configItem))

        # 连接信号
        self.comboBox.currentTextChanged.connect(self.__onTextChanged)
        configItem.valueChanged.connect(self.setValue)

        # r7：可搜索、按分类分组的模型选择器（设置页 LLM「模型」卡片开启）
        self._picker_button = None
        if enable_picker:
            try:
                from videocaptioner.ui.components.ModelPickerDialog import (
                    enable_model_picker,
                )

                self._picker_button = enable_model_picker(self, provider=self._provider)
            except Exception:  # noqa: BLE001 - 选择器失败不能阻断设置页
                import logging

                logging.getLogger("model_picker").exception("挂载模型选择器失败")

    def _setupCompleter(self):
        """设置搜索自动完成功能"""
        if not self.items:
            return

        completer = QCompleter(self.items, self)
        completer.setCaseSensitivity(Qt.CaseInsensitive)  # type: ignore # 不区分大小写
        completer.setFilterMode(Qt.MatchContains)  # type: ignore # 包含匹配
        self.comboBox.setCompleter(completer)

    def __onTextChanged(self, text: str):
        """当文本改变时触发"""
        self.setValue(text)
        self.currentTextChanged.emit(text)

    def setValue(self, value: str):
        """设置值"""
        qconfig.set(self.configItem, value)
        self.comboBox.setText(value)

    def addItems(self, items: List[str]):
        """添加选项"""
        for item in items:
            self.comboBox.addItem(item)
        self.items.extend(items)
        self._setupCompleter()

    def setItems(self, items: List[str]):
        """重新设置选项列表"""
        self.comboBox.clear()
        self.items = items
        for item in items:
            self.comboBox.addItem(item)
        self._setupCompleter()

    def setModelCandidates(self, models: List[str], keep_current: bool = True) -> None:
        """r7：替换候选模型列表（去重、忽略空串）。

        keep_current=True 时保持当前文本不变，并把当前文本（若非空且不在列表里）
        保留在候选中，避免刷新后把用户手输的模型清掉；不会触发 currentTextChanged。
        """
        current = self.comboBox.currentText().strip()
        seen = set()
        cleaned: List[str] = []
        for m in models or []:
            if not isinstance(m, str):
                continue
            key = m.strip()
            if key and key not in seen:
                seen.add(key)
                cleaned.append(key)
        if keep_current and current and current not in seen:
            cleaned.insert(0, current)
        self.comboBox.blockSignals(True)
        try:
            self.comboBox.clear()
            self.items = list(cleaned)
            for item in cleaned:
                self.comboBox.addItem(item)
            if keep_current:
                self.comboBox.setCurrentText(current)
            self._setupCompleter()
        finally:
            self.comboBox.blockSignals(False)
