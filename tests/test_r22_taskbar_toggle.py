"""r22：任务栏开始/暂停按钮底座（托盘菜单项 + 调度器 processing_active 信号 + 托盘动作路由）。

覆盖：
* TrayIcon：悬停提示只有软件名「VideoCaptioner」；右键菜单为 显示主窗口 / 开始(或暂停) / 退出；
  set_processing_running 切换文字与图标（开始 ⇄ 暂停），toggleAction.trigger() 发 toggleRequested；
* BatchProcessThread.processing_active：任务真正开跑 → True；全部完成/取消/清空(停止)/暂停 → False；
* 批量处理页 / 自动批量处理页 tray_toggle()：有任务在跑 → 暂停；没有任务在跑但有等待/已暂停任务 → 开始/继续；
  没有可做的事 → "none"（页面原有提示）；自动批量处理页在自动开始开启时托盘点「暂停」会先关掉自动开始再暂停；
* MainWindow 路由（直接调用真实方法，挂在轻量宿主上）：on_tray_toggle 在「有任务在跑」时暂停、空闲时开始；
  on_processing_active_changed 汇总两个页面的状态刷新托盘；没有任务时提示批量处理页；
* 更新前保存的恢复快照（job_journal.save/load/clear_update_resume）与 update_busy_state 的几种返回值。
"""

from __future__ import annotations

import os
import sys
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


# ============================================================ tray icon (real QSystemTrayIcon object, no shell needed)


class TestTrayTooltipAndMenu:
    def _tray(self):
        _qapp()
        from videocaptioner.ui.components.tray_icon import TrayIcon

        return TrayIcon("")

    def test_tooltip_is_only_app_name(self):
        tray = self._tray()
        assert tray.toolTip() == "VideoCaptioner"
        assert "关闭窗口" not in tray.toolTip() and "退出" not in tray.toolTip() and "右键" not in tray.toolTip()

    def test_menu_order_and_labels_idle(self):
        tray = self._tray()
        labels = [a.text() for a in tray.menu.actions() if not a.isSeparator()]
        assert labels == ["显示主窗口", "开始", "退出 VideoCaptioner"]
        assert tray.toggleAction.text() == "开始"
        assert tray.processing_running is False

    def test_toggle_action_switches_text_icon_and_signal(self):
        tray = self._tray()
        seen = []
        tray.toggleRequested.connect(lambda: seen.append("toggle"))
        tray.showRequested.connect(lambda: seen.append("show"))
        tray.quitRequested.connect(lambda: seen.append("quit"))

        def render(action) -> bytes:
            """把 QAction 的图标画到 32x32 位图并取 PNG 字节（QIcon 每次 setIcon 会新建底层对象，cacheKey 不稳定）。"""
            from PyQt5.QtCore import QBuffer, QByteArray, QIODevice, QSize
            from PyQt5.QtGui import QIcon, QImage, QPainter

            img = QImage(QSize(32, 32), QImage.Format_ARGB32)
            img.fill(0)
            p = QPainter(img)
            action.icon().paint(p, 0, 0, 32, 32, Qt.AlignCenter, QIcon.Normal, QIcon.Off)
            p.end()
            ba = QByteArray()
            buf = QBuffer(ba)
            buf.open(QIODevice.WriteOnly)
            img.save(buf, "PNG")
            return bytes(ba)

        from PyQt5.QtCore import Qt

        # 真实流程：主窗口初始化托盘时调用 set_processing_running(False) → 装上「开始」图标
        tray.set_processing_running(False)
        assert not tray.toggleAction.icon().isNull()
        assert tray.toggleAction.property("state") == "start"
        png_idle = render(tray.toggleAction)
        tray.set_processing_running(True)
        assert tray.toggleAction.text() == "暂停" and tray.processing_running is True
        assert not tray.toggleAction.icon().isNull()
        assert tray.toggleAction.property("state") == "pause"
        png_pause = render(tray.toggleAction)
        assert png_pause != png_idle and len(png_pause) > 50  # 开始(PLAY) → 暂停(PAUSE) 图标不同
        tray.set_processing_running(False)
        assert tray.toggleAction.text() == "开始" and tray.processing_running is False
        assert tray.toggleAction.property("state") == "start"
        assert render(tray.toggleAction) == png_idle  # 切回「开始」恢复 PLAY 图标
        tray.toggleAction.trigger()
        tray.showAction.trigger()
        tray.quitAction.trigger()
        assert seen == ["toggle", "show", "quit"]

    def test_tooltip_never_shows_processing_state(self):
        tray = self._tray()
        tray.set_processing_running(True)
        assert tray.toolTip() == "VideoCaptioner"
        tray.set_processing_running(False)
        assert tray.toolTip() == "VideoCaptioner"


