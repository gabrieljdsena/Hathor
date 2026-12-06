#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [ValidateSet('Install', 'Uninstall', 'Stop', 'TestDatabase')]
    [string]$Action = 'Install',
    [string]$ConfigFile = '',
    [string]$AppDir = '',
    [string]$Version = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$script:LogPath = Join-Path $env:TEMP 'HathorWebInstall.log'
$script:Config = @{}

function Write-Log {
    param([string]$Message)
    $line = '[{0:yyyy-MM-dd HH:mm:ss}] {1}' -f (Get-Date), $Message
    Write-Host $line
    try { Add-Content -LiteralPath $script:LogPath -Value $line -Encoding UTF8 } catch { }
}

function Fail {
    param([string]$Message)
    Write-Log "ERROR: $Message"
    throw $Message
}

function Read-KeyValueFile {
    param([string]$Path)
    $values = @{}
    if (-not (Test-Path -LiteralPath $Path)) { return $values }
    foreach ($line in Get-Content -LiteralPath $Path) {
        if ($line -match '^\s*$' -or $line -match '^\s*#') { continue }
        $index = $line.IndexOf('=')
        if ($index -lt 1) { continue }
        $key = $line.Substring(0, $index).Trim()
        $value = $line.Substring($index + 1)
        $values[$key] = $value
    }
    return $values
}

function Get-Setting {
    param([string]$Name, [string]$Default = '')
    if ($script:Config.ContainsKey($Name) -and $script:Config[$Name] -ne '') {
        return [string]$script:Config[$Name]
    }
    return $Default
}

function Get-BoolSetting {
    param([string]$Name, [bool]$Default = $false)
    $value = Get-Setting $Name ''
    if ($value -eq '') { return $Default }
    return $value -in @('1', 'true', 'True', 'yes', 'Yes')
}

function New-RandomSecret {
    param([int]$Length = 32)
    $chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'
    $bytes = New-Object byte[] $Length
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $result = New-Object System.Text.StringBuilder
    foreach ($byte in $bytes) { [void]$result.Append($chars[$byte % $chars.Length]) }
    return $result.ToString()
}

function Get-MachineEnvironment {
    param([string]$Name)
    $value = [Environment]::GetEnvironmentVariable($Name, 'Machine')
    if ([string]::IsNullOrWhiteSpace($value)) {
        $value = [Environment]::GetEnvironmentVariable($Name, 'Process')
    }
    return $value
}

function Set-MachineEnvironment {
    param([string]$Name, [string]$Value)
    [Environment]::SetEnvironmentVariable($Name, $Value, 'Machine')
    [Environment]::SetEnvironmentVariable($Name, $Value, 'Process')
}

function Remove-MachineEnvironment {
    param([string]$Name)
    [Environment]::SetEnvironmentVariable($Name, $null, 'Machine')
    [Environment]::SetEnvironmentVariable($Name, $null, 'Process')
}

function Invoke-External {
    param(
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$ErrorMessage
    )
    Write-Log "Running $([IO.Path]::GetFileName($FilePath))"
    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $FilePath @Arguments 2>&1
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorAction
    }
    foreach ($line in $output) {
        if ($null -ne $line -and "$line".Trim() -ne '') { Write-Log "  $line" }
    }
    if ($exitCode -ne 0) {
        Fail "$ErrorMessage (exit $exitCode)"
    }
    return ($output | Out-String).Trim()
}

