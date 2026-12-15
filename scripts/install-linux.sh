#!/bin/bash
# RC Bridge 遠控橋 —— Linux 被控端安裝（桌面版：Ubuntu / Debian / Deepin / 統信 / Fedora / openSUSE / Arch 等）
# 用法一（給不懂電腦的人）：在一鍵安裝包裡運行「雙擊安裝（Linux）.sh」，它會用 --friendly 調用本腳本。
# 用法二（終端）：bash scripts/install-linux.sh [--relay https://relay.example.com] [--approver local|any]
#                [--name 名稱] [--dir 安裝目錄] [--port 8765] [--friendly] [--no-pair] [--no-autostart]
#
# 兩種安裝包都用這個腳本：
#   獨立版（腳本上一級目錄有 app/rcontrol）：程序已經打包好，不需要 Python，也不用聯網下載依賴；
#   普通版：用電腦上的 Python 建虛擬環境、從網上裝依賴。
# 做的事：
#   1. 普通版找 Python 3.10+（要帶 venv 和 tkinter）；兩種都會檢查剪貼板等系統組件，缺的話列出來，你同意後用 pkexec / sudo 安裝
#   2. 獨立版把程序複製到安裝目錄（默認 ~/.local/share/RemoteControl，可選其他位置）；普通版在那裡建虛擬環境、裝必要的包
#   3. 初始化被控端（默認只能本機批准），彈出配對窗口
#   4. 登錄桌面後自動啟動（~/.config/autostart，用你的用戶身份運行，意外退出會自動重啟）
#   5. 桌面放「斷開遠程控制」「恢復遠程控制」，應用菜單裡放「遠控橋」（連接、斷開、恢復、自檢、卸載）
# 不會：開端口、改防火牆、裝系統服務、用 root 運行被控端。
#
# 關於 Wayland：Ubuntu 22.04+、Fedora 等默認是 Wayland 桌面。Wayland 不允許普通程序操作別的窗口，
# 所以鼠標鍵盤只對 XWayland 窗口有效；截圖會改用 gnome-screenshot / spectacle / grim。要完整控制，
# 在登錄界面選「Xorg / X11」會話。安裝時會檢測並提示。
set -euo pipefail

RELAY=""
APPROVER="local"
NAME="$(hostname 2>/dev/null || uname -n)"
FRIENDLY=0
PORT=8765
DIR=""
DO_PAIR=1
AUTOSTART=1
while [ $# -gt 0 ]; do
  case "$1" in
    --relay) RELAY="$2"; shift 2 ;;
    --approver) APPROVER="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --dir) DIR="$2"; shift 2 ;;
    --friendly) FRIENDLY=1; shift ;;
    --no-pair) DO_PAIR=0; shift ;;
    --no-autostart) AUTOSTART=0; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "不認識的參數：$1"; exit 2 ;;
  esac
done
case "$APPROVER" in local|any) ;; *) echo "--approver 只能是 local 或 any"; exit 2 ;; esac

SRC="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE=0
[ -x "$SRC/app/rcontrol" ] && BUNDLE=1      # 獨立版：自帶打包好的程序
MARK_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/rcbridge"
MARK="$MARK_DIR/install-dir"            # 記錄裝在哪，重裝時默認裝回原處
DEFAULT_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/RemoteControl"
AUTOSTART_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/rcbridge-host.desktop"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
PIP_INDEXES=("https://pypi.tuna.tsinghua.edu.cn/simple/" "https://mirrors.aliyun.com/pypi/simple/" "https://pypi.org/simple/")

