"""任务上下文管理

上下文按线程存放（线程本地），批量并发时各任务互不干扰：

* 工作线程在 ``run()`` 里 ``set_task_context(...)``，写的是自己的线程本地值；
* 任务内部的线程池（``ThreadPoolExecutor``）派生的 worker 线程，通过 ``concurrent.futures``
  的 ``initializer`` 继承父线程的上下文（``task_context_snapshot()`` / ``apply_task_context()``）；
* ``get_task_context()`` 先读线程本地，再退回进程级默认值（CLI / 测试不设线程本地时使用）。

旧实现是单个模块级全局变量：批量并发（多个任务同时跑）时各任务会互相覆盖，
``clear_task_context()`` 还会把别的任务正在用的上下文清掉（LLM 请求日志的 task_id 会串任务）。
"""

import threading
import uuid
from dataclasses import dataclass
from typing import Optional


@dataclass
class TaskContext:
    """任务上下文"""

    task_id: str  # 任务唯一标识，如 "a1b2c3d4"
    file_name: str  # 处理的文件名，如 "video.mp4"
    stage: str  # 当前阶段: transcribe / split / optimize / translate / synthesis


_lock = threading.Lock()
_fallback_context: Optional[TaskContext] = None
_local = threading.local()


def _current() -> Optional[TaskContext]:
    return getattr(_local, "context", None)


def generate_task_id() -> str:
    """生成 8 位任务 ID"""
    return uuid.uuid4().hex[:8]


def set_task_context(task_id: str, file_name: str, stage: str) -> None:
    """设置当前任务上下文（只影响当前线程）"""
    _local.context = TaskContext(task_id=task_id, file_name=file_name, stage=stage)


def get_task_context() -> Optional[TaskContext]:
    """获取当前任务上下文：线程本地优先，其次进程级默认值。"""
    ctx = _current()
    if ctx is not None:
        return ctx
    with _lock:
        return _fallback_context


def update_stage(stage: str) -> None:
    """更新当前阶段"""
    ctx = _current()
    if ctx is None:
        with _lock:
            ctx = _fallback_context
    if ctx is not None:
        _local.context = TaskContext(
            task_id=ctx.task_id,
            file_name=ctx.file_name,
            stage=stage,
        )


def clear_task_context() -> None:
    """清除当前线程的任务上下文"""
    _local.context = None


def set_default_task_context(task_id: str, file_name: str, stage: str) -> None:
    """设置进程级默认上下文（CLI / 单任务场景使用；线程本地值优先）。"""
    global _fallback_context
    with _lock:
        _fallback_context = TaskContext(task_id=task_id, file_name=file_name, stage=stage)


def clear_default_task_context() -> None:
    global _fallback_context
    with _lock:
        _fallback_context = None


# ---- 线程池继承支持 ----

def task_context_snapshot() -> Optional[TaskContext]:
    """取当前线程的上下文快照（用于传给线程池 worker）。"""
    return _current()


def apply_task_context(ctx: Optional[TaskContext]) -> None:
    """在 worker 线程里套用父线程的上下文。"""
    _local.context = ctx


def pool_initializer(parent_ctx: Optional[TaskContext]):
    """构造 ThreadPoolExecutor(initializer=...) 用的初始化函数。"""

    def _init() -> None:
        apply_task_context(parent_ctx)

    return _init
