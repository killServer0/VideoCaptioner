"""r29：反馈入口改造（选择登录 GitHub 在软件内发 issue / 不登录打开网页 + 标题栏问号按钮）。

守的是用户能感知到的行为：
* 点「提供反馈」或标题栏问号 → 弹出两个写清楚说明的选项；不登录时打开的是 issues 网页、不弹别的框；
* 选登录：没装 gh 会自动下载官方 CLI（走 HTTP，校验 SHA-256，坏包不落盘不执行）；已装 gh 则走设备码登录；
* 登录后直接在软件里填标题/正文 → 用当前账号建 issue 并给出链接；失败能看原因并重试；空标题/空正文不发请求；
* 「退出 GitHub 登录」真的把本机 gh 的登录清掉，之后再点反馈要重新登录。

测试替身只有两种：一个按真实 gh 命令行协议说话的小可执行文件（验证软件与 gh 的交互、临时文件正文、
中文/引号不被命令行拆坏），以及本地 HTTP 服务（验证下载/校验/失败分支）。不联网、不碰真实 GitHub 账号。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import threading
import time
import zipfile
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


def _dispose(*widgets, wait: float = 0.45) -> None:
    """关闭并处理完淡出动画后再销毁（MaskDialogBase 的 100ms 淡出回调落在已删控件上会崩）。"""
    for w in widgets:
        try:
            if hasattr(w, "isVisible") and w.isVisible() and hasattr(w, "reject"):
                w.reject()
        except Exception:  # noqa: BLE001
            pass
    _pump(wait)
    for w in widgets:
        try:
            w.deleteLater()
        except Exception:  # noqa: BLE001
            pass
    _pump(0.05)


# ============================================================================ 假 gh（独立进程，按真实 gh 的命令行协议）
_FAKE_GH_PY = r'''
import json, os, sys, time
from pathlib import Path
d = Path(os.environ["FAKE_GH_DIR"])
args = sys.argv[1:]
# 像真实 gh 一样始终输出 UTF-8（不受本机代码页影响）
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass
def ev(name):
    with open(d / "events.log", "a", encoding="utf-8") as f:
        f.write(name + "\n")
def state():
    if (d / "logged_in").exists():
        return (d / "logged_in").read_text(encoding="utf-8").strip() or "TestOcto"
    return ""
def write_hosts(who):
    cfg = Path(os.environ["GH_CONFIG_DIR"]); cfg.mkdir(parents=True, exist_ok=True)
    if who:
        (cfg / "hosts.yml").write_text("github.com:\n    git_protocol: https\n    users:\n        %s:\n    user: %s\n" % (who, who), encoding="utf-8")
    else:
        try:
            (cfg / "hosts.yml").unlink()
        except FileNotFoundError:
            pass
if args[:1] == ["--version"]:
    ev("version")
    print("gh version 2.108.0 (2026-12-27)")
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    ev("auth status")
    slow = float(os.environ.get("FAKE_GH_STATUS_SLEEP", "0") or 0)
    if slow:
        time.sleep(slow)
    who = state()
    if who:
        print("github.com\n  \u2713 Logged in to github.com account %s (keyring)\n  - Active account: true" % who)
        sys.exit(0)
    print("You are not logged into any GitHub hosts. Run gh auth login to authenticate.", file=sys.stderr)
    sys.exit(1)
if args[:2] == ["auth", "token"]:
    ev("auth token")
    if state():
        print("gho_faketoken123")
        sys.exit(0)
    sys.exit(1)
if args[:2] == ["auth", "login"]:
    ev("login")
    if os.environ.get("FAKE_GH_LOGIN_FAIL"):
        print("error: authentication failed: timed out waiting for authorization", flush=True)
        sys.exit(1)
    print("! One-time code (ABCD-1234) copied to clipboard", flush=True)
    print("Open this URL to continue in your web browser: https://github.com/login/device", flush=True)
    time.sleep(float(os.environ.get("FAKE_GH_LOGIN_SLEEP", "0.3")))
    (d / "logged_in").write_text("TestOcto", encoding="utf-8")
    write_hosts("TestOcto")
    print("\u2713 Logged in as TestOcto", flush=True)
    sys.exit(0)
if args[:2] == ["auth", "logout"]:
    ev("logout")
    who = state()
    user = ""
    if "--user" in args:
        user = args[args.index("--user") + 1]
    if who and user and user != who:
        print("not logged in to github.com account %s" % user, file=sys.stderr)
        sys.exit(1)
    try:
        (d / "logged_in").unlink()
    except FileNotFoundError:
        pass
    write_hosts("")
    print("\u2713 Logged out of github.com account %s" % (who or "TestOcto"))
    sys.exit(0)
if args[:1] == ["repo"]:
    rs = float(os.environ.get("FAKE_GH_REPO_SLEEP", "0") or 0)
    if rs:
        time.sleep(rs)
    print("false" if os.environ.get("FAKE_GH_ISSUES", "true") == "false" else "true")
    sys.exit(0)
if args[:2] == ["issue", "create"]:
    title = body = repo = ""
    i = 2
    while i < len(args):
        a = args[i]
        if a in ("-t", "--title"):
            title = args[i + 1]; i += 2
        elif a in ("-F", "--body-file"):
            body = Path(args[i + 1]).read_text(encoding="utf-8"); i += 2
        elif a in ("-R", "--repo"):
            repo = args[i + 1]; i += 2
        else:
            i += 1
    (d / "issue.json").write_text(json.dumps({"title": title, "body": body, "repo": repo}, ensure_ascii=False), encoding="utf-8")
    ev("issue:" + title)
    fail = os.environ.get("FAKE_GH_ISSUE_FAIL", "")
    if fail == "auth":
        print("HTTP 401: Bad credentials (https://api.github.com/graphql)", file=sys.stderr)
        sys.exit(1)
    if fail == "disabled" or os.environ.get("FAKE_GH_ISSUES", "true") == "false":
        print("the 'killServer0/VideoCaptioner' repository has disabled issues", file=sys.stderr)
        sys.exit(1)
    if fail == "net":
        print("Post \"https://api.github.com/graphql\": dial tcp: lookup api.github.com: no such host", file=sys.stderr)
        sys.exit(1)
    print("https://github.com/killServer0/VideoCaptioner/issues/321")
    sys.exit(0)
print("fake gh: unsupported args", args, file=sys.stderr)
sys.exit(2)
'''


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    """独立进程的假 gh：真按命令行协议回应，软件怎么调它、传了什么都能查到。"""
    d = tmp_path / "fakegh"
    d.mkdir()
    (d / "fake_gh.py").write_text(_FAKE_GH_PY, encoding="utf-8")
    py = sys.executable
    if os.name == "nt":
        cmd = d / "gh.cmd"
        cmd.write_text(f'@echo off\r\n"{py}" "{d / "fake_gh.py"}" %*\r\n', encoding="ascii")
        exe = cmd
    else:
        exe = d / "gh"
        exe.write_text(f'#!/bin/sh\nexec "{py}" "{d / "fake_gh.py"}" "$@"\n', encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setenv("FAKE_GH_DIR", str(d))
    monkeypatch.setenv("VIDEOCAPTIONER_GH_PATH", str(exe))
    cfg = tmp_path / "gh_config"
    cfg.mkdir(exist_ok=True)
    monkeypatch.setenv("GH_CONFIG_DIR", str(cfg))
    for k in ("FAKE_GH_ISSUE_FAIL", "FAKE_GH_LOGIN_FAIL", "FAKE_GH_ISSUES", "FAKE_GH_STATUS_SLEEP", "FAKE_GH_REPO_SLEEP"):
        monkeypatch.delenv(k, raising=False)
    return d, exe


def _hosts(fake_gh, login: str = "TestOcto") -> None:
    """直接写/删假 gh 的 hosts.yml（模拟原先已登录、但没有走本软件 login 的状态）。"""
    cfg = Path(os.environ["GH_CONFIG_DIR"])
    hosts = cfg / "hosts.yml"
    if login:
        hosts.write_text("github.com:\n    git_protocol: https:\n    users:\n        %s:\n    user: %s\n" % (login, login), encoding="utf-8")
    elif hosts.exists():
        hosts.unlink()


def _login(fake_gh, login: str = "TestOcto") -> None:
    if login:
        (fake_gh[0] / "logged_in").write_text(login, encoding="utf-8")
    elif (fake_gh[0] / "logged_in").exists():
        (fake_gh[0] / "logged_in").unlink()
    _hosts(fake_gh, login)


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    """隔离应用数据目录：不碰本机真实 AppData/cache。"""
    import videocaptioner.config as vc

    appdata = tmp_path / "appdata"
    (appdata / "bin").mkdir(parents=True)
    monkeypatch.setattr(vc, "APPDATA_PATH", appdata)
    monkeypatch.setattr(vc, "BIN_PATH", appdata / "bin")
    return appdata


@pytest.fixture(autouse=True)
def opened_urls(monkeypatch, tmp_path_factory):
    """记录 QDesktopServices 要打开的地址（绝不真的拉起浏览器）；并隔离应用数据与 gh 配置目录。

    r30 起 check_auth() 读本机 gh 的 hosts.yml / 凭据（很快），所以即使是不需要假 gh 的用例也必须把
    APPDATA_PATH 和 GH_CONFIG_DIR 指到临时目录，绝不能读到开发机上真实登录的账号。
    """
    import videocaptioner.config as vc
    import videocaptioner.ui.components.FeedbackDialog as FD
    from videocaptioner.core import feedback as fb

    fb.invalidate_auth_cache()
    fb._GH_VERSION_CACHE.clear()
    iso = tmp_path_factory.mktemp("vc_iso")
    monkeypatch.setattr(vc, "APPDATA_PATH", iso)
    monkeypatch.setattr(vc, "BIN_PATH", iso / "bin")
    # r31：反馈默认会附带「当天的日志」——测试里日志目录也必须隔离，绝不能读到开发机真实日志
    monkeypatch.setattr(vc, "LOG_PATH", iso / "logs")
    monkeypatch.setenv("GH_CONFIG_DIR", str(iso / "gh_config"))
    # 默认「本机没有 gh」：否则会找到开发机真实安装的 gh，并从 Windows 凭据管理器读到真实登录
    # （gh auth token 不受 GH_CONFIG_DIR 隔离）。需要假 gh 的用例由 fake_gh fixture 设置 VIDEOCAPTIONER_GH_PATH。
    monkeypatch.setattr(fb, "gh_candidates", lambda: [])
    monkeypatch.setenv("VIDEOCAPTIONER_GH_PATH", str(iso / "no-such-gh.exe"))
    urls: list[str] = []
    monkeypatch.setattr(FD, "_open_url", lambda url: (urls.append(url), True)[1])
    return urls


# ============================================================================ 核心（无 Qt）
class TestGhCliCore:
    def test_home_checks_gh_login_state_and_token(self, fake_gh):
        from videocaptioner.core import feedback as fb

        st = fb.check_auth()
        assert st.installed and not st.logged_in and st.version == "2.108.0"
        assert "尚未登录" in st.summary
        assert fb.get_token() == ""
        assert fb.login_succeeded("✓ Logged in as TestOcto")
        assert fb.login_already_done("you're already logged in to github.com as TestOcto")
        assert not fb.login_succeeded("error: authentication failed")
        assert fb.parse_device_code("! One-time code (D732-A69C) copied to clipboard") == "D732-A69C"
        assert fb.parse_device_code("nothing here") == ""

    def test_device_flow_creates_issue_with_title_and_body_intact(self, fake_gh):
        from videocaptioner.core import feedback as fb

        d, exe = fake_gh
        proc = fb.start_login_web(str(exe))
        out = ""
        for line in proc.stdout:
            out += line
        assert proc.wait(timeout=15) == 0
        assert "ABCD-1234" in out and "Logged in as TestOcto" in out
        st = fb.check_auth()
        assert st.logged_in and st.login == "TestOcto", st
        assert fb.get_token() == "gho_faketoken123"

        title = "标题 with spaces & 'single' \"double\" 符号"
        body = "第一行\n第二行 with 'quotes' and $dollar and %percent%\n第三行 中文"
        result = fb.create_issue_via_gh(fb.find_gh(), title, body)
        assert result.ok and result.number == 321
        assert result.url == "https://github.com/killServer0/VideoCaptioner/issues/321"
        sent = json.loads((d / "issue.json").read_text(encoding="utf-8"))
        assert sent == {"title": title, "body": body, "repo": "killServer0/VideoCaptioner"}

        ok, msg = fb.logout(fb.find_gh(), "TestOcto")
        assert ok, msg
        st2 = fb.check_auth()
        assert not st2.logged_in
        # 退出后不能再取到令牌
        assert fb.get_token() == ""

    def test_gh_failure_messages_are_actionable(self, fake_gh, monkeypatch):
        from videocaptioner.core import feedback as fb

        gh = fb.find_gh()
        monkeypatch.setenv("FAKE_GH_ISSUE_FAIL", "disabled")
        r = fb.create_issue_via_gh(gh, "t", "b")
        assert not r.ok and "关闭 issue" in r.message
        monkeypatch.setenv("FAKE_GH_ISSUE_FAIL", "auth")
        r = fb.create_issue_via_gh(gh, "t", "b")
        assert not r.ok and "登录已失效" in r.message
        monkeypatch.setenv("FAKE_GH_ISSUE_FAIL", "net")
        r = fb.create_issue_via_gh(gh, "t", "b")
        assert not r.ok and "网络" in r.message
        monkeypatch.delenv("FAKE_GH_ISSUE_FAIL")
        assert not fb.create_issue_via_gh(gh, "   ", "b").ok
        # 仓库关闭了 issues → 预检直接给说明
        monkeypatch.setenv("FAKE_GH_ISSUES", "false")
        note = fb.repo_issues_note(gh)
        assert "关闭" in note and "Settings" in note
        monkeypatch.setenv("FAKE_GH_ISSUES", "true")
        assert fb.repo_issues_note(gh) == ""

    def test_issue_body_gets_environment_footer_and_keeps_user_text(self):
        from videocaptioner.core import feedback as fb

        env = fb.environment_line("1.4.2-r29")
        assert "1.4.2-r29" in env and "系统：" in env
        out = fb.build_issue_body("我的正文", env)
        assert out.startswith("我的正文\n\n---\n") and "1.4.2-r29" in out
        assert fb.build_issue_body("只有正文", "") == "只有正文"

    def test_mode_state_roundtrip_never_stores_tokens(self, isolated_config):
        from videocaptioner.core import feedback as fb

        assert fb.get_mode() == fb.MODE_ASK
        fb.set_mode(fb.MODE_GITHUB, "OctoCat")
        data = json.loads(fb.state_path().read_text(encoding="utf-8"))
        assert data == {"mode": "github", "login": "OctoCat"}
        assert fb.get_mode() == fb.MODE_GITHUB
        fb.set_mode(fb.MODE_BROWSER)
        assert fb.get_mode() == fb.MODE_BROWSER
        assert json.loads(fb.state_path().read_text(encoding="utf-8")) == {"mode": "browser"}
        fb.set_mode("garbage")
        assert fb.get_mode() == fb.MODE_ASK
        # 损坏的 state 文件不会崩，按「未选择」处理
        fb.state_path().write_text("{not json", encoding="utf-8")
        assert fb.get_mode() == fb.MODE_ASK
        raw = fb.state_path().read_text(encoding="utf-8")
        assert "gho_" not in raw and "ghp_" not in raw

    def test_feedback_mode_summary_reflects_saved_choice(self, fake_gh, isolated_config):
        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import feedback_mode_summary

        assert "未选择" in feedback_mode_summary()
        fb.set_mode(fb.MODE_BROWSER)
        assert "不登录" in feedback_mode_summary()
        _login(fake_gh, "TestOcto")
        fb.set_mode(fb.MODE_GITHUB, "TestOcto")
        assert "TestOcto" in feedback_mode_summary()
        _login(fake_gh, "")
        assert "重新引导登录" in feedback_mode_summary()


# ============================================================================ gh 下载（本地 HTTP）
_GH_ZIP_NAME = "gh_9.9.9_windows_amd64.zip"


def _make_gh_zip(payload: bytes = b"fake gh binary") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("gh_9.9.9_windows_amd64/bin/gh.exe", payload)
        z.writestr("gh_9.9.9_windows_amd64/LICENSE", "MIT")
    return buf.getvalue()


class _ReleaseServer:
    """本地 HTTP：模拟 GitHub release API + 资产下载。"""

    def __init__(self, zip_bytes: bytes, *, digest: str = "", tag: str = "v9.9.9", status: int = 200, asset_name: str = _GH_ZIP_NAME):
        self.zip_bytes = zip_bytes
        self.digest = digest
        self.tag = tag
        self.status = status
        self.asset_name = asset_name
        self.hits: list[str] = []
        self._srv = None
        self._thread = None

    def start(self):
        import http.server

        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: D401
                pass

            def do_GET(self):  # noqa: N802
                outer.hits.append(self.path)
                if self.path == "/repos/cli/cli/releases/latest":
                    port = outer._srv.server_address[1]
                    asset = {
                        "name": outer.asset_name,
                        "browser_download_url": f"http://127.0.0.1:{port}/dl/{outer.asset_name}",
                        "size": len(outer.zip_bytes),
                    }
                    if outer.digest:
                        asset["digest"] = outer.digest
                    body = json.dumps({"tag_name": outer.tag, "assets": [asset]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/dl/"):
                    if outer.status != 200:
                        self.send_response(outer.status)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(outer.zip_bytes)))
                    self.end_headers()
                    self.wfile.write(outer.zip_bytes)
                else:
                    self.send_response(404)
                    self.end_headers()

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()


class _PatchedAPI:
    """把 core.feedback 里的 GitHub 地址改到本地服务（只替换地址，不改逻辑）。"""

    def __init__(self, monkeypatch, base: str):
        from videocaptioner.core import feedback as fb

        monkeypatch.setattr(fb, "GITHUB_API", base)
        monkeypatch.setattr(fb, "GH_CLI_REPO", "cli/cli")


class TestGhDownloader:
    def test_downloads_official_zip_verifies_sha_and_installs_gh(self, tmp_path, monkeypatch, isolated_config):
        from videocaptioner.core import feedback as fb

        z = _make_gh_zip()
        srv = _ReleaseServer(z, digest="sha256:" + hashlib.sha256(z).hexdigest()).start()
        try:
            _PatchedAPI(monkeypatch, f"http://127.0.0.1:{srv._srv.server_address[1]}")
            seen = []
            path = fb.download_and_install_gh(progress=seen.append)
            assert Path(path).is_file()
            assert Path(path).read_bytes() == b"fake gh binary"
            assert Path(path).parent == isolated_config / "bin" / "gh_cli"
            assert fb.find_gh() == str(fb.our_gh_path())  # 软件自己的 gh 优先被找到
            assert any("下载" in m for m in seen) and any("就绪" in m for m in seen)
            rel = fb.fetch_gh_release()
            assert rel.version == "9.9.9" and rel.size == len(z)
        finally:
            srv.stop()

    def test_bad_digest_is_refused_and_nothing_installed(self, tmp_path, monkeypatch, isolated_config):
        from videocaptioner.core import feedback as fb

        z = _make_gh_zip()
        srv = _ReleaseServer(z, digest="sha256:" + "0" * 64).start()
        try:
            _PatchedAPI(monkeypatch, f"http://127.0.0.1:{srv._srv.server_address[1]}")
            with pytest.raises(RuntimeError) as ei:
                fb.download_and_install_gh()
            assert "校验失败" in str(ei.value)
            assert not fb.our_gh_path().exists()
            assert not fb.our_gh_path().with_suffix(".tmp").exists()
        finally:
            srv.stop()

    def test_http_error_reports_and_cancel_stops(self, monkeypatch, isolated_config):
        from videocaptioner.core import feedback as fb

        z = _make_gh_zip()
        srv = _ReleaseServer(z, status=503).start()
        try:
            _PatchedAPI(monkeypatch, f"http://127.0.0.1:{srv._srv.server_address[1]}")
            with pytest.raises(RuntimeError) as ei:
                fb.download_and_install_gh()
            assert "503" in str(ei.value)
            assert not fb.our_gh_path().exists()
        finally:
            srv.stop()
        srv = _ReleaseServer(z, digest="sha256:" + hashlib.sha256(z).hexdigest()).start()
        try:
            _PatchedAPI(monkeypatch, f"http://127.0.0.1:{srv._srv.server_address[1]}")
            with pytest.raises(RuntimeError) as ei:
                fb.download_and_install_gh(cancel=lambda: True)
            assert "已取消" in str(ei.value)
            assert not fb.our_gh_path().exists()
        finally:
            srv.stop()

    def test_pick_gh_asset_for_each_platform(self):
        from videocaptioner.core import feedback as fb

        assets = [
            {"name": "gh_2.0.0_linux_amd64.tar.gz"},
            {"name": "gh_2.0.0_macOS_arm64.zip"},
            {"name": "gh_2.0.0_windows_amd64.zip"},
            {"name": "gh_2.0.0_windows_arm64.zip"},
            {"name": "checksums.txt"},
        ]
        assert fb.pick_gh_asset(assets, "win32", "AMD64")["name"].endswith("windows_amd64.zip")
        assert fb.pick_gh_asset(assets, "win32", "ARM64")["name"].endswith("windows_arm64.zip")
        assert fb.pick_gh_asset(assets, "darwin", "arm64")["name"].endswith("macOS_arm64.zip")
        assert fb.pick_gh_asset(assets, "linux", "x86_64")["name"].endswith("linux_amd64.tar.gz")
        assert fb.pick_gh_asset([{"name": "x.txt"}], "win32", "AMD64") is None


# ============================================================================ UI（offscreen 真窗口）
class TestFeedbackUi:
    def test_choice_dialog_has_two_clearly_explained_options(self, tmp_path, monkeypatch, fake_gh):
        from PyQt5.QtWidgets import QLabel, QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackChoiceDialog

        _qapp()
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        state = fb.AuthState(installed=True, logged_in=False, version="2.108.0")
        dlg = FeedbackChoiceDialog(host, gh_state=state)
        dlg.show()
        try:
            _pump(0.15)
            joined = "\n".join(w.text() for w in dlg.findChildren(QLabel) if w.text())
            # 两个选项都在，且各自说明了「会怎样」
            assert "登录我的 GitHub 账号" in joined and "不登录 GitHub 账号" in joined
            assert "凭据管理器" in joined
            assert "不保存任何登录凭证" in joined or "不会保存任何登录凭证" in joined
            assert "自动下载" in joined and "以后点反馈直接弹出" in joined
            assert "New issue" in joined and "自行登录 GitHub" in joined
            assert "github.com/killServer0/VideoCaptioner/issues" in joined
            assert dlg.loginBtn.text() == "登录 GitHub 并填写反馈"
            assert "网页" in dlg.webBtn.text()
            # 未登录时不显示「已登录」
            assert "当前已登录" not in joined
            # 点选项 2 → 选择 web 并关闭
            dlg.webBtn.click()
            _pump(0.2)
            assert dlg.choice == FeedbackChoiceDialog.WEB and not dlg.isVisible()
        finally:
            _dispose(dlg, host)

    def test_logged_in_state_is_shown_on_the_login_option(self):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackChoiceDialog

        _qapp()
        host = QWidget()
        dlg = FeedbackChoiceDialog(host, gh_state=fb.AuthState(installed=True, logged_in=True, login="TestOcto"))
        try:
            texts = "\n".join(w.text() for w in dlg.findChildren(type(dlg.introLabel)) if hasattr(w, "text") and w.text())
            assert "当前已登录：TestOcto" in texts
            assert "直接填写" in dlg.loginBtn.text()
        finally:
            _dispose(dlg, host)

    def test_web_option_only_opens_issue_page(self, monkeypatch, isolated_config):
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.ui.components.FeedbackDialog as FD
        from videocaptioner.core import feedback as fb

        _qapp()
        opened = []
        monkeypatch.setattr(FD, "open_feedback_page", lambda: opened.append(1) or True)

        class FakeChoice:
            WEB = "web"
            LOGIN = "login"

            def __init__(self, parent=None, **kw):
                self.choice = "web"

            def exec_(self):
                return 1

        monkeypatch.setattr(FD, "FeedbackChoiceDialog", FakeChoice)
        # 未登录状态（隔离本机真实 gh）
        monkeypatch.setattr(FD.fb, "check_auth", lambda *a, **k: FD.fb.AuthState(installed=False))
        host = QWidget()
        try:
            assert FD.start_feedback(host) == "web"
            assert opened == [1]
            assert fb.get_mode() == fb.MODE_BROWSER
            saved = json.loads((isolated_config / "feedback" / "state.json").read_text(encoding="utf-8"))
            assert saved == {"mode": "browser"}
        finally:
            _dispose(host)

    def test_remembered_browser_mode_opens_page_directly_on_later_clicks(self, isolated_config, monkeypatch, opened_urls):
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.ui.components.FeedbackDialog as FD
        from videocaptioner.config import FEEDBACK_URL
        from videocaptioner.core import feedback as fb

        _qapp()
        fb.set_mode(fb.MODE_BROWSER)

        class ExplodingChoice:
            def __init__(self, *a, **k):
                raise AssertionError("browser mode must not ask again")

        monkeypatch.setattr(FD, "FeedbackChoiceDialog", ExplodingChoice)
        host = QWidget()
        try:
            assert FD.start_feedback(host, entry="settings") == "web"
            assert FD.start_feedback(host, entry="titlebar") == "web"
            assert opened_urls == [FEEDBACK_URL, FEEDBACK_URL]
        finally:
            _dispose(host)

    def test_web_choice_is_remembered_for_later_clicks(self, fake_gh, isolated_config, opened_urls, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.ui.components.FeedbackDialog as FD
        from videocaptioner.config import FEEDBACK_URL
        from videocaptioner.core import feedback as fb

        _qapp()
        made = []

        class FakeChoice:
            WEB = "web"
            LOGIN = "login"

            def __init__(self, parent=None, **kw):
                made.append(1)
                self.choice = "web"

            def exec_(self):
                return 1

        monkeypatch.setattr(FD, "FeedbackChoiceDialog", FakeChoice)
        host = QWidget()
        try:
            assert FD.start_feedback(host) == "web"
            assert len(made) == 1 and opened_urls == [FEEDBACK_URL]
            assert fb.get_mode() == fb.MODE_BROWSER
            # 第二次：不再弹选项，直接开网页
            assert FD.start_feedback(host) == "web"
            assert len(made) == 1 and opened_urls == [FEEDBACK_URL, FEEDBACK_URL]
        finally:
            _dispose(host)

    def test_login_dialog_shows_device_code_and_finishes_logged_in(self, fake_gh, opened_urls):
        from PyQt5.QtWidgets import QApplication, QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import GhLoginDialog

        _qapp()
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        dlg = GhLoginDialog(host, gh_path=str(fake_gh[1]))
        dlg.show()
        try:
            _pump(0.1)
            assert dlg.yesButton.text() == "开始登录"
            dlg.yesButton.click()  # validate() 启动登录线程
            assert _pump(6.0, until=lambda: bool(dlg.device_code))
            # 一拿到验证码：自动复制 + 自动在浏览器打开 GitHub 授权页（只开一次）
            assert opened_urls == [fb.GH_LOGIN_URL]
            assert QApplication.clipboard().text() == "ABCD-1234"
            assert dlg.codeLabel.text() == "ABCD-1234" and dlg.codeRow.isVisible()
            assert "浏览器已打开 GitHub 授权页" in dlg.statusLabel.text()
            ok = _pump(10.0, until=lambda: dlg.logged_in)
            assert ok, dlg.errorLabel.text()
            assert opened_urls == [fb.GH_LOGIN_URL]
            assert dlg.login_name == "TestOcto"
            assert dlg.yesButton.text() == "完成" and dlg.yesButton.isEnabled()
            assert "TestOcto" in dlg.statusLabel.text()
            # 完成 → validate 返回 True 关闭
            assert dlg.validate() is True
        finally:
            _dispose(dlg, host)

    def test_login_dialog_reports_failure_and_allows_retry(self, fake_gh, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.FeedbackDialog import GhLoginDialog

        _qapp()
        monkeypatch.setenv("FAKE_GH_LOGIN_FAIL", "1")
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        dlg = GhLoginDialog(host, gh_path=str(fake_gh[1]))
        dlg.show()
        try:
            dlg.yesButton.click()
            assert _pump(10.0, until=lambda: dlg._phase == "failed")
            assert not dlg.logged_in
            assert dlg.errorLabel.isVisible() and "authentication failed" in dlg.errorLabel.text()
            assert dlg.yesButton.text() == "重试" and dlg.yesButton.isEnabled()
            # 重试成功
            monkeypatch.delenv("FAKE_GH_LOGIN_FAIL")
            dlg.yesButton.click()
            assert _pump(10.0, until=lambda: dlg.logged_in)
        finally:
            _dispose(dlg, host)

    def test_login_dialog_cancel_while_waiting_stops_worker(self, fake_gh, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.FeedbackDialog import GhLoginDialog

        _qapp()
        monkeypatch.setenv("FAKE_GH_LOGIN_SLEEP", "30")
        host = QWidget()
        dlg = GhLoginDialog(host, gh_path=str(fake_gh[1]))
        dlg.show()
        try:
            dlg.yesButton.click()
            assert _pump(5.0, until=lambda: bool(dlg.device_code))
            t0 = time.time()
            dlg.reject()
            assert time.time() - t0 < 6.0  # 取消不卡 30 秒
            assert not dlg.logged_in
        finally:
            _dispose(dlg, host)

    def test_compose_submits_with_account_and_shows_link(self, fake_gh, isolated_config):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

        _qapp()
        d, _exe = fake_gh
        state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", version="2.108.0", gh_path=str(fb.find_gh()))
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        dlg = FeedbackComposeDialog(host, state=state)
        dlg.show()
        try:
            _pump(0.15)
            assert "TestOcto" in dlg.accountLabel.text()
            assert _pump(8.0, until=lambda: dlg._repo_checked), "repo pre-check did not finish"
            assert dlg.repo_note == ""
            # 空标题不发请求
            dlg.yesButton.click()
            assert _pump(0.2, until=lambda: False) is False
            assert not (d / "issue.json").exists()
            dlg.titleEdit.setText("字幕烧录失败")
            # 空正文也不发
            dlg.yesButton.click()
            _pump(0.2)
            assert not (d / "issue.json").exists()
            dlg.bodyEdit.setPlainText("在路径带撇号的目录里烧录失败\n复现：把视频放在 Bob's 目录")
            dlg.yesButton.click()
            assert _pump(12.0, until=lambda: dlg.result is not None), dlg.resultLabel.text()
            assert dlg.result.ok and dlg.result.number == 321
            assert "已提交" in dlg.resultLabel.text() and "#321" in dlg.resultLabel.text()
            assert dlg.openIssueBtn.isVisible() and "issues/321" in dlg.openIssueBtn.url.toString()
            assert dlg.yesButton.text() == "完成"
            sent = json.loads((d / "issue.json").read_text(encoding="utf-8"))
            assert sent["title"] == "字幕烧录失败" and sent["repo"] == "killServer0/VideoCaptioner"
            assert sent["body"].startswith("在路径带撇号的目录里烧录失败\n复现：把视频放在 Bob's 目录")
            assert "---" in sent["body"] and "系统：" in sent["body"]
            # r30：提交成功 ⇒ 记住「github 模式 + 账号名」，下次点反馈直达填写框（不存令牌）
            assert fb.get_mode() == fb.MODE_GITHUB
            raw_state = (isolated_config / "feedback" / "state.json").read_text(encoding="utf-8")
            assert json.loads(raw_state) == {"mode": "github", "login": "TestOcto"}
            assert "gho_" not in raw_state and "token" not in raw_state.lower()
            assert fb.check_auth().logged_in and fb.check_auth().login == "TestOcto"
        finally:
            _dispose(dlg, host)

    def test_compose_failure_shows_reason_and_retry_succeeds(self, fake_gh, isolated_config, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

        _qapp()
        monkeypatch.setenv("FAKE_GH_ISSUE_FAIL", "net")
        state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", gh_path=str(fb.find_gh()))
        host = QWidget()
        dlg = FeedbackComposeDialog(host, state=state)
        dlg.show()
        try:
            dlg.titleEdit.setText("标题")
            dlg.bodyEdit.setPlainText("正文")
            dlg.yesButton.click()
            assert _pump(12.0, until=lambda: dlg.result is not None)
            assert not dlg.result.ok and "网络" in dlg.result.message
            assert "提交失败" in dlg.resultLabel.text()
            assert dlg.titleEdit.isEnabled() and dlg.bodyEdit.isEnabled()
            assert dlg.yesButton.text() == "重新提交" and dlg.yesButton.isEnabled()
            monkeypatch.delenv("FAKE_GH_ISSUE_FAIL")
            dlg.yesButton.click()  # 重试：必须真的再发一次（旧代码此时 _done=True 会直接关闭）
            assert _pump(12.0, until=lambda: dlg.result is not None and dlg.result.ok), dlg.resultLabel.text()
            assert dlg.result.ok and dlg.yesButton.text() == "完成"
        finally:
            _dispose(dlg, host)

    def test_compose_warns_when_repo_issues_disabled(self, fake_gh, isolated_config, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

        _qapp()
        monkeypatch.setenv("FAKE_GH_ISSUES", "false")
        state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", gh_path=str(fb.find_gh()))
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        dlg = FeedbackComposeDialog(host, state=state)
        dlg.show()
        try:
            assert _pump(8.0, until=lambda: dlg._repo_checked), "repo pre-check did not finish"
            assert dlg.warnLabel.isVisible() and "关闭" in dlg.warnLabel.text()
            dlg.titleEdit.setText("t")
            dlg.bodyEdit.setPlainText("b")
            dlg.yesButton.click()
            _pump(0.3)
            assert not (fake_gh[0] / "issue.json").exists()  # 预检已拦下，不让用户白发
            assert dlg.yesButton.isEnabled()
        finally:
            _dispose(dlg, host)

    def test_logout_button_clears_login_and_closes(self, fake_gh, isolated_config):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

        _qapp()
        (fake_gh[0] / "logged_in").write_text("TestOcto", encoding="utf-8")
        fb.set_mode(fb.MODE_GITHUB, "TestOcto")
        state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", gh_path=str(fb.find_gh()))
        host = QWidget()
        dlg = FeedbackComposeDialog(host, state=state)
        dlg.show()
        try:
            dlg.logoutBtn.click()
            assert _pump(8.0, until=lambda: dlg.logged_out)
            assert not fb.check_auth().logged_in
            assert fb.get_mode() == fb.MODE_ASK  # 退出后下次重新询问方式
            assert (fake_gh[0] / "events.log").read_text(encoding="utf-8").count("logout") == 1
            assert not dlg.isVisible()
        finally:
            _dispose(dlg, host)

    def test_start_feedback_logged_in_goes_directly_to_compose(self, fake_gh, isolated_config, monkeypatch):
        """已登录：点反馈不再弹两个选项，直接弹出「填写反馈」框。"""
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.ui.components.FeedbackDialog as FD
        from videocaptioner.core import feedback as fb

        _qapp()
        (fake_gh[0] / "logged_in").write_text("TestOcto", encoding="utf-8")
        fb.set_mode(fb.MODE_GITHUB, "TestOcto")
        seen = []

        class ExplodingChoice:
            def __init__(self, *a, **k):
                raise AssertionError("logged-in user must not see the choice dialog")

        class FakeCompose:
            def __init__(self, parent=None, **kw):
                self.result = None
                self.logged_out = False
                seen.append(kw["state"])

            def exec_(self):
                return 0

        monkeypatch.setattr(FD, "FeedbackChoiceDialog", ExplodingChoice)
        monkeypatch.setattr(FD, "FeedbackComposeDialog", FakeCompose)
        host = QWidget()
        try:
            assert FD.start_feedback(host) == "closed"
            assert len(seen) == 1 and seen[0].logged_in and seen[0].login == "TestOcto"
        finally:
            _dispose(host)

    def test_start_feedback_login_then_submit(self, fake_gh, isolated_config, monkeypatch):
        """完整编排：选登录 → (已退出状态) 弹登录框 → 完成后弹填写框 → 提交成功。"""
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.ui.components.FeedbackDialog as FD
        from videocaptioner.core import feedback as fb

        _qapp()
        assert not fb.check_auth().logged_in
        calls = []

        class FakeChoice:
            WEB = "web"
            LOGIN = "login"

            def __init__(self, parent=None, **kw):
                self.choice = "login"

            def exec_(self):
                calls.append("choice")
                return 1

        class FakeLogin:
            def __init__(self, parent=None, **kw):
                self.logged_in = False
                self.login_name = ""
                self._gh_path = str(fake_gh[1])

            def exec_(self):
                calls.append("login")
                (fake_gh[0] / "logged_in").write_text("TestOcto", encoding="utf-8")
                self.logged_in = True
                self.login_name = "TestOcto"
                return 1

        class FakeCompose:
            def __init__(self, parent=None, **kw):
                self.result = fb.IssueResult(ok=True, number=7, url="https://github.com/killServer0/VideoCaptioner/issues/7")
                self.logged_out = False
                calls.append(("compose", kw["state"].login))

            def exec_(self):
                calls.append("compose.exec")
                return 1

        monkeypatch.setattr(FD, "FeedbackChoiceDialog", FakeChoice)
        monkeypatch.setattr(FD, "GhLoginDialog", FakeLogin)
        monkeypatch.setattr(FD, "FeedbackComposeDialog", FakeCompose)
        host = QWidget()
        try:
            assert FD.start_feedback(host) == "submitted"
            assert calls[:2] == ["choice", "login"]
            assert ("compose", "TestOcto") in calls and "compose.exec" in calls
            assert calls.index(("compose", "TestOcto")) < calls.index("compose.exec")
            state_file = isolated_config / "feedback" / "state.json"
            raw = state_file.read_text(encoding="utf-8")
            assert json.loads(raw) == {"mode": "github", "login": "TestOcto"}
            assert "gho_" not in raw and "token" not in raw.lower()  # 只记选择，不存令牌
            assert fb.get_mode() == fb.MODE_GITHUB
        finally:
            _dispose(host)


# ============================================================================ 入口：标题栏问号按钮 + 设置页卡片
class TestEntryPoints:
    def test_main_window_has_question_button_left_of_window_controls(self, tmp_path, monkeypatch):
        """真 MainWindow：标题栏在 最小化/最大化/关闭 左边多一个问号（反馈）按钮，且可点击。"""

        import videocaptioner.config as vc

        _qapp()
        appdata = tmp_path / "appdata"
        (appdata / "cache").mkdir(parents=True)
        monkeypatch.setenv("VIDEOCAPTIONER_APPDATA", str(appdata))
        monkeypatch.setattr(vc, "APPDATA_PATH", appdata)
        from videocaptioner.ui.common.config import cfg

        _old_check = cfg.checkUpdateAtStartUp.value
        cfg.checkUpdateAtStartUp.value = False
        import videocaptioner.ui.components.FeedbackDialog as FD
        import videocaptioner.ui.view.main_window as mw

        opened = []
        monkeypatch.setattr(FD, "start_feedback", lambda parent=None, **kw: opened.append((parent, kw)) or "cancelled")
        monkeypatch.setattr(mw.MainWindow, "_check_ffmpeg", lambda self: None)
        monkeypatch.setattr(mw.MainWindow, "_restore_pending_jobs", lambda self: None)
        monkeypatch.setattr(mw.MainWindow, "_initTray", lambda self: None)
        w = mw.MainWindow()
        w.resize(1180, 900)
        try:
            _pump(0.4)
            bar = w.titleBar
            btn = getattr(bar, "feedbackBtn", None)
            assert btn is not None and btn.isVisible()
            xs = {n: getattr(bar, n).x() for n in ("feedbackBtn", "minBtn", "maxBtn", "closeBtn")}
            assert xs["feedbackBtn"] < xs["minBtn"] < xs["maxBtn"] < xs["closeBtn"]
            assert xs["minBtn"] - xs["feedbackBtn"] == btn.width()  # 紧挨着，中间没空档也没别的按钮
            assert btn.width() == bar.minBtn.width() and btn.height() == bar.minBtn.height()
            assert btn.toolTip() == "提供反馈"
            # 图标真的画出来了（不是空白按钮）
            pm = w.grab(btn.geometry().translated(bar.mapTo(w, btn.pos()))).toImage() if False else w.titleBar.grab(btn.geometry()).toImage()
            colors = {pm.pixel(x, y) for x in range(pm.width()) for y in range(pm.height())}
            assert len(colors) >= 2, "question-mark glyph not painted"
            # 点它 → 进入反馈流程（同一个 start_feedback，入口记为 titlebar）
            btn.click()
            _pump(0.2)
            assert len(opened) == 1 and opened[0][1].get("entry") == "titlebar"
        finally:
            cfg.checkUpdateAtStartUp.value = _old_check
            w._force_quit = True
            w.close()
            _pump(0.5)
            w.deleteLater()
            _pump(0.05)

    def test_settings_feedback_card_opens_feedback_flow_instead_of_browser(self, tmp_path, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.config as vc
        import videocaptioner.ui.components.FeedbackDialog as FD
        import videocaptioner.ui.view.setting_interface as SI

        _qapp()
        appdata = tmp_path / "appdata"
        appdata.mkdir()
        monkeypatch.setattr(vc, "APPDATA_PATH", appdata)
        monkeypatch.setattr(vc, "SETTINGS_PATH", tmp_path / "settings.json")
        from videocaptioner.core.utils import cache_cleanup as C

        monkeypatch.setattr(SI, "scan_cache", lambda **kw: C.CacheReport(items=[], scanned_at=time.time()))
        opened = []
        monkeypatch.setattr(FD, "start_feedback", lambda parent=None, **kw: opened.append(kw) or "web")
        monkeypatch.setattr(SI, "QDesktopServices", type("X", (), {"openUrl": staticmethod(lambda url: opened.append(("browser", url.toString())))}))
        import videocaptioner.core.feedback as fb

        host = QWidget()
        page = SI.SettingInterface(host)
        try:
            assert "未选择" in page.feedbackModeCard.contentLabel.text()
            page.feedbackCard.clicked.emit()
            _pump(0.1)
            assert opened == [{"entry": "settings"}]
            # 「反馈方式 → 更改」：清掉记住的选择后重新进入反馈流程（弹两个选项）
            fb.set_mode(fb.MODE_BROWSER)
            page._refresh_feedback_mode()
            assert "不登录" in page.feedbackModeCard.contentLabel.text()
            page.feedbackModeCard.clicked.emit()
            _pump(0.1)
            assert fb.get_mode() == fb.MODE_ASK
            assert opened[-1] == {"entry": "settings"} and len(opened) == 2
            assert "未选择" in page.feedbackModeCard.contentLabel.text()
        finally:
            _dispose(page, host)

    def test_feedback_flow_failure_falls_back_to_opening_issue_page(self, tmp_path, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.config as vc
        import videocaptioner.ui.components.FeedbackDialog as FD
        import videocaptioner.ui.view.setting_interface as SI

        _qapp()
        appdata = tmp_path / "appdata"
        appdata.mkdir()
        monkeypatch.setattr(vc, "APPDATA_PATH", appdata)
        monkeypatch.setattr(vc, "SETTINGS_PATH", tmp_path / "settings.json")
        from videocaptioner.core.utils import cache_cleanup as C

        monkeypatch.setattr(SI, "scan_cache", lambda **kw: C.CacheReport(items=[], scanned_at=time.time()))

        def boom(*a, **kw):
            raise RuntimeError("qt exploded")

        monkeypatch.setattr(FD, "start_feedback", boom)
        urls = []
        monkeypatch.setattr(SI, "QDesktopServices", type("X", (), {"openUrl": staticmethod(lambda url: urls.append(url.toString()))}))
        host = QWidget()
        page = SI.SettingInterface(host)
        try:
            page.feedbackCard.clicked.emit()
            _pump(0.1)
            assert urls == ["https://github.com/killServer0/VideoCaptioner/issues"]
        finally:
            _dispose(page, host)
