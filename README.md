# RC Bridge 遠控橋 v0.3 · 安裝和使用

讓你電腦和手機上的智能體遠程控制裝了被控端的電腦。被控端支持 Windows、macOS 和帶桌面的 Linux。設計說明見 `DESIGN.md`，各智能體的接入配置見 `docs/接入智能體.md`。

開源協議 MIT（見 `LICENSE`）。安全與漏洞報告見 `SECURITY.md`。

## 安全與使用邊界

這是遠程控制工具，只用在**你自己的電腦，或你已獲明確授權的電腦**上。防線：每台電腦一次性配對碼配對、每個智能體單獨授權、隨時撤銷；被控電腦「開始控制先同意」（預設開）；控制期間屏幕頂部一直有紅色提示條、可一鍵斷開；`.ssh`／`.env`／私鑰／密碼庫／瀏覽器登錄數據／遠控自己的數據目錄等禁區一律拒絕，危險命令直接拒絕。

**0.3.3 起的預設：** 新裝在「開始控制」被同意一次後，控制端可在被控電腦上無提示地執行命令、寫文件、打開程序，直到斷開或結束控制（紅字全程可見）。要更嚴就 `rcontrol host set exec ask`（write／launch／mount 同理）；細節見 `SECURITY.md` 和 `CHANGELOG.md`。


## 目錄

```
rcontrol/        程序本體（Python，必需依賴只有 aiohttp 和 certifi）
scripts/         Windows / Mac / Linux 一鍵安裝和卸載、打一鍵安裝包的腳本 build-oneclick.py、
                 打獨立版（不需要 Python）的腳本 build-standalone.py
packaging/       獨立版的 PyInstaller 配置（rcbridge.spec）和入口
.github/workflows/standalone.yml   在 GitHub 的 Windows / Mac / Linux 機器上構建獨立版並測試
deploy/relay/    中繼部署（安裝腳本、systemd 服務、Nginx 和 Caddy 的 HTTPS 配置）
部署到ECS.md     把中繼裝到你的阿里雲 ECS（relay.example.com）的逐步說明
docs/            智能體接入說明
tests/           驗收腳本（test_e2e.py、test_platform.py、test_standalone.py）
```

## 零、一鍵安裝包（給被控電腦，對方不用懂電腦）

適合：裝在朋友或家人的電腦上，對方只要雙擊、輸入你給的配對碼。

**你這邊打包**（已打好一份：`遠控橋一鍵安裝-relay.example.com.zip`，中繼預設為 https://relay.example.com，默認只能本機批准）：

```bash
python3 scripts/build-oneclick.py --relay https://relay.example.com            # 只能電腦前的人批准（默認）
python3 scripts/build-oneclick.py --relay https://relay.example.com --approver any   # 你的手機也能批准，裝自己電腦用
```

**對方那邊**：

1. 解壓壓縮包（不要在壓縮包裡直接雙擊）。
2. Windows 雙擊「雙擊安裝（Windows）.cmd」；Mac 雙擊「雙擊安裝（Mac）.command」；Linux 右鍵「雙擊安裝（Linux）.sh」→「作為程序運行」（沒有這個選項就在終端裡 `bash 雙擊安裝（Linux）.sh`）。
3. 點「安裝」，或點「選擇其他位置」換安裝文件夾（三個系統都可以選）。Windows 和 Mac 沒有 Python 會自動下載官方 Python 3.13.17（華為雲 / npmmirror / python.org，核對 SHA256）；Windows 只裝給當前用戶、不要管理員權限；Mac 會要開機密碼。Linux 用系統自帶的 Python 3.10+，缺 venv、tkinter、剪貼板工具時列出來問對方，同意後用系統包管理器（apt / dnf / zypper / pacman）安裝，要輸入開機密碼。
4. 彈出配對窗口，輸入你在中繼管理頁生成的配對碼（大小寫、橫線都可以省），點「連接」。
5. 看到「已連接，這台電腦現在可以被遠程控制」就好了。之後開機自動運行。

裝好後對方能做的：

