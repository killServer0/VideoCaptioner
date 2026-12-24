import shutil
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

import requests
from PyQt5.QtCore import QThread, pyqtSignal
from requests.adapters import HTTPAdapter

from videocaptioner.config import CACHE_PATH
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.core.utils.platform_utils import get_subprocess_kwargs

logger = setup_logger("download_thread")

# 下载结果的错误分类（RequestsDownloader.last_error_kind）：「network」= 网络/HTTP 层失败，「corrupt」= 下载到的内容不对
ERROR_KIND_NETWORK = "network"
ERROR_KIND_CORRUPT = "corrupt"


def _new_session() -> requests.Session:
    """带重试与连接池的 requests 会话：modelscope / huggingface 的 CDN 偶发 5xx、断连时自动重试。"""
    from urllib3.util.retry import Retry

    session = requests.Session()
    retry = Retry(
        total=4,
        connect=4,
        read=4,
        status=4,
        backoff_factor=1.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": "VideoCaptioner/1.4 downloader"})
    return session


def looks_like_html_error(path: Path, content_type: str = "") -> bool:
    """粗略判断下载结果是不是 HTML 错误页（而不是真实二进制）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(512).lstrip().lower()
    except OSError:
        return False
    if content_type and "text/html" in content_type.lower():
        return True
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") or head.startswith(b"<!doctype")


class BaseDownloader(ABC):
    """下载器基类"""

    def __init__(self, url: str, save_path: Path, progress_callback):
        self.url = url
        self.save_path = save_path
        self.progress_callback = progress_callback
        self._cancelled = False

    @abstractmethod
    def download(self) -> bool:
        """执行下载，返回是否成功"""
        pass

    def cancel(self):
        """取消下载"""
        self._cancelled = True


class Aria2Downloader(BaseDownloader):
    """aria2c 多线程下载器"""

    def __init__(self, url: str, save_path: Path, progress_callback):
        super().__init__(url, save_path, progress_callback)
        self.process = None

    @staticmethod
    def is_available() -> bool:
        """检查 aria2c 是否可用"""
        return shutil.which("aria2c") is not None

    def download(self) -> bool:
        temp_dir = CACHE_PATH / "download_cache"
        temp_dir.mkdir(parents=True, exist_ok=True)
        temp_file = temp_dir / self.save_path.name

        cmd = [
            "aria2c",
            "--no-conf",
            "--show-console-readout=false",
            "--summary-interval=1",
            "--max-connection-per-server=2",
            "--split=2",
            "--connect-timeout=10",
            "--timeout=10",
            "--max-tries=2",
            "--retry-wait=1",
            "--continue=true",
            "--auto-file-renaming=false",
            "--allow-overwrite=true",
            "--check-certificate=false",
            f"--dir={temp_dir}",
            f"--out={temp_file.name}",
            self.url,
        ]

        subprocess_args = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "universal_newlines": True,
            "encoding": "utf-8",
            **get_subprocess_kwargs(),
        }

        logger.info(f"使用 aria2c 下载: {self.url}")
        self.process = subprocess.Popen(cmd, **subprocess_args)

        while True:
            if self._cancelled:
                self.process.terminate()
                return False

            if self.process.poll() is not None:
                break

            line = self.process.stdout.readline()
            self._parse_progress(line)

        if self.process.returncode == 0:
            self.save_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(temp_file), self.save_path)
            return True
        else:
            error = self.process.stderr.read()
            logger.error(f"aria2c 下载失败: {error}")
            return False

    def _parse_progress(self, line: str):
        """解析 aria2c 输出格式: [#40ca1b 2.4MiB/74MiB(3%) CN:2 DL:3.9MiB ETA:18s]"""
        if "[#" not in line or "]" not in line:
            return

        try:
            progress_part = line.split("(")[1].split(")")[0]
            percent = float(progress_part.strip("%"))

            speed = "0"
            eta = ""
            if "DL:" in line:
                speed = line.split("DL:")[1].split()[0]
            if "ETA:" in line:
                eta = line.split("ETA:")[1].split("]")[0]

            status = f"速度: {speed}/s, 剩余: {eta}"
            self.progress_callback(percent, status)
        except Exception:
            pass

    def cancel(self):
        super().cancel()
        if self.process:
            self.process.terminate()
            self.process.wait()


class RequestsDownloader(BaseDownloader):
    """Python requests 下载器（回退方案）"""

    CHUNK_SIZE = 8192

    def __init__(self, url: str, save_path: Path, progress_callback):
        super().__init__(url, save_path, progress_callback)
        self.last_error_kind: Optional[str] = None
        self.last_error_detail: str = ""
        self.last_status_code: int = 0
        self._response = None

    def download(self) -> bool:
        logger.info(f"使用 requests 下载: {self.url}")
        self.progress_callback(0, "正在连接...")
        self.last_error_kind = None
        self.last_error_detail = ""
        self.last_status_code = 0
        temp_file = self.save_path.with_suffix(".tmp")

        try:
            session = _new_session()
            # stream + 较长的读超时：大文件（模型最大约 3GB）在慢链路下不能因 30s read timeout 被截断
            response = session.get(self.url, stream=True, timeout=(30, 300))
            self._response = response
            self.last_status_code = response.status_code
            response.raise_for_status()

            total_size = int(response.headers.get("content-length", 0))
            downloaded = 0

            self.save_path.parent.mkdir(parents=True, exist_ok=True)

            with open(temp_file, "wb") as f:
                for chunk in response.iter_content(chunk_size=self.CHUNK_SIZE):
                    if self._cancelled:
                        temp_file.unlink(missing_ok=True)
                        return False
                    if not chunk:
                        continue
                    f.write(chunk)
                    downloaded += len(chunk)

                    if total_size > 0:
                        percent = (downloaded / total_size) * 100
                        speed = self._format_size(downloaded)
                        status = f"已下载: {speed} / {self._format_size(total_size)}"
                        self.progress_callback(percent, status)
                    else:
                        self.progress_callback(0, f"已下载: {self._format_size(downloaded)}")

            # 完整性校验：Content-Length 与实际字节数必须一致（防 CDN 截断）；不允许是 HTML 错误页
            if total_size > 0 and downloaded != total_size:
                logger.error(f"下载不完整: {downloaded}/{total_size} 字节 ({self.url})")
                temp_file.unlink(missing_ok=True)
                self.last_error_kind = ERROR_KIND_CORRUPT
                self.last_error_detail = f"下载不完整：{downloaded}/{total_size} 字节"
                return False
            if downloaded == 0:
                temp_file.unlink(missing_ok=True)
                self.last_error_kind = ERROR_KIND_CORRUPT
                self.last_error_detail = "下载到 0 字节"
                return False
            if looks_like_html_error(temp_file, response.headers.get("content-type", "")):
                logger.error(f"下载结果是 HTML 页面而非文件，可能被重定向到错误页: {self.url}")
                temp_file.unlink(missing_ok=True)
                self.last_error_kind = ERROR_KIND_CORRUPT
                self.last_error_detail = "下载到的是 HTML 页面而不是文件（源站返回了错误页）"
                return False

            # 下载完成后重命名
            shutil.move(str(temp_file), str(self.save_path))
            return True

        except requests.RequestException as e:
            logger.error(f"requests 下载失败: {e}")
            self.last_error_kind = ERROR_KIND_NETWORK
            self.last_error_detail = str(e)
            try:
                if temp_file.exists():
                    temp_file.unlink()
            except OSError:
                pass
            return False

    def cancel(self):
        super().cancel()
        try:
            if self._response is not None:
                self._response.close()
        except Exception:
            pass

    @staticmethod
    def _format_size(bytes_size: float) -> str:
        """格式化文件大小"""
        size = float(bytes_size)
        for unit in ["B", "KB", "MB", "GB"]:
            if size < 1024:
                return f"{size:.1f}{unit}"
            size /= 1024
        return f"{size:.1f}TB"


class FileDownloadThread(QThread):
    """文件下载线程（支持主地址 + 备用地址回退、重试、大小/内容校验）。"""

    progress = pyqtSignal(float, str)
    finished = pyqtSignal()
    error = pyqtSignal(str)

    def __init__(self, url: str, save_path: str, fallback_urls: Optional[list[str]] = None):
        super().__init__()
        self.url = url
        self.save_path = Path(save_path)
        self.downloader: BaseDownloader | None = None
        # 备用地址：当主地址失败（网络错误、HTTP 状态码、或返回的是 HTML 错误页）时按顺序尝试，例如 modelscope → huggingface。
        self.fallback_urls = list(fallback_urls or [])
        self.used_url: Optional[str] = None
        self.error_detail: str = ""
        self._cancelled = False

    def run(self):
        try:
            self.progress.emit(0, self.tr("正在连接..."))
            success = False
            last_detail = ""
            urls = [self.url, *self.fallback_urls]
            for idx, url in enumerate(urls):
                if self._cancelled:
                    return
                if idx > 0:
                    logger.info(f"下载失败，切换备用地址 {idx}/{len(urls) - 1}: {url}")
                    self.progress.emit(0, f"正在切换备用源 {idx}…")
                self.used_url = url
                # 选择下载器：优先 aria2c，否则回退到 requests（aria2c 只有 PATH 里有才用；桌面包默认走 requests）
                if Aria2Downloader.is_available():
                    self.downloader = Aria2Downloader(url, self.save_path, self._on_progress)
                else:
                    self.downloader = RequestsDownloader(url, self.save_path, self._on_progress)
                try:
                    success = self.downloader.download()
                except Exception as e:
                    logger.exception("下载异常")
                    last_detail = str(e)
                    success = False
                if success:
                    break
                last_detail = getattr(self.downloader, "last_error_detail", "") or last_detail or self.tr("下载失败")
                status = getattr(self.downloader, "last_status_code", 0)
                logger.warning(f"下载失败（{url}，status={status}）: {last_detail}")

            if success:
                self.finished.emit()
            else:
                self.error_detail = last_detail
                self.error.emit(f"{self.tr('下载失败')}: {last_detail}" if last_detail else self.tr("下载失败"))

        except Exception as e:
            logger.exception("下载异常")
            self.error_detail = str(e)
            self.error.emit(str(e))

    def _on_progress(self, percent: float, status: str):
        """进度回调"""
        self.progress.emit(percent, status)

    def stop(self):
        """请求停止下载（设置取消标志并关闭/终止底层下载器）。"""
        self._cancelled = True
        if self.downloader:
            try:
                self.downloader.cancel()
            except Exception:
                pass

    def terminate(self):  # noqa: N802 - Qt 命名；取消下载时终止仍阻塞在 socket 读上的线程
        """取消并强制结束线程（requests 阻塞在 socket 读时 cancel 不一定立刻生效）。"""
        self._cancelled = True
        try:
            if self.downloader:
                self.downloader.cancel()
        except Exception:
            pass
        super().terminate()
