"""Disk cache utility for API responses and computation results.

This module provides a simple interface for caching using diskcache.
Can be used by translation, ASR, and other modules that need caching.
"""

import functools
import hashlib
import json
from dataclasses import asdict, is_dataclass
from typing import Any

from diskcache import Cache

from videocaptioner.config import CACHE_PATH

# Global cache switch
_cache_enabled = True


def enable_cache() -> None:
    """Enable caching globally."""
    global _cache_enabled
    _cache_enabled = True


def disable_cache() -> None:
    """Disable caching globally."""
    global _cache_enabled
    _cache_enabled = False


def is_cache_enabled() -> bool:
    """Check if caching is enabled."""
    return _cache_enabled


# Predefined cache instances for common use cases
_llm_cache = Cache(str(CACHE_PATH / "llm_translation"))
_asr_cache = Cache(str(CACHE_PATH / "asr_results"), tag_index=True)
_tts_cache = Cache(str(CACHE_PATH / "tts_audio"))
_translate_cache = Cache(str(CACHE_PATH / "translate_results"))
_version_state_cache = Cache(str(CACHE_PATH / "version_state"))

# diskcache 的 SQLite 连接按线程持有；清理缓存目录前要先把连接关掉（否则 Windows 上目录被占用，
# 无法移入回收站）。清理完成后用 `reopen_all_caches()` 在原对象上重新 __init__，
# 这样已经捕获了 Cache 实例的 memoize 装饰器（如 core/llm/client.py）不会拿到失效对象。
_CACHE_SPECS = (
    ("llm_translation", _llm_cache, {}),
    ("asr_results", _asr_cache, {"tag_index": True}),
    ("tts_audio", _tts_cache, {}),
    ("translate_results", _translate_cache, {}),
    ("version_state", _version_state_cache, {}),
)


def close_all_caches() -> None:
    """关闭当前线程持有的全部磁盘缓存连接（供「清除缓存」在移动目录前调用）。"""
    for _name, cache, _kwargs in _CACHE_SPECS:
        try:
            cache.close()
        except Exception:  # noqa: BLE001
            pass


def reopen_all_caches() -> None:
    """在清理掉缓存目录后重建数据库（对象原地重置，保持所有已捕获引用可用）。"""
    for name, cache, kwargs in _CACHE_SPECS:
        try:
            cache.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            cache.__init__(str(CACHE_PATH / name), **kwargs)  # type: ignore[misc]
        except Exception:  # noqa: BLE001
            pass


def get_llm_cache() -> Cache:
    """Get LLM translation cache instance."""
    return _llm_cache


def get_asr_cache() -> Cache:
    """Get ASR results cache instance."""
    return _asr_cache


def get_translate_cache() -> Cache:
    """Get translate cache instance."""
    return _translate_cache


def get_tts_cache() -> Cache:
    """Get TTS audio cache instance."""
    return _tts_cache


def get_version_state_cache() -> Cache:
    """Get version check state cache instance."""
    return _version_state_cache


def memoize(cache_instance: Cache, **kwargs):
    """Decorator to cache function results with global switch support.

    This is a thin wrapper around diskcache.Cache.memoize() that respects
    the global cache enable/disable setting.

    Args:
        cache_instance: Cache instance to use (from get_llm_cache(), etc.)
        **kwargs: Arguments passed to cache.memoize() (expire, typed, etc.)

    Returns:
        Decorated function

    Examples:
        @memoize(get_llm_cache(), expire=3600, typed=True)
        def call_api(prompt: str):
            response = client.chat.completions.create(...)
            if not response.choices:
                raise ValueError("Invalid response")  # Exceptions are not cached
            return response
    """

    def decorator(func):
        memoized_func = cache_instance.memoize(**kwargs)(func)

        @functools.wraps(func)
        def wrapper(*args, **kw):
            if _cache_enabled:
                return memoized_func(*args, **kw)
            return func(*args, **kw)

        return wrapper

    return decorator


def generate_cache_key(data: Any) -> str:
    """Generate cache key from data (supports dataclasses, dicts, lists).

    Args:
        data: Data to generate key from

    Returns:
        SHA256 hash of the data
    """

    def _serialize(obj: Any) -> Any:
        """Recursively serialize object to JSON-serializable format"""
        if is_dataclass(obj) and not isinstance(obj, type):
            return asdict(obj)  # type: ignore
        elif isinstance(obj, list):
            return [_serialize(item) for item in obj]
        elif isinstance(obj, dict):
            return {k: _serialize(v) for k, v in obj.items()}
        else:
            return obj

    serialized_data = _serialize(data)
    data_str = json.dumps(serialized_data, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(data_str.encode()).hexdigest()
