package com.musicplayer.android.data

import android.content.Context
import android.util.Log
import com.musicplayer.android.data.api.SyncConfig
import com.musicplayer.android.data.local.AppDatabase
import com.musicplayer.android.engine.DownloadEngine
import com.musicplayer.android.playback.PlayerManager
import com.musicplayer.android.playback.PreviewPlayer
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.io.File
import java.util.UUID

data class ReplaceCandidate(
    val id: String,
    val title: String,
    val uploader: String,
    val durationSec: Long,
    val thumbnail: String,
    val url: String,
)

/**
 * Drives the Replace flow: YouTube candidate search, preview, download,
 * metadata-preserving byte swap, and the immediate targeted sync push.
 */
class SongReplaceRepository(
    context: Context,
    private val engine: DownloadEngine,
    private val metadata: MetadataRepository,
    private val player: PlayerManager,
    private val preview: PreviewPlayer,
    private val syncRepo: SyncRepository,
) {
    private val appContext = context.applicationContext
    private val db = AppDatabase.get(appContext)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    private val _state = MutableStateFlow(ReplaceState())
    val state: StateFlow<ReplaceState> = _state.asStateFlow()

    val previewState: StateFlow<PreviewPlayer.State> = preview.state

    private var searchJob: Job? = null
    private var workJob: Job? = null
    private var searchGen = 0
    private var activeProcessId: String? = null

    data class ReplaceState(
        val song: SongMeta? = null,
        val candidates: List<ReplaceCandidate> = emptyList(),
        val selected: ReplaceCandidate? = null,
        val currentLink: String? = null,
        val searching: Boolean = false,
        val downloading: Boolean = false,
        val applying: Boolean = false,
        val pushing: Boolean = false,
        val progress: Float = 0f,
        val done: Boolean = false,
        val pushed: Boolean = false,
        val error: String? = null,
        val notice: String? = null,
    ) {
        val busy: Boolean get() = searching || downloading || applying || pushing
    }

    /** Open the dialog for a song and run the initial YouTube search. */
    fun open(song: SongMeta) {
        stopPreview()
        searchJob?.cancel()
        workJob?.cancel()
        _state.value = ReplaceState(song = song, searching = true)
        scope.launch {
            _state.update {
                it.copy(currentLink = db.songDao().getByFile(song.file)?.downloadedLink)
            }
        }
        search(defaultQuery(song))
    }

    fun search(query: String) {
        val q = query.trim()
        if (q.isEmpty()) {
            _state.update { it.copy(error = "Type a song name or a YouTube URL first.") }
            return
        }
        stopPreview()
        searchJob?.cancel()
        val gen = ++searchGen
        _state.update {
            it.copy(
                searching = true,
                candidates = emptyList(),
                selected = null,
                error = null,
                notice = null,
            )
        }
        if (q.startsWith("http://", ignoreCase = true) ||
            q.startsWith("https://", ignoreCase = true)
        ) {
            _state.update {
                it.copy(
                    searching = false,
                    candidates = listOf(
                        ReplaceCandidate(
                            id = q,
                            title = "Direct YouTube URL",
                            uploader = q,
                            durationSec = 0,
                            thumbnail = "",
                            url = q,
                        )
                    ),
                    selected = null,
                )
            }
            return
        }
        searchJob = scope.launch {
            val result = engine.searchYouTube(q, SEARCH_LIMIT)
            if (gen != searchGen) return@launch
            result.fold(
                onSuccess = { hits ->
                    _state.update {
                        it.copy(
                            searching = false,
                            candidates = hits.map { hit ->
                                ReplaceCandidate(
                                    id = hit.id,
                                    title = hit.title,
                                    uploader = hit.uploader,
                                    durationSec = hit.durationSec,
                                    thumbnail = hit.thumbnail,
                                    url = hit.url,
                                )
                            },
                            selected = null,
                            error = if (hits.isEmpty()) "No YouTube results." else null,
                        )
                    }
                },
                onFailure = { e ->
                    _state.update {
                        it.copy(
                            searching = false,
                            error = "Search failed: ${e.message ?: "unknown error"}",
                        )
                    }
                },
            )
        }
    }

    fun select(candidate: ReplaceCandidate) {
        _state.update { it.copy(selected = candidate, error = null) }
    }

    fun togglePreview(candidate: ReplaceCandidate) {
        val info = PreviewPlayer.PreviewInfo(
            id = candidate.id,
            title = candidate.title,
            artist = candidate.uploader,
            artworkUrl = candidate.thumbnail,
        )
        preview.toggle(
            id = candidate.id,
            pageUrl = candidate.url,
            engine = engine,
            onStarted = { player.pause() },
            stateId = candidate.id,
            info = info,
        )
    }

    fun replace() {
        val snapshot = _state.value
        val song = snapshot.song ?: return
        val candidate = snapshot.selected ?: return
        if (snapshot.busy || snapshot.done) return

        workJob = scope.launch {
            stopPreview()
            _state.update {
                it.copy(
                    downloading = true,
                    progress = 0f,
                    error = null,
                    notice = "Downloading replacement…",
                )
            }
            val workDir = File(engine.outputDir(), SongFileReplacer.TMP_DIR).apply { mkdirs() }
            workDir.listFiles()?.filter { it.isFile && it.name.endsWith(".mp3") }?.forEach {
                it.delete()
            }
            val processId = "replace-${UUID.randomUUID()}"
            activeProcessId = processId
            val downloaded = try {
                engine.downloadToMp3(
                    url = candidate.url,
                    onProgress = { p ->
                        _state.update {
                            if (!it.downloading) it
                            else it.copy(progress = p.coerceIn(0f, 1f))
                        }
                    },
                    processId = processId,
                    outDir = workDir,
                )
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Result.failure(e)
            } finally {
                activeProcessId = null
            }

            val newFile = downloaded.getOrElse { e ->
                if (e is CancellationException) throw e
                _state.update {
                    it.copy(
                        downloading = false,
                        error = "Download failed: ${e.message ?: "unknown error"}",
                        notice = null,
                    )
                }
                return@launch
            }

            _state.update {
                it.copy(
                    downloading = false,
                    applying = true,
                    progress = 1f,
                    notice = "Preserving metadata…",
                )
            }
            val oldFile = File(engine.outputDir(), song.file)
            val replaced = SongFileReplacer(appContext, engine, metadata, db).replace(
                oldFile = oldFile,
                newFile = newFile,
                newLink = candidate.url,
                markPendingUpload = true,
            )

            if (replaced.isFailure) {
                _state.update {
                    it.copy(
                        applying = false,
                        error = "Replace failed: ${replaced.exceptionOrNull()?.message ?: "unknown error"}",
                        notice = null,
                    )
                }
                return@launch
            }

            _state.update {
                it.copy(
                    applying = false,
                    done = true,
                    notice = "Audio replaced. Title, artist, cover and playlists were kept.",
                )
            }
            metadata.refreshLibrary(force = true)
            syncRepo.refreshLocalList()

            if (!SyncConfig.isConfigured()) {
                _state.update {
                    it.copy(notice = "Replaced locally. Configure sync and Push to update other devices.")
                }
                return@launch
            }

            _state.update {
                it.copy(pushing = true, notice = "Uploading replacement to the sync server…")
            }
            try {
                syncRepo.pushReplacement(song.file)
                _state.update {
                    it.copy(
                        pushing = false,
                        pushed = true,
                        notice = "Replaced and pushed to the sync server.",
                    )
                }
            } catch (e: Exception) {
                _state.update {
                    it.copy(
                        pushing = false,
                        notice = "Replaced locally. Push failed: ${e.message ?: "unknown error"}",
                    )
                }
            }
        }
    }

    fun cancel() {
        activeProcessId?.let {
            try {
                engine.cancelDownload(it)
            } catch (_: Exception) {
            }
        }
        workJob?.cancel()
        workJob = null
        stopPreview()
        _state.update {
            if (it.done) it else it.copy(
                searching = false,
                downloading = false,
                applying = false,
                pushing = false,
                error = "Cancelled.",
                notice = null,
            )
        }
    }

    fun dismiss() {
        cancel()
        searchJob?.cancel()
        searchJob = null
        _state.value = ReplaceState()
    }

    fun stopPreview() {
        try {
            preview.stop()
        } catch (_: Exception) {
        }
    }

    private fun defaultQuery(song: SongMeta): String {
        val artist = song.artist.trim()
        return if (artist.isBlank() || artist.equals("Unknown", ignoreCase = true)) {
            song.title
        } else {
            "${song.title} $artist"
        }
    }

    private companion object {
        const val SEARCH_LIMIT = 8
    }
}
