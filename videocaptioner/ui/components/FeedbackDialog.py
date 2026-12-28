"""软件内「提供反馈」的界面：入口选择 → GitHub 登录（设备码）→ 填标题/正文发 issue。

流程（用户视角）
----------------
点反馈（设置页「提供反馈」卡片，或窗口右上角最小化/最大化/关闭左边的问号按钮）→ 弹窗两个选项：

1. **登录 GitHub 账号，在软件里直接填写并提交**：首次会自动下载官方 GitHub CLI 到
   ``APPDATA/bin/gh_cli``（约 15 MB，可在登录窗口取消），然后用 ``gh auth login --web`` 走浏览器
   设备码登录——令牌由 GitHub CLI 存在 Windows 凭据管理器里，本软件不保存你的 GitHub 口令。
   之后每次点反馈直接弹出「标题 + 正文」填写框，点提交就用你的账号在 killServer0/VideoCaptioner
   创建 issue，并显示 issue 编号与链接。
2. **不登录 GitHub 账号，去浏览器网页提交**：只在浏览器打开 issues 页面，自己登录网页后点 New issue。

选择会被记住（``core.feedback`` 的 state.json，只存模式不存令牌）：选过 1 且已登录 → 以后点反馈
直接出填写框；选过 2 → 以后点反馈直接开网页；在填写框点「退出 GitHub 登录」会清掉 gh 的登录并回到
首次询问的状态。设置页「关于 → 反馈方式」一行显示当前状态，旁边按钮可重新选择。

窗口右上角的问号按钮（:class:`FeedbackTitleButton`）与设置页卡片走同一套逻辑（:func:`start_feedback`）。
"""

from __future__ import annotations

import os
import subprocess
import time
from typing import Optional

from PyQt5.QtCore import QAbstractAnimation, QRectF, QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QColor, QDesktopServices, QPainter, QPixmap
from PyQt5.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    HyperlinkButton,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBoxBase,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    SimpleCardWidget,
    SubtitleLabel,
    qconfig,
)
from qfluentwidgets import FluentIcon as FIF
from qframelesswindow.titlebar import TitleBarButton

from videocaptioner.config import FEEDBACK_URL
from videocaptioner.core import feedback as fb
from videocaptioner.core import feedback_log as fblog
from videocaptioner.core.constant import INFOBAR_DURATION_ERROR, INFOBAR_DURATION_FOREVER
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("feedback.ui")

_TITLE_MAX = 256


def _open_url(url: str) -> bool:
    try:
        return bool(QDesktopServices.openUrl(QUrl(url)))
    except Exception:  # noqa: BLE001
        return False


def open_feedback_page() -> bool:
    """选项 2：不登录，直接用浏览器打开 issues 页面。"""
    return _open_url(FEEDBACK_URL)


_GOOD_DARK, _GOOD_LIGHT = "#6ccb5f", "#0f7b0f"
_BAD_DARK, _BAD_LIGHT = "#ff99a4", "#c42b1c"


def _good_color() -> str:
    from qfluentwidgets.common.style_sheet import isDarkTheme

    return _GOOD_DARK if isDarkTheme() else _GOOD_LIGHT


def _bad_color() -> str:
    from qfluentwidgets.common.style_sheet import isDarkTheme

    return _BAD_DARK if isDarkTheme() else _BAD_LIGHT


def _cache_fresh(progress: Optional[fb.AuthState], ttl: float = 90.0) -> bool:
    """本进程里刚探测过的登录态，TTL 内可直接复用（避免每次点反馈都起子进程）。"""
    return progress is not None and progress.installed and (time.monotonic() - getattr(progress, "_checked_at", 0.0)) < ttl


def _infobar(kind: str, title: str, content: str, parent, duration: int = 3000) -> None:
    fn = {"info": InfoBar.info, "success": InfoBar.success, "warning": InfoBar.warning, "error": InfoBar.error}[kind]
    try:
        fn(title=title, content=content, parent=parent, position=InfoBarPosition.TOP, duration=duration)
    except Exception:  # noqa: BLE001
        pass


# ============================================================================ 后台线程
def _kill_process_tree(proc) -> None:
    """结束 gh 进程树（Windows 上 gh 可能被 .cmd 包装，普通 terminate 只杀壳）。"""
    if proc is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            proc.kill()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


