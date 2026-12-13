# ScreenTime 安装脚本
# 用法：
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Action install
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Action uninstall
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Action status
param(
    [ValidateSet('install', 'uninstall', 'status')]
    [string]$Action = 'status'
)

$ErrorActionPreference = 'Stop'
$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$runName = 'ScreenTimeCollector'
$desktop = [Environment]::GetFolderPath('Desktop')
$hostsFile = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'

# 读取 config.json 里的别名；留空 / 127.0.0.1 表示不写 hosts（默认，无需管理员）
function Get-Alias {
    $cfgPath = Join-Path $base 'config.json'
    $exPath = Join-Path $base 'config.example.json'
    if (Test-Path $cfgPath) { $cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json }
    elseif (Test-Path $exPath) { $cfg = Get-Content $exPath -Raw -Encoding UTF8 | ConvertFrom-Json }
    else { return '' }
    $a = [string]$cfg.host_alias
    if ($a -eq '127.0.0.1' -or $a -eq 'localhost' -or $a -eq '') { return '' }
    return $a
}

# 依次尝试：py 启动器 -> 常见安装目录 -> PATH
function Get-PythonExe {
    param([string]$ExeName = 'pythonw.exe')
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) {
        try {
            $exe = & $py.Source -3 -c "import sys;print(sys.executable)" 2>$null
            if ($exe -and (Test-Path $exe)) {
                $cand = Join-Path (Split-Path $exe) $ExeName
                if (Test-Path $cand) { return $cand }
                return $exe
            }
        } catch { }
    }
    foreach ($v in @('314', '313', '312', '311', '310')) {
        $cand = Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\$ExeName"
        if (Test-Path $cand) { return $cand }
        $cand = Join-Path $env:ProgramFiles "Python$v\$ExeName"
        if (Test-Path $cand) { return $cand }
    }
    $cmd = Get-Command $ExeName -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $pr = New-Object Security.Principal.WindowsPrincipal($id)
    return $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Ensure-Hosts {
    $alias = Get-Alias
    if (-not $alias) {
        Write-Host 'hosts 别名: 未配置（直接用 127.0.0.1，无需管理员）'
        return
    }
    $content = Get-Content -LiteralPath $hostsFile -Raw -ErrorAction SilentlyContinue
    if ($content -and $content -match [regex]::Escape($alias)) {
        Write-Host "hosts 已存在: $alias"
        return
    }
    if (-not (Test-Admin)) {
        Write-Host "需要管理员权限写入 hosts（别名 $alias），正在提权..."
        $args = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Action install"
        Start-Process -FilePath powershell.exe -ArgumentList $args -Verb RunAs -Wait
        return
    }
    Add-Content -LiteralPath $hostsFile -Value "`r`n127.0.0.1`t$alias" -Encoding ASCII
    Write-Host "已写入 hosts: 127.0.0.1`t$alias"
}

switch ($Action) {
    'install' {
        $pyw = Get-PythonExe 'pythonw.exe'
        if (-not $pyw) { throw '没有找到 Python，请先安装 Python 3.10+ 并勾选 Add to PATH' }

        Ensure-Hosts

        $collector = Join-Path $base 'collector.py'
        $cmdLine = '"{0}" "{1}"' -f $pyw, $collector
        New-Item -Path $runKey -Force | Out-Null
        Set-ItemProperty -Path $runKey -Name $runName -Value $cmdLine
        Write-Host "已注册自启: $runName"

        $lnkPath = Join-Path $desktop '使用看板.lnk'
        $sh = New-Object -ComObject WScript.Shell
        $lnk = $sh.CreateShortcut($lnkPath)
        $lnk.TargetPath = Join-Path $base '打开看板.vbs'
        $lnk.WorkingDirectory = $base
        $lnk.Description = 'ScreenTime 使用看板'
        $ico = Join-Path $base 'ScreenTime.ico'
        if (Test-Path $ico) { $lnk.IconLocation = $ico }
        $lnk.Save()
        Write-Host "已创建桌面快捷方式: $lnkPath"

        $running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -like '*collector.py*' }
        if (-not $running) {
            Start-Process -FilePath $pyw -ArgumentList ('"{0}"' -f $collector) -WindowStyle Hidden
            Write-Host '采集器已启动'
        } else {
            Write-Host '采集器已在运行'
        }
    }
    'uninstall' {
        Remove-ItemProperty -Path $runKey -Name $runName -ErrorAction SilentlyContinue
        Write-Host '已移除自启项'
        $lnkPath = Join-Path $desktop '使用看板.lnk'
        if (Test-Path $lnkPath) { Remove-Item -LiteralPath $lnkPath -Force; Write-Host '已删除快捷方式' }
        Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -like '*collector.py*' -or $_.CommandLine -like '*server.py*' } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host "已停止 PID $($_.ProcessId)" }
        Write-Host '数据保留在 data\usage.db；hosts 记录需手动删除'
    }
    'status' {
        $pyw = Get-PythonExe 'pythonw.exe'
        Write-Host ("pythonw: " + $(if ($pyw) { $pyw } else { '未找到' }))
        $v = Get-ItemProperty -Path $runKey -Name $runName -ErrorAction SilentlyContinue
        Write-Host ("自启项: " + $(if ($v) { '已注册' } else { '未注册' }))
        $procs = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -like '*collector.py*' }
        Write-Host ("采集器进程: " + @($procs).Count)
        $alias = Get-Alias
        if (-not $alias) {
            Write-Host 'hosts 别名: 未配置（使用 127.0.0.1）'
        } else {
            $h = Get-Content -LiteralPath $hostsFile -Raw -ErrorAction SilentlyContinue
            Write-Host ("hosts 别名: " + $(if ($h -match [regex]::Escape($alias)) { $alias } else { '未写入' }))
        }
        $db = Join-Path $base 'data\usage.db'
        if (Test-Path $db) {
            Write-Host ("数据库: " + [math]::Round((Get-Item $db).Length / 1KB, 1) + " KB")
        } else {
            Write-Host '数据库: 尚未创建'
        }
    }
}
