# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 配置：由 scripts/build-standalone.py 調用，不要直接改輸出目錄。
# 產物（onedir，不用 onefile：啟動快、殺毒軟件誤報少、macOS 簽名更穩）：
#   Windows：app/rcontrol.exe（命令行）+ app/rcontrolw.exe（無黑窗口，給快捷方式和開機自啟）+ app/_internal/
#   macOS：  app/RCBridge.app（顯示名「遠控橋」，可執行文件 Contents/MacOS/rcontrol）
#   Linux：  app/rcontrol + app/_internal/
import os
import sys
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
VERSION = os.environ.get("RC_VERSION", "0.0.0")

hidden = collect_submodules("rcontrol") + ["PIL.ImageTk", "PIL._tkinter_finder", "pystray._base", "pystray._util"]
# pystray 運行時按系統選後端；import pystray 在沒有桌面的構建機上會失敗，所以後端逐個寫出來
if sys.platform == "win32":
    hidden += ["pystray._win32", "pystray._util.win32"]
elif sys.platform == "darwin":
    hidden += ["pystray._darwin"]
else:
    # 打包版用不了系統的 PyGObject，Linux 上托盤只有 xorg 後端（被控端會自動跳過它，彈窗和提示條照常）
    hidden += ["pystray._xorg"]
if sys.platform.startswith("linux"):
    hidden += ["Xlib", "Xlib.ext", "Xlib.ext.xtest", "Xlib.ext.randr", "Xlib.ext.shape", "Xlib.XK",
               "Xlib.keysymdef", "Xlib.keysymdef.latin1", "Xlib.keysymdef.miscellany"]
    hidden += collect_submodules("Xlib")

a = Analysis(
    [os.path.join(SPECPATH, "rcbridge_main.py")],
    pathex=[ROOT],
    binaries=[],
    datas=collect_data_files("certifi"),
    hiddenimports=hidden,
    excludes=["pytest", "unittest", "pydoc_data", "test", "setuptools", "pip"],
    noarchive=False,
)
if sys.platform.startswith("linux"):
    # 這些庫必須用目標電腦自己的：X11 系列要和它的顯示服務器配套，fontconfig/freetype 要讀系統的字體配置，
    # libstdc++/libgcc_s/libz 是系統基礎庫。libtk/libtcl/libXft 打包進去（Tk 要帶 Xft 才能顯示中文）。
    # 構建機（新系統）上的版本會要求更新的 glibc，打進去反而讓舊系統跑不起來。
    SYSTEM_LIBS = ("libX11.", "libX11-xcb.", "libxcb.", "libxcb-", "libXau.", "libXdmcp.", "libXext.", "libXfixes.",
                   "libXrandr.", "libXrender.", "libXtst.", "libXi.", "libXinerama.", "libXcursor.", "libbsd.",
                   "libmd.", "libstdc++.", "libgcc_s.", "libz.", "libXss.", "libfontconfig.", "libfreetype.",
                   "libexpat.", "libpng16.", "libbrotli", "libbz2.", "libuuid.", "libGL", "libEGL", "libdbus-", "libglib-",
                   "libgobject-", "libgio-", "libgtk-", "libgdk")
    # 輪子自帶的庫（pillow.libs/ 等，文件名帶哈希）不動，它們本來就是為舊系統準備的
    a.binaries = [b for b in a.binaries
                  if ".libs/" in b[0].replace(os.sep, "/") or not os.path.basename(b[0]).startswith(SYSTEM_LIBS)]
pyz = PYZ(a.pure)

icon = None
exes = []
if sys.platform == "win32":
    for name, console in (("rcontrol", True), ("rcontrolw", False)):
        exes.append(EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=console,
                        upx=False, icon=icon, version=os.environ.get("RC_WIN_VERSION_FILE") or None))
else:
    exes.append(EXE(pyz, a.scripts, [], exclude_binaries=True, name="rcontrol",
                    console=sys.platform != "darwin", upx=False,
                    codesign_identity=None, entitlements_file=None))

coll = COLLECT(*exes, a.binaries, a.datas, strip=False, upx=False, name="app")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="RCBridge.app",
        icon=icon,
        bundle_identifier="space.rcbridge.host",
        version=VERSION,
        info_plist={
            "CFBundleName": "遠控橋",
            "CFBundleDisplayName": "遠控橋",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSUIElement": True,            # 不在程序塢顯示圖標（被控端常駐後台）
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "NSAppleEventsUsageDescription": "遠控橋需要在你批准後替遠程的智能體操作其他程序。",
        },
    )
