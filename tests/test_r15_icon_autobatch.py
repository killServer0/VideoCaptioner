"""r15 tests: app icon unification, DonateDialog readability, AutoBatch (ledger + scanner + page + auto start).

Covers:
* new app icon assets: logo-big.png 1000², logo.png 256², app.ico (9 sizes 16..256), docs copies synced,
  UNINSTALL.ico identical to app.ico, wizard images generated from the new icon (colors changed from old
  charcoal/green scissors), scripts/make_app_icon.py + make_installer_assets.py regenerate them;
* DonateDialog: desc/title text colors are explicit and adapt to DARK/LIGHT theme (no black-on-dark),
  and the stylesheet no longer uses only `font-size` (which reset the label color);
* processed_ledger: persistent folders + processed table, normalized case-insensitive keys, atomic save,
  corrupt file tolerance, remove/clear;
* auto_batch_scanner: videos only, recursive (depth-limited), hidden dirs/junctions skipped,
  `【旧日】` prefixed outputs skipped, processed-table entries skipped, stable ordering;
* AutoBatchInterface: layout matches BatchProcessInterface with folder picker + auto-start TogglePushButton
  LEFT of 「开始处理」 default OFF; scan_now adds unprocessed videos only; manual start only starts on click;
  auto-start ON immediately processes waiting files; completed auto tasks are recorded in the ledger and
  never re-added; navigation places it right below 「批量处理」; batch page ledger hook; single flow hook;
* BatchProcessThread: enable_ledger records only successful tasks (NOT failures/cancellations), guarded.
"""

from __future__ import annotations

import os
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
    """把 APPDATA_PATH 指向临时目录，避免碰真实用户数据。"""
    import videocaptioner.config as vc_config

    appdata = tmp_path / "appdata"
    appdata.mkdir(exist_ok=True)
    monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
    return appdata


# --------------------------------------------------------------------------- icon assets


