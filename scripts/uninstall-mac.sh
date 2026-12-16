#!/bin/bash
# 卸載 macOS 被控端：停止自動啟動、刪除程序和快捷方式；默認保留數據（日誌和授權）。
#   bash uninstall-mac.sh [--remove-data] [--dir 安裝目錄] [--gui]
# 不卸載 Python（別的程序可能也在用）。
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
LABEL="space.rcbridge.host"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
MARK="$HOME/Library/Application Support/rcbridge-install-dir"
HERE="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)"
if [ -z "$DIR" ]; then
  if [ -f "$HERE/.rcbridge-install" ]; then DIR="$HERE"
  elif [ -f "$MARK" ]; then DIR="$(cat "$MARK")"
  else DIR="$HOME/Library/Application Support/RemoteControl"; fi
fi
DIR="${DIR%/}"

as_str() { local s="${1//\\/\\\\}"; s="${s//\"/\\\"}"; printf '"%s"' "$s"; }
dialog() {  # dialog 文本 按鈕1,按鈕2 → 打印點的按鈕
  local list="" b
  IFS=',' read -r -a arr <<< "$2"
  for b in "${arr[@]}"; do list="$list$(as_str "$b"),"; done
  osascript -e "button returned of (display dialog $(as_str "$1") with title \"遠控橋\" buttons {${list%,}} default button $(as_str "${arr[${#arr[@]}-1]}"))" 2>/dev/null || echo "取消"
}
msg() { echo "$1"; [ "$GUI" = 1 ] && dialog "$1" "好" >/dev/null; return 0; }

# 舊版本沒有標記文件：只有默認位置且有 venv 時才認
if [ ! -f "$DIR/.rcbridge-install" ] && ! { [ "$DIR" = "$HOME/Library/Application Support/RemoteControl" ] && [ -d "$DIR/venv" ]; }; then
  msg "沒有在 $DIR 找到遠控橋，什麼都沒有刪。"
  exit 1
fi
if [ "$GUI" = 1 ]; then
  [ "$(dialog "要卸載遠控橋嗎？卸載後這台 Mac 不能再被遠程控制。

安裝位置：$DIR" "取消,卸載")" = "卸載" ] || { echo "已取消。"; exit 0; }
  [ "$(dialog "同時刪除日誌和授權數據嗎？（以後重裝要重新配對）" "保留,一起刪除")" = "一起刪除" ] && REMOVE_DATA=1
fi
echo "卸載遠控橋：$DIR"
# 自動啟動和快捷方式只有一份：如果後來在別處重裝過（標記指向別的目錄），就不動它們
OURS=1
if [ -f "$MARK" ] && [ "$(cat "$MARK" 2>/dev/null)" != "$DIR" ]; then OURS=0; fi
if [ -f "$PLIST" ] && ! grep -qF "$DIR/" "$PLIST" 2>/dev/null; then OURS=0; fi
if [ "$OURS" = 1 ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || launchctl unload "$PLIST" >/dev/null 2>&1 || true
  rm -f "$PLIST"
  rm -rf "$HOME/Desktop/遠程控制.app" "$HOME/Desktop/斷開遠程控制.app" "$HOME/Desktop/恢復遠程控制.app" \
         "$HOME/Desktop/斷開遠程控制.command" "$HOME/Desktop/恢復遠程控制.command" \
         "$HOME/Applications/遠控橋"
fi
pkill -f "rcontrol host run --home $DIR/data/host" >/dev/null 2>&1 || true
rm -rf "$DIR/venv" "$DIR/RCBridge.app" "$DIR/rcontrol" "$DIR/scripts"
if [ -f "$MARK" ] && [ "$(cat "$MARK" 2>/dev/null)" = "$DIR" ]; then rm -f "$MARK"; fi
if [ "$REMOVE_DATA" = 1 ]; then
  rm -rf "$DIR/data"
  rm -f "$DIR/.rcbridge-install"
  rmdir "$DIR" 2>/dev/null
  msg "遠控橋已卸載，數據也已刪除。"
else
  msg "遠控橋已卸載。日誌和授權保留在 $DIR/data，需要時可以手動刪除。"
fi
