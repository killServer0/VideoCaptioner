"""r13：单任务/批量任务普通报错自动重试 3 次、看门狗与父进程同生命周期、中断续跑加固。"""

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


def _qapp():
    global _QT_APP
    if _QT_APP is None:
        pytest.importorskip("PyQt5")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication

        _QT_APP = QApplication.instance() or QApplication([])
    return _QT_APP


_QT_APP = None


def _pump(seconds: float, until=None) -> bool:
    app = _qapp()
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until is not None and until()


@pytest.fixture(autouse=True)
def _iso(tmp_path, monkeypatch):
    import videocaptioner.config as C

    monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
    monkeypatch.setenv("VIDEOCAPTIONER_NO_WATCHDOG", "1")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    yield


# --------------------------------------------------------------------------- r13.1 策略常量
class TestPolicy:
    def test_max_task_retries_is_three(self):
        from videocaptioner.core.utils import task_retry

        assert task_retry.MAX_TASK_RETRIES == 3
        assert task_retry.TASK_RETRY_DELAY_SECONDS == 1.0
        msg = task_retry.retry_message(2, "timeout")
        assert "第 2/3 次" in msg and "timeout" in msg

    def test_batch_task_defaults(self):
        from videocaptioner.core.entities import BatchTaskType
        from videocaptioner.ui.thread.batch_process_thread import BatchTask

        t = BatchTask(r"C:\v\a.mp4", BatchTaskType.TRANSCRIBE)
        assert t.max_retries == 3 and t.retries_used == 0 and not t.retry_pending


# --------------------------------------------------------------------------- r13.2 批量任务报错重试
def _make_retry_fakes(fail_plan):
    """fail_plan: {name: [error_or_None, ...]} -> 每次启动取一个；None 表示成功。work 时长很短。"""
    from PyQt5.QtCore import QThread, pyqtSignal

    state = {"starts": {}, "seq": {}, "max": 0, "now": 0, "lock": threading.Lock()}

    class Base(QThread):
        progress = pyqtSignal(int, str)
        error = pyqtSignal(str)
        finished_event = None

        def __init__(self, task):
            super().__init__()
            self.task = task

        def _name(self):
            return os.path.basename(getattr(self.task, "file_path", "") or getattr(self.task, "video_path", "") or "?")

        def _next_outcome(self):
            name = self._name()
            with state["lock"]:
                state["starts"][name] = state["starts"].get(name, 0) + 1
                seq = state["seq"].setdefault(name, 0)
                state["seq"][name] = seq + 1
                plan = fail_plan.get(name, [])
            return plan[seq] if seq < len(plan) else None

    class FakeTx(Base):
        finished = pyqtSignal(object)

        def run(self):
            with state["lock"]:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            try:
                time.sleep(0.02)
                outcome = self._next_outcome()
                if outcome is None:
                    out = getattr(self.task, "output_path", None) or (getattr(self.task, "file_path", "") + ".srt")
                    self.task.output_path = out
                    try:
                        Path(out).write_text("1\\n00:00:00,000 --> 00:00:01,000\\nhi\\n", encoding="utf-8")
                    except OSError:
                        pass
                    self.finished.emit(self.task)
                else:
                    self.error.emit(outcome)
            finally:
                with state["lock"]:
                    state["now"] -= 1

    class FakeSub(Base):
        finished = pyqtSignal(str, str)

        def run(self):
            time.sleep(0.02)
            outcome = self._next_outcome()
            if outcome is None:
                self.finished.emit(getattr(self.task, "video_path", None) or "", getattr(self.task, "output_path", "") or (getattr(self.task, "subtitle_path", "") + ".ass"))
            else:
                self.error.emit(outcome)

    class FakeSyn(Base):
        finished = pyqtSignal(object)

        def run(self):
            time.sleep(0.02)
            outcome = self._next_outcome()
            if outcome is None:
                self.finished.emit(self.task)
            else:
                self.error.emit(outcome)

    return state, FakeTx, FakeSub, FakeSyn


