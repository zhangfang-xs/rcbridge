# 把中繼裝到你的 ECS（relay.example.com）

只新增，不改你服務器上已有的網站和其他服務（Nginx 配置、VPN 等）。大約 10 分鐘，全部由你自己在服務器上操作。

## 第 1 步：加一條域名解析

你的 DNS 服務商（例如阿里雲「雲解析 DNS」）→ 給你的域名 `example.com` →「添加記錄」：

| 記錄類型 | 主機記錄 | 記錄值 | TTL |
|---|---|---|---|
| A | relay | 203.0.113.10 | 默認 |

記錄值填這台 ECS 的公網 IP。幾分鐘後在電腦上運行 `ping relay.example.com`，看到這個 IP 就好了。

安全組不用改：80 和 443 你的網站已經在用。不要放行 8770。

## 第 2 步：把安裝包傳到 ECS

在 Windows 的 PowerShell 裡（文件放在哪就寫哪，用戶名用你平時登錄 ECS 的那個）：

```powershell
scp "$HOME\Downloads\遠控橋-v0.3.zip" root@203.0.113.10:/root/
```

## 第 3 步：在 ECS 上運行一條命令

```bash
ssh root@203.0.113.10
cd /root && (unzip -o 遠控橋-v0.3.zip -d rcbridge || python3 -m zipfile -e 遠控橋-v0.3.zip rcbridge) && cd rcbridge
sudo RC_WEB=nginx bash deploy/relay/install-relay.sh relay.example.com
```

運行中你會看到：

- **先檢查，有疑問就停**：443 端口上有 Nginx 以外的程序（比如 VPN）、Nginx 用了 stream 分流、別的配置已經用了 relay.example.com、8770 端口被佔用，或者你現有的 `nginx -t` 本來就不通過，它都會停下，什麼都不改。停下時把屏幕上的話發給我。
- **備份**：整份 `/etc/nginx` 打包到 `/root/nginx-backup-時間.tar.gz`。
- **申請證書**：certbot 第一次會問你的郵箱、是否同意 Let's Encrypt 的條款、是否把郵箱分享給 EFF，這些由你自己回答。服務器上已經有 relay.example.com 的證書時直接用。以後自動續期。
- **最後**顯示一次「管理令牌」（`rcadm_` 開頭），只顯示這一次，記下來。

## 第 4 步：檢查

在你自己的電腦上：

```powershell
curl.exe https://relay.example.com/healthz
```

看到 `{"ok": true, ...}` 就好了。如果這台服務器上原本有別的網站，順便打開確認它照常。手機瀏覽器打開 https://relay.example.com/admin，用管理令牌登錄。

## 第 5 步：把 Windows 電腦接上中繼

在 ECS 上生成配對碼（10 分鐘有效）：

```bash
alias rcontrol='sudo -u rcontrol env RCONTROL_HOME=/var/lib/rcontrol /opt/rcontrol/venv/bin/rcontrol'
rcontrol relay pair-host --name home-pc
```

在 Windows 上（已按 README 第一部分裝好被控端）：

```powershell
D:\RemoteControl\rcontrol.cmd host pair --relay https://relay.example.com --code XXXX-XXXX-XXXX
```

然後重啟被控端（註銷再登錄，或在「任務計劃程序」裡重新運行 RCBridgeHost）。管理頁上 home-pc 顯示「在線」。

授權手機或電腦上的智能體（令牌只顯示一次）：

```bash
rcontrol relay add-agent --name claude-phone --hosts home-pc
```

智能體怎麼填地址和令牌，見 `docs/接入智能體.md`，中繼地址填 `https://relay.example.com/mcp`。

## 腳本改了什麼

新增：

- `/etc/nginx/conf.d/rcontrol-relay.conf`（只管 relay.example.com；如果你的 Nginx 用 sites-enabled，就放在 sites-available 並建一個鏈接）
- 中繼程序 `/opt/rcontrol`、數據 `/var/lib/rcontrol`、系統用戶 `rcontrol`、開機服務 `rcontrol-relay`（只監聽 127.0.0.1:8770）
- relay.example.com 的證書，和續期後重新加載 Nginx 的小腳本 `/etc/letsencrypt/renewal-hooks/deploy/rcontrol-reload-nginx.sh`
- 缺的話會用 apt/dnf 裝 python3-venv 和 certbot

不碰：你已有的 Nginx 網站配置、安全組和防火牆、VPN。

## 想撤掉時

```bash
sudo rm /etc/nginx/conf.d/rcontrol-relay.conf && sudo nginx -t && sudo systemctl reload nginx
sudo systemctl disable --now rcontrol-relay
```

要完全恢復 Nginx 到安裝前：`sudo tar xzf /root/nginx-backup-時間.tar.gz -C / && sudo nginx -t && sudo systemctl reload nginx`。

## 常見問題

- **證書申請失敗**：多半是 DNS 還沒生效。腳本已經撤回臨時配置，等幾分鐘 `ping relay.example.com` 能通了再重跑第 3 步那條命令。
- **重跑安全嗎**：安全。已有的令牌、授權和證書都會保留。
- **被控端連不上**：在 ECS 上看 `journalctl -u rcontrol-relay -n 50`，在 Windows 上看 `D:\RemoteControl\data\host\logs`。
