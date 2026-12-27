"""设置页「清除缓存」对话框：按盘符展示残留缓存，安全移入回收站。"""

from __future__ import annotations

import html
from typing import Callable, Iterable, List, Optional, Tuple

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import QTextBrowser
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    InfoBar,
    InfoBarPosition,
    MessageBoxBase,
    SubtitleLabel,
)
from qfluentwidgets.common.style_sheet import isDarkTheme

from videocaptioner.core.utils.cache_cleanup import (
    KIND_APP_CACHE,
    KIND_LABELS,
    KIND_TEMP,
    KIND_UPDATES,
    CacheClearResult,
    CacheReport,
    clear_cache,
    format_size,
    scan_cache,
)

_StateProvider = Callable[[], Tuple[Iterable[str], bool]]


def render_cache_report_html(report: CacheReport, dark: bool = True) -> str:
    """把扫描结果渲染成 QTextBrowser 可读的富文本（按盘符分组）。"""
    if dark:
        text, accent, muted, border = "#e8e8e8", "#6ee7a8", "#a5a5a5", "#3d3d3d"
    else:
        text, accent, muted, border = "#1f1f1f", "#0b7a4b", "#5c5c5c", "#d6d6d6"
    if not report.items:
        return (
            f'<html><body style="color:{text}; font-family:\'Microsoft YaHei UI\',sans-serif; font-size:10pt;">'
            f'<p>没有发现残留缓存。</p>'
            f'<p style="color:{muted};">扫描范围：应用缓存目录、更新包下载目录、系统临时目录中的本软件残留。</p>'
            f"</body></html>"
        )

    parts: List[str] = [
        f'<html><body style="color:{text}; font-family:\'Microsoft YaHei UI\',sans-serif; font-size:10pt;">',
        f'<p style="color:{muted}; margin:0 0 6px 0;">按文件所在盘符统计。'
        f'「可清理」= 当前没有进程占用，且不在最近写入窗口内。'
        f"清理会把它们移入 Windows 回收站（可还原），清空回收站后才真正释放磁盘空间。</p>",
    ]
    for drive, summary in report.drive_summaries().items():
        parts.append(
            f'<h3 style="color:{accent}; margin:10px 0 2px 0;">{html.escape(drive)} · 共 {format_size(summary.total_bytes)}</h3>'
        )
        parts.append(
            f'<p style="color:{muted}; margin:0 0 4px 0;">可清理 {format_size(summary.clearable_bytes)}'
            f" · 正在使用/写入 {format_size(summary.protected_bytes)}"
            f" · {summary.items} 项（{summary.clearable_items} 项可清理）</p>"
        )
        parts.append(
            f'<table width="99%" cellspacing="0" cellpadding="3" border="0" '
            f'style="border-collapse:collapse; border-top:1px solid {border};">'
        )
        parts.append(
            f'<tr style="color:{muted};"><td align="left">类别</td><td align="right">占用</td>'
            f'<td align="right">可清理</td><td align="right">占用中</td><td align="right">项数</td></tr>'
        )
        for kind in (KIND_APP_CACHE, KIND_UPDATES, KIND_TEMP):
            ks = summary.kinds.get(kind)
            if ks is None:
                continue
            parts.append(
                f'<tr><td align="left">{html.escape(KIND_LABELS.get(kind, kind))}</td>'
                f'<td align="right">{format_size(ks.total_bytes)}</td>'
                f'<td align="right">{format_size(ks.clearable_bytes)}</td>'
                f'<td align="right">{format_size(ks.protected_bytes)}</td>'
                f'<td align="right">{ks.items}</td></tr>'
            )
        parts.append("</table>")

    protected = report.protected_items()
    parts.append(f'<h4 style="color:{accent}; margin:12px 0 2px 0;">正在使用/写入（本次会跳过）</h4>')
    if protected:
        parts.append("<ul>")
        for item in protected[:40]:
            parts.append(
                f'<li><b>{html.escape(item.label)}</b> — {html.escape(item.skip_reason)}'
                f"（{format_size(item.size)}）</li>"
            )
        if len(protected) > 40:
            parts.append(f"<li>……等共 {len(protected)} 项</li>")
        parts.append("</ul>")
    else:
        parts.append(f'<p style="color:{muted};">没有检测到占用中的缓存。</p>')

    parts.append(f'<h4 style="color:{accent}; margin:12px 0 2px 0;">清理方式 / 不会动的内容</h4>')
    parts.append(
        "<ul>"
        "<li>清理 = 移入 Windows 回收站，可在回收站还原；不会直接永久删除。</li>"
        "<li>有任务运行、文件被占用、最近仍在写入、更新下载/安装中 → 自动跳过。</li>"
        "<li><b>不会清理</b>：工作文件夹（可能含成片、下载的视频与字幕）、模型、设置、日志、"
        "网盘流水线的下载/解压产物与已处理记录。</li>"
        "</ul>"
    )
    parts.append("</body></html>")
    return "\n".join(parts)


