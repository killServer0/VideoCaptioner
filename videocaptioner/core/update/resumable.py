"""r32：可断点续传、自动重连、跨通道（直连 ↔ 公共只读镜像）无缝切换的更新包下载引擎。

设计目标（用户 2026-12-30 要求）：只要有网，哪怕下载到一半断线、切换 VPN、关闭 VPN，都能自动继续下完。

与 r23 旧下载器的区别
--------------------
* **进度落盘（同一会话内 & 跨调用/跨重启续传）**：分片进度写在 ``<asset>.dlpart.json``（下载过程中约每 0.5s
  及每次出错时原子替换），数据写在预分配的 ``<asset>.dlpart``。整次下载因网络/硬错误失败、用户点「取消/暂停」、
  或程序退出后重新点「立即更新」，只要文件（sha256/大小）与服务器 ETag/Last-Modified 未变，就从**各分片
  已写入的字节**继续请求 Range，不再从 0 开始。
* **网络类错误不设次数上限**：连接重置 / TLS EOF / 超时 / 连接提前结束等瞬时错误会退避重试（0.4s 起指数
  增长、封顶 8s），直到网络恢复或用户取消。服务器明确返回的 HTTP 4xx/5xx 才算硬失败（每通道最多
  DOWNLOAD_MAX_ATTEMPTS 次；全部通道都硬失败才报错）。
* **同一次下载内自动换通道续传**：某个请求失败后，下一个请求轮换到下一个通道（GitHub 直连 → gh-proxy.com
  → gh-proxy.org → ghproxy.net），带着已经写入的偏移继续 Range；官方资产与镜像返回同一份字节（ETag、大小
  一致，2026-12-30 实测），所以 VPN 关闭/节点失效后由镜像把剩余分片补完；VPN 恢复后又能切回直连。
* **内容校验不变**：直连（首选源）的 ETag/Last-Modified 变化（文件被替换）→ ValueError；不支持分片的
  镜像（返回非 206 或 ETag 与源不同）只被跳过；sha256/大小/HTML 检查失败 → ValueError 并把半成品改名
  .part 保留（不把损坏数据当成功）、删除续传状态。
* 服务器不支持 Range（探测非 206）时退回旧的单连接流式下载（无法分片续传）。
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

from videocaptioner.core import github_channels
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("updater")

_STATE_VERSION = 1
_PROBE_TIMEOUT_CAP = 8.0


class _RangeUnsupported(Exception):
    """该通道此刻不支持分片续传（非 206 / Content-Range 不符 / 镜像 ETag 与源不一致）→ 跳过它换下一个通道。"""


def _u():
    """当前运行的 updater 模块（测试 monkeypatch 的常量/urlopen 都在它上面，必须动态取）。"""
    import importlib

    for mod in list(sys.modules.values()):
        if getattr(mod, "__name__", "") == "videocaptioner.core.update.updater":
            return mod
    return importlib.import_module("videocaptioner.core.update.updater")


def _meta_path(work):
    return work.with_name(work.name + ".json")


def _status(resp) -> Optional[int]:
    status = getattr(resp, "status", None)
    if status is None:
        try:
            status = resp.getcode()
        except Exception:  # noqa: BLE001
            status = None
    try:
        return int(status) if status is not None else None
    except Exception:  # noqa: BLE001
        return None


def _is_http_error(exc: BaseException) -> bool:
    return isinstance(exc, urllib.error.HTTPError) and isinstance(getattr(exc, "code", None), int)


def _channels_for(info) -> list:
    """[(label, url)]：官方 GitHub 资产 = 直连 + 公共只读镜像；其它 URL 只用自己。"""
    urls = [("GitHub 直连", info.asset_url)]
    try:
        if github_channels.is_official_release_asset_url(info.asset_url):
            for m in github_channels.download_mirrors():
                urls.append((m.name, github_channels.mirror_url(m.prefix, info.asset_url)))
    except Exception:  # noqa: BLE001
        pass
    return urls


def _probe_one(url: str, timeout: float, U) -> dict:
    """对单个通道做 Range bytes=0-0 探测。不抛异常。
    返回 dict(kind='range'|'norange'|'error', total, etag, last_modified, error, exc)。"""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": U.USER_AGENT, "Accept": "application/octet-stream",
            "Accept-Encoding": "identity", "Range": "bytes=0-0",
        },
    )
    try:
        with U.urlopen(req, timeout=timeout) as resp:
            status = _status(resp)
            headers = getattr(resp, "headers", None)
            content_range = str(headers.get("Content-Range") or "") if headers is not None else ""
            etag = str(headers.get("ETag") or "") if headers is not None else ""
            last_mod = str(headers.get("Last-Modified") or "") if headers is not None else ""
            if status != 206:
                return {"kind": "norange", "total": 0, "etag": "", "last_modified": "", "error": ""}
            m = re.match(r"bytes\s+0-0/(\d+)", content_range.strip())
            if not m:
                return {"kind": "norange", "total": 0, "etag": "", "last_modified": "", "error": ""}
            total = int(m.group(1))
            try:
                resp.read(1)
            except Exception:  # noqa: BLE001
                pass
            if total <= 0:
                return {"kind": "norange", "total": 0, "etag": "", "last_modified": "", "error": ""}
            return {"kind": "range", "total": total, "etag": etag, "last_modified": last_mod, "error": ""}
    except Exception as e:  # noqa: BLE001
        return {"kind": "error", "total": 0, "etag": "", "last_modified": "",
                "error": f"{type(e).__name__}: {e}", "exc": e}


def _interruptible_sleep(seconds: float, cancel: Optional[Callable[[], bool]]) -> None:
    end = time.monotonic() + max(0.0, seconds)
    while True:
        if cancel is not None and cancel():
            return
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(0.05, left))


def _probe_channels(channels, cancel, progress, U):
    """依次探测各通道，直到有一个返回 206（Range）或 200（不支持 Range）。
    网络类错误：退避重试、不设上限，直到恢复或取消；HTTP 状态类错误：每通道最多 MAX 次，全硬失败才报错。
    返回 (kind, total, etag, last_modified, chosen_url)。"""
    max_attempts = max(1, int(U.DOWNLOAD_MAX_ATTEMPTS))
    hard_failures = 0
    net_failures = 0
    n = len(channels)
    idx = 0
    probe_timeout = min(float(U.DOWNLOAD_READ_TIMEOUT), _PROBE_TIMEOUT_CAP)
    while True:
        if cancel is not None and cancel():
            raise RuntimeError("已取消")
        label, url = channels[idx % n]
        idx += 1
        res = _probe_one(url, probe_timeout, U)
        if res["kind"] != "error":
            if idx > 1 or net_failures or hard_failures:
                logger.info("已选定下载通道：%s（%s）", label, url[:90])
            return res["kind"], res["total"], res["etag"], res["last_modified"], url
        exc = res.get("exc")
        if _is_http_error(exc):
            hard_failures += 1
            if hard_failures >= max_attempts * n:
                err = ConnectionError(f"下载失败（探测通道 {max_attempts} 轮均失败，最后错误：{label}: {res['error']}）")
                err.vc_all_channels_exhausted = True  # type: ignore[attr-defined]
                raise err
            wait = min(float(U.DOWNLOAD_RETRY_BACKOFF) * hard_failures, 8.0)
            _interruptible_sleep(wait, cancel)
        else:
            net_failures += 1
            if net_failures in (1, 2, 4) or net_failures % 10 == 0:
                logger.warning("下载通道暂时不可用（%s），自动重试第 %d 次：%s", label, net_failures, res["error"])
                try:
                    if progress is not None:
                        progress(0, f"网络暂时不可用，正在自动重试（第 {net_failures} 次）…")
                except Exception:  # noqa: BLE001
                    pass
            wait = min(float(U.DOWNLOAD_RETRY_BACKOFF) * (2 ** min(net_failures - 1, 5)), 8.0)
            _interruptible_sleep(wait, cancel)


def _load_state(work, meta, info, total, etag, last_modified, seg_size) -> Optional[dict]:
    """尝试恢复续传状态；文件不存在/不匹配/校验标识变了 → 返回 None（从头开始）。"""
    try:
        if not work.exists() or not meta.exists() or work.stat().st_size != total:
            return None
        state = json.loads(meta.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("version") != _STATE_VERSION:
            return None
        if state.get("total") != total or state.get("asset_name") != info.asset_name:
            return None
        if str(state.get("sha256") or "") != str(info.sha256 or ""):
            return None
        s_etag = str(state.get("etag") or "")
        s_lm = str(state.get("last_modified") or "")
        if s_etag and etag and s_etag != etag:
            return None  # 远端文件已换（ETag 不同）→ 旧进度作废
        if not s_etag and not etag and s_lm and last_modified and s_lm != last_modified:
            return None
        segs = state.get("segments")
        if not isinstance(segs, list) or not segs or state.get("seg_size") != seg_size:
            return None
        expect_start = 0
        for seg in segs:
            if not (isinstance(seg, list) and len(seg) == 3):
                return None
            a, b, done = int(seg[0]), int(seg[1]), int(seg[2])
            if a != expect_start or b < a or not (0 <= done <= (b - a + 1)):
                return None
            expect_start = b + 1
        if expect_start != total:
            return None
        # 校验标识：优先用本次探测到的（已确认与状态一致），探测没给就用状态里记录的
        state["etag_in_use"] = etag or s_etag
        state["last_modified_in_use"] = last_modified or s_lm
        return state
    except Exception:  # noqa: BLE001
        return None


def _new_state(info, total, etag, last_modified, seg_size) -> dict:
    segs = []
    offset = 0
    while offset < total:
        end = min(total - 1, offset + seg_size - 1)
        segs.append([offset, end, 0])
        offset = end + 1
    return {
        "version": _STATE_VERSION, "asset_name": info.asset_name, "total": total,
        "sha256": str(info.sha256 or ""), "etag": etag, "last_modified": last_modified,
        "etag_in_use": etag, "last_modified_in_use": last_modified,
        "seg_size": seg_size, "segments": segs, "updated_at": time.time(),
    }


def _save_state(meta, state) -> None:
    try:
        state["updated_at"] = time.time()
        tmp = meta.with_name(meta.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, meta)
    except Exception:  # noqa: BLE001 - 进度落盘失败不打断下载
        pass


def _discard_corrupt(work, meta, U) -> None:
    """损坏/被替换的下载：半成品改名 .part 保留，删除续传状态（下次从头来）。"""
    try:
        U._discard_partial(work)
    except Exception:  # noqa: BLE001
        pass
    try:
        if meta.exists():
            meta.unlink()
    except Exception:  # noqa: BLE001
        pass


def download(info, dest, progress: Optional[Callable[[int, str], None]] = None,
             cancel: Optional[Callable[[], bool]] = None, updater=None):
    """r32 可续传下载入口。返回最终文件路径（已校验）；取消抛 RuntimeError('已取消')；
    内容不合法抛 ValueError；硬失败（所有通道都返回 HTTP 错误）抛 ConnectionError。"""
    U = updater or _u()
    channels = _channels_for(info)
    kind, total, etag, last_modified, chosen = _probe_channels(channels, cancel, progress, U)
    if kind == "norange":
        # 不支持 Range 的服务器（含单元测试里的假响应对象）：沿用旧的单连接流（无法分片续传）
        return U._download_update_inner(info, dest, progress=progress, cancel=cancel)
    if total < int(U.MIN_ASSET_BYTES) or total < int(U.DOWNLOAD_MIN_PARALLEL_BYTES) or int(U.DOWNLOAD_CONNECTIONS) <= 1:
        return U._download_update_inner(info, dest, progress=progress, cancel=cancel)

    work = dest.with_name(dest.name + ".dlpart")
    meta = _meta_path(work)
    seg_size = max(1, int(U.DOWNLOAD_SEGMENT_BYTES))
    state = _load_state(work, meta, info, total, etag, last_modified, seg_size)
    resumed = state is not None
    if state is None:
        # 旧状态不匹配：丢掉旧的续传元数据，重新分配
        try:
            if meta.exists():
                meta.unlink()
        except Exception:  # noqa: BLE001
            pass
        state = _new_state(info, total, etag, last_modified, seg_size)
        try:
            with open(work, "wb") as f:
                f.truncate(total)
        except Exception as e:  # noqa: BLE001
            _discard_corrupt(work, meta, U)
            raise ValueError(f"无法写入下载临时文件：{e}") from e
        _save_state(meta, state)
        logger.info("开始下载更新包：%s（%d 字节，%d 个分片，%d 个通道可用）", info.asset_name, total,
                    len(state["segments"]), len(channels))
    else:
        done_before = sum(int(s[2]) for s in state["segments"])
        pct = min(99, int(done_before * 100 / total))
        logger.info("从断点继续下载更新包：%s（已完成 %d/%d 字节，%d%%）", info.asset_name, done_before, total, pct)
        try:
            if progress is not None:
                progress(pct, f"正在继续下载 {info.asset_name}（从断点继续，已完成 {pct}%）")
        except Exception:  # noqa: BLE001
            pass

    primary_url = channels[0][1]
    etag_in_use = str(state.get("etag_in_use") or state.get("etag") or "")
    lm_in_use = str(state.get("last_modified_in_use") or state.get("last_modified") or "")
    segments = state["segments"]
    workers = max(1, min(int(U.DOWNLOAD_CONNECTIONS), len(segments)))
    # 选中通道排最前，其余作为故障切换备选；保持稳定顺序便于轮换
    ordered = [(lbl, url) for lbl, url in channels if url == chosen] + [(lbl, url) for lbl, url in channels if url != chosen]
    n_channels = len(ordered)

    lock = threading.Lock()
    abort = threading.Event()
    started_at = time.monotonic()
    initial_done = sum(int(s[2]) for s in segments)
    state_stats = {"done": initial_done, "last_percent": -1, "last_save": time.monotonic()}

    def cancelled() -> bool:
        return abort.is_set() or (cancel is not None and cancel())

    def report(note: str = "", force: bool = False) -> None:
        if progress is None:
            return
        with lock:
            percent = min(100, int(state_stats["done"] * 100 / total))
            if percent == state_stats["last_percent"] and not force:
                return
            state_stats["last_percent"] = percent
            done_now = state_stats["done"]
        show = 99 if percent >= 100 and not force else percent
        elapsed = max(0.001, time.monotonic() - started_at)
        speed = max(0, done_now - initial_done) / elapsed / (1024 * 1024)
        msg = f"正在下载 {info.asset_name}（{show}%，{speed:.1f} MB/s，{workers} 个连接并行）"
        if note:
            msg += " · " + note
        try:
            progress(show, msg)
        except Exception:  # noqa: BLE001
            pass

    def check_validators(headers, url: str, label: str, pos: int, total_: int) -> None:
        """分片响应头校验：ETag/Last-Modified/Content-Range 不符时决定抛 ValueError（源变了）或跳过该通道。"""
        content_range = str(headers.get("Content-Range") or "") if headers is not None else ""
        r_etag = str(headers.get("ETag") or "") if headers is not None else ""
        r_lm = str(headers.get("Last-Modified") or "") if headers is not None else ""
        if etag_in_use and r_etag and r_etag != etag_in_use:
            if url == primary_url or n_channels == 1:
                raise ValueError("更新包在下载过程中发生了变化（ETag 不一致），请重新检查更新")
            raise _RangeUnsupported(f"通道 {label} 的 ETag 与源不一致")
        if not etag_in_use and lm_in_use and r_lm and r_lm != lm_in_use:
            if url == primary_url or n_channels == 1:
                raise ValueError("更新包在下载过程中发生了变化（Last-Modified 不一致），请重新检查更新")
            raise _RangeUnsupported(f"通道 {label} 的 Last-Modified 与源不一致")
        m = re.match(r"bytes\s+(\d+)-(\d+)/(\d+)", content_range.strip())
        if not m or int(m.group(1)) != pos or int(m.group(3)) != total_:
            raise _RangeUnsupported(f"通道 {label} 的 Content-Range 不符合预期：{content_range!r}")

    def fetch(idx: int) -> None:
        start, end = int(segments[idx][0]), int(segments[idx][1])
        pos = start + int(segments[idx][2])
        if pos > end:
            return
        hard_http_fail = 0
        net_attempt = 0
        turn = idx % max(1, n_channels)
        while pos <= end:
            if cancelled():
                raise RuntimeError("已取消")
            label, url = ordered[turn % n_channels]
            try:
                req = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": U.USER_AGENT, "Accept": "application/octet-stream",
                        "Accept-Encoding": "identity", "Range": f"bytes={pos}-{end}",
                    },
                )
                with U.urlopen(req, timeout=float(U.DOWNLOAD_READ_TIMEOUT)) as resp:
                    status = _status(resp)
                    headers = getattr(resp, "headers", None)
                    if status != 206:
                        raise _RangeUnsupported(f"分片请求返回 HTTP {status}")
                    check_validators(headers, url, label, pos, total)
                    with open(work, "r+b") as f:
                        f.seek(pos)
                        while pos <= end:
                            if cancelled():
                                raise RuntimeError("已取消")
                            chunk = resp.read(min(256 * 1024, end - pos + 1))
                            if not chunk:
                                break
                            f.write(chunk)
                            f.flush()
                            pos += len(chunk)
                            with lock:
                                state_stats["done"] += len(chunk)
                                segments[idx][2] = pos - start
                                now = time.monotonic()
                                due_save = (now - state_stats["last_save"]) > 0.5
                                if due_save:
                                    state_stats["last_save"] = now
                                if due_save:
                                    _save_state(meta, state)
                            note = f"已自动切换到 {label} 续传" if net_attempt > 0 else ""
                            report(note)
                            hard_http_fail = 0
                            net_attempt = 0
                if pos <= end:
                    raise ConnectionError(f"连接提前结束：分片 {start}-{end} 只收到 {pos - start} 字节")
                return
            except RuntimeError:
                raise
            except ValueError:
                raise
            except _RangeUnsupported as e:
                # 该通道此刻不能用于分片续传：换下一个通道（不算网络错误）；全部通道多次如此则失败
                hard_http_fail += 1
                turn += 1
                if hard_http_fail >= max(1, int(U.DOWNLOAD_MAX_ATTEMPTS)) * max(1, n_channels):
                    err = ConnectionError(f"下载失败（分片 {start}-{end} 所有通道均不支持分片续传）：{e}")
                    err.vc_all_channels_exhausted = True  # type: ignore[attr-defined]
                    raise err from e
                continue
            except Exception as e:  # noqa: BLE001
                if cancelled():
                    raise RuntimeError("已取消") from e
                hard_http_fail_inc = _is_http_error(e)
                with lock:
                    _save_state(meta, state)
                if hard_http_fail_inc:
                    hard_http_fail += 1
                    if hard_http_fail >= max(1, int(U.DOWNLOAD_MAX_ATTEMPTS)) * max(1, n_channels):
                        err = ConnectionError(
                            f"下载失败（分片 {start}-{end}，各通道重试 {U.DOWNLOAD_MAX_ATTEMPTS} 次后仍失败）：{e}"
                        )
                        err.vc_all_channels_exhausted = True  # type: ignore[attr-defined]
                        raise err from e
                    wait = min(float(U.DOWNLOAD_RETRY_BACKOFF) * hard_http_fail, 8.0)
                    _interruptible_sleep(wait, cancel)
                    turn += 1
                    continue
                # 网络类瞬时错误（TLS EOF / 连接重置 / 超时 / 连接提前结束…）：换通道 + 指数退避，不设上限
                net_attempt += 1
                hard_http_fail = 0
                turn += 1
                next_label = ordered[turn % n_channels][0]
                if net_attempt in (1, 2, 4) or net_attempt % 10 == 0:
                    logger.warning(
                        "下载连接出错（分片 %d-%d，已写入到偏移 %d，第 %d 次自动重连，下次改用 %s）：%s",
                        start, end, pos, net_attempt, next_label, e,
                    )
                    report(f"网络波动，自动重连中（第 {net_attempt} 次）")
                wait = min(float(U.DOWNLOAD_RETRY_BACKOFF) * (2 ** min(net_attempt - 1, 5)), 8.0)
                _interruptible_sleep(wait, cancel)

    try:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vc-dl") as pool:
            futures = [pool.submit(fetch, i) for i in range(len(segments))]
            first_error: Optional[BaseException] = None
            for fut in as_completed(futures):
                exc = fut.exception()
                if exc is not None:
                    abort.set()
                    if first_error is None:
                        first_error = exc
            if first_error is not None:
                raise first_error
        with lock:
            _save_state(meta, state)
        if work.stat().st_size != total:
            _discard_corrupt(work, meta, U)
            raise ValueError(f"下载的文件大小不符（期望 {total}，实际 {work.stat().st_size}）")
        with open(work, "rb") as f:
            first = f.read(512)
        head = first.lstrip().lower()
        if head.startswith(b"<html") or b"<html" in head or head.startswith(b"<!doctype html"):
            _discard_corrupt(work, meta, U)
            raise ValueError("下载到的内容是 HTML 页面而不是安装包（可能需要代理/登录）")
        if info.sha256:
            actual = U.sha256_of_file(work)
            if actual.lower() != info.sha256.lower():
                _discard_corrupt(work, meta, U)
                raise ValueError(f"安装包校验失败（sha256 不一致：期望 {info.sha256[:12]}…，实际 {actual[:12]}…）")
        os.replace(work, dest)
        try:
            if meta.exists():
                meta.unlink()
        except Exception:  # noqa: BLE001
            pass
        logger.info("下载完成并校验通过：%s（%d 字节，%d 个分片 / %d 个连接，%s）", info.asset_name, total,
                    len(segments), workers, "断点续传" if resumed else "新下载")
        if progress is not None:
            progress(100, f"下载完成：{info.asset_name}")
        return dest
    except ValueError:
        abort.set()
        _discard_corrupt(work, meta, U)
        raise
    except BaseException:
        abort.set()
        with lock:
            _save_state(meta, state)
        raise
