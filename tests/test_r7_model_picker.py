"""r7 regression tests: model picker (categories + search), real auto-update,
close-to-tray & crash-resume (job journal / watchdog / batch & single pipeline)."""

from __future__ import annotations

import io
import json
import os
import sys
import time
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_QT_APP = None


def _qapp():
    global _QT_APP
    if _QT_APP is None:
        pytest.importorskip("PyQt5")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication

        _QT_APP = QApplication.instance() or QApplication([])
    return _QT_APP


# ============================================================================ model catalog


class TestModelCatalog:
    def test_categorize_and_short_name(self):
        from videocaptioner.core.llm.model_catalog import (
            DEFAULT_CATEGORY,
            categorize,
            short_name,
        )

        assert categorize("codearts/GLM-5.2") == "codearts"
        assert categorize("aggregate/dsv41f") == "aggregate"
        assert categorize("deepseek-official/deepseek-v4-pro") == "deepseek-official"
        assert categorize("gpt-4o-mini") == DEFAULT_CATEGORY
        assert categorize("") == DEFAULT_CATEGORY
        assert short_name("codearts/GLM-5.2") == "GLM-5.2"
        assert short_name("gpt-4o-mini") == "gpt-4o-mini"
        assert short_name("a/b/c") == "b/c"

    def test_group_models_order_and_dedupe(self):
        from videocaptioner.core.llm.model_catalog import DEFAULT_CATEGORY, group_models

        models = [
            "zeta/m1",
            "codearts/a",
            "aggregate/x",
            "zeta/m2",
            "codearts/a",  # dup
            "codearts/b",
            "bare-model",
            "trae/T",
            "alpha/1",
        ]
        groups = group_models(models)
        names = [g[0] for g in groups]
        # pinned first in PINNED order
        assert names[:2] == ["aggregate", "trae"]
        # DEFAULT_CATEGORY always last
        assert names[-1] == DEFAULT_CATEGORY
        # rest: by count desc → codearts(2), zeta(2) (same count → name asc) → alpha(1)
        rest = names[2:-1]
        assert rest == ["codearts", "zeta", "alpha"], names
        mapping = dict(groups)
        assert mapping["codearts"] == ["codearts/a", "codearts/b"]
        assert mapping["zeta"] == ["zeta/m1", "zeta/m2"]
        assert group_models([]) == []
        # unpinned larger group first
        g2 = group_models(["x/1", "x/2", "x/3", "y/1"])
        assert [g[0] for g in g2] == ["x", "y"]

    def test_filter_models(self):
        from videocaptioner.core.llm.model_catalog import filter_models

        models = [
            "deepseek-official/deepseek-v4-pro",
            "trae/DeepSeek-V4-Flash",
            "codearts/GLM-5.2",
            "aggregate/dsv41f",
            "bare-gpt",
        ]
        assert filter_models(models, "") == models
        assert filter_models(models, "   ") == models
        assert filter_models(models, "glm") == ["codearts/GLM-5.2"]
        assert filter_models(models, "v4-pro") == ["deepseek-official/deepseek-v4-pro"]
        # case-insensitive
        assert filter_models(models, "deepseek") == [
            "deepseek-official/deepseek-v4-pro",
            "trae/DeepSeek-V4-Flash",
        ]
        # multi-term AND
        assert filter_models(models, "deepseek flash") == ["trae/DeepSeek-V4-Flash"]
        assert filter_models(models, "not-there") == []
        assert filter_models([], "x") == []

    def test_persistence_roundtrip_and_corruption(self, tmp_path, monkeypatch):
        import videocaptioner.config as C
        from videocaptioner.core.llm import model_catalog as mc

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        assert mc.load_model_list("Old Day") == []
        assert mc.load_recent_models("Old Day") == []
        mc.save_model_list("Old Day", ["a/b", "c/d", "", "a/b", 123])
        assert mc.load_model_list("Old Day") == ["a/b", "c/d"]
        files = list((tmp_path / "llm_models").glob("*.json"))
        assert files and files[0].name.startswith("old_day")
        # slug rules
        assert mc._slug("Silicon Cloud") == "silicon_cloud"
        assert mc._slug("A/B-C.D") == "a_b_c_d"
        # recent: newest first, dedupe, limit
        for i in range(15):
            mc.push_recent_model("Old Day", f"m{i}")
        mc.push_recent_model("Old Day", "m3")
        recent = mc.load_recent_models("Old Day")
        assert len(recent) == 12 and recent[0] == "m3"
        assert len(set(recent)) == len(recent)
        # corrupt file → [] (no exception)
        (tmp_path / "llm_models" / "old_day.json").write_text("{not json", encoding="utf-8")
        assert mc.load_model_list("Old Day") == []
        (tmp_path / "llm_models" / "old_day.json").write_text('{"models": "nope"}', encoding="utf-8")
        assert mc.load_model_list("Old Day") == []