class _LoginWorker(QThread):
    """准备 gh（没有就下载）→ ``gh auth login --web`` → 读输出拿验证码 → 判断是否登录成功。"""

    progress = pyqtSignal(str)
    code = pyqtSignal(str)
    done = pyqtSignal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancel = False
        self._proc = None

    def cancel(self) -> None:
        self._cancel = True
        _kill_process_tree(self._proc)

    def _should_cancel(self) -> bool:
        return self._cancel

    def _emit_line(self, line: str) -> None:
        text = str(line).strip()
        if not text:
            return
        if fb.parse_device_code(text):
            # 一次性验证码单独走 code 信号，不在进度文字里重复显示
            self.code.emit(fb.parse_device_code(text))
            return
        low = text.lower()
        if "open this url" in low:
            return  # 授权页地址由界面统一用中文提示打开
        if "logged in" in low or "authentication complete" in low:
            self.progress.emit("GitHub 已确认授权，正在完成登录…")
            return
        if "already logged" in low:
            self.progress.emit("检测到该账号已经登录，正在确认状态…")
            return
        # 报错类原样保留（最终会展示在错误提示区）；其余可能含路径/令牌的行不往界面上贴
        if any(k in low for k in ("error", "failed", "timed out", "denied", "expired")):
            self.progress.emit(text[:200])

    def run(self) -> None:  # noqa: C901
        try:
            gh = fb.find_gh()
            if not gh:
                self.progress.emit("未检测到 GitHub CLI，正在自动下载官方版本…")
                try:
                    gh = fb.download_and_install_gh(progress=lambda m: self.progress.emit(m), cancel=self._should_cancel)
                except Exception as exc:  # noqa: BLE001
                    if self._cancel or "已取消" in str(exc):
                        self.done.emit(False, "已取消登录")
                    else:
                        logger.exception("下载 GitHub CLI 失败")
                        self.done.emit(False, f"下载 GitHub CLI 失败：{exc}")
                    return
            if self._cancel:
                self.done.emit(False, "已取消登录")
                return
            self.progress.emit("正在启动 GitHub 登录（浏览器会自动打开授权页）…")
            try:
                proc = fb.start_login_web(gh)
            except Exception as exc:  # noqa: BLE001
                self.done.emit(False, f"无法启动 GitHub CLI：{exc}")
                return
            self._proc = proc
            lines: list[str] = []
            try:
                stream = proc.stdout
                if stream is not None:
                    for line in stream:
                        lines.append(str(line))
                        self._emit_line(str(line))
                        if self._cancel:
                            break
                rc = proc.wait(timeout=900)
            except Exception as exc:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                if not self._cancel:
                    self.done.emit(False, f"GitHub 登录失败：{type(exc).__name__}: {exc}")
                return
            finally:
                self._proc = None
            joined = "".join(lines)
            if self._cancel:
                self.done.emit(False, "已取消登录")
                return
            fb.invalidate_auth_cache()
            state = fb.check_auth(gh)
            from_output = fb.parse_login_from_output(joined) or state.login
            if state.logged_in or fb.login_succeeded(joined) or fb.login_already_done(joined):
                self.done.emit(True, from_output)
            elif rc == 0:
                self.done.emit(True, from_output)
            else:
                msg = joined.strip()[-300:] or f"gh 退出码 {rc}"
                self.done.emit(False, f"GitHub 登录没有完成：{msg}")
        except Exception as exc:  # noqa: BLE001
            logger.exception("GitHub 登录流程异常")
            self.done.emit(False, f"GitHub 登录失败：{type(exc).__name__}: {exc}")


class _RepoCheckWorker(QThread):
    """后台预检仓库 Issues 是否开启（联网子进程，不占界面线程）。"""

    done = pyqtSignal(str)

    def __init__(self, gh_path: str, repo: str, parent=None):
        super().__init__(parent)
        self._gh_path = gh_path
        self._repo = repo

    def run(self) -> None:
        note = ""
        try:
            note = fb.repo_issues_note(self._gh_path, self._repo)
        except Exception:  # noqa: BLE001
            logger.debug("预检仓库 Issues 状态失败", exc_info=True)
        self.done.emit(note)


class _SendWorker(QThread):
    """后台完成「（按需）收集当天日志/诊断 → 尝试上传附件 → 发 issue」。

    界面线程只做取值与校验；读日志、探测环境、网络上传/提交都在这里，避免卡住界面。
    """

    done = pyqtSignal(object)  # fb.IssueResult
    progress = pyqtSignal(str)

    def __init__(self, gh_path: str, title: str, body: str, parent=None, *, attach_log: bool = False, login: str = ""):
        super().__init__(parent)
        self._gh_path = gh_path
        self._title = title
        self._body = body
        self._attach_log = bool(attach_log)
        self._login = login or ""
        self.meta: dict = {}  # 提交后供界面/测试查看：日志统计、附件 url 等

    def run(self) -> None:  # noqa: C901
        try:
            result = self._compose_and_send()
        except Exception as exc:  # noqa: BLE001
            logger.exception("提交反馈失败")
            result = fb.IssueResult(ok=False, message=f"{type(exc).__name__}: {exc}")
        self.done.emit(result)

    def _env_text(self) -> str:
        try:
            from videocaptioner.config import VERSION as _app_version

            return fb.environment_line(_app_version)
        except Exception:  # noqa: BLE001
            return fb.environment_line()

    def _compose_and_send(self) -> fb.IssueResult:
        env_text = self._env_text()
        if not self._attach_log:
            return fb.create_issue_via_gh(self._gh_path, self._title, self._body + "\n\n---\n" + env_text if env_text else self._body)
        self.progress.emit("正在收集当天日志与诊断信息…")
        try:
            snap = fblog.collect_log_snapshot()
        except Exception as exc:  # noqa: BLE001 — 日志收集失败不能拖垮反馈本身
            logger.exception("收集当天日志失败")
            snap = fblog.LogSnapshot(day=fblog.local_today(), error=f"{type(exc).__name__}: {exc}")
        try:
            diag = fblog.collect_diagnostics()
        except Exception as exc:  # noqa: BLE001
            logger.exception("收集诊断信息失败")
            diag = [("诊断信息", f"收集失败：{type(exc).__name__}: {exc}")]
        meta = {
            "day": snap.day, "day_records": snap.day_records, "day_lines": snap.day_lines,
            "entry_counts": dict(snap.entry_counts), "truncated": snap.truncated,
            "source_bytes": snap.source_bytes, "available": snap.available, "log_error": snap.error,
        }
        self.meta = meta
        attachment_url = ""
        inline_gz = ""
        day_log_inline = ""
        zip_bytes = b""
        if snap.available:
            stamp = fblog._stamp()
            meta["stamp"] = stamp
            token = fb.get_token(self._gh_path)
            if token:
                # 只有拿到令牌才值得压缩/上传；没有令牌直接走内嵌，省一次无用的压缩
                zip_bytes = fblog.build_log_zip(snap.text, diag, snap.day)
                meta["zip_bytes"] = len(zip_bytes)
                self.progress.emit("正在上传日志附件…")
                try:
                    attachment_url = fblog.upload_attachment(zip_bytes, token=token, day=snap.day, stamp=stamp)
                    meta["attachment_url"] = attachment_url
                except fblog.AttachmentUploadError as exc:
                    meta["upload_error"] = str(exc)[:200]
                    logger.warning("反馈日志附件上传失败，改走内嵌：%s", exc)
            else:
                meta["upload_error"] = "no token"
            if not attachment_url:
                # 上传不可用：日志不长就内嵌 gzip+base64（完整、不截断）；太长则贴纯文本（已截断并注明）
                if len(snap.text) <= fblog.INLINE_GZ_MAX_CHARS:
                    inline_gz = fblog.build_inline_gz(snap.text)
                    meta["inline_gz_chars"] = len(inline_gz)
                else:
                    day_log_inline = snap.text
                    meta["inline_text"] = True
                    meta["inline_text_chars"] = len(day_log_inline)
        title = self._title
        final_body = fblog.render_issue_body(
            self._body, env_text=env_text, diag_items=diag, day_log=day_log_inline, log_meta=meta,
            attachment_url=attachment_url, inline_gz=inline_gz,
        )
        if len(final_body) > fblog.GITHUB_BODY_LIMIT and not attachment_url and snap.available:
            # GitHub issue 正文上限 65536 字符：内嵌 gz 太长时降级成截断的纯文本日志，保证 issue 能发出去
            meta["truncated"] = True
            inline_gz = ""
            meta.pop("inline_gz_chars", None)
            skeleton = fblog.render_issue_body(
                self._body, env_text=env_text, diag_items=diag, day_log="", log_meta=meta, attachment_url="",
            )
            wrapper = "\n\n<details><summary>当天的日志（点击展开，已脱敏）</summary>\n\n```text\n\n```\n</details>"
            budget = fblog.GITHUB_BODY_LIMIT - len(skeleton) - len(wrapper)
            if budget > 300:
                day_log_inline = fblog.truncate_for_inline(snap.text, budget)
                meta["inline_text"] = True
                meta["inline_text_chars"] = len(day_log_inline)
                final_body = fblog.render_issue_body(
                    self._body, env_text=env_text, diag_items=diag, day_log=day_log_inline, log_meta=meta, attachment_url="",
                )
            else:
                final_body = skeleton
        self.progress.emit("正在提交 issue…")
        return fb.create_issue_via_gh(self._gh_path, title, final_body)


