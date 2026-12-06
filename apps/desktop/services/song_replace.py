"""Metadata-preserving song-source replacement (desktop parity with mobile).

The song keeps its filename, which is the primary key referenced by
playlists, lyrics, history, queues and resume spots. The candidate is
downloaded to a temp folder, the old file is backed up, the new audio is
swapped in, the old ID3 tag is copied over, and only Songs.downloaded_link
changes. A pending row lets the next sync upload the new bytes even though
the server already knows the filename.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import closing

import pygame
from mutagen.id3 import ID3
from mutagen.mp3 import MP3

import settings

from .api_config import get_api_config
from .api_sync import ApiSyncClient, sync_backend
from .auth_session import get_auth_session
from .hathor_api import HathorApi


class SongReplaceError(Exception):
    """User-facing replacement failure."""


class SongReplaceService:
    def __init__(self, api):
        self.api = api
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Search / preview
    # ------------------------------------------------------------------
    def search(self, query):
        q = str(query or "").strip()
        if not q:
            return []
        if q.lower().startswith(("http://", "https://")):
            return [{
                "id": q,
                "title": "Direct YouTube URL",
                "uploader": q,
                "duration": 0,
                "thumbnail": "",
                "url": q,
            }]
        try:
            results = self.api.downloader.search_yt(q, limit=8) or []
        except Exception as exc:
            print(f" [Replace] Search failed: {exc}")
            return []
        out = []
        for item in results:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            row = dict(item)
            row["url"] = f"https://www.youtube.com/watch?v={row['id']}"
            out.append(row)
        return out

    def preview(self, video_id, url=""):
        video_id = str(video_id or "").strip()
        url = str(url or "").strip()
        client = self._client()
        if client is not None and video_id:
            try:
                data = client.get(
                    "/api/v1/youtube/preview",
                    query={"id": video_id, "resolveAudio": "true"},
                )
                audio = _pick(data, "audioUrl", "AudioUrl")
                if audio:
                    return {"ok": True, "audioUrl": audio, "source": "server"}
            except Exception as exc:
                print(f" [Replace] Server preview failed: {exc}")
        try:
            local = self.api.downloader.resolve_preview_url(url or video_id)
        except Exception as exc:
            local = None
            print(f" [Replace] Local preview failed: {exc}")
        if local and local.get("audioUrl"):
            return {
                "ok": True,
                "audioUrl": local["audioUrl"],
                "source": "local",
            }
        return {"ok": False, "message": "No audio preview found for this candidate."}

    # ------------------------------------------------------------------
    # Replace
    # ------------------------------------------------------------------
    def replace(self, song_data, candidate):
        if not isinstance(song_data, dict):
            return {"ok": False, "message": "Song data is required."}
        filename = os.path.basename(str(song_data.get("File") or ""))
        if not filename:
            return {"ok": False, "message": "Song filename is required."}
        url = str((candidate or {}).get("url") or "").strip()
        if not url:
            return {"ok": False, "message": "Choose a replacement source first."}
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "message": "Another replacement is already running."}

        temp_dir = None
        try:
            old_path = os.path.join(settings.path, filename)
            if not os.path.isfile(old_path):
                raise SongReplaceError("The original file is missing.")

            old_meta = self.api.metadata.get_song_metadata(
                old_path, filename, include_cover=True
            )
            old_link = self._db_link(filename)
            try:
                old_tags = ID3(old_path)
            except Exception:
                old_tags = None

            work_root = os.path.join(settings.path, ".replace-tmp")
            temp_dir = os.path.join(work_root, uuid.uuid4().hex)
            os.makedirs(temp_dir, exist_ok=True)

            self._emit_progress(2, "Starting download...")

            def progress_callback(event):
                status = event.get("status")
                if status == "downloading":
                    total = event.get("total_bytes") or event.get("total_bytes_estimate") or 0
                    done = event.get("downloaded_bytes") or 0
                    pct = 5 + (float(done) / float(total) * 80.0) if total else 5
                    self._emit_progress(pct, "Downloading replacement...")
                elif status == "finished":
                    self._emit_progress(88, "Processing audio...")
                elif status == "processing_metadata":
                    self._emit_progress(92, "Preparing audio...")

            result = self.api.downloader.download_song(
                url,
                progress_callback,
                dest_path=temp_dir,
                skip_metadata=True,
            )
            if not isinstance(result, dict) or result.get("status") != "success":
                raise SongReplaceError(str(result) if isinstance(result, str)
                                       else "Download failed.")
            new_path = os.path.join(temp_dir, os.path.basename(result.get("filename") or ""))
            if not os.path.isfile(new_path) or os.path.getsize(new_path) <= 0:
                raise SongReplaceError("The replacement download is empty.")

            self._emit_progress(95, "Preserving metadata...")
            self._install_file(
                filename=filename,
                new_path=new_path,
                new_link=str(result.get("source_url") or url),
                old_meta=old_meta,
                old_tags=old_tags,
                old_link=old_link,
                mark_pending=True,
                manage_playback=True,
            )

            pushed, push_error = self._auto_push(filename)
            self._emit_progress(100, "Done")
            message = "Audio replaced. Title, artist, cover and playlists were kept."
            if pushed:
                message += " Pushed to the sync server."
            elif push_error:
                message += f" Local sync pending: {push_error}"
            elif sync_backend() != "api":
                message += " Sync is not configured."
            return {
                "ok": True,
                "message": message,
                "pushed": pushed,
                "pushError": push_error,
            }
        except Exception as exc:
            print(f" [Replace] failed: {exc}")
            return {"ok": False, "message": str(exc)}
        finally:
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)
            self._lock.release()

    def replace_from_server(self, filename, new_path, new_link):
        """Apply a remote replacement (pull/conflict resolution).

        The server already owns the new bytes, so this does not mark the file
        for upload. Local tags/cover are preserved, and only the link changes.
        """
        filename = os.path.basename(str(filename or ""))
        if not filename:
            raise SongReplaceError("Invalid replacement filename.")
        old_path = os.path.join(settings.path, filename)
        if not os.path.isfile(old_path):
            raise SongReplaceError("Local file is missing.")
        old_meta = self.api.metadata.get_song_metadata(
            old_path, filename, include_cover=True
        )
        old_link = self._db_link(filename)
        try:
            old_tags = ID3(old_path)
        except Exception:
            old_tags = None
        with self._lock:
            self._install_file(
                filename=filename,
                new_path=new_path,
                new_link=new_link,
                old_meta=old_meta,
                old_tags=old_tags,
                old_link=old_link,
                mark_pending=False,
                manage_playback=True,
            )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _install_file(self, filename, new_path, new_link, old_meta, old_tags,
                      old_link, mark_pending, manage_playback):
        old_path = os.path.join(settings.path, filename)
        backup = os.path.join(os.path.dirname(new_path), f"backup-{uuid.uuid4().hex}.mp3")
        was_current = str((getattr(self.api, "last_song", None) or {}).get("File") or "") == filename
        was_playing = bool(getattr(self.api, "playing", False))
        resume_pos = 0.0
        if was_current and manage_playback:
            try:
                resume_pos = float(self.api.playback.get_current_pos())
            except Exception:
                resume_pos = 0.0
            self._stop_current()

        swapped = False
        try:
            os.replace(old_path, backup)
            os.replace(new_path, old_path)
            swapped = True
            self._copy_tags(old_tags, old_path)
            self._update_db(filename, old_meta, old_link, new_link, mark_pending)
            if was_current and manage_playback:
                self._restore_current(old_path, resume_pos, was_playing)
            self._refresh_ui(filename)
            try:
                os.remove(backup)
            except OSError:
                pass
        except Exception:
            # Restore the original bytes and link so the row never diverges.
            try:
                if os.path.isfile(backup):
                    os.replace(backup, old_path)
                self._update_db(filename, old_meta, new_link, old_link, False)
                if was_current and manage_playback:
                    self._restore_current(old_path, resume_pos, was_playing)
                self._refresh_ui(filename)
            except Exception as restore_exc:
                print(f" [Replace] restore failed for {filename}: {restore_exc}")
            raise

    @staticmethod
    def _copy_tags(old_tags, new_path):
        if old_tags is not None:
            old_tags.save(new_path, v2_version=3)
            return
        try:
            current = ID3(new_path)
            current.delete()
            current.save(new_path, v2_version=3)
        except Exception:
            try:
                ID3().save(new_path, v2_version=3)
            except Exception:
                pass

    def _update_db(self, filename, old_meta, old_link, new_link, mark_pending):
        with closing(sqlite3.connect(self.api.db_path)) as conn:
            row = conn.execute(
                "SELECT downloaded_link FROM Songs WHERE file = ?", (filename,)
            ).fetchone()
            if row is None:
                title = str(old_meta.get("Title") or filename)
                artist = str(old_meta.get("Artist") or "")
                conn.execute(
                    "INSERT OR IGNORE INTO Songs "
                    "(file, downloaded_link, title, artist, date_download) "
                    "VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)",
                    (filename, new_link, title, artist),
                )
                conn.execute(
                    "UPDATE Songs SET downloaded_link = ?, loudness_db = NULL WHERE file = ?",
                    (new_link, filename),
                )
            else:
                conn.execute(
                    "UPDATE Songs SET downloaded_link = ?, loudness_db = NULL WHERE file = ?",
                    (new_link, filename),
                )
            if mark_pending:
                conn.execute(
                    "INSERT OR IGNORE INTO Song_Replace_Pending (file) VALUES (?)",
                    (filename,),
                )
            conn.commit()

    def _db_link(self, filename):
        try:
            with closing(sqlite3.connect(self.api.db_path)) as conn:
                row = conn.execute(
                    "SELECT downloaded_link FROM Songs WHERE file = ?", (filename,)
                ).fetchone()
                return row[0] if row else None
        except Exception:
            return None

    def _stop_current(self):
        try:
            playback = getattr(self.api, "playback", None)
            if playback is not None:
                playback._cancel_crossfade()
        except Exception:
            pass
        try:
            pygame.mixer.music.stop()
            if hasattr(pygame.mixer.music, "unload"):
                pygame.mixer.music.unload()
        except Exception:
            pass
        try:
            self.api.playing = False
        except Exception:
            pass

    def _restore_current(self, path, resume_pos, was_playing):
        try:
            pygame.mixer.music.load(path)
            pygame.mixer.music.play(0, max(0.0, float(resume_pos or 0)))
            if not was_playing:
                pygame.mixer.music.pause()
        except Exception as exc:
            print(f" [Replace] could not reload current track: {exc}")
            return
        try:
            self.api.playing = bool(was_playing)
            self.api.first_play = False
            playback = getattr(self.api, "playback", None)
            if playback is not None:
                playback.current_time_offset = float(resume_pos or 0)
                playback.last_play_time = time.time()
            duration = 0
            try:
                duration = MP3(path).info.length
            except Exception:
                pass
            last = getattr(self.api, "last_song", None)
            if isinstance(last, dict):
                last["Duration"] = duration
            if getattr(self.api, "_window", None):
                self.api._window.evaluate_js(
                    "if (typeof window.playing_view === 'function') "
                    f"window.playing_view({json.dumps(last or {})});"
                )
                self.api._window.evaluate_js(
                    "if (typeof window.update_play_button_ui === 'function') "
                    f"window.update_play_button_ui({json.dumps(bool(was_playing))});"
                )
            if hasattr(self.api, "media_controls"):
                self.api.media_controls.update_overlay(
                    (last or {}).get("Title", "Unknown"),
                    (last or {}).get("Artist", "Unknown"),
                    (last or {}).get("CoverArt"),
                )
        except Exception as exc:
            print(f" [Replace] current-track UI refresh failed: {exc}")

    def _refresh_ui(self, filename):
        try:
            self.api.send_song_list()
        except Exception as exc:
            print(f" [Replace] song list refresh failed: {exc}")
        try:
            meta = self.api.metadata.get_song_metadata(
                os.path.join(settings.path, filename), filename, include_cover=True
            )
            if getattr(self.api, "_window", None):
                self.api._window.evaluate_js(
                    "if (typeof window.update_song_row_ui === 'function') "
                    f"window.update_song_row_ui({json.dumps(filename)}, {json.dumps(meta)});"
                )
        except Exception:
            pass

    def _auto_push(self, filename):
        if sync_backend() != "api":
            return False, None
        try:
            ApiSyncClient(self.api.db_path, api=self.api).push_replacement(filename)
            return True, None
        except Exception as exc:
            print(f" [Replace] auto-push failed: {exc}")
            return False, str(exc)

    def _emit_progress(self, percent, text):
        window = getattr(self.api, "_window", None)
        if not window:
            return
        try:
            window.evaluate_js(
                "if (window.ReplaceSong && window.ReplaceSong.onProgress) "
                f"window.ReplaceSong.onProgress({float(percent)}, {json.dumps(str(text))});"
            )
        except Exception:
            pass

    def _client(self):
        try:
            session = get_auth_session(self.api.db_path)
            if session.configured():
                return session.api_client(timeout=20)
        except Exception:
            pass
        try:
            base, key = get_api_config(self.api.db_path)
            if base and key:
                return HathorApi(base, key, timeout=20)
        except Exception:
            pass
        return None


def _pick(data, *names, default=None):
    if not isinstance(data, dict):
        return default
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return default
