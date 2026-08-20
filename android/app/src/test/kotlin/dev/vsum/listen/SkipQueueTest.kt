package dev.vsum.listen

import dev.vsum.listen.logic.applySkip
import dev.vsum.listen.logic.isPlayable
import dev.vsum.listen.logic.playlistFor
import dev.vsum.listen.logic.resumeCandidate
import dev.vsum.listen.logic.upcoming
import dev.vsum.listen.logic.verdictCaption
import dev.vsum.listen.logic.verdictInfo
import dev.vsum.listen.logic.evidenceOf
import dev.vsum.listen.logic.Evidence
import dev.vsum.listen.logic.listFrom
import dev.vsum.listen.logic.listJson
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PlaylistTest {
    private val queue = listOf(
        item("p1", priority = 1, positionS = 30.0),
        item("p2skipped", priority = 2).copy(skipped = true),
        item("p3done", priority = 3, positionS = 99.0, finished = true),
        item("p4", priority = 4),
        item("p5noAudio", priority = 5, audioPath = null),
        item("u1", run = "2026-08-20", sortKey = 0),
        item("u2", run = "2026-08-19", sortKey = 0),
    )

    @Test
    fun playableExcludesSkippedAndUndownloaded() {
        assertTrue(isPlayable(queue[0]))
        assertFalse(isPlayable(queue[1]))
        assertTrue(isPlayable(queue[2]))   // finished is still playable on demand
        assertFalse(isPlayable(queue[4]))
    }

    @Test
    fun playlistSkipsSkippedFinishedAndUndownloadedAndStartsAtSavedPosition() {
        val pl = playlistFor(queue.shuffled(), "p1")!!
        assertEquals(listOf("p1", "p4", "u1", "u2"), pl.items.map { it.id })
        assertEquals(0, pl.startIndex)
        assertEquals(30.0, pl.startPositionS, 1e-9)
    }

    @Test
    fun playlistFromMiddleItemKeepsOnlyWhatFollowsInOrder() {
        val pl = playlistFor(queue, "u1")!!
        assertEquals(listOf("p1", "p4", "u1", "u2"), pl.items.map { it.id })
        assertEquals(2, pl.startIndex)
    }

    @Test
    fun replayingAFinishedItemStartsFromZeroAndIncludesOnlyIt() {
        val pl = playlistFor(queue, "p3done")!!
        assertEquals(listOf("p1", "p3done", "p4", "u1", "u2"), pl.items.map { it.id })
        assertEquals(1, pl.startIndex)
        assertEquals(0.0, pl.startPositionS, 1e-9)
    }

    @Test
    fun skippedOrUndownloadedStartIsNotPlayable() {
        assertNull(playlistFor(queue, "p2skipped"))
        assertNull(playlistFor(queue, "p5noAudio"))
        assertNull(playlistFor(queue, "nope"))
    }

    @Test
    fun upcomingAfterCurrentFollowsQueueOrderWithoutSkipped() {
        assertEquals(listOf("p4", "u1", "u2"), upcoming(queue, "p1").map { it.id })
        assertEquals(listOf("u2"), upcoming(queue, "u1").map { it.id })
        assertEquals(emptyList<String>(), upcoming(queue, "u2").map { it.id })
        // current item skipped meanwhile: still only plays what is playable
        assertEquals(listOf("p1", "p4", "u1", "u2"), upcoming(queue, "p2skipped").map { it.id })
    }

    @Test
    fun resumePrefersLastPlayedUnfinishedElseFirstUnfinished() {
        assertEquals("u1", resumeCandidate(queue, "u1")!!.id)
        assertEquals("p1", resumeCandidate(queue, null)!!.id)
        assertEquals("p1", resumeCandidate(queue, "p3done")!!.id)     // finished -> fall back
        assertEquals("p1", resumeCandidate(queue, "p2skipped")!!.id)  // skipped -> fall back
        assertEquals("p1", resumeCandidate(queue, "gone")!!.id)
        assertNull(resumeCandidate(emptyList(), "p1"))
        assertNull(resumeCandidate(listOf(item("x").copy(skipped = true), item("y", finished = true)), null))
    }

    @Test
    fun captionsFromVerdictAndReasons() {
        assertNull(verdictCaption(item("a")))
        assertEquals("boost · great", verdictCaption(item("a").copy(verdict = "boost", assessReason = "great", reason = "meh")))
        assertEquals("keep · ranker says", verdictCaption(item("a").copy(verdict = "keep", reason = "ranker says")))
        assertEquals("ranker says", verdictCaption(item("a").copy(reason = "ranker says")))
        assertEquals("skip", verdictCaption(item("a").copy(verdict = "skip", assessReason = "  ")))
    }
}