# ============================================================================ 对话框基类（抗动画竞态）
class _SafeDialog(MessageBoxBase):
    """MessageBoxBase + 稳健的关闭流程。

    qfluentwidgets 的 MaskDialogBase 用 QPropertyAnimation 做 200ms 淡入 / 100ms 淡出；淡入结束时
    的 lambda 会 ``setGraphicsEffect(None)``。如果刚弹出就立刻 accept/reject（淡入还没结束），旧的淡入
    动画会在淡出开始后才触发这个 lambda，把淡出用的 opacity effect 删掉 → 淡出动画被中止、``_onDone``
    永远不执行 → 对话框关不掉、``exec_()`` 不返回。这里在关闭前先停掉并断开所有在途动画，并留一个
    350ms 的兜底定时器直接原生关闭，保证任何时机点击都一定能关。
    """

    def __init__(self, parent=None):
        self._done_code = 0
        self._native_closed = False
        super().__init__(parent)

    def done(self, code):  # noqa: D401 - Qt 覆写
        self._done_code = int(code)
        for anim in self.findChildren(QAbstractAnimation):
            try:
                if anim.state() != QAbstractAnimation.Stopped:
                    anim.stop()
                anim.finished.disconnect()
            except (TypeError, RuntimeError):
                pass
        try:
            super().done(code)
        except RuntimeError:
            return
        QTimer.singleShot(350, self._ensure_closed)

    def _ensure_closed(self) -> None:
        if self._native_closed:
            return
        try:
            if self.isVisible() or self.graphicsEffect() is not None:
                QDialog.done(self, self._done_code)
                self._native_closed = True
        except RuntimeError:
            pass

    def _onDone(self, code):  # noqa: N802 - 覆写 MaskDialogBase._onDone
        self._native_closed = True
        self._done_code = int(code)
        try:
            QDialog.done(self, code)
        except RuntimeError:
            pass


# ============================================================================ 卡片小工具
def _option_card(parent: QWidget, title: str, desc: str, button: QWidget, *, name: str = "") -> SimpleCardWidget:
    card = SimpleCardWidget(parent)
    if name:
        card.setObjectName(name)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(8)
    head = BodyLabel(title, card)
    head.setWordWrap(True)
    head.setStyleSheet("font-weight: 600;")
    layout.addWidget(head)
    body = CaptionLabel(desc, card)
    body.setWordWrap(True)
    layout.addWidget(body)
    button.setParent(card)
    layout.addWidget(button)
    return card


