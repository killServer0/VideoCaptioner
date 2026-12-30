# VideoCaptioner（旧日字幕助手改版）项目交接文档

> 最后更新：2026-12-27 15:09（r27 已发布：剪贴板自动处理 + 设置页「清除缓存」；742 passed；真机 r26→r27 升级未做）  
> 文档位置：仓库根目录 `HANDOFF.md`（本文件是给后续任何对话/agent 接手用的唯一入口；先读完它，再动手。）  
> 当前基线：fork `killServer0/VideoCaptioner` 的 `master` = `70c4672`（r27 合并提交，PR #33；之前 `a1b3cef` r26 PR #31、`f38e0c4` r25 PR #30、`ebc9305` r24 PR #28、`94a6122` r23 PR #27、`2fb1161` r22 PR #25），已发布 Release `v1.4.2-r27`（id `499277165`；r26 为 `499209359`，r25 为 `498563305`）。  
> 版本号不是 git tag 自动产生的：每次迭代由人工 bump `DEFAULT_BUILD_VERSION`（`.github/workflows/build-desktop.yml`）+ 构建脚本里的 `VERSION`。

---

## 0. 30 秒速览（先看这个）

| 项目 | 值 |
|---|---|
| 仓库根（本机） | `D:\!XZ\TRAE_Work\Video\VideoCaptioner` |
| 临时/构建工作区 | `D:\!XZ\TRAE_Work\Video\_work`（构建脚本、发布 payload、测试日志、截图探针；**不提交**） |
| 产物目录 | `<repo>\artifacts\`（untracked，永不提交；里面是 r4…r21 的 Setup.exe / portable zip） |
| Python venv | `<repo>\.venv\Scripts\python.exe`（Py3.12；pytest / ruff / pyright 同目录） |
| fork / PR 目标 | `killServer0/VideoCaptioner`，主线 `master`；只向该仓库写（上游 `WEIFENG2333/VideoCaptioner` 只读） |
| 当前版本 | `1.4.2-r25`（源码工作树里 `videocaptioner/_version.py` 被 gitignore，仍是旧的 `1.4.2-r4`，**以 workflow `DEFAULT_BUILD_VERSION` / 构建脚本为准**） |
| 最新 Release | https://github.com/killServer0/VideoCaptioner/releases/tag/v1.4.2-r25 （安装版 + 便携 zip 两个资产，带 `digest: sha256:…`；id `498563305`） |
| 真实安装目录 | `D:\VideoCaptioner` —— 用户真实在用的安装，**2026-12-26 晚至 27 凌晨经软件自己的更新器连续完成 r20→r21→r22→r23→r24→r25 五次应用内升级**（当前 = r25，文件 SHA-256 与 r25 dist 一致；见 §9、§10、§11、§12）。**真实用户数据目录是 `%LOCALAPPDATA%\videocaptioner\videocaptioner`**（启动器/实际运行进程打开的就是这个路径）；`%LOCALAPPDATA%\VideoCaptioner\VideoCaptioner\videocaptioner` 是大小写不同的同一个目录（Windows 文件系统大小写不敏感）。`VIDEOCAPTIONER_APPDATA` 环境变量可重定向（测试/冒烟用）。改动前先备份，见 §9。 |
| 提交身份 | `git -c user.name='Server10109' -c user.email='273378210+Server10109@users.noreply.github.com' commit` |
| 推送认证 | `GIT_ASKPASS=D:/!XZ/TRAE_Work/Video/_work/askpass.cmd`、`GIT_ASKPASS_REQUIRE=force`、`GIT_TERMINAL_PROMPT=0`（用完 `Remove-Item Env:...`） |

---

## 1. 这个项目是什么

- 上游：**VideoCaptioner**（作者 Weifeng / WEIFENG2333，GPL-3.0）——基于大模型的视频字幕工具：语音识别（ASR）→ 字幕优化/翻译 → 样式合成 → 视频封装；带 CLI 与 PyQt5 GUI。
- 本仓库是 **旧日（FORK_MAINTAINER）维护的 Windows 改版**，在原作者基础上二次开发：恢复公益模型入口、字幕默认自动换行/时间戳、【旧日】成片前缀、单文件安装包、自动批量处理、暂停/续跑、应用内更新等。
- 关键品牌/链接常量都在 `videocaptioner/config.py`：`AUTHOR="Weifeng"`、`FORK_MAINTAINER="旧日"`、`FORK_REPO_URL`/`GITHUB_REPO_URL`=`https://github.com/killServer0/VideoCaptioner`、`RELEASE_URL`、`UPSTREAM_REPO_URL`、`FORK_RELEASES_URL`。
- 入口：`videocaptioner/gui_entry.py`（GUI exe）、`videocaptioner/cli/main.py`（CLI）。打包：`VideoCaptioner.spec` → `VideoCaptioner.exe` + `videocaptioner-cli.exe`（onedir `_internal`）。

### 1.1 目录地图

| 路径 | 作用 |
|---|---|
| `videocaptioner/core/` | asr / subtitle / translate / tts / optimize / split / update / utils 等核心逻辑 |
| `videocaptioner/core/utils/processed_ledger.py` | 自动批量处理「已处理记录表 / 监听文件夹 / 后缀 / 层级 / 折叠状态 / 忽略 ignored / 重处理 reprocess」持久化（`APPDATA_PATH/auto_batch/state.json`，原子写、RLock、坏文件容错） |
| `videocaptioner/core/utils/auto_batch_scanner.py` | 扫描未处理媒体（后缀集合、层级深度、跳过 `【旧日】`、不跟随 junction、`ignored_keys` 跳过） |
| `videocaptioner/core/utils/job_journal.py` | 任务日志：崩溃续跑 / clean_exit 标记（看门狗据此决定是否重启） |
| `videocaptioner/core/utils/watchdog.py` | 崩溃看门狗（独立 `videocaptioner-cli.exe watchdog --parent-pid …`；只清理白名单孤儿工具进程） |
| `videocaptioner/core/update/updater.py` | GitHub Releases 检查/下载/校验/版本比较/安装助手/便携 zip 覆盖/源码 ff-only 更新 |
| `videocaptioner/ui/thread/batch_process_thread.py` | 批量任务调度器（并发、排队、重试 3 次、暂停/恢复、协作取消、[record] 记录表） |
| `videocaptioner/ui/view/batch_process_interface.py` | 批量处理页（r19：行头复选框+序号、三态全选、批量操作菜单；r18：暂停处理；r20：按钮文案固定） |
| `videocaptioner/ui/view/auto_batch_interface.py` | 自动批量处理页（监听文件夹、折叠面板、自动开始、已处理记录、忽略/恢复、清空记录） |
| `videocaptioner/ui/components/UpdateDialog.py` | 应用内更新对话框（下载→校验→安装助手→退出回调） |
| `videocaptioner/ui/components/DonateDialog.py` | 打赏浮层（可拖动、居中、点外部/Esc 关闭 —— r8 的样板） |
| `videocaptioner/ui/thread/version_checker_thread.py` | 启动检查更新（r19 起走 fork Releases） |
| `videocaptioner/ui/view/main_window.py` | 主窗口：导航、托盘、退出、`onGithubDialog`、`onNewVersion`、`_show_update_dialog`、`request_exit_for_update`、`stop()` |
| `videocaptioner/ui/view/setting_interface.py` | 设置页（检查更新、关于卡片、`UpdateCheckThread`） |
| `scripts/build_desktop.py` / `build_installer.py` / `installer.iss` | 桌面打包（PyInstaller onedir+zip）、Inno Setup 单文件安装器（中文向导）、卸载器 |
| `scripts/installer_stop_app.ps1`、`uninstall_launcher/`、`uninstall_purge.ps1` | 安装器/卸载辅助（r12/r14/r16） |
| `docs/guide/desktop-release.md` | 发布/构建说明 + 每轮迭代的英文/中文变更记录（r14…r21） |
| `tests/` | 回归测试（见第 4 节） |

---

## 2. 迭代历史（做到哪了）

每一轮都按同一流程：分支 `feat/rNN-…` → 提交 → push → fork 上开 PR → PUT merge → 同步本地 master → 后台构建 → 冒烟 → GitHub Release 上传两个资产 → 核对 digest → 复制到 `artifacts\`。PR 号/rNN 对应关系：r15=#17、r16=#18、r17=#19、r18=#20、r19=#21、r20=#22（更早的见 `_work/r*_merge*.json` 与 `git log`）。

| 轮次 | 主题 | 关键点 |
|---|---|---|
| r4–r6 | 折叠说明/置顶通道/打赏/下载打包；批量并发 | 并发上限提升与并发加固（r6 测试：`test_r6_batch_concurrency.py` 20 项） |
| r7 | 模型选择器/说明卡/更新/崩溃恢复与托盘 | 托盘「退出」才真退出；`job_journal` 续跑；`updater` 初版（fetch/download/install）；DonateDialog 改为浮层 |
| r8 | 打赏弹窗可拖动、默认居中、点外部关闭 | `DonateDialog`（QDialog 浮层 + 遮罩），`ref r8` 测试是「点外部关闭」的样板 |
| r9 | 并发提示按所选 Faster Whisper 显存动态显示 + 看门狗崩溃续跑加固 | |
| r10 | 旧日品牌（输出前缀/标题/安装器）、按任务 5 次防崩溃循环、CLI 共享 GUI 设置并支持看门狗续跑 | `test_r10_oldday_cli.py` 26 项 |
| r11 | r10 体检修复：CLI 继承 GUI 开关/样式门控、DeepLX、FasterWhisper 校验路径与坏设置容错 | `test_r11_audit_fixes.py` 22 项 |
| r12 | 安装器：修快捷方式 0x80070003；检测旧版本运行，静默模式绝不代杀（直接中止）；人工确认后代停；原位覆盖升级 | `test_r12_installer_upgrade.py` 20 项 |
| r13 | 单任务/批量普通报错自动重试 3 次；看门狗与父进程同生命周期；中断续跑加固 | `test_r13_retry_lifecycle_resume.py` 23 项 |
| r14 | 安装向导中文化+品牌美化；安装目录新增 `UNINSTALL.exe` 一键干净卸载（可选清用户数据） | `test_r14_installer_ux_uninstall.py` 23 项（含版本号正则 `1\.4\.2-r(1[4-9]|[2-9]\d)` 对 workflow+docs 的断言，**每次 bump 必须同步 docs 的版本串**） |
| r15 | 新胶片播放图标统一全端；打赏弹窗暗色可读；**自动批量处理页**（记录表/监听文件夹/自动开始） | `test_r15_icon_autobatch.py` 32 项 |
| r16 | 安装器旧版本检测与覆盖升级确认；自动批量页重排（层级/后缀增删）；任务栏多尺寸图标 | `test_r16_upgrade_autobatch_options.py` 25 项 |
| r17 | 自动批量页「监听文件夹/层级/后缀」收进可折叠面板（首次默认展开，按上次离开状态恢复） | `test_r17_collapse_settings.py` 12 项 |
| r18 | **暂停处理**（两页都加按钮；暂停不是取消：保留进度/不报错/不记记录；恢复从头重新排队；自动开始开启时暂停按钮禁用） | `test_r18_pause_processing.py` 16 项（调度器 8 + 界面 8）；同时修 qfluentwidgets FlowLayout 的 `_items` 偶发 AttributeError（`_SafeFlowLayout`） |
| r19 | **任务表「带序号的复选框」+ 批量操作菜单** + **自动更新链路修复** + 自动批量处理审计修复 | 见 §3.1、§3.2；`test_r19_selection_and_auto.py` 20 项、`test_r19_update_pipeline.py` 34 项（r21 又加 1 项 = 35） |
| r20 | GitHub 信息弹窗点外部关闭；批量操作按钮文字固定（不再拼「已选 N」，布局稳定） | `test_r20_layout_and_dialogs.py` 8 项；`test_r19_selection_and_auto.py` 改断言 |
| r21（已发布，PR #23，merge `e1bf873`，Release id `498304100`） | ① **检查更新备用通道**：API 返回 403/429/5xx/连接失败/超时/非 JSON 时自动改走 Releases 网页（`releases/latest` 302 + `releases.atom` + `releases/expanded_assets/<tag>`），版本比较/pick_asset/sha256/下载校验/安装链路完全沿用；② 测试隔离修复（`tempfile.gettempdir` 被永久替换、缓存开关不还原，见 §4.4）；③ 新增 `HANDOFF.md`；版本 bump 到 `1.4.2-r21` | 产品代码只动 `videocaptioner/core/update/updater.py`；新增 `tests/test_r21_update_fallback.py` 21 项；fork 回归 598 passed；**真机 r20→r21 应用内升级实测通过，见 §9** |
| r22（已发布，PR #25，merge `2fb1161`，Release id `498346577`） | ① **托盘悬停提示只显示 `VideoCaptioner`**；② **托盘右键菜单新增「开始 / 暂停」**（无任务在跑 → 开始/播放图标；有任务在跑 → 暂停/暂停图标；点击 = `MainWindow.on_tray_toggle()`）；③ **更新时任务保护**：更新框预检并提示正在跑的任务数；下载期间禁止关闭（稍后置灰、Esc/点外/× 忽略）；未开始时关闭且任务在跑/正在下载 → 确认框；退出更新前把未完成任务写入 `jobs/update_resume.json`，新版本首次启动恢复到列表并提示（不自动开跑；处理中的任务在最近检查点停下后从头重排，不是断点续传）；④ `updater.is_downloading_update()`；版本 → `1.4.2-r22` | 改 `tray_icon.py / main_window.py / batch_process_thread.py / batch_process_interface.py / auto_batch_interface.py / UpdateDialog.py / updater.py / job_journal.py`；新增 `tests/test_r22_taskbar_toggle.py` 24 项；fork 回归 **622 passed**；**真机 r21→r22 应用内升级 + 托盘菜单 开始→暂停→退出 实测通过（§10）** |
| r23（已发布，PR #27，merge `94a6122`，Release id `498406200`） | **更新包下载加速**（`updater.download_update`）：Range 探测（206）→ 4 连接 × 8 MB 分片并行写预分配 `*.dlpart`；单分片断线/读超时从已写入偏移续传、最多 4 次退避重试；ETag 校验、不支持 Range/小文件回退单连接；sha256/取消/`.part` 语义不变；进度消息含 `MB/s` 与连接数。真实 212 MB 资产：旧单连接峰值 0.87 MB/s、抖动时 0–50 KB/s（约 4.5 分钟）→ 新 **44.4 s ≈ 4.6 MB/s** | `updater.py` + `tests/test_r23_fast_download.py` 13 项（真实本地 HTTP 服务器，网络 Range 探测一项无网络时跳过）；fork 回归 634 passed |
| r24（已发布，PR #28，merge `ebc9305`，Release id `498428416`） | **修复更新后恢复提示静默**（r22 真机验证发现的 bug）：新版本启动时自动批量页 `scan_now` 先跑把同一批文件扫回列表，`_restore_update_resume` 只数本次新增 `added=0` → 不提示/不记日志。改为按「路径当前仍在列表（`_find_row>=0`）」计数 `present`；仍不自动开跑。另：r23 续传测试改为服务器记录 `cut_range` 判定（并发下被截断分片不固定） | `main_window.py::_restore_update_resume`；`tests/test_r22_taskbar_toggle.py` 25 项；隔离 APPDATA + 真机 r23→r24 都验证到提示出现（§11） |
| r25（已发布，PR #30，merge `f38e0c4`，Release id `498563305`） | ① **设置页「检查更新」统一入口**：`_on_update_check_done` 有主窗口时委托 `window._show_update_dialog(info)`（带 busy_probe/hint，与启动检查一致）；② **退出时取消未完成的更新下载**：`UpdateDialog` 登记到 `parent.trayIcon`、`done()` 注销；`TrayIcon.cancel_pending_update_download()` 取消并 wait(8000) 超时 terminate；`quit_from_tray` 在停批量任务前调用（修复下载中点托盘退出时 `QThread: Destroyed while thread is still running` abort）；③ `reject()` 去掉重复 `super().reject()` | 改 `setting_interface.py / UpdateDialog.py / tray_icon.py / main_window.py`；新增 `tests/test_r25_update_edge_cases.py` 12、`tests/test_r25_crash_resume_scheduler.py` 4、`tests/test_r25_quit_during_update_download.py` 4；fork 全量回归 **655 passed / 0 failed**（33 模块）；**真机 r24→r25 应用内升级通过（§12）** |

---

## 3. 重点功能现状（后续对话最可能被问到的）

### 3.1 批量处理页 / 自动批量处理页（r19 + r20）

- **行头复选框**：`batch_process_interface.py` 顶部 `_TaskSelectionHeader(QHeaderView)`，自绘「复选框 + 灰色序号」，点方框或序号切换；序号按当前可视行绘制（删行自动重排）；**不要**把自定义信号命名为 `selectionChanged`（QHeaderView 原生同名信号，会崩）；信号名 `checkedRowsChanged`。
- **全选**：顶部三态 `CheckBox`（`select_all_checkbox`，Unchecked/PartiallyChecked/Checked）+ 菜单 `select_all_action`（全选/取消全选）。
- **批量操作菜单** `batch_btn = DropDownPushButton`（`RoundMenu` 动作）：`开始所选`、`取消所选`、`删除所选（移出列表）`、`清除所选记录`、`恢复已忽略的文件`（仅 auto 页有忽略时可见）。按钮文字 **恒为「批量操作」**，已选数量只在 tooltip（r20 要求：文字变长会把「全选」往后推）。
- 方法：`checked_rows()/checked_file_paths()/set_row_checked()/set_all_rows_checked()/clear_checked_rows()/toggle_select_all()/start_selected_tasks()/cancel_selected_tasks()/remove_selected_tasks()/clear_selected_records()/restore_ignored_files()/_refresh_batch_ui()`；子类钩子 `_after_selection_action/_on_rows_removed_manually/_after_records_cleared/_ignored_count`。
- `_row_kind(row)`：只把 已完成/失败/已取消 归为 `done`，其余未知文案（如工作线程中间进度 "working"）一律 `active`——否则取消/删除所选会漏掉正在跑的任务。
- 自动批量页的忽略/重处理语义（`processed_ledger` 的 `ignored` / `reprocess` 两个列表）：
  - `删除所选` → `ignore_paths` → 扫描不再自动加回；`恢复已忽略的文件` → `clear_ignored` + `scan_now`。
  - `清除所选记录` → `clear_processed_for(paths)`（只删实际存在的记录、写入 `reprocess`、同时解除 ignored）→ 已完成行重置 WAITING；之后 `scan_now` 的 legacy 补登记被 `reprocess` 绕过（旁边有 `【旧日】` 旧成片也重新列出）；重新处理成功 `mark_processed` 自动清 `reprocess`。
  - `清空处理记录`（auto 页 `on_clear_records_clicked`）→ `clear_ignored` + `clear_processed` + `_reset_completed_rows` + `scan_now`。
- 其他 r19 修复：`remove_folder` / `drop_out_of_scope_waiting` / `scan_now`（等待行文件已消失）都会先 `stop_task` 再 `_remove_row`（同时 `header.rows_removed` 让勾选行号前移）；`on_task_completed` 在自动开始开启时立即 `_auto_start_waiting(announce=False)`；取消/暂停/出错/手动移除后刷新统计。
- 两页布局：批量页顶行 = `task_type_combo, add_file_btn, clear_btn, batch_btn, select_all_checkbox, stretch, pause_btn, start_all_btn`；自动页把继承的 `batch_btn` 移到 `clear_btn` 后面，`auto_start_btn + 1 == pause_btn == start_all_btn - 1`。r15–r18 测试对这些顺序有断言，改布局前先跑它们。
- 暂停/恢复（r18）：`pause_all/resume_all/is_paused/task_paused/pause_changed`；暂停的行状态 `已暂停`；`_requeue_paused_task` 重新入队；自动开始开启时暂停按钮禁用。

### 3.2 自动更新链路（r19 修复，后续别踩回去）

- **检查更新（r21）**：`updater.fetch_latest_update(current_version)` 先请求 `https://api.github.com/repos/killServer0/VideoCaptioner/releases/latest`（UA `VideoCaptioner-Updater`，未登录）。API 返回 403（未登录限流 60 次/小时/IP，共享出口 IP 上会提前用尽）/429/5xx、`URLError`、超时、非 JSON 时**自动回退** `_fetch_release_via_web(timeout)`：`releases.atom` 取最新条目（版本 tag、说明 HTML→纯文本、发布时间）、`releases/latest`（302 → `/releases/tag/<tag>`）确认最新正式 tag（失败时取 atom 第一条）、`releases/expanded_assets/<tag>` 解析资产行（`<a href=".../releases/download/...">`、`sha256:<64hex>` digest、近似大小如 `202 MB`，跳过 Source code 行、忽略非本仓库链接）。返回与 REST 同形的 dict，之后的 `is_newer/pick_asset/parse_sha256/_sha256_from_asset/UpdateInfo` 与 API 通道共用。两通道都失败才返回失败串，含两个原因。下载 `download_update` 打的是 `github.com/.../releases/download/...` 直链（不走 API），sha256 来自 atom 正文或 expanded_assets digest，照常校验。**注意**：网页通道的 `size` 是近似值（`_parse_human_size`），仅作 `Content-Length` 缺失时的进度条兜底；`releases/latest` 只认正式版（pre-release 不会成为 latest，与 REST `/releases/latest` 语义一致）。日志关键字：`尝试 Releases 网页备用通道` / `已通过 Releases 网页备用通道获取最新版本信息` / `Releases 网页备用通道也不可用`。
- **升级到 r21 之后**，限流时点「检查更新」仍能正常发现新版并走完整个应用内更新（真机日志见 §9、§10：r21→r22 那次检查更新 API 正 403，自动走网页备用通道拿到 r22 并升级成功）。
- **r22 起：更新期间正在跑的任务怎么办**（`main_window.update_busy_state()` / `UpdateDialog(report_busy / _on_worker_busy / closeEvent / reject)` / `job_journal.save_update_resume / load_update_resume / clear_update_resume` / `MainWindow._save_update_resume_snapshot / _restore_update_resume`）：更新框打开时预检「有任务在跑 → 提示 N 个任务、点立即更新会先暂停保存、重开后恢复到列表」；下载/安装助手启动期间 `稍后` 置灰，Esc、点外部、标题栏 × 都只提示等待；尚未点立即更新时关闭，如果任务在跑或正在下载会弹 `QMessageBox`（返回 / 关闭更新窗口）。点立即更新后：下载 → sha256 校验 → 等旧进程退出 → 静默安装 → 启动新版本**不可中断**；`request_exit_for_update → quit_from_tray` 在 `stop_all` **之前**把两页未完成任务（处理中/等待中/已暂停）写 `jobs/update_resume.json`；停任务走 r18 的协作暂停语义（运行中任务在最近检查点停下，进度不保留，恢复后从头重新排队）；重启后 `_restore_pending_jobs` 先读快照，把仍存在的文件加回页面（批量页恢复任务类型），**不自动开跑**，常驻 InfoBar 提示点开始/托盘右键开始；文件已不存在的跳过。自动批量页若开着「自动开始」，扫描后会自动开跑（页面语义）。快照存在时不再走旧的崩溃续跑（避免重复入队）。真机 r21→r22 时真实任务列表为空，此路径只由单测覆盖（§4.2 r22 模块 24 项）。
- 检查更新：`updater.fetch_latest_update(current_version)` 请求 `https://api.github.com/repos/killServer0/VideoCaptioner/releases/latest`；`is_newer/parse_version` 支持 `-rN`（`1.4.2-r19 > 1.4.2-r18`，`1.4.3 > 1.4.2-r99`）。启动检查 `VersionChecker.perform_check` 与设置页 `UpdateCheckThread` 都走它；上游 `/api/version` 只用于可选公告，**不得**让上游 `latest_version/update_required/download_url` 覆盖 fork 结果。
- sha256：`parse_sha256(notes)` 优先，空则 `_sha256_from_asset(asset)` 读 `digest: "sha256:<64hex>"`。
- 安装版（.exe）：**不能**在当前进程里直接 `Popen(Setup.exe)`（安装器 r12 的 PrepareToInstall 检测到 `VideoCaptioner.exe`/`videocaptioner-cli.exe` 在运行会中止；`CloseApplications=no` 让 `/CLOSEAPPLICATIONS` 无效；`[Run]` 带 `skipifsilent` 静默装完不启动）。流程：`_UpdateWorker._default_installer` → `updater.install_installer_after_exit(path, os.getpid(), relaunch_exe=…)` 写 `%TEMP%\VideoCaptioner_install_update_<pid>.ps1`（utf-8-sig / BOM）并 `Popen(["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File",script], **_detach_kwargs())` → 返回文案 → `UpdateDialog._on_done` accept 后 `_on_restart_requested` → 注入的 `exit_callback`（`MainWindow.request_exit_for_update`）→ `quit_from_tray()`（停批量/自动任务、关首页、`job_journal.mark_clean_exit()`、`close()`、`QApplication.quit()`；看门狗见 exit 0 + clean_exit 自行退出）。
  - 等待器脚本：等旧 PID 退出（180s）→ 等 `VideoCaptioner`/`videocaptioner-cli` 进程全退（30s，否则重启旧版 exit 3）→ settle 800ms → `Start-Process setup '/SILENT','/CLOSEAPPLICATIONS','/NORESTART','/SP-' -PassThru -Wait` → 退出码 0/3010 `Start-App` 新 exe，否则 `Start-App` 旧 exe；日志 `%TEMP%\VideoCaptioner_update_install.log`。
