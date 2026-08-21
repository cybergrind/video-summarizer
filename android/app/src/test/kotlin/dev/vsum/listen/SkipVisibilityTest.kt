package dev.vsum.listen

import dev.vsum.listen.logic.applySkip
import dev.vsum.listen.logic.visibleQueue
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** Skipped rows leave the default queue list; an explicit skip on a verdict-pre-marked row still deletes and emits the event. */
class SkipVisibilityTest {
    @Test
    fun visibleQueueHidesSkippedUnlessAsked() {
        val items = listOf(item("a"), item("b").copy(skipped = true), item("c"))
        assertEquals(listOf("a", "c"), visibleQueue(items, showSkipped = false).map { it.id })
        assertEquals(listOf("a", "b", "c"), visibleQueue(items, showSkipped = true).map { it.id })
    }

    @Test
    fun explicitSkipOnPreMarkedRowDeletesFilesNullsPathsAndQueuesOneEvent() = runBlocking {
        val store = InMemoryStore()
        val dir = createTempDir()
        val audio = File(dir, "a.mp3").apply { writeText("x") }
        val transcript = File(dir, "a.json").apply { writeText("x") }
        val summary = File(dir, "a.html").apply { writeText("x") }
        val pre = item("a").copy(verdict = "skip", skipped = true, audioPath = audio.path, transcriptPath = transcript.path, summaryPath = summary.path)
        store.upsert(listOf(pre))
        applySkip(store, pre, "pixel", true)
        val row = store.items["a"]!!
        assertTrue(row.skipped)
        assertNull(row.audioPath); assertNull(row.transcriptPath); assertNull(row.summaryPath)
        assertFalse(audio.exists()); assertFalse(transcript.exists()); assertFalse(summary.exists())
        assertEquals(1, store.events.values.count { it.type == "skip" })
        // un-skip of a row that is not skipped is a no-op
        applySkip(store, item("z"), "pixel", false)
        assertEquals(1, store.events.size)
        assertNull(store.items["z"])
    }
}
