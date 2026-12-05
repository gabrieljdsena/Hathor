package com.musicplayer.android.data

import android.app.Application
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class, sdk = [34])
class SongReplacePendingTest {

    private lateinit var context: Context

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        context.getSharedPreferences("hathor", Context.MODE_PRIVATE)
            .edit().clear().commit()
    }

    @After
    fun tearDown() {
        context.getSharedPreferences("hathor", Context.MODE_PRIVATE)
            .edit().clear().commit()
    }

    @Test
    fun `mark and clear survive repeated set reads`() {
        SongReplacePending.mark(context, "a.mp3")
        SongReplacePending.mark(context, "b.mp3")
        assertEquals(setOf("a.mp3", "b.mp3"), SongReplacePending.files(context))

        SongReplacePending.clear(context, listOf("a.mp3"))
        assertEquals(setOf("b.mp3"), SongReplacePending.files(context))
    }

    @Test
    fun `clear ignores unknown files and empty input`() {
        SongReplacePending.mark(context, "a.mp3")
        SongReplacePending.clear(context, emptyList())
        SongReplacePending.clear(context, listOf("missing.mp3"))
        assertEquals(setOf("a.mp3"), SongReplacePending.files(context))
    }
}
