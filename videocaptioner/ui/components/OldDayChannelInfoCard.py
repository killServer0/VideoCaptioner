"""「旧日专用通道」说明卡片（可折叠）。

默认只占一张普通卡片的高度（70px）：图标 + 标题「自动填入网关地址与 API Key」+ 一行提示 +
右侧「从本机 DSH 读取」按钮与展开箭头。点击卡片头部（或箭头）一次展开显示说明正文
（API 请求地址 / API Key 从哪拿），再点一次收起。展开正文的高度按当前宽度逐段计算；
高度变化时发出 ``expandedChanged`` 信号，外层 SettingInterface 据此重新调整所在
SettingCardGroup 高度并重排后续卡片。

为什么不直接用 qfluentwidgets 的 ExpandGroupSettingCard：实测它在 ExpandLayout（SettingCardGroup
的布局）里收起动画结束后高度回不到卡片头的高度（残留展开高度），且正文内嵌滚动区与说明卡
的按宽度换行配合不稳定。所以这里自己实现一个轻量的折叠卡片。
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QWidget
from qfluentwidgets import BodyLabel, CardWidget, StrongBodyLabel
from qfluentwidgets import FluentIcon as FIF

HEADER_HEIGHT = 70
PADDING_X = 18
PADDING_TOP = 14
PADDING_BOTTOM = 14
GAP = 6
SECTION_GAP = 12


class OldDayChannelInfoCard(CardWidget):
    """可折叠的「旧日专用通道」说明卡片。"""

    expandedChanged = pyqtSignal(bool)  # 折叠/展开或展开态下宽度变化导致高度变化

    _INITIAL_INNER_WIDTH = 860  # 尚未有真实宽度时，估算换行高度用的正文宽度

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("oldDayChannelInfoCard")
        self._expanded = False
        self._action_widget: Optional[QWidget] = None
        self._blocks: List[Tuple[QLabel, int]] = []  # (label, extra spacing before)
        self._body_width_used = self._INITIAL_INNER_WIDTH

        # ---------------- header row ----------------
        # 头部放在独立的 header 容器里并用 QHBoxLayout 排布：直接用 layout 挂在 CardWidget 会按
        # QSizePolicy 的 Fixed 高度预留空间，导致头部控件在卡片里垂直居中/错位。
        self.header = QWidget(self)
        self.hBoxLayout = QHBoxLayout(self.header)
        self.hBoxLayout.setContentsMargins(PADDING_X, 0, 12, 0)
        self.hBoxLayout.setSpacing(10)

        self.iconLabel = QLabel(self.header)
        self.iconLabel.setFixedSize(20, 20)
        self.iconLabel.setPixmap(FIF.SYNC.icon().pixmap(16, 16))
        self.hBoxLayout.addWidget(self.iconLabel, 0, Qt.AlignVCenter)

        self.titleLabel = StrongBodyLabel(self.tr("自动填入网关地址与 API Key"), self.header)
        self.hBoxLayout.addWidget(self.titleLabel, 0, Qt.AlignVCenter)

        self.contentLabel = BodyLabel(
            self.tr("旧日专用通道说明：API 请求地址与 API Key 从哪拿？点击展开阅读"), self.header
        )
        self.contentLabel.setObjectName("contentLabel")
        self.contentLabel.setStyleSheet("color: rgba(128,128,128,220); font-size: 12px;")
        self.hBoxLayout.addWidget(self.contentLabel, 0, Qt.AlignVCenter)

        self.hBoxLayout.addStretch(1)

        # ---------------- expand/collapse arrow ----------------
        self.arrowButton = _ArrowButton(self.header)
        self.arrowButton.clicked.connect(self.toggle)
        self.hBoxLayout.addWidget(self.arrowButton, 0, Qt.AlignVCenter)

        # ---------------- body container ----------------
        # r7：正文全部放在独立的 body 容器里，容器固定在头部下方的区域（y >= HEADER_HEIGHT）。
        # 这样无论正文多少行、卡片多高，都不会画到头部行上（以前正文 label 直接是 self 的子控件，
        # 某些时机（展开瞬间 / 主题切换 / resize）会盖住头部标题和按钮）。
        self.body = QWidget(self)
        self.body.setObjectName("oldDayInfoBody")
        self.titleBody = StrongBodyLabel(self.tr("旧日专用通道说明：API 请求地址与 API Key 从哪里获取"), self.body)
        self.subtitleLabel = self._body_label(
            self.tr(
                "本通道 = DSH（DeepSeek Harness）中 Jet Hub 插件的「本机 OpenAI 兼容网关」："
                "复用你在 DSH 里已登录的账号与模型，不占用软件公益模型额度。"
                "使用前请先启动 DSH，并保持 Jet Hub 里的「启用本机网关」为开启状态（默认开启）。"
            )
        )
        self.baseUrlTitleLabel = self._section_label(self.tr("① API 请求地址（上方「Base URL」填这个）"))
        self.baseUrlLabel = self._body_label(
            self.tr(
                "默认：http://127.0.0.1:8326/v1（上方已预填，一般不用改）。\n"
                "以 DSH 为准：打开 DSH → Jet Hub 插件页 → 点「网关」打开网关弹窗 → "
                "连接信息里的「API 请求地址」就是它。\n"
                "如果设置过环境变量 DSH_OPENAI_GATEWAY_HOST / DSH_OPENAI_GATEWAY_PORT，"
                "照 DSH 弹窗里实际显示的地址抄（默认端口 8326，只监听本机）。"
            )
        )
        self.apiKeyTitleLabel = self._section_label(self.tr("② API Key（上方「API Key」填这个）"))
        self.apiKeyLabel = self._body_label(
            self.tr(
                "方式 A（推荐，在 DSH 里直接复制）：Jet Hub 的「网关」弹窗 → 「API KEY」那一行 → "
                "点「复制密钥」，或点「显示明文」查看 → 粘贴到上方 API Key 输入框。\n"
                "方式 B（读文件）：%USERPROFILE%\\.dsh\\openai-gateway\\api-key"
                "（即 $DSH_HOME/openai-gateway/api-key，本机 DSH_HOME 为 C:\\Users\\Server0\\.dsh）。"
                "用记事本打开后整行复制——是一串 43 位随机字符，没有 sk- 前缀。\n"
                "方式 C（环境变量）：如果设置过 DSH_OPENAI_GATEWAY_API_KEY，DSH 会优先使用它，"
                "此时密钥不在文件里，取该环境变量的值即可。\n"
                "省事做法：点上方「从本机 DSH 读取」按钮，自动按上面的路径/环境变量读取并填入地址与 API Key；"
                "点「检查连接」时若 API Key 还是空的，也会自动尝试读取。"
            )
        )
        self.tipTitleLabel = self._section_label(self.tr("③ 使用提示"))
        self.tipLabel = self._body_label(
            self.tr(
                "网关只监听 127.0.0.1，只有本机可用；DSH 没启动、或 Jet Hub 的「启用本机网关」被关掉时，"
                "「检查连接」会报连接失败，先到 DSH 里把网关打开。\n"
                "填好密钥后点「检查连接」：成功后「模型」下拉会自动换成网关上当前开放的模型"
                "（约 900 个，如 deepseek-official/deepseek-v4-pro、trae/DeepSeek-V4-Flash 等），"
                "选一个即可，也可以手动输入任意模型 id（必须是 DSH 模型选择器里出现的完整 id）。\n"
                "模型由 DSH 中各账号的额度/权限决定：若某个模型报 402 Insufficient Balance 等，"
                "说明对应账号额度不足，换一个已启用且可用的模型即可。"
            )
        )
        self._body_widgets: List[QLabel] = [
            self.titleBody,
            self.subtitleLabel,
            self.baseUrlTitleLabel,
            self.baseUrlLabel,
            self.apiKeyTitleLabel,
            self.apiKeyLabel,
            self.tipTitleLabel,
            self.tipLabel,
        ]
        self._layout_header()
        self._blocks = [
            (self.titleBody, 0),
            (self.subtitleLabel, 0),
            (self.baseUrlTitleLabel, SECTION_GAP),
            (self.baseUrlLabel, 0),
            (self.apiKeyTitleLabel, SECTION_GAP),
            (self.apiKeyLabel, 0),
            (self.tipTitleLabel, SECTION_GAP),
            (self.tipLabel, 0),
        ]
        for label in self._body_widgets:
            label.setVisible(False)

        self.setFixedHeight(HEADER_HEIGHT)

    # ------------------------------------------------------------------ builders
    def _section_label(self, text: str) -> StrongBodyLabel:
        return StrongBodyLabel(text, self.body)

    def _body_label(self, text: str) -> BodyLabel:
        label = BodyLabel(text, self.body)
        label.setWordWrap(True)
        label.setTextInteractionFlags(label.textInteractionFlags() | 0x0001)  # TextSelectableByMouse
        return label

    # ------------------------------------------------------------------ action widget (「从本机 DSH 读取」)
    def setActionWidget(self, widget: QWidget) -> None:
        """把操作按钮放在卡片头部右侧、展开箭头左边。按钮点击不会触发折叠。"""
        if self._action_widget is not None:
            self.hBoxLayout.removeWidget(self._action_widget)
            self._action_widget.setParent(None)
        self._action_widget = widget
        widget.setParent(self.header)
        idx = self.hBoxLayout.indexOf(self.arrowButton)
        self.hBoxLayout.insertWidget(idx, widget, 0, Qt.AlignVCenter)
        self.hBoxLayout.insertSpacing(idx, 6)
        widget.show()

    def actionButton(self) -> Optional[QWidget]:
        return self._action_widget

    # ------------------------------------------------------------------ expand/collapse
    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def toggle(self) -> None:
        self.setExpanded(not self._expanded)

    def setExpanded(self, expanded: bool) -> None:
        if expanded == self._expanded:
            return
        self._expanded = expanded
        self.body.setVisible(expanded)
        for label in self._body_widgets:
            label.setVisible(expanded)
        self.arrowButton.set_expanded(expanded)
        if expanded:
            self._relayout()
            self.expandedChanged.emit(True)
        else:
            self.setFixedHeight(HEADER_HEIGHT)
            self.expandedChanged.emit(False)

    def collapse(self) -> None:
        self.setExpanded(False)

    def body_width(self) -> int:
        w = self.width()
        return (w if w >= 240 else self._INITIAL_INNER_WIDTH + 2 * PADDING_X) - 2 * PADDING_X

    def _layout_header(self) -> None:
        """头部固定在卡片顶部，占满整行宽度、高 HEADER_HEIGHT。"""
        self.header.setGeometry(0, 0, max(0, self.width()), HEADER_HEIGHT)
        self.header.raise_()

    def _relayout(self) -> int:
        """展开态：按当前宽度逐段算换行高度并摆放，更新自身高度。返回正文总高度。"""
        inner = self.body_width()
        self._body_width_used = inner
        width = max(0, self.width())
        # body 容器只占头部下方的区域；label 几何相对 body（y=0 即卡片 y=HEADER_HEIGHT）
        self.body.setGeometry(0, HEADER_HEIGHT, width, max(0, self.height() - HEADER_HEIGHT))
        y = PADDING_TOP
        for label, gap_before in self._blocks:
            y += gap_before
            if label.wordWrap():
                h = label.heightForWidth(inner)
                if h <= 0:
                    h = label.sizeHint().height()
            else:
                h = label.sizeHint().height()
            label.setGeometry(PADDING_X, y, inner, h)
            y += h + GAP
        body_h = y - GAP + PADDING_BOTTOM  # 正文容器高度
        total = HEADER_HEIGHT + body_h  # 卡片总高度（含头部）
        self.body.setGeometry(0, HEADER_HEIGHT, width, body_h)
        self._layout_header()
        if total != self.height():
            self.setFixedHeight(total)
        return total

    def resizeEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(e)
        if self.width() >= 240:
            self._layout_header()
        if not self._expanded or self.width() < 240:
            if self.width() >= 240:
                self.body.setGeometry(0, HEADER_HEIGHT, self.width(), max(0, self.height() - HEADER_HEIGHT))
            return
        inner = self.width() - 2 * PADDING_X
        if inner != self._body_width_used:
            old = self.height()
            new = self._relayout()
            if new != old:
                self.expandedChanged.emit(True)
        else:
            self.body.setGeometry(0, HEADER_HEIGHT, self.width(), max(0, self.height() - HEADER_HEIGHT))

    def showEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(e)
        self._layout_header()
        if self._expanded:
            self._relayout()

    def sizeHint(self) -> QSize:
        return QSize(600, self.height())

    # 头部整行可点：点击空白处也能展开/收起（按钮和箭头是子控件，自己消费点击事件）
    def mouseReleaseEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        if e.button() == Qt.LeftButton and self.rect().contains(e.pos()):
            self.toggle()
            e.accept()
            return
        super().mouseReleaseEvent(e)


class _ArrowButton(QWidget):
    """32px 的展开/收起箭头按钮（点击切换，箭头用 FluentIcon CHEVRON）。"""

    clicked = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedSize(32, 32)
        self.setCursor(Qt.PointingHandCursor)  # type: ignore[attr-defined]
        self.setToolTip(self.tr("展开 / 收起说明"))
        self._expanded = False
        self._hover = False
        self._pressed = False

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self.update()

    def enterEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        self._hover = True
        self.update()

    def leaveEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        self._hover = False
        self.update()

    def mousePressEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        if e.button() == Qt.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        if e.button() == Qt.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            if self.rect().contains(e.pos()):
                self.clicked.emit()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def paintEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        from PyQt5.QtCore import QRectF
        from PyQt5.QtGui import QColor, QPainter
        from qfluentwidgets.common.style_sheet import isDarkTheme

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        r = 255 if isDarkTheme() else 0
        color = QColor(Qt.transparent)
        if self._pressed:
            color = QColor(r, r, r, 12)
        elif self._hover:
            color = QColor(r, r, r, 16)
        p.setBrush(color)
        p.drawRoundedRect(self.rect(), 4, 4)
        # 折叠时箭头朝下，展开时旋转 180° 朝上（FluentIcon 是冻结的 dataclass，无内置旋转，直接转画家）
        p.translate(self.width() / 2, self.height() / 2)
        if self._expanded:
            p.rotate(180)
        FIF.ARROW_DOWN.render(p, QRectF(-7, -7, 14, 14))
