"""r9：批量并发数提示按所选 Faster Whisper 模型动态估算显存（0.5GB 向上取整）。"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from videocaptioner.core.asr import vram_estimate as ve
from videocaptioner.core.entities import FasterWhisperModelEnum

ROOT = Path(__file__).resolve().parents[1]

# 真实设置页离屏探针（独立子进程：不依赖其它测试模块是否已创建 QApplication，也不碰开发者真实配置）
_CARD_PROBE = textwrap.dedent(
    r"""
    import os, sys, tempfile, pathlib
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["VIDEOCAPTIONER_NO_WATCHDOG"] = "1"
    root = sys.argv[1]
    sys.path.insert(0, root)
    iso = pathlib.Path(tempfile.mkdtemp(prefix="vc_r9_hint_"))
    import videocaptioner.config as C
    C.APPDATA_PATH = iso
    C.SETTINGS_PATH = iso / "settings.json"
    C.LOG_PATH = iso / "logs"
    from videocaptioner.core.utils.cache import disable_cache
    disable_cache()
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtTest import QTest
    app = QApplication([])
    from videocaptioner.core.entities import FasterWhisperModelEnum as M
    from videocaptioner.ui.common.config import cfg
    from videocaptioner.ui.view.setting_interface import SettingInterface
    cfg.set(cfg.faster_whisper_model, M.LARGE_V3)
    page = SettingInterface()
    page.resize(1000, 900)
    page.show()
    QTest.qWait(200)
    app.processEvents()
    card = page.batchConcurrencyCard
    out = []
    out.append("INIT|" + card.contentLabel.text())
    assert card.contentLabel.text() == "批量处理页同时运行的任务数，每个本地Faster Whisper CUDA任务约占用3GB显存(large-v3)", out[-1]
    for model, needle in (
        (M.LARGE_V3_TURBO, "约占用1.5GB显存(large-v3-turbo)"),
        (M.TINY, "约占用0.5GB显存(tiny)"),
        (M.BASE, "约占用0.5GB显存(base)"),
        (M.SMALL, "约占用1GB显存(small)"),
        (M.MEDIUM, "约占用2GB显存(medium)"),
        (M.LARGE_V1, "约占用3GB显存(large-v1)"),
        (M.LARGE_V2, "约占用3GB显存(large-v2)"),
        (M.LARGE_V3_TURBO, "约占用1.5GB显存(large-v3-turbo)"),
        (M.LARGE_V3, "约占用3GB显存(large-v3)"),
    ):
        cfg.set(cfg.faster_whisper_model, model)
        QTest.qWait(60)
        app.processEvents()
        text = card.contentLabel.text()
        out.append(model.value + "|" + text)
        assert needle in text, (model, text)
        assert "2.5GB+" not in text and "RTX PRO 5000" not in text
    # 切换后卡片高度仍为单行提示设计高度、不与相邻卡片重叠（不因换文案把布局撑乱）
    h = card.height()
    out.append("CARD_HEIGHT|%d" % h)
    assert 60 <= h <= 110, h
    print("\n".join(out))
    sys.stdout.flush()
    os._exit(0)
    """
)


def test_real_settings_card_updates_with_selected_model():
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _CARD_PROBE, str(ROOT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=150,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    assert result.returncode == 0, result.stdout[-1500:] + "\n" + result.stderr[-2500:]
    lines = [ln for ln in result.stdout.splitlines() if "|" in ln]
    assert any(ln.startswith("INIT|") and "约占用3GB显存(large-v3)" in ln for ln in lines), result.stdout[-800:]
    assert any(ln.startswith("large-v3-turbo|") and "约占用1.5GB显存(large-v3-turbo)" in ln for ln in lines)
    assert any(ln.startswith("CARD_HEIGHT|") for ln in lines)


class TestRounding:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (2.6, 3.0),  # 用户示例：2.6 → 3
            (2.4, 2.5),  # 2.4 → 2.5
            (1.9, 2.0),  # 1.9 → 2
            (1.0, 1.0),
            (0.1, 0.5),
            (0.25, 0.5),
            (2.5, 2.5),  # 恰好是 0.5 的倍数时不再进位
            (2.01, 2.5),
            (3.0, 3.0),
            (3.01, 3.5),
            (0.0, 0.0),
            (-1.0, 0.0),
        ],
    )
    def test_ceil_to_half_gb(self, raw, expected):
        assert ve.ceil_to_half_gb(raw) == expected

    def test_float_boundary_is_not_over_rounded(self):
        # 2.5 = 0.1+0.1+... 类浮点误差不应把 2.5 推成 3.0
        assert ve.ceil_to_half_gb(2.4999999999999996) == 2.5
        assert ve.ceil_to_half_gb(2.0000000001) == 2.0

    @pytest.mark.parametrize(
        ("raw", "text"),
        [(3.0, "3GB"), (2.5, "2.5GB"), (2.0, "2GB"), (1.5, "1.5GB"), (1.0, "1GB"), (0.5, "0.5GB")],
    )
    def test_format_gb(self, raw, text):
        assert ve.format_gb(raw) == text


class TestModelTable:
    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            (FasterWhisperModelEnum.TINY, "0.5GB"),
            (FasterWhisperModelEnum.BASE, "0.5GB"),
            (FasterWhisperModelEnum.SMALL, "1GB"),
            (FasterWhisperModelEnum.MEDIUM, "2GB"),
            (FasterWhisperModelEnum.LARGE_V1, "3GB"),
            (FasterWhisperModelEnum.LARGE_V2, "3GB"),
            (FasterWhisperModelEnum.LARGE_V3, "3GB"),
            (FasterWhisperModelEnum.LARGE_V3_TURBO, "1.5GB"),
        ],
    )
    def test_display_for_each_enum(self, model, expected):
        assert ve.display_vram_for_model(model) == expected

    def test_normalize_accepts_enum_str_and_repo_style_names(self):
        assert ve.normalize_model_name(FasterWhisperModelEnum.LARGE_V3) == "large-v3"
        assert ve.normalize_model_name("Large-v3-turbo") == "large-v3-turbo"
        assert ve.normalize_model_name("faster-whisper-tiny") == "tiny"
        assert ve.normalize_model_name("Systran/faster-whisper-large-v3") == "large-v3"
        assert ve.normalize_model_name(None) == ""

    def test_unknown_model_falls_back_to_default(self):
        assert ve.vram_gb_for_model("some-future-model") == ve.DEFAULT_VRAM_GB
        assert ve.vram_gb_for_model("some-future-model") == pytest.approx(2.9)
        assert ve.display_vram_for_model("some-future-model") == "3GB"


class TestHintText:
    def test_large_v3_hint_is_exactly_the_requested_copy(self):
        assert (
            ve.batch_concurrency_hint(FasterWhisperModelEnum.LARGE_V3)
            == "批量处理页同时运行的任务数，每个本地Faster Whisper CUDA任务约占用3GB显存(large-v3)"
        )

    def test_turbo_hint_changes_number_and_model_name(self):
        text = ve.batch_concurrency_hint(FasterWhisperModelEnum.LARGE_V3_TURBO)
        assert text == "批量处理页同时运行的任务数，每个本地Faster Whisper CUDA任务约占用1.5GB显存(large-v3-turbo)"
        assert "3GB" not in text

    def test_hint_reads_current_config_when_model_omitted(self, tmp_path, monkeypatch):
        import videocaptioner.config as C

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        monkeypatch.setattr(C, "SETTINGS_PATH", tmp_path / "settings.json")
        from videocaptioner.ui.common.config import cfg

        old = cfg.faster_whisper_model.value
        try:
            cfg.set(cfg.faster_whisper_model, FasterWhisperModelEnum.LARGE_V3_TURBO)
            assert "(large-v3-turbo)" in ve.batch_concurrency_hint()
            assert "1.5GB" in ve.batch_concurrency_hint()
            cfg.set(cfg.faster_whisper_model, FasterWhisperModelEnum.LARGE_V3)
            assert ve.batch_concurrency_hint().endswith("约占用3GB显存(large-v3)")
        finally:
            cfg.set(cfg.faster_whisper_model, old)
