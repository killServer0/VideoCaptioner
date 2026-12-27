"""r25：网盘流水线核心逻辑回归（纯 Python，无 Qt）。

覆盖：
* link_parse：百度/夸克链接、?pwd= 与「提取码:」口令、多条、去重、原始 /s/ 链接里的 ?pwd
* secrets：DPAPI 往返（Windows）与回退；损坏文件容错
* tool_finder：ffmpeg/ffprobe/7z 定位与环境变量覆盖
* archive（真实 7-Zip，本机 D:\\7-Zip\\7z.exe；无则 skip）：魔数识别、假后缀改名解压、
  加密 zip / 头部加密 7z、口令错误/取消、嵌套递归、分卷后续分卷识别
* netdisk：DownloadChain 降级链、各 Downloader 命令构造、缺工具报 TOOL_MISSING、
  夸克第三方客户端（假 http 走完 token→detail→mkdir→save→task→sort→download）、缺 Cookie 报 AUTH
* media：真 ffmpeg 软件编码 libsvtav1 + ASS 烧录产出 av1 MKV；本机 3060 无 nvenc → 回退；
  源已是 AV1 → 跳过；取消；build_av1_command 参数（无 ffmpeg 8.1 不认的 -profile:v main）
* subtitle_runner：假 ASR → SRT/ASS 落盘（不触网）
* pipeline + task_runner：假下载器投放「假后缀 zip」→ 改名→解压→找视频→假字幕→假编码；
  下载并发 ≤2、编码并发 =1；解压码弹窗往返；取消
"""

from __future__ import annotations

import os
import shutil
import subprocess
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


# ============================================================================ link_parse
class TestLinkParse:
    def test_baidu_and_quark_single(self):
        from videocaptioner.core.media_pipeline.link_parse import parse_links

        links = parse_links("https://pan.baidu.com/s/1AbCdEf123?pwd=ab12")
        assert len(links) == 1
        ln = links[0]
        assert ln.netdisk.value == "baidu" and ln.share_id == "1AbCdEf123" and ln.pwd == "ab12"
        assert ln.canonical_url() == "https://pan.baidu.com/s/1AbCdEf123?pwd=ab12"

        q = parse_links("pan.quark.cn/s/abc123DEF")[0]
        assert q.netdisk.value == "quark" and q.share_id == "abc123DEF" and q.pwd == ""
        assert q.canonical_url() == "https://pan.quark.cn/s/abc123DEF"
        # 只有 ?pwd= 查询、后面没写「提取码」文字
        assert parse_links("https://pan.quark.cn/s/abc123DEF?pwd=zx98")[0].pwd == "zx98"
        assert parse_links("https://pan.baidu.com/s/1abc?pwd=q1w2")[0].pwd == "q1w2"

    def test_share_text_with_code_words(self):
        from videocaptioner.core.media_pipeline.link_parse import parse_links

        text = (
            "通过网盘分享的文件：合集\n"
            "链接: https://pan.baidu.com/s/1XyZ_123 提取码: 9k8m 复制这段内容后打开百度网盘\n"
            "夸克资源 https://pan.quark.cn/s/ff0011aa?pwd=Ab12\n"
            "另一条 pan.baidu.com/s/1Second2 密码：zz99"
        )
        ls = parse_links(text)
        assert [(lnk.netdisk.value, lnk.share_id, lnk.pwd) for lnk in ls] == [
            ("baidu", "1XyZ_123", "9k8m"),
            ("quark", "ff0011aa", "Ab12"),
            ("baidu", "1Second2", "zz99"),
        ]

    def test_multiple_dedupe_and_merge_pwd(self):
        from videocaptioner.core.media_pipeline.link_parse import parse_links

        text = (
            "https://pan.quark.cn/s/same123\n"
            "https://pan.quark.cn/s/same123?pwd=q1w2\n"
            "https://pan.baidu.com/s/1dupAAA 提取码: aaaa\n"
            "https://pan.baidu.com/s/1dupAAA"
        )
        ls = parse_links(text)
        assert len(ls) == 2
        assert ls[0].pwd == "q1w2"
        assert ls[1].pwd == "aaaa"

    def test_no_links_and_unsupported(self):
        from videocaptioner.core.media_pipeline.link_parse import (
            first_unsupported_hint,
            parse_links,
        )

        assert parse_links("") == []
        assert parse_links("随便一段没有链接的文字") == []
        assert first_unsupported_hint("看这个 https://example.com/video/1") is not None
        assert first_unsupported_hint("https://pan.baidu.com/s/1Abc") is None


# ============================================================================ secrets
class TestSecrets:
    def test_dpapi_roundtrip_and_not_plaintext(self, tmp_path, monkeypatch):
        import videocaptioner.config as vc_config
        from videocaptioner.core.media_pipeline import secrets as S

        monkeypatch.setattr(vc_config, "APPDATA_PATH", tmp_path / "appdata")
        assert S.get_secret("quark_cookie") is None
        strong = S.set_secret("quark_cookie", "a=1; __puus=xyz; kps=abc")
        assert strong == (os.name == "nt")
        assert S.get_secret("quark_cookie") == "a=1; __puus=xyz; kps=abc"
        assert S.has_secret("quark_cookie")
        raw = S.secrets_path().read_text(encoding="utf-8")
        assert "puus=xyz" not in raw  # 不明文
        S.delete_secret("quark_cookie")
        assert S.get_secret("quark_cookie") is None

    def test_corrupt_file_tolerated(self, tmp_path, monkeypatch):
        import videocaptioner.config as vc_config
        from videocaptioner.core.media_pipeline import secrets as S

        monkeypatch.setattr(vc_config, "APPDATA_PATH", tmp_path / "appdata")
        p = S.secrets_path()
        p.parent.mkdir(parents=True)
        p.write_text("{bad json", encoding="utf-8")
        assert S.get_secret("quark_cookie") is None
        S.set_secret("quark_cookie", "ok")
        assert S.get_secret("quark_cookie") == "ok"


