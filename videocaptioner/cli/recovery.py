"""r10: CLI crash recovery — journal + watchdog + resume, same mechanism as the GUI.

* Every recoverable CLI command (transcribe / subtitle / synthesize / process / dub /
  download) is recorded in the SAME task journal the GUI uses
  (``APPDATA_PATH/jobs/journal.json``, kind ``cli``), with its original argv, cwd and
  stage.  Completion marks the job done/failed; Ctrl+C marks it cancelled.
* A separate watchdog process (``videocaptioner-cli.exe watchdog --jobs cli`` or
  ``python -m videocaptioner.cli.main watchdog --jobs cli``) watches the CLI pid.
  If the CLI dies abnormally (crash / killed) while a CLI job is still running, the
  watchdog kills leftover ffmpeg / faster-whisper workers, re-launches the same
  command with ``--resume-job <id>`` and the new CLI process resumes from the
  recorded stage.  Restart limiting is per job (5 restarts per 10 minutes, see
  ``job_journal.MAX_AUTO_RESTARTS``).
* Set ``VIDEOCAPTIONER_NO_WATCHDOG=1`` (tests/smoke) to disable spawning.
"""

from __future__ import annotations

import contextvars
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from videocaptioner.core.utils import job_journal

# Commands that are long-running and worth recovering after a crash.
RECOVERABLE_COMMANDS = frozenset({"transcribe", "subtitle", "synthesize", "process", "dub", "download"})

# Current CLI job id (set by CliJob so nested code can update stage/outputs).
_ACTIVE_JOB: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("cli_active_job", default=None)

# CLI command → initial job-journal stage
STAGE_OF_COMMAND = {
    "transcribe": job_journal.STAGE_TRANSCRIBE,
    "subtitle": job_journal.STAGE_SUBTITLE,
    "synthesize": job_journal.STAGE_SYNTHESIS,
    "dub": "dub",
    "download": "download",
    "process": job_journal.STAGE_TRANSCRIBE,
}


def active_job_id() -> Optional[str]:
    return _ACTIVE_JOB.get()


def watchdog_disabled() -> bool:
    return bool(
        os.environ.get("VIDEOCAPTIONER_NO_WATCHDOG")
        or os.environ.get("PYTEST_CURRENT_TEST")
    )


def new_job_id(command: str, argv: List[str]) -> str:
    # Include the first positional input (after the command) for readability.
    primary = ""
    skip = False
    for token in argv:
        if skip:
            skip = False
            continue
        if token.startswith("-"):
            skip = "=" not in token and token in {
                "--config", "--api-key", "--api-base", "--model", "--asr", "--language",
                "--translator", "--target-language", "-o", "--output", "-s", "--subtitle",
                "--quality", "--layout", "--subtitle-mode", "--style", "--style-override",
                "--font-file", "--format", "--prompt",
            }
            continue
        primary = Path(token).name
        break
    return f"cli:{command}:{primary}:{uuid.uuid4().hex[:8]}"


def strip_resume_flag(argv: List[str]) -> List[str]:
    """Remove a ``--resume-job <id>`` (or ``--resume-job=<id>``) pair from argv for recording."""
    out: List[str] = []
    skip_next = False
    for token in argv:
        if skip_next:
            skip_next = False
            continue
        if token == "--resume-job":
            skip_next = True
            continue
        if token.startswith("--resume-job="):
            continue
        out.append(token)
    return out


def resume_stage(job_id: Optional[str]) -> Optional[str]:
    """Stage recorded for a resumed CLI job (None when not resuming)."""
    if not job_id:
        return None
    try:
        job = job_journal.get_job(job_id)
    except Exception:  # noqa: BLE001
        return None
    if not job or job.kind != job_journal.KIND_CLI:
        return None
    return job.stage or None


def resume_payload(job_id: Optional[str]) -> Dict[str, Any]:
    if not job_id:
        return {}
    try:
        job = job_journal.get_job(job_id)
    except Exception:  # noqa: BLE001
        return {}
    if not job or job.kind != job_journal.KIND_CLI:
        return {}
    return dict(job.payload or {})


def update_stage(stage: str, **extra: Any) -> None:
    """Advance the active CLI job's stage (no-op when this process has no active job)."""
    job_id = _ACTIVE_JOB.get()
    if not job_id:
        return
    try:
        job_journal.update_job(job_id, stage=stage, payload=extra or None)
    except Exception:  # noqa: BLE001
        pass


def spawn_cli_watchdog(job_id: Optional[str] = None) -> Optional[int]:
    """Start the CLI watchdog for this process; returns its pid (None if disabled/failed)."""
    if watchdog_disabled():
        return None
    try:
        from videocaptioner.core.utils import watchdog as wd

        app_exe = sys.executable
        pid_file = f"watchdog-cli-{os.getpid()}.pid"
        return wd.spawn_watchdog(
            os.getpid(), app_exe, resume=True, jobs_mode="cli", pid_file_name=pid_file
        )
    except Exception:  # noqa: BLE001
        return None


def resume_command(argv: List[str]) -> List[str]:
    """Command prefix used by the watchdog to re-launch this CLI invocation (without --resume-job)."""
    if getattr(sys, "frozen", False):
        base = [sys.executable]
    else:
        base = [sys.executable, "-m", "videocaptioner.cli.main"]
    return base + [str(a) for a in argv]


class CliJob:
    """Context manager that journals one CLI invocation."""

    def __init__(self, command: str, argv: List[str], resume_job: Optional[str] = None):
        self.command = command
        self.argv = list(argv)
        self.resume_job = resume_job
        self.job_id = resume_job or new_job_id(command, argv)
        self._token: Optional[contextvars.Token] = None
        self._finished = False

    def __enter__(self) -> "CliJob":
        existing = None
        if self.resume_job:
            try:
                existing = job_journal.get_job(self.job_id)
            except Exception:  # noqa: BLE001
                existing = None
        if existing is not None and existing.kind == job_journal.KIND_CLI and existing.status == "running" and existing.stage:
            stage = existing.stage  # keep the recorded stage so `process` can skip finished steps
        else:
            stage = STAGE_OF_COMMAND.get(self.command, self.command)
        payload = {
            "command": self.command,
            "argv": self.argv,
            "cwd": os.getcwd(),
            "resume_command": resume_command(self.argv),
        }
        try:
            job_journal.begin_job(self.job_id, job_journal.KIND_CLI, stage, payload)
        except Exception:  # noqa: BLE001
            pass
        # Resumed jobs keep their recorded stage (so `process` can skip done stages);
        # fresh jobs start at the command name.
        self._token = _ACTIVE_JOB.set(self.job_id)
        return self

    def set_stage(self, stage: str, **extra: Any) -> None:
        update_stage(stage, **extra)

    def finish(self, status: str) -> None:
        if self._finished:
            return
        self._finished = True
        try:
            job_journal.finish_job(self.job_id, status)
        except Exception:  # noqa: BLE001
            pass

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._finished:
            if exc_type is not None and issubclass(exc_type, KeyboardInterrupt):
                self.finish("cancelled")
            elif exc_type is not None:
                self.finish("failed")
            else:
                self.finish("done")
        if self._token is not None:
            try:
                _ACTIVE_JOB.reset(self._token)
            except Exception:  # noqa: BLE001
                pass
