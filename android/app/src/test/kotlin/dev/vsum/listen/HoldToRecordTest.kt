package dev.vsum.listen

import dev.vsum.listen.logic.ClipOutcome
import dev.vsum.listen.logic.HoldAction
import dev.vsum.listen.logic.HoldEvent
import dev.vsum.listen.logic.HoldGesture
import dev.vsum.listen.logic.clipOutcome
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The hold-to-record gesture is fed from the Button's own press interactions (Press / Release / Cancel) — an outer
 * pointerInput never saw the down because the Button's clickable consumes it — and every stop is classified so the
 * user is told why a clip was dropped instead of getting silence.
 */
class HoldToRecordTest {
    @Test
    fun pressStartsReleaseStops() {
        val g = HoldGesture()
        assertEquals(HoldAction.START, g.on(HoldEvent.PRESS))
        assertEquals(HoldAction.STOP, g.on(HoldEvent.RELEASE))
    }

    @Test
    fun cancelWhileHeldStopsToo() {
        // the bottom sheet stealing the pointer for a drag cancels the press: the recorder must still be stopped
        val g = HoldGesture()
        assertEquals(HoldAction.START, g.on(HoldEvent.PRESS))
        assertEquals(HoldAction.STOP, g.on(HoldEvent.CANCEL))
    }

    @Test
    fun strayEventsDoNothing() {
        val g = HoldGesture()
        assertEquals(HoldAction.NONE, g.on(HoldEvent.RELEASE))   // release without a press
        assertEquals(HoldAction.NONE, g.on(HoldEvent.CANCEL))
        assertEquals(HoldAction.START, g.on(HoldEvent.PRESS))
        assertEquals(HoldAction.NONE, g.on(HoldEvent.PRESS))     // second finger: one recording at a time
        assertEquals(HoldAction.STOP, g.on(HoldEvent.RELEASE))
        assertEquals(HoldAction.NONE, g.on(HoldEvent.RELEASE))   // already stopped
        assertEquals(HoldAction.START, g.on(HoldEvent.PRESS))    // and it can start again
    }

    @Test
    fun clipOutcomes() {
        assertEquals(ClipOutcome.Ok, clipOutcome(stopError = null, durationMs = 1500, bytes = 6000, minMs = 500))
        assertEquals(ClipOutcome.TooShort(120), clipOutcome(stopError = null, durationMs = 120, bytes = 900, minMs = 500))
        assertEquals(ClipOutcome.Empty, clipOutcome(stopError = null, durationMs = 1500, bytes = 0, minMs = 500))
        assertEquals(ClipOutcome.Failed("stop failed"), clipOutcome(stopError = "stop failed", durationMs = 1500, bytes = 6000, minMs = 500))
        // a stop() failure on a too-short clip is reported as too short: MediaRecorder.stop() throws when nothing was captured
        assertEquals(ClipOutcome.TooShort(80), clipOutcome(stopError = "stop failed", durationMs = 80, bytes = 0, minMs = 500))
    }
}
