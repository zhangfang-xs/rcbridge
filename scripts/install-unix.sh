#!/usr/bin/env bash
# macOS / Linux 簡易安裝（只建虛擬環境並初始化，不設開機自啟、不建快捷方式）。
# 被控端建議改用完整安裝腳本（開機自啟、斷開/恢復快捷方式、配對窗口、卸載）：
#   macOS： bash scripts/install-mac.sh --friendly
#   Linux： bash scripts/install-linux.sh --friendly
# 中繼：    bash scripts/install-unix.sh relay   （服務器上更推薦 deploy/relay/install-relay.sh）
# 被控端（簡易）： bash scripts/install-unix.sh host home-mac
set -euo pipefail
ROLE="${1:-host}"
NAME="${2:-$(hostname)}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${RCONTROL_INSTALL:-$HOME/.rcontrol-app}"
python3 -c 'import sys; assert sys.version_info >= (3,10), "需要 Python 3.10+"'
python3 -m venv "$DEST/venv"
if [ "$ROLE" = "host" ]; then
  "$DEST/venv/bin/pip" install -q "$SRC[desktop]"
  "$DEST/venv/bin/rcontrol" host init --name "$NAME"
else
  "$DEST/venv/bin/pip" install -q "$SRC"
  echo "已安裝。初始化中繼：$DEST/venv/bin/rcontrol relay init --public-url https://你的域名"
fi
echo "命令：$DEST/venv/bin/rcontrol"
if [ "$ROLE" = "host" ]; then
  echo "檢查本機環境（權限、桌面會話）：$DEST/venv/bin/rcontrol host check"
  echo "要開機自啟和桌面快捷方式，請改用 scripts/install-mac.sh 或 scripts/install-linux.sh。"
fi
if [ "$(uname)" = "Darwin" ] && [ "$ROLE" = "host" ]; then
  echo "macOS 提示：首次截圖/控制鼠標時，請在「系統設置 → 隱私與安全性」給終端或 Python 打開「螢幕錄製」和「輔助功能」權限。"
fi
