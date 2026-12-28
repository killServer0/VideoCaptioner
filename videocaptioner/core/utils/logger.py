"""应用日志：所有模块共用一个按天可筛的文本日志文件 ``<APPDATA>/logs/app.log``。

r31 起的改动（为了让用户反馈问题时附带的「今天的日志」真正能用来排查 bug）
---------------------------------------------------------------------------
* **每一行都带本地时间**：r30 以及更早，INFO 级别的行没有时间戳（``info_fmt="%(message)s"``），
  一份日志里 6000 多行只有 900 多行带日期，根本分不出哪些是「今天」的。现在所有级别统一为
  ``YYYY-MM-DD HH:MM:SS.mmm - 模块名 - 级别 - 内容``；logger.exception 的多行堆栈作为同一条记录的
  续行（不带时间戳，提取「今天」时会跟着所属记录一起带上）。
* **全进程只有一个写文件的 handler**：以前每个 ``setup_logger(name)`` 都新建一个
  ``RotatingFileHandler`` 指向同一个 app.log（40 多个句柄），轮转时会互相踩。现在按路径共享一个
  handler（线程安全），每个 logger 仍保留各自的名称与级别。
* **写入前脱敏**：常见密钥（``sk-…``、``ghp_…``、``Bearer …``、``Authorization: …``、
  ``api_key=…``、Cookie、JSON 里的 password/token 等）在格式化时替换为 ``***``；控制台与文件一致。
* **捕获 print 输出**：GUI 入口调用 :func:`install_output_capture` 后，散落在各处的 ``print(...)``
  （窗口版没有控制台，以前直接丢掉）以 WARNING/INFO 级别写入同一日志，模块名 ``VideoCaptioner.stdout``
  / ``VideoCaptioner.stderr``。
"""

from __future__ import annotations

import io
import logging
import logging.handlers
import re
import sys
import threading
from pathlib import Path
from typing import Optional

from ... import config as _config
from ...config import LOG_LEVEL, LOG_PATH  # noqa: F401 - 保留旧导入名给外部引用

# 所有级别统一带时间戳 + 毫秒 + 模块 + 级别；多行消息的续行（堆栈）由 formatter 原样保留
DEFAULT_FMT = "%(asctime)s.%(msecs)03d - %(name)s - %(levelname)s - %(message)s"
DEFAULT_DATEFMT = "%Y-%m-%d %H:%M:%S"
# 一行日志记录的开头（提取当天日志时用来判断归属日期）
LOG_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2}")

_MAX_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 5

