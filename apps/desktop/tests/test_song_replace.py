import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1

import settings

# song_replace imports pygame at module import. Keep the lazy-import test in
# this suite independent of an installed/initialised mixer.
_had_pygame = "pygame" in sys.modules
if not _had_pygame:
    _pygame = types.ModuleType("pygame")
    _mixer = types.ModuleType("pygame.mixer")
    _mixer.music = types.SimpleNamespace(stop=lambda: None, unload=lambda: None)
    _pygame.mixer = _mixer
    sys.modules["pygame"] = _pygame
    sys.modules["pygame.mixer"] = _mixer

from services.song_replace import SongReplaceService  # noqa: E402

if not _had_pygame:
    sys.modules.pop("pygame.mixer", None)
    sys.modules.pop("pygame", None)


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
            """
        )


def _tag_file(path):
    open(path, "wb").write(b"\xff\xfb\x90\x00" + b"\x00" * 800)
    tags = ID3()
    tags.add(TIT2(encoding=3, text=["Old Title"]))
    tags.add(TPE1(encoding=3, text=["Old Artist"]))
    tags.add(TALB(encoding=3, text=["Old Album"]))
    tags.add(TDRC(encoding=3, text=["1999"]))
    tags.add(TCON(encoding=3, text=["Rock"]))
    tags.add(APIC(encoding=3, mime="image/png", type=3, desc="Cover",
                 data=b"\x89PNG\r\n\x1a\nold-cover"))
    tags.save(path, v2_version=3)


class _FakePlayback:
    def get_current_pos(self):
        return 0.0

    def _cancel_crossfade(self):
        pass


class _FakeMetadata:
    def get_song_metadata(self, path, name, include_cover=False):
        return {
            "File": name,
            "Title": "Old Title",
            "Artist": "Old Artist",
            "Album": "Old Album",
            "Year": "1999",
            "Duration": 12.0,
            "CoverArt": "data:image/png;base64,b2xk",
        }


class _FakeDownloader:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def download_song(self, url, progress_callback=None, dest_path=None,
                      skip_metadata=False):
        self.calls.append((url, dest_path, skip_metadata))
        if self.fail:
            return "Download failed: test"
        path = os.path.join(dest_path, "new-source.mp3")
        open(path, "wb").write(b"\xff\xfb\x91\x00" + b"\x01" * 900)
        if progress_callback:
            progress_callback({"status": "finished_all"})
        return {
            "status": "success",
            "filename": "new-source.mp3",
            "source_url": "https://www.youtube.com/watch?v=new",
        }


class _FakeApi:
    def __init__(self, db_path, downloader):
        self.db_path = db_path
        self.downloader = downloader
        self.metadata = _FakeMetadata()
        self.playback = _FakePlayback()
        self.last_song = {}
        self.playing = False
        self._window = None
        self.song_replace = SongReplaceService(self)

    def send_song_list(self):
        pass


class SongReplaceServiceTests(unittest.TestCase):
    def test_replace_swaps_bytes_and_preserves_tags_and_date(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "path", tmp):
            db = str(Path(tmp) / "music.db")
            _make_db(db)
            old = os.path.join(tmp, "track.mp3")
            _tag_file(old)
            with closing(sqlite3.connect(db)) as conn:
                conn.execute(
                    "INSERT INTO Songs "
                    "(file, downloaded_link, title, date_download, artist, loudness_db) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("track.mp3", "https://youtu.be/old", "Old Title",
                     "2020-01-02 03:04:05", "Old Artist", 12.5),
                )
                conn.commit()

            api = _FakeApi(db, _FakeDownloader())
            with patch("services.song_replace.sync_backend", return_value="none"):
                result = api.song_replace.replace(
                    {"File": "track.mp3", "Title": "Old Title"},
                    {"url": "https://www.youtube.com/watch?v=new"},
                )

            self.assertTrue(result["ok"], result)
            self.assertFalse(result["pushed"])
            tags = ID3(old)
            self.assertEqual(str(tags.get("TIT2")), "Old Title")
            self.assertEqual(str(tags.get("TPE1")), "Old Artist")
            self.assertEqual(str(tags.get("TALB")), "Old Album")
            self.assertEqual(str(tags.get("TCON")), "Rock")
            self.assertEqual(len(tags.getall("APIC")), 1)
            self.assertNotEqual(os.path.getsize(old), 0)

            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute(
                    "SELECT downloaded_link, date_download, loudness_db "
                    "FROM Songs WHERE file = ?", ("track.mp3",)
                ).fetchone()
                pending = conn.execute(
                    "SELECT file FROM Song_Replace_Pending"
                ).fetchall()
            self.assertEqual(row[0], "https://www.youtube.com/watch?v=new")
            self.assertEqual(row[1], "2020-01-02 03:04:05")
            self.assertIsNone(row[2])
            self.assertEqual(pending, [("track.mp3",)])

            api.downloader.calls.clear()

    def test_failed_download_leaves_original_and_link_untouched(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "path", tmp):
            db = str(Path(tmp) / "music.db")
            _make_db(db)
            old = os.path.join(tmp, "track.mp3")
            _tag_file(old)
            before = open(old, "rb").read()
            with closing(sqlite3.connect(db)) as conn:
                conn.execute(
                    "INSERT INTO Songs "
                    "(file, downloaded_link, title, date_download, artist) "
                    "VALUES (?, ?, ?, ?, ?)",
                    ("track.mp3", "https://youtu.be/old", "Old Title",
                     "2020-01-02 03:04:05", "Old Artist"),
                )
                conn.commit()

            api = _FakeApi(db, _FakeDownloader(fail=True))
            with patch("services.song_replace.sync_backend", return_value="none"):
                result = api.song_replace.replace(
                    {"File": "track.mp3", "Title": "Old Title"},
                    {"url": "https://www.youtube.com/watch?v=new"},
                )

            self.assertFalse(result["ok"])
            self.assertEqual(open(old, "rb").read(), before)
            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute(
                    "SELECT downloaded_link FROM Songs WHERE file = ?", ("track.mp3",)
                ).fetchone()
                pending = conn.execute(
                    "SELECT COUNT(*) FROM Song_Replace_Pending"
                ).fetchone()[0]
            self.assertEqual(row[0], "https://youtu.be/old")
            self.assertEqual(pending, 0)


if __name__ == "__main__":
    unittest.main()