# ============================================================ scheduler: processing_active


class _Recorder:
    def __init__(self):
        self.events = []  # (monotonic, active)


def _listen(sched):
    rec = _Recorder()
    sched.processing_active.connect(lambda active: rec.events.append(active))
    return rec


class TestProcessingActiveSignal:
    def test_idle_is_false(self):
        _qapp()
        from videocaptioner.ui.thread.batch_process_thread import BatchProcessThread

        s = BatchProcessThread()
        assert s.has_active_work() is False

    def test_true_while_running_and_false_when_all_done(self, tmp_path, monkeypatch):
        """真实调度器 + 假工作线程（与 r18 测试同款）：有任务在跑 → True；全部完成 → False。"""
        import videocaptioner.ui.thread.batch_process_thread as bpt
        from tests.test_r18_pause_processing import _FakeFactory, _make_fakes
        from videocaptioner.ui.common.config import cfg

        state, FakeTx, FakeSub, FakeSyn = _make_fakes()
        monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
        monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
        monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
        old = cfg.batch_max_concurrent.value
        cfg.batch_max_concurrent.value = 1
        s = bpt.BatchProcessThread()
        s.factory = _FakeFactory()
        s._retry_delay = 0.05
        rec = _listen(s)
        done = []
        s.task_completed.connect(lambda fp: done.append(fp))
        try:
            assert s.has_active_work() is False
            s.add_task(bpt.BatchTask(r"C:\v\a.mp4", bpt.BatchTaskType.TRANSCRIBE))
            s.add_task(bpt.BatchTask(r"C:\v\b.mp4", bpt.BatchTaskType.TRANSCRIBE))
            assert _pump(3.0, until=lambda: rec.events and rec.events[-1] is True), rec.events
            # 在跑期间一直报 True（不会中途闪回 False）
            assert s.has_active_work() is True
            assert _pump(8.0, until=lambda: len(done) == 2), (done, rec.events)
            assert _pump(1.5, until=lambda: rec.events and rec.events[-1] is False), rec.events
            # 变化应该是 True, False（去重：只在状态改变时 emit）
            assert rec.events == [True, False], rec.events
            assert s.has_active_work() is False
        finally:
            s.stop_all()
            cfg.batch_max_concurrent.value = old

    def test_false_when_paused_and_true_again_after_resume(self, tmp_path, monkeypatch):
        import videocaptioner.ui.thread.batch_process_thread as bpt
        from tests.test_r18_pause_processing import _FakeFactory, _make_fakes
        from videocaptioner.ui.common.config import cfg

        state, FakeTx, FakeSub, FakeSyn = _make_fakes()
        monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
        monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
        monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
        old = cfg.batch_max_concurrent.value
        cfg.batch_max_concurrent.value = 1
        s = bpt.BatchProcessThread()
        s.factory = _FakeFactory()
        s._retry_delay = 0.05
        rec = _listen(s)
        paused = []
        s.task_paused.connect(lambda fp: paused.append(fp))
        try:
            s.add_task(bpt.BatchTask(r"C:\v\long_p.mp4", bpt.BatchTaskType.TRANSCRIBE))
            assert _pump(3.0, until=lambda: rec.events == [True]), rec.events
            assert s.pause_all() == 1
            assert _pump(5.0, until=lambda: len(paused) == 1), paused
            assert _pump(1.5, until=lambda: rec.events and rec.events[-1] is False), rec.events
            assert s.has_active_work() is False  # 已暂停：托盘应显示「开始」
            assert s.resume_all() == 1
            assert _pump(3.0, until=lambda: rec.events[-1] is True), rec.events
            assert s.has_active_work() is True
        finally:
            s.stop_all()
            cfg.batch_max_concurrent.value = old

    def test_stop_all_emits_false(self):
        _qapp()
        from videocaptioner.ui.thread.batch_process_thread import BatchProcessThread

        s = BatchProcessThread()
        rec = _listen(s)
        s._active_reported = True  # 模拟之前报告过「在跑」
        s.stop_all()
        assert rec.events == [False]
        assert s.has_active_work() is False