# --------------------------------------------------------------------------- 脱敏
# 顺序：先替换具体模式的密钥，再盖整行 Cookie（否则 Cookie 规则会把同一行后面无关的文字一起吞掉）。
# 每条规则带「关键字预检」needles：文本（小写后）不含其中任何一个时该规则不可能命中，直接跳过——
# 避免每条正则都对整篇日志全量扫描（10MB 日志上原本 12 次全量 sub 要 ~3 秒）。
_TOKEN_NAMES = (
    "x-api-key", "api_key", "apikey", "access_token", "refresh_token", "id_token", "auth_token",
    "bearer_token", "token", "secret_key", "client_secret", "private_key", "secret", "password",
    "passwd", "pwd", "session_id", "sessionid", "csrf_token", "authorization", "cookie", "set-cookie",
)
_REDACTION_RULES = [
    # OpenAI / DeepSeek / SiliconFlow 等常用的 sk- 开头密钥（sk-proj-… 变体一并覆盖）
    (("sk-",), re.compile(r"\bsk-(?:proj-|ant-|or-)?[A-Za-z0-9_\-]{12,}"), "sk-***"),
    # GitHub 令牌（ghp_/gho_/ghu_/ghs_/ghr_ 与 fine-grained pat）
    (("ghp_", "gho_", "ghu_", "ghs_", "ghr_"), re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"), "***"),
    (("github_pat_",), re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "***"),
    # 其它常见的带前缀令牌
    (("glpat-",), re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,}"), "***"),
    (("xoxb-", "xoxp-", "xoxa-", "xoxr-", "xoxs-"), re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "***"),
    (("aiza",), re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "***"),
    # HTTP 认证头
    (("bearer ",), re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=\-]{8,}"), r"\1***"),
    (("basic ",), re.compile(r"(?i)\b(Basic\s+)[A-Za-z0-9+/=]{12,}"), r"\1***"),
    # 整行 Cookie/Set-Cookie 头：吃掉到行尾的整串（值里有分号、逗号）
    (("cookie:", "cookie :"), re.compile(r"(?i)(\b(?:set-)?cookie\s*:\s*)[^\r\n]+"), r"\1***"),
    # URL 查询参数：?api_key=… &token=… &sig=… &password=…（必须先有 ? 或 & 才可能是查询串）
    (
        ("?",),
        re.compile(
            r"(?i)([?&](?:api[_-]?key|apikey|key|token|access[_-]?token|refresh[_-]?token|id[_-]?token|"
            r"secret|secret[_-]?key|sig|signature|password|passwd|pwd|auth|authorization|"
            r"access[_-]?key|ak|sk)=)[^&\s\"'<>]+"
        ),
        r"\1***",
    ),
    # key=value / JSON "key": "value" / HTTP 头式的一行（令牌类字段名之后的值）
    (
        _TOKEN_NAMES,
        re.compile(
            r"(?i)(\"?(?:x-api-key|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|id[_-]?token|"
            r"auth[_-]?token|bearer[_-]?token|token|secret[_-]?key|client[_-]?secret|private[_-]?key|"
            r"secret|password|passwd|pwd|session[_-]?id|sessionid|csrf[_-]?token|authorization|cookie|set-cookie)"
            r"\"?\s*[:=]\s*\"?)([^\"\s,;}{&]{2,})"
        ),
        r"\1***",
    ),
]
# 兼容旧名（外部可能引用）
_REDACTIONS = [(pattern, repl) for _, pattern, repl in _REDACTION_RULES]


def redact_log_text(text: str) -> str:
    """把日志里常见的密钥/令牌/口令替换成 ``***``（纯函数，可在写日志和附带日志时重复调用）。"""
    if not text:
        return text
    out = text
    low = None
    for needles, pattern, repl in _REDACTION_RULES:
        if low is None:
            low = out.lower()
            if low == out:  # 全小写时 lower() 可能返回同一对象，无需区分
                pass
        # 整行 Cookie 规则在替换后文本会变化：low 惰性重建（只有文本被改写才重建）
        hit = False
        for n in needles:
            if n in low:
                hit = True
                break
        if not hit:
            continue
        new_out = pattern.sub(repl, out)
        if new_out != out:
            out = new_out
            low = out.lower()
    return out


# --------------------------------------------------------------------------- 格式化器
class _RedactingFormatter(logging.Formatter):
    """按级别无差别带时间戳；输出前统一脱敏。"""

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        return redact_log_text(text)


# --------------------------------------------------------------------------- 共享 handler
_LOCK = threading.RLock()
_FILE_HANDLERS: dict[str, logging.Handler] = {}
_CONSOLE_HANDLERS: dict[tuple, logging.Handler] = {}


def _resolve_log_file(log_file: Optional[str]) -> Path:
    """默认日志文件在调用时按 ``config.LOG_PATH`` 解析（测试/隔离目录改 config 即生效）。"""
    if log_file:
        return Path(log_file)
    return Path(_config.LOG_PATH) / "app.log"


def _get_file_handler(path: Path, fmt: str, datefmt: str) -> logging.Handler:
    key = str(path.resolve()) if path.exists() or path.parent.exists() else str(path)
    with _LOCK:
        handler = _FILE_HANDLERS.get(key)
        if handler is not None:
            return handler
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            str(path), maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT, encoding="utf-8", errors="replace"
        )
        handler.setLevel(logging.NOTSET)  # 级别由各 logger 自己控制；共享 handler 不重复过滤
        handler.setFormatter(_RedactingFormatter(fmt, datefmt=datefmt))
        _FILE_HANDLERS[key] = handler
        return handler


def _get_console_handler(fmt: str, datefmt: str) -> logging.Handler:
    stream = sys.stdout
    key = (id(stream), fmt, datefmt)
    with _LOCK:
        handler = _CONSOLE_HANDLERS.get(key)
        if handler is not None:
            return handler
        handler = logging.StreamHandler()  # 默认写当前 sys.stderr（此刻还是原始流）
        handler.setLevel(logging.NOTSET)
        handler.setFormatter(_RedactingFormatter(fmt, datefmt=datefmt))
        _CONSOLE_HANDLERS[key] = handler
        return handler


def reset_logging_handlers_for_tests() -> None:
    """仅供测试：关闭并清空共享 handler 注册表。"""
    with _LOCK:
        for h in list(_FILE_HANDLERS.values()):
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass
        _FILE_HANDLERS.clear()
        for h in _CONSOLE_HANDLERS.values():
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass
        _CONSOLE_HANDLERS.clear()