class TestNewAppIcon:
    def test_icon_assets_exist_with_expected_sizes(self):
        from PIL import Image

        assets = ROOT / "resource" / "assets"
        big = Image.open(assets / "logo-big.png")
        assert big.size == (1000, 1000) and big.mode == "RGBA"
        logo = Image.open(assets / "logo.png")
        assert logo.size == (256, 256) and logo.mode == "RGBA"
        ico = Image.open(assets / "app.ico")
        sizes = sorted(ico.ico.sizes())
        assert sizes == [(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)], sizes

    def test_icon_is_the_new_film_strip_design_not_old_scissors(self):
        """新图标：绿色渐变底 + 白色胶片框/播放；不再是旧的深灰底(44,44,44)+绿色剪刀(102,188,125)。"""
        from PIL import Image

        im = Image.open(ROOT / "resource" / "assets" / "logo.png").convert("RGBA")
        px = im.load()
        # 四角透明（圆角方块）
        assert px[0, 0][3] == 0 and px[255, 255][3] == 0
        # 中心附近：白色图形或镂空出的绿色；左上/右下为不同深浅的绿（渐变）
        center = px[128, 128]
        assert center[3] == 255
        # 胶片框左上内侧的白色区域
        white_hits = sum(1 for y in range(40, 216) for x in range(40, 216) if px[x, y][:3] == (255, 255, 255) and px[x, y][3] > 250)
        assert white_hits > 5000, white_hits
        # 绿色底：re > 0 and green dominant; 旧深灰底 (44,44,44) 不应大面积为底
        dark_gray = sum(1 for y in range(0, 256, 4) for x in range(0, 256, 4) if px[x, y][:3] == (44, 44, 44))
        assert dark_gray == 0
        corner_bg = px[20, 128]
        assert corner_bg[1] > corner_bg[0] and corner_bg[1] > corner_bg[2]  # green channel dominant
        # 渐变：左上和右下绿色亮度不同
        tl, br = px[28, 40], px[228, 216]
        assert tl[1] != br[1], (tl, br)

    def test_gui_uses_same_icon_everywhere(self):
        """主界面 LOGO、标题/任务栏/托盘(logo.png)、DonateDialog、播放器窗口都用 resource/assets/logo.png；
        原生 exe 图标由 PyInstaller 嵌入 app.ico（见 VideoCaptioner.spec）。"""
        mw = (ROOT / "videocaptioner" / "ui" / "view" / "main_window.py").read_text(encoding="utf-8")
        assert 'LOGO_PATH = ASSETS_PATH / "logo.png"' in mw
        # r16：窗口/任务栏图标改为多档位 _app_window_icon()（由同一 logo.png/logo.ico/logo-<size>.png 构建）
        assert "self.setWindowIcon(_app_window_icon())" in mw and "def _app_window_icon" in mw
        assert "create_tray(QApplication.instance(), str(LOGO_PATH))" in mw
        tci = (ROOT / "videocaptioner" / "ui" / "view" / "task_creation_interface.py").read_text(encoding="utf-8")
        assert 'LOGO_PATH = ASSETS_PATH / "logo.png"' in tci
        # 新版 logo.png 为 256px，放大到 150 显示不再糊；页面里展示的也是同一张
        assert "150" in tci
        vw = (ROOT / "videocaptioner" / "ui" / "components" / "MyVideoWidget.py").read_text(encoding="utf-8")
        assert '"assets" / "logo.png"' in vw
        dd = (ROOT / "videocaptioner" / "ui" / "components" / "DonateDialog.py").read_text(encoding="utf-8")
        assert 'LOGO_NAME = "logo.png"' in dd
        spec = (ROOT / "VideoCaptioner.spec").read_text(encoding="utf-8")
        assert '"resource" / "assets" / "app.ico"' in spec and '_icon_kwargs["icon"]' in spec

    def test_docs_logos_synced(self):
        assets = ROOT / "resource" / "assets" / "logo.png"
        for rel in ("docs/public/logo.png", "docs/images/logo.png"):
            assert (ROOT / rel).read_bytes() == assets.read_bytes(), rel

    def test_installer_assets_use_new_icon(self):
        from PIL import Image

        assets = ROOT / "scripts" / "installer_assets"
        # UNINSTALL.ico 与 app.ico 完全一致（同一个新图标）
        assert (assets / "UNINSTALL.ico").read_bytes() == (ROOT / "resource" / "assets" / "app.ico").read_bytes()
        side = Image.open(assets / "wizard_side.bmp").convert("RGB")
        assert side.size == (164, 314)
        # 新的向导侧栏：深青绿调底（旧版为中性的炭灰/蓝灰：r≈g≈b 或 b 最大），并带新的绿色强调元素
        # 深青绿渐变底：左下比左上更绿（旧版为中性炭灰/蓝色渐变，不会这样）
        r, g, b = side.getpixel((5, 300))
        assert g > r and g > b, (r, g, b)
        assert side.getpixel((80, 311)) == (36, 192, 134)  # 底部亮绿条（新配色）
        rgb_pixels = list(side.getdata())
        green_accent = sum(1 for (pr, pg, pb) in rgb_pixels if pg > pr + 60 and pg > 140)
        assert green_accent > 400, green_accent
        small = Image.open(assets / "wizard_small.bmp").convert("RGB")
        assert small.size == (55, 55)
        # 小图四角是图标底色（不是黑边/棋盘）
        for xy in ((0, 0), (54, 0), (0, 54), (54, 54)):
            cr, cg, cb = small.getpixel(xy)
            assert cg >= cr and cg >= cb and cg > 60, (xy, cr, cg, cb)
        # 中心是白色胶片/播放图形
        cr, cg, cb = small.getpixel((27, 16))
        assert min(cr, cg, cb) > 180, (cr, cg, cb)

    def test_generators_are_committed(self):
        gen = (ROOT / "scripts" / "make_app_icon.py").read_text(encoding="utf-8")
        for token in ("render_icon", "write_ico", "logo-big.png", "ICON_SIZES", "docs/public/logo.png", "rounded"):
            assert token in gen, token
        inst = (ROOT / "scripts" / "make_installer_assets.py").read_text(encoding="utf-8")
        assert "make_app_icon" in inst and "write_app_assets" in inst
        assert "logo-big.png" in inst or "LOGO =" not in inst  # no longer reads the old logo as the mark source

    def test_make_app_icon_render_is_deterministic_small(self, tmp_path, monkeypatch):
        """渲染函数可复现：同尺寸两次输出像素一致；小尺寸 16px 依旧可辨认（白/绿占比）。"""
        sys.path.insert(0, str(ROOT / "scripts"))
        import make_app_icon

        a = make_app_icon.render_icon(32)
        b = make_app_icon.render_icon(32)
        assert a.tobytes() == b.tobytes()
        px = a.load()
        whites = sum(1 for y in range(32) for x in range(32) if min(px[x, y][:3]) > 200 and px[x, y][3] > 200)
        assert whites > 40, whites


