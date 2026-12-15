#!/usr/bin/env python3
"""把遠控橋被控端打成不需要 Python 的獨立程序（PyInstaller onedir）。

PyInstaller 不能交叉編譯：Windows 版要在 Windows 上構建，Mac 版要在 Mac 上構建，Linux 版在 Linux 上構建。
三個系統一起構建的辦法是 GitHub Actions（.github/workflows/standalone.yml），它在每個系統上調用本腳本，
最後用 build-oneclick.py --standalone 把結果打成各系統的一鍵安裝包。

用法（在項目根目錄）：
    python scripts/build-standalone.py                     # 用當前 Python 構建
    python scripts/build-standalone.py --python /path/to/python3.13 --smoke
    python scripts/build-standalone.py --index https://pypi.tuna.tsinghua.edu.cn/simple/

構建用的 Python 必須帶 tkinter（彈窗和提示條要用）：
    Windows / macOS：python.org 官方安裝包的 Python 3.13
    Linux：發行版自帶的 python3 + python3-tk（Tk 要帶 Xft，不然彈窗裡的中文會變成 \\uXXXX 亂碼；
           腳本會檢查）。在哪個系統上構建，打出來的程序就只能在 glibc 不比它舊的系統上運行，
           所以正式包在 Ubuntu 22.04（glibc 2.35）上構建；uv / python-build-standalone 的 Python
           不帶 Xft，不能用。

輸出：dist/standalone/rcbridge-<系統>-<架構>/app/...  以及同目錄的 .zip（Windows）或 .tar.gz（Mac/Linux）
"""
from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPS = ["aiohttp>=3.9", "certifi", "pillow>=10", "mss>=9", "pyautogui>=0.9.54", "pyperclip>=1.8",
        "psutil>=5.9", "pystray>=0.19"]
PYINSTALLER = "pyinstaller>=6.11,<7"

# 控制台不是 UTF-8 時（例如英文版 Windows 的 cp1252）打印中文不報錯
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


def version() -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "rcontrol" / "__init__.py").read_text("utf-8"))
    return m.group(1) if m else "0.0.0"


def target_name() -> str:
    osname = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    arch = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(arch, arch)
    return f"rcbridge-{osname}-{arch}"


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def exe_path(app: Path) -> Path:
    if sys.platform == "win32":
        return app / "rcontrol.exe"
    if sys.platform == "darwin":
        return app / "RCBridge.app" / "Contents" / "MacOS" / "rcontrol"
    return app / "rcontrol"


