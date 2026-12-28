"""r31：GitHub 公共只读镜像通道（免 VPN 回退）测试。

覆盖：通道清单/自定义/禁用；检查更新直连失败→公共镜像（交叉校验一致才采信、单镜像警告、镜像不一致拒绝、
全部失败信息）；下载安装包直连网络失败→镜像回退（ValueError 校验失败不换源）、镜像坏内容换下一个；
gh CLI 匿名查询/下载走镜像（本地假 session，不联网、不带 token）。
"""

from __future__ import annotations

import io
import urllib.error
from pathlib import Path

import pytest

from tests.test_r29_feedback import isolated_config as _impl_isolated_config
from videocaptioner.core import github_channels
from videocaptioner.core.update import updater as U


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    return _impl_isolated_config.__wrapped__(tmp_path, monkeypatch)

EXE_SHA = "758d0de9ea51aa840a03e6f8c16ae0aef1fad104a88c1ef710367d413235b1c8"
ZIP_SHA = "d820d2e76d73e9baee541601c10e43ff2eae9216cdb32766d21057ffbac7b18d"
TAG = "v1.4.2-r99"
EXE = "VideoCaptioner-Setup-win64-1.4.2-r99.exe"
URL_PREFIX = f"https://github.com/killServer0/VideoCaptioner/releases/download/{TAG}/"


def _release(tag=TAG, digest=EXE_SHA, size=212_000_000, notes="修复了一些问题"):
    return {
        "tag_name": tag,
        "name": tag,
        "body": notes,
        "html_url": f"https://github.com/killServer0/VideoCaptioner/releases/tag/{tag}",
        "published_at": "2026-12-28T00:00:00Z",
        "assets": [
            {"name": EXE, "browser_download_url": URL_PREFIX + EXE, "size": size, "digest": "sha256:" + digest},
        ],
    }


# ============================================================================ 通道清单
class TestChannelList:
    def test_default_mirrors_cover_api_and_download(self):
        names_api = [m.name for m in github_channels.api_mirrors()]
        names_dl = [m.name for m in github_channels.download_mirrors()]
        assert names_api[:2] == ["gh-proxy.com", "gh-proxy.org"]
        assert names_dl[:3] == ["gh-proxy.com", "gh-proxy.org", "ghproxy.net"]
        assert "ghproxy.net" not in names_api  # 该站不支持 API，不列入
        assert "仅公开只读数据" in github_channels.describe_channels()

    def test_env_custom_mirrors_come_first_and_are_normalized(self, monkeypatch):
        monkeypatch.setenv("VIDEOCAPTIONER_GITHUB_MIRRORS", " https://mirror.example.com , https://m2.example/ ,not-a-url ")
        mirrors = github_channels.api_mirrors()
        assert mirrors[0].prefix == "https://mirror.example.com/" and mirrors[0].name == "custom:mirror.example.com"
        assert mirrors[1].prefix == "https://m2.example/"
        assert mirrors[2].name == "gh-proxy.com"
        assert "custom:mirror.example.com" in [m.name for m in github_channels.download_mirrors()]

    def test_env_disable_turns_everything_off(self, monkeypatch):
        monkeypatch.setenv("VIDEOCAPTIONER_DISABLE_GITHUB_MIRRORS", "1")
        assert github_channels.api_mirrors() == []
        assert github_channels.download_mirrors() == []
        assert "已禁用" in github_channels.describe_channels()

    def test_mirror_url_prefix(self):
        original = "https://github.com/killServer0/VideoCaptioner/releases/download/v1/app.exe"
        assert github_channels.mirror_url("https://gh-proxy.com/", original) == "https://gh-proxy.com/" + original
        assert github_channels.mirror_url("https://gh-proxy.org", original) == "https://gh-proxy.org/" + original
        assert github_channels.is_official_api_url("https://api.github.com/repos/a/b") is True
        assert github_channels.is_official_api_url("http://127.0.0.1:1234/repos/a/b") is False
        assert github_channels.is_official_api_url("https://api.github.com.evil.example/x") is False
        assert github_channels.is_official_release_asset_url(original) is True
        assert github_channels.is_official_release_asset_url("https://raw.githubusercontent.com/a/b/master/x.apk") is False
        assert github_channels.is_official_release_asset_url("http://127.0.0.1:9/dl/app.exe") is False


