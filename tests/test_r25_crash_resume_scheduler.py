"""r25 audit: crash-resume of an in-flight job through the REAL scheduler + real job_journal (offscreen, fake workers).

Simulates what the watchdog relaunch does after a hard crash:
  * journal has a running batch job whose transcribe stage already produced a subtitle file (STAGE_SUBTITLE,
    with transcribe_output present) — i.e. work in progress at the time of the crash;
  * new GUI starts with --resume-job <id>; MainWindow._restore_pending_jobs → BatchProcessInterface.
    restore_pending_jobs(jobs) → batch_thread.add_task(task with resume_stage/payload).
Expectation (user-visible behaviour): the restored task is enqueued automatically, resumes at the subtitle stage
WITHOUT redoing transcription, then synthesis, reaches 已完成, journal turns done, and no duplicate row appears.
Also covers: a crash during the transcribe stage (STAGE_TRANSCRIBE) re-runs from scratch; and a job whose
intermediate subtitle file vanished falls back to a full run.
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

    # Keep a strong reference: QApplication.instance() alone does not keep the Python wrapper alive.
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
def iso(tmp_path, monkeypatch):
    import videocaptioner.config as C

    monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
    monkeypatch.setenv("VIDEOCAPTIONER_NO_WATCHDOG", "1")
    return tmp_path


def _fakes(monkeypatch):
    from PyQt5.QtCore import QThread, pyqtSignal

    state = {"starts": {}, "lock": threading.Lock()}

    class Base(QThread):
        progress = pyqtSignal(int, str)
        error = pyqtSignal(str)

        def __init__(self, task):
            super().__init__()
            self.task = task

        def _name(self):
            t = self.task
            return os.path.basename(getattr(t, "file_path", "") or getattr(t, "video_path", "") or "?")

        def _count(self, kind):
            with state["lock"]:
                state["starts"][kind] = state["starts"].get(kind, 0) + 1

    class FakeTx(Base):
        finished = pyqtSignal(object)

        def run(self):
            self._count("transcribe")
            time.sleep(0.05)
            out = getattr(self.task, "output_path", "") or ""
            try:
                Path(out).write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
            except OSError:
                pass
            self.finished.emit(self.task)

    class FakeSub(Base):
        finished = pyqtSignal(str, str)

        def run(self):
            self._count("subtitle")
            time.sleep(0.05)
            self.finished.emit(getattr(self.task, "video_path", None) or "", getattr(self.task, "output_path", "") or (getattr(self.task, "subtitle_path", "") + ".ass"))

    class FakeSyn(Base):
        finished = pyqtSignal(object)

        def run(self):
            self._count("synthesis")
            time.sleep(0.05)
            self.finished.emit(self.task)

    import videocaptioner.ui.thread.batch_process_thread as bpt

    monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
    monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
    monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
    return state


class _Factory:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.created = {"transcribe": [], "subtitle": [], "synthesis": []}

    def create_transcribe_task(self, file_path, need_next_task=False, task_id=None):
        t = type("T", (), {})()
        t.file_path = file_path
        t.output_path = str(self.tmp / (Path(file_path).stem + ".transcribe.srt"))
        self.created["transcribe"].append(file_path)
        return t

    def create_subtitle_task(self, file_path, video_path=None, need_next_task=False, task_id=None):
        t = type("T", (), {})()
        t.video_path = video_path
        t.subtitle_path = file_path
        t.output_path = str(self.tmp / (Path(video_path).stem + ".optimized.srt")) if video_path else str(self.tmp / "only.srt")
        self.created["subtitle"].append(file_path)
        return t

    def create_synthesis_task(self, video_path, subtitle_path):
        t = type("T", (), {})()
        t.video_path = video_path
        t.subtitle_path = subtitle_path
        t.output_path = str(self.tmp / (Path(video_path).stem + ".out.mp4"))
        self.created["synthesis"].append((video_path, subtitle_path))
        return t


class _Page:
    """BatchProcessInterface carrying real restore_pending_jobs; constructor skipped (only needs the bits used here)."""


def _make_page(monkeypatch, tmp_path, state):
    _qapp()  # QTableWidget/ProgressBar 必须在 QApplication 之后创建
    from PyQt5.QtWidgets import QTableWidget

    import videocaptioner.ui.thread.batch_process_thread as bpt
    from videocaptioner.ui.common.config import cfg
    from videocaptioner.ui.view.batch_process_interface import BatchProcessInterface

    old = cfg.batch_max_concurrent.value
    cfg.batch_max_concurrent.value = 1
    thread = bpt.BatchProcessThread()
    thread.factory = _Factory(tmp_path)
    thread.enable_journal(True)
    thread.enable_ledger(False)
    thread._retry_delay = 0.05
    table = QTableWidget(0, 3)

    class Page:
        pass

    p = Page()
    p.batch_thread = thread
    p.task_table = table
    p._selection_header = None
    p._refresh_batch_ui = lambda: None
    p._refresh_pause_ui = lambda: None
    p._paused = False
    p.restore_pending_jobs = BatchProcessInterface.restore_pending_jobs.__get__(p, Page)
    p.add_task_to_table = BatchProcessInterface.add_task_to_table.__get__(p, Page)
    p._find_row = BatchProcessInterface._find_row.__get__(p, Page)
    p.is_pause_enabled = lambda: True
    # r25：在「无 FluentWindow」的轻量宿主里，add_task_to_table 创建 qfluentwidgets.ProgressBar 时，若同一进程
    # 之前显示过 UpdateDialog（离屏），ProgressBar.__init__ → setValue(0) → ani.stop() 偶发自旋卡死
    # （faulthandler 栈：progress_bar.py:32 getVal ← _onValueChanged ← __init__）。产品在真实主窗口里正常
    # （r23→r24 真机恢复 246 行都成功）。这里把假页用到的进度条控件换成普通 QProgressBar 替身（纯展示，不参与逻辑）。
    from PyQt5.QtWidgets import QProgressBar as _QP

    import videocaptioner.ui.view.batch_process_interface as bpi

    class _PlainProgress(_QP):
        def __init__(self, *a, **k):
            super().__init__()

    p._orig_progress_cls = getattr(bpi, "ProgressBar", None)
    if p._orig_progress_cls is not None:
        bpi.ProgressBar = _PlainProgress
    # real UI callbacks that update the status table when scheduler signals arrive
    p.update_task_progress = BatchProcessInterface.update_task_progress.__get__(p, Page)
    p.on_task_completed = BatchProcessInterface.on_task_completed.__get__(p, Page)
    p.on_task_error = BatchProcessInterface.on_task_error.__get__(p, Page)
    p.on_task_cancelled = BatchProcessInterface.on_task_cancelled.__get__(p, Page)
    p.on_task_paused = BatchProcessInterface.on_task_paused.__get__(p, Page)
    p.on_pause_changed = lambda *a: None
    p.on_concurrency_changed = lambda *a: None
    p.on_processing_active_changed = lambda *a: None
    for sig, slot in (
        ("task_progress", p.update_task_progress),
        ("task_completed", p.on_task_completed),
        ("task_error", p.on_task_error),
        ("task_cancelled", p.on_task_cancelled),
        ("task_paused", p.on_task_paused),
        ("pause_changed", p.on_pause_changed),
        ("concurrency_changed", p.on_concurrency_changed),
        ("processing_active", p.on_processing_active_changed),
    ):
        try:
            getattr(thread, sig).connect(slot)
        except Exception:  # noqa: BLE001
            pass
    return p, thread, old, cfg


def _row_status(table):
    return [table.item(r, 2).text() for r in range(table.rowCount())]


class TestCrashResumeThroughScheduler:
    def test_crash_after_transcribe_resumes_from_subtitle_stage_and_completes(self, iso, tmp_path, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        state = _fakes(monkeypatch)
        vid = tmp_path / "lesson.mp4"
        vid.write_bytes(b"v")
        prev_srt = tmp_path / "lesson.partial.srt"
        prev_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nprevious transcription\n", encoding="utf-8")
        job_id = f"batch:全流程处理:{vid}"
        rec = jj.begin_job(job_id, jj.KIND_BATCH, jj.STAGE_SUBTITLE, {"file_path": str(vid), "task_type": "全流程处理", "transcribe_output": str(prev_srt)})
        assert rec.status == "running"
        jobs = jj.pending_jobs(kinds=[jj.KIND_SINGLE, jj.KIND_BATCH])
        assert len(jobs) == 1

        p, thread, old, cfg = _make_page(monkeypatch, tmp_path, state)
        done = []
        errors = []
        thread.task_completed.connect(lambda fp: done.append(os.path.basename(fp)))
        thread.task_error.connect(lambda fp, e: errors.append((fp, e)))
        try:
            restored = p.restore_pending_jobs(jobs)
            assert restored == 1
            assert "等待中" in _row_status(p.task_table) or "处理中" in _row_status(p.task_table)
            assert _pump(12.0, until=lambda: len(done) == 1), (state, _row_status(p.task_table), errors)
            assert errors == []
            # 关键：转录阶段没有被重跑，从字幕阶段续跑（只跑字幕 + 合成）
            assert state["starts"].get("transcribe", 0) == 0, state
            assert state["starts"].get("subtitle", 0) == 1 and state["starts"].get("synthesis", 0) == 1, state
            assert _row_status(p.task_table) == ["已完成"]
            assert jj.get_job(job_id).status == "done"
        finally:
            thread.stop_all()
            if getattr(p, "_orig_progress_cls", None) is not None:
                import videocaptioner.ui.view.batch_process_interface as bpi
                bpi.ProgressBar = p._orig_progress_cls
            cfg.batch_max_concurrent.value = old

    def test_crash_during_transcribe_reruns_full_pipeline(self, iso, tmp_path, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        state = _fakes(monkeypatch)
        vid = tmp_path / "lesson2.mp4"
        vid.write_bytes(b"v")
        job_id = f"batch:全流程处理:{vid}"
        jj.begin_job(job_id, jj.KIND_BATCH, jj.STAGE_TRANSCRIBE, {"file_path": str(vid), "task_type": "全流程处理"})
        jobs = jj.pending_jobs(kinds=[jj.KIND_SINGLE, jj.KIND_BATCH])
        p, thread, old, cfg = _make_page(monkeypatch, tmp_path, state)
        done = []
        errors = []
        thread.task_completed.connect(lambda fp: done.append(os.path.basename(fp)))
        thread.task_error.connect(lambda fp, e: errors.append((fp, e)))
        try:
            assert p.restore_pending_jobs(jobs) == 1
            assert _pump(12.0, until=lambda: len(done) == 1), (state, _row_status(p.task_table), errors)
            assert errors == [] and state["starts"] == {"transcribe": 1, "subtitle": 1, "synthesis": 1}, state
            assert jj.get_job(job_id).status == "done"
        finally:
            thread.stop_all()
            if getattr(p, "_orig_progress_cls", None) is not None:
                import videocaptioner.ui.view.batch_process_interface as bpi
                bpi.ProgressBar = p._orig_progress_cls
            cfg.batch_max_concurrent.value = old

    def test_restore_is_idempotent_when_row_already_present(self, iso, tmp_path, monkeypatch):
        """r23 真机 r23→r24 时恢复 246 行：再次 restore 同一 job 不应重复加行/重复入队。"""
        from videocaptioner.core.utils import job_journal as jj

        state = _fakes(monkeypatch)
        vid = tmp_path / "lesson3.mp4"
        vid.write_bytes(b"v")
        job_id = f"batch:批量转录:{vid}"
        jj.begin_job(job_id, jj.KIND_BATCH, jj.STAGE_TRANSCRIBE, {"file_path": str(vid), "task_type": "批量转录"})
        jobs = jj.pending_jobs(kinds=[jj.KIND_SINGLE, jj.KIND_BATCH])
        p, thread, old, cfg = _make_page(monkeypatch, tmp_path, state)
        try:
            assert p.restore_pending_jobs(jobs) == 1
            assert p.restore_pending_jobs(jobs) == 0  # second call: row exists → skip
            assert p.task_table.rowCount() == 1
            assert _pump(8.0, until=lambda: _row_status(p.task_table) == ["已完成"]), _row_status(p.task_table)
            assert state["starts"].get("transcribe", 0) == 1
        finally:
            thread.stop_all()
            if getattr(p, "_orig_progress_cls", None) is not None:
                import videocaptioner.ui.view.batch_process_interface as bpi
                bpi.ProgressBar = p._orig_progress_cls
            cfg.batch_max_concurrent.value = old

    def test_missing_intermediate_falls_back_to_full_rerun_via_restore(self, iso, tmp_path, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        state = _fakes(monkeypatch)
        vid = tmp_path / "lesson4.mp4"
        vid.write_bytes(b"v")
        job_id = f"batch:全流程处理:{vid}"
        jj.begin_job(job_id, jj.KIND_BATCH, jj.STAGE_SUBTITLE, {"file_path": str(vid), "task_type": "全流程处理", "transcribe_output": str(tmp_path / "vanished.srt")})
        jobs = jj.pending_jobs(kinds=[jj.KIND_SINGLE, jj.KIND_BATCH])
        p, thread, old, cfg = _make_page(monkeypatch, tmp_path, state)
        done = []
        errors = []
        thread.task_completed.connect(lambda fp: done.append(os.path.basename(fp)))
        thread.task_error.connect(lambda fp, e: errors.append((fp, e)))
        try:
            assert p.restore_pending_jobs(jobs) == 1
            assert _pump(12.0, until=lambda: len(done) == 1), (state, _row_status(p.task_table), errors)
            assert errors == []
            assert state["starts"] == {"transcribe": 1, "subtitle": 1, "synthesis": 1}, state
            assert jj.get_job(job_id).status == "done"
        finally:
            thread.stop_all()
            if getattr(p, "_orig_progress_cls", None) is not None:
                import videocaptioner.ui.view.batch_process_interface as bpi
                bpi.ProgressBar = p._orig_progress_cls
            cfg.batch_max_concurrent.value = old
