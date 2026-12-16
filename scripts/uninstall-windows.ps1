# 卸載 Windows 被控端：停止並刪除計劃任務、快捷方式和程序；默認保留數據目錄（日誌和授權），加 -RemoveData 一併刪除。
# 如果 Python 是遠控橋自己裝的（安裝目錄\python），也一起卸載。
param([string]$InstallDir = "", [switch]$RemoveData)
$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
if (-not $InstallDir) {
    if (Test-Path "D:\RemoteControl") { $InstallDir = "D:\RemoteControl" } else { $InstallDir = Join-Path $env:LOCALAPPDATA "RemoteControl" }
}
Write-Host "卸載遠控橋：$InstallDir"
Stop-ScheduledTask -TaskName "RCBridgeHost" -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "RCBridgeHost" -Confirm:$false -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { ($_.Name -in @("pythonw.exe", "python.exe") -and $_.CommandLine -like "*rcontrol host*") -or
                   ($_.Name -in @("rcontrol.exe", "rcontrolw.exe") -and $_.ExecutablePath -and
                    $_.ExecutablePath.StartsWith((Join-Path $InstallDir "app"), [StringComparison]::OrdinalIgnoreCase)) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Remove-Item -Force (Join-Path ([Environment]::GetFolderPath("Startup")) "RCBridgeHost.lnk") -ErrorAction SilentlyContinue
$desk = [Environment]::GetFolderPath("Desktop")
Remove-Item -Force (Join-Path $desk "遠程控制.lnk"), (Join-Path $desk "斷開遠程控制.lnk"), (Join-Path $desk "恢復遠程控制.lnk") -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force (Join-Path ([Environment]::GetFolderPath("Programs")) "遠控橋") -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
Remove-Item -Recurse -Force (Join-Path $InstallDir "venv") -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force (Join-Path $InstallDir "app") -ErrorAction SilentlyContinue
Remove-Item -Force (Join-Path $InstallDir "rcontrol.cmd") -ErrorAction SilentlyContinue
[Environment]::SetEnvironmentVariable("RCONTROL_HOME", $null, "User")

$ownPy = Join-Path $InstallDir "python"
if (Test-Path (Join-Path $ownPy "INSTALLED-BY-RCBRIDGE.txt")) {
    Write-Host "卸載遠控橋自己裝的 Python……"
    $keys = Get-ChildItem "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall" -ErrorAction SilentlyContinue |
        ForEach-Object { Get-ItemProperty $_.PsPath } |
        Where-Object { $_.DisplayName -like "Python 3.13.17 (64-bit)" -and $_.BundleCachePath }
    foreach ($k in $keys) {
        Start-Process -FilePath $k.BundleCachePath -ArgumentList "/uninstall", "/quiet" -Wait -ErrorAction SilentlyContinue
    }
    Remove-Item -Recurse -Force $ownPy -ErrorAction SilentlyContinue
}

if ($RemoveData) {
    Remove-Item -Recurse -Force (Join-Path $InstallDir "data") -ErrorAction SilentlyContinue
    Write-Host "已卸載並刪除數據。"
} else {
    Write-Host "已卸載。數據（日誌、授權）保留在 $(Join-Path $InstallDir 'data')，需要時可手動刪除。"
}