class _Factory:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.created = {"transcribe": [], "subtitle": [], "synthesis": []}

    def create_transcribe_task(self, file_path, need_next_task=False, task_id=None):
        t = type("T", (), {})()
        t.file_path = file_path
        out = self.tmp / (Path(file_path).stem + ".transcribe.srt")
        t.output_path = str(out)
        self.created["transcribe"].append(file_path)
        return t

    def create_subtitle_task(self, file_path, video_path=None, need_next_task=False, task_id=None):
        t = type("T", (), {})()
        t.subtitle_path = file_path
        t.video_path = video_path
        t.output_path = str(self.tmp / (Path(file_path).stem + ".out.srt"))
        self.created["subtitle"].append(file_path)
        return t

    def create_synthesis_task(self, video_path, subtitle_path, need_next_task=False, task_id=None):
        t = type("T", (), {})()
        t.video_path = video_path
        t.subtitle_path = subtitle_path
        t.output_path = str(self.tmp / ("final-" + Path(video_path).name + ".mp4"))
        self.created["synthesis"].append(video_path)
        return t


@pytest.fixture
def sched(monkeypatch, tmp_path):
    _qapp()
    import videocaptioner.ui.thread.batch_process_thread as bpt

    def _make(fail_plan, retry_delay=0.02):
        state, FakeTx, FakeSub, FakeSyn = _make_retry_fakes(fail_plan)
        monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
        monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
        monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
        s = bpt.BatchProcessThread()
        s.BatchTask = bpt.BatchTask  # 测试便捷别名
        s.factory = _Factory(tmp_path)
        s._retry_delay = retry_delay
        rec = {"done": [], "errors": [], "cancelled": [], "progress": []}
        s.task_completed.connect(lambda fp: rec["done"].append(os.path.basename(fp)))
        s.task_error.connect(lambda fp, e: rec["errors"].append((os.path.basename(fp), e)))
        s.task_cancelled.connect(lambda fp: rec["cancelled"].append(os.path.basename(fp)))
        s.task_progress.connect(lambda fp, p, m: rec["progress"].append((os.path.basename(fp), p, m)))
        return s, state, rec
    yield _make


