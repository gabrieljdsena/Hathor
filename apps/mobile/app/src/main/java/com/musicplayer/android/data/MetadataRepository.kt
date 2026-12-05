package com.musicplayer.android.data

import android.content.Context
import android.media.MediaMetadataRetriever
import android.os.SystemClock
import android.util.Log
import com.musicplayer.android.data.local.AppDatabase
import com.musicplayer.android.data.local.MetadataCacheEntity
import com.musicplayer.android.data.local.SyncDeletionEntity
import com.musicplayer.android.engine.DownloadEngine
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.jaudiotagger.audio.AudioFileIO
import org.jaudiotagger.tag.FieldKey
import org.jaudiotagger.tag.images.ArtworkFactory
import java.io.File

/**
 * Port of desktop `MetadataManager` (services/metadata.py, mutagen-based).
 *
 * Read path: framework MediaMetadataRetriever (no dep, same fields: title /
 * artist / album / year / duration + embedded picture), with the same defaults
 * desktop uses ('Unknown', filename minus .mp3, duration 0, no cover).
 *
 * Write path: jaudiotagger-android (Android fork — stock needs API 26+ nio),
 * TIT2/TPE1/TALB/TDRC + APIC equivalents, v2.3-style save via commit().
 * Room Songs title/artist updated too, like desktop's DB update.
 *
 * Delete path: stop-n/a (no player yet), remove file, delete the same four
 * local rows, record the same three tombstones.
 */
class MetadataRepository(context: Context, val engine: DownloadEngine) {

    private val appContext = context.applicationContext
    private val db = AppDatabase.get(appContext)
    private val metaCacheDao = db.metadataCacheDao()

    private val _library = MutableStateFlow<List<SongMeta>>(emptyList())
    val library: StateFlow<List<SongMeta>> = _library.asStateFlow()

    private val _status = MutableStateFlow<String?>(null)
    val status: StateFlow<String?> = _status.asStateFlow()

    // Small in-memory cover caches, both bounded by BYTES (the old
    // count-capped map could hold 64 full-size images; thumbs decode sampled).
    private val coverCache = object : android.util.LruCache<String, ByteArray>(8 * 1024) {
        override fun sizeOf(key: String, value: ByteArray): Int = value.size / 1024
    }
    private val artCache = object : android.util.LruCache<String, android.graphics.Bitmap>(24 * 1024) {
        override fun sizeOf(key: String, value: android.graphics.Bitmap): Int = value.byteCount / 1024
    }

    // Tag cache: refreshLibrary() used to re-open EVERY mp3 with
    // MediaMetadataRetriever on each call (launch, pull-refresh, every edit,
    // every download batch) — the main battery/CPU drain on big libraries.
    // Entries are keyed by ABSOLUTE PATH (songs and podcasts are separate
    // libraries; same-named files must never collide) and validated by
    // lastModified+length, so a refresh only pays for new/changed files.
    private data class CacheEntry(val lastModified: Long, val length: Long, val meta: SongMeta)
    private val metaCache = mutableMapOf<String, CacheEntry>()

    private fun com.musicplayer.android.data.local.MetadataCacheEntity.toSongMeta(): SongMeta =
        SongMeta(
            file = File(path).name,
            title = title,
            artist = artist,
            album = album,
            year = year,
            durationSec = durationSec,
            dateDownload = null,
            hasCover = hasCover
        )

    private fun SongMeta.toCacheEntity(path: String, lastModified: Long, length: Long) =
        com.musicplayer.android.data.local.MetadataCacheEntity(
            path = path,
            lastModified = lastModified,
            fileLength = length,
            title = title,
            artist = artist,
            album = album,
            year = year,
            durationSec = durationSec,
            hasCover = hasCover
        )
    private val refreshMutex = Mutex()
    private var lastRefreshElapsed = 0L
    private var lastRefreshDir: String? = null

