#!/usr/bin/env python3
"""打一鍵安裝包：給被控電腦用，預先寫好中繼地址，對方雙擊安裝後只需輸入配對碼。

用法（在項目根目錄）：
    python3 scripts/build-oneclick.py --relay https://relay.example.com
    python3 scripts/build-oneclick.py --relay https://relay.example.com --approver any   # 裝在你自己的電腦上
    python3 scripts/build-oneclick.py --source-zip      # 同時打源碼包 遠控橋-v<版本>.zip
    python3 scripts/build-oneclick.py --standalone dist/standalone   # 再按系統打獨立版（不需要 Python）

--standalone 目錄裡放 scripts/build-standalone.py 的輸出（rcbridge-windows-x64/、rcbridge-macos-arm64/、
rcbridge-macos-x64/、rcbridge-linux-x64/，有幾個用幾個），每個系統生成一個
遠控橋一鍵安裝-<域名>-<系統>.zip，裡面只有這個系統的安裝入口和打包好的程序。

生成 遠控橋一鍵安裝-<域名>.zip，裡面：
    雙擊安裝（Windows）.cmd   雙擊安裝（Mac）.command   雙擊安裝（Linux）.sh   先看我.txt   rcbridge/（程序）
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {"__pycache__", "build", "dist", ".git", ".pytest_cache", ".mypy_cache"}
SKIP_SUFFIX = (".pyc", ".pyo", ".prev", ".before", ".zip")


def source_files():
    for p in sorted(ROOT.rglob("*")):
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue
        if p.is_dir() or p.name.endswith(SKIP_SUFFIX) or p.name == ".DS_Store":
            continue
        yield p, rel.as_posix()


def add(zf: zipfile.ZipFile, arcname: str, data: bytes, executable: bool = False) -> None:
    info = zipfile.ZipInfo(arcname, date_time=time.localtime()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3  # Unix，讓權限位生效
    info.external_attr = ((0o100755 if executable else 0o100644) << 16)
    zf.writestr(info, data)


def windows_cmd(relay: str, approver: str) -> bytes:
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "title 遠控橋 安裝",
        'cd /d "%~dp0"',
        'if not exist "%~dp0rcbridge\\scripts\\install-windows.ps1" (',
        "  echo.",
        "  echo 找不到安裝文件。請先把整個壓縮包解壓（右鍵 - 全部解壓縮），",
        "  echo 再打開解壓出來的文件夾，雙擊裡面的「雙擊安裝（Windows）.cmd」。",
        "  echo.",
        "  pause",
        "  exit /b 1",
        ")",
        "powershell -NoProfile -ExecutionPolicy Bypass -File \"%~dp0rcbridge\\scripts\\install-windows.ps1\""
        f" -Friendly -Relay {relay} -Approver {approver}",
        "if errorlevel 1 pause",
    ]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def mac_command(relay: str, approver: str) -> bytes:
    return f"""#!/bin/bash
cd "$(dirname "$0")" || exit 1
if [ ! -f rcbridge/scripts/install-mac.sh ]; then
  osascript -e 'display dialog "找不到安裝文件。請先雙擊壓縮包把它解壓，再打開解壓出來的文件夾，雙擊「雙擊安裝（Mac）.command」。" with title "遠控橋" buttons {{"好"}} default button "好"' >/dev/null 2>&1
  exit 1
fi
xattr -dr com.apple.quarantine rcbridge >/dev/null 2>&1
/bin/bash rcbridge/scripts/install-mac.sh --friendly --relay {relay} --approver {approver}
echo ""
echo "可以關閉這個窗口了。"
""".encode("utf-8")


def linux_sh(relay: str, approver: str) -> bytes:
    return f"""#!/bin/bash
# 遠控橋 Linux 一鍵安裝。文件管理器裡：右鍵這個文件 →「作為程序運行」（或雙擊後選「運行」）；
# 也可以在這個文件夾裡打開終端，輸入：bash 雙擊安裝（Linux）.sh
SELF="$(readlink -f "$0")"
cd "$(dirname "$SELF")" || exit 1
if [ ! -f rcbridge/scripts/install-linux.sh ]; then
  m="找不到安裝文件。請先把壓縮包解壓（右鍵 → 解壓到此處），再打開解壓出來的文件夾運行「雙擊安裝（Linux）.sh」。"
  zenity --error --no-markup --title=遠控橋 --text="$m" 2>/dev/null || kdialog --error "$m" 2>/dev/null || echo "$m"
  exit 1