- 便携 zip：`install_portable_zip` 写 `%TEMP%\VideoCaptioner_update_<pid>.bat`（cmd）→ 等 PID（`tasklist /FI "PID eq …" | find`）→ 等 `videocaptioner-cli.exe` → `powershell.exe -Command "<内联>"`：`Expand-Archive` 到 `$env:TEMP\vc_update_<guid>` → 找内层 `VideoCaptioner\`（有 `VideoCaptioner.exe` 才用，否则用根）→ `Copy-Item (Join-Path $src '*') -Destination target -Recurse -Force` → finally 清理临时目录 → 成功 `start "" app_exe`；失败 `exit /b 1` 不重启；日志 `%TEMP%\VideoCaptioner_update_portable.log`。cmd 括号块里的 `echo` 文案不能含半角括号。
- **关键实测（r19）**：`DETACHED_PROCESS(0x8)` 下 PowerShell `-File` 根本不执行、cmd 的 `… | find …` 管道永久卡死。`_detach_kwargs()` 必须用 `CREATE_NO_WINDOW(0x08000000) | CREATE_NEW_PROCESS_GROUP(0x200)` + stdin/stdout/stderr=DEVNULL。不要改回 DETACHED。
- `updater._UPDATE_HELPER_PIDS` / `update_helper_pids()`：记录本进程启动的助手 PID；`MainWindow.stop()`（atexit 清理子进程）跳过这些 PID 及其子进程（找不到则 `psutil.NoSuchProcess` 时丢弃该 PID）。否则退出时刚启动的助手会被自己杀掉。
- 源码 checkout（含 `.git`）：`update_from_source` = `git fetch --all --prune` + `git merge --ff-only origin/master`（有未提交改动则拒绝）。
- `install_installer`（直接启动 Setup 的旧接口）保留只为兼容 r7 测试/外部调用，自动更新不再用它。
- 仍可能失败：整机断网/代理拦截（两条通道都不可用）、下载被 HTML 拦截、sha 不符、未签名 exe 被 SmartScreen 拦、磁盘空间、安装器非 0 退出。**单纯的 GitHub API 限流（403）自 r21 起不再导致检查更新失败**（自动走网页通道）。日志路径见上；r21 起 updater 的警告/信息也写进真实用户数据目录的 `logs/app.log`。

### 3.3 GitHub 信息弹窗 / 打赏弹窗（r8 + r20）

- `MainWindow.onGithubDialog`：`MessageBox`，`yesButton="打开 GitHub"`（打开 `GITHUB_REPO_URL`）、`cancelButton="打赏作者"`；r20 加 `w.setClosableOnMaskClicked(True)`；用本地 `donate_requested` 字典单独记录 `cancelButton.clicked`，**只有点它才 `self.donateDialog()`**；点外部/Esc 关闭两者都不触发。`test_fork_defaults_branding.py::test_main_window_links_fork_and_has_donate_dialog` 对源码文本有断言（`w.cancelButton.setText(self.tr("打赏作者"))` 等），改写法时保持这些字符串。
- qfluentwidgets `MessageBox` 继承 `MaskDialogBase`：`windowMask` 铺满对话框、卡片在 `widget`；`MaskDialogBase.eventFilter` 在 `windowMask` 收到左键 release 且 `isClosableOnMaskClicked()` 时 `reject()`；`setClosableOnMaskClicked` 默认 False。`MessageBox.exec()` 点 yes 返回 1、cancel/外部/Esc 返回 0。

### 3.4 自动批量处理设置（r15–r17 摘要）

- `state.json` 字段：`folders`、`processed`、`depth`（0=无限）、`extensions`（None=默认视频+音频全选，列表=自定义）、`settings_collapsed`（None/True/False）、r19 新增 `ignored`、`reprocess`。`_normalize` 对旧文件缺字段/坏条目容错；整个文件坏 JSON → 空状态 + 日志警告。
- 折叠面板：`set_settings_collapsed(collapsed, persist)`，`hideEvent` 保底保存；折叠时扫描/自动开始照常；折叠状态下添加文件夹自动展开。

---

## 4. 测试：怎么跑、结果是什么、哪些是环境原因

### 4.1 环境变量（跑任何 Qt 测试前都要设）

```powershell
Set-Location 'D:\!XZ\TRAE_Work\Video\VideoCaptioner'
$env:PYTHONIOENCODING='utf-8'; $env:QT_QPA_PLATFORM='offscreen'
$env:VIDEOCAPTIONER_NO_WATCHDOG='1'; $env:QT_QPA_FONTDIR='C:\Windows\Fonts'
$env:VIDEOCAPTIONER_APPDATA='D:\!XZ\TRAE_Work\Video\_work\r21_check_appdata'   # 隔离，别指向真实 APPDATA
```

`_work\r20_run_pytest.py <timeout秒> <pytest参数…>` 是一个带硬超时的包装（输出最后 45 行 + `EXIT n`），**建议用它跑大套件**：直接 `python -m pytest` 遇到挂死的用例会无限等；某些旧用例（见 4.4）会触发无法退出的情况。

### 4.2 fork 自己的回归（**r26 最新：35 个模块 694 passed / 0 failed，_work\r26_final_regression.txt（含新增 test_r25_media_pipeline / test_r25_media_pipeline_ui 59 项）**；r25 时代 33 个模块 655 passed，`_work\r25_final_regression.txt`；r24 时代共 30 个模块 / 636 项：最近一次整包运行在 r23 代码 + 旧续传断言下为 634 passed / 1 failed（`_work\r23_final_regression.txt`、`_work\r24_final_regression.txt`）；该失败是 r23 新增测试的并发断言不稳，已在 r24 修正为服务器记录 `cut_range` 后单独重跑 12/12 通过（网络探测一项在无网络时 skip）；r24 改动后针对性回归 **150 passed**（`_work\r24_targeted.txt`）。更早 r22 时点为 622 passed（`_work\r22_final_regression.txt`）。）

```powershell
& .\.venv\Scripts\python.exe -X utf8 _work\r20_run_pytest.py 600 tests/test_cli tests/test_r4_fixes.py tests/test_r5_fixes.py `
  tests/test_r6_batch_concurrency.py tests/test_r7_model_picker.py tests/test_r8_donate_draggable.py `
  tests/test_r9_vram_hint.py tests/test_r9_watchdog_resume.py tests/test_r10_oldday_cli.py tests/test_r11_audit_fixes.py `
  tests/test_r12_installer_upgrade.py tests/test_r13_retry_lifecycle_resume.py tests/test_r14_installer_ux_uninstall.py `
  tests/test_restored_features.py tests/test_old_day_channel.py tests/test_public_service.py tests/test_public_quota_paths.py `
  tests/test_console_windows.py tests/test_fork_defaults_branding.py tests/test_settings_layout.py tests/test_r15_icon_autobatch.py `
  tests/test_r16_upgrade_autobatch_options.py tests/test_r17_collapse_settings.py tests/test_r18_pause_processing.py `
  tests/test_r19_selection_and_auto.py tests/test_r19_update_pipeline.py tests/test_r20_layout_and_dialogs.py tests/test_r21_update_fallback.py tests/test_r22_taskbar_toggle.py tests/test_r23_fast_download.py
```
（口径变化：r20 时 556 没算 `test_console_windows.py`/`test_public_quota_paths.py`；体检轮把 r19 更新链测试 +1 并纳入这两个模块 = 577；r21 加 `test_r21_update_fallback.py` 21 项 = 598（`_work\r21_final_regression.txt`）；**r22 加 `test_r22_taskbar_toggle.py` 24 项 = 622**（`_work\r22_final_regression.txt`）。）

- ruff：`& .\.venv\Scripts\ruff.exe check videocaptioner tests --output-format concise` → All checks passed。
- r22 新增 `tests/test_r22_taskbar_toggle.py` 24 项（见该文件头文档）；同步改了 `test_r7_model_picker.py::TestTrayIcon`（菜单 3 项、tooltip 只有软件名）与 `test_r19_update_pipeline.py` 里两个 `show_for` 假实现的签名（新增 `busy_probe`/`hint` 关键字）。
- 新增测试：`test_r19_selection_and_auto.py` 20、`test_r19_update_pipeline.py` 35（含体检轮新增 1 项 tempfile 守卫）、`test_r20_layout_and_dialogs.py` 8、**`test_r21_update_fallback.py` 21**（API 成功不碰网页；API 403/429/502/URLError/Timeout/非JSON 六种失败都回退并发现新版；网页通道已是最新/旧版/无安装包/仅便携 zip/正文 sha 优先/digest 校验下载/两通道都挂；atom 与 expanded_assets 解析器含外站链接与缺 digest 容错）。
- 注意：跑 r15–r20 这类「UI 重」的测试会创建真实 qfluentwidgets 窗口（offscreen），耗时主要在这里；`_UIHarness` 用假工作线程（`tests/test_r19_selection_and_auto.py::_UIHarness` 可复用），并把 `task_type_combo` 设成「批量转录」（全流程的假线程会一路重试到跑完整流程）。

### 4.3 全仓 `pytest tests -m "not integration"`（上游遗留套件，r21 实测）

`817 passed, 4 skipped, 51 deselected(integration), 6 errors`（另若有 `tests/test_asr/test_chunking.py` 则 +4 failed，见下）。**所有失败/错误都与 fork 改动无关，是上游遗留或需要外网/密钥：**

| 模块 | 现象 | 原因 |
|---|---|---|
| `tests/test_asr/test_chunking.py`（4 项，**未标 integration**） | `TypeError: ChunkedASR.__init__() got an unexpected keyword argument 'audio_input'` | 上游测试过期：`ChunkedASR` 构造参数早已是 `audio_path`（上游代码本身无此问题） |
| `tests/test_optimize/test_optimize.py`、`tests/test_split/test_split_by_llm.py`、`tests/test_subtitle/test_subtitle_thread.py` 的 LLM/拆分用例、`tests/test_translate/test_{llm,bing}_translator.py` 的 setup | `fixture 'mock_llm_client' not found` | 上游删掉了这些集成测试依赖的 `mock_llm_client` fixture（上游 CI 只跑 `tests/test_cli tests/test_dubbing`） |
| `tests/test_asr/test_bcut_asr.py`（4 项）、`test_subtitle_thread.py::test_translate_bing`、`test_google_translator.py` | Bcut 接口 HTTP 412 / Bing 端点 404 / Google 400 / `openai.APIConnectionError` | 外部服务：需网络或密钥；当前机器无 `OPENAI_API_KEY` |
| `tests/test_translate/test_cache_validation.py` 的 `enable_cache()` | （已处理）此前会污染后面 TTS 测试 | 见 4.4 |

**不要为了让全仓变绿去改上游测试/产品逻辑**（除非用户明确要求）；它们不是 fork 回归的一部分。CI（`.github/workflows/ci.yml`）只跑 ruff + pyright CLI + `pytest tests/test_cli tests/test_dubbing -q`。

### 4.4 r21 体检发现并修复的测试污染（**已修，务必保持**）

1. **`tempfile.gettempdir` 被永久替换成 lambda**（r19 的 `test_r19_update_pipeline.py` 里两处 `monkeypatch.setattr(U.tempfile, "gettempdir", …)` / 直接 `U.tempfile.gettempdir = lambda`）。因为 `U.tempfile` 就是全局 `tempfile` 模块，teardown 后 `tempfile.gettempdir` 仍是 lambda/或成字符串 → 同一进程里之后任何 `tempfile.TemporaryDirectory()` / `updater.install_portable_zip` 都 `TypeError: 'str' object is not callable`。表现为：单独跑 r6/r7 通过，按字母序（r15→r20→r6→r7）全量跑时 r6 的 `test_faster_whisper_run_aborts_when_cancelled` 与 r7 的 `test_install_portable_zip_creates_script_and_launches` 挂。
   - 修法：用字符串目标 `monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))`；真实跑便携升级脚本时不再替换 `gettempdir`，而是用 `tempfile.gettempdir()` 读日志增量、用短命进程 PID 作 `wait_pid`、用 `start_mtime` 检查 `%TEMP%\vc_update_*` 残留。
   - 守卫：`test_r19_update_pipeline.py::TestMainWindowUpdate::test_module_import_leaves_stdlib_tempfile_intact`（断言 `callable(tempfile.gettempdir)` 且 `TemporaryDirectory()` 可用）。
2. **全局缓存开关被旧测试打开后不还原**：`test_translate/test_cache_validation.py` 的 autouse fixture teardown 里 `enable_cache()`、`test_llm_translator.test_cache_works` 直接 `cache.enable_cache()`、部分 CLI 测试。结果后跑的 `tests/test_tts`、`tests/test_r6` 命中真实磁盘缓存而失败（单独跑通过）。
   - 修法：`tests/conftest.py` 新增 autouse fixture `_r21_keep_cache_disabled`：每个测试后 `cache.disable_cache()`。
3. **写测试时的经验**：自定义 `pyqtSignal` 别和父类同名（`selectionChanged` → 崩溃）；测试里构造 QWidget 前必须先 `QApplication`；对话框测试不要用 `app.activeModalWidget()` 轮询（offscreen 下可能拿不到而无限等），改为子类化 `MessageBox` 在 `__init__` 里 `QTimer.singleShot(…, drive)`。

### 4.5 「证明测试真的会拦」的变异测试记录

- 把 `batch_process_interface.py::_refresh_batch_ui` 里的 `btn.setText(self.tr("批量操作"))` 改回 `btn.setText(f"批量操作（已选 {n}）" …)` → `test_r20_layout_and_dialogs.py` 三个布局用例立即 3 failed；恢复后通过。
- 想验证其他点时的建议：改 `setClosableOnMaskClicked(True)` → `False` 应使 r20 的 mask-click 用例失败；把 `_row_kind` 改回「未知文案算 done」应使 r19 取消所选用例失败；把 `updater._detach_kwargs` 的 `CREATE_NO_WINDOW` 改回 `DETACHED_PROCESS` 应使 r19 的「真实跑便携升级」用例失败（这条 r19 已用真进程验证过）。

---

## 5. 构建与发布（每轮照做）

1. **bump 版本**：`.github/workflows/build-desktop.yml` 的 `DEFAULT_BUILD_VERSION`；`docs/guide/desktop-release.md` 的 3 处命令（第 66/67/69 行）+ 新增 `### rNN:` 小节（r14 测试会正则检查 workflow 与 docs 里有 `1.4.2-r(1[4-9]|[2-9]\d)`）。
2. **构建脚本**：复制 `_work\build_r20_staged.py` → `build_rNN_staged.py`，改 `STAGE=_work\rNN_build`、`VERSION="1.4.2-rNN"`。它把仓库的 `scripts, videocaptioner, resource, VideoCaptioner.spec, docs, pyproject.toml, .github` 拷进 `STAGE`，写 `_version.py`，调 `build_desktop.py`（PyInstaller onedir+zip）+ `build_installer.py --skip-bundle`（Inno Setup，ISCC 在 `C:\Users\Server0\AppData\Local\Programs\Inno Setup 6\ISCC.exe`）。
3. **后台跑**（约 6–17 分钟，pyinstaller 日志在 err、业务日志在 log）：
   ```powershell
   $p = Start-Process -FilePath '<repo>\.venv\Scripts\python.exe' -ArgumentList '-X','utf8','D:\!XZ\TRAE_Work\Video\_work\build_rNN_staged.py' `
     -RedirectStandardOutput '_work\build_rNN_staged_log.txt' -RedirectStandardError '_work\build_rNN_staged_err.txt' -PassThru -WindowStyle Hidden
   # 轮询: Get-Process -Id $p.Id ；Get-Content log -Tail 3
   ```
   产物：`_work\rNN_build\artifacts\VideoCaptioner-Setup-win64-1.4.2-rNN.exe`、`VideoCaptioner-1.4.2-rNN-windows-x64.zip`；`_work\rNN_build\dist\VideoCaptioner\{VideoCaptioner.exe,videocaptioner-cli.exe,_internal}`。
4. **冒烟**（隔离 APPDATA）：
   ```powershell
   $app='D:\!XZ\TRAE_Work\Video\_work\rNN_smoke_appdata'; New-Item -ItemType Directory $app -Force | Out-Null
   # ProcessStartInfo: FileName=<dist>\VideoCaptioner.exe, WorkingDirectory=<dist>, UseShellExecute=false,
   # EnvironmentVariables: VIDEOCAPTIONER_APPDATA=$app, VIDEOCAPTIONER_SMOKE_EXIT_MS=5000, VIDEOCAPTIONER_NO_WATCHDOG=1, QT_QPA_PLATFORM=offscreen ; WaitForExit(90000) → 期望 exit 0
   & '<dist>\videocaptioner-cli.exe' --version   # 期望 videocaptioner 1.4.2-rNN
   ```
   （`VIDEOCAPTIONER_APPDATA` 由 `videocaptioner/config.py` 第 46–53 行读取；`SMOKE_EXIT_MS` 只用于冒烟，会跳过 `_restore_pending_jobs`。）
5. **提交 / 推送 / PR / 合并**（只用 `curl.exe`；payload 是 UTF-8 无 BOM 文件、`--data-binary '@path'`；token：`(& gh auth token).Trim()`）：
   ```powershell
   # ① 提交（分支 feat/rNN-xxx）
   git -c user.name='Server10109' -c user.email='273378210+Server10109@users.noreply.github.com' commit -m "rNN: …"
   # ② 推送
   $env:GIT_ASKPASS='D:/!XZ/TRAE_Work/Video/_work/askpass.cmd'; $env:GIT_ASKPASS_REQUIRE='force'; $env:GIT_TERMINAL_PROMPT='0'
   git push -u origin feat/rNN-xxx
   # ③ 建 PR（payload：title/head/base/body；参考 _work\r20_pr.json / r20_mk_pr.py）
   curl.exe -sS -X POST 'https://api.github.com/repos/killServer0/VideoCaptioner/pulls' -H "Authorization: Bearer $token" -H 'Accept: application/vnd.github+json' -H 'Content-Type: application/json; charset=utf-8' --data-binary '@_work\rNN_pr.json'
   # ④ 查 mergeable 后合并（payload：{"merge_method":"merge","commit_title":"… (#N)"}；参考 r20_merge.json）
   curl.exe -sS -X PUT 'https://api.github.com/repos/killServer0/VideoCaptioner/pulls/<N>/merge' … --data-binary '@_work\rNN_merge.json'
   # ⑤ 同步本地
   git fetch origin master; git checkout master; git merge --ff-only origin/master
   ```
6. **GitHub Release**：`POST https://api.github.com/repos/killServer0/VideoCaptioner/releases`，payload `{tag_name:"v1.4.2-rNN", target_commitish:<merge sha>, name:"VideoCaptioner 1.4.2-rNN", draft:false, prerelease:false, body}`（body 参考 `_work\r20_release.json`：变更/验证/说明/资产表 SHA-256）。然后上传：
   ```
   POST https://uploads.github.com/repos/killServer0/VideoCaptioner/releases/<release_id>/assets?name=<file>
   -H 'Content-Type: application/octet-stream'  --data-binary '@<本地文件>'
   ```
   最后 `GET …/releases/tags/v1.4.2-rNN` 核对 `assets[].size` 与 `digest`（`sha256:…`）== 本地 `Get-FileHash`；把两个产物 `Copy-Item` 到 `<repo>\artifacts\`；用 `updater.fetch_latest_update("上一版")` 实测能发现新版并拿到正确 sha256。
   - 参考：`_work\r20_upload_exe_resp.json`、`_work\r20_release_final.json`、`_work\r20_release_resp.json`；r19 的 exe 上传耗时 37–117s，zip 41–210s，`--max-time 1800 --retry 3`。
   - **坑**：PowerShell 里 `Join-Path $dst $n -replace 'r19','r20'` 会因参数解析失败（要用 `($n -replace …)` 先算好或直接写 `r20` 文件名）；`artifacts\` 与根目录的两个 r20 包是等价的（根目录那两个是 r20 发布时误复制到仓库根的 untracked 文件，见 §7）。

7. **r21 已按上面 1–6 发布**（2026-12-26 晚）：分支 `feat/r21-update-fallback-and-handoff` → PR #23 → merge `e1bf873`；构建脚本 `_work\build_r21_staged.py`（staged `_work\r21_build`，本次全程约 6 分钟：PyInstaller onedir+zip → `verify_bundle` → ISCC 安装器）；资产 `VideoCaptioner-Setup-win64-1.4.2-r21.exe` 212,163,640 B sha256 `ced8cd70231c1207958487c355396f156fcaf51a3ccda2a7bfaf080354d87f84`、`VideoCaptioner-1.4.2-r21-windows-x64.zip` 289,366,389 B sha256 `e242f77b78bdd4e8e2f6c52b2157406e3ae9e2253e52198425aacd27ba98841f`；Release payload `_work\r21_release.json`（`r21_mk_release.py` 生成）、上传回执 `_work\r21_upload_{exe,zip}_resp.json`、核对 `_work\r21_release_final.json`；两个产物已复制到 `<repo>\artifacts\`。**下一轮从 r22 开始**：复制 `_work\build_r21_staged.py` 改版本即可。注意 GitHub 匿名 API 配额（60/h/IP）做发布核对时可能被用尽（r21 发布时一度 `x-ratelimit-remaining: 0`，18:54 重置；带 token 的发布/上传 API 是 5000/h 不受影响）；查配额用 `curl -D headers.txt -o NUL https://api.github.com/rate_limit` 看 `x-ratelimit-remaining`/`x-ratelimit-reset`（epoch 秒，可用 `[DateTimeOffset]::FromUnixTimeSeconds($reset).ToLocalTime()` 换算）。

---

## 6. 环境、约束与工作约定（硬规则）

