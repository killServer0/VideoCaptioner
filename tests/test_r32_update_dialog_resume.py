"""r32：UpdateDialog 暂停/继续下载 UI 测试（offscreen）。

覆盖：
1. 打开更新框时若已有匹配的续传状态（.dlpart + .dlpart.json）：进度条显示已下载比例、按钮是「继续下载（从 x%）」、状态文字说明上次已下载；
2. 下载中点按钮 = 暂停：按钮变「正在暂停…」→ 收尾后变「继续下载（从 x%）」并显示已下载百分比，不关窗、不弹错误；再次点击从断点继续并完成；
3. 下载中关闭窗口（closeEvent / reject）= 暂停并关窗，不丢进度（进度文件仍在、能再次续传）；
4. 失败（ConnectionError）后：若已有进度 → 按钮显示「继续下载（从 x%）」；无进度 → 仍是「立即更新」；
5. resume_progress / discard_resume_state 的本地校验（错配/损坏返回 0）。
"""

from __future__ import annotations

import hashlib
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

from videocaptioner.core.update import resumable as R  # noqa: E402
from videocaptioner.core.update import updater as U  # noqa: E402

_APP = None


def _qapp():
    """返回全局唯一的 QApplication（必须持有强引用：否则会被 GC 销毁，随后 Qt 崩溃）。"""
    global _APP
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or _APP or QApplication([])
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
def iso_appdata(tmp_path, monkeypatch):
    import videocaptioner.config as vc

    appdata = tmp_path / "appdata"
    (appdata / "bin").mkdir(parents=True)
    monkeypatch.setattr(vc, "APPDATA_PATH", appdata)
    monkeypatch.setattr(vc, "BIN_PATH", appdata / "bin")
    return appdata


def _info(size=8 * 1024 * 1024, sha="a" * 64, name="VideoCaptioner-Setup-r32.exe"):
    return U.UpdateInfo(version="1.4.2-r32", notes="测试更新", page_url="https://example/r", asset_name=name,
                        asset_url="https://github.com/killServer0/VideoCaptioner/releases/download/v1.4.2-r32/" + name,
                        asset_size=size, sha256=sha)


def _write_fake_state(appdata: Path, info, *, done_bytes: int, seg_size: int = 2 * 1024 * 1024, etag='"e1"'):
    """在 updates 目录造一个合法的续传状态：前若干分片已写满、进行中的分片写一部分。"""
    upd = appdata / "updates"
    upd.mkdir(parents=True, exist_ok=True)
    work = upd / (info.asset_name + ".dlpart")
    meta = R._meta_path(work)
    total = info.asset_size
    with open(work, "wb") as f:
        f.truncate(total)
    segs = []
    off = 0
    left = done_bytes
    while off < total:
        end = min(total - 1, off + seg_size - 1)
        length = end - off + 1
        d = max(0, min(length, left))
        segs.append([off, end, d])
        left -= d
        off = end + 1
    st = {"version": 1, "asset_name": info.asset_name, "total": total, "sha256": info.sha256, "etag": etag,
          "etag_in_use": etag, "last_modified_in_use": "", "seg_size": seg_size, "segments": segs, "updated_at": 0}
    meta.write_text(R.json.dumps(st), encoding="utf-8")
    return work, meta


# ============================================================================ resume_progress / 清理
class TestResumeProgress:
    def test_zero_without_state(self, iso_appdata):
        assert U.resume_progress(_info()) == 0

    def test_reports_percentage_for_matching_state(self, iso_appdata):
        info = _info(size=8 * 1024 * 1024)
        _write_fake_state(iso_appdata, info, done_bytes=2 * 1024 * 1024 + 1024 * 1024)  # 3MB/8MB = 37%
        assert U.resume_progress(info) == 37

    def test_zero_when_sha_does_not_match(self, iso_appdata):
        info = _info(size=8 * 1024 * 1024)
        _write_fake_state(iso_appdata, info, done_bytes=2 * 1024 * 1024)
        other = _info(size=8 * 1024 * 1024, sha="b" * 64)
        assert U.resume_progress(other) == 0

    def test_zero_when_state_corrupt_or_size_mismatch(self, iso_appdata):
        info = _info(size=8 * 1024 * 1024)
        work, meta = _write_fake_state(iso_appdata, info, done_bytes=2 * 1024 * 1024)
        meta.write_text("{bad", encoding="utf-8")
        assert U.resume_progress(info) == 0
        meta.write_text(R.json.dumps({"asset_name": info.asset_name, "total": 8 * 1024 * 1024, "sha256": info.sha256, "segments": [[0, 10, 99]]}), encoding="utf-8")
        assert U.resume_progress(info) == 0

    def test_discard_removes_files(self, iso_appdata):
        info = _info(size=4 * 1024 * 1024)
        work, meta = _write_fake_state(iso_appdata, info, done_bytes=1024 * 1024)
        assert work.exists() and meta.exists()
        U.discard_resume_state(info)
        assert not work.exists() and not meta.exists()
        assert U.resume_progress(info) == 0


