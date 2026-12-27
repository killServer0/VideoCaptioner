"""缓存统计/清理（设置页「清除缓存」）的回归测试。

核心：按盘符汇总、三类残留识别、占用/最近写入/更新中/进程引用保护、只回收可清理项、
缓存句柄 close/reopen 时序；UI：设置页卡片、忙碌状态探测、对话框展示与清理结果。
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None
OLD = 3600.0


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


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _age(root: Path, mtime: float) -> None:
    items = sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True)
    for p in items:
        try:
            os.utime(p, (mtime, mtime))
        except OSError:
            pass
    os.utime(root, (mtime, mtime))


def _make_env(tmp_path: Path):
    """固定的一套小缓存：应用缓存 1100 + 更新包 5500 + 临时残留 330 = 6930 B。"""
    appdata = tmp_path / "appdata"
    temp = tmp_path / "temp"
    old = time.time() - OLD
    _write(appdata / "cache" / "asr_results" / "cache.db", b"a" * 1000)
    _write(appdata / "cache" / "ass_preview.png", b"p" * 100)
    _write(appdata / "updates" / "VideoCaptioner-Setup-old.exe", b"u" * 5000)
    _write(appdata / "updates" / "setup.part", b"q" * 500)
    _write(temp / "VideoCaptioner_update_100.bat", b"b" * 10)
    _write(temp / "temp_subtitle.ass", b"t" * 20)
    _write(temp / "rounded_subtitle_demo" / "frame.png", b"r" * 300)
    _write(temp / "notes.txt", b"not ours")
    _age(appdata, old)
    _age(temp, old)
    return appdata, temp


class _FakeRecycle:
    """测试替身：不碰真实回收站，把目标移动到一个本地 bin 目录（保留文件）。"""

    def __init__(self, bin_dir: Path):
        self.bin_dir = bin_dir
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.calls = []

    def __call__(self, paths):
        self.calls.append([str(p) for p in paths])
        for p in paths:
            src = Path(p)
            if not src.exists():
                continue
            target = self.bin_dir / src.name
            n = 1
            while target.exists():
                n += 1
                target = self.bin_dir / f"{src.name}_{n}"
            shutil.move(str(src), str(target))
        return True


# ============================================================================ 核心
class TestScan:
    def test_groups_three_kinds_by_drive(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        report = C.scan_cache(
            appdata_path=appdata,
            temp_dir=temp,
            updating=False,
            referenced_paths=[],
        )
        assert report.total_bytes == 6930
        assert report.clearable_bytes == 6930
        assert report.protected_bytes == 0
        assert len(report.items) == 7
        kinds = {i.kind for i in report.items}
        assert kinds == {C.KIND_APP_CACHE, C.KIND_UPDATES, C.KIND_TEMP}
        assert all("notes.txt" not in i.path for i in report.items)
        drive = C.drive_of(tmp_path)
        summaries = report.drive_summaries()
        assert list(summaries) == [drive]
        assert summaries[drive].total_bytes == 6930
        assert summaries[drive].clearable_items == 7

    def test_busy_tasks_protect_only_app_cache(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        report = C.scan_cache(
            appdata_path=appdata,
            temp_dir=temp,
            busy_reasons=["批量处理任务运行中"],
            updating=False,
            referenced_paths=[],
        )
        app_items = [i for i in report.items if i.kind == C.KIND_APP_CACHE]
        assert app_items and all("任务运行中" in i.skip_reason for i in app_items)
        assert all(i.clearable for i in report.items if i.kind != C.KIND_APP_CACHE)

    def test_recent_write_and_process_reference_are_protected(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        fresh = temp / "VideoCaptioner_update_999.bat"
        _write(fresh, b"fresh")  # 刚写入，mtime = now
        ref = temp / "VideoCaptioner_update_100.bat"
        report = C.scan_cache(
            appdata_path=appdata,
            temp_dir=temp,
            updating=False,
            referenced_paths=[ref],
        )
        by_name = {Path(i.path).name: i for i in report.items}
        assert "最近" in by_name[fresh.name].skip_reason
        assert "进程正在使用" in by_name[ref.name].skip_reason
        assert by_name["temp_subtitle.ass"].clearable

    def test_update_in_progress_protects_update_packages(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        report = C.scan_cache(
            appdata_path=appdata,
            temp_dir=temp,
            updating=True,
            referenced_paths=[],
        )
        updates = [i for i in report.items if i.kind == C.KIND_UPDATES]
        assert updates and all("更新下载/安装进行中" in i.skip_reason for i in updates)

    def test_locked_file_is_protected(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        locked = temp / "temp_subtitle.ass"
        with open(locked, "rb"):
            report = C.scan_cache(
                appdata_path=appdata,
                temp_dir=temp,
                updating=False,
                referenced_paths=[],
            )
        item = next(i for i in report.items if Path(i.path) == locked)
        assert "文件正在被使用" in item.skip_reason

    def test_format_size_and_drive(self):
        from videocaptioner.core.utils import cache_cleanup as C

        assert C.format_size(0) == "0 B"
        assert C.format_size(512) == "512 B"
        assert C.format_size(1024) == "1 KB"
        assert C.format_size(1536) == "1.5 KB"
        assert C.format_size(1024 * 1024) == "1 MB"
        assert C.drive_of(r"C:\Users\x") == "C:"
        assert C.drive_of("D:/VideoCaptioner") == "D:"


class TestClear:
    def test_clear_moves_clearable_items_and_keeps_unrelated(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        fake = _FakeRecycle(tmp_path / "fake_bin")
        events = []

        def close():
            events.append("close")

        def reopen():
            events.append("reopen")

        result = C.clear_cache(
            appdata_path=appdata,
            temp_dir=temp,
            updating=False,
            referenced_paths=[],
            cache_hooks=(close, reopen),
            recycle_fn=fake,
        )
        assert len(result.removed) == 7
        assert result.moved_bytes == 6930
        assert result.skipped == [] and result.failed == []
        assert events == ["close", "reopen"]
        assert fake.bin_dir.is_dir()
        assert not (appdata / "cache" / "asr_results" / "cache.db").exists()
        assert not (appdata / "updates" / "VideoCaptioner-Setup-old.exe").exists()
        assert not (temp / "VideoCaptioner_update_100.bat").exists()
        assert not (temp / "rounded_subtitle_demo").exists()
        assert (temp / "notes.txt").exists()  # 不是本软件的缓存，不碰
        assert (appdata / "cache").is_dir()  # 只移内容，不删缓存根目录

    def test_clear_rechecks_locks_and_recent_writes(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        locked = temp / "temp_subtitle.ass"
        with open(locked, "rb"):
            result = C.clear_cache(
                appdata_path=appdata,
                temp_dir=temp,
                updating=False,
                referenced_paths=[],
                recycle_fn=_FakeRecycle(tmp_path / "bin"),
            )
        assert locked.exists()
        skipped = {Path(i.path).name: i.skip_reason for i in result.skipped}
        assert "文件正在被使用" in skipped[locked.name]
        assert not (temp / "VideoCaptioner_update_100.bat").exists()

    def test_hooks_only_when_app_cache_candidate(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata = tmp_path / "appdata"
        temp = tmp_path / "temp"
        temp.mkdir()
        _write(temp / "VideoCaptioner_update_7.bat", b"x")
        _age(temp, time.time() - OLD)
        events = []
        result = C.clear_cache(
            appdata_path=appdata,
            temp_dir=temp,
            updating=False,
            referenced_paths=[],
            cache_hooks=(lambda: events.append("close"), lambda: events.append("reopen")),
            recycle_fn=_FakeRecycle(tmp_path / "bin"),
        )
        assert len(result.removed) == 1
        assert events == []  # 没有应用缓存 → 不需要关/开缓存句柄

    def test_recycle_failure_keeps_files_and_reopens_caches(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        events = []

        def noop_recycle(paths):
            return False  # 一个都没移动

        result = C.clear_cache(
            appdata_path=appdata,
            temp_dir=temp,
            updating=False,
            referenced_paths=[],
            cache_hooks=(lambda: events.append("close"), lambda: events.append("reopen")),
            recycle_fn=noop_recycle,
        )
        assert result.removed == []
        assert len(result.failed) == 7
        assert all("移入回收站失败" in i.skip_reason for i in result.failed)
        assert events == ["close", "reopen"]
        assert (appdata / "cache" / "asr_results" / "cache.db").exists()
        assert (temp / "temp_subtitle.ass").exists()

    def test_close_hook_failure_skips_app_cache_only(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)

        def bad_close():
            raise RuntimeError("locked")

        result = C.clear_cache(
            appdata_path=appdata,
            temp_dir=temp,
            updating=False,
            referenced_paths=[],
            cache_hooks=(bad_close, lambda: None),
            recycle_fn=_FakeRecycle(tmp_path / "bin"),
        )
        app_items = [i for i in result.skipped if i.kind == C.KIND_APP_CACHE]
        assert app_items and all("无法暂时关闭缓存句柄" in i.skip_reason for i in app_items)
        assert (appdata / "cache" / "asr_results" / "cache.db").exists()  # 没被移动
        assert not (temp / "temp_subtitle.ass").exists()  # 其它类别照常清理

    def test_busy_tasks_skip_all_app_cache_but_clear_temp(self, tmp_path):
        from videocaptioner.core.utils import cache_cleanup as C

        appdata, temp = _make_env(tmp_path)
        result = C.clear_cache(
            appdata_path=appdata,
            temp_dir=temp,
            busy_reasons=["网盘流水线任务运行中"],
            updating=False,
            referenced_paths=[],
            cache_hooks=(lambda: None, lambda: None),
            recycle_fn=_FakeRecycle(tmp_path / "bin"),
        )
        assert (appdata / "cache" / "asr_results" / "cache.db").exists()
        assert not (temp / "temp_subtitle.ass").exists()
        assert any("任务运行中" in i.skip_reason for i in result.skipped)


# ============================================================================ UI
class TestSettingsUI:
    def test_settings_page_has_cache_card_and_summary(self, tmp_path, monkeypatch):
        import videocaptioner.config as vc_config
        import videocaptioner.ui.view.setting_interface as SI
        from videocaptioner.core.utils import cache_cleanup as C

        _qapp()
        appdata, temp = _make_env(tmp_path)
        monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
        monkeypatch.setattr(vc_config, "SETTINGS_PATH", tmp_path / "settings.json")
        report = C.scan_cache(appdata_path=appdata, temp_dir=temp, updating=False, referenced_paths=[])
        monkeypatch.setattr(SI, "scan_cache", lambda **kw: report)
        from PyQt5.QtWidgets import QWidget

        host = QWidget()
        host.resize(1000, 900)
        host.show()
        page = SI.SettingInterface(host)
        page.resize(1000, 900)
        page.show()
        try:
            _pump(0.35)
            card = page.cacheCleanupCard
            assert card.titleLabel.text() == "清除缓存"
            assert card.button.text() == "清除缓存"
            assert "可清理" in card.contentLabel.text()
            assert C.drive_of(tmp_path) in card.contentLabel.text()
            assert card in page.saveGroup.cardLayout._ExpandLayout__widgets
        finally:
            page.hide()
            page.deleteLater()
            host.close()
            host.deleteLater()
            _pump(0.1)

    def test_busy_state_detects_pages_and_update(self, tmp_path, monkeypatch):
        import videocaptioner.config as vc_config
        import videocaptioner.ui.view.setting_interface as SI
        from videocaptioner.core.utils import cache_cleanup as C

        _qapp()
        monkeypatch.setattr(vc_config, "APPDATA_PATH", tmp_path / "appdata")
        monkeypatch.setattr(vc_config, "SETTINGS_PATH", tmp_path / "settings.json")
        monkeypatch.setattr(SI, "scan_cache", lambda **kw: C.CacheReport(items=[], scanned_at=time.time()))
        from PyQt5.QtWidgets import QWidget

        host = QWidget()
        host._any_processing_running = lambda: True
        host.mediaPipelineInterface = SimpleNamespace(_is_running=lambda: True)
        host.homeInterface = SimpleNamespace(_single_job_id="job-1")
        page = SI.SettingInterface(host)
        try:
            reasons, _updating = page._cache_busy_state()
            assert any("批量" in r for r in reasons)
            assert any("网盘流水线" in r for r in reasons)
            assert any("单文件" in r for r in reasons)
        finally:
            page.deleteLater()
            host.deleteLater()
            _pump(0.1)

    def test_cache_card_click_opens_dialog(self, tmp_path, monkeypatch):
        import videocaptioner.config as vc_config
        import videocaptioner.ui.view.setting_interface as SI
        from videocaptioner.core.utils import cache_cleanup as C

        _qapp()
        monkeypatch.setattr(vc_config, "APPDATA_PATH", tmp_path / "appdata")
        monkeypatch.setattr(vc_config, "SETTINGS_PATH", tmp_path / "settings.json")
        monkeypatch.setattr(SI, "scan_cache", lambda **kw: C.CacheReport(items=[], scanned_at=time.time()))
        seen = {}

        class FakeDialog:
            def __init__(self, parent=None, **kwargs):
                seen["parent"] = parent
                seen["kwargs"] = kwargs
                seen["exec"] = False

            def exec(self):
                seen["exec"] = True
                return 0

        monkeypatch.setattr(SI, "CacheCleanupDialog", FakeDialog)
        from PyQt5.QtWidgets import QWidget

        host = QWidget()
        page = SI.SettingInterface(host)
        try:
            page.cacheCleanupCard.button.click()
            _pump(0.05)
            assert seen["exec"] is True
            assert seen["parent"] is page
            assert "state_provider" in seen["kwargs"]
            assert seen["kwargs"]["cache_hooks"][0].__name__ == "close_all_caches"
        finally:
            page.deleteLater()
            host.deleteLater()
            _pump(0.1)


class TestDialog:
    def test_dialog_lists_drives_and_protected_reasons(self, tmp_path):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core.utils import cache_cleanup as C
        from videocaptioner.ui.components.CacheCleanupDialog import CacheCleanupDialog

        _qapp()
        appdata, temp = _make_env(tmp_path)
        _write(temp / "VideoCaptioner_update_new.bat", b"fresh")
        host = QWidget()
        host.resize(900, 800)
        host.show()
        dlg = CacheCleanupDialog(host, appdata_path=appdata, temp_dir=temp, state_provider=lambda: ([], False))
        dlg.show()
        try:
            _pump(0.2)
            assert "可以安全清理" in dlg.summaryLabel.text()
            text = dlg.detail.toPlainText()
            assert C.drive_of(tmp_path) in text
            assert "正在使用/写入" in text
            assert "最近" in text
            assert "不会清理" in text
            assert dlg.yesButton.text() == "清除缓存"
        finally:
            dlg.reject()
            _pump(0.3)
            dlg.deleteLater()
            host.close()
            host.deleteLater()

    def test_dialog_clear_runs_worker_and_updates_report(self, tmp_path):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core.utils import cache_cleanup as C
        from videocaptioner.ui.components.CacheCleanupDialog import CacheCleanupDialog

        _qapp()
        appdata, temp = _make_env(tmp_path)
        fresh = temp / "VideoCaptioner_update_new.bat"
        _write(fresh, b"fresh")
        fake = _FakeRecycle(tmp_path / "bin")

        def fake_clear(**kwargs):
            return C.clear_cache(**kwargs, recycle_fn=fake)

        host = QWidget()
        host.resize(900, 800)
        host.show()
        dlg = CacheCleanupDialog(
            host,
            appdata_path=appdata,
            temp_dir=temp,
            state_provider=lambda: ([], False),
            clear_fn=fake_clear,
        )
        dlg.show()
        try:
            _pump(0.2)
            assert dlg.report.clearable_items()
            dlg.yesButton.click()
            assert _pump(8.0, until=lambda: dlg._cleared), dlg.resultLabel.text()
            assert "移入回收站" in dlg.resultLabel.text()
            assert "跳过" in dlg.resultLabel.text()
            assert dlg.yesButton.text() == "关闭"
            assert fresh.exists()  # 最近写入 → 跳过
            assert not (temp / "temp_subtitle.ass").exists()
            assert not (appdata / "updates" / "VideoCaptioner-Setup-old.exe").exists()
        finally:
            dlg.reject()
            _pump(0.3)
            dlg.deleteLater()
            host.close()
            host.deleteLater()
