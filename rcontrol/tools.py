"""被控端內置工具。每個工具有風險等級（read / input / write / exec / launch），由策略決定是否放行。

可選依賴（沒有也能啟動，只是相應工具不可用）：
  Pillow / mss  截圖；pyautogui  鼠標鍵盤；pyperclip  剪貼板；psutil  進程列表
"""

from __future__ import annotations

import base64
import datetime as _dt
import getpass
import io
import locale
import os
import platform
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"

MAX_OUTPUT = 100_000


class ToolError(Exception):
    """給智能體看的錯誤（中文說明）。"""


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    level: str
    fn: Callable[..., Any] | None = None
    path_args: list[str] = field(default_factory=list)
    command_arg: str | None = None
    title: str = ""
    source: str = "builtin"
    blocking: bool = True  # 同步函數，放到線程池執行

    def to_mcp(self) -> dict:
        d = {"name": self.name, "description": self.description, "inputSchema": self.input_schema}
        if self.title:
            d["title"] = self.title
        ro = self.level == "read"
        d["annotations"] = {"readOnlyHint": ro, "destructiveHint": self.level in ("write", "exec")}
        return d


def text(t: str) -> list[dict]:
    return [{"type": "text", "text": t}]


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


def _decode(b: bytes) -> str:
    for enc in ("utf-8", locale.getpreferredencoding(False) or "utf-8", "gbk"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace")


def _clip(s: str, limit: int = MAX_OUTPUT) -> str:
    return s if len(s) <= limit else s[:limit] + f"\n…(輸出過長，已截斷，共 {len(s)} 字)"


# ---------------------------------------------------------------- 系統 / 文件

def system_info() -> list[dict]:
    info = {
        "主機名": socket.gethostname(),
        "用戶": getpass.getuser(),
        "系統": _os_line(),
        "架構": platform.machine(),
        "CPU 核數": os.cpu_count(),
        "Python": sys.version.split()[0],
        "當前時間": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "家目錄": str(Path.home()),
    }
    drives = ["C:\\", "D:\\", "E:\\"] if IS_WIN else ["/"]
    disks = {}
    for d in drives:
        if os.path.exists(d):
            u = shutil.disk_usage(d)
            disks[d] = f"可用 {u.free / 2**30:.1f} GB / 共 {u.total / 2**30:.1f} GB"
    info["磁盤"] = disks
    try:
        import pyautogui  # noqa
        w, h = pyautogui.size()
        info["螢幕"] = f"{w}x{h}"
    except (Exception, SystemExit):
        pass
    info["可用能力"] = capabilities()
    from .osinfo import IS_LINUX, MAC_AX_HINT, MAC_SCREEN_HINT, WAYLAND_INPUT_HINT, linux_session
    if IS_LINUX:
        ls = linux_session()
        info["桌面會話"] = f"{ls['type'] or '未知'} {ls['desktop']}".strip()
        if ls["type"] == "wayland":
            info["提示"] = WAYLAND_INPUT_HINT
    if IS_MAC:
        from .osinfo import mac_accessibility_allowed, mac_screen_capture_allowed
        perm = {True: "已允許", False: "未允許", None: "無法判斷"}
        info["屏幕錄製權限"] = perm[mac_screen_capture_allowed()]
        info["輔助功能權限"] = perm[mac_accessibility_allowed()]
        hints = [h for ok, h in ((mac_screen_capture_allowed(), MAC_SCREEN_HINT),
                                 (mac_accessibility_allowed(), MAC_AX_HINT)) if ok is False]
        if hints:
            info["提示"] = " ".join(hints)
        info["快捷鍵"] = "macOS 用 command（cmd）代替 ctrl，例如粘貼是 [\"command\", \"v\"]"
    lines = [f"{k}: {v}" for k, v in info.items()]
    return text("\n".join(lines))


def _os_line() -> str:
    from .osinfo import os_label
    return f"{os_label()}（{platform.system()} {platform.release()}）"


def capabilities() -> dict:
    caps = {}
    for mod, label in (("PIL", "截圖(Pillow)"), ("mss", "截圖(mss)"), ("pyautogui", "鼠標鍵盤"),
                       ("pyperclip", "剪貼板"), ("psutil", "進程列表")):
        try:
            __import__(mod)
            caps[label] = "可用"
        except (Exception, SystemExit):
            caps[label] = "未安裝或不可用"
    return caps


def list_dir(path: str, limit: int = 300) -> list[dict]:
    p = Path(os.path.expanduser(path))
    if not p.exists():
        raise ToolError(f"路徑不存在：{p}")
    if not p.is_dir():
        raise ToolError(f"不是目錄：{p}")
    rows = []
    try:
        entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except PermissionError:
        raise ToolError(f"沒有權限讀取：{p}")
    for e in entries[: max(1, min(int(limit), 2000))]:
        try:
            st = e.stat()
            kind = "目錄" if e.is_dir() else "文件"
            mtime = _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
            size = "" if e.is_dir() else f"{st.st_size}"
            rows.append(f"{kind}\t{size}\t{mtime}\t{e.name}")
        except OSError:
            rows.append(f"?\t\t\t{e.name}")
    more = len(entries) - len(rows)
    head = f"{p}（共 {len(entries)} 項）\n類型\t大小(字節)\t修改時間\t名稱\n"
    tail = f"\n…還有 {more} 項未列出" if more > 0 else ""
    return text(head + "\n".join(rows) + tail)


_IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
              ".webp": "image/webp"}


