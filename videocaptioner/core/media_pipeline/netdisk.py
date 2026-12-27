"""网盘下载适配层：百度（官方 CLI bdpan → BaiduPCS-Go → 官方 GUI 回退）与夸克（第三方私有接口，Cookie）。

设计目标（见 docs/decisions-media-pipeline.md 结论 6/11）：
* 每个平台有若干 ``Downloader`` 实现，按顺序尝试；某个抛 ``PipelineError`` 且
  ``kind != AUTH`` 时自动尝试下一档并记录原因；全部失败则把各级原因汇总抛出。
* 对上层只暴露 ``download(link, dest_dir, password=None, progress=None) -> Path``：
  返回实际落地文件的本地路径列表（单条链接可能下载到文件夹，则返回其顶层文件）。
* 所有下载实现必须可被测试替换（fetch 函数/命令构建函数分离，纯逻辑可单测）。

夸克私有接口实现参考开源项目 Cp0204/quark-auto-save（AGPL-3.0）的 API 用法：
``sharepage/token`` → ``sharepage/detail``（取 fid / share_fid_token）→ 建临时目录 →
``sharepage/save``（转存）→ 轮询 ``task`` → ``file/download`` 取直链 → 多线程 Range
下载 → 清理（调用 ``file/delete`` 移入回收站，本实现默认不自动删，留给人工/开关）。
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from ..utils.logger import setup_logger
from .models import ErrorKind, Netdisk, PipelineError
from .secrets import QUARK_COOKIE, get_secret
from .tool_finder import find_baidupcs_go, find_bdpan

logger = setup_logger("media_pipeline.netdisk")

ProgressCb = Optional[Callable[[int, str], None]]
CancelFn = Callable[[], bool]
NOOP_CANCEL: CancelFn = lambda: False  # noqa: E731

# 夸克/百度下载方式
METHOD_AUTO = "auto"
METHOD_OFFICIAL = "official"
METHOD_THIRD_PARTY = "third_party"
METHOD_OFFICIAL_GUI = "official_gui"


def _emit(progress: ProgressCb, pct: int, msg: str) -> None:
    if progress:
        try:
            progress(pct, msg)
        except Exception:  # noqa: BLE001
            logger.exception("progress callback failed")


def run_cmd_with_cancel(cmd: List[str], cancel: CancelFn = NOOP_CANCEL, timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    """运行外部命令（不经过 shell），每 0.3s 查取消并终止进程。"""
    creation = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creation,
    )
    start = time.monotonic()
    while True:
        if cancel():
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            raise PipelineError("已取消", ErrorKind.FAILED)
        try:
            out, err = proc.communicate(timeout=0.3)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            if timeout is not None and time.monotonic() - start > timeout:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                raise PipelineError(f"命令超时（>{timeout}s）：{cmd[0]}")
            continue


class Downloader:
    name = "base"
    netdisk: Netdisk = Netdisk.BAIDU

    def download(self, link, dest_dir: Path, password: Optional[str] = None, progress: ProgressCb = None, cancel: CancelFn = NOOP_CANCEL) -> List[Path]:
        raise NotImplementedError


# ----------------------------------------------------------------------------- 百度

def _bdpan_error_payload(text: str) -> dict:
    """从 bdpan 的 JSON 输出里取出错误结构（{code, data:{status, message}, error}）；不是 JSON 返回 {}。"""
    import json

    t = (text or "").strip()
    if not t:
        return {}
    # stdout+stderr 可能混在一起：找第一个 '{' 起尝试解析
    start = t.find("{")
    while start != -1:
        try:
            obj = json.loads(t[start:])
            if isinstance(obj, dict) and ("error" in obj or "data" in obj or "code" in obj):
                return obj
        except Exception:  # noqa: BLE001
            pass
        start = t.find("{", start + 1)
    return {}


def _classify_bdpan_failure(text: str) -> ErrorKind:
    """把 bdpan 的失败输出归类。真实输出为 JSON（code/data.status/message/error），实测：
    ``{"code":2,"data":{"status":"confirmation_required"|"authorization_required",...}}``（退出码 1）。
    """
    payload = _bdpan_error_payload(text)
    if payload:
        data = payload.get("data") or {}
        status = str(data.get("status") or "").lower()
        msg = str(payload.get("error") or data.get("message") or "")
        if status in ("confirmation_required", "authorization_required", "unauthorized", "unauthenticated", "not_logged_in", "login_required", "token_expired") or "授权" in msg or "登录" in msg:
            return ErrorKind.AUTH
        if status in ("rate_limited", "too_many_requests") or any(k in msg for k in ("访问受限", "限制", "频繁", "风控")):
            return ErrorKind.RATE_LIMITED
        if status in ("unavailable", "not_found", "expired", "invalid") or any(k in msg for k in ("失效", "不存在", "已取消", "已删除")):
            return ErrorKind.UNAVAILABLE
        return ErrorKind.FAILED
    low = (text or "").lower()
    if any(k in low for k in ("未登录", "login", "token", "401", "unauthorized", "过期", "授权")) or "confirmation_required" in low or "authorization_required" in low:
        return ErrorKind.AUTH
    if any(k in low for k in ("访问受限", "限制", "频繁", "429", "too many", "风控")):
        return ErrorKind.RATE_LIMITED
    if any(k in text for k in ("失效", "不存在", "已取消", "已删除")) or "404" in low:
        return ErrorKind.UNAVAILABLE
    return ErrorKind.FAILED


def _summarize_bdpan_failure(text: str) -> str:
    """把 bdpan 的失败输出压缩成一句话（JSON 的 error 字段；截断过长的安全须知原文）。"""
    payload = _bdpan_error_payload(text)
    if payload:
        data = payload.get("data") or {}
        msg = str(payload.get("error") or data.get("message") or "").strip()
        status = str(data.get("status") or "")
        first = msg.splitlines()[0] if msg else ""
        if status == "confirmation_required":
            return "需要完成百度网盘授权（bdpan 提示先确认安全须知）"
        if status == "authorization_required":
            return "尚未完成百度网盘授权（需要打开授权链接并用百度账号确认）"
        return f"{first[:180]}（status={status or payload.get('code')}）" if first else f"bdpan code={payload.get('code')}"
    t = (text or "").strip()
    return t[-300:] if t else "无输出"


class BDPanCLIDownloader(Downloader):
    """百度官方 CLI bdpan（OAuth，自动转存到 /apps/bdpan/ 后下载）。

    实测（bdpan 3.9.0，2026-12-27）：
    * ``bdpan download <分享链接> <本地目录> --json`` 是有效命令；未授权时退出码 1，stdout 为
      ``{"code":2,"data":{"status":"confirmation_required"|"authorization_required",...}}``；
    * 授权要先用 ``bdpan login --json --no-check-update --auth-confirmed`` 发起（会等到用户在浏览器/
      手机完成确认后输出授权结果 JSON），不能代替用户点授权。
    """

    name = "bdpan(官方 CLI)"
    netdisk = Netdisk.BAIDU

    def __init__(self, exe: Optional[str] = None):
        self.exe = exe or find_bdpan()

    def build_command(self, link, dest_dir: Path, password: Optional[str]) -> List[str]:
        assert self.exe
        cmd = [self.exe, "download", link.canonical_url(), str(dest_dir), "--json", "--no-check-update"]
        if password and not link.pwd:
            cmd += ["-p", password]
        return cmd

    def download(self, link, dest_dir: Path, password=None, progress=None, cancel=NOOP_CANCEL) -> List[Path]:
        if not self.exe:
            raise PipelineError("未安装百度官方 CLI bdpan", ErrorKind.TOOL_MISSING)
        dest_dir.mkdir(parents=True, exist_ok=True)
        _emit(progress, 5, f"bdpan 下载：{link.share_id}")
        proc = run_cmd_with_cancel(self.build_command(link, dest_dir, password), cancel)
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            raise PipelineError(f"bdpan 失败：{_summarize_bdpan_failure(out)}", _classify_bdpan_failure(out))
        files = sorted(p for p in dest_dir.iterdir())
        if not files:
            raise PipelineError(f"bdpan 未产出文件：{_summarize_bdpan_failure(out)}")
        _emit(progress, 100, "bdpan 下载完成")
        return files


def _pcs_not_logged_in(text: str) -> bool:
    """BaiduPCS-Go 的「未登录」特征（实测未登录时 transfer 打印 ``错误码-12``，ls 打印 ``请重新登录``）。"""
    t = text or ""
    return any(k in t for k in ("请重新登录", "未登录", "登录失效", "错误码-12", "错误码 -12", "please login", "not logged in"))


class BaiduPCSGoDownloader(Downloader):
    """第三方 BaiduPCS-Go（v4.x：``transfer <link> <code> --download`` 转存并下载到配置目录）。

    实测（v4.0.2，2026-12-27，未登录、隔离 BAIDUPCS_GO_CONFIG_DIR）：
    * ``config set -savedir <dir>`` 退出码 0 并写入 pcs_config.json（savedir 已生效）；
    * ``who`` 输出 ``当前帐号 uid: 0, ...`` 表示未登录；
    * 未登录时 ``transfer`` 仍以退出码 0 结束、只在输出里打印 ``分享链接转存到网盘失败: ... 错误码-12``
      → 不能只看退出码，必须先查 who，再在「未产出文件」时按输出归类为 AUTH。
    """

    name = "BaiduPCS-Go(第三方)"
    netdisk = Netdisk.BAIDU

    def __init__(self, exe: Optional[str] = None):
        self.exe = exe or find_baidupcs_go()

    def build_commands(self, link, dest_dir: Path, password: Optional[str]) -> List[List[str]]:
        assert self.exe
        code = password or link.pwd or ""
        # 先把下载目录设到本次任务的目录，再转存（--download 下载到保存目录）
        return [
            [self.exe, "config", "set", "-savedir", str(dest_dir)],
            [self.exe, "transfer", link.canonical_url(), code, "--download"],
        ]

    def _login_state(self, cancel: CancelFn = NOOP_CANCEL) -> Optional[bool]:
        """查 ``who`` 判断是否已登录：uid 0 → 未登录；解析不出 → None（未知，继续跑）。"""
        if not self.exe:
            return False
        try:
            r = run_cmd_with_cancel([self.exe, "who"], cancel, timeout=20)
        except Exception:  # noqa: BLE001
            return None
        m = re.search(r"uid\s*[:：]\s*(\d+)", (r.stdout or "") + (r.stderr or ""))
        if not m:
            return None
        return int(m.group(1)) != 0

    def download(self, link, dest_dir: Path, password=None, progress=None, cancel=NOOP_CANCEL) -> List[Path]:
        if not self.exe:
            raise PipelineError("未安装 BaiduPCS-Go", ErrorKind.TOOL_MISSING)
        dest_dir.mkdir(parents=True, exist_ok=True)
        if self._login_state(cancel) is False:
            raise PipelineError("BaiduPCS-Go 未登录（请先用它登录百度账号：BaiduPCS-Go login -cookies=… 或 -bduss=…）", ErrorKind.AUTH)
        cmds = self.build_commands(link, dest_dir, password)
        _emit(progress, 5, f"BaiduPCS-Go：转存并下载 {link.share_id}")
        r1 = run_cmd_with_cancel(cmds[0], cancel)
        if r1.returncode != 0:
            raise PipelineError(f"BaiduPCS-Go config 失败：{(r1.stderr or r1.stdout or '')[-300:]}")
        r2 = run_cmd_with_cancel(cmds[1], cancel)
        out = (r2.stdout or "") + (r2.stderr or "")
        if r2.returncode != 0 or _pcs_not_logged_in(out):
            kind = ErrorKind.AUTH if _pcs_not_logged_in(out) else _classify_bdpan_failure(out)
            raise PipelineError(f"BaiduPCS-Go 失败：{out.strip()[-300:] or f'退出码 {r2.returncode}'}", kind)
        files = sorted(p for p in dest_dir.iterdir())
        if not files:
            raise PipelineError(f"BaiduPCS-Go 未产出文件：{out.strip()[-300:]}")
        _emit(progress, 100, "BaiduPCS-Go 下载完成")
        return files


class BaiduGUIFallback(Downloader):
    """最后兜底：把链接用系统浏览器打开，让官方客户端/网页接管；本层不自动下载。

    本层只负责「打开链接」并抛 UNAVAILABLE，由降级链汇总成「三档都失败」让该条任务失败。
    注意：页面上的「手动下完再继续」半自动流程**尚未实现**（没有 MANUAL_WAIT 状态、也没有继续按钮）；
    失败信息要如实这么写，别让用户去找不存在的按钮。
    """

    name = "官方 GUI 回退"
    netdisk = Netdisk.BAIDU
    manual = True

    def open_link(self, link) -> None:
        import webbrowser

        webbrowser.open(link.canonical_url())

    def download(self, link, dest_dir: Path, password=None, progress=None, cancel=NOOP_CANCEL) -> List[Path]:
        self.open_link(link)
        raise PipelineError(
            "已在浏览器打开该链接：请在百度网盘官方客户端里把它下载到本页的保存目录，然后点「开始处理」重新执行这条链接"
            "（目前没有「手动下完自动续跑」按钮）",
            ErrorKind.UNAVAILABLE,
        )


# ----------------------------------------------------------------------------- 夸克（第三方）

QUARK_BASE = "https://drive-pc.quark.cn"
QUARK_APP_BASE = "https://drive-m.quark.cn"
QUARK_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "quark-cloud-drive/3.14.2 Chrome/112.0.5615.165 Electron/24.1.3.8 Safari/537.36 Channel/pckk_other_ch"
)


class QuarkClient:
    """夸克网盘私有接口的最小封装（仅下载流程需要的接口）。"""

    def __init__(self, cookie: str, http=None, sleep: float = 0.5, ua: str = QUARK_UA):
        self.cookie = (cookie or "").strip()
        self.sleep = sleep
        if http is None:
            import requests

            http = requests
        self.http = http
        self.ua = ua
        self._session = None

    def _headers(self) -> dict:
        return {"cookie": self.cookie, "content-type": "application/json", "user-agent": self.ua}

    def _request(self, method: str, url: str, **kwargs):
        resp = self.http.request(method, url, headers=self._headers(), timeout=30, **kwargs)
        return resp

    def _json(self, resp, what: str) -> dict:
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise PipelineError(f"{what} 返回非 JSON（HTTP {getattr(resp, 'status_code', '?')}）") from exc
        msg = str(data.get("message", ""))
        code = data.get("code", 0)
        if code not in (0, None):
            low = msg.lower()
            http_status = int(getattr(resp, "status_code", 0) or 0) or int(data.get("status") or 0)
            # 实测：失效/不存在的分享 → HTTP 404，{"status":404,"code":41006,"message":"分享不存在"}
            if code == 41006 or http_status == 404 or any(k in msg for k in ("不存在", "已失效", "失效", "已取消", "已删除")):
                raise PipelineError(f"{what} 失败：{msg or code}", ErrorKind.UNAVAILABLE)
            if any(k in low for k in ("login", "登录", "token", "未授权", "未登录")) or http_status == 401 or code in (401, 31001, 23018):
                raise PipelineError(f"{what} 失败：{msg or code}", ErrorKind.AUTH)
            if any(k in low for k in ("频繁", "限制", "rate", "稍后")) or http_status == 429 or code in (429, 23025, 23026):
                raise PipelineError(f"{what} 失败：{msg or code}", ErrorKind.RATE_LIMITED)
            if code in (41008, 41010, 41011):
                raise PipelineError(f"{what} 失败：{msg or code}", ErrorKind.AUTH)  # 提取码错误/需要提取码
            raise PipelineError(f"{what} 失败：{msg or code}")
        return data

    def get_stoken(self, pwd_id: str, passcode: str = "") -> str:
        url = f"{QUARK_BASE}/1/clouddrive/share/sharepage/token"
        r = self._request("POST", url, params={"pr": "ucpro", "fr": "pc"}, json={"pwd_id": pwd_id, "passcode": passcode})
        data = self._json(r, "获取分享 token")
        st = (data.get("data") or {}).get("stoken")
        if not st:
            raise PipelineError(f"获取分享 token 失败：{data.get('message') or data}")
        return str(st)

    def get_share_detail(self, pwd_id: str, stoken: str, pdir_fid: str = "0") -> List[dict]:
        url = f"{QUARK_BASE}/1/clouddrive/share/sharepage/detail"
        merged: List[dict] = []
        page = 1
        while True:
            params = {
                "pr": "ucpro", "fr": "pc", "pwd_id": pwd_id, "stoken": stoken, "pdir_fid": pdir_fid,
                "force": "0", "_page": page, "_size": "50", "_fetch_banner": "0", "_fetch_share": "0",
                "_fetch_total": "1", "_sort": "file_type:asc,updated_at:desc", "ver": "2",
            }
            r = self._request("GET", url, params=params)
            data = self._json(r, "读取分享详情")
            items = ((data.get("data") or {}).get("list")) or []
            if not items:
                break
            merged += items
            total = int((data.get("metadata") or {}).get("_total") or 0)
            if len(merged) >= total:
                break
            page += 1
            if page > 200:
                break
        if not merged:
            raise PipelineError("分享链接内没有可下载的文件（或分享已失效）", ErrorKind.UNAVAILABLE)
        return merged

    def mkdir(self, dir_path: str) -> str:
        url = f"{QUARK_BASE}/1/clouddrive/file"
        r = self._request("POST", url, params={"pr": "ucpro", "fr": "pc", "uc_param_str": ""},
                          json={"pdir_fid": "0", "file_name": "", "dir_path": dir_path, "dir_init_lock": False})
        data = self._json(r, "创建临时目录")
        fid = (data.get("data") or {}).get("fid")
        if not fid:
            raise PipelineError(f"创建临时目录失败：{data.get('message') or data}")
        return str(fid)

    def save_share(self, fids: List[str], tokens: List[str], to_pdir_fid: str, pwd_id: str, stoken: str) -> str:
        url = f"{QUARK_BASE}/1/clouddrive/share/sharepage/save"
        params = {"pr": "ucpro", "fr": "pc", "uc_param_str": "", "app": "clouddrive",
                  "__dt": int(3000 + 60000), "__t": time.time()}
        payload = {"fid_list": fids, "fid_token_list": tokens, "to_pdir_fid": to_pdir_fid,
                   "pwd_id": pwd_id, "stoken": stoken, "pdir_fid": "0", "scene": "link"}
        r = self._request("POST", url, params=params, json=payload)
        data = self._json(r, "转存到临时目录")
        task_id = (data.get("data") or {}).get("task_id")
        if task_id:
            self.wait_task(str(task_id))
        return to_pdir_fid

    def wait_task(self, task_id: str, timeout: float = 120.0) -> None:
        url = f"{QUARK_BASE}/1/clouddrive/task"
        start = time.monotonic()
        retry = 0
        while True:
            r = self._request("GET", url, params={"pr": "ucpro", "fr": "pc", "uc_param_str": "", "task_id": task_id,
                                                 "retry_index": retry, "__t": time.time()})
            try:
                data = r.json()
            except Exception as exc:  # noqa: BLE001
                raise PipelineError("等待转存任务：返回非 JSON") from exc
            if data.get("status") != 200 or data.get("code") not in (0, None):
                raise PipelineError(f"转存任务失败：{data.get('message') or data.get('code')}")
            st = (data.get("data") or {}).get("status")
            if st == 2:
                return
            if st not in (0, 1, None) and st != 2 and time.monotonic() - start > timeout:
                raise PipelineError(f"转存任务超时（status={st}）")
            if time.monotonic() - start > timeout:
                raise PipelineError("转存任务超时")
            retry += 1
            time.sleep(self.sleep)

    def ls_dir(self, pdir_fid: str) -> List[dict]:
        url = f"{QUARK_BASE}/1/clouddrive/file/sort"
        merged: List[dict] = []
        page = 1
        while True:
            params = {"pr": "ucpro", "fr": "pc", "uc_param_str": "", "pdir_fid": pdir_fid, "_page": page,
                      "_size": "50", "_fetch_total": "1", "_fetch_sub_dirs": "0",
                      "_sort": "file_type:asc,updated_at:desc", "_fetch_full_path": 0,
                      "fetch_all_file": 1, "fetch_risk_file_name": 1}
            r = self._request("GET", url, params=params)
            data = self._json(r, "列出临时目录")
            items = ((data.get("data") or {}).get("list")) or []
            if not items:
                break
            merged += items
            total = int((data.get("metadata") or {}).get("_total") or 0)
            if len(merged) >= total:
                break
            page += 1
        return merged

    def get_download_urls(self, fids: List[str]) -> tuple[dict, str]:
        url = f"{QUARK_BASE}/1/clouddrive/file/download"
        r = self._request("POST", url, params={"pr": "ucpro", "fr": "pc", "uc_param_str": ""}, json={"fids": fids})
        data = self._json(r, "获取下载直链")
        try:
            set_cookie = r.cookies.get_dict()
        except Exception:  # noqa: BLE001
            set_cookie = {}
        cookie_str = "; ".join(f"{k}={v}" for k, v in set_cookie.items())
        return data, cookie_str


class QuarkThirdPartyDownloader(Downloader):
    """夸克第三方：Cookie → token → detail → 建临时目录 → 转存 → 直链 → 多线程下载。

    为便于测试：``http`` 可注入（requests 或假对象）；``download_file`` 可替换。
    """

    name = "夸克第三方(Cookie)"
    netdisk = Netdisk.QUARK

    def __init__(self, cookie: Optional[str] = None, http=None, client_cls=QuarkClient, chunk_size: int = 8 * 1024 * 1024, connections: int = 8):
        self.cookie = cookie if cookie is not None else (get_secret(QUARK_COOKIE) or "")
        self.http = http
        self.client_cls = client_cls
        self.chunk_size = chunk_size
        self.connections = connections
        self._threads: List[threading.Thread] = []

    def download(self, link, dest_dir: Path, password=None, progress=None, cancel=NOOP_CANCEL) -> List[Path]:
        if not self.cookie:
            raise PipelineError("未配置夸克网盘 Cookie（点「账号登录」粘贴浏览器 Cookie）", ErrorKind.AUTH)
        client = self.client_cls(self.cookie, http=self.http)
        dest_dir.mkdir(parents=True, exist_ok=True)
        _emit(progress, 3, "夸克：校验分享链接")
        stoken = client.get_stoken(link.share_id, password or link.pwd or "")
        items = client.get_share_detail(link.share_id, stoken)
        files = [it for it in items if not it.get("dir")]
        if not files:
            raise PipelineError("该夸克分享只含文件夹（暂不支持整文件夹递归转存，请改为具体文件链接）", ErrorKind.UNAVAILABLE)
        fids = [str(it["fid"]) for it in files]
        tokens = [str(it.get("share_fid_token", "")) for it in files]
        _emit(progress, 8, "夸克：创建临时目录并转存")
        temp_dir = f"/VideoCaptioner_tmp_{uuid.uuid4().hex[:8]}"
        to_fid = client.mkdir(temp_dir)
        client.save_share(fids, tokens, to_fid, link.share_id, stoken)
        # 列出转存后的文件（fid 已变，用目录列表重新拿）
        saved = client.ls_dir(to_fid)
        saved_files = [it for it in saved if not it.get("dir")]
        if not saved_files:
            saved_files = files  # 有些返回直接给原 fid 列表；容错
        targets = [str(it.get("fid") or "") for it in saved_files]
        _emit(progress, 15, f"夸克：{len(targets)} 个文件，开始下载")
        out: List[Path] = []
        total = len(targets)
        for idx, fid in enumerate(targets):
            if cancel():
                raise PipelineError("已取消")
            data, cookie_str = client.get_download_urls([fid])
            arr = (data.get("data") or {}).get("data") or (data.get("data") if isinstance(data.get("data"), list) else None) or []
            if not arr:
                raise PipelineError(f"获取直链失败：{data.get('message') or data}")
            item = arr[0]
            url = item.get("download_url") or item.get("url")
            if not url:
                raise PipelineError(f"直链为空：{item}")
            name = saved_files[idx].get("file_name") or item.get("file_name") or f"quark_{idx}"
            target = dest_dir / name
            base = int(15 + 80 * idx / max(1, total))
            self._fetch_file(url, target, lambda frac, i=idx: _emit(progress, int(base + (80 / max(1, total)) * frac), f"夸克：正在下载 {name}"), cancel)
            out.append(target)
        _emit(progress, 100, "夸克：下载完成")
        return out

    def _fetch_file(self, url: str, target: Path, progress=None, cancel: CancelFn = NOOP_CANCEL) -> Path:
        """单文件下载：先尝试 Range 多连接分片；服务器不支持 Range 则回退 urllib 单连接。"""
        import requests

        headers = {"user-agent": QUARK_UA}
        part = target.with_suffix(target.suffix + ".part")
        # 探测
        try:
            head = requests.head(url, headers=headers, timeout=30, allow_redirects=True)
            size = int(head.headers.get("Content-Length") or 0)
            accept_ranges = head.headers.get("Accept-Ranges", "") == "bytes"
        except Exception:  # noqa: BLE001
            size, accept_ranges = 0, False
        if not (size > 0 and accept_ranges and size > self.chunk_size):
            self._fetch_single(url, part, headers, progress, cancel)
            part.replace(target)
            return target
        # 分片并行
        ranges = []
        start = 0
        while start < size:
            end = min(start + self.chunk_size - 1, size - 1)
            ranges.append((start, end))
            start = end + 1
        with open(part, "wb") as fh:
            fh.truncate(size)
        done = [0] * len(ranges)
        errors: List[Exception] = []
        lock = threading.Lock()
        threads: List[threading.Thread] = []

        def worker(i: int, s: int, e: int) -> None:
            try:
                for attempt in range(4):
                    try:
                        with requests.get(url, headers={**headers, "Range": f"bytes={s}-{e}"}, stream=True, timeout=60) as r:
                            r.raise_for_status()
                            with lock:
                                fh_h = open(part, "r+b")
                            try:
                                fh_h.seek(s)
                                got = 0
                                for chunk in r.iter_content(1024 * 256):
                                    if cancel():
                                        raise PipelineError("已取消")
                                    if chunk:
                                        fh_h.write(chunk)
                                        got += len(chunk)
                            finally:
                                fh_h.close()
                            with lock:
                                done[i] = got
                            return
                    except PipelineError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        errors.append(exc)
                        time.sleep(0.5 * (attempt + 1))
                raise PipelineError(f"分片 {s}-{e} 下载失败")
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        for i, (s, e) in enumerate(ranges):
            t = threading.Thread(target=worker, args=(i, s, e), daemon=True)
            t.start()
            threads.append(t)
            if len(threads) >= self.connections:
                for t2 in threads:
                    t2.join()
                threads.clear()
            if cancel():
                raise PipelineError("已取消")
        for t in threads:
            t.join()
        if errors or sum(done) != size:
            raise PipelineError(f"下载不完整：{sum(done)}/{size} ({errors[-1] if errors else ''})")
        part.replace(target)
        return target

    def _fetch_single(self, url: str, part: Path, headers: dict, progress, cancel: CancelFn) -> None:
        import requests

        with requests.get(url, headers=headers, stream=True, timeout=60) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            with open(part, "wb") as fh:
                last = 0
                for chunk in r.iter_content(1024 * 256):
                    if cancel():
                        raise PipelineError("已取消")
                    if chunk:
                        fh.write(chunk)
                        got += len(chunk)
                        if progress and total:
                            pct = int(got * 100 / total)
                            if pct - last >= 1 or pct == 100:
                                last = pct
                                progress(pct, "")


# ----------------------------------------------------------------------------- 降级链

@dataclass
class AttemptLog:
    name: str
    ok: bool
    message: str = ""


class DownloadChain:
    """按顺序尝试多个 Downloader；返回 (files, attempts)。全部失败抛 PipelineError（含各级原因）。"""

    def __init__(self, downloaders: Iterable[Downloader]):
        self.downloaders = list(downloaders)

    def run(self, link, dest_dir: Path, password: Optional[str] = None, progress: ProgressCb = None, cancel: CancelFn = NOOP_CANCEL) -> tuple[List[Path], List[AttemptLog]]:
        attempts: List[AttemptLog] = []
        for dl in self.downloaders:
            if cancel():
                raise PipelineError("已取消")
            try:
                files = dl.download(link, dest_dir, password=password, progress=progress, cancel=cancel)
                attempts.append(AttemptLog(dl.name, True, f"{len(files)} 个文件"))
                return files, attempts
            except PipelineError as exc:
                attempts.append(AttemptLog(dl.name, False, exc.message))
                if exc.kind == ErrorKind.AUTH and dl is not self.downloaders[-1]:
                    # 鉴权失败：后续档大概率也依赖同一凭证，但仍继续（例如 bdpan 未登录 → 换 BaiduPCS-Go）
                    continue
                if dl is self.downloaders[-1]:
                    summary = "；".join(f"{a.name}: {a.message}" for a in attempts)
                    raise PipelineError(f"全部下载方式失败：{summary}", exc.kind) from exc
                continue
            except Exception as exc:  # noqa: BLE001
                attempts.append(AttemptLog(dl.name, False, str(exc)))
                if dl is self.downloaders[-1]:
                    summary = "；".join(f"{a.name}: {a.message}" for a in attempts)
                    raise PipelineError(f"全部下载方式失败：{summary}") from exc
        raise PipelineError("没有可用的下载方式")


def default_chain(netdisk: Netdisk, method: str = METHOD_AUTO, *, bdpan_exe=None, pcs_exe=None, quark_cookie: Optional[str] = None, http=None) -> DownloadChain:
    """按平台 + 方法构造降级链。

    * 百度 auto：bdpan（官方 CLI）→ BaiduPCS-Go（第三方）→ 官方 GUI 回退（手动）
    * 夸克 auto：第三方 Cookie 主路（官方夸克 CLI 未接入，多了一个 OAuth 层的复杂度，见决策记录）
    """
    if netdisk is Netdisk.BAIDU:
        official = BDPanCLIDownloader(exe=bdpan_exe)
        third = BaiduPCSGoDownloader(exe=pcs_exe)
        gui = BaiduGUIFallback()
        if method == METHOD_OFFICIAL:
            return DownloadChain([official])
        if method == METHOD_THIRD_PARTY:
            return DownloadChain([third])
        if method == METHOD_OFFICIAL_GUI:
            return DownloadChain([gui])
        return DownloadChain([official, third, gui])
    # 夸克
    third_q = QuarkThirdPartyDownloader(cookie=quark_cookie, http=http)
    if method in (METHOD_AUTO, METHOD_THIRD_PARTY):
        return DownloadChain([third_q])
    if method == METHOD_OFFICIAL or method == METHOD_OFFICIAL_GUI:
        # 官方 Node CLI 尚无稳定非交互下载接口；给出清晰错误而不是静默
        raise PipelineError("夸克官方 CLI 下载暂未接入（当前开放平台 CLI 以转存/管理为主），请选「第三方」或「自动」", ErrorKind.TOOL_MISSING)
    return DownloadChain([third_q])


__all__ = [
    "Downloader", "BDPanCLIDownloader", "BaiduPCSGoDownloader", "BaiduGUIFallback",
    "QuarkClient", "QuarkThirdPartyDownloader", "DownloadChain", "default_chain",
    "METHOD_AUTO", "METHOD_OFFICIAL", "METHOD_THIRD_PARTY", "METHOD_OFFICIAL_GUI",
    "run_cmd_with_cancel", "AttemptLog",
]