def smoke(app: Path) -> None:
    exe = exe_path(app)
    print(f"\n== 冒煙測試 {exe}", flush=True)
    env = dict(os.environ)
    env.pop("RCONTROL_HOME", None)
    out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, env=env, timeout=120)
    print(out.stdout.strip(), out.stderr.strip())
    if out.returncode != 0 or version() not in out.stdout + out.stderr:
        raise SystemExit("--version 失敗")
    run([exe, "--selftest"], env=env, timeout=300)
    with tempfile.TemporaryDirectory() as td:
        home = Path(td) / "host"
        run([exe, "host", "init", "--home", home, "--name", "smoke", "--approver", "local",
             "--preset-relay", "https://relay.example.com"], env=env, timeout=120)
        cfg = (home / "config.json").read_text("utf-8")
        assert "relay.example.com" in cfg, "預設中繼沒有寫進配置"
        run([exe, "host", "consent", "--home", home, "--approver", "local"], env=env, timeout=60)
        run([exe, "host", "status", "--home", home], env=env, timeout=60)
        run([exe, "host", "pause", "--home", home], env=env, timeout=60)
        run([exe, "host", "resume", "--home", home], env=env, timeout=60)
        # 自檢在沒有桌面的構建機上會報缺項（退出碼非 0），這裡只要求它能跑完、不崩潰
        r = subprocess.run([str(exe), "host", "check", "--no-screenshot", "--home", str(home)], env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        print(r.stdout)
        if "Traceback" in r.stdout + r.stderr:
            raise SystemExit("host check 崩潰：\n" + r.stderr)
    if sys.platform == "win32":
        w = app / "rcontrolw.exe"
        r = subprocess.run([str(w), "--version"], env=env, timeout=120)
        if r.returncode != 0:
            raise SystemExit("rcontrolw.exe --version 失敗")
    print("冒煙測試通過", flush=True)


def glibc_min(app: Path) -> str:
    """打包進去的所有程序和庫裡，要求最高的 glibc 版本（安裝時用它判斷系統夠不夠新）。"""
    best = (2, 17)
    for p in app.rglob("*"):
        if p.is_symlink() or not p.is_file() or not (p.name == "rcontrol" or ".so" in p.name):
            continue
        out = subprocess.run(["objdump", "-T", str(p)], capture_output=True, text=True).stdout
        for m in re.finditer(r"GLIBC_2\.(\d+)", out):
            best = max(best, (2, int(m.group(1))))
    return f"{best[0]}.{best[1]}"


def add_tree_zip(zf: zipfile.ZipFile, base: Path, top: str) -> None:
    for p in sorted(base.rglob("*")):
        arc = top + "/" + p.relative_to(base).as_posix()
        if p.is_symlink():
            info = zipfile.ZipInfo(arc)
            info.create_system = 3
            info.external_attr = (0o120755 << 16)
            zf.writestr(info, os.readlink(p))
        elif p.is_file():
            zf.write(p, arc, compress_type=zipfile.ZIP_DEFLATED)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--python", default=sys.executable, help="構建用的 Python（要帶 tkinter）")
    ap.add_argument("--out", default=str(ROOT / "dist" / "standalone"))
    ap.add_argument("--work", default=str(ROOT / "build" / "standalone"))
    ap.add_argument("--index", default="", help="pip 源，例如 https://pypi.tuna.tsinghua.edu.cn/simple/")
    ap.add_argument("--smoke", action="store_true", help="構建後運行冒煙測試")
    ap.add_argument("--reuse-venv", action="store_true", help="已有構建環境時不重裝依賴")
    ap.add_argument("--allow-no-xft", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()

    work = Path(a.work)
    out = Path(a.out)
    name = target_name()
    venv = work / "venv"
    vpy = venv_python(venv)

    chk = subprocess.run([a.python, "-c", "import sys, tkinter; tkinter.Tcl(); print(sys.version)"],
                         capture_output=True, text=True)
    if chk.returncode != 0:
        raise SystemExit(f"{a.python} 沒有 tkinter，不能用來構建（彈窗會失效）：\n{chk.stderr}")
    print(f"構建用 Python：{a.python}  {chk.stdout.strip()}")
    if sys.platform.startswith("linux") and not a.allow_no_xft:
        # Linux 上 Tk 必須帶 Xft，否則彈窗裡的中文全是 \uXXXX（python-build-standalone 的 Tk 就不帶）
        probe = ("import _tkinter\n"
                 "print(next((l.split()[-1] for l in open('/proc/self/maps') if 'libtk8' in l), ''))")
        libtk = subprocess.run([a.python, "-c", probe], capture_output=True, text=True).stdout.strip()
        syms = subprocess.run(["objdump", "-T", libtk], capture_output=True, text=True).stdout if libtk else ""
        deps = "libXft" if "XftFontOpen" in syms else ""
        tkdeps = ""
        if "libXft" not in deps + tkdeps:
            raise SystemExit("這個 Python 的 Tk 沒有 Xft 支持，打出來的彈窗不能顯示中文。"
                             "請用發行版自帶的 Python + python3-tk 構建（例如 Ubuntu 22.04 的 /usr/bin/python3）。")

    if not (a.reuse_venv and vpy.exists()):
        if venv.exists():
            shutil.rmtree(venv)
        run([a.python, "-m", "venv", venv])
        pip = [vpy, "-m", "pip", "install", "--disable-pip-version-check", "-q"]
        if a.index:
            pip += ["-i", a.index]
        run(pip + ["--upgrade", "pip"])
        run(pip + [PYINSTALLER] + DEPS)

    dist = work / "pyi-dist"
    for d in (dist, work / "pyi-work"):
        if d.exists():
            shutil.rmtree(d)
    env = dict(os.environ, RC_VERSION=version(), PYTHONNOUSERSITE="1")
    if sys.platform.startswith("linux"):
        # python-build-standalone 的 libtcl/libtk 在它自己的 lib 目錄，讓 PyInstaller 找得到並打包進去
        libdir = subprocess.run([vpy, "-c", "import sysconfig; print(sysconfig.get_config_var('LIBDIR') or '')"],
                                capture_output=True, text=True).stdout.strip()
        if libdir:
            env["LD_LIBRARY_PATH"] = libdir + (os.pathsep + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    run([vpy, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
         "--distpath", dist, "--workpath", work / "pyi-work", ROOT / "packaging" / "rcbridge.spec"], env=env, cwd=ROOT)

    target = out / name
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    if sys.platform == "darwin":
        (target / "app").mkdir()
        bundle = target / "app" / "RCBridge.app"
        # ditto 保留符號鏈接和擴展屬性
        run(["ditto", dist / "RCBridge.app", bundle])
        # PyInstaller 已對每個文件做 ad-hoc 簽名，這裡給整個 .app 再簽一次並驗證
        run(["codesign", "--force", "--deep", "--sign", "-", "--identifier", "space.rcbridge.host", bundle])
        run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", bundle])
    else:
        shutil.copytree(dist / "app", target / "app", symlinks=True)
    pyver = subprocess.run([vpy, "-c", "import platform; print(platform.python_version())"],
                           capture_output=True, text=True).stdout.strip()
    info = [f"version={version()}", f"target={name}", f"python={pyver}", "packager=PyInstaller onedir"]
    if sys.platform.startswith("linux"):
        info.append(f"glibc_min={glibc_min(target / 'app')}")
    (target / "BUILD-INFO.txt").write_text("\n".join(info) + "\n", "utf-8")

    if a.smoke:
        smoke(target / "app")

    # 打包產物：Windows 用 zip，Mac/Linux 用 tar.gz（保留可執行權限和符號鏈接）
    if sys.platform == "win32":
        arc = out / f"{name}.zip"
        with zipfile.ZipFile(arc, "w") as zf:
            add_tree_zip(zf, target, name)
    else:
        arc = out / f"{name}.tar.gz"
        with tarfile.open(arc, "w:gz") as tf:
            tf.add(target, arcname=name)
    size = sum(p.stat().st_size for p in target.rglob("*") if p.is_file() and not p.is_symlink())
    print(f"\n完成：{target}（{size // (1024 * 1024)} MB），歸檔：{arc}（{arc.stat().st_size // (1024 * 1024)} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
