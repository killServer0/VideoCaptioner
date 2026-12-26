# coding: utf-8
import hashlib
from datetime import datetime

import requests
from PyQt5.QtCore import QObject, pyqtSignal

from videocaptioner.config import FORK_RELEASES_URL, VERSION
from videocaptioner.core.update import updater
from videocaptioner.core.utils.cache import get_version_state_cache
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("version_checker")


class VersionChecker(QObject):
    """Version checker"""

    newVersionAvailable = pyqtSignal(str, bool, str, str)
    announcementAvailable = pyqtSignal(str)
    checkCompleted = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.current_version = VERSION
        self.latest_version = VERSION
        self.update_info = ""
        self.update_required = False
        self.download_url = ""
        self.announcement = {}
        # r19：启动检查更新改为请求 fork 自己的 GitHub Releases（含 -rN 后缀比较）；
        # 发现新版本时把 UpdateInfo 存在这里，主窗口据此走应用内更新对话框（不再只开浏览器）。
        self.latest_update_info = None

        self.cache = get_version_state_cache()

    def get_latest_version_info(self) -> dict:
        """Get latest version information"""
        url = "https://vc.bkfeng.top/api/version"
        headers = {"app_version": VERSION}

        try:
            response = requests.get(url, timeout=10, headers=headers)
            response.raise_for_status()
            data = response.json()
            # data = {
            #     "latest_version": "v1.4.0",
            #     "update_required": True,
            #     "update_info": "更新内容",
            #     "download_url": "https://github.com/WEIFENG2333/VideoCaptioner/releases/latest",
            #     "announcement": {
            #         "enabled": True,
            #         "content": "公告内容211",
            #         "start_date": "2025-01-01",
            #         "end_date": "2025-12-30",
            #     },
            # }

            self.latest_version = data.get("latest_version", self.current_version)
            # Fork policy: upstream announcements are informational only.  Never
            # let upstream's ``update_required`` disable pages in a fork build.
            self.update_required = False
            self.update_info = data.get("update_info", "")
            # Always send fork users to this fork's own releases page instead of
            # upstream's download URL.
            self.download_url = FORK_RELEASES_URL
            self.announcement = data.get("announcement", {})

            logger.info("Successfully fetched version info: %s", self.latest_version)
            return data

        except requests.RequestException:
            return {}

    def has_new_version(self) -> bool:
        """latest_version 是否比当前版本新（r19：按 fork 的 ``-rN`` 语义比较，不再用只认 ``1.4.2`` 的
        QVersionNumber —— 它会把 ``1.4.2-r18`` 当成 ``1.4.2``，导致 fork 的迭代版本永远检测不到）。"""
        try:
            if updater.is_newer(self.latest_version, self.current_version):
                logger.info(
                    "New version found: %s (current: %s)",
                    self.latest_version,
                    self.current_version,
                )
                self.newVersionAvailable.emit(
                    self.latest_version,
                    self.update_required,
                    self.update_info,
                    self.download_url,
                )
                return True

        except Exception as e:
            logger.error("Version comparison failed: %s", str(e))

        return False

    def check_announcement(self) -> None:
        """Check and show announcement"""
        ann = self.announcement
        if not ann.get("enabled", False):
            return

        content = ann.get("content", "")
        if not content:
            return

        announcement_id = (
            hashlib.sha256(content.encode("utf-8")).hexdigest()
            + "_"
            + datetime.today().strftime("%Y-%m-%d")
        )

        settings_key = f"announcement/shown_{announcement_id}"
        if self.cache.get(settings_key, default=False):
            return

        start_date_str = ann.get("start_date")
        end_date_str = ann.get("end_date")
        if not start_date_str or not end_date_str:
            return

        try:
            start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
            today = datetime.today().date()

            if start_date <= today <= end_date:
                self.cache.set(settings_key, True, expire=30 * 60 * 24)
                self.announcementAvailable.emit(content)

        except ValueError as e:
            logger.error("Announcement date format error: %s", str(e))

    def check_new_version_announcement(self) -> None:
        """Check new version announcement"""
        if not str(self.update_info or "").strip():
            return
        if self.latest_version != self.current_version:
            return

        version_key = f"version/shown_{self.latest_version}"

        if not self.cache.get(version_key, default=False):
            self.cache.set(version_key, True)

            update_announcement = (
                f"Welcome to VideoCaptioner {self.current_version}\n\n"
                f"What's new:\n{self.update_info}"
            )
            self.announcementAvailable.emit(update_announcement)

    def perform_check(self) -> None:
        """r19：先问 fork 的 GitHub Releases（与设置页「检查更新」同一个接口/同一套版本比较）。

        发现新版本 → 记录 UpdateInfo 并发出 newVersionAvailable（主窗口弹窗，可立即在应用内更新）；
        上游的 /api/version 仍只用来取可选公告，不再参与版本判断（上游拿它发新版提示对 fork 无意义）。
        """
        try:
            info, message = updater.fetch_latest_update(self.current_version)
            if info is not None:
                self.latest_update_info = info
                self.latest_version = info.version
                self.update_info = info.notes or ""
                self.download_url = FORK_RELEASES_URL
                self.update_required = False
                self.has_new_version()
            else:
                logger.info("启动检查更新：%s", message)
            self.checkCompleted.emit()
        except Exception:  # noqa: BLE001
            logger.exception("Fork update check failed")
        # 上游公告是可选信息：请求失败/超时都不影响上面的更新检查
        try:
            version_data = self.get_latest_version_info()
            if version_data:
                self.check_announcement()
                if self.latest_update_info is not None:
                    # 上游响应会写 latest_version/update_info/download_url：用 fork 的更新信息覆盖回来，
                    # 避免之后查看 versionChecker 状态时显示成上游版本或上游更新说明
                    info = self.latest_update_info
                    self.latest_version = info.version
                    self.update_info = info.notes or ""
                    self.download_url = FORK_RELEASES_URL
                    self.update_required = False
        except Exception:  # noqa: BLE001
            logger.exception("Announcement check failed")