fi
# 不是在終端裡運行（比如從文件管理器打開）：先打開一個終端窗口，好讓你看到進度、需要時輸入密碼
if [ ! -t 1 ] && [ -z "${{RC_IN_TERM:-}}" ]; then
  for t in gnome-terminal kgx konsole xfce4-terminal mate-terminal deepin-terminal tilix lxterminal x-terminal-emulator xterm; do
    command -v "$t" >/dev/null 2>&1 || continue
    case "$t" in
      gnome-terminal|kgx|tilix) exec "$t" -- env RC_IN_TERM=1 bash "$SELF" ;;
      xfce4-terminal|mate-terminal) exec "$t" -x env RC_IN_TERM=1 bash "$SELF" ;;
      lxterminal) exec "$t" -e "env RC_IN_TERM=1 bash $(printf '%q' "$SELF")" ;;
      *) exec "$t" -e env RC_IN_TERM=1 bash "$SELF" ;;
    esac
  done
fi
bash rcbridge/scripts/install-linux.sh --friendly --relay {relay} --approver {approver}
echo ""
read -r -p "按回車關閉這個窗口…" _
""".encode("utf-8")


def readme(relay: str, approver: str) -> bytes:
    who = ("高危操作（改文件、運行命令等）會先在電腦上彈窗，只有坐在電腦前的人點「允許」才會做，遠程的人沒法替你批准。"
           if approver == "local" else
           "高危操作會先請求批准，電腦前的人或遠程那邊的手機都可以批准（適合裝在自己平時沒人在旁邊的電腦上）。")
    text = f"""遠控橋 一鍵安裝（中繼：{relay}）

這是什麼
  裝好後，對方的智能體可以遠程操作這台電腦。{who}
  被控制時屏幕上有紅色提示條，隨時可以點「斷開」。

安裝前
  1. 先解壓：Windows 右鍵壓縮包 →「全部解壓縮」；Mac 雙擊壓縮包；Linux 右鍵 →「解壓到此處」。
     不要在壓縮包裡直接雙擊。
  2. 需要聯網，大約 3～10 分鐘。電腦上沒有 Python 時會自動下載官方安裝包（約 30～70 MB）。
  3. 準備好對方給你的配對碼（12 位字母和數字，10 分鐘內有效，只能用一次）。

Windows
  雙擊「雙擊安裝（Windows）.cmd」。
  這個安裝包沒有數字簽名，Windows 可能彈出藍色的「Windows 已保護你的電腦」：
  點「更多信息」→「仍要運行」。也可能彈出「打開文件 - 安全警告」：點「運行」。
  不需要管理員權限，裝在 D:\\RemoteControl（沒有 D 盤就裝在用戶目錄）。

Mac
  雙擊「雙擊安裝（Mac）.command」。
  macOS 可能提示「無法驗證開發者」或「Apple 無法驗證」：點「完成」，然後打開
  「系統設置 → 隱私與安全性」，在下方點「仍要打開」，再雙擊一次。
  另一個辦法：打開「終端」，輸入 bash 和一個空格，把這個 .command 文件拖進終端窗口，按回車。
  安裝 Python 時 macOS 會要你輸入開機密碼。裝完後要在「輔助功能」和「屏幕錄製」裡打開 Python 的開關。
  可以選擇安裝位置，默認是「個人文件夾/資源庫/Application Support/RemoteControl」。

Linux（Ubuntu、Debian、統信 UOS、Deepin、Fedora、openSUSE、Arch 等帶桌面的系統）
  右鍵「雙擊安裝（Linux）.sh」→「作為程序運行」（有的桌面雙擊後會問「運行」還是「顯示」，點「運行」）。
  沒有這個選項時：在解壓出來的文件夾空白處右鍵 →「在終端中打開」，輸入 bash 雙擊安裝（Linux）.sh 回車。
  缺少系統組件（Python 的 venv、tkinter、剪貼板工具）時會列出來問你，同意後要輸入開機密碼。
  不需要也不要用 sudo 運行。默認裝在「主文件夾/.local/share/RemoteControl」，可以選擇其他位置。
  如果登錄的是 Wayland 桌面（Ubuntu 22.04 以後默認是），截圖可以，但鼠標鍵盤大多數窗口收不到：
  要完整控制，註銷後在登錄界面右下角齒輪裡選「Ubuntu on Xorg」之類帶 Xorg / X11 的會話再登錄。

