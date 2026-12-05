package com.musicplayer.android.data.remote

/**
 * How a Songs row from the sync delta should be handled locally.
 *
 * Replacement policy requested for Replace:
 * - a local replacement that has not been pushed yet always stays local;
 * - otherwise a different non-empty remote link means another device
 *   replaced the song, so the remote replacement wins;
 * - finally, ordinary pulls only fetch bytes that are missing.
 */
internal enum class RemoteSongAction {
    KeepLocalPending,
    Insert,
    RemoteReplacement,
    DownloadIfMissing,
}

internal fun decideRemoteSongAction(
    localExists: Boolean,
    localLink: String?,
    remoteLink: String?,
    pendingLocal: Boolean,
): RemoteSongAction {
    if (pendingLocal) return RemoteSongAction.KeepLocalPending
    if (!localExists) return RemoteSongAction.Insert
    val remote = remoteLink?.trim().orEmpty()
    val local = localLink?.trim().orEmpty()
    if (remote.isNotEmpty() && remote != local) return RemoteSongAction.RemoteReplacement
    return RemoteSongAction.DownloadIfMissing
}
