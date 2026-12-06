import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import settings

import sys
import types

_had_pygame = "pygame" in sys.modules
if not _had_pygame:
    _pygame = types.ModuleType("pygame")
    _mixer = types.ModuleType("pygame.mixer")
    _mixer.music = types.SimpleNamespace(stop=lambda: None, unload=lambda: None)
    _pygame.mixer = _mixer
    sys.modules["pygame"] = _pygame
    sys.modules["pygame.mixer"] = _mixer

from services.api_sync import (
    ApiSyncClient,
    decide_song_sync_action,
)
from services.hathor_api import HathorApi
from services.song_replace import SongReplaceService
from tests.support import FakeHathorServer

if not _had_pygame:
    sys.modules.pop("pygame.mixer", None)
    sys.modules.pop("pygame", None)


class _FakeSession:
    def __init__(self, base_url):
        self.base_url = base_url

    def configured(self):
        return True

    def view(self):
        return {"url": self.base_url}

    def api_client(self, timeout=30):
        return HathorApi(self.base_url, "hth_secret", timeout=timeout)


def _make_db(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            """
            CREATE TABLE Songs (
                file varchar(255) PRIMARY KEY,
                downloaded_link varchar(255),
                title varchar(255) NOT NULL,
                date_download datetime,
                artist varchar(255),
                loudness_db real
            );
            CREATE TABLE Song_Replace_Pending (
                file varchar(255) PRIMARY KEY,
                created_at datetime default CURRENT_TIMESTAMP
            );
            CREATE TABLE Sync_Deletions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                table_name varchar(255) NOT NULL,
                row_key varchar(255) NOT NULL,
                deleted_at datetime default CURRENT_TIMESTAMP
            );
            """
        )


class ReplacementDecisionTests(unittest.TestCase):
    def test_pending_local_replacement_wins(self):
        self.assertEqual(
            decide_song_sync_action(
                True, "https://youtu.be/local", "https://youtu.be/remote", True
            ),
            "keep_local_pending",
        )

    def test_new_remote_song_is_inserted(self):
        self.assertEqual(
            decide_song_sync_action(
                False, None, "https://youtu.be/remote", False
            ),
            "insert",
        )

    def test_changed_remote_link_wins(self):
        self.assertEqual(
            decide_song_sync_action(
                True, "https://youtu.be/old", "https://youtu.be/new", False
            ),
            "remote_replacement",
        )
        self.assertEqual(
            decide_song_sync_action(True, None, "https://youtu.be/new", False),
            "remote_replacement",
        )

    def test_same_link_only_fills_missing_bytes(self):
        self.assertEqual(
            decide_song_sync_action(
                True, "https://youtu.be/same", " https://youtu.be/same ", False
            ),
            "download_if_missing",
        )
        self.assertEqual(
            decide_song_sync_action(
                True, "https://youtu.be/local", "", False
            ),
            "download_if_missing",
        )


class PendingReplacementSyncTests(unittest.TestCase):
    def test_find_replacements_skips_pending_local_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "path", tmp):
            db = str(Path(tmp) / "music.db")
            _make_db(db)
            with closing(sqlite3.connect(db)) as conn:
                conn.execute(
                    "INSERT INTO Songs (file, downloaded_link, title, artist) "
                    "VALUES (?, ?, ?, ?)",
                    ("track.mp3", "https://youtu.be/old", "Track", "Artist"),
                )
                conn.execute(
                    "INSERT INTO Song_Replace_Pending (file) VALUES (?)",
                    ("track.mp3",),
                )
                conn.commit()
                client = ApiSyncClient.__new__(ApiSyncClient)
                remote = [{
                    "file": "track.mp3",
                    "downloaded_link": "https://youtu.be/new",
                }]
                pending = client._pending_replacements(conn)
                self.assertEqual(pending, {"track.mp3"})
                self.assertEqual(
                    client._find_replacements(conn, remote, pending), []
                )
                self.assertEqual(
                    client._find_replacements(conn, remote, set()),
                    [{
                        "file": "track.mp3",
                        "downloaded_link": "https://youtu.be/new",
                        "exists": False,
                    }],
                )

    def test_push_replacement_uploads_bytes_then_imports_and_clears_marker(self):
        with FakeHathorServer() as server, tempfile.TemporaryDirectory() as tmp, \
                patch.object(settings, "path", tmp):
            db = str(Path(tmp) / "music.db")
            _make_db(db)
            path = os.path.join(tmp, "track.mp3")
            open(path, "wb").write(b"new audio bytes")
            with closing(sqlite3.connect(db)) as conn:
                conn.execute(
                    "INSERT INTO Songs "
                    "(file, downloaded_link, title, date_download, artist) "
                    "VALUES (?, ?, ?, ?, ?)",
                    ("track.mp3", "https://youtu.be/new", "Track",
                     "2026-12-05 12:00:00", "Artist"),
                )
                conn.execute(
                    "INSERT INTO Song_Replace_Pending (file) VALUES (?)",
                    ("track.mp3",),
                )
                conn.commit()

            server.add("PUT", "/api/v1/sync/files/track.mp3",
                       json_body={"file": "track.mp3"})
            server.add("POST", "/api/v1/sync/import", json_body={"summary": {}})
            with patch("services.api_sync.get_auth_session",
                       return_value=_FakeSession(server.base_url)):
                client = ApiSyncClient(db)
                self.assertTrue(client.push_replacement("track.mp3"))

            self.assertEqual(
                [r["method"] for r in server.requests[-2:]], ["PUT", "POST"]
            )
            body = json.loads(server.requests[-1]["body"])
            self.assertEqual(
                body["Songs"][0]["DownloadedLink"],
                "https://youtu.be/new",
            )
            with closing(sqlite3.connect(db)) as conn:
                self.assertIsNone(
                    conn.execute(
                        "SELECT 1 FROM Song_Replace_Pending WHERE file = 'track.mp3'"
                    ).fetchone()
                )


