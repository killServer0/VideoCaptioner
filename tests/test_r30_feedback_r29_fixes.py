"""r30：修 r29 反馈功能的两个真实缺陷（用户实测：点反馈要卡好一会儿才弹；登录一次后第二次又要重新选）。

* 卡顿根因：`start_feedback` 在界面线程同步跑 `check_auth()` → `gh auth status`（要联网校令牌，实测 0.7~5 秒）；
  进入填写框时又同步跑 `gh repo view`（1~3 秒）。现在默认只读本机凭据（`gh auth token`，约 0.1 秒）+ 内存缓存，
  仓库预检改为后台线程。
* 「登录没保存」根因：冻结后的 Windows 程序默认按 GBK(cp936) 解码子进程输出，`gh auth status` 的输出里有 `✓`
  这类 UTF-8 字节，`text=True` 抛 UnicodeDecodeError → 被 `except Exception` 吞掉 → 永远判成「未登录」，
  于是每次点反馈都回到两选项。现在所有 gh/git 子进程输出统一按 UTF-8（errors="replace"）解码；
  `check_auth()` 主要用 `gh auth token`（纯 ASCII）；登录成功/提交成功也会记住状态。

这些测试刻意不依赖 pytest 的 UTF-8 模式（本机 pytest 可能带 `-X utf8`），而是直接断言：
1) 源码里不再有未指定编码的 `text=True`；2) 在 `cp936` 代码页下用真实字节（含 `✓`、重音字母）验证解码；
3) 子进程被调用次数与耗时（`auth status` 不应出现在日常点击路径里）。
"""

from __future__ import annotations

import ast
import codecs
import locale
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests.test_r29_feedback import _dispose, _login, _pump, _qapp  # noqa: E402  (复用 r29 的假 gh 与驱动)


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    from tests.test_r29_feedback import fake_gh as _impl

    return _impl.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    from tests.test_r29_feedback import isolated_config as _impl

    return _impl.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def _fresh_feedback_state(monkeypatch, tmp_path_factory):
    """每个用例前清掉内存缓存，并拦截浏览器打开。"""
    import videocaptioner.config as vc
    import videocaptioner.ui.components.FeedbackDialog as FD
    from videocaptioner.core import feedback as fb

    fb.invalidate_auth_cache()
    fb._GH_VERSION_CACHE.clear()
    monkeypatch.setattr(FD, "_open_url", lambda url: True)
    monkeypatch.setattr(fb, "gh_candidates", lambda: [])
    monkeypatch.setenv("VIDEOCAPTIONER_GH_PATH", str(tmp_path_factory.mktemp("no_gh") / "no-such-gh.exe"))
    # r31：日志目录同样隔离，测试不会把开发机真实 app.log 打包进任何 issue
    iso = tmp_path_factory.mktemp("vc_iso_logs")
    monkeypatch.setattr(vc, "LOG_PATH", iso / "logs")
    monkeypatch.setenv("GH_CONFIG_DIR", str(iso / "gh_config"))


# ============================================================================ ① 源码层面：不留下会按 GBK 解码的调用
class TestEncodingHygiene:
    def test_feedback_modules_never_call_text_mode_without_utf8(self):
        offenders = []
        for rel in ("videocaptioner/core/feedback.py", "videocaptioner/ui/components/FeedbackDialog.py"):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if name not in ("run", "Popen", "check_output", "check_call"):
                    continue
                kws = {k.arg: k.value for k in node.keywords if k.arg}
                is_text = "text" in kws and isinstance(kws["text"], ast.Constant) and kws["text"].value is True
                has_enc = "encoding" in kws and isinstance(kws["encoding"], ast.Constant) and str(kws["encoding"].value).lower().replace("-", "") == "utf8"
                has_err = "errors" in kws
                if is_text and not (has_enc and has_err):
                    offenders.append((rel, node.lineno, name))
        assert offenders == [], f"subprocess text mode without utf-8+errors: {offenders}"

    def test_run_capture_decodes_gh_output_on_gbk_code_page(self, fake_gh):
        """模拟中文 Windows 默认代码页：含 ✓ 的 UTF-8 输出必须被正确解出来（旧代码在这里抛 UnicodeDecodeError）。"""
        from videocaptioner.core import feedback as fb

        _login(fake_gh, "TéstUser")  # 带重音字符的账号名也会出现在 gh 输出里
        # 先确认这台机器默认（非 UTF-8 模式）确实会按 cp936 解码，证明测试环境与用户机器同类
        assert "gbk" in locale.getpreferredencoding(False).lower() or "cp936" in locale.getpreferredencoding(False).lower() or sys.flags.utf8_mode == 1
        proc = fb._run_capture([fb.find_gh(), "auth", "status"], timeout=20)
        assert "✓ Logged in to github.com account TéstUser" in proc.stdout
        assert "âœ" not in proc.stdout and "\ufffd" not in proc.stdout
        # 旧的写法（text=True 且不指定编码）在 cp936 下会炸；这里只验证「引发那个 bug 的字节序列」确实存在
        raw = proc.stdout.encode("utf-8")
        with pytest.raises(UnicodeDecodeError):
            raw.decode("gbk")
        # errors="replace" 兜底：不会抛异常
        assert "�" in codecs.decode(b"ok \xe2\x9c\x93 \x93", "gbk", "replace")


