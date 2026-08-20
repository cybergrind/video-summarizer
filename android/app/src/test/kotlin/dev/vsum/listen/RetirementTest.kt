package dev.vsum.listen

import dev.vsum.listen.logic.retiredIds
import dev.vsum.listen.model.Events
import dev.vsum.listen.model.RemoteEvent
import org.junit.Assert.assertEquals
import org.junit.Test

/** Finding 1: retirement is a fold over ordered events — the latest of finished | skip | dispute wins. */
class RetirementTest {
    private val t1 = "2026-08-21T10:00:00Z"
    private val t2 = "2026-08-21T11:00:00Z"
    private val t3 = "2026-08-21T12:00:00Z"

    @Test
    fun acceptedSkipOrFinishedRetiresButAnUnsyncedOneDoesNot() {
        assertEquals(setOf("a"), retiredIds(listOf(Events.skip("a", "d", t1).copy(synced = true))))
        assertEquals(setOf("a"), retiredIds(listOf(Events.finished("a", "d", t1).copy(synced = true))))
        assertEquals(emptySet<String>(), retiredIds(listOf(Events.skip("a", "d", t1))))
        // unrelated event types never retire
        assertEquals(emptySet<String>(), retiredIds(listOf(Events.rating("a", "d", 3, t1).copy(synced = true))))
    }

    @Test
    fun disputeAfterSkipUnretiresEvenWhenTheDisputeIsStillLocal() {
        val skip = Events.skip("a", "d", t1).copy(synced = true)
        val dispute = Events.dispute("a", "d", "skip", ts = t2)
        assertEquals(emptySet<String>(), retiredIds(listOf(skip, dispute)))
        assertEquals(emptySet<String>(), retiredIds(listOf(dispute, skip)))          // list order is irrelevant, ts decides
        assertEquals(emptySet<String>(), retiredIds(listOf(skip, dispute.copy(synced = true))))
        assertEquals(emptySet<String>(), retiredIds(listOf(Events.finished("a", "d", t1).copy(synced = true), dispute)))
    }

    @Test
    fun skipAfterDisputeRetiresAgain() {
        val events = listOf(
            Events.skip("a", "d", t1).copy(synced = true),
            Events.dispute("a", "d", "skip", ts = t2).copy(synced = true),
            Events.skip("a", "d", t3).copy(synced = true),
        )
        assertEquals(setOf("a"), retiredIds(events))
        // the newest skip not yet accepted: not retired (prune waits for the server)
        assertEquals(emptySet<String>(), retiredIds(events.dropLast(1) + Events.skip("a", "d", t3)))
    }

    @Test
    fun remoteDisputeFromAnotherDeviceCountsToo() {
        val skip = Events.skip("a", "d", t1).copy(synced = true)
        val remote = listOf(RemoteEvent("r1", t2, "dispute", video = "a"))
        assertEquals(emptySet<String>(), retiredIds(listOf(skip), remote))
        assertEquals(setOf("a"), retiredIds(listOf(skip), listOf(RemoteEvent("r1", "2026-08-21T09:00:00Z", "dispute", video = "a"))))
    }

    @Test
    fun sameTimestampLaterArrivalWins() {
        val skip = Events.skip("a", "d", t1).copy(synced = true)
        val dispute = Events.dispute("a", "d", "skip", ts = t1)
        assertEquals(emptySet<String>(), retiredIds(listOf(skip, dispute)))
        assertEquals(setOf("a"), retiredIds(listOf(dispute, skip)))
    }
}
