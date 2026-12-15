"""配對窗口：給不用命令行的人輸入配對碼。

rcontrol host pair-gui [--relay https://relay.example.com]
退出碼：0 已連接；2 以後再說（關掉窗口）；1 出錯（比如沒有桌面或沒有 tkinter）。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

from .config import read_json
from .pairing import PairError, check_relay_url, pair_host
from .security import normalize_code

FONT = ("Microsoft YaHei UI", 11) if sys.platform == "win32" else ("PingFang SC", 13) if sys.platform == "darwin" else ("Noto Sans CJK SC", 11)


def _relay_for(home: Path, relay: str) -> str:
    cfg = read_json(home / "config.json", {}) or {}
    return relay or cfg.get("preset_relay") or cfg.get("relay_url") or ""


def disconnect_hint() -> str:
    if sys.platform == "win32":
        return "點紅色提示條或右下角托盤圖標上的「斷開」，或雙擊桌面上的「斷開遠程控制」。"
    if sys.platform == "darwin":
        return "點紅色提示條上的「斷開」，或雙擊桌面上的「斷開遠程控制」。"
    return "點紅色提示條上的「斷開」，或運行 rcontrol host pause。"


def run_pair_window(home: Path, relay: str = "", insecure: bool = False) -> int:
    cfg = read_json(home / "config.json", None)
    if cfg is None:
        print("請先運行 rcontrol host init", file=sys.stderr)
        return 1
    relay = _relay_for(home, relay)
    try:
        relay = check_relay_url(relay, insecure) if relay else ""
    except PairError as e:
        print(str(e), file=sys.stderr)
        return 1
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as e:
        print(f"打不開窗口（{e}）。請改用：rcontrol host pair --relay {relay or '中繼地址'} --code 配對碼", file=sys.stderr)
        return 1

    result = {"code": 2}
    root.title("遠控橋 · 連接遠程控制")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    try:
        root.option_add("*Font", FONT)
    except Exception:
        pass
    frame = tk.Frame(root, padx=24, pady=20)
    frame.pack(fill="both", expand=True)

    def clear():
        for w in frame.winfo_children():
            w.destroy()

    def page_form(error: str = ""):
        clear()
        tk.Label(frame, text="輸入對方給你的配對碼", font=(FONT[0], FONT[1] + 4, "bold")).pack(anchor="w")
        tk.Label(frame, justify="left", wraplength=420, fg="#444",
                 text="連上以後，對方授權的智能體可以遠程操作這台電腦。"
                      "寫文件、運行命令這類操作每次都會彈窗，你點「批准」才會執行。").pack(anchor="w", pady=(6, 14))
        tk.Label(frame, text="這台電腦的名字").pack(anchor="w")
        name_var = tk.StringVar(value=(read_json(home / "config.json", {}) or {}).get("name", ""))
        tk.Entry(frame, textvariable=name_var, width=36).pack(anchor="w", pady=(2, 10))
        tk.Label(frame, text="配對碼（例如 ABCD-EFGH-JKLM）").pack(anchor="w")
        code_var = tk.StringVar()
        code_entry = tk.Entry(frame, textvariable=code_var, width=36, font=(FONT[0], FONT[1] + 3))
        code_entry.pack(anchor="w", pady=(2, 6))
        relay_var = tk.StringVar(value=relay)
        if relay:
            tk.Label(frame, text=f"中繼：{relay.split('://', 1)[-1]}", fg="#888").pack(anchor="w")
        else:
            tk.Label(frame, text="中繼地址（例如 https://relay.example.com）").pack(anchor="w", pady=(6, 0))
            tk.Entry(frame, textvariable=relay_var, width=36).pack(anchor="w", pady=(2, 6))
        status = tk.Label(frame, text=error, fg="#c62828", wraplength=420, justify="left")
        status.pack(anchor="w", pady=(6, 0))
        btns = tk.Frame(frame)
        btns.pack(anchor="e", pady=(14, 0))
        later = tk.Button(btns, text="以後再說", width=10, command=root.destroy)
        later.pack(side="left", padx=(0, 8))
        go = tk.Button(btns, text="連接", width=10, default="active")
        go.pack(side="left")

        def submit(_e=None):
            code = normalize_code(code_var.get())
            if len(code.replace("-", "")) != 12:
                status.config(text="配對碼是 12 位字母和數字，請再核對一下。", fg="#c62828")
                return
            go.config(state="disabled")
            later.config(state="disabled")
            status.config(text="正在連接……", fg="#555")

            def work():
                try:
                    r = pair_host(home, relay_var.get(), code, name_var.get(), insecure)
                    root.after(0, lambda: page_done(r))
                except PairError as e:
                    msg = str(e)
                    root.after(0, lambda: page_form(msg))
            threading.Thread(target=work, daemon=True).start()

        go.config(command=submit)
        code_entry.bind("<Return>", submit)
        code_entry.focus_set()

    def page_done(r: dict):
        result["code"] = 0
        clear()
        tk.Label(frame, text="已連接，這台電腦現在可以被遠程控制", fg="#2e7d32",
                 font=(FONT[0], FONT[1] + 4, "bold")).pack(anchor="w")
        tk.Label(frame, justify="left", wraplength=440, text=(
            f"名字：{r['host_name']}　中繼：{r['relay'].split('://', 1)[-1]}\n\n"
            "有人操作時，屏幕頂部會出現紅色提示條。\n"
            "寫文件、運行命令這類操作會彈窗，你不點「批准」就不會執行。\n\n"
            "隨時斷開：" + disconnect_hint())).pack(anchor="w", pady=(10, 0))
        ok = tk.Button(frame, text="完成", width=10, default="active", command=root.destroy)
        ok.pack(anchor="e", pady=(16, 0))
        ok.focus_set()
        root.bind("<Return>", lambda _e: root.destroy())

    page_form()
    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    root.geometry(f"+{max(0, (root.winfo_screenwidth() - w) // 2)}+{max(0, (root.winfo_screenheight() - h) // 3)}")
    root.after(800, lambda: root.attributes("-topmost", False))
    root.mainloop()
    return result["code"]