    /**
     * Mirror of send_song_list(): mp3s on disk + tags + Room date_download.
     * Incremental: unchanged files are served from [metaCache], so repeated
     * refreshes cost a directory listing, not N retriever opens.
     *
     * Concurrent callers share one scan: callers that only need a recent
     * snapshot should use [refreshLibraryIfStale], which becomes a no-op while
     * another refresh is in flight or just finished.
     */
    suspend fun refreshLibrary(force: Boolean = true, maxAgeMs: Long = REFRESH_TTL_MS) =
        withContext(Dispatchers.IO) {
        // Screen mounts use the stale check; never make them queue behind a
        // full startup scan. The StateFlow will fill in when that scan lands.
        if (!force && refreshMutex.isLocked) return@withContext
        refreshMutex.withLock {
            val outDir = engine.outputDir()
            val startedAt = SystemClock.elapsedRealtime()
            if (!force &&
                lastRefreshDir == outDir.absolutePath &&
                startedAt - lastRefreshElapsed <= maxAgeMs
            ) {
                return@withLock
            }
            val files = outDir.listFiles { f ->
                f.isFile && f.extension.equals("mp3", ignoreCase = true)
            }?.sortedBy { it.name } ?: emptyList()
            val prefix = outDir.absolutePath
            // Hydrate the in-memory cache from Room once per scan so unchanged
            // files never open MediaMetadataRetriever again after a restart.
            val persisted = try {
                metaCacheDao.getAll().associateBy { it.path }
            } catch (e: Exception) {
                Log.w(TAG, "metadata cache read failed: ${e.message}")
                emptyMap()
            }
            synchronized(metaCache) {
                persisted.forEach { (path, entry) ->
                    if (path.startsWith(prefix) && !metaCache.containsKey(path)) {
                        metaCache[path] = CacheEntry(
                            entry.lastModified,
                            entry.fileLength,
                            entry.toSongMeta()
                        )
                    }
                }
            }
            val dates = db.songDao().getAll().associate { it.file to it.dateDownload }
            // Paint the last known library immediately (Room cache, no file
            // opens). The scan below validates it in the background; without
            // this the first UI frame after launch can look empty for the
            // duration of a large library scan.
            if (_library.value.isEmpty() && persisted.isNotEmpty()) {
                val cachedSnapshot = persisted.values.asSequence()
                    .filter { it.path.startsWith(prefix) }
                    .map { entry ->
                        val meta = entry.toSongMeta()
                        meta.copy(dateDownload = dates[meta.file])
                    }
                    .sortedBy { it.file }
                    .toList()
                if (cachedSnapshot.isNotEmpty()) _library.value = cachedSnapshot
            }
            // First scan after install/migration still has to open every file.
            // A small worker pool keeps a large library from being serialized
            // behind one MediaMetadataRetriever at a time. Publish in small
            // chunks so the first rows appear immediately instead of waiting
            // for a 1000-file scan to finish under a spinner.
            val gate = Semaphore(PARALLEL_METADATA_READS)
            val hadSnapshot = _library.value.isNotEmpty()
            val scanned = ArrayList<Pair<SongMeta, MetadataCacheEntity?>>(files.size)
            for (chunk in files.chunked(50)) {
                val part = coroutineScope {
                    chunk.map { f ->
                        async(Dispatchers.IO) {
                            gate.withPermit {
                                val lm = f.lastModified()
                                val len = f.length()
                                val cached = synchronized(metaCache) { metaCache[f.absolutePath] }
                                if (cached != null && cached.lastModified == lm && cached.length == len) {
                                    cached.meta.copy(dateDownload = dates[f.name]) to null
                                } else {
                                    val m = readMeta(f).copy(dateDownload = dates[f.name])
                                    // Cache without the DB date (it can change w/o file change).
                                    val metaOnly = m.copy(dateDownload = null)
                                    synchronized(metaCache) {
                                        metaCache[f.absolutePath] = CacheEntry(lm, len, metaOnly)
                                    }
                                    m to metaOnly.toCacheEntity(f.absolutePath, lm, len)
                                }
                            }
                        }
                    }.awaitAll()
                }
                scanned += part
                if (!hadSnapshot) {
                    _library.value = scanned.map { it.first }.sortedBy { it.file }
                }
            }
            val fresh = scanned.map { it.first }
            val updates = scanned.mapNotNull { it.second }
            val liveKeys = fresh.map { File(outDir, it.file).absolutePath }.toSet()
            try {
                if (updates.isNotEmpty()) metaCacheDao.putAll(updates)
                val stale = persisted.values
                    .filter { it.path.startsWith(prefix) && it.path !in liveKeys }
                    .map { it.path }
                stale.chunked(500).forEach { metaCacheDao.deletePaths(it) }
            } catch (e: Exception) {
                Log.w(TAG, "metadata cache write failed: ${e.message}")
            }
            synchronized(metaCache) {
                // Only evict THIS library's stale keys (never another dir's).
                metaCache.keys.retainAll { k -> !k.startsWith(prefix) || k in liveKeys }
            }
            _library.value = fresh
            lastRefreshElapsed = SystemClock.elapsedRealtime()
            lastRefreshDir = prefix
            Log.i(
                TAG,
                "refreshLibrary: ${fresh.size} files, ${updates.size} parsed, " +
                    "${SystemClock.elapsedRealtime() - startedAt} ms"
            )
        }
    }