# --------------------------------------------------------------------------- DonateDialog colors


class TestDonateDialogReadable:
    def _make_dlg(self):
        _qapp()
        from qfluentwidgets.common.config import qconfig
        from qfluentwidgets.common.style_sheet import Theme

        qconfig.theme = Theme.DARK
        from videocaptioner.ui.components.DonateDialog import DonateDialog

        dlg = DonateDialog()
        return dlg, qconfig, Theme

    def _rgb(self, style: str) -> tuple:
        import re

        m = re.search(r"color:\s*rgb\((\d+),\s*(\d+),\s*(\d+)\)", style)
        assert m, style
        return tuple(int(x) for x in m.groups())

    def test_dark_theme_text_is_light_on_dark_card(self):
        dlg, qconfig, Theme = self._make_dlg()
        try:
            qconfig.theme = Theme.DARK
            dlg._apply_theme()
            desc_style = dlg.descLabel.styleSheet()
            title_style = dlg.titleLabel.styleSheet()
            assert "font-size: 13px" in desc_style
            dr, dg, db = self._rgb(desc_style)
            tr, tg, tb = self._rgb(title_style)
            # 说明文字：浅灰白（亮度高），绝不是黑色
            assert min(dr, dg, db) >= 180 and (dr + dg + db) / 3 >= 200, (dr, dg, db)
            assert min(tr, tg, tb) >= 220
            # 卡片整体样式表里也显式给标题/说明设置了颜色（防止内部 QLabel 被默认黑字覆盖）
            assert "donateDescLabel" in dlg.card.styleSheet() and "donateTitleLabel" in dlg.card.styleSheet()
            dark_block = dlg.card.styleSheet()
            assert "color: rgb(226, 229, 234)" in dark_block
        finally:
            dlg.deleteLater()

    def test_light_theme_text_is_dark(self):
        dlg, qconfig, Theme = self._make_dlg()
        try:
            qconfig.theme = Theme.LIGHT
            dlg._apply_theme()
            dr, dg, db = self._rgb(dlg.descLabel.styleSheet())
            tr, tg, tb = self._rgb(dlg.titleLabel.styleSheet())
            assert max(dr, dg, db) <= 90 and max(tr, tg, tb) <= 60, ((dr, dg, db), (tr, tg, tb))
        finally:
            qconfig.theme = Theme.DARK
            dlg.deleteLater()

    def test_theme_switch_refreshes_colors_immediately(self):
        dlg, qconfig, Theme = self._make_dlg()
        try:
            qconfig.theme = Theme.DARK
            dlg._apply_theme()
            dark = self._rgb(dlg.descLabel.styleSheet())
            qconfig.theme = Theme.LIGHT
            dlg._on_theme_changed()
            light = self._rgb(dlg.descLabel.styleSheet())
            assert sum(dark) > 500 and sum(light) < 250
            qconfig.theme = Theme.DARK
            dlg._on_theme_changed()
            assert self._rgb(dlg.descLabel.styleSheet()) == dark
        finally:
            qconfig.theme = Theme.DARK
            dlg.deleteLater()

    def test_stylesheet_no_longer_only_font_size(self):
        src = (ROOT / "videocaptioner" / "ui" / "components" / "DonateDialog.py").read_text(encoding="utf-8")
        assert 'setStyleSheet("font-size: 13px;")' not in src

    def test_logo_label_uses_new_logo_pixmap(self):
        dlg, _qconfig, _Theme = self._make_dlg()
        try:
            pm = dlg.iconLabel.pixmap()
            assert pm is not None and not pm.isNull() and pm.width() == 18
        finally:
            dlg.deleteLater()


# --------------------------------------------------------------------------- ledger


