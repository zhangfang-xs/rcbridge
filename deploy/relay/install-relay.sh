#!/usr/bin/env bash
# 遠控橋中繼：一條命令裝好（中繼 + HTTPS + 開機自啟）。需要 root。
#
# 用法：
#   sudo bash install-relay.sh rc.example.com      # 用域名（先把域名解析到這台服務器）
#   sudo bash install-relay.sh 203.0.113.10        # 沒有域名：公網 IP + Let's Encrypt IP 證書（只支持沒有其他網站的服務器）
#
# HTTPS 怎麼做（自動判斷，也可用 RC_WEB=nginx|caddy|none 指定）：
#   - 服務器上已經有 Nginx（已經在跑網站）：新增一個獨立的 Nginx 配置文件給這個域名，
#     不改你現有的網站配置；改之前整份 /etc/nginx 打包備份，nginx -t 檢查不通過就自動撤回。
#     證書：已有就直接用；沒有就用 certbot 申請（會問你郵箱和是否同意 Let's Encrypt 條款，由你回答）。
#   - 80/443 沒被佔用：裝 Caddy，自動申請和續期證書。
#   - 80/443 被 Nginx 以外的程序佔用：停下來，不動任何東西。
#
# 可選環境變量：
#   RC_WEB=nginx|caddy|none                              指定 HTTPS 方式（none：你自己處理）
#   RC_CERT=/path/fullchain.pem RC_KEY=/path/privkey.pem  Nginx 模式下用你已有的證書
#   RC_PIP_INDEX=https://mirrors.aliyun.com/pypi/simple/  指定 pip 鏡像（默認源失敗時自動改用阿里雲鏡像）
#
# 中繼只監聽 127.0.0.1:8770，不要在安全組放行 8770。重複運行是安全的：已有的數據和令牌會保留。
set -euo pipefail

ADDR="${1:?請提供公網 IP 或域名，例如：sudo bash install-relay.sh 203.0.113.10}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$(cd "$HERE/../.." && pwd)"
[ "$(id -u)" = 0 ] || { echo "請用 root 運行（前面加 sudo）"; exit 1; }

IS_IP=0
if [[ "$ADDR" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ || "$ADDR" == *:* ]]; then IS_IP=1; fi
URL_HOST="$ADDR"; [[ "$ADDR" == *:* ]] && URL_HOST="[$ADDR]"

port_users() { (ss -ltnpH "( sport = :80 or sport = :443 )" 2>/dev/null || true) | { grep -o 'users:(("[^"]*' || true; } | sed 's/users:(("//' | sort -u | tr '\n' ' '; }
WEB="${RC_WEB:-auto}"
if [ "$WEB" = auto ]; then
  USERS="$(port_users)"
  if command -v nginx >/dev/null 2>&1 && { systemctl is-active --quiet nginx 2>/dev/null || [[ "$USERS" == *nginx* ]]; }; then
    WEB=nginx
  elif [ -n "${USERS// /}" ]; then
    echo "80/443 端口已被這些程序佔用：$USERS"
    echo "為了不影響現有服務，腳本停在這裡，沒有改動任何東西。可以用 RC_WEB=none 只裝中繼，自己配置 HTTPS 轉發到 127.0.0.1:8770。"
    exit 1
  else
    WEB=caddy
  fi
fi
P8770="$( (ss -ltnpH "( sport = :8770 )" 2>/dev/null || true) | head -1)"
if [ -n "$P8770" ] && ! systemctl is-active --quiet rcontrol-relay 2>/dev/null; then
  echo "本機 8770 端口已被別的程序佔用，中繼要用這個端口，腳本停在這裡，沒有改動任何東西："; echo "$P8770"; exit 1
fi
case "$WEB" in nginx|caddy|none) ;; *) echo "RC_WEB 只能是 nginx / caddy / none"; exit 1;; esac
echo "HTTPS 方式：$WEB"

