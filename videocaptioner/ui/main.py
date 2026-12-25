"""GUI entry point — launchable via `videocaptioner` (no args) or `python -m videocaptioner.ui.main`."""

import os
import platform
import sys


def main():
    import traceback

    # r12：持有应用运行互斥量（安装器检测「旧版本/当前版本是否在运行」）；进程退出自动释放
    try:
        from videocaptioner.core.utils.single_instance import attach_to_process_lifetime

        attach_to_process_lifetime()
    except Exception:  # noqa: BLE001 — 标记失败不影响 GUI 启动
        pass

    # r7：崩溃自动重启时看门狗会带 --resume-job <id> 拉起本程序；先摘掉自定义参数，
    # 避免传给 QApplication（未识别的参数可能被 Qt 当作警告或误解析）。
    resume_job_id = None
    if "--resume-job" in sys.argv:
        idx = sys.argv.index("--resume-job")
        if idx + 1 < len(sys.argv):
            resume_job_id = sys.argv[idx + 1]
            del sys.argv[idx : idx + 2]
        else:
            del sys.argv[idx]

    # The GUI must never show a console window: hide any console the current
    # interpreter may have (python.exe) and make every child process console-less.
    from videocaptioner.core.utils.console import (
        hide_own_console_window,
        install_hidden_subprocess_defaults,
    )

    hide_own_console_window()
    install_hidden_subprocess_defaults()

    from PyQt5.QtCore import Qt, QTranslator
    from PyQt5.QtWidgets import QApplication

    from videocaptioner.config import TRANSLATIONS_PATH
    from videocaptioner.core.utils.cache import disable_cache, enable_cache
    from videocaptioner.core.utils.logger import setup_logger

    # Suppress qfluentwidgets ad
    with open(os.devnull, "w") as _devnull:
        sys.stdout, _stdout = _devnull, sys.stdout
        from qfluentwidgets import FluentTranslator
        sys.stdout = _stdout

    from videocaptioner.ui.common.config import cfg
    from videocaptioner.ui.view.main_window import MainWindow

    # Qt platform plugin path (only needed when running from a normal Python
    # install; frozen builds ship their own Qt plugins via PyInstaller hooks).
    if not getattr(sys, "frozen", False):
        lib_folder = "Lib" if platform.system() == "Windows" else "lib"
        plugin_path = os.path.join(
            sys.prefix, lib_folder, "site-packages", "PyQt5", "Qt5", "plugins"
        )
        if os.path.isdir(plugin_path):
            os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = plugin_path

    # Logger + global exception hook
    logger = setup_logger("VideoCaptioner")

    def exception_hook(exctype, value, tb):
        logger.error("".join(traceback.format_exception(exctype, value, tb)))
        sys.__excepthook__(exctype, value, tb)

    sys.excepthook = exception_hook

    # Cache
    if cfg.get(cfg.cache_enabled):
        enable_cache()
    else:
        disable_cache()

    # Fork defaults migration: existing installations that saved NeedSplit=False
    # under the old default get subtitle auto-wrapping enabled once; afterwards
    # the user's own switch choice is respected on every start.
    try:
        from videocaptioner.ui.common.config import migrate_fork_defaults

        if migrate_fork_defaults():
            logger.info("Fork defaults: enabled subtitle splitting for existing settings")
    except Exception:
        logger.exception("Fork defaults migration failed")

    # DPI scaling
    if cfg.get(cfg.dpiScale) == "Auto":
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough  # type: ignore
        )
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)  # type: ignore
    else:
        os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
        os.environ["QT_SCALE_FACTOR"] = str(cfg.get(cfg.dpiScale))
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)  # type: ignore

    app = QApplication(sys.argv)
    app.setAttribute(Qt.AA_DontCreateNativeWidgetSiblings, True)  # type: ignore

    # i18n
    locale = cfg.get(cfg.language).value
    app.installTranslator(FluentTranslator(locale))
    my_translator = QTranslator()
    my_translator.load(str(TRANSLATIONS_PATH / f"VideoCaptioner_{locale.name()}.qm"))
    app.installTranslator(my_translator)

    w = MainWindow(resume_job_id=resume_job_id)
    w.show()

    # r7：正常退出（托盘退出 / 冒烟测试 app.quit）时写 clean_exit 标记；
    # 崩溃时不会走到这里，看门狗据此 + 任务日志重新拉起续跑。
    try:
        from videocaptioner.core.utils import job_journal, watchdog

        app.aboutToQuit.connect(job_journal.mark_clean_exit)
        if (
            os.environ.get("VIDEOCAPTIONER_NO_WATCHDOG")
            or os.environ.get("VIDEOCAPTIONER_SMOKE_EXIT_MS")
            or os.environ.get("PYTEST_CURRENT_TEST")
        ):
            logger.info("Watchdog disabled for this run (tests/smoke)")
        else:
            wid = watchdog.spawn_watchdog(os.getpid(), sys.executable, resume=True)
            if wid:
                logger.info("Crash watchdog started (pid=%s)", wid)
    except Exception:  # noqa: BLE001
        logger.exception("Failed to start crash watchdog")

    # Smoke-test hook: when VIDEOCAPTIONER_SMOKE_EXIT_MS is set, quit cleanly
    # after showing the window for a moment (used by packaged GUI checks).
    smoke_exit_ms = os.environ.get("VIDEOCAPTIONER_SMOKE_EXIT_MS", "").strip()
    if smoke_exit_ms and smoke_exit_ms.isdigit():
        from PyQt5.QtCore import QTimer

        QTimer.singleShot(int(smoke_exit_ms), app.quit)

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
