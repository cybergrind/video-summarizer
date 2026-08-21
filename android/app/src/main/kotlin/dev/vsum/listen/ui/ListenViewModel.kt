package dev.vsum.listen.ui

import android.app.Application
import android.content.ComponentName
import android.content.SharedPreferences
import android.util.Log
import androidx.compose.foundation.lazy.LazyListState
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
import dev.vsum.listen.logic.applyDispute
import dev.vsum.listen.logic.applySkip
import dev.vsum.listen.logic.applyTag
import dev.vsum.listen.logic.MicAction
import dev.vsum.listen.logic.PlayerAction
import dev.vsum.listen.logic.PlayerState
import dev.vsum.listen.logic.followTransition
import dev.vsum.listen.logic.playAction
import dev.vsum.listen.logic.playerAction
import dev.vsum.listen.logic.MicState
import dev.vsum.listen.logic.QueueSort
import dev.vsum.listen.logic.SortScrollReset
import dev.vsum.listen.logic.micState
import dev.vsum.listen.logic.onMicPress
import dev.vsum.listen.logic.RatingDebouncer
import dev.vsum.listen.logic.RecordingPlaybackPolicy
import androidx.media3.common.Player
import dev.vsum.listen.logic.awaitingTranscript
import dev.vsum.listen.logic.capBytes
import dev.vsum.listen.logic.playlistFor
import dev.vsum.listen.logic.queueOrder
import dev.vsum.listen.logic.resumeCandidate
import dev.vsum.listen.logic.upcoming
import dev.vsum.listen.model.Segment
import dev.vsum.listen.model.segmentsFrom
import dev.vsum.listen.model.segmentsJson
import dev.vsum.listen.logic.USER_MARK_BACK_S
import dev.vsum.listen.logic.formatClock
import dev.vsum.listen.model.AudioUpload
import dev.vsum.listen.model.UploadKind
import dev.vsum.listen.model.Event
import dev.vsum.listen.model.Events
import dev.vsum.listen.player.NowPlaying
import dev.vsum.listen.player.PlaybackService
import dev.vsum.listen.player.toMediaItem
import dev.vsum.listen.logic.PullRefresh
import dev.vsum.listen.sync.ServerApi
import dev.vsum.listen.sync.SyncResult
import dev.vsum.listen.sync.Syncer
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import java.io.File
import java.util.concurrent.TimeUnit

sealed interface Screen {
    data object Queue : Screen
    data class Player(val id: String) : Screen
    data class Summary(val id: String) : Screen
    data object Settings : Screen
    data object Asks : Screen
}

/** The queue list together with the sort it was ordered by. */
data class OrderedQueue(val sort: QueueSort, val items: List<Item>)

class ListenViewModel(app: Application) : AndroidViewModel(app) {
    private val listenApp = app as ListenApp
    val db = listenApp.db
    val settings = listenApp.settings
    private val store = RoomSyncStore(db)

