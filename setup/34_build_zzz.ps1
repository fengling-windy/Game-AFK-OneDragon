param([string]$ProjectDir = '', [string]$ProjectKey = '')
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\_common.ps1"

$proj = if ($ProjectDir) { $ProjectDir } else { Join-Path $Root 'ZenlessZoneZero-OneDragon' }
if (-not (Test-Path (Join-Path $proj '.git'))) { throw 'ZenlessZoneZero-OneDragon source missing, install or clone it first' }

Push-Location $proj
try {
    $pySpec = Resolve-UvPython '3.11'
    $hasLock = Test-Path -LiteralPath (Join-Path $proj 'uv.lock')
    if ($hasLock) {
        Write-Host "[ZZZ] uv sync --frozen (Python: $pySpec)..."
        $code = Invoke-Logged -FilePath 'uv' -Arguments @('sync', '--frozen', '--python', $pySpec) -LogFile (Join-Path $LogDir 'zzz_build.log')
        if ($code -ne 0) {
            Write-Host '[ZZZ] uv sync --frozen failed, retrying without --frozen...'
            $code = Invoke-Logged -FilePath 'uv' -Arguments @('sync', '--python', $pySpec) -LogFile (Join-Path $LogDir 'zzz_build.log') -Append
            if ($code -eq 0) {
                & git checkout -q -- uv.lock 2>$null
            }
        }
    } else {
        Write-Host "[ZZZ] uv sync (Python: $pySpec)..."
        $code = Invoke-Logged -FilePath 'uv' -Arguments @('sync', '--python', $pySpec) -LogFile (Join-Path $LogDir 'zzz_build.log')
    }
    if ($code -ne 0) { throw "uv sync failed ($code)" }

    $py = Join-Path $proj '.venv\Scripts\python.exe'
    if (-not (Test-Path $py)) { throw "venv python missing: $py" }
    Write-Host '[ZZZ] done'
} finally {
    Pop-Location
}