| 想做什麼 | Windows | Mac | Linux |
|---|---|---|---|
| 斷開 / 恢復 | 紅色提示條「斷開」、托盤圖標，或雙擊桌面「遠程控制」（斷開後再雙擊一次就恢復） | 紅色提示條「斷開」，或雙擊桌面「遠程控制」切換 | 紅色提示條「斷開」、托盤圖標（桌面支持時），或雙擊桌面「遠程控制」切換 |
| 重新輸入配對碼 | 開始菜單「遠控橋 → 連接遠程控制（輸入配對碼）」 | 「應用程序 → 遠控橋」裡同名程序 | 應用菜單搜「遠控橋：連接遠程控制」 |
| 檢查權限和環境 | — | 終端：`安裝目錄/rcontrol host check` | 應用菜單「遠控橋：檢查環境」 |
| 卸載 | 開始菜單「遠控橋 → 卸載遠控橋」 | 「應用程序 → 遠控橋 → 卸載遠控橋」 | 應用菜單「遠控橋：卸載」 |

默認安裝位置：Windows `D:\RemoteControl`（沒有 D 盤就裝到用戶目錄）；Mac `~/Library/Application Support/RemoteControl`；Linux `~/.local/share/RemoteControl`。開機自啟：Windows 啟動文件夾，Mac LaunchAgent（space.rcbridge.host），Linux 桌面自啟動（`~/.config/autostart`，登錄桌面後啟動，異常退出會自動重啟）。

注意：

- **安裝包沒有數字簽名**（雲端環境沒法簽名），Windows 可能彈「Windows 已保護你的電腦」：點「更多信息 → 仍要運行」。Mac 可能說「無法驗證開發者」：到「系統設置 → 隱私與安全性」點「仍要打開」，或在終端輸入 `bash ` 再把 .command 拖進去回車。`先看我.txt` 裡寫了給對方看的說明。
- Mac 裝完要在「輔助功能」和「屏幕錄製」裡打開 Python，安裝結束時會自動打開這兩個設置頁。被控端啟動時也會檢查，沒開會請系統彈一次提示（每天最多一次）。截圖結果和 `system_info` 會說明缺哪個權限。打開後雙擊桌面「遠程控制」或註銷重新登錄才生效。
- Mac 快捷鍵：智能體按 `cmd`（`command`）才是 Mac 的 ⌘，`ctrl` 是 Control；在 Windows / Linux 上 `cmd` 會當成 Win 鍵。Retina 屏幕的截圖坐標會自動換算成鼠標坐標。
- **Linux 要選 X11 / Xorg 桌面會話**才能完整控制。Wayland（Ubuntu 22.04 以後、Fedora 默認）下截圖會改用 grim / gnome-screenshot / spectacle，但鼠標鍵盤大多數窗口收不到。安裝時會提醒；登錄界面選「Ubuntu on Xorg」之類的會話即可。
- Linux 托盤圖標要桌面支持 AppIndicator（KDE、Ubuntu 默認有；原版 GNOME 要裝 AppIndicator 擴展），不支持時只是不顯示托盤，提示條和桌面快捷方式照常可用。
- Linux 安裝不要用 sudo 運行，被控端只裝給當前用戶。
- 重新配對不用重啟；中繼撤銷這台電腦後，被控端只斷開中繼，本機照常運行，重新配對即可恢復。

### 獨立版：對方電腦不需要 Python

上面的普通版在對方電腦上用 Python 安裝（沒有就自動下載）。獨立版把被控端和它用到的所有庫提前打包好（PyInstaller，onedir：一個文件夾裡一個主程序加一堆庫，比單個大 exe 啟動快、殺毒軟件誤報也少），對方電腦不需要 Python、不用聯網下載，大約 1 分鐘裝好，Mac 也不用輸入開機密碼。雙擊入口、選位置、配對窗口、確認彈窗、紅色提示條、斷開/恢復快捷方式、自啟動、卸載都和普通版一樣，用的是同一套安裝腳本（腳本看到安裝包裡有打包好的程序就走獨立版流程）。

每個系統一個安裝包，大小約 20～40 MB：