    /** Scroll position of the queue list, kept across screen changes and sync refreshes (rows are keyed by id). */
    val queueListState = LazyListState()
    /** The queue's sort control; persisted, applied to the list, the playlist and the Continue card alike. */
    val sort = MutableStateFlow(QueueSort.parse(settings.queueSort))
    /** Sorted by [queueOrder] for the current [sort] (the DAO orders by the default; sorting here keeps the rule in one place), tagged with that sort. */
    val orderedQueue = db.items().observe().combine(sort) { list, s -> OrderedQueue(s, queueOrder(list, s)) }
        .stateIn(viewModelScope, SharingStarted.Eagerly, OrderedQueue(sort.value, emptyList()))
    val items = orderedQueue.map { it.items }.stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())
    /** "Skipped (N)" chip on the queue: reveal skipped rows (grey, with the un-skip toggle); off by default, not persisted. */
    var showSkipped by mutableStateOf(false)
    /** Armed by [setSort]; QueueScreen scrolls to the top once the list for the new sort has composed (see [SortScrollReset]). */
    val scrollReset = SortScrollReset()
    val pendingEvents = db.events().observePending().stateIn(viewModelScope, SharingStarted.Eagerly, 0)
    val pendingUploads = db.uploads().observePending().stateIn(viewModelScope, SharingStarted.Eagerly, 0)
    val uploads = db.uploads().observe().stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())
    val remoteEvents = db.remoteEvents().observe().stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())
    val asks = db.events().observeAsks().stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())
    /** Item whose feedback sheet is open (from a queue row or the player), null = closed. */
    var feedbackFor by mutableStateOf<String?>(null)
    var askDialog by mutableStateOf(false)

    var screen by mutableStateOf<Screen>(Screen.Queue)
    /** Ad auto-skip settings (persisted in [Settings]); the service reads the prefs directly on every tick. */
    var skipAds by mutableStateOf(settings.skipAds)
        private set
    var skipCategories by mutableStateOf(settings.skipCategories)
        private set
    /** What the queue caption / seek-bar markers count: the enabled categories (empty when the toggle is off). */
    val enabledSkipCategories: Set<String> get() = if (skipAds) skipCategories else emptySet()

    fun toggleSkipAds(on: Boolean) { settings.skipAds = on; skipAds = on; Log.i(TAG, "skip ads: $on") }

    fun setSkipCategory(category: String, on: Boolean) {
        val next = if (on) skipCategories + category else skipCategories - category
        settings.skipCategories = next; skipCategories = next
        Log.i(TAG, "skip categories: ${next.sorted()}")
    }

    /** Debug hook: `--es fake_segments <id>:<start>-<end>[,<start>-<end>]` injects sponsor segments locally until the next sync. */
    fun fakeSegments(spec: String) {
        val (id, spans) = spec.split(":", limit = 2).let { it[0] to it.getOrElse(1) { "" } }
        val segs = spans.split(",").filter { it.contains("-") }.map { span ->
            val (a, b) = span.split("-", limit = 2)
            Segment(a.toDouble(), b.toDouble(), "sponsor", "llm", 1.0, "fake")
        }
        viewModelScope.launch {
            db.items().setSegments(id, segmentsJson(segs))
            Log.i(TAG, "fake segments for $id: ${segs.joinToString { "${it.startS}-${it.endS}" }}")
        }
    }

    fun seekTo(seconds: Double) { controller?.seekTo((seconds * 1000).toLong()); Log.i(TAG, "seek to ${seconds}s") }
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
    /** Pause while a voice note records, resume afterwards unless the user changed playback meanwhile (see [RecordingPlaybackPolicy]). */
    private val recordingPolicy = RecordingPlaybackPolicy()
    private val recordingListener = object : Player.Listener {
        override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
            Log.i(TAG, "playWhenReady=$playWhenReady reason=$reason")
            recordingPolicy.onPlayWhenReadyChanged(playWhenReady)
        }
    }
    // --- microphone permission: the request must come from the Activity (registerForActivityResult), not from the
    //     bottom-sheet's dialog window; MainActivity wires [requestMicPermission] / [openAppSettings] and reports back.
    var micGranted by mutableStateOf(false)
        private set
    private var micDeniedOnce by mutableStateOf(false)
    private var micCanAskAgain by mutableStateOf(true)
    var requestMicPermission: () -> Unit = {}
    var openAppSettings: () -> Unit = {}
    val micState: MicState get() = micState(micGranted, micDeniedOnce, micCanAskAgain)

    /** Called by the activity on start/resume with checkSelfPermission (the user may have changed it in Settings). */
    fun refreshMic(granted: Boolean) { micGranted = granted }

    /** Result of the system dialog ([canAskAgain] = shouldShowRequestPermissionRationale afterwards). */
    fun onMicResult(granted: Boolean, canAskAgain: Boolean) {
        micGranted = granted
        if (!granted) { micDeniedOnce = true; micCanAskAgain = canAskAgain }
        Log.i(TAG, "mic permission result: granted=$granted canAskAgain=$canAskAgain -> $micState")
    }

    /** The mic button was pressed while not READY: ask the system, or send the user to app settings when it will not ask any more. */
    fun micPressed(): MicAction = onMicPress(micState).also {
        when (it) {
            MicAction.REQUEST_PERMISSION -> requestMicPermission()
            MicAction.OPEN_SETTINGS -> { toast = "Microphone is blocked for this app: allow it in Settings"; openAppSettings() }
            MicAction.START_RECORDING -> Unit
        }
    }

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
        // auto-advance / notification Next: a card that shows the item that moved on follows it; other cards stay put
        viewModelScope.launch {
            var previous: String? = nowPlaying.id.value
            nowPlaying.id.collect { current ->
                screen = followTransition(screen, previous, current)
                previous = current
            }
        }
    }

    fun setSort(s: QueueSort) {
        sort.value = s
        settings.queueSort = s.key
        scrollReset.onSortChanged(s)
        refreshPlaylist()
    }

    /** Back gesture / button: Summary → its player, everything else → the queue (the activity only exits from the queue). */
    fun back() {
        screen = when (val s = screen) {
            is Screen.Summary -> Screen.Player(s.id)
            else -> Screen.Queue
        }
    }

    /** What the Continue / Play all card offers (null = nothing playable). */
    fun resumeItem(): Item? = resumeCandidate(items.value, lastPlayedId, sort.value)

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
                c.addListener(recordingListener)
                nowPlaying.set(c.currentMediaItem?.mediaId)
                nowPlaying.setPlaying(c.isPlaying)
            }
            pendingPlayId?.let { id -> items.value.firstOrNull { it.id == id }?.let { pendingPlayId = null; play(it) } }
        }, MoreExecutors.directExecutor())
    }

    /** Pull-down on the queue / Asks list: the Sync button by another gesture ([PullRefresh]). */
    val pullRefresh = PullRefresh({ syncing }) { sync() }

    fun sync() {
        if (syncing) return
        syncing = true
        viewModelScope.launch {
            val client = OkHttpClient.Builder().connectTimeout(10, TimeUnit.SECONDS).readTimeout(60, TimeUnit.SECONDS).build()
            val syncer = Syncer(ServerApi(client, settings.baseUrl), store, File(getApplication<Application>().filesDir, "vsum"), settings.device, capBytes(settings.storageCapGb))
            val result: SyncResult = try {
                syncer.sync { syncStep = it }
            } catch (e: Exception) {
                SyncResult(errors = listOf(e.message ?: e.toString()))
            }
            Log.i(TAG, "sync result: $result")
            if (result.manifest > 0 || result.ok) {
                lastSync = Events.nowIso().also { settings.lastSync = it }
            }
            toast = if (result.ok) "Synced: ${result.manifest} items, ${result.downloaded} downloaded, ${result.pushed} events sent" +
                (if (result.uploaded > 0) ", ${result.uploaded} voice notes" else "")
            else "Sync: " + result.errors.joinToString("; ")
            syncStep = ""
            syncing = false
            refreshPlaylist()
        }
    }

    /** Queue row tap: open the card only; playback starts from the card's Play button (never from a row tap). */
    fun open(item: Item) {
        screen = Screen.Player(item.id)
        Log.i(TAG, "open ${item.id}: card only")
    }

    /** Play all / Continue: the last played unfinished item, else the first unfinished one, with everything after it. */
    fun playAll() {
        val start = resumeItem() ?: run { toast = "Nothing to play: sync first or un-skip something"; return }
        play(start)
    }

    /** Snapshot of the controller for the decision functions in logic/Playback.kt. */
    private fun playerState(): PlayerState? = controller?.let { PlayerState(it.currentMediaItem?.mediaId, it.playWhenReady, it.currentPosition / 1000.0) }

    private fun savedPosition(item: Item): Double = if (item.finished) 0.0 else item.positionS

    /**
     * Continue card / now-playing bar title / `--es play` (not the queue row, see [open]): [playAction] — the item that
     * already plays is only navigated to (never restarted, bug report: "it rewinds a few seconds"), the paused current
     * item resumes in place, anything else rebuilds the playlist and seeks to the saved position.
     */
    fun play(start: Item) {
        if (controller == null) return
        perform(start, playAction(start.id, playerState(), savedPosition(start)))
    }

    /** The card's Play/Pause button for the item *the card shows*: [playerAction] — pause it if it plays, else start/resume it. */
    fun toggleForItem(item: Item) {
        if (controller == null) return
        perform(item, playerAction(item.id, playerState(), savedPosition(item)))
    }

    /** Now-playing bar button: toggles whatever the controller holds (same as the notification button). */
    fun toggleNowPlaying() {
        val c = controller ?: return
        if (c.playWhenReady) { c.pause(); Log.i(TAG, "toggle: pause") } else { c.play(); Log.i(TAG, "toggle: play") }
    }

    private fun perform(item: Item, action: PlayerAction) {
        val c = controller ?: return
        when (action) {
            PlayerAction.NavigateOnly -> Log.i(TAG, "play ${item.id}: already playing, navigate only")
            PlayerAction.Pause -> { c.pause(); Log.i(TAG, "play ${item.id}: paused") }
            is PlayerAction.Resume -> {
                action.seekToS?.let { c.seekTo((it * 1000).toLong()) }
                c.play()
                Log.i(TAG, "play ${item.id}: resumed" + (action.seekToS?.let { " from ${it}s" } ?: " in place"))
            }
            is PlayerAction.StartAt -> {
                val playlist = playlistFor(items.value, item.id, sort.value) ?: run { toast = "Not playable (not downloaded or skipped)"; return }
                c.setMediaItems(playlist.items.map { it.toMediaItem() }, playlist.startIndex, (playlist.startPositionS * 1000).toLong())
                c.prepare()
                c.play()
                Log.i(TAG, "play ${item.id} from ${playlist.startPositionS}s (${playlist.items.size} in playlist)")
            }
        }
        nowPlaying.set(c.currentMediaItem?.mediaId ?: item.id)
        screen = Screen.Player(item.id)
    }

    /**
     * After a sync or a skip toggle the order / membership of upcoming items may have changed: swap them in the
     * live playlist without touching the item that is playing (Media3 replaceMediaItems keeps the current index intact).
     */
    fun refreshPlaylist() {
        val c = controller ?: return
        val current = c.currentMediaItem?.mediaId ?: return
        val idx = c.currentMediaItemIndex
        val next = upcoming(items.value, current, sort.value)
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

    /** "Skip & don't come back": flag + skip event + local audio deleted ([applySkip]), then move on if it is playing. */
    fun skip(item: Item) {
        viewModelScope.launch {
            applySkip(store, item, settings.device, true)
            toast = "Skipped: ${item.title}"
            refreshPlaylist()
        }
        advancePast(item)
    }

    /** Row toggle on the queue screen; skip frees the audio at once, un-skip is local and re-downloads on the next sync. */
    fun setSkipped(item: Item, skipped: Boolean) {
        viewModelScope.launch {
            if (skipped) advancePast(item)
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

    private val ratingDebounce = RatingDebouncer(RATING_SETTLE_MS)
    private var ratingJob: Job? = null

    /** Slider steps arrive here; one `rating` event is sent per interaction (after the slider rested, or on [flushRating]). */
    fun rate(item: Item, value: Int) {
        ratingDebounce.offer(item.id, value, item.rating, System.currentTimeMillis())?.let { commitRating(it) }
        ratingJob?.cancel()
        ratingJob = viewModelScope.launch {
            delay(RATING_SETTLE_MS)
            ratingDebounce.settled(System.currentTimeMillis())?.let { commitRating(it) }
        }
    }

    /** The sheet closed: send whatever rating is still waiting. */
    fun flushRating() {
        ratingJob?.cancel()
        ratingDebounce.flush()?.let { commitRating(it) }
    }

    private fun commitRating(p: RatingDebouncer.Pending) {
        viewModelScope.launch {
            db.items().setRating(p.video, p.value)
            db.events().add(Events.rating(p.video, settings.device, p.value))
            toast = "Rated ${p.value}"
        }
    }

    /** "Reopen" on a done ask: queue `ask_reopen {ask: <id>}`; the list shows it open again at once. */
    fun reopenAsk(ask: Event) {
        viewModelScope.launch {
            db.events().add(Events.askReopen(settings.device, ask.id))
            toast = "Ask reopened"
        }
    }

    /** [positionS] = playback position when taken from the player (null from the queue). */
    fun note(item: Item, text: String, positionS: Double? = null) {
        if (text.isBlank()) return
        viewModelScope.launch {
            db.events().add(Events.note(item.id, settings.device, text.trim(), positionS))
            toast = "Note queued"
        }
    }

    /**
     * "Mark ad": queue `ad_mark` at the current position and apply the [USER_MARK_BACK_S]-second span locally at once
     * (source `user`, so a replay skips it before the next sync brings the server's merged segments).
     */
    fun markAd(item: Item) {
        val pos = positionOf(item)
        val span = Segment((pos - USER_MARK_BACK_S).coerceAtLeast(0.0), pos, "sponsor", "user", 1.0, "marked on phone")
        viewModelScope.launch {
            db.events().add(Events.adMark(item.id, settings.device, pos))
            db.items().setSegments(item.id, segmentsJson(segmentsFrom(item.segments) + span))
            Log.i(TAG, "ad marked on ${item.id} at ${"%.1f".format(pos)}s -> ${span.startS}-${span.endS}")
            toast = "Ad marked (${formatClock(span.startS)}–${formatClock(span.endS)})"
        }
    }

    /** Playback position of [item] if it is the one playing, else its saved position (for notes / voice notes). */
    fun positionOf(item: Item): Double {
        val c = controller
        return if (c != null && c.currentMediaItem?.mediaId == item.id) c.currentPosition / 1000.0 else item.positionS
    }

    fun ask(text: String, video: String? = null) {
        if (text.isBlank()) return
        viewModelScope.launch {
            db.events().add(Events.ask(settings.device, text.trim(), video))
            toast = "Ask queued"
        }
    }

    /** "Disagree" with a skip/demote verdict: dispute event + playable again locally. */
    fun dispute(item: Item, text: String? = null) {
        viewModelScope.launch {
            applyDispute(store, item, settings.device, text)
            toast = "Disputed: ${item.verdict}"
            refreshPlaylist()
        }
    }

    fun toggleTag(item: Item, tag: String, on: Boolean) {
        viewModelScope.launch { applyTag(store, item, settings.device, tag, on) }
    }

    /** A voice-note hold starts: pause playback if it is playing (the mic must not hear the episode). */
    fun recordingStarted() {
        val c = controller
        val playing = c != null && c.isPlaying
        if (recordingPolicy.onRecordStart(playing)) { c?.pause(); Log.i(TAG, "recording: paused playback") }
        else Log.i(TAG, "recording: playback not playing, nothing to pause")
    }

    /** The hold ended (clip, dropped, cancel or failure): resume only if we paused it and the user left it alone. */
    fun recordingEnded() {
        if (recordingPolicy.onRecordEnd()) { controller?.play(); Log.i(TAG, "recording ended: resumed playback") }
        else Log.i(TAG, "recording ended: playback left as is")
    }

    /**
     * A finished recording: queue the upload job (sent on the next sync, retried until the server accepts it).
     * [kind] = [UploadKind.NOTE] for a voice note on [item], [UploadKind.ASK] for an audio ask ([item] may be null: not tied to a video).
     */
    fun addVoiceNote(item: Item?, file: File, positionS: Double, kind: String = UploadKind.NOTE) {
        viewModelScope.launch {
            db.uploads().save(AudioUpload(java.util.UUID.randomUUID().toString(), item?.id, settings.device, Events.nowIso(), positionS.coerceAtLeast(0.0), file.path, kind = kind))
            toast = (if (kind == UploadKind.ASK) "Audio ask queued" else "Voice note queued") + " (${file.length() / 1024} KB)"
            Log.i(TAG, "queued $kind clip ${file.name} for ${item?.id}")
        }
    }

    /** Asks screen: read the server log once if an audio ask still waits for its transcript (same rule as the sheet). */
    fun refreshAskTranscripts() {
        if (awaitingTranscript(uploads.value.filter { it.kind == UploadKind.ASK }, remoteEvents.value).isEmpty()) return
        viewModelScope.launch {
            runCatching {
                val client = OkHttpClient.Builder().connectTimeout(5, TimeUnit.SECONDS).readTimeout(20, TimeUnit.SECONDS).build()
                val fetched = withContext(Dispatchers.IO) { ServerApi(client, settings.baseUrl).events() }
                db.remoteEvents().save(fetched)
            }.onFailure { Log.i(TAG, "ask transcript refresh skipped: ${it.message}") }
        }
    }

    /** Sheet open: if some voice note still waits for its transcript, read the server log once (not a poll loop). */
    fun refreshTranscripts(videoId: String) {
        val waiting = awaitingTranscript(uploads.value.filter { it.video == videoId }, remoteEvents.value)
        if (waiting.isEmpty()) return
        viewModelScope.launch {
            runCatching {
                val client = OkHttpClient.Builder().connectTimeout(5, TimeUnit.SECONDS).readTimeout(20, TimeUnit.SECONDS).build()
                val fetched = withContext(Dispatchers.IO) { ServerApi(client, settings.baseUrl).events(videoId) }
                db.remoteEvents().save(fetched)
            }.onFailure { Log.i(TAG, "transcript refresh skipped: ${it.message}") }
        }
    }

    override fun onCleared() {
        settings.removeListener(prefsListener)
        controller?.removeListener(nowPlaying)
        controller?.removeListener(recordingListener)
        controller?.release()
        controller = null
    }

    companion object {
        const val TAG = "vsum.Sync"
        const val RATING_SETTLE_MS = 700L
    }
}
