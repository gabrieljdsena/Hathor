# Hathor Web install, upgrade and uninstall

This guide covers the release installers. For developer/server deployment
scripts, see [DEPLOY.md](DEPLOY.md). For the installer design and release
pipeline, see [INSTALLER_PLAN.md](INSTALLER_PLAN.md).

## What gets installed

Hathor Web is a self-hosted ASP.NET Core service plus a React web client. The
installer sets up:

- the Hathor service (Windows service or Linux systemd unit)
- a PostgreSQL database (local by default, or an existing server)
- the web client served from the same origin
- FFmpeg and yt-dlp for downloads (unless skipped)
- the data, log, tools, APK and desktop-update folders

Open the web app at `http://localhost:5051` (or the port you chose) and create
the first account.

## Requirements

### Windows

- Windows 10 or 11, x64
- Administrator access
- A free HTTP port (default `5051`)
- Internet access during installation for FFmpeg and yt-dlp
- About 1 GB free disk space for the app, bundled PostgreSQL and tools

The Windows installer is self-contained: no separate .NET install is required.
It also installs the Microsoft Visual C++ runtime if PostgreSQL needs it.

### Linux

- x64 Linux with systemd
- root access (`sudo`)
- Debian/Ubuntu are the primary target; Fedora and Arch package managers are
  also detected
- Internet access during installation for packages, FFmpeg and yt-dlp
- PostgreSQL is installed automatically for local database mode, or use
  `--external-db`

## Windows

### Install

1. Download `hathor-web-<version>-win-x64-setup.exe` from the latest
   `web-v*` GitHub release.
2. Run the installer. If it is unsigned, Windows SmartScreen may ask you to
   confirm the publisher.
3. Choose the HTTP port, data folder, songs folder and podcasts folder.
4. Choose the database:
   - **Local PostgreSQL (recommended):** the installer bundles PostgreSQL 16
     and runs it on port `5433`.
   - **Existing PostgreSQL:** enter host, port, database, user and password.
     The installer checks that the server is reachable.
5. Optionally enter the AI DJ assistant URL and token.
6. Leave **Download FFmpeg and yt-dlp now** checked.
7. Finish setup and open `http://localhost:5051`.

### Data locations

| Item | Default |
| --- | --- |
| Application | `C:\Program Files\Hathor Web` |
| Data root | `C:\ProgramData\Hathor` |
| Local PostgreSQL cluster | `C:\ProgramData\Hathor\postgres` |
| Logs | `C:\ProgramData\Hathor\logs` |
| Media tools | `C:\ProgramData\Hathor\tools` |
| Songs | `%APPDATA%\musicPlayer` |
| Podcasts | `%APPDATA%\musicPlayerPodcasts` |
| APK / desktop update drops | `C:\ProgramData\Hathor\apk`, `C:\ProgramData\Hathor\desktop` |

The service is named `Hathor`. Useful commands (elevated PowerShell):

```powershell
Get-Service Hathor
Restart-Service Hathor
Invoke-WebRequest http://localhost:5051/api/health/ready
```

### Silent install

The installer supports Inno Setup silent parameters:

```powershell
hathor-web-<version>-win-x64-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART `
  /DIR="C:\Program Files\Hathor Web" `
  /PORT=5051 `
  /DATAROOT="C:\ProgramData\Hathor" `
  /SONGS="C:\Users\you\Music\Hathor" `
  /PODCASTS="C:\Users\you\Music\Hathor Podcasts" `
  /DBMODE=Local `
  /DBPORT=5433 `
  /SERVICE=Hathor `
  /ALLOWLAN=1 `
  /SKIPTOOLS=0
```

For an existing server, use `/DBMODE=External /DBHOST=... /DBPORT=... /DBNAME=...
/DBUSER=... /DBPASSWORD=...`.

### Upgrade

Run the newer installer. It stops the Hathor service and local PostgreSQL
service, replaces the application files, keeps `C:\ProgramData\Hathor` and your
media folders, then starts the services again. The database is migrated
automatically on startup.

If you previously used `scripts/install-service.ps1` with an external
PostgreSQL database, choose **Existing PostgreSQL** and enter the same
connection details.

### Uninstall

Use **Apps & features** or the installer's uninstaller. The uninstaller:

- stops and removes the Hathor service and local PostgreSQL service
- removes machine environment variables, firewall rule and installer state
- removes logs, tools, caches, AI DJ clips and the local database by default
- asks before removing downloaded FFmpeg/yt-dlp
- never removes your songs or podcasts unless you explicitly select that option
- never touches an external PostgreSQL server

Silent uninstall uses the complete-removal defaults (database and tools removed,
media preserved):

```powershell
"C:\Program Files\Hathor Web\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
```

## Linux

### Install

Download the tarball from the latest `web-v*` release:

```bash
tar -xzf hathor-web-<version>-linux-x64.tar.gz
cd hathor-web-<version>-linux-x64
sudo ./install-web.sh
```

Or use the standalone installer:

```bash
curl -fsSL https://github.com/gabrieljdsena/Hathor/releases/download/web-v<version>/install-web.sh | sudo bash
```

Defaults:

| Item | Default |
| --- | --- |
| Application | `/opt/hathor` |
| Data | `/var/lib/hathor` |
| Configuration | `/etc/hathor/hathor.env` |
| Service | `hathor.service` |
| HTTP port | `5051` |
| Local PostgreSQL | system PostgreSQL on `5432` |
| Songs | `/var/lib/hathor/library/songs` |
| Podcasts | `/var/lib/hathor/library/podcasts` |

