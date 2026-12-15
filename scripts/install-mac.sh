#!/bin/bash
# RC Bridge 遠控橋 —— macOS 被控端安裝
# 用法一（給不懂電腦的人）：雙擊一鍵安裝包裡的「雙擊安裝（Mac）.command」，它會用 --friendly 調用本腳本。
# 用法二（終端）：bash scripts/install-mac.sh [--relay https://relay.example.com] [--approver local|any] [--name 名稱]
#                [--dir 安裝目錄] [--friendly] [--no-pair]
#
# 兩種安裝包都用這個腳本：
#   獨立版（腳本上一級目錄有 app-arm64/ 或 app-x64/RCBridge.app）：程序已經打包好，不需要 Python，不要開機密碼；
#   普通版：用 Python 建虛擬環境、從網上裝依賴。
# 做的事：
#   1. 普通版找 Python 3.10+（要帶 tkinter）；沒有就從華為雲 / npmmirror / python.org 下載 Python 3.13.17
#      官方安裝包，核對 SHA256 後安裝（這一步 macOS 會要你輸入開機密碼）
#   2. 獨立版把「遠控橋」程序（RCBridge.app）複製到安裝目錄（默認 ~/Library/Application Support/RemoteControl，
#      可選其他位置）；普通版在那裡建虛擬環境、裝必要的包
#   3. 初始化被控端（默認只能本機批准），彈出配對窗口
#   4. 登錄後自動啟動（LaunchAgent，用你的用戶身份運行）
#   5. 桌面放「斷開遠程控制」「恢復遠程控制」，應用程序裡放「遠控橋」文件夾（連接、卸載）
# 不會：開端口、改防火牆、裝系統服務。
set -euo pipefail

RELAY=""
APPROVER="local"
NAME="$(scutil --get ComputerName 2>/dev/null || hostname)"
FRIENDLY=0
PORT=8765
DIR=""
DO_PAIR=1
while [ $# -gt 0 ]; do
  case "$1" in
    --relay) RELAY="$2"; shift 2 ;;
    --approver) APPROVER="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --friendly) FRIENDLY=1; shift ;;
    --dir) DIR="$2"; shift 2 ;;
    --no-pair) DO_PAIR=0; shift ;;
    *) echo "不認識的參數：$1"; exit 2 ;;
  esac
done
case "$APPROVER" in local|any) ;; *) echo "--approver 只能是 local 或 any"; exit 2 ;; esac

SRC="$(cd "$(dirname "$0")/.." && pwd)"
# 獨立版：按這台 Mac 的芯片選程序（Apple 芯片 arm64，Intel x64）；沒有對應的就試另一個（Apple 芯片可用 Rosetta 跑 Intel 版）
BUNDLE=0; BUNDLE_APP=""
MACH="$(uname -m)"; [ "$MACH" = x86_64 ] && MACH=x64
for cand in "$SRC/app-$MACH/RCBridge.app" "$SRC/app-arm64/RCBridge.app" "$SRC/app-x64/RCBridge.app"; do
  if [ -d "$cand" ]; then BUNDLE=1; BUNDLE_APP="$cand"; break; fi
done
DEFAULT_DIR="$HOME/Library/Application Support/RemoteControl"
MARK="$HOME/Library/Application Support/rcbridge-install-dir"   # 記錄裝在哪，重裝時默認裝回原處
LABEL="space.rcbridge.host"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
MENU="$HOME/Applications/遠控橋"

PY_VERSION="3.13.17"
PY_FILE="python-$PY_VERSION-macos11.pkg"
PY_SHA256="3053592af66128269efab37fe7851a4894920b27c442aeec99ce4d34d17c07e3"   # 來自 python.org 發布頁
PY_MIRRORS=(
  "https://mirrors.huaweicloud.com/python/$PY_VERSION/$PY_FILE"
  "https://registry.npmmirror.com/-/binary/python/$PY_VERSION/$PY_FILE"
  "https://www.python.org/ftp/python/$PY_VERSION/$PY_FILE"
)
PIP_INDEXES=("https://pypi.tuna.tsinghua.edu.cn/simple/" "https://mirrors.aliyun.com/pypi/simple/" "https://pypi.org/simple/")

# AppleScript 字符串轉義
as_str() { local s="${1//\\/\\\\}"; s="${s//\"/\\\"}"; printf '"%s"' "$s"; }

