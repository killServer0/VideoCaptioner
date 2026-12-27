
from PyQt5.QtCore import Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QFileDialog, QLabel, QWidget
from qfluentwidgets import (
    ComboBoxSettingCard,
    CustomColorSettingCard,
    ExpandLayout,
    HyperlinkCard,
    InfoBar,
    OptionsSettingCard,
    PrimaryPushSettingCard,
    PushButton,
    PushSettingCard,
    RangeSettingCard,
    ScrollArea,
    SettingCardGroup,
    SwitchSettingCard,
    setTheme,
    setThemeColor,
)
from qfluentwidgets import FluentIcon as FIF

from videocaptioner.config import (
    AUTHOR,
    FEEDBACK_URL,
    FORK_MAINTAINER,
    HELP_URL,
    RELEASE_URL,
    UPSTREAM_REPO_URL,
    VERSION,
    YEAR,
)
from videocaptioner.core.constant import (
    INFOBAR_DURATION_ERROR,
    INFOBAR_DURATION_SUCCESS,
    INFOBAR_DURATION_WARNING,
)
from videocaptioner.core.entities import LLMServiceEnum, TranscribeModelEnum, TranslatorServiceEnum
from videocaptioner.core.llm import check_whisper_connection
from videocaptioner.core.llm.check_llm import check_llm_connection, get_available_models
from videocaptioner.core.llm.old_day_channel import (
    OLD_DAY_DEFAULT_BASE_URL,
    OLD_DAY_DEFAULT_MODELS,
    read_dsh_gateway_key,
    resolve_dsh_gateway_base_url,
)
from videocaptioner.core.llm.public_service import (
    default_usage_store,
    is_default_public_endpoint,
)
from videocaptioner.core.utils.cache import (
    close_all_caches,
    disable_cache,
    enable_cache,
    reopen_all_caches,
)
from videocaptioner.core.utils.cache_cleanup import format_size, scan_cache
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.ui.common.config import cfg
from videocaptioner.ui.common.signal_bus import signalBus
from videocaptioner.ui.components.CacheCleanupDialog import CacheCleanupDialog
from videocaptioner.ui.components.EditComboBoxSettingCard import EditComboBoxSettingCard
from videocaptioner.ui.components.LineEditSettingCard import LineEditSettingCard
from videocaptioner.ui.components.OldDayChannelInfoCard import OldDayChannelInfoCard
from videocaptioner.ui.components.SpinBoxSettingCard import SpinBoxSettingCard

logger = setup_logger("setting_interface")


