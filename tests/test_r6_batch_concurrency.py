"""r6: batch concurrency scheduler, cooperative cancellation, task context isolation.

All tests are offscreen-safe (no GPU / network): worker threads are replaced with fake QThreads
that honour the shared cancel Event exactly like the real TranscriptThread / SubtitleThread /
VideoSynthesisThread do.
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

_QT_APP = None


def _qapp():
    global _QT_APP
    if _QT_APP is None:
        pytest.importorskip("PyQt5")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        # 统一用 QApplication（与其它 GUI 测试共用同一个实例；混用 QCoreApplication 会崩）
        from PyQt5.QtWidgets import QApplication

        _QT_APP = QApplication.instance() or QApplication([])
    return _QT_APP


def _pump(seconds: float, until=None) -> bool:
    app = _qapp()
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until is not None and until()


# --------------------------------------------------------------------------- fakes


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
                self.progress.emit(0, "已取消")
                return None
            finally:
                clear_cancel_event()
                with state["lock"]:
                    state["now"] -= 1

    class FakeTx(Base):
        finished = pyqtSignal(object)

        def run(self):
            ok = self._work(0.5 if "slow" not in self._name() else 1.6, fail=("bad" in self._name()))
            if ok:
                self.task.output_path = (getattr(self.task, "file_path", "") or "") + ".srt"
                self.finished.emit(self.task)

    class FakeSub(Base):
        finished = pyqtSignal(str, str)

        def run(self):
            if self._work(0.35):
                self.finished.emit(getattr(self.task, "video_path", None) or "", (getattr(self.task, "subtitle_path", "") or "") + ".ass")

    class FakeSyn(Base):
        finished = pyqtSignal(object)

        def run(self):
            if self._work(0.35):
                self.finished.emit(self.task)

    return state, FakeTx, FakeSub, FakeSyn


class _FakeFactory:
    def create_transcribe_task(self, file_path, need_next_task=False, task_id=None):
        t = type("T", (), {})()
        t.file_path = file_path
        t.output_path = file_path + ".srt" if need_next_task else None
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
def scheduler(monkeypatch):
    _qapp()
    import videocaptioner.ui.thread.batch_process_thread as bpt
    from videocaptioner.ui.common.config import cfg

    state, FakeTx, FakeSub, FakeSyn = _make_fakes()
    monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
    monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
    monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
    old = cfg.batch_max_concurrent.value
    sched = bpt.BatchProcessThread()
    sched.factory = _FakeFactory()
    sched._cancel_grace = 5.0
    # r13：测试里把报错重试的间隔缩短到 0.05s（生产默认 1.0s），避免每个用例白等几秒
    sched._retry_delay = 0.05
    records = {"done": [], "errors": [], "cancelled": [], "progress": []}
    sched.task_completed.connect(lambda fp: records["done"].append(os.path.basename(fp)))
    sched.task_error.connect(lambda fp, e: records["errors"].append((os.path.basename(fp), e)))
    sched.task_cancelled.connect(lambda fp: records["cancelled"].append(os.path.basename(fp)))
    sched.task_progress.connect(lambda fp, p, m: records["progress"].append((os.path.basename(fp), p)))
    yield sched, state, records, bpt, cfg
    try:
        sched.stop_all()
    finally:
        cfg.batch_max_concurrent.value = old


def _add(sched, bpt, names, task_type):
    from videocaptioner.core.entities import BatchTaskType

    tt = getattr(BatchTaskType, task_type)
    tasks = []
    for n in names:
        t = bpt.BatchTask(rf"C:\v\{n}.mp4", tt)
        tasks.append(t)
        sched.add_task(t)
    return tasks


# --------------------------------------------------------------------------- tests


class TestConcurrencyLimits:
    def test_limits_and_clamp(self):
        from videocaptioner.ui.thread.batch_process_thread import (
            MAX_CONCURRENCY,
            MIN_CONCURRENCY,
            clamp_concurrency,
        )

        assert (MIN_CONCURRENCY, MAX_CONCURRENCY) == (1, 16)
        assert clamp_concurrency(0) == 1
        assert clamp_concurrency(-3) == 1
        assert clamp_concurrency("abc") == 1
        assert clamp_concurrency(None) == 1
        assert clamp_concurrency(8) == 8
        assert clamp_concurrency(16) == 16
        assert clamp_concurrency(17) == 16
        assert clamp_concurrency(1000) == 16
        assert clamp_concurrency("8") == 8

    def test_cfg_allows_more_than_8(self):
        from videocaptioner.ui.common.config import Config

        c = Config()
        assert c.batch_max_concurrent.validator.max == 16
        assert c.batch_max_concurrent.defaultValue == 1


class TestSchedulerConcurrency:
    def test_peak_matches_setting_and_all_complete(self, scheduler):
        from videocaptioner.core.entities import BatchTaskStatus

        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 4
        names = ["a", "b", "c", "d", "e", "f", "g", "h"]
        _add(sched, bpt, names, "FULL_PROCESS")
        assert sched.max_concurrent_tasks == 4

        _pump(0.8)
        running = [k for k, v in sched.current_tasks.items() if v.status == BatchTaskStatus.RUNNING]
        assert len(running) == 4
        assert state["max"] == 4

        assert _pump(15.0, until=lambda: len(rec["done"]) == len(names)), (rec["done"], rec["errors"])
        _pump(0.3)
        assert sorted(rec["done"]) == [f"{n}.mp4" for n in names]
        assert not rec["errors"], rec["errors"]
        assert state["max"] == 4
        assert state["now"] == 0
        # 全流程三个阶段都真的跑过（每个任务 transc→subtitle→synth）
        assert len(state["started"]) == len(names) * 3

    def test_raising_limit_mid_run_dispatches_more(self, scheduler):

        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 1
        names = ["a", "b", "c", "d"]
        _add(sched, bpt, names, "TRANSCRIBE")
        _pump(0.25)
        assert state["now"] == 1
        sched.set_max_concurrent_tasks(3)
        assert sched.max_concurrent_tasks == 3
        _pump(0.3)
        assert state["max"] >= 2
        assert _pump(10.0, until=lambda: len(rec["done"]) == 4)
        assert state["max"] == 3

    def test_lowering_limit_does_not_kill_running(self, scheduler):
        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 3
        names = ["a", "b", "c", "d", "e"]
        _add(sched, bpt, names, "TRANSCRIBE")
        _pump(0.25)
        assert state["now"] == 3
        sched.set_max_concurrent_tasks(1)
        _pump(0.1)
        # 已在跑的 3 个不被中断
        assert state["now"] == 3
        assert _pump(12.0, until=lambda: len(rec["done"]) == 5)
        assert not rec["errors"] and not rec["cancelled"]
        assert state["max"] == 3

    def test_failure_is_isolated_and_frees_slot(self, scheduler):
        from videocaptioner.core.entities import BatchTaskStatus

        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 2
        names = ["bad", "a", "b", "c"]
        _add(sched, bpt, names, "FULL_PROCESS")
        assert _pump(12.0, until=lambda: len(rec["done"]) + len(rec["errors"]) == 4)
        _pump(0.3)
        assert rec["errors"] == [("bad.mp4", "boom")]
        assert sorted(rec["done"]) == ["a.mp4", "b.mp4", "c.mp4"]
        assert sched.current_tasks[r"C:\v\bad.mp4"].status == BatchTaskStatus.FAILED
        assert sched.current_tasks[r"C:\v\a.mp4"].status == BatchTaskStatus.COMPLETED

    def test_progress_is_monotonic_and_bounded(self, scheduler):
        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 3
        names = ["a", "b", "c"]
        _add(sched, bpt, names, "FULL_PROCESS")
        assert _pump(12.0, until=lambda: len(rec["done"]) == 3)
        _pump(0.3)
        per = {}
        for name, p in rec["progress"]:
            per.setdefault(name, []).append(p)
        for name, values in per.items():
            assert values == sorted(values), (name, values)
            assert values[-1] == 100, (name, values)
            assert all(0 <= v <= 100 for v in values)
        # 转录(<=33) → 字幕(33..66) → 合成(>=66) 三个区间都出现过
        a = per["a.mp4"]
        assert any(v <= 33 for v in a) and any(33 <= v <= 66 for v in a) and any(v >= 66 for v in a)

    def test_duplicate_add_while_running_is_ignored(self, scheduler):
        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 2
        _add(sched, bpt, ["a"], "TRANSCRIBE")
        _pump(0.15)
        sched.add_task(bpt.BatchTask(r"C:\v\a.mp4", bpt.BatchTaskType.TRANSCRIBE))
        assert _pump(6.0, until=lambda: len(rec["done"]) == 1)
        _pump(0.5)
        assert rec["done"] == ["a.mp4"]
        assert state["started"].count("a.mp4") == 1


class TestCancellation:
    def test_cancel_running_task_is_isolated_and_fast(self, scheduler):
        from videocaptioner.core.entities import BatchTaskStatus

        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 3
        names = ["a", "slow", "c", "d", "e"]
        _add(sched, bpt, names, "FULL_PROCESS")
        _pump(0.3)
        assert state["now"] == 3
        target = r"C:\v\slow.mp4"
        assert sched.current_tasks[target].status == BatchTaskStatus.RUNNING
        t0 = time.time()
        sched.stop_task(target)
        assert _pump(4.0, until=lambda: "slow.mp4" in rec["cancelled"])
        latency = time.time() - t0
        assert latency < 1.5, latency
        assert rec["errors"] == []
        assert sched.current_tasks[target].status == BatchTaskStatus.CANCELLED
        # 其它任务不受影响，并且空出的槽位立刻被等待任务占用
        assert _pump(12.0, until=lambda: len(rec["done"]) == 4)
        assert sorted(rec["done"]) == ["a.mp4", "c.mp4", "d.mp4", "e.mp4"]
        assert rec["cancelled"] == ["slow.mp4"]
        assert state["now"] == 0

    def test_cancel_waiting_task_never_starts(self, scheduler):
        from videocaptioner.core.entities import BatchTaskStatus

        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 1
        names = ["a", "slow", "c"]
        _add(sched, bpt, names, "TRANSCRIBE")
        _pump(0.2)
        # 'c' 还在排队
        assert sched.current_tasks[r"C:\v\c.mp4"].status == BatchTaskStatus.WAITING
        sched.stop_task(r"C:\v\c.mp4")
        _pump(0.1)
        assert sched.current_tasks[r"C:\v\c.mp4"].status == BatchTaskStatus.CANCELLED
        assert "c.mp4" not in state["started"]
        assert _pump(8.0, until=lambda: len(rec["done"]) == 2)
        assert sorted(rec["done"]) == ["a.mp4", "slow.mp4"]
        assert rec["cancelled"] == ["c.mp4"]
        assert "c.mp4" not in state["started"]

    def test_stop_all_cancels_everything_and_can_be_reused(self, scheduler):
        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 3
        _add(sched, bpt, ["slow", "slow2", "slow3", "d", "e"], "FULL_PROCESS")
        _pump(0.3)
        assert state["now"] == 3
        t0 = time.time()
        sched.stop_all()
        assert time.time() - t0 < 5.0
        _pump(0.3)
        assert state["now"] == 0
        assert sched.isRunning() is False
        assert len(sched.threads) == 0
        done_before = len(rec["done"])
        # 清空后重用同一调度器
        _add(sched, bpt, ["z"], "TRANSCRIBE")
        assert _pump(6.0, until=lambda: len(rec["done"]) == done_before + 1)
        assert rec["done"][-1] == "z.mp4"

    def test_rerun_completed_task(self, scheduler):
        sched, state, rec, bpt, cfg = scheduler
        cfg.batch_max_concurrent.value = 2
        _add(sched, bpt, ["a"], "TRANSCRIBE")
        assert _pump(5.0, until=lambda: len(rec["done"]) == 1)
        _pump(0.2)
        _add(sched, bpt, ["a"], "TRANSCRIBE")
        assert _pump(5.0, until=lambda: len(rec["done"]) == 2)
        assert state["started"].count("a.mp4") == 2


class TestCoreCancellationPrimitives:
    def test_run_cancellable_normal_completion(self):
        from videocaptioner.core.utils.cancel import run_cancellable

        r = run_cancellable([sys.executable, "-c", "print('hi')"], capture_output=True, text=True, creationflags=getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0))
        assert r.returncode == 0 and "hi" in r.stdout

    def test_run_cancellable_kills_process_on_cancel(self):
        import subprocess

        from videocaptioner.core.utils.cancel import (
            TaskCancelledError,
            clear_cancel_event,
            run_cancellable,
            set_cancel_event,
        )

        ev = threading.Event()
        set_cancel_event(ev)
        # 运行 0.3s 后取消（模拟用户点“取消”）
        threading.Timer(0.3, ev.set).start()
        t0 = time.time()
        try:
            with pytest.raises(TaskCancelledError):
                run_cancellable(
                    [sys.executable, "-c", "import time; print('started', flush=True); time.sleep(30)"],
                    capture_output=True,
                    text=True,
                    poll_interval=0.1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        finally:
            clear_cancel_event()
        assert time.time() - t0 < 5.0

    def test_run_cancellable_raises_when_already_cancelled(self):
        from videocaptioner.core.utils.cancel import (
            TaskCancelledError,
            clear_cancel_event,
            run_cancellable,
            set_cancel_event,
        )

        ev = threading.Event()
        ev.set()
        set_cancel_event(ev)
        try:
            with pytest.raises(TaskCancelledError):
                run_cancellable([sys.executable, "-c", "print(1)"])
        finally:
            clear_cancel_event()

    def test_faster_whisper_run_aborts_when_cancelled(self, monkeypatch, tmp_path):
        """FasterWhisperASR._run polling loop honours the thread-local cancel event and terminates its child."""
        import subprocess

        from videocaptioner.core.asr import faster_whisper as fw
        from videocaptioner.core.utils.cancel import (
            TaskCancelledError,
            clear_cancel_event,
            set_cancel_event,
        )

        fake_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        monkeypatch.setattr(fw.subprocess, "Popen", lambda *a, **k: fake_proc)

        # 构造一个最小 ASR 对象（跳过 __init__ 里的真实程序解析）
        asr = object.__new__(fw.FasterWhisperASR)
        asr.audio_input = str(tmp_path / "a.wav")
        asr.file_binary = None
        asr.process = None
        asr.faster_whisper_program = "faster-whisper-xxl"
        asr.model_path = "tiny"
        asr.model_dir = ""
        asr.device = "cpu"
        asr.output_format = "srt"
        asr.language = "en"
        asr.output_dir = None
        asr.vad_filter = False
        asr.vad_threshold = 0.5
        asr.vad_method = ""
        asr.ff_mdx_kim2 = False
        asr.one_word = 0
        asr.sentence = False
        asr.max_line_width = 90
        asr.max_line_count = 1
        asr.max_comma = 20
        asr.max_comma_cent = 50
        asr.prompt = ""
        (tmp_path / "a.wav").write_bytes(b"RIFF" + b"\x00" * 64)

        ev = threading.Event()
        set_cancel_event(ev)
        # 200ms 后取消
        threading.Timer(0.25, ev.set).start()
        t0 = time.time()
        try:
            with pytest.raises(TaskCancelledError):
                asr._run()
        finally:
            clear_cancel_event()
            if fake_proc.poll() is None:
                fake_proc.kill()
        elapsed = time.time() - t0
        assert elapsed < 4.0, elapsed
        assert fake_proc.poll() is not None  # 子进程已被结束


class TestTaskContextIsolation:
    def test_concurrent_threads_have_independent_context(self):
        from videocaptioner.core.llm import context as ctxmod

        results = {}

        def work(name):
            ctxmod.set_task_context(name, f"{name}.mp4", "optimize")
            time.sleep(0.05)
            ctxmod.update_stage("translate")
            c = ctxmod.get_task_context()
            results[name] = (c.task_id, c.file_name, c.stage)
            ctxmod.clear_task_context()
            results[name + "_after"] = ctxmod.get_task_context()

        ts = [threading.Thread(target=work, args=(n,)) for n in ("aaa", "bbb", "ccc", "ddd")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        for n in ("aaa", "bbb", "ccc", "ddd"):
            assert results[n] == (n, f"{n}.mp4", "translate")
            # 一个线程清掉自己的上下文不影响别的线程（清除后本线程为 None）
            assert results[n + "_after"] is None

    def test_pool_workers_inherit_parent_context(self):
        from concurrent.futures import ThreadPoolExecutor

        from videocaptioner.core.llm.context import (
            clear_task_context,
            get_task_context,
            pool_initializer,
            set_task_context,
            task_context_snapshot,
        )

        # 两个“父任务线程”各自建池，worker 必须继承各自父线程的上下文，不能串
        out = {}

        def parent(name):
            set_task_context(name, f"{name}.mp4", "optimize")
            with ThreadPoolExecutor(max_workers=2, initializer=pool_initializer(task_context_snapshot())) as ex:
                out[name] = list(ex.map(lambda _: get_task_context().task_id, range(4)))
            clear_task_context()

        ts = [threading.Thread(target=parent, args=(n,)) for n in ("p1", "p2")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert out == {"p1": ["p1"] * 4, "p2": ["p2"] * 4}, out


class TestGpuDetection:
    def test_blackwell_names_detected(self, monkeypatch):
        from videocaptioner.core.asr import faster_whisper as fw

        class _G:
            def __init__(self, name):
                self.name = name

        for name, expect in [
            ("NVIDIA RTX PRO 5000 Blackwell", True),
            ("NVIDIA RTX PRO 6000 Blackwell Workstation Edition", True),
            ("NVIDIA GeForce RTX 5090", True),
            ("NVIDIA GeForce RTX 5060 Laptop GPU", True),
            ("NVIDIA GeForce RTX 3060 Laptop GPU", False),
            ("NVIDIA RTX 5000 Ada Generation", False),
            ("NVIDIA RTX A5000", False),
            ("NVIDIA RTX 4090", False),
            ("NVIDIA RTX PRO 4000 Ada Generation", False),
        ]:
            monkeypatch.setattr(fw.GPUtil, "getGPUs", lambda n=name: [_G(n)])
            assert fw.is_rtx_50_series() is expect, name

    def test_faster_whisper_cmd_adds_float16_for_blackwell(self, monkeypatch):
        from videocaptioner.core.asr import faster_whisper as fw

        asr = object.__new__(fw.FasterWhisperASR)
        asr.faster_whisper_program = r"C:\x\Faster-Whisper-XXL\faster-whisper-xxl.exe"
        asr.model_path = "large-v3"
        asr.model_dir = r"C:\models"
        asr.device = "cuda"
        asr.output_format = "srt"
        asr.language = "en"
        asr.output_dir = None
        asr.vad_filter = True
        asr.vad_threshold = 0.4
        asr.vad_method = "silero_v4"
        asr.ff_mdx_kim2 = False
        asr.one_word = 1
        asr.sentence = False
        asr.max_line_width = 90
        asr.max_line_count = 1
        asr.max_comma = 20
        asr.max_comma_cent = 50
        asr.prompt = ""

        monkeypatch.setattr(fw, "is_rtx_50_series", lambda: True)
        cmd = asr._build_command("a.wav")
        assert "--compute_type" in cmd and cmd[cmd.index("--compute_type") + 1] == "float16"
        monkeypatch.setattr(fw, "is_rtx_50_series", lambda: False)
        cmd2 = asr._build_command("a.wav")
        assert "--compute_type" not in cmd2
