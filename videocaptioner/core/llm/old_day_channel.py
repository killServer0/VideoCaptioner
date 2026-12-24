"""旧日专用通道：DSH（DeepSeek Harness）里 Jet Hub（dsh-providers-hub）插件提供的本机 OpenAI 兼容网关。

网关随插件启动，默认监听 ``http://127.0.0.1:8326/v1``，复用 DSH 中已登录账号与
模型，鉴权为 ``Authorization: Bearer <网关 API Key>``。本模块只负责默认地址、
默认模型，以及「到本机 DSH 目录 / 环境变量读取网关密钥」这几件小事；**不内置
任何密钥**——密钥属于用户本机，由 DSH 运行时生成（``$DSH_HOME/openai-gateway/api-key``
或环境变量 ``DSH_OPENAI_GATEWAY_API_KEY``）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

OLD_DAY_CHANNEL_NAME = "旧日专用通道"
OLD_DAY_DEFAULT_HOST = "127.0.0.1"
OLD_DAY_DEFAULT_PORT = "8326"
OLD_DAY_DEFAULT_BASE_URL = f"http://{OLD_DAY_DEFAULT_HOST}:{OLD_DAY_DEFAULT_PORT}/v1"

# 供下拉预填的候选模型（真实可用列表以「检查连接」后网关返回的 /v1/models 为准）
OLD_DAY_DEFAULT_MODELS = [
    "deepseek-official/deepseek-v4-pro",
    "deepseek-official/deepseek-flash",
    "trae/DeepSeek-V4-Flash",
]
OLD_DAY_DEFAULT_MODEL = OLD_DAY_DEFAULT_MODELS[0]


def dsh_home() -> Path:
    """DSH 主目录：优先环境变量 DSH_HOME，否则 ~/.dsh。"""
    env = os.environ.get("DSH_HOME", "").strip()
    return Path(env) if env else Path.home() / ".dsh"


def dsh_gateway_key_path() -> Path:
    """DSH Jet Hub 网关密钥文件的默认位置：$DSH_HOME/openai-gateway/api-key。"""
    return dsh_home() / "openai-gateway" / "api-key"


def resolve_dsh_gateway_base_url() -> str:
    """网关实际监听地址对应的 Base URL（遵循 DSH_OPENAI_GATEWAY_HOST / _PORT）。"""
    host = os.environ.get("DSH_OPENAI_GATEWAY_HOST", "").strip() or OLD_DAY_DEFAULT_HOST
    port = os.environ.get("DSH_OPENAI_GATEWAY_PORT", "").strip() or OLD_DAY_DEFAULT_PORT
    return f"http://{host}:{port}/v1"


def read_dsh_gateway_key() -> Optional[str]:
    """读取本机 DSH 网关的 Bearer 密钥；读不到返回 None。

    优先级与 DSH 插件一致：环境变量 ``DSH_OPENAI_GATEWAY_API_KEY`` 优先，
    否则读取 ``$DSH_HOME/openai-gateway/api-key``（整行，去首尾空白）。
    """
    env = os.environ.get("DSH_OPENAI_GATEWAY_API_KEY", "").strip()
    if env:
        return env
    try:
        key = dsh_gateway_key_path().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return key or None


OLD_DAY_CLI_SERVICE_ALIASES = ("old-day", "old_day", "oldday")


def apply_old_day_channel(config: dict) -> dict:
    """CLI helper: when ``llm.service`` is ``old-day``, resolve the 旧日专用通道 values.

    Copies old_day_* into the regular llm.api_base/api_key/model keys.  When no
    API key was configured, reads the local DSH Jet Hub gateway key (env var or
    ``$DSH_HOME/openai-gateway/api-key``).  Never consumes PUBLIC quota.
    """
    llm = config.get("llm", {})
    if str(llm.get("service", "") or "").strip().lower() not in OLD_DAY_CLI_SERVICE_ALIASES:
        return config
    llm["api_base"] = (
        str(llm.get("old_day_api_base") or "").strip() or OLD_DAY_DEFAULT_BASE_URL
    )
    llm["api_key"] = (
        str(llm.get("old_day_api_key") or "").strip() or (read_dsh_gateway_key() or "")
    )
    llm["model"] = str(llm.get("old_day_model") or "").strip() or OLD_DAY_DEFAULT_MODEL
    return config