def read_file(path: str, max_bytes: int = 1_000_000, as_base64: bool = False, _limit: int = 5_000_000) -> list[dict]:
    p = Path(os.path.expanduser(path))
    if not p.is_file():
        raise ToolError(f"文件不存在：{p}")
    size = p.stat().st_size
    n = max(1, min(int(max_bytes), _limit))
    with open(p, "rb") as f:
        data = f.read(n)
    note = f"（文件 {size} 字節，已讀前 {len(data)} 字節）" if size > len(data) else ""
    mime = _IMAGE_EXT.get(p.suffix.lower())
    if mime and size <= n and not as_base64:
        return [{"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime},
                {"type": "text", "text": f"{p} {note}"}]
    if not as_base64:
        if b"\x00" not in data[:4096]:
            return text(f"{p} {note}\n" + _decode(data))
    return text(f"{p} 的 base64 內容{note}：\n" + base64.b64encode(data).decode())


def write_file(path: str, content: str = "", content_base64: str = "", mode: str = "overwrite",
               create_dirs: bool = True, encoding: str = "utf-8") -> list[dict]:
    p = Path(os.path.expanduser(path))
    if create_dirs:
        p.parent.mkdir(parents=True, exist_ok=True)
    data = base64.b64decode(content_base64) if content_base64 else content.encode(encoding)
    if mode not in ("overwrite", "append"):
        raise ToolError("mode 只能是 overwrite 或 append")
    with open(p, "ab" if mode == "append" else "wb") as f:
        f.write(data)
    return text(f"已寫入 {p}（{len(data)} 字節，{ '追加' if mode == 'append' else '覆蓋'}）")


def make_dir(path: str) -> list[dict]:
    p = Path(os.path.expanduser(path))
    p.mkdir(parents=True, exist_ok=True)
    return text(f"目錄已就緒：{p}")


# ---------------------------------------------------------------- 命令

def run_command(command: str, shell: str = "auto", cwd: str = "", timeout_sec: int = 60,
                _max_timeout: int = 120) -> list[dict]:
    timeout = max(1, min(int(timeout_sec), int(_max_timeout)))
    if shell == "auto":
        shell = "powershell" if IS_WIN else "sh"
    if shell == "powershell":
        exe = "powershell" if IS_WIN else (shutil.which("pwsh") or "pwsh")
        prefix = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; "
        argv = [exe, "-NoProfile", "-NonInteractive", "-Command", prefix + command]
    elif shell == "cmd":
        if not IS_WIN:
            raise ToolError("cmd 只在 Windows 上可用")
        argv = ["cmd", "/d", "/c", command]
    elif shell in ("sh", "bash"):
        argv = [shutil.which(shell) or "/bin/sh", "-c", command]
    else:
        raise ToolError("shell 只能是 auto / powershell / cmd / sh / bash")
    kwargs: dict[str, Any] = {}
    if IS_WIN:
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout, cwd=cwd or None,
                           stdin=subprocess.DEVNULL, **kwargs)
    except subprocess.TimeoutExpired as e:
        out = _decode(e.stdout or b"") + _decode(e.stderr or b"")
        raise ToolError(f"命令超時（{timeout} 秒）已終止。已有輸出：\n{_clip(out, 20000)}")
    except FileNotFoundError:
        raise ToolError(f"找不到命令解釋器：{argv[0]}")
    out = _decode(r.stdout)
    err = _decode(r.stderr)
    body = f"退出碼：{r.returncode}\n"
    if out:
        body += f"--- 標準輸出 ---\n{_clip(out)}\n"
    if err:
        body += f"--- 錯誤輸出 ---\n{_clip(err, 30000)}\n"
    return text(body)