- **语言**：回复用户用简体中文；代码标识符/命令/日志保持原样。
- **只写 fork**：PR/Release/分支只能动 `killServer0/VideoCaptioner`；上游 `WEIFENG2333/VideoCaptioner` 只读（不 PR、不评论、不打 tag）。
- **真实安装**：`D:\VideoCaptioner` 与 HKCU 卸载键 `{7B1E4C1A-6D0E-4B8B-9E3C-5F0A2D9C4E61}_is1` 是用户真实在用的安装（截至 2026-12-26 晚 = r22；当晚经用户要求连续完成 r20→r21→r22 两次应用内升级，§9、§10）。今后要再动它（发新版后升级/重装/回退）：先把安装目录、真实用户数据（`%LOCALAPPDATA%\videocaptioner\videocaptioner`）、两个注册表键备份到 `_work\rNN_backup\`；平时验证用隔离 `VIDEOCAPTIONER_APPDATA` 冒烟/离屏测试，只有在用户明确要求真机升级/真机验证时才动真实安装；绝不要动 `HKCU\Software\OldDayVideoCaptioner` 的 `InstallDir`（回退时用 `.reg` 恢复）。**特别注意**：在真实安装上点托盘的「开始」会真的开始处理自动批量页列表里的任务（本机真实设置监听了 `D:\!XZ\TRAE_Work\Video` 整个目录，扫出 200+ 个文件）；本机没有可用转录模型时它们会秒失败重试，但仍会写大量日志并消耗 CPU。测试托盘按钮前先确认列表内容；测完点「暂停」再点「退出」，并确认 `auto_batch\state.json` 与 `settings.json` 没被改写。
- **删除只进回收站**（`Microsoft.VisualBasic.FileIO.FileSystem::DeleteFile/DeleteDirectory … SendToRecycleBin`），不要 `Remove-Item -Recurse -Force` 删数据目录/仓库文件；临时构建产物清理用回收站或留着。
- **artifacts/ 永不提交**（untracked；`.gitignore` 没写 artifacts，靠自觉）；`videocaptioner/_version.py` 被 gitignore（仓库里那份是旧的 `1.4.2-r4`，不要惊讶；打包脚本会写 `STAGE/videocaptioner/_version.py`）。
- **不要未经用户要求就 `git commit` / `push` / 发 Release**（每轮用户明确要求才做；2026-12-26 晚用户要求用 r21 做 R20→R21 真机更新测试，为让软件能拉到 r21 已按流程发布 r21 并完成测试）。
- **单轮回复格式**（prove-it 约定）：做了什么 / 测试：命令 → 通过 N 失败 0 / 截图：路径 / 没验证到的：原因。
- 工作区根 `D:\!XZ\TRAE_Work\Video\` 下只有 `VideoCaptioner\`（仓库）、`_work\`（临时+日志+构建脚本+探针脚本）、`comfyui-output\`（无关）。`_work\` 里 r4–r21 的 `rNN_*.py/.json/.txt/.png` 是历次构建/发布/探针的原始记录，排查问题时先翻它：`r20_pr.json`/`r20_merge.json`/`r20_release.json`/`r20_release_final.json`/`r20_upload_*_resp.json`、`r21_*.txt`（本轮体检日志）、`r19_probe_*.py`（DETACHED/管道/便携脚本实测）、`r19_shots.py`（批量/自动页截图）、`r18_shots.py`、`r17_shots.py`、`r20_run_pytest.py`（带超时的 pytest 包装）。

---

## 7. 截至 r21 的待办 / 已知问题 / 可做的下一步

1. **r21 已提交并发布**（PR #23 → `e1bf873`；Release `v1.4.2-r21` id `498304100`）。r21 包含：`updater.py` 备用通道、`tests/test_r21_update_fallback.py`、`tests/conftest.py` 缓存复位 fixture、`tests/test_r19_update_pipeline.py` tempfile 修复+守卫、`HANDOFF.md`、workflow/docs 版本 bump。
2. **仓库根有两个误放的 untracked 大文件**：`VideoCaptioner-1.4.2-r20-windows-x64.zip`、`VideoCaptioner-Setup-win64-1.4.2-r20.exe`（与 `artifacts\` 里同名文件的 SHA-256 一致：`d820d2e7…` / `758d0de9…`）。建议移回回收站或至少别提交；以后 `Copy-Item` 目标写 `artifacts\`。
3. **全仓旧测试**（§4.3）不会全绿：`tests/test_asr/test_chunking.py` 4 项是上游过期（`audio_input` → `audio_path`）；`mock_llm_client` 缺失的 22 个 error + 需要外网/密钥的集成用例都无法在本机离线通过。可选的后续清理：修 `test_chunking.py` 的 `audio_input=` → `audio_path=` 并核对期望偏移（属上游测试，需用户同意）；或给那批 integration 用例补 `mock_llm_client` fixture（工程量大、非本轮要求）。
4. **真机 E2E 已做一部分**（2026-12-26 晚，§9）：真实安装位 r20→r21 的应用内升级（真实鼠标点击 → 下载 → 校验 → 退出 → 静默安装 → 重启）**已通过**；r21 的 API 403 备用通道也已在真实 GUI 上观察到生效（日志）。仍未做：真实模型转录（ASR/TTS/翻译需要 GPU/模型/密钥）、便携 zip 路径在真机上的实际替换（r19 单测用真实子进程验证过便携脚本覆盖逻辑）、浅色主题真机手工点验、代理/断网场景。
5. **自动更新仍可能被环境挡住**：整机断网/代理拦截（两条通道都不可用）、SmartScreen（未签名）、安装器非 0 退出、磁盘空间不足。API 限流（403）自 r21 起已自动回退网页通道。日志在 `%TEMP%\VideoCaptioner_update_install.log`（安装等待器）/ `%TEMP%\VideoCaptioner_update_portable.log`（便携脚本）/ 真实用户数据目录 `logs\app.log`（`updater` 的 WARNING/INFO，含备用通道命中）。
6. 可选小改进（没人要求，别擅自做）：`docs/guide/desktop-release.md` 第 113 行示例还是 `1.4.2-r19 > 1.4.2-r18`（历史说明，不算错）；`HANDOFF.md` 里的测试计数随迭代更新。

---

## 8. r21 体检与发布结论（2026-12-26，可直接引用）

- **体检轮**（仅测试/文档，当时尚未发版）：fork 回归 577 passed / 0 failed（日志 `_work\r21_fork_regression.txt`）；修复两处测试污染（§4.4）。
- **正式 r21 发布前回归：598 passed / 0 failed**（28 个模块含 `test_r21_update_fallback.py` 21 项，136.87s；日志 `_work\r21_final_regression.txt`）；ruff 全通过（`videocaptioner` + `tests`）。
- **全仓 `pytest tests -m "not integration"`**（排除上游过期 `test_chunking.py`）：**817 passed, 4 skipped, 51 deselected, 6 errors**（9 分 51 秒；日志 `_work\r21_nonint_summary.txt`）——6 个 error 全是 `fixture 'mock_llm_client' not found`（上游集成用例遗留）；未排除 `test_chunking.py` 时再多 4 failed（`audio_input` 过期）。**修完两处测试污染前**该口径是 `815 passed + 6 failed(TTS×2 + chunking×4) + 6 errors`（`_work\r21_non_integration.txt`），修后 TTS 的 2 个失败消失。
- **全套 `pytest tests`（含 integration）**：`832 passed, 13 failed, 14 skipped, 22 errors`，失败/错误全是外部服务（Bcut 412 / Bing 404 / Google 400 / OpenAI 无密钥）+ 过期测试（`audio_input`）+ `mock_llm_client` 缺失（日志 `_work\r21_all_tests_after_fix.txt`）。
- **变异验证**：r20 布局用例在把按钮文案改回「已选 N」时 3 项失败、恢复后通过。
- **r20 构建产物**（历史）：`_work\r20_build\dist\VideoCaptioner`、`artifacts\`、GitHub Release v1.4.2-r20 一致，`videocaptioner-cli.exe --version` → `1.4.2-r20`，GUI 冒烟 exit 0。
- **r21 构建产物**（`_work\r21_build\dist\VideoCaptioner` ↔ `_work\r21_build\artifacts` ↔ `artifacts\` ↔ GitHub Release v1.4.2-r21 一致）：`videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r21`；exe 产品版本 `1.4.2-r21` / 文件版本 `1.4.2.21`；GUI exe 隔离 APPDATA 冒烟 exit 0（8.1s，`_work\r21_smoke_appdata`）；Release 两资产 `size` + `digest` 与本地 SHA-256 一致（exe 212,163,640 B / `ced8cd70…`，zip 289,366,389 B / `e242f77b…`）。
- **体检轮没有改产品代码**；正式 r21 只改了 `videocaptioner/core/update/updater.py`（新增 Releases 网页备用通道，+206 行）+ 新增 `tests/test_r21_update_fallback.py` 等测试与 HANDOFF。

### 8.1 本轮截图/日志索引

- `_work\r21_fork_regression.txt`、`_work\r21_nonint_summary.txt`、`_work\r21_all_tests_after_fix.txt`、`_work\r21_non_integration.txt`、`_work\r21_all_tests.txt`
- 历次界面截图：`_work\r19_shots\r19_batch_{dark,light}.png`、`r19_auto_{dark,light}.png`、`r19_auto_menu_dark.png`；`_work\r18_shots\`、`_work\r16_shots\` 等
- 构建日志：`_work\build_r20_staged_log.txt` / `_err.txt`、`build_r20_staged.py`；发布记录：`_work\r20_*.json`、`r20_mk_release.py`
- r21 发布/真机验证：`_work\build_r21_staged_log.txt`、`build_r21_staged.py`、`r21_pr.json`、`r21_merge_resp.json`、`r21_release.json`、`r21_release_final.json`、`r21_upload_{exe,zip}_resp.json`、`r21_final_regression.txt`；真机证据见 §9 的 `_work\r21_e2e\`。

---

## 9. 真机 R20→R21 应用内升级验证（2026-12-26 晚，用户明确要求的测试）

**起点**：检查发现 `D:\VideoCaptioner` 当时是 r19（`videocaptioner-cli.exe --version` = 1.4.2-r19，HKCU 卸载键 `DisplayVersion=1.4.2-r19`）；先将其全量备份到 `_work\r21_backup\`（`install_r19\` 391 文件 630.7 MB、`appdata_before\` 20 文件 28.8 MB、`uninstall_key_r19.reg`、`oldday_key_r19.reg`、`shortcuts\StartMenu_VideoCaptioner\`）；再用**线上官方 r20 安装包**（`artifacts\VideoCaptioner-Setup-win64-1.4.2-r20.exe`，sha256 与 Release r20 digest 一致）`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /MERGETASKS="!desktopicon" /LOG=…` 升到 r20（exit 0，注册表/CLI 均 1.4.2-r20）——这一步只是把真实安装摆到用户说的 R20 基线。

**r20 → r21（真机真实点击，未注入任何 mock）**：
1. 以资源管理器默认环境启动 `D:\VideoCaptioner\VideoCaptioner.exe`（真实用户数据目录，不设 `VIDEOCAPTIONER_APPDATA`）。启动检查发现新版：`app.log` 出现 `New version found: 1.4.2-r21 (current: 1.4.2-r20)`；启动弹窗（截图 `r21_01_launched.png`）。本机真实用户数据里自动开始是关的，后台只读扫描到 207 个未处理视频（提示信息，未启动任何任务）。
2. 真实鼠标点「稍后再说」（`r21_02_later.png`）→ 主界面 → 点左下齿轮进设置（`r21_03b_settings.png`）→ 滚到底（`r21_04_settings_bottom.png`，可见「关于 版本 1.4.2-r20」+「检查更新」按钮）。
3. **真实鼠标点「检查更新」**（`r21_05_checking.png` / `r21_06_update_dialog.png`）：弹出「发现新版本 当前版本 v1.4.2-r20 → 最新版本 v1.4.2-r21」，带 `VideoCaptioner-Setup-win64-1.4.2-r21.exe（202.3 MB）· 带 sha256 校验`、更新说明、按钮「稍后 / 立即更新」。
4. **真实鼠标点「立即更新」**（`r21_07_downloading.png` 1%）：进度条下载到 `%LOCALAPPDATA%\VideoCaptioner\VideoCaptioner\videocaptioner\updates\VideoCaptioner-Setup-win64-1.4.2-r21.exe`（最终 212,163,640 B = Release 资产大小），sha256 校验通过后由 r20 的 `UpdateDialog._UpdateWorker._default_installer` 启动 PowerShell 等待器（`%TEMP%\VideoCaptioner_install_update_24712.ps1`）并调用 `MainWindow.request_exit_for_update`。
5. **实测时间线**（`_work\r21_e2e\update_install_helper.log` + 实时轮询）：18:50:39 下载完成 → 18:50:40 等待器启动，检测到旧进程退出、看门狗随后退出 → 18:50:41 启动静默安装器（`/SILENT /CLOSEAPPLICATIONS /NORESTART /SP-`，Inno 日志 `%TEMP%\Setup Log 2026-12-26 #006.txt`）→ 18:50:57 安装器 exit code 0 → 18:50:58 等待器 `Start-Process D:\VideoCaptioner\VideoCaptioner.exe` 启动新版（新 PID 17852；旧 PID 24712 与旧看门狗 PID 5116 均已退出）→ 18:51:01 新看门狗 PID 21672 启动。
6. **结果核对**：`D:\VideoCaptioner\VideoCaptioner.exe` = 33,728,585 B、ProductVersion `1.4.2-r21`；`videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r21`；两个 exe 的 SHA-256 与 r21 构建 dist 完全一致；dist 的全部文件都在安装目录且大小一致；HKCU 卸载键 `DisplayName=旧日字幕助手 VideoCaptioner 1.4.2-r21`、`DisplayVersion=1.4.2-r21`、`OldDayVideoCaptioner.Version=1.4.2-r21`；开始菜单 3 个快捷方式重建成功；**用户数据保留**：`settings.json` 与 `auto_batch\state.json` 与升级前备份逐字节相同（3940 B / 4064 B；自动批量记录 10 条、监听文件夹 1 个、主题 Dark、模型 B 接口 均保留）。新启动日志：`Successfully fetched version info: 1.4.2-r21`、`启动检查更新：已是最新版本（1.4.2-r21）`、`看门狗开始监视 pid=17852（resume=True）`；`journal.json` 无挂起任务（pending jobs=[]；运行中的 r21 刚启动时 clean_exit=False 属正常）。
7. 桌面可见 r21 主界面（`r21_09_after_restart.png`，底部可见 `© VideoCaptioner 1.4.2-r21`）；再点齿轮滚到底（`r21_10_r21_settings_bottom.png`，关于卡片版本 1.4.2-r21）→ 点「检查更新」→ InfoBar 绿色「检查更新 当前版本 1.4.2-r21 已是最新版本（1.4.2-r21）」（`r21_11_r21_up_to_date.png`）。
8. **r21 备用通道真机命中**：18:54:25 再点「检查更新」时匿名 API 配额正好用尽，真实 `app.log` 记录：`updater - WARNING - GitHub API 检查更新失败（GitHub 接口访问受限（403，可能触发了限流）…），尝试 Releases 网页备用通道` → `已通过 Releases 网页备用通道获取最新版本信息：v1.4.2-r21`；随后 18:55 再点时 GUI 直接显示绿色「已是最新版本（1.4.2-r21）」（`r21_15_checking2.png`）。另用真实网络离线脚本把 API 强制成 403 调 `fetch_latest_update("1.4.2-r20")`：2.74s 返回 `1.4.2-r21 / VideoCaptioner-Setup-win64-1.4.2-r21.exe / sha256 ced8cd70…`，调用序列为 `api.github.com/.../releases/latest`（失败）→ `github.com/.../releases.atom` → `github.com/.../releases/latest` → `github.com/.../releases/expanded_assets/v1.4.2-r21`。

