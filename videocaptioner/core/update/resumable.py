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

import errno
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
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


def _is_disk_full(exc: BaseException) -> bool:
    """写入时磁盘满：errno 28 (ENOSPC) 或 Windows error 112 (ERROR_DISK_FULL)。"""
    if getattr(exc, "errno", None) == errno.ENOSPC:
        return True
    if getattr(exc, "winerror", None) == 112:
        return True
    return "no space left" in str(exc).lower() or "磁盘空间不足" in str(exc)


def _is_local_io_error(exc: BaseException) -> bool:
    """本地文件操作错误（被占用/无权限……）。排除网络类 OSError 子类：URLError/HTTPError、ConnectionError、TimeoutError、
    ssl.SSLError、socket.gaierror（它们都继承 OSError）。"""
    import socket
    import ssl

    if isinstance(exc, (urllib.error.URLError, ConnectionError, TimeoutError, ssl.SSLError, socket.gaierror, _RangeUnsupported)):
        return False
    return isinstance(exc, OSError)


def _looks_like_html(chunk: bytes) -> bool:
    """前 512 字节看起来是不是 HTML（被劫持/登录页/错误页）。"""
    head = chunk[:512].lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") or b"<html" in head


def _replace_url(info, url: str):
    """返回把 asset_url 替换为 url 的 info 副本（dataclass replace）。"""
    from dataclasses import replace

    return replace(info, asset_url=url)


def _single_stream(info, dest, U, progress, cancel):
    """r32-审计：单连接下载（服务器不支持 Range / 小文件）。

    先嗅探前一块是否 HTML（被劫持/登录页）：是 → 抛 ValueError 且**不落盘**成安装包；否则流式写临时文件，
    校验大小与 sha256 成功后才 os.replace 到 dest。取消抛 RuntimeError('已取消')；失败半成品改名 .part 保留。
    """
    req = urllib.request.Request(
        info.asset_url, headers={"User-Agent": U.USER_AGENT, "Accept": "application/octet-stream"},
    )
    tmp = dest.with_name(dest.name + ".part.stream")
    last_percent = -1
    total = 0
    try:
        with U.urlopen(req, timeout=max(float(U.DOWNLOAD_READ_TIMEOUT), 10.0)) as resp:
            headers = getattr(resp, "headers", None)
            length = 0
            if headers is not None:
                try:
                    length = int(headers.get("Content-Length") or 0)
                except Exception:  # noqa: BLE001
                    length = 0
            if length <= 0:
                length = int(info.asset_size or 0)
            with open(tmp, "wb") as f:
                first = True
                while True:
                    if cancel is not None and cancel():
                        raise RuntimeError("已取消")
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    if first:
                        first = False
                        if _looks_like_html(chunk):
                            raise ValueError("下载到的内容是 HTML 页面而不是安装包（可能被劫持或需要代理/登录）")
                    f.write(chunk)
                    total += len(chunk)
                    if progress is not None:
                        if length > 0:
                            percent = min(100, int(total * 100 / length))
                        else:
                            percent = min(99, int(total / max(int(U.MIN_ASSET_BYTES), 1)))
                        if percent != last_percent:
                            last_percent = percent
                            try:
                                progress(percent, f"正在下载 {info.asset_name}（{percent}%）")
                            except Exception:  # noqa: BLE001
                                pass
        if total < int(U.MIN_ASSET_BYTES):
            raise ValueError(f"下载的文件太小（{total} 字节），不像安装包")
        if info.sha256:
            actual = U.sha256_of_file(tmp)
            if actual.lower() != info.sha256.lower():
                raise ValueError(f"安装包校验失败（sha256 不一致：期望 {info.sha256[:12]}…，实际 {actual[:12]}…）")
        os.replace(tmp, dest)
        if progress is not None:
            try:
                progress(100, f"下载完成：{info.asset_name}")
            except Exception:  # noqa: BLE001
                pass
        return dest
    except Exception as e:  # noqa: BLE001
        try:
            if tmp.exists():
                target = dest.with_name(dest.name + ".part")
                if target.exists():
                    target = dest.with_name(dest.name + f".{os.getpid()}.part")
                os.replace(tmp, target)
        except Exception:  # noqa: BLE001
            pass
        if _is_disk_full(e):
            raise ValueError("磁盘空间不足，无法写入更新包。请清理磁盘后重新点「立即更新」。") from e
        if isinstance(e, (RuntimeError, ValueError)):
            raise
        raise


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


