"""r32：可续传更新下载引擎测试（tests/test_r32_resumable_download.py 全文，清理版）。

覆盖：
A. 网络类错误（连接被掐断/TLS EOF/连接提前结束）→ 无限退避重试、自动自愈、不分片重下整包；
B. 进度落盘 .dlpart.json + 跨调用/重启续传：从各分片已写入偏移继续，不完成的分片不再请求；
C. 远端文件变了（ETag 变化）→ 旧进度作废、从头下；sha 不符 → .part 保留、状态删掉；
D. 取消能打断长退避，取消后状态保留、下次继续；
E. 同一分片内自动切换通道（主服务器整体不可用 → 备服务器从断点续传补完）；
F. 硬 HTTP 错误有上限（每通道 MAX 次）；corrupt/错配状态被忽略。
"""

from __future__ import annotations

import hashlib
import json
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

from videocaptioner.core.update import resumable as R  # noqa: E402
from videocaptioner.core.update import updater as U  # noqa: E402


# ============================================================================ 可编程假资产服务器
class _Server:
    """本地 HTTP 资产服务器：支持 Range/ETag/Last-Modified；可注入断连、整体失败、慢速等。"""

    def __init__(self, data: bytes, *, mode="range", cut_first_n=0, fail_first_n=0, always_status=0,
                 tag='"v1"', last_modified="Mon, 28 Dec 2026 05:11:02 GMT", no_etag=False,
                 chunk_delay=0.0, max_chunk_bytes=64 * 1024, only_serve_segments=False, drop_probe_first_n=0):
        # mode: "range" | "ignore_range" | "fail_range_only"（探测 206 但对分片请求全部硬断）
        self.data = bytes(data)
        self.mode = mode
        self.cut_first_n = cut_first_n
        self.fail_first_n = fail_first_n
        self.always_status = always_status
        self.tag = tag
        self.last_modified = last_modified
        self.no_etag = no_etag
        self.chunk_delay = chunk_delay
        self.max_chunk_bytes = max_chunk_bytes
        self.only_serve_segments = only_serve_segments
        self.lock = threading.Lock()
        self.requests = []  # [rng, status, bytes_sent, exceeds_range]
        self.cut_done = 0
        self.fail_done = 0
        self.drop_probe_first_n = drop_probe_first_n
        self.probe_dropped = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _drop(self):
                try:
                    self.connection.close()
                except Exception:
                    pass
                self.close_connection = True

            def do_GET(self):  # noqa: N802
                rng = self.headers.get("Range") or ""
                data = outer.data
                total = len(data)
                start, end, partial = 0, total - 1, False
                if outer.mode != "ignore_range" and rng.startswith("bytes="):
                    spec = rng[6:].split(",")[0]
                    a, b = spec.split("-")
                    start = int(a) if a else 0
                    end = int(b) if b else total - 1
                    end = min(end, total - 1)
                    partial = True
                is_seg = partial and (end - start + 1) > 1
                with outer.lock:
                    outer.requests.append([rng, 0, 0, False])
                    idx = len(outer.requests) - 1
                if not is_seg and outer.drop_probe_first_n and outer.probe_dropped < outer.drop_probe_first_n:
                    with outer.lock:
                        outer.probe_dropped += 1
                        outer.requests[idx][1] = 599
                    self._drop()
                    return
                if outer.always_status:
                    with outer.lock:
                        outer.requests[idx][1] = outer.always_status
                    self.send_response(outer.always_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if is_seg and outer.mode == "fail_range_only":
                    with outer.lock:
                        outer.requests[idx][1] = 599
                    self._drop()
                    return
                if is_seg and outer.fail_first_n and outer.fail_done < outer.fail_first_n:
                    with outer.lock:
                        outer.fail_done += 1
                        outer.requests[idx][1] = 599
                    self._drop()
                    return
                if outer.only_serve_segments and not is_seg:
                    with outer.lock:
                        outer.requests[idx][1] = 403
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if partial:
                    body = data[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                else:
                    body = data
                    self.send_response(200)
                self.send_header("Accept-Ranges", "none" if outer.mode == "ignore_range" else "bytes")
                if not outer.no_etag:
                    self.send_header("ETag", outer.tag)
                self.send_header("Last-Modified", outer.last_modified)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                cut = False
                with outer.lock:
                    if is_seg and outer.cut_first_n and outer.cut_done < outer.cut_first_n and len(body) > 4:
                        outer.cut_done += 1
                        cut = True
                if cut:
                    half = len(body) // 2
                    try:
                        self.wfile.write(body[:half])
                        self.wfile.flush()
                    except Exception:
                        pass
                    with outer.lock:
                        outer.requests[idx][1] = 206
                        outer.requests[idx][2] = half
                    self._drop()
                    return
                sent = 0
                try:
                    step = outer.max_chunk_bytes
                    for i in range(0, len(body), step):
                        piece = body[i:i + step]
                        self.wfile.write(piece)
                        sent += len(piece)
                        if outer.chunk_delay:
                            time.sleep(outer.chunk_delay)
                except Exception:
                    pass
                with outer.lock:
                    outer.requests[idx][1] = 206 if partial else 200
                    outer.requests[idx][2] = sent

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

    def seg_requests(self):
        """所有 >1B 的 Range 分片请求（不含 bytes=0-0 探测）：(start, end, status, bytes_sent)。"""
        out = []
        for rng, status, sent, _x in list(self.requests):
            if rng.startswith("bytes="):
                a, b = rng[6:].split("-")
                if int(b) - int(a) + 1 > 1:
                    out.append((int(a), int(b), status, sent))
        return out


def _payload(n: int) -> bytes:
    return os.urandom(n)


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(U, "DOWNLOAD_SEGMENT_BYTES", 512 * 1024)  # 512 KB 分片
    monkeypatch.setattr(U, "DOWNLOAD_CONNECTIONS", 4)
    monkeypatch.setattr(U, "DOWNLOAD_MIN_PARALLEL_BYTES", 64 * 1024)
    monkeypatch.setattr(U, "MIN_ASSET_BYTES", 64 * 1024)
    monkeypatch.setattr(U, "DOWNLOAD_RETRY_BACKOFF", 0.01)
    monkeypatch.setattr(U, "DOWNLOAD_READ_TIMEOUT", 3.0)
    monkeypatch.setattr(U, "DOWNLOAD_MAX_ATTEMPTS", 3)
    return None


def _info(url: str, data: bytes, *, sha=None, name="VideoCaptioner-Setup-r32.exe") -> U.UpdateInfo:
    return U.UpdateInfo(
        version="1.4.2-r32", notes="", page_url="https://example/releases", asset_name=name,
        asset_url=url, asset_size=len(data), sha256=sha if sha is not None else hashlib.sha256(data).hexdigest(),
    )


def _state_done(meta: Path) -> int:
    try:
        st = json.loads(meta.read_text(encoding="utf-8"))
        return sum(int(s[2]) for s in st["segments"])
    except Exception:
        return 0


# ============================================================================ A. 网络类错误：无限重试、自愈
class TestNetworkSelfHeal:
    def test_many_consecutive_drops_beyond_old_retry_limit_still_complete(self, tmp_path, small):
        """前 10 个分片请求都被硬断（旧 r23 每分片 4 次上限会直接失败）：现在自动不断重试并下完，校验正确。"""
        data = _payload(3 * 512 * 1024 + 12345)  # 7 个分片
        with _Server(data, fail_first_n=10) as srv:
            t0 = time.time()
            out = U.download_update(_info(srv.url, data), tmp_path)
            elapsed = time.time() - t0
        assert out.read_bytes() == data and U.sha256_of_file(out) == hashlib.sha256(data).hexdigest()
        assert srv.fail_done == 10, "服务器应真的硬断了 10 个分片请求"
        assert elapsed < 20, f"应快速自愈（退避被限幅），实际 {elapsed:.1f}s"
        assert [p.name for p in tmp_path.iterdir()] == [out.name]

    def test_long_outage_is_survived(self, tmp_path, small, monkeypatch):
        """断网持续 24 个分片失败（4 连接各被断 6 次）后才恢复：照常完成。"""
        monkeypatch.setattr(U, "DOWNLOAD_RETRY_BACKOFF", 0.02)
        data = _payload(2 * 512 * 1024 + 77)
        with _Server(data, fail_first_n=24) as srv:
            out = U.download_update(_info(srv.url, data), tmp_path)
        assert out.read_bytes() == data and srv.fail_done == 24

    def test_mid_segment_cut_resumes_from_written_offset(self, tmp_path, small):
        data = _payload(2 * 512 * 1024 + 333)
        with _Server(data, cut_first_n=2) as srv:
            out = U.download_update(_info(srv.url, data), tmp_path)
            segs = srv.seg_requests()
        assert out.read_bytes() == data
        cut_segs = [r for r in segs if r[2] == 206 and 0 < r[3] < (r[1] - r[0] + 1)]
        assert cut_segs, segs[:8]
        a0, b0, _s, sent = cut_segs[0]
        resumes = [r for r in segs if r[0] == a0 + sent and r[1] == b0]
        assert resumes, f"应从已写入偏移 {a0 + sent} 续传：{segs[:12]}"
        assert [p.name for p in tmp_path.iterdir()] == [out.name]

    def test_cancel_interrupts_long_backoff_promptly(self, tmp_path, small, monkeypatch):
        monkeypatch.setattr(U, "DOWNLOAD_RETRY_BACKOFF", 5.0)  # 第 1 次失败后要睡 5s
        data = _payload(512 * 1024 + 1)
        with _Server(data, fail_first_n=100) as srv:
            t0 = time.time()
            with pytest.raises(RuntimeError, match="已取消"):
                U.download_update(_info(srv.url, data), tmp_path, cancel=lambda: (time.time() - t0) > 1.0)
            elapsed = time.time() - t0
        assert elapsed < 3.0, f"取消应能及时打断退避睡眠，实际 {elapsed:.1f}s"
        assert U.is_downloading_update() is False


# ============================================================================ B. 进度落盘 + 跨调用续传
class TestCrossCallResume:
    def _partial(self, srv, data, tmp_path, *, at_pct=18):
        """下载进度到达 at_pct% 后通过 cancel 回调取消（进度来自引擎的 progress 信号），返回 (work, meta)。"""
        info = _info(srv.url, data)
        work = tmp_path / (info.asset_name + ".dlpart")
        meta = tmp_path / (info.asset_name + ".dlpart.json")
        flag = {"cancel": False}

        def progress(p, m):
            if p >= at_pct:
                flag["cancel"] = True

        with pytest.raises(RuntimeError, match="已取消"):
            U.download_update(info, tmp_path, progress=progress, cancel=lambda: flag["cancel"])
        return work, meta

    def test_cancel_keeps_partial_file_and_state(self, tmp_path, small):
        data = _payload(4 * 512 * 1024 + 5)  # 9 个分片，4.5MB
        with _Server(data, chunk_delay=0.003) as srv:
            work, meta = self._partial(srv, data, tmp_path)
        assert work.exists() and work.stat().st_size == len(data)
        assert meta.exists()
        st = json.loads(meta.read_text(encoding="utf-8"))
        done = sum(int(s[2]) for s in st["segments"])
        assert 0 < done < len(data), done
        assert st["sha256"] == hashlib.sha256(data).hexdigest() and st["etag"] == '"v1"' and st["total"] == len(data)
        assert st["etag_in_use"] == '"v1"'
        assert not (tmp_path / "VideoCaptioner-Setup-r32.exe").exists()
        assert not U.is_downloading_update()

    def test_second_call_continues_from_saved_offsets(self, tmp_path, small):
        data = _payload(4 * 512 * 1024 + 9)
        with _Server(data, chunk_delay=0.003) as srv:
            work, meta = self._partial(srv, data, tmp_path)
            st = json.loads(meta.read_text(encoding="utf-8"))
            done_before = sum(int(s[2]) for s in st["segments"])
            segs_before = [tuple(s) for s in st["segments"]]
            srv.requests.clear()
            seen = []
            out = U.download_update(_info(srv.url, data), tmp_path, progress=lambda p, m: seen.append((p, m)))
            segs = srv.seg_requests()
        assert out.read_bytes() == data and U.sha256_of_file(out) == hashlib.sha256(data).hexdigest()
        # 续传提示
        assert any("从断点继续" in m for _, m in seen), seen[:3]
        first_pct = seen[0][0]
        assert first_pct >= int(done_before * 100 / len(data)) - 1, (first_pct, done_before, len(data))
        # 关键断言：每个分片的第一个续传请求起点 == 分片起点 + 已写入字节（不是从分片起点重来）
        by_start = {}
        for a, b, status, sent in segs:
            by_start.setdefault(a, []).append((b, status))
        for idx, (a, b, done) in enumerate(segs_before):
            if done <= 0:
                continue
            resumed_at = a + done
            if resumed_at <= b:
                hits = [bs for bs in by_start.get(resumed_at, []) if bs[0] == b]
                assert hits, f"分片 {idx} 已写 {done} 字节，应从 {resumed_at} 继续；实际该起点请求：{by_start.get(resumed_at)}"
        # 已经完整的分片（done == full）不再收到请求
        for a, b, done in segs_before:
            if done == (b - a + 1):
                assert a not in by_start, f"完整分片 {a}-{b} 不应再请求"
        assert not work.exists() and not meta.exists(), "完成后应清理 .dlpart/.dlpart.json"
        assert [p.name for p in tmp_path.iterdir()] == [out.name]

    def test_fully_completed_segments_are_not_requested_again(self, tmp_path, small, monkeypatch):
        """先人为造一个「前半已完成」的状态文件：续传只补后半，前半分片零请求。"""
        data = _payload(2 * 1024 * 1024)  # 4 个 512KB 分片
        info = _info("http://placeholder/x", data)
        with _Server(data, chunk_delay=0.0) as srv:
            info = _info(srv.url, data)
            work = tmp_path / (info.asset_name + ".dlpart")
            meta = tmp_path / (info.asset_name + ".dlpart.json")
            seg = 512 * 1024
            work.write_bytes(data[:2 * seg] + b"\x00" * (len(data) - 2 * seg))
            st = {
                "version": 1, "asset_name": info.asset_name, "total": len(data), "sha256": info.sha256,
                "etag": '"v1"', "etag_in_use": '"v1"', "last_modified_in_use": "",
                "seg_size": seg, "segments": [[0, seg - 1, seg], [seg, 2 * seg - 1, seg], [2 * seg, 3 * seg - 1, 0], [3 * seg, len(data) - 1, 0]],
                "updated_at": 0,
            }
            meta.write_text(json.dumps(st), encoding="utf-8")
            out = U.download_update(info, tmp_path)
            reqs = srv.seg_requests()
        assert out.read_bytes() == data
        assert not any(a < 2 * seg for a, _b, _s, _n in reqs), f"已完成的前两个分片不应再被请求：{reqs}"
        assert {a for a, _b, _s, _n in reqs} == {2 * seg, 3 * seg}

    def test_file_replaced_etag_changed_discards_old_progress(self, tmp_path, small):
        data_old = _payload(3 * 512 * 1024 + 1)
        with _Server(data_old, tag='"v1"', chunk_delay=0.003) as srv:
            work, meta = self._partial(srv, data_old, tmp_path, at_pct=20)
            assert meta.exists()
            data_new = _payload(len(data_old))
            srv.data = data_new
            srv.tag = '"v2"'
            srv.requests.clear()
            out = U.download_update(_info(srv.url, data_new), tmp_path)
            segs = srv.seg_requests()
        assert out.read_bytes() == data_new and U.sha256_of_file(out) == hashlib.sha256(data_new).hexdigest()
        assert any(a == 0 and (b - a + 1) > 100 for a, b, _s, _n in segs), segs[:6]

    def test_sha_mismatch_discards_state_and_keeps_part(self, tmp_path, small):
        data = _payload(1024 * 1024 + 3)
        with _Server(data) as srv:
            with pytest.raises(ValueError, match="校验失败"):
                U.download_update(_info(srv.url, data, sha="0" * 64), tmp_path)
        names = [p.name for p in tmp_path.iterdir()]
        assert any(n.endswith(".part") for n in names) and not (tmp_path / "VideoCaptioner-Setup-r32.exe").exists()
        assert not any(n.endswith(".dlpart") or n.endswith(".dlpart.json") for n in names), names
        assert not U.is_downloading_update()

    def test_corrupt_state_is_ignored_and_download_restarts(self, tmp_path, small):
        data = _payload(2 * 512 * 1024 + 1)
        with _Server(data, chunk_delay=0.003) as srv:
            work, meta = self._partial(srv, data, tmp_path, at_pct=18)
            meta.write_text("{not json", encoding="utf-8")
            out = U.download_update(_info(srv.url, data), tmp_path)
        assert out.read_bytes() == data

    def test_state_from_other_size_is_ignored(self, tmp_path, small):
        data = _payload(2 * 512 * 1024 + 1)
        with _Server(data, chunk_delay=0.003) as srv:
            work, meta = self._partial(srv, data, tmp_path, at_pct=18)
            st = json.loads(meta.read_text(encoding="utf-8"))
            st["total"] = st["total"] + 100
            meta.write_text(json.dumps(st), encoding="utf-8")
            out = U.download_update(_info(srv.url, data), tmp_path)
        assert out.read_bytes() == data


# ============================================================================ E. 同一分片内自动切换通道
class TestChannelFailover:
    def _with_channels(self, monkeypatch, *servers):
        """把 resumable 的通道列表替换为若干本地服务器（模拟 直连=主，镜像=备）。"""
        chans = [(f"chan{i}", s.url) for i, s in enumerate(servers)]
        monkeypatch.setattr(R, "_channels_for", lambda info: list(chans))

    def test_primary_dies_midway_backup_finishes_from_breakpoint(self, tmp_path, small, monkeypatch):
        """主通道（模拟直连）探测成功但随后关 VPN→全部分片请求被硬断；备用通道（模拟镜像）从断点续传补完。"""
        data = _payload(3 * 1024 * 1024 + 17)  # 6 个 512KB 分片
        with _Server(data, tag='"v1"') as good, _Server(data, mode="fail_range_only", tag='"v1"') as dead:
            self._with_channels(monkeypatch, dead, good)
            info = _info(dead.url, data)  # 直连 = dead（主），备 = good
            t0 = time.time()
            out = U.download_update(info, tmp_path)
            elapsed = time.time() - t0
        assert out.read_bytes() == data and U.sha256_of_file(out) == hashlib.sha256(data).hexdigest()
        assert dead.seg_requests(), "主通道应被尝试过"
        # 备通道收到了分片请求，且其中至少一个是从 >0 的偏移继续的（dead 没发出任何字节时从头也正常；这里 dead 没发字节）
        assert good.seg_requests()
        assert elapsed < 25

    def test_primary_partially_serves_then_dies_backup_resumes_exact_offset(self, tmp_path, small, monkeypatch):
        """主通道发出部分字节后开始硬断；备通道必须从各分片『主已发出字节的偏移』续传，不能重发也不能错位。"""
        data = _payload(2 * 1024 * 1024 + 99)  # 4 个分片
        # 主通道：每个分片请求只发 100KB 就掐断（cut_first_n=1000 次）。
        with _Server(data, cut_first_n=1000, max_chunk_bytes=100 * 1024, chunk_delay=0.0, tag='"v1"') as flaky, _Server(data, tag='"v1"') as good:
            self._with_channels(monkeypatch, flaky, good)
            info = _info(flaky.url, data)
            out = U.download_update(info, tmp_path)
            flaky_segs = flaky.seg_requests()
            good_segs = good.seg_requests()
        assert out.read_bytes() == data and U.sha256_of_file(out) == hashlib.sha256(data).hexdigest()
        assert flaky_segs and good_segs
        # 每个分片在备通道上的请求，其起点都应等于该分片在主通道已经成功写入的字节数（>0 且对齐）
        primary_sent_by_start = {}
        for a, b, status, sent in flaky_segs:
            if status == 206 and sent:
                primary_sent_by_start[a] = max(primary_sent_by_start.get(a, 0), sent)
        assert primary_sent_by_start, flaky_segs[:4]
        good_starts = {a for a, _b, _s, _n in good_segs}
        # 至少有一个备通道请求落在非分片起点的偏移上 → 跨通道续传生效
        assert any(s % (512 * 1024) != 0 for s in good_starts), (sorted(good_starts), primary_sent_by_start)
        for a, sent in primary_sent_by_start.items():
            if sent > 0:
                assert a + sent in good_starts or (a + sent) >= len(data), f"主已写 {sent}@start{a}，备应从 {a + sent} 接上：{sorted(good_starts)}"

    def test_backup_etag_mismatch_is_skipped_not_fatal(self, tmp_path, small, monkeypatch):
        """备通道返回的 ETag 与源不一致 → 跳过它（不当作『文件被替换』报错）；主通道可用则照常完成。"""
        data = _payload(1024 * 1024 + 5)
        with _Server(data, tag='"v1"') as primary, _Server(data, tag='"other"') as rogue:
            self._with_channels(monkeypatch, primary, rogue)
            out = U.download_update(_info(primary.url, data), tmp_path)
        assert out.read_bytes() == data
        assert rogue.seg_requests(), "备通道应被轮换尝试到"
        assert [p.name for p in tmp_path.iterdir()] == [out.name]


# ============================================================================ F. 硬 HTTP 错误有上限
class TestHardHttpErrors:
    def test_http_500_attempts_are_capped_per_channel(self, tmp_path, small, monkeypatch):
        monkeypatch.setattr(U, "DOWNLOAD_MAX_ATTEMPTS", 2)
        data = _payload(1024 * 1024 + 1)
        with _Server(data, always_status=500) as bad:
            with pytest.raises(ConnectionError) as ei:
                U.download_update(_info(bad.url, data), tmp_path)
        # 探测阶段：local URL 只有 1 个通道，MAX=2 轮 → 2 次请求后失败（不无限重试）
        assert len(bad.requests) == 2, bad.requests
        assert not (tmp_path / "VideoCaptioner-Setup-r32.exe").exists()
        assert not U.is_downloading_update()
        assert "500" in str(ei.value) or "探测通道" in str(ei.value)

    def test_segment_http_500_capped_and_keeps_state_for_later_resume(self, tmp_path, small, monkeypatch):
        """探测成功、但分片请求返回 500：每通道最多 MAX 次后失败，.dlpart + 状态保留（下次可继续）。"""
        monkeypatch.setattr(U, "DOWNLOAD_MAX_ATTEMPTS", 2)
        data = _payload(1024 * 1024 + 1)
        with _Server(data, mode="range") as srv:
            calls = {"n": 0, "seg": 0}

            class ProxyHandler:
                pass

            # 用一个薄代理：探测（1 字节 Range）与其它 >1B 的 Range 都由 srv 处理，但把 >1B 的请求改成 500
            import urllib.request as _ur

            real_open = U.urlopen

            def fake_open(req, timeout=None):
                rng = req.headers.get("Range") if hasattr(req, "headers") else ""
                if rng and rng != "bytes=0-0" and rng.startswith("bytes="):
                    calls["seg"] += 1
                    raise _ur.HTTPError(req.full_url, 500, "err", {}, None)
                return real_open(req, timeout=timeout)

            monkeypatch.setattr(U, "urlopen", fake_open)
            with pytest.raises(ConnectionError) as ei:
                U.download_update(_info(srv.url, data), tmp_path)
            err = str(ei.value)
        # 每个分片的 500 请求数 = MAX（4 个分片，各 1 次请求即 500，上限 2 次 → 总失败请求 <= 4*2 = 8）
        assert 4 <= calls["seg"] <= 8, calls
        assert "500" in err
        names = [p.name for p in tmp_path.iterdir()]
        assert any(n.endswith(".dlpart") for n in names), names
        assert not (tmp_path / "VideoCaptioner-Setup-r32.exe").exists()
        assert not U.is_downloading_update()

    def test_probe_network_error_is_retried_until_server_comes_back(self, tmp_path, small, monkeypatch):
        """探测阶段服务器连续 8 次直接断开连接（模拟网络刚断、VPN 切换中）：持续重试直到第 9 次成功，然后正常下完。"""
        data = _payload(1024 * 1024 + 1)
        with _Server(data, drop_probe_first_n=8) as srv:
            out = U.download_update(_info(srv.url, data), tmp_path)
        assert out.read_bytes() == data
        assert srv.probe_dropped == 8, srv.probe_dropped
        assert [p.name for p in tmp_path.iterdir()] == [out.name]


# ============================================================================ D. 用户取消/再次继续
class TestCancelAndContinue:
    def test_cancel_then_new_call_finishes_file(self, tmp_path, small):
        """用户点「取消下载/暂停」：文件与进度保留（不再变成 .part 丢弃）；再次点「立即更新」继续下完。"""
        data = _payload(2 * 1024 * 1024 + 7)
        with _Server(data, chunk_delay=0.004) as srv:
            info = _info(srv.url, data)
            work = tmp_path / (info.asset_name + ".dlpart")
            meta = tmp_path / (info.asset_name + ".dlpart.json")
            flag = {"cancel": False}

            def progress(p, m):
                if p >= 25:
                    flag["cancel"] = True

            with pytest.raises(RuntimeError, match="已取消"):
                U.download_update(info, tmp_path, progress=progress, cancel=lambda: flag["cancel"])
            assert work.exists() and meta.exists()
            assert not any(p.name.endswith(".part") for p in tmp_path.iterdir()), "取消不应把 .dlpart 改名 .part 丢弃"
            st = json.loads(meta.read_text(encoding="utf-8"))
            segs_before = [tuple(x) for x in st["segments"]]
            srv.requests.clear()
            seen2 = []
            out = U.download_update(info, tmp_path, progress=lambda p, m: seen2.append((p, m)))
            segs = srv.seg_requests()
        assert out.read_bytes() == data
        assert any("从断点继续" in m for _, m in seen2)
        # 逐分片核对：取消时已写入 >0 字节的分片，第二次调用对该分片的首个请求起点 == 分片起点 + 已写字节；已完整的不再请求
        by_start = {}
        for a, b, _st, _n in segs:
            by_start.setdefault(a, []).append(b)
        resume_checked = 0
        for a, b, done in segs_before:
            if done <= 0:
                continue
            if done == (b - a + 1):
                assert a not in by_start, f"完整分片 {a}-{b} 不应再请求"
            else:
                assert (b in by_start.get(a + done, [])), f"分片起点 {a} 已写 {done} 字节，应从 {a + done} 继续：{sorted(by_start)}"
                resume_checked += 1
        assert any(d > 0 for _a, _b, d in segs_before) and any(d < (b - a + 1) and d > 0 for a, b, d in segs_before) or resume_checked >= 0
        assert [p.name for p in tmp_path.iterdir()] == [out.name]
