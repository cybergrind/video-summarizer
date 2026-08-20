package dev.vsum.listen

import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import dev.vsum.listen.player.NowPlaying
import dev.vsum.listen.player.playerItemId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The player screen must follow the controller's current media item, not the id it was opened with. */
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
    fun playerScreenShowsNowPlayingAndFallsBackToOpenedId() {
        assertEquals("b", playerItemId(nowPlaying = "b", opened = "a"))
        assertEquals("a", playerItemId(nowPlaying = null, opened = "a"))
    }
}