裝好以後
  斷開：點屏幕上紅色提示條的「斷開」，或雙擊桌面「遠程控制」。
  恢復：斷開後再雙擊一次桌面「遠程控制」。
  以後重新配對：開始菜單 / 應用程序裡的「遠控橋 → 連接遠程控制（輸入配對碼）」；
                Linux 在應用菜單裡搜「遠控橋」。
  卸載：開始菜單 / 應用程序裡的「遠控橋 → 卸載遠控橋」；Linux 是應用菜單裡的「遠控橋：卸載」。
  對方也可以在中繼上隨時撤銷這台電腦的授權。
"""
    return text.replace("\n", "\r\n").encode("utf-8-sig")


def glibc_need(info: Path) -> str:
    for line in info.read_text("utf-8").splitlines() if info.exists() else []:
        if line.startswith("glibc_min="):
            return line.split("=", 1)[1].strip()
    return ""


def linux_examples(g: str) -> str:
    """glibc 版本 → 能用的常見發行版（各發行版自帶的 glibc：Debian 11 2.31、UOS 20 / Ubuntu 22.04 2.35、
    Debian 12 2.36、Fedora 39 2.38、Ubuntu 24.04 2.39）。"""
    try:
        v = tuple(int(x) for x in g.split("."))
    except ValueError:
        return "比較新的系統"
    known = [((2, 31), "Debian 11"), ((2, 35), "Ubuntu 22.04"), ((2, 36), "Debian 12"),
             ((2, 38), "Fedora 39"), ((2, 39), "Ubuntu 24.04")]
    ok = [name for ver, name in known if ver >= v]
    return ("例如 " + "、".join(ok) + " 或更新的系統") if ok else "比較新的系統"


def readme_standalone(relay: str, approver: str, osname: str, arches: list[str], glibc: str = "") -> bytes:
    who = ("高危操作（改文件、運行命令等）會先在電腦上彈窗，只有坐在電腦前的人點「允許」才會做，遠程的人沒法替你批准。"
           if approver == "local" else
           "高危操作會先請求批准，電腦前的人或遠程那邊的手機都可以批准（適合裝在自己平時沒人在旁邊的電腦上）。")
    head = f"""遠控橋 一鍵安裝・獨立版（中繼：{relay}）

這是什麼
  裝好後，對方的智能體可以遠程操作這台電腦。{who}
  被控制時屏幕上有紅色提示條，隨時可以點「斷開」。
  這是獨立版：程序已經打包好，電腦上不需要裝 Python，也不用聯網下載，大約 1 分鐘裝好。

安裝前
  1. 先解壓，不要在壓縮包裡直接雙擊。
  2. 準備好對方給你的配對碼（12 位字母和數字，10 分鐘內有效，只能用一次）。
  3. 這個程序沒有花錢買數字簽名，系統和殺毒軟件可能會攔一下，下面寫了怎麼放行。
     遠程控制類的程序被殺毒軟件誤報很常見；只要壓縮包是對方直接發給你的，放行即可。
"""
    if osname == "windows":
        body = """
Windows（64 位 Windows 10 / 11）
  1. 右鍵壓縮包 →「全部解壓縮」，打開解壓出來的文件夾。
  2. 雙擊「雙擊安裝（Windows）.cmd」。
  3. 如果彈出藍色的「Windows 已保護你的電腦」：點「更多信息」→「仍要運行」。
     如果彈出「打開文件 - 安全警告」：點「運行」。
  4. 如果殺毒軟件（Windows 安全中心、360、火絨等）提示 rcontrol.exe 有風險或把它刪了：
     在殺毒軟件裡選「信任 / 允許」，或把安裝目錄加入信任區，然後重新雙擊安裝。
  不需要管理員權限，默認裝在 D:\\RemoteControl（沒有 D 盤就裝在用戶目錄），可以選擇其他位置。
"""
    elif osname == "macos":
        chip = {"arm64": "Apple 芯片（M1/M2/M3/M4）", "x64": "Intel 芯片"}
        have = "、".join(chip[a] for a in arches)
        body = f"""