class VerdictInfoTest {
    private val a = item("a").copy(
        verdict = "demote", assessReason = "seen it", reason = "ranker", reasonTags = listJson(listOf("ask:rust", "fresh")),
        assessTags = listJson(listOf("overlap", "fresh")), overlaps = listJson(listOf("[[videos/b]]", "[[videos/zzz|Some title]]")),
        links = listJson(listOf("asks/2026-08-20-rust", "videos/c")),
    )
    private val library = listOf(a, item("b").copy(title = "B video"), item("c").copy(title = "C video"))

    @Test
    fun listJsonRoundTripsAndToleratesLegacyValues() {
        assertEquals(listOf("x", "y,z"), listFrom(listJson(listOf("x", "y,z"))))
        assertEquals(emptyList<String>(), listFrom(""))
        assertEquals(emptyList<String>(), listFrom("[]"))
        assertEquals(emptyList<String>(), listFrom("garbage"))
    }

    @Test
    fun captionBuilderIncludesTagsFromBothStagesDeduplicated() {
        val info = verdictInfo(a, library)
        assertEquals("demote · seen it", info.caption)
        assertEquals(listOf("overlap", "fresh", "ask:rust"), info.tags)   // curator tags first, then ranker, no repeats
        assertEquals(emptyList<String>(), verdictInfo(item("plain"), library).tags)
        assertNull(verdictInfo(item("plain"), library).caption)
    }

    @Test
    fun evidenceResolvesLocalTitlesElseShowsTheLinkText() {
        val ev = evidenceOf(a, library)
        assertEquals(
            listOf(
                Evidence("videos/b", "B video", overlap = true),
                Evidence("videos/zzz", "Some title", overlap = true),
                Evidence("asks/2026-08-20-rust", "asks/2026-08-20-rust", overlap = false),
                Evidence("videos/c", "C video", overlap = false),
            ),
            ev,
        )
        assertEquals(listOf("B video", "Some title"), verdictInfo(a, library).disputedOverlaps)
        assertEquals(emptyList<Evidence>(), evidenceOf(item("plain"), library))
    }
}

class SkipEventTest {
    @Test
    fun skipPersistsFlagAndQueuesOneSkipEvent() = runBlocking {
        val store = InMemoryStore()
        val a = item("a")
        store.upsert(listOf(a))
        applySkip(store, a, "pixel", true)
        assertTrue(store.items["a"]!!.skipped)
        val ev = store.events.values.single()
        assertEquals("skip", ev.type)
        assertEquals("a", ev.video)
        assertEquals("pixel", ev.device)
        assertFalse(ev.synced)
        // idempotent: skipping again does not duplicate the event
        applySkip(store, store.items["a"]!!, "pixel", true)
        assertEquals(1, store.events.size)
    }

    @Test
    fun unskipIsLocalOnly() = runBlocking {
        val store = InMemoryStore()
        val a = item("a").copy(skipped = true)
        store.upsert(listOf(a))
        applySkip(store, a, "pixel", false)
        assertFalse(store.items["a"]!!.skipped)
        assertTrue(store.events.isEmpty())
    }
}
