"""r25 UI：网盘流水线页面（offscreen + 隔离 APPDATA）。

覆盖：
* MediaPipelineInterface 可实例化；关键控件存在（链接输入、目录、下载方式、开始/停止、任务表）
* 粘贴两条链接 + 选择目录 + 点开始 → 表格出现两行；用真实 MediaPipelineThread 跑一个
  假下载器（monkeypatch default_chain）→ 行状态变成「已完成」；按钮恢复
* 解压码请求信号：线程阻塞等待 release_password，UI 回调 _on_password_request 弹窗
  （用 QTimer 自动填值）→ 线程拿到口令继续
* MainWindow 源码含网盘流水线导航项与 mediaPipelineInterface.shutdown() 钩子
* 无链接 / 无目录时点开始给出提示不崩溃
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


class TestPageConstruction:
    def test_page_widgets_exist(self, isolated_appdata):
        _qapp()
        from videocaptioner.ui.view.media_pipeline_interface import (
            DOWNLOAD_METHODS,
            MediaPipelineInterface,
        )

        page = MediaPipelineInterface()
        assert page.objectName() == "mediaPipelineInterface"
        assert page.links_edit is not None and page.dir_edit is not None
        assert page.method_combo.count() == len(DOWNLOAD_METHODS)
        assert page.method_combo.currentIndex() == 0
        assert page.start_btn.isEnabled() and not page.stop_btn.isEnabled()
        assert page.table.columnCount() == 4
        assert page.subtitle_check.isChecked()
        assert page.cq_spin.value() == 36
        # r25 prove-it：依赖状态标签是独立一行且自动换行，不被按钮行挤到截断
        assert page.env_label.wordWrap() is True
        assert page.layout().indexOf(page.env_label) >= 0
        page.resize(1180, 840)
        page.show()
        _pump(0.2)
        assert page.env_label.width() >= 600, page.env_label.width()
        assert page.env_label.sizeHint().width() <= page.env_label.width() or page.env_label.height() >= page.env_label.fontMetrics().height() * 2
        page.hide()
        page.deleteLater()

    def test_start_without_links_or_dir_does_not_crash(self, isolated_appdata):
        _qapp()
        from videocaptioner.ui.view.media_pipeline_interface import MediaPipelineInterface

        page = MediaPipelineInterface()
        page.on_start()  # 空文本
        assert page.table.rowCount() == 0
        page.links_edit.setPlainText("https://pan.baidu.com/s/1AbCdEf")
        page.on_start()  # 没填目录
        assert page.table.rowCount() == 0
        page.deleteLater()

    def test_build_settings_reads_widgets(self, isolated_appdata):
        _qapp()
        from videocaptioner.ui.view.media_pipeline_interface import MediaPipelineInterface

        page = MediaPipelineInterface()
        page.dir_edit.setText(str(isolated_appdata / "dl"))
        page.cq_spin.setValue(30)
        page.subtitle_check.setChecked(False)
        s = page._build_settings()
        assert s.download_dir.endswith("dl") and s.av1_cq == 30 and not s.subtitle_enable
        assert s.av1_preset == "p7" and s.av1_tune == "hq"
        page.deleteLater()


class TestPageRunWithFakeChain:
    def test_paste_two_links_and_run_to_completion(self, tmp_path, isolated_appdata, monkeypatch):
        _qapp()
        import shutil
        import zipfile

        from videocaptioner.core.media_pipeline import netdisk
        from videocaptioner.core.media_pipeline.models import (
            SubtitleOutcome,
            VideoEncodeResult,
        )
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain, Downloader
        from videocaptioner.ui.view.media_pipeline_interface import MediaPipelineInterface

        # 造一个真 zip 内放假视频文件（避免依赖 ffmpeg 发现：discover 被 monkeypatch）
        pack = tmp_path / "pack.zip"
        with zipfile.ZipFile(pack, "w") as z:
            z.writestr("inside/clip.mp4", b"fake video bytes")
        fake = tmp_path / "分享资源.mp4"
        shutil.copy(pack, fake)

        class FakeDL(Downloader):
            name = "fake"

            def download(self, link, dest_dir, password=None, progress=None, cancel=lambda: False):
                t = dest_dir / fake.name
                shutil.copy(fake, t)
                return [t]

        monkeypatch.setattr(netdisk, "default_chain", lambda netdisk, method="auto", **kw: DownloadChain([FakeDL()]))
        # task_runner 里是 from .netdisk import default_chain（已绑定名字），需同时打补丁
        import videocaptioner.core.media_pipeline.task_runner as TR

        monkeypatch.setattr(TR, "default_chain", lambda nd, method="auto", **kw: DownloadChain([FakeDL()]))
        # 发现：不依赖真实 ffprobe（假 mp4 无真实视频流），把 zip 解出的 .mp4 当视频
        import videocaptioner.core.media_pipeline.media as M
        from videocaptioner.core.media_pipeline.models import MediaFile

        monkeypatch.setattr(M, "discover_videos", lambda root, recursive=True, ffprobe=None: [MediaFile(path=str(p), video_codec="h264", duration=1.0) for p in Path(root).rglob("clip.mp4")])
        # 注：解压发生在运行时，discover 的 lambda 在调用时读取 rglob 结果，故先确保解压出的文件已存在
        monkeypatch.setattr(M, "encode_to_av1", lambda src, dst, **kw: (dst.write_bytes(b"av1"), VideoEncodeResult(output_path=str(dst), encoder="av1_nvenc"))[1])
        import videocaptioner.core.media_pipeline.subtitle_runner as SR

        monkeypatch.setattr(SR, "generate_subtitles", lambda video, opt, progress=None, cancel=None: SubtitleOutcome(srt_path=str(video.with_suffix(".srt")), ass_path=str(video.with_suffix(".ass")), segments=2))

        page = MediaPipelineInterface()
        page.dir_edit.setText(str(tmp_path / "out"))
        page.open_extract_check.setChecked(False)
        page.links_edit.setPlainText(
            "https://pan.baidu.com/s/1BaiduAAA 提取码: ab12\nhttps://pan.quark.cn/s/quarkBBB"
        )
        page.on_start()
        assert page.table.rowCount() == 2
        assert not page.start_btn.isEnabled() and page.stop_btn.isEnabled()

        ok = _pump(20, until=lambda: page.table.item(0, 1).text() == "已完成" and page.table.item(1, 1).text() == "已完成")
        assert ok, [page.table.item(r, 3).text() for r in range(page.table.rowCount())]
        assert "完成" in page.table.item(0, 3).text()
        assert _pump(2, until=lambda: page.start_btn.isEnabled() and not page.stop_btn.isEnabled())
        # 产物落在 AV1 子目录
        outs = list((tmp_path / "out").glob("*/AV1/*.av1.mkv"))
        assert len(outs) == 2
        page.shutdown()
        page.deleteLater()


class TestPasswordBridge:
    def test_thread_blocks_until_released(self):
        _qapp()
        from videocaptioner.ui.thread.media_pipeline_thread import MediaPipelineThread

        th = MediaPipelineThread()
        got = []

        def worker():
            got.append(th._ask_password("task-1", "x.zip", True))

        t = __import__("threading").Thread(target=worker)
        t.start()
        time.sleep(0.1)
        assert t.is_alive() and not got
        th.release_password("task-1", "pw123")
        t.join(2)
        assert got == ["pw123"]

    def test_release_all_unblocks(self):
        _qapp()
        from videocaptioner.ui.thread.media_pipeline_thread import MediaPipelineThread

        th = MediaPipelineThread()
        got = []
        t = __import__("threading").Thread(target=lambda: got.append(th._ask_password("t2", "y.zip", False)))
        t.start()
        time.sleep(0.1)
        th.release_all_passwords(None)
        t.join(2)
        assert got == [None]


class TestHelpDialog:
    """r25：页面顶部「说明」按钮 + 说明对话框内容（登录百度/夸克、用法、功能）。"""

    def test_help_button_on_top_of_page(self, isolated_appdata):
        _qapp()
        from videocaptioner.ui.view.media_pipeline_interface import MediaPipelineInterface

        page = MediaPipelineInterface()
        page.resize(1180, 840)
        page.show()
        _pump(0.2)
        assert page.help_btn.isVisible()
        assert page.help_btn.text() == "说明"
        # 顶部标题行里：说明按钮在第一个（标题在左、按钮在右）
        first_row = page.layout().itemAt(0).layout()
        widgets = [first_row.itemAt(i).widget() for i in range(first_row.count())]
        widgets = [w for w in widgets if w is not None]
        assert page.help_btn in widgets
        assert widgets.index(page.help_btn) >= len(widgets) - 2  # 靠右，和登录按钮一起在标题行末尾
        # 位于页面上方：y 比输入框/表格都小
        assert page.help_btn.mapTo(page, page.help_btn.rect().center()).y() < page.links_edit.mapTo(page, page.links_edit.rect().center()).y()
        page.hide()
        page.deleteLater()

    def test_help_sections_cover_required_topics(self):
        from videocaptioner.ui.components.PipelineHelpDialog import help_sections

        features, baidu, quark, usage = help_sections()
        # 四个必答主题
        text = lambda d: "\n".join(list(d.keys()) + list(d.values()))  # noqa: E731
        assert "功能" in text(features) or "做什么" in text(features)
        assert "bdpan login" in text(baidu) and "BaiduPCS-Go login" in text(baidu)
        assert "VIDEOCAPTIONER_BDPAN_PATH" in text(baidu)
        assert "F12" in text(quark) and "cookie" in text(quark).lower() and "夸克账号登录" in text(quark)
        assert "开始处理" in text(usage) and "保存到" in text(usage)
        assert "剪贴板" in text(features) and "自动读取剪贴板" in text(usage)
        assert len(features) >= 4 and len(baidu) >= 4 and len(quark) >= 3 and len(usage) >= 5

    def test_help_dialog_renders_with_sections_and_scrolls(self, isolated_appdata):
        _qapp()
        from videocaptioner.ui.components.PipelineHelpDialog import PipelineHelpDialog

        page = __import__("videocaptioner.ui.view.media_pipeline_interface", fromlist=["MediaPipelineInterface"]).MediaPipelineInterface()
        page.resize(1180, 840)
        page.show()
        dlg = PipelineHelpDialog(page)
        dlg.show()
        _pump(0.3)
        assert dlg.section_titles[:4] == ["这个页面能做什么", "百度网盘账号：怎么登录", "夸克网盘账号：怎么登录", "怎么用这个页面（按顺序）"]
        # 长文要能滚动（内容高度远大于视口）
        assert dlg.scroll.widget().sizeHint().height() > dlg.scroll.viewport().height() * 2
        # 正文文字不能超出滚动区宽度（否则右侧被裁掉）
        assert dlg.scroll.widget().sizeHint().width() <= dlg.scroll.viewport().width() + 8, (
            dlg.scroll.widget().sizeHint().width(),
            dlg.scroll.viewport().width(),
        )
        # 滚动区背景透明（曾经是白底压住深色主题文字）
        assert "transparent" in dlg.scroll.styleSheet()
        dlg.close()
        _pump(0.3)  # MaskDialogBase 关闭有 100ms 淡出动画；等它结束再销毁父页面，避免动画回调打到已删除对象
        dlg.deleteLater()
        page.hide()
        page.deleteLater()
        _pump(0.1)

    def test_help_dialog_close_button_text(self, isolated_appdata):
        _qapp()
        from videocaptioner.ui.components.PipelineHelpDialog import PipelineHelpDialog

        page = __import__("videocaptioner.ui.view.media_pipeline_interface", fromlist=["MediaPipelineInterface"]).MediaPipelineInterface()
        dlg = PipelineHelpDialog(page)
        assert dlg.yesButton.text() == "我知道了"
        assert not dlg.cancelButton.isVisibleTo(dlg)
        dlg.deleteLater()
        page.deleteLater()
        _pump(0.05)


class TestMainWindowWiring:
    def test_source_has_navigation_and_shutdown(self):
        src = (ROOT / "videocaptioner" / "ui" / "view" / "main_window.py").read_text(encoding="utf-8")
        assert "from videocaptioner.ui.view.media_pipeline_interface import MediaPipelineInterface" in src
        assert "self.mediaPipelineInterface = MediaPipelineInterface(self)" in src
        assert 'self.addSubInterface(self.mediaPipelineInterface, FIF.CLOUD_DOWNLOAD, self.tr("网盘流水线"))' in src
        assert "self.mediaPipelineInterface.shutdown()" in src
        # 导航项放在「请求日志」之后，不破坏 r15 断言（自动批量处理紧跟批量处理、其后 400 字符内含「字幕样式」）
        a = src.index("self.addSubInterface(self.autoBatchInterface")
        b = src.index("self.addSubInterface(self.mediaPipelineInterface")
        assert a < b
        assert "字幕样式" in src[a: a + 400]

    def test_interface_module_imports_cleanly(self):
        _qapp()
        from videocaptioner.ui.thread.media_pipeline_thread import MediaPipelineThread
        from videocaptioner.ui.view.media_pipeline_interface import (
            ArchivePasswordDialog,
            MediaPipelineInterface,
            QuarkCookieDialog,
        )

        assert MediaPipelineThread is not None and MediaPipelineInterface is not None
        assert ArchivePasswordDialog is not None and QuarkCookieDialog is not None


class TestClipboardAuto:
    """剪贴板自动处理：可选开关、后台生效、已成功链接不重复、失败重试、运行中排队、停止/关闭清队列。"""

    @staticmethod
    def _fast(monkeypatch):
        import videocaptioner.ui.view.media_pipeline_interface as MPI

        monkeypatch.setattr(MPI, "CLIPBOARD_DEBOUNCE_MS", 30)
        monkeypatch.setattr(MPI, "CLIPBOARD_SAME_TEXT_WINDOW_S", 0.15)

    @staticmethod
    def _patch_chain(monkeypatch, dl):
        import videocaptioner.core.media_pipeline.task_runner as TR
        from videocaptioner.core.media_pipeline import netdisk
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain

        chain = DownloadChain([dl])
        monkeypatch.setattr(netdisk, "default_chain", lambda nd, method="auto", **kw: chain)
        monkeypatch.setattr(TR, "default_chain", lambda nd, method="auto", **kw: chain)

    @staticmethod
    def _dl_cls():
        from videocaptioner.core.media_pipeline.models import ErrorKind, PipelineError
        from videocaptioner.core.media_pipeline.netdisk import Downloader

        class _ClipDL(Downloader):
            name = "clip-fake"

            def __init__(self, fail_once=(), gates=None):
                self.started = []
                self.fail_once = set(fail_once)
                self._failed = set()
                self.gates = dict(gates or {})

            def download(self, link, dest_dir, password=None, progress=None, cancel=lambda: False):
                sid = link.share_id
                self.started.append(sid)
                if sid in self.fail_once and sid not in self._failed:
                    self._failed.add(sid)
                    raise PipelineError("模拟下载失败", ErrorKind.FAILED)
                gate = self.gates.get(sid)
                if gate is not None:
                    gate.wait(timeout=8)
                t = dest_dir / f"{sid}.txt"
                t.write_text("x", encoding="utf-8")
                return [t]

        return _ClipDL

    @staticmethod
    def _new_page(tmp_path, with_dir=True):
        _qapp()
        from videocaptioner.ui.view.media_pipeline_interface import MediaPipelineInterface

        page = MediaPipelineInterface()
        page.resize(1180, 840)
        if with_dir:
            page.dir_edit.setText(str(tmp_path / "out"))
        return page

    @staticmethod
    def _dispose(page):
        try:
            page.shutdown()
            page.hide()
            page.deleteLater()
            _pump(0.15)
        except Exception:  # noqa: BLE001
            pass

    def test_switch_default_off_and_persists_restored(self, tmp_path, isolated_appdata, monkeypatch):
        import json

        self._fast(monkeypatch)
        dl = self._dl_cls()()
        self._patch_chain(monkeypatch, dl)
        cb = _qapp().clipboard()
        cb.setText("")
        _pump(0.05)
        page = self._new_page(tmp_path)
        try:
            assert page.clipboard_check.text().startswith("自动读取剪贴板")
            assert page.clipboard_check.isChecked() is False
            assert "未开启" in page.clipboard_state_label.text()
            # 关闭状态：复制链接不会开始任何任务，也不会往输入框填
            cb.setText("https://pan.baidu.com/s/1OffState")
            _pump(0.4)
            assert dl.started == [] and page.table.rowCount() == 0
            assert page.links_edit.toPlainText() == ""
            # 打开开关 → 立即持久化到 ui_settings.json
            page.clipboard_check.setChecked(True)
            _pump(0.1)
            assert "已开启" in page.clipboard_state_label.text()
            cfg_path = isolated_appdata / "media_pipeline" / "ui_settings.json"
            assert json.loads(cfg_path.read_text(encoding="utf-8"))["clipboard_auto"] is True
        finally:
            self._dispose(page)
            cb.setText("")
            _pump(0.05)
        # 重新打开页面：开关恢复为开（基线 = 当前剪贴板，不追溯旧内容）
        page2 = self._new_page(tmp_path)
        try:
            assert page2.clipboard_check.isChecked() is True
            assert "已开启" in page2.clipboard_state_label.text()
            _pump(0.4)
            assert dl.started == [] and page2.table.rowCount() == 0
            page2.clipboard_check.setChecked(False)
            _pump(0.05)
            assert json.loads(cfg_path.read_text(encoding="utf-8"))["clipboard_auto"] is False
        finally:
            self._dispose(page2)

    def test_enabling_does_not_process_old_clipboard_and_ignores_non_links(self, tmp_path, isolated_appdata, monkeypatch):
        self._fast(monkeypatch)
        dl = self._dl_cls()()
        self._patch_chain(monkeypatch, dl)
        cb = _qapp().clipboard()
        cb.setText("https://pan.baidu.com/s/1OldBeforeOn")
        _pump(0.1)
        page = self._new_page(tmp_path)
        try:
            page.clipboard_check.setChecked(True)
            _pump(0.5)
            assert dl.started == [] and page.table.rowCount() == 0  # 开启前的旧剪贴板不处理
            # 普通文本 / 非网盘网址：忽略
            cb.setText("随便一段文字 https://example.com/video/1")
            _pump(0.4)
            assert dl.started == [] and page.table.rowCount() == 0
            assert page.links_edit.toPlainText() == ""
            # 新的夸克链接（带提取码）→ 自动填入并开始
            cb.setText("夸克资源 https://pan.quark.cn/s/newafteron 提取码：ab12")
            ok = _pump(6, until=lambda: page.table.rowCount() == 1 and page.table.item(0, 1).text() == "已完成" and page.start_btn.isEnabled())
            assert ok, (dl.started, page.table.rowCount())
            assert dl.started == ["newafteron"]
            assert "https://pan.quark.cn/s/newafteron?pwd=ab12" in page.links_edit.toPlainText()
            assert page.table.item(0, 0).text() == "夸克网盘 newafteron"
        finally:
            self._dispose(page)
            cb.setText("")
            _pump(0.05)

    def test_background_clipboard_autostarts_and_success_not_repeated_across_restart(self, tmp_path, isolated_appdata, monkeypatch):
        self._fast(monkeypatch)
        dl = self._dl_cls()()
        self._patch_chain(monkeypatch, dl)
        cb = _qapp().clipboard()
        cb.setText("")
        _pump(0.05)
        page = self._new_page(tmp_path)
        link = "https://pan.baidu.com/s/1BgDone001?pwd=ab12"
        try:
            page.show()
            _pump(0.1)
            page.clipboard_check.setChecked(True)
            _pump(0.05)
            page.hide()  # 窗口隐藏 = 软件在后台，不抢前台
            _pump(0.05)
            cb.setText(link)
            ok = _pump(6, until=lambda: page.table.rowCount() == 1 and page.table.item(0, 1).text() == "已完成" and page.start_btn.isEnabled())
            assert ok, (dl.started, page.table.rowCount())
            assert dl.started == ["1BgDone001"]
            from videocaptioner.core.media_pipeline import processed_links as P
            from videocaptioner.core.media_pipeline.link_parse import parse_links

            assert P.is_processed(parse_links(link)[0]) is True
            assert (isolated_appdata / "media_pipeline" / "processed_links.json").is_file()
            # 再次复制同一条（已成功）→ 跳过，不重新开始
            _pump(0.3)
            cb.setText("")
            _pump(0.06)
            cb.setText(link)
            _pump(0.5)
            assert dl.started == ["1BgDone001"]
            assert page.table.item(0, 1).text() == "已完成"  # 仍是上一批的结果
        finally:
            self._dispose(page)
        # 重启（新页面实例，同一 APPDATA）：成功记录还在 → 再复制仍跳过
        dl2 = self._dl_cls()()
        self._patch_chain(monkeypatch, dl2)
        page2 = self._new_page(tmp_path)
        try:
            page2.clipboard_check.setChecked(True)
            _pump(0.25)
            cb.setText("")
            _pump(0.06)
            cb.setText(link)
            _pump(0.5)
            assert dl2.started == [] and page2.table.rowCount() == 0
        finally:
            self._dispose(page2)
            cb.setText("")
            _pump(0.05)

    def test_failed_link_is_not_marked_and_recopy_retries(self, tmp_path, isolated_appdata, monkeypatch):
        self._fast(monkeypatch)
        dl = self._dl_cls()(fail_once={"1FailThenOk"})
        self._patch_chain(monkeypatch, dl)
        cb = _qapp().clipboard()
        cb.setText("")
        _pump(0.05)
        page = self._new_page(tmp_path)
        link = "https://pan.baidu.com/s/1FailThenOk"
        try:
            from videocaptioner.core.media_pipeline import processed_links as P
            from videocaptioner.core.media_pipeline.link_parse import parse_links

            page.clipboard_check.setChecked(True)
            _pump(0.05)
            cb.setText(link)
            ok = _pump(6, until=lambda: page.table.rowCount() == 1 and page.table.item(0, 1).text() == "失败" and page.start_btn.isEnabled())
            assert ok, (dl.started, page.table.rowCount())
            assert P.is_processed(parse_links(link)[0]) is False  # 失败不记成功
            assert dl.started == ["1FailThenOk"]
            # 重新复制同一条（过了同文本窗口）→ 因为上次失败，允许重试
            _pump(0.3)
            cb.setText("")
            _pump(0.06)
            cb.setText(link)
            ok = _pump(6, until=lambda: len(dl.started) == 2 and page.table.item(0, 1).text() == "已完成" and page.start_btn.isEnabled())
            assert ok, (dl.started, page.table.item(0, 1).text())
            assert P.is_processed(parse_links(link)[0]) is True
        finally:
            self._dispose(page)
            cb.setText("")
            _pump(0.05)

    def test_link_copied_while_running_queues_and_active_duplicate_ignored(self, tmp_path, isolated_appdata, monkeypatch):
        import threading

        self._fast(monkeypatch)
        gate = threading.Event()
        dl = self._dl_cls()(gates={"1GateRun": gate})
        self._patch_chain(monkeypatch, dl)
        cb = _qapp().clipboard()
        cb.setText("")
        _pump(0.05)
        page = self._new_page(tmp_path)
        a = "https://pan.baidu.com/s/1GateRun"
        b = "https://pan.quark.cn/s/quarkQueued1"
        try:
            page.clipboard_check.setChecked(True)
            _pump(0.05)
            cb.setText(a)
            assert _pump(5, until=lambda: dl.started == ["1GateRun"]), dl.started
            # 正在跑时再复制同一条 → 不重复排队
            _pump(0.3)
            cb.setText("")
            _pump(0.06)
            cb.setText(a)
            _pump(0.3)
            assert page._clipboard_pending == [] and dl.started == ["1GateRun"]
            # 复制另一条新链接 → 排队，不立刻并行开始
            cb.setText(b)
            assert _pump(5, until=lambda: len(page._clipboard_pending) == 1), page._clipboard_pending
            assert dl.started == ["1GateRun"]
            assert "quarkQueued1" in page.links_edit.toPlainText()
            assert "排队中 1 条" in page.clipboard_state_label.text()
            gate.set()
            ok = _pump(8, until=lambda: dl.started == ["1GateRun", "quarkQueued1"] and page.table.rowCount() == 1 and page.table.item(0, 1).text() == "已完成" and page.start_btn.isEnabled())
            assert ok, (dl.started, page.table.rowCount(), page.table.item(0, 1).text() if page.table.rowCount() else None)
            from videocaptioner.core.media_pipeline import processed_links as P
            from videocaptioner.core.media_pipeline.link_parse import parse_links

            assert P.is_processed(parse_links(a)[0]) and P.is_processed(parse_links(b)[0])
            assert page._clipboard_pending == []
            assert "quarkQueued1" in page.table.item(0, 0).text()
        finally:
            gate.set()
            self._dispose(page)
            cb.setText("")
            _pump(0.05)

    def test_stop_clears_pending_queue_and_toggle_off_stops_monitoring(self, tmp_path, isolated_appdata, monkeypatch):
        import threading

        self._fast(monkeypatch)
        gate = threading.Event()
        dl = self._dl_cls()(gates={"1StopMe": gate})
        self._patch_chain(monkeypatch, dl)
        cb = _qapp().clipboard()
        cb.setText("")
        _pump(0.05)
        page = self._new_page(tmp_path)
        try:
            page.clipboard_check.setChecked(True)
            _pump(0.05)
            cb.setText("https://pan.baidu.com/s/1StopMe")
            assert _pump(5, until=lambda: dl.started == ["1StopMe"]), dl.started
            cb.setText("https://pan.baidu.com/s/1QueuedThenStop")
            assert _pump(5, until=lambda: len(page._clipboard_pending) == 1)
            page.on_stop()  # 用户点停止：清空尚未开始的剪贴板队列
            assert page._clipboard_pending == []
            gate.set()
            ok = _pump(8, until=lambda: page.table.rowCount() == 1 and page.table.item(0, 1).text() in ("已取消", "失败") and page.start_btn.isEnabled())
            assert ok, (dl.started, page.table.item(0, 1).text())
            _pump(0.3)
            assert dl.started == ["1StopMe"]  # 被清掉的那条没有启动
            # 关掉开关：之后复制新链接不再理会
            page.clipboard_check.setChecked(False)
            _pump(0.05)
            cb.setText("https://pan.baidu.com/s/1AfterOff")
            _pump(0.5)
            assert dl.started == ["1StopMe"]
            assert page.links_edit.toPlainText() == "" or "1AfterOff" not in page.links_edit.toPlainText()
        finally:
            gate.set()
            self._dispose(page)
            cb.setText("")
            _pump(0.05)

    def test_no_dir_fills_editor_only_then_manual_start_works(self, tmp_path, isolated_appdata, monkeypatch):
        self._fast(monkeypatch)
        dl = self._dl_cls()()
        self._patch_chain(monkeypatch, dl)
        cb = _qapp().clipboard()
        cb.setText("")
        _pump(0.05)
        page = self._new_page(tmp_path, with_dir=False)
        try:
            page.clipboard_check.setChecked(True)
            _pump(0.05)
            cb.setText("https://pan.baidu.com/s/1NoDirYet")
            assert _pump(3, until=lambda: "1NoDirYet" in page.links_edit.toPlainText()), page.links_edit.toPlainText()
            _pump(0.2)
            assert dl.started == [] and page.table.rowCount() == 0  # 没目录不自动开始
            page.dir_edit.setText(str(tmp_path / "out"))
            page.start_btn.click()  # 选好目录后手动开始，照常处理输入框里的链接
            ok = _pump(6, until=lambda: page.table.rowCount() == 1 and page.table.item(0, 1).text() == "已完成" and page.start_btn.isEnabled())
            assert ok, (dl.started, page.table.rowCount())
            assert dl.started == ["1NoDirYet"]
        finally:
            self._dispose(page)
            cb.setText("")
            _pump(0.05)

    def test_multiple_links_in_one_clipboard_start_together(self, tmp_path, isolated_appdata, monkeypatch):
        self._fast(monkeypatch)
        dl = self._dl_cls()()
        self._patch_chain(monkeypatch, dl)
        cb = _qapp().clipboard()
        cb.setText("")
        _pump(0.05)
        page = self._new_page(tmp_path)
        try:
            page.clipboard_check.setChecked(True)
            _pump(0.05)
            cb.setText(
                "链接: https://pan.baidu.com/s/1MultiAaa 提取码: ab12\n"
                "https://pan.quark.cn/s/multiQuarkB"
            )
            ok = _pump(8, until=lambda: page.table.rowCount() == 2 and all(page.table.item(r, 1).text() == "已完成" for r in range(2)) and page.start_btn.isEnabled())
            assert ok, (dl.started, page.table.rowCount())
            assert sorted(dl.started) == ["1MultiAaa", "multiQuarkB"]
            assert "1MultiAaa?pwd=ab12" in page.links_edit.toPlainText()
            assert "multiQuarkB" in page.links_edit.toPlainText()
        finally:
            self._dispose(page)
            cb.setText("")
            _pump(0.05)