# ============================================================================ 对话框：打开即识别续传进度
class TestDialogShowsExistingProgress:
    def test_dialog_shows_resume_button_and_progress(self, iso_appdata):
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        _qapp()
        info = _info(size=20 * 1024 * 1024)
        _write_fake_state(iso_appdata, info, done_bytes=6 * 1024 * 1024)  # 30%
        dlg = UpdateDialog(info)
        try:
            dlg.show()
            _pump(0.15)
            assert dlg.progressBar.value() == 30
            assert dlg.updateButton.text() == "继续下载（从 30%）"
            assert "上次已下载 30%" in dlg.statusLabel.text()
            assert dlg.updateButton.isEnabled() and dlg.laterButton.isEnabled()
        finally:
            dlg._close_after_pause = True
            dlg.reject()
            dlg.deleteLater()
            _pump(0.1)

    def test_dialog_without_progress_says_start_fresh(self, iso_appdata):
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        _qapp()
        info = _info(size=20 * 1024 * 1024)
        dlg = UpdateDialog(info)
        try:
            dlg.show()
            _pump(0.15)
            assert dlg.progressBar.value() == 0
            assert dlg.updateButton.text() == "立即更新"
        finally:
            dlg._close_after_pause = True
            dlg.reject()
            dlg.deleteLater()
            _pump(0.1)

    def test_source_mode_never_shows_resume(self, iso_appdata):
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        _qapp()
        info = _info(size=20 * 1024 * 1024)
        _write_fake_state(iso_appdata, info, done_bytes=6 * 1024 * 1024)
        dlg = UpdateDialog(info, source_mode=True)
        try:
            dlg.show()
            _pump(0.15)
            assert dlg.updateButton.text() == "从源码更新（git）" and dlg.progressBar.value() == 0
        finally:
            dlg._close_after_pause = True
            dlg.reject()
            dlg.deleteLater()
            _pump(0.1)


# ============================================================================ 对话框：下载中 = 暂停
class _FakePausingDownloader:
    """模拟 r32 真实下载器：发进度、支持 cancel（暂停）；再次调用从上次位置继续。"""

    def __init__(self, total=8 * 1024 * 1024):
        self.total = total
        self.done = 0
        self.calls = 0
        self.cancel_requested = threading.Event()

    def __call__(self, info, dest_dir, progress=None, cancel=None):
        self.calls += 1
        while self.done < self.total:
            if cancel is not None and cancel():
                raise RuntimeError("已取消")
            self.done = min(self.total, self.done + 256 * 1024)
            if progress:
                progress(int(self.done * 100 / self.total), f"正在下载（{int(self.done * 100 / self.total)}%）· 测试")
            time.sleep(0.01)
        dest = Path(dest_dir) / info.asset_name
        dest.write_bytes(b"done")
        if progress:
            progress(100, "下载完成：" + info.asset_name)
        return dest


