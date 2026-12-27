"""网盘流水线页面的「说明」对话框。

一个可滚动的长说明：这页能干什么、百度/夸克怎么登录、按钮和选项各是什么、会产出什么、
失败怎么排查、以及「目前还不支持」的部分。全部内容都是本项目的真实行为（2026-12-27 实测），
不要写「以后会有」的按钮，避免用户去找不存在的功能。
"""

from __future__ import annotations

from typing import Dict, Tuple

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    MessageBoxBase,
    ScrollArea,
    SubtitleLabel,
)
from qfluentwidgets.common.style_sheet import isDarkTheme

BAIDU_HOME = "https://pan.baidu.com"
QUARK_HOME = "https://pan.quark.cn"
HDLG_TEXT_WIDTH = 660  # 说明正文的换行宽度（滚动区视口约 748，留出滚动条与内边距）


# --------------------------------------------------------------------------- 说明正文（分组渲染，便于测试计数）
def help_sections() -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str], Dict[str, str]]:
    """返回 (功能, 百度登录, 夸克登录, 使用与产物)。每条都是「标题 → 正文」，正文用换行分隔要点。"""
    features = {
        "这页做什么": (
            "把百度网盘 / 夸克网盘的分享链接（可多条）交给它，自动完成：下载 → 解压 → 找视频 → 生成字幕 → "
            "把字幕烧进画面并转成 AV1（MKV）。一条链接走完整个流程，多条链接排队跑。"
        ),
        "下载（会自动依次尝试）": (
            "百度：① 官方命令行 bdpan（稳定性最好，需先登录）→ ② 第三方 BaiduPCS-Go（需先登录）→ ③ 用浏览器打开链接，"
            "由你自己在百度网盘官方客户端里下到本页的保存目录。\n"
            "夸克：走 Cookie 接口（先在网盘里转存到临时目录，再按直链分片下载）。会员速度跟随你的账号等级。"
        ),
        "解压": (
            "真压缩包、伪装成 .mp4/.jpg 等后缀的压缩包、分卷压缩包、压缩包套压缩包都会处理："
            "先按文件头识别真实格式（zip / 7z / rar 等）并改回正确后缀，再解压，嵌套最多 3 层。\n"
            "带密码的压缩包会弹窗要密码；输错会重新问，最多 3 次。"
        ),
        "字幕": (
            "解压后自动找出里面的视频，用你在「设置」页选的识别引擎（默认 B 接口，免费、无需本地模型）转写，"
            "再自动断句换行，生成同名 .srt 与 .ass。"
        ),
        "AV1": (
            "把视频和字幕合成一次编码：有 RTX 40 系以上显卡（含朋友的 RTX PRO 5000 Blackwell）时走显卡硬件编码 av1_nvenc；"
            "没有可用的硬件编码时自动回退 CPU（libsvtav1，很慢但兼容）。已经是 AV1 的视频会跳过转码。"
        ),
        "产物放在哪": (
            "保存目录/<链接ID或标题>/ 里是下载与解压出来的东西（解压在 _extracted/），"
            "成片在 保存目录/<链接ID或标题>/AV1/<视频名>.av1.mkv；字幕与视频放在一起（同名 .srt / .ass）。"
        ),
        "剪贴板自动处理（可选开关）": (
            "打开页面上的「自动读取剪贴板」开关后：在浏览器或其它程序里复制百度/夸克分享链接，"
            "本页会自动把新链接填进输入框并开始处理——窗口在后台或最小化到托盘也生效，不会把窗口弹到前面。\n"
            "已成功处理过的链接会记在本机（APPDATA\\media_pipeline\\processed_links.json），之后再次复制会自动跳过；"
            "失败或被取消的链接重新复制会再试。上一批还没跑完时新复制的链接会排队，当前批次结束后自动开始。"
        ),
    }
    baidu = {
        "为什么必须先登录": (
            "百度网盘不允许匿名下载别人的分享链接，官方 CLI 和第三方工具都要用你的账号身份。"
            "会员权益（速度）也是按登录账号算的。"
        ),
        "第一步：在设置里填好 bdpan 的路径": (
            "本程序不会内置百度命令行工具。装好后让本页能找得到它，二选一即可：\n"
            "· 把 bdpan.exe 放到系统 PATH 里；\n"
            "· 或设置环境变量 VIDEOCAPTIONER_BDPAN_PATH=D:\\某处\\bdpan.exe（应用会优先读这个变量）。\n"
            "官方安装方式：官方安装器 bdpan-installer-windows-amd64.exe（百度网盘 CDN 下载）用 "
            "bdpan-installer-windows-amd64.exe -dir <目录> -yes 安装；也可以只用第三方 BaiduPCS-Go，跳过这一步。"
        ),
        "第二步：用 bdpan 登录（推荐）": (
            "在命令行窗口执行（`--auth-confirmed` 表示你已读过并确认安全须知）：\n"
            "  bdpan login --json --no-check-update --auth-confirmed\n"
            "命令会打印一条 pan.baidu.com 的授权链接；在浏览器里打开，用百度账号确认授权。"
            "本程序界面里暂时还没有「一键授权」按钮，需要你在命令行里跑这一条。"
            "登录状态会保存在 bdpan 自己的配置目录，之后本页直接就能用。"
        ),
        "备选：用 BaiduPCS-Go 登录": (
            "把 BaiduPCS-Go.exe 放到 PATH，或设置 VIDEOCAPTIONER_BAIDUPCS_PATH。然后任选一种登录：\n"
            "  BaiduPCS-Go login -cookies=<浏览器里百度网盘首页的整段 Cookie>   ← 官方推荐写法\n"
            "  BaiduPCS-Go login -bduss=<BDUSS> -stoken=<STOKEN>\n"
            "Cookie / BDUSS 等同账号登录态，只填在你自己的电脑上，不要发给别人、不要贴到公开仓库。"
        ),
        "第三步：本页从哪一步开始用得到它": (
            "「下载方式」下拉里：\n"
            "· 自动（推荐）：先试 bdpan，失败再试 BaiduPCS-Go，最后才退到「浏览器打开、你手动下」；\n"
            "· 百度官方 CLI bdpan：只用官方命令行；\n"
            "· 第三方：只用 BaiduPCS-Go / 夸克 Cookie 接口；\n"
            "· 官方 GUI 回退：只打开链接，不自动下载。"
        ),
    }
    quark = {
        "为什么需要 Cookie": (
            "夸克没有面向普通用户的公开下载接口，可用的是网页版登录态（Cookie）。"
            "Cookie 等同登录账号，所以本程序只把它加密保存在本机（Windows 用系统 DPAPI，按当前用户加密），不会上传到任何地方。"
        ),
        "第一步：在浏览器里登录夸克网盘": (
            "用浏览器打开 https://pan.quark.cn 并完成登录（建议用网页版登录，不要用手机 App 扫码得到的会话——"
            "夸克对扫码会话限制直链下载）。"
        ),
        "第二步：复制整段 Cookie": (
            "在已登录的页面按 F12 → Network（网络）→ 随便点一个发往 drive-pc.quark.cn 的请求 → "
            "在请求头里找到 Cookie 那一整行，整段复制（包含 __pus=…、__puus=…、kps/sign/vcode 等字段）。"
        ),
        "第三步：粘贴进本页": (
            "点页面右上角「夸克账号登录」，把整段 Cookie 粘进输入框 → 保存。"
            "保存后凭据存放在本机（APPDATA\\media_pipeline\\secrets.json，DPAPI 加密），下次不用再填。\n"
            "如果 Cookie 过期或换了账号：再点一次「夸克账号登录」粘贴新的即可覆盖旧值。"
        ),
    }
    usage = {
        "1. 选保存目录": (
            "点「保存到：」右边的文件夹按钮选一个目录（也可以直接输入路径）。所有下载、解压、成片都在这下面，"
            "每条链接一个子目录，重名会自动加序号，不会覆盖已有文件。"
        ),
        "2. 粘链接": (
            "在输入框里贴一条或多条链接，行内可以带提取码：\n"
            "  https://pan.baidu.com/s/1xxxxxxxx?pwd=abcd\n"
            "  https://pan.quark.cn/s/abcdef123456 提取码：wxyz\n"
            "整段分享口令（「通过网盘分享的文件：… 链接: … 提取码: …」）直接粘进来也能认出来。"
        ),
        "3. 选项": (
            "· 生成字幕并烧录：关掉就只转码、不生成字幕也不烧录；\n"
            "· LLM 优化/翻译（跟随设置页）：勾上后，会按「设置」页里的 LLM 与「需要优化/需要翻译」开关处理，"
            "没配 LLM 时会直接报错；不勾就是纯识别 + 断句换行，不花 LLM 的钱；\n"
            "· 解压后打开目录 / 完成后打开成片：自动弹出资源管理器或播放器；\n"
            "· AV1 CQ：质量参数，越小画质越好、文件越大（30–38，默认 36）；\n"
            "· 自动读取剪贴板：默认关。打开后新复制的百度/夸克链接自动填入并开始（后台也生效），"
            "已成功的链接跳过、失败的重新复制会重试；手动点「开始处理」仍会照常处理输入框里的链接；\n"
            "· 下载方式：见上面百度那一节。夸克目前只走 Cookie 接口。"
        ),
        "4. 开始处理 / 停止 / 清空列表 / 说明": (
            "· 开始处理：把输入框里的链接逐条建任务，表格里每行一条；下载同时最多 2 条，转码同时 1 条（排队）；\n"
            "· 停止：让所有任务在当前步骤结束的地方停下，状态变「已取消」；\n"
            "· 清空列表：任务都停下后清掉表格；\n"
            "· 说明：就是你现在看的这个。"
        ),
        "5. 看表格": (
            "四列：链接（平台 + 分享 ID）、状态（等待中 / 下载中 / 解压中 / 等待解压码 / 生成字幕后处理中 / 转码中 / "
            "已完成 / 失败 / 已取消）、进度条、消息（当前在做什么，或失败原因）。"
        ),
        "6. 密码压缩包": (
            "需要解压码时会弹出输入框：常可以把分享链接里的提取码先试一次；输错会重新弹，最多 3 次；"
            "点取消则该条任务失败（其余任务照常）。"
        ),
        "失败常见原因": (
            "· 「bdpan 失败：需要完成百度网盘授权」→ 按上面百度第 2 步登录一次；\n"
            "· 「BaiduPCS-Go 未登录」→ 按备选方式登录；\n"
            "· 「未配置夸克网盘 Cookie」或「分享不存在」→ 先点「夸克账号登录」粘贴 Cookie，并确认链接没过期；\n"
            "· 「转码失败…av1_nvenc」→ 本机显卡不支持 AV1 硬件编码时会自动回退 CPU；回退也失败说明 ffmpeg 能力不足，"
            "检查设置里的 ffmpeg；\n"
            "· 依赖行里 bdpan ✗ / 7z ✗ → 没找到对应程序，按上面「第一步」配置路径或安装 7-Zip。"
        ),
        "目前还不支持的": (
            "· 百度「下完后自动接着跑」没有做：官方 GUI 回退那一步只会帮你打开链接，你需要自己在百度网盘客户端里下到保存目录，"
            "再点「开始处理」重跑这条；\n"
            "· 夸克里只有文件夹、没有文件的分享链接暂时不支持（会提示失败）；\n"
            "· LLM 翻译只接了设置页里的必应/谷歌免费翻译，其他翻译服务在这条流水线里还没接；\n"
            "· 音频默认原样 copy；遇到 MKV 不兼容的音频不会自动换编码；\n"
            "· 只输出 8-bit，10-bit/HDR 源会按 8-bit 转。"
        ),
    }
    return features, baidu, quark, usage


