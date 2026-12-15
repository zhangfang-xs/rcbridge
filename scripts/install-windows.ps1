# RC Bridge 遠控橋 —— Windows 被控端安裝
# 用法一（給不懂電腦的人）：雙擊一鍵安裝包裡的「雙擊安裝（Windows）.cmd」，它會用 -Friendly 調用本腳本。
# 用法二（命令行，在本文件上一級目錄打開 PowerShell）：
#   powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -Name home-pc
# 可選參數：
#   -InstallDir D:\RemoteControl  -Port 8765  -NoAutostart
#   -Approver local|any
#       local（默認）：高危操作只能由電腦前的人在彈窗裡批准，你手機上點批准無效。裝在朋友電腦上用這個。
#       any：電腦前的人或你的手機都能批准。裝在你自己、平時沒人在旁邊的電腦上用這個。
#   -Relay https://relay.example.com  預設中繼地址（配對窗口直接用它）
#   -Friendly    圖形界面模式：開始前問一句、找不到 Python 時自動安裝、最後彈出配對窗口、在桌面放快捷方式
#
# 兩種安裝包都用這個腳本：
#   獨立版（上一級目錄有 app\rcontrol.exe）：程序已經打包好，不需要 Python，也不用聯網下載依賴；
#   普通版：用 Python 建虛擬環境、從網上裝依賴。
# 做的事：
#   1. 普通版找 Python 3.10+（-Friendly 時要求帶 tkinter；沒有就從華為雲 / npmmirror / python.org 下載
#      Python 3.13.17 官方安裝包，核對 SHA256 後只裝給當前用戶，放在安裝目錄裡，不改 PATH）
#   2. 獨立版把 app 文件夾複製到安裝目錄；普通版在安裝目錄建虛擬環境，只裝必要的包（aiohttp + 截圖/鼠標鍵盤/剪貼板/進程/托盤庫）
#   3. 初始化被控端（默認只能本機批准）
#   4. -Friendly 時彈出配對窗口，輸入配對碼就連上中繼
#   5. 建一個「登錄後自動啟動」的計劃任務（用你的用戶身份運行，才能操作你的桌面）
# 不會：改防火牆、開端口、裝系統服務、要管理員權限。

param(
    [string]$Name = $env:COMPUTERNAME,
    [string]$InstallDir = "",
    [int]$Port = 8765,
    [switch]$NoAutostart,
    [ValidateSet("local", "any")][string]$Approver = "local",
    [string]$Relay = "",
    [switch]$Friendly
)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try { $Host.UI.RawUI.WindowTitle = "遠控橋 安裝" } catch {}

$PyVersion = "3.13.17"
$PyFile = "python-$PyVersion-amd64.exe"
$PySha256 = "5da012101ba2e17113a9a1cd901e9ce1441086f2b7ecb5de06ec94163899a190"   # 來自 python.org 發布頁
$PyMirrors = @(
    "https://mirrors.huaweicloud.com/python/$PyVersion/$PyFile",
    "https://registry.npmmirror.com/-/binary/python/$PyVersion/$PyFile",
    "https://www.python.org/ftp/python/$PyVersion/$PyFile"
)
$PipIndexes = @("https://pypi.tuna.tsinghua.edu.cn/simple/", "https://mirrors.aliyun.com/pypi/simple/", "https://pypi.org/simple/")

function Show-Box([string]$text, [string]$kind = "Information", [string]$buttons = "OK") {
    if (-not $Friendly) { return "OK" }
    Add-Type -AssemblyName System.Windows.Forms
    return [System.Windows.Forms.MessageBox]::Show($text, "遠控橋", $buttons, $kind).ToString()
}
function Fail([string]$text) {
    Write-Host ""
    Write-Host $text -ForegroundColor Red
    Show-Box ($text + "`n`n可以把這個窗口截圖發給幫你安裝的人。") "Error" | Out-Null
    if ($Friendly) { Read-Host "按回車關閉" | Out-Null }
    exit 1
}
function Step([string]$text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }

if (-not $InstallDir) {
    if (Test-Path "D:\") { $InstallDir = "D:\RemoteControl" } else { $InstallDir = Join-Path $env:LOCALAPPDATA "RemoteControl" }
}
$SrcDir = Split-Path -Parent $PSScriptRoot
# 獨立版：安裝包裡帶著打包好的 app\rcontrol.exe（控制台）和 app\rcontrolw.exe（無窗口）
$Bundle = Test-Path (Join-Path $SrcDir "app\rcontrol.exe")
$Venv = Join-Path $InstallDir "venv"
$DataHome = Join-Path $InstallDir "data\host"

function Pick-InstallDir([string]$current) {
    Add-Type -AssemblyName System.Windows.Forms
    while ($true) {
        $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
        $dlg.Description = "選擇要把「遠控橋」裝在哪個文件夾裡（會在裡面新建 RemoteControl 文件夾）"
        $dlg.ShowNewFolderButton = $true
        $start = Split-Path -Parent $current
        if ($start -and (Test-Path $start)) { $dlg.SelectedPath = $start }
        if ($dlg.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { return $null }
        $picked = $dlg.SelectedPath.TrimEnd('\')
        if ((Split-Path -Leaf $picked) -ieq "RemoteControl") { $target = $picked } else { $target = Join-Path $picked "RemoteControl" }
        try {
            New-Item -ItemType Directory -Force -Path $target | Out-Null
            $probe = Join-Path $target ".write-test"
            Set-Content -Path $probe -Value "ok" -ErrorAction Stop; Remove-Item $probe -Force
            return $target
        } catch {
            Show-Box "這個位置不能寫入（可能需要管理員權限），請換一個文件夾，比如 D 盤或你自己的文檔文件夾。" "Warning" | Out-Null
        }
    }
}

if ($Friendly) {
    $relayText = if ($Relay) { "`n連接的中繼：$($Relay -replace '^https?://','')" } else { "" }
    while ($true) {
        $ans = Show-Box ("將在這台電腦上安裝「遠控橋」，安裝後對方授權的智能體可以遠程操作這台電腦。$relayText`n`n" +
            "· 寫文件、運行命令這類操作每次都會彈窗，你點「批准」才會執行`n" +
            "· 有人操作時屏幕頂部有紅色提示條，隨時可以一鍵斷開`n" +
            $(if ($Bundle) { "· 大約 1 分鐘，不需要 Python，不需要管理員權限`n`n" } else { "· 需要聯網，大約 3 到 10 分鐘，不需要管理員權限`n`n" }) +
            "安裝位置：$InstallDir`n`n" +
            "點「是」裝到這裡；點「否」選擇其他位置；點「取消」不裝。") "Question" "YesNoCancel"
        if ($ans -eq "Yes") { break }
        if ($ans -eq "No") {
            $picked = Pick-InstallDir $InstallDir
            if ($picked) { $InstallDir = $picked }
            continue
        }
        Write-Host "已取消，沒有做任何改動。"; exit 0
    }
    $Venv = Join-Path $InstallDir "venv"
    $DataHome = Join-Path $InstallDir "data\host"
}
Write-Host "安裝目錄：$InstallDir"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

# 1) 找 Python（獨立版不需要）
if ($Bundle) {
    Step "1/5 獨立版，不需要 Python"
    if (-not [Environment]::Is64BitOperatingSystem) { Fail "這個獨立版只支持 64 位 Windows。請改用普通版安裝包。" }
} else {
Step "1/5 準備 Python"
function Test-Py([string]$exe, [string[]]$pre) {
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue) -and -not (Test-Path $exe)) { return $null }
    $code = "import sys;print(sys.version_info[0]*100+sys.version_info[1])"
    if ($Friendly) { $code = "import sys,tkinter;print(sys.version_info[0]*100+sys.version_info[1])" }
    try { $v = & $exe @pre -c $code 2>$null } catch { return $null }
    if ($LASTEXITCODE -eq 0 -and $v -and [int]$v -ge 310) { return [int]$v }
    return $null
}
$py = $null; $pyArgs = @(); $ver = 0
$ownPy = Join-Path $InstallDir "python\python.exe"
foreach ($cand in @("$ownPy|", "py|-3", "python|")) {
    $parts = $cand.Split("|"); $exe = $parts[0]; $pre = @($parts | Select-Object -Skip 1 | Where-Object { $_ })
    $v = Test-Py $exe $pre
    if ($v) { $py = $exe; $pyArgs = $pre; $ver = $v; break }
}
if (-not $py -and $Friendly) {
    Write-Host "這台電腦沒有合適的 Python，下載 Python $PyVersion（約 29 MB）……"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $dl = Join-Path $env:TEMP $PyFile
    $okDl = $false
    foreach ($u in $PyMirrors) {
        try {
            Write-Host "  從 $(([Uri]$u).Host) 下載"
            $ProgressPreference = "SilentlyContinue"
            Invoke-WebRequest -Uri $u -OutFile $dl -UseBasicParsing -TimeoutSec 600
            $h = (Get-FileHash -Algorithm SHA256 $dl).Hash.ToLower()
            if ($h -eq $PySha256) { $okDl = $true; break }
            Write-Host "  文件校驗不對，換一個下載源" -ForegroundColor Yellow
        } catch { Write-Host "  下載失敗：$($_.Exception.Message)" -ForegroundColor Yellow }
    }
    if (-not $okDl) { Fail "Python 下載失敗。請檢查網絡後重新雙擊安裝。" }
    Write-Host "  安裝 Python（只給當前用戶，放在 $InstallDir\python）……"
    $pyTarget = Join-Path $InstallDir "python"
    $p = Start-Process -FilePath $dl -Wait -PassThru -ArgumentList @(
        "/quiet", "InstallAllUsers=0", "TargetDir=`"$pyTarget`"", "PrependPath=0", "Include_launcher=0",
        "Include_test=0", "Include_doc=0", "Include_tcltk=1", "Include_pip=1", "Shortcuts=0", "AssociateFiles=0")
    Remove-Item -Force $dl -ErrorAction SilentlyContinue
    $v = Test-Py $ownPy @()
    if (-not $v) { Fail "Python 安裝沒有成功（退出碼 $($p.ExitCode)）。" }
    "這個 Python 由遠控橋安裝，卸載遠控橋時會一起卸載。" | Out-File -Encoding utf8 (Join-Path $pyTarget "INSTALLED-BY-RCBRIDGE.txt")
    $py = $ownPy; $pyArgs = @(); $ver = $v
}
if (-not $py) {
    Write-Host "沒有找到 Python 3.10+。請先安裝 Python（https://www.python.org/downloads/ ，安裝時勾選 Add to PATH），再運行本腳本；或加 -Friendly 讓腳本自動安裝。" -ForegroundColor Yellow
    exit 1
}
Write-Host "使用 Python：$py ($ver)"
}

# 2) 安裝程序
Step "2/5 安裝遠控橋"
# 先停掉這個目錄裡正在運行的被控端（重裝時），不然程序文件被佔用、複製不了
Stop-ScheduledTask -TaskName "RCBridgeHost" -ErrorAction SilentlyContinue
$AppDir = Join-Path $InstallDir "app"
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { ($_.Name -in @("rcontrol.exe", "rcontrolw.exe") -and $_.ExecutablePath -and $_.ExecutablePath.StartsWith($AppDir, [StringComparison]::OrdinalIgnoreCase)) -or
                   ($_.Name -in @("pythonw.exe", "python.exe") -and $_.CommandLine -like "*rcontrol host run*" -and $_.CommandLine -like "*$DataHome*") } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500
if ($Bundle) {
    if (Test-Path $AppDir) { Remove-Item -Recurse -Force $AppDir -ErrorAction Stop }
    Copy-Item -Recurse -Force (Join-Path $SrcDir "app") $AppDir -ErrorAction Stop
    $info = Join-Path $SrcDir "BUILD-INFO.txt"
    if (Test-Path $info) { Copy-Item -Force $info (Join-Path $AppDir "BUILD-INFO.txt") }
    if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue }
    # 從網上下載的 zip 解壓出來的文件帶「來自網絡」標記，去掉它，免得每次運行都彈安全警告
    Get-ChildItem -Path $AppDir -Recurse -File | Unblock-File -ErrorAction SilentlyContinue
    $RcExe = Join-Path $AppDir "rcontrol.exe"
    $RcwExe = Join-Path $AppDir "rcontrolw.exe"
    $RcPre = @()
    $oldEap = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    $vOut = & $RcExe --version 2>&1 | ForEach-Object { "$_" }
    $vCode = $LASTEXITCODE; $ErrorActionPreference = $oldEap
    if ($vCode -ne 0) {
        Fail ("程序複製好了但運行不了，可能被殺毒軟件攔住了。請在殺毒軟件裡把 $AppDir 加入信任後重新雙擊安裝。`n" + (($vOut | Select-Object -Last 6) -join "`n"))
    }
} else {
if (Test-Path $AppDir) { Remove-Item -Recurse -Force $AppDir -ErrorAction SilentlyContinue }
if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) {
    & $py @pyArgs -m venv "$Venv"
    if ($LASTEXITCODE -ne 0) { Fail "建立虛擬環境失敗" }
}
$VPy = Join-Path $Venv "Scripts\python.exe"
$VPyw = Join-Path $Venv "Scripts\pythonw.exe"
$installed = $false
# 只裝第三方依賴（都是現成的 wheel），遠控橋本身直接複製進虛擬環境，不用 setuptools 構建
$Deps = @("aiohttp>=3.9", "certifi", "pillow>=10", "mss>=9", "pyautogui>=0.9.54", "pyperclip>=1.8", "psutil>=5.9", "pystray>=0.19")
$pipOut = @()
foreach ($idx in $PipIndexes) {
    Write-Host "  下載依賴（$(([Uri]$idx).Host)）……"
    $oldEap = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    $pipOut = & $VPy -m pip install --disable-pip-version-check --quiet --timeout 30 -i $idx @Deps 2>&1 | ForEach-Object { "$_" }
    $pipCode = $LASTEXITCODE; $ErrorActionPreference = $oldEap
    if ($pipCode -eq 0) { $installed = $true; break }
    Write-Host "  這個源下載不了，換下一個"
}
if (-not $installed) { Fail ("安裝依賴失敗，請檢查網絡後重試。`n" + (($pipOut | Select-Object -Last 6) -join "`n")) }
$SitePkgs = (& $VPy -c "import sysconfig; print(sysconfig.get_paths()['purelib'])").Trim()
if (-not $SitePkgs -or -not (Test-Path $SitePkgs)) { Fail "找不到虛擬環境的 site-packages" }
$PkgDst = Join-Path $SitePkgs "rcontrol"
if (Test-Path $PkgDst) { Remove-Item -Recurse -Force $PkgDst }
Copy-Item -Recurse -Force (Join-Path $SrcDir "rcontrol") $PkgDst
Get-ChildItem -Path $PkgDst -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
& $VPy -c "import rcontrol" 2>$null
if ($LASTEXITCODE -ne 0) { Fail "安裝遠控橋程序失敗：無法載入 rcontrol" }
$RcExe = $VPy
$RcwExe = $VPyw
$RcPre = @("-m", "rcontrol")
}
$RcPreStr = ($RcPre -join " ")
if ($RcPreStr) { $RcPreStr += " " }

# 3) 初始化
Step "3/5 初始化"
$env:RCONTROL_HOME = ""
$initArgs = $RcPre + @("host", "init", "--home", $DataHome, "--name", $Name, "--port", $Port, "--approver", $Approver)
if ($Relay) { $initArgs += @("--preset-relay", $Relay) }
$oldEap = $ErrorActionPreference; $ErrorActionPreference = "Continue"
$initOut = & $RcExe @initArgs 2>&1 | ForEach-Object { "$_" }
$initCode = $LASTEXITCODE; $ErrorActionPreference = $oldEap
if ($initCode -ne 0) { Fail ("初始化失敗：" + (($initOut | Select-Object -Last 8) -join "`n")) }
if (-not $Friendly) { $initOut | ForEach-Object { Write-Host $_ } }
& $RcExe @RcPre host consent --home "$DataHome" --approver $Approver | Out-Null
$hasTk = $true
if (-not $Bundle) {
    try { & $VPy -c "import tkinter" 2>$null; if ($LASTEXITCODE -ne 0) { $hasTk = $false } } catch { $hasTk = $false }
}
if (-not $hasTk) {
    Write-Host "提示：這個 Python 沒有 tkinter，電腦上不會彈出確認窗口和提示條（可用命令行或管理頁確認）。重裝 Python 時勾選 tcl/tk 即可。" -ForegroundColor Yellow
}
$cmdPath = Join-Path $InstallDir "rcontrol.cmd"
"@echo off`r`n""$RcExe"" $RcPreStr%*" | Out-File -Encoding Default $cmdPath
[Environment]::SetEnvironmentVariable("RCONTROL_HOME", (Join-Path $InstallDir "data"), "User")

# 快捷方式：桌面 + 開始菜單「遠控橋」
function New-Lnk([string]$path, [string]$arguments, [string]$desc) {
    $l = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    $l.TargetPath = $RcwExe
    $l.Arguments = $arguments
    $l.WorkingDirectory = $InstallDir
    $l.Description = $desc
    $l.Save()
}
$homeArg = "--home ""$DataHome"""
if ($Friendly) {
    $desk = [Environment]::GetFolderPath("Desktop")
    $menu = Join-Path ([Environment]::GetFolderPath("Programs")) "遠控橋"
    New-Item -ItemType Directory -Force -Path $menu | Out-Null
    foreach ($dir in @($desk, $menu)) {
        New-Lnk (Join-Path $dir "斷開遠程控制.lnk") "${RcPreStr}host pause --gui $homeArg" "斷開所有遠程控制"
        New-Lnk (Join-Path $dir "恢復遠程控制.lnk") "${RcPreStr}host resume --gui $homeArg" "恢復遠程控制"
    }
    New-Lnk (Join-Path $menu "連接遠程控制（輸入配對碼）.lnk") "${RcPreStr}host pair-gui $homeArg" "輸入配對碼連接中繼"
    $un = Join-Path $InstallDir "卸載遠控橋.cmd"
    Copy-Item -Recurse -Force (Join-Path $SrcDir "scripts") (Join-Path $InstallDir "scripts") -ErrorAction SilentlyContinue
    "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File ""$InstallDir\scripts\uninstall-windows.ps1"" -InstallDir ""$InstallDir""`r`npause" |
        Out-File -Encoding Default $un
    $l = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $menu "卸載遠控橋.lnk"))
    $l.TargetPath = $un; $l.WorkingDirectory = $InstallDir; $l.Save()
}

# 4) 配對
$paired = $false
if ($Friendly) {
    Step "4/5 輸入配對碼"
    Write-Host "請在彈出的窗口裡輸入對方給你的配對碼。"
    & $RcExe @RcPre host pair-gui --home "$DataHome"
    $paired = ($LASTEXITCODE -eq 0)
} else {
    Step "4/5 配對（跳過：命令行模式請自己運行 rcontrol host pair）"
}

# 5) 登錄後自動啟動
Step "5/5 設置開機自動運行"
if (-not $NoAutostart) {
    $taskName = "RCBridgeHost"
    $runArgs = "${RcPreStr}host run --home ""$DataHome"""
    $action = New-ScheduledTaskAction -Execute $RcwExe -Argument $runArgs -WorkingDirectory $InstallDir
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Days 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    try {
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
            -Principal $principal -Force -ErrorAction Stop | Out-Null
        Start-ScheduledTask -TaskName $taskName
        Write-Host "已建立登錄後自動啟動的計劃任務 $taskName，並已啟動。"
    } catch {
        # 沒有權限建計劃任務時退回「啟動」文件夾快捷方式
        $startup = [Environment]::GetFolderPath("Startup")
        New-Lnk (Join-Path $startup "RCBridgeHost.lnk") $runArgs "遠控橋被控端"
        Start-Process -FilePath $RcwExe -ArgumentList $runArgs -WorkingDirectory $InstallDir
        Write-Host "計劃任務建立失敗（$($_.Exception.Message)），已改用「啟動」文件夾快捷方式，並已啟動。"
    }
}

if ($Friendly) {
    if ($paired) {
        $msg = "安裝完成，這台電腦已經可以被遠程控制。`n`n" +
            "· 有人操作時，屏幕頂部會出現紅色提示條`n" +
            "· 寫文件、運行命令這類操作會彈窗，你不點「批准」就不會執行`n" +
            "· 隨時斷開：點提示條或右下角托盤圖標上的「斷開」，或雙擊桌面上的「斷開遠程控制」`n" +
            "· 想恢復：雙擊桌面上的「恢復遠程控制」`n" +
            "· 卸載：開始菜單 → 遠控橋 → 卸載遠控橋"
    } else {
        $msg = "安裝完成，但還沒有輸入配對碼，所以現在還不能被遠程控制。`n`n" +
            "拿到配對碼後：開始菜單 → 遠控橋 → 連接遠程控制（輸入配對碼）。"
    }
    Show-Box $msg | Out-Null
    exit 0
}

Write-Host ""
Write-Host "安裝完成。常用命令（在 $InstallDir 下）："
Write-Host "  .\rcontrol.cmd host status                 查看運行狀態"
Write-Host "  .\rcontrol.cmd host add-agent --name codex 授權本機智能體（直連）"
Write-Host "  .\rcontrol.cmd host pair --relay https://relay.example.com --code 配對碼   加入中繼"
Write-Host "  .\rcontrol.cmd host pair-gui               用窗口輸入配對碼"
Write-Host "  .\rcontrol.cmd host pause                  一鍵斷開所有遠程控制（托盤圖標和提示條上也有「斷開」）"
Write-Host "  .\rcontrol.cmd host resume                 恢復遠程控制"
Write-Host "  管理頁：http://127.0.0.1:$Port/admin"
