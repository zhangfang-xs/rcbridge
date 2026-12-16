#!/bin/bash
# 卸載 Linux 被控端：停止運行和自動啟動、刪除程序和快捷方式；默認保留數據（日誌和授權）。
#   bash uninstall-linux.sh [--remove-data] [--dir 安裝目錄] [--gui]
# 不卸載 Python 和系統組件（別的程序可能也在用）。
set -uo pipefail
REMOVE_DATA=0
GUI=0
DIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    --remove-data) REMOVE_DATA=1; shift ;;
    --gui) GUI=1; shift ;;
    --dir) DIR="$2"; shift 2 ;;
    *) echo "不認識的參數：$1"; exit 2 ;;
  esac
done
MARK="${XDG_CONFIG_HOME:-$HOME/.config}/rcbridge/install-dir"
HERE="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)"
if [ -z "$DIR" ]; then
  if [ -f "$HERE/.rcbridge-install" ]; then DIR="$HERE"               # 從安裝目錄裡的副本運行
  elif [ -f "$MARK" ]; then DIR="$(cat "$MARK")"
  else DIR="${XDG_DATA_HOME:-$HOME/.local/share}/RemoteControl"; fi
fi
DIR="${DIR%/}"

msg() {
  echo "$1"
  if [ "$GUI" = 1 ] && command -v zenity >/dev/null 2>&1; then zenity --info --no-markup --title="遠控橋" --text="$1" 2>/dev/null || true
  elif [ "$GUI" = 1 ] && command -v kdialog >/dev/null 2>&1; then kdialog --title "遠控橋" --msgbox "$1" 2>/dev/null || true; fi
}
ask() {
  if [ "$GUI" = 1 ] && command -v zenity >/dev/null 2>&1; then
    zenity --question --no-markup --title="遠控橋" --text="$1" --ok-label="$2" --cancel-label="$3" 2>/dev/null; return
  elif [ "$GUI" = 1 ] && command -v kdialog >/dev/null 2>&1; then
    kdialog --title "遠控橋" --yes-label "$2" --no-label "$3" --yesno "$1" 2>/dev/null; return
  fi
  [ -t 0 ] || return 1
  local a; read -r -p "$1（y = $2，其他 = $3）：" a; [ "$a" = y ] || [ "$a" = Y ]
}

if [ ! -f "$DIR/.rcbridge-install" ]; then
  msg "沒有在 $DIR 找到遠控橋，什麼都沒有刪。"
  exit 1
fi
if [ "$GUI" = 1 ]; then
  ask "要卸載遠控橋嗎？卸載後這台電腦不能再被遠程控制。

安裝位置：$DIR" "卸載" "取消" || { echo "已取消。"; exit 0; }
  ask "同時刪除日誌和授權數據嗎？（以後重裝要重新配對）" "一起刪除" "保留" && REMOVE_DATA=1
fi
echo "卸載遠控橋：$DIR"

# 停止運行
touch "$DIR/.stopping" 2>/dev/null
if [ -f "$DIR/host.pid" ]; then
  pid="$(cat "$DIR/host.pid" 2>/dev/null)"
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null
  fi
fi
for p in $(pgrep -f "rcontrol host run --home $DIR/data/host" 2>/dev/null); do kill -TERM "$p" 2>/dev/null; done
sleep 1

# 自動啟動、菜單、桌面：只刪指向這個安裝目錄的（如果後來在別處重裝過，不動新的那份）
rm_if_ours() { local f; for f in "$@"; do [ -f "$f" ] && grep -qF "$DIR/" "$f" 2>/dev/null && rm -f "$f"; done; return 0; }
rm_if_ours "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/rcbridge-host.desktop"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
rm_if_ours "$APPS"/rcbridge-pair.desktop "$APPS"/rcbridge-toggle.desktop "$APPS"/rcbridge-pause.desktop "$APPS"/rcbridge-resume.desktop \
      "$APPS"/rcbridge-check.desktop "$APPS"/rcbridge-uninstall.desktop
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" >/dev/null 2>&1
DESK="$(xdg-user-dir DESKTOP 2>/dev/null)"; [ -n "$DESK" ] || DESK="$HOME/Desktop"
for d in "$DESK" "$HOME/Desktop"; do rm_if_ours "$d/遠程控制.desktop" "$d/斷開遠程控制.desktop" "$d/恢復遠程控制.desktop"; done

# 程序
rm -rf "$DIR/venv" "$DIR/app" "$DIR/scripts"
rm -f "$DIR/rcontrol" "$DIR/run-host.sh" "$DIR/host.pid" "$DIR/host.lock" "$DIR/.stopping"
if [ -f "$MARK" ] && [ "$(cat "$MARK" 2>/dev/null)" = "$DIR" ]; then rm -f "$MARK"; rmdir "$(dirname "$MARK")" 2>/dev/null; fi
if [ "$REMOVE_DATA" = 1 ]; then
  rm -rf "$DIR/data"
  rm -f "$DIR/.rcbridge-install"
  rmdir "$DIR" 2>/dev/null
  msg "遠控橋已卸載，數據也已刪除。"
else
  msg "遠控橋已卸載。日誌和授權保留在 $DIR/data，需要時可以手動刪除。"
fi
