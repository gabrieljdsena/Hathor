# Hathor web installer plan

## Decisions

- Windows: per-machine Inno Setup `.exe`, self-contained `win-x64` publish, Windows service `Hathor`.
- Linux: self-contained `linux-x64` tarball plus `install-web.sh`, systemd service, Debian/Ubuntu first.
- Database: local PostgreSQL by default; advanced mode uses an existing PostgreSQL server.
- Media tools: the installer downloads pinned FFmpeg and yt-dlp during setup. If that fails, the app can download them later from Settings.
- Runtime dependency: the Windows installer bundles the pinned Microsoft Visual C++ Redistributable required by the PostgreSQL server.
- Releases: `web-v<versionName>` tags, built by `.github/workflows/release-web.yml`.
- Version source: `apps/web/version.json`.

## Installer behavior

### Windows

1. Install location, port (default `5051`), data/library folders.
2. Local PostgreSQL 16 on port `5433`, or external PostgreSQL with a connection test.
3. Optional AI DJ assistant URL/token.
4. Download FFmpeg and yt-dlp into the app tools directory.
5. Install files under `C:\Program Files\Hathor Web`.
6. Store data under `C:\ProgramData\Hathor`.
7. Generate `JWT_KEY` and database passwords.
8. Register and start the `Hathor` service with automatic startup and recovery.
9. Set machine environment variables for database, storage, library, logs and version.
10. Add a firewall rule only when LAN access is enabled.
11. Wait for `/api/health/ready`, then open `http://localhost:5051`.

Silent install parameters must be supported for CI and advanced users.

### Linux

`install-web.sh` supports `--local-db`, `--external-db`, `--port`,
`--data-dir`, `--songs-dir`, `--podcasts-dir`, `--no-lan`, `--skip-tools`,
`--no-service`, `--yes`, `--update`, `--uninstall`, `--keep-db`,
`--keep-tools`, `--remove-media`, and `--remove-postgres-package`.

It creates a `hathor` system user, installs under `/opt/hathor`, stores data
under `/var/lib/hathor`, keeps configuration in `/etc/hathor/hathor.env`
(mode `0600`), configures PostgreSQL, downloads the media tools, and runs a
systemd unit.

## Uninstall

Uninstall must be a complete removal of everything Hathor owns, with
dependency removal exposed as explicit options:

- Always remove: application files, the Windows service or systemd unit,
  firewall rules, machine environment variables, installer registry/config
  entries, logs, caches, AI DJ clips, and app-managed configuration.
- Remove the local PostgreSQL cluster and service by default. The uninstaller
  also offers an option to keep the database for a later reinstall.
- Offer checkboxes to remove downloaded FFmpeg and yt-dlp binaries, and to
  remove the local PostgreSQL installation/cluster.
- Never remove user media (songs, podcasts, library folders) unless the user
  explicitly selects that option.
- External PostgreSQL servers are never touched; only the Hathor database and
  role may be dropped when the user explicitly requests it.
- Linux uninstall mirrors the same policy: remove app-owned data by default,
  expose database/tool removal as options, preserve user media unless
  explicitly selected, and require `--remove-postgres-package` before touching
  the system PostgreSQL packages.

## Configuration

The installer sets the same service configuration used by
`apps/web/scripts/install-service.ps1`:

- `ASPNETCORE_ENVIRONMENT=Production`
- `JWT_KEY`
- `HATHOR_DB_PASSWORD`
- `HATHOR_LOGS_DB_PASSWORD`
- `Database__ConnectionString`
- `Database__StorageRoot`
- `Library__SongsPath`
- `Library__PodcastsPath`
- `MobileApp__ApkDirectory`
- `DesktopApp__PackageDirectory`
- `Logging__ConnectionString`
- `Hathor__LogDirectory`
- `ApiInfo__Version`

Secrets stay out of source control and out of installer logs.

## Packaging

- `apps/web/version.json`: release version source.
- `apps/web/scripts/package.ps1`: frontend build, `win-x64` self-contained
  publish, zip.
- `apps/web/scripts/package-linux.sh`: frontend build, `linux-x64`
  self-contained publish, tarball.
- `apps/web/installer/HathorWeb.iss`: Inno Setup script.
- `apps/web/installer/Install-HathorWeb.ps1`: Windows setup/uninstall helper.
- `apps/web/installer/linux/install-web.sh`: Linux setup/update/uninstall.
- `apps/web/installer/linux/hathor-web.service`: systemd unit.
- `apps/web/installer/tools.json`: pinned FFmpeg/yt-dlp URLs and SHA-256.
- `apps/web/installer/THIRD_PARTY_NOTICES.md`: dependency licenses.
- `apps/web/INSTALL.md`: end-user install, upgrade, backup and uninstall guide.
- `apps/web/RELEASE_NOTES_TEMPLATE.md`: structured release-notes template.

## Release pipeline

`.github/workflows/release-web.yml` follows the desktop/mobile guard pattern:

1. `guard`: main-only, accepts `web-v*` tags.
2. `version`: validates the tag against `apps/web/version.json`; skips an
   existing release.
3. `tests`: runs the existing web test workflow.
4. `windows`: builds and compiles the Inno Setup installer.
5. `linux`: builds the tarball and validates the shell installer.
6. `publish`: uploads the installer, tarball, standalone Linux installer and
   `SHA256SUMS.txt` to the GitHub release.

Windows code signing is optional until a certificate is available. Without it,
release notes must warn about SmartScreen.

## Phases

1. [x] Versioning, self-contained packaging scripts, and the log-directory fix.
2. [x] Windows installer, local PostgreSQL, service registration, tool downloads.
3. [x] Linux installer, systemd, PostgreSQL, tool downloads.
4. [x] Release workflow, smoke tests, checksums, optional signing.
5. [x] End-user install/upgrade/uninstall documentation and release notes.