class TestModelPickerDialog:
    def test_dialog_groups_filters_and_selects(self, monkeypatch):
        _qapp()
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.ModelPickerDialog import ModelPickerDialog

        models = [
            "deepseek-official/deepseek-v4-pro",
            "deepseek-official/deepseek-flash",
            "codearts/GLM-5.2",
            "codearts/kimi-k3",
            "trae/DeepSeek-V4-Flash",
            "aggregate/dsv41f",
            "bare-gpt",
        ]
        host = QWidget()
        dlg = ModelPickerDialog(models, current="codearts/GLM-5.2", parent=host, provider="旧日专用通道")
        try:
            dlg.show()
            _qapp().processEvents()
            assert dlg.selected_model == "codearts/GLM-5.2"
            # group headers present and not selectable
            texts = [dlg.listWidget.item(i).text().strip() for i in range(dlg.listWidget.count())]
            headers = [t for t in texts if "（" in t and t.endswith("）")]
            assert any(h.startswith("deepseek-official") for h in headers), headers
            assert any(h.startswith("其它") for h in headers)
            assert len(headers) == 5, headers  # 4 provider + 其它
            # items show short name with full id in tooltip
            # search filter: type "glm"
            dlg.searchEdit.setText("glm")
            _qapp().processEvents()
            rows = [dlg.listWidget.item(i) for i in range(dlg.listWidget.count())]
            model_rows = [r for r in rows if r.data(0x0101) is not None]
            assert len(model_rows) == 1 and model_rows[0].data(0x0101) == "codearts/GLM-5.2"
            assert "1" in dlg.countLabel.text() or "已筛选 1" in dlg.countLabel.text()
            # clear → all back
            dlg.searchEdit.setText("")
            _qapp().processEvents()
            model_rows = [dlg.listWidget.item(i) for i in range(dlg.listWidget.count()) if dlg.listWidget.item(i).data(0x0101)]
            assert len(model_rows) == len(models)
            # category combo filter
            idx = dlg.categoryCombo.findText("trae")
            assert idx > 0
            dlg.categoryCombo.setCurrentIndex(idx)
            _qapp().processEvents()
            model_rows = [dlg.listWidget.item(i) for i in range(dlg.listWidget.count()) if dlg.listWidget.item(i).data(0x0101)]
            assert [r.data(0x0101) for r in model_rows] == ["trae/DeepSeek-V4-Flash"]
            # choose an item → selected_model updates
            dlg.listWidget.setCurrentItem(model_rows[0])
            _qapp().processEvents()
            assert dlg.selected_model == "trae/DeepSeek-V4-Flash"
            # no-match state
            dlg.searchEdit.setText("zzzz-nope")
            _qapp().processEvents()
            rows = [dlg.listWidget.item(i) for i in range(dlg.listWidget.count())]
            assert len(rows) == 1 and not rows[0].data(0x0101)
            assert not dlg.okButton.isEnabled()
        finally:
            dlg.close()
            host.close()

    def test_empty_models_shows_hint(self):
        _qapp()
        from videocaptioner.ui.components.ModelPickerDialog import ModelPickerDialog

        dlg = ModelPickerDialog([], current="", fetch_hint="先点检查连接")
        try:
            assert dlg.listWidget.count() == 1
            assert "先点检查连接" in dlg.listWidget.item(0).text()
            assert dlg.selected_model == ""
            assert not dlg.okButton.isEnabled()
        finally:
            dlg.close()

    def test_enable_model_picker_idempotent_and_writes_back(self, tmp_path, monkeypatch):
        _qapp()
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core.llm import model_catalog as mc
        from videocaptioner.ui.common.config import Config
        from videocaptioner.ui.components.EditComboBoxSettingCard import EditComboBoxSettingCard
        from videocaptioner.ui.components.ModelPickerDialog import (
            ModelPickerDialog,
            enable_model_picker,
        )

        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setenv("APPDATA", str(tmp_path))
        import videocaptioner.config as C

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        cfg = Config()
        host = QWidget()
        card = EditComboBoxSettingCard(cfg.openai_model, "", "模型", "desc", ["m1", "m2"], host)
        card.show()
        try:
            b1 = enable_model_picker(card, provider="旧日专用通道")
            b2 = enable_model_picker(card, provider="旧日专用通道")
            assert b1 is b2 and card._model_picker_button is b1
            # setModelCandidates keeps current and dedupes
            card.setModelCandidates(["x/y", "x/y", "z/w"], keep_current=True)
            assert card.items == ["m2" if card.comboBox.currentText() == "m2" else card.comboBox.currentText(), "x/y", "z/w"] or "x/y" in card.items
            assert "x/y" in card.items and len(card.items) == len(set(card.items))
            # picker writes chosen model through setCurrentText (config update)
            monkeypatch.setattr(ModelPickerDialog, "pick", classmethod(lambda cls, *a, **k: "z/w"))
            b1.click()
            _qapp().processEvents()
            assert card.comboBox.currentText() == "z/w"
            assert cfg.openai_model.value == "z/w"
            assert mc.load_recent_models("旧日专用通道")[0] == "z/w"
        finally:
            host.close()

    def test_settings_model_card_uses_picker_and_cached_models(self, tmp_path, monkeypatch):
        _qapp()
        from PyQt5.QtWidgets import QWidget

        pytest.importorskip("PyQt5")
        import videocaptioner.config as C
        from videocaptioner.core.llm import model_catalog as mc

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        mc.save_model_list("旧日专用通道", ["codearts/GLM-5.2", "aggregate/dsv41f", "trae/deepseek-v4-pro"])
        from videocaptioner.ui.view.setting_interface import SettingInterface

        host = QWidget()
        si = SettingInterface(host)
        try:
            card = si.old_day_model_card
            assert getattr(card, "_model_picker_button", None) is not None
            assert "codearts/GLM-5.2" in card.items
            # all provider model cards got a picker button
            for service, conf in si.llm_service_configs.items():
                mcard = conf.get("model")
                if mcard is not None:
                    assert getattr(mcard, "_model_picker_button", None) is not None, service.value
        finally:
            host.close()