class SettingInterface(ScrollArea):
    """设置界面"""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setWindowTitle(self.tr("设置"))
        self.scrollWidget = QWidget()
        self.expandLayout = ExpandLayout(self.scrollWidget)
        self.settingLabel = QLabel(self.tr("设置"), self)

        # 初始化所有设置组
        self.__initGroups()
        # 初始化所有配置卡片
        self.__initCards()
        # 初始化界面
        self.__initWidget()
        # 初始化布局
        self.__initLayout()
        # 连接信号和槽
        self.__connectSignalToSlot()
        # 缓存统计涉及扫描临时目录，延后到事件循环里做，避免拖慢设置页打开
        self._cache_refresh_timer = QTimer(self)
        self._cache_refresh_timer.setSingleShot(True)
        self._cache_refresh_timer.timeout.connect(self._refresh_cache_summary)
        self._cache_refresh_timer.start(120)

    def __initGroups(self):
        """初始化所有设置组"""
        # 转录配置组
        self.transcribeGroup = SettingCardGroup(self.tr("转录配置"), self.scrollWidget)
        # LLM配置组
        self.llmGroup = SettingCardGroup(self.tr("LLM配置"), self.scrollWidget)
        # 翻译服务组
        self.translate_serviceGroup = SettingCardGroup(
            self.tr("翻译服务"), self.scrollWidget
        )
        # 翻译与优化组
        self.translateGroup = SettingCardGroup(self.tr("翻译与优化"), self.scrollWidget)
        # 字幕合成配置组
        self.subtitleGroup = SettingCardGroup(
            self.tr("字幕合成配置"), self.scrollWidget
        )
        # 保存配置组
        self.saveGroup = SettingCardGroup(self.tr("保存配置"), self.scrollWidget)
        # 个性化组
        self.personalGroup = SettingCardGroup(self.tr("个性化"), self.scrollWidget)
        # 关于组
        self.aboutGroup = SettingCardGroup(self.tr("关于"), self.scrollWidget)

    def __initCards(self):
        """初始化所有配置卡片"""

        # ASR 服务配置卡片
        self.__createASRServiceCards()

        # LLM配置卡片
        self.__createLLMServiceCards()

        # 翻译配置卡片
        self.__createTranslateServiceCards()

        # 翻译与优化配置卡片
        self.subtitleCorrectCard = SwitchSettingCard(
            FIF.EDIT,
            self.tr("字幕校正"),
            self.tr("字幕处理过程是否对生成的字幕错别字、名词等进行校正"),
            cfg.need_optimize,
            self.translateGroup,
        )
        self.subtitleTranslateCard = SwitchSettingCard(
            FIF.LANGUAGE,
            self.tr("字幕翻译"),
            self.tr("字幕处理过程是否对生成的字幕进行翻译"),
            cfg.need_translate,
            self.translateGroup,
        )
        # 默认开启：字幕自动换行 / 重新断句（默认值 True，可在此或字幕界面齿轮里关闭）
        self.subtitleSplitCard = SwitchSettingCard(
            FIF.ALIGNMENT,
            self.tr("字幕分割（自动换行）"),
            self.tr("默认开启：用大模型把长句拆成短句并按时间戳分配，关闭后保留原始分句，不再自动换行"),
            cfg.need_split,
            self.translateGroup,
        )
        self.targetLanguageCard = ComboBoxSettingCard(
            cfg.target_language,
            FIF.LANGUAGE,
            self.tr("目标语言"),
            self.tr("选择翻译字幕的目标语言"),
            texts=[lang.value for lang in cfg.target_language.validator.options],  # type: ignore
            parent=self.translateGroup,
        )

        # 字幕合成配置卡片
        self.subtitleStyleCard = HyperlinkCard(
            "",
            self.tr("修改"),
            FIF.FONT,
            self.tr("字幕样式"),
            self.tr("选择字幕的样式（颜色、大小、字体等）"),
            self.subtitleGroup,
        )
        self.subtitleLayoutCard = HyperlinkCard(
            "",
            self.tr("修改"),
            FIF.FONT,
            self.tr("字幕布局"),
            self.tr("选择字幕的布局（单语、双语）"),
            self.subtitleGroup,
        )
        self.needVideoCard = SwitchSettingCard(
            FIF.VIDEO,
            self.tr("需要合成视频"),
            self.tr("开启时触发合成视频，关闭时跳过"),
            cfg.need_video,
            self.subtitleGroup,
        )
        self.softSubtitleCard = SwitchSettingCard(
            FIF.FONT,
            self.tr("软字幕"),
            self.tr("开启时字幕可在播放器中关闭或调整，关闭时字幕烧录到视频画面上"),
            cfg.soft_subtitle,
            self.subtitleGroup,
        )
        self.videoQualityCard = ComboBoxSettingCard(
            cfg.video_quality,
            FIF.SPEED_HIGH,
            self.tr("视频合成质量"),
            self.tr("硬字幕视频合成时的质量等级（质量越高文件越大，编码时间越长）"),
            texts=[quality.value for quality in cfg.video_quality.validator.options],  # type: ignore
            parent=self.subtitleGroup,
        )

        # 保存配置卡片
        self.savePathCard = PushSettingCard(
            self.tr("工作文件夹"),
            FIF.SAVE,
            self.tr("工作目录路径"),
            cfg.get(cfg.work_dir),
            self.saveGroup,
        )

        # 个性化配置卡片
        self.cacheEnabledCard = SwitchSettingCard(
            FIF.HISTORY,
            self.tr("启用缓存"),
            self.tr("相同配置下会复用之前的 ASR 和 LLM 结果；关闭缓存后每次重新生成"),
            cfg.cache_enabled,
            self.personalGroup,
        )
        # 恢复 v1.3.3 的 ASR 结果缓存独立开关（只影响转录识别结果的复用）
        self.useAsrCacheCard = SwitchSettingCard(
            FIF.SYNC,
            self.tr("复用 ASR 识别结果缓存"),
            self.tr("相同音频与识别参数下直接复用上次的转录结果，不重复调用识别；关闭后每次重新识别（总缓存关闭时本项不生效）"),
            cfg.use_asr_cache,
            self.saveGroup,
        )
        self.cacheCleanupCard = PushSettingCard(
            self.tr("清除缓存"),
            FIF.BROOM,
            self.tr("清除缓存"),
            self.tr("正在统计各盘符残留缓存…"),
            self.saveGroup,
        )
        self.cacheCleanupCard.setToolTip(
            self.tr(
                "统计应用缓存、旧更新包、系统临时目录里的本软件残留，按盘符汇总；"
                "可安全清理的部分会移入回收站；正在使用/写入的会自动跳过。"
            )
        )
        self.themeCard = OptionsSettingCard(
            cfg.themeMode,
            FIF.BRUSH,
            self.tr("应用主题"),
            self.tr("更改应用程序的外观"),
            texts=[self.tr("浅色"), self.tr("深色"), self.tr("使用系统设置")],
            parent=self.personalGroup,
        )
        self.themeColorCard = CustomColorSettingCard(
            cfg.themeColor,
            FIF.PALETTE,
            self.tr("主题颜色"),
            self.tr("更改应用程序的主题颜色"),
            self.personalGroup,
        )
        self.zoomCard = OptionsSettingCard(
            cfg.dpiScale,
            FIF.ZOOM,
            self.tr("界面缩放"),
            self.tr("更改小部件和字体的大小"),
            texts=["100%", "125%", "150%", "175%", "200%", self.tr("使用系统设置")],
            parent=self.personalGroup,
        )
        self.languageCard = ComboBoxSettingCard(
            cfg.language,
            FIF.LANGUAGE,
            self.tr("语言"),
            self.tr("设置您偏好的界面语言"),
            texts=["简体中文", "繁體中文", "English", self.tr("使用系统设置")],
            parent=self.personalGroup,
        )

        # 关于卡片
        self.helpCard = HyperlinkCard(
            HELP_URL,
            self.tr("打开帮助页面"),
            FIF.HELP,
            self.tr("帮助"),
            self.tr("发现新功能并了解有关VideoCaptioner的使用技巧"),
            self.aboutGroup,
        )
        self.feedbackCard = PrimaryPushSettingCard(
            self.tr("提供反馈"),
            FIF.FEEDBACK,
            self.tr("提供反馈"),
            self.tr("登录 GitHub 后可直接在软件内填写并提交 issue；不登录则打开 GitHub Issues 网页"),
            self.aboutGroup,
        )
        # r29：反馈方式（记住的选择）一览；点「更改」重新弹出两个选项
        try:
            from videocaptioner.ui.components.FeedbackDialog import feedback_mode_summary

            _mode_text = feedback_mode_summary()
        except Exception:  # noqa: BLE001
            _mode_text = ""
        self.feedbackModeCard = PushSettingCard(
            self.tr("更改"),
            FIF.EDIT,
            self.tr("反馈方式"),
            _mode_text,
            self.aboutGroup,
        )
        self.aboutCard = PrimaryPushSettingCard(
            self.tr("检查更新"),
            FIF.INFO,
            self.tr("关于"),
            "© "
            + self.tr("版权所有")
            + f" {YEAR}, {AUTHOR}（原作者） / {FORK_MAINTAINER}（改版维护）. "
            + self.tr("上游项目：")
            + f"{UPSTREAM_REPO_URL} "
            + self.tr("版本")
            + " "
            + VERSION,
            self.aboutGroup,
        )
        # 启动时检查更新（真正生效的开关：关闭后启动阶段不再联网请求版本接口）
        self.checkUpdateAtStartUpCard = SwitchSettingCard(
            FIF.UPDATE,
            self.tr("启动时检查更新"),
            self.tr("启动时向 GitHub 检查本仓库的新版本；发现新版本会询问是否立即更新（应用内下载、校验并安装，不会强制更新）"),
            cfg.checkUpdateAtStartUp,
            self.aboutGroup,
        )

        # 添加卡片到对应的组
        self.translateGroup.addSettingCard(self.subtitleCorrectCard)
        self.translateGroup.addSettingCard(self.subtitleTranslateCard)
        self.translateGroup.addSettingCard(self.subtitleSplitCard)
        self.translateGroup.addSettingCard(self.targetLanguageCard)

        self.subtitleGroup.addSettingCard(self.subtitleStyleCard)
        self.subtitleGroup.addSettingCard(self.subtitleLayoutCard)
        self.subtitleGroup.addSettingCard(self.needVideoCard)
        self.subtitleGroup.addSettingCard(self.softSubtitleCard)
        self.subtitleGroup.addSettingCard(self.videoQualityCard)

        self.saveGroup.addSettingCard(self.savePathCard)
        self.saveGroup.addSettingCard(self.cacheEnabledCard)
        self.saveGroup.addSettingCard(self.useAsrCacheCard)
        self.saveGroup.addSettingCard(self.cacheCleanupCard)

        self.personalGroup.addSettingCard(self.themeCard)
        self.personalGroup.addSettingCard(self.themeColorCard)
        self.personalGroup.addSettingCard(self.zoomCard)
        self.personalGroup.addSettingCard(self.languageCard)

        self.aboutGroup.addSettingCard(self.helpCard)
        self.aboutGroup.addSettingCard(self.feedbackCard)
        self.aboutGroup.addSettingCard(self.feedbackModeCard)
        self.aboutGroup.addSettingCard(self.aboutCard)
        self.aboutGroup.addSettingCard(self.checkUpdateAtStartUpCard)

    def __createLLMServiceCards(self):
        """创建LLM服务相关的配置卡片"""
        # 服务选择卡片
        self.llmServiceCard = ComboBoxSettingCard(
            cfg.llm_service,
            FIF.ROBOT,
            self.tr("LLM 提供商"),
            self.tr("选择大模型提供商，用于字幕断句、优化、翻译；「旧日专用通道」= 本机 DSH Jet Hub 网关，获取方式见选中后的说明卡片"),
            texts=[service.value for service in cfg.llm_service.validator.options],  # type: ignore
            parent=self.llmGroup,
        )
        self.llmServiceCard.comboBox.setMinimumWidth(150)

        # 「官方API」推广链接卡（api.videocaptioner.cn 是上游作者的第三方付费推广，本改版不展示、不使用）
        self.openaiOfficialApiCard = HyperlinkCard(
            "https://api.videocaptioner.cn/register?aff=UrLB",
            self.tr("访问"),
            FIF.DEVELOPER_TOOLS,
            self.tr("VideoCaptioner 官方API"),
            self.tr("集成多种大语言模型，支持高并发字幕优化、翻译"),
            self.llmGroup,
        )
        # 默认隐藏
        self.openaiOfficialApiCard.setVisible(False)

        # 批量处理并发数（批量处理页同时处理的任务数；1 = 逐个处理，>1 = 多任务并行）
        self.batchConcurrencyCard = SpinBoxSettingCard(
            cfg.batch_max_concurrent,
            FIF.SPEED_HIGH,
            self.tr("批量处理并发数"),
            self._batch_concurrency_hint(),  # r9：按当前 Faster Whisper 模型动态显示的显存估算
            minimum=1,
            maximum=16,
            parent=self.llmGroup,
        )

        # 定义每个服务的配置
        service_configs = {
            LLMServiceEnum.OPENAI: {
                "prefix": "openai",
                "api_key_cfg": cfg.openai_api_key,
                "api_base_cfg": cfg.openai_api_base,
                "model_cfg": cfg.openai_model,
                "default_base": "https://api.openai.com/v1",
                "default_models": [
                    "gemini-2.5-pro",
                    "gpt-5",
                    "claude-sonnet-4-5-20250929",
                    "gemini-2.5-flash",
                    "claude-haiku-4-5-20251001",
                ],
            },
            LLMServiceEnum.SILICON_CLOUD: {
                "prefix": "silicon_cloud",
                "api_key_cfg": cfg.silicon_cloud_api_key,
                "api_base_cfg": cfg.silicon_cloud_api_base,
                "model_cfg": cfg.silicon_cloud_model,
                "default_base": "https://api.siliconflow.cn/v1",
                "default_models": [
                    "moonshotai/Kimi-K2-Instruct-0905",
                    "deepseek-ai/DeepSeek-V3",
                ],
            },
            LLMServiceEnum.DEEPSEEK: {
                "prefix": "deepseek",
                "api_key_cfg": cfg.deepseek_api_key,
                "api_base_cfg": cfg.deepseek_api_base,
                "model_cfg": cfg.deepseek_model,
                "default_base": "https://api.deepseek.com/v1",
                "default_models": ["deepseek-chat", "deepseek-reasoner"],
            },
            LLMServiceEnum.OLLAMA: {
                "prefix": "ollama",
                "api_key_cfg": cfg.ollama_api_key,
                "api_base_cfg": cfg.ollama_api_base,
                "model_cfg": cfg.ollama_model,
                "default_base": "http://localhost:11434/v1",
                "default_models": ["qwen3:8b"],
            },
            LLMServiceEnum.LM_STUDIO: {
                "prefix": "LM Studio",
                "api_key_cfg": cfg.lm_studio_api_key,
                "api_base_cfg": cfg.lm_studio_api_base,
                "model_cfg": cfg.lm_studio_model,
                "default_base": "http://localhost:1234/v1",
                "default_models": ["qwen3:8b"],
            },
            LLMServiceEnum.GEMINI: {
                "prefix": "gemini",
                "api_key_cfg": cfg.gemini_api_key,
                "api_base_cfg": cfg.gemini_api_base,
                "model_cfg": cfg.gemini_model,
                "default_base": "https://generativelanguage.googleapis.com/v1beta/openai/",
                "default_models": [
                    "gemini-2.5-pro",
                    "gemini-2.5-flash",
                    "gemini-2.0-flash-lite",
                ],
            },
            LLMServiceEnum.CHATGLM: {
                "prefix": "chatglm",
                "api_key_cfg": cfg.chatglm_api_key,
                "api_base_cfg": cfg.chatglm_api_base,
                "model_cfg": cfg.chatglm_model,
                "default_base": "https://open.bigmodel.cn/api/paas/v4",
                "default_models": ["glm-4-plus", "glm-4-air-250414", "glm-4-flash"],
            },
            LLMServiceEnum.PUBLIC: {
                "prefix": "public",
                "api_key_cfg": cfg.public_api_key,
                "api_base_cfg": cfg.public_api_base,
                "model_cfg": cfg.public_model,
                "default_base": "https://ddg.bkfeng.top/v1",
                "default_models": ["gpt-4o-mini"],
            },
            # 旧日专用通道：DSH（DeepSeek Harness）里 Jet Hub 插件的本机 OpenAI 兼容网关。
            # 地址/模型为默认值可改；密钥不内置（配置文件里默认空，用时从本机 DSH 读或由用户粘贴）。
            LLMServiceEnum.OLD_DAY: {
                "prefix": "old_day",
                "api_key_cfg": cfg.old_day_api_key,
                "api_base_cfg": cfg.old_day_api_base,
                "model_cfg": cfg.old_day_model,
                "default_base": OLD_DAY_DEFAULT_BASE_URL,
                "default_models": list(OLD_DAY_DEFAULT_MODELS),
            },
        }

        # 创建服务配置映射
        self.llm_service_configs = {}

        # 为每个服务创建配置卡片
        for service, config in service_configs.items():
            prefix = config["prefix"]

            # 创建API Key卡片
            api_key_card = LineEditSettingCard(
                config["api_key_cfg"],
                FIF.FINGERPRINT,
                self.tr("API Key"),
                (
                    self.tr("留空会自动读取本机 DSH 密钥；也可在 DSH Jet Hub「网关」弹窗点「复制密钥」后粘贴")
                    if service == LLMServiceEnum.OLD_DAY
                    else self.tr(f"输入您的 {service.value} API Key")
                ),
                (
                    "粘贴 DSH 网关密钥（43 位随机字符）"
                    if service == LLMServiceEnum.OLD_DAY
                    else ("sk-" if service != LLMServiceEnum.OLLAMA else "")
                ),
                self.llmGroup,
            )
            setattr(self, f"{prefix}_api_key_card", api_key_card)

            # 创建Base URL卡片
            api_base_card = LineEditSettingCard(
                config["api_base_cfg"],
                FIF.LINK,
                self.tr("Base URL"),
                self.tr(f"输入 {service.value} Base URL"),
                config["default_base"],
                self.llmGroup,
            )
            setattr(self, f"{prefix}_api_base_card", api_base_card)

            # 设置只读状态：OpenAI、Ollama、LM Studio 以及可覆盖的公益模型可编辑 Base URL
            if service not in [
                LLMServiceEnum.OPENAI,
                LLMServiceEnum.OLLAMA,
                LLMServiceEnum.LM_STUDIO,
                LLMServiceEnum.PUBLIC,
                LLMServiceEnum.OLD_DAY,
            ]:
                api_base_card.lineEdit.setReadOnly(True)

            # 创建模型选择卡片（r7：带分类 + 搜索的模型选择器；缓存上次「检查连接」拉到的模型列表）
            cached_models = []
            try:
                from videocaptioner.core.llm.model_catalog import load_model_list

                cached_models = load_model_list(service.value)
            except Exception:  # noqa: BLE001
                cached_models = []
            model_card = EditComboBoxSettingCard(
                config["model_cfg"],
                FIF.ROBOT,  # type: ignore
                self.tr("模型"),
                self.tr(f"选择 {service.value} 模型"),
                config["default_models"],
                self.llmGroup,
                enable_picker=True,
                provider=service.value,
            )
            if cached_models:
                try:
                    model_card.setModelCandidates(cached_models, keep_current=True)
                except Exception:  # noqa: BLE001
                    pass
            setattr(self, f"{prefix}_model_card", model_card)

            # 存储服务配置
            cards = [api_key_card, api_base_card, model_card]

            self.llm_service_configs[service] = {
                "cards": cards,
                "api_base": api_base_card,
                "api_key": api_key_card,
                "model": model_card,
            }

        # 软件公益模型：今日剩余额度说明 + 每日额度/并发/批量的可调卡片
        # （这些卡片只创建并登记到 PUBLIC 的 cards 列表，真正的加入布局在 __initLayout
        #  里通过 addSettingCard 完成；不要直接往 group.layout() 里塞控件，否则会和
        #  ExpandLayout 的卡片重叠。）
        self.public_quota_label = QLabel(self.llmGroup)
        self.public_quota_label.setStyleSheet("color: #888888; padding: 0 8px;")
        self.public_daily_limit_card = SpinBoxSettingCard(
            cfg.public_daily_limit,
            FIF.HISTORY,
            self.tr("公益模型每日额度（任务数）"),
            self.tr("每个任务扣 1 次；0 表示不限制"),
            minimum=0,
            maximum=100000,
            parent=self.llmGroup,
        )
        self.public_thread_num_card = SpinBoxSettingCard(
            cfg.public_thread_num,
            FIF.SPEED_HIGH,
            self.tr("公益模型最大并发"),
            self.tr("仅对软件公益模型生效，实际并发取用户线程数与本值的较小者"),
            minimum=1,
            maximum=100,
            parent=self.llmGroup,
        )
        self.public_batch_size_card = SpinBoxSettingCard(
            cfg.public_batch_size,
            FIF.ALIGNMENT,
            self.tr("公益模型最大批量"),
            self.tr("仅对软件公益模型生效，实际批量取用户批量与本值的较小者"),
            minimum=1,
            maximum=100,
            parent=self.llmGroup,
        )
        self.public_extra_cards = [
            self.public_quota_label,
            self.public_daily_limit_card,
            self.public_thread_num_card,
            self.public_batch_size_card,
        ]
        for card in self.public_extra_cards:
            card.setVisible(False)
        self.llm_service_configs[LLMServiceEnum.PUBLIC]["cards"] = (
            self.llm_service_configs[LLMServiceEnum.PUBLIC]["cards"] + self.public_extra_cards
        )

        # 旧日专用通道：一张可折叠卡片（默认折叠，只占一张普通卡片的高度）。
        # 头部标题「自动填入网关地址与 API Key」，右侧是「从本机 DSH 读取」按钮和展开箭头；
        # 点击头部/箭头一次展开说明（API 请求地址 / API Key 从哪拿），再点一次收起。
        # 和其它卡片一样通过 addSettingCard 加入布局（见 __initLayout），不要直接往 group.layout() 塞。
        self.oldDayInfoCard = OldDayChannelInfoCard(self.llmGroup)
        self.oldDayFetchButton = PushButton(self.tr("从本机 DSH 读取"), self.oldDayInfoCard)
        self.oldDayFetchButton.setIcon(FIF.DOWNLOAD)
        self.oldDayFetchButton.setToolTip(
            self.tr("读取 DSH Jet Hub 网关的地址与本机密钥（环境变量或 api-key 文件）并填入上方")
        )
        self.oldDayInfoCard.setActionWidget(self.oldDayFetchButton)
        self.oldDayInfoCard.setVisible(False)
        self.llm_service_configs[LLMServiceEnum.OLD_DAY]["cards"] = (
            self.llm_service_configs[LLMServiceEnum.OLD_DAY]["cards"] + [self.oldDayInfoCard]
        )

        # 创建检查连接卡片
        self.checkLLMConnectionCard = PushSettingCard(
            self.tr("检查连接"),
            FIF.LINK,
            self.tr("检查 LLM 连接"),
            self.tr("点击检查 API 连接是否正常，并获取模型列表"),
            self.llmGroup,
        )

        # 初始化显示状态
        self.__onLLMServiceChanged(self.llmServiceCard.comboBox.currentText())

    def __createASRServiceCards(self):
        """创建 Whisper API 配置卡片"""
        # 转录配置卡片
        self.transcribeModelCard = ComboBoxSettingCard(
            cfg.transcribe_model,
            FIF.MICROPHONE,
            self.tr("转录模型"),
            self.tr("语音转换文字要使用的语音识别服务"),
            texts=[model.value for model in cfg.transcribe_model.validator.options],  # type: ignore
            parent=self.transcribeGroup,
        )
        self.transcribeModelCard.comboBox.setMinimumWidth(150)

        # API Base URL
        self.whisperApiBaseCard = LineEditSettingCard(
            cfg.whisper_api_base,
            FIF.LINK,
            self.tr("Whisper API Base URL"),
            self.tr("输入 Whisper API Base URL"),
            "https://api.openai.com/v1",
            self.transcribeGroup,
        )

        # API Key
        self.whisperApiKeyCard = LineEditSettingCard(
            cfg.whisper_api_key,
            FIF.FINGERPRINT,
            self.tr("Whisper API Key"),
            self.tr("输入 Whisper API Key"),
            "sk-",
            self.transcribeGroup,
        )

        # 模型选择
        self.whisperApiModelCard = EditComboBoxSettingCard(
            cfg.whisper_api_model,
            FIF.ROBOT,  # type: ignore
            self.tr("Whisper 模型"),
            self.tr("选择 Whisper 模型"),
            [
                "whisper-1",
                "whisper-large-v3-turbo",
            ],
            self.transcribeGroup,
        )

        # 测试连接按钮
        self.checkWhisperConnectionCard = PushSettingCard(
            self.tr("测试 Whisper 连接"),
            FIF.CONNECT,
            self.tr("测试 Whisper API 连接"),
            self.tr("点击测试 API 连接是否正常"),
            self.transcribeGroup,
        )

        # 启动转录前是否弹出源语言选择对话框（仅 Whisper 系模型；默认开启，可在本卡片关闭）
        self.askLanguageDialogCard = SwitchSettingCard(
            FIF.LANGUAGE,
            self.tr("转录前询问源语言"),
            self.tr("使用 Whisper 系模型点开始时弹出源语言选择对话框（关闭后不再自动询问）"),
            cfg.ask_language_dialog,
            self.transcribeGroup,
        )

        # 默认隐藏 Whisper API 配置卡片（仅在选择 Whisper API 时显示）
        self.whisperApiBaseCard.setVisible(False)
        self.whisperApiKeyCard.setVisible(False)
        self.whisperApiModelCard.setVisible(False)
        self.checkWhisperConnectionCard.setVisible(False)

    def __createTranslateServiceCards(self):
        """创建翻译服务相关的配置卡片"""
        # 翻译服务选择卡片
        self.translatorServiceCard = ComboBoxSettingCard(
            cfg.translator_service,
            FIF.ROBOT,
            self.tr("翻译服务"),
            self.tr("选择翻译服务"),
            texts=[
                service.value
                for service in cfg.translator_service.validator.options  # type: ignore
            ],
            parent=self.translate_serviceGroup,
        )
        self.translatorServiceCard.comboBox.setMinimumWidth(150)

        # 反思翻译开关
        self.needReflectTranslateCard = SwitchSettingCard(
            FIF.EDIT,
            self.tr("需要反思翻译"),
            self.tr("启用反思翻译可以提高翻译质量，但耗费更多时间和token"),
            cfg.need_reflect_translate,
            self.translate_serviceGroup,
        )

        # DeepLx端点配置
        self.deeplxEndpointCard = LineEditSettingCard(
            cfg.deeplx_endpoint,
            FIF.LINK,
            self.tr("DeepLx 后端"),
            self.tr("输入 DeepLx 的后端地址(开启deeplx翻译时必填)"),
            "https://api.deeplx.org/translate",
            self.translate_serviceGroup,
        )

        # 批处理大小配置
        self.batchSizeCard = RangeSettingCard(
            cfg.batch_size,
            FIF.ALIGNMENT,
            self.tr("批处理大小"),
            self.tr("每批处理字幕的数量，建议为 10 的倍数"),
            parent=self.translate_serviceGroup,
        )

        # 线程数配置
        self.threadNumCard = RangeSettingCard(
            cfg.thread_num,
            FIF.SPEED_HIGH,
            self.tr("线程数"),
            self.tr(
                "请求并行处理的数量，模型服务商允许的情况下建议尽可能大，数值越大速度越快"
            ),
            parent=self.translate_serviceGroup,
        )

        # 添加卡片到翻译服务组
        self.translate_serviceGroup.addSettingCard(self.translatorServiceCard)
        self.translate_serviceGroup.addSettingCard(self.needReflectTranslateCard)
        self.translate_serviceGroup.addSettingCard(self.deeplxEndpointCard)
        self.translate_serviceGroup.addSettingCard(self.batchSizeCard)
        self.translate_serviceGroup.addSettingCard(self.threadNumCard)

        # 初始化显示状态
        self.__onTranslatorServiceChanged(
            self.translatorServiceCard.comboBox.currentText()
        )

    def __initWidget(self):
        self.resize(1000, 800)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # type: ignore
        self.setViewportMargins(0, 80, 0, 20)
        self.setWidget(self.scrollWidget)
        self.setWidgetResizable(True)
        self.setObjectName("settingInterface")

        # 初始化样式表
        self.scrollWidget.setObjectName("scrollWidget")
        self.settingLabel.setObjectName("settingLabel")

        # 初始化转录模型配置卡片的显示状态
        self.__onTranscribeModelChanged(self.transcribeModelCard.comboBox.currentText())

        # 初始化翻译服务配置卡片的显示状态
        self.__onTranslatorServiceChanged(
            self.translatorServiceCard.comboBox.currentText()
        )

        self.setStyleSheet(
            """
            SettingInterface, #scrollWidget {
                background-color: transparent;
            }
            QScrollArea {
                border: none;
                background-color: transparent;
            }
            QLabel#settingLabel {
                font: 33px 'Microsoft YaHei';
                background-color: transparent;
                color: white;
            }
        """
        )

    def __initLayout(self):
        """初始化布局"""
        self.settingLabel.move(36, 30)

        # 添加转录配置卡片
        self.transcribeGroup.addSettingCard(self.transcribeModelCard)
        self.transcribeGroup.addSettingCard(self.askLanguageDialogCard)
        # 添加 Whisper API 配置卡片
        self.transcribeGroup.addSettingCard(self.whisperApiBaseCard)
        self.transcribeGroup.addSettingCard(self.whisperApiKeyCard)
        self.transcribeGroup.addSettingCard(self.whisperApiModelCard)
        self.transcribeGroup.addSettingCard(self.checkWhisperConnectionCard)

        # 添加LLM配置卡片
        self.llmGroup.addSettingCard(self.llmServiceCard)
        # 添加OPENAI官方API链接卡片
        self.llmGroup.addSettingCard(self.openaiOfficialApiCard)
        for config in self.llm_service_configs.values():
            for card in config["cards"]:
                self.llmGroup.addSettingCard(card)
        self.llmGroup.addSettingCard(self.checkLLMConnectionCard)
        self.llmGroup.addSettingCard(self.batchConcurrencyCard)

        # 将所有组添加到布局
        self.expandLayout.setSpacing(28)
        self.expandLayout.setContentsMargins(36, 10, 36, 0)
        self.expandLayout.addWidget(self.transcribeGroup)
        self.expandLayout.addWidget(self.llmGroup)
        self.expandLayout.addWidget(self.translate_serviceGroup)
        self.expandLayout.addWidget(self.translateGroup)
        self.expandLayout.addWidget(self.subtitleGroup)
        self.expandLayout.addWidget(self.saveGroup)
        self.expandLayout.addWidget(self.personalGroup)
        self.expandLayout.addWidget(self.aboutGroup)

    def __connectSignalToSlot(self):
        """连接信号与槽"""
        cfg.appRestartSig.connect(self.__showRestartTooltip)

        # LLM服务切换
        self.llmServiceCard.comboBox.currentTextChanged.connect(
            self.__onLLMServiceChanged
        )

        # 翻译服务切换
        self.translatorServiceCard.comboBox.currentTextChanged.connect(
            self.__onTranslatorServiceChanged
        )

        # 转录模型切换
        self.transcribeModelCard.comboBox.currentTextChanged.connect(
            self.__onTranscribeModelChanged
        )

        # 检查 LLM 连接
        self.checkLLMConnectionCard.clicked.connect(self.checkLLMConnection)
        # 旧日专用通道：从本机 DSH 读取网关地址与密钥
        self.oldDayFetchButton.clicked.connect(self.fillOldDayChannelFromDsh)
        # 旧日专用通道说明折叠/展开后高度变化 → 重排 LLM 组
        self.oldDayInfoCard.expandedChanged.connect(self._on_old_day_info_expanded)
        # 公益模型设置变化时刷新额度/并发展示
        for config_item in (
            cfg.public_daily_limit,
            cfg.public_thread_num,
            cfg.public_batch_size,
            cfg.public_api_base,
        ):
            # 用绑定方法而不是捕获 self 的 lambda：SettingInterface 销毁时 PyQt 会自动断开
            # QObject 绑定方法，否则全局 cfg 信号会调用到已删除的界面对象（崩溃）。
            config_item.valueChanged.connect(self._on_public_setting_changed)
        self._refresh_public_quota_label()
        # r9：Faster Whisper 模型变化 → 刷新「批量处理并发数」提示里的显存估算
        try:
            cfg.faster_whisper_model.valueChanged.connect(self._refresh_batch_concurrency_hint)
            self._refresh_batch_concurrency_hint()
        except Exception:  # noqa: BLE001
            pass

        # 检查 Whisper 连接
        self.checkWhisperConnectionCard.clicked.connect(self.checkWhisperConnection)

        # 保存路径
        self.savePathCard.clicked.connect(self.__onsavePathCardClicked)
        self.cacheCleanupCard.clicked.connect(self._on_cache_cleanup_clicked)

        # 字幕样式修改跳转
        self.subtitleStyleCard.linkButton.clicked.connect(
            lambda: self.window().switchTo(self.window().subtitleStyleInterface)  # type: ignore
        )
        self.subtitleLayoutCard.linkButton.clicked.connect(
            lambda: self.window().switchTo(self.window().subtitleStyleInterface)  # type: ignore
        )

        # 个性化
        self.cacheEnabledCard.checkedChanged.connect(self.__onCacheEnabledChanged)
        self.themeCard.optionChanged.connect(lambda ci: setTheme(cfg.get(ci)))
        self.themeColorCard.colorChanged.connect(setThemeColor)

        # 反馈（r29：弹出两个选项；已登录 GitHub 时直接在软件内填写并提交 issue）
        self.feedbackCard.clicked.connect(self._on_feedback_clicked)
        self.feedbackModeCard.clicked.connect(self._on_change_feedback_mode_clicked)

        # 关于
        self.aboutCard.clicked.connect(self.checkUpdate)

        # 全局 signalBus
        self.transcribeModelCard.comboBox.currentTextChanged.connect(
            signalBus.transcription_model_changed
        )
        self.subtitleCorrectCard.checkedChanged.connect(
            signalBus.subtitle_optimization_changed
        )
        self.subtitleTranslateCard.checkedChanged.connect(
            signalBus.subtitle_translation_changed
        )
        self.subtitleSplitCard.checkedChanged.connect(
            lambda *_: self.translateGroup.adjustSize()
        )
        self.targetLanguageCard.comboBox.currentTextChanged.connect(
            signalBus.target_language_changed
        )
        self.softSubtitleCard.checkedChanged.connect(signalBus.soft_subtitle_changed)
        self.needVideoCard.checkedChanged.connect(signalBus.need_video_changed)
        self.videoQualityCard.comboBox.currentTextChanged.connect(
            signalBus.video_quality_changed
        )

    def __showRestartTooltip(self):
        """显示重启提示"""
        InfoBar.success(
            self.tr("更新成功"),
            self.tr("配置将在重启后生效"),
            duration=INFOBAR_DURATION_SUCCESS,
            parent=self,
        )

    def __onsavePathCardClicked(self):
        """处理保存路径卡片点击事件"""
        folder = QFileDialog.getExistingDirectory(self, self.tr("选择文件夹"), "./")
        if not folder or cfg.get(cfg.work_dir) == folder:
            return
        cfg.set(cfg.work_dir, folder)
        self.savePathCard.setContent(folder)

    def __onCacheEnabledChanged(self, is_enabled: bool):
        """处理缓存开关变化"""
        if is_enabled:
            enable_cache()
            InfoBar.success(
                self.tr("缓存已启用"),
                self.tr("ASR、翻译等操作将优先使用缓存"),
                duration=INFOBAR_DURATION_SUCCESS,
                parent=self,
            )
        else:
            disable_cache()
            InfoBar.warning(
                self.tr("缓存已禁用"),
                self.tr("所有操作将重新生成，不使用缓存（建议开启缓存）"),
                duration=INFOBAR_DURATION_WARNING,
                parent=self,
            )

    # ------------------------------------------------------------------ 缓存统计与清理
    def _cache_busy_state(self) -> tuple:
        """(会占用缓存的运行中任务说明, 是否正在更新)。更新不占用应用缓存，单独标记。"""
        reasons = []
        try:
            host = self.window()
        except Exception:  # noqa: BLE001
            host = None
        if host is not None and host is not self:
            try:
                probe = getattr(host, "_any_processing_running", None)
                if callable(probe) and probe():
                    reasons.append("批量处理/自动批量任务运行中")
            except Exception:  # noqa: BLE001
                pass
            try:
                page = getattr(host, "mediaPipelineInterface", None)
                if page is not None and getattr(page, "_is_running", lambda: False)():
                    reasons.append("网盘流水线任务运行中")
            except Exception:  # noqa: BLE001
                pass
            try:
                home = getattr(host, "homeInterface", None)
                if getattr(home, "_single_job_id", None):
                    reasons.append("单文件处理任务运行中")
                # 单文件流程之外的字幕优化/重译、合成、URL 下载线程也可能在用缓存
                aux_running = False
                for iface_name, thread_names in (
                    ("task_creation_interface", ("video_download_thread",)),
                    ("transcription_interface", ("transcript_thread",)),
                    (
                        "subtitle_optimization_interface",
                        ("subtitle_optimization_thread", "_retranslate_thread", "_summary_thread"),
                    ),
                    ("video_synthesis_interface", ("video_synthesis_thread",)),
                ):
                    iface = getattr(home, iface_name, None)
                    for attr in thread_names:
                        thread = getattr(iface, attr, None)
                        try:
                            if thread is not None and thread.isRunning():
                                aux_running = True
                                break
                        except Exception:  # noqa: BLE001
                            pass
                    if aux_running:
                        break
                if aux_running:
                    reasons.append("字幕/合成/下载任务运行中")
            except Exception:  # noqa: BLE001
                pass

        updating = False
        try:
            from videocaptioner.core.update import updater as U

            updating = bool(U.is_downloading_update() or U.update_helper_pids())
        except Exception:  # noqa: BLE001
            pass
        try:
            from PyQt5.QtWidgets import QApplication

            for widget in QApplication.topLevelWidgets():
                if getattr(widget, "_updated", None) is True or not hasattr(widget, "report_busy"):
                    continue
                try:
                    title = str(widget.windowTitle())
                except Exception:  # noqa: BLE001
                    continue
                if title != "发现新版本":
                    continue
                busy, _detail = widget.report_busy()
                if busy:
                    updating = True
                    break
        except Exception:  # noqa: BLE001
            pass
        return reasons, updating

    def _format_cache_summary(self, report) -> str:
        if not report.items:
            return self.tr("未发现残留缓存")
        parts = []
        for drive, summary in report.drive_summaries().items():
            text = f"{drive} {format_size(summary.total_bytes)}（可清理 {format_size(summary.clearable_bytes)}"
            if summary.protected_bytes:
                text += f"，占用中 {format_size(summary.protected_bytes)}"
            text += "）"
            parts.append(text)
        return " · ".join(parts)

    def _refresh_cache_summary(self) -> None:
        """扫描各盘符缓存并更新「清除缓存」卡片的统计文字（只读）。"""
        card = getattr(self, "cacheCleanupCard", None)
        if card is None:
            return
        try:
            reasons, updating = self._cache_busy_state()
            report = scan_cache(busy_reasons=reasons, updating=updating)
            card.setContent(self._format_cache_summary(report))
        except Exception:  # noqa: BLE001
            logger.exception("统计缓存失败")
            card.setContent(self.tr("统计缓存失败，点右侧按钮可重试"))

    def _refresh_feedback_mode(self) -> None:
        """刷新「反馈方式」一行的状态文字（登录/退出后状态会变）。"""
        card = getattr(self, "feedbackModeCard", None)
        if card is None:
            return
        try:
            from videocaptioner.ui.components.FeedbackDialog import feedback_mode_summary

            card.setContent(feedback_mode_summary())
        except Exception:  # noqa: BLE001
            logger.debug("刷新反馈方式状态失败", exc_info=True)

    def _on_feedback_clicked(self) -> None:
        """「提供反馈」：按记住的方式执行（软件内填写提交 / 直接打开 Issues 网页 / 首次询问）。"""
        try:
            from videocaptioner.ui.components.FeedbackDialog import start_feedback

            start_feedback(self, entry="settings")
        except Exception:  # noqa: BLE001
            logger.exception("打开反馈流程失败")
            try:
                QDesktopServices.openUrl(QUrl(FEEDBACK_URL))  # type: ignore
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._refresh_feedback_mode()

    def _on_change_feedback_mode_clicked(self) -> None:
        """「反馈方式 → 更改」：清掉记住的选择，重新弹出两个选项让用户选。"""
        try:
            from videocaptioner.core import feedback as _fb

            _fb.set_mode(_fb.MODE_ASK)
        except Exception:  # noqa: BLE001
            logger.debug("重置反馈方式失败", exc_info=True)
        self._on_feedback_clicked()

    def showEvent(self, event):  # noqa: N802 - Qt 命名
        super().showEvent(event)
        # 从其它入口（标题栏问号等）改了登录状态后，回到设置页时刷新显示
        try:
            self._refresh_feedback_mode()
        except Exception:  # noqa: BLE001
            pass

    def _on_cache_cleanup_clicked(self) -> None:
        """打开「清除缓存」对话框；关闭后刷新卡片上的统计。"""
        try:
            dlg = CacheCleanupDialog(
                self,
                state_provider=self._cache_busy_state,
                cache_hooks=(close_all_caches, reopen_all_caches),
            )
            dlg.exec()
        except Exception:  # noqa: BLE001
            logger.exception("打开清除缓存对话框失败")
            InfoBar.error(
                title=self.tr("清除缓存"),
                content=self.tr("打开清除缓存窗口失败，请查看日志"),
                duration=INFOBAR_DURATION_ERROR,
                parent=self,
            )
        finally:
            self._refresh_cache_summary()

    def checkLLMConnection(self):
        """检查 LLM 连接"""
        # 保存当前滚动位置
        scroll_position = self.verticalScrollBar().value()

        # 获取当前选中的服务
        current_service = LLMServiceEnum(self.llmServiceCard.comboBox.currentText())

        # 公益模型：检查连接前先做本地每日额度预检（不消耗额度）
        if current_service == LLMServiceEnum.PUBLIC:
            limit = int(cfg.public_daily_limit.value)
            if default_usage_store().remaining(limit) == 0:
                InfoBar.warning(
                    self.tr("公益模型额度已用完"),
                    self.tr(f"今日 {limit} 次任务额度已用完，请明天再试或配置自己的 API"),
                    duration=INFOBAR_DURATION_WARNING,
                    parent=self,
                )
                return

        # 获取服务配置
        service_config = self.llm_service_configs.get(current_service)
        if not service_config:
            return

        # 旧日专用通道：API Key 留空时自动从本机 DSH 读取（环境变量 / $DSH_HOME/openai-gateway/api-key）
        if current_service == LLMServiceEnum.OLD_DAY and not service_config["api_key"].lineEdit.text().strip():
            local_key = read_dsh_gateway_key()
            if local_key:
                cfg.set(cfg.old_day_api_key, local_key)
                InfoBar.info(
                    self.tr("已从本机 DSH 读取网关密钥"),
                    self.tr("API Key 已自动填入，正在检查连接…"),
                    duration=INFOBAR_DURATION_SUCCESS,
                    parent=self,
                )
            else:
                InfoBar.warning(
                    self.tr("旧日专用通道还没有 API Key"),
                    self.tr(
                        "请打开 DSH → Jet Hub →「网关」弹窗，点「复制密钥」后粘贴到上方 API Key；"
                        "或点「从本机 DSH 读取」。"
                    ),
                    duration=INFOBAR_DURATION_WARNING,
                    parent=self,
                )
                return

        api_base = (
            service_config["api_base"].lineEdit.text()
            if service_config["api_base"]
            else ""
        )
        api_key = (
            service_config["api_key"].lineEdit.text()
            if service_config["api_key"]
            else ""
        )
        model = (
            service_config["model"].comboBox.currentText()
            if service_config["model"]
            else ""
        )

        # 禁用检查按钮，显示加载状态
        self.checkLLMConnectionCard.button.setEnabled(False)
        self.checkLLMConnectionCard.button.setText(self.tr("正在检查..."))

        # 立即恢复滚动位置（防止按钮状态改变导致的自动滚动）
        self.verticalScrollBar().setValue(scroll_position)

        # 创建并启动线程
        self.connection_thread = LLMConnectionThread(api_base, api_key, model)
        self.connection_thread.finished.connect(self.onConnectionCheckFinished)
        self.connection_thread.error.connect(self.onConnectionCheckError)
        self.connection_thread.start()

    def fillOldDayChannelFromDsh(self):
        """旧日专用通道：从本机 DSH 读取 Jet Hub 网关的实际地址与 API Key 并填入配置。"""
        base_url = resolve_dsh_gateway_base_url()
        local_key = read_dsh_gateway_key()
        cfg.set(cfg.old_day_api_base, base_url)
        if local_key:
            cfg.set(cfg.old_day_api_key, local_key)
            InfoBar.success(
                self.tr("已读取本机 DSH 网关配置"),
                self.tr(f"Base URL：{base_url}；API Key 已填入（{len(local_key)} 位）。请点「检查连接」验证并拉取模型列表。"),
                duration=INFOBAR_DURATION_SUCCESS,
                parent=self,
            )
        else:
            InfoBar.warning(
                self.tr("没读到本机 DSH 网关密钥"),
                self.tr(
                    "请确认 DSH 正在运行、Jet Hub 的「启用本机网关」已打开；"
                    "也可在 DSH → Jet Hub →「网关」弹窗点「复制密钥」后手动粘贴到上方 API Key。"
                ),
                duration=INFOBAR_DURATION_WARNING,
                parent=self,
            )

    def onConnectionCheckError(self, message):
        """处理连接检查错误事件"""
        self.checkLLMConnectionCard.button.setEnabled(True)
        self.checkLLMConnectionCard.button.setText(self.tr("检查连接"))
        InfoBar.error(
            self.tr("LLM 连接测试错误"),
            message,
            duration=INFOBAR_DURATION_ERROR,
            parent=self,
        )

    def onConnectionCheckFinished(self, is_success, message, models):
        """处理连接检查完成事件"""
        self.checkLLMConnectionCard.button.setEnabled(True)
        self.checkLLMConnectionCard.button.setText(self.tr("检查连接"))

        # 获取当前服务
        current_service = LLMServiceEnum(self.llmServiceCard.comboBox.currentText())

        if models:
            # 更新当前服务的模型列表
            service_config = self.llm_service_configs.get(current_service)
            if service_config and service_config["model"]:
                temp = service_config["model"].comboBox.currentText()
                service_config["model"].setItems(models)
                service_config["model"].comboBox.setCurrentText(temp)
                # r7：把拉到的模型列表按提供商持久化，下次启动/重启后分类与搜索仍有完整候选
                try:
                    from videocaptioner.core.llm.model_catalog import save_model_list

                    save_model_list(current_service.value, models)
                except Exception:  # noqa: BLE001
                    pass

            InfoBar.success(
                self.tr("获取模型列表成功:"),
                self.tr("一共") + str(len(models)) + self.tr("个模型"),
                duration=INFOBAR_DURATION_SUCCESS,
                parent=self,
            )
        if not is_success:
            InfoBar.error(
                self.tr("LLM 连接测试错误"),
                message,
                duration=INFOBAR_DURATION_ERROR,
                parent=self,
            )
        else:
            InfoBar.success(
                self.tr("LLM 连接测试成功"),
                message,
                duration=INFOBAR_DURATION_SUCCESS,
                parent=self,
            )

    def checkUpdate(self):
        """r7：真正的自动更新。

        后台请求 GitHub 最新 release → 有新版弹出 UpdateDialog（下载安装包、校验；r19：注册后台
        安装等待器后退出当前进程，由等待器静默安装并重启）；已是最新/失败给出提示。失败时仍提供
        Releases 页面链接。
        """
        if getattr(self, "_update_checking", False):
            return
        self._update_checking = True
        try:
            self.aboutCard.button.setText(self.tr("正在检查更新…"))
            self.aboutCard.button.setEnabled(False)
        except Exception:  # noqa: BLE001
            pass
        self._update_thread = UpdateCheckThread(VERSION, self)
        self._update_thread.done.connect(self._on_update_check_done)
        self._update_thread.start()

    def _on_update_check_done(self, info, message):
        self._update_checking = False
        try:
            self.aboutCard.button.setText(self.tr("检查更新"))
            self.aboutCard.button.setEnabled(True)
        except Exception:  # noqa: BLE001
            pass
        if info is not None:
            from videocaptioner.ui.components.UpdateDialog import UpdateDialog

            source_mode = False
            try:
                from videocaptioner.core.update import updater

                source_mode = updater.is_source_checkout() and not getattr(
                    __import__("sys"), "frozen", False
                )
            except Exception:  # noqa: BLE001
                source_mode = False
            # r19：更新成功后让主窗口真正退出（停任务 → 写正常退出标记 → 关托盘/窗口 → quit），
            # 后台安装等待器/便携解压助手随后完成覆盖并重启；源码更新不需要退出。
            window = self.window()
            exit_cb = getattr(window, "request_exit_for_update", None)
            # r25：与启动检查（MainWindow._show_update_dialog）走同一个入口 —— 设置页这条路径以前直接调
            # UpdateDialog.show_for，没传 busy_probe/hint，导致「有任务在跑时更新」的提示/关闭前确认只在启动检查
            # 那条路生效。主窗口在时一律委托给它；没有主窗口（独立嵌入/测试）时才退回直接弹框并手动带上探测。
            show_dialog = getattr(window, "_show_update_dialog", None)
            if callable(show_dialog):
                updated = show_dialog(info)
            else:
                probe = getattr(window, "update_busy_state", None)
                hint = ""
                if callable(probe):
                    try:
                        _, hint = probe()
                    except Exception:  # noqa: BLE001
                        hint = ""
                updated = UpdateDialog.show_for(
                    info,
                    parent=window,
                    source_mode=source_mode,
                    exit_callback=exit_cb if callable(exit_cb) else None,
                    busy_probe=probe if callable(probe) else None,
                    hint=hint,
                )
            if updated:
                if source_mode:
                    InfoBar.success(
                        self.tr("源码已更新"),
                        self.tr("已拉取最新 master，重启应用后生效。"),
                        duration=INFOBAR_DURATION_SUCCESS,
                        parent=self,
                    )
                # 安装版/便携版：程序正在退出并由后台等待器安装，这里不再弹看不到的 InfoBar；
                # 若退出回调缺失（独立嵌入设置页的场景）则给出提示。
                elif not callable(exit_cb):
                    InfoBar.success(
                        self.tr("更新包已就绪"),
                        self.tr("后台安装助手会等待本程序退出后再安装并重启；请退出本程序以完成更新。"),
                        duration=INFOBAR_DURATION_SUCCESS,
                        parent=self,
                    )
            return

        # 已是最新 / 失败
        text = message or ""
        if text.startswith("已是最新"):
            InfoBar.success(
                self.tr("检查更新"),
                self.tr(f"当前版本 {VERSION} {text}"),
                duration=INFOBAR_DURATION_SUCCESS,
                parent=self,
            )
        else:
            # 失败/无可用安装包时给出 Releases 页面（fork 仓库）作为手动下载回退
            InfoBar.warning(
                self.tr("检查更新"),
                self.tr(f"{text}（可到 {RELEASE_URL} 手动下载）"),
                duration=INFOBAR_DURATION_WARNING,
                parent=self,
            )

    def __onLLMServiceChanged(self, service):
        """处理LLM服务切换事件"""
        current_service = LLMServiceEnum(service)

        # 切到别的提供商时把旧日专用通道的说明折叠回去（下次选中时仍从折叠态开始）
        if current_service != LLMServiceEnum.OLD_DAY and self.oldDayInfoCard.is_expanded:
            self.oldDayInfoCard.blockSignals(True)
            self.oldDayInfoCard.collapse()
            self.oldDayInfoCard.blockSignals(False)

        # 隐藏所有卡片
        for config in self.llm_service_configs.values():
            for card in config["cards"]:
                card.setVisible(False)

        # 隐藏OPENAI官方API链接卡片
        self.openaiOfficialApiCard.setVisible(False)

        # 显示选中服务的卡片
        if current_service in self.llm_service_configs:
            for card in self.llm_service_configs[current_service]["cards"]:
                card.setVisible(True)

            # 为OLLAMA和LM_STUDIO设置默认API Key
            service_config = self.llm_service_configs[current_service]
            if current_service == LLMServiceEnum.OLLAMA and service_config["api_key"]:
                # 如果API Key为空，设置默认值"ollama"
                if not service_config["api_key"].lineEdit.text():
                    service_config["api_key"].lineEdit.setText("ollama")
            if (
                current_service == LLMServiceEnum.LM_STUDIO
                and service_config["api_key"]
            ):
                # 如果API Key为空，设置默认值 "lm-studio"
                if not service_config["api_key"].lineEdit.text():
                    service_config["api_key"].lineEdit.setText("lm-studio")

            # 不再显示上游作者的第三方付费推广卡（api.videocaptioner.cn）；任何提供商下都保持隐藏。
            if current_service == LLMServiceEnum.PUBLIC:
                self._refresh_public_quota_label()

        # 更新布局
        # ExpandLayout 只在 setGeometry 时重排卡片：新加入/重新显示的服务卡片（尤其带自定义高度的
        # 说明卡片）需要让 cardLayout 重新走一次布局，否则它们的几何位置停留在旧值，会和相邻卡片重叠。
        # 这里只调 adjustSize() 不够（宽度未变时 setGeometry 是 no-op），需要显式 activate()。
        self.llmGroup.adjustSize()
        self.llmGroup.cardLayout.activate()
        self.expandLayout.update()

    def _on_old_day_info_expanded(self, _expanded: bool):
        """旧日专用通道说明卡片展开/收起或宽度变化导致高度改变后，重排 LLM 组卡片。"""
        self._relayout_llm_group()

    def _relayout_llm_group(self):
        """让 llmGroup 的 ExpandLayout 按当前可见卡片和高度重新摆放，并同步外层滚动区。"""
        try:
            self.llmGroup.adjustSize()
            self.llmGroup.cardLayout.activate()
            self.expandLayout.update()
        except Exception:
            pass

    def _on_public_setting_changed(self, *_):
        """公益模型相关配置变化时刷新说明标签。"""
        self._refresh_public_quota_label()

    def _refresh_public_quota_label(self):
        """Update the PUBLIC quota summary shown above its settings."""
        if not self._qt_object_alive(self) or not self._qt_object_alive(self.public_quota_label):
            return
        try:
            limit = int(cfg.public_daily_limit.value)
            store = default_usage_store()
            if limit <= 0:
                text = self.tr("软件公益模型：每日额度不限（0 = 不限）")
            else:
                remaining = store.remaining(limit) or 0
                used = store.used_today()
                text = self.tr(
                    f"软件公益模型：今日剩余 {remaining} / {limit} 次任务（已用 {used} 次，按自然日重置）"
                )
            if not is_default_public_endpoint(str(cfg.public_api_base.value)):
                text += self.tr("（已自定义端点，不占用公益额度）")
            if self._qt_object_alive(self.public_quota_label):
                self.public_quota_label.setText(text)
        except Exception:
            if self._qt_object_alive(self.public_quota_label):
                self.public_quota_label.setText("")

    @staticmethod
    def _qt_object_alive(obj) -> bool:
        """Return False once the underlying C++ QObject has been deleted."""
        try:
            from PyQt5 import sip

            return not sip.isdeleted(obj)
        except Exception:
            return True

    def __onTranslatorServiceChanged(self, service):
        openai_cards = [
            self.needReflectTranslateCard,
            self.batchSizeCard,
        ]
        deeplx_cards = [self.deeplxEndpointCard]

        all_cards = openai_cards + deeplx_cards
        for card in all_cards:
            card.setVisible(False)

        # 根据选择的服务显示相应的配置卡片
        if service in [TranslatorServiceEnum.DEEPLX.value]:
            for card in deeplx_cards:
                card.setVisible(True)
        elif service in [TranslatorServiceEnum.OPENAI.value]:
            for card in openai_cards:
                card.setVisible(True)

        # 更新布局
        self.translate_serviceGroup.adjustSize()
        self.expandLayout.update()

    # ---------------- r9：批量并发提示按所选 Faster Whisper 模型动态显示显存 ----------------

    def _batch_concurrency_hint(self) -> str:
        """当前提示语：每个本地 Faster Whisper CUDA 任务约占用 XGB 显存(<模型>)。"""
        try:
            from videocaptioner.core.asr.vram_estimate import batch_concurrency_hint

            return self.tr(batch_concurrency_hint(cfg.faster_whisper_model.value))
        except Exception:  # noqa: BLE001
            try:
                from videocaptioner.core.asr.vram_estimate import batch_concurrency_hint

                return self.tr(batch_concurrency_hint("large-v3"))
            except Exception:  # noqa: BLE001
                return self.tr("批量处理页同时运行的任务数")

    def _refresh_batch_concurrency_hint(self, *_args):
        """Faster Whisper 模型切换后刷新「批量处理并发数」卡片提示（显存估算 + 括号里的模型名）。"""
        card = getattr(self, "batchConcurrencyCard", None)
        if card is None:
            return
        try:
            card.setContent(self._batch_concurrency_hint())
        except Exception:  # noqa: BLE001
            pass

    def __onTranscribeModelChanged(self, model_name):
        """处理转录模型切换事件"""
        # Whisper API 配置卡片
        whisper_api_cards = [
            self.whisperApiBaseCard,
            self.whisperApiKeyCard,
            self.whisperApiModelCard,
            self.checkWhisperConnectionCard,
        ]

        # 根据选择的模型显示/隐藏 Whisper API 配置
        is_whisper_api = model_name == TranscribeModelEnum.WHISPER_API.value
        for card in whisper_api_cards:
            card.setVisible(is_whisper_api)

        # 更新布局
        self.transcribeGroup.adjustSize()
        self.expandLayout.update()

    def checkWhisperConnection(self):
        """检查 Whisper API 连接"""
        # 保存当前滚动位置
        scroll_position = self.verticalScrollBar().value()

        # 获取配置
        base_url = self.whisperApiBaseCard.lineEdit.text().strip()
        api_key = self.whisperApiKeyCard.lineEdit.text().strip()
        model = self.whisperApiModelCard.comboBox.currentText().strip()

        # 验证必填字段
        if not base_url:
            InfoBar.warning(
                self.tr("配置不完整"),
                self.tr("请输入 Whisper API Base URL"),
                duration=INFOBAR_DURATION_ERROR,
                parent=self,
            )
            return

        if not api_key:
            InfoBar.warning(
                self.tr("配置不完整"),
                self.tr("请输入 Whisper API Key"),
                duration=INFOBAR_DURATION_ERROR,
                parent=self,
            )
            return

        if not model:
            InfoBar.warning(
                self.tr("配置不完整"),
                self.tr("请输入 Whisper 模型名称"),
                duration=INFOBAR_DURATION_ERROR,
                parent=self,
            )
            return

        # 禁用按钮，显示加载状态
        self.checkWhisperConnectionCard.button.setEnabled(False)
        self.checkWhisperConnectionCard.button.setText(self.tr("正在测试..."))

        # 立即恢复滚动位置（防止按钮状态改变导致的自动滚动）
        self.verticalScrollBar().setValue(scroll_position)

        # 创建并启动测试线程
        self.whisper_connection_thread = WhisperConnectionThread(
            base_url, api_key, model
        )
        self.whisper_connection_thread.finished.connect(
            self.onWhisperConnectionCheckFinished
        )
        self.whisper_connection_thread.error.connect(self.onWhisperConnectionCheckError)
        self.whisper_connection_thread.start()

    def onWhisperConnectionCheckFinished(self, success, result):
        """处理 Whisper 连接检查完成事件"""
        # 恢复按钮状态
        self.checkWhisperConnectionCard.button.setEnabled(True)
        self.checkWhisperConnectionCard.button.setText(self.tr("测试 Whisper 连接"))

        if success:
            InfoBar.success(
                self.tr("连接成功"),
                self.tr("Whisper API 连接成功！\n转录结果:") + result,
                duration=INFOBAR_DURATION_SUCCESS,
                parent=self,
            )
        else:
            InfoBar.error(
                self.tr("连接失败"),
                self.tr(f"Whisper API 连接失败！\n{result}"),
                duration=INFOBAR_DURATION_ERROR,
                parent=self,
            )

    def onWhisperConnectionCheckError(self, message):
        """处理 Whisper 连接检查错误事件"""
        # 恢复按钮状态
        self.checkWhisperConnectionCard.button.setEnabled(True)
        self.checkWhisperConnectionCard.button.setText(self.tr("测试 Whisper 连接"))

        InfoBar.error(
            self.tr("测试错误"),
            message,
            duration=INFOBAR_DURATION_ERROR,
            parent=self,
        )