# ============================================================ pages: tray_toggle with real UI + fake workers


class _UI:
    def __init__(self, monkeypatch, kind="batch", concurrency=1):
        import videocaptioner.ui.thread.batch_process_thread as bpt
        from tests.test_r18_pause_processing import _FakeFactory, _make_fakes
        from videocaptioner.ui.common.config import cfg
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface
        from videocaptioner.ui.view.batch_process_interface import BatchProcessInterface

        self._cfg = cfg
        self._old = cfg.batch_max_concurrent.value
        cfg.batch_max_concurrent.value = concurrency
        self.state, FakeTx, FakeSub, FakeSyn = _make_fakes()
        monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
        monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
        monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
        self.kind = kind
        self.w = BatchProcessInterface() if kind == "batch" else AutoBatchInterface()
        self.w.resize(1180, 760)
        self.w.show()
        _pump(0.1)
        bt = self.w.batch_thread
        bt.factory = _FakeFactory()
        bt._cancel_grace = 5.0
        bt._retry_delay = 0.05
        bt.enable_journal(False)
        bt.enable_ledger(False)
        self.rec = {"done": [], "paused": [], "cancelled": [], "errors": [], "active": []}
        bt.task_completed.connect(lambda fp: self.rec["done"].append(os.path.basename(fp)))
        bt.task_paused.connect(lambda fp: self.rec["paused"].append(os.path.basename(fp)))
        bt.task_cancelled.connect(lambda fp: self.rec["cancelled"].append(os.path.basename(fp)))
        bt.task_error.connect(lambda fp, e: self.rec["errors"].append(os.path.basename(fp)))
        bt.processing_active.connect(lambda a: self.rec["active"].append(a))

    def rows(self):
        return {self.w.task_table.item(r, 0).text(): self.w.task_table.item(r, 2).text() for r in range(self.w.task_table.rowCount())}

    def close(self):
        try:
            self.w.batch_thread.stop_all()
        finally:
            self._cfg.batch_max_concurrent.value = self._old
            self.w.close()


@pytest.fixture
def batch_ui(monkeypatch, isolated_appdata, tmp_path):
    u = _UI(monkeypatch, "batch")
    yield u
    u.close()


@pytest.fixture
def auto_ui(monkeypatch, isolated_appdata, tmp_path):
    u = _UI(monkeypatch, "auto")
    yield u
    u.close()


