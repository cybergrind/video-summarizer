package dev.vsum.listen.ui

import android.app.Application
import android.content.ComponentName
import android.content.SharedPreferences
import android.util.Log
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import com.google.common.util.concurrent.MoreExecutors
import dev.vsum.listen.ListenApp
import dev.vsum.listen.data.Item
import dev.vsum.listen.data.RoomSyncStore
import dev.vsum.listen.logic.applySkip
import dev.vsum.listen.logic.playlistFor
import dev.vsum.listen.logic.queueOrder
import dev.vsum.listen.logic.resumeCandidate
import dev.vsum.listen.logic.upcoming
import dev.vsum.listen.model.Events
import dev.vsum.listen.player.NowPlaying
import dev.vsum.listen.player.PlaybackService
import dev.vsum.listen.player.toMediaItem
import dev.vsum.listen.sync.ServerApi
import dev.vsum.listen.sync.SyncResult
import dev.vsum.listen.sync.Syncer
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import java.io.File
import java.util.concurrent.TimeUnit

sealed interface Screen {
    data object Queue : Screen
    data class Player(val id: String) : Screen
    data class Summary(val id: String) : Screen
    data object Settings : Screen
}

class ListenViewModel(app: Application) : AndroidViewModel(app) {
    private val listenApp = app as ListenApp
    val db = listenApp.db
    val settings = listenApp.settings
    private val store = RoomSyncStore(db)

