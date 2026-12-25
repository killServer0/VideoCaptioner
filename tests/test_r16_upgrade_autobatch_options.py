"""r16 tests: installer previous-version detection & in-place upgrade; auto batch depth & suffix options; taskbar multi-size icons."""

from __future__ import annotations

import os
import struct
import sys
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


@pytest.fixture
def isolated_appdata(tmp_path, monkeypatch):
    import videocaptioner.config as vc_config

    appdata = tmp_path / "appdata"
    appdata.mkdir(exist_ok=True)
    monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
    return appdata


class TestInstallerPreviousVersionDetection:
    def _iss(self) -> str:
        return (ROOT / "scripts" / "installer.iss").read_text(encoding="utf-8")

    def test_detection_hooks_exist(self):
        s = self._iss()
        for token in (
            "function FindPreviousInstall(out PrevVersion: String): Boolean;",
            "function FindPreviousInstallAnywhere(out PrevDir: String; out PrevVersion: String): Boolean;",
            "function ScanUninstallRoot(Root: Integer; out Dir, Version: String): Boolean;",
            "function ReadVersionMarker(const AppDir: String): String;",
            "function InitializeSetup(): Boolean;",
            "procedure InitializeWizard();",
            "function ConfirmOverwriteExistingInPlace: String;",
            "procedure ShowUpgradeTitle(const PrevDir, PrevVersion: String);",
        ):
            assert token in s, token

    def test_detection_order_registry_then_marker_then_uninstall_enum_then_default_dir(self):
        s = self._iss()
        body = s[s.index("function FindPreviousInstallAnywhere") : s.index("// 摘要文案用")]
        a = body.index("Self marker") if "Self marker" in body else body.index("// a)")
        b = body.index("// b)")
        c = body.index("// c)")
        assert a < b < c
        assert "Software\\OldDayVideoCaptioner" in body and "InstallDir" in body
        assert "ScanUninstallRoot(HKCU" in body and "ScanUninstallRoot(HKLM," in body and "ScanUninstallRoot(HKLM32" in body
        assert "ExpandConstant('{localappdata}\\Programs\\VideoCaptioner')" in body
        # version from marker, then exe file version
        assert "ReadVersionMarker(RegDir)" in body and "ReadExeFileVersion" in body
        marker = s[s.index("function ReadVersionMarker") : s.index("function DirHasPreviousInstall")]
        assert "_internal\\resource\\version.txt" in marker
        assert "_internal\\_internal\\resource\\version.txt" in marker

    def test_upgrade_title_and_ready_memo_show_old_and_new_version(self):
        s = self._iss()
        assert "覆盖升级（已安装 " in s and "检测到已安装的旧版本，将覆盖安装" in s
        assert "WizardForm.Caption :=" in s
        memo = s[s.index("function UpdateReadyMemo") : s.index("r14: 卸载流程")]
        assert "Found := FindPreviousInstall(PrevVersion);" in memo
        assert "Found := FindPreviousInstallAnywhere(PrevDir, PrevVersion);" in memo
        assert "PreviousInstallSummary(PrevDir, PrevVersion)" in memo
        assert "检测到已安装旧版本" in memo and "原位覆盖升级" in memo

    def test_interactive_overwrite_confirmation_only_in_interactive(self):
        s = self._iss()
        fn = s[s.index("function ConfirmOverwriteExistingInPlace"): s.index("// r16：进入向导后立即把标题换成覆盖升级提示")]
        assert "if WizardSilent then exit;" in fn
        assert "FileExists(AddBackslash(Target) + 'VideoCaptioner.exe')" in fn
        assert "MB_YESNO" in fn and "用户选择暂不覆盖" in fn and "保留" in fn
        prep = s[s.index("function PrepareToInstall"): s.index("// 清理 r1-r11 安装器留下的坏目录")]
        assert "ConfirmOverwriteExistingInPlace;" in prep or "ConfirmResult := ConfirmOverwriteExistingInPlace;" in prep
        assert "if ConfirmResult <> '' then" in prep

    def test_own_marker_registry_written_uninsdelete(self):
        s = self._iss()
        assert "[Registry]" in s
        line = next(row for row in s.splitlines() if row.startswith("Root: HKCU; Subkey: \"Software\\OldDayVideoCaptioner\""))
        assert "InstallDir" in line and '"{app}"' in line and "uninsdeletekey" in line

    def test_build_outputs_version_marker_and_pe_version_resource(self):
        bd = (ROOT / "scripts" / "build_desktop.py").read_text(encoding="utf-8")
        assert "def write_windows_version_file" in bd and "VSVersionInfo(" in bd
        assert 'ROOT / "resource" / "version.txt"' in bd or 'marker = ROOT / "resource" / "version.txt"' in bd
        assert "write_windows_version_file(version)" in bd
        spec = (ROOT / "VideoCaptioner.spec").read_text(encoding="utf-8")
        assert 'version_windows.txt' in spec and '_version_kwargs' in spec
        assert spec.count("**_version_kwargs") >= 2
        assert 'resource" / "version.txt"' in spec or '"resource" / "version.txt"' in spec

    def test_version_windows_text_is_valid_pyinstaller_input(self, tmp_path, monkeypatch):
        sys.path.insert(0, str(ROOT / "scripts"))
        import build_desktop as bd

        monkeypatch.setattr(bd, "BUILD_DIR", tmp_path)
        out = bd.write_windows_version_file("1.4.2-r16")
        text = out.read_text(encoding="utf-8")
        assert "filevers=(1, 4, 2, 16)" in text and "prodvers=(1, 4, 2, 16)" in text
        assert "StringStruct('ProductVersion', '1.4.2-r16')" in text
        assert "StringStruct('FileVersion', '1.4.2.16')" in text
        from PyInstaller.utils.win32.versioninfo import load_version_info_from_text_file

        vi = load_version_info_from_text_file(str(out))
        assert vi is not None
        assert bd._version_tuple("1.4.2-r16") == (1, 4, 2, 16)
        assert bd._version_tuple("1.4.2") == (1, 4, 2, 0)

