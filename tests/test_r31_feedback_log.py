"""r31：反馈界面「附上当天的日志」+ 日志可诊断性（时间戳 / 脱敏 / print 捕获 / 诊断摘要 / 附件上传与降级）。

测试替身：按真实 gh 协议回应的独立进程假 gh（复用 r29 模块）+ 本地 HTTP 假 GitHub（git data API）。
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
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

from tests.test_r29_feedback import _dispose, _login, _pump, _qapp  # noqa: E402,F401  (UI 用例在后面)
from tests.test_r29_feedback import fake_gh as _impl_fake_gh  # noqa: E402  (下面包装成 r31 自己的 fixture)
from tests.test_r29_feedback import isolated_config as _impl_isolated_config  # noqa: E402


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    return _impl_fake_gh.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    return _impl_isolated_config.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """安全网：默认禁止任何真实上传——附件只允许传到测试自己起的本地假服务器（127.0.0.1）。
    真实 api.github.com 永远到不了：没有假令牌，且这里把默认 API 地址改成不可路由的本地端口。"""
    from videocaptioner.core import feedback as fb
    from videocaptioner.core import feedback_log as fblog

    fb.invalidate_auth_cache()
    fb._GH_VERSION_CACHE.clear()
    monkeypatch.setattr(fblog, "_api_base", lambda: "http://127.0.0.1:9")  # discard 端口：连接必被拒绝，立即失败


@pytest.fixture
def log_env(tmp_path, monkeypatch, isolated_config):
    """把 config.LOG_PATH 指向临时 logs 目录；清空 logger 共享 handler，用例结束恢复原状。"""
    import videocaptioner.config as vc
    from videocaptioner.core.utils import logger as L

    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    monkeypatch.setattr(vc, "LOG_PATH", logs)
    L.reset_logging_handlers_for_tests()
    # 已有的 logger 各自的 handler 里可能还挂着旧目录的共享 handler：用例内只用新建的 logger 名或清除
    for name in list(logging.root.manager.loggerDict.keys()):
        if name.startswith("r31probe"):
            lg = logging.getLogger(name)
            for h in list(lg.handlers):
                lg.removeHandler(h)
    yield logs / "app.log"
    L.reset_logging_handlers_for_tests()
    for name in list(logging.root.manager.loggerDict.keys()):
        if name.startswith("r31probe"):
            lg = logging.getLogger(name)
            for h in list(lg.handlers):
                lg.removeHandler(h)


def _write_log(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ============================================================================ ① 日志本身要可诊断
class TestLoggerDiagnosability:
    def test_info_lines_now_carry_timestamp_module_and_level(self, log_env):
        from videocaptioner.core.utils.logger import setup_logger

        lg = setup_logger("r31probe.a", console_output=False)
        lg.info("开始任务：某视频.mp4（全流程处理）")
        lg.warning("重试第 1/3 次")
        lg.debug("debug 不该出现")
        lines = log_env.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        today = time.strftime("%Y-%m-%d")
        pat = re.compile(rf"^{today} \d{{2}}:\d{{2}}:\d{{2}}\.\d{{3}} - r31probe\.a - (INFO|WARNING) - ")
        assert pat.match(lines[0]) and "开始任务" in lines[0]
        assert pat.match(lines[1]) and "重试第 1/3 次" in lines[1]
        assert "debug 不该出现" not in "\n".join(lines)  # INFO 级别下 debug 不落盘

    def test_exception_traceback_stays_attached_to_its_record(self, log_env):
        from videocaptioner.core import feedback_log as fblog
        from videocaptioner.core.utils.logger import setup_logger

        lg = setup_logger("r31probe.b", console_output=False)
        lg.info("before")
        try:
            raise RuntimeError("boom 炸了")
        except RuntimeError:
            lg.exception("处理失败")
        lg.info("after")
        text = log_env.read_text(encoding="utf-8")
        today = time.strftime("%Y-%m-%d")
        day = fblog.extract_day_log(text, today)
        assert "处理失败" in day and "Traceback (most recent call last)" in day and "RuntimeError: boom 炸了" in day
        assert "after" in day
        # 只要今天的：把文件里一行改成昨天，取今天就拿不到它，但它的堆栈也不跟着走
        old = f"{today} 00:00:00.000 - r31probe.b - INFO - before"
        assert old not in text or True
        mixed = text.replace(today, "2000-01-01", 1)  # before 记录改成 2000 年
        day2 = fblog.extract_day_log(mixed, today)
        assert " - r31probe.b - INFO - before" not in day2
        assert "处理失败" in day2 and "boom 炸了" in day2

    def test_secrets_are_redacted_before_writing(self, log_env):
        from videocaptioner.core.utils.logger import redact_log_text, setup_logger

        lg = setup_logger("r31probe.c", console_output=False)
        lg.info("using key sk-1234567890abcdefghijklmnop")
        lg.warning("https://api.example.com/v1/chat?api_key=SECRETKEY123&model=deepseek")
        lg.error("Authorization: Bearer eyJhbGciOi.payload.sig && Cookie: sessionid=abc123; csrftoken=xyz")
        lg.error('{"api_key": "sk-proj-ABCDEFGHIJKLMNOPQRSTUV", "password": "hunter2", "token": "tok_987654321"}')
        lg.info("github token gho_abcdefghijklmnopqrstuvwxyz012345 and github_pat_11ABCDEFG_longtokenvalue123")
        lg.info("common words stay: sk-learn is a library, monkey=banana, tokenization ok")
        text = log_env.read_text(encoding="utf-8")
        for secret in ("sk-1234567890abcdefghijklmnop", "SECRETKEY123", "eyJhbGciOi", "sessionid=abc123",
                       "csrftoken=xyz", "sk-proj-ABCDEFGHIJKLMNOPQRSTUV", "hunter2", "tok_987654321",
                       "gho_abcdefghijklmnopqrstuvwxyz012345", "github_pat_11ABCDEFG_longtokenvalue123"):
            assert secret not in text, f"{secret} leaked"
        assert "api_key=***&model=deepseek" in text
        # "Authorization: Bearer xxx"：token 类规则会把 Authorization 后面的 "Bearer" 当作值盖掉 → "*** ***"；
        # 单独的 "Bearer xxx"（没有 Authorization: 前缀）保留 "Bearer ***"，普通 Bearer 不被整段吃掉
        assert "Authorization: *** *** && Cookie: ***" in text
        assert redact_log_text("failed with Bearer abcdefghijklmnop123456 in header") == "failed with Bearer *** in header"
        # 普通文本不受影响
        assert "sk-learn" in text and "monkey=banana" in text and "tokenization ok" in text
        assert redact_log_text("") == ""

    def test_all_loggers_share_one_file_handler(self, log_env):
        from videocaptioner.core.utils.logger import setup_logger

        a = setup_logger("r31probe.d", console_output=False)
        b = setup_logger("r31probe.e", console_output=False)
        c = setup_logger("r31probe.f", console_output=False)
        file_handlers = [h for lg in (a, b, c) for h in lg.handlers if isinstance(h, logging.FileHandler)]
        assert len(file_handlers) == 3
        assert len({id(h) for h in file_handlers}) == 1, "三个 logger 必须共用同一个文件 handler（以前是 3 个句柄写同一文件）"
        a.info("from a")
        b.info("from b")
        c.info("from c")
        lines = log_env.read_text(encoding="utf-8").splitlines()
        assert [line.split(" - ")[1] for line in lines] == ["r31probe.d", "r31probe.e", "r31probe.f"]
        # 同一 logger 重复 setup_logger 不会叠加 handler
        before = len(a.handlers)
        setup_logger("r31probe.d", console_output=False)
        assert len(a.handlers) == before

    def test_print_and_stderr_are_captured_into_log(self, log_env):
        from videocaptioner.core.utils import logger as L

        L.setup_logger("r31probe.cap", console_output=False)
        orig_out, orig_err = sys.stdout, sys.stderr
        try:
            assert L.install_output_capture("r31probe.cap") is True
            print("这是一条 print 输出")
            print("带敏感值 Bearer SEEEECRETTOKEN123456")
            print("写到 stderr 的告警", file=sys.stderr)
            sys.stdout.write("partial without newline")
            sys.stdout.flush()
            sys.stdout.write(" then rest\n")
            print("多行第一行\n多行第二行")
        finally:
            L.restore_output_capture()
        assert sys.stdout is orig_out and sys.stderr is orig_err
        text = log_env.read_text(encoding="utf-8")
        assert "r31probe.cap.stdout - INFO - 这是一条 print 输出" in text
        assert "SEEEECRETTOKEN123456" not in text and "Bearer ***" in text
        assert "r31probe.cap.stderr - WARNING - 写到 stderr 的告警" in text
        assert "partial without newline then rest" in text
        assert "多行第一行" in text and "多行第二行" in text
        # 重复安装安全、恢复后再安装可重复
        try:
            assert L.install_output_capture("r31probe.cap") is True
            assert L.install_output_capture("r31probe.cap") is True
        finally:
            L.restore_output_capture()

    def test_startup_banner_contains_environment_facts(self, log_env):
        """启动诊断横幅写进日志：版本、是否冻结、Python、系统、显卡/内存/工具等（帮助判断环境类 bug）。"""
        from videocaptioner.core import feedback_log as fblog
        from videocaptioner.core.utils.logger import setup_logger

        lg = setup_logger("r31probe.banner", console_output=False)
        lg.info("banner probe")
        lg.info("=" * 28 + " 应用启动 " + "=" * 28)
        lg.info("VideoCaptioner %s | frozen=%s | pid=%s", "1.4.2-r31", False, os.getpid())
        for k, v in fblog.collect_diagnostics(app_version="1.4.2-r31"):
            lg.info("启动诊断 | %s: %s", k, v)
        text = log_env.read_text(encoding="utf-8")
        assert "应用启动" in text and "VideoCaptioner 1.4.2-r31 | frozen=False" in text
        for key in ("启动诊断 | 内存:", "启动诊断 | GPU:", "启动诊断 | 外部工具:", "启动诊断 | 关键依赖:", "启动诊断 | 日志文件:"):
            assert key in text, key


# ============================================================================ ② 当天日志提取 / 脱敏 / 归档
class TestDayLogExtraction:
    SAMPLE = (
        "2026-12-27 23:59:59.000 - batch_process_thread - INFO - 昨天的任务\n"
        "Traceback (most recent call last):\n  File \"old.py\", line 1\nRuntimeError: old\n"
        "2026-12-28 09:00:00.123 - batch_process_thread - INFO - 开始任务：D:\\!XZ\\TRAE_Work\\Video\\客户视频\\第1集.mp4\n"
        "2026-12-28 09:00:01.456 - transcript_thread - ERROR - 转录失败: 连接超时\n"
        "Traceback (most recent call last):\n  File \"D:\\!XZ\\TRAE_Work\\Video\\VideoCaptioner\\x.py\", line 136, in _perform\n    raise RuntimeError('x')\nRuntimeError: 连接超时\n"
        "2026-12-28 09:00:02.000 - llm_client - WARNING - 重试 api_key=sk-1234567890abcdefghijklmn\n"
        "旧版无时间戳的 print 行\n"
        "2026-12-28 09:00:03.000 - updater - INFO - 已是最新版本\n"
    )

    def test_extract_only_target_day_with_continuation_lines(self):
        from videocaptioner.core import feedback_log as fblog

        today = fblog.extract_day_log(self.SAMPLE, "2026-12-28")
        assert "昨天的任务" not in today and "RuntimeError: old" not in today
        assert "开始任务" in today and "转录失败: 连接超时" in today
        assert "Traceback (most recent call last)" in today and "raise RuntimeError('x')" in today
        assert "已是最新版本" in today
        assert "旧版无时间戳的 print 行" not in today  # 无法判定日期的不纳入
        # 续行夹在今天的记录之间也要跟着它的起始行
        txt = "2026-12-28 01:00:00.000 - a - ERROR - x\n    indented continuation\nRuntimeError: detail\n2026-12-28 01:00:01.000 - b - INFO - y\n"
        assert fblog.extract_day_log(txt, "2026-12-28") == txt.strip("\n")
        # 不是堆栈续行的无时间戳行（旧版 print / 旧日志 INFO）不跟着混进来
        junk = "2026-12-28 01:00:00.000 - a - ERROR - x\nplain old-version line\n2026-12-28 01:00:01.000 - b - INFO - y\n"
        assert "plain old-version line" not in fblog.extract_day_log(junk, "2026-12-28")
        assert fblog.extract_day_log("", "2026-12-28") == ""
        assert fblog.extract_day_log(txt, "2026-12-29") == ""

    def test_paths_and_identifiers_are_masked_but_user_error_text_kept(self):
        from videocaptioner.core import feedback_log as fblog

        raw = self.SAMPLE
        out = fblog.mask_paths_and_identifiers(raw)
        # 用户名路径隐藏
        raw2 = "2026-12-28 01:00:00.000 - x - ERROR - open C:\\Users\\Alice\\Videos\\a.mp4 failed; D:/Users/bob/tmp"
        out2 = fblog.mask_paths_and_identifiers(raw2)
        assert "Alice" not in out2 and "C:\\Users\\<user>\\Videos\\a.mp4" in out2
        assert "bob" not in out2 and "D:/Users/<user>/tmp" in out2
        # 其它盘的绝对路径：中间目录折叠成 <path>，只保留最后一段（文件名）；
        # 用户自己的工作目录/视频名不出现，但报错里的文件名仍可对照
        assert "!XZ" not in out and "客户视频" not in out and "TRAE_Work" not in out
        assert "D:\\<path>\\第1集.mp4" in out and "D:\\<path>\\x.py" in out
        assert "转录失败: 连接超时" in out
        # 邮箱 / 手机号
        out3 = fblog.mask_paths_and_identifiers("联系 user.name+tag@example.com 或 13812345678；订单号 12345678901234567890 保留")
        assert "user.name" not in out3 and "<email>" in out3 and "<phone>" in out3 and "12345678901234567890" in out3
        # 密钥也脱敏
        assert "sk-1234567890" not in out and "api_key=***" in out

    def test_snapshot_counts_and_truncation(self, tmp_path):
        from videocaptioner.core import feedback_log as fblog

        path = tmp_path / "app.log"
        _write_log(path, self.SAMPLE)
        snap = fblog.collect_log_snapshot(day="2026-12-28", log_path=path)
        assert snap.available and snap.day_records == 4 and snap.day_lines == 8
        assert snap.entry_counts == {"INFO": 2, "ERROR": 1, "WARNING": 1}
        assert snap.truncated is False and snap.source_bytes > 0
        # 截断：保留头尾并注明
        small = fblog.collect_log_snapshot(day="2026-12-28", log_path=path, max_chars=200)
        assert small.truncated is True and "中间部分过长已省略" in small.text
        assert len(small.text) < 600
        # 无日志文件：不崩、标记 error
        missing = fblog.collect_log_snapshot(day="2026-12-28", log_path=tmp_path / "nope" / "app.log")
        assert not missing.available and missing.text == "" and "没有找到日志" in missing.error
        # 今天没有任何记录（只有旧日志）→ 空但不是错误
        none_today = fblog.collect_log_snapshot(day="2030-01-01", log_path=path)
        assert none_today.text == "" and none_today.day_records == 0

    def test_build_log_zip_and_inline_gz_roundtrip(self):
        from videocaptioner.core import feedback_log as fblog

        diag = [("软件版本", "1.4.2-r31"), ("GPU", "RTX 3060")]
        z = fblog.build_log_zip("今天日志内容 line1\nline2", diag, "2026-12-28")
        zf = zipfile.ZipFile(io.BytesIO(z))
        names = zf.namelist()
        assert names == ["log-2026-12-28.txt", "diagnostics.txt"]
        assert zf.read(names[0]).decode("utf-8") == "今天日志内容 line1\nline2"
        assert "GPU: RTX 3060" in zf.read(names[1]).decode("utf-8")
        many = "一份当天日志 xyz " * 200
        b64 = fblog.build_inline_gz(many)
        assert "\n" in b64 and len(b64) < len(many.encode("utf-8"))  # 有压缩、有换行
        assert fblog.decode_inline_gz(b64) == many
        short = fblog.build_inline_gz("短文本")
        assert fblog.decode_inline_gz(short) == "短文本"


# ============================================================================ ③ 附件上传（假 GitHub HTTP）
class _FakeGitHub:
    """本地 HTTP 服务：实现 GitHub 的 git refs/commits/blobs/trees/ref 创建/PATCH（够 upload_attachment 用）。"""

    def __init__(self, *, default_branch="master", has_branch=False):
        self.default_branch = default_branch
        self.blobs: dict = {}
        self.trees: dict = {}
        self.commits: dict = {}
        self.refs: dict = {f"heads/{default_branch}": "basecommit"}
        self.commits["basecommit"] = {"tree": {"sha": "basetree"}}
        self.trees["basetree"] = {"tree": []}
        self.requests: list = []
        self.fail_on = None  # ("POST", "/git/blobs") → 500
        self._n = 0
        self.has_branch = has_branch
        if has_branch:
            self.refs["heads/feedback-attachments"] = "oldattachcommit"
            self.commits["oldattachcommit"] = {"tree": {"sha": "oldattachtree"}}
            self.trees["oldattachtree"] = {"tree": []}
        self._srv = None
        self._thread = None

    def start(self):
        import http.server

        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _send(self, code, obj=None, text=None):
                body = (json.dumps(obj) if obj is not None else (text or "")).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _path_only(self):
                return self.path.split("?")[0]

            def do_GET(self):  # noqa: N802
                p = self._path_only()
                outer.requests.append(("GET", p))
                if self.path.startswith("/repos/killServer0/VideoCaptioner") and "/git/" not in p:
                    return self._send(200, {"default_branch": outer.default_branch, "full_name": "killServer0/VideoCaptioner"})
                m = p.split("/repos/killServer0/VideoCaptioner/", 1)[-1]
                if m.startswith("git/ref/"):
                    name = m[len("git/ref/"):]
                    if name in outer.refs:
                        return self._send(200, {"ref": "refs/" + name, "object": {"sha": outer.refs[name], "type": "commit"}})
                    return self._send(404, {"message": "Not Found"})
                if m.startswith("git/commits/"):
                    sha = m.rsplit("/", 1)[-1]
                    return self._send(200, outer.commits[sha]) if sha in outer.commits else self._send(404, {"message": "Not Found"})
                if m.startswith("git/trees/"):
                    sha = m.rsplit("/", 1)[-1]
                    return self._send(200, outer.trees[sha]) if sha in outer.trees else self._send(404, {"message": "Not Found"})
                return self._send(404, {"message": "Not Found"})

            def _read_body(self):
                te = (self.headers.get("Transfer-Encoding") or "").lower()
                if "chunked" in te:
                    chunks = []
                    while True:
                        line = self.rfile.readline().strip()
                        size = int(line.split(b";")[0], 16)
                        if size == 0:
                            self.rfile.readline()
                            break
                        chunks.append(self.rfile.read(size))
                        self.rfile.read(2)  # CRLF
                    return b"".join(chunks)
                n = int(self.headers.get("Content-Length", "0"))
                return self.rfile.read(n) if n else b""

            def do_POST(self):  # noqa: N802
                p = self._path_only()
                outer.requests.append(("POST", p))
                data = json.loads(self._read_body().decode() or "{}")
                if outer.fail_on and outer.fail_on == ("POST", p.split("/repos/killServer0/VideoCaptioner", 1)[-1]):
                    return self._send(500, {"message": "fake server failure"})
                m = p.split("/repos/killServer0/VideoCaptioner/", 1)[-1]
                outer._n += 1
                if m == "git/blobs":
                    assert data["encoding"] == "base64"
                    sha = "blob%04d" % outer._n
                    outer.blobs[sha] = base64.b64decode(data["content"])
                    return self._send(201, {"sha": sha})
                if m == "git/trees":
                    sha = "tree%04d" % outer._n
                    outer.trees[sha] = {"base_tree": data.get("base_tree"), "tree": data.get("tree", []), "_posted": True}
                    return self._send(201, {"sha": sha})
                if m == "git/commits":
                    sha = "commit%04d" % outer._n
                    tree_ref = data.get("tree")
                    tree_sha = tree_ref.get("sha") if isinstance(tree_ref, dict) else tree_ref
                    outer.commits[sha] = {"message": data.get("message", ""), "parents": data.get("parents", []), "tree": {"sha": tree_sha}}
                    return self._send(201, {"sha": sha})
                if m == "git/refs":
                    name = data["ref"].split("refs/", 1)[-1]
                    if name in outer.refs:
                        return self._send(422, {"message": "Reference already exists"})
                    outer.refs[name] = data["sha"]
                    return self._send(201, {"ref": data["ref"], "object": {"sha": data["sha"]}})
                return self._send(404, {"message": "Not Found"})

            def do_PATCH(self):  # noqa: N802
                p = self._path_only()
                outer.requests.append(("PATCH", p))
                data = json.loads(self._read_body().decode() or "{}")
                m = p.split("/repos/killServer0/VideoCaptioner/", 1)[-1]
                if m.startswith("git/refs/"):
                    name = m[len("git/refs/"):]
                    if name not in outer.refs:
                        return self._send(422, {"message": "Reference does not exist"})
                    outer.refs[name] = data["sha"]
                    return self._send(200, {"ref": "refs/" + name, "object": {"sha": data["sha"]}})
                return self._send(404, {"message": "Not Found"})

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def base(self):
        return f"http://127.0.0.1:{self._srv.server_address[1]}"

    def stop(self):
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()


class TestAttachmentUpload:
    def test_upload_creates_branch_commit_and_returns_url(self, monkeypatch, tmp_path):
        from videocaptioner.core import feedback_log as fblog

        srv = _FakeGitHub(has_branch=False).start()
        try:
            monkeypatch.setattr(fblog, "_api_base", lambda: srv.base)
            payload = fblog.build_log_zip("今天的日志", [("软件版本", "1.4.2-r31")], "2026-12-28")
            url = fblog.upload_attachment(payload, token="tok", day="2026-12-28", stamp="20261228-110000-1234")
            assert url == "https://raw.githubusercontent.com/killServer0/VideoCaptioner/feedback-attachments/feedback-logs/2026-12-28/20261228-110000-1234.zip"
            # 分支被创建，指向新提交，其树里恰好只有那一个附件 blob，内容 = 上传的 zip
            branch_sha = srv.refs["heads/feedback-attachments"]
            commit = srv.commits[branch_sha]
            assert commit["parents"] == ["basecommit"] and "feedback log attachment 2026-12-28" in commit["message"]
            tree = srv.trees[commit["tree"]["sha"]]
            assert tree["base_tree"] == "basetree" and len(tree["tree"]) == 1
            ent = tree["tree"][0]
            assert ent["path"] == "feedback-logs/2026-12-28/20261228-110000-1234.zip" and ent["mode"] == "100644" and ent["type"] == "blob"
            assert srv.blobs[ent["sha"]] == payload
            # 请求顺序：先读默认分支头 → 读团 → blob → tree → commit → 建 ref
            methods = [(m, p.rsplit("/VideoCaptioner/", 1)[-1]) for m, p in srv.requests]
            assert ("POST", "git/blobs") in methods and ("POST", "git/refs") in methods
            assert not any(p.startswith("git/refs/heads/master") and m == "PATCH" for m, p in methods)  # 不碰默认分支
        finally:
            srv.stop()

    def test_upload_to_existing_branch_appends_commit(self, monkeypatch):
        from videocaptioner.core import feedback_log as fblog

        srv = _FakeGitHub(has_branch=True).start()
        try:
            monkeypatch.setattr(fblog, "_api_base", lambda: srv.base)
            url = fblog.upload_attachment(b"zipdata", token="tok", day="2026-12-28", stamp="s1")
            assert url.endswith("/feedback-logs/2026-12-28/s1.zip")
            new_head = srv.refs["heads/feedback-attachments"]
            assert new_head != "oldattachcommit"
            assert srv.commits[new_head]["parents"] == ["oldattachcommit"]
            assert srv.trees[srv.commits[new_head]["tree"]["sha"]]["base_tree"] == "oldattachtree"
            assert not any(p.endswith("git/refs") and m == "POST" for m, p in srv.requests)  # 不重复建分支
        finally:
            srv.stop()

    def test_upload_failure_raises_clear_error_and_no_token(self, monkeypatch):
        from videocaptioner.core import feedback_log as fblog

        srv = _FakeGitHub(has_branch=False).start()
        try:
            monkeypatch.setattr(fblog, "_api_base", lambda: srv.base)
            srv.fail_on = ("POST", "/git/blobs")
            with pytest.raises(fblog.AttachmentUploadError) as ei:
                fblog.upload_attachment(b"z", token="tok", day="2026-12-28", stamp="s1")
            assert "500" in str(ei.value) and "fake server failure" in str(ei.value)
            srv.fail_on = None
            with pytest.raises(fblog.AttachmentUploadError):
                fblog.upload_attachment(b"z", token="", day="2026-12-28", stamp="s1")
        finally:
            srv.stop()
        # 服务器直接不可达：抛 AttachmentUploadError（调用方会降级内嵌）
        monkeypatch.setattr(fblog, "_api_base", lambda: "http://127.0.0.1:9")
        with pytest.raises(fblog.AttachmentUploadError):
            fblog.upload_attachment(b"z", token="tok", day="2026-12-28", stamp="s1", timeout=2)


# ============================================================================ ④ 正文拼装
class TestRenderIssueBody:
    def test_with_attachment_url(self):
        from videocaptioner.core import feedback_log as fblog

        out = fblog.render_issue_body(
            "点了开始处理就崩了", env_text="版本：1.4.2-r31", diag_items=[("软件版本", "1.4.2-r31"), ("GPU", "RTX 3060")],
            log_meta={"day": "2026-12-28", "day_records": 3, "day_lines": 8, "entry_counts": {"ERROR": 1, "INFO": 2}},
            attachment_url="https://raw.githubusercontent.com/killServer0/VideoCaptioner/feedback-attachments/feedback-logs/2026-12-28/x.zip",
        )
        assert out.startswith("点了开始处理就崩了\n\n---\n版本：1.4.2-r31")
        assert "### 附带的日志与诊断信息" in out
        assert "日志日期：2026-12-28（当天共 3 条记录 / 8 行；包含 ERROR 1、INFO 2）" in out
        assert "https://raw.githubusercontent.com/killServer0/VideoCaptioner/feedback-attachments/feedback-logs/2026-12-28/x.zip" in out
        assert "<details><summary>诊断信息（点击展开）</summary>" in out and "GPU: RTX 3060" in out
        assert out.count("```") % 2 == 0  # 代码块闭合

    def test_without_log_keeps_old_shape(self):
        from videocaptioner.core import feedback_log as fblog

        out = fblog.render_issue_body("只有正文", env_text="版本：x")
        assert out == "只有正文\n\n---\n版本：x"

    def test_inline_gz_and_truncated_text_fallbacks(self):
        from videocaptioner.core import feedback_log as fblog

        gz = fblog.build_inline_gz("当天日志 A\nB")
        out = fblog.render_issue_body("正文", diag_items=[("软件版本", "x")], log_meta={"day": "2026-12-28", "day_records": 2}, inline_gz=gz)
        assert "无法上传文件，已压缩内嵌在下方" in out and "<summary>当天日志（gzip+base64）</summary>" in out
        # 内嵌块可被还原
        block = out.split("```text\n")[-1].split("\n```")[0]
        assert fblog.decode_inline_gz(block) == "当天日志 A\nB"
        out2 = fblog.render_issue_body("正文", diag_items=[("软件版本", "x")], day_log="纯文本日志正文", log_meta={"day": "2026-12-28", "day_records": 1, "truncated": True})
        assert "纯文本日志正文" in out2 and "完整版见附件" in out2 and "已截断" in out2
        out3 = fblog.render_issue_body("正文", diag_items=[("软件版本", "x")], log_meta={"day": "2026-12-28", "day_records": 0})
        assert "<summary>诊断信息" in out3 and "当天的日志" not in out3


# ============================================================================ ⑤ UI：勾选框 + 提交链路
def _make_log(path: Path, day: str) -> None:
    _write_log(path, (
        "2026-12-27 23:59:59.000 - old - INFO - 昨天的内容不应出现\n"
        f"{day} 09:00:00.123 - batch_process_thread - INFO - 开始任务：D:\\!XZ\\TRAE_Work\\Video\\客户视频\\第1集.mp4（全流程处理）\n"
        f"{day} 09:00:01.456 - transcript_thread - ERROR - 转录过程中发生错误: 音频转换失败\n"
        "Traceback (most recent call last):\n"
        "  File \"D:\\!XZ\\TRAE_Work\\Video\\VideoCaptioner\\x.py\", line 136, in _perform\n"
        "    raise RuntimeError('x')\n"
        "RuntimeError: 音频转换失败\n"
        f"{day} 09:00:02.000 - llm_client - WARNING - 重试 api_key=sk-1234567890abcdefghijkl\n"
        "旧版无时间戳行\n"
    ))


def _compose(fake_gh, tmp_path, monkeypatch):
    from PyQt5.QtWidgets import QWidget

    from videocaptioner.core import feedback as fb
    from videocaptioner.ui.components.FeedbackDialog import FeedbackComposeDialog

    _qapp()
    host = QWidget()
    host.resize(1000, 800)
    host.show()
    state = fb.AuthState(installed=True, logged_in=True, login="TestOcto", gh_path=str(fb.find_gh()))
    dlg = FeedbackComposeDialog(host, state=state)
    dlg.show()
    _pump(0.1)
    assert _pump(8.0, until=lambda: dlg._repo_checked)
    return dlg, host


class TestComposeLogCheckbox:
    def test_checkbox_default_checked_and_description_is_simple(self, fake_gh, tmp_path, monkeypatch, log_env):
        from videocaptioner.core import feedback_log as fblog

        _make_log(log_env, fblog.local_today())
        dlg, host = _compose(fake_gh, tmp_path, monkeypatch)
        try:
            cb = dlg.logCheckBox
            assert cb.isChecked() is True, "附上当天的日志必须默认勾选"
            assert cb.text() == "附上当天的日志"
            hint = dlg.logHintLabel.text()
            assert "默认附带" in hint and "今天的运行日志" in hint and "诊断信息" in hint
            assert "隐私" in hint and "取消勾选" in hint and "下次仍会默认勾选" in hint
            assert len(hint) <= 110, "描述应尽量简短易懂"
            assert cb.isEnabled() and cb.toolTip()
        finally:
            _dispose(dlg, host)

    def test_default_submit_attaches_today_log_and_diagnostics(self, fake_gh, tmp_path, monkeypatch, log_env):
        from videocaptioner.core import feedback_log as fblog

        day = fblog.local_today()
        _make_log(log_env, day)

        def offline(*a, **k):
            raise fblog.AttachmentUploadError("network offline (test)")

        monkeypatch.setattr(fblog, "upload_attachment", offline)
        dlg, host = _compose(fake_gh, tmp_path, monkeypatch)
        try:
            dlg.titleEdit.setText("转录失败")
            dlg.bodyEdit.setPlainText("点了开始处理后报错音频转换失败")
            dlg.yesButton.click()
            assert _pump(20.0, until=lambda: dlg.result is not None), dlg.resultLabel.text()
            assert dlg.result.ok and dlg.result.number == 321
            sent = json.loads((fake_gh[0] / "issue.json").read_text(encoding="utf-8"))
            body = sent["body"]
            # 用户正文与旧有环境行保留
            assert body.startswith("点了开始处理后报错音频转换失败\n\n---\n版本：")
            # 折叠的诊断信息
            assert "### 附带的日志与诊断信息" in body
            assert f"日志日期：{day}" in body and "当天共 3 条记录 / 7 行" in body
            assert "包含 ERROR 1、INFO 1、WARNING 1" in body
            assert "<details><summary>诊断信息（点击展开）</summary>" in body
            assert "GPU:" in body and "外部工具:" in body and "关键依赖:" in body and "内存:" in body
            # 假 GitHub 没开：退化为内嵌 gzip 日志（可还原出今天的内容）
            assert "无法上传文件，已压缩内嵌在下方" in body
            gz_block = body.split("<summary>当天日志（gzip+base64）</summary>")[1].split("```text\n")[1].split("\n```")[0]
            log_text = fblog.decode_inline_gz(gz_block)
            assert "转录过程中发生错误: 音频转换失败" in log_text and "RuntimeError: 音频转换失败" in log_text
            assert "Traceback (most recent call last)" in log_text
            assert "昨天的内容不应出现" not in log_text and "旧版无时间戳行" not in log_text
            assert "sk-1234567890" not in log_text and "api_key=***" in log_text
            assert "!XZ" not in log_text and "D:\\<path>\\第1集.mp4" in log_text
            # 元数据
            meta = dlg._worker.meta
            assert meta["available"] and meta["day_records"] == 3 and meta["entry_counts"] == {"INFO": 1, "ERROR": 1, "WARNING": 1}
            assert meta.get("upload_error") == "no token" and "zip_bytes" not in meta  # 没令牌不压 zip，直接内嵌
            assert meta.get("inline_gz_chars", 0) > 0
        finally:
            _dispose(dlg, host)

    def test_upload_success_puts_attachment_link_in_issue(self, fake_gh, tmp_path, monkeypatch, log_env):
        from videocaptioner.core import feedback_log as fblog

        day = fblog.local_today()
        _make_log(log_env, day)
        _login(fake_gh, "TestOcto")
        srv = _FakeGitHub(has_branch=False).start()
        try:
            monkeypatch.setattr(fblog, "_api_base", lambda: srv.base)
            dlg, host = _compose(fake_gh, tmp_path, monkeypatch)
            try:
                dlg.titleEdit.setText("带附件")
                dlg.bodyEdit.setPlainText("正文")
                dlg.yesButton.click()
                assert _pump(20.0, until=lambda: dlg.result is not None), dlg.resultLabel.text()
                assert dlg.result.ok
                body = json.loads((fake_gh[0] / "issue.json").read_text(encoding="utf-8"))["body"]
                url = dlg._worker.meta.get("attachment_url", "")
                assert url.startswith("https://raw.githubusercontent.com/killServer0/VideoCaptioner/feedback-attachments/feedback-logs/" + day + "/")
                assert url in body and "当天日志附件（zip，含 diagnostics.txt）" in body
                assert "gzip+base64" not in body  # 上传成功就不内嵌
                # 上传的 zip 就是当天日志 + 诊断
                assert len(srv.blobs) == 1
                zf = zipfile.ZipFile(io.BytesIO(list(srv.blobs.values())[0]))
                assert zf.namelist() == [f"log-{day}.txt", "diagnostics.txt"]
                lt = zf.read(f"log-{day}.txt").decode("utf-8")
                assert "RuntimeError: 音频转换失败" in lt and "昨天的内容不应出现" not in lt and "sk-1234567890" not in lt
                assert "GPU:" in zf.read("diagnostics.txt").decode("utf-8")
                assert "heads/feedback-attachments" in srv.refs
            finally:
                _dispose(dlg, host)
        finally:
            srv.stop()

    def test_upload_failure_falls_back_to_inline_without_blocking_issue(self, fake_gh, tmp_path, monkeypatch, log_env):
        from videocaptioner.core import feedback_log as fblog

        day = fblog.local_today()
        _make_log(log_env, day)
        _login(fake_gh, "TestOcto")

        def boom(*a, **k):
            raise fblog.AttachmentUploadError("POST git/blobs → HTTP 500: server down")

        monkeypatch.setattr(fblog, "upload_attachment", boom)
        dlg, host = _compose(fake_gh, tmp_path, monkeypatch)
        try:
            dlg.titleEdit.setText("上传挂了也要能发")
            dlg.bodyEdit.setPlainText("正文")
            dlg.yesButton.click()
            assert _pump(20.0, until=lambda: dlg.result is not None), dlg.resultLabel.text()
            assert dlg.result.ok
            body = json.loads((fake_gh[0] / "issue.json").read_text(encoding="utf-8"))["body"]
            assert "gzip+base64" in body and "HTTP 500" not in body.split("### 附带的日志与诊断信息")[0]
            assert dlg._worker.meta.get("upload_error", "").startswith("POST git/blobs")
            assert dlg._worker.meta.get("inline_gz_chars", 0) > 0
        finally:
            _dispose(dlg, host)

    def test_unchecked_sends_no_log_and_is_not_remembered(self, fake_gh, tmp_path, monkeypatch, log_env):
        from videocaptioner.core import feedback_log as fblog

        day = fblog.local_today()
        _make_log(log_env, day)
        # 第一次：取消勾选 → 正文里没有任何日志/诊断
        dlg, host = _compose(fake_gh, tmp_path, monkeypatch)
        try:
            assert dlg.logCheckBox.isChecked() is True
            dlg.logCheckBox.setChecked(False)
            dlg.titleEdit.setText("不附日志")
            dlg.bodyEdit.setPlainText("这次手动取消了附上日志")
            dlg.yesButton.click()
            assert _pump(20.0, until=lambda: dlg.result is not None), dlg.resultLabel.text()
            assert dlg.result.ok and dlg._attach_log is False and dlg._worker.meta == {}
            body = json.loads((fake_gh[0] / "issue.json").read_text(encoding="utf-8"))["body"]
            assert body.startswith("这次手动取消了附上日志\n\n---\n版本：")
            assert "附带的日志与诊断信息" not in body and "gzip+base64" not in body and "Traceback" not in body
        finally:
            _dispose(dlg, host)
        # 状态文件里没有任何与勾选相关的东西
        st_file = tmp_path / "appdata" / "feedback" / "state.json"
        if st_file.exists():
            assert set(json.loads(st_file.read_text(encoding="utf-8")).keys()) <= {"mode", "login"}
        # 第二次重新打开：仍然是默认勾选
        dlg2, host2 = _compose(fake_gh, tmp_path, monkeypatch)
        try:
            assert dlg2.logCheckBox.isChecked() is True
        finally:
            _dispose(dlg2, host2)

    def test_no_log_available_today_still_submits_with_explanation(self, fake_gh, tmp_path, monkeypatch, log_env):
        # 日志里只有昨天：今天为空 → 仍能提交，正文说明今天没有日志，不发附件
        _write_log(log_env, "2026-12-27 10:00:00.000 - old - INFO - 昨天\n")
        dlg, host = _compose(fake_gh, tmp_path, monkeypatch)
        try:
            dlg.titleEdit.setText("今天没日志")
            dlg.bodyEdit.setPlainText("正文")
            dlg.yesButton.click()
            assert _pump(20.0, until=lambda: dlg.result is not None), dlg.resultLabel.text()
            assert dlg.result.ok
            body = json.loads((fake_gh[0] / "issue.json").read_text(encoding="utf-8"))["body"]
            assert "今天还没有日志记录" in body or "未找到可附带的日志" in body
            assert "gzip+base64" not in body and "昨天" not in body.split("### 附带的日志与诊断信息")[1]
            assert dlg._worker.meta.get("day_records") == 0 and not dlg._worker.meta.get("zip_bytes")
        finally:
            _dispose(dlg, host)

    def test_failed_submit_reenables_checkbox_and_keeps_choice(self, fake_gh, tmp_path, monkeypatch, log_env):
        from videocaptioner.core import feedback_log as fblog

        _make_log(log_env, fblog.local_today())
        monkeypatch.setenv("FAKE_GH_ISSUE_FAIL", "net")
        dlg, host = _compose(fake_gh, tmp_path, monkeypatch)
        try:
            assert dlg.logCheckBox.isEnabled()
            dlg.titleEdit.setText("会失败")
            dlg.bodyEdit.setPlainText("正文")
            dlg.yesButton.click()
            assert _pump(20.0, until=lambda: dlg.result is not None)
            assert not dlg.result.ok and "网络" in dlg.result.message
            assert dlg.logCheckBox.isEnabled() and dlg.logCheckBox.isChecked() is True  # 失败后仍可改，状态保留
            assert dlg.titleEdit.isEnabled() and dlg.bodyEdit.isEnabled()
        finally:
            _dispose(dlg, host)


# ============================================================================ ⑥ 长度上限 / 诊断脱敏
class TestInlineLimitAndDiagMasking:
    def test_truncate_for_inline_keeps_head_tail_under_budget(self):
        from videocaptioner.core import feedback_log as fblog

        text = "\n".join(f"2026-12-28 09:00:{i % 60:02d}.000 - m - INFO - line {i} " + "x" * 80 for i in range(200))
        out = fblog.truncate_for_inline(text, 2000)
        assert len(out) <= 2000 and "日志过长，已省略中间" in out
        assert out.startswith("2026-12-28 09:00:00.000 - m - INFO - line 0")
        assert "line 199" in out
        assert fblog.truncate_for_inline(text, 0) == ""
        assert fblog.truncate_for_inline("short", 100) == "short"
        assert fblog.truncate_for_inline(text, 10) == ""

    def test_huge_inline_fallback_downgrades_to_text_under_github_limit(self, fake_gh, tmp_path, monkeypatch, log_env):
        import random

        from videocaptioner.core import feedback_log as fblog

        day = fblog.local_today()
        rng = random.Random(31415926)
        lines = [
            f"{day} 09:{(i // 6000) % 60:02d}:{(i // 100) % 60:02d}.{i % 1000:03d} - batch_process_thread - INFO - 处理明细 {rng.randbytes(48).hex()}"
            for i in range(1100)
        ]
        _write_log(log_env, "\n".join(lines) + "\n")
        _login(fake_gh, "TestOcto")

        def offline(*a, **k):
            raise fblog.AttachmentUploadError("离线（测试）")

        monkeypatch.setattr(fblog, "upload_attachment", offline)
        dlg, host = _compose(fake_gh, tmp_path, monkeypatch)
        try:
            dlg.titleEdit.setText("日志很长")
            dlg.bodyEdit.setPlainText("正文")
            dlg.yesButton.click()
            assert _pump(30.0, until=lambda: dlg.result is not None), dlg.resultLabel.text()
            assert dlg.result.ok
            body = json.loads((fake_gh[0] / "issue.json").read_text(encoding="utf-8"))["body"]
            assert len(body) <= fblog.GITHUB_BODY_LIMIT, f"正文 {len(body)} 超过 GitHub 上限保护值"
            assert "gzip+base64" not in body
            assert "日志过长，已省略中间" in body
            assert "<summary>当天的日志（点击展开，已脱敏）</summary>" in body
            assert "处理明细" in body
            assert dlg._worker.meta.get("inline_text") is True and dlg._worker.meta.get("truncated") is True
            # 诊断区仍然完整
            assert "<summary>诊断信息（点击展开）</summary>" in body
        finally:
            _dispose(dlg, host)

    def test_diagnostics_mask_username_in_tool_paths(self, tmp_path, monkeypatch):
        import videocaptioner.config as vc
        from videocaptioner.core import feedback_log as fblog
        from videocaptioner.core.media_pipeline import tool_finder as tf

        monkeypatch.setattr(vc, "APPDATA_PATH", tmp_path / "appdata")
        monkeypatch.setattr(vc, "LOG_PATH", tmp_path / "logs")
        monkeypatch.setattr(tf, "find_ffmpeg", lambda: "C:\\Users\\Alice\\tools\\ffmpeg.exe")
        monkeypatch.setattr(tf, "find_ffprobe", lambda: None)
        monkeypatch.setattr(tf, "find_7z", lambda: "D:\\!XZ\\secretdir\\7z.exe")
        monkeypatch.setattr(fblog, "tool_version", lambda label, p: "6.1")
        items = dict(fblog.collect_diagnostics(app_version="1.4.2-r31", include_gpu=False, include_disk=False))
        tools = items["外部工具"]
        assert "Alice" not in tools and "C:\\Users\\<user>\\tools\\ffmpeg.exe" in tools
        assert "!XZ" not in tools and "D:\\<path>\\7z.exe" in tools
        assert "ffprobe=未找到" in tools
        assert all("Alice" not in str(v) for v in items.values())