class TestBatchErrorRetry:
    def test_transient_errors_retried_then_succeeds(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType

        s, state, rec = sched({"a.mp4": ["err1", "err2", None]})
        try:
            s.add_task(s.BatchTask(r"C:\v\a.mp4", BatchTaskType.TRANSCRIBE))
            assert _pump(8.0, until=lambda: len(rec["done"]) == 1), (rec, state)
            _pump(0.2)
            assert rec["done"] == ["a.mp4"] and not rec["errors"]
            task = s.current_tasks[r"C:\v\a.mp4"]
            assert task.status == BatchTaskStatus.COMPLETED and task.retries_used == 2
            assert state["starts"]["a.mp4"] == 3
            # 进度里出现两条重试提示
            msgs = [m for _, _, m in rec["progress"] if "重试" in str(m) or "正在重试" in str(m)]
            assert any("第 1/3 次" in str(m) for m in msgs) and any("第 2/3 次" in str(m) for m in msgs), msgs
        finally:
            s.stop_all()

    def test_always_failing_attempted_exactly_four_times(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType

        s, state, rec = sched({"bad.mp4": ["boom"] * 10})
        try:
            s.add_task(s.BatchTask(r"C:\v\bad.mp4", BatchTaskType.TRANSCRIBE))
            assert _pump(10.0, until=lambda: len(rec["errors"]) == 1), (rec, state)
            _pump(1.2)  # 确认不会再冒第 5 次
            assert state["starts"]["bad.mp4"] == 4, state["starts"]
            task = s.current_tasks[r"C:\v\bad.mp4"]
            assert task.status == BatchTaskStatus.FAILED and task.retries_used == 3
            assert rec["errors"] == [("bad.mp4", "boom")]
            assert rec["done"] == []
            # 最后一次错误是错误原文
            assert task.error_message == "boom"
        finally:
            s.stop_all()

    def test_retry_from_failed_stage_only(self, sched):
        """全流程：转录成功→字幕第一次失败 → 重试只重跑字幕（+合成），不重跑转录。"""
        from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType

        s, state, rec = sched({"a.mp4": [None, "sub-boom", None, None]})
        try:
            s.add_task(s.BatchTask(r"C:\v\a.mp4", BatchTaskType.FULL_PROCESS))
            assert _pump(10.0, until=lambda: len(rec["done"]) == 1), (rec, state)
            task = s.current_tasks[r"C:\v\a.mp4"]
            assert task.status == BatchTaskStatus.COMPLETED and task.retries_used == 1
            assert state["starts"]["a.mp4"] == 4  # 转录1 + 字幕2 + 合成1
            assert len(s.factory.created["transcribe"]) == 1  # 转录没有重跑
            assert len(s.factory.created["subtitle"]) == 2   # 仅字幕重跑一轮
            assert len(s.factory.created["synthesis"]) == 1  # 首次字幕失败前还没到合成，之后合成只跑一次
        finally:
            s.stop_all()

    def test_cancel_during_retry_wait_never_restarts(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType

        s, state, rec = sched({"a.mp4": ["bad"] * 10}, retry_delay=2.0)
        try:
            s.add_task(s.BatchTask(r"C:\v\a.mp4", BatchTaskType.TRANSCRIBE))
            assert _pump(5.0, until=lambda: state["starts"].get("a.mp4", 0) >= 1)
            _pump(0.25)
            assert s.current_tasks[r"C:\v\a.mp4"].retry_pending is True
            s.stop_task(r"C:\v\a.mp4")
            _pump(0.3)
            assert s.current_tasks[r"C:\v\a.mp4"].status == BatchTaskStatus.CANCELLED
            assert rec["errors"] == []
            assert _pump(2.4, until=lambda: False) is False
            assert state["starts"]["a.mp4"] == 1, state["starts"]
        finally:
            s.stop_all()

    def test_stop_all_clears_pending_retries(self, sched):
        from videocaptioner.core.entities import BatchTaskType

        s, state, rec = sched({"a.mp4": ["bad"] * 10}, retry_delay=5.0)
        s.add_task(s.BatchTask(r"C:\v\a.mp4", BatchTaskType.TRANSCRIBE))
        assert _pump(5.0, until=lambda: state["starts"].get("a.mp4", 0) >= 1)
        _pump(0.2)
        s.stop_all()
        assert not s._retry_queue
        _pump(0.2)
        assert state["starts"]["a.mp4"] == 1

    def test_retry_keeps_task_running_and_does_not_free_slot(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType

        s, state, rec = sched({"bad.mp4": ["bad"] * 10, "b.mp4": [None]}, retry_delay=0.3)
        s.max_concurrent_tasks = 1
        try:
            s.add_task(s.BatchTask(r"C:\v\bad.mp4", BatchTaskType.TRANSCRIBE))
            s.add_task(s.BatchTask(r"C:\v\b.mp4", BatchTaskType.TRANSCRIBE))
            assert _pump(5.0, until=lambda: state["starts"].get("bad.mp4", 0) >= 1)
            _pump(0.1)
            task = s.current_tasks[r"C:\v\bad.mp4"]
            assert task.status == BatchTaskStatus.RUNNING and task.retry_pending
            assert "b.mp4" not in state["starts"]  # 重试占着槽位，b 不会趁空插队
            assert _pump(10.0, until=lambda: len(rec["done"]) == 1 and len(rec["errors"]) == 1)
            assert state["starts"]["bad.mp4"] == 4
            assert rec["done"] == ["b.mp4"] and rec["errors"] == [("bad.mp4", "bad")]
        finally:
            s.stop_all()


# --------------------------------------------------------------------------- r13.3 单任务流水线报错重试
class _FakeSignal:
    def __init__(self, parent):
        self.parent = parent
        self.cbs = []

    def connect(self, cb):
        self.cbs.append(cb)

    def disconnect(self):
        self.cbs.clear()

    def emit(self, *args):
        for cb in list(self.cbs):
            cb(*args)


class _FakeTimer:
    def __init__(self):
        self.timeout = _FakeSignal(self)
        self.started = []
        self.stopped = 0

    def setSingleShot(self, flag):
        self.single = flag

    def start(self, ms):
        self.started.append(ms)

    def stop(self):
        self.stopped += 1

    def fire(self):
        self.timeout.emit()


class _FakeThread:
    def __init__(self, name):
        self.name = name
        self.error = _FakeSignal(self)
        self.finished = _FakeSignal(self)

    def fail(self, msg="boom"):
        self.error.emit(msg)

    def finish(self, *args):
        self.finished.emit(*args)


class _FakeCard:
    def __init__(self, iface):
        self.iface = iface
        self.transcript_thread = None


class _FakeTranscriptionIface:
    def __init__(self):
        self.card = _FakeCard(self)
        self.starts = 0
        self.fail_plan = []
        self.latest = None

    @property
    def video_info_card(self):
        return self.card

    def process(self):
        self.starts += 1
        self.latest = _FakeThread("transcribe")
        self.card.transcript_thread = self.latest
        return self.latest


class _FakeSubIface:
    def __init__(self):
        self.starts = 0
        self.latest = None
        self.busy = False

    def _is_processing(self):
        return self.busy

    def process(self):
        self.starts += 1
        self.latest = _FakeThread("subtitle")
        self.subtitle_optimization_thread = self.latest
        return self.latest


class _FakeSynIface:
    def __init__(self):
        self.starts = 0
        self.latest = None

    def process(self):
        self.starts += 1
        self.latest = _FakeThread("synthesis")
        self.video_synthesis_thread = self.latest
        return self.latest


def _home_harness(monkeypatch, job_id="single-abc", stage="transcribe"):
    from videocaptioner.ui.view.home_interface import HomeInterface

    h = HomeInterface.__new__(HomeInterface)
    h._single_job_id = job_id
    h._single_task_id = None
    h._single_original_file = "orig.mp4"
    h._single_transcript_path = ""
    h._single_retries_used = 0
    h._single_retry_stage = ""
    h._single_retry_delay = 0.001
    h._single_retry_timer = None
    timer = _FakeTimer()
    monkeypatch.setattr(h, "_single_retry_timer_obj", lambda: timer)
    h.transcription_interface = _FakeTranscriptionIface()
    h.subtitle_optimization_interface = _FakeSubIface()
    h.video_synthesis_interface = _FakeSynIface()
    return h, timer


class TestSingleTaskRetry:
    def test_transcribe_errors_retried_three_times_then_done(self, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        jid = "single-t1"
        jj.begin_job(jid, jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "orig.mp4", "original_file": "orig.mp4"})
        h, timer = _home_harness(monkeypatch, jid)
        h._on_single_stage_error(jid, "transcribe")
        assert h._single_retries_used == 1 and timer.started and timer.started[-1] >= 10
        # 第一次重试启动
        timer.fire()
        assert h.transcription_interface.starts == 1
        t1 = h.transcription_interface.card.transcript_thread
        assert t1 is not None and t1.error.cbs, "重试启动的新线程必须挂上错误处理"
        # 任务在重试期间仍 running
        assert jj.get_job(jid).status == "running"
        # 重试第 2、3 次
        t1.fail("e1")
        assert h._single_retries_used == 2
        timer.fire()
        t2 = h.transcription_interface.card.transcript_thread
        assert h.transcription_interface.starts == 2
        t2.fail("e2")
        assert h._single_retries_used == 3
        timer.fire()
        assert h.transcription_interface.starts == 3
        assert h.transcription_interface.card.transcript_thread is not None
        # 第 3 次重试成功完成 → job 标 done
        h._complete_single_job(jid)
        assert jj.get_job(jid).status == "done"
        assert h._single_job_id is None and h._single_retries_used == 0

    def test_single_task_four_failures_fail_final(self, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        jid = "single-t2"
        jj.begin_job(jid, jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "orig.mp4"})
        h, timer = _home_harness(monkeypatch, jid)
        h._on_single_stage_error(jid, "transcribe")  # 第1次失败 → 重试1
        timer.fire()
        t = h.transcription_interface.card.transcript_thread
        t.fail("x1")  # 第2次失败 → 重试2
        timer.fire()
        assert h._single_retries_used == 2 and timer.started[-1] >= 10
        h.transcription_interface.card.transcript_thread.fail("x2")  # 第3次失败 → 重试3
        timer.fire()
        assert h.transcription_interface.starts == 3
        h.transcription_interface.card.transcript_thread.fail("x3")  # 第4次失败 → 预算用尽，最终失败
        assert h._single_retries_used == 0
        assert h._single_job_id is None
        assert jj.get_job(jid).status == "failed"
        # 最终失败后不再排重试
        before = len(timer.started)
        h._on_single_stage_error(jid, "transcribe")
        assert len(timer.started) == before

    def test_subtitle_stage_retries_from_subtitle_without_touching_transcribe(self, monkeypatch):
        jid = "single-t3"
        h, timer = _home_harness(monkeypatch, jid)
        h.subtitle_optimization_interface.busy = True  # 上一轮还在收尾 → 不重复启动，直到空闲
        h._on_single_stage_error(jid, "subtitle")
        timer.fire()
        assert h.subtitle_optimization_interface.starts == 0, "busy 时应等待，不算新尝试"
        assert h._single_retries_used == 1
        h.subtitle_optimization_interface.busy = False
        timer.fire()
        assert h.subtitle_optimization_interface.starts == 1
        assert h.transcription_interface.starts == 0
        thread = h.subtitle_optimization_interface.subtitle_optimization_thread
        assert thread is not None
        thread.fail("llm 429")
        assert h._single_retries_used == 2
        timer.fire()
        assert h.subtitle_optimization_interface.starts == 2
        h.subtitle_optimization_interface.subtitle_optimization_thread.fail("llm 429 again")
        assert h._single_retries_used == 3
        timer.fire()
        assert h.subtitle_optimization_interface.starts == 3

    def test_synthesis_retry_rehooked_and_completion_marks_done(self, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        jid = "single-t4"
        jj.begin_job(jid, jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "orig.mp4"})
        h, timer = _home_harness(monkeypatch, jid)
        h._on_single_stage_error(jid, "synthesis")
        timer.fire()
        assert h.video_synthesis_interface.starts == 1
        t = h.video_synthesis_interface.video_synthesis_thread
        assert t.finished.cbs, "重试启动的合成线程必须挂上完成处理（finished）"
        t.fail("ffmpeg broken pipe")
        assert h._single_retries_used == 2
        timer.fire()
        t2 = h.video_synthesis_interface.video_synthesis_thread
        assert t2 is not t and h.video_synthesis_interface.starts == 2
        t2.finish(None)
        assert jj.get_job(jid).status == "done"

    def test_stale_job_id_error_ignored(self, monkeypatch):
        h, timer = _home_harness(monkeypatch, "single-new")
        h._on_single_stage_error("single-old", "transcribe")
        assert not timer.started and h._single_retries_used == 0

    def test_start_failure_also_retries(self, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        jid = "single-t5"
        jj.begin_job(jid, jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "orig.mp4"})
        h, timer = _home_harness(monkeypatch, jid)
        calls = {"n": 0}
        orig_process = h.transcription_interface.process

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("cannot start thread")
            return orig_process()

        h.transcription_interface.process = flaky
        h._on_single_stage_error(jid, "transcribe")
        timer.fire()  # 第一次重试启动抛异常 → 计一次失败，再排一次重试
        assert h._single_retries_used == 2 and calls["n"] == 1
        timer.fire()
        assert calls["n"] == 2 and h.transcription_interface.latest is not None


# --------------------------------------------------------------------------- r13.4 看门狗同生命周期
class TestWatchdogSameLifetime:
    def test_default_has_no_timeout(self):
        from videocaptioner.core.utils import watchdog as wd

        assert wd.WATCHDOG_MAX_SECONDS is None

    def test_alive_parent_keeps_watchdog_running_beyond_12_hours(self, monkeypatch):
        """模拟父进程活着、时间已过去 13 小时（旧实现 12h 就会退出）：看门狗必须继续守。"""
        import psutil

        from videocaptioner.core.utils import watchdog as wd

        class LiveProc:
            def is_running(self):
                return True

            def wait(self, timeout=None):
                raise psutil.TimeoutExpired(timeout)

            def returncode(self):
                return None

            def children(self, recursive=False):
                return []

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: LiveProc())
        clock = {"t": 0.0}
        monkeypatch.setattr(wd.time, "monotonic", lambda: clock["t"])
        ticks = {"n": 0}

        def fake_sleep(sec):
            ticks["n"] += 1
            clock["t"] += 13 * 3600 / 6  # 6 次 tick 越过 13 小时
            if ticks["n"] >= 6:
                raise StopIteration("checks done: still watching after 13h")

        monkeypatch.setattr(wd.time, "sleep", fake_sleep)
        with pytest.raises(StopIteration, match="still watching after 13h"):
            wd.run_watchdog(1234, "exe", poll_seconds=0.01)
        assert ticks["n"] == 6

    def test_explicit_max_seconds_still_supported_for_tests(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import watchdog as wd

        class LiveProc:
            def is_running(self):
                return True

            def wait(self, timeout=None):
                raise psutil.TimeoutExpired(timeout)

            def children(self, recursive=False):
                return []

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: LiveProc())
        clock = {"t": 0.0}
        monkeypatch.setattr(wd.time, "monotonic", lambda: clock["t"])
        monkeypatch.setattr(wd.time, "sleep", lambda sec: clock.__setitem__("t", clock["t"] + 1.0))
        assert wd.run_watchdog(1234, "exe", poll_seconds=0.01, max_seconds=3.5) == 0

    def test_gui_spawn_uses_no_timeout_by_default_and_cli_watchdog_unchanged(self, monkeypatch):
        import videocaptioner.core.utils.watchdog as wd
        import videocaptioner.ui.main  # noqa: F401  (import correctness)
        from videocaptioner.cli import main as cli_main

        seen = {}

        def fake_run(parent_pid, app_exe, resume=True, poll_seconds=1.0, max_seconds=wd.WATCHDOG_MAX_SECONDS, jobs_mode="gui", pid_file_name="watchdog.pid"):
            seen.update(pid=parent_pid, resume=resume, max_seconds=max_seconds, poll=poll_seconds)
            return 0

        monkeypatch.setattr(wd, "run_watchdog", fake_run)
        assert cli_main.main(["watchdog", "--parent-pid", "99", "--poll", "0.25"]) == 0
        assert seen["pid"] == 99 and seen["resume"] is True and seen["max_seconds"] is None and seen["poll"] == 0.25


# --------------------------------------------------------------------------- r13.5 中断续跑加固
class TestSingleResumeHookup:
    """恢复后的单任务同样要挂上重试；否则拉起后的任务再报错就直接失败。"""

    def _scripted_interfaces(self):
        class Iface:
            def __init__(self, name):
                self.name = name
                self.starts = 0
                self.thread = None

            def process(self):
                self.starts += 1

            def set_task(self, t):
                self.task = t

        class HomeStub:
            pass

        h = HomeStub()
        h.starts = {}
        h._single_job_id = None
        h._single_task_id = None
        h._single_original_file = ""
        h._single_transcript_path = ""
        h._single_retries_used = 0
        h._single_retry_stage = ""
        h._single_retry_delay = 0.001
        h._single_retry_timer = None
        return h

    def _build(self, monkeypatch, tmp_path):
        import videocaptioner.ui.view.home_interface as hi

        created = {}

        class FakeFactory:
            @staticmethod
            def create_transcribe_task(file_path, need_next_task=False, task_id=None):
                t = type("T", (), {})()
                t.file_path = file_path
                t.output_path = str(tmp_path / "t.srt")
                t.need_next_task = need_next_task
                return t

            @staticmethod
            def create_subtitle_task(file_path, video_path=None, need_next_task=False, task_id=None):
                t = type("T", (), {})()
                t.subtitle_path = file_path
                t.video_path = video_path
                t.output_path = str(tmp_path / "t.ass")
                t.need_next_task = need_next_task
                return t

            @staticmethod
            def create_synthesis_task(video_path, subtitle_path, need_next_task=False, task_id=None):
                t = type("T", (), {})()
                t.video_path = video_path
                t.subtitle_path = subtitle_path
                t.output_path = str(tmp_path / "out.mp4")
                t.need_next_task = need_next_task
                return t

        monkeypatch.setattr(hi, "TaskFactory", FakeFactory)

        class W:
            def setCurrentWidget(self, w):
                created["current"] = w

            def setCurrentItem(self, *a):
                pass

        class FakeTransIface:
            def __init__(self):
                self.processed = 0

            def set_task(self, t):
                self.task = t

            def process(self):
                self.processed += 1
                self.video_info_card = _FakeCard(self)
                self.video_info_card.transcript_thread = _FakeThread("transcribe")
                self.thread_created = self.video_info_card.transcript_thread

        class FakeSubIface:
            def __init__(self):
                self.processed = 0

            def _is_processing(self):
                return False

            def set_task(self, t):
                self.task = t

            def process(self):
                self.processed += 1
                self.subtitle_optimization_thread = _FakeThread("subtitle")

        class FakeSynIface:
            def __init__(self):
                self.processed = 0

            def set_task(self, t):
                self.task = t

            def process(self):
                self.processed += 1
                self.video_synthesis_thread = _FakeThread("synthesis")

        from videocaptioner.ui.view.home_interface import HomeInterface

        h = HomeInterface.__new__(HomeInterface)
        h._single_job_id = None
        h._single_task_id = None
        h._single_original_file = ""
        h._single_transcript_path = ""
        h._single_retries_used = 0
        h._single_retry_stage = ""
        h._single_retry_delay = 0.001
        h._single_retry_timer = None
        h._current_task_id = None
        h.stackedWidget = W()
        h.pivot = W()
        h.transcription_interface = FakeTransIface()
        h.subtitle_optimization_interface = FakeSubIface()
        h.video_synthesis_interface = FakeSynIface()
        timer = _FakeTimer()
        monkeypatch.setattr(h, "_single_retry_timer_obj", lambda: timer)
        return h, timer

    def test_resume_synthesis_stage_retries_on_error(self, monkeypatch, tmp_path):
        from videocaptioner.core.utils import job_journal as jj

        vid = tmp_path / "in.mp4"
        vid.write_bytes(b"v")
        sub = tmp_path / "s.ass"
        sub.write_text("x", encoding="utf-8")
        h, timer = self._build(monkeypatch, tmp_path)
        jj.begin_job("single-r1", jj.KIND_SINGLE, jj.STAGE_SYNTHESIS, {
            "file_path": str(tmp_path / "t.srt"), "original_file": str(vid), "video_path": str(vid),
            "subtitle_path": str(sub), "task_id": "TID1",
        })
        job = jj.pending_jobs()[0]
        assert h.resume_job(job) is True
        assert h.video_synthesis_interface.processed == 1 and h._single_job_id == "single-r1"
        t = h.video_synthesis_interface.video_synthesis_thread
        assert t.error.cbs, "恢复后的合成线程必须挂上错误处理"
        t.error.emit("ffmpeg failed")
        assert h._single_retries_used == 1 and timer.started
        timer.fire()
        assert h.video_synthesis_interface.processed == 2
        # 成功后完成 → 日志 done
        h.video_synthesis_interface.video_synthesis_thread.finished.emit(None)
        assert jj.get_job("single-r1").status == "done"

    def test_resume_subtitle_stage_retries_on_error(self, monkeypatch, tmp_path):
        from videocaptioner.core.utils import job_journal as jj

        vid = tmp_path / "in.mp4"
        vid.write_bytes(b"v")
        tr = tmp_path / "t.srt"
        tr.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
        h, timer = self._build(monkeypatch, tmp_path)
        jj.begin_job("single-r2", jj.KIND_SINGLE, jj.STAGE_SUBTITLE, {
            "file_path": str(tr), "original_file": str(vid), "video_path": str(vid), "task_id": "TID2",
        })
        job = jj.pending_jobs()[0]
        assert h.resume_job(job) is True
        t = h.subtitle_optimization_interface.subtitle_optimization_thread
        assert t.error.cbs
        t.error.emit("llm timeout")
        assert h._single_retries_used == 1 and timer.started
        timer.fire()
        assert h.subtitle_optimization_interface.processed == 2


class TestBatchResumeHardening:
    """批量续跑：阶段续跑只跑剩余阶段；中间产物缺失回退从头跑；日志阶段与恢复入口一致。"""

    def test_resume_from_subtitle_stage_runs_only_subtitle(self, sched):
        from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType
        from videocaptioner.core.utils import job_journal as jj

        s, state, rec = sched({})
        try:
            tr = s.factory.tmp / "prev_transcribe.srt"
            tr.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
            task = s.BatchTask(r"C:\v\a.mp4", BatchTaskType.FULL_PROCESS)
            task.resume_stage = jj.STAGE_SUBTITLE
            task.resume_payload = {"transcribe_output": str(tr)}
            s.add_task(task)
            assert _pump(10.0, until=lambda: len(rec["done"]) == 1), (rec, state)
            assert state["starts"]["a.mp4"] == 2  # subtitle + synthesis only
            assert s.factory.created["transcribe"] == []
            assert len(s.factory.created["subtitle"]) == 1 and len(s.factory.created["synthesis"]) == 1
            assert s.current_tasks[r"C:\v\a.mp4"].status == BatchTaskStatus.COMPLETED
        finally:
            s.stop_all()

    def test_resume_from_synthesis_stage_runs_only_synthesis(self, sched, tmp_path):
        from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType
        from videocaptioner.core.utils import job_journal as jj

        s, state, rec = sched({})
        try:
            vid = tmp_path / "v.mp4"
            vid.write_bytes(b"v")
            sub = tmp_path / "s.ass"
            sub.write_text("x", encoding="utf-8")
            task = s.BatchTask(str(vid), BatchTaskType.FULL_PROCESS)
            task.resume_stage = jj.STAGE_SYNTHESIS
            task.resume_payload = {"video_path": str(vid), "subtitle_path": str(sub)}
            s.add_task(task)
            assert _pump(10.0, until=lambda: len(rec["done"]) == 1), (rec, state)
            assert state["starts"]["v.mp4"] == 1
            assert s.factory.created["transcribe"] == [] and s.factory.created["subtitle"] == []
            assert len(s.factory.created["synthesis"]) == 1
            assert s.current_tasks[str(vid)].status == BatchTaskStatus.COMPLETED
        finally:
            s.stop_all()

    def test_missing_intermediate_falls_back_to_full_restart(self, sched, tmp_path):
        from videocaptioner.core.entities import BatchTaskStatus, BatchTaskType
        from videocaptioner.core.utils import job_journal as jj

        s, state, rec = sched({})
        try:
            vid = tmp_path / "v2.mp4"
            vid.write_bytes(b"v")
            task = s.BatchTask(str(vid), BatchTaskType.FULL_PROCESS)
            task.resume_stage = jj.STAGE_SUBTITLE
            task.resume_payload = {"transcribe_output": str(tmp_path / "gone.srt")}  # 不存在
            s.add_task(task)
            assert _pump(10.0, until=lambda: len(rec["done"]) == 1), (rec, state)
            assert state["starts"]["v2.mp4"] == 3  # transcribe + subtitle + synthesis all over
            assert s.current_tasks[str(vid)].status == BatchTaskStatus.COMPLETED
        finally:
            s.stop_all()