Mac（macOS 11 或更新；這個包適用於 {have} 的 Mac）
  1. 雙擊壓縮包解壓，打開解壓出來的文件夾。
  2. 雙擊「雙擊安裝（Mac）.command」。
  3. 如果提示「無法驗證開發者」或「Apple 無法驗證」：點「完成」，打開「系統設置 → 隱私與安全性」，
     在下方點「仍要打開」，再雙擊一次。
     另一個辦法：打開「終端」，輸入 bash 和一個空格，把這個 .command 文件拖進終端窗口，按回車。
  4. 裝完後要在「系統設置 → 隱私與安全性」的「輔助功能」和「屏幕錄製」（新系統叫「屏幕與系統錄音」）
     裡打開「遠控橋」的開關，然後雙擊桌面「遠程控制」。
  不需要輸入開機密碼。默認裝在「個人文件夾/資源庫/Application Support/RemoteControl」，可以選擇其他位置。
"""
    else:
        need = f"glibc {glibc} 以上，{linux_examples(glibc)}" if glibc else "比較新的系統"
        body = f"""
Linux（64 位 x86 電腦，帶桌面；需要 {need}）
  1. 右鍵壓縮包 →「解壓到此處」，打開解壓出來的文件夾。
  2. 右鍵「雙擊安裝（Linux）.sh」→「作為程序運行」（有的桌面雙擊後會問「運行」還是「顯示」，點「運行」）。
     沒有這個選項時：在文件夾空白處右鍵 →「在終端中打開」，輸入 bash 雙擊安裝（Linux）.sh 回車。
  3. 缺少剪貼板或截圖工具時會列出來問你，同意後要輸入開機密碼；不需要也不要用 sudo 運行。
  4. 系統太舊時安裝程序會直接告訴你，這時請改用普通版安裝包（會用 Python 安裝）。
  默認裝在「主文件夾/.local/share/RemoteControl」，可以選擇其他位置。
  如果登錄的是 Wayland 桌面（Ubuntu 22.04 以後默認是），截圖可以，但鼠標鍵盤大多數窗口收不到：
  要完整控制，註銷後在登錄界面右下角齒輪裡選「Ubuntu on Xorg」之類帶 Xorg / X11 的會話再登錄。
"""
    tail = """
裝好以後
  斷開：點屏幕上紅色提示條的「斷開」，或雙擊桌面「遠程控制」。
  恢復：斷開後再雙擊一次桌面「遠程控制」。
  以後重新配對：開始菜單 / 應用程序裡的「遠控橋 → 連接遠程控制（輸入配對碼）」；Linux 在應用菜單裡搜「遠控橋」。
  卸載：開始菜單 / 應用程序裡的「遠控橋 → 卸載遠控橋」；Linux 是應用菜單裡的「遠控橋：卸載」。
  對方也可以在中繼上隨時撤銷這台電腦的授權。