class _CacheClearWorker(QThread):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        *,
        clear_fn: Callable[..., CacheClearResult],
        appdata_path,
        temp_dir,
        busy_reasons: List[str],
        updating: bool,
        cache_hooks,
        parent=None,
    ):
        super().__init__(parent)
        self._clear_fn = clear_fn
        self._appdata_path = appdata_path
        self._temp_dir = temp_dir
        self._busy_reasons = list(busy_reasons)
        self._updating = bool(updating)
        self._cache_hooks = cache_hooks

    def run(self) -> None:
        try:
            result = self._clear_fn(
                appdata_path=self._appdata_path,
                temp_dir=self._temp_dir,
                busy_reasons=self._busy_reasons,
                updating=self._updating,
                cache_hooks=self._cache_hooks,
            )
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.done.emit(result)


class CacheCleanupDialog(MessageBoxBase):
    """按盘符展示缓存明细；点「清除缓存」在后台线程移入回收站，回到对话框看结果。"""

    def __init__(
        self,
        parent=None,
        *,
        state_provider: Optional[_StateProvider] = None,
        appdata_path=None,
        temp_dir=None,
        cache_hooks=None,
        scan_fn: Callable[..., CacheReport] = scan_cache,
        clear_fn: Callable[..., CacheClearResult] = clear_cache,
    ):
        super().__init__(parent)
        self._state_provider = state_provider or (lambda: ([], False))
        self._appdata_path = appdata_path
        self._temp_dir = temp_dir
        self._cache_hooks = cache_hooks
        self._scan_fn = scan_fn
        self._clear_fn = clear_fn
        self._worker: Optional[_CacheClearWorker] = None
        self._clearing = False
        self._cleared = False
        self._caches_closed = False
        self.report = self._scan()

        self.titleLabel = SubtitleLabel(self.tr("清除缓存"), self)
        self.viewLayout.addWidget(self.titleLabel)
        self.summaryLabel = BodyLabel("", self)
        self.summaryLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.summaryLabel)

        self.detail = QTextBrowser(self)
        self.detail.setReadOnly(True)
        self.detail.setOpenExternalLinks(False)
        self.detail.setMinimumHeight(300)
        self.detail.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.detail.document().setDocumentMargin(2)
        self.detail.setStyleSheet("QTextBrowser { background: transparent; border: none; }")
        self.viewLayout.addWidget(self.detail, 1)

        self.resultLabel = BodyLabel("", self)
        self.resultLabel.setWordWrap(True)
        self.resultLabel.hide()
        self.viewLayout.addWidget(self.resultLabel)
        tip = CaptionLabel(
            self.tr("提示：只会移入回收站，不会直接删除；正在使用/写入的缓存会显示为「跳过」。"),
            self,
        )
        tip.setWordWrap(True)
        self.viewLayout.addWidget(tip)

        self._render()
        self.yesButton.setText(self.tr("清除缓存"))
        self.cancelButton.setText(self.tr("取消"))
        self.widget.setMinimumWidth(820)
        self.setClosableOnMaskClicked(True)

    # ------------------------------------------------------------------ 扫描/渲染
    def _state(self) -> Tuple[List[str], bool]:
        try:
            reasons, updating = self._state_provider()
        except Exception:  # noqa: BLE001
            return [], False
        return [str(r) for r in reasons if str(r).strip()], bool(updating)

    def _scan(self) -> CacheReport:
        reasons, updating = self._state()
        return self._scan_fn(
            appdata_path=self._appdata_path,
            temp_dir=self._temp_dir,
            busy_reasons=reasons,
            updating=updating,
        )

    def _render(self) -> None:
        total = self.report.total_bytes
        clearable = self.report.clearable_bytes
        protected = self.report.protected_bytes
        if total == 0:
            summary = "没有发现残留缓存。"
        else:
            summary = f"共发现残留缓存 {format_size(total)}，其中现在可以安全清理 {format_size(clearable)}"
            if protected:
                summary += f"；另有 {format_size(protected)} 正在使用/写入，会跳过"
            summary += "。"
        if self.report.update_in_progress:
            summary += "（更新下载/安装进行中，更新包缓存暂不清理）"
        self.summaryLabel.setText(summary)
        self.detail.setHtml(render_cache_report_html(self.report, isDarkTheme()))

    # ------------------------------------------------------------------ 交互
    def validate(self) -> bool:
        if self._clearing:
            return False
        if self._cleared:
            return True
        if not self.report.clearable_items():
            InfoBar.info(
                title="",
                content="没有可清理的缓存：都在使用/写入中，或已经清理过",
                parent=self,
                position=InfoBarPosition.TOP,
                duration=2500,
            )
            return False
        self._start_clear()
        return False

    def _start_clear(self) -> None:
        self._clearing = True
        self._cleared = False
        self.yesButton.setEnabled(False)
        self.cancelButton.setEnabled(False)
        self.yesButton.setText(self.tr("正在清理…"))
        self.resultLabel.setText(self.tr("正在把可清理的缓存移入回收站…"))
        self.resultLabel.show()
        reasons, updating = self._state()
        # diskcache 的 SQLite 连接是线程本地的：必须在 GUI 线程先把本线程连接关掉，
        # 否则 Windows 会认为 cache.db 仍被占用（worker 线程里 close 关不到主线程的连接）。
        self._caches_closed = False
        if not reasons and self._cache_hooks is not None and any(
            i.kind == KIND_APP_CACHE and i.clearable for i in self.report.items
        ):
            try:
                self._cache_hooks[0]()
                self._caches_closed = True
            except Exception:  # noqa: BLE001
                self._caches_closed = False
        self._worker = _CacheClearWorker(
            clear_fn=self._clear_fn,
            appdata_path=self._appdata_path,
            temp_dir=self._temp_dir,
            busy_reasons=reasons,
            updating=updating,
            # 关闭已在 UI 线程完成；worker 不再调用 close（避免只关到 worker 线程的连接）
            cache_hooks=None,
            parent=self,
        )
        self._worker.done.connect(self._on_clear_done)
        self._worker.failed.connect(self._on_clear_failed)
        self._worker.start()

    def _on_clear_done(self, result: CacheClearResult) -> None:
        if self._worker is not None:
            self._worker.wait(3000)
        self._reopen_caches()
        self._clearing = False
        self._cleared = True
        moved = len(result.removed)
        skipped = result.skipped_count
        if moved:
            text = (
                f"已把 {format_size(result.moved_bytes)} 移入回收站（{moved} 项）。"
                "清空回收站后释放磁盘空间，未清空前可在回收站还原。"
            )
        else:
            text = "没有清理任何内容。"
        if skipped:
            text += f" 跳过 {skipped} 项（正在使用/写入、不支持回收站或移入失败）。"
        self.resultLabel.setText(text)
        self.report = self._scan()
        self._render()
        self.yesButton.setText(self.tr("关闭"))
        self.yesButton.setEnabled(True)
        self.cancelButton.hide()

    def _on_clear_failed(self, message: str) -> None:
        if self._worker is not None:
            self._worker.wait(3000)
        self._reopen_caches()
        self._clearing = False
        self.resultLabel.setText(self.tr("清理失败：") + message)
        self.resultLabel.show()
        self.yesButton.setText(self.tr("重试"))
        self.yesButton.setEnabled(True)
        self.cancelButton.setEnabled(True)

    def _reopen_caches(self) -> None:
        if self._caches_closed and self._cache_hooks is not None:
            try:
                self._cache_hooks[1]()
            except Exception:  # noqa: BLE001
                pass
        self._caches_closed = False

    def reject(self) -> None:
        if self._clearing:
            return
        super().reject()

    def closeEvent(self, event):  # noqa: N802 - Qt 命名
        if self._clearing:
            event.ignore()
            return
        super().closeEvent(event)


__all__ = ["CacheCleanupDialog", "render_cache_report_html"]
