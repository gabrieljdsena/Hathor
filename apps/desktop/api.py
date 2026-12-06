import base64
import os
import sqlite3
import json
import logging
import platform
import pygame
import threading
import uuid
import Download
import settings
from services import platform_support
from services.auth_session import get_auth_session
from services.window_chrome import WindowsWindowChrome
from pathlib import Path
import random
import time

from services import (
    PlaybackController,
    MetadataManager,
    DatabaseManager,
    WindowsMediaOverlay,
    LyricsService,
    AppleService,
    DownloadManager,
    AppUpdateService,
    startup_maintenance
)
from services.discover import DiscoverService
from services.ai_dj import AiDjController
from services.images import normalize_image_data_uri
from services.telemetry import PlaybackTelemetry
from services.history_sync import HistorySync
from services.player_hub import PlayerHub
from services.song_replace import SongReplaceService

def _file_dialog_type(open_dialog=True):
    """Return the current pywebview dialog enum, falling back for old versions."""
    import webview
    file_dialog = getattr(webview, "FileDialog", None)
    if file_dialog is not None:
        return file_dialog.OPEN if open_dialog else file_dialog.FOLDER
    return webview.OPEN_DIALOG if open_dialog else webview.FOLDER_DIALOG


class Api:
    def __init__(self, db_path):
        self.db_path = db_path
        
        # Public state variables accessed by JS or other modules
        self.playing = False
        self.first_play = True
        self.last_song = {'File': None, 'Artist': "", 'Title': "", 'Album': "", 'Year': "", 'Duration': 0, 'CoverArt': None}
        self.current_filename = None
        self.shuffle = False
        self.repeat = False
        self.song_list = []
        # pywebview 6.x `window.state` is a State dict (never the string
        # 'maximized'), so the maximized flag is tracked here instead.
        self._is_maximized = False
        
        self._window = None
        self._window_chrome = WindowsWindowChrome()
        self.downloader = Download.MusicDownloader()
        self._ensure_schema()
        self.auth = get_auth_session(self.db_path)
        # Stable identity for cross-device resume (generated once, persisted).
        self._device_id, self._device_label = self._ensure_device_identity()
        self._resume_spot_last = None
        self._resume_spot_next_at = 0.0

        # Initialize services
        self.playback = PlaybackController(self)
        self.metadata = MetadataManager(self)
        self.db = DatabaseManager(self, self.db_path)
        self.media_controls = WindowsMediaOverlay(self)
        self.lyrics = LyricsService(self)
        self.apple = AppleService(self)
        self.download_manager = DownloadManager(self)
        self.discover = DiscoverService(self)
        self.ai_dj = AiDjController(self)
        self.telemetry = PlaybackTelemetry(self)
        self.history_sync = HistorySync(self.db_path)
        self.player_hub = PlayerHub(self)
        self.song_replace = SongReplaceService(self)
        self.app_update = AppUpdateService(self.db_path)
        try:
            self.app_update.cleanup()
        except Exception as e:
            print(f" [Python] App update cleanup failed: {e}")
        self._volume_publish_timer = None
        self._suppress_preview_stop = False

    def _ensure_schema(self):
        """Add columns/tables introduced after the database was first created."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                for column, ddl in {
                    'queue_songs': 'TEXT',
                    'custom_queue': 'INTEGER DEFAULT 0',
                    'queue_source': 'TEXT',
                    'podcasts_path': 'TEXT',
                    'crossfade_enabled': 'INTEGER DEFAULT 0',
                    'crossfade_seconds': 'REAL DEFAULT 5',
                    'chapter_skip': 'INTEGER DEFAULT 0',
                    'normalize_volume': 'INTEGER DEFAULT 1',
                    'device_id': 'TEXT',
                    'device_label': 'TEXT',
                }.items():
                    try:
                        conn.execute(f"ALTER TABLE Settings ADD COLUMN {column} {ddl}")
                    except sqlite3.OperationalError:
                        pass
                # Runtime Web API columns live beside the other settings and
                # are also covered by database.sql for fresh installs.
                from services.api_config import ensure_settings_columns
                ensure_settings_columns(conn)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS Download_Queue (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        qid TEXT UNIQUE,
                        url TEXT,
                        title TEXT,
                        artist TEXT,
                        status TEXT DEFAULT 'queued',
                        progress REAL DEFAULT 0,
                        error TEXT,
                        filename TEXT,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS History_Sync_Queue (
                        history_id INTEGER PRIMARY KEY
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS Song_Replace_Pending (
                        file varchar(255) PRIMARY KEY,
                        created_at datetime default CURRENT_TIMESTAMP
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS Daily_Mix (
                        mix_date varchar(10) PRIMARY KEY,
                        song_files text not null,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS Podcasts (
                        file varchar(255) PRIMARY KEY,
                        downloaded_link varchar(255),
                        title varchar(255) NOT NULL,
                        date_download DATETIME DEFAULT CURRENT_TIMESTAMP,
                        artist varchar(255)
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS Podcast_Tags (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name varchar(255) NOT NULL UNIQUE
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS Podcast_Tag_Links (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        podcast_file varchar(255) NOT NULL,
                        tag_id bigint NOT NULL
                    )
                """)
                conn.execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_podcast_tag_links_pair
                    ON Podcast_Tag_Links(podcast_file, tag_id)
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS Podcast_Chapters (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        podcast_file varchar(255) NOT NULL,
                        name varchar(255) NOT NULL,
                        start_secs real NOT NULL,
                        end_secs real NULL
                    )
                """)
                conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_podcast_chapters_file
                    ON Podcast_Chapters(podcast_file, start_secs)
                """)
                try:
                    conn.execute("ALTER TABLE Lyrics ADD COLUMN offset_ms INTEGER DEFAULT 0")
                except sqlite3.OperationalError:
                    pass
                try:
                    conn.execute("ALTER TABLE Download_Queue ADD COLUMN is_podcast INTEGER DEFAULT 0")
                except sqlite3.OperationalError:
                    pass
        except Exception as e:
            print(f" [Python] Schema migration error: {e}")

    def _ensure_device_identity(self):
        """Stable device id/label for cross-device resume (write once)."""
        device_id = device_label = None
        try:
            with sqlite3.connect(self.db_path) as conn:
                row = conn.execute(
                    "SELECT device_id, device_label FROM Settings LIMIT 1"
                ).fetchone()
                if row:
                    device_id = (row[0] or "").strip() or None
                    device_label = (row[1] or "").strip() or None
        except Exception as e:
            print(f" [Python] Device identity read error: {e}")
        if device_id and device_label:
            return device_id, device_label

        if not device_id:
            device_id = str(uuid.uuid4())
        if not device_label:
            try:
                system = (platform.system() or "Desktop").strip()
            except Exception:
                system = "Desktop"
            try:
                host = (platform.node() or os.getenv("COMPUTERNAME") or "").strip()
            except Exception:
                host = ""
            device_label = (f"{system} - {host}" if host else system)[:64]

        try:
            with sqlite3.connect(self.db_path) as conn:
                cur = conn.execute(
                    "UPDATE Settings SET device_id = ?, device_label = ?",
                    (device_id, device_label),
                )
                if cur.rowcount == 0:
                    conn.execute(
                        "INSERT INTO Settings (id, device_id, device_label) "
                        "VALUES (1, ?, ?)",
                        (device_id, device_label),
                    )
        except Exception as e:
            print(f" [Python] Device identity save error: {e}")
        return device_id, device_label

    # ==========================
    # Playback & Queue Wrappers
    # ==========================
    def populate_queue(self, current_song):
        return self.playback.populate_queue(current_song)

    def populate_queue_from_list(self, current_song, song_list, playlist_id=None, source=None):
        return self.playback.populate_queue_from_list(current_song, song_list, playlist_id, source)
            
    def jump_to_queue_index(self, index):
        return self.playback.jump_to_queue_index(index)

    def add_to_queue(self, song_data):
        return self.playback.add_to_queue(song_data)

    def next_to_queue(self, song_data):
        return self.playback.next_to_queue(song_data)

    def clear_queue(self):
        return self.playback.clear_queue()
        
    def remove_from_queue(self, index):
        return self.playback.remove_from_queue(index)
            
    def reorder_queue(self, old_index, new_index):
        return self.playback.reorder_queue(old_index, new_index)
    
    def toggle_shuffle(self):
        return self.playback.toggle_shuffle()

    def chapter_next(self):
        """Seek to the next podcast chapter; False when none applies."""
        return self.playback.chapter_seek(1)

    def chapter_prev(self):
        """Seek to the previous podcast chapter; False when none applies."""
        return self.playback.chapter_seek(-1)

    def play_button(self, current_song=None, opening=False):
        result = self.playback.play_button(current_song, opening)
        # Track changes publish through the playback listener; an empty
        # play_button call is the play/pause toggle and needs transport sync.
        if current_song is None:
            try:
                if getattr(self, 'player_hub', None):
                    threading.Thread(
                        target=self.player_hub.publish_transport, daemon=True
                    ).start()
            except Exception:
                pass
        return result

    # ==========================
    # Cross-device resume (server playback spots)
    # ==========================
    def push_resume_spot(self, file=None, position_secs=None, is_podcast=None):
        """Upsert this device's paused spot (best effort, never blocks).

        Only paused state is meaningful for resume: pushing live positions
        would clobber a genuine paused spot on another device.
        """
        try:
            if getattr(self, 'playing', False):
                return False
            filename = file or self.current_filename
            if not filename:
                return False
            if position_secs is None:
                position_secs = self.playback.get_current_pos()
            if is_podcast is None:
                is_podcast = bool(
                    (getattr(self, 'last_song', None) or {}).get('IsPodcast'))
            from services.api_sync import ApiSyncClient
            client = ApiSyncClient(self.db_path, timeout=8)
            queue_files = [filename]
            try:
                for song in getattr(self.playback, 'next_songs', []) or []:
                    name = (song or {}).get('File')
                    if name:
                        queue_files.append(str(name))
                    if len(queue_files) >= 200:
                        break
            except Exception:
                pass
            try:
                source = self.playback._read_source()
            except Exception:
                source = None
            client.push_playback(
                getattr(self, '_device_id', None),
                getattr(self, '_device_label', None),
                filename, position_secs, is_podcast,
                queue_files=queue_files,
                queue_source=source)
            return True
        except Exception as e:
            print(f" [Python] Resume push skipped: {e}")
            return False

    def get_resume_spot(self):
        """Latest paused spot from another device, or None.

        Cached briefly so track changes and the 60s UI poll cannot hammer a
        slow/unreachable sync server; failures back off for a minute.
        """
        now = time.time()
        if now < getattr(self, '_resume_spot_next_at', 0.0):
            return getattr(self, '_resume_spot_last', None)

        spot = None
        try:
            from services.api_sync import ApiSyncClient
            client = ApiSyncClient(self.db_path, timeout=6)
            raw = client.get_latest_playback(getattr(self, '_device_id', None))
            if raw and raw.get('file'):
                own_id = getattr(self, '_device_id', None)
                if not (raw.get('userKey') and own_id
                        and raw.get('userKey') == own_id):
                    file = raw.get('file')
                    is_podcast = bool(raw.get('isPodcast'))
                    spot = {
                        'file': file,
                        'position_secs': max(
                            0.0, float(raw.get('positionSec') or 0)),
                        'is_podcast': is_podcast,
                        'device': raw.get('device') or '',
                        'updated_utc': raw.get('updatedUtc') or '',
                        'queue_files': [
                            str(item) for item in (
                                raw.get('queueFiles')
                                or raw.get('QueueFiles')
                                or []
                            ) if item
                        ],
                        'queue_source': (
                            raw.get('queueSource')
                            or raw.get('QueueSource')
                            or None
                        ),
                    }
                    # Friendly pill text: resolve the local title when we
                    # already have the file (the web does the same lookup).
                    try:
                        table = 'Podcasts' if is_podcast else 'Songs'
                        with sqlite3.connect(self.db_path) as conn:
                            row = conn.execute(
                                f"SELECT title, artist FROM {table} "
                                "WHERE file = ?",
                                (file,),
                            ).fetchone()
                        if row:
                            spot['title'] = row[0] or ''
                            spot['artist'] = row[1] or ''
                    except Exception:
                        pass
        except Exception:
            # Sync unconfigured/offline: resume is optional, never break UI.
            self._resume_spot_last = None
            self._resume_spot_next_at = time.time() + 60
            return None

        self._resume_spot_last = spot
        self._resume_spot_next_at = time.time() + (10 if spot else 20)
        return spot

    def resume_spot_play(self, file_or_spot, position_secs=None, is_podcast=False,
                         queue_files=None, queue_source=None):
        """Play a synced resume spot and restore its Up Next snapshot."""
        if isinstance(file_or_spot, dict):
            spot = file_or_spot
            file = spot.get('file')
            position_secs = spot.get('position_secs')
            is_podcast = bool(spot.get('is_podcast'))
            queue_files = spot.get('queue_files')
            queue_source = spot.get('queue_source')
        else:
            file = file_or_spot
        try:
            file = os.path.basename(str(file or ''))
            if not file:
                return False
            ordered = []
            seen = set()
            for name in [file] + list(queue_files or []):
                name = os.path.basename(str(name or ''))
                if not name or name.lower() in seen:
                    continue
                seen.add(name.lower())
                ordered.append((name, name == file))
                if len(ordered) >= 50:
                    break

            songs = []
            current = None
            for name, is_current in ordered:
                bases = (
                    [settings.podcasts_path, settings.path]
                    if is_podcast else [settings.path, settings.podcasts_path]
                )
                resolved = None
                for base in bases:
                    path = os.path.join(base, name)
                    if not os.path.isfile(path):
                        continue
                    try:
                        resolved = self.metadata.get_song_metadata(
                            path, name, include_cover=is_current)
                    except Exception:
                        resolved = {'File': name, 'Title': name, 'Artist': '', 'Duration': 0}
                    resolved['File'] = name
                    resolved['IsPodcast'] = (base == settings.podcasts_path)
                    break
                if not resolved:
                    continue
                if is_current:
                    current = resolved
                songs.append(resolved)
            if current is None:
                return False  # Not downloaded here: nothing to resume.

            source = queue_source if isinstance(queue_source, dict) else None
            if source:
                source = {
                    'type': source.get('type') or source.get('Type'),
                    'id': source.get('id') if 'id' in source else source.get('Id'),
                }
            if not source or not source.get('type'):
                source = {
                    'type': 'podcast' if is_podcast else 'all_songs',
                    'id': None,
                }
            self.playback.populate_queue_from_list(current, songs, None, source)
            self.playback.play_button(current)
            try:
                position = max(0.0, float(position_secs or 0))
            except (TypeError, ValueError):
                position = 0.0
            if position > 1.0:
                self.progress_slider_click(position)
            return True
        except Exception as e:
            print(f" [Python] Resume spot play failed: {str(e)}")
            return False

    def get_current_pos(self):
        return self.playback.get_current_pos()
    
    def toggle_repeat(self):
        self.repeat = not self.repeat
        return self.repeat

    def play_next(self, auto=False):
        return self.playback.play_next(auto)

    def play_prev(self):
        return self.playback.play_prev()

    def progress_slider_click(self, sec, publish=True):
        try:
            self.playback._cancel_crossfade()
        except Exception:
            pass
        # Always (re)load through the music module: after a crossfade the
        # module may still hold the previous song.
        try:
            if self.current_filename:
                base = settings.podcasts_path if (self.last_song or {}).get('IsPodcast') else settings.path
                pygame.mixer.music.load(os.path.join(base, str(self.current_filename)))
        except Exception as e:
            print(f" [Python] Could not load song file for seek: {e}")
            return
        pygame.mixer.music.play(0, float(sec))
        self.playback.current_time_offset = float(sec)
        self.playback.last_play_time = time.time()
        if not self.playing:
            pygame.mixer.music.pause()
            self.playback.pause_time = float(sec)
            # Seek-while-paused moves this device's resume spot.
            try:
                self.playback._push_resume_spot()
            except Exception:
                pass
        try:
            if publish and getattr(self, 'player_hub', None):
                threading.Thread(
                    target=self.player_hub.publish_seek,
                    args=(float(sec),),
                    daemon=True,
                ).start()
        except Exception:
            pass

    # ==========================
    # Metadata & Files Wrappers
    # ==========================
    def get_song_metadata(self, file_path, file_name, include_cover=False):
        return self.metadata.get_song_metadata(file_path, file_name, include_cover)

    def get_cover_art_base64(self, file_name):
        return self.metadata.get_cover_art_base64(file_name)

    def get_local_image_base64(self, file_path):
        return self.metadata.get_local_image_base64(file_path)

    def delete_song(self, song_data):
        return self.metadata.delete_song(song_data)

    def move_song_to_podcast(self, song_data):
        return self.metadata.move_song_to_podcast(song_data)

    def move_podcast_to_song(self, song_data):
        return self.metadata.move_podcast_to_song(song_data)

    def update_song_metadata(self, song_data):
        return self.metadata.update_song_metadata(song_data)

    # ==========================
    # Lyrics Wrappers
    # ==========================
    def romanize_text(self, text, is_lrc=False):
        return self.lyrics.romanize_with_server(text, is_lrc)

    def get_lyrics(self, track_name, artist_name, album_name=None, duration_seconds=None):
        return self.lyrics.get_lyrics(track_name, artist_name, album_name, duration_seconds)

    def search_lyrics(self, track_name, artist_name, album_name=None, duration_seconds=None):
        return self.lyrics.search_lyrics(track_name, artist_name, album_name, duration_seconds)

    def search_lyrics_candidates(self, track_name, artist_name, album_name=None, duration_seconds=None):
        """Explicit-context candidate search for the lyrics Search/Replace panel."""
        return self.lyrics.search_lyrics_candidates(
            track_name, artist_name, album_name, duration_seconds)

    def save_lyrics(self, synced, plain, chapter_id=None):
        return self.lyrics.save_lyrics_for_current(synced, plain, chapter_id)

    def delete_lyrics(self, chapter_id=None):
        return self.lyrics.delete_lyrics_for_current(chapter_id)

    def get_active_chapter(self):
        """Active podcast chapter for the current track (chapter-aware lyrics)."""
        try:
            return self.lyrics._active_chapter(self.current_filename)
        except Exception:
            return None

    def get_artist_image(self, artist):
        return self.apple.get_artist_image(artist)

    def get_album_image(self, album, artist=None):
        return self.apple.get_album_image(album, artist)

    # ==========================
    # Frameless Window Controls
    # ==========================
    def get_window_geometry(self):
        if not self._window:
            return None
        return {
            "x": int(self._window.x or 0),
            "y": int(self._window.y or 0),
            "width": int(self._window.width or 0),
            "height": int(self._window.height or 0),
        }

    def move_window(self, x, y):
        if self._window:
            self._window.move(int(x), int(y))
        return True

    def resize_window(self, width, height, x=None, y=None):
        if not self._window:
            return False
        self._window.resize(int(width), int(height))
        if x is not None and y is not None:
            self._window.move(int(x), int(y))
        return True

    def get_platform_info(self):
        """Window/update capabilities consumed by the web UI."""
        return platform_support.window_capabilities()

    def _window_handle(self):
        return self._window_chrome.window_handle(self._window)

    def enable_windows_snap(self):
        return self._window_chrome.enable_snap(self._window)

    def enable_linux_chrome(self):
        return self._window_chrome.enable_linux_chrome(self._window)

    def activate_window(self):
        return self._window_chrome.activate(self._window)

    def start_window_drag(self, x=None, y=None):
        result = self._window_chrome.start_drag(self._window, x, y)
        if result:
            self._sync_native_state()
        return result

    def start_window_resize(self, edge, x=None, y=None):
        return self._window_chrome.start_resize(self._window, edge, x, y)

    def _sync_native_state(self):
        self._is_maximized = self._window_chrome.sync_native_state(
            self._window, self._is_maximized
        )
        return bool(self._is_maximized)

    def is_window_maximized(self):
        return self._sync_native_state()

    def should_persist_window_size(self):
        """Skip saving while maximized or right after a native snap drag."""
        if self.is_window_maximized():
            return False
        return self._window_chrome.can_persist_size()

    def toggle_maximize_window(self):
        if not self._window:
            return False
        try:
            # The native state can change via Aero Snap / window manager, so
            # don't trust a previously cached flag here.
            maximized = self.is_window_maximized()
            if platform_support.is_linux():
                # pywebview's restore() only deiconifies; GTK knows how to
                # unmaximize, so let window_chrome drive the toggle.
                if not self._window_chrome.toggle_maximize(self._window):
                    return False
            elif maximized:
                self._window.restore()
            else:
                self._window.maximize()
            self._is_maximized = not maximized
            return True
        except Exception as e:
            print(f" [Python] toggle_maximize_window error: {e}")
            return False

    def window_action(self, action):
        if not self._window:
            return False
        if action == 'minimize':
            self._window.minimize()
        elif action == 'restore':
            self._window.restore()
        elif action == 'maximize':
            self._window.maximize()
        elif action == 'close':
            self._window.destroy()
        return True

    # ==========================
    # Database Wrappers
    # ==========================
    def load_playlists(self):
        return self.db.load_playlists()

    def new_playlist(self, data):
        data = dict(data or {})
        if data.get("Cover"):
            data["Cover"] = normalize_image_data_uri(data["Cover"])
        return self.db.new_playlist(data)

    def getImage(self, id):
        return self.db.getImage(id)

    def update_playlist(self, playlist_id, data):
        data = dict(data or {})
        if "thumbnail" in data:
            thumb = data.get("thumbnail")
            if thumb in (None, "", "REMOVE"):
                data["thumbnail"] = None
            else:
                data["thumbnail"] = normalize_image_data_uri(thumb)
        return self.db.update_playlist(playlist_id, data)

    def delete_playlist(self, playlist_id):
        return self.db.delete_playlist(playlist_id)

    def get_song_playlists(self, song_file):
        return self.db.get_song_playlists(song_file)

    def update_song_playlists(self, song_file, song_title, playlist_ids):
        return self.db.update_song_playlists(song_file, song_title, playlist_ids)

    def get_playlist_songs(self, playlist_id):
        return self.db.get_playlist_songs(playlist_id)

    def get_songs_by_artist(self, artist):
        return self.db.get_songs_by_artist(artist)

    def get_songs_by_album(self, album):
        return self.db.get_songs_by_album(album)

    def get_artists(self):
        return self.db.get_artists()

    def get_albums(self):
        return self.db.get_albums()

    def get_all_songs(self):
        return self.db.get_all_songs()

    def get_podcasts(self):
        return self.db.get_podcasts()

    def get_podcast_details(self, file):
        return self.db.get_podcast_details(file)

    def get_podcast_tags(self):
        return self.db.get_podcast_tags()

    def get_podcast_tag_map(self):
        return self.db.get_podcast_tag_map()

    def new_podcast_tag(self, name):
        return self.db.new_podcast_tag(name)

    def rename_podcast_tag(self, tag_id, name):
        return self.db.rename_podcast_tag(tag_id, name)

    def delete_podcast_tag(self, tag_id):
        return self.db.delete_podcast_tag(tag_id)

    def assign_podcast_tag(self, file, tag_id):
        return self.db.assign_podcast_tag(file, tag_id)

    def unassign_podcast_tag(self, file, tag_id):
        return self.db.unassign_podcast_tag(file, tag_id)

    # ==========================
    # Podcast chapters (web parity)
    # ==========================
    def get_podcast_chapters(self, file):
        return self.db.get_podcast_chapters(file)

    def add_podcast_chapter(self, file, name, start_secs, end_secs=None):
        return self.db.add_podcast_chapter(file, name, start_secs, end_secs)

    def update_podcast_chapter(self, chapter_id, name, start_secs, end_secs=None):
        return self.db.update_podcast_chapter(chapter_id, name, start_secs, end_secs)

    def delete_podcast_chapter(self, chapter_id):
        return self.db.delete_podcast_chapter(chapter_id)

    def get_chapter_skip(self):
        try:
            return bool(getattr(settings, 'chapter_skip', False))
        except Exception:
            return False

    def set_chapter_skip(self, enabled):
        """Persist chapter auto-skip and apply it live (no restart needed)."""
        if isinstance(enabled, str):
            enabled = enabled.lower() in ('1', 'true', 'on', 'yes')
        else:
            enabled = bool(enabled)
        settings.chapter_skip = enabled
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "UPDATE Settings SET chapter_skip = ?",
                    (int(enabled),),
                )
        except Exception as e:
            print(f" [Python] Database error: {e}")
        # Refresh the cached state so the current episode obeys immediately.
        try:
            self.playback._refresh_chapter_state(getattr(self, 'last_song', None))
        except Exception:
            pass
        return enabled

    # ==========================
    # Lyrics highlight offset (web parity: ms, clamped ±20000)
    # ==========================
    def get_lyrics_offset(self, song_file):
        return self.db.get_lyrics_offset(song_file)

    def set_lyrics_offset(self, song_file, offset_ms):
        return self.db.set_lyrics_offset(song_file, offset_ms)

    def sync_local_podcasts_to_db(self):
        return self.db.sync_local_podcasts_to_db()

    def delete_podcast(self, song_data):
        return self.metadata.delete_podcast(song_data)

    def get_library_count(self):
        return self.db.get_library_count()

    def get_daily_mix(self):
        return self.db.get_daily_mix()

    def regenerate_daily_mix(self):
        """Force a fresh mix for today (web parity: Regenerate button)."""
        return self.db.regenerate_daily_mix()

    def get_recently_played(self, limit=15):
        return self.db.get_recently_played(limit)

    def get_recently_downloaded(self, limit=15):
        return self.db.get_recently_downloaded(limit)

    def get_download_history(self, page=1, limit=10, include_cover=True):
        return self.db.get_download_history(page, limit, include_cover)

    def get_played_history(self, page=1, limit=10, include_cover=True):
        return self.db.get_played_history(page, limit, include_cover)

    def sync_local_songs_to_db(self):
        return self.db.sync_local_songs_to_db()

    def _sync_progress(self, library):
        """Return a callback that mirrors pull progress into Settings.

        Sync runs on a pywebview worker thread; ``evaluate_js`` marshals the
        update onto the UI thread. Duplicate events are dropped, and a missing
        Settings view (or a teardown race) must never abort the pull.
        """
        log = logging.getLogger("hathor.sync")
        last = {"key": None}

        def emit(event):
            if not self._window:
                return
            try:
                payload = dict(event or {})
                payload["library"] = library
                phase = str(payload.get("phase") or "")
                done = int(payload.get("done") or 0)
                total = int(payload.get("total") or 0)
                message = str(payload.get("message") or "")
                key = (phase, done, total, message)
                if key == last["key"]:
                    return
                last["key"] = key
                self._window.evaluate_js(
                    "if (window.syncProgress) { window.syncProgress("
                    + json.dumps(payload) + "); }"
                )
            except Exception:
                log.debug("pull(%s): progress UI update failed", library,
                          exc_info=True)

        return emit

    def sync_remote_to_local_and_download(self, library="all"):
        from services.api_sync import sync_backend, ApiSyncClient, NOT_CONFIGURED
        log = logging.getLogger("hathor.sync")
        progress = self._sync_progress(library)
        if sync_backend() != "api":
            log.warning("pull(%s) skipped: sync server not configured", library)
            progress({"phase": "error", "message": NOT_CONFIGURED})
            return f"Error: {NOT_CONFIGURED}"
        log.info("pull(%s) requested from Settings", library)
        try:
            result = ApiSyncClient(self.db_path, api=self).pull_once(
                library, progress=progress)
        except Exception as e:
            log.exception("pull(%s) crashed", library)
            progress({"phase": "error", "message": f"Error: {e}"})
            return f"Error: {e}"
        if isinstance(result, str) and result.startswith("Error"):
            progress({"phase": "error", "message": result})
        log.info("pull(%s) result: %s", library, result)
        return result

    def sync_local_to_remote(self, library="all"):
        """Scan the selected folder, then push that library to the sync server."""
        from services.api_sync import sync_backend, ApiSyncClient, NOT_CONFIGURED
        log = logging.getLogger("hathor.sync")
        if sync_backend() != "api":
            log.warning("push(%s) skipped: sync server not configured", library)
            return f"Error: {NOT_CONFIGURED}"
        try:
            # Picking up files added outside the app used to be a separate
            # "Sync Now" button. Fold it into Push so Settings stays simple.
            log.info("push(%s) requested from Settings; scanning folders", library)
            if library != "podcasts":
                log.info("push(%s) audio scan: %s", library,
                         self.db.sync_local_songs_to_db())
            if library in ("all", "podcasts"):
                log.info("push(%s) podcast scan: %s", library,
                         self.db.sync_local_podcasts_to_db())
            result = ApiSyncClient(self.db_path, api=self).push_once(library)
        except Exception as e:
            log.exception("push(%s) crashed", library)
            return f"Error: {e}"
        log.info("push(%s) result: %s", library, result)
        return result

    # ==========================
    # Native Application Logic
    # ==========================
    def volume_slider(self, volume, publish=True):
        pygame.mixer.music.set_volume(float(volume))
        settings.volume = float(volume)
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("UPDATE Settings SET current_volume = ?", (volume,))
        except Exception as e:
            print(f" [Python] Database error: {e}")
        # Keep the crossfade channel in sync when it is the active output
        try:
            self.playback.sync_output_volume()
        except Exception:
            pass
        # Discover previews and AI DJ voice are separate webview audio
        # elements; keep their level aligned with the main slider.
        if self._window:
            try:
                self._window.evaluate_js(
                    f"if (window.DiscoverPreview) window.DiscoverPreview.setVolume({float(volume)});"
                    f"if (window.AiDjVoice) window.AiDjVoice.setVolume({float(volume)});"
                )
            except Exception:
                pass
        try:
            if publish and getattr(self, 'player_hub', None):
                previous = getattr(self, '_volume_publish_timer', None)
                if previous is not None:
                    try:
                        previous.cancel()
                    except Exception:
                        pass
                timer = threading.Timer(
                    0.35, self.player_hub.publish_volume, args=(float(volume),)
                )
                timer.daemon = True
                self._volume_publish_timer = timer
                timer.start()
        except Exception:
            pass

    def get_current_volume(self):
        try:
            return max(0.0, min(1.0, float(settings.volume)))
        except (TypeError, ValueError):
            return 0.7

    def get_playback_settings(self):
        """Crossfade + chapter-skip prefs for the Settings UI."""
        try:
            enabled = bool(getattr(settings, 'crossfade_enabled', False))
        except Exception:
            enabled = False
        try:
            seconds = float(getattr(settings, 'crossfade_seconds', 5) or 0)
        except (TypeError, ValueError):
            seconds = 5.0
        try:
            skip = bool(getattr(settings, 'chapter_skip', False))
        except Exception:
            skip = False
        try:
            normalize = bool(getattr(settings, 'normalize_volume', True))
        except Exception:
            normalize = True
        return {'crossfade_enabled': enabled, 'crossfade_seconds': seconds,
                'chapter_skip': skip, 'normalize_volume': normalize}

    def set_crossfade(self, enabled, seconds):
        """Persist crossfade prefs and apply them live."""
        if isinstance(enabled, str):
            enabled = enabled.lower() in ('1', 'true', 'on', 'yes')
        else:
            enabled = bool(enabled)
        try:
            seconds = max(0.0, min(12.0, float(seconds)))
        except (TypeError, ValueError):
            seconds = 5.0
        settings.crossfade_enabled = enabled
        settings.crossfade_seconds = seconds
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "UPDATE Settings SET crossfade_enabled = ?, crossfade_seconds = ?",
                    (int(enabled), seconds),
                )
        except Exception as e:
            print(f" [Python] Database error: {e}")
        try:
            self.playback.crossfade_enabled = enabled
            self.playback.crossfade_seconds = seconds
        except Exception:
            pass
        if enabled and seconds > 0:
            return f"Crossfade on ({seconds:g}s). Gapless handoff always on."
        return "Crossfade off. Gapless handoff always on."

    def set_normalize_volume(self, enabled):
        """Persist loudness normalization and apply it to the current track."""
        if isinstance(enabled, str):
            enabled = enabled.lower() in ('1', 'true', 'on', 'yes')
        else:
            enabled = bool(enabled)
        settings.normalize_volume = enabled
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "UPDATE Settings SET normalize_volume = ?",
                    (int(enabled),),
                )
        except Exception as e:
            print(f" [Python] Database error: {e}")
        try:
            self.playback.refresh_track_gain(getattr(self, 'last_song', None))
            self.playback.sync_output_volume()
        except Exception:
            pass
        return enabled

    def update_download_limit(self, limit):
        settings.limit_downloads = str(limit)
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("UPDATE Settings SET limit_downloads = ?", (limit,))
        except Exception as e:
            print(f" [Python] Database error: {e}")

    def update_background(self, background):
        settings.background = str(background)
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("UPDATE Settings SET background_path = ?", (background,))
        except Exception as e:
            print(f" [Python] Database error: {e}")

    def remove_background(self):
        settings.background = None
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("UPDATE Settings SET background_path = ?", (settings.background,))
            return True
        except Exception as e:
            print(f" [Python] Database error: {e}")
            return False

    def update_songs_path(self, songs_path):
        settings.path = str(songs_path)
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("UPDATE Settings SET songs_path = ?", (songs_path,))
        except Exception as e:
            print(f" [Python] Database error: {e}")

    def update_podcasts_path(self, podcasts_path):
        settings.podcasts_path = str(podcasts_path)
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("UPDATE Settings SET podcasts_path = ?", (podcasts_path,))
        except Exception as e:
            print(f" [Python] Database error: {e}")

    def search_yt(self, query):
        return self.downloader.search_yt(query)

    # ==========================
    # Replace song source
    # ==========================
    def replace_search(self, query):
        return self.song_replace.search(query)

    def replace_preview(self, video_id, url=""):
        return self.song_replace.preview(video_id, url)

    def replace_song(self, song_data, candidate):
        return self.song_replace.replace(song_data, candidate)

    # ==========================
    # Startup Maintenance
    # ==========================
    def get_ffmpeg_status(self):
        """Non-blocking status check for the settings/startup UI."""
        try:
            return startup_maintenance.find_ffmpeg()
        except Exception as e:
            return {'found': False, 'exe': None, 'dir': None, 'error': str(e)}

    def get_library_status(self):
        """Read-only yt-dlp / youtube-lib version comparison (no installs)."""
        try:
            return startup_maintenance.check_libraries_status()
        except Exception as e:
            print(f" [Python] Library status error: {e}")
            return []

    def get_system_status(self):
        """Offline-safe FFmpeg + installed YouTube-library status."""
        try:
            ffmpeg = self.get_ffmpeg_status()
        except Exception:
            ffmpeg = {'found': False, 'exe': None, 'dir': None}
        libraries = []
        try:
            for package in startup_maintenance.installed_youtube_libs():
                current = startup_maintenance.get_current_version(package)
                libraries.append({
                    'package': package,
                    'current': current,
                    'status': 'installed' if current else 'missing',
                })
        except Exception as e:
            print(f" [Python] System status error: {e}")
        return {'ffmpeg': ffmpeg, 'libraries': libraries}

    def backfill_loudness(self, limit=20):
        """Measure up to `limit` songs missing loudness (resumable)."""
        try:
            limit = max(1, min(100, int(limit)))
        except (TypeError, ValueError):
            limit = 20
        try:
            files = self.db.get_files_missing_loudness(limit)
        except Exception as e:
            return {'scanned': 0, 'remaining': 0, 'error': str(e)}
        try:
            remaining = self.db.count_files_missing_loudness()
        except Exception:
            remaining = 0
        if not files:
            return {'scanned': 0, 'remaining': remaining}
        found = startup_maintenance.find_ffmpeg()
        exe = found.get('exe') if found.get('found') else None
        if not exe:
            return {'scanned': 0, 'remaining': remaining,
                    'error': 'FFmpeg not found.'}
        from services import loudness
        scanned = 0
        for file_name in files:
            file_path = os.path.join(settings.path, file_name)
            if not os.path.isfile(file_path):
                continue
            value = loudness.analyze_file(exe, file_path)
            if value is not None:
                self.db.set_song_loudness(file_name, value)
                scanned += 1
        try:
            remaining = self.db.count_files_missing_loudness()
        except Exception:
            remaining = max(0, remaining - scanned)
        return {'scanned': scanned, 'remaining': remaining}

    def run_startup_maintenance(self):
        """Blocking re-run of the startup checks (Retry button). Pushes progress to UI."""
        try:
            window = self._window

            def push(event):
                if not window:
                    return
                try:
                    window.evaluate_js(
                        "if (window.startupToast && window.startupToast.update) "
                        f"window.startupToast.update({json.dumps(event)});"
                    )
                except Exception:
                    pass

            try:
                if window:
                    window.evaluate_js(
                        "if (window.startupToast && window.startupToast.show) "
                        "window.startupToast.show('Checking for updates…');"
                    )
            except Exception:
                pass
            summary = startup_maintenance.run_startup_checks(push)
            try:
                if window:
                    window.evaluate_js(
                        "if (window.startupToast && window.startupToast.complete) "
                        f"window.startupToast.complete({json.dumps(summary)});"
                    )
            except Exception:
                pass
            return summary
        except Exception as e:
            print(f" [Python] Startup maintenance error: {e}")
            return {'ffmpeg': {'status': 'error', 'error': str(e)},
                    'libraries': [], 'all_ok': False}

    def recieve_download(self, data):
        print(f" [Python] Received from JS: {data}")
        return self.download_manager.submit(data, block=True)

    def get_download_jobs(self, limit=15):
        return self.download_manager.get_jobs(limit)

    def retry_download(self, data):
        return self.download_manager.retry(data)

    # ==========================
    # Discover
    # ==========================
    def _discover_call(self, method, *args):
        try:
            data = method(*args)
            return {"ok": True, "data": data}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def discover_get(self):
        return self._discover_call(self.discover.feed)

    def discover_refresh(self):
        return self._discover_call(self.discover.refresh)

    def discover_insights(self, window_days=90):
        return self._discover_call(self.discover.insights, window_days)

    def discover_tune(self, window_days=90):
        return self._discover_call(self.discover.tune, window_days)

    def discover_feedback(self, payload):
        try:
            self.discover.feedback(payload)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def discover_check_download(self, title, artist="", library="songs"):
        try:
            result = self.discover.check_owned(title, artist, library)
            return {"ok": True, **result}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def check_download(self, title, artist="", library="songs"):
        """Shared owned-copy guard for Discover and the Download screen."""
        return self.discover_check_download(title, artist, library)

    def download_check_owned(self, query, library="songs"):
        """Owned check for a direct/batch download query."""
        try:
            result = self.discover.check_owned_query(query, library)
            return {"ok": True, **result}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def discover_download(self, title, artist=""):
        try:
            result = self.discover.submit_download(title, artist)
            return {"ok": True, **result}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def resolve_discover_preview(self, title, artist=""):
        try:
            return {"ok": True, **self.discover.resolve_preview(title, artist)}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def resolve_discover_video(self, title, artist=""):
        try:
            return {"ok": True, **self.discover.resolve_video(title, artist)}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    # ==========================
    # Discover preview / main handoff
    # ==========================
    def pause_for_preview(self):
        """Pause main playback before a Discover preview starts."""
        try:
            if not self.playing:
                return False
            self._suppress_preview_stop = True
            try:
                self.playback.play_button(None)
            finally:
                self._suppress_preview_stop = False
            return True
        except Exception as exc:
            print(f" [Python] Preview pause failed: {exc}")
            return False

    # ==========================
    # AI DJ / Vohithe
    # ==========================
    def ai_dj_view(self):
        return self.ai_dj.view()

    def ai_dj_refresh(self):
        return self.ai_dj.refresh()

    def ai_dj_start(self, brief=""):
        return self.ai_dj.start(brief)

    def ai_dj_stop(self):
        return self.ai_dj.stop()

    def ai_dj_feedback(self, event, track_file=None):
        try:
            return {"ok": self.ai_dj.feedback(event, track_file)}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def ai_dj_transcribe(self, audio, language=None):
        try:
            return {"ok": True, "text": self.ai_dj.transcribe(audio, language)}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def ai_dj_clip_url(self, clip_id):
        try:
            return {"ok": True, "url": self.ai_dj.clip_url(clip_id)}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def ai_dj_voice_finished(self, generation):
        return self.ai_dj.voice_finished(generation)

    def ai_dj_voice_error(self, generation, message):
        return self.ai_dj.voice_error(generation, message)

    def set_ai_dj_duck(self, level):
        return self.ai_dj.set_duck(level)

    def _stop_discover_preview(self):
        """Called by playback when a main track starts/resumes."""
        if getattr(self, '_suppress_preview_stop', False):
            return
        if not self._window:
            return
        try:
            self._window.evaluate_js(
                "if (window.DiscoverPreview && window.DiscoverPreview.isActive "
                "&& window.DiscoverPreview.isActive()) { window.DiscoverPreview.stop(); }"
            )
        except Exception:
            pass

    def send_song_list(self):
        path = Path(settings.path)
        files = [f.name for f in path.iterdir() if f.is_file() and f.suffix.lower() == '.mp3']
        
        date_lookup = {}
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.execute("SELECT file, date_download FROM Songs")
                for row in cursor.fetchall():
                    if row[1]:
                        date_lookup[row[0]] = row[1].replace(' ', 'T') + 'Z' if 'T' not in str(row[1]) else str(row[1])
                    else:
                        date_lookup[row[0]] = None
        except Exception as e:
            print(f" [Python] Error fetching date_download: {e}")
        
        local_list = []
        for file in files:
            file_path = str(path / file)
            song_data = self.metadata.get_song_metadata(file_path, file)
            song_data['DateDownload'] = date_lookup.get(file, None)
            local_list.append(song_data)
        self.song_list = local_list
        if self._window:
            try:
                self._window.evaluate_js(f"if (typeof window.song_list === 'function') window.song_list({json.dumps(self.song_list)})")
            except Exception as e:
                print(f" [Python] song_list JS error (page may not be ready yet): {e}")
    
    def load_settings(self):
        safe_bg = json.dumps(settings.background)
        safe_path = json.dumps(settings.path)
        safe_podcasts = json.dumps(getattr(settings, 'podcasts_path', ''))
        if self._window:
            self._window.evaluate_js(f"if (typeof window.load_settings === 'function') window.load_settings({settings.volume}, {settings.limit_downloads}, {safe_bg}, {safe_path}, {safe_podcasts});")

    # ---- Runtime Web API configuration -------------------------------
    def get_api_config_view(self):
        """Settings payload; secrets never cross the bridge."""
        return self.auth.view()

    def _push_api_config(self, config=None):
        if not self._window:
            return
        try:
            payload = config or self.get_api_config_view()
            self._window.evaluate_js(
                "if (typeof window.load_api_config === 'function') "
                f"window.load_api_config({json.dumps(payload)});"
            )
        except Exception as exc:
            print(f" [Python] API config UI update failed: {exc}")

    def login(self, url, username, password, remember_me=True):
        result = self.auth.login(url, username, password, remember_me)
        self._push_api_config(result.get("config"))
        if result.get("ok"):
            try:
                self.history_sync.notify()
            except Exception:
                pass
        return result

    def logout(self):
        result = self.auth.logout()
        self._push_api_config(result.get("config"))
        return result

    def save_api_config(self, url, key=""):
        """Advanced API-key mode (legacy / headless clients)."""
        result = self.auth.save_api_key(url, key)
        self._push_api_config(result.get("config"))
        if result.get("ok"):
            try:
                self.history_sync.notify()
            except Exception:
                pass
        return result

    def clear_api_config(self):
        result = self.auth.clear()
        self._push_api_config(result.get("config"))
        return result

    def test_api_connection(self, url=None, key=""):
        from services.api_config import test_connection
        if (key or "").strip():
            return test_connection(url, key, self.db_path)
        if self.auth.configured():
            return self.auth.test_connection()
        return test_connection(url, key, self.db_path)

    # ---- Desktop self-updater -----------------------------------------
    def get_app_update_status(self):
        return self.app_update.status()

    def check_app_update(self):
        return self.app_update.check()

    def download_app_update(self):
        return self.app_update.download(self._push_app_update_progress)

    def install_app_update(self):
        result = self.app_update.install()
        if result.get("ok") and self._window:
            timer = threading.Timer(1.0, self._window.destroy)
            timer.daemon = True
            timer.start()
        return result

    def remove_app_update(self):
        return self.app_update.remove()

    def _push_app_update_progress(self, event):
        if not self._window:
            return
        try:
            self._window.evaluate_js(
                "if (window.appUpdateProgress) "
                f"window.appUpdateProgress({json.dumps(event)});"
            )
        except Exception:
            pass

    def load_current_song(self):
        try:
            if not self.song_list:
                path = Path(settings.path)
                if path.exists():
                    files = [f.name for f in path.iterdir() if f.is_file() and f.suffix.lower() == '.mp3']
                    local_list = []
                    for file in files:
                        file_path = str(path / file)
                        local_list.append(self.metadata.get_song_metadata(file_path, file))
                    if not self.song_list:
                        self.song_list = local_list

            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor().execute("SELECT current_song, current_playlist, queue_source FROM Settings LIMIT 1")
                data = cursor.fetchone()
                if data and data[0]:
                    file = data[0]
                    playlist_id = data[1]
                    try:
                        source = json.loads(data[2]) if len(data) > 2 and data[2] else None
                    except Exception:
                        source = None
                    # Legacy rows predate queue_source: a stored playlist id
                    # still means "playing from that playlist".
                    if not isinstance(source, dict) and playlist_id is not None:
                        source = {'type': 'playlist', 'id': playlist_id}
                    if isinstance(source, dict):
                        self.playback.current_playlist_id = (
                            source.get('id') if source.get('type') == 'playlist' else None
                        )
                    else:
                        self.playback.current_playlist_id = playlist_id
                    
                    base_path = settings.podcasts_path if isinstance(source, dict) and source.get('type') == 'podcast' else settings.path
                    file_path = os.path.join(base_path, file)
                    song_data = self.metadata.get_song_metadata(file_path, file, include_cover=True)
                    if isinstance(source, dict) and source.get('type') == 'podcast':
                        song_data['IsPodcast'] = True
                    self.play_button(song_data, True)
                    
                    if not self.playback.restore_saved_queue(song_data):
                        if not self._rebuild_queue_from_source(song_data, file, source):
                            self.populate_queue(song_data)
                
        except Exception as e:
            print(f" [Python] Database error: {e}")

    def _rebuild_queue_from_source(self, song_data, file, source):
        """Rebuild the queue from the persisted playback context.

        Returns True when the queue was rebuilt (current song found in the
        source list), False to let the caller fall back to the general list.
        A stale source (deleted playlist, reset daily mix, renamed artist)
        simply misses and falls back.
        """
        try:
            if not isinstance(source, dict):
                return False
            stype = source.get('type')
            sid = source.get('id')
            songs = None
            playlist_id = None
            refresh_source = source

            if stype == 'playlist':
                try:
                    playlist_id = int(sid)
                except (TypeError, ValueError):
                    return False
                songs = self.db.get_playlist_songs(playlist_id)
            elif stype == 'daily_mix':
                # The mix resets every day: rebuild from TODAY's mix. If the
                # song isn't in it anymore, the caller falls back gracefully.
                mix = self.db.get_daily_mix()
                songs = mix.get('songs', []) if isinstance(mix, dict) else []
                refresh_source = {'type': 'daily_mix', 'id': mix.get('date') if isinstance(mix, dict) else None}
            elif stype == 'artist' and sid:
                songs = self.db.get_songs_by_artist(str(sid))
            elif stype == 'album' and sid:
                songs = self.db.get_songs_by_album(str(sid))
            elif stype == 'recently_played':
                songs = self.db.get_recently_played()
            elif stype == 'recently_downloaded':
                songs = self.db.get_recently_downloaded()
            elif stype == 'download_history':
                history = self.db.get_download_history(1, 5000, include_cover=False)
                raw = history.get('items', []) if isinstance(history, dict) else []
                seen = set()
                songs = []
                for item in raw:
                    name = (item or {}).get('File')
                    if name and name not in seen:
                        seen.add(name)
                        songs.append(item)
            elif stype == 'podcast' and file:
                # Single-episode queue (no playlists/queue for podcasts). The
                # episode may be gone (folder moved, file deleted) -> fall back.
                pod_path = os.path.join(settings.podcasts_path, file)
                if os.path.exists(pod_path):
                    song_data = self.metadata.get_song_metadata(pod_path, file)
                    song_data['IsPodcast'] = True
                    self.populate_queue_from_list(song_data, [song_data], None, source)
                    return True
                return False
            elif stype == 'all_songs':
                return False
            else:
                return False

            if not songs or not any(s.get('File') == file for s in songs):
                return False
            self.populate_queue_from_list(song_data, songs, playlist_id, refresh_source)
            return True
        except Exception as e:
            print(f" [Python] Queue rebuild error: {e}")
            return False

    def js_log(self, message):
        """Receive log lines from the frontend (window.onerror /
        unhandledrejection forwarders). Written to hathor.log."""
        try:
            import logging
            logging.getLogger('hathor').info("JS: %s", str(message)[:2000])
        except Exception:
            pass
        return True

    def get_current_song_ui_state(self):
        """Let the frontend pull the current song when it's ready.

        Covers the startup race where Python pushes `playing_view` /
        `plaiyng_info` before the webview DOM has parsed its scripts
        (which previously surfaced as `ReferenceError: playing_view
        is not defined`). The UI calls this on startup and renders
        locally if the early push was skipped.
        """
        try:
            song = getattr(self, 'last_song', None)
            if not song or not song.get('File'):
                return {'song': None, 'is_playing': False}
            return {'song': song, 'is_playing': bool(getattr(self, 'playing', False))}
        except Exception as e:
            print(f" [Python] get_current_song_ui_state error: {e}")
            return {'song': None, 'is_playing': False}

    def search_itunes_metadata(self, title, artist=None):
        try:
            artist_str = artist if artist and artist not in ['Unknown', 'Unknown Artist'] else None
            metadata = self.downloader.search_itunes(title, artist_str)
            if metadata:
                if metadata.get('artwork'):
                    img_data = base64.b64encode(metadata['artwork']).decode('utf-8')
                    metadata['artwork'] = f"data:image/jpeg;base64,{img_data}"
                return metadata
        except Exception as e:
            print(f" [Python] iTunes Search Error: {str(e)}")
        return None

    def search_itunes_metadata_multi(self, title, artist=None):
        """Search iTunes and return multiple metadata options for user selection."""
        try:
            artist_str = artist if artist and artist not in ['Unknown', 'Unknown Artist'] else None
            results = self.downloader.search_itunes_multi(title, artist_str)
            return results if results else []
        except Exception as e:
            print(f" [Python] iTunes Multi-Search Error: {str(e)}")
            return []

    def pick_folder(self):
        if self._window:
            result = self._window.create_file_dialog(
                _file_dialog_type(open_dialog=False),
                allow_multiple=False
            )
            if result and len(result) > 0:
                self.update_songs_path(result[0])
                return result[0]
        return None

    def pick_podcasts_folder(self):
        if self._window:
            result = self._window.create_file_dialog(
                _file_dialog_type(open_dialog=False),
                allow_multiple=False
            )
            if result and len(result) > 0:
                self.update_podcasts_path(result[0])
                return result[0]
        return None

    def pick_background(self):
        if self._window:
            result = self._window.create_file_dialog(
                _file_dialog_type(),
                allow_multiple=False,
                file_types=('Image Files (*.bmp;*.jpg;*.jpeg;*.gif;*.png)', 'All files (*.*)')
            )
            if result and len(result) > 0:
                self.update_background(result[0])
                return result[0]
        return None

    def pick_playlist_image(self):
        if self._window:
            result = self._window.create_file_dialog(
                _file_dialog_type(),
                allow_multiple=False,
                file_types=('Image Files (*.bmp;*.jpg;*.jpeg;*.gif;*.png)', 'All files (*.*)')
            )
            if result and len(result) > 0:
                return normalize_image_data_uri(
                    self.get_local_image_base64(result[0])
                )
        return None