# ============================================================================ 检查更新
class TestUpdateCheckViaMirrors:
    def _patch(self, monkeypatch, *, direct_error, web_error, mirror_replies):
        """mirror_replies: {prefix: dict|Exception}。返回 calls 列表。"""
        calls = []

        def fake_json(url, timeout):
            calls.append(url)
            if url == U.RELEASES_API:
                raise direct_error
            for prefix, reply in mirror_replies.items():
                if url == prefix + U.RELEASES_API:
                    if isinstance(reply, Exception):
                        raise reply
                    return reply
            raise AssertionError("unexpected url: " + url)

        def fake_web(timeout=10.0):
            raise web_error

        monkeypatch.setattr(U, "_http_get_json", fake_json)
        monkeypatch.setattr(U, "_fetch_release_via_web", fake_web)
        return calls

    def test_direct_api_and_web_down_falls_back_to_mirrors_with_cross_check(self, monkeypatch):
        calls = self._patch(
            monkeypatch,
            direct_error=urllib.error.URLError("TLS handshake blocked"),
            web_error=urllib.error.URLError("github.com blocked"),
            mirror_replies={"https://gh-proxy.com/": _release(), "https://gh-proxy.org/": _release()},
        )
        info, msg = U.fetch_latest_update("1.4.2-r31")
        assert msg == "" and info is not None
        assert info.version == "1.4.2-r99" and info.asset_name == EXE
        assert info.asset_url == URL_PREFIX + EXE  # 仍记录官方地址；下载时再映射镜像
        assert info.sha256 == EXE_SHA and info.asset_size == 212_000_000
        assert info.notes == "修复了一些问题"
        # 顺序：直连 API → gh-proxy.com API → gh-proxy.org API（一致后不再请求其它）
        assert calls == [U.RELEASES_API, "https://gh-proxy.com/" + U.RELEASES_API, "https://gh-proxy.org/" + U.RELEASES_API]

    def test_up_to_date_via_mirrors(self, monkeypatch):
        self._patch(
            monkeypatch, direct_error=urllib.error.URLError("blocked"), web_error=urllib.error.URLError("blocked"),
            mirror_replies={"https://gh-proxy.com/": _release(), "https://gh-proxy.org/": _release()},
        )
        info, msg = U.fetch_latest_update("1.4.2-r99")
        assert info is None and "已是最新版本（1.4.2-r99）" in msg

    def test_only_one_mirror_available_still_usable(self, monkeypatch):
        self._patch(
            monkeypatch, direct_error=urllib.error.URLError("blocked"), web_error=urllib.error.URLError("blocked"),
            mirror_replies={"https://gh-proxy.com/": _release(), "https://gh-proxy.org/": urllib.error.URLError("down")},
        )
        info, msg = U.fetch_latest_update("1.4.2-r31")
        assert msg == "" and info is not None and info.version == "1.4.2-r99"

    def test_first_mirror_down_second_works(self, monkeypatch):
        self._patch(
            monkeypatch, direct_error=TimeoutError("timed out"), web_error=urllib.error.URLError("blocked"),
            mirror_replies={"https://gh-proxy.com/": urllib.error.URLError("reset"), "https://gh-proxy.org/": _release()},
        )
        info, msg = U.fetch_latest_update("1.4.2-r31")
        assert msg == "" and info is not None and info.sha256 == EXE_SHA

    def test_mirrors_disagree_is_refused(self, monkeypatch):
        other = _release(digest=ZIP_SHA)  # 同一 tag/大小但 digest 不同 → 指纹不同
        self._patch(
            monkeypatch, direct_error=urllib.error.URLError("blocked"), web_error=urllib.error.URLError("blocked"),
            mirror_replies={"https://gh-proxy.com/": _release(), "https://gh-proxy.org/": other},
        )
        info, msg = U.fetch_latest_update("1.4.2-r31")
        assert info is None and "不一致" in msg and "镜像通道也不可用" in msg

    def test_all_channels_down_reports_each_reason(self, monkeypatch):
        self._patch(
            monkeypatch, direct_error=urllib.error.URLError("tls blocked"), web_error=urllib.error.URLError("web blocked"),
            mirror_replies={"https://gh-proxy.com/": urllib.error.URLError("mirror blocked"), "https://gh-proxy.org/": urllib.error.URLError("mirror2 blocked")},
        )
        info, msg = U.fetch_latest_update("1.4.2-r31")
        assert info is None
        assert "tls blocked" in msg and "备用通道也不可用" in msg and "镜像通道也不可用" in msg
        assert "gh-proxy.com" in msg and "gh-proxy.org" in msg

    def test_mirrors_disabled_never_touched(self, monkeypatch):
        monkeypatch.setenv("VIDEOCAPTIONER_DISABLE_GITHUB_MIRRORS", "1")
        calls = self._patch(
            monkeypatch, direct_error=urllib.error.URLError("tls blocked"), web_error=urllib.error.URLError("web blocked"),
            mirror_replies={"https://gh-proxy.com/": _release()},
        )
        info, msg = U.fetch_latest_update("1.4.2-r31")
        assert info is None and "镜像通道也不可用" in msg and "已禁用" in msg
        assert calls == [U.RELEASES_API]

    def test_direct_api_success_never_touches_mirrors(self, monkeypatch):
        calls = []

        def fake_json(url, timeout):
            calls.append(url)
            return _release()

        def boom(*a, **k):
            raise AssertionError("direct API ok; mirrors/web must not be used")

        monkeypatch.setattr(U, "_http_get_json", fake_json)
        monkeypatch.setattr(U, "_fetch_release_via_web", boom)
        info, msg = U.fetch_latest_update("1.4.2-r31")
        assert info is not None and msg == "" and calls == [U.RELEASES_API]

    def test_direct_web_fallback_still_preferred_over_mirrors(self, monkeypatch):
        calls = []

        def fake_json(url, timeout):
            calls.append(url)
            if url == U.RELEASES_API:
                raise urllib.error.HTTPError(url, 403, "rate limit", {}, io.BytesIO(b"{}"))
            raise AssertionError("web fallback succeeded; mirrors should not be queried: " + url)

        monkeypatch.setattr(U, "_http_get_json", fake_json)
        monkeypatch.setattr(U, "_fetch_release_via_web", lambda timeout=10.0: _release(notes="from web sha256: " + EXE_SHA))
        info, msg = U.fetch_latest_update("1.4.2-r31")
        assert info is not None and info.version == "v1.4.2-r99".lstrip("v") and msg == ""
        assert calls == [U.RELEASES_API]


