"""从粘贴文本中解析百度网盘 / 夸克网盘分享链接（可多条、可夹带口令文字）。

支持形态：
* ``https://pan.baidu.com/s/1AbCd...?pwd=abcd``（可选 scheme、yun.baidu.com 别名）
* ``https://pan.quark.cn/s/abcdef123456``（可带 ``?pwd=xxxx``）
* 分享口令文本：「通过网盘分享的文件：xxx 链接: https://pan.baidu.com/s/1xxx 提取码: abcd」
* 一行/多行多条混合，中间有任意说明文字
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

from .models import Netdisk

# 常见网盘客户端下载中/临时文件标记（出现即视为「还在下载/没下完」）
INCOMPLETE_DOWNLOAD_MARKERS = (".baiduyun.p.downloading", ".baiduyun.downloading", ".downloading", ".part", ".crdownload", ".td")

# 链接主体：host + /s/<id>；scheme 可选；允许尾部 ?query 一并捕获（用来取 pwd=xxxx）
_BAIDU_RE = re.compile(
    r"(?:https?://)?(?:pan|yun)\.baidu\.com/s/([A-Za-z0-9_\-]+)((?:\?[A-Za-z0-9_=&%.-]*)?)", re.IGNORECASE
)
_QUARK_RE = re.compile(
    r"(?:https?://)?pan\.quark\.cn/s/([A-Za-z0-9_\-]+)((?:\?[A-Za-z0-9_=&%.-]*)?)", re.IGNORECASE
)
_PWD_QUERY_RE = re.compile(r"[?&](?:pwd|password)=([A-Za-z0-9]{4})", re.IGNORECASE)
# 文本口令：提取码/密码/提取碼 后的 4 位字母数字
_PWD_TEXT_RE = re.compile(
    r"(?:提取码|提取碼|访问码|密码|口令)\s*[:：]?\s*([A-Za-z0-9]{4})"
)


@dataclass
class ParsedLink:
    netdisk: Netdisk
    share_id: str
    url: str
    pwd: str = ""
    source_text: str = ""

    def canonical_url(self) -> str:
        """给外部工具用的规范 URL（带 pwd 查询参数，若有）。"""
        if self.netdisk is Netdisk.BAIDU:
            base = f"https://pan.baidu.com/s/{self.share_id}"
        else:
            base = f"https://pan.quark.cn/s/{self.share_id}"
        if self.pwd:
            return f"{base}?pwd={self.pwd}"
        return base

    def display_name(self) -> str:
        return f"{self.netdisk.label} {self.share_id}"


def _match_all(text: str) -> List[re.Match]:
    hits: List[re.Match] = []
    for m in _BAIDU_RE.finditer(text):
        hits.append(m)
    for m in _QUARK_RE.finditer(text):
        hits.append(m)
    hits.sort(key=lambda m: m.start())
    return hits


def parse_links(text: str) -> List[ParsedLink]:
    """解析文本中全部链接；按 (平台, share_id) 去重（后出现的口令可补全前面的）。"""
    if not text:
        return []
    hits = _match_all(text)
    out: List[ParsedLink] = []
    index: dict[tuple, int] = {}
    for i, m in enumerate(hits):
        raw = m.group(0)
        is_baidu = "baidu.com" in raw.lower()
        netdisk = Netdisk.BAIDU if is_baidu else Netdisk.QUARK
        share_id = m.group(1)
        # 片段：从本链接结束到下一个链接开始（或文本末尾），从中找口令
        seg_end = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        tail = text[m.end(): min(seg_end, m.end() + 120)]
        query = m.group(2) or ""
        pwd = ""
        q = _PWD_QUERY_RE.search(query)
        if q:
            pwd = q.group(1)
        if not pwd:
            t = _PWD_TEXT_RE.search(tail)
            if t:
                pwd = t.group(1)
        # 同一链接重复出现：合并口令
        key = (netdisk.value, share_id)
        if key in index:
            existing = out[index[key]]
            if pwd and not existing.pwd:
                existing.pwd = pwd
            continue
        url = ("https://" + raw[len("http://"):]) if raw.lower().startswith("http://") else (
            raw if raw.lower().startswith("https://") else "https://" + raw
        )
        index[key] = len(out)
        out.append(
            ParsedLink(
                netdisk=netdisk,
                share_id=share_id,
                url=url,
                pwd=pwd,
                source_text=text.strip(),
            )
        )
    return out


def dedupe_links(links: List[ParsedLink]) -> List[ParsedLink]:
    seen = set()
    out = []
    for ln in links:
        key = (ln.netdisk.value, ln.share_id)
        if key in seen:
            continue
        seen.add(key)
        out.append(ln)
    return out


def describe(text: str) -> str:
    """调试/测试辅助：'baidu:1abc(pwd=1234), quark:xyz'"""
    parts = []
    for ln in parse_links(text):
        p = f"(pwd={ln.pwd})" if ln.pwd else ""
        parts.append(f"{ln.netdisk.value}:{ln.share_id}{p}")
    return ", ".join(parts)


def first_unsupported_hint(text: str) -> Optional[str]:
    """文本里有 http(s) 链接但都不是受支持的网盘时，返回 None 之外的提示。"""
    if not text:
        return None
    if re.search(r"https?://", text) and not parse_links(text):
        return "未识别到百度网盘或夸克网盘分享链接（仅支持 pan.baidu.com/s/… 与 pan.quark.cn/s/…）"
    return None
