$ErrorActionPreference = "Stop"
$target = Join-Path $env:LOCALAPPDATA "Programs/Wuxu"
$source = [IO.Path]::GetFullPath($PSScriptRoot)
if (-not (Test-Path -LiteralPath (Join-Path $source "Wuxu.exe") -PathType Leaf)) { throw "Extract the complete Wuxu package first." }
if ([IO.Path]::GetFullPath($target) -ne $source) {
    $previous = Join-Path $target "Wuxu.exe"
    if (Test-Path -LiteralPath $previous -PathType Leaf) {
        $running = Start-Process -FilePath $previous -ArgumentList stop -WindowStyle Hidden -Wait -PassThru
        if ($running.ExitCode -ne 0) { throw "Close the workbench and allow outstanding jobs to finish before updating." }
    }
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    Get-ChildItem -LiteralPath $source | Copy-Item -Destination $target -Recurse -Force
}
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath("DesktopDirectory")) "Wuxu.lnk"))
$shortcut.TargetPath = Join-Path $target "Wuxu-Desktop.exe"
$shortcut.IconLocation = "$($shortcut.TargetPath),0"
$shortcut.Arguments = ""
$shortcut.WorkingDirectory = $target
$shortcut.WindowStyle = 1
$shortcut.Save()
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$taskName = "Wuxu Local Service " + $identity.User.Value
$action = New-ScheduledTaskAction -Execute (Join-Path $target "Wuxu.exe") -Argument "serve" -WorkingDirectory $target
$principal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings -Description "Wuxu local shopping service, started on demand by the desktop or MCP client." -Force | Out-Null
Set-Content -LiteralPath (Join-Path $target "service-task.txt") -Value $taskName -Encoding ascii
$config = @{mcpServers=@{wuxu=@{command=(Join-Path $target "Wuxu.exe");args=@("mcp");env=@{WUXU_CALLER="personal"}}}}
$config | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $target "mcp.local.json") -Encoding utf8
Write-Host "Installed: $target"
Write-Host "Desktop shortcut: Wuxu. MCP configuration: mcp.local.json"