# ---------- 界面：zenity（GNOME 等）/ kdialog（KDE）/ 終端 ----------
UI="tty"
if [ "$FRIENDLY" = 1 ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
  if command -v zenity >/dev/null 2>&1; then UI="zenity"
  elif command -v kdialog >/dev/null 2>&1; then UI="kdialog"; fi
fi
[ -n "${RC_UI:-}" ] && UI="$RC_UI"     # 測試用：RC_UI=tty

say() { echo "$1"; }
info() {  # 給人看的消息
  if [ "$FRIENDLY" != 1 ]; then echo "$1"; return 0; fi
  case "$UI" in
    zenity) zenity --info --no-markup --title="遠控橋" --width=460 --text="$1" 2>/dev/null || true ;;
    kdialog) kdialog --title "遠控橋" --msgbox "$1" 2>/dev/null || true ;;
    *) echo ""; echo "$1"; echo ""; read -r -p "按回車繼續…" _ </dev/tty || true ;;
  esac
}
ask() {  # ask 問題 是的按鈕 否的按鈕；同意返回 0
  if [ "$FRIENDLY" != 1 ] && [ ! -t 0 ]; then [ -n "${RC_ASSUME_YES:-}" ]; return; fi
  case "$UI" in
    zenity) zenity --question --no-markup --title="遠控橋" --width=460 --text="$1" --ok-label="$2" --cancel-label="$3" 2>/dev/null ;;
    kdialog) kdialog --title "遠控橋" --yes-label "$2" --no-label "$3" --yesno "$1" 2>/dev/null ;;
    *) echo ""; echo "$1"; local a; read -r -p "輸入 y 表示「$2」，其他表示「$3」：" a </dev/tty || a=""; [ "$a" = y ] || [ "$a" = Y ] ;;
  esac
}
choose3() {  # 返回 安裝 / 選擇 / 取消
  case "$UI" in
    zenity)
      local out rc=0
      out="$(zenity --question --no-markup --title="遠控橋" --width=480 --text="$1" --ok-label="安裝" \
             --cancel-label="取消" --extra-button="選擇其他位置" 2>/dev/null)" || rc=$?
      if [ $rc = 0 ]; then echo 安裝; elif [ "$out" = "選擇其他位置" ]; then echo 選擇; else echo 取消; fi ;;
    kdialog)
      local rc=0
      kdialog --title "遠控橋" --yes-label "安裝" --no-label "選擇其他位置" --cancel-label "取消" \
        --yesnocancel "$1" 2>/dev/null || rc=$?
      case $rc in 0) echo 安裝 ;; 1) echo 選擇 ;; *) echo 取消 ;; esac ;;
    *)
      echo "" >&2; echo "$1" >&2; local a
      read -r -p "輸入 1 = 安裝，2 = 選擇其他位置，其他 = 取消：" a </dev/tty || a=""
      case "$a" in 1) echo 安裝 ;; 2) echo 選擇 ;; *) echo 取消 ;; esac ;;
  esac
}
pick_dir() {  # 選文件夾，打印路徑；取消打印空
  case "$UI" in
    zenity) zenity --file-selection --directory --title="選擇要把遠控橋裝在哪個文件夾裡（會在裡面新建 RemoteControl）" \
              --filename="$HOME/" 2>/dev/null || true ;;
    kdialog) kdialog --title "選擇安裝位置（會在裡面新建 RemoteControl）" --getexistingdirectory "$HOME" 2>/dev/null || true ;;
    *) local a; read -r -p "輸入文件夾路徑（會在裡面新建 RemoteControl）：" a </dev/tty || a=""; echo "${a/#\~/$HOME}" ;;
  esac
}
fail() {
  echo ""; echo "出錯了：$1"
  if [ "$FRIENDLY" = 1 ] && [ "$UI" != tty ]; then
    info "出錯了：$1

可以把終端窗口截圖發給幫你安裝的人。"
  fi
  exit 1
}
step() { echo ""; echo "== $1"; }