# ============================================================================ ② 「登录能保存住」
class TestLoginPersistence:
    def test_check_auth_uses_local_token_and_hosts_yml_not_network_status(self, fake_gh, monkeypatch):
        from videocaptioner.core import feedback as fb

        _login(fake_gh, "OctoCat")
        monkeypatch.setenv("FAKE_GH_STATUS_SLEEP", "30")  # 若走了联网的 auth status 这里会卡 30 秒
        t0 = time.time()
        st = fb.check_auth()
        dt = time.time() - t0
        assert st.logged_in and st.login == "OctoCat", st
        assert dt < 5.0, f"check_auth took {dt:.1f}s"
        events = (fake_gh[0] / "events.log").read_text(encoding="utf-8")
        assert "auth token" in events and "auth status" not in events

    def test_check_auth_recognises_login_with_unicode_tick_mark_output(self, fake_gh):
        """r29 的 bug：✓ 输出在 GBK 下解码失败被吞 → 误判未登录。这里用真实 gh 输出字节确认解析正确。"""
        from videocaptioner.core import feedback as fb

        _login(fake_gh, "TestOcto")
        # 真实 gh 2.100/2.108 的输出里账号行带 UTF-8 的 ✓（U+2713）
        raw = "github.com\n  ✓ Logged in to github.com account TestOcto (keyring)\n  - Active account: true\n".encode("utf-8")
        with pytest.raises(UnicodeDecodeError):
            raw.decode("gbk")  # 旧 text=True 默认解码确实会炸
        text = raw.decode("utf-8", "replace")
        assert fb.parse_gh_auth_output(text) == (True, "TestOcto")
        st = fb.check_auth(fb.find_gh(), verify=True)  # verify 走 gh auth status（UTF-8）
        assert st.logged_in and st.login == "TestOcto"

    def test_second_click_after_login_goes_straight_to_compose(self, fake_gh, isolated_config, monkeypatch):
        """用户场景：登录一次后，第二次点反馈应直接出填写框，而不是重新弹两选项。"""
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.ui.components.FeedbackDialog as FD
        from videocaptioner.core import feedback as fb

        _qapp()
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
                self._gh_path = ""

            def exec_(self):
                calls.append("login")
                _login(fake_gh, "TestOcto")
                self.logged_in = True
                self.login_name = "TestOcto"
                return 1

        class FakeCompose:
            def __init__(self, parent=None, **kw):
                self.result = fb.IssueResult(ok=False)
                self.logged_out = False
                self.logged_in_as = kw["state"].login
                calls.append("compose")

            def exec_(self):
                calls.append("compose.exec")
                return 0

        monkeypatch.setattr(FD, "FeedbackChoiceDialog", FakeChoice)
        monkeypatch.setattr(FD, "GhLoginDialog", FakeLogin)
        monkeypatch.setattr(FD, "FeedbackComposeDialog", FakeCompose)
        host = QWidget()
        try:
            assert FD.start_feedback(host, entry="titlebar") == "closed"
            assert calls == ["choice", "login", "compose", "compose.exec"], calls
            assert fb.get_mode() == fb.MODE_GITHUB
            assert json_state(fb)["login"] == "TestOcto"
            # —— 第二次点击（同一进程内，模拟用户再点一次问号 / 设置卡片）
            calls.clear()
            assert FD.start_feedback(host, entry="titlebar") == "closed"
            assert calls == ["compose", "compose.exec"], f"second click should skip the choice dialog: {calls}"
        finally:
            _dispose(host)

    def test_submitted_issue_remembers_login_even_if_state_was_reset(self, fake_gh, isolated_config):
        """即使 state.json 是 ask（用户遇到的情形），提交成功后也会写回 github + 账号名。"""
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

        _qapp()
        _login(fake_gh, "TestOcto")
        fb.set_mode(fb.MODE_ASK)
        state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", gh_path=str(fb.find_gh()))
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        dlg = FeedbackComposeDialog(host, state=state)
        dlg.show()
        try:
            assert _pump(8.0, until=lambda: dlg._repo_checked)
            dlg.titleEdit.setText("标题")
            dlg.bodyEdit.setPlainText("正文")
            dlg.yesButton.click()
            assert _pump(12.0, until=lambda: dlg.result is not None and dlg.result.ok), dlg.resultLabel.text()
            assert fb.get_mode() == fb.MODE_GITHUB and json_state(fb) == {"mode": "github", "login": "TestOcto"}
            assert fb.check_auth().logged_in
        finally:
            _dispose(dlg, host)

    def test_logout_then_login_again_is_remembered(self, fake_gh, isolated_config):
        from videocaptioner.core import feedback as fb

        _login(fake_gh, "TestOcto")
        assert fb.check_auth().logged_in
        ok, msg = fb.logout(fb.find_gh(), "TestOcto")
        assert ok, msg
        assert not fb.check_auth().logged_in
        fb.invalidate_auth_cache()
        _login(fake_gh, "TestOcto")
        fb.remember_logged_in("TestOcto", fb.find_gh())
        st = fb.check_auth()
        assert st.logged_in and st.login == "TestOcto" and fb.get_mode() == fb.MODE_GITHUB


