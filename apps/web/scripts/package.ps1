# Build a self-contained Hathor web release for one runtime.
# Produces artifacts/web/hathor-web-<version>-<runtime>/ plus a .zip.
#
#   .\scripts\package.ps1
#   .\scripts\package.ps1 -Runtime win-x64
#   .\scripts\package.ps1 -SkipFrontend
param(
    [string]$Runtime = 'win-x64',
    [switch]$SkipFrontend
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$versionPath = Join-Path $root 'version.json'
$frontend = Join-Path $root 'frontend\hathor-web'
$wwwroot = Join-Path $root 'src\Hathor.Api\wwwroot'
$artifacts = Join-Path $root 'artifacts\web'

if (-not (Test-Path $versionPath)) { throw "Missing version file: $versionPath" }
$version = Get-Content $versionPath -Raw | ConvertFrom-Json
$versionCode = [int]$version.versionCode
$versionName = [string]$version.versionName
if ($versionCode -le 0) { throw 'versionCode must be a positive integer.' }
if ($versionName -notmatch '^[0-9A-Za-z][0-9A-Za-z._-]*$') {
    throw 'versionName may only contain letters, digits, dots, underscores and dashes.'
}

$outDir = Join-Path $artifacts "hathor-web-$versionName-$Runtime"
$zipPath = "$outDir.zip"
$npm = if ($env:OS -eq 'Windows_NT') { 'npm.cmd' } else { 'npm' }

if (-not $SkipFrontend) {
    Write-Host '[package] frontend (npm run build)'
    Push-Location $frontend
    try {
        if (-not (Test-Path 'node_modules')) {
            & $npm ci
            if ($LASTEXITCODE -ne 0) { throw "npm ci failed (exit $LASTEXITCODE)" }
        }
        & $npm run build
        if ($LASTEXITCODE -ne 0) { throw "frontend build failed (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }

    Write-Host '[package] refreshing API wwwroot'
    Remove-Item "$wwwroot\*" -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $wwwroot -Force | Out-Null
    Copy-Item (Join-Path $frontend 'dist\*') $wwwroot -Recurse -Force
}

if (-not (Test-Path (Join-Path $wwwroot 'index.html'))) {
    throw "Frontend output missing at $wwwroot. Run without -SkipFrontend."
}

Write-Host "[package] publishing self-contained $Runtime"
if (Test-Path $outDir) { Remove-Item $outDir -Recurse -Force }
New-Item -ItemType Directory -Path $artifacts -Force | Out-Null
dotnet publish (Join-Path $root 'src\Hathor.Api\Hathor.Api.csproj') `
    -c Release `
    -r $Runtime `
    --self-contained true `
    -p:PublishSingleFile=false `
    -p:PublishTrimmed=false `
    -p:DebugType=None `
    -p:DebugSymbols=false `
    -o $outDir
if ($LASTEXITCODE -ne 0) { throw "backend publish failed (exit $LASTEXITCODE)" }

Copy-Item $versionPath (Join-Path $outDir 'version.json') -Force
$productionJson = @{ ApiInfo = @{ Version = $versionName } } | ConvertTo-Json -Depth 4
[System.IO.File]::WriteAllText(
    (Join-Path $outDir 'appsettings.Production.json'),
    $productionJson,
    (New-Object System.Text.UTF8Encoding($false)))

Write-Host '[package] packing zip'
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory(
    $outDir,
    $zipPath,
    [System.IO.Compression.CompressionLevel]::Optimal,
    $false
)

$sha = (Get-FileHash $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
$size = (Get-Item $zipPath).Length
"$sha  $([System.IO.Path]::GetFileName($zipPath))" |
    Set-Content "$zipPath.sha256" -Encoding ASCII

Write-Host ''
Write-Host "Version:  $versionCode / $versionName"
Write-Host "Package:  $zipPath"
Write-Host "Size:     $size bytes"
Write-Host "SHA-256:  $sha"