"""
    return (head + body + tail).replace("\n", "\r\n").encode("utf-8-sig")


def add_tree(zf: zipfile.ZipFile, base: Path, top: str) -> int:
    """把目錄原樣放進 zip：保留可執行權限和符號鏈接（Mac 的 .app 裡有符號鏈接，簽名也靠它們）。"""
    n = 0
    for p in sorted(base.rglob("*")):
        if p.name in (".DS_Store",) or "__pycache__" in p.parts:
            continue
        arc = top + p.relative_to(base).as_posix()
        if p.is_symlink():
            info = zipfile.ZipInfo(arc, date_time=time.localtime()[:6])
            info.create_system = 3
            info.external_attr = (0o120755 << 16)
            zf.writestr(info, os.readlink(p))
            n += 1
        elif p.is_file():
            info = zipfile.ZipInfo(arc, date_time=time.localtime()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            mode = p.stat().st_mode & 0o777
            info.external_attr = ((0o100000 | (mode or 0o644)) << 16)
            zf.writestr(info, p.read_bytes())
            n += 1
    return n


def build_standalone(sdir: Path, relay: str, approver: str, out: Path, hostname: str, suffix: str) -> list[Path]:
    """每個系統一個包：安裝入口 + 先看我 + rcbridge/scripts + 打包好的程序。"""
    found = {d.name[len("rcbridge-"):]: d for d in sorted(sdir.glob("rcbridge-*"))
             if d.is_dir() and (d / "app").is_dir()}
    if not found:
        sys.exit(f"{sdir} 裡沒有 rcbridge-<系統>-<架構>/app，先運行 scripts/build-standalone.py")
    scripts = [(p, rel) for p, rel in source_files() if rel.startswith("scripts/")]
    groups = {"windows": [], "macos": [], "linux": []}
    for t, d in found.items():
        osname, arch = t.split("-", 1)
        if osname in groups:
            groups[osname].append((arch, d))
    made = []
    for osname, items in groups.items():
        if not items:
            continue
        if osname != "macos" and len(items) > 1:
            print(f"注意：{osname} 有多個架構，只用 {items[0][0]}")
            items = items[:1]
        arches = [a for a, _ in items]
        tag = f"{osname}-{arches[0]}" if osname != "macos" else "macos"
        name = f"遠控橋一鍵安裝-{hostname}{suffix}-{tag}"
        target = out / f"{name}.zip"
        top = name + "/"
        with zipfile.ZipFile(target, "w") as zf:
            if osname == "windows":
                add(zf, top + "雙擊安裝（Windows）.cmd", windows_cmd(relay, approver))
            elif osname == "macos":
                add(zf, top + "雙擊安裝（Mac）.command", mac_command(relay, approver), executable=True)
            else:
                add(zf, top + "雙擊安裝（Linux）.sh", linux_sh(relay, approver), executable=True)
            g = glibc_need(items[0][1] / "BUILD-INFO.txt") if osname == "linux" else ""
            add(zf, top + "先看我.txt", readme_standalone(relay, approver, osname, arches, g))
            for p, rel in scripts:
                add(zf, top + "rcbridge/" + rel, p.read_bytes(), executable=rel.endswith(".sh"))
            n = 0
            for arch, d in items:
                appdir = "app" if osname != "macos" else f"app-{arch}"
                n += add_tree(zf, d / "app", top + f"rcbridge/{appdir}/")
                info = d / "BUILD-INFO.txt"
                if info.exists():
                    dest = "rcbridge/BUILD-INFO.txt" if osname != "macos" else f"rcbridge/{appdir}/BUILD-INFO.txt"
                    add(zf, top + dest, info.read_bytes())
        print(f"已生成：{target}（{target.stat().st_size // (1024 * 1024)} MB，{'、'.join(arches)}，{n} 個程序文件）")
        made.append(target)
    return made


def version() -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "rcontrol" / "__init__.py").read_text("utf-8"))
    return m.group(1) if m else "0"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--relay", default="https://relay.example.com")
    ap.add_argument("--approver", choices=["local", "any"], default="local")
    ap.add_argument("--out", default=str(ROOT))
    ap.add_argument("--source-zip", action="store_true", help="同時打源碼包")
    ap.add_argument("--standalone", default="", metavar="目錄",
                    help="再用這個目錄裡 build-standalone.py 的輸出，按系統打獨立版安裝包")
    a = ap.parse_args()

    u = urlparse(a.relay if "://" in a.relay else "https://" + a.relay)
    if u.scheme != "https" or not u.hostname or not re.fullmatch(r"[A-Za-z0-9.-]+(:\d+)?", u.netloc):
        sys.exit("中繼地址必須是 https://域名")
    relay = f"https://{u.netloc}"
    out = Path(a.out)
    files = list(source_files())

    suffix = "" if a.approver == "local" else "-手機也可批准"
    target = out / f"遠控橋一鍵安裝-{u.hostname}{suffix}.zip"
    top = f"遠控橋一鍵安裝-{u.hostname}{suffix}/"
    with zipfile.ZipFile(target, "w") as zf:
        add(zf, top + "雙擊安裝（Windows）.cmd", windows_cmd(relay, a.approver))
        add(zf, top + "雙擊安裝（Mac）.command", mac_command(relay, a.approver), executable=True)
        add(zf, top + "雙擊安裝（Linux）.sh", linux_sh(relay, a.approver), executable=True)
        add(zf, top + "先看我.txt", readme(relay, a.approver))
        for p, rel in files:
            add(zf, top + "rcbridge/" + rel, p.read_bytes(), executable=rel.endswith(".sh"))
    print(f"已生成：{target}（{target.stat().st_size // 1024} KB，{len(files)} 個程序文件）")

    if a.standalone:
        build_standalone(Path(a.standalone), relay, a.approver, out, u.hostname, suffix)

    if a.source_zip:
        src = out / f"遠控橋-v{version().rsplit('.', 1)[0]}.zip"
        with zipfile.ZipFile(src, "w") as zf:
            for p, rel in files:
                add(zf, rel, p.read_bytes(), executable=rel.endswith(".sh"))
        print(f"已生成：{src}（{src.stat().st_size // 1024} KB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