# ============================================================================ tools
class TestTools:
    def test_ffmpeg_found(self):
        from videocaptioner.core.media_pipeline.tool_finder import find_ffmpeg, find_ffprobe

        assert find_ffmpeg()
        assert find_ffprobe()

    def test_env_override(self, tmp_path, monkeypatch):
        from videocaptioner.core.media_pipeline.tool_finder import find_7z

        fake = tmp_path / "my7z.exe"
        fake.write_bytes(b"x")
        monkeypatch.setenv("VIDEOCAPTIONER_7Z_PATH", str(fake))
        monkeypatch.setattr("shutil.which", lambda name: None)
        assert find_7z() == str(fake)

    def test_env_override_wins_over_path(self, tmp_path, monkeypatch):
        """用户用环境变量指定了工具路径时，必须优先于 PATH 里的同名工具（否则设置被静默忽略）。"""
        from videocaptioner.core.media_pipeline import tool_finder as T

        env_ff = tmp_path / "env_ffmpeg.exe"
        env_7z = tmp_path / "env_7z.exe"
        env_bdpan = tmp_path / "env_bdpan.exe"
        for p in (env_ff, env_7z, env_bdpan):
            p.write_bytes(b"x")
        monkeypatch.setattr("shutil.which", lambda name: r"C:\somewhere\on\PATH\tool.exe")
        monkeypatch.setattr(T, "_windows_candidates", lambda name: [])
        monkeypatch.setenv("VIDEOCAPTIONER_FFMPEG_PATH", str(env_ff))
        monkeypatch.setenv("VIDEOCAPTIONER_7Z_PATH", str(env_7z))
        monkeypatch.setenv("VIDEOCAPTIONER_BDPAN_PATH", str(env_bdpan))
        assert T.find_ffmpeg() == str(env_ff)
        assert T.find_7z() == str(env_7z)
        assert T.find_bdpan() == str(env_bdpan)
        # 环境变量指向不存在的文件 → 退回 PATH，不会让工具“消失”
        monkeypatch.setenv("VIDEOCAPTIONER_7Z_PATH", str(tmp_path / "nope.exe"))
        assert T.find_7z() == r"C:\somewhere\on\PATH\tool.exe"

    def test_find_ffprobe_prefers_sibling_of_ffmpeg(self, tmp_path, monkeypatch):
        from videocaptioner.core.media_pipeline import tool_finder as T

        d = tmp_path / "ff"
        d.mkdir()
        for n in ("ffmpeg.exe", "ffprobe.exe"):
            (d / n).write_bytes(b"x")
        monkeypatch.setenv("VIDEOCAPTIONER_FFMPEG_PATH", str(d / "ffmpeg.exe"))
        assert T.find_ffprobe() == str(d / "ffprobe.exe")

    def test_missing_tool_returns_none(self, tmp_path, monkeypatch):
        from videocaptioner.core.media_pipeline import tool_finder as T

        monkeypatch.setattr("shutil.which", lambda name: None)
        monkeypatch.setattr(T, "_windows_candidates", lambda name: [])
        monkeypatch.delenv("VIDEOCAPTIONER_7Z_PATH", raising=False)
        monkeypatch.delenv("VIDEOCAPTIONER_BDPAN_PATH", raising=False)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        assert T.find_7z() is None
        assert T.find_bdpan() is None


# ============================================================================ archive
def _have_7z() -> bool:
    from videocaptioner.core.media_pipeline.tool_finder import find_7z

    return bool(find_7z())


needs_7z = pytest.mark.skipif(not _have_7z(), reason="需要本机 7-Zip（D:\\7-Zip\\7z.exe）")


def _make_zip(path: Path, entries: dict[str, bytes]):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)


@needs_7z
class TestArchive:
    def test_detect_format_magic(self, tmp_path):
        from videocaptioner.core.media_pipeline import archive as A
        from videocaptioner.core.media_pipeline.tool_finder import find_7z

        z = tmp_path / "a.bin"
        _make_zip(z, {"x.txt": b"hi"})
        assert A.detect_format(z) is A.ArchiveFormat.ZIP
        seven = tmp_path / "b.dat"
        src = tmp_path / "hello.txt"
        src.write_text("hello", encoding="utf-8")
        subprocess.run([find_7z(), "a", "-t7z", str(seven), str(src)], capture_output=True, check=True)
        assert A.detect_format(seven) is A.ArchiveFormat.SEVENZ
        rar = tmp_path / "c.rar"
        rar.write_bytes(b"Rar!\x1a\x07\x01\x00" + b"\x00" * 32)
        assert A.detect_format(rar) is A.ArchiveFormat.RAR
        mp4 = tmp_path / "d.mp4"
        mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        assert A.detect_format(mp4) is None

    def test_fake_suffix_renamed_and_extracted(self, tmp_path):
        from videocaptioner.core.media_pipeline import archive as A

        real = tmp_path / "pack.zip"
        _make_zip(real, {"inside/video.mp4": b"fake mp4 data"})
        fake = tmp_path / "looks_like.mp4"
        real.rename(fake)
        info = A.extract_recursive([fake], tmp_path / "out", lambda p, h: None)
        assert Path(info.renamed_to).suffix == ".zip"
        assert Path(info.renamed_from).name == "looks_like.mp4"
        assert any(p.endswith("video.mp4") for p in info.extracted_files)
        assert info.archives_seen == 1

    def test_encrypted_zip_needs_password(self, tmp_path):
        from videocaptioner.core.media_pipeline import archive as A
        from videocaptioner.core.media_pipeline.tool_finder import find_7z

        src = tmp_path / "secret.txt"
        src.write_text("top secret", encoding="utf-8")
        z = tmp_path / "enc.zip"
        subprocess.run([find_7z(), "a", "-tzip", "-psecret99", str(z), str(src)], capture_output=True, check=True)
        pr = A.probe(z)
        assert pr.encrypted and not pr.header_encrypted
        with pytest.raises(A.ArchiveError):
            A.extract_recursive([z], tmp_path / "o1", lambda p, h: "wrongpwd")
        with pytest.raises(A.ArchiveError) as ei:
            A.extract_recursive([z], tmp_path / "o2", lambda p, h: None)
        assert "未提供解压码" in ei.value.message
        info = A.extract_recursive([z], tmp_path / "o3", lambda p, h: "secret99")
        assert any(Path(p).name == "secret.txt" for p in info.extracted_files)

    def test_encrypted_7z_header_encrypted(self, tmp_path):
        from videocaptioner.core.media_pipeline import archive as A
        from videocaptioner.core.media_pipeline.tool_finder import find_7z

        src = tmp_path / "secret.txt"
        src.write_text("top secret", encoding="utf-8")
        z = tmp_path / "enc.7z"
        subprocess.run([find_7z(), "a", "-t7z", "-psecret99", "-mhe=on", str(z), str(src)], capture_output=True, check=True)
        pr = A.probe(z)
        assert pr.encrypted and pr.header_encrypted
        info = A.extract_recursive([z], tmp_path / "oK", lambda p, h: "secret99")
        assert any(Path(p).name == "secret.txt" for p in info.extracted_files)

    def test_nested_archive_recursion(self, tmp_path):
        from videocaptioner.core.media_pipeline import archive as A

        inner = tmp_path / "inner.zip"
        _make_zip(inner, {"deep.txt": b"deep data"})
        outer = tmp_path / "outer.zip"
        with zipfile.ZipFile(outer, "w") as z:
            z.write(inner, "folder/inner.zip")
        info = A.extract_recursive([outer], tmp_path / "out", lambda p, h: None)
        assert info.archives_seen == 2 and info.layers == 2
        assert any(Path(p).name == "deep.txt" for p in info.extracted_files)

    def test_volume_parts_detection(self):
        from videocaptioner.core.media_pipeline.archive import is_volume_part

        assert not is_volume_part(Path("a.7z.001"))
        assert is_volume_part(Path("a.7z.002"))
        assert is_volume_part(Path("a.zip.003"))
        assert not is_volume_part(Path("movie.mp4"))