def json_state(fb) -> dict:
    import json

    return json.loads(fb.state_path().read_text(encoding="utf-8"))


# ============================================================================ ③ 「点了就弹，不卡」
class TestNoBlockingOnOpen:
    def test_check_auth_is_cached_between_clicks(self, fake_gh, monkeypatch):
        from videocaptioner.core import feedback as fb

        _login(fake_gh, "TestOcto")
        st1 = fb.check_auth()
        assert st1.logged_in
        events1 = (fake_gh[0] / "events.log").read_text(encoding="utf-8").count("auth token")
        st2 = fb.check_auth()
        assert st2.logged_in and st2.login == "TestOcto"
        events2 = (fake_gh[0] / "events.log").read_text(encoding="utf-8").count("auth token")
        assert events1 == events2, "second check_auth within TTL should hit the in-memory cache"
        # hosts.yml 变化（换账号/退出）会让缓存失效
        _login(fake_gh, "OtherUser")
        assert fb.check_auth().login == "OtherUser"

    def test_compose_dialog_opens_without_waiting_for_network_repo_check(self, fake_gh, isolated_config, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

        _qapp()
        monkeypatch.setenv("FAKE_GH_REPO_SLEEP", "4")  # 仓库预检很慢
        state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", gh_path=str(fb.find_gh()))
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        t0 = time.time()
        dlg = FeedbackComposeDialog(host, state=state)
        dlg.show()
        dt = time.time() - t0
        try:
            assert dt < 2.5, f"compose dialog construction blocked {dt:.1f}s on repo check"
            assert dlg._checking_repo and not dlg._repo_checked
            assert dlg.checkLabel.isVisible() and "正在检查" in dlg.checkLabel.text()
            # 预检在后台完成后变成正式警告/清除提示
            assert _pump(10.0, until=lambda: dlg._repo_checked), "background repo check never finished"
            assert not dlg.checkLabel.isVisible()
        finally:
            _dispose(dlg, host)

    def test_fast_submit_not_blocked_by_pending_repo_check(self, fake_gh, isolated_config, monkeypatch):
        """预检还没回来时用户就点了提交：直接提交，不被拦、不卡；成功后在途的警告不再弹出。"""
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

        _qapp()
        _login(fake_gh, "TestOcto")
        monkeypatch.setenv("FAKE_GH_ISSUES", "false")
        monkeypatch.setenv("FAKE_GH_REPO_SLEEP", "2.5")
        state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", gh_path=str(fb.find_gh()))
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        dlg = FeedbackComposeDialog(host, state=state)
        dlg.show()
        try:
            assert dlg._checking_repo
            dlg.titleEdit.setText("快提交")
            dlg.bodyEdit.setPlainText("不等预检就提交")
            dlg.yesButton.click()
            assert _pump(12.0, until=lambda: dlg.result is not None), dlg.resultLabel.text()
            # fake gh 因 FAKE_GH_ISSUES=false 拒绝创建 → 应显示失败原因并允许重试（不是卡住）
            assert not dlg.result.ok and "关闭 issue" in dlg.result.message
            assert dlg.titleEdit.isEnabled()
        finally:
            _dispose(dlg, host)

    def test_close_waits_for_repo_check_worker_cleanly(self, fake_gh, isolated_config, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.core import feedback as fb
        from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

        _qapp()
        monkeypatch.setenv("FAKE_GH_REPO_SLEEP", "1.0")
        state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", gh_path=str(fb.find_gh()))
        host = QWidget()
        dlg = FeedbackComposeDialog(host, state=state)
        dlg.show()
        try:
            worker = dlg._check_worker
            assert worker is not None and worker.isRunning()
            dlg.reject()
            assert not worker.isRunning(), "reject() must wait for the background repo check to finish"
        finally:
            _dispose(dlg, host)

    def test_click_feedback_returns_quickly_with_cache(self, fake_gh, isolated_config, monkeypatch):
        """整体入口：首次探测后，再点反馈（github 模式）不再启动任何 gh 子进程，立即出填写框。"""
        from PyQt5.QtWidgets import QWidget

        import videocaptioner.ui.components.FeedbackDialog as FD
        from videocaptioner.core import feedback as fb

        _qapp()
        _login(fake_gh, "TestOcto")
        fb.set_mode(fb.MODE_GITHUB, "TestOcto")
        assert fb.check_auth().logged_in  # 首次探测（~0.2 s）
        before = (fake_gh[0] / "events.log").read_text(encoding="utf-8")
        seen = []

        class FakeCompose:
            def __init__(self, parent=None, **kw):
                self.result = fb.IssueResult(ok=True, number=5, url="u")
                self.logged_out = False
                seen.append(kw["state"].login)

            def exec_(self):
                return 1

        monkeypatch.setattr(FD, "FeedbackComposeDialog", FakeCompose)
        monkeypatch.setattr(FD, "FeedbackChoiceDialog", None)
        host = QWidget()
        try:
            t0 = time.time()
            assert FD.start_feedback(host, entry="titlebar") == "submitted"
            dt = time.time() - t0
            assert seen == ["TestOcto"] and dt < 1.0
            after = (fake_gh[0] / "events.log").read_text(encoding="utf-8")
            assert after == before, "warm clicks must not spawn gh subprocesses"
        finally:
            _dispose(host)

    def test_login_dialog_cancel_during_wait_closes_without_error_state(self, fake_gh, monkeypatch):
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.FeedbackDialog import GhLoginDialog

        _qapp()
        monkeypatch.setenv("FAKE_GH_LOGIN_SLEEP", "30")
        host = QWidget()
        host.resize(1000, 800)
        host.show()
        dlg = GhLoginDialog(host, gh_path=str(fake_gh[1]))
        dlg.show()
        try:
            dlg.yesButton.click()
            assert _pump(5.0, until=lambda: bool(dlg.device_code))
            dlg.reject()
            # MaskDialogBase 的关闭有 100ms 淡出动画；等它走完再断言窗口真的关了
            assert _pump(2.0, until=lambda: not dlg.isVisible()), "login dialog should close after cancel"
            assert not dlg.logged_in and dlg._phase == "running"
        finally:
            _dispose(dlg, host)


# ============================================================================ ④ 纯函数：hosts.yml / 登录名解析 / 版本缓存
class TestPureParsers:
    def test_parse_hosts_active_login(self):
        from videocaptioner.core import feedback as fb

        text = (
            "github.com:\n    git_protocol: https\n    users:\n        OctoCat:\n    user: OctoCat\n"
            "    oauth_token: gho_should_never_be_returned\nenterprise.example:\n    user: corpuser\n"
        )
        assert fb.parse_hosts_active_login(text) == "OctoCat"
        assert fb.parse_hosts_active_login("enterprise.example:\n    user: corpuser\n") == ""
        assert fb.parse_hosts_active_login("") == ""
        assert "gho_" not in fb.parse_hosts_active_login(text)

    def test_parse_login_from_output(self):
        from videocaptioner.core import feedback as fb

        assert fb.parse_login_from_output("✓ Logged in as TestOcto\n") == "TestOcto"
        assert fb.parse_login_from_output("Logged in as my-user-2") == "my-user-2"
        assert fb.parse_login_from_output("error: something failed") == ""

    def test_gh_version_is_cached_but_refreshes_when_binary_changes(self, fake_gh):
        from videocaptioner.core import feedback as fb

        fb._GH_VERSION_CACHE.clear()
        gh = fb.find_gh()
        assert fb.gh_version(gh) == "2.108.0"
        n1 = (fake_gh[0] / "events.log").read_text(encoding="utf-8").count("version")
        assert fb.gh_version(gh) == "2.108.0"
        n2 = (fake_gh[0] / "events.log").read_text(encoding="utf-8").count("version")
        assert n1 == n2 == 1
        # 模拟 gh 被替换（mtime 变化）→ 重新取版本
        os.utime(fake_gh[1], (time.time() + 5, time.time() + 5))
        assert fb.gh_version(gh) == "2.108.0"
        assert (fake_gh[0] / "events.log").read_text(encoding="utf-8").count("version") == 2

    def test_check_auth_verify_falls_back_to_local_when_status_unavailable(self, fake_gh, monkeypatch):
        from videocaptioner.core import feedback as fb

        _login(fake_gh, "TestOcto")
        real = fb._run_capture

        def fake(args, **kw):
            if list(args)[1:3] == ["auth", "status"]:
                raise OSError("network down")
            return real(args, **kw)

        monkeypatch.setattr(fb, "_run_capture", fake)
        st = fb.check_auth(verify=True)
        assert st.logged_in and st.login == "TestOcto"  # 本地有令牌 → 保留已登录判断，由提交时 401 兜底


# ============================================================================ ⑤ 标题栏问号图标的观感尺寸
class TestTitleIconSize:
    def test_question_icon_is_small_and_centered_like_native_controls(self, fake_gh):
        """问号要和旁边原生 −/□/× 一样小巧：图标 12px、墨迹高约 11~12px、宽 ≤8px、居中放在 46×32 按钮里。

        旧版 15px：墨迹 9×14px，比关闭按钮的 11×12 还高，视觉上大一圈（用户反馈"太大了"）。
        """
        from PyQt5.QtGui import QColor, QPixmap
        from PyQt5.QtWidgets import QWidget

        from videocaptioner.ui.components.FeedbackDialog import FeedbackTitleButton

        _qapp()
        host = QWidget()
        host.resize(400, 300)
        host.show()
        btn = FeedbackTitleButton(host)
        btn.resize(46, 32)
        btn.show()
        try:
            _pump(0.2)
            assert btn._icon_px == 12
            assert (btn.width(), btn.height()) == (46, 32)  # 按钮占位不变，只是字形变小
            pm = btn._pixmap(QColor(255, 255, 255), btn._icon_px, 1.0)
            assert isinstance(pm, QPixmap) and (pm.width(), pm.height()) == (12, 12)
            img = pm.toImage()
            xs, ys = [], []
            for y in range(img.height()):
                for x in range(img.width()):
                    if img.pixelColor(x, y).alpha() > 30:
                        xs.append(x)
                        ys.append(y)
            assert xs, "question mark pixmap is empty"
            w, h = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
            # 旧版 15px 的墨迹为 9×14；现在 12px 时约 7×11~12，与原生最大化(11×11)/关闭(11×12)同高
            assert 10 <= h <= 12, f"glyph ink height {h}px should match native controls (~12px)"
            assert w <= 8, f"glyph ink width {w}px too wide"
            # 居中：按钮 46×32，图标放在整数逻辑位置 (17, 10)
            cx_btn, cy_btn = btn.width() / 2.0, btn.height() / 2.0
            assert abs(((min(xs) + max(xs) + 1) / 2.0 + 17) - cx_btn) <= 0.75
            assert abs(((min(ys) + max(ys) + 1) / 2.0 + 10) - cy_btn) <= 1.0
            # 高 DPI（2x）时物理像素翻倍、逻辑尺寸不变，描边依旧清晰
            pm2 = btn._pixmap(QColor(255, 255, 255), btn._icon_px, 2.0)
            assert (pm2.width(), pm2.height()) == (24, 24) and pm2.devicePixelRatio() == 2.0
            # 颜色随主题：深色主题白字、浅色主题黑字
            from qfluentwidgets.common import style_sheet as ss

            original = ss.isDarkTheme
            try:
                ss.isDarkTheme = lambda: True
                btn._apply_theme()
                assert btn.getNormalColor() == QColor(255, 255, 255)
                ss.isDarkTheme = lambda: False
                btn._apply_theme()
                assert btn.getNormalColor() == QColor(0, 0, 0)
            finally:
                ss.isDarkTheme = original
                btn._apply_theme()
        finally:
            btn.setParent(None)
            _dispose(btn, host)
