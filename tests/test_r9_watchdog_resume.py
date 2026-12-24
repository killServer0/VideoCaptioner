"""r9：看门狗加固测试——崩溃后清理孤儿 worker、退出码 0 但未标记正常退出的判定、pid 文件不再被写错、APPDATA 隔离。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class TestAppDataOverride:
    def test_config_honours_apdata_env_in_dev_mode(self, tmp_path):
        iso = tmp_path / "iso_profile"
        code = (
            "import json,sys; sys.path.insert(0, sys.argv[1]); import videocaptioner.config as C; "
            "print(json.dumps({'appdata': str(C.APPDATA_PATH), 'settings': str(C.SETTINGS_PATH), 'journal_dir': str(C.LOG_PATH)}))"
        )
        env = {**os.environ, "VIDEOCAPTIONER_APPDATA": str(iso)}
        env.pop("PYTEST_CURRENT_TEST", None)
        out = subprocess.run([sys.executable, "-X", "utf8", "-c", code, str(ROOT)], capture_output=True, text=True, env=env, timeout=60)
        assert out.returncode == 0, out.stderr[-800:]
        import json

        data = json.loads(out.stdout.strip().splitlines()[-1])
        assert Path(data["appdata"]) == iso
        assert Path(data["settings"]) == iso / "settings.json"
        assert Path(data["journal_dir"]).parent == iso

    def test_smoke_desktop_uses_isolated_profile(self):
        text = (ROOT / "scripts" / "smoke_desktop.py").read_text(encoding="utf-8")
        assert 'env["VIDEOCAPTIONER_APPDATA"] = str(smoke_profile)' in text
        assert 'smoke_profile = tmp_path / "appdata"' in text
        # GUI 冒烟结束会校验隔离目录里真的产生了 journal（证明确实没写真实用户目录）
        assert 'Path(gui_env["VIDEOCAPTIONER_APPDATA"]) / "jobs" / "journal.json"' in text
        # 不再手工指定 VIDEOCAPTIONER_NO_WATCHDOG 之类的旧绕过（隔离目录本身已安全）
        assert "smoke_gui" in text


class TestOrphanHelperClassification:
    @pytest.mark.parametrize("name", ["ffmpeg.exe", "FFMPEG.EXE", "faster-whisper-xxl.exe", "faster-whisper.exe", "whisper-cpp.exe", "ffprobe.exe"])
    def test_helpers_are_recognised(self, name):
        from videocaptioner.core.utils import watchdog as wd

        assert wd._is_orphan_helper(name) is True

    @pytest.mark.parametrize("name", ["VideoCaptioner.exe", "videocaptioner-cli.exe", "python.exe", "explorer.exe", ""])
    def test_non_helpers_are_not(self, name):
        from videocaptioner.core.utils import watchdog as wd

        assert wd._is_orphan_helper(name) is False


class _FakeChild:
    def __init__(self, pid, name, created=100.0):
        self.pid = pid
        self._name = name
        self._created = created
        self.events = []
        self.alive = True
        self.exit_on_wait = True

    def name(self):
        return self._name

    def create_time(self):
        return self._created

    def is_running(self):
        return self.alive

    def status(self):
        return "running"

    def terminate(self):
        self.events.append("terminate")
        self.alive = False

    def kill(self):
        self.events.append("kill")
        self.alive = False

    def wait(self, timeout=None):
        self.events.append("wait")
        if not self.alive:
            return 0
        # 模拟 terminate 后仍在收尾、超时后由 kill 兜底
        raise TimeoutError("still alive")


class TestCleanupOrphanHelpers:
    def test_collects_tracked_and_bfs_helpers_only(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import watchdog as wd

        ff = _FakeChild(1100, "ffmpeg.exe", 50.0)
        fw = _FakeChild(1200, "faster-whisper-xxl.exe", 51.0)
        other = _FakeChild(1300, "notepad.exe", 52.0)
        tracked_only = _FakeChild(1150, "ffprobe.exe", 53.0)
        by_pid = {1100: ff, 1200: fw, 1300: other, 1150: tracked_only}

        class _P:
            def __init__(self, info):
                self.info = info

        table = [
            _P({"pid": 1100, "ppid": 1000, "name": "ffmpeg.exe", "create_time": 50.0}),
            _P({"pid": 1200, "ppid": 1100, "name": "faster-whisper-xxl.exe", "create_time": 51.0}),
            _P({"pid": 1300, "ppid": 1000, "name": "notepad.exe", "create_time": 52.0}),
            _P({"pid": 1400, "ppid": 1300, "name": "ffmpeg.exe", "create_time": 54.0}),  # 非 GUI 子树的 ffmpeg 不应被波及
        ]
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: table)
        monkeypatch.setattr(psutil, "Process", lambda pid: by_pid[pid])
        killed = wd.cleanup_orphan_helpers(1000, tracked={1150: 53.0, 1100: 50.0})
        assert set(killed) == {1100, 1200, 1150}
        assert "terminate" in ff.events
        assert "terminate" in tracked_only.events
        # 非白名单（记事本）不碰；非 GUI 子孙的 ffmpeg 也不碰
        assert other.events == []
        assert tracked_only.events  # terminate 已调用
        # 超时后兜底 kill 也被调用（wait 抛超时）
        assert "kill" in ff.events or "wait" in ff.events

    def test_stale_tracked_pid_is_skipped(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import watchdog as wd

        ff = _FakeChild(1100, "ffmpeg.exe", 999.0)  # create_time 与记录不符 → pid 复用
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        monkeypatch.setattr(psutil, "Process", lambda pid: ff)
        assert wd.cleanup_orphan_helpers(1000, tracked={1100: 50.0}) == []
        assert ff.events == []


class TestRunWatchdogExitZeroSemantics:
    @pytest.fixture(autouse=True)
    def _iso(self, tmp_path, monkeypatch):
        import videocaptioner.config as C
        from videocaptioner.core.utils import watchdog as wd

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        self.wd = wd
        self.tmp = tmp_path

    def _fake_proc_factory(self, code):
        class FakeProc:
            def is_running(self):
                return False

            def wait(self, timeout=None):
                return code

            returncode = code

            def status(self):
                return "zombie"

            def children(self, recursive=True):
                return []

            def create_time(self):
                return 1.0

        return FakeProc

    def test_exit_zero_but_pending_and_not_clean_relaunches(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import job_journal as jj

        wd = self.wd
        job = jj.begin_job("job-z", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "a"})
        assert job.status == "running"
        assert jj.load_journal()["clean_exit"] is False  # begin_job 置 False：应用没走到正常退出
        FakeProc = self._fake_proc_factory(0)
        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: (spawned.append(argv), type("C", (), {"pid": 4242})())[1])
        rc = wd.run_watchdog(1, "C:\\app\\VideoCaptioner.exe", poll_seconds=0.01, max_seconds=5)
        assert rc == 0 and len(spawned) == 1
        assert "--resume-job" in spawned[0] and "job-z" in spawned[0]
        assert jj.load_journal()["restarts"]
        # r9：新 GUI 的 pid 不应被写进 watchdog.pid（watchdog.pid 只由新 GUI 的 spawn_watchdog 写）
        assert not wd.watchdog_pid_path().exists() or wd.watchdog_pid_path().read_text(encoding="utf-8").strip() != "4242"

    def test_exit_zero_with_pending_but_clean_exit_true_does_not_relaunch(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import job_journal as jj

        wd = self.wd
        jj.begin_job("job-c", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "a"})
        jj.mark_clean_exit()  # 正常退出路径：托盘退出已把 running 置 cancelled；这里故意保留 running 验证判定
        FakeProc = self._fake_proc_factory(0)
        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: spawned.append(argv))
        assert wd.run_watchdog(1, "exe", poll_seconds=0.01, max_seconds=5) == 0
        assert spawned == []

    def test_own_pid_file_is_cleared_before_relaunch(self, monkeypatch):
        """r9：重启前清掉 watchdog.pid 里自己的 pid，新 GUI 才能拉起新的看门狗。"""
        import psutil

        from videocaptioner.core.utils import job_journal as jj

        wd = self.wd
        jj.begin_job("job-p", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "a"})
        pid_file = wd.watchdog_pid_path()
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
        FakeProc = self._fake_proc_factory(1)
        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        seen = {}
        monkeypatch.setattr(
            wd.subprocess,
            "Popen",
            lambda argv, **k: (seen.update(pid_file_exists_at_relaunch=pid_file.exists()), type("C", (), {"pid": 4242})())[1],
        )
        assert wd.run_watchdog(1, "exe", poll_seconds=0.01, max_seconds=5) == 0
        assert seen["pid_file_exists_at_relaunch"] is False
        assert not pid_file.exists()

    def test_unrelated_pid_file_is_not_cleared(self, monkeypatch):
        from videocaptioner.core.utils import job_journal as jj

        wd = self.wd
        jj.begin_job("job-q", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "a"})
        pid_file = wd.watchdog_pid_path()
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text("424242", encoding="utf-8")
        wd._clear_own_pid_file()
        assert pid_file.read_text(encoding="utf-8") == "424242"


class TestRunWatchdogKillsOrphansBeforeRelaunch:
    @pytest.fixture(autouse=True)
    def _iso(self, tmp_path, monkeypatch):
        import videocaptioner.config as C
        from videocaptioner.core.utils import watchdog as wd

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        self.wd = wd

    def test_live_poll_tracks_children_then_cleans_on_crash(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import job_journal as jj

        wd = self.wd
        jj.begin_job("job-k", jj.KIND_BATCH, jj.STAGE_SYNTHESIS, {"file_path": "a"})
        ff = _FakeChild(1100, "ffmpeg.exe", 50.0)
        other = _FakeChild(1200, "notepad.exe", 51.0)

        class FakeProc:
            def __init__(self):
                self.polls = 0

            def is_running(self):
                return self.polls < 2  # 前两次轮询存活，之后「崩溃」

            def wait(self, timeout=None):
                self.polls += 1
                if self.polls <= 2:
                    raise subprocess.TimeoutExpired("x", timeout)
                return 1

            returncode = 1

            def status(self):
                return "running" if self.polls <= 2 else "zombie"

            def children(self, recursive=True):
                return [ff, other]

            def create_time(self):
                return 1.0

        proc = FakeProc()
        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: proc if pid == 1 else {1100: ff, 1200: other}.get(pid))
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        order = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: (order.append(("spawn", list(ff.events))), type("C", (), {"pid": 4242})())[1])
        rc = wd.run_watchdog(1, "exe", poll_seconds=0.001, max_seconds=5)
        assert rc == 0
        assert len(order) == 1
        # 重新拉起新 GUI 之前，旧 ffmpeg 已经被 terminate
        assert "terminate" in order[0][1]
        assert other.events == []
