"""各系統的差異：macOS 權限（屏幕錄製、輔助功能）、Linux 桌面會話（X11 / Wayland）、自檢報告。

macOS 的檢查用 ctypes 直接調系統框架，調不到時返回 None（表示「不知道」），不影響其他功能。
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import sys
import time
from pathlib import Path

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

_CF = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_CG = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_AS = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"


# ---------------------------------------------------------------- macOS

def _lib(path: str):
    try:
        return ctypes.cdll.LoadLibrary(path)
    except OSError:
        return None


def mac_screen_capture_allowed() -> bool | None:
    """macOS 10.15+：這個進程能不能截到別的窗口。沒權限時截圖只有桌面背景。"""
    if not IS_MAC:
        return None
    cg = _lib(_CG)
    if cg is None or not hasattr(cg, "CGPreflightScreenCaptureAccess"):
        return None
    try:
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        return bool(cg.CGPreflightScreenCaptureAccess())
    except Exception:
        return None


def mac_accessibility_allowed() -> bool | None:
    """這個進程能不能控制鼠標鍵盤（「輔助功能」）。沒權限時鼠標鍵盤操作會被系統默默忽略。"""
    if not IS_MAC:
        return None
    ax = _lib(_AS)
    if ax is None:
        return None
    try:
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(ax.AXIsProcessTrusted())
    except Exception:
        return None


def mac_request_permissions() -> dict:
    """請 macOS 彈出系統的授權請求（只在沒授權時才會彈）。要在被控端進程裡調用，
    這樣系統列表裡出現的是運行被控端的程序（Python 或獨立版的「遠控橋」），而不是終端。"""
    out = {"screen": None, "accessibility": None}
    if not IS_MAC:
        return out
    cg = _lib(_CG)
    try:
        if cg is not None and hasattr(cg, "CGRequestScreenCaptureAccess"):
            cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
            if not cg.CGPreflightScreenCaptureAccess():
                cg.CGRequestScreenCaptureAccess.restype = ctypes.c_bool
                cg.CGRequestScreenCaptureAccess()
            out["screen"] = bool(cg.CGPreflightScreenCaptureAccess())
    except Exception:
        pass
    cf, ax = _lib(_CF), _lib(_AS)
    try:
        if cf is not None and ax is not None:
            ax.AXIsProcessTrusted.restype = ctypes.c_bool
            if not ax.AXIsProcessTrusted():
                key = ctypes.c_void_p.in_dll(ax, "kAXTrustedCheckOptionPrompt")
                yes = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
                kcb = ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
                vcb = ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))
                keys = (ctypes.c_void_p * 1)(key.value)
                vals = (ctypes.c_void_p * 1)(yes.value)
                cf.CFDictionaryCreate.restype = ctypes.c_void_p
                cf.CFDictionaryCreate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                                  ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
                d = cf.CFDictionaryCreate(None, keys, vals, 1, kcb, vcb)
                ax.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
                ax.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
                ax.AXIsProcessTrustedWithOptions(d)
                cf.CFRelease.argtypes = [ctypes.c_void_p]
                cf.CFRelease(d)
            out["accessibility"] = bool(ax.AXIsProcessTrusted())
    except Exception:
        pass
    return out


def mac_request_permissions_once(home: Path, every_sec: int = 86400) -> dict | None:
    """被控端啟動時調用：沒權限就請系統彈請求，同一台電腦一天最多問一次，避免每次開機都打擾。"""
    if not IS_MAC:
        return None
    if mac_screen_capture_allowed() is not False and mac_accessibility_allowed() is not False:
        return {"screen": mac_screen_capture_allowed(), "accessibility": mac_accessibility_allowed()}
    mark = home / ".mac-permission-asked"
    try:
        if mark.exists() and time.time() - mark.stat().st_mtime < every_sec:
            return None
        home.mkdir(parents=True, exist_ok=True)
        mark.write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass
    return mac_request_permissions()


# 獨立版（PyInstaller 打包）在系統設置裡顯示為「遠控橋」，普通版顯示為 Python
MAC_PERM_APP = "遠控橋" if getattr(sys, "frozen", False) else "Python"
MAC_SCREEN_HINT = ("macOS 還沒允許遠控橋截屏，圖裡只有桌面背景、看不到窗口。請電腦前的人打開"
                   "「系統設置 → 隱私與安全性 → 屏幕錄製（新系統叫「屏幕與系統錄音」）」，"
                   f"把「{MAC_PERM_APP}」的開關打開，然後雙擊桌面「恢復遠程控制」或重新登錄。")
MAC_AX_HINT = ("macOS 還沒允許遠控橋操作鼠標鍵盤，系統會直接忽略這些操作。請電腦前的人打開"
               f"「系統設置 → 隱私與安全性 → 輔助功能」，把「{MAC_PERM_APP}」的開關打開（列表裡沒有就點 + 號添加）。")


# ---------------------------------------------------------------- Linux

def linux_session() -> dict:
    """返回 {"type": "x11" | "wayland" | "tty" | "none", "desktop": "GNOME" ...}。"""
    if not IS_LINUX:
        return {"type": "", "desktop": ""}
    t = (os.environ.get("XDG_SESSION_TYPE") or "").lower()
    if not t:
        if os.environ.get("WAYLAND_DISPLAY"):
            t = "wayland"
        elif os.environ.get("DISPLAY"):
            t = "x11"
        else:
            t = "none"
    desktop = os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or ""
    return {"type": t, "desktop": desktop}


def is_wayland() -> bool:
    return IS_LINUX and linux_session()["type"] == "wayland"


def wayland_screenshot_tools() -> list[str]:
    return [c for c in ("grim", "gnome-screenshot", "spectacle") if shutil.which(c)]


WAYLAND_INPUT_HINT = ("這台 Linux 用的是 Wayland 桌面：出於系統安全設計，程序只能操作用 XWayland 運行的窗口，"
                      "大多數原生窗口點不到、打不了字。要完整控制，請電腦前的人註銷，在登錄界面右下角齒輪裡選帶「Xorg」"
                      "或「X11」的會話（例如「Ubuntu on Xorg」），再登錄。")


def os_label() -> str:
    if IS_MAC:
        v = platform.mac_ver()[0]
        return f"macOS {v}" if v else "macOS"
    if IS_LINUX:
        name = ""
        try:
            for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
                if line.startswith("PRETTY_NAME="):
                    name = line.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass
        return name or f"Linux {platform.release()}"
    return f"{platform.system()} {platform.release()}"


# ---------------------------------------------------------------- 自檢

def _try_import(mod: str) -> str | None:
    try:
        __import__(mod)
        return None
    except (Exception, SystemExit) as e:
        return f"{type(e).__name__}: {e}"


def check_report(try_screenshot: bool = True) -> list[tuple[str, str, str]]:
    """被控端能力自檢。返回 [(項目, 狀態 ok|warn|bad, 說明)]。"""
    rows: list[tuple[str, str, str]] = []
    rows.append(("系統", "ok", f"{os_label()}（{platform.machine()}），Python {sys.version.split()[0]}"))
    if sys.version_info < (3, 10):
        rows.append(("Python 版本", "bad", "需要 3.10 以上"))

    if IS_LINUX:
        s = linux_session()
        if s["type"] == "x11":
            rows.append(("桌面會話", "ok", f"X11（{s['desktop'] or '未知桌面'}），截圖和鍵鼠都能用"))
        elif s["type"] == "wayland":
            tools = wayland_screenshot_tools()
            rows.append(("桌面會話", "warn", f"Wayland（{s['desktop'] or '未知桌面'}）。" + WAYLAND_INPUT_HINT))
            rows.append(("Wayland 截圖", "ok" if tools else "warn",
                         f"會用 {tools[0]} 截圖" if tools else
                         "沒找到 grim / gnome-screenshot / spectacle，截圖可能是黑的或只有部分窗口。"
                         "GNOME 可裝 gnome-screenshot，KDE 自帶 spectacle，Sway 等裝 grim"))
        else:
            rows.append(("桌面會話", "bad", "沒有圖形桌面（沒有 DISPLAY / WAYLAND_DISPLAY），只能用文件和命令類工具"))

    err = _try_import("tkinter")
    rows.append(("確認彈窗（tkinter）", "ok" if err is None else "warn",
                 "可以彈出確認窗口和紅色提示條" if err is None else
                 "缺少 tkinter，不會彈窗，確認要用命令行或管理頁。"
                 + ("Debian/Ubuntu 裝 python3-tk，Fedora 裝 python3-tkinter，Arch 裝 tk" if IS_LINUX else "")))

    for mod, label in (("mss", "截圖組件"), ("PIL", "圖片組件"), ("pyautogui", "鼠標鍵盤組件"),
                       ("psutil", "進程列表組件")):
        e = _try_import(mod)
        rows.append((label, "ok" if e is None else "warn", "已安裝" if e is None else f"不可用：{e}"))

    clip = "pbcopy" if IS_MAC else ("powershell" if IS_WIN else None)
    if IS_LINUX:
        for c in ("wl-copy", "xclip", "xsel"):
            if shutil.which(c):
                clip = c
                break
    rows.append(("剪貼板", "ok" if clip else "warn",
                 f"用 {clip}" if clip else "沒有 xclip / xsel / wl-clipboard：讀寫剪貼板、輸入中文會失敗"))

    if IS_MAC:
        sc, axs = mac_screen_capture_allowed(), mac_accessibility_allowed()
        rows.append(("屏幕錄製權限", {True: "ok", False: "bad", None: "warn"}[sc],
                     {True: "已允許", False: MAC_SCREEN_HINT, None: "無法判斷（系統太舊或調用失敗）"}[sc]))
        rows.append(("輔助功能權限", {True: "ok", False: "bad", None: "warn"}[axs],
                     {True: "已允許", False: MAC_AX_HINT, None: "無法判斷"}[axs]))
        rows.append(("說明", "ok", "這兩個權限是給「運行這條命令的程序」的。在終端裡運行時查的是終端，"
                                   f"開機自動運行的被控端查的是「{MAC_PERM_APP}」。"))

    if try_screenshot and (not IS_LINUX or linux_session()["type"] in ("x11", "wayland")):
        try:
            from .tools import screenshot
            r = screenshot(max_width=320, quality=30)
            note = r[1]["text"].split("。")[0] if len(r) > 1 else ""
            rows.append(("試截一張圖", "ok", note or "成功"))
        except Exception as e:
            rows.append(("試截一張圖", "bad", str(e)))
    return rows


def format_report(rows: list[tuple[str, str, str]]) -> str:
    mark = {"ok": "✓", "warn": "!", "bad": "✗"}
    return "\n".join(f"{mark.get(s, '?')} {k}：{v}" for k, s, v in rows)