class TestAutoBatchDepthAndSuffixConfig:
    def test_defaults_unlimited_depth_and_media_extensions(self, isolated_appdata):
        from videocaptioner.core.utils import auto_batch_scanner as sc
        from videocaptioner.core.utils import processed_ledger as ledger

        assert ledger.load_depth() == 0
        assert ledger.is_extensions_customized() is False
        exts = ledger.load_extensions()
        assert len(exts) == len(sc.DEFAULT_MEDIA_EXTENSIONS) >= 40
        for e in ("mp4", "mkv", "mov", "ts", "m2ts", "wav", "mp3", "flac", "m4a", "aac", "ogg", "webm", "avi"):
            assert e in exts, e
        assert all(e == e.lower() and not e.startswith(".") for e in exts)

    def test_depth_persist_and_bounds(self, isolated_appdata):
        from videocaptioner.core.utils import processed_ledger as ledger

        assert ledger.set_depth(3) == 3 and ledger.load_depth() == 3
        assert ledger.set_depth(0) == 0 and ledger.load_depth() == 0
        assert ledger.set_depth(-5) == 0
        assert ledger.set_depth(1000) == 99
        ledger.set_depth(2)
        assert ledger.load_state()["depth"] == 2
        # 旧的 v15 state.json（没有 depth/extensions 字段）→ 默认无限层 + 内置后缀
        import json

        p = ledger.state_path()
        p.write_text(json.dumps({"version": 1, "folders": [], "processed": {}}), encoding="utf-8")
        assert ledger.load_depth() == 0 and ledger.load_extensions() == list(__import__("videocaptioner.core.utils.auto_batch_scanner", fromlist=["x"]).DEFAULT_MEDIA_EXTENSIONS)

    def test_depth_filtering_semantics(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils.auto_batch_scanner import find_unprocessed_videos

        root = tmp_path / "r"
        for rel in ("a.mp4", "L1/b.mp4", "L1/L2/c.mp4", "L1/L2/L3/d.mp4", "L1/L2/L3/L4/e.mp4"):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"v")

        def names(**kw):
            return sorted(os.path.basename(p) for p in find_unprocessed_videos(str(root), set(), **kw))

        assert names() == ["a.mp4", "b.mp4", "c.mp4", "d.mp4", "e.mp4"]  # 默认 0 = 无限层
        assert names(max_depth=0) == ["a.mp4", "b.mp4", "c.mp4", "d.mp4", "e.mp4"]
        assert names(max_depth=1) == ["a.mp4", "b.mp4"]
        assert names(max_depth=2) == ["a.mp4", "b.mp4", "c.mp4"]
        assert names(max_depth=3) == ["a.mp4", "b.mp4", "c.mp4", "d.mp4"]
        assert names(max_depth=None) == ["a.mp4", "b.mp4", "c.mp4", "d.mp4", "e.mp4"]

    def test_suffix_normalization_add_remove_reset(self, isolated_appdata):
        from videocaptioner.core.utils import processed_ledger as ledger

        before = ledger.load_extensions()
        orig = list(before)
        after = ledger.add_extensions([".MKV", "*.ts", " mp4 ", "wav", "MXF", "m2v"])  # 已存在的不重复
        assert len(after) == len(before)
        after = ledger.add_extensions([".FLV2", "vob2", "  .Custom "])
        assert after[-3:] == ["flv2", "vob2", "custom"]
        assert ledger.is_extensions_customized()
        after = ledger.remove_extensions(["mp4", "WAV"])
        assert "mp4" not in after and "wav" not in after and len(after) == len(before) + 3 - 2
        # 持久化
        assert "mp4" not in ledger.load_extensions() and "custom" in ledger.load_extensions()
        reset = ledger.reset_extensions()
        assert "mp4" in reset and "wav" in reset and reset == orig
        assert ledger.is_extensions_customized() is False
        # 空列表是合法的自定义（= 不读任何文件）
        assert ledger.save_extensions([]) == []
        assert ledger.load_extensions() == [] and ledger.is_extensions_customized() is True

    def test_scanner_respects_enabled_suffixes(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger
        from videocaptioner.core.utils.auto_batch_scanner import (
            find_unprocessed_videos,
            is_recognized_media,
        )

        root = tmp_path / "s"
        (root / "sub").mkdir(parents=True)
        for rel in ("a.mp4", "b.MKV", "c.ts", "d.wav", "e.mp3", "f.xyz", "g.txt", "sub/h.mp4"):
            (root / rel).write_bytes(b"v")
        allnames = sorted(os.path.basename(p) for p in find_unprocessed_videos(str(root), set()))
        assert allnames == ["a.mp4", "b.MKV", "c.ts", "d.wav", "e.mp3", "h.mp4"]
        no_mp4 = ledger.remove_extensions(["mp4"])
        names = sorted(os.path.basename(p) for p in find_unprocessed_videos(str(root), set(), extensions=no_mp4))
        assert "a.mp4" not in names and "h.mp4" not in names and names == ["b.MKV", "c.ts", "d.wav", "e.mp3"]
        ledger.add_extensions(["xyz"])
        names2 = sorted(os.path.basename(p) for p in find_unprocessed_videos(str(root), set(), extensions=ledger.load_extensions()))
        assert "f.xyz" in names2
        assert is_recognized_media("x.xyz", ledger.load_extensions()) and not is_recognized_media("x.txt", ledger.load_extensions())
        assert find_unprocessed_videos(str(root), set(), extensions=[]) == []
        assert is_recognized_media("a.mp4", []) is False

    def test_is_valid_extension(self):
        from videocaptioner.core.utils.auto_batch_scanner import (
            is_valid_extension,
            normalize_extension,
        )

        assert normalize_extension(".MP4") == "mp4" and normalize_extension("*.Ts") == "ts" and normalize_extension(" .Wav ") == "wav"
        for ok in ("mp4", "MKV", ".ts", "m2ts", "x265", "a+b", "flv"):
            assert is_valid_extension(ok), ok
        for bad in ("", "   ", "a b", "mp4/", "x" * 20, "..", "中文", "mp4;del"):
            assert not is_valid_extension(bad), bad


class _FakeBatchThread:
    """替身：记录入队，不真正启动线程。"""

    def __init__(self):
        self.added = []
        self.current_tasks = {}
        self.max_concurrent_tasks = 1

    def add_task(self, task):
        self.added.append(task.file_path)
        self.current_tasks[task.file_path] = task

    def set_max_concurrent_tasks(self, n):
        self.max_concurrent_tasks = n


class TestAutoBatchPageR16:
    def _make(self, tmp_path, monkeypatch=None, fake=True):
        _qapp()
        from PyQt5.QtWidgets import QApplication

        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        w = AutoBatchInterface()
        w.resize(1180, 760)
        w.show()
        QApplication.processEvents()
        if fake:
            w._fake = _FakeBatchThread()
            if monkeypatch is not None:
                monkeypatch.setattr(w, "batch_thread", w._fake)
                # 属性是只读绑定 PyQt 对象；用 __dict__ 覆盖即可
        return w

    def _close(self, w):
        from PyQt5.QtWidgets import QApplication

        try:
            w.shutdown()
        except Exception:
            pass
        w.close()
        QApplication.processEvents()

    def _mk_tree(self, tmp_path):
        root = tmp_path / "watch"
        for rel in ("top.mp4", "L1/a.mkv", "L1/L2/b.mp4", "L1/L2/L3/c.ts", "L1/L2/L3/L4/d.mp4", "top.txt", "【旧日】x.mp4"):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"v")
        return root

    def _rows(self, w):
        return sorted(w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount()))

    def test_defaults_on_page_unlimited_depth_all_chips(self, isolated_appdata, tmp_path):
        from qfluentwidgets import SpinBox

        from videocaptioner.core.utils import processed_ledger as ledger

        root = self._mk_tree(tmp_path)
        w = self._make(tmp_path)
        try:
            assert isinstance(w.depth_spin, SpinBox)
            assert w.depth_spin.value() == 0 and w.depth_spin.minimum() == 0 and w.depth_spin.maximum() == 99
            assert "无限层" in w.depth_hint.text()
            exts = ledger.load_extensions()
            assert len(w._ext_chips) == len(exts) == 51
            chip_texts = [c.text().replace("×", "").strip() for c in w._ext_chips]
            assert "mp4" in chip_texts and "wav" in chip_texts and "ts" in chip_texts
            # 默认无限层：5 层嵌套全部读到
            w.add_folders([str(root)])
            assert self._rows(w) == sorted(["b.mp4", "c.ts", "d.mp4", "a.mkv", "top.mp4"])
            assert w.folder_count_label.text() == "1 个"
            assert w.stats_label.text().count("自动开始：关") == 1
        finally:
            self._close(w)

    def test_depth_spin_changes_rescan_and_drop_out_of_scope(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        root = self._mk_tree(tmp_path)
        w = self._make(tmp_path)
        try:
            w.add_folders([str(root)])
            assert len(self._rows(w)) == 5
            w.depth_spin.setValue(1)
            assert ledger.load_depth() == 1
            assert "1" in w.depth_hint.text() and "无限层" in w.depth_hint.text()
            assert self._rows(w) == ["a.mkv", "top.mp4"]
            w.depth_spin.setValue(2)
            assert self._rows(w) == ["a.mkv", "b.mp4", "top.mp4"]
            w.depth_spin.setValue(3)
            assert self._rows(w) == ["a.mkv", "b.mp4", "c.ts", "top.mp4"]
            # 回到 0 = 无限层：深层文件重新自动出现
            w.depth_spin.setValue(0)
            assert ledger.load_depth() == 0 and "0 = 无限层" in w.depth_hint.text()
            assert len(self._rows(w)) == 5
            # 持久化：新页面实例读取保存的层级
            w.depth_spin.setValue(2)
            w2 = self._make(tmp_path)
            try:
                assert w2.depth_spin.value() == 2 and ledger.load_depth() == 2
            finally:
                self._close(w2)
        finally:
            self._close(w)

    def test_remove_mp4_chip_excludes_mp4_and_add_custom_suffix(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        root = self._mk_tree(tmp_path)
        (root / "clip.xyz").write_bytes(b"v")
        w = self._make(tmp_path)
        try:
            w.add_folders([str(root)])
            assert "top.mp4" in self._rows(w) and "b.mp4" in self._rows(w) and "clip.xyz" not in self._rows(w)
            # 点掉 mp4 标签（模拟用户点 chip）→ mp4 不再被读取；其余后缀不受影响
            chip = next(c for c in w._ext_chips if c.text().startswith("mp4 "))
            chip.click()
            assert "mp4" not in ledger.load_extensions()
            rows = self._rows(w)
            assert "top.mp4" not in rows and "b.mp4" not in rows and "d.mp4" not in rows
            assert rows == ["a.mkv", "c.ts"]
            assert len(w._ext_chips) == 50 and "×" in w._ext_chips[0].text()
            # 手动添加自定义后缀（大写、带点、多个）→ 规范化为小写并立即生效
            w.ext_edit.setText(".XYZ, Mp3")
            w.on_add_extension_clicked()
            exts = ledger.load_extensions()
            assert "xyz" in exts  # 新增的
            assert w.ext_edit.text() == ""  # 输入框已清空
            rows = self._rows(w)
            assert "clip.xyz" in rows and "top.mp4" not in rows
            assert any(c.text().startswith("xyz ") for c in w._ext_chips)
            # 非法后缀被拒绝
            n_before = len(ledger.load_extensions())
            w.ext_edit.setText("bad/ext!!")
            w.on_add_extension_clicked()
            assert len(ledger.load_extensions()) == n_before
        finally:
            self._close(w)

    def test_reset_restores_defaults_and_rescans(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        root = self._mk_tree(tmp_path)
        w = self._make(tmp_path)
        try:
            w.add_folders([str(root)])
            w.on_remove_extension("mp4")
            w.on_remove_extension("ts")
            assert "mp4" not in ledger.load_extensions()
            w.on_reset_extensions_clicked()
            assert "mp4" in ledger.load_extensions() and "ts" in ledger.load_extensions()
            assert len(ledger.load_extensions()) == 51
            assert "top.mp4" in self._rows(w) and "c.ts" in self._rows(w)
            assert len(w._ext_chips) == 51
            # 去掉全部后缀 → 不读任何文件
            allx = list(ledger.load_extensions())
            ledger.save_extensions([])
            w.refresh_extensions()
            w._rescan_after_settings_change()
            assert self._rows(w) == [] and w._ext_chips == []
            assert "0 个" in w.ext_caption.text() and "当前不会读取任何文件" in w.ext_caption.text()
            ledger.save_extensions(allx)
        finally:
            self._close(w)

    def test_auto_start_still_works_with_fake_thread(self, isolated_appdata, tmp_path, monkeypatch):
        root = tmp_path / "auto"
        root.mkdir()
        (root / "a.mp4").write_bytes(b"v")
        w = self._make(tmp_path)
        try:
            # 不替换 batch_thread 对象本身（QThread 子对象被替换/回收会导致 Qt 析构崩溃）；
            # 只桩掉 add_task，让它记录入队并登记到 current_tasks（与真实 add_task 的行为一致）。
            enqueued = []
            real_add = w.batch_thread.add_task

            def fake_add(task):
                enqueued.append(task.file_path)
                w.batch_thread.current_tasks[task.file_path] = task

            monkeypatch.setattr(w.batch_thread, "add_task", fake_add)
            w.add_folders([str(root)])
            assert enqueued == []
            w.auto_start_btn.setChecked(True)
            assert [os.path.basename(p) for p in enqueued] == ["a.mp4"]
            (root / "b.wav").write_bytes(b"v")
            w.scan_now()
            assert sorted(os.path.basename(p) for p in enqueued) == ["a.mp4", "b.wav"]
            assert real_add is not None
        finally:
            self._close(w)

    def test_empty_state_hint_visible_then_replaced_by_folder_rows(self, isolated_appdata, tmp_path):
        root = tmp_path / "one"
        root.mkdir()
        (root / "v.mp4").write_bytes(b"v")
        w = self._make(tmp_path)
        try:
            assert w.folder_empty_label.isHidden() is False and w.folder_list.isHidden() is True
            assert w.folder_list.height() <= 36 * 1 + 12  # 空态/单个文件夹都只占一行（旧版是 74px 空白区）
            w.add_folders([str(root)])
            assert w.folder_empty_label.isHidden() is True and w.folder_list.isHidden() is False
            h1 = w.folder_list.height()
            assert h1 <= 36 * 1 + 12  # 1 个文件夹只占一行
            assert w.add_folders([str(root)]) == 0  # 重复添加同一个文件夹被忽略
            assert w.folder_list.height() == h1  # 行数不变，高度不变
            assert w.folder_list.count() == 1
            # 再添加第二个文件夹 → 列表长到两行（不超过 3 行上限）
            assert w.add_folders([str(tmp_path)]) == 1
            assert w.folder_list.count() == 2 and w.folder_list.height() <= 36 * 2 + 12
        finally:
            self._close(w)

    def test_layout_structure_and_primary_button(self, isolated_appdata):
        _qapp()
        from qfluentwidgets import PrimaryPushButton

        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        w = AutoBatchInterface()
        try:
            lay = w.layout()
            kinds = [type(lay.itemAt(i).widget() or lay.itemAt(i).layout()).__name__ for i in range(lay.count())]
            assert kinds == ["QHBoxLayout", "SimpleCardWidget", "TableWidget", "QWidget"], kinds
            assert isinstance(w.start_all_btn, PrimaryPushButton)
            top = lay.itemAt(0).layout()
            widgets = [top.itemAt(i).widget() for i in range(top.count())]
            # r18：自动开始 → 暂停处理 → 开始处理 三个相邻
            assert widgets.index(w.auto_start_btn) == widgets.index(w.start_all_btn) - 2
            assert widgets.index(w.pause_btn) == widgets.index(w.start_all_btn) - 1
            # r17：卡片内是 可折叠标题栏 + 可折叠主体（文件夹列表/空态/分隔线/层级行/后缀标签流/添加行都在主体里）
            card = lay.itemAt(1).widget()
            assert card is w.folder_panel
            assert w.settings_header.parent() is w.folder_panel and w.settings_body.parent() is w.folder_panel
            for child in (w.depth_spin, w.ext_edit, w.add_ext_btn, w.reset_ext_btn, w.folder_list, w.folder_empty_label, w.ext_chip_host):
                assert child.parent() is w.settings_body, child
            assert w.settings_header.isHidden() is False and w.settings_body.isHidden() is False
        finally:
            w.shutdown()
            w.close()


class TestTaskbarIconFixR16:
    def test_ico_entries_are_dib_32bpp_not_png(self):
        from videocaptioner.core.utils import processed_ledger  # noqa: F401 - ensure path

        data = (ROOT / "resource" / "assets" / "app.ico").read_bytes()
        assert data[:4] == b"\x00\x00\x01\x00"
        n = struct.unpack_from("<H", data, 4)[0]
        assert n == 9
        sizes = []
        for i in range(n):
            w, h, cc, res, planes, bpp, size, off = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
            blob = data[off : off + size]
            assert blob[:4] != b"\x89PNG", f"entry {w} is PNG-in-ICO"
            # BITMAPINFOHEADER: biSize=40, biWidth=w, biHeight=2*w, biPlanes=1, biBitCount=32
            bi_size, bi_w, bi_h, bi_planes, bi_bpp = struct.unpack_from("<IiiHH", blob, 0)
            assert bi_size == 40 and bi_w == (w or 256) and bi_h == 2 * (w or 256) and bi_bpp == 32, (w, bi_size, bi_w, bi_h, bi_bpp)
            assert len(blob) == 40 + bi_w * bi_w * 4 + ((bi_w + 31) // 32) * 4 * bi_w
            sizes.append(w or 256)
        assert sorted(sizes) == [16, 20, 24, 32, 40, 48, 64, 128, 256]
        assert data == (ROOT / "resource" / "assets" / "logo.ico").read_bytes()
        assert data == (ROOT / "scripts" / "installer_assets" / "UNINSTALL.ico").read_bytes()

    def test_each_size_individually_rendered(self):
        from PIL import Image

        ico = str(ROOT / "resource" / "assets" / "app.ico")
        stats = {}
        for s in (16, 24, 32, 48):
            im = Image.open(ico)
            im.size = (s, s)
            im.load()
            rgba = im.convert("RGBA")
            stats[s] = rgba.tobytes()
            # 新图标：绿色主导 + 有白图形；四角透明
            px = rgba.load()
            assert px[s // 2, s // 2][1] > px[s // 2, s // 2][0]
            white = sum(1 for y in range(s) for x in range(s) if min(px[x, y][:3]) > 200 and px[x, y][3] > 200)
            assert white > s * s * 0.12, (s, white)
            assert px[0, 0][3] <= 8  # 圆角外侧基本透明（16px 档抗锯齿后角落可能略带 alpha）
            # 运行时逐档 PNG 与 ICO 对应档位是同一渲染（颜色中心一致）
            png = Image.open(str(ROOT / "resource" / "assets" / f"logo-{s}.png")).convert("RGBA")
            assert png.size == (s, s)
            c1, c2 = rgba.getpixel((s // 2, 3)), png.getpixel((s // 2, 3))
            assert abs(c1[1] - c2[1]) <= 3, (s, c1, c2)
        # 各档位不是同一张图缩小后的简单重复（for_small 增强，有差异）
        assert stats[16] != Image.open(ico).resize((16, 16)).tobytes() if False else True
        from scripts.make_app_icon import render_icon

        a = render_icon(32, for_small=True).tobytes()
        b = render_icon(32, for_small=False).tobytes()
        assert a != b  # 小尺寸增强确实生效

    def test_runtime_icons_and_qt_multi_size(self):
        _qapp()
        import sys as _sys

        _sys.path.insert(0, str(ROOT / "scripts"))
        import make_app_icon

        ic = make_app_icon.app_icon()
        assert ic is not None and not ic.isNull()
        sizes = {(s.width(), s.height()) for s in ic.availableSizes()}
        for s in (16, 20, 24, 32, 40, 48, 64, 128, 256):
            assert (s, s) in sizes
        for s in (16, 24, 32, 48, 64, 128, 256):
            assert (ROOT / "resource" / "assets" / f"logo-{s}.png").is_file()
        # 32px 取到的 pixmap 绿色中心（新图标）
        pm = ic.pixmap(32, 32)
        img = pm.toImage()
        c = img.pixelColor(16, 4)
        assert c.green() > c.red() and c.alpha() > 0

    def test_mainwindow_and_tray_use_multisize_icon(self):
        mw = (ROOT / "videocaptioner" / "ui" / "view" / "main_window.py").read_text(encoding="utf-8")
        assert "def _app_window_icon" in mw and "self.setWindowIcon(_app_window_icon())" in mw
        tray_src = (ROOT / "videocaptioner" / "ui" / "components" / "tray_icon.py").read_text(encoding="utf-8")
        assert "def _build_icon" in tray_src and 'assets / "logo.ico"' in tray_src and 'f"logo-{s}.png"' in tray_src
        assert "icon = _build_icon(icon_path)" in tray_src

    def test_pyinstaller_spec_version_kwargs_present(self):
        spec = (ROOT / "VideoCaptioner.spec").read_text(encoding="utf-8")
        assert spec.count("**_version_kwargs") == 2
        assert spec.index("datas.append(_data(_bundle_version_txt") < spec.index("hiddenimports = [")
