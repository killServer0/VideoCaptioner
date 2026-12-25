"""「支持作者」打赏弹窗（r8：窗口内可拖动的模态浮层）。

行为（r8 重做，替代之前借用 qfluentwidgets MessageBoxBase 遮罩对话框的实现）：

* **默认居中**：打开时浮层铺满「软件主窗口」的整个内容区（不再以某个子页面为坐标原点，
  因此不会出现左上角偏移/只盖住半个页面的情况），打赏卡片在软件窗口正中。
* **可拖动**：按住卡片任意位置（「关闭」按钮除外）拖动，可把卡片移到软件窗口内的任意位置；
  位置被限制在浮层（= 软件窗口）范围内，不会被拖出窗口。
* **关闭方式**：点「关闭」按钮 / 按 Esc / 点击卡片以外的任意位置（遮罩区域，仍在软件窗口内）都会关闭；
  因为浮层跟随软件窗口的 Move/Resize 事件，窗口尺寸变化时卡片仍保持在窗口内。
* 仅展示单张打赏图片（旧日维护的改版收款码），尺寸按宿主窗口/屏幕高度自适应。
"""

from __future__ import annotations

import os
from typing import List, Optional

from PyQt5.QtCore import QEvent, QPoint, QRect, Qt
from PyQt5.QtGui import QColor, QPainter, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import BodyLabel, CaptionLabel, StrongBodyLabel
from qfluentwidgets.common.style_sheet import isDarkTheme

from videocaptioner.config import ASSETS_PATH

# 打赏/赞赏图片：r4 起改为单张图片（旧日维护的改版收款码），不再使用原作者的两张二维码。
DONATE_IMAGE_NAME = "donate_oldday.jpg"
LOGO_NAME = "logo.png"

MASK_ALPHA = 96
CARD_PADDING_X = 24
CARD_PADDING_TOP = 14
CARD_PADDING_BOTTOM = 16


