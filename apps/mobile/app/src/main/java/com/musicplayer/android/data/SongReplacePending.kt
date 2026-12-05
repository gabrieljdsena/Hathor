package com.musicplayer.android.data

import android.content.Context

/**
 * Files whose local audio + YouTube link were replaced but whose new bytes
 * have not reached the sync server yet. Kept outside Room on purpose: the
 * replacement itself must work even before a database migration runs, and
 * the marker is only transport state.
 */
object SongReplacePending {
    private const val PREFS = "hathor"
    private const val KEY = "pending_song_replacements"

    @Synchronized
    fun files(context: Context): Set<String> =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getStringSet(KEY, emptySet())
            ?.toSet()
            .orEmpty()

    @Synchronized
    fun mark(context: Context, file: String) {
        if (file.isBlank()) return
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val next = prefs.getStringSet(KEY, emptySet()).orEmpty().toMutableSet()
        next.add(file)
        prefs.edit().putStringSet(KEY, next).apply()
    }

    @Synchronized
    fun clear(context: Context, files: Collection<String>) {
        if (files.isEmpty()) return
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val next = prefs.getStringSet(KEY, emptySet()).orEmpty().toMutableSet()
        next.removeAll(files.toSet())
        prefs.edit().putStringSet(KEY, next).apply()
    }
}
