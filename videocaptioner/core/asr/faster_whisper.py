import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, List, Optional, Union

try:
    import GPUtil
except ImportError:
    GPUtil = None  # type: ignore[assignment]

from ...config import BIN_PATH, BUNDLED_BIN_PATH
from ..utils.cancel import TaskCancelledError, is_cancelled
from ..utils.logger import setup_logger
from ..utils.subprocess_helper import StreamReader
from .asr_data import ASRData, ASRDataSeg
from .base import BaseASR
from .status import ASRStatus

logger = setup_logger("faster_whisper")

# faster-whisper-xxl.exe 在 Windows 上实际位于
# %LOCALAPPDATA%\VideoCaptioner\videocaptioner\bin\Faster-Whisper-XXL\ 下，而打包后的
# GUI/CLI 进程里 sys.executable 是 PyInstaller 的引导器（dist\VideoCaptioner\VideoCaptioner.exe），
# 启动时拼进 os.environ["PATH"] 的 bin 目录来自引导器（dist\...\_internal\resource\bin）而不是
# 应用数据目录。下载器下载到的是 APPDATA 的 BIN_PATH，shutil.which("faster-whisper-xxl") 找不到，
# 于是报「faster-whisper-xxl 程序未找到」。这里显式解析真实路径，不再只靠 PATH。


def _candidate_program_paths(program_name: str) -> List[str]:
    """按优先级给出可能的 faster-whisper 可执行文件路径。"""
    name = (program_name or "").strip().strip('"')
    if not name:
        name = "faster-whisper-xxl.exe" if os.name == "nt" else "faster-whisper-xxl"
    # 用户/设置里直接给了绝对路径
    if os.path.isabs(name) or os.sep in name or (os.altsep and os.altsep in name):
        return [name] if os.path.isfile(name) else []

    stem = name.lower()
    if stem.endswith(".exe"):
        stem = stem[:-4]
    # 兼容「faster-whisper-xxl」/「faster-whisper-xxl.exe」/「faster-whisper」等写法
    is_xxl = "xxl" in stem
    candidates: List[str] = []

    if is_xxl:
        xxl_dirs = [
            Path(BIN_PATH) / "Faster-Whisper-XXL",
            Path(BUNDLED_BIN_PATH) / "Faster-Whisper-XXL",
        ]
        # 也扫 BIN_PATH 下任意名为 Faster-Whisper* 的目录（历史版本可能解压成别的名字）
        try:
            for child in Path(BIN_PATH).glob("Faster-Whisper*"):
                if child.is_dir() and child not in xxl_dirs:
                    xxl_dirs.append(child)
        except OSError:
            pass
        for d in xxl_dirs:
            for exe in ("faster-whisper-xxl.exe", "faster-whisper-xxl"):
                candidates.append(str(d / exe))
            # 兜底：目录下任意名字带 faster-whisper 的 exe
            try:
                for p in d.glob("*.exe"):
                    if "faster-whisper" in p.name.lower() and str(p) not in candidates:
                        candidates.append(str(p))
            except OSError:
                pass

    # 直接放在 BIN_PATH 下的 CPU 版（whisper-faster.exe 下载后被重命名为 faster-whisper.exe）
    for base in (Path(BIN_PATH), Path(BUNDLED_BIN_PATH)):
        for exe in ("faster-whisper.exe", "whisper-faster.exe", "faster-whisper", "faster-whisper-xxl.exe"):
            candidates.append(str(base / exe))

    # 最后才看 PATH
    for which_name in ("faster-whisper-xxl", "faster-whisper"):
        found = shutil.which(which_name)
        if found:
            candidates.append(found)
    return candidates


