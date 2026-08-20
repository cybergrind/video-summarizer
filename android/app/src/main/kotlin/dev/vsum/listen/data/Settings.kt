package dev.vsum.listen.data

import android.content.Context
import android.os.Build

const val DEFAULT_BASE_URL = "http://video.lan"

class Settings(context: Context) {
    private val prefs = context.getSharedPreferences("settings", Context.MODE_PRIVATE)

    var baseUrl: String
        get() = prefs.getString("base_url", DEFAULT_BASE_URL)!!.trimEnd('/')
        set(v) = prefs.edit().putString("base_url", v.trim().trimEnd('/')).apply()

    var device: String
        get() = prefs.getString("device", null) ?: Build.MODEL.lowercase().replace(Regex("[^a-z0-9]+"), "-")
        set(v) = prefs.edit().putString("device", v.trim()).apply()

    /** id of the item that was playing most recently (set by PlaybackService); drives the Continue card and notification resumption. */
    var lastPlayedId: String?
        get() = prefs.getString("last_played_id", null)
        set(v) = prefs.edit().putString("last_played_id", v).apply()

    var lastPlayedAt: String?
        get() = prefs.getString("last_played_at", null)
        set(v) = prefs.edit().putString("last_played_at", v).apply()

    fun addListener(l: android.content.SharedPreferences.OnSharedPreferenceChangeListener) = prefs.registerOnSharedPreferenceChangeListener(l)
    fun removeListener(l: android.content.SharedPreferences.OnSharedPreferenceChangeListener) = prefs.unregisterOnSharedPreferenceChangeListener(l)

    /** queue sort control, see [dev.vsum.listen.logic.QueueSort.key]. */
    var queueSort: String?
        get() = prefs.getString("queue_sort", null)
        set(v) = prefs.edit().putString("queue_sort", v).apply()

    var lastSync: String?
        get() = prefs.getString("last_sync", null)
        set(v) = prefs.edit().putString("last_sync", v).apply()
}
