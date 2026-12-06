param(
    [Parameter(Mandatory = $true)]
    [string]$SetupPath,
    [string]$Root = 'C:\ProgramData\HathorCI',
    [string]$LogOutputDir = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
if (-not $env:CI -and -not $Force) {
    throw 'Refusing to run the installer smoke test outside CI without -Force.'
}
if (-not $LogOutputDir) {
    $tempRoot = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [IO.Path]::GetTempPath() }
    $LogOutputDir = Join-Path $tempRoot 'HathorCI-logs'
}
$helperLog = Join-Path $env:TEMP 'HathorWebInstall.log'
$serviceName = 'HathorCI'
$postgresService = 'HathorPostgres'
$port = 5052
$appDir = Join-Path $Root 'app'
$dataRoot = Join-Path $Root 'data-root'
$songs = Join-Path $Root 'media\songs'
$podcasts = Join-Path $Root 'media\podcasts'
$installLog = Join-Path $Root 'install.log'
$uninstallLog = Join-Path $Root 'uninstall.log'

function Wait-Health([int]$Port, [int]$TimeoutSeconds = 120) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/api/health/ready" -TimeoutSec 5
            if ($response.StatusCode -eq 200) { return }
        } catch { }
        Start-Sleep -Seconds 2
    }
    throw "Health check failed on port $Port"
}

function Clean-Root {
    if (Test-Path $Root) {
        takeown /F $Root /R /D Y | Out-Null
        icacls $Root /reset /T /C | Out-Null
        Remove-Item $Root -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Remove-TestServices {
    foreach ($name in @($serviceName, $postgresService)) {
        $service = Get-Service -Name $name -ErrorAction SilentlyContinue
        if (-not $service) { continue }
        Stop-Service -Name $name -Force -ErrorAction SilentlyContinue
        sc.exe delete $name | Out-Null
    }
}

function Remove-TestEnvironment {
    $names = @(
        'ASPNETCORE_ENVIRONMENT', 'JWT_KEY', 'HATHOR_DB_PASSWORD', 'HATHOR_LOGS_DB_PASSWORD',
        'Database__ConnectionString', 'Database__StorageRoot', 'Library__SongsPath',
        'Library__PodcastsPath', 'MobileApp__ApkDirectory', 'DesktopApp__PackageDirectory',
        'Logging__ConnectionString', 'Hathor__LogDirectory', 'ApiInfo__Version',
        'AiDj__AssistantBaseUrl', 'AiDj__Token'
    )
    foreach ($name in $names) {
        [Environment]::SetEnvironmentVariable($name, $null, 'Machine')
    }
}

try {
    if (Test-Path $LogOutputDir) { Remove-Item $LogOutputDir -Recurse -Force }
    New-Item -ItemType Directory -Path $LogOutputDir -Force | Out-Null
    Clean-Root
    New-Item -ItemType Directory -Path $Root -Force | Out-Null

    $installArgs = @(
        '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
        "/DIR=`"$appDir`"",
        '/PORT=5052',
        "/DATAROOT=`"$dataRoot`"",
        "/SONGS=`"$songs`"",
        "/PODCASTS=`"$podcasts`"",
        '/DBMODE=Local',
        '/DBPORT=5433',
        '/SERVICE=HathorCI',
        '/ALLOWLAN=0',
        '/SKIPTOOLS=1',
        "/LOG=`"$installLog`""
    )
    $install = Start-Process -FilePath $SetupPath -ArgumentList $installArgs -Wait -PassThru
    if ($install.ExitCode -ne 0) { throw "Installer failed with exit $($install.ExitCode)" }

    Wait-Health -Port $port
    if (-not (Get-Service -Name $serviceName -ErrorAction SilentlyContinue)) { throw "$serviceName service missing" }
    if (-not (Get-Service -Name $postgresService -ErrorAction SilentlyContinue)) { throw "$postgresService service missing" }
    if (-not (Test-Path (Join-Path $dataRoot 'postgres\data\PG_VERSION'))) { throw 'PostgreSQL data missing' }

    $uninstaller = Join-Path $appDir 'unins000.exe'
    if (-not (Test-Path $uninstaller)) { throw 'Uninstaller missing' }
    $uninstall = Start-Process -FilePath $uninstaller -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=`"$uninstallLog`"") -Wait -PassThru
    if ($uninstall.ExitCode -ne 0) { throw "Uninstaller failed with exit $($uninstall.ExitCode)" }

    if (Get-Service -Name $serviceName -ErrorAction SilentlyContinue) { throw "$serviceName service still exists" }
    if (Get-Service -Name $postgresService -ErrorAction SilentlyContinue) { throw "$postgresService service still exists" }
    if (Test-Path $dataRoot) { throw 'Test data root still exists' }
    Write-Host 'WINDOWS INSTALLER SMOKE PASS'
} finally {
    try {
        New-Item -ItemType Directory -Path $LogOutputDir -Force | Out-Null
        foreach ($log in @($installLog, $uninstallLog, $helperLog)) {
            if (Test-Path $log) {
                Copy-Item -LiteralPath $log -Destination $LogOutputDir -Force
            }
        }
    } catch { }
    if (Test-Path $installLog) { Get-Content $installLog -Tail 60 }
    if (Test-Path $uninstallLog) { Get-Content $uninstallLog -Tail 60 }
    if (Test-Path $helperLog) { Get-Content $helperLog -Tail 60 }
    Remove-TestServices
    Remove-NetFirewallRule -DisplayName 'Hathor' -ErrorAction SilentlyContinue
    Remove-Item -Path 'HKLM:\Software\Hathor\Web' -Recurse -Force -ErrorAction SilentlyContinue
    Remove-TestEnvironment
    Clean-Root
}
