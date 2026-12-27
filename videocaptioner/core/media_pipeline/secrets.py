"""凭证本地保存：Cookie / OAuth token。

* Windows：优先用 DPAPI（CryptProtectData，按当前用户加密），密钥材料落盘后只有
  同一用户在同一台机器上能解开。
* 其他平台 / DPAPI 不可用时：回退为「混淆 + 文件权限 0600」，并在返回信息里标注
  ``protected=False``，让 UI 能提示风险。

文件位置：``APPDATA_PATH/media_pipeline/secrets.json``（可用 VIDEOCAPTIONER_APPDATA 隔离）。
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Optional

from ..utils.logger import setup_logger

logger = setup_logger("media_pipeline.secrets")

_ENTITY_HINT = "VideoCaptioner/media_pipeline"


def secrets_path() -> Path:
    from videocaptioner.config import APPDATA_PATH

    return Path(APPDATA_PATH) / "media_pipeline" / "secrets.json"


def _dpapi_protect(data: bytes) -> Optional[bytes]:
    if not os.name == "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        def to_blob(raw: bytes) -> DATA_BLOB:
            buf = ctypes.create_string_buffer(raw, len(raw))
            return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

        crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        blob_in = to_blob(data)
        blob_out = DATA_BLOB()
        ok = crypt32.CryptProtectData(
            ctypes.byref(blob_in), _ENTITY_HINT, None, None, None, 0, ctypes.byref(blob_out)
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:  # noqa: BLE001
        logger.exception("DPAPI 加密失败")
        return None


def _dpapi_unprotect(data: bytes) -> Optional[bytes]:
    if not os.name == "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        def to_blob(raw: bytes) -> DATA_BLOB:
            buf = ctypes.create_string_buffer(raw, len(raw))
            return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

        crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        blob_in = to_blob(data)
        blob_out = DATA_BLOB()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:  # noqa: BLE001
        logger.exception("DPAPI 解密失败")
        return None


def _xor(data: bytes, key: bytes = b"videocaptioner-media-pipeline") -> bytes:
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def _load_raw() -> dict:
    p = secrets_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        logger.warning("secrets.json 损坏，按空处理：%s", p)
        return {}


def _write_raw(data: dict) -> None:
    p = secrets_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except Exception:  # noqa: BLE001
        pass
    tmp.replace(p)


def set_secret(name: str, value: str) -> bool:
    """保存一项凭证；返回是否用了强保护（DPAPI）。"""
    raw = value.encode("utf-8")
    protected = _dpapi_protect(raw)
    store = _load_raw()
    if protected is not None:
        store[name] = {"scheme": "dpapi", "data": base64.b64encode(protected).decode("ascii")}
    else:
        store[name] = {"scheme": "obf", "data": base64.b64encode(_xor(raw)).decode("ascii")}
    _write_raw(store)
    return protected is not None


def get_secret(name: str) -> Optional[str]:
    entry = _load_raw().get(name)
    if not entry:
        return None
    try:
        blob = base64.b64decode(entry.get("data", ""))
    except Exception:  # noqa: BLE001
        return None
    scheme = entry.get("scheme")
    if scheme == "dpapi":
        dec = _dpapi_unprotect(blob)
        return dec.decode("utf-8") if dec is not None else None
    if scheme == "obf":
        return _xor(blob).decode("utf-8", "replace")
    return None


def has_secret(name: str) -> bool:
    return bool(get_secret(name))


def delete_secret(name: str) -> None:
    store = _load_raw()
    if name in store:
        store.pop(name, None)
        _write_raw(store)


def protection_scheme() -> str:
    """当前平台实际使用的保护方式：dpapi / obf。"""
    return "dpapi" if _dpapi_protect(b"probe") is not None else "obf"


QUARK_COOKIE = "quark_cookie"
