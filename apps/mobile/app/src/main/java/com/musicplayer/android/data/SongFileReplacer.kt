package com.musicplayer.android.data

import android.content.Context
import android.system.Os
import android.util.Log
import com.musicplayer.android.data.local.AppDatabase
import com.musicplayer.android.data.local.SongEntity
import com.musicplayer.android.engine.DownloadEngine
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.util.UUID

/**
 * Replaces the bytes of an existing song while preserving its identity and
 * metadata. The filename stays the same (it is the primary key referenced by
 * playlists, lyrics, history and queues); only the audio and the
 * Songs.downloaded_link column change.
 *
 * The old file is moved aside first, the new file is renamed into place, and
 * the old tags/cover are written onto the new audio. Any failure restores the
 * backup.
 */
class SongFileReplacer(
    private val context: Context,
    private val engine: DownloadEngine,
    private val metadata: MetadataRepository,
    private val db: AppDatabase,
) {
    suspend fun replace(
        oldFile: File,
        newFile: File,
        newLink: String,
        markPendingUpload: Boolean,
    ): Result<Unit> = withContext(Dispatchers.IO) {
        if (!oldFile.exists()) return@withContext Result.failure(
            IllegalStateException("Original file is missing: ${oldFile.name}")
        )
        if (!newFile.exists() || newFile.length() <= 0L) return@withContext Result.failure(
            IllegalStateException("Replacement download is empty.")
        )
        if (oldFile.absolutePath == newFile.absolutePath) return@withContext Result.failure(
            IllegalStateException("Replacement file is the original file.")
        )

        val oldRow = try {
            db.songDao().getByFile(oldFile.name)
        } catch (_: Exception) {
            null
        }
        val oldLink = oldRow?.downloadedLink
        val oldMeta = metadata.metaFor(oldFile)
        val oldCover = metadata.coverBytesFor(oldFile)
        val oldGenre = metadata.genreFor(oldFile)

        val workDir = File(engine.outputDir(), TMP_DIR).apply { mkdirs() }
        val backup = File(workDir, "backup-${UUID.randomUUID()}.mp3")
        var createdRow = false
        try {
            // Same filesystem: this is an atomic rename, not a copy.
            move(oldFile, backup)
            move(newFile, oldFile)

            val metaOk = metadata.updateMetaWithCover(
                fileName = oldFile.name,
                title = oldMeta.title,
                artist = oldMeta.artist,
                album = oldMeta.album,
                year = oldMeta.year,
                genre = oldGenre ?: "",
                cover = oldCover,
                removeCover = oldCover == null,
            )
            if (!metaOk) throw IllegalStateException("Could not preserve the original tags/cover.")

            if (oldRow == null) {
                // Library rows can be absent for manually copied/imported
                // files. Create one so the new link is persisted and sync
                // has a row to push.
                val inserted = db.songDao().insertIgnore(
                    SongEntity(
                        file = oldFile.name,
                        downloadedLink = newLink,
                        title = oldMeta.title,
                        dateDownload = oldMeta.dateDownload,
                        artist = oldMeta.artist,
                    )
                )
                createdRow = inserted != -1L
            }
            db.songDao().updateDownloadedLinkOnly(oldFile.name, newLink)
            if (markPendingUpload) SongReplacePending.mark(context, oldFile.name)
            backup.delete()
            Log.i(TAG, "Replaced ${oldFile.name} -> $newLink")
            Result.success(Unit)
        } catch (e: Exception) {
            Log.e(TAG, "Replace failed for ${oldFile.name}: ${e.message}", e)
            // Metadata writes may have happened before the link update; put
            // the original bytes back so the row and file never diverge.
            try {
                // rename(2) replaces the destination atomically, so this
                // restores the backup whether or not the swap happened.
                if (backup.exists()) move(backup, oldFile)
                if (newFile.exists() && newFile.absolutePath != oldFile.absolutePath) {
                    newFile.delete()
                }
                if (createdRow) {
                    db.songDao().deleteSong(oldFile.name)
                } else {
                    db.songDao().updateDownloadedLinkOnly(oldFile.name, oldLink)
                }
                metadata.invalidateCache(oldFile.name)
                metadata.refreshLibrary()
            } catch (restore: Exception) {
                Log.e(TAG, "Restore failed for ${oldFile.name}: ${restore.message}", restore)
            }
            Result.failure(IllegalStateException(e.message ?: "Replacement failed."))
        } finally {
            if (backup.exists() && backup.length() == 0L) backup.delete()
        }
    }

    private fun move(from: File, to: File) {
        Os.rename(from.absolutePath, to.absolutePath)
    }

    companion object {
        private const val TAG = "SongFileReplacer"
        const val TMP_DIR = ".replace-tmp"
    }
}
