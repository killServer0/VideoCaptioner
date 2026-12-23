# 决策记录：基于 1.4.2 的单 EXE 发行 + 恢复 1.3.3 PUBLIC 模型

> 记录方式：每轮确定一条就追加「结论 + 理由」；未决问题单独列在文末。由 dsh 维护，2026-12-23 起。

## 已确认的结论

1. **目标**：保留 1.4.2 的更新，交付「只用一个 EXE 就能启动整个 GUI」的 Windows 版本，并在此基础恢复 1.3.3 的「软件公益模型（PUBLIC）」使其真正可用。
   - 理由：用户 2026-12-23 明确的目标。
2. **协作边界**：只向 `killServer0` 名下的仓库提交 PR 并负责合并到其主线；不向最上游 `WEIFENG2333/VideoCaptioner` 提 PR 或做任何写操作，上游由用户的另一账号手动负责。
   - 理由：用户明确指示，已写入 `~/.dsh/AGENTS.md` 规则四。
3. **拷打强度**：4 = 深挖（主动寻找风险、遗漏和边界情况）。
   - 理由：用户选择；核心风险（第三方 PUBLIC 端点、单 EXE 形态约束）都属于前提是否成立的问题。
4. **决策记录**：启用，持续记录在本文。
   - 理由：用户选择；单 EXE 与 PUBLIC 恢复都有大量取舍，落盘避免前后矛盾。

## 已查实的事实（不是决定，供设计时引用）

- 上游 Release 中最后一个带 exe 的是 **v1.3.3**（2025-03-02，`VideoCaptioner-Setup-win64-v1.x.x.exe`）。v1.4.1 / v1.4.2 只有 `whl` + `tar.gz`。v1.4.2 的发布说明为自动生成，不含安装包；`ffmpeg-bin` 只是运行依赖。
- fork 的 `master`（`8aced13`，2026-12-23）在 v1.4.2 之后已包含 `#1129` 桌面打包（`VideoCaptioner.spec`、`scripts/build_desktop.py`、`scripts/smoke_desktop.py`、`.github/workflows/build-desktop.yml`）和 `#1130` Edge TTS 成为默认配音，以及本 fork 的 PR #1。当前打包形态是 PyInstaller **onedir**（`exclude_binaries=True` + `COLLECT`，`console=True`），产物是 zip 目录包，并非单文件 EXE。
- v1.3.3 的 `PUBLIC = "软件公益模型"` 实现：
  - `app/common/config.py`：`public_model="gpt-4o-mini"`、`public_api_key="please-do-not-use-for-personal-purposes"`、`public_api_base="https://ddg.bkfeng.top/v1"`；`llm_service` 默认值就是 `LLMServiceEnum.PUBLIC`。
  - 设置页：PUBLIC 不创建 API Key / Base URL / 模型卡片（只有下拉项）；任务创建页选中 PUBLIC 时右下角弹出警告「为确保字幕修正的准确性，建议到设置中配置自己的API」。
  - `app/core/task_factory.py`：把 `public_*` 三项原样放入 `SubtitleConfig(base_url, api_key, llm_model)`，与其他 OpenAI 兼容服务一样走 LLM 优化/翻译/断句。
  - `app/thread/subtitle_thread.py`：`MAX_DAILY_LLM_CALLS = 30`；`base_url == "https://ddg.bkfeng.top/v1"` 时先查 `service_manager.check_service_available("llm", 30)`，并把 `thread_num` 固定为 5、`batch_size` 固定为 10。
  - **v1.3.3 的 LLM 配额递增不可达（疑似 bug）**：`increment_usage("llm", ...)` 位于公益分支 `return` 之后的普通分支内；照搬旧逻辑会导致 30 次/天的检查读到的计数可能从不增长。
  - 另外 v1.3.3 对 `BIJIAN` / `JIANYING` 两个「公益 ASR」有 `MAX_DAILY_ASR_CALLS = 40` 的检查与递增（`app/thread/transcript_thread.py`），与 PUBLIC 无关但也一并消失。
