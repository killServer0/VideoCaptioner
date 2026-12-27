"""网盘链接 → 自动下载/解压 → 字幕 → AV1 —— 核心包（r25 初版）。

纯逻辑模块（不依赖 Qt），供 ``ui/thread/media_pipeline_thread.py`` 调度与
``ui/view/media_pipeline_interface.py`` 页面展示：

* ``models``        —— 枚举 / 数据类 / 错误类型
* ``link_parse``    —— 从粘贴文本解析百度/夸克分享链接（多条、口令文字、?pwd=）
* ``tool_finder``   —— 定位 ffmpeg / ffprobe / 7z / 外部下载工具
* ``secrets``       —— 凭证本地加密保存（Windows DPAPI；其他平台回退混淆+文件权限）
* ``archive``       —— 魔数识别假后缀、7z 解压、加密包检测、解压码校验
* ``netdisk``       —— 百度（bdpan 官方 CLI → BaiduPCS-Go → 官方 GUI 回退）与
                       夸克（第三方私有接口 Cookie）下载适配层与降级链
* ``media``         —— ffprobe 识别、视频发现、烧录 + AV1 单遍转码（av1_nvenc 优先，
                       libsvtav1 回退）
* ``subtitle_runner`` —— 转写 + 断句换行 + 可选 LLM 优化/翻译 + 输出 ASS/SRT
* ``pipeline``      —— 单条链接的串行流水线（下载→解压→[打开目录]→字幕→AV1→[打开成片]）
* ``task_runner``   —— 后台工作线程：下载并发 ≤2、编码并发 1、解压码弹窗往返、暂停/取消
"""

from videocaptioner.core.media_pipeline.models import (  # noqa: F401
    ArchiveInfo,
    ErrorKind,
    MediaFile,
    PipelineError,
    PipelineSettings,
    PipelineStatus,
    StageResult,
    SubtitleOutcome,
    VideoEncodeResult,
)
