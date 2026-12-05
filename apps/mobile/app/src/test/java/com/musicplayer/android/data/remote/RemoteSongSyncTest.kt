package com.musicplayer.android.data.remote

import org.junit.Assert.assertEquals
import org.junit.Test

class RemoteSongSyncTest {

    @Test
    fun `a local pending replacement always wins`() {
        assertEquals(
            RemoteSongAction.KeepLocalPending,
            decideRemoteSongAction(
                localExists = true,
                localLink = "https://youtu.be/local",
                remoteLink = "https://youtu.be/remote",
                pendingLocal = true,
            ),
        )
    }

    @Test
    fun `a new remote song is inserted`() {
        assertEquals(
            RemoteSongAction.Insert,
            decideRemoteSongAction(
                localExists = false,
                localLink = null,
                remoteLink = "https://youtu.be/new",
                pendingLocal = false,
            ),
        )
    }

    @Test
    fun `a changed remote link wins over an old local link`() {
        assertEquals(
            RemoteSongAction.RemoteReplacement,
            decideRemoteSongAction(
                localExists = true,
                localLink = "https://youtu.be/old",
                remoteLink = "https://youtu.be/new",
                pendingLocal = false,
            ),
        )
        assertEquals(
            RemoteSongAction.RemoteReplacement,
            decideRemoteSongAction(
                localExists = true,
                localLink = null,
                remoteLink = "https://youtu.be/new",
                pendingLocal = false,
            ),
        )
    }

    @Test
    fun `matching links only fill missing bytes`() {
        assertEquals(
            RemoteSongAction.DownloadIfMissing,
            decideRemoteSongAction(
                localExists = true,
                localLink = "https://youtu.be/same",
                remoteLink = " https://youtu.be/same ",
                pendingLocal = false,
            ),
        )
    }

    @Test
    fun `an empty remote link never replaces local audio`() {
        assertEquals(
            RemoteSongAction.DownloadIfMissing,
            decideRemoteSongAction(
                localExists = true,
                localLink = "https://youtu.be/local",
                remoteLink = null,
                pendingLocal = false,
            ),
        )
        assertEquals(
            RemoteSongAction.DownloadIfMissing,
            decideRemoteSongAction(
                localExists = true,
                localLink = "https://youtu.be/local",
                remoteLink = "  ",
                pendingLocal = false,
            ),
        )
    }
}