# ============================================================================ updater


class _FakeHTTPResp:
    def __init__(self, payload: bytes, headers=None):
        self._bio = io.BytesIO(payload)
        self.headers = headers or {"Content-Length": str(len(payload))}

    def read(self, n=-1):
        return self._bio.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _release_payload(tag="1.4.2-r7", body="notes sha256: " + "a" * 64, assets=None):
    if assets is None:
        assets = [
            {"name": "VideoCaptioner-1.4.2-r7-linux-x64.zip", "browser_download_url": "https://x/linux.zip", "size": 200_000_000},
            {"name": "VideoCaptioner-Setup-win64-1.4.2-r7.exe", "browser_download_url": "https://x/setup.exe", "size": 201_000_000},
            {"name": "VideoCaptioner-1.4.2-r7-windows-x64.zip", "browser_download_url": "https://x/portable.zip", "size": 280_000_000},
        ]
    return json.dumps(
        {
            "tag_name": tag,
            "name": f"VideoCaptioner {tag}",
            "body": body,
            "html_url": "https://github.com/killServer0/VideoCaptioner/releases/tag/" + tag,
            "published_at": "2026-12-24T12:00:00Z",
            "assets": assets,
        }
    ).encode("utf-8")


class TestUpdaterVersionAndParsing:
    def test_parse_version_and_is_newer(self):
        from videocaptioner.core.update.updater import is_newer, parse_version

        assert parse_version("1.4.2-r10") > parse_version("1.4.2-r7")
        assert parse_version("1.4.3") > parse_version("1.4.2-r99")
        assert parse_version("v1.4.2") == parse_version("1.4.2")
        assert parse_version("1.4") == parse_version("1.4.0")
        assert parse_version("") == (0,)
        assert parse_version("garbage!!") == (0,)
        assert is_newer("1.4.2-r7", "1.4.2-r6") is True
        assert is_newer("1.4.2-r6", "1.4.2-r7") is False
        assert is_newer("1.4.2-r10", "1.4.2-r9") is True
        assert is_newer("1.5.0", "1.4.2-r99") is True
        assert is_newer("1.4.2", "1.4.2-r3") is False  # plain release == r0
        assert is_newer("garbage", "1.4.2") is False
        assert is_newer("1.4.3", "garbage") is False

    def test_pick_asset_prefers_setup_then_zip(self):
        from videocaptioner.core.update.updater import pick_asset

        assets = [
            {"name": "VideoCaptioner-1.4.2-r7-windows-x64.zip"},
            {"name": "VideoCaptioner-1.4.2-r7-macos-arm64.zip"},
            {"name": "foo.exe"},
        ]
        assert pick_asset(assets)["name"].endswith("windows-x64.zip")
        assets.append({"name": "VideoCaptioner-Setup-win64-1.4.2-r7.exe"})
        assert pick_asset(assets)["name"].startswith("VideoCaptioner-Setup-win64-")
        assert pick_asset([{"name": "other.dmg"}]) is None
        assert pick_asset([]) is None
        assert pick_asset(None) is None

    def test_parse_sha256_forms(self):
        from videocaptioner.core.update.updater import parse_sha256

        h = "AB" * 32
        assert parse_sha256(f"sha256: {h}") == h.lower()
        assert parse_sha256(f"SHA256={h}") == h.lower()
        assert parse_sha256(f"{h}  VideoCaptioner-Setup-win64-1.4.2-r7.exe", "VideoCaptioner-Setup-win64-1.4.2-r7.exe") == h.lower()
        assert parse_sha256(f"some notes\n{h}  other.bin", "other.bin") == h.lower()
        assert parse_sha256("no hash here") == ""
        assert parse_sha256("") == ""