Common options:

```bash
sudo ./install-web.sh --no-lan
sudo ./install-web.sh --port 5051 --songs-dir /srv/music --podcasts-dir /srv/podcasts
sudo ./install-web.sh --external-db --db-host 127.0.0.1 --db-port 5432 \
  --db-name hathor --db-user hathor --db-password '...'
sudo ./install-web.sh --skip-tools
```

Use `--no-service` only for containers or advanced manual setups; it installs
the app and database without creating the systemd unit.

Useful commands:

```bash
sudo systemctl status hathor
sudo systemctl restart hathor
sudo journalctl -u hathor -f
curl http://127.0.0.1:5051/api/health/ready
```

The installer opens the HTTP port with `ufw` or `firewalld` when LAN access is
enabled. If neither is active, open TCP `5051` manually if needed.

### Upgrade

```bash
sudo /opt/hathor/install-web.sh --update
```

Or download a newer tarball and run `sudo ./install-web.sh`. The application
files are replaced; `/var/lib/hathor`, `/etc/hathor/hathor.env` secrets and your
media folders are preserved. Database migrations run on startup.

### Uninstall

```bash
sudo /opt/hathor/install-web.sh --uninstall
```

By default this removes the service, application, configuration, logs, tools
and local Hathor database/role. It preserves user media. Options:

```bash
sudo /opt/hathor/install-web.sh --uninstall --keep-db
sudo /opt/hathor/install-web.sh --uninstall --keep-tools
sudo /opt/hathor/install-web.sh --uninstall --remove-media
sudo /opt/hathor/install-web.sh --uninstall --remove-postgres-package
```

`--remove-postgres-package` is explicit because removing system PostgreSQL can
affect other databases on the machine.

## Existing PostgreSQL

For an external server, create the role and database first:

```sql
CREATE ROLE hathor LOGIN PASSWORD 'replace-me';
CREATE DATABASE hathor OWNER hathor;
\c hathor
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS fuzzystrmatch;
```

Then choose **Existing PostgreSQL** in the Windows installer, or pass
`--external-db` on Linux. Hathor can also create the database at startup when
the supplied user has permission, but pre-creating it is recommended.

## Optional AI DJ

The AI DJ needs a separately deployed `ai-waifu-assistant` service. Enter its
URL and shared token during installation, or set `AiDj__AssistantBaseUrl` and
`AiDj__Token` for the service. For a self-signed HTTPS assistant, configure
`AiDj__AllowInsecureTls=true` or `AiDj__AssistantCaCertificatePath`.

## Media tools and Node.js

FFmpeg and yt-dlp are downloaded into the tools folder. If the download fails,
open **Settings > System** in Hathor and download them there.

Node.js 22+ is only required for the optional YouTube bot-check proof-of-origin
provider. Install it machine-wide on Windows (the service runs as LocalSystem)
or on the Linux host, then enable the provider in Settings.

## Security and remote access

- Hathor Web is HTTP-only by default for LAN use.
- Do not expose port `5051` directly to the internet. Use a VPN, a reverse proxy
  with HTTPS, or another trusted access layer.
- The installer generates the JWT key and database passwords. They live in
  machine environment variables on Windows and in a root-only
  `/etc/hathor/hathor.env` on Linux.
- Keep `SHA256SUMS.txt` from the release and verify downloads. The Windows
  installer is unsigned unless a code-signing certificate was configured for
  the release.

## Backup

Back up your media folders and the Hathor database before major upgrades.

Windows local database:

```powershell
$env:PGPASSWORD = [Environment]::GetEnvironmentVariable('HATHOR_DB_PASSWORD', 'Machine')
& "C:\Program Files\Hathor Web\postgres\bin\pg_dump.exe" `
  -h 127.0.0.1 -p 5433 -U hathor -d hathor -Fc -f hathor.dump
Remove-Item Env:PGPASSWORD
```

Linux local database:

```bash
sudo -u postgres pg_dump -Fc hathor > hathor.dump
```

The application data root, logs, tools and local PostgreSQL cluster live under
`C:\ProgramData\Hathor` on Windows. On Linux, application data lives under
`/var/lib/hathor` and the system PostgreSQL cluster is managed by the distro.

## Troubleshooting

- **Service does not start:** check `C:\ProgramData\Hathor\logs` or
  `journalctl -u hathor`. Verify the database is reachable and the password is
  correct.
- **Health check:** `GET /api/health/ready` returns `200` only when the database
  and storage are reachable.
- **Port already in use:** choose another HTTP port. For Windows local
  PostgreSQL, port `5433` must also be free; otherwise use an external server.
- **Downloads fail:** confirm FFmpeg and yt-dlp exist in the tools folder, or
  download them from Settings. For YouTube bot checks, install Node.js and
  enable the provider.
- **SmartScreen:** the installer is unsigned unless the release was signed.
  Verify the SHA-256 from `SHA256SUMS.txt` before running it.
- **AI DJ cannot connect:** confirm the assistant is running, the URL/token are
  correct, and TLS settings match the assistant certificate.

## Release notes

Each `web-v*` release includes the Windows installer, Linux tarball, standalone
Linux installer, third-party notices and `SHA256SUMS.txt`. Release notes are
generated from merged pull requests; maintainers can use
[RELEASE_NOTES_TEMPLATE.md](RELEASE_NOTES_TEMPLATE.md) for a structured summary.
