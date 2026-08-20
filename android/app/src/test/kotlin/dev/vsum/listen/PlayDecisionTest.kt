package dev.vsum.listen

import dev.vsum.listen.logic.PlayDecision
import dev.vsum.listen.logic.playDecision
import dev.vsum.listen.player.NowPlaying
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Bug report: opening the card / Continue for the item that is already playing rewound it to the saved position. */
class PlayDecisionTest {
    @Test
    fun alreadyPlayingItemIsOnlyNavigatedTo() {
        assertEquals(PlayDecision.NavigateOnly, playDecision(currentId = "a", isPlaying = true, currentPositionS = 120.0, requestedId = "a", savedPositionS = 115.0))
        // even when the player sits at 0 (just started): never seek while it plays
        assertEquals(PlayDecision.NavigateOnly, playDecision("a", true, 0.0, "a", 115.0))
    }

    @Test
    fun pausedCurrentItemResumesWithoutSeeking() {
        assertEquals(PlayDecision.Resume(null), playDecision("a", false, 120.0, "a", 115.0))
        assertEquals(PlayDecision.Resume(null), playDecision("a", false, 120.0, "a", 0.0))
    }

    @Test
    fun pausedCurrentItemAtZeroSeeksToSavedPosition() {
        assertEquals(PlayDecision.Resume(115.0), playDecision("a", false, 0.0, "a", 115.0))
        assertEquals(PlayDecision.Resume(115.0), playDecision("a", false, 0.9, "a", 115.0))
        // nothing saved: plain resume from the start
        assertEquals(PlayDecision.Resume(null), playDecision("a", false, 0.0, "a", 0.0))
        assertEquals(PlayDecision.Resume(null), playDecision("a", false, 0.0, "a", 0.5))
    }

    @Test
    fun differentOrNoItemStartsAtSavedPosition() {
        assertEquals(PlayDecision.StartAt(42.0), playDecision("a", true, 120.0, "b", 42.0))
        assertEquals(PlayDecision.StartAt(42.0), playDecision("a", false, 120.0, "b", 42.0))
        assertEquals(PlayDecision.StartAt(0.0), playDecision(null, false, 0.0, "b", 0.0))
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