| 安裝包 | 適用 | 裡面的程序 |
|---|---|---|
| `遠控橋一鍵安裝-relay.example.com-windows-x64.zip` | 64 位 Windows 10 / 11 | `app\rcontrol.exe`（命令行）、`app\rcontrolw.exe`（無窗口，快捷方式和自啟動用它） |
| `遠控橋一鍵安裝-relay.example.com-macos.zip` | macOS 11 起，Apple 芯片和 Intel 各一份，安裝時自動選 | `RCBridge.app`（系統設置裡顯示為「遠控橋」，權限要打開它） |
| `遠控橋一鍵安裝-relay.example.com-linux-x64.zip` | 64 位 x86 Linux 桌面，glibc 不舊於構建機（Ubuntu 22.04 構建 → 22.04、Debian 12 及更新） | `app/rcontrol`；系統太舊時安裝腳本直接提示改用普通版；不顯示托盤圖標（提示條和桌面快捷方式照常） |

**怎麼構建**：PyInstaller 不能交叉編譯，Windows 版要在 Windows 上打、Mac 版要在 Mac 上打。

```bash
python scripts/build-standalone.py --smoke                       # 在當前系統上打包並冒煙測試
python tests/test_standalone.py --exe dist/standalone/rcbridge-<系統>-<架構>/app/<程序>   # 驗收
python3 scripts/build-oneclick.py --standalone dist/standalone    # 把各系統的輸出打成一鍵安裝包
```

三個系統一起打的辦法是 GitHub Actions：把項目放進一個 GitHub 倉庫（可以是私有的），在 Actions 頁面運行 `standalone`，它在 Windows、Mac（Apple 芯片和 Intel）、Ubuntu 22.04 上各打一份、跑測試，最後在 Artifacts 裡給出各系統的一鍵安裝包。

構建要求：Windows / Mac 用 python.org 的 Python 3.13（帶 tkinter）。Linux 要用發行版自帶的 python3 + python3-tk：Tk 必須帶 Xft，不然彈窗裡的中文會變成 `\uXXXX`（腳本會檢查並拒絕）；在哪個系統上打，打出來的程序就只能在 glibc 不比它舊的系統上用。

**沒有簽名的後果**（買證書才能去掉）：Windows 會彈「Windows 已保護你的電腦」，點「更多信息 → 仍要運行」；殺毒軟件可能把 `rcontrol.exe` 當成可疑程序（遠程控制類程序常見的誤報），要點「信任」，安裝腳本在程序運行不了時會提示這一點。Mac 版是 ad-hoc 簽名（`codesign --sign -`），第一次打開仍會提示「無法驗證開發者」，處理方法同普通版；安裝腳本會去掉下載標記。`先看我.txt` 裡為每個系統寫了對方看得懂的說明。

## 一、只在本機用（最快，5 分鐘）

適合：同一台電腦上的 Codex / Claude Code 控制這台電腦。

1. 裝 Python 3.10 以上（安裝時勾選 Add to PATH）。
2. 把整個「遠程控制」文件夾拷到電腦上，在裡面打開 PowerShell：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -Name home-pc
   ```
   默認裝到 `D:\RemoteControl`（沒有 D 盤就裝到用戶目錄），並設成登錄後自動啟動。屏幕上會顯示一次**本機管理令牌**，請記下。

   誰來批准高危操作（寫文件、執行命令、打開程序）：
   - 默認 `-Approver local`：只能由電腦前的人在彈窗裡點「批准」，你在手機上點批准無效。裝在朋友電腦上用這個。
   - 加 `-Approver any`：電腦前的人或你的手機都能批准，誰先點算誰。裝在你自己、平時沒人看著的電腦上用這個。
   - 裝好後也能改：`rcontrol host consent --approver any`（立即生效）。
3. 授權一個智能體：
   ```powershell
   D:\RemoteControl\rcontrol.cmd host add-agent --name codex-local
   ```
   記下令牌，按 `docs/接入智能體.md` 填到智能體裡，地址是 `http://127.0.0.1:8765/mcp`。
4. 讓智能體試一句：「調用 list_computers，然後截個圖告訴我螢幕上有什麼」。

## 二、手機和外網也能控制（需要中繼）

### 1. 在你的服務器上裝中繼（例如 ECS）