class TestBatchPageTrayToggle:
    def test_toggle_flow_pause_then_resume(self, batch_ui, tmp_path):
        u = batch_ui
        w = u.w
        files = []
        for i in range(3):
            p = tmp_path / (f"long_{i}.mp4" if i == 0 else f"t_{i}.mp4")
            p.write_bytes(b"v")
            files.append(str(p))
        w.add_files(files)
        # 空闲（只有等待中、还没开始）：has_active_work=False → 托盘「开始」→ tray_toggle 开始处理
        assert w.batch_thread.has_active_work() is False
        assert w.tray_toggle() == "started"
        assert _pump(3.0, until=lambda: u.state["now"] == 1), (u.state, u.rows())
        assert w.batch_thread.has_active_work() is True
        # 有任务在跑：托盘「暂停」→ tray_toggle 暂停（不是取消）
        assert w.tray_toggle() == "paused"
        assert _pump(5.0, until=lambda: len(u.rec["paused"]) == 1), (u.rec, u.rows())
        _pump(1.6, until=lambda: u.rec["active"] and u.rec["active"][-1] is False)
        assert w.batch_thread.has_active_work() is False
        assert w._paused is True and w.pause_btn.text() == "已暂停" and w.start_all_btn.text() == "继续处理"
        assert u.rec["cancelled"] == [] and u.rec["errors"] == []
        # 暂停后：托盘又显示「开始」→ tray_toggle 恢复并跑完
        assert w.tray_toggle() == "started"
        assert _pump(20.0, until=lambda: len(u.rec["done"]) == 3), (u.rec, u.rows())
        assert all(s == "已完成" for s in u.rows().values())
        assert _pump(1.5, until=lambda: u.rec["active"] and u.rec["active"][-1] is False)
        assert w.batch_thread.has_active_work() is False

    def test_toggle_with_no_tasks_returns_none(self, batch_ui):
        u = batch_ui
        assert u.w.tray_toggle() == "none"
        assert u.w.batch_thread.has_active_work() is False

    def test_pending_items_lists_unfinished_only(self, batch_ui, tmp_path):
        u = batch_ui
        p1 = tmp_path / "wait1.mp4"
        p2 = tmp_path / "wait2.mp4"
        p1.write_bytes(b"v")
        p2.write_bytes(b"v")
        u.w.add_files([str(p1), str(p2)])
        assert list(u.w.pending_tray_items()) == [str(p1), str(p2)]
        # 完成一个后只剩另一个
        u.w.update_task_progress(str(p1), 100, "已完成")
        u.w.on_task_completed(str(p1))
        assert list(u.w.pending_tray_items()) == [str(p2)]


class TestAutoPageTrayToggle:
    def test_toggle_with_auto_start_on_pauses_after_switching_off_auto(self, auto_ui, tmp_path):
        u = auto_ui
        w = u.w
        root = tmp_path / "watch_r22"
        root.mkdir()
        for i in range(2):
            (root / (f"long_a{i}.mp4" if i == 0 else f"a{i}.mp4")).write_bytes(b"v")
        w.add_folders([str(root)])
        _pump(0.3)
        assert w.task_table.rowCount() == 2
        w.auto_start_btn.setChecked(True)
        assert _pump(3.0, until=lambda: u.state["now"] == 1), (u.state, u.rows())
        assert w.batch_thread.has_active_work() is True
        # 托盘点「暂停」：自动开始被关掉，任务被暂停
        assert w.tray_toggle() == "paused"
        assert w.auto_start_btn.isChecked() is False
        assert _pump(5.0, until=lambda: len(u.rec["paused"]) == 1), (u.rec, u.rows())
        _pump(1.6, until=lambda: u.rec["active"] and u.rec["active"][-1] is False)
        assert w.batch_thread.has_active_work() is False
        assert w._paused is True
        assert u.rec["cancelled"] == []

    def test_toggle_without_tasks_returns_none(self, auto_ui):
        u = auto_ui
        assert u.w.tray_toggle() == "none"


# ============================================================ MainWindow routing (real method bodies on a light host)


class _Host:
    """只为调用 MainWindow 的真实方法体：不构造 FluentWindow / 不碰真实托盘壳。"""

    tr = staticmethod(lambda text: text)
    _any_processing_running = None
    _refresh_tray_processing_action = None
    on_processing_active_changed = None
    on_tray_toggle = None
    update_busy_state = None
    _save_update_resume_snapshot = None
    _restore_update_resume = None


