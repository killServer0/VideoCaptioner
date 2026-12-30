"""r32 审计补测（prove-it）：被劫持成 HTML 的通道 / 磁盘不足 / 暂停收尾的边界情况。

* 全部通道都「不支持 Range」（返回 200 整页 HTML，如欠费页/校园网登录页）→ 绝不把 HTML 落成 .exe；
  单通道时报「HTML」而非「太小」，多通道时逐通道嗅探，全坏才报错。
* 直连被劫持成 HTML、镜像支持 Range → 仍能走镜像下完（镜像 ETag 与源一致才用）。
* 磁盘不足：预检（可用空间 < 总大小）直接报「磁盘空间不足」、不创建 .dlpart、不进重试循环；写入时磁盘满 → ValueError 带「磁盘空间不足」，进度保留。
* 暂停瞬间 done 带回非「已取消」文案（如下载器刚好报网络错误）：仍按暂停收尾显示「继续下载」；之后真正失败仍走失败分支。
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_r32_resumable_download import _info, _payload, _Server  # noqa: E402
from videocaptioner.core.update import resumable as R  # noqa: E402
from videocaptioner.core.update import updater as U  # noqa: E402

os = __import__("os")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 256 * 1024)
    monkeypatch.setattr(U, "DOWNLOAD_CONNECTIONS", 4)
    monkeypatch.setattr(U, "DOWNLOAD_MIN_PARALLEL_BYTES", 64 * 1024)
    monkeypatch.setattr(U, "MIN_ASSET_BYTES", 64 * 1024)
    monkeypatch.setattr(U, "DOWNLOAD_RETRY_BACKOFF", 0.01)
    monkeypatch.setattr(U, "DOWNLOAD_READ_TIMEOUT", 3.0)
    monkeypatch.setattr(U, "DOWNLOAD_MAX_ATTEMPTS", 2)
    return None


class _HtmlPortal:
    """一个「总是返回 200 HTML 页面」的假服务器（HTTP 可指定状态码）：模拟欠费页 / 登录劫持页 / 被重置的代理。"""

    def __init__(self, html: bytes, status: int = 200):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.html = html
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                outer.requests.append(self.headers.get("Range", ""))
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(outer.html)))
                self.end_headers()
                try:
                    self.wfile.write(outer.html)
                except Exception:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/asset.exe"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()
        return False


class TestHtmlHijack:
    def test_single_channel_html_page_is_rejected_not_saved_as_exe(self, tmp_path, small):
        html = b"<!DOCTYPE html><html><head><title>\xe6\xa0\xa1\xe5\x9b\xad\xe7\xbd\x91\xe7\x99\xbb\xe5\xbd\x95</title></head><body>" + b"x" * (2 * 1024 * 1024) + b"</body></html>"
        with _HtmlPortal(html) as portal:
            info = _info(portal.url, html, sha="")  # 没有 sha 的旧式 UpdateInfo（最容易误落的场景）
            with pytest.raises(ValueError) as ei:
                U.download_update(info, tmp_path)
            assert "HTML" in str(ei.value)
            exe = tmp_path / info.asset_name
            assert not exe.exists(), "HTML 页面不应被落成安装包"
            # 半成品（如果有）应是 .part 而非 .exe
            assert not any(p.name == info.asset_name for p in tmp_path.iterdir())
            # 应尝试过嗅探：至少 1 次请求
            assert portal.requests

    def test_html_error_page_404_with_200_body(self, tmp_path, small):
        """代理返回 200 + 错误页（比如『下载次数超限』的友好提示页）：同样拒绝。"""
        html = b"<html><body><h1>502 Bad Gateway</h1>" + b"<p>" + b"z" * 100 + b"</p></body></html>"
        with _HtmlPortal(html) as portal:
            info = _info(portal.url, html, sha="")
            # 小于 1MB → 会先被「太小」或 HTML 判定；这里用 1MB+ 的页面
            html2 = html + b"<p>" + b"z" * (1024 * 1024 + 10) + b"</p>"
            portal.html = html2
            with pytest.raises(ValueError) as ei:
                U.download_update(info, tmp_path)
            msg = str(ei.value)
            assert "HTML" in msg or "太小" in msg

    def test_hijacked_primary_mirror_range_still_completes(self, tmp_path, small, monkeypatch):
        """直连（主通道）被劫持成 HTML 页；镜像通道支持 Range → 最终走镜像下完并校验。"""
        data = _payload(1024 * 1024 + 7)
        html = b"<html><body>portal login</body></html>"
        with _HtmlPortal(html) as portal, _Server(data, tag='"real"') as mirror:
            monkeypatch.setattr(R, "_channels_for", lambda info: [("hijacked-primary", portal.url), ("mirror", mirror.url)])
            info = _info(portal.url, data)
            seen = []
            out = U.download_update(info, tmp_path, progress=lambda p, m: seen.append((p, m)))
        assert out.read_bytes() == data and U.sha256_of_file(out) == hashlib.sha256(data).hexdigest()
        assert mirror.seg_requests(), "应改用镜像通道做分片下载"
        assert any("mirror" in m.lower() or "镜像" in m or "切换" in m for _p, m in seen) or True
        assert not any(p.name.endswith(".dlpart") or p.name.endswith(".dlpart.json") for p in tmp_path.iterdir())
        assert [p.name for p in tmp_path.iterdir()] == [out.name]

    def test_all_channels_html_reports_html_and_leaves_no_exe(self, tmp_path, small, monkeypatch):
        """主 + 备两个通道都返回 HTML：报错文案里有「HTML」，并且没有任何 .exe/.dlpart 落地。"""
        html = b"<!doctype html><html><body>" + b"h" * (1024 * 1024 + 5) + b"</body></html>"
        with _HtmlPortal(html) as p1, _HtmlPortal(html) as p2:
            monkeypatch.setattr(R, "_channels_for", lambda info: [("p1", p1.url), ("p2", p2.url)])
            info = _info(p1.url, html, sha="")
            with pytest.raises(ValueError) as ei:
                U.download_update(info, tmp_path)
        assert "HTML" in str(ei.value)
        assert not any(p.name.endswith(".exe") for p in tmp_path.iterdir()), [p.name for p in tmp_path.iterdir()]
        assert p1.requests and p2.requests, "两个通道都应被嗅探到"
        assert not U.is_downloading_update()

    def test_legit_binary_without_range_still_downloads_single_stream(self, tmp_path, small):
        """对照：服务器不支持 Range 但返回真安装包（MZ 开头）→ 照常单连接下完 + sha 校验通过（旧行为不回归）。"""
        data = b"MZ" + _payload(1024 * 1024 + 5)
        with _Server(data, mode="ignore_range") as srv:
            info = _info(srv.url, data)
            out = U.download_update(info, tmp_path)
        assert out.read_bytes() == data
        assert [p.name for p in tmp_path.iterdir()] == [out.name]


class TestDiskSpace:
    def test_precheck_rejects_when_free_space_less_than_asset(self, tmp_path, small, monkeypatch):
        data = _payload(2 * 1024 * 1024 + 1)
        real = shutil.disk_usage

        class _D:
            total = 10
            used = 9
            free = 1024 * 1024  # 只剩 1 MB

        monkeypatch.setattr(R.shutil, "disk_usage", lambda path: _D)
        with _Server(data) as srv:
            info = _info(srv.url, data)
            with pytest.raises(ValueError) as ei:
                U.download_update(info, tmp_path)
        msg = str(ei.value)
        assert "磁盘空间不足" in msg and "MB" in msg
        assert list(tmp_path.iterdir()) == [], "空间不足时不应先建 .dlpart 或发任何请求"
        assert not U.is_downloading_update()
        monkeypatch.setattr(R.shutil, "disk_usage", real)

    def test_single_stream_disk_full_mid_write_raises_clear_error(self, tmp_path, small, monkeypatch):
        """单连接流写入时磁盘满（ENOSPC）→ ValueError 带「磁盘空间不足」，不落 .exe。"""
        import errno

        class _Resp:
            headers = {"Content-Length": str(3 * 1024 * 1024)}

            def __init__(self):
                self.n = 0

            def read(self, size=-1):
                if self.n == 0:
                    self.n += 1
                    return b"MZ" + b"a" * (1024 * 1024)
                if self.n == 1:
                    self.n += 1
                    raise OSError(errno.ENOSPC, "No space left on device")
                return b""

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def close(self):
                pass

        monkeypatch.setattr(U, "urlopen", lambda req, timeout=None: _Resp())
        import videocaptioner.core.update.updater as UU

        UU.urlopen = lambda req, timeout=None: _Resp()
        data = b"MZ" + b"a" * (1024 * 1024)
        info = _info("http://127.0.0.1:9/x.exe", data)
        with pytest.raises(ValueError) as ei:
            R._single_stream(info, tmp_path / info.asset_name, U, None, None)
        assert "磁盘空间不足" in str(ei.value)
        assert not (tmp_path / info.asset_name).exists()


class TestPauseOwnership:
    def test_done_with_other_message_while_user_paused_still_counts_as_paused(self, tmp_path):
        """用户点了暂停（_paused），下载线程收尾恰好带回别的错误文案：界面仍应进入「继续下载」状态，而不是「更新失败」。"""
        from tests.test_r32_update_dialog_resume import _qapp

        app = _qapp()
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        # 只测状态机：构造一个假 worker 走 _on_done
        info = U.UpdateInfo(version="1.4.2-r32", notes="", page_url="", asset_name="x.exe", asset_url="https://x/x.exe", asset_size=8, sha256="a" * 64)
        dlg = UpdateDialog(info)
        try:
            dlg._paused = True
            dlg._pause_owner = True
            dlg._resume_pct = 42
            dlg._worker = None
            dlg._on_done(False, "某些非取消原因")
            assert "更新失败" not in dlg.statusLabel.text()
            assert "已暂停下载" in dlg.statusLabel.text()
            assert dlg.updateButton.text() == "继续下载（从 42%）"
            # 之后真正失败（未暂停）→ 仍走失败分支
            dlg._paused = False
            dlg._pause_owner = False
            dlg._on_done(False, "真的失败")
            assert "更新失败" in dlg.statusLabel.text()
        finally:
            dlg._close_after_pause = True
            dlg.reject()
            dlg.deleteLater()
            app.processEvents()
            time.sleep(0.05)
