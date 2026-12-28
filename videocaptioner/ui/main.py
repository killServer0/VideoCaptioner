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

    # r31：把散落的 print / 库写往 stderr 的告警也收进 app.log（窗口版没有控制台，以前全丢），
    # 并记录一条「启动横幅」：版本/系统/配置/数据目录/工具——用户反馈时附带日志即可定位环境。
    try:
        from videocaptioner.core.utils.logger import install_output_capture

        install_output_capture("VideoCaptioner")
    except Exception:  # noqa: BLE001 — 捕获失败不影响启动
        pass
    try:
        logger.info("=" * 28 + " 应用启动 " + "=" * 28)
        from videocaptioner.config import APPDATA_PATH, LOG_PATH, VERSION
        from videocaptioner.core.utils.logger import redact_log_text

        logger.info("VideoCaptioner %s | frozen=%s | pid=%s", VERSION, getattr(sys, "frozen", False), os.getpid())
        logger.info("Python %s | %s %s | %s", platform.python_version(), platform.system(), platform.release(), platform.machine())
        try:
            from videocaptioner.core import feedback_log as _fl

            for _k, _v in _fl.collect_diagnostics(app_version=VERSION, include_tools=False, include_gpu=False, include_disk=False):
                if _k in ("软件版本", "运行方式", "Python", "操作系统", "系统架构", "日志文件"):
                    continue
                logger.info("启动诊断 | %s: %s", _k, redact_log_text(str(_v)))

            def _bg_heavy_diag() -> None:
                try:
                    heavy = _fl.collect_diagnostics(app_version=VERSION)
                    for _k, _v in heavy:
                        if _k in ("GPU", "外部工具", "磁盘"):
                            logger.info("启动诊断 | %s: %s", _k, redact_log_text(str(_v)))
                except Exception:  # noqa: BLE001
                    pass

            import threading as _threading_mod

            _threading_mod.Thread(target=_bg_heavy_diag, name="startup-diag", daemon=True).start()
        except Exception as _exc:  # noqa: BLE001
            logger.info("启动诊断收集失败：%s: %s", type(_exc).__name__, _exc)
        logger.info("数据目录: %s | 日志: %s", APPDATA_PATH, LOG_PATH / "app.log")
        logger.info("命令行: %s", " ".join(str(a) if len(str(a)) < 200 else "<long>" for a in sys.argv))
    except Exception:  # noqa: BLE001
        logger.exception("写启动诊断失败")

    if getattr(sys, "_vc_orig_excepthook", None) is None:
        sys._vc_orig_excepthook = sys.excepthook  # 可能是 pytest / 宿主安装的钩子，不要越过它

    def exception_hook(exctype, value, tb):
        text = "".join(traceback.format_exception(exctype, value, tb))
        try:
            from videocaptioner.core.utils.logger import redact_log_text
        except Exception:  # noqa: BLE001
            redact_log_text = lambda x: x  # noqa: E731
        logger.error(redact_log_text(text))
        orig = getattr(sys, "_vc_orig_excepthook", None) or sys.__excepthook__
        try:
            orig(exctype, value, tb)
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = exception_hook

    def _thread_exception_hook(args):
        try:
            text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
            from videocaptioner.core.utils.logger import redact_log_text

            logger.error("线程 %s 未捕获异常：\n%s", getattr(args.thread, "name", "?"), redact_log_text(text))
        except Exception:  # noqa: BLE001
            pass

    try:
        import threading as _threading

        _threading.excepthook = _thread_exception_hook
    except Exception:  # noqa: BLE001
        pass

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
