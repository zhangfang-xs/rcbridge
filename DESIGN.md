# RC Bridge 遠控橋 · 設計方案 v0.3

一句話：在要被控制的電腦上裝「被控端」，你電腦和手機上的智能體用 MCP（大部分智能體已支持的工具協議）連上來，就能看螢幕、點鼠標、打字、讀寫文件、執行命令；每台電腦、每個智能體都要先配對授權，隨時可撤銷，高危操作要你點批准。

## 1. 整體結構

```
 手機上的智能體 ──HTTPS──┐                        ┌──WSS（電腦主動往外連）── 被控端：家裡電腦
 （Claude 手機 / closepaw）│                        │
                         ├──>  中繼（你的 ECS） ───┤
 電腦上的智能體 ──HTTPS──┘   Nginx/Caddy 提供 HTTPS └──WSS────────────────── 被控端：公司電腦
 （Codex / Claude Code /
   OpenClaw / Hermes）

 同一台電腦上的智能體 ──http://127.0.0.1:8765/mcp── 被控端（直連，不經中繼）
```

三個部件，同一個程序 `rcontrol`：

| 部件 | 裝在哪 | 作用 |
|---|---|---|
| 被控端 `rcontrol host` | 每台要被控制的電腦 | 執行工具、套用安全策略、彈出確認、記日誌 |
| 中繼 `rcontrol relay` | 你自己的服務器（ECS） | 讓外網的智能體找到被控電腦；管授權；手機管理頁 |
| 橋 `rcontrol bridge` | 智能體所在電腦（可選） | 給只支持本地命令方式接 MCP 的客戶端（如 Claude Desktop） |

## 2. 組網方式（選了什麼、為什麼）

- **默認：被控端主動用 WSS 連中繼。** 電腦不用開端口、不用公網 IP、不怕路由器 NAT；家裡和公司的電腦都一樣。中繼放在你已有的 ECS 上，數據不經第三方。
- **不用 Tailscale**（按你的偏好）。如果你已經有 EasyTier 內網，也可以不要中繼：把被控端監聽到 EasyTier 的內網地址，智能體直連（EasyTier 本身加密）。
- **直連模式**：同一台電腦上的 Codex / Claude Code 直接連 `127.0.0.1:8765`，延遲最低。
- **HTTPS 前端**：服務器已有 Nginx 時，只新增一個獨立的 server 配置（子域名反向代理到 127.0.0.1:8770，支持 WebSocket），不改原有網站；證書用 certbot webroot 申請。沒有 Web 服務的新服務器用 Caddy。
- **中國大陸服務器要用已備案域名**：未備案域名訪問大陸雲服務器會被攔截，換非標準端口也不行。用戶的 ECS 用已備案主域名下的子域名 relay.example.com。沒有備案域名時的退路是公網 IP + Let's Encrypt IP 證書（Caddy，6 天短期證書自動續期）。

## 3. 智能體怎麼接入

| 方式 | 地址 | 適合 |
|---|---|---|
| MCP（Streamable HTTP） | `https://中繼域名/mcp`，請求頭 `Authorization: Bearer 令牌` | Claude Code、Codex、Hermes、OpenClaw 等支持遠程 MCP 的 |
| MCP（網址帶令牌） | `https://中繼域名/mcp/k/令牌` | 不能設請求頭的應用（如部分手機應用、claude.ai 自定義連接器）。需單獨開啟，網址等同密碼 |
| MCP（stdio 橋） | `rcontrol bridge --url ...` | 只支持本地命令的客戶端 |
| 普通 HTTP | `GET /api/v1/tools`、`POST /api/v1/call` | 不支持 MCP 的智能體、腳本、快捷指令 |

具體配置見 `docs/接入智能體.md`。

### 提供的工具

| 工具 | 作用 | 風險等級 | 默認 |
|---|---|---|---|
| list_computers | 看哪些電腦在線 | — | 允許 |
| system_info / list_dir / read_file / process_list / clipboard_get | 看信息、讀文件 | read | 允許 |
| screenshot | 截圖（自動縮放，返回縮放比例） | read | 允許 |
| mouse / keyboard / clipboard_set | 鼠標、鍵盤（支持中文輸入）、寫剪貼板 | input | 允許 |
| write_file / make_dir | 寫文件、建目錄 | write | **需確認** |
| run_command | 執行命令（Windows 默認 PowerShell） | exec | 直接允許（0.3.3 預設；改回 `host set exec ask`） |
| open_target | 打開程序 / 文件 / 網址 | launch | **需確認** |
| 掛載工具 `名稱__工具` | 你掛載的其他 MCP 服務（如 Windows-MCP） | mount | **需確認** |

每一項都可以改：`rcontrol host set exec allow`、`rcontrol host set screenshot ask` 等。

### 複用成熟組件

