# 决策记录：网盘链接 → 自动下载/解压 → 字幕 → AV1 的一站式界面

> 记录方式：每轮确定一条就追加「结论 + 理由」；未决问题单独列在文末。由 dsh 维护，2026-12-26 起。
> 当前阶段：**需求拷打完成，r25 实现已落地（未提交、未 bump 版本、未发布）**。实现见 §「r25 实现记录」。

## 已确认的结论

1. **目标（用户原话要点）**：需要一个新界面，内有一个链接输入栏；把百度网盘或夸克网盘的分享链接（可以多条）放进输入栏，点「开始」后自动打开百度/夸克网盘把文件下载到指定文件夹；下载完成后若是压缩包则自动解压并打开文件；假后缀（真实格式为 7z/zip/rar 等）能自动改名后再解压；有解压码时弹界面手动输入；解压后检查内部是否有视频，有则自动跑一遍字幕，然后转成 AV1 格式。最终选型为**直接调用 ffmpeg（不经 3FUI）**、**字幕烧录进成片并与 AV1 转码合成单遍**。
   - 理由：2026-12-26 用户原始需求 + 后续各轮选择（见下）。
2. **拷打强度**：3 = 细问（检查目标、约束、取舍和默认假设）。
   - 理由：用户选择 Q1=3。链路跨多个外部系统（网盘×2、解压、字幕、转码），隐含假设较多。
3. **决策记录**：启用，持续记录在本文。
   - 理由：用户选择 Q2=留。
4. **只澄清、不擅自动手**：用户确认前不改产品代码、不安装新软件、不动真实账号与真实数据。
   - 理由：grill 流程约定「等待用户确认后再开始重要执行」。
5. **新界面归属（Q1）= A：内嵌为 VideoCaptioner 主窗口导航里的一个新页面**，与 主页/批量处理/自动批量处理/字幕样式/请求日志 并列，复用现有配置、任务线程、日志、更新与打包。
   - 理由：用户 2026-12-26 选 A；字幕、模型配置、任务调度、自动更新本来就在该程序里。
6. **网盘链路选型（Q2a）= C：混合方案 + 自动降级**
   - 夸克：走第三方（quark-auto-save 系思路的 Cookie + 私有接口，转存 → 取直链 → 多线程下载 → 清理临时转存）。
   - 百度：优先官方 CLI `bdpan`（OAuth 授权，自动转存到 `/apps/bdpan/` 后下载，跟随会员速度），不行再第三方（BaiduPCS-Go 4.x 等），最后回退官方 GUI 自动化。
   - 某档失败 → 记录原因 → 自动降级下一档（可配置）→ 三档都失败才标失败。
   - 理由：用户选 C。用户确认**自己同时是百度网盘与夸克网盘会员**。已查实：会员只改善速度/权益（服务端按账号身份判定），**不改变通道路数**；官方开放平台的「分享转存」是面向开发者的付费/企业认证能力，普通会员并不因此拥有官方 API；百度官方 `bdpan` CLI 与夸克官方 Node CLI 是 OAuth 型官方命令行，可用但受限（如 bdpan 只在 `/apps/bdpan/` 内操作），未在本机实测。
7. **字幕终点（Q3）= D：转写 → 优化/翻译（可选）→ 一路到烧录进视频**；**烧录方式（Q3a）= B：把字幕烧录并进最后一次 AV1 转码，一次 ffmpeg 调用同时烧字幕 + 编码 AV1**（不走「先 H.264 烧录中间片、再 AV1 转码」的两遍编码）。
   - 理由：用户 Q3 选 D、Q3a 选 B。少一遍有损编码、省一倍时间。
   - 遗留：烧录用 ASS 样式还是圆角背景（单遍 ffmpeg 滤镜链天然适配 ASS `subtitles/ass` 滤镜；圆角背景现有实现是 Pillow 逐帧渲染，塞不进单遍滤镜链）；ASR 引擎与 LLM 优化/翻译是否启用，见第三轮。
8. **AV1 执行方式（Q4）= B：后台直接调本机 ffmpeg，不经 3FUI、不安装 3FUI**；**目标硬件 = 朋友的 NVIDIA RTX PRO 5000 Blackwell（9 代 NVENC，支持 AV1 硬件编码），按他的配置来**。
   - 理由：用户 Q4 选 B；并说明「朋友是 PRO 5000 Blackwell，这个主要是给他用的功能，按适合他配置的来」。
   - 推论：默认编码器改为硬件 `av1_nvenc`（RTX 40 系 Ada 起支持，Blackwell 在列）；初值方案 `-c:v av1_nvenc -preset p7 -tune hq -rc vbr -cq 36 -b:v 0`（仍待 Q10 确认；参数名/取值需在朋友机 FFmpeg 上用 `-h encoder=av1_nvenc` 核对）。
   - 开发机限制：本机是 RTX 3060 Laptop（Ampere），**不支持 AV1 硬件编码**，只能 CPU `libsvtav1` 验证流程与参数正确性；硬件编码必须在朋友机上验收。