# ---------- 0. 環境檢查 ----------
[ "$(uname -s)" = "Linux" ] || fail "這個腳本只用於 Linux。Mac 請用 install-mac.sh，Windows 請用 install-windows.ps1。"
[ "$(id -u)" != 0 ] || fail "請不要用 root 或 sudo 運行。被控端要以你平時登錄桌面的用戶身份運行；需要裝系統包時腳本會單獨問你要密碼。"
if [ "$BUNDLE" = 1 ]; then
  [ "$(uname -m)" = x86_64 ] || fail "這個獨立版只能裝在 64 位 Intel / AMD（x86_64）電腦上，這台是 $(uname -m)。請改用普通版安裝包（會用電腦上的 Python）。"
  need="$(sed -n 's/^glibc_min=//p' "$SRC/BUILD-INFO.txt" 2>/dev/null || true)"
  have="$(getconf GNU_LIBC_VERSION 2>/dev/null | awk '{print $2}' || true)"
  if [ -n "$need" ] && [ -n "$have" ] && [ "$(printf '%s\n%s\n' "$need" "$have" | sort -V | head -n1)" != "$need" ]; then
    fail "這個獨立版需要較新的系統（glibc $need 以上），這台電腦是 glibc $have。請改用普通版安裝包（遠控橋一鍵安裝-域名.zip，會用電腦上的 Python）。"
  fi
fi

SESSION="${XDG_SESSION_TYPE:-}"
if [ -z "$SESSION" ]; then
  if [ -n "${WAYLAND_DISPLAY:-}" ]; then SESSION=wayland; elif [ -n "${DISPLAY:-}" ]; then SESSION=x11; else SESSION=none; fi
fi
DESKTOP="${XDG_CURRENT_DESKTOP:-${DESKTOP_SESSION:-}}"

if [ "$FRIENDLY" = 1 ]; then
  relay_line=""; [ -n "$RELAY" ] && relay_line="
連接的中繼：${RELAY#https://}"
  if [ -f "$MARK" ] && [ -z "$DIR" ]; then DIR="$(cat "$MARK" 2>/dev/null || true)"; fi
  while true; do
    target="${DIR:-$DEFAULT_DIR}"
    r="$(choose3 "要在這台電腦上安裝遠控橋嗎？$relay_line

裝好後，對方給你一個配對碼，你輸入它，他的智能體就能遠程操作這台電腦。
• 高危操作（改文件、運行命令等）會先彈窗問你，只有你在電腦前點「批准」才會做。
• 被控制時屏幕上方有紅色提示條，隨時可以點「斷開」。
• $( [ "$BUNDLE" = 1 ] && echo "大約 1 分鐘，不需要 Python。" || echo "需要聯網，大約 3～10 分鐘。" )缺系統組件時會問你要開機密碼。

安裝位置：$target")"
    case "$r" in
      安裝) break ;;
      選擇)
        picked="$(pick_dir)"
        if [ -n "$picked" ]; then
          picked="${picked%/}"
          if [ "$(basename "$picked")" = "RemoteControl" ]; then DIR="$picked"; else DIR="$picked/RemoteControl"; fi
          if ! mkdir -p "$DIR" 2>/dev/null || ! touch "$DIR/.write-test" 2>/dev/null; then
            info "這個位置不能寫入，請換一個文件夾（比如你自己的主文件夾裡的）。"; DIR=""
          else rm -f "$DIR/.write-test"; fi
        fi ;;
      *) echo "已取消，沒有做任何改動。"; exit 0 ;;
    esac
  done