一條命令裝好中繼、HTTPS 證書和開機自啟。你的 ECS 照 **[部署到ECS.md](部署到ECS.md)** 做，裡面的命令已經按 relay.example.com 填好。

```bash
# 把安裝包傳到服務器後，在服務器上：
cd /root && unzip -o 遠控橋-v0.3.zip -d rcbridge && cd rcbridge
sudo bash deploy/relay/install-relay.sh yk.你的域名      # 先把這個子域名解析到服務器
```

腳本會自己判斷怎麼配 HTTPS：

- **服務器上已經有 Nginx 在跑網站**（你的 ECS 就是這樣）：只新增一個文件 `rcontrol-relay.conf` 給這個子域名，不改你原有的網站配置。改之前把整份 `/etc/nginx` 打包備份到 `/root/nginx-backup-時間.tar.gz`，每一步都先 `nginx -t` 檢查，不通過就自動撤回。如果別的配置裡已經用了這個域名，腳本直接停下，什麼都不改。證書用 certbot 申請（它會問你郵箱和是否同意 Let's Encrypt 條款，由你自己回答），以後自動續期。
- **80/443 沒被佔用的新服務器**：自動裝 Caddy，自動申請和續期證書。
- **80/443 被別的程序佔用**：停下，不動任何東西。

中繼本身只監聽 `127.0.0.1:8770`，不要在安全組放行 8770。腳本不碰防火牆、不碰 VPN、不碰其他服務。結束時屏幕上顯示一次**中繼管理令牌**，記下，用來登錄 `https://yk.你的域名/admin`（手機瀏覽器也能打開）。重複運行是安全的，已有的令牌和授權會保留。

**中國大陸的服務器要用已備案的域名**：沒備案的域名訪問大陸服務器會被攔截，換非標準端口也一樣。已備案主域名下的子域名（例如 relay.example.com）可以直接用。沒有備案域名、服務器上也沒有其他網站時，可以用 `install-relay.sh 服務器公網IP`，由 Caddy 申請 Let's Encrypt 的 IP 證書（6 天有效，自動續期）。

不想用中繼時，也可以用 EasyTier 內網直連（見下面第三部分）。

### 2. 把電腦加入中繼

在中繼管理頁點「生成配對碼」（或在服務器上運行 `rcontrol relay pair-host --name home-pc`），10 分鐘內在電腦上運行：

```powershell
D:\RemoteControl\rcontrol.cmd host pair --relay https://relay.example.com --code XXXX-XXXX-XXXX
```

正在運行的被控端幾秒內會自動連上（不用重啟），管理頁上這台電腦會顯示「在線」。不想敲命令可以用彈窗：`rcontrol.cmd host pair-gui`（安裝時用 `-Relay https://relay.example.com` 或 `host init --preset-relay` 預設過中繼的話，只要輸入配對碼）。

### 3. 授權智能體

管理頁「新增智能體」，或服務器上：

```bash
rcontrol relay add-agent --name claude-phone --hosts home-pc
```

令牌只顯示一次。手機應用不能設請求頭時勾選「網址帶令牌」。

在服務器上運行 `rcontrol relay ...` 命令時，要用中繼的身份和數據目錄，可以先設一個別名：

```bash
alias rcontrol='sudo -u rcontrol env RCONTROL_HOME=/var/lib/rcontrol /opt/rcontrol/venv/bin/rcontrol'
```

## 三、用 EasyTier 內網直連（不要中繼）

在被控電腦的 `D:\RemoteControl\data\host\config.json` 裡把 `listen_host` 改成這台電腦的 EasyTier 地址（例如 `10.144.0.2`），重啟被控端，智能體連 `http://10.144.0.2:8765/mcp`。EasyTier 隧道本身是加密的；不要在沒有加密的網絡上這樣開放。

## 四、日常操作

