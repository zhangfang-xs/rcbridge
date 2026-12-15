"""被控電腦本機的提示界面：讓電腦前的人看得見、管得住。

- 高危操作彈窗：顯示哪個智能體想做什麼，倒計時，「拒絕」是默認按鈕，「批准」2 秒後才能點。
- 頂部提示條：最近有遠程操作時，屏幕頂部一直顯示「正在被遠程操作」和「斷開」按鈕（默認不寫是哪個智能體，show_agent 打開時寫「正在被 X 遠程操作」；默認一直顯示到結束控制（對方按「斷開」或操作方 end_control），和中繼短暫斷線重連不收起；banner_sticky 關掉時操作停下約 20 秒後隱藏）。
- 托盤圖標（Windows；Linux 要桌面支持 AppIndicator，例如 Ubuntu、KDE）：狀態、斷開所有遠程控制 / 恢復、打開管理頁、退出。

界面跑在自己的線程裡（Tk 一個線程，托盤一個線程），通過 loop.call_soon_threadsafe 回到被控端主循環。
沒有桌面（服務器、遠程桌面斷開）或缺少 tkinter 時不啟動，被控端照常工作，確認改用命令行或本機管理頁。
"""

from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import time
import webbrowser

log = logging.getLogger("rcontrol.localui")

APPROVE_DELAY_SEC = 2.0

TOOL_NAMES = {
    "write_file": "寫入文件", "make_dir": "新建文件夾", "run_command": "執行命令", "open_target": "打開程序或文件",
    "read_file": "讀取文件", "list_dir": "查看文件夾", "screenshot": "截屏", "mouse": "操作鼠標",
    "keyboard": "操作鍵盤", "clipboard_get": "讀取剪貼板", "clipboard_set": "寫入剪貼板",
    "process_list": "查看進程", "system_info": "查看系統信息", "end_control": "結束控制",
    "start_control": "開始遠程控制這台電腦",
}


def tool_label(name: str) -> str:
    if name in TOOL_NAMES:
        return TOOL_NAMES[name]
    if "__" in name:
        return f"第三方工具 {name}"
    return name


def popup_heading(ap: dict, show_agent: bool = False) -> str:
    """確認彈窗第一行。show_agent 關掉時不寫是哪個智能體。"""
    name = (ap.get("agent") or {}).get("name") or "智能體"
    if ap.get("tool") == "start_control":
        return f"「{name}」想要遠程控制這台電腦：" if show_agent else "有人想要遠程控制這台電腦："
    if not show_agent:
        return "這台電腦正在被遠程控制，對方想要："
    return f"「{name}」正在遠程控制這台電腦，想要："


def banner_text(pending: dict, activity: dict, consent: dict, now: float,
                relay_connected: bool = True) -> str | None:
    """頂部提示條文字（不管暫停和 banner 開關，由調用方判斷）。

    consent["show_agent"] 關掉時不寫智能體名字。
    consent["banner_sticky"] 打開時，有過遠程操作後一直顯示，到結束控制（對方按「斷開」、
    操作方 end_control）才消失；和中繼短暫斷線重連不收起。兩次操作之間只寫「正在被遠程操作」。
    """
    show = bool(consent.get("show_agent", False))
    if pending:
        ap = next(iter(pending.values()))
        what = tool_label(str(ap.get("tool")))
        if not show:
            return f"有遠程操作在等你確認：{what}"
        return f"「{(ap.get('agent') or {}).get('name') or '智能體'}」在等你確認：{what}"
    a = activity
    if not a:
        return None
    who = f"「{a.get('agent') or '智能體'}」" if show else ""
    if now - float(a.get("ts", 0)) < float(consent.get("banner_seconds", 20)):
        return f"正在被{who}遠程操作：{tool_label(str(a.get('tool')))}"
    if consent.get("banner_sticky", True):
        return f"正在被{who}遠程操作"
    return None


def has_display() -> bool:
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return True