被控端可以「掛載」本機已有的 MCP 服務（例如 [Windows-MCP](https://github.com/cursortouch/windows-mcp) 的界面樹/窗口操作），掛載進來的工具同樣經過授權、確認、日誌。內置工具保證開箱即用，掛載讓你按需用更強的成熟項目，不用重造輪子。

## 4. 安全機制

1. **配對授權**
   - 電腦加入中繼：中繼生成一次性配對碼（12 位，10 分鐘有效，只能用一次，錯誤嘗試限速），電腦用它換取自己的長期令牌。
   - 智能體授權：每個智能體一個獨立令牌，可限定只能控制哪些電腦。
   - 令牌 256 位隨機數，服務端只存 SHA-256 哈希，明文只顯示一次。
2. **隨時撤銷**：中繼管理頁或命令行撤銷電腦/智能體，2 秒內生效，已連接的電腦立即被踢下線。被控端還有自己的封鎖名單（`rcontrol host block-agent`），即使中繼放行也拒絕——中繼被攻破也動不了你明確封鎖的智能體。
3. **全程加密**：智能體→中繼走 HTTPS，電腦→中繼走 WSS（TLS）。被控端拒絕連接非 https 的中繼（本機測試除外）。說明：中繼本身能看到請求內容，所以中繼只放在你自己的服務器上。
4. **開始控制時確認（session-approval，預設開）**：智能體第一次操作時，被控電腦彈一次「開始遠程控制」，同意後這次控制期間不再逐項彈窗（0.3.3 起新裝預設把 write/exec/launch/mount 設為 allow）；整個控制期間屏幕頂部紅色提示條一直在，隨時可「斷開」。想要每個高危操作都單獨確認：`rcontrol host set exec ask`（write/launch/mount 同理）。舊的逐項彈窗仍可用，智能體的調用會等著，120 秒沒處理自動拒絕。誰能批准由被控端決定（`local_consent.approver`）：
   - `local`（默認）：只有電腦前的人能批准（本機彈窗、本機命令行、本機管理頁）。被控端轉給中繼的請求標明 `remote_can_approve: false`，中繼管理頁不給批准按鈕；即使中繼發來 `approval_decision`，被控端也忽略並記日誌。
   - `any`：電腦前的人或你手機上的中繼管理頁都能批准，誰先點算誰。
4b. **電腦前的人看得見、管得住**（`local_consent`，默認開）：
   - 有遠程操作時屏幕頂部顯示紅色提示條（誰、在做什麼、「斷開」按鈕），最後一次操作後保留 20 秒。`rcontrol host consent --show-agent off` 後提示條和彈窗不寫是哪個智能體，只寫「正在被遠程操作」（立即生效；0.3.1 起默認不顯示，`--show-agent on` 才寫出名字）。`--banner-sticky on` 後提示條在智能體開始操作後一直顯示，兩次操作之間只寫「正在被遠程操作」，直到遠控橋斷開（「斷開」按鈕、經中繼來的操作在中繼斷線時、被控端退出）才消失（0.3.2 起和中繼短暫斷線重連不收起、也不用重新同意，只有結束控制才收起；立即生效，默認開，`--banner-sticky off` 改回操作停下約 20 秒後隱藏）。操作方也能結束控制：智能體調用 `end_control`，或中繼管理頁上的「結束控制」按鈕，提示條收起，下次有操作再出現；不暫停、不撤銷。
   - 每次控制前要同意（`local_consent.session_approval`，新裝默認開）：每個智能體第一次操作前，被控電腦彈窗請電腦前的人同意（誰能同意跟 approver 設置走）；同意後的這次控制期間按原有風險等級處理，結束控制、斷開或連接中斷（經中繼的）、被控端重啟後要重新同意。拒絕或超時時智能體收到明確的錯誤。
   - 高危操作彈窗：默認焦點在「拒絕」，「批准」2 秒後才能點；關窗或 Esc 等於拒絕。
   - 有確認在等時，遠端調用鼠標、鍵盤、寫剪貼板和掛載工具一律拒絕，防止智能體自己點「批准」。
   - 一鍵斷開（提示條、彈窗、托盤、`rcontrol host pause`、本機管理頁）：寫進 config.json 的 `paused`，重啟後仍保持；斷開時拒絕所有調用和正在等的確認，主動離開中繼並告訴中繼原因，期間不重連。恢復只能在被控端本機做（中繼不能替對方恢復）。
   - 界面用 Python 自帶的 tkinter（彈窗、提示條）和 pystray（托盤），跑在獨立線程；沒有桌面時自動不顯示，功能不受影響。
5. **硬性禁區**：`.ssh`、`.env`、私鑰、證書、密碼庫、瀏覽器 Cookie/登錄數據、遠控軟件自己的數據目錄，任何智能體都讀寫不了；命令裡出現格式化磁盤、刪卷影、關機、讀私鑰等直接拒絕。（命令黑名單只是減速帶；0.3.3 起新裝預設執行命令不逐項確認，真正的保護是：開始控制要同意一次、紅色提示條全程可見、禁區讀寫一律拒絕、隨時可斷開。要更嚴就 `host set exec ask`。）
6. **操作日誌**：被控端和中繼各記一份，每次調用一行（誰、哪台電腦、什麼工具、參數摘要、批准/拒絕、是否成功、耗時），按月分文件。寫入文件的全文不入日誌。
7. **本機密鑰保護**：Windows 上被控端令牌和管理令牌用 DPAPI 加密保存（只有本機本用戶能解開）；其他系統用權限 600 的文件。
8. **其他**：本機接口默認只監聽 127.0.0.1 並校驗 Origin（防止網頁偷偷調用）；管理頁 Cookie 為 HttpOnly + SameSite=Strict，寫操作要 CSRF 頭；登錄錯誤限速；鼠標甩到螢幕左上角可緊急停止鍵鼠操作。

## 5. 支持的系統

| 系統 | 被控端 | 說明 |
|---|---|---|
| Windows 10/11 | ✅ 主要目標 | 一鍵安裝包（雙擊 .cmd，缺 Python 自動裝，預設中繼，彈窗輸入配對碼），計劃任務登錄後自動啟動，默認裝 D 盤 |
| macOS | ✅ | 一鍵安裝包（雙擊 .command，可選安裝位置），LaunchAgent 自動啟動；界面在主線程、被控端在後台線程；需給 Python「屏幕錄製」「輔助功能」權限（啟動時用系統接口檢查，缺了每天最多請系統提示一次）；Retina 截圖坐標按屏幕點數換算；`cmd` 鍵映射為 ⌘ |
| Linux 桌面 | ✅ | 一鍵安裝（install-linux.sh：zenity / kdialog / 終端界面，可選位置，venv 帶系統包以便用 AppIndicator 托盤，桌面自啟動 + 崩潰重啟的 run-host.sh，桌面和應用菜單快捷方式，uninstall-linux.sh）。X11 下截圖鍵鼠可用；Wayland 下截圖改用 grim / gnome-screenshot / spectacle，鍵鼠只對 XWayland 窗口有效，安裝和 `host check` 會提示改用 Xorg 會話 |
| 中繼 | Linux 服務器 | systemd + 現有 Nginx（或 Caddy） |

智能體端不限系統：手機、電腦都行，只要能發 HTTPS。

獨立版（對方電腦不需要 Python）：`scripts/build-standalone.py` 用 PyInstaller 打成 onedir（`packaging/rcbridge.spec`），Windows 出 `rcontrol.exe` 和無窗口的 `rcontrolw.exe`，Mac 出 ad-hoc 簽名的 `RCBridge.app`（LSUIElement，權限列表裡叫「遠控橋」），Linux 出 `app/rcontrol`。Linux 包不帶 X11、字體、libstdc++ 這些系統庫（帶上反而會和系統衝突），只帶 Tcl/Tk 和 Xft，運行時把 `LD_LIBRARY_PATH` 還原，避免 `run_command` 起的子程序用到包裡的庫；Tk 必須帶 Xft，否則中文顯示成 `\uXXXX`。安裝腳本看到 `app/`（Mac 是 `app-arm64/`、`app-x64/`）就跳過 Python 和 pip，其餘流程不變。PyInstaller 不能交叉編譯，三個系統由 `.github/workflows/standalone.yml` 分別構建和測試，`build-oneclick.py --standalone` 按系統打包。

一鍵安裝包由 `scripts/build-oneclick.py` 生成：把中繼地址和批准方式寫進雙擊腳本，被控端配置裡存 `preset_relay`，配對窗口（`host pair-gui`）只問配對碼。配對結果寫進 config.json，運行中的被控端每秒檢查一次，中繼地址或電腦 ID 變了就重連，不用重啟；被中繼撤銷時只停止中繼連接，本機功能照常。連中繼時除了系統證書還加載 certifi（python.org 的 macOS 版 Python 不帶系統證書）。

## 6. 通信協議（中繼 ↔ 被控端）

WebSocket 上的 JSON 消息：

| 方向 | 消息 |
|---|---|
| 被控端 → 中繼 | `hello`（名稱、系統、工具列表）、`result`（調用結果）、`approval_request`（含 `remote_can_approve`）/ `approval_closed`、`bye`（`reason: paused`，電腦前的人斷開了） |
| 中繼 → 被控端 | `call`（id、工具、參數、哪個智能體）、`approval_decision`、`revoked` |

心跳 25–30 秒；斷線自動重連（1 秒起指數退避到 60 秒；被撤銷時停止；本機斷開期間不重連）。

## 7. 這一版沒做、以後可加

- 被控端和智能體之間的端到端加密（讓中繼也看不到內容）
- OAuth 登錄（讓 claude.ai 網頁/手機版用正規連接器方式接入，而不是網址帶令牌）
- 打包成單個 exe（目前需要 Python；可用 PyInstaller 打包）
- 錄屏回放、文件大傳輸、多螢幕選擇界面
