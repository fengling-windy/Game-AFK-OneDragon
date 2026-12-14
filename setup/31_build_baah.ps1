param([string]$ProjectDir = '', [string]$ProjectKey = '')
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\_common.ps1"

$proj = if ($ProjectDir) { $ProjectDir } else { Join-Path $Root 'BAAH' }
if (-not (Test-Path (Join-Path $proj '.git'))) { throw 'BAAH source missing, install or clone it first' }

$reqPath = Join-Path $proj 'requirements.txt'
$raw = Get-Content -LiteralPath $reqPath -Raw
$m = [regex]::Match($raw, '(?s)###CORE###(.*?)###CORE_END###')
if (-not $m.Success) { throw 'requirements.txt CORE section not found' }
$coreReq = Join-Path $proj 'requirements-core.txt'
[System.IO.File]::WriteAllText($coreReq, $m.Groups[1].Value.Trim() + "`r`n", (New-Object System.Text.UTF8Encoding($false)))

$pySpec = Resolve-UvPython '3.11'
Write-Host "[BAAH] create venv (Python: $pySpec, required by onnxruntime 1.16.2)..."
$code = Invoke-Logged -FilePath 'uv' -Arguments @('venv', '--clear', '--python', $pySpec, (Join-Path $proj '.venv')) -LogFile (Join-Path $LogDir 'baah_build.log')
if ($code -ne 0) { throw "uv venv failed ($code)" }

$py = Join-Path $proj '.venv\Scripts\python.exe'
Write-Host '[BAAH] install CORE requirements...'
$code = Invoke-Logged -FilePath 'uv' -Arguments @('pip', 'install', '--python', $py, '-r', $coreReq) -LogFile (Join-Path $LogDir 'baah_build.log') -Append
if ($code -ne 0) { throw "pip install failed ($code)" }

function Ensure-BaahAdb {
    param([string]$ProjDir)
    $adbDir = Join-Path $ProjDir 'tools\adb'
    $adbExe = Join-Path $adbDir 'adb.exe'
    if (Test-Path -LiteralPath $adbExe) { return $true }

    New-Item -ItemType Directory -Path $adbDir -Force | Out-Null
    $candidates = @()
    $cmd = Get-Command adb -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) { $candidates += $cmd.Source }
    if ($env:ANDROID_HOME) { $candidates += (Join-Path $env:ANDROID_HOME 'platform-tools\adb.exe') }
    if ($env:ANDROID_SDK_ROOT) { $candidates += (Join-Path $env:ANDROID_SDK_ROOT 'platform-tools\adb.exe') }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA 'Android\Sdk\platform-tools\adb.exe') }
    $candidates += @(
        'C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe',
        'C:\Program Files\Netease\MuMu Player 12\shell\adb.exe',
        'C:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe'
    )
    # 若仓库内已有其他 BAAH 实例的 tools\adb，也可复用
    Get-ChildItem -LiteralPath $Root -Directory -Filter 'BAAH*' -ErrorAction SilentlyContinue | ForEach-Object {
        $cand = Join-Path $_.FullName 'tools\adb\adb.exe'
        if ($cand -ne $adbExe) { $candidates += $cand }
    }
    foreach ($src in $candidates) {
        if ($src -and (Test-Path -LiteralPath $src)) {
            $srcDir = Split-Path -Parent $src
            Write-Host "[BAAH] copying adb from $srcDir..."
            Copy-Item -LiteralPath $src -Destination $adbExe -Force
            foreach ($dll in @('AdbWinApi.dll', 'AdbWinUsbApi.dll', 'libwinpthread-1.dll')) {
                $dllPath = Join-Path $srcDir $dll
                if (Test-Path -LiteralPath $dllPath) {
                    Copy-Item -LiteralPath $dllPath -Destination (Join-Path $adbDir $dll) -Force
                }
            }
            return $true
        }
    }

    Write-Host '[BAAH] downloading Android platform-tools (adb)...'
    $tmpZip = Join-Path $env:TEMP ("baah_adb_" + [guid]::NewGuid().ToString('N') + '.zip')
    $tmpDir = Join-Path $env:TEMP ("baah_adb_" + [guid]::NewGuid().ToString('N'))
    try {
        Invoke-WebRequest -Uri 'https://dl.google.com/android/repository/platform-tools-latest-windows.zip' -OutFile $tmpZip -UseBasicParsing -TimeoutSec 300
        $zipLen = (Get-Item -LiteralPath $tmpZip).Length
        if ($zipLen -le 0 -or $zipLen -gt (512MB)) { throw "unexpected platform-tools archive size: $zipLen" }
        $hash = (Get-FileHash -LiteralPath $tmpZip -Algorithm SHA256).Hash.ToLower()
        Write-Host "[BAAH] platform-tools SHA-256: $hash"
        Expand-Archive -LiteralPath $tmpZip -DestinationPath $tmpDir -Force
        $pt = Join-Path $tmpDir 'platform-tools'
        if (Test-Path -LiteralPath (Join-Path $pt 'adb.exe')) {
            Copy-Item -Path (Join-Path $pt '*') -Destination $adbDir -Recurse -Force
            return (Test-Path -LiteralPath $adbExe)
        }
    } catch {
        Write-Warning "[BAAH] failed to download platform-tools: $_"
    } finally {
        Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    return $false
}

