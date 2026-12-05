package com.musicplayer.android

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.splashscreen.SplashScreen.Companion.installSplashScreen
import androidx.core.view.WindowCompat
import androidx.work.Constraints
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import com.musicplayer.android.data.api.PlaybackApi
import com.musicplayer.android.data.api.SyncConfig
import com.musicplayer.android.data.remote.PullWorker
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.musicplayer.android.data.ArtworkRepository
import com.musicplayer.android.data.HistoryRepository
import com.musicplayer.android.data.local.AppDatabase
import com.musicplayer.android.data.LyricsRepository
import com.musicplayer.android.data.MetadataRepository
import com.musicplayer.android.data.PendingMetadataEdits
import com.musicplayer.android.data.PlaylistRepository
import com.musicplayer.android.data.QueueRepository
import com.musicplayer.android.data.SettingsRepository
import com.musicplayer.android.data.SyncRepository
import com.musicplayer.android.data.update.UpdateRepository
import com.musicplayer.android.engine.DownloadEngine
import com.musicplayer.android.playback.AiDjController
import com.musicplayer.android.playback.PlayerManager
import com.musicplayer.android.playback.PreviewPlayer
import com.musicplayer.android.ui.DownloadScreen
import com.musicplayer.android.ui.HistoryScreen
import com.musicplayer.android.ui.LyricsScreen
import com.musicplayer.android.ui.LoginScreen
import com.musicplayer.android.ui.NowPlayingSheet
import com.musicplayer.android.ui.PlaylistsScreen
import com.musicplayer.android.ui.ReplaceSongDialog
import com.musicplayer.android.ui.SettingsScreen
import com.musicplayer.android.ui.SongReplaceRequest
import com.musicplayer.android.ui.StartupSplashScreen
import com.musicplayer.android.ui.SyncProgress
import com.musicplayer.android.ui.UpdateDialog
import com.musicplayer.android.ui.querySyncProgress
import com.musicplayer.android.ui.shell.Dest
import com.musicplayer.android.ui.shell.HathorShell
import com.musicplayer.android.ui.theme.HathorColors
import com.musicplayer.android.ui.theme.HathorMotion
import com.musicplayer.android.ui.theme.HathorTheme
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.util.UUID

class MainActivity : ComponentActivity() {

    private lateinit var engine: DownloadEngine
    private lateinit var queueRepo: QueueRepository
    private lateinit var syncRepo: SyncRepository
    private lateinit var updateRepo: UpdateRepository
    private lateinit var metadataRepo: MetadataRepository
    private lateinit var playlistRepo: PlaylistRepository
    private lateinit var historyRepo: HistoryRepository
    private lateinit var lyricsRepo: LyricsRepository
    private lateinit var artworkRepo: ArtworkRepository
    private lateinit var deviceId: String
    private lateinit var settingsRepo: SettingsRepository
    private lateinit var dailyMixRepo: com.musicplayer.android.data.DailyMixRepository
    private lateinit var podcastRepo: com.musicplayer.android.data.PodcastRepository
    private lateinit var player: PlayerManager
    private lateinit var previewPlayer: PreviewPlayer
    private lateinit var aiDjController: AiDjController
    /** Invalidates older background queue builds after a newer row tap. */
    @Volatile private var playRequestGen = 0

    companion object {
        const val DEFAULT_TEST_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    }