def open_target(target: str) -> list[dict]:
    if IS_WIN:
        os.startfile(target)  # type: ignore[attr-defined]
    elif IS_MAC:
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return text(f"已打開：{target}")


def process_list(limit: int = 40) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    try:
        import psutil
        rows = []
        for pr in psutil.process_iter(["pid", "name", "memory_info", "username"]):
            try:
                mem = pr.info["memory_info"].rss if pr.info["memory_info"] else 0
                rows.append((mem, pr.info["pid"], pr.info["name"] or "", pr.info.get("username") or ""))
            except Exception:
                continue
        rows.sort(reverse=True)
        lines = [f"{pid}\t{mem / 2**20:.0f} MB\t{name}\t{user}" for mem, pid, name, user in rows[:limit]]
        return text("PID\t內存\t名稱\t用戶\n" + "\n".join(lines))
    except ImportError:
        cmd = ["tasklist", "/fo", "table"] if IS_WIN else ["ps", "aux", "--sort=-rss"] if not IS_MAC else ["ps", "aux", "-m"]
        r = subprocess.run(cmd, capture_output=True, timeout=20)
        return text("\n".join(_decode(r.stdout).splitlines()[: limit + 3]))


# ---------------------------------------------------------------- 螢幕 / 鼠標 / 鍵盤

_last_scale = {"fx": 1.0, "fy": 1.0, "left": 0, "top": 0}


def _wayland_grab():
    """Wayland 下 mss 截不到原生窗口，改用桌面自帶的截圖程序。返回 PIL 圖片，沒有可用程序返回 None。"""
    import tempfile
    from PIL import Image
    from .osinfo import wayland_screenshot_tools
    for tool in wayland_screenshot_tools():
        fd, path = tempfile.mkstemp(suffix=".png", prefix="rc-shot-")
        os.close(fd)
        argv = {"grim": ["grim", path],
                "gnome-screenshot": ["gnome-screenshot", "-f", path],
                "spectacle": ["spectacle", "-b", "-n", "-f", "-o", path]}[tool]
        try:
            subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            if os.path.getsize(path) > 0:
                with Image.open(path) as im:
                    return im.convert("RGB"), tool
        except Exception:
            pass
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    return None


def screenshot(max_width: int = 1600, quality: int = 70, monitor: int = 0) -> list[dict]:
    from .osinfo import IS_LINUX, MAC_SCREEN_HINT, WAYLAND_INPUT_HINT, is_wayland, mac_screen_capture_allowed
    img = None
    geom = None          # 圖片對應的螢幕區域（鼠標座標系）：left, top, width, height
    notes: list[str] = []
    if IS_LINUX and is_wayland():
        try:
            got = _wayland_grab()
        except ImportError:
            raise ToolError("截圖需要安裝 Pillow（pip install pillow）")
        if got is not None:
            img, used = got
            notes.append(f"Wayland 桌面，用 {used} 截圖；有縮放時鼠標座標可能有偏差。{WAYLAND_INPUT_HINT}")
        else:
            notes.append("Wayland 桌面且沒有 grim / gnome-screenshot / spectacle，下面的圖可能是黑的或缺窗口。"
                         + WAYLAND_INPUT_HINT)
    if img is None:
        try:
            import mss
            from PIL import Image
            with mss.mss() as sct:
                mons = sct.monitors
                idx = monitor if 0 <= monitor < len(mons) else 0
                mon = mons[idx]
                shot = sct.grab(mon)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                # macOS 高清屏：圖片是物理像素（常是 2 倍），鼠標用的是「點」，所以按 monitor 的寬高換算
                geom = (int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"]))
        except ImportError:
            try:
                from PIL import ImageGrab
                img = ImageGrab.grab(all_screens=(monitor == 0))
            except ImportError:
                raise ToolError("截圖需要安裝 Pillow（pip install pillow）")
            except Exception as e:
                raise ToolError(f"截圖失敗（可能沒有圖形桌面或未登錄）：{e}")
        except Exception as e:
            raise ToolError(f"截圖失敗（可能沒有圖形桌面或未登錄）：{e}")
    w, h = img.size
    if geom is None:
        lw, lh = w, h
        try:  # 拿不到 monitor 信息時，用鼠標座標系的螢幕大小換算（macOS 高清屏）
            pg = _pyautogui()
            sw, sh = pg.size()
            if IS_MAC and sw and abs(w / sw - round(w / sw)) < 0.05 and round(w / sw) >= 2:
                lw, lh = sw, sh
        except (ToolError, Exception):
            pass
        geom = (0, 0, lw, lh)
    max_width = max(320, min(int(max_width), 3840))
    if w > max_width:
        img = img.resize((max_width, int(h * max_width / w)))
    iw, ih = img.size
    _last_scale.update(fx=geom[2] / iw, fy=geom[3] / ih, left=geom[0], top=geom[1])
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=max(20, min(int(quality), 95)))
    note = (f"螢幕 {geom[2]}x{geom[3]}（鼠標座標），截圖原始 {w}x{h}，圖片 {iw}x{ih}。"
            f"用 mouse 工具時，如果座標取自這張圖，請傳 from_screenshot=true，會自動換算成螢幕座標。")
    if IS_MAC and mac_screen_capture_allowed() is False:
        notes.append(MAC_SCREEN_HINT)
    if notes:
        note += "\n注意：" + "\n".join(notes)
    return [{"type": "image", "data": base64.b64encode(buf.getvalue()).decode(), "mimeType": "image/jpeg"},
            {"type": "text", "text": note}]


