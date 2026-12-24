"""r7：可搜索、按分类分组的 LLM 模型选择器（类似 Jet Hub 的模型选择）。

用法::

    from videocaptioner.ui.components.ModelPickerDialog import ModelPickerDialog
    chosen = ModelPickerDialog.pick(models, current=current, parent=self, provider=provider)

也可以给设置页里的 ``EditComboBoxSettingCard`` 一键挂上「选择…」按钮::

    from videocaptioner.ui.components.ModelPickerDialog import enable_model_picker
    enable_model_picker(card, provider)
"""

from __future__ import annotations

from typing import Iterable, List, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from videocaptioner.core.llm.model_catalog import (
    categorize,
    filter_models,
    group_models,
    load_model_list,
    load_recent_models,
    push_recent_model,
    short_name,
)
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("model_picker")

_ROLE_MODEL = Qt.UserRole + 1
_ROLE_GROUP = Qt.UserRole + 2
_SEARCH_DEBOUNCE_KEY = "_picker_search_seq"


def _dedupe(models: Iterable[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for m in models or []:
        if not isinstance(m, str):
            continue
        key = m.strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


class ModelPickerDialog(QDialog):
    """按分类分组、可搜索的模型选择弹窗。

    * 顶部：搜索框（实时过滤）+ 分类下拉（全部 / 各分类）；
    * 中间：QListWidget，分类标题项不可选，条目显示 short_name、tooltip 为完整 id；
    * 底部：计数「共 N 个模型 / 已筛出 M 个」+ 取消/确定；双击或回车确认、Esc 取消。
    """

    def __init__(
        self,
        models: List[str],
        current: str = "",
        parent=None,
        provider: str = "",
        fetch_hint: str = "",
    ):
        super().__init__(parent)
        self.setWindowTitle(self.tr("选择模型"))
        self.setModal(True)
        self.resize(560, 620)
        self._all_models: List[str] = _dedupe(models)
        self._current: str = (current or "").strip()
        self._provider = provider or ""
        self._fetch_hint = fetch_hint or ""
        self._selection: Optional[str] = self._current or None
        self._visible_models: List[str] = []

        self._build_ui()
        self._refresh_category_combo()
        self._apply_filter()

    # ---------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 12)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.searchEdit = _SearchEdit(self)
        self.searchEdit.setPlaceholderText(self.tr("搜索模型…（支持按名字或 provider/ 前缀）"))
        self.searchEdit.setClearButtonEnabled(True)
        self.searchEdit.setMinimumHeight(34)
        top.addWidget(self.searchEdit, 1)

        self.categoryCombo = QComboBox(self)
        self.categoryCombo.setMinimumWidth(170)
        self.categoryCombo.setMinimumHeight(34)
        top.addWidget(self.categoryCombo, 0)
        root.addLayout(top)

        self.statusLabel = QLabel(self)
        self.statusLabel.setStyleSheet("color: #888888; font-size: 12px;")
        root.addWidget(self.statusLabel)

        self.listWidget = QListWidget(self)
        self.listWidget.setAlternatingRowColors(False)
        self.listWidget.setUniformItemSizes(True)
        self.listWidget.setSelectionMode(QAbstractItemView.SingleSelection)
        self.listWidget.setMouseTracking(True)
        self.listWidget.setStyleSheet(
            "QListWidget::item:disabled { color: #4c8dff; font-weight: bold; }"
        )
        root.addWidget(self.listWidget, 1)

        bottom = QHBoxLayout()
        self.countLabel = QLabel(self)
        self.countLabel.setStyleSheet("color: #888888; font-size: 12px;")
        bottom.addWidget(self.countLabel, 1)
        self.cancelButton = QPushButton(self.tr("取消"), self)
        self.okButton = QPushButton(self.tr("确定"), self)
        self.okButton.setDefault(True)
        bottom.addWidget(self.cancelButton)
        bottom.addWidget(self.okButton)
        root.addLayout(bottom)

        self.searchEdit.textChanged.connect(self._on_search_changed)
        self.searchEdit.returnPressed.connect(self._on_enter_pressed)
        self.categoryCombo.currentIndexChanged.connect(self._apply_filter)
        self.listWidget.currentItemChanged.connect(self._on_current_item_changed)
        self.listWidget.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.cancelButton.clicked.connect(self.reject)
        self.okButton.clicked.connect(self._confirm)
        self.searchEdit.setFocus()

    # ---------------------------------------------------------------- data
    @property
    def selected_model(self) -> str:
        item = self.listWidget.currentItem()
        if item is not None:
            model = item.data(_ROLE_MODEL)
            if isinstance(model, str) and model:
                return model
        return self._selection or ""

    def _refresh_category_combo(self) -> None:
        self.categoryCombo.blockSignals(True)
        self.categoryCombo.clear()
        self.categoryCombo.addItem(self.tr("全部分类"), "")
        for category, _models in group_models(self._all_models):
            self.categoryCombo.addItem(category, category)
        self.categoryCombo.blockSignals(False)

    def _on_search_changed(self, _text: str) -> None:
        self._apply_filter()

    def _current_filter(self) -> tuple:
        query = self.searchEdit.text().strip()
        category = self.categoryCombo.currentData() or ""
        return query, category

    def _apply_filter(self, *_args) -> None:
        query, category = self._current_filter()
        filtered = filter_models(self._all_models, query)
        if category:
            filtered = [m for m in filtered if categorize(m) == category]

        self.listWidget.blockSignals(True)
        self.listWidget.clear()
        visible: List[str] = []
        if not self._all_models:
            hint = self._fetch_hint or self.tr(
                "还没有模型列表：请先点上方「检查连接」拉取模型，之后这里会出现可选模型。"
            )
            item = QListWidgetItem(self.tr("（暂无模型）") + " " + hint)
            item.setFlags(Qt.NoItemFlags)
            item.setData(_ROLE_GROUP, True)
            self.listWidget.addItem(item)
        else:
            for group_name, models in group_models(filtered):
                header = QListWidgetItem(f"{group_name}（{len(models)}）")
                header.setFlags(Qt.NoItemFlags)
                header.setData(_ROLE_GROUP, True)
                header.setToolTip(self.tr(f"{group_name} 分类，共 {len(models)} 个模型"))
                self.listWidget.addItem(header)
                for model in models:
                    text = short_name(model)
                    item = QListWidgetItem("    " + text)
                    item.setData(_ROLE_MODEL, model)
                    item.setToolTip(model)
                    self.listWidget.addItem(item)
                    visible.append(model)
            if not filtered:
                item = QListWidgetItem(self.tr("没有匹配的模型，换个关键词试试"))
                item.setFlags(Qt.NoItemFlags)
                item.setData(_ROLE_GROUP, True)
                self.listWidget.addItem(item)
        self._visible_models = visible

        # 恢复选中：优先当前选中项，其次初始 current
        target = self._selection if self._selection in visible else None
        if target is None and self._current in visible:
            target = self._current
        if target is not None:
            for row in range(self.listWidget.count()):
                it = self.listWidget.item(row)
                if it is not None and it.data(_ROLE_MODEL) == target:
                    self.listWidget.setCurrentRow(row)
                    self.listWidget.scrollToItem(it)
                    break
        self.listWidget.blockSignals(False)

        total = len(self._all_models)
        shown = len(visible)
        if total:
            self.statusLabel.setText(
                self.tr(f"共 {total} 个模型，当前显示 {shown} 个")
            )
        else:
            self.statusLabel.setText(self.tr("暂无模型"))
        self.countLabel.setText(f"已筛选 {shown} / {total}")
        current_model = self.selected_model
        self.okButton.setEnabled(bool(current_model) and current_model in visible if total else False)

    def _on_current_item_changed(self, current, _previous) -> None:
        if current is None:
            return
        model = current.data(_ROLE_MODEL)
        if isinstance(model, str) and model:
            self._selection = model
        self.okButton.setEnabled(bool(self.selected_model))

    def _on_item_double_clicked(self, item) -> None:
        if item is None:
            return
        model = item.data(_ROLE_MODEL)
        if isinstance(model, str) and model:
            self._selection = model
            self._confirm()

    def _on_enter_pressed(self) -> None:
        if not self._visible_models:
            return
        item = self.listWidget.currentItem()
        if item is None or not item.data(_ROLE_MODEL):
            # 没有选中：选第一条
            for row in range(self.listWidget.count()):
                it = self.listWidget.item(row)
                if it is not None and it.data(_ROLE_MODEL):
                    self.listWidget.setCurrentRow(row)
                    break
        if self.selected_model:
            self._confirm()

    def _confirm(self) -> None:
        if not self.selected_model:
            return
        self.accept()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._on_enter_pressed()
            return
        super().keyPressEvent(event)

    @classmethod
    def pick(
        cls,
        models: List[str],
        current: str = "",
        parent=None,
        provider: str = "",
        fetch_hint: str = "",
    ) -> Optional[str]:
        dlg = cls(models, current=current, parent=parent, provider=provider, fetch_hint=fetch_hint)
        if dlg.exec_() == QDialog.Accepted:
            chosen = dlg.selected_model
            return chosen or None
        return None


class _SearchEdit(QLineEdit):
    """捕获回车/上下键由弹窗处理（搜索框里回车=确认当前项）。"""

    def __init__(self, dialog: ModelPickerDialog):
        super().__init__(dialog)
        self._dialog = dialog

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Down, Qt.Key_Up):
            self._dialog.listWidget.setFocus()
            self._dialog.listWidget.keyPressEvent(event)
            return
        super().keyPressEvent(event)


# ------------------------------------------------------------------ 集成到 EditComboBoxSettingCard


def enable_model_picker(card, provider: str = "", tooltip: str = "") -> QPushButton:
    """给 EditComboBoxSettingCard 加一个「选择…」按钮（幂等：重复调用返回同一个按钮）。

    点击打开 ModelPickerDialog：候选 = card.items ∪ load_model_list(provider) ∪ load_recent_models(provider)。
    确认后 ``card.comboBox.setCurrentText(model)``（走卡片既有逻辑写配置），并记住最近使用。
    """
    existing = getattr(card, "_model_picker_button", None)
    if existing is not None:
        return existing
    from qfluentwidgets import PushButton

    button = PushButton(card.tr("选择…"), card)
    button.setToolTip(tooltip or card.tr("打开可搜索、按分类分组的模型选择器"))
    button.setFixedHeight(32)
    try:
        layout = card.hBoxLayout
        # 放在 comboBox 左侧：先找 comboBox 的索引
        idx = layout.indexOf(card.comboBox)
        layout.insertWidget(idx, button, 0, Qt.AlignRight)
    except Exception:  # noqa: BLE001
        layout.addWidget(button)

    def _on_clicked() -> None:
        models = _dedupe(list(getattr(card, "items", []) or []))
        latest = load_model_list(provider)
        if latest:
            models = _dedupe(latest + models)
        recent = load_recent_models(provider)
        if recent:
            models = _dedupe(recent + models)
        current = card.comboBox.currentText().strip()
        chosen = ModelPickerDialog.pick(
            models,
            current=current,
            parent=card.window() or card,
            provider=provider,
        )
        if chosen:
            try:
                if chosen not in getattr(card, "items", []):
                    card.items.append(chosen)
                card.comboBox.setCurrentText(chosen)
            except Exception:  # noqa: BLE001
                logger.exception("设置选中模型失败")
            try:
                push_recent_model(provider, chosen)
            except Exception:  # noqa: BLE001
                logger.debug("记录最近模型失败", exc_info=True)

    button.clicked.connect(_on_clicked)
    card._model_picker_button = button  # type: ignore[attr-defined]
    return button
