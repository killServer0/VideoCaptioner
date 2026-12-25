"""r7：崩溃看门狗（独立进程）。

GUI 进程启动时用 ``spawn_watchdog(parent_pid, app_exe)`` 拉起一个独立的看门狗进程：

    videocaptioner-cli.exe watchdog --parent-pid <pid> --app-exe <exe> [--no-resume]

看门狗轮询父进程：父进程退出码为 0 视为正常退出（不重启）；非 0（崩溃 / 被强杀）
且任务日志里仍有 running 任务、且最近重启次数未超上限时，重新拉起 GUI 并带
``--resume-job <id>`` 让它继续未完成的任务。
r13：看门狗与父进程同生命周期——不再有 12 小时上限，父进程活着就一直守着；
父进程退出后看着门狗完成“清理孤儿 + 决定是否重启”后自行退出。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

from videocaptioner.core.utils import job_journal
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("watchdog")

WATCHDOG_CLI_MODULE = "videocaptioner.cli.main"
# r13：默认不设上限（与父进程同生命周期）。仅测试/特殊场景可显式传 max_seconds 限制。
WATCHDOG_MAX_SECONDS: Optional[float] = None

# r9：GUI 被硬杀（崩溃 / 任务管理器结束进程）时，它启动的 ffmpeg、faster-whisper 等子进程不会随之退出，
# 会变成孤儿继续写输出文件、占着显存。看门狗在重新拉起 GUI 之前先把这些孤儿清理掉，否则续跑时：
#   * 转录阶段：孤儿 faster-whisper 仍占着几 GB 显存 → 新进程可能 OOM，且两个进程同时写同一路径；
#   * 合成阶段：孤儿 ffmpeg 与新拉起的 ffmpeg 同时写同一个输出 mp4 → 输出损坏。
_ORPHAN_HELPER_NAMES = (
    "ffmpeg.exe",
    "ffprobe.exe",
    "faster-whisper-xxl.exe",
    "faster-whisper.exe",
    "whisper-cpp.exe",
    "whisper-faster.exe",
    "whisper-faster-xxl.exe",
    "main.exe",  # whisper.cpp 某些构建名
)


def _is_orphan_helper(name: str) -> bool:
    low = (name or "").strip().lower()
    return any(low == n or low.startswith("faster-whisper") or low.startswith("whisper-") for n in _ORPHAN_HELPER_NAMES)


def _collect_worker_descendants(parent_pid: int, tracked: Optional[dict] = None) -> List[int]:
    """找出（已退出的）GUI 进程留下的 ffmpeg / faster-whisper worker 进程 pid。

    父进程一死，``Process(parent_pid).children()`` 就不能用了，所以有两条来源：
    1. 看门狗轮询期间记录下来的子进程 ``{pid: create_time}``（tracked）；
    2. 全量扫描进程表，按 ppid 关系从 parent_pid 向下做 BFS（Windows 上父进程死后子进程的
       ppid 仍指向原父 pid；孙进程经子进程可达）。命中白名单工具名的才收集。
    """
    import psutil

    me = os.getpid()
    found: dict = {}
    # 1) 轮询期间见过的直接/间接子进程
    for pid, created in (tracked or {}).items():
        if pid == me:
            continue
        try:
            p = psutil.Process(pid)
            if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
                continue
            if created is not None and abs(p.create_time() - float(created)) > 1.0:
                continue  # pid 已被复用
            if _is_orphan_helper(p.name()):
                found[pid] = p
        except Exception:  # noqa: BLE001
            continue
    # 2) 按 ppid 做 BFS
    try:
        table = {}
        for p in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
            try:
                info = p.info
                if info.get("pid") == me:
                    continue
                table.setdefault(info.get("ppid"), []).append(info)
            except Exception:  # noqa: BLE001
                continue
        queue = [parent_pid]
        seen = {parent_pid, me}
        while queue:
            cur = queue.pop(0)
            for info in table.get(cur, []):
                pid = info.get("pid")
                if pid in seen:
                    continue
                seen.add(pid)
                queue.append(pid)
                if _is_orphan_helper(info.get("name") or "") and pid not in found:
                    try:
                        p = psutil.Process(pid)
                        created = info.get("create_time")
                        if created is not None and abs(p.create_time() - float(created)) > 1.0:
                            continue
                        found[pid] = p
                    except Exception:  # noqa: BLE001
                        continue
    except Exception:  # noqa: BLE001
        logger.debug("枚举进程表失败", exc_info=True)
    return list(found.values())


def cleanup_orphan_helpers(
    parent_pid: int, tracked: Optional[dict] = None, wait_seconds: float = 2.0
) -> List[int]:
    """终止已崩溃 GUI 留下的 ffmpeg / faster-whisper 等 worker 子进程，返回被清理的 pid 列表。

    只碰白名单里的工具进程；看门狗自己（os.getpid()）绝不会被终止。任何异常只记日志。
    ``tracked`` 是看门狗轮询时记录的子进程快照 ``{pid: create_time}``。
    """
    killed: List[int] = []
    try:
        victims = _collect_worker_descendants(parent_pid, tracked)
    except Exception:  # noqa: BLE001
        logger.debug("收集孤儿进程失败", exc_info=True)
        return killed
    for child in victims:
        try:
            logger.info("清理崩溃进程遗留的子进程 pid=%s (%s)", child.pid, child.name())
            child.terminate()
            killed.append(child.pid)
        except Exception:  # noqa: BLE001
            try:
                child.kill()
                killed.append(child.pid)
            except Exception:  # noqa: BLE001
                logger.debug("清理孤儿进程失败 pid=%s", getattr(child, "pid", "?"), exc_info=True)
    if victims:
        deadline = time.monotonic() + max(0.1, float(wait_seconds))
        for child in victims:
            remaining = max(0.05, deadline - time.monotonic())
            try:
                child.wait(timeout=remaining)
            except Exception:  # noqa: BLE001
                try:
                    child.kill()
                except Exception:  # noqa: BLE001
                    pass
    return killed


def watchdog_pid_path(pid_file_name: str = "watchdog.pid") -> Path:
    from videocaptioner.config import APPDATA_PATH

    return Path(APPDATA_PATH) / "jobs" / pid_file_name


def _pid_file_alive(pid: int) -> bool:
    try:
        import psutil

        if not psutil.pid_exists(pid):
            return False
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return False
        cmdline = " ".join(proc.cmdline()).lower()
        return "watchdog" in cmdline
    except Exception:  # noqa: BLE001
        return False


def is_watchdog_running() -> bool:
    """读 pid 文件检查看门狗是否存活（命令行里必须含 watchdog，防 pid 复用误判）。"""
    path = watchdog_pid_path()
    try:
        if not path.exists():
            return False
        text = path.read_text(encoding="utf-8").strip()
        if not text.isdigit():
            return False
        pid = int(text)
        if pid == os.getpid():
            return False
        return _pid_file_alive(pid)
    except Exception:  # noqa: BLE001
        return False


def _write_pid_file(pid: int, pid_file_name: str = "watchdog.pid") -> None:
    path = watchdog_pid_path(pid_file_name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(pid), encoding="utf-8")
    except Exception:  # noqa: BLE001
        logger.debug("写看门狗 pid 文件失败", exc_info=True)


def watchdog_exe(app_exe: str) -> str:
    """看门狗实际用哪个可执行文件：冻结态优先同目录 console 版 videocaptioner-cli.exe。"""
    if getattr(sys, "frozen", False):
        cli = str(Path(app_exe).resolve().parent / "videocaptioner-cli.exe")
        if os.path.exists(cli):
            return cli
        return app_exe
    return sys.executable


def build_watchdog_command(
    parent_pid: int,
    app_exe: str,
    resume: bool = True,
    jobs_mode: str = "gui",
    pid_file_name: Optional[str] = None,
) -> List[str]:
    """构造看门狗启动命令（冻结态用 console 版 cli exe；源码态用 python -m）。"""
    if getattr(sys, "frozen", False):
        exe = watchdog_exe(app_exe)
        cmd = [exe, "watchdog", "--parent-pid", str(parent_pid), "--app-exe", app_exe]
    else:
        cmd = [
            sys.executable,
            "-m",
            WATCHDOG_CLI_MODULE,
            "watchdog",
            "--parent-pid",
            str(parent_pid),
            "--app-exe",
            app_exe,
        ]
    if not resume:
        cmd.append("--no-resume")
    # r10：CLI 进程也由看门狗守护——用 --jobs cli 让它只恢复 CLI 任务，pid 文件按 CLI 进程独立
    if jobs_mode == "cli":
        cmd += ["--jobs", "cli"]
        if pid_file_name:
            cmd += ["--pid-file", pid_file_name]
    return cmd


def relaunch_command(
    app_exe: str,
    resume_job_id: Optional[str] = None,
    resume_prefix: Optional[List[str]] = None,
) -> List[str]:
    """重启 GUI/CLI 的命令。

    冻结态直接启动 exe；源码态用 python -m videocaptioner.gui_entry。
    r10：``resume_prefix`` 非空时用它作为命令前缀（CLI 任务在 payload 里保存了原始命令），
    再追加 ``--resume-job <id>``。
    """
    if resume_prefix:
        cmd = list(resume_prefix)
    elif getattr(sys, "frozen", False):
        cmd = [app_exe]
    else:
        cmd = [sys.executable, "-m", "videocaptioner.gui_entry"]
    if resume_job_id:
        cmd += ["--resume-job", resume_job_id]
    return cmd


def _detach_flags() -> int:
    if os.name != "nt":
        return 0
    # DETACHED_PROCESS 与 CREATE_NO_WINDOW 互斥，二者只取其一（stdout/stderr 已重定向到 DEVNULL）
    return (
        getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    )


def spawn_watchdog(
    parent_pid: int,
    app_exe: str,
    resume: bool = True,
    jobs_mode: str = "gui",
    pid_file_name: str = "watchdog.pid",
) -> Optional[int]:
    """分离启动看门狗，返回其 pid；已有看门狗或失败返回 None（失败只记日志）。

    GUI 用默认 ``jobs_mode='gui'``（单例，由 watchdog.pid 去重）；CLI 传 ``jobs_mode='cli'``
    与独立的 pid 文件名（每个 CLI 进程一个看门狗，互不覆盖）。
    """
    try:
        if jobs_mode != "cli" and is_watchdog_running():
            logger.info("看门狗已在运行，不重复启动")
            return None
        cmd = build_watchdog_command(parent_pid, app_exe, resume=resume, jobs_mode=jobs_mode, pid_file_name=pid_file_name)
        kwargs: dict = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "stdin": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = _detach_flags()
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
        _write_pid_file(proc.pid, pid_file_name)
        logger.info("已启动崩溃看门狗 pid=%s: %s", proc.pid, cmd)
        return proc.pid
    except Exception:  # noqa: BLE001
        logger.exception("启动崩溃看门狗失败")
        return None


def _exit_code_of(proc) -> Optional[int]:  # type: ignore[no-untyped-def]
    """取已退出父进程的退出码；拿不到返回 None。"""
    try:
        code = proc.wait(timeout=1)
        return int(code) if code is not None else None
    except Exception:  # noqa: BLE001
        pass
    try:
        code = proc.returncode  # type: ignore[attr-defined]
        if code is not None:
            return int(code)
    except Exception:  # noqa: BLE001
        pass
    try:
        status = proc.status()  # type: ignore[attr-defined]
        import psutil

        if status == psutil.STATUS_ZOMBIE:
            return -1
    except Exception:  # noqa: BLE001
        pass
    return None


def run_watchdog(
    parent_pid: int,
    app_exe: str,
    resume: bool = True,
    poll_seconds: float = 1.0,
    max_seconds: Optional[float] = WATCHDOG_MAX_SECONDS,
    jobs_mode: str = "gui",
    pid_file_name: str = "watchdog.pid",
) -> int:
    """看门狗主循环（阻塞，给 CLI 子命令用）。

    返回 0：父进程正常退出（退出码 0）或超时；1：父进程异常退出但未重启/无需重启。

    r13：``max_seconds`` 默认 ``None`` 表示不限制监视时长——父进程活多久就守多久（同生命周期）；
    只有调用方显式传入正数时才在超过该秒数后退出（供测试/特例使用）。
    """
    started = time.monotonic()
    try:
        import psutil

        if psutil.pid_exists(parent_pid):
            proc = psutil.Process(parent_pid)
        else:
            logger.info("看门狗启动时父进程 %s 已不在，结束", parent_pid)
            return 0
    except Exception as e:  # noqa: BLE001
        logger.warning("看门狗无法附着父进程 %s：%s", parent_pid, e)
        return 0

    logger.info("看门狗开始监视 pid=%s（resume=%s）", parent_pid, resume)
    tracked: dict = {}

    def _remember_children() -> None:
        """轮询时记录 GUI 的子进程（pid → create_time），父进程死后才能找到它们。"""
        try:
            for child in proc.children(recursive=True):
                try:
                    tracked[child.pid] = child.create_time()
                except Exception:  # noqa: BLE001
                    tracked[child.pid] = None
        except Exception:  # noqa: BLE001
            pass

    while True:
        if max_seconds is not None and time.monotonic() - started > max_seconds:
            logger.info("看门狗达到调用方指定的最长监视时间 %.1f 秒，退出", float(max_seconds))
            return 0
        try:
            alive = proc.is_running() and _exit_code_of(proc) is None
        except Exception:  # noqa: BLE001 - 进程不存在等
            alive = False
        if alive:
            _remember_children()
            time.sleep(poll_seconds)
            continue
        _remember_children()
        code = _exit_code_of(proc)
        if code is None:
            code = -1
        logger.info("父进程已退出，exit code=%s", code)
        if code == 0:
            if jobs_mode == "cli":
                # r10：CLI 正常结束（含任务失败返回非 0）时会先把任务 finish_job；退出码 0 且没有
                # 挂起的 CLI 任务就是正常结束（全局 clean_exit 属于 GUI，不参与 CLI 判定）。
                pass
            else:
                # 退出码 0：只有任务日志也记录为「正常退出」才算正常；否则仍按异常处理（可能崩溃在 0 退出路径上）
                try:
                    clean = job_journal.was_clean_exit()
                except Exception:  # noqa: BLE001
                    clean = True
                if clean:
                    return 0
                logger.warning("父进程退出码为 0，但任务日志未标记正常退出 → 按异常退出处理")
        if not resume:
            logger.info("--no-resume：不自动重启")
            return 1
        # r10：GUI 看门狗只看 GUI 的 single/batch 任务；CLI 看门狗只看 CLI 任务
        if jobs_mode == "cli":
            kinds = [job_journal.KIND_CLI]
        else:
            kinds = [job_journal.KIND_SINGLE, job_journal.KIND_BATCH]
        try:
            pending = job_journal.pending_jobs(kinds=kinds)
        except Exception:  # noqa: BLE001
            pending = []
        if not pending:
            logger.info("没有未完成任务，不重启")
            if jobs_mode == "cli":
                _clear_own_pid_file(pid_file_name)
            return 0
        # r9：先清理崩溃 GUI 留下的 ffmpeg / faster-whisper 孤儿，避免与续跑的新进程抢显存 / 抢输出文件
        try:
            killed = cleanup_orphan_helpers(parent_pid, tracked)
            if killed:
                logger.info("已清理 %d 个崩溃遗留的 worker 子进程：%s", len(killed), killed)
        except Exception as e:  # noqa: BLE001
            logger.debug("清理孤儿进程异常（继续重启）：%s", e)
        # r10：按任务单独计数（每个任务 10 分钟内最多自动重启 5 次），不是所有任务共用次数
        eligible = []
        for candidate in pending:
            try:
                if job_journal.should_auto_restart(
                    max_attempts=job_journal.MAX_AUTO_RESTARTS,
                    window_seconds=job_journal.RESTART_WINDOW_SECONDS,
                    job_id=candidate.id,
                ):
                    eligible.append(candidate)
                else:
                    # r10：该任务自己的预算已用满 → 标记为 failed（不再续跑），其它任务仍各自重启
                    logger.warning(
                        "任务 %s 最近 %d 秒内已达 %d 次崩溃重启上限，停止自动重启该任务",
                        candidate.id,
                        job_journal.RESTART_WINDOW_SECONDS,
                        job_journal.MAX_AUTO_RESTARTS,
                    )
                    try:
                        job_journal.finish_job(candidate.id, "failed")
                        job_journal.update_job(
                            candidate.id,
                            payload={"auto_restart_limit_reached": True},
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception("标记任务失败状态出错：%s", candidate.id)
            except Exception:  # noqa: BLE001
                logger.exception("读取任务重启次数失败：%s", candidate.id)
        if not eligible:
            logger.warning(
                "未完成任务在最近 %d 秒内各自已达到 %d 次崩溃重启上限，停止自动重启（防止崩溃循环）",
                job_journal.RESTART_WINDOW_SECONDS,
                job_journal.MAX_AUTO_RESTARTS,
            )
            return 1
        job = eligible[0]
        try:
            count = job_journal.register_restart_attempt(
                window_seconds=job_journal.RESTART_WINDOW_SECONDS, job_id=job.id
            )
            logger.info("任务 %s 最近 %d 秒内第 %d 次崩溃重启", job.id, job_journal.RESTART_WINDOW_SECONDS, count)
        except Exception:  # noqa: BLE001
            logger.exception("记录重启尝试失败")
        # r9：本看门狗即将退出，先把 watchdog.pid 里自己的记录清掉——否则新 GUI 启动时
        # is_watchdog_running() 可能读到这个即将退出的旧 pid，误以为看门狗还在而不拉起新的。
        _clear_own_pid_file(pid_file_name)
        try:
            resume_prefix = None
            if jobs_mode == "cli":
                prefix = (job.payload or {}).get("resume_command")
                if isinstance(prefix, list) and prefix and all(isinstance(x, str) for x in prefix):
                    resume_prefix = prefix
            cmd = relaunch_command(app_exe, job.id, resume_prefix=resume_prefix)
            kwargs: dict = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "stdin": subprocess.DEVNULL,
                "close_fds": True,
            }
            if os.name == "nt":
                kwargs["creationflags"] = _detach_flags()
            else:
                kwargs["start_new_session"] = True
            child = subprocess.Popen(cmd, **kwargs)
            logger.info("已自动重启：%s（续跑任务 %s）", cmd, job.id)
            # 看门狗职责完成：新 GUI 会重新拉起自己的看门狗并写入新的 watchdog.pid
            # （r9 修复：此前这里把新 GUI 的 pid 写进 watchdog.pid，导致 is_watchdog_running 短暂误判）
            logger.info("新 GUI 进程 pid=%s 已启动", getattr(child, "pid", "?"))
            return 0
        except Exception:  # noqa: BLE001
            logger.exception("自动重启失败")
            return 1


def _clear_own_pid_file(pid_file_name: str = "watchdog.pid") -> None:
    """r9：重启完成、本看门狗即将退出时，如果 watchdog.pid 里仍写着自己，就把文件清掉。

    否则新 GUI 启动时调用 ``is_watchdog_running()`` 可能读到一个刚退出（Windows 上短暂仍存在于进程表）
    的旧看门狗 pid，误以为看门狗还在而不再拉起新的——旧看门狗随后退出，新 GUI 就再也没有守护了。
    """
    try:
        path = watchdog_pid_path(pid_file_name)
        if path.exists() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        logger.debug("清理看门狗 pid 文件失败", exc_info=True)
