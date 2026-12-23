"""LLM-backed subtitle analysis for the GUI "智能摘要" button (restored v1.3.3 capability).

Uses the unified LLM client (retries / logging) and the existing
``analysis/video`` prompt that shipped with 1.4.2 but was never wired up.
Only the first ``max_chars`` characters of subtitle text are analysed (v1.3.3
used 3000).  Never raises for malformed model output: falls back to a plain
text summary so the user still sees something useful.
"""

from __future__ import annotations

import json
from typing import Any, Optional

import json_repair

from videocaptioner.core.llm import call_llm
from videocaptioner.core.prompts import get_prompt
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("subtitle_summarizer")

DEFAULT_MAX_CHARS = 3000


def normalize_summary(result: Any, raw_text: str = "") -> dict[str, Any]:
    """Normalize a parsed LLM result into ``{"summary": str, "terms": {"entities": [], "keywords": []}}``."""
    if isinstance(result, dict):
        summary = result.get("summary") or result.get("content") or ""
        terms = result.get("terms") or {}
        if not isinstance(terms, dict):
            terms = {}
        entities = terms.get("entities") or result.get("entities") or []
        keywords = terms.get("keywords") or result.get("keywords") or []
        if not isinstance(entities, list):
            entities = [str(entities)]
        if not isinstance(keywords, list):
            keywords = [str(keywords)]
        return {
            "summary": str(summary).strip(),
            "terms": {
                "entities": [str(x).strip() for x in entities if str(x).strip()],
                "keywords": [str(x).strip() for x in keywords if str(x).strip()],
            },
        }
    # Fallback: plain text summary (model returned non-JSON)
    return {
        "summary": (raw_text or str(result or "")).strip(),
        "terms": {"entities": [], "keywords": []},
    }


def format_summary_for_prompt(result: dict[str, Any]) -> str:
    """Render a normalized summary as text to append to the custom prompt (文稿提示)."""
    summary = result.get("summary", "")
    terms = result.get("terms", {}) or {}
    entities = terms.get("entities", [])
    keywords = terms.get("keywords", [])
    lines = []
    if summary:
        lines.append(_format_summary_prompt(summary, entities, keywords))
    return "\n".join(lines).strip()


def _format_summary_prompt(summary: str, entities: list[str], keywords: list[str]) -> str:
    parts = ["视频内容摘要与术语：", summary]
    if entities:
        parts.append("实体：" + "、".join(entities))
    if keywords:
        parts.append("关键词：" + "、".join(keywords))
    return "\n".join(parts)


class SubtitleSummarizer:
    """Summarize subtitle text into a JSON ``{summary, terms}`` structure."""

    def __init__(
        self,
        model: str,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        max_chars: int = DEFAULT_MAX_CHARS,
    ) -> None:
        self.model = model
        self.max_chars = max_chars
        # Endpoint/key are optional: the unified client reads OPENAI_BASE_URL /
        # OPENAI_API_KEY from the environment (set by the caller).
        self.base_url = base_url
        self.api_key = api_key

    def summarize(self, subtitle_content: str) -> dict[str, Any]:
        """Summarize subtitle text; returns normalized result or raises on API failure."""
        text = (subtitle_content or "").strip()
        if not text:
            return normalize_summary({"summary": "", "terms": {}}, "")
        text = text[: self.max_chars]
        logger.info("开始摘要化字幕内容（%d 字符，最多 %d）", len(text), self.max_chars)
        messages = [
            {"role": "system", "content": get_prompt("analysis/video")},
            {"role": "user", "content": f"summarize the video content:\n{text}"},
        ]
        response = call_llm(messages=messages, model=self.model)
        raw_text = response.choices[0].message.content or ""
        try:
            parsed = json_repair.loads(raw_text)
            return normalize_summary(parsed, raw_text)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            logger.warning("摘要结果 JSON 解析失败，降级为纯文本摘要: %s", exc)
            return normalize_summary(None, raw_text)
