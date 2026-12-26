"""r19：任务表「带序号的复选框」+ 批量操作（删除/清除记录/取消/开始所选）+ 自动批量处理联动。

覆盖：
* processed_ledger：忽略列表 ignored、要求重新处理 reprocess、清除所选记录、旧 state.json 兼容；
* auto_batch_scanner：ignored_keys 跳过；
* 批量处理页：行头是自绘「复选框 + 序号」（真实鼠标点击切换勾选）、顶部三态全选/菜单全选、
  开始所选 / 取消所选 / 删除所选 / 清除所选记录 只作用于勾选行、清除后已完成行重置并重新处理成功、
  暂停期间不允许开始所选、清空列表复位勾选；
* 自动批量处理页：删除所选 → 记为忽略（重扫不加回、文件仍在）→ 恢复已忽略；清除所选记录解除忽略并绕过
  旧成片自动补登记；清空全部记录同时解除忽略并重置已完成行；完成即补派等待任务；移除文件夹/超出范围/
  文件已消失的等待行会同时从调度器取消并让勾选行号跟着前移；取消所选后统计刷新。
"""

from __future__ import annotations

import json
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


# ============================================================ ledger / scanner


class TestLedgerR19:
    def test_ignore_unignore_and_clear(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as L

        a = tmp_path / "A.mp4"
        b = tmp_path / "B.mp4"
        a.write_bytes(b"1")
        b.write_bytes(b"2")
        assert L.load_ignored() == []
        assert L.ignore_paths([str(a), str(a).upper(), str(b)]) == 2  # 同一路径不同写法去重
        assert L.load_ignored() == [L.normalize_key(str(a)), L.normalize_key(str(b))]
        assert L.is_ignored(str(a)) is True and L.is_ignored(str(b)) is True
        assert L.ignore_paths([str(a)]) == 0
        assert L.unignore_paths([str(a)]) == 1
        assert L.is_ignored(str(a)) is False and L.is_ignored(str(b)) is True
        assert L.unignore_paths([str(a)]) == 0
        assert L.clear_ignored() == 1
        assert L.load_ignored() == [] and L.ignored_keys() == set()
        # 持久化到 state.json，且不残留临时文件
        state = json.loads(L.state_path().read_text(encoding="utf-8"))
        assert state["ignored"] == [] and state["reprocess"] == []
        assert not list(L.state_path().parent.glob(".state-*.tmp"))

    def test_clear_processed_marks_reprocess_and_mark_processed_clears_it(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as L

        a = tmp_path / "a.mp4"
        b = tmp_path / "b.mp4"
        a.write_bytes(b"a")
        b.write_bytes(b"b")
        assert L.mark_processed(str(a), output_path="out_a.mp4") is True
        assert L.mark_processed(str(b), output_path="out_b.mp4") is True
        assert L.processed_count() == 2
        assert L.clear_processed() == 2
        assert L.processed_count() == 0
        assert L.reprocess_keys() == {L.normalize_key(str(a)), L.normalize_key(str(b))}
        assert L.is_reprocess_requested(str(a)) is True
        # 重新处理成功 → 自动去掉「要求重新处理」标记
        assert L.mark_processed(str(a), output_path="out_a2.mp4") is True
        assert L.is_reprocess_requested(str(a)) is False
        assert L.is_reprocess_requested(str(b)) is True
        assert L.processed_count() == 1
        assert L.clear_processed() == 1
        assert L.is_reprocess_requested(str(b)) is True

    def test_clear_processed_for_only_removes_selected_records(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as L

        a, b, c, d = (tmp_path / n for n in ("a.mp4", "b.mp4", "c.mp4", "d.mp4"))
        for p in (a, b, c, d):
            p.write_bytes(b"x")
        for p in (a, b, c):
            L.mark_processed(str(p), output_path=str(p) + ".out")
        L.ignore_paths([str(a)])
        assert L.clear_processed_for([str(a), str(d)]) == 1  # d 没有记录：不算清除
        assert L.is_processed(str(a)) is False
        assert L.is_processed(str(b)) is True and L.is_processed(str(c)) is True
        assert L.is_reprocess_requested(str(a)) is True
        assert L.is_reprocess_requested(str(d)) is False
        assert L.is_ignored(str(a)) is False  # 记录被清除 → 同时解除忽略
        # 没有记录的文件不会被凭空要求重新处理，也不会动其它记录
        assert L.clear_processed_for([str(d)]) == 0
        assert L.processed_count() == 2
        assert L.clear_processed_for([]) == 0

    def test_legacy_state_without_new_fields_and_corrupt_entries(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as L

        a = tmp_path / "legacy.mp4"
        a.write_bytes(b"x")
        state_path = L.state_path()
        state_path.parent.mkdir(parents=True, exist_ok=True)
        legacy = {
            "version": 1,
            "folders": [str(tmp_path)],
            "processed": {L.normalize_key(str(a)): {"path": str(a), "size": 1, "processed_at": "2026-01-01T00:00:00"}},
            "depth": 2,
            "extensions": ["mp4"],
            "settings_collapsed": True,
        }
        state_path.write_text(json.dumps(legacy), encoding="utf-8")
        state = L.load_state()
        assert state["ignored"] == [] and state["reprocess"] == []
        assert state["depth"] == 2 and state["settings_collapsed"] is True
        assert L.is_processed(str(a)) is True
        # 损坏的 ignored/reprocess 条目被忽略；旧的 processed 记录保留
        legacy["ignored"] = ["", 123, None, str(a), str(a)]
        legacy["reprocess"] = "not-a-list"
        state_path.write_text(json.dumps(legacy), encoding="utf-8")
        state = L.load_state()
        assert state["ignored"] == [L.normalize_key(str(a))]
        assert state["reprocess"] == []
        assert L.is_processed(str(a)) is True
        # 整个文件不是合法 JSON → 当作空状态，不抛异常
        state_path.write_text("{broken", encoding="utf-8")
        state = L.load_state()
        assert state["processed"] == {} and state["ignored"] == [] and state["reprocess"] == []


class TestScannerR19:
    def test_find_unprocessed_skips_ignored_and_processed(self, tmp_path):
        from videocaptioner.core.utils import processed_ledger as L
        from videocaptioner.core.utils.auto_batch_scanner import find_unprocessed_videos

        folder = tmp_path / "watch"
        folder.mkdir()
        names = ["a.mp4", "b.mp4", "c.mp4", "【旧日】d.mp4", "note.txt"]
        for n in names:
            (folder / n).write_bytes(b"v")
        all_found = find_unprocessed_videos(str(folder), set(), extensions=["mp4"])
        assert [os.path.basename(p) for p in all_found] == ["a.mp4", "b.mp4", "c.mp4"]
        a, b, c = all_found
        # 忽略 a：键必须与记录表一致（normalize_key = normcase；Windows 下大小写、斜杠写法都归一）
        key_a = L.normalize_key(a)
        if os.name == "nt":
            assert L.normalize_key(a.replace("a.mp4", "A.MP4")) == key_a
            assert L.normalize_key(str(folder).upper().replace("\\", "/") + "/a.mp4") == key_a
        found = find_unprocessed_videos(str(folder), set(), extensions=["mp4"], ignored_keys=[key_a])
        assert [os.path.basename(p) for p in found] == ["b.mp4", "c.mp4"]
        found = find_unprocessed_videos(str(folder), {L.normalize_key(b)}, extensions=["mp4"], ignored_keys=[])
        assert [os.path.basename(p) for p in found] == ["a.mp4", "c.mp4"]
        found = find_unprocessed_videos(
            str(folder), {L.normalize_key(b)}, extensions=["mp4"], ignored_keys=[L.normalize_key(a)]
        )
        assert [os.path.basename(p) for p in found] == ["c.mp4"]
        # 全部忽略 → 空
        assert find_unprocessed_videos(str(folder), set(), extensions=["mp4"], ignored_keys=[L.normalize_key(p) for p in all_found]) == []


# ============================================================ UI fakes (同 r18)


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
            return os.path.basename(getattr(t, "file_path", "") or getattr(t, "video_path", "") or "?")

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
            secs = 1.4 if "long" in self._name() else 0.3
            ok = self._work(secs, fail=("bad" in self._name()))
            if ok:
                self.task.output_path = (getattr(self.task, "file_path", "") or "") + ".srt"
                self.finished.emit(self.task)

    class FakeSub(Base):
        finished = pyqtSignal(str, str)

        def run(self):
            if self._work(0.2):
                self.finished.emit(getattr(self.task, "video_path", None) or "", (getattr(self.task, "subtitle_path", "") or "") + ".ass")

    class FakeSyn(Base):
        finished = pyqtSignal(object)

        def run(self):
            if self._work(0.2):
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


class _UIHarness:
    """真实页面 + 真实调度器，仅把工作线程换成不耗资源的假线程（同 r18）。"""

    def __init__(self, monkeypatch, kind="batch", concurrency=2):
        import videocaptioner.ui.thread.batch_process_thread as bpt
        from videocaptioner.ui.common.config import cfg

        _qapp()  # 必须先有 QApplication 才能创建页面
        self._bpt = bpt
        self._cfg = cfg
        self._old_conc = cfg.batch_max_concurrent.value
        cfg.batch_max_concurrent.value = concurrency
        self.state, FakeTx, FakeSub, FakeSyn = _make_fakes()
        monkeypatch.setattr(bpt, "TranscriptThread", FakeTx)
        monkeypatch.setattr(bpt, "SubtitleThread", FakeSub)
        monkeypatch.setattr(bpt, "VideoSynthesisThread", FakeSyn)
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface
        from videocaptioner.ui.view.batch_process_interface import BatchProcessInterface

        self.kind = kind
        self.w = BatchProcessInterface() if kind == "batch" else AutoBatchInterface()
        # 测试里用「仅转录」任务类型：全流程的假线程会一路重试到完整流程跑完，不适合做界面断言
        self.w.task_type_combo.blockSignals(True)
        self.w.task_type_combo.setCurrentText("批量转录")
        self.w.task_type_combo.blockSignals(False)
        self.w.resize(1180, 760)
        self.w.show()
        _pump(0.1)
        self.w.batch_thread.factory = _FakeFactory()
        self.w.batch_thread._cancel_grace = 5.0
        self.w.batch_thread._retry_delay = 0.05
        self.w.batch_thread.enable_journal(False)
        self.w.batch_thread.enable_ledger(False)
        self.rec = {"done": [], "errors": [], "cancelled": [], "paused": []}
        bt = self.w.batch_thread
        bt.task_completed.connect(lambda fp: self.rec["done"].append(os.path.basename(fp)))
        bt.task_error.connect(lambda fp, e: self.rec["errors"].append(os.path.basename(fp)))
        bt.task_cancelled.connect(lambda fp: self.rec["cancelled"].append(os.path.basename(fp)))
        bt.task_paused.connect(lambda fp: self.rec["paused"].append(os.path.basename(fp)))

    def rows(self):
        return {
            self.w.task_table.item(r, 0).text(): self.w.task_table.item(r, 2).text()
            for r in range(self.w.task_table.rowCount())
        }

    def close(self):
        try:
            if self.kind == "auto":
                self.w.shutdown()
            else:
                self.w.close()
        finally:
            self._cfg.batch_max_concurrent.value = self._old_conc


@pytest.fixture
def ui_batch(monkeypatch, isolated_appdata, tmp_path):
    h = _UIHarness(monkeypatch, kind="batch", concurrency=2)
    yield h
    h.close()


@pytest.fixture
def ui_auto(monkeypatch, isolated_appdata, tmp_path):
    h = _UIHarness(monkeypatch, kind="auto", concurrency=2)
    yield h
    h.close()


def _mk_files(tmp_path, names, sub="media"):
    root = tmp_path / sub
    root.mkdir(parents=True, exist_ok=True)
    paths = []
    for n in names:
        p = root / n
        p.write_bytes(b"v")
        paths.append(str(p))
    return root, paths


def _click_row_checkbox(w, row: int) -> None:
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest

    header = w.task_table.verticalHeader()
    rect = header._row_check_rect(row)
    QTest.mouseClick(header.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    _qapp().processEvents()


def _row_of(w, basename: str) -> int:
    """按文件名找当前行号（add_files 会按文件名排序，测试不能假设加入顺序就是行序）。"""
    for r in range(w.task_table.rowCount()):
        item = w.task_table.item(r, 0)
        if item is not None and item.text() == basename:
            return r
    raise AssertionError(f"row {basename} not found: {[w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]}")


# ============================================================ 批量处理页（普通）


class TestBatchSelectionUI:
    def test_row_header_draws_checkbox_with_number_and_real_click_toggles(self, ui_batch, tmp_path):
        from videocaptioner.ui.view.batch_process_interface import _TaskSelectionHeader

        h = ui_batch
        w = h.w
        root, paths = _mk_files(tmp_path, ["一.mp4", "二.mp4", "三.mp4", "四.mp4", "五.mp4"])
        w.add_files(paths)
        _pump(0.1)
        header = w.task_table.verticalHeader()
        assert isinstance(header, _TaskSelectionHeader)
        from PyQt5.QtCore import Qt

        assert header.orientation() == Qt.Vertical
        assert header.count() == 5
        assert header.defaultSectionSize() == 40
        assert header.width() >= 54
        # 「复选框 + 序号」整体落在行头宽度内（两位数也不会被裁掉）
        for row in range(5):
            rect = header._row_check_rect(row)
            assert rect.width() == header.CHECK_SIZE
            assert rect.left() >= 0
            assert rect.right() < header.width()
            num_left = rect.right() + header.CHECK_GAP + 1
            assert num_left + header.fontMetrics().horizontalAdvance("88") <= header.width()
        assert w.checked_rows() == []
        assert w.batch_btn.text() == "批量操作"
        assert w.select_all_checkbox.checkState() == 0  # Unchecked
        # 真实鼠标点击第 2 行的复选框位置 → 只勾选第 2 行，不改任务状态、不触发整行选择崩溃
        _click_row_checkbox(w, 1)
        assert w.checked_rows() == [1]
        assert w.checked_file_paths() == [w.task_table.item(1, 0).toolTip()]
        # r20：按钮文字固定为「批量操作」，已选数量只放在 tooltip（布局不随勾选数抖动）
        assert w.batch_btn.text() == "批量操作"
        assert "已勾选 1" in w.batch_btn.toolTip()
        assert w.select_all_checkbox.checkState() == 1  # PartiallyChecked
        # 点序号区域也能切换（整格都是点击区）
        rect = header._row_check_rect(1)
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        QTest.mouseClick(header.viewport(), Qt.LeftButton, Qt.NoModifier, rect.translated(rect.width() + 3, 0).center())
        _qapp().processEvents()
        assert w.checked_rows() == []
        # 勾选 1、3 行
        _click_row_checkbox(w, 0)
        _click_row_checkbox(w, 2)
        assert w.checked_rows() == [0, 2]
        assert w.batch_btn.text() == "批量操作"
        assert "已勾选 2" in w.batch_btn.toolTip()
        # 菜单项可用状态：有等待任务 → 开始/取消/删除/清除都可用
        for act in (w.start_selected_action, w.cancel_selected_action, w.remove_selected_action, w.clear_records_selected_action):
            assert act.isEnabled() is True, act.text()
        # 无勾选 → 全部禁用
        _click_row_checkbox(w, 0)
        _click_row_checkbox(w, 2)
        assert w.checked_rows() == []
        for act in (w.start_selected_action, w.cancel_selected_action, w.remove_selected_action, w.clear_records_selected_action):
            assert act.isEnabled() is False, act.text()
        # 普通批量页没有忽略列表 → 恢复已忽略菜单项始终隐藏
        assert w.restore_ignored_action.isVisible() is False

    def test_select_all_checkbox_tristate_and_menu_action(self, ui_batch, tmp_path):
        from PyQt5.QtCore import Qt

        h = ui_batch
        w = h.w
        root, paths = _mk_files(tmp_path, ["a.mp4", "b.mp4", "c.mp4", "d.mp4"])
        w.add_files(paths)
        _pump(0.05)
        # 手动勾 1、3 行 → 半选
        w.set_row_checked(1, True)
        w.set_row_checked(3, True)
        assert w.select_all_checkbox.checkState() == Qt.PartiallyChecked
        assert w.select_all_action.text() == "全选"
        # 点半选框（半选 → 全选）
        w.select_all_checkbox.click()
        _qapp().processEvents()
        assert w.checked_rows() == [0, 1, 2, 3]
        assert w.select_all_checkbox.checkState() == Qt.Checked
        assert w.select_all_action.text() == "取消全选"
        assert w.batch_btn.text() == "批量操作"
        assert "已勾选 4" in w.batch_btn.toolTip()
        # 再点一次 → 全不选
        w.select_all_checkbox.click()
        _qapp().processEvents()
        assert w.checked_rows() == []
        assert w.select_all_checkbox.checkState() == Qt.Unchecked
        assert w.select_all_action.text() == "全选"
        # 菜单动作：全选 → 再触发一次取消全选
        w.select_all_action.trigger()
        _qapp().processEvents()
        assert w.checked_rows() == [0, 1, 2, 3]
        w.select_all_action.trigger()
        _qapp().processEvents()
        assert w.checked_rows() == []
        # 程序性全选/清除
        w.set_all_rows_checked(True)
        assert w.checked_rows() == [0, 1, 2, 3]
        w.clear_checked_rows()
        assert w.checked_rows() == []

    def test_start_selected_only_starts_checked_waiting_tasks(self, ui_batch, tmp_path):
        h = ui_batch
        w = h.w
        root, paths = _mk_files(tmp_path, ["s0.mp4", "s1.mp4", "s2.mp4", "s3.mp4"])
        w.add_files(paths)
        _pump(0.05)
        w.set_row_checked(1, True)
        w.set_row_checked(3, True)
        assert w.start_selected_tasks() == 2
        assert _pump(8.0, until=lambda: len(h.rec["done"]) == 2), (h.rec, h.rows())
        rows = h.rows()
        assert rows["s0.mp4"] == "等待中" and rows["s2.mp4"] == "等待中"
        assert rows["s1.mp4"] == "已完成" and rows["s3.mp4"] == "已完成"
        assert set(h.state["started"]) == {"s1.mp4", "s3.mp4"}  # 未勾选的任务从未被启动
        # 勾选行保留勾选状态；已完成的行「开始所选」不再重复启动
        assert w.checked_rows() == [1, 3]
        assert w.start_selected_action.isEnabled() is False  # 只剩已完成 → 不能开始
        assert w.cancel_selected_action.isEnabled() is False
        assert w.start_selected_tasks() == 0
        assert _pump(0.5, until=lambda: False) is False  # 没有新任务被派发
        assert len(h.rec["done"]) == 2 and set(h.state["started"]) == {"s1.mp4", "s3.mp4"} and h.state["now"] == 0
        # 再勾一个等待中的 s2 → 开始所选只跑它
        w.clear_checked_rows()
        w.set_row_checked(2, True)
        assert w.start_selected_tasks() == 1
        assert _pump(8.0, until=lambda: len(h.rec["done"]) == 3), (h.rec, h.rows())
        rows = h.rows()
        assert rows["s2.mp4"] == "已完成" and rows["s0.mp4"] == "等待中"
        assert set(h.state["started"]) == {"s1.mp4", "s3.mp4", "s2.mp4"}
        # 没有任何勾选 → 返回 0（提示）
        w.clear_checked_rows()
        assert w.start_selected_tasks() == 0

    def test_cancel_selected_only_affects_checked_tasks(self, ui_batch, tmp_path):
        h = ui_batch
        w = h.w
        # 假线程：名字含 long 的跑 1.4s，否则 0.3s。B 很快完成，正好触发并发 2 下的补位
        root, paths = _mk_files(tmp_path, ["longA.mp4", "B.mp4", "longC.mp4", "longD.mp4", "longE.mp4"])
        w.add_files(paths)
        _pump(0.05)
        w.start_all_btn.click()
        # 并发 2：先跑 longA（1.4s）与 B（0.3s）；B 完成后调度器自动补位派发 longC（1.4s）
        assert _pump(4.0, until=lambda: set(h.state["started"]) == {"longA.mp4", "B.mp4", "longC.mp4"}), (h.state, h.rows())
        assert h.rec["done"] == ["B.mp4"]
        # longD、longE 仍在调度器队列里排队（还没被派发）
        assert h.rows()["longD.mp4"] == "等待中" and h.rows()["longE.mp4"] == "等待中"
        assert h.rows()["longE.mp4"] == "等待中"
        rows = h.rows()
        # 假线程的进度文案是 "working"，页面把它显示在状态列；只要不是等待/已完成/已取消即视为运行中
        running_words = ("处理中", "working")
        assert rows["longA.mp4"] in running_words and rows["longC.mp4"] in running_words and rows["B.mp4"] == "已完成", rows
        # 勾选 longA（运行中）与 longE（还在调度器队列里排队的等待任务）；不选 longC、longD、B
        r_a, r_e = _row_of(w, "longA.mp4"), _row_of(w, "longE.mp4")
        w.set_row_checked(r_a, True)
        w.set_row_checked(r_e, True)
        assert w.cancel_selected_tasks() == 2
        # 还在排队的 longE 立即变已取消（不用等信号）；longA 进入「取消中…」随后已取消
        assert w.task_table.item(r_e, 2).text() == "已取消"
        # longA 取消退出后调度器补位派发 longD；longC、longD 都正常跑完（未被勾选的都不受影响）
        assert _pump(20.0, until=lambda: h.rows()["longA.mp4"] == "已取消" and h.state["now"] == 0 and len(h.rec["done"]) == 3), (h.rec, h.rows(), h.state)
        rows = h.rows()
        assert rows["longA.mp4"] == "已取消" and rows["longE.mp4"] == "已取消"
        for keep in ("B.mp4", "longC.mp4", "longD.mp4"):
            assert rows[keep] == "已完成", rows
        assert "longE.mp4" not in h.state["started"]  # 被取消的等待任务从未被派发
        assert set(h.rec["cancelled"]) == {"longA.mp4", "longE.mp4"}
        assert sorted(h.rec["done"]) == ["B.mp4", "longC.mp4", "longD.mp4"]
        assert sorted(h.state["started"]) == ["B.mp4", "longA.mp4", "longC.mp4", "longD.mp4"]
        assert h.rec["errors"] == []
        # 只剩已取消/已完成 → 不可再取消
        assert w.cancel_selected_action.isEnabled() is False
        assert w.cancel_selected_tasks() == 0

    def test_remove_selected_only_removes_checked_rows_and_keeps_files(self, ui_batch, tmp_path):
        h = ui_batch
        w = h.w
        root, paths = _mk_files(tmp_path, ["r0.mp4", "r1.mp4", "r2.mp4", "r3.mp4", "r4.mp4"])
        w.add_files(paths)
        _pump(0.05)
        w.set_row_checked(1, True)
        w.set_row_checked(3, True)
        assert w.remove_selected_tasks() == 2
        remaining = [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]
        assert remaining == ["r0.mp4", "r2.mp4", "r4.mp4"]
        assert w.checked_rows() == [] and w.batch_btn.text() == "批量操作"
        assert w.select_all_checkbox.checkState() == 0
        # 文件仍在磁盘上，且普通批量页不会写忽略列表
        assert all(os.path.isfile(p) for p in paths)
        from videocaptioner.core.utils import processed_ledger as L

        assert L.load_ignored() == []
        # 删除后行号重新从 1 开始：点现在的第 2 行 → 勾到的是 r2.mp4
        _click_row_checkbox(w, 1)
        assert w.checked_rows() == [1]
        assert w.task_table.item(1, 0).text() == "r2.mp4"
        # 只剩 r2 勾选；删掉它 → 剩 r0、r4
        assert w.remove_selected_tasks() == 1
        assert [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())] == ["r0.mp4", "r4.mp4"]
        assert w.checked_rows() == []
        # 没勾选任何行 → 不删任何东西
        assert w.remove_selected_tasks() == 0
        assert w.task_table.rowCount() == 2

    def test_remove_selected_active_tasks_stops_them(self, ui_batch, tmp_path):
        h = ui_batch
        w = h.w
        root, paths = _mk_files(tmp_path, ["longX.mp4", "longY.mp4", "longZ.mp4"])
        w.add_files(paths)
        _pump(0.05)
        w.start_all_btn.click()
        assert _pump(3.0, until=lambda: h.state["now"] == 2), h.state
        w.set_row_checked(0, True)
        w.set_row_checked(1, True)
        assert w.remove_selected_tasks() == 2
        assert w.task_table.rowCount() == 1
        assert w.task_table.item(0, 0).text() == "longZ.mp4"
        # 两个正在跑的任务被协作取消，线程在宽限期内退出
        assert _pump(8.0, until=lambda: len(h.rec["cancelled"]) == 2 and len(h.rec["done"]) == 1), (h.state, h.rec)
        assert set(h.rec["cancelled"]) == {"longX.mp4", "longY.mp4"}
        # 剩下的 longZ.mp4 没被删掉，之后照常运行并完成
        assert _pump(8.0, until=lambda: h.rows()["longZ.mp4"] == "已完成" and h.state["now"] == 0), (h.state, h.rows())
        assert h.rec["errors"] == [] and h.rec["done"] == ["longZ.mp4"]

    def test_clear_selected_records_resets_row_and_reprocesses_successfully(self, ui_batch, tmp_path, isolated_appdata):
        from videocaptioner.core.utils import processed_ledger as L

        h = ui_batch
        w = h.w
        root, paths = _mk_files(tmp_path, ["cA.mp4", "cB.mp4", "cC.mp4"])
        for p in paths:
            L.mark_processed(p, output_path=p + ".old.mp4")
        w.add_files(paths)
        _pump(0.05)
        # 把三行都标成已完成（100%）——模拟之前成功处理过
        for p in paths:
            w.on_task_completed(p)
        for r in range(3):
            assert w.task_table.item(r, 2).text() == "已完成"
            assert w.task_table.cellWidget(r, 1).value() == 100
        w.set_row_checked(1, True)  # 只清除 cB
        assert w.clear_selected_records() == 1
        assert L.is_processed(paths[0]) is True and L.is_processed(paths[1]) is False and L.is_processed(paths[2]) is True
        assert L.is_reprocess_requested(paths[1]) is True
        assert L.is_reprocess_requested(paths[0]) is False and L.is_reprocess_requested(paths[2]) is False
        # 只有被勾选的已完成行重置为等待中，进度归零、tooltip 说明；其它行不动
        assert w.task_table.item(1, 2).text() == "等待中"
        assert w.task_table.cellWidget(1, 1).value() == 0
        assert "处理记录已清除" in w.task_table.item(1, 2).toolTip()
        for r in (0, 2):
            assert w.task_table.item(r, 2).text() == "已完成"
            assert w.task_table.cellWidget(r, 1).value() == 100
        # 仍保持勾选 cB，可直接「开始所选」重新处理；成功后重新写入记录并清掉 reprocess 标记
        h.w.batch_thread.enable_ledger(True, "batch")
        try:
            assert w.checked_rows() == [1]
            assert w.start_selected_tasks() == 1
            assert _pump(8.0, until=lambda: h.rows()["cB.mp4"] == "已完成" and len(h.rec["done"]) == 1), (h.rec, h.rows())
        finally:
            h.w.batch_thread.enable_ledger(False)
        assert L.is_processed(paths[1]) is True
        assert L.is_reprocess_requested(paths[1]) is False
        assert L.processed_count() == 3
        assert set(h.state["started"]) == {"cB.mp4"}  # 只有清除记录的那个重新跑了（Z 没被派发）
        assert len(h.rec["done"]) == 1
        # 没有记录的行再清除 → 返回 0、不改状态
        w.clear_checked_rows()
        L.clear_processed_for([paths[0]])
        w.set_row_checked(0, True)
        # cA 的记录刚被删了但界面仍显示已完成；清除所选只对记录表里存在记录的条目生效
        assert w.clear_selected_records() == 0
        assert w.task_table.item(0, 2).text() == "已完成"

    def test_pause_blocks_start_selected_and_clear_tasks_resets_selection(self, ui_batch, tmp_path):
        h = ui_batch
        w = h.w
        root, paths = _mk_files(tmp_path, ["longP1.mp4", "longP2.mp4", "W.mp4"])
        w.add_files(paths)
        _pump(0.05)
        w.start_all_btn.click()
        assert _pump(3.0, until=lambda: h.state["now"] == 2), h.state
        w.pause_btn.click()
        assert _pump(5.0, until=lambda: len(h.rec["paused"]) == 2), (h.rec, h.rows())
        assert w._paused is True and w.batch_thread.is_paused is True
        w.set_row_checked(2, True)  # W 仍是等待中
        assert w.start_selected_tasks() == 0  # 暂停期间不派发任何任务
        assert _pump(0.6, until=lambda: False) is False
        assert h.state["now"] == 0 and h.rows()["W.mp4"] == "等待中"
        w.set_row_checked(0, True)  # 已暂停的行也在勾选里
        assert w.start_selected_tasks() == 0
        assert h.state["now"] == 0
        # 清空列表：调度器停止、勾选复位、全选框恢复禁用未选
        w.clear_tasks()
        _pump(0.2)
        assert w.task_table.rowCount() == 0
        assert w.checked_rows() == [] and w.batch_btn.text() == "批量操作"
        assert w.select_all_checkbox.checkState() == 0 and w.select_all_checkbox.isEnabled() is False
        assert w._paused is False and w.batch_thread.is_paused is False
        # 再加新任务：没有残留勾选
        w.add_files([paths[2]])
        _pump(0.05)
        assert w.task_table.rowCount() == 1 and w.checked_rows() == []
        assert w.select_all_checkbox.isEnabled() is True and w.select_all_checkbox.checkState() == 0


# ============================================================ 自动批量处理页


class TestAutoBatchSelectionUI:
    def test_batch_button_is_next_to_clear_and_remove_selected_ignores_files(self, ui_auto, tmp_path):
        from PyQt5.QtCore import Qt

        from videocaptioner.core.utils import processed_ledger as L

        h = ui_auto
        w = h.w
        top = w.layout().itemAt(0).layout()
        widgets = [top.itemAt(i).widget() for i in range(top.count())]
        assert widgets.index(w.batch_btn) == widgets.index(w.clear_btn) + 1
        root, paths = _mk_files(tmp_path, ["i0.mp4", "i1.mp4", "i2.mp4", "i3.mp4"], sub="watch_ignore")
        w.add_folders([str(root)])
        _pump(0.3)
        assert w.task_table.rowCount() == 4
        assert w.restore_ignored_action.isVisible() is False
        # 勾选 i1（行 1）与 i3（行 3）→ 删除所选
        w.set_row_checked(1, True)
        w.set_row_checked(3, True)
        assert w.remove_selected_tasks() == 2
        names = [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]
        assert names == ["i0.mp4", "i2.mp4"]
        assert w.checked_rows() == []
        # 记入忽略列表、文件仍在磁盘；菜单出现「恢复已忽略的文件（2 个）」
        assert L.is_ignored(paths[1]) is True and L.is_ignored(paths[3]) is True
        assert L.is_ignored(paths[0]) is False
        assert all(os.path.isfile(p) for p in paths)
        assert w.restore_ignored_action.isVisible() is True and w.restore_ignored_action.isEnabled() is True
        assert "2" in w.restore_ignored_action.text()
        stats = w.stats_label.text()
        assert "列表 2 个视频" in stats and "等待 2" in stats
        # 再次定时扫描：被忽略的两个不会回来，已有的也不会重复
        assert w.scan_now() == []
        assert w.task_table.rowCount() == 2
        # 点菜单「恢复已忽略的文件」→ 忽略清空、重新扫描补回列表、按钮隐藏
        assert w.restore_ignored_action.isVisible() is True
        w.restore_ignored_action.trigger()
        _pump(0.1)
        assert L.load_ignored() == []
        assert w.task_table.rowCount() == 4
        assert {w.task_table.item(r, 0).text() for r in range(4)} == {"i0.mp4", "i1.mp4", "i2.mp4", "i3.mp4"}
        assert w.restore_ignored_action.isVisible() is False
        assert "4" in w.stats_label.text()
        # 恢复后勾选仍为空、全选框未选且可用
        assert w.checked_rows() == []
        assert w.select_all_checkbox.isEnabled() and w.select_all_checkbox.checkState() == Qt.Unchecked

    def test_clear_selected_records_unignores_and_bypasses_legacy_output(self, ui_auto, tmp_path):
        from videocaptioner.core.utils import processed_ledger as L
        from videocaptioner.core.utils.auto_batch_scanner import expected_output_path

        h = ui_auto
        w = h.w
        root = tmp_path / "watch_legacy"
        root.mkdir()
        a = root / "legacyA.mp4"
        b = root / "legacyB.mp4"
        a.write_bytes(b"a")
        b.write_bytes(b"b")
        out_a = Path(expected_output_path(str(a)))
        out_b = Path(expected_output_path(str(b)))
        out_a.write_bytes(b"old")
        out_b.write_bytes(b"old")
        assert out_a.name == "【旧日】legacyA.mp4"
        w.add_folders([str(root)])
        _pump(0.3)
        # 旁边已有【旧日】成片 → 历史遗留，自动补登记为已处理，不进入任务表
        assert w.task_table.rowCount() == 0
        assert L.is_processed(str(a)) is True and L.is_processed(str(b)) is True
        assert L.load_processed()[L.normalize_key(str(a))]["source"] == "detected"
        # 模拟这两条记录是界面上已有的已完成任务 → 加入任务表并标已完成
        w.add_task_to_table(str(a))
        w.add_task_to_table(str(b))
        _pump(0.05)
        for p in (a, b):
            w.on_task_completed(str(p))
        assert [w.task_table.item(r, 2).text() for r in range(2)] == ["已完成", "已完成"]
        # 假设 a 之前还被标成忽略：清除记录应同时解除忽略
        L.ignore_paths([str(a)])
        w.clear_checked_rows()
        w.set_row_checked(0, True)  # 只清除 a
        assert w.clear_selected_records() == 1
        assert L.is_processed(str(a)) is False and L.is_processed(str(b)) is True
        assert L.is_reprocess_requested(str(a)) is True and L.is_reprocess_requested(str(b)) is False
        assert L.is_ignored(str(a)) is False
        # a 行重置为等待中，b 仍是已完成；旧成片文件本身没被删除
        assert w.task_table.item(0, 2).text() == "等待中"
        assert w.task_table.item(1, 2).text() == "已完成"
        assert out_a.is_file() and out_b.is_file()
        # 即使 a 旁边仍有旧成片，清除记录后重扫也不再把它当历史已处理：
        # 清空任务表（不触碰记录表）再扫描 → a 重新被列为未处理（等待中），b 不会
        w.clear_tasks()
        _pump(0.1)
        added = w.scan_now()
        assert [os.path.basename(p) for p in added] == ["legacyA.mp4"]
        assert w.task_table.rowCount() == 1 and w.task_table.item(0, 0).text() == "legacyA.mp4"
        assert w.task_table.item(0, 2).text() == "等待中"
        assert L.is_processed(str(a)) is False
        # 重新处理成功（调度器写记录）→ reprocess 标记自动清除，之后按记录表判断不再加入
        h.w.batch_thread.enable_ledger(True, "auto")
        try:
            assert L.mark_processed(str(a), output_path=str(out_a), source="auto") is True
            assert L.is_reprocess_requested(str(a)) is False
            w.clear_tasks()
            _pump(0.05)
            assert w.scan_now() == []  # 已有记录 → 不再加入
            assert w.task_table.rowCount() == 0
        finally:
            h.w.batch_thread.enable_ledger(False)

    def test_clear_all_records_unignores_resets_completed_and_rescans(self, ui_auto, tmp_path, monkeypatch):
        import videocaptioner.ui.view.auto_batch_interface as auto_mod
        from videocaptioner.core.utils import processed_ledger as L

        h = ui_auto
        w = h.w
        root, paths = _mk_files(tmp_path, ["allA.mp4", "allB.mp4", "allC.mp4"], sub="watch_clearall")
        # allA、allB 有已处理记录；allC 被忽略（无记录）
        L.mark_processed(paths[0], output_path=paths[0] + ".out")
        L.mark_processed(paths[1], output_path=paths[1] + ".out")
        L.ignore_paths([paths[2]])
        w.add_folders([str(root)])
        _pump(0.3)
        assert w.task_table.rowCount() == 0  # 都不可见：两个已处理、一个被忽略
        w.add_task_to_table(paths[0])
        w.on_task_completed(paths[0])
        _pump(0.05)
        assert w.task_table.item(0, 2).text() == "已完成"
        # 用户点「清空处理记录」并在确认框点确定
        calls = []

        class _FakeBox:
            def __init__(self, *args, **kwargs):
                calls.append(args)

            def exec(self):
                return 1

        monkeypatch.setattr(auto_mod, "MessageBox", _FakeBox)
        removed = w.on_clear_records_clicked()
        assert removed == 2 and len(calls) == 1
        assert L.processed_count() == 0 and L.load_ignored() == []
        # 已完成的 allA 被重置为等待中；allC（之前被忽略）重新扫描后加入；allB 也在列表里（原先已有记录被清）
        assert w.task_table.item(0, 0).text() == "allA.mp4"
        assert w.task_table.item(0, 2).text() == "等待中"
        assert w.task_table.cellWidget(0, 1).value() == 0
        names = {w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())}
        assert names == {"allA.mp4", "allB.mp4", "allC.mp4"}
        assert all(w.task_table.item(r, 2).text() == "等待中" for r in range(3))
        # 确认框取消 → 什么都不动
        class _CancelBox:
            def __init__(self, *args, **kwargs):
                pass

            def exec(self):
                return 0

        L.mark_processed(paths[0], output_path=paths[0] + ".out")
        monkeypatch.setattr(auto_mod, "MessageBox", _CancelBox)
        assert w.on_clear_records_clicked() == 0
        assert L.is_processed(paths[0]) is True

    def test_auto_start_completion_triggers_dispatch_of_waiting_rows(self, ui_auto, tmp_path):
        h = ui_auto
        w = h.w
        root, paths = _mk_files(tmp_path, ["first.mp4", "later.mp4"], sub="watch_autodispatch")
        w.add_folders([str(root)])
        _pump(0.3)
        assert w.task_table.rowCount() == 2
        # 直接打开自动开始：两个都在表里且都被入队，先完成 first
        w.auto_start_btn.setChecked(True)
        _pump(0.05)
        assert _pump(8.0, until=lambda: len(h.rec["done"]) == 2), (h.rec, h.rows())
        assert all(s == "已完成" for s in h.rows().values())
        # 之后出现一个新任务被加入表中但尚未入队（模拟扫描在任务完成前已加入、后来完成时立即补派）
        w.auto_start_btn.setChecked(False)
        _pump(0.05)
        newp = root / "newdrop.mp4"
        newp.write_bytes(b"v")
        w.add_task_to_table(str(newp))
        _pump(0.05)
        assert h.rows()["newdrop.mp4"] == "等待中"
        assert str(newp) not in w.batch_thread.current_tasks
        w.auto_start_btn.setChecked(True)
        _pump(0.05)
        # setChecked(True) 自己会扫描并入队，这里直接验证 on_task_completed 的补派路径：
        # 先清掉调度器登记，只留表里等待行，再触发完成回调
        w.clear_tasks()
        _pump(0.1)
        # clear_tasks 停止调度器；重新手工加两行等待任务，不给调度器
        w.add_task_to_table(str(paths[0]))
        w.add_task_to_table(str(newp))
        _pump(0.05)
        assert str(paths[0]) not in w.batch_thread.current_tasks
        before = list(h.rec["done"])
        w.on_task_completed(str(paths[1]))  # 表中不存在的路径：基类忽略，但仍会尝试补派等待行
        assert _pump(10.0, until=lambda: len(h.rec["done"]) >= len(before) + 2), (h.rec, h.rows())
        assert h.rows()["first.mp4"] == "已完成" and h.rows()["newdrop.mp4"] == "已完成"

    def test_cancel_selected_waiting_refreshes_stats(self, ui_auto, tmp_path):
        h = ui_auto
        w = h.w
        root, paths = _mk_files(tmp_path, ["w0.mp4", "w1.mp4", "w2.mp4", "w3.mp4"], sub="watch_cancel")
        w.add_folders([str(root)])
        _pump(0.3)
        assert "等待 4" in w.stats_label.text()
        w.set_row_checked(1, True)
        w.set_row_checked(3, True)
        assert w.cancel_selected_tasks() == 2
        assert h.rows()["w1.mp4"] == "已取消" and h.rows()["w3.mp4"] == "已取消"
        assert h.rows()["w0.mp4"] == "等待中" and h.rows()["w2.mp4"] == "等待中"
        assert "等待 2" in w.stats_label.text()
        assert "列表 4 个视频" in w.stats_label.text()

    def test_drop_out_of_scope_and_missing_file_reindex_checked_rows(self, ui_auto, tmp_path, monkeypatch):
        from videocaptioner.core.utils import processed_ledger as L

        h = ui_auto
        w = h.w
        root, paths = _mk_files(tmp_path, ["a.mp4", "b.wav", "c.mp4", "d.mp4"], sub="watch_scope")
        w.add_folders([str(root)])
        _pump(0.3)
        assert [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())] == ["a.mp4", "b.wav", "c.mp4", "d.mp4"] or {
            w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())
        } == {"a.mp4", "b.wav", "c.mp4", "d.mp4"}
        # 按文件名定位行：勾选 c.mp4、d.mp4
        names = [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]
        w.set_row_checked(names.index("c.mp4"), True)
        w.set_row_checked(names.index("d.mp4"), True)
        checked_before = [os.path.basename(p) for p in w.checked_file_paths()]
        assert checked_before == ["c.mp4", "d.mp4"]
        # 去掉 wav 后缀 → b.wav 不再在范围内，移出前先从调度器停止（记录 stop_task 调用）
        stopped = []
        orig_stop = w.batch_thread.stop_task
        monkeypatch.setattr(w.batch_thread, "stop_task", lambda fp: (stopped.append(fp), orig_stop(fp))[1])
        L.remove_extensions(["wav"])
        try:
            removed = w.drop_out_of_scope_waiting()
            assert removed == 1
            assert [os.path.basename(p) for p in stopped] == ["b.wav"]
            remaining = [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]
            assert "b.wav" not in remaining and len(remaining) == 3
            # 勾选跟着原来那两行走：行号前移 1，仍指向 c.mp4、d.mp4
            assert w.checked_rows() == [names.index("c.mp4") - 1, names.index("d.mp4") - 1]
            assert [os.path.basename(p) for p in w.checked_file_paths()] == ["c.mp4", "d.mp4"]
            # 已移出的 b.wav 没有进忽略列表（以后恢复后缀时会重新扫到）
            assert L.is_ignored(paths[1]) is False
        finally:
            L.reset_extensions()
        # 等待中的文件从磁盘消失（移到别的目录，不删除）→ 下次扫描移出该行并取消排队项、勾选行号前移
        cur_names = [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]
        moving = cur_names[0]  # a.mp4（未勾选）
        moving_path = str(root / moving)
        if moving != "a.mp4":
            moving_path = next(p for p in paths if os.path.basename(p) == moving)
        moved_to = tmp_path / "elsewhere"
        moved_to.mkdir(exist_ok=True)
        os.replace(moving_path, moved_to / moving)
        stopped.clear()
        before_checked = [os.path.basename(p) for p in w.checked_file_paths()]
        before_rows = w.checked_rows()
        w.scan_now()
        _pump(0.05)
        assert [os.path.basename(p) for p in stopped] == [moving]
        after_names = [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]
        assert moving not in after_names
        # c.mp4、d.mp4 仍在；b.wav 之前只是被后缀设置移出（未忽略、无记录），重置后缀后重扫会再次列入
        assert {"c.mp4", "d.mp4"} <= set(after_names) and "b.wav" in after_names
        assert w.checked_rows() == [r - 1 for r in before_rows]
        assert [os.path.basename(p) for p in w.checked_file_paths()] == before_checked
        # 文件放回原处后（未被忽略）重新扫描可以再次加入
        os.replace(moved_to / moving, root / moving)
        assert w.checked_rows() == [r - 1 for r in before_rows]
        assert [os.path.basename(p) for p in w.checked_file_paths()] == before_checked

    def test_remove_folder_stops_waiting_tasks_of_that_folder_only(self, ui_auto, tmp_path, monkeypatch):
        h = ui_auto
        w = h.w
        root1, p1 = _mk_files(tmp_path, ["f1a.mp4"], sub="watch_rm_1")
        root2, p2 = _mk_files(tmp_path, ["f2a.mp4"], sub="watch_rm_2")
        w.add_folders([str(root1), str(root2)])
        _pump(0.3)
        assert w.task_table.rowCount() == 2
        stopped = []
        orig_stop = w.batch_thread.stop_task
        monkeypatch.setattr(w.batch_thread, "stop_task", lambda fp: (stopped.append(fp), orig_stop(fp))[1])
        # 勾选 f2a（行 1）；移除文件夹 1 后，剩下的 f2a 应移动到行 0 并保持勾选
        names = [w.task_table.item(r, 0).text() for r in range(2)]
        w.set_row_checked(names.index("f2a.mp4"), True)
        assert w.remove_folder(str(root1)) is True
        assert stopped == [p1[0]]
        assert [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())] == ["f2a.mp4"]
        assert w.checked_rows() == [0]
        assert w.checked_file_paths() == [p2[0]]
        assert os.path.isfile(p1[0]) and os.path.isfile(p2[0])  # 移除监听文件夹不删文件
