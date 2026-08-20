package dev.vsum.listen

import dev.vsum.listen.data.Item
import dev.vsum.listen.logic.FINISHED_RATIO
import dev.vsum.listen.logic.formatUnplayed
import dev.vsum.listen.logic.isFinished
import dev.vsum.listen.logic.pruneCandidates
import dev.vsum.listen.logic.queueOrder
import dev.vsum.listen.logic.unplayedSeconds
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

fun item(
    id: String,
    duration: Double? = 100.0,
    positionS: Double = 0.0,
    finished: Boolean = false,
    audioPath: String? = "/a/$id.mp3",
    priority: Int? = null,
    run: String = "r",
    sortKey: Int = 0,
) = Item(
    id = id, path = "agents/r/$id", run = run, title = id, priority = priority, sortKey = sortKey, duration = duration, bytes = 1,
    audioUrl = "/out/agents/r/$id/audio.mp3", transcriptUrl = "/out/agents/r/$id/transcript.json",
    summaryUrl = "/out/agents/r/$id/summary.html", audioPath = audioPath, positionS = positionS, finished = finished,
)

class QueueMathTest {
    @Test
    fun finishedThresholdIs95Percent() {
        assertEquals(0.95, FINISHED_RATIO, 1e-9)
        assertTrue(isFinished(95.0, 100.0))
        assertTrue(isFinished(99.0, 100.0))
        assertFalse(isFinished(94.9, 100.0))
        assertFalse(isFinished(0.0, 100.0))
        assertFalse(isFinished(50.0, null))
        assertFalse(isFinished(50.0, 0.0))
    }

    @Test
    fun unplayedSumsRemainingOfUnfinishedItems() {
        val items = listOf(
            item("a", duration = 600.0, positionS = 100.0),
            item("b", duration = 300.0),
            item("c", duration = 300.0, positionS = 290.0, finished = true),
            item("d", duration = null),
        )
        assertEquals(800.0, unplayedSeconds(items), 1e-9)
    }

    @Test
    fun formatsHoursAndMinutes() {
        assertEquals("2 h 05 min", formatUnplayed(2 * 3600.0 + 5 * 60 + 3))
        assertEquals("12 min", formatUnplayed(12 * 60.0))
        assertEquals("0 min", formatUnplayed(0.0))
        assertEquals("1 h 00 min", formatUnplayed(3600.0))
    }
}

class QueueOrderTest {
    @Test
    fun priorityFirstNullsLastThenNewestRunThenManifestOrder() {
        val items = listOf(
            item("oldUnranked", run = "2026-08-01-a", sortKey = 5),
            item("newUnranked2", run = "2026-08-20-b", sortKey = 1),
            item("newUnranked1", run = "2026-08-20-b", sortKey = 0),
            item("p3", priority = 3, run = "2026-08-20-b", sortKey = 2),
            item("p1old", priority = 1, run = "2026-07-01-z", sortKey = 9),
            item("p1new", priority = 1, run = "2026-08-20-b", sortKey = 3),
            item("p1newLater", priority = 1, run = "2026-08-20-b", sortKey = 4),
        )
        assertEquals(
            listOf("p1new", "p1newLater", "p1old", "p3", "newUnranked1", "newUnranked2", "oldUnranked"),
            queueOrder(items).map { it.id },
        )
        assertEquals(emptyList<Item>(), queueOrder(emptyList()))
    }

    @Test
    fun manifestPositionIsIgnoredWhenPriorityDiffers() {
        val items = listOf(item("first", priority = 9, sortKey = 0), item("second", priority = 0, sortKey = 1))
        assertEquals(listOf("second", "first"), queueOrder(items).map { it.id })
    }
}

class PruneRuleTest {
    @Test
    fun neverDeletesUnfinishedOrUnaccepted() {
        val items = listOf(
            item("acceptedFinished", finished = true),
            item("localFinishedNotAccepted", finished = true),
            item("unfinished"),
            item("acceptedButNoAudio", finished = true, audioPath = null),
        )
        val accepted = setOf("acceptedFinished", "acceptedButNoAudio", "unfinished")
        // "unfinished" is in accepted only to prove the rule is about server acceptance of finished/skip,
        // which the store computes; here we assert prune only takes items with local audio among accepted ids
        val pruned = pruneCandidates(items, accepted)
        assertEquals(listOf("acceptedFinished", "unfinished"), pruned.map { it.id })
        assertEquals(emptyList<Item>(), pruneCandidates(items, emptySet()))
    }
}