def _host():
    from videocaptioner.ui.view.main_window import MainWindow

    h = _Host()
    for name in (
        "_any_processing_running",
        "_refresh_tray_processing_action",
        "on_processing_active_changed",
        "on_tray_toggle",
        "update_busy_state",
        "_save_update_resume_snapshot",
        "_restore_update_resume",
    ):
        setattr(h, name, getattr(MainWindow, name).__get__(h, _Host))
    return h


class _FakeTray:
    def __init__(self):
        self.calls = []

    def set_processing_running(self, running):
        self.calls.append(bool(running))


class _FakePage:
    def __init__(self, running=False, waiting=0, toggle_result="started"):
        self._running = running
        self._waiting = waiting
        self.toggle_result = toggle_result
        self.toggles = 0

        class _Thread:
            def __init__(self, outer):
                self._outer = outer
                self.current_tasks = {}

            def has_active_work(self):
                return self._outer._running

        self.batch_thread = _Thread(self)

        class _Item:
            def __init__(self, text):
                self._t = text

            def text(self):
                return self._t

        class _Table:
            def __init__(self, outer):
                self._outer = outer

            def rowCount(self):
                return self._outer._waiting

            def item(self, r, c):
                return _Item("等待中")

        self.task_table = _Table(self)
        self.started = 0

    def tray_toggle(self):
        self.toggles += 1
        if self.toggle_result == "paused":
            self._running = False
        elif self.toggle_result == "started":
            self._running = True
        return self.toggle_result

    def start_all_tasks(self):
        self.started += 1

    def tray_toggle_supported(self):
        return True


class TestMainWindowTrayRouting:
    def test_processing_active_refreshes_tray_menu_text(self):
        h = _host()
        h.trayIcon = _FakeTray()
        h.batchProcessInterface = _FakePage(running=False)
        h.autoBatchInterface = _FakePage(running=False)
        h._refresh_tray_processing_action()
        assert h.trayIcon.calls[-1] is False
        h.autoBatchInterface._running = True
        h.on_processing_active_changed(True)
        assert h.trayIcon.calls[-1] is True
        h.autoBatchInterface._running = False
        h.on_processing_active_changed(False)
        assert h.trayIcon.calls[-1] is False

    def test_tray_toggle_pauses_running_page(self):
        h = _host()
        h.trayIcon = _FakeTray()
        h.batchProcessInterface = _FakePage(running=True, waiting=2, toggle_result="paused")
        h.autoBatchInterface = _FakePage(running=False, waiting=0)
        h.on_tray_toggle()
        assert h.batchProcessInterface.toggles == 1 and h.autoBatchInterface.toggles == 0
        assert h.trayIcon.calls[-1] is False

    def test_tray_toggle_starts_page_with_waiting_tasks(self):
        h = _host()
        h.trayIcon = _FakeTray()
        h.batchProcessInterface = _FakePage(running=False, waiting=0)
        h.autoBatchInterface = _FakePage(running=False, waiting=3)
        h.on_tray_toggle()
        assert h.autoBatchInterface.toggles == 1 and h.batchProcessInterface.toggles == 0
        assert h.trayIcon.calls[-1] is True

    def test_tray_toggle_without_any_tasks_shows_batch_hint(self):
        h = _host()
        h.trayIcon = _FakeTray()
        h.batchProcessInterface = _FakePage(running=False, waiting=0)
        h.autoBatchInterface = _FakePage(running=False, waiting=0)
        switched = []
        h.switchTo = lambda page: switched.append(page)
        h.on_tray_toggle()
        assert h.batchProcessInterface.started == 1
        assert switched == [h.batchProcessInterface]
        assert h.trayIcon.calls[-1] is False


# ============================================================ update: busy state / resume snapshot


