$Root = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $Root 'logs\projects'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

function Add-GoToPath {
    $existing = Get-Command go -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($existing -and $existing.Source) {
        return (Split-Path -Parent $existing.Source)
    }
    $candidates = @(
        'C:\Program Files\Go\bin',
        "$env:ProgramFiles\Go\bin",
        "$env:LOCALAPPDATA\Programs\Go\bin",
        "$env:USERPROFILE\scoop\shims"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path (Join-Path $c 'go.exe'))) {
            $env:Path = "$c;$env:Path"
            return $c
        }
    }
    return $null
}

function Find-PnpmCommand {
    if ($env:Path) {
        foreach ($dir in ($env:Path -split ';')) {
            $trimmed = $dir.Trim().Trim('"')
            if (-not $trimmed) { continue }
            foreach ($exe in @('pnpm.exe', 'pnpm.cmd')) {
                $full = Join-Path $trimmed $exe
                if (Test-Path -LiteralPath $full) {
                    return $full
                }
            }
        }
    }
    foreach ($name in @('pnpm.exe', 'pnpm.cmd', 'pnpm')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd -and $cmd.Source) {
            return $cmd.Source
        }
    }
    return $null
}

function Add-PnpmToPath {
    $existing = Find-PnpmCommand
    if ($existing) {
        return (Split-Path -Parent $existing)
    }
    $candidates = @()
    $npmPrefix = (npm prefix -g 2>$null)
    if ($npmPrefix) { $candidates += $npmPrefix.Trim() }
    if ($env:APPDATA) { $candidates += (Join-Path $env:APPDATA 'npm') }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA 'pnpm') }
    if ($env:USERPROFILE) { $candidates += (Join-Path $env:USERPROFILE 'scoop\shims') }
    foreach ($c in $candidates) {
        if (-not $c) { continue }
        foreach ($exe in @('pnpm.cmd', 'pnpm.exe')) {
            if (Test-Path (Join-Path $c $exe)) {
                $env:Path = "$c;$env:Path"
                return $c
            }
        }
    }
    return $null
}

function Get-GitHubToken {
    param([string]$RootDir = $Root)
    $tokenFile = Join-Path $RootDir 'configs\core\github_token.txt'
    if (Test-Path -LiteralPath $tokenFile) {
        foreach ($line in Get-Content -LiteralPath $tokenFile -Encoding UTF8 -ErrorAction SilentlyContinue) {
            $trimmed = $line.Trim()
            if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
            # 仅接受长度 >= 16 且为纯可见 ASCII（无空白）的真实 Token，过滤中文占位说明
            if ($trimmed.Length -ge 16 -and $trimmed -cmatch '^[\x21-\x7E]+$') {
                return $trimmed
            }
        }
    }
    foreach ($envTok in @($env:GITHUB_TOKEN, $env:GH_TOKEN)) {
        if ($envTok) {
            $trimmed = $envTok.Trim()
            if ($trimmed.Length -ge 16 -and $trimmed -cmatch '^[\x21-\x7E]+$') {
                return $trimmed
            }
        }
    }
    return ''
}

function Resolve-UvPython {
    param([Parameter(Mandatory = $true)][string]$Version)
    # 绕开 %APPDATA%\uv\python 下的版本别名 <JUNCTION> 装入点，
    # 避免 Windows 报 os error 448 (ERROR_UNTRUSTED_MOUNT_POINT)。
    $installDir = if ($env:UV_PYTHON_INSTALL_DIR) {
        $env:UV_PYTHON_INSTALL_DIR
    } elseif ($env:APPDATA) {
        Join-Path $env:APPDATA 'uv\python'
    } else {
        ''
    }
    if ($installDir -and (Test-Path -LiteralPath $installDir)) {
        $pattern = "cpython-$Version.*"
        $candidates = Get-ChildItem -LiteralPath $installDir -Directory -Filter $pattern -ErrorAction SilentlyContinue |
            Where-Object { ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0 } |
            Sort-Object Name -Descending
        foreach ($dir in $candidates) {
            $exe = Join-Path $dir.FullName 'python.exe'
            if (Test-Path -LiteralPath $exe) {
                return $exe
            }
        }
    }
    return $Version
}

function Invoke-Logged {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $false)][object[]]$Arguments = @(),
        [Parameter(Mandatory = $true)][string]$LogFile,
        [switch]$Append
    )
    $errFile = "$LogFile.err"
    $inFile = "$LogFile.in"
    if (-not $Append -and (Test-Path $LogFile)) { Remove-Item -LiteralPath $LogFile -Force }
    if (Test-Path $errFile) { Remove-Item -LiteralPath $errFile -Force }
    [System.IO.File]::WriteAllBytes($inFile, @())
    try {
        $p = Start-Process -FilePath $FilePath -ArgumentList $Arguments -NoNewWindow -Wait -PassThru `
            -RedirectStandardInput $inFile -RedirectStandardOutput $LogFile -RedirectStandardError $errFile
    } finally {
        if (Test-Path $inFile) { Remove-Item -LiteralPath $inFile -Force -ErrorAction SilentlyContinue }
    }
    if (Test-Path $errFile) {
        $errText = Get-Content -LiteralPath $errFile -Raw -ErrorAction SilentlyContinue
        if ($errText) { Add-Content -LiteralPath $LogFile -Value $errText }
        Remove-Item -LiteralPath $errFile -Force -ErrorAction SilentlyContinue
    }
    Get-Content -LiteralPath $LogFile -Tail 5 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host $_ }
    return $p.ExitCode
}
