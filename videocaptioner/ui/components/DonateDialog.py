import os

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import QLabel
from qfluentwidgets import BodyLabel, MessageBoxBase

from videocaptioner.config import ASSETS_PATH

# 打赏/赞赏图片：r4 起改为单张图片（旧日维护的改版收款码），不再使用原作者的两张二维码。
DONATE_IMAGE_NAME = "donate_oldday.jpg"


class DonateDialog(MessageBoxBase):
    """「支持作者」对话框：展示单张打赏图片。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.DONATE_IMAGE_PATH = os.path.join(ASSETS_PATH, DONATE_IMAGE_NAME)

        self.setup_ui()
        self.setWindowTitle(self.tr("支持作者"))

    def setup_ui(self):
        self.titleLabel = BodyLabel(self.tr("感谢支持"), self)
        self.titleLabel.setAlignment(Qt.AlignCenter)  # type: ignore

        self.descLabel = BodyLabel(
            self.tr(
                "旧日持续维护这个改版：默认自动换行、旧日专用通道、单文件安装包等。\n"
                "如果它帮到了你，欢迎请作者喝杯咖啡；您的支持让我有动力继续折腾这个项目！"
            ),
            self,
        )
        self.descLabel.setAlignment(Qt.AlignCenter)  # type: ignore
        self.descLabel.setWordWrap(True)

        # 单张打赏图片（支付宝收款码，竖版 540x810）
        self.donateLabel = QLabel(self)
        self.donateLabel.setAlignment(Qt.AlignCenter)  # type: ignore
        pixmap = QPixmap(self.DONATE_IMAGE_PATH)
        if not pixmap.isNull():
            self.donateLabel.setPixmap(
                pixmap.scaled(
                    300,
                    450,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.SmoothTransformation,  # type: ignore
                )
            )
        else:
            self.donateLabel.setText(self.tr("打赏图片加载失败：") + self.DONATE_IMAGE_PATH)

        self.viewLayout.setSpacing(16)
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.descLabel)
        self.viewLayout.addWidget(self.donateLabel, alignment=Qt.AlignCenter)  # type: ignore

        # 设置对话框最小宽高（竖版单图，比原来双二维码窄一些）
        self.widget.setMinimumWidth(520)
        self.widget.setMinimumHeight(720)

        # 隐藏是按钮，只显示取消按钮
        self.yesButton.hide()
        self.cancelButton.setText(self.tr("关闭"))
