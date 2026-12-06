# Hathor

Hathor is a personal music system: local MP3 library, YouTube downloads,
metadata + lyrics enrichment, playlists, daily mixes, podcasts, and
multi-device sync. One repo, three apps, one shared sync contract.

> Repo history: this was `gabrieljdsena/Music_app` (Windows desktop app).
> It is now `gabrieljdsena/Hathor`, a monorepo holding desktop + web + mobile.
> Old `Music_app` URLs redirect automatically.

```text
apps/
  desktop/  Windows desktop player — Python + pywebview + pygame (the original app)
  web/      Self-hosted web app — ASP.NET Core 10 API + Worker + React/Vite frontend
  mobile/   Native Android app — Kotlin, on-device YouTube→MP3 + remote-DB sync
packages/
  contracts/  Sync contract shared by all three apps (schema, export/import, tombstones)
```

## The three apps

### 1. Desktop — `apps/desktop/`

The original, fully working app. Windows player with a Python backend and a
Tailwind/Alpine web UI rendered through pywebview (WebView2).

- Playback + reorderable queue, shuffle/repeat, 1–12s crossfade, SMTC media keys
- Library scan, metadata editing, Daily Mix (50 songs/day from history)
- Podcasts as a separate library, playlists with covers, history views
- YouTube search + 320kbps MP3 downloads (`yt-dlp` + FFmpeg), iTunes tags/artwork
- Synced + plain lyrics (lrclib, offline cache, romaji toggle)
- Optional manual push/pull sync with the Hathor server (delta + file bytes, tombstone deletions)

Stack: Python + pywebview + `pygame.mixer`, HTML/CSS/JS + Tailwind, `yt-dlp`,
`mutagen`, SQLite (`music_player.db`), PyInstaller (`dist/Hathor/`).

```powershell
cd apps/desktop
pip install -r requirements.txt
npm install
python main.py
# build: pyinstaller music_player.spec
```

Linux (one command, per-user install from the newest release):

```bash
curl -fsSL https://raw.githubusercontent.com/gabrieljdsena/Hathor/develop/apps/desktop/scripts/install-linux.sh | bash
~/.local/opt/hathor/install-linux.sh --update
```

Full docs: `apps/desktop/README.md` + `apps/desktop/docs/`.

### 2. Web — `apps/web/`

Self-hosted multi-user port of the desktop app. Same features and visual
system (zinc-950 + orange glass), rebuilt as a real client/server product:
any headless client (mobile app, CLI, Home Assistant) can drive playback
through the REST + SignalR API — the React UI is just one client.

Release installers: Windows setup and Linux tarball, with local or external
PostgreSQL. See [apps/web/INSTALL.md](apps/web/INSTALL.md).

- `src/Hathor.Api/` — REST (`/api/v1/...`), SignalR hubs, JWT + API keys (`hth_`), Swagger
- `src/Hathor.Domain/` + `src/Hathor.Application/` — DDD + CQRS (EF Core writes, Dapper reads)
- `src/Hathor.Infrastructure/` — EF + Dapper, yt-dlp/FFmpeg ingest, iTunes/lrclib clients
- `src/Hathor.Worker/` — Hangfire jobs (downloads, daily mix, sync-compat, maintenance)
- `frontend/hathor-web/` — React 18 + Vite + Tailwind + Zustand + React-Query + SignalR
- `tests/` — xUnit (Domain/Application/Api) + Vitest + Playwright visual parity vs desktop

```powershell
cd apps/web
docker compose up        # API + Worker + Postgres + web
# frontend dev:
cd frontend/hathor-web; npm install; npm run dev
```

Release/installer plan: `apps/web/INSTALLER_PLAN.md`.

### 3. Mobile — `apps/mobile/`

Native Kotlin Android client (Compose + Media3, app name Hathor) with the
same library, downloads, playlists and sync as desktop: on-device
YouTube→MP3 via real yt-dlp, foreground playback service, separate podcast
library, and delta/file sync with the Hathor server.

- `engine/DownloadEngine.kt` — YouTube → MP3 downloads on-device
- `playback/` — `PlayerService`, `PlayerManager`, previews
- `ui/` — Home, All Songs, Daily Mix, Download, Podcasts, Playlists, History, Settings
- Sync follows `packages/contracts` (same tables as desktop, Room cache offline)

```powershell
# open apps/mobile in Android Studio, add local.properties (sdk.dir + API_BASE_URL + API_TOKEN), Run
```

Full docs: `apps/mobile/README.md`. `PLAN.md` / `FEATURE_PLAN.md` are the
original build plans, kept for reference.

Status/plan: `apps/mobile/README.md`, `apps/mobile/PLAN.md`, `apps/mobile/FEATURE_PLAN.md`.

## Authentication

Desktop and Android can sign in with the same Web account as the browser, or
keep using a scoped `hth_` API key as an advanced fallback. Passwords are never
stored; refresh tokens live in the OS credential store / Android Keystore.
See `docs/AUTH.md` for the flow, security notes and phase status.

## Shared sync — `packages/contracts/`

All three apps stay compatible through one contract: SQLite/Room/EF schemas
mirror each other, `export`/`import` moves songs, podcasts, playlists, lyrics,
history, mixes and `Sync_Deletions` tombstones, history syncs incrementally
past remote `MAX(id)`. Change the wire shape in one app only together with the
other two in the same PR.

## Branches

- `main` — stable, always deployable. The monorepo layout (`apps/*`) lives here.
- `develop` — integration branch. Feature work branches off `develop` and merges back into it; `develop` merges to `main` for releases.
- `chore/monorepo` — historic migration branch (desktop move + web import + mobile add). Already merged into `main`; safe to delete.

```powershell
git checkout develop; git pull
git checkout -b feat/my-change
# ... work, commit ...
git push -u origin feat/my-change   # open PR against develop
```