    /** Refresh only when no recent scan exists for the current folder. */
    suspend fun refreshLibraryIfStale(maxAgeMs: Long = REFRESH_TTL_MS) {
        refreshLibrary(force = false, maxAgeMs = maxAgeMs)
    }

    /**
     * Single-file metadata, cache-first. History/playlist screens used to call
     * readMeta() per row (another full retriever sweep per screen open);
     * this shares the library cache instead.
     */
    suspend fun metaFor(musicDir: File, fileName: String): SongMeta = withContext(Dispatchers.IO) {
        val f = File(musicDir, fileName)
        if (f.exists()) {
            val lm = f.lastModified()
            val len = f.length()
            synchronized(metaCache) { metaCache[f.absolutePath] }
                ?.takeIf { it.lastModified == lm && it.length == len }
                ?.let { return@withContext it.meta }
            val m = readMeta(f)
            synchronized(metaCache) { metaCache[f.absolutePath] = CacheEntry(lm, len, m) }
            m
        } else {
            SongMeta(fileName, fileName, "Unknown", "Unknown", "Unknown", 0L, null, false)
        }
    }

    /** Drop cached entries for a file name in BOTH libraries. */
    fun invalidateCache(fileName: String) {
        synchronized(metaCache) {
            metaCache.remove(File(engine.outputDir(), fileName).absolutePath)
            try {
                metaCache.remove(File(engine.podcastsDir(), fileName).absolutePath)
            } catch (_: Exception) {
            }
        }
    }

    /**
     * Display title for a file name: strip a leading YouTube-id prefix
     * (id_title.mp3 naming stays on disk for desktop parity; only display
     * is cleaned) and undo restrictfilenames' underscore joins.
     */
    fun fallbackTitle(fileName: String): String {
        val base = File(fileName).nameWithoutExtension
        return base
            .replace(Regex("^[A-Za-z0-9_-]{11}_"), "")
            .replace('_', ' ')
            .replace(Regex("\\s+"), " ")
            .trim()
            .ifBlank { base }
    }

    /** File overload of [metaFor], for callers that already hold a File. */
    suspend fun metaFor(file: File): SongMeta =
        metaFor(file.parentFile ?: engine.outputDir(), file.name)