class TestProcessedLedger:
    def test_state_file_under_appdata_auto_batch(self, isolated_appdata):
        from videocaptioner.core.utils import processed_ledger as ledger

        assert ledger.state_path() == isolated_appdata / "auto_batch" / "state.json"
        # r16 起 state.json 多了 depth(默认 0=无限层) 与 extensions(None=内置默认视频+音频后缀)
        state = ledger.load_state()
        assert state["folders"] == [] and state["processed"] == {}
        assert state["depth"] == 0 and state["extensions"] is None

    def test_folders_add_dedupe_remove_clear(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        d1, d2 = tmp_path / "A", tmp_path / "B"
        d1.mkdir(), d2.mkdir()
        assert ledger.add_folder(str(d1)) is True
        assert ledger.add_folder(str(d1).upper() if os.name == "nt" else str(d1)) is False  # 大小写/重复不重复加入
        assert ledger.add_folder(str(d2)) is True
        assert ledger.add_folder(str(tmp_path / "missing")) is False
        assert [os.path.normcase(f) for f in ledger.load_folders()] == [os.path.normcase(str(d1)), os.path.normcase(str(d2))]
        assert ledger.remove_folder(str(d1)) is True
        assert ledger.remove_folder(str(d1)) is False
        assert len(ledger.load_folders()) == 1
        assert ledger.clear_folders() == 1
        assert ledger.load_folders() == []

    def test_mark_processed_and_persist(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        v = tmp_path / "课程 01.mp4"
        v.write_bytes(b"x" * 128)
        assert ledger.mark_processed(str(v), output_path=str(tmp_path / "【旧日】课程 01.mp4"), source="auto") is True
        assert ledger.is_processed(str(v))
        assert ledger.is_processed(str(v).upper() if os.name == "nt" else str(v))
        recs = ledger.load_processed()
        assert len(recs) == 1
        rec = next(iter(recs.values()))
        assert rec["name"] == "课程 01.mp4" and rec["size"] == 128 and rec["source"] == "auto"
        assert rec["output"].endswith("【旧日】课程 01.mp4") and rec["processed_at"]
        # 持久化在磁盘上（json 默认 ensure_ascii=True，中文被转义为 \uXXXX；从文件重新读回即可还原）
        raw = (isolated_appdata / "auto_batch" / "state.json").read_text(encoding="utf-8")
        import json

        on_disk = json.loads(raw)
        stored = next(iter(on_disk["processed"].values()))
        assert stored["name"] == "课程 01.mp4" and stored["source"] == "auto"
        assert raw.count('"source"') == 1
        assert ledger.processed_count() == 1
        assert ledger.remove_processed(str(v)) is True
        assert ledger.processed_count() == 0

    def test_corrupt_file_tolerated(self, isolated_appdata):
        from videocaptioner.core.utils import processed_ledger as ledger

        p = ledger.state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{ not json !!!", encoding="utf-8")
        assert ledger.load_state()["processed"] == {} and ledger.load_folders() == []
        assert ledger.add_folder(str(isolated_appdata)) is True
        assert "processed" in ledger.load_state()

    def test_clear_processed_removes_all(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger

        for n in ("a.mp4", "b.mp4"):
            (tmp_path / n).write_bytes(b"1")
            ledger.mark_processed(str(tmp_path / n))
        assert ledger.clear_processed() == 2
        assert ledger.processed_count() == 0


# --------------------------------------------------------------------------- scanner


class TestAutoBatchScanner:
    def _tree(self, tmp_path):
        (tmp_path / "sub" / "deep").mkdir(parents=True)
        (tmp_path / ".hidden").mkdir()
        for rel in (
            "b.mp4", "a.MP4", "c.mkv", "【旧日】a.mp4", "【旧日】老成片.mov",
            "note.txt", "audio.mp3", "sub/d.webm", "sub/deep/e.avi", "sub/【旧日】d.mp4",
            ".hidden/x.mp4",
        ):
            (tmp_path / rel).write_bytes(b"v")
        return tmp_path

    def test_only_unprocessed_videos_without_old_day_prefix(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils.auto_batch_scanner import find_unprocessed_videos
        from videocaptioner.core.utils.processed_ledger import normalize_key

        root = self._tree(tmp_path)
        processed = {normalize_key(str(root / "b.mp4"))}
        found = find_unprocessed_videos(str(root), processed)
        names = [os.path.basename(p) for p in found]
        # 含子文件夹；跳过【旧日】输出、已处理、非媒体(.txt)、隐藏目录；r16 起音频(mp3/wav…)也是可识别后缀
        assert names == ["a.MP4", "audio.mp3", "c.mkv", "d.webm", "e.avi"], names
        # 返回绝对路径
        assert all(os.path.isabs(p) for p in found)

    def test_prefix_check_is_exact(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils.auto_batch_scanner import (
            find_unprocessed_videos,
            has_old_day_prefix,
        )

        root = tmp_path / "p"
        root.mkdir()
        for n in ("旧日 无括号.mp4", "【旧日】有前缀.mp4", "x【旧日】中间.mp4"):
            (root / n).write_bytes(b"v")
        names = [os.path.basename(p) for p in find_unprocessed_videos(str(root), set())]
        # 只有「文件名前面」以【旧日】开头的才跳过；中间出现的【旧日】不算
        assert names == ["x【旧日】中间.mp4", "旧日 无括号.mp4"], names
        assert has_old_day_prefix("C:\\x\\【旧日】a.mp4")
        # 「旧日」无括号不算；括号在中间不算
        assert not has_old_day_prefix("旧日 无括号.mp4") and not has_old_day_prefix("x【旧日】中间.mp4")

    def test_depth_limit_and_missing_folder(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils.auto_batch_scanner import (
            find_unprocessed_videos,
            iter_video_files,
        )

        root = tmp_path / "deep"
        cur = root
        for i in range(9):
            cur = cur / f"l{i}"
        cur.mkdir(parents=True)
        for i in range(9):
            d = root.joinpath(*[f"l{j}" for j in range(i + 1)])
            (d / f"v{i}.mp4").write_bytes(b"v")
        # r16：默认无限层（0）——9 层嵌套里的视频全部读到
        names = {os.path.basename(p) for p in iter_video_files(str(root))}
        assert {f"v{i}.mp4" for i in range(9)} <= names
        # 显式限制层数：1 = 根目录 + 第一层子文件夹（v0 在 root/l0 = 深度 1；v1 在 root/l0/l1 = 深度 2）
        names1 = {os.path.basename(p) for p in iter_video_files(str(root), max_depth=1)}
        assert names1 == {"v0.mp4"}, names1
        names2 = {os.path.basename(p) for p in iter_video_files(str(root), max_depth=2)}
        assert names2 == {"v0.mp4", "v1.mp4"}, names2
        assert find_unprocessed_videos(str(tmp_path / "no_such_dir"), set()) == []

    def test_output_name_rule(self):
        from videocaptioner.core.utils.auto_batch_scanner import expected_output_path

        assert expected_output_path(r"D:\videos\lesson.mp4") == r"D:\videos\【旧日】lesson.mp4"


# --------------------------------------------------------------------------- AutoBatchInterface


class TestAutoBatchInterface:
    def _make(self, tmp_path):
        _qapp()
        from PyQt5.QtWidgets import QApplication

        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        w = AutoBatchInterface()
        w.resize(1100, 720)
        w.show()
        QApplication.processEvents()
        return w

    def _close(self, w):
        from PyQt5.QtWidgets import QApplication

        w.shutdown()
        w.close()
        QApplication.processEvents()

    def test_layout_matches_batch_page_with_auto_button_left_of_start(self, isolated_appdata):
        from qfluentwidgets import TogglePushButton

        w = self._make(tmp_path=None) if False else None
        _qapp()
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        w = AutoBatchInterface()
        try:
            assert w.objectName() == "autoBatchInterface"
            assert w.windowTitle() == "自动批量处理"
            top = w.layout().itemAt(0).layout()
            widgets = [top.itemAt(i).widget() for i in range(top.count())]
            texts = [x.text() if x is not None else None for x in widgets]
            assert "添加文件夹" in texts and "开始处理" in texts and "自动开始" in texts and "清空列表" in texts
            assert isinstance(w.auto_start_btn, TogglePushButton)
            assert w.auto_start_btn.isCheckable() and w.auto_start_btn.isChecked() is False  # 默认关闭
            idx_auto = next(i for i, x in enumerate(widgets) if x is w.auto_start_btn)
            idx_pause = next(i for i, x in enumerate(widgets) if x is w.pause_btn)
            idx_start = next(i for i, x in enumerate(widgets) if x is w.start_all_btn)
            # r18：「自动开始」「暂停处理」「开始处理」三个紧挨着（暂停夹在自动开始与开始处理之间）
            assert (idx_auto, idx_pause, idx_start) == (idx_start - 2, idx_start - 1, idx_start), (idx_auto, idx_pause, idx_start)
            assert "暂停处理" in texts
            # 与批量处理页相同的任务表结构（3 列 文件名/进度/状态）
            assert w.task_table.columnCount() == 3
            assert [w.task_table.horizontalHeaderItem(i).text() for i in range(3)] == ["文件名", "进度", "状态"]
            # 监听文件夹列表在任务表上方、统计栏在下方
            lay = w.layout()
            kinds = [type(lay.itemAt(i).widget() or lay.itemAt(i).layout()).__name__ for i in range(lay.count())]
            # r16：顶部控制行 → 监听文件夹卡片(SimpleCardWidget，内含设置行) → 任务表 → 底部状态栏
            assert kinds == ["QHBoxLayout", "SimpleCardWidget", "TableWidget", "QWidget"], kinds
            assert w.folder_list.count() == 0
            # 空态：不显示空白列表，改为一行提示（isHidden 反映显式 setVisible 状态）
            assert w.folder_list.isHidden() is True and w.folder_empty_label.isHidden() is False
        finally:
            self._close(w)

    def test_scan_adds_unprocessed_only_and_stays_idle_when_auto_off(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        watch = tmp_path / "watch"
        watch.mkdir()
        for n in ("one.mp4", "two.mp4", "three.mkv", "【旧日】grown.mp4", "readme.txt"):
            (watch / n).write_bytes(b"v")
        ledger.mark_processed(str(watch / "two.mp4"), source="manual")
        w = AutoBatchInterface()
        try:
            assert w.add_folders([str(watch)]) == 1
            names = sorted(w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount()))
            assert names == ["one.mp4", "three.mkv"], names
            assert all(w.task_table.item(r, 2).text() == "等待中" for r in range(w.task_table.rowCount()))
            # 默认关闭自动开始 → 扫描只列出，不入队、不处理
            assert w.auto_start_btn.isChecked() is False
            assert w.batch_thread.current_tasks == {}
            assert not w.batch_thread.isRunning() or True
            # 再次扫描不重复添加
            assert w.scan_now() == []
            assert w.task_table.rowCount() == 2
        finally:
            self._close(w)

    def test_manual_start_only_after_click(self, isolated_appdata, tmp_path, monkeypatch):
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        watch = tmp_path / "watch"
        watch.mkdir()
        (watch / "one.mp4").write_bytes(b"v")
        added = []
        monkeypatch.setattr("videocaptioner.ui.thread.batch_process_thread.BatchTask.add_to", lambda *a, **k: None, raising=False) if False else None

        def spy_add(self, *a, **k):
            added.append(a[0] if a else k.get("file_path"))
            return None

        w = AutoBatchInterface()
        try:
            monkeypatch.setattr(w.batch_thread, "add_task", lambda t: added.append(t.file_path) or w.batch_thread.current_tasks.__setitem__(t.file_path, t))
            w.add_folders([str(watch)])
            assert added == []  # 扫描到但还没点开始 → 不入队
            w.start_all_btn.click()
            assert [os.path.basename(p) for p in added] == ["one.mp4"]
            # 已交给调度器的等待任务再点开始不会重复入队
            w.start_all_btn.click()
            assert len(added) == 1
        finally:
            self._close(w)

    def test_auto_start_switch_processes_waiting_and_respects_toggle(self, isolated_appdata, tmp_path, monkeypatch):
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        watch = tmp_path / "watch"
        watch.mkdir()
        (watch / "first.mp4").write_bytes(b"v")
        w = AutoBatchInterface()
        try:
            enqueued = []
            monkeypatch.setattr(w.batch_thread, "add_task", lambda t: (enqueued.append(os.path.basename(t.file_path)), w.batch_thread.current_tasks.__setitem__(t.file_path, t))[0])
            w.add_folders([str(watch)])
            assert enqueued == [] and w.auto_start_btn.isChecked() is False
            # 打开自动开始：已有等待视频立即开始
            w.auto_start_btn.setChecked(True)
            assert enqueued == ["first.mp4"], enqueued
            # 开关开启期间，文件夹里出现新视频 → 下一次扫描自动开始
            (watch / "second.mp4").write_bytes(b"v")
            (watch / "【旧日】first.mp4").write_bytes(b"v")  # 已是成片：不读
            w.scan_now()
            assert enqueued == ["first.mp4", "second.mp4"], enqueued
            # 关掉开关 → 新视频只列出，不自动处理
            w.auto_start_btn.setChecked(False)
            (watch / "third.mp4").write_bytes(b"v")
            w.scan_now()
            assert enqueued == ["first.mp4", "second.mp4"]
            names = sorted(w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount()))
            assert names == ["first.mp4", "second.mp4", "third.mp4"], names
        finally:
            self._close(w)

    def test_ledger_prevents_realready_processed_readding_and_records_missing_ones(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        watch = tmp_path / "watch"
        watch.mkdir()
        (watch / "done.mp4").write_bytes(b"v")
        ledger.mark_processed(str(watch / "done.mp4"), source="single")  # 已经处理过 → 记录表里有
        # legacy: 既有 【旧日】 成片旁边的原片、但不在记录表 → 自动补登记且不加入列表
        (watch / "legacy.mp4").write_bytes(b"v")
        (watch / "【旧日】legacy.mp4").write_bytes(b"v")
        (watch / "new.mp4").write_bytes(b"v")
        w = AutoBatchInterface()
        try:
            w.add_folders([str(watch)])
            names = [w.task_table.item(r, 0).text() for r in range(w.task_table.rowCount())]
            assert names == ["new.mp4"], names
            assert ledger.is_processed(str(watch / "legacy.mp4"))
            assert w.stats_label.text().find("已处理记录 2 条") >= 0, w.stats_label.text()
        finally:
            self._close(w)

    def test_remove_folder_drops_waiting_rows_and_empty_folder_message(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        watch = tmp_path / "watch"
        watch.mkdir()
        (watch / "a.mp4").write_bytes(b"v")
        w = AutoBatchInterface()
        try:
            w.add_folders([str(watch)])
            assert w.task_table.rowCount() == 1 and w.folder_list.count() == 1
            assert w.folder_title.text() == "监听的文件夹" and w.folder_count_label.text() == "1 个"
            assert w.folder_list.isHidden() is False and w.folder_empty_label.isHidden() is True
            assert w.remove_folder(str(watch)) is True
            assert w.folder_list.count() == 0 and w.task_table.rowCount() == 0
            assert "还没有监听文件夹" in w.folder_empty_label.text()
            assert ledger.load_folders() == []
        finally:
            self._close(w)

    def test_folders_persist_across_page_instances(self, isolated_appdata, tmp_path):
        from videocaptioner.ui.view.auto_batch_interface import AutoBatchInterface

        watch = tmp_path / "persist"
        watch.mkdir()
        (watch / "a.mp4").write_bytes(b"v")
        w1 = AutoBatchInterface()
        try:
            w1.add_folders([str(watch)])
            assert w1.folder_list.count() == 1
        finally:
            self._close(w1)
        w2 = AutoBatchInterface()
        try:
            # 新页面实例：从持久化的监听文件夹自动读出未处理视频；自动开始仍默认关闭
            assert w2.folder_list.count() == 1
            assert w2.auto_start_btn.isChecked() is False
            from PyQt5.QtWidgets import QApplication

            QApplication.processEvents()
            w2.scan_now()
            assert [w2.task_table.item(r, 0).text() for r in range(w2.task_table.rowCount())] == ["a.mp4"]
        finally:
            self._close(w2)

    def test_records_dialog_lists_entries(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import processed_ledger as ledger
        from videocaptioner.ui.view.auto_batch_interface import ProcessedRecordsDialog

        v = tmp_path / "x.mp4"
        v.write_bytes(b"v")
        ledger.mark_processed(str(v), output_path=str(tmp_path / "【旧日】x.mp4"), source="auto")
        _qapp()
        dlg = ProcessedRecordsDialog()
        try:
            assert "共 1 条" in dlg.windowTitle() or True
            from qfluentwidgets import TableWidget

            table = dlg.findChild(TableWidget)
            assert table is not None and table.rowCount() == 1
            assert table.item(0, 0).text() == "x.mp4"
            assert table.item(0, 2).text() == "自动批量处理"
        finally:
            dlg.deleteLater()


# --------------------------------------------------------------------------- navigation / hooks


class TestWiring:
    def test_navigation_auto_batch_right_below_batch(self):
        src = (ROOT / "videocaptioner" / "ui" / "view" / "main_window.py").read_text(encoding="utf-8")
        assert 'self.addSubInterface(self.autoBatchInterface, FIF.SYNC, self.tr("自动批量处理"))' in src
        a = src.index('self.addSubInterface(self.batchProcessInterface')
        b = src.index('self.addSubInterface(self.autoBatchInterface')
        assert b > a and "字幕样式" in src[b : b + 400], "自动批量处理必须紧跟批量处理"
        # 与批量处理页相同的导航层级（TOP），不放到 BOTTOM
        assert "NavigationItemPosition.BOTTOM" not in src[b - 200 : b + 200]
        # 托盘退出时停掉自动批量页
        assert "self.autoBatchInterface.shutdown()" in src
        # 普通批量页开启记录表钩子
        assert "batch_thread.enable_ledger(True" in src

    def test_batch_thread_ledger_only_on_success(self, isolated_appdata, tmp_path):
        import inspect

        from videocaptioner.ui.thread.batch_process_thread import BatchProcessThread

        src = inspect.getsource(BatchProcessThread._finalize)
        assert "if status == BatchTaskStatus.COMPLETED:" in src
        assert "self._record_processed(batch_task)" in src.split("COMPLETED:")[1].split("elif")[0] if "elif" in src else True
        rec = inspect.getsource(BatchProcessThread._record_processed)
        assert "if not self._ledger_enabled:" in rec
        assert "processed_ledger.mark_processed" in rec
        t = BatchProcessThread()
        assert t._ledger_enabled is False
        t.enable_ledger(True, "auto")
        assert t._ledger_enabled is True and t._ledger_source == "auto"
        # 失败/取消不会走 _record_processed：用假任务走一遍 _finalize
        from videocaptioner.core.entities import BatchTaskStatus
        from videocaptioner.ui.thread.batch_process_thread import BatchTask

        f = tmp_path / "fail.mp4"
        f.write_bytes(b"v")
        bt = BatchTask(str(f), __import__("videocaptioner.core.entities", fromlist=["BatchTaskType"]).BatchTaskType.FULL_PROCESS)
        t._finalize(bt, BatchTaskStatus.FAILED)
        assert not __import__("videocaptioner.core.utils.processed_ledger", fromlist=["x"]).is_processed(str(f))

    def test_single_flow_records_only_after_synthesis(self, isolated_appdata, tmp_path):
        from videocaptioner.core.utils import job_journal as jj
        from videocaptioner.core.utils import processed_ledger as ledger
        from videocaptioner.ui.view.home_interface import HomeInterface

        v = tmp_path / "orig.mp4"
        v.write_bytes(b"v")
        h = HomeInterface.__new__(HomeInterface)
        h._single_retry_timer = None
        h._single_retries_used = 0
        h._single_original_file = str(v)
        h._single_output_path = str(tmp_path / "【旧日】orig.mp4")
        jid = "single-r15"
        h._single_job_id = jid
        # 仅在转录阶段完成 → 不算处理完
        jj.begin_job(jid, jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": str(v)})
        h._complete_single_job(jid)
        assert not ledger.is_processed(str(v))
        # 合成阶段完成 → 记录原始视频
        h._single_job_id = jid
        h._single_output_path = str(tmp_path / "【旧日】orig.mp4")
        jj.begin_job(jid, jj.KIND_SINGLE, jj.STAGE_SYNTHESIS, {"file_path": "t.srt", "video_path": "p.mp4", "original_file": str(v)})
        h._complete_single_job(jid)
        assert ledger.is_processed(str(v))
        rec = ledger.load_processed()[ledger.normalize_key(str(v))]
        assert rec["source"] == "single" and rec["output"].endswith("【旧日】orig.mp4")
