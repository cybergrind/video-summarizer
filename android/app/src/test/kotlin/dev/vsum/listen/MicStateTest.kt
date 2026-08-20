package dev.vsum.listen

import dev.vsum.listen.logic.MicAction
import dev.vsum.listen.logic.MicState
import dev.vsum.listen.logic.micLabel
import dev.vsum.listen.logic.micState
import dev.vsum.listen.logic.onMicPress
import org.junit.Assert.assertEquals
import org.junit.Test

/** Permission → recording state machine behind the hold-to-record button. */
class MicStateTest {
    @Test
    fun statesFromPermissionFacts() {
        assertEquals(MicState.READY, micState(granted = true, deniedOnce = false, canAskAgain = true))
        assertEquals(MicState.READY, micState(granted = true, deniedOnce = true, canAskAgain = false))
        assertEquals(MicState.ASK, micState(granted = false, deniedOnce = false, canAskAgain = true))
        assertEquals(MicState.ASK, micState(granted = false, deniedOnce = false, canAskAgain = false))   // never asked: the system will still ask
        assertEquals(MicState.ASK_AGAIN, micState(granted = false, deniedOnce = true, canAskAgain = true))
        assertEquals(MicState.BLOCKED, micState(granted = false, deniedOnce = true, canAskAgain = false)) // "don't ask again": only Settings helps
    }

    @Test
    fun pressDoesTheOneRightThingPerState() {
        assertEquals(MicAction.REQUEST_PERMISSION, onMicPress(MicState.ASK))
        assertEquals(MicAction.REQUEST_PERMISSION, onMicPress(MicState.ASK_AGAIN))
        assertEquals(MicAction.OPEN_SETTINGS, onMicPress(MicState.BLOCKED))
        assertEquals(MicAction.START_RECORDING, onMicPress(MicState.READY))
    }

    @Test
    fun labelsTellTheUserWhatThePressWillDo() {
        assertEquals("🎤 hold to record", micLabel(MicState.READY, recording = false))
        assertEquals("● recording…", micLabel(MicState.READY, recording = true))
        assertEquals("🎤 allow mic", micLabel(MicState.ASK, recording = false))
        assertEquals("🎤 allow mic", micLabel(MicState.ASK_AGAIN, recording = false))
        assertEquals("🎤 mic blocked · open settings", micLabel(MicState.BLOCKED, recording = false))
    }
}
