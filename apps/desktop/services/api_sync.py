"""Sync the local SQLite library with the Hathor C# Web API.

Syncs the local SQLite library with the Hathor server (the remote
MySQL/TiDB leg is fully removed). Scan, push and pull keep the same
logic — only the transport changed:

- pull: ``GET /api/v1/sync/delta?cursor=`` merges rows with the same
  upsert/link-reconcile/daily-mix semantics the old pull had; files missing on
  disk stream down via ``GET /api/v1/sync/files/{file}`` (byte-identical,
  exact remote filename) instead of being re-downloaded from YouTube.
- push: local rows + ``Sync_Deletions`` tombstones go up via
  ``POST /api/v1/sync/import`` (server applies scoped replaces and
  idempotent history inserts); files the server lacks come back as
  ``missing_files`` and are uploaded via ``PUT /api/v1/sync/files/{file}``.

Delta contract (server must speak this; see
``docs/SYNC_API_MIGRATION.md``)::

    GET delta?cursor=... ->
      { "cursor": str,
        "songs": [{file, downloaded_link, title, date_download, artist, loudness_db?}],
        "podcasts": [...same...],
        "playlists": [{id, title, description, thumbnail}],
        "song_playlist": [{id, song_file, playlist_id, date_added}],
        "lyrics": [{id, song_file, lyrics, offset_ms?}],
        "music_history": [{id, song_file, date_played}],
        "playlist_history": [{id, playlist_id, date_played}],
        "podcast_tags": [{id, name}],
        "podcast_tag_links": [{id, podcast_file, tag_id}],
        "podcast_chapters": [{id, podcast_file, name, start_secs, end_secs}],
        "daily_mix": [{mix_date, song_files}],
        "deletions": [{table_name, row_key}] }

Podcast tag-link tombstones use ``row_key = "<tagId>:<file>"`` (split on
the first colon, so filenames may contain colons).

Stdlib only (urllib) — no new pip dependency.

Wire notes: the server speaks camelCase JSON (ASP.NET Core default) while
this module works in snake_case internally. Responses are normalized on
the way in (_norm) and push payloads are emitted in PascalCase (which the
server binds case-insensitively) with ISO-8601 UTC datetimes.
"""

import datetime
import json
import logging
import os
import sqlite3
import urllib.parse
import uuid

from contextlib import closing

import settings

from .auth_session import get_auth_session
from .hathor_api import HathorApi, HathorApiError

_log = logging.getLogger("hathor.sync")

NOT_CONFIGURED = (
    "No sync server configured. Sign in on the Hathor login screen."
)
SERVER_MISSING = (
    "Sync server does not speak the sync-file endpoints yet "
    "(need GET/PUT /api/v1/sync/files/{file} + delta). Pull the latest server build."
)


class ApiSyncError(Exception):
    """User-facing sync failure (message is shown verbatim in the UI)."""


def sync_backend():
    """Return 'api' | 'unconfigured' (the remote-DB leg is gone)."""
    try:
        return "api" if get_auth_session().configured() else "unconfigured"
    except Exception:
        return "unconfigured"


def get_api_config(db_path=None):
    """Legacy pair kept for callers/tests; services use AuthSession."""
    try:
        session = get_auth_session(db_path)
        return session.view().get("url", ""), session.access_token()
    except Exception:
        return "", ""


# server-field -> local-field per delta section (server sends camelCase;
# local merge code reads snake_case). Unknown shapes pass through untouched.
FIELD_MAPS = {
    "songs": {"file": "file", "downloadedLink": "downloaded_link",
              "title": "title", "dateDownloadUtc": "date_download",
              "artist": "artist", "loudnessDb": "loudness_db"},
    "podcasts": {"file": "file", "downloadedLink": "downloaded_link",
                 "title": "title", "dateDownloadUtc": "date_download",
                 "artist": "artist"},
    "playlists": {"id": "id", "title": "title", "description": "description",
                  "thumbnail": "thumbnail"},
    "song_playlist": {"id": "id", "songFile": "song_file",
                      "playlistId": "playlist_id", "dateAddedUtc": "date_added"},
    "lyrics": {"id": "id", "songFile": "song_file", "lyricsJson": "lyrics",
               "offsetMs": "offset_ms"},
    "music_history": {"id": "id", "songFile": "song_file",
                      "datePlayedUtc": "date_played"},
    "playlist_history": {"id": "id", "playlistId": "playlist_id",
                         "datePlayedUtc": "date_played"},
    "podcast_tags": {"id": "id", "name": "name"},
    "podcast_tag_links": {"id": "id", "podcastFile": "podcast_file",
                          "tagId": "tag_id"},
    "daily_mix": {"mixDate": "mix_date", "songFilesJson": "song_files"},
    "podcast_chapters": {"id": "id", "podcastFile": "podcast_file",
                         "name": "name", "startSecs": "start_secs",
                         "endSecs": "end_secs"},
    "deletions": {"tableName": "table_name", "rowKey": "row_key"},
}

# server section name -> local section name.
SECTION_MAP = {
    "songs": "songs", "podcasts": "podcasts", "playlists": "playlists",
    "songLinks": "song_playlist", "podcastTags": "podcast_tags",
    "podcastTagLinks": "podcast_tag_links", "lyrics": "lyrics",
    "musicHistory": "music_history", "playlistHistory": "playlist_history",
    "dailyMix": "daily_mix", "podcastChapters": "podcast_chapters",
    "deletions": "deletions",
}

# Per-library sync scopes. The Settings screen exposes one row per library, so
# pressing Push/Pull for "Audios" must not drag the podcast catalog along
# (and vice versa). "all" remains for the first-run prompt and older clients.
AUDIO_SNAPSHOT_KEYS = frozenset({
    "songs", "playlists", "song_playlist", "lyrics", "music_history",
    "playlist_history", "daily_mix", "deletions",
})
PODCAST_SNAPSHOT_KEYS = frozenset({
    "podcasts", "podcast_tags", "podcast_tag_links", "podcast_chapters",
    "deletions",
})
AUDIO_PAYLOAD_KEYS = frozenset({
    "Songs", "Playlists", "SongLinks", "Lyrics", "MusicHistory",
    "PlaylistHistory", "DailyMix", "Deletions",
})
PODCAST_PAYLOAD_KEYS = frozenset({
    "Podcasts", "PodcastTags", "PodcastTagLinks", "PodcastChapters",
    "Deletions",
})
AUDIO_DELETION_TABLES = frozenset({
    "songs", "playlists", "lyrics", "music_history", "playlist_history",
})
PODCAST_DELETION_TABLES = frozenset({
    "podcasts", "podcast_tags", "podcast_tag_links", "podcast_chapters",
})