_KEY_ALIASES = {
    "control": "ctrl", "return": "enter", "escape": "esc", "del": "delete", "opt": "alt",
    "pgup": "pageup", "pgdn": "pagedown", "arrowup": "up", "arrowdown": "down",
    "arrowleft": "left", "arrowright": "right",
}


def _key(k: str) -> str:
    """統一鍵名：cmd / command / meta / super / win 在 macOS 是 command，在 Windows / Linux 是 win 鍵。"""
    k = str(k).strip().lower()
    if k in ("cmd", "command", "meta", "super", "win", "windows"):
        return "command" if IS_MAC else "win"
    if k == "option":
        return "option" if IS_MAC else "alt"
    return _KEY_ALIASES.get(k, k)


def _pyautogui():
    try:
        import pyautogui
    except ImportError:
        raise ToolError("鼠標鍵盤需要安裝 pyautogui（pip install pyautogui）")
    except (Exception, SystemExit) as e:  # pyautogui 在缺依賴時會調用 sys.exit
        raise ToolError(f"無法使用鼠標鍵盤（可能沒有圖形桌面或缺依賴）：{e}")
    pyautogui.FAILSAFE = True  # 你把鼠標甩到螢幕左上角可以緊急停止
    return pyautogui


def _input_ready():
    """鍵鼠操作前的檢查：macOS 沒有「輔助功能」權限時系統會默默忽略，直接告訴智能體。"""
    pg = _pyautogui()
    if IS_MAC:
        from .osinfo import MAC_AX_HINT, mac_accessibility_allowed
        if mac_accessibility_allowed() is False:
            raise ToolError(MAC_AX_HINT)
    return pg


def _input_note() -> str:
    from .osinfo import WAYLAND_INPUT_HINT, is_wayland
    return ("\n注意：" + WAYLAND_INPUT_HINT) if is_wayland() else ""


def mouse(action: str, x: float | None = None, y: float | None = None, to_x: float | None = None,
          to_y: float | None = None, amount: int = 0, button: str = "left",
          from_screenshot: bool = False) -> list[dict]:
    pg = _input_ready()
    sc = _last_scale

    def cx(v):
        if v is None:
            return None
        return int(round(sc["left"] + float(v) * sc["fx"])) if from_screenshot else int(round(float(v)))

    def cy(v):
        if v is None:
            return None
        return int(round(sc["top"] + float(v) * sc["fy"])) if from_screenshot else int(round(float(v)))

    x, y, to_x, to_y = cx(x), cy(y), cx(to_x), cy(to_y)
    if action == "position":
        px, py = pg.position()
        return text(f"鼠標當前位置：{px},{py}")
    if action == "move":
        pg.moveTo(x, y, duration=0.15)
    elif action == "click":
        pg.click(x, y, button=button)
    elif action == "double_click":
        pg.doubleClick(x, y, button=button)
    elif action == "right_click":
        pg.click(x, y, button="right")
    elif action == "drag":
        if None in (x, y, to_x, to_y):
            raise ToolError("drag 需要 x, y, to_x, to_y")
        pg.moveTo(x, y)
        pg.dragTo(to_x, to_y, duration=0.4, button=button)
    elif action == "scroll":
        pg.scroll(int(amount), x=x, y=y)
    else:
        raise ToolError("action 只能是 move / click / double_click / right_click / drag / scroll / position")
    return text(f"已執行鼠標 {action}" + (f" 於 {x},{y}" if x is not None else "") + _input_note())


