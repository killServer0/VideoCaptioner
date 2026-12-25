"""r18: 暂停处理 —— 批量处理页 / 自动批量处理页。

覆盖：
* 调度器层（用假的工作线程，与 r6 同类）：
  - pause_all：运行中任务协作停下→状态 PAUSED（不算失败/取消、不写记录、保留进度）、等待中任务原地等待不再派发、新加任务也只排队；
  - resume_all：已暂停的任务重新排队并全部完成（从头），等待中的继续；事件信号 task_paused / pause_changed；
  - 暂停过程中立即恢复的竞态（结算时自动重新入队）；
  - stop_all / 清空列表解除暂停状态。
* 界面层：
  - 批量处理页有「暂停处理」按钮，紧挨在「开始处理」左侧；有活动任务时点击 → 按钮变为「已暂停」，「开始处理」变为「继续处理」；再点「开始处理」（或再点暂停按钮）→ 恢复并继续跑完；
  - 自动批量处理页也有「暂停处理」按钮；自动开始开启时按钮禁用；关闭自动开始后可暂停 —— 包括自动开始添加进来的任务（无论它们正在运行还是等待中）；暂停期间自动开始不会被再次开启来绕过（按钮可点但逻辑会先恢复），暂停时扫描只列不派发；
  - 暂停时手动「开始处理」= 继续（恢复）；暂停时新增的任务保持等待中。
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


# ============================================================ scheduler-level fakes


def _make_fakes():
    from PyQt5.QtCore import QThread, pyqtSignal

    from videocaptioner.core.utils.cancel import (
        TaskCancelledError,
        clear_cancel_event,
        raise_if_cancelled,
        set_cancel_event,
    )

    state = {"now": 0, "max": 0, "started": [], "lock": threading.Lock()}

    class Base(QThread):
        progress = pyqtSignal(int, str)
        error = pyqtSignal(str)

        def __init__(self, task):
            super().__init__()
            self.task = task
            self._cancel = threading.Event()
            self._secs = 0.4

        def set_cancel_event(self, ev):
            self._cancel = ev

        def _name(self):
            t = self.task
            return os.path.basename(getattr(t, "file_path", "") or getattr(t, "video_path", "") or getattr(t, "subtitle_path", "") or "?")

        def _work(self, secs, fail=False):
            with state["lock"]:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
                state["started"].append(self._name())
            set_cancel_event(self._cancel)
            try:
                steps = 5
                for i in range(steps):
                    for _ in range(max(1, int(secs / steps * 50))):
                        time.sleep(0.02)
                        raise_if_cancelled()
                    self.progress.emit(int((i + 1) * 100 / steps), "working")
                    raise_if_cancelled()
                if fail:
                    self.error.emit("boom")
                    return False
                return True
            except TaskCancelledError:
                return None
            finally:
                clear_cancel_event()
                with state["lock"]:
                    state["now"] -= 1

    class FakeTx(Base):
        finished = pyqtSignal(object)

        def run(self):
            secs = 1.4 if "long" in self._name() else 0.45
            ok = self._work(secs, fail=("bad" in self._name()))
            if ok:
                self.task.output_path = (getattr(self.task, "file_path", "") or "") + ".srt"
                self.finished.emit(self.task)

    class FakeSub(Base):
        finished = pyqtSignal(str, str)

        def run(self):
            if self._work(0.3):
                self.finished.emit(getattr(self.task, "video_path", None) or "", (getattr(self.task, "subtitle_path", "") or "") + ".ass")

    class FakeSyn(Base):
        finished = pyqtSignal(object)

        def run(self):
            if self._work(0.3):
                self.finished.emit(self.task)

    return state, FakeTx, FakeSub, FakeSyn


class _FakeFactory:
    def create_transcribe_task(self, file_path, need_next_task=False, task_id=None):
        t = type("T", (), {})()
        t.file_path = file_path
        t.output_path = file_path + ".srt"
        return t

    def create_subtitle_task(self, file_path, video_path=None, need_next_task=False, task_id=None):
        t = type("T", (), {})()
        t.subtitle_path = file_path
        t.video_path = video_path
        t.output_path = file_path + ".out.srt"
        return t

    def create_synthesis_task(self, video_path, subtitle_path):
        t = type("T", (), {})()
        t.video_path = video_path
        t.subtitle_path = subtitle_path
        t.output_path = (video_path or "x") + ".final.mp4"
        return t


@pytest.fixture
def sched(monkeypatch):
    _qapp()
    import videocaptioner.ui.thread.batch_process_thread as bpt
    from videocaptioner.ui.common.config import cfg

    state, FakeTx, FakeSub, FakeSyn = _make_fakes()
    monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
    monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
    monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
    old = cfg.batch_max_concurrent.value
    s = bpt.BatchProcessThread()
    s.factory = _FakeFactory()
    s._cancel_grace = 5.0
    s._retry_delay = 0.05
    rec = {"done": [], "errors": [], "cancelled": [], "paused": [], "pause_changed": [], "progress": []}
    s.task_completed.connect(lambda fp: rec["done"].append(os.path.basename(fp)))
    s.task_error.connect(lambda fp, e: rec["errors"].append(os.path.basename(fp)))
    s.task_cancelled.connect(lambda fp: rec["cancelled"].append(os.path.basename(fp)))
    s.task_paused.connect(lambda fp: rec["paused"].append(os.path.basename(fp)))
    s.pause_changed.connect(lambda b: rec["pause_changed"].append(b))
    s.task_progress.connect(lambda fp, p, m: rec["progress"].append((os.path.basename(fp), p, m)))
    yield s, state, rec, bpt, cfg
    try:
        s.stop_all()
    finally:
        cfg.batch_max_concurrent.value = old


def _add(s, bpt, names, task_type="TRANSCRIBE"):
    from videocaptioner.core.entities import BatchTaskType

    tt = getattr(BatchTaskType, task_type)
    return [s.add_task(bpt.BatchTask(rf"C:\v\{n}.mp4", tt)) or s.current_tasks[rf"C:\v\{n}.mp4"] for n in names]


# ============================================================ scheduler tests


class TestSchedulerPause:
    def test_pause_stops_all_running_and_waiting_without_failure_or_cancel(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus

        s, state, rec, bpt, cfg = sched
        cfg.batch_max_concurrent.value = 2
        _add(s, bpt, ["long1", "long2", "c", "d"])
        assert _pump(1.5, until=lambda: state["now"] == 2 and s.current_tasks[r"C:\v\long1.mp4"].progress > 0)
        started_before = list(state["started"])
        assert started_before == ["long1.mp4", "long2.mp4"], started_before
        affected = s.pause_all()
        assert affected == 4
        assert s.is_paused is True and s._paused is True
        # 运行中的两个任务协作停下 → PAUSED
        assert _pump(4.0, until=lambda: sorted(rec["paused"]) == ["long1.mp4", "long2.mp4"])
        assert state["now"] == 0  # 工作线程都已退出
        assert rec["errors"] == [] and rec["cancelled"] == [] and rec["done"] == []
        for n in ("long1", "long2"):
            t = s.current_tasks[rf"C:\v\{n}.mp4"]
            assert t.status == BatchTaskStatus.PAUSED, t.status
            assert t.pause_requested is True
            assert t.progress > 0  # 暂停保留当前进度
        for n in ("c", "d"):
            t = s.current_tasks[rf"C:\v\{n}.mp4"]
            assert t.status == BatchTaskStatus.WAITING  # 等待中的原地保持，不派发
        assert rec["pause_changed"] == [True]
        # 暂停期间不再派发等待中的任务、不会自动重试/启动新线程
        assert not _pump(0.8, until=lambda: state["now"] > 0)
        assert state["started"] == ["long1.mp4", "long2.mp4"]
        assert len([p for p in rec["progress"] if p[2] == str(BatchTaskStatus.RUNNING)]) == 2

    def test_new_tasks_added_while_paused_are_queued_not_dispatched(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus

        s, state, rec, bpt, cfg = sched
        cfg.batch_max_concurrent.value = 2
        _add(s, bpt, ["long1", "a"])
        assert _pump(0.5, until=lambda: state["now"] == 2)
        s.pause_all()
        assert _pump(3.0, until=lambda: len(rec["paused"]) == 2)
        assert state["now"] == 0
        for n in ("x", "y"):
            s.add_task(bpt.BatchTask(rf"C:\v\{n}.mp4", bpt.BatchTaskType.TRANSCRIBE))
        assert not _pump(0.8, until=lambda: state["now"] > 0)  # 仍暂停：不派发
        assert s.current_tasks[r"C:\v\x.mp4"].status == BatchTaskStatus.WAITING
        assert s.current_tasks[r"C:\v\y.mp4"].status == BatchTaskStatus.WAITING
        assert "x.mp4" not in state["started"] and "y.mp4" not in state["started"]

    def test_resume_requeues_paused_and_finishes_everything(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus

        s, state, rec, bpt, cfg = sched
        cfg.batch_max_concurrent.value = 2
        _add(s, bpt, ["long1", "long2", "c", "d"])
        assert _pump(1.0, until=lambda: state["now"] == 2)
        s.pause_all()
        assert _pump(4.0, until=lambda: len(rec["paused"]) == 2)
        n = s.resume_all()
        assert n == 2 and s.is_paused is False
        assert rec["pause_changed"] == [True, False]
        assert _pump(10.0, until=lambda: len(rec["done"]) == 4)
        assert sorted(rec["done"]) == ["c.mp4", "d.mp4", "long1.mp4", "long2.mp4"]
        assert rec["errors"] == [] and rec["cancelled"] == [] and rec["paused"] == ["long1.mp4", "long2.mp4"]  # 没有重复的暂停通知
        assert state["now"] == 0
        assert all(s.current_tasks[k].status == BatchTaskStatus.COMPLETED for k in s.current_tasks)
        # 被暂停过的任务恢复后重新开始（从头跑），而不是卡在已暂停
        assert state["started"].count("long1.mp4") == 2 and state["started"].count("long2.mp4") == 2

    def test_resume_while_pause_still_settling_auto_requeues(self, sched):
        """极端竞态：pause_all 后立即 resume_all（线程还没退完）——最终仍全部完成，不卡在 PAUSED。"""
        from videocaptioner.core.entities import BatchTaskStatus

        s, state, rec, bpt, cfg = sched
        cfg.batch_max_concurrent.value = 3
        _add(s, bpt, ["long1", "long2", "long3", "tail"])
        assert _pump(0.6, until=lambda: state["now"] == 3)
        s.pause_all()
        time.sleep(0.03)
        s.resume_all()  # 此时线程大概率还在退出途中
        assert _pump(12.0, until=lambda: len(rec["done"]) == 4), (rec["done"], {k: str(v.status) for k, v in s.current_tasks.items()})
        assert sorted(rec["done"]) == ["long1.mp4", "long2.mp4", "long3.mp4", "tail.mp4"]
        assert rec["errors"] == [] and rec["cancelled"] == []
        assert s.is_paused is False
        # 不应出现「已暂停」的残留状态
        assert all(t.status == BatchTaskStatus.COMPLETED for t in s.current_tasks.values())

    def test_resume_with_only_waiting_tasks_does_not_need_paused_ones(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus

        s, state, rec, bpt, cfg = sched
        cfg.batch_max_concurrent.value = 1
        _add(s, bpt, ["long1", "w1", "w2"])
        assert _pump(0.5, until=lambda: state["now"] == 1)
        s.pause_all()
        assert _pump(4.0, until=lambda: len(rec["paused"]) == 1)
        assert s.current_tasks[r"C:\v\w1.mp4"].status == BatchTaskStatus.WAITING
        assert not _pump(0.5, until=lambda: state["now"] > 0)
        assert s.resume_all() == 1
        assert _pump(12.0, until=lambda: len(rec["done"]) == 3)
        assert sorted(rec["done"]) == ["long1.mp4", "w1.mp4", "w2.mp4"]

    def test_pause_during_retry_wait_does_not_fail_the_task(self, sched):
        """任务出错进入重试等待时暂停：不当作失败，恢复后继续并最终成功。"""
        from videocaptioner.core.entities import BatchTaskStatus

        s, state, rec, bpt, cfg = sched
        cfg.batch_max_concurrent.value = 1
        s._retry_delay = 0.6  # 拉长重试等待窗口，便于在窗口内暂停
        _add(s, bpt, ["bad1"])
        assert _pump(3.0, until=lambda: s.current_tasks[r"C:\v\bad1.mp4"].retry_pending is True)
        assert s.current_tasks[r"C:\v\bad1.mp4"].status == BatchTaskStatus.RUNNING
        s.pause_all()
        # 出错的任务此时要么已被 PAUSED 要么在暂停结算中；绝不会变成 FAILED
        assert _pump(4.0, until=lambda: str(s.current_tasks[r"C:\v\bad1.mp4"].status) == str(BatchTaskStatus.PAUSED))
        assert rec["errors"] == []
        assert not _pump(1.0, until=lambda: len(rec["errors"]) > 0)
        s.resume_all()
        # 恢复后 bad1 仍会失败（假 worker 永远报错），但最多重试 max_retries 次后正常报 FAILED
        assert _pump(12.0, until=lambda: len(rec["errors"]) == 1)

    def test_pause_then_clear_releases_paused_state(self, sched):

        s, state, rec, bpt, cfg = sched
        cfg.batch_max_concurrent.value = 2
        _add(s, bpt, ["long1", "long2"])
        assert _pump(0.5, until=lambda: state["now"] == 2)
        s.pause_all()
        assert _pump(4.0, until=lambda: len(rec["paused"]) == 2)
        s.stop_all()
        assert s.is_paused is False and s._paused is False and s._pausing is False
        assert s.current_tasks == {}
        # 清空后可以重新正常使用
        _add(s, bpt, ["ok1"])
        assert _pump(5.0, until=lambda: len(rec["done"]) == 1)
        assert rec["done"] == ["ok1.mp4"]

    def test_pause_signal_and_resume_return_values(self, sched):
        s, state, rec, bpt, cfg = sched
        assert s.is_paused is False
        assert s.pause_all() == 0  # 没有任务：0
        assert s.resume_all() == 0
        assert rec["pause_changed"] == [True, False]
        _add(s, bpt, ["a"])
        assert _pump(4.0, until=lambda: len(rec["done"]) == 1)


# ============================================================ UI-level tests


class _UIHarness:
    """用真实的页面按钮驱动真实调度器，只把工作线程换成不耗资源的假线程（测试结束前停止）。"""

    def __init__(self, monkeypatch, kind="batch", concurrency=2):
        import videocaptioner.ui.thread.batch_process_thread as bpt
        from videocaptioner.ui.common.config import cfg

        self._bpt = bpt
        self._cfg = cfg
        self._old_conc = cfg.batch_max_concurrent.value
        cfg.batch_max_concurrent.value = concurrency
        self.state, FakeTx, FakeSub, FakeSyn = _make_fakes()
        self._saved = (bpt.TranscriptThread, bpt.SubtitleThread, bpt.VideoSynthesisThread)
        monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
        monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
        monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface
        from videocaptioner.ui.view.batch_process_interface import BatchProcessInterface

        self.kind = kind
        if kind == "batch":
            self.w = BatchProcessInterface()
        else:
            self.w = AutoBatchInterface()
        self.w.resize(1180, 760)
        self.w.show()
        _pump(0.1)
        self.w.batch_thread.factory = _FakeFactory()
        self.w.batch_thread._cancel_grace = 5.0
        self.w.batch_thread._retry_delay = 0.05
        self.w.batch_thread.enable_journal(False)  # 测试不写真实任务日志
        self.w.batch_thread.enable_ledger(False)
        self.rec = {"done": [], "errors": [], "cancelled": [], "paused": []}
        bt = self.w.batch_thread
        bt.task_completed.connect(lambda fp: (self.rec["done"].append(os.path.basename(fp)), _pump(0.01) and self._after_event()))
        bt.task_error.connect(lambda fp, e: self.rec["errors"].append(os.path.basename(fp)))
        bt.task_cancelled.connect(lambda fp: self.rec["cancelled"].append(os.path.basename(fp)))
        bt.task_paused.connect(lambda fp: (self.rec["paused"].append(os.path.basename(fp)), _pump(0.01) and self._after_event()))

    def _after_event(self):
        # 真实应用里 task_paused 被页面自己的槽接收（on_task_paused 刷新按钮）；这里无需额外动作
        return True

    def rows(self):
        return {self.w.task_table.item(r, 0).text(): self.w.task_table.item(r, 2).text() for r in range(self.w.task_table.rowCount())}

    def close(self):
        try:
            self.w.batch_thread.stop_all()
        finally:
            self._cfg.batch_max_concurrent.value = self._old_conc


@pytest.fixture
def ui_batch(monkeypatch, isolated_appdata, tmp_path):
    h = _UIHarness(monkeypatch, kind="batch")
    yield h
    h.close()


@pytest.fixture
def ui_auto(monkeypatch, isolated_appdata, tmp_path):
    h = _UIHarness(monkeypatch, kind="auto")
    yield h
    h.close()


def _mk_media(tmp_path, n=3, prefix="auto"):
    root = tmp_path / f"watch_{prefix}"
    root.mkdir(exist_ok=True)
    paths = []
    for i in range(n):
        p = root / f"long_{prefix}_{i}.mp4" if i == 0 else root / f"{prefix}_{i}.mp4"
        p.write_bytes(b"v")
        paths.append(str(p))
    return root, paths


class TestBatchPagePauseButton:
    def test_button_exists_left_of_start_with_pause_icon(self, ui_batch):
        w = ui_batch.w
        assert w.pause_btn.text() == "暂停处理"
        assert not w.pause_btn.icon().isNull()
        top = w.layout().itemAt(0).layout()
        widgets = [top.itemAt(i).widget() for i in range(top.count())]
        i_pause, i_start = widgets.index(w.pause_btn), widgets.index(w.start_all_btn)
        assert i_pause == i_start - 1
        assert [x for x in widgets if x is not None and x.text() == "暂停处理"] == [w.pause_btn]
        assert w.pause_btn.isEnabled() is True  # 无自动开始开关 → 一直可用
        assert w.start_all_btn.text() == "开始处理"

    def test_pause_button_stops_running_tasks_then_start_continues(self, ui_batch, tmp_path):
        h = ui_batch
        w = h.w
        root, paths = _mk_media(tmp_path, 4)
        w.add_files(paths)
        assert w.task_table.rowCount() == 4
        assert all(s == "等待中" for s in h.rows().values())
        w.start_all_btn.click()
        assert _pump(2.0, until=lambda: h.state["now"] == 2), (h.state, h.rows(), h.rec)
        started_names = sorted(h.state["started"])
        all_names = [os.path.basename(p) for p in paths]
        assert len(started_names) == 2 and set(started_names) <= set(all_names), (started_names, all_names)
        running_names = started_names
        # 点「暂停处理」
        assert w.pause_btn.isEnabled() and w.pause_btn.text() == "暂停处理"
        w.pause_btn.click()
        assert _pump(5.0, until=lambda: sorted(h.rec["paused"]) == running_names), (h.rec, running_names, h.rows())
        _pump(0.4)
        rows = h.rows()
        for nm in running_names:
            assert rows[nm] == "已暂停", rows
        for nm in set(all_names) - set(running_names):
            assert rows[nm] == "等待中", rows
        assert h.state["now"] == 0
        assert h.rec["errors"] == [] and h.rec["cancelled"] == [] and h.rec["done"] == []
        # 按钮变为「已暂停」，开始按钮变「继续处理」
        assert w.pause_btn.text() == "已暂停" and w.start_all_btn.text() == "继续处理"
        assert w._paused is True and w.batch_thread.is_paused is True
        # 暂停保持：不派发新任务
        assert not _pump(0.7, until=lambda: h.state["now"] > 0)
        # 点「继续处理」→ 全部继续并完成
        w.start_all_btn.click()
        assert w._paused is False and w.batch_thread.is_paused is False
        assert w.pause_btn.text() == "暂停处理" and w.start_all_btn.text() == "开始处理"
        assert _pump(15.0, until=lambda: len(h.rec["done"]) == 4), (h.rec, h.rows())
        rows = h.rows()
        assert all(s == "已完成" for s in rows.values()), rows
        assert h.rec["errors"] == [] and h.rec["cancelled"] == []

    def test_pause_with_no_tasks_is_harmless(self, ui_batch):
        w = ui_batch.w
        w.pause_btn.click()  # 无任务：提示、不进入暂停态
        assert w._paused is False and w.batch_thread.is_paused is False
        assert w.pause_btn.text() == "暂停处理" and w.start_all_btn.text() == "开始处理"

    def test_clear_list_resets_pause_state(self, ui_batch, tmp_path):
        h = ui_batch
        w = h.w
        root, paths = _mk_media(tmp_path, 2)
        w.add_files(paths)
        w.start_all_btn.click()
        assert _pump(0.8, until=lambda: h.state["now"] >= 1)
        w.pause_btn.click()
        assert _pump(4.0, until=lambda: len(h.rec["paused"]) >= 1)
        w.clear_tasks()
        _pump(0.3)
        assert w._paused is False and w.batch_thread.is_paused is False
        assert w.pause_btn.text() == "暂停处理" and w.start_all_btn.text() == "开始处理"
        assert w.task_table.rowCount() == 0


class TestAutoBatchPagePauseButton:
    def test_structure_and_enable_rule(self, ui_auto, tmp_path):
        h = ui_auto
        w = h.w
        top = w.layout().itemAt(0).layout()
        widgets = [top.itemAt(i).widget() for i in range(top.count())]
        assert widgets.index(w.auto_start_btn) + 1 == widgets.index(w.pause_btn) == widgets.index(w.start_all_btn) - 1
        # 只有这一个暂停按钮（不会出现基类的那个重复按钮）
        assert [x for x in widgets if x is not None and x.text() == "暂停处理"] == [w.pause_btn]
        assert w.pause_btn.text() == "暂停处理"
        # 自动开始关闭（默认）→ 暂停处理可用
        assert w.auto_start_btn.isChecked() is False
        assert w.pause_btn.isEnabled() is True
        # 打开自动开始 → 暂停处理不可用
        w.auto_start_btn.setChecked(True)
        _pump(0.1)
        assert w.pause_btn.isEnabled() is False
        assert "自动开始" in w.pause_btn.toolTip()
        # 关闭自动开始 → 重新可用
        w.auto_start_btn.setChecked(False)
        _pump(0.1)
        assert w.pause_btn.isEnabled() is True
        # 禁用期间点击无效（不会把调度器切到暂停态）
        w.auto_start_btn.setChecked(True)
        _pump(0.1)
        w.pause_btn.click()
        _pump(0.1)
        assert w._paused is False and w.batch_thread.is_paused is False
        w.auto_start_btn.setChecked(False)
        _pump(0.1)

    def test_auto_start_tasks_can_be_paused_after_auto_start_is_turned_off(self, ui_auto, tmp_path):
        """核心需求：自动开始添加/启动的任务，在自动开始关闭后，也能被「暂停处理」停下。"""
        h = ui_auto
        w = h.w
        root, paths = _mk_media(tmp_path, 3, prefix="autostart")
        # 先让页面知道有监听文件夹（手动加入；默认自动开始关，所以只列不跑）
        w.add_folders([str(root)])
        _pump(0.2)
        assert w.task_table.rowCount() == 3
        assert h.state["now"] == 0 and w.pause_btn.isEnabled() is True
        # 打开自动开始 → 自动开始把任务加进来并开始运行；暂停按钮立刻不可用
        w.auto_start_btn.setChecked(True)
        assert _pump(2.0, until=lambda: h.state["now"] == 2), h.state
        assert w.pause_btn.isEnabled() is False
        started = list(h.state["started"])
        all_names = [os.path.basename(p) for p in paths]
        # 并发上限默认取设置（测试里是 2）：自动开始立刻派发了 2 个任务，且都是自动开始加入的（文件名以 autostart 开头）
        assert len(started) == 2 and set(started) <= set(all_names), (started, all_names)
        assert all(n.startswith("autostart_") for n in started), started
        # 关闭自动开始 → 暂停按钮可用
        w.auto_start_btn.setChecked(False)
        _pump(0.2)
        assert w.pause_btn.isEnabled() is True
        # 点「暂停处理」→ 自动开始加进来的任务（含正在跑的）全部停下
        w.pause_btn.click()
        assert _pump(4.0, until=lambda: sorted(h.rec["paused"]) == sorted(started)), (h.rec, h.state, h.rows(), started)
        _pump(0.4)
        rows = h.rows()
        assert h.state["now"] == 0
        assert all(rows[os.path.basename(p)] == "已暂停" for p in paths if os.path.basename(p) in started), rows
        not_started = [p for p in paths if os.path.basename(p) not in started]
        assert len(not_started) >= 1 and all(rows[os.path.basename(p)] == "等待中" for p in not_started), rows
        assert h.rec["errors"] == [] and h.rec["cancelled"] == [] and h.rec["done"] == []
        assert w.pause_btn.text() == "已暂停" and w.start_all_btn.text() == "继续处理"
        assert "已暂停" in w.stats_label.text()
        # 暂停期间新文件出现：扫描照常列出来，但不会被处理
        (root / "new_while_paused.mp4").write_bytes(b"v")
        w.scan_now()
        _pump(0.8)
        assert h.state["now"] == 0
        assert w.task_table.rowCount() == 4 and h.rows()["new_while_paused.mp4"] == "等待中"
        # 点「继续处理」→ 暂停的 + 等待的 + 新出现的，全部继续并完成
        w.start_all_btn.click()
        assert w._paused is False and w.batch_thread.is_paused is False
        assert _pump(20.0, until=lambda: len(h.rec["done"]) == 4), (h.rec, h.rows(), h.state)
        assert all(s == "已完成" for s in h.rows().values()), h.rows()
        assert h.rec["errors"] == [] and h.rec["cancelled"] == []
        assert w.pause_btn.text() == "暂停处理" and w.start_all_btn.text() == "开始处理"
        assert "已暂停" not in w.stats_label.text()

    def test_manual_start_tasks_pause_and_resume(self, ui_auto, tmp_path):
        h = ui_auto
        w = h.w
        root, paths = _mk_media(tmp_path, 2, prefix="manual")
        w.add_folders([str(root)])
        _pump(0.2)
        w.start_all_btn.click()  # 手动开始（自动开始保持关闭）
        assert _pump(1.0, until=lambda: h.state["now"] == 2)
        assert w.pause_btn.isEnabled() is True
        w.pause_btn.click()
        assert _pump(4.0, until=lambda: len(h.rec["paused"]) == 2)
        _pump(0.3)
        assert all(s == "已暂停" for s in h.rows().values())
        assert h.state["now"] == 0
        # 再点一次「已暂停」按钮 = 恢复
        w.pause_btn.click()
        assert w._paused is False
        assert _pump(12.0, until=lambda: len(h.rec["done"]) == 2)
        assert all(s == "已完成" for s in h.rows().values())

    def test_turning_auto_start_on_while_paused_resumes_and_takes_over(self, ui_auto, tmp_path):
        h = ui_auto
        w = h.w
        root, paths = _mk_media(tmp_path, 2, prefix="takeover")
        w.add_folders([str(root)])
        _pump(0.2)
        w.start_all_btn.click()
        assert _pump(1.0, until=lambda: h.state["now"] == 2)
        w.pause_btn.click()
        assert _pump(4.0, until=lambda: len(h.rec["paused"]) == 2)
        # 在暂停状态下直接打开自动开始：先恢复，然后由自动开始接管，暂停按钮重新变灰
        w.auto_start_btn.setChecked(True)
        _pump(0.3)
        assert w._paused is False and w.batch_thread.is_paused is False
        assert w.pause_btn.isEnabled() is False
        assert _pump(12.0, until=lambda: len(h.rec["done"]) == 2), (h.rec, h.rows())
        assert all(s == "已完成" for s in h.rows().values())