- 本机探测 `https://ddg.bkfeng.top/v1`（`/v1/models`、`/v1/chat/completions`）时 TLS 握手失败（`schannel ... SSL/TLS connection failed`），**无法据此判定该端点当前是否存活/可用**。
- v1.4.2 删除了整个 `app/core/storage`（SQLAlchemy + SQLite：`LLMCache`、`TranslationCache`、`UsageStatistics`、`ASRCache`、`DailyServiceUsage`）与 `sqlalchemy`/`retry` 依赖，改用 `diskcache`（`core/utils/cache.py`）和 GUI 的全局 `cache_enabled` 开关。旧配额机制依赖的本地用量统计已不存在。
- 除 PUBLIC 外，1.3.3 → 1.4.2 的界面/功能删减见 `docs/decisions-single-exe-public-llm.md` 下一节「已查实的删减清单」。

## 已查实的删减清单（1.3.3 → 1.4.2，除 PUBLIC 外）

### 界面上消失或降级

| 编号 | 1.3.3 存在 | 1.4.2 现状 | 性质 |
|---|---|---|---|
| U1 | 字幕设置对话框的「字幕分割类型」下拉（`语义分段` / `句子分段`，默认 `句子分段`） | 下拉与 `SplitTypeEnum`、`split_type` 配置全部删除；`split_by_llm` 硬编码 `split/sentence`；`split/semantic.md` 仍在树里但运行时代码无引用 | 选项丢失；语义分段实际不可用 |
| U2 | 字幕设置对话框的「去除末尾标点符号」开关（`needs_remove_punctuation`，默认开） | 开关、枚举、`SubtitleConfig.need_remove_punctuation` 全删；`subtitle_thread` 优化后与翻译后都无条件 `remove_punctuation()` | 开关丢失，行为变为不可关闭 |
| U3 | 任务创建页对 FasterWhisper / WhisperCpp / WhisperAPI 点击开始时弹出「语言设置」对话框（源语言，默认英语） | `task_creation_interface` / `transcription_interface` 的调用删除；`LanguageSettingDialog.py` 文件仍在但全仓库无引用；默认源语言改为 `自动检测`（`TranscribeLanguageEnum.AUTO`） | 启动前选择语言步骤消失；默认值改变 |
| U4 | LLM 提供商列表含「软件公益模型」，默认选它；选中时任务页弹警告条 | 枚举、配置、默认值、警告条全删；默认变为 `OPENAI`（"OpenAI 兼容"） | 与 PUBLIC 直接相关 |
| U5 | 中文界面字幕页工具栏按钮「文稿提示」 | 代码的 `self.tr("文稿提示")` 改为 `self.tr("Prompt")`，而翻译表里没有 `Prompt` 条目（中文翻译仍是旧的 `文稿提示`），中文界面显示英文 `Prompt` | 翻译字符串丢失（按钮功能仍在） |
| — | v1.3.3 10 个 view 页 + `view.md` | 1.4.2 12 个 view 页（新增 `llm_logs_interface.py`）；`ui/components` 未少文件；未发现其它整页/整按钮消失 | 其余视图保留并增强 |

### 功能 / 模块 / 发行物删减

| 编号 | 内容 | 说明 |
|---|---|---|
| F1 | `app/core/storage`（5 文件，SQLAlchemy+SQLite 缓存与用量统计） | 整体删除；被 `diskcache` 的 LLM/ASR/翻译/TTS 缓存与全局 `cache_enabled` 开关替代；`use_asr_cache` 配置项消失 |
| F2 | 公益配额机制 | LLM `MAX_DAILY_LLM_CALLS=30`（仅 PUBLIC 分支检查，强制 `thread_num=5`、`batch_size=10`；递增不可达）与公益 ASR `MAX_DAILY_ASR_CALLS=40`（BIJIAN/JIANYING 检查并递增）全部删除 |
| F3 | Web / Docker 版本 | `Dockerfile`、`streamlit_app.py`、`streamlit_app/requirements.txt`、`.github/workflows/docker-image.yml`、`docker-publish.yml` 全部删除；1.3.3 的 Streamlit Web UI 与 Docker 分发不再存在 |
| F4 | 视频摘要/术语提取模块 | `app/core/subtitle_processor/summarization.py`（`SubtitleSummarizer`、`SUMMARIZER_PROMPT`）删除；但 v1.3.3 只在 `subtitle_thread.py` import 从未调用，且无 UI 入口 → 删除的是死代码；`analysis/video.md` 在 1.4.2 仍存在但无引用 |
| F5 | 快手 ASR `app/core/bk_asr/kuaishou.py`（`KuaiShouASR`） | v1.3.3 的枚举和映射里已注释掉、从未启用 → 死代码删除 |
| F6 | 旧内置样式预设 | `resource/subtitle_style` 4 个 `.txt`（`default` 绿字 `#65ff5a`、`毕导科普风`、`番剧可爱风`、`竖屏`）换成 4 个 JSON（`ass-default` 白字黑边、`ass-anime` 暖白字橙边 `#f58709`、`ass-vertical` 保留绿字竖屏、`rounded-default`）；`毕导科普风` 不再内置，`default` 由绿字改为白字，`番剧可爱风` 对应 `anime` |
| F7 | 旧工具/提示词散件 | `prompt.py`、`subtitle_preview.py`、`ass_auto_wrap.py`、`get_subtitle_style.py`、`optimize_subtitles.py`、`json_repair.py`、`test_opanai.py` 等被新模块/新 Markdown 提示词取代；根目录 `main.py`、`requirements.txt` 被 `videocaptioner/` 包与 `pyproject.toml`/`uv.lock` 取代 |
| F8 | 旧多语言文档 | `docs/README_EN.md`、`README_JA.md`、`README_TW.md`、`get_cookies.md`、`llm_config.md`、`test.md` 删除，改为 VitePress 文档站（仅工程/文档变化） |

