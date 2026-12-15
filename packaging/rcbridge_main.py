"""遠控橋獨立程序（PyInstaller 打包）的入口。

和 `python -m rcontrol` 完全一樣，只多做三件打包版才需要的事：
1. Linux：PyInstaller 啟動器為了讓程序找到自帶的庫，改了 LD_LIBRARY_PATH。本進程的庫已經載入完，
   這裡把它恢復成原值，免得我們啟動的系統程序（xclip、xdg-open、用戶的命令）載入到打包的庫而出錯。
2. Windows 的無窗口版（rcontrolw.exe）沒有 stdout/stderr，指向空設備，避免打印時出錯。
3. `rcontrol --selftest`：檢查打包進去的組件都能載入（構建後冒煙測試用）。
"""
import os
import sys


def _fix_env() -> None:
    if not getattr(sys, "frozen", False):
        return
    if sys.platform.startswith("linux"):
        orig = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig is not None:
            os.environ["LD_LIBRARY_PATH"] = orig
        else:
            os.environ.pop("LD_LIBRARY_PATH", None)
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        elif sys.platform == "win32":
            # 和 rcontrol.cli 一樣統一用 UTF-8 輸出（英文版 Windows 的控制台是 cp1252，打印中文會報錯）
            try:
                getattr(sys, name).reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def _selftest() -> int:
    import platform
    ok = True
    gui = sys.platform in ("win32", "darwin") or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    print(f"遠控橋 {__import__('rcontrol').__version__}  Python {platform.python_version()}  "
          f"{platform.system()} {platform.machine()}  frozen={getattr(sys, 'frozen', False)}")
    mods = ["rcontrol.cli", "rcontrol.host", "rcontrol.relay", "rcontrol.localui", "rcontrol.tools",
            "rcontrol.webui", "rcontrol.setupui", "aiohttp", "certifi", "PIL.Image", "mss", "psutil", "pyperclip"]
    disp = ["pyautogui", "pystray"]
    for m in mods + (disp if gui else []):
        try:
            __import__(m)
            print(f"  ok   {m}")
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"  FAIL {m}: {type(e).__name__}: {e}")
    if not gui:
        print("  skip pyautogui, pystray（沒有圖形桌面）")
    try:
        import certifi
        assert os.path.isfile(certifi.where())
        print("  ok   certifi 證書文件")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"  FAIL certifi 證書文件: {e}")
    try:
        import tkinter
        r = tkinter.Tcl()
        print(f"  ok   tkinter（Tcl {r.eval('info patchlevel')}）")
        if gui:
            root = tkinter.Tk()
            root.withdraw()
            root.update()
            fs = ""
            if sys.platform.startswith("linux"):
                try:
                    fs = root.tk.eval("::tk::pkgconfig get fontsystem")
                except Exception:  # noqa: BLE001
                    fs = "x11"
            root.destroy()
            print("  ok   tkinter 窗口")
            if sys.platform.startswith("linux"):
                if fs == "xft":
                    print("  ok   Tk 字體系統 xft（能顯示中文）")
                else:
                    ok = False
                    print(f"  FAIL Tk 字體系統是 {fs or '未知'}，不是 xft：彈窗裡的中文會顯示成 \\uXXXX")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"  FAIL tkinter: {type(e).__name__}: {e}")
    if gui:
        try:
            import pystray
            print(f"  ok   托盤後端 {pystray.Icon.__module__}")
        except Exception as e:  # noqa: BLE001
            print(f"  warn 托盤: {e}")
    print("自檢通過" if ok else "自檢失敗")
    return 0 if ok else 1


def main() -> None:
    _fix_env()
    if sys.argv[1:2] == ["--selftest"]:
        sys.exit(_selftest())
    from rcontrol.cli import main as cli_main
    cli_main()


if __name__ == "__main__":
    main()
