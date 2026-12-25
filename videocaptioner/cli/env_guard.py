"""r11: 命令执行期间临时写入的环境变量（OPENAI_API_KEY/OPENAI_BASE_URL/DEEPLX_ENDPOINT）
只对本次命令生效；返回/异常后还原，避免同进程内多次调用（测试、库调用、批量脚本）互相污染。
"""

from __future__ import annotations

import functools
import os
from typing import Callable, TypeVar

F = TypeVar("F", bound=Callable[..., object])

MANAGED_ENV_KEYS = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "DEEPLX_ENDPOINT")


def restore_env_after_run(func: F) -> F:
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        saved = {key: os.environ.get(key) for key in MANAGED_ENV_KEYS}
        try:
            return func(*args, **kwargs)
        finally:
            for key, old in saved.items():
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old

    return wrapper  # type: ignore[return-value]