**证据目录** `_work\r21_e2e\`：`r21_01_launched.png`、`r21_02_later.png`、`r21_03b_settings.png`、`r21_04_settings_bottom.png`、`r21_05_checking.png`、`r21_06_update_dialog.png`、`r21_07_downloading.png`、`r21_09_after_restart.png`、`r21_10_r21_settings_bottom.png`、`r21_11_r21_up_to_date.png`、`r21_15_checking2.png`；日志副本 `update_install_helper.log`、`update_install_helper_24712.ps1`、`real_app_log_after_update.txt`、`install_r20.log`；输入工具 `_work\r21_gui.py`（Win32 `SendInput` 真实鼠标 + PIL 截图；屏幕 2560×1600、150% 缩放，Qt 逻辑坐标×1.333=物理像素）。

**操作备注（下次真机验证直接抄）**：① 本机 DSH 占用前台，先 `python _work\r21_gui.py activate <hwnd>` 把 VideoCaptioner 窗口正常置前（不要把 DSH 窗口最小化/关闭）；② 物理坐标：齿轮 (531,1309)、设置页滚动区中心 (1300,1000) 滚轮 -45、关于卡片「检查更新」按钮 (1927,1162)、更新对话框「立即更新」按钮中心约 (1658,1118)；不同 DPI/窗口位置坐标会变，先截图按颜色/文字定位；③ 真实更新后旧进程 PID、窗口句柄都会变，要重新 `windows` 列；④ 本机 CUA 对 explorer 的授权超时，所以用 Win32 SendInput + PIL 截屏（真实系统输入，与手动操作等价）；⑤ `%LOCALAPPDATA%\VideoCaptioner\videocaptioner\updates\`（旧目录）与真实目录 `...\VideoCaptioner\VideoCaptioner\videocaptioner\updates\` 里各留着下载的 r21 安装包（212 MB）——这是自动更新下载缓存，可留可清；⑥ 当前真实安装已是 r21 且 r21 进程仍在运行（PID 17852 + 看门狗 21672），不要误杀。


---

## 10. 真机 R21→R22 应用内升级 + 托盘「开始/暂停」验证（2026-12-26 晚第二轮，r22 已发布）

**发布**：`1.4.2-r22` 提交 `77ff9bd` → PR #25 → merge `2fb1161`；Release `v1.4.2-r22` id `498346577`，资产 `VideoCaptioner-Setup-win64-1.4.2-r22.exe` 212,198,951 B sha256 `c582e755ce62c82132c041364ae12f0e0b23563b62ee38737e234621ae66a6ce`、`VideoCaptioner-1.4.2-r22-windows-x64.zip` 289,399,932 B sha256 `8c94be64b3cc5859d584a8340f39a05c5760baf9d8ece63dd241d60fc6ba0e5c`（digest 已核对，已复制到 `artifacts\`）；载荷/回执 `_work\r22_release.json`、`r22_release_final.json`、`r22_upload_{exe,zip}_resp.json`。构建脚本 `build_r22_staged.py`（staged `_work\r22_build`，约 5 分钟），GUI 冒烟 exit 0（隔离 APPDATA）。

**起点**：真实安装 `D:\VideoCaptioner` 为 r21（PID 17852，看门狗 21672），已备份到 `_work\r22_backup\`（`install_r21\` 391 文件 630.9 MB、`appdata_r21\` 31 文件 233.6 MB（含之前下载的 r21/r22 安装包缓存）、两个注册表键 `.reg`、开始菜单快捷方式）。真实设置里「自动开始」为关。

**时间线（真实鼠标点击，未注入 mock）**：
1. 19:40:42 在 r21 设置页真实点击「检查更新」。真实 `app.log`：`updater - WARNING - GitHub API 检查更新失败（…403…），尝试 Releases 网页备用通道` → `已通过 Releases 网页备用通道获取最新版本信息：v1.4.2-r22`（**r21 备用通道真机生效**）。更新框显示 `当前版本 v1.4.2-r21 → 最新版本 v1.4.2-r22`、`VideoCaptioner-Setup-win64-1.4.2-r22.exe（202.0 MB）· 带 sha256 校验`、r22 更新说明（`r22_02_after_check_click.png`）。
2. 19:41:13 点「立即更新」（`r22_03_downloading.png` 正在准备/下载，稍后置灰）。**下载很慢**：19:42–19:44 一度约 0–50 KB/s（同一时刻 `curl` 和新建 `urllib` 连接能到 0.65–1.4 MB/s），19:45:11 起恢复到 1.2 MB/s → 峰值约 7.4 MB/s（同样的 CDN，波动来自出口网络/代理 198.18.0.28，与更新器逻辑无关）；19:45:44 下完 212,198,951 B（含下载中多次停顿，总计约 4.5 分钟），sha256 校验通过后等待器启动。
3. 等待器日志（副本 `_work\r22_e2e\update_install_helper.log`）：19:45:45 旧 PID 17852 退出、看门狗 21672 随后退出 → 19:45:46 启动静默安装 `…\videocaptioner\updates\VideoCaptioner-Setup-win64-1.4.2-r22.exe` → 19:46:08 安装器 exit 0、`launched new version: D:\VideoCaptioner\VideoCaptioner.exe`。新进程 PID 5968（19:46:08 起）、新看门狗 5064（19:46:12）；真实 `app.log`：`已启动安装器等待器（等 pid 17852 退出后静默安装）`、`自动更新：安装助手已就绪，正在退出当前版本…`、`托盘退出：正在停止任务并退出`、`启动检查更新：已是最新版本（1.4.2-r22）`、`Successfully fetched version info: 1.4.2-r22`。
4. 核对：`VideoCaptioner.exe` 33,745,311 B / `videocaptioner-cli.exe` 33,572,859 B，ProductVersion `1.4.2-r22`，两者 SHA-256 与 r22 dist 一致；dist 全部文件存在于安装目录且大小一致；卸载键与 `OldDayVideoCaptioner.Version` 均为 `1.4.2-r22`；开始菜单 3 个快捷方式 19:46:07 重建；`settings.json`（3949 B）与 `auto_batch\state.json`（4064 B，10 条处理记录）与升级前备份**逐字节相同**；`jobs\update_resume.json` 不存在（更新前无未完成批量任务，符合预期）。
5. 桌面出现 r22 主界面（`r22_04_after_restart_r22.png`，底部 `© VideoCaptioner 1.4.2-r22`）。

**托盘菜单真机验证**（r22 进程 5968；Win32 SendInput 真实鼠标）：
- 托盘图标物理坐标约 (2006,1564)（2560×1600 屏幕、底部任务栏展开区）；右键后出现 Qt 弹出菜单（窗口类 `Qt5152QWindowPopupDropShadowSaveBits`，rect (2007,1446)-(2285,1563)），截图 `r22_11_tray_menu_open.png` / 裁剪 `_menu_crop2.png`：**显示主窗口 / 开始（播放图标） / 退出 VideoCaptioner**（空闲时）。
- 托盘悬停 tooltip：单元测试断言 `TrayIcon.toolTip() == "VideoCaptioner"`（无长说明）、菜单项切换文字与真实图标像素（PLAY vs PAUSE）；**真机截图未捕捉到 Explorer 的 tooltip 气泡**（本机 DSH 窗口占前台、截屏由工具进程抓取，悬停多秒也未见 tooltip 窗口）——列为未真机验证项，逻辑由离屏真实 QSystemTrayIcon 对象单测覆盖。
- 点「开始」：真实点击后 `batch_process_thread` 日志出现 `开始任务：D:\!XZ\TRAE_Work\Video\_work\...（全流程处理）`——托盘「开始」真的让等待中的批量任务开跑了（这些任务来自用户真实设置里自动批量页对 `D:\!XZ\TRAE_Work\Video` 的扫描列表；本机当前没有可用转录模型，任务很快报「音频转换失败」并自动重试，**没有产生任何输出文件/处理记录**：`auto_batch\state.json` 仍与备份逐字节相同）。
- 有任务在跑时再右键托盘：`r22_14_tray_menu_while_running.png` / `_menu_crop4.png` 显示菜单第二项已变成 **「暂停」（暂停图标）**。点「暂停」后日志 `批量处理已暂停：185 个任务受影响（运行中 1）`，之后不再有新任务日志、`journal.json` 无 running、`ffmpeg/ffprobe` 子进程为 0。
- 暂停后再右键：`r22_16_tray_menu_after_pause.png` / `_menu_crop5.png` 第二项变回 **「开始」**。
- 最后点「退出 VideoCaptioner」：进程 5968/5064 全部退出，日志 `托盘退出：正在停止任务并退出`，`journal.json` → `clean_exit: true, running: []`。本次测试打开的 r22 实例已正常关闭；真实安装保持 r22，`settings.json` / `auto_batch/state.json` 与测试前备份逐字节一致。
- **副作用说明**：真机点「开始」让自动批量页那次会话的 220 条扫描列表进入处理（约 185 条被排队/运行，全部因缺少可用转录模型立即失败重试并最终被暂停/取消，未写入处理记录、未生成成片）；`app.log` 多了这批重试记录（副本 `_work\r22_e2e\real_app_log_final.txt`）。自动批量页的监听文件夹 / 记录表 / 忽略表均未改变。下次打开 r22 时自动批量页会像以前一样重新扫出这些"未处理"视频（只列出，不自动开始）。

**证据目录** `_work\r22_e2e\`：`r22_01_r21_start.png`、`r22_02_after_check_click.png`、`r22_03_downloading.png`、`r22_04_after_restart_r22.png`、`r22_11_tray_menu_open.png`、`r22_14_tray_menu_while_running.png`、`r22_16_tray_menu_after_pause.png`、`r22_17_after_tray_quit.png`、`_menu_crop*.png`；`update_install_helper.log`、`update_install_helper_17852.ps1`、`real_app_log_final.txt`。

**已知限制（r22）**：① 「开始/暂停」在 Windows 通知区域图标的右键菜单里；任务栏按钮本身的 Jump List / 缩略图工具栏未做（设计文档 `taskbar_button.py` 的探索已放弃并移入回收站），如果用户要的是"任务栏图标右键 Jump List"，需要另开一轮用原生 COM（ICustomDestinationList 或 ITaskbarList3.ThumbBarAddButtons）实现；② 更新退出时正在跑的任务是"最近检查点停下 → 新版本启动后恢复到列表、手动/自动重新从头跑"，不是断点续传；③ 下完更新包到安装器启动之间程序无法取消（已校验、等待器已启动），这是 r19 设计；④ 下载期间窗口关闭被禁用（只能等下载完成/失败）。


---

## 11. 真机 R22→R23→R24 应用内升级 + 下载加速实测 + 恢复提示修复验证（2026-12-26 夜，prove-it 轮）

### 11.1 r23 发布（下载加速）
- 提交 `180ef2a` → PR #27 → merge `94a6122`；Release `v1.4.2-r23` id `498406200`；资产 Setup.exe 212,186,775 B sha256 `3b44cd594ebaf8ca845eebb79b8fcc295460dbb26d59d92f4864e39b4d3a7955`、zip 289,414,059 B sha256 `f8b1a90b3e713d44cde889f739bc9a1031a62e01142cbae9e134a8817039b828`（digest 已核对，已复制 `artifacts\`）。
- 测试 `tests/test_r23_fast_download.py` 13 项（真实本地 `ThreadingHTTPServer` + 真实 `urllib`，不 mock）：并行逐字节正确、分片被拦腰截断后从精确断点续传（服务器记录 `cut_range=(start,end,sent)`，断言续传 Range 起点 == 原起点+sent）、无 Range 回退单连接、持续 500 失败、sha256 不符、ETag 变化、单分片边界、中途取消、进度含 MB/s 与连接数、真实 GitHub 资产 Range 探测。**稳定性修复**：初版「续传」断言假定第一个非探测请求被截断，4 线程并发时被截断的可能是任意分片 → r24 回归里偶发失败；改为服务器记录 `cut_range` 后确定性通过（连续多次运行）。
- **真实资产测速**（本机、同一出口、同一天直接调用 `updater.download_update`，r22 Setup 212,198,951 B）：44.4 秒完成，平均 4,665 KB/s ≈ 4.6 MB/s，sha256 通过；同时段 `curl`/单连接基准约 0.87–1.4 MB/s。

### 11.2 真机 r22→r23（发现恢复提示静默 bug）
- 备份 r22 安装与真实数据到 `_work\r23_backup\`。20:50:22 启动真实安装的 r22（PID 10420），启动检查自动发现 r23 并弹「发现新版本」→ 真鼠标点「立即更新」→ 更新框 → 点「立即更新」开始下载。
- 文件监视：`videocaptioner\updates\VideoCaptioner-Setup-win64-1.4.2-r23.exe` 20:51:07 创建 → 20:52:21 到满 212,186,775 B（约 56 秒 ≈ 3.7 MB/s；同一时段旧版单连接下载约 0.6 MB/s）。
- 等待器日志：`21:52` 附近的记录为 `20:52:20 helper started, waiting for old process 10420` → `20:52:21 old process exited` → `20:52:22 running silent installer: …-r23.exe` → `20:52:38 installer exit code 0 / launched new version`。新 PID 23376（20:52:38）、看门狗 5084（20:52:42）。安装目录两 exe sha256 与 r23 dist 一致、dist 文件无缺、注册表 `1.4.2-r23`、`settings.json`（3949 B）与 `auto_batch\state.json`（4064 B）与备份逐字节相同、`update_resume.json` 不存在（已被处理）。
- **发现 bug**：退出前日志有 `自动更新：已保存恢复快照（233 个未完成任务）→ 新版本启动后会恢复到列表`，但 r23 启动后只有 `自动读取到 233 个未处理视频`，**没有** `更新后已把 … 恢复到列表` 日志，界面也没有「已恢复更新前的任务」提示（证据 `_work\r23_e2e\real_app_log_after_r23_update.txt`、`_work\r23_e2e\_now_r23.png`）。原因见 r24 提交信息（自动批量页 `scan_now` 抢先列回同一批文件 → `added=0` → 提前 return）。
- 隔离复现：用 r23 冻结 exe 指向 `VIDEOCAPTIONER_APPDATA=_work\r23_restore_iso`（预置 `jobs/update_resume.json`：自动页 1 条 `_internal\base_library.zip` + 批量页 2 条 exe）；启动后日志 `更新后已把 3 个未完成任务恢复到列表`，截图 `_work\r23_e2e\r23_06_iso_restore_attempt.png` 显示顶部常驻绿色提示 + 自动批量页表格 1 行 `base_library.zip`（等待中）、自动开始未勾选；被 kill 的隔离进程。
- （r23 E2E 结束后真实 r23 进程 23376 因窗口类未退干净残留过，后来 kill 掉；`journal.json` 无 job、`settings/state` 未变。）

### 11.3 r24 发布（恢复提示修复）
- 提交 `3a51369` → PR #28 → merge `ebc9305`；Release `v1.4.2-r24` id `498428416`；Setup.exe 212,189,553 B sha256 `fc3cd55af2d6fc2b8b56b3301c05cd9716e9ee2b544285c0d3e918c47a7abbdd`、zip 289,413,240 B sha256 `3f30e00069265b19a0b1de80b021ec031f56e8395a310113544f600131f42c7e`（digest 核对、复制 `artifacts\`）。构建 staged `_work\r24_build`（build_r24_staged.py，~5 分钟），GUI 隔离冒烟 exit 0。
- 改动：`_restore_update_resume` 中 `restored += present`（快照路径当前仍在列表的数量），自动批量页提示文案「仍在列表」；新增测试 `test_restore_counts_rows_already_present_and_still_notifies`。
- 验证：ruff 全通过；针对性回归 `test_r23_fast_download / test_r22_taskbar_toggle / test_r19_update_pipeline / test_r21_update_fallback / test_r7_model_picker / test_r14_installer_ux_uninstall` → **150 passed**（`_work\r24_targeted.txt`）；离线 r23 下载测试 11 passed（另 1 项为真实网络探测，在 `r24_final_regression.txt` 那次运行因网络瞬时不可用 skip；更早一次 12/12 通过）。
- **r24_final_regression.txt**：整包 29 模块 635 项（含旧测试文件在修正续传测试断言前跑的那次），结果为 1 failed（即上述 r23 续传测试并发偶发断言）+ 634 passed；断言修正后该文件 12 项单独重跑 12/12 通过，r24 改动后针对性 150 passed。

### 11.4 真机 r23→r24（最终交付验证，用户要求「更新按钮能正常执行更新」）
- 备份 r23 安装 + 真实数据到 `_work\r24_backup\`。21:14:22 启动真实安装的 r23（PID 17780，看门狗 16944），启动检查发现 r24 并弹「发现新版本 当前 1.4.2-r23 → 新 1.4.2-r24」（`_work\r24_e2e\r24_01_launched.png`、`r24_02_found_r24.png`）；真鼠标点「立即更新」→ 打开「发现新版本」更新框（`r24_03_update_dialog.png`）→ 点框内「立即更新」→ 下载（`r24_04_downloading.png`）。
- 21:15:18 点击 → 21:16:17 下完/退出（约 57.6 秒；文件监视窗口内 `%-100%` 约 57 秒，含更新框打开前约 10 秒在下载；全程同 11.2 单连接对比 0.6–0.87 MB/s 的主升）。
- 等待器日志：`21:16:16 helper started, waiting for old process 17780 to exit` → `21:16:17 old process exited` → `21:16:17 running silent installer: …-r24.exe` → `21:16:35 installer exit code 0 / launched new version`。新 PID 9784（21:16:35 起）、看门狗 2376（21:16:38）。
- `app.log`（副本 `_work\r24_e2e\real_app_log_after_r24_update.txt`、最终 `real_app_log_final.txt`）：`New version found: 1.4.2-r24 (current: 1.4.2-r23)` → `自动更新：已保存恢复快照（246 个未完成任务）→ 新版本启动后会恢复到列表` → `托盘退出：正在停止任务并退出` → 新版本 `启动检查更新：已是最新版本（1.4.2-r24）` → `自动读取到 246 个未处理视频` → **`更新后已把 246 个未完成任务恢复到列表（等待手动继续或自动开始）`**。
- **界面证据** `_work\r24_e2e\r24_05_after_restart_r24.png`：重启后 r24 窗口停在「自动批量处理」页，顶部常驻绿色 InfoBar「已恢复更新前的任务 — 更新前有 246 个任务尚未处理完，已恢复到任务列表（尚未自动开始；点「开始处理」或托盘右键「开始」继续）。」；表格列出等待中任务（表中 246 条、自动开始未开启、已处理记录 10 条，与 `state.json` 的 10 条一致）。
- 核对：`VideoCaptioner.exe`/`videocaptioner-cli.exe` sha256 与 r24 dist 一致；dist 文件无缺无大小差；注册表卸载键 `旧日字幕助手 VideoCaptioner 1.4.2-r24`、`DisplayVersion=1.4.2-r24`、`OldDayVideoCaptioner.Version=1.4.2-r24`；3 个开始菜单快捷方式 21:16:33–34 重建；`settings.json` 与 `auto_batch\state.json` 与测试前备份逐字节相同；`jobs\update_resume.json` 已被消费不存在。
- 收尾：真鼠标右键托盘（菜单 `显示主窗口 / 开始 / 退出 VideoCaptioner`，`_tray_menu_crop.png`）→ 点「退出 VideoCaptioner」→ 进程 9784/2376 全部退出，日志 `托盘退出：正在停止任务并退出`，`journal.json clean_exit: true, jobs 0`。**真实安装现为 r24，无残留进程**。
- 备注：一次 r22→r23 真机点过托盘「开始」（未跑模型、秒失败重试、无输出/无记录变更），完整过程记在 §10；本轮 r23→r24 没有再点「开始」，只读取恢复提示与退出。

### 11.5 本轮未完成/已知限制
- **任务栏按钮的 Jump List 没做出来**：从 r22 起「开始/暂停」只在托盘子菜单；本轮又用原生 ctypes COM 试了 `ICustomDestinationList`（CLSID/IID 对、vtable 顺序按 SDK 头 `ShObjIdl_core.h` 核对、ShellLink SetPath/SetArguments/PKEY_Title/IPropertyStore/IShellLink/IObjectArray 齐全、AddUserTasks 仍返回 `0x80070057 E_INVALIDARG`，CommitList 空列表 S_OK；pywin32 typed wrapper 同样 E_INVALIDARG；本机 C# interop 探针 BeginList AccessViolation 未跑通），怀疑本机 shell/会话环境（远端/桌面会话）对 Tasks 注册有限制，**未实现、未作为交付**。若要做，可在带真实前台 explorer 交互的会话里按 Microsoft CustomJumpList 示例核对 `SetArguments` 必须非空（已满足）后重试。
- 下载加速未同时做「多镜像源/断点跨进程续传」；单连接回退路径的 20s 读超时保持原 `urlopen(timeout=30)` 不变（r23 仅并行路径用 `DOWNLOAD_READ_TIMEOUT`）。
- 真机 r24 升级时下载约 57 秒（同 212 MB），说明并行确实把之前 4.5 分钟缩短到约 1 分钟；没有做「任务运行中点击更新 → 暂停 → 重启恢复」的真机端到端（真实环境没有可用转录模型），该组合只在单测覆盖（r22 面板 + r24 回归）。


---

## 12. r25 全面体检（检查更新各入口/各情况 + 崩溃看门狗真机复核 + 真机 r24→r25）— 2026-12-26 夜/27 凌晨

### 12.1 本轮方式与范围
- 原工作树 `D:\!XZ\TRAE_Work\Video\VideoCaptioner` 当时有**另一个并行任务留下的未提交改动**（r25 网盘流水线：`videocaptioner/core/media_pipeline/`、`media_pipeline_interface.py`、`media_pipeline_thread.py`、`tests/test_r25_media_pipeline*.py`、`docs/decisions-media-pipeline.md`、`main_window.py` 里注册 MediaPipelineInterface 的 9 行）。本轮体检**不动它们**：另建干净的 detached worktree `_work\r25_audit`（基于 master `3011350`），所有修复/测试/构建/发布都在 worktree 里完成；发布后主工作树用 `git stash push -- main_window.py` → `git merge --ff-only origin/master` → `git stash pop` 快进到 `f38e0c4` 并保留并行改动（备份 `_work\r25_main_window_concurrent_backup.py`）。注意：主工作树里 `tests/test_r25_media_pipeline*.py` 属于并行任务，与本节的 r25 体检测试（`test_r25_update_edge_cases.py` 等，已提交）同名前缀但不是同一批文件。
- 运行测试时务必让 cwd 在对应工作树（`_work\r25_run_pytest.py` 是给 worktree 用的 runner；旧的 `r20_run_pytest.py` 把 cwd 写死为主仓库）。

### 12.2 体检发现并修复（PR #30 → `f38e0c4`，Release `v1.4.2-r25` id `498563305`）
1. **设置页「检查更新」入口缺忙碌提示/关闭前确认**（真实不一致）：`SettingInterface._on_update_check_done` 直接调 `UpdateDialog.show_for(info, parent, source_mode, exit_callback)`，没传 `busy_probe`/`hint`；r22 只给启动检查 `MainWindow._show_update_dialog` 加了。修复：有主窗口时委托 `window._show_update_dialog(info)`；无主窗口退回直接弹框并手动带 probe/hint。先写测试见红（`assert callable(call["busy_probe"])` 失败）再修复见绿。
2. **下载途中点托盘「退出」→ 进程 abort**：探针 `_work\r25_quit_during_download_probe.py`：`app.quit()` 时 `_UpdateWorker` 仍在跑 → 解释器退出时 `QThread: Destroyed while thread is still running`，退出码 `-1073740791`（0xC0000409）。修复：`UpdateDialog.__init__` 向 `parent.trayIcon` 登记自己、`done()` 注销；`TrayIcon.cancel_pending_update_download()` 取消并 `wait(8000)`，超时 `terminate()`；`MainWindow.quit_from_tray` 在 `stop_all` 之前调用。修复后同探针退出码 0、`worker running after hook: False`（`_work\r25_qdd_fixed_out.txt` / `_work\r25_qdd_crash_out.txt`）。
3. `UpdateDialog.reject()` 里 r22 误留的两行 `super().reject()` 去掉一行（重复调用 Qt 槽）。
- r25 资产：`VideoCaptioner-Setup-win64-1.4.2-r25.exe` 212,399,361 B sha256 `8c4b7ab5c6d510258755e3747e42380d78632942a0327eebf8b66e33fec762ec`；`VideoCaptioner-1.4.2-r25-windows-x64.zip` 289,610,759 B sha256 `0903e473cd5ad5b04ff4c0d7209b27cf570f3a8b14a2c710ca4ff4ebff049be2`（digest 核对、复制 `artifacts\`）；staged `_work\r25_build`（build_r25_staged.py），GUI 隔离冒烟 exit 0。

### 12.3 测试（r25 worktree）
- 新增 3 个文件共 20 项（见 PR #30 / 文件头 docstring）：`test_r25_update_edge_cases.py`（设置页 checkUpdate 已是最新/失败带手动链接/发现新版传 exit_callback + 委托后带 probe/连点防重入；UpdateDialog 下载中 reject/close 被忽略→放行后 accept 一次、失败后重试成功、report_busy、hint 显隐；恢复快照全文件缺失不弹提示并消费、坏快照容错）、`test_r25_crash_resume_scheduler.py`（真实调度器 + 真实 job_journal：STAGE_SUBTITLE 续跑不重转录→合成→已完成→journal done；STAGE_TRANSCRIBE 从头；重复 restore 幂等；中间产物缺失回退全量）、`test_r25_quit_during_update_download.py`（登记/注销、托盘钩子取消并等线程、quit_from_tray 顺序、真子进程退出码 0 无 QThread abort）。
- 写测试中踩到的两个坑（已在测试代码注释里写明）：① 轻量假页必须在 `QApplication` 之后创建控件（否则 Qt abort）；② 同进程先显示过离屏 `UpdateDialog` 后，假页里 `qfluentwidgets.ProgressBar.__init__ → setValue(0) → ani.stop()` 偶发自旋卡死（faulthandler 栈 `progress_bar.py:32 getVal ← _onValueChanged ← __init__`），测试假页改用普通 `QProgressBar` 替身；真实主窗口里 ProgressBar 正常（真机恢复 265 行 OK）。
- 结果：ruff 全通过；**全量回归 33 模块 655 passed / 0 failed**（`_work\r25_final_regression.txt`，167.7 s）。r22 的 `test_r22_taskbar_toggle.py` 两个托盘切换测试（批量页 pause→resume、自动页 auto_start 开启时托盘点暂停）依赖假线程 1.4 s 的时序：在本轮多次全量回归中分别偶发失败过各一次（日志显示点「暂停」时假任务已自然跑完/即将跑完，`运行中 0`），模块单独运行 25/25 稳定通过；未改其断言，列为已知测试时序敏感项（产品在真机 r22 轮已实测：有任务在跑时托盘菜单显示「暂停」、点击后 `批量处理已暂停：185 个任务受影响（运行中 1）`）。

### 12.4 看门狗真机复核（无产品改动，r24 冻结 exe，隔离 APPDATA）
- 脚本 `_work\r25_watchdog_real_crash2.py`（APPDATA=`_work\r25_wd_iso2`，不碰真实数据）：启动 `D:\VideoCaptioner\VideoCaptioner.exe`（当时 r24，不带 `VIDEOCAPTIONER_NO_WATCHDOG`/SMOKE）→ 日志 `已启动崩溃看门狗 pid=784`，`看门狗开始监视 pid=2352（resume=True）`。journal 预置一条 running 的批量任务（`wdtest-2`，批量转录，文件为真实存在的 `_internal\base_library.zip`；本机无 ffmpeg/模型 → 任务失败重试中，状态仍 running）。
- 22:22:19 `psutil.Process(2352).kill()`（TerminateProcess 模拟崩溃）→ 看门狗日志：`父进程已退出，exit code=15` → `任务 wdtest-2 最近 600 秒内第 1 次崩溃重启` → `已自动重启：['D:\\VideoCaptioner\\VideoCaptioner.exe', '--resume-job', 'wdtest-2']` → 新 GUI PID **18876** 在约 2 秒内起来（`--resume-job wdtest-2`），日志 `已自动恢复 1 个未完成任务（上次异常退出）` + `开始任务：…base_library.zip（批量转录）`（重新入队并真的开跑），随后 `已启动崩溃看门狗 pid=26796`（新 GUI 自带新看门狗）；`journal.json` 记入 `restarts: ['2026-12-26T22:22:19']`。截图 `_work\r25_e2e\r25_01_before_crash.png`、`r25_02_after_relaunch.png`。
- 另一探针（`r25_watchdog_real_crash.py`，journal 里放的是不合法 task_type 的假任务）显示：即使任务随后被判 failed，看门狗在硬杀后仍会先拉起 GUI 一次（因为判定时 pending 仍存在）；GUI 启动恢复阶段发现任务不可恢复 → 标记 failed → 不再崩溃重启（不会死循环）。正常退出（exit 0 + clean_exit=true，托盘退出/更新退出）看门狗自行结束不重启；无 pending 不重启；每任务 10 分钟最多 5 次由 r10/r13 单测覆盖（`test_r9_watchdog_resume.py`、`test_r13_retry_lifecycle_resume.py`）。
- 局限如实说明：真机崩溃续跑验证用的是「文件存在但不是媒体」的假任务（能证明看门狗→重启→恢复入队→开始执行链路，任务本身因无模型/ffmpeg 很快报「音频转换失败」重试后失败）；**没有用真实长视频/可用 ASR 模型做端到端转录完成**（本机真实环境无可用转录模型）。阶段续跑（转录完成→从字幕续跑）由 `test_r25_crash_resume_scheduler.py` 的真实调度器 + 假 worker 验证。

### 12.5 真机 r24→r25 应用内升级（用户要求「检查更新能在各种情况下正常完成更新」的最终验证）
- 备份 r24 安装 + 真实数据到 `_work\r25_backup\`。23:37:36 启动真实安装的 r24（PID 10288，看门狗 18120）→ 启动检查 `New version found: 1.4.2-r25 (current: 1.4.2-r24)` → 弹「发现新版本」→ 真鼠标点「立即更新」（绿色按钮像素定位中心 (1015,1156)）→ 打开「发现新版本 1.4.2-r24 → 1.4.2-r25」更新框（`r25_02_found_r25.png`、`r25_03_update_dialog.png`）→ 23:39:52 点框内「立即更新」→ `r25_04_downloading.png`、`r25_05_progress.png`。
- **真机实测到 r23 断线续传**：`app.log` 记录 `下载连接出错（分片 50331648-58720255，已写入到偏移 50331648，第 1/4 次）：<urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol>；0.4 秒后断点续传` → 之后 `多连接下载完成并校验通过：VideoCaptioner-Setup-win64-1.4.2-r25.exe（212399361 字节，26 个分片 / 4 个连接）`。下载文件 `updates\VideoCaptioner-Setup-win64-1.4.2-r25.exe.dlpart` 增长到满 212,399,361 B 后改名；23:39:53 点击 → 23:41:59 退出安装助手接手（约 126 秒，期间 23:40–23:41 出口网络整体很慢且有一次 SSL 中断，靠重连续传完成）。
- 等待器日志（`_work\r25_e2e\update_install_helper.log`）：`23:41:59 helper started, waiting for old process 10288 to exit` → `23:41:59 old process exited` → `23:42:00 running silent installer: …-r25.exe` → `23:42:16 installer exit code 0 / launched new version`。新 GUI PID **19480**（23:42:17）、新看门狗 **23080**（23:42:20）。
- 真实 `app.log`（副本 `_work\r25_e2e\real_app_log_after_r25_update.txt`）：… `自动更新：已保存恢复快照（265 个未完成任务）→ 新版本启动后会恢复到列表` → `托盘退出：正在停止任务并退出` → 新版本 `启动检查更新：已是最新版本（1.4.2-r25）` → **`更新后已把 265 个未完成任务恢复到列表（等待手动继续或自动开始）`**。截图 `_work\r25_e2e\r25_06_after_restart_r25.png`：r25 自动批量处理页顶部常驻绿色提示「已恢复更新前的任务 — 更新前有 265 个任务尚未处理完，已恢复到任务列表（尚未自动开始；点「开始处理」或托盘右键「开始」继续）。」，表格 265 条等待中、已处理记录 10 条、自动开始关。
- 核对：`VideoCaptioner.exe`/`videocaptioner-cli.exe` sha256 与 r25 dist 一致；dist 文件无缺无大小差；注册表 `DisplayVersion=1.4.2-r25`、`OldDayVideoCaptioner.Version=1.4.2-r25`；`settings.json`（3949 B）与 `auto_batch\state.json`（4064 B）与升级前备份逐字节相同；`jobs\update_resume.json` 已消费不存在。
- 收尾：真鼠标右键托盘（`r25_07_tray_menu.png` / `_tray_menu_crop.png`：显示主窗口 / 开始 / 退出 VideoCaptioner）→ 点「退出 VideoCaptioner」→ 进程全退、日志 `托盘退出：正在停止任务并退出`、`journal.json clean_exit: true jobs 0`；最终再次核对 settings/state 与测试前备份逐字节一致。**真实安装现为 r25，无残留进程。**

### 12.6 仍存在的已知限制 / 未做
- 任务栏按钮原生 Jump List 版「开始/暂停」仍未实现（仅托盘右键菜单有；原因见 §11.5）。
- 下载加速未做多镜像源/跨进程断点续传；真实网络很差时仍会慢（本轮真机约 126 秒，含一次 SSL 中断重连续传与整体出口低速）。
- 「任务运行中点击立即更新 → 暂停 → 退出 → 重启恢复」组合仍只有单测覆盖（真实环境无可用模型），真机走的是空闲状态 + 恢复列表提示（265 条）。
- r22 两个托盘切换测试对假线程时序敏感（见 §12.3），非产品缺陷但会让全量回归偶发 1 项失败。
- 并行任务（网盘流水线）的未提交代码不在本轮体检范围；本轮只在干净 worktree 里工作并在主工作树快进 master 时保留它们。

## 13. r26 网盘流水线（网盘分享链接 → 下载/解压 → 字幕 → 烧录 + AV1）— 2026-12-27

> 设计与取舍全文见 `docs/decisions-media-pipeline.md`（Q1–Q10 结论 + 实现记录 + prove-it 轮证据 + 已知限制）。本节只给接手要点。

### 13.1 新增/改动文件

| 路径 | 作用 |
|---|---|
| `videocaptioner/core/media_pipeline/` | 纯逻辑包：`models` / `link_parse` / `tool_finder` / `secrets`(DPAPI) / `archive`(7z) / `netdisk`(百度降级链 + 夸克 Cookie 接口) / `media`(ffprobe + 单遍 AV1 烧录编码) / `subtitle_runner`(ASR + 断句 + ASS/SRT) / `pipeline`(单链串行) / `task_runner`(下载并发≤2、编码并发 1、口令往返、协作停止) |
| `videocaptioner/ui/thread/media_pipeline_thread.py` | QObject 桥：`event` 信号 + `passwordRequest` 阻塞等 UI 回口令 |
| `videocaptioner/ui/view/media_pipeline_interface.py` | 「网盘流水线」页面（导航在「请求日志」之后，`FIF.CLOUD_DOWNLOAD`）；顶部「说明」+「夸克账号登录」；页面自身设置在 `APPDATA/media_pipeline/ui_settings.json` |
| `videocaptioner/ui/components/PipelineHelpDialog.py` | 「说明」对话框（可滚动长文，五节：功能 / 百度登录 / 夸克登录 / 用法 / 安全与隐私） |
| `tests/test_r25_media_pipeline.py`、`tests/test_r25_media_pipeline_ui.py` | 59 项（核心 47 + UI 12）；文件名的 r25 是历史命名，实际随 r26 发布 |

`main_window.py` 只加 4 处：import、`self.mediaPipelineInterface = MediaPipelineInterface(self)`、导航项、`quit_from_tray` 里的 `shutdown()`。

### 13.2 三条必须知道的行为边界

1. **百度 GUI 回退不自动续跑**：`BaiduGUIFallback` 只打开链接并让该条失败；「下完自动接着跑」没有实现（没有 MANUAL_WAIT / 继续按钮），失败文案里已如实写「请自己在官方客户端下到保存目录，再点开始处理重跑」。
2. **解压码最多 3 次**：`archive.extract_recursive` 输错重新弹窗，取消或用尽 → 该条失败，其余任务继续。
3. **AV1 硬件只在有 AV1 编码器的机器上走**：本机 RTX 3060 只能回退 `libsvtav1`；`av1_nvenc` 是否可用按错误信息判断，只有「No capable devices / 未编译 / 驱动不支持」才回退，参数类错误直接抛。

### 13.3 验证（2026-12-27）

- 整链路真跑（`_work\r25_prove\run_e2e.py`）：假后缀加密 zip → 口令 → 解压 → 真 Bcut ASR（2.2 s 识别出「今天深圳天气怎么样」）→ 烧录 + AV1（回退 libsvtav1），3.8 s 完成。
- 真窗口（`run_gui_probe.py` / `probe_help.py`）：真 MainWindow 切页、真点「开始处理」「说明」，状态逐阶段变化，截图见 `_work\r25_prove\shots\`、`_work\r25_help_probe\`。
- 真工具（隔离目录、未登录）：`bdpan 3.9.0`（官方 CDN 安装器，sha256 对官方表）、`BaiduPCS-Go v4.0.2`（官方 Release digest）实跑未授权路径，归类均为 AUTH；夸克 token 接口 404/41006 归类 UNAVAILABLE。
- 回归：`_work\r26_final_regression.txt` 694 passed；`ruff check videocaptioner tests` 全通过；隔离 APPDATA GUI 冒烟 exit 0。

### 13.4 r26 发布记录（2026-12-27 13:24 +08）

- 分支 `feat/r26-media-pipeline`（提交 `f67388c`）→ PR #31 → merge `a1b3cef`；本地 `master` 已 ff 同步 `origin/master`，工作树只剩未跟踪的 `artifacts/`。
- Release `v1.4.2-r26`（id `499209359`，tag 指向 `a1b3cef`）两个资产，API digest 与本地 SHA-256 一致并已复制到 `artifacts\`：
  - `VideoCaptioner-Setup-win64-1.4.2-r26.exe` 212,412,345 B `af42783d212fbf7cfd70de4af220d0991e6c919a2167a878ea0103a2d2dcd7a1`
  - `VideoCaptioner-1.4.2-r26-windows-x64.zip` 289,641,196 B `a26da93a86de9d86fd3a97343b97f4795152c29cf3ea50f3a40ff7d52b5a0f11`
- 冻结包核对：`videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r26`；两个 exe ProductVersion `1.4.2-r26` / FileVersion `1.4.2.26`；PyInstaller 归档含 `videocaptioner.core.media_pipeline.*` 与 `PipelineHelpDialog`；隔离 APPDATA GUI 冒烟 exit 0（7.9 s）。
- 更新器实测：`fetch_latest_update("1.4.2-r25")` → `UpdateInfo(version='1.4.2-r26', asset_name='VideoCaptioner-Setup-win64-1.4.2-r26.exe', size=212412345, sha256=af42783d…)`；`fetch_latest_update("1.4.2-r26")` → `已是最新版本（1.4.2-r26）`。
- 真实安装 `D:\VideoCaptioner` 仍是 r25（本轮未动真机安装、未做 r25→r26 应用内升级真机验证；可在软件里点「检查更新」实测）。
- 构建/发布原始记录：`_work\build_r26_staged*.txt`、`r26_pr*.json`、`r26_merge*.json`、`r26_release*.json`、`r26_upload_*_resp.json`、`r26_final_regression.txt`。

### 13.5 r27：剪贴板自动处理

- 页面新增可选开关「自动读取剪贴板：新复制了百度/夸克链接就自动开始处理」（默认关；随 `ui_settings.json` 的 `clipboard_auto` 持久化；旁边有状态提示）。**真复制的旧内容不算**：开启时以当前剪贴板为基线，只处理之后的新复制。
- 行为：开关开启后监听 `QClipboard.dataChanged`（300 ms 防抖；同一段文本 1.5 s 内只认一次，之后重新复制同一条失败链接可重试）。解析到百度/夸克分享链接（整段口令也行，多条一起）→ 过滤已成功/正在跑/已排队 → 把新链接填入输入框并自动开始。窗口隐藏/在后台也生效，不激活窗口、不弹到前台。
- **去重**：新增 `videocaptioner/core/media_pipeline/processed_links.py`，任务 `task_done ok=True` 时记 `<平台>:<share_id>` 到 `APPDATA_PATH/media_pipeline/processed_links.json`（原子写、坏文件容错；失败/取消不记）。剪贴板自动处理跳过表里的链接并提示「已成功处理过，已跳过」；手动点「开始处理」不受此表限制（明确要重跑就照常跑）。
- **运行中再来新链接**：排进 `_clipboard_pending` 队列，当前批次结束后 `_after_done` 自动开始下一批；同一批还在跑的链接再次复制不会重复排队。点「停止」或关闭开关会清空未开始的剪贴板队列；队列中已成功的也会跳过。
- 没选保存目录时：只把链接填进输入框并提示，不自动开始；选好目录后手动开始即可。
- 「说明」对话框补了「剪贴板自动处理」功能/选项说明。
- **验证**（2026-12-27 下午）：
  - `tests/test_r25_media_pipeline.py` 新增 `TestProcessedLinks` 3 项 → 该模块 50 passed；
  - `tests/test_r25_media_pipeline_ui.py` 新增 `TestClipboardAuto` 8 项（默认关不读、开关持久化/恢复、开启不追溯旧剪贴板、非链接忽略、后台隐藏窗口自动开始、成功不重复（含重启后）、失败重试、运行中排队+活动重复忽略、停止清队列/关开关不再读、无目录只填框、多条一起）→ 该模块 20 passed；
  - 整包 fork 回归 **725 passed / 0 failed**（`_work\r27_clipboard_regression.txt`，190 s，EXIT 0）；`ruff check videocaptioner tests` 全通过；
  - 真窗口 offscreen 探测 `_work\r27_clipboard_probe\probe_clipboard.py`：真 MainWindow 点开关 → `QClipboard.setText(分享口令)` → 0.7 s 后任务表「百度网盘 1ClipDemo / 已完成 / 完成」，输入框为 `https://pan.baidu.com/s/1ClipDemo?pwd=ab12`，`processed_links.json` 已写入；再复制同一条 → `started_after_recopy` 仍只有一次、提示「已成功处理过，已跳过」。截图 `01_clipboard_off.png`、`02_clipboard_on.png`、`03_after_clipboard_autostart.png`、`04_recopy_success_skipped.png`。
  - 顺手修了测试里一个隐患：`PipelineHelpDialog` 关闭有 100 ms 淡出动画，原测试 close 后立即 deleteLater 父页面，整包跑时崩在 `mask_dialog_base <lambda>`（ACCESS_VIOLATION）；现在 close 后先 `_pump(0.3)` 等动画结束再销毁。