class TestUpdateBusyState:
    def test_idle_running_downloading_both(self, monkeypatch):
        import videocaptioner.core.update.updater as U

        h = _host()
        h.batchProcessInterface = _FakePage(running=False)
        h.autoBatchInterface = _FakePage(running=False)
        monkeypatch.setattr(U, "is_downloading_update", lambda: False)
        assert h.update_busy_state() == (0, "")
        h.batchProcessInterface._running = True

        class _T:
            def __init__(self, status):
                self.status = status

        h.batchProcessInterface.batch_thread.current_tasks = {"a": _T("处理中"), "b": _T("等待中"), "c": _T("已完成")}
        busy, detail = h.update_busy_state()
        assert busy == 1 and "2 个任务" in detail and "暂停" in detail and "恢复" in detail
        monkeypatch.setattr(U, "is_downloading_update", lambda: True)
        busy2, detail2 = h.update_busy_state()
        assert busy2 == 3 and "正在下载" in detail2 and "任务" in detail2
        h.batchProcessInterface._running = False
        busy3, detail3 = h.update_busy_state()
        assert busy3 == 2 and "正在下载" in detail3


class TestUpdateResumeSnapshot:
    def test_save_load_clear_roundtrip(self, isolated_appdata):
        from videocaptioner.core.utils import job_journal as jj

        assert jj.load_update_resume() is None
        ok = jj.save_update_resume([
            {"source": "batch", "paths": [r"C:\v\a.mp4", r"C:\v\b.mp4", r"C:\v\a.mp4"], "batch_type": "全部流程"},
            {"source": "auto", "paths": [r"C:\v\auto.mp4"], "batch_type": "仅转录"},
            {"source": "batch", "paths": []},  # 空的不写
        ])
        assert ok is True
        snap = jj.load_update_resume()
        assert snap["total"] == 3 and len(snap["pages"]) == 2
        assert snap["pages"][0] == {"source": "batch", "paths": [r"C:\v\a.mp4", r"C:\v\b.mp4"], "batch_type": "全部流程"}
        assert snap["pages"][1]["source"] == "auto"
        jj.clear_update_resume()
        assert jj.load_update_resume() is None
        jj.clear_update_resume()  # 幂等

    def test_legacy_single_page_signature_and_empty(self, isolated_appdata):
        from videocaptioner.core.utils import job_journal as jj

        assert jj.save_update_resume([]) is False
        assert jj.save_update_resume([{"source": "batch", "paths": ["", "  "]}]) is False
        assert jj.load_update_resume() is None
        assert jj.save_update_resume([], source="auto", paths=[r"C:\x.mp4"], batch_type="只翻译") is True
        snap = jj.load_update_resume()
        assert snap["pages"] == [{"source": "auto", "paths": [r"C:\x.mp4"], "batch_type": "只翻译"}]

    def test_corrupt_file_is_ignored(self, isolated_appdata):
        from videocaptioner.core.utils import job_journal as jj

        p = jj.update_resume_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        assert jj.load_update_resume() is None
        p.write_text('{"version":1,"pages":"oops"}', encoding="utf-8")
        assert jj.load_update_resume() is None


