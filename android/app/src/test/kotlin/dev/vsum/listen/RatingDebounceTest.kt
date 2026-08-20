package dev.vsum.listen

import dev.vsum.listen.logic.RatingDebouncer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Dragging the slider must produce one `rating` event per interaction, not one per step. */
class RatingDebounceTest {
    private val d = RatingDebouncer(settleMs = 700)

    @Test
    fun stepsWithinTheSettleWindowCollapseToTheLastValue() {
        assertNull(d.offer("v", 8, current = 5, nowMs = 1000))
        assertNull(d.offer("v", 9, current = 5, nowMs = 1200))
        assertNull(d.offer("v", 10, current = 5, nowMs = 1400))
        assertNull(d.settled(nowMs = 1900))                         // 500 ms after the last step: not yet
        assertEquals(RatingDebouncer.Pending("v", 10), d.settled(nowMs = 2100))
        assertNull(d.settled(nowMs = 5000))                         // emitted once
    }

    @Test
    fun separateInteractionsEmitSeparately() {
        d.offer("v", 8, current = 5, nowMs = 1000)
        assertEquals(RatingDebouncer.Pending("v", 8), d.settled(nowMs = 1700))
        d.offer("v", 6, current = 8, nowMs = 5000)
        assertEquals(RatingDebouncer.Pending("v", 6), d.settled(nowMs = 5700))
    }

    @Test
    fun backToTheStoredValueEmitsNothing() {
        d.offer("v", 8, current = 5, nowMs = 1000)
        d.offer("v", 5, current = 5, nowMs = 1100)
        assertNull(d.settled(nowMs = 2000))
        assertNull(d.flush())
    }

    @Test
    fun switchingVideosFlushesThePreviousOneImmediately() {
        d.offer("a", 8, current = null, nowMs = 1000)
        assertEquals(RatingDebouncer.Pending("a", 8), d.offer("b", 3, current = null, nowMs = 1100))
        assertEquals(RatingDebouncer.Pending("b", 3), d.flush())     // sheet closed: send what is pending now
        assertNull(d.flush())
    }
}
