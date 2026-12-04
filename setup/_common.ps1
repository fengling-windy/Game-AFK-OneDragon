$Root = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $Root 'logs\projects'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

function Add-GoToPath {
    $candidates = @(
        'C:\Program Files\Go\bin',
        "$env:ProgramFiles\Go\bin",
        "$env:LOCALAPPDATA\Programs\Go\bin"
    )
    foreach ($c in $candidates) {
        if (Test-Path (Join-Path $c 'go.exe')) {
            $env:Path = "$c;$env:Path"
            return $c
        }
    }
    return $null
}

function Add-PnpmToPath {
    $npmPrefix = (npm prefix -g 2>$null)
    if ($npmPrefix -and (Test-Path (Join-Path $npmPrefix 'pnpm.cmd'))) {
        $env:Path = "$npmPrefix;$env:Path"
        return $npmPrefix
    }
    return $null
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
