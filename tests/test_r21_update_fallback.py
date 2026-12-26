"""r21：检查更新的备用通道（GitHub API 被限流/故障时改走 Releases 网页）。

背景：fetch_latest_update 只请求 api.github.com …/releases/latest。未登录的 API 配额是每 IP 每小时 60 次，
共享出口 IP 上经常提前用尽，返回 403 "API rate limit exceeded"，用户点「检查更新」只会得到失败提示。

r21 的回退规则：
  * API 成功 → 完全沿用原有逻辑（本文件的备用通道不被调用）；
  * API 返回 403/429/5xx、URLError、超时、非 JSON → 自动调用 ``_fetch_release_via_web``：
      - ``releases/latest`` 302 → /releases/tag/<tag> 取最新正式 tag（失败时退回 atom 第一条）；
      - ``releases.atom`` 取更新说明（HTML→纯文本）与发布时间；
      - ``releases/expanded_assets/<tag>`` 取资产名、下载直链、大小、sha256 digest；
  * 之后的版本比较、pick_asset、sha256 解析与 API 通道共用同一套代码；
  * 两条通道都失败才返回失败提示（包含两个原因）。
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from videocaptioner.core.update import updater as U

EXE_SHA = "758d0de9ea51aa840a03e6f8c16ae0aef1fad104a88c1ef710367d413235b1c8"
ZIP_SHA = "d820d2e76d73e9baee541601c10e43ff2eae9216cdb32766d21057ffbac7b18d"


class _Resp:
    """最小化的 urlopen 返回值：read()/geturl()/headers/上下文管理。"""

    def __init__(self, payload, final_url=None, status=200):
        self._bio = io.BytesIO(payload if isinstance(payload, bytes) else payload.encode("utf-8"))
        self.headers = {"Content-Length": str(len(payload))}
        self._final_url = final_url
        self.status = status

    def read(self, n=-1):
        return self._bio.read(n)

    def geturl(self):
        return self._final_url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _atom(entries):
    parts = ['<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom">']
    for e in entries:
        parts.append(
            "<entry><id>tag:github.com,2008:Repository/1/{tag}</id>"
            "<updated>{updated}</updated>"
            '<link rel="alternate" type="text/html" href="https://github.com/killServer0/VideoCaptioner/releases/tag/{tag}"/>'
            "<title>{title}</title>"
            '<content type="html">{body}</content></entry>'.format(**e)
        )
    parts.append("</feed>")
    return "".join(parts)


def _expanded(rows):
    out = ['<div data-view-component="true" class="Box Box--condensed"><ul data-view-component="true">']
    for r in rows:
        out.append(
            '<li data-view-component="true" class="Box-row d-flex flex-column flex-md-row">'
            '<div class="d-flex"><span class="d-flex"><svg><path d="M0"></path></svg>'
            '<a href="{href}" rel="nofollow" data-turbo="false" class="wb-break-all">'
            '<span class="text-bold">{name}</span></a></span></div>'
            '<div class="d-flex flex-auto"><div><span class="Truncate-text">{digest}</span></div>'
            '<span>{size}</span><relative-time datetime="{when}">2026-12-26T08:00:00Z</relative-time></div></li>'.format(**r)
        )
    out.append(
        '<li data-view-component="true" class="Box-row"><div><a href="/killServer0/VideoCaptioner/archive/refs/tags/v1.4.2-r21.zip">'
        '<span class="text-bold">Source code</span> (zip)</a></div></li>'
    )
    out.append("</ul></div>")
    return "".join(out)


DEFAULT_ROWS = [
    {
        "href": "/killServer0/VideoCaptioner/releases/download/v1.4.2-r21/VideoCaptioner-1.4.2-r21-windows-x64.zip",
        "name": "VideoCaptioner-1.4.2-r21-windows-x64.zip",
        "digest": "sha256:d820d2e76d73e9baee541601c10e43ff2eae9216cdb32766d21057ffbac7b18d",
        "size": "276 MB",
        "when": "2026-12-26T08:00:00Z",
    },
    {
        "href": "/killServer0/VideoCaptioner/releases/download/v1.4.2-r21/VideoCaptioner-Setup-win64-1.4.2-r21.exe",
        "name": "VideoCaptioner-Setup-win64-1.4.2-r21.exe",
        "digest": "sha256:758d0de9ea51aa840a03e6f8c16ae0aef1fad104a88c1ef710367d413235b1c8",
        "size": "202 MB",
        "when": "2026-12-26T08:00:00Z",
    },
]

DEFAULT_ENTRIES = [
    {
        "tag": "v1.4.2-r21",
        "updated": "2026-12-26T08:01:00Z",
        "title": "VideoCaptioner 1.4.2-r21",
        "body": "&lt;h2&gt;检查更新备用通道&lt;/h2&gt;&lt;ul&gt;&lt;li&gt;API 限流时改走网页&lt;/li&gt;&lt;/ul&gt;"
        "&lt;p&gt;资产 &lt;code&gt;sha256: " + EXE_SHA + "&lt;/code&gt;&lt;/p&gt;",
    },
    {
        "tag": "v1.4.2-r20",
        "updated": "2026-12-25T08:00:00Z",
        "title": "VideoCaptioner 1.4.2-r20",
        "body": "old",
    },
]


def _install_web(monkeypatch, *, entries=None, rows=None, tag="v1.4.2-r21", atom_error=None, assets_error=None):
    """把 U.urlopen 换成只认识 GitHub 网页的假实现；对 API 地址直接判失败（若被调用即测试失败）。"""
    entries = DEFAULT_ENTRIES if entries is None else entries
    rows = DEFAULT_ROWS if rows is None else rows
    calls = []

    def fake_urlopen(req, timeout=10):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(url)
        if "api.github.com" in url:
            raise AssertionError("备用通道生效时不应再调用 API：" + url)
        if url.endswith("/releases.atom"):
            if atom_error:
                raise atom_error
            return _Resp(_atom(entries))
        if "/releases/expanded_assets/" in url:
            if assets_error:
                raise assets_error
            return _Resp(_expanded(rows))
        if url.endswith("/releases/latest"):
            if tag is None:
                raise urllib.error.URLError("latest page down")
            return _Resp("", final_url=f"https://github.com/killServer0/VideoCaptioner/releases/tag/{tag}")
        raise AssertionError("unexpected url: " + url)

    monkeypatch.setattr(U, "urlopen", fake_urlopen, raising=False)
    return calls


def _api_rate_limited():
    return urllib.error.HTTPError(U.RELEASES_API, 403, "rate limit exceeded", {}, io.BytesIO(b'{"message":"API rate limit exceeded"}'))


# ---------------------------------------------------------------- fallback triggers


class TestFallbackOnApiFailure:
    @pytest.mark.parametrize("maker", [_api_rate_limited, lambda: urllib.error.HTTPError(U.RELEASES_API, 429, "too many", {}, io.BytesIO(b"")), lambda: urllib.error.HTTPError(U.RELEASES_API, 502, "bad gateway", {}, io.BytesIO(b"")), lambda: urllib.error.URLError("dns down"), lambda: TimeoutError("timed out"), lambda: ValueError("not json")])
    def test_api_errors_fall_back_to_web_and_still_find_update(self, monkeypatch, maker):
        calls = _install_web(monkeypatch)

        def fake_api(url, timeout):
            if "api.github.com" in url:
                raise maker()
            return _orig(url, timeout)

        _orig = U._http_get_json
        monkeypatch.setattr(U, "_http_get_json", fake_api)
        info, msg = U.fetch_latest_update("1.4.2-r20")
        assert info is not None and msg == ""
        assert info.version == "1.4.2-r21"
        assert info.asset_name == "VideoCaptioner-Setup-win64-1.4.2-r21.exe"
        assert info.asset_url == "https://github.com/killServer0/VideoCaptioner/releases/download/v1.4.2-r21/VideoCaptioner-Setup-win64-1.4.2-r21.exe"
        assert info.sha256 == EXE_SHA  # 来自 releases.atom 正文里的 sha256:（与 API 通道同一解析规则）
        assert info.asset_size == 202 * 1024 * 1024  # 网页只给近似大小（"202 MB"），仅作进度兜底
        assert any("releases.atom" in c for c in calls) and any("expanded_assets" in c for c in calls)

    def test_api_success_does_not_touch_web(self, monkeypatch):
        def boom(url, timeout):
            raise AssertionError("API 成功时不应访问备用通道：" + url)

        payload = json.dumps({"tag_name": "v1.4.2-r21", "body": "notes", "html_url": "https://x", "assets": [{"name": "VideoCaptioner-Setup-win64-1.4.2-r21.exe", "browser_download_url": "https://x/a.exe", "size": 5, "digest": "sha256:" + EXE_SHA}]}).encode()
        monkeypatch.setattr(U, "urlopen", lambda req, timeout=10: _Resp(payload), raising=False)
        monkeypatch.setattr(U, "_fetch_release_via_web", boom)
        info, msg = U.fetch_latest_update("1.4.2-r20")
        assert info is not None and info.sha256 == EXE_SHA and info.asset_size == 5 and msg == ""

    def test_up_to_date_via_web(self, monkeypatch):
        _install_web(monkeypatch, tag="v1.4.2-r21")
        info, msg = U.fetch_latest_update("1.4.2-r21")
        assert info is None and "已是最新版本（1.4.2-r21）" in msg

    def test_older_than_web_latest(self, monkeypatch):
        _install_web(monkeypatch, tag="v1.4.2-r21")
        assert U.fetch_latest_update("1.4.2-r20")[0].version == "1.4.2-r21"
        assert U.fetch_latest_update("1.4.2-r19")[0] is not None  # r19 也能看到 r21

    def test_tag_from_atom_when_latest_page_fails(self, monkeypatch):
        _install_web(monkeypatch, tag=None)
        info, msg = U.fetch_latest_update("1.4.2-r20")
        assert info is not None and info.version == "1.4.2-r21" and msg == ""

    def test_notes_are_plain_text(self, monkeypatch):
        _install_web(monkeypatch)
        info, _ = U.fetch_latest_update("1.4.2-r20")
        assert "<h2>" not in info.notes and "<li>" not in info.notes
        assert "检查更新备用通道" in info.notes and "API 限流时改走网页" in info.notes
        assert "sha256: " + EXE_SHA in info.notes

    def test_both_channels_down_reports_both(self, monkeypatch):
        def fake_api(url, timeout):
            raise _api_rate_limited()

        monkeypatch.setattr(U, "_http_get_json", fake_api)
        monkeypatch.setattr(U, "urlopen", lambda req, timeout=10: (_ for _ in ()).throw(urllib.error.URLError("offline")), raising=False)
        info, msg = U.fetch_latest_update("1.4.2-r20")
        assert info is None and "403" in msg and "备用通道也不可用" in msg

    def test_web_without_assets_reports_no_package(self, monkeypatch):
        _install_web(monkeypatch, rows=[])
        info, msg = U.fetch_latest_update("1.4.2-r20")
        assert info is None and "没有可用的 Windows 安装包" in msg and "1.4.2-r21" in msg

    def test_web_only_portable_zip_is_picked(self, monkeypatch):
        _install_web(monkeypatch, rows=[DEFAULT_ROWS[0]])
        info, msg = U.fetch_latest_update("1.4.2-r20")
        assert info is not None and info.asset_name.endswith("windows-x64.zip") and msg == ""
        assert info.sha256 == EXE_SHA  # 正文 sha 优先于 asset digest（r19 规则不变）


# ---------------------------------------------------------------- parsers


class TestParsers:
    def test_parse_human_size(self):
        assert U._parse_human_size("202 MB") == 202 * 1024 * 1024
        assert U._parse_human_size("1.5 GB") == int(1.5 * 1024**3)
        assert U._parse_human_size("512 KB") == 512 * 1024
        assert U._parse_human_size("n/a") == 0 and U._parse_human_size("") == 0 and U._parse_human_size(None) == 0

    def test_parse_atom_entries(self):
        entries = U._parse_atom_entries(_atom(DEFAULT_ENTRIES))
        assert [e["tag"] for e in entries] == ["v1.4.2-r21", "v1.4.2-r20"]
        assert entries[0]["url"] == "https://github.com/killServer0/VideoCaptioner/releases/tag/v1.4.2-r21"
        assert entries[0]["published"] == "2026-12-26T08:01:00Z"
        assert "<" not in entries[0]["notes"] and "检查更新备用通道" in entries[0]["notes"]
        assert U._parse_atom_entries("") == [] and U._parse_atom_entries("garbage") == []

    def test_parse_expanded_assets(self):
        assets = U._parse_expanded_assets_html(_expanded(DEFAULT_ROWS))
        assert [a["name"] for a in assets] == ["VideoCaptioner-1.4.2-r21-windows-x64.zip", "VideoCaptioner-Setup-win64-1.4.2-r21.exe"]
        setup = assets[1]
        assert setup["digest"] == "sha256:" + EXE_SHA
        assert setup["browser_download_url"].startswith("https://github.com/killServer0/VideoCaptioner/releases/download/v1.4.2-r21/")
        assert setup["size"] == 202 * 1024 * 1024
        # Source code 行不是资产
        assert all("archive/refs" not in a["browser_download_url"] for a in assets)

    def test_parse_expanded_assets_ignores_foreign_links_and_missing_digest(self):
        rows = [
            {"href": "https://evil.example/killServer0/VideoCaptioner/releases/download/v1/VideoCaptioner-Setup-win64-1.exe", "name": "VideoCaptioner-Setup-win64-1.exe", "digest": "sha256:" + EXE_SHA, "size": "200 MB", "when": "x"},
            {"href": "/killServer0/VideoCaptioner/releases/download/v1.4.2-r21/VideoCaptioner-Setup-win64-1.4.2-r21.exe", "name": "VideoCaptioner-Setup-win64-1.4.2-r21.exe", "digest": "", "size": "200 MB", "when": "x"},
        ]
        assets = U._parse_expanded_assets_html(_expanded(rows))
        assert len(assets) == 1 and assets[0]["digest"] == ""

    def test_html_to_text(self):
        html = "<h2>标题</h2><ul><li>一</li><li>二 &amp; 三</li></ul><script>bad()</script><pre><code>a &lt; b</code></pre>"
        text = U._html_to_text(html)
        assert "标题" in text and "• 一" in text and "二 & 三" in text and "bad()" not in text and "a < b" in text
        assert U._html_to_text("") == ""

    def test_real_github_shape_notes_have_no_tag_noise(self, monkeypatch):
        """用真实 expanded_assets 结构（r20 线上抓到的片段样式）验证解析：带 svg、clipboard、相对时间。"""
        page = (
            '<li class="Box-row d-flex"><div><span><svg viewBox="0 0 16 16"><path d="M8 0"></path></svg>'
            '<a href="/killServer0/VideoCaptioner/releases/download/v1.4.2-r21/VideoCaptioner-Setup-win64-1.4.2-r21.exe" rel="nofollow">'
            '<span class="text-bold">VideoCaptioner-Setup-win64-1.4.2-r21.exe</span></a></span></div>'
            '<div><span><span class="Truncate-text">sha256:' + EXE_SHA + '</span></span>'
            '<clipboard-copy value="sha256:' + EXE_SHA + '"></clipboard-copy><span>202 MB</span>'
            '<relative-time datetime="2026-12-26T08:00:00Z">x</relative-time></div></li>'
        )
        assets = U._parse_expanded_assets_html(page)
        assert assets and assets[0]["digest"] == "sha256:" + EXE_SHA and assets[0]["size"] == 202 * 1024 * 1024

    def test_download_accepts_web_asset_url_with_sha(self, tmp_path, monkeypatch):
        """备用通道给出的 github.com/releases/download 直链 + digest 与 API 通道一样能下载并校验。"""
        data = b"MZ" + b"\0" * (1024 * 1024 + 5)
        import hashlib

        sha = hashlib.sha256(data).hexdigest()
        _install_web(monkeypatch, rows=[{"href": "/killServer0/VideoCaptioner/releases/download/v1.4.2-r21/VideoCaptioner-Setup-win64-1.4.2-r21.exe", "name": "VideoCaptioner-Setup-win64-1.4.2-r21.exe", "digest": "sha256:" + sha, "size": "202 MB", "when": "x"}], entries=[{"tag": "v1.4.2-r21", "updated": "x", "title": "t", "body": "no checksum in notes"}])
        # fetch 走网页；下载直链也由同一个假 urlopen 提供
        orig = U.urlopen

        def fake(req, timeout=10):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "/releases/download/" in url:
                return _Resp(data)
            return orig(req, timeout)

        monkeypatch.setattr(U, "urlopen", fake, raising=False)
        monkeypatch.setattr(U, "_http_get_json", lambda url, timeout: (_ for _ in ()).throw(_api_rate_limited()))
        info, msg = U.fetch_latest_update("1.4.2-r20")
        assert info is not None and info.sha256 == sha
        got = U.download_update(info, tmp_path)
        assert got.name == info.asset_name and got.stat().st_size == len(data)