if [ "$WEB" = nginx ]; then
  [ "$IS_IP" = 1 ] && { echo "這台服務器已有 Nginx，請用域名安裝（例如 rc.你的域名），IP 方式只適合沒有其他網站的服務器。"; exit 1; }
  command -v nginx >/dev/null 2>&1 || { echo "沒找到 nginx 命令"; exit 1; }
  if ! nginx -t >/dev/null 2>&1; then
    echo "你現有的 Nginx 配置檢查（nginx -t）本來就不通過，腳本不碰它。請先修好再運行。"; nginx -t || true; exit 1
  fi
  NGX_DUMP="$(nginx -T 2>/dev/null)"
  # 保護 VPN 等其他服務：443 被 Nginx 以外的程序佔用，或 Nginx 用 stream 按域名分流端口時，停下不動
  U443="$( (ss -ltnpH "( sport = :443 )" 2>/dev/null || true) | { grep -o 'users:(("[^"]*' || true; } | sed 's/users:(("//' | sort -u | { grep -v '^nginx$' || true; } | tr '\n' ' ')"
  if [ -n "${U443// /}" ]; then
    echo "443 端口上除了 Nginx 還有：$U443（可能是 VPN）。為了不影響它，腳本停在這裡，沒有改動任何東西。"; exit 1
  fi
  if grep -Eq '^[[:space:]]*stream[[:space:]]*\{' <<<"$NGX_DUMP" && [ "${RC_NGINX_STREAM_OK:-0}" != 1 ]; then
    echo "你的 Nginx 裡有 stream 配置（常見於 VPN 或按域名分流 443 端口）。為了不影響它，腳本停在這裡，沒有改動任何東西。"
    echo "請把 nginx -T 裡 stream 那一段的 listen 和 server_name/map 發給我，我按你的分流方式改好再裝。"; exit 1
  fi
  # 只看別的配置文件（排除我們自己的 rcontrol-relay.conf），裡面有這個域名就停下
  OTHERS="$(awk '/^# configuration file /{skip=($4 ~ /\/rcontrol-relay\.conf:$/)} !skip' <<<"$NGX_DUMP")"
  ADDR_RE="${ADDR//./\\.}"
  if grep -Eq "server_name[^;]*[[:space:]]${ADDR_RE}([[:space:];]|$)" <<<"$OTHERS"; then
    echo "現有 Nginx 配置裡已經有 $ADDR 這個域名，為了不覆蓋你的網站，腳本停在這裡，沒有改動任何東西。請換一個子域名（例如 yk.你的域名）。"; exit 1
  fi
  if grep -Eq "include[[:space:]]+/etc/nginx/conf\.d/\*\.conf" <<<"$NGX_DUMP"; then
    NGX_CONF=/etc/nginx/conf.d/rcontrol-relay.conf; NGX_LINK=""
  elif grep -Eq "include[[:space:]]+/etc/nginx/sites-enabled/" <<<"$NGX_DUMP"; then
    NGX_CONF=/etc/nginx/sites-available/rcontrol-relay.conf; NGX_LINK=/etc/nginx/sites-enabled/rcontrol-relay.conf
  else
    echo "找不到 Nginx 的 conf.d 或 sites-enabled 目錄。請用 RC_WEB=none 只裝中繼，再參照 deploy/relay/nginx-rcontrol.conf 手動添加。"; exit 1
  fi
  RESOLVED="$( (getent ahostsv4 "$ADDR" 2>/dev/null || true) | awk 'NR==1{print $1}')"
  if [ -z "$RESOLVED" ]; then
    echo "提醒：$ADDR 現在還解析不到 IP。請先在域名後台加一條 A 記錄指向這台服務器，否則申請證書會失敗。"
  else
    echo "   $ADDR 解析到 $RESOLVED（應該是這台服務器的公網 IP）"
  fi
fi

have() { command -v "$1" >/dev/null 2>&1; }
pkg_install() {
  if have apt-get; then DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
  elif have dnf; then dnf install -y "$@"
  elif have yum; then yum install -y "$@"
  else echo "找不到包管理器，請手動安裝：$*"; return 1; fi
}
find_py() {
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if have "$c" && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then
      command -v "$c"; return 0
    fi
  done
  return 1
}

echo "== 1/5 準備 Python（需要 3.10 或更新）"
PY="$(find_py || true)"
if [ -z "$PY" ]; then
  if have apt-get; then apt-get update -y && pkg_install python3 python3-venv
  else pkg_install python3.11 || pkg_install python3.12 || true; fi
  PY="$(find_py || true)"
fi
[ -n "$PY" ] || { echo "裝不上 Python 3.10+，請手動安裝後重跑"; exit 1; }
if ! "$PY" -c 'import ensurepip' 2>/dev/null && have apt-get; then
  pkg_install python3-venv "$(basename "$PY")-venv" || pkg_install python3-venv || true
fi
echo "   使用 $PY（$("$PY" --version)）"

echo "== 2/5 安裝中繼到 /opt/rcontrol"
id rcontrol >/dev/null 2>&1 || useradd --system --home /var/lib/rcontrol --shell /usr/sbin/nologin rcontrol
mkdir -p /opt/rcontrol /var/lib/rcontrol
[ -x /opt/rcontrol/venv/bin/pip ] || "$PY" -m venv /opt/rcontrol/venv
PIP=(/opt/rcontrol/venv/bin/pip install -q --upgrade)
if [ -n "${RC_PIP_INDEX:-}" ]; then
  "${PIP[@]}" -i "$RC_PIP_INDEX" "$SRC"
elif ! timeout 300 "${PIP[@]}" "$SRC"; then
  echo "   默認源太慢或失敗，改用阿里雲 PyPI 鏡像"
  "${PIP[@]}" -i https://mirrors.aliyun.com/pypi/simple/ "$SRC"
fi
chown -R rcontrol:rcontrol /var/lib/rcontrol

INIT_OUT=""
if [ ! -f /var/lib/rcontrol/relay/config.json ]; then
  INIT_OUT="$(sudo -u rcontrol env RCONTROL_HOME=/var/lib/rcontrol /opt/rcontrol/venv/bin/rcontrol relay init \
    --listen 127.0.0.1 --port 8770 --public-url "https://$URL_HOST")"
else
  echo "   已初始化過，保留原來的數據和令牌"
fi

echo "== 3/5 開機自啟（systemd）"
install -m 644 "$HERE/rcontrol-relay.service" /etc/systemd/system/rcontrol-relay.service
systemctl daemon-reload
systemctl enable rcontrol-relay >/dev/null 2>&1
systemctl restart rcontrol-relay

if [ "$WEB" = caddy ]; then
  echo "== 4/5 安裝 Caddy（自動申請和續期 HTTPS 證書）"
  caddy_ok() { have caddy && caddy version 2>/dev/null | grep -Eq '^v2\.(1[0-9]|[2-9][0-9])\.'; }
  if ! caddy_ok; then
    if have apt-get; then
      pkg_install debian-keyring debian-archive-keyring apt-transport-https curl gnupg || true
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg || true
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list || true
      apt-get update -y && pkg_install caddy || true
    elif have dnf; then
      dnf install -y 'dnf-command(copr)' || true
      dnf copr enable -y @caddy/caddy || true
      dnf install -y caddy || true
    fi
  fi
  if ! caddy_ok; then
    echo "   改用官方下載地址安裝 Caddy"
    ARCH="$(uname -m)"; case "$ARCH" in x86_64) ARCH=amd64;; aarch64|arm64) ARCH=arm64;; esac
    curl -fsSL "https://caddyserver.com/api/download?os=linux&arch=$ARCH" -o /usr/local/bin/caddy.new
    chmod 755 /usr/local/bin/caddy.new && mv /usr/local/bin/caddy.new /usr/local/bin/caddy
    hash -r
    id caddy >/dev/null 2>&1 || useradd --system --home /var/lib/caddy --create-home --shell /usr/sbin/nologin caddy
    cat > /etc/systemd/system/caddy.service <<'UNIT'