function Ensure-BaahAria2 {
    param([string]$ProjDir)
    $ariaDir = Join-Path $ProjDir 'tools\aria2'
    $ariaExe = Join-Path $ariaDir 'aria2c.exe'
    if (Test-Path -LiteralPath $ariaExe) { return $true }

    New-Item -ItemType Directory -Path $ariaDir -Force | Out-Null
    $candidates = @()
    $cmd = Get-Command aria2c -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) { $candidates += $cmd.Source }
    Get-ChildItem -LiteralPath $Root -Directory -Filter 'BAAH*' -ErrorAction SilentlyContinue | ForEach-Object {
        $cand = Join-Path $_.FullName 'tools\aria2\aria2c.exe'
        if ($cand -ne $ariaExe) { $candidates += $cand }
    }
    foreach ($src in $candidates) {
        if ($src -and (Test-Path -LiteralPath $src)) {
            Write-Host "[BAAH] copying aria2c from $src..."
            Copy-Item -LiteralPath $src -Destination $ariaExe -Force
            return $true
        }
    }

    Write-Host '[BAAH] downloading aria2c from GitHub Releases...'
    $tmpZip = Join-Path $env:TEMP ("baah_aria2_" + [guid]::NewGuid().ToString('N') + '.zip')
    $tmpDir = Join-Path $env:TEMP ("baah_aria2_" + [guid]::NewGuid().ToString('N'))
    try {
        $headers = @{ 'User-Agent' = 'Game-AFK-OneDragon'; 'Accept' = 'application/vnd.github+json' }
        $tok = Get-GitHubToken -RootDir $Root
        if ($tok) { $headers['Authorization'] = "Bearer $tok" }
        $rel = Invoke-RestMethod -Uri 'https://api.github.com/repos/aria2/aria2/releases/latest' -Headers $headers -TimeoutSec 60
        $asset = $rel.assets | Where-Object { $_.name -match 'win-64bit.*\.zip$' } | Select-Object -First 1
        if (-not $asset) { throw 'win-64bit zip asset not found in aria2/aria2 latest release' }
        $dlUrl = [string]$asset.browser_download_url
        if (-not $dlUrl.StartsWith('https://', [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "refusing non-HTTPS download url: $dlUrl"
        }
        Invoke-WebRequest -Uri $dlUrl -Headers $headers -OutFile $tmpZip -UseBasicParsing -TimeoutSec 300
        $zipLen = (Get-Item -LiteralPath $tmpZip).Length
        if ($zipLen -le 0 -or $zipLen -gt (256MB)) { throw "unexpected aria2 archive size: $zipLen" }
        $gotHash = (Get-FileHash -LiteralPath $tmpZip -Algorithm SHA256).Hash.ToLower()
        $expectedDigest = [string]($asset.digest)
        if ($expectedDigest -match '^sha256:([0-9a-fA-F]{64})$') {
            $wantHash = $Matches[1].ToLower()
            if ($gotHash -ne $wantHash) {
                throw "aria2 SHA-256 mismatch: expected $wantHash, got $gotHash"
            }
            Write-Host "[BAAH] aria2 SHA-256 verified: $gotHash"
        } else {
            Write-Host "[BAAH] aria2 SHA-256: $gotHash"
        }
        Expand-Archive -LiteralPath $tmpZip -DestinationPath $tmpDir -Force
        $found = Get-ChildItem -LiteralPath $tmpDir -Recurse -File -Filter 'aria2c.exe' | Select-Object -First 1
        if ($found) {
            Copy-Item -LiteralPath $found.FullName -Destination $ariaExe -Force
            return (Test-Path -LiteralPath $ariaExe)
        }
    } catch {
        Write-Warning "[BAAH] failed to download aria2c: $_"
    } finally {
        Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    return $false
}

Write-Host '[BAAH] ensuring tools (adb / aria2)...'
if (-not (Ensure-BaahAdb -ProjDir $proj)) {
    Write-Warning '[BAAH] tools\adb\adb.exe unavailable; please install Android platform-tools or place adb.exe into BAAH\tools\adb\'
}
if (-not (Ensure-BaahAria2 -ProjDir $proj)) {
    Write-Warning '[BAAH] tools\aria2\aria2c.exe unavailable; please place aria2c.exe into BAAH\tools\aria2\'
}

Write-Host '[BAAH] smoke test: import core modules'
$code = Invoke-Logged -FilePath $py -Arguments @('-c', '"import cv2, yaml, onnxruntime; print(''baah core imports ok'')"') -LogFile (Join-Path $LogDir 'baah_smoke.log')
if ($code -ne 0) { throw "smoke test failed ($code)" }
Write-Host '[BAAH] done'