def resolve_faster_whisper_program(program_name: str = "", device: str = "") -> Optional[str]:
    """找到实际存在的 faster-whisper 可执行文件；找不到返回 None。

    不依赖 PATH 是否包含应用数据目录（打包后 PATH 里没有 APPDATA 的 bin）。
    device == "cuda" 时优先 xxl 版（CPU 版没有 CUDA 支持）。
    """
    found = [p for p in _candidate_program_paths(program_name) if p and os.path.isfile(p)]
    if not found:
        return None
    dev = (device or "").strip().lower()
    xxl = [p for p in found if "xxl" in os.path.basename(p).lower()]
    cpu = [p for p in found if "xxl" not in os.path.basename(p).lower()]
    if dev in ("cuda", "gpu"):
        return xxl[0] if xxl else None
    if dev == "auto":
        # auto：有 xxl 优先用它（xxl 自带 CPU 推理），否则退回 CPU 版
        return (xxl or cpu or found)[0]
    # cpu：优先 CPU 版 faster-whisper.exe，其次 xxl
    return (cpu or found)[0]


class FasterWhisperASR(BaseASR):
    """Faster-Whisper local ASR implementation.

    Runs whisper model locally using faster-whisper/faster-whisper-xxl binary.
    Supports CPU/CUDA acceleration and various VAD methods.
    """

    def __init__(
        self,
        audio_input: Union[str, bytes],
        faster_whisper_program: str,
        whisper_model: str,
        model_dir: str,
        language: str = "zh",
        device: str = "cpu",
        output_dir: Optional[str] = None,
        output_format: str = "srt",
        use_cache: bool = False,
        need_word_time_stamp: bool = False,
        # VAD 相关参数
        vad_filter: bool = True,
        vad_threshold: float = 0.4,
        vad_method: str = "",  # https://github.com/Purfview/whisper-standalone-win/discussions/231
        # 音频处理
        ff_mdx_kim2: bool = False,
        # 文本处理参数
        one_word: int = 0,
        sentence: bool = False,
        max_line_width: int = 100,
        max_line_count: int = 1,
        max_comma: int = 20,
        max_comma_cent: int = 50,
        prompt: Optional[str] = None,
    ):
        super().__init__(audio_input, use_cache)

        # 基本参数
        self.model_path = whisper_model
        self.model_dir = model_dir
        self.faster_whisper_program = faster_whisper_program
        self.need_word_time_stamp = need_word_time_stamp
        self.language = language
        self.device = device
        self.output_dir = output_dir
        self.output_format = output_format

        # VAD 参数
        self.vad_filter = vad_filter
        self.vad_threshold = vad_threshold
        self.vad_method = vad_method

        # 音频处理参数
        self.ff_mdx_kim2 = ff_mdx_kim2

        # 文本处理参数
        self.one_word = one_word
        self.sentence = sentence
        self.max_line_width = max_line_width
        self.max_line_count = max_line_count
        self.max_comma = max_comma
        self.max_comma_cent = max_comma_cent
        self.prompt = prompt

        self.process = None

        # 断句宽度
        if self.language in ["zh", "ja", "ko"]:
            self.max_line_width = 30
        else:
            self.max_line_width = 90

        # 断句选项
        if self.need_word_time_stamp:
            self.one_word = 1
        else:
            self.one_word = 0
            self.sentence = True

        # 根据设备选择程序：显式解析真实路径（APPDATA\bin\Faster-Whisper-XXL\faster-whisper-xxl.exe），
        # 不再只依赖 PATH（打包后的 GUI/CLI 里 PATH 不含应用数据目录 → 之前必然报「程序未找到」）。
        resolved_program = resolve_faster_whisper_program(
            faster_whisper_program or "", self.device
        )
        if not resolved_program:
            if self.device == "cuda":
                raise EnvironmentError(
                    "faster-whisper-xxl 程序未找到，请确保已经下载。"
                    f"（已查找：{BIN_PATH} / {BIN_PATH / 'Faster-Whisper-XXL'} 及 PATH；"
                    "若只下载了 CPU 版 faster-whisper.exe，请把「运行设备」改为 cpu）"
                )
            raise EnvironmentError(
                "faster-whisper 程序未找到，请确保已经下载。（已查找 "
                f"{BIN_PATH} 及 PATH；可到 Faster Whisper 设置 → 管理模型 重新下载程序）"
            )
        self.faster_whisper_program = resolved_program
        if "xxl" not in os.path.basename(resolved_program).lower():
            # CPU 版 faster-whisper.exe 不支持 --vad_method 等 xxl 专有参数
            self.vad_method = ""
        logger.info("Faster Whisper 程序: %s (device=%s)", resolved_program, self.device)

    def _build_command(self, audio_input: str) -> List[str]:
        """Build command line arguments for faster-whisper."""

        cmd = [
            str(self.faster_whisper_program),
            "-m",
            str(self.model_path),
            # "--verbose", "true",
            "--print_progress",
        ]

        # 添加模型目录参数
        if self.model_dir:
            cmd.extend(["--model_dir", str(self.model_dir)])

        cmd.extend([str(audio_input), "-d", self.device, "--output_format", self.output_format])

        # 有指定语言才传 -l，空字符串让 faster-whisper 自动检测
        if self.language:
            cmd.extend(["-l", self.language])

        # 输出目录
        if self.output_dir:
            cmd.extend(["-o", str(self.output_dir)])
        else:
            cmd.extend(["-o", "source"])

        # VAD 相关参数
        if self.vad_filter:
            cmd.extend(
                [
                    "--vad_filter",
                    "true",
                    "--vad_threshold",
                    f"{self.vad_threshold:.2f}",
                ]
            )
            if self.vad_method:
                cmd.extend(["--vad_method", self.vad_method])
        else:
            cmd.extend(["--vad_filter", "false"])

        # 人声分离
        if self.ff_mdx_kim2 and self.faster_whisper_program.startswith(
            "faster-whisper-xxl"
        ):
            cmd.append("--ff_mdx_kim2")

        # 文本处理参数
        if self.one_word:
            self.one_word = 1
        else:
            self.one_word = 0
        if self.one_word in [0, 1, 2]:
            cmd.extend(["--one_word", str(self.one_word)])

        if self.sentence:
            cmd.extend(
                [
                    "--sentence",
                    "--max_line_width",
                    str(self.max_line_width),
                    "--max_line_count",
                    str(self.max_line_count),
                    "--max_comma",
                    str(self.max_comma),
                    "--max_comma_cent",
                    str(self.max_comma_cent),
                ]
            )

        # 提示词
        if self.prompt:
            cmd.extend(["--initial_prompt", self.prompt])

        # 完成的提示音
        cmd.extend(["--beep_off"])

        # 检测 50 系显卡，添加 compute_type 参数
        if is_rtx_50_series():
            cmd.extend(["--compute_type", "float16"])

        return cmd

    def _make_segments(self, resp_data: str) -> List[ASRDataSeg]:
        asr_data = ASRData.from_srt(resp_data)

        # 幻觉文本关键词列表
        hallucination_keywords = [
            "请不吝点赞 订阅 转发",
            "打赏支持明镜",
        ]
        # 过滤掉音乐标记和幻觉文本
        filtered_segments = []
        for seg in asr_data.segments:
            text = seg.text.strip()

            # 跳过音乐标记
            if text.startswith(("【", "[", "(", "（")):
                continue

            # 跳过包含幻觉关键词的文本
            if any(keyword in text for keyword in hallucination_keywords):
                continue

            filtered_segments.append(seg)

        return filtered_segments

    def _run(
        self, callback: Optional[Callable[[int, str], None]] = None, **kwargs: Any
    ) -> str:
        def _default_callback(x, y):
            pass

        if callback is None:
            callback = _default_callback

        with tempfile.TemporaryDirectory() as temp_path:
            temp_dir = Path(temp_path)
            wav_path = temp_dir / "audio.wav"
            output_path = wav_path.with_suffix(".srt")

            if isinstance(self.audio_input, str):
                shutil.copy2(self.audio_input, wav_path)
            else:
                if self.file_binary:
                    wav_path.write_bytes(self.file_binary)
                else:
                    raise ValueError("No audio data available")

            cmd = self._build_command(str(wav_path))

            logger.debug("Faster Whisper command: %s", " ".join(cmd))
            callback(*ASRStatus.TRANSCRIBING.with_progress(5))

            self.process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="ignore",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )

            # 使用 StreamReader 处理输出
            reader = StreamReader(self.process)
            reader.start_reading()

            is_finish = False
            error_msg = ""
            last_progress = 0

            # 实时处理输出
            while True:
                # 协作式取消：用户取消任务时立刻结束 faster-whisper-xxl.exe 子进程（释放显存）
                if is_cancelled():
                    logger.info("Faster Whisper 任务被取消，正在结束子进程: %s", cmd[0])
                    try:
                        if self.process.poll() is None:
                            self.process.terminate()
                            try:
                                self.process.wait(timeout=3)
                            except Exception:
                                self.process.kill()
                    except Exception:
                        pass
                    raise TaskCancelledError("任务已取消") from None
                # 检查进程状态
                if self.process.poll() is not None:
                    # 进程已ended，Reading剩余输出
                    for stream_name, line in reader.get_remaining_output():
                        line = line.strip()
                        if line:
                            if "error" in line:
                                error_msg += line
                            else:
                                logger.debug(line)
                    break

                # Reading输出
                output = reader.get_output(timeout=0.1)
                if output:
                    stream_name, line = output
                    line = line.strip()
                    if line:
                        # 解析进度百分比
                        if match := re.search(r"(\d+)%", line):
                            progress = int(match.group(1))
                            if progress == 100:
                                is_finish = True
                            mapped_progress = int(5 + (progress * 0.9))
                            # 只允许进度单调递增
                            if mapped_progress > last_progress:
                                last_progress = mapped_progress
                                callback(mapped_progress, f"{mapped_progress}%")
                        if "Subtitles are written to" in line:
                            is_finish = True
                            callback(*ASRStatus.COMPLETED.callback_tuple())
                        if "error" in line or "Error" in line:
                            error_msg += line
                            logger.error(line)
                        else:
                            logger.debug(line)

            if not is_finish:
                logger.error("Faster Whisper Error: %s", error_msg)
                raise RuntimeError(error_msg)

            # 判断是否识别成功
            if not output_path.exists():
                logger.debug("Faster Whisper 返回值: %s", self.process.returncode)
                raise RuntimeError(f"Faster Whisper 输出文件不存在: {output_path}")

            logger.debug("Faster Whisper ASR completed")

            callback(*ASRStatus.COMPLETED.callback_tuple())

            return output_path.read_text(encoding="utf-8")

    def _get_key(self):
        """获取缓存key"""
        cmd = self._build_command("")
        cmd_hash = hashlib.md5(str(cmd).encode()).hexdigest()
        return f"{self.crc32_hex}-{cmd_hash}"