| 想做什麼 | 怎麼做 |
|---|---|
| 批准/拒絕高危操作 | 電腦上會彈窗（拒絕是默認按鈕，批准 2 秒後才能點）；也可 `rcontrol host approvals` 然後 `rcontrol host approve ap_xxx`；設成 `any` 時手機打開中繼管理頁也能批准 |
| 一鍵斷開所有遠程控制 | 點屏幕頂部紅色提示條或彈窗上的「斷開」，或托盤圖標 →「斷開所有遠程控制」，或 `rcontrol host pause`。斷開後所有智能體都不能操作，重啟也保持斷開 |
| 恢復遠程控制 | 托盤圖標 →「恢復遠程控制」，或本機管理頁，或 `rcontrol host resume`（加 `--gui` 用彈窗顯示結果，桌面快捷方式就是這樣調用的） |
| 每次控制前要對方同意（新裝默認開） | 智能體第一次操作時對方電腦彈窗「想要遠程控制這台電腦」，同意後到結束控制、斷開或連接中斷為止不再問；關掉：`rcontrol host consent --session-approval off` |
| 操作方結束控制（收起對方的提示條） | 讓智能體調用 `end_control`，或在中繼管理頁點那台電腦的「結束控制」 |
| 誰能批准 / 關掉彈窗提示 | `rcontrol host consent --approver local\|any --popup on\|off --banner on\|off --tray on\|off --show-agent on\|off --banner-sticky on\|off --session-approval on\|off` |
| 撤銷某個智能體 | 管理頁點「撤銷」；或 `rcontrol relay revoke agent 名字`（直連的用 `rcontrol host revoke-agent 名字`） |
| 撤銷某台電腦 | 管理頁點「撤銷」；或 `rcontrol relay revoke host 名字` |
| 在本機封鎖某個智能體 | `rcontrol host block-agent 名字`（中繼放行也沒用） |
| 讓執行命令不用每次確認 | 0.3.3 起新裝預設就不用（write/exec/launch/mount=allow，開始控制仍確認一次）；手動：`rcontrol host set exec allow`（改回每次確認：`ask`；禁止：`deny`） |
| 禁止截圖 | `rcontrol host set screenshot deny` |
| 看運行狀態 | `rcontrol host status` |
| 檢查本機能不能被控制（Mac 權限、Linux 桌面會話、試截圖） | `rcontrol host check`（加 `--gui` 用彈窗顯示） |
| 看操作日誌 | `D:\RemoteControl\data\host\audit\audit-年-月.jsonl`，或管理頁「最近操作日誌」 |
| 緊急停止鍵鼠操作 | 把鼠標快速甩到螢幕左上角 |
| 卸載 | `powershell -ExecutionPolicy Bypass -File .\scripts\uninstall-windows.ps1`（加 `-RemoveData` 連日誌授權一起刪；Python 是安裝時自動裝的會一起卸載）。Mac：`bash 安裝目錄/scripts/uninstall-mac.sh [--remove-data]`；Linux：`bash 安裝目錄/scripts/uninstall-linux.sh [--remove-data]` |

## 五、電腦前的人看得見、管得住

被控端運行時（默認打開）：

- **正在被控制的提示**：有遠程操作後 20 秒內，屏幕頂部中間有紅色提示條「正在被『某某』遠程操作：截屏」，帶「斷開」按鈕。
- **高危操作彈窗**：顯示哪個智能體想做什麼（命令內容、要寫的文件），倒計時，不處理會自動拒絕。默認焦點在「拒絕」，「批准」要等 2 秒才能點，避免誤按。
- **等確認期間鎖住鍵鼠工具**：智能體不能趁機用鼠標鍵盤去點彈窗上的「批准」。
- **托盤圖標**（Windows；Linux 要桌面支持 AppIndicator）：狀態、斷開 / 恢復、打開管理頁、退出。Mac 上沒有托盤圖標，用提示條和桌面「遠程控制」圖標（雙擊切換斷開 / 恢復）。
- **只能本機批准**（默認）：手機上的中繼管理頁會顯示「需要對方在電腦上確認」，即使有人偽造中繼消息，被控端也會忽略。
- 所有批准、拒絕、斷開、恢復都記在操作日誌裡。

需要 Python 自帶的 tkinter（python.org 的安裝包默認帶）。沒有桌面或沒有 tkinter 時不顯示這些界面，確認改用命令行或本機管理頁。