9. **产物与原件（Q5，用户接受推荐）**：AV1 输出容器 **MKV**；音频尽量 `copy` 不动，不兼容才转 AAC/Opus；字幕以**烧录进画面**形式存在（Q3 D + Q3a B），同时保留一份同名 SRT；保留压缩包与源视频（可加开关）；已是 AV1（ffprobe 判定视频流 codec 为 av1）则跳过转码并保留原文件；成片放同目录或 `AV1/` 子目录。
   - 理由：Q5 答「按你推荐的来」；字幕形式由 Q3+Q3a 覆盖了原推荐的「仅 SRT 不烧录」。
10. **自动化节奏（Q6）= A：一条链接「下载 → 解压 → 字幕 → AV1」串成一条流水线独立推进**；多条链接：下载并发 ≤ 2，编码并发 = 1 排队（编码排队按 CPU/GPU 编码器各自限制，避免互相拖死）。
    - 理由：用户 Q6 选 A，节奏按推荐接受。
11. **异常与解压策略（Q6a，按推荐）**：解压码输错最多重试 3 次，用户取消则把该条标失败、继续下一条链接；分卷压缩包与嵌套压缩包自动全解（深度上限防套娃）；解压产出统一放「目标文件夹/<该链接名>/」独立子目录，不覆盖已有文件；假后缀按**文件头魔数**识别（7z/zip/rar 等）后改回正确扩展名再解压；解压码弹窗为独立对话框，仅加密包触发。
    - 理由：Q6a 答「按你推荐的来」。
12. **Q4a ②③ 按推荐接受**：音频尽量 copy、不兼容才转码成 AAC/Opus；已是 AV1 则跳过转码并保留原文件。① 目标参数由「按朋友 RTX PRO 5000 Blackwell 配置」覆盖，见第 8 条与 Q10。
    - 理由：Q4a 回答只对 ① 给了新方向，其余按推荐接受。
13. **第三轮（Q7–Q10）用户回复「按你推荐的来」，全部按建议定稿**：
    - Q7 字幕：单遍烧录用 **ASS 样式**（`ass` 滤镜，沿用「字幕样式」页预设；圆角背景 Pillow 渲染不进单遍）；ASR 默认 **B 接口**（跟随设置页的 `transcribe_model`）；**默认不开 LLM**，界面有可选勾选（跟随设置页的 LLM 配置），朋友机上的「旧日专用通道」不可用时需朋友自己填 API 或改为必应/谷歌免费翻译。
    - Q8 凭证：Cookie 在朋友机本地 **DPAPI 加密**保存、自动复用；登录动作由朋友本人在自己机器完成；缺凭证时该条标失败并提示「去登录」，不强行弹窗。
    - Q9 「打开文件」：**解压完成后自动在资源管理器打开解压目录**（可关）；成片完成后只做状态提示、不自动弹播放器；另提供可选勾选「完成后打开成片」。
    - Q10 AV1 参数：默认 `av1_nvenc -preset p7 -tune hq -rc vbr -cq 36 -b:v 0`、8-bit 源出 8-bit（`yuv420p`）、MKV、音频 copy；`av1_nvenc` 不可用时自动回退 `libsvtav1`（crf 32, preset 6）。**注意**：实测 ffmpeg 8.1 的 `av1_nvenc` 不接受 `-profile:v main`（报了 `Unable to parse "profile"`），实现里已去掉显式 profile，仅用 `-pix_fmt`。
    - 理由：用户 2026-12-26 第三轮答「按你推荐的来」。

## r25 实现记录（2026-12-26，未提交/未发布）

按以上结论新增「网盘流水线」页面与核心包（不 bump 版本、不 commit/push/发 Release——等用户确认）：