def normalize_library(library):
    """Accept UI/legacy spellings and return 'songs' | 'podcasts' | 'all'."""
    value = (library or "all").strip().lower()
    if value in ("audio", "audios", "song", "songs", "music"):
        return "songs"
    if value in ("podcast", "podcasts"):
        return "podcasts"
    return "all"


def _snapshot_keys(library):
    if library == "songs":
        return AUDIO_SNAPSHOT_KEYS
    if library == "podcasts":
        return PODCAST_SNAPSHOT_KEYS
    return None


def _payload_keys(library):
    if library == "songs":
        return AUDIO_PAYLOAD_KEYS
    if library == "podcasts":
        return PODCAST_PAYLOAD_KEYS
    return None


def _deletion_tables(library):
    if library == "songs":
        return AUDIO_DELETION_TABLES
    if library == "podcasts":
        return PODCAST_DELETION_TABLES
    return AUDIO_DELETION_TABLES | PODCAST_DELETION_TABLES


def _filter_snapshot(snap, library):
    keys = _snapshot_keys(library)
    if keys is None:
        return snap
    return {key: value for key, value in snap.items()
            if key in keys or key == "cursor"}


def _filter_payload(payload, library):
    keys = _payload_keys(library)
    if keys is None:
        return payload
    filtered = {key: value for key, value in payload.items() if key in keys}
    allowed = _deletion_tables(library)
    filtered["Deletions"] = [
        row for row in payload.get("Deletions", [])
        if (row.get("TableName") or "").lower() in allowed
    ]
    return filtered


def _emit_progress(progress, library, phase, done=0, total=0, message=""):
    """Push one pull-progress event, never letting UI failures break sync."""
    if not progress:
        return
    try:
        progress({
            "library": library,
            "phase": phase,
            "done": int(done),
            "total": int(total),
            "message": message,
        })
    except Exception:
        _log.exception("pull(%s): progress callback failed", library)


def _pending_files(snap, library):
    """Return (folder, filename, library) rows whose bytes are absent."""
    import settings

    folders = []
    if library in ("all", "songs"):
        folders.append((settings.path, "songs"))
    if library in ("all", "podcasts"):
        folders.append((settings.podcasts_path, "podcasts"))
    pending = []
    for folder, kind in folders:
        for row in snap.get(kind) or []:
            filename = row.get("file")
            if not filename or "/" in filename or "\\" in filename:
                continue
            if not os.path.exists(os.path.join(folder, filename)):
                pending.append((folder, filename, kind))
    return pending


def decide_song_sync_action(local_exists, local_link, remote_link, pending_local):
    """Replacement conflict policy shared by pull and push.

    A local replacement that has not been uploaded wins. Otherwise a
    different non-empty remote link means another device replaced the song,
    so the remote bytes/link win. Matching links only fill missing bytes.
    """
    if pending_local:
        return "keep_local_pending"
    if not local_exists:
        return "insert"
    remote = str(remote_link or "").strip()
    local = str(local_link or "").strip()
    if remote and remote != local:
        return "remote_replacement"
    return "download_if_missing"


def _norm_section(rows, mapping):
    """Map one delta section's rows to local snake_case field names."""
    normed = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        out = {}
        for server_key, local_key in mapping.items():
            for candidate in (local_key, server_key,
                              server_key[0].upper() + server_key[1:]):
                if candidate in row and row[candidate] is not None:
                    out[local_key] = row[candidate]
                    break
        normed.append(out)
    return normed


def _norm_snapshot(snap):
    """Normalize a delta/export payload to local section + field names.

    ``/sync/delta`` wraps the snapshot as ``{cursor, snapshot:{...}}`` while
    ``/sync/export`` returns the snapshot itself; accept both shapes.
    """
    outer = snap or {}
    sections = outer
    for key in ("snapshot", "Snapshot"):
        if isinstance(outer.get(key), dict):
            sections = outer[key]
            break

    normed = {}
    for server_section, local_section in SECTION_MAP.items():
        for candidate in (local_section, server_section,
                          server_section[0].upper() + server_section[1:]):
            if candidate in sections and isinstance(sections[candidate], list):
                normed[local_section] = _norm_section(
                    sections[candidate], FIELD_MAPS[local_section])
                break
    for key in ("cursor", "Cursor"):
        if outer.get(key):
            normed["cursor"] = outer[key]
            break
    return normed


def _iso(dt):
    """'YYYY-MM-DD HH:MM:SS' (UTC, local DB shape) -> ISO-8601 UTC.

    The server DTOs take a non-nullable DateTime: an explicit JSON null
    rejects the WHOLE import with 400, so undated rows push as "now"
    (mobile does the same). Older local rows can have a null date_download.
    """
    if not dt:
        return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(dt).strip()
    if " " in s and "T" not in s:
        s = s.replace(" ", "T", 1)
    if not s.endswith("Z") and "+" not in s[10:]:
        s += "Z"
    return s


def _local_stamp(dt):
    """Normalize a local/server datetime to the SQLite history shape.

    Server responses use ISO-8601 while local rows use
    'YYYY-MM-DD HH:MM:SS'; comparing them raw creates duplicate history
    rows after a server re-key. History dedupe is second-precision, matching
    the client-generated values.
    """
    if not dt:
        return None
    s = str(dt).strip().replace("T", " ", 1)
    if s.endswith("Z"):
        s = s[:-1]
    if len(s) < 19:
        return s
    return s[:19]


def cursor_path(db_path, library="all"):
    """Each library keeps its own delta cursor so separate Push/Pull buttons
    never skip changes belonging to the other library."""
    library = normalize_library(library)
    suffix = "" if library == "all" else "_" + library
    return os.path.join(
        os.path.dirname(os.path.abspath(db_path)), f"sync_cursor{suffix}.txt")