# ============================================================================ ① 两个选项
class FeedbackChoiceDialog(_SafeDialog):
    """两个选项，每个都写清楚「登录后会怎样 / 不登录会怎样」。"""

    LOGIN = "login"
    WEB = "web"

    def __init__(self, parent=None, *, gh_state: Optional[fb.AuthState] = None):
        super().__init__(parent)
        self.choice: str = ""
        state = gh_state if gh_state is not None else fb.check_auth()

        self.titleLabel = SubtitleLabel(self.tr("提供反馈"), self)
        self.viewLayout.addWidget(self.titleLabel)
        intro = "反馈会以 GitHub issue 的形式提交到 killServer0/VideoCaptioner。请选择提交方式："
        self.introLabel = BodyLabel(self.tr(intro), self)
        self.introLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.introLabel)

        # ---- 选项 1：登录 GitHub 账号，在软件里直接发
        head1 = "1. 登录我的 GitHub 账号，在软件里直接填写并提交（推荐）"
        if state.logged_in:
            head1 += f" —— 当前已登录：{state.login or 'GitHub 账号'}"
        self.loginBtn = PrimaryPushButton(
            self.tr("填写反馈（已登录，直接填写）" if state.logged_in else "登录 GitHub 并填写反馈"), self
        )
        self.loginBtn.setObjectName("feedbackLoginButton")
        self.loginBtn.clicked.connect(lambda *_: self._pick(self.LOGIN))
        desc1 = self.tr(
            "· 首次使用：软件会自动下载官方 GitHub CLI（约 15 MB，可取消），并打开浏览器让你登录自己的 GitHub 账号"
            "（一次性验证码会自动复制到剪贴板，粘贴即可）。\n"
            "· 登录凭证由 GitHub CLI 保存在本机 Windows 凭据管理器中；以后点反馈直接弹出「标题 + 正文」填写框，"
            "点「提交 issue」就用你的账号发布，并显示 issue 链接。\n"
            "· 想退出或换账号：在反馈窗口点「退出 GitHub 登录」，或到 设置 → 关于 → 反馈方式 点「更改」。"
        )
        self.loginCard = _option_card(self, self.tr(head1), desc1, self.loginBtn, name="feedbackLoginCard")
        self.viewLayout.addWidget(self.loginCard)

        # ---- 选项 2：不登录，打开网页
        self.webBtn = PushButton(self.tr("打开 GitHub Issues 网页"), self)
        self.webBtn.setObjectName("feedbackWebButton")
        self.webBtn.clicked.connect(lambda *_: self._pick(self.WEB))
        desc2 = self.tr(
            "· 软件不下载任何工具、不保存任何登录凭证；只在默认浏览器打开 "
            f"{FEEDBACK_URL} 。\n"
            "· 需要你在网页上自行登录 GitHub，再点「New issue」填写标题和正文后提交。\n"
            "· 选过一次后，以后点反馈会直接打开这个网页；想改用软件内登录提交：设置 → 关于 → 反馈方式 → 更改。"
        )
        self.webCard = _option_card(
            self, self.tr("2. 不登录 GitHub 账号，去浏览器网页提交"), desc2, self.webBtn, name="feedbackWebCard"
        )
        self.viewLayout.addWidget(self.webCard)

        self.tipLabel = CaptionLabel(
            self.tr("无论哪种方式，都请先确认反馈内容不含密码、API Key、Cookie 等隐私信息。"), self
        )
        self.tipLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.tipLabel)

        self.yesButton.hide()
        self.cancelButton.setText(self.tr("关闭"))
        self.widget.setFixedWidth(660)
        self.setClosableOnMaskClicked(True)

    def _pick(self, choice: str) -> None:
        self.choice = choice
        self.accept()

    def validate(self) -> bool:
        return True