def setup_logger(
    name: str,
    level: int = LOG_LEVEL,
    info_fmt: str = DEFAULT_FMT,
    default_fmt: str = DEFAULT_FMT,
    datefmt: str = DEFAULT_DATEFMT,
    log_file: Optional[str] = None,
    console_output: bool = True,
) -> logging.Logger:
    """创建（或取回）一个写 ``app.log`` 的 logger。

    * 名称、级别同以前；参数 ``info_fmt`` 保留只为兼容旧调用（r31 起 INFO 也用带时间戳的格式）。
    * 所有 logger 共用同一个文件 handler；同一 logger 重复调用不会重复加 handler。
    * ``log_file=None`` 时在调用时读取 ``config.LOG_PATH``（隔离目录 / 测试用）。
    """
    logger = logging.getLogger(name)
    logger.setLevel(level)

    if not logger.handlers:
        fmt = default_fmt or DEFAULT_FMT
        if console_output and sys.stdout is not None:
            logger.addHandler(_get_console_handler(fmt, datefmt))
        path = _resolve_log_file(log_file)
        try:
            logger.addHandler(_get_file_handler(path, fmt, datefmt))
        except Exception:  # noqa: BLE001 - 目录不可写时不至于让整个程序起不来
            pass
    logger.propagate = False

    # 设置特定库的日志级别为ERROR以减少日志噪音
    error_loggers = ["urllib3", "requests", "openai", "httpx", "httpcore", "ssl", "certifi"]
    for lib in error_loggers:
        logging.getLogger(lib).setLevel(logging.ERROR)

    return logger


# --------------------------------------------------------------------------- 捕获 print / 子进程输出到日志
class _LogStream:
    """把文本流按行转给 logger 的轻量对象（替代窗口版里为 None 的 sys.stdout / sys.stderr）。"""

    def __init__(self, logger: logging.Logger, level: int, name: str = "stdout"):
        self._logger = logger
        self._level = level
        self._name = name
        self._buf = ""
        self._lock = threading.Lock()
        self.encoding = "utf-8"
        self.errors = "replace"

    def _emit(self, line: str) -> None:
        line = line.rstrip("\r\n")
        if line.strip():
            try:
                self._logger.log(self._level, "%s", line)
            except Exception:  # noqa: BLE001
                pass

    def write(self, text) -> int:
        if not isinstance(text, str):
            text = str(text)
        if not text:
            return 0
        with self._lock:
            self._buf += text
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                self._emit(line)
        return len(text)

    def writelines(self, lines) -> None:
        for line in lines:
            self.write(line)

    def flush(self) -> None:
        """不强制吐出半行：保留缓冲直到遇到换行（避免把一句话拆成两条日志）。"""
        return None

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def readable(self) -> bool:
        return False

    def fileno(self):  # 不提供真实文件描述符，防止被用来做重定向
        raise io.UnsupportedOperation("fileno")

    def close(self) -> None:
        self.flush()


_CAPTURE_ORIGINAL: dict = {}
_CAPTURE_LOCK = threading.Lock()


def install_output_capture(logger_name: str = "VideoCaptioner") -> bool:
    """把 ``sys.stdout`` / ``sys.stderr`` 接到日志（INFO / WARNING），让散落的 ``print(...)``、
    库写的警告在窗口版（无控制台）也留下记录。返回是否成功安装；重复调用是安全的。"""
    with _CAPTURE_LOCK:
        if _CAPTURE_ORIGINAL:
            return True
        parent = logging.getLogger(logger_name)
        if not parent.handlers:
            parent = setup_logger(logger_name)
        try:
            out_logger = logging.getLogger(f"{logger_name}.stdout")
            err_logger = logging.getLogger(f"{logger_name}.stderr")
            # 子 logger 不设 handler，靠向上传播到 parent 的共享 handler（记录名仍是自己的）
            out_logger.propagate = True
            err_logger.propagate = True
            out_logger.setLevel(logging.INFO)
            err_logger.setLevel(logging.WARNING)
            _CAPTURE_ORIGINAL["stdout"] = sys.stdout
            _CAPTURE_ORIGINAL["stderr"] = sys.stderr
            sys.stdout = _LogStream(out_logger, logging.INFO, "stdout")
            sys.stderr = _LogStream(err_logger, logging.WARNING, "stderr")
            return True
        except Exception:  # noqa: BLE001
            return False


def restore_output_capture() -> None:
    """撤掉 :func:`install_output_capture`（测试收尾 / 嵌入场景用）。"""
    with _CAPTURE_LOCK:
        if not _CAPTURE_ORIGINAL:
            return
        for name, stream in _CAPTURE_ORIGINAL.items():
            try:
                if stream is not None:
                    stream.flush()
            except Exception:  # noqa: BLE001
                pass
        sys.stdout = _CAPTURE_ORIGINAL.get("stdout")
        sys.stderr = _CAPTURE_ORIGINAL.get("stderr")
        _CAPTURE_ORIGINAL.clear()


def log_date_of_line(line: str) -> Optional[str]:
    """返回一行日志的日期（``YYYY-MM-DD``）；续行/无时间戳的行返回 None。"""
    m = LOG_LINE_RE.match(line or "")
    return m.group(1) if m else None