def read_cursor(db_path, library="all"):
    try:
        with open(cursor_path(db_path, library), "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def write_cursor(db_path, cursor, library="all"):
    if not cursor:
        return
    with open(cursor_path(db_path, library), "w", encoding="utf-8") as f:
        f.write(cursor)


class ApiSyncClient:
    def __init__(self, db_path, timeout=30, auth_session=None, api=None):
        self.db_path = db_path
        self.timeout = timeout
        # Optional owning Api instance: lets pull/push replacements stop and
        # resume playback around the Windows file swap.
        self.api = api
        session = auth_session or get_auth_session(db_path)
        self.auth = session
        if session.configured():
            self.api_base = session.view().get("url", "")
            self.client = session.api_client(timeout=timeout)
        else:
            # Legacy/API-key path used by older installs and tests.
            base_url, api_key = get_api_config(db_path)
            if not base_url or not api_key:
                raise ApiSyncError(NOT_CONFIGURED)
            self.api_base = base_url
            self.client = HathorApi(base_url, api_key, timeout=timeout)
        self.base = self.api_base + "/api/v1/sync"

    def _sync_path(self, path):
        return "/api/v1/sync" + path

    # -- transport ------------------------------------------------------
    def _request(self, method, path, payload=None, query=None):
        try:
            return self.client.request(
                method, self._sync_path(path), payload=payload, query=query
            )
        except HathorApiError as exc:
            if exc.status == 401:
                raise ApiSyncError(
                    "Sync server rejected the credentials (401). Sign in again "
                    "or check the API key in Settings -> Web API."
                ) from exc
            if exc.status == 404:
                raise ApiSyncError(SERVER_MISSING) from exc
            raise ApiSyncError(exc.message) from exc

    def get_delta(self, cursor):
        return self._request("GET", "/delta", query={"cursor": cursor} if cursor else {})

    # -- cross-device resume --------------------------------------------
    def push_playback(self, device_id, device_label, file, position_secs, is_podcast,
                      queue_files=None, queue_source=None):
        """Upsert this device's paused spot (server keeps one row per device)."""
        payload = {
            "deviceId": device_id,
            "deviceLabel": device_label,
            "file": file,
            "positionSec": max(0.0, float(position_secs or 0)),
            "isPodcast": bool(is_podcast),
        }
        if queue_files is not None:
            payload["queueFiles"] = list(queue_files)[:200]
        if queue_source is not None:
            payload["queueSource"] = queue_source
        return self._request("POST", "/playback", payload=payload)

    def get_latest_playback(self, device_id):
        """Newest paused spot from another device (server excludes ours)."""
        query = {"excludeDevice": device_id} if device_id else {}
        return self._request("GET", "/playback", query=query)

    # -- pull -----------------------------------------------------------
    def pull_once(self, library="all", progress=None):
        library = normalize_library(library)
        cursor = read_cursor(self.db_path, library)
        _log.info("pull(%s) start; cursor=%s", library,
                  "set" if cursor else "empty")
        _emit_progress(progress, library, "contacting")
        try:
            snap = _filter_snapshot(
                _norm_snapshot(self.get_delta(cursor)), library)
        except ApiSyncError as e:
            _log.error("pull(%s) failed: %s", library, e)
            _emit_progress(progress, library, "error", message=str(e))
            raise
        except Exception as e:
            _log.exception("pull(%s): delta request failed", library)
            message = f"Error contacting sync server: {e}"
            _emit_progress(progress, library, "error", message=message)
            return message

        counts = {key: len(value) for key, value in snap.items()
                  if isinstance(value, list)}
        _log.info("pull(%s) delta rows: %s", library, counts)
        _emit_progress(progress, library, "merging")

        added = {"songs": 0, "podcasts": 0}
        downloaded = {"songs": 0, "podcasts": 0}
        replacements = []
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                self._ensure_tables(conn)
                self._apply_deletions(
                    conn, snap.get("deletions") or [], library)
                if library in ("all", "songs"):
                    pending_local = self._pending_replacements(conn)
                    replacements = self._find_replacements(
                        conn, snap.get("songs") or [], pending_local)
                    added["songs"] = self._merge_songs(
                        conn, snap.get("songs") or [])
                if library in ("all", "podcasts"):
                    added["podcasts"] = self._merge_podcasts(
                        conn, snap.get("podcasts") or [])
                self._merge_rest(conn, snap)
                conn.commit()
        except Exception as e:
            _log.exception("pull(%s): local DB merge failed", library)
            message = f"Error syncing to local DB: {e}"
            _emit_progress(progress, library, "error", message=message)
            return message

        # Remote replacements win unless the file has an unpushed local
        # replacement. Existing bytes are swapped in place with local tags
        # preserved; missing files are handled after the download loop below.
        replacements_applied = 0
        replacements_failed = 0
        existing_replacements = [r for r in replacements if r.get("exists")]
        if existing_replacements:
            _emit_progress(progress, library, "merging",
                           message="Applying remote replacements...")
        for item in existing_replacements:
            try:
                self._replace_from_server(item["file"], item["downloaded_link"])
                replacements_applied += 1
            except Exception as exc:
                replacements_failed += 1
                _log.warning("pull(%s): replacement failed for %s: %s",
                             library, item["file"], exc)

        # Fetch missing bytes straight from the server (exact filenames).
        # The pending list also drives the progress bar, so the denominator
        # is known before the first (possibly slow) download starts.
        pending = _pending_files(snap, library)
        total = len(pending)
        if not total:
            _emit_progress(progress, library, "downloading", 0, 0,
                           message="No new files to download")
        try:
            for index, (folder, filename, kind) in enumerate(pending, 1):
                _emit_progress(progress, library, "downloading",
                               index - 1, total, message=filename)
                if self._fetch_missing(folder, filename, kind):
                    downloaded[kind] += 1
                _emit_progress(progress, library, "downloading",
                               index, total, message=filename)
        except ApiSyncError as e:
            _emit_progress(progress, library, "error", message=str(e))
            raise

        # Missing files that were also remote replacements: the byte stream
        # above landed them, so adopt the new link now.
        for item in replacements:
            if item.get("exists"):
                continue
            try:
                local_path = os.path.join(settings.path, item["file"])
                if not os.path.isfile(local_path):
                    replacements_failed += 1
                    continue
                with closing(sqlite3.connect(self.db_path)) as conn:
                    conn.execute(
                        "UPDATE Songs SET downloaded_link = ?, loudness_db = NULL "
                        "WHERE file = ?",
                        (item["downloaded_link"], item["file"]),
                    )
                    conn.commit()
                replacements_applied += 1
            except Exception as exc:
                replacements_failed += 1
                _log.warning("pull(%s): link update failed for %s: %s",
                             library, item["file"], exc)

        if replacements_failed == 0:
            write_cursor(self.db_path, snap.get("cursor", ""), library)
        else:
            _log.warning("pull(%s): not advancing cursor: %d replacement(s) failed",
                         library, replacements_failed)
        if library == "songs":
            msg = (
                f"Synced {added['songs']} new audio tracks from server. "
                f"Downloaded {downloaded['songs']} files."
            )
            if replacements_applied:
                msg += f" Applied {replacements_applied} replacement(s)."
            if replacements_failed:
                msg += f" {replacements_failed} replacement(s) failed; retry Pull."
        elif library == "podcasts":
            msg = (
                f"Synced {added['podcasts']} new podcasts from server. "
                f"Downloaded {downloaded['podcasts']} files."
            )
        else:
            msg = (
                f"Synced {added['songs']} new songs from server. "
                f"Downloaded {downloaded['songs']} files."
            )
            if replacements_applied:
                msg += f" Applied {replacements_applied} replacement(s)."
            if replacements_failed:
                msg += f" {replacements_failed} replacement(s) failed; retry Pull."
            if added["podcasts"] or downloaded["podcasts"]:
                msg += (
                    f" Podcasts: {added['podcasts']} new entries, "
                    f"{downloaded['podcasts']} files downloaded."
                )
        _log.info(
            "pull(%s) done: songs_added=%d podcasts_added=%d "
            "songs_downloaded=%d podcasts_downloaded=%d",
            library, added["songs"], added["podcasts"],
            downloaded["songs"], downloaded["podcasts"])
        _emit_progress(progress, library, "done", total, total, message=msg)
        return msg

    def download_file(self, folder, filename, library="songs"):
        """Public wrapper used by AI DJ to fill a missing batch track."""
        return self._fetch_missing(folder, filename, library)

    def _fetch_missing(self, folder, filename, library="songs"):
        """Download one file if absent on disk. Returns True when fetched."""
        if not filename or "/" in filename or "\\" in filename:
            return False
        dest = os.path.join(folder, filename)
        if os.path.exists(dest):
            return False
        os.makedirs(folder, exist_ok=True)
        _log.info("download %s/%s", library, filename)
        try:
            self.client.stream_to_file(
                self._sync_path("/files/" + urllib.parse.quote(filename)),
                dest,
                query={"library": library},
                timeout=120,
            )
        except HathorApiError as exc:
            if exc.status == 404:
                _log.warning("download %s/%s: server has no file",
                             library, filename)
                raise ApiSyncError(SERVER_MISSING) from exc
            _log.error("download %s/%s failed: %s", library, filename, exc)
            raise ApiSyncError(f"File download failed: {exc.message}") from exc
        _log.info("downloaded %s/%s (%d bytes)", library, filename,
                  os.path.getsize(dest))
        return True

    # -- push -----------------------------------------------------------
    def push_pending_history(self, limit=200):
        """Push only queued Music_History rows (automatic play sync).

        The outbox is cleared only after the server accepts the import, so a
        failed/offline push retries the same rows on the next notify/startup.
        Returns the number of rows accepted.
        """
        limit = max(1, int(limit or 200))
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS History_Sync_Queue ("
                    "history_id INTEGER PRIMARY KEY)"
                )
                conn.execute(
                    "DELETE FROM History_Sync_Queue WHERE history_id NOT IN "
                    "(SELECT id FROM Music_History)"
                )
                conn.commit()
                rows = conn.execute(
                    "SELECT h.id, h.song_file, h.date_played "
                    "FROM History_Sync_Queue q "
                    "JOIN Music_History h ON h.id = q.history_id "
                    "ORDER BY h.id LIMIT ?",
                    (limit,),
                ).fetchall()
        except sqlite3.OperationalError:
            return 0
        if not rows:
            return 0
        payload = {
            "MusicHistory": [
                {"Id": row_id, "SongFile": song_file,
                 "DatePlayedUtc": _iso(date_played)}
                for row_id, song_file, date_played in rows
            ]
        }
        self._request("POST", "/import", payload=payload)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.executemany(
                "DELETE FROM History_Sync_Queue WHERE history_id = ?",
                [(row[0],) for row in rows],
            )
            conn.commit()
        return len(rows)

    def apply_remote_replacements_before_push(self, library="songs"):
        """Apply changed remote links without pulling unrelated library state."""
        library = normalize_library(library)
        if library == "podcasts":
            return 0
        import settings

        cursor = read_cursor(self.db_path, library)
        snap = _filter_snapshot(
            _norm_snapshot(self.get_delta(cursor)), library
        )
        with closing(sqlite3.connect(self.db_path)) as conn:
            self._ensure_tables(conn)
            conn.commit()
            pending = self._pending_replacements(conn)
            replacements = self._find_replacements(
                conn, snap.get("songs") or [], pending
            )
        applied = 0
        for item in replacements:
            filename = item["file"]
            link = item["downloaded_link"]
            if item.get("exists"):
                self._replace_from_server(filename, link)
            else:
                if not self._fetch_missing(settings.path, filename, "songs"):
                    raise ApiSyncError(
                        f"Could not download remote replacement: {filename}"
                    )
                with closing(sqlite3.connect(self.db_path)) as conn:
                    conn.execute(
                        "UPDATE Songs SET downloaded_link = ?, loudness_db = NULL "
                        "WHERE file = ?",
                        (link, filename),
                    )
                    conn.commit()
            applied += 1
        if applied:
            _log.info("push(%s): applied %d remote replacement(s) first",
                      library, applied)
        return applied

    def push_once(self, library="all"):
        library = normalize_library(library)
        _log.info("push(%s) start", library)

        # Resolve remote replacements before collecting the payload, otherwise
        # this device's old link would overwrite a newer remote replacement.
        # Only replacement rows are touched here; Push must not apply remote
        # tombstones or unrelated library edits (that is what Pull is for).
        if library in ("all", "songs"):
            try:
                self.apply_remote_replacements_before_push(library)
            except Exception as exc:
                _log.exception("push(%s): pre-push replacement check failed", library)
                return f"Error preparing push: {exc}"

        pending_links = {}
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                self._ensure_tables(conn)
                conn.commit()
                pending_files = self._pending_replacements(conn)
                stale = []
                for filename in pending_files:
                    row = conn.execute(
                        "SELECT downloaded_link FROM Songs WHERE file = ?",
                        (filename,),
                    ).fetchone()
                    if row is not None and row[0]:
                        pending_links[filename] = row[0]
                    else:
                        stale.append(filename)
                if stale:
                    self._clear_pending_replacements(conn, stale)
                    conn.commit()
        except Exception as exc:
            _log.exception("push(%s): reading pending replacements failed", library)
            return f"Error reading pending replacements: {exc}"

        # The server already has these filenames, so missing_files cannot
        # detect the new bytes. Upload them before the import.
        try:
            for filename in pending_links:
                if not self._upload_local_file(filename, "songs"):
                    return f"Error: replacement file is missing locally: {filename}"
        except ApiSyncError as exc:
            _log.error("push(%s): replacement upload failed: %s", library, exc)
            return f"Error uploading replacements: {exc}"

        try:
            payload = self._collect_local(library)
        except Exception as e:
            _log.exception("push(%s): reading local DB failed", library)
            return f"Error reading local DB: {e}"
        counts = {key: len(value) for key, value in payload.items()
                  if isinstance(value, list)}
        history_max_id = max(
            (row.get("Id") or 0 for row in payload.get("MusicHistory") or []),
            default=0,
        )
        _log.info("push(%s) payload rows: %s", library, counts)
        try:
            resp = self._request("POST", "/import", payload=payload)
        except ApiSyncError as e:
            _log.error("push(%s) failed: %s", library, e)
            raise
        except Exception as e:
            _log.exception("push(%s): import request failed", library)
            return f"Error contacting sync server: {e}"

        uploaded = 0
        try:
            missing = (resp.get("missing_files") or resp.get("missingFiles")
                       or resp.get("MissingFiles") or [])
            if missing:
                _log.info("push(%s): server missing %d file(s)",
                          library, len(missing))
            for filename in missing:
                if self._upload_local_file(filename, library):
                    uploaded += 1
        except ApiSyncError as e:
            _log.error("push(%s) file upload failed: %s", library, e)
            raise
        except Exception as e:
            _log.exception("push(%s): uploading files failed", library)
            return f"Error uploading files: {e}"

        # Tombstones only clear once the server accepted them. A scoped push
        # must leave the other library's pending deletions untouched.
        try:
            with sqlite3.connect(self.db_path) as conn:
                if library == "all":
                    conn.execute("DELETE FROM Sync_Deletions")
                else:
                    tables = sorted(_deletion_tables(library))
                    placeholders = ", ".join("?" for _ in tables)
                    conn.execute(
                        "DELETE FROM Sync_Deletions "
                        f"WHERE lower(table_name) IN ({placeholders})",
                        tables,
                    )
        except Exception as e:
            _log.exception("push(%s): clearing tombstones failed", library)
            return f"Push accepted but could not clear tombstones: {e}"
        # The full audio push included every history row that existed when
        # the payload was collected. Clear only those outbox entries; a play
        # that happened during the upload keeps its newer row queued.
        if library in ("all", "songs") and history_max_id:
            try:
                with sqlite3.connect(self.db_path) as conn:
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS History_Sync_Queue ("
                        "history_id INTEGER PRIMARY KEY)"
                    )
                    conn.execute(
                        "DELETE FROM History_Sync_Queue WHERE history_id <= ?",
                        (history_max_id,),
                    )
            except sqlite3.OperationalError:
                pass
        if library == "songs":
            msg = "Push complete: audios sent to server."
        elif library == "podcasts":
            msg = "Push complete: podcasts sent to server."
        else:
            msg = "Push complete: library rows sent to server."
        if uploaded:
            msg += f" Uploaded {uploaded} new file(s)."

        if pending_links:
            try:
                with closing(sqlite3.connect(self.db_path)) as conn:
                    for filename, link in pending_links.items():
                        row = conn.execute(
                            "SELECT downloaded_link FROM Songs WHERE file = ?",
                            (filename,),
                        ).fetchone()
                        if row is not None and row[0] == link:
                            self._clear_pending_replacements(conn, [filename])
                    conn.commit()
            except Exception as exc:
                _log.warning("push(%s): clearing replacement markers failed: %s",
                             library, exc)
            msg += f" Uploaded {len(pending_links)} replacement(s)."

        _log.info("push(%s) done: uploaded=%d replacements=%d",
                  library, uploaded, len(pending_links))
        return msg

    def push_replacement(self, filename):
        """Upload one replaced file and import only its Songs row."""
        filename = os.path.basename(str(filename or ""))
        if not filename:
            raise ApiSyncError("Invalid replacement filename.")
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                self._ensure_tables(conn)
                conn.commit()
                row = conn.execute(
                    "SELECT file, downloaded_link, title, date_download, artist "
                    "FROM Songs WHERE file = ?", (filename,)
                ).fetchone()
        except sqlite3.Error as exc:
            raise ApiSyncError(f"Could not read song row: {exc}") from exc
        if row is None or not row[1]:
            raise ApiSyncError("The replacement has no YouTube link yet.")
        if not self._upload_local_file(filename, "songs"):
            raise ApiSyncError(f"Replacement file is missing locally: {filename}")
        payload = {"Songs": [{
            "File": row[0],
            "DownloadedLink": row[1],
            "Title": row[2],
            "DateDownloadUtc": _iso(row[3]),
            "Artist": row[4],
        }]}
        self._request("POST", "/import", payload=payload)
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                current = conn.execute(
                    "SELECT downloaded_link FROM Songs WHERE file = ?", (filename,)
                ).fetchone()
                if current is not None and current[0] == row[1]:
                    self._clear_pending_replacements(conn, [filename])
                conn.commit()
        except sqlite3.Error as exc:
            _log.warning("replacement marker clear failed: %s", exc)
        return True

    def _collect_local(self, library="all"):
        """Local rows shaped as the server's SyncSnapshot (PascalCase keys,
        ISO-8601 UTC datetimes). Missing tables read as [] (old installs)."""
        payload = {}
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row

            def rows(sql):
                try:
                    return [dict(r) for r in conn.execute(sql).fetchall()]
                except sqlite3.OperationalError:
                    return []

            try:
                song_rows = [dict(r) for r in conn.execute(
                    "SELECT file, downloaded_link, title, date_download, artist, loudness_db FROM Songs").fetchall()]
            except sqlite3.OperationalError:
                # loudness_db postdates this install; play-time fills it.
                song_rows = rows("SELECT file, downloaded_link, title, date_download, artist FROM Songs")
            payload["Songs"] = [
                {"File": r.get("file"), "DownloadedLink": r.get("downloaded_link"),
                 "Title": r.get("title"), "DateDownloadUtc": _iso(r.get("date_download")),
                 "Artist": r.get("artist"), "LoudnessDb": r.get("loudness_db")}
                for r in song_rows
            ]
            payload["Podcasts"] = [
                {"File": r.get("file"), "DownloadedLink": r.get("downloaded_link"),
                 "Title": r.get("title"), "DateDownloadUtc": _iso(r.get("date_download")),
                 "Artist": r.get("artist")}
                for r in rows("SELECT file, downloaded_link, title, date_download, artist FROM Podcasts")
            ]
            payload["Playlists"] = [
                {"Id": r.get("id"), "Title": r.get("title"),
                 "Description": r.get("description"), "Thumbnail": r.get("thumbnail")}
                for r in rows("SELECT id, title, description, thumbnail FROM Playlists")
            ]
            payload["SongLinks"] = [
                {"Id": r.get("id"), "SongFile": r.get("song_file"),
                 "PlaylistId": r.get("playlist_id"), "DateAddedUtc": _iso(r.get("date_added"))}
                for r in rows("SELECT id, song_file, playlist_id, date_added FROM Song_Playlist")
            ]
            payload["Lyrics"] = [
                {"Id": r.get("id"), "SongFile": r.get("song_file"),
                 "LyricsJson": r.get("lyrics"), "OffsetMs": r.get("offset_ms") or 0}
                for r in rows("SELECT id, song_file, lyrics, offset_ms FROM Lyrics")
            ] or [
                {"Id": r.get("id"), "SongFile": r.get("song_file"),
                 "LyricsJson": r.get("lyrics"), "OffsetMs": 0}
                for r in rows("SELECT id, song_file, lyrics FROM Lyrics")
            ]
            payload["MusicHistory"] = [
                {"Id": r.get("id"), "SongFile": r.get("song_file"),
                 "DatePlayedUtc": _iso(r.get("date_played"))}
                for r in rows("SELECT id, song_file, date_played FROM Music_History")
            ]
            payload["PlaylistHistory"] = [
                {"Id": r.get("id"), "PlaylistId": r.get("playlist_id"),
                 "DatePlayedUtc": _iso(r.get("date_played"))}
                for r in rows("SELECT id, playlist_id, date_played FROM Playlist_History")
            ]
            payload["PodcastTags"] = [
                {"Id": r.get("id"), "Name": r.get("name")}
                for r in rows("SELECT id, name FROM Podcast_Tags")
            ]
            payload["PodcastTagLinks"] = [
                {"Id": r.get("id"), "PodcastFile": r.get("podcast_file"),
                 "TagId": r.get("tag_id")}
                for r in rows("SELECT id, podcast_file, tag_id FROM Podcast_Tag_Links")
            ]
            payload["PodcastChapters"] = [
                {"Id": r.get("id"), "PodcastFile": r.get("podcast_file"),
                 "Name": r.get("name"), "StartSecs": r.get("start_secs"),
                 "EndSecs": r.get("end_secs")}
                for r in rows("SELECT id, podcast_file, name, start_secs, end_secs FROM Podcast_Chapters")
            ]
            payload["DailyMix"] = [
                {"MixDate": r.get("mix_date"), "SongFilesJson": r.get("song_files")}
                for r in rows("SELECT mix_date, song_files FROM Daily_Mix")
            ]
            payload["Deletions"] = [
                {"TableName": r.get("table_name"), "RowKey": r.get("row_key")}
                for r in rows("SELECT table_name, row_key FROM Sync_Deletions")
            ]
        return _filter_payload(payload, normalize_library(library))

    def _upload_local_file(self, filename, library="all"):
        """PUT one local MP3 the server lacks. Returns True when uploaded."""
        import settings

        if not filename or "/" in filename or "\\" in filename:
            return False
        library = normalize_library(library)
        folders = []
        if library in ("all", "songs"):
            folders.append((settings.path, "songs"))
        if library in ("all", "podcasts"):
            folders.append((settings.podcasts_path, "podcasts"))
        for folder, kind in folders:
            src = os.path.join(folder, filename)
            if os.path.exists(src):
                library = kind
                break
        else:
            return False
        _log.info("upload %s/%s (%d bytes)", library, filename,
                  os.path.getsize(src))
        try:
            self.client.upload_file(
                self._sync_path("/files/" + urllib.parse.quote(filename)),
                src,
                query={"library": library},
                content_type="audio/mpeg",
                timeout=300,
            )
        except HathorApiError as exc:
            if exc.status == 404:
                raise ApiSyncError(SERVER_MISSING) from exc
            raise ApiSyncError(f"File upload failed: {exc.message}") from exc
        return True

    # -- merge (same semantics as the retired JDBC pull) ------------------
    @staticmethod
    def _ensure_tables(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS Podcasts ("
            "file varchar(255) PRIMARY KEY, downloaded_link varchar(255), "
            "title varchar(255) NOT NULL, date_download DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "artist varchar(255))"
        )
        try:
            conn.execute("ALTER TABLE Songs ADD COLUMN loudness_db DOUBLE")
        except sqlite3.OperationalError:
            pass
        for ddl in (
            "CREATE TABLE IF NOT EXISTS Podcast_Tags (id INTEGER PRIMARY KEY AUTOINCREMENT, name varchar(255) NOT NULL UNIQUE)",
            "CREATE TABLE IF NOT EXISTS Podcast_Tag_Links (id INTEGER PRIMARY KEY AUTOINCREMENT, podcast_file varchar(255) NOT NULL, tag_id bigint NOT NULL)",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_podcast_tag_links_pair ON Podcast_Tag_Links(podcast_file, tag_id)",
            "CREATE TABLE IF NOT EXISTS Podcast_Chapters (id INTEGER PRIMARY KEY AUTOINCREMENT, podcast_file varchar(255) NOT NULL, name varchar(255) NOT NULL, start_secs real NOT NULL, end_secs real NULL)",
            "CREATE INDEX IF NOT EXISTS idx_podcast_chapters_file ON Podcast_Chapters(podcast_file, start_secs)",
            "CREATE TABLE IF NOT EXISTS Daily_Mix (mix_date varchar(10) PRIMARY KEY, song_files text not null, created_at datetime default CURRENT_TIMESTAMP)",
            "CREATE TABLE IF NOT EXISTS Song_Replace_Pending (file varchar(255) PRIMARY KEY, created_at datetime default CURRENT_TIMESTAMP)",
        ):
            conn.execute(ddl)

    @staticmethod
    def _pending_replacements(conn):
        try:
            return {
                str(row[0])
                for row in conn.execute("SELECT file FROM Song_Replace_Pending")
                if row and row[0]
            }
        except sqlite3.OperationalError:
            return set()

    @staticmethod
    def _clear_pending_replacements(conn, files):
        files = [str(f) for f in files if f]
        if files:
            conn.executemany(
                "DELETE FROM Song_Replace_Pending WHERE file = ?",
                [(f,) for f in files],
            )

    def _find_replacements(self, conn, songs, pending):
        """Remote replacement rows that should win over the local bytes."""
        import settings

        found = []
        for row in songs or []:
            file = str(row.get("file") or "")
            remote = str(row.get("downloaded_link") or "")
            if not file or not remote:
                continue
            local = conn.execute(
                "SELECT downloaded_link FROM Songs WHERE file = ?", (file,)
            ).fetchone()
            if local is None:
                continue
            action = decide_song_sync_action(
                True, local[0], remote, file in pending
            )
            if action != "remote_replacement":
                continue
            found.append({
                "file": file,
                "downloaded_link": remote,
                "exists": os.path.isfile(os.path.join(settings.path, file)),
            })
        return found

    def _replace_from_server(self, filename, link):
        """Fetch server bytes for an existing file and preserve local tags."""
        import settings

        service = getattr(self.api, "song_replace", None)
        if service is None:
            raise ApiSyncError("Replacement service is unavailable.")
        temp_dir = os.path.join(settings.path, ".replace-tmp")
        os.makedirs(temp_dir, exist_ok=True)
        temp = os.path.join(temp_dir, uuid.uuid4().hex + ".mp3")
        try:
            self.client.stream_to_file(
                self._sync_path("/files/" + urllib.parse.quote(filename)),
                temp,
                query={"library": "songs"},
                timeout=120,
            )
            service.replace_from_server(filename, temp, link)
        except HathorApiError as exc:
            if exc.status == 404:
                raise ApiSyncError(SERVER_MISSING) from exc
            raise ApiSyncError(f"File download failed: {exc.message}") from exc
        finally:
            try:
                os.remove(temp)
            except OSError:
                pass

    @staticmethod
    def _merge_songs(conn, songs):
        added = 0
        for s in songs:
            file = s.get("file")
            if not file:
                continue
            if s.get("loudness_db") is not None:
                conn.execute(
                    "UPDATE Songs SET loudness_db = ? WHERE file = ? AND loudness_db IS NULL",
                    (s["loudness_db"], file),
                )
            if not conn.execute("SELECT file FROM Songs WHERE file = ?", (file,)).fetchone():
                try:
                    conn.execute(
                        "INSERT INTO Songs (file, downloaded_link, title, date_download, artist, loudness_db)"
                        " VALUES (?, ?, ?, ?, ?, ?)",
                        (file, s.get("downloaded_link"), s.get("title"),
                         s.get("date_download"), s.get("artist"), s.get("loudness_db")),
                    )
                except Exception:
                    conn.execute(
                        "INSERT INTO Songs (file, downloaded_link, title, date_download, artist)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (file, s.get("downloaded_link"), s.get("title"),
                         s.get("date_download"), s.get("artist")),
                    )
                added += 1
        return added

    @staticmethod
    def _merge_podcasts(conn, podcasts):
        added = 0
        for p in podcasts:
            file = p.get("file")
            if not file:
                continue
            if not conn.execute("SELECT file FROM Podcasts WHERE file = ?", (file,)).fetchone():
                conn.execute(
                    "INSERT INTO Podcasts (file, downloaded_link, title, date_download, artist)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (file, p.get("downloaded_link"), p.get("title"),
                     p.get("date_download"), p.get("artist")),
                )
                added += 1
        return added

    @staticmethod
    def _merge_rest(conn, snap):
        for pl in snap.get("playlists") or []:
            conn.execute(
                "INSERT INTO Playlists (id, title, description, thumbnail) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET title = excluded.title,"
                " description = excluded.description, thumbnail = excluded.thumbnail",
                (pl.get("id"), pl.get("title"), pl.get("description"), pl.get("thumbnail")),
            )
        links = snap.get("song_playlist") or []
        for l in links:
            conn.execute(
                "INSERT INTO Song_Playlist (id, song_file, playlist_id, date_added) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET song_file = excluded.song_file,"
                " playlist_id = excluded.playlist_id, date_added = excluded.date_added",
                (l.get("id"), l.get("song_file"), l.get("playlist_id"), l.get("date_added")),
            )
        # Links removed elsewhere stay missing server-side: drop local copies
        # absent from the delta set. Guarded on non-empty (a failed delta must
        # never wipe local links) — same rule as the retired JDBC pull.
        if links:
            keep = {(l.get("playlist_id"), l.get("song_file")) for l in links}
            stale = [
                r for r in conn.execute("SELECT playlist_id, song_file FROM Song_Playlist").fetchall()
                if (r[0], r[1]) not in keep
            ]
            if stale:
                conn.executemany(
                    "DELETE FROM Song_Playlist WHERE playlist_id = ? AND song_file = ?", stale
                )
        for ly in snap.get("lyrics") or []:
            if "::chapter:" in (ly.get("song_file") or ""):
                continue
            conn.execute(
                "INSERT INTO Lyrics (id, song_file, lyrics) VALUES (?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET song_file = excluded.song_file,"
                " lyrics = excluded.lyrics",
                (ly.get("id"), ly.get("song_file"), ly.get("lyrics")),
            )
            # Server embeds the offset in each lyric row (older shapes
            # carried a separate lyrics_offsets section — still honored).
            if ly.get("offset_ms"):
                try:
                    conn.execute(
                        "UPDATE Lyrics SET offset_ms = ? WHERE song_file = ?",
                        (ly["offset_ms"], ly.get("song_file")),
                    )
                except sqlite3.OperationalError:
                    pass
        for off in snap.get("lyrics_offsets") or []:
            if "::chapter:" in (off.get("song_file") or ""):
                continue
            try:
                conn.execute(
                    "UPDATE Lyrics SET offset_ms = ? WHERE song_file = ?",
                    (off.get("offset_ms"), off.get("song_file")),
                )
            except sqlite3.OperationalError:
                pass
        for h in snap.get("music_history") or []:
            song_file = h.get("song_file")
            stamp = _local_stamp(h.get("date_played"))
            if not song_file or not stamp:
                continue
            # Dedupe on the natural key before the id so a row re-keyed by
            # the server does not reappear as a second local play.
            duplicate = conn.execute(
                "SELECT id FROM Music_History WHERE song_file = ? "
                "AND replace(substr(date_played, 1, 19), 'T', ' ') = ?",
                (song_file, stamp),
            ).fetchone()
            if duplicate:
                continue
            row_id = h.get("id")
            id_taken = row_id is not None and conn.execute(
                "SELECT 1 FROM Music_History WHERE id = ?", (row_id,)
            ).fetchone()
            if id_taken or row_id is None:
                conn.execute(
                    "INSERT INTO Music_History (song_file, date_played) VALUES (?, ?)",
                    (song_file, stamp),
                )
            else:
                conn.execute(
                    "INSERT INTO Music_History (id, song_file, date_played) VALUES (?, ?, ?)",
                    (row_id, song_file, stamp),
                )
        for h in snap.get("playlist_history") or []:
            conn.execute(
                "INSERT INTO Playlist_History (id, playlist_id, date_played) VALUES (?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET playlist_id = excluded.playlist_id,"
                " date_played = excluded.date_played",
                (h.get("id"), h.get("playlist_id"), h.get("date_played")),
            )
        for t in snap.get("podcast_tags") or []:
            conn.execute(
                "INSERT INTO Podcast_Tags (id, name) VALUES (?, ?)"
                " ON CONFLICT(id) DO UPDATE SET name = excluded.name",
                (t.get("id"), t.get("name")),
            )
        tag_links = snap.get("podcast_tag_links") or []
        for l in tag_links:
            conn.execute(
                "INSERT INTO Podcast_Tag_Links (id, podcast_file, tag_id) VALUES (?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET podcast_file = excluded.podcast_file,"
                " tag_id = excluded.tag_id",
                (l.get("id"), l.get("podcast_file"), l.get("tag_id")),
            )
            # The server's assignment is newer than any local unassign
            # tombstone for the same natural key; cancel it so a later Push
            # does not delete the link again.
            conn.execute(
                "DELETE FROM Sync_Deletions "
                "WHERE lower(table_name) = 'podcast_tag_links' AND row_key = ?",
                (f"{l.get('tag_id')}:{l.get('podcast_file')}",),
            )
        if tag_links:
            keep = {(l.get("tag_id"), l.get("podcast_file")) for l in tag_links}
            stale = [
                r for r in conn.execute("SELECT tag_id, podcast_file FROM Podcast_Tag_Links").fetchall()
                if (r[0], r[1]) not in keep
            ]
            if stale:
                conn.executemany(
                    "DELETE FROM Podcast_Tag_Links WHERE tag_id = ? AND podcast_file = ?", stale
                )
        for c in snap.get("podcast_chapters") or []:
            if not c.get("podcast_file") or not c.get("name"):
                continue
            conn.execute(
                "INSERT INTO Podcast_Chapters (id, podcast_file, name, start_secs, end_secs)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET podcast_file = excluded.podcast_file,"
                " name = excluded.name, start_secs = excluded.start_secs, end_secs = excluded.end_secs",
                (c.get("id"), c.get("podcast_file"), c.get("name"),
                 c.get("start_secs"), c.get("end_secs")),
            )
        if snap.get("daily_mix"):
            for m in snap["daily_mix"]:
                try:
                    files = json.loads(m.get("song_files") or "null")
                except Exception:
                    continue
                if not isinstance(files, list):
                    continue
                conn.execute(
                    "INSERT INTO Daily_Mix (mix_date, song_files) VALUES (?, ?)"
                    " ON CONFLICT(mix_date) DO UPDATE SET song_files = excluded.song_files",
                    (m.get("mix_date"), json.dumps(files)),
                )
            conn.execute(
                "DELETE FROM Daily_Mix WHERE mix_date < ?",
                (datetime.date.today().isoformat(),),
            )

    @staticmethod
    def _apply_deletions(conn, deletions, library="all"):
        """Apply server-authoritative tombstones (delta only lists them)."""
        import settings as _settings

        allowed = _deletion_tables(normalize_library(library))
        for d in deletions:
            table = (d.get("table_name") or "").lower()
            key = d.get("row_key")
            if not key or table not in allowed:
                continue
            try:
                if table == "songs":
                    conn.execute("DELETE FROM Songs WHERE file = ?", (key,))
                    conn.execute("DELETE FROM Song_Playlist WHERE song_file = ?", (key,))
                    conn.execute("DELETE FROM Lyrics WHERE song_file = ?", (key,))
                    conn.execute("DELETE FROM Music_History WHERE song_file = ?", (key,))
                    _remove_file(_settings.path, key)
                elif table == "podcasts":
                    conn.execute("DELETE FROM Podcasts WHERE file = ?", (key,))
                    conn.execute("DELETE FROM Podcast_Tag_Links WHERE podcast_file = ?", (key,))
                    conn.execute("DELETE FROM Podcast_Chapters WHERE podcast_file = ?", (key,))
                    _remove_file(_settings.podcasts_path, key)
                elif table == "playlists":
                    conn.execute("DELETE FROM Song_Playlist WHERE playlist_id = ?", (key,))
                    conn.execute("DELETE FROM Playlist_History WHERE playlist_id = ?", (key,))
                    conn.execute("DELETE FROM Playlists WHERE id = ?", (key,))
                elif table == "lyrics":
                    conn.execute("DELETE FROM Lyrics WHERE song_file = ?", (key,))
                elif table == "music_history":
                    conn.execute("DELETE FROM Music_History WHERE song_file = ?", (key,))
                elif table == "playlist_history":
                    conn.execute("DELETE FROM Playlist_History WHERE playlist_id = ?", (key,))
                elif table == "podcast_tags":
                    conn.execute("DELETE FROM Podcast_Tag_Links WHERE tag_id = ?", (key,))
                    conn.execute("DELETE FROM Podcast_Tags WHERE id = ?", (key,))
                elif table == "podcast_tag_links":
                    raw_tag, sep, podcast_file = str(key).partition(":")
                    if sep and podcast_file:
                        try:
                            link_tag = int(raw_tag)
                        except ValueError:
                            link_tag = None
                        if link_tag is not None:
                            conn.execute(
                                "DELETE FROM Podcast_Tag_Links "
                                "WHERE tag_id = ? AND podcast_file = ?",
                                (link_tag, podcast_file),
                            )
                elif table == "podcast_chapters":
                    conn.execute("DELETE FROM Podcast_Chapters WHERE podcast_file = ?", (key,))
            except Exception as e:
                _log.warning("pull: could not apply deletion %s/%s: %s",
                             table, key, e)


def _remove_file(folder, filename):
    if not filename or "/" in filename or "\\" in filename:
        return
    try:
        path = os.path.join(folder, filename)
        if os.path.exists(path):
            os.remove(path)
    except OSError as e:
        _log.warning("pull: could not remove deleted file %s: %s", filename, e)
