# Hathor web — Windows-service deploy

Same flow as myhomelab: build with a script, run as a Windows service.
The API self-hosts the React SPA (same origin, no vite/nginx needed).

End-user install, upgrade and uninstall: [INSTALL.md](INSTALL.md).

## First time (elevated PowerShell)

```powershell
cd C:\Users\gabriel\code\Hathor\apps\web
.\scripts\build.ps1
.\scripts\install-service.ps1        # registers service 'Hathor' on :5051
```

`install-service.ps1` pins machine env vars from your current session when
present: `JWT_KEY` and `HATHOR_DB_PASSWORD`. If either is missing it warns —
set them first (`$env:JWT_KEY=...`, `$env:HATHOR_DB_PASSWORD=...`) or the
service will fail to start / mint tokens. HTTP only (LAN use).

## Every deploy after that

```powershell
cd C:\Users\gabriel\code\Hathor\apps\web
.\scripts\build.ps1
Restart-Service Hathor
```

Open `http://localhost:5051` (API + UI same origin).

## Windows installer

Build the release installer with Inno Setup 6 installed:

```powershell
cd C:\Users\gabriel\code\Hathor\apps\web
.\scripts\package-installer.ps1
```

The installer is written to
`artifacts\web\hathor-web-<version>-win-x64-setup.exe`. It bundles a local
PostgreSQL 16 instance by default, can use an existing PostgreSQL server, and
downloads FFmpeg + yt-dlp during setup. The uninstaller removes the service,
environment variables, firewall rule, logs, tools and local database by
default; user media is removed only when explicitly selected.

Silent install parameters include `/PORT`, `/DATAROOT`, `/SONGS`, `/PODCASTS`,
`/DBMODE`, `/DBHOST`, `/DBPORT`, `/DBNAME`, `/DBUSER`, `/DBPASSWORD`,
`/SERVICE`, `/ALLOWLAN`, `/SKIPTOOLS` and `/DIR`.

## Linux installer

Download the `hathor-web-<version>-linux-x64.tar.gz` release asset, extract it,
and run the installer as root:

```bash
tar -xzf hathor-web-<version>-linux-x64.tar.gz
cd hathor-web-<version>-linux-x64
sudo ./install-web.sh
```

The default install uses local PostgreSQL, creates the `hathor` system user and
systemd service, stores data in `/var/lib/hathor`, and downloads FFmpeg +
yt-dlp into `/var/lib/hathor/tools`. Use `--external-db` for an existing
PostgreSQL server, `--no-lan` for localhost-only access, or `--skip-tools` to
skip media downloads.

```bash
sudo ./install-web.sh --update
sudo ./install-web.sh --uninstall
```

Uninstall removes the service, environment, app files, logs, tools and local
database by default. User media is removed only with `--remove-media`; use
`--keep-db` or `--keep-tools` to preserve dependencies.

## Web releases

Push a `web-v*` tag (or run the `Release web` workflow from `main`) after
updating `apps/web/version.json`. The workflow runs the web tests, builds the
Windows installer and Linux tarball, runs installer smoke tests, and publishes:

- `hathor-web-<version>-win-x64-setup.exe`
- `hathor-web-<version>-linux-x64.tar.gz`
- `install-web.sh`
- `THIRD_PARTY_NOTICES.md`
- `SHA256SUMS.txt`

Windows signing is optional and uses the `WINDOWS_CERT_BASE64` and
`WINDOWS_CERT_PASSWORD` repository secrets.

## Android APK updates (legacy server channel)

New clients (`0.4.26+`) read GitHub Releases directly. This LAN endpoint and
the SMB drop remain for older installs and as a manual fallback.

The API also serves the Android app's self-updater. The phone asks for the
latest release, downloads it, verifies its SHA-256 and hands it to Android's
installer. No Play Store involved.

- **Drop folder:** `C:\ProgramData\Hathor\apk` (pinned by
  `install-service.ps1` as the machine env var `MobileApp__ApkDirectory`,
  defaulting next to `-StorageRoot`). It lives outside `artifacts/publish/`,
  so `build.ps1` never deletes it.
- **Publish one file per release:** `hathor-<versionCode>-<versionName>.apk`
  (e.g. `hathor-6-0.4.3-hathor.apk`). The server picks the highest
  `versionCode`; older files may stay for rollback. Zero-byte and
  differently-named files are ignored, and a file that is still copying over
  SMB is skipped until its bytes are readable.
- **Endpoints** (both require a normal `hth_` API key or JWT — they are not
  anonymous):
  - `GET /api/v1/app/latest` → metadata
    `{ versionCode, versionName, fileName, sizeBytes, sha256, publishedAtUtc, downloadPath }`
    or `404` when the folder has no release.
  - `GET /api/v1/app/download/{fileName}` → the APK
    (`application/vnd.android.package-archive`, range requests enabled).