    fun readMeta(file: File): SongMeta {
        var title = fallbackTitle(file.name)
        var artist = "Unknown"
        var album = "Unknown"
        var year = "Unknown"
        var durationSec = 0L
        val retriever = MediaMetadataRetriever()
        try {
            retriever.setDataSource(file.absolutePath)
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_TITLE)?.takeIf { it.isNotBlank() }?.let { title = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ARTIST)?.takeIf { it.isNotBlank() }?.let { artist = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ALBUM)?.takeIf { it.isNotBlank() }?.let { album = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_YEAR)?.takeIf { it.isNotBlank() }?.let { year = it }
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()?.let { durationSec = it / 1000 }
            // Cover existence is resolved lazily by coverArtFor(); reading
            // embeddedPicture here decoded full artwork for every file.
        } catch (e: Exception) {
            Log.w(TAG, "Failed to load metadata for ${file.name}: ${e.message}")
        } finally {
            // MediaMetadataRetriever is not AutoCloseable on API < 29.
            try {
                retriever.release()
            } catch (_: Exception) {
            }
        }
        return SongMeta(
            file.name,
            title,
            artist,
            album,
            year,
            durationSec,
            dateDownload = null,
            hasCover = false
        )
    }

    /** Embedded picture bytes for a row (cached); null when absent/unreadable. */
    suspend fun coverBytes(fileName: String): ByteArray? =
        coverBytesFor(File(engine.outputDir(), fileName))

    /**
     * File-based cover bytes (every queue item carries its library flag and
     * resolves to the correct folder: songs vs podcasts). Cache is keyed by
     * absolute path so same-named files in both libraries never collide.
     */
    suspend fun coverBytesFor(file: File): ByteArray? = withContext(Dispatchers.IO) {
        val key = file.absolutePath
        synchronized(coverCache) { coverCache.get(key) }?.let { return@withContext it }
        val retriever = MediaMetadataRetriever()
        try {
            retriever.setDataSource(file.absolutePath)
            val pic = retriever.embeddedPicture
            if (pic != null) {
                synchronized(coverCache) { coverCache.put(key, pic) }
            }
            return@withContext pic
        } catch (e: Exception) {
            Log.w(TAG, "No cover for ${file.name}: ${e.message}")
            return@withContext null
        } finally {
            try {
                retriever.release()
            } catch (_: Exception) {
            }
        }
    }

    /**
     * Display-ready cover, downsampled to maxWidthPx (bounds-first decode)
     * and cached by file+size. All list/notification/cover UI must use this
     * instead of decoding raw bytes at full resolution.
     */
    suspend fun coverArt(fileName: String, maxWidthPx: Int): android.graphics.Bitmap? =
        coverArtFor(File(engine.outputDir(), fileName), maxWidthPx)

    /**
     * File-based cover (songs folder vs podcasts folder resolved by the
     * caller from the item's library flag).
     */
    suspend fun coverArtFor(file: File, maxWidthPx: Int): android.graphics.Bitmap? =
        withContext(Dispatchers.IO) {
            val key = "${file.absolutePath}@$maxWidthPx"
            synchronized(artCache) { artCache.get(key) }?.let { return@withContext it }
            val bytes = coverBytesFor(file) ?: return@withContext null
            // A flaky decode must never break playback or saves: log-and-continue.
            val bmp = try {
                com.musicplayer.android.ui.ImageLoader.decodeSampled(bytes, maxWidthPx)
            } catch (e: Exception) {
                Log.w(TAG, "cover decode failed for ${file.name}: ${e.message}")
                null
            } ?: return@withContext null
            synchronized(artCache) { artCache.put(key, bmp) }
            bmp
        }

    /** Cover resolved to the correct folder from the song's library flag. */
    suspend fun coverForSong(song: SongMeta, maxWidthPx: Int): android.graphics.Bitmap? {
        val dir = if (song.isPodcast) engine.podcastsDir() else engine.outputDir()
        return coverArtFor(File(dir, song.file), maxWidthPx)
    }

    /** Genre tag for the replacement path (not part of SongMeta). */
    suspend fun genreFor(file: File): String? = withContext(Dispatchers.IO) {
        try {
            AudioFileIO.read(file).tag?.getFirst(FieldKey.GENRE)
                ?.trim()?.takeIf { it.isNotEmpty() }
        } catch (e: Exception) {
            Log.w(TAG, "genre read failed for ${file.name}: ${e.message}")
            null
        }
    }

    /**
     * Mirror of update_song_metadata(): write tags, optionally drop the cover,
     * update Room title/artist. Returns true on success, false with status set.
     * (Desktop also reloads the player when editing the current song — no
     * player exists yet on Android; that wires in with the playback phase.)
     */
    /**
     * Mirror of update_song_metadata(): write tags, optionally drop the cover,
     * update the owning table (Songs or Podcasts). Edit Info writes tags to
     * the podcast folder + Podcasts table when [isPodcast] is set.
     */
    suspend fun updateMeta(
        fileName: String,
        title: String,
        artist: String,
        album: String,
        year: String,
        removeCover: Boolean,
        genre: String? = null,
        isPodcast: Boolean = false
    ): Boolean = withContext(Dispatchers.IO) {
        try {
            val dir = if (isPodcast) engine.podcastsDir() else engine.outputDir()
            val target = File(dir, fileName)
            if (!target.exists()) {
                _status.value = "File not found: $fileName"
                return@withContext false
            }
            val audio = AudioFileIO.read(target)
            val tag = audio.tagOrCreateAndSetDefault
            tag.setField(FieldKey.TITLE, title)
            tag.setField(FieldKey.ARTIST, artist)
            tag.setField(FieldKey.ALBUM, album)
            tag.setField(FieldKey.YEAR, year)
            if (!genre.isNullOrBlank()) {
                tag.setField(FieldKey.GENRE, genre)
            }
            if (removeCover) {
                tag.deleteArtworkField()
            }
            audio.commit()
            if (removeCover) {
                synchronized(coverCache) { coverCache.remove(target.absolutePath) }
            }
            if (isPodcast) db.podcastDao().updateTitleArtist(fileName, title, artist)
            else db.songDao().updateTitleArtist(fileName, title, artist)
            _status.value = "Saved: $title"
            invalidateCache(fileName)
            if (!isPodcast) refreshLibrary()
            true
        } catch (e: Exception) {
            Log.e(TAG, "Error updating metadata for $fileName", e)
            _status.value = "Save failed: ${e.message}"
            false
        }
    }

    /** Replace the embedded cover with raw image bytes (jpeg/png). */
    suspend fun setCoverBytes(
        fileName: String,
        image: ByteArray,
        mime: String,
        isPodcast: Boolean = false
    ): Boolean =
        withContext(Dispatchers.IO) {
            try {
                val dir = if (isPodcast) engine.podcastsDir() else engine.outputDir()
                val target = File(dir, fileName)
                if (!target.exists()) {
                    _status.value = "File not found: $fileName"
                    return@withContext false
                }
                val audio = AudioFileIO.read(target)
                val tag = audio.tagOrCreateAndSetDefault
                tag.deleteArtworkField()
                // ArtworkFactory only takes files, so stage the bytes (cacheDir, deleted after).
                val tmp = File.createTempFile("cover", ".img", appContext.cacheDir)
                try {
                    tmp.writeBytes(image)
                    tag.setField(ArtworkFactory.createArtworkFromFile(tmp))
                } finally {
                    tmp.delete()
                }
                audio.commit()
                synchronized(coverCache) { coverCache.put(target.absolutePath, image) }
                _status.value = "Cover updated"
                invalidateCache(fileName)
                if (!isPodcast) refreshLibrary()
                true
            } catch (e: Exception) {
                Log.e(TAG, "Error setting cover for $fileName", e)
                _status.value = "Cover update failed: ${e.message}"
                false
            }
        }

    /**
     * Single-commit variant of updateMeta()+setCoverBytes() for the download
     * auto-tagger: tags + cover land in ONE jaudiotagger read/commit cycle
     * (each commit rewrites the whole file) and ONE library refresh, instead
     * of two full MP3 rewrites back to back.
     */
    suspend fun updateMetaWithCover(
        fileName: String,
        title: String,
        artist: String,
        album: String,
        year: String,
        genre: String?,
        cover: ByteArray?,
        // Replacement path: the old file had no cover/genre, so the new
        // source's values must be cleared rather than left in place.
        removeCover: Boolean = false
    ): Boolean = withContext(Dispatchers.IO) {
        try {
            val target = File(engine.outputDir(), fileName)
            if (!target.exists()) {
                _status.value = "File not found: $fileName"
                return@withContext false
            }
            val audio = AudioFileIO.read(target)
            val tag = audio.tagOrCreateAndSetDefault
            tag.setField(FieldKey.TITLE, title)
            tag.setField(FieldKey.ARTIST, artist)
            tag.setField(FieldKey.ALBUM, album)
            tag.setField(FieldKey.YEAR, year)
            if (genre != null) {
                if (genre.isBlank()) tag.deleteField(FieldKey.GENRE)
                else tag.setField(FieldKey.GENRE, genre)
            }
            if (cover != null) {
                tag.deleteArtworkField()
                // ArtworkFactory only takes files, so stage the bytes (cacheDir, deleted after).
                val tmp = File.createTempFile("cover", ".img", appContext.cacheDir)
                try {
                    tmp.writeBytes(cover)
                    tag.setField(ArtworkFactory.createArtworkFromFile(tmp))
                } finally {
                    tmp.delete()
                }
            } else if (removeCover) {
                tag.deleteArtworkField()
            }
            audio.commit()
            synchronized(coverCache) {
                if (cover != null) coverCache.put(target.absolutePath, cover)
            }
            db.songDao().updateTitleArtist(fileName, title, artist)
            _status.value = "Saved: $title"
            invalidateCache(fileName)
            refreshLibrary()
            true
        } catch (e: Exception) {
            Log.e(TAG, "Error updating metadata for $fileName", e)
            _status.value = "Save failed: ${e.message}"
            false
        }
    }

    /** Mirror of delete_song(): remove file + the same four local rows + tombstones. */
    suspend fun deleteSong(fileName: String): Boolean = withContext(Dispatchers.IO) {
        try {
            val target = File(engine.outputDir(), fileName)
            if (target.exists() && !target.delete()) {
                _status.value = "Could not delete file: $fileName"
                return@withContext false
            }
            val dao = db.songDao()
            dao.deleteLinks(fileName)
            dao.deleteLyrics(fileName)
            dao.deleteHistory(fileName)
            dao.deleteSong(fileName)
            dao.recordDeletion(SyncDeletionEntity(tableName = "songs", rowKey = fileName))
            dao.recordDeletion(SyncDeletionEntity(tableName = "lyrics", rowKey = fileName))
            dao.recordDeletion(SyncDeletionEntity(tableName = "music_history", rowKey = fileName))
            synchronized(coverCache) { coverCache.remove(target.absolutePath) }
            _status.value = "Deleted: $fileName"
            invalidateCache(fileName)
            refreshLibrary()
            true
        } catch (e: Exception) {
            Log.e(TAG, "Error deleting $fileName", e)
            _status.value = "Delete failed: ${e.message}"
            false
        }
    }

    fun clearStatus() {
        _status.value = null
    }

    companion object {
        private const val TAG = "MetadataRepository"
        const val REFRESH_TTL_MS = 30_000L
        private const val PARALLEL_METADATA_READS = 4
    }
}