**看似删除、实际保留/升级**：文稿提示功能（按钮标签退化仅 U5）、字幕样式编辑器与其预览、批量处理、软/硬字幕、合成、多音轨、LLM/翻译服务（除 PUBLIC）等均在 1.4.2 保留或增强；OpenAI 等服务新增「OpenAI 兼容」、Base URL 可编辑、Whisper API 测试、视频质量、缓存开关、请求日志页、配音/TTS、圆角字幕、CLI、测试与 CI。

## 待定问题（待用户回答）

- **Q1 基线口径**：基于 fork `master`（`8aced13`，含 v1.4.2 及之后少量提交与现成 PyInstaller 配方）还是严格 v1.4.2 tag？
- **Q2 单 EXE 形态**：便携单文件（onefile，双击即启）还是像 1.3.3 的安装器 Setup.exe？还是两者都要？
- **Q3 除 PUBLIC 外的恢复范围**：U1 语义分段、U2 去除末尾标点开关、U3 启动前语言对话框、F6 旧内置样式预设、F3 Streamlit/Docker 是否要恢复？各自优先级？
- **Q4 PUBLIC 后端来源**：继续用 v1.3.3 硬编码的 `https://ddg.bkfeng.top/v1` + 公共 key + `gpt-4o-mini`，还是做成默认值可覆盖/自托管兼容端点？
- **Q5 PUBLIC 的配额语义**：保留 30 次/天 + 5 线程 + 批量 10（并修复递增不可达的 bug），还是不限/用户自定？额度是否要防多开/重装绕过？

### 第一轮答案（2026-12-23，用户已确认）

5. **Q1 基线 = A（fork `master` `8aced13`）**：以 fork 当前主线为起点（代码等价 v1.4.2，且已带 `#1129` PyInstaller 配方、smoke test、`#1130` Edge TTS 默认、本 fork PR #1）。
   - 理由：用户选 A；少造轮子，后续只改打包形态与恢复 PUBLIC，不把 `#1130` 单独剥离。
6. **Q2 形态 = B（安装器 Setup.exe，沿用 1.3.3 的方式）**：下载一个 `Setup.exe` 安装，安装后启动主程序；应用本体仍是 onedir，启动快、体积正常。不做 onefile 便携版。
   - 理由：用户选 B；更贴近 1.3.3 的真实形态（安装器是单个 exe，安装后多文件）。
7. **Q3 PUBLIC 后端 = B（默认用作者原端点，但允许覆盖）**：默认值沿用 v1.3.3 的 base/key/model，同时允许通过配置覆盖。
   - 理由：用户选 B；恢复原语义但不绑死。**验证源仍未落实**（见待定）。
8. **Q4 配额 = C（可配置起步）**：`llm.public_daily_limit` 默认 30、0 表示不限；并发/批量可调。
   - 理由：用户选 C；默认延续 30 次/天，可关闭可调整。
9. **Q5 恢复范围 = 除「不建议恢复」外的全部恢复**：即恢复 U1（语义/句子分段下拉）、U2（去除末尾标点开关）、U3（启动前语言对话框）、U4（PUBLIC）、U5（`Prompt` 中文翻译修复）、F6（旧内置样式预设）。**不恢复** F3（Streamlit/Docker Web）与 F1（SQLAlchemy 旧存储架构）。
   - 理由：用户指示。**范围边界待确认**：F4 摘要模块、F5 快手 ASR、F7 旧工具散件、F8 旧多语言文档 在我上一轮分别被判为"死代码/被取代/纯文档"，没有明确写进"不建议恢复"的两个；是否真的要把死代码也搬回来需要用户明示（见第二轮）。