# ============================================================================ ② GitHub 登录（设备码）
class GhLoginDialog(_SafeDialog):
    """引导用户完成 GitHub 设备码登录：开始 → 浏览器授权 → 成功。"""

    def __init__(self, parent=None, *, gh_path: Optional[str] = None):
        super().__init__(parent)
        self._gh_path = gh_path
        self._phase = "idle"  # idle | running | failed | done
        self._closing = False
        self._worker: Optional[_LoginWorker] = None
        self.logged_in = False
        self.login_name = ""
        self.device_code = ""
        self._last_error = ""
        self._browser_opened = False

        self.titleLabel = SubtitleLabel(self.tr("登录 GitHub 账号"), self)
        self.viewLayout.addWidget(self.titleLabel)

        guide = BodyLabel(
            self.tr(
                "点「开始登录」后：\n"
                "1. 若本机还没有 GitHub CLI，软件会自动下载官方版本到应用数据目录（不写入安装目录）。\n"
                "2. 浏览器会打开 GitHub 授权页；一次性验证码会自动复制到剪贴板，在网页里粘贴即可。\n"
                "3. 在网页上确认授权后回到这里，窗口会显示已登录的账号，点「完成」继续填写反馈。\n"
                "登录凭证由 GitHub CLI 保存在本机 Windows 凭据管理器，本软件不保存你的 GitHub 密码。"
            ),
            self,
        )
        guide.setWordWrap(True)
        self.viewLayout.addWidget(guide)

        # 验证码区域（拿到后显示）
        from PyQt5.QtWidgets import QHBoxLayout

        self.codeRow = QWidget(self)
        row = QHBoxLayout(self.codeRow)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.codeLabel = QLabel("", self.codeRow)
        self.codeLabel.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.codeLabel.setStyleSheet("font-size: 22px; font-weight: 700; letter-spacing: 2px;")
        row.addWidget(self.codeLabel)
        self.copyCodeBtn = PushButton(self.tr("复制验证码"), self.codeRow)
        self.copyCodeBtn.clicked.connect(self._copy_code)
        row.addWidget(self.copyCodeBtn)
        self.openAuthBtn = HyperlinkButton(fb.GH_LOGIN_URL, self.tr("在浏览器打开授权页"), self.codeRow)
        row.addWidget(self.openAuthBtn)
        row.addStretch(1)
        self.codeRow.hide()
        self.viewLayout.addWidget(self.codeRow)

        self.statusLabel = BodyLabel(self.tr("尚未开始。"), self)
        self.statusLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.statusLabel)

        self.errorLabel = CaptionLabel("", self)
        self.errorLabel.setWordWrap(True)
        self.errorLabel.setStyleSheet("color: #d13438;")
        self.errorLabel.hide()
        self.viewLayout.addWidget(self.errorLabel)

        self.yesButton.setText(self.tr("开始登录"))
        self.cancelButton.setText(self.tr("取消"))
        self.widget.setFixedWidth(620)
        self.setClosableOnMaskClicked(False)
        qconfig.themeChanged.connect(self._apply_theme)
        self._apply_theme()

    def _apply_theme(self, *_):
        from qfluentwidgets.common.style_sheet import isDarkTheme

        dark = isDarkTheme()
        self.errorLabel.setStyleSheet(f"color: {_BAD_DARK if dark else _BAD_LIGHT};")
        if self._phase == "done":
            self.statusLabel.setStyleSheet(f"color: {_GOOD_DARK if dark else _GOOD_LIGHT}; font-weight: 600;")
        else:
            self.statusLabel.setStyleSheet("")

    def _set_status(self, text: str) -> None:
        self.statusLabel.setText(text)

    def _copy_code(self) -> None:
        if self.device_code:
            try:
                QApplication.clipboard().setText(self.device_code)
                _infobar("success", "", self.tr("验证码已复制"), self, 1800)
            except Exception:  # noqa: BLE001
                pass

    def _on_progress(self, text: str) -> None:
        if self._phase == "running":
            self._set_status(text)

    def _on_code(self, code: str) -> None:
        self.device_code = code
        self.codeLabel.setText(code)
        self.codeRow.show()
        try:
            QApplication.clipboard().setText(code)
        except Exception:  # noqa: BLE001
            pass
        # gh 在管道输出模式下只打印授权页地址、不会自己拉起浏览器：由界面打开一次
        if not self._browser_opened:
            self._browser_opened = True
            opened = _open_url(fb.GH_LOGIN_URL)
            if opened:
                self._set_status(
                    self.tr("验证码 %s 已复制到剪贴板，浏览器已打开 GitHub 授权页。请在网页中粘贴验证码并确认授权，完成后这里会自动继续…") % code
                )
            else:
                self._set_status(
                    self.tr("验证码 %s 已复制到剪贴板。请点下方「在浏览器打开授权页」，在网页中粘贴验证码并确认授权，完成后这里会自动继续…") % code
                )
        QTimer.singleShot(0, self.adjustSize)

    def _on_done(self, ok: bool, message: str) -> None:
        if self._closing:
            return
        if self._worker is not None:
            try:
                self._worker.wait(3000)
            except Exception:  # noqa: BLE001
                pass
        if ok:
            self._phase = "done"
            self.logged_in = True
            self.login_name = message or ""
            self._gh_path = self._gh_path or fb.find_gh()
            self._apply_theme()
            who = f"：{message}" if message else ""
            self._set_status(self.tr("已登录 GitHub 账号") + who)
            self.errorLabel.hide()
            self.yesButton.setEnabled(True)
            self.yesButton.setText(self.tr("完成"))
            self.cancelButton.hide()
        else:
            if message == "已取消登录":
                # 用户点了取消：不走「登录失败」界面，直接关掉
                self._closing = True
                self._native_closed = True
                try:
                    QDialog.reject(self)
                except Exception:  # noqa: BLE001
                    pass
                return
            self._phase = "failed"
            self._last_error = message or self.tr("登录失败")
            self._set_status(self.tr("登录没有完成。"))
            self.errorLabel.setText(self._last_error)
            self.errorLabel.show()
            self.yesButton.setEnabled(True)
            self.yesButton.setText(self.tr("重试"))
            QTimer.singleShot(0, self.adjustSize)

    def _start(self) -> None:
        self._phase = "running"
        self.device_code = ""
        self._browser_opened = False
        self.codeRow.hide()
        self.errorLabel.hide()
        self.yesButton.setEnabled(False)
        self.yesButton.setText(self.tr("等待浏览器授权…"))
        self._set_status(self.tr("正在准备 GitHub 登录…"))
        self._worker = _LoginWorker(self)
        self._worker.progress.connect(self._on_progress)
        self._worker.code.connect(self._on_code)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def validate(self) -> bool:
        if self._phase == "done":
            return True
        if self._phase in ("idle", "failed"):
            self._start()
        return False

    def reject(self) -> None:
        self._closing = True
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            try:
                worker.wait(4000)
            except Exception:  # noqa: BLE001
                pass
            self._worker = None
        super().reject()

    def closeEvent(self, event):  # noqa: N802 - Qt 命名
        self._closing = True
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            try:
                worker.wait(4000)
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(event)