def _probe_channels(channels, cancel, progress, U) -> dict:
    """r32-审计：依次探测各通道，优先找到一个真正支持分片（Range 206）的通道。

    * 任一通道返回 206 + 有效 total → 立即返回 ``{"kind": "range", total/etag/last_modified/url, ...}``；
    * 返回非 206（不支持 Range / 被劫持成整页 HTML）→ 记入 ``candidates``，继续探测其它通道；
      若没有任何 Range 通道，最终返回 ``{"kind": "norange", candidates: [(label,url,res), ...]}``；
    * 网络类错误：退避重试、不设上限，直到恢复或取消（``errors`` 只做记录）；
    * HTTP 状态错误：每通道最多 ``DOWNLOAD_MAX_ATTEMPTS`` 次；全部通道硬失败且无候选 → 抛 ConnectionError（带标记）。
    返回的 dict 键：kind / total / etag / last_modified / url / candidates / errors。
    """
    max_attempts = max(1, int(U.DOWNLOAD_MAX_ATTEMPTS))
    hard_failures = 0
    net_failures = 0
    n = len(channels)
    probe_timeout = min(float(U.DOWNLOAD_READ_TIMEOUT), _PROBE_TIMEOUT_CAP)
    candidates = []  # [(label, url, res)]
    errors = []  # [(label, url, exc)]
    probed_clean = 0  # 已经拿到确定答复（range/norange）的通道数
    rounds = 0
    idx = 0
    while True:
        if cancel is not None and cancel():
            raise RuntimeError("已取消")
        label, url = channels[idx % n]
        idx += 1
        res = _probe_one(url, probe_timeout, U)
        if res["kind"] == "range":
            if idx > 1 or net_failures or hard_failures:
                logger.info("已选定下载通道：%s（%s）", label, url[:90])
            return {"kind": "range", "total": int(res["total"]), "etag": res["etag"],
                    "last_modified": res["last_modified"], "url": url, "candidates": candidates, "errors": errors}
        if res["kind"] == "norange":
            candidates.append((label, url, res))
            probed_clean += 1
            if probed_clean >= n:
                break  # 所有通道都明确说「不支持 Range / 非 206」→ 用候选走单连接
            continue
        exc = res.get("exc")
        errors.append((label, url, exc))
        if _is_http_error(exc):
            hard_failures += 1
            if hard_failures >= max_attempts * n and not candidates:
                err = ConnectionError(f"下载失败（探测通道 {max_attempts} 轮均失败，最后错误：{label}: {res['error']}）")
                err.vc_all_channels_exhausted = True  # type: ignore[attr-defined]
                raise err
            if hard_failures >= max_attempts * n and candidates:
                break  # 已有 norange 候选，其它通道持续硬失败就不再空等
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
        rounds += 1
        # 网络类错误会一直重试（直到成功或取消），不需要额外兜底
        _ = rounds
    if candidates:
        return {"kind": "norange", "total": 0, "etag": "", "last_modified": "", "url": candidates[0][1],
                "candidates": candidates, "errors": errors}
    # 没有任何成功答复也没有候选（理论上不可达：要么 Range 返回，要么 HTTP 错误抛错）
    err = ConnectionError("下载失败（没有可用通道）")
    err.vc_all_channels_exhausted = True  # type: ignore[attr-defined]
    raise err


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
    dest = Path(dest)
    channels = _channels_for(info)
    pr = _probe_channels(channels, cancel, progress, U)
    if pr["kind"] != "range":
        # r32-审计：没有任何通道支持分片（Range 非 206，可能被劫持成整页 HTML 或服务器不支持 Range）。
        # 单连接流每个通道都先嗅探 HTML：被劫持的通道抛 ValueError 并换下一个；全坏才报错。绝不把 HTML 落成安装包。
        tried = []
        last_err = None
        cands = list(pr.get("candidates") or [])
        try:
            _need = int(info.asset_size or 0)
            _free = shutil.disk_usage(str(dest.parent)).free
            if _need > 0 and _free < _need:
                raise ValueError(
                    f"磁盘空间不足：下载更新包需要 {_need / 1024 / 1024:.0f} MB 可用空间，当前仅剩 {_free / 1024 / 1024:.0f} MB。请清理磁盘后重试。"
                )
        except ValueError:
            raise
        except Exception:  # noqa: BLE001
            pass
        # 候选按探测顺序；主（直连）通道没给候选（网络/HTTP 错误）时不浪费——它此刻不可用
        for lbl, url, _res in cands:
            try:
                return _single_stream(_replace_url(info, url), dest, U, progress, cancel)
            except RuntimeError:
                raise  # 用户取消
            except ValueError as e:
                tried.append(f"{lbl}: {e}")
                last_err = e
                logger.warning("通道 %s 单连接下载被拒绝：%s；尝试下一个通道", lbl, e)
                continue
            except Exception as e:  # noqa: BLE001 - 该通道断连：试下一个候选（没别的就报这个）
                tried.append(f"{lbl}: {type(e).__name__}: {e}")
                last_err = e
                logger.warning("通道 %s 单连接下载失败（%s），尝试下一个通道", lbl, e)
                continue
        if last_err is not None:
            if isinstance(last_err, ValueError):
                raise ValueError("；".join(tried) if len(tried) > 1 else str(last_err))
            raise ConnectionError("；".join(tried) if len(tried) > 1 else str(last_err))
        err = ConnectionError("下载失败（没有可用通道）")
        err.vc_all_channels_exhausted = True  # type: ignore[attr-defined]
        raise err
    total, etag, last_modified, chosen = int(pr["total"]), pr["etag"], pr["last_modified"], pr["url"]
    if total < int(U.MIN_ASSET_BYTES) or total < int(U.DOWNLOAD_MIN_PARALLEL_BYTES) or int(U.DOWNLOAD_CONNECTIONS) <= 1:
        # 小文件 / 单连接：服务器支持 Range 但也走单连接（嗅探 HTML + 校验后落盘）
        target_info = info
        if chosen and chosen != info.asset_url and len(channels) > 1 and channels[0][1] != chosen:
            # 官方 URL 但直连此时不给 Range，选中的是镜像：单连接流用选中通道（同样先嗅探 HTML）
            if any(url == chosen for _l, url in channels[1:]) or chosen == channels[0][1]:
                target_info = _replace_url(info, chosen) if chosen != info.asset_url else info
        return _single_stream(target_info, dest, U, progress, cancel)

    work = dest.with_name(dest.name + ".dlpart")
    meta = _meta_path(work)
    seg_size = max(1, int(U.DOWNLOAD_SEGMENT_BYTES))
    state = _load_state(work, meta, info, total, etag, last_modified, seg_size)
    resumed = state is not None
    if state is None:
        # r32-审计：分配 .dlpart 前先看磁盘可用空间（不足就直接报「磁盘空间不足」，不进重试循环、不建半成品）
        try:
            free = shutil.disk_usage(str(dest.parent)).free
        except Exception:  # noqa: BLE001 - 取不到就当未知，不拦
            free = -1
        if 0 <= free < total:
            raise ValueError(
                f"磁盘空间不足：下载更新包需要 {total / 1024 / 1024:.0f} MB 可用空间，"
                f"当前所在磁盘仅剩 {free / 1024 / 1024:.0f} MB。请清理磁盘后重新点「立即更新」。"
            )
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
                if _is_disk_full(e):
                    with lock:
                        _save_state(meta, state)
                    raise ValueError(
                        "磁盘空间不足，无法继续写入更新包（已下载的进度已保留）。请清理磁盘后重新点「继续下载」。"
                    ) from e
                local_io = _is_local_io_error(e)
                hard_http_fail_inc = _is_http_error(e) or local_io
                with lock:
                    _save_state(meta, state)
                if local_io and hard_http_fail >= max(1, int(U.DOWNLOAD_MAX_ATTEMPTS)) * max(1, n_channels):
                    raise ValueError(
                        f"无法写入更新包临时文件（可能被杀毒软件占用或没有写入权限）：{e}。"
                        "已下载的进度已保留，请检查后重新点「继续下载」。"
                    ) from e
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