### 第一轮后新查实的事实

- fork `master` 已有 `docs/guide/desktop-release.md`（说明发布的是 onedir zip，需解压运行，不是安装器）；`scripts/build_desktop.py` 支持 Windows/macOS，Windows 产物是 `artifacts/VideoCaptioner-<ver>-win-x64.zip`。
- `v1.3.3` 仓库快照里**没有** Inno Setup 脚本或 PyInstaller 配方（没有 `.iss`/`.spec`/安装器源码），`Setup-win64-v1.3.3.exe` 是作者本地或外部流程打出来的。因此安装器需要新写（Inno Setup 6 或 NSIS；本机两者都未安装、`7z`/`upx` 也不在 PATH）。
- 官方 `ffmpeg-bin` release 的 `ffmpeg-windows-x64.zip` 为 140.0 MB，用作安装器内置 ffmpeg/ffprobe 的来源；`scripts/build_desktop.py` 的 `prepare_ffmpeg()` 当前从 `static-ffmpeg` PyPI 包拉取。
- v1.3.3 的 `transcribe_language` 默认值是 `ENGLISH`；v1.4.2 默认值是 `AUTO`（自动检测）。恢复启动前语言对话框时需要单独定默认值。
- v1.4.2 `resource/subtitle_style` 的 `ass-default.json` 是白字黑边；1.3.3 的 `default.txt` 是绿字 `#65ff5a`。旧预设有名字冲突（`default`）与缺失（`毕导科普风`、`番剧可爱风`）。

### 第二轮答案（2026-12-23，用户已确认）

10. **Q1 死代码边界 = C（A + 额外只恢复 F4 摘要模块）**：恢复用户可感知的 6 项（U1–U5、F6），另把 `summarization.py`（`SubtitleSummarizer`）能力接回来，但**不**搬回 F5 快手 ASR、F7 旧工具散件、F8 旧多语言文档。摘要怎么接进界面/流程见第三轮追问。
    - 理由：用户选 C；摘要作为可选能力保留，其余死代码/重复实现不恢复。
11. **Q2 PUBLIC 可覆盖点 = A（设置页显示完整卡片）**：选中 PUBLIC 时与其他服务一样显示 Base URL、API Key、模型三张卡片，默认填 1.3.3 的值，可改、可点「检查连接」。
    - 理由：用户选 A；用户看得见、改得了、测得了。旧的公共 key 本来就随包分发，不是秘密。
12. **Q3 配额 = 按助手建议**：按**任务**计数（一次字幕优化或翻译任务 = 1 次）；计数存独立 JSON 文件、按自然日重置；GUI 显示「今日剩余 X / N 次」，用完给明确提示与引导；**接受可绕过**（客户端计数不是安全边界，不做多开/重装加固）。
    - 理由：用户同意建议；按任务计与 1.3.3「30 次/天」语义一致。
13. **Q4 并发/批量 = A**：在 GUI 设置页 + `config.toml` + 环境变量暴露 `llm.public_daily_limit`（默认 30，0=不限）、`llm.public_thread_num`（默认 5）、`llm.public_batch_size`（默认 10）；**只在 PUBLIC 生效时覆盖**通用的 `thread_num` / `batch_size`，其它服务继续用通用值。
    - 理由：用户选 A。
14. **Q5 语言对话框 = 助手建议**：默认源语言保持 `AUTO` 自动检测（不退回 `ENGLISH`）；仍只对 FasterWhisper / WhisperCpp / WhisperAPI 弹窗（B/J 接口不弹）；默认弹窗，并加一个可关闭的「不再询问」开关（勾选后记住，不再自动弹）。
    - 理由：用户同意建议；保留 1.4.2 的自动检测改进。
15. **Q6 旧样式 = A**：保留 1.4.2 现有 4 个预设不动；把 1.3.3 的旧风格转成新 `SubtitleStyle` JSON 预设追加：旧绿字 default 改为 `classic-green`（显示名可用「经典绿字」），`毕导科普风`、`番剧可爱风` 新增；旧 `竖屏.txt` 与现有 `ass-vertical.json` 参数一致（34 号绿字、边距 182）不重复添加。显示名保留中文，文件用英文 id；旧 `.txt` 不原样放回。
    - 理由：用户选 A；不破坏 1.4.2 默认外观。