class WhisperConnectionThread(QThread):
    """Whisper API 连接测试线程"""

    finished = pyqtSignal(bool, str)
    error = pyqtSignal(str)

    def __init__(self, base_url, api_key, model):
        super().__init__()
        self.base_url = base_url
        self.api_key = api_key
        self.model = model

    def run(self):
        """执行连接测试"""
        try:
            success, result = check_whisper_connection(
                self.base_url, self.api_key, self.model
            )
            self.finished.emit(success, result)
        except Exception as e:
            self.error.emit(str(e))


class LLMConnectionThread(QThread):
    finished = pyqtSignal(bool, str, list)
    error = pyqtSignal(str)

    def __init__(self, api_base, api_key, model):
        super().__init__()
        self.api_base = api_base
        self.api_key = api_key
        self.model = model

    def run(self):
        """检查 LLM 连接并获取模型列表"""
        try:
            is_success, message = check_llm_connection(
                self.api_base, self.api_key, self.model
            )
            models = get_available_models(self.api_base, self.api_key)
            self.finished.emit(is_success, message, models)
        except Exception as e:
            self.error.emit(str(e))

class UpdateCheckThread(QThread):
    """r7：后台请求 GitHub 最新 release（不阻塞设置界面）。"""

    done = pyqtSignal(object, str)

    def __init__(self, current_version, parent=None):
        super().__init__(parent)
        self.current_version = current_version

    def run(self):
        info, message = None, ""
        try:
            from videocaptioner.core.update import updater

            info, message = updater.fetch_latest_update(self.current_version)
        except Exception as e:  # noqa: BLE001
            info, message = None, f"检查更新失败：{e}"
        self.done.emit(info, message or "")
