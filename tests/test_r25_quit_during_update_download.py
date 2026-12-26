"""r25 audit: quitting (tray 退出) while UpdateDialog's download worker is still running must cancel + wait → clean exit.

Two layers:
1. UpdateDialog registers itself on the parent's trayIcon and unregisters when done;
2. TrayIcon.cancel_pending_update_download(): cancels the running worker and waits (≤8s, then terminate);
3. MainWindow.quit_from_tray() calls it before stopping tasks (method body on a light host);
4. A real subprocess test: start a real QApplication + real UpdateDialog with a slow downloader, call the hook as
   quit_from_tray does, quit → interpreter exit code 0 (before the fix: exit -1073740791 with
   'QThread: Destroyed while thread is still running').
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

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


def _pump(seconds, until=None):
    app = _qapp()
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until is not None and until()


class _Parent:
    def __init__(self):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.tray_icon import TrayIcon

        class W(QWidget):
            def __init__(self):
                super().__init__()
                self.trayIcon = TrayIcon("")

        self.widget = W()


def _info():
    from videocaptioner.core.update import updater as U

    return U.UpdateInfo(version="1.4.2-r99", notes="", page_url="", asset_name="x.exe", asset_url="https://x/x.exe", asset_size=100, sha256="")


class TestQuitCancelsUpdateDownload:
    def test_dialog_registers_and_unregisters_with_tray(self, tmp_path):
        _qapp()
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        parent = _Parent()
        tray = parent.widget.trayIcon
        assert tray._update_dialog is None
        dlg = UpdateDialog(_info(), parent=parent.widget, downloader=lambda i, d, progress=None, cancel=None: tmp_path / i.asset_name, installer=lambda p: "ok")
        assert tray._update_dialog is dlg
        dlg.show()
        dlg.start_update()
        assert _pump(5.0, until=lambda: dlg._updated)
        _pump(0.2)
        assert tray._update_dialog is None  # unregistered when done()
        dlg.close()

    def test_tray_hook_cancels_running_worker_and_waits(self, tmp_path):
        _qapp()
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        parent = _Parent()
        tray = parent.widget.trayIcon
        started = threading.Event()

        def slow(i, d, progress=None, cancel=None):
            started.set()
            for _ in range(400):
                if cancel and cancel():
                    raise RuntimeError("已取消")
                time.sleep(0.02)
            return d / i.asset_name

        dlg = UpdateDialog(_info(), parent=parent.widget, downloader=slow, installer=lambda p: "ok")
        dlg.show()
        dlg.start_update()
        assert started.wait(3)
        _pump(0.15)
        worker = dlg._worker
        assert worker.isRunning() is True
        t0 = time.time()
        tray.cancel_pending_update_download()
        assert time.time() - t0 < 5.0
        assert worker.isRunning() is False  # 线程已真正结束 → 进程退出时不会再 QThread abort
        _pump(0.2)
        dlg.close()

    def test_quit_from_tray_calls_tray_cancel_hook(self, monkeypatch):
        """MainWindow.quit_from_tray（真实方法体，轻量宿主）在停任务之前调用托盘的取消下载钩子。"""
        _qapp()
        import videocaptioner.ui.view.main_window as mw

        order = []

        class Tray:
            def hide(self):
                order.append("hide")

            def cancel_pending_update_download(self):
                order.append("cancel_update_download")

        class Thread:
            def stop_all(self):
                order.append("stop_batch")

        class Page:
            batch_thread = Thread()

        class Page2:
            def shutdown(self):
                order.append("auto_shutdown")

        class Home:
            def close(self):
                order.append("home_close")

        class Host:
            _force_quit = False
            trayIcon = Tray()
            batchProcessInterface = Page()
            autoBatchInterface = Page2()
            homeInterface = Home()

            def close(self):
                order.append("win_close")

        h = Host()
        for name in ("quit_from_tray",):
            setattr(h, name, getattr(mw.MainWindow, name).__get__(h, type(h)))
        monkeypatch.setattr(mw.QApplication, "quit", staticmethod(lambda: order.append("app_quit")))
        import videocaptioner.core.utils.job_journal as jj

        monkeypatch.setattr(jj, "reset_all_running_jobs", lambda *a, **k: order.append("journal_reset"))
        monkeypatch.setattr(jj, "mark_clean_exit", lambda *a, **k: order.append("clean_exit"))
        h.quit_from_tray()
        assert order.index("cancel_update_download") < order.index("stop_batch") < order.index("app_quit")
        assert "clean_exit" in order and "app_quit" in order

    def test_subprocess_quit_during_download_exits_cleanly(self, tmp_path):
        """真进程：下载线程仍在跑时走托盘退出钩子 → 解释器正常结束（exit 0），不出现 QThread abort。"""
        script = tmp_path / "quit_probe.py"
        script.write_text(
            "\n".join(
                [
                    "import os, sys, threading, time",
                    "os.environ['QT_QPA_PLATFORM']='offscreen'",
                    f"sys.path.insert(0, {str(ROOT)!r})",
                    "os.environ['VIDEOCAPTIONER_APPDATA']=r'" + str(tmp_path / 'appdata') + "'",
                    "os.makedirs(os.environ['VIDEOCAPTIONER_APPDATA'], exist_ok=True)",
                    "from PyQt5.QtCore import QTimer",
                    "from PyQt5.QtWidgets import QApplication, QWidget",
                    "app = QApplication([])",
                    "from videocaptioner.core.update import updater as U",
                    "from videocaptioner.ui.components.UpdateDialog import UpdateDialog",
                    "from videocaptioner.ui.components.tray_icon import TrayIcon",
                    "class W(QWidget):",
                    "    def __init__(self):",
                    "        super().__init__(); self.trayIcon = TrayIcon('')",
                    "w = W()",
                    "started = threading.Event()",
                    "def slow(i, d, progress=None, cancel=None):",
                    "    started.set()",
                    "    for _ in range(400):",
                    "        if cancel and cancel(): raise RuntimeError('已取消')",
                    "        time.sleep(0.02)",
                    "    return d / i.asset_name",
                    "info = U.UpdateInfo(version='1.4.2-r99', notes='', page_url='', asset_name='x.exe', asset_url='https://x/x.exe', asset_size=100, sha256='')",
                    "dlg = UpdateDialog(info, parent=w, downloader=slow, installer=lambda p: 'ok')",
                    "dlg.show(); dlg.start_update()",
                    "t0=time.time()",
                    "while not started.is_set() and time.time()-t0<3: app.processEvents(); time.sleep(0.01)",
                    "def quit_like_tray():",
                    "    w.trayIcon.cancel_pending_update_download()",
                    "    print('worker running after hook:', dlg._worker.isRunning(), flush=True)",
                    "    app.quit()",
                    "QTimer.singleShot(200, quit_like_tray)",
                    "rc = app.exec_()",
                    "print('exec rc', rc, flush=True)",
                    "sys.exit(0)",
                ]
            ),
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env.pop("VIDEOCAPTIONER_NO_WATCHDOG", None)
        r = subprocess.run([sys.executable, "-X", "utf8", str(script)], capture_output=True, timeout=60, env=env)
        out = (r.stdout + r.stderr).decode("utf-8", errors="replace")
        assert "QThread: Destroyed while thread is still running" not in out, out[-2000:]
        assert r.returncode == 0, (r.returncode, out[-2000:])
        assert "worker running after hook: False" in out