# ============================================================================ ③ 填写标题/正文
class FeedbackComposeDialog(_SafeDialog):
    """登录后真正填内容的地方：标题 + 正文 → 提交 → 显示 issue 编号与链接。"""

    def __init__(self, parent=None, *, state: fb.AuthState, gh_path: Optional[str] = None):
        super().__init__(parent)
        self._gh_path = gh_path or state.gh_path or fb.find_gh() or ""
        self._login = state.login
        self._sending = False
        self._done = False
        self._worker: Optional[_SendWorker] = None
        self.result: Optional[fb.IssueResult] = None
        self.logged_out = False
        from videocaptioner.core.update.updater import OWNER_REPO

        self.repo = OWNER_REPO
        # repo_note 改为后台线程预检（gh repo view 联网约 1~3 秒，不能卡在弹框前）；先按「未发现问题」展示
        self.repo_note = ""
        self._checking_repo = bool(self._gh_path)
        self._repo_checked = False
        self._check_worker: Optional[_RepoCheckWorker] = None
        self._closed = False

        self.titleLabel = SubtitleLabel(self.tr("填写反馈"), self)
        self.viewLayout.addWidget(self.titleLabel)
        who = self._login or "当前登录账号"
        self.accountLabel = CaptionLabel(
            self.tr("将以 GitHub 账号 %s 的身份，提交到 %s") % (who, self.repo), self
        )
        self.accountLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.accountLabel)

        self.titleEdit = LineEdit(self)
        self.titleEdit.setObjectName("feedbackTitleEdit")
        self.titleEdit.setPlaceholderText(self.tr("标题：一句话概括问题或建议（必填）"))
        self.titleEdit.setMaxLength(_TITLE_MAX)
        self.titleEdit.setClearButtonEnabled(True)
        self.titleEdit.setMinimumHeight(36)
        self.viewLayout.addWidget(self.titleEdit)

        self.bodyEdit = PlainTextEdit(self)
        self.bodyEdit.setObjectName("feedbackBodyEdit")
        self.bodyEdit.setPlaceholderText(
            self.tr("正文（必填）：发生了什么、怎么复现、期望的结果……\n提交时会自动在末尾附上软件版本与系统信息，不需要可自行删除。")
        )
        self.bodyEdit.setMinimumHeight(220)
        self.viewLayout.addWidget(self.bodyEdit)

        # r31：是否附带当天日志（每次打开都默认勾选；用户取消勾选只对本次生效，不保存）
        self.logCheckBox = CheckBox(self.tr("附上当天的日志"), self)
        self.logCheckBox.setObjectName("feedbackAttachLogCheckBox")
        self.logCheckBox.setChecked(True)
        self.logCheckBox.setToolTip(self.tr("把今天的运行日志和诊断信息（已隐藏隐私内容）一起发给开发者，方便定位问题"))
        self.viewLayout.addWidget(self.logCheckBox)
        self.logHintLabel = CaptionLabel("", self)
        self.logHintLabel.setWordWrap(True)
        self.logHintLabel.setObjectName("feedbackLogHintLabel")
        self.logHintLabel.setText(
            self.tr("默认附带：今天的运行日志 + 诊断信息（版本、系统、显卡、工具版本等），自动隐藏路径里的用户名、密钥等隐私内容。不想附带可取消勾选，下次仍会默认勾选。")
        )
        self.viewLayout.addWidget(self.logHintLabel)

        self.warnLabel = CaptionLabel("", self)
        self.warnLabel.setWordWrap(True)
        self.warnLabel.setStyleSheet("color: #c42b1c; font-weight: 600;")
        self.warnLabel.hide()
        self.viewLayout.addWidget(self.warnLabel)
        self.checkLabel = CaptionLabel("", self)
        self.checkLabel.setWordWrap(True)
        self.checkLabel.hide()
        self.viewLayout.addWidget(self.checkLabel)
        if self._checking_repo:
            self._start_repo_check()

        self.tipLabel = CaptionLabel(
            self.tr("提示：请勿在正文里填写密码、API Key、Cookie 等隐私信息；提交后 issue 是公开可见的。"), self
        )
        self.tipLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.tipLabel)

        # 退出登录（清除本机 GitHub CLI 的 github.com 凭证）
        from PyQt5.QtWidgets import QHBoxLayout

        self.footerRow = QWidget(self)
        fr = QHBoxLayout(self.footerRow)
        fr.setContentsMargins(0, 0, 0, 0)
        fr.setSpacing(8)
        self.logoutBtn = PushButton(self.tr("退出 GitHub 登录"), self.footerRow)
        self.logoutBtn.setObjectName("feedbackLogoutButton")
        self.logoutBtn.clicked.connect(self._on_logout_clicked)
        fr.addWidget(self.logoutBtn)
        fr.addStretch(1)
        self.viewLayout.addWidget(self.footerRow)

        # 结果区（提交后显示）
        self.resultLabel = BodyLabel("", self)
        self.resultLabel.setWordWrap(True)
        self.resultLabel.hide()
        self.viewLayout.addWidget(self.resultLabel)
        self.linkRow = QWidget(self)
        lr = QHBoxLayout(self.linkRow)
        lr.setContentsMargins(0, 0, 0, 0)
        lr.setSpacing(10)
        self.openIssueBtn = HyperlinkButton("", self.tr("在浏览器打开这个 issue"), self.linkRow)
        self.openIssueBtn.hide()
        lr.addWidget(self.openIssueBtn)
        lr.addStretch(1)
        self.linkRow.hide()
        self.viewLayout.addWidget(self.linkRow)

        self.yesButton.setText(self.tr("提交 issue"))
        self.cancelButton.setText(self.tr("取消"))
        self.widget.setFixedWidth(680)
        self.setClosableOnMaskClicked(False)
        qconfig.themeChanged.connect(self._apply_theme)
        self._apply_theme()

    def _start_repo_check(self) -> None:
        """后台预检仓库是否开着 Issues（完成后由 _on_repo_checked 在界面线程显示）。"""
        self._checking_repo = True
        self.checkLabel.setText(self.tr("正在检查仓库的 Issues 状态…"))
        self.checkLabel.setStyleSheet("")
        self.checkLabel.show()
        worker = _RepoCheckWorker(self._gh_path, self.repo, self)
        worker.done.connect(self._on_repo_checked)
        self._check_worker = worker
        worker.start()

    def _on_repo_checked(self, note: str) -> None:
        self._checking_repo = False
        self._repo_checked = True
        self.repo_note = note or ""
        if self._closed:
            return
        self.checkLabel.hide()
        if self.result is not None and self.result.ok:
            return  # 已经提交成功，不再显示警告
        if self.repo_note:
            self.warnLabel.setText(self.repo_note)
            self.warnLabel.show()
            QTimer.singleShot(0, self.adjustSize)

    def _apply_theme(self, *_):
        from qfluentwidgets.common.style_sheet import isDarkTheme

        dark = isDarkTheme()
        self.warnLabel.setStyleSheet(
            f"color: {_BAD_DARK if dark else _BAD_LIGHT}; font-weight: 600;"
        )
        if self.result is not None:
            if self.result.ok:
                self.resultLabel.setStyleSheet(
                    f"color: {_GOOD_DARK if dark else _GOOD_LIGHT}; font-weight: 600;"
                )
            else:
                self.resultLabel.setStyleSheet(f"color: {_BAD_DARK if dark else _BAD_LIGHT};")

    # ---- 提交
    def validate(self) -> bool:
        if self._done:
            return True
        if self._sending:
            return False
        title = self.titleEdit.text().strip()
        if not title:
            _infobar("warning", self.tr("还没写标题"), self.tr("请先用一句话概括问题或建议"), self, 2600)
            self.titleEdit.setFocus()
            return False
        if self.repo_note:
            _infobar("error", self.tr("无法提交"), self.repo_note, self, INFOBAR_DURATION_FOREVER)
            return False
        # 预检若还没跑完不拦用户：直接提交，让 GitHub 的最终结果说话（仓库关闭时错误提示同样明确）
        body = self.bodyEdit.toPlainText().strip()
        if not body:
            _infobar("warning", self.tr("还没写正文"), self.tr("请描述发生了什么、怎么复现、期望的结果"), self, 2600)
            self.bodyEdit.setFocus()
            return False
        self._attach_log = bool(self.logCheckBox.isChecked())
        self._sending = True
        self.yesButton.setEnabled(False)
        self.yesButton.setText(self.tr("正在提交…"))
        self.titleEdit.setEnabled(False)
        self.bodyEdit.setEnabled(False)
        self.logoutBtn.setEnabled(False)
        self.logCheckBox.setEnabled(False)
        self._worker = _SendWorker(self._gh_path, title, body, self, attach_log=self._attach_log, login=self._login)
        self._worker.done.connect(self._on_done)
        self._worker.progress.connect(self._on_progress)
        self._worker.start()
        return False

    def _on_progress(self, text: str) -> None:
        if self._sending and text:
            # 提交中把阶段写进按钮旁/结果区，避免用户以为卡死
            self.resultLabel.show()
            self.resultLabel.setText(text)
            self.resultLabel.setStyleSheet("")
            try:
                self.adjustSize()
            except Exception:  # noqa: BLE001
                pass

    def _on_done(self, result: fb.IssueResult) -> None:
        if self._worker is not None:
            try:
                self._worker.wait(3000)
            except Exception:  # noqa: BLE001
                pass
        self._sending = False
        self.result = result
        self.logoutBtn.setEnabled(True)
        self.logCheckBox.setEnabled(True)
        self.resultLabel.show()
        self._apply_theme()
        if result.ok:
            self._done = True
            num = f" #{result.number}" if result.number else ""
            self.resultLabel.setText((self.tr("已提交：issue%s。感谢你的反馈！") % num) if result.number else self.tr("已提交，感谢你的反馈！"))
            if result.url:
                self.openIssueBtn.setUrl(result.url)
                self.openIssueBtn.show()
                self.linkRow.show()
            self.warnLabel.hide()
            self.footerRow.hide()
            self.yesButton.setEnabled(True)
            self.yesButton.setText(self.tr("完成"))
            self.cancelButton.hide()
            self._save_remembered_login()
            _infobar("success", self.tr("反馈已提交"), f"issue{num}", self, 3000)
        else:
            self.resultLabel.setText(self.tr("提交失败：") + (result.message or self.tr("未知错误")))
            self.titleEdit.setEnabled(True)
            self.bodyEdit.setEnabled(True)
            self.yesButton.setEnabled(True)
            self.yesButton.setText(self.tr("重新提交"))
            _infobar("error", self.tr("提交失败"), result.message or "", self, INFOBAR_DURATION_ERROR)
        QTimer.singleShot(0, self.adjustSize)

    def _save_remembered_login(self) -> None:
        """提交成功说明登录有效：记住「github 模式 + 账号名」并更新内存缓存（零子进程）。"""
        try:
            fb.remember_logged_in(self._login or "", self._gh_path)
        except Exception:  # noqa: BLE001
            logger.debug("保存反馈登录状态失败", exc_info=True)

    def _on_logout_clicked(self) -> None:
        if self._sending:
            return
        self.logoutBtn.setEnabled(False)
        ok, msg = fb.logout(self._gh_path, self._login)
        if ok:
            self.logged_out = True
            try:
                fb.set_mode(fb.MODE_ASK)
            except Exception:  # noqa: BLE001
                logger.exception("清除反馈方式失败")
            self.resultLabel.hide()
            _infobar("info", self.tr("已退出 GitHub 登录"), self.tr("本机 GitHub CLI 的登录凭证已移除"), self, 2600)
            super().reject()
        else:
            self.logoutBtn.setEnabled(True)
            self.resultLabel.setText(self.tr("退出登录失败：") + (msg or self.tr("未知错误")))
            self.resultLabel.setStyleSheet(f"color: {_bad_color()};")
            self.resultLabel.show()

    def _stop_check_worker(self) -> None:
        worker = self._check_worker
        if worker is not None and worker.isRunning():
            try:
                worker.wait(6000)
            except Exception:  # noqa: BLE001
                pass
        self._check_worker = None

    def reject(self) -> None:
        if self._sending:
            return
        self._closed = True
        self._stop_check_worker()
        super().reject()

    def closeEvent(self, event):  # noqa: N802 - Qt 命名
        if self._sending:
            event.ignore()
            return
        self._closed = True
        self._stop_check_worker()
        super().closeEvent(event)


