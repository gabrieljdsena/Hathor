# Stage the Windows installer payload and compile the Inno Setup installer.
#   .\scripts\package-installer.ps1
#   .\scripts\package-installer.ps1 -SkipPublish
#   .\scripts\package-installer.ps1 -SkipPostgresDownload
param(
    [switch]$SkipPublish,
    [switch]$SkipPostgresDownload,
    [string]$InnoSetupPath = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$root = Split-Path -Parent $PSScriptRoot
$installerDir = Join-Path $root 'installer'
$versionPath = Join-Path $root 'version.json'
$toolsPath = Join-Path $installerDir 'tools.json'
$artifacts = Join-Path $root 'artifacts\web'
$cacheDir = Join-Path $installerDir '.cache'
$payloadDir = Join-Path $installerDir 'payload\postgres'
$vcPayloadDir = Join-Path $installerDir 'payload\vcredist'

if (-not (Test-Path $versionPath)) { throw "Missing version file: $versionPath" }
if (-not (Test-Path $toolsPath)) { throw "Missing tools manifest: $toolsPath" }
$version = Get-Content $versionPath -Raw | ConvertFrom-Json
$versionName = [string]$version.versionName
if ($versionName -notmatch '^[0-9A-Za-z][0-9A-Za-z._-]*$') {
    throw 'versionName may only contain letters, digits, dots, underscores and dashes.'
}
$publishDir = Join-Path $artifacts "hathor-web-$versionName-win-x64"

if (-not $SkipPublish) {
    & (Join-Path $PSScriptRoot 'package.ps1')
}
if (-not (Test-Path (Join-Path $publishDir 'Hathor.Api.exe'))) {
    throw "Publish output missing at $publishDir. Run package.ps1 first."
}

$manifest = Get-Content $toolsPath -Raw | ConvertFrom-Json
$pg = $manifest.postgres
$pgZip = Join-Path $cacheDir ("postgresql-$($pg.version)-windows-x64-binaries.zip")
New-Item -ItemType Directory -Path $cacheDir -Force | Out-Null

if (-not $SkipPostgresDownload) {
    $needDownload = $true
    if (Test-Path $pgZip) {
        $hash = (Get-FileHash -LiteralPath $pgZip -Algorithm SHA256).Hash.ToLowerInvariant()
        $needDownload = $hash -ne $pg.sha256.ToLowerInvariant()
        if ($needDownload) { Remove-Item -LiteralPath $pgZip -Force }
    }
    if ($needDownload) {
        Write-Host "[installer] downloading PostgreSQL $($pg.version)"
        $lastError = $null
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            try {
                Invoke-WebRequest -UseBasicParsing -Uri $pg.url -OutFile $pgZip -TimeoutSec 1200
                $lastError = $null
                break
            } catch {
                $lastError = $_.Exception.Message
                if ($attempt -lt 3) { Start-Sleep -Seconds 3 }
            }
        }
        if ($lastError) { throw "PostgreSQL download failed: $lastError" }
    }
}
if (-not (Test-Path $pgZip)) { throw "PostgreSQL archive missing at $pgZip" }
$actualHash = (Get-FileHash -LiteralPath $pgZip -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actualHash -ne $pg.sha256.ToLowerInvariant()) {
    throw "PostgreSQL checksum mismatch for $pgZip"
}

Write-Host '[installer] staging PostgreSQL bin/lib/share'
if (Test-Path $payloadDir) { Remove-Item -LiteralPath $payloadDir -Recurse -Force }
New-Item -ItemType Directory -Path $payloadDir -Force | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::OpenRead($pgZip)
try {
    foreach ($entry in $zip.Entries) {
        if ($entry.FullName.EndsWith('/')) { continue }
        if ($entry.FullName -notmatch '^pgsql/(bin|lib|share)/') { continue }
        $relative = $entry.FullName.Substring('pgsql/'.Length)
        $destination = Join-Path $payloadDir $relative
        $parent = Split-Path -Parent $destination
        if ($parent -and -not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $destination, $true)
    }
} finally {
    $zip.Dispose()
}

$vc = $manifest.vcRedist
$vcExe = Join-Path $cacheDir ("VC_redist.$($vc.version).x64.exe")
$needVcDownload = $true
if (Test-Path $vcExe) {
    $hash = (Get-FileHash -LiteralPath $vcExe -Algorithm SHA256).Hash.ToLowerInvariant()
    $needVcDownload = $hash -ne $vc.sha256.ToLowerInvariant()
    if ($needVcDownload) { Remove-Item -LiteralPath $vcExe -Force }
}
if ($needVcDownload) {
    Write-Host "[installer] downloading Visual C++ runtime $($vc.version)"
    $lastError = $null
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $vc.url -OutFile $vcExe -TimeoutSec 600
            $lastError = $null
            break
        } catch {
            $lastError = $_.Exception.Message
            if ($attempt -lt 3) { Start-Sleep -Seconds 3 }
        }
    }
    if ($lastError) { throw "Visual C++ runtime download failed: $lastError" }
}
if (-not (Test-Path $vcExe)) { throw "Visual C++ runtime archive missing at $vcExe" }
$vcHash = (Get-FileHash -LiteralPath $vcExe -Algorithm SHA256).Hash.ToLowerInvariant()
if ($vcHash -ne $vc.sha256.ToLowerInvariant()) {
    throw "Visual C++ runtime checksum mismatch for $vcExe"
}
if (Test-Path $vcPayloadDir) { Remove-Item -LiteralPath $vcPayloadDir -Recurse -Force }
New-Item -ItemType Directory -Path $vcPayloadDir -Force | Out-Null
Copy-Item -LiteralPath $vcExe -Destination (Join-Path $vcPayloadDir 'VC_redist.x64.exe') -Force

$iscc = $InnoSetupPath
if (-not $iscc) {
    $candidates = @()
    foreach ($base in @(${env:ProgramFiles(x86)}, $env:ProgramFiles)) {
        if ([string]::IsNullOrWhiteSpace($base)) { continue }
        $candidates += Get-ChildItem (Join-Path $base 'Inno Setup *\ISCC.exe') -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty FullName
    }
    $iscc = $candidates | Select-Object -First 1
    if (-not $iscc) {
        $cmd = Get-Command iscc.exe -ErrorAction SilentlyContinue
        if ($cmd) { $iscc = $cmd.Source }
    }
}
if (-not $iscc -or -not (Test-Path $iscc)) {
    throw 'Inno Setup 6 is required. Install it from https://jrsoftware.org/isinfo.php or pass -InnoSetupPath.'
}

Write-Host '[installer] compiling Inno Setup installer'
$iss = Join-Path $installerDir 'HathorWeb.iss'
& $iscc "/DMyAppVersion=$versionName" "/DPublishDir=$publishDir" "/DPostgresDir=$payloadDir" "/DVCRedistDir=$vcPayloadDir" $iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed (exit $LASTEXITCODE)" }

$setup = Join-Path $artifacts "hathor-web-$versionName-win-x64-setup.exe"
if (-not (Test-Path $setup)) { throw "Installer output missing at $setup" }
$sha = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant()
"$sha  $([IO.Path]::GetFileName($setup))" | Set-Content "$setup.sha256" -Encoding ASCII

Write-Host ''
Write-Host "Installer: $setup"
Write-Host "Size:      $((Get-Item $setup).Length) bytes"
Write-Host "SHA-256:   $sha"
