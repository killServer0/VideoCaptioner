"""r7：崩溃看门狗（独立进程）。

GUI 进程启动时用 ``spawn_watchdog(parent_pid, app_exe)`` 拉起一个独立的看门狗进程：

    videocaptioner-cli.exe watchdog --parent-pid <pid> --app-exe <exe> [--no-resume]

看门狗轮询父进程：父进程退出码为 0 视为正常退出（不重启）；非 0（崩溃 / 被强杀）
且任务日志里仍有 running 任务、且最近重启次数未超上限时，重新拉起 GUI 并带
``--resume-job <id>`` 让它继续未完成的任务。看门狗自身 12 小时后自动退出。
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
WATCHDOG_MAX_SECONDS = 12 * 3600


def watchdog_pid_path() -> Path:
    from videocaptioner.config import APPDATA_PATH

    return Path(APPDATA_PATH) / "jobs" / "watchdog.pid"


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


def _write_pid_file(pid: int) -> None:
    path = watchdog_pid_path()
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
    parent_pid: int, app_exe: str, resume: bool = True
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
    return cmd


def relaunch_command(app_exe: str, resume_job_id: Optional[str] = None) -> List[str]:
    """重启 GUI 的命令。冻结态直接启动 exe；源码态用 python -m videocaptioner.gui_entry。"""
    if getattr(sys, "frozen", False):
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


def spawn_watchdog(parent_pid: int, app_exe: str, resume: bool = True) -> Optional[int]:
    """分离启动看门狗，返回其 pid；已有看门狗或失败返回 None（失败只记日志）。"""
    try:
        if is_watchdog_running():
            logger.info("看门狗已在运行，不重复启动")
            return None
        cmd = build_watchdog_command(parent_pid, app_exe, resume=resume)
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
        _write_pid_file(proc.pid)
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
    max_seconds: float = WATCHDOG_MAX_SECONDS,
) -> int:
    """看门狗主循环（阻塞，给 CLI 子命令用）。

    返回 0：父进程正常退出（退出码 0）或超时；1：父进程异常退出但未重启/无需重启。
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
    while True:
        if time.monotonic() - started > max_seconds:
            logger.info("看门狗达到最长监视时间，退出")
            return 0
        try:
            alive = proc.is_running() and _exit_code_of(proc) is None
        except Exception:  # noqa: BLE001 - 进程不存在等
            alive = False
        if alive:
            time.sleep(poll_seconds)
            continue
        code = _exit_code_of(proc)
        if code is None:
            code = -1
        logger.info("父进程已退出，exit code=%s", code)
        if code == 0:
            return 0
        if not resume:
            logger.info("--no-resume：不自动重启")
            return 1
        try:
            pending = job_journal.pending_jobs()
        except Exception:  # noqa: BLE001
            pending = []
        if not pending:
            logger.info("没有未完成任务，不重启")
            return 0
        try:
            if not job_journal.should_auto_restart():
                logger.warning("最近崩溃重启次数过多，停止自动重启（防止崩溃循环）")
                return 1
            job_journal.register_restart_attempt()
        except Exception:  # noqa: BLE001
            logger.exception("记录重启尝试失败")
        job = pending[0]
        try:
            cmd = relaunch_command(app_exe, job.id)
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
            try:
                _write_pid_file(child.pid)
            except Exception:  # noqa: BLE001
                pass
            # 看门狗职责完成：新 GUI 会重新拉起自己的看门狗
            return 0
        except Exception:  # noqa: BLE001
            logger.exception("自动重启失败")
            return 1