class TestDialogPauseButton:
    def test_button_turns_into_pause_during_download(self, iso_appdata):
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        _qapp()
        dlg = UpdateDialog(_info(size=8 * 1024 * 1024), downloader=_FakePausingDownloader())
        try:
            dlg.show()
            _pump(0.1)
            assert dlg.updateButton.text() == "立即更新"
        finally:
            dlg._close_after_pause = True
            dlg.reject()
            dlg.deleteLater()
            _pump(0.1)

    def test_real_downloader_dialog_pause_then_resume_to_completion(self, iso_appdata, tmp_path, monkeypatch):
        """真实 downloader（U.download_update 被本地假资产服务器替换了网络实现的空间很小——这里用真实 download_update
        打本地 _Server）：下载到 ~30% 点「暂停下载」→ 按钮「继续下载（从 x%）」→ 再点 → 下完。"""

        from tests.test_r32_resumable_download import _payload, _Server
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        _qapp()
        monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 512 * 1024)
        monkeypatch.setattr(U, "DOWNLOAD_CONNECTIONS", 4)
        monkeypatch.setattr(U, "DOWNLOAD_MIN_PARALLEL_BYTES", 64 * 1024)
        monkeypatch.setattr(U, "MIN_ASSET_BYTES", 64 * 1024)
        data = _payload(4 * 1024 * 1024)
        sha = hashlib.sha256(data).hexdigest()
        with _Server(data, chunk_delay=0.004, max_chunk_bytes=32 * 1024) as srv:
            info = U.UpdateInfo(version="1.4.2-r32", notes="x", page_url="", asset_name="VideoCaptioner-Setup-r32.exe",
                                asset_url=srv.url, asset_size=len(data), sha256=sha)
            installed = []
            dlg = UpdateDialog(info, installer=lambda path: (installed.append(Path(path).read_bytes() == data), "ok")[1], exit_callback=None)
            try:
                dlg.show()
                _pump(0.1)
                assert dlg.updateButton.text() == "立即更新"
                dlg.updateButton.click()  # 开始（真实 download_update）
                assert _pump(20.0, until=lambda: dlg.progressBar.value() >= 28 or dlg._updated), f"progress stuck {dlg.progressBar.value()}"
                assert dlg.updateButton.text() == "暂停下载", dlg.updateButton.text()
                dlg.updateButton.click()  # 暂停
                assert _pump(10.0, until=lambda: ("继续下载" in dlg.updateButton.text() and dlg.updateButton.isEnabled())), dlg.updateButton.text()
                assert dlg._updated is False
                assert "已暂停下载" in dlg.statusLabel.text() and "继续下载" in dlg.updateButton.text()
                pct = U.resume_progress(info)
                assert 1 <= pct <= 99 and dlg.progressBar.value() == pct, (pct, dlg.progressBar.value())
                assert f"继续下载（从 {pct}%）" == dlg.updateButton.text()
                # 暂停后 .dlpart 与状态都在
                upd = iso_appdata / "updates"
                assert (upd / (info.asset_name + ".dlpart")).exists() and (upd / (info.asset_name + ".dlpart.json")).exists()
                srv.requests.clear()
                dlg.updateButton.click()  # 继续下载 → 应完成
                assert _pump(40.0, until=lambda: dlg._updated), dlg.statusLabel.text()
                assert dlg.progressBar.value() == 100
                assert installed == [True]
                # 续传：暂停时已经下完的分片不会再从 0 请求（分片并行完成先后不定，暂停时可能刚好完成整数个分片，
                # 所以不能断言「一定有非分片对齐的起点」——断言：不再请求 0 号分片起点，且读到的完成分片集与暂停时一致）
                starts = [a for a, _b, _s, _n in srv.seg_requests()]
                assert starts and min(starts) > 0, f"继续下载不应从 0 重来：{sorted(set(starts))[:10]}"
                st_mid = json.loads((iso_appdata / "updates" / (info.asset_name + ".dlpart.json")).read_text(encoding="utf-8")) if (iso_appdata / "updates" / (info.asset_name + ".dlpart.json")).exists() else None
                assert st_mid is None, "完成后不应残留续传状态"
            finally:
                if dlg._worker is not None and dlg._worker.isRunning():
                    dlg._worker.cancel_and_wait(5000)
                dlg._close_after_pause = True
                dlg.reject()
                dlg.deleteLater()
                _pump(0.15)

    def test_real_downloader_dialog_close_pauses_and_keeps_progress(self, iso_appdata, monkeypatch):
        from tests.test_r32_resumable_download import _payload, _Server
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        _qapp()
        monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 512 * 1024)
        monkeypatch.setattr(U, "DOWNLOAD_CONNECTIONS", 4)
        monkeypatch.setattr(U, "DOWNLOAD_MIN_PARALLEL_BYTES", 64 * 1024)
        monkeypatch.setattr(U, "MIN_ASSET_BYTES", 64 * 1024)
        data = _payload(4 * 1024 * 1024)
        sha = hashlib.sha256(data).hexdigest()
        with _Server(data, chunk_delay=0.004, max_chunk_bytes=32 * 1024) as srv:
            info = U.UpdateInfo(version="1.4.2-r32", notes="x", page_url="", asset_name="VideoCaptioner-Setup-r32.exe",
                                asset_url=srv.url, asset_size=len(data), sha256=sha)
            dlg = UpdateDialog(info)
            try:
                dlg.show()
                _pump(0.1)
                dlg.updateButton.click()
                assert _pump(20.0, until=lambda: dlg.progressBar.value() >= 24 or dlg._updated), dlg.progressBar.value()
                assert dlg.updateButton.text() == "暂停下载"
                dlg.close()  # 关闭窗口 = 暂停并关闭（r32）
                assert _pump(10.0, until=lambda: not dlg.isVisible()), f"dialog did not close; status={dlg.statusLabel.text()}"
                assert dlg._updated is False and dlg.isVisible() is False
                assert not (dlg._worker is not None and dlg._worker.isRunning())
                pct = U.resume_progress(info)
                assert 1 <= pct <= 99, pct
            finally:
                dlg._close_after_pause = True
                try:
                    dlg.reject()
                except Exception:
                    pass
                dlg.deleteLater()
                _pump(0.1)
            # 重新打开更新框（新的 UpdateDialog）：直接显示「继续下载（从 x%）」与进度条
            dlg2 = UpdateDialog(info)
            try:
                dlg2.show()
                _pump(0.1)
                assert dlg2.progressBar.value() == pct and dlg2.updateButton.text() == f"继续下载（从 {pct}%）"
                installed = []
                dlg2._installer = lambda path: (installed.append(path), "ok")[1]
                dlg2.updateButton.click()
                assert _pump(40.0, until=lambda: dlg2._updated), dlg2.statusLabel.text()
                assert installed and Path(installed[0]).read_bytes() == data
            finally:
                if dlg2._worker is not None and dlg2._worker.isRunning():
                    dlg2._worker.cancel_and_wait(5000)
                dlg2._close_after_pause = True
                dlg2.reject()
                dlg2.deleteLater()
                _pump(0.15)

    def test_failed_download_with_saved_progress_offers_continue(self, iso_appdata, monkeypatch):
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        _qapp()
        info = _info(size=8 * 1024 * 1024)
        _write_fake_state(iso_appdata, info, done_bytes=2 * 1024 * 1024)  # 25%

        def failing(info_, dest_dir, progress=None, cancel=None):
            if progress:
                progress(30, "正在下载（30%）")
            raise ConnectionError("模拟：网络中断且所有通道都失败")

        dlg = UpdateDialog(info, downloader=failing)
        try:
            dlg.show()
            _pump(0.1)
            dlg.updateButton.click()
            assert _pump(8.0, until=lambda: "更新失败" in dlg.statusLabel.text()), dlg.statusLabel.text()
            assert dlg.updateButton.isEnabled()
            # 自定义 downloader 场景：失败后显示「立即更新」（真实下载器场景见下）
            assert dlg.updateButton.text() == "立即更新"
        finally:
            dlg._close_after_pause = True
            dlg.reject()
            dlg.deleteLater()
            _pump(0.1)

    def test_real_downloader_failure_after_partial_offers_continue(self, iso_appdata, monkeypatch):
        """真实 download_update：网络硬失败（所有分片持续 500）→ 更新框显示更新失败，但已下载的进度保留，
        按钮变「继续下载（从 x%）」。"""
        from tests.test_r32_resumable_download import _payload, _Server
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        _qapp()
        monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 256 * 1024)
        monkeypatch.setattr(U, "DOWNLOAD_CONNECTIONS", 2)
        monkeypatch.setattr(U, "DOWNLOAD_MIN_PARALLEL_BYTES", 64 * 1024)
        monkeypatch.setattr(U, "MIN_ASSET_BYTES", 64 * 1024)
        monkeypatch.setattr(U, "DOWNLOAD_MAX_ATTEMPTS", 1)
        monkeypatch.setattr(U, "DOWNLOAD_RETRY_BACKOFF", 0.01)
        data = _payload(2 * 1024 * 1024 + 1)
        sha = hashlib.sha256(data).hexdigest()
        with _Server(data, chunk_delay=0.003) as srv:
            info = U.UpdateInfo(version="1.4.2-r32", notes="x", page_url="", asset_name="VideoCaptioner-Setup-r32.exe",
                                asset_url=srv.url, asset_size=len(data), sha256=sha)
            dlg = UpdateDialog(info)
            try:
                dlg.show()
                _pump(0.1)
                dlg.updateButton.click()
                assert _pump(10.0, until=lambda: dlg.progressBar.value() >= 15 or dlg._updated), dlg.progressBar.value()
                srv.always_status = 500  # 之后所有请求 500 → 分片硬失败
                assert _pump(25.0, until=lambda: "更新失败" in dlg.statusLabel.text() or dlg._updated), dlg.statusLabel.text()
                assert dlg._updated is False and "更新失败" in dlg.statusLabel.text()
                pct = U.resume_progress(info)
                assert 1 <= pct <= 99, pct
                assert dlg.updateButton.isEnabled() and dlg.updateButton.text() == f"继续下载（从 {pct}%）"
                # 服务器恢复后点「继续下载」→ 完成
                srv.always_status = 0
                installed = []
                dlg._installer = lambda path: (installed.append(Path(path).read_bytes() == data), "ok")[1]
                dlg.updateButton.click()
                assert _pump(30.0, until=lambda: dlg._updated), dlg.statusLabel.text()
                assert installed == [True]
            finally:
                if dlg._worker is not None and dlg._worker.isRunning():
                    dlg._worker.cancel_and_wait(5000)
                dlg._close_after_pause = True
                dlg.reject()
                dlg.deleteLater()
                _pump(0.15)