| 文件 | 作用 |
|---|---|
| `videocaptioner/core/media_pipeline/models.py` | 枚举/数据类/错误分类（ErrorKind: AUTH/UNAVAILABLE/RATE_LIMITED/TOOL_MISSING/FAILED） |
| `core/media_pipeline/link_parse.py` | 解析百度/夸克分享链接：`/s/<id>`、`?pwd=`、文本「提取码/密码：xxxx」、多条、去重合并口令 |
| `core/media_pipeline/tool_finder.py` | 定位 ffmpeg/ffprobe/7z/bdpan/BaiduPCS-Go（参数→环境变量 `VIDEOCAPTIONER_*_PATH`→PATH→常见目录） |
| `core/media_pipeline/secrets.py` | Windows DPAPI（CryptProtectData）加密保存 Cookie；非 Windows 回退混淆+0600；落盘 `APPDATA/media_pipeline/secrets.json` |
| `core/media_pipeline/archive.py` | 魔数识别（zip/7z/rar/rar5/tar/gz/bz2/xz）、假后缀改扩展名、加密检测（`7z l -slt`，区分数据加密/头部加密）、口令校验、递归嵌套（深度上限 3）、后续分卷识别（.002/.z02/.r00/.part2） |
| `core/media_pipeline/netdisk.py` | 百度降级链：`bdpan download <url> <dir> --json [-p 提取码]` → `BaiduPCS-Go config set -savedir` + `transfer <url> <code> --download` → 官方 GUI 回退（webbrowser 打开、抛 UNAVAILABLE 提示手动）；夸克第三方：`QuarkClient`（token→detail→mkdir→save→task→sort→download）→ `_fetch_file` Range 多连接/单连接回退；缺 Cookie 报 AUTH |
| `core/media_pipeline/media.py` | ffprobe 探测、`discover_videos`（扩展名白名单+确认有真实视频流）、`build_av1_command`（单遍：`-vf ass=…` + `av1_nvenc -preset p7 -tune hq -rc vbr -cq 36 -b:v 0 -pix_fmt yuv420p` 或 `libsvtav1 -preset 6 -crf 32`，`-c:a copy`，`-f matroska`）；`encode_to_av1`（av1_nvenc 失败且原因是「无可用的 capable devices/未编译/驱动不支持」才回退 libsvtav1，参数类失败直接抛；源已是 av1 跳过；cancel 支持；进度解析 out_time_ms） |
| `core/media_pipeline/subtitle_runner.py` | 复用核心 ASR（`build_transcribe_config` 读取 GUI `cfg`，B 接口默认）→ `SubtitleSplitter(use_llm=False)` 本地规则断句换行 → 可选 LLM 优化/翻译（跟随设置页）→ 输出 `<stem>.srt` 与 `<stem>.ass`（ASS 用 `load_style(style, mode="ass").to_ass_string()`） |
| `core/media_pipeline/pipeline.py` | 单条链接串行：下载→内容移到 `<下载目录>/<share_id或标题>/`→解压到 `_extracted/`（可打开目录）→discover→逐视频 字幕→AV1（成片 `AV1/<stem>.av1.mkv`，可关子目录）→可打开成片；未下完标记（`.baiduyun.p.downloading` 等）报错；无视频 → `ok=True, message="没有找到视频"` |
| `core/media_pipeline/task_runner.py` | `PipelineRunner`：每任务一线程；下载信号量≤2（进入 DOWNLOADING 时 acquire，downloaded 事件后 release）；编码信号量=1（包住 encode 调用，无论真假实现）；口令回调；事件 task_update/task_log/task_stage/task_done；stop 协作取消；全部结束才 set done |
| `ui/thread/media_pipeline_thread.py` | QObject 包装：`event` 信号、`passwordRequest` 信号 + `threading.Event` 阻塞工作线程等 UI `release_password`；`start_tasks`/`stop`/`is_running` |
| `ui/view/media_pipeline_interface.py` | 新页面：链接输入框（多行）、保存目录、下载方式下拉（自动/官方CLI/第三方/官方GUI）、勾选项（生成字幕并烧录、LLM 优化/翻译、解压后打开目录、完成后打开成片）、AV1 CQ SpinBox(1–51, 默认 36)、开始处理/停止/清空列表/夸克账号登录（Cookie 输入框）、4 列任务表（链接/状态/进度条/消息）、依赖与 Cookie 保护提示；页面自身设置存 `APPDATA/media_pipeline/ui_settings.json`（未改全局 settings.json 结构） |
| `ui/view/main_window.py` | 新增 `self.mediaPipelineInterface`；导航 `FIF.CLOUD_DOWNLOAD, "网盘流水线"` 加在「请求日志」之后（保持 r15 断言）；`quit_from_tray` 调 `mediaPipelineInterface.shutdown()` |
| `tests/test_r25_media_pipeline.py`（43 项）+ `tests/test_r25_media_pipeline_ui.py`（8 项） | 见「验证」 |

### 验证结果（2026-12-26 夜）

- `tests/test_r25_media_pipeline.py` + `tests/test_r25_media_pipeline_ui.py`：**51 passed**（7.2s）。
- 整包 fork 回归（32 个模块，含新增两个）：**686 passed, 5 warnings**（171.8s，日志 `_work\r25_final_regression.txt`，EXIT 0）。
- `ruff check videocaptioner tests`：All checks passed。
- 真 ffmpeg（本机 RTX 3060，无 AV1 硬件编码）：`encode_to_av1(auto)` 先试 `av1_nvenc` 得 `No capable devices found` → 自动回退 `libsvtav1`，产出 MKV 被 ffprobe 识别为 `av1`、音频保留、ASS 烧录成功；`cancel` 立即中止并清理 `.part`；**本机 av1_nvenc 成功路径未验证（硬件不支持），需在朋友的 RTX PRO 5000 Blackwell 上验收**。
- 真 7-Zip 26.02：zip/头部加密 7z 探测、错误口令、取消、正确口令、嵌套两层、假后缀 `.mp4`→`.zip` 改名解压全部通过。

### 已知限制 / 未验证（务必告知接手者）