## 六、進階：掛載其他 MCP 服務

在 `config.json` 的 `mounts` 裡加，例如掛載 Windows-MCP（需要先能在命令行運行它）：

```json
"mounts": [
  {"name": "win", "command": "uvx", "args": ["windows-mcp"], "level": "input",
   "tool_levels": {"Shell": "exec"}}
]
```

重啟後智能體會看到 `win__Click`、`win__Snapshot` 等工具，同樣經過授權、確認和日誌。

## 七、策略文件說明（config.json → policy）

```json
"policy": {
  "levels": {"read": "allow", "input": "allow", "write": "ask", "exec": "ask", "launch": "ask", "mount": "ask"},
  "tool_overrides": {"screenshot": "allow"},
  "allow_roots": ["D:\\work", "D:\\Downloads"],
  "blocked_agents": [],
  "approval_timeout_sec": 120,
  "command_timeout_sec": 120
}
```

- `allow_roots` 不為空時，文件工具只能訪問這些目錄。
- `deny_paths`、`deny_commands` 有默認值（私鑰、.env、格式化等），一般不用改；要改就整份寫上。
- 改完自動生效，不用重啟。

## 八、驗收

`python tests/test_e2e.py` 會在臨時目錄裡起一個中繼和一個被控端，跑 73 項檢查：配對、MCP 協議、讀寫文件、私鑰保護、高危命令攔截、確認/拒絕/超時、本機命令行批准、只能本機批准（中繼批准被拒、偽造的中繼批准被忽略、等確認時鎖鍵鼠）、一鍵斷開和恢復、掛載第三方 MCP、REST、授權範圍、網址令牌、本機封鎖、撤銷智能體、撤銷電腦（被控端只斷中繼、不退出）、預設中繼和重新配對不用重啟、stdio 橋、管理頁登錄和 CSRF、日誌。

`python tests/test_platform.py` 不需要桌面，跑 21 項跨平台檢查：Mac / Windows / Linux 快捷鍵換算、X11 / Wayland 識別、`host check` 報告、各安裝腳本語法、一鍵安裝包裡三個系統的入口和權限。

`python tests/test_standalone.py --exe 獨立版程序 [--gui]` 用打包好的程序當被控端：版本和自檢（Linux 上檢查 Tk 帶 Xft）、預設中繼初始化、配對、上線、系統信息、中文文件讀寫、進程列表、批准後運行命令和寫文件、斷開和恢復；加 `--gui`（有桌面或 xvfb-run 時）再測截圖和鼠標，共 17 項。

## 九、常見問題

**客戶端報連接超時 / fetch failed，嘗試的地址像 `198.18.x.x` 或 `2001:2::...`**

這是代理軟件（Clash / FlClash 等）開了 fake-ip（假 IP）模式造成的：它把中繼域名解析成一個假地址，而有些客戶端（例如帶沙盒的 WorkBuddy）的網絡請求又沒走代理，拿着假地址當然連不上。三選一，改哪個都行：

- **改 hosts，把中繼域名指到服務器真實 IP**（最直接）：
  - Windows：`C:\Windows\System32\drivers\etc\hosts`（要管理員），加一行 `203.0.113.10  relay.example.com`
  - Mac / Linux：`/etc/hosts`，同樣加一行
- 或在代理軟件的 **fake-ip 白名單**（fake-ip-filter）裡加上中繼域名，讓它解析成真實 IP；
- 或把中繼域名的流量設成**直連（DIRECT）**。

改完清一下 DNS 緩存（Windows：`ipconfig /flushdns`），客戶端重連即可。用 `ping 中繼域名` 或 `nslookup` 看解析出來的是不是真實 IP 可以確認（注意 `nslookup` 不讀 hosts，要用 `ping` 之類走系統解析的來驗證 hosts 是否生效）。

**客戶端一直 401 / 未授權**：令牌沒填對或複製時帶了空格；重新 `rcontrol relay add-agent` 生成一個，注意令牌只顯示一次。

**客戶端連上了但控不到電腦**：被控端沒在線（`rcontrol host status` 看），或這台電腦在中繼上被撤銷了、要重新 `host pair` 配對。