[Unit]
Description=Caddy
After=network-online.target
Wants=network-online.target
[Service]
User=caddy
Group=caddy
ExecStart=/usr/local/bin/caddy run --environ --config /etc/caddy/Caddyfile
ExecReload=/usr/local/bin/caddy reload --config /etc/caddy/Caddyfile --force
AmbientCapabilities=CAP_NET_BIND_SERVICE
Restart=on-failure
LimitNOFILE=1048576
[Install]
WantedBy=multi-user.target
UNIT
    systemctl daemon-reload
  fi
  caddy_ok || { echo "需要 Caddy 2.10 或更新（申請 IP 證書要用），請手動升級後重跑"; exit 1; }

  echo "== 5/5 寫入 Caddy 配置"
  mkdir -p /etc/caddy
  [ -f /etc/caddy/Caddyfile ] && cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak.$(date +%s)"
  if [ "$IS_IP" = 1 ]; then
    sed -e "s/__ADDR__/$ADDR/g" "$HERE/Caddyfile.ip" > /etc/caddy/Caddyfile
  else
    sed -e "s/rc\.example\.com/$ADDR/g" "$HERE/Caddyfile" > /etc/caddy/Caddyfile
  fi
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null
  systemctl enable caddy >/dev/null 2>&1 || true
  systemctl restart caddy
