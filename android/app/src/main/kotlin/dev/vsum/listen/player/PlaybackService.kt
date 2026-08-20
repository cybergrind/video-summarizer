package dev.vsum.listen.player

import android.content.Intent
import android.util.Log
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSession.MediaItemsWithStartPosition
import androidx.media3.session.MediaSessionService
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.SettableFuture
import dev.vsum.listen.ListenApp
import dev.vsum.listen.data.AppDatabase
import dev.vsum.listen.data.Item
import dev.vsum.listen.logic.SkipDecision
import dev.vsum.listen.logic.SkipTracker
import dev.vsum.listen.logic.isFinished
import dev.vsum.listen.logic.skipMessage
import dev.vsum.listen.model.Segment
import dev.vsum.listen.model.segmentsFrom
import android.widget.Toast
import dev.vsum.listen.logic.playlistFor
import dev.vsum.listen.logic.resumeCandidate
import dev.vsum.listen.model.Events
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import java.io.File

/** Media3 item for a queue row; the media id is the video id so every callback can find the Room row. */
fun Item.toMediaItem(): MediaItem =
    MediaItem.Builder().setMediaId(id).setUri(File(audioPath!!).toURI().toString())
        .setMediaMetadata(MediaMetadata.Builder().setTitle(title).setArtist(channel ?: run).build())
        .build()

/**
 * Background player (plan A3). Media3 builds the notification / lock-screen controls.
 * Persists the position to Room every 5 s, on pause (incl. headphone unplug), and synchronously on destroy;
 * remembers the last played id for the Continue card; emits `finished` at >= 95 % or at playlist item end.
 * After process death the notification / Bluetooth play button rebuilds the playlist via [onPlaybackResumption].
 */
class PlaybackService : MediaSessionService() {
    private lateinit var player: ExoPlayer
    private lateinit var session: MediaSession
    private lateinit var db: AppDatabase
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var ticker: Job? = null
    private var skipTicker: Job? = null
    private var currentId: String? = null
    /** ad segments of the current item (loaded on transition, re-read when the row changes) + per-playback skip state. */
    private var segments: List<Segment> = emptyList()
    private var segmentsOf: String? = null
    private val skips = SkipTracker()

    override fun onCreate() {
        super.onCreate()
        db = (application as ListenApp).db
        player = ExoPlayer.Builder(this).setHandleAudioBecomingNoisy(true).build()
        session = MediaSession.Builder(this, player).setCallback(object : MediaSession.Callback {
            override fun onPlaybackResumption(
                mediaSession: MediaSession,
                controller: MediaSession.ControllerInfo,
            ): ListenableFuture<MediaItemsWithStartPosition> {
                val future = SettableFuture.create<MediaItemsWithStartPosition>()
                scope.launch {
                    val items = db.items().all()
                    val start = resumeCandidate(items, (application as ListenApp).settings.lastPlayedId)
                    val playlist = start?.let { playlistFor(items, it.id) }
                    if (playlist == null) {
                        future.setException(IllegalStateException("nothing to resume"))
                    } else {
                        Log.i(TAG, "resumption: ${start.id} from ${playlist.startPositionS}s (${playlist.items.size} items)")
                        future.set(MediaItemsWithStartPosition(playlist.items.map { it.toMediaItem() }, playlist.startIndex, (playlist.startPositionS * 1000).toLong()))
                    }
                }
                return future
            }
        }).build()
        player.addListener(object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) {
                if (isPlaying) { startTicker(); startSkipTicker() } else { ticker?.cancel(); skipTicker?.cancel(); savePosition() }
            }

            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                val previous = currentId
                currentId = mediaItem?.mediaId
                if (reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO && previous != null) finish(previous)
                skips.reset()
                segmentsOf = null
                val id = currentId ?: return
                val settings = (application as ListenApp).settings
                settings.lastPlayedId = id
                settings.lastPlayedAt = Events.nowIso()
                // resume the item we moved to (Next/Prev/auto-advance), unless it was already finished
                scope.launch {
                    val item = db.items().get(id) ?: return@launch
                    if (item.positionS > 1 && !item.finished && player.currentMediaItem?.mediaId == id && player.currentPosition < 1000) {
                        player.seekTo((item.positionS * 1000).toLong())
                    }
                }
            }

            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_ENDED) currentId?.let { finish(it) }
            }
        })
    }

    private fun startTicker() {
        ticker?.cancel()
        ticker = scope.launch {
            while (isActive) {
                delay(5_000)
                savePosition()
            }
        }
    }

    /**
     * Auto-skip (feature "mark ads"): every 500 ms while playing, ask [SkipTracker] whether the position sits inside an
     * enabled segment; if so jump to its end, toast, log `vsum.Skip`, and persist the position (dirty → `progress` event on sync).
     */
    private fun startSkipTicker() {
        skipTicker?.cancel()
        skipTicker = scope.launch {
            var tick = 0
            while (isActive) {
                delay(500)
                val id = player.currentMediaItem?.mediaId ?: continue
                // re-read every 5 s too: a sync or the fake_segments hook may rewrite the row while it plays
                if (segmentsOf != id || tick++ % 10 == 0) {
                    val fresh = segmentsOf != id
                    segments = db.items().get(id)?.let { segmentsFrom(it.segments) }.orEmpty()
                    segmentsOf = id
                    if (fresh && segments.isNotEmpty()) Log.i(SKIP_TAG, "$id: ${segments.size} segments " + segments.joinToString { "${it.category} ${it.startS}-${it.endS}" })
                }
                if (segments.isEmpty()) continue
                val enabled = (application as ListenApp).settings.enabledSkipCategories
                val d = skips.tick(player.currentPosition / 1000.0, segments, enabled)
                if (d is SkipDecision.Skip) {
                    player.seekTo((d.toS * 1000).toLong())
                    Log.i(SKIP_TAG, "skipped ${d.segment.category} ${d.segment.startS}-${d.segment.endS}")
                    Toast.makeText(this@PlaybackService, skipMessage(d.segment), Toast.LENGTH_SHORT).show()
                    savePosition()
                }
            }
        }
    }

    private fun savePosition() {
        val id = player.currentMediaItem?.mediaId ?: return
        val posS = player.currentPosition / 1000.0
        val durS = if (player.duration > 0) player.duration / 1000.0 else null
        scope.launch {
            db.items().savePosition(id, posS)
            val item = db.items().get(id) ?: return@launch
            if (!item.finished && isFinished(posS, durS ?: item.duration)) finish(id)
        }
    }

    private fun finish(id: String) {
        val device = (application as ListenApp).settings.device
        scope.launch {
            val item = db.items().get(id) ?: return@launch
            if (item.finished) return@launch
            db.items().markFinished(id)
            db.events().add(Events.finished(id, device))
            Log.i(TAG, "finished $id")
        }
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession = session

    override fun onTaskRemoved(rootIntent: Intent?) {
        if (!player.playWhenReady || player.mediaItemCount == 0) stopSelf()
    }

    override fun onDestroy() {
        ticker?.cancel()
        skipTicker?.cancel()
        // synchronous: the coroutine scope is cancelled right after, a launched write would be lost
        player.currentMediaItem?.mediaId?.let { id ->
            val posS = player.currentPosition / 1000.0
            runBlocking { db.items().savePosition(id, posS) }
            Log.i(TAG, "saved $id@${"%.1f".format(posS)} on destroy")
        }
        session.release()
        player.release()
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        const val TAG = "vsum.Playback"
        const val SKIP_TAG = "vsum.Skip"
    }
}