- **未提交**：所有改动在工作树（新文件 + `main_window.py` 修改），版本号仍 `1.4.2-r24`，未 bump、未 commit/push/发 Release。
- **真实网盘未端到端验证**：本机没有 `bdpan` CLI、没有 BaiduPCS-Go、没有夸克 Cookie、没有真实分享链接。夸克第三方只经假 http 流程与命令形状测试；百度各档只测了命令构造、降级链与错误分类。真实接口字段/风控/登录态需上机验证。
- **夸克文件夹分享**：只处理顶层文件；纯文件夹分享目前报 UNAVAILABLE（不递归转存文件夹）。
- **百度官方 GUI 回退**：只负责用浏览器打开链接并提示手动下载；「点继续」的半自动流程未实现（工具类 `BaiduGUIFallback` 仅打开链接后抛 UNAVAILABLE，由任务标失败提示）。
- **`-c:a copy` 不兼容**：encode_to_av1 的 `_run(..., audio_mode)` 预留了转 AAC 分支但未接入自动重试；遇到源音频 MKV 不兼容会转码失败报错。
- **LLM 翻译**：仅接入必应/谷歌免费翻译器路径；LLM 翻译未在流水线启用（会报错提示）。
- **10-bit/HDR**：`ten_bit` 未启用，固定 8-bit `yuv420p`。
- **界面未截图**：只做了 offscreen 实例化与信号/运行测试，未在真机桌面截图；未做真实 MainWindow 全窗启动（改动只在 `main_window.py` 加了一个导航项与 shutdown 调用，r15 源码断言已过）。
- **「打开目录/打开成片」** 用 `os.startfile`（Windows）；测试里注入 fake 避免真的开资源管理器。

### r25 追加（2026-12-27 03:1x）——「说明」按钮与使用说明对话框 + 文档/实现的出入修复

- 页面顶部标题行右侧新增「说明」按钮（`FIF.HELP`，位于「夸克账号登录」左边），点开 `PipelineHelpDialog`：可滚动长文档，五个大节
  「这个页面能做什么 / 百度网盘账号：怎么登录 / 夸克网盘账号：怎么登录 / 怎么用这个页面（按顺序）/ 安全与隐私」，
  共 6+5+4+8 个小节，覆盖：功能（下载降级链、解压、字幕、AV1、产物位置）、百度（bdpan 路径与 `login --auth-confirmed` 授权、BaiduPCS-Go 备选登录、下载方式下拉各档）、
  夸克（网页登录 → F12 复制 Cookie → 「夸克账号登录」粘贴保存、DPAPI）、用法（保存目录/粘链接/各勾选项含义/按钮/表格/解压码弹窗/失败常见原因/目前不支持项）。文字可选中复制。
- 说明内容按实现实际情况写，并把之前文档里与代码不符/没做到的点在说明里如实标成「目前还不支持」：
  - 百度「官方 GUI 回退」并没有「手动下完点继续」的自动续跑：`BaiduGUIFallback` 只打开链接并报失败；失败信息与说明都改成「请自己在官方客户端下到保存目录，再点开始处理重跑」。
  - 解压码原来不重试：现 `extract_recursive` 输错会重新弹窗（最多 3 次尝试），取消/用尽 → 该条失败、其余任务继续（符合 Q6a 结论）。
  - 页面「LLM 优化/翻译」勾选现在真正读取设置页的 `need_optimize` / `need_translate`（之前未传，等于勾了也没动作）。
  - 说明里照实写了：夸克只支持含文件的分享、LLM 翻译仅必应/谷歌、音频 copy 不兼容不自动换编码、固定 8-bit、GUI 无 bdpan 一键授权按钮。
- 截图：`_work\r25_help_probe\page_with_help_button.png`、`dialog_top.png`、`dialog_mid.png`、`dialog_bottom.png`；暗/亮两套 `help_dark.png` / `help_light.png`。
- 修：ScrollArea 默认白底会把深色主题说明文字压住 → `enableTransparentBackground()` + body 透明；正文 `setMinimumWidth` 固定换行宽度，长句不再跑出滚动区。
- 测试：`tests/test_r25_media_pipeline_ui.py` 新增 `TestHelpDialog` 4 项（按钮在顶部标题行、四主题关键字、对话框能渲染/可滚动/内容不超宽/背景透明、关闭按钮文案）；UI 模块 12 项通过；核心模块 47 项通过。

### r25 prove-it 轮（2026-12-27 凌晨）—— 真机/真程序验证与顺带修掉的问题

