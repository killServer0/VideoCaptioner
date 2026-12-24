"""r7：LLM 模型目录（分类 / 搜索 / 持久化）。

「检查连接」从 OpenAI 兼容接口拉到的模型 id 形如 ``provider/model``（如
``deepseek-official/deepseek-v4-pro``、``codearts/GLM-5.2``、``trae/DeepSeek-V4-Flash``、
``aggregate/dsv41f``）。按第一段作分类，长列表支持搜索；同时把拉到的列表落盘到
``APPDATA_PATH/llm_models/<provider-slug>.json``，下次启动/重启后仍可分类搜索。
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import List, Tuple

from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("model_catalog")

DEFAULT_CATEGORY = "其它"
PINNED_CATEGORIES: List[str] = [
    "aggregate",
    "deepseek-official",
    "deepseek-account",
    "trae",
]

_RECENT_LIMIT = 12


def _slug(provider: str) -> str:
    text = (provider or "").strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return text or "default"


def _dir() -> Path:
    from videocaptioner.config import APPDATA_PATH

    return Path(APPDATA_PATH) / "llm_models"


def _models_file(provider: str) -> Path:
    return _dir() / f"{_slug(provider)}.json"


def _recent_file(provider: str) -> Path:
    return _dir() / f"{_slug(provider)}.recent.json"


def categorize(model_id: str) -> str:
    """模型 id → 分类名：含 '/' 取第一段；否则 DEFAULT_CATEGORY。"""
    text = (model_id or "").strip()
    if "/" in text:
        head = text.split("/", 1)[0].strip()
        if head:
            return head
    return DEFAULT_CATEGORY


def short_name(model_id: str) -> str:
    """'/' 之后的部分；无 '/' 返回原串。"""
    text = (model_id or "").strip()
    if "/" in text:
        return text.split("/", 1)[1] or text
    return text


def _dedupe(models: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for m in models or []:
        if not isinstance(m, str):
            continue
        key = m.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def group_models(models: List[str]) -> List[Tuple[str, List[str]]]:
    """按分类分组：PINNED 顺序在前 → 其余按数量降序/名称升序 → DEFAULT_CATEGORY 最后。"""
    groups: dict[str, List[str]] = {}
    for m in _dedupe(models):
        groups.setdefault(categorize(m), []).append(m)
    if not groups:
        return []

    pinned = [c for c in PINNED_CATEGORIES if c in groups]
    rest = [c for c in groups if c not in pinned and c != DEFAULT_CATEGORY]
    rest.sort(key=lambda c: (-len(groups[c]), c.lower()))
    ordered = pinned + rest
    if DEFAULT_CATEGORY in groups:
        ordered.append(DEFAULT_CATEGORY)
    return [(c, groups[c]) for c in ordered]


def filter_models(models: List[str], query: str) -> List[str]:
    """大小写不敏感包含匹配（完整 id 或 short_name）；多词 AND；空 query 返回原列表。"""
    terms = [t.lower() for t in (query or "").split() if t.strip()]
    items = list(models or [])
    if not terms:
        return items
    out: List[str] = []
    for m in items:
        text = m.lower()
        short = short_name(m).lower()
        if all((t in text) or (t in short) for t in terms):
            out.append(m)
    return out


# ---------------- 持久化 ----------------


def _atomic_write(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception as e:  # noqa: BLE001 - 持久化失败只记日志
        logger.warning("写入模型缓存失败：%s (%s)", path, e)


def save_model_list(provider: str, models: List[str]) -> None:
    """持久化某提供商的模型列表到 APPDATA/llm_models/<slug>.json。"""
    try:
        cleaned = _dedupe(list(models or []))
        _atomic_write(
            _models_file(provider),
            {
                "provider": provider,
                "models": cleaned,
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("保存模型列表失败：%s", e)


def load_model_list(provider: str) -> List[str]:
    """读取持久化的模型列表；不存在/损坏返回 []。"""
    try:
        path = _models_file(provider)
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return []
        models = data.get("models")
        if not isinstance(models, list):
            return []
        return _dedupe([m for m in models if isinstance(m, str)])
    except Exception as e:  # noqa: BLE001
        logger.debug("读取模型列表失败：%s", e)
        return []


def push_recent_model(provider: str, model_id: str, limit: int = _RECENT_LIMIT) -> None:
    """记录最近使用的模型（最新在前、去重、最多 limit 条）。"""
    try:
        model_id = (model_id or "").strip()
        if not model_id:
            return
        recent = load_recent_models(provider, limit=1000)
        recent = [model_id] + [m for m in recent if m != model_id]
        recent = recent[: max(1, int(limit))]
        _atomic_write(_recent_file(provider), {"provider": provider, "models": recent})
    except Exception as e:  # noqa: BLE001
        logger.debug("记录最近模型失败：%s", e)


def load_recent_models(provider: str, limit: int = _RECENT_LIMIT) -> List[str]:
    """读取最近使用列表；异常返回 []。"""
    try:
        path = _recent_file(provider)
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return []
        models = data.get("models")
        if not isinstance(models, list):
            return []
        return _dedupe([m for m in models if isinstance(m, str)])[: max(1, int(limit))]
    except Exception as e:  # noqa: BLE001
        logger.debug("读取最近模型失败：%s", e)
        return []
