package com.musicplayer.android.playback

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PlaybackEndTest {

    @Test
    fun `position near the reported duration ends the stream`() {
        assertTrue(hasReachedStreamEnd(199_800, 200_000, isPlaying = true, wallElapsedMs = 199_800))
    }

    @Test
    fun `a stopped player ends the stream even when position reset to zero`() {
        // Some devices report currentPosition=0 from the completion callback.
        assertTrue(hasReachedStreamEnd(0, 200_000, isPlaying = false, wallElapsedMs = 200_000))
    }

    @Test
    fun `a stopped player is ignored during the startup grace period`() {
        assertFalse(hasReachedStreamEnd(0, 200_000, isPlaying = false, wallElapsedMs = 250))
    }

    @Test
    fun `a playing stream is never treated as ended by position alone`() {
        assertFalse(hasReachedStreamEnd(0, 200_000, isPlaying = true, wallElapsedMs = 60_000))
        assertFalse(hasReachedStreamEnd(-1, 200_000, isPlaying = true, wallElapsedMs = 60_000))
    }

    @Test
    fun `unknown duration still recovers when the player stops`() {
        assertTrue(hasReachedStreamEnd(-1, 0, isPlaying = false, wallElapsedMs = 1_000))
        assertFalse(hasReachedStreamEnd(-1, 0, isPlaying = true, wallElapsedMs = 60_000))
    }
}