    @Suppress("DEPRECATION")
    private fun configureSystemBars() {
        // Keep the OS status/navigation bars on the app's zinc-950 surface
        // with light icons. Without this, some devices fall back to a white
        // navigation bar even though the Compose UI is dark.
        WindowCompat.setDecorFitsSystemWindows(window, true)
        window.statusBarColor = android.graphics.Color.rgb(9, 9, 11)
        window.navigationBarColor = android.graphics.Color.rgb(9, 9, 11)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            window.isStatusBarContrastEnforced = false
            window.isNavigationBarContrastEnforced = false
        }
        WindowCompat.getInsetsController(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        // The native splash only bridges the initial window; the Compose
        // splash below shows the loading indicator while data warms up.
        val coldStart = savedInstanceState == null
        installSplashScreen()
        super.onCreate(savedInstanceState)
        configureSystemBars()
        deviceId = getSharedPreferences("hathor", MODE_PRIVATE).let { prefs ->
            prefs.getString("device_id", null) ?: UUID.randomUUID().toString().also {
                prefs.edit().putString("device_id", it).apply()
            }
        }
        // Shared process-lifetime instances (also used by workers/service).
        engine = PlayerApp.instance.downloadEngine
        player = PlayerApp.instance.player
        previewPlayer = PlayerApp.instance.previewPlayer
        aiDjController = PlayerApp.instance.aiDjController
        queueRepo = PlayerApp.instance.queueRepo
        syncRepo = PlayerApp.instance.syncRepo
        updateRepo = PlayerApp.instance.updateRepo
        metadataRepo = PlayerApp.instance.metadataRepo
        playlistRepo = PlaylistRepository(this, metadataRepo)
        historyRepo = HistoryRepository(this, metadataRepo)
        lyricsRepo = LyricsRepository(this)
        artworkRepo = ArtworkRepository()
        settingsRepo = SettingsRepository(this, engine, metadataRepo)
        dailyMixRepo = com.musicplayer.android.data.DailyMixRepository(this, engine, metadataRepo)
        podcastRepo = com.musicplayer.android.data.PodcastRepository(this, engine, metadataRepo)
        aiDjController.onSessionChanged = { session ->
            CoroutineScope(Dispatchers.IO).launch {
                try {
                    settingsRepo.saveQueueSource(
                        session?.let { com.musicplayer.android.playback.PlaybackSource("ai_dj", it) }
                    )
                } catch (_: Exception) {
                }
            }
        }
        settingsRepo.onCrossfadeChanged = { enabled, seconds ->
            player.setCrossfade(enabled, seconds)
        }
        // Chapter auto-skip (desktop set_chapter_skip live-apply parity):
        // the player caches marks per track, so it needs the pref + a
        // resolver + a podcast classifier, all wired here (it owns both).
        player.chapterProvider = { fileName -> podcastRepo.chaptersFor(fileName) }
        player.onPauseSpot = { file, posMs, isPodcast ->
            if (SyncConfig.isConfigured()) {
                CoroutineScope(Dispatchers.IO).launch {
                    try {
                        val source = settingsRepo.loadQueueSource()
                        PlaybackApi.push(
                            deviceId = deviceId,
                            deviceLabel = "Android",
                            file = file.name,
                            positionSec = posMs / 1000.0,
                            isPodcast = isPodcast,
                            queueFiles = player.queueFlow.value.take(50).map { it.name },
                            sourceType = source?.type,
                            sourceId = source?.id
                        )
                    } catch (_: Exception) {
                    }
                }
            }
        }
        settingsRepo.onChapterSkipChanged = { player.setChapterSkip(it) }
        // Restore persisted prefs at startup (folders, volume, crossfade):
        // Settings might never be opened, but the player needs its prefs.
        CoroutineScope(Dispatchers.IO).launch {
            try {
                settingsRepo.load(includeBackground = false)
                withContext(Dispatchers.Main) {
                    player.setChapterSkip(settingsRepo.chapterSkip.value)
                    player.setVolume(settingsRepo.volume.value)
                }
            } catch (e: Exception) {
                android.util.Log.w("MainActivity", "settings load failed: ${e.message}")
            }
        }
        settingsRepo.onLimitChanged = { queueRepo.setLimit(it) }
        requestNotificationPermission()
        // Manual-only sync (spec §5): no background thread/timer anywhere.
        // Push = Settings Push button; pull = first-run prompt + Pull button.
        // Desktop _persist_queue + current_song: persist order + track.
        // Flags resolved per file so mixed queues restore intact.
        player.onQueueChanged = { files ->
            aiDjController.onQueueChanged(files)
            CoroutineScope(Dispatchers.IO).launch {
                try {
                    val podRoot = try {
                        PlayerApp.instance.podcastsDir.canonicalPath
                    } catch (_: Exception) {
                        null
                    }
                    settingsRepo.saveQueueFiles(
                        files.map { f ->
                            val isPod = podRoot != null && try {
                                f.canonicalPath.startsWith(podRoot)
                            } catch (_: Exception) {
                                false
                            }
                            SettingsRepository.QueuedFile(f.name, isPod)
                        }
                    )
                } catch (e: Exception) {
                    android.util.Log.w("MainActivity", "queue persist failed: ${e.message}")
                }
            }
        }
        player.onTrackChanged = { name ->
            CoroutineScope(Dispatchers.IO).launch {
                settingsRepo.saveCurrentSong(name)
            }
        }
        // Starting the main queue always takes over from a Discover preview.
        player.onPlaybackStarting = {
            try {
                previewPlayer.stop()
            } catch (_: Exception) {
            }
        }
        // Desktop idle callback: a drained queue refreshes the visible lists.
        queueRepo.onIdle = {
            CoroutineScope(Dispatchers.IO).launch {
                metadataRepo.refreshLibrary()
                syncRepo.refreshLocalList()
                queueRepo.refresh()
            }
        }
        setContent {
            HathorTheme {
                Surface(modifier = Modifier.fillMaxSize()) {
                    var showSplash by rememberSaveable { mutableStateOf(coldStart) }
                    var authView by remember { mutableStateOf(SyncConfig.view()) }
                    val authPrefs = remember { getSharedPreferences("hathor", MODE_PRIVATE) }
                    var legacyKeyAck by remember {
                        mutableStateOf(authPrefs.getBoolean("legacy_key_login_ack", false))
                    }
                    val authConfigured = authView?.configured == true
                    val legacyKeyGate = authView?.mode == "key" &&
                        authView?.keySet == true && !legacyKeyAck
                    val showLoginGate = !showSplash && (!authConfigured || legacyKeyGate)
                    // Session can be cleared by a rejected refresh at any
                    // time; surface the dedicated gate without a restart.
                    LaunchedEffect(Unit) {
                        while (true) {
                            authView = SyncConfig.view()
                            delay(1500)
                        }
                    }
                    LaunchedEffect(showLoginGate) {
                        if (showLoginGate) {
                            window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
                        } else {
                            window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE)
                        }
                    }
                    // Only the library scan blocks the splash. Daily Mix,
                    // history strips, podcasts and queue restore fill in
                    // behind Home's skeletons after the first frame.
                    LaunchedEffect(Unit) {
                        if (!showSplash) return@LaunchedEffect
                        val started = System.currentTimeMillis()
                        // The scan must outlive the splash timeout so a large
                        // first library still populates the persistent cache.
                        CoroutineScope(Dispatchers.IO).launch {
                            runCatching { metadataRepo.refreshLibraryIfStale() }
                        }
                        // Release as soon as the cached/first snapshot is
                        // available. Waiting for the whole scan made the app
                        // look frozen before the library screen appeared.
                        withTimeoutOrNull(1_500L) {
                            metadataRepo.library.first { it.isNotEmpty() }
                        }
                        val elapsed = System.currentTimeMillis() - started
                        if (elapsed < 300L) delay(300L - elapsed)
                        android.util.Log.i(
                            "HathorStartup",
                            "splash released after ${System.currentTimeMillis() - started} ms"
                        )
                        showSplash = false
                    }
                    Box(modifier = Modifier.fillMaxSize()) {
                    var dest by remember { mutableStateOf(Dest.Library) }
                    // Deep-link into an artist's songs (e.g. history artist
                    // link); consumed once by the All Songs view.
                    var artistTarget by remember { mutableStateOf<String?>(null) }
                    var showNowPlaying by remember { mutableStateOf(false) }
                    var showLyrics by remember { mutableStateOf(false) }
                    var lyricsReturnToNowPlaying by remember { mutableStateOf(false) }
                    var showFirstRun by remember { mutableStateOf(false) }
                    val syncState by syncRepo.state.collectAsState()
                    val updateState by updateRepo.state.collectAsState()
                    val updateDialogVisible by updateRepo.dialogVisible.collectAsState()
                    val replaceSong by SongReplaceRequest.song.collectAsState()
                    val downloaderStatus by PlayerApp.instance.downloaderStatus.collectAsState()
                    val wallpaper by settingsRepo.background.collectAsState()
                    var syncProgress by remember { mutableStateOf<SyncProgress?>(null) }
                    // Manual-only sync elsewhere; the update check is throttled
                    // to 24 h and silently skipped when the Web API is off.
                    // Both it and the wallpaper decode wait until the splash is gone.
                    LaunchedEffect(showSplash) {
                        if (!showSplash) {
                            updateRepo.checkOnStartup()
                            settingsRepo.loadBackground()
                        }
                    }
                    LaunchedEffect(Unit) {
                        while (true) {
                            syncProgress = withContext(Dispatchers.IO) {
                                querySyncProgress(applicationContext)
                            }
                            delay(1500)
                        }
                    }
                    // Desktop on_start(): first run (empty library) + remote
                    // configured -> ask whether to load from it. One-shot and
                    // dismissible here: a modal that ignores outside taps
                    // makes a populated library look frozen.
                    LaunchedEffect(showSplash) {
                        if (showSplash) return@LaunchedEffect
                        launch(Dispatchers.IO) {
                            val prefs = getSharedPreferences("hathor", MODE_PRIVATE)
                            val empty = try {
                                val noRows = AppDatabase.get(applicationContext)
                                    .songDao().getAll().isEmpty()
                                val noFiles = engine.outputDir().listFiles { f ->
                                    f.isFile && f.extension.equals("mp3", ignoreCase = true)
                                }?.isEmpty() != false
                                noRows && noFiles
                            } catch (_: Exception) {
                                false
                            }
                            if (!prefs.getBoolean("remote_prompt_done", false) &&
                                SyncConfig.isConfigured() && empty
                            ) {
                                withContext(Dispatchers.Main) { showFirstRun = true }
                            }
                        }
                    }
                    fun dismissFirstRun() {
                        getSharedPreferences("hathor", MODE_PRIVATE).edit()
                            .putBoolean("remote_prompt_done", true).apply()
                        showFirstRun = false
                    }

                    // Desktop launch resume: custom manual queue restores
                    // verbatim first, else rebuild from the persisted source,
                    // else the general library. Silent, no autoplay.
                    LaunchedEffect(showSplash) {
                        if (!showSplash) {
                            launch(Dispatchers.IO) {
                                try {
                                    restorePlayback()
                                } catch (e: Exception) {
                                    android.util.Log.w("MainActivity", "restore failed: ${e.message}")
                                }
                            }
                        }
                    }
                    val currentFile by player.current.collectAsState()
                    val isPlaying by player.playing.collectAsState()
                    LaunchedEffect(currentFile) {
                        if (currentFile == null) {
                            showLyrics = false
                            showNowPlaying = false
                        }
                    }
                    // Metadata edited on the currently playing file is applied
                    // once the player moves on (tag rewrite safety).
                    val pendingEdit by PendingMetadataEdits.edit.collectAsState()
                    LaunchedEffect(pendingEdit, currentFile) {
                        val edit = pendingEdit ?: return@LaunchedEffect
                        if (currentFile?.name == edit.file) return@LaunchedEffect
                        withContext(Dispatchers.IO) {
                            try {
                                val saved = metadataRepo.updateMeta(
                                    fileName = edit.file,
                                    title = edit.title,
                                    artist = edit.artist,
                                    album = edit.album,
                                    year = edit.year,
                                    removeCover = edit.removeCover
                                )
                                if (saved && edit.cover != null) {
                                    metadataRepo.setCoverBytes(edit.file, edit.cover, "image/jpeg")
                                }
                            } catch (_: Exception) {
                            } finally {
                                PendingMetadataEdits.clearFor(edit.file)
                            }
                        }
                    }
                    var nowTitle by remember { mutableStateOf<String?>(null) }
                    var nowArtist by remember { mutableStateOf<String?>(null) }
                    var nowCover by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
                    val scope = rememberCoroutineScope()

                    // Resolve display tags + cover, log played history (like playing_view).
                    // Podcasts stay out of the music history (daily mix, recents).
                    LaunchedEffect(currentFile) {
                        val f = currentFile
                        if (f == null) {
                            nowTitle = null
                            nowArtist = null
                            nowCover = null
                        } else {
                            scope.launch(Dispatchers.IO) {
                                // Overlay/display resolution must never break
                                // playback: log-and-continue on any failure.
                                try {
                                    val isPod = try {
                                        f.canonicalPath.startsWith(
                                            PlayerApp.instance.podcastsDir.canonicalPath
                                        )
                                    } catch (_: Exception) {
                                        false
                                    }
                                    val meta = metadataRepo.metaFor(f)
                                    if (!isPod) {
                                        historyRepo.recordPlayed(f.name)
                                        syncRepo.scheduleHistoryPush()
                                    }
                                    // File-based lookup resolves each queue
                                    // item to the correct folder's cover.
                                    val cover = metadataRepo.coverArtFor(f, 192)
                                    withContext(Dispatchers.Main) {
                                        nowTitle = meta.title
                                        nowArtist = meta.artist
                                        nowCover = cover
                                    }
                                } catch (e: Exception) {
                                    android.util.Log.w("MainActivity", "now-playing resolve failed: ${e.message}")
                                }
                            }
                        }
                    }

                    HathorShell(
                        player = player,
                        preview = previewPlayer,
                        nowPlayingTitle = nowTitle,
                        nowPlayingArtist = nowArtist,
                        nowPlayingCover = nowCover,
                        selected = dest,
                        onSelect = { dest = it },
                        onBarClick = { if (currentFile != null) showNowPlaying = true },
                        onOpenLyrics = {
                            if (currentFile != null) {
                                lyricsReturnToNowPlaying = false
                                showNowPlaying = false
                                showLyrics = true
                            }
                        },
                        wallpaper = wallpaper,
                        syncProgress = syncProgress
                    ) {
                        // Desktop view switch (jQuery load): crossfade + slide.
                        AnimatedContent(
                            targetState = dest,
                            transitionSpec = {
                                (fadeIn(animationSpec = HathorMotion.tween300()) +
                                    slideInHorizontally(
                                        animationSpec = HathorMotion.tween300(),
                                        initialOffsetX = { it / 12 }
                                    )) togetherWith
                                    (fadeOut(animationSpec = HathorMotion.tween300()) +
                                        slideOutHorizontally(
                                            animationSpec = HathorMotion.tween300(),
                                            targetOffsetX = { -it / 12 }
                                        ))
                            },
                            label = "destination"
                        ) { target ->
                        when (target) {
                            Dest.Library -> com.musicplayer.android.ui.HomeScreen(
                                dailyMix = dailyMixRepo,
                                library = metadataRepo,
                                playlistRepo = playlistRepo,
                                artwork = artworkRepo,
                                podcasts = podcastRepo,
                                deviceId = deviceId,
                                onOpenAllSongs = { dest = Dest.AllSongs },
                                onOpenDailyMix = { dest = Dest.DailyMix },
                                onOpenArtists = { dest = Dest.Artists },
                                onOpenAlbums = { dest = Dest.Albums },
                                onOpenPodcasts = { dest = Dest.Podcasts },
                                onOpenHistory = { dest = Dest.History },
                                onPlayPodcast = { ep ->
                                    playWithContext(
                                        ep.file,
                                        podcastRepo.episodes.value,
                                        null,
                                        com.musicplayer.android.playback.PlaybackSource("podcast", ep.file)
                                    )
                                },
                                onResumeSpot = { spot ->
                                    val files = (spot.queueFiles.ifEmpty { listOf(spot.file) })
                                        .mapNotNull { name ->
                                            resolveFileByName(name).takeIf { it.exists() }
                                        }
                                        .distinct()
                                    val index = files.indexOfFirst { it.name == spot.file }
                                        .coerceAtLeast(0)
                                    if (files.isNotEmpty()) {
                                        previewPlayer.stop()
                                        player.playFilesAtPosition(
                                            files,
                                            index,
                                            (spot.positionSec * 1000).toInt()
                                        )
                                        CoroutineScope(Dispatchers.IO).launch {
                                            try {
                                                settingsRepo.saveQueueSource(
                                                    com.musicplayer.android.playback.PlaybackSource(
                                                        spot.queueSourceType ?: "recently_played",
                                                        spot.queueSourceId
                                                    )
                                                )
                                            } catch (_: Exception) {
                                            }
                                        }
                                    }
                                },
                                onPlay = { song, visible, source ->
                                    playWithContext(song.file, visible, null, source)
                                },
                                onPlayNext = { song -> queueFile(song.file, next = true) },
                                onEnqueue = { song -> queueFile(song.file, next = false) },
                                nowPlayingFile = currentFile?.name,
                                isPlaying = isPlaying
                            )
                            Dest.AllSongs -> com.musicplayer.android.ui.AllSongsScreen(
                                repo = metadataRepo,
                                playlistRepo = playlistRepo,
                                artwork = artworkRepo,
                                initialArtist = artistTarget,
                                onInitialConsumed = { artistTarget = null },
                                onBack = { artistTarget = null; dest = Dest.Library },
                                onPlayAll = { songs, source ->
                                    if (songs.isNotEmpty()) {
                                        playWithContext(songs.first().file, songs, null, source)
                                    }
                                },
                                onPlay = { song, visible, source ->
                                    playWithContext(song.file, visible, null, source)
                                },
                                onPlayNext = { song -> queueFile(song.file, next = true) },
                                onEnqueue = { song -> queueFile(song.file, next = false) },
                                nowPlayingFile = currentFile?.name,
                                isPlaying = isPlaying
                            )
                            Dest.DailyMix -> com.musicplayer.android.ui.DailyMixScreen(
                                dailyMix = dailyMixRepo,
                                library = metadataRepo,
                                playlistRepo = playlistRepo,
                                artwork = artworkRepo,
                                onBack = { dest = Dest.Library },
                                onPlay = { song, visible, date ->
                                    playWithContext(
                                        song.file, visible, null,
                                        com.musicplayer.android.playback.PlaybackSource("daily_mix", date)
                                    )
                                },
                                onPlayAll = { songs, date, shuffle ->
                                    playDailyMix(songs, date, shuffle)
                                },
                                onPlayNext = { song -> queueFile(song.file, next = true) },
                                onEnqueue = { song -> queueFile(song.file, next = false) },
                                nowPlayingFile = currentFile?.name,
                                isPlaying = isPlaying
                            )
                            Dest.Artists -> com.musicplayer.android.ui.ArtistsScreen(
                                library = metadataRepo,
                                playlistRepo = playlistRepo,
                                artwork = artworkRepo,
                                onBack = { dest = Dest.Library },
                                onPlay = { song, visible, source ->
                                    playWithContext(song.file, visible, null, source)
                                },
                                onPlayNext = { song -> queueFile(song.file, next = true) },
                                onEnqueue = { song -> queueFile(song.file, next = false) },
                                nowPlayingFile = currentFile?.name,
                                isPlaying = isPlaying
                            )
                            Dest.Albums -> com.musicplayer.android.ui.AlbumsScreen(
                                library = metadataRepo,
                                playlistRepo = playlistRepo,
                                artwork = artworkRepo,
                                onBack = { dest = Dest.Library },
                                onPlay = { song, visible, source ->
                                    playWithContext(song.file, visible, null, source)
                                },
                                onPlayNext = { song -> queueFile(song.file, next = true) },
                                onEnqueue = { song -> queueFile(song.file, next = false) },
                                nowPlayingFile = currentFile?.name,
                                isPlaying = isPlaying
                            )
                            Dest.Discover -> com.musicplayer.android.ui.DiscoverScreen(
                                metadata = metadataRepo,
                                queue = queueRepo,
                                engine = engine,
                                preview = previewPlayer,
                                onPreviewStarted = { player.pause() }
                            )
                            Dest.Download -> DownloadScreen(
                                queueRepo,
                                engine,
                                previewPlayer,
                                metadataRepo,
                                // A preview must never play over the library.
                                onPreviewStarted = { player.pause() }
                            )
                            Dest.Podcasts -> com.musicplayer.android.ui.PodcastsScreen(
                                repo = podcastRepo,
                                metadata = metadataRepo,
                                onPlay = { ep, visible ->
                                    // Desktop _podPlay: queue from the visible
                                    // episodes; source carries the filename.
                                    playWithContext(
                                        ep.file, visible, null,
                                                                                com.musicplayer.android.playback.PlaybackSource("podcast", ep.file)
                                    )
                                },                                onPlayAll = { visible ->
                                    if (visible.isNotEmpty()) {
                                        playWithContext(
                                            visible.first().file, visible, null,
                                            com.musicplayer.android.playback.PlaybackSource(
                                                "podcast", visible.first().file
                                            )
                                        )
                                    }
                                },
                                onPlayNext = { ep ->
                                    previewPlayer.stop()
                                    val f = resolveFile(ep)
                                    if (f.exists()) player.playNext(f)
                                },
                                onEnqueue = { ep ->
                                    previewPlayer.stop()
                                    val f = resolveFile(ep)
                                    if (f.exists()) player.addToQueue(f)
                                },
                                nowPlayingFile = currentFile?.name,
                                isPlaying = isPlaying,
                                isCurrentlyPlaying = { isPlaying },
                                onTogglePause = { player.toggle() },
                                onSeekTo = { ep, secs ->
                                    // Chapter time-chip: play the episode, then
                                    // land on the chapter (pending-seek path).
                                    previewPlayer.stop()
                                    val f = resolveFile(ep)
                                    if (f.exists()) player.playFileAtPosition(f, (secs * 1000).toInt())
                                }
                            )
                            Dest.Playlists -> PlaylistsScreen(
                                repo = playlistRepo,
                                metadata = metadataRepo,
                                artwork = artworkRepo,
                                musicDir = engine.outputDir(),
                                nowPlayingFile = currentFile?.name,
                                onPlayFiles = { files, playlistId ->
                                    previewPlayer.stop()
                                    player.playFiles(files, 0)
                                    CoroutineScope(Dispatchers.IO).launch {
                                        settingsRepo.saveQueueSource(
                                            com.musicplayer.android.playback.PlaybackSource(
                                                "playlist", playlistId.toString()
                                            )
                                        )
                                    }
                                },
                                onPlaySong = { song, visible, playlistId ->
                                    // Desktop playlist row: queue from the
                                    // playlist songs with the playlist id.
                                    playWithContext(
                                        song.file,
                                        visible,
                                        null,
                                        com.musicplayer.android.playback.PlaybackSource(
                                            "playlist", playlistId.toString()
                                        )
                                    )
                                },
                                onPlayNext = { song -> queueFile(song.file, next = true) },
                                onEnqueue = { song -> queueFile(song.file, next = false) }
                            )
                            Dest.History -> HistoryScreen(
                                repo = historyRepo,
                                queue = queueRepo,
                                metadata = metadataRepo,
                                playlistRepo = playlistRepo,
                                artwork = artworkRepo,
                                musicDir = engine.outputDir(),
                                nowPlayingFile = currentFile?.name,
                                isPlaying = isPlaying,
                                onPlaySong = { song, visible, source ->
                                    playWithContext(song.file, visible, null, source)
                                },
                                onPlayNext = { song -> queueFile(song.file, next = true) },
                                onEnqueue = { song -> queueFile(song.file, next = false) },
                                onOpenArtist = { name ->
                                    artistTarget = name
                                    dest = Dest.AllSongs
                                }
                            )
                            Dest.Settings -> SettingsScreen(
                                settingsRepo,
                                syncRepo,
                                podcastRepo,
                                updateRepo,
                                onPull = { enqueuePull() },
                                wallpaper = wallpaper,
                                downloaderStatus = downloaderStatus,
                                onUpdateDownloader = { PlayerApp.instance.updateDownloaderNow() },
                                onAuthChanged = { recreate() }
                            )
                            Dest.AiDj -> com.musicplayer.android.ui.AiDjScreen(
                                controller = aiDjController,
                                player = player,
                                metadata = metadataRepo
                            )
                        }
                        }
                    }

                    if (showNowPlaying && currentFile != null) {
                        val volume by settingsRepo.volume.collectAsState()
                        val sheetScope = rememberCoroutineScope()
                        NowPlayingSheet(
                            player = player,
                            metadata = metadataRepo,
                            volume = volume,
                            onVolumeChange = {
                                settingsRepo.setVolume(it)
                                player.setVolume(it)
                            },
                            onVolumeDone = { sheetScope.launch { settingsRepo.persistVolume() } },
                            onDismiss = { showNowPlaying = false },
                            onOpenLyrics = {
                                if (currentFile != null) {
                                    lyricsReturnToNowPlaying = true
                                    showNowPlaying = false
                                    showLyrics = true
                                }
                            }
                        )
                    }

                    if (showLyrics && currentFile != null) {
                        LyricsScreen(
                            file = currentFile!!,
                            metadata = metadataRepo,
                            lyrics = lyricsRepo,
                            player = player,
                            chaptersProvider = { name -> podcastRepo.chaptersFor(name) },
                            isPodcast = try {
                                currentFile!!.canonicalPath.startsWith(
                                    PlayerApp.instance.podcastsDir.canonicalPath
                                )
                            } catch (_: Exception) {
                                false
                            },
                            onDismiss = {
                                showLyrics = false
                                if (lyricsReturnToNowPlaying) {
                                    showNowPlaying = true
                                }
                                lyricsReturnToNowPlaying = false
                            }
                        )
                    }

                    // Desktop _prompt_remote_sync(): blocking first-run question.
                    // Yes starts a BACKGROUND pull (notification shows progress),
                    // so nothing ever waits on downloads here.
                    if (showFirstRun) {
                        AlertDialog(
                            onDismissRequest = { dismissFirstRun() },
                            title = { Text("Sync Server Found") },

                            text = {
                                Column {
                                    Text("A sync server is configured. Would you like to load your music library from it?")
                                    Text(
                                        "This syncs songs, playlists, lyrics, and history, then downloads missing songs in the background. You can keep using the app.",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = HathorColors.TextHint
                                    )
                                }
                            },
                            confirmButton = {
                                Button(
                                    onClick = {
                                        enqueuePull()
                                        dismissFirstRun()
                                    },
                                    colors = ButtonDefaults.buttonColors(
                                        containerColor = HathorColors.Accent,
                                        contentColor = androidx.compose.ui.graphics.Color.White
                                    )
                                ) { Text("Yes, load from server") }
                            },
                            dismissButton = {
                                TextButton(onClick = { dismissFirstRun() }) { Text("No, start fresh") }
                            }
                        )
                    }

                    if (updateDialogVisible && !showFirstRun) {
                        UpdateDialog(
                            state = updateState,
                            onDismiss = updateRepo::dismissDialog,
                            onUpdate = updateRepo::download,
                            onInstall = updateRepo::install,
                            onRetry = updateRepo::retry,
                        )
                    }
                    replaceSong?.let { song ->
                        ReplaceSongDialog(
                            song = song,
                            repo = PlayerApp.instance.replaceRepo,
                            metadata = metadataRepo,
                            onDismiss = { SongReplaceRequest.clear() },
                        )
                    }
                    if (showLoginGate) {
                        LoginScreen(
                            initialUrl = authView?.url.orEmpty(),
                            initialUsername = authView?.username.orEmpty(),
                            onSignedIn = { recreate() },
                            allowContinueWithKey = legacyKeyGate,
                            onContinueWithKey = {
                                authPrefs.edit()
                                    .putBoolean("legacy_key_login_ack", true)
                                    .apply()
                                legacyKeyAck = true
                            }
                        )
                    }
                    AnimatedVisibility(
                        visible = showSplash,
                        exit = fadeOut(animationSpec = tween(400))
                    ) {
                        StartupSplashScreen()
                    }
                    }
                }
            }
        }
    }

    /**
     * Desktop load_current_song() + _rebuild_queue_from_source(): restore a
     * persisted customized queue verbatim first; else rebuild from the
     * persisted source (playlist / today's mix / artist / album / recents /
     * single podcast file). A stale source (deleted playlist, reset mix,
     * renamed artist, missing file) falls back to the general library.
     * Corrupt/legacy rows degrade gracefully, never crash.
     */
    private suspend fun restorePlayback() {
        // Activity recreation must not tear down an already-live queue that
        // the foreground service is still playing.
        if (player.current.value != null) return
        val dir = engine.outputDir()
        val podDir = try {
            PlayerApp.instance.podcastsDir
        } catch (_: Exception) {
            null
        }

        fun resolveQueued(q: SettingsRepository.QueuedFile): File? {
            val primary = File(if (q.isPodcast) podDir ?: dir else dir, q.file)
            if (primary.exists()) return primary
            val alt = File(if (q.isPodcast) dir else podDir ?: dir, q.file)
            return if (alt.exists()) alt else null
        }

        // 1) Custom manual queue, verbatim (flags intact).
        try {
            val restored = settingsRepo.loadQueue()
            if (restored != null) {
                val files = restored.files.mapNotNull { resolveQueued(it) }
                if (files.isNotEmpty()) {
                    val want = restored.files.getOrNull(restored.index)?.file
                    val idx = files.indexOfFirst { it.name == want }.coerceAtLeast(0)
                    player.prepareFiles(files, idx)
                    return
                }
            }
        } catch (_: Exception) {
        }

        // 2) Rebuild from the persisted source around the current song.
        val currentName = try {
            settingsRepo.loadCurrentSongName()
        } catch (_: Exception) {
            null
        }
        if (currentName.isNullOrBlank()) return
        try {
            metadataRepo.refreshLibraryIfStale()
        } catch (_: Exception) {
        }
        val source = try {
            settingsRepo.loadQueueSource()
        } catch (_: Exception) {
            null
        }
        val general = generalLibraryFiles()
        val rebuilt: List<File>? = try {
            when (source?.type) {
                "playlist" -> {
                    val pid = source.id?.toLongOrNull()
                    if (pid == null) null
                    else playlistRepo.songsIn(pid, dir).map { File(dir, it.file) }
                        .filter { it.exists() }.ifEmpty { null }
                }
                "daily_mix" -> {
                    // The mix resets daily: rebuild from TODAY's mix and
                    // refresh the stored date.
                    val mix = dailyMixRepo.getDailyMix()
                    try {
                        settingsRepo.saveQueueSource(
                            com.musicplayer.android.playback.PlaybackSource("daily_mix", mix.date)
                        )
                    } catch (_: Exception) {
                    }
                    mix.songs.map { File(dir, it.file) }.filter { it.exists() }.ifEmpty { null }
                }
                "artist" -> {
                    val name = source.id
                    if (name.isNullOrBlank()) null
                    else metadataRepo.library.value.filter { it.artist == name }
                        .map { File(dir, it.file) }.filter { it.exists() }.ifEmpty { null }
                }
                "album" -> {
                    val name = source.id
                    if (name.isNullOrBlank()) null
                    else metadataRepo.library.value.filter { it.album == name }
                        .map { File(dir, it.file) }.filter { it.exists() }.ifEmpty { null }
                }
                "recently_played" -> {
                    historyRepo.played(dir).mapNotNull { item ->
                        File(dir, item.file).takeIf { it.exists() }
                    }.distinctBy { it.absolutePath }.ifEmpty { null }
                }
                "recently_downloaded" -> {
                    historyRepo.downloaded(dir).mapNotNull { item ->
                        File(dir, item.file).takeIf { it.exists() }
                    }.distinctBy { it.absolutePath }.ifEmpty { null }
                }
                "podcast" -> {
                    // Single-episode queue; a missing file falls back.
                    val f = if (podDir != null) File(podDir, currentName) else null
                    if (f != null && f.exists()) listOf(f) else null
                }
                else -> null
            }
        } catch (_: Exception) {
            null
        }
        if (rebuilt != null && rebuilt.any { it.name == currentName }) {
            player.prepareFiles(rebuilt, rebuilt.indexOfFirst { it.name == currentName })
            return
        }

        // 3) General library fallback.
        if (general.isNotEmpty()) {
            val idx = general.indexOfFirst { it.name == currentName }.coerceAtLeast(0)
            player.prepareFiles(general, idx)
        }
    }

    /** Resolve a SongMeta to its File (songs folder vs podcasts folder). */
    private fun resolveFile(song: com.musicplayer.android.data.SongMeta): File {
        val dir = if (song.isPodcast) engine.podcastsDir() else engine.outputDir()
        val direct = File(dir, song.file)
        if (direct.exists()) return direct
        // Cross-dir fallback (a podcast row that landed in songs, or vice versa).
        val other = if (song.isPodcast) engine.outputDir() else engine.podcastsDir()
        val alt = File(other, song.file)
        return if (alt.exists()) alt else direct
    }

    private fun resolveFileByName(fileName: String): File {
        val direct = File(engine.outputDir(), fileName)
        if (direct.exists()) return direct
        val alt = File(engine.podcastsDir(), fileName)
        return if (alt.exists()) alt else direct
    }

    /**
     * Queue-building fallback chain (desktop row-click / bento-Play logic):
     * playlist songs -> current-view songs -> general library.
     * Row clicks and the context menu's Play action build the queue from the
     * visible list plus the view's playback context.
     */
    private fun playWithContext(
        fileName: String,
        viewSongs: List<com.musicplayer.android.data.SongMeta>?,
        playlistFiles: List<File>?,
        source: com.musicplayer.android.playback.PlaybackSource?
    ) {
        previewPlayer.stop()
        // Start the tapped song immediately. Resolving a whole view (All
        // Songs can be thousands of rows) used to happen first, so the row
        // rippled but audio stayed silent long enough to look frozen.
        val tapped = resolveFileByName(fileName)
        if (!tapped.exists()) return
        val request = ++playRequestGen
        player.playFileImmediate(tapped)

        CoroutineScope(Dispatchers.IO).launch {
            val queue: List<File> = when {
                !playlistFiles.isNullOrEmpty() ->
                    playlistFiles.filter { it.exists() }

                !viewSongs.isNullOrEmpty() -> {
                    val mapped = viewSongs.map { resolveFile(it) }.filter { it.exists() }
                    if (mapped.isNotEmpty()) mapped else generalLibraryFiles()
                }

                else -> generalLibraryFiles()
            }
            // A newer tap owns playback now; drop this stale build quietly.
            if (request != playRequestGen) return@launch
            if (queue.isNotEmpty()) {
                withContext(Dispatchers.Main) {
                    if (request == playRequestGen) {
                        player.replaceQueuePreservingPlayback(queue, tapped)
                    }
                }
            }
            // Persist the playback context backend-side (desktop _persist_source).
            try {
                settingsRepo.saveQueueSource(source)
            } catch (_: Exception) {
            }
        }
    }

    private fun generalLibraryFiles(): List<File> {
        val dir = engine.outputDir()
        val cached = try {
            metadataRepo.library.value.map { it.file }
        } catch (_: Exception) {
            emptyList()
        }
        if (cached.isNotEmpty()) {
            val files = cached.mapNotNull { name -> File(dir, name).takeIf { it.exists() } }
            if (files.isNotEmpty()) return files
        }
        return dir.listFiles { fl ->
            fl.isFile && fl.extension.equals("mp3", ignoreCase = true)
        }?.sortedBy { it.name } ?: emptyList()
    }

    /** Daily Mix Play / Shuffle-play (shuffled variant builds its own order). */
    private fun playDailyMix(
        songs: List<com.musicplayer.android.data.SongMeta>,
        date: String?,
        shuffle: Boolean
    ) {
        if (songs.isEmpty()) return
        previewPlayer.stop()
        val ordered = if (shuffle) songs.shuffled() else songs
        val first = ordered.first()
        playWithContext(
            first.file, ordered, null,
            com.musicplayer.android.playback.PlaybackSource("daily_mix", date)
        )
    }

    private fun playSong(fileName: String) {
        // Legacy entry points (playlist/history rows without a visible list):
        // fall back to the general library chain with no source (null =
        // playlist/general fallback logic, like desktop).
        playWithContext(fileName, null, null, null)
    }

    /** Desktop next_to_queue / add_to_queue per-song actions. */
    private fun queueFile(fileName: String, next: Boolean) {
        previewPlayer.stop()
        val target = resolveFileByName(fileName)
        if (!target.exists()) return
        if (next) player.playNext(target) else player.addToQueue(target)
    }

    override fun onResume() {
        super.onResume()
        // Activity recreation/backgrounding must not leave the player bar on
        // its last pre-background frame.
        if (::player.isInitialized) {
            player.refreshPosition()
        }
        // The unknown-apps settings page has no result callback; retry when
        // the user returns and the permission is now granted.
        if (::updateRepo.isInitialized) updateRepo.onResume()
    }

    override fun onDestroy() {
        // Player is process-lifetime (service-owned); nothing to release here.
        super.onDestroy()
    }

    /** Pull-once worker (also used by the Settings Pull button). */
    fun enqueuePull() {
        val req = OneTimeWorkRequestBuilder<PullWorker>()
            .setConstraints(Constraints(requiredNetworkType = NetworkType.CONNECTED))
            .build()
        WorkManager.getInstance(this).enqueueUniqueWork(
            PullWorker.UNIQUE_NAME,
            ExistingWorkPolicy.REPLACE,
            req
        )
    }

    /** Media notification needs runtime consent on API 33+; playback works regardless. */
    private fun requestNotificationPermission() {
        if (Build.VERSION.SDK_INT < 33) return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
        ) return
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }.launch(
            Manifest.permission.POST_NOTIFICATIONS
        )
    }
}