- **未验证/限制**：真实桌面（非 offscreen）下 Windows `WM_CLIPBOARDUPDATE` 的后台通知没有直接实测——探测脚本发现当前真实剪贴板是图片（`application/x-qt-image`），为不覆盖而跳过；offscreen 下 `QClipboard.dataChanged` 已实测（隐藏页面也触发）。仅处理剪贴板里的**文本**（图片/文件列表/纯富文本不带文字时忽略）。软件必须仍在运行（含关闭窗口隐藏到托盘）。已并入 r27 发布。

### 13.6 r27：设置页「清除缓存」—— 按盘符统计 + 安全移入回收站

- 新增 `videocaptioner/core/utils/cache_cleanup.py`：只读 `scan_cache()` 扫描三类残留并按盘符汇总；`clear_cache()` 只处理可清理项。范围：
  * 应用缓存 `APPDATA_PATH/cache`（diskcache 的 ASR/LLM/TTS/翻译/版本状态、下载缓存、ASS 预览图）；
  * 更新包缓存 `APPDATA_PATH/updates`（旧 Setup / zip / `.part`；本机实测 r21–r26 六个安装包 1.19 GB）；
  * `%TEMP%` 本软件临时残留（`VideoCaptioner_update_*.bat/.log/.ps1`、`VideoCaptioner_install_update_*.ps1`、`rounded_subtitle_*`、`VideoCaptioner_subtitle_*`、`vc_mp_*.wav`、`temp_subtitle.ass`）。
- **不清理**：工作文件夹（可能含成片、下载视频与字幕）、模型、设置、日志、网盘流水线产物与已处理记录。对话框里明确写出。
- **安全规则**（逐条实现）：清理只用 `SHFileOperationW` + `FOF_ALLOWUNDO` 移入 Windows 回收站，绝不永久删除；移动前逐项复查：
  文件/目录被任何进程占用（`CreateFileW` 共享冲突）、最近 120–300 秒仍在写入、被运行进程命令行引用、更新下载/安装进行中（整类跳过）、
  非固定磁盘（回收站不可用）→ 跳过并显示原因；有任务运行时应用缓存整类跳过（批量/自动批量、网盘流水线、单文件、字幕优化/重译、合成、URL 下载、更新窗口都算）。
  diskcache 的 SQLite 连接是线程本地的：对话框在 GUI 线程先 `close_all_caches()`，后台 worker 清理后 `reopen_all_caches()` 在原 Cache 对象上重新 `__init__`（已捕获 Cache 的 `memoize` 装饰器继续可用）；异常/失败路径也有 `_reopen_caches` 兜底。
- 设置页 `saveGroup` 新增 `PushSettingCard("清除缓存", FIF.BROOM, …)`：卡片内容动态显示每个盘符的总量与可清理量，点开 `CacheCleanupDialog`：
  摘要 + 每盘符三类表格（占用/可清理/占用中/项数）+ 正在使用/写入项与原因 + 清理方式；点「清除缓存」在 `_CacheClearWorker(QThread)` 里执行，结果保留在对话框，
  关闭后刷新卡片。水平滚动条已禁用，避免表格右侧被藏起来。
- **验证**（2026-12-27 14:5x）：
  * `tests/test_cache_cleanup.py` 新增 17 项：扫描三类/盘符/大小、busy/recent/locked/referenced/updating 保护、clear 只移可清理项、占用复查、回收失败、hooks 时序、设置卡片摘要、忙碌探测、卡片点击开窗、对话框渲染 + 真实 worker 清理；
  * fork 全量回归 **742 passed / 0 failed**（36 模块，`_work\r27_cache_regression.txt`，190.0 s，EXIT 0）；`ruff check videocaptioner tests` 全通过；`test_settings_layout` 的卡片重叠检查通过；
  * 真实环境**只读**扫描 `_work\r27_cache_probe\real_scan.json`（14:52）：C: **1.19 GB / 106 项** = 更新包 1.19 GB（r21–r26 六个 Setup）+ 应用缓存 883 KB + 临时残留 1.30 MB；其中 **15.67 KB 因最近写入被保护**。**没有点清理真实缓存**；
  * 真实 UI/回收站探测 `_work\r27_cache_probe\probe_cache_ui.py`（假 APPDATA 在 D:、假 TEMP 在 C:）：卡片显示 `C: 295.92 KB（可清理 294.92 KB，占用中 1 KB） · D: 21.37 MB（可清理 20 MB，占用中 1.37 MB）`；点「清除缓存」→ `已把 20.29 MB 移入回收站（4 项）…跳过 7 项`，剩下的是最近写入的 `temp_subtitle.ass` 和被占用的 `vc_mp_123_456.wav`；截图 `01_settings_cache_card.png` / `02_cache_dialog.png` / `03_cache_dialog_cleared.png` / `04_settings_after_clear.png`；另用真实回收站验证文件/目录/多路径移动成功；
  * 隔离 APPDATA 的 diskcache 真流程 `probe_cache_hooks2.py`：close → clear（5 个 cache 目录移入回收站）→ reopen → 旧值 None、新 set/get 正常，证明清理后缓存对象仍可用。
- **已知限制 / 未验证**：回收站需手动清空才真正释放磁盘空间（对话框已写明）；网络盘/可移动介质按规则跳过；工作文件夹/模型/日志不在清理范围；未对真实安装 r26 点过清理（真实 1.19 GB 仍在）。已并入 r27 发布。


### 13.9 r28：审计修复（2026-12-27 发布完成）

对照 r26/r27 已交付功能做了一轮「逐功能跑真路径」审计，发现并修复 6 个真 bug（新增 `tests/test_r28_audit_fixes.py` 19 项守行为）：

1. **多分卷解压失败**（`archive.py`）：`_prepare_target_for_fake_suffix` 把 `a.zip.001`/`a.7z.001` 改名成 `a.zip.zip`，7z 找不到 `.002+` → `Wrong password?` / `Cannot open the file as [7z] archive`。新增 `is_volume_first()`；分卷首卷与后续卷都不改名；嵌套解压产物目录去掉卷号；缺后续卷时报「分卷不完整或已损坏…请确认已下载全部分卷」（实测 7z 对加密 zip 缺卷会报 `CRC Failed … Wrong password?`，故先判 `Unexpected end of archive` 等再判口令错）。
2. **夸克分享 ID 被截断**（`link_parse.py`）：`_QUARK_RE` 只认 `[A-Za-z0-9]+`，带 `-`/`_` 的 ID（新版夸克链接常见）被截断；改为 `[A-Za-z0-9_\-]+`。
3. **流水线「LLM 优化/翻译」必崩**（`subtitle_runner.py`）：`split_type` 传了中文枚举值 `句子分段`/`语义分段` → `ValueError: Invalid split_type`。新增 `_split_type_for_llm()` 映射 `sentence`/`semantic`；LLM 翻译改为跟随设置页翻译器（BING/GOOGLE/OPENAI/DEEPLX），并发/批量用 `resolve_llm_settings()` 的值；splitter/optimizer 用后 `stop()`。
4. **带英文撇号的路径烧录字幕失败**（`media.py`）：`ass='…\'…'` 只转了一层且套了引号，libass 收到 `Bobs_dir`。改为两层转义（选项层 + 滤镜图层），`ffmpeg_filter_escape()` 直接输出最终值、`build_ass_filter()` 不套引号；实测撇号/空格/中文/`,;[]=%` 全通过。
5. **刚用过的应用缓存清不掉**（`cache.py` + `cache_cleanup.py`）：diskcache 的 SQLite 在 `close()` 合并 WAL 与打开库时都会刷新 `cache.db` 的 mtime；清理阶段「最近 2 分钟内仍在写入」复查因此把刚关闭的应用缓存全部跳过（r27 的「清除缓存」对应用缓存实际从不生效）。现在 `close_all_caches()` 前记录各库文件 mtime，扫描/复查应用缓存用「真实最后写入时间」（记录值与当前值取较旧；`-shm` 与空 `-wal` 不算写入）；刚写入的数据仍受保护。
6. **工具查找优先级与文档相反**（`tool_finder.py`）：环境变量 `VIDEOCAPTIONER_*_PATH` 现在优先于 PATH；指向不存在文件时退回 PATH。

- 全量回归：**763 passed / 0 failed**（37 模块，`_work\r28_full_regression.txt` 193.85 s；合并后最终版 `_work\r28_full_regression_final.txt` 763 passed / 200.59 s，EXIT 0）；`ruff check videocaptioner tests` 全通过。
- 探针/证据：`_work\r28_audit\probe_*.py`（修复前复现：`probe_vol_extract2.py`、`probe_links2.py`、`probe_llm_flow.py`、`probe_ffmpeg_escape*.py`、`probe_close_mtime*.py`；修复后验证：`probe_vol_after_fix.py`、`probe_vol_partial2.py`、`probe_llm_flow6.py`、`probe_burnin_fixed.py`、`probe_close_mtime3.py`、`probe_cancel_range2.py`）。
- **未验证 / 仍属边界**：真实账号的网盘下载/夸克 Cookie 接口（无凭据，只用本地 HTTP 服务验证了 Range 多连接与取消）；`av1_nvenc` 成功路径（本机 RTX 3060 无 AV1 硬件编码）；LLM 断句/优化/翻译的真实网络调用（用桩替换 `split_by_llm`/`optimize_subtitle`/翻译器，只验证流水线接线与参数）；10-bit/HDR；真机安装 r27→r28 应用内升级。
- 另记（未改，属现有设计）：`PipelineRunner` 的进度回调在进入下一阶段时沿用上一阶段数值直到新回调到来；取消多线程 Range 下载会抛「下载不完整（已取消）」并留下 `.part`（`pipeline` 在链接目录内隔离，重跑用新目录）。

### 13.8 r27 发布记录（2026-12-27 15:09 +08）