# ============================================================================ ④ 标题栏问号按钮
class FeedbackTitleButton(TitleBarButton):
    """标题栏右上角（最小化/最大化/关闭左边）的问号按钮：点击即进入反馈流程。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("feedbackTitleButton")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip(self.tr("提供反馈"))
        self.setAccessibleName(self.tr("提供反馈"))
        # 图标边长（逻辑像素）。12px 时问号的墨迹约 7×11px、中心 (23.5, 16.5)，与旁边原生
        # 最小化（11×1 横线）/ 最大化（11×11 方框）/ 关闭（11×12 叉）的字形等高、同轴，观感一致；
        # 以前用 15px 时墨迹 9×14px，明显比另外三个大一圈。
        self._icon_px = 12
        self._apply_theme()
        qconfig.themeChanged.connect(self._apply_theme)

    def _apply_theme(self, *_):
        from qfluentwidgets.common.style_sheet import isDarkTheme

        if isDarkTheme():
            self.setNormalColor(QColor(255, 255, 255))
            self.setHoverColor(QColor(255, 255, 255))
            self.setPressedColor(QColor(255, 255, 255))
            self.setHoverBackgroundColor(QColor(255, 255, 255, 26))
            self.setPressedBackgroundColor(QColor(255, 255, 255, 51))
        else:
            self.setNormalColor(QColor(0, 0, 0))
            self.setHoverColor(QColor(0, 0, 0))
            self.setPressedColor(QColor(0, 0, 0))
            self.setHoverBackgroundColor(QColor(0, 0, 0, 26))
            self.setPressedBackgroundColor(QColor(0, 0, 0, 51))
        self.update()

    def _pixmap(self, color: QColor, size: int, dpr: float) -> QPixmap:
        """按设备像素比渲染矢量问号（高 DPI 下用更多物理像素，再以 dpr 缩放回逻辑尺寸）。"""
        qsize = QSize(max(1, int(round(size * dpr))), max(1, int(round(size * dpr))))
        pm = FIF.QUESTION.icon(color=color).pixmap(qsize)
        pm.setDevicePixelRatio(dpr)
        return pm

    def paintEvent(self, e):  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        color, bg = self._getColors()
        painter.setPen(Qt.NoPen)
        painter.setBrush(bg)
        painter.drawRect(self.rect())
        dpr = float(self.devicePixelRatioF() or 1.0)
        pm = self._pixmap(color, self._icon_px, dpr)
        size = float(self._icon_px)
        # 放在逻辑像素整数位置并居中（46×32 → 12px 图标位于 (17, 10)），与原生按钮的字形同轴
        x = int(round((self.width() - size) / 2.0))
        y = int(round((self.height() - size) / 2.0))
        painter.drawPixmap(QRectF(x, y, size, size), pm, QRectF(0, 0, pm.width(), pm.height()))
        painter.end()


def attach_feedback_button(window) -> Optional[FeedbackTitleButton]:
    """在主窗口标题栏的 最小化/最大化/关闭 左边插入问号（反馈）按钮。已存在则直接返回。"""
    bar = getattr(window, "titleBar", None)
    if bar is None:
        return None
    existing = getattr(bar, "feedbackBtn", None)
    if existing is not None:
        return existing
    btn = FeedbackTitleButton(bar)
    layout = getattr(bar, "buttonLayout", None)
    if layout is not None:
        layout.insertWidget(0, btn, 0, Qt.AlignTop)
    else:  # 其它标题栏实现：退回到 hBoxLayout 最前面
        bar.hBoxLayout.insertWidget(0, btn, 0, Qt.AlignTop)
    btn.clicked.connect(lambda *_: start_feedback(window, entry="titlebar"))
    btn.show()
    bar.feedbackBtn = btn
    return btn


# ============================================================================ 总入口
def start_feedback(parent=None, *, entry: str = "settings") -> str:
    """反馈总入口（设置页卡片与标题栏问号按钮共用）。

    记住的选择优先：
    * ``browser``（选过「不登录」）→ 直接打开 issues 网页，不弹任何框；
    * ``github`` 且本机 gh 仍是已登录状态 → 直接弹出「填写反馈」框；
    * 还没选过 / 选择失效（登录被移除）→ 弹出两个选项；选登录则走设备码登录后填写。
    返回 ``"web"`` / ``"submitted"`` / ``"cancelled"`` / ``"closed"`` / ``"logged_out"``。
    """
    mode = fb.get_mode()
    if mode == fb.MODE_BROWSER:
        open_feedback_page()
        return "web"
    state = fb.check_auth()
    if mode == fb.MODE_ASK and state.logged_in:
        # 已经登录过 GitHub（gh 里有令牌）但选择没被记住（例如旧版缺陷留下的状态）：直接进填写框并补记
        try:
            fb.remember_logged_in(state.login, state.gh_path)
        except Exception:  # noqa: BLE001
            logger.debug("补记反馈方式失败", exc_info=True)
    if state.logged_in and mode in (fb.MODE_GITHUB, fb.MODE_ASK):
        comp = FeedbackComposeDialog(parent, state=state)
        comp.exec_()
        if comp.logged_out:
            return "logged_out"
        return "submitted" if (comp.result is not None and comp.result.ok) else "closed"
    dlg = FeedbackChoiceDialog(parent, gh_state=state)
    dlg.exec_()
    choice = dlg.choice
    if choice == FeedbackChoiceDialog.WEB:
        try:
            fb.set_mode(fb.MODE_BROWSER)
        except Exception:  # noqa: BLE001
            logger.exception("保存反馈方式失败")
        open_feedback_page()
        return "web"
    if choice != FeedbackChoiceDialog.LOGIN:
        return "cancelled"
    if not state.logged_in:
        login = GhLoginDialog(parent)
        login.exec_()
        if not login.logged_in:
            return "cancelled"
        state = fb.check_auth()
        if not state.logged_in and login.login_name:
            state = fb.AuthState(
                installed=True, logged_in=True, login=login.login_name, gh_path=login._gh_path or state.gh_path
            )
    try:
        fb.set_mode(fb.MODE_GITHUB, login=state.login)
    except Exception:  # noqa: BLE001
        logger.exception("保存反馈方式失败")
    comp = FeedbackComposeDialog(parent, state=state)
    comp.exec_()
    if comp.logged_out:
        return "logged_out"
    return "submitted" if (comp.result is not None and comp.result.ok) else "closed"


def feedback_mode_summary() -> str:
    """设置页「反馈方式」一行显示的状态文字（走本地快路径，不联网、不卡界面）。"""
    mode = fb.get_mode()
    if mode == fb.MODE_BROWSER:
        return "不登录 GitHub（点反馈直接打开 Issues 网页）"
    state = fb.check_auth()
    if state.logged_in:
        return f"已登录 GitHub：{state.login or '当前账号'}（点反馈直接填写并提交 issue）"
    if mode == fb.MODE_GITHUB:
        return "登录 GitHub 在软件内提交（登录已失效，点反馈会重新引导登录）"
    return "未选择（点反馈可选登录 GitHub 在软件内提交，或不登录打开网页）"


__all__ = [
    "FeedbackChoiceDialog",
    "FeedbackComposeDialog",
    "FeedbackTitleButton",
    "GhLoginDialog",
    "attach_feedback_button",
    "feedback_mode_summary",
    "open_feedback_page",
    "start_feedback",
]