def keyboard(action: str, text_value: str = "", keys: list[str] | None = None) -> list[dict]:
    pg = _input_ready()
    keys = [_key(k) for k in keys] if keys else keys
    if action == "type":
        if text_value.isascii():
            pg.write(text_value, interval=0.01)
        else:  # 中文等非 ASCII：用剪貼板粘貼
            old = None
            try:
                old = _clip_get()
            except Exception:
                pass
            _clip_set(text_value)
            pg.hotkey("command" if IS_MAC else "ctrl", "v")
            if old is not None:
                import time
                time.sleep(0.3)
                try:
                    _clip_set(old)
                except Exception:
                    pass
        return text(f"已輸入 {len(text_value)} 個字" + _input_note())
    if action == "press":
        if not keys:
            raise ToolError("press 需要 keys，例如 [\"enter\"]")
        for key in keys:
            pg.press(key)
        return text(f"已按鍵：{' '.join(keys)}" + _input_note())
    if action == "hotkey":
        if not keys:
            raise ToolError("hotkey 需要 keys，例如 [\"ctrl\", \"s\"]")
        pg.hotkey(*keys)
        return text(f"已按組合鍵：{'+'.join(keys)}" + _input_note())
    raise ToolError("action 只能是 type / press / hotkey")


# ---------------------------------------------------------------- 剪貼板

def _clip_get() -> str:
    try:
        import pyperclip
        return pyperclip.paste()
    except Exception:  # 沒裝或找不到剪貼板機制，退回系統命令
        pass
    if IS_WIN:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-Clipboard -Raw"],
                           capture_output=True, timeout=10, creationflags=0x08000000)
        return _decode(r.stdout).rstrip("\r\n")
    if IS_MAC:
        return _decode(subprocess.run(["pbpaste"], capture_output=True, timeout=10).stdout)
    for cmd in (["wl-paste", "-n"], ["xclip", "-selection", "clipboard", "-o"]):
        if shutil.which(cmd[0]):
            return _decode(subprocess.run(cmd, capture_output=True, timeout=10).stdout)
    raise ToolError("沒有可用的剪貼板工具（可安裝 pyperclip）")


def _clip_set(value: str) -> None:
    try:
        import pyperclip
        pyperclip.copy(value)
        return
    except Exception:
        pass
    if IS_WIN:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "$in=[Console]::In.ReadToEnd(); Set-Clipboard -Value $in"],
                       input=value.encode("utf-8"), timeout=10, creationflags=0x08000000)
        return
    if IS_MAC:
        subprocess.run(["pbcopy"], input=value.encode("utf-8"), timeout=10)
        return
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(cmd[0]):
            subprocess.run(cmd, input=value.encode("utf-8"), timeout=10)
            return
    raise ToolError("沒有可用的剪貼板工具（可安裝 pyperclip）")


def clipboard_get() -> list[dict]:
    return text(_clip_get())


def clipboard_set(value: str) -> list[dict]:
    _clip_set(value)
    return text(f"已寫入剪貼板（{len(value)} 字）")


# ---------------------------------------------------------------- 註冊表

