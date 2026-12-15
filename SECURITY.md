# 安全政策 / Security Policy

## 報告漏洞 / Reporting a vulnerability

請不要公開提交 issue。用 GitHub 的 **Private vulnerability reporting**（倉庫 Security 頁 →
"Report a vulnerability"）私下報告，我會盡快處理。

Please do not open a public issue for security problems. Use GitHub's
**Private vulnerability reporting** (the repo's Security tab → "Report a
vulnerability").

## 這是一個遠程控制工具 / This is a remote-control tool

遠控橋讓已授權的智能體在被控電腦上截屏、移動鼠標、打字、讀寫文件、執行命令。
**只用在你自己的電腦，或你已獲明確授權的電腦上。** 內建的多道防線：

- 每台被控電腦要先用一次性配對碼配對，每個智能體要單獨授權，隨時可撤銷。
- 被控電腦有「開始控制時先同意」（session-approval，預設開）：每次開始控制會彈一次確認。
- 控制期間屏幕頂部一直顯示紅色提示條，電腦前的人隨時可一鍵斷開。
- 禁區（`.ssh`、`.env`、私鑰、證書、密碼庫、瀏覽器登錄數據、遠控軟件自己的數據目錄）
  任何智能體都讀寫不了；格式化磁盤、關機、讀私鑰等危險命令直接拒絕。

**預設行為（0.3.3 起）需要知悉：** 新安裝在「開始控制」被同意一次之後，控制端就能在
被控電腦上無提示地執行命令、寫文件、打開程序，直到對方按「斷開」或控制結束；全程紅色
提示條可見。想要每個高危操作都單獨確認：`rcontrol host set exec ask`（write / launch /
mount 同理）。想要連「開始控制」那一次也不彈：`rcontrol host consent --session-approval off`
（更危險，不建議）。
