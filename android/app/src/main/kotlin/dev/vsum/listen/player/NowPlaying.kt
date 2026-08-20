package dev.vsum.listen.player

import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * The single source of truth for "which item is playing" on the UI side: a [Player.Listener] registered on the
 * MediaController, so auto-advance, Next/Prev and notification / headset controls all land in [id].
 * [set] mirrors the controller's masked state right after a local setMediaItems / seekToNext, before the
 * asynchronous transition callback arrives.
 */
class NowPlaying : Player.Listener {
    private val _id = MutableStateFlow<String?>(null)
    val id: StateFlow<String?> = _id

    /** Mirrors [Player.isPlaying] so the queue's now-playing bar and the player screen show one truth (notification included). */
    private val _playing = MutableStateFlow(false)
    val playing: StateFlow<Boolean> = _playing

    override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
        _id.value = mediaItem?.mediaId
    }

    override fun onIsPlayingChanged(isPlaying: Boolean) {
        _playing.value = isPlaying
    }

    fun set(id: String?) {
        _id.value = id
    }

    fun setPlaying(playing: Boolean) {
        _playing.value = playing
    }
}

/** What the player screen renders: the item that is playing, else the one it was opened with (nothing playing yet). */
fun playerItemId(nowPlaying: String?, opened: String): String = nowPlaying ?: opened