# ============================================================================ 下载回退
class TestDownloadViaMirrors:
    def _info(self, url=None):
        return U.UpdateInfo(
            version="1.4.2-r99", notes="", page_url="https://github.com/killServer0/VideoCaptioner/releases",
            asset_name=EXE, asset_url=url or (URL_PREFIX + EXE), asset_size=212_000_000, sha256=EXE_SHA,
        )

    def test_download_falls_back_to_mirrors_in_order(self, tmp_path, monkeypatch):
        calls = []
        progress_seen = []

        def fake_dl(attempt, dest, progress=None, cancel=None):
            calls.append(attempt.asset_url)
            if len(calls) < 3:
                raise urllib.error.URLError("TLS reset by peer")
            dest.write_bytes(b"payload")
            return dest

        monkeypatch.setattr(U, "_download_with_acceleration", fake_dl)
        dest = U.download_update(self._info(), tmp_path, progress=lambda p, m: progress_seen.append(m))
        assert dest.read_bytes() == b"payload"
        assert calls == [URL_PREFIX + EXE, "https://gh-proxy.com/" + URL_PREFIX + EXE, "https://gh-proxy.org/" + URL_PREFIX + EXE]
        assert any("公共镜像通道 gh-proxy.com" in m for m in progress_seen)
        assert U.is_downloading_update() is False

    def test_direct_checksum_failure_is_not_masked_by_mirrors(self, tmp_path, monkeypatch):
        calls = []

        def fake_dl(attempt, dest, progress=None, cancel=None):
            calls.append(attempt.asset_url)
            raise ValueError("安装包校验失败（sha256 不一致：期望 abc…，实际 def…）")

        monkeypatch.setattr(U, "_download_with_acceleration", fake_dl)
        with pytest.raises(ValueError, match="校验失败"):
            U.download_update(self._info(), tmp_path)
        assert calls == [URL_PREFIX + EXE]  # 只试了直连，没有用镜像去绕过校验失败
        assert U.is_downloading_update() is False

    def test_mirror_returning_bad_content_tries_next_mirror(self, tmp_path, monkeypatch):
        calls = []

        def fake_dl(attempt, dest, progress=None, cancel=None):
            calls.append(attempt.asset_url)
            if attempt.asset_url.startswith("https://github.com/"):
                raise urllib.error.URLError("直连 TLS 被重置")
            if "gh-proxy.com" in attempt.asset_url:
                raise ValueError("下载到的内容是 HTML 页面而不是安装包")
            dest.write_bytes(b"good")
            return dest

        monkeypatch.setattr(U, "_download_with_acceleration", fake_dl)
        dest = U.download_update(self._info(), tmp_path)
        assert dest.read_bytes() == b"good"
        assert len(calls) == 3 and calls[0].startswith("https://github.com/") and "gh-proxy.org" in calls[2]

    def test_all_download_channels_down_reports_channels(self, tmp_path, monkeypatch):
        calls = []

        def fake_dl(attempt, dest, progress=None, cancel=None):
            calls.append(attempt.asset_url)
            raise ConnectionError("blocked " + attempt.asset_url.split("/")[2])

        monkeypatch.setattr(U, "_download_with_acceleration", fake_dl)
        with pytest.raises(RuntimeError) as ei:
            U.download_update(self._info(), tmp_path)
        msg = str(ei.value)
        assert "更新包下载失败" in msg and "gh-proxy.com" in msg and "gh-proxy.org" in msg and "ghproxy.net" in msg
        assert len(calls) == 4
        assert U.is_downloading_update() is False

    def test_non_github_asset_url_keeps_original_error_type(self, tmp_path, monkeypatch):
        calls = []

        def fake_dl(attempt, dest, progress=None, cancel=None):
            calls.append(attempt.asset_url)
            raise ConnectionError("local server down")

        monkeypatch.setattr(U, "_download_with_acceleration", fake_dl)
        local = "http://127.0.0.1:9/releases/download/v1/app.exe"
        with pytest.raises(ConnectionError):
            U.download_update(self._info(url=local), tmp_path)
        assert calls == [local]

    def test_real_download_function_through_mirror_uses_probe_and_single_or_parallel(self, tmp_path, monkeypatch):
        """不 mock _download_with_acceleration：让真实下载代码（probe→单连接/并行→校验）走本地假镜像。"""
        # 用一个本地 HTTP 服务作为「镜像」：它会先要求请求的路径是 /https://github.com/...，直接地址 127.0.0.1 不是官方地址
        # 因此这里直接把 asset_url 换成镜像 URL（等价于 download_update 里 replace 后的 attempt）走真实下载路径。
        import http.server
        import threading

        payload = b"MZ" + b"x" * (2 * 1024 * 1024)
        import hashlib

        sha = hashlib.sha256(payload).hexdigest()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                rng = self.headers.get("Range")
                if rng:
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes 0-0/{len(payload)}")
                    self.send_header("Content-Length", "1")
                    self.end_headers()
                    self.wfile.write(payload[:1])
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

            def do_HEAD(self):  # noqa: N802
                self.send_response(405)
                self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            info = U.UpdateInfo(version="1.4.2-r99", notes="", page_url="", asset_name="app.exe", asset_url=f"http://127.0.0.1:{srv.server_address[1]}/app.exe", asset_size=len(payload), sha256=sha)
            monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 512 * 1024)
            monkeypatch.setattr(U, "DOWNLOAD_CONNECTIONS", 2)
            dest = U.download_update(info, tmp_path)
            assert dest.read_bytes() == payload
        finally:
            srv.shutdown()
            srv.server_close()