class TestMainWindowUpdateSnapshotAndRestore:
    def test_save_snapshot_collects_both_pages(self, isolated_appdata):
        from videocaptioner.core.utils import job_journal as jj

        h = _host()
        h.batchProcessInterface = _FakePage()
        h.autoBatchInterface = _FakePage()
        b_paths = [r"C:\v\b1.mp4", r"C:\v\b2.mp4"]
        a_paths = [r"C:\v\a1.mp4"]
        h.batchProcessInterface.pending_tray_items = lambda: tuple(b_paths)
        h.autoBatchInterface.pending_tray_items = lambda: tuple(a_paths)
        h.batchProcessInterface.task_type_combo = type("C", (), {"currentText": lambda self: "全部流程"})()
        h.autoBatchInterface.task_type_combo = type("C", (), {"currentText": lambda self: "仅转录"})()
        assert h._save_update_resume_snapshot() == 3
        snap = jj.load_update_resume()
        assert [p["source"] for p in snap["pages"]] == ["batch", "auto"]
        assert snap["pages"][0]["paths"] == b_paths and snap["pages"][1]["paths"] == a_paths

    def test_restore_update_resume_readds_waiting_rows_without_starting(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import job_journal as jj

        f1 = tmp_path / "ok1.mp4"
        f2 = tmp_path / "ok2.mp4"
        f1.write_bytes(b"v")
        f2.write_bytes(b"v")
        jj.save_update_resume([{"source": "batch", "paths": [str(f1), str(f2), str(tmp_path / "gone.mp4")], "batch_type": "全部流程"}])
        h = _host()

        class _Combo:
            def __init__(self):
                self._t = "仅转录"
                self.blocked = []

            def currentText(self):
                return self._t

            def setCurrentText(self, t):
                self._t = t

            def blockSignals(self, b):
                self.blocked.append(b)

        rows = []

        class _Page(_FakePage):
            def __init__(self):
                super().__init__()
                self.task_type_combo = _Combo()

            def _find_row(self, p):
                return rows.index(p) if p in rows else -1

            def add_task_to_table(self, p):
                rows.append(p)

        h.batchProcessInterface = _Page()
        h.autoBatchInterface = _Page()
        switched = []
        h.switchTo = lambda page: switched.append(page)
        import videocaptioner.ui.view.main_window as mw

        infos = []

        class _FakeInfoBar:
            @staticmethod
            def success(**kw):
                infos.append(kw)

        import qfluentwidgets

        orig = qfluentwidgets.InfoBar
        try:
            mw.InfoBar = _FakeInfoBar
            h._restore_update_resume()
        finally:
            mw.InfoBar = orig
        assert rows == [str(f1), str(f2)]
        assert h.batchProcessInterface.task_type_combo.currentText() == "全部流程"
        assert h.batchProcessInterface.toggles == 0  # 不自动开跑
        assert switched == [h.batchProcessInterface]
        assert infos and infos[0]["title"] == "已恢复更新前的任务" and "2 个" in infos[0]["content"]
        assert jj.load_update_resume() is None  # 已消费

    def test_restore_without_snapshot_is_noop(self, isolated_appdata):
        h = _host()
        h._restore_update_resume()  # 不抛异常
        assert getattr(h, "_update_resume_pending", None) is None

    def test_restore_counts_rows_already_present_and_still_notifies(self, isolated_appdata, tmp_path):
        """r24：新版本启动时扫描可能已把同一批文件加回列表（行已存在）——仍应计数并显示恢复提示，不能静默。"""
        from videocaptioner.core.utils import job_journal as jj

        f1 = tmp_path / "already1.mp4"
        f2 = tmp_path / "already2.mp4"
        f1.write_bytes(b"v")
        f2.write_bytes(b"v")
        jj.save_update_resume([{"source": "auto", "paths": [str(f1), str(f2)], "batch_type": ""}])
        h = _host()
        rows = [str(f1), str(f2)]  # 扫描已把它们列出来了

        class _Page(_FakePage):
            def __init__(self):
                super().__init__()
                self.task_type_combo = type("C", (), {"currentText": lambda self: ""})()

            def _find_row(self, p):
                return rows.index(p) if p in rows else -1

            def add_task_to_table(self, p):
                rows.append(p)

            def refresh_stats(self):
                pass

        h.autoBatchInterface = _Page()
        h.batchProcessInterface = _Page()
        h.switchTo = lambda page: None
        import videocaptioner.ui.view.main_window as mw

        infos = []

        class _FakeInfoBar:
            @staticmethod
            def success(**kw):
                infos.append(kw)

        orig = mw.InfoBar
        try:
            mw.InfoBar = _FakeInfoBar
            h._restore_update_resume()
        finally:
            mw.InfoBar = orig
        assert rows == [str(f1), str(f2)]  # 不重复加行
        assert infos and infos[0]["title"] == "已恢复更新前的任务" and "2 个" in infos[0]["content"]
        assert jj.load_update_resume() is None
        assert h._update_resume_pending.get("restored") == 2