fi
APPDIR="${DIR:-$DEFAULT_DIR}"
APPDIR="${APPDIR%/}"
case "$APPDIR" in /*) ;; *) APPDIR="$(pwd)/$APPDIR" ;; esac
[ "$APPDIR" != "$HOME" ] && [ "$APPDIR" != "/" ] || fail "安裝目錄不能是主文件夾或根目錄本身。"
case "$APPDIR" in *'"'*|*'`'*|*'$'*|*'\'*|*'%'*) fail "安裝目錄的路徑裡不能有 \" \` \$ \\ % 這些符號，請換一個位置。" ;; esac
VENV="$APPDIR/venv"
DATA="$APPDIR/data/host"
echo "安裝目錄：$APPDIR"

if [ "$SESSION" = wayland ]; then
  msg="這台電腦用的是 Wayland 桌面（$DESKTOP）。

Wayland 為了安全，不讓普通程序操作別的窗口：
• 截圖可以（會用系統的截圖程序），
• 但鼠標點擊、鍵盤輸入大多數窗口收不到。

要完整遠程控制，裝完後請註銷，在登錄界面點右下角的齒輪，選帶「Xorg」或「X11」的會話（例如「Ubuntu on Xorg」）再登錄。有些新系統（比如 Fedora 41 以後的 GNOME）已經沒有這個選項。

仍然繼續安裝嗎？"
  if [ "$FRIENDLY" = 1 ]; then ask "$msg" "繼續安裝" "取消" || { echo "已取消。"; exit 0; }
  else echo "提示：$msg" | sed 's/仍然繼續安裝嗎？//'; fi
elif [ "$SESSION" != x11 ]; then
  echo "提示：沒有檢測到圖形桌面，只能用文件和命令類工具；截圖、鼠標鍵盤和確認彈窗要在桌面裡才能用。"
fi

# ---------- 1. Python 和系統組件 ----------
if [ "$BUNDLE" = 1 ]; then step "1/5 檢查系統組件（獨立版，不需要 Python）"; else step "1/5 檢查 Python 和系統組件"; fi
py_ver_ok() { "$1" -c 'import sys; assert sys.version_info >= (3, 10)' >/dev/null 2>&1; }
py_venv_ok() { "$1" -c 'import venv, ensurepip' >/dev/null 2>&1; }
py_tk_ok() { "$1" -c 'import tkinter; tkinter.Tcl()' >/dev/null 2>&1; }
find_python() {
  local c
  PY=""
  for c in "${RC_PYTHON:-}" python3 python3.14 python3.13 python3.12 python3.11 python3.10; do
    [ -n "$c" ] || continue
    c="$(command -v "$c" 2>/dev/null || true)"; [ -n "$c" ] || continue
    if py_ver_ok "$c" && py_venv_ok "$c" && py_tk_ok "$c"; then PY="$c"; return 0; fi
  done
  for c in "${RC_PYTHON:-}" python3 python3.14 python3.13 python3.12 python3.11 python3.10; do   # 退而求其次：沒有 tkinter
    [ -n "$c" ] || continue
    c="$(command -v "$c" 2>/dev/null || true)"; [ -n "$c" ] || continue
    if py_ver_ok "$c" && py_venv_ok "$c"; then PY="$c"; return 0; fi
  done
  return 1
}
PM=""
for m in apt-get dnf yum zypper pacman; do command -v "$m" >/dev/null 2>&1 && { PM="$m"; break; }; done

need_pkgs() {  # 根據缺什麼列出要裝的系統包
  local base="${1:-}" pkgs=()
  local p3; p3="$(command -v python3 2>/dev/null || true)"
  local want_py=0 want_venv=0 want_tk=0 want_clip=0 want_shot=0
  if [ "$BUNDLE" != 1 ]; then
    if [ -z "$p3" ] || ! py_ver_ok "$p3"; then want_py=1; fi
    if [ -n "$base" ]; then
      py_venv_ok "$base" || want_venv=1
      py_tk_ok "$base" || want_tk=1
    else want_venv=1; want_tk=1; fi
  fi
  if [ "$SESSION" = wayland ]; then command -v wl-copy >/dev/null 2>&1 || want_clip=1
  else command -v xclip >/dev/null 2>&1 || command -v xsel >/dev/null 2>&1 || want_clip=1; fi
  if [ "$SESSION" = wayland ] && ! command -v grim >/dev/null 2>&1 && ! command -v gnome-screenshot >/dev/null 2>&1 \
     && ! command -v spectacle >/dev/null 2>&1; then want_shot=1; fi
  local clip="xclip"; [ "$SESSION" = wayland ] && clip="wl-clipboard"
  local shot="grim"; case "$DESKTOP" in *GNOME*|*gnome*|*Unity*|*ubuntu*) shot="gnome-screenshot" ;; *KDE*) shot="spectacle" ;; esac
  case "$PM" in
    apt-get)
      [ $want_py = 1 ] && pkgs+=(python3)
      [ $want_venv = 1 ] && pkgs+=(python3-venv)
      [ $want_tk = 1 ] && pkgs+=(python3-tk) ;;
    dnf|yum)
      [ $want_py = 1 ] && pkgs+=(python3)
      [ $want_tk = 1 ] && pkgs+=(python3-tkinter) ;;
    zypper)
      [ $want_py = 1 ] && pkgs+=(python3)
      [ $want_tk = 1 ] && pkgs+=(python3-tk) ;;
    pacman)
      [ $want_py = 1 ] && pkgs+=(python)
      [ $want_tk = 1 ] && pkgs+=(tk) ;;
  esac
  [ -n "$PM" ] && [ $want_clip = 1 ] && pkgs+=("$clip")
  if [ -n "$PM" ] && [ $want_shot = 1 ]; then [ "$shot" = spectacle ] && [ "$PM" = apt-get ] && shot="kde-spectacle"; pkgs+=("$shot"); fi
  echo "${pkgs[@]:-}"
}
install_pkgs() {  # install_pkgs 包...；用 pkexec（圖形密碼框）或 sudo
  local cmd
  case "$PM" in
    apt-get) cmd="apt-get update -q; DEBIAN_FRONTEND=noninteractive apt-get install -y $*" ;;
    dnf|yum) cmd="$PM install -y $*" ;;
    zypper) cmd="zypper --non-interactive install $*" ;;
    pacman) cmd="pacman -S --needed --noconfirm $*" ;;
    *) return 1 ;;
  esac
  echo "  運行：$cmd"
  if [ -n "${RC_PKG_DRYRUN:-}" ]; then echo "  （測試模式，沒有真的安裝）"; return 0; fi
  if [ "$FRIENDLY" = 1 ] && [ "$UI" != tty ] && command -v pkexec >/dev/null 2>&1; then
    pkexec /bin/sh -c "$cmd"
  elif [ -t 0 ] || ( : </dev/tty ) 2>/dev/null; then
    echo "  需要管理員權限，請輸入你的開機密碼（輸入時不會顯示）："
    sudo /bin/sh -c "$cmd" </dev/tty
  else
    return 1
  fi
}

PY=""
[ "$BUNDLE" = 1 ] || find_python || true
pkgs="$(need_pkgs "$PY")"
pkgs="${pkgs## }"; pkgs="${pkgs%% }"
if [ -n "$pkgs" ]; then
  why=""
  if [ "$BUNDLE" != 1 ]; then
    [ -z "$PY" ] && why="沒有可用的 Python 3.10+（帶 venv）。"
    [ -n "$PY" ] && ! py_tk_ok "$PY" && why="${why}Python 缺少 tkinter（確認彈窗要用）。"
  fi
  if [ -z "$PM" ] && [ "$BUNDLE" = 1 ]; then
    echo "  缺少 $pkgs，但不認識這個系統的包管理器，跳過（剪貼板等功能可能不可用）。"
  elif [ -z "$PM" ]; then
    [ -n "$PY" ] || fail "沒有可用的 Python 3.10 以上版本，也不認識這個系統的包管理器。請先裝 Python 3.10+（帶 venv 和 tkinter）再運行。"
  elif ask "需要先裝幾個系統組件：$pkgs
$why
（剪貼板組件用來讀寫剪貼板和輸入中文；Wayland 截圖組件用來截屏。）

現在安裝嗎？會要你輸入開機密碼。" "安裝" "跳過"; then
    install_pkgs $pkgs || echo "  系統組件沒有裝上，繼續（相應功能可能不可用）。"
    [ "$BUNDLE" = 1 ] || find_python || true
  else
    echo "  跳過了系統組件。"
  fi
fi
HAS_TK=1
if [ "$BUNDLE" = 1 ]; then
  echo "獨立版：$(sed -n 's/^version=//p' "$SRC/BUILD-INFO.txt" 2>/dev/null)，不需要 Python"
else
  [ -n "$PY" ] || fail "沒有可用的 Python 3.10 以上版本（帶 venv）。Ubuntu 22.04 / Debian 12 / Fedora 36 / openSUSE 15.5 以上的系統自帶的就可以，更舊的系統請先自行安裝 Python 3.10+。"
  py_tk_ok "$PY" || HAS_TK=0
  echo "使用 Python：$PY（$("$PY" -c 'import platform; print(platform.python_version())')）"
fi
if [ "$HAS_TK" = 0 ]; then
  echo "提示：這個 Python 沒有 tkinter，電腦上不會彈出確認窗口和提示條；高危操作會等到超時自動拒絕，或用 rcontrol host approve 命令批准。"
fi

# ---------- 2. 虛擬環境 ----------
if [ "$BUNDLE" = 1 ]; then step "2/5 安裝程序"; else step "2/5 安裝程序（需要聯網）"; fi
stop_running() {  # 停掉已經在運行的被控端（重裝時）
  local d="$1" pid
  [ -f "$d/host.pid" ] || return 0
  pid="$(cat "$d/host.pid" 2>/dev/null || true)"
  touch "$d/.stopping" 2>/dev/null || true
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    sleep 2
  fi
  rm -f "$d/host.pid" "$d/.stopping"
}
if [ -f "$MARK" ]; then old="$(cat "$MARK" 2>/dev/null || true)"; [ -n "$old" ] && [ -d "$old" ] && stop_running "$old"; fi
stop_running "$APPDIR"
mkdir -p "$APPDIR" || fail "不能建立安裝目錄 $APPDIR"
touch "$APPDIR/.rcbridge-install"            # 卸載時用來確認這是遠控橋的目錄
if [ "$BUNDLE" = 1 ]; then
  rm -rf "${APPDIR:?}/app" "${APPDIR:?}/venv"
  cp -a "$SRC/app" "$APPDIR/app" || fail "複製程序到 $APPDIR 失敗"
  cp "$SRC/BUILD-INFO.txt" "$APPDIR/app/" 2>/dev/null || true
  "$APPDIR/app/rcontrol" --version >/dev/null 2>&1 || fail "程序複製好了但運行不了：$("$APPDIR/app/rcontrol" --version 2>&1 | tail -n 3)"
  RC=("$APPDIR/app/rcontrol")
else
  rm -rf "${APPDIR:?}/app"
  # --system-site-packages：用得上系統自帶的 PyGObject（gi），托盤圖標才能用 AppIndicator 顯示菜單
  "$PY" -m venv --clear --system-site-packages "$VENV" || fail "建虛擬環境失敗。Debian/Ubuntu 上可能要先裝 python3-venv。"
  "$VENV/bin/python" -m pip --version >/dev/null 2>&1 || fail "虛擬環境裡沒有 pip。"
  ok=0
  for idx in "${PIP_INDEXES[@]}"; do
    echo "  從 $idx 安裝……"
    if "$VENV/bin/python" -m pip install -q --disable-pip-version-check --timeout 30 -i "$idx" 'aiohttp>=3.9' certifi 'pillow>=10' 'mss>=9' 'pyautogui>=0.9.54' 'pyperclip>=1.8' 'psutil>=5.9' 'pystray>=0.19' 2>/tmp/rcbridge-pip.log; then ok=1; break; fi
    echo "  這個源不行，換下一個"
  done
  [ "$ok" = 1 ] || { tail -n 6 /tmp/rcbridge-pip.log 2>/dev/null; fail "安裝依賴失敗，請檢查網絡後重試。"; }
  SITE="$("$VENV/bin/python" -c "import sysconfig; print(sysconfig.get_paths()['purelib'])")"
  [ -n "$SITE" ] && [ -d "$SITE" ] || fail "找不到虛擬環境的 site-packages"
  rm -rf "${SITE:?}/rcontrol"; cp -R "$SRC/rcontrol" "$SITE/rcontrol"; rm -rf "${SITE:?}/rcontrol/__pycache__"
  "$VENV/bin/python" -c "import rcontrol" 2>/dev/null || fail "安裝遠控橋程序失敗：無法載入 rcontrol"
  RC=("$VENV/bin/python" -m rcontrol)
fi
rm -rf "$APPDIR/scripts"; mkdir -p "$APPDIR/scripts"
cp "$SRC/scripts/uninstall-linux.sh" "$APPDIR/scripts/"
chmod +x "$APPDIR/scripts/uninstall-linux.sh"

# ---------- 3. 初始化 ----------
step "3/5 初始化"
init_args=(host init --home "$DATA" --name "$NAME" --port "$PORT" --approver "$APPROVER")
[ -n "$RELAY" ] && init_args+=(--preset-relay "$RELAY")
if [ "$FRIENDLY" = 1 ]; then
  init_out="$("${RC[@]}" "${init_args[@]}" 2>&1)" || fail "初始化失敗：$(printf '%s' "$init_out" | tail -n 6)"
else
  "${RC[@]}" "${init_args[@]}" || fail "初始化失敗。"
fi
"${RC[@]}" host consent --home "$DATA" --approver "$APPROVER" >/dev/null 2>&1 || true
RCQ=""; for a in "${RC[@]}"; do RCQ="$RCQ $(printf '%q' "$a")"; done
cat > "$APPDIR/rcontrol" <<EOF
#!/bin/bash
exec${RCQ} "\$@"
EOF
chmod +x "$APPDIR/rcontrol"

# 被控端的啟動器：同一時間只跑一份；意外退出 5 秒後重啟；從托盤「退出遠控橋」（退出碼 0）就不再重啟
cat > "$APPDIR/run-host.sh" <<EOF
#!/bin/bash
# 遠控橋被控端啟動器（安裝程序生成）
APPDIR=$(printf '%q' "$APPDIR")
exec 9>"\$APPDIR/host.lock"
if command -v flock >/dev/null 2>&1; then flock -n 9 || exit 0; fi
echo \$\$ > "\$APPDIR/host.pid"
rm -f "\$APPDIR/.stopping"
while true; do
  ${RCQ# } host run --home $(printf '%q' "$DATA") >/dev/null 2>&1
  code=\$?
  [ "\$code" = 0 ] && break
  [ -f "\$APPDIR/.stopping" ] && break
  sleep 5
done
rm -f "\$APPDIR/host.pid"
EOF
chmod +x "$APPDIR/run-host.sh"

# 桌面和應用菜單裡的啟動項
dq() { printf '"%s"' "$1"; }   # 路徑裡沒有 " ` $ \ %（前面檢查過），直接用雙引號包起來
desk() {  # desk 文件 名稱 說明 終端(true/false) 命令參數...
  local f="$1" name="$2" comment="$3" term="$4"; shift 4
  local ex="" a
  for a in "$@"; do ex="$ex $(dq "$a")"; done
  cat > "$f" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=$name
Comment=$comment
Exec=${ex# }
Icon=preferences-desktop-remote-desktop
Terminal=$term
Categories=Utility;
StartupNotify=false
EOF
  chmod +x "$f"
  command -v gio >/dev/null 2>&1 && gio set "$f" metadata::trusted true >/dev/null 2>&1 || true
}
DESK_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -n "$DESK_DIR" ] && [ "$DESK_DIR" != "$HOME" ] || DESK_DIR="$HOME/Desktop"
[ -d "$DESK_DIR" ] || DESK_DIR=""
if [ -n "$DESK_DIR" ]; then
  desk "$DESK_DIR/斷開遠程控制.desktop" "斷開遠程控制" "立即停止所有遠程控制" false "${RC[@]}" host pause --gui --home "$DATA"
  desk "$DESK_DIR/恢復遠程控制.desktop" "恢復遠程控制" "重新允許遠程控制" false "${RC[@]}" host resume --gui --home "$DATA"
fi
mkdir -p "$APPS_DIR"
desk "$APPS_DIR/rcbridge-pair.desktop" "遠控橋：連接遠程控制（輸入配對碼）" "輸入對方給的配對碼" false "${RC[@]}" host pair-gui --home "$DATA"
desk "$APPS_DIR/rcbridge-pause.desktop" "遠控橋：斷開遠程控制" "立即停止所有遠程控制" false "${RC[@]}" host pause --gui --home "$DATA"
desk "$APPS_DIR/rcbridge-resume.desktop" "遠控橋：恢復遠程控制" "重新允許遠程控制" false "${RC[@]}" host resume --gui --home "$DATA"
desk "$APPS_DIR/rcbridge-check.desktop" "遠控橋：自檢" "檢查截圖、鍵鼠、彈窗是否可用" false "${RC[@]}" host check --gui --home "$DATA"
desk "$APPS_DIR/rcbridge-uninstall.desktop" "遠控橋：卸載" "卸載遠控橋" true /bin/bash "$APPDIR/scripts/uninstall-linux.sh" --gui
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
mkdir -p "$MARK_DIR"; printf '%s\n' "$APPDIR" > "$MARK"

# ---------- 4. 配對 ----------
paired=0
if [ "$FRIENDLY" = 1 ] && [ "$DO_PAIR" = 1 ] && [ "$HAS_TK" = 1 ] && [ "$SESSION" != none ]; then
  step "4/5 輸入配對碼"
  if "${RC[@]}" host pair-gui --home "$DATA"; then paired=1; fi
else
  step "4/5 配對（之後用命令：$APPDIR/rcontrol host pair --home \"$DATA\" --relay 中繼地址 --code 配對碼，或應用菜單「遠控橋：連接遠程控制」）"
fi

# ---------- 5. 自動啟動 ----------
step "5/5 設置登錄後自動啟動"
if [ "$AUTOSTART" = 1 ]; then
  mkdir -p "$(dirname "$AUTOSTART_FILE")"
  desk "$AUTOSTART_FILE" "遠控橋被控端" "讓授權的智能體遠程控制這台電腦" false /bin/bash "$APPDIR/run-host.sh"
  printf 'X-GNOME-Autostart-enabled=true\nX-KDE-autostart-after=panel\nNoDisplay=true\n' >> "$AUTOSTART_FILE"
  if [ "$SESSION" != none ]; then   # 現在就啟動，不用等重新登錄
    if command -v setsid >/dev/null 2>&1; then setsid /bin/bash "$APPDIR/run-host.sh" >/dev/null 2>&1 < /dev/null &
    else nohup /bin/bash "$APPDIR/run-host.sh" >/dev/null 2>&1 < /dev/null & fi
    disown 2>/dev/null || true
    echo "被控端已在後台啟動，以後登錄桌面會自動運行。"
  else
    echo "沒有圖形桌面，未啟動。手動運行：bash \"$APPDIR/run-host.sh\" &"
  fi
  case "$DESKTOP" in
    *i3*|*sway*|*Hyprland*|*bspwm*|*awesome*|"")
      echo "提示：你的桌面（${DESKTOP:-未知}）可能不支持 ~/.config/autostart，可在它的配置裡加一行：bash \"$APPDIR/run-host.sh\" &" ;;
  esac
else
  echo "按要求沒有設置自動啟動。手動運行：bash \"$APPDIR/run-host.sh\" &"
fi

# ---------- 自檢和結束 ----------
check="$("${RC[@]}" host check --home "$DATA" 2>&1 | grep -E '^(!|✗)' || true)"
[ -n "$check" ] && echo "" && echo "自檢發現：" && echo "$check"
tail_msg=""
[ "$SESSION" = wayland ] && tail_msg="
注意：現在是 Wayland 桌面，鼠標鍵盤大多數窗口收不到。要完整控制，請註銷後在登錄界面選「Xorg / X11」會話。"
[ "$HAS_TK" = 0 ] && tail_msg="$tail_msg
注意：缺少 tkinter，不會彈出確認窗口。"
if [ "$paired" = 1 ]; then
  info "安裝完成，這台電腦已經可以被遠程控制。

• 被控制時屏幕上方有紅色提示條，點「斷開」就停。
• 也可以雙擊桌面「斷開遠程控制」，想恢復時雙擊「恢復遠程控制」。
  （第一次雙擊時，桌面可能要你右鍵選「允許運行」。）
• 卸載：應用菜單裡的「遠控橋：卸載」。$tail_msg"
else
  info "程序已經裝好，但還沒有輸入配對碼。

拿到配對碼後，打開應用菜單裡的「遠控橋：連接遠程控制（輸入配對碼）」輸入就行。$tail_msg"
fi
echo ""; echo "完成。安裝目錄：$APPDIR　數據目錄：$DATA"
echo "命令：$APPDIR/rcontrol host status --home \"$DATA\""