- **Share it with the build PC** (elevated PowerShell on the server):

  ```powershell
  cd C:\Users\gabriel\code\Hathor\apps\web
  .\scripts\share-apk.ps1 -Account 'WORKPC\gabriel'
  # prints \\SERVER\HathorAPK
  ```

  Only that account gets access: the APK embeds the build-time API token.
- **After changing the folder path:** re-run `install-service.ps1` (pins the
  env var) and `Restart-Service Hathor`. After code changes just run
  `build.ps1`, which restarts the service.

The mobile build/signing/publish side is documented in
[`apps/mobile/README.md`](../mobile/README.md#in-app-updates-sideload-channel).

## Windows desktop updates (legacy server channel)

New desktop clients (`1.0.3+`) read GitHub Releases directly. This LAN endpoint
and the SMB drop remain for older installs and as a manual fallback.

The desktop app uses the same authenticated server and API key as the rest of
the client, but packages a PyInstaller folder instead of an APK.

- **Drop folder:** `C:\ProgramData\Hathor\desktop` (pinned by
  `install-service.ps1` as `DesktopApp__PackageDirectory`). It lives outside
  `artifacts/publish/`, so `build.ps1` never deletes it.
- **Publish one file per release:**
  `hathor-desktop-<versionCode>-<versionName>.zip` (for example
  `hathor-desktop-1-1.0.0-hathor.zip`). The server picks the highest
  `versionCode`; older zips may stay for rollback.
- **Endpoints** (normal `hth_` key/JWT required):
  - `GET /api/v1/desktop/latest` → metadata
    `{ versionCode, versionName, fileName, sizeBytes, sha256, publishedAtUtc, downloadPath }`
    or `404` when no package is published.
  - `GET /api/v1/desktop/download/{fileName}` → the zip
    (`application/zip`, range requests enabled).
- **Share it with the build PC** (elevated PowerShell on the server):

  ```powershell
  cd C:\Users\gabriel\code\Hathor\apps\web
  .\scripts\share-desktop.ps1 -Account 'WORKPC\gabriel'
  # prints \\SERVER\HathorDesktop
  ```

Build/publish the package from `apps/desktop`:

```powershell
.\scripts\release.ps1 -Destination \\DELL-SERVER1\HathorDesktop
```

The client stages the zip under `%LOCALAPPDATA%\Hathor\updates`, verifies its
SHA-256, and swaps `Hathor.exe`/`_internal` only after the app exits. User data
(`music_player.db`, `.env`, logs, library folders) is preserved. After code
changes on the server just run `build.ps1`; after changing the drop folder,
re-run `install-service.ps1` and restart the service.

## Notes

- Logs are written beside `Database:StorageRoot` (for example
  `C:\ProgramData\Hathor\logs\hathor-*.log`) instead of the service working
  directory. Override with the `Hathor__LogDirectory` machine environment
  variable.
- `scripts/package.ps1` and `scripts/package-linux.sh` build self-contained
  release payloads under `apps/web/artifacts/web/`.

- YouTube bot-check protection: when downloads fail with "Sign in to
  confirm you're not a bot", open Settings → System → "YouTube bot-check
  protection" → Enable. One click downloads a proof-of-origin token
  provider (bgutil, pinned version via `YtDlp:PotProviderVersion`), builds
  it with Node.js, and starts it as a loopback-only child process of the
  API — no Google login, no manual cookies.txt. Requirements: Node.js 22+
  on the machine PATH (the service runs as LocalSystem, so install Node
  machine-wide) and outbound access to github.com (one-time download) plus
  youtube.com. The provider auto-resumes on service restarts; Disable stops
  it. Explicit `YtDlp:CookiesFile` / `YtDlp:CookiesFromBrowser` config still
  takes precedence when set. Upstream caveat: PO tokens make traffic look
  legitimate but don't guarantee every video passes — keep yt-dlp updated
  (Settings → yt-dlp → Update) when failures return.

- Lyrics romanization (fugashi + UniDic) is optional: `pip install fugashi
  unidic-lite` where the API runs (Windows service / dev machine) for
  full-quality kanji readings; without it the endpoint falls back to the
  built-in kana table. Docker images stay Python-free by design.

- The service runs as LocalSystem, whose `%APPDATA%` is the SYSTEM profile,
  not yours. The installer therefore pins `Library__SongsPath`,
  `Library__PodcastsPath` and `Database__StorageRoot` machine env vars to
  your real folders (same ones the desktop app uses). Override with
  `-SongsPath` / `-PodcastsPath` / `-StorageRoot` if your library lives
  elsewhere. Without these, All Songs comes back empty while the DB looks
  fine — the classic symptom this fixes.

- `artifacts/publish/` and the copied `src/Hathor.Api/wwwroot/` are
  gitignored build outputs — never committed.
- `appsettings.Secrets.json` is excluded from publish output by the csproj,
  so secrets can't leak via the publish folder. The service reads
  `HATHOR_DB_PASSWORD` / `JWT_KEY` from machine env (set by the installer).
- Dev (`dotnet run`, vite) and Docker (nginx frontend) are untouched: static
  hosting only activates when `wwwroot` exists.
