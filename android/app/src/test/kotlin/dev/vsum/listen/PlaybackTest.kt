package dev.vsum.listen

import dev.vsum.listen.logic.PlayerAction
import dev.vsum.listen.logic.PlayerState
import dev.vsum.listen.logic.buttonLabel
import dev.vsum.listen.logic.followTransition
import dev.vsum.listen.logic.playAction
import dev.vsum.listen.logic.playerAction
import dev.vsum.listen.ui.Screen
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Bug report: while A played (or after it was paused/stopped) tapping row B opened A's card and the button toggled A,
 * so B could never be selected. Every playback decision is taken here, keyed on the *screen's* item vs the player state.
 */
class PlaybackTest {
    private fun playing(id: String, posS: Double = 120.0) = PlayerState(id = id, playing = true, positionS = posS)
    private fun paused(id: String, posS: Double = 120.0) = PlayerState(id = id, playing = false, positionS = posS)

    // --- card button: toggle for THIS item ---

    @Test
    fun otherItemPlayingStartsThisItemAtItsSavedPosition() {
        assertEquals(PlayerAction.StartAt(42.0), playerAction("b", playing("a"), savedPositionS = 42.0))
        assertEquals(PlayerAction.StartAt(42.0), playerAction("b", paused("a"), savedPositionS = 42.0))
        assertEquals(PlayerAction.StartAt(0.0), playerAction("b", paused("a"), savedPositionS = 0.0))
    }

    @Test
    fun thisItemPlayingPauses() {
        assertEquals(PlayerAction.Pause, playerAction("a", playing("a"), savedPositionS = 115.0))
        assertEquals(PlayerAction.Pause, playerAction("a", playing("a", 0.0), savedPositionS = 115.0))
    }

    @Test
    fun thisItemPausedResumesInPlace() {
        assertEquals(PlayerAction.Resume(null), playerAction("a", paused("a"), savedPositionS = 115.0))
        assertEquals(PlayerAction.Resume(null), playerAction("a", paused("a"), savedPositionS = 0.0))
    }

    @Test
    fun thisItemPausedAtZeroResumesFromSavedPosition() {
        assertEquals(PlayerAction.Resume(115.0), playerAction("a", paused("a", 0.0), savedPositionS = 115.0))
        assertEquals(PlayerAction.Resume(115.0), playerAction("a", paused("a", 0.9), savedPositionS = 115.0))
        assertEquals(PlayerAction.Resume(null), playerAction("a", paused("a", 0.0), savedPositionS = 0.0))
        assertEquals(PlayerAction.Resume(null), playerAction("a", paused("a", 0.0), savedPositionS = 0.5))
    }

    @Test
    fun nothingPlayingStartsThisItem() {
        assertEquals(PlayerAction.StartAt(42.0), playerAction("b", null, savedPositionS = 42.0))
        assertEquals(PlayerAction.StartAt(42.0), playerAction("b", PlayerState(null, false, 0.0), savedPositionS = 42.0))
    }

    // --- "play this" (Continue card, now-playing bar title, --es play): never restarts, never pauses ---

    @Test
    fun playRequestForThePlayingItemOnlyNavigates() {
        assertEquals(PlayerAction.NavigateOnly, playAction("a", playing("a"), savedPositionS = 115.0))
        assertEquals(PlayerAction.NavigateOnly, playAction("a", playing("a", 0.0), savedPositionS = 115.0))
        assertEquals(PlayerAction.Resume(null), playAction("a", paused("a"), savedPositionS = 115.0))
        assertEquals(PlayerAction.StartAt(42.0), playAction("b", playing("a"), savedPositionS = 42.0))
        assertEquals(PlayerAction.StartAt(0.0), playAction("b", null, savedPositionS = 0.0))
    }

    // --- label follows the same truth ---

    @Test
    fun buttonSaysPauseOnlyForTheItemThatIsPlaying() {
        assertEquals("Pause", buttonLabel("a", playing("a")))
        assertEquals("Play", buttonLabel("a", paused("a")))
        assertEquals("Play", buttonLabel("b", playing("a")))
        assertEquals("Play", buttonLabel("b", null))
    }

    // --- the card shows the opened item; it only follows the player when that item moves on ---

    @Test
    fun openedCardStaysOnItsItemWhileAnotherOnePlays() {
        // tapping row B while A plays: the screen is B, nothing else changes (open never plays)
        assertEquals(Screen.Player("b"), followTransition(Screen.Player("b"), from = null, to = "a"))
        assertEquals(Screen.Player("b"), followTransition(Screen.Player("b"), from = "a", to = "a"))
        assertEquals(Screen.Queue, followTransition(Screen.Queue, from = "a", to = "b"))
    }

    @Test
    fun cardFollowsAutoAdvanceOfItsOwnItem() {
        assertEquals(Screen.Player("b"), followTransition(Screen.Player("a"), from = "a", to = "b"))
        // playlist cleared: stay where we are
        assertEquals(Screen.Player("a"), followTransition(Screen.Player("a"), from = "a", to = null))
    }
}