class _TagMetadata:
    def get_song_metadata(self, path, name, include_cover=False):
        return {"File": name, "Title": "Old Title", "Artist": "Old Artist",
                "Album": "Old Album", "Year": "1999", "Duration": 5.0}


class _TagPlayback:
    def get_current_pos(self):
        return 0.0

    def _cancel_crossfade(self):
        pass


class _PullApi:
    def __init__(self, db_path):
        self.db_path = db_path
        self.metadata = _TagMetadata()
        self.playback = _TagPlayback()
        self.last_song = {}
        self.playing = False
        self._window = None
        self.song_replace = SongReplaceService(self)

    def send_song_list(self):
        pass


def _tag_track(path):
    from mutagen.id3 import ID3, TCON, TIT2, TPE1
    open(path, "wb").write(b"\xff\xfb\x90\x00" + b"\x00" * 800)
    tags = ID3()
    tags.add(TIT2(encoding=3, text=["Old Title"]))
    tags.add(TPE1(encoding=3, text=["Old Artist"]))
    tags.add(TCON(encoding=3, text=["Rock"]))
    tags.save(path, v2_version=3)


class PullReplacementTests(unittest.TestCase):
    def test_pull_applies_changed_remote_link_and_preserves_tags(self):
        with FakeHathorServer() as server, tempfile.TemporaryDirectory() as tmp, \
                patch.object(settings, "path", tmp):
            db = str(Path(tmp) / "music.db")
            _make_db(db)
            track = os.path.join(tmp, "track.mp3")
            _tag_track(track)
            with closing(sqlite3.connect(db)) as conn:
                conn.execute(
                    "INSERT INTO Songs (file, downloaded_link, title, artist) "
                    "VALUES (?, ?, ?, ?)",
                    ("track.mp3", "https://youtu.be/old", "Old Title", "Old Artist"),
                )
                conn.commit()

            server.add("GET", "/api/v1/sync/delta", json_body={
                "cursor": "next",
                "songs": [{
                    "file": "track.mp3",
                    "downloadedLink": "https://youtu.be/new",
                    "title": "Old Title",
                    "date_download": "2020-01-02T03:04:05Z",
                    "artist": "Old Artist",
                }],
            })
            server.add("GET", "/api/v1/sync/files/track.mp3",
                       body=b"new audio bytes", content_type="audio/mpeg")
            with patch("services.api_sync.get_auth_session",
                       return_value=_FakeSession(server.base_url)):
                client = ApiSyncClient(db, api=_PullApi(db))
                msg = client.pull_once("songs")

            self.assertIn("replacement", msg.lower())
            from mutagen.id3 import ID3
            tags = ID3(track)
            self.assertEqual(str(tags.get("TIT2")), "Old Title")
            self.assertEqual(str(tags.get("TPE1")), "Old Artist")
            with closing(sqlite3.connect(db)) as conn:
                link = conn.execute(
                    "SELECT downloaded_link FROM Songs WHERE file = 'track.mp3'"
                ).fetchone()[0]
            self.assertEqual(link, "https://youtu.be/new")
            self.assertTrue(
                (Path(tmp) / "sync_cursor_songs.txt").read_text().strip() == "next"
            )


if __name__ == "__main__":
    unittest.main()