fi


if [ "$WEB" = nginx ]; then
  echo "== 4/5 備份現有 Nginx 配置"
  TS="$(date +%Y%m%d-%H%M%S)"
  BK="/root/nginx-backup-$TS.tar.gz"
  tar czf "$BK" -C / etc/nginx
  echo "   已備份到 $BK（恢復：tar xzf $BK -C / && nginx -t && systemctl reload nginx）"

  ngx_apply() {  # 寫入我們自己的文件，檢查不通過就撤回
    local content="$1"
    local had_old=0
    [ -f "$NGX_CONF" ] && { cp "$NGX_CONF" "$NGX_CONF.prev"; had_old=1; }
    printf '%s\n' "$content" > "$NGX_CONF"
    [ -n "$NGX_LINK" ] && ln -sf "$NGX_CONF" "$NGX_LINK"
    if nginx -t >/dev/null 2>&1; then
      systemctl reload nginx || nginx -s reload
      rm -f "$NGX_CONF.prev"
      return 0
    fi
    echo "   新配置檢查不通過，已撤回，你原來的網站不受影響："
    nginx -t 2>&1 | tail -5 || true
    if [ "$had_old" = 1 ]; then mv "$NGX_CONF.prev" "$NGX_CONF"; else rm -f "$NGX_CONF"; [ -n "$NGX_LINK" ] && rm -f "$NGX_LINK"; fi
    return 1
  }

  echo "== 5/5 給 $ADDR 配置 HTTPS"
  mkdir -p /var/www/rcontrol-acme
  CERT="${RC_CERT:-}"; KEY="${RC_KEY:-}"
  if [ -z "$CERT" ] && [ -f "/etc/letsencrypt/live/$ADDR/fullchain.pem" ]; then
    CERT="/etc/letsencrypt/live/$ADDR/fullchain.pem"; KEY="/etc/letsencrypt/live/$ADDR/privkey.pem"
    echo "   使用已有證書 $CERT"
  fi
  if [ -z "$CERT" ]; then
    # 先只開 80 端口，讓 Let's Encrypt 能驗證這個域名
    HTTP_ONLY="$(sed -e "s/__DOMAIN__/$ADDR/g" "$HERE/nginx-rcontrol.conf" | awk '/^server \{/{n++} n==1' | sed '/^server {/,$!d')"
    rm -f "$NGX_CONF.before"; [ -f "$NGX_CONF" ] && cp "$NGX_CONF" "$NGX_CONF.before"
    ngx_apply "$HTTP_ONLY" || { rm -f "$NGX_CONF.before"; exit 1; }
    if ! command -v certbot >/dev/null 2>&1; then
      echo "   安裝 certbot"
      pkg_install certbot || { have dnf && dnf install -y epel-release && dnf install -y certbot; } || true
    fi
    command -v certbot >/dev/null 2>&1 || { echo "裝不上 certbot。可以自己準備證書後用 RC_CERT=... RC_KEY=... 重跑。"; exit 1; }
    echo "   申請證書（certbot 可能問你郵箱和是否同意 Let's Encrypt 條款，請自己回答）"
    if ! certbot certonly --webroot -w /var/www/rcontrol-acme -d "$ADDR"; then
      echo "證書申請失敗：請確認 $ADDR 已解析到這台服務器、安全組放行了 80。"
      if [ -f "$NGX_CONF.before" ]; then mv "$NGX_CONF.before" "$NGX_CONF"; else rm -f "$NGX_CONF"; [ -n "$NGX_LINK" ] && rm -f "$NGX_LINK"; fi
      nginx -t >/dev/null 2>&1 && (systemctl reload nginx || nginx -s reload)
      echo "已撤回剛才加的臨時配置，Nginx 恢復到運行腳本前的樣子。"
      exit 1
    fi
    rm -f "$NGX_CONF.before"
    CERT="/etc/letsencrypt/live/$ADDR/fullchain.pem"; KEY="/etc/letsencrypt/live/$ADDR/privkey.pem"
    mkdir -p /etc/letsencrypt/renewal-hooks/deploy
    HOOK=/etc/letsencrypt/renewal-hooks/deploy/rcontrol-reload-nginx.sh
    if [ ! -f "$HOOK" ]; then
      printf '#!/bin/sh\nnginx -t && (systemctl reload nginx || nginx -s reload)\n' > "$HOOK"; chmod 755 "$HOOK"
    fi
  fi
  [ -f "$CERT" ] && [ -f "$KEY" ] || { echo "證書文件不存在：$CERT / $KEY"; exit 1; }
  FULL="$(sed -e "s/__DOMAIN__/$ADDR/g" -e "s#__CERT__#$CERT#g" -e "s#__KEY__#$KEY#g" "$HERE/nginx-rcontrol.conf")"
  ngx_apply "$FULL" || exit 1
  echo "   已寫入 $NGX_CONF（只新增這一個文件，沒有改動你原有的配置）"
