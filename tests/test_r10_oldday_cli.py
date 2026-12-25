"""r10：旧日品牌（输出文件名/标题/安装器注释）、按任务防崩溃循环(5 次)、CLI 看门狗与日志续跑、CLI 读 GUI 同一套设置。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ============================================================================
# 1. 品牌：输出文件【旧日】、窗口标题旧日字幕助手、安装器注释
# ============================================================================
class TestOldDayBranding:
    def test_synthesis_output_uses_old_day_prefix(self, tmp_path):
        from videocaptioner.core.entities import SynthesisConfig
        from videocaptioner.ui.task_factory import TaskFactory

        video = tmp_path / "008.  第九课：双角色互动.mp4"
        subtitle = tmp_path / "sub.srt"
        task = TaskFactory.create_synthesis_task(str(video), str(subtitle))
        assert Path(task.output_path).name == "【旧日】008.  第九课：双角色互动.mp4"
        assert "卡卡" not in task.output_path
        assert isinstance(task.synthesis_config, SynthesisConfig)

    def test_main_window_title_uses_old_day_assistant(self):
        src = (ROOT / "videocaptioner" / "ui" / "view" / "main_window.py").read_text(encoding="utf-8")
        assert "旧日字幕助手 -- VideoCaptioner" in src
        assert "卡卡字幕助手 -- VideoCaptioner" not in src

    def test_installer_comments_use_old_day_assistant(self):
        iss = (ROOT / "scripts" / "installer.iss").read_text(encoding="utf-8")
        assert "旧日字幕助手" in iss
        assert "卡卡字幕助手" not in iss


# ============================================================================
# 2. 按任务的崩溃重启上限：每个任务最多 5 次（10 分钟窗口），互不挤占
# ============================================================================
class TestPerJobRestartLimit:
    @pytest.fixture(autouse=True)
    def _iso(self, tmp_path, monkeypatch):
        import videocaptioner.config as C
        from videocaptioner.core.utils import job_journal as jj

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        self.jj = jj

    def test_default_limit_is_five(self):
        assert self.jj.MAX_AUTO_RESTARTS == 5
        assert self.jj.RESTART_WINDOW_SECONDS == 600

    def test_each_job_has_its_own_counter(self):
        jj = self.jj
        jj.begin_job("job-A", jj.KIND_BATCH, jj.STAGE_SYNTHESIS, {"file_path": "a.mp4"})
        jj.begin_job("job-B", jj.KIND_BATCH, jj.STAGE_SYNTHESIS, {"file_path": "b.mp4"})
        for i in range(1, 6):
            assert jj.register_restart_attempt(job_id="job-A") == i
            assert jj.should_auto_restart(job_id="job-A") is (i < 5)  # 前 5 次允许重启；满 5 次后停止
        assert jj.should_auto_restart(job_id="job-A") is False
        assert jj.should_auto_restart(job_id="job-B") is True
        assert jj.register_restart_attempt(job_id="job-B") == 1
        assert jj.register_restart_attempt(job_id="job-B") == 2
        assert jj.should_auto_restart(job_id="job-A") is False
        assert jj.should_auto_restart(job_id="job-B") is True

    def test_job_restart_stamps_persist_across_begin_and_reset_for_new_round(self):
        jj = self.jj
        jj.begin_job("job-C", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "c.mp4"})
        jj.register_restart_attempt(job_id="job-C")
        jj.register_restart_attempt(job_id="job-C")
        # 恢复（同一 running 任务再次 begin）保留计数并增加尝试次数
        rec = jj.begin_job("job-C", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "c.mp4"})
        assert rec.status == "running"
        assert rec.attempts == 1
        assert len(jj.job_restarts("job-C")) == 2
        assert jj.should_auto_restart(job_id="job-C") is True
        # 正常结束后的全新一轮：计数清零
        jj.finish_job("job-C", "done")
        jj.begin_job("job-C", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "c.mp4"})
        assert jj.job_restarts("job-C") == []
        assert jj.should_auto_restart(job_id="job-C") is True

    def test_legacy_global_default_now_five(self):
        jj = self.jj
        jj.begin_job("x", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {})
        for i in range(1, 6):
            assert jj.register_restart_attempt() == i
        assert jj.should_auto_restart() is False

    def test_watchdog_marks_exhausted_job_failed_when_giving_up(self, monkeypatch):
        """某任务用满 5 次且之后再次崩溃时：标记为 failed 并停止重启，不拖累其它任务。"""
        import types

        import psutil

        from videocaptioner.core.utils import watchdog as wd

        jj = self.jj
        jj.begin_job("job-dead", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "a"})
        for _ in range(5):
            jj.register_restart_attempt(job_id="job-dead")
        jj.begin_job("job-other", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "b"})
        # 模拟 job-dead 用满后又被恢复了一次（其 restarts 保留 5 次）→ 立即再次崩溃
        jj.update_job("job-dead", payload={"x": 1})
        assert jj.should_auto_restart(job_id="job-dead") is False

        class FakeProc:
            returncode = 1

            def is_running(self):
                return False

            def wait(self, timeout=None):
                return 1

            def status(self):
                return "zombie"

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: (spawned.append(argv), types.SimpleNamespace(pid=7777))[1])
        # 只让 job-dead 处于 pending：看门狗发现其预算耗尽 → 标记 failed、返回 1
        jj.finish_job("job-other", "done")
        assert wd.run_watchdog(1, "exe", poll_seconds=0.01, max_seconds=5) == 1
        assert spawned == []
        assert jj.get_job("job-dead").status == "failed"

    def test_watchdog_skips_exhausted_job_but_restarts_another(self, monkeypatch):
        import types

        import psutil

        from videocaptioner.core.utils import watchdog as wd

        jj = self.jj
        jj.begin_job("job-exhausted", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "a"})
        for _ in range(5):
            jj.register_restart_attempt(job_id="job-exhausted")
        jj.begin_job("job-fresh", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "b"})

        class FakeProc:
            returncode = 1

            def is_running(self):
                return False

            def wait(self, timeout=None):
                return 1

            def status(self):
                return "zombie"

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: (spawned.append(argv), types.SimpleNamespace(pid=7777))[1])
        rc = wd.run_watchdog(1, "exe", poll_seconds=0.01, max_seconds=5)
        assert rc == 0
        assert len(spawned) == 1
        assert "job-fresh" in spawned[0] or any("job-fresh" in str(x) for x in spawned[0])
        assert not any("job-exhausted" in str(x) for x in spawned[0])

    def test_watchdog_stops_when_only_job_is_exhausted(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import watchdog as wd

        jj = self.jj
        jj.begin_job("job-only", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "a"})
        for _ in range(5):
            jj.register_restart_attempt(job_id="job-only")

        class FakeProc:
            returncode = 1

            def is_running(self):
                return False

            def wait(self, timeout=None):
                return 1

            def status(self):
                return "zombie"

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: spawned.append(argv))
        assert wd.run_watchdog(1, "exe", poll_seconds=0.01, max_seconds=5) == 1
        assert spawned == []


# ============================================================================
# 3. CLI 也走同一套：journal(kind=cli) + 看门狗 + --resume-job
# ============================================================================
class TestCliJournalAndWatchdog:
    @pytest.fixture(autouse=True)
    def _iso(self, tmp_path, monkeypatch):
        import videocaptioner.config as C
        from videocaptioner.core.utils import job_journal as jj

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path)
        self.tmp = tmp_path
        self.jj = jj
        # 默认测试环境不自动拉起看门狗进程
        monkeypatch.setenv("VIDEOCAPTIONER_NO_WATCHDOG", "1")
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    def test_cli_job_lifecycle_does_not_flip_gui_clean_exit(self):
        from videocaptioner.cli.recovery import CliJob

        jj = self.jj
        jj.mark_clean_exit()
        assert jj.was_clean_exit() is True
        with CliJob("transcribe", ["transcribe", "a.mp4"]) as job:
            rec = jj.get_job(job.job_id)
            assert rec is not None and rec.kind == jj.KIND_CLI and rec.status == "running"
            assert rec.stage == jj.STAGE_TRANSCRIBE
            assert rec.payload["argv"] == ["transcribe", "a.mp4"]
            assert rec.payload["resume_command"][-2:] == ["transcribe", "a.mp4"]
            assert jj.was_clean_exit() is True  # CLI 不改变 GUI 的正常退出标记
            assert [p.id for p in jj.pending_jobs(kinds=[jj.KIND_CLI])] == [job.job_id]
            assert jj.pending_jobs(kinds=[jj.KIND_SINGLE, jj.KIND_BATCH]) == []
        rec = jj.get_job(job.job_id)
        assert rec.status == "done"
        assert jj.pending_jobs(kinds=[jj.KIND_CLI]) == []

    def test_cli_resume_keeps_stage_and_increments_attempts(self):
        from videocaptioner.cli.recovery import CliJob

        jj = self.jj
        j1 = CliJob("process", ["process", "v.mp4"])
        j1.__enter__()
        jj.update_job(j1.job_id, stage=jj.STAGE_SYNTHESIS, payload={"processed_path": "x.srt"})
        jj.register_restart_attempt(job_id=j1.job_id)
        assert jj.get_job(j1.job_id).status == "running"  # 模拟崩溃：未 finish
        j2 = CliJob("process", ["process", "v.mp4"], resume_job=j1.job_id)
        j2.__enter__()
        rec = jj.get_job(j1.job_id)
        assert rec.stage == jj.STAGE_SYNTHESIS
        assert rec.attempts == 1
        assert rec.payload["processed_path"] == "x.srt"
        assert len(jj.job_restarts(j1.job_id)) == 1
        assert j2.job_id == j1.job_id
        j2.finish("done")

    def test_build_watchdog_command_cli_mode(self):
        from videocaptioner.core.utils import watchdog as wd

        cmd = wd.build_watchdog_command(123, "exe", jobs_mode="cli", pid_file_name="watchdog-cli-123.pid")
        assert "--jobs" in cmd and cmd[cmd.index("--jobs") + 1] == "cli"
        assert "--pid-file" in cmd and cmd[cmd.index("--pid-file") + 1] == "watchdog-cli-123.pid"
        gui_cmd = wd.build_watchdog_command(123, "exe")
        assert "--jobs" not in gui_cmd

    def _fake_proc(self):
        class FakeProc:
            returncode = 1

            def is_running(self):
                return False

            def wait(self, timeout=None):
                return 1

            def status(self):
                return "zombie"

        return FakeProc

    def test_cli_watchdog_relaunches_cli_command_and_ignores_gui_jobs(self, monkeypatch):
        import types

        import psutil

        from videocaptioner.core.utils import watchdog as wd

        jj = self.jj
        jj.begin_job("gui-single", jj.KIND_SINGLE, jj.STAGE_TRANSCRIBE, {"file_path": "g.mp4"})
        prefix = ["C:/py/python.exe", "-m", "videocaptioner.cli.main", "synthesize", "v.mp4", "-s", "s.ass"]
        jj.begin_job("cli-x", jj.KIND_CLI, jj.STAGE_SYNTHESIS, {"argv": ["synthesize", "v.mp4", "-s", "s.ass"], "resume_command": prefix})
        pid_file = wd.watchdog_pid_path("watchdog-cli-1.pid")
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
        FakeProc = self._fake_proc()
        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: (spawned.append(argv), types.SimpleNamespace(pid=9999))[1])
        rc = wd.run_watchdog(1, "exe", jobs_mode="cli", pid_file_name="watchdog-cli-1.pid", poll_seconds=0.01, max_seconds=5)
        assert rc == 0
        assert len(spawned) == 1
        assert spawned[0] == prefix + ["--resume-job", "cli-x"]
        assert "gui-single" not in " ".join(spawned[0])
        assert jj.job_restarts("cli-x")  # per-job attempt recorded
        assert jj.should_auto_restart(job_id="cli-x") is True
        assert not pid_file.exists()  # own pid cleared before handoff

    def test_gui_watchdog_ignores_cli_jobs(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import watchdog as wd

        jj = self.jj
        jj.begin_job("cli-only", jj.KIND_CLI, jj.STAGE_TRANSCRIBE, {"argv": ["transcribe", "a.mp4"]})
        FakeProc = self._fake_proc()
        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        spawned = []
        monkeypatch.setattr(wd.subprocess, "Popen", lambda argv, **k: spawned.append(argv))
        assert wd.run_watchdog(1, "exe", poll_seconds=0.01, max_seconds=5) == 0
        assert spawned == []

    def test_cli_watchdog_no_pending_clears_own_pid(self, monkeypatch):
        import psutil

        from videocaptioner.core.utils import watchdog as wd

        pid_file = wd.watchdog_pid_path("watchdog-cli-2.pid")
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(os.getpid()), encoding="utf-8")

        class ZeroProc:
            returncode = 0

            def is_running(self):
                return False

            def wait(self, timeout=None):
                return 0

            def status(self):
                return "zombie"

        monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
        monkeypatch.setattr(psutil, "Process", lambda pid: ZeroProc())
        monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: [])
        assert wd.run_watchdog(1, "exe", jobs_mode="cli", pid_file_name="watchdog-cli-2.pid", poll_seconds=0.01, max_seconds=5) == 0
        assert not pid_file.exists()

    def test_main_journals_cli_command_done_and_failed(self, monkeypatch, tmp_path):
        from videocaptioner.cli import exit_codes as EXIT
        from videocaptioner.cli import main as cli_main
        from videocaptioner.cli.commands import synthesize as synth_module

        # 不实际跑 ffmpeg：只验证 main() 把命令包进 CliJob 并记录结果
        seen = {}
        monkeypatch.setattr(
            synth_module,
            "run",
            lambda args, config: (seen.setdefault("args", args), 0 if Path(args.video).exists() else EXIT.FILE_NOT_FOUND)[1],
        )
        monkeypatch.setattr(
            "videocaptioner.cli.main._load_config",
            lambda args: {"synthesize": {"subtitle_mode": "hard"}},
        )
        # 即使 PYTEST_CURRENT_TEST 存在，只要 APPDATA 指向隔离目录（如本测试）日志照常记录
        monkeypatch.setenv("VIDEOCAPTIONER_APPDATA", str(self.tmp))
        (tmp_path / "v.mp4").write_bytes(b"x")
        (tmp_path / "s.srt").write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\nhi\n")
        rc = cli_main.main(["synthesize", str(tmp_path / "v.mp4"), "-s", str(tmp_path / "s.srt")])
        assert rc == 0 and seen.get("args") is not None
        jj = self.jj
        cli_jobs = [r for r in jj.load_journal()["jobs"].values() if r.get("kind") == "cli"]
        assert cli_jobs and cli_jobs[-1]["status"] == "done"

        # 命令返回非 0（文件不存在）→ failed，不再挂起为 running
        rc = cli_main.main(["synthesize", str(tmp_path / "missing.mp4"), "-s", str(tmp_path / "missing.srt")])
        assert rc != 0
        cli_jobs = [r for r in jj.load_journal()["jobs"].values() if r.get("kind") == "cli"]
        assert cli_jobs[-1]["status"] == "failed"
        assert jj.pending_jobs(kinds=[jj.KIND_CLI]) == []

    def test_resume_job_flag_parsed_for_every_recoverable_command(self):
        from videocaptioner.cli.main import build_parser

        parser = build_parser()
        cases = {
            "transcribe": ["transcribe", "a.mp4", "--resume-job", "cli:t:1"],
            "subtitle": ["subtitle", "a.srt", "--resume-job", "cli:s:1"],
            "synthesize": ["synthesize", "v.mp4", "-s", "s.srt", "--resume-job", "cli:y:1"],
            "process": ["process", "v.mp4", "--resume-job", "cli:p:1"],
            "dub": ["dub", "s.srt", "--resume-job", "cli:d:1"],
            "download": ["download", "https://example.com/x", "--resume-job", "cli:dl:1"],
        }
        for name, argv in cases.items():
            ns = parser.parse_args(argv)
            assert ns.command == name
            assert ns.resume_job in ("cli:t:1", "cli:s:1", "cli:y:1", "cli:p:1", "cli:d:1", "cli:dl:1")


# ============================================================================
# 4. CLI 读 GUI 同一套设置（settings.json → CLI config）
# ============================================================================
SAMPLE_GUI_SETTINGS = {
    "Transcribe": {"AskLanguageDialog": False, "TranscribeLanguage": "中文", "TranscribeModel": "FasterWhisper ✨", "OutputFormat": "SRT", "UseASRCache": True},
    "BatchProcess": {"MaxConcurrentTasks": 3},
    "Translate": {"BatchSize": 12, "DeeplxEndpoint": "", "NeedReflectTranslate": False, "ThreadNum": 7, "TranslatorServiceEnum": "微软翻译"},
    "Cache": {"CacheEnabled": True},
    "LLM": {
        "LLMService": "旧日专用通道",
        "OpenAI_API_Base": "https://api.openai.com/v1", "OpenAI_API_Key": "", "OpenAI_Model": "gpt-4o-mini",
        "OldDay_API_Base": "http://127.0.0.1:8326/v1", "OldDay_API_Key": "sk-test-oldday-key", "OldDay_Model": "aggregate/dsv41f",
        "Public_API_Base": "https://ddg.bkfeng.top/v1", "Public_API_Key": "please-do-not-use-for-personal-purposes", "Public_Model": "gpt-4o-mini",
        "Public_DailyLimit": 30, "Public_ThreadNum": 5, "Public_BatchSize": 10,
    },
    "Subtitle": {"CustomPromptText": "", "MaxWordCountCJK": 28, "MaxWordCountEnglish": 20, "NeedOptimize": False, "NeedSplit": True, "NeedTranslate": False, "NeedsRemovePunctuation": True, "SplitType": "语义分段", "TargetLanguage": "简体中文"},
    "Video": {"NeedVideo": True, "SoftSubtitle": False, "UseSubtitleStyle": False, "VideoQuality": "中等质量"},
    "FasterWhisper": {"Device": "cuda", "FfMdxKim2": False, "Model": "large-v3", "ModelDir": "", "OneWord": True, "Program": "faster-whisper-xxl.exe", "Prompt": "", "VadFilter": True, "VadMethod": "silero_v4", "VadThreshold": 0.4},
    "SubtitleStyle": {"Layout": "译文在上", "RenderMode": "圆角背景", "StyleName": "default"},
    "RoundedBgStyle": {"BgColor": "#191919C8", "CornerRadius": 12, "FontName": "Noto Sans SC", "FontSize": 52, "LetterSpacing": 0, "LineSpacing": 10, "MarginBottom": 60, "PaddingH": 28, "PaddingV": 14, "TextColor": "#FFFFFF"},
    "WhisperAPI": {"WhisperApiBase": "", "WhisperApiKey": "", "WhisperApiModel": "", "WhisperApiPrompt": ""},
    "Whisper": {"WhisperModel": "large-v2"},
    "Save": {"Work_Dir": "C:/Users/Server0/VideoCaptioner"},
}


class TestCliReadsGuiSettings:
    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch):
        # 其它测试（test_cli）可能遗留 OPENAI_* 等环境变量：每个用例都清掉，保证确定性
        for k in list(os.environ):
            if k.startswith(("VIDEOCAPTIONER_LLM_", "VIDEOCAPTIONER_WHISPER_API_", "VIDEOCAPTIONER_TTS_", "VIDEOCAPTIONER_TARGET_LANG", "VIDEOCAPTIONER_DUBBING", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")):
                monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv("VIDEOCAPTIONER_NO_GUI_SETTINGS", raising=False)

    @pytest.fixture()
    def gui_file(self, tmp_path, monkeypatch):
        p = tmp_path / "settings.json"
        p.write_text(json.dumps(SAMPLE_GUI_SETTINGS, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setenv("VIDEOCAPTIONER_GUI_SETTINGS", str(p))
        monkeypatch.setenv("VIDEOCAPTIONER_NO_GUI_SETTINGS", "")
        # 清掉可能影响结果的环境覆盖（含其它测试可能遗留的 OPENAI_* 旧式环境变量）
        for k in list(os.environ):
            if k.startswith(("VIDEOCAPTIONER_LLM_", "VIDEOCAPTIONER_WHISPER_API_", "VIDEOCAPTIONER_TTS_", "VIDEOCAPTIONER_TARGET_LANG", "VIDEOCAPTIONER_DUBBING", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")):
                monkeypatch.delenv(k, raising=False)
        return p

    def test_map_gui_settings(self, gui_file):
        from videocaptioner.cli.gui_settings import load_gui_settings, map_gui_settings

        mapped = map_gui_settings(load_gui_settings(Path(gui_file)))
        tr = mapped["transcribe"]
        assert tr["asr"] == "faster-whisper"
        assert tr["language"] == "zh"
        assert tr["use_asr_cache"] is True
        assert tr["faster_whisper"]["model"] == "large-v3"
        assert tr["faster_whisper"]["device"] == "cuda"
        assert tr["faster_whisper"]["vad_method"] == "silero_v4"
        assert tr["whisper_cpp"]["model"] == "large-v2"
        assert mapped["output"]["format"] == "srt"
        assert mapped["translate"]["service"] == "bing"
        assert mapped["translate"]["target_language"] == "zh-Hans"
        assert mapped["translate"]["reflect"] is False
        assert mapped["subtitle"]["optimize"] is False
        assert mapped["subtitle"]["split"] is True
        assert mapped["subtitle"]["translate"] is False
        assert mapped["subtitle"]["split_type"] == "semantic"
        assert mapped["subtitle"]["remove_punctuation"] is True
        assert mapped["subtitle"]["max_word_count_cjk"] == 28
        assert mapped["subtitle"]["max_word_count_english"] == 20
        assert mapped["subtitle"]["thread_num"] == 7 and mapped["subtitle"]["batch_size"] == 12
        assert mapped["synthesize"]["subtitle_mode"] == "hard"
        assert mapped["synthesize"]["quality"] == "medium"
        assert mapped["synthesize"]["layout"] == "target-above"
        assert mapped["synthesize"]["render_mode"] == "rounded"
        # r11：SAMPLE 的 UseSubtitleStyle=False → 样式名与圆角卡片不映射，核心用内置默认（与 GUI 一致）
        assert mapped["synthesize"]["use_style"] is False
        assert "style" not in mapped["synthesize"]
        assert "style_override" not in mapped["synthesize"]
        assert mapped["cache"]["enabled"] is True
        assert mapped["synthesize"]["need_video"] is True
        assert mapped["llm"]["service"] == "old-day"
        assert mapped["llm"]["old_day_model"] == "aggregate/dsv41f"
        assert mapped["llm"]["old_day_api_key"] == "sk-test-oldday-key"
        assert mapped["llm"]["old_day_api_base"] == "http://127.0.0.1:8326/v1"

    def test_build_config_uses_gui_values(self, gui_file, tmp_path, monkeypatch):
        from videocaptioner.cli.config import build_config, get

        # 不读仓库里的 config.toml（传不存在的路径）
        cfg_ = build_config(config_path=tmp_path / "none.toml")
        assert get(cfg_, "transcribe.asr") == "faster-whisper"
        assert get(cfg_, "transcribe.faster_whisper.model") == "large-v3"
        assert get(cfg_, "transcribe.faster_whisper.device") == "cuda"
        assert get(cfg_, "output.format") == "srt"
        assert get(cfg_, "translate.service") == "bing"
        assert get(cfg_, "translate.target_language") == "zh-Hans"
        assert get(cfg_, "subtitle.split_type") == "semantic"
        assert get(cfg_, "synthesize.subtitle_mode") == "hard"
        assert get(cfg_, "synthesize.render_mode") == "rounded"
        assert get(cfg_, "synthesize.quality") == "medium"
        assert get(cfg_, "synthesize.use_style") is False
        assert not get(cfg_, "synthesize.style_override")
        # 旧日专用通道被解析为真实 LLM 端点/模型/密钥
        assert get(cfg_, "llm.service") == "old-day"
        assert get(cfg_, "llm.api_base") == "http://127.0.0.1:8326/v1"
        assert get(cfg_, "llm.model") == "aggregate/dsv41f"
        assert get(cfg_, "llm.api_key") == "sk-test-oldday-key"

    def test_config_toml_and_cli_overrides_still_win(self, gui_file, tmp_path, monkeypatch):
        from videocaptioner.cli.config import build_config, get

        toml = tmp_path / "config.toml"
        toml.write_text('[transcribe]\nasr = "bijian"\n[transcribe.faster_whisper]\nmodel = "tiny"\n[subtitle]\noptimize = true\n', encoding="utf-8")
        cfg_ = build_config(config_path=toml)
        assert get(cfg_, "transcribe.asr") == "bijian"          # config.toml 覆盖 GUI
        assert get(cfg_, "transcribe.faster_whisper.model") == "tiny"
        assert get(cfg_, "transcribe.faster_whisper.device") == "cuda"  # 未覆盖的仍来自 GUI
        assert get(cfg_, "subtitle.optimize") is True
        # 环境变量再覆盖（旧日专用通道的端点/模型由 old_day_* 决定，故用 OpenAI 兼容服务验证层叠优先级）
        toml2 = tmp_path / "config2.toml"
        toml2.write_text('[llm]\nservice = "openai"\n', encoding="utf-8")
        data = json.loads(gui_file.read_text(encoding="utf-8"))
        data["LLM"].update({"LLMService": "OpenAI 兼容", "OpenAI_API_Base": "https://gui.example/v1", "OpenAI_API_Key": "sk-gui", "OpenAI_Model": "gui-model"})
        gui_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        cfg_gui = build_config(config_path=tmp_path / "none.toml")
        assert get(cfg_gui, "llm.api_key") == "sk-gui" and get(cfg_gui, "llm.model") == "gui-model"
        cfg_toml = build_config(config_path=toml2)  # config.toml 仅指定 service 时，其它 llm.* 仍取 GUI 值
        assert get(cfg_toml, "llm.api_key") == "sk-gui" and get(cfg_toml, "llm.model") == "gui-model"
        toml3 = tmp_path / "config3.toml"
        toml3.write_text('[llm]\nservice = "openai"\napi_key = "sk-toml"\nmodel = "toml-model"\n', encoding="utf-8")
        cfg_toml3 = build_config(config_path=toml3)
        assert get(cfg_toml3, "llm.api_key") == "sk-toml" and get(cfg_toml3, "llm.model") == "toml-model"
        monkeypatch.setenv("VIDEOCAPTIONER_LLM_MODEL", "env-model")
        cfg2 = build_config(config_path=toml3)
        assert get(cfg2, "llm.model") == "env-model"
        assert get(cfg2, "llm.api_key") == "sk-toml"
        # 命令行再覆盖
        cfg3 = build_config(config_path=toml3, cli_overrides={"llm": {"model": "cli-model"}})
        assert get(cfg3, "llm.model") == "cli-model"

    def test_disable_inheritance_and_missing_file(self, gui_file, monkeypatch, tmp_path):
        from videocaptioner.cli.config import DEFAULTS, build_config, get

        monkeypatch.setenv("VIDEOCAPTIONER_NO_GUI_SETTINGS", "1")
        cfg_ = build_config(config_path=tmp_path / "none.toml")
        assert get(cfg_, "transcribe.asr") == DEFAULTS["transcribe"]["asr"]
        assert get(cfg_, "translate.service") == DEFAULTS["translate"]["service"]
        monkeypatch.setenv("VIDEOCAPTIONER_NO_GUI_SETTINGS", "")
        monkeypatch.setenv("VIDEOCAPTIONER_GUI_SETTINGS", str(tmp_path / "nope.json"))
        cfg2 = build_config(config_path=tmp_path / "none.toml")
        assert get(cfg2, "transcribe.asr") == DEFAULTS["transcribe"]["asr"]
        bad = tmp_path / "bad.json"
        bad.write_text("{broken", encoding="utf-8")
        monkeypatch.setenv("VIDEOCAPTIONER_GUI_SETTINGS", str(bad))
        cfg3 = build_config(config_path=tmp_path / "none.toml")
        assert get(cfg3, "transcribe.asr") == DEFAULTS["transcribe"]["asr"]

    def test_gui_other_llm_providers_and_public(self, tmp_path, monkeypatch):
        from videocaptioner.cli.config import build_config, get

        def build(llm_overrides):
            data = json.loads(json.dumps(SAMPLE_GUI_SETTINGS))
            data["LLM"].update(llm_overrides)
            p = tmp_path / "settings.json"
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            monkeypatch.setenv("VIDEOCAPTIONER_GUI_SETTINGS", str(p))
            return build_config(config_path=tmp_path / "none.toml")

        cfg_ = build({"LLMService": "软件公益模型"})
        assert get(cfg_, "llm.service") == "public"
        assert get(cfg_, "llm.api_base") == "https://ddg.bkfeng.top/v1"
        assert get(cfg_, "llm._public_effective") is True
        cfg_ = build({"LLMService": "OpenAI 兼容", "OpenAI_API_Base": "https://my.example/v1", "OpenAI_API_Key": "sk-mine", "OpenAI_Model": "gpt-x"})
        assert get(cfg_, "llm.service") == "openai"
        assert get(cfg_, "llm.api_base") == "https://my.example/v1"
        assert get(cfg_, "llm.api_key") == "sk-mine"
        assert get(cfg_, "llm.model") == "gpt-x"
        # 豆包/其它翻译器映射
        data = json.loads(json.dumps(SAMPLE_GUI_SETTINGS))
        data["Translate"]["TranslatorServiceEnum"] = "谷歌翻译"
        data["Transcribe"]["TranscribeModel"] = "B 接口"
        data["Video"]["SoftSubtitle"] = True
        data["SubtitleStyle"]["RenderMode"] = "ASS 样式"
        p = tmp_path / "settings2.json"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setenv("VIDEOCAPTIONER_GUI_SETTINGS", str(p))
        cfg2 = build_config(config_path=tmp_path / "none.toml")
        assert get(cfg2, "translate.service") == "google"
        assert get(cfg2, "transcribe.asr") == "bijian"
        assert get(cfg2, "synthesize.subtitle_mode") == "soft"
        assert get(cfg2, "synthesize.render_mode") == "ass"
        assert not cfg2.get("synthesize", {}).get("style_override")


# ============================================================================
# 5. CLI process 流水线崩溃续跑：按阶段跳过已完成步骤（真实小流程，stub ASR/合成）
# ============================================================================
class TestCliProcessResumeStages:
    @pytest.fixture()
    def iso(self, tmp_path, monkeypatch):
        import videocaptioner.config as C
        from videocaptioner.core.utils import job_journal as jj

        monkeypatch.setattr(C, "APPDATA_PATH", tmp_path / "appdata")
        monkeypatch.setenv("VIDEOCAPTIONER_APPDATA", str(tmp_path / "appdata"))
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setenv("VIDEOCAPTIONER_NO_WATCHDOG", "1")
        return jj

    def _args(self, tmp_path, resume_job=None):
        from argparse import Namespace

        # 用 .mp4 输入（音频输入会自动跳过合成阶段）；内容只是占位，ASR/合成被 stub
        wav = tmp_path / "in.mp4"
        wav.write_bytes(b"\x00" * 64)
        out_dir = tmp_path / "out"
        out_dir.mkdir(exist_ok=True)
        return Namespace(
            input=str(wav), output=str(out_dir), translator=None, target_language=None,
            no_translate=False, no_optimize=False, no_split=False, no_synthesize=False,
            dub=False, dub_only=False, config=None, asr="bijian", language="en",
            verbose=False, quiet=True, whisper_api_key=None, whisper_api_base=None,
            resume_job=resume_job,
        )

    def _config(self):
        return {
            "llm": {"api_key": "sk-test", "api_base": "https://example.invalid/v1", "model": "gpt-4o-mini", "service": "openai"},
            "transcribe": {"asr": "bijian"},
            "subtitle": {"optimize": True, "split": True, "translate": False, "thread_num": 1, "batch_size": 2,
                         "max_word_count_cjk": 30, "max_word_count_english": 20},
            "translate": {"service": "bing", "target_language": "zh-Hans", "reflect": False},
            "synthesize": {"subtitle_mode": "hard", "quality": "low", "layout": "target-above", "render_mode": "ass"},
        }

    def test_process_resume_skips_transcribe_and_subtitle_and_keeps_subprocess_ffmpeg(self, iso, tmp_path, monkeypatch):
        jj = iso
        from videocaptioner.cli import recovery as rec
        from videocaptioner.cli.commands import process as process_module

        calls = {"transcribe": 0, "subtitle": 0, "synthesize": 0}

        def fake_transcribe(args, config):
            calls["transcribe"] += 1
            Path(args.output).write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")
            return 0

        def fake_subtitle(args, config):
            calls["subtitle"] += 1
            Path(args.output).write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")
            return 0

        def fake_synthesize(args, config):
            calls["synthesize"] += 1
            rec.update_stage(jj.STAGE_SYNTHESIS, output_path=str(args.output))
            Path(args.output).write_bytes(b"fake-mp4")
            return 0

        monkeypatch.setattr("videocaptioner.cli.commands.transcribe.run", fake_transcribe)
        monkeypatch.setattr("videocaptioner.cli.commands.subtitle.run", fake_subtitle)
        monkeypatch.setattr("videocaptioner.cli.commands.synthesize.run", fake_synthesize)

        # 第一次：正常跑完三个阶段
        job = rec.CliJob("process", ["process", str(tmp_path / "in.mp4")])
        job.__enter__()
        assert process_module.run(self._args(tmp_path, None), self._config()) == 0
        assert calls == {"transcribe": 1, "subtitle": 1, "synthesize": 1}
        rec.update_stage(jj.STAGE_SYNTHESIS, processed_path=str(tmp_path / "out" / "in_processed.srt"))
        assert jj.get_job(job.job_id).stage == jj.STAGE_SYNTHESIS
        assert Path(tmp_path / "out" / "in.srt").is_file()
        assert Path(tmp_path / "out" / "in_processed.srt").is_file()

        # 模拟在合成阶段崩溃：不 finish，记录 attempt 1
        jj.register_restart_attempt(job_id=job.job_id)
        assert jj.get_job(job.job_id).status == "running"

        # 恢复：带 --resume-job，transcribe 与 subtitle 应跳过，仅 synthesize 重做（覆盖半截输出）
        job2 = rec.CliJob("process", ["process", str(tmp_path / "in.mp4")], resume_job=job.job_id)
        job2.__enter__()
        args2 = self._args(tmp_path, resume_job=job.job_id)
        assert process_module.run(args2, self._config()) == 0
        job2.finish("done")
        assert calls == {"transcribe": 1, "subtitle": 1, "synthesize": 2}
        assert jj.get_job(job.job_id).status == "done"
        assert jj.get_job(job.job_id).attempts == 1
        assert len(jj.job_restarts(job.job_id)) == 1

    def test_process_resume_from_subtitle_stage_skips_transcribe_only(self, iso, tmp_path, monkeypatch):
        jj = iso
        from videocaptioner.cli import recovery as rec
        from videocaptioner.cli.commands import process as process_module

        calls = {"transcribe": 0, "subtitle": 0, "synthesize": 0}
        monkeypatch.setattr("videocaptioner.cli.commands.transcribe.run", lambda a, c: (calls.__setitem__("transcribe", calls["transcribe"] + 1), Path(a.output).write_text("srt", encoding="utf-8"), 0)[2])
        monkeypatch.setattr("videocaptioner.cli.commands.subtitle.run", lambda a, c: (calls.__setitem__("subtitle", calls["subtitle"] + 1), Path(a.output).write_text("srt", encoding="utf-8"), 0)[2])
        monkeypatch.setattr("videocaptioner.cli.commands.synthesize.run", lambda a, c: (calls.__setitem__("synthesize", calls["synthesize"] + 1), Path(a.output).write_bytes(b"mp4"), 0)[2])

        job = rec.CliJob("process", ["process", "x.wav"])
        job.__enter__()
        (tmp_path / "out").mkdir(exist_ok=True)
        dummy = tmp_path / "out" / "in.srt"
        dummy.write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")
        jj.update_job(job.job_id, stage=jj.STAGE_SUBTITLE, payload={"transcript_path": str(dummy)})

        args = self._args(tmp_path, resume_job=job.job_id)
        assert process_module.run(args, self._config()) == 0
        assert calls == {"transcribe": 0, "subtitle": 1, "synthesize": 1}

    def test_process_resume_falls_back_when_recorded_artifact_missing(self, iso, tmp_path, monkeypatch):
        jj = iso
        from videocaptioner.cli import recovery as rec
        from videocaptioner.cli.commands import process as process_module

        calls = {"transcribe": 0, "subtitle": 0, "synthesize": 0}
        monkeypatch.setattr("videocaptioner.cli.commands.transcribe.run", lambda a, c: (calls.__setitem__("transcribe", calls["transcribe"] + 1), Path(a.output).write_text("srt", encoding="utf-8"), 0)[2])
        monkeypatch.setattr("videocaptioner.cli.commands.subtitle.run", lambda a, c: (calls.__setitem__("subtitle", calls["subtitle"] + 1), Path(a.output).write_text("srt", encoding="utf-8"), 0)[2])
        monkeypatch.setattr("videocaptioner.cli.commands.synthesize.run", lambda a, c: (calls.__setitem__("synthesize", calls["synthesize"] + 1), Path(a.output).write_bytes(b"mp4"), 0)[2])

        job = rec.CliJob("process", ["process", "x.wav"])
        job.__enter__()
        jj.update_job(job.job_id, stage=jj.STAGE_SYNTHESIS, payload={"transcript_path": str(tmp_path / "missing.srt"), "processed_path": str(tmp_path / "missing2.srt")})
        args = self._args(tmp_path, resume_job=job.job_id)
        assert process_module.run(args, self._config()) == 0
        # 产物不在 → 退回从头执行该阶段
        assert calls == {"transcribe": 1, "subtitle": 1, "synthesize": 1}
