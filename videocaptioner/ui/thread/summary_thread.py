"""Background thread for the subtitle "智能摘要" action (restored v1.3.3 capability)."""

from __future__ import annotations

import os

from PyQt5.QtCore import QThread, pyqtSignal

from videocaptioner.core.analysis.summarizer import SubtitleSummarizer
from videocaptioner.core.llm.client import reset_llm_client
from videocaptioner.core.llm.public_service import (
    PublicQuotaExceeded,
    default_usage_store,
)
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("summary_thread")


class SummaryThread(QThread):
    """Run the subtitle summarizer off the UI thread using the active LLM config."""

    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, subtitle_text: str, parent=None):
        super().__init__(parent)
        self.subtitle_text = subtitle_text

    def run(self) -> None:
        try:
            from videocaptioner.ui.common.config import cfg
            from videocaptioner.ui.task_factory import TaskFactory
            llm = TaskFactory.resolve_llm_settings()
            model = llm["llm_model"]
            base_url = llm["base_url"]
            api_key = llm["api_key"]
            if not (base_url and api_key and model):
                self.error.emit(self.tr("LLM API 未配置，请先在设置中配置 LLM 服务"))
                return

            # PUBLIC provider: one summary task consumes one daily unit.
            if llm["is_public_effective"]:
                limit = int(cfg.public_daily_limit.value)
                try:
                    default_usage_store().consume(limit)
                except PublicQuotaExceeded as exc:
                    self.error.emit(str(exc))
                    return

            os.environ["OPENAI_BASE_URL"] = base_url
            os.environ["OPENAI_API_KEY"] = api_key
            # The unified client caches a singleton; make it pick up new settings.
            reset_llm_client()

            summarizer = SubtitleSummarizer(model=model)
            result = summarizer.summarize(self.subtitle_text)
            self.finished.emit(result)
        except Exception as exc:  # network/API errors are reported to the UI
            logger.exception("字幕摘要失败: %s", exc)
            self.error.emit(str(exc))