class DonateDialog(QDialog):
    """「支持作者」打赏弹窗：软件窗口内居中的可拖动浮层。"""

    # 图片原始尺寸 540x810；默认展示宽 300、高 450，窗口不够高时按可用高度等比缩小
    IMAGE_WIDTH = 300
    IMAGE_PREFERRED_WIDTH = 340  # 大屏下尽量用大图；高度受限时等比缩小
    IMAGE_MAX_HEIGHT = 450
    IMAGE_MIN_HEIGHT = 160
    CARD_WIDTH = 440
    OVERLAY_MARGIN = 16  # 卡片与软件窗口边缘的最小留白（默认居中时）

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.DONATE_IMAGE_PATH = os.path.join(ASSETS_PATH, DONATE_IMAGE_NAME)
        self._pixmap = QPixmap(self.DONATE_IMAGE_PATH)
        self._image_height = self.IMAGE_MAX_HEIGHT
        self._image_width = self.IMAGE_PREFERRED_WIDTH
        self._closable_on_mask_clicked = True
        self._draggable = True
        self._dragging = False
        self._drag_offset = QPoint()
        self._card_moved_by_user = False
        self._drag_targets: List[QWidget] = []
        self._host_filtered: Optional[QWidget] = None

        # 无边框、半透明顶层窗口：铺满主窗口内容区，自己绘制暗色遮罩
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle(self.tr("支持作者"))
        self.setModal(True)
        self.setMouseTracking(True)

        self.setup_ui()
        self._apply_theme()
        self._fit_to_available_height()
        self._install_host_filter()
        # r15：主题切换（明/暗）时立即重刷文字与图标颜色，避免残留黑字
        try:
            from qfluentwidgets.common.config import qconfig

            qconfig.themeChanged.connect(self._on_theme_changed)
        except Exception:  # noqa: BLE001
            pass

    def _on_theme_changed(self, *_args) -> None:
        self._apply_theme()

    # ------------------------------------------------------------------ build UI
    def setup_ui(self) -> None:
        # 兼容旧属性名：widget 即卡片本体；yesButton 保持隐藏（只有「关闭」按钮）
        self.card = QFrame(self)
        self.card.setObjectName("donateCard")
        self.card.setAttribute(Qt.WA_StyledBackground, True)
        self.card.setFixedWidth(self.CARD_WIDTH)
        self.widget = self.card  # 兼容别名

        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(48)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 120))
        self.card.setGraphicsEffect(shadow)

        self.vBoxLayout = QVBoxLayout(self.card)
        self.vBoxLayout.setContentsMargins(
            CARD_PADDING_X, CARD_PADDING_TOP, CARD_PADDING_X, CARD_PADDING_BOTTOM
        )
        self.vBoxLayout.setSpacing(10)
        self.viewLayout = self.vBoxLayout  # 兼容别名

        # --- header：图标 + 标题 + 拖动/关闭提示 ---
        self.header = QWidget(self.card)
        self.header.setObjectName("donateHeader")
        self.header.setAttribute(Qt.WA_StyledBackground, True)
        self.hBoxLayout = QHBoxLayout(self.header)
        self.hBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.hBoxLayout.setSpacing(8)

        self.iconLabel = QLabel(self.header)
        self.iconLabel.setFixedSize(20, 20)
        logo_path = os.path.join(ASSETS_PATH, LOGO_NAME)
        logo = QPixmap(logo_path)
        if not logo.isNull():
            self.iconLabel.setPixmap(
                logo.scaled(18, 18, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            )
        self.hBoxLayout.addWidget(self.iconLabel, 0, Qt.AlignVCenter)

        self.titleLabel = StrongBodyLabel(self.tr("感谢支持"), self.header)
        self.titleLabel.setObjectName("donateTitleLabel")
        self.hBoxLayout.addWidget(self.titleLabel, 0, Qt.AlignVCenter)
        self.hBoxLayout.addStretch(1)

        self.hintLabel = CaptionLabel(self.tr("按住拖动 · 点击弹窗外关闭"), self.header)
        self.hintLabel.setObjectName("donateHintLabel")
        self.hBoxLayout.addWidget(self.hintLabel, 0, Qt.AlignVCenter)
        self.vBoxLayout.addWidget(self.header)

        # --- 说明文字 ---
        self.descLabel = BodyLabel(
            self.tr(
                "旧日持续维护这个改版：默认自动换行、旧日专用通道、单文件安装包等。\n"
                "如果它帮到了你，欢迎请作者喝杯咖啡；\n您的支持让我有动力继续折腾这个项目！"
            ),
            self.card,
        )
        self.descLabel.setAlignment(Qt.AlignCenter)  # type: ignore
        self.descLabel.setWordWrap(True)
        # r15：不再用只带 font-size 的样式表覆盖 BodyLabel 自身样式（那会把文字颜色重置成
        # 默认黑色，暗色卡片上几乎看不清）。颜色由 _apply_theme() 按当前明/暗主题设置。
        self.descLabel.setObjectName("donateDescLabel")
        self.vBoxLayout.addWidget(self.descLabel)

        # --- 单张打赏图片（支付宝收款码，竖版 540x810）---
        self.donateLabel = QLabel(self.card)
        self.donateLabel.setAlignment(Qt.AlignCenter)  # type: ignore
        self.donateLabel.setMinimumHeight(self.IMAGE_MIN_HEIGHT)
        if self._pixmap.isNull():
            self.donateLabel.setText(self.tr("打赏图片加载失败：") + self.DONATE_IMAGE_PATH)
        else:
            self._apply_pixmap(self.IMAGE_WIDTH, self.IMAGE_MAX_HEIGHT)
        self.vBoxLayout.addWidget(self.donateLabel, 0, Qt.AlignHCenter)  # type: ignore

        # --- 关闭按钮 ---
        self.closeButton = QPushButton(self.tr("关闭"), self.card)
        self.closeButton.setObjectName("donateCloseButton")
        self.closeButton.setCursor(Qt.PointingHandCursor)  # type: ignore
        self.closeButton.setFixedHeight(36)
        self.closeButton.clicked.connect(self.reject)
        self.vBoxLayout.addWidget(self.closeButton)

        # 兼容旧测试/旧调用：cancelButton 是「关闭」按钮，yesButton 隐藏不可见
        self.cancelButton = self.closeButton
        self.yesButton = QPushButton(self.card)
        self.yesButton.hide()
        self.buttonGroup = self.header  # 兼容别名

        # 拖动目标：卡片及各文本/图片子控件（关闭按钮除外，保持可点击）
        self._drag_targets = [
            self.card,
            self.header,
            self.iconLabel,
            self.titleLabel,
            self.hintLabel,
            self.descLabel,
            self.donateLabel,
        ]
        # card 自身的鼠标事件走 mousePressEvent/mouseMoveEvent/mouseReleaseEvent（见下），
        # 其余子控件用事件过滤器转发到同一套 _begin_drag/_drag_to/_end_drag 逻辑。
        self.card.setCursor(Qt.OpenHandCursor)  # type: ignore
        for w in self._drag_targets[1:]:
            w.setCursor(Qt.OpenHandCursor)  # type: ignore
            w.installEventFilter(self)

    # ------------------------------------------------------------------ theme
    def _apply_theme(self) -> None:
        dark = isDarkTheme()
        if dark:
            card_bg, card_border = "rgb(43, 43, 43)", "rgb(60, 60, 60)"
            btn_bg, btn_border, btn_hover, btn_pressed, btn_color = (
                "rgb(52, 52, 52)", "rgb(62, 62, 62)", "rgb(62, 62, 62)",
                "rgb(38, 38, 38)", "rgb(255, 255, 255)",
            )
            hint_color = "rgba(255, 255, 255, 0.62)"
            title_color = "rgb(255, 255, 255)"
            desc_color = "rgb(226, 229, 234)"
        else:
            card_bg, card_border = "rgb(250, 250, 250)", "rgb(210, 210, 210)"
            btn_bg, btn_border, btn_hover, btn_pressed, btn_color = (
                "rgb(251, 251, 251)", "rgb(229, 229, 229)", "rgb(246, 246, 246)",
                "rgb(240, 240, 240)", "rgb(0, 0, 0)",
            )
            hint_color = "rgba(0, 0, 0, 0.55)"
            title_color = "rgb(24, 24, 24)"
            desc_color = "rgb(48, 48, 48)"
        # r15：标题/说明文字颜色显式跟随主题（暗色=浅字，亮色=深字），不再依赖会被覆盖的默认标签颜色
        self.titleLabel.setStyleSheet(f"color: {title_color}; font-size: 15px; font-weight: 600;")
        self.descLabel.setStyleSheet(f"color: {desc_color}; font-size: 13px;")
        # r15：图标 QLabel 里的图标在亮色主题下用深色绘制（见 _refresh_logo）
        self._refresh_logo()
        self.card.setStyleSheet(
            f"""
            QFrame#donateCard {{
                background-color: {card_bg};
                border: 1px solid {card_border};
                border-radius: 10px;
            }}
            QFrame#donateCard QLabel {{
                background-color: transparent;
                border: none;
            }}
            QWidget#donateHeader {{
                background-color: transparent;
                border: none;
            }}
            QLabel#donateHintLabel {{
                color: {hint_color};
                font-size: 11px;
            }}
            QLabel#donateTitleLabel {{
                color: {title_color};
            }}
            QLabel#donateDescLabel {{
                color: {desc_color};
                font-size: 13px;
            }}
            QPushButton#donateCloseButton {{
                color: {btn_color};
                background-color: {btn_bg};
                border: 1px solid {btn_border};
                border-radius: 5px;
                font: 14px 'Segoe UI', 'Microsoft YaHei', 'PingFang SC';
                padding: 5px 9px 6px 9px;
                outline: none;
            }}
            QPushButton#donateCloseButton:hover {{
                background-color: {btn_hover};
            }}
            QPushButton#donateCloseButton:pressed {{
                background-color: {btn_pressed};
            }}
            """
        )
        self.update()

    def _refresh_logo(self) -> None:
        """r15：标题栏小图标 —— 统一使用新的应用图标；浅色主题下加一层柔和的圆角底板，保证可见。"""
        if not hasattr(self, "iconLabel"):
            return
        logo = QPixmap(os.path.join(ASSETS_PATH, LOGO_NAME))
        if logo.isNull():
            return
        self.iconLabel.setPixmap(
            logo.scaled(18, 18, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )

    # ------------------------------------------------------------------ mask & paint
    def paintEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, MASK_ALPHA))
        p.end()

    # ------------------------------------------------------------------ geometry helpers
    def _host_window(self) -> Optional[QWidget]:
        """浮层要覆盖的「软件窗口」：传入父控件的顶层窗口（主窗口）。"""
        parent = self.parentWidget()
        if parent is None:
            return None
        try:
            host = parent.window()
        except Exception:  # noqa: BLE001
            host = parent
        if host is self:
            return None
        return host

    def _install_host_filter(self) -> None:
        host = self._host_window()
        if host is not None and host is not self._host_filtered:
            host.installEventFilter(self)
            self._host_filtered = host

    def _sync_to_host(self) -> bool:
        """把浮层铺满宿主（软件）窗口：位置=窗口左上角的全局坐标，尺寸=窗口大小。"""
        host = self._host_window()
        if host is None:
            return False
        try:
            if not host.isVisible() or host.width() <= 0 or host.height() <= 0:
                return False
            top_left = host.mapToGlobal(QPoint(0, 0))
            target = QRect(top_left, host.size())
            if self.geometry() != target:
                self.setGeometry(target)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _place_card_centered(self) -> None:
        self.card.adjustSize()
        w, h = self.card.width(), self.card.height()
        x = max(0, (self.width() - w) // 2)
        y = max(0, (self.height() - h) // 2)
        self.card.move(x, y)

    def _clamp_card(self) -> None:
        """把卡片限制在浮层（软件窗口）内，避免拖出窗口外丢不见。"""
        if not hasattr(self, "card"):
            return
        max_x = max(0, self.width() - self.card.width())
        max_y = max(0, self.height() - self.card.height())
        x = min(max(0, self.card.x()), max_x)
        y = min(max(0, self.card.y()), max_y)
        if (x, y) != (self.card.x(), self.card.y()):
            self.card.move(x, y)

    def _move_card(self, pos: QPoint) -> None:
        max_x = max(0, self.width() - self.card.width())
        max_y = max(0, self.height() - self.card.height())
        x = min(max(0, pos.x()), max_x)
        y = min(max(0, pos.y()), max_y)
        self.card.move(x, y)

    # ------------------------------------------------------------------ image fit
    def _apply_pixmap(self, width: int, max_height: int) -> None:
        """按给定宽度与最大高度等比缩放图片并更新 QLabel。"""
        height = max(self.IMAGE_MIN_HEIGHT, min(self.IMAGE_MAX_HEIGHT, max_height))
        if self._pixmap.width() > 0:
            scaled = self._pixmap.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.SmoothTransformation,  # type: ignore
            )
            self.donateLabel.setPixmap(scaled)
            self.donateLabel.setFixedSize(scaled.size())
        self._image_height = height
        self._image_width = width

    def _chrome_height(self) -> int:
        """图片以外部分的估算高度（标题行 + 说明文字 + 关闭按钮 + 边距/间距）。"""
        header_h = 28
        try:
            header_h = max(28, self.header.sizeHint().height())
        except Exception:  # noqa: BLE001
            pass
        inner_w = self.CARD_WIDTH - 2 * CARD_PADDING_X
        desc_h = 0
        try:
            desc_h = int(self.descLabel.heightForWidth(inner_w))
            if desc_h <= 0:
                desc_h = int(self.descLabel.sizeHint().height())
        except Exception:  # noqa: BLE001
            desc_h = 0
        if desc_h <= 0:
            desc_h = 84
        button_h = 36
        spacing = 10
        # 4 个纵向条目 → 3 个间距
        return (
            CARD_PADDING_TOP
            + CARD_PADDING_BOTTOM
            + header_h
            + desc_h
            + button_h
            + spacing * 3
            + 2  # 卡片边框
        )

    def _fit_to_available_height(self) -> None:
        """按当前窗口可用高度计算图片可用的最大高度，确保整张卡片（含底部按钮）放得下。

        同时用屏幕可用高度兜底：即使宿主窗口比屏幕还大或是嵌入在别的容器里，图片也不会把
        「关闭」按钮挤出可视区域。大屏下图片尽量用大（宽最多 IMAGE_PREFERRED_WIDTH），
        屏幕矮/缩放高时按高度等比缩小。
        """
        if self._pixmap.isNull():
            return
        available = 0
        try:
            host = self._host_window()
            if host is not None and host is not self and host.height() > 0:
                available = host.height()
        except Exception:  # noqa: BLE001
            available = 0
        try:
            screen = self.screen() or QApplication.primaryScreen()
            if screen is not None:
                screen_h = screen.availableGeometry().height()
                limit = screen_h - 24
                available = min(available, limit) if available > 0 else limit
        except Exception:  # noqa: BLE001
            pass
        if available <= 0:
            return
        chrome = self._chrome_height()
        # 上下各留 OVERLAY_MARGIN：卡片总高 <= available - 2*margin
        max_img_h = max(self.IMAGE_MIN_HEIGHT, available - 2 * self.OVERLAY_MARGIN - chrome)
        preferred_h = min(self.IMAGE_MAX_HEIGHT, max_img_h)
        width = (
            self.IMAGE_PREFERRED_WIDTH
            if preferred_h >= self.IMAGE_MAX_HEIGHT
            else self.IMAGE_WIDTH
        )
        if abs(preferred_h - self._image_height) > 2 or width != getattr(self, "_image_width", None):
            self._apply_pixmap(width, preferred_h)
        # 卡片宽度固定为 CARD_WIDTH（图片更宽时按图片 + 边距撑开）
        try:
            pm = self.donateLabel.pixmap()
            if pm is not None and not pm.isNull():
                need = pm.width() + 2 * CARD_PADDING_X + 2
                want_w = max(self.CARD_WIDTH, need)
                if self.card.width() != want_w or self.card.minimumWidth() != want_w:
                    self.card.setFixedWidth(want_w)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ events
    def showEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        self._install_host_filter()
        synced = self._sync_to_host()
        if not synced:
            # 没有可用的宿主窗口：退化为屏幕居中（浮层=屏幕可用区域）
            screen = QApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                self.setGeometry(geo)
        self._card_moved_by_user = False
        self._dragging = False
        self._apply_theme()
        self._fit_to_available_height()
        self._place_card_centered()
        super().showEvent(e)
        # show 之后布局才最终生效，再居中一次确保视觉正中
        self._place_card_centered()

    def resizeEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(e)
        if not hasattr(self, "card"):
            return
        if not self._card_moved_by_user:
            self._place_card_centered()
        else:
            self._clamp_card()

    def eventFilter(self, obj, e) -> bool:  # type: ignore[no-untyped-def]
        # 1) 宿主窗口移动/改尺寸 → 浮层跟随铺满
        if obj is self._host_filtered:
            if e.type() in (QEvent.Move, QEvent.Resize):
                try:
                    self._sync_to_host()
                    if not self._card_moved_by_user:
                        self._place_card_centered()
                    else:
                        self._clamp_card()
                except Exception:  # noqa: BLE001
                    pass
            return False
        # 2) 拖动卡片（除关闭按钮外任意位置按住即可拖）：把子控件的鼠标事件转成浮层坐标处理
        if obj in self._drag_targets[1:]:
            et = e.type()
            if et == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
                return self._begin_drag(self._event_overlay_pos(obj, e.globalPos()))
            if et == QEvent.MouseMove and self._dragging:
                return self._drag_to(self._event_overlay_pos(obj, e.globalPos()))
            if et == QEvent.MouseButtonRelease and self._dragging and e.button() == Qt.LeftButton:
                return self._end_drag()
        return super().eventFilter(obj, e)

    # ------------------------------------------------------------------ drag helpers
    def _event_overlay_pos(self, obj: QWidget, global_pos: QPoint) -> QPoint:
        """把某个子控件收到的全局坐标换算到浮层（=软件窗口内容区）坐标系。"""
        return global_pos - self.mapToGlobal(QPoint(0, 0))

    def _begin_drag(self, overlay_pos: QPoint) -> bool:
        self._dragging = True
        self._drag_offset = overlay_pos - self.card.pos()
        self.card.setCursor(Qt.ClosedHandCursor)  # type: ignore
        return True

    def _drag_to(self, overlay_pos: QPoint) -> bool:
        target = overlay_pos - self._drag_offset
        if target != self.card.pos():
            self._card_moved_by_user = True
            self._move_card(target)
        return True

    def _end_drag(self) -> bool:
        self._dragging = False
        self.card.setCursor(Qt.OpenHandCursor)  # type: ignore
        return True

    def mousePressEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        if e.button() == Qt.LeftButton:
            if self.card.geometry().contains(e.pos()):
                # 在卡片本体（含边框/空白处）按下 → 开始拖动
                e.accept()
                if self._draggable:
                    self._begin_drag(e.pos())
                return
            # 点在卡片外（遮罩区域）：按下只是吞掉事件，松开时再关闭（避免拖动误关）
            if not self.card.geometry().contains(e.pos()):
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        if self._dragging and self._draggable:
            e.accept()
            self._drag_to(e.pos())
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        if e.button() == Qt.LeftButton:
            if self._dragging:
                e.accept()
                self._end_drag()
                return
            if not self.card.geometry().contains(e.pos()):
                e.accept()
                if self._closable_on_mask_clicked:
                    self.reject()
                return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        # Esc 关闭（QDialog 默认行为；显式写出以防子控件拦截）
        if e.key() == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(e)

    # ------------------------------------------------------------------ public API（保持兼容）
    def isClosableOnMaskClicked(self) -> bool:
        return self._closable_on_mask_clicked

    def setClosableOnMaskClicked(self, closable: bool) -> None:
        self._closable_on_mask_clicked = bool(closable)

    def isDraggable(self) -> bool:
        return self._draggable

    def setDraggable(self, draggable: bool) -> None:
        self._draggable = bool(draggable)

    def cardRect(self) -> QRect:
        """卡片在浮层（软件窗口）坐标系中的矩形（供测试/调试）。"""
        return self.card.geometry()