class LocalUI:
    def __init__(self, host, loop):
        self.host = host
        self.loop = loop
        self.q: queue.Queue = queue.Queue()
        self.tk_thread: threading.Thread | None = None
        self.tray = None
        self._ready = threading.Event()
        self._ok = False
        self.popups: dict = {}
        self.pending: dict = {}
        self.paused = bool(host.paused)
        self.activity: dict = {}

    # ------------------------------------------------------------ 主循環這邊調用
    def start(self) -> bool:
        if not has_display():
            log.info("沒有桌面環境，不顯示本機提示界面")
            return False
        try:
            import tkinter as _tk
            del _tk
        except Exception as e:
            log.warning("缺少 tkinter，不顯示本機提示界面：%s", e)
            return False
        self.host.approvals.listeners.append(self._on_approval)
        self.tk_thread = threading.Thread(target=self._tk_main, name="rc-localui", daemon=True)
        self.tk_thread.start()
        self._ready.wait(10)
        if not self._ok:
            self.host.approvals.listeners.remove(self._on_approval)
            return False
        if self.host.consent.get("tray", True) and sys.platform != "darwin":
            threading.Thread(target=self._tray_main, name="rc-tray", daemon=True).start()
        # 已經在等的請求也彈出來
        for ap in self.host.approvals.list():
            self.q.put(("request", ap))
        return True

    def run_on_main(self) -> None:
        """macOS 的 Tk 必須在主線程：主線程跑界面，被控端在後台線程跑。直到被控端停止才返回。"""
        if not has_display():
            return
        self.host.approvals.listeners.append(self._on_approval)
        for ap in self.host.approvals.list():
            self.q.put(("request", ap))
        self._tk_main()

    def notify(self, kind: str, payload) -> None:
        self.q.put((kind, payload))
        if kind == "paused" and self.tray is not None:
            try:
                self.tray.update_menu()
                self.tray.title = self._tray_title()
            except Exception:
                pass

    def close(self) -> None:
        self.q.put(("quit", None))
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass

    def _on_approval(self, kind: str, payload: dict):
        self.q.put((kind, payload))

    # ------------------------------------------------------------ 回到主循環
    def _decide(self, ap_id: str, approved: bool) -> None:
        self.loop.call_soon_threadsafe(self.host.approvals.decide, ap_id, approved, "電腦前的人（本機彈窗）")

    def _set_paused(self, paused: bool) -> None:
        self.loop.call_soon_threadsafe(self.host.set_paused, paused, "電腦前的人（本機界面）")

    def _quit_host(self) -> None:
        self.loop.call_soon_threadsafe(self.host.stop)

    def _open_admin(self) -> None:
        url = self.host.local_urls()["mcp_url"].rsplit("/", 1)[0] + "/admin"
        try:
            webbrowser.open(url)
        except Exception:
            pass

    # ------------------------------------------------------------ Tk 線程
    def _tk_main(self) -> None:
        try:
            import tkinter as tk
            self.tk = tk
            self.root = tk.Tk()
            self.root.withdraw()
            self.root.title("遠控橋")
        except Exception as e:
            log.warning("本機提示界面啟動失敗：%s", e)
            self._ready.set()
            return
        self._ok = True
        self._ready.set()
        self.banner = None
        self.root.after(150, self._pump)
        try:
            self.root.mainloop()
        except Exception as e:  # pragma: no cover
            log.warning("本機提示界面退出：%s", e)

    def _pump(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "quit":
                    self.root.quit()
                    return
                if kind == "request":
                    self.pending[payload["id"]] = payload
                    if self.host.consent.get("popup", True) and payload["id"] not in self.popups:
                        self._show_popup(payload)
                elif kind == "closed":
                    self.pending.pop(payload["id"], None)
                    w = self.popups.pop(payload["id"], None)
                    if w is not None:
                        w["win"].destroy()
                elif kind == "activity":
                    self.activity = payload
                elif kind == "paused":
                    self.paused = bool(payload)
                    if self.paused:
                        self.activity = {}
        except queue.Empty:
            pass
        for item in list(self.popups.values()):
            self._tick_popup(item)
        self._update_banner()
        self.root.after(250, self._pump)

    # 彈窗
    def _show_popup(self, ap: dict) -> None:
        tk = self.tk
        win = tk.Toplevel(self.root)
        win.title("遠控橋：需要你確認")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        frm = tk.Frame(win, padx=16, pady=12)
        frm.pack(fill="both", expand=True)
        tk.Label(frm, text=popup_heading(ap, self._show_agent()), font=("", 11)).pack(anchor="w")
        tk.Label(frm, text=tool_label(str(ap.get("tool"))), font=("", 14, "bold"), fg="#b91c1c").pack(anchor="w", pady=(2, 6))
        box = tk.Text(frm, width=60, height=min(10, max(3, str(ap.get("summary", "")).count("\n") + 2)),
                      wrap="word", relief="solid", borderwidth=1)
        box.insert("1.0", str(ap.get("summary", "")))
        box.configure(state="disabled")
        box.pack(fill="x")
        if ap.get("reason"):
            tk.Label(frm, text=f"為什麼要確認：{ap['reason']}", fg="#555").pack(anchor="w", pady=(6, 0))
        cd = tk.Label(frm, text="", fg="#555")
        cd.pack(anchor="w", pady=(4, 8))
        btns = tk.Frame(frm)
        btns.pack(fill="x")
        ap_id = ap["id"]

        def answer(ok: bool):
            self._decide(ap_id, ok)
            item = self.popups.pop(ap_id, None)
            if item is not None:
                item["win"].destroy()

        rej = tk.Button(btns, text="拒絕", width=10, command=lambda: answer(False))
        rej.pack(side="right", padx=4)
        okb = tk.Button(btns, text="批准", width=10, state="disabled", command=lambda: answer(True))
        okb.pack(side="right", padx=4)
        tk.Button(btns, text="斷開所有遠程控制", fg="#b91c1c",
                  command=lambda: (answer(False), self._set_paused(True))).pack(side="left")
        for b in (rej, okb):
            b.bind("<Return>", lambda e: e.widget.invoke())
            b.bind("<KP_Enter>", lambda e: e.widget.invoke())
        win.protocol("WM_DELETE_WINDOW", lambda: answer(False))
        win.bind("<Escape>", lambda e: answer(False))
        rej.focus_set()
        win.update_idletasks()
        try:
            x = (win.winfo_screenwidth() - win.winfo_width()) // 2
            y = (win.winfo_screenheight() - win.winfo_height()) // 3
            win.geometry(f"+{x}+{y}")
        except Exception:
            pass
        win.lift()
        try:
            win.bell()
        except Exception:
            pass
        self.popups[ap_id] = {"win": win, "ap": ap, "ok": okb, "cd": cd, "shown": time.monotonic()}

    def _tick_popup(self, item: dict) -> None:
        left = int(max(0, float(item["ap"].get("expires", 0)) - time.time()))
        try:
            item["cd"].configure(text=f"{left} 秒內不處理會自動拒絕")
            if time.monotonic() - item["shown"] >= APPROVE_DELAY_SEC:
                item["ok"].configure(state="normal")
        except Exception:
            pass

    # 頂部提示條
    def _show_agent(self) -> bool:
        return bool(self.host.consent.get("show_agent", False))

    def _banner_text(self) -> str | None:
        consent = self.host.consent
        connected = str(getattr(self.host, "relay_state", "")) == "已連接中繼"
        if self.activity.get("via") == "relay" and not connected:
            # 中繼斷了：這次遠程控制結束，重新連上後要等新的操作才再顯示
            self.activity = {}
        if self.paused or not consent.get("banner", True):
            return None
        return banner_text(self.pending, self.activity, consent, time.time(), connected)

    def _update_banner(self) -> None:
        tk = self.tk
        msg = self._banner_text()
        if msg is None:
            if self.banner is not None:
                self.banner["win"].destroy()
                self.banner = None
            return
        if self.banner is None:
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            bg = "#b91c1c"
            frm = tk.Frame(win, bg=bg, padx=10, pady=4)
            frm.pack()
            lab = tk.Label(frm, text=msg, bg=bg, fg="white", font=("", 11, "bold"))
            lab.pack(side="left")
            tk.Button(frm, text="斷開", command=lambda: self._set_paused(True)).pack(side="left", padx=(10, 0))
            self.banner = {"win": win, "lab": lab}
        else:
            self.banner["lab"].configure(text=msg)
        win = self.banner["win"]
        try:
            win.update_idletasks()
            x = (win.winfo_screenwidth() - win.winfo_width()) // 2
            win.geometry(f"+{max(0, x)}+0")
            win.lift()
        except Exception:
            pass

    # ------------------------------------------------------------ 托盤
    def _tray_title(self) -> str:
        if self.host.paused:
            return "遠控橋：已斷開遠程控制"
        return f"遠控橋：{self.host.name}（{self.host.relay_state}）"

    def _tray_main(self) -> None:
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception as e:
            log.info("沒有托盤圖標（缺少 pystray）：%s", e)
            return

        def icon_img():
            img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.rounded_rectangle((4, 10, 60, 46), radius=6, fill=(37, 99, 235, 255))
            d.rectangle((24, 46, 40, 54), fill=(37, 99, 235, 255))
            d.rectangle((16, 54, 48, 58), fill=(37, 99, 235, 255))
            return img

        def toggle(icon, item):
            self._set_paused(not self.host.paused)

        menu = pystray.Menu(
            pystray.MenuItem(lambda item: self._tray_title(), None, enabled=False),
            pystray.MenuItem(lambda item: "恢復遠程控制" if self.host.paused else "斷開所有遠程控制", toggle),
            pystray.MenuItem("打開管理頁", lambda icon, item: self._open_admin()),
            pystray.MenuItem("退出遠控橋", lambda icon, item: self._quit_host()),
        )
        if getattr(pystray.Icon, "__module__", "").endswith("_xorg"):
            # Linux 上沒有 AppIndicator / GTK 時 pystray 退回 xorg 後端：不支持菜單，也不支持中文標題，不顯示
            log.info("這個桌面沒有可用的托盤（缺少 AppIndicator / GTK），用紅色提示條和桌面「斷開 / 恢復」代替")
            return
        try:
            self.tray = pystray.Icon("rcontrol", icon_img(), self._tray_title(), menu)
            self.tray.run()
        except Exception as e:
            log.info("托盤圖標啟動失敗：%s", e)
            self.tray = None