# Blackwell（sm_120）及 RTX 50 系命名：GeForce RTX 50xx / RTX PRO 5000、RTX PRO 6000 Blackwell 等。
# 旧版 CTranslate2 在 sm_120 上默认的 int8 量化路径会失败（CUBLAS_STATUS_NOT_SUPPORTED），
# 显式 --compute_type float16 可绕过；这里按 GPU 名称识别整条 Blackwell 产品线。
_BLACKWELL_GPU_NAME_RE = re.compile(
    r"(\brtx\s*50(?:90|80|70|60|50)\b|rtx\s*pro\s*\d{4}\s*blackwell|\bblackwell\b|\bb100\b|\bb200\b|\bgb200\b|\bgb300\b)"
)


def is_rtx_50_series() -> bool:
    """检测是否为 RTX 50 系 / Blackwell 架构显卡（需要显式 float16 计算类型）。

    包含：GeForce RTX 50xx（含笔记本版）、RTX PRO 5000/6000/4500/4000 Blackwell、名称含 Blackwell 的卡。
    名称来自 GPUtil -> nvidia-smi 的 GPU 名，如 "NVIDIA RTX PRO 5000 Blackwell"、"NVIDIA GeForce RTX 5090"。
    """
    if GPUtil is None:
        logger.debug("GPUtil 未安装，无法检测 GPU 型号")
        return False
    try:
        gpus = GPUtil.getGPUs()
        for gpu in gpus:
            gpu_name = (gpu.name or "").lower()
            if _BLACKWELL_GPU_NAME_RE.search(gpu_name):
                logger.debug(f"Detected RTX 50 / Blackwell GPU: {gpu.name} -> 使用 --compute_type float16")
                return True
    except Exception as e:
        logger.debug(f"无法检测 GPU 型号: {e}")
    return False
