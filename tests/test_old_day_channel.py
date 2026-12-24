"""旧日专用通道（本地 DSH Jet Hub OpenAI 兼容网关）的回归测试。

覆盖：默认值/常量、密钥读取优先级（环境变量 > 文件）、CLI/GUI 解析路径、
GUI 选中后说明卡片与「从本机 DSH 读取」按钮的行为。不包含对真实网关的联网调用
（那部分属于手工/集成验证，见 tests 之外的说明）。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Keep the QApplication alive for the whole pytest process: if it is garbage-collected,
# qfluentwidgets ConfigItems created under it are deleted too and later GUI tests crash.
_QT_APP = None


class TestConstantsAndKeyResolution:
    def test_defaults(self):
        from videocaptioner.core.llm import old_day_channel as m

        assert m.OLD_DAY_CHANNEL_NAME == "旧日专用通道"
        assert m.OLD_DAY_DEFAULT_BASE_URL == "http://127.0.0.1:8326/v1"
        assert m.OLD_DAY_DEFAULT_MODEL in m.OLD_DAY_DEFAULT_MODELS
        assert m.dsh_gateway_key_path().parts[-2:] == ("openai-gateway", "api-key")

    def test_env_var_takes_priority(self, monkeypatch, tmp_path):
        from videocaptioner.core.llm import old_day_channel as m

        monkeypatch.setenv("DSH_HOME", str(tmp_path))
        (tmp_path / "openai-gateway").mkdir()
        (tmp_path / "openai-gateway" / "api-key").write_text("file-key\n", encoding="utf-8")
        monkeypatch.delenv("DSH_OPENAI_GATEWAY_API_KEY", raising=False)
        assert m.read_dsh_gateway_key() == "file-key"
        monkeypatch.setenv("DSH_OPENAI_GATEWAY_API_KEY", "env-key")
        assert m.read_dsh_gateway_key() == "env-key"

    def test_missing_key_returns_none(self, monkeypatch, tmp_path):
        from videocaptioner.core.llm import old_day_channel as m

        monkeypatch.setenv("DSH_HOME", str(tmp_path / "nope"))
        monkeypatch.delenv("DSH_OPENAI_GATEWAY_API_KEY", raising=False)
        assert m.read_dsh_gateway_key() is None

    def test_base_url_follows_env(self, monkeypatch):
        from videocaptioner.core.llm import old_day_channel as m

        monkeypatch.delenv("DSH_OPENAI_GATEWAY_HOST", raising=False)
        monkeypatch.delenv("DSH_OPENAI_GATEWAY_PORT", raising=False)
        assert m.resolve_dsh_gateway_base_url() == "http://127.0.0.1:8326/v1"
        monkeypatch.setenv("DSH_OPENAI_GATEWAY_PORT", "9999")
        assert m.resolve_dsh_gateway_base_url() == "http://127.0.0.1:9999/v1"


class TestConfigAndEnum:
    def test_enum_member(self):
        from videocaptioner.core.entities import LLMServiceEnum

        assert LLMServiceEnum("旧日专用通道") is LLMServiceEnum.OLD_DAY
        assert [e.value for e in LLMServiceEnum].count("旧日专用通道") == 1

    def test_config_defaults_no_secret_embedded(self):
        from videocaptioner.ui.common.config import cfg

        # defaultValue 才是代码里内置的默认：密钥必须是空串（不随包分发任何密钥），
        # 当前生效值可能来自用户本机 settings.json / GUI 自动填入。
        assert cfg.old_day_api_base.defaultValue == "http://127.0.0.1:8326/v1"
        assert cfg.old_day_api_key.defaultValue == ""
        assert cfg.old_day_model.defaultValue == "deepseek-official/deepseek-v4-pro"


class TestResolvePaths:
    def test_task_factory_resolves_and_autofills_key(self, monkeypatch, tmp_path):
        from videocaptioner.core.entities import LLMServiceEnum
        from videocaptioner.ui.common.config import cfg
        from videocaptioner.ui.task_factory import TaskFactory

        monkeypatch.setenv("DSH_HOME", str(tmp_path))
        monkeypatch.delenv("DSH_OPENAI_GATEWAY_API_KEY", raising=False)
        (tmp_path / "openai-gateway").mkdir()
        (tmp_path / "openai-gateway" / "api-key").write_text("abc123\n", encoding="utf-8")

        saved = (cfg.llm_service.value, cfg.old_day_api_base.value, cfg.old_day_api_key.value, cfg.old_day_model.value)
        try:
            cfg.llm_service.value = LLMServiceEnum.OLD_DAY
            cfg.old_day_api_base.value = "http://127.0.0.1:8326/v1"
            cfg.old_day_api_key.value = ""
            cfg.old_day_model.value = "deepseek-official/deepseek-v4-pro"
            r = TaskFactory.resolve_llm_settings()
            assert r["base_url"] == "http://127.0.0.1:8326/v1"
            assert r["api_key"] == "abc123"
            assert r["llm_model"] == "deepseek-official/deepseek-v4-pro"
            assert r["is_public_effective"] is False  # 不占公益额度
            assert r["thread_num"] == cfg.thread_num.value  # 不做公益并发钳制

            cfg.old_day_api_key.value = "user-pasted-key"
            r = TaskFactory.resolve_llm_settings()
            assert r["api_key"] == "user-pasted-key"  # 用户填了就用用户的
        finally:
            (cfg.llm_service.value, cfg.old_day_api_base.value, cfg.old_day_api_key.value, cfg.old_day_model.value) = saved

    def test_cli_build_config_old_day(self, monkeypatch, tmp_path):
        from videocaptioner.cli.config import build_config

        monkeypatch.setenv("DSH_HOME", str(tmp_path))
        monkeypatch.delenv("DSH_OPENAI_GATEWAY_API_KEY", raising=False)
        (tmp_path / "openai-gateway").mkdir()
        (tmp_path / "openai-gateway" / "api-key").write_text("cli-key\n", encoding="utf-8")
        cfg = build_config(cli_overrides={"llm": {"service": "old-day"}}, config_path=tmp_path / "none.toml")
        assert cfg["llm"]["api_base"] == "http://127.0.0.1:8326/v1"
        assert cfg["llm"]["api_key"] == "cli-key"
        assert cfg["llm"]["model"] == "deepseek-official/deepseek-v4-pro"
        assert cfg["llm"]["_public_effective"] is False

    def test_cli_llm_service_choice(self):
        text = (ROOT / "videocaptioner" / "cli" / "main.py").read_text(encoding="utf-8")
        assert 'choices=["public", "old-day"]' in text

    def test_split_is_treated_as_usable_llm_for_old_day(self):
        from videocaptioner.core.entities import SubtitleConfig
        from videocaptioner.ui.thread.subtitle_thread import SubtitleThread

        c = SubtitleConfig(base_url="http://127.0.0.1:8326/v1", api_key="k", llm_model="deepseek-official/deepseek-v4-pro")
        assert SubtitleThread._has_usable_llm(c) is True


class TestGuiIntegration:
    def test_selecting_channel_shows_info_and_fetch_cards(self, tmp_path, monkeypatch):
        pytest.importorskip("PyQt5")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtTest import QTest
        from PyQt5.QtWidgets import QApplication, QWidget

        from videocaptioner.core.entities import LLMServiceEnum
        from videocaptioner.ui.common.config import cfg
        from videocaptioner.ui.view import setting_interface as si_mod

        monkeypatch.setenv("DSH_HOME", str(tmp_path))
        monkeypatch.setenv("DSH_OPENAI_GATEWAY_API_KEY", "env-gateway-key")
        global _QT_APP
        app = QApplication.instance() or QApplication([])
        _QT_APP = app
        host = QWidget()
        si = si_mod.SettingInterface(host)
        saved = (cfg.llm_service.value, cfg.old_day_api_key.value, cfg.old_day_api_base.value)
        si.show()
        QTest.qWait(100)

        try:
            si.llmServiceCard.comboBox.setCurrentText(LLMServiceEnum.OLD_DAY.value)
            QTest.qWait(100)
            app.processEvents()

            grp = si.llmGroup
            info = si.oldDayInfoCard
            assert info.isVisibleTo(grp)
            # r4：说明默认折叠，高度只有一张普通卡片那么高；「从本机 DSH 读取」是卡片头部右侧的按钮
            assert info.is_expanded is False
            assert info.height() == 70
            assert si.oldDayFetchButton is info.actionButton()
            assert si.oldDayFetchButton.isVisibleTo(info)
            assert not any(lbl.isVisibleTo(info) for lbl in info._body_widgets)
        # 其它提供商的卡片此时应全部隐藏
            for service, conf in si.llm_service_configs.items():
                if service is not LLMServiceEnum.OLD_DAY:
                    assert all(not c.isVisibleTo(grp) for c in conf["cards"]), service

        # The info card explains where to get the URL and API key.
            from PyQt5.QtWidgets import QLabel

            info_text = " ".join(w.text() for w in si.oldDayInfoCard.findChildren(QLabel))
            assert "http://127.0.0.1:8326/v1" in info_text
            assert "API 请求地址" in info_text and "API Key" in info_text
            assert "复制密钥" in info_text and "openai-gateway" in info_text
            assert "DSH_OPENAI_GATEWAY_API_KEY" in info_text

            # 点箭头展开 → 正文标签可见且高度变大；再点一次折叠回 70px
            info.arrowButton.clicked.emit()
            QTest.qWait(30)
            assert info.is_expanded is True
            assert info.height() > 300
            assert all(lbl.isVisibleTo(info) for lbl in info._body_widgets)
            info.toggle()
            QTest.qWait(30)
            assert info.is_expanded is False
            assert info.height() == 70
            assert not any(lbl.isVisibleTo(info) for lbl in info._body_widgets)

        # 「从本机 DSH 读取」按钮：从环境变量读到密钥并填入配置
            # InfoBar 弹窗是挂在该窗口上的顶层收件箱，窗口销毁后残留的排队事件会影响同进程后续 GUI 测试；
            # 这里把 InfoBar 的展示方法换成空操作，只验证「读取并填入」这一行为本身。
            from unittest.mock import patch

            with (
                patch.object(si_mod.InfoBar, "success"),
                patch.object(si_mod.InfoBar, "warning"),
                patch.object(si_mod.InfoBar, "info"),
            ):
                si.fillOldDayChannelFromDsh()

                assert cfg.old_day_api_key.value == "env-gateway-key"
                assert cfg.old_day_api_base.value == "http://127.0.0.1:8326/v1"

                # Clicking the actual button triggers the same handler (signal wiring).
                cfg.set(cfg.old_day_api_key, "")
                si.oldDayFetchButton.click()
                QTest.qWait(50)
                assert cfg.old_day_api_key.value == "env-gateway-key"
        finally:
            # 还原配置，别把测试里选的通道/临时 key 留在本机 settings.json 里
            cfg.set(cfg.llm_service, saved[0])
            cfg.set(cfg.old_day_api_key, saved[1])
            cfg.set(cfg.old_day_api_base, saved[2])
            host.close()

    def test_info_card_bottom_of_llm_group(self):
        text = (ROOT / "videocaptioner" / "ui" / "view" / "setting_interface.py").read_text(encoding="utf-8")
        # r4：说明折叠进「自动填入网关地址与 API Key」卡片本身，不再单独铺开
        assert "oldDayExtraCards" not in text
        assert "oldDayFetchKeyCard" not in text
        assert "self.oldDayInfoCard = OldDayChannelInfoCard(self.llmGroup)" in text
        assert "self.oldDayInfoCard.setActionWidget(self.oldDayFetchButton)" in text
        assert "self.oldDayInfoCard.expandedChanged.connect(self._on_old_day_info_expanded)" in text
        # 它作为 OLD_DAY 的卡片之一，经 llm_service_configs 循环 addSettingCard 加入布局
        assert 'self.llm_service_configs[LLMServiceEnum.OLD_DAY]["cards"] + [self.oldDayInfoCard]' in text
        assert "for card in config[\"cards\"]:" in text and "self.llmGroup.addSettingCard(card)" in text