function Assert-SafeDirectory {
    param([string]$Path, [string]$Label)
    $full = [IO.Path]::GetFullPath($Path)
    if ($full.Length -le 3) { Fail "$Label is not a safe directory: $Path" }
    $forbidden = @($env:WINDIR, $env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramData, $env:USERPROFILE)
    foreach ($candidate in $forbidden) {
        if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
        $candidateFull = [IO.Path]::GetFullPath($candidate).TrimEnd('\')
        if ($full.TrimEnd('\') -ieq $candidateFull) {
            Fail "$Label is not a safe directory: $Path"
        }
    }
    return $full
}

function Set-RestrictedAcl {
    param([string]$Path, [switch]$AllowNetworkService)
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $sids = @('*S-1-5-32-544', '*S-1-5-18')
    $currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($currentSid) {
        $currentSid = "*$currentSid"
        if ($sids -notcontains $currentSid) { $sids += $currentSid }
    }
    if ($AllowNetworkService) { $sids += '*S-1-5-20' }
    $fileGrants = @($sids | ForEach-Object { "$_`:F" })
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer) {
        $dirGrants = @($sids | ForEach-Object { "$_`:(OI)(CI)F" })
        & icacls.exe $Path /inheritance:r /grant:r $dirGrants /T /C | Out-Null
        & icacls.exe $Path /grant $fileGrants /T /C | Out-Null
    } else {
        & icacls.exe $Path /inheritance:r /grant:r $fileGrants /C | Out-Null
    }
    if ($LASTEXITCODE -ne 0) { Fail "Could not set ACLs on $Path" }
}

function Wait-ForService {
    param([string]$Name, [string]$Status, [int]$TimeoutSeconds = 60)
    $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if (-not $service) { Fail "Service '$Name' does not exist." }
    try {
        $service.WaitForStatus($Status, [TimeSpan]::FromSeconds($TimeoutSeconds))
    } catch {
        Fail "Service '$Name' did not reach '$Status' within $TimeoutSeconds seconds."
    }
}

function Stop-ServiceIfRunning {
    param([string]$Name, [int]$TimeoutSeconds = 60)
    $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if (-not $service -or $service.Status -eq 'Stopped') { return }
    Write-Log "Stopping service '$Name'"
    try {
        Stop-Service -Name $Name -Force -ErrorAction Stop
        $service.WaitForStatus('Stopped', [TimeSpan]::FromSeconds($TimeoutSeconds))
    } catch {
        & sc.exe stop $Name | Out-Null
        Start-Sleep -Seconds 2
        $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
        if ($service -and $service.Status -ne 'Stopped') {
            Fail "Could not stop service '$Name'."
        }
    }
}

function Remove-ServiceIfExists {
    param([string]$Name)
    $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if (-not $service) { return }
    Stop-ServiceIfRunning -Name $Name
    Write-Log "Removing service '$Name'"
    & sc.exe delete $Name | Out-Null
    for ($i = 0; $i -lt 20; $i++) {
        if (-not (Get-Service -Name $Name -ErrorAction SilentlyContinue)) { return }
        Start-Sleep -Milliseconds 500
    }
    Fail "Could not remove service '$Name'."
}

function Test-TcpPort {
    param([string]$HostName, [int]$Port, [int]$TimeoutMs = 3000)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Wait-ForHealth {
    param([int]$Port, [string]$ServiceName, [int]$TimeoutSeconds = 120)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $uri = "http://127.0.0.1:$Port/api/health/ready"
    while ((Get-Date) -lt $deadline) {
        $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
        if ($service -and $service.Status -eq 'Stopped') {
            Fail "Service '$ServiceName' stopped before becoming ready. See $($script:AppLogDirectory)."
        }
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri $uri -TimeoutSec 5
            if ($response.StatusCode -eq 200) { return }
        } catch { }
        Start-Sleep -Seconds 2
    }
    Fail "Hathor did not become ready at $uri. See $($script:AppLogDirectory)."
}

function Invoke-Psql {
    param(
        [string]$Psql,
        [string[]]$Arguments,
        [string]$Password,
        [string]$ErrorMessage
    )
    $previous = $env:PGPASSWORD
    $env:PGPASSWORD = $Password
    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Psql @Arguments 2>&1
        $exitCode = $LASTEXITCODE
        foreach ($line in $output) {
            if ($null -ne $line -and "$line".Trim() -ne '') { Write-Log "  psql: $line" }
        }
        if ($exitCode -ne 0) { Fail "$ErrorMessage (exit $exitCode)" }
        return ($output | Out-String).Trim()
    } finally {
        $ErrorActionPreference = $previousErrorAction
        if ($null -eq $previous) { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
        else { $env:PGPASSWORD = $previous }
    }
}

function Quote-SqlLiteral {
    param([string]$Value)
    return $Value.Replace("'", "''")
}

function Initialize-LocalPostgres {
    param(
        [string]$AppDir,
        [string]$DataRoot,
        [int]$Port,
        [string]$DatabaseName,
        [string]$DatabaseUser,
        [string]$ExistingPassword
    )
    $postgresRoot = Join-Path $DataRoot 'postgres'
    $dataDir = Join-Path $postgresRoot 'data'
    $binDir = Join-Path $AppDir 'postgres\bin'
    $initdb = Join-Path $binDir 'initdb.exe'
    $pgCtl = Join-Path $binDir 'pg_ctl.exe'
    $psql = Join-Path $binDir 'psql.exe'
    $pgIsReady = Join-Path $binDir 'pg_isready.exe'
    if (-not (Test-Path $initdb) -or -not (Test-Path $psql)) {
        Fail "Bundled PostgreSQL was not found under $binDir."
    }

    & icacls.exe $AppDir /grant '*S-1-5-20:(RX)' | Out-Null
    & icacls.exe (Join-Path $AppDir 'postgres') /grant '*S-1-5-20:(OI)(CI)RX' /T /C | Out-Null
    & icacls.exe (Join-Path $AppDir 'postgres') /grant '*S-1-5-20:(RX)' /T /C | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "Could not grant NetworkService access to the PostgreSQL binaries." }

    New-Item -ItemType Directory -Path $postgresRoot -Force | Out-Null
    $superPasswordFile = Join-Path $postgresRoot 'superuser.pw'
    $newCluster = -not (Test-Path (Join-Path $dataDir 'PG_VERSION'))

    if ($newCluster) {
        Write-Log 'Initializing local PostgreSQL cluster'
        if (Test-Path $dataDir) { Remove-Item -LiteralPath $dataDir -Recurse -Force }
        New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
        Set-RestrictedAcl -Path $dataDir -AllowNetworkService

        $superPassword = New-RandomSecret 40
        $passwordFile = Join-Path $env:TEMP ('hathor-pg-' + [Guid]::NewGuid().ToString('N') + '.pw')
        [IO.File]::WriteAllText($passwordFile, $superPassword, [Text.Encoding]::ASCII)
        try {
            Invoke-External $initdb @(
                '-D', $dataDir,
                '-U', 'postgres',
                "--pwfile=$passwordFile",
                '--auth=scram-sha-256',
                '--encoding=UTF8',
                '--locale=C'
            ) 'PostgreSQL initdb failed'
        } finally {
            Remove-Item -LiteralPath $passwordFile -Force -ErrorAction SilentlyContinue
        }

        [IO.File]::WriteAllText($superPasswordFile, $superPassword, [Text.Encoding]::ASCII)
        Set-RestrictedAcl -Path $superPasswordFile

        $config = @(
            '',
            '# Hathor installer settings',
            "listen_addresses = '127.0.0.1'",
            "port = $Port",
            'logging_collector = on',
            "log_directory = 'log'",
            "log_filename = 'postgresql-%Y-%m-%d.log'",
            'log_rotation_age = 1d',
            'log_rotation_size = 10MB'
        )
        Add-Content -LiteralPath (Join-Path $dataDir 'postgresql.conf') -Value $config -Encoding ASCII
        $hba = @(
            '',
            '# Hathor installer settings',
            'host all all 127.0.0.1/32 scram-sha-256',
            'host all all ::1/128 scram-sha-256'
        )
        Add-Content -LiteralPath (Join-Path $dataDir 'pg_hba.conf') -Value $hba -Encoding ASCII
        Set-RestrictedAcl -Path $dataDir -AllowNetworkService
    } else {
        if (-not (Test-Path $superPasswordFile)) {
            Fail "Existing PostgreSQL cluster found at $dataDir but $superPasswordFile is missing."
        }
        $superPassword = (Get-Content -LiteralPath $superPasswordFile -Raw).Trim()
    }

    $vcRuntime = Join-Path $env:WINDIR 'System32\VCRUNTIME140.dll'
    if (-not (Test-Path $vcRuntime)) {
        $vcRedist = Join-Path $AppDir 'installer\VC_redist.x64.exe'
        if (-not (Test-Path $vcRedist)) {
            Fail 'Microsoft Visual C++ runtime is missing and VC_redist.x64.exe was not found.'
        }
        Write-Log 'Installing Microsoft Visual C++ runtime'
        $vcProcess = Start-Process -FilePath $vcRedist -ArgumentList '/install', '/quiet', '/norestart' -Wait -PassThru -WindowStyle Hidden
        if (@(0, 1638, 3010) -notcontains $vcProcess.ExitCode) {
            Fail "Visual C++ runtime installation failed (exit $($vcProcess.ExitCode))."
        }
    }

    $serviceName = 'HathorPostgres'
    $service = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
    if (-not $service) {
        Write-Log 'Registering HathorPostgres service'
        Invoke-External $pgCtl @(
            'register',
            '-N', $serviceName,
            '-D', $dataDir,
            '-S', 'auto',
            '-U', 'NT AUTHORITY\NetworkService'
        ) 'PostgreSQL service registration failed'
        & sc.exe description $serviceName 'Hathor local PostgreSQL' | Out-Null
        & sc.exe failure $serviceName reset= 86400 actions= restart/5000/restart/10000/restart/30000 | Out-Null
    }

    $service = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
    if ($service.Status -ne 'Running') {
        try {
            $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $Port)
            $listener.Start()
            $listener.Stop()
        } catch {
            Fail "Port $Port is not available for the local PostgreSQL database."
        }
        Write-Log 'Starting HathorPostgres service'
        Start-Service -Name $serviceName
        Wait-ForService -Name $serviceName -Status 'Running' -TimeoutSeconds 60
    }

    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        $previousErrorAction = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $pgIsReady -h 127.0.0.1 -p $Port -U postgres 2>&1 | Out-Null
            $readyCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previousErrorAction
        }
        if ($readyCode -eq 0) { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) { Fail "PostgreSQL did not accept connections on port $Port." }

    $appPassword = $ExistingPassword
    if ([string]::IsNullOrWhiteSpace($appPassword)) { $appPassword = New-RandomSecret 40 }
    $escapedPassword = Quote-SqlLiteral $appPassword
    $adminArgs = @('-h', '127.0.0.1', '-p', "$Port", '-U', 'postgres', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1')

    $roleExists = Invoke-Psql $psql ($adminArgs + @('-tAc', "SELECT 1 FROM pg_roles WHERE rolname = '$DatabaseUser'")) $superPassword 'Could not query PostgreSQL roles'
    if ($roleExists.Trim() -eq '1') {
        Invoke-Psql $psql ($adminArgs + @('-c', "ALTER ROLE `"$DatabaseUser`" WITH LOGIN PASSWORD '$escapedPassword'")) $superPassword 'Could not update the Hathor database role'
    } else {
        Invoke-Psql $psql ($adminArgs + @('-c', "CREATE ROLE `"$DatabaseUser`" LOGIN PASSWORD '$escapedPassword'")) $superPassword 'Could not create the Hathor database role'
    }

    $dbExists = Invoke-Psql $psql ($adminArgs + @('-tAc', "SELECT 1 FROM pg_database WHERE datname = '$DatabaseName'")) $superPassword 'Could not query PostgreSQL databases'
    if ($dbExists.Trim() -ne '1') {
        Invoke-Psql $psql ($adminArgs + @('-c', "CREATE DATABASE `"$DatabaseName`" OWNER `"$DatabaseUser`"")) $superPassword 'Could not create the Hathor database'
    }
    $dbArgs = @('-h', '127.0.0.1', '-p', "$Port", '-U', 'postgres', '-d', $DatabaseName, '-v', 'ON_ERROR_STOP=1')
    Invoke-Psql $psql ($dbArgs + @('-c', 'CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS fuzzystrmatch;')) $superPassword 'Could not create PostgreSQL extensions'

    return [pscustomobject]@{
        Password = $appPassword
        Host = '127.0.0.1'
        Port = $Port
        Database = $DatabaseName
        User = $DatabaseUser
    }
}

function Install-MediaTools {
    param([string]$AppDir, [string]$DataRoot)
    $manifestPath = Join-Path $AppDir 'installer\tools.json'
    if (-not (Test-Path $manifestPath)) {
        Write-Log "WARNING: tools manifest not found at $manifestPath"
        return
    }
    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    $toolsDir = Join-Path $DataRoot 'tools'
    New-Item -ItemType Directory -Path $toolsDir -Force | Out-Null

    $ffmpeg = Join-Path $toolsDir 'ffmpeg.exe'
    $ffprobe = Join-Path $toolsDir 'ffprobe.exe'
    $ytdlp = Join-Path $toolsDir 'yt-dlp.exe'
    if ((Test-Path $ffmpeg) -and (Test-Path $ffprobe) -and (Test-Path $ytdlp)) {
        Write-Log 'Media tools already installed'
        return
    }

    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $tempDir = Join-Path $env:TEMP ('hathor-tools-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
    try {
        if (-not (Test-Path $ffmpeg) -or -not (Test-Path $ffprobe)) {
            $zip = Join-Path $tempDir 'ffmpeg.zip'
            Write-Log 'Downloading FFmpeg'
            Download-File -Url $manifest.ffmpeg.url -OutFile $zip -Sha256 $manifest.ffmpeg.sha256
            $extract = Join-Path $tempDir 'ffmpeg'
            Expand-Archive -LiteralPath $zip -DestinationPath $extract -Force
            $sourceFfmpeg = Get-ChildItem -LiteralPath $extract -Recurse -Filter 'ffmpeg.exe' | Select-Object -First 1
            $sourceFfprobe = Get-ChildItem -LiteralPath $extract -Recurse -Filter 'ffprobe.exe' | Select-Object -First 1
            if (-not $sourceFfmpeg -or -not $sourceFfprobe) { Fail 'FFmpeg archive did not contain ffmpeg.exe and ffprobe.exe.' }
            Copy-Item -LiteralPath $sourceFfmpeg.FullName -Destination $ffmpeg -Force
            Copy-Item -LiteralPath $sourceFfprobe.FullName -Destination $ffprobe -Force
        }
        if (-not (Test-Path $ytdlp)) {
            Write-Log 'Downloading yt-dlp'
            Download-File -Url $manifest.ytDlp.url -OutFile $ytdlp -Sha256 $manifest.ytDlp.sha256
        }
    } catch {
        Write-Log "WARNING: media tool setup failed: $($_.Exception.Message)"
    } finally {
        Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Download-File {
    param([string]$Url, [string]$OutFile, [string]$Sha256)
    $lastError = $null
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $OutFile -TimeoutSec 600
            $lastError = $null
            break
        } catch {
            $lastError = $_.Exception.Message
            if ($attempt -lt 3) { Start-Sleep -Seconds 2 }
        }
    }
    if ($lastError) { throw "Download failed for ${Url}: $lastError" }
    $actual = (Get-FileHash -LiteralPath $OutFile -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Sha256.ToLowerInvariant()) {
        Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue
        throw "Checksum mismatch for $Url."
    }
}

function Set-HathorEnvironment {
    param(
        [string]$AppDir,
        [string]$DataRoot,
        [int]$Port,
        [string]$DatabaseHost,
        [int]$DatabasePort,
        [string]$DatabaseName,
        [string]$DatabaseUser,
        [string]$DatabasePassword,
        [string]$SongsPath,
        [string]$PodcastsPath,
        [string]$Version,
        [string]$AssistantBaseUrl,
        [string]$AssistantToken
    )
    $connection = "Host=$DatabaseHost;Port=$DatabasePort;Database=$DatabaseName;Username=$DatabaseUser"
    $jwt = Get-MachineEnvironment 'JWT_KEY'
    if ([string]::IsNullOrWhiteSpace($jwt)) { $jwt = New-RandomSecret 64 }
    $storageRoot = Join-Path $DataRoot 'data'
    $logDirectory = Join-Path $DataRoot 'logs'
    New-Item -ItemType Directory -Path $storageRoot -Force | Out-Null
    New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $DataRoot 'apk') -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $DataRoot 'desktop') -Force | Out-Null
    New-Item -ItemType Directory -Path $SongsPath -Force | Out-Null
    New-Item -ItemType Directory -Path $PodcastsPath -Force | Out-Null

    Set-MachineEnvironment 'ASPNETCORE_ENVIRONMENT' 'Production'
    Set-MachineEnvironment 'JWT_KEY' $jwt
    Set-MachineEnvironment 'HATHOR_DB_PASSWORD' $DatabasePassword
    Set-MachineEnvironment 'HATHOR_LOGS_DB_PASSWORD' $DatabasePassword
    Set-MachineEnvironment 'Database__ConnectionString' $connection
    Set-MachineEnvironment 'Database__StorageRoot' $storageRoot
    Set-MachineEnvironment 'Library__SongsPath' $SongsPath
    Set-MachineEnvironment 'Library__PodcastsPath' $PodcastsPath
    Set-MachineEnvironment 'MobileApp__ApkDirectory' (Join-Path $DataRoot 'apk')
    Set-MachineEnvironment 'DesktopApp__PackageDirectory' (Join-Path $DataRoot 'desktop')
    Set-MachineEnvironment 'Logging__ConnectionString' $connection
    Set-MachineEnvironment 'Hathor__LogDirectory' $logDirectory
    Set-MachineEnvironment 'ApiInfo__Version' $Version
    if (-not [string]::IsNullOrWhiteSpace($AssistantBaseUrl)) {
        Set-MachineEnvironment 'AiDj__AssistantBaseUrl' $AssistantBaseUrl
    }
    if (-not [string]::IsNullOrWhiteSpace($AssistantToken)) {
        Set-MachineEnvironment 'AiDj__Token' $AssistantToken
    }
    $script:AppLogDirectory = $logDirectory
}

function Register-HathorService {
    param([string]$AppDir, [int]$Port, [string]$ServiceName)
    $exe = Join-Path $AppDir 'Hathor.Api.exe'
    if (-not (Test-Path $exe)) { Fail "Hathor.Api.exe not found at $exe." }
    $binPath = "`"$exe`" --urls http://0.0.0.0:$Port"
    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($service) {
        Stop-ServiceIfRunning -Name $ServiceName
        & sc.exe config $ServiceName binPath= $binPath start= auto | Out-Null
    } else {
        & sc.exe create $ServiceName binPath= $binPath start= auto DisplayName= 'Hathor Music' | Out-Null
        if ($LASTEXITCODE -ne 0) { Fail "Could not create the '$ServiceName' service." }
    }
    & sc.exe description $ServiceName 'Hathor music web service' | Out-Null
    & sc.exe failure $ServiceName reset= 86400 actions= restart/5000/restart/10000/restart/30000 | Out-Null
    Start-Service -Name $ServiceName
    Wait-ForService -Name $ServiceName -Status 'Running' -TimeoutSeconds 60
}

function Set-FirewallRule {
    param([int]$Port, [bool]$AllowLan)
    $ruleName = 'Hathor'
    $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if ($AllowLan) {
        if (-not $existing) {
            New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Any | Out-Null
        } else {
            Set-NetFirewallRule -DisplayName $ruleName -Protocol TCP -LocalPort $Port -Action Allow -Profile Any
        }
    } elseif ($existing) {
        Remove-NetFirewallRule -DisplayName $ruleName
    }
}

function Write-State {
    param(
        [string]$AppDir,
        [string]$DataRoot,
        [int]$Port,
        [string]$ServiceName,
        [string]$DatabaseMode,
        [string]$DatabaseHost,
        [int]$DatabasePort,
        [string]$DatabaseName,
        [string]$DatabaseUser,
        [string]$SongsPath,
        [string]$PodcastsPath,
        [string]$Version
    )
    $state = [ordered]@{
        AppDir = $AppDir
        DataRoot = $DataRoot
        Port = $Port
        ServiceName = $ServiceName
        DatabaseMode = $DatabaseMode
        DatabaseHost = $DatabaseHost
        DatabasePort = $DatabasePort
        DatabaseName = $DatabaseName
        DatabaseUser = $DatabaseUser
        SongsPath = $SongsPath
        PodcastsPath = $PodcastsPath
        Version = $Version
    }
    $json = $state | ConvertTo-Json -Depth 4
    [IO.File]::WriteAllText((Join-Path $DataRoot 'installer.json'), $json, (New-Object Text.UTF8Encoding($false)))
    $key = 'HKLM:\Software\Hathor\Web'
    New-Item -Path $key -Force | Out-Null
    foreach ($name in $state.Keys) { Set-ItemProperty -Path $key -Name $name -Value $state[$name] }
}

function Get-State {
    $path = Join-Path $script:DataRoot 'installer.json'
    if (Test-Path $path) {
        return Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
    }
    return $null
}

function Install-HathorWeb {
    $appDir = $script:AppDir
    $dataRoot = Assert-SafeDirectory $script:DataRoot 'Data folder'
    $port = $script:Port
    $serviceName = $script:ServiceName
    $songsPath = Assert-SafeDirectory $script:SongsPath 'Songs folder'
    $podcastsPath = Assert-SafeDirectory $script:PodcastsPath 'Podcasts folder'
    $databaseMode = $script:DatabaseMode
    $databaseHost = $script:DatabaseHost
    $databasePort = $script:DatabasePort
    $databaseName = $script:DatabaseName
    $databaseUser = $script:DatabaseUser
    $databasePassword = $script:DatabasePassword
    $version = $script:Version

    if (-not (Test-Path (Join-Path $appDir 'Hathor.Api.exe'))) {
        Fail "Hathor.Api.exe was not found in $appDir."
    }
    New-Item -ItemType Directory -Path $dataRoot -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $dataRoot 'logs') -Force | Out-Null
    Set-RestrictedAcl -Path (Join-Path $dataRoot 'logs')

    $state = Get-State
    if ($databaseMode -eq 'Auto') {
        if ($state -and $state.DatabaseMode) { $databaseMode = [string]$state.DatabaseMode }
        elseif (Test-Path (Join-Path $dataRoot 'postgres\data\PG_VERSION')) { $databaseMode = 'Local' }
        elseif ((Get-Service -Name 'HathorPostgres' -ErrorAction SilentlyContinue)) { $databaseMode = 'Local' }
        elseif (Get-MachineEnvironment 'Database__ConnectionString') { $databaseMode = 'External' }
        else { $databaseMode = 'Local' }
    }
    if ($databaseMode -eq 'Local') {
        $databaseHost = '127.0.0.1'
        $databasePort = $script:LocalDatabasePort
        $databaseName = $script:DatabaseName
        $databaseUser = $script:DatabaseUser
        $existingPassword = Get-MachineEnvironment 'HATHOR_DB_PASSWORD'
        $database = Initialize-LocalPostgres -AppDir $appDir -DataRoot $dataRoot -Port $databasePort -DatabaseName $databaseName -DatabaseUser $databaseUser -ExistingPassword $existingPassword
        $databasePassword = $database.Password
    } else {
        if ([string]::IsNullOrWhiteSpace($databasePassword)) {
            $databasePassword = Get-MachineEnvironment 'HATHOR_DB_PASSWORD'
        }
        if ([string]::IsNullOrWhiteSpace($databasePassword)) {
            Fail 'An external PostgreSQL password is required.'
        }
        if (-not (Test-TcpPort -HostName $databaseHost -Port $databasePort)) {
            Fail "Could not reach PostgreSQL at ${databaseHost}:$databasePort."
        }
    }

    Write-Log "Database mode: $databaseMode"
    Set-HathorEnvironment -AppDir $appDir -DataRoot $dataRoot -Port $port -DatabaseHost $databaseHost -DatabasePort $databasePort -DatabaseName $databaseName -DatabaseUser $databaseUser -DatabasePassword $databasePassword -SongsPath $songsPath -PodcastsPath $podcastsPath -Version $version -AssistantBaseUrl $script:AssistantBaseUrl -AssistantToken $script:AssistantToken
    Register-HathorService -AppDir $appDir -Port $port -ServiceName $serviceName
    Set-FirewallRule -Port $port -AllowLan $script:AllowLan
    Wait-ForHealth -Port $port -ServiceName $serviceName
    if (-not $script:SkipTools) { Install-MediaTools -AppDir $appDir -DataRoot $dataRoot }
    Write-State -AppDir $appDir -DataRoot $dataRoot -Port $port -ServiceName $serviceName -DatabaseMode $databaseMode -DatabaseHost $databaseHost -DatabasePort $databasePort -DatabaseName $databaseName -DatabaseUser $databaseUser -SongsPath $songsPath -PodcastsPath $podcastsPath -Version $version
    Write-Log 'Hathor Web installation completed.'
}

function Uninstall-HathorWeb {
    $appDir = $script:AppDir
    $dataRoot = Assert-SafeDirectory $script:DataRoot 'Data folder'
    $serviceName = $script:ServiceName
    $state = Get-State
    $databaseMode = $script:DatabaseMode
    if ($databaseMode -eq 'Auto' -and $state -and $state.DatabaseMode) { $databaseMode = [string]$state.DatabaseMode }

    Remove-ServiceIfExists -Name $serviceName
    $rule = Get-NetFirewallRule -DisplayName 'Hathor' -ErrorAction SilentlyContinue
    if ($rule) { Remove-NetFirewallRule -DisplayName 'Hathor' }
    $envNames = @(
        'ASPNETCORE_ENVIRONMENT', 'JWT_KEY', 'HATHOR_DB_PASSWORD', 'HATHOR_LOGS_DB_PASSWORD',
        'Database__ConnectionString', 'Database__StorageRoot', 'Library__SongsPath', 'Library__PodcastsPath',
        'MobileApp__ApkDirectory', 'DesktopApp__PackageDirectory', 'Logging__ConnectionString',
        'Hathor__LogDirectory', 'ApiInfo__Version', 'AiDj__AssistantBaseUrl', 'AiDj__Token'
    )
    foreach ($name in $envNames) { Remove-MachineEnvironment $name }

    if ($databaseMode -eq 'Local') {
        Remove-ServiceIfExists -Name 'HathorPostgres'
    }
    $dataRootPrefix = $dataRoot.TrimEnd('\') + '\'
    $mediaInsideDataRoot = $false
    foreach ($mediaPath in @($script:SongsPath, $script:PodcastsPath)) {
        if ([string]::IsNullOrWhiteSpace($mediaPath)) { continue }
        $mediaFull = [IO.Path]::GetFullPath($mediaPath).TrimEnd('\') + '\'
        if ($mediaFull.StartsWith($dataRootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            $mediaInsideDataRoot = $true
        }
    }
    $removeAllData = $script:RemoveDatabase -and $script:RemoveTools -and -not $mediaInsideDataRoot
    if ($removeAllData) {
        if (Test-Path $dataRoot) { Remove-Item -LiteralPath $dataRoot -Recurse -Force }
    } else {
        if ($databaseMode -eq 'Local' -and $script:RemoveDatabase) {
            $pgRoot = Join-Path $dataRoot 'postgres'
            if (Test-Path $pgRoot) { Remove-Item -LiteralPath $pgRoot -Recurse -Force }
        }
        foreach ($path in @((Join-Path $dataRoot 'logs'), (Join-Path $dataRoot 'data'), (Join-Path $dataRoot 'apk'), (Join-Path $dataRoot 'desktop'))) {
            if (Test-Path $path) { Remove-Item -LiteralPath $path -Recurse -Force -ErrorAction SilentlyContinue }
        }
        $stateFile = Join-Path $dataRoot 'installer.json'
        if (Test-Path $stateFile) { Remove-Item -LiteralPath $stateFile -Force }
        if ($script:RemoveTools) {
            $tools = Join-Path $dataRoot 'tools'
            if (Test-Path $tools) { Remove-Item -LiteralPath $tools -Recurse -Force }
        }
        if ((Test-Path $dataRoot) -and -not (Get-ChildItem -LiteralPath $dataRoot -Force -ErrorAction SilentlyContinue)) {
            Remove-Item -LiteralPath $dataRoot -Force
        }
    }
    if ($script:RemoveMedia) {
        foreach ($path in @($script:SongsPath, $script:PodcastsPath)) {
            if ([string]::IsNullOrWhiteSpace($path)) { continue }
            $safePath = Assert-SafeDirectory $path 'Media folder'
            if (Test-Path $safePath) {
                Remove-Item -LiteralPath $safePath -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
    Remove-Item -Path 'HKLM:\Software\Hathor\Web' -Recurse -Force -ErrorAction SilentlyContinue
    Write-Log 'Hathor Web uninstall cleanup completed.'
}

function Test-DatabaseConnection {
    $databaseMode = $script:DatabaseMode
    if ($databaseMode -eq 'Auto') { $databaseMode = 'External' }
    if ($databaseMode -eq 'Local') { Write-Log 'Local database selected; no external test needed.'; return }
    if ([string]::IsNullOrWhiteSpace($script:DatabaseHost)) { Fail 'Database host is required.' }
    if (-not (Test-TcpPort -HostName $script:DatabaseHost -Port $script:DatabasePort)) {
        Fail "Could not reach PostgreSQL at $($script:DatabaseHost):$($script:DatabasePort)."
    }
    Write-Log 'PostgreSQL endpoint is reachable.'
}

if ($ConfigFile) { $script:Config = Read-KeyValueFile -Path $ConfigFile }
$script:AppDir = if ($AppDir) { $AppDir } elseif (Get-Setting 'appDir' '') { Get-Setting 'appDir' '' } else { Split-Path -Parent $PSScriptRoot }
$script:DataRoot = Get-Setting 'dataRoot' (Join-Path $env:ProgramData 'Hathor')
$script:Port = [int](Get-Setting 'port' '5051')
$script:LocalDatabasePort = [int](Get-Setting 'databasePort' '5433')
$script:ServiceName = Get-Setting 'serviceName' 'Hathor'
$script:SongsPath = Get-Setting 'songsPath' (Join-Path $env:APPDATA 'musicPlayer')
$script:PodcastsPath = Get-Setting 'podcastsPath' (Join-Path $env:APPDATA 'musicPlayerPodcasts')
$script:DatabaseMode = Get-Setting 'databaseMode' 'Auto'
$script:DatabaseHost = Get-Setting 'databaseHost' '127.0.0.1'
$script:DatabasePort = [int](Get-Setting 'databasePort' '5433')
$script:DatabaseName = Get-Setting 'databaseName' 'hathor'
$script:DatabaseUser = Get-Setting 'databaseUser' 'hathor'
$script:DatabasePassword = Get-Setting 'databasePassword' ''
$script:Version = if ($Version) { $Version } else { Get-Setting 'version' '0.0.0' }
$script:AllowLan = Get-BoolSetting 'allowLan' $false
$script:SkipTools = Get-BoolSetting 'skipTools' $false
$script:AssistantBaseUrl = Get-Setting 'assistantBaseUrl' ''
$script:AssistantToken = Get-Setting 'assistantToken' ''
$script:RemoveDatabase = Get-BoolSetting 'removeDatabase' $false
$script:RemoveTools = Get-BoolSetting 'removeTools' $false
$script:RemoveMedia = Get-BoolSetting 'removeMedia' $false
$script:AppLogDirectory = Join-Path $script:DataRoot 'logs'

try {
    switch ($Action) {
        'Install' { Install-HathorWeb }
        'Uninstall' { Uninstall-HathorWeb }
        'Stop' { Stop-ServiceIfRunning -Name $script:ServiceName }
        'TestDatabase' { Test-DatabaseConnection }
    }
} catch {
    Write-Log $_.Exception.Message
    exit 1
}
