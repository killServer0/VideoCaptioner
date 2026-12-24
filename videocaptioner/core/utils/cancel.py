"""协作式取消（cooperative cancellation）工具。

设计：每个后台工作线程在入口处把 BatchTask 的 ``threading.Event`` 通过
``set_cancel_event()`` 绑定到线程本地存储；在耗时循环（ASR 子进程读取、FFmpeg 渲染、
字幕分块回调等）里调用 ``raise_if_cancelled()``。取消方只需 ``event.set()``，
工作线程在下一个检查点抛出 ``TaskCancelledError`` 并自行清理子进程/临时文件。

不用 QThread.terminate() 强杀（会留下半写文件、孤儿 ffmpeg 进程和 Qt 内部状态损坏），
只有在线程不响应协作取消时调度器才会在兜底超时后使用 terminate()。
"""

from __future__ import annotations

import subprocess
import threading
from typing import Any, Optional, Sequence

_local = threading.local()


class TaskCancelledError(Exception):
    """任务被用户取消（不是失败，不应作为错误上报）。"""


def set_cancel_event(event: Optional[threading.Event]) -> None:
    _local.cancel_event = event


def get_cancel_event() -> Optional[threading.Event]:
    return getattr(_local, "cancel_event", None)


def clear_cancel_event() -> None:
    _local.cancel_event = None


def is_cancelled() -> bool:
    ev = get_cancel_event()
    return ev is not None and ev.is_set()


def raise_if_cancelled() -> None:
    if is_cancelled():
        raise TaskCancelledError("任务已取消")


def _terminate_process(proc: Any, timeout: float = 3.0) -> None:
    """温和终止子进程：先 terminate，超时再 kill。"""
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
    except Exception:
        pass


def run_cancellable(
    cmd: Sequence[str],
    *,
    capture_output: bool = True,
    text: bool = True,
    encoding: str = "utf-8",
    errors: str = "replace",
    creationflags: int = 0,
    poll_interval: float = 0.2,
    cwd: Optional[str] = None,
) -> subprocess.CompletedProcess:
    """``subprocess.run`` 的可取消版本。

    行为与 ``subprocess.run(cmd, capture_output=..., text=..., check=False)`` 一致，
    但每 ``poll_interval`` 秒检查一次线程本地取消事件；取消时终止子进程并抛出
    ``TaskCancelledError``。没有取消事件绑定时与普通 run 等价。
    """
    raise_if_cancelled()
    popen_kwargs: dict = {
        "stdout": subprocess.PIPE if capture_output else None,
        "stderr": subprocess.PIPE if capture_output else None,
        "creationflags": creationflags,
    }
    if cwd:
        popen_kwargs["cwd"] = cwd
    if text:
        popen_kwargs.update({"text": True, "encoding": encoding, "errors": errors})
    proc = subprocess.Popen(list(cmd), **popen_kwargs)
    while True:
        # 先检查取消：进程若很快自己结束，communicate 会直接返回而不是抛 TimeoutExpired，
        # 那种情况下也必须按取消处理（结果不可信，且不能让调用方以为成功）。
        if is_cancelled():
            _terminate_process(proc)
            try:
                proc.communicate(timeout=1.0)
            except Exception:
                pass
            raise TaskCancelledError("任务已取消") from None
        try:
            out, err = proc.communicate(timeout=poll_interval)
        except subprocess.TimeoutExpired:
            # communicate 反复超时是正常的（进程仍在跑），继续等待
            continue
        if is_cancelled():
            raise TaskCancelledError("任务已取消") from None
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