# ============================================================================ netdisk
class TestDownloadChain:
    def test_falls_back_to_next_downloader(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import ErrorKind, PipelineError
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain, Downloader

        calls = []

        class First(Downloader):
            name = "first"

            def download(self, link, dest_dir, password=None, progress=None, cancel=lambda: False):
                calls.append("first")
                raise PipelineError("bdpan 未安装", ErrorKind.TOOL_MISSING)

        class Second(Downloader):
            name = "second"

            def download(self, link, dest_dir, password=None, progress=None, cancel=lambda: False):
                calls.append("second")
                (dest_dir / "file.zip").write_bytes(b"PK\x03\x04data")
                return [dest_dir / "file.zip"]

        link = parse_links("https://pan.baidu.com/s/1abc")[0]
        files, attempts = DownloadChain([First(), Second()]).run(link, tmp_path)
        assert calls == ["first", "second"]
        assert [a.ok for a in attempts] == [False, True]
        assert files[0].name == "file.zip"

    def test_all_fail_raises_summary(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import PipelineError
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain, Downloader

        class Bad(Downloader):
            def __init__(self, name):
                self.name = name

            def download(self, *a, **k):
                raise PipelineError(f"{self.name}坏了")

        link = parse_links("https://pan.quark.cn/s/q1")[0]
        with pytest.raises(PipelineError) as ei:
            DownloadChain([Bad("甲"), Bad("乙")]).run(link, tmp_path)
        assert "甲坏了" in ei.value.message and "乙坏了" in ei.value.message

    def test_bdpan_command_shape(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.netdisk import BDPanCLIDownloader

        dl = BDPanCLIDownloader(exe="bdpan.exe")
        link = parse_links("https://pan.baidu.com/s/1AbC?pwd=ab12")[0]
        cmd = dl.build_command(link, tmp_path, None)
        assert cmd[:3] == ["bdpan.exe", "download", "https://pan.baidu.com/s/1AbC?pwd=ab12"]
        assert "--json" in cmd
        ln2 = parse_links("https://pan.baidu.com/s/1NoPwd")[0]
        cmd2 = dl.build_command(ln2, tmp_path, "zz99")
        assert cmd2[-2:] == ["-p", "zz99"]

    def test_baidupcs_commands_shape(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.netdisk import BaiduPCSGoDownloader

        dl = BaiduPCSGoDownloader(exe="BaiduPCS-Go.exe")
        link = parse_links("https://pan.baidu.com/s/1AbC 提取码: ab12")[0]
        cmds = dl.build_commands(link, tmp_path, None)
        assert cmds[0][1:4] == ["config", "set", "-savedir"] and cmds[0][4] == str(tmp_path)
        assert cmds[1][1:4] == ["transfer", "https://pan.baidu.com/s/1AbC?pwd=ab12", "ab12"]
        assert "--download" in cmds[1]

    def test_missing_tools_raise_tool_missing(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import ErrorKind, PipelineError
        from videocaptioner.core.media_pipeline.netdisk import (
            BaiduPCSGoDownloader,
            BDPanCLIDownloader,
        )

        for dl_cls in (BDPanCLIDownloader, BaiduPCSGoDownloader):
            dl = dl_cls(exe="")
            link = parse_links("https://pan.baidu.com/s/1abc")[0]
            with pytest.raises(PipelineError) as ei:
                dl.download(link, tmp_path)
            assert ei.value.kind is ErrorKind.TOOL_MISSING

    def test_classify_failures(self):
        from videocaptioner.core.media_pipeline.models import ErrorKind
        from videocaptioner.core.media_pipeline.netdisk import _classify_bdpan_failure

        assert _classify_bdpan_failure("未登录，请先 login") is ErrorKind.AUTH
        assert _classify_bdpan_failure("分享已失效") is ErrorKind.UNAVAILABLE
        assert _classify_bdpan_failure("访问受限，请稍后再试") is ErrorKind.RATE_LIMITED
        assert _classify_bdpan_failure("some weird error") is ErrorKind.FAILED

    def test_classify_real_bdpan_390_json_output(self):
        """真实 bdpan 3.9.0 未授权输出（2026-12-27 实测，退出码 1）：stdout 为 JSON。"""
        from videocaptioner.core.media_pipeline.models import ErrorKind
        from videocaptioner.core.media_pipeline.netdisk import (
            BDPanCLIDownloader,
            _classify_bdpan_failure,
            _summarize_bdpan_failure,
        )

        confirm = (
            '{\n  "code": 2,\n  "data": {\n    "status": "confirmation_required",\n    "message": "授权前请先确认安全须知：'
            '仅在可信环境授权，以免网盘数据被窃取；使用完可注销。\\n是否确认继续百度网盘授权？\\n直接使用 CLI 时，请在明确同意后添加 --auth-confirmed。"\n  },\n'
            '  "error": "授权前请先确认安全须知：仅在可信环境授权，以免网盘数据被窃取；使用完可注销。\\n是否确认继续百度网盘授权？\\n直接使用 CLI 时，请在明确同意后添加 --auth-confirmed。"\n}\n'
        )
        assert _classify_bdpan_failure(confirm) is ErrorKind.AUTH
        summary = _summarize_bdpan_failure(confirm)
        assert "授权" in summary and len(summary) < 60
        auth_req = '{"code":2,"data":{"status":"authorization_required","message":"当前任务尚未执行。请打开以下链接完成百度网盘授权。"},"error":"当前任务尚未执行。"}'
        assert _classify_bdpan_failure(auth_req) is ErrorKind.AUTH
        unavailable = '{"code":5,"data":{"status":"unavailable","message":"分享已失效"},"error":"分享已失效"}'
        assert _classify_bdpan_failure(unavailable) is ErrorKind.UNAVAILABLE
        # 命令行里带上 --no-check-update，避免版本提示干扰 JSON
        cmd = BDPanCLIDownloader(exe="bdpan.exe").build_command(__import__("videocaptioner.core.media_pipeline.link_parse", fromlist=["parse_links"]).parse_links("https://pan.baidu.com/s/1x")[0], Path("."), None)
        assert "--no-check-update" in cmd

    def test_real_baidupcs_who_output_detected_not_logged_in(self, tmp_path, monkeypatch):
        """真实 BaiduPCS-Go v4.0.2 未登录 ``who`` 输出：'当前帐号 uid: 0, 用户名: , 性别: …'。"""
        from videocaptioner.core.media_pipeline.models import ErrorKind, PipelineError
        from videocaptioner.core.media_pipeline.netdisk import BaiduPCSGoDownloader

        dl = BaiduPCSGoDownloader(exe="BaiduPCS-Go.exe")
        seen = []

        def fake_run(cmd, cancel=lambda: False, timeout=None):
            seen.append(cmd)
            import subprocess

            out = "当前帐号 uid: 0, 用户名: , 性别: , 年龄: 0.0\n" if cmd[1] == "who" else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")

        monkeypatch.setattr("videocaptioner.core.media_pipeline.netdisk.run_cmd_with_cancel", fake_run)
        link = __import__("videocaptioner.core.media_pipeline.link_parse", fromlist=["parse_links"]).parse_links("https://pan.baidu.com/s/1abc")[0]
        with pytest.raises(PipelineError) as ei:
            dl.download(link, tmp_path)
        assert ei.value.kind is ErrorKind.AUTH
        assert [c[1] for c in seen] == ["who"]  # 未登录不再去调 transfer

    def test_real_baidupcs_transfer_error_codes(self):
        from videocaptioner.core.media_pipeline.netdisk import _pcs_not_logged_in

        assert _pcs_not_logged_in("分享链接转存到网盘失败: 未知错误, 错误码-12")
        assert _pcs_not_logged_in("获取目录下的文件列表: 遇到错误, 远端服务器返回错误, 代码: -6, 消息: 请重新登录")
        assert not _pcs_not_logged_in("转存成功")

    def test_real_quark_404_shape_is_unavailable(self):
        """真实夸克 token 接口对不存在的分享返回：HTTP 404 {"status":404,"code":41006,"message":"分享不存在"}。"""
        from videocaptioner.core.media_pipeline.models import ErrorKind, PipelineError
        from videocaptioner.core.media_pipeline.netdisk import QuarkClient

        class _R:
            status_code = 404

            def json(self):
                return {"status": 404, "code": 41006, "message": "分享不存在", "req_id": "x"}

        class _Http:
            def request(self, *a, **k):
                return _R()

        client = QuarkClient(cookie="", http=_Http())
        with pytest.raises(PipelineError) as ei:
            client.get_stoken("ffffffffffffffffffffffffffff", "")
        assert ei.value.kind is ErrorKind.UNAVAILABLE and "分享不存在" in ei.value.message

    def test_baidu_gui_fallback_opens_link(self):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import ErrorKind, PipelineError
        from videocaptioner.core.media_pipeline.netdisk import BaiduGUIFallback

        dl = BaiduGUIFallback()
        opened = []
        dl.open_link = lambda link: opened.append(link.canonical_url())
        with pytest.raises(PipelineError) as ei:
            dl.download(parse_links("https://pan.baidu.com/s/1abc")[0], Path("."))
        assert opened and ei.value.kind is ErrorKind.UNAVAILABLE


# ============================================================================ quark client (fake http)
class _FakeCookies:
    def __init__(self, d):
        self._d = d

    def get_dict(self):
        return dict(self._d)


class _FakeResp:
    def __init__(self, payload, status=200, cookies=None):
        self._payload = payload
        self.status_code = status
        self.cookies = _FakeCookies(cookies or {})

    def json(self):
        return self._payload


class _FakeQuarkHttp:
    """模拟夸克私有接口：token/detail/file(mkdir)/save/task/sort/download。"""

    def __init__(self, share_files=None, save_code=0):
        self.calls = []
        self.save_code = save_code
        self.share_files = share_files if share_files is not None else [
            {"fid": "fid-src-1", "share_fid_token": "tok-1", "file_name": "pack.zip", "dir": False}
        ]

    def request(self, method, url, headers=None, params=None, json=None, timeout=30):
        tail = url.rsplit("/", 1)[-1]
        self.calls.append((method, tail))
        if tail == "token":
            return _FakeResp({"code": 0, "data": {"stoken": "STOKEN"}})
        if tail == "detail":
            return _FakeResp({"code": 0, "data": {"list": self.share_files}, "metadata": {"_total": len(self.share_files)}})
        if tail == "file":
            assert json and json.get("dir_path", "").startswith("/VideoCaptioner_tmp_")
            return _FakeResp({"code": 0, "data": {"fid": "new-dir-fid"}})
        if tail == "save":
            assert json["stoken"] == "STOKEN" and json["fid_list"] == ["fid-src-1"]
            return _FakeResp({"code": self.save_code, "data": {"task_id": "T1"}, "message": "bad" if self.save_code else ""})
        if tail == "task":
            return _FakeResp({"status": 200, "code": 0, "data": {"status": 2}})
        if tail == "sort":
            return _FakeResp({"code": 0, "data": {"list": [{"fid": "saved-1", "file_name": "pack.zip", "dir": False}]}, "metadata": {"_total": 1}})
        if tail == "download":
            return _FakeResp({"code": 0, "data": {"data": [{"download_url": "https://dl.example/pack.zip", "file_name": "pack.zip"}]}}, cookies={"__puus": "x"})
        raise AssertionError(f"unexpected url {url}")


class TestQuark:
    def test_requires_cookie_when_absent(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import ErrorKind, PipelineError
        from videocaptioner.core.media_pipeline.netdisk import QuarkThirdPartyDownloader

        dl = QuarkThirdPartyDownloader(cookie="")
        with pytest.raises(PipelineError) as ei:
            dl.download(parse_links("https://pan.quark.cn/s/abc123")[0], tmp_path)
        assert ei.value.kind is ErrorKind.AUTH and "Cookie" in ei.value.message

    def test_full_flow_with_fake_http(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.netdisk import QuarkThirdPartyDownloader

        http = _FakeQuarkHttp()
        dl = QuarkThirdPartyDownloader(cookie="__puus=x; kps=y", http=http)
        fetched = []

        def fake_fetch(url, target, progress=None, cancel=lambda: False):
            fetched.append(url)
            target.write_bytes(b"PK\x03\x04zipdata")
            return target

        dl._fetch_file = fake_fetch
        files = dl.download(parse_links("https://pan.quark.cn/s/abc123")[0], tmp_path)
        assert files and files[0].name == "pack.zip"
        assert fetched == ["https://dl.example/pack.zip"]
        tails = [t for _, t in http.calls]
        assert tails[:6] == ["token", "detail", "file", "save", "task", "sort"]
        assert "download" in tails

    def test_share_with_only_dirs_reports_unavailable(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import ErrorKind, PipelineError
        from videocaptioner.core.media_pipeline.netdisk import QuarkThirdPartyDownloader

        http = _FakeQuarkHttp(share_files=[{"fid": "d1", "share_fid_token": "t", "file_name": "folder", "dir": True}])
        dl = QuarkThirdPartyDownloader(cookie="c=1", http=http)
        with pytest.raises(PipelineError) as ei:
            dl.download(parse_links("https://pan.quark.cn/s/abc123")[0], tmp_path)
        assert ei.value.kind is ErrorKind.UNAVAILABLE

    def test_save_failure_code_reported(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import PipelineError
        from videocaptioner.core.media_pipeline.netdisk import QuarkThirdPartyDownloader

        dl = QuarkThirdPartyDownloader(cookie="c=1", http=_FakeQuarkHttp(save_code=41017))
        with pytest.raises(PipelineError) as ei:
            dl.download(parse_links("https://pan.quark.cn/s/abc123")[0], tmp_path)
        assert "41017" in ei.value.message or "bad" in ei.value.message


# ============================================================================ media (real ffmpeg)
def _ffmpeg_exe() -> str:
    from videocaptioner.core.media_pipeline.tool_finder import find_ffmpeg

    exe = find_ffmpeg()
    if not exe:
        pytest.skip("需要 ffmpeg")
    return exe


def _have_ffmpeg() -> bool:
    from videocaptioner.core.media_pipeline.tool_finder import find_ffmpeg

    return bool(find_ffmpeg())


needs_ffmpeg = pytest.mark.skipif(not _have_ffmpeg(), reason="需要 ffmpeg")


MINI_ASS = (
    "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 240\n"
    "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
    "Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H000000FF,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0,0:00:00.00,0:00:01.50,Default,,0,0,0,,Hello 字幕测试\n"
)


def _make_sample_video(path: Path, seconds: float = 1.2, codec: str = "libx264") -> Path:
    ff = _ffmpeg_exe()
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=24:duration={seconds}",
           "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:v", codec, "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)]
    if codec == "libx264":
        cmd[cmd.index("-pix_fmt"):cmd.index("-pix_fmt")] = ["-preset", "ultrafast"]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


@needs_ffmpeg
class TestMedia:
    def test_build_av1_command_nvenc_no_invalid_profile(self, tmp_path):
        from videocaptioner.core.media_pipeline.media import build_av1_command

        cmd = build_av1_command("ffmpeg.exe", Path("in.mp4"), Path("out.mkv"), encoder="av1_nvenc", subtitle_ass=Path("a.ass"))
        s = " ".join(cmd)
        assert "av1_nvenc" in cmd and "-cq" in cmd and "36" in cmd
        assert "-profile:v" not in cmd  # ffmpeg 8.1 av1_nvenc 不认 -profile:v main
        assert "ass=" in s and "a.ass" in s
        assert cmd[cmd.index("-c:a") + 1] == "copy"

    def test_build_av1_command_svtav1(self, tmp_path):
        from videocaptioner.core.media_pipeline.media import build_av1_command

        cmd = build_av1_command("ffmpeg.exe", Path("in.mp4"), Path("out.mkv"), encoder="libsvtav1", svtav1_crf=30, svtav1_preset=8)
        assert "libsvtav1" in cmd and cmd[cmd.index("-crf") + 1] == "30" and cmd[cmd.index("-preset") + 1] == "8"

    def test_real_software_av1_with_burn_in(self, tmp_path):
        from videocaptioner.core.media_pipeline import media as M

        src = _make_sample_video(tmp_path / "clip.mp4")
        ass = tmp_path / "clip.ass"
        ass.write_text(MINI_ASS, encoding="utf-8")
        dst = tmp_path / "clip.av1.mkv"
        prog = []
        res = M.encode_to_av1(src, dst, subtitle_ass=ass, encoder_preference="libsvtav1", svtav1_preset=10, svtav1_crf=40, progress=lambda p, m: prog.append((p, m)))
        assert res.encoder == "libsvtav1" and not res.skipped
        assert dst.is_file() and dst.stat().st_size > 1000
        mf = M.probe_video(dst)
        assert mf.video_codec in ("av1", "av01") and mf.width == 320 and mf.height == 240 and mf.has_audio
        assert prog and prog[-1][0] >= 90

    def test_auto_preferred_nvenc_and_falls_back_on_unsupported_hw(self, tmp_path):
        from videocaptioner.core.media_pipeline import media as M

        # 仅在本机确实没有可用 AV1 硬件编码器时验证「回退」
        ff = _ffmpeg_exe()
        probe_cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.1", "-c:v", "av1_nvenc", "-f", "null", "-"]
        r = subprocess.run(probe_cmd, capture_output=True, text=True)
        if r.returncode == 0:
            pytest.skip("本机有可用 av1_nvenc 硬件，不适用于回退断言")
        src = _make_sample_video(tmp_path / "clip.mp4")
        dst = tmp_path / "auto.av1.mkv"
        res = M.encode_to_av1(src, dst, encoder_preference="auto", svtav1_preset=10, svtav1_crf=40)
        assert res.encoder == "libsvtav1" and dst.is_file()

    def test_source_already_av1_skipped(self, tmp_path):
        from videocaptioner.core.media_pipeline import media as M
        from videocaptioner.core.media_pipeline.models import MediaFile

        src = tmp_path / "already.mkv"
        src.write_bytes(b"x")
        res = M.encode_to_av1(src, tmp_path / "out.mkv", probe_fn=lambda p: MediaFile(path=str(p), video_codec="av1", duration=1))
        assert res.skipped and res.output_path == str(src) and not (tmp_path / "out.mkv").exists()

    def test_non_hw_failure_not_swallowed(self, tmp_path):
        from videocaptioner.core.media_pipeline import media as M
        from videocaptioner.core.media_pipeline.models import PipelineError

        src = tmp_path / "bad.mp4"
        src.write_bytes(b"not a video")
        with pytest.raises(PipelineError) as ei:
            M.encode_to_av1(src, tmp_path / "o.mkv", encoder_preference="av1_nvenc", probe_fn=lambda p: type("M", (), {"video_codec": "h264", "duration": 1.0})())
        assert "av1_nvenc" in ei.value.message and "libsvtav1" not in ei.value.message

    def test_cancel_raises(self, tmp_path):
        from videocaptioner.core.media_pipeline import media as M
        from videocaptioner.core.media_pipeline.models import PipelineError

        src = _make_sample_video(tmp_path / "clip.mp4", seconds=3)
        ev = threading.Event()
        ev.set()
        with pytest.raises(PipelineError) as ei:
            M.encode_to_av1(src, tmp_path / "c.mkv", encoder_preference="libsvtav1", cancel=lambda: ev.is_set())
        assert ei.value.message == "已取消"
        assert not (tmp_path / "c.mkv").exists()

    def test_discover_videos_and_probe(self, tmp_path):
        from videocaptioner.core.media_pipeline import media as M

        src = _make_sample_video(tmp_path / "a.mp4")
        (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
        (tmp_path / "fake.mp4").write_bytes(b"not really a video")
        sub = tmp_path / "sub"
        sub.mkdir()
        _make_sample_video(sub / "b.mp4")
        vids = M.discover_videos(tmp_path)
        names = sorted(Path(v.path).name for v in vids)
        assert names == ["a.mp4", "b.mp4"]
        mf = M.probe_video(src)
        assert mf.video_codec == "h264" and mf.has_audio and mf.duration > 0.5

    def test_ffmpeg_filter_escape(self):
        from videocaptioner.core.media_pipeline.media import ffmpeg_filter_escape

        # 两层转义（选项层 + 滤镜图层）：filtergraph 会先吃掉一层反斜杠，只转一层时
        # 名字里带英文撇号的目录（Bob's 视频）烧录必失败（libass 找不到文件）。
        assert ffmpeg_filter_escape(r"D:\a b\字幕.ass") == "D\\\\:/a b/字幕.ass"
        assert ffmpeg_filter_escape("D:/a/Bob's 视频.ass") == r"D\\:/a/Bob\\\'s 视频.ass"
        # 滤镜图的分隔符/选项边界也要转义
        assert ffmpeg_filter_escape("C:/x/a,b;c[d].ass") == r"C\\:/x/a\,b\;c\[d\].ass"


# ============================================================================ subtitle runner
class TestSubtitleRunner:
    def test_generate_writes_srt_and_ass(self, tmp_path, monkeypatch, isolated_appdata):
        from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg
        from videocaptioner.core.media_pipeline import subtitle_runner as SR

        called = {}

        def fake_transcribe(video, progress=None, cancel=None):
            called["video"] = str(video)
            return ASRData([
                ASRDataSeg(start_time=0, end_time=1200, text="你好世界，这是测试字幕"),
                ASRDataSeg(start_time=1200, end_time=2500, text="第二句话测试一下自动换行"),
            ])

        monkeypatch.setattr(SR, "_transcribe_video", fake_transcribe)
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"x")
        outcome = SR.generate_subtitles(video, SR.SubtitleOptions(style_name="default", layout="原文在上"))
        assert Path(outcome.srt_path).is_file() and Path(outcome.ass_path).is_file()
        assert outcome.segments >= 1 and not outcome.used_llm
        srt = Path(outcome.srt_path).read_text(encoding="utf-8")
        assert "-->" in srt
        ass = Path(outcome.ass_path).read_text(encoding="utf-8")
        assert "[Script Info]" in ass and "Dialogue:" in ass


# ============================================================================ pipeline + task_runner
class _FakeDownloader:
    """可配置的假下载器：把预置文件复制进 dest_dir（可延迟模拟下载耗时）。"""

    def __init__(self, sources: list[Path], delay: float = 0.0, active: list | None = None, fail_first: bool = False):
        self.name = "fake-downloader"
        self.sources = sources
        self.delay = delay
        self.active = active
        self.fail_first = fail_first
        self.calls = 0

    def download(self, link, dest_dir, password=None, progress=None, cancel=lambda: False):
        import shutil as _sh

        from videocaptioner.core.media_pipeline.models import PipelineError

        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise PipelineError("模拟第一档失败")
        if self.active is not None:
            self.active.append(1)
        try:
            if self.delay:
                time.sleep(self.delay)
            out = []
            for s in self.sources:
                t = dest_dir / s.name
                _sh.copy(s, t)
                out.append(t)
            return out
        finally:
            if self.active is not None:
                self.active.pop()


class TestPipeline:
    def _fixture(self, tmp_path: Path, *, encrypted=False, password=None):
        """构造一个假后缀 zip（内含 clip.mp4），可选加密。"""
        src_video = _make_sample_video(tmp_path / "src_clip.mp4")
        pack = tmp_path / "pack_real.zip"
        with zipfile.ZipFile(pack, "w", zipfile.ZIP_STORED) as z:
            z.write(src_video, "inside/clip.mp4")
        if encrypted:
            from videocaptioner.core.media_pipeline.tool_finder import find_7z

            enc = tmp_path / "pack_enc.zip"
            subprocess.run([find_7z(), "a", "-tzip", f"-p{password}", str(enc), str(src_video)], capture_output=True, check=True)
            pack = enc
        fake = tmp_path / "合集资源.mp4"  # 假后缀：.mp4 实为 zip
        shutil.copy(pack, fake)
        return fake, src_video

    @needs_7z
    def test_full_pipeline_fake_suffix_to_av1(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import (
            PipelineSettings,
            SubtitleOutcome,
            VideoEncodeResult,
        )
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain
        from videocaptioner.core.media_pipeline.task_runner import PipelineRunner

        fake, _ = self._fixture(tmp_path)
        settings = PipelineSettings(download_dir=str(tmp_path / "out"), open_extract_dir=False)
        events = []

        class FailingFirst(_FakeDownloader):
            def download(self, *a, **k):
                from videocaptioner.core.media_pipeline.models import PipelineError

                raise PipelineError("第一档模拟失败")

        runner = PipelineRunner(
            settings,
            chains={"baidu": DownloadChain([FailingFirst([fake]), _FakeDownloader([fake])])},
            emit=events.append,
            subtitle_fn=lambda video, opt, progress=None, cancel=None: SubtitleOutcome(srt_path=str(video.with_suffix(".srt")), ass_path=str(video.with_suffix(".ass")), segments=3),
            encode_fn=lambda vpath, dst, **kw: (dst.write_bytes(b"av1data"), VideoEncodeResult(output_path=str(dst), encoder="av1_nvenc"))[1],
        )
        runner.add("t1", parse_links("https://pan.baidu.com/s/1AbCdEf")[0])
        runner.start()
        assert runner.join(20)
        st = runner.tasks["t1"]
        assert st.status.value == "已完成", st.error
        assert Path(st.result["videos"][0]).name == "clip.mp4"
        out = Path(st.result["outputs"][0]["output_path"])
        assert out.name == "clip.av1.mkv" and out.parent.name == "AV1" and out.is_file()
        stages = [e["stage"] for e in events if e["type"] == "task_stage"]
        assert stages == ["downloaded", "extracted", "videos", "subtitles", "encoded", "done"]
        assert any("假后缀" in e["line"] for e in events if e["type"] == "task_log")
        assert any(e["type"] == "task_done" and e["ok"] for e in events)

    @needs_7z
    def test_password_dialog_roundtrip(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import (
            PipelineSettings,
            SubtitleOutcome,
            VideoEncodeResult,
        )
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain
        from videocaptioner.core.media_pipeline.pipeline import PipelineCallbacks, run_pipeline

        fake, _ = self._fixture(tmp_path, encrypted=True, password="pw77")
        asked = []

        def ask(path, header_enc):
            asked.append((path, header_enc))
            return "pw77"

        settings = PipelineSettings(download_dir=str(tmp_path / "out"), open_extract_dir=False)
        res = run_pipeline(
            parse_links("https://pan.quark.cn/s/qq1")[0], settings, DownloadChain([_FakeDownloader([fake])]),
            PipelineCallbacks(ask_password=ask),
            subtitle_fn=lambda video, opt, progress=None, cancel=None: SubtitleOutcome(segments=1),
            encode_fn=lambda vpath, dst, **kw: VideoEncodeResult(output_path=str(dst), encoder="av1_nvenc"),
        )
        assert asked and asked[0][1] is False  # 仅数据加密（非头部加密）
        assert any(Path(v).suffix.lower() == ".mp4" for v in res.videos)

    @needs_7z
    def test_cancel_password_marks_failed(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import PipelineError, PipelineSettings
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain
        from videocaptioner.core.media_pipeline.pipeline import PipelineCallbacks, run_pipeline

        fake, _ = self._fixture(tmp_path, encrypted=True, password="pw77")
        settings = PipelineSettings(download_dir=str(tmp_path / "out"), open_extract_dir=False)
        with pytest.raises(PipelineError) as ei:
            run_pipeline(parse_links("https://pan.quark.cn/s/qq1")[0], settings, DownloadChain([_FakeDownloader([fake])]), PipelineCallbacks(ask_password=lambda p, h: None))
        assert "未提供解压码" in ei.value.message

    def test_no_video_finishes_gracefully(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import PipelineSettings
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain
        from videocaptioner.core.media_pipeline.pipeline import PipelineCallbacks, run_pipeline

        txt = tmp_path / "readme.txt"
        txt.write_text("no video here", encoding="utf-8")
        res = run_pipeline(parse_links("https://pan.baidu.com/s/1txt")[0], PipelineSettings(download_dir=str(tmp_path / "o"), open_extract_dir=False), DownloadChain([_FakeDownloader([txt])]), PipelineCallbacks())
        assert res.ok and res.videos == [] and res.message == "没有找到视频"

    def test_concurrency_limits_downloads_le_2_and_encodes_eq_1(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import (
            PipelineSettings,
            SubtitleOutcome,
            VideoEncodeResult,
        )
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain
        from videocaptioner.core.media_pipeline.task_runner import PipelineRunner

        txt = tmp_path / "data.bin"
        txt.write_bytes(b"0" * 16)
        dl_active: list = []
        dl_peak = {"n": 0}
        enc_active = {"n": 0, "peak": 0}
        lock = threading.Lock()

        class TrackedDL(_FakeDownloader):
            def download(self, link, dest_dir, password=None, progress=None, cancel=lambda: False):
                with lock:
                    dl_active.append(1)
                    dl_peak["n"] = max(dl_peak["n"], len(dl_active))
                try:
                    time.sleep(0.25)
                    t = dest_dir / f"{link.share_id}.txt"
                    t.write_text("x", encoding="utf-8")
                    return [t]
                finally:
                    with lock:
                        dl_active.pop()

        def fake_encode(vpath, dst, **kw):
            with lock:
                enc_active["n"] += 1
                enc_active["peak"] = max(enc_active["peak"], enc_active["n"])
            try:
                time.sleep(0.2)
                dst.write_bytes(b"z")
                return VideoEncodeResult(output_path=str(dst), encoder="av1_nvenc")
            finally:
                with lock:
                    enc_active["n"] -= 1

        # discover 返回一个假视频（不跑真 ffprobe）
        from videocaptioner.core.media_pipeline.models import MediaFile

        def fake_discover(root, ffprobe=None):
            return [MediaFile(path=str(p), video_codec="h264", duration=1.0) for p in root.rglob("*.txt") if p.name.startswith("video")]

        def fake_sub(video, opt, progress=None, cancel=None):
            return SubtitleOutcome(segments=1)

        # 每个下载器产出名为 video_<id>.txt 的假视频文件
        class PerTaskDL(TrackedDL):
            def download(self, link, dest_dir, password=None, progress=None, cancel=lambda: False):
                with lock:
                    dl_active.append(1)
                    dl_peak["n"] = max(dl_peak["n"], len(dl_active))
                try:
                    time.sleep(0.25)
                    t = dest_dir / f"video_{link.share_id}.txt"
                    t.write_text("y", encoding="utf-8")
                    return [t]
                finally:
                    with lock:
                        dl_active.pop()

        settings = PipelineSettings(download_dir=str(tmp_path / "out"), open_extract_dir=False, subtitle_enable=False)
        runner = PipelineRunner(settings, chains={"baidu": DownloadChain([PerTaskDL([])])}, discover_fn=fake_discover, encode_fn=fake_encode, subtitle_fn=fake_sub)
        for i in range(5):
            runner.add(f"t{i}", parse_links(f"https://pan.baidu.com/s/1share{i:03d}")[0])
        runner.start()
        assert runner.join(30)
        statuses = [t.status.value for t in runner.tasks.values()]
        assert statuses == ["已完成"] * 5, [(t.status, t.error) for t in runner.tasks.values()]
        assert dl_peak["n"] <= 2, dl_peak
        assert enc_active["peak"] == 1, enc_active
        assert len(list((tmp_path / "out").glob("*/AV1/*.av1.mkv"))) == 5

    def test_stop_cancels_running_task(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import PipelineSettings
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain
        from videocaptioner.core.media_pipeline.task_runner import PipelineRunner

        class SlowDL(_FakeDownloader):
            def download(self, link, dest_dir, password=None, progress=None, cancel=lambda: False):
                for _ in range(200):
                    if cancel():
                        from videocaptioner.core.media_pipeline.models import PipelineError

                        raise PipelineError("已取消")
                    time.sleep(0.02)
                return []

        settings = PipelineSettings(download_dir=str(tmp_path / "out"), open_extract_dir=False)
        runner = PipelineRunner(settings, chains={"baidu": DownloadChain([SlowDL([])])})
        runner.add("t1", parse_links("https://pan.baidu.com/s/1slow")[0])
        runner.start()
        time.sleep(0.15)
        runner.stop()
        assert runner.join(10)
        assert runner.tasks["t1"].status.value == "已取消"

    def test_same_link_twice_gets_distinct_dirs(self, tmp_path):
        from videocaptioner.core.media_pipeline.link_parse import parse_links
        from videocaptioner.core.media_pipeline.models import PipelineSettings
        from videocaptioner.core.media_pipeline.netdisk import DownloadChain
        from videocaptioner.core.media_pipeline.pipeline import PipelineCallbacks, run_pipeline

        txt = tmp_path / "a.txt"
        txt.write_text("x", encoding="utf-8")
        s = PipelineSettings(download_dir=str(tmp_path / "out"), open_extract_dir=False)
        link = parse_links("https://pan.baidu.com/s/1dup")[0]
        r1 = run_pipeline(link, s, DownloadChain([_FakeDownloader([txt])]), PipelineCallbacks())
        r2 = run_pipeline(link, s, DownloadChain([_FakeDownloader([txt])]), PipelineCallbacks())
        assert r1.link_dir != r2.link_dir and Path(r2.link_dir).is_dir()


@pytest.fixture
def isolated_appdata(tmp_path, monkeypatch):
    import videocaptioner.config as vc_config

    appdata = tmp_path / "appdata"
    appdata.mkdir(exist_ok=True)
    monkeypatch.setattr(vc_config, "APPDATA_PATH", appdata)
    return appdata


# ============================================================================ 已成功处理链接记录（剪贴板自动处理去重）
class TestProcessedLinks:
    def test_mark_is_processed_and_persist_on_disk(self, isolated_appdata):
        from videocaptioner.core.media_pipeline import processed_links as P
        from videocaptioner.core.media_pipeline.link_parse import parse_links

        link = parse_links("https://pan.baidu.com/s/1DoneAAA?pwd=ab12")[0]
        assert P.is_processed(link) is False
        P.mark_processed(link)
        assert P.is_processed(link) is True
        p = P.store_path()
        assert p.is_file() and p.parent.name == "media_pipeline"
        raw = p.read_text(encoding="utf-8")
        assert "baidu:1DoneAAA" in raw
        # 同一分享（同 share_id，不管带不带 pwd / 是否换域名写法）都算同一个资源
        same = parse_links("pan.baidu.com/s/1DoneAAA")[0]
        assert P.is_processed(same) is True
        other = parse_links("https://pan.quark.cn/s/1DoneAAA")[0]
        assert P.is_processed(other) is False  # 平台不同不算同一条

    def test_quark_key_and_clear(self, isolated_appdata):
        from videocaptioner.core.media_pipeline import processed_links as P
        from videocaptioner.core.media_pipeline.link_parse import parse_links

        q = parse_links("https://pan.quark.cn/s/abc123?pwd=zz99")[0]
        P.mark_processed(q)
        assert P.is_processed(q) and P.processed_count() == 1
        P.clear_processed()
        assert P.is_processed(q) is False and P.processed_count() == 0

    def test_corrupt_file_treated_as_empty(self, isolated_appdata):
        from videocaptioner.core.media_pipeline import processed_links as P
        from videocaptioner.core.media_pipeline.link_parse import parse_links

        p = P.store_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{not json", encoding="utf-8")
        link = parse_links("https://pan.baidu.com/s/1BadFile")[0]
        assert P.is_processed(link) is False
        P.mark_processed(link)  # 能覆盖写回正常文件
        assert P.is_processed(link) is True