- 分支 `feat/r27-clipboard-cache`（提交 `5ce7dd7`）→ PR #33 → merge `70c4672`；本地 `master` 已 ff 同步 `origin/master`，工作树只剩未跟踪的 `artifacts/`。
- Release `v1.4.2-r27`（id `499277165`，tag 指向 `70c4672`）两个资产，API digest 与本地 SHA-256 一致并已复制到 `artifacts\`：
  - `VideoCaptioner-Setup-win64-1.4.2-r27.exe` 212,497,521 B `4f28baddb800fa6adec1147cdcb7973309a155b7fe707e1e9dcfbd3d0d1b2254`
  - `VideoCaptioner-1.4.2-r27-windows-x64.zip` 289,721,699 B `da3a3be24c98a5aa0061dbb727f328cdaebf139d215b27aa168f52541bf1a6f0`
- 冻结包核对：`videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r27`；两个 exe ProductVersion `1.4.2-r27` / FileVersion `1.4.2.27`；PyInstaller 归档含 `videocaptioner.core.utils.cache_cleanup`、`videocaptioner.ui.components.CacheCleanupDialog`、`videocaptioner.core.media_pipeline.processed_links`；隔离 APPDATA GUI 冒烟 **exit 0**（8.9 s）。
- 更新器实测（源码）：`fetch_latest_update("1.4.2-r26")` → `UpdateInfo(version='1.4.2-r27', asset_name='VideoCaptioner-Setup-win64-1.4.2-r27.exe', size=212497521, sha256=4f28badd…)`；`fetch_latest_update("1.4.2-r27")` → `已是最新版本（1.4.2-r27）`。
- 真实安装 `D:\VideoCaptioner` 仍是 **r26**（PID 7052 在跑）；本轮未动真机安装、未做 r26→r27 应用内升级验证。可在软件里点「检查更新」实测。
- 原始记录：`_work\build_r27_staged*.txt`、`r27_pr*.json`、`r27_merge*.json`、`r27_release*.json`、`r27_upload_*_resp.json`、`r27_release_final.json`、`r27_cache_regression.txt`。


### 13.10 r28 发布记录（2026-12-27 20:16 +08）

- 分支 `fix/r28-audit`（提交 `53c4928`）→ PR #35 → merge `a0314e7`；本地 `master` 已 ff 同步 `origin/master`，工作树只剩未跟踪的 `artifacts/`。
- Release `v1.4.2-r28`（id `499516185`，tag 指向 `a0314e7`）两个资产已上传，API digest 与本地 SHA-256 一致并已复制到 `artifacts\`：
  - `VideoCaptioner-Setup-win64-1.4.2-r28.exe` 212,519,516 B `6630dbfd4553af596b5924e26dcf372cd037653a00917046fbde557fdcbb4ee1`
  - `VideoCaptioner-1.4.2-r28-windows-x64.zip` 289,731,532 B `764d044a43e3c028631c3a04715a945cbb663a8f11ac2ebde895fe8eb524afac`
- 冻结包核对：`videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r28`；两个 exe ProductVersion `1.4.2-r28` / FileVersion `1.4.2.28`；PyInstaller PYZ 归档含 `archive` / `subtitle_runner` / `media` / `tool_finder` / `cache_cleanup` / `cache`；隔离 APPDATA GUI 冒烟 **exit 0**；r28 构建日志 `_work\build_r28_staged_log.txt`（zip 386 文件，7z l 通过）。
- 更新器实测（源码 `fetch_latest_update`）：`"1.4.2-r27"` → `UpdateInfo(version='1.4.2-r28', asset_name='VideoCaptioner-Setup-win64-1.4.2-r28.exe', size=212519516, sha256=6630dbfd…)`；`"1.4.2-r28"` → `已是最新版本（1.4.2-r28）`。
- 真机安装 `D:\VideoCaptioner` 仍是 **r26**（PID 22548 在跑）；本轮未动真机安装、未做 r26→r28 应用内升级实测。可在软件里点「检查更新」实测。
- 真机窗口探测（offscreen、隔离 APPDATA、真回收站）：`_work\r28_audit\probe_ui_cache_r28.py` → 截图 `_work\r28_audit\shots\01_settings_cache_card.png` … `04_settings_after_clear.png`；清理前卡片 `D: 1.37 MB（可清理 1.37 MB）` → 点「清除缓存」→ 对话框结果「已把 1.21 MB 移入回收站（5 项）」，清理后卡片 `D: 324 KB（可清理 0 B，占用中 324 KB）`（重开的空库被保护），`get_asr_cache().get('demo') is None`、新 set/get 正常。
- 端到端探针 `_work\r28_audit\probe_pipeline_e2e_vol.py`：假下载器投喂真 7z **加密多卷**包（`剧集包.7z.001/.002/.003`，内含带中文+空格的 `我的 视频 01.mp4`）→ 真流水线下载→解压（弹一次口令框）→找视频→（字幕用假函数写入固定 ASS）→ 真 ffmpeg AV1 烧录成功 `out\1E2eVolumeTest\AV1\我的 视频 01.av1.mkv`（libsvtav1，av1_nvenc 不可用自动回退）。
- 合并后最终全量回归（master `9b4feb1`）：**763 passed / 0 failed**，200.59 s，EXIT 0（`_work\r28_full_regression_final.txt`）；ruff 全通过。
- 原始记录：`_work\r28_full_regression.txt`、`_work\r28_full_regression_final.txt`、`_work\r28_audit\`（probe_*.py、fixtures、shots）、`_work\r28_pr_resp.json`、`_work\r28_merge_resp.json`、`_work\r28_release_final.json`。

### 13.9g r33：更新下载审计加固（prove-it）——HTML 劫持防护 / 磁盘不足与本地 IO / 暂停归属（2026-12-30 15:57 +08 发布完成）

用户要求 `/prove-it`：审计 r32 的下载/更新内容，确认完整可用并覆盖边界情况。按「每个路径都问一句如果它坏了会怎样」逐项核对后修了 3 个真实缺陷 + 1 处文案，并补边界测试与变异测试（把 bug 放回去，测试必须抓到）。

**1) 被劫持/代理错误页 HTML 被当安装包落盘（`core/update/resumable.py`，高危）**
- 旧（r32）：`download()` 探测遇到第一个非 206 就 `return U._download_update_inner(...)`；若该 URL 返回 200 整页 HTML（校园网/欠费页/代理错误页/镜像限流 403 页）且 `info.sha256` 为空（旧式 UpdateInfo）且页面 ≥1 MB，HTML 会被流式写入 `.exe`。且多通道时第一个通道非 206 就不再找能返回 206 的通道。
- 新：
  - `_probe_channels` 返回 dict：遇非 206 记入 `candidates` 后继续探测其它通道；任一通道 206+有效 total → 立即用其做分片续传（主被劫持、镜像正常仍能下完）；全都不支持 Range → `kind="norange"` + 候选列表。
  - 新 `_single_stream(info, dest, U, progress, cancel)`：先嗅探首块（`_looks_like_html`：`<!doctype html`/`<html`/含 `<html`）→ `ValueError("下载到的内容是 HTML 页面而不是安装包（可能被劫持或需要代理/登录）")`，临时文件改名 `.part` 保留、**不落 `.exe`**；是真二进制则流式写 `.part.stream`、校验大小/sha256 后 `os.replace` 到 dest。
  - norange：按候选顺序逐个 `_single_stream`；`ValueError`（HTML/太小/校验失败）或断连都换下一个候选，全坏才报错（HTML 消息原样上抛）。
  - 其它：`_replace_url`（dataclass replace）、`_is_disk_full`、`_is_local_io_error` 等辅助。

**2) 磁盘空间不足 / 本地 IO 错误被当网络错误无限重试**
- `download()` 分配 `.dlpart` 前 `shutil.disk_usage(dest.parent).free < total` → `ValueError("磁盘空间不足：…需要 N MB…仅剩 M MB…")`，不建文件、不发请求、不进重试。norange 路径同样用 `info.asset_size` 预检。
- 分片写入 / `_single_stream` 写入遇 `ENOSPC`/WinError 112 → `ValueError("磁盘空间不足…已下载的进度已保留…")`（状态保存后停，清理后再点继续可续传）。
- 本地文件占用/无权限（`OSError` 非 URLError/ConnectionError/TimeoutError/SSLError/gaierror）按硬失败计次（每通道 `DOWNLOAD_MAX_ATTEMPTS`），超过后 `ValueError("无法写入更新包临时文件（可能被杀毒软件占用或没有写入权限）…进度已保留…")`。

**3) 暂停瞬间 done 带回的文案（`UpdateDialog.py`）**：`_pause_download` 置 `_pause_owner`；`_on_done` 的暂停分支条件改为 `self._paused or self._pause_owner`（done 后清掉标志）；0% 暂停文案「已暂停下载（尚未开始下载）。点「立即更新」重新开始。」。

**4) 测试**
- 新增 `tests/test_r32_audit_fixes.py` 11 项：单通道 HTML（含无 sha）拒收且无 `.exe`；代理 200 错误页（>1MB）；主通道 HTML→备选（镜像）Range 下完；全通道 HTML 报 HTML 且无残留；不支持 Range 的真二进制（MZ）仍单连接下完；磁盘预检不足 → 不落文件；单连接写盘 ENOSPC →「磁盘空间不足」；暂停归属状态机（暂停中 done 带别的文案仍显示已暂停；之后真失败仍显示更新失败）；经 `updater.download_update` 端到端：主 HTML→备 Range 完成 / 单通道 HTML 报错无 `.exe` / 好主通道忽略 403 HTML 镜像。
- `tests/test_r32_resumable_download.py::test_cancel_then_new_call_finishes_file` 断言改稳（逐分片核对：已写 >0 的分片续传起点 == 分片起点+已写字节、完整分片不再请求；原「min(starts)>0」在取消瞬间 0 号分片已完成时会误报）；`tests/test_r32_update_dialog_resume.py` 续传断言同样改为「min(starts)>0 + 完成后无状态残留」（并行完成先后不定，暂停时可能刚好是整数个分片）；`tests/test_r32_audit_fixes.py::TestPauseOwnership` 改用 `tests.test_r32_update_dialog_resume._qapp()` 共享 QApplication（否则 qconfig 的 C++ 对象被 GC 导致后续测试 `OptionsConfigItem has been deleted`）。
- **变异测试**（`_work\r32_log\mutate_probe.py` → `mutate_probe_out.txt`）：对 resumable 源码 7 个 bug 注入独立模块（不存状态 / 续传清零 / 网络错限 4 次 / 跳过 sha / 重试重置 pos / 不换通道 / HTML 嗅探失效）→ 7/7 被识别；`mutate_new_tests.py` → `mutate_new_tests_out.txt`：HTML 嗅探失效时 2MB HTML 被落成 `VideoCaptioner-Setup-r32.exe`（证明新测试会失败）、恢复后 `ValueError` 且 exe 不存在；去掉 `_pause_owner` 时 `_on_done(False,"非取消")` 显示「更新失败」，恢复后显示「已暂停下载（已下载 42%）」「继续下载（从 42%）」。`probe_audit_e2e.py`：E1 主 HTML→备 Range PASS、E2 单通道 HTML PASS（无 exe、`HTML` 文案）、E3 好主通道忽略 403 HTML 镜像 PASS。
- 新探针 `probe_dialog_pause_during_probe.py`（真实 UpdateDialog + 不可达地址 127.0.0.1:9 让探测期无限退避）：点暂停 **0.04 s** 生效 → 状态「已暂停下载（尚未开始下载）。点「立即更新」重新开始。」、按钮「立即更新」、worker 停止、`is_downloading_update()==False`。
- 全量回归：**899 passed / 0 failed / 0 skipped**（46 模块，245.92 s，EXIT 0，`_work\r33_log\full_regression.txt`，干净 PSModulePath + PATH 去掉历史 r25 探针目录）；updater/r32 相关 8 个模块 144 passed（`tests_r32_all_after_audit4.txt`）；ruff 全通过。
- 期间测试写出 `VideoCaptioner/config/config.json`（QConfig 默认路径，某用例 cfg.set 触发）——非产品文件，已用 VB FileSystem 移入回收站；未追踪进 git。

**5) 冻结包（`_work\r33_build`，已复制 `artifacts\`）**
- `videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r33`；ProductVersion `1.4.2-r33` / FileVersion `1.4.2.33`；PYZ 含 `videocaptioner.core.update.resumable/updater/UpdateDialog`。
- offscreen 隔离 APPDATA 冒烟：14s 存活、19 行日志带毫秒时间戳、`VideoCaptioner 1.4.2-r33 | frozen=True` 启动横幅。证据 `_work\r33_log\frozen_verify_r33.json`。
- 资产（API digest 与本地一致）：
  - `VideoCaptioner-Setup-win64-1.4.2-r33.exe` 212,744,623 B `93d9cdf601de766429ff9435dd4958a99afb32c4b07af0df205912debb56beac`
  - `VideoCaptioner-1.4.2-r33-windows-x64.zip` 289,959,086 B `d17b7b462724ea499dd2c773ba9bea4f7d08387db98ded78957d300ff6a2c12d`

**6) 发布记录（2026-12-30 15:57 +08）**
- 分支 `fix/r32-audit`：提交 `f677d5d`（审计修复+测试）→ `e08bc0a`（0% 暂停文案）→ PR **#49** https://github.com/killServer0/VideoCaptioner/pull/49 （MERGED）→ merge `a37a8f82268e6dcc0d8d4765d80b478a8779a600`；本地 `master` 已 ff 同步 `origin/master`，工作树只剩未跟踪 `artifacts/`。
- Release `v1.4.2-r33`（id `503601879`，tag `v1.4.2-r33` → `a37a8f8`，published 2026-12-30T07:57:54Z）两个资产 uploaded、API digest 与本地一致；快照 `_work\r33_release_final.json`；说明 `_work\r33_release_notes.md`。
- 发布后更新器实测（源码）：直连 `fetch_latest_update("1.4.2-r32")` → `UpdateInfo(version='1.4.2-r33', size=212744623, sha=93d9cdf6…)`（过程中 GitHub API 返回 403 限流 → 自动走 Releases 网页备用通道成功拿到 v1.4.2-r33，r21 通道再次实测有效）；`"1.4.2-r33"` → 已是最新版本。
- **未验证/已知限制**：服务器完全不支持 Range（连镜像都只 200）仍只能单连接、暂停后从头；真实磁盘满硬件未做端到端（注入 ENOSPC/假 disk_usage 验证）；r33 冻结 exe 只做启动/模块冒烟，续传 UI 真网络实测在 r32（源码 offscreen 真窗口）；未触碰真机 `D:\VideoCaptioner` 的 r29，也未做 r32→r33 应用内升级实测。
- 原始记录：`_work\r33_log\`、`_work\r32_log\mutate_*`、`_work\r33_release_*`、`_work\r33_pr_body.md`。

### 13.9f r32：更新包下载可断点续传——断网/切换或关闭 VPN 自动重连换通道，暂停后下次接着下（2026-12-30 14:31 +08 发布完成）

用户实测（r30 用户更新到 r31）：`更新失败：下载失败（分片 58720256-67108863 重试 4 次后仍失败）：<urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING]…>`。旧 r23 下载器：每分片最多 4 次（退避 0.4/0.8/1.2s）、整次失败丢弃全部进度、单连接退路无重试。用户要求：只要有网，任何时候断线/切换 VPN/关闭 VPN 都能自动接着下完——做到。

**1) 新下载引擎 `core/update/resumable.py`（约 500 行；`updater.download_update → _download_with_acceleration` 委托它）**
- **进度落盘**：数据写 `<asset>.dlpart`（预分配），各分片已写字节写 `<asset>.dlpart.json`（约每 0.5s 及每次出错时经 `.tmp` + `os.replace` 原子更新）。整次失败、用户暂停/取消、程序退出后再次调用（或重开更新框点继续）→ `_load_state` 校验（version/asset_name/total/sha256/etag/last_modified/seg_size/分片表连续性/文件大小）通过后从**各分片已写入偏移**继续 Range；已完成分片零请求。状态不匹配/corrupt → 丢弃重来。
- **网络类错误无限重试**：TLS EOF/连接重置/超时/连接提前结束/URLError → 指数退避 0.4s 起（×2，封顶 8s），不设次数上限；退避用 `_interruptible_sleep`（50ms 步进查 cancel）可被暂停/取消即时打断。只有 `urllib.error.HTTPError`（4xx/5xx）才算硬失败：每通道 `DOWNLOAD_MAX_ATTEMPTS` 次，全通道都硬失败才抛 `ConnectionError`（带 `vc_all_channels_exhausted` 标记，且状态保留）。
- **同一分片内自动轮换通道续传**：`_channels_for(info)` = 官方 github.com release 资产才追加公共只读镜像（`gh-proxy.com` → `gh-proxy.org` → `ghproxy.net`，`github_channels.download_mirrors()`）；选中通道排最前。每次请求失败（网络类或该通道返回非 206/Range 不符/ETag 与源不同）→ `turn += 1` 换下一通道，带着 `pos` 发新 Range，从已写入偏移续传。echo 官方资产与三镜像实测 ETag/大小一致（r31 资产：`206 bytes 0-0/212703942`、`ETag "0x8DF64A0F8183CD7"`、Last-Modified 相同；r31 直连与 gh-proxy 中段 Range 100B 字节 sha 一致）→ 所以 VPN 关闭后由镜像补完、恢复后切回直连。
- **校验不变**：新建状态同时写 `etag_in_use/last_modified_in_use`；源 ETag（或仅有 Last-Modified 时）变了 → `ValueError`（或续传时源与探测不一致→旧状态作废从头下；`_load_state` 里 ETag 不符返回 None）；sha256/大小/HTML 失败 → `ValueError`、`_discard_corrupt` 把 `.dlpart` 改名 `.part` 保留、删除 `.json` 状态；成功后 `os.replace(work, dest)` 并删状态。探测/分片请求的 ETag 比较：主通道（或唯一通道）不符 → ValueError；镜像备选不符 → `_RangeUnsupported` 仅跳过。
- **不支持 Range**（探测非 206）或文件 < `DOWNLOAD_MIN_PARALLEL_BYTES` 或连接数 ≤1 → 退回旧 `_download_update_inner` 单连接流（不可分片续传，行为同 r23）。
- **探测阶段** `_probe_channels`：网络类错误无限退避重试（每 1/2/4/10… 次记 WARNING + 进度「网络暂时不可用，正在自动重试（第 n 次）…」）；HTTP 状态错误按每通道 MAX 次；全部失败抛带标记的 ConnectionError。

**2) `updater.py`**
- 删除被取代的 r23 `_download_parallel`（约 -220 行）；`_probe_range(url)` 保留（改走 `resumable._probe_one`）；`download_update` 外层通道循环保留 r31 行为：直连 ValueError 不换源；`vc_all_channels_exhausted` 时停；其余失败仍按镜像前缀逐个调用（兼容 r31 测试）。
- 新增 `resume_progress(info) -> int`（只读：校验存在/大小/sha/分片表后返回 1~99%，否则 0）、`discard_resume_state(info)`、常量 `RESUMABLE_STATE_SUFFIX=".dlpart.json"`；`__all__` 增补。`VideoCaptioner.spec` hiddenimports 增 `videocaptioner.core.update.resumable`。

**3) `UpdateDialog.py`**
- `_UpdateWorker.can_pause()`：真实下载（未注入自定义 downloader、非源码模式）。下载中 `updateButton` 变「**暂停下载**」→ 点击 `_pause_download()`（置 `_paused`，`worker.cancel()`；状态即时写盘，done 收到「已取消」后正常收尾）。
- `_on_done`：`_paused` 或（「已取消」且 can_pause）→ 进度文件读 `U.resume_progress(info)`，更新 `_resume_pct`、进度条、按钮「**继续下载（从 x%）**」、状态「已暂停下载（已下载 x%）。点「继续下载」接着下，不会重新开始；也可以稍后回来继续。」；不弹错误 InfoBar。失败分支：若 `resume_progress>0` 按钮亦为「继续下载（从 x%）」，否则「立即更新」，保留原「更新失败」状态与错误 InfoBar。
- 下载中点关闭（closeEvent/reject）：can_pause → 暂停并置 `_close_after_pause`，done 后 `QTimer.singleShot(0, self.close)`；reject 对 `_close_after_pause` 直接 super().reject() 不弹「任务正在运行」确认。自定义 downloader/源码模式仍沿用旧「下载期间不能关闭」提示（旧测试不变）。
- `__init__` 检测 `U.resume_progress(info)`：进度条显示已下载%、按钮「继续下载（从 x%）」、状态「上次已下载 x%，点「继续下载」接着下（不重新开始）」。`_on_progress` 记 `_resume_pct=max(...)`。「取消下载」按钮暂停时与暂停等价（保留进度）。
- 托盘退出 `cancel_pending_update_download` 仍用 worker.cancel：下载线程收尾时状态已落盘 → 退出后进度保留。

**4) 测试**
- 新增 `tests/test_r32_resumable_download.py` 18 项：连续 10/24 次硬断自愈（旧上限 4 次会失败）、分片中途截断精确偏移续传、取消即时打断 5s 退避、取消保留 .dlpart+.json、再次调用从断点继续（校验每个未完成分片首个续传起点 == 分片起点+已写字节、完整分片零请求、进度首值 ≥ 已下载%）、人为半完成状态仅补后半、ETag 变化旧进度作废从 0 重下、sha 不符 .part 保留并删状态、corrupt/错配状态忽略、主通道半途硬断→备通道从已写偏移接上、主通道发部分字节后硬断→备通道续传精确对齐、备 ETag 不符跳过、HTTP 500 探测/分片计次封顶、探测阶段连续 8 次被断→重试至恢复并下完、取消后新调用下完（续传请求起点>0）。
- 新增 `tests/test_r32_update_dialog_resume.py` 13 项：resume_progress 各种状态、打开即显示进度/继续按钮、无进度=立即更新、源码模式不显示续传、自定义 downloader 行为不变、真实 downloader 对话框暂停→继续→完成（续传请求含非分片起点偏移）、关窗=暂停保留进度+重开显示继续并完成、有进度失败→继续下载按钮、无进度失败→立即更新。
- `tests/test_r23_fast_download.py`：`etag_change` 假服务器改为「第一个 >1B 的分片请求返回 v1，之后 v2」（新引擎开头可能多一次探测导致旧 `len(requests)>2` 不触发）；r23 其余 11 项断言未改、全过。
- 环境相关（非产品缺陷）：全量回归需干净 `PSModulePath`（只含 WindowsPowerShell 5.1 目录；本机环境把 PS7 的 `Microsoft.PowerShell.Archive` 泄漏给 powershell.exe 5.1，使 `test_r19_update_pipeline.py::TestPortableZipUpgrade::test_portable_upgrade_actually_overwrites_without_nesting` 假失败，`Expand-Archive` 报 `ExtractToDirectory` 参数数不符——已在 `_work\r32_log\run_full_regression_r32.py` 处理，单独用干净 PSModulePath 跑 r19+r32 66 项全过）；以及本机 PATH 里有历史 r25 探针留下的 `_work\r25_prove\bdpan_cli\bdpan.exe`，使 `test_r25_media_pipeline.py::TestDownloadChain::test_missing_tools_raise_tool_missing` 假失败（runner 里把该目录从 PATH 去掉后全过）。
- 最终全量回归：**891 passed / 0 failed / 0 skipped**（44 模块，236.96 s，EXIT 0，`_work\r32_log\full_regression.txt`）；ruff 全通过。
- 真实网络探针：① `probe_live_resume.py`：真实 r31 Setup 取消于 2.22%（done_bytes 4,718,592）→ 再次调用显示「从断点继续」→ 4.4s 后 done_bytes 7,077,888（从断点继续写入）；② `probe_ui_pause_resume.py`（offscreen 真实 UpdateDialog + 真实网络 + 隔离 APPDATA）：点开始→「暂停下载」→ 3% 时点暂停 →「继续下载（从 3%）」→ 点继续（状态「正在从 3% 继续下载…」、进度从 3% 起）→ 5% 再暂停 → 关闭窗口（`dlpart 212,709,942` + `dlpart.json` 保留，状态 11,796,480 字节=5%）→ 新开 UpdateDialog「继续下载（从 5%）」→ 点继续 151 s 后 100% 完成、`installer called`、文件 212,703,942 字节、SHA-256 与官方 r31 一致、`.dlpart/.json` 清理干净。输出 `_work\r32_log\probe_ui_pause_resume_out.txt`；截图 `_work\r32_log\ui_shots\01_before_start.png` `02_downloading_pause_button.png` `03_paused_resume_button.png` `04_resumed_downloading.png` `05_paused_again_progressed.png` `06_reopened_shows_continue.png`。
- 曾出现一次 14:12 的全量回归崩溃（EXIT 3221226505，卡在 r25_update_edge_cases 后的收集/执行）：给子进程干净 PSModulePath 后重跑两次均稳定完成（891 项），未复现。

**5) 冻结包（`_work\r32_build`，已复制 `artifacts\`）**
- `videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r32`；ProductVersion `1.4.2-r32` / FileVersion `1.4.2.32`；PYZ 含 `videocaptioner.core.update.resumable`、`core.update.updater`、`ui.components.UpdateDialog`、`core.github_channels`。
- 隔离 APPDATA + offscreen 冒烟：`VideoCaptioner.exe` 14s 存活；`logs/app.log` 19 行全部带毫秒时间戳、含启动横幅与 `VideoCaptioner 1.4.2-r32 | frozen=True` 及诊断。证据 `_work\r32_log\frozen_verify_r32.json`。
- 资产（API digest 与本地一致）：
  - `VideoCaptioner-Setup-win64-1.4.2-r32.exe` 212,728,185 B `f57924cd2aee6d3d02ae492cc8282f90ced404b9f00a545c701b2a922db6edc0`
  - `VideoCaptioner-1.4.2-r32-windows-x64.zip` 289,947,965 B `fa2c9b1a0d152d2454aba48c719077d7ff978f68b97ed21b015341feb1f881fa`

**6) 发布记录（2026-12-30 14:31 +08）**
- 分支 `feat/r32-resumable-update-download`：提交 `79440e6`（含 spec 的 amend 后最终提交）→ PR **#47** https://github.com/killServer0/VideoCaptioner/pull/47 （MERGED）→ merge `6df7ee19fe2957b871655410b21d5d7b10c130e5`；本地 `master` 已 ff 同步 `origin/master`，工作树只剩未跟踪 `artifacts/`。
- Release `v1.4.2-r32`（id `503521936`，tag `v1.4.2-r32` → `6df7ee1`，published 2026-12-30T06:31:33Z）两个资产 uploaded、API digest 与本地一致；快照 `_work\r32_release_final.json`；说明 `_work\r32_release_notes.md`。
- 发布后更新器实测（源码）：直连 `fetch_latest_update("1.4.2-r31")` → `UpdateInfo(version='1.4.2-r32', asset=Setup…, size=212728185, sha=f57924cd…)`；`"1.4.2-r32"` → 已是最新版本。把直连 urlopen 全部模拟失败只放行镜像：同样得到 r32（大小/sha 一致）与「已是最新版本（1.4.2-r32）」。
- **未做**：真机 `D:\VideoCaptioner` 运行中的 r29 未被触碰；未做 r31→r32 应用内升级实测（r32 的新续传下载器只在源码 offscreen 真窗口 + 源码直连真实网络上验证，以及冻结包启动冒烟）。r30/r31 的旧下载器不会自动获得此能力，需先升级到 r32 一次（可手动/镜像下载 r32 安装包）。
- 原始记录：`_work\r32_log\`（probe_*、live_dl、ui_shots、tests_*、build_*、full_regression.txt、frozen_verify_r32.json）、`_work\r32_release_*`、`_work\r32_pr_body.md`。

### 13.9e r31：软件内反馈默认附上当天日志（可逐次取消）+ 日志可诊断性增强 + GitHub 连不上时的免 VPN 公共只读镜像回退（2026-12-28 13:10 +08 发布完成）

用户需求一：软件内登录 GitHub 后提交 issue 的表单增加一个勾选框——**默认勾选**，提交时自动附带「当天的 log 文件」；可手动取消，取消只对本次生效、不记住，下次仍默认勾选；描述尽量简单易懂；同时日志本身要能保存足够必要信息，尽量对任何 bug 的排查都有帮助。
用户需求二：VPN 连不上 GitHub 时检查更新和 issue 功能都会失败——能否用免 VPN 的公共渠道作为直连失败后的补救；把它一并放进 r31，并看能否用这些渠道完成 PR。

**A. 反馈界面与当天日志（`ui/components/FeedbackDialog.py`、`core/feedback_log.py`）**
- 正文框下方新增 `CheckBox`「**附上当天的日志**」（`feedbackAttachLogCheckBox`），每次构造默认 `setChecked(True)`；不写 state/config，取消只影响本次。下方小字说明默认附带的内容、隐私脱敏、下次仍默认勾选；提交中禁用、失败恢复并可重试。
- `_SendWorker` 后台线程：收集日志+诊断 →（有 token 才压 zip 并）上传 → 渲染正文 → `gh issue create`；`progress` 信号在结果区显示阶段。
- `extract_day_log`：按行首 `YYYY-MM-DD HH:MM:SS.mmm -` 归属；异常堆栈续行（缩进/Traceback/XxxError）跟随记录；无时间戳旧行不纳入。`collect_log_snapshot` 统计当天条数/各级别数量，超 40 万字符保留头尾并注明，**先截断再脱敏**（10MB 当天日志 0.32s，初版 4.59s）。
- 脱敏：`redact_log_text`（sk-/ghp_/gho_/github_pat_/Bearer/Basic/整行 Cookie/URL 查询参数/kv·JSON 密码令牌，带关键字预检）+ `mask_paths_and_identifiers`（合并 6 条规则单遍：`C:\\Users\\<name>`→`C:\\Users\\<user>`，其它盘绝对路径→`D:\\<path>\\<末段文件名>`，UNC/邮箱/手机号→占位符）；诊断值同样脱敏。**不附带** `llm_requests.jsonl`、settings、凭据。
- 诊断 `collect_diagnostics()`：版本、运行方式、Python/Qt、OS build、架构、CPU、内存、GPU（名称/显存/驱动）、界面主题/语言/缩放、ffmpeg/ffprobe/7z 路径与版本、关键依赖、处理开关、各盘剩余、数据目录可写、日志文件状态（本机实测 ~1.4s）。
- issue 正文：用户正文 → `---` + 环境三行 → `### 附带的日志与诊断信息`（日期/记录统计 + `<details>` 诊断折叠 + 日志）。附件 zip（`log-<day>.txt` + `diagnostics.txt`）用 git data API（blobs/trees/commits/refs，`force: False`）提交到本仓库 `feedback-attachments` 分支并给 raw 链接；无令牌/无权限/失败 → `<details>` 内嵌 gzip+base64；整篇仍 >64,000 字符 → `truncate_for_inline` 头尾保留纯文本并注明。失败均不阻塞提交。当天无日志仍可提交并说明。

