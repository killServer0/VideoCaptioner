"""「旧日专用通道」说明卡片。

放在 LLM 提供商选中「旧日专用通道」时显示的最下方卡片组里，讲清楚这个通道
就是 DSH Jet Hub 的本机 OpenAI 兼容网关，以及 API 请求地址 / API Key 从哪里拿。
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from PyQt5.QtWidgets import QLabel, QWidget
from qfluentwidgets import BodyLabel, CardWidget, StrongBodyLabel


class OldDayChannelInfoCard(CardWidget):
    """说明卡片：API 请求地址与 API Key 的获取位置。

    说明文字是会自动换行的多段长文本。qfluentwidgets 的 ``ExpandLayout`` 只按控件的
    当前 ``height()`` 排位置，不会为自定义卡片按 sizeHint 动态增高；而把 QLabel 交给
    内部 QVBoxLayout 时，外层在设置固定高度后其宽度分配并不可靠（实测标签仍停在很窄的
    宽度、文字被挤成竖条）。因此这里不走内部 layout，改为在 ``resizeEvent`` 里按实际
    宽度逐段用 ``heightForWidth`` 算出换行后的高度并手动摆放每个标签。
    """

    _PADDING_X = 18
    _PADDING_Y = 16
    _GAP = 6
    _SECTION_GAP = 12
    _INITIAL_WIDTH = 900  # 构造时尚无真实宽度，先用常见的卡片宽度估一个初始高度

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("oldDayChannelInfoCard")
        self._blocks: List[Tuple[QLabel, int]] = []  # (label, spacing-before extra)
        self._last_width = 0

        self.titleLabel = self._title(self.tr("旧日专用通道说明：API 请求地址与 API Key 从哪里获取"))
        self.subtitleLabel = self._body(
            self.tr(
                "本通道 = DSH（DeepSeek Harness）中 Jet Hub 插件的「本机 OpenAI 兼容网关」："
                "复用你在 DSH 里已登录的账号与模型，不占用软件公益模型额度。"
                "使用前请先启动 DSH，并保持 Jet Hub 里的「启用本机网关」为开启状态（默认开启）。"
            )
        )
        self.baseUrlTitleLabel = self._section(self.tr("① API 请求地址（上方「Base URL」填这个）"))
        self.baseUrlLabel = self._body(
            self.tr(
                "默认：http://127.0.0.1:8326/v1（上方已预填，一般不用改）。\n"
                "以 DSH 为准：打开 DSH → Jet Hub 插件页 → 点「网关」打开网关弹窗 → "
                "连接信息里的「API 请求地址」就是它。\n"
                "如果设置过环境变量 DSH_OPENAI_GATEWAY_HOST / DSH_OPENAI_GATEWAY_PORT，"
                "照 DSH 弹窗里实际显示的地址抄（默认端口 8326，只监听本机）。"
            )
        )
        self.apiKeyTitleLabel = self._section(self.tr("② API Key（上方「API Key」填这个）"))
        self.apiKeyLabel = self._body(
            self.tr(
                "方式 A（推荐，在 DSH 里直接复制）：Jet Hub 的「网关」弹窗 → 「API KEY」那一行 → "
                "点「复制密钥」，或点「显示明文」查看 → 粘贴到上方 API Key 输入框。\n"
                "方式 B（读文件）：%USERPROFILE%\\.dsh\\openai-gateway\\api-key"
                "（即 $DSH_HOME/openai-gateway/api-key，本机 DSH_HOME 为 C:\\Users\\Server0\\.dsh）。"
                "用记事本打开后整行复制——是一串 43 位随机字符，没有 sk- 前缀。\n"
                "方式 C（环境变量）：如果设置过 DSH_OPENAI_GATEWAY_API_KEY，DSH 会优先使用它，"
                "此时密钥不在文件里，取该环境变量的值即可。\n"
                "省事做法：点上方「从本机 DSH 读取」，自动按上面的路径/环境变量读取并填入地址与 API Key；"
                "点「检查连接」时若 API Key 还是空的，也会自动尝试读取。"
            )
        )
        self.tipTitleLabel = self._section(self.tr("③ 使用提示"))
        self.tipLabel = self._body(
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

        self._blocks = [
            (self.titleLabel, 0),
            (self.subtitleLabel, 0),
            (self.baseUrlTitleLabel, self._SECTION_GAP),
            (self.baseUrlLabel, 0),
            (self.apiKeyTitleLabel, self._SECTION_GAP),
            (self.apiKeyLabel, 0),
            (self.tipTitleLabel, self._SECTION_GAP),
            (self.tipLabel, 0),
        ]
        self._relayout(self._INITIAL_WIDTH)

    # ------------------------------------------------------------------ builders
    def _title(self, text: str) -> StrongBodyLabel:
        label = StrongBodyLabel(text, self)
        return label

    def _section(self, text: str) -> StrongBodyLabel:
        label = StrongBodyLabel(text, self)
        return label

    def _body(self, text: str) -> BodyLabel:
        label = BodyLabel(text, self)
        label.setWordWrap(True)
        label.setTextInteractionFlags(label.textInteractionFlags() | 0x0001)  # TextSelectableByMouse
        return label

    # ------------------------------------------------------------------ layout
    def _relayout(self, width: int) -> None:
        if width < 240:
            width = self._INITIAL_WIDTH
        inner = width - 2 * self._PADDING_X
        y = self._PADDING_Y
        for label, gap_before in self._blocks:
            y += gap_before
            if label is self.tipLabel:
                y += self._GAP  # 最后一段与上一段之间略微留白
            wrapped = label.heightForWidth(inner) if label.wordWrap() else -1  # type: ignore[attr-defined]
            if wrapped <= 0:
                wrapped = label.sizeHint().height()
            label.setGeometry(self._PADDING_X, y, inner, wrapped)
            label.show()
            y += wrapped + self._GAP
        total = y - self._GAP + self._PADDING_Y
        self._last_width = width
        self.setFixedHeight(max(total, 120))

    def resizeEvent(self, e) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(e)
        width = e.size().width()
        if width != self._last_width and width >= 240:
            self._relayout(width)