class PipelineHelpDialog(MessageBoxBase):
    """「说明」对话框：一个可滚动的长文档 + 关闭按钮。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("网盘流水线 · 使用说明"))
        self.titleLabel = SubtitleLabel(self.tr("网盘流水线 · 使用说明"), self)
        self.viewLayout.addWidget(self.titleLabel)

        self.scroll = ScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumSize(740, 540)
        self.scroll.enableTransparentBackground()  # 否则是一个白底框，压住说明文字
        self.body = QWidget(self.scroll)
        self.body.setStyleSheet("background: transparent;")
        self.bodyLayout = QVBoxLayout(self.body)
        self.bodyLayout.setContentsMargins(4, 4, 16, 4)
        self.bodyLayout.setSpacing(6)
        self.scroll.setWidget(self.body)
        self.viewLayout.addWidget(self.scroll)
        self.section_titles: list[str] = []
        self._render()
        self.set_adaptive_style()

        self.yesButton.setText(self.tr("我知道了"))
        self.hideCancelButton()
        self.widget.setMinimumWidth(800)
        self.setClosableOnMaskClicked(True)

    # ------------------------------------------------------------------ 渲染
    def _render(self) -> None:
        features, baidu, quark, usage = help_sections()
        self.section_titles = []

        def section(title: str) -> None:
            self.section_titles.append(title)
            lbl = SubtitleLabel(title, self.body)
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)  # 方便复制命令
            if len(self.section_titles) > 1:
                self.bodyLayout.addSpacing(10)
            self.bodyLayout.addWidget(lbl)

        def sub(title: str, text: str) -> None:
            cap = CaptionLabel(title, self.body)
            cap.setStyleSheet("font-weight: 600; color: %s;" % ("#ffffff" if dark else "#000000"))
            cap.setWordWrap(True)
            self.bodyLayout.addSpacing(4)  # 二级标题前留一点空，密排长文才不挤成一坨
            self.bodyLayout.addWidget(cap)
            lbl = BodyLabel(text, self.body)
            lbl.setWordWrap(True)
            lbl.setMinimumWidth(HDLG_TEXT_WIDTH - 60)  # 固定换行宽度（740 视口），长文不跑出窗口
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.bodyLayout.addWidget(lbl)

        dark = isDarkTheme()
        section("这个页面能做什么")
        for k, v in features.items():
            sub(k, v)

        section("百度网盘账号：怎么登录")
        for k, v in baidu.items():
            sub(k, v)

        section("夸克网盘账号：怎么登录")
        for k, v in quark.items():
            sub(k, v)

        section("怎么用这个页面（按顺序）")
        for k, v in usage.items():
            sub(k, v)

        section("安全与隐私")
        lbl = BodyLabel(
            "· 夸克 Cookie 只在本机加密保存（Windows DPAPI，按当前用户加密，别的账户/别的电脑解不开）；"
            "bdpan / BaiduPCS-Go 的登录态保存在它们自己的配置目录。\n"
            "· 本页的依赖行会显示 Cookie 的保护方式（dpapi / obf），以及找到的 ffmpeg / 7z / bdpan / BaiduPCS-Go。\n"
            "· 第三方工具（BaiduPCS-Go、夸克 Cookie 接口）依赖网盘的私有接口，网盘改版后可能失效；"
            "默认的「自动」会先试官方命令行，尽量少走第三方。",
            self.body,
        )
        lbl.setWordWrap(True)
        lbl.setMaximumWidth(HDLG_TEXT_WIDTH)
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.bodyLayout.addWidget(lbl)
        tip = CaptionLabel(self.tr("提示：本说明里的命令可以直接选中复制。改动任一步后，回到页面点「开始处理」即可重跑。"), self.body)
        tip.setWordWrap(True)
        self.bodyLayout.addSpacing(10)
        self.bodyLayout.addWidget(tip)
        self.bodyLayout.addStretch(1)

    def set_adaptive_style(self) -> None:
        """跟随主题调整正文颜色（深色下 BodyLabel 默认色偏淡，长文要看得清）。"""
        dark = isDarkTheme()
        for lbl in self.body.findChildren(QLabel):
            if isinstance(lbl, BodyLabel):
                lbl.setStyleSheet("color: %s;" % ("#e8e8e8" if dark else "#1f1f1f"))


__all__ = ["PipelineHelpDialog", "help_sections"]