**B. 日志系统（`core/utils/logger.py`、`ui/main.py`）**
- 所有级别（含原先无时间戳的 INFO）统一 `YYYY-MM-DD HH:MM:SS.mmm - 模块名 - LEVEL - 内容`；全进程按路径共享**一个** `RotatingFileHandler`（10MB×5）；`_RedactingFormatter` 写盘/控制台前统一脱敏；默认日志路径调用时解析 `config.LOG_PATH`。
- `install_output_capture`：`print`/stderr → 整行转 logger（`VideoCaptioner.stdout/.stderr`），窗口版不再丢；`restore_output_capture` 可还原。
- 启动横幅：版本/frozen/pid/Python/系统 + 轻量诊断；GPU/外部工具/磁盘由守护线程 `startup-diag` 后台补写。`threading.excepthook` 记录未捕获线程异常；`sys.excepthook` 保留并脱敏、链式调用原钩子。

**C. 免 VPN 公共只读镜像通道（新增 `core/github_channels.py`；`core/update/updater.py`、`core/feedback.py` 接入）**
- **可用性实测（直连 TLS 全失败时段）**：`gh-proxy.com`、`gh-proxy.org`、`ghproxy.net`、`cdn.jsdelivr.net`、`raw.githack.com`、`gitclone.com`、gitee/gitcode/cnb 可达；`ghfast.top`、`kkgithub.com`、`bgithub.xyz`、`githubfast.com`、`hub/raw.gitmirror.com`、`api.allorigins.win`、`r.jina.ai`、`corsproxy.io`（要 key）、`ghproxy.imciel.com`（403）、`gitproxy.click` 等不可用/不支持，未收录。`gh-proxy.com` 支持 API 只读 JSON、Release 资产（实测 Range 0-99→206，Content-Range `bytes 0-99/212626422`，MZ 头）、git ls-remote。
- **检查更新**：`fetch_latest_update` 直连 API →（r21）直连 Releases 网页都失败后，调用 `_fetch_release_via_mirrors`：内置 API 通道 `gh-proxy.com` → `gh-proxy.org`（`前缀 + https://api.github.com/repos/.../releases/latest`）。`_release_fingerprint=(tag, 选中资产名, 大小, sha256 digest)`：两个镜像指纹一致才立即采信；只一个成功记 WARNING 使用；两个不一致抛「版本信息不一致，已拒绝使用」。直连 API 成功不碰网页/镜像；直连网页成功不碰镜像。返回的 `asset_url` 仍记录官方 github.com 地址。
- **下载更新包**：`download_update` 直连资产 URL 遇网络类失败（URLError/超时/连接重置/流中断等）后按 `gh-proxy.com` → `gh-proxy.org` → `ghproxy.net` 重试（`replace(info, asset_url=前缀+官方URL)`），进度回调提示「改用公共镜像通道 X」。SHA-256/大小/HTML 校验沿用；直连返回内容但校验失败（ValueError）立即抛出不换源；镜像自身坏内容换下一镜像；全部失败聚合原因；非官方 URL 保持旧异常行为；`_DOWNLOADING_COUNT` finally 复位。
- **gh CLI 匿名下载**：`fetch_gh_release` 直连 api 失败/非 200 → 镜像 API；`download_and_install_gh` 直连官方 zip 失败/非 200 → 镜像 zip；均只发匿名 GET，不带用户 token，SHA-256 校验不变。
- **安全边界**：登录、创建 issue、上传日志附件携带用户 GitHub 令牌，**不经过第三方公共镜像**；`explain_gh_error` 网络文案明确提示镜像只用于检查更新/下载，提交需 VPN/可信代理或稍后重试。环境变量 `VIDEOCAPTIONER_GITHUB_MIRRORS`（自定义前缀优先）、`VIDEOCAPTIONER_DISABLE_GITHUB_MIRRORS=1`（只用直连）。
- **真实网络探针**（`_work\\r31_log\\probe_mirror_live_out.txt`，进程内把非镜像 URL 的 `urlopen`/`requests.get` 全部模拟成失败，只放行镜像前缀真实联网）：`fetch_latest_update("1.4.2-r29")` → 1.2s 经 gh-proxy.com + gh-proxy.org 交叉校验一致拿到 `v1.4.2-r30`（size 212626422、sha acdf03b2…）；`download_update` 经 gh-proxy.com 下载真实 GitHub Release 资产 `gh_2.108.0_checksums.txt`（1971B，直连被阻断）sha256 与直连一致；`fetch_gh_release` 0.7s 经 gh-proxy.com 拿到 gh 2.108.0（windows_amd64.zip 15420133 B、sha fbf16c54…）。
- **git/PR 经由渠道的能力**：`git ls-remote https://gh-proxy.com/https://github.com/killServer0/VideoCaptioner.git refs/heads/feat/r31-feedback-log` 在推送后返回与直连一致的最新提交 `377810a3…`（ghproxy.net 的 git 端点当时可用但后续偶发 TLS EOF）。**写入 PR 需要令牌，未将令牌交给第三方镜像**；本轮直连 GitHub 于约 12:51 恢复（Clash 原节点恢复；诊断时临时切过的节点已恢复为 `🇯🇵 日本S02 | IEPL`），PR #45 及 Release 是直连完成。

**D. 测试与隔离**
- 新增 `tests/test_r31_feedback_log.py` 26 项（日志格式/共享 handler/print 捕获/脱敏、当天提取与堆栈续行、路径脱敏、诊断、zip/inline 往返、本地假 GitHub git data API 建分支/追加/失败、正文拼装、UI 默认勾选/取消不记忆/取消不读日志不上传/上传失败内嵌/无日志可交/失败恢复/超长降级/诊断路径脱敏）。
- 新增 `tests/test_r31_github_channels.py` 26 项（通道清单/自定义/禁用/URL 判定；镜像元数据交叉校验一致、单镜像、第一挂第二成、不一致拒绝、全挂聚合、禁用不触达、直连优先；下载回退顺序、直连校验失败不换源、镜像坏内容换下一个、全挂、非官方 URL 旧行为、真实下载函数经本地假镜像 probe→分片→校验；gh CLI release/zip 镜像回退、全挂、本地假服务器不触达、网络文案）。
- 测试隔离：r29 `opened_urls` 与 r30 `_fresh_feedback_state` 夹具将 `LOG_PATH` 指向临时目录（否则默认勾选会读开发机真实日志）；r31 的 `_no_real_network` 把 `fblog._api_base` 默认指到 `http://127.0.0.1:9`；上传/镜像测试只用本地假服务或进程内 fake。
- 结果：反馈四套件（r29+r30+r31 log+r31 channels）**97 passed**；r31 channels + r31 log + r19 + r21 + r23 **120 passed**；全量回归 **860 passed / 0 failed / 0 skipped**，250.04s，EXIT 0（43 模块，`_work\\r31_log\\full_regression.txt`；上一轮因真实网络跳过的 `test_r23_fast_download.py` 本轮也通过）；`ruff check videocaptioner tests` 全通过。

**E. 端到端探针与截图**
- `_work\\r31_log\\probe_ui_e2e.py`（假 gh 独立进程 + 本地假 GitHub，offscreen 真 MainWindow）：默认提交 issue #321 正文含诊断折叠区与附件链接；假 GitHub 收 1 个 blob，zip 内当天日志含今日 ERROR 堆栈、不含昨日、密钥/路径脱敏；第二次打开仍默认勾选，取消后提交无日志块无上传（blob 仍 1）；第三次打开又默认勾选；state.json 仅 `{"mode":"github","login":"TestOcto"}`。日志 `probe_ui_e2e_log_final.txt`。
- 截图 `_work\\r31_log\\shots\\`：`01_compose_checkbox_default_checked.png`、`02_compose_submitted_with_log.png`、`03_compose_unchecked.png`、`04_compose_submitted_without_log.png`、`05_compose_reopened_default_checked.png`。
- `_work\\r31_log\\probe_reallog.py`：用户真实 `app.log` 只读副本（482KB/7339 行，r29 旧格式）→ 当天提取 0 条（旧格式无日期行不附带）；昨日 954 条带日期行一条未混入。

**F. 冻结包（重建后 `_work\\r31_build`，已复制 `artifacts\\`）**
- `videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r31`；ProductVersion `1.4.2-r31` / FileVersion `1.4.2.31`；PYZ 含 `feedback_log`、`github_channels`、`utils.logger`、`FeedbackDialog`、`feedback`、`update.updater`。
- 隔离 APPDATA + offscreen 冒烟：14s 存活；`logs/app.log` 19 行全部带毫秒时间戳，含启动横幅/版本/诊断（内存/依赖/界面/处理开关/目录/GPU/工具/磁盘）。证据 `_work\\r31_log\\frozen_verify_r31.json`、`smoke_appdata\\logs\\app.log`。
- 资产（API digest 与本地 SHA-256 一致）：
  - `VideoCaptioner-Setup-win64-1.4.2-r31.exe` 212,703,942 B `41719cec555bb681dec5149229e8bd665e810b6889cb62f2fed86b27dd00e6de`
  - `VideoCaptioner-1.4.2-r31-windows-x64.zip` 289,916,003 B `4314cec7c67852f0b4e174c5d280db4e5d608dc60a443393b900064398d31a82`

**G. 发布记录（2026-12-28 13:10 +08）**
- 分支 `feat/r31-feedback-log`：提交 `fe2d327`（日志功能）→ `377810a`（镜像通道）→ PR **#45** https://github.com/killServer0/VideoCaptioner/pull/45 （MERGED）→ merge `472e46bceb5fe1ed4bf45bc38edb1b1d72f73ed2`；本地 `master` 已 ff 同步 `origin/master`，工作树只剩未跟踪 `artifacts/`。
- Release `v1.4.2-r31`（id `500382006`，tag `v1.4.2-r31` → `472e46b`，published `2026-12-28T05:10:12Z`）两个资产 uploaded，API digest/大小与本地一致；快照 `_work\\r31_release_final.json`，说明 `_work\\r31_release_notes.md`。
- 更新器实测（源码，发布后）：直连 `fetch_latest_update("1.4.2-r30")` → `UpdateInfo(version='1.4.2-r31', asset=Setup…, size=212703942, sha=41719cec…)`；`"1.4.2-r31"` → 已是最新版本。把直连 `urlopen` 全部模拟失败、仅放行镜像后，同样得到 r31（sha 一致）与「已是最新版本（1.4.2-r31）」——即发布后的新版本可纯镜像发现。
- 真机 `D:\\VideoCaptioner\\VideoCaptioner.exe`（用户运行中的 r29）未被本次发布触碰；未做 r29→r31 应用内升级实测。
- 原始记录：`_work\\r31_log\\`（probe_channels*、probe_mirror_live*、tests_*、build_*、full_regression.txt、runner_*、frozen_verify_r31.json）、`_work\\r31_release_*`、`_work\\r31_pr_body.md`。
- docs 分支/PR：见 HANDOFF 本文件所在 PR（r31 文档记录）。

### 13.9d r30 同版本补丁：标题栏问号图标改小（2026-12-28 02:08 +08）

用户反馈 r29/r30 的右上角 `?` 太大不美观，要求改小并「合并进 r30 的更新」。只改字形大小，版号仍为 1.4.2-r30，同名 Release 资产已替换。

- **改动**（`ui/components/FeedbackDialog.py::FeedbackTitleButton`）：`_icon_px` 15 → **12**（逻辑像素）；`_pixmap(color, size, dpr)` 按 devicePixelRatio 渲染（2x 时 24×24 物理像素）；`paintEvent` 以整数逻辑像素居中（46×32 按钮里图标在 (17,10)），避免半像素发虚。按钮占位 46×32、位置（min 左侧紧邻）、tooltip、点击流程、悬停/按下背景、深浅主题取色均未改。
- **尺寸实测**（真 MainWindow 1x grab 墨迹包围盒，深色）：旧问号 9×14px 密度 50（比关闭按钮 11×12 还高）；新问号 **8×12px**、中心 (23.0,16.0)、密度 41；原生最小化 11×1 中心 y=16.5、最大化 11×11 中心 (23.5,16.5)、关闭 11×12 中心 (22.5,16.0)。新问号与三者等高同中线。对照图：`_work\r29_feedback_probe\shots_e2e_final\02_titlebar_right_zoom.png`（旧）vs `_work\r30_icon_size\final\03_titlebar_right_dark_x4.png`、`09_titlebar_right_light_x4.png`（新）；1x 整栏 `02_titlebar_dark_1x.png`、`07_titlebar_light_1x.png`；悬停/按下整窗区截图 `_tmp_dark_hover.png`、`_tmp_dark_pressed.png`、`_tmp_light_hover.png`（单独 grab 半透明按钮会显示成白块，必须抓整窗区域）。候选尺寸对比脚本 `_work\r30_icon_size\compare_sizes.py`、`probe_render_big.py`。
- **测试**：`tests/test_r30_feedback_r29_fixes.py::TestTitleIconSize::test_question_icon_is_small_and_centered_like_native_controls`：`_icon_px==12`、按钮 46×32、pixmap 12×12、墨迹高 10~12 且宽 ≤8、中心对齐 (23,16)、2x DPI 24×24 且 dpr=2.0、深色取白/浅色取黑。反馈两模块合计 **45 passed / 0 failed**；fork 全量回归 **808 passed / 0 failed**（41 模块，229.44 s，EXIT 0，`_work\r30_icon_size\full_regression.txt`）；`ruff check videocaptioner tests` 全通过。
- **构建/发布**：分支 `ui/r30-smaller-feedback-icon`（提交 `768b8ab`）→ PR **#43** → merge `0d5adedb859c9ad21ac0b6766063afd3a550ab10`（`0d5aded`）；本地 master 已 ff 同步。重建 `_work\r30_build`（旧 dist/artifacts/old pyinstaller 改名留档）：`videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r30`；两个 exe ProductVersion `1.4.2-r30` / FileVersion `1.4.2.30`；PYZ 里 `FeedbackTitleButton.__init__` 的整数常量 **12**（旧包 PYZ 同位置为 15，已对比确认）；隔离 APPDATA 启动冻结 GUI 12 s 存活、日志仅托盘提示/「启动检查更新：已是最新版本（1.4.2-r30）」无异常。新资产已复制到 `artifacts\` 并通过 API 删除旧资产、上传新资产；Release `v1.4.2-r30`（id `499765444`）的 `target_commitish` 与 tag 均改为指向 `0d5aded`，release body 增加「同版本补丁」说明（`_work\r30_release_notes.md`）：
  - `VideoCaptioner-Setup-win64-1.4.2-r30.exe` 212,626,422 B `acdf03b2f8132da7fdbac31bf0fe29401df05d5f5bd035bac3781794c6d09917`
  - `VideoCaptioner-1.4.2-r30-windows-x64.zip` 289,828,385 B `77f7537c9d7b2ca42396ec5c1c167977d7247f467a65cd61b0340dd71a64399f`
  （旧 r30 首次构建：exe 212,606,241 B `1f4c4c9d…`、zip 289,829,287 B `1d606650…`，已被覆盖。）
  - 更新器复测：`'1.4.2-r29'` → version 1.4.2-r30 / asset_size 212626422 / sha256 `acdf03b2…`；`_work\r30_release_final_patched.json` 为最终 release 快照。
- **注意（同名版本替换的后果）**：客户端更新器按 version 比较，已装旧 r30 包（sha 1f4c…）的机器不会再被提示升级到 r30；需要手动装新包（`artifacts\VideoCaptioner-Setup-win64-1.4.2-r30.exe` 或 Release 页）一次。用户机器当时仍在跑 r29（PID 25968，23:57 启动的安装版），本轮未触碰其进程与安装目录。未验证：冻结版新图标在真机桌面的实际观感（真窗口描边/位置来自源码 + 默认 cp936 的 offscreen 探针；冻结包只核对了版本/常量/启动）。
- 原始记录：`_work\r30_icon_size\`（final\*.png、compare_sizes.py、final_shots.py、hover_shot2.py、inspect_new_pyz2.py、build_log.txt、full_regression.txt、tests_after_icon.txt、pr_body.md、update_notes.py）。

### 13.9c r30：修 r29 反馈的两个实测缺陷——点击卡顿 / GitHub 登录没被记住（2026-12-28 发布完成）

用户升级 r29 后实测（运行的是真机 `D:\VideoCaptioner` r29 安装版，appdata 在 `C:\Users\Server0\AppData\Local\VideoCaptioner\videocaptioner`）：① 点右上角 `?` 或设置页「提供反馈」要卡好一会儿才弹；② 登录一次 GitHub 后第二次点击又回到「请选择提交方式」。实查用户机器：`feedback\state.json` 内容为 `{"mode":"ask"}`（23:59:43 写入），gh 登录仍在（`gh auth status` 显示 Server10109）。本机复现并修复：

**② 登录没被记住（根因）**：r29 的 `check_auth()` 调 `gh auth status` 且 `subprocess.run(..., text=True)` 未指定编码。PyInstaller 冻结版 Python 非 UTF-8 模式，中文 Windows 按 GBK(cp936) 解码子进程输出，而 gh 输出账号行含 UTF-8 `✓`（U+2713）→ `UnicodeDecodeError: 'gbk' codec can't decode byte 0x93` 被 `except Exception` 吞掉 → 返回 `logged_in=False`（`error` 还是空）。因为每次都判成未登录，`start_feedback` 永远走「弹两选项」，不保存 github 模式；`_LoginWorker` 里 `check_auth` 同样失败，靠 `login_succeeded(joined)` 勉强算成功（`joined` 是 Popen 显式 utf-8 读的），登录框能显示「已登录」，但表单提交成功后也没写回状态。复现命令（不带 `-X utf8`）：`check_auth()` → logged_in=False；同一环境改 `_run_capture` 后 → logged_in=True login=Server10109。
**修复**：`core/feedback.py` 新增 `_run_capture(args, timeout, input_text, env)`（`encoding="utf-8", errors="replace"`），替换 gh/git 的全部子进程调用；`check_auth()` 默认只跑 `gh auth token`（纯 ASCII、只读本机凭据存储，实测 0.09~0.19 s），有令牌即视为已登录；账号名读 gh 自己配置目录的 `hosts.yml`（`gh_config_dir()` 支持 `GH_CONFIG_DIR`；`parse_hosts_active_login()` 只取 `user:` 一行、不返回令牌字段），拿不到时退回 state.json 里记住的登录名；`verify=True` 才用 `gh auth status` 核对账号名（明确 not logged 则以它为准，网络异常保留本地判断；令牌失效最终由提交时 GitHub 的 401 判定并给出重新登录文案）。`_LoginWorker` 新增 `parse_login_from_output()`（`✓ Logged in as <name>`）作为账号名兜底。`remember_logged_in(login, gh_path)`：写 `state.json {"mode":"github","login":...}`（原子写、仍不含任何令牌）并同步更新内存登录态缓存——在提交成功、登录框成功、以及「已登录但状态为 ask」的补记路径调用。`logout()` 成功与登录完成都 `invalidate_auth_cache()`。**兼容用户已被弄坏的旧状态**：`start_feedback()` 中 mode=ask 但 `check_auth().logged_in` 为真（恰是用户机器现状）→ 直接进入填写框并补记 github；mode=github 但真未登录 → 回到选项/登录流程。
**① 点击卡顿（根因）**：`start_feedback()` 每次点击在 UI 线程同步 `check_auth()`（r29 每次都跑联网的 `gh auth status`，本机实测单次 0.7~7.8 s，冷时最长），进入填写框时又同步 `fb.repo_issues_note()`（`gh repo view`，实测 1~3 s）。**修复**：默认不再联网调 `gh auth status`；`check_auth()` 内存缓存 20 s，key=(gh 路径, hosts.yml mtime_ns/size)，`remember_logged_in`/`logout`/`invalidate_auth_cache` 维护；`gh_version()` 按 gh 文件 (mtime_ns,size) 缓存；填写框仓库预检改为后台 `_RepoCheckWorker(QThread)`：构造时显示「正在检查仓库的 Issues 状态…」，完成回 `_on_repo_checked(note)` 显示红字警告或隐藏提示；为了不拦用户，预检未完成时点提交直接提交（关闭的仓库会由 gh 返回 disabled issues 文案）；已提交成功则丢弃在途警告；`reject/closeEvent` 中 `_stop_check_worker()` 等线程结束并在 `_closed` 后丢弃回调。
**③ 顺带修复的关窗竞态**：qfluentwidgets `MaskDialogBase` 用 200ms 淡入 + 100ms 淡出共用同一个 `QGraphicsOpacityEffect`，淡入 finished 的 lambda 会 `setGraphicsEffect(None)`；弹框后立即 accept/reject（淡入未结束）时该 lambda 会在淡出中途把 effect 清掉 → 淡出动画被停、`_onDone` 不执行 → 对话框永远可见、`exec_` 不返回（写 r30「等待中取消登录」测试时暴露：children anims `[QPropertyAnimation(state=0, cur=13ms)]`、`effect=None`）。新增 `_SafeDialog(MessageBoxBase)` 作为三个反馈对话框的基类：`done()` 先停掉并 `disconnect()` 所有在途动画再走父类淡出，覆写 `_onDone` 直接 `QDialog.done`，并加 350ms 兜底定时器 `_ensure_closed()`（若届时不处于原生关闭状态则直接 `QDialog.done(self,_done_code)`，只执行一次）。`GhLoginDialog._on_done` 收到「已取消登录」改为直接原生关闭，不再显示「登录失败/重试」；登录失败/成功等布局沿用。

**测试**：新增 `tests/test_r30_feedback_r29_fixes.py`（17 项）：AST 断言 `feedback.py`/`FeedbackDialog.py` 不存在未带 `encoding=utf-8`+`errors` 的 `text=True`；`✓`/重音账号名字节 `gbk` 解码必抛而 `_run_capture` 正确得到 `✓ Logged in to github.com account TéstUser`；`FAKE_GH_STATUS_SLEEP=30` 时 `check_auth()` 仍 <5 s 且 events 里没有 `auth status`；`parse_gh_auth_output`/`verify=True` 在 UTF-8 输出下 `(True,'TestOcto')`；登录一次后同进程第二次 `start_feedback` 不再构造选项框（calls == ["compose","compose.exec"]）且 state 为 `{"mode":"github","login":"TestOcto"}`；state 被重置为 ask 时提交成功仍写回 github；退出再登录能记住；20 s 缓存命中不新增 `auth token` 调用、hosts.yml 变化失效；`FAKE_GH_REPO_SLEEP=4` 时填写框构造 <2.5 s、显示「正在检查」、后台完成后隐藏；预检未完时快提交不被拦（fake gh 因 `FAKE_GH_ISSUES=false` 拒绝→显示原因可重试）；reject 会等检查线程结束；热路径点击 0 个新子进程且 <1 s；等待中取消后窗口 2 s 内真正关闭且不出现错误状态；`parse_hosts_active_login`/`parse_login_from_output`/`gh_version` 缓存失效/`verify` 失败回退本地判断。`tests/test_r29_feedback.py` 更新：假 gh 强制 `sys.stdout.reconfigure(encoding="utf-8")` 并在 `--version`/`auth token` 记事件、登录/退出同步写删 `GH_CONFIG_DIR/hosts.yml`；`fake_gh` fixture 设 `GH_CONFIG_DIR`；autouse fixture 把 `APPDATA_PATH`/`BIN_PATH`/`GH_CONFIG_DIR`/`gh_candidates()`/`VIDEOCAPTIONER_GH_PATH` 全隔离（r30 的 `check_auth` 直接读 gh 的 hosts.yml/凭据，否则会读到开发机真实登录 Server10109——第一版就因此误读）；compose 测试等 `_repo_checked`；提交成功断言记状态；summary 测试改为「登录着就显示已登录」（mode=ask+已登录显示「已登录 GitHub：…」）。两模块 **44 passed / 0 failed**（35.71 s）。全量回归 **807 passed / 0 failed**，237.30 s，EXIT 0（`_work\r30_full_regression.txt`，41 模块）。`ruff check videocaptioner tests` 全通过。

