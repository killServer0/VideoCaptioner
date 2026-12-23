"""Public (charity) LLM service: defaults, daily task quota and concurrency caps.

The "软件公益模型" provider of VideoCaptioner 1.3.3 is restored here as an
ordinary OpenAI-compatible provider whose defaults point at the author's
public endpoint.  Unlike 1.3.3 the endpoint/key/model are editable and the
quota/concurrency limits are configurable.

Quota semantics
---------------
* One *task* (one subtitle optimize / translate / summary run) consumes one
  unit, no matter how many LLM requests it issues internally.
* Usage is stored locally per calendar day in a small JSON file.  It is a
  courtesy limit for a shared public resource, not a security boundary: a
  determined user can always edit or delete the file.
* ``daily_limit == 0`` disables the daily cap.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any, Optional

from videocaptioner.config import APPDATA_PATH
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("public_service")

# Defaults restored from VideoCaptioner v1.3.3 (app/common/config.py).
PUBLIC_BASE_URL = "https://ddg.bkfeng.top/v1"
PUBLIC_MODEL = "gpt-4o-mini"
# Public, non-secret placeholder key that the author's endpoint expects (same as 1.3.3).
PUBLIC_API_KEY = "please-do-not-use-for-personal-purposes"

# Configurable defaults for the restored quota / throttling behaviour.
PUBLIC_DAILY_LIMIT = 30  # tasks per day; 0 = unlimited
PUBLIC_THREAD_NUM = 5
PUBLIC_BATCH_SIZE = 10

USAGE_FILE_NAME = "public_usage.json"


class PublicQuotaExceeded(RuntimeError):
    """Raised when the daily PUBLIC task quota has been used up."""


def _normalize_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u.endswith("/chat/completions"):
        u = u[: -len("/chat/completions")]
    return u.lower()


def is_public_endpoint(base_url: str, public_base_url: str = PUBLIC_BASE_URL) -> bool:
    """Return True when ``base_url`` points at the given PUBLIC endpoint."""
    if not base_url:
        return False
    return _normalize_url(base_url) == _normalize_url(public_base_url)


def is_default_public_endpoint(base_url: str) -> bool:
    """Return True when ``base_url`` is still the author's default public endpoint.

    Quota and concurrency caps apply only while the PUBLIC provider still uses
    this endpoint; a user-supplied custom endpoint is the user's own service.
    """
    return is_public_endpoint(base_url, PUBLIC_BASE_URL)


def remaining_today(limit: int, used: int) -> Optional[int]:
    """Remaining PUBLIC tasks today; ``None`` means unlimited."""
    if limit <= 0:
        return None
    return max(0, limit - used)


class PublicUsageStore:
    """Local per-day task counter for the PUBLIC provider (JSON file)."""

    _lock = threading.Lock()

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else APPDATA_PATH / USAGE_FILE_NAME

    # -- low-level file I/O -------------------------------------------------
    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("usage file is not a JSON object")
            used = int(data.get("used", 0))
            day = str(data.get("date", ""))
            if used < 0:
                used = 0
            return {"date": day, "used": used}
        except FileNotFoundError:
            return {"date": "", "used": 0}
        except Exception as exc:  # corrupted file -> treat as fresh, never crash
            logger.warning("PUBLIC usage file unreadable (%s); resetting today's count", exc)
            return {"date": "", "used": 0}

    def _write(self, day: str, used: int) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"date": day, "used": int(used)}, ensure_ascii=False)
        fd, tmp = tempfile.mkstemp(prefix=".public_usage_", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self.path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass

    @staticmethod
    def today() -> str:
        return date.today().isoformat()

    # -- public API ---------------------------------------------------------
    def used_today(self) -> int:
        with self._lock:
            data = self._read()
            return data["used"] if data["date"] == self.today() else 0

    def remaining(self, daily_limit: int) -> Optional[int]:
        return remaining_today(daily_limit, self.used_today())

    def consume(self, daily_limit: int) -> int:
        """Consume one task unit. Raises :class:`PublicQuotaExceeded` when exhausted.

        Returns the number of units used today after consumption (0 when
        unlimited, since no counting is needed).
        """
        if daily_limit <= 0:
            return 0
        with self._lock:
            day = self.today()
            data = self._read()
            used = data["used"] if data["date"] == day else 0
            if used >= daily_limit:
                raise PublicQuotaExceeded(quota_exhausted_message(daily_limit))
            used += 1
            try:
                self._write(day, used)
            except OSError as exc:
                logger.warning("Could not persist PUBLIC usage: %s", exc)
            return used

    def reset(self) -> None:
        with self._lock:
            try:
                self._write(self.today(), 0)
            except OSError as exc:
                logger.warning("Could not reset PUBLIC usage: %s", exc)


def quota_exhausted_message(daily_limit: int) -> str:
    return (
        f"公益 LLM 服务今日额度已用完（{daily_limit}/{daily_limit}）。"
        "请明天再试，或在设置中配置自己的 API（OpenAI 兼容等）。"
    )


def default_usage_store() -> PublicUsageStore:
    return PublicUsageStore()


def effective_public_limits(
    user_thread_num: int,
    user_batch_size: int,
    public_thread_num: int = PUBLIC_THREAD_NUM,
    public_batch_size: int = PUBLIC_BATCH_SIZE,
) -> tuple[int, int]:
    """Clamp user concurrency to the PUBLIC provider caps (min of both)."""
    thread_num = max(1, min(int(user_thread_num), int(public_thread_num)))
    batch_size = max(1, min(int(user_batch_size), int(public_batch_size)))
    return thread_num, batch_size


def apply_public_service(config: dict[str, Any]) -> dict[str, Any]:
    """CLI helper: when ``llm.service == 'public'``, use the public_* credentials.

    Mutates and returns ``config``.  The resolved values are copied into the
    regular ``llm.api_base/api_key/model`` keys and ``llm._public_effective``
    is set when the effective base URL is still the configured PUBLIC endpoint
    (quota + concurrency caps apply only in that case).
    """
    llm = config.get("llm", {})
    if str(llm.get("service", "") or "").strip().lower() != "public":
        llm["_public_effective"] = False
        return config
    public_base = str(llm.get("public_api_base") or PUBLIC_BASE_URL).strip()
    llm["api_base"] = public_base
    llm["api_key"] = str(llm.get("public_api_key") or PUBLIC_API_KEY)
    llm["model"] = str(llm.get("public_model") or PUBLIC_MODEL)
    llm["_public_effective"] = is_default_public_endpoint(str(llm.get("api_base", "")))
    return config