### 第二轮后新查实的事实

- `videocaptioner/__main__.py` 仅调用 `videocaptioner.cli.main:main`；无参数时代码走 `_run_gui` → `videocaptioner.ui.main:main`。`VideoCaptioner.spec` 入口是 `videocaptioner/__main__.py`，当前 `console=True`（会弹黑框）；`ui/main.py` 用 `sys.prefix/.../site-packages/PyQt5/Qt5/plugins` 设 `QT_QPA_PLATFORM_PLUGIN_PATH`，打包后需验证路径。
- `videocaptioner/ui/thread/version_checker_thread.py` 启动时请求 `https://vc.bkfeng.top/api/version`，用 `QVersionNumber` 比较 `latest_version` 与当前 `VERSION`；若 `latest_version > current` 会提示新版本，若 `update_required=True` 会禁用主页/批量页。fork 构建必须防止把上游版本号当成「新版本」诱导用户去上游下载，需在方案里明确处理。
- `config.py` 的 `VERSION` 来自 `videocaptioner/_version.py`（hatch-vcs 生成）；当前仓库没有该文件、没有 v* tag；`build_desktop.py::_version()` 依次取 `importlib.metadata.version("videocaptioner")` → `hatchling version` → `git describe --tags --always` → `0.0.0-dev`。
- `scripts/build_desktop.py` 的 `clean()` 会删除 `build/`、`dist/`、`artifacts/`；`verify_bundle()` 断言 `_internal/resource/{assets,fonts,subtitle_style,bin}` 存在；`archive()` 把 `dist/VideoCaptioner` 压成 `artifacts/VideoCaptioner-<ver>-win-x64.zip`。
- `style_manager.SubtitleStyle.to_json_dict()` 的 ASS 模式字段只有 `name/description/mode/font_name/font_size/primary_color/outline_color/outline_width/bold/spacing/margin_bottom` + `secondary`（`SecondaryStyle`）；没有 `italic/underline` 等；`list_styles` 读 `*.json`，ID 取 JSON `name` 字段（为空时从文件名去 `ass-`/`rounded-` 前缀）。`ass-default.json` 默认名是 `default`（白字），所以旧绿字改叫 `classic-green` 可行。
- 本机没有 Inno Setup 6 / NSIS / 7z / UPX；`signtool` 不在 PATH，没有代码签名配置；`certutil` 有。

## 第三轮待定问题（打包与发布）

- Q7 安装器技术：Inno Setup 6（`.iss` 脚本 + `ISCC.exe` 编译，IDE 可装或便携版）还是 NSIS？谁在 CI/本机构建？
- Q8 ffmpeg 来源与体积：使用跟随上游 master 的 `static-ffmpeg` PyPI 包（`prepare_ffmpeg()` 现有逻辑）还是直接用官方 `ffmpeg-bin` release 的 `ffmpeg-windows-x64.zip`（140 MB）？是否给安装器做 LZMA2 solid 压缩以控制 Setup.exe 体积？
- Q9 代码签名与 SmartScreen：不签（免费）、还是用户提供证书（`signtool`）？杀软误报与 UPX 怎么处理（spec 当前 `upx=True`，本机又无 UPX）？
- Q10 应用入口与黑框：安装后应只出现 GUI（无控制台窗口）还是保留 CLI（`videocaptioner` 命令 + 黑框可接受）？是否保留 `pip` 包/`uv` 构建不受影响？
- Q11 安装范围与数据目录：仅当前用户安装（`%LOCALAPPDATA%\Programs`，无需 UAC）还是全机安装（`Program Files`，需管理员）？是否带桌面快捷方式、开始菜单项、卸载项？默认安装目录名？
- Q12 版本号与自更新：fork 发行版本号怎么编（沿用上游 `1.4.2`，还是 `1.4.2-fork.1` / `1.4.2-r1`）？版本检查 `vc.bkfeng.top/api/version` 是否对 fork 构建禁用/改写，避免把用户导去上游或被 `update_required` 禁用？
- Q13 CI 与发布自动化：在 fork 的 GitHub Actions 上跑（需要 token 有 `workflow` 权限——dsh 账号 scope 已含 `workflow`），还是本地脚本手动出包？PR 流程仍只提 fork 并合并 master 吗？
- Q14 安装器卸载与升级：升级安装要保留用户数据（`AppData` 配置/缓存/模型）吗？卸载时是否保留数据？安装器是否检测已安装旧版本并覆盖升级？

