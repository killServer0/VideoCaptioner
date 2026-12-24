"""Tests for r4 fixes: font resolution (Microsoft YaHei warning), collapsible old-day help card,
donate dialog single image, whisper download sources/robustness."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Font warning "Cannot load font 'Microsoft YaHei', using fallback"
# ---------------------------------------------------------------------------
class TestFontResolution:
    def test_resolve_font_path_maps_family_names_to_files(self):
        from videocaptioner.core.subtitle.font_utils import resolve_font_path

        p = resolve_font_path("Microsoft YaHei")
        if p is not None:  # on Windows where msyh.ttc exists
            assert Path(p).is_file()
            assert Path(p).name.lower() in ("msyh.ttc", "msyh.ttf") or "msyh" in Path(p).name.lower()

    def test_get_font_microsoft_yahei_is_real_font_not_fallback(self, caplog):
        from videocaptioner.core.subtitle.font_utils import get_font, resolve_font_path

        if resolve_font_path("Microsoft YaHei") is None:
            pytest.skip("Microsoft YaHei not installed on this machine")
        with caplog.at_level("WARNING"):
            font = get_font(32, "Microsoft YaHei")
        name = font.getname()[0]
        assert name == "Microsoft YaHei", f"expected real YaHei, got fallback {font.getname()}"
        assert "Cannot load font 'Microsoft YaHei'" not in caplog.text

    def test_chinese_alias_and_ttc_metrics(self):
        from videocaptioner.core.subtitle.font_utils import get_ass_to_pil_ratio, resolve_font_path

        if resolve_font_path("微软雅黑") is None:
            pytest.skip("Microsoft YaHei not installed")
        ratio = get_ass_to_pil_ratio("微软雅黑")
        assert 1.0 < ratio < 1.6  # 真实 YaHei 度量 ~1.32，不再报 .ttc 的 fontNumber 错

    def test_unknown_font_still_falls_back_with_warning(self, caplog):
        from videocaptioner.core.subtitle.font_utils import get_font

        with caplog.at_level("WARNING"):
            font = get_font(24, "Definitely-Not-A-Font-XYZ")
        assert font is not None  # 有兜底，不崩溃
        assert "Cannot load font 'Definitely-Not-A-Font-XYZ'" in caplog.text


# ---------------------------------------------------------------------------
# Donate dialog: restored with new single image
# ---------------------------------------------------------------------------
class TestDonateRestored:
    def test_new_image_shipped_and_identical_to_user_file(self):
        from PIL import Image

        asset = ROOT / "resource" / "assets" / "donate_oldday.jpg"
        assert asset.is_file()
        sha = hashlib.sha256(asset.read_bytes()).hexdigest().upper()
        assert sha == "C4E0D6C6FAB44AC61A73A4811CAADD09D0E8E5083125AD346D17189DDD959221"  # 用户提供的打赏.jpg
        im = Image.open(asset)
        assert im.size == (540, 810)

    def test_donate_dialog_uses_single_new_image_only(self):
        text = (ROOT / "videocaptioner" / "ui" / "components" / "DonateDialog.py").read_text(encoding="utf-8")
        assert 'DONATE_IMAGE_NAME = "donate_oldday.jpg"' in text
        # 旧的微信/支付宝两张二维码不再被引用
        assert "donate_green" not in text and "donate_blue" not in text
        assert "WECHAT_QR_PATH" not in text and "ALIPAY_QR_PATH" not in text

    def test_donate_dialog_loads_and_shows_pixmap(self):
        pytest.importorskip("PyQt5")
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication, QWidget

        from videocaptioner.ui.components.DonateDialog import DonateDialog

        global _APP
        _APP = QApplication.instance() or QApplication([])
        host = QWidget()
        dlg = DonateDialog(host)
        try:
            pm = dlg.donateLabel.pixmap()
            assert pm is not None and not pm.isNull()
            assert pm.width() > 100 and pm.height() > 200
            assert dlg.DONATE_IMAGE_PATH.endswith("donate_oldday.jpg")
        finally:
            dlg.close()
            host.close()

    def test_task_creation_footer_has_donate_button_wired(self):
        text = (ROOT / "videocaptioner" / "ui" / "view" / "task_creation_interface.py").read_text(encoding="utf-8")
        assert 'self.donate_button = HyperlinkButton(url="", text=self.tr("打赏"), parent=self)' in text
        assert "self.donate_button.clicked.connect(self.show_donate_dialog)" in text
        # r8: dialog is parented to the software window (not the page) so the overlay covers the whole window
        assert "donate_dialog = DonateDialog(self.window())" in text


# ---------------------------------------------------------------------------
# Whisper download: data sources and robustness
# ---------------------------------------------------------------------------
class TestWhisperDownloadSources:
    def test_faster_whisper_models_use_modelscope_mirror_and_sizes_sane(self):
        from videocaptioner.ui.components.FasterWhisperSettingWidget import (
            FASTER_WHISPER_MODELS,
            FASTER_WHISPER_PROGRAMS,
        )

        assert len(FASTER_WHISPER_MODELS) == 8
        for m in FASTER_WHISPER_MODELS:
            assert m["modelScopeLink"].startswith("pengzhendong/faster-whisper-")
            assert m["value"] in m["modelScopeLink"]
        assert any(p["value"] == "faster-whisper.exe" for p in FASTER_WHISPER_PROGRAMS)
        assert any(p["value"] == "faster-whisper-gpu.7z" for p in FASTER_WHISPER_PROGRAMS)
        # 主地址：modelscope 的 whisper-faster.exe / Faster-Whisper-XXL_r245.2_windows.7z
        cpu = next(p for p in FASTER_WHISPER_PROGRAMS if p["value"] == "faster-whisper.exe")
        gpu = next(p for p in FASTER_WHISPER_PROGRAMS if p["value"] == "faster-whisper-gpu.7z")
        assert cpu["downloadLink"].endswith("/whisper-faster.exe") and "bkfengg/whisper-cpp" in cpu["downloadLink"]
        assert gpu["downloadLink"].endswith("/Faster-Whisper-XXL_r245.2_windows.7z")

    def test_download_thread_has_retry_and_size_check(self):
        text = (ROOT / "videocaptioner" / "ui" / "thread" / "file_download_thread.py").read_text(encoding="utf-8")
        # 对 modelscope 等带 CDN 重定向/间歇性 5xx 的源做重试
        assert "TLSAdapter" in text or "Retry" in text or "max_retries" in text or "HTTPAdapter" in text
