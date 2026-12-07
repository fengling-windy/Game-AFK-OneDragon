param([string]$ProjectDir = '', [string]$ProjectKey = '')
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\_common.ps1"

$proj = if ($ProjectDir) { $ProjectDir } else { Join-Path $Root 'March7thAssistant' }
if (-not (Test-Path (Join-Path $proj '.git'))) { throw 'March7thAssistant source missing, install or clone it first' }

Push-Location $proj
try {
    $pySpec = Resolve-UvPython '3.12'
    $hasLock = Test-Path -LiteralPath (Join-Path $proj 'uv.lock')
    if ($hasLock) {
        Write-Host "[M7A] uv sync --frozen (Python: $pySpec)..."
        $code = Invoke-Logged -FilePath 'uv' -Arguments @('sync', '--frozen', '--python', $pySpec) -LogFile (Join-Path $LogDir 'm7a_build.log')
        if ($code -ne 0) {
            Write-Host '[M7A] uv sync --frozen failed, retrying without --frozen...'
            $code = Invoke-Logged -FilePath 'uv' -Arguments @('sync', '--python', $pySpec) -LogFile (Join-Path $LogDir 'm7a_build.log') -Append
            if ($code -eq 0) {
                & git checkout -q -- uv.lock 2>$null
            }
        }
    } else {
        Write-Host "[M7A] uv sync (Python: $pySpec)..."
        $code = Invoke-Logged -FilePath 'uv' -Arguments @('sync', '--python', $pySpec) -LogFile (Join-Path $LogDir 'm7a_build.log')
    }
    if ($code -ne 0) { throw "uv sync failed ($code)" }

    Write-Host '[M7A] smoke test: main.py -h'
    $py = Join-Path $proj '.venv\Scripts\python.exe'
    $code = Invoke-Logged -FilePath $py -Arguments @('main.py', '-h') -LogFile (Join-Path $LogDir 'm7a_smoke.log')
    if ($code -ne 0) { throw "smoke test failed ($code)" }
    Write-Host '[M7A] done'
} finally {
    Pop-Location
}