def builtin_tools(policy: dict) -> list[Tool]:
    max_read = int(policy.get("max_read_bytes", 5_000_000))
    max_timeout = int(policy.get("command_timeout_sec", 120))
    return [
        Tool("system_info", "查看這台電腦的基本信息：系統、用戶、磁盤、螢幕尺寸、哪些能力可用。",
             _schema({}), "read", system_info, title="電腦信息"),
        Tool("list_dir", "列出目錄內容。Windows 路徑如 D:\\\\work，也可用 ~ 表示家目錄。",
             _schema({"path": {"type": "string", "description": "目錄路徑"},
                      "limit": {"type": "integer", "description": "最多列出多少項，默認 300"}}, ["path"]),
             "read", list_dir, path_args=["path"], title="列目錄"),
        Tool("read_file", "讀取文件。文本直接返回；圖片返回圖片；其他二進制返回 base64。",
             _schema({"path": {"type": "string"},
                      "max_bytes": {"type": "integer", "description": "最多讀取字節數，默認 1000000"},
                      "as_base64": {"type": "boolean"}}, ["path"]),
             "read", lambda **a: read_file(_limit=max_read, **a), path_args=["path"], title="讀文件"),
        Tool("write_file", "寫入文件（覆蓋或追加）。默認需要你在手機/電腦上確認。",
             _schema({"path": {"type": "string"},
                      "content": {"type": "string", "description": "文本內容"},
                      "content_base64": {"type": "string", "description": "二進制內容（base64），與 content 二選一"},
                      "mode": {"type": "string", "enum": ["overwrite", "append"]},
                      "create_dirs": {"type": "boolean"},
                      "encoding": {"type": "string"}}, ["path"]),
             "write", write_file, path_args=["path"], title="寫文件"),
        Tool("make_dir", "新建目錄（含上級目錄）。",
             _schema({"path": {"type": "string"}}, ["path"]), "write", make_dir, path_args=["path"],
             title="建目錄"),
        Tool("run_command", "在這台電腦上執行命令並返回輸出。Windows 默認 PowerShell。默認需要你確認。",
             _schema({"command": {"type": "string"},
                      "shell": {"type": "string", "enum": ["auto", "powershell", "cmd", "sh", "bash"]},
                      "cwd": {"type": "string", "description": "工作目錄"},
                      "timeout_sec": {"type": "integer", "description": f"超時秒數，最多 {max_timeout}"}},
                     ["command"]),
             "exec", lambda **a: run_command(_max_timeout=max_timeout, **a), command_arg="command",
             title="執行命令"),
        Tool("open_target", "用系統默認方式打開文件、程序或網址。默認需要你確認。",
             _schema({"target": {"type": "string", "description": "文件路徑、程序或 https 網址"}}, ["target"]),
             "launch", open_target, path_args=["target"], title="打開"),
        Tool("process_list", "列出佔用內存最多的進程。",
             _schema({"limit": {"type": "integer"}}), "read", process_list, title="進程列表"),
        Tool("screenshot", "截取螢幕畫面（JPEG）。返回圖片和縮放比例。",
             _schema({"max_width": {"type": "integer", "description": "圖片最大寬度，默認 1600"},
                      "quality": {"type": "integer", "description": "JPEG 質量 20-95，默認 70"},
                      "monitor": {"type": "integer", "description": "0 = 全部螢幕，1 = 第一個螢幕…"}}),
             "read", screenshot, title="截圖"),
        Tool("mouse", "控制鼠標：move / click / double_click / right_click / drag / scroll / position。"
             "座標是螢幕真實像素；若取自 screenshot 的圖片，請加 from_screenshot=true。",
             _schema({"action": {"type": "string",
                                 "enum": ["move", "click", "double_click", "right_click", "drag", "scroll", "position"]},
                      "x": {"type": "number"}, "y": {"type": "number"},
                      "to_x": {"type": "number"}, "to_y": {"type": "number"},
                      "amount": {"type": "integer", "description": "scroll 的格數，正數向上"},
                      "button": {"type": "string", "enum": ["left", "right", "middle"]},
                      "from_screenshot": {"type": "boolean"}}, ["action"]),
             "input", mouse, title="鼠標"),
        Tool("keyboard", "控制鍵盤：type 輸入文字（支持中文），press 按鍵，hotkey 組合鍵。"
             "macOS 的複製粘貼等用 command（可寫 cmd），Windows / Linux 用 ctrl；先用 system_info 看是哪個系統。",
             _schema({"action": {"type": "string", "enum": ["type", "press", "hotkey"]},
                      "text": {"type": "string"},
                      "keys": {"type": "array", "items": {"type": "string"},
                               "description": "例如 [\"enter\"] 或 [\"ctrl\", \"s\"]"}}, ["action"]),
             "input", lambda action, text="", keys=None: keyboard(action, text, keys), title="鍵盤"),
        Tool("clipboard_get", "讀取剪貼板文字。", _schema({}), "read", clipboard_get, title="讀剪貼板"),
        Tool("clipboard_set", "寫入剪貼板文字。", _schema({"text": {"type": "string"}}, ["text"]),
             "input", lambda text: clipboard_set(text), title="寫剪貼板"),
    ]
