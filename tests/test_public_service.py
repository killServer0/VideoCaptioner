"""Tests for the restored 软件公益模型 (PUBLIC) provider: quota store and limits."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from videocaptioner.core.llm.public_service import (
    PUBLIC_API_KEY,
    PUBLIC_BASE_URL,
    PUBLIC_BATCH_SIZE,
    PUBLIC_DAILY_LIMIT,
    PUBLIC_MODEL,
    PUBLIC_THREAD_NUM,
    PublicQuotaExceeded,
    PublicUsageStore,
    apply_public_service,
    effective_public_limits,
    is_default_public_endpoint,
    is_public_endpoint,
    remaining_today,
)


class TestDefaultsRestoredFromV133:
    def test_defaults_match_v133(self):
        assert PUBLIC_BASE_URL == "https://ddg.bkfeng.top/v1"
        assert PUBLIC_MODEL == "gpt-4o-mini"
        assert PUBLIC_API_KEY == "please-do-not-use-for-personal-purposes"
        assert PUBLIC_DAILY_LIMIT == 30
        assert PUBLIC_THREAD_NUM == 5
        assert PUBLIC_BATCH_SIZE == 10

    def test_enum_contains_public(self):
        from videocaptioner.core.entities import LLMServiceEnum

        assert LLMServiceEnum.PUBLIC.value == "软件公益模型"
        assert LLMServiceEnum.OPENAI.value == "OpenAI 兼容"


class TestUsageStore:
    def test_initial_usage_is_zero(self, tmp_path: Path):
        store = PublicUsageStore(tmp_path / "usage.json")
        assert store.used_today() == 0
        assert store.remaining(30) == 30

    def test_consume_increments_up_to_limit(self, tmp_path: Path):
        store = PublicUsageStore(tmp_path / "usage.json")
        for i in range(1, 4):
            assert store.consume(3) == i
        assert store.used_today() == 3
        with pytest.raises(PublicQuotaExceeded) as exc:
            store.consume(3)
        assert "公益 LLM 服务今日额度已用完" in str(exc.value)
        assert store.used_today() == 3

    def test_limit_zero_means_unlimited(self, tmp_path: Path):
        store = PublicUsageStore(tmp_path / "usage.json")
        for _ in range(50):
            store.consume(0)
        assert store.remaining(0) is None
        assert not (tmp_path / "usage.json").exists()

    def test_stale_date_resets_counter(self, tmp_path: Path):
        path = tmp_path / "usage.json"
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        path.write_text(json.dumps({"date": yesterday, "used": 999}), encoding="utf-8")
        store = PublicUsageStore(path)
        assert store.used_today() == 0
        assert store.remaining(30) == 30
        assert store.consume(30) == 1
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data == {"date": date.today().isoformat(), "used": 1}

    def test_corrupted_file_is_treated_as_fresh(self, tmp_path: Path):
        path = tmp_path / "usage.json"
        path.write_text("{not json", encoding="utf-8")
        store = PublicUsageStore(path)
        assert store.remaining(30) == 30
        assert store.consume(30) == 1

    def test_reset_zeroes_today(self, tmp_path: Path):
        store = PublicUsageStore(tmp_path / "usage.json")
        store.consume(30)
        store.reset()
        assert store.used_today() == 0

    def test_remaining_helper(self):
        assert remaining_today(30, 0) == 30
        assert remaining_today(30, 29) == 1
        assert remaining_today(30, 30) == 0
        assert remaining_today(30, 40) == 0
        assert remaining_today(0, 50) is None


class TestLimitsAndEndpoints:
    def test_effective_public_limits_clamps(self):
        assert effective_public_limits(10, 20) == (5, 10)
        assert effective_public_limits(2, 3) == (2, 3)
        assert effective_public_limits(1, 1) == (1, 1)

    def test_custom_configurable_caps(self):
        assert effective_public_limits(10, 20, public_thread_num=8, public_batch_size=15) == (8, 15)

    def test_endpoint_detection(self):
        assert is_default_public_endpoint("https://ddg.bkfeng.top/v1")
        assert is_default_public_endpoint("https://ddg.bkfeng.top/v1/")
        assert not is_default_public_endpoint("https://api.openai.com/v1")
        assert is_public_endpoint("https://my.example/v1", "https://my.example/v1")

    def test_apply_public_service_fills_credentials(self):
        config = {"llm": {"service": "public", "api_key": "", "api_base": "", "model": ""}}
        apply_public_service(config)
        assert config["llm"]["api_base"] == PUBLIC_BASE_URL
        assert config["llm"]["api_key"] == PUBLIC_API_KEY
        assert config["llm"]["model"] == PUBLIC_MODEL
        assert config["llm"]["_public_effective"] is True

    def test_apply_public_service_ignored_for_other_services(self):
        config = {"llm": {"service": "", "api_key": "u-key", "api_base": "https://api.openai.com/v1", "model": "gpt-4o"}}
        apply_public_service(config)
        assert config["llm"]["api_key"] == "u-key"
        assert config["llm"]["_public_effective"] is False

    def test_custom_public_base_not_counted(self):
        config = {
            "llm": {
                "service": "public",
                "public_api_base": "https://my-own.example/v1",
                "public_api_key": "my-key",
                "public_model": "my-model",
            }
        }
        apply_public_service(config)
        assert config["llm"]["api_base"] == "https://my-own.example/v1"
        assert config["llm"]["api_key"] == "my-key"
        assert config["llm"]["model"] == "my-model"
        assert config["llm"]["_public_effective"] is False


class TestCliIntegration:
    def test_cli_defaults_expose_public_settings(self):
        from videocaptioner.cli.config import DEFAULTS

        llm = DEFAULTS["llm"]
        assert llm["public_api_base"] == PUBLIC_BASE_URL
        assert llm["public_model"] == PUBLIC_MODEL
        assert llm["public_daily_limit"] == 30
        assert llm["public_thread_num"] == 5
        assert llm["public_batch_size"] == 10

    def test_env_overrides_enable_public(self, monkeypatch):
        from videocaptioner.cli.config import build_config

        monkeypatch.setenv("VIDEOCAPTIONER_LLM_SERVICE", "public")
        config = build_config()
        assert config["llm"]["service"] == "public"
        assert config["llm"]["_public_effective"] is True
        assert config["llm"]["api_base"] == PUBLIC_BASE_URL

    def test_subtitle_defaults_restored(self):
        from videocaptioner.cli.config import DEFAULTS

        assert DEFAULTS["subtitle"]["split_type"] == "sentence"
        assert DEFAULTS["subtitle"]["remove_punctuation"] is True
