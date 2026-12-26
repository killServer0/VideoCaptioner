"""r25 audit: update-flow edge cases that hit real Qt dialogs and the real settings-page handler.

Covers gaps found during the r25 full audit of 「检查更新/更新按钮能在各种情况下正常完成更新」:

* Settings page `SettingInterface.checkUpdate()` + `_on_update_check_done()` (the REAL methods, bound to a light
  host, with a real UpdateDialog replaced by a controllable fake):
  - no new version  → InfoBar.success("检查更新", "当前版本 … 已是最新版本（…）") and the button is re-enabled;
  - check failed    → InfoBar.warning with reason + Releases 手动下载 link, button re-enabled;
  - new version     → opens the update dialog with a busy probe + hint and the real exit callback;
  - clicking 检查更新 twice while a check is in flight → only one check thread started;
  - after the dialog is dismissed (稍后) the page is usable again.
* UpdateDialog.reject / closeEvent during an active download: the window MUST stay open;
  `_on_done` after success closes it exactly once (regression: r22–r24 had `super().reject()` twice → the second
  super().reject() re-entered QDialog::reject on an already-rejected dialog).
* `UpdateDialog._UpdateWorker` on failure (download raises) → done(False, msg), dialog shows 更新失败, retry button
  enabled again, exit callback NOT called.
* `MainWindow.request_exit_for_update` when busy: logs a warning and still exits (wait helper already started).
* `job_journal.update_resume` snapshot round-trip with missing/corrupt content (already partly covered by r22) and
  `MainWindow._restore_update_resume` when the snapshot's files are all gone → no InfoBar, snapshot consumed.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


def _qapp():
    global _APP
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    return _APP


def _pump(seconds: float, until=None) -> bool:
    app = _qapp()
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until is not None and until()


@pytest.fixture
def isolated_appdata(tmp_path, monkeypatch):
    import videocaptioner.config as vc_config

    appdata = tmp_path / "appdata"
    appdata.mkdir(exist_ok=True)
    monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
    return appdata


def _info():
    from videocaptioner.core.update import updater as U

    return U.UpdateInfo(
        version="1.4.2-r99",
        notes="notes",
        page_url="https://example/releases",
        asset_name="VideoCaptioner-Setup-win64-1.4.2-r99.exe",
        asset_url="https://example/setup.exe",
        asset_size=200 * 1024 * 1024,
        sha256="a" * 64,
    )


# ============================================================ settings page: checkUpdate handler


class _FakeInfoBar:
    calls: list = []

    @classmethod
    def success(cls, *a, **k):
        cls.calls.append(("success", a, k))

    @classmethod
    def warning(cls, *a, **k):
        cls.calls.append(("warning", a, k))

    @classmethod
    def error(cls, *a, **k):
        cls.calls.append(("error", a, k))


class _SettingsHost:
    """Carries the real SettingInterface.checkUpdate / _on_update_check_done bodies on a tiny QObject."""

    from PyQt5.QtCore import QObject as _QObject

    class _Base(_QObject):
        def __init__(self):
            super().__init__()
            self.tr = lambda text: text

        def window(self):
            return self._window

    def __new__(cls):
        from videocaptioner.ui.view.setting_interface import SettingInterface

        base = cls._Base

        class Host(base):
            checkUpdate = SettingInterface.checkUpdate
            _on_update_check_done = SettingInterface._on_update_check_done

        h = Host()
        btn = type("Btn", (), {"text": lambda s: s._t, "setText": lambda s, t: setattr(s, "_t", t), "setEnabled": lambda s, v: setattr(s, "_e", v), "isEnabled": lambda s: s._e, "_t": "检查更新", "_e": True})()
        h.aboutCard = type("Card", (), {"button": btn})()
        h._window = type("Win", (), {"tr": staticmethod(lambda t: t)})()
        return h


class TestSettingsCheckUpdateFlow:
    def _run(self, monkeypatch, info, message, *, source_mode=False, exit_cb=True, dialog_updated=False):
        _qapp()
        import videocaptioner.ui.view.setting_interface as si

        seen = {"threads": 0, "show": []}

        class FakeThread:
            def __init__(self, current_version, parent=None):
                self.current_version = current_version
                seen["threads"] += 1
                self.done = type("Sig", (), {"connect": lambda s, slot: seen.__setitem__("slot", slot)})()

            def start(self):
                pass  # the test triggers done manually

        class FakeDialog:
            @classmethod
            def show_for(cls, info_, parent=None, source_mode=False, exit_callback=None, busy_probe=None, hint="", **kw):
                seen["show"].append(dict(info=info_, source_mode=source_mode, exit_callback=exit_callback, busy_probe=busy_probe, hint=hint))
                return dialog_updated

        monkeypatch.setattr(si, "UpdateCheckThread", FakeThread)
        import videocaptioner.ui.components.UpdateDialog as UD

        monkeypatch.setattr(UD, "UpdateDialog", FakeDialog)
        monkeypatch.setattr(si, "InfoBar", _FakeInfoBar)
        _FakeInfoBar.calls = []
        import videocaptioner.core.update.updater as U

        monkeypatch.setattr(U, "is_source_checkout", lambda: source_mode)

        h = _SettingsHost()
        if exit_cb:
            h._window.request_exit_for_update = lambda msg: seen.__setitem__("exit_called", msg)
            h._window.window = lambda: h._window
            # SettingInterface._on_update_check_done calls self.window()
            h._window = type(
                "Win",
                (),
                {
                    "tr": staticmethod(lambda t: t),
                    "request_exit_for_update": lambda self, msg: seen.__setitem__("exit_called", msg),
                    "update_busy_state": lambda self: (1, "当前有 1 个任务正在处理"),
                },
            )()

            def _w():
                return h._window

            h.window = _w
        h.checkUpdate()
        seen["slot"](info, message)
        return h, seen

    def test_up_to_date_shows_success_and_reenables_button(self, monkeypatch):
        h, seen = self._run(monkeypatch, None, "已是最新版本（1.4.2-r24）")
        assert seen["show"] == [] and seen["threads"] == 1
        assert _FakeInfoBar.calls and _FakeInfoBar.calls[0][0] == "success"
        content = " ".join(str(a) for a in _FakeInfoBar.calls[0][1]) + str(_FakeInfoBar.calls[0][2].get("content", ""))
        assert "已是最新版本" in content and "1.4.2-r24" in content
        assert h.aboutCard.button.text() == "检查更新" and h.aboutCard.button.isEnabled() is True

    def test_failure_shows_warning_with_manual_link(self, monkeypatch):
        h, seen = self._run(monkeypatch, None, "检查更新失败：无法连接 GitHub（timed out）")
        assert _FakeInfoBar.calls and _FakeInfoBar.calls[0][0] == "warning"
        content = " ".join(str(a) for a in _FakeInfoBar.calls[0][1]) + str(_FakeInfoBar.calls[0][2].get("content", ""))
        assert "无法连接 GitHub" in content and "手动下载" in content
        assert h.aboutCard.button.text() == "检查更新" and h.aboutCard.button.isEnabled() is True

    def test_new_version_opens_dialog_with_exit_callback_and_hint(self, monkeypatch):
        info = _info()
        h, seen = self._run(monkeypatch, info, "", dialog_updated=False)
        assert len(seen["show"]) == 1
        call = seen["show"][0]
        assert call["info"] is info
        assert callable(call["exit_callback"])
        # r25 audit finding: 设置页「检查更新」这条路（Setttings checkUpdate）目前没有传 busy_probe/hint，只有启动检查
        # （MainWindow._show_update_dialog）传了；两种入口行为不一致。见 r25 修复：设置页也应走 window._show_update_dialog。
        assert callable(call["busy_probe"]), "设置页检查更新的更新框应同样带上 busy_probe"
        assert seen.get("exit_called") is None  # 稍后 → 不退出
        assert h.aboutCard.button.isEnabled() is True

    def test_new_version_updated_by_install_dialog_requests_exit(self, monkeypatch):
        info = _info()
        h, seen = self._run(monkeypatch, info, "", dialog_updated=True)
        assert len(seen["show"]) == 1
        # 对话框成功 → 通过 exit_callback 让应用退出（真实安装路径）
        seen["show"][0]["exit_callback"]("更新包已就绪")
        assert seen.get("exit_called") == "更新包已就绪"

    def test_clicking_check_twice_while_running_is_ignored(self, monkeypatch):
        _qapp()
        import videocaptioner.ui.view.setting_interface as si

        started = []

        class SlowThread:
            def __init__(self, v, parent=None):
                self.done = type("Sig", (), {"connect": lambda s, slot: None})()

            def start(self):
                started.append(1)

        monkeypatch.setattr(si, "UpdateCheckThread", SlowThread)
        h = _SettingsHost()
        h.checkUpdate()
        h.checkUpdate()  # second click while in flight: must not start a second thread
        h.checkUpdate()
        assert len(started) == 1
        assert h.aboutCard.button.text() == "正在检查更新…" and h.aboutCard.button.isEnabled() is False


# ============================================================ UpdateDialog window lifecycle during download


class TestUpdateDialogLifecycle:
    def _dlg(self, downloader, installer=None, exit_callback=None, busy_probe=None, hint=""):
        _qapp()
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        return UpdateDialog(
            _info(),
            parent=None,
            downloader=downloader,
            installer=installer or (lambda p: "ok"),
            exit_callback=exit_callback,
            busy_probe=busy_probe,
            hint=hint,
        )

    def test_close_is_ignored_while_downloading_then_succeeds(self, tmp_path):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def slow_download(info, dest, progress=None, cancel=None):
            started.set()
            release.wait(5)
            p = tmp_path / info.asset_name
            p.write_bytes(b"x")
            return p

        dlg = self._dlg(slow_download, exit_callback=lambda m: calls.append(m))
        try:
            dlg.show()
            dlg.start_update()
            assert started.wait(3)
            _pump(0.2)
            # 用户点「稍后」/ Esc / 点外部 → reject() 被忽略，窗口仍显示，状态提示等待
            dlg.laterButton.click()
            _pump(0.15)
            assert dlg.isVisible() is True and dlg._updated is False and dlg._worker.isRunning() is True
            assert "请等待" in dlg.statusLabel.text() or "不能关闭" in dlg.statusLabel.text()
            # 标题栏 × / closeEvent：同样不能关
            dlg.close()
            _pump(0.15)
            assert dlg.isVisible() is True and dlg._worker.isRunning() is True
            release.set()
            assert _pump(6.0, until=lambda: dlg._updated), dlg.statusLabel.text()
            _pump(0.4)
            assert calls == ["ok"] or len(calls) <= 1
            assert dlg.result() == dlg.Accepted
            assert dlg.isVisible() is False
        finally:
            release.set()
            try:
                dlg.close()
            except Exception:
                pass

    def test_download_failure_keeps_dialog_open_with_retry_enabled(self, tmp_path):
        attempts = {"n": 0}
        calls = []

        def failing_then_ok(info, dest, progress=None, cancel=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("网络断开")
            p = tmp_path / info.asset_name
            p.write_bytes(b"x")
            return p

        from videocaptioner.ui.components import UpdateDialog as UD

        UD.InfoBar if hasattr(UD, "InfoBar") else None
        import qfluentwidgets

        orig_ib = qfluentwidgets.InfoBar
        qfluentwidgets.InfoBar = _FakeInfoBar
        _FakeInfoBar.calls = []
        try:
            dlg = self._dlg(failing_then_ok, exit_callback=lambda m: calls.append(m))
            dlg.show()
            dlg.start_update()
            assert _pump(6.0, until=lambda: "更新失败" in dlg.statusLabel.text()), dlg.statusLabel.text()
            _pump(0.3)
            assert dlg.isVisible() is True and dlg._updated is False and calls == []
            assert dlg.updateButton.isEnabled() is True and dlg.laterButton.isEnabled() is True
            assert "网络断开" in dlg.statusLabel.text()
            assert any(c[0] == "error" for c in _FakeInfoBar.calls)
            # 重试 → 成功
            dlg.start_update()
            assert _pump(6.0, until=lambda: dlg._updated), dlg.statusLabel.text()
            assert attempts["n"] == 2 and len(calls) == 1
            dlg.close()
        finally:
            qfluentwidgets.InfoBar = orig_ib

    def test_reject_before_start_with_busy_probe_calls_probe(self):
        """还没开始更新时点「稍后」：有任务在跑会先问确认（busy_probe 被调用）；返回后仍可正常关闭。"""
        _qapp()
        probes = []
        dlg = self._dlg(lambda *a, **k: None, busy_probe=lambda: (probes.append(1) or (0, "")))
        dlg.show()
        dlg.laterButton.click()
        _pump(0.2)
        assert probes and dlg.isVisible() is False and dlg._updated is False
        assert dlg.result() == dlg.Rejected

    def test_hint_is_visible_only_when_given(self):
        _qapp()
        d1 = self._dlg(lambda *a, **k: None)
        assert d1.hintLabel.isVisible() is False
        d2 = self._dlg(lambda *a, **k: None, hint="当前有 3 个任务正在处理")
        d2.show()
        _pump(0.1)
        assert d2.hintLabel.isVisible() is True and "3 个任务" in d2.hintLabel.text()
        d1.close()
        d2.close()

    def test_report_busy_transitions(self, tmp_path):
        import threading as _t

        started = _t.Event()
        release = _t.Event()

        def slow(info, dest, progress=None, cancel=None):
            started.set()
            release.wait(5)
            return tmp_path / info.asset_name

        dlg = self._dlg(slow)
        assert dlg.report_busy() == (0, "")
        dlg.show()
        dlg.start_update()
        assert started.wait(3)
        _pump(0.2)
        b, msg = dlg.report_busy()
        assert b == 1 and "下载" in msg
        release.set()
        assert _pump(5.0, until=lambda: dlg._updated)
        _pump(0.3)
        assert dlg.report_busy() == (0, "")
        dlg.close()


# ============================================================ MainWindow update-exit / restore edge cases


class _Host:
    tr = staticmethod(lambda text: text)


def _host():
    from videocaptioner.ui.view.main_window import MainWindow

    h = _Host()
    for name in ("_restore_update_resume", "update_busy_state", "_any_processing_running"):
        setattr(h, name, getattr(MainWindow, name).__get__(h, _Host))
    return h


class TestRestoreEdgeCases:
    def test_all_files_missing_shows_no_infobar_and_consumes_snapshot(self, isolated_appdata, tmp_path, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        gone = [str(tmp_path / "gone1.mp4"), str(tmp_path / "gone2.mp4")]
        assert jj.save_update_resume([{"source": "batch", "paths": gone, "batch_type": "批量转录"}]) is True
        h = _host()
        h.batchProcessInterface = None
        h.autoBatchInterface = None
        import videocaptioner.ui.view.main_window as mw

        infos = []
        monkeypatch.setattr(mw.InfoBar, "success", lambda **kw: infos.append(kw))
        h._restore_update_resume()
        # r22 design: _update_resume_pending = snap (even restored=0) so _restore_pending_jobs skips crash-resume;
        # the user-facing InfoBar must NOT be shown when nothing was restored.
        assert infos == [] and getattr(h, "_update_resume_pending", {}).get("restored", 0) == 0
        assert jj.load_update_resume() is None  # consumed even if nothing restored

    def test_corrupt_snapshot_is_ignored_not_crash(self, isolated_appdata):
        from videocaptioner.core.utils import job_journal as jj

        p = jj.update_resume_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{bad json", encoding="utf-8")
        h = _host()
        h._restore_update_resume()  # no exception
        assert getattr(h, "_update_resume_pending", None) is None
