import os

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import QApplication, QLabel
from qfluentwidgets import BodyLabel, MessageBoxBase

from videocaptioner.config import ASSETS_PATH

# 打赏/赞赏图片：r4 起改为单张图片（旧日维护的改版收款码），不再使用原作者的两张二维码。
DONATE_IMAGE_NAME = "donate_oldday.jpg"


class DonateDialog(MessageBoxBase):
    """「支持作者」对话框：展示单张打赏图片。

    可用方式关闭：右下角「关闭」按钮 / Esc / 点击遮罩空白处（setClosableOnMaskClicked）。
    图片高度按当前屏幕/父窗口高度自适应，避免小窗口或高缩放下把底部按钮挤出可视区。
    """

    # 图片原始尺寸 540x810；默认展示宽 300、高 450，窗口不够高时按可用高度等比缩小
    IMAGE_WIDTH = 300
    IMAGE_PREFERRED_WIDTH = 340  # 大屏下尽量用大图；高度受限时等比缩小
    IMAGE_MAX_HEIGHT = 450
    IMAGE_MIN_HEIGHT = 160

    def __init__(self, parent=None):
        super().__init__(parent)
        self.DONATE_IMAGE_PATH = os.path.join(ASSETS_PATH, DONATE_IMAGE_NAME)
        self._pixmap = QPixmap(self.DONATE_IMAGE_PATH)
        self._image_height = self.IMAGE_MAX_HEIGHT

        self.setup_ui()
        self.setWindowTitle(self.tr("支持作者"))

        # 点遮罩空白处关闭；允许拖拽（这是可见窗口，不是被裁剪的）
        self.setClosableOnMaskClicked(True)

    def setup_ui(self):
        self.titleLabel = BodyLabel(self.tr("感谢支持"), self)
        self.titleLabel.setAlignment(Qt.AlignCenter)  # type: ignore

        self.descLabel = BodyLabel(
            self.tr(
                "旧日持续维护这个改版：默认自动换行、旧日专用通道、单文件安装包等。\n"
                "如果它帮到了你，欢迎请作者喝杯咖啡；\n您的支持让我有动力继续折腾这个项目！"
            ),
            self,
        )
        self.descLabel.setAlignment(Qt.AlignCenter)  # type: ignore
        self.descLabel.setWordWrap(True)

        # 单张打赏图片（支付宝收款码，竖版 540x810）
        self.donateLabel = QLabel(self)
        self.donateLabel.setAlignment(Qt.AlignCenter)  # type: ignore
        self.donateLabel.setMinimumHeight(self.IMAGE_MIN_HEIGHT)
        if self._pixmap.isNull():
            self.donateLabel.setText(self.tr("打赏图片加载失败：") + self.DONATE_IMAGE_PATH)
        else:
            self._apply_pixmap(self.IMAGE_WIDTH, self.IMAGE_MAX_HEIGHT)

        self.viewLayout.setSpacing(12)
        self.viewLayout.setContentsMargins(24, 24, 24, 12)
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.descLabel)
        self.viewLayout.addWidget(self.donateLabel, alignment=Qt.AlignCenter)  # type: ignore

        # 宽高不设硬性最小值：由内容 + 可用视口决定，保证底部「关闭」按钮始终在可视区内
        self.widget.setMinimumWidth(440)

        # 隐藏是按钮，只显示取消按钮（改名为关闭）
        self.yesButton.hide()
        self.cancelButton.setText(self.tr("关闭"))
        self.cancelButton.setEnabled(True)

    def _apply_pixmap(self, width: int, max_height: int) -> None:
        """按给定宽度与最大高度等比缩放图片并更新 QLabel。"""
        height = max(self.IMAGE_MIN_HEIGHT, min(self.IMAGE_MAX_HEIGHT, max_height))
        if self._pixmap.width() > 0:
            # 以高度上限为准等比缩放（竖版图高度是限制因素）；宽度不超过 width
            scaled = self._pixmap.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.SmoothTransformation,  # type: ignore
            )
            self.donateLabel.setPixmap(scaled)
            self.donateLabel.setFixedSize(scaled.size())
        self._image_height = height

    def _fit_to_available_height(self) -> None:
        """按当前窗口可用高度计算图片可用的最大高度，确保整张卡片 + 底部按钮放得下。

        同时用屏幕可用高度兜底：即使宿主窗口比屏幕还大或是嵌入在别的容器里，图片也不会把
        「关闭」按钮挤出可视区域。大屏下图片尽量用大（宽最多 IMAGE_PREFERRED_WIDTH），
        屏幕矮/缩放高时按高度等比缩小。
        """
        if self._pixmap.isNull():
            return
        available = 0
        try:
            # 宿主窗口（钱包/主窗口）高度：比本对话框 height 更早可用，且不随图片缩放自激振荡
            parent = self.parentWidget()
            host = parent.window() if parent is not None else None
            if host is not None and host is not self and host.height() > 0:
                available = host.height()
        except Exception:
            available = 0
        try:
            screen = self.screen() or QApplication.primaryScreen()
            if screen is not None:
                screen_h = screen.availableGeometry().height()
                # 整个对话框（含遮罩内上下留白）不能超过屏幕高度
                available = min(available, screen_h - 24) if available > 0 else screen_h - 24
        except Exception:
            pass
        if available <= 0:
            return
        # 其他内容的大致固定占用：标题(28)+说明(3行≈78)+按钮区(81)+边距(24+12+12)+间距(12*2)+阴影余量(28)
        chrome = 28 + 78 + 81 + 24 + 12 + 12 + 24 + 28
        max_img_h = max(self.IMAGE_MIN_HEIGHT, available - chrome)
        # 大屏下放大到 preferred 宽度（受高度上限约束）；小屏下按高度缩小
        preferred_h = min(self.IMAGE_MAX_HEIGHT, max_img_h)
        width = self.IMAGE_PREFERRED_WIDTH if preferred_h >= self.IMAGE_MAX_HEIGHT else self.IMAGE_WIDTH
        if abs(preferred_h - self._image_height) > 2 or width != getattr(self, "_image_width", None):
            self._image_width = width
            self._apply_pixmap(width, preferred_h)

    def showEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        # 先让 MaskDialogBase 按父窗口尺寸铺满遮罩并定位，再按实际高度缩放图片
        super().showEvent(e)
        self._fit_to_available_height()
        self.adjustSize()

    def resizeEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(e)
        self._fit_to_available_height()

    def keyPressEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        # Esc 关闭（QDialog 默认行为；显式写出以防子控件拦截）
        if e.key() == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(e)
