package dev.vsum.listen

import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import dev.vsum.listen.player.NowPlaying
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.assertNull
import org.junit.Test

/** The UI's single source of truth for which item plays and whether it plays (auto-advance, Next, notification). */
class NowPlayingTest {
    private fun media(id: String) = MediaItem.Builder().setMediaId(id).build()

    @Test
    fun autoAdvanceTransitionMovesNowPlayingToTheNewItem() {
        val np = NowPlaying()
        np.set("a")                       // opened from the queue row
        assertEquals("a", np.id.value)
        np.onMediaItemTransition(media("b"), Player.MEDIA_ITEM_TRANSITION_REASON_AUTO)
        assertEquals("b", np.id.value)
        np.onMediaItemTransition(media("c"), Player.MEDIA_ITEM_TRANSITION_REASON_SEEK)   // Next / notification
        assertEquals("c", np.id.value)
        np.onMediaItemTransition(null, Player.MEDIA_ITEM_TRANSITION_REASON_PLAYLIST_CHANGED)
        assertNull(np.id.value)
    }

    @Test
    fun nowPlayingTracksIsPlayingForTheQueueBar() {
        val np = NowPlaying()
        assertFalse(np.playing.value)
        np.onIsPlayingChanged(true)
        assertTrue(np.playing.value)
        np.onIsPlayingChanged(false)
        assertFalse(np.playing.value)
        np.setPlaying(true)
        assertTrue(np.playing.value)
    }
}