fi

if [ "$WEB" = none ]; then
  echo "== 跳過 HTTPS：請自己把 https://$URL_HOST 轉發到 127.0.0.1:8770（要支持 WebSocket），可參照 deploy/relay/nginx-rcontrol.conf"
fi
echo
echo "================ 裝好了 ================"
echo "中繼地址：https://$URL_HOST"
echo "管理頁：  https://$URL_HOST/admin"
if [ -n "$INIT_OUT" ]; then
  echo
  echo "$INIT_OUT" | grep -A1 "管理令牌" || echo "$INIT_OUT"
  echo "（管理令牌只顯示這一次，請記下）"
fi
echo
echo "檢查：在你自己的電腦上運行  curl https://$URL_HOST/healthz  （Caddy 方式要等半分鐘讓證書簽下來）"
[ "$WEB" = caddy ] && echo "證書沒簽下來時看日誌：journalctl -u caddy -n 50"
[ "$WEB" = nginx ] && echo "Nginx 出問題時：nginx -t；撤掉中繼的配置只要刪除 $NGX_CONF${NGX_LINK:+ 和 $NGX_LINK} 再 systemctl reload nginx"
echo "生成配對碼：sudo -u rcontrol env RCONTROL_HOME=/var/lib/rcontrol /opt/rcontrol/venv/bin/rcontrol relay pair-host --name home-pc"