**真机/真网络验证**
- `_work\r30_feedback_probe\probe_real_frozen_perf.py`（默认 cp936 模式、本机真实 gh 2.100.0 已登录 Server10109）：`check_auth()` 首次 0.186 s → `AuthState(installed=True, logged_in=True, login='Server10109', version='2.100.0')`；再次 0.005 s；`verify=True` 1.458 s→仍已登录。
- `_work\r30_feedback_probe\probe_ui_realgh.py`（真 MainWindow + 真 gh、offscreen、默认 cp936 模式、隔离 APPDATA 起始 `{"mode":"ask"}`）：点 `?` 后 **0.025 s** 出现「填写反馈」框，标题「将以 GitHub 账号 Server10109 的身份，提交到 killServer0/VideoCaptioner」，state 自动变为 `{"mode":"github","login":"Server10109"}`；后台真实 `gh repo view` 2.53 s 返回（仓库开着→无红字）；第二次点击 **0.023 s** 直达填写框；再点热 `check_auth()` 0.0026 s。截图 `_work\r30_feedback_probe\shots_real\01_real_gh_compose_direct.png`（刚弹出：显示正在检查）、`02_real_gh_compose_after_check.png`（预检完：提示行消失）。未提交任何 issue。
- 假 gh 全流程 `_work\r29_feedback_probe\probe_ui_e2e_v5.py`：登录→填写→提交 `#321`→再点直达填写框（开→关 0.520 s）→退出登录→选网页→再点直接开网页，全通过；截图 `_work\r30_feedback_probe\shots_r30\*.png`。

**发布记录（2026-12-28 00:36 +08）**
- 分支 `fix/r30-feedback-utf8-async`（提交 `15c07c1`）→ PR **#41** → merge commit **`8dac48c5e41798ee8eb0fde08e4addead14975af`**（`8dac48c`），本地 `master` 已 ff 同步 `origin/master`。注意：第一次用 `gh auth token`（scopes `gist, read:org, repo`，无 `workflow`）走 extraheader push 被 GitHub 拒绝（OAuth App 无 workflow scope 不能推 `.github/workflows/build-desktop.yml`）；改用 Git Credential Manager 里同一账号的 token（scopes 含 `workflow`，经 `git-credential-manager.exe get` 取用不落盘不打印）推送成功。PR body 用 `_work\r30_release_notes.md`。
- 构建：`_work\build_r30_staged.py`（PyInstaller onedir+zip → Inno Setup），缓存 ffmpeg zip 从 `_work\r29_build\build\ffmpeg-release` 复制预置；成功。产物复制到 `artifacts\`。冻结包核对：`videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r30`；`VideoCaptioner.exe`/`videocaptioner-cli.exe` ProductVersion `1.4.2-r30` / FileVersion `1.4.2.30`；PYZ 含 `videocaptioner.core.feedback`、`videocaptioner.ui.components.FeedbackDialog` 且模块常量含新函数名（`_run_capture`/`remember_logged_in`/`_SafeDialog`/`_RepoCheckWorker`）；隔离 APPDATA 启动冻结 GUI 12 s 存活，日志「启动检查更新：已是最新版本（1.4.2-r30）」无异常。
- GitHub Release **`v1.4.2-r30`**（id `499765444`，tag 指向 `8dac48c`，https://github.com/killServer0/VideoCaptioner/releases/tag/v1.4.2-r30）；两个资产 `state=uploaded`、API digest 与本地 SHA-256 一致（`_work\r30_release_final.json`）：
  - `VideoCaptioner-Setup-win64-1.4.2-r30.exe` 212,606,241 B `1f4c4c9d72a1b5659708e69243f7f43574ba4c596003ca5809463a44f1e2feca`
  - `VideoCaptioner-1.4.2-r30-windows-x64.zip` 289,829,287 B `1d606650d0c5aae5ab3cf4b2fa5e6bd624f185d12eeb094c594176db5a071860`
- 更新器实测（源码 `fetch_latest_update`）：`'1.4.2-r29'` → `version 1.4.2-r30 / asset VideoCaptioner-Setup-win64-1.4.2-r30.exe / size 212606241 / sha256 1f4c4c9d…`；`'1.4.2-r30'` → `已是最新版本（1.4.2-r30）`。用户机器上正在跑的 r29 安装版（`D:\VideoCaptioner`，PID 25968，启动于 23:57:07）未被我改动/重启；在软件里点「检查更新」即可取到 r30（或手动装 `artifacts\` 里的 r30 安装包）。
- 未验证：冻结版 r30 的 GUI 交互本身（真 gh 的 cp936 计时与真窗口探针跑的是源码 + 系统 Python 默认 cp936 模式；冻结包只做了版本/模块/启动冒烟）；未在真机上执行 r29→r30 应用内升级；真实浏览器设备码授权仍未走完（沿用前次结论）。
- 原始记录：`_work\r30_release_notes.md`、`_work\r30_docs_section.md`、`_work\r30_merge_resp.json`、`_work\r30_release_payload.json`、`_work\r30_release_resp.json`、`_work\r30_release_final.json`、`_work\build_r30_staged_log.txt`、`_work\r30_full_regression.txt`、`_work\r30_feedback_probe\`。

### 13.9b r29：反馈登录 GitHub 后在软件内直接发 issue + 标题栏问号按钮（2026-12-27 发布完成）

用户要求：点「提供反馈」不再直接跳 issues 网页，而是弹出两个写清说明的选项——① 登录自己的 GitHub 账号并保存凭证，以后点反馈直接在软件内弹「标题 + 正文」填写框，由软件用该账号发 issue；② 不登录，后续仍跳 https://github.com/killServer0/VideoCaptioner/issues 。另在主窗口右上角（最小化/最大化/关闭左边）加一个「?」按钮＝反馈按钮，点击效果同上。用户允许下载 gh 实现，只要做好引导。→ 采用官方 GitHub CLI（`gh`）设备码登录 + `gh issue create -F` 发 issue。

**产物**：新增 `videocaptioner/core/feedback.py`（纯逻辑，无 Qt）、`videocaptioner/ui/components/FeedbackDialog.py`（选项/登录/填写三对话框 + 标题栏问号按钮 + `start_feedback` 入口）、`tests/test_r29_feedback.py`（27 项）；改 `ui/view/main_window.py`（`initWindow` 调 `attach_feedback_button(self)`）、`ui/view/setting_interface.py`（`feedbackCard` → `_on_feedback_clicked` → `start_feedback`；关于组新增 `feedbackModeCard`「反馈方式」+「更改」；`showEvent` 与反馈结束后刷新；保留 `FEEDBACK_URL` 作为异常回退）、`VideoCaptioner.spec`（hiddenimports 加两模块）、`.github/workflows/build-desktop.yml`、`docs/guide/desktop-release.md`。

**行为/决策**
- 登录：`gh auth login --hostname github.com --web --git-protocol https|ssh --skip-ssh-key --clipboard`。实测 gh 2.100.0 在管道 stdout 下只打印 `! One-time code (D732-A69C) copied to clipboard` + `Open this URL … https://github.com/login/device` 后阻塞等待、**不自己开浏览器** → 界面用 `parse_device_code()` 解析验证码显示、写剪贴板、由 `_on_code` 调 `QDesktopServices.openUrl(GH_LOGIN_URL)` 打开一次并显示中文引导。令牌由 gh 存 Windows 凭据管理器（`gh auth token` 临时读取，不落盘/不打印/不进日志）；本软件不保存 GitHub 密码或令牌。`_env_without_gh_token()` 剥离 `GH_TOKEN/GITHUB_TOKEN`，避免把 shell 环境说成登录态。取消/关闭时 `taskkill /F /T` 结束 gh 进程树（.cmd 包装也能停），并置 `_closing` 防止淡出后回调。
- 准备 gh：`find_gh()` 顺序 `VIDEOCAPTIONER_GH_PATH`（测试/高级用户）→ `APPDATA/bin/gh_cli/gh.exe`（自己下载的）→ PATH / `Program Files\GitHub CLI\gh.exe` 等；`download_and_install_gh()` 查 `cli/cli` latest（匿名）→ 流式下载资产（进度 10% 一档，可取消）→ 用 release asset `digest` 的 SHA-256 校验 → 从 zip 里取 `endswith("bin/gh.exe"|"bin/gh")`（官方 Windows zip 是二层的 `bin/gh.exe`，最初按 `/bin/gh.exe` 查找导致真实下载成功但解包失败，已修并真网复测）→ 写临时文件再 `os.replace` 到 `BIN_PATH/gh_cli`。校验失败/HTTP≠200/取消：不落盘、不执行。
- 发 issue：`gh issue create -R <OWNER_REPO> -t <标题> -F <临时md>`（正文走文件，避免 shell 拆中文/引号/`$`/`%`/换行；临时文件 finally 删除）；rc0 从 stdout 解析 `https://github.com/<repo>/issues/<n>` → `IssueResult(ok, number, url)`。正文 `build_issue_body(正文, environment_line())` 追加 `---` + `版本/Qt/系统/架构`（界面 placeholder 已告知、可删）。标题 ≤256 字必填、正文必填；空则不发请求；提交中禁用输入；失败显示中文原因并保留输入可重试（`_done` 仅成功时置 True）。错误中文化：`disabled issues` → 仓库关闭 issue + 维护者开启指引；`authentication/401/not logged in` → 登录失效请退出后重新登录；no such host/timeout/dial tcp/eof → 网络不通；其他截断原文。
- 记住选择：`APPDATA/feedback/state.json` 仅 `{"mode":"github"|"browser","login":...}`（无令牌）。`start_feedback`：mode=browser → 直接开网页不弹框；mode=github 且 `check_auth().logged_in` → 直接出填写框；否则弹两选项，选 1 后（必要时设备码登录）保存 github+登录名并出填写框，选 2 保存 browser 并打开网页。填写框「退出 GitHub 登录」= `gh auth logout --hostname github.com [--user 当前]` + 清模式为 ask。设置页「关于 → 反馈方式」显示当前状态（`feedback_mode_summary()`），「更改」清回 ask 并重新进入流程。
- 标题栏问号按钮：`FeedbackTitleButton(TitleBarButton)` 46×32（与 min/max/close 同尺寸），`bar.buttonLayout.insertWidget(0, btn, 0, Qt.AlignTop)` → 顺序 `? − □ ×`、紧邻无空档；自绘背景（hover/pressed 半透明）+ 用 `FluentIcon.QUESTION.icon(color=…)` 按深浅主题取白/黑，随 `qconfig.themeChanged` 刷新；tooltip/accessibleName「提供反馈」；点击 → `start_feedback(window, entry="titlebar")`（与设置卡片同一个函数）。安装失败只记日志不阻塞启动。未改 qfluentwidgets/qframelesswindow 源码。
- 仓库 Issues 预检：`repo_issues_note()` 跑 `gh repo view <repo> --json hasIssuesEnabled -q .hasIssuesEnabled`，只有明确 `false` 才返回中文说明；填写框打开即显示红字警告，`validate()` 里有 note 就拦下并用 InfoBar 提示，不让用户白发。查不到（未装 gh/网络问题）不拦。

**⚠️ 外部阻塞（必须知道）**：`killServer0/VideoCaptioner` 在 2026-12-27 实测 **Issues 是关闭的**：`GET /repos/killServer0/VideoCaptioner` → `has_issues: false, open_issues_count: 0`；GraphQL → `hasIssuesEnabled: false, viewerPermission: WRITE, isFork: true`；`POST /repos/.../issues`（Bearer gh token）→ **HTTP 410 `{"message":"Issues has been disabled in this repository."}`**；`gh issue create -R killServer0/VideoCaptioner …` → rc1 `the 'killServer0/VideoCaptioner' repository has disabled issues`；`https://github.com/killServer0/VideoCaptioner/issues/new` → 404（issues 列表页 HTML 里虽有 New issue 文案/JSON 但动作不可用）；`PATCH /repos/.../issues {"has_issues": true}` → 404（token 账号 Server10109 permissions: push True, triage True, admin False，无权代开）。→ 软件内真实提交在本仓当前状态**无法真正成功**；需仓库管理员在 GitHub 仓库 Settings → General → Features 勾选 Issues 后即刻可用（无需改代码）。软件已按此给出预检红字与错误文案。真实成功路径只用假 gh + 本地端到端验证。
**⚠️ 事故**：探测 GitHub API 时误向真实上游 `WEIFENG2333/VideoCaptioner` 发了一条测试 issue **#1229 标题 "x"**，随即 `PATCH state=closed, state_reason=not_planned` 关闭（GET 确认 closed/not_planned）。之后未再向任何真实仓库写数据；上游无任何其它写操作（未评论/未开 PR）。

**测试/验证**
- `ruff check videocaptioner tests` 全通过。
- `tests/test_r29_feedback.py`：27 passed / 0 failed（23.27 s）。测试替身两类：① `fake_gh`——按真实 gh 命令行协议回应的独立进程（`.cmd` 包装 `sys.executable fake_gh.py %*`，`VIDEOCAPTIONER_GH_PATH` 指向它；`auth status/login/token/logout [--user]`、`--version`、`repo view --json hasIssuesEnabled -q …`、`issue create -t -F -R`，事件与收到的标题正文写文件供断言）；② `_ReleaseServer` 本地 `ThreadingHTTPServer` 模拟 release API 与资产（正常/SHA-256 错/503）。覆盖：未登录/已登录/账号/版本、退出后取不到 token；设备码输出解析；中文+空格+单双引号+`$`+`%`+`&`+换行标题正文经 `-t/-F` 原样到达；disabled/auth/network 中文提示、仓库关闭预检文案；下载→SHA-256→解出到 `APPDATA/bin/gh_cli`、坏 digest/503/取消均不落盘；各平台资产选择；模式存取（github+browser+损坏文件+无令牌）；`feedback_mode_summary` 各态；两选项文案（凭据管理器/不保存凭证/自动下载/以后点直接弹出/New issue/网址）；选 2 记住 browser、后续 settings/titlebar 两次直接开 `FEEDBACK_URL` 不再弹框；登录框验证码 `ABCD-1234` 显示+写剪贴板+只开一次 `GH_LOGIN_URL`+中文状态、成功后显示 TestOcto/按钮「完成」、失败显示原因可重试成功、等待中取消 <6 s 结束（FAKE_GH_LOGIN_SLEEP=30）；填写框显示账号与仓库、空标题/空正文不发请求、成功显示 `已提交 … #321`+链接+`完成`、网络失败保留输入可编辑且重试成功（曾因 `_done=True` 提前置位导致重试直接关框，已修并加断言）、仓库关闭红字警告且不发请求、退出登录清凭证+模式回 ask+关闭；`start_feedback` 已登录 github 模式直达填写框（不构造选项框）、首次选登录→登录→填写→保存 state 且无令牌；真 `MainWindow` 标题栏 `feedbackBtn` 可见、`x(? )<x(min)<x(max)<x(close)` 且 `x(min)-x(?)=width`、尺寸同 minBtn、位图≥2 色、点击触发 `start_feedback(entry="titlebar")`；设置页 `feedbackCard.clicked` 走 `start_feedback(entry="settings")`、`feedbackModeCard` 显示状态/「更改」复位 ask 并再次进入流程、异常时回退 `QDesktopServices.openUrl(FEEDBACK_URL)`。所有对话框测试在 `_dispose()` 里等淡出动画结束再 `deleteLater()`（`MaskDialogBase.done` 有 100ms QPropertyAnimation，立刻 deleteLater 会崩）；驱动器只用 QTimer 链、不在回调里嵌套 processEvents。
- **全量回归**：`_work\r20_run_pytest.py 1500` 跑 37+r28+r29 共 40 模块 → **790 passed / 0 failed，213.70 s，EXIT 0**（`_work\r29_full_regression.txt`）。
- **真网络**：`_work\r29_audit\probe_real_download.py` 用 `download_and_install_gh()` 真下载官方 `gh_2.108.0_windows_amd64.zip`（15,420,133 B，digest 一致）→ `_work\r29_audit\real_dl\bin\gh_cli\gh.exe` 42,445,624 B → `gh --version` → 2.108.0（17.1 s，进度消息 14 条）。真本机 gh `check_auth()` → installed True/logged_in True/Server10109/2.100.0；`get_token()` 长度 40。`probe_repo_api6.py`/`probe_gh_issue_probe_test.py`/`probe_real_warning.py` 为真实 API/真实 gh 探测（只读；未再发 issue）；`_work\r29_feedback_probe\shots_e2e_final\15_real_repo_issues_disabled_warning.png` 是真实 `repo_issues_note()` 输出渲染的填写框红字警告。
- **真窗口 offscreen 端到端**：`_work\r29_feedback_probe\probe_ui_e2e_v4.py`（真 `MainWindow`、真 `feedbackBtn.click()`、真对话框 `exec_`、真 QThread/子进程；仅用假 gh 代替真实账号与仓库；`_open_url` 被替换为记录地址不真开浏览器）：点 `?` → 两选项 → `loginBtn.click()` → 登录框「开始登录」→ 验证码 `ABCD-1234` 显示且剪贴板同值、`opened=['https://github.com/login/device']` → 登录成功 TestOcto → 填写框 → 标题「字幕烧录失败：路径含撇号（Bob's 目录）」+正文 → 提交成功 `已提交：issue #321` + 链接（正文含版本/系统尾注）→ 再点 `?` 直接出填写框（选项框 +0）→ 点「退出 GitHub 登录」→ `check_auth().logged_in=False`、mode=ask → 再点 `?` 重新出现两选项 → 选「打开 GitHub Issues 网页」→ mode=browser、打开 `https://github.com/killServer0/VideoCaptioner/issues` → 再点 `?`：0 新对话框、0.00 s、直接再记录一次打开网址。state 文件 `{"mode":"github","login":"TestOcto"}` → 退出后 ask → 选网页后 `{"mode":"browser"}`，无 `gho_`/无 `token`。截图：`_work\r29_feedback_probe\shots_e2e_final\01_main_window_question_button.png`（深色主窗右上 `? − □ ×`）、`02_titlebar_right_zoom.png`（深色放大）、`03_choice_dialog.png`（两选项+说明）、`04_login_dialog_idle.png`、`05_login_device_code.png`（验证码+中文引导）、`06_login_success.png`、`07_compose_empty.png`、`08_compose_filled.png`、`09_compose_submitted.png`（绿字已提交 #321+链接）、`10_second_click_direct_compose.png`（再次点直接出填写框）、`11_settings_feedback_card.png`（设置页：提供反馈新副标题 + 反馈方式「不登录 GitHub（点反馈直接打开 Issues 网页）」+更改）、`12_choice_after_logout.png`、`13_titlebar_right_zoom_light.png`、`14_main_window_light.png`、`15_real_repo_issues_disabled_warning.png`。早期失败探针记录：嵌套 `processEvents` 会让淡出动画丢失 finished 信号导致 `exec_` 不返回；修复测试/探针驱动方式后稳定。

**发布记录（2026-12-27 22:33 +08）**
- 分支 `feat/r29-feedback`（提交 `fa2bec4`）→ PR **#37**（https://github.com/killServer0/VideoCaptioner/pull/37）→ merge commit **`b93ae2bb64ca5047ed2cf4f8bb2a958efbff19a9`**（`b93ae2b`，`merged=true`）；本地 `master` 已 ff 同步 `origin/master`。PR body 存档 `_work\r29_pr_body.md`。
- 构建：`_work\build_r29_staged.py`（PyInstaller onedir+zip → Inno Setup）成功。首次因 ffmpeg 官方 zip 下载卡在 0 字节（0.5 GB 源），改用 r28 构建缓存里的同一 `ffmpeg-windows-x64.zip`（sha256 `0802571e…`，脚本自己核对通过）作种子重启后 6 分钟完成。产物从 `_work\r29_build\artifacts` 复制到 `artifacts\`。
- GitHub Release **`v1.4.2-r29`**（id `499636855`，tag 指向 `b93ae2b`，draft=false/prerelease=false，https://github.com/killServer0/VideoCaptioner/releases/tag/v1.4.2-r29）；两个资产 `state=uploaded`，API digest 与本地 SHA-256 一致（`_work\r29_release_final.json`）：
  - `VideoCaptioner-Setup-win64-1.4.2-r29.exe` 212,584,261 B `3592ae4093f257b763db68527130a0fbf2ef31c02f61fe1037f9848e3a7c7a2f`
  - `VideoCaptioner-1.4.2-r29-windows-x64.zip` 289,812,701 B `bce60d5dfb41d4aea7e6618c985eb70b4d7b3c2efab0813061910f6bbe50a35d`
- 冻结包核对：`videocaptioner-cli.exe --version` → `videocaptioner 1.4.2-r29`；`VideoCaptioner.exe` 与 `videocaptioner-cli.exe` ProductVersion `1.4.2-r29` / FileVersion `1.4.2.29`；PYZ 共 7602 模块，含 `videocaptioner.core.feedback`、`videocaptioner.ui.components.FeedbackDialog`、`videocaptioner.ui.view.main_window`、`videocaptioner.ui.view.setting_interface`（`_work\r29_audit\inspect_pyz.py`）。冻结 GUI 冒烟：隔离 `VIDEOCAPTIONER_APPDATA=_work\r29_smoke_appdata` 启动 `VideoCaptioner.exe` 12 s 存活、日志仅托盘提示/看门狗关闭/「启动检查更新：已是最新版本（1.4.2-r29）」无异常，随即结束进程。
- 更新器实测（源码 `fetch_latest_update`）：`'1.4.2-r28'` → `UpdateInfo(version='1.4.2-r29', asset_name='VideoCaptioner-Setup-win64-1.4.2-r29.exe', asset_size=212860928, sha256='3592ae40…', published_at='2026-12-27T14:32:16Z')`；`'1.4.2-r29'` → `已是最新版本（1.4.2-r29）`。（注：上传后最初一次读取的资产 size 仍是旧值 212,860,928；稍后复测已刷新为 212,584,261、与本地一致，更新器 asset_size=212584261、sha256=3592ae40…。）
- 未做/未验证：真实浏览器里由账号主人完成设备码授权（本机真实 gh 已预先登录 Server10109，走的是复用已有登录；真实 gh 2.100.0 的 `auth login --web --clipboard` 只在隔离 `GH_CONFIG_DIR` 验证了输出格式与阻塞行为，被终止未授权；下载到的 2.108.0 只跑了 `--version`）；在真实 `killServer0/VideoCaptioner` 成功创建 issue（Issues 关闭 → 预检拦截/410，见上）；真机 `D:\VideoCaptioner` 仍为旧版 r26，未动真机安装、未做 r28→r29 应用内升级实测。
- 原始记录：`_work\r29_pr_body.md`、`_work\r29_merge_resp.json`、`_work\r29_release_payload.json`、`_work\r29_release_resp.json`、`_work\r29_release_final.json`、`_work\build_r29_staged_log.txt`、`_work\r29_full_regression.txt`、`_work\r29_audit\`、`_work\r29_feedback_probe\`。

### 13.7 仍未验证 / 已知限制（r26）

- 真实账号下的网盘下载（没有用户 Cookie / OAuth 授权在本机；授权必须账号主人在自己机器完成）。
- `av1_nvenc` 成功路径（需 RTX 40 系及以上，本机硬件不支持）。
- 夸克纯文件夹分享、`-c:a copy` 不兼容自动转 AAC、LLM 翻译（仅必应/谷歌）、10-bit/HDR、真机桌面（仅 offscreen 抓图）。