box() {  # box 文本 [按鈕1,按鈕2]；返回點擊的按鈕名
  [ "$FRIENDLY" = 1 ] || { echo "$1"; return 0; }
  local buttons="${2:-好}" list="" b
  IFS=',' read -r -a arr <<< "$buttons"
  for b in "${arr[@]}"; do list="$list$(as_str "$b"),"; done
  list="{${list%,}}"
  osascript -e "button returned of (display dialog $(as_str "$1") with title \"遠控橋\" buttons $list default button $(as_str "${arr[${#arr[@]}-1]}"))" 2>/dev/null || echo "取消"
}
fail() {
  echo ""; echo "出錯了：$1"
  box "出錯了：$1

可以把終端窗口截圖發給幫你安裝的人。" >/dev/null
  exit 1
}
step() { echo ""; echo "== $1"; }

[ "$(uname -s)" = "Darwin" ] || fail "這個腳本只用於 macOS。Linux 請用 install-linux.sh。"
[ "$(id -u)" != 0 ] || fail "請不要用 sudo 運行。被控端要以你平時登錄的用戶身份運行；安裝 Python 時會單獨問你要密碼。"
if [ "$BUNDLE" = 1 ]; then
  case "$BUNDLE_APP" in
    */app-arm64/*) [ "$MACH" = arm64 ] || fail "這個安裝包裡只有 Apple 芯片版，這台是 Intel 芯片的 Mac。請向給你安裝包的人要 Intel 版，或用普通版安裝包。" ;;
    */app-x64/*)
      if [ "$MACH" = arm64 ] && ! arch -x86_64 /usr/bin/true >/dev/null 2>&1; then
        fail "這個安裝包裡只有 Intel 版，這台 Apple 芯片的 Mac 要先裝 Rosetta：打開「終端」，輸入 softwareupdate --install-rosetta 回車，裝好後再雙擊安裝。"
      fi ;;
  esac
  sw="$(sw_vers -productVersion 2>/dev/null || echo 99)"
  [ "${sw%%.*}" -ge 11 ] 2>/dev/null || fail "獨立版需要 macOS 11 或更新的系統，這台是 $sw。請用普通版安裝包。"
fi

if [ "$FRIENDLY" = 1 ]; then
  relay_line=""; [ -n "$RELAY" ] && relay_line="
連接的中繼：${RELAY#https://}"
  if [ -z "$DIR" ] && [ -f "$MARK" ]; then DIR="$(cat "$MARK" 2>/dev/null || true)"; fi
  while true; do
    target="${DIR:-$DEFAULT_DIR}"
    r="$(box "要在這台 Mac 上安裝遠控橋嗎？$relay_line

裝好後，對方給你一個配對碼，你輸入它，他的智能體就能遠程操作這台電腦。
• 高危操作（改文件、運行命令等）會先彈窗問你，只有你在電腦前點「批准」才會做。
• 被控制時屏幕上方有紅色提示條，隨時可以點「斷開」。
$( [ "$BUNDLE" = 1 ] && echo "• 大約 1 分鐘，不需要 Python，也不用輸入開機密碼。" || echo "• 需要聯網，大約 3～10 分鐘。中途 macOS 可能要你輸入開機密碼（安裝 Python 時）。" )

安裝位置：$target" "取消,選擇其他位置,安裝")"
    case "$r" in
      安裝) break ;;
      選擇其他位置)
        picked="$(osascript -e 'POSIX path of (choose folder with prompt "選擇要把遠控橋裝在哪個文件夾裡（會在裡面新建 RemoteControl）")' 2>/dev/null || true)"
        if [ -n "$picked" ]; then
          picked="${picked%/}"
          if [ "$(basename "$picked")" = "RemoteControl" ]; then DIR="$picked"; else DIR="$picked/RemoteControl"; fi
          if ! mkdir -p "$DIR" 2>/dev/null || ! touch "$DIR/.write-test" 2>/dev/null; then
            box "這個位置不能寫入，請換一個文件夾（比如你自己的「文稿」裡）。" >/dev/null; DIR=""
          else rm -f "$DIR/.write-test"; fi
        fi ;;
      *) echo "已取消，沒有做任何改動。"; exit 0 ;;
    esac
  done
fi
APPDIR="${DIR:-$DEFAULT_DIR}"
APPDIR="${APPDIR%/}"
case "$APPDIR" in /*) ;; *) APPDIR="$(pwd)/$APPDIR" ;; esac
[ "$APPDIR" != "$HOME" ] && [ "$APPDIR" != "/" ] || fail "安裝目錄不能是個人文件夾或根目錄本身。"
case "$APPDIR" in *'"'*|*'`'*|*'$'*|*'\'*) fail "安裝目錄的路徑裡不能有 \" \` \$ \\ 這些符號，請換一個位置。" ;; esac
DATA="$APPDIR/data/host"
VENV="$APPDIR/venv"
echo "安裝目錄：$APPDIR"

# ---------- 1. Python ----------
if [ "$BUNDLE" = 1 ]; then
  step "1/5 獨立版，不需要 Python（$(basename "$(dirname "$BUNDLE_APP")")）"
else
  step "1/5 檢查 Python"
  py_ok() {  # $1 = python 路徑；要求 3.10+ 且有 tkinter
    "$1" -c 'import sys, tkinter; assert sys.version_info >= (3, 10); tkinter.Tcl()' >/dev/null 2>&1
  }
  PY=""
  if [ -n "${RC_PYTHON:-}" ] && py_ok "$RC_PYTHON"; then PY="$RC_PYTHON"; fi   # 可手動指定
  # 優先 python.org 版（新到舊），再看 Homebrew；不用系統自帶的 /usr/bin/python3（版本太舊）
  for v in 3.14 3.13 3.12 3.11 3.10; do
    [ -n "$PY" ] && break
    c="/Library/Frameworks/Python.framework/Versions/$v/bin/python3"
    if [ -x "$c" ] && py_ok "$c"; then PY="$c"; break; fi
  done
  if [ -z "$PY" ]; then
    for c in /opt/homebrew/bin/python3 /usr/local/bin/python3; do
      if [ -x "$c" ] && py_ok "$c"; then PY="$c"; break; fi
    done
  fi
  if [ -z "$PY" ]; then
    echo "沒有找到可用的 Python（3.10 以上、帶 tkinter），現在下載官方 Python $PY_VERSION 安裝包……"
    TMPPKG="$(mktemp -d /tmp/rcbridge.XXXXXX)/python.pkg"
    got=0
    for u in "${PY_MIRRORS[@]}"; do
      echo "  下載：$u"
      if curl -fL --connect-timeout 15 --retry 2 -o "$TMPPKG" "$u"; then
        sum="$(shasum -a 256 "$TMPPKG" | awk '{print $1}')"
        if [ "$sum" = "$PY_SHA256" ]; then got=1; break; fi
        echo "  校驗不對，換下一個地址"
      fi
    done
    [ "$got" = 1 ] || fail "下載 Python 失敗，請檢查網絡後重試。"
    echo "  校驗通過。macOS 會要你輸入開機密碼來安裝 Python……"
    osascript -e "do shell script \"installer -pkg \" & quoted form of $(as_str "$TMPPKG") & \" -target /\" with administrator privileges" \
      || fail "Python 沒有裝上（可能點了取消）。"
    rm -rf "$(dirname "$TMPPKG")"
    PY="/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"
    py_ok "$PY" || fail "Python 安裝後仍不可用。"
  fi
  echo "使用 Python：$PY（$("$PY" -c 'import platform; print(platform.python_version())')）"
fi

# ---------- 2. 虛擬環境 ----------
if [ "$BUNDLE" = 1 ]; then step "2/5 安裝程序"; else step "2/5 安裝程序（需要聯網）"; fi
# 重裝時先停掉正在運行的被控端，再重建虛擬環境
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || launchctl unload "$PLIST" >/dev/null 2>&1 || true
mkdir -p "$APPDIR" || fail "不能建立安裝目錄 $APPDIR"
touch "$APPDIR/.rcbridge-install"            # 卸載時用來確認這是遠控橋的目錄
if [ "$BUNDLE" = 1 ]; then
  rm -rf "${APPDIR:?}/RCBridge.app" "${APPDIR:?}/venv"
  ditto "$BUNDLE_APP" "$APPDIR/RCBridge.app" || fail "複製程序到 $APPDIR 失敗"
  xattr -dr com.apple.quarantine "$APPDIR/RCBridge.app" >/dev/null 2>&1 || true
  RC=("$APPDIR/RCBridge.app/Contents/MacOS/rcontrol")
  "${RC[@]}" --version >/dev/null 2>&1 || fail "程序複製好了但運行不了：$("${RC[@]}" --version 2>&1 | tail -n 3)"
else
  rm -rf "${APPDIR:?}/RCBridge.app"
  "$PY" -m venv --clear "$VENV" || fail "建虛擬環境失敗。"
  "$VENV/bin/python" -m pip --version >/dev/null 2>&1 || fail "虛擬環境裡沒有 pip。"
  ok=0
  for idx in "${PIP_INDEXES[@]}"; do
    echo "  從 $idx 安裝……"
    if "$VENV/bin/python" -m pip install -q --disable-pip-version-check -i "$idx" 'aiohttp>=3.9' certifi 'pillow>=10' 'mss>=9' 'pyautogui>=0.9.54' 'pyperclip>=1.8' 'psutil>=5.9' 'pystray>=0.19' 2>/tmp/rcbridge-pip.log; then ok=1; break; fi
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
cp "$SRC/scripts/uninstall-mac.sh" "$APPDIR/scripts/"

# ---------- 3. 初始化 ----------
step "3/5 初始化"
init_args=(host init --home "$DATA" --name "$NAME" --port "$PORT" --approver "$APPROVER")
[ -n "$RELAY" ] && init_args+=(--preset-relay "$RELAY")
if [ "$FRIENDLY" = 1 ]; then   # 不把本機管理令牌顯示在給別人看的窗口裡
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

# 桌面和「應用程序/遠控橋」裡的小程序（用系統自帶的 osacompile 生成，雙擊不會開終端）
make_app() {  # make_app 路徑.app 命令參數...
  local dest="$1"; shift
  local cmd="" a
  for a in "${RC[@]}" "$@"; do cmd="$cmd $(printf '%q' "$a")"; done
  rm -rf "$dest"
  if ! osacompile -o "$dest" -e "do shell script $(as_str "$cmd > /dev/null 2>&1 &")" >/dev/null 2>&1; then
    dest="${dest%.app}.command"
    printf '#!/bin/bash\n%s\n' "$cmd" > "$dest"; chmod +x "$dest"
  fi
}
mkdir -p "$MENU"
make_app "$HOME/Desktop/斷開遠程控制.app" host pause --gui --home "$DATA"
make_app "$HOME/Desktop/恢復遠程控制.app" host resume --gui --home "$DATA"
make_app "$MENU/斷開遠程控制.app" host pause --gui --home "$DATA"
make_app "$MENU/恢復遠程控制.app" host resume --gui --home "$DATA"
make_app "$MENU/連接遠程控制（輸入配對碼）.app" host pair-gui --home "$DATA"
cat > "$MENU/卸載遠控橋.command" <<EOF
#!/bin/bash
bash $(printf '%q' "$APPDIR/scripts/uninstall-mac.sh") --gui --dir $(printf '%q' "$APPDIR")
EOF
chmod +x "$MENU/卸載遠控橋.command"

# ---------- 4. 配對 ----------
paired=0
mkdir -p "$(dirname "$MARK")" && printf '%s\n' "$APPDIR" > "$MARK"
if [ "$FRIENDLY" = 1 ] && [ "$DO_PAIR" = 1 ]; then
  step "4/5 輸入配對碼"
  if "${RC[@]}" host pair-gui --home "$DATA"; then paired=1; fi
else
  step "4/5 配對（之後用命令：$APPDIR/rcontrol host pair --home \"$DATA\" --relay 中繼地址 --code 配對碼）"
fi

# ---------- 5. 自動啟動 ----------
step "5/5 設置登錄後自動啟動"
mkdir -p "$HOME/Library/LaunchAgents" "$DATA"
x() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
$(for a in "${RC[@]}"; do printf '    <string>%s</string>\n' "$(x "$a")"; done)
    <string>host</string><string>run</string><string>--home</string><string>$(x "$DATA")</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$(x "$DATA/launchd.log")</string>
  <key>StandardErrorPath</key><string>$(x "$DATA/launchd.log")</string>
</dict>
</plist>
EOF
if ! launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null; then
  launchctl load -w "$PLIST" 2>/dev/null || echo "（自動啟動沒設上，可以手動運行：$APPDIR/rcontrol host run --home \"$DATA\"）"
fi

PNAME="Python"; PADD=""
[ "$BUNDLE" = 1 ] && { PNAME="遠控橋"; PADD="（列表裡沒有就點 + 號，選安裝目錄裡的 RCBridge.app）"; }
PERM="還差一步：macOS 要你允許遠控橋截圖和操作鼠標鍵盤。
• 系統可能會彈出「$PNAME 想要錄製屏幕」「$PNAME 想要控制這台電腦」，點「打開系統設置」。
• 接下來也會自動打開「系統設置 → 隱私與安全性」：在「輔助功能」和「屏幕錄製」（新系統叫「屏幕與系統錄音」）裡打開「$PNAME」的開關$PADD。
• 打開開關後，雙擊桌面「恢復遠程控制」或註銷再登錄，讓設置生效。"
if [ "$paired" = 1 ]; then
  box "安裝完成，這台 Mac 已經可以被遠程控制。

• 被控制時屏幕上方有紅色提示條，點「斷開」就停。
• 也可以雙擊桌面「斷開遠程控制」，想恢復時雙擊「恢復遠程控制」。
• 卸載：打開「應用程序 → 遠控橋 → 卸載遠控橋」。

$PERM" >/dev/null
else
  box "程序已經裝好，但還沒有輸入配對碼。

拿到配對碼後，打開「應用程序 → 遠控橋 → 連接遠程控制（輸入配對碼）」輸入就行。

$PERM" >/dev/null
fi
if [ "$FRIENDLY" = 1 ]; then
  open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility" >/dev/null 2>&1 || true
  sleep 1
  open "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture" >/dev/null 2>&1 || true
fi
echo ""; echo "完成。數據目錄：$DATA"