证据目录 `_work\r25_prove\`（真实侧只用「下载」替身或没有登录态；其余全真）：

1. **整链路（真程序）**：`_work\r25_prove\run_e2e.py` → 假后缀加密 zip（7z `-tzip -ppw77`，改名 `分享资源.mp4`）→
   `PipelineRunner`：下载（唯一替身：本地拷贝）→ 魔数识别→改名 `.zip` → `ask_password_callback` 弹口令（记录 `('prove01','分享资源.zip',False)`）→
   解压出 `zh.mp4` → 真 ffprobe → 真 **Bcut ASR（B 接口）** 2.2s 识别出「今天深圳天气怎么样」→ SRT/ASS → 真 ffmpeg
   （先 `av1_nvenc` 报 `No capable devices found` → 回退 `libsvtav1`）→ `AV1/zh.av1.mkv`。结果 `e2e_result.json`，**STATUS=已完成，3.8s，0 失败**。
2. **真窗口 GUI**：`run_gui_probe.py` 启动真 `MainWindow`（offscreen 抓图；未改真实 APPDATA，未联网检查更新）→
   `switchTo(mediaPipelineInterface)` → 填链接/目录 → 真点「开始处理」→ 表行状态依次看到 等待中/下载中/解压中/生成字幕后处理中/转码中/已完成，
   产物 `gui_out\1GuiProveE2E\AV1\zh.av1.mkv`（ffprobe：av1 640x360+aac 2.69s，41650 B；抽帧 `gui_av1_frame.png` 可见烧录字幕「今天深圳天气怎么样」）。
   截图：`_work\r25_prove\shots\gui_01_filled.png`、`gui_02_解压中.png`、`gui_02_生成字幕后处理中.png`、`gui_02_转码中.png`、`gui_03_done.png`。
3. **顺带修掉的 UI 问题**：依赖状态标签原来挤在按钮行右侧被截断（首轮截图 `gui_empty_page.png` 可见）→ 移到独立一行 + `setWordWrap(True)`；加了 UI 测试断言（独立成行、自动换行、宽度足够）。
4. **真 `bdpan` 3.9.0（官方 CDN 安装器，sha256 与官方 install.sh 校验表一致）与 `BaiduPCS-Go` v4.0.2（官方 Release digest 核对）**：
   装在 `_work\r25_prove\` 隔离目录（`BDPAN_CONFIG_DIR` / `BAIDUPCS_GO_CONFIG_DIR` 隔离，**未动用户真实账号、未完成任何授权**）。
   - `bdpan download <url> <dir> --json --no-check-update` 是有效命令；未授权时退出码 1、stdout 是 JSON `{"code":2,"data":{"status":"confirmation_required"…}}`。
     → 修：命令加 `--no-check-update`；错误解析改读 JSON 的 `data.status`/`error`，归类 AUTH 并压缩成一句中文提示（原先会把整段安全须知原文塞进错误信息且归类靠关键字）。
   - `bdpan login --json --no-check-update --auth-confirmed` 会输出 `{"data":{"status":"authorization_required","auth_url":…}}`（探测时 20s 后杀掉，未点授权）。**GUI 里还没有接「bdpan 授权登录」按钮**——需朋友在自己机器先跑一次该命令并在浏览器/手机确认。
   - `BaiduPCS-Go config set -savedir <dir>` 实测退出码 0 且写入 `pcs_config.json`；未登录时 `who` 输出 `当前帐号 uid: 0`，`transfer` 仍退出码 0 只在输出里打印 `错误码-12`
     → 修：下载前先查 `who`，uid 0 → 直接 AUTH（提示先用 `BaiduPCS-Go login -cookies=…` / `-bduss=…` 登录）；输出里出现 `错误码-12`/`请重新登录` 也归 AUTH。
   - 用我们代码实跑未登录真实二进制：`bdpan → AUTH（需完成授权）`；`pcs → AUTH（未登录）`；降级链最终 `UNAVAILABLE：…；…；官方 GUI 回退: 已用浏览器打开链接，请…`（fallback 的 open_link 在探测里替换为打印）。
5. **真夸克 token 接口**（无 Cookie、不存在的分享 id）：HTTP 404 `{"status":404,"code":41006,"message":"分享不存在"}` → 修：`QuarkClient._json` 按 code/HTTP 状态归类（41006/404→UNAVAILABLE、登录/41001→AUTH、频繁/429→RATE_LIMITED、取码错误类→AUTH），实测现在分类为 UNAVAILABLE。
6. **回归**：新增 4 项（真实输出形状分类、who 未登录检测、transfer 错误码、夸克 404）→ 两个 r25 模块 **55 passed**；整包 fork 回归 **690 passed, 5 warnings**（`_work\r25_final_regression2.txt`，EXIT 0）；`ruff check videocaptioner tests` All checks passed。

**仍没验证到的（真实网络/账号相关）**：
- 真实的百度/夸克**登录态**下的下载：本机没有用户账号 Cookie/授权，官方 CLI 的授权确认必须由账号主人在自己机器完成；真实分享链接是否下载成功、速度、风控未测。
- `av1_nvenc` 硬件编码成功路径（本机 3060 不支持 AV1 硬件编码；朋友 RTX PRO 5000 Blackwell 上待验）。本机验证的是「自动回退 libsvtav1 + 烧录 + 音频保留」。
- 「夸克账号登录」对话框与真实 Cookie 的端到端、百度 GUI 回退的「手动下完点继续」半自动流程（未实现）、`-c:a copy` 不兼容时转 AAC 自动重试（未接入）、LLM 优化/翻译路径（未接入）、10-bit/HDR、真机可见桌面（仅 offscreen 抓图，未上屏）。
- 安装器/打包 exe 里带新页面（未构建 r25 安装包）。

## 待定问题

### 第三轮（2026-12-26 已答「按你推荐的来」，全部定稿，见结论 13）

### 第一轮/第二轮问题状态

- Q1→已答 A；Q2→已答 C（会员已确认）；Q3→已答 D；Q3a→已答 B；Q4→已答 B；Q4a→目标机已明确（Blackwell），②③ 按推荐，① → Q10 已定；Q5→按推荐；Q6→已答 A；Q6a→按推荐；Q7–Q10→按推荐。
- 尚未决定：是否 bump 到 r25 并提交/发版；是否继续做「真实链接端到端验证」（需要用户提供 bdpan 安装/登录、夸克 Cookie 或真实分享链接）。

## 已查实的事实（不是决定，供设计时引用）

### 本机环境（2026-12-26 只读探测）

- **CPU**：Intel Core i7-11800H，8 核 16 线程。**GPU**：NVIDIA GeForce RTX 3060 Laptop GPU（6144 MiB 显存，驱动 595.79）+ Intel UHD 核显。
- **开发机 AV1 编码现实**：`av1_nvenc` 需 RTX 40 系及以上（Ampere 的 3060 不支持）；11 代酷睿核显也无 AV1 硬件编码。→ 本机 AV1 只能走 **CPU 软件编码 `libsvtav1`**。
- **FFmpeg**：`D:\ffmpeg\bin\ffmpeg.exe`（8.1-full_build，已在 PATH）；`D:\VideoCaptioner\_internal\resource\bin\ffmpeg.exe`（应用安装包自带，约 204 MB）。两者 `-encoders` 都列出 `av1_nvenc`、`av1_qsv`、`av1_amf`、`libsvtav1`、`libaom-av1`、`librav1e` 等（只说明编译进去了）。另有 `D:\VideoCaptioner\_internal\resource\bin\ffprobe.exe`。
- **压缩工具**：`D:\7-Zip\7z.exe`（7-Zip 26.02 x64，不在 PATH）；未安装 WinRAR；PATH 上没有 7z/rar。7-Zip 可解 zip/7z/rar（含加密包）。
- **官方网盘客户端已安装**：百度网盘 `D:\BaiduNetdisk`；夸克网盘 `D:\QuarkCloudDrive`（`new_quark_cloud_drive.exe` / `quark_cloud_drive.exe`）；另有极空间 `D:\zspace`。**是否已登录未验证**。
- **3FUI（FFmpegFreeUI）本机未找到**；但 Q4 已定不走 3FUI，不再需要。.NET 运行时只有 6.0.36 / 9.0.13，也不需要了。
- 本机没有正在运行的 `bdpan`、`3fui`、`aria2c`、`rclone`、`BaiduPCS-Go` 等命令行工具。

### 目标机（朋友的机器，待实机核对）

- **NVIDIA RTX PRO 5000 Blackwell**：Blackwell 架构，9 代 NVENC（3 个编码器）、6 代 NVDEC；支持 AV1 4:2:0 硬件编码（及 8/10bit 解码）；对应 FFmpeg 编码器 `av1_nvenc`。
- NVENC 常用调参面：`-preset p1..p7`（p1 最快、p7 最重质量）、`-tune hq|ll|ull|lossless`、`-rc vbr -cq 0..51 -b:v 0`；社区/3FUI 常见建议 AV1 `cq=36` 为「肉眼无损通用值」，也可考虑 `p7/cq 36`。Blackwell（Video Codec SDK 13.0）新增了 AV1 UHQ 调优（第三方 NVEnc 工具的 issue 提及），FFmpeg 8.1 的 `av1_nvenc` 是否暴露对应选项（如 `-tune uhq`）需在目标机用 `ffmpeg -h encoder=av1_nvenc` 核对，未验证。
- 结论：朋友机上该功能可走 GPU 硬件编码，速度远快于软件编码；默认参数与回退策略见 Q10。

### 外部调研（2026-12-26）

- **3FUI = [FFmpegFreeUI](https://github.com/Lake1059/FFmpegFreeUI)**：Windows 上 FFmpeg 专业 WinForms 外壳，不内置编码器；5.0+ 支持 `-i/-3fui_file/-ffmpeg` 启动参数与 UDP 远程调用、插件队列事件——**本方案已决定不用它，记录备查**。
- **官方开放平台**：[百度网盘开放平台](https://pan.baidu.com/union/doc/基础网盘服务/文件分享服务新/接入指南/)「文件分享服务（新）」的分享转存是**付费能力、需企业开发者实名认证**；百度用户服务中心口径为「不支持下载任意用户的分享链接」。普通会员没有可直用的官方分享 API。
- **百度官方 CLI `bdpan`**（`baidu-netdisk/bdpan-storage` 等项目可查到用法）：`bdpan download "<分享链接>" <本地路径>` 支持带 `pwd` 的链接与 `-p 提取码`、`-t` 指定转存目录、`--json`；需 OAuth 登录；操作范围限 `/apps/bdpan/`（「我的应用数据/bdpan/」）。下载速度跟随账号会员等级（第三方说明，未在本机实测）。
- **夸克官方 CLI/Skill**（`quark-clouddrive/quarkclouddrive_offical`）：Node CLI 经夸克开放平台 API 支持下载（断点续传）、转存分享、搜索等，需 OAuth 授权；同样未实测。
- **第三方夸克项目**：quark-auto-save 系（如 [vokeers/quark-auto-save 桌面版](https://github.com/vokeers/quark-auto-save)、追更宝、cloud-auto-save-x 等）功能成熟：Cookie（网页版 `__puus` 会话可下载，APP 扫码会话不可）、转存到临时目录 → 直链多线程 Range 下载 → 按 8 MB 分块记录断点 → 慢速自动换节点（SVIP）、完成后清理云端临时目录。基于私有 Web API，平台改版即可能失效。
- **第三方百度项目**：BaiduPCS-Go（qjfoidnh 4.0.2，2026-08-21：`transfer <分享链接> <提取码>` 支持转存；Cookie/BDUSS 登录）；有项目自述 2026 年百度对第三方 Go 工具做 TLS 指纹风控（31062，项目自述，未验证）；pan-relay、Mycloud 等也覆盖夸克/百度。
- **风控**：第三方转存频繁、逐文件转存有触发账号风控的社区反馈；Cookie 等同账号登录态，泄露即等于交出账号。
- **VideoCaptioner 侧**：fork r24 已有 CLI（`videocaptioner transcribe / subtitle / process / dub / synthesize / download / config / doctor / style`，带 `--resume-job` 的内部续跑）且与 GUI 共享设置；已有批量处理/自动批量处理页（任务重试、暂停恢复、看门狗续跑）可复用。现有「合成」走 `core/utils/video_utils.py::add_subtitles`，硬字幕用 `subtitles=`/`ass=` 滤镜 + libx264（CRF/preset 可调），烧录后再出 AV1 属于两遍编码——这正是 Q3a 要避开的，故 AV1+烧录将自建单遍 ffmpeg 调用。本机目前没有可用转录模型。
- **ffmpeg 8.1 `av1_nvenc` 参数实测**：本机 3060 上试 `-c:v av1_nvenc -preset p7 -tune hq -rc vbr -cq 36 -b:v 0 -profile:v main` 报 `Unable to parse "profile" option value "main"`（profile 不是可解析值）；去掉 `-profile:v` 后报错变为 `No capable devices found`（硬件不支持，预期）。实现中不再传 `-profile:v`。

## 待定问题

### 第三轮（2026-12-26 已答「按你推荐的来」，全部定稿，见结论 13；问题原文见下）

- Q7｜字幕样式与 ASR/LLM：① 单遍烧录用现有 ASS 样式（ffmpeg `ass` 滤镜；圆角背景 Pillow 渲染不适合单遍）；② ASR 引擎用哪个（复用当前设置 / B 接口 / FasterWhisper / Whisper API）；③ 是否开 LLM 优化与翻译（朋友机上「旧日专用通道」不可用；可不启用 / 公益模型 / 朋友自配 API）。
- Q8｜凭证存储：接受 Cookie/OAuth token 在朋友机本地用 DPAPI 加密保存并自动复用？账号是朋友自己的、需他在自己机器登录一次？
- Q9｜「打开文件」含义：仅加密时弹解压码框 / 解压后自动开资源管理器 / 产物完成自动用默认程序打开 / 只提供「打开文件夹/播放」按钮。
- Q10｜AV1 参数与回退确认：默认 `av1_nvenc -preset p7 -tune hq -rc vbr -cq 36 -b:v 0`、8-bit（10-bit/HDR 源保持 10-bit）、MKV；`av1_nvenc` 不可用时自动回退 `libsvtav1`；接受硬件路径只能在朋友机验收。

### 第一轮/第二轮问题状态

- Q1→已答 A；Q2→已答 C（会员已确认）；Q3→已答 D；Q3a→已答 B；Q4→已答 B；Q4a→目标机已明确（Blackwell），②③ 按推荐，① 的默认参数待 Q10；Q5→按推荐；Q6→已答 A；Q6a→按推荐。
- 未单独作答、并入第三轮：凭证是否接受 DPAPI 本地存储（原 Q2a 子问）；「打开文件」的准确含义（原 Q6 子问 B）。

### r26 发布（2026-12-27 13:24 +08）

- `feat/r26-media-pipeline` → PR #31 → merge `a1b3cef`；Release `v1.4.2-r26` id `499209359`，资产 `VideoCaptioner-Setup-win64-1.4.2-r26.exe`（212,412,345 B，sha256 `af42783d212fbf7cfd70de4af220d0991e6c919a2167a878ea0103a2d2dcd7a1`）与 `VideoCaptioner-1.4.2-r26-windows-x64.zip`（289,641,196 B，sha256 `a26da93a86de9d86fd3a97343b97f4795152c29cf3ea50f3a40ff7d52b5a0f11`）；API digest 与本地一致。
- 回归：`_work\r26_final_regression.txt` 714 passed / 0 failed（35 模块）；首次整跑 713 passed + 1 failed 是 r22 自动页托盘测试的已知时序偶发（该模块单独重跑 25 passed）。
- 未做：真机 r25→r26 应用内升级（真实安装仍是 r25）；真实账号网盘下载与 av1_nvenc 成功路径。


### r27（2026-12-27）：剪贴板自动处理

- 可选开关（默认关，`ui_settings.json` → `clipboard_auto`）：开启后监听 `QClipboard.dataChanged`，新复制到百度/夸克链接（整段口令可、多条可）→ 过滤已成功/运行中/已排队 → 填入输入框并自动开始；窗口隐藏/后台也生效、不抢前台；开启时已有剪贴板内容不追溯；300 ms 防抖 + 1.5 s 同文本窗口（允许之后重新复制失败链接重试）。
- 去重记录：`core/media_pipeline/processed_links.py` → `APPDATA_PATH/media_pipeline/processed_links.json`（键 `<平台>:<share_id>`；仅 `task_done ok=True` 才写；失败/取消不写）。自动处理跳过成功过的并提示；手动「开始处理」不查表。
- 运行中再来新链接 → `_clipboard_pending` 排队，当前批结束后自动开下一批；同批在跑的链接重复复制忽略；停止/关开关清空未开始队列。
- 测试：核心 +3（`TestProcessedLinks`）、UI +8（`TestClipboardAuto`）；整包 **725 passed / 0 failed**（`_work\r27_clipboard_regression.txt`）；ruff 全通过。真窗口 offscreen 探测见 `_work\r27_clipboard_probe\`。
- 未验证：真实桌面 Windows 剪贴板后台通知（探测时真实剪贴板是图片，为避免覆盖未改；offscreen `dataChanged` 已验证）。仅处理文本；软件须在运行。


### r27（2026-12-27）：设置页「清除缓存」

- 核心 `core/utils/cache_cleanup.py`：扫描应用缓存（APPDATA/cache，diskcache + 下载缓存/预览图）、旧更新包（APPDATA/updates）、%TEMP% 里本软件临时残留（更新脚本/日志、rounded_subtitle_*、VideoCaptioner_subtitle_*、vc_mp_*.wav、temp_subtitle.ass）；按盘符汇总。不清理工作文件夹、模型、设置、日志、网盘流水线产物/记录。
- `clear_cache` 只用 `SHFileOperationW(FOF_ALLOWUNDO)` 移入回收站；移动前复查占用（CreateFileW 共享冲突）、最近写入（120–300s）、进程命令行引用、更新中（整类）、非固定盘（跳过）；有任务运行时应用缓存整类跳过。diskcache 连接线程本地：GUI 线程 close_all_caches → worker 清理 → reopen_all_caches 原地 __init__（已有 memoize 引用继续有效）。
- UI：设置页 saveGroup 新增「清除缓存」PushSettingCard（卡片显示各盘符总量/可清理量）+ CacheCleanupDialog（摘要、按盘符三类表、占用项/原因、QThread 清理、结果保留、关闭后刷新；禁用横向滚动条）。
- 测试：`tests/test_cache_cleanup.py` 17 项；整包 **742 passed / 0 failed**（`_work\r27_cache_regression.txt`）；ruff 全通过。真实只读扫描 `_work\r27_cache_probe\real_scan.json`：C: 1.19 GB / 106 项（更新包 1.19 GB + 应用缓存 883 KB + 临时 1.30 MB），15.67 KB 受保护；未清理真实缓存。UI/回收站探测截图 `_work\r27_cache_probe\01..04*.png`。
- 未验证：真实安装 r26 上点清理（怕影响用户数据，只做只读扫描）；网络盘/可移动盘回收站路径按规则跳过；清空回收站才算真正释放空间。


### r27 发布（2026-12-27 15:09 +08）

- `feat/r27-clipboard-cache` → PR #33 → merge `70c4672`；Release `v1.4.2-r27` id `499277165`，资产 `VideoCaptioner-Setup-win64-1.4.2-r27.exe`（212,497,521 B，sha256 `4f28baddb800fa6adec1147cdcb7973309a155b7fe707e1e9dcfbd3d0d1b2254`）与 `VideoCaptioner-1.4.2-r27-windows-x64.zip`（289,721,699 B，sha256 `da3a3be24c98a5aa0061dbb727f328cdaebf139d215b27aa168f52541bf1a6f0`）；API digest 与本地一致。
- 回归：`_work\r27_cache_regression.txt` 742 passed / 0 failed（36 模块，190 s）；r27 冻结包 CLI/版本/新模块核对通过，隔离 APPDATA GUI 冒烟 exit 0；更新器 `fetch_latest_update("1.4.2-r26")` 已识别 r27。
- 未做：真机 r26→r27 应用内升级（真实安装仍是 r26）；真实安装上点「清除缓存」（本轮只做只读扫描，本机真实残留 1.19 GB 未清理）。
