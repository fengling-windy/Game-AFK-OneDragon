param([string]$ProjectDir = '', [string]$ProjectKey = '')
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\_common.ps1"

$proj = if ($ProjectDir) { $ProjectDir } else { Join-Path $Root 'BetterGI' }
$targetKey = if ($ProjectKey) { $ProjectKey } else { 'BetterGI' }
if (-not (Test-Path (Join-Path $proj '.git'))) { throw 'BetterGI source missing, install or clone it first' }

# 根据 BetterGenshinImpact.csproj 中的 <TargetFramework> 动态识别所需 .NET SDK 主版本（上游已升级 .NET 10）
$csprojPath = Join-Path $proj 'BetterGenshinImpact\BetterGenshinImpact.csproj'
$targetMajor = '10'
if (Test-Path -LiteralPath $csprojPath) {
    $csprojRaw = Get-Content -LiteralPath $csprojPath -Raw -ErrorAction SilentlyContinue
    $tfmMatch = [regex]::Match($csprojRaw, '<TargetFramework>\s*net(\d+)\.')
    if ($tfmMatch.Success) {
        $targetMajor = $tfmMatch.Groups[1].Value
    }
}

function Resolve-DotnetExe {
    $cmd = Get-Command dotnet -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) { return $cmd.Source }
    $fallback = 'C:\Program Files\dotnet\dotnet.exe'
    if (Test-Path -LiteralPath $fallback) {
        $env:Path = "C:\Program Files\dotnet;$env:Path"
        return $fallback
    }
    return $null
}

function Test-DotnetSdkMajor {
    param([string]$DotnetExe, [string]$Major)
    if (-not $DotnetExe) { return $false }
    $sdks = & $DotnetExe --list-sdks 2>$null
    return [bool]($sdks | Where-Object { $_ -match ("^" + [regex]::Escape($Major) + "\.") })
}

Write-Host "[BetterGI] checking .NET $targetMajor SDK..."
$dotnetExe = Resolve-DotnetExe
if (-not (Test-DotnetSdkMajor -DotnetExe $dotnetExe -Major $targetMajor)) {
    Write-Host "[BetterGI] installing Microsoft.DotNet.SDK.$targetMajor via winget..."
    winget install --id "Microsoft.DotNet.SDK.$targetMajor" -e --accept-source-agreements --accept-package-agreements --disable-interactivity
    if (Test-Path -LiteralPath 'C:\Program Files\dotnet') {
        $env:Path = "C:\Program Files\dotnet;$env:Path"
    }
    $dotnetExe = Resolve-DotnetExe
    if (-not (Test-DotnetSdkMajor -DotnetExe $dotnetExe -Major $targetMajor)) {
        throw ".NET $targetMajor SDK not found after install; please install Microsoft.DotNet.SDK.$targetMajor manually and retry"
    }
}

Push-Location $proj
try {
    Write-Host '[BetterGI] dotnet publish...'
    $code = Invoke-Logged -FilePath $dotnetExe -Arguments @(
        'publish', 'BetterGenshinImpact\BetterGenshinImpact.csproj',
        '-c', 'Release', '-r', 'win-x64', '--self-contained', 'false',
        '--disable-build-servers', '-o', 'publish'
    ) -LogFile (Join-Path $LogDir 'bettergi_build.log')
    if ($code -ne 0) { throw "dotnet publish failed ($code)" }

    $venvPy = Join-Path $Root '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venvPy) {
        Write-Host '[BetterGI] linking config/log dirs...'
        Push-Location $Root
        & $venvPy (Join-Path $Root 'setup\config_tool.py') link --project $targetKey
        Pop-Location
    }

    Write-Host '[BetterGI] done: ' (Join-Path $proj 'publish\BetterGI.exe')
} finally {
    Pop-Location
}
