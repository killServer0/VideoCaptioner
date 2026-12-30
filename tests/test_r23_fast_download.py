"""r23：更新下载加速 / 抗抖动（真实本地 HTTP 服务器，不 mock urllib）。

覆盖 updater.download_update 的 r23 行为：
* 支持 Range 的服务器：>= DOWNLOAD_MIN_PARALLEL_BYTES 的文件用多连接分片下载（每个请求都是 206 + Range），
  下载结果逐字节正确、sha256 校验通过、进度最终 100、下载期间 is_downloading_update() 为真；
* 某个分片连接中途被服务器掐断（只发了一半就关连接）：只重连该分片并从已写入偏移续传（第二次请求的
  Range 起点 = 断点），其余分片不受影响，最终文件完整；
* 服务器不支持 Range（忽略 Range 头返回 200 整个文件）：自动退回单连接下载，结果正确；
* 分片一直失败（超过重试次数）：ConnectionError，目标路径没有半成品（改名为 .part 保留）；
* 并行下载完成后 sha256 不符：ValueError(...校验失败)，不留下目标文件；
* 服务器在下载过程中换了 ETag（文件被替换）：ValueError，不会把两份拼在一起当成功。

用 monkeypatch 调小分片/连接数/重试退避，让测试跑得快。
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from videocaptioner.core.update import updater as U  # noqa: E402


class _AssetServer:
    """线程化的本地 HTTP 服务器：按配置返回 Range/整文件、可注入中途断线/换 ETag/永远失败。"""

    def __init__(self, data: bytes, *, mode: str = "range"):
        self.data = bytes(data)
        self.mode = mode  # "range" | "ignore_range" | "cut_first" | "always_fail" | "etag_change"
        self.requests: list[tuple[str, str]] = []  # (method, Range header)
        self.lock = threading.Lock()
        self.cut_done = False
        self.cut_range: tuple[int, int, int] | None = None
        self.etag = '"v1"'
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # 安静
                pass

            def do_GET(self):  # noqa: N802
                rng = self.headers.get("Range") or ""
                with outer.lock:
                    outer.requests.append(("GET", rng))
                    data = outer.data
                    mode = outer.mode
                if mode == "always_fail":
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                etag = outer.etag
                total = len(data)
                start, end = 0, total - 1
                partial = False
                if mode != "ignore_range" and rng.startswith("bytes="):
                    spec = rng[6:].split(",")[0]
                    a, b = spec.split("-")
                    start = int(a) if a else 0
                    end = int(b) if b else total - 1
                    end = min(end, total - 1)
                    partial = True
                if mode == "etag_change":
                    # r32：第一个真实分片请求（长度 > 1 字节的 Range；此前可能有 bytes=0-0 探测，4 个分片请求
                    # 并发到达的先后也不定）返回 v1，之后（含续传）一律 v2。旧实现只有 1 次 bytes=0-0 探测，
                    # 所以 len(requests) > 2 能触发；新实现探测可能多一次，会在第 2 个请求就换 → 改按是否分片判断。
                    is_segment = partial and (end - start + 1) > 1
                    with outer.lock:
                        if is_segment and not outer.cut_done:
                            outer.cut_done = True
                            etag = '"v1"'
                        else:
                            etag = '"v2"'
                if partial:
                    body = data[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                else:
                    body = data
                    self.send_response(200)
                self.send_header("Accept-Ranges", "bytes" if mode != "ignore_range" else "none")
                self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if mode == "cut_first" and partial and not outer.cut_done and len(body) > 4:
                    # 只有第一条「大于 1 字节」的分片请求会被截断：发一半就关连接
                    with outer.lock:
                        outer.cut_done = True
                        outer.cut_range = (start, end, len(body) // 2)
                    self.wfile.write(body[: len(body) // 2])
                    self.wfile.flush()
                    try:
                        self.connection.shutdown(2)
                    except Exception:
                        pass
                    self.close_connection = True
                    return
                try:
                    self.wfile.write(body)
                except Exception:
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/asset.bin"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        return False


@pytest.fixture
def small_download(monkeypatch):
    """把分片/阈值/退避调小，让测试在 ~1MB 文件上也能走并行路径且跑得快。"""
    monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 64 * 1024)
    monkeypatch.setattr(U, "DOWNLOAD_CONNECTIONS", 4)
    monkeypatch.setattr(U, "DOWNLOAD_MIN_PARALLEL_BYTES", 64 * 1024)
    monkeypatch.setattr(U, "MIN_ASSET_BYTES", 64 * 1024)
    monkeypatch.setattr(U, "DOWNLOAD_RETRY_BACKOFF", 0.02)
    monkeypatch.setattr(U, "DOWNLOAD_READ_TIMEOUT", 5.0)


def _payload(n: int) -> bytes:
    # 非平凡数据（随机），避免压缩/巧合让内容校验失效
    return os.urandom(n)


def _info(url: str, data: bytes, sha: str | None = None, name: str = "VideoCaptioner-Setup-r23.exe") -> U.UpdateInfo:
    return U.UpdateInfo(
        version="1.4.2-r23",
        notes="",
        page_url="https://example/releases",
        asset_name=name,
        asset_url=url,
        asset_size=len(data),
        sha256=sha if sha is not None else hashlib.sha256(data).hexdigest(),
    )


class TestParallelDownload:
    def test_parallel_download_produces_exact_file(self, tmp_path, small_download):
        data = _payload(1024 * 1024 + 777)
        seen = []
        with _AssetServer(data, mode="range") as srv:
            out = U.download_update(_info(srv.url, data), tmp_path, progress=lambda p, m: seen.append((p, m)))
        ranges = [r for (_, r) in srv.requests if r.startswith("bytes=")]
        assert out == tmp_path / "VideoCaptioner-Setup-r23.exe"
        assert out.read_bytes() == data
        assert U.sha256_of_file(out) == hashlib.sha256(data).hexdigest()
        # 探测 1 次（bytes=0-0）+ 4 个分片，每个分片都是 206 Range 请求，互不重叠
        assert ranges[0] == "bytes=0-0"
        seg = [r for r in ranges[1:]]
        assert len(seg) >= 4
        spans = set()
        for r in seg:
            a, b = r[6:].split("-")
            spans.add((int(a), int(b)))
        spans = sorted(spans)  # 4 个线程并发，请求到达顺序不固定
        assert spans[0][0] == 0 and spans[-1][1] == len(data) - 1
        for (a1, b1), (a2, b2) in zip(spans, spans[1:], strict=False):
            assert a2 == b1 + 1  # 分片首尾相接，无空洞/重叠
        # 进度：单调不减，最后是 100；中间消息说明是多连接
        percents = [p for p, _ in seen]
        assert percents == sorted(percents) and percents[-1] == 100
        assert any("并行" in m for _, m in seen)
        # 下载完成后计数复位
        assert U.is_downloading_update() is False
        # 没有残留的 .dlpart / .part 文件
        leftovers = [p.name for p in tmp_path.iterdir() if p.name != out.name]
        assert leftovers == [], leftovers

    def test_downloading_flag_true_during_transfer(self, tmp_path, small_download):
        data = _payload(256 * 1024)
        flags = []
        with _AssetServer(data, mode="range") as srv:

            def progress(p, m):
                flags.append(U.is_downloading_update())

            U.download_update(_info(srv.url, data), tmp_path, progress=progress)
        assert flags and all(flags)  # 进度回调期间一直标记为「正在下载」
        assert U.is_downloading_update() is False

    def test_cut_connection_resumes_from_written_offset(self, tmp_path, small_download):
        """某个分片被服务器拦腰截断：客户端从已写入的字节处续传（第二次请求 Range 起点 > 被截断分片起点）。

        4 条连接并发，谁先到服务器是不确定的（被截断的可能是任意一片），所以用服务器记录的 cut_range 来判断。
        """
        data = _payload(512 * 1024 + 123)
        with _AssetServer(data, mode="cut_first") as srv:
            out = U.download_update(_info(srv.url, data), tmp_path)
            reqs = [r for (_, r) in srv.requests if r.startswith("bytes=")]
            cut_range = srv.cut_range
        assert out.read_bytes() == data
        assert U.sha256_of_file(out) == hashlib.sha256(data).hexdigest()
        assert cut_range is not None, "服务器应真的截断过一个分片"
        a0, b0, sent = cut_range
        # 续传请求：同一分片终点、起点 = 起点 + 已成功发出的字节数（或至少 > 起点且 <= 终点）
        same_tail = [r for r in reqs if r != "bytes=0-0" and r.endswith(f"-{b0}")]
        assert len(same_tail) >= 2, (cut_range, reqs)  # 首次 + 至少一次续传
        resumes = sorted(int(r[6:].split("-")[0]) for r in same_tail if int(r[6:].split("-")[0]) > a0)
        assert resumes, (cut_range, reqs)
        assert resumes[0] == a0 + sent  # 精确从已写入位置续传（不多不少）
        # 续传请求数不会超过「每个分片 1 次 + 1 次重试」的量级
        assert len(reqs) <= 1 + 8 + 2

    def test_server_without_range_falls_back_to_single_stream(self, tmp_path, small_download):
        data = _payload(300 * 1024 + 5)
        with _AssetServer(data, mode="ignore_range") as srv:
            out = U.download_update(_info(srv.url, data), tmp_path)
            reqs = list(srv.requests)
        assert out.read_bytes() == data
        # 探测请求得到 200 → 退回单连接：只有一个真正取整文件的请求没有 Range 头（探测那个带 Range: bytes=0-0）
        non_range = [r for (_, r) in reqs if not r]
        assert len(non_range) == 1, reqs

    def test_persistent_failure_raises_and_leaves_no_target(self, tmp_path, small_download):
        data = _payload(200 * 1024)
        with _AssetServer(data, mode="always_fail") as srv:
            with pytest.raises(Exception):
                U.download_update(_info(srv.url, data), tmp_path)
        assert not (tmp_path / "VideoCaptioner-Setup-r23.exe").exists()
        assert U.is_downloading_update() is False

    def test_sha_mismatch_after_parallel_is_rejected(self, tmp_path, small_download):
        data = _payload(128 * 1024)
        with _AssetServer(data, mode="range") as srv:
            with pytest.raises(ValueError, match="校验失败"):
                U.download_update(_info(srv.url, data, sha="0" * 64), tmp_path)
        assert not (tmp_path / "VideoCaptioner-Setup-r23.exe").exists()
        parts = [p.name for p in tmp_path.iterdir() if p.name.endswith(".part")]
        assert parts, "应保留 .part 半成品（不永久删除）"

    def test_only_partial_with_unit_settings_single_connection(self, tmp_path, small_download, monkeypatch):
        """分片大小设为大于文件：只有一个分片（1 个连接），仍走 Range 路径且结果正确。"""
        monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 10 * 1024 * 1024)
        data = _payload(200 * 1024)
        with _AssetServer(data, mode="range") as srv:
            out = U.download_update(_info(srv.url, data), tmp_path)
            seg = [r for (_, r) in srv.requests if r.startswith("bytes=") and r != "bytes=0-0"]
        assert out.read_bytes() == data
        assert seg == [f"bytes=0-{len(data) - 1}"]

    def test_probe_returns_none_on_unreachable(self, monkeypatch):
        # 探测阶段地址不可用 → 返回 None（随后走单连接，由单连接报错）而不是抛异常打断
        assert U._probe_range("http://127.0.0.1:9/does-not-exist.bin", timeout=0.3) is None

    def test_etag_change_during_download_is_rejected(self, tmp_path, small_download):
        data = _payload(1024 * 1024)
        with _AssetServer(data, mode="etag_change") as srv:
            with pytest.raises(Exception):
                U.download_update(_info(srv.url, data), tmp_path)
        assert not (tmp_path / "VideoCaptioner-Setup-r23.exe").exists()

    def test_cancel_midway_parallel_stops_and_keeps_no_target(self, tmp_path, small_download, monkeypatch):
        """并行下载途中用户点「取消下载」：各连接及时停下，抛 RuntimeError(已取消)，目标文件不出现。"""
        monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 16 * 1024)
        data = _payload(1024 * 1024 + 99)
        flag = {"cancel": False}

        def progress(p, m):
            if p >= 20:
                flag["cancel"] = True

        with _AssetServer(data, mode="range") as srv:
            t0 = time.time()
            with pytest.raises(RuntimeError, match="已取消"):
                U.download_update(_info(srv.url, data), tmp_path, progress=progress, cancel=lambda: flag["cancel"])
            assert time.time() - t0 < 8.0
        assert not (tmp_path / "VideoCaptioner-Setup-r23.exe").exists()
        assert U.is_downloading_update() is False

    def test_progress_message_reports_speed_and_connections(self, tmp_path, small_download):
        data = _payload(512 * 1024)
        msgs = []
        with _AssetServer(data, mode="range") as srv:
            U.download_update(_info(srv.url, data), tmp_path, progress=lambda p, m: msgs.append(m))
        assert any("MB/s" in m and "个连接并行" in m for m in msgs), msgs
        assert msgs[-1].startswith("下载完成")


class TestRealAssetRange:
    """对真实 GitHub Release 资产直链做一次轻量探测（网络不可用则跳过）：确认 Range/ETag 约定没变。"""

    def test_release_asset_supports_range(self):
        if os.environ.get("VC_SKIP_NETWORK_TESTS"):
            pytest.skip("网络测试已禁用")
        try:
            import urllib.request

            req = urllib.request.Request(
                "https://github.com/killServer0/VideoCaptioner/releases/download/v1.4.2-r22/VideoCaptioner-Setup-win64-1.4.2-r22.exe",
                headers={"User-Agent": "VideoCaptioner-Updater", "Range": "bytes=0-0"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                assert resp.status == 206
                cr = resp.headers.get("Content-Range", "")
                assert cr.startswith("bytes 0-0/") and int(cr.split("/")[-1]) > 100 * 1024 * 1024
        except OSError as e:  # 无网络环境跳过
            pytest.skip(f"网络不可用：{e}")