### 第三轮答案（2026-12-23，用户已确认）

16. **Q1 摘要接入方式 = B（字幕接口加显式按钮 + 对话框，可写入文稿提示）**：新增可见的 LLM 摘要入口，异步跑摘要、展示 `summary`/`terms`（entities、keywords），提供「写入文稿提示」把结构化摘要写入现有 `custom_prompt_text` 通道（再走已有的 Prompt 对话框/优化/翻译流程）；不自动在翻译前调用、不强行增加每次任务的 token 成本。
    - 理由：用户选 B；既有可见价值又不增加常驻成本。
17. **Q2 安装器 = A（Inno Setup 6）**：新写 `.iss` 脚本，用 `ISCC.exe` 编译出单个 `VideoCaptioner-Setup-win64-<ver>.exe`；本机与 CI 需先安装 Inno Setup（winget/choco 或官方便携 zip）。PR 仍只走 `killServer0` fork → 合并 `master`。
    - 理由：用户选 A。
18. **Q3 ffmpeg = 按建议（B + LZMA2 压缩）并「做保底措施」**：安装器内嵌 ffmpeg/ffprobe；首选官方 `ffmpeg-bin` release 的 `ffmpeg-windows-x64.zip`（与 1.4.2 同源），压缩用 Inno 的 LZMA2 solid。**保底措施**（用户明确要求）：
    - 构建端：ffmpeg 下载/解压失败或校验不通过时**回退**到现有 `static-ffmpeg`（`prepare_ffmpeg()`）来源；再不行则尝试本机已有 `D:\ffmpeg\bin\ffmpeg.exe`/`ffprobe.exe`（仅用于验证/备用）；所有来源的二进制都要检查能运行（`ffprobe -version`），不通过则该来源视为不可用。
    - 运行端（应用内保底）：打包后若 `_internal/resource/bin/ffmpeg(.exe)` 缺失/不可执行（被删、被杀软隔离、权限问题），配置回退到系统 PATH 的 `ffmpeg`/`ffprobe`；GUI 启动时 `_check_ffmpeg()` 已有未找到提示；日志里明确打印实际使用的 ffmpeg 路径（内置 or 系统）。
    - 安装/升级端：安装器安装前检查磁盘空间是否满足要求（解压后体积的约 1.2 倍），空间不足给明确错误；升级安装保留 `AppData` 数据，回滚只需重新运行旧安装包。
    - 用户不接受则不内嵌（C）需另定；当前按 B+保底。
    - 理由：用户选「按建议 + 保底」；体积接受约 200–300 MB。
19. **Q4 签名/黑框/UPX = 全 A**：不代码签名（SmartScreen 提示由用户自行接受，文档写明）；GUI 入口无控制台黑框；**不开 UPX**（spec 改 `upx=False` 并移除 UPX 依赖，减少杀软误报）。
    - 理由：用户选 A A A。
20. **Q5 入口 = A**：桌面快捷方式/开始菜单指向无黑框的 GUI；同时在安装目录放 `videocaptioner.exe`（或等价）CLI 入口供脚本使用，不出现在桌面；两者不再依赖「黑框版同一个 exe」。
    - 理由：用户选 A；点开就是 GUI，又不丢 1.4.x 的 CLI。
21. **Q6 安装范围 = A**：仅当前用户安装到 `%LOCALAPPDATA%\Programs\VideoCaptioner`，免管理员/UAC；创建桌面快捷方式（默认勾选可取消）+ 开始菜单项 + 卸载项（「应用和功能」可见）；安装器只装程序，`AppData`（1.4.x 设置/缓存/模型）不动。
    - 理由：用户选 A。
22. **Q7 版本号与版本检查 = 按推荐**：发行版本号 `1.4.2-r1`（fork 构建带自定义后缀，不冒充上游）；版本检查保留但**只提示不强制**（忽略 `update_required` 强制字段，不因上游公告禁用首页/批量页；提示文案/下载链接指向本 fork 的 Releases；离线静默）。
    - 理由：用户同意推荐；不被上游公告误伤、不误导去上游。
23. **Q8 CI/发布 = A + B 都写**：新增/修改 fork 的 GitHub Actions workflow 构建安装器（Windows runner 上装 Inno Setup 并跑 `ISCC.exe`，上传 `Setup.exe` 为 artifact，tag 时上传 Release）；本地 `scripts/build_desktop.py` + 新安装脚本同样可复现，先在本机实跑出 `Setup.exe` 验证。PR 仍走 fork 分支 → PR → 合并 `master`。
    - 理由：用户选 A；本地可复现优先。

