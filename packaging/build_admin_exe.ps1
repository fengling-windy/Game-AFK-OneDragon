param(
    [string]$Version = "2.4.0",
    [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (-not $OutputPath) {
    $OutputPath = Join-Path $Root "dist\Game-AFK-OneDragon-Admin.exe"
}

$outParent = Split-Path -Parent $OutputPath
if ($outParent -and -not (Test-Path $outParent)) {
    New-Item -ItemType Directory -Force -Path $outParent | Out-Null
}

$cscCandidates = @(
    (Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
    (Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe")
)
$csc = $null
foreach ($cand in $cscCandidates) {
    if ($cand -and (Test-Path $cand)) {
        $csc = $cand
        break
    }
}
if (-not $csc) {
    $cmd = Get-Command csc.exe -ErrorAction SilentlyContinue
    if ($cmd) { $csc = $cmd.Source }
}
if (-not $csc) {
    throw "csc.exe (.NET Framework 4.x compiler) not found."
}

$numericParts = @()
foreach ($part in ($Version -split '\.')) {
    if ($part -match '^(\d+)') {
        $numericParts += $Matches[1]
    }
}
while ($numericParts.Count -lt 3) { $numericParts += "0" }
$asmVer = "{0}.{1}.{2}.0" -f $numericParts[0], $numericParts[1], $numericParts[2]

$sourcePath = Join-Path $PSScriptRoot "AdminLauncher.cs"
$manifestPath = Join-Path $PSScriptRoot "AdminLauncher.manifest"
$iconPath = Join-Path $Root "gui\afk.ico"
$tempAsmInfo = Join-Path ([System.IO.Path]::GetTempPath()) ("afk_admin_asminfo_" + [System.Guid]::NewGuid().ToString("N") + ".cs")

$safeInfoVer = $Version.Replace('"', '')
$asmInfoContent = @"
using System.Reflection;

[assembly: AssemblyTitle("Game-AFK-OneDragon (Admin)")]
[assembly: AssemblyDescription("Game-AFK-OneDragon 管理员模式启动器")]
[assembly: AssemblyCompany("Game-AFK-OneDragon Contributors")]
[assembly: AssemblyProduct("Game-AFK-OneDragon")]
[assembly: AssemblyCopyright("Copyright (C) 2026 fengling-windy (GPL-3.0)")]
[assembly: AssemblyVersion("$asmVer")]
[assembly: AssemblyFileVersion("$asmVer")]
[assembly: AssemblyInformationalVersion("$safeInfoVer")]
"@

try {
    [System.IO.File]::WriteAllText($tempAsmInfo, $asmInfoContent, (New-Object System.Text.UTF8Encoding($true)))

    $cscArgs = @(
        "/nologo",
        "/target:winexe",
        "/platform:x64",
        "/optimize+",
        "/utf8output",
        "/codepage:65001",
        "/out:$OutputPath",
        "/win32manifest:$manifestPath"
    )
    if (Test-Path $iconPath) {
        $cscArgs += "/win32icon:$iconPath"
    }
    $cscArgs += $sourcePath
    $cscArgs += $tempAsmInfo

    & $csc @cscArgs
    if ($LASTEXITCODE -ne 0) {
        throw "csc.exe failed with exit code $LASTEXITCODE"
    }
    if (-not (Test-Path $OutputPath)) {
        throw "$OutputPath was not produced"
    }
    Write-Host "[pack] built admin launcher -> $OutputPath"
}
finally {
    if (Test-Path $tempAsmInfo) {
        Remove-Item $tempAsmInfo -Force -ErrorAction SilentlyContinue
    }
}
