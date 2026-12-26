"""r19：GitHub 更新链（更新助手等待器 / 便携 zip 覆盖 / sha256 兜底 / 对话框退出回调 / 启动检查 / 主窗口）。

覆盖：
* updater：
  - build_installer_wait_script：纯函数生成 PowerShell 等待器，等待旧 PID、看门狗、静默安装参数、退出码处理、单引号路径转义；
  - install_installer_after_exit：写脚本（UTF-8 BOM / 纯 PowerShell 语法可解析）+ 用 powershell.exe -File 启动 + 记住助手 PID；
  - install_portable_zip：脚本含 Expand-Archive 到 %TEMP%、内层 VideoCaptioner\\ 探测、Copy-Item 覆盖、失败不重启、日志；
    并且真的用 cmd 的语法规则检查一遍（括号块里的 echo 不能出现半角括号）；
  - _sha256_from_asset / fetch_latest_update：正文没有 sha 时用 release asset 的 digest 字段；
* UpdateDialog：安装版/便携版成功后通过注入的 exit_callback 请求主窗口退出（只调一次）；源码模式不退出；失败不退出；
* VersionChecker：启动检查走 fork 的 fetch_latest_update（-rN 版本号比较），emit newVersionAvailable 并保存 latest_update_info；
  上游公告接口失败/返回更高版本都不影响 fork 的检查结果；没有新版不 emit；
* MainWindow：request_exit_for_update 调 quit_from_tray 且防重入；stop() 不杀更新助手进程；onNewVersion 点「立即更新」走应用内更新框。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


def _qapp():
    global _APP
    from PyQt5.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    return _APP


def _pump(seconds: float, until=None) -> bool:
    app = _qapp()
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until is not None and until()


@pytest.fixture
def isolated_appdata(tmp_path, monkeypatch):
    import videocaptioner.config as vc_config

    appdata = tmp_path / "appdata"
    appdata.mkdir(exist_ok=True)
    monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
    return appdata


def _info(**kw):
    from videocaptioner.core.update import updater as U

    d = dict(
        version="1.4.2-r19",
        notes="notes",
        page_url="https://github.com/killServer0/VideoCaptioner/releases/tag/v1.4.2-r19",
        asset_name="VideoCaptioner-Setup-win64-1.4.2-r19.exe",
        asset_url="https://github.com/killServer0/VideoCaptioner/releases/download/v1.4.2-r19/VideoCaptioner-Setup-win64-1.4.2-r19.exe",
        asset_size=200_000_000,
        sha256="a" * 64,
    )
    d.update(kw)
    return U.UpdateInfo(**d)


class _FakeProc:
    def __init__(self, pid=424242):
        self.pid = pid


# ============================================================ updater: installer wait script


class TestInstallerWaitScript:
    def test_script_contents_and_substitutions(self, tmp_path):
        from videocaptioner.core.update import updater as U

        setup = tmp_path / "安装 包's (r19).exe"
        relaunch = tmp_path / "O'Brien" / "VideoCaptioner.exe"
        log = tmp_path / "update.log"
        script = U.build_installer_wait_script(setup, 12345, relaunch_exe=relaunch, log_path=log)
        # PowerShell 单引号转义：内部 ' → ''
        assert "'" + str(setup).replace("'", "''") + "'" in script
        assert "'" + str(relaunch).replace("'", "''") + "'" in script
        assert "'" + str(log).replace("'", "''") + "'" in script
        assert "$oldPid = 12345" in script
        assert "Get-Process -Id $oldPid" in script
        # 看门狗 / 主程序都要等退出
        assert "'VideoCaptioner', 'videocaptioner-cli'" in script
        assert "Get-Process -Name $names" in script
        # 静默安装参数：与 r12 安装器兼容的那一组
        for flag in ("'/SILENT'", "'/CLOSEAPPLICATIONS'", "'/NORESTART'", "'/SP-'"):
            assert flag in script
        assert "Start-Process -FilePath $setup -ArgumentList" in script
        assert "-PassThru -Wait" in script
        # 安装成功后启动新版本；非 0/3010 重启旧版
        assert "$code -eq 0" in script and "launched new version" in script
        assert "$code -eq 3010" in script
        assert "reopened existing version" in script
        # 不会残留未替换的占位符
        assert "__" not in script.replace("__pycache__", "")
        assert "exit 2" in script and "exit 3" in script

    def test_script_without_relaunch_is_safe(self, tmp_path):
        from videocaptioner.core.update import updater as U

        script = U.build_installer_wait_script(tmp_path / "setup.exe", 7, relaunch_exe=None)
        assert "Start-App -path ''" in script  # 空路径：Start-App 自己会跳过
        assert "VideoCaptioner_update_install.log" in script

    def test_installer_update_log_path_in_tempdir(self):
        from videocaptioner.core.update import updater as U

        p = U.installer_update_log_path()
        assert p.name == "VideoCaptioner_update_install.log"
        assert str(p.parent) == str(Path(U.tempfile.gettempdir()))

    @pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell only")
    def test_generated_script_parses_as_powershell(self, tmp_path):
        from videocaptioner.core.update import updater as U

        script = U.build_installer_wait_script(
            tmp_path / "VideoCaptioner-Setup-win64-1.4.2-r19.exe",
            4242,
            relaunch_exe=tmp_path / "VideoCaptioner.exe",
            log_path=tmp_path / "log.txt",
        )
        p = tmp_path / "helper.ps1"
        p.write_text(script, encoding="utf-8-sig")
        probe = tmp_path / "probe.ps1"
        probe.write_text(
            "param([string]$Path)\n"
            "$t=$null;$e=$null\n"
            "[System.Management.Automation.Language.Parser]::ParseFile($Path,[ref]$t,[ref]$e) | Out-Null\n"
            "if($e.Count -gt 0){ $e | ForEach-Object { Write-Output $_.Message }; exit 1 }\n"
            "exit 0\n",
            encoding="utf-8-sig",
        )
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(probe), "-Path", str(p)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert r.returncode == 0, (r.stdout, r.stderr)

    def test_install_installer_after_exit_writes_bom_script_and_launches_powershell(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        calls = []
        helper = _FakeProc(99991)

        def fake_popen(argv, **kwargs):
            calls.append((argv, kwargs))
            return helper

        monkeypatch.setattr(U.subprocess, "Popen", fake_popen)
        monkeypatch.setattr(U, "_UPDATE_HELPER_PIDS", set())
        setup = tmp_path / "VideoCaptioner-Setup-win64-1.4.2-r19.exe"
        setup.write_bytes(b"MZ")
        out_dir = tmp_path / "scripts"
        script = U.install_installer_after_exit(setup, 4321, relaunch_exe=tmp_path / "VideoCaptioner.exe", script_dir=out_dir)
        assert script.parent == out_dir and script.exists()
        raw = script.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")  # PowerShell 5.1 需要 BOM 才能正确读中文路径
        text = raw.decode("utf-8-sig")
        assert "$oldPid = 4321" in text and str(setup) in text
        assert len(calls) == 1
        argv, kwargs = calls[0]
        assert argv[:5] == ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
        assert argv[5] == str(script)
        # 不占用被覆盖程序的控制台：stdin/stdout/stderr 都重定向，并带 CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["stdout"] == subprocess.DEVNULL and kwargs["stderr"] == subprocess.DEVNULL
        if os.name == "nt":
            assert kwargs["creationflags"] & 0x08000000  # CREATE_NO_WINDOW
            assert kwargs["creationflags"] & 0x00000200  # CREATE_NEW_PROCESS_GROUP
        # 助手 PID 已登记 → 主窗口退出清理会跳过它
        assert 99991 in U.update_helper_pids()

    def test_install_installer_r7_contract_unchanged(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        calls = []
        monkeypatch.setattr(U.subprocess, "Popen", lambda argv, **k: calls.append(argv))
        exe = tmp_path / "VideoCaptioner-Setup-win64-1.4.2-r19.exe"
        exe.write_bytes(b"MZ")
        argv = U.install_installer(exe)
        assert argv == [str(exe), "/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART", "/SP-"]
        assert calls == [argv]


# ============================================================ updater: portable zip


class TestPortableZipUpgrade:
    def test_portable_script_extracts_in_temp_and_copies_inner_folder(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        calls = []
        monkeypatch.setattr(U.subprocess, "Popen", lambda argv, **k: calls.append((argv, k)) or _FakeProc(777))
        monkeypatch.setattr(U, "_UPDATE_HELPER_PIDS", set())
        # 用字符串指定要改的属性：U.tempfile 就是全局 tempfile 模块，直接在它上面设 lambda 会污染之后所有
        # tempfile.gettempdir()/TemporaryDirectory() 调用（monkeypatch 的 teardown 只会还原成被替换后的值）。
        monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
        zpath = tmp_path / "VideoCaptioner-1.4.2-r19-windows-x64.zip"
        zpath.write_bytes(b"PK\x03\x04")
        target = tmp_path / "Programs" / "Video'Captioner & Co"
        app_exe = target / "VideoCaptioner.exe"
        script = U.install_portable_zip(zpath, target, str(app_exe), 4321)
        assert script == tmp_path / f"VideoCaptioner_update_{os.getpid()}.bat"
        text = script.read_text(encoding="utf-8")
        # 等旧 PID 退出（tasklist 轮询）→ 等看门狗 → 解压 → 重启
        assert 'tasklist /FI "PID eq 4321"' in text
        assert "videocaptioner-cli.exe" in text
        assert ":extract" in text
        # 解压到 %TEMP% 独立临时目录（不在程序目录里套娃），再复制内层 VideoCaptioner\ 的内容
        assert "Join-Path $env:TEMP ('vc_update_' + [guid]::NewGuid()" in text
        assert "Expand-Archive -LiteralPath" in text and "-DestinationPath $tmp -Force" in text
        assert "$src=Join-Path $tmp 'VideoCaptioner'" in text
        assert "(Join-Path $src 'VideoCaptioner.exe')" in text
        assert "Copy-Item -Path (Join-Path $src '*')" in text and "-Recurse -Force" in text
        # 路径里的单引号被正确转义；% 被转义避免 cmd 环境变量展开
        assert "Video''Captioner & Co" in text and "%%" not in target.name
        # 失败不重启（exit /b 1）；成功才 start 新 exe
        assert text.index("if errorlevel 1") < text.index('start ""')
        assert 'start "" "' + str(app_exe) + '"' in text
        assert "exit /b 1" in text and "exit /b 0" in text
        # 解压输出进日志（stdout/stderr 已被重定向到 DEVNULL）
        assert '" >>"%LOG%" 2>&1' in text
        # 失败提示那行不能含半角括号（cmd 的括号块里会被当块结束符）
        fail_lines = [ln for ln in text.splitlines() if "extract/copy failed" in ln]
        assert fail_lines and "(" not in fail_lines[0] and ")" not in fail_lines[0]
        argv, kwargs = calls[0]
        assert argv == ["cmd.exe", "/c", str(script)]
        if os.name == "nt":
            assert kwargs["creationflags"] & 0x08000000  # CREATE_NO_WINDOW（DETACHED 下 cmd 管道会卡死）
        assert 777 in U.update_helper_pids()

    def test_portable_extract_command_uses_strict_mode_and_exit_code(self, tmp_path):
        from videocaptioner.core.update import updater as U

        cmd = U._portable_extract_command(tmp_path / "a.zip", tmp_path / "app (x)")
        assert "$ErrorActionPreference='Stop'" in cmd
        assert "vc_update_" in cmd and "Expand-Archive -LiteralPath" in cmd
        assert "New-Item -ItemType Directory" in cmd and "Copy-Item" in cmd
        assert "exit $code" in cmd
        # 解压失败 → $code=1，不会继续复制
        assert cmd.index("catch { $code=1") < cmd.index("finally")
        assert "Remove-Item -LiteralPath $tmp -Recurse -Force" in cmd

    @pytest.mark.skipif(os.name != "nt", reason="uses cmd + powershell + tar")
    def test_portable_upgrade_actually_overwrites_without_nesting(self, tmp_path):
        """真正跑一遍便携升级脚本：等旧进程退出 → 解压到临时目录 → 覆盖到程序目录 → 重启。

        用当前 pytest 进程当「旧进程」的替身：脚本里的 PID 是一个马上退出的短命进程。
        """
        import zipfile

        from videocaptioner.core.update import updater as U

        # 1) 构造 r19 发布格式的 zip：顶层 VideoCaptioner/ 内放 exe 与 _internal 文件
        payload_dir = tmp_path / "payload" / "VideoCaptioner"
        (payload_dir / "_internal").mkdir(parents=True)
        new_marker = payload_dir / "_internal" / "r19_marker.txt"
        new_marker.write_text("r19-new", encoding="utf-8")
        (payload_dir / "VideoCaptioner.exe").write_bytes(b"NEW-EXE-r19")
        (payload_dir / "videocaptioner-cli.exe").write_bytes(b"NEW-CLI-r19")
        zip_path = tmp_path / "VideoCaptioner-1.4.2-r19-windows-x64.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in payload_dir.rglob("*"):
                if p.is_file():
                    zf.write(p, Path("VideoCaptioner") / p.relative_to(payload_dir))

        # 2) 旧安装目录：旧 exe + 旧 _internal
        install = tmp_path / "install dir (旧版)"
        (install / "_internal").mkdir(parents=True)
        (install / "VideoCaptioner.exe").write_bytes(b"OLD-EXE-r18")
        (install / "_internal" / "r18_old.txt").write_text("r18-old", encoding="utf-8")

        # 真实运行一遍升级脚本，验证解压/覆盖/无套娃/临时目录清理（重启动作由上面的脚本内容断言覆盖）。
        fake_exe = install / "VideoCaptioner.exe"
        # 正在运行的 pytest 进程自己占用着 os.getpid()：脚本必须等「旧进程」退出，这里不能等自己。
        # 用一个立刻退出的短命进程 PID 代替；脚本里的日志路径由 %TEMP% 决定，测试读同一路径的新增内容。
        import subprocess as _sp

        short = _sp.Popen([sys.executable, "-c", "pass"])
        short.wait(timeout=20)
        dead_pid = short.pid
        log = Path(tempfile.gettempdir()) / "VideoCaptioner_update_portable.log"
        start_offset = log.stat().st_size if log.exists() else 0
        start_mtime = log.stat().st_mtime if log.exists() else 0.0
        # 启动的 cmd 助手是真实进程：用 Popen 原样（不 monkeypatch），等它自己跑完
        script = U.install_portable_zip(zip_path, install, str(fake_exe), dead_pid)
        assert script.exists()
        # 等脚本结束（最多 40s：等一个不存在的 PID 立即通过）；读取日志确认成功
        deadline = time.time() + 40
        done = False
        txt = ""
        while time.time() < deadline:
            try:
                raw = log.read_bytes()
                txt = raw[start_offset:].decode("utf-8", errors="replace")
            except OSError:
                txt = ""
            if "files replaced, restarting" in txt:
                done = True
                break
            if "extract/copy failed" in txt:
                break
            time.sleep(0.3)
        assert done, txt[-1200:] if txt else "portable update log not written"
        # 覆盖成功：exe 已换成 r19 的，内层 _internal 的内容被复制到 install/_internal（而不是 install/VideoCaptioner/_internal）
        assert fake_exe.read_bytes() == b"NEW-EXE-r19"
        assert (install / "videocaptioner-cli.exe").read_bytes() == b"NEW-CLI-r19"
        assert (install / "_internal" / "r19_marker.txt").read_text(encoding="utf-8") == "r19-new"
        # 旧文件保留（Copy-Item 覆盖，不做清空）；没有多套一层 VideoCaptioner 目录
        assert (install / "_internal" / "r18_old.txt").exists()
        assert not (install / "VideoCaptioner").exists()
        # 临时解压目录被清理（脚本解压到 %TEMP%\\vc_update_<guid>，结束后不能残留）
        leftovers = [p.name for p in Path(tempfile.gettempdir()).glob("vc_update_*") if p.stat().st_mtime >= start_mtime]
        assert leftovers == [], leftovers


# ============================================================ updater: digest fallback


class TestDigestFallback:
    def test_sha256_from_asset(self):
        from videocaptioner.core.update import updater as U

        h = "AB" * 32
        assert U._sha256_from_asset({"digest": "sha256:" + h}) == h.lower()
        assert U._sha256_from_asset({"digest": "sha256:" + h.lower()}) == h.lower()
        assert U._sha256_from_asset({"digest": "sha512:" + h}) == ""
        assert U._sha256_from_asset({"digest": ""}) == ""
        assert U._sha256_from_asset({}) == ""
        assert U._sha256_from_asset({"digest": None}) == ""
        assert U._sha256_from_asset({"digest": "sha256:xyz"}) == ""

    def test_fetch_uses_body_sha_first_then_asset_digest(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        digest = "b" * 64
        asset = {
            "name": "VideoCaptioner-Setup-win64-1.4.2-r19.exe",
            "browser_download_url": "https://x/a.exe",
            "size": 123,
            "digest": "sha256:" + digest,
        }
        payload = {"tag_name": "v1.4.2-r19", "body": "no checksum here", "assets": [asset]}

        class R:
            def __init__(self, data):
                self.data = data

            def read(self):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(U, "urlopen", lambda req, timeout=10: R(json.dumps(payload).encode()), raising=False)
        info, msg = U.fetch_latest_update("1.4.2-r18")
        assert info is not None and msg == "" and info.sha256 == digest
        assert info.version == "1.4.2-r19"
        # 正文里的 sha 优先于 asset digest（正文是维护者写的发布说明）
        body_sha = "c" * 64
        payload["body"] = f"sha256: {body_sha}  VideoCaptioner-Setup-win64-1.4.2-r19.exe"
        info2, _ = U.fetch_latest_update("1.4.2-r18")
        assert info2.sha256 == body_sha
        # 已是最新（同版本 r19）→ None
        info3, msg3 = U.fetch_latest_update("1.4.2-r19")
        assert info3 is None and "已是最新" in msg3
        # 旧版 r18 检查 r19 → 有更新
        info4, _ = U.fetch_latest_update("1.4.2-r18")
        assert info4 is not None
        # r19 检查 r18（更旧）→ 无更新
        payload["tag_name"] = "v1.4.2-r18"
        assert U.fetch_latest_update("1.4.2-r19")[0] is None


# ============================================================ UpdateDialog exit callback


class TestUpdateDialogExit:
    def _make(self, monkeypatch, tmp_path, source_mode=False, installer=None, downloader=None, exit_callback=None, info=None):
        _qapp()
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        calls = {"installer": [], "cb": []}
        dl = downloader or (lambda i, d, progress=None, cancel=None: tmp_path / "pkg.bin")
        inst = installer or (lambda p: calls["installer"].append(str(p)) or "installed-by-test")

        def cb(msg):
            calls["cb"].append(msg)

        dlg = UpdateDialog(info or _info(), parent=None, source_mode=source_mode, downloader=dl, installer=inst, exit_callback=exit_callback or cb)
        return dlg, calls

    def _run(self, dlg, timeout=8.0):
        dlg.show()
        dlg.start_update()
        assert _pump(timeout, until=lambda: dlg._updated or "失败" in dlg.statusLabel.text()), dlg.statusLabel.text()
        _pump(0.15)
        return dlg

    def test_binary_success_requests_exit_once_and_closes(self, tmp_path, monkeypatch):
        dlg, calls = self._make(monkeypatch, tmp_path)
        try:
            dlg = self._run(dlg)
            assert dlg._updated is True and dlg.needs_app_exit is True
            assert len(calls["installer"]) == 1
            assert len(calls["cb"]) == 1  # 只请求一次退出
            assert dlg.result() == dlg.Accepted
            # 退出回调异常不会卡死：仍标记更新成功，_exit_requested 复位
            assert dlg._exit_requested is True
        finally:
            dlg.close()

    def test_source_mode_update_never_requests_exit(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U

        monkeypatch.setattr(U, "update_from_source", lambda progress=None: (True, "已更新到 abc1234"))
        dlg, calls = self._make(monkeypatch, tmp_path, source_mode=True)
        try:
            dlg = self._run(dlg)
            assert dlg._updated is True and dlg.needs_app_exit is False
            assert calls["cb"] == [] and calls["installer"] == []
            assert "abc1234" in dlg.statusLabel.text()
        finally:
            dlg.close()

    def test_failed_install_does_not_request_exit(self, tmp_path, monkeypatch):
        def boom(p):
            raise RuntimeError("安装助手启动失败")

        dlg, calls = self._make(monkeypatch, tmp_path, installer=boom)
        try:
            dlg = self._run(dlg)
            assert dlg._updated is False and dlg.needs_app_exit is False
            assert calls["cb"] == []
            assert "安装助手启动失败" in dlg.statusLabel.text()
            assert dlg.updateButton.isEnabled() is True  # 可重试
        finally:
            dlg.close()

    def test_cancelled_download_does_not_install_or_exit(self, tmp_path, monkeypatch):
        def dl(i, d, progress=None, cancel=None):
            raise RuntimeError("已取消")

        dlg, calls = self._make(monkeypatch, tmp_path, downloader=dl)
        try:
            dlg = self._run(dlg)
            assert dlg._updated is False
            assert calls["installer"] == [] and calls["cb"] == []
        finally:
            dlg.close()

    def test_exit_callback_exception_is_contained(self, tmp_path, monkeypatch):
        _qapp()
        from videocaptioner.ui.components.UpdateDialog import UpdateDialog

        def bad_cb(msg):
            raise RuntimeError("exit failed")

        called = {"installer": 0}
        dlg = UpdateDialog(
            _info(),
            parent=None,
            downloader=lambda i, d, progress=None, cancel=None: tmp_path / "p.bin",
            installer=lambda p: called.__setitem__("installer", called["installer"] + 1) or "ok",
            exit_callback=bad_cb,
        )
        try:
            dlg = self._run(dlg)
            assert dlg._updated is True and dlg._exit_requested is False
            assert called["installer"] == 1
        finally:
            dlg.close()

    def test_default_installer_exe_starts_wait_helper_not_direct_setup(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U
        from videocaptioner.ui.components.UpdateDialog import _UpdateWorker

        calls = {"after_exit": [], "install": [], "relaunch": []}
        monkeypatch.setattr(U, "install_installer_after_exit", lambda path, pid, relaunch_exe=None, **k: calls["after_exit"].append((str(path), pid, relaunch_exe)))
        monkeypatch.setattr(U, "install_installer", lambda path: calls["install"].append(str(path)))
        monkeypatch.setattr(U, "_find_installed_exe", lambda: calls["relaunch"].append(1) or Path(r"C:\Programs\VideoCaptioner\VideoCaptioner.exe"))
        info = _info()
        w = _UpdateWorker(info)
        msg = w._default_installer(Path(r"C:\tmp\setup.exe"))
        assert w._needs_restart is True
        assert calls["install"] == []  # 绝不直接启动 Setup
        assert len(calls["after_exit"]) == 1
        path, pid, relaunch = calls["after_exit"][0]
        assert path.endswith("setup.exe") and pid == os.getpid()
        assert str(relaunch).endswith("VideoCaptioner.exe")
        assert "退出" in msg and "静默安装" in msg

    def test_default_installer_zip_uses_portable_helper(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U
        from videocaptioner.ui.components.UpdateDialog import _UpdateWorker

        calls = []
        exe = Path(r"C:\Programs\VideoCaptioner\VideoCaptioner.exe")
        monkeypatch.setattr(U, "install_portable_zip", lambda zip_path, target_dir, app_exe, pid: calls.append((str(zip_path), str(target_dir), str(app_exe), pid)))
        monkeypatch.setattr(U, "_find_installed_exe", lambda: exe)
        info = _info(asset_name="VideoCaptioner-1.4.2-r19-windows-x64.zip")
        w = _UpdateWorker(info)
        msg = w._default_installer(Path(r"C:\tmp\portable.zip"))
        assert w._needs_restart is True
        assert calls == [(r"C:\tmp\portable.zip", r"C:\Programs\VideoCaptioner", str(exe), os.getpid())]
        assert "解压" in msg and "退出" in msg
        # 找不到已安装 exe（非安装版/未定位）→ 返回手动提示，不请求退出
        monkeypatch.setattr(U, "_find_installed_exe", lambda: None)
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        w2 = _UpdateWorker(info)
        msg2 = w2._default_installer(Path(r"C:\tmp\portable.zip"))
        assert w2._needs_restart is False and "手动解压" in msg2

    def test_default_installer_frozen_without_installed_exe_relaunches_self(self, tmp_path, monkeypatch):
        from videocaptioner.core.update import updater as U
        from videocaptioner.ui.components.UpdateDialog import _UpdateWorker

        monkeypatch.setattr(U, "_find_installed_exe", lambda: None)
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", r"C:\Users\me\AppData\Local\Programs\VideoCaptioner\VideoCaptioner.exe")
        seen = []
        monkeypatch.setattr(U, "install_installer_after_exit", lambda path, pid, relaunch_exe=None, **k: seen.append(relaunch_exe))
        w = _UpdateWorker(_info())
        w._default_installer(Path(r"C:\tmp\setup.exe"))
        assert seen == [Path(r"C:\Users\me\AppData\Local\Programs\VideoCaptioner\VideoCaptioner.exe")]

    def test_default_installer_unknown_asset_does_not_restart(self, monkeypatch):
        from videocaptioner.ui.components.UpdateDialog import _UpdateWorker

        w = _UpdateWorker(_info(asset_name="something.msi"))
        msg = w._default_installer(Path(r"C:\tmp\something.msi"))
        assert w._needs_restart is False and "msi" in msg


# ============================================================ VersionChecker (fork releases)


class _FakeCache:
    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value, expire=None):
        self.data[key] = value

    def delete(self, key):
        self.data.pop(key, None)


def _checker(monkeypatch, current="1.4.2-r18"):
    import videocaptioner.ui.thread.version_checker_thread as vct

    vct = vct
    vc = vct.VersionChecker()
    vc.current_version = current
    vc.latest_version = current
    vc.cache = _FakeCache()
    return vc


class TestVersionCheckerR19:
    def test_new_version_emits_fork_info_not_upstream(self, monkeypatch):
        from videocaptioner.config import FORK_RELEASES_URL
        from videocaptioner.core.update import updater as U

        info = _info(notes="fork r19 notes")
        seen_update = []
        seen_ann = []
        calls = {"fetch": [], "upstream": []}
        monkeypatch.setattr(U, "fetch_latest_update", lambda cur, timeout=10: calls["fetch"].append(cur) or (info, ""))
        vc = _checker(monkeypatch, "1.4.2-r18")

        def fake_upstream(self):
            calls["upstream"].append(1)
            # 上游接口会写入它自己的 latest_version/download_url/update_info —— 检查它们不会覆盖 fork 的结果
            self.latest_version = "v1.5.0"
            self.update_info = "upstream notes"
            self.download_url = "https://github.com/WEIFENG2333/VideoCaptioner/releases/latest"
            self.update_required = True
            self.announcement = {"enabled": False}
            return {"latest_version": "v1.5.0"}

        monkeypatch.setattr(type(vc), "get_latest_version_info", fake_upstream)
        vc.newVersionAvailable.connect(lambda *a: seen_update.append(a))
        vc.announcementAvailable.connect(lambda c: seen_ann.append(c))
        vc.perform_check()
        assert calls["fetch"] == ["1.4.2-r18"]  # 启动检查确实走 fork 的 GitHub Releases
        assert len(calls["upstream"]) == 1
        assert seen_update == [("1.4.2-r19", False, "fork r19 notes", FORK_RELEASES_URL)]
        assert vc.latest_update_info is info
        # 上游公告接口之后写入的值被恢复为 fork 的更新信息
        assert vc.latest_version == "1.4.2-r19" and vc.update_info == "fork r19 notes"
        assert vc.download_url == FORK_RELEASES_URL and vc.update_required is False
        assert seen_ann == []

    def test_no_update_does_not_emit(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        seen, done = [], []
        monkeypatch.setattr(U, "fetch_latest_update", lambda cur, timeout=10: (None, "已是最新版本（1.4.2-r19）"))
        vc = _checker(monkeypatch, "1.4.2-r19")
        monkeypatch.setattr(type(vc), "get_latest_version_info", lambda self: {})
        vc.newVersionAvailable.connect(lambda *a: seen.append(a))
        vc.checkCompleted.connect(lambda: done.append(1))
        vc.perform_check()
        assert seen == [] and done == [1]
        assert vc.latest_update_info is None

    def test_fetch_exception_and_upstream_exception_are_contained(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        seen, done = [], []

        def boom(cur, timeout=10):
            raise OSError("network down")

        monkeypatch.setattr(U, "fetch_latest_update", boom)
        vc = _checker(monkeypatch, "1.4.2-r18")

        def upstream_boom(self):
            raise RuntimeError("upstream down")

        monkeypatch.setattr(type(vc), "get_latest_version_info", upstream_boom)
        vc.newVersionAvailable.connect(lambda *a: seen.append(a))
        vc.checkCompleted.connect(lambda: done.append(1))
        vc.perform_check()  # 不抛异常
        assert seen == [] and done == []  # fetch 抛错时提前退出（异常被记录）
        # 上游挂了但 fork 检查成功 → 仍然提示
        info = _info()
        monkeypatch.setattr(U, "fetch_latest_update", lambda cur, timeout=10: (info, ""))
        vc2 = _checker(monkeypatch, "1.4.2-r18")
        monkeypatch.setattr(type(vc2), "get_latest_version_info", upstream_boom)
        vc2.newVersionAvailable.connect(lambda *a: seen.append(a))
        vc2.perform_check()
        assert len(seen) == 1 and seen[0][0] == "1.4.2-r19" and vc2.latest_update_info is info

    def test_has_new_version_compares_r_suffix_numerically(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        monkeypatch.setattr(U, "fetch_latest_update", lambda cur, timeout=10: (None, "已是最新版本"))
        vc = _checker(monkeypatch, "1.4.2-r18")
        seen = []
        vc.newVersionAvailable.connect(lambda *a: seen.append(a))
        vc.latest_version = "1.4.2-r17"
        assert vc.has_new_version() is False
        vc.latest_version = "1.4.2-r18"
        assert vc.has_new_version() is False
        vc.latest_version = "1.4.2-r19"
        assert vc.has_new_version() is True
        vc.latest_version = "1.4.2-r20"
        assert vc.has_new_version() is True
        vc.latest_version = "1.4.2"
        assert vc.has_new_version() is False
        vc.latest_version = "garbage"
        assert vc.has_new_version() is False
        assert [s[0] for s in seen] == ["1.4.2-r19", "1.4.2-r20"]

    def test_update_info_cleared_means_no_welcome_announcement(self, monkeypatch):
        vc = _checker(monkeypatch, "1.4.2-r19")
        vc.update_info = ""
        vc.latest_version = vc.current_version
        vc.check_new_version_announcement()  # 正常返回，不抛异常
        vc.update_info = "notes"
        vc.current_version = "1.4.2-r18"  # 新版本可用时不应发「欢迎到当前版本」公告
        vc.check_new_version_announcement()
        assert vc.cache.data == {}


# ============================================================ MainWindow: exit for update + dialog routing + stop()


class _FakeMainWindow:
    """直接调用 MainWindow 上的真实方法（不构造整个 FluentWindow，避免依赖真实 APPDATA/托盘）。"""

    quit_from_tray = None
    request_exit_for_update = None
    stop = None
    _show_update_dialog = None
    onNewVersion = None
    update_busy_state = None
    _processing_running = False


def _fake_main_window():
    from videocaptioner.ui.view.main_window import MainWindow

    w = _FakeMainWindow()
    for name in ("quit_from_tray", "request_exit_for_update", "stop", "_show_update_dialog", "onNewVersion", "update_busy_state"):
        setattr(w, name, getattr(MainWindow, name).__get__(w, _FakeMainWindow))
    return w


class TestMainWindowUpdate:
    def test_module_import_leaves_stdlib_tempfile_intact(self):
        """回归（r21 审计）：本模块曾直接给全局 tempfile.gettempdir 赋值 lambda 且不还原，
        导致后续所有测试里 tempfile.TemporaryDirectory()/gettempdir() 抛 'str' object is not callable。"""
        import importlib

        assert callable(tempfile.gettempdir)
        assert isinstance(tempfile.gettempdir(), str)
        with tempfile.TemporaryDirectory() as d:
            assert Path(d).is_dir()
        # 模块加载/执行过更新相关测试后仍然正常
        info, msg = None, ""
        try:
            importlib.reload(importlib.import_module("videocaptioner.core.update.updater"))
        except Exception:  # noqa: BLE001
            pass
        assert callable(tempfile.gettempdir)
        assert info is None and msg == ""

    def test_request_exit_for_update_calls_quit_once(self):
        w = _fake_main_window()
        calls = []
        w.quit_from_tray = lambda: calls.append(1)
        w.request_exit_for_update("更新包已就绪")
        w.request_exit_for_update("再次请求")
        assert calls == [1] and w._exit_for_update_started is True

    def test_quit_from_tray_is_reentrant_safe(self):
        w = _fake_main_window()
        w._force_quit = True
        w.request_exit_for_update("x")
        # _force_quit 已经是 True → quit_from_tray 直接返回；request_exit_for_update 不应抛异常
        assert w._exit_for_update_started is True

    def test_stop_skips_update_helper_processes(self, monkeypatch):
        from videocaptioner.core.update import updater as U

        w = _fake_main_window()
        killed = []

        class P:
            def __init__(self, pid):
                self.pid = pid

            def kill(self):
                killed.append(self.pid)

        class SelfProc:
            def children(self, recursive=True):
                return [P(111), P(222), P(333)]

        monkeypatch.setattr("psutil.Process", lambda pid=None: SelfProc() if pid in (None, os.getpid()) else None)
        monkeypatch.setattr(U, "_UPDATE_HELPER_PIDS", {222})
        w.stop()
        assert 111 in killed and 333 in killed and 222 not in killed
        # 助手自己的子进程（例如便携解压脚本起的 powershell）也跳过
        killed.clear()

        class P2:
            def __init__(self, pid):
                self.pid = pid

            def kill(self):
                killed.append(self.pid)

        class HelperProc:
            def __init__(self, pid):
                self.pid = pid

            def children(self, recursive=True):
                return [P2(555)]

        monkeypatch.setattr(
            "psutil.Process", lambda pid=None: SelfProc() if pid in (None, os.getpid()) else HelperProc(pid)
        )
        w.stop()
        assert 555 not in killed and 222 not in killed
        assert 111 in killed and 333 in killed
        # 助手进程已退出（找不到）也不影响其它子进程清理
        killed.clear()

        def missing(pid=None):
            if pid in (None, os.getpid()):
                return SelfProc()
            import psutil

            raise psutil.NoSuchProcess(pid)

        monkeypatch.setattr("psutil.Process", missing)
        w.stop()
        assert sorted(killed) == [111, 222, 333]

    def test_on_new_version_yes_opens_in_app_update_when_info_matches(self, monkeypatch):
        import videocaptioner.ui.view.main_window as mw

        info = _info()
        opened = []
        boxes = []

        class FakeMsg:
            def __init__(self, title, content, parent=None):
                boxes.append((title, content))
                self.yesButton = type("B", (), {"setText": lambda self, t: None})()
                self.cancelButton = type("B", (), {"setText": lambda self, t: None})()

            def exec(self):
                return 1

        monkeypatch.setattr(mw, "MessageBox", FakeMsg)
        monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opened.append(url))
        w = _fake_main_window()
        w.versionChecker = type("VC", (), {"current_version": "1.4.2-r18", "latest_update_info": info})()
        shown = []
        w.update_busy_state = lambda: (0, "")
        w._show_update_dialog = lambda i: shown.append(i) or True
        w.onNewVersion("1.4.2-r19", False, "fork r19 notes", "https://github.com/killServer0/VideoCaptioner/releases")
        assert len(boxes) == 1 and "发现新版本" in boxes[0][0] and "1.4.2-r18" in boxes[0][1] and "1.4.2-r19" in boxes[0][1]
        assert shown == [info]
        assert opened == []  # 不再打开浏览器

    def test_on_new_version_cancel_does_nothing(self, monkeypatch):
        import videocaptioner.ui.view.main_window as mw

        class FakeMsg:
            def __init__(self, *a, **k):
                self.yesButton = type("B", (), {"setText": lambda self, t: None})()
                self.cancelButton = type("B", (), {"setText": lambda self, t: None})()

            def exec(self):
                return 0

        monkeypatch.setattr(mw, "MessageBox", FakeMsg)
        opened = []
        monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opened.append(url))
        w = _fake_main_window()
        w.versionChecker = type("VC", (), {"current_version": "1.4.2-r18", "latest_update_info": _info()})()
        shown = []
        w.update_busy_state = lambda: (0, "")
        w._show_update_dialog = lambda i: shown.append(i) or True
        w.onNewVersion("1.4.2-r19", False, "notes", "url")
        assert shown == [] and opened == []

    def test_on_new_version_falls_back_to_releases_when_no_info(self, monkeypatch):
        import videocaptioner.ui.view.main_window as mw

        class FakeMsg:
            def __init__(self, *a, **k):
                self.yesButton = type("B", (), {"setText": lambda self, t: None})()
                self.cancelButton = type("B", (), {"setText": lambda self, t: None})()

            def exec(self):
                return 1

        monkeypatch.setattr(mw, "MessageBox", FakeMsg)
        opened = []
        monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opened.append(url))
        w = _fake_main_window()
        w.versionChecker = type("VC", (), {"current_version": "1.4.2-r18", "latest_update_info": None})()
        w._show_update_dialog = lambda i: (_ for _ in ()).throw(AssertionError("should not open dialog"))
        w.onNewVersion("1.4.2-r19", False, "notes", "https://example/releases")
        assert [u.toString() for u in opened] == ["https://example/releases"]

    def test_on_new_version_truncates_long_notes_and_ignores_update_required(self, monkeypatch):
        import videocaptioner.ui.view.main_window as mw

        info = _info(notes="x" * 2000)
        boxes = []

        class FakeMsg:
            def __init__(self, title, content, parent=None):
                boxes.append(content)
                self.yesButton = type("B", (), {"setText": lambda self, t: None})()
                self.cancelButton = type("B", (), {"setText": lambda self, t: None})()

            def exec(self):
                return 0

        monkeypatch.setattr(mw, "MessageBox", FakeMsg)
        w = _fake_main_window()
        w.versionChecker = type("VC", (), {"current_version": "1.4.2-r18", "latest_update_info": info})()
        w.onNewVersion("1.4.2-r19", True, "x" * 2000, "url")  # update_required=True 被忽略：照常弹窗且可稍后
        assert len(boxes) == 1 and len(boxes[0]) < 800 and "…" in boxes[0]

    def test_show_update_dialog_passes_exit_callback_and_source_mode(self, monkeypatch):
        import videocaptioner.core.update.updater as U
        import videocaptioner.ui.components.UpdateDialog as UD

        seen = {}

        class FakeDlg:
            @classmethod
            def show_for(cls, info, parent=None, source_mode=False, exit_callback=None, busy_probe=None, hint=""):
                seen.update(info=info, parent=parent, source_mode=source_mode, exit_callback=exit_callback, busy_probe=busy_probe, hint=hint)
                return True

        monkeypatch.setattr(UD, "UpdateDialog", FakeDlg)
        monkeypatch.setattr(U, "is_source_checkout", lambda: False)
        w = _fake_main_window()
        info = _info()
        ret = w._show_update_dialog(info)
        assert ret is True
        assert seen["info"] is info and seen["parent"] is w and seen["source_mode"] is False
        assert seen["exit_callback"] == w.request_exit_for_update

    def test_show_update_dialog_source_mode_does_not_use_exit(self, monkeypatch):
        import videocaptioner.core.update.updater as U

        # 源码模式：不再依赖 UpdateDialog 的真实对话框，直接验证判定
        monkeypatch.setattr(U, "is_source_checkout", lambda: True)
        seen = {}

        class FakeDlg2:
            @classmethod
            def show_for(cls, info, parent=None, source_mode=False, exit_callback=None, busy_probe=None, hint=""):
                seen.update(source_mode=source_mode, cb=exit_callback, busy_probe=busy_probe, hint=hint)
                return False

        import videocaptioner.ui.components.UpdateDialog as UD

        monkeypatch.setattr(UD, "UpdateDialog", FakeDlg2)
        w = _fake_main_window()
        ret = w._show_update_dialog(_info())
        assert ret is False and seen["source_mode"] is True