## 方案状态

最终方案见下节「完整方案」（dsh 输出的正文）；重大取舍已全部落盘为结论 1–23。仍有以下**已知风险/待验证项**（不是待用户回答，而是实施时需首先验证或写进文档的）：

- 本机未安装 Inno Setup / UPX / signtool；Inno 安装与 `ISCC.exe` 编译需在实施第一步完成验证。
- `ddg.bkfeng.top/v1` 在本机 TLS 握手失败，PUBLIC 端点是否仍可用未验证；代码与配置恢复不依赖它评测通过。
- 打包后 GUI 的 Qt 插件路径、`_internal/resource` 定位、无黑框入口、CLI 分包入口、`_version.py` 生成、`console=False` 对 `--version`/`doctor`/`synthesize` 冒烟测试的影响需在实施中实测。
- 上游版本检查 `vc.bkfeng.top/api/version` 在 fork 版本的响应未知，需在实施中把 `update_required` 降级为提示并接入 fork 的下载链接。

## 第四轮（2026-12-23）：方案确认与新增硬约束

24. **用户确认完整方案（第 1–23 条）并追加硬约束：GUI 在运行全程不得出现任何 CMD/控制台窗口**——不仅是主窗口，还包括 GUI 运行中派生的所有控制台子进程（ffmpeg / ffprobe / faster-whisper-xxl / whisper-cli / aria2c / yt-dlp 自带的 ffmpeg 或 console 下载器 / pydub 的 ffmpeg、ffprobe 调用 / nvidia-smi 探测 / `cmd /c start` 等），以及 Python 自身的 `python.exe`/`pythonw.exe` 控制台。用户反映下载的 1.4.2 在运行 GUI 时后台弹出 CMD 窗口，必须在实现层面根除。
    - 理由：用户第四轮明确要求；列入验收清单（见下）。
    - 落地原则（实施时逐项审计）：
      1) 主入口 `VideoCaptioner.exe` 用 `console=False`（PE 子系统 WINDOWS_GUI），不产生控制台、不 attach 控制台；`python.exe` 作为父进程时用 `CREATE_NO_WINDOW` 或 `pythonw.exe`。
      2) 应用内统一一个子进程启动封装（如 `videocaptioner/core/utils/console.py`：`hidden_subprocess_kwargs()` / `run_hidden()` / `popen_hidden()`），Windows 上同时给 `creationflags=CREATE_NO_WINDOW` 与 `startupinfo=STARTUPINFO(dwFlags=STARTF_USESHOWWINDOW, wShowWindow=SW_HIDE)`；`CREATE_NEW_PROCESS_GROUP` 也不能替代隐藏窗口。把现有散落各处（含 `dubbing/audio.py`、`whisper_cpp.py`、`subprocess_helper.py`、`platform_utils.py` 的 `cmd /c start`）统一改成走封装。
      3) 第三方库不受我们直接控制的子进程：`pydub.AudioSegment.from_file/export` 调 `ffmpeg/ffprobe`（其 `audio_segment.py:616/766/963` 的 `subprocess.Popen` 不带隐藏 flags）；`GPUtil.getGPUs()` 调 `nvidia-smi`（`GPUtil.py:81` 的 `Popen` 不带 flags）；`yt-dlp` 的 FFmpegPostProcessor/ffmpeg 下载器、`HlsFD`、aria2c 等按库代码决定是否带隐藏窗口。对这些路径不假设“库会隐藏”：要么改走我们自己的封装/调用方式，要么在 Windows GUI 进程范围内统一捕获/包装子进程创建（例如在 `subprocess.Popen.__init__` 层对 `creationflags`/`startupinfo` 做缺省补全：仅当调用方未显式指定 `DETACHED_PROCESS`/`CREATE_NEW_CONSOLE` 且可执行文件是控制台程序时补 `CREATE_NO_WINDOW` + `SW_HIDE`；该包装要可开关、有单测、且不影响显式要求新控制台/独立进程的调用）；并对 `GPUtil` 取 GPU 名的调用改走带隐藏标志的等价实现。实施时以真实运行抓窗口/进程严格验证。
      4) `platform_utils.open_folder/reveal_in_explorer/open_file` 等“打开资源管理器/默认程序”是给用户看的 Shell 窗口，不是控制台；但里面的 `cmd /c start` 兜底要移除或改为 ShellExecute，避免 cmd 控制台闪现；`explorer.exe` 是 GUI 子系统，不会出控制台。
      5) 安装器安装后的快捷方式只指向 GUI（无控制台）；CLI 的 `videocaptioner.exe`（console=True）不受此约束，但只有用户显式运行才出现窗口。
      6) 验收：以 `pythonw.exe main.py`/打包后的无控制台 GUI 启动，在运行过程中枚举系统顶层窗口与进程，断言没有新增任意 `cmd.exe`/`conhost.exe`/console 窗口；至少覆盖：启动、探测 GPU、ffmpeg/ffprobe 探测与提取、一次内部 ffmpeg 调用、pydub 读取音频、yt-dlp 探测、`subprocess_helper` 路径。用 `GetWindowThreadProcessId`/Win32 可见窗口枚举或等价手段留证据。

