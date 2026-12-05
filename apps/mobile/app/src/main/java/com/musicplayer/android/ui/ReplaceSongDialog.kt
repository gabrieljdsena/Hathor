package com.musicplayer.android.ui

import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.musicplayer.android.data.MetadataRepository
import com.musicplayer.android.data.ReplaceCandidate
import com.musicplayer.android.data.SongMeta
import com.musicplayer.android.data.SongReplaceRepository
import com.musicplayer.android.playback.PreviewPlayer
import com.musicplayer.android.ui.theme.HathorColors
import com.musicplayer.android.ui.theme.HathorTextField
import com.musicplayer.android.ui.theme.hathorGlass
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Small bridge from the shared context menus to the MainActivity dialog. */
object SongReplaceRequest {
    private val _song = MutableStateFlow<SongMeta?>(null)
    val song: StateFlow<SongMeta?> = _song.asStateFlow()

    fun open(song: SongMeta) {
        _song.value = song
    }

    fun clear() {
        _song.value = null
    }
}

@Composable
fun ReplaceSongDialog(
    song: SongMeta,
    repo: SongReplaceRepository,
    metadata: MetadataRepository,
    onDismiss: () -> Unit,
) {
    val state by repo.state.collectAsState()
    val previewState by repo.previewState.collectAsState()
    var query by remember(song.file) {
        mutableStateOf(
            song.title + if (song.artist.isNotBlank() &&
                !song.artist.equals("Unknown", ignoreCase = true)
            ) " ${song.artist}" else ""
        )
    }
    var confirm by remember(song.file) { mutableStateOf(false) }

    LaunchedEffect(song.file) { repo.open(song) }
    DisposableEffect(Unit) { onDispose { repo.stopPreview() } }

    AlertDialog(
        onDismissRequest = {
            if (!state.busy) {
                repo.dismiss()
                onDismiss()
            }
        },
        title = {
            DialogTitleBar(
                title = "Replace song",
                onClose = {
                    if (!state.busy) {
                        repo.dismiss()
                        onDismiss()
                    }
                }
            )
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    SongCover(repo = metadata, fileName = song.file, size = 56.dp)
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            song.title.ifBlank { song.file },
                            style = MaterialTheme.typography.titleSmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            song.artist.takeIf { it.isNotBlank() } ?: "Unknown",
                            style = MaterialTheme.typography.bodySmall,
                            color = HathorColors.TextHint,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                Text(
                    "Keeps title, artist, album, year, genre, cover, lyrics, playlists, " +
                        "history and download date. Only the audio and YouTube link change. " +
                        "The filename stays the same.",
                    style = MaterialTheme.typography.bodySmall,
                    color = HathorColors.TextHint,
                )
                Row(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    HathorTextField(
                        value = query,
                        onValueChange = { query = it },
                        label = "YouTube search or URL",
                        modifier = Modifier.weight(1f),
                    )
                    Button(
                        onClick = { repo.search(query) },
                        enabled = !state.busy,
                    ) {
                        Icon(
                            Icons.Filled.Search,
                            contentDescription = null,
                            modifier = Modifier.size(18.dp),
                        )
                        Text(" Find")
                    }
                }

                state.error?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                }
                state.notice?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall, color = HathorColors.AccentBright)
                }

                if (state.searching) {
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        LinearProgressIndicator(modifier = Modifier.weight(1f))
                        Text("Searching…", style = MaterialTheme.typography.bodySmall)
                    }
                } else if (state.candidates.isNotEmpty()) {
                    LazyColumn(
                        modifier = Modifier.fillMaxWidth().heightIn(max = 280.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        items(state.candidates, key = { it.id }) { candidate ->
                            CandidateRow(
                                candidate = candidate,
                                selected = state.selected?.id == candidate.id,
                                previewState = previewState,
                                onSelect = { repo.select(candidate) },
                                onPreview = { repo.togglePreview(candidate) },
                            )
                        }
                    }
                }

                if (state.downloading) {
                    LinearProgressIndicator(
                        progress = { state.progress },
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Text(
                        "Downloading ${(state.progress * 100).toInt()}%",
                        style = MaterialTheme.typography.bodySmall,
                        color = HathorColors.TextHint,
                    )
                } else if (state.applying || state.pushing) {
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }
            }
        },
        confirmButton = {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                if (state.done && !state.pushing) {
                    Button(
                        onClick = {
                            repo.dismiss()
                            onDismiss()
                        },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = HathorColors.Accent,
                            contentColor = Color.White,
                        ),
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Close") }
                } else {
                    Button(
                        onClick = { confirm = true },
                        enabled = state.selected != null && !state.busy,
                        colors = ButtonDefaults.buttonColors(
                            containerColor = HathorColors.Accent,
                            contentColor = Color.White,
                        ),
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Replace selected") }
                    if (state.busy) {
                        TextButton(
                            onClick = { repo.cancel() },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("Cancel") }
                    } else {
                        TextButton(
                            onClick = {
                                repo.dismiss()
                                onDismiss()
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("Close") }
                    }
                }
            }
        },
    )

    val selected = state.selected
    if (confirm && selected != null && !state.busy) {
        AlertDialog(
            onDismissRequest = { confirm = false },
            title = { Text("Replace audio?") },
            text = {
                Text(
                    "Replace the audio of “${song.title}” with “${selected.title}”?\n\n" +
                        "Title, artist, album, cover, lyrics, playlists and history stay. " +
                        "The YouTube link and audio bytes change.",
                )
            },
            confirmButton = {
                Button(
                    onClick = {
                        confirm = false
                        repo.replace()
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = HathorColors.Accent,
                        contentColor = Color.White,
                    ),
                ) { Text("Replace") }
            },
            dismissButton = {
                TextButton(onClick = { confirm = false }) { Text("Cancel") }
            },
        )
    }
}

@Composable
private fun CandidateRow(
    candidate: ReplaceCandidate,
    selected: Boolean,
    previewState: PreviewPlayer.State,
    onSelect: () -> Unit,
    onPreview: () -> Unit,
) {
    val previewing = when (previewState) {
        is PreviewPlayer.State.Playing -> previewState.id == candidate.id
        is PreviewPlayer.State.Loading -> previewState.id == candidate.id
        else -> false
    }
    Row(
        modifier = Modifier.fillMaxWidth()
            .then(
                if (selected) Modifier.border(
                    1.dp,
                    HathorColors.Accent,
                    RoundedCornerShape(12.dp),
                ) else Modifier
            )
            .hathorGlass()
            .clickable(onClick = onSelect)
            .padding(6.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        UrlThumb(url = candidate.thumbnail.ifBlank { null }, size = 48.dp)
        Column(modifier = Modifier.weight(1f)) {
            Text(
                candidate.title,
                style = MaterialTheme.typography.bodyMedium,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                listOfNotNull(
                    candidate.uploader.takeIf { it.isNotBlank() },
                    formatDuration(candidate.durationSec),
                ).joinToString(" · "),
                style = MaterialTheme.typography.bodySmall,
                color = HathorColors.TextHint,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        IconButton(onClick = onPreview) {
            Icon(
                if (previewing) Icons.Filled.Stop else Icons.Filled.PlayArrow,
                contentDescription = if (previewing) "Stop preview" else "Preview candidate",
                tint = HathorColors.AccentBright,
            )
        }
        OutlinedButton(onClick = onSelect) {
            Text(if (selected) "Selected" else "Select")
        }
    }
}

private fun formatDuration(seconds: Long): String {
    if (seconds <= 0) return "—"
    val m = seconds / 60
    val s = seconds % 60
    return "%d:%02d".format(m, s)
}
