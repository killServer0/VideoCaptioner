"""Subtitle analysis package (restored summarization capability)."""

from .summarizer import (
    DEFAULT_MAX_CHARS,
    SubtitleSummarizer,
    format_summary_for_prompt,
    normalize_summary,
)

__all__ = [
    "DEFAULT_MAX_CHARS",
    "SubtitleSummarizer",
    "format_summary_for_prompt",
    "normalize_summary",
]