---

## 实施结果（2026-12-24，分支 `feat/single-exe-public-llm`，fork PR #2）

实现与本决策日志的差异与新增事实：

1. **CLI 可执行文件名改为 `videocaptioner-cli.exe`**：Windows 文件名大小写不敏感，同目录同时放 `VideoCaptioner.exe`（GUI）与 `videocaptioner.exe`（CLI）会互相覆盖；PyInstaller 先构建 GUI 再构建 CLI 时，CLI 会覆盖 GUI 引导器（实测两个文件的 PE 子系统都变成 3）。因此 CLI 命名为 `videocaptioner-cli.exe`，安装器与文档同步；桌面快捷方式只指向 GUI。
2. **Inno Setup 压缩级别由 `lzma2/ultra64` 降为 `lzma2/max`**：6.7.3 在压缩两个约 195 MB 的静态 ffmpeg/ffprobe 时以 “Out of memory” 失败（本机 64 GB 内存、47 GB 空闲，非真实 OOM）；`lzma2/max + SolidCompression` 稳定产出约 201 MB 的 Setup.exe，安装/卸载复验通过。
3. **PyInstaller spec 用两个独立 Analysis + 各自 PYZ/EXE，共用一次 COLLECT**：单个 Analysis 同时放两个入口脚本时，`EXE` 过滤脚本会把入口丢掉（实测 PKG 内只有 bootstrap，运行无输出），必须每个 EXE 一个 Analysis。
4. **ffmpeg 官方 release zip 已验证**：`ffmpeg-windows-x64.zip` sha256 `0802571ee811215dc26c635ba54eb4080e59c9446fd9b5cf9ca35ad3f0f953ee`，已写入 `scripts/build_desktop.py` 做校验；static-ffmpeg / 系统 PATH / 缓存为后续回退源。
5. **无控制台窗口验收证据**：Win32 顶层窗口 + Toolhelp32 进程树监视器（`_work/win_monitor.py`，仅本地验证脚本，不入库）：
   - 负对照（`pythonw.exe` 普通 spawn）：`ConsoleWindowClass`（cmd.exe / ffmpeg.exe）与 conhost 子进程被检测到；
   - 正对照（安装 `install_hidden_subprocess_defaults()` 或 `run_hidden/popen_hidden`）：无任何可见 console 窗口；
   - 安装后的 `VideoCaptioner.exe` 运行 14 s（含版本检查网络请求）：无新增 console 窗口、无 cmd/conhost 子进程，窗口仅 `Qt5152QWindowIcon 卡卡字幕助手 -- VideoCaptioner`，退出码 0。
6. **PUBLIC 配额路径补齐**（Codex review 后）：GUI 主任务在调用 `check_llm_connection` 前先本地预检额度；选中行重译 `RetranslateThread` 也扣 1 次并按上限拒绝；CLI 只在真正执行 LLM（优化 / LLM 翻译 / 词级输入确实要分段）时扣额度，句级 SRT 的无效分割不再扣。回归测试：`tests/test_public_quota_paths.py`。
7. **版本检查 fork 化**：忽略上游 `update_required`，下载链接固定指向 fork releases；`VERSION` 保留 `-r1` 后缀（不再被 `.dev` 截断逻辑影响）。
8. **已知限制**：真实公益端点 `ddg.bkfeng.top` 在本构建机 TLS 握手失败，未验证存活；仅以 mock/单元测试覆盖调用路径。安装器/可执行文件未签名，首次运行可能触发 SmartScreen。