    /** Sorted by [queueOrder] (the DAO already orders the same way; sorting here keeps the rule in one place). */
    val items = db.items().observe().map { queueOrder(it) }.stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())
    val pendingEvents = db.events().observePending().stateIn(viewModelScope, SharingStarted.Eagerly, 0)

    var screen by mutableStateOf<Screen>(Screen.Queue)
    var syncing by mutableStateOf(false)
    var syncStep by mutableStateOf("")
    var lastSync by mutableStateOf(settings.lastSync)
    /** Written by PlaybackService on every item transition; mirrored here so the Continue card recomposes. */
    var lastPlayedId by mutableStateOf(settings.lastPlayedId)
        private set
    var toast by mutableStateOf<String?>(null)
    var controller by mutableStateOf<MediaController?>(null)
        private set
    /** Id of the item the controller is playing (Player.Listener.onMediaItemTransition); the player screen follows it. */
    val nowPlaying = NowPlaying()
    /** Debug hook: item id to play as soon as the controller is connected (see MainActivity). */
    var pendingPlayId: String? = null

    private val prefsListener = SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
        if (key == "last_played_id") lastPlayedId = settings.lastPlayedId
    }

    init {
        settings.addListener(prefsListener)
        viewModelScope.launch {
            items.collect { list ->
                Log.i(TAG, "items: " + list.joinToString { "${it.id}@${"%.1f".format(it.positionS)}${if (it.finished) "(done)" else ""}${if (it.skipped) "(skip)" else ""}" })
                pendingPlayId?.let { id -> list.firstOrNull { it.id == id }?.takeIf { controller != null }?.let { pendingPlayId = null; play(it) } }
            }
        }
    }

    /** What the Continue / Play all card offers (null = nothing playable). */
    fun resumeItem(): Item? = resumeCandidate(items.value, lastPlayedId)

    /** Play now if the controller and the row are ready, otherwise as soon as they are (debug intent hook). */
    fun playById(id: String) {
        val item = items.value.firstOrNull { it.id == id }
        if (controller != null && item != null) play(item) else { pendingPlayId = id; connectController() }
    }

    fun connectController() {
        if (controller != null) return
        val ctx = getApplication<Application>()
        val token = SessionToken(ctx, ComponentName(ctx, PlaybackService::class.java))
        val future = MediaController.Builder(ctx, token).buildAsync()
        future.addListener({
            controller = future.get().also { c ->
                c.addListener(nowPlaying)
                nowPlaying.set(c.currentMediaItem?.mediaId)
            }
            pendingPlayId?.let { id -> items.value.firstOrNull { it.id == id }?.let { pendingPlayId = null; play(it) } }
        }, MoreExecutors.directExecutor())
    }

    fun sync() {
        if (syncing) return
        syncing = true
        viewModelScope.launch {
            val client = OkHttpClient.Builder().connectTimeout(10, TimeUnit.SECONDS).readTimeout(60, TimeUnit.SECONDS).build()
            val syncer = Syncer(ServerApi(client, settings.baseUrl), store, File(getApplication<Application>().filesDir, "vsum"), settings.device)
            val result: SyncResult = try {
                syncer.sync { syncStep = it }
            } catch (e: Exception) {
                SyncResult(errors = listOf(e.message ?: e.toString()))
            }
            Log.i(TAG, "sync result: $result")
            if (result.manifest > 0 || result.ok) {
                lastSync = Events.nowIso().also { settings.lastSync = it }
            }
            toast = if (result.ok) "Synced: ${result.manifest} items, ${result.downloaded} downloaded, ${result.pushed} events sent"
            else "Sync: " + result.errors.joinToString("; ")
            syncStep = ""
            syncing = false
            refreshPlaylist()
        }
    }

    /** Play all / Continue: the last played unfinished item, else the first unfinished one, with everything after it. */
    fun playAll() {
        val start = resumeItem() ?: run { toast = "Nothing to play: sync first or un-skip something"; return }
        play(start)
    }

    /** Build the playlist (queue order, not skipped, unfinished) from [start] and play it from its saved position. */
    fun play(start: Item) {
        val c = controller ?: return
        val playlist = playlistFor(items.value, start.id) ?: run { toast = "Not playable (not downloaded or skipped)"; return }
        c.setMediaItems(playlist.items.map { it.toMediaItem() }, playlist.startIndex, (playlist.startPositionS * 1000).toLong())
        c.prepare()
        c.play()
        nowPlaying.set(start.id)
        Log.i(TAG, "play ${start.id} from ${playlist.startPositionS}s (${playlist.items.size} in playlist)")
        screen = Screen.Player(start.id)
    }

    /**
     * After a sync or a skip toggle the order / membership of upcoming items may have changed: swap them in the
     * live playlist without touching the item that is playing (Media3 replaceMediaItems keeps the current index intact).
     */
    fun refreshPlaylist() {
        val c = controller ?: return
        val current = c.currentMediaItem?.mediaId ?: return
        val idx = c.currentMediaItemIndex
        val next = upcoming(items.value, current)
        val have = (idx + 1 until c.mediaItemCount).map { c.getMediaItemAt(it).mediaId }
        if (have == next.map { it.id }) return
        c.replaceMediaItems(idx + 1, c.mediaItemCount, next.map { it.toMediaItem() })
        Log.i(TAG, "playlist refreshed: ${next.size} upcoming after $current")
    }

    /** Plain next: move on, do not judge the item. */
    fun next() {
        val c = controller ?: return
        if (c.hasNextMediaItem()) c.seekToNextMediaItem() else { c.pause(); toast = "End of queue" }
        (c.currentMediaItem?.mediaId)?.let { nowPlaying.set(it); screen = Screen.Player(it) }
    }

    fun previous() {
        val c = controller ?: return
        if (c.hasPreviousMediaItem()) c.seekToPreviousMediaItem() else c.seekTo(0)
        (c.currentMediaItem?.mediaId)?.let { nowPlaying.set(it); screen = Screen.Player(it) }
    }

    fun done(item: Item) {
        viewModelScope.launch {
            db.items().markFinished(item.id)
            db.events().add(Events.finished(item.id, settings.device))
            toast = "Marked done"
        }
        advancePast(item)
    }

    /** "Skip & don't come back": flag + skip event, then move on if it is playing. */
    fun skip(item: Item) {
        viewModelScope.launch {
            applySkip(store, item, settings.device, true)
            toast = "Skipped: ${item.title}"
            refreshPlaylist()
        }
        advancePast(item)
    }

    /** Row toggle on the queue screen; un-skip is local until the next sync prunes the row. */
    fun setSkipped(item: Item, skipped: Boolean) {
        viewModelScope.launch {
            applySkip(store, item, settings.device, skipped)
            toast = if (skipped) "Skipped (will not come back)" else "Back in the queue"
            refreshPlaylist()
        }
    }

    private fun advancePast(item: Item) {
        val c = controller ?: return
        if (c.currentMediaItem?.mediaId != item.id) return
        if (c.hasNextMediaItem()) {
            c.seekToNextMediaItem()
            c.currentMediaItem?.mediaId?.let { nowPlaying.set(it); screen = Screen.Player(it) }
        } else {
            c.stop()
            screen = Screen.Queue
        }
    }

    fun rate(item: Item, value: Int) {
        viewModelScope.launch {
            db.items().setRating(item.id, value)
            db.events().add(Events.rating(item.id, settings.device, value))
            toast = "Rated $value"
        }
    }

    fun note(item: Item, text: String) {
        if (text.isBlank()) return
        viewModelScope.launch {
            db.events().add(Events.note(item.id, settings.device, text.trim()))
            toast = "Note queued"
        }
    }

    override fun onCleared() {
        settings.removeListener(prefsListener)
        controller?.removeListener(nowPlaying)
        controller?.release()
        controller = null
    }

    companion object {
        const val TAG = "vsum.Sync"
    }
}