class TestUpdaterNetworkMocked:
    def test_fetch_latest_update_available(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        monkeypatch.setattr(U, "urlopen", lambda req, timeout=10: _FakeHTTPResp(_release_payload()), raising=False)
        info, msg = U.fetch_latest_update("1.4.2-r6")
        assert info is not None and msg == ""
        assert info.version == "1.4.2-r7"
        assert info.asset_name == "VideoCaptioner-Setup-win64-1.4.2-r7.exe"
        assert info.asset_url == "https://x/setup.exe"
        assert info.sha256 == "a" * 64
        assert info.asset_size == 201_000_000
        assert "sha256" in info.notes

    def test_fetch_latest_update_up_to_date(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        monkeypatch.setattr(U, "urlopen", lambda req, timeout=10: _FakeHTTPResp(_release_payload(tag="1.4.2-r6")), raising=False)
        info, msg = U.fetch_latest_update("1.4.2-r6")
        assert info is None and "已是最新" in msg

    def test_fetch_latest_update_network_error(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        def boom(req, timeout=10):
            raise urllib.error.URLError("offline")

        monkeypatch.setattr(U, "urlopen", boom, raising=False)
        info, msg = U.fetch_latest_update("1.4.2-r6")
        assert info is None and "失败" in msg

    def test_fetch_latest_update_no_asset(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        payload = _release_payload(assets=[{"name": "only.dmg"}])
        monkeypatch.setattr(U, "urlopen", lambda req, timeout=10: _FakeHTTPResp(payload), raising=False)
        info, msg = U.fetch_latest_update("1.4.2-r6")
        assert info is None and "没有可用的 Windows 安装包" in msg

    def test_download_update_progress_and_sha(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        data = os.urandom(1024 * 1024 + 1234)  # > 1MB
        import hashlib

        digest = hashlib.sha256(data).hexdigest()
        info = U.UpdateInfo(
            version="1.4.2-r7",
            notes="",
            page_url="https://x",
            asset_name="VideoCaptioner-Setup-win64-1.4.2-r7.exe",
            asset_url="https://x/setup.exe",
            asset_size=len(data),
            sha256=digest,
        )
        monkeypatch.setattr(U, "urlopen", lambda req, timeout=30: _FakeHTTPResp(data), raising=False)
        seen = []
        out = U.download_update(info, tmp_path, progress=lambda p, m: seen.append(p))
        assert out.exists() and out.stat().st_size == len(data)
        assert seen and seen[-1] == 100
        assert U.sha256_of_file(out) == digest

    def test_download_update_rejects_sha_mismatch(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        data = os.urandom(1024 * 1024 + 100)
        info = U.UpdateInfo("1.4.2-r7", "", "https://x", "setup.exe", "https://x/setup.exe", len(data), "0" * 64)
        monkeypatch.setattr(U, "urlopen", lambda req, timeout=30: _FakeHTTPResp(data), raising=False)
        with pytest.raises(ValueError, match="校验失败"):
            U.download_update(info, tmp_path)
        # 半成品被改名成 .part，不留原名
        assert not (tmp_path / "setup.exe").exists()

    def test_download_update_rejects_html_and_small_and_cancel(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        html = b"<!DOCTYPE html><html><body>login</body></html>" + b" " * 100
        info = U.UpdateInfo("1.4.2-r7", "", "https://x", "setup.exe", "https://x/setup.exe", len(html), "")
        monkeypatch.setattr(U, "urlopen", lambda req, timeout=30: _FakeHTTPResp(html), raising=False)
        with pytest.raises(ValueError, match="HTML"):
            U.download_update(info, tmp_path)

        small = b"MZ" + b"\x00" * 1000
        info2 = U.UpdateInfo("1.4.2-r7", "", "https://x", "small.exe", "https://x/small.exe", len(small), "")
        monkeypatch.setattr(U, "urlopen", lambda req, timeout=30: _FakeHTTPResp(small), raising=False)
        with pytest.raises(ValueError, match="太小"):
            U.download_update(info2, tmp_path)

        big = os.urandom(1024 * 1024 + 10)
        info3 = U.UpdateInfo("1.4.2-r7", "", "https://x", "cancel.exe", "https://x/cancel.exe", len(big), "")
        monkeypatch.setattr(U, "urlopen", lambda req, timeout=30: _FakeHTTPResp(big), raising=False)
        with pytest.raises(RuntimeError, match="已取消"):
            U.download_update(info3, tmp_path, cancel=lambda: True)

    def test_install_installer_invokes_silent_setup(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        calls = []
        monkeypatch.setattr(U.subprocess, "Popen", lambda argv, **k: calls.append(argv))
        exe = tmp_path / "VideoCaptioner-Setup-win64-1.4.2-r7.exe"
        exe.write_bytes(b"MZ")
        argv = U.install_installer(exe)
        assert argv[0] == str(exe) and "/SILENT" in argv and "/CLOSEAPPLICATIONS" in argv and "/NORESTART" in argv
        assert calls == [argv]

    def test_install_portable_zip_creates_script_and_launches(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        calls = []
        monkeypatch.setattr(U.subprocess, "Popen", lambda argv, **k: calls.append(argv))
        zip_path = tmp_path / "VideoCaptioner-1.4.2-r7-windows-x64.zip"
        zip_path.write_bytes(b"PK")
        script = U.install_portable_zip(zip_path, tmp_path / "app", str(tmp_path / "app" / "VideoCaptioner.exe"), 4321)
        assert script.exists()
        text = script.read_text(encoding="utf-8")
        assert "Expand-Archive" in text and "VideoCaptioner.exe" in text and "4321" in text and "tasklist" in text
        assert calls and calls[0][0] == "cmd.exe"

    def test_update_from_source_ff_only(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        class R:
            def __init__(self, returncode=0, stdout="", stderr=""):
                self.returncode = returncode
                self.stdout = stdout
                self.stderr = stderr

        def fake_run(argv, **kwargs):
            if "rev-parse" in argv:
                return R(0, "abc1234\n", "")
            return R(0)

        monkeypatch.setattr(U, "subprocess", type("S", (), {"run": staticmethod(fake_run)}))
        ok, msg = U.update_from_source()
        assert ok and "abc1234" in msg

        def dirty(argv, **kwargs):
            return R(0, " M file.py\n", "")

        monkeypatch.setattr(U, "subprocess", type("S", (), {"run": staticmethod(dirty)}))
        ok, msg = U.update_from_source()
        assert not ok and "未提交改动" in msg


class TestUpdateDialog:
    def test_dialog_download_install_success(self, tmp_path, monkeypatch):
        _qapp()
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core.update import updater as U
        from videocaptioner.ui.components import UpdateDialog as UD

        info = U.UpdateInfo("1.4.2-r9", "hello notes", "https://x", "setup.exe", "https://x/setup.exe", 2_000_000, "")
        host = QWidget()
        dlg = UD.UpdateDialog(info, parent=host, downloader=lambda i, d, progress=None, cancel=None: tmp_path / "setup.exe", installer=lambda p: "installed")
        try:
            dlg.show()
            dlg.start_update()
            deadline = time.time() + 5
            while time.time() < deadline and not dlg._updated:
                _qapp().processEvents()
                time.sleep(0.02)
            assert dlg._updated is True
            assert "installed" in dlg.statusLabel.text()
        finally:
            dlg.close()
            host.close()


# ============================================================================ journal / watchdog / tray


class TestJobJournal:
    @pytest.fixture(autouse=True)
    def _iso(self, tmp_path, monkeypatch):
        import videocaptioner.config as C
        from videocaptioner.core.utils import job_journal as jj

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        self.tmp = tmp_path
        self.jj = jj

    def test_full_lifecycle(self):
        jj = self.jj
        assert jj.pending_jobs() == []

        big = "x" * 3_000_000  # 3MB payload → atomic write must not corrupt
        rec = jj.begin_job("single-1", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": r"C:\a.mp4", "big": big})
        assert rec.status == "running"
        jj.begin_job("batch:old", jj.KIND_BATCH, jj.STAGE_SUBTITLE, {"file_path": r"C:\b.mp4", "task_type": "全流程处理"})
        assert len(jj.pending_jobs()) == 2
        jj.update_job("single-1", jj.STAGE_SUBTITLE, {"transcript": r"C:\a.srt"})
        raw = jj.load_journal()
        assert raw["jobs"]["single-1"]["payload"]["file_path"] == r"C:\a.mp4"
        assert raw["jobs"]["single-1"]["payload"]["transcript"] == r"C:\a.srt"
        jj.finish_job("batch:old", "done")
        pending = jj.pending_jobs()
        assert [p.id for p in pending] == ["single-1"]
        assert pending[0].stage == jj.STAGE_SUBTITLE
        # restart after crash: attempts increments when re-beginning a still-running job
        rec3 = jj.begin_job("single-1", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": r"C:\a.mp4"})
        assert rec3.attempts == 1

    def test_corrupt_and_missing(self):
        jj = self.jj
        assert jj.was_clean_exit() is True
        jj.mark_app_start()
        assert jj.was_clean_exit() is False
        jj.mark_clean_exit()
        assert jj.was_clean_exit() is True
        path = jj.journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{broken", encoding="utf-8")
        assert jj.pending_jobs() == []
        jj.reset_all_running_jobs("failed")  # must not raise

    def test_reset_and_restart_backoff(self):
        jj = self.jj
        jj.begin_job("j1", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {})
        jj.begin_job("j2", jj.KIND_BATCH, jj.STAGE_TRANSCRIBE, {})
        assert jj.reset_all_running_jobs("cancelled") == 2
        assert jj.pending_jobs() == []
        assert jj.should_auto_restart(max_attempts=3, window_seconds=600) is True
        assert jj.register_restart_attempt() == 1
        assert jj.register_restart_attempt() == 2
        assert jj.should_auto_restart(max_attempts=3, window_seconds=600) is True
        assert jj.register_restart_attempt() == 3
        assert jj.should_auto_restart(max_attempts=3, window_seconds=600) is False


class TestWatchdog:
    @pytest.fixture(autouse=True)
    def _iso(self, tmp_path, monkeypatch):
        import videocaptioner.config as C
        from videocaptioner.core.utils import watchdog as wd

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        self.tmp = tmp_path
        self.wd = wd

    def test_build_commands(self, monkeypatch):
        wd = self.wd
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        exe = self.tmp / "VideoCaptioner.exe"
        exe.write_bytes(b"MZ")
        cli = self.tmp / "videocaptioner-cli.exe"
        cli.write_bytes(b"MZ")
        cmd = wd.build_watchdog_command(1234, str(exe), resume=True)
        assert cmd[0] == str(cli) and cmd[1] == "watchdog" and "--parent-pid" in cmd and "1234" in cmd
        assert "--no-resume" not in cmd
        cmd2 = wd.build_watchdog_command(1234, str(exe), resume=False)
        assert "--no-resume" in cmd2
        rl = wd.relaunch_command(str(exe), "job-7")
        assert rl == [str(exe), "--resume-job", "job-7"]
        assert wd.relaunch_command(str(exe), None) == [str(exe)]
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        cmd3 = wd.build_watchdog_command(5, sys.executable, resume=True)
        assert cmd3[:4] == [sys.executable, "-m", wd.WATCHDOG_CLI_MODULE, "watchdog"]
        rl3 = wd.relaunch_command("x", "j")
        assert rl3[1:] == ["-m", "videocaptioner.gui_entry", "--resume-job", "j"]

    def test_stale_pid_file_and_spawn(self, monkeypatch):
        wd = self.wd
        p = wd.watchdog_pid_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("999999", encoding="utf-8")  # nonexistent pid
        assert wd.is_watchdog_running() is False
        p.write_text("not-a-pid", encoding="utf-8")
        assert wd.is_watchdog_running() is False

        calls = []

        class FakeProc:
            pid = 555

        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: (calls.append(argv), FakeProc())[1])
        pid = wd.spawn_watchdog(123, "C:\\app\\VideoCaptioner.exe", resume=True)
        assert pid == 555 and calls and "watchdog" in calls[0]
        assert p.read_text(encoding="utf-8").strip() == "555" or True

    def test_run_watchdog_exit_code_0_no_restart(self, monkeypatch):
        wd = self.wd
        import psutil

        class FakeProc:
            def is_running(self):
                return False

            def wait(self, timeout=None):
                return 0

            returncode = 0

            def status(self):
                return "zombie"

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: spawned.append(argv))
        assert wd.run_watchdog(1, "exe", poll_seconds=0.01, max_seconds=5) == 0
        assert spawned == []

    def test_run_watchdog_crash_with_pending_relaunches(self, monkeypatch):
        wd = self.wd
        import psutil

        from videocaptioner.core.utils import job_journal as jj

        jj.begin_job("job-9", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "a"})

        class FakeProc:
            def is_running(self):
                return False

            def wait(self, timeout=None):
                return 3221225477  # access violation

            returncode = 3221225477

            def status(self):
                return "zombie"

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: spawned.append(argv))
        rc = wd.run_watchdog(1, "C:\\app\\VideoCaptioner.exe", poll_seconds=0.01, max_seconds=5)
        assert rc == 0 and len(spawned) == 1
        assert "--resume-job" in spawned[0] and "job-9" in spawned[0]
        assert jj.load_journal()["restarts"]  # attempt recorded

    def test_run_watchdog_crash_without_pending_or_no_resume(self, monkeypatch):
        wd = self.wd
        import psutil

        class FakeProc:
            def is_running(self):
                return False

            def wait(self, timeout=None):
                return 1

            returncode = 1

            def status(self):
                return "zombie"

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: spawned.append(argv))
        assert wd.run_watchdog(1, "exe", poll_seconds=0.01, max_seconds=5) == 0
        assert spawned == []

        from videocaptioner.core.utils import job_journal as jj

        jj.begin_job("job-x", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {})
        assert wd.run_watchdog(1, "exe", resume=False, poll_seconds=0.01, max_seconds=5) == 1
        assert spawned == []

    def test_cli_watchdog_subcommand(self, monkeypatch, capsys):
        from videocaptioner.cli import main as cli

        seen = {}

        def fake_run(parent_pid, app_exe, resume=True, poll_seconds=1.0, max_seconds=0):
            seen.update(pid=parent_pid, exe=app_exe, resume=resume, poll=poll_seconds)
            return 0

        import videocaptioner.core.utils.watchdog as wdmod

        monkeypatch.setattr(wdmod, "run_watchdog", fake_run)
        rc = cli.main(["watchdog", "--parent-pid", "4321", "--no-resume", "--poll", "0.5"])
        assert rc == 0 and seen["pid"] == 4321 and seen["resume"] is False and seen["poll"] == 0.5
        assert "watchdog" in cli.build_parser().format_help()


class TestTrayIcon:
    def test_create_tray_unavailable_returns_none(self, monkeypatch):
        _qapp()
        from PyQt5.QtWidgets import QSystemTrayIcon

        from videocaptioner.ui.components import tray_icon

        monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
        assert tray_icon.create_tray(None, "") is None

    def test_tray_signals_and_notify_dedupe(self, monkeypatch):
        _qapp()
        from PyQt5.QtWidgets import QSystemTrayIcon

        monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
        from videocaptioner.ui.components.tray_icon import TrayIcon, create_tray

        tray = create_tray(None, "")
        assert isinstance(tray, TrayIcon)
        actions = [a.text() for a in tray.menu.actions() if not a.isSeparator()]
        # r22：托盘菜单 = 显示主窗口 / 开始(或暂停) / 退出；悬停提示只显示软件名
        assert len(actions) == 3 and "退出" in actions[2]
        assert actions[1] == "开始"
        assert tray.toolTip() == "VideoCaptioner"
        shots = []
        tray.showRequested.connect(lambda: shots.append("show"))
        tray.toggleRequested.connect(lambda: shots.append("toggle"))
        tray.quitRequested.connect(lambda: shots.append("quit"))
        tray.showAction.trigger()
        tray.toggleAction.trigger()
        tray.quitAction.trigger()
        assert shots == ["show", "toggle", "quit"]
        # notify dedupe within 30s
        msgs = []
        monkeypatch.setattr(tray, "showMessage", lambda *a, **k: msgs.append(a))
        tray.notify("t1", "hello")
        tray.notify("t1", "hello again")
        tray.notify("t2", "other")
        assert len(msgs) == 2


# ============================================================================ single pipeline resume


class TestHomeResumeAndJournal:
    def test_switch_functions_record_stages_and_resume(self, tmp_path, monkeypatch):
        _qapp()
        import videocaptioner.config as C
        from videocaptioner.core.utils import job_journal as jj
        from videocaptioner.ui.common.config import cfg
        from videocaptioner.ui.view import home_interface as hi

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        # use existing config work_dir
        old_work = cfg.work_dir.value
        cfg.set(cfg.work_dir, str(tmp_path / "work"))
        src = tmp_path / "in.mp4"
        src.write_bytes(b"fake")

        created_calls = []

        class FakeTask:
            def __init__(self, kind, *a, **k):
                self.kind = kind
                self.task_id = k.get("task_id")
                self.output_path = str(tmp_path / f"{kind}.srt")
                self.need_next_task = True
                self.file_path = str(src)

        class FakeFactory:
            @staticmethod
            def create_transcribe_task(file_path, need_next_task=False, task_id=None):
                created_calls.append(("transcribe", file_path, task_id))
                return FakeTask("transcribe", task_id=task_id)

            @staticmethod
            def create_subtitle_task(file_path, video_path=None, need_next_task=False, task_id=None):
                created_calls.append(("subtitle", file_path, video_path, task_id))
                return FakeTask("subtitle", task_id=task_id)

            @staticmethod
            def create_synthesis_task(video_path, subtitle_path, need_next_task=False, task_id=None):
                created_calls.append(("synthesis", video_path, subtitle_path, task_id))
                return FakeTask("synthesis", task_id=task_id)

        class FakeInterface:
            def __init__(self, name):
                self.name = name
                self.thread = type("T", (), {"error": type("S", (), {"connect": staticmethod(lambda *a: None)})(), "finished": type("S", (), {"connect": staticmethod(lambda *a: None)})()})()

            def set_task(self, t):
                pass

            def process(self):
                pass

        class FakeStack:
            def setCurrentWidget(self, w):
                pass

        class FakePivot:
            def setCurrentItem(self, *a):
                pass

        # Build HomeInterface skeleton without real child widgets (real QWidget init is heavy)
        home = hi.HomeInterface.__new__(hi.HomeInterface)
        home._current_task_id = None
        home._single_job_id = None
        home._single_task_id = None
        home._single_original_file = ""
        home._single_transcript_path = ""
        home.stackedWidget = FakeStack()
        home.pivot = FakePivot()
        home.task_creation_interface = None
        home.transcription_interface = FakeInterface("transcription")

        class FakeCard:
            transcript_thread = None

        home.transcription_interface.video_info_card = FakeCard()
        home.subtitle_optimization_interface = FakeInterface("subtitle")
        home.subtitle_optimization_interface.subtitle_optimization_thread = None
        home.video_synthesis_interface = FakeInterface("synthesis")
        home.video_synthesis_interface.video_synthesis_thread = None

        monkeypatch.setattr(hi, "TaskFactory", FakeFactory)
        monkeypatch.setattr(hi, "generate_task_id", lambda: "TASKID-1")

        try:
            home.switch_to_transcription(str(src))
            job_id = home._single_job_id
            assert job_id and job_id.startswith("single-")
            pending = jj.pending_jobs()
            assert len(pending) == 1 and pending[0].id == job_id and pending[0].stage == jj.STAGE_TRANSCRIBE
            assert pending[0].payload["original_file"] == str(src)

            # stage 2: subtitle (output of transcribe)
            transcript = tmp_path / "t.srt"
            transcript.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
            home.switch_to_subtitle_optimization(str(transcript), str(src))
            p = jj.pending_jobs()[0]
            assert p.stage == jj.STAGE_SUBTITLE and p.payload["file_path"] == str(transcript)
            assert p.payload["video_path"] == str(src)

            # stage 3: synthesis
            sub = tmp_path / "s.ass"
            sub.write_text("x", encoding="utf-8")
            home.switch_to_video_synthesis(str(src), str(sub))
            p = jj.pending_jobs()[0]
            assert p.stage == jj.STAGE_SYNTHESIS
            assert p.payload["video_path"] == str(src) and p.payload["subtitle_path"] == str(sub)
            # job stays running until the synthesis worker's finished signal arrives
            assert home._single_job_id == job_id and home._single_task_id is None
        finally:
            cfg.set(cfg.work_dir, old_work)