# ============================================================================ gh CLI 匿名下载
class _Resp:
    def __init__(self, status=200, payload=b"", json_obj=None, exc_on_iter=None):
        self.status_code = status
        self._payload = payload
        self._json = json_obj
        self.closed = False
        self._exc_on_iter = exc_on_iter

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json

    def iter_content(self, chunk_size=64 * 1024):
        if self._exc_on_iter:
            raise self._exc_on_iter
        for i in range(0, len(self._payload), chunk_size):
            yield self._payload[i:i + chunk_size]

    def close(self):
        self.closed = True


class _FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        return self.handler(url, kw)

    def close(self):
        pass


class TestGhCliViaMirrors:
    def test_fetch_release_direct_connection_error_falls_back_to_mirror(self):
        from videocaptioner.core import feedback as fb

        api_data = {"tag_name": "v9.9.9", "assets": [{"name": "gh_9.9.9_windows_amd64.zip", "browser_download_url": "https://github.com/cli/cli/releases/download/v9.9.9/gh_9.9.9_windows_amd64.zip", "size": 1234, "digest": "sha256:" + "a" * 64}]}

        def handler(url, kw):
            if url == "https://api.github.com/repos/cli/cli/releases/latest":
                raise ConnectionError("TLS blocked")
            if url == "https://gh-proxy.com/https://api.github.com/repos/cli/cli/releases/latest":
                return _Resp(200, json_obj=api_data)
            raise AssertionError("unexpected " + url)

        sess = _FakeSession(handler)
        rel = fb.fetch_gh_release(session=sess)
        assert rel.version == "9.9.9" and rel.asset_name == "gh_9.9.9_windows_amd64.zip"
        assert rel.sha256 == "a" * 64 and rel.size == 1234
        assert rel.asset_url == "https://github.com/cli/cli/releases/download/v9.9.9/gh_9.9.9_windows_amd64.zip"
        assert [c[0] for c in sess.calls] == ["https://api.github.com/repos/cli/cli/releases/latest", "https://gh-proxy.com/https://api.github.com/repos/cli/cli/releases/latest"]

    def test_fetch_release_http_503_then_mirror(self):
        from videocaptioner.core import feedback as fb

        api_data = {"tag_name": "v9.9.9", "assets": [{"name": "gh_9.9.9_windows_amd64.zip", "browser_download_url": "https://github.com/cli/cli/releases/download/v9.9.9/gh_9.9.9_windows_amd64.zip", "size": 1}]}

        def handler(url, kw):
            if url.startswith("https://api.github.com/"):
                return _Resp(503)
            if url.startswith("https://gh-proxy.com/"):
                return _Resp(200, json_obj=api_data)
            raise AssertionError("unexpected " + url)

        rel = fb.fetch_gh_release(session=_FakeSession(handler))
        assert rel.version == "9.9.9" and rel.sha256 == ""

    def test_fetch_release_all_fail_mentions_mirror_attempts(self, monkeypatch):
        from videocaptioner.core import feedback as fb

        def handler(url, kw):
            return _Resp(503)

        with pytest.raises(RuntimeError) as ei:
            fb.fetch_gh_release(session=_FakeSession(handler))
        msg = str(ei.value)
        assert "HTTP 503" in msg and "gh-proxy.com" in msg and "gh-proxy.org" in msg

    def test_fetch_release_local_fake_server_never_uses_mirrors(self, monkeypatch):
        from videocaptioner.core import feedback as fb

        monkeypatch.setattr(fb, "GITHUB_API", "http://127.0.0.1:9")
        sess = _FakeSession(lambda url, kw: _Resp(404))
        with pytest.raises(RuntimeError) as ei:
            fb.fetch_gh_release(session=sess)
        assert "HTTP 404" in str(ei.value) and len(sess.calls) == 1

    def test_download_and_install_gh_uses_mirror_when_direct_blocked(self, monkeypatch, isolated_config):
        import hashlib

        from tests.test_r29_feedback import _make_gh_zip
        from videocaptioner.core import feedback as fb

        z = _make_gh_zip()
        sha = hashlib.sha256(z).hexdigest()
        direct_api = "https://api.github.com/repos/cli/cli/releases/latest"
        official = "https://github.com/cli/cli/releases/download/v9.9.9/gh_9.9.9_windows_amd64.zip"
        asset = {"name": "gh_9.9.9_windows_amd64.zip", "browser_download_url": official, "size": len(z), "digest": "sha256:" + sha}
        api_data = {"tag_name": "v9.9.9", "assets": [asset]}

        def handler(url, kw):
            if url == direct_api:
                raise ConnectionError("direct api blocked")
            if url == "https://gh-proxy.com/" + direct_api:
                return _Resp(200, json_obj=api_data)
            if url == official:
                raise ConnectionError("direct asset blocked")
            if url == "https://gh-proxy.com/" + official:
                return _Resp(200, payload=z)
            raise AssertionError("unexpected " + url)

        sess = _FakeSession(handler)
        seen = []
        path = fb.download_and_install_gh(session=sess, progress=seen.append)
        assert Path(path).read_bytes() == b"fake gh binary"
        urls = [c[0] for c in sess.calls]
        assert urls == [direct_api, "https://gh-proxy.com/" + direct_api, official, "https://gh-proxy.com/" + official]
        assert any("公共镜像通道" in m for m in seen) and any("就绪" in m for m in seen)

    def test_download_and_install_gh_reports_all_channels_when_everything_fails(self, monkeypatch, isolated_config):
        import hashlib

        from tests.test_r29_feedback import _make_gh_zip
        from videocaptioner.core import feedback as fb

        z = _make_gh_zip()
        sha = hashlib.sha256(z).hexdigest()
        direct_api = "https://api.github.com/repos/cli/cli/releases/latest"
        official = "https://github.com/cli/cli/releases/download/v9.9.9/gh_9.9.9_windows_amd64.zip"
        api_data = {"tag_name": "v9.9.9", "assets": [{"name": "gh_9.9.9_windows_amd64.zip", "browser_download_url": official, "size": len(z), "digest": "sha256:" + sha}]}

        def handler(url, kw):
            if url == direct_api or url == "https://gh-proxy.com/" + direct_api:
                return _Resp(200, json_obj=api_data)
            return _Resp(503)  # every download channel fails

        sess = _FakeSession(handler)
        with pytest.raises(RuntimeError) as ei:
            fb.download_and_install_gh(session=sess)
        msg = str(ei.value)
        assert "HTTP 503" in msg and "gh-proxy.com" in msg and "ghproxy.net" in msg
        assert not fb.our_gh_path().exists()

    def test_network_error_message_mentions_mirror_limits(self):
        from videocaptioner.core import feedback as fb

        msg = fb.explain_gh_error('Post "https://api.github.com/graphql": dial tcp: lookup api.github.com: no such host')
        assert "网络不通" in msg and "镜像只用于检查更新和下载" in msg and "VPN" in msg

