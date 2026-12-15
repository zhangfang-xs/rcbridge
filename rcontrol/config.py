"""數據目錄、JSON 讀寫、密鑰保存（Windows 上用 DPAPI 加密，只有本機本用戶能解開）。"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

APP_DIR_NAME = "RemoteControl"


def default_home(role: str) -> Path:
    """role: host / relay。可用環境變量 RCONTROL_HOME 覆蓋。"""
    env = os.environ.get("RCONTROL_HOME")
    if env:
        base = Path(env)
    elif os.name == "nt":
        # 用戶偏好裝在 D 盤；沒有 D 盤就放 LOCALAPPDATA
        if Path("D:/").exists():
            base = Path("D:/RemoteControl/data")
        else:
            base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / APP_DIR_NAME
    else:
        base = Path.home() / ".rcontrol"
    return base / role


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path: Path, data: Any, private: bool = False) -> None:
    """原子寫入：先寫臨時文件再替換，避免寫一半斷電損壞。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        if private and os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------- DPAPI（僅 Windows） ----------------

def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(blob_in), "rcontrol", None, None, None,
                                      flags, ctypes.byref(blob_out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None,
                                        flags, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI 調用失敗")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def save_secrets(path: Path, data: dict) -> None:
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    if os.name == "nt":
        try:
            blob = _dpapi(raw, protect=True)
            write_json(path, {"format": "dpapi", "blob": base64.b64encode(blob).decode()}, private=True)
            return
        except Exception as e:  # 極少數環境 DPAPI 不可用，退回權限保護
            print(f"[警告] DPAPI 加密失敗，改為明文保存（僅本用戶可讀）：{e}", file=sys.stderr)
    write_json(path, {"format": "plain", "data": data}, private=True)


def load_secrets(path: Path) -> dict:
    obj = read_json(path, None)
    if not obj:
        return {}
    if obj.get("format") == "dpapi":
        raw = _dpapi(base64.b64decode(obj["blob"]), protect=False)
        return json.loads(raw.decode("utf-8"))
    return obj.get("data", {})


class WatchedJson:
    """多個進程共用的 JSON 文件（例如命令行改了授權，運行中的服務自動重新讀取）。"""

    def __init__(self, path: Path, default: dict):
        self.path = path
        self._default = default
        self._lock = threading.RLock()
        self._mtime = None
        self._data: dict = {}
        self.reload(force=True)

    def reload(self, force: bool = False) -> bool:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime_ns
            except FileNotFoundError:
                mtime = None
            if not force and mtime == self._mtime:
                return False
            self._mtime = mtime
            data = read_json(self.path, None)
            if data is None:
                data = json.loads(json.dumps(self._default))
            self._data = data
            return True

    @property
    def data(self) -> dict:
        self.reload()
        return self._data

    def save(self) -> None:
        with self._lock:
            write_json(self.path, self._data, private=True)
            try:
                self._mtime = self.path.stat().st_mtime_ns
            except FileNotFoundError:
                self._mtime = None


def client_ssl_context(cafile: str | None = None):
    """連中繼用的 TLS 設置：系統證書 + certifi（macOS 上 python.org 版 Python 不帶系統證書）。"""
    import ssl
    if cafile:
        return ssl.create_default_context(cafile=cafile)
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except Exception:  # noqa: BLE001 - certifi 可選
        pass
    return ctx